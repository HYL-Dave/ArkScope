"""Long reasoning envelopes through the installed SDK, without network access."""

import asyncio
from copy import deepcopy
import json

from openai.types.responses import Response
import pytest

from src.auth_drivers.article_review_openai_api import _validate_response_structure
from src.sa.article_review_route import ReviewUnavailable
from src.sa.article_review_completion import CompletionPolicy, completion_feedback, initial_request
from tests import test_sa_article_review_chatgpt as chatgpt
from tests.test_sa_article_review_chatgpt import synthetic_only
from tests.test_sa_article_review_openai_api import FakeClient, invoke, response, small_case
from tests.test_sa_article_review_chatgpt_sse import Bytes, call, closed, terminal, wire


LIMIT = 6 * 1048576


def many_items(count, *, answer=None):
    answer = answer or terminal()["response"]["output"][0]
    return [dict(type="reasoning", id=f"r{i}", status="completed",
                 summary=[dict(type="summary_text", text="Synthetic reasoning")])
            for i in range(count - 1)] + [deepcopy(answer)]


def validate(reply, limit=LIMIT):
    return _validate_response_structure(reply, model="gpt-6-luna",
        max_output_tokens=8192, max_output_bytes=limit)


@pytest.mark.parametrize("count", [64, 65, 71, 500, 4096])
def test_openai_long_reasoning_retains_final_answer(tmp_path, count):
    route, req, raw = small_case(tmp_path)
    reply = response(raw, request=req)
    reply = Response.model_validate({**reply.model_dump(mode="json"),
        "output": many_items(count, answer=reply.model_dump(mode="json")["output"][0])})
    fake = FakeClient(reply)
    result = invoke(route, req, fake)
    assert result.status == "completed" and result.raw_value == raw
    assert len(fake.calls) == fake.closed == 1


@pytest.mark.parametrize("count", [64, 65, 71, 500, 4096])
@pytest.mark.parametrize("done_items", [False, True])
def test_chatgpt_long_reasoning_retains_final_answer(wire, count, done_items):
    end = terminal()
    items = many_items(count)
    end["response"]["output"] = [] if done_items else items
    events = [dict(type="response.output_item.done", item=item, output_index=i,
                   sequence_number=i) for i, item in enumerate(items)] if done_items else []
    events.append({**end, "sequence_number": len(events)})
    wire.replies.append(Bytes(events))
    result = asyncio.run(call(wire, output_bytes=LIMIT, timeout=30))
    assert result["status"] == "completed" and result["value"] == {"value": "ok"}
    closed(wire)


@pytest.mark.parametrize("fault,detail", [
    ("overflow", "output_shape"), ("missing", "message_count"),
    ("tool", "unexpected_item_type"), ("reasoning_status", "reasoning_item"),
    ("message_status", "message_shape"), ("two_answers", "message_count"),
])
def test_openai_long_reasoning_does_not_relax_structure(fault, detail):
    end = terminal()["response"]
    items = many_items(4097 if fault == "overflow" else 71)
    if fault == "missing":
        items.pop()
    elif fault == "tool":
        items.insert(70, dict(type="function_call", id="tool", call_id="call",
                             name="unauthorized", arguments="{}", status="completed"))
    elif fault == "reasoning_status":
        items[69]["status"] = "in_progress"
    elif fault == "message_status":
        items[-1]["status"] = "in_progress"
    elif fault == "two_answers":
        items.append(deepcopy(items[-1]))
    reply = Response.model_validate({**end, "output": items})
    with pytest.raises(ReviewUnavailable) as error:
        validate(reply)
    assert error.value.failure.detail == detail


@pytest.mark.parametrize("channel", ["openai", "chatgpt"])
@pytest.mark.parametrize("status", ["incomplete", "failed"])
def test_long_reasoning_incomplete_never_exposes_answer(wire, channel, status):
    end = terminal(status)
    end["response"]["output"] = many_items(71)
    if channel == "openai":
        actual, text, _ = validate(Response.model_validate(end["response"]))
        assert actual == status and text is None
    else:
        wire.replies.append(Bytes([end]))
        result = asyncio.run(call(wire, output_bytes=LIMIT))
        assert result["status"] == status and result["value"] is None
        closed(wire)


@pytest.mark.parametrize("channel", ["openai", "chatgpt"])
def test_reasoning_summaries_may_have_many_parts(wire, channel):
    end = terminal()
    end["response"]["output"] = many_items(2)
    end["response"]["output"][0]["summary"] *= 500
    if channel == "openai":
        status, text, _ = validate(Response.model_validate(end["response"]))
        assert status == "completed" and json.loads(text) == {"value": "ok"}
    else:
        wire.replies.append(Bytes([end]))
        assert asyncio.run(call(wire, output_bytes=LIMIT))["value"] == {"value": "ok"}
        closed(wire)


@pytest.mark.parametrize("kind", ["reasoning", "answer"])
def test_long_reasoning_preserves_independent_byte_bounds(kind, monkeypatch):
    from src.auth_drivers import article_review_openai_api
    monkeypatch.setattr(article_review_openai_api, "MAX_MODEL_PAYLOAD_BYTES", LIMIT)
    end = terminal()["response"]
    items = many_items(71)
    if kind == "reasoning":
        items[0]["encrypted_content"] = "x" * LIMIT
    else:
        items[-1]["content"][0]["text"] = "x" * (LIMIT + 1)
    with pytest.raises(ReviewUnavailable, match="review_result_limit") as error:
        validate(Response.model_validate({**end, "output": items}))
    assert error.value.failure.detail == "output_bytes"


@pytest.mark.parametrize("channel", ["openai", "chatgpt"])
@pytest.mark.parametrize("text", ['{"bad":', '{"bad":true}'])
def test_long_complete_invalid_answer_remains_repairable(tmp_path, synthetic_only, channel, text):
    if channel == "openai":
        route, req, _ = small_case(tmp_path)
        fake = FakeClient(response({}))
        run = invoke
    else:
        route, req, _, fake, _ = chatgpt.case(tmp_path)
        run = chatgpt.invoke
    req = initial_request(req, CompletionPolicy())
    answer = fake.reply.model_dump(mode="json")["output"][0]
    answer["content"][0]["text"] = text
    fake.reply = Response.model_validate({**fake.reply.model_dump(mode="json"),
        "output": many_items(71, answer=answer)})
    result = run(route, req, fake)
    assert result.status == "invalid" and result.visible_output == text
    assert completion_feedback(result) is not None
    assert len(fake.calls) == fake.closed == 1


@pytest.mark.parametrize("fault", ["overflow", "missing", "tool", "message_status"])
def test_chatgpt_long_terminal_rejects_invalid_structure(wire, fault):
    end = terminal()
    items = many_items(4097 if fault == "overflow" else 71)
    if fault == "missing":
        items.pop()
    elif fault == "tool":
        items.insert(70, dict(type="function_call", id="tool", call_id="call",
            name="unauthorized", arguments="{}", status="completed"))
    elif fault == "message_status":
        items[-1]["status"] = "in_progress"
    end["response"]["output"] = items
    wire.replies.append(Bytes([end]))
    with pytest.raises(ReviewUnavailable):
        asyncio.run(call(wire, output_bytes=LIMIT, timeout=30))
    closed(wire)
