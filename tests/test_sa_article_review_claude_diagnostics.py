"""Fixed Claude checkpoints, never provider-controlled diagnostic text."""

import asyncio
from types import SimpleNamespace

import pytest
from claude_agent_sdk import (AssistantMessage, ResultMessage, SystemMessage, TextBlock,
                              ToolResultBlock, ToolUseBlock, UserMessage)

from src.auth_drivers import article_review_claude as claude
from src.sa.article_review_route import ReviewUnavailable
from tests.test_sa_article_review_claude_sdk_cleanup import WIRE, CONTROLS


def frames():
    return [
        SystemMessage(subtype="init", data=dict(apiKeySource="none", model=CONTROLS["model"],
                      tools=["StructuredOutput"], mcp_servers=[], session_id="fixture-session")),
        AssistantMessage(model=CONTROLS["model"], content=[ToolUseBlock(
            id="s1", name="StructuredOutput", input={"ok": True})]),
        UserMessage(content=[ToolResultBlock(tool_use_id="s1", content="Structured output provided successfully")]),
        ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False,
            num_turns=1, session_id="fixture-session", stop_reason="tool_use", terminal_reason="completed",
            total_cost_usd=.1, structured_output={"ok": True},
            model_usage={CONTROLS["model"]: dict(inputTokens=1, outputTokens=2)}),
    ]


def read(items, *, limit=8192, wire=WIRE):
    async def scenario():
        async def stream():
            for item in items:
                yield item
        return await claude._read_result(stream(), wire=wire, controls=CONTROLS,
            limit=limit, deadline=asyncio.get_running_loop().time() + 1)
    return asyncio.run(scenario())


def failure(items, detail, *, kind="response_structure", limit=8192, wire=WIRE):
    with pytest.raises(ReviewUnavailable) as caught:
        read(items, limit=limit, wire=wire)
    assert caught.value.failure.detail == detail
    assert caught.value.failure.kind == kind
    assert caught.value.__context__ is caught.value.__cause__ is None
    assert "provider-private" not in str(caught.value) + caught.value.failure.model_dump_json()
    return caught.value


@pytest.mark.parametrize("status", [100, 200, 399, 400, 429, 500, 599])
def test_integer_api_error_status_preserved_without_message(status):
    items = frames()
    items[-1].api_error_status = status
    items[-1].is_error = True
    items[-1].errors = ["provider-private-message"]
    items[-1].result = "provider-private-message"
    exc = failure(items, "claude_api_error", kind="http")
    assert exc.failure.http_status == status
    assert exc.failure.provider_type is exc.failure.provider_code is exc.failure.provider_param is None


@pytest.mark.parametrize("status", [99, 600, True, False, "429", 429.0, [], {}])
def test_non_http_api_status_is_fixed_checkpoint(status):
    items = frames()
    items[-1].api_error_status = status
    exc = failure(items, "claude_result_api_status")
    assert exc.failure.http_status is None


@pytest.mark.parametrize("field,value,detail", [
    ("session_id", "provider-private", "claude_result_session"),
    ("permission_denials", [{"tool_name": "provider-private"}], "claude_result_permission_denials"),
    ("deferred_tool_use", {"input": "provider-private"}, "claude_result_deferred_tool"),
    ("origin", {"kind": "provider-private"}, "claude_result_origin"),
    ("num_turns", True, "claude_result_turns"),
    ("num_turns", 0, "claude_result_turns"),
    ("is_error", True, "claude_result_error"),
    ("errors", ["provider-private"], "claude_result_errors"),
    ("subtype", "provider-private", "claude_result_subtype"),
    ("subtype", {}, "claude_result_subtype"),
    ("subtype", "error_during_execution", "claude_subtype_execution_error"),
    ("subtype", "error_max_turns", "claude_subtype_max_turns"),
    ("subtype", "error_max_structured_output_retries", "claude_subtype_structured_output_retries"),
    ("subtype", "error_max_budget_usd", "claude_subtype_budget_error"),
    ("terminal_reason", "provider-private", "claude_result_terminal_reason"),
    ("terminal_reason", [], "claude_result_terminal_reason"),
    ("stop_reason", "provider-private", "claude_result_stop_reason"),
    ("stop_reason", [], "claude_result_stop_reason"),
    ("stop_reason", "stop_sequence", "claude_stop_sequence"),
    ("stop_reason", "pause_turn", "claude_stop_pause_turn"),
    ("stop_reason", "tool_deferred", "claude_stop_tool_deferred"),
    ("result", {}, "claude_result_text"),
    ("structured_output", {"bad": "provider-private"}, "claude_output_schema"),
])
def test_result_guards_are_distinct_fixed_checkpoints(field, value, detail):
    items = frames()
    setattr(items[-1], field, value)
    failure(items, detail)


