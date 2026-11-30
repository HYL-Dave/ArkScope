"""
Tests for Agent SDK integration.

These tests verify:
1. Tool definitions and schemas
2. Tool execution dispatch
3. Config loading
4. API endpoint availability

Note: Actual LLM calls are NOT tested here (require API keys).
Use integration tests or manual testing for full agent flows.
"""

import json
import re

import pandas as pd
import pytest


def _unwrap(result: str) -> str:
    """Strip <tool_output> wrapping (Phase 15) to get raw JSON."""
    m = re.search(r"<tool_output[^>]*>\n(.*)\n</tool_output>", result, re.DOTALL)
    return m.group(1) if m else result

from src.agents.config import AgentConfig, get_agent_config
from src.agents.shared.prompts import SYSTEM_PROMPT
from src.tools.data_access import DataAccessLayer


# ============================================================
# Config Tests
# ============================================================

class TestAgentConfig:
    def test_default_config(self):
        """Default config has expected values."""
        config = AgentConfig()
        assert config.openai_model == "gpt-6.1-terra"
        assert config.openai_model_advanced == "gpt-6.1-sol"
        assert config.anthropic_model == "claude-sonnet-5-5"
        assert config.anthropic_model_advanced == "claude-opus-5-5"
        assert (
            config.card_synthesis_provider,
            config.card_synthesis_model,
            config.card_synthesis_effort,
        ) == ("anthropic", "claude-opus-5-5", "high")
        assert (
            config.card_translation_provider,
            config.card_translation_model,
            config.card_translation_effort,
        ) == ("anthropic", "claude-sonnet-5-5", "medium")
        assert (
            config.ai_research_provider,
            config.ai_research_model,
            config.ai_research_effort,
        ) == ("openai", "gpt-6.1-terra", "xhigh")
        assert config.reasoning_effort in ("none", "minimal", "low", "medium", "high", "xhigh")
        assert config.max_tool_calls > 0
        assert config.claude_subscription_timeout_s >= 900
        assert config.max_tokens > 0

    def test_anthropic_effort_default(self):
        """Anthropic effort is None by default (don't send)."""
        config = AgentConfig()
        assert config.anthropic_effort is None

    def test_anthropic_thinking_default(self):
        """Anthropic thinking is off by default."""
        config = AgentConfig()
        assert config.anthropic_thinking is False

    def test_context_management_defaults(self):
        """Context management config has sensible defaults."""
        config = AgentConfig()
        assert 0 < config.context_threshold_ratio <= 1.0
        assert config.context_keep_recent_turns >= 1
        assert config.context_preview_chars > 0

    def test_get_agent_config(self):
        """get_agent_config returns cached config."""
        config1 = get_agent_config()
        config2 = get_agent_config()
        # Should return same cached instance
        assert config1 is config2


# ============================================================
# Prompts Tests
# ============================================================

class TestPrompts:
    def test_system_prompt_exists(self):
        """System prompt is non-empty."""
        assert SYSTEM_PROMPT
        assert len(SYSTEM_PROMPT) > 100

    def test_system_prompt_mentions_tools(self):
        """System prompt describes available tools."""
        prompt_lower = SYSTEM_PROMPT.lower()
        assert "news" in prompt_lower
        assert "price" in prompt_lower
        assert "option" in prompt_lower or "iv" in prompt_lower


# ============================================================
# Anthropic Tool Schema Tests
# ============================================================

