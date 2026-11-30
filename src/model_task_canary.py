"""Bounded, task-aware model verification for the Settings Models surface.

The dispatcher deliberately has no research/thread persistence dependency. It
checks credential, auth-mode, model capability, and discovery visibility before
making one explicit provider call.
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel

from src.agents.shared.events import EventType
from src.auth_drivers.api_key_drivers import MissingCredentialError
from src.auth_drivers.factory import build_driver
from src.auth_drivers.probe_harness import redact
from src.auth_drivers.protocol import LLMRequest
from src.auth_drivers.subscription_structured_output import (
    SubscriptionStructuredOutputError,
    run_subscription_structured_output_async,
)
from src.model_capabilities import (
    registered_model_for,
    capability_for,
    model_auth_admission_detail,
    model_entitlement_admission_detail,
    model_execution_admission_detail,
)
from src.model_credentials import resolve_active_credential, test_model
from src.model_discovery_cache import ModelDiscoveryCache
from src.model_effective import task_capability_ok
from src.model_routing import model_provider

_CARD_TASKS = frozenset({"card_synthesis", "card_translation", "sa_review_summary"})


def _official_usage_reason(code):
    return {
        'subscription_sharing_usage_limit_exceeded': 'subscription_sharing_usage_limit_exceeded',
        'subscription_sharing_usage_unavailable': 'subscription_usage_unavailable',
    }.get(code)


class TaskModelTestResult(BaseModel):
    task: str
    provider: str
    model: str
    effort: str
    auth_mode: str | None
    credential_id: str | None
    status: Literal["ok", "error", "unsupported"]
    error_code: str | None = None
    latency_ms: int | None = None
    tested_at: str
    fallback_effort: str | None = None
    warning: str | None = None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_text(value: Any) -> str | None:
    if value is None:
        return None
    return redact(str(value))[:500]


def _result(
    *,
    task: str,
    provider: str,
    model: str,
    effort: str,
    active: Any,
    status: Literal["ok", "error", "unsupported"],
    error_code: str | None = None,
    latency_ms: int | None = None,
    fallback_effort: str | None = None,
    warning: Any = None,
) -> TaskModelTestResult:
    return TaskModelTestResult(
        task=task,
        provider=provider,
        model=model,
        effort=effort,
        auth_mode=getattr(active, "auth_mode", None),
        credential_id=getattr(active, "credential_id", None),
        status=status,
        error_code=error_code,
        latency_ms=latency_ms,
        tested_at=_now(),
        fallback_effort=fallback_effort,
        warning=_safe_text(warning),
    )


def _auth_veto(task: str, provider: str, auth_mode: str) -> str | None:
    if auth_mode == "api_key_pool":
        return "task_test_unsupported"
    if task in _CARD_TASKS or task == "lifecycle_investigation":
        if auth_mode == "api_key":
            return None
        if provider == "openai" and auth_mode == "chatgpt_oauth":
            return None
        if provider == "anthropic" and auth_mode == "claude_code_oauth":
            return None
        return "task_auth_mode_unsupported"
    if task == "ai_research":
        if auth_mode == "api_key":
            return None
        if provider == "openai" and auth_mode == "chatgpt_oauth":
            return None
        if provider == "anthropic" and auth_mode == "claude_code_oauth":
            return "task_test_unsupported"
        return "task_test_unsupported"
    return "task_test_unsupported"


async def _run_subscription_card_canary(
    *,
    task: str,
    provider: str,
    model: str,
    effort: str,
    active: Any,
    token_store: Any,
    timeout_s: float,
) -> TaskModelTestResult:
    started = time.perf_counter()
    schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {"ok": {"type": "boolean"}},
        "required": ["ok"],
    }
    try:
        # The sync FastAPI route owns one short-lived asyncio.run() loop. Await the
        # provider adapter in that loop; never create a second executor/session.
        payload = await run_subscription_structured_output_async(
            task=task,
            provider=provider,
            auth_mode=active.auth_mode,
            credential_id=active.credential_id,
            model=model,
            system=(
                "This is a bounded structured-output availability check. "
                "Return the requested object and do not use any other tool."
            ),
            user="Return ok=true.",
            output_name="emit_check",
            output_description="Emit the bounded availability result.",
            schema=schema,
            effort=effort,
            token_store=token_store,
            timeout_s=timeout_s,
        )
        if payload.get("ok") is not True:
            raise SubscriptionStructuredOutputError(
                "provider_call_failed",
                "Subscription card canary returned an unexpected payload.",
            )
        return _result(
            task=task,
            provider=provider,
            model=model,
            effort=effort,
            active=active,
            status="ok",
            latency_ms=round((time.perf_counter() - started) * 1000),
        )
    except SubscriptionStructuredOutputError as exc:
        exposed_codes = frozenset(
            {
                "context_window_exceeded",
                "protocol_incompatible",
                "protocol_resource_exhausted",
                "reauth_required",
                "subscription_usage_unavailable",
                "timeout",
                "version_incompatible",
            }
        )
        code = _official_usage_reason(exc.code) or (exc.code if exc.code in exposed_codes else "provider_call_failed")
        return _result(
            task=task,
            provider=provider,
            model=model,
            effort=effort,
            active=active,
            status="error",
            error_code=code,
            latency_ms=round((time.perf_counter() - started) * 1000),
            warning=exc,
        )
    except asyncio.TimeoutError:
        return _result(
            task=task,
            provider=provider,
            model=model,
            effort=effort,
            active=active,
            status="error",
            error_code="provider_call_failed",
            latency_ms=round((time.perf_counter() - started) * 1000),
            warning=f"Model test timed out after {timeout_s:g} seconds.",
        )
    except Exception as exc:  # noqa: BLE001 - endpoint never returns a bare 500
        return _result(
            task=task,
            provider=provider,
            model=model,
            effort=effort,
            active=active,
            status="error",
            error_code="provider_call_failed",
            latency_ms=round((time.perf_counter() - started) * 1000),
            warning=exc,
        )


async def _run_oauth_canary(
    *,
    task: str,
    provider: str,
    model: str,
    effort: str,
    active: Any,
    store: Any,
    token_store: Any,
    timeout_s: float,
) -> TaskModelTestResult:
    started = time.perf_counter()
    stream = None
    try:
        credential = store.get(active.credential_id)
        if credential is None:
            return _result(
                task=task, provider=provider, model=model, effort=effort,
                active=active, status="error", error_code="missing_active_credential",
                warning="The active OAuth credential no longer exists.",
            )
        driver_timeout = min(max(float(timeout_s), 0.001), 45.0)
        driver = build_driver(
            provider=provider,
            auth_mode=active.auth_mode,
            credential=credential,
            token_store=token_store,
            registry=None,
            dal=None,
            max_turns=1,
            timeout_s=driver_timeout,
        )
        request = LLMRequest(
            model=model,
            instructions="This is a bounded availability check. Reply with exactly OK.",
            input_messages=[{"role": "user", "content": "Reply with exactly OK."}],
            reasoning_effort=None if effort == "default" else effort,
            max_output_tokens=16,
            tools=[],
        )
        stream = driver.stream_llm(request)

        async def consume():
            async for event in stream:
                if event.type in {EventType.tool_start, EventType.tool_end}:
                    return "unsupported", "task_test_unsupported", (
                        "The model attempted to use a tool during the bounded test."
                    )
                if event.type == EventType.error:
                    code = event.data.get("code")
                    error_code = _official_usage_reason(code) or (
                        "reauth_required" if code == "reauth_required" else "provider_call_failed")
                    detail = event.data.get("error") or event.data.get("message") or "Provider call failed."
                    return "error", error_code, detail
                if event.type == EventType.done:
                    return "ok", None, None
            return "error", "provider_call_failed", "Provider stream ended without a terminal result."

        status, error_code, warning = await asyncio.wait_for(consume(), timeout=timeout_s)
        return _result(
            task=task, provider=provider, model=model, effort=effort,
            active=active, status=status, error_code=error_code,
            latency_ms=round((time.perf_counter() - started) * 1000), warning=warning,
        )
    except MissingCredentialError as exc:
        return _result(
            task=task, provider=provider, model=model, effort=effort,
            active=active, status="error", error_code="reauth_required",
            latency_ms=round((time.perf_counter() - started) * 1000), warning=exc,
        )
    except asyncio.TimeoutError:
        return _result(
            task=task, provider=provider, model=model, effort=effort,
            active=active, status="error", error_code="provider_call_failed",
            latency_ms=round((time.perf_counter() - started) * 1000),
            warning=f"Model test timed out after {timeout_s:g} seconds.",
        )
    except Exception as exc:  # noqa: BLE001 - endpoint must return a classified result
        return _result(
            task=task, provider=provider, model=model, effort=effort,
            active=active, status="error", error_code="provider_call_failed",
            latency_ms=round((time.perf_counter() - started) * 1000), warning=exc,
        )
    finally:
        closer = getattr(stream, "aclose", None)
        if closer is not None:
            try:
                await closer()
            except Exception:  # noqa: BLE001 - teardown cannot replace the classified result
                pass


async def dispatch_task_model_test(
    *,
    task: str,
    provider: str,
    model: str,
    effort: str,
    store: Any,
    token_store: Any,
    timeout_s: float = 45.0,
) -> TaskModelTestResult:
    """Reject unset or product-retired models before credential resolution."""
    if not model.strip():
        return _result(
            task=task, provider=provider, model=model, effort=effort,
            active=None, status="unsupported", error_code="model_required",
        )
    capability = registered_model_for(model)
    if capability is None or not capability.new_execution_allowed:
        return _result(
            task=task, provider=provider, model=model, effort=effort,
            active=None, status="unsupported",
            error_code="model_not_in_registry" if capability is None else "model_retired",
        )
    active = resolve_active_credential(
        provider,
        store,
        token_store=token_store,
        include_env=False,
    )
    if active is None or active.provider != provider:
        return _result(
            task=task, provider=provider, model=model, effort=effort,
            active=None, status="error", error_code="missing_active_credential",
            warning="No active credential is configured for this provider.",
        )

    auth_error = _auth_veto(task, provider, active.auth_mode)
    if auth_error is not None:
        return _result(
            task=task, provider=provider, model=model, effort=effort,
            active=active, status="unsupported", error_code=auth_error,
        )

    if task == "lifecycle_investigation":
        from src.model_routing import task_route_admission_detail

        detail = task_route_admission_detail(
            provider, model, effort, task=task, auth_mode=active.auth_mode,
        )
        if detail is not None:
            return _result(
                task=task, provider=provider, model=model, effort=effort,
                active=active, status="unsupported", error_code=detail["code"],
            )
    inferred_provider = model_provider(model)
    if inferred_provider is not None and inferred_provider != provider:
        return _result(
            task=task, provider=provider, model=model, effort=effort,
            active=active, status="unsupported", error_code="task_capability_missing",
        )

    execution_detail = model_execution_admission_detail(
        model,
        task=task,
        auth_mode=active.auth_mode,
        plan_type=active.plan_type,
    )
    if (
        execution_detail is not None
        and execution_detail["code"] != "subscription_plan_unverified"
    ):
        return _result(
            task=task,
            provider=provider,
            model=model,
            effort=effort,
            active=active,
            status="unsupported",
            error_code=execution_detail["code"],
        )
    if capability is not None and (
        capability.provider != provider or not task_capability_ok(task, capability)
    ):
        return _result(
            task=task, provider=provider, model=model, effort=effort,
            active=active, status="unsupported", error_code="task_capability_missing",
        )

    auth_detail = model_auth_admission_detail(model, active.auth_mode)
    if auth_detail is not None:
        return _result(
            task=task,
            provider=provider,
            model=model,
            effort=effort,
            active=active,
            status="unsupported",
            error_code=auth_detail["code"],
        )

    try:
        scope = ModelDiscoveryCache(store.db_path).get(
            provider=provider,
            auth_mode=active.auth_mode,
            credential_id=active.credential_id,
            secret_fingerprint=active.secret_fingerprint,
        )
    except Exception as exc:  # noqa: BLE001 - no billed call when visibility is unknown
        return _result(
            task=task, provider=provider, model=model, effort=effort,
            active=active, status="error", error_code="discovery_unavailable", warning=exc,
        )
    model_visible = any(item.model_id == model for item in scope.models)
    entitlement_detail = model_entitlement_admission_detail(
        model,
        auth_mode=active.auth_mode,
        discovery_status=scope.status,
        discovered_model_ids={item.model_id for item in scope.models},
    )
    if entitlement_detail is not None:
        return _result(
            task=task,
            provider=provider,
            model=model,
            effort=effort,
            active=active,
            status="unsupported",
            error_code=entitlement_detail["code"],
        )
    if scope.status == "ok" and not model_visible:
        return _result(
            task=task, provider=provider, model=model, effort=effort,
            active=active, status="unsupported", error_code="model_not_visible",
        )

    if task == "lifecycle_investigation":
        return await _run_lifecycle_canary(
            task=task, provider=provider, model=model, effort=effort,
            active=active, store=store, token_store=token_store, timeout_s=timeout_s,
        )

    if active.auth_mode == "api_key":
        raw = test_model(
            provider,
            model,
            effort=effort,
            include_env=False,
            credential_id=active.credential_id,
            store=store,
        )
        if raw.status == "ok":
            return _result(
                task=task, provider=provider, model=model, effort=effort,
                active=active, status="ok", latency_ms=raw.latency_ms,
                fallback_effort=raw.fallback_effort, warning=raw.warning,
            )
        code = (
            "missing_active_credential"
            if raw.status == "missing_credential"
            else "provider_call_failed"
        )
        return _result(
            task=task, provider=provider, model=model, effort=effort,
            active=active, status="error", error_code=code,
            latency_ms=raw.latency_ms, fallback_effort=raw.fallback_effort,
            warning=raw.error or raw.warning,
        )

    if task in _CARD_TASKS:
        return await _run_subscription_card_canary(
            task=task,
            provider=provider,
            model=model,
            effort=effort,
            active=active,
            token_store=token_store,
            timeout_s=timeout_s,
        )

    return await _run_oauth_canary(
        task=task,
        provider=provider,
        model=model,
        effort=effort,
        active=active,
        store=store,
        token_store=token_store,
        timeout_s=timeout_s,
    )


async def _run_lifecycle_canary(
    *, task: str, provider: str, model: str, effort: str, active: Any,
    store: Any, token_store: Any, timeout_s: float,
) -> TaskModelTestResult:
    """A schema check, not an investigation; reuse the selected task transport."""
    from src.auth_drivers.lifecycle_web_dispatch import call_lifecycle_web_model
    from src.auth_drivers.lifecycle_web_models import (
        ModelCall, WebModelError, resolve_web_credential, validate_output,
    )
    from src.security_lifecycle_web_contract import RunControl, validate_selection

    started = time.perf_counter()
    try:
        selection = validate_selection(provider, active.auth_mode, model, active.credential_id)
        credential = resolve_web_credential(selection, store=store, token_store=token_store)
        capability = capability_for(model)
        schema = {
            "type": "object", "additionalProperties": False,
            "properties": {"ok": {"type": "boolean"}}, "required": ["ok"],
        }
        call = ModelCall(
            selection=selection, call_id="connection-check", phase="analysis",
            prompt="Return the requested object with ok=true. Do not search or use tools.",
            output_schema=schema, effort=effort,
            output_token_limit=(
                min(8192, capability.max_output) if active.auth_mode == "api_key" and capability.max_output else None
            ),
            max_search_uses=1, timeout_seconds=timeout_s,
        )
        control = RunControl(selection=selection, max_model_requests=1)
        reply = await call_lifecycle_web_model(call, credential, control)
        validate_output(reply.output, schema)
        if (reply.output.get("ok") is not True
                or control.model_requests != 1
                or control.terminal_statuses != {call.call_id: "completed"}
                or any(control.observed_web_actions.values())):
            raise WebModelError("model_result_incomplete")
        return _result(
            task=task, provider=provider, model=model, effort=effort,
            active=active, status="ok", latency_ms=round((time.perf_counter() - started) * 1000),
        )
    except Exception as exc:  # noqa: BLE001 - no fallback or provider text in the response
        code = getattr(exc, "code", None)
        public_code = code if code in {
            "reauth_required", "context_window_exceeded", "timeout", "version_incompatible",
            "protocol_incompatible", "subscription_usage_unavailable",
        } else "provider_call_failed"
        return _result(
            task=task, provider=provider, model=model, effort=effort,
            active=active, status="error", error_code=public_code,
            latency_ms=round((time.perf_counter() - started) * 1000),
        )
