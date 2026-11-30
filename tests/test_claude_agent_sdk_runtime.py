from __future__ import annotations

import asyncio
from pathlib import Path

import pytest


def _clear_runtime_cache(mod) -> None:
    mod.require_reviewed_claude_agent_runtime.cache_clear()


@pytest.mark.parametrize("configured,expected", [(8192, 8192), (128000, 128000), (256000, 128000)])
@pytest.mark.parametrize("model,family", [("claude-opus-5-5", "opus"), ("claude-fable-5-2", "fable")])
def test_review_output_cap_matches_bundled_cli_catalog(configured, expected, model, family):
    from src.auth_drivers import claude_agent_sdk_runtime as mod

    # This is the baked model catalog of SDK 0.2.181 / CLI 2.1.323, not an API probe.
    raw = mod._bundled_cli_path().read_bytes()
    marker = f'id:"{model}",family:"{family}"'.encode()
    assert raw.count(marker) == 1
    entry = raw.split(marker, 1)[1].split(b'},{id:', 1)[0]
    assert b'max_output_tokens:{default:128000,upper:128000}' in entry
    assert mod.review_request_output_cap(model, configured) == expected


@pytest.mark.parametrize("model,configured", [
    ("claude-opus-5-5-unknown", 128000), ("opus", 128000),
    ("claude-opus-5-5", True), ("claude-opus-5-5", 0),
])
def test_review_opus_cap_does_not_accept_unregistered_models_or_invalid_limits(model, configured):
    from src.auth_drivers import claude_agent_sdk_runtime as mod
    from src.sa.article_review_route import ReviewUnavailable

    with pytest.raises(ReviewUnavailable, match="^review_controls_unsupported$"):
        mod.review_request_output_cap(model, configured)


def test_installed_claude_runtime_admits_consistent_supported_identity():
    from importlib.metadata import version
    from src.auth_drivers import claude_agent_sdk_runtime as mod

    _clear_runtime_cache(mod)
    runtime = mod.require_reviewed_claude_agent_runtime()

    assert runtime.sdk_version == runtime.sdk_module_version == version("claude-agent-sdk")
    assert runtime.cli_metadata_version == runtime.cli_binary_version
    assert runtime.cli_path.is_file()
    assert runtime.cli_path.parent.name == "_bundled"


@pytest.mark.parametrize(
    ("seam", "value"),
    (
        ("_distribution_version", "0.2.151"),
        ("_sdk_module_version", "0.2.151"),
        ("_cli_metadata_version", "2.1.258"),
        ("_probe_cli_version", "2.1.258"),
        ("_distribution_version", "0.2.162"),
        ("_distribution_version", "0.2.164"),
        ("_sdk_module_version", "0.2.164"),
        ("_cli_metadata_version", "2.1.285"),
        ("_probe_cli_version", "2.1.287"),
        ("_distribution_version", "0.2.166"),
        ("_sdk_module_version", "0.2.166"),
        ("_cli_metadata_version", "2.1.295"),
        ("_probe_cli_version", "2.1.295"),
        ("_distribution_version", "0.2.180"),
        ("_sdk_module_version", "0.2.182"),
        ("_cli_metadata_version", "2.1.322"),
        ("_probe_cli_version", "2.1.324"),
    ),
)
def test_reviewed_claude_runtime_rejects_each_version_drift(
    monkeypatch, seam, value
):
    from src.auth_drivers import claude_agent_sdk_runtime as mod

    if seam == "_probe_cli_version":
        monkeypatch.setattr(mod, seam, lambda _path: value)
    else:
        monkeypatch.setattr(mod, seam, lambda: value)
    _clear_runtime_cache(mod)

    with pytest.raises(mod.ClaudeAgentSdkRuntimeIncompatible):
        mod.require_reviewed_claude_agent_runtime()

    _clear_runtime_cache(mod)


@pytest.mark.parametrize("sdk,cli", [
    ("0.2.163", "2.1.286"), ("0.2.165", "2.1.294"),
    ("0.2.166", "2.1.295"),
])
def test_claude_runtime_below_minimum_is_rejected(monkeypatch, sdk, cli):
    from src.auth_drivers import claude_agent_sdk_runtime as mod

    monkeypatch.setattr(mod, "_distribution_version", lambda: sdk)
    monkeypatch.setattr(mod, "_sdk_module_version", lambda: sdk)
    monkeypatch.setattr(mod, "_cli_metadata_version", lambda: cli)
    monkeypatch.setattr(mod, "_probe_cli_version", lambda _path: cli)
    _clear_runtime_cache(mod)
    try:
        with pytest.raises(mod.ClaudeAgentSdkRuntimeIncompatible):
            mod.require_reviewed_claude_agent_runtime()
    finally:
        _clear_runtime_cache(mod)


