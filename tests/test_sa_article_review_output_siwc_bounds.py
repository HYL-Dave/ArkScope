"""Independent answer/reasoning bounds through the real SIWC SDK SSE reader."""

import asyncio
from copy import deepcopy
import json

from openai.types.responses import ResponseReasoningItem
import pytest

from src.sa.article_review_route import ReviewUnavailable
from tests.test_sa_article_review_chatgpt_sse import (
    Bytes,
    FIELDS,
    FORBIDDEN,
    SCHEMA,
    call,
    closed,
    delta,
    terminal,
    wire,
)


LIMIT = 1048576
TOKENS = 128000


def _encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _answer(size):
    overhead = len(_encoded({"value": ""}).encode("utf-8"))
    count, tail = divmod(size - overhead, len("\u754c".encode("utf-8")))
    value = {"value": "\u754c" * count + "x" * tail}
    text = _encoded(value)
    assert len(text.encode("utf-8")) == size
    return value, text


def _reasoning(size, *, item_id="reason_fixture", field="summary"):
    item = dict(type="reasoning", id=item_id, status="completed", summary=[])
    if field == "encrypted_content":
        item[field] = ""
    else:
        assert field in {"summary", "content"}
        item[field] = [dict(type="summary_text" if field == "summary" else "reasoning_text", text="")]
    if field == "encrypted_content":
        item[field] = "r" * size
    else:
        item[field][0]["text"] = "r" * size
    checked = ResponseReasoningItem.model_validate(item)
    text = checked.encrypted_content if field == "encrypted_content" else getattr(checked, field)[0].text
    assert len(text.encode("utf-8")) == size
    return item


def _done(item, index):
    return dict(type="response.output_item.done", item=deepcopy(item),
                output_index=index, sequence_number=0)


def _events(text, reasoning_size, mode, *, reasoning_field="summary"):
    end = terminal(tokens=TOKENS)
    message = end["response"]["output"][0]
    message["content"][0]["text"] = text
    reasoning = _reasoning(reasoning_size, field=reasoning_field)
    end["response"]["output"] = [reasoning, message]
    events = []
    if mode != "terminal-full":
        # Arrival order need not equal the canonical output-index order.
        events = [_done(message, 1), _done(reasoning, 0)]
        if mode == "done-empty":
            end["response"]["output"] = []
        elif mode == "done-null":
            end["response"]["output"] = None
        else:
            assert mode == "done-full"
    events.append(end)
    for index, event in enumerate(events):
        event["sequence_number"] = index
    return events


def _call(wire):
    return asyncio.run(call(wire, timeout=10, output_bytes=LIMIT, output_tokens=TOKENS))


def _assert_call_closed(wire):
    assert len(wire.requests) == 1
    body = json.loads(wire.requests[0].content)
    assert set(body) == FIELDS and not FORBIDDEN.intersection(body)
    assert body["stream"] is True and body["store"] is False
    assert body["tools"] == [] and body["tool_choice"] == "none"
    assert body["parallel_tool_calls"] is False
    assert body["text"] == {"format": dict(
        type="json_schema", name=SCHEMA["title"], strict=True, schema=SCHEMA)}
    assert wire.clients[0]._strict_response_validation is True
    assert wire.clients[0].max_retries == 0
    closed(wire)


