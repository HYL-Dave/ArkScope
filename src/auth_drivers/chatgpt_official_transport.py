"""Public Responses transport for an explicit, verified ChatGPT registration."""

from __future__ import annotations

import base64
from functools import lru_cache
import re
from typing import Annotated, Any, Literal, get_args, get_origin

from src.model_credentials import DiscoveredModel
from src.sa.article_review_wire_schema import provider_schema
from .chatgpt_registration import RESOURCE, require_plan_permission
from .runtime_binding import pinned_auth_headers

NAMESPACE = 'arkscope'


def official_client(token: str, timeout_s: float = 300):
    from openai import AsyncOpenAI
    return AsyncOpenAI(api_key=token, base_url=RESOURCE, timeout=timeout_s, max_retries=0,
                       default_headers=pinned_auth_headers('openai', token))


def official_tools(tools: list[dict]) -> list[dict]:
    if any(tool.get('type') != 'function' for tool in tools):
        raise OfficialTransportError('unsupported_tool')
    return ([{'type': 'namespace', 'name': NAMESPACE,
              'description': 'ArkScope local tools', 'tools': tools}] if tools else [])


def official_error(raw: Any) -> str | None:
    """Read structured codes only; never classify provider-controlled prose."""
    if not isinstance(raw, dict):
        raw = getattr(raw, 'body', None)
    if not isinstance(raw, dict):
        return None
    error = raw.get('error')
    if not isinstance(error, dict):
        response = raw.get('response')
        error = response.get('error') if isinstance(response, dict) else raw
    if not isinstance(error, dict):
        return None
    code = error.get('code')
    return code if isinstance(code, str) and re.fullmatch(r'[a-z0-9_]{1,100}', code) else None


class OfficialTransportError(RuntimeError):
    def __init__(self, provider_code: str | None = None, *, status_code: int | None = None):
        self.provider_code = provider_code
        self.status_code = status_code
        self.code = provider_code or 'provider_call_failed'
        message = 'Official ChatGPT request failed; no alternate billing was used'
        if provider_code == 'subscription_sharing_usage_limit_exceeded':
            message = 'ChatGPT plan usage limit reached; check Manage usage'
        elif provider_code == 'subscription_sharing_usage_unavailable':
            message = 'ChatGPT usage could not be checked; retry later'
        elif provider_code == 'subscription_sharing_user_not_eligible':
            message = 'ChatGPT plan usage is not available for this account or workspace'
        elif provider_code in {'incomplete_response', 'invalid_tool_namespace', 'credential_changed'}:
            self.code = provider_code
            message = 'Official ChatGPT response was not committed or its identity changed'
        elif status_code == 401:
            self.code = 'reauth_required'
            message = 'Check the selected ChatGPT registration and plan permission'
        super().__init__(message)


def official_failure(raw: Any) -> dict:
    from .chatgpt_oauth_login import ChatGPTOAuthLoginError
    if isinstance(raw, ChatGPTOAuthLoginError):
        return {'code': 'reauth_required' if raw.reauth_required else raw.error_code or 'provider_call_failed',
                'error': 'Check the selected ChatGPT registration and plan permission'}
    error = (raw if isinstance(raw, OfficialTransportError) else
             OfficialTransportError(official_error(raw), status_code=getattr(raw, 'status_code', None)))
    return {'code': error.code, 'error': str(error)}


def response_history(items: list[dict]) -> list[dict]:
    # SDK model dumps synthesize absent optional fields as null. They are not
    # server output and some are invalid in subsequent Responses input items.
    return [{key: value for key, value in item.items() if value is not None} for item in items]


def require_current_registration(record, token_store, credential_id: str) -> None:
    current = token_store.load(provider='openai', auth_mode='chatgpt_oauth', credential_id=credential_id)
    if (current is None or not current.access_token or current.access_token != record.access_token
            or current.metadata != record.metadata):
        raise OfficialTransportError('credential_changed')
    require_plan_permission(current)