@pytest.mark.parametrize("reason,detail", [
    ("max_turns", "claude_terminal_max_turns"),
    ("aborted_streaming", "claude_terminal_aborted_streaming"),
    ("aborted_tools", "claude_terminal_aborted_tools"),
    ("budget_exhausted", "claude_terminal_budget_exhausted"),
    ("structured_output_retry_exhausted", "claude_terminal_structured_output_retry_exhausted"),
    ("blocking_limit", "claude_terminal_blocking_limit"),
    ("rapid_refill_breaker", "claude_terminal_rapid_refill_breaker"),
    ("prompt_too_long", "claude_terminal_prompt_too_long"),
    ("image_error", "claude_terminal_image_error"),
    ("model_error", "claude_terminal_model_error"),
    ("api_error", "claude_terminal_api_error"),
    ("malformed_tool_use_exhausted", "claude_terminal_malformed_tool_use_exhausted"),
    ("stop_hook_prevented", "claude_terminal_stop_hook_prevented"),
    ("hook_stopped", "claude_terminal_hook_stopped"),
    ("tool_deferred", "claude_terminal_tool_deferred"),
    ("background_requested", "claude_terminal_background_requested"),
    ("tool_deferred_unavailable", "claude_terminal_tool_deferred_unavailable"),
    ("turn_setup_failed", "claude_terminal_turn_setup_failed"),
])
def test_known_terminal_reason_has_fixed_result_code(reason, detail):
    items = frames()
    items[-1].terminal_reason = reason
    failure(items, detail)


@pytest.mark.parametrize("field,value,detail", [
    ("model", "claude-opus-5-5", "claude_model_mismatch"),
    ("tools", ["provider-private"], "claude_init_tools"),
    ("mcp_servers", ["provider-private"], "claude_init_mcp"),
    ("session_id", "", "claude_init_session"),
])
def test_init_checkpoints(field, value, detail):
    items = frames()
    items[0].data[field] = value
    failure(items, detail)


@pytest.mark.parametrize("fault,detail", [
    ("end", "claude_stream_end"), ("system", "claude_system_sequence"),
    ("before_init", "claude_before_init"), ("assistant_parent", "claude_assistant_parent"),
    ("assistant_error", "claude_assistant_error"), ("structured", "claude_structured_tool"),
    ("tool", "claude_unexpected_tool"), ("block", "claude_assistant_block"),
    ("user_origin", "claude_user_origin"), ("user_content", "claude_user_content"),
    ("tool_result", "claude_tool_result"), ("usage_provider", "claude_usage_provider"),
    ("usage_web", "claude_usage_web_search"),
])
def test_stream_checkpoints(fault, detail):
    items = frames()
    if fault == "end": items.pop()
    elif fault == "system": items[0].subtype = "provider-private"
    elif fault == "before_init": items.pop(0)
    elif fault == "assistant_parent": items[1].parent_tool_use_id = "provider-private"
    elif fault == "assistant_error": items[1].error = "provider-private"
    elif fault == "structured": items[1].content[0].id = ""
    elif fault == "tool": items[1].content[0].name = "provider-private"
    elif fault == "block": items[1].content = [ToolResultBlock(tool_use_id="s1")]
    elif fault == "user_origin": items[2].origin = {"kind": "provider-private"}
    elif fault == "user_content": items[2].content = "provider-private"
    elif fault == "tool_result": items[2].content[0].tool_use_id = "provider-private"
    elif fault == "usage_provider": items[-1].model_usage[CONTROLS["model"]]["provider"] = "provider-private"
    elif fault == "usage_web": items[-1].model_usage[CONTROLS["model"]]["webSearchRequests"] = 1
    failure(items, detail)


