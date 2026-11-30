"""Round 5D: synthetic registrations, in-memory tokens, no real auth or grants."""

import asyncio
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
import importlib
import json
from threading import Event, Thread
from types import SimpleNamespace

import pytest

from src.auth_drivers import chatgpt_oauth_login as login
from src.auth_drivers import chatgpt_official_transport as official
from src.auth_drivers import chatgpt_sign_in as signin
from src.auth_drivers.article_review_chatgpt import ChatGPTReviewTransport
from src.auth_drivers.chatgpt_registration import PLAN_SCOPE
from src.auth_drivers.token_store import StoredTokenRecord
from src.sa.article_review_route import _oauth_revision
from tests.test_sa_article_review_route import private_config
from tests.test_sa_article_review_trial_entry import (
    build_stage, execute, fake_openai, runner, setup_trial, validate_stage,
)


def refresh_api():
    name = "tools.dev.sa_review_trial.refresh"
    assert importlib.util.find_spec(name), "missing scoped official refresh guard"
    return importlib.import_module(name)


class Tokens:
    def __init__(self, *, expired=True):
        self.record = StoredTokenRecord(access_token="synthetic-access-before",
            refresh_token="synthetic-refresh-before", plan_type="pro",
            expires_at="2000-01-01T00:00:00Z" if expired else "2099-01-01T00:00:00Z",
            metadata=dict(protocol="siwc_v1", client_id="synthetic-client",
                subject="synthetic-subject", issuer="https://auth.openai.com",
                host_id="synthetic-host", scopes=[PLAN_SCOPE], id_token="synthetic-id-before"))
        self.saves = []
        self.deletes = []
        self.before_save = lambda: None

    def load(self, **kwargs):
        return deepcopy(self.record)

    def save(self, *, record, **kwargs):
        self.before_save()
        self.saves.append(kwargs)
        self.record = deepcopy(record)

    def delete(self, **kwargs):
        self.deletes.append(kwargs)
        self.record = None


def renewed(record):
    return replace(record, access_token="synthetic-access-after",
        refresh_token="synthetic-refresh-after", expires_at="2099-01-01T00:00:00Z",
        metadata={**record.metadata, "id_token": "synthetic-id-after"})


