"""
Tests for the Subagent dispatch system (Phase 6 of agent evolution).

Tests cover:
1. SubagentConfig creation and defaults
2. SUBAGENT_REGISTRY structure and recursion safety
3. Provider detection
4. Tool filtering (Anthropic + OpenAI)
5. dispatch_subagent() logic (routing, errors, complete context)
6. Anthropic subagent runner (mocked SDK)
7. OpenAI subagent runner (mocked SDK)
8. Bridge integration (schema + execute_tool dispatch)
9. 1M context beta support
"""

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch, PropertyMock

import pytest

# Pre-import agent modules so they capture the real get_agent_config
# BEFORE any tests mock it. Without this, _run_anthropic_subagent's
# dynamic import of agent.py during a mocked test would make agent.py
# permanently capture the mock reference (test isolation bug).
import src.agents.anthropic_agent.agent  # noqa: F401

from src.agents.shared.subagent import (
    SubagentConfig,
    SUBAGENT_REGISTRY,
    dispatch_subagent,
    _detect_provider,
    _filter_anthropic_tools,
    _filter_openai_tools,
    _use_extended_context_beta,
    _EXTENDED_CONTEXT_BETA,
)


# ============================================================
# SubagentConfig Tests
# ============================================================


@pytest.fixture
def registry():
    from src.tools.registry import create_default_registry
    return create_default_registry()


def test_all_subagent_tool_names_exist_in_registry(registry):
    for spec in SUBAGENT_REGISTRY.values():
        assert set(spec.tool_names) <= set(registry.list_names())


@pytest.mark.parametrize("channel", ["openai", "anthropic"])
def test_actual_subagent_inventory_keeps_current_financial_tools(channel):
    expected = {"get_fundamentals_analysis", "get_ticker_prices", "get_price_change"}
    spec = SUBAGENT_REGISTRY["deep_researcher"]
    assert expected <= set(spec.tool_names)
    if channel == "openai":
        from src.agents.openai_agent.tools import create_openai_tools
        filtered = _filter_openai_tools(create_openai_tools(None), spec.tool_names)
        names = {t.name.removeprefix("tool_") for t in filtered}
    else:
        from src.agents.anthropic_agent.tools import get_anthropic_tools
        filtered = _filter_anthropic_tools(get_anthropic_tools(), spec.tool_names)
        names = {t["name"] for t in filtered}
    assert expected <= names
    assert "get_sec_filings" not in names


def test_builtin_subagents_use_current_generation_runtime_defaults():
    assert SUBAGENT_REGISTRY["code_analyst"].model == "gpt-6.1-sol"
    assert SUBAGENT_REGISTRY["deep_researcher"].model == "gpt-6.1-sol"
    assert SUBAGENT_REGISTRY["data_summarizer"].model == "claude-sonnet-5-5"
    assert SUBAGENT_REGISTRY["reviewer"].model == "claude-opus-5-5"

class TestSubagentConfig:
    def test_config_creation(self):
        cfg = SubagentConfig(
            name="test",
            description="A test subagent",
            model="gpt-6-astra",
            system_prompt="You are a test agent.",
            tool_names=["get_ticker_news"],
        )
        assert cfg.name == "test"
        assert cfg.model == "gpt-6-astra"
        assert cfg.tool_names == ["get_ticker_news"]

    def test_config_defaults(self):
        cfg = SubagentConfig(
            name="test",
            description="",
            model="gpt-6-astra",
            system_prompt="test",
        )
        assert cfg.max_turns == 8
        assert cfg.reasoning_effort is None
        assert cfg.anthropic_effort is None
        assert cfg.anthropic_thinking is False
        assert cfg.extended_context is False
        assert cfg.tool_names == []


# ============================================================
# Registry Tests
# ============================================================