class TestAnthropicToolSchemas:
    def test_tool_count(self):
        """All bridge tools (registry + delegate_to_subagent)."""
        from src.agents.anthropic_agent.tools import get_anthropic_tools
        tools = get_anthropic_tools()
        assert len(tools) == 63

    def test_tool_schema_structure(self):
        """Each tool has required fields."""
        from src.agents.anthropic_agent.tools import get_anthropic_tools
        tools = get_anthropic_tools()

        for tool in tools:
            assert "name" in tool
            assert "description" in tool
            assert "input_schema" in tool
            assert tool["input_schema"]["type"] == "object"

    def test_tool_names(self):
        """All expected tool names exist."""
        from src.agents.anthropic_agent.tools import get_anthropic_tools
        tools = get_anthropic_tools()
        tool_names = {t["name"] for t in tools}

        expected = {
            "get_ticker_news",
            "search_news_by_keyword",
            "get_news_brief",
            "search_news_advanced",
            "get_ticker_prices",
            "get_current_quote",
            "get_price_change",
            "get_sector_performance",
            "calculate_greeks",
            "calculate_compound_growth",
            "calculate_dcf",
            "calculate_implied_valuation",
            "calculate_peer_statistics",
            "calculate_weighted_scenarios",
            "detect_news_volume_anomaly",
            "detect_event_chains",
            "get_fundamentals_analysis",
            "list_sec_filings", "get_sec_financial_facts", "read_sec_filing",
            "get_watchlist_overview",
            "get_morning_brief",
            "get_insider_trades",
            "get_analyst_consensus",
            "delegate_to_subagent",
            "web_browse",
            "save_report",
            "list_reports",
            "get_report",
            "save_memory",
            "recall_memories",
            "list_memories",
            "delete_memory",
            "get_detailed_financials",
            "get_option_chain",
            "get_peer_comparison",
            "get_iv_skew_analysis",
            "get_portfolio_analysis",
            "get_portfolio_holdings",
            "get_earnings_impact",
            "scan_alerts",
            "check_data_freshness",
            "get_ticker_data_coverage",
            "get_sa_alpha_picks",
            "get_sa_pick_detail",
            "refresh_sa_alpha_picks",
            "get_sa_articles",
            "get_sa_article_detail",
            "get_sa_holding_period",
            "get_sa_article_review",
            "get_sa_article_review_evidence",
            "get_sa_article_research",
            "get_sa_company_data",
            "compare_financial_sources",
            "get_sa_market_news",
            "list_high_value_comments",
            "get_sa_comment_focus",
            "get_sa_feed",
            "get_economic_calendar",
            "get_macro_value",
            "get_sa_digest",
            "get_security_lifecycle_review",
            "list_security_lifecycle_reviews",
        }
        assert tool_names == expected
        assert {"get_iv_analysis", "get_iv_history_data", "scan_mispricing"}.isdisjoint(
            tool_names,
        )

    def test_news_source_schemas_expose_current_brand_not_durable_wire_id(self):
        from unittest.mock import MagicMock

        from src.agents.anthropic_agent.tools import get_anthropic_tools
        from src.agents.openai_agent.tools import create_openai_tools
        from src.tools.registry import create_default_registry

        expected = ["auto", "ibkr", "massive"]
        anthropic_tool = next(
            tool for tool in get_anthropic_tools() if tool["name"] == "get_ticker_news"
        )
        openai_tool = next(
            tool
            for tool in create_openai_tools(MagicMock())
            if tool.name == "tool_get_ticker_news"
        )
        registry_tool = create_default_registry().get("get_ticker_news")
        assert registry_tool is not None
        registry_source = next(
            parameter for parameter in registry_tool.parameters if parameter.name == "source"
        )

        assert (
            anthropic_tool["input_schema"]["properties"]["source"]["enum"]
            == expected
        )
        assert (
            openai_tool.params_json_schema["properties"]["source"]["enum"]
            == expected
        )
        assert registry_source.enum == expected


# ============================================================
# Anthropic Tool Execution Tests
# ============================================================