def require_tool_namespaces(output: list[dict]) -> None:
    if any(item.get('type') == 'function_call' and item.get('namespace') != NAMESPACE for item in output):
        raise OfficialTransportError('invalid_tool_namespace')


async def official_models(record) -> list[DiscoveredModel]:
    require_plan_permission(record)
    client = official_client(record.access_token, timeout_s=15)
    try:
        response = await client.get('/models', cast_to=dict)
        rows = response.get('models') if isinstance(response, dict) else None
        if not isinstance(rows, list) or len(rows) > 2048:
            raise OfficialTransportError('model_catalog_invalid')
        models, seen = [], set()
        for row in rows:
            if not isinstance(row, dict):
                raise OfficialTransportError('model_catalog_invalid')
            if row.get('visibility') != 'list':
                continue
            slug, label = row.get('slug'), row.get('display_name')
            if (not isinstance(slug, str) or not re.fullmatch(r'[A-Za-z0-9._:/-]{1,200}', slug)
                    or not isinstance(label, str) or not label or len(label) > 300 or slug in seen):
                raise OfficialTransportError('model_catalog_invalid')
            seen.add(slug)
            # Visibility is entitlement evidence, not a successful task canary.
            models.append(DiscoveredModel(id=slug, provider='openai', label=label, source='provider_api'))
        return models
    except OfficialTransportError:
        raise
    except Exception as exc:
        raise OfficialTransportError(official_error(exc), status_code=getattr(exc, 'status_code', None)) from None
    finally:
        await client.close()


def refresh_review_registration(binding, *, admission):
    """Re-read under the existing account lock before choosing the official path."""
    from datetime import datetime, timezone
    from .chatgpt_oauth_login import oauth_credential_lock, _runtime_observation_store
    from .chatgpt_sign_in import refresh_official_locked

    with oauth_credential_lock(binding.credential_id):
        admission()
        record = binding.token_store.load(provider="openai", auth_mode="chatgpt_oauth",
                                         credential_id=binding.credential_id)
        require_plan_permission(record)
        admission(record=record)
        return refresh_official_locked(credential_id=binding.credential_id, record=record,
            token_store=binding.token_store, observation_store=_runtime_observation_store(),
            now=datetime.now(timezone.utc))


def _review_envelope(response, *, model, schema, max_output_tokens, max_output_bytes, retain_answer=False):
    from pydantic import TypeAdapter
    from src.sa.article_review_route import Identifier, ReviewUnavailable, _json
    from .article_review_openai_api import _validate_response_structure
    from .structured_model_result import WebModelError, validate_output
    from src.sa.article_review_failures import classify_failure

    # Official registrations use public Responses, not the legacy Web model policy.
    status, text, usage = _validate_response_structure(response, model=model,
        max_output_tokens=max_output_tokens, max_output_bytes=max_output_bytes)
    request_id = TypeAdapter(Identifier | None).validate_python(response.id, strict=True)
    value = None
    if text is not None and not retain_answer:
        try:
            value = validate_output(text, schema)
        except WebModelError as exc:
            raise ReviewUnavailable("review_result_invalid", detail="siwc_output_validation",
                failure=classify_failure(exc)) from None
        if len(_json(value)) > max_output_bytes:
            raise ReviewUnavailable("review_result_limit", detail="siwc_value_bytes")
    envelope = dict(value=value, observed_model=response.model, status=status, refusal=status == "refused",
                    provider_request_id=request_id, usage=usage.model_dump())
    metadata = {**envelope, "value": None}
    if retain_answer:
        envelope["visible_output"] = text
        metadata["visible_output"] = None
    # Answer bytes are bounded above; serializing retained text escapes it again.
    if len(_json(metadata)) > 4096:
        raise ReviewUnavailable("review_result_limit", detail="siwc_envelope_bytes")
    return envelope


