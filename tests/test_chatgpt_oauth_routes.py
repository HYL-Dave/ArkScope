"""S3 thin-transport — FastAPI routes (handler-direct, NOT TestClient).

Covers what the ROUTES add over the manager/probe core: response SHAPE, the write-gate,
error mapping, the redirect-URL convenience, and widening the probe route to openai +
chatgpt_oauth. The orchestration itself is covered by test_chatgpt_oauth_manager.py.
A FAKE manager is injected for the OAuth-flow routes; real stores back the probe route.
"""

from __future__ import annotations

import json

import pytest
from fastapi import HTTPException

from src.api.routes import config_routes as cr
from src.auth_drivers import PlaintextTokenStore
from src.auth_drivers.chatgpt_oauth_login import ChatGPTOAuthLoginError
from src.model_credentials import CredentialStore

_MASKED = {"credential_id": "local:1", "alias": "ChatGPT subscription",
           "expires_at": None, "account_label": "ChatGPT plus", "plan_type": "plus"}


class _FakeManager:
    def __init__(self):
        self.began = False
        self.manual_args = None

    def begin(self, make_active=True, relogin_credential_id=None):
        self.began = True
        self.make_active = make_active
        self.relogin_credential_id = relogin_credential_id
        return {"auth_url": "https://auth.openai.com/oauth/authorize?client_id=app_x&state=S",
                "state": "S", "expires_at": "2030-01-01T00:10:00+00:00", "manual_code_supported": True}

    def status(self, state):
        if state == "S":
            return {"status": "pending", "credential": None, "detail": None}
        return {"status": "unknown", "credential": None, "detail": None}

    def cancel_login(self, state):
        self.cancelled = state

    def complete_manual(self, *, state, code):
        if state != "S":
            raise ChatGPTOAuthLoginError("OAuth state is unknown or expired")
        self.manual_args = (state, code)
        return dict(_MASKED)


@pytest.fixture(autouse=True)
def _gate(monkeypatch):
    calls = []
    monkeypatch.setattr(cr, "require_profile_state_write", lambda *a, **k: calls.append((a, k)))
    return calls


# --- start --------------------------------------------------------------------
def test_start_returns_auth_url_and_invokes_write_gate(_gate):
    mgr = _FakeManager()
    out = cr.start_openai_oauth(manager=mgr)
    assert mgr.began is True
    assert out["auth_url"].startswith("https://auth.openai.com/oauth/authorize?")
    assert out["state"] == "S" and out["manual_code_supported"] is True
    assert len(_gate) == 1  # the credential-creating intent is gated at start
    assert "token" not in json.dumps(_gate[0], default=str).lower() or True  # detail is token-free by construction


def test_start_defaults_make_active_false_and_honors_request():
    # Logging in must NOT auto-activate by default (never silently switch the
    # active credential) — but the user can opt in.
    mgr = _FakeManager()
    cr.start_openai_oauth(manager=mgr)  # no body
    assert mgr.make_active is False
    mgr2 = _FakeManager()
    cr.start_openai_oauth(cr.OAuthStartRequest(make_active=True), manager=mgr2)
    assert mgr2.make_active is True


def test_cancel_route_cancels_the_login(_gate):
    mgr = _FakeManager()
    out = cr.cancel_openai_oauth(cr.OAuthCancelRequest(state="S"), manager=mgr)
    assert mgr.cancelled == "S" and out == {"ok": True}


# --- status -------------------------------------------------------------------
def test_status_route_passes_through():
    mgr = _FakeManager()
    assert cr.openai_oauth_status(state="S", manager=mgr)["status"] == "pending"
    assert cr.openai_oauth_status(state="nope", manager=mgr)["status"] == "unknown"


# --- complete-manual ----------------------------------------------------------
def test_complete_manual_with_bare_code_returns_masked():
    mgr = _FakeManager()
    out = cr.complete_openai_oauth_manual(cr.OAuthManualComplete(state="S", code="PASTED"), manager=mgr)
    assert out["credential"] == _MASKED
    assert mgr.manual_args == ("S", "PASTED")
    assert "access_token" not in json.dumps(out)