def test_newer_consistent_claude_runtime_logs_once_and_retains_observed_identity(monkeypatch, caplog):
    from src.auth_drivers import claude_agent_sdk_runtime as mod
    from src.auth_drivers import sdk_compatibility
    monkeypatch.setattr(sdk_compatibility, "_logged_packages", set(), raising=False)

    monkeypatch.setattr(mod, "_distribution_version", lambda: "0.2.182")
    monkeypatch.setattr(mod, "_sdk_module_version", lambda: "0.2.182")
    monkeypatch.setattr(mod, "_cli_metadata_version", lambda: "2.1.324")
    monkeypatch.setattr(mod, "_probe_cli_version", lambda _: "2.1.324")
    _clear_runtime_cache(mod)
    try:
        with caplog.at_level("WARNING"):
            runtime = mod.require_reviewed_claude_agent_runtime()
            _clear_runtime_cache(mod)
            mod.require_reviewed_claude_agent_runtime()
        assert runtime.sdk_version == "0.2.182" and runtime.cli_binary_version == "2.1.324"
        messages = [r.message for r in caplog.records if "sdk_unverified" in r.message]
        assert len(messages) == 2
        assert sum("claude-agent-sdk" in message for message in messages) == 1
        assert sum("claude-cli" in message for message in messages) == 1
    finally:
        _clear_runtime_cache(mod)


def test_reviewed_claude_runtime_rejects_missing_bundled_binary(
    tmp_path, monkeypatch
):
    from src.auth_drivers import claude_agent_sdk_runtime as mod

    monkeypatch.setattr(mod, "_bundled_cli_path", lambda: tmp_path / "missing-claude")
    _clear_runtime_cache(mod)

    with pytest.raises(
        mod.ClaudeAgentSdkRuntimeIncompatible, match="bundled Claude Code CLI"
    ):
        mod.require_reviewed_claude_agent_runtime()

    _clear_runtime_cache(mod)


