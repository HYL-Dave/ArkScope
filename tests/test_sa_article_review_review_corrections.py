"""Reviewer regressions on real owners and synthetic, offline transports."""

import asyncio
from contextlib import asynccontextmanager
import json
import sqlite3
import time

import pytest

from src.sa import article_review_executor as owner
from src.sa.article_review_admission import AccountAdmission, GovernorAdmissionBlocked
from src.sa.article_review_batches import load_batch_input, read_batch_policy
from src.sa.article_review_execution_state import ExecutionStateCapacityError, state_forecast
from src.sa.article_review_failures import ReviewFailure
from src.sa.article_review_reader import read_review
from tests.test_sa_article_review_admission import governor
from tests.test_sa_article_review_concurrency import distinct_dossier_buckets, fourth
from tests.test_sa_article_review_executor import setup, batch_case, private_config, policy
from tests.test_sa_article_review_safeguard_followup import service_for


MODEL_FAILURE = ReviewFailure(kind="http", http_status=404, provider_code="model_not_found")
AUTH_FAILURE = ReviewFailure(kind="http", http_status=401)


def admission(executor, bid):
    root = load_batch_input(executor.store, bid)
    return executor._governor(bid, executor._route(bid, root), read_batch_policy(root))


def test_explicit_retry_audits_before_clearing_only_requested_model(tmp_path):
    one = governor(tmp_path / "account", model="one")
    two = governor(tmp_path / "account", model="two", batch="b")
    one.block_failure(MODEL_FAILURE)
    two.block_failure(MODEL_FAILURE)
    one.block_failure(AUTH_FAILURE)
    recorded = []
    def audit(reasons):
        # Read the published metadata without a nested mutex.
        meta = json.loads((tmp_path / "account" / "admission.json").read_text())
        assert meta["account_blocked"] and set(meta["blocked_models"]) == {"one", "two"}
        recorded.append(reasons)
        return True
    one.authorize_retry(audit)
    assert recorded == [("review_account_auth_rejected", "review_model_access_rejected")]
    async def exercise():
        async with one.lease():
            pass
        with pytest.raises(GovernorAdmissionBlocked, match="review_model_access_rejected"):
            async with two.lease():
                pytest.fail("another model was cleared")
    asyncio.run(exercise())


@pytest.mark.parametrize("replay", [False, True])
def test_failed_or_replayed_audit_does_not_clear_a_block(tmp_path, replay):
    gate = governor(tmp_path / "account")
    gate.block_failure(AUTH_FAILURE)
    def record(reasons):
        if replay:
            return False
        raise sqlite3.OperationalError("synthetic audit unavailable")
    if replay:
        gate.authorize_retry(record)
    else:
        with pytest.raises(sqlite3.OperationalError):
            gate.authorize_retry(record)
    async def exercise():
        with pytest.raises(GovernorAdmissionBlocked, match="review_account_auth_rejected"):
            async with gate.lease():
                pytest.fail("missing audit admitted inference")
    asyncio.run(exercise())


def test_real_owner_resume_retries_blocked_model_and_preserves_audit(batch_case):
    executor, fake, bid = setup(batch_case, selected_policy=policy(api_concurrency=1))
    gate = admission(executor, bid)
    gate.block_failure(MODEL_FAILURE)
    stopped = asyncio.run(executor.run(bid))
    assert stopped["state"] == "completed_with_exceptions"
    assert not fake.calls
    assert stopped["errors"]["dossier:a000"] == "review_model_access_rejected"
    report = read_review(executor.store.db_path, batch_id=bid, assets=executor.assets)
    assert report["execution"]["admission_blocks"] == ["review_model_access_rejected"]
    resumed = executor.resume(bid, request_id="explicit-model-retry")
    assert resumed["admission_retry"]["reason_codes"] == ["review_model_access_rejected"]
    assert resumed["admission_retry"]["action"] == "resume"
    done = asyncio.run(executor.run(bid))
    assert done["state"] == "completed" and len(fake.calls) == 4
    assert done["usage"]["unknown_calls"] == 0
    assert read_review(executor.store.db_path, batch_id=bid, assets=executor.assets)["execution"]["admission_blocks"] == []
    gate.block_failure(MODEL_FAILURE)
    executor.resume(bid, request_id="explicit-model-retry")
    async def check_replay():
        with pytest.raises(GovernorAdmissionBlocked):
            async with gate.lease():
                pytest.fail("replaying an old resume cleared a new block")
    asyncio.run(check_replay())
    assert len(fake.calls) == 4