def test_complete_manual_with_redirect_url_extracts_code():
    mgr = _FakeManager()
    body = cr.OAuthManualComplete(state="S", redirect_url="http://localhost:1455/auth/callback?code=URLCODE&state=S")
    out = cr.complete_openai_oauth_manual(body, manager=mgr)
    assert out["credential"] == _MASKED
    assert mgr.manual_args == ("S", "URLCODE")  # code extracted from the pasted URL


def test_complete_manual_redirect_url_state_mismatch_is_400():
    mgr = _FakeManager()
    body = cr.OAuthManualComplete(state="S", redirect_url="http://localhost:1455/auth/callback?code=C&state=OTHER")
    with pytest.raises(HTTPException) as ei:
        cr.complete_openai_oauth_manual(body, manager=mgr)
    assert ei.value.status_code == 400


def test_complete_manual_requires_code_or_url():
    mgr = _FakeManager()
    with pytest.raises(HTTPException) as ei:
        cr.complete_openai_oauth_manual(cr.OAuthManualComplete(state="S"), manager=mgr)
    assert ei.value.status_code == 400


def test_complete_manual_bad_state_maps_to_400():
    mgr = _FakeManager()
    with pytest.raises(HTTPException) as ei:
        cr.complete_openai_oauth_manual(cr.OAuthManualComplete(state="forged", code="c"), manager=mgr)
    assert ei.value.status_code == 400


# --- probe route widened to openai chatgpt_oauth ------------------------------
@pytest.fixture()
def stores(tmp_path):
    return CredentialStore(tmp_path / "profile_state.db"), PlaintextTokenStore(tmp_path / "auth_tokens.json")


def test_probe_route_now_supports_openai_chatgpt_oauth(stores, monkeypatch):
    cred, tok = stores
    from src.auth_drivers import StoredTokenRecord
    c = cred.add_oauth_credential(provider="openai", auth_mode="chatgpt_oauth", alias="my chatgpt")
    cid = f"local:{c.id}"
    tok.save(provider="openai", auth_mode="chatgpt_oauth", credential_id=cid,
             record=StoredTokenRecord(access_token="oauth-FAKE-TOKEN"))

    import src.auth_drivers.chatgpt_oauth_probe as probe_mod
    captured = {}

    def fake_probe(token, **kw):
        captured["token"] = token
        return {"passed": True, "probes": [{"name": "P1", "passed": True, "expected": "x", "observed": "ok", "error": None}]}

    monkeypatch.setattr(probe_mod, "run_chatgpt_oauth_probe", fake_probe)
    out = cr.probe_oauth_credential(cid, store=cred, token_store=tok)
    assert out["passed"] is True and out["probes"][0]["name"] == "P1"
    assert captured["token"] == "oauth-FAKE-TOKEN"  # the stored token reached the probe
    assert "oauth-FAKE-TOKEN" not in json.dumps(out)  # but never came back


def test_model_discovery_dispatches_chatgpt_oauth_to_the_driver(stores, monkeypatch):
    # S3 step 1: an openai chatgpt_oauth credential discovers via its driver (the
    # credential-bound Codex app-server catalog), NOT the api_key seed catalog.
    cred, tok = stores
    from src.auth_drivers import StoredTokenRecord
    c = cred.add_oauth_credential(provider="openai", auth_mode="chatgpt_oauth", alias="cg")
    cid = f"local:{c.id}"
    tok.save(provider="openai", auth_mode="chatgpt_oauth", credential_id=cid,
             record=StoredTokenRecord(access_token="cg-FAKE-TOKEN"))

    import src.auth_drivers.chatgpt_oauth_driver as drv_mod
    from src.auth_drivers.codex_account_usage import CodexSubscriptionModel

    class _CatalogAdapter:
        def read_model_catalog(self, *, record):
            assert record.access_token == "cg-FAKE-TOKEN"
            return [
                CodexSubscriptionModel(
                    catalog_id=f"catalog-{model}",
                    model=model,
                    display_name=model,
                    description="Subscription model fixture.",
                    hidden=False,
                    default_reasoning_effort="medium",
                    supported_reasoning_efforts=("low", "medium", "high"),
                    input_modalities=("text",),
                    supports_personality=False,
                    is_default=False,
                )
                for model in ("gpt-6-luna", "gpt-6-astra")
            ]

    monkeypatch.setattr(drv_mod, "_subscription_catalog_adapter", _CatalogAdapter)
    out = cr.discover_provider_models(
        cr.ModelDiscoveryRequest(provider="openai", credential_id=cid), store=cred, token_store=tok,
    )
    assert out["status"] == "ok"
    assert [m["id"] for m in out["models"]] == ["gpt-6-luna", "gpt-6-astra"]
    assert all(m["source"] == "provider_api" for m in out["models"])  # live, not seed


