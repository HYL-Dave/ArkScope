"""Complete answers retain independent byte bounds and JSON failure identity."""

import asyncio
from copy import deepcopy
import json

import pytest

from src.auth_drivers import chatgpt_official_transport as official
from src.auth_drivers.runtime_binding import RuntimeAuthBinding
from src.sa.article_review_completion import CompletionPolicy, completion_feedback, initial_request
from src.sa.article_review_route import ReviewUnavailable
from tests import test_sa_article_review_chatgpt as chatgpt
from tests import test_sa_article_review_openai_api as openai
from tests.test_sa_article_review_chatgpt import synthetic_only
from tests.test_sa_article_review_chatgpt_sse import Bytes, FIELDS, SCHEMA, closed, terminal, wire
from tests.test_sa_article_review_route import private_config


LIMIT = 1048576
DECODER_CASES = [
    pytest.param('{"bad":' + '1' * 5000 + '}', "json_invalid", id="integer_digits"),
    pytest.param('{"bad":' + '[' * 1100 + '0' + ']' * 1100 + '}', "json_invalid", id="nesting_depth"),
    pytest.param('{"bad":', "json_invalid", id="syntax"),
    pytest.param('{"bad":1,"bad":2}', "json_duplicate_key", id="duplicate_key"),
    pytest.param('{"bad":NaN}', "json_nonfinite", id="nonfinite"),
]


def adapter_case(tmp_path, channel, enabled=True):
    if channel == "chatgpt":
        route, request, _, fake, _ = chatgpt.case(tmp_path)
        invoke = chatgpt.invoke
    else:
        route, request, raw = openai.small_case(tmp_path)
        fake = openai.FakeClient(openai.response(raw, request=request))
        invoke = openai.invoke
    if enabled:
        request = initial_request(request, CompletionPolicy())
    return route, request, fake, invoke


@pytest.mark.parametrize("channel", ["openai", "chatgpt"])
@pytest.mark.parametrize("text,detail", DECODER_CASES)
def test_completed_json_failure_retains_full_answer_and_usage(tmp_path, synthetic_only, channel, text, detail):
    route, request, fake, invoke = adapter_case(tmp_path, channel)
    fake.reply.output[0].content[0].text = text
    result = invoke(route, request, fake)
    assert result.status == "invalid" and result.raw_json is None
    assert result.visible_output == text
    assert result.failure.kind == "response_validation" and result.failure.detail == detail
    assert completion_feedback(result).code == detail
    assert result.usage.input_tokens == 123 and result.usage.output_tokens == 45
    assert len(fake.calls) == fake.closed == 1
    if channel == "chatgpt":
        assert fake.stream_closed


@pytest.mark.parametrize("adapter", ["openai_api", "chatgpt"])
@pytest.mark.parametrize("text,detail", DECODER_CASES[:2])
def test_real_sdk_decoder_limits_keep_known_content_failure(tmp_path, monkeypatch, wire, adapter, text, detail):
    from src.sa.article_review_transport import run_review_transport
    from tests import test_sa_article_review_wire_http as http
    from tests.test_sa_article_review_route import ceiling, request as make_request

    route = http._route(tmp_path, adapter, wire)
    request = initial_request(make_request(route=route), CompletionPolicy())
    reply = openai.response({})
    reply.output[0].content[0].text = text
    monkeypatch.setattr(http, "openai_response", lambda raw: reply)
    transport, state = http._http_transport(adapter, {}, wire)
    result = asyncio.run(run_review_transport(route=route, request=request,
        ceiling=ceiling(route, request), transport=transport))
    assert result.status == "invalid" and result.visible_output == text
    assert result.failure.kind == "response_validation" and result.failure.detail == detail
    assert result.usage.input_tokens == 123 and result.usage.output_tokens == 45
    assert len(state.requests) == len(state.clients) == 1
    assert state.clients[0].is_closed() and state.clients[0].max_retries == 0
    if adapter == "chatgpt":
        closed(state)


