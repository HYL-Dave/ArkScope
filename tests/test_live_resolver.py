"""Live auth must use the selected synthetic DB credential or fail before dispatch."""

from __future__ import annotations

import pytest
from anthropic import Anthropic
from openai import OpenAI

from src.auth_drivers.api_key_drivers import (
    AnthropicApiKeyDriver,
    MissingCredentialError,
    OpenAIApiKeyDriver,
)
from src.auth_drivers import live_resolver as lr
from src.model_credentials import CredentialStore
from src.auth_drivers.runtime_binding import NoActiveCredential


@pytest.fixture()
def store(tmp_path):
    return CredentialStore(tmp_path / "profile_state.db")


# --- driver client_sync() ----------------------------------------------------
def test_anthropic_driver_client_sync_is_sync_and_cached():
    d = AnthropicApiKeyDriver(api_key="sk-ant-fake123")
    c = d.client_sync()
    assert isinstance(c, Anthropic)  # SYNC client (not AsyncAnthropic)
    assert d.client_sync() is c  # cached


def test_openai_driver_client_sync_is_sync():
    assert isinstance(OpenAIApiKeyDriver(api_key="sk-fake123").client_sync(), OpenAI)


def test_client_sync_raises_without_key():
    with pytest.raises(MissingCredentialError):
        AnthropicApiKeyDriver(api_key=None).client_sync()


# --- resolve_live_auth -------------------------------------------------------
def test_resolve_active_db_api_key(store):
    store.add(provider="openai", auth_type="api_key", alias="primary", secret="sk-fake1111", make_active=True)
    res = lr.resolve_live_auth("openai", store=store)
    assert res.source == "db_api_key" and res.credential_id and res.note is None


def test_resolve_oauth_active_is_oauth_driver_unwired(store):
    store.add_oauth_credential(provider="anthropic", auth_mode="claude_code_oauth", alias="claude", make_active=True)
    res = lr.resolve_live_auth("anthropic", store=store)
    assert res.source == "oauth_driver_unwired"
    # anthropic note = direct-client fail-closed message (no false env fallback claim)
    assert res.note and "direct" in res.note.lower() and "paused" in res.note.lower()


def test_resolve_openai_oauth_note_says_fail_closed(store):
    # OpenAI chatgpt_oauth direct-client paths FAIL CLOSED (no silent env-key billing).
    # Its note is openai-specific + says paused, and must NOT claim an env fallback.
    store.add_oauth_credential(provider="openai", auth_mode="chatgpt_oauth", alias="cg", make_active=True)
    res = lr.resolve_live_auth("openai", store=store)
    assert res.source == "oauth_driver_unwired"
    assert res.note and "direct" in res.note.lower() and "paused" in res.note.lower()
    assert "env api key fallback" not in res.note.lower()  # the OLD (now false) claim is gone


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_resolve_no_active_login_is_explicit(store, monkeypatch, provider):
    monkeypatch.setenv(provider.upper() + "_API_KEY", "synthetic-ambient")
    with pytest.raises(NoActiveCredential, match="^missing_active_credential$"):
        lr.resolve_live_auth(provider, store=store)


# --- live_anthropic_client ---------------------------------------------------
def test_live_anthropic_client_uses_db_api_key(store):
    store.add(provider="anthropic", auth_type="api_key", alias="A", secret="sk-ant-fake1", make_active=True)
    assert isinstance(lr.live_anthropic_client(store=store), Anthropic)


def test_live_anthropic_client_oauth_fails_closed(store, monkeypatch):
    # Claude OAuth Research is wired, but this sync SDK-client accessor still cannot
    # use the subscription token. Do NOT silently bill the env API key — FAIL CLOSED
    # with an actionable message. (Env key present so OLD behavior would use it.)
    store.add_oauth_credential(provider="anthropic", auth_mode="claude_code_oauth", alias="claude", make_active=True)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-envfake")
    with pytest.raises(lr.SubscriptionDriverNotWiredError) as ei:
        lr.live_anthropic_client(store=store)
    msg = str(ei.value)
    assert "API key" in msg and "Settings" in msg  # names the actionable fix
    assert "sk-ant-envfake" not in msg  # never leak the env key




def test_live_openai_client_uses_db_api_key(store):
    store.add(provider="openai", auth_type="api_key", alias="p", secret="sk-fake1111", make_active=True)
    assert isinstance(lr.live_openai_client(store=store), OpenAI)


def test_live_openai_client_oauth_fails_closed(store, monkeypatch):
    # S3 step 0: the sync OpenAI client sites (card synthesis, code-gen) also fail
    # closed for an active chatgpt_oauth credential — no silent env-key billing.
    store.add_oauth_credential(provider="openai", auth_mode="chatgpt_oauth", alias="cg", make_active=True)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-envfake")  # present; must NOT be silently used
    with pytest.raises(lr.SubscriptionDriverNotWiredError) as ei:
        lr.live_openai_client(store=store)
    assert "API key" in str(ei.value) and "Settings" in str(ei.value)
    assert "sk-envfake" not in str(ei.value)


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
@pytest.mark.parametrize("asynchronous", [True, False])
def test_direct_resolver_without_login_never_constructs_a_client(store, monkeypatch, provider, asynchronous):
    monkeypatch.setenv(provider.upper() + "_API_KEY", "synthetic-ambient")
    monkeypatch.setattr("src.auth_drivers.runtime_binding.RuntimeAuthBinding.api_client",
                        lambda *a, **k: pytest.fail("constructed a client without an active login"))
    factory = getattr(lr, f"live_{provider}{'_async' if asynchronous else ''}_client")
    with pytest.raises(NoActiveCredential):
        factory(store=store)
