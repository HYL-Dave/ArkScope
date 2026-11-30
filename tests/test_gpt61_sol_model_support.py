"""Exact Sol 6.1 catalog support, with isolated discovery and mocked HTTP only."""

import asyncio
import json

import httpx
import pytest
from fastapi import HTTPException
from openai import AsyncOpenAI

from src.model_capabilities import capability_for
from src.model_credentials import CredentialStore, secret_fingerprint
from src.model_discovery_cache import ModelDiscoveryCache
from src.model_effective import ActiveCredential, effective_model_view_v2
from src.model_route_store import ModelRouteStore
from src.model_routing import (
    TASK_IDS,
    TaskRoute,
    effort_ids_for_model,
    is_valid_effort,
    selectable_effort_ids_for_model,
    task_route_admission_detail,
)


MODEL = "gpt-6.1-sol"
EFFORTS = ("low", "medium", "high", "xhigh", "max")


def test_sol61_registry_limits_reach_the_runtime_helpers():
    from src.agents.openai_agent.agent import _get_openai_max_output
    from src.agents.shared.context_manager import get_model_context_limit

    cap = capability_for(MODEL)
    assert cap is not None
    assert (cap.id, cap.provider, cap.label) == (MODEL, "openai", "GPT-6.1 Sol")
    assert cap.context_limit == get_model_context_limit(MODEL) == 1_050_000
    assert cap.max_output == _get_openai_max_output(MODEL) == 128_000
    assert cap.supports_tool_calling and cap.supports_structured_output
    assert cap.exact_model_id and cap.aliases == ()
    assert cap.source_url == "https://developers.openai.com/api/docs/models/gpt-6.1-sol"
    assert cap.verified_at == "2026-10-02"


def test_sol61_settings_catalog_is_current_without_replacing_defaults(tmp_path):
    from src.api.routes.config_routes import model_catalog

    store = CredentialStore(tmp_path / "profile.db")
    result = model_catalog(store=store)
    options = {entry["id"]: entry for entry in result["models"]}
    assert MODEL in options
    assert options[MODEL]["label"] == "GPT-6.1 Sol"
    assert options[MODEL]["provider"] == "openai"
    assert options[MODEL]["effort_options"] == list(EFFORTS)
    assert options[MODEL]["task_route_status"] == "current"
    assert options[MODEL]["recommended_for"] == []
    assert MODEL in result["current_model_ids"]
    assert MODEL not in result["retired_model_ids"]
    assert all(task["recommended_model"] != MODEL for task in result["tasks"])
    assert ModelRouteStore(store.db_path).get_all() == {}


def test_sol61_api_effort_choices_exclude_none_minimal_and_ultra():
    assert effort_ids_for_model("openai", MODEL) == ("default", *EFFORTS)
    assert selectable_effort_ids_for_model("openai", MODEL) == EFFORTS
    for effort in ("default", *EFFORTS):
        assert is_valid_effort("openai", effort, model=MODEL)
    for effort in ("none", "minimal", "ultra"):
        assert not is_valid_effort("openai", effort, model=MODEL)
        assert task_route_admission_detail("openai", MODEL, effort) is not None
    for task in TASK_IDS:
        for effort in EFFORTS:
            assert task_route_admission_detail("openai", MODEL, effort, task=task) is None


def test_sol61_oauth_discovery_preserves_runtime_efforts_without_changing_api_metadata(monkeypatch):
    from src.auth_drivers import chatgpt_oauth_driver as oauth
    from src.auth_drivers.codex_account_usage import CodexSubscriptionModel
    from src.auth_drivers.token_store import StoredTokenRecord
    from tests.test_chatgpt_oauth_driver import _driver, _install_catalog

    _install_catalog(monkeypatch, models=[CodexSubscriptionModel(
        catalog_id="catalog-sol61", model=MODEL, display_name="GPT-6.1 Sol",
        description="Subscription model fixture.", hidden=False,
        default_reasoning_effort="low",
        supported_reasoning_efforts=("low", "medium", "high", "xhigh", "max", "ultra"),
        input_modalities=("text", "image"), supports_personality=False, is_default=False,
    )])
    monkeypatch.setattr(oauth, "_refresh_login", lambda **_: StoredTokenRecord(
        access_token="offline-oauth-fixture", plan_type="pro",
    ))

    result = asyncio.run(_driver().discover_models())

    assert result.status == "ok"
    assert len(result.models) == 1
    discovered = result.models[0]
    assert discovered.id == MODEL and discovered.source == "provider_api"
    assert discovered.default_effort == "low"
    assert discovered.effort_options == ["low", "medium", "high", "xhigh", "max", "ultra"]
    assert set(discovered.task_route_tasks) == set(TASK_IDS) - {"sa_article_classification"}
    assert "sa_article_classification" not in discovered.task_route_tasks
    assert capability_for(MODEL).effort_options == EFFORTS
    assert not is_valid_effort("openai", "ultra", model=MODEL)


@pytest.mark.parametrize("model", [
    "gpt-6.1", "gpt-6.1-sol-preview", "gpt-6.1-sol-20261002", "gpt-6.10-sol",
])
def test_sol61_does_not_invent_aliases_or_snapshot_metadata(model):
    assert capability_for(model) is None


