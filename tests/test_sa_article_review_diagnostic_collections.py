"""Bounded structural observations retain visible tails, never reasoning text."""

import json

import pytest
from pydantic import ValidationError

from src.sa import article_review_diagnostics as diagnostics


def message(text):
    return dict(type="message", role="assistant", status="completed",
                content=[dict(type="output_text", text=text)])


def response(reasoning_count, *, text="{malformed-json", status="completed"):
    return dict(model="fixture-model", status=status,
        incomplete_details=dict(reason="max_output_tokens") if status == "incomplete" else None,
        output=[dict(type="reasoning", summary="HIDDEN-REASONING-CANARY")] * reasoning_count
            + [message(text)])


@pytest.mark.parametrize("reasoning_count", [63, 64, 65, 70, 71, 500, 4095, 4096, 5000])
@pytest.mark.parametrize("sdk", [False, True])
def test_reasoning_prefix_does_not_hide_complete_visible_tail(reasoning_count, sdk):
    raw = response(reasoning_count)
    if sdk:
        from openai.types.responses import Response, ResponseOutputMessage, ResponseOutputText, ResponseReasoningItem
        raw = Response.model_construct(model="fixture-model", status="completed",
            output=[ResponseReasoningItem.model_construct(type="reasoning", summary=[
                dict(type="summary_text", text="HIDDEN-REASONING-CANARY")])] * reasoning_count
                + [ResponseOutputMessage.model_construct(type="message", status="completed", role="assistant",
                    content=[ResponseOutputText.model_construct(type="output_text", text="{malformed-json")])])
    with diagnostics.diagnostic_scope() as capture:
        diagnostics.observe_openai_response(raw)
    private = capture.private_record()
    assert private["snapshots"][-1]["value"] == "{malformed-json"
    summary = capture.summary()
    assert summary.capture_status == "complete"
    assert summary.dropped_snapshots == 0
    assert summary.output_item_count == reasoning_count + 1
    assert summary.output_items_scanned == reasoning_count + 1
    assert summary.output_item_type_counts == {"reasoning": reasoning_count, "message": 1}
    assert summary.output_item_scope == "openai_response_output"
    assert summary.terminal_status == "completed"
    assert "HIDDEN-REASONING-CANARY" not in json.dumps(private)
    assert "malformed-json" not in summary.model_dump_json()


@pytest.mark.parametrize("status", ["completed", "incomplete", "failed", "in_progress", "queued", "cancelled"])
def test_terminal_status_is_distinct_from_incomplete_reason(status):
    with diagnostics.diagnostic_scope() as capture:
        diagnostics.observe_openai_response(response(500, status=status))
    summary = capture.summary()
    assert summary.terminal_status == status
    assert summary.finish_reason == ("max_output_tokens" if status == "incomplete" else status)
    assert capture.private_record()["snapshots"][-1]["value"] == "{malformed-json"


def test_beyond_scan_budget_keeps_tail_and_explicitly_partial_type_counts():
    with diagnostics.diagnostic_scope() as capture:
        diagnostics.observe_openai_response(response(10000))
    summary = capture.summary()
    assert capture.private_record()["snapshots"][-1]["value"] == "{malformed-json"
    assert summary.output_item_count == 10001
    assert summary.output_items_scanned == 8192
    assert summary.output_item_type_counts == {"reasoning": 8191, "message": 1}
    assert summary.capture_status == "truncated"
    assert summary.dropped_snapshots == 1809


@pytest.mark.parametrize("kind", ["text", "tool_use"])
@pytest.mark.parametrize("count", [64, 65, 71, 500, 4096, 10000])
def test_anthropic_tail_and_fixed_type_counts(kind, count):
    value = {"visible": "PRIVATE-ANSWER"}
    final = dict(type=kind, **({"input": value} if kind == "tool_use" else {"text": json.dumps(value)}))
    with diagnostics.diagnostic_scope() as capture:
        diagnostics.observe_anthropic_response(dict(stop_reason=kind if kind == "tool_use" else "end_turn",
            content=[dict(type="thinking", thinking="HIDDEN-REASONING-CANARY")] * count + [final]))
    summary = capture.summary()
    assert summary.output_item_count == count + 1
    assert summary.output_items_scanned == min(count + 1, 8192)
    assert summary.output_item_type_counts == {"thinking": min(count, 8191), kind: 1}
    assert summary.output_item_scope == "anthropic_message_content"
    assert summary.terminal_status == ("tool_use" if kind == "tool_use" else "end_turn")
    assert summary.capture_status == ("complete" if count < 8192 else "truncated")
    assert capture.private_record()["snapshots"][-1]["value"] == (value if kind == "tool_use" else json.dumps(value))
    assert "HIDDEN-REASONING-CANARY" not in json.dumps(capture.private_record())


