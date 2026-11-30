"""OpenAI Responses transport policy.

This covers ONLY the OpenAI Agents SDK Responses transport global. It does not
cover frontend SSE, Anthropic streaming, market-data websockets, or native-host
capture. WebSocket transport can still be appropriate for selected long/tool
heavy runs, but ArkScope defaults to the SDK's HTTP transport and keeps
websocket as an explicit opt-in.
"""

from __future__ import annotations


def test_openai_responses_transport_defaults_to_http(monkeypatch):
    from src.agents.openai_agent.agent import _openai_responses_transport_from_env

    monkeypatch.delenv("ARKSCOPE_OPENAI_RESPONSES_TRANSPORT", raising=False)

    assert _openai_responses_transport_from_env() == "http"


def test_openai_responses_transport_websocket_is_explicit_opt_in(monkeypatch):
    from src.agents.openai_agent.agent import _openai_responses_transport_from_env

    monkeypatch.setenv("ARKSCOPE_OPENAI_RESPONSES_TRANSPORT", " websocket ")

    assert _openai_responses_transport_from_env() == "websocket"


def test_openai_responses_transport_invalid_value_falls_back_to_http(monkeypatch):
    from src.agents.openai_agent.agent import _openai_responses_transport_from_env

    monkeypatch.setenv("ARKSCOPE_OPENAI_RESPONSES_TRANSPORT", "fast")

    assert _openai_responses_transport_from_env() == "http"


def test_configure_openai_responses_transport_calls_sdk_with_resolved_value(monkeypatch):
    import src.agents.openai_agent.agent as oa

    calls: list[str] = []
    monkeypatch.setenv("ARKSCOPE_OPENAI_RESPONSES_TRANSPORT", "websocket")

    oa._configure_openai_responses_transport(set_transport=calls.append)

    assert calls == ["websocket"]
def test_app_does_not_export_sdk_traces_with_an_ambient_key(tmp_path):
    import os
    from pathlib import Path
    import subprocess
    import sys
    from textwrap import dedent

    code = dedent("""
        from agents import trace, set_tracing_disabled
        from agents.tracing import get_trace_provider
        from agents.tracing.processors import BackendSpanExporter
        attempts = []
        BackendSpanExporter.export = lambda self, items, *a, **k: attempts.extend(items)
        set_tracing_disabled(False)
        with trace("offline control"):
            pass
        get_trace_provider().force_flush()
        assert attempts, "control did not reach the intercepted SDK exporter"
        attempts.clear()
        import src.agents.openai_agent.agent
        with trace("after app import") as t:
            pass
        get_trace_provider().force_flush()
        assert not attempts and t.export() is None, "unexpected SDK telemetry"
        set_tracing_disabled(False)
        with trace("isolated SDK override") as reenabled:
            pass
        get_trace_provider().force_flush()
        assert reenabled.export() is not None and not attempts, "default exporter was retained"
    """)
    root = Path(__file__).resolve().parents[1]
    env = dict(os.environ, HOME=str(tmp_path), OPENAI_API_KEY="synthetic-no-network",
               OPENAI_AGENTS_DISABLE_TRACING="0", PYTHONDONTWRITEBYTECODE="1")
    subprocess.run(
        [sys.executable, "-B", "-c", code], cwd=root, env=env, check=True, timeout=30,
    )