@pytest.mark.parametrize("auth_mode", ["api_key", "chatgpt_oauth"])
@pytest.mark.parametrize("status,ids,fingerprint,expected_reason", [
    ("never_discovered", [], "current", "model_entitlement_unverified"),
    ("seed_only", [MODEL], "current", "model_entitlement_unverified"),
    ("ok", ["gpt-6.2-sol"], "current", "model_not_visible"),
    ("ok", [MODEL + "-20261002"], "current", "model_not_visible"),
    ("ok", [MODEL], "replaced", "model_entitlement_unverified"),
    ("ok", [MODEL], "current", None),
])
def test_sol61_picker_eligibility_requires_exact_active_credential_discovery(
    tmp_path, auth_mode, status, ids, fingerprint, expected_reason,
):
    cache = ModelDiscoveryCache(tmp_path / "profile.db")
    if status != "never_discovered":
        cache.record_run(
            provider="openai", auth_mode=auth_mode, credential_id="local:7",
            secret_fingerprint=fingerprint, status=status,
            models=[{"id": mid, "source": "provider_api"} for mid in ids],
        )
    routes = {
        task: TaskRoute(task=task, provider="openai", model="gpt-6-luna", effort="high")
        for task in TASK_IDS
    }
    view = effective_model_view_v2(cache=cache, routes=routes, credentials={
        "openai": ActiveCredential("openai", "local:7", auth_mode, "current"),
        "anthropic": None,
    })
    for task in TASK_IDS:
        block = view["tasks"][task]["providers"]["openai"]
        matches = [entry for entry in block["models"] if entry["id"] == MODEL]
        assert len(matches) == 1
        entry = matches[0]
        assert entry["effort_options"] == list(EFFORTS)
        if task == "sa_article_classification":
            assert block["executable"] is False
            assert block["reason_code"] == "review_admission_required"
            assert entry["eligible"] is False
            assert entry["reason_code"] == "review_admission_required"
        else:
            assert entry["eligible"] is (expected_reason is None)
            assert entry["reason_code"] == expected_reason
        assert entry["status"] == ("visible" if expected_reason is None else "seed")
        assert entry["visible_to_credential"] is (True if expected_reason is None else None)


@pytest.mark.parametrize("listed", [False, True])
def test_sol61_settings_route_save_uses_existing_exact_discovery_gate(tmp_path, listed):
    from src.api.routes.config_routes import ModelRoutesUpdate, RouteUpdate, update_model_routes

    store = CredentialStore(tmp_path / "profile.db")
    credential = store.add(provider="openai", auth_type="api_key", alias="offline",
                           secret="test-not-a-credential")
    if listed:
        ModelDiscoveryCache(store.db_path).record_run(
            provider="openai", auth_mode="api_key", credential_id=f"local:{credential.id}",
            secret_fingerprint=secret_fingerprint(credential.secret), status="ok",
            models=[{"id": MODEL, "source": "provider_api"}],
        )
    body = ModelRoutesUpdate(routes={
        "ai_research": RouteUpdate(provider="openai", model=MODEL, effort="medium"),
    })
    if listed:
        result = update_model_routes(body, store=store)
        assert result["routes"]["ai_research"]["model"] == MODEL
        assert "custom" not in result["routes"]["ai_research"]
        assert ModelRouteStore(store.db_path).get("ai_research").model == MODEL
    else:
        with pytest.raises(HTTPException) as failure:
            update_model_routes(body, store=store)
        assert failure.value.status_code == 400
        assert failure.value.detail == {"code": "model_entitlement_unverified", "field": "model"}
        assert ModelRouteStore(store.db_path).get_all() == {}


@pytest.mark.parametrize("operation", ["synthesis", "translation"])
@pytest.mark.parametrize("effort", ["default", *EFFORTS])
def test_sol61_fixed_tools_use_responses_with_the_exact_model_and_effort(
    monkeypatch, operation, effort,
):
    from tests.test_openai_fixed_output_compatibility import install, invoke, payload, response

    requests = []

    def handler(request):
        requests.append(request)
        assert request.url.path == "/v1/responses"
        return httpx.Response(200, json=response(operation, MODEL))

    with install(monkeypatch, handler):
        result = invoke(operation, MODEL, effort)
    assert all(result[key] == value for key, value in payload(operation).items())
    assert len(requests) == 1
    body = json.loads(requests[0].content)
    assert body["model"] == MODEL
    assert body.get("reasoning") == (None if effort == "default" else {"effort": effort})
    assert body["tools"][0]["type"] == "function"
    assert not {"messages", "reasoning_effort", "temperature", "top_p"} & body.keys()


def test_sol61_research_uses_the_responses_sdk_model_not_chat_completions(monkeypatch):
    from agents import OpenAIResponsesModel, function_tool
    from src.agents.config import AgentConfig
    from src.agents.openai_agent import agent as oa

    @function_tool
    def offline_evidence() -> str:
        return "Offline evidence."

    def reject_network(_request):
        pytest.fail("Building the Research agent must not perform inference")

    client = AsyncOpenAI(api_key="test-not-a-credential", max_retries=0,
                         http_client=httpx.AsyncClient(transport=httpx.MockTransport(reject_network)))
    monkeypatch.setattr("src.auth_drivers.live_resolver.live_openai_async_client", lambda: client)
    monkeypatch.setattr(oa, "get_agent_config", lambda: AgentConfig(web_openai_search=False))
    try:
        agent = oa._build_agent(MODEL, [offline_evidence], reasoning_effort="max", max_tokens=32)
        assert isinstance(agent.model, OpenAIResponsesModel)
        assert agent.model.model == MODEL
        assert agent.model_settings.reasoning.effort == "max"
        assert agent.model_settings.max_tokens == 128_000
        assert [tool.name for tool in agent.tools] == ["offline_evidence"]
    finally:
        asyncio.run(client.close())
