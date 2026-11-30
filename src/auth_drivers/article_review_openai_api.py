"""One-shot, admitted OpenAI Responses transport for article review.

The optional ``client`` is a per-call client factory with AsyncOpenAI's keyword
options. Only an explicitly injected fake factory may use fixture admission.
No account lookup, receipt creation, response repair or source writes occur here.
"""

from __future__ import annotations

from src.sa.article_review_wire_schema import provider_schema

import asyncio
import base64
from itertools import chain
import json
from typing import Callable

from openai import APITimeoutError, AsyncOpenAI
from openai.types.responses import Response
from openai.types.responses.response_reasoning_item import ResponseReasoningItem
from pydantic import ValidationError

from src.llm_payload_limits import MAX_MODEL_PAYLOAD_BYTES
from src.auth_drivers.runtime_binding import api_key_client_options
from src.openai_response_validation import require_response_model
from src.sa.article_review_failures import classify_failure
from src.sa.article_review_route import (
    ADAPTER_VERSIONS, ReviewRoute, ReviewUnavailable, ReviewUsage, require_review_sdk,
    review_transport_controls, review_wire_payload,
)
from src.sa.article_review_transport import ModelResult
from src.sa.article_review_transport_archive import install_http_capture, observe_payload_async

SUPPORTED_PARAMETERS = frozenset({"effort", "max_output_tokens"})
CLEANUP_TIMEOUT_S = 1.0
# Reasoning can be split into hundreds of items; byte limits remain independent.
MAX_RESPONSE_OUTPUT_ITEMS = 4096


def _payload(wire, controls, timeout_s):
    content = []
    for block in wire["content"]:
        if block["type"] == "text":
            content.append({"type": "input_text", "text": block["text"]})
        else:
            content.append({"type": "input_image", "detail": "original",
                "image_url": "data:image/png;base64," + base64.b64encode(block["data"]).decode("ascii")})
    return dict(model=controls["model"], reasoning={"effort": controls["effort"]},
        max_output_tokens=controls["max_output_tokens"], instructions=wire["system"],
        input=[{"role": "user", "content": content}],
        text={"format": {"type": "json_schema", "name": wire["response_schema"]["title"],
                         "strict": True, "schema": provider_schema(wire["response_schema"], adapter="openai_api")}},
        tools=[], tool_choice="none", parallel_tool_calls=False, stream=False,
        store=False, background=False, truncation="disabled", timeout=timeout_s)


def _unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ReviewUnavailable("review_result_invalid", detail="json_duplicate_key")
        value[key] = item
    return value


def _invalid_constant(_):
    raise ReviewUnavailable("review_result_invalid", detail="json_nonfinite")


