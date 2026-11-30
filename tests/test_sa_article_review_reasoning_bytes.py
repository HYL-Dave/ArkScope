"""Raw reasoning bytes stay independent of JSON escaping and final answers."""

import asyncio
from copy import deepcopy
import json
import socket

from anthropic.types import RedactedThinkingBlock, ThinkingBlock
from claude_agent_sdk import AssistantMessage, ThinkingBlock as ClaudeThinkingBlock
from openai.types.responses import Response
import pytest

from src import llm_payload_limits
from src.auth_drivers import article_review_anthropic_api as anthropic
from src.auth_drivers import article_review_claude as claude
from src.auth_drivers import article_review_openai_api as openai
from src.sa.article_review_route import ReviewUnavailable
from tests.test_sa_article_review_anthropic_api import FakeClient, case, invoke, response
from tests.test_sa_article_review_chatgpt_sse import Bytes, call, closed, terminal, wire
from tests.test_sa_article_review_claude_diagnostics import CONTROLS, frames, read
from tests.test_sa_article_review_route import private_config


LIMIT = 4096
UNITS = ['"', "\\", "\u754c\U0001f642", "\x00"]


@pytest.fixture(autouse=True)
def scaled_offline_limits(monkeypatch):
    for module in (llm_payload_limits, openai, anthropic, claude):
        monkeypatch.setattr(module, "MAX_MODEL_PAYLOAD_BYTES", LIMIT)

    def forbidden(*args, **kwargs):
        pytest.fail("reasoning tests must not use a network")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)


def raw_text(unit, size):
    count, tail = divmod(size, len(unit.encode("utf-8")))
    text = unit * count + "x" * tail
    assert len(text.encode("utf-8")) == size
    return text


def reasoning_items(text):
    first, second = len(text) // 3, 2 * len(text) // 3
    return [
        dict(type="reasoning", id="r1", status="completed",
             summary=[dict(type="summary_text", text=text[:first])],
             content=[dict(type="reasoning_text", text=text[first:second])]),
        dict(type="reasoning", id="r2", status="completed", summary=[],
             encrypted_content=text[second:]),
    ]


@pytest.mark.parametrize("unit", UNITS)
@pytest.mark.parametrize("over", [False, True])
def test_openai_raw_reasoning_bound_aggregates_fields_and_items(unit, over):
    end = terminal()["response"]
    answer = end["output"][0]
    end["output"] = reasoning_items(raw_text(unit, LIMIT + int(over))) + [answer]
    reply = Response.model_validate(end)

    def run():
        return openai._validate_response_structure(reply, model=reply.model,
            max_output_tokens=8192, max_output_bytes=1024)

    if over:
        with pytest.raises(ReviewUnavailable) as caught:
            run()
        assert caught.value.failure.detail == "output_bytes"
    else:
        status, text, _ = run()
        assert status == "completed" and text == answer["content"][0]["text"]


@pytest.mark.parametrize("unit", UNITS)
@pytest.mark.parametrize("mode", ["terminal", "done-empty", "done-full"])
@pytest.mark.parametrize("over", [False, True])
def test_chatgpt_raw_reasoning_bound_survives_sse_and_repeated_terminal(wire, unit, mode, over):
    end = terminal()
    answer = end["response"]["output"][0]
    items = reasoning_items(raw_text(unit, LIMIT + int(over))) + [answer]
    end["response"]["output"] = [] if mode == "done-empty" else items
    events = [] if mode == "terminal" else [dict(type="response.output_item.done",
        item=deepcopy(item), output_index=i, sequence_number=i) for i, item in enumerate(items)]
    events.append({**end, "sequence_number": len(events)})
    wire.replies.append(Bytes(events))

    if over:
        with pytest.raises(ReviewUnavailable) as caught:
            asyncio.run(call(wire, output_bytes=1024))
        assert caught.value.failure.detail == "output_bytes"
    else:
        result = asyncio.run(call(wire, output_bytes=1024))
        assert result["status"] == "completed" and result["value"] == json.loads(answer["content"][0]["text"])
    closed(wire)


@pytest.mark.parametrize("unit", UNITS)
@pytest.mark.parametrize("over", [False, True])
def test_anthropic_raw_reasoning_bound_aggregates_thinking_and_redacted(tmp_path, unit, over):
    route, request, raw = case(tmp_path)
    reply = response(raw, request=request)
    text = raw_text(unit, LIMIT + int(over))
    split = len(text) // 2
    reply.content[:0] = [ThinkingBlock(type="thinking", thinking=text[:split], signature="fixture"),
                         RedactedThinkingBlock(type="redacted_thinking", data=text[split:])]
    fake = FakeClient(reply)
    if over:
        with pytest.raises(ReviewUnavailable) as caught:
            invoke(route, request, fake)
        assert caught.value.failure.detail == "output_bytes"
    else:
        result = invoke(route, request, fake)
        assert result.status == "completed" and result.raw_value == raw
    assert len(fake.calls) == fake.closed == 1


@pytest.mark.parametrize("unit", UNITS)
@pytest.mark.parametrize("over", [False, True])
@pytest.mark.parametrize("split_messages", [False, True])
def test_claude_raw_reasoning_bound_aggregates_assistant_messages(unit, over, split_messages):
    items = frames()
    text = raw_text(unit, LIMIT + int(over))
    split = len(text) // 2
    items[1:1] = [AssistantMessage(model=CONTROLS["model"], content=[
        ClaudeThinkingBlock(thinking=part, signature="fixture")])
        for part in ((text[:split], text[split:]) if split_messages else (text,))]
    if over:
        with pytest.raises(ReviewUnavailable) as caught:
            read(items, limit=1024)
        assert caught.value.failure.detail == ("claude_stream_bytes" if split_messages else "claude_message_bytes")
    else:
        assert read(items, limit=1024)["value"] == {"ok": True}


@pytest.mark.parametrize("adapter", ["openai", "anthropic", "claude"])
def test_reasoning_metadata_does_not_borrow_escaping_allowance(tmp_path, adapter):
    if adapter == "openai":
        end = terminal()["response"]
        item = reasoning_items("reasoning")[0]
        item["backend_metadata"] = "x" * (LIMIT + 8192)
        end["output"].insert(0, item)
        reply = Response.model_validate(end)
        run = lambda: openai._validate_response_structure(reply, model=reply.model,
            max_output_tokens=8192, max_output_bytes=1024)
    elif adapter == "anthropic":
        route, request, raw = case(tmp_path)
        reply = response(raw, request=request)
        reply.content.insert(0, ThinkingBlock(type="thinking", thinking="reasoning",
                                             signature="x" * (LIMIT + 8192)))
        run = lambda: invoke(route, request, FakeClient(reply))
    else:
        items = frames()
        items[1].content.insert(0, ClaudeThinkingBlock(thinking="reasoning",
                                                     signature="x" * (LIMIT + 8192)))
        run = lambda: read(items, limit=1024)
    with pytest.raises(ReviewUnavailable, match="^review_result_limit$"):
        run()