@pytest.fixture(autouse=True)
def offline_auth(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("real auth or ambient store accessed")

    from src.auth_drivers import token_store, subscription_structured_output as facade
    monkeypatch.setattr(token_store, "get_token_store", forbidden)
    monkeypatch.setattr(facade, "get_token_store", forbidden)
    monkeypatch.setattr(login, "_refresh_token_grant", forbidden)
    monkeypatch.setattr(signin.OfficialOAuthClient, "_request", forbidden)
    monkeypatch.setattr(official, "official_client", forbidden)
    observations = SimpleNamespace(record_refresh_attempt=lambda **kw: None,
        record_refresh_success=lambda **kw: None, record_refresh_error=lambda **kw: None)
    monkeypatch.setattr(login, "_runtime_observation_store", lambda: observations)

    class OAuth:
        def refresh(self, record, *, now):
            return renewed(record)

    monkeypatch.setattr(signin, "OfficialOAuthClient", OAuth)


def official_trial(tmp_path, *, expired=True):
    tokens = Tokens(expired=expired)

    def pin(rows):
        for row in rows:
            pair = row["receipt"]["pairing"]
            if pair["adapter"] == "chatgpt":
                pair["auth_revision"] = _oauth_revision(pair["credential_id"], "chatgpt_oauth", tokens.record)

    mod, _, auth, ledger, contexts, _ = setup_trial(tmp_path, pin)
    contexts["P5"]["token_store"] = tokens
    return mod, auth, ledger, contexts, tokens


def chatgpt_client(*, action=None, stage="dossier", model="gpt-6-luna"):
    from tests.test_sa_article_review_chatgpt import FakeClient
    _, api_client = fake_openai(model, stage)
    client = FakeClient(api_client.reply)
    client.action = action
    return ChatGPTReviewTransport(transport=client), client


def authorized_runner(ledger, contexts):
    return runner(ledger, contexts, row="P5", official_refresh_credential_id="local:1")


def report_row(mod, auth, ledger, row="P5"):
    attempts = ledger.read()["grants"][auth.id]["attempts"]
    return next(r for r in mod.matrix_report(auth, attempts) if r["row_id"] == row)


@pytest.mark.parametrize("operation", ["save", "delete", "settings"])
def test_default_runner_stops_and_closes_on_writes(tmp_path, operation):
    _, auth, ledger, contexts, tokens = official_trial(tmp_path)
    with runner(ledger, contexts, row="P5") as run:
        with pytest.raises(BaseException, match="trial_.*_forbidden"):
            if operation == "settings":
                run.credential_store.update("local:1", alias="not-permitted")
            elif operation == "save":
                run.token_store.save(provider="openai", auth_mode="chatgpt_oauth",
                    credential_id="local:1", record=renewed(tokens.record))
            else:
                run.token_store.delete(provider="openai", auth_mode="chatgpt_oauth", credential_id="local:1")
        assert ledger.read()["grants"][auth.id]["status"] == "closed"
        with pytest.raises(ValueError, match="trial_closed"):
            execute(run, row="P5", transport=chatgpt_client()[0])
    assert not tokens.saves and not tokens.deletes
    assert contexts["P5"]["credential_store"].get("local:1").alias == "synthetic"


@pytest.mark.parametrize("after", ["success", "failure", "cancel"])
def test_official_refresh_persists_even_when_model_stage_fails_or_is_cancelled(tmp_path, after):
    mod, auth, ledger, contexts, tokens = official_trial(tmp_path)

    async def action():
        # The refresh evidence must be durable before any model response exists.
        row = report_row(mod, auth, ledger)
        assert row["token_refreshed"] is True and row["token_refreshed_at"] == 3.0
        if after == "failure":
            raise RuntimeError("synthetic failure text must not enter refresh evidence")
        if after == "cancel":
            raise asyncio.CancelledError()
        return client.reply

    transport, client = chatgpt_client(action=action)
    with authorized_runner(ledger, contexts) as run:
        if after == "cancel":
            with pytest.raises(asyncio.CancelledError):
                execute(run, row="P5", transport=transport)
        else:
            evidence = execute(run, row="P5", transport=transport)
            assert (evidence is not None) == (after == "success")
    reloaded = type(ledger).open(ledger.root)
    row = report_row(mod, auth, reloaded)
    assert row["token_refreshed"] is True
    assert row["token_refreshed_at"] == row["token_refresh_attempted_at"] == 3.0
    assert row["token_refresh_uncertain"] is False
    assert len(tokens.saves) == len(client.calls) == 1
    for other in mod.matrix_report(auth, reloaded.read()["grants"][auth.id]["attempts"]):
        if other["row_id"] != "P5":
            assert other["token_refreshed"] is False and other["token_refreshed_at"] is None
    persisted = (ledger.root / "state.json").read_text()
    for secret in ("synthetic-access-before", "synthetic-refresh-before", "synthetic-id-before",
                   "synthetic-access-after", "synthetic-refresh-after", "synthetic-id-after"):
        assert secret not in persisted


def test_fresh_registration_does_not_claim_refresh(tmp_path):
    mod, auth, ledger, contexts, tokens = official_trial(tmp_path, expired=False)
    with authorized_runner(ledger, contexts) as run:
        assert execute(run, row="P5", transport=chatgpt_client()[0]) is not None
    row = report_row(mod, auth, ledger)
    assert row["token_refreshed"] is False and row["token_refreshed_at"] is None
    assert row["token_refresh_attempted_at"] is None and row["token_refresh_uncertain"] is False
    assert not tokens.saves


@pytest.mark.parametrize("attack", ["direct", "official_outside_review", "signed_out", "other_id", "delete"])
def test_only_bound_official_review_save_is_allowed(tmp_path, monkeypatch, attack):
    api = refresh_api()
    _, auth, ledger, contexts, tokens = official_trial(tmp_path)
    original = official.refresh_review_registration

    def adversarial(binding, *, admission):
        store = binding.token_store
        if attack == "official_outside_review":
            return signin.refresh_official_locked(credential_id=binding.credential_id,
                record=tokens.record, token_store=store, observation_store=login._runtime_observation_store(),
                now=datetime.now(timezone.utc))
        if attack == "signed_out":
            return original(binding, admission=admission)
        if attack == "delete":
            store.delete(provider="openai", auth_mode="chatgpt_oauth", credential_id="local:1")
        else:
            store.save(provider="openai", auth_mode="chatgpt_oauth",
                credential_id="local:2" if attack == "other_id" else "local:1", record=renewed(tokens.record))

    if attack == "signed_out":
        def invalid(self, record, *, now):
            raise login.ChatGPTOAuthLoginError("synthetic invalid grant", error_code="invalid_grant")
        monkeypatch.setattr(signin.OfficialOAuthClient, "refresh", invalid)
    else:
        monkeypatch.setattr(official, "refresh_review_registration", adversarial)
    transport, client = chatgpt_client()
    with authorized_runner(ledger, contexts) as run:
        with pytest.raises(api.TrialGuardViolation):
            execute(run, row="P5", transport=transport)
        assert ledger.read()["grants"][auth.id]["status"] == "closed"
    assert not tokens.saves and not tokens.deletes and not client.calls


@pytest.mark.parametrize("field", ["subject", "client_id", "host_id", "scopes", "plan_type", "stored_identity"])
def test_registration_change_during_refresh_closes_before_save(tmp_path, monkeypatch, field):
    api = refresh_api()
    _, auth, ledger, contexts, tokens = official_trial(tmp_path)

    def change(self, record, *, now):
        result = renewed(record)
        if field == "stored_identity":
            tokens.record.metadata["subject"] = "other-subject"
        elif field == "plan_type":
            result = replace(result, plan_type="other-plan")
        else:
            result.metadata[field] = [] if field == "scopes" else "other-identity"
        return result

    monkeypatch.setattr(signin.OfficialOAuthClient, "refresh", change)
    transport, client = chatgpt_client()
    with authorized_runner(ledger, contexts) as run:
        with pytest.raises(api.TrialGuardViolation):
            execute(run, row="P5", transport=transport)
        assert ledger.read()["grants"][auth.id]["status"] == "closed"
    assert not tokens.saves and not client.calls


def test_refresh_save_failure_is_uncertain_and_terminal(tmp_path):
    api = refresh_api()
    mod, auth, ledger, contexts, tokens = official_trial(tmp_path)

    def fail():
        pending = report_row(mod, auth, ledger)
        assert pending["token_refresh_uncertain"] is True
        assert pending["token_refresh_attempted_at"] == 3.0
        raise OSError("synthetic-secret-storage-error")

    tokens.before_save = fail
    with authorized_runner(ledger, contexts) as run:
        with pytest.raises(api.TrialGuardViolation, match="trial_token_save_failed"):
            execute(run, row="P5", transport=chatgpt_client()[0])
        assert ledger.read()["grants"][auth.id]["status"] == "closed"
    row = report_row(mod, auth, ledger)
    assert row["token_refreshed"] is False and row["token_refreshed_at"] is None
    assert row["token_refresh_uncertain"] is True and row["token_refresh_attempted_at"] == 3.0
    assert "synthetic-secret-storage-error" not in (ledger.root / "state.json").read_text()


def test_escaped_store_is_not_armed_after_stage_returns(tmp_path, monkeypatch):
    api = refresh_api()
    _, auth, ledger, contexts, tokens = official_trial(tmp_path)
    original = official.refresh_review_registration
    captured = []

    def capture(binding, *, admission):
        captured.append((binding, admission))
        return original(binding, admission=admission)

    monkeypatch.setattr(official, "refresh_review_registration", capture)
    with authorized_runner(ledger, contexts) as run:
        assert execute(run, row="P5", transport=chatgpt_client()[0]) is not None
        binding, _ = captured[0]
        tokens.record.expires_at = "2000-01-01T00:00:00Z"
        with pytest.raises(api.TrialGuardViolation):
            original(binding, admission=lambda **kw: None)
        assert ledger.read()["grants"][auth.id]["status"] == "closed"
    assert len(tokens.saves) == 1


def test_preflight_is_metadata_only_and_does_not_refresh_or_issue(tmp_path):
    api = refresh_api()
    tokens = Tokens()
    original = deepcopy(tokens.record)
    report = api.official_refresh_preflight(tokens.record, now=datetime(2026, 10, 25, tzinfo=timezone.utc))
    assert report == dict(status="refresh_required", refresh_eligible=True)
    assert tokens.record == original and not tokens.saves
    assert not list(tmp_path.iterdir())
    assert "synthetic-" not in json.dumps(report)


@pytest.mark.parametrize("fault", ["missing", "legacy", "permission", "refresh_token", "expiry"])
def test_preflight_rejects_unconfirmed_or_nonrenewable_registration(fault):
    api = refresh_api()
    record = Tokens().record
    if fault == "missing":
        record = None
    elif fault == "legacy":
        record.metadata = {}
    elif fault == "permission":
        record.metadata["scopes"] = []
    elif fault == "refresh_token":
        record.refresh_token = None
    else:
        record.expires_at = None
    report = api.official_refresh_preflight(record, now=datetime(2026, 10, 25, tzinfo=timezone.utc))
    assert report == dict(status="unavailable", refresh_eligible=False)


@pytest.mark.parametrize("bound", [None, "local:2"])
def test_official_refresh_requires_explicit_matching_registration(tmp_path, monkeypatch, bound):
    api = refresh_api()
    _, auth, ledger, contexts, tokens = official_trial(tmp_path)
    refreshes = []

    def refresh(self, record, *, now):
        refreshes.append(True)
        return renewed(record)

    monkeypatch.setattr(signin.OfficialOAuthClient, "refresh", refresh)
    transport, client = chatgpt_client()
    with runner(ledger, contexts, row="P5", official_refresh_credential_id=bound) as run:
        with pytest.raises(api.TrialGuardViolation):
            execute(run, row="P5", transport=transport)
        assert ledger.read()["grants"][auth.id]["status"] == "closed"
    assert not refreshes and not tokens.saves and not client.calls


def test_same_session_concurrency_and_late_refresh_after_cancellation_are_denied(tmp_path, monkeypatch):
    api = refresh_api()
    _, auth, ledger, contexts, tokens = official_trial(tmp_path)
    entered, release, finished = Event(), Event(), Event()
    failures = []
    original = official.refresh_review_registration

    def wait(self, record, *, now):
        entered.set()
        assert release.wait(10), "synthetic worker was not released"
        return renewed(record)

    def capture(binding, *, admission):
        try:
            return original(binding, admission=admission)
        except api.TrialGuardViolation as exc:
            failures.append(str(exc))
            raise
        finally:
            finished.set()

    monkeypatch.setattr(signin.OfficialOAuthClient, "refresh", wait)
    monkeypatch.setattr(official, "refresh_review_registration", capture)
    transport, client = chatgpt_client()

    async def exercise(run):
        task = asyncio.create_task(run.run_stage("P5", "A", inputs={"stage": "dossier"},
            build=build_stage, validate=validate_stage, transport=transport))
        try:
            assert await asyncio.to_thread(entered.wait, 10)
            with pytest.raises(ValueError, match="trial_concurrent_execution"):
                await run.run_stage("P6", "A", inputs={"stage": "dossier"},
                    build=build_stage, validate=validate_stage, transport=chatgpt_client(model="gpt-6.1-sol")[0])
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert ledger.read()["grants"][auth.id]["status"] == "closed"
        finally:
            release.set()
            await asyncio.to_thread(finished.wait, 10)
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    with authorized_runner(ledger, contexts) as run:
        asyncio.run(exercise(run))
    assert failures and not tokens.saves and not client.calls
    assert set(ledger.read()["grants"][auth.id]["attempts"]) == {"P5/A"}


@pytest.mark.parametrize("failure", ["temporary", "observation", "missing_token"])
def test_refresh_failure_without_save_closes_grant_even_when_caller_continues(tmp_path, monkeypatch, failure):
    mod, auth, ledger, contexts, tokens = official_trial(tmp_path)

    def fail(*args, **kwargs):
        raise login.ChatGPTOAuthLoginError("synthetic-private-error", error_code="transport_error")

    if failure == "temporary":
        monkeypatch.setattr(signin.OfficialOAuthClient, "refresh", fail)
    elif failure == "observation":
        monkeypatch.setattr(login._runtime_observation_store(), "record_refresh_attempt", fail)
    else:
        tokens.record.refresh_token = None
    transport, client = chatgpt_client()
    with authorized_runner(ledger, contexts) as run:
        assert execute(run, row="P5", transport=transport) is None
        grant = ledger.read()["grants"][auth.id]
        assert grant["status"] == "closed" and grant["reason"] == "official_refresh_failed"
        with pytest.raises(ValueError, match="trial_closed"):
            execute(run, row="P6", transport=chatgpt_client(model="gpt-6.1-sol")[0])
    assert not tokens.saves and not client.calls
    assert report_row(mod, auth, ledger)["token_refreshed"] is False
    assert "synthetic-private-error" not in (ledger.root / "state.json").read_text()


@pytest.mark.parametrize("operation", ["save", "delete", "settings"])
def test_write_after_successful_refresh_is_terminal_even_when_swallowed(tmp_path, monkeypatch, operation):
    api = refresh_api()
    mod, auth, ledger, contexts, tokens = official_trial(tmp_path)
    original = official.refresh_review_registration
    captured = []

    def capture(binding, *, admission):
        captured.append(binding.token_store)
        return original(binding, admission=admission)

    monkeypatch.setattr(official, "refresh_review_registration", capture)

    async def action():
        with pytest.raises(api.TrialGuardViolation):
            if operation == "save":
                captured[0].save(provider="openai", auth_mode="chatgpt_oauth",
                    credential_id="local:1", record=renewed(tokens.record))
            elif operation == "delete":
                captured[0].delete(provider="openai", auth_mode="chatgpt_oauth", credential_id="local:1")
            else:
                run.block_settings_write()
        assert ledger.read()["grants"][auth.id]["status"] == "closed"
        return client.reply

    transport, client = chatgpt_client(action=action)
    with authorized_runner(ledger, contexts) as run:
        with pytest.raises(api.TrialGuardViolation):
            execute(run, row="P5", transport=transport)
    assert len(tokens.saves) == 1 and not tokens.deletes
    assert report_row(mod, auth, ledger)["token_refreshed"] is True


def test_timeout_revokes_worker_and_closes_grant_before_late_save(tmp_path, monkeypatch):
    api = refresh_api()
    mod, auth, ledger, contexts, tokens = official_trial(tmp_path)
    entered, release, finished = Event(), Event(), Event()
    failures = []
    original = official.refresh_review_registration
    resolve = mod.resolve_pair

    def bounded(*args, **kwargs):
        return resolve(*args, **kwargs).model_copy(update={"timeout_s": 2.0})

    def wait(self, record, *, now):
        entered.set()
        assert release.wait(10)
        return renewed(record)

    def capture(binding, *, admission):
        try:
            return original(binding, admission=admission)
        except api.TrialGuardViolation as exc:
            failures.append(str(exc))
            raise
        finally:
            finished.set()

    monkeypatch.setattr(mod, "resolve_pair", bounded)
    monkeypatch.setattr(signin.OfficialOAuthClient, "refresh", wait)
    monkeypatch.setattr(official, "refresh_review_registration", capture)
    transport, client = chatgpt_client()
    with authorized_runner(ledger, contexts) as run:
        try:
            assert execute(run, row="P5", transport=transport) is None
            assert entered.is_set()
            assert ledger.read()["grants"][auth.id]["status"] == "closed"
        finally:
            release.set()
            assert finished.wait(10)
    assert failures and not tokens.saves and not client.calls


def test_missing_save_confirmation_survives_reopen_without_claiming_success(tmp_path, monkeypatch):
    api = refresh_api()
    mod, auth, ledger, contexts, tokens = official_trial(tmp_path)

    def lost_confirmation(*args, **kwargs):
        raise OSError("synthetic ledger interruption")

    monkeypatch.setattr(ledger, "refresh_save_finished", lost_confirmation)
    with authorized_runner(ledger, contexts) as run:
        with pytest.raises(api.TrialGuardViolation, match="trial_token_save_failed"):
            execute(run, row="P5", transport=chatgpt_client()[0])
    reloaded = type(ledger).open(ledger.root)
    assert len(tokens.saves) == 1
    assert reloaded.read()["grants"][auth.id]["attempts"]["P5/A"]["token_refresh"]["status"] == "save_started"
    row = report_row(mod, auth, reloaded)
    assert row["token_refreshed"] is False and row["token_refreshed_at"] is None
    assert row["token_refresh_uncertain"] is True and row["token_refresh_attempted_at"] == 3.0
    with pytest.raises(ValueError, match="trial_closed"):
        with authorized_runner(reloaded, contexts):
            pytest.fail("uncertain save reopened authorization")


def test_write_violation_stays_terminal_if_first_close_cannot_be_persisted(tmp_path, monkeypatch):
    api = refresh_api()
    _, _, auth, ledger, contexts, _ = setup_trial(tmp_path)
    transport, client = fake_openai()
    write = ledger._write

    def fail_close(state):
        if state["grants"][auth.id]["status"] == "closed":
            raise OSError("synthetic ledger unavailable")
        write(state)

    with runner(ledger, contexts) as run:
        monkeypatch.setattr(ledger, "_write", fail_close)
        with pytest.raises(OSError, match="synthetic ledger unavailable"):
            run.token_store.delete(provider="openai", auth_mode="chatgpt_oauth", credential_id="local:1")
        monkeypatch.setattr(ledger, "_write", write)
        with pytest.raises(ValueError, match="^trial_closed$"):
            execute(run, transport=transport)
        assert not client.calls
    assert ledger.read()["grants"][auth.id]["status"] == "closed"
    assert not client.calls


@pytest.mark.parametrize("backend_fails", [False, True])
def test_cancel_closes_promptly_while_entered_store_save_is_blocked(tmp_path, monkeypatch, backend_fails):
    mod, auth, ledger, contexts, tokens = official_trial(tmp_path)
    entered, release, finished = Event(), Event(), Event()
    cancelled, heartbeat = Event(), Event()
    rescued = []
    original = official.refresh_review_registration

    def block_store():
        entered.set()
        assert release.wait(10), "synthetic backend was not released"
        if backend_fails:
            raise OSError("synthetic backend failure")

    def capture(binding, *, admission):
        try:
            return original(binding, admission=admission)
        finally:
            finished.set()

    # A timer on the event loop cannot rescue the old lock-induced deadlock.
    def watchdog():
        if not cancelled.wait(3):
            rescued.append(True)
            release.set()

    tokens.before_save = block_store
    monkeypatch.setattr(official, "refresh_review_registration", capture)
    transport, client = chatgpt_client()

    async def exercise(run):
        task = asyncio.create_task(run.run_stage("P5", "A", inputs={"stage": "dossier"},
            build=build_stage, validate=validate_stage, transport=transport))
        rescue = None
        try:
            assert await asyncio.to_thread(entered.wait, 10)
            rescue = Thread(target=watchdog)
            rescue.start()
            task.cancel()
            asyncio.get_running_loop().call_soon(heartbeat.set)
            with pytest.raises(asyncio.CancelledError):
                await task
            cancelled.set()
            assert heartbeat.is_set() and not rescued and not release.is_set()
            assert ledger.read()["grants"][auth.id]["status"] == "closed"
            row = report_row(mod, auth, ledger)
            assert row["token_refreshed"] is False and row["token_refreshed_at"] is None
            assert row["token_refresh_uncertain"] is True and row["token_refresh_attempted_at"] == 3.0
            with pytest.raises(ValueError, match="trial_closed"):
                await run.run_stage("P6", "A", inputs={"stage": "dossier"},
                    build=build_stage, validate=validate_stage, transport=chatgpt_client(model="gpt-6.1-sol")[0])
        finally:
            cancelled.set()
            release.set()
            assert await asyncio.to_thread(finished.wait, 10)
            if rescue is not None:
                rescue.join(timeout=5)
                assert not rescue.is_alive()
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    with authorized_runner(ledger, contexts) as run:
        asyncio.run(exercise(run))
    row = report_row(mod, auth, ledger)
    assert row["token_refreshed"] is (not backend_fails)
    assert row["token_refreshed_at"] == (None if backend_fails else 3.0)
    assert row["token_refresh_uncertain"] is backend_fails
    assert ledger.read()["grants"][auth.id]["status"] == "closed"
    assert not client.calls and len(tokens.saves) == (0 if backend_fails else 1)
