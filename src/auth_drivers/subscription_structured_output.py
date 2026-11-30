"""Bounded structured-output calls over provider subscription credentials.

This module is deliberately separate from the public API-key SDK clients.  A
subscription call receives an explicit credential id and token-store record,
uses only that provider's subscription transport, and never falls back to an
environment API key, another provider, or another model.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
from contextvars import copy_context
from datetime import datetime, timezone
import inspect
import json
import logging
import os
import shutil
import tempfile
from typing import Any, Callable, TYPE_CHECKING

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ResultMessage,
    ServerToolUseBlock,
    SystemMessage,
    ToolUseBlock,
    query as _claude_query,
)
from claude_agent_sdk._internal.transport.subprocess_cli import (
    SubprocessCLITransport,
)

from src.auth_drivers.chatgpt_oauth_login import ChatGPTOAuthLoginError
from src.auth_drivers.chatgpt_oauth_login import provider_error_requires_reauth
from src.auth_drivers.chatgpt_oauth_login import refresh_if_needed
from src.auth_drivers.claude_agent_sdk_runtime import (
    CLAUDE_MODEL_BUFFER_CHARS,
    CLAUDE_INHERITED_AUTH_ENV,
    ClaudeAgentSdkRuntimeIncompatible,
    REVIEWED_DISALLOWED_TOOLS,
    build_claude_child_environment,
    discard_claude_sdk_stderr,
    require_reviewed_claude_agent_runtime,
    require_subscription_auth_source,
)
from src.auth_drivers.claude_structured_diagnostics import closed_signals, known_error_subtype, sdk_signals
from src.auth_drivers.chatgpt_oauth_probe import (
    CHATGPT_BACKEND_BASE_URL,
    _event_output_item,
    _iter_output_items,
    _to_dict,
)
from src.auth_drivers.probe_harness import redact
from src.auth_drivers.token_store import get_token_store
from src.auth_drivers.chatgpt_registration import is_official_record, require_plan_permission
from src.auth_drivers import chatgpt_official_transport as official_transport
from src.auth_drivers.runtime_binding import RuntimeAuthBinding


logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from src.sa.article_review_route import ReviewRoute


async def run_subscription_multimodal_output_async(
    *, task: str, binding: RuntimeAuthBinding, model: str, system: str,
    content: tuple[dict, ...], schema: dict, effort: str, timeout_s: float,
    max_output_tokens: int, max_output_bytes: int, admission: Callable[[], tuple[ReviewRoute, dict, dict]],
    transport: Callable | None = None, test_only: bool = False, max_budget_usd: float | None = None,
    completion: dict | None = None,
) -> dict:
    """Pinned subscription envelope; admission is trusted code, never model data.

    ``admission()`` returns freshly re-admitted (route, wire, controls). The
    route supplies the exact pairing and token-store identity, independently of
    the execution binding. ``transport`` is an owned per-call SDK client factory.
    No ambient token store or legacy subscription backend is available here.
    """
    from copy import deepcopy
    import math
    from src.sa.article_review_route import TASK, ReviewRoute, ReviewUnavailable, _oauth_revision
    from src.sa.article_review_comparison_delivery import MAX_WIRE_BYTES

    if (task != TASK or not isinstance(binding, RuntimeAuthBinding)
            or (binding.provider, binding.auth_mode) not in {
                ("openai", "chatgpt_oauth"), ("anthropic", "claude_code_oauth")}
            or not binding.credential_id or binding.token_store is None
            or type(content) is not tuple or not callable(admission)
            or type(max_output_tokens) is not int or max_output_tokens <= 0
            or type(max_output_bytes) is not int or not 0 < max_output_bytes <= MAX_WIRE_BYTES
            or type(timeout_s) not in (int, float) or not math.isfinite(timeout_s) or timeout_s <= 0):
        raise ReviewUnavailable("review_transport_failed")
    expected_wire = deepcopy(dict(system=system, content=list(content), response_schema=schema))
    if completion is not None:
        from src.sa.article_review_completion import CompletionMeta

        expected_wire["completion"] = CompletionMeta.model_validate(completion).model_dump()
    expected_controls = dict(model=model, effort=effort, max_output_tokens=max_output_tokens)
    if max_budget_usd is not None:
        if (binding.auth_mode != "claude_code_oauth" or type(max_budget_usd) not in (int, float)
                or not math.isfinite(max_budget_usd) or max_budget_usd <= 0):
            raise ReviewUnavailable("review_controls_unsupported")
        expected_controls["max_budget_usd"] = max_budget_usd
    expected_pair = expected_store = None

    def revalidate(*, record=None):
        nonlocal expected_pair, expected_store
        route, wire, controls = admission()
        if not isinstance(route, ReviewRoute):
            raise ReviewUnavailable("review_pairing_changed")
        if expected_pair is None:
            expected_pair, expected_store = route.provenance, route.binding.token_store
        if route.provenance != expected_pair:
            raise ReviewUnavailable("review_pairing_changed")
        for candidate in (binding, route.binding):
            # RuntimeAuthBinding equality excludes token_store; it is not an auth check.
            if (candidate.token_store is not expected_store
                    or (candidate.provider, candidate.auth_mode, candidate.credential_id) !=
                       (expected_pair.provider, expected_pair.auth_mode, expected_pair.credential_id)):
                raise ReviewUnavailable("review_pairing_changed")
        current = record if record is not None else binding.token_store.load(
            provider=binding.provider, auth_mode=binding.auth_mode, credential_id=binding.credential_id)
        if (current is None or not current.access_token
                or _oauth_revision(binding.credential_id, binding.auth_mode, current) != expected_pair.auth_revision):
            raise ReviewUnavailable("review_pairing_changed")
        if ({**wire, "content": list(wire["content"])} != expected_wire or controls != expected_controls):
            raise ReviewUnavailable("review_pairing_changed")
        return wire, controls

    if binding.auth_mode == "claude_code_oauth":
        from .article_review_claude import _multimodal_output

        # Validate the actual binding even when the runtime control gate is closed.
        try:
            revalidate()
            control_admission = admission()[0]._dispatch_admission
            return await _multimodal_output(binding=binding, timeout_s=timeout_s,
                max_output_bytes=max_output_bytes, admission=revalidate,
                transport=transport, test_only=test_only,
                **({"control_admission": control_admission} if control_admission is not None else {}))
        except ReviewUnavailable:
            raise
        except Exception:
            raise ReviewUnavailable("review_transport_failed") from None

    return await official_transport.official_multimodal_output(binding=binding, model=model,
        system=system, content=content, schema=deepcopy(schema), effort=effort,
        max_output_tokens=max_output_tokens, max_output_bytes=max_output_bytes,
        timeout_s=timeout_s, admission=revalidate, transport=transport, test_only=test_only)


class SubscriptionStructuredOutputError(RuntimeError):
    """Classified subscription-output failure safe to surface through routes."""

    def __init__(self, code: str, message: str, *, not_sent_reason: str | None = None, claude=None):
        self.code = code
        self.not_sent_reason = not_sent_reason
        self.claude = closed_signals(claude)
        super().__init__(message)


_CLAUDE_INHERITED_BILLING_ENV = CLAUDE_INHERITED_AUTH_ENV
# The SDK's own close path budgets 5s graceful + 5s SIGTERM before SIGKILL.
# Leave enough outer margin for the final waitpid/reap instead of cancelling
# cleanup after the child exits but before it is collected.
_CLAUDE_SHUTDOWN_TIMEOUT_S = 20.0


def _openai_client(token: str, base_url: str, timeout_s: float) -> Any:  # test seam
    from openai import AsyncOpenAI
    from src.auth_drivers.runtime_binding import pinned_auth_headers

    return AsyncOpenAI(
        api_key=token,
        base_url=base_url,
        timeout=timeout_s,
        max_retries=0,
        default_headers=pinned_auth_headers("openai", token),
    )


def _refresh_chatgpt_token(*, credential_id: str, token_store: Any):  # test seam
    return refresh_if_needed(credential_id=credential_id, token_store=token_store)


def _claude_transport(*, prompt: str, options: ClaudeAgentOptions) -> Any:
    """Build the pinned SDK transport while retaining ownership of its PID."""
    return SubprocessCLITransport(prompt=prompt, options=options)


def _transport_child_pid(transport: Any) -> int | None:
    process = getattr(transport, "_process", None)
    pid = getattr(process, "pid", None)
    return pid if isinstance(pid, int) and pid > 0 else None


async def _reap_owned_child(pid: int | None, *, timeout_s: float = 5.0) -> None:
    """Reap only this adapter's child if it exits just after SDK close."""
    if pid is None:
        return
    loop = asyncio.get_running_loop()
    deadline = loop.time() + max(float(timeout_s), 0.0)
    while True:
        try:
            waited_pid, _ = os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            # The SDK/asyncio child watcher already reaped it.
            return
        except OSError:
            # Cleanup must not replace the provider result.
            return
        if waited_pid == pid:
            return
        remaining = deadline - loop.time()
        if remaining <= 0:
            return
        await asyncio.sleep(min(0.05, remaining))


