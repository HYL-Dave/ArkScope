"""Current low-cost models without replacing stored routes or old provenance."""
from types import SimpleNamespace

import pytest

from src.model_capabilities import (
    capability_for,
    client_compaction_admission_detail,
    default_picker_models,
    model_execution_admission_detail,
)
from src.model_routing import TASK_IDS, task_route_admission_detail


def test_haiku55_official_capabilities_and_exact_identity():
    cap = capability_for("claude-haiku-5-5")
    assert cap is not None
    assert cap.thinking_mode == "adaptive_default_on"
    assert cap.context_limit == 1_000_000
    assert cap.max_output == 128_000
    assert cap.effort_options == ("max", "xhigh", "high", "medium", "low")
    assert cap.supports_compaction is True
    assert cap.supports_client_compaction is False
    assert cap.exact_model_id is True
    assert cap.aliases == ()
    assert capability_for("claude-haiku-5-5-20261007") is None
    assert cap.id in {item.id for item in default_picker_models("anthropic")}


@pytest.mark.parametrize("task", TASK_IDS)
@pytest.mark.parametrize("effort", ["low", "medium", "high", "xhigh", "max"])
def test_haiku55_is_a_current_explicit_route(task, effort):
    assert task_route_admission_detail(
        "anthropic", "claude-haiku-5-5", effort, task=task,
    ) is None


@pytest.mark.parametrize("effort", [None, "low", "medium", "high"])
def test_haiku55_thinking_off_uses_disabled_not_manual_budget(effort):
    from src.agents.anthropic_agent.agent import _build_thinking_param
    from src.agents.config import AgentConfig

    assert _build_thinking_param(
        "claude-haiku-5-5", False, AgentConfig(max_tokens=8192), effort=effort,
    ) == ({"type": "disabled"}, 8192)


@pytest.mark.parametrize("effort", ["xhigh", "max"])
@pytest.mark.parametrize("explicit", [False, True])
def test_haiku55_high_effort_requires_adaptive_thinking(effort, explicit):
    from src.agents.anthropic_agent.agent import _build_thinking_param
    from src.agents.config import AgentConfig

    config = AgentConfig(anthropic_effort=None if explicit else effort)
    kwargs = {"effort": effort} if explicit else {}
    with pytest.raises(ValueError, match="Haiku 5.5.*adaptive"):
        _build_thinking_param("claude-haiku-5-5", False, config, **kwargs)
    assert _build_thinking_param("claude-haiku-5-5", True, config, **kwargs) == (
        {"type": "adaptive"}, 128_000,
    )


def test_haiku55_fixed_tool_choice_and_preserved_history_contract():
    from src.card_synthesis import _anthropic_fixed_task_tool_choice

    assert _anthropic_fixed_task_tool_choice("claude-haiku-5-5", "emit_result") == {
        "type": "tool", "name": "emit_result",
    }
    assert client_compaction_admission_detail("claude-haiku-5-5", True)["code"] == (
        "model_client_compaction_incompatible"
    )
    assert client_compaction_admission_detail("claude-haiku-5-5", False) is None


@pytest.mark.parametrize("provider,model", [
    ("openai", "gpt-fixture-unlisted-20"), ("anthropic", "claude-fixture-unlisted-12"),
])
def test_old_route_and_research_provenance_remain_unchanged(tmp_path, provider, model):
    from src.agents.config import task_route
    from src.model_route_store import ModelRouteStore
    from src.research_threads import ResearchThreadStore

    path = tmp_path / "profile.db"
    routes = ModelRouteStore(path)
    saved = routes.set("ai_research", provider, model, "low")
    threads = ResearchThreadStore(path)
    old = threads.ensure_thread(id="historical", title="Prior research", provider=provider, model=model)
    resolved = task_route("ai_research", route_store=routes)
    assert resolved.model == model
    assert resolved.warning == "model_not_in_registry"
    assert routes.get("ai_research") == saved
    assert threads.get_thread(old.id).model == model