class _HermeticAgentBackend:
    def query_news(
        self,
        ticker=None,
        days=30,
        source="auto",
    ):
        del days
        rows = [
            {
                "date": "2026-07-30T14:00:00+0000",
                "ticker": "NVDA",
                "title": "NVIDIA earnings beat expectations",
                "source": "polygon",
                "url": "https://example.test/nvda-earnings",
                "publisher": "Example Wire",
                "description": "NVIDIA reported stronger earnings.",
            },
            {
                "date": "2026-07-30T13:00:00+0000",
                "ticker": "NVDA",
                "title": "NVIDIA product update",
                "source": "ibkr",
                "url": "https://example.test/nvda-product",
                "publisher": "Example Desk",
                "description": "NVIDIA announced a product update.",
            },
        ]
        frame = pd.DataFrame(rows)
        if ticker:
            frame = frame[frame["ticker"] == ticker.upper()]
        if source not in ("", "auto", None):
            frame = frame[frame["source"] == source]
        return frame.reset_index(drop=True)

    def query_prices(self, ticker, interval="15min", days=30):
        del days
        if ticker.upper() != "NVDA" or interval not in ("15min", "1d"):
            return pd.DataFrame(
                columns=["datetime", "open", "high", "low", "close", "volume"]
            )
        if interval == "1d":
            rows = [
                ("2026-07-29T00:00:00+0000", 100.0, 106.0, 99.0, 105.0, 1000),
                ("2026-07-30T00:00:00+0000", 105.0, 112.0, 104.0, 110.0, 1200),
            ]
        else:
            rows = [
                ("2026-07-30T13:30:00+0000", 100.0, 102.0, 99.0, 101.0, 100),
                ("2026-07-30T13:45:00+0000", 101.0, 106.0, 100.0, 105.0, 120),
            ]
        return pd.DataFrame(
            rows,
            columns=["datetime", "open", "high", "low", "close", "volume"],
        )


@pytest.fixture()
def hermetic_dal():
    return DataAccessLayer(backend=_HermeticAgentBackend())


class TestAnthropicToolExecution:
    @pytest.fixture
    def dal(self):
        return DataAccessLayer()

    def test_execute_get_ticker_news(self, hermetic_dal):
        from src.agents.anthropic_agent.tools import execute_tool

        result = execute_tool(
            "get_ticker_news",
            {"ticker": "NVDA", "days": 9999},
            hermetic_dal,
        )

        data = json.loads(_unwrap(result))
        assert data["ticker"] == "NVDA"
        assert data["count"] == 2
        assert data["source_breakdown"] == {"polygon": 1, "ibkr": 1}

    def test_execute_get_price_change(self, hermetic_dal):
        from src.agents.anthropic_agent.tools import execute_tool

        result = execute_tool(
            "get_price_change",
            {"ticker": "NVDA", "days": 30},
            hermetic_dal,
        )

        data = json.loads(_unwrap(result))
        assert data["ticker"] == "NVDA"
        assert data["bar_count"] == 2
        assert data["change_pct"] == 10.0

    def test_execute_calculate_greeks(self, dal):
        """execute_tool dispatches to calculate_greeks (no DAL needed)."""
        from src.agents.anthropic_agent.tools import execute_tool

        result = execute_tool(
            "calculate_greeks",
            {"S": 100, "K": 105, "T": 0.25, "r": 0.05, "sigma": 0.20},
            dal
        )

        data = json.loads(_unwrap(result))
        assert "delta" in data
        assert "gamma" in data
        assert 0 <= data["delta"] <= 1

    def test_execute_unknown_tool(self, dal):
        """Unknown tool returns error."""
        from src.agents.anthropic_agent.tools import execute_tool

        result = execute_tool("unknown_tool", {}, dal)
        data = json.loads(result)
        assert "error" in data

    def test_execute_get_sa_digest_dispatch(self, dal, monkeypatch):
        """execute_tool dispatches get_sa_digest with the correct kwargs.

        Counts tests don't catch a wiring mistake where the dispatch entry
        passes the wrong field name (e.g. 'lookback' instead of 'days').
        Lock the kwarg names + defaults via monkeypatch on the source
        module (execute_tool re-imports get_sa_digest function-locally,
        so we patch where it's defined)."""
        from src.agents.anthropic_agent.tools import execute_tool

        captured = {}

        def fake(*args, **kwargs):
            captured["args"] = args
            captured["kwargs"] = kwargs
            return {"ok": True}

        monkeypatch.setattr(
            "src.tools.sa_digest_tools.get_sa_digest", fake,
        )
        result = execute_tool(
            "get_sa_digest",
            {"ticker": "NVDA", "days": 30, "max_articles": 7},
            dal,
        )
        # First positional arg is the dal object the bridge passed in.
        assert captured["args"][0] is dal
        # Explicit kwargs should override defaults; missing keys should
        # fall back to the documented default values.
        kw = captured["kwargs"]
        assert kw["ticker"] == "NVDA"
        assert kw["days"] == 30
        assert kw["max_articles"] == 7
        assert kw["max_news"] == 5             # default per spec §3
        assert kw["max_comments"] == 8
        assert kw["min_comment_score"] == 4.0
        # Output is wrapped with the standard tool_output envelope.
        # Assert the envelope explicitly so a future drop of the wrapper
        # (or wrong tool_name attribute) trips this test — `_unwrap` alone
        # would silently fall through if the wrapper went away.
        assert result.startswith('<tool_output tool="get_sa_digest">')
        assert result.endswith("</tool_output>")
        assert json.loads(_unwrap(result)) == {"ok": True}