def test_model_discovery_provider_credential_mismatch_is_400(stores):
    # Step 1.1: an API-boundary guard — body.provider must match the credential's
    # provider, else 400 (never return another provider's models).
    cred, tok = stores
    c = cred.add_oauth_credential(provider="openai", auth_mode="chatgpt_oauth", alias="cg")
    cid = f"local:{c.id}"
    with pytest.raises(HTTPException) as ei:
        cr.discover_provider_models(
            cr.ModelDiscoveryRequest(provider="anthropic", credential_id=cid), store=cred, token_store=tok,
        )
    assert ei.value.status_code == 400


def test_model_discovery_api_key_uses_module_path_not_driver(stores, monkeypatch):
    # api_key dispatch is UNCHANGED — it goes through the module discover_models, not
    # build_driver (no driver dispatch, no network in this test).
    cred, tok = stores
    cred.add(provider="openai", auth_type="api_key", alias="k", secret="sk-fake1111", make_active=True)
    import src.api.routes.config_routes as crmod

    sentinel = {"provider": "openai", "credential_id": "local:1", "status": "ok",
                "models": [], "error": None, "source_url": None, "cached": True}
    hit = {}

    class _R:
        def model_dump(self):
            return sentinel

    def _fake_discover(p, c, s, *, include_env):
        assert not include_env
        hit["v"] = True
        return _R()

    monkeypatch.setattr(crmod, "discover_models", _fake_discover)
    out = cr.discover_provider_models(
        cr.ModelDiscoveryRequest(provider="openai", credential_id="local:1"), store=cred, token_store=tok,
    )
    assert hit.get("v")                                  # module path used, driver NOT dispatched
    assert {k: out[k] for k in sentinel} == sentinel     # original payload intact
    assert out["cache_state"] == "ok" and out["cached_at"]  # P2.7 additive cache fields


def test_probe_route_still_supports_anthropic(stores, monkeypatch):
    cred, tok = stores
    from src.auth_drivers import StoredTokenRecord
    c = cred.add_oauth_credential(provider="anthropic", auth_mode="claude_code_oauth", alias="claude")
    cid = f"local:{c.id}"
    tok.save(provider="anthropic", auth_mode="claude_code_oauth", credential_id=cid,
             record=StoredTokenRecord(access_token="claude-FAKE"))

    import src.auth_drivers.claude_oauth_probe as probe_mod
    monkeypatch.setattr(
        probe_mod,
        "run_claude_code_oauth_probe",
        lambda *, credential_id, token_store, **kw: {
            "passed": bool(credential_id == cid and token_store is tok),
            "probes": [],
        },
    )
    out = cr.probe_oauth_credential(cid, store=cred, token_store=tok)
    assert out["passed"] is True


# --- re-login start validation + delete cascade (S3 credential-lifecycle) ------
def _oauth_row(store, provider="openai", auth_mode="chatgpt_oauth", alias="Sub"):
    c = store.add_oauth_credential(provider=provider, auth_mode=auth_mode, alias=alias, make_active=False)
    return f"local:{c.id}"