@pytest.mark.parametrize("action", ["start", "resume"])
def test_unblocked_authorization_is_audited_but_not_projected(batch_case, action):
    executor, fake, bid = setup(batch_case)
    request_id = "unblocked-command"
    executor.authorize_admission_retry(bid, action=action, request_id=request_id)
    state = owner.execution_state(executor.store, bid)
    command = "admission-" + owner._sha(owner._bytes([action, request_id]))
    with executor.store._connection() as conn:
        assert owner.execution_storage.command_payload(conn, bid, command, state) == ["admission_retry", action, []]
    assert state["admission_retry"]["reason_codes"] == []
    report = read_review(executor.store.db_path, batch_id=bid, assets=executor.assets)
    assert "admission_retry" not in report["execution"]
    assert not fake.calls


@pytest.mark.parametrize("phase", ["accepted", "in_flight", "content_failed"])
@pytest.mark.parametrize("failure,reason", [
    (MODEL_FAILURE, "review_model_access_rejected"),
    (AUTH_FAILURE, "review_account_auth_rejected"),
], ids=["model", "account"])
def test_accepted_retry_retires_only_current_block_marker(batch_case, phase, failure, reason):
    from tests.test_sa_article_review_completion_executor import one_article_scope
    executor, fake, bid = setup(batch_case, scope=one_article_scope(), kind="background", failure="malformed")
    admission(executor, bid).block_failure(failure)
    blocked = asyncio.run(executor.run(bid))
    key = "dossier:a000"
    assert blocked["state"] == "completed_with_exceptions" and not fake.calls
    old_counts = blocked["steps"][key]["transport"]
    assert old_counts["admission_block_reason"] == reason
    resumed = executor.resume(bid, request_id="explicit-retry-content")
    assert resumed["admission_retry"]["reason_codes"] == [reason]
    def report():
        return read_review(executor.store.db_path, batch_id=bid, assets=executor.assets, view="articles")
    if phase == "accepted":
        assert resumed["steps"][key]["state"] == "retry_authorized"
        assert report()["execution"]["admission_blocks"] == [], "accepted retry still projects old block"
        assert resumed["steps"][key]["transport"] == {
            name: value for name, value in old_counts.items() if name != "admission_block_reason"}
        assert not fake.calls
        return
    async def exercise():
        entered, release = asyncio.Event(), asyncio.Event()
        original = fake.run
        async def waiting(**kwargs):
            entered.set()
            await release.wait()
            return await original(**kwargs)
        fake.run = waiting
        task = asyncio.create_task(executor.run(bid))
        try:
            await asyncio.wait_for(entered.wait(), 10)
            if phase == "in_flight":
                assert owner.execution_state(executor.store, bid)["steps"][key]["state"] == "dispatching"
                assert report()["execution"]["admission_blocks"] == [], "in-flight retry still projects old block"
        finally:
            release.set()
            done = await task
        assert done["state"] == "completed_with_exceptions"
        assert done["errors"][key] == "review_dossier_not_validated"
        assert report()["execution"]["admission_blocks"] == [], "content rejection retains stale admission block"
        assert report()["rows"][0]["reason_code"] == "review_dossier_not_validated"
        assert fake.calls == ["dossier"] and done["usage"]["unknown_calls"] == 0
        assert done["usage"]["input_tokens"] == 20 and done["usage"]["output_tokens"] == 10
        executor.resume(bid, request_id="content-is-not-transport-retry")
        await executor.run(bid)
        assert fake.calls == ["dossier"], "content failure must not gain a transport retry"
    asyncio.run(exercise())