def _review_payload(wire, controls):
    """SIWC HTTP whitelist; the local output cap is not a supported wire field."""
    content = []
    for block in wire["content"]:
        if block["type"] == "text":
            content.append({"type": "input_text", "text": block["text"]})
        else:
            content.append({"type": "input_image", "detail": "original",
                "image_url": "data:image/png;base64," + base64.b64encode(block["data"]).decode("ascii")})
    return dict(model=controls["model"], reasoning={"effort": controls["effort"]},
        instructions=wire["system"], input=[{"role": "user", "content": content}],
        text={"format": {"type": "json_schema", "name": wire["response_schema"]["title"],
                         "strict": True, "schema": provider_schema(wire["response_schema"], adapter="chatgpt")}},
        tools=[], tool_choice="none", parallel_tool_calls=False, stream=True, store=False)


_SKIPPED_REVIEW_EVENT = object()


@lru_cache(maxsize=1)
def _review_event_types():
    from openai.types.responses import ResponseStreamEvent
    union = ResponseStreamEvent
    if get_origin(union) is Annotated:
        union = get_args(union)[0]
    return frozenset(kind for model in get_args(union)
        for field in [model.model_fields["type"]] if get_origin(field.annotation) is Literal
        for kind in get_args(field.annotation))


def _normalize_review_stream_output(client, *, notes, max_bytes):
    """Skip SDK-unknown notices only; known events still use strict parsing."""
    from openai.types.responses import ResponseStreamEvent
    from src.sa.article_review_route import ReviewUnavailable

    parse = client._process_response_data

    def parse_event(*, data, cast_to, response):
        from src.sa.article_review_diagnostics import current_diagnostics, observe_openai_item, observe_openai_response

        capture = current_diagnostics()
        if capture is not None and cast_to == ResponseStreamEvent and type(data) is dict:
            capture.mark_phase("provider_response")
            if data.get("type") in {"response.output_text.delta", "response.refusal.delta"}:
                capture.append_text(data.get("delta"))
            elif data.get("type") == "response.output_item.done":
                observe_openai_item(data.get("item"))
            elif data.get("type") in {"response.completed", "response.incomplete", "response.failed"}:
                observe_openai_response(data.get("response"))
        if (cast_to == ResponseStreamEvent and isinstance(data, dict)
                and type(data.get("type")) is str and data["type"] not in _review_event_types()):
            _inspect_review_terminal(data, max_bytes=max_bytes, secrets=())
            notes.add(data["type"])
            return _SKIPPED_REVIEW_EVENT
        if (isinstance(data, dict) and data.get("type") == "response.output_item.done"
                and type(data.get("output_index")) is not int):
            raise ReviewUnavailable("review_result_invalid", detail="siwc_done_index")
        if (isinstance(data, dict)
                and data.get("type") in {"response.completed", "response.incomplete", "response.failed"}
                and isinstance(data.get("response"), dict)
                and "output" in data["response"] and data["response"]["output"] is None):
            # The SDK requires a list. Only complete done items may later fill it;
            # missing fields and every other SDK validation rule stay unchanged.
            data = {**data, "response": {**data["response"], "output": []}}
        return parse(data=data, cast_to=cast_to, response=response)

    client._process_response_data = parse_event