def _validate_response_structure(response, *, model, max_output_tokens, max_output_bytes):
    """Shared public Responses state machine; channel wrappers own final results."""
    from src.sa.article_review_diagnostics import observe_openai_response

    observe_openai_response(response)
    if not isinstance(response, Response) or response.object != "response":
        raise ReviewUnavailable("review_result_invalid", detail="response_object")
    try:
        require_response_model(response, model)
    except RuntimeError:
        raise ReviewUnavailable("review_transport_failed", detail="model_mismatch") from None
    status = response.status
    if status not in ("completed", "incomplete", "failed"):
        raise ReviewUnavailable("review_result_invalid", detail="response_status")
    if status == "completed" and (response.error is not None or response.incomplete_details is not None):
        raise ReviewUnavailable("review_result_invalid", detail="response_terminal_conflict")
    usage = response.usage
    try:
        normalized_usage = ReviewUsage(input_tokens=getattr(usage, "input_tokens", None),
            output_tokens=getattr(usage, "output_tokens", None), image_tokens=None, cost_usd=None)
    except ValidationError:
        raise ReviewUnavailable("review_result_invalid", detail="usage_invalid") from None
    if normalized_usage.output_tokens is not None and normalized_usage.output_tokens > max_output_tokens:
        raise ReviewUnavailable("review_result_limit", detail="usage_over_limit")
    output = response.output
    if not isinstance(output, list) or len(output) > MAX_RESPONSE_OUTPUT_ITEMS:
        raise ReviewUnavailable("review_result_invalid", detail="output_shape")
    messages = []
    reasoning_bytes = reasoning_metadata_bytes = text_bytes = 0
    for item in output:
        if item.type == "reasoning":
            if (not isinstance(item, ResponseReasoningItem)
                    or item.status not in (None, "completed") or messages):
                raise ReviewUnavailable("review_result_invalid", detail="reasoning_item")
            encoded_reasoning = 0
            for value in chain(
                (item.encrypted_content,) if item.encrypted_content is not None else (),
                (part.text for part in item.summary),
                (part.text for part in item.content or ()),
            ):
                if type(value) is not str:
                    raise ReviewUnavailable("review_result_invalid", detail="reasoning_item")
                reasoning_bytes += len(value.encode("utf-8"))
                if reasoning_bytes > MAX_MODEL_PAYLOAD_BYTES:
                    raise ReviewUnavailable("review_result_limit", detail="output_bytes")
                # Keep quotes/structure in metadata; only typed text gets escape headroom.
                encoded_reasoning += len(json.dumps(value, ensure_ascii=False).encode("utf-8")) - 2
            reasoning_metadata_bytes += len(item.model_dump_json().encode("utf-8")) - encoded_reasoning
        elif item.type == "message":
            if (item.role != "assistant" or item.status != "completed"
                    or getattr(item, "phase", None) not in (None, "final_answer")
                    or not isinstance(item.content, list) or len(item.content) != 1):
                raise ReviewUnavailable("review_result_invalid", detail="message_shape")
            block = item.content[0]
            if block.type == "output_text":
                value = block.text
                if block.annotations:
                    raise ReviewUnavailable("review_result_invalid", detail="message_annotations")
            elif block.type == "refusal":
                value = block.refusal
            else:
                raise ReviewUnavailable("review_result_invalid", detail="message_content_type")
            if type(value) is not str:
                raise ReviewUnavailable("review_result_invalid", detail="message_text_type")
            text_bytes += len(value.encode("utf-8"))
            messages.append(block)
        else:
            # No output tool, search, callback or action item is authorized.
            raise ReviewUnavailable("review_result_invalid", detail="unexpected_item_type")
        # Reasoning remains bounded, but cannot consume the structured answer's allowance.
        if (reasoning_bytes > MAX_MODEL_PAYLOAD_BYTES or reasoning_metadata_bytes > MAX_MODEL_PAYLOAD_BYTES
                or text_bytes > max_output_bytes):
            raise ReviewUnavailable("review_result_limit", detail="output_bytes")
    if len(messages) > 1 or (status == "completed" and len(messages) != 1):
        raise ReviewUnavailable("review_result_invalid", detail="message_count")
    text = None
    if status == "completed":
        block = messages[0]
        if block.type == "refusal":
            status = "refused"
        else:
            text = block.text
    return status, text, normalized_usage