@pytest.mark.parametrize("channel", ["openai", "chatgpt"])
def test_legacy_decoder_failure_does_not_opt_into_completion(tmp_path, synthetic_only, channel):
    route, request, fake, invoke = adapter_case(tmp_path, channel, enabled=False)
    fake.reply.output[0].content[0].text = '{"bad":' + '1' * 5000 + '}'
    with pytest.raises(ReviewUnavailable):
        invoke(route, request, fake)
    assert len(fake.calls) == fake.closed == 1


@pytest.mark.parametrize("channel", ["openai", "chatgpt"])
@pytest.mark.parametrize("error", [ValueError, RecursionError])
def test_non_json_operation_error_is_not_normalized_as_json_invalid(
        tmp_path, monkeypatch, synthetic_only, channel, error):
    route, request, fake, invoke = adapter_case(tmp_path, channel)

    def fail_decode(*args, **kwargs):
        raise error("synthetic expansion error")

    monkeypatch.setattr("src.sa.article_review_delivery.decode_result", fail_decode)
    with pytest.raises(ReviewUnavailable) as caught:
        invoke(route, request, fake)
    assert caught.value.failure.detail != "json_invalid"
    assert len(fake.calls) == fake.closed == 1


async def completion_stream(wire, *, output_bytes=LIMIT):
    binding = RuntimeAuthBinding(provider="openai", source="stored", auth_mode="chatgpt_oauth",
        credential_id="local:1", token_store=wire.tokens)
    request = initial_request(dict(system="Synthetic instructions", content=[
        dict(type="text", text="Synthetic input")], response_schema=deepcopy(SCHEMA)), CompletionPolicy())
    controls = dict(model="gpt-6-luna", effort="high", max_output_tokens=128000)
    return await official.official_multimodal_output(binding=binding, **controls,
        system=request["system"], content=tuple(request["content"]), schema=SCHEMA,
        max_output_bytes=output_bytes, timeout_s=10,
        admission=lambda **_: (request, controls), transport=wire.factory)


def escaped_answer(size, character):
    value = {"value": character * 4000}
    text = json.dumps(value)
    value["value"] += "x" * (size - len(text.encode("utf-8")))
    text = json.dumps(value)
    assert len(text.encode("utf-8")) == size
    return value, text


@pytest.mark.parametrize("character", ['"', "\\", "\n"], ids=["quote", "backslash", "newline"])
@pytest.mark.parametrize("over", [False, True], ids=["exact_limit", "over_limit"])
def test_real_sdk_completion_sse_keeps_visible_limit_despite_json_escaping(wire, character, over):
    value, text = escaped_answer(LIMIT + int(over), character)
    event = terminal(value=value["value"])
    assert event["response"]["output"][0]["content"][0]["text"] == text
    wire.replies.append(Bytes([event]))
    if over:
        with pytest.raises(ReviewUnavailable) as caught:
            asyncio.run(completion_stream(wire))
        assert caught.value.failure.detail == "output_bytes"
    else:
        result = asyncio.run(completion_stream(wire))
        assert result["status"] == "completed" and result["value"] is None
        assert result["visible_output"] == text
        assert result["usage"]["input_tokens"] == 123 and result["usage"]["output_tokens"] == 45
    assert len(wire.requests) == 1
    body = json.loads(wire.requests[0].content)
    assert set(body) == FIELDS and "completion" not in body
    assert wire.clients[0].max_retries == 0
    closed(wire)


@pytest.mark.parametrize("retained", [False, True])
def test_siwc_envelope_metadata_cannot_borrow_unused_answer_bytes(retained):
    reply = openai.response({"value": "small"})
    reply.usage.input_tokens = 10 ** 4200
    with pytest.raises(ReviewUnavailable) as caught:
        official._review_envelope(reply, model=reply.model, schema=SCHEMA,
            max_output_tokens=8192, max_output_bytes=LIMIT, retain_answer=retained)
    assert caught.value.failure.detail == "siwc_envelope_bytes"


def test_real_sdk_completion_sse_rejects_oversized_metadata(wire):
    event = terminal()
    event["response"]["usage"]["input_tokens"] = 10 ** 4200
    wire.replies.append(Bytes([event]))
    with pytest.raises(ReviewUnavailable) as caught:
        asyncio.run(completion_stream(wire))
    assert caught.value.failure.detail == "siwc_envelope_bytes"
    assert len(wire.requests) == 1
    closed(wire)