@pytest.mark.parametrize("fault,detail", [("message", "claude_message_bytes"),
    ("stream", "claude_stream_bytes"), ("text", "claude_result_text_bytes"),
    ("output", "claude_output_bytes")])
def test_byte_limits_have_distinct_details(monkeypatch, fault, detail):
    monkeypatch.setattr(claude, "MAX_MODEL_PAYLOAD_BYTES", 512)
    items = frames()
    wire = WIRE
    if fault == "message": items[1].content = [TextBlock(text="x" * 6000)]
    elif fault == "stream":
        items[1:1] = [AssistantMessage(model=CONTROLS["model"], content=[TextBlock(text="x" * 1000)])] * 10
    elif fault == "text": items[-1].result = "x" * 1000
    else:
        wire = {**WIRE, "response_schema": {"type": "object"}}
        items[-1].structured_output = {"padding": "x" * 1000}
    exc = failure(items, detail, limit=512, wire=wire)
    assert str(exc) == "review_result_limit"


@pytest.mark.parametrize("step", ["stream", "child", "reap"])
@pytest.mark.parametrize("fault", ["error", "deadline"])
def test_cleanup_failure_reports_actual_step(monkeypatch, step, fault):
    events = []

    async def close(name):
        events.append(name)
        if name == step:
            if fault == "error": raise RuntimeError("provider-private")
            await asyncio.sleep(10)

    monkeypatch.setattr(claude.facade, "_CLAUDE_SHUTDOWN_TIMEOUT_S", .01)
    monkeypatch.setattr(claude, "_REAP_TIMEOUT_S", .01)
    monkeypatch.setattr(claude.facade, "_reap_owned_child", lambda pid: close("reap"))
    assert asyncio.run(claude._cleanup_owned(
        stream=SimpleNamespace(aclose=lambda: close("stream")),
        child=SimpleNamespace(close=lambda: close("child")), directory=None)) == (step,)
    assert events == ["stream", "child", "reap"]


@pytest.mark.parametrize("field,value", [("model_usage", []), ("model_usage", {CONTROLS["model"]: []}),
    ("model_usage", {CONTROLS["model"]: {"outputTokens": -1}}), ("usage", "provider-private")])
def test_malformed_usage_has_fixed_checkpoint(field, value):
    items = frames()
    setattr(items[-1], field, value)
    failure(items, "claude_usage_shape")


def test_nonfinite_message_has_fixed_serialization_checkpoint():
    items = frames()
    items[-1].model_usage[CONTROLS["model"]]["outputTokens"] = float("nan")
    failure(items, "claude_message_encoding")


@pytest.mark.parametrize("fields,detail,kind", [
    ({"subtype": "error_during_execution", "terminal_reason": "api_error"},
     "claude_subtype_execution_error", "response_structure"),
    ({"subtype": "error_max_turns", "terminal_reason": "max_turns"},
     "claude_subtype_max_turns", "response_structure"),
    ({"subtype": "error_during_execution", "terminal_reason": "api_error", "api_error_status": 429},
     "claude_api_error", "http"),
    ({"permission_denials": ["provider-private"], "api_error_status": 429},
     "claude_result_permission_denials", "response_structure"),
])
def test_diagnostic_precedence_is_fixed(fields, detail, kind):
    items = frames()
    for field, value in fields.items(): setattr(items[-1], field, value)
    failure(items, detail, kind=kind)