class TestSubagentRegistry:
    def test_registry_has_4_subagents(self):
        assert len(SUBAGENT_REGISTRY) == 4
        assert "code_analyst" in SUBAGENT_REGISTRY
        assert "deep_researcher" in SUBAGENT_REGISTRY
        assert "data_summarizer" in SUBAGENT_REGISTRY
        assert "reviewer" in SUBAGENT_REGISTRY

    def test_no_delegate_in_any_subagent(self):
        """Recursion prevention: no subagent should have delegate_to_subagent."""
        for name, config in SUBAGENT_REGISTRY.items():
            assert "delegate_to_subagent" not in config.tool_names, (
                f"Subagent '{name}' has delegate_to_subagent — would allow recursion"
            )

    def test_all_configs_have_required_fields(self):
        for name, config in SUBAGENT_REGISTRY.items():
            assert config.name == name
            assert config.description
            assert config.model
            assert config.system_prompt
            assert config.max_turns > 0

    def test_code_analyst_uses_openai(self):
        cfg = SUBAGENT_REGISTRY["code_analyst"]
        assert _detect_provider(cfg.model) == "openai"
        assert cfg.reasoning_effort == "xhigh"

    def test_data_summarizer_uses_anthropic(self):
        cfg = SUBAGENT_REGISTRY["data_summarizer"]
        assert _detect_provider(cfg.model) == "anthropic"
        assert cfg.anthropic_thinking is True  # adaptive thinking

    def test_data_summarizer_uses_sonnet(self):
        """data_summarizer should use the configured default analysis tier."""
        cfg = SUBAGENT_REGISTRY["data_summarizer"]
        assert "sonnet" in cfg.model

    def test_reviewer_config(self):
        cfg = SUBAGENT_REGISTRY["reviewer"]
        assert _detect_provider(cfg.model) == "anthropic"
        assert cfg.anthropic_thinking is True
        assert cfg.anthropic_effort == "max"
        assert len(cfg.tool_names) <= 3  # reviewer relies on reasoning
        assert "delegate_to_subagent" not in cfg.tool_names

    def test_code_analyst_uses_existing_data_tools_without_python_execution(self):
        configured_names = {
            tool_name
            for config in SUBAGENT_REGISTRY.values()
            for tool_name in config.tool_names
        }
        assert {"tavily_search", "tavily_fetch"}.isdisjoint(configured_names)

        cfg = SUBAGENT_REGISTRY["code_analyst"]
        assert "execute_python_analysis" not in cfg.tool_names
        assert "get_fundamentals_analysis" in cfg.tool_names
        assert "web_browse" not in cfg.tool_names
        assert all(
            "execute_python_analysis" not in config.tool_names
            for config in SUBAGENT_REGISTRY.values()
        )
        assert "web_browse" in SUBAGENT_REGISTRY["deep_researcher"].tool_names
        assert SUBAGENT_REGISTRY["reviewer"].tool_names == ["get_ticker_news"]

    def test_code_analyst_uses_the_bounded_financial_calculators(self):
        expected = {
            "calculate_compound_growth",
            "calculate_dcf",
            "calculate_implied_valuation",
            "calculate_peer_statistics",
            "calculate_weighted_scenarios",
        }
        cfg = SUBAGENT_REGISTRY["code_analyst"]
        assert expected <= set(cfg.tool_names)
        assert all(tool_name in cfg.system_prompt for tool_name in expected)


# ============================================================
# Provider Detection Tests
# ============================================================

class TestDetectProvider:
    @pytest.mark.parametrize(("model", "expected"), [
        ("gpt-6.2-astra", "openai"), ("gpt-6.2-sol", "openai"),
        ("claude-opus-5-5", "anthropic"), ("claude-sonnet-5-5", "anthropic"),
        ("fixture-not-registered", None), ("claude-sonnet-5-5-20990101", None),
    ])
    def test_only_a_registered_model_selects_a_provider(self, model, expected):
        assert _detect_provider(model) == expected

    def test_unregistered_model_does_not_capture_a_child_login(self, monkeypatch):
        from dataclasses import replace
        from src.agents.shared import subagent

        model = "gpt-fixture-unregistered"
        monkeypatch.setattr(subagent, "_apply_config_overrides", lambda cfg: replace(cfg, model=model))
        monkeypatch.setattr("src.auth_drivers.runtime_binding.capture_child_runtime_auth",
                            lambda *_: pytest.fail("unregistered model consulted a login"))
        result = asyncio.run(subagent.dispatch_subagent_async(next(iter(SUBAGENT_REGISTRY)), "test"))
        assert (result["model"], result["provider"], result["error"]) == (model, "", "model_not_in_registry")


# ============================================================
# Tool Filtering Tests
# ============================================================

