"""Offline checks of shared model transport, without provider processes."""

import asyncio
from collections import deque
import io
import json
import sys
import time
from types import SimpleNamespace

import pytest

from src.auth_drivers import codex_app_server_runtime as codex
from src.llm_payload_limits import MAX_MODEL_PAYLOAD_BYTES, MODEL_JSON_STRING_BYTES


def test_codex_runtime_admits_model_record_request_budget():
    request_bytes = MODEL_JSON_STRING_BYTES + 65536
    session_bytes = 4 * (2 * MODEL_JSON_STRING_BYTES + 65536)
    runtime = codex.resolve_codex_app_server_runtime(
        executable=sys.executable,
        max_request_bytes=request_bytes,
        max_stdout_bytes=session_bytes,
    )
    assert runtime.max_request_bytes == request_bytes
    assert runtime.max_stdout_bytes == session_bytes


def test_codex_metadata_defaults_stay_small():
    runtime = codex.resolve_codex_app_server_runtime(executable=sys.executable)
    assert runtime.max_request_bytes == 64 * 1024
    assert runtime.max_stdout_bytes == 256 * 1024
    assert runtime.max_stderr_bytes == 64 * 1024


@pytest.mark.parametrize("budget_name,maximum", [
    ("max_request_bytes", MODEL_JSON_STRING_BYTES + 65536),
    ("max_stdout_bytes", 4 * (2 * MODEL_JSON_STRING_BYTES + 65536)),
    ("max_stderr_bytes", 16 * 1024 * 1024),
])
def test_codex_rejects_budget_above_its_allowance(budget_name, maximum):
    with pytest.raises(codex.CodexAppServerRuntimeError, match="adapter_unavailable"):
        codex.resolve_codex_app_server_runtime(
            executable=sys.executable, **{budget_name: maximum + 1},
        )


@pytest.mark.parametrize("text", ["x" * 256, "\x00" * 256, "\u4e2d\U0001f642" * 128])
@pytest.mark.parametrize("tail", ["", "x"])
def test_codex_write_preserves_complete_frame_or_rejects_it(text, tail):
    frame = {"id": 1, "method": "turn/start", "params": {"text": text}}
    encoded = json.dumps(frame, separators=(",", ":")).encode() + b"\n"
    session = object.__new__(codex.CodexJsonlSession)
    session.stdin = io.BytesIO()
    session.poll_check = None
    session.max_request_bytes = len(encoded)
    frame["params"]["text"] += tail
    if tail:
        with pytest.raises(codex.CodexAppServerRuntimeError, match="protocol_resource_exhausted"):
            session._write(frame)
        assert session.stdin.getvalue() == b""
    else:
        session._write(frame)
        assert session.stdin.getvalue() == encoded


def test_codex_stdout_budget_counts_all_frames_not_read_chunks(monkeypatch):
    frame = b'{"method":"test/event","params":{"text":"complete"}}\n'
    chunks = iter((frame[:9], frame[9:] + frame, frame))
    stream = SimpleNamespace(fileno=lambda: 7)
    key = SimpleNamespace(fileobj=stream, data="stdout")
    session = object.__new__(codex.CodexJsonlSession)
    session.poll_check = None
    session.deadline = time.monotonic() + 5
    session.selector = SimpleNamespace(select=lambda wait: [(key, None)], get_map=lambda: {7: key})
    session.process = SimpleNamespace(poll=lambda: None)
    session._messages = deque()
    session.stdout_buffer = bytearray()
    session.stdout_bytes = 0
    session.max_stdout_bytes = 2 * len(frame)
    session.allowed_notifications = frozenset({"test/event"})
    session.rejected_notifications = {}
    monkeypatch.setattr(codex.os, "read", lambda fd, size: next(chunks))
    assert session._next_message()["params"]["text"] == "complete"
    assert session._next_message()["params"]["text"] == "complete"
    with pytest.raises(codex.CodexAppServerRuntimeError, match="protocol_resource_exhausted"):
        session._next_message()


def test_claude_research_options_accept_large_fragmented_jsonl():
    from claude_agent_sdk._internal.transport.subprocess_cli import SubprocessCLITransport
    from src.auth_drivers.claude_code_sdk_driver import AnthropicClaudeCodeSdkDriver
    from src.auth_drivers.protocol import LLMRequest

    request = LLMRequest(model="claude-sonnet-5-5", instructions="Public instructions", input_messages=[])
    options = AnthropicClaudeCodeSdkDriver()._build_options(
        request, "fixture-token", None, "/unused", cli_path="/unused/claude",
    )
    transport = SubprocessCLITransport(prompt="Public question", options=options)
    text = "x" * (2 * 1024 * 1024)
    frame = json.dumps({"type": "result", "result": text}) + "\n"

    async def chunks():
        for start in range(0, len(frame), 65536):
            yield frame[start:start + 65536]

    async def wait():
        return 0

    transport._process = SimpleNamespace(wait=wait)
    transport._stdout_stream = chunks()

    async def read():
        return [message async for message in transport.read_messages()]

    messages = asyncio.run(read())
    assert messages == [{"type": "result", "result": text}]
    assert options.max_buffer_size >= MAX_MODEL_PAYLOAD_BYTES
