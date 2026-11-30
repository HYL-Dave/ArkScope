"""Registered default and advanced tiers must agree with runtime capabilities."""

from __future__ import annotations

from src.agents.anthropic_agent.agent import (
    _get_model_max_output,
    _supports_adaptive_thinking,
    _supports_effort,
)
from src.agents.config import AgentConfig


def test_current_advanced_anthropic_model_supports_effort_and_adaptive_thinking():
    assert _get_model_max_output("claude-opus-5-5") == 128000
    assert _supports_adaptive_thinking("claude-opus-5-5") is True
    assert _supports_effort("claude-opus-5-5") is True


def test_default_model_tiers_option1():
    c = AgentConfig()
    assert c.anthropic_model == "claude-sonnet-5-5"
    assert c.anthropic_model_advanced == "claude-opus-5-5"
    assert c.openai_model == "gpt-6.1-terra"
    assert c.openai_model_advanced == "gpt-6.1-sol"
