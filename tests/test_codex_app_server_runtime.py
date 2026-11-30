from __future__ import annotations

import json
from pathlib import Path
import subprocess
import time

import pytest

from tests.test_subscription_account_usage import (
    _token_record,
    _write_codex_fixture,
)


def test_installed_codex_0167_runtime_passes_version_admission_without_auth(tmp_path):
    from src.auth_drivers import codex_app_server_runtime as mod

    runtime = mod.resolve_codex_app_server_runtime()
    environment = mod.isolated_codex_environment(runtime.launcher, runtime.target, tmp_path)
    mod._verify_version(runtime, environment, time.monotonic() + 8.0)


@pytest.mark.parametrize("version,allowed", [("0.168.0", True), ("0.167.1", False)])
def test_codex_newer_logs_but_unsupported_old_version_is_rejected(tmp_path, version, allowed, monkeypatch, caplog):
    from src.auth_drivers.codex_account_usage import CodexAccountUsageAdapter, CodexAccountUsageError
    from tests.test_subscription_account_usage import _OBSERVED_AT
    from src.auth_drivers import sdk_compatibility
    monkeypatch.setattr(sdk_compatibility, "_logged_packages", set(), raising=False)

    executable, transcript, _ = _write_codex_fixture(tmp_path, version=version)
    adapter = CodexAccountUsageAdapter(executable=executable, timeout_seconds=2.0)
    if allowed:
        with caplog.at_level("WARNING"):
            observation = adapter.read_account_usage(
                credential_id="local:1", record=_token_record(), observed_at=_OBSERVED_AT)
            adapter.read_account_usage(
                credential_id="local:1", record=_token_record(), observed_at=_OBSERVED_AT)
        assert observation is not None
        assert sum("sdk_unverified" in r.message for r in caplog.records) == 1
        assert "account/usage/read" in transcript.read_text()
    else:
        with pytest.raises(CodexAccountUsageError) as caught:
            adapter.read_account_usage(
                credential_id="local:1", record=_token_record(), observed_at=_OBSERVED_AT)
        assert getattr(caught.value, "code", None) == "version_incompatible"
        assert not transcript.exists() or not transcript.read_text()


def test_installed_codex_accepts_closed_config_and_isolated_initialize_without_auth(tmp_path):
    from src.auth_drivers import codex_app_server_runtime as mod
    from src.auth_drivers.codex_account_usage import _ALLOWED_SERVER_NOTIFICATIONS

    runtime = mod.resolve_codex_app_server_runtime()
    environment = mod.isolated_codex_environment(runtime.launcher, runtime.target, tmp_path)
    deadline = time.monotonic() + 8.0
    mod._verify_version(runtime, environment, deadline)
    process = subprocess.Popen(
        mod._app_server_command(runtime), stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=environment,
        **mod._popen_group_options(),
    )
    session = mod.CodexJsonlSession(
        process, deadline=deadline, allowed_notifications=_ALLOWED_SERVER_NOTIFICATIONS,
        rejected_notifications=None, max_request_bytes=65536,
        max_stdout_bytes=262144, max_stderr_bytes=65536,
    )
    try:
        response = session.request(1, "initialize", {
            "clientInfo": {"name": "arkscope-runtime-admission", "version": "1"},
            "capabilities": {"experimentalApi": True},
        })
        assert response["codexHome"] == str(tmp_path)
        assert response["platformFamily"] == "unix"
        session.notify("initialized")
    finally:
        session.close()
        mod.terminate_process_group(process)
    assert process.poll() is not None


def test_codex_0167_account_observation_uses_the_reviewed_readonly_protocol(tmp_path):
    from src.auth_drivers.codex_account_usage import CodexAccountUsageAdapter
    from tests.test_subscription_account_usage import _OBSERVED_AT

    executable, transcript, _ = _write_codex_fixture(tmp_path, version="0.167.2")
    observation = CodexAccountUsageAdapter(
        executable=executable, timeout_seconds=2.0,
    ).read_account_usage(
        credential_id="local:1", record=_token_record(), observed_at=_OBSERVED_AT,
    )

    methods = [json.loads(line)["method"] for line in transcript.read_text().splitlines()]
    assert methods == [
        "initialize", "initialized", "account/login/start", "account/read",
        "account/rateLimits/read", "account/usage/read",
    ]
    assert observation is not None


