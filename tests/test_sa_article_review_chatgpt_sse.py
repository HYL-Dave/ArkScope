"""SIWC contract through real SDK parsing and offline HTTP/SSE bytes."""

import asyncio
import base64
from copy import deepcopy
import json
from types import SimpleNamespace

import httpx
import pytest
from openai import AsyncOpenAI
from openai.types.responses import Response

from src.auth_drivers import chatgpt_official_transport as official
from src.auth_drivers.runtime_binding import RuntimeAuthBinding
from src.sa.article_review_route import ReviewUnavailable
from tests.test_sa_article_review_chatgpt import Tokens
from tests.test_sa_article_review_openai_api import response


SCHEMA = dict(title="SyntheticOutput", type="object", additionalProperties=False,
    properties={"value": {"type": "string"}}, required=["value"])
FIELDS = {"model", "reasoning", "instructions", "input", "text", "tools", "tool_choice",
          "parallel_tool_calls", "stream", "store"}
FORBIDDEN = {"background", "conversation", "max_output_tokens", "max_tool_calls", "metadata",
    "moderation", "multi_agent", "prompt", "prompt_cache_retention", "safety_identifier",
    "temperature", "top_logprobs", "top_p", "truncation", "user", "previous_response_id"}


def terminal(status="completed", *, value="ok", model="gpt-6-luna", tokens=45):
    raw = response({"value": value}).model_dump(mode="json")
    raw.update(status=status, model=model)
    raw["usage"]["output_tokens"] = tokens
    if status != "completed":
        raw["output"] = []
    if status == "incomplete":
        raw["incomplete_details"] = {"reason": "max_output_tokens"}
    if status == "failed":
        raw["error"] = {"code": "server_error", "message": "synthetic failure"}
    Response.model_validate(raw)
    return dict(type="response." + status, sequence_number=1, response=raw)


def delta(text, *, refusal=False):
    result = dict(type="response.refusal.delta" if refusal else "response.output_text.delta",
        delta=text, item_id="msg_fixture", output_index=0, content_index=0, sequence_number=0)
    if not refusal:
        result["logprobs"] = []
    return result


def item_events(item, index=0):
    added = deepcopy(item)
    added.update(status="in_progress")
    if item["type"] == "message":
        added["content"] = []
    else:
        added["summary"] = []
    return [dict(type="response.output_item.added", item=added, output_index=index, sequence_number=0),
        {**delta("not JSON; never reconstruct this delta"), "output_index": index, "item_id": item["id"]},
        dict(type="response.output_item.done", item=deepcopy(item), output_index=index, sequence_number=0)]


def completed_items(entries, output):
    events = [event for index, item in entries for event in item_events(item, index)]
    end = terminal()
    end["response"]["output"] = deepcopy(output)
    events.append(end)
    for number, event in enumerate(events):
        event["sequence_number"] = number
    return events


class Bytes(httpx.AsyncByteStream):
    def __init__(self, events, *, hang=False):
        self.events = events
        self.hang = hang
        self.closed = False
        self.started = asyncio.Event()
        self.consumed = 0

    async def __aiter__(self):
        self.started.set()
        for event in self.events:
            self.consumed += 1
            yield ("data: " + json.dumps(event) + "\n\n").encode()
        if self.hang:
            await asyncio.Event().wait()
        yield b"data: [DONE]\n\n"

    async def aclose(self):
        self.closed = True


@pytest.fixture
def wire(monkeypatch):
    state = SimpleNamespace(requests=[], clients=[], streams=[], sdk_closes=[], replies=[], tokens=Tokens())
    monkeypatch.setattr(official, "refresh_review_registration", lambda *a, **k: state.tokens.record)

    def factory(**options):
        def handle(request):
            state.requests.append(request)
            assert request.url.host == "api.openai.com"
            stream = state.replies.pop(0)
            state.streams.append(stream)
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=stream)
        client = AsyncOpenAI(**options, http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)))
        create = client.responses.create
        async def tracked_create(**kwargs):
            stream = await create(**kwargs)
            if hasattr(stream, "close"):
                close_stream = stream.close
                async def tracked_close():
                    state.sdk_closes.append(True)
                    await close_stream()
                stream.close = tracked_close
            return stream
        client.responses.create = tracked_create
        state.clients.append(client)
        return client
    state.factory = factory
    return state