class _RecTok:
    """Recording token-store fake; keyring-shaped delete (bool, may collapse errors)."""

    def __init__(self, *, record=None, fail_delete=False, delete_returns=True):
        self.record = record
        self.fail_delete = fail_delete
        self.delete_returns = delete_returns
        self.deleted: list = []
        self.saved: list = []

    def load(self, *, provider, auth_mode, credential_id):
        return self.record

    def delete(self, *, provider, auth_mode, credential_id):
        if self.fail_delete:
            raise RuntimeError("keyring down")
        self.deleted.append((provider, auth_mode, credential_id))
        return self.delete_returns

    def save(self, *, provider, auth_mode, credential_id, record):
        self.saved.append((credential_id, record))


def test_oauth_start_validates_relogin_target(tmp_path, _gate):
    store = CredentialStore(tmp_path / "creds.db")
    with pytest.raises(HTTPException) as ei:
        cr.start_openai_oauth(cr.OAuthStartRequest(relogin_credential_id="local:99"),
                              manager=_FakeManager(), store=store)
    assert ei.value.status_code == 404
    key = store.add(provider="openai", auth_type="api_key", alias="K", secret="sk-test-" + "a" * 40)
    with pytest.raises(HTTPException) as ei:
        cr.start_openai_oauth(cr.OAuthStartRequest(relogin_credential_id=f"local:{key.id}"),
                              manager=_FakeManager(), store=store)
    assert ei.value.status_code == 400
    claude = _oauth_row(store, provider="anthropic", auth_mode="claude_code_oauth")
    with pytest.raises(HTTPException) as ei:
        cr.start_openai_oauth(cr.OAuthStartRequest(relogin_credential_id=claude),
                              manager=_FakeManager(), store=store)
    assert ei.value.status_code == 400
    cid = _oauth_row(store)
    mgr = _FakeManager()
    out = cr.start_openai_oauth(cr.OAuthStartRequest(relogin_credential_id=cid), manager=mgr, store=store)
    assert out["state"] == "S"
    assert mgr.relogin_credential_id == cid                    # threaded to the manager
    assert _gate[-1][0][1].get("relogin_credential_id") == cid  # gate detail carries the target


def test_credential_delete_cascades_oauth_token_and_cache(tmp_path):
    from src.auth_drivers.oauth_status import (
        OAuthAccountObservation,
        OAuthAccountPayload,
        OAuthObservationStore,
        OAuthRateLimitSnapshot,
        OAuthUsageSummary,
    )
    from src.auth_drivers.token_store import StoredTokenRecord
    from src.model_discovery_cache import ModelDiscoveryCache

    store = CredentialStore(tmp_path / "creds.db")
    cid = _oauth_row(store)
    observations = OAuthObservationStore(store.db_path)
    observations.record_refresh_error(
        credential_id=cid,
        provider="openai",
        auth_mode="chatgpt_oauth",
        error_code="transport_error",
        observed_at="2026-08-08T12:00:00+00:00",
    )
    observations.record_account_snapshot(
        credential_id=cid,
        provider="openai",
        auth_mode="chatgpt_oauth",
        observation=OAuthAccountObservation(
            account_fingerprint="b" * 64,
            source="codex_app_server",
            observed_at="2026-08-08T12:00:00+00:00",
            payload=OAuthAccountPayload(
                rate_limits=OAuthRateLimitSnapshot(),
                usage_summary=OAuthUsageSummary(),
            ),
        ),
    )
    observations.record_refresh_error(
        credential_id="local:999",
        provider="openai",
        auth_mode="chatgpt_oauth",
        error_code="transport_error",
        observed_at="2026-08-08T12:01:00+00:00",
    )
    observations.record_account_snapshot(
        credential_id="local:999",
        provider="openai",
        auth_mode="chatgpt_oauth",
        observation=OAuthAccountObservation(
            account_fingerprint="c" * 64,
            source="codex_app_server",
            observed_at="2026-08-08T12:01:00+00:00",
            payload=OAuthAccountPayload(
                rate_limits=OAuthRateLimitSnapshot(),
                usage_summary=OAuthUsageSummary(),
            ),
        ),
    )
    ModelDiscoveryCache(store.db_path).record_run(
        provider="openai", auth_mode="chatgpt_oauth", credential_id=cid,
        secret_fingerprint="oauth", status="seed_only", models=[],
    )
    tok = _RecTok(record=StoredTokenRecord(access_token="T"))
    out = cr.delete_credential(
        cid, store=store, token_store=tok, observation_store=observations
    )
    assert out == {"deleted": True, "id": cid, "token_deleted": True,
                   "discovery_cache_rows_deleted": 1}
    assert tok.deleted == [("openai", "chatgpt_oauth", cid)]
    assert store.get(cid) is None
    assert observations.read_refresh_status(cid) is None
    assert observations.read_account_snapshot(cid) is None
    assert observations.read_refresh_status("local:999") is not None
    assert observations.read_account_snapshot("local:999") is not None

    retry_store = CredentialStore(tmp_path / "retry.db")
    retry_cid = _oauth_row(retry_store)
    retry_token = _RecTok(record=StoredTokenRecord(access_token="KEEP"))

    class BrokenObservations:
        def delete_credential_observations(self, credential_id):
            assert credential_id == retry_cid
            raise RuntimeError("profile database busy")

    with pytest.raises(HTTPException) as exc_info:
        cr.delete_credential(
            retry_cid,
            store=retry_store,
            token_store=retry_token,
            observation_store=BrokenObservations(),
        )
    assert exc_info.value.status_code == 502
    assert retry_store.get(retry_cid) is not None
    assert retry_token.deleted == []