def _safe_message(exc: BaseException, token: str | None = None) -> str:
    try:
        message = str(exc)
    except Exception:  # noqa: BLE001
        message = type(exc).__name__
    if token:
        message = message.replace(token, "[REDACTED]")
    return redact(message)[:500]


async def _close_quietly(value: Any, *, timeout_s: float = 1.0) -> None:
    if value is None:
        return
    close = getattr(value, "aclose", None) or getattr(value, "close", None)
    if close is None:
        return
    try:
        result = close()
        if inspect.isawaitable(result):
            await asyncio.wait_for(result, timeout=max(float(timeout_s), 0.001))
    except BaseException:  # noqa: BLE001 - cleanup must not replace provider result
        pass


def _remaining(deadline: float) -> float:
    remaining = deadline - asyncio.get_running_loop().time()
    if remaining <= 0:
        raise asyncio.TimeoutError
    return remaining


def _cleanup_budget(deadline: float) -> float:
    """Use the call's remaining budget, with a tiny best-effort cancellation slot."""
    remaining = deadline - asyncio.get_running_loop().time()
    return min(1.0, max(remaining, 0.005))


async def _await_with_deadline(value: Any, deadline: float) -> Any:
    if not inspect.isawaitable(value):
        _remaining(deadline)
        return value
    return await asyncio.wait_for(value, timeout=_remaining(deadline))