async def call(wire, *, timeout=2, output_bytes=4096, output_tokens=8192):
    binding = RuntimeAuthBinding(provider="openai", source="stored", auth_mode="chatgpt_oauth",
        credential_id="local:1", token_store=wire.tokens)
    content = [dict(type="text", text="Synthetic input"), dict(type="image", data=b"synthetic-pixels")]
    payload = dict(system="Synthetic instructions", content=content, response_schema=deepcopy(SCHEMA))
    controls = dict(model="gpt-6-luna", effort="high", max_output_tokens=output_tokens)
    return await official.official_multimodal_output(binding=binding, **controls,
        system=payload["system"], content=tuple(content), schema=SCHEMA, max_output_bytes=output_bytes,
        timeout_s=timeout, admission=lambda **_: (payload, controls), transport=wire.factory)


def closed(wire):
    assert len(wire.clients) == len(wire.streams) == 1
    assert all(client.is_closed() for client in wire.clients)
    assert all(stream.closed for stream in wire.streams)
    assert wire.sdk_closes == [True]


@pytest.mark.parametrize("status", ["completed", "incomplete", "failed"])
def test_real_sdk_sse_terminal_and_exact_whitelist(wire, status):
    wire.replies.append(Bytes([delta("partial, never reconstructed"), terminal(status)]))
    result = asyncio.run(call(wire))
    assert result["status"] == status
    assert result["value"] == ({"value": "ok"} if status == "completed" else None)
    assert result["usage"]["output_tokens"] == 45
    body = json.loads(wire.requests[0].content)
    assert set(body) == FIELDS and not FORBIDDEN.intersection(body)
    assert body["stream"] is True and body["store"] is False
    assert body["instructions"] == "Synthetic instructions"
    assert body["reasoning"] == {"effort": "high"}
    assert body["tools"] == [] and body["tool_choice"] == "none" and body["parallel_tool_calls"] is False
    assert body["text"] == {"format": dict(type="json_schema", name=SCHEMA["title"], strict=True, schema=SCHEMA)}
    assert body["input"] == [dict(role="user", content=[dict(type="input_text", text="Synthetic input"),
        dict(type="input_image", detail="original", image_url="data:image/png;base64," +
             base64.b64encode(b"synthetic-pixels").decode())])]
    closed(wire)


@pytest.mark.parametrize("kind", ["error", "missing", "created_only", "empty", "duplicate", "late_error", "status_mismatch"])
def test_invalid_terminal_sequences_fail_and_close(wire, kind):
    error = dict(type="error", code="synthetic_error", message="private-provider-message", param=None,
        sequence_number=2)
    events = {"error": [error], "missing": [delta("incomplete")], "empty": [],
        "created_only": [{**terminal(), "type": "response.created"}],
        "duplicate": [terminal(), terminal()], "late_error": [terminal(), error],
        "status_mismatch": [{**terminal(), "type": "response.failed"}]}[kind]
    wire.replies.append(Bytes(events))
    with pytest.raises(ReviewUnavailable) as caught:
        asyncio.run(call(wire))
    assert "private-provider-message" not in str(caught.value)
    closed(wire)


@pytest.mark.parametrize("refusal", [False, True])
def test_visible_utf8_limit_aborts_before_next_event(wire, refusal):
    stream = Bytes([delta("\u754c" * 100, refusal=refusal), terminal()])
    wire.replies.append(stream)
    with pytest.raises(ReviewUnavailable, match="^review_result_limit$"):
        asyncio.run(call(wire, output_bytes=256))
    assert stream.consumed == 1
    closed(wire)


