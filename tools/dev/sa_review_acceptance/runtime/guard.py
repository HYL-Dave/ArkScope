"""Acceptance-only boundaries, including Python children started by the App."""

import os


def install():
    if not os.environ.get("SA_ACCEPTANCE_SESSION"):
        raise RuntimeError("acceptance_session_required")
    from ib_insync.client import Client
    async def no_broker(*args, **kwargs):
        raise RuntimeError("acceptance_ibkr_disabled")
    Client.connectAsync = no_broker
    from src.auth_drivers import runtime_binding
    original = runtime_binding.api_key_client_options
    if not getattr(original, "_acceptance_guard", False):
        def options(provider, *args, **kwargs):
            if provider == "openai":
                raise RuntimeError("acceptance_openai_api_key_disabled")
            return original(provider, *args, **kwargs)
        options._acceptance_guard = True
        runtime_binding.api_key_client_options = options
    if os.environ.get("SA_ACCEPTANCE_SYNTHETIC") == "1":
        from src.auth_drivers import token_store
        def no_tokens(*args, **kwargs):
            raise RuntimeError("acceptance_synthetic_token_access_forbidden")
        token_store._kr_get = token_store._kr_set = token_store._kr_delete = no_tokens