def _inspect_review_terminal(response, *, max_bytes, secrets, reasoning_remaining=None):
    """Bound discarded fields and inspect strings without copying the full tree."""
    from openai.types.responses.response_reasoning_item import Content, ResponseReasoningItem, Summary
    from pydantic import BaseModel
    from src.sa.article_review_route import ReviewUnavailable

    remaining = max_bytes

    def visit(value, depth=0, reasoning=False):
        nonlocal remaining
        remaining -= 1
        if remaining < 0:
            raise ReviewUnavailable("review_result_limit", detail="siwc_tree_bytes")
        if depth > 64:
            raise ReviewUnavailable("review_result_limit", detail="siwc_tree_depth")
        if isinstance(value, str):
            if reasoning and reasoning_remaining is not None:
                if len(value) > reasoning_remaining[0]:
                    raise ReviewUnavailable("review_result_limit", detail="output_bytes")
                reasoning_remaining[0] -= len(value.encode("utf-8"))
                if reasoning_remaining[0] < 0:
                    raise ReviewUnavailable("review_result_limit", detail="output_bytes")
            else:
                if len(value) > remaining:
                    raise ReviewUnavailable("review_result_limit", detail="siwc_tree_bytes")
                remaining -= len(value.encode("utf-8"))
                if remaining < 0:
                    raise ReviewUnavailable("review_result_limit", detail="siwc_tree_bytes")
            if any(secret and secret in value for secret in secrets):
                raise ReviewUnavailable("review_result_invalid", detail="siwc_secret_echo")
        elif isinstance(value, (BaseModel, dict)):
            for key, item in (value if isinstance(value, BaseModel) else value.items()):
                visit(key, depth + 1)
                # Only typed reasoning payload gets extra room. Its metadata,
                # identifiers, unknown fields and structure keep the old budget.
                payload = (isinstance(value, ResponseReasoningItem)
                           and key in {"summary", "content", "encrypted_content"}) or (
                    reasoning and isinstance(value, (Summary, Content)) and key == "text")
                visit(item, depth + 1, reasoning=payload)
        elif isinstance(value, (list, tuple)):
            for item in value:
                visit(item, depth + 1, reasoning=reasoning)
        elif isinstance(value, int):
            # Conservative decimal length without allocating a large string.
            remaining -= 1 + value.bit_length() * 30103 // 100000 + (value < 0)
        elif isinstance(value, float):
            remaining -= len(repr(value))
        elif value is not None and not isinstance(value, float):
            raise ReviewUnavailable("review_result_invalid", detail="siwc_tree_type")
        if remaining < 0:
            raise ReviewUnavailable("review_result_limit", detail="siwc_tree_bytes")

    visit(response)
    return max_bytes - remaining


async def _consume_review_stream(stream, *, model, max_output_tokens, max_output_bytes,
                                 max_terminal_bytes, secrets):
    from openai.types.responses import Response
    from src.sa.article_review_route import ReviewUnavailable, _json
    from .article_review_openai_api import MAX_RESPONSE_OUTPUT_ITEMS, _validate_response_structure

    terminal = None
    visible_bytes = 0
    done_items = {}
    done_bytes = 0
    from src.llm_payload_limits import MAX_MODEL_PAYLOAD_BYTES

    done_reasoning_remaining = [MAX_MODEL_PAYLOAD_BYTES]
    async for event in stream:
        from src.sa.article_review_transport_archive import observe_payload_async
        await observe_payload_async("sdk", event)
        if event is _SKIPPED_REVIEW_EVENT:
            continue
        kind = event.type
        if kind == "error":
            from src.sa.article_review_failures import provider_failure
            error = {name: getattr(event, name, None) for name in ("type", "code", "param", "message")}
            raise ReviewUnavailable("review_transport_failed", failure=provider_failure(error, secrets=secrets))
        if kind in {"response.output_text.delta", "response.refusal.delta"}:
            if not isinstance(event.delta, str):
                raise ReviewUnavailable("review_result_invalid", detail="siwc_delta_type")
            if len(event.delta) > max_output_bytes - visible_bytes:
                raise ReviewUnavailable("review_result_limit", detail="siwc_visible_bytes")
            visible_bytes += len(event.delta.encode("utf-8"))
            if visible_bytes > max_output_bytes:
                raise ReviewUnavailable("review_result_limit", detail="siwc_visible_bytes")
        if kind == "response.output_item.done":
            if terminal is not None:
                raise ReviewUnavailable("review_result_invalid", detail="siwc_done_after_terminal")
            index = event.output_index
            if type(index) is not int or index < 0:
                raise ReviewUnavailable("review_result_invalid", detail="siwc_done_index")
            if index in done_items:
                raise ReviewUnavailable("review_result_invalid", detail="siwc_done_duplicate")
            if len(done_items) >= MAX_RESPONSE_OUTPUT_ITEMS:
                raise ReviewUnavailable("review_result_limit", detail="siwc_done_count")
            done_bytes += _inspect_review_terminal(event.item,
                max_bytes=max_terminal_bytes - done_bytes, secrets=secrets,
                reasoning_remaining=done_reasoning_remaining)
            done_items[index] = event.item
        if kind in {"response.completed", "response.incomplete", "response.failed"}:
            if terminal is not None:
                raise ReviewUnavailable("review_result_invalid", detail="siwc_terminal_duplicate")
            if not isinstance(event.response, Response):
                raise ReviewUnavailable("review_result_invalid", detail="siwc_terminal_type")
            if event.response.status != kind.removeprefix("response."):
                raise ReviewUnavailable("review_result_invalid", detail="siwc_terminal_status")
            _inspect_review_terminal(event.response, max_bytes=max_terminal_bytes, secrets=secrets,
                                     reasoning_remaining=[MAX_MODEL_PAYLOAD_BYTES])
            response = event.response
            if done_items:
                indices = sorted(done_items)
                if indices != list(range(len(done_items))):
                    raise ReviewUnavailable("review_result_invalid", detail="siwc_done_gap")
                output = [done_items[index] for index in indices]
                if response.output is None or response.output == []:
                    response = response.model_copy(update={"output": output})
                    _inspect_review_terminal(response, max_bytes=max_terminal_bytes, secrets=secrets,
                                             reasoning_remaining=[MAX_MODEL_PAYLOAD_BYTES])
                else:
                    # Both trees are bounded before serialization. JSON comparison
                    # also distinguishes metadata values such as true and 1.
                    if (not isinstance(response.output, list)
                            or _json([item.model_dump(mode="json") for item in response.output])
                            != _json([item.model_dump(mode="json") for item in output])):
                        raise ReviewUnavailable("review_result_invalid", detail="siwc_done_mismatch")
            _validate_response_structure(response, model=model,
                max_output_tokens=max_output_tokens, max_output_bytes=max_output_bytes)
            terminal = response
    # Do not commit at the first terminal: later errors/duplicate terminals
    # invalidate the stream. Deltas are never assembled into a substitute result.
    if terminal is None:
        raise ReviewUnavailable("review_result_invalid", detail="siwc_terminal_missing")
    return terminal


