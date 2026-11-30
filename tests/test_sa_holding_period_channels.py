import asyncio
import json
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from src.sa.holding_period_reader import read_holding_period
from src.tools.backends.sa_capture_backend import SACaptureBackend
from src.tools.data_access import DataAccessLayer
from tests.test_sa_holding_period_reader import captured
from tests.test_freshness_tool_channels import invoke
from tests.test_sec_research_tool_adapters import unwrap


@pytest.fixture
def channels(captured, monkeypatch):
    from src.tools import sa_tools
    from src.sa.article_acquisition_settings import ArticleAcquisitionSettings
    monkeypatch.setattr(sa_tools, "_is_sa_enabled", lambda: True)
    monkeypatch.setattr("src.sa.article_acquisition_settings.load_article_settings", lambda *a:ArticleAcquisitionSettings())
    path, _, pid = captured
    dal = DataAccessLayer(backend=SACaptureBackend(sa_db=str(path), market_db=str(path.parent/"market.db")))
    return path, dal, pid


@pytest.mark.parametrize("channel", ["openai", "anthropic", "chatgpt", "claude"])
def test_real_channels_share_period_and_article_paging(channels, channel):
    path, dal, pid = channels
    first = unwrap(asyncio.run(invoke(channel, "get_sa_holding_period", {"period_id":pid}, dal)))
    assert first == read_holding_period(path, pid)
    assert len(json.dumps(first)) < 7744
    next_page = unwrap(asyncio.run(invoke(channel, "get_sa_holding_period", {
        "period_id":pid, "offset":5, "snapshot_id":first["snapshot_id"]}, dal)))
    assert next_page["status"] == "ok" and next_page["pagination"]["offset"] == 5
    failed = unwrap(asyncio.run(invoke(channel, "get_sa_holding_period", {"period_id":pid, "offset":5}, dal, allow_errors=True)))
    assert failed["error_code"] == "sa_holding_period_snapshot_required"
    article = unwrap(asyncio.run(invoke(channel, "get_sa_article_detail", {"article_id":"9500138"}, dal)))
    continuation = unwrap(asyncio.run(invoke(channel, "get_sa_article_detail", {
        "article_id":"9500138", "association_offset":1, "association_limit":1, "snapshot_id":article["snapshot_id"]}, dal)))
    assert article["associations"][0]["link_id"] != continuation["associations"][0]["link_id"]
    assert continuation["associations"][0]["period_id"] == pid


def test_actual_claude_sdk_handler_and_exported_contract(channels):
    from src.auth_drivers.claude_code_sdk_driver import build_ark_mcp_server
    from src.tools.registry import create_default_registry
    from src.agents.anthropic_agent.tools import get_anthropic_tools
    from src.agents.openai_agent.tools import create_openai_tools
    from src.auth_drivers.chatgpt_oauth_driver import _RESEARCH_READONLY_TOOLS as chatgpt
    from src.auth_drivers.claude_code_sdk_driver import _RESEARCH_READONLY_TOOLS as claude
    from src.agents.shared.subagent import SUBAGENT_REGISTRY
    path, dal, pid = channels
    registry = create_default_registry()
    _, sdk_tools = build_ark_mcp_server(registry=registry, dal=dal, token="offline-placeholder")
    tool = next(t for t in sdk_tools if t.name == "get_sa_holding_period")
    actual = asyncio.run(tool.handler({"period_id":pid, "view":"articles"}))
    value = unwrap(actual["content"][0]["text"])
    contract = json.loads((Path(__file__).parent/"fixtures/sa_holding_period_contract.json").read_text())
    assert set(contract["response_required"]) <= value.keys()
    assert set(contract["maintenance_required"]) == value["link_maintenance"].keys()
    assert set(contract["period_required"]) == value["period"].keys()
    assert value == read_holding_period(path, pid, view="articles")
    assert len(json.dumps(actual)) <= 7744
    required = {"period_id", "view", "offset", "limit", "snapshot_id"}
    exported = next(t["function"]["parameters"] for t in registry.to_openai_schema() if t["function"]["name"] == tool.name)
    anthropic = next(t["input_schema"] for t in get_anthropic_tools() if t["name"] == tool.name)
    native = next(t.params_json_schema for t in create_openai_tools(dal) if t.name == "tool_"+tool.name)
    for schema in (exported, anthropic, native, tool.input_schema):
        assert set(schema["properties"]) == required
        assert schema["properties"]["offset"]["type"] == "integer"
    assert tool.name in chatgpt == claude
    for key in ("deep_researcher", "data_summarizer"):
        assert tool.name in SUBAGENT_REGISTRY[key].tool_names