def test_other_batch_unlock_does_not_retire_this_batch_block(batch_case):
    from tests.test_sa_article_review_batches import preview, start
    from tests.test_sa_article_review_completion_executor import one_article_scope
    executor, fake, bid = setup(batch_case, scope=one_article_scope(), kind="background")
    gate = admission(executor, bid)
    gate.block_failure(MODEL_FAILURE)
    asyncio.run(executor.run(bid))
    other = start(batch_case, preview(batch_case, one_article_scope()), request_id="other-batch")["batch_id"]
    executor.authorize_admission_retry(other, action="start", request_id="unlock-from-other-batch")
    async def gate_is_open():
        async with gate.lease():
            pass
    asyncio.run(gate_is_open())
    report = read_review(executor.store.db_path, batch_id=bid, assets=executor.assets)
    assert report["execution"]["admission_blocks"] == ["review_model_access_rejected"]
    resumed = executor.resume(bid, request_id="own-explicit-retry")
    assert resumed["admission_retry"]["reason_codes"] == []
    report = read_review(executor.store.db_path, batch_id=bid, assets=executor.assets)
    assert report["execution"]["admission_blocks"] == [], "own accepted retry must retire its marker even after another batch unlocked"
    assert not fake.calls


def test_replayed_admission_command_can_be_blocked_again_without_erasing_audit(batch_case):
    from tests.test_sa_article_review_completion_executor import one_article_scope
    executor, fake, bid = setup(batch_case, scope=one_article_scope(), kind="background")
    request_id = "old-unblocked-admission-command"
    executor.authorize_admission_retry(bid, action="resume", request_id=request_id)
    gate = admission(executor, bid)
    gate.block_failure(MODEL_FAILURE)
    asyncio.run(executor.run(bid))
    executor.resume(bid, request_id=request_id)
    assert read_review(executor.store.db_path, batch_id=bid, assets=executor.assets)["execution"]["admission_blocks"] == []
    blocked_again = asyncio.run(executor.run(bid))
    assert blocked_again["state"] == "completed_with_exceptions" and not fake.calls
    assert read_review(executor.store.db_path, batch_id=bid, assets=executor.assets)["execution"]["admission_blocks"] == ["review_model_access_rejected"]
    command = "admission-" + owner._sha(owner._bytes(["resume", request_id]))
    with executor.store._connection() as conn:
        assert owner.execution_storage.command_payload(conn, bid, command, blocked_again) == ["admission_retry", "resume", []]
    executor.resume(bid, request_id=request_id)
    assert read_review(executor.store.db_path, batch_id=bid, assets=executor.assets)["execution"]["admission_blocks"] == ["review_model_access_rejected"], "replayed resume retired a newer refusal"


@pytest.mark.parametrize("action", ["start", "resume"])
@pytest.mark.parametrize("failure,reason", [
    (MODEL_FAILURE, "review_model_access_rejected"),
    (AUTH_FAILURE, "review_account_auth_rejected"),
], ids=["model", "account"])
def test_replay_of_unblocked_command_does_not_clear_later_refusal(batch_case, action, failure, reason):
    executor, fake, bid = setup(batch_case)
    gate = admission(executor, bid)
    executor.authorize_admission_retry(bid, action=action, request_id="before-refusal")
    gate.block_failure(failure)
    executor.authorize_admission_retry(bid, action=action, request_id="before-refusal")
    async def remains_blocked():
        with pytest.raises(GovernorAdmissionBlocked, match=reason):
            async with gate.lease():
                pytest.fail("an old unblocked command cleared a later refusal")
    asyncio.run(remains_blocked())
    executor.authorize_admission_retry(bid, action=action, request_id="after-refusal")
    async def now_authorized():
        async with gate.lease():
            pass
    asyncio.run(now_authorized())
    report = read_review(executor.store.db_path, batch_id=bid, assets=executor.assets)
    assert report["execution"]["admission_retry"]["reason_codes"] == [reason]
    assert not fake.calls