def test_visible_limit_accumulates_across_deltas(wire):
    stream = Bytes([delta("x" * 150), delta("y" * 150), terminal()])
    wire.replies.append(stream)
    with pytest.raises(ReviewUnavailable, match="^review_result_limit$"):
        asyncio.run(call(wire, output_bytes=256))
    assert stream.consumed == 2
    closed(wire)


def test_terminal_only_visible_limit_aborts_without_waiting_for_tail(wire):
    wire.replies.append(Bytes([terminal(value="x" * 5000)], hang=True))
    with pytest.raises(ReviewUnavailable, match="^review_result_limit$"):
        asyncio.run(call(wire, timeout=.2))
    closed(wire)


@pytest.mark.parametrize("field", ["error", "instructions", "metadata", "extra", "numeric_extra"])
def test_discarded_terminal_fields_are_bounded_without_full_serialization(wire, field, monkeypatch):
    event = terminal("failed" if field == "error" else "completed")
    if field == "error":
        event["response"]["error"]["message"] = "x" * 20000
    elif field == "metadata":
        event["response"][field] = {"large": "x" * 20000}
    elif field == "numeric_extra":
        event["response"]["extra"] = [10 ** 1000] * 100
    else:
        event["response"][field] = "x" * 20000
    wire.replies.append(Bytes([event]))
    with pytest.raises(ReviewUnavailable, match="^review_result_limit$"):
        asyncio.run(call(wire))
    closed(wire)


@pytest.mark.parametrize("kind", ["usage", "model", "schema", "access", "refresh", "id_token",
                                  "reasoning_secret", "refusal_secret"])
def test_terminal_validation_rejects_invalid_output(wire, kind):
    event = terminal(tokens=8193) if kind == "usage" else terminal()
    if kind == "model":
        event["response"]["model"] = "wrong-model"
    if kind == "schema":
        event["response"]["output"][0]["content"][0]["text"] = '{}'
    if kind in ("access", "refresh", "id_token"):
        record = wire.tokens.record
        secret = dict(access=record.access_token, refresh=record.refresh_token,
            id_token=record.metadata["id_token"])[kind]
        event = terminal(value=secret)
    if kind == "reasoning_secret":
        event["response"]["output"].insert(0, dict(type="reasoning", id="reason-fixture",
            summary=[dict(type="summary_text", text=wire.tokens.record.access_token)]))
    if kind == "refusal_secret":
        event["response"]["output"][0]["content"] = [dict(type="refusal",
            refusal=wire.tokens.record.refresh_token)]
    wire.replies.append(Bytes([event]))
    with pytest.raises(ReviewUnavailable) as caught:
        asyncio.run(call(wire))
    assert "synthetic-" not in str(caught.value)
    if kind == "usage":
        assert str(caught.value) == "review_result_limit"
    closed(wire)


@pytest.mark.parametrize("after_terminal", [False, True])
def test_whole_stream_deadline_including_terminal_tail(wire, after_terminal):
    wire.replies.append(Bytes([terminal()] if after_terminal else [delta("waiting")], hang=True))
    with pytest.raises(ReviewUnavailable, match="^review_timeout$"):
        asyncio.run(call(wire, timeout=.1))
    closed(wire)


def test_cancellation_closes_live_stream_and_client(wire):
    stream = Bytes([delta("waiting")], hang=True)
    wire.replies.append(stream)
    async def run():
        task = asyncio.create_task(call(wire))
        await stream.started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(run())
    closed(wire)


@pytest.mark.parametrize("output_kind", ["empty", "null", "complete"])
def test_complete_done_items_are_sorted_and_reconciled_through_real_sdk(wire, output_kind):
    message = terminal()["response"]["output"][0]
    message.update(phase="final_answer", backend_metadata={"source": "synthetic"})
    reasoning = dict(type="reasoning", id="reason_fixture", status="completed", summary=[])
    output = {"empty": [], "null": None, "complete": [reasoning, message]}[output_kind]
    wire.replies.append(Bytes(completed_items([(1, message), (0, reasoning)], output)))
    result = asyncio.run(call(wire))
    assert result["status"] == "completed" and result["value"] == {"value": "ok"}
    assert result["observed_model"] == "gpt-6-luna"
    assert result["usage"]["output_tokens"] == 45
    closed(wire)


