"""Initialize-only catalog: no prompt, entitlement claim, or real provider access."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.auth_drivers import claude_model_discovery as mod


def model_info(alias="haiku", resolved="claude-haiku-5-5"):
    return {"value": alias, "resolvedModel": resolved,
            "supportedEffortLevels": ["low", "medium", "high", "xhigh", "max"],
            "supportsAdaptiveThinking": True, "displayName": "untrusted display",
            "description": "private ignored field"}


def test_catalog_is_bounded_candidate_metadata_not_entitlement():
    rows = mod.parse_candidates({"models": [model_info(), model_info("default")],
                                 "account": "must not escape"})
    assert len(rows) == 1
    row = rows[0]
    assert row.id == "claude-haiku-5-5" and row.label == "Claude Haiku 5.5"
    assert row.source == "sdk_candidate"
    assert row.effort_options == ["low", "medium", "high", "xhigh", "max"]
    assert row.supports_adaptive_thinking is True
    assert "private" not in row.model_dump_json()
    assert "account" not in row.model_dump_json()


@pytest.mark.parametrize("info,code", [
    ({}, "discovery_unavailable"),
    ({"models": None}, "protocol_incompatible"),
    ({"models": []}, "discovery_unavailable"),
    ({"models": [model_info()] * 65}, "protocol_resource_exhausted"),
    ({"models": [model_info(resolved="haiku")]}, "protocol_incompatible"),
    ({"models": [{"value": "haiku"}]}, "protocol_incompatible"),
    ({"models": [model_info(resolved="sk-secret\nprivate")]}, "protocol_incompatible"),
])
def test_missing_or_malformed_catalog_has_typed_failure(info, code):
    with pytest.raises(mod.ClaudeCatalogError) as caught:
        mod.parse_candidates(info)
    assert caught.value.code == code
    assert str(caught.value) == code


def test_missing_capabilities_remain_unknown_and_future_models_are_candidates():
    row = mod.parse_candidates({"models": [{"value": "new", "resolvedModel": "claude-future-6"}]})[0]
    assert row.label == row.id == "claude-future-6"
    assert row.effort_options is None and row.supports_adaptive_thinking is None
    assert row.source == "sdk_candidate"


def test_initialize_only_transport_rejects_every_other_request(monkeypatch):
    written = []

    async def write(_self, data):
        written.append(data)

    monkeypatch.setattr(mod.SubprocessCLITransport, "write", write)
    transport = object.__new__(mod.InitializeOnlyTransport)
    allowed = json.dumps({"type": "control_request", "request": {"subtype": "initialize"}})
    asyncio.run(transport.write(allowed))
    for item in ({"type": "user", "message": "NO"},
                 {"type": "control_request", "request": {"subtype": "set_model"}},
                 {"type": "control_response"}):
        with pytest.raises(mod.ClaudeCatalogError):
            asyncio.run(transport.write(json.dumps(item)))
    assert written == [allowed]


@pytest.mark.parametrize("failure", [False, True])
def test_sdk_initialization_uses_closed_options_and_always_disconnects(monkeypatch, tmp_path, failure):
    calls = []
    monkeypatch.setenv("ANTHROPIC_API_KEY", "private-api-key")
    monkeypatch.setenv("UNRELATED_APP_SECRET", "private-value")

    class Client:
        def __init__(self, *, options, transport):
            calls.append(options)
            assert isinstance(transport, mod.InitializeOnlyTransport)

        async def connect(self):
            calls.append("connect")
            if failure:
                raise RuntimeError("private-error")

        async def get_server_info(self):
            calls.append("info")
            return {"models": [model_info()]}

        async def disconnect(self):
            calls.append("disconnect")

    monkeypatch.setattr(mod, "ClaudeSDKClient", Client)
    if failure:
        with pytest.raises(RuntimeError):
            asyncio.run(mod.initialize_candidates("fake-oauth", str(tmp_path), Path("/fake/claude")))
    else:
        assert asyncio.run(mod.initialize_candidates("fake-oauth", str(tmp_path), Path("/fake/claude")))[0].source == "sdk_candidate"
    options = calls[0]
    assert options.tools == options.allowed_tools == options.setting_sources == []
    assert options.mcp_servers == {} and options.strict_mcp_config is True
    assert options.permission_mode == "dontAsk" and options.verbatim_prompts is True
    assert options.disallowed_tools == list(mod.REVIEWED_DISALLOWED_TOOLS)
    assert options.env["ANTHROPIC_API_KEY"] == options.env["UNRELATED_APP_SECRET"] == ""
    assert options.env["CLAUDE_CODE_OAUTH_TOKEN"] == "fake-oauth"
    assert options.env["CLAUDE_CONFIG_DIR"] == str(tmp_path)
    assert str(options.cli_path) == "/fake/claude"
    assert calls[-1] == "disconnect"


def test_driver_missing_token_never_initializes(monkeypatch):
    from tests.test_claude_code_sdk_driver import _make_driver
    monkeypatch.setattr(mod, "discover_candidates", lambda *a, **k: pytest.fail("provider called"))
    result = asyncio.run(_make_driver(token=None).discover_models())
    assert result.status == "missing_credential" and result.models == []


@pytest.mark.parametrize("code", ["timeout", "version_incompatible", "reauth_required", "discovery_unavailable"])
def test_driver_preserves_typed_errors_without_seed_fallback(monkeypatch, code):
    from tests.test_claude_code_sdk_driver import _make_driver

    def fail(_token):
        raise mod.ClaudeCatalogError(code)

    monkeypatch.setattr(mod, "discover_candidates", fail)
    result = asyncio.run(_make_driver().discover_models())
    assert result.status != "ok" and result.error_code == code and result.models == []


def test_supervisor_deadline_and_cleanup_with_real_offline_child(monkeypatch):
    import subprocess
    import sys
    import time
    import threading

    processes = []
    real_popen = subprocess.Popen
    monkeypatch.setattr(mod, "require_reviewed_claude_agent_runtime", lambda: SimpleNamespace(cli_path=Path("/fake/claude")))

    def slow_child(command, **kwargs):
        assert "fake-oauth" not in str(command)
        assert "fake-oauth" not in str(kwargs["env"])
        process = real_popen([sys.executable, "-c", "import time; time.sleep(60)"], **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(mod.subprocess, "Popen", slow_child)
    errors = []

    def run():
        try:
            mod.discover_candidates("fake-oauth", timeout_s=0.1)
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=run, daemon=True)
    start = time.monotonic()
    thread.start()
    thread.join(timeout=4)
    completed = not thread.is_alive()
    cleaned = bool(processes) and all(process.poll() is not None for process in processes)
    try:
        assert completed, "catalog deadline did not finish within the outer test deadline"
        assert len(errors) == 1 and isinstance(errors[0], mod.ClaudeCatalogError)
        assert errors[0].code == "timeout"
        assert time.monotonic() - start < 5
        assert len(processes) == 1 and cleaned
    finally:
        for process in processes:
            mod.terminate_process_group(process)
        thread.join(timeout=1)


@pytest.mark.parametrize("status", [401, 500])
def test_worker_errors_serialize_only_safe_codes(monkeypatch, capsys, status):
    import io
    from claude_agent_sdk import ResultError

    monkeypatch.setattr(mod.logging, "disable", lambda *_: None)
    monkeypatch.setattr(mod.sys, "stdin", SimpleNamespace(buffer=io.BytesIO(b'{"token":"fake-oauth"}')))
    monkeypatch.setattr(mod, "require_reviewed_claude_agent_runtime", lambda: SimpleNamespace(cli_path=Path("/fake/claude")))

    async def fail(*_):
        print("private-stdout")
        raise ResultError("private-error", data={"api_error_status": status})

    monkeypatch.setattr(mod, "initialize_candidates", fail)
    mod._worker_main()
    output = capsys.readouterr().out
    assert json.loads(output) == {"error_code": "reauth_required" if status == 401 else "provider_call_failed"}
    assert "private" not in output and "fake-oauth" not in output


def test_unadmitted_runtime_stops_before_spawning(monkeypatch):
    def fail():
        raise mod.ClaudeAgentSdkRuntimeIncompatible("private-version-error")

    monkeypatch.setattr(mod, "require_reviewed_claude_agent_runtime", fail)
    monkeypatch.setattr(mod.subprocess, "Popen", lambda *a, **k: pytest.fail("spawned"))
    with pytest.raises(mod.ClaudeCatalogError) as caught:
        mod.discover_candidates("fake-oauth")
    assert caught.value.code == "version_incompatible"


def test_worker_success_round_trip_keeps_only_candidate_metadata(monkeypatch, capsys):
    import io

    monkeypatch.setattr(mod.logging, "disable", lambda *_: None)
    monkeypatch.setattr(mod.sys, "stdin", SimpleNamespace(buffer=io.BytesIO(b'{"token":"fake-oauth"}')))
    monkeypatch.setattr(mod, "require_reviewed_claude_agent_runtime", lambda: SimpleNamespace(cli_path=Path("/fake/claude")))

    async def initialize(token, directory, cli_path):
        assert token == "fake-oauth" and cli_path == Path("/fake/claude")
        print("private-stdout")
        return mod.parse_candidates({"models": [model_info()]})

    monkeypatch.setattr(mod, "initialize_candidates", initialize)
    mod._worker_main()
    output = capsys.readouterr().out
    rows = mod.parse_candidates(json.loads(output))
    assert rows == mod.parse_candidates({"models": [model_info()]})
    assert "private" not in output and "fake-oauth" not in output


def test_offline_guard_rejects_real_catalog_worker(monkeypatch, tmp_path):
    import sys
    monkeypatch.setenv("ARKSCOPE_VERIFICATION_WORK", str(tmp_path / "work"))
    monkeypatch.setenv("ARKSCOPE_FORMAL_DATA", str(tmp_path / "forbidden"))
    from tests.offline_runner import audit

    with pytest.raises(PermissionError, match="provider catalog worker"):
        audit("subprocess.Popen", (sys.executable,
              [sys.executable, "-B", "-m", "src.auth_drivers.claude_model_discovery", "--worker"], None, {}))


@pytest.mark.parametrize("invalidate", [False, True])
def test_route_caches_candidates_separately_and_honors_credential_epoch(monkeypatch, tmp_path, invalidate):
    from src.api.routes import config_routes as cr
    from src.model_credentials import CredentialStore, ModelDiscoveryResult
    from src.model_discovery_cache import ModelDiscoveryCache
    from src.model_effective import ActiveCredential, effective_model_view_v2

    store = CredentialStore(tmp_path / "profile.db")
    cache = ModelDiscoveryCache(store.db_path)
    monkeypatch.setattr(store, "get", lambda _id: SimpleNamespace(id=7, provider="anthropic", auth_type="claude_code_oauth"))

    class Driver:
        async def discover_models(self):
            if invalidate:
                cache.delete_scope(provider="anthropic", credential_id="local:7")
            return ModelDiscoveryResult(provider="anthropic", credential_id="local:7", status="ok",
                                        models=mod.parse_candidates({"models": [model_info()]}))

    monkeypatch.setattr("src.auth_drivers.factory.build_driver", lambda **kw: Driver())
    result = cr.discover_provider_models(cr.ModelDiscoveryRequest(provider="anthropic", credential_id="local:7"),
                                         store=store, token_store=object())
    assert result["cached"] is not invalidate
    scope = cache.get(provider="anthropic", auth_mode="claude_code_oauth", credential_id="local:7", secret_fingerprint="oauth")
    assert scope.status == ("never_discovered" if invalidate else "sdk_candidate")
    if not invalidate:
        assert scope.models[0].source == "sdk_candidate"
        assert result["cache_state"] == "sdk_candidate"
    other = effective_model_view_v2(cache=cache, routes={}, credentials={"openai": None,
        "anthropic": ActiveCredential("anthropic", "local:8", "claude_code_oauth", "oauth")})
    assert other["tasks"]["ai_research"]["providers"]["anthropic"]["cache_state"] == "never_discovered"