def test_many_visible_parts_keep_last_answer_with_existing_snapshot_bound():
    raw = response(500)
    raw["output"][-1]["content"] = [dict(type="output_text", text="earlier-" + str(i))
                                      for i in range(500)] + [dict(type="output_text", text="FINAL-ANSWER")]
    with diagnostics.diagnostic_scope() as capture:
        diagnostics.observe_openai_response(raw)
    private = capture.private_record()
    assert len(private["snapshots"]) == 8
    assert private["snapshots"][-1]["value"] == "FINAL-ANSWER"
    assert capture.summary().dropped_snapshots == 493


def test_nested_arrays_share_scan_budget_and_do_not_expand_metadata():
    class Block:
        reads = 0

        @property
        def type(self):
            self.reads += 1
            assert self.reads <= 8192, "nested arrays multiplied the scan budget"
            return "unknown"

    block = Block()
    content = [block] * 10000
    raw = response(0)
    raw["output"] = [dict(type="message", content=content)] * 4095 + [message("FINAL-ANSWER")]
    with diagnostics.diagnostic_scope() as capture:
        diagnostics.observe_openai_response(raw)
    summary = capture.summary()
    assert summary.output_item_count == summary.output_items_scanned == 4096
    assert summary.output_item_type_counts == {"message": 4096}
    assert summary.capture_status == "truncated"
    assert len(summary.model_dump_json()) < 2048
    assert capture.private_record()["snapshots"][-1]["value"] == "FINAL-ANSWER"
    assert 0 < block.reads <= 8192


def test_malformed_items_and_provider_type_names_never_become_metadata_keys():
    items = [None, 42, [], {}, {"type": None}, {"type": []}, {"type": {}},
        {"type": True}, {"type": 123}, {"type": "PRIVATE-TYPE-CANARY"}, {"type": "x" * 10000},
        {"type": "function_call", "arguments": "PRIVATE-ARGUMENTS"},
        {"type": "web_search_call", "action": {"query": "PRIVATE-QUERY"}},
        {"type": "reasoning", "summary": "HIDDEN-REASONING"}, message("visible")]
    with diagnostics.diagnostic_scope() as capture:
        diagnostics.observe_openai_response(dict(output=items, status="PRIVATE-STATUS-CANARY"))
    summary = capture.summary()
    assert summary.output_item_type_counts == {"malformed": 9, "other": 2, "function_call": 1,
                                               "web_search_call": 1, "reasoning": 1, "message": 1}
    assert summary.terminal_status == "unknown"
    assert "PRIVATE-TYPE-CANARY" not in json.dumps(capture.private_record())
    assert "PRIVATE-ARGUMENTS" not in json.dumps(capture.private_record())
    assert "PRIVATE-QUERY" not in json.dumps(capture.private_record())
    assert "PRIVATE-STATUS-CANARY" not in json.dumps(summary.terminal_status)


@pytest.mark.parametrize("output", [None, {}, (), "not-an-array"])
def test_invalid_output_collection_does_not_claim_zero_items(output):
    with diagnostics.diagnostic_scope() as capture:
        diagnostics.observe_openai_response(dict(output=output, status="incomplete"))
    summary = capture.summary()
    assert summary.output_item_count is None
    assert summary.output_items_scanned is None
    assert summary.output_item_type_counts == {}
    assert summary.terminal_status == "incomplete"