@pytest.mark.parametrize("fault", ["missing", "object", "string", "number", "created_null", "in_progress_null"])
def test_null_compatibility_does_not_relax_other_sdk_output_validation(wire, fault):
    message = terminal()["response"]["output"][0]
    events = completed_items([(0, message)], None)
    end = events[-1]
    if fault == "missing":
        del end["response"]["output"]
    elif fault in {"created_null", "in_progress_null"}:
        end["type"] = "response.created" if fault == "created_null" else "response.in_progress"
        end["response"]["status"] = "in_progress"
        events.append(terminal())
    else:
        end["response"]["output"] = {"object": {}, "string": "", "number": 0}[fault]
    wire.replies.append(Bytes(events))
    with pytest.raises(ReviewUnavailable, match="^review_transport_failed$") as caught:
        asyncio.run(call(wire))
    assert caught.value.failure.kind == "response_structure"
    assert caught.value.__context__ is None and caught.value.__cause__ is None
    assert wire.clients[0]._strict_response_validation is True
    closed(wire)


@pytest.mark.parametrize("status", ["incomplete", "failed"])
@pytest.mark.parametrize("output", [[], None])
def test_done_items_do_not_promote_noncompleted_terminal_status(wire, status, output):
    message = terminal()["response"]["output"][0]
    events = completed_items([(0, message)], output)
    events[-1] = terminal(status)
    events[-1]["response"]["output"] = output
    wire.replies.append(Bytes(events))
    result = asyncio.run(call(wire))
    assert result["status"] == status and result["value"] is None
    assert result["refusal"] is False
    closed(wire)


@pytest.mark.parametrize("output", [[], None])
def test_complete_done_refusal_is_preserved(wire, output):
    message = terminal()["response"]["output"][0]
    message["content"] = [dict(type="refusal", refusal="synthetic refusal")]
    wire.replies.append(Bytes(completed_items([(0, message)], output)))
    result = asyncio.run(call(wire))
    assert result["status"] == "refused" and result["value"] is None
    assert result["refusal"] is True
    closed(wire)


@pytest.mark.parametrize("difference", ["text", "id", "phase", "metadata", "metadata_type", "missing_item", "extra_item"])
def test_complete_terminal_must_exactly_match_all_done_items(wire, difference):
    message = terminal()["response"]["output"][0]
    message.update(phase="final_answer", backend_metadata={"source": "synthetic"})
    reasoning = dict(type="reasoning", id="reason_fixture", status="completed", summary=[])
    entries = [(0, reasoning), (1, message)]
    output = deepcopy([reasoning, message])
    if difference == "text":
        output[1]["content"][0]["text"] = '{"value":"different"}'
    elif difference == "id":
        output[1]["id"] = "msg_other"
    elif difference == "phase":
        output[1]["phase"] = None
    elif difference == "metadata":
        output[1]["backend_metadata"]["source"] = "different"
    elif difference == "metadata_type":
        message["backend_metadata"]["source"] = 1
        output[1]["backend_metadata"]["source"] = True
    elif difference == "missing_item":
        output.pop(0)
    else:
        entries.pop(0)
        entries[0] = (0, message)
    wire.replies.append(Bytes(completed_items(entries, output)))
    with pytest.raises(ReviewUnavailable, match="^review_result_invalid$") as caught:
        asyncio.run(call(wire))
    assert caught.value.failure.detail == "siwc_done_mismatch"
    closed(wire)


