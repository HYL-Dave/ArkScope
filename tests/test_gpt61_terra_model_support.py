"""Terra 6.1 selection and request contracts, using offline credentials only."""

import asyncio
import json

import httpx
import pytest

from src.model_capabilities import capability_for
from src.model_credentials import CredentialStore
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


MODEL = "gpt-6.1-terra"
EFFORTS = ("none", "low", "medium", "high", "xhigh", "max")


def test_terra61_limits_reach_runtime_and_context_helpers():
    from src.agents.openai_agent.agent import _get_openai_max_output
    from src.agents.shared.context_manager import get_model_context_limit

    cap = capability_for(MODEL)
    assert cap is not None
    assert (cap.provider, cap.label) == ("openai", "GPT-6.1 Terra")
    assert cap.context_limit == get_model_context_limit(MODEL) == 1_050_000
    assert cap.max_output == _get_openai_max_output(MODEL) == 128_000
    assert cap.cost_tier == "medium"
    assert cap.supports_tool_calling and cap.supports_structured_output


def test_terra61_catalog_and_defaults_preserve_saved_routes(tmp_path):
    from src.api.routes.config_routes import model_catalog

    store = CredentialStore(tmp_path / "profile.db")
    routes = ModelRouteStore(store.db_path)
    routes.set("ai_research", "openai", "gpt-6.1-sol", "high")
    before = routes.get_all()
    result = model_catalog(store=store)
    options = {entry["id"]: entry for entry in result["models"]}
    assert MODEL in options
    option = options[MODEL]
    assert option["label"] == "GPT-6.1 Terra"
    assert option["cost_tier"] == "medium"
    assert option["effort_options"] == list(EFFORTS)
    assert option["task_route_status"] == "current"
    assert option["recommended_for"] == []
    assert MODEL in result["current_model_ids"]
    assert MODEL not in result["retired_model_ids"]
    assert {t["id"] for t in result["tasks"] if t["recommended_model"] == MODEL} == {"ai_research"}
    assert routes.get_all() == before


def test_terra61_api_accepts_none_through_max_but_not_minimal_or_ultra():
    assert effort_ids_for_model("openai", MODEL) == ("default", *EFFORTS)
    assert selectable_effort_ids_for_model("openai", MODEL) == (
        "low", "medium", "high", "xhigh", "max",
    )
    for effort in ("default", *EFFORTS):
        assert is_valid_effort("openai", effort, model=MODEL)
        for task in TASK_IDS:
            detail = task_route_admission_detail("openai", MODEL, effort, task=task)
            if effort in ("default", "none"):
                assert detail == {"code": "effort_required", "field": "effort"}
            else:
                assert detail is None
    for effort in ("minimal", "ultra"):
        assert not is_valid_effort("openai", effort, model=MODEL)
        assert task_route_admission_detail("openai", MODEL, effort) is not None


@pytest.mark.parametrize("model", [
    "gpt-6.1", "gpt-6.1-terra-preview", "gpt-6.1-terra-2026-10-26", "gpt-6.10-terra",
])
def test_terra61_does_not_grant_capabilities_to_unverified_aliases(model):
    assert capability_for(model) is None