_STREAM_END = object()


async def _next_with_deadline(iterator: Any, deadline: float) -> Any:
    if hasattr(iterator, "__anext__"):
        return await asyncio.wait_for(iterator.__anext__(), timeout=_remaining(deadline))
    _remaining(deadline)
    item = next(iterator, _STREAM_END)
    if item is _STREAM_END:
        raise StopAsyncIteration
    return item


async def _run_sync_preflight(call, *, deadline: float, label: str) -> Any:
    """Bound keyring/refresh work without moving a provider call off-loop.

    A timed-out worker may finish credential maintenance later, but it never owns
    an LLM client and therefore cannot continue model usage after the route returns.
    """
    loop = asyncio.get_running_loop()
    pool = concurrent.futures.ThreadPoolExecutor(
        max_workers=1,
        thread_name_prefix="ark-subscription-preflight",
    )
    # Keep per-dispatch diagnostics/audit ownership across the synchronous hop.
    future = loop.run_in_executor(pool, copy_context().run, call)
    try:
        return await asyncio.wait_for(future, timeout=_remaining(deadline))
    except asyncio.TimeoutError as exc:
        raise SubscriptionStructuredOutputError(
            "provider_call_failed",
            f"{label} preflight timed out before any model call.",
        ) from exc
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


async def _openai_structured_output_async(
    *,
    credential_id: str,
    model: str,
    system: str,
    user: str,
    output_name: str,
    output_description: str,
    schema: dict[str, Any],
    effort: str,
    token_store: Any,
    timeout_s: float,
) -> dict[str, Any]:
    deadline = asyncio.get_running_loop().time() + max(float(timeout_s), 0.001)
    token: str | None = None
    try:
        record = await _run_sync_preflight(
            lambda: _refresh_chatgpt_token(
                credential_id=credential_id,
                token_store=token_store,
            ),
            deadline=deadline,
            label="ChatGPT credential",
        )
        token = getattr(record, "access_token", None)
    except ChatGPTOAuthLoginError as exc:
        code = "reauth_required" if getattr(exc, "reauth_required", False) else "provider_call_failed"
        raise SubscriptionStructuredOutputError(code, _safe_message(exc), not_sent_reason="credentials") from exc
    except Exception as exc:  # noqa: BLE001
        raise SubscriptionStructuredOutputError("provider_call_failed", _safe_message(exc), not_sent_reason="credentials") from exc
    if not token:
        raise SubscriptionStructuredOutputError(
            "reauth_required",
            "No ChatGPT OAuth token is available; re-login from Settings.",
            not_sent_reason="credentials",
        )

    client = None
    stream = None
    official = is_official_record(record)
    try:
        if official:
            try:
                require_plan_permission(record)
                official_transport.require_current_registration(record, token_store, credential_id)
            except Exception as exc:
                failure = official_transport.official_failure(exc)
                reason = "admission" if failure["code"] == "plan_permission_required" else "credentials"
                raise SubscriptionStructuredOutputError(failure["code"], failure["error"], not_sent_reason=reason) from None
            client = official_transport.official_client(token, timeout_s=timeout_s)
        else:
            client = _openai_client(token, CHATGPT_BACKEND_BASE_URL, timeout_s)
        kwargs: dict[str, Any] = {
            "model": model,
            "input": [{"role": "user", "content": user}],
            "instructions": system,
            "tools": [
                {
                    "type": "function",
                    "name": output_name,
                    "description": output_description,
                    "parameters": schema,
                }
            ],
            "stream": True,
            "store": False,
        }
        if effort not in ("", "default"):
            kwargs["reasoning"] = {"effort": effort}
        if official:
            kwargs['tools'] = official_transport.official_tools(kwargs['tools'])
        stream = await _await_with_deadline(client.responses.create(**kwargs), deadline)

        terminal = None
        completed = False
        call_items: list[dict[str, Any]] = []
        arg_fallback: dict[str, str] = {}
        iterator = stream.__aiter__() if hasattr(stream, "__aiter__") else iter(stream)
        while True:
            try:
                event = await _next_with_deadline(iterator, deadline)
            except StopAsyncIteration:
                break
            raw = _to_dict(event)
            event_type = raw.get("type")
            if event_type == "response.function_call_arguments.done":
                call_id = raw.get("call_id") or raw.get("item_id")
                arguments = raw.get("arguments")
                if isinstance(call_id, str) and isinstance(arguments, str):
                    arg_fallback[call_id] = arguments
            item = _event_output_item(raw)
            if isinstance(item, dict) and item.get("type") == "function_call":
                call_items.append(item)
            if event_type == "response.completed":
                terminal = raw.get("response")
                completed = True
            elif event_type in {"response.failed", "response.incomplete", "error"}:
                failed = raw.get("response")
                details = failed.get("incomplete_details") if isinstance(failed, dict) else None
                if (output_name == "emit_translation" and event_type == "response.incomplete"
                        and isinstance(details, dict) and details.get("reason") == "max_output_tokens"):
                    raise SubscriptionStructuredOutputError("output_limit_reached", "Translation output was cut short.")
                if official:
                    raise official_transport.OfficialTransportError(official_transport.official_error(raw))
                if official_transport.official_error(raw) in {"context_length_exceeded", "context_window_exceeded"}:
                    raise SubscriptionStructuredOutputError("context_length_exceeded", "Input exceeds the context window.")
                detail = raw.get("error") or raw.get("response") or event_type
                raise SubscriptionStructuredOutputError(
                    "provider_call_failed",
                    _safe_message(RuntimeError(str(detail)), token),
                )

        if not completed:
            raise SubscriptionStructuredOutputError('incomplete_response',
                'ChatGPT stream ended before response.completed')
        if official:
            official_transport.require_current_registration(record, token_store, credential_id)
        # Streaming emits ``output_item.added`` before the completed item. Prefer
        # terminal output; otherwise inspect streamed items newest-first so a
        # placeholder without arguments cannot mask the completed call.
        items = _iter_output_items(terminal) or list(reversed(call_items))
        if official:
            official_transport.require_tool_namespaces(items)
        for item in items:
            if not isinstance(item, dict) or item.get("type") != "function_call":
                continue
            if item.get("name") != output_name:
                continue
            arguments = item.get("arguments")
            if not isinstance(arguments, str):
                call_id = item.get("call_id") or item.get("id")
                arguments = arg_fallback.get(call_id, "") if isinstance(call_id, str) else ""
            try:
                payload = json.loads(arguments)
            except (TypeError, ValueError) as exc:
                raise SubscriptionStructuredOutputError(
                    "provider_call_failed",
                    f"ChatGPT subscription returned invalid {output_name} arguments.",
                ) from exc
            if not isinstance(payload, dict):
                raise SubscriptionStructuredOutputError(
                    "provider_call_failed",
                    f"ChatGPT subscription returned a non-object {output_name} payload.",
                )
            if official:
                from jsonschema import Draft202012Validator, ValidationError
                try:
                    Draft202012Validator(schema).validate(payload)
                except ValidationError:
                    raise SubscriptionStructuredOutputError('structured_output_invalid',
                        'ChatGPT returned a result that does not match the requested schema') from None
            return payload
        raise SubscriptionStructuredOutputError(
            "provider_call_failed",
            f"ChatGPT subscription did not return the {output_name} function call.",
        )
    except SubscriptionStructuredOutputError:
        raise
    except asyncio.TimeoutError as exc:
        raise SubscriptionStructuredOutputError(
            "provider_call_failed",
            f"ChatGPT subscription structured call timed out after {timeout_s:g} seconds.",
        ) from exc
    except Exception as exc:  # noqa: BLE001
        if official:
            failure = official_transport.official_failure(exc)
            error = SubscriptionStructuredOutputError(failure['code'], failure['error'])
            raise error from None
        code = (
            "reauth_required"
            if provider_error_requires_reauth(exc)
            else "provider_call_failed"
        )
        raise SubscriptionStructuredOutputError(
            code,
            _safe_message(exc, token),
        ) from exc
    finally:
        await _close_quietly(stream, timeout_s=_cleanup_budget(deadline))
        await _close_quietly(client, timeout_s=_cleanup_budget(deadline))


