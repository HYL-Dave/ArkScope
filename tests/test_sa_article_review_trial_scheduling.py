"""Frozen per-row concurrency with atomic reservations and dependency isolation."""

import asyncio
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import replace

import pytest

from tests.test_sa_article_review_dossiers import assets
from tests.test_sa_article_review_trial_real import SDKPeer, attempts, configured, prepared_input
from tools.dev.sa_review_trial import contracts, stages, controller


def test_revocation_during_admission_io_is_rechecked_before_return(tmp_path, assets, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from contextvars import copy_context
    import threading
    from src.sa.article_review_route import ReviewUnavailable

    case = configured(tmp_path, prepared_input(assets), max_concurrency=2)
    peer = SDKPeer(case.inputs)
    adapter = peer.transport_for("P1", "A0001")
    resolving, release = threading.Event(), threading.Event()
    original_resolve, original_write = case.runner._resolve_pair, case.ledger._write
    observed = {}

    def resolve(row):
        value = original_resolve(row)
        resolving.set()
        if not release.wait(10):
            raise RuntimeError("fixture_thread_wait_expired")
        return value

    def write(state):
        if state["grants"][case.auth.id]["status"] == "closed" and not observed.get("close_failed"):
            observed["close_failed"] = True
            raise OSError("fabricated_close_failed")
        return original_write(state)

    async def dispatch(*, route, request):
        monkeypatch.setattr(case.runner, "_resolve_pair", resolve)
        monkeypatch.setattr(case.ledger, "_write", write)
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(copy_context().run, route._dispatch_admission.check, route, request)
            try:
                if not await asyncio.to_thread(resolving.wait, 10):
                    raise RuntimeError("fixture_thread_did_not_start")
                try:
                    case.runner.close("diagnostic_write_failed")
                except OSError:
                    pass
                observed["durable_status"] = case.runner._grant()["status"]
            finally:
                release.set()
            try:
                future.result(timeout=10)
            except Exception as error:
                observed["admission_error"] = error
            else:
                observed["admission_returned"] = True
        raise ReviewUnavailable("review_live_admission_required")

    adapter.run = dispatch
    with case.runner:
        asyncio.run(case.runner.run_stage("P1", "A0001", inputs=case.inputs["P1"]["A0001"],
            build=stages.build_request, validate=stages.validate_result, transport=adapter))
    assert observed.get("close_failed") and observed.get("durable_status") == "running"
    assert observed.get("admission_returned") is not True
    assert isinstance(observed.get("admission_error"), ReviewUnavailable)
    assert str(observed["admission_error"]) == "review_live_admission_required"
    assert peer.requests == []


def test_failed_close_write_revokes_reserved_sibling_in_memory(tmp_path, assets, monkeypatch):
    from tools.dev.sa_review_trial import diagnostics
    from src.sa.article_review_route import ReviewUnavailable

    case = configured(tmp_path, prepared_input(assets), max_concurrency=2)
    peer = SDKPeer(case.inputs)
    original_capture, original_write = diagnostics.persist_diagnostics, case.ledger._write
    failed_close = []
    def capture(ledger, aid, key, observation):
        if key == "P1/A0001":
            raise OSError("fabricated_diagnostic_failure")
        return original_capture(ledger, aid, key, observation)
    def write(state):
        if state["grants"][case.auth.id]["status"] == "closed" and not failed_close:
            failed_close.append(True)
            raise OSError("fabricated_close_failed")
        return original_write(state)
    monkeypatch.setattr(diagnostics, "persist_diagnostics", capture)
    monkeypatch.setattr(case.ledger, "_write", write)

    async def execute():
        parked, never = asyncio.Event(), asyncio.Event()
        observed = {}
        def adapter(sid):
            value = peer.transport_for("P1", sid)
            original = value.run
            async def run(**kwargs):
                if sid == "A0002":
                    observed.update(kwargs)
                    parked.set()
                    await never.wait()
                await parked.wait()
                return await original(**kwargs)
            value.run = run
            return value
        tasks = [asyncio.create_task(case.runner.run_stage("P1", sid,
            inputs=case.inputs["P1"][sid], build=stages.build_request,
            validate=stages.validate_result, transport=adapter(sid))) for sid in ("A0001", "A0002")]
        try:
            with pytest.raises(OSError, match="^fabricated_close_failed$"):
                await tasks[0]
            assert case.runner._grant()["status"] == "running"
            admission = observed["route"]._dispatch_admission
            assert admission.active is False
            with pytest.raises((ValueError, ReviewUnavailable), match="trial_closed|review_live_admission_required"):
                admission.check(observed["route"], observed["request"])
        finally:
            tasks[1].cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    with case.runner:
        asyncio.run(execute())
    assert failed_close and len(peer.requests) == 1


@pytest.mark.parametrize("concurrency", [1, 2])
def test_stage_scope_surrounds_hooks_dispatch_and_finalization(tmp_path, assets, concurrency):
    case = configured(tmp_path, prepared_input(assets), max_concurrency=concurrency)
    peer = SDKPeer(case.inputs)
    selected = ContextVar("fabricated_stage", default=None)
    exited = []

    @asynccontextmanager
    async def scope(row, sid):
        token = selected.set(row + "/" + sid)
        try:
            yield
        finally:
            assert attempts(case)[row + "/" + sid]["status"] == "validated"
            exited.append(selected.get())
            selected.reset(token)

    def before(row, sid):
        assert selected.get() == row + "/" + sid

    def transport_for(row, sid):
        adapter = peer.transport_for(row, sid)
        original = adapter.run
        async def run(**kwargs):
            await asyncio.sleep(.01)
            assert selected.get() == row + "/" + sid
            return await original(**kwargs)
        adapter.run = run
        return adapter

    with case.runner:
        asyncio.run(case.module.run_real(case.runner, case.inputs, run_notes=case.notes,
            before_stage=before, transport_for=transport_for, stage_scope=scope))
    assert set(exited) == set(attempts(case)) and len(exited) == 4
    assert selected.get() is None


def test_concurrency_is_bounded_in_frozen_plan(tmp_path, assets):
    for value in (0, 5, True):
        root = tmp_path / str(value)
        root.mkdir()
        with pytest.raises(ValueError):
            configured(root, prepared_input(assets), max_concurrency=value)
    case = configured(tmp_path, prepared_input(assets), max_concurrency=2)
    assert case.auth.rows[0].max_concurrency == 2


def test_ready_b_does_not_wait_for_an_unrelated_a(tmp_path, assets):
    case = configured(tmp_path, prepared_input(assets, layout="independent"), max_concurrency=2)
    peer = SDKPeer(case.inputs)

    async def execute():
        b_started = asyncio.Event()
        active, maximum = set(), [0]

        def transport_for(row, sid):
            adapter = peer.transport_for(row, sid)
            original = adapter.run

            async def dispatch(**kwargs):
                active.add(sid)
                maximum[0] = max(maximum[0], len(active))
                try:
                    if sid == "A0001":
                        await asyncio.wait_for(b_started.wait(), timeout=5)
                    if sid == "B0002":
                        b_started.set()
                    return await original(**kwargs)
                finally:
                    active.remove(sid)

            adapter.run = dispatch
            return adapter

        await case.module.run_real(case.runner, case.inputs, run_notes=case.notes, transport_for=transport_for)
        assert maximum[0] == 2 and not active

    with case.runner:
        asyncio.run(execute())
    observed = [key for key, _ in peer.requests]
    assert observed.index("P1/B0002") < observed.index("P1/A0001")
    assert len(observed) == 4 and all(a["status"] == "validated" for a in attempts(case).values())
    assert len({a["ordinal"] for a in attempts(case).values()}) == 4
    assert sum(a["input_tokens"] for a in attempts(case).values()) == 492


def test_concurrent_same_stage_cannot_duplicate_dispatch(tmp_path, assets):
    case = configured(tmp_path, prepared_input(assets), max_concurrency=2)
    peer = SDKPeer(case.inputs)

    async def execute():
        entered, release = asyncio.Event(), asyncio.Event()
        adapter = peer.transport_for("P1", "A0001")
        original = adapter.run

        async def delayed(**kwargs):
            entered.set()
            await release.wait()
            return await original(**kwargs)

        adapter.run = delayed
        call = dict(inputs=case.inputs["P1"]["A0001"], build=stages.build_request,
                    validate=stages.validate_result, transport=adapter)
        task = asyncio.create_task(case.runner.run_stage("P1", "A0001", **call))
        await entered.wait()
        try:
            with pytest.raises(ValueError, match="^trial_concurrent_execution$"):
                await case.runner.run_stage("P1", "A0001", **call)
        finally:
            release.set()
            await task

    with case.runner:
        asyncio.run(execute())
    assert len(peer.requests) == 1 and len(attempts(case)) == 1


def test_parallel_budget_pause_does_not_revoke_an_admitted_request(tmp_path, assets):
    case = configured(tmp_path, prepared_input(assets), input_tokens=1_050_000, max_concurrency=2)
    peer = SDKPeer(case.inputs)

    async def execute():
        adapter = peer.transport_for("P1", "A0001")
        original = adapter.run

        async def delayed(**kwargs):
            # The second independent task must hit the already reserved budget.
            await asyncio.sleep(.02)
            return await original(**kwargs)

        adapter.run = delayed
        def transport_for(row, sid):
            return adapter if sid == "A0001" else peer.transport_for(row, sid)

        with pytest.raises(ValueError, match="^trial_budget_paused$"):
            await case.module.run_real(case.runner, case.inputs, run_notes=case.notes,
                                       transport_for=transport_for)

    with case.runner:
        asyncio.run(execute())
    grant = case.ledger.read()["grants"][case.auth.id]
    assert grant["status"] == "paused"
    assert len(peer.requests) == 1 and attempts(case)["P1/A0001"]["status"] == "validated"
    assert attempts(case)["P1/A0001"]["input_tokens"] == 123


def test_cancellation_drains_all_started_tasks_and_preserves_attempts(tmp_path, assets):
    case = configured(tmp_path, prepared_input(assets), max_concurrency=2)
    peer = SDKPeer(case.inputs)

    async def execute():
        both, never = asyncio.Event(), asyncio.Event()
        active, finished = set(), set()

        def transport_for(row, sid):
            adapter = peer.transport_for(row, sid)

            async def blocked(**kwargs):
                active.add(sid)
                if len(active) == 2:
                    both.set()
                try:
                    await never.wait()
                finally:
                    active.remove(sid)
                    finished.add(sid)

            adapter.run = blocked
            return adapter

        task = asyncio.create_task(case.module.run_real(case.runner, case.inputs,
            run_notes=case.notes, transport_for=transport_for))
        await asyncio.wait_for(both.wait(), timeout=5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not active and finished == {"A0001", "A0002"}

    with case.runner:
        asyncio.run(execute())
    grant = case.ledger.read()["grants"][case.auth.id]
    assert grant["status"] == "closed"
    assert len(attempts(case)) == 2
    assert all(a["status"] == "interrupted" and a["diagnostic_artifact"] for a in attempts(case).values())


def test_paused_grant_can_finish_only_preexisting_refresh_intent(tmp_path, assets):
    case = configured(tmp_path, prepared_input(assets), max_concurrency=2)
    with case.runner:
        with case.ledger.edit() as state:
            grant = state["grants"][case.auth.id]
            grant["status"] = "paused"
            grant["attempts"]["P1/A0001"] = dict(status="running")
        case.ledger.refresh_save_started(case.auth.id, "P1/A0001", at=3.0)
        assert attempts(case)["P1/A0001"]["token_refresh"]["status"] == "save_started"
        with pytest.raises(ValueError, match="^trial_refresh_not_authorized$"):
            case.ledger.refresh_save_started(case.auth.id, "P1/A0001", at=4.0)


def test_top_up_cannot_change_a_paused_grant_while_owner_is_draining(tmp_path, assets):
    case = configured(tmp_path, prepared_input(assets), max_concurrency=2)
    addition = dict(row_id="P1", request_id="new-budget", approval_reference="new-approval",
                    input_tokens=1, output_tokens=0)
    approval = contracts.TrialApproval(authorization_sha256=contracts.value_digest([
        case.ledger.read()["grants"][case.auth.id]["sha256"], addition]),
        approval_reference=addition["approval_reference"], phase="real")
    with case.runner:
        with case.ledger.edit() as state:
            state["grants"][case.auth.id]["status"] = "paused"
        before = case.ledger.read()
        with pytest.raises(ValueError, match="^trial_concurrent_execution$"):
            controller.top_up(case.ledger, case.auth.id, **addition, approval=approval)
        assert case.ledger.read() == before
