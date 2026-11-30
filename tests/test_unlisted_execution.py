"""An unregistered saved ID is not authority to contact a provider."""

from pathlib import Path
import asyncio

import pytest
from fastapi import HTTPException

from src.model_routing import TaskRoute


MODEL = "gpt-fixture-unlisted"


def test_subscription_dispatch_refuses_unlisted_model_before_token_store_or_transport(monkeypatch):
    from src.auth_drivers import subscription_structured_output as output

    def forbidden(*args, **kwargs):
        pytest.fail("unregistered model reached credential or provider work")

    for name in ("get_token_store", "_openai_structured_output_async", "_claude_structured_output_async"):
        monkeypatch.setattr(output, name, forbidden)
    with pytest.raises(output.SubscriptionStructuredOutputError) as caught:
        output.run_subscription_structured_output(
            task="card_translation", provider="openai", auth_mode="chatgpt_oauth",
            credential_id="local:1", model=MODEL, system="Translate", user="Fixture",
            schema={"type": "object"}, output_name="emit_translation",
            output_description="Translation", effort="high", timeout_s=1,
        )
    assert caught.value.code == "model_not_in_registry"


@pytest.mark.parametrize("task", ["card_translation", "card_synthesis"])
def test_card_selection_refuses_unlisted_model_before_credential_capture(monkeypatch, task):
    from src import card_execution

    monkeypatch.setattr(
        card_execution, "capture_runtime_auth",
        lambda *args, **kwargs: pytest.fail("unregistered model reached credential capture"),
    )
    with pytest.raises(card_execution.CardExecutionAdmissionError) as caught:
        card_execution.capture_card_execution(task, TaskRoute(
            task=task, provider="openai", model=MODEL, effort="high", source="db",
        ))
    assert caught.value.detail == {"code": "model_not_in_registry", "field": "model"}


def test_route_save_rejects_unlisted_model_without_rewriting_existing_selection(tmp_path, monkeypatch):
    from src.api.routes import config_routes
    from src.model_credentials import CredentialStore
    from src.model_route_store import ModelRouteStore

    store = CredentialStore(tmp_path / "profile.db")
    routes = ModelRouteStore(store.db_path)
    previous = routes.set("card_translation", "openai", "gpt-fixture-unlisted-17", "high")
    monkeypatch.setattr(
        config_routes, "resolve_active_credential",
        lambda *args, **kwargs: pytest.fail("registry rejection requires no credential lookup"),
    )
    with pytest.raises(HTTPException) as caught:
        config_routes.update_model_routes(
            config_routes.ModelRoutesUpdate(routes={"card_translation": config_routes.RouteUpdate(
                provider="openai", model=MODEL, effort="high",
            )}), store=store,
        )
    assert caught.value.status_code == 400
    assert caught.value.detail["code"] == "model_not_in_registry"
    assert routes.get("card_translation") == previous


def test_translation_adapter_removed_but_live_web_contract_retained():
    root = Path(__file__).resolve().parents[1]
    assert not (root / "src/auth_drivers/codex_translation_adapter.py").exists()
    from src.auth_drivers import lifecycle_web_codex
    from src.auth_drivers.codex_event_contract import CodexEventError, _validate_event_identity

    with pytest.raises(CodexEventError) as caught:
        _validate_event_identity(
            {"threadId": "another-thread", "turnId": "turn"},
            thread_id="owned-thread", turn_id="turn",
        )
    assert caught.value.code == "protocol_incompatible"
    assert lifecycle_web_codex._validate_event_identity is _validate_event_identity


def test_openai_agent_refuses_unknown_model_even_with_no_reasoning(monkeypatch):
    from src.agents.openai_agent.agent import _build_agent
    from src.auth_drivers import live_resolver

    monkeypatch.setattr(
        live_resolver, "live_openai_async_client",
        lambda: pytest.fail("unregistered model reached API client construction"),
    )
    with pytest.raises(ValueError) as caught:
        _build_agent(MODEL, [], reasoning_effort="none")
    assert caught.value.args == ({"code": "model_not_in_registry", "field": "model"},)


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_oauth_agent_refuses_unlisted_model_before_loading_tokens_or_starting_runtime(monkeypatch, provider):
    from src.agents.shared.events import EventType
    from src.auth_drivers.protocol import LLMRequest

    def forbidden(*args, **kwargs):
        pytest.fail("unregistered model reached token or runtime work")

    if provider == "openai":
        from src.auth_drivers.chatgpt_oauth_driver import OpenAIChatGPTOAuthDriver

        driver = object.__new__(OpenAIChatGPTOAuthDriver)
        driver._token_store = object()
        driver._credential_id = "local:1"
    else:
        from src.auth_drivers import claude_code_sdk_driver as module

        driver = object.__new__(module.AnthropicClaudeCodeSdkDriver)
        monkeypatch.setattr(module, "require_reviewed_claude_agent_runtime", forbidden)
    monkeypatch.setattr(driver, "_load_token", forbidden)

    async def collect():
        return [event async for event in driver.stream_llm(LLMRequest(model=MODEL))]

    events = asyncio.run(collect())
    assert len(events) == 1
    assert events[0].type == EventType.error
    assert events[0].data["code"] == "model_not_in_registry"


def test_task_canary_refuses_unlisted_model_before_credential_resolution(monkeypatch):
    from src import model_task_canary

    monkeypatch.setattr(
        model_task_canary, "resolve_active_credential",
        lambda *args, **kwargs: pytest.fail("unregistered canary reached credential resolution"),
    )
    result = asyncio.run(model_task_canary.dispatch_task_model_test(
        task="card_translation", provider="openai", model=MODEL, effort="high",
        store=object(), token_store=object(),
    ))
    assert result.status == "unsupported"
    assert result.error_code == "model_not_in_registry"
