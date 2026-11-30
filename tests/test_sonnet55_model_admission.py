"""Sonnet 5.5 cutover: exact defaults, fail-closed retirement, no data migration."""

from __future__ import annotations

import pytest
import yaml
from fastapi import HTTPException

from src.agents import config
from src.model_capabilities import (
    client_compaction_admission_detail,
    default_picker_models,
    model_auth_admission_detail,
    model_execution_admission_detail,
)
from src.model_route_store import ModelRouteStore
from src.model_routing import (
    TASK_IDS,
    catalog,
    default_model_for,
    TaskRoute,
    task_route_admission_detail,
)


@pytest.fixture
def clean_config(monkeypatch):
    for fields in config._TASK_ENV.values():
        for key in fields:
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(config, "get_agent_config", lambda: config.AgentConfig())


@pytest.mark.parametrize("task", TASK_IDS)
@pytest.mark.parametrize("effort", ["low", "medium", "high", "xhigh", "max"])
def test_sonnet55_is_a_known_current_task_route(task, effort):
    assert task_route_admission_detail(
        "anthropic", "claude-sonnet-5-5", effort, task=task,
    ) is None
    policy = catalog()
    assert "claude-sonnet-5-5" in policy.current_model_ids
    assert "claude-fixture-unlisted-3" not in policy.current_model_ids
    assert not policy.retired_model_ids


def test_only_interactive_research_has_a_provider_fallback(clean_config, tmp_path):
    store = ModelRouteStore(tmp_path / "routes.db")
    for task in ("card_translation", "lifecycle_investigation"):
        route = config.task_route(task, route_store=store)
        assert (route.provider, route.model, route.source) == (
            "anthropic", "", "unconfigured",
        )
        assert "custom" not in route.model_dump()
        assert route.warning == "model_required"
    assert default_model_for("anthropic", "ai_research") == "claude-sonnet-5-5"
    assert config.resolve_research_route("anthropic", route_store=store) == (
        "claude-sonnet-5-5", "high",
    )
    assert store.get_all() == {}


def test_default_research_pair_builds_legal_sonnet55_wire(clean_config, tmp_path):
    from src.agents.anthropic_agent.agent import _build_thinking_param

    model, effort = config.resolve_research_route(
        "anthropic", route_store=ModelRouteStore(tmp_path / "routes.db"),
    )
    assert _build_thinking_param(model, False, config.AgentConfig(), effort=effort) == (
        {"type": "between_tools"}, 16384,
    )


@pytest.mark.parametrize("task", TASK_IDS)
def test_settings_saves_new_id_and_rejects_old_without_rewriting(task, tmp_path):
    from src.api.routes.config_routes import ModelRoutesUpdate, RouteUpdate, update_model_routes
    from src.model_credentials import CredentialStore

    credentials = CredentialStore(tmp_path / "profile.db")
    store = ModelRouteStore(credentials.db_path)
    response = update_model_routes(ModelRoutesUpdate(routes={
        task: RouteUpdate(provider="anthropic", model="claude-sonnet-5-5", effort="high"),
    }), store=credentials)
    assert "custom" not in response["routes"][task]
    saved = store.get(task)
    assert saved.model == "claude-sonnet-5-5"
    with pytest.raises(HTTPException) as caught:
        update_model_routes(ModelRoutesUpdate(routes={
            task: RouteUpdate(provider="anthropic", model="claude-fixture-unlisted-3", effort="high"),
        }), store=credentials)
    assert caught.value.detail == {"code": "model_not_in_registry", "field": "model"}
    assert store.get(task) == saved


@pytest.mark.parametrize("task", TASK_IDS)
def test_stale_db_routes_fail_without_replacement_or_writes(task, clean_config, tmp_path):
    store = ModelRouteStore(tmp_path / "routes.db")
    saved = store.set(task, "anthropic", "claude-fixture-unlisted-3", "high")
    route = config.task_route(task, route_store=store)
    assert (route.provider, route.model, route.source) == ("anthropic", "claude-fixture-unlisted-3", "db")
    assert route.warning == "model_not_in_registry"
    assert store.get(task) == saved
    if task == "ai_research":
        for provider in ("anthropic", "openai"):
            assert config.resolve_research_route(provider, route_store=store) == ("claude-fixture-unlisted-3", "high")
        assert store.get(task) == saved