class TestFilterAnthropicTools:
    def test_filter_whitelist(self):
        tools = [
            {"name": "get_ticker_news", "description": "..."},
            {"name": "get_price_change", "description": "..."},
            {"name": "detect_news_volume_anomaly", "description": "..."},
        ]
        result = _filter_anthropic_tools(
            tools, ["get_ticker_news", "detect_news_volume_anomaly"]
        )
        assert len(result) == 2
        names = {t["name"] for t in result}
        assert names == {"get_ticker_news", "detect_news_volume_anomaly"}

    def test_filter_empty_whitelist(self):
        tools = [{"name": "get_ticker_news", "description": "..."}]
        result = _filter_anthropic_tools(tools, [])
        assert result == []


class TestFilterOpenaiTools:
    def test_filter_by_canonical_name(self):
        """OpenAI tools have tool_ prefix; filter should match both."""
        mock_tool_a = MagicMock()
        mock_tool_a.name = "tool_get_ticker_news"
        mock_tool_b = MagicMock()
        mock_tool_b.name = "tool_get_price_change"
        mock_tool_c = MagicMock()
        mock_tool_c.name = "tool_detect_news_volume_anomaly"

        result = _filter_openai_tools(
            [mock_tool_a, mock_tool_b, mock_tool_c],
            ["get_ticker_news", "detect_news_volume_anomaly"],
        )
        assert len(result) == 2

    def test_filter_handles_exact_name_match(self):
        """Also match if tool name is exactly the canonical name (no prefix)."""
        mock_tool = MagicMock()
        mock_tool.name = "get_ticker_news"  # no prefix
        result = _filter_openai_tools([mock_tool], ["get_ticker_news"])
        assert len(result) == 1

    def test_filter_empty_whitelist(self):
        mock_tool = MagicMock()
        mock_tool.name = "tool_get_ticker_news"
        result = _filter_openai_tools([mock_tool], [])
        assert result == []


# ============================================================
# dispatch_subagent() Tests
# ============================================================

@pytest.mark.usefixtures("active_research_logins")
class TestDispatchSubagent:
    def test_unknown_subagent_returns_error(self):
        result = dispatch_subagent("nonexistent", task="test")
        assert result["error"]
        assert "nonexistent" in result["error"]
        assert result["answer"] == ""

    def test_dispatch_returns_expected_keys(self):
        result = dispatch_subagent("nonexistent", task="test")
        expected_keys = {"subagent", "answer", "tools_used", "model", "provider", "token_usage", "error"}
        assert set(result.keys()) == expected_keys

    @pytest.mark.parametrize("name,runner", [
        ("code_analyst", "_run_openai_subagent"),
        ("data_summarizer", "_run_anthropic_subagent"),
    ])
    def test_context_json_is_preserved_above_old_character_cap(self, name, runner):
        long_context = json.dumps({"evidence": "x" * 20_000, "last": "retain this"})

        with patch(f"src.agents.shared.subagent.{runner}") as mock_runner:
            mock_runner.return_value = {"answer": "ok", "tools_used": [], "token_usage": {}}
            result = dispatch_subagent(name, task="test", context_json=long_context)

            assert result["error"] is None
            assert mock_runner.call_args.args[1] == f"Task: test\n\nContext data:\n{long_context}"

    @patch("src.agents.shared.subagent._run_openai_subagent")
    def test_exception_returns_error_json(self, mock_runner):
        mock_runner.side_effect = RuntimeError("SDK exploded")
        result = dispatch_subagent("code_analyst", task="test")
        assert result["error"] == "SDK exploded"
        assert result["answer"] == ""

    @patch("src.agents.shared.subagent._run_anthropic_subagent")
    def test_dispatch_routes_to_anthropic(self, mock_runner):
        mock_runner.return_value = {"answer": "summary", "tools_used": [], "token_usage": {}}
        result = dispatch_subagent("data_summarizer", task="summarize")
        mock_runner.assert_called_once()
        assert result["provider"] == "anthropic"
        assert result["answer"] == "summary"

    @patch("src.agents.shared.subagent._run_openai_subagent")
    def test_dispatch_routes_to_openai(self, mock_runner):
        mock_runner.return_value = {"answer": "calculated", "tools_used": [], "token_usage": {}}
        result = dispatch_subagent("code_analyst", task="calculate")
        mock_runner.assert_called_once()
        assert result["provider"] == "openai"


