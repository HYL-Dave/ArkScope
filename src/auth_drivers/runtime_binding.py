"""In-memory execution auth. Never put a binding in durable or public records."""

from __future__ import annotations

import os
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

from src.auth_drivers.probe_harness import redact
from src.model_credentials import CredentialStore
from src.agents.shared.output_boundary import OutputBoundaryError, OutputGuard, current_output_guard


class RuntimeAuthUnavailable(ValueError):
    """Bounded failure: selected auth cannot be replaced with current Settings."""


class NoActiveCredential(RuntimeAuthUnavailable):
    """The provider has no active App credential; no request was dispatched."""

    def __init__(self):
        super().__init__("missing_active_credential")


def pinned_auth_headers(provider: str, secret: str) -> dict[str, Any]:
    """Pin the selected API key or OAuth bearer, never ambient auth headers."""
    if provider == "openai":
        from openai import omit

        auth_headers = {"Authorization": f"Bearer {secret}", "X-Api-Key": omit}
    elif provider == "anthropic":
        from anthropic import omit

        auth_headers = {"Authorization": f"Bearer {secret}", "X-Api-Key": omit}
    else:
        raise RuntimeAuthUnavailable("runtime_auth_unavailable")
    # SDKs merge ambient headers case-sensitively before building HTTP headers.
    # Override every spelling, including the other provider's auth channel.
    by_name = {name.lower(): value for name, value in auth_headers.items()}
    headers = {}
    for line in os.environ.get(f"{provider.upper()}_CUSTOM_HEADERS", "").splitlines():
        name, separator, _ = line.partition(":")
        name = name.strip()
        # OpenAI removes all ambient Authorization spellings when explicitly
        # pinned; adding them back would produce duplicate wire headers.
        if name.lower() == "authorization":
            if provider == "anthropic" and name != "Authorization":
                headers[name] = omit
            continue
        if separator and name.lower() in by_name:
            headers[name] = by_name[name.lower()]
    headers.update(auth_headers)
    return headers


def api_key_client_options(provider: str, api_key: str) -> dict[str, Any]:
    """Ephemeral SDK options: pin API-key auth and its standard destination."""
    headers = pinned_auth_headers(provider, api_key)
    base_url = "https://api.openai.com/v1" if provider == "openai" else "https://api.anthropic.com"
    return {"api_key": api_key, "base_url": base_url, "default_headers": headers}


@dataclass(frozen=True)
class RuntimeAuthBinding:
    provider: str
    source: str
    auth_mode: str
    credential_id: str | None = None
    _api_key: str | None = field(default=None, repr=False)
    token_store: Any = field(default=None, repr=False, compare=False)

    def __reduce_ex__(self, protocol):
        raise TypeError("runtime auth bindings cannot be persisted")

    def credential(self):
        """Detached OAuth driver metadata, never an API-key resolver input."""
        if self.auth_mode not in ("chatgpt_oauth", "claude_code_oauth"):
            raise RuntimeAuthUnavailable("runtime_auth_mode_unsupported")
        return SimpleNamespace(
            id=int(self.credential_id.removeprefix("local:")) if self.credential_id else None,
            provider=self.provider, auth_type=self.auth_mode, secret=None,
        )

    def api_client(self, *, asynchronous: bool = False):
        """Per-execution SDK client with pinned API-key auth and destination."""
        if self.auth_mode != "api_key" or not self._api_key:
            raise RuntimeAuthUnavailable("runtime_auth_unavailable")
        if self.provider == "openai":
            from openai import AsyncOpenAI, OpenAI

            client = AsyncOpenAI if asynchronous else OpenAI
        else:
            from src.auth_drivers.anthropic_client import create_anthropic_client

            client = lambda **options: create_anthropic_client(asynchronous=asynchronous, **options)
        try:
            return client(**api_key_client_options(self.provider, self._api_key))
        except Exception as exc:
            raise RuntimeAuthUnavailable(sanitize_runtime_error(exc, binding=self)) from None


_CURRENT: ContextVar[RuntimeAuthBinding | None] = ContextVar("runtime_auth", default=None)