def test_real_application_start_clears_block_once_and_does_not_enable_retries(batch_case):
    from src.api.routes.sa_article_review import PreflightRequest, StartRequest, ReviewGrant
    executor, fake, old_bid = setup(batch_case)
    gate = admission(executor, old_bid)
    gate.block_failure(AUTH_FAILURE)
    app = service_for(executor, batch_case[2])
    grant = ReviewGrant(token="synthetic-start-grant", actor="operator", application=True,
                       can_write=True, can_spend=True, origins=())
    async def exercise():
        pre = app.preflight(PreflightRequest(request_id="new-preview", scope=batch_case[3]), grant)
        body = StartRequest(request_id="new-explicit-start", preflight_id=pre["preflight_id"],
                            policy=policy(actor=grant.actor, transport_retry_enabled=False))
        result = app.start(body, grant)
        bid = result["batch_id"]
        done = await asyncio.wait_for(app.tasks[bid], 20)
        assert done["state"] == "completed" and len(fake.calls) == 4
        assert done["admission_retry"]["reason_codes"] == ["review_account_auth_rejected"]
        assert not read_batch_policy(load_batch_input(executor.store, bid)).transport_retry_enabled
        gate.block_failure(AUTH_FAILURE)
        app.start(body, grant)
        with pytest.raises(GovernorAdmissionBlocked):
            async with gate.lease():
                pytest.fail("stored start receipt cleared a later block")
        assert len(fake.calls) == 4
        await app.close()
    asyncio.run(exercise())


@pytest.mark.parametrize("failure", [MODEL_FAILURE, AUTH_FAILURE], ids=["model", "account"])
def test_provider_denial_is_not_automatically_retried_but_explicit_resume_can_retry(batch_case, failure):
    from src.sa.article_review_route import ReviewUnavailable
    from tests.test_sa_article_review_completion_executor import one_article_scope
    executor, fake, bid = setup(batch_case, scope=one_article_scope(), kind="background",
        selected_policy=policy(api_concurrency=1, transport_retry_enabled=True))
    original, requests = fake.run, []
    async def run(**kwargs):
        requests.append(kwargs["request"])
        if len(requests) == 1:
            raise ReviewUnavailable("review_transport_failed", failure=failure)
        return await original(**kwargs)
    fake.run = run
    stopped = asyncio.run(executor.run(bid))
    assert stopped["state"] == "interrupted" and len(requests) == 1
    step = stopped["steps"]["dossier:a000"]
    reason = "review_account_auth_rejected" if failure.http_status == 401 else "review_model_access_rejected"
    assert step["transport"]["admission_block_reason"] == reason
    assert step["transport"]["retries"] == 0
    assert read_review(executor.store.db_path, batch_id=bid, assets=executor.assets)["execution"]["admission_blocks"] == [reason]
    with pytest.raises(ValueError, match="review_uncertain_dispatch_acknowledgement_required"):
        executor.resume(bid, request_id="unacknowledged-retry")
    assert read_review(executor.store.db_path, batch_id=bid, assets=executor.assets)["execution"]["admission_blocks"] == [reason]
    executor.resume(bid, request_id="explicit-provider-retry", acknowledge_uncertain_dispatch=True)
    assert read_review(executor.store.db_path, batch_id=bid, assets=executor.assets)["execution"]["admission_blocks"] == []
    done = asyncio.run(executor.run(bid))
    assert done["state"] == "completed" and len(requests) == 3
    assert requests[0] == requests[1]
    assert done["admission_retry"]["reason_codes"] == [reason]