def test_claude_child_environment_blanks_every_unapproved_parent_value():
    from src.auth_drivers import claude_agent_sdk_runtime as mod

    child = mod.build_claude_child_environment(
        token="setup-token",
        config_dir="/tmp/isolated-claude",
        source={
            "HOME": "/tmp/home",
            "PATH": "/usr/bin",
            "LANG": "C.UTF-8",
            "OPENAI_API_KEY": "must-not-cross",
            "AWS_SECRET_ACCESS_KEY": "must-not-cross",
            "CLAUDE_CODE_OAUTH_TOKEN": "ambient-token",
            "ANTHROPIC_API_KEY": "ambient-key",
            "CLAUDE_CONFIG_DIR": "/tmp/ambient-claude",
            "CLAUDE_CODE_SDK_READS_SESSION_STATE": "0",
            "CLAUDE_CODE_MAX_OUTPUT_TOKENS": "8192",
        },
    )

    assert child["HOME"] == "/tmp/home"
    assert child["PATH"] == "/usr/bin"
    assert child["LANG"] == "C.UTF-8"
    assert child["OPENAI_API_KEY"] == ""
    assert child["AWS_SECRET_ACCESS_KEY"] == ""
    assert child["ANTHROPIC_API_KEY"] == ""
    assert child["CLAUDE_CODE_ENTRYPOINT"] == "sdk-py"
    assert child["TRACEPARENT"] == ""
    assert child["TRACESTATE"] == ""
    assert child["BAGGAGE"] == ""
    assert child["CLAUDE_CODE_SDK_READS_SESSION_STATE"] == "1"
    assert child["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] == ""
    assert child["CLAUDE_CODE_OAUTH_TOKEN"] == "setup-token"
    assert child["CLAUDE_CONFIG_DIR"] == "/tmp/isolated-claude"
    assert "must-not-cross" not in child.values()
    assert "ambient-token" not in child.values()


@pytest.mark.parametrize("request_cap", ["1", "2048", "8192", "32768"])
def test_review_controls_stay_closed_with_per_request_env_cap(monkeypatch, request_cap):
    from src.auth_drivers import claude_agent_sdk_runtime as mod
    from src.sa.article_review_route import ReviewUnavailable

    monkeypatch.setenv("CLAUDE_CODE_MAX_OUTPUT_TOKENS", request_cap)
    monkeypatch.setattr(mod, "REVIEW_SUPPORTED_PARAMETERS", frozenset({"effort", "max_output_tokens"}))
    with pytest.raises(ReviewUnavailable, match="^review_controls_unsupported$"):
        mod.require_review_controls({"model": "claude-sonnet-5-5", "effort": "high", "max_output_tokens": 8192})


def test_sdk_reader_can_buffer_recovery_before_max_tokens_is_consumed():
    """SDK buffering characterization, not a real CLI recovery or token-bound proof."""
    from claude_agent_sdk._internal.query import Query

    async def check():
        buffered, finish = asyncio.Event(), asyncio.Event()

        class Frames:
            async def read_messages(self):
                yield dict(type="stream_event", uuid="limit", session_id="fixture-session",
                    parent_tool_use_id=None, event=dict(type="message_delta",
                        delta=dict(stop_reason="max_tokens", stop_sequence=None),
                        usage=dict(output_tokens=8192)))
                yield dict(type="stream_event", uuid="recovery", session_id="fixture-session",
                    parent_tool_use_id=None, event=dict(type="message_start", message=dict(
                        id="next-request", type="message", role="assistant", model="claude-sonnet-5-5",
                        content=[], stop_reason=None, stop_sequence=None,
                        usage=dict(input_tokens=12, output_tokens=1))))
                buffered.set()
                await finish.wait()

            async def write(self, data):
                pytest.fail("reading regular SDK messages must not require a host acknowledgement")

            async def close(self):
                finish.set()

        query = Query(Frames(), is_streaming_mode=True)
        messages = query.receive_messages()
        try:
            await query.start()
            # The actual reader advances past the next request before any consumer read.
            await asyncio.wait_for(buffered.wait(), timeout=1)
            first = await asyncio.wait_for(anext(messages), timeout=1)
            assert first["event"]["delta"]["stop_reason"] == "max_tokens"
            # Closing cannot retract the already-buffered next-request event.
            await query.close()
            second = await asyncio.wait_for(anext(messages), timeout=1)
            assert second["event"]["message"]["id"] == "next-request"
        finally:
            await messages.aclose()
            await query.close()
            query.close_receive_stream()

    asyncio.run(check())


def test_installed_sdk_transport_receives_the_closed_child_environment(monkeypatch):
    from claude_agent_sdk import ClaudeAgentOptions
    from claude_agent_sdk._internal.transport import subprocess_cli
    from src.auth_drivers import claude_agent_sdk_runtime as mod

    monkeypatch.setenv("OPENAI_API_KEY", "must-not-cross")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "must-not-cross")
    captured = {}

    class Process:
        stdin = None
        stdout = None
        stderr = None
        returncode = 0

    async def fake_open_process(*command, **kwargs):
        captured.update(command=command, **kwargs)
        return Process()

    monkeypatch.setattr(subprocess_cli.anyio, "open_process", fake_open_process)
    options = ClaudeAgentOptions(
        cli_path=str(mod.require_reviewed_claude_agent_runtime().cli_path),
        cwd="/tmp",
        env=mod.build_claude_child_environment(
            token="setup-token",
            config_dir="/tmp/isolated-claude",
        ),
    )
    transport = subprocess_cli.SubprocessCLITransport(prompt="probe", options=options)
    async def exercise():
        try:
            await transport.connect()
            transport._check_claude_version({
                "type": "system", "subtype": "init", "claude_code_version": "2.1.323",
            })
            assert transport._version_checked
        finally:
            await transport.close()

    asyncio.run(exercise())
    assert transport._process is None

    process_env = captured["env"]
    assert process_env["HOME"] == options.env["HOME"]
    assert process_env["OPENAI_API_KEY"] == ""
    assert process_env["AWS_SECRET_ACCESS_KEY"] == ""
    assert process_env["ANTHROPIC_API_KEY"] == ""
    assert process_env["CLAUDE_CODE_OAUTH_TOKEN"] == "setup-token"
    assert process_env["CLAUDE_CODE_ENTRYPOINT"] == "sdk-py"
    assert process_env["TRACEPARENT"] == ""
    assert process_env["TRACESTATE"] == ""
    assert process_env["BAGGAGE"] == ""
    assert process_env["CLAUDE_CODE_SDK_READS_SESSION_STATE"] == "1"


def test_current_runtime_admission_and_publication_boundary_are_documented():
    root = Path(__file__).resolve().parents[1]
    admission = (
        root / "docs/design/CLAUDE_AGENT_SDK_RUNTIME_ADMISSION.md"
    ).read_text()
    priority_map = (root / "docs/design/PROJECT_PRIORITY_MAP.md").read_text()

    assert "claude-agent-sdk==0.2.181" in admission
    assert "Claude Code CLI 2.1.323" in admission
    assert "claude-sonnet-5-5" in admission
    assert "apiKeySource == \"none\"" in admission
    assert "PreToolUse" in admission and "not part of the shipped path" in admission
    assert "operator-local self-use" in admission
    assert "does not constitute an OS sandbox" in admission
    assert "operator-local self-use" in priority_map