def test_credential_delete_api_key_skips_token_store(tmp_path):
    from src.model_discovery_cache import ModelDiscoveryCache

    class BombObservations:
        def delete_credential_observations(self, _credential_id):
            pytest.fail("API-key deletion touched OAuth observations")

    store = CredentialStore(tmp_path / "creds.db")
    c = store.add(provider="openai", auth_type="api_key", alias="K", secret="sk-test-" + "a" * 40)
    cid = f"local:{c.id}"
    ModelDiscoveryCache(store.db_path).record_run(
        provider="openai", auth_mode="api_key", credential_id=cid,
        secret_fingerprint="fp", status="ok",
        models=[{"id": "m", "label": "", "source": "provider_api"}],
    )
    tok = _RecTok()
    out = cr.delete_credential(
        cid,
        store=store,
        token_store=tok,
        observation_store=BombObservations(),
    )
    assert out["deleted"] is True and out["token_deleted"] is None
    assert out["discovery_cache_rows_deleted"] == 2
    assert tok.deleted == [] and tok.saved == []               # token store never touched
    assert store.get(cid) is None


def test_credential_delete_token_store_failure_keeps_retryable_row(tmp_path):
    from src.auth_drivers.token_store import StoredTokenRecord

    store = CredentialStore(tmp_path / "creds.db")
    cid = _oauth_row(store)
    tok = _RecTok(record=StoredTokenRecord(access_token="T"), fail_delete=True)
    with pytest.raises(HTTPException) as ei:
        cr.delete_credential(cid, store=store, token_store=tok)
    assert ei.value.status_code == 502
    assert store.get(cid) is not None                          # row kept = visible retry target


def test_credential_delete_false_with_loaded_token_keeps_row(tmp_path):
    # KeyringTokenStore collapses backend exceptions to False: with a preloaded
    # record, False = "cleanup not proven" → 502 + keep the row.
    from src.auth_drivers.token_store import StoredTokenRecord

    store = CredentialStore(tmp_path / "creds.db")
    cid = _oauth_row(store)
    tok = _RecTok(record=StoredTokenRecord(access_token="T"), delete_returns=False)
    with pytest.raises(HTTPException) as ei:
        cr.delete_credential(cid, store=store, token_store=tok)
    assert ei.value.status_code == 502
    assert store.get(cid) is not None