@pytest.mark.parametrize("output_kind", ["empty", "null", "complete"])
@pytest.mark.parametrize("indices,detail", [
    ([1], "siwc_done_gap"), ([0, 2], "siwc_done_gap"),
    ([0, 0], "siwc_done_duplicate"), ([-1], "siwc_done_index"),
])
def test_done_indices_must_be_contiguous_unique_and_nonnegative(wire, output_kind, indices, detail):
    message = terminal()["response"]["output"][0]
    output = {"empty": [], "null": None, "complete": [message]}[output_kind]
    wire.replies.append(Bytes(completed_items([(index, message) for index in indices], output)))
    with pytest.raises(ReviewUnavailable, match="^review_result_invalid$") as caught:
        asyncio.run(call(wire))
    assert caught.value.failure.detail == detail
    closed(wire)


@pytest.mark.parametrize("index", [False, True, "0", 0.0])
def test_raw_done_index_cannot_be_coerced_by_sdk(wire, index):
    message = terminal()["response"]["output"][0]
    items = [message]
    if index is True:
        items.insert(0, dict(type="reasoning", id="reason_fixture", status="completed", summary=[]))
    events = completed_items(list(enumerate(items)), items)
    events[-2]["output_index"] = index
    stream = Bytes(events)
    wire.replies.append(stream)
    with pytest.raises(ReviewUnavailable, match="^review_result_invalid$") as caught:
        asyncio.run(call(wire))
    assert caught.value.failure.detail == "siwc_done_index"
    assert stream.consumed == len(events) - 1
    closed(wire)


def test_done_items_after_terminal_are_not_silently_ignored(wire):
    message = terminal()["response"]["output"][0]
    wire.replies.append(Bytes([terminal(), item_events(message)[-1]]))
    with pytest.raises(ReviewUnavailable, match="^review_result_invalid$") as caught:
        asyncio.run(call(wire))
    assert caught.value.failure.detail == "siwc_done_after_terminal"
    closed(wire)


@pytest.mark.parametrize("output", [[], None])
def test_added_items_and_json_deltas_cannot_replace_complete_done_items(wire, output):
    message = terminal()["response"]["output"][0]
    end = terminal()
    end["response"]["output"] = output
    wire.replies.append(Bytes([item_events(message)[0], delta('{"value":"ok"}'), end]))
    with pytest.raises(ReviewUnavailable):
        asyncio.run(call(wire))
    closed(wire)


@pytest.mark.parametrize("fault", ["schema", "commentary", "incomplete", "annotations", "secret", "tool"])
def test_reconciled_done_output_still_requires_strict_local_validation(wire, fault):
    message = terminal()["response"]["output"][0]
    if fault == "schema":
        message["content"][0]["text"] = '{}'
    elif fault == "commentary":
        message["phase"] = "commentary"
    elif fault == "incomplete":
        message["status"] = "incomplete"
    elif fault == "annotations":
        message["content"][0]["annotations"] = [dict(type="url_citation", start_index=0,
            end_index=1, title="synthetic", url="https://example.invalid")]
    elif fault == "secret":
        message["backend_metadata"] = {"source": wire.tokens.record.access_token}
    else:
        message = dict(type="function_call", id="fc_fixture", call_id="call_fixture",
            name="forbidden", arguments="{}", status="completed")
    wire.replies.append(Bytes(completed_items([(0, message)], [])))
    with pytest.raises(ReviewUnavailable, match="^review_result_invalid$") as caught:
        asyncio.run(call(wire))
    if fault == "schema":
        assert caught.value.failure.detail == "siwc_output_validation"
    elif fault == "secret":
        assert caught.value.failure.detail == "siwc_secret_echo"
    closed(wire)


def test_complete_done_item_bytes_are_bounded_before_terminal_arrives(wire):
    message = terminal()["response"]["output"][0]
    message["backend_metadata"] = {"large": "x" * 20000}
    stream = Bytes([item_events(message)[-1]], hang=True)
    wire.replies.append(stream)
    with pytest.raises(ReviewUnavailable, match="^review_result_limit$") as caught:
        asyncio.run(call(wire, timeout=.2))
    assert caught.value.failure.detail == "siwc_tree_bytes"
    assert stream.consumed == 1
    closed(wire)