@pytest.mark.parametrize("task", TASK_IDS)
@pytest.mark.parametrize("provider,model", [
    ("openai", "gpt-fixture-unlisted-20"), ("anthropic", "claude-fixture-unlisted-12"),
])
def test_settings_rejects_retired_budget_models_without_replacing_saved_route(tmp_path, task, provider, model):
    from fastapi import HTTPException
    from src.api.routes.config_routes import ModelRoutesUpdate, RouteUpdate, update_model_routes
    from src.model_credentials import CredentialStore
    from src.model_route_store import ModelRouteStore

    credentials = CredentialStore(tmp_path / "profile.db")
    routes = ModelRouteStore(credentials.db_path)
    saved = routes.set(task, "openai", "gpt-6-luna", "low")
    with pytest.raises(HTTPException) as caught:
        update_model_routes(ModelRoutesUpdate(routes={
            task: RouteUpdate(provider=provider, model=model, effort="low"),
        }), store=credentials)
    assert caught.value.detail == {"code": "model_not_in_registry", "field": "model"}
    assert routes.get(task) == saved


@pytest.mark.parametrize("auth_mode", ["api_key", "claude_code_oauth"])
def test_picker_admits_exact_discovered_haiku55_and_excludes_old_haiku(tmp_path, auth_mode):
    from src.model_discovery_cache import ModelDiscoveryCache
    from src.model_effective import ActiveCredential, effective_model_view_v2

    cache = ModelDiscoveryCache(tmp_path / "profile.db")
    cache.record_run(provider="anthropic", auth_mode=auth_mode, credential_id="local:7",
                     secret_fingerprint="synthetic", status="ok", models=[
                         {"id": model, "label": model, "source": "provider_api"}
                         for model in ("claude-haiku-5-5", "claude-fixture-unlisted-12")
                     ])
    view = effective_model_view_v2(cache=cache, routes={}, credentials={
        "anthropic": ActiveCredential("anthropic", "local:7", auth_mode, "synthetic"),
        "openai": None,
    })
    for task in TASK_IDS:
        block = view["tasks"][task]["providers"]["anthropic"]
        entries = block["models"]
        assert all(entry["id"] != "claude-fixture-unlisted-12" for entry in entries)
        current = next(entry for entry in entries if entry["id"] == "claude-haiku-5-5")
        assert (current["status"], current["visible_to_credential"]) == ("visible", True)
        if task == "sa_article_classification":
            assert (block["executable"], block["reason_code"]) == (False, "review_admission_required")
            assert (current["eligible"], current["reason_code"]) == (False, "review_admission_required")
        else:
            assert (current["eligible"], current["reason_code"]) == (True, None)


def test_legacy_login_probe_sends_gpt6_luna_not_retired_mini(monkeypatch):
    from src.auth_drivers import chatgpt_oauth_probe as probe

    sent = []

    def create(**kwargs):
        sent.append(kwargs)
        return [{"type": "response.output_item.done", "item": {
            "type": "function_call", "name": "lookup_fact", "arguments": '{"key":"test"}',
        }}]

    monkeypatch.setattr(probe, "_openai_client", lambda *_: SimpleNamespace(
        responses=SimpleNamespace(create=create),
    ))
    assert probe._default_p2b_function_call("synthetic-token")[0] is True
    assert len(sent) == 1
    assert sent[0]["model"] == "gpt-6-luna"
    assert sent[0]["reasoning"] == {"effort": "low"}