@pytest.mark.parametrize("source", ["profile", "env"])
@pytest.mark.parametrize("task", TASK_IDS)
def test_stale_profile_and_env_routes_fail_without_rewriting(source, task, monkeypatch, tmp_path):
    profile = tmp_path / "user_profile.yaml"
    profile.write_text(yaml.safe_dump({"llm_preferences": {
        f"{task}_provider": "anthropic", f"{task}_model": "claude-fixture-unlisted-3",
        f"{task}_effort": "high",
    }}))
    original = profile.read_bytes()
    monkeypatch.setenv("ARKSCOPE_PROFILE_DIR", str(tmp_path))
    for fields in config._TASK_ENV.values():
        for key in fields:
            monkeypatch.delenv(key, raising=False)
    if source == "env":
        monkeypatch.setenv(config._TASK_ENV[task][1], "claude-fixture-unlisted-3")
    store = ModelRouteStore(tmp_path / "routes.db")
    route = config.task_route(task, route_store=store)
    assert (route.model, route.source, route.warning) == (
        ("claude-fixture-unlisted-3", source, "model_not_in_registry") if task == "ai_research"
        else ("", "unconfigured", "model_required")
    )
    assert profile.read_bytes() == original
    assert store.get_all() == {}


def test_stale_research_default_tier_does_not_become_an_active_fallback(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "get_agent_config", lambda: config.AgentConfig(
        anthropic_model="claude-fixture-unlisted-3",
    ))
    store = ModelRouteStore(tmp_path / "routes.db")
    assert config.resolve_research_route("anthropic", route_store=store) == ("claude-fixture-unlisted-3", None)


@pytest.mark.parametrize("auth_mode", ["api_key", "claude_code_oauth"])
def test_picker_offers_new_seed_but_never_admits_retired_discovery(auth_mode, tmp_path):
    from src.model_discovery_cache import ModelDiscoveryCache
    from src.model_effective import ActiveCredential, effective_model_view_v2

    cache = ModelDiscoveryCache(tmp_path / "profile.db")
    cache.record_run(provider="anthropic", auth_mode=auth_mode, credential_id="local:7",
                     secret_fingerprint="test-fingerprint", status="ok", models=[
                         {"id": "claude-fixture-unlisted-3", "label": "Sonnet 5", "source": "provider_api"},
                     ])
    routes = {
        task: TaskRoute(task=task, provider="anthropic", model="claude-fixture-unlisted-3", effort="high")
        for task in TASK_IDS
    }
    view = effective_model_view_v2(cache=cache, routes=routes, credentials={
        "anthropic": ActiveCredential("anthropic", "local:7", auth_mode, "test-fingerprint"),
        "openai": None,
    })
    assert "claude-sonnet-5-5" in {cap.id for cap in default_picker_models("anthropic")}
    assert "claude-fixture-unlisted-3" not in {cap.id for cap in default_picker_models("anthropic")}
    for task in TASK_IDS:
        block = view["tasks"][task]["providers"]["anthropic"]
        entries = block["models"]
        current = next(entry for entry in entries if entry["id"] == "claude-sonnet-5-5")
        assert current["status"] == "seed"
        stale = next(entry for entry in entries if entry["id"] == "claude-fixture-unlisted-3")
        assert (stale["status"], stale["eligible"], stale["reason_code"]) == ("route", False, "model_not_in_registry")
        if task == "sa_article_classification":
            assert (block["executable"], block["reason_code"]) == (False, "review_admission_required")
            assert (current["eligible"], current["reason_code"]) == (False, "review_admission_required")
        elif auth_mode == "api_key":
            assert (current["eligible"], current["reason_code"]) == (False, "model_auth_unverified")
        else:
            assert (current["eligible"], current["reason_code"]) == (True, None)


def test_sonnet55_api_channel_is_not_claimed_live_verified():
    assert model_auth_admission_detail("claude-sonnet-5-5", "api_key") == {
        "code": "model_auth_unverified", "field": "model",
    }