def _parse_response(response, *, route, stage, limit, wire, controls):
    status, text, normalized_usage = _validate_response_structure(response, model=controls["model"],
        max_output_tokens=controls["max_output_tokens"], max_output_bytes=limit)
    raw_json = None
    def decode():
        try:
            raw = json.loads(text, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
        except ReviewUnavailable:
            raise
        except (ValueError, RecursionError) as exc:
            from src.sa.article_review_diagnostics import observe_error

            observe_error(exc, phase="json_parse")
            raise ReviewUnavailable("review_result_invalid", detail="json_invalid") from None
        if type(raw) is not dict:
            raise ReviewUnavailable("review_result_invalid", detail="json_object")
        from src.sa.article_review_delivery import decode_result

        return decode_result(raw, wire=wire, stage=stage, limit=limit)

    if text is not None:
        from src.sa.article_review_completion import terminal_delivery

        result = terminal_delivery(wire=wire, stage=stage, limit=limit, visible=text, decode=decode,
            usage=normalized_usage, provider_request_id=response.id, provenance=route.provenance)
    else:
        result = ModelResult(schema_version=1, raw_json=raw_json, usage=normalized_usage,
            provider_request_id=response.id, refusal=status == "refused", status=status, provenance=route.provenance)
    if route.binding._api_key in result.model_dump_json():
        raise ReviewUnavailable("review_result_invalid", detail="output_secret")
    return result


def _consume(task):
    if not task.cancelled():
        task.exception()


async def _cancel(task):
    if task.done():
        _consume(task)
        return
    task.cancel()
    try:
        await asyncio.wait({task}, timeout=CLEANUP_TIMEOUT_S)
    finally:
        if not task.done():
            task.cancel()
        task.add_done_callback(_consume)


async def _close(client):
    task = None
    try:
        task = asyncio.create_task(client.close())
        done, _ = await asyncio.wait({task}, timeout=CLEANUP_TIMEOUT_S)
        if not done:
            return False
        task.result()
        return True
    except Exception:
        return False
    finally:
        if task is not None:
            if not task.done():
                task.cancel()
            task.add_done_callback(_consume)


def record_cleanup(error, *, task, closed):
    """Carry positive local cleanup proof through cancellation/timeout wrappers."""
    if error is None:
        return
    from src.sa.article_review_failures import ReviewFailure, safe_failure

    failure = safe_failure(getattr(error, "failure", None)) or ReviewFailure(kind="transport")
    confirmed = closed and (task is None or task.done()) and not failure.cleanup_failed
    error.failure = failure.model_copy(update={
        "cleanup_confirmed": True if confirmed else None,
        "cleanup_failed": None if confirmed else True})


class OpenAIReviewTransport:
    def __init__(self, *, client: Callable | None = None, test_only: bool = False):
        if test_only and (client is None or client is AsyncOpenAI or isinstance(client, AsyncOpenAI)):
            raise ReviewUnavailable("review_fake_client_required")
        self._client = client
        self._test_only = test_only

    async def run(self, *, route: ReviewRoute, request: dict) -> ModelResult:
        from src.sa.article_review_diagnostics import current_diagnostics

        capture = current_diagnostics()
        if capture is not None:
            capture.add_secrets((route.binding._api_key,))
        client = task = None
        owner_error = cancelled_error = None
        closed = True
        phase = "local_admission"
        try:
            pair = route.provenance
            require_review_sdk(pair)
            if (pair.adapter, pair.adapter_version, pair.provider, pair.auth_mode, pair.sdk_package
                    ) != ("openai_api", ADAPTER_VERSIONS["openai_api"], "openai", "api_key", "openai"):
                raise ReviewUnavailable("review_pairing_changed")
            wire = review_wire_payload(route, request=request, test_only=self._test_only)
            controls = review_transport_controls(route, request=request,
                supported_parameters=SUPPORTED_PARAMETERS, test_only=self._test_only)
            from src.sa.article_review_delivery import wire_output_limit
            stage = request["stage"]
            limit = wire_output_limit(stage, request["bounds"]["max_serialized_bytes"])
            payload = _payload(wire, controls, route.timeout_s)
            factory = self._client if self._client is not None else AsyncOpenAI
            client = factory(**api_key_client_options("openai", route.binding._api_key),
                organization="", project="", admin_api_key="", webhook_secret="",
                provider=None, workload_identity=None, timeout=route.timeout_s, max_retries=0,
                _strict_response_validation=True)
            if self._test_only and isinstance(client, AsyncOpenAI):
                raise ReviewUnavailable("review_fake_client_required")
            install_http_capture(client)
            task = asyncio.create_task(client.responses.create(**payload))
            phase = "transport"
            done, _ = await asyncio.wait({task}, timeout=route.timeout_s)
            if not done:
                raise ReviewUnavailable("review_timeout")
            response = task.result()
            await observe_payload_async("sdk", response)
            phase = "response_structure"
            result = _parse_response(response, route=route, stage=stage, limit=limit, wire=wire, controls=controls)
        except asyncio.CancelledError as exc:
            cancelled_error = exc
            raise
        except (APITimeoutError, asyncio.TimeoutError, TimeoutError) as exc:
            owner_error = ReviewUnavailable("review_timeout", failure=classify_failure(exc))
        except ReviewUnavailable as exc:
            # Never preserve a provider's exception text, even if it uses our type.
            allowed = {"review_sdk_incompatible", "review_fake_client_required", "review_pairing_changed", "review_live_admission_required",
                       "review_controls_unsupported", "review_timeout", "review_result_invalid", "review_result_limit"}
            reason = str(exc) if str(exc) in allowed else "review_transport_failed"
            owner_error = ReviewUnavailable(reason, failure=classify_failure(
                exc, phase=phase, secrets=(route.binding._api_key,)))
        except Exception as exc:
            owner_error = ReviewUnavailable("review_transport_failed", failure=classify_failure(
                exc, phase=phase, secrets=(route.binding._api_key,)))
        finally:
            try:
                if task is not None:
                    await _cancel(task)
            finally:
                if client is not None:
                    closed = await _close(client)
                record_cleanup(owner_error or cancelled_error, task=task, closed=closed)
        if owner_error is not None:
            raise owner_error from None
        if not closed:
            raise ReviewUnavailable("review_cleanup_failed")
        return result
