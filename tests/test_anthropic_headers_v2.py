"""Actual target SDK, synthetic credentials and in-memory HTTP transport only."""

import asyncio

import anthropic
import httpx2
import pytest


def ambient(monkeypatch, suffix="first"):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "ambient-api")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "ambient-token")
    monkeypatch.setenv("ANTHROPIC_PROFILE", "must-not-load")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://wrong.invalid")
    monkeypatch.setenv("ANTHROPIC_CUSTOM_HEADERS", "\n".join([
        "aUtHoRiZaTiOn: Bearer ambient", "x-aPi-kEy: ambient",
        "ANTHROPIC-VERSION: 2023-06-01", f"X-Private-{suffix}: must-not-send",
    ]))


def wire_response(request):
    return httpx2.Response(200, json={
        "id": "msg_fixture", "type": "message", "role": "assistant",
        "model": "claude-opus-5-5", "content": [{"type": "text", "text": "OK"}],
        "stop_reason": "end_turn", "stop_sequence": None,
        "usage": {"input_tokens": 3, "output_tokens": 1},
    })


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("credential", ["api_key", "auth_token"])
@pytest.mark.parametrize("clone", [False, True, "middleware"])
def test_native_client_and_clone_keep_one_explicit_credential(monkeypatch, asynchronous, credential, clone):
    from src.auth_drivers.anthropic_client import (
        create_anthropic_client, copy_anthropic_client, with_anthropic_middleware,
    )

    ambient(monkeypatch)
    sent = []

    def reply(request):
        sent.append(request)
        return wire_response(request)

    http_type = httpx2.AsyncClient if asynchronous else httpx2.Client
    transport = http_type(transport=httpx2.MockTransport(reply), trust_env=False)
    client = create_anthropic_client(
        asynchronous=asynchronous, **{credential: "selected-synthetic"},
        http_client=transport, timeout=7, max_retries=0,
        default_headers={"anthropic-beta": "synthetic-beta"},
    )
    ambient(monkeypatch, "changed-after-construction")
    if clone == "middleware":
        async def async_passthrough(request, call_next):
            return await call_next(request)
        client = with_anthropic_middleware(client, async_passthrough if asynchronous
                                           else lambda request, call_next: call_next(request))
    elif clone:
        client = copy_anthropic_client(client, timeout=9, max_retries=0)
    kwargs = dict(model="claude-opus-5-5", max_tokens=8,
                  messages=[{"role": "user", "content": "OK"}])

    async def call():
        async with client:
            await client.messages.create(**kwargs)

    if asynchronous:
        asyncio.run(call())
    else:
        with client:
            client.messages.create(**kwargs)
    assert len(sent) == 1
    assert str(sent[0].url) == "https://api.anthropic.com/v1/messages"
    assert sent[0].headers.get_list("authorization") == ["Bearer selected-synthetic"]
    assert "x-api-key" not in sent[0].headers
    assert sent[0].headers.get_list("anthropic-version") == ["2026-10-21"]
    assert sent[0].headers["anthropic-beta"] == "synthetic-beta"
    assert not any(name.startswith("x-private") for name in sent[0].headers)
    assert client.max_retries == 0
    assert client.api_key == ("selected-synthetic" if credential == "api_key" else None)
    assert client.auth_token == ("selected-synthetic" if credential == "auth_token" else None)


@pytest.mark.parametrize("kwargs", [{}, {"api_key": ""}, {"api_key": "key", "auth_token": ""},
                                    {"api_key": "key", "profile": "other"},
                                    {"api_key": "key", "credentials": object()}])
def test_construction_never_resolves_implicit_or_multiple_credentials(monkeypatch, kwargs):
    from src.auth_drivers.anthropic_client import create_anthropic_client

    ambient(monkeypatch)
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: pytest.fail("invalid credential reached SDK"))
    with pytest.raises(ValueError, match="anthropic_credential_invalid"):
        create_anthropic_client(**kwargs)


def test_native_sdk_rejects_old_dual_credential_constructor():
    with pytest.raises(ValueError):
        anthropic.Anthropic(api_key="synthetic", auth_token="")


@pytest.mark.parametrize('destination', ['https://wrong.invalid', 'http://api.anthropic.com'])
def test_constructor_rejects_wrong_destination(destination):
    from src.auth_drivers.anthropic_client import create_anthropic_client
    with pytest.raises(ValueError, match='anthropic_destination_invalid'):
        create_anthropic_client(api_key='synthetic', base_url=destination)


def test_usage_factory_pins_bearer_and_destination(monkeypatch):
    from src.auth_drivers.anthropic_account_usage import _default_client_factory

    ambient(monkeypatch)
    with _default_client_factory("selected-subscription") as client:
        assert client.api_key is None and client.auth_token == "selected-subscription"
        assert str(client.base_url) == "https://api.anthropic.com"
        assert client.default_headers["Authorization"] == "Bearer selected-subscription"
        assert client.default_headers["anthropic-version"] == "2026-10-21"
        assert not any(key.lower().startswith("x-private") for key in client.default_headers)
        assert client.max_retries == 0


@pytest.mark.parametrize("asynchronous", [False, True])
def test_no_active_key_does_not_admit_profile_or_federation(monkeypatch, asynchronous):
    from src.auth_drivers import live_resolver
    from src.auth_drivers.runtime_binding import NoActiveCredential

    ambient(monkeypatch)
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    monkeypatch.setenv("ANTHROPIC_IDENTITY_TOKEN", "ambient-identity")

    class EmptyStore:
        def list(self, provider):
            return []

    factory = live_resolver.live_anthropic_async_client if asynchronous else live_resolver.live_anthropic_client
    with pytest.raises(NoActiveCredential, match="missing_active_credential"):
        factory(store=EmptyStore())