# ============================================================
# OpenAI Tool Creation Tests
# ============================================================

class TestOpenAIToolCreation:
    @pytest.fixture
    def dal(self):
        return DataAccessLayer()

    def test_create_tools_count(self, dal):
        """OpenAI bridge tools (registry + delegate_to_subagent)."""
        from src.agents.openai_agent.tools import create_openai_tools
        tools = create_openai_tools(dal)
        assert len(tools) == 63

    def test_tools_have_names(self, dal):
        """All tools have names (FunctionTool objects)."""
        from src.agents.openai_agent.tools import create_openai_tools
        tools = create_openai_tools(dal)

        for tool in tools:
            # OpenAI SDK wraps functions as FunctionTool objects
            assert hasattr(tool, "name")
            assert tool.name.startswith("tool_")


# ============================================================
# OpenAI max_tokens Tests
# ============================================================

class TestOpenAIMaxTokens:
    def test_reasoning_effort_uses_model_max(self, active_research_logins):
        """With reasoning effort != 'none', max_tokens = model max output."""
        from src.agents.openai_agent.agent import _build_agent
        agent = _build_agent("gpt-6-astra", [], reasoning_effort="xhigh")
        assert agent.model_settings.max_tokens == 128000

    def test_reasoning_none_uses_config_max(self, active_research_logins):
        """With reasoning effort == 'none', max_tokens = config.max_tokens."""
        from src.agents.openai_agent.agent import _build_agent
        agent = _build_agent("gpt-6-astra", [], reasoning_effort="none", max_tokens=16384)
        assert agent.model_settings.max_tokens == 16384

    def test_model_max_output_lookup(self):
        """Registered OpenAI models expose the reviewed output limit."""
        from src.agents.openai_agent.agent import _get_openai_max_output
        assert _get_openai_max_output("gpt-6-astra") == 128000           # default
        assert _get_openai_max_output("gpt-6-astra") == 128000           # legacy / fallback
        assert _get_openai_max_output("gpt-6-luna") == 128000
        assert _get_openai_max_output("gpt-6-luna") == 128000
        assert _get_openai_max_output("gpt-6-astra") == 128000           # legacy
        # Unknown models get default 128K
        assert _get_openai_max_output("gpt-fixture-unknown") == 128000
        # Unknown model gets default
        assert _get_openai_max_output("gpt-6-luna") == 128000

    def test_known_model_with_unknown_output_limit_is_rejected(self, monkeypatch):
        from src.agents.openai_agent.agent import (
            _get_openai_max_output,
        )

        from dataclasses import replace
        from src.model_capabilities import capability_for
        entry = replace(capability_for("gpt-6-luna"), max_output=None)
        monkeypatch.setattr("src.agents.openai_agent.agent._capability_for", lambda _: entry)
        with pytest.raises(ValueError) as exc_info:
            _get_openai_max_output("gpt-6-luna")

        assert exc_info.value.args == (
            {"code": "model_output_limit_unknown", "field": "model"},
        )


def test_anthropic_known_model_with_unknown_output_limit_is_rejected(monkeypatch):
    from src.agents.anthropic_agent import agent as anthropic_agent

    class UnknownOutputCapability:
        provider = "anthropic"
        max_output = None

    monkeypatch.setattr(
        anthropic_agent,
        "capability_for",
        lambda model: UnknownOutputCapability(),
    )

    with pytest.raises(ValueError) as exc_info:
        anthropic_agent._get_model_max_output("claude-future")

    assert exc_info.value.args == (
        {"code": "model_output_limit_unknown", "field": "model"},
    )