def test_tail_redaction_and_byte_limit_remain_in_force():
    with diagnostics.diagnostic_scope(secrets=("PRIVATE-SECRET",)) as capture:
        diagnostics.observe_openai_response(response(500, text="PRIVATE-SECRET"))
    assert capture.summary().capture_status == "redacted"
    assert capture.private_record()["snapshots"][-1]["value"] == "[REDACTED]"
    assert "PRIVATE-SECRET" not in json.dumps(capture.private_record())
    with diagnostics.diagnostic_scope(max_capture_bytes=32) as capture:
        diagnostics.observe_openai_response(response(500, text="x" * 100))
    assert capture.summary().capture_status == "truncated"
    assert capture.private_record()["snapshots"][-1]["value"] is None
    assert capture.private_record()["snapshots"][-1]["observed_bytes"] == 100


def test_old_summary_defaults_and_new_counts_are_validated():
    old = diagnostics.DiagnosticSummary.model_validate({"schema_version": 1})
    assert old.output_item_count is None and old.output_items_scanned is None
    assert old.output_item_type_counts == {} and old.terminal_status is None
    assert old.output_item_scope is None
    valid = dict(output_item_count=501, output_items_scanned=501,
                 output_item_type_counts={"reasoning": 500, "message": 1}, terminal_status="completed")
    assert diagnostics.DiagnosticSummary.model_validate(valid).output_item_count == 501
    for changes in (dict(output_item_type_counts={"private-key": 501}),
                    dict(output_item_type_counts={"message": -1}),
                    dict(output_item_type_counts={"message": True}),
                    dict(output_items_scanned=500), dict(output_item_count=500),
                    dict(terminal_status="provider-prose"), dict(output_item_scope="provider-prose")):
        with pytest.raises(ValidationError):
            diagnostics.DiagnosticSummary.model_validate({**valid, **changes})


def test_diagnostic_scan_covers_both_approved_provider_collection_limits():
    from src.auth_drivers.article_review_openai_api import MAX_RESPONSE_OUTPUT_ITEMS
    from src.auth_drivers.article_review_anthropic_api import MAX_RESPONSE_CONTENT_BLOCKS

    for count, observer, field, item in (
        (MAX_RESPONSE_OUTPUT_ITEMS, diagnostics.observe_openai_response, "output", dict(type="reasoning")),
        (MAX_RESPONSE_CONTENT_BLOCKS, diagnostics.observe_anthropic_response, "content", dict(type="thinking")),
    ):
        with diagnostics.diagnostic_scope() as capture:
            observer({field: [item] * count})
        summary = capture.summary()
        assert summary.output_items_scanned == summary.output_item_count == count
        assert summary.dropped_snapshots == 0


def claude_frames(delivery, value):
    from claude_agent_sdk import TextBlock, ThinkingBlock
    from tests.test_sa_article_review_claude_diagnostics import frames

    items = frames()
    if delivery == "tool_use":
        tail = items[1].content[0]
        tail.input = value
        items[-1].structured_output = value
    else:
        tail = TextBlock(text=value)
        items.pop(2)
        items[-1].stop_reason = "end_turn"
    items[1].content = [ThinkingBlock(thinking="HIDDEN-CLAUDE-REASONING", signature="sig")] * 500 + [tail]
    return items


@pytest.mark.parametrize("delivery", ["tool_use", "text"])
def test_claude_sdk_assistant_tail_counts_survive_result(delivery):
    from tests.test_sa_article_review_claude_diagnostics import read

    value = {"ok": True} if delivery == "tool_use" else "PRIVATE-VISIBLE-TAIL"
    items = claude_frames(delivery, value)
    with diagnostics.diagnostic_scope() as capture:
        result = read(items, limit=1048576)
    summary = capture.summary()
    assert summary.output_item_scope == "claude_assistant_content"
    assert summary.output_item_count == summary.output_items_scanned == 501
    assert summary.output_item_type_counts == {"thinking": 500, delivery: 1}
    assert summary.terminal_status == ("tool_use" if delivery == "tool_use" else "end_turn")
    assert summary.finish_reason == summary.terminal_status
    assert result["status"] == "completed"
    assert summary.capture_status == "complete" and summary.dropped_snapshots == 0
    kind = "tool_input" if delivery == "tool_use" else "response_text"
    private = capture.private_record()
    assert any(row["kind"] == kind and row["value"] == value for row in private["snapshots"])
    assert "HIDDEN-CLAUDE-REASONING" not in json.dumps(private)