@pytest.mark.parametrize("cancel_during_drain", [False, True])
def test_local_record_error_drains_other_answers_but_real_cancel_still_cancels(
        batch_case, monkeypatch, cancel_during_drain):
    fourth(batch_case)
    distinct_dossier_buckets(batch_case)
    executor, fake, bid = setup(batch_case, selected_policy=policy(api_concurrency=4))
    original_record = owner.record_stage
    def broken(store, batch, uid, dispatch, **kwargs):
        if kwargs.get("value", {}).get("dossier", {}).get("article_id") == "a000" and kwargs.get("state") == "validated":
            raise sqlite3.OperationalError("SYNTHETIC-private-error-must-not-be-retained")
        return original_record(store, batch, uid, dispatch, **kwargs)
    monkeypatch.setattr(owner, "record_stage", broken)
    async def exercise():
        original, entered = fake.run, []
        all_four, others = asyncio.Event(), asyncio.Event()
        async def run(**kwargs):
            aid = json.loads(kwargs["request"]["content"][0]["text"])["article"]["article_id"]
            entered.append(aid)
            if len(entered) == 4:
                all_four.set()
            await all_four.wait()
            if aid != "a000":
                await others.wait()
            return await original(**kwargs)
        fake.run = run
        task = asyncio.create_task(executor.run(bid))
        try:
            await asyncio.wait_for(all_four.wait(), 10)
            async def draining():
                while owner.execution_state(executor.store, bid)["state"] == "ready":
                    await asyncio.sleep(.01)
            await asyncio.wait_for(draining(), 10)
            await asyncio.sleep(.05)
            assert not task.done(), "local failure cancelled the in-flight siblings"
            if cancel_during_drain:
                executor.cancel(bid, request_id="cancel-while-draining")
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                others.set()
                with pytest.raises(sqlite3.OperationalError):
                    await asyncio.wait_for(task, 15)
        finally:
            others.set()
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        state = owner.execution_state(executor.store, bid)
        assert not state["running"]
        assert "SYNTHETIC-private-error" not in json.dumps(state)
        if cancel_during_drain:
            assert state["state"] == "cancelled" and state["usage"]["unknown_calls"] == 3
        else:
            assert state["state"] == "interrupted" and len(fake.calls) == 4
            assert state["steps"]["dossier:a000"]["state"] == "interrupted"
            assert all(state["steps"]["dossier:a00" + str(i)]["state"] == "validated" for i in (1, 2, 3))
            assert state["usage"]["unknown_calls"] == 0
            assert state["usage"]["input_tokens"] == 80 and state["usage"]["output_tokens"] == 40
            assert state["scheduler"]["in_flight"] == 0
    asyncio.run(exercise())


def test_dossier_lock_directory_count_is_bounded_by_stripes(batch_case, monkeypatch):
    executor, _, bid = setup(batch_case)
    root = load_batch_input(executor.store, bid)
    route, selected, packet = executor._check(bid, root)
    paths = set()
    class Gate:
        def __init__(self, path, capacity):
            paths.add(path)
            assert capacity == 1
        @asynccontextmanager
        async def lease(self, **kwargs):
            yield
    async def no_work(*args):
        pass
    monkeypatch.setattr(owner, "AccountGovernor", Gate)
    monkeypatch.setattr(executor, "_article_work", no_work)
    async def exercise():
        for index in range(1024):
            item = packet.articles[0].model_copy(update={"title": "Synthetic version " + str(index)})
            await executor._article_work_shared(bid, root, route, selected, packet, item, {}, {}, {})
    asyncio.run(exercise())
    assert 1 < len(paths) <= 256
    assert all(len(path.name) == 2 and path.parent.name == "dossier-leases-v2" for path in paths)


def test_dossier_lock_collision_serializes_without_reusing_wrong_evidence(batch_case, monkeypatch):
    monkeypatch.setattr(owner, "DOSSIER_LOCK_BUCKETS", 1)
    executor, fake, bid = setup(batch_case, selected_policy=policy(api_concurrency=4))
    original, active, peak = fake.run, 0, 0
    async def run(**kwargs):
        nonlocal active, peak
        if kwargs["request"]["stage"] != "dossier":
            return await original(**kwargs)
        active += 1
        peak = max(peak, active)
        try:
            await asyncio.sleep(.02)
            return await original(**kwargs)
        finally:
            active -= 1
    fake.run = run
    done = asyncio.run(executor.run(bid))
    assert done["state"] == "completed" and fake.calls.count("dossier") == 3
    assert peak == 1
    assert set(fake.dossiers) == {"a000", "a001", "a002"}


def test_state_capacity_error_reports_current_and_permitted_stage_counts():
    from src.api.routes.sa_article_review import _error
    with pytest.raises(ExecutionStateCapacityError) as caught:
        state_forecast(300)
    error = _error(caught.value)
    assert error.status_code == 409
    assert error.detail == {"code": "review_execution_state_capacity", "review_capacity": {
        "stages": 300, "maximum_stages": 213, "limit_bytes": 16 * 1024**2}}
    assert state_forecast(213) <= 16 * 1024**2
    with pytest.raises(ExecutionStateCapacityError):
        state_forecast(214)
