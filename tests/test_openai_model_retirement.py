"""Product retirement preserves history but cannot dispatch an old selection."""

import asyncio

import pytest

from src.agents import config
from src.model_capabilities import capability_for, model_execution_admission_detail
from src.model_route_store import ModelRouteStore
from src.model_routing import TASK_IDS, catalog, default_model_for, task_route_admission_detail


RETIRED = ("gpt-fixture-unlisted",)
CURRENT = {"gpt-6.2-astra", "gpt-6.2-sol", "gpt-6-luna", "gpt-6.1-sol", "gpt-6.1-terra", "gpt-6-astra"}


def test_openai_picker_has_only_current_models():
    result = catalog()
    assert {model.id for model in result.models if model.provider == "openai"} == CURRENT
    assert {model for model in result.current_model_ids if model.startswith("gpt-")} == CURRENT
    for model in CURRENT:
        assert model_execution_admission_detail(model) is None


@pytest.mark.parametrize("model", RETIRED)
@pytest.mark.parametrize("task", TASK_IDS)
def test_saved_retired_routes_require_selection_without_rewriting_history(tmp_path, model, task):
    store = ModelRouteStore(tmp_path / "profile.db")
    saved = store.set(task, "openai", model, "high")
    route = config.task_route(task, route_store=store)
    assert (route.provider, route.model, route.warning, route.source) == (
        "openai", model, "model_not_in_registry", "db",
    )
    assert store.get(task) == saved
    if task == "ai_research":
        assert config.resolve_research_route("openai", route_store=store) == (model, "high")
        assert config.resolve_research_route("anthropic", route_store=store) == (model, "high")


@pytest.mark.parametrize("model", RETIRED)
def test_retired_canary_is_rejected_before_credentials_or_transport(monkeypatch, model):
    from src import model_task_canary

    monkeypatch.setattr(model_task_canary, "resolve_active_credential",
                        lambda *args, **kwargs: pytest.fail("Retired model reached credentials"))
    result = asyncio.run(model_task_canary.dispatch_task_model_test(
        task="card_translation", provider="openai", model=model, effort="high",
        store=object(), token_store=object(),
    ))
    assert result.status == "unsupported"
    assert result.error_code == "model_not_in_registry"


def test_builtin_defaults_use_terra_and_advanced_sol_without_changing_anthropic():
    from src.agents.shared.subagent import SUBAGENT_REGISTRY
    from src.investor_profile_calibration_agent import resolve_calibration_execution

    current = config.AgentConfig()
    assert (current.openai_model, current.ai_research_model) == ("gpt-6.1-terra", "gpt-6.1-terra")
    assert current.openai_model_advanced == "gpt-6.1-sol"
    assert current.anthropic_model == "claude-sonnet-5-5"
    assert current.anthropic_model_advanced == "claude-opus-5-5"
    for task in TASK_IDS:
        assert default_model_for("openai", task) == (
            "gpt-6.1-terra" if task == "ai_research" else ""
        )
    assert resolve_calibration_execution("openai", None) == ("openai", "gpt-6.1-terra")
    for name in ("code_analyst", "deep_researcher"):
        assert SUBAGENT_REGISTRY[name].model == "gpt-6.1-sol"


def test_new_default_applies_only_when_no_model_was_configured(tmp_path, monkeypatch):
    store = ModelRouteStore(tmp_path / "profile.db")
    monkeypatch.setattr(config, "get_agent_config", lambda: config.AgentConfig())
    route = config.task_route("ai_research", route_store=store)
    assert (route.model, route.source) == ("gpt-6.1-terra", "default")
    for model in CURRENT:
        saved = store.set("ai_research", "openai", model, "high")
        route = config.task_route("ai_research", route_store=store)
        assert (route.model, route.source) == (model, "db")
        assert store.get("ai_research") == saved


@pytest.mark.parametrize("model", RETIRED)
@pytest.mark.parametrize("suffix", ["", "-20261101", "-2026-11-01"])
def test_saved_subagent_override_is_rejected_before_credentials(monkeypatch, model, suffix):
    from src.agents.shared import subagent
    from src.auth_drivers import live_resolver

    selected = model + suffix
    saved = config.AgentConfig(subagent_models={"code_analyst": selected})
    monkeypatch.setattr(config, "get_agent_config", lambda: saved)
    monkeypatch.setattr(live_resolver, "live_openai_async_client",
                        lambda: pytest.fail("Retired subagent reached credentials"))
    child = subagent._apply_config_overrides(subagent.SUBAGENT_REGISTRY["code_analyst"])
    assert child.model == selected
    with pytest.raises(ValueError) as caught:
        asyncio.run(subagent._run_openai_subagent(child, "test", dal=None))
    assert caught.value.args == ({"code": "model_not_in_registry", "field": "model"},)
    assert saved.subagent_models == {"code_analyst": selected}
    assert subagent.SUBAGENT_REGISTRY["code_analyst"].model == "gpt-6.1-sol"