@pytest.mark.parametrize("delivery", ["tool_use", "text"])
@pytest.mark.parametrize("bound", ["secret", "bytes"])
def test_claude_sdk_scoped_counts_preserve_capture_safety(delivery, bound):
    from tests.test_sa_article_review_claude_diagnostics import read
    from tests.test_sa_article_review_claude_sdk_cleanup import WIRE

    text = "PRIVATE-CLAUDE-SECRET" if bound == "secret" else "x" * 100
    value = {"visible": text} if delivery == "tool_use" else text
    options = dict(secrets=(text,)) if bound == "secret" else dict(max_capture_bytes=32)
    with diagnostics.diagnostic_scope(**options) as capture:
        read(claude_frames(delivery, value), limit=1048576,
             wire={**WIRE, "response_schema": {"type": "object"}})
    summary = capture.summary()
    assert summary.output_item_scope == "claude_assistant_content"
    assert summary.output_item_count == summary.output_items_scanned == 501
    assert summary.output_item_type_counts == {"thinking": 500, delivery: 1}
    assert summary.capture_status == ("redacted" if bound == "secret" else "truncated")
    private = capture.private_record()
    assert text not in json.dumps(private)
    assert "HIDDEN-CLAUDE-REASONING" not in json.dumps(private)
    assert len(private["snapshots"]) <= 8


@pytest.mark.parametrize("empty", [False, True])
def test_claude_counts_describe_only_latest_assistant_container(empty):
    from claude_agent_sdk import AssistantMessage, TextBlock, ThinkingBlock
    from tests.test_sa_article_review_claude_diagnostics import read

    items = claude_frames("tool_use", {"ok": True})
    content = [] if empty else [ThinkingBlock(thinking="HIDDEN-LATER-REASONING", signature="sig")] * 2 + [
        TextBlock(text="LAST-VISIBLE")]
    items.insert(-1, AssistantMessage(model=items[1].model, content=content))
    with diagnostics.diagnostic_scope() as capture:
        read(items, limit=1048576)
    summary = capture.summary()
    assert summary.output_item_scope == "claude_assistant_content"
    assert summary.output_item_count == summary.output_items_scanned == (0 if empty else 3)
    assert summary.output_item_type_counts == ({} if empty else {"thinking": 2, "text": 1})
    assert summary.capture_status == "complete" and summary.dropped_snapshots == 0
    assert summary.terminal_status == "tool_use"
    private = capture.private_record()
    assert "HIDDEN-" not in json.dumps(private)
    if not empty:
        assert any(row["value"] == "LAST-VISIBLE" for row in private["snapshots"])


def test_claude_result_alone_does_not_fabricate_container_counts_or_completion_status():
    from tests.test_sa_article_review_claude_diagnostics import frames

    with diagnostics.diagnostic_scope() as capture:
        diagnostics.observe_claude_result(frames()[-1])
    summary = capture.summary()
    assert summary.output_item_scope is None
    assert summary.output_item_count is None and summary.output_items_scanned is None
    assert summary.output_item_type_counts == {}
    assert summary.terminal_status == "tool_use"


def test_claude_block_categories_use_sdk_instances_not_class_names():
    from claude_agent_sdk import ThinkingBlock as SDKThinkingBlock

    class DerivedThinking(SDKThinkingBlock):
        pass

    class ThinkingBlock:
        thinking = "HIDDEN-UNRELATED-CLASS"

    with diagnostics.diagnostic_scope() as capture:
        capture.collection([DerivedThinking(thinking="HIDDEN-SDK-SUBCLASS", signature="sig"), ThinkingBlock()])
    summary = capture.summary()
    assert summary.output_item_count == summary.output_items_scanned == 2
    assert summary.output_item_type_counts == {"thinking": 1, "malformed": 1}
    assert summary.output_item_scope == "claude_assistant_content"
    assert "HIDDEN-" not in json.dumps(capture.private_record())
