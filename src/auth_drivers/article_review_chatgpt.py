"""Exact-pair article review through an official ChatGPT registration only."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Callable

from openai import AsyncOpenAI

from src.openai_response_validation import require_response_model
from src.sa.article_review_failures import classify_failure, safe_failure
from src.sa.article_review_route import (
    ADAPTER_VERSIONS, TASK, ReviewRoute, ReviewUnavailable, ReviewUsage, require_review_sdk,
    review_transport_controls, review_wire_payload,
)
from src.sa.article_review_transport import ModelResult, _selected_secrets
from .subscription_structured_output import run_subscription_multimodal_output_async

SUPPORTED_PARAMETERS = frozenset({"effort", "max_output_tokens"})


class ChatGPTReviewTransport:
    def __init__(self, *, transport: Callable | None = None, test_only: bool = False):
        if test_only and (transport is None or transport is AsyncOpenAI or isinstance(transport, AsyncOpenAI)):
            raise ReviewUnavailable("review_fake_client_required")
        self._transport = transport
        self._test_only = test_only

    async def run(self, *, route: ReviewRoute, request: dict) -> ModelResult:
        secrets = ()
        envelope = None
        phase = "local_admission"
        try:
            pair = route.provenance
            require_review_sdk(pair)
            if (pair.adapter, pair.adapter_version, pair.provider, pair.auth_mode,
                    pair.sdk_package) != ("chatgpt", ADAPTER_VERSIONS["chatgpt"], "openai", "chatgpt_oauth", "openai"):
                raise ReviewUnavailable("review_pairing_changed")

            def admission():
                wire = review_wire_payload(route, request=request, test_only=self._test_only)
                controls = review_transport_controls(route, request=request,
                    supported_parameters=SUPPORTED_PARAMETERS, test_only=self._test_only)
                return route, wire, controls

            _, wire, controls = admission()

            def transport_admission():
                admitted_route, admitted_wire, admitted_controls = admission()
                retained = {key: admitted_wire[key] for key in ("system", "content", "response_schema")}
                if "completion" in admitted_wire:
                    retained["completion"] = admitted_wire["completion"]
                return admitted_route, retained, admitted_controls

            from src.sa.article_review_delivery import wire_output_limit
            stage = request["stage"]
            limit = wire_output_limit(stage, request["bounds"]["max_serialized_bytes"])
            secrets = _selected_secrets(route)
            phase = "transport"
            envelope = await run_subscription_multimodal_output_async(task=TASK, binding=route.binding,
                model=controls["model"], system=wire["system"], content=tuple(wire["content"]),
                schema=wire["response_schema"], effort=controls["effort"], timeout_s=route.timeout_s,
                max_output_tokens=controls["max_output_tokens"], max_output_bytes=limit,
                admission=transport_admission, transport=self._transport, test_only=self._test_only,
                **({"completion": wire["completion"]} if "completion" in wire else {}))
            phase = "response_structure"
            from src.sa.article_review_diagnostics import observe_envelope

            observe_envelope(envelope)
            optional = {"stream_notes"} | ({"visible_output"} if wire.get("completion") else set())
            if type(envelope) is not dict or set(envelope) - optional != {
                    "value", "observed_model", "status", "refusal", "provider_request_id", "usage"}:
                raise ReviewUnavailable("review_result_invalid", detail="chatgpt_envelope")
            try:
                require_response_model(SimpleNamespace(model=envelope["observed_model"]), controls["model"])
            except RuntimeError:
                raise ReviewUnavailable("review_transport_failed", detail="model_mismatch") from None
            raw_json = None
            if envelope["value"] is not None:
                from src.sa.article_review_delivery import decode_result

                raw_json = decode_result(envelope["value"], wire=wire, stage=stage, limit=limit)
            usage = ReviewUsage.model_validate(envelope["usage"])
            if usage.output_tokens is not None and usage.output_tokens > controls["max_output_tokens"]:
                raise ReviewUnavailable("review_result_limit", detail="chatgpt_usage_limit")
            if wire.get("completion") and envelope["status"] == "completed":
                from src.sa.article_review_completion import terminal_delivery
                from src.auth_drivers.article_review_openai_api import _unique_object, _invalid_constant
                from src.sa.article_review_delivery import decode_result
                import json

                def decode():
                    try:
                        value = json.loads(envelope["visible_output"], object_pairs_hook=_unique_object,
                                           parse_constant=_invalid_constant)
                    except ReviewUnavailable:
                        raise
                    except (ValueError, RecursionError):
                        raise ReviewUnavailable("review_result_invalid", detail="json_invalid") from None
                    if type(value) is not dict:
                        raise ReviewUnavailable("review_result_invalid", detail="json_object")
                    return decode_result(value, wire=wire, stage=stage, limit=limit)

                result = terminal_delivery(wire=wire, stage=stage, limit=limit,
                    visible=envelope.get("visible_output"), decode=decode, usage=usage,
                    provider_request_id=envelope["provider_request_id"], provenance=pair,
                    stream_notes=envelope.get("stream_notes"))
            else:
                result = ModelResult(schema_version=1, raw_json=raw_json, usage=usage,
                    provider_request_id=envelope["provider_request_id"], refusal=envelope["refusal"],
                    status=envelope["status"], provenance=pair, stream_notes=envelope.get("stream_notes"))
            if any(secret in result.model_dump_json() for secret in (*secrets, *_selected_secrets(route))):
                raise ReviewUnavailable("review_result_invalid", detail="chatgpt_output_secret")
            return result
        except asyncio.CancelledError:
            raise
        except ReviewUnavailable as exc:
            allowed = {"review_sdk_incompatible", "review_fake_client_required", "review_pairing_changed", "review_live_admission_required",
                "review_controls_unsupported", "review_timeout", "review_result_invalid", "review_result_limit",
                "review_cleanup_failed"}
            error = ReviewUnavailable(str(exc) if str(exc) in allowed else "review_transport_failed",
                failure=classify_failure(exc, phase=phase, secrets=secrets))
        except Exception as exc:
            error = ReviewUnavailable("review_transport_failed",
                failure=classify_failure(exc, phase=phase, secrets=secrets))
        if type(envelope) is dict and envelope.get("stream_notes"):
            error.failure = safe_failure({**error.failure.model_dump(exclude_none=True),
                "stream_notes": envelope["stream_notes"]}, secrets=secrets) or error.failure
        raise error from None
