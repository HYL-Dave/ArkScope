"""Resolve a live App client from the login selected for this provider."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

from src.model_credentials import CredentialStore
from src.auth_drivers import runtime_binding


class SubscriptionDriverNotWiredError(RuntimeError):
    """Raised when an OAuth/subscription credential is the ACTIVE one but its
    current direct-client call site cannot use it. We FAIL CLOSED rather than
    silently bill an unselected API key — picking an OAuth credential must never quietly
    meter an API key the user didn't intend to spend."""


_ANTHROPIC_OAUTH_FAILCLOSED_MSG = (
    "Claude OAuth (claude_code_oauth) is the active Anthropic credential. AI "
    "Research and structured card tasks have subscription adapters, but this direct Anthropic SDK "
    "client path cannot use that subscription token. The call is paused rather "
    "than silently billing an unselected API key — switch the active Anthropic credential "
    "to an API key in Settings for this feature."
)

_OPENAI_OAUTH_FAILCLOSED_MSG = (
    "ChatGPT OAuth (chatgpt_oauth) is the active OpenAI credential. AI Research and "
    "structured card tasks have ChatGPT backend adapters, but this direct OpenAI SDK client path cannot "
    "use that subscription token. The call is paused rather than silently billing "
    "an unselected API key — switch the active OpenAI credential to an API key in Settings "
    "for this feature."
)


@dataclass(frozen=True)
class LiveAuthResolution:
    provider: str
    source: str
    credential_id: Optional[str] = None
    note: Optional[str] = None


def _oauth_note(provider: str) -> str:
    return _OPENAI_OAUTH_FAILCLOSED_MSG if provider == "openai" else _ANTHROPIC_OAUTH_FAILCLOSED_MSG


def resolve_live_auth(provider: str, *, store: Optional[CredentialStore] = None) -> LiveAuthResolution:
    binding = runtime_binding.capture_runtime_auth(provider, store=store)
    note = None if binding.auth_mode == "api_key" else _oauth_note(provider)
    return LiveAuthResolution(provider, binding.source, binding.credential_id, note)


def _direct_client(provider, store, *, asynchronous=False):
    binding = runtime_binding.capture_runtime_auth(provider, store=store)
    if binding.auth_mode != "api_key":
        raise SubscriptionDriverNotWiredError(_oauth_note(provider))
    return binding.api_client(asynchronous=asynchronous)


def live_anthropic_client(*, store: Optional[CredentialStore] = None) -> Any:
    return _direct_client("anthropic", store)


def live_openai_client(*, store: Optional[CredentialStore] = None) -> Any:
    return _direct_client("openai", store)


def live_anthropic_async_client(*, store: Optional[CredentialStore] = None) -> Any:
    return _direct_client("anthropic", store, asynchronous=True)


def live_openai_async_client(*, store: Optional[CredentialStore] = None) -> Any:
    return _direct_client("openai", store, asynchronous=True)