# ============================================================
# Anthropic Subagent Runner Tests (mocked SDK)
# ============================================================

class TestAnthropicSubagentRunner:
    def _make_mock_response(self, text="Done", stop_reason="end_turn", tool_use=None):
        """Create a mock Anthropic response."""
        response = MagicMock()
        response.stop_reason = stop_reason
        response.usage = MagicMock()
        response.usage.input_tokens = 100
        response.usage.output_tokens = 50
        response.usage.cache_creation_input_tokens = 0
        response.usage.cache_read_input_tokens = 0

        blocks = []
        if text:
            text_block = MagicMock()
            text_block.type = "text"
            text_block.text = text
            blocks.append(text_block)
        if tool_use:
            for tu in tool_use:
                tool_block = MagicMock()
                tool_block.type = "tool_use"
                tool_block.name = tu["name"]
                tool_block.input = tu["input"]
                tool_block.id = tu.get("id", "toolu_123")
                blocks.append(tool_block)

        response.content = blocks
        return response

    @patch("src.agents.anthropic_agent.tools.get_anthropic_tools")
    @patch("src.agents.anthropic_agent.tools.execute_tool")
    @patch("src.auth_drivers.live_resolver.live_anthropic_async_client")
    @patch("src.agents.config.get_agent_config")
    def test_anthropic_subagent_success(self, mock_config, mock_anthropic_cls, mock_exec, mock_tools):
        """Simple case: model returns text, no tool calls."""
        mock_config.return_value = MagicMock(max_tokens=16384)
        mock_tools.return_value = []

        response = self._make_mock_response("Analysis complete")
        mock_client = MagicMock()
        mock_client.with_middleware.return_value = mock_client
        mock_client.close = AsyncMock()
        mock_stream = MagicMock()
        mock_stream.__aenter__ = AsyncMock(return_value=mock_stream)
        mock_stream.__aexit__ = AsyncMock(return_value=False)
        mock_stream.get_final_message = AsyncMock(return_value=response)
        mock_client.messages.stream.return_value = mock_stream
        mock_anthropic_cls.return_value = mock_client

        from src.agents.shared.subagent import _run_anthropic_subagent
        config = SubagentConfig(
            name="test", description="", model="claude-opus-5-5",
            system_prompt="test",
        )
        result = asyncio.run(_run_anthropic_subagent(config, "test question", dal=None))
        assert result["answer"] == "Analysis complete"

    @patch("src.agents.anthropic_agent.tools.get_anthropic_tools")
    @patch("src.agents.anthropic_agent.tools.execute_tool")
    @patch("src.auth_drivers.live_resolver.live_anthropic_async_client")
    @patch("src.agents.config.get_agent_config")
    def test_anthropic_subagent_tool_loop(self, mock_config, mock_anthropic_cls, mock_exec, mock_tools):
        """Model calls a tool, then finishes."""
        mock_config.return_value = MagicMock(max_tokens=16384)
        mock_tools.return_value = []
        mock_exec.return_value = '{"price": 100}'

        # First response: tool_use
        tool_response = self._make_mock_response(
            text="", stop_reason="tool_use",
            tool_use=[{"name": "get_ticker_news", "input": {"ticker": "NVDA"}}]
        )
        # Second response: final text
        final_response = self._make_mock_response("Here is the analysis")

        mock_client = MagicMock()
        mock_client.with_middleware.return_value = mock_client
        mock_client.close = AsyncMock()
        mock_stream_1 = MagicMock()
        mock_stream_1.__aenter__ = AsyncMock(return_value=mock_stream_1)
        mock_stream_1.__aexit__ = AsyncMock(return_value=False)
        mock_stream_1.get_final_message = AsyncMock(return_value=tool_response)

        mock_stream_2 = MagicMock()
        mock_stream_2.__aenter__ = AsyncMock(return_value=mock_stream_2)
        mock_stream_2.__aexit__ = AsyncMock(return_value=False)
        mock_stream_2.get_final_message = AsyncMock(return_value=final_response)

        mock_client.messages.stream.side_effect = [mock_stream_1, mock_stream_2]
        mock_anthropic_cls.return_value = mock_client

        from src.agents.shared.subagent import _run_anthropic_subagent
        config = SubagentConfig(
            name="test", description="", model="claude-opus-5-5",
            system_prompt="test", max_turns=5,
        )
        result = asyncio.run(_run_anthropic_subagent(config, "test", dal=None))
        assert result["answer"] == "Here is the analysis"
        assert "get_ticker_news" in result["tools_used"]

    @patch("src.agents.anthropic_agent.tools.get_anthropic_tools")
    @patch("src.agents.anthropic_agent.tools.execute_tool")
    @patch("src.auth_drivers.live_resolver.live_anthropic_async_client")
    @patch("src.agents.config.get_agent_config")
    def test_anthropic_subagent_max_turns(self, mock_config, mock_anthropic_cls, mock_exec, mock_tools):
        """Subagent reaches max_turns limit."""
        mock_config.return_value = MagicMock(max_tokens=16384)
        mock_tools.return_value = []
        mock_exec.return_value = '{"data": "ok"}'

        # Always returns tool_use
        tool_response = self._make_mock_response(
            text="", stop_reason="tool_use",
            tool_use=[{"name": "get_ticker_news", "input": {"ticker": "NVDA"}}]
        )

        mock_client = MagicMock()
        mock_client.with_middleware.return_value = mock_client
        mock_client.close = AsyncMock()
        mock_stream = MagicMock()
        mock_stream.__aenter__ = AsyncMock(return_value=mock_stream)
        mock_stream.__aexit__ = AsyncMock(return_value=False)
        mock_stream.get_final_message = AsyncMock(return_value=tool_response)
        mock_client.messages.stream.return_value = mock_stream
        mock_anthropic_cls.return_value = mock_client

        from src.agents.shared.subagent import _run_anthropic_subagent
        config = SubagentConfig(
            name="test", description="", model="claude-opus-5-5",
            system_prompt="test", max_turns=2,
        )
        result = asyncio.run(_run_anthropic_subagent(config, "test", dal=None))
        assert "maximum" in result["answer"].lower()

    @patch("src.agents.anthropic_agent.tools.get_anthropic_tools")
    @patch("src.agents.anthropic_agent.tools.execute_tool")
    @patch("src.auth_drivers.live_resolver.live_anthropic_async_client")
    @patch("src.agents.config.get_agent_config")
    def test_anthropic_subagent_1m_context_ga(self, mock_config, mock_anthropic_cls, mock_exec, mock_tools):
        """1M context is GA for 4.6 — uses standard stream, no beta header needed."""
        mock_config.return_value = MagicMock(max_tokens=16384)
        mock_tools.return_value = []

        response = self._make_mock_response("done")
        mock_client = MagicMock()
        mock_client.with_middleware.return_value = mock_client
        mock_client.close = AsyncMock()
        mock_stream = MagicMock()
        mock_stream.__aenter__ = AsyncMock(return_value=mock_stream)
        mock_stream.__aexit__ = AsyncMock(return_value=False)
        mock_stream.get_final_message = AsyncMock(return_value=response)
        mock_client.messages.stream.return_value = mock_stream
        mock_anthropic_cls.return_value = mock_client

        from src.agents.shared.subagent import _run_anthropic_subagent
        config = SubagentConfig(
            name="test", description="", model="claude-opus-5-5",
            system_prompt="test", extended_context=True,
        )
        result = asyncio.run(_run_anthropic_subagent(config, "test", dal=None))

        # 1M context GA: standard stream, not beta
        mock_client.messages.stream.assert_called_once()
        mock_client.beta.messages.stream.assert_not_called()
        assert result["answer"] == "done"