def register_output_api_key(client) -> None:
    """Remember only the already-selected client's concrete key, never resolve auth."""
    guard = current_output_guard()
    key = getattr(client, "api_key", None)
    if guard is not None and type(key) is str:
        guard.add_secret(key)


def sanitize_runtime_error(
    value: Any, *, binding: RuntimeAuthBinding | None = None, api_key: str | None = None,
) -> str:
    """Redact before truncating or emitting; never re-resolve a credential.

    Pass the captured binding after activation exits (not the restored parent).
    A direct probe/client can instead supply its already-selected API key.
    """
    binding = binding if binding is not None else _CURRENT.get()
    try:
        detail = value if isinstance(value, str) else str(value) if value is not None else ""
    except Exception:
        return "unavailable error detail"
    guard = current_output_guard() or OutputGuard()
    try:
        for secret in (binding._api_key if binding is not None else None, api_key):
            if type(secret) is str and secret:
                guard.add_secret(secret)
        detail = guard.prose(detail)
    except OutputBoundaryError as exc:
        return exc.code
    return redact(detail)[:500]


def current_runtime_auth(provider: str) -> RuntimeAuthBinding | None:
    binding = _CURRENT.get()
    if binding is not None and binding.provider != provider:
        raise RuntimeAuthUnavailable("runtime_auth_binding_mismatch")
    return binding


@contextmanager
def activate_runtime_auth(binding: RuntimeAuthBinding):
    """Activate across client construction AND async iteration; resets on exit."""
    if not isinstance(binding, RuntimeAuthBinding):
        raise RuntimeAuthUnavailable("runtime_auth_binding_missing")
    guard = current_output_guard()
    if guard is not None and binding.auth_mode == "api_key":
        guard.add_secret(binding._api_key)
    token = _CURRENT.set(binding)
    try:
        yield binding
    finally:
        _CURRENT.reset(token)


def capture_runtime_auth(provider: str, *, store=None, token_store=None) -> RuntimeAuthBinding:
    """Capture the active credential row before scheduling; never select an ambient key.

    API keys are snapshotted. OAuth keeps the original credential ID and its
    controlled token store, allowing that credential's normal locked refresh.
    This helper does not read OAuth tokens or refresh/contact a provider.
    """
    existing = current_runtime_auth(provider)
    if existing is not None:
        if existing.source in {"env_fallback", "review_env_selection"}:
            raise NoActiveCredential()
        return existing
    if provider not in ("openai", "anthropic"):
        raise RuntimeAuthUnavailable("runtime_auth_unavailable")
    try:
        store = store if store is not None else CredentialStore()
        active = next((c for c in store.list(provider) if c.active), None)
        if active is None:
            raise NoActiveCredential()
        if active.provider != provider:
            raise RuntimeAuthUnavailable("runtime_auth_unavailable")
        cid = f"local:{active.id}"
        if active.auth_type == "api_key" and active.secret:
            return RuntimeAuthBinding(provider, "db_api_key", "api_key", cid, active.secret)
        oauth = "chatgpt_oauth" if provider == "openai" else "claude_code_oauth"
        if active.auth_type == oauth:
            if token_store is None:
                from src.auth_drivers.token_store import get_token_store

                token_store = get_token_store()
            return RuntimeAuthBinding(provider, "oauth_driver_unwired", oauth, cid, token_store=token_store)
    except RuntimeAuthUnavailable:
        raise
    except Exception:
        raise RuntimeAuthUnavailable("runtime_auth_unavailable") from None
    raise RuntimeAuthUnavailable("runtime_auth_unavailable")


def capture_child_runtime_auth(provider: str, *, store=None, token_store=None) -> RuntimeAuthBinding:
    """Explicit delegation boundary; same-provider children inherit parent auth.

    Only intentional cross-provider children capture another selection. The
    parent's context is restored even if capture fails; normal lookup is strict.
    """
    parent = _CURRENT.get()
    if parent is None or parent.provider == provider:
        return capture_runtime_auth(provider, store=store, token_store=token_store)
    token = _CURRENT.set(None)
    try:
        return capture_runtime_auth(provider, store=store, token_store=token_store)
    finally:
        _CURRENT.reset(token)
