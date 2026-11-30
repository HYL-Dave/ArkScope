"""Kernel-backed account admission, using only private temporary directories."""

import asyncio
import multiprocessing
import threading
from pathlib import Path

import pytest

from src.sa.article_review_admission import AccountAdmission, GovernorAdmissionBlocked, GovernorOverloadWaitExhausted
from src.sa.article_review_failures import ReviewFailure
from tests.test_sa_article_review_rate_recovery import Clock


def governor(root, *, capacity=4, batch="a", model="model-a", subscription=False, **kwargs):
    return AccountAdmission(root, capacity, batch_key=batch * 64, model=model, subscription=subscription, **kwargs)


def test_subscription_overrides_requested_api_capacity(tmp_path):
    gate = governor(tmp_path / "account", capacity=12, subscription=True)
    assert gate.requested_capacity == 1
    assert gate.snapshot()["capacity"] == gate.snapshot()["max_concurrency"] == 1


@pytest.mark.parametrize("phase", ["waiting", "active"])
def test_cancellation_during_ticket_io_releases_every_acquired_fd(tmp_path, monkeypatch, phase):
    gate = governor(tmp_path / "account", subscription=True)
    entered, release = threading.Event(), threading.Event()
    original = gate._ticket_write

    def held(fd, row):
        if row["state"] == phase and not entered.is_set():
            entered.set()
            assert release.wait(5), "fixture release was not signalled"
        original(fd, row)

    monkeypatch.setattr(gate, "_ticket_write", held)

    async def exercise():
        async def use():
            async with gate.lease():
                pytest.fail("cancelled admission entered inference")

        task = asyncio.create_task(use())
        try:
            async def wait_entered():
                while not entered.is_set():
                    await asyncio.sleep(.001)
            await asyncio.wait_for(wait_entered(), 3)
            task.cancel()
            await asyncio.sleep(.01)
            assert not task.done(), "I/O must drain before a ticket can close"
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert gate.snapshot()["active"] == 0
        assert not list((tmp_path / "account").glob("wait-*.json"))
        async with gate.lease():
            assert gate.snapshot()["active"] == 1

    asyncio.run(exercise())


def test_batch_limits_share_pool_and_lower_limit_counts_all_live_slots(tmp_path):
    async def exercise():
        high = governor(tmp_path / "account", capacity=12)
        low = governor(tmp_path / "account", capacity=1, batch="b")
        acquired = asyncio.Event()
        async with high.lease():
            async def second():
                async with low.lease():
                    acquired.set()
            task = asyncio.create_task(second())
            await asyncio.sleep(.1)
            assert not acquired.is_set()
            assert low.snapshot()["active"] == 1
        await asyncio.wait_for(task, 3)
        assert acquired.is_set()
        assert high.snapshot()["active"] == 0
        assert not list((tmp_path / "account").glob("wait-*.json"))
    asyncio.run(exercise())


def test_two_rate_refusals_halve_the_selected_limit(tmp_path):
    clock = Clock()
    gate = governor(tmp_path / "account", clock=clock, sleep=clock.sleep)
    assert gate.snapshot()["capacity"] == 4
    assert gate.rate_limited(0)["capacity"] == 4
    assert gate.rate_limited(0)["capacity"] == 2
    capacities = []
    for _ in range(6):
        clock.now += 60
        capacities.append(gate.succeeded()["capacity"])
    assert capacities == sorted(capacities) and capacities[-1] == 4


def test_overload_is_account_wide_and_restored_dispatches_are_staggered(tmp_path):
    async def exercise():
        clock = Clock()
        first = governor(tmp_path / "account", clock=clock, sleep=clock.sleep)
        second = governor(tmp_path / "account", batch="b", clock=clock, sleep=clock.sleep)
        first.overloaded(5)
        waited, sends = [], []
        async with second.lease(on_overload_wait=waited.append, max_overload_wait_s=10):
            sends.append(clock.now)
        async with first.lease(max_overload_wait_s=10):
            sends.append(clock.now)
        assert sum(waited) == 5 and sends[0] == 1005
        assert sends[1] - sends[0] >= 1
    asyncio.run(exercise())


def test_shared_overload_wait_obeys_own_remaining_allowance(tmp_path):
    async def exercise():
        clock = Clock()
        gate = governor(tmp_path / "account", clock=clock, sleep=clock.sleep)
        gate.overloaded(8)
        waited = []
        with pytest.raises(GovernorOverloadWaitExhausted):
            async with gate.lease(on_overload_wait=waited.append, max_overload_wait_s=3):
                pytest.fail("exhausted request dispatched")
        assert sum(waited) == 3 and gate.snapshot()["active"] == 0
    asyncio.run(exercise())


def test_auth_and_model_rejection_have_distinct_scope(tmp_path):
    async def exercise():
        one = governor(tmp_path / "account", model="one")
        two = governor(tmp_path / "account", model="two", batch="b")
        one.block_failure(ReviewFailure(kind="http", http_status=404, provider_code="model_not_found"))
        with pytest.raises(GovernorAdmissionBlocked, match="review_model_access_rejected"):
            async with one.lease():
                pytest.fail("denied model dispatched")
        async with two.lease():
            pass
        two.block_failure(ReviewFailure(kind="http", http_status=401))
        with pytest.raises(GovernorAdmissionBlocked, match="review_account_auth_rejected"):
            async with one.lease():
                pytest.fail("denied account dispatched")
    asyncio.run(exercise())


def _subscription_child(path, queue):
    async def work():
        gate = governor(Path(path), subscription=True)
        async with gate.lease():
            queue.put("held")
            await asyncio.sleep(20)
    asyncio.run(work())


def test_subscription_slot_is_cross_process_and_kernel_released_on_exit(tmp_path):
    ctx = multiprocessing.get_context("spawn")
    queue = ctx.Queue()
    path = tmp_path / "subscription"
    process = ctx.Process(target=_subscription_child, args=(str(path), queue))
    process.start()
    try:
        assert queue.get(timeout=10) == "held"
        gate = governor(path, batch="b", subscription=True)
        assert gate.snapshot()["active"] == 1
        async def work():
            obtained = asyncio.Event()
            async def lease():
                async with gate.lease():
                    obtained.set()
            task = asyncio.create_task(lease())
            await asyncio.sleep(.1)
            assert not obtained.is_set()
            process.terminate()
            process.join(timeout=5)
            await asyncio.wait_for(task, 5)
            assert obtained.is_set()
        asyncio.run(work())
        assert gate.snapshot()["active"] == 0
    finally:
        if process.is_alive():
            process.terminate()
        process.join(timeout=5)
        queue.close()
