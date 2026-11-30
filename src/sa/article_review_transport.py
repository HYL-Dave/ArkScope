"""Shared one-dispatch contract for the four review adapters; no adapter factory."""

from __future__ import annotations

import asyncio
import json
from typing import Annotated, Literal, Protocol

from pydantic import Field, field_validator, model_validator

from src.llm_payload_limits import MAX_MODEL_PAYLOAD_BYTES
from src.agents.shared.output_boundary import OutputBoundaryError, OutputGuard, current_output_guard
from src.sa.article_review_failures import RateLimitObservation, ReviewFailure, StreamNotes, classify_failure, safe_failure
from src.sa.article_review_diagnostics import DiagnosticSummary, current_diagnostics, diagnostic_scope
from src.sa.article_review_comparison_delivery import MAX_WIRE_BYTES
from src.sa.article_review_route import (
    Identifier, ReviewPairing, ReviewRecord, ReviewRoute, ReviewUnavailable, ReviewUsage,
    _json, admit_review_payload, review_wire_payload, review_payload_preflight,
)


MAX_REVIEW_OUTPUT_BYTES = MAX_MODEL_PAYLOAD_BYTES


class ModelResult(ReviewRecord):
    schema_version: Literal[1]
    raw_json: Annotated[str, Field(max_length=MAX_REVIEW_OUTPUT_BYTES)] | None
    usage: ReviewUsage
    provider_request_id: Identifier | None
    refusal: bool
    status: Literal["completed", "invalid", "refused", "incomplete", "failed"]
    provenance: ReviewPairing
    rate_limit: RateLimitObservation | None = None
    stream_notes: StreamNotes | None = None
    delivery: Literal["tool", "text_json"] | None = None
    diagnostics: DiagnosticSummary | None = None
    visible_output: Annotated[str, Field(max_length=MAX_WIRE_BYTES)] | None = None
    failure: ReviewFailure | None = None

    @field_validator("raw_json")
    @classmethod
    def structured_value(cls, value):
        if value is None:
            return None
        raw = json.loads(value)
        if not isinstance(raw, dict):
            raise ReviewUnavailable("review_result_invalid", detail="result_json_object")
        encoded = _json(raw)
        if len(encoded) > MAX_REVIEW_OUTPUT_BYTES:
            raise ReviewUnavailable("review_result_limit", detail="result_json_bytes")
        return encoded.decode("utf-8")

    @model_validator(mode="after")
    def consistent_status(self):
        if (self.refusal != (self.status == "refused")
                or (self.status == "completed") != (self.raw_json is not None)
                or self.delivery is not None and self.status not in {"completed", "invalid"}
                or (self.status == "invalid") != (self.failure is not None)
                or self.status == "invalid" and self.visible_output is None
                or self.visible_output is not None and (self.status not in {"completed", "invalid"}
                    or len(self.visible_output.encode("utf-8")) > MAX_WIRE_BYTES)):
            raise ReviewUnavailable("review_result_invalid", detail="result_status")
        return self

    @property
    def raw_value(self) -> dict | None:
        return json.loads(self.raw_json) if self.raw_json is not None else None


class ReviewTransport(Protocol):
    async def run(self, *, route: ReviewRoute, request: dict) -> ModelResult: ...


def safe_delivery(value):
    """Only fixed transport metadata may cross the private report boundary."""
    if type(value) is not str or value not in {"tool", "text_json"}:
        return None
    try:
        OutputGuard().check(value)
        guard = current_output_guard()
        if guard is not None:
            guard.check(value)
    except OutputBoundaryError:
        return None
    return value


def _selected_secrets(route: ReviewRoute) -> tuple[str, ...]:
    binding = route.binding
    if binding.auth_mode == "api_key":
        return (binding._api_key,)
    record = binding.token_store.load(provider=binding.provider, auth_mode=binding.auth_mode,
                                      credential_id=binding.credential_id)
    return tuple(value for value in (getattr(record, "access_token", None),
                                    getattr(record, "refresh_token", None),
                                    getattr(record, "metadata", {}).get("id_token")) if value)