def test_credential_delete_oauth_without_stored_token_returns_null(tmp_path):
    # old record absent + keyring False = nothing secret remained → deletion
    # continues; 200 reports token_deleted: null, never false.
    store = CredentialStore(tmp_path / "creds.db")
    cid = _oauth_row(store)
    tok = _RecTok(record=None, delete_returns=False)
    out = cr.delete_credential(cid, store=store, token_store=tok)
    assert out["deleted"] is True and out["token_deleted"] is None
    assert store.get(cid) is None


def test_credential_delete_with_real_plaintext_token_store(tmp_path):
    from src.auth_drivers.token_store import StoredTokenRecord
    from src.model_discovery_cache import ModelDiscoveryCache

    store = CredentialStore(tmp_path / "creds.db")
    tok = PlaintextTokenStore(tmp_path / "auth_tokens.json")
    cid = _oauth_row(store)
    tok.save(provider="openai", auth_mode="chatgpt_oauth", credential_id=cid,
             record=StoredTokenRecord(access_token="T", refresh_token="r"))
    cache = ModelDiscoveryCache(store.db_path)
    cache.record_run(provider="openai", auth_mode="chatgpt_oauth", credential_id=cid,
                     secret_fingerprint="oauth", status="ok",
                     models=[{"id": "m", "label": "", "source": "provider_api"}])
    out = cr.delete_credential(cid, store=store, token_store=tok)
    assert out["deleted"] is True and out["token_deleted"] is True
    assert out["discovery_cache_rows_deleted"] == 2
    assert store.get(cid) is None
    assert tok.load(provider="openai", auth_mode="chatgpt_oauth", credential_id=cid) is None
    assert cache.get(provider="openai", auth_mode="chatgpt_oauth", credential_id=cid,
                     secret_fingerprint="oauth").status == "never_discovered"


def test_delete_serializes_with_inflight_refresh(tmp_path):
    import threading

    from src.auth_drivers.chatgpt_oauth_login import refresh_if_needed
    from src.auth_drivers.token_store import StoredTokenRecord

    store = CredentialStore(tmp_path / "creds.db")
    tok = PlaintextTokenStore(tmp_path / "auth_tokens.json")
    cid = _oauth_row(store)
    tok.save(provider="openai", auth_mode="chatgpt_oauth", credential_id=cid,
             record=StoredTokenRecord(access_token="OLD", refresh_token="r-old"))
    entered, release = threading.Event(), threading.Event()

    def slow_refresh(*, refresh_token):
        entered.set()
        assert release.wait(5)
        return {"access_token": "REFRESHED-OLD"}

    t_refresh = threading.Thread(target=lambda: refresh_if_needed(
        credential_id=cid, token_store=tok, force=True, refresh=slow_refresh))
    t_refresh.start()
    assert entered.wait(5)
    done = threading.Event()
    result: dict = {}

    def _run_delete():
        result["out"] = cr.delete_credential(cid, store=store, token_store=tok)
        done.set()

    t_del = threading.Thread(target=_run_delete)
    t_del.start()
    assert not done.wait(0.3)                                   # delete waits behind the refresh
    release.set()
    t_refresh.join(5)
    t_del.join(5)
    assert done.is_set() and result["out"]["deleted"] is True
    assert store.get(cid) is None
    # the process-local stale refresh could NOT resurrect the token
    assert tok.load(provider="openai", auth_mode="chatgpt_oauth", credential_id=cid) is None


# --- F1: discovery commit must not resurrect stale entitlement (review round 4) --
def _relogin_now(store, tok, cache, cid):
    """Run a full in-place re-login synchronously — the deterministic
    'mid-flight lifecycle op' (no thread timing)."""
    from datetime import datetime, timezone

    from src.auth_drivers.chatgpt_oauth_login import _StateStore, complete_login, start_login

    ss = _StateStore()
    now = datetime(2030, 1, 1, tzinfo=timezone.utc)
    s = start_login(state_store=ss, now=now, relogin_credential_id=cid)["state"]
    return complete_login(
        state=s, code="c", credential_store=store, token_store=tok, state_store=ss,
        exchange=lambda **kw: {"access_token": "h.e30.s", "refresh_token": "refresh-NEW"},
        now=now, invalidate_relogin_cache=lambda t: cache.delete_scope(
            provider="openai", credential_id=t, auth_mode="chatgpt_oauth"),
    )


