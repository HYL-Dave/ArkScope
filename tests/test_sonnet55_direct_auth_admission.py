"""Direct API consumers must not bypass model/auth or retirement admission."""

from unittest.mock import MagicMock, Mock

import pytest

from src.auth_drivers.runtime_binding import RuntimeAuthBinding
from src.card_execution import CardExecution, CardExecutionAdmissionError


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.parametrize("task", ["card_synthesis", "card_translation"])
@pytest.mark.parametrize("model,code", [
    ("claude-sonnet-5-5", "model_auth_unverified"),
    ("claude-fixture-unlisted-3", "model_not_in_registry"),
])
def test_public_fixed_tasks_reject_before_api_client_access(monkeypatch, task, model, code):
    from src import card_synthesis
    from src.auth_drivers import live_resolver
    from src.evidence_packet import EvidencePacket

    client = Mock(side_effect=AssertionError("API client access is forbidden"))
    monkeypatch.setattr(live_resolver, "live_anthropic_client", client)
    execution = CardExecution(task, "anthropic", model, "medium", RuntimeAuthBinding(
        "anthropic", "env", "api_key", _api_key="synthetic-admission-key",
    ))
    with pytest.raises(CardExecutionAdmissionError) as caught:
        if task == "card_translation":
            card_synthesis.translate_text("synthetic source", lang="en", model_timeout_s=1, execution=execution)
        else:
            packet = EvidencePacket(ticker="ARKTEST", generated_at="2026-10-02T00:00:00Z", items=[])
            card_synthesis.synthesize_card(packet, now_iso="2026-10-02T00:00:00Z", model_timeout_s=1, execution=execution)
    assert caught.value.detail == {"code": code, "field": "model"}
    client.assert_not_called()


@pytest.mark.anyio
@pytest.mark.parametrize("model,code", [
    ("claude-sonnet-5-5", "model_auth_unverified"),
    ("claude-fixture-unlisted-3", "model_not_in_registry"),
])
async def test_direct_delegation_rejects_before_api_client_access(monkeypatch, model, code):
    from src.agents.shared.subagent import SubagentConfig, _run_anthropic_subagent
    from src.auth_drivers import live_resolver

    client = Mock(side_effect=AssertionError("API client access is forbidden"))
    monkeypatch.setattr(live_resolver, "live_anthropic_async_client", client)
    config = SubagentConfig("synthetic", "admission", model, "synthetic only")
    with pytest.raises(ValueError) as caught:
        await _run_anthropic_subagent(config, "synthetic source", None)
    assert caught.value.args == ({"code": code, "field": "model"},)
    client.assert_not_called()


@pytest.mark.anyio
@pytest.mark.parametrize("model,code", [
    ("claude-sonnet-5-5", "model_auth_unverified"),
    ("claude-fixture-unlisted-3", "model_not_in_registry"),
])
async def test_direct_research_rejects_before_api_client_access(monkeypatch, model, code):
    from src.agents.anthropic_agent import agent
    from src.agents.config import AgentConfig
    from src.auth_drivers import live_resolver

    client = Mock(side_effect=AssertionError("API client access is forbidden"))
    monkeypatch.setattr(live_resolver, "live_anthropic_client", client)
    monkeypatch.setattr(agent, "get_agent_config", lambda: AgentConfig())
    with pytest.raises(ValueError) as caught:
        async for _event in agent.run_query_stream("synthetic", model=model, dal=object()):
            pytest.fail("unadmitted model yielded an event")
    assert caught.value.args == ({"code": code, "field": "model"},)
    client.assert_not_called()


@pytest.mark.parametrize("model,code", [
    ("claude-sonnet-5-5", "model_auth_unverified"),
    ("claude-fixture-unlisted-3", "model_not_in_registry"),
])
def test_summary_rejects_before_client_construction_or_injected_client_use(monkeypatch, model, code):
    from src.agents.shared.compressor.summary_callers import AnthropicSummaryCaller
    from src import model_capabilities

    client = Mock(side_effect=AssertionError("API client access is forbidden"))
    admission = Mock(wraps=model_capabilities.model_auth_admission_detail)
    monkeypatch.setattr(model_capabilities, "model_auth_admission_detail", admission)
    caller = AnthropicSummaryCaller(model=model)
    monkeypatch.setattr(caller, "_get_client", client)
    assert caller(system_prompt="synthetic only", user_prompt="synthetic source") is None
    if code == "model_auth_unverified":
        admission.assert_called_once_with(model, "api_key")
    else:
        admission.assert_not_called()
    client.assert_not_called()


def test_verified_subscription_fixed_task_remains_on_subscription_transport(monkeypatch):
    from types import SimpleNamespace
    from src import card_synthesis
    from src.auth_drivers import live_resolver, subscription_structured_output

    monkeypatch.setattr(live_resolver, "resolve_live_auth", lambda provider: SimpleNamespace(
        source="oauth_driver_unwired", credential_id="local:7",
    ))
    subscription = Mock(return_value={"translated_text": "synthetic"})
    api = Mock(side_effect=AssertionError("API fallback is forbidden"))
    monkeypatch.setattr(subscription_structured_output, "run_subscription_structured_output", subscription)
    monkeypatch.setattr(live_resolver, "live_anthropic_client", api)
    payload = card_synthesis._subscription_structured_output_if_active(
        task="card_translation", provider="anthropic", model="claude-sonnet-5-5",
        system="synthetic", user="synthetic", output_name="result",
        output_description="synthetic", schema={"type": "object"}, effort="medium", model_timeout_s=1,
    )
    assert payload == {"translated_text": "synthetic"}
    assert subscription.call_args.kwargs["auth_mode"] == "claude_code_oauth"
    assert subscription.call_args.kwargs["model"] == "claude-sonnet-5-5"
    subscription.assert_called_once()
    api.assert_not_called()


def test_previously_admitted_api_summary_still_dispatches_once():
    from types import SimpleNamespace
    from src.agents.shared.compressor.summary_callers import AnthropicSummaryCaller

    client = MagicMock(api_key="synthetic-admission-key")
    response = SimpleNamespace(content=[SimpleNamespace(text="Synthetic summary")])
    client.messages.stream.return_value.__enter__.return_value.get_final_message.return_value = response
    caller = AnthropicSummaryCaller(model="claude-opus-5-5", client=client)
    assert caller(system_prompt="synthetic", user_prompt="synthetic source") == "Synthetic summary"
    client.messages.stream.assert_called_once()
    assert client.messages.stream.call_args.kwargs["model"] == "claude-opus-5-5"