@pytest.mark.parametrize("mode", ["terminal-full", "done-empty", "done-null", "done-full"])
@pytest.mark.parametrize("reasoning_size", [LIMIT // 2, LIMIT], ids=["half-reasoning", "full-reasoning"])
def test_exact_answer_and_separately_bounded_reasoning_survive_siwc_reader(wire, mode, reasoning_size):
    value, text = _answer(LIMIT)
    wire.replies.append(Bytes(_events(text, reasoning_size, mode)))

    result = _call(wire)

    assert result["status"] == "completed" and result["value"] == value
    assert len(_encoded(result["value"]).encode("utf-8")) == LIMIT
    assert result["usage"]["output_tokens"] == TOKENS
    assert result["observed_model"] == "gpt-6-luna"
    _assert_call_closed(wire)


@pytest.mark.parametrize("mode", ["terminal-full", "done-null"])
@pytest.mark.parametrize("reasoning_field", ["content", "encrypted_content"])
def test_other_typed_reasoning_payloads_have_the_same_separate_bound(wire, mode, reasoning_field):
    value, text = _answer(LIMIT)
    wire.replies.append(Bytes(_events(text, LIMIT, mode, reasoning_field=reasoning_field)))

    result = _call(wire)

    assert result["status"] == "completed" and result["value"] == value
    assert result["usage"]["output_tokens"] == TOKENS
    _assert_call_closed(wire)


@pytest.mark.parametrize("mode", ["terminal-full", "done-null"])
@pytest.mark.parametrize("oversized", ["answer", "reasoning"])
def test_independent_output_bounds_survive_siwc_protocol_headroom(wire, monkeypatch, mode, oversized):
    from src import llm_payload_limits
    from src.auth_drivers import article_review_openai_api
    monkeypatch.setattr(llm_payload_limits, "MAX_MODEL_PAYLOAD_BYTES", LIMIT)
    monkeypatch.setattr(article_review_openai_api, "MAX_MODEL_PAYLOAD_BYTES", LIMIT)
    _, text = _answer(LIMIT + 1 if oversized == "answer" else 256)
    reasoning_size = LIMIT + 1 if oversized == "reasoning" else 256
    wire.replies.append(Bytes(_events(text, reasoning_size, mode)))

    with pytest.raises(ReviewUnavailable, match="^review_result_limit$") as caught:
        _call(wire)

    assert caught.value.failure.detail == "output_bytes"
    _assert_call_closed(wire)


@pytest.mark.parametrize("location", ["terminal-metadata", "terminal-instructions", "done-metadata"])
def test_oversized_discarded_fields_remain_bounded_before_terminal_tail(wire, location):
    end = terminal(tokens=TOKENS)
    if location == "terminal-metadata":
        end["response"]["metadata"] = {"large": "x" * (3 * LIMIT)}
        event = end
    elif location == "terminal-instructions":
        end["response"]["instructions"] = "x" * (3 * LIMIT)
        event = end
    else:
        message = end["response"]["output"][0]
        message["backend_metadata"] = {"large": "x" * (3 * LIMIT)}
        event = _done(message, 0)
    stream = Bytes([event], hang=True)
    wire.replies.append(stream)

    with pytest.raises(ReviewUnavailable, match="^review_result_limit$") as caught:
        _call(wire)

    assert caught.value.failure.detail == "siwc_tree_bytes"
    assert stream.consumed == 1
    _assert_call_closed(wire)


def test_done_items_keep_a_cumulative_retained_bound_without_terminal(wire):
    items = [dict(type="reasoning", id=f"reason_{index}", status="completed", summary=[],
                  backend_metadata={"large": "x" * (3 * LIMIT // 4)}) for index in range(3)]
    stream = Bytes([_done(item, index) for index, item in enumerate(items)], hang=True)
    wire.replies.append(stream)

    with pytest.raises(ReviewUnavailable, match="^review_result_limit$") as caught:
        _call(wire)

    assert caught.value.failure.detail == "siwc_tree_bytes"
    assert 1 < stream.consumed <= 3
    _assert_call_closed(wire)


@pytest.mark.parametrize("location", ["terminal", "message", "reasoning", "summary"])
def test_metadata_cannot_borrow_the_new_reasoning_payload_allowance(wire, location):
    end = terminal(tokens=TOKENS)
    metadata = {"large": "x" * (3 * LIMIT // 2)}
    if location == "terminal":
        end["response"]["metadata"] = metadata
        event = end
    else:
        item = end["response"]["output"][0] if location == "message" else _reasoning(256)
        target = item["summary"][0] if location == "summary" else item
        target["backend_metadata"] = metadata
        event = _done(item, 0)
    stream = Bytes([event], hang=True)
    wire.replies.append(stream)

    with pytest.raises(ReviewUnavailable, match="^review_result_limit$") as caught:
        _call(wire)

    assert caught.value.failure.detail == "siwc_tree_bytes"
    assert stream.consumed == 1
    _assert_call_closed(wire)


def test_reasoning_payload_allowance_is_cumulative_before_terminal(wire, monkeypatch):
    from src import llm_payload_limits
    monkeypatch.setattr(llm_payload_limits, "MAX_MODEL_PAYLOAD_BYTES", LIMIT)
    items = [_reasoning(3 * LIMIT // 4, item_id=f"reason_{index}") for index in range(2)]
    stream = Bytes([_done(item, index) for index, item in enumerate(items)], hang=True)
    wire.replies.append(stream)

    with pytest.raises(ReviewUnavailable, match="^review_result_limit$") as caught:
        _call(wire)

    assert caught.value.failure.detail == "output_bytes"
    assert stream.consumed == 2
    _assert_call_closed(wire)


@pytest.mark.parametrize("mode", ["terminal-full", "done-null"])
def test_full_answer_keeps_original_metadata_headroom_with_reasoning(wire, mode):
    _, text = _answer(LIMIT)
    events = _events(text, LIMIT // 2, mode)
    events[-1]["response"]["metadata"] = {"large": "x" * 8192}
    wire.replies.append(Bytes(events))

    with pytest.raises(ReviewUnavailable, match="^review_result_limit$") as caught:
        _call(wire)

    assert caught.value.failure.detail == "siwc_tree_bytes"
    _assert_call_closed(wire)


def test_unknown_notice_does_not_inherit_answer_and_reasoning_headroom(wire):
    notice = dict(type="response.future_notice", private="x" * (LIMIT + 8192))
    stream = Bytes([notice, terminal(tokens=TOKENS)])
    wire.replies.append(stream)

    with pytest.raises(ReviewUnavailable, match="^review_result_limit$") as caught:
        _call(wire)

    assert caught.value.failure.detail == "siwc_tree_bytes"
    assert stream.consumed == 1
    _assert_call_closed(wire)


def test_protocol_headroom_does_not_relax_known_sdk_event_validation(wire):
    malformed = delta("synthetic")
    del malformed["logprobs"]
    stream = Bytes([malformed, terminal(tokens=TOKENS)])
    wire.replies.append(stream)

    with pytest.raises(ReviewUnavailable, match="^review_transport_failed$") as caught:
        _call(wire)

    assert caught.value.failure.detail == "sdk_response_validation"
    assert stream.consumed == 1
    _assert_call_closed(wire)


def test_protocol_headroom_does_not_relax_answer_schema_validation(wire):
    wire.replies.append(Bytes(_events("{}", LIMIT // 2, "done-null")))

    with pytest.raises(ReviewUnavailable, match="^review_result_invalid$") as caught:
        _call(wire)

    assert caught.value.failure.detail == "siwc_output_validation"
    _assert_call_closed(wire)