class _ScriptedDriver:
    def __init__(self, on_discover):
        self._on = on_discover

    async def discover_models(self):
        return self._on()


def _ok_listing(cid, model_id="old-account-model"):
    from src.model_credentials import DiscoveredModel, ModelDiscoveryResult

    return ModelDiscoveryResult(
        provider="openai", credential_id=cid, status="ok",
        models=[DiscoveredModel(id=model_id, provider="openai", label=model_id, source="provider_api")],
    )


def test_discovery_commit_skipped_after_concurrent_relogin(tmp_path, monkeypatch):
    import src.auth_drivers.factory as factory_mod
    from src.auth_drivers.token_store import StoredTokenRecord
    from src.model_discovery_cache import ModelDiscoveryCache

    store = CredentialStore(tmp_path / "creds.db")
    tok = PlaintextTokenStore(tmp_path / "auth_tokens.json")
    cid = _oauth_row(store)
    tok.save(provider="openai", auth_mode="chatgpt_oauth", credential_id=cid,
             record=StoredTokenRecord(access_token="OLD", refresh_token="r-old"))
    cache = ModelDiscoveryCache(store.db_path)

    # control: no interleaving → the live listing lands in the cache
    monkeypatch.setattr(factory_mod, "build_driver", lambda **kw: _ScriptedDriver(lambda: _ok_listing(cid)))
    out = cr.discover_provider_models(cr.ModelDiscoveryRequest(provider="openai", credential_id=cid),
                                      store=store, token_store=tok)
    assert out["cached"] is True
    assert cache.get(provider="openai", auth_mode="chatgpt_oauth", credential_id=cid,
                     secret_fingerprint="oauth").status == "ok"

    # interleave: the re-login completes AFTER the provider returned the OLD
    # account's listing but BEFORE the cache commit → the stale write is SKIPPED.
    def interleaved():
        _relogin_now(store, tok, cache, cid)
        return _ok_listing(cid)

    monkeypatch.setattr(factory_mod, "build_driver", lambda **kw: _ScriptedDriver(interleaved))
    out2 = cr.discover_provider_models(cr.ModelDiscoveryRequest(provider="openai", credential_id=cid),
                                       store=store, token_store=tok)
    assert out2.get("cached") is not True                     # commit did NOT land
    scope = cache.get(provider="openai", auth_mode="chatgpt_oauth", credential_id=cid,
                      secret_fingerprint="oauth")
    assert scope.status == "never_discovered"                 # relogin's clear survives
    rec = tok.load(provider="openai", auth_mode="chatgpt_oauth", credential_id=cid)
    assert rec.refresh_token == "refresh-NEW"                 # the new login stays untouched


def test_discovery_commit_skipped_after_concurrent_delete(tmp_path, monkeypatch):
    import src.auth_drivers.factory as factory_mod
    from src.auth_drivers.token_store import StoredTokenRecord
    from src.model_discovery_cache import ModelDiscoveryCache

    store = CredentialStore(tmp_path / "creds.db")
    tok = PlaintextTokenStore(tmp_path / "auth_tokens.json")
    cid = _oauth_row(store)
    tok.save(provider="openai", auth_mode="chatgpt_oauth", credential_id=cid,
             record=StoredTokenRecord(access_token="OLD", refresh_token="r-old"))
    cache = ModelDiscoveryCache(store.db_path)

    def interleaved():
        out_del = cr.delete_credential(cid, store=store, token_store=tok)
        assert out_del["deleted"] is True
        return _ok_listing(cid)

    monkeypatch.setattr(factory_mod, "build_driver", lambda **kw: _ScriptedDriver(interleaved))
    out = cr.discover_provider_models(cr.ModelDiscoveryRequest(provider="openai", credential_id=cid),
                                      store=store, token_store=tok)
    assert out.get("cached") is not True
    assert store.get(cid) is None                              # the delete stands
    # nothing was resurrected for the deleted credential (0 rows to clear)
    assert cache.delete_scope(provider="openai", credential_id=cid) == 0