@pytest.mark.parametrize("auth_mode", ["api_key", "api_key_pool", "chatgpt_oauth"])
@pytest.mark.parametrize("status,ids,fingerprint,reason", [
    ("never_discovered", [], "current", "model_entitlement_unverified"),
    ("seed_only", [MODEL], "current", "model_entitlement_unverified"),
    ("ok", ["gpt-6.2-sol"], "current", "model_not_visible"),
    ("ok", [MODEL + "-2026-10-26"], "current", "model_not_visible"),
    ("ok", [MODEL], "replaced", "model_entitlement_unverified"),
    ("ok", [MODEL], "current", None),
])
def test_terra61_requires_exact_current_account_discovery(
    tmp_path, auth_mode, status, ids, fingerprint, reason,
):
    cache = ModelDiscoveryCache(tmp_path / "profile.db")
    if status != "never_discovered":
        cache.record_run(
            provider="openai", auth_mode=auth_mode, credential_id="local:7",
            secret_fingerprint=fingerprint, status=status,
            models=[{"id": model, "source": "provider_api"} for model in ids],
        )
    routes = {task: TaskRoute(task=task, provider="openai", model="gpt-6.1-sol", effort="medium")
              for task in TASK_IDS}
    view = effective_model_view_v2(cache=cache, routes=routes, credentials={
        "openai": ActiveCredential("openai", "local:7", auth_mode, "current"),
        "anthropic": None,
    })
    for task in TASK_IDS:
        block = view["tasks"][task]["providers"]["openai"]
        entries = [entry for entry in block["models"] if entry["id"] == MODEL]
        assert len(entries) == 1
        entry = entries[0]
        if task == "sa_article_classification":
            assert block["executable"] is False
            assert block["reason_code"] == "review_admission_required"
            expected = "review_admission_required"
        elif auth_mode == "api_key_pool":
            expected = "task_auth_mode_unsupported"
        else:
            expected = reason
        assert entry["eligible"] is (expected is None)
        assert entry["reason_code"] == expected
        assert entry["status"] == ("visible" if reason is None else "seed")


def test_terra61_subscription_efforts_come_from_its_catalog_not_api_metadata(monkeypatch):
    from src.auth_drivers import chatgpt_oauth_driver as oauth
    from src.auth_drivers.codex_account_usage import CodexSubscriptionModel
    from src.auth_drivers.token_store import StoredTokenRecord
    from tests.test_chatgpt_oauth_driver import _driver, _install_catalog

    _install_catalog(monkeypatch, models=[CodexSubscriptionModel(
        catalog_id="catalog-terra61", model=MODEL, display_name="GPT-6.1 Terra",
        description="Offline subscription fixture.", hidden=False,
        default_reasoning_effort="low", supported_reasoning_efforts=("low", "high"),
        input_modalities=("text", "image"), supports_personality=False, is_default=False,
    )])
    monkeypatch.setattr(oauth, "_refresh_login", lambda **_: StoredTokenRecord(
        access_token="offline-oauth-fixture", plan_type="pro",
    ))
    result = asyncio.run(_driver().discover_models())
    assert result.status == "ok"
    assert len(result.models) == 1
    discovered = result.models[0]
    assert discovered.id == MODEL
    assert discovered.default_effort == "low"
    assert discovered.effort_options == ["low", "high"]
    assert capability_for(MODEL).effort_options == EFFORTS


@pytest.mark.parametrize("operation", ["synthesis", "translation"])
@pytest.mark.parametrize("effort", ["default", *EFFORTS])
def test_terra61_fixed_tools_preserve_model_and_effort_on_responses(monkeypatch, operation, effort):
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
    assert body["tool_choice"] == {"type": "function", "name": body["tools"][0]["name"]}
    assert not {"messages", "reasoning_effort", "temperature", "top_p"} & body.keys()


@pytest.mark.parametrize("effort,output_cap", [("none", 32), ("high", 128_000)])
def test_terra61_research_preserves_responses_and_output_policy(monkeypatch, effort, output_cap):
    from agents import OpenAIResponsesModel, function_tool
    from openai import AsyncOpenAI
    from src.agents.config import AgentConfig
    from src.agents.openai_agent import agent as oa

    @function_tool
    def offline_evidence() -> str:
        return "Offline evidence."

    def reject_network(_request):
        pytest.fail("Agent construction must not make a model call")

    client = AsyncOpenAI(api_key="test-not-a-credential", max_retries=0,
                         http_client=httpx.AsyncClient(transport=httpx.MockTransport(reject_network)))
    monkeypatch.setattr("src.auth_drivers.live_resolver.live_openai_async_client", lambda: client)
    monkeypatch.setattr(oa, "get_agent_config", lambda: AgentConfig(web_openai_search=False))
    try:
        agent = oa._build_agent(MODEL, [offline_evidence], reasoning_effort=effort, max_tokens=32)
        assert isinstance(agent.model, OpenAIResponsesModel)
        assert agent.model.model == MODEL
        assert agent.model_settings.reasoning.effort == effort
        assert agent.model_settings.max_tokens == output_cap
        assert [tool.name for tool in agent.tools] == ["offline_evidence"]
    finally:
        asyncio.run(client.close())