async def _claude_structured_output_async(
    *,
    credential_id: str,
    model: str,
    system: str,
    user: str,
    schema: dict[str, Any],
    effort: str,
    token_store: Any,
    timeout_s: float,
    output_token_limit: int | None = None,
) -> dict[str, Any]:
    deadline = asyncio.get_running_loop().time() + max(float(timeout_s), 0.001)
    try:
        runtime = require_reviewed_claude_agent_runtime()
    except ClaudeAgentSdkRuntimeIncompatible as exc:
        raise SubscriptionStructuredOutputError(
            "provider_call_failed", str(exc), not_sent_reason="admission",
        ) from exc
    try:
        record = await _run_sync_preflight(
            lambda: token_store.load(
                provider="anthropic",
                auth_mode="claude_code_oauth",
                credential_id=credential_id,
            ),
            deadline=deadline,
            label="Claude credential",
        )
    except Exception as exc:  # noqa: BLE001
        raise SubscriptionStructuredOutputError(
            "provider_call_failed",
            _safe_message(exc),
            not_sent_reason="credentials",
        ) from exc
    token = getattr(record, "access_token", None) if record is not None else None
    if not token:
        raise SubscriptionStructuredOutputError(
            "reauth_required",
            "No Claude subscription token is available; import it from Settings.",
            not_sent_reason="credentials",
        )
    expires_at = getattr(record, "expires_at", None)
    if isinstance(expires_at, str) and expires_at.strip():
        try:
            parsed_expiry = datetime.fromisoformat(
                expires_at.strip().replace("Z", "+00:00")
            )
            if parsed_expiry.tzinfo is None:
                parsed_expiry = parsed_expiry.replace(tzinfo=timezone.utc)
        except ValueError:
            parsed_expiry = None
        if parsed_expiry is not None and datetime.now(timezone.utc) >= parsed_expiry:
            raise SubscriptionStructuredOutputError(
                "reauth_required",
                "The Claude subscription token has expired; import it again from Settings.",
                not_sent_reason="credentials",
            )

    config_dir = tempfile.mkdtemp(prefix="ark_claude_structured_")
    agen = None
    transport = None
    child_pid = None
    signals = {}
    subscription_auth_verified = False
    try:
        selected_effort = None if effort in ("", "default") else effort
        options = ClaudeAgentOptions(
            model=model,
            effort=selected_effort,
            system_prompt=system,
            output_format={"type": "json_schema", "schema": schema},
            mcp_servers={},
            allowed_tools=[],
            tools=[],
            disallowed_tools=list(REVIEWED_DISALLOWED_TOOLS),
            setting_sources=[],
            strict_mcp_config=True,
            verbatim_prompts=True,
            permission_mode="dontAsk",
            stderr=discard_claude_sdk_stderr,
            max_buffer_size=CLAUDE_MODEL_BUFFER_CHARS,
            cli_path=str(runtime.cli_path),
            cwd=config_dir,
            # The internal StructuredOutput tool call consumes the first turn;
            # the terminal ResultMessage with structured_output needs a second.
            max_turns=2,
            env={**build_claude_child_environment(token=token, config_dir=config_dir),
                 **({"CLAUDE_CODE_MAX_OUTPUT_TOKENS": str(output_token_limit)} if output_token_limit else {})},
        )
        transport = _claude_transport(prompt=user, options=options)
        agen = _claude_query(prompt=user, options=options, transport=transport)
        iterator = agen.__aiter__()
        while True:
            try:
                message = await _next_with_deadline(iterator, deadline)
            except StopAsyncIteration:
                break
            if isinstance(message, SystemMessage):
                if message.subtype == "init":
                    require_subscription_auth_source(message.data)
                    subscription_auth_verified = True
                continue
            if isinstance(message, AssistantMessage):
                # An intermediate API error can be recovered by the SDK; only surface it if the call fails.
                if subscription_auth_verified:
                    signals.update(closed_signals({"assistant_error": message.error}))
                if getattr(message, "error", None) == "authentication_failed":
                    raise SubscriptionStructuredOutputError(
                        "reauth_required",
                        "Claude subscription authentication failed; import the token again.",
                    )
                for block in message.content or []:
                    if isinstance(block, ToolUseBlock) and block.name == "StructuredOutput":
                        continue
                    if isinstance(block, (ToolUseBlock, ServerToolUseBlock)):
                        signals["unexpected_tool"] = True
                        raise SubscriptionStructuredOutputError(
                            "provider_call_failed",
                            "Claude subscription attempted an unexpected tool call.",
                        )
                continue
            if not isinstance(message, ResultMessage):
                continue
            if not subscription_auth_verified:
                raise SubscriptionStructuredOutputError(
                    "provider_call_failed",
                    "Claude subscription result arrived without verified auth source evidence.",
                )
            if output_token_limit is not None and getattr(message, "stop_reason", None) == "max_tokens":
                raise SubscriptionStructuredOutputError("output_limit_reached", "Translation output was cut short.")
            if message.is_error or known_error_subtype(message.subtype):
                if getattr(message, "terminal_reason", None) == "prompt_too_long":
                    raise SubscriptionStructuredOutputError("context_length_exceeded", "Input exceeds the context window.")
                detail = message.result or message.errors or "Claude subscription returned an error."
                signals.update(closed_signals({"result_subtype": message.subtype,
                                              "http_status": getattr(message, "api_error_status", None)}))
                raise SubscriptionStructuredOutputError(
                    "provider_call_failed",
                    _safe_message(RuntimeError(str(detail)), token),
                )
            payload = message.structured_output
            if not isinstance(payload, dict):
                raise SubscriptionStructuredOutputError(
                    "structured_output_missing",
                    "Claude subscription did not return the requested structured output.",
                )
            return payload
        raise SubscriptionStructuredOutputError(
            "incomplete_response",
            "Claude subscription stream ended without a structured result.",
        )
    except SubscriptionStructuredOutputError as exc:
        exc.claude = closed_signals(signals)
        raise
    except asyncio.TimeoutError as exc:
        raise SubscriptionStructuredOutputError(
            "provider_call_failed",
            f"Claude subscription structured call timed out after {timeout_s:g} seconds.",
            claude=signals,
        ) from exc
    except Exception as exc:  # noqa: BLE001
        signals.update(sdk_signals(exc, verified=subscription_auth_verified))
        raise SubscriptionStructuredOutputError(
            "provider_call_failed",
            _safe_message(exc, token),
            claude=signals,
        ) from exc
    finally:
        # The pinned SDK can spend 5s on graceful exit and another 5s escalating
        # SIGTERM to SIGKILL. Do not abandon the child after the provider deadline.
        child_pid = _transport_child_pid(transport)
        await _close_quietly(agen, timeout_s=_CLAUDE_SHUTDOWN_TIMEOUT_S)
        await _reap_owned_child(child_pid)
        shutil.rmtree(config_dir, ignore_errors=True)