def test_http_and_dal_use_canonical_reader_and_reject_noninteger_query(channels):
    from src.api.dependencies import get_dal
    from src.api.routes.seeking_alpha import router
    path, dal, pid = channels
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_dal] = lambda:dal
    with TestClient(app) as client:
        response = client.get(f"/sa/holding-periods/{pid}")
        assert response.status_code == 200
        assert response.json() == dal.get_sa_holding_period(pid) == read_holding_period(path, pid)
        for params in ({"limit":"true"}, {"offset":"1.0"}, {"offset":"-1"}, {"limit":"0"}, {"limit":"21"}):
            assert client.get(f"/sa/holding-periods/{pid}", params=params).status_code == 422
        assert client.get("/sa/holding-periods/missing").status_code == 404
        first = client.get("/sa/articles/9500138").json()
        page = client.get("/sa/articles/9500138", params={"association_offset":1, "snapshot_id":first["snapshot_id"]}).json()
        assert page["associations"][0]["link_id"] != first["associations"][0]["link_id"]


def test_pick_client_preserves_compact_update_descriptor(channels):
    from data_sources.sa_alpha_picks_client import SAAlphaPicksClient
    _, dal, pid = channels
    client = SAAlphaPicksClient(dal=dal)
    result = client.get_pick_detail("QXAT", "2051-01-01")
    assert result["articles"]["update"]["source_ref"]["period_id"] == pid
    assert result["articles"]["period"]["focus_article_id"] is None
    assert result["articles"]["period"]["focus_articles"]["latest_analysis"] == "9500138"


def test_legacy_period_and_pick_expose_only_compact_research_descriptors(channels):
    from data_sources.sa_alpha_picks_client import SAAlphaPicksClient

    _, dal, pid = channels
    period = dal.get_sa_holding_period(pid, view="articles")
    pick = SAAlphaPicksClient(dal=dal).get_pick_detail("QXAT", "2051-01-01")
    assert "research_sections" in period
    assert "research_sections" in pick["articles"]
    assert period["research_sections"] == pick["articles"]["research_sections"]
    assert set(period["research_sections"]) == {"stock_analysis", "recent_background", "incidental"}
    for section, descriptor in period["research_sections"].items():
        assert descriptor["count"] >= 0
        assert descriptor["source_ref"]["tool"] == "get_sa_article_research"
        assert descriptor["source_ref"]["section"] == section
        assert descriptor["source_ref"]["target"]["period_id"] == pid
        assert "rows" not in descriptor and "articles" not in descriptor
    assert period["research_sections"]["recent_background"]["count"] == 0
    assert period["research_sections"]["incidental"]["count"] == 0
    assert period["period"]["article_count"] == period["pagination"]["total"]


@pytest.mark.parametrize("channel", ["openai", "anthropic", "chatgpt", "claude"])
@pytest.mark.parametrize("invalid", [True, "1", 1.5])
def test_channel_integer_arguments_do_not_coerce(channels, channel, invalid):
    _, dal, pid = channels
    raw = asyncio.run(invoke(channel, "get_sa_holding_period", {"period_id":pid, "offset":invalid}, dal, allow_errors=True))
    try:
        result = unwrap(raw)
    except (ValueError, json.JSONDecodeError):
        assert channel == "openai" and raw == "Invalid JSON input for tool tool_get_sa_holding_period"
    else:
        assert result.get("status") != "ok"
