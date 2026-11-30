"""Current catalog, shared limits, account visibility and wire contracts."""

import pytest

from src.model_capabilities import (
    all_models, capability_for, client_compaction_admission_detail,
    default_picker_models, model_entitlement_admission_detail, model_execution_admission_detail,
)


OPENAI = {"gpt-6-luna", "gpt-6-astra", "gpt-6.1-sol", "gpt-6.1-terra", "gpt-6.2-astra", "gpt-6.2-sol"}
ANTHROPIC = {"claude-fable-5-2", "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"}


@pytest.mark.parametrize("provider,expected", [("openai", OPENAI), ("anthropic", ANTHROPIC)])
def test_current_catalog_is_the_picker_and_routing_seed(provider, expected):
    from src.model_routing import MODEL_CATALOG

    assert {c.id for c in all_models(provider)} == expected
    assert {c.id for c in default_picker_models(provider)} == expected
    assert {c.id for c in MODEL_CATALOG if c.provider == provider} == expected
    assert all(c.source_url and c.verified_at and c.task_route_status == "current" for c in all_models(provider))


@pytest.mark.parametrize("mid", sorted(OPENAI | ANTHROPIC))
def test_registry_and_agent_helpers_agree(mid):
    from src.agents.anthropic_agent.agent import _get_model_max_output, _supports_adaptive_thinking, _supports_compaction
    from src.agents.openai_agent.agent import _get_openai_max_output
    from src.agents.shared.context_manager import get_model_context_limit
    from src.agents.shared.subagent import _1M_GA_MODELS, _1M_BETA_MODELS
    from src.model_routing import MODEL_CATALOG

    cap = capability_for(mid)
    option = next(m for m in MODEL_CATALOG if m.id == mid)
    assert option.supports_structured_output == cap.supports_structured_output
    assert option.supports_tool_calling == cap.supports_tool_calling
    assert get_model_context_limit(mid) == cap.context_limit
    assert model_execution_admission_detail(mid) is None
    if mid in ANTHROPIC:
        assert _get_model_max_output(mid) == cap.max_output
        assert _supports_adaptive_thinking(mid) == cap.thinking_mode.startswith("adaptive")
        assert _supports_compaction(mid) == cap.supports_compaction
        assert (mid in _1M_GA_MODELS) == (cap.context_mode == "ga_1m")
        assert (mid in _1M_BETA_MODELS) == (cap.context_mode == "beta_1m")
    else:
        assert _get_openai_max_output(mid) == cap.max_output


@pytest.mark.parametrize("mid", ["gpt-6.2-astra", "gpt-6.2-sol"])
def test_new_openai_models_have_documented_limits_without_entitlement_or_compaction_receipts(mid):
    cap = capability_for(mid)
    assert (cap.context_limit, cap.max_output) == (1_050_000, 128_000)
    assert cap.effort_options == ("low", "medium", "high", "xhigh", "max")
    assert cap.supports_structured_output and cap.supports_tool_calling
    assert not cap.supports_compaction and not cap.subscription_compaction_auth_modes
    for mode in ("api_key", "api_key_pool", "chatgpt_oauth"):
        for status, discovered, expected in [
            ("never_discovered", set(), "model_entitlement_unverified"),
            ("ok", {"gpt-6-astra"}, "model_not_visible"),
            ("ok", {mid.upper()}, "model_not_visible"),
            ("ok", {mid}, None),
        ]:
            detail = model_entitlement_admission_detail(mid, auth_mode=mode, discovery_status=status,
                                                       discovered_model_ids=discovered)
            assert (detail and detail["code"]) == expected


@pytest.mark.parametrize("model", ["gpt-fixture-unlisted", "GPT-6-LUNA", "gpt-6-luna-2026-11-12", "claude-opus-5-5-unknown"])
def test_only_registered_ids_can_start_work(model):
    from src.model_capabilities import model_auth_admission_detail, registered_model_for
    from src.model_routing import task_route_admission_detail

    assert registered_model_for(model) is None
    detail = {"code": "model_not_in_registry", "field": "model"}
    assert model_execution_admission_detail(model, task="ai_research") == detail
    assert model_auth_admission_detail(model, "api_key") == detail
    assert task_route_admission_detail("openai", model, "high", task="card_translation") == detail


def test_current_efforts_keep_native_none_out_of_fixed_routes():
    from src.model_routing import EFFORT_OPTIONS, selectable_effort_ids_for_model

    assert [o.id for o in EFFORT_OPTIONS["openai"]] == ["default", "none", "low", "medium", "high", "xhigh", "max"]
    assert [o.id for o in EFFORT_OPTIONS["anthropic"]] == ["default", "low", "medium", "high", "xhigh", "max"]
    assert "none" in capability_for("gpt-6.1-terra").effort_options
    assert "none" not in selectable_effort_ids_for_model("openai", "gpt-6.1-terra")


def test_client_history_rewriting_does_not_follow_server_compaction():
    for mid in ANTHROPIC:
        assert capability_for(mid).supports_compaction is True
        assert client_compaction_admission_detail(mid, True)["code"] == "model_client_compaction_incompatible"
        assert client_compaction_admission_detail(mid, False) is None


def test_single_source_no_local_fact_tables():
    from src.agents.anthropic_agent import agent as anth
    assert set(anth._COMPACTION_MODELS) == {c.id for c in all_models("anthropic") if c.supports_compaction}
    assert set(anth._ADAPTIVE_THINKING_MODELS) == {c.id for c in all_models("anthropic") if c.thinking_mode.startswith("adaptive")}
