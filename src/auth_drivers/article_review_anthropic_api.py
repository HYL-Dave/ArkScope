"""One-call Anthropic pixel/result transport, gated by exact review admission.

``client=`` injects a synchronous per-call factory with AsyncAnthropic options.
The returned client is owned and closed here. Fixture admission requires a fake;
the result tool is a data channel, never execution or callback authority.
"""

from __future__ import annotations

from src.sa.article_review_wire_schema import comparison_text_delivery, provider_schema

import asyncio
import base64
import json
import math
import re
from typing import Callable

from anthropic import APITimeoutError, AsyncAnthropic
from anthropic.types import Message, RedactedThinkingBlock, TextBlock, ThinkingBlock, ToolUseBlock

from src.auth_drivers.runtime_binding import api_key_client_options
from src.auth_drivers.anthropic_client import create_anthropic_client
from src.sa.article_review_transport_archive import install_http_capture, observe_payload_async
from src.model_capabilities import capability_for
from src.llm_payload_limits import MAX_MODEL_PAYLOAD_BYTES
from src.sa.article_review_failures import classify_failure
from src.sa.article_review_route import (
    ADAPTER_VERSIONS, ReviewRoute, ReviewUnavailable, ReviewUsage, _json, require_review_sdk,
    review_transport_controls, review_wire_payload,
)
from src.sa.article_review_transport import ModelResult

SUPPORTED_PARAMETERS = frozenset({"effort", "max_output_tokens"})
CLEANUP_TIMEOUT_S = 1.0
RESULT_TOOL = "emit_article_review"
MAX_RESPONSE_CONTENT_BLOCKS = 4096


def _payload(wire, controls, timeout_s, *, stage=None):
    cap = capability_for(controls["model"])
    if (cap is None or cap.provider != "anthropic" or not cap.supports_tool_calling
            or not cap.supports_structured_output or controls["effort"] not in cap.effort_options
            or cap.max_output is None or controls["max_output_tokens"] > cap.max_output):
        raise ReviewUnavailable("review_controls_unsupported")
    content = []
    for block in wire["content"]:
        if block["type"] == "text":
            content.append({"type": "text", "text": block["text"]})
        else:
            content.append({"type": "image", "source": {"type": "base64",
                "media_type": "image/png", "data": base64.b64encode(block["data"]).decode("ascii")}})
    tool = dict(name=RESULT_TOOL, description="Return the structured article review result.",
                input_schema=provider_schema(wire["response_schema"], adapter="anthropic_api", stage=stage))
    if not comparison_text_delivery("anthropic_api", stage):
        tool["strict"] = True
    return dict(model=controls["model"], max_tokens=controls["max_output_tokens"],
        output_config={"effort": controls["effort"]}, system=wire["system"],
        messages=[{"role": "user", "content": content}], stream=False, timeout=timeout_s,
        tools=[tool],
        tool_choice={"type": "auto", "disable_parallel_tool_use": True})


def _count(value):
    if value is not None and (type(value) is not int or value < 0):
        raise ReviewUnavailable("review_result_invalid", detail="usage_invalid")
    return value


def _usage(response, controls):
    usage = response.usage
    inputs = [_count(getattr(usage, field, None)) for field in (
        "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")]
    output = _count(getattr(usage, "output_tokens", None))
    if output is not None and output > controls["max_output_tokens"]:
        raise ReviewUnavailable("review_result_limit", detail="usage_over_limit")
    server = getattr(usage, "server_tool_use", None)
    if server is not None:
        if any(_count(getattr(server, field, None)) != 0
               for field in ("web_fetch_requests", "web_search_requests")):
            raise ReviewUnavailable("review_result_invalid", detail="anthropic_server_tool")
    # Anthropic's input_tokens excludes both cache categories. Missing is not zero.
    return ReviewUsage(input_tokens=None if None in inputs else sum(inputs),
        output_tokens=output, image_tokens=None, cost_usd=None)


def _unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ReviewUnavailable("review_result_invalid", detail="anthropic_text_json_duplicate_key")
        value[key] = item
    return value


def _nonfinite(_):
    raise ReviewUnavailable("review_result_invalid", detail="anthropic_text_json_nonfinite")


def _finite_float(value):
    result = float(value)
    return result if math.isfinite(result) else _nonfinite(value)