async def run_review_transport(*, route: ReviewRoute, request: dict, ceiling: dict,
                               transport: ReviewTransport, test_only: bool = False) -> ModelResult:
    from contextlib import nullcontext

    existing = current_diagnostics()
    scope = nullcontext(existing) if existing is not None else diagnostic_scope(
        requested_model=route.provenance.model)
    with scope as capture:
        measured = review_payload_preflight(route, request=request)
        kind = candidates = None
        if request["stage"] == "comparison":
            try:
                payload = json.loads(request["content"][0]["text"])
                kind = "event" if payload["context"].get("event") else "article"
                candidates = len(payload["dossiers"])
            except (ValueError, TypeError, KeyError, IndexError):
                pass  # Test-only payloads need not contain a canonical packet.
        capture.set_request(request_bytes=measured["context_bytes"], image_count=measured["images"],
                            comparison_kind=kind, candidate_count=candidates)
        capture.mark_phase("request")
        try:
            result = await _run_review_transport(route=route, request=request, ceiling=ceiling,
                transport=transport, test_only=test_only)
        except Exception as exc:
            failure = classify_failure(exc)
            code = str(exc) if isinstance(exc, ReviewUnavailable) else "review_transport_failed"
            error = ReviewUnavailable(code, failure=failure)
        else:
            return result.model_copy(update={"diagnostics": capture.summary()})
    raise error from None


async def _run_review_transport(*, route: ReviewRoute, request: dict, ceiling: dict,
                               transport: ReviewTransport, test_only: bool = False) -> ModelResult:
    """Admit once per dispatch, never retry or switch the injected transport.

    Concrete adapters must call review_wire_payload and review_transport_controls
    at their SDK boundary, declaring only enforceable parameter mappings, and
    apply timeout/retry/tool controls there. Unsupported controls are unavailable,
    never dropped. Timeout does not prove that the provider did not consume
    usage; the owner must preserve interrupted state.
    """
    admitted = admit_review_payload(route, request=request, ceiling=ceiling)
    review_wire_payload(route, request=admitted, test_only=test_only)
    secrets = ()
    result = None
    try:
        secrets = _selected_secrets(route)
        from src.sa.article_review_transport_archive import add_capture_secrets, observe_payload_async
        add_capture_secrets(secrets)
        current_diagnostics().add_secrets(secrets)
        result = await asyncio.wait_for(transport.run(route=route, request=admitted), timeout=route.timeout_s)
        await observe_payload_async("result", result)
        if not isinstance(result, ModelResult) or result.provenance != route.provenance:
            raise ReviewUnavailable("review_result_invalid", detail="transport_provenance")
        if result.raw_json is not None and len(result.raw_json.encode("utf-8")) > admitted["bounds"]["max_serialized_bytes"]:
            raise ReviewUnavailable("review_result_limit", detail="transport_bytes")
        serialized = result.model_dump_json()
        secrets = (*secrets, *_selected_secrets(route))
        current_diagnostics().add_secrets(secrets)
        if any(secret in serialized for secret in secrets):
            raise ReviewUnavailable("review_result_invalid", detail="transport_secret")
        return result
    except asyncio.CancelledError:
        raise
    except (asyncio.TimeoutError, TimeoutError) as exc:
        error = ReviewUnavailable("review_timeout", failure=classify_failure(exc))
    except ReviewUnavailable as exc:
        code = "review_controls_unsupported" if str(exc) == "review_controls_unsupported" else "review_transport_failed"
        error = ReviewUnavailable(code, failure=classify_failure(exc, secrets=secrets))
    except Exception as exc:
        error = ReviewUnavailable("review_transport_failed", failure=classify_failure(exc, secrets=secrets))
    # Raising after the handler detaches raw SDK exception messages and bodies.
    if isinstance(result, ModelResult) and result.stream_notes:
        error.failure = safe_failure({**error.failure.model_dump(exclude_none=True),
            "stream_notes": result.stream_notes}, secrets=secrets) or error.failure
    raise error from None
