"""Tests for server-side compaction L2 (Phase 7a)."""

from unittest.mock import MagicMock, patch

import pytest

from src.agents.config import AgentConfig
from src.agents.anthropic_agent.agent import (
    _COMPACTION_BETA,
    _COMPACTION_MODELS,
    _supports_compaction,
)
from src.agents.openai_agent.agent import _configure_inline_compaction


# ── Config defaults ──────────────────────────────────────────


class TestCompactionConfig:
    def test_default_on(self):
        config = AgentConfig()
        assert config.server_compaction is True

    def test_can_enable(self):
        config = AgentConfig(server_compaction=True)
        assert config.server_compaction is True


# ── Anthropic compaction support ─────────────────────────────


class TestAnthropicCompaction:
    def test_registered_fable52_supported_without_successor_inheritance(self):
        assert _supports_compaction("claude-fable-5-2") is True
        assert _supports_compaction("claude-fable-5-2-3") is False

    def test_current_opus_supported(self):
        assert _supports_compaction("claude-opus-5-5") is True

    def test_current_sonnet_supported(self):
        assert _supports_compaction("claude-sonnet-5-5") is True

    def test_haiku_not_supported(self):
        assert _supports_compaction("claude-haiku-5-5-20251001") is False

    def test_unknown_not_supported(self):
        assert _supports_compaction("some-other-model") is False

    def test_compaction_beta_string(self):
        assert _COMPACTION_BETA == "compact-2026-01-12"

    def test_compaction_models_set(self):
        assert "claude-opus-5-5" in _COMPACTION_MODELS
        assert "claude-sonnet-5-5" in _COMPACTION_MODELS


# ── OpenAI request compaction ───────────────────────────────


class TestOpenAICompaction:
    def test_explicit_failure_on_import_error(self):
        with patch.dict("sys.modules", {"agents.models.openai_responses": None}):
            with pytest.raises(ValueError, match="research_compaction_unavailable"):
                _configure_inline_compaction(MagicMock(), AgentConfig())

    def test_missing_bound_client_is_not_replaced_by_sdk_default(self):
        from types import SimpleNamespace
        with pytest.raises(ValueError, match="research_compaction_unavailable"):
            _configure_inline_compaction(SimpleNamespace(model="gpt-6.1-sol"), AgentConfig())


# ── Integration: config propagation ──────────────────────────


class TestCompactionConfigPropagation:
    @patch("src.agents.config._load_user_profile")
    def test_config_loads_from_yaml(self, mock_profile):
        """server_compaction should load from llm_preferences."""
        mock_profile.return_value = {
            "llm_preferences": {"server_compaction": True}
        }
        from src.agents.config import get_agent_config
        get_agent_config.cache_clear()
        try:
            config = get_agent_config()
            assert config.server_compaction is True
        finally:
            get_agent_config.cache_clear()

    @patch("src.agents.config._load_user_profile")
    def test_config_default_when_not_in_yaml(self, mock_profile):
        """Absent setting enables compaction; explicit saved false stays false."""
        mock_profile.return_value = {"llm_preferences": {}}
        from src.agents.config import get_agent_config
        get_agent_config.cache_clear()
        try:
            config = get_agent_config()
            assert config.server_compaction is True
        finally:
            get_agent_config.cache_clear()

    @patch("src.agents.config._load_user_profile")
    def test_saved_off_and_custom_threshold_are_preserved(self, mock_profile):
        from src.agents.config import get_agent_config
        mock_profile.return_value = {"llm_preferences": {"server_compaction": False},
                                     "context_management": {"threshold_ratio": 0.6}}
        get_agent_config.cache_clear()
        try:
            config = get_agent_config()
            assert config.server_compaction is False
            assert config.context_threshold_ratio == 0.6
        finally:
            get_agent_config.cache_clear()

    @pytest.mark.parametrize("ratio", [0, 1, -0.1, float("nan"), float("inf")])
    def test_invalid_threshold_rejected(self, ratio):
        with pytest.raises(ValueError):
            AgentConfig(context_threshold_ratio=ratio)