def _text_object(visible):
    """Decode an entire delivery, never extract or repair a candidate answer."""
    text = visible.strip(" \t\r\n")
    if not text:
        raise ReviewUnavailable("review_result_invalid", detail="anthropic_text_json_missing")
    if text.startswith("```"):
        fence = re.fullmatch(r"```(?:json)?[ \t]*\r?\n(.*?)\r?\n```", text, re.S)
        if fence is None:
            raise ReviewUnavailable("review_result_invalid", detail="anthropic_text_json_fence")
        text = fence[1].strip(" \t\r\n")
    decoder = json.JSONDecoder(object_pairs_hook=_unique_object, parse_constant=_nonfinite,
                               parse_float=_finite_float)
    try:
        value, end = decoder.raw_decode(text)
    except ReviewUnavailable:
        raise
    except json.JSONDecodeError:
        if text and text[0] not in '{["-0123456789' and not text.startswith(("true", "false", "null")):
            detail = "anthropic_text_json_surrounding_text" if "{" in text else "anthropic_text_json_prose"
        else:
            detail = "anthropic_text_json_invalid"
        raise ReviewUnavailable("review_result_invalid", detail=detail) from None
    except (ValueError, RecursionError):
        raise ReviewUnavailable("review_result_invalid", detail="anthropic_text_json_invalid") from None
    tail = text[end:].strip(" \t\r\n")
    if tail:
        # This read only distinguishes multiple deliveries from surrounding prose.
        # Neither path returns a candidate or ignores the extra bytes.
        multiple = tail.startswith("```")
        try:
            decoder.raw_decode(tail)
            multiple = True
        except (ValueError, RecursionError, ReviewUnavailable):
            pass
        raise ReviewUnavailable("review_result_invalid", detail=("anthropic_text_json_multiple"
            if multiple else "anthropic_text_json_surrounding_text"))
    if type(value) is not dict:
        raise ReviewUnavailable("review_result_invalid", detail="anthropic_text_json_object")
    return value


def _competing_json(visible):
    # Tool preludes remain prose-only. JSON-looking objects/arrays or code fences
    # are conflicting deliveries, including malformed ones, never a fallback.
    if (visible.lstrip(" \t\r\n").startswith(("{", "["))
            or re.search(r'```|\{\s*(?:"|\})|\[\s*(?:["\[\]{}\d-]|true\b|false\b|null\b)', visible)):
        return True
    try:
        json.loads(visible)
        return True
    except (ValueError, RecursionError):
        return False


def _canonical_json(value, *, stage, wire, limit):
    from src.sa.article_review_delivery import decode_result

    return decode_result(value, wire=wire, stage=stage, limit=limit)


