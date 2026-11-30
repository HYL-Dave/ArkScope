"""Static, explicitly selected Anthropic SDK authority, including client copies."""

from typing import Any

API_VERSION = "2026-10-21"
BASE_URL = "https://api.anthropic.com"


def _headers(secret: str, supplied: dict) -> dict:
    headers = {name: value for name, value in supplied.items()
               if name.lower() not in {"authorization", "x-api-key", "anthropic-version"}}
    headers.update({"Authorization": f"Bearer {secret}", "anthropic-version": API_VERSION})
    return headers


def create_anthropic_client(*, asynchronous: bool = False, api_key=None, auth_token=None,
                            client_factory=None, **options):
    import anthropic

    credentials = [value for value in (api_key, auth_token) if value is not None]
    if (len(credentials) != 1 or type(credentials[0]) is not str or not credentials[0]
            or any(options.get(name) is not None for name in ("credentials", "config", "profile"))):
        raise ValueError("anthropic_credential_invalid")
    if str(options.pop("base_url", BASE_URL)).rstrip("/") != BASE_URL:
        raise ValueError("anthropic_destination_invalid")
    headers = _headers(credentials[0], dict(options.pop("default_headers", {}) or {}))
    options.update(base_url=BASE_URL, default_headers=headers, webhook_key="", open_telemetry=False)
    factory = client_factory or (anthropic.AsyncAnthropic if asynchronous else anthropic.Anthropic)
    client = factory(**({"api_key": api_key} if api_key is not None else {"auth_token": auth_token}), **options)
    # SDK construction merges ambient headers even with explicit credentials.
    # Only the caller's headers and pinned protocol/auth survive that merge.
    client._custom_headers = headers
    return client


def copy_anthropic_client(client: Any, *, timeout, max_retries: int):
    """Copy transport limits without re-admitting ambient headers or credentials."""
    headers = dict(client._custom_headers)
    copied = client.with_options(timeout=timeout, max_retries=max_retries)
    copied._custom_headers = headers
    return copied


def with_anthropic_middleware(client: Any, *middleware):
    """SDK middleware also copies the client and re-reads ambient headers."""
    headers = dict(client._custom_headers)
    copied = client.with_middleware(*middleware)
    copied._custom_headers = headers
    return copied