async def official_multimodal_output(*, binding, model, system, content, schema, effort,
                                    max_output_tokens, max_output_bytes, timeout_s,
                                    admission, transport=None, test_only=False) -> dict:
    """One official Responses call; injection is a trusted per-call client factory."""
    import asyncio
    from openai import APITimeoutError, AsyncOpenAI
    from src.sa.article_review_route import ReviewUnavailable, _json
    from src.sa.article_review_failures import StreamNoteCollector, classify_failure
    from .article_review_openai_api import _cancel, _close, record_cleanup
    from .subscription_structured_output import (
        SubscriptionStructuredOutputError, _run_sync_preflight, _remaining,
    )

    client = task = stream = None
    owner_error = cancelled_error = None
    secrets = ()
    notes = StreamNoteCollector()
    phase = "local_admission"
    closed = stream_closed = True
    deadline = asyncio.get_running_loop().time() + timeout_s
    try:
        if test_only and (transport is None or transport is AsyncOpenAI or isinstance(transport, AsyncOpenAI)):
            raise ReviewUnavailable("review_fake_client_required")
        admission()
        try:
            record = await _run_sync_preflight(lambda: refresh_review_registration(binding, admission=admission),
                deadline=deadline, label="ChatGPT registration")
        except SubscriptionStructuredOutputError as exc:
            if isinstance(exc.__cause__, asyncio.TimeoutError):
                raise ReviewUnavailable("review_timeout") from None
            raise
        require_plan_permission(record)
        secrets = (record.access_token, record.refresh_token, record.metadata.get("id_token"))
        from src.sa.article_review_transport_archive import add_capture_secrets, install_http_capture
        add_capture_secrets(secrets)
        from src.sa.article_review_diagnostics import current_diagnostics

        if current_diagnostics() is not None:
            current_diagnostics().add_secrets(secrets)
        notes.secrets = secrets
        admission(record=record)
        require_current_registration(record, binding.token_store, binding.credential_id)
        factory = transport if transport is not None else AsyncOpenAI
        client = factory(api_key=record.access_token, base_url=RESOURCE,
            default_headers=pinned_auth_headers("openai", record.access_token),
            organization="", project="", admin_api_key="", webhook_secret="",
            provider=None, workload_identity=None, timeout=timeout_s, max_retries=0,
            _strict_response_validation=True)
        if test_only and isinstance(client, AsyncOpenAI):
            raise ReviewUnavailable("review_fake_client_required")
        install_http_capture(client)
        if isinstance(client, AsyncOpenAI):
            _normalize_review_stream_output(client, notes=notes, max_bytes=max_output_bytes + 4096)

        async def dispatch():
            nonlocal stream
            # No await between the final registration/admission checks and SDK entry.
            wire, controls = admission(record=record)
            require_current_registration(record, binding.token_store, binding.credential_id)
            payload = _review_payload(wire, controls)
            stream = await client.responses.create(**payload, timeout=_remaining(deadline))
            # A Response may echo the admitted instructions and output schema.
            metadata_bytes = len(_json({"instructions": wire["system"], "text": payload["text"]})) + 4096
            return await _consume_review_stream(stream, model=model, max_output_tokens=max_output_tokens,
                max_output_bytes=max_output_bytes, max_terminal_bytes=max_output_bytes + metadata_bytes,
                secrets=(record.access_token, record.refresh_token, record.metadata.get("id_token")))

        task = asyncio.create_task(dispatch())
        phase = "transport"
        done, _ = await asyncio.wait({task}, timeout=_remaining(deadline))
        if not done:
            raise ReviewUnavailable("review_timeout")
        response = task.result()
        phase = "response_structure"
        require_current_registration(record, binding.token_store, binding.credential_id)
        checked_wire, _ = admission(record=record)
        result = _review_envelope(response, model=model, schema=schema,
            max_output_tokens=max_output_tokens, max_output_bytes=max_output_bytes,
            retain_answer=bool(checked_wire.get("completion")))
        if notes.snapshot():
            result["stream_notes"] = notes.snapshot()
        serialized = _json(result).decode("utf-8")
        if any(secret and secret in serialized for secret in (
                record.access_token, record.refresh_token, record.metadata.get("id_token"))):
            raise ReviewUnavailable("review_result_invalid", detail="siwc_secret_echo")
    except asyncio.CancelledError as exc:
        cancelled_error = exc
        raise
    except (APITimeoutError, asyncio.TimeoutError, TimeoutError) as exc:
        owner_error = ReviewUnavailable("review_timeout", failure=classify_failure(exc))
    except ReviewUnavailable as exc:
        allowed = {"review_fake_client_required", "review_pairing_changed", "review_live_admission_required",
                   "review_controls_unsupported", "review_timeout", "review_result_invalid", "review_result_limit"}
        owner_error = ReviewUnavailable(str(exc) if str(exc) in allowed else "review_transport_failed",
            failure=classify_failure(exc, phase=phase, secrets=secrets))
    except Exception as exc:
        owner_error = ReviewUnavailable("review_transport_failed",
            failure=classify_failure(exc, phase=phase, secrets=secrets))
    finally:
        try:
            if task is not None:
                await _cancel(task)
        finally:
            try:
                if stream is not None:
                    stream_closed = await _close(stream)
            finally:
                if client is not None:
                    closed = await _close(client)
                record_cleanup(owner_error or cancelled_error, task=task, closed=closed and stream_closed)
    # Raising outside the handler leaves no raw SDK exception in __context__.
    if owner_error is not None:
        owner_error.failure = notes.attach(owner_error.failure)
        raise owner_error from None
    if not closed or not stream_closed:
        error = ReviewUnavailable("review_cleanup_failed")
        error.failure = notes.attach(error.failure)
        raise error
    return result