def test_installed_codex_schema_accepts_consumed_requests_and_synthetic_responses(tmp_path, monkeypatch):
    from jsonschema import Draft7Validator, ValidationError
    from src.auth_drivers import codex_app_server_runtime as runtime_mod
    from src.auth_drivers.codex_account_usage import CodexAccountUsageAdapter
    from tests.test_subscription_account_usage import (
        _model_list_payload, _OBSERVED_AT, _rate_limits_payload, _usage_payload,
    )

    runtime = runtime_mod.resolve_codex_app_server_runtime()
    home = tmp_path / "home"
    home.mkdir()
    environment = runtime_mod.isolated_codex_environment(runtime.launcher, runtime.target, home)
    runtime_mod._verify_version(runtime, environment, time.monotonic() + 8.0)
    schemas = tmp_path / "schema"
    subprocess.run(
        [str(runtime.target), "app-server", "generate-json-schema", "--experimental", "--out", str(schemas)],
        env=environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        check=True, timeout=20.0,
    )
    request_schema = json.loads((schemas / "ClientRequest.json").read_text())
    validator = Draft7Validator(request_schema)
    methods = set()
    original_request = runtime_mod.CodexJsonlSession.request

    def validate_request(session, request_id, method, params=None):
        frame = {"id": request_id, "method": method}
        if params is not None:
            frame["params"] = params
        validator.validate(frame)
        methods.add(method)
        return original_request(session, request_id, method, params)

    monkeypatch.setattr(runtime_mod.CodexJsonlSession, "request", validate_request)
    fixture_root = tmp_path / "fixture"
    fixture_root.mkdir()
    executable, _, _ = _write_codex_fixture(fixture_root, version="0.167.2")
    adapter = CodexAccountUsageAdapter(executable=executable, timeout_seconds=2.0)
    adapter.read_account_usage(
        credential_id="local:1", record=_token_record(), observed_at=_OBSERVED_AT,
    )
    adapter.read_model_catalog_with_plan(record=_token_record())
    assert methods == {
        "initialize", "account/login/start", "account/read",
        "account/rateLimits/read", "account/usage/read", "model/list",
    }

    payloads = {
        "v2/GetAccountResponse.json": {
            "account": {"type": "chatgpt", "email": "fixture@example.invalid", "planType": "plus"},
            "requiresOpenaiAuth": True,
        },
        "v2/GetAccountRateLimitsResponse.json": _rate_limits_payload(),
        "v2/GetAccountTokenUsageResponse.json": _usage_payload(),
        "v2/ModelListResponse.json": _model_list_payload(),
    }
    for relative, payload in payloads.items():
        schema = json.loads((schemas / Path(relative)).read_text())
        Draft7Validator(schema).validate(payload)
        malformed = dict(payload)
        del malformed[schema["required"][0]]
        with pytest.raises(ValidationError):
            Draft7Validator(schema).validate(malformed)


@pytest.mark.parametrize("version", (
    "0.147.0", "0.151.0", "0.159.3", "0.161.0", "0.162.0", "0.162.1",
    "0.167.1",
))
def test_below_minimum_codex_versions_fail_before_app_server(tmp_path, version):
    from src.auth_drivers.codex_account_usage import CodexAccountUsageAdapter, CodexAccountUsageError
    from tests.test_subscription_account_usage import _OBSERVED_AT

    executable, transcript, pid = _write_codex_fixture(tmp_path, version=version)
    with pytest.raises(CodexAccountUsageError) as caught:
        CodexAccountUsageAdapter(executable=executable, timeout_seconds=2.0).read_account_usage(
            credential_id="local:1", record=_token_record(), observed_at=_OBSERVED_AT,
        )
    assert caught.value.code == "version_incompatible"
    assert not transcript.exists()
    assert not pid.exists()


def test_default_runtime_is_inside_codex_bundle_and_never_uses_path(
    tmp_path, monkeypatch,
):
    from codex_cli_bin import bundled_codex_path

    from src.auth_drivers.codex_app_server_runtime import (
        resolve_codex_app_server_runtime,
    )

    external = tmp_path / "codex"
    external.write_text("#!/bin/sh\nexit 99\n", encoding="utf-8")
    external.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path))

    runtime = resolve_codex_app_server_runtime()

    assert runtime.launcher == bundled_codex_path()
    assert runtime.target == bundled_codex_path().resolve()
    assert runtime.launcher != external