# ============================================================
# OpenAI _extract_tool_info Tests
# ============================================================

class TestExtractToolInfo:
    """Tests for _extract_tool_info() item type dispatch and fallback paths."""

    @pytest.fixture
    def pad(self, tmp_path):
        from src.agents.shared.scratchpad import Scratchpad
        return Scratchpad(query="test", provider="openai", model="test",
                          base_dir=tmp_path)

    @pytest.fixture
    def tracker(self):
        from src.agents.shared.token_tracker import TokenTracker
        return TokenTracker()

    def _make_result(self, items_per_response):
        """Build a mock Runner result with given output items per response."""
        from unittest.mock import MagicMock
        result = MagicMock()
        result.raw_responses = []
        for items in items_per_response:
            resp = MagicMock()
            resp.output = items
            result.raw_responses.append(resp)
        # Prevent record_openai_result from failing
        del result.usage
        return result

    def _make_call(self, name="get_ticker_news", args='{"ticker":"NVDA"}',
                   call_id="call_1", item_type="function_call"):
        from unittest.mock import MagicMock
        item = MagicMock()
        item.type = item_type
        item.name = name
        item.arguments = args
        item.call_id = call_id
        return item

    def _make_output(self, output="result_data", call_id="call_1",
                     item_type="function_call_output"):
        from unittest.mock import MagicMock
        item = MagicMock()
        item.type = item_type
        item.output = output
        item.call_id = call_id
        # Ensure no 'name' attr for output items to mimic real SDK
        del item.name
        del item.arguments
        return item

    def test_typed_call_and_output(self, pad, tracker):
        """Standard typed items: function_call + function_call_output."""
        from src.agents.openai_agent.agent import _extract_tool_info
        call = self._make_call()
        out = self._make_output()
        result = self._make_result([[call, out]])

        ext = _extract_tool_info(result, pad, tracker, "test")
        assert ext.tools_used == ["get_ticker_news"]
        assert len(ext.tool_calls_detail) == 1
        assert ext.tool_calls_detail[0]["result_preview"] == "result_data"
        assert "NVDA" in ext.tickers

    def test_untyped_fallback_with_call_id(self, pad, tracker):
        """Fallback: type=None, hasattr(output) + hasattr(call_id)."""
        from src.agents.openai_agent.agent import _extract_tool_info
        call = self._make_call(item_type=None)
        out = self._make_output(item_type=None)
        result = self._make_result([[call, out]])

        ext = _extract_tool_info(result, pad, tracker, "test")
        assert ext.tools_used == ["get_ticker_news"]
        assert ext.tool_calls_detail[0]["result_preview"] == "result_data"

    def test_untyped_output_without_call_id(self, pad, tracker):
        """Fallback: type=None, has output but NO call_id → positional fallback."""
        from src.agents.openai_agent.agent import _extract_tool_info
        from unittest.mock import MagicMock

        call = self._make_call(item_type=None)
        # Output item with no call_id
        out = MagicMock()
        out.type = None
        out.output = "orphan_result"
        del out.call_id
        del out.name
        del out.arguments
        result = self._make_result([[call, out]])

        ext = _extract_tool_info(result, pad, tracker, "test")
        assert ext.tools_used == ["get_ticker_news"]
        # Should still be captured via positional fallback
        assert ext.tool_calls_detail[0]["result_preview"] == "orphan_result"

    def test_call_id_mapping(self, pad, tracker):
        """Results matched to correct calls via call_id, not position."""
        from src.agents.openai_agent.agent import _extract_tool_info
        call_a = self._make_call(name="get_ticker_news", call_id="id_a",
                                 args='{"ticker":"AAPL"}')
        call_b = self._make_call(name="get_price_change", call_id="id_b",
                                 args='{"ticker":"MSFT","days":30}')
        # Results in reverse order
        out_b = self._make_output(output="price_result", call_id="id_b")
        out_a = self._make_output(output="news_result", call_id="id_a")
        result = self._make_result([[call_a, call_b, out_b, out_a]])

        ext = _extract_tool_info(result, pad, tracker, "test")
        assert ext.tools_used == ["get_ticker_news", "get_price_change"]
        assert ext.tool_calls_detail[0]["result_preview"] == "news_result"
        assert ext.tool_calls_detail[1]["result_preview"] == "price_result"
        assert ext.tickers == {"AAPL", "MSFT"}

    def test_tickers_from_list_param(self, pad, tracker):
        """Tickers extracted from list-type 'tickers' parameter."""
        from src.agents.openai_agent.agent import _extract_tool_info
        call = self._make_call(name="get_news_brief",
                               args='{"tickers":["NVDA","AMD","INTC"]}',
                               call_id="call_1")
        result = self._make_result([[call]])

        ext = _extract_tool_info(result, pad, tracker, "test")
        assert ext.tickers == {"NVDA", "AMD", "INTC"}

    def test_no_raw_responses(self, pad, tracker):
        """Result without raw_responses returns empty extraction."""
        from src.agents.openai_agent.agent import _extract_tool_info
        from unittest.mock import MagicMock
        result = MagicMock(spec=[])  # no raw_responses attr

        ext = _extract_tool_info(result, pad, tracker, "test")
        assert ext.tools_used == []
        assert ext.tool_calls_detail == []
        assert ext.tickers == set()

    def test_orphan_output_no_calls(self, pad, tracker):
        """Output item with no preceding call → skipped, unmatched counter."""
        from src.agents.openai_agent.agent import _extract_tool_info
        out = self._make_output(output="orphan", call_id="no_match")
        result = self._make_result([[out]])

        ext = _extract_tool_info(result, pad, tracker, "test")
        assert ext.tools_used == []
        assert ext.tool_calls_detail == []