# ============================================================
# OpenAI Subagent Runner Tests (mocked SDK)
# ============================================================

@pytest.mark.usefixtures("active_research_logins")
class TestOpenaiSubagentRunner:
    @patch("src.agents.openai_agent.agent._get_openai_max_output")
    @patch("src.agents.openai_agent.tools.create_openai_tools")
    @patch("agents.Runner")
    @patch("src.agents.config.get_agent_config")
    def test_openai_subagent_success(self, mock_config, mock_runner_cls, mock_tools, mock_max_output):
        mock_config.return_value = MagicMock(reasoning_effort="xhigh", max_tokens=16384)
        mock_tools.return_value = []
        mock_max_output.return_value = 128000

        mock_result = MagicMock()
        mock_result.final_output = "The Sharpe ratio is 1.5"
        mock_result.raw_responses = []
        mock_runner_cls.run = AsyncMock(return_value=mock_result)

        from src.agents.shared.subagent import _run_openai_subagent
        config = SubagentConfig(
            name="code_analyst", description="", model="gpt-6-astra",
            system_prompt="test", reasoning_effort="xhigh",
        )
        result = asyncio.run(_run_openai_subagent(config, "calculate Sharpe", dal=None))
        assert "1.5" in result["answer"]
        mock_runner_cls.run.assert_awaited_once()

    @patch("src.agents.openai_agent.agent._get_openai_max_output")
    @patch("src.agents.openai_agent.tools.create_openai_tools")
    @patch("agents.Runner")
    @patch("src.agents.config.get_agent_config")
    def test_openai_subagent_tools_extracted(self, mock_config, mock_runner_cls, mock_tools, mock_max_output):
        """tools_used should be extracted from raw_responses."""
        mock_config.return_value = MagicMock(reasoning_effort="xhigh", max_tokens=16384)
        mock_tools.return_value = []
        mock_max_output.return_value = 128000

        # Build mock raw_responses with tool usage
        mock_item = MagicMock()
        mock_item.name = "tool_get_ticker_prices"
        mock_output = MagicMock()
        mock_output.output = [mock_item]
        mock_raw = MagicMock()
        mock_raw.usage = MagicMock()
        mock_raw.usage.input_tokens = 100
        mock_raw.usage.output_tokens = 50
        mock_raw.usage.input_tokens_details = MagicMock(cached_tokens=0)

        mock_result = MagicMock()
        mock_result.final_output = "done"
        mock_result.raw_responses = [mock_output]
        mock_runner_cls.run = AsyncMock(return_value=mock_result)

        from src.agents.shared.subagent import _run_openai_subagent
        config = SubagentConfig(
            name="code_analyst", description="", model="gpt-6-astra",
            system_prompt="test",
        )
        result = asyncio.run(_run_openai_subagent(config, "test", dal=None))
        assert "tool_get_ticker_prices" in result["tools_used"]