async def run_subscription_structured_output_async(
    *,
    task: str | None = None,
    provider: str,
    auth_mode: str,
    credential_id: str,
    model: str,
    system: str,
    user: str,
    output_name: str,
    output_description: str,
    schema: dict[str, Any],
    effort: str = "default",
    token_store: Any = None,
    timeout_s: float,
    output_token_limit: int | None = None,
) -> dict[str, Any]:
    """Execute one deadline-bound subscription result without fallback."""
    from src.model_capabilities import model_execution_admission_detail

    detail = model_execution_admission_detail(model, task=task, auth_mode=auth_mode)
    if detail is not None:
        raise SubscriptionStructuredOutputError(
            detail["code"], "The selected model cannot execute this task.", not_sent_reason="admission",
        )
    openai_oauth = provider == "openai" and auth_mode == "chatgpt_oauth"
    claude_oauth = provider == "anthropic" and auth_mode == "claude_code_oauth"
    if not (openai_oauth or claude_oauth):
        raise SubscriptionStructuredOutputError(
            "task_auth_mode_unsupported",
            f"Subscription structured output is not wired for {provider}/{auth_mode}.",
            not_sent_reason="admission",
        )
    token_store = token_store or get_token_store()
    if openai_oauth:
        return await _openai_structured_output_async(
            credential_id=credential_id,
            model=model,
            system=system,
            user=user,
            output_name=output_name,
            output_description=output_description,
            schema=schema,
            effort=effort,
            token_store=token_store,
            timeout_s=timeout_s,
        )
    if claude_oauth:
        return await _claude_structured_output_async(
            credential_id=credential_id,
            model=model,
            system=system,
            user=user,
            schema=schema,
            effort=effort,
            token_store=token_store,
            timeout_s=timeout_s,
            **({"output_token_limit": output_token_limit} if output_token_limit is not None else {}),
        )
    raise AssertionError("validated subscription auth mode was not dispatched")


def run_subscription_structured_output(
    *,
    task: str | None = None,
    provider: str,
    auth_mode: str,
    credential_id: str,
    model: str,
    system: str,
    user: str,
    output_name: str,
    output_description: str,
    schema: dict[str, Any],
    effort: str = "default",
    token_store: Any = None,
    timeout_s: float,
    output_token_limit: int | None = None,
) -> dict[str, Any]:
    """Synchronous facade for FastAPI worker-thread card routes."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(
            run_subscription_structured_output_async(
                task=task,
                provider=provider,
                auth_mode=auth_mode,
                credential_id=credential_id,
                model=model,
                system=system,
                user=user,
                output_name=output_name,
                output_description=output_description,
                schema=schema,
                effort=effort,
                token_store=token_store,
                timeout_s=timeout_s,
                **({"output_token_limit": output_token_limit} if output_token_limit is not None else {}),
            )
        )
    raise RuntimeError(
        "run_subscription_structured_output cannot run inside an active event loop; "
        "await run_subscription_structured_output_async instead"
    )