# ============================================================
# API Endpoint Tests (without actual LLM calls)
# ============================================================

def _query_route_request(monkeypatch, method, path, **kwargs):
    import asyncio

    import httpx
    from fastapi import FastAPI

    from src.api.routes import query as query_routes

    app = FastAPI()
    app.include_router(query_routes.router)

    async def get_test_dal():
        return object()

    app.dependency_overrides[query_routes.get_dal] = get_test_dal
    monkeypatch.setattr(
        query_routes,
        "_resolve_personalization",
        lambda _assistant_stance: ("", {}),
    )

    async def request():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            return await client.request(method, path, **kwargs)

    return asyncio.run(request())


class TestQueryEndpoint:
    def test_providers_endpoint(self, monkeypatch):
        """GET /query/providers returns provider info."""
        r = _query_route_request(monkeypatch, "GET", "/query/providers")
        assert r.status_code == 200
        data = r.json()
        assert "providers" in data
        assert "openai" in data["providers"]
        assert "anthropic" in data["providers"]

    def test_query_endpoint_bad_provider(self, monkeypatch):
        """POST /query with unknown provider returns 400."""
        r = _query_route_request(
            monkeypatch,
            "POST",
            "/query",
            json={"question": "Test", "provider": "unknown"},
        )
        assert r.status_code == 400
        assert "Unknown provider" in r.json()["detail"]


# ============================================================
# Registry Integration Tests
# ============================================================

class TestRegistrySchemaExport:
    def test_to_openai_schema(self):
        """Registry exports OpenAI-compatible schemas."""
        from src.tools.registry import create_default_registry
        registry = create_default_registry()
        schemas = registry.to_openai_schema()

        assert len(schemas) == 62
        for schema in schemas:
            assert schema["type"] == "function"
            assert "function" in schema
            assert "name" in schema["function"]
            assert "description" in schema["function"]
            assert "parameters" in schema["function"]

    def test_to_anthropic_schema(self):
        """Registry exports Anthropic-compatible schemas."""
        from src.tools.registry import create_default_registry
        registry = create_default_registry()
        schemas = registry.to_anthropic_schema()

        assert len(schemas) == 62
        for schema in schemas:
            assert "name" in schema
            assert "description" in schema
            assert "input_schema" in schema