def test_complete_done_item_budget_is_cumulative(wire):
    items = [dict(type="reasoning", id=f"reason_{i}", status="completed", summary=[],
        backend_metadata={"large": "x" * 5000}) for i in range(2)]
    stream = Bytes([item_events(item, i)[-1] for i, item in enumerate(items)], hang=True)
    wire.replies.append(stream)
    with pytest.raises(ReviewUnavailable, match="^review_result_limit$") as caught:
        asyncio.run(call(wire, timeout=.2))
    assert caught.value.failure.detail == "siwc_tree_bytes"
    assert stream.consumed == 2
    closed(wire)


def test_complete_done_item_count_is_bounded_before_terminal(wire):
    items = [dict(type="reasoning", id=f"r{i}", status="completed", summary=[]) for i in range(4097)]
    stream = Bytes([item_events(item, i)[-1] for i, item in enumerate(items)], hang=True)
    wire.replies.append(stream)
    with pytest.raises(ReviewUnavailable, match="^review_result_limit$") as caught:
        asyncio.run(call(wire, timeout=30, output_bytes=6 * 1048576))
    assert caught.value.failure.detail == "siwc_done_count"
    assert stream.consumed == 4097
    closed(wire)


@pytest.mark.parametrize("fault,code,detail", [
    ("usage", "review_result_limit", "usage_over_limit"),
    ("visible", "review_result_limit", "output_bytes"),
    ("depth", "review_result_limit", "siwc_tree_depth"),
])
def test_reconciled_output_preserves_usage_visible_and_depth_limits(wire, fault, code, detail):
    message = terminal()["response"]["output"][0]
    if fault == "visible":
        message["content"][0]["text"] = json.dumps({"value": "x" * 5000})
    elif fault == "depth":
        extra = "synthetic"
        for _ in range(70):
            extra = [extra]
        message["backend_metadata"] = extra
    events = completed_items([(0, message)], [])
    if fault == "usage":
        events[-1]["response"]["usage"]["output_tokens"] = 8193
    wire.replies.append(Bytes(events))
    with pytest.raises(ReviewUnavailable, match=f"^{code}$") as caught:
        asyncio.run(call(wire))
    assert caught.value.failure.detail == detail
    closed(wire)


def test_sdk_exception_prose_is_not_retained_as_outward_exception_context(wire):
    wire.replies.append(Bytes([dict(error=dict(code="server_error", message="private-provider-message"))]))
    with pytest.raises(ReviewUnavailable, match="^review_transport_failed$") as caught:
        asyncio.run(call(wire))
    assert caught.value.__context__ is None and caught.value.__cause__ is None
    assert caught.value.__suppress_context__ is True
    assert "private-provider-message" not in repr(caught.value)
    closed(wire)


@pytest.mark.parametrize("message,detail", [
    ("Schema has too many union branches. private-provider-message", "schema_limit_union"),
    ("private-provider-message", "other"),
])
def test_sse_provider_message_is_only_used_for_fixed_diagnostics(wire, message, detail, caplog):
    wire.replies.append(Bytes([dict(type="error", code="invalid_json_schema", param="text.format.schema",
        message=message, sequence_number=0)]))
    with pytest.raises(ReviewUnavailable, match="^review_transport_failed$") as caught:
        asyncio.run(call(wire))
    assert caught.value.failure.model_dump(exclude_none=True) == dict(kind="provider", detail=detail, cleanup_confirmed=True,
        provider_type="error", provider_code="invalid_json_schema", provider_param="text.format.schema")
    assert caught.value.__context__ is None and caught.value.__cause__ is None
    assert caught.value.__suppress_context__ is True
    assert "private-provider-message" not in repr(caught.value) + caught.value.failure.model_dump_json() + caplog.text
    closed(wire)