def _parse_response(response, *, route, stage, limit, wire, controls):
    from src.sa.article_review_diagnostics import observe_anthropic_response

    observe_anthropic_response(response)
    # A checked terminal text answer is content, even when the model omitted
    # the dossier result tool. The same decoder/feedback policy still applies.
    text_fallback = (comparison_text_delivery("anthropic_api", stage)
                     or (stage == "dossier" and bool(wire.get("completion"))))
    if not isinstance(response, Message) or response.type != "message" or response.role != "assistant":
        raise ReviewUnavailable("review_result_invalid", detail="anthropic_response_object")
    # Registry prefix matching describes capabilities, not response identity.
    # No Anthropic alias-to-snapshot equivalence is admitted by this adapter.
    if type(response.model) is not str or response.model != controls["model"]:
        raise ReviewUnavailable("review_transport_failed", detail="model_mismatch")
    reason = response.stop_reason
    allowed_reasons = ("tool_use", "refusal", "max_tokens", "model_context_window_exceeded",
                       "pause_turn", "stop_sequence") + (("end_turn",) if text_fallback else ())
    if (reason not in allowed_reasons
            or response.container is not None or response.stop_sequence is not None
            or (response.stop_details is not None and reason != "refusal")):
        raise ReviewUnavailable("review_result_invalid", detail="anthropic_stop_reason")
    usage = _usage(response, controls)
    if type(response.content) is not list or len(response.content) > MAX_RESPONSE_CONTENT_BLOCKS:
        raise ReviewUnavailable("review_result_invalid", detail="anthropic_content_shape")
    emission = None
    visible = []
    text_after_tool = False
    retained_bytes = ancillary_bytes = metadata_bytes = text_bytes = reasoning_bytes = 0
    for block in response.content:
        encoded_reasoning = 0
        if isinstance(block, ToolUseBlock) and block.type == "tool_use":
            if text_fallback and block.name != RESULT_TOOL:
                raise ReviewUnavailable("review_result_invalid", detail="anthropic_unexpected_tool")
            if (emission is not None or block.name != RESULT_TOOL or block.toolset_name is not None
                    or (block.caller is not None and block.caller.type != "direct")):
                raise ReviewUnavailable("review_result_invalid", detail="anthropic_tool_shape")
            emission = block
            answer_bytes = len(_json(block.input))
            if answer_bytes > limit:
                raise ReviewUnavailable("review_result_limit", detail="output_bytes")
        elif isinstance(block, TextBlock) and block.type == "text":
            if (emission is not None and not text_fallback) or block.citations:
                raise ReviewUnavailable("review_result_invalid", detail="anthropic_text_order")
            visible.append(block.text)
            text_after_tool |= emission is not None
            text_bytes += len(block.text.encode("utf-8"))
        elif ((isinstance(block, ThinkingBlock) and block.type == "thinking")
              or (isinstance(block, RedactedThinkingBlock) and block.type == "redacted_thinking")):
            if emission is not None:
                raise ReviewUnavailable("review_result_invalid", detail="anthropic_thinking_order")
            value = block.thinking if isinstance(block, ThinkingBlock) else block.data
            if type(value) is not str:
                raise ReviewUnavailable("review_result_invalid", detail="anthropic_item_type")
            reasoning_bytes += len(value.encode("utf-8"))
            if reasoning_bytes > MAX_MODEL_PAYLOAD_BYTES:
                raise ReviewUnavailable("review_result_limit", detail="output_bytes")
            encoded_reasoning = len(_json(value)) - 2
        else:
            raise ReviewUnavailable("review_result_invalid", detail="anthropic_item_type")
        block_bytes = len(_json(block.model_dump(mode="json", exclude_none=True, warnings="error")))
        if isinstance(block, ToolUseBlock):
            metadata_bytes += block_bytes - answer_bytes
        elif isinstance(block, TextBlock) and text_fallback and reason == "end_turn":
            metadata_bytes += block_bytes - len(_json(block.text))
        else:
            ancillary_bytes += block_bytes - encoded_reasoning
        retained_bytes += block_bytes
        # JSON text is escaped again inside a protocol block. Tool input and
        # visible text keep their own byte caps. Only typed reasoning text gets
        # six-fold escape headroom; signatures, prose and metadata keep their caps.
        if (ancillary_bytes > MAX_MODEL_PAYLOAD_BYTES or text_bytes > limit or metadata_bytes > 4096
                or retained_bytes > 7 * MAX_MODEL_PAYLOAD_BYTES + 6 * limit + 4096):
            raise ReviewUnavailable("review_result_limit", detail="output_bytes")
    visible = "".join(visible)
    if text_fallback and emission is not None and _competing_json(visible):
        raise ReviewUnavailable("review_result_invalid", detail="anthropic_delivery_conflict")
    if text_after_tool:
        raise ReviewUnavailable("review_result_invalid", detail="anthropic_text_order")
    raw_json = delivery = None
    if reason == "tool_use":
        if emission is None or type(emission.input) is not dict:
            raise ReviewUnavailable("review_result_invalid", detail="anthropic_tool_missing")
        delivery = "tool" if text_fallback else None
        status = "completed"
    elif reason == "end_turn":
        if emission is not None:
            raise ReviewUnavailable("review_result_invalid", detail="anthropic_stop_reason")
        delivery = "text_json"
        status = "completed"
    elif reason == "refusal":
        if emission is not None:
            raise ReviewUnavailable("review_result_invalid", detail="anthropic_refusal_tool")
        status = "refused"
    else:
        status = "incomplete"
    if status == "completed":
        from src.sa.article_review_completion import terminal_delivery

        answer = _json(emission.input).decode("utf-8") if emission is not None else visible
        result = terminal_delivery(wire=wire, stage=stage, limit=limit, visible=answer,
            decode=lambda: _canonical_json(emission.input if emission is not None else _text_object(visible),
                stage=stage, wire=wire, limit=limit), usage=usage, provider_request_id=response.id,
            provenance=route.provenance, delivery=delivery)
    else:
        result = ModelResult(schema_version=1, raw_json=raw_json, usage=usage,
            provider_request_id=response.id, refusal=status == "refused", status=status, provenance=route.provenance,
            delivery=delivery)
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


class AnthropicReviewTransport:
    def __init__(self, *, client: Callable | None = None, test_only: bool = False):
        if test_only and (client is None or client is AsyncAnthropic or isinstance(client, AsyncAnthropic)):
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
                    ) != ("anthropic_api", ADAPTER_VERSIONS["anthropic_api"], "anthropic", "api_key", "anthropic"):
                raise ReviewUnavailable("review_pairing_changed")
            wire = review_wire_payload(route, request=request, test_only=self._test_only)
            controls = review_transport_controls(route, request=request,
                supported_parameters=SUPPORTED_PARAMETERS, test_only=self._test_only)
            from src.sa.article_review_delivery import wire_output_limit
            stage = request["stage"]
            limit = wire_output_limit(stage, request["bounds"]["max_serialized_bytes"])
            payload = _payload(wire, controls, route.timeout_s, stage=stage)
            factory = self._client if self._client is not None else AsyncAnthropic
            client = create_anthropic_client(asynchronous=True, client_factory=factory,
                **api_key_client_options("anthropic", route.binding._api_key),
                auth_token=None, credentials=None, config=None, profile=None, webhook_key="",
                timeout=route.timeout_s, max_retries=0, _strict_response_validation=True)
            if self._test_only and isinstance(client, AsyncAnthropic):
                raise ReviewUnavailable("review_fake_client_required")
            install_http_capture(client)
            task = asyncio.create_task(client.messages.create(**payload))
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
                from .article_review_openai_api import record_cleanup
                record_cleanup(owner_error or cancelled_error, task=task, closed=closed)
        if owner_error is not None:
            raise owner_error from None
        if not closed:
            raise ReviewUnavailable("review_cleanup_failed")
        return result