@pytest.mark.parametrize("task", TASK_IDS)
def test_sonnet55_subscription_channel_is_admitted_after_product_smoke(task):
    from src.model_capabilities import capability_for
    from src.model_effective import task_auth_executable
    from src.security_lifecycle_web_contract import validate_selection

    capability = capability_for("claude-sonnet-5-5")
    if task == "sa_article_classification":
        assert task_auth_executable(task, "anthropic", "claude_code_oauth", capability) is False
    else:
        assert task_auth_executable(task, "anthropic", "claude_code_oauth", capability) is True
    assert task_auth_executable(task, "anthropic", "api_key", capability) is False
    selection = validate_selection("anthropic", "claude_code_oauth", "claude-sonnet-5-5", "local:7")
    assert selection.model == "claude-sonnet-5-5"


def test_auxiliary_model_defaults_use_sonnet55():
    from src.agents.shared.compressor.summary_callers import AnthropicSummaryCaller
    from src.agents.shared.subagent import SUBAGENT_REGISTRY
    from src.investor_profile_calibration_agent import resolve_calibration_execution

    assert AnthropicSummaryCaller().model == "claude-sonnet-5-5"
    assert SUBAGENT_REGISTRY["data_summarizer"].model == "claude-sonnet-5-5"
    assert config.AgentConfig().compaction_layer_5_model_anthropic == "claude-sonnet-5-5"
    assert resolve_calibration_execution("anthropic", None) == ("anthropic", "claude-sonnet-5-5")


@pytest.mark.parametrize("effort", [None, "low", "medium", "high"])
def test_sonnet55_thinking_off_uses_between_tools_not_disabled(effort):
    from src.agents.anthropic_agent.agent import _build_thinking_param

    param, max_tokens = _build_thinking_param(
        "claude-sonnet-5-5", False, config.AgentConfig(anthropic_effort=effort, max_tokens=8192),
    )
    assert param == {"type": "between_tools"}
    assert max_tokens == 8192


@pytest.mark.parametrize("effort", ["xhigh", "max"])
def test_sonnet55_rejects_thinking_off_at_incompatible_effort(effort):
    from src.agents.anthropic_agent.agent import _build_thinking_param

    with pytest.raises(ValueError, match="between_tools"):
        _build_thinking_param(
            "claude-sonnet-5-5", False, config.AgentConfig(anthropic_effort=effort),
        )
    assert _build_thinking_param(
        "claude-sonnet-5-5", True, config.AgentConfig(anthropic_effort=effort),
    ) == ({"type": "adaptive"}, 128_000)


def test_sonnet55_fixed_tasks_use_auto_and_strict_schema():
    from src.card_synthesis import _anthropic_fixed_task_tool, _anthropic_fixed_task_tool_choice

    assert _anthropic_fixed_task_tool_choice("claude-sonnet-5-5", "emit_result") == {"type": "auto"}
    assert _anthropic_fixed_task_tool(
        model="claude-sonnet-5-5", name="emit_result", description="Result",
        schema={"type": "object"},
    )["strict"] is True


def test_sonnet55_rejects_unverified_client_history_rewriting():
    detail = client_compaction_admission_detail("claude-sonnet-5-5", True)
    assert detail is not None
    assert detail["code"] == "model_client_compaction_incompatible"
    assert "Claude Sonnet 5.5" in detail["message"]
    assert client_compaction_admission_detail("claude-sonnet-5-5", False) is None


def test_retirement_read_preserves_real_research_provenance(tmp_path):
    from src.research_runs import ResearchRunStore
    from src.research_threads import ResearchThreadStore

    path = tmp_path / "profile.db"
    threads = ResearchThreadStore(path)
    runs = ResearchRunStore(path)
    routes = ModelRouteStore(path)
    saved = routes.set("ai_research", "anthropic", "claude-sonnet-5-5", "high")
    thread = threads.ensure_thread(id="old-thread", title="Prior research",
                                   provider="anthropic", model="claude-sonnet-5-5")
    message = threads.append_message(thread_id=thread.id, role="assistant", content="Prior answer",
                                     provider="anthropic", model="claude-sonnet-5-5", effort="high")
    run = runs.create_run(id="old-run", thread_id=thread.id, question="Prior question", ticker=None,
                          provider="anthropic", model="claude-sonnet-5-5", effort="high",
                          auth_mode="claude_code_oauth", credential_id="local:7")
    assert config.resolve_research_route("anthropic", route_store=routes) == ("claude-sonnet-5-5", "high")
    assert threads.get_thread(thread.id).model == "claude-sonnet-5-5"
    assert threads.list_messages(thread.id) == [message]
    assert runs.get_run(run.id) == run
    assert routes.get("ai_research") == saved