@pytest.mark.parametrize("state", ["never_discovered", "seed_only", "sdk_candidate"])
def test_subscription_haiku_candidate_is_selectable_but_not_account_verified(tmp_path, state):
    from src.model_discovery_cache import ModelDiscoveryCache
    from src.model_effective import ActiveCredential, effective_model_view_v2, legacy_effective_alias

    cache = ModelDiscoveryCache(tmp_path / "profile.db")
    if state != "never_discovered":
        cache.record_run(provider="anthropic", auth_mode="claude_code_oauth", credential_id="local:7",
                         secret_fingerprint="oauth", status=state, models=[
                             {"id": "claude-haiku-5-5", "label": "Claude Haiku 5.5", "source": "sdk_candidate"}
                         ] if state == "sdk_candidate" else [])
    view = effective_model_view_v2(cache=cache, routes={}, credentials={
        "anthropic": ActiveCredential("anthropic", "local:7", "claude_code_oauth", "oauth"), "openai": None,
    })
    for task in TASK_IDS:
        block = view["tasks"][task]["providers"]["anthropic"]
        entries = block["models"]
        haiku = next(row for row in entries if row["id"] == "claude-haiku-5-5")
        if task == "sa_article_classification":
            assert (block["executable"], block["reason_code"]) == (False, "review_admission_required")
            assert (haiku["eligible"], haiku["reason_code"]) == (False, "review_admission_required")
        else:
            assert haiku["eligible"] and haiku["reason_code"] is None
        assert haiku["visible_to_credential"] is None and haiku["status"] != "visible"
        assert haiku["status"] == ("sdk_candidate" if state == "sdk_candidate" else "seed")
        assert not legacy_effective_alias(view)["tasks"][task]["verified"]
        fable = next(row for row in entries if row["id"] == "claude-fable-5-2")
        if task == "sa_article_classification":
            assert (fable["eligible"], fable["reason_code"]) == (False, "review_admission_required")
        else:
            assert fable["eligible"] and fable["reason_code"] is None


@pytest.mark.parametrize("model,auth_mode", [
    ("claude-haiku-5-5", "api_key"), ("gpt-6.1-sol", "chatgpt_oauth"), ("gpt-6.1-sol", "api_key"),
])
def test_candidate_metadata_never_satisfies_account_catalog_gate(model, auth_mode):
    from src.model_capabilities import model_entitlement_admission_detail
    assert model_entitlement_admission_detail(model, auth_mode=auth_mode,
        discovery_status="sdk_candidate", discovered_model_ids={model}) == {
            "code": "model_entitlement_unverified", "field": "model",
        }


def test_subscription_exception_does_not_relax_exact_haiku_id():
    from src.model_capabilities import model_entitlement_admission_detail
    assert model_entitlement_admission_detail("CLAUDE-HAIKU-5-5", auth_mode="claude_code_oauth",
        discovery_status="seed_only", discovered_model_ids=set()) == {"code": "model_not_visible", "field": "model"}
    assert capability_for("claude-haiku-5-5-20261007") is None


@pytest.mark.parametrize("state", ["seed_only", "sdk_candidate"])
def test_save_haiku_subscription_candidate_uses_active_scope_without_changing_other_routes(monkeypatch, tmp_path, state):
    from src.api.routes import config_routes as cr
    from src.model_credentials import CredentialStore
    from src.model_effective import ActiveCredential
    from src.model_route_store import ModelRouteStore
    from src.model_discovery_cache import ModelDiscoveryCache

    store = CredentialStore(tmp_path / "profile.db")
    cache = ModelDiscoveryCache(store.db_path)
    cache.record_run(provider="anthropic", auth_mode="claude_code_oauth", credential_id="local:7",
                     secret_fingerprint="oauth", status=state, models=[])
    monkeypatch.setattr(cr, "resolve_active_credential", lambda *a, **k: ActiveCredential(
        "anthropic", "local:7", "claude_code_oauth", "oauth"))
    routes = ModelRouteStore(store.db_path)
    before = routes.set("ai_research", "openai", "gpt-6-luna", "high")
    cr.update_model_routes(cr.ModelRoutesUpdate(routes={"card_synthesis": cr.RouteUpdate(
        provider="anthropic", model="claude-haiku-5-5", effort="high")}), store=store)
    assert routes.get("card_synthesis").model == "claude-haiku-5-5"
    assert routes.get("ai_research") == before