# ============================================================
# 1M Context Beta Tests
# ============================================================

class TestExtendedContextBeta:
    """GA context windows do not require the extended-context beta header."""

    def test_registered_opus_ga_no_beta(self):
        # Registered Opus: 1M is GA, no beta header needed
        assert _use_extended_context_beta("claude-opus-5-5", True) is False

    def test_registered_sonnet_ga_no_beta(self):
        # Registered Sonnet: 1M is GA, no beta header needed
        assert _use_extended_context_beta("claude-sonnet-5-5", True) is False

    def test_disabled(self):
        assert _use_extended_context_beta("claude-sonnet-5-5-20250929", False) is False

    def test_unsupported_model(self):
        assert _use_extended_context_beta("claude-haiku-5-5-20251001", True) is False

    def test_openai_model_unsupported(self):
        assert _use_extended_context_beta("gpt-6-astra", True) is False

    def test_beta_constant(self):
        assert _EXTENDED_CONTEXT_BETA == "context-1m-2025-08-07"


# ============================================================
# Bridge Integration Tests
# ============================================================

class TestAnthropicBridgeIntegration:
    def test_anthropic_tools_includes_delegate(self):
        from src.agents.anthropic_agent.tools import get_anthropic_tools
        tools = get_anthropic_tools()
        names = {t["name"] for t in tools}
        assert "delegate_to_subagent" in names

    def test_anthropic_tools_match_registry(self):
        from src.agents.anthropic_agent.tools import get_anthropic_tools
        from src.tools.registry import create_default_registry

        bridge_names = {tool["name"] for tool in get_anthropic_tools()}
        registry_names = set(create_default_registry().list_names())
        retired = {
            "get_news_sentiment_summary", "detect_anomalies",
            "synthesize_signal", "get_signal_factors",
        }
        assert bridge_names.isdisjoint(retired)
        assert bridge_names == registry_names | {"delegate_to_subagent"}

    def test_delegate_schema_has_enum(self):
        from src.agents.anthropic_agent.tools import get_anthropic_tools
        tools = get_anthropic_tools()
        delegate = [t for t in tools if t["name"] == "delegate_to_subagent"][0]
        enum = delegate["input_schema"]["properties"]["subagent"]["enum"]
        assert set(enum) == {"code_analyst", "deep_researcher", "data_summarizer", "reviewer"}

    @patch("src.agents.anthropic_agent.tools._dispatch_subagent")
    def test_execute_tool_dispatches_delegate(self, mock_dispatch):
        from src.agents.anthropic_agent.tools import execute_tool
        mock_dispatch.return_value = {"answer": "delegated", "tools_used": []}

        result = execute_tool(
            "delegate_to_subagent",
            {"subagent": "code_analyst", "task": "test"},
            dal=None,
        )
        mock_dispatch.assert_called_once()


