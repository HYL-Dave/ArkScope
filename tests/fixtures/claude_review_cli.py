"""Offline stream-json peer. Run only through the test's explicit Python argv."""

import json
import sys
import time


def emit(value):
    print(json.dumps(value), flush=True)


mode = sys.argv[1]
assert mode in {"success", "early_abort", "wait", "rate_allowed", "rate_warning", "rate_rejected",
                "unknown_system", "unknown_message", "informational", "late_rate_warning"}
assert "--version" not in sys.argv
schema = json.loads(sys.argv[sys.argv.index("--json-schema") + 1])
assert schema["type"] == "object" and schema["required"] == ["ok"]
assert sys.argv[sys.argv.index("--permission-mode") + 1] == "dontAsk"
assert sys.argv[sys.argv.index("--tools") + 1] == ""
assert "--strict-mcp-config" in sys.argv
model = "claude-sonnet-5-5"
session = "fixture-session"
value = {"ok": True}
for line in sys.stdin:
    request = json.loads(line)
    if request["type"] == "control_request":
        assert request["request"]["subtype"] == "initialize"
        emit({"type": "control_response", "response": {"subtype": "success",
            "request_id": request["request_id"], "response": {}}})
        continue
    assert request["type"] == "user"
    emit({"type": "system", "subtype": "init", "apiKeySource": "none", "model": model,
          "tools": ["StructuredOutput"], "mcp_servers": [], "session_id": session})
    if mode == "wait":
        continue
    if mode == "early_abort":
        emit({"type": "assistant", "message": {"model": model, "content": [
            {"type": "text", "text": "x" * 24000}]}, "parent_tool_use_id": None})
        continue
    if mode.startswith("rate_"):
        emit({"type": "rate_limit_event", "uuid": "fixture-event", "session_id": session,
              "rate_limit_info": {"status": {"rate_allowed": "allowed", "rate_warning": "allowed_warning",
                                             "rate_rejected": "rejected"}[mode],
                                  "rateLimitType": "five_hour"}})
    elif mode == "unknown_system":
        emit({"type": "system", "subtype": "new_sdk_notice", "session_id": session})
    elif mode == "unknown_message":
        emit({"type": "stream_event", "uuid": "fixture-event", "session_id": session,
              "event": {"private": "PRIVATE-CANARY"}})
    elif mode == "informational":
        emit({"type": "system", "subtype": "thinking_tokens", "session_id": session, "tokens": 12})
        emit({"type": "system", "subtype": "task_started", "session_id": session,
              "uuid": "fixture", "task_id": "fixture", "description": "PRIVATE-CANARY"})
    emit({"type": "assistant", "message": {"model": model, "content": [
        {"type": "tool_use", "id": "s1", "name": "StructuredOutput", "input": value}]},
        "parent_tool_use_id": None})
    emit({"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "s1", "content": "Structured output provided successfully"}]},
        "parent_tool_use_id": None, "tool_use_result": "Structured output provided successfully"})
    if mode == "late_rate_warning":
        emit({"type": "rate_limit_event", "uuid": "fixture-event", "session_id": session,
              "rate_limit_info": {"status": "allowed_warning", "rateLimitType": "seven_day_overage_included",
                                  "overageStatus": "rejected", "utilization": 0.75}})
    emit({"type": "result", "subtype": "success", "duration_ms": 1, "duration_api_ms": 1,
        "is_error": False, "num_turns": 1, "session_id": session, "stop_reason": "tool_use",
        "terminal_reason": "completed", "total_cost_usd": 0.1, "permission_denials": [],
        "result": json.dumps(value), "structured_output": value,
        "modelUsage": {model: {"inputTokens": 1, "outputTokens": 2, "webSearchRequests": 0}}})

# A real EOF flush interval makes concurrent closes observable, without networking.
time.sleep(60 if mode == "wait" else 2 if mode == "early_abort" else 0.03)
