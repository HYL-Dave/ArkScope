"""Slice B1 — the AI 研究 (ai_research) model route.

resolve_research_route(provider) gives the model + effort the Research surface
should use when the request specifies none: a configured ai_research route when
its provider MATCHES the request, else the request provider's default-tier model
(today's behavior). A matching legacy 'default'/empty effort stays ``None`` so
shared admission can require an explicit correction without rewriting it.
"""

from __future__ import annotations

import typing

import pytest

import src.agents.config as cfg
from src.agents.config import AgentConfig, resolve_research_route
from src.model_routing import TaskId

_RESEARCH_ENV = (
    "ARKSCOPE_AI_RESEARCH_PROVIDER",
    "ARKSCOPE_AI_RESEARCH_MODEL",
    "ARKSCOPE_AI_RESEARCH_EFFORT",
)


@pytest.fixture()
def clean_env(monkeypatch):
    for k in _RESEARCH_ENV:
        monkeypatch.delenv(k, raising=False)
    return monkeypatch


def test_ai_research_is_a_task():
    assert "ai_research" in typing.get_args(TaskId)


def test_agentconfig_has_ai_research_fields():
    c = AgentConfig()
    assert (c.ai_research_provider, c.ai_research_model, c.ai_research_effort) == (
        "openai", "gpt-6.1-terra", "xhigh",
    )


def test_fresh_research_uses_complete_provider_specific_routes(clean_env):
    clean_env.setattr(cfg, "get_agent_config", lambda: AgentConfig())  # fresh, unconfigured
    assert resolve_research_route("openai") == ("gpt-6.1-terra", "xhigh")
    assert resolve_research_route("anthropic") == ("claude-sonnet-5-5", "high")


def test_fresh_install_requires_explicit_routes_except_interactive_research(clean_env, tmp_path):
    from src.agents import config as config_module
    from src.agents.config import task_route
    from src.model_route_store import ModelRouteStore
    from src.model_routing import TASK_IDS

    config_module.get_agent_config.cache_clear()
    store = ModelRouteStore(tmp_path / "profile_state.db")

    expected = {"ai_research": ("openai", "gpt-6.1-terra", "xhigh")}
    opt_in = set(TASK_IDS) - set(expected)
    try:
        for task, values in expected.items():
            route = task_route(task, route_store=store)
            assert (route.provider, route.model, route.effort) == values
        for task in opt_in:
            assert task_route(task, route_store=store).model_dump() == {
                "task": task, "provider": "anthropic", "model": "", "effort": "",
                "source": "unconfigured", "warning": "model_required",
            }
        assert store.get_all() == {}
    finally:
        config_module.get_agent_config.cache_clear()


def test_matching_retired_research_route_keeps_its_name_without_replacement(clean_env):
    class RouteStore:
        def get(self, task):
            return type("Route", (), {
                "provider": "openai", "model": "gpt-fixture-unlisted-20", "effort": "default",
            })()

    clean_env.setattr(cfg, "get_agent_config", lambda: AgentConfig())
    assert resolve_research_route("openai", route_store=RouteStore()) == ("gpt-fixture-unlisted-20", "default")


def test_catalog_tasks_include_ai_research():
    # B2: the seed catalog must expose ai_research so Settings (which loops
    # catalog.tasks) renders the AI 研究 route row.
    from src.model_routing import catalog
    assert "ai_research" in [t.id for t in catalog().tasks]


def test_config_routes_expose_ai_research_route(tmp_path):
    # B2: /config/model-catalog + /config/runtime must return an ai_research
    # route (the UI reads routes[task.id] for each catalog task).
    from src.api.routes import config_routes as cr
    from src.model_credentials import CredentialStore
    store = CredentialStore(tmp_path / "p.db")
    assert "ai_research" in cr.model_catalog(store=store)["routes"]
    assert "ai_research" in cr.runtime_config(store=store)


def test_configured_route_for_matching_provider(clean_env):
    c = AgentConfig()
    c.ai_research_provider = "openai"
    c.ai_research_model = "gpt-6-luna"
    c.ai_research_effort = "low"
    clean_env.setattr(cfg, "get_agent_config", lambda: c)
    assert resolve_research_route("openai") == ("gpt-6-luna", "low")  # honored (provider matches)
    assert resolve_research_route("anthropic") == ("claude-sonnet-5-5", "high")