class TestOpenAiBridgeIntegration:
    def test_openai_tools_match_registry(self):
        from src.agents.openai_agent.tools import create_openai_tools
        from src.tools.registry import create_default_registry

        tools = create_openai_tools(MagicMock())
        bridge_names = {
            name.removeprefix("tool_")
            for name in (getattr(tool, "name", "") for tool in tools)
        }
        registry_names = set(create_default_registry().list_names())
        retired = {
            "get_news_sentiment_summary", "detect_anomalies",
            "synthesize_signal", "get_signal_factors",
        }
        assert bridge_names.isdisjoint(retired)
        assert bridge_names == registry_names | {"delegate_to_subagent"}

    def test_openai_tools_includes_delegate(self):
        from src.agents.openai_agent.tools import create_openai_tools
        mock_dal = MagicMock()
        tools = create_openai_tools(mock_dal)
        names = {getattr(t, "name", "") for t in tools}
        assert "tool_delegate_to_subagent" in names


# ============================================================
# Config Integration Tests
# ============================================================

class TestConfigExtendedContext:
    def test_config_has_extended_context_field(self):
        from src.agents.config import AgentConfig
        config = AgentConfig()
        assert config.extended_context is False

    def test_config_extended_context_settable(self):
        from src.agents.config import AgentConfig
        config = AgentConfig(extended_context=True)
        assert config.extended_context is True


# ============================================================
# Config Override & Persistence Tests
# ============================================================

class TestConfigSubagentModels:
    def test_config_subagent_models_default_empty(self):
        from src.agents.config import AgentConfig
        config = AgentConfig()
        assert config.subagent_models == {}

    def test_config_subagent_models_settable(self):
        from src.agents.config import AgentConfig
        config = AgentConfig(subagent_models={"code_analyst": "claude-opus-5-5"})
        assert config.subagent_models["code_analyst"] == "claude-opus-5-5"

    @patch("src.agents.config.get_agent_config")
    def test_model_override_applied(self, mock_config):
        """_apply_config_overrides should swap the model."""
        mock_config.return_value = MagicMock(
            subagent_models={"code_analyst": "claude-opus-5-5"},
            subagent_max_turns={},
        )
        from src.agents.shared.subagent import _apply_config_overrides
        original = SubagentConfig(
            name="code_analyst", description="", model="gpt-6-astra",
            system_prompt="test",
        )
        result = _apply_config_overrides(original)
        assert result.model == "claude-opus-5-5"
        # Original should be unchanged
        assert original.model == "gpt-6-astra"

    @patch("src.agents.config.get_agent_config")
    def test_model_override_not_applied_when_empty(self, mock_config):
        mock_config.return_value = MagicMock(
            subagent_models={}, subagent_max_turns={},
        )
        from src.agents.shared.subagent import _apply_config_overrides
        original = SubagentConfig(
            name="code_analyst", description="", model="gpt-6-astra",
            system_prompt="test",
        )
        result = _apply_config_overrides(original)
        assert result.model == "gpt-6-astra"
        assert result is original  # no copy needed

    @patch("src.agents.config.get_agent_config")
    def test_model_override_same_model_no_copy(self, mock_config):
        """If override is same as default, return original."""
        mock_config.return_value = MagicMock(
            subagent_models={"code_analyst": "gpt-6-astra"},
            subagent_max_turns={},
        )
        from src.agents.shared.subagent import _apply_config_overrides
        original = SubagentConfig(
            name="code_analyst", description="", model="gpt-6-astra",
            system_prompt="test",
        )
        result = _apply_config_overrides(original)
        assert result is original

    @patch("src.agents.config.get_agent_config")
    def test_max_turns_override_applied(self, mock_config):
        """_apply_config_overrides should override max_turns."""
        mock_config.return_value = MagicMock(
            subagent_models={},
            subagent_max_turns={"deep_researcher": 15},
        )
        from src.agents.shared.subagent import _apply_config_overrides
        original = SubagentConfig(
            name="deep_researcher", description="", model="gpt-6-astra",
            system_prompt="test", max_turns=10,
        )
        result = _apply_config_overrides(original)
        assert result.max_turns == 15
        assert original.max_turns == 10  # unchanged

    @patch("src.agents.config.get_agent_config")
    def test_both_overrides_applied(self, mock_config):
        """Both model and max_turns overrides at once."""
        mock_config.return_value = MagicMock(
            subagent_models={"code_analyst": "claude-opus-5-5"},
            subagent_max_turns={"code_analyst": 12},
        )
        from src.agents.shared.subagent import _apply_config_overrides
        original = SubagentConfig(
            name="code_analyst", description="", model="gpt-6-astra",
            system_prompt="test", max_turns=8,
        )
        result = _apply_config_overrides(original)
        assert result.model == "claude-opus-5-5"
        assert result.max_turns == 12
        assert original.model == "gpt-6-astra"
        assert original.max_turns == 8