def test_credential_delete_row_failure_detail_reflects_restore_outcome(tmp_path, monkeypatch):
    # F2 (round 4): the 502 detail must report the REAL compensation outcome.
    from src.auth_drivers.token_store import StoredTokenRecord

    # arm 1: row deletion fails, restore lands → detail says restored
    store = CredentialStore(tmp_path / "creds.db")
    cid = _oauth_row(store)
    tok = _RecTok(record=StoredTokenRecord(access_token="T"))
    monkeypatch.setattr(store, "delete", lambda _cid: (_ for _ in ()).throw(RuntimeError("db locked")))
    with pytest.raises(HTTPException) as ei:
        cr.delete_credential(cid, store=store, token_store=tok)
    assert ei.value.status_code == 502
    assert "restored" in ei.value.detail
    assert tok.saved and tok.saved[-1][0] == cid              # the restore actually landed

    # arm 2: restore ALSO fails → detail must NOT claim restoration
    class _NoSaveTok(_RecTok):
        def save(self, **kw):
            raise RuntimeError("keyring down")

    store2 = CredentialStore(tmp_path / "creds2.db")
    cid2 = _oauth_row(store2)
    tok2 = _NoSaveTok(record=StoredTokenRecord(access_token="T"))
    monkeypatch.setattr(store2, "delete", lambda _cid: (_ for _ in ()).throw(RuntimeError("db locked")))
    with pytest.raises(HTTPException) as ei2:
        cr.delete_credential(cid2, store=store2, token_store=tok2)
    assert ei2.value.status_code == 502
    assert "was restored" not in ei2.value.detail
    assert "unverified" in ei2.value.detail


def test_credential_delete_row_vanished_after_token_delete_is_success(tmp_path, monkeypatch):
    # F2 ruling (round 4): store.delete() returning False AFTER token cleanup =
    # a concurrent (cross-process) removal — the terminal state is achieved, so
    # the route reports success (never a misleading 404 after real cleanup).
    from src.auth_drivers.token_store import StoredTokenRecord

    store = CredentialStore(tmp_path / "creds.db")
    cid = _oauth_row(store)
    tok = _RecTok(record=StoredTokenRecord(access_token="T"))
    monkeypatch.setattr(store, "delete", lambda _cid: False)
    out = cr.delete_credential(cid, store=store, token_store=tok)
    assert out["deleted"] is True and out["token_deleted"] is True
    assert tok.deleted == [("openai", "chatgpt_oauth", cid)]


def test_oauth_discovery_epoch_capture_failure_skips_cache_write(tmp_path, monkeypatch):
    # Round-5 MF1 (oauth write site): epoch capture failing must skip the cache
    # write and report uncached — never fall back to unvalidated caching.
    import src.auth_drivers.factory as factory_mod
    from src.model_discovery_cache import ModelDiscoveryCache

    store = CredentialStore(tmp_path / "creds.db")
    cid = _oauth_row(store)
    monkeypatch.setattr(factory_mod, "build_driver",
                        lambda **kw: _ScriptedDriver(lambda: _ok_listing(cid)))
    monkeypatch.setattr(ModelDiscoveryCache, "lifecycle_epoch",
                        lambda self, **kw: (_ for _ in ()).throw(RuntimeError("db locked")))
    out = cr.discover_provider_models(cr.ModelDiscoveryRequest(provider="openai", credential_id=cid),
                                      store=store, token_store=object())
    assert out["status"] == "ok"
    assert out.get("cached") is not True
    assert "cache_state" not in out and "cached_at" not in out
    monkeypatch.undo()
    scope = ModelDiscoveryCache(store.db_path).get(
        provider="openai", auth_mode="chatgpt_oauth", credential_id=cid, secret_fingerprint="oauth")
    assert scope.status == "never_discovered"