def test_authenticated_runtime_child_environment_excludes_parent_secrets(
    tmp_path, monkeypatch,
):
    from src.auth_drivers.codex_app_server_runtime import (
        run_authenticated_codex_operation,
    )

    monkeypatch.setenv("OPENAI_API_KEY", "openai-secret-sentinel")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "anthropic-secret-sentinel")
    executable, transcript, _ = _write_codex_fixture(tmp_path)

    context, models = run_authenticated_codex_operation(
        record=_token_record(),
        client_name="runtime-test",
        timeout_seconds=2.0,
        executable=executable,
        allowed_notifications=frozenset(),
        operation=lambda session, _context: session.request(
            4,
            "model/list",
            {"cursor": None, "includeHidden": False, "limit": 1},
        ),
    )

    first = json.loads(transcript.read_text(encoding="utf-8").splitlines()[0])
    assert context.account_id == "acct_fixture_raw_identifier"
    assert models["data"][0]["model"] == "gpt-6-luna"
    assert "OPENAI_API_KEY" not in first["environment_keys"]
    assert "ANTHROPIC_API_KEY" not in first["environment_keys"]


def test_authenticated_runtime_launches_app_server_with_closed_tool_surface(tmp_path):
    from src.auth_drivers.codex_app_server_runtime import (
        run_authenticated_codex_operation,
    )

    executable, transcript, _ = _write_codex_fixture(tmp_path)

    run_authenticated_codex_operation(
        record=_token_record(),
        client_name="runtime-test",
        timeout_seconds=2.0,
        executable=executable,
        allowed_notifications=frozenset(),
        operation=lambda session, _context: session.request(
            4,
            "model/list",
            {"cursor": None, "includeHidden": False, "limit": 1},
        ),
    )

    first = json.loads(transcript.read_text(encoding="utf-8").splitlines()[0])
    argv = first["argv"]
    assert argv[-3:] == ["app-server", "--strict-config", "--stdio"]
    pairs = argv[:-3]
    assert pairs[::2] == ["-c"] * (len(pairs) // 2)
    assert set(pairs[1::2]) == {
        "daybreak=false",
        "features.api_key_cyber_access_programs=false",
        "features.api_key_model_discovery=false",
        "features.browser_annotation_api=false",
        "features.cli_daybreak=false",
        "features.code_mode_only_strict_3p_tools=false",
        "features.code_mode_tool_search=false",
        "features.daemon_auto_start=false",
        "features.goals=false",
        "features.guardian_conversation_history_tools=false",
        "features.guardian_root_handoff_context=false",
        "features.guardianv2_decisions_comparison=false",
        "features.in_app_chat=false",
        "features.in_app_dictation=false",
        "features.in_app_local_automation=false",
        "features.in_app_voice=false",
        "features.incremental_tools=false",
        "features.login_shell_package_path=false",
        "features.model_catalog_in_context=false",
        "features.multi_agent_v2_dynamic_tools=false",
        "features.realtime_conversation=false",
        "features.sleep_tool=false",
        "features.stable_environment_tools=false",
        "features.ultrafast_mode=false",
        "features.workspace_dependencies=false",
        "features.worktrees=false",
        "agents.enabled=false",
        "features.apps=false",
        "features.auth_elicitation=false",
        "features.browser_use=false",
        "features.browser_use_external=false",
        "features.browser_use_full_cdp_access=false",
        "features.code_mode=false",
        "features.code_mode_host=false",
        "features.computer_use=false",
        "features.enable_mcp_apps=false",
        "features.hooks=false",
        "features.image_generation=false",
        "features.in_app_browser=false",
        "features.multi_agent=false",
        "features.multi_agent_v2=false",
        "features.plugin_sharing=false",
        "features.plugins=false",
        "features.remote_plugin=false",
        "features.shell_tool=false",
        "features.skill_mcp_dependency_install=false",
        "features.skill_search=false",
        "features.standalone_web_search=false",
        "features.tool_call_mcp_elicitation=false",
        "features.tool_suggest=false",
        "features.unified_exec=false",
        "features.view_image=false",
        "include_apps_instructions=false",
        "include_collaboration_mode_instructions=false",
        "include_environment_context=false",
        "include_permissions_instructions=false",
        "tools.experimental_request_user_input.enabled=false",
        "tools.update_plan.enabled=false",
        'web_search="disabled"',
    }