class TestDeepMerge:
    def test_basic_merge(self):
        from src.agents.config import _deep_merge
        base = {"a": 1, "b": 2}
        override = {"b": 3, "c": 4}
        result = _deep_merge(base, override)
        assert result == {"a": 1, "b": 3, "c": 4}

    def test_nested_merge(self):
        from src.agents.config import _deep_merge
        base = {"llm": {"model": "gpt-6-luna", "effort": "high"}}
        override = {"llm": {"model": "claude-opus-5-5"}}
        result = _deep_merge(base, override)
        assert result == {"llm": {"model": "claude-opus-5-5", "effort": "high"}}

    def test_override_replaces_non_dict(self):
        from src.agents.config import _deep_merge
        base = {"a": [1, 2]}
        override = {"a": [3]}
        result = _deep_merge(base, override)
        assert result == {"a": [3]}

    def test_original_unchanged(self):
        from src.agents.config import _deep_merge
        base = {"a": {"x": 1}}
        override = {"a": {"y": 2}}
        result = _deep_merge(base, override)
        assert "y" not in base["a"]  # base unchanged


class TestSaveLocalOverride:
    def test_save_and_load(self, tmp_path, monkeypatch):
        """Integration test: save override, then load it."""
        import src.agents.config as cfg_mod
        local_file = tmp_path / "user_profile.local.yaml"
        (tmp_path / "user_profile.yaml").write_text("{}\n", encoding="utf-8")
        monkeypatch.setenv("ARKSCOPE_PROFILE_DIR", str(tmp_path))
        cfg_mod.get_agent_config.cache_clear()

        cfg_mod.save_local_override(
            "llm_preferences", "subagent_models",
            {"code_analyst": "claude-opus-5-5"},
        )

        assert local_file.exists()
        import yaml
        with open(local_file) as f:
            data = yaml.safe_load(f)
        assert data["llm_preferences"]["subagent_models"]["code_analyst"] == "claude-opus-5-5"

    def test_save_merges_existing(self, tmp_path, monkeypatch):
        """Saving should merge with existing local file, not overwrite."""
        import yaml
        import src.agents.config as cfg_mod
        local_file = tmp_path / "user_profile.local.yaml"
        (tmp_path / "user_profile.yaml").write_text("{}\n", encoding="utf-8")
        monkeypatch.setenv("ARKSCOPE_PROFILE_DIR", str(tmp_path))
        cfg_mod.get_agent_config.cache_clear()

        # Write initial content
        with open(local_file, "w") as f:
            yaml.dump({"llm_preferences": {"anthropic_thinking": True}}, f)

        # Save subagent override
        cfg_mod.save_local_override(
            "llm_preferences", "subagent_models",
            {"code_analyst": "claude-opus-5-5"},
        )

        with open(local_file) as f:
            data = yaml.safe_load(f)

        # Both settings should exist
        assert data["llm_preferences"]["anthropic_thinking"] is True
        assert data["llm_preferences"]["subagent_models"]["code_analyst"] == "claude-opus-5-5"
