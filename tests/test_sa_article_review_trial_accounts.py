"""Account slots survive cancellation/process death without reopening uncertainty."""

import asyncio
import hashlib
import importlib
import multiprocessing
import os
import time

import pytest


KEY = hashlib.sha256(b"fabricated-account").hexdigest()


def api():
    name = "tools.dev.sa_review_trial.accounts"
    assert importlib.util.find_spec(name), "missing cross-process account gate"
    return importlib.import_module(name)


def test_two_slots_bound_concurrency_and_normal_completion_reuses_them(tmp_path):
    gate = api().AccountGate.create(tmp_path / "accounts", {KEY: 2})

    async def execute():
        active, peak = [0], [0]
        async def call(index):
            async with gate.lease(KEY, f"P1/A{index}", deadline=time.monotonic() + 5) as lease:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
                await asyncio.sleep(.01)
                active[0] -= 1
                lease.complete()
        await asyncio.gather(*(call(i) for i in range(5)))
        assert peak[0] == 2 and active[0] == 0
    asyncio.run(execute())
    assert gate.inspect(KEY)["quarantined"] is False
    assert all(slot["state"] == "idle" for slot in gate.inspect(KEY)["slots"])


def test_unconfirmed_exit_quarantines_account_for_another_gate_instance(tmp_path):
    gate = api().AccountGate.create(tmp_path / "accounts", {KEY: 1})
    async def execute():
        async with gate.lease(KEY, "P1/A1", deadline=time.monotonic() + 5):
            pass
        other = api().AccountGate.open(gate.root, {KEY: 1})
        with pytest.raises(ValueError, match="^trial_account_quarantined$"):
            async with other.lease(KEY, "P2/A1", deadline=time.monotonic() + 5):
                pytest.fail("uncertain account reused")
    asyncio.run(execute())
    assert gate.inspect(KEY)["quarantined"] is True


def test_cancelled_waiter_never_owns_or_quarantines_a_slot(tmp_path):
    gate = api().AccountGate.create(tmp_path / "accounts", {KEY: 1})
    async def execute():
        async with gate.lease(KEY, "P1/A1", deadline=time.monotonic() + 5) as owner:
            async def wait():
                async with gate.lease(KEY, "P1/A2", deadline=time.monotonic() + 5):
                    pytest.fail("exceeded account cap")
            task = asyncio.create_task(wait())
            await asyncio.sleep(.02)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            owner.complete()
    asyncio.run(execute())
    assert gate.inspect(KEY)["quarantined"] is False


def orphan_worker(root, connected):
    gate = api().AccountGate.open(root, {KEY: 1})
    async def execute():
        async with gate.lease(KEY, "P1/A1", deadline=time.monotonic() + 5):
            connected.send("leased")
            os._exit(0)
    asyncio.run(execute())


def test_process_death_leaves_a_durable_orphan_and_blocks_next_call(tmp_path):
    gate = api().AccountGate.create(tmp_path / "accounts", {KEY: 1})
    ctx = multiprocessing.get_context("fork")
    parent, child = ctx.Pipe()
    process = ctx.Process(target=orphan_worker, args=(str(gate.root), child))
    process.start()
    try:
        assert parent.poll(5) and parent.recv() == "leased"
        process.join(5)
        assert process.exitcode == 0
        async def execute():
            with pytest.raises(ValueError, match="^trial_account_quarantined$"):
                async with gate.lease(KEY, "P2/A1", deadline=time.monotonic() + 5):
                    pytest.fail("orphan lease was reused")
        asyncio.run(execute())
    finally:
        if process.is_alive():
            process.kill()
            process.join(5)
        parent.close()
        child.close()


def test_frozen_capacity_and_private_files_cannot_be_replaced(tmp_path):
    gate = api().AccountGate.create(tmp_path / "accounts", {KEY: 1})
    with pytest.raises(ValueError, match="^trial_account_plan_changed$"):
        api().AccountGate.open(gate.root, {KEY: 2})
    assert gate.root.stat().st_mode & 0o777 == 0o700
    for path in gate.root.iterdir():
        assert path.stat().st_mode & 0o777 == 0o600
    state = gate.root / (KEY + ".json")
    state.chmod(0o644)
    with pytest.raises(ValueError, match="^trial_private_state_required$"):
        gate.inspect(KEY)


def test_expired_waiter_does_not_start_or_widen_a_slot(tmp_path):
    gate = api().AccountGate.create(tmp_path / "accounts", {KEY: 1})
    async def execute():
        with pytest.raises(ValueError, match="^trial_account_wait_expired$"):
            async with gate.lease(KEY, "P1/A1", deadline=time.monotonic() - 1):
                pytest.fail("expired lease acquired")
    asyncio.run(execute())


def test_exception_after_complete_still_quarantines_account(tmp_path):
    gate = api().AccountGate.create(tmp_path / "accounts", {KEY: 1})
    async def execute():
        with pytest.raises(RuntimeError, match="postcheck_failed"):
            async with gate.lease(KEY, "P1/A1", deadline=time.monotonic() + 5) as lease:
                lease.complete()
                raise RuntimeError("postcheck_failed")
    asyncio.run(execute())
    assert gate.inspect(KEY)["quarantined"] is True


def concurrent_worker(root, connected):
    gate = api().AccountGate.open(root, {KEY: 2})
    async def execute():
        async with gate.lease(KEY, "P1/A1", deadline=time.monotonic() + 10) as lease:
            connected.send("leased")
            while not connected.poll():
                await asyncio.sleep(.01)
            assert connected.recv() == "release"
            lease.complete()
    asyncio.run(execute())


def test_capacity_is_shared_by_independent_processes(tmp_path):
    gate = api().AccountGate.create(tmp_path / "accounts", {KEY: 2})
    ctx = multiprocessing.get_context("fork")
    peers, processes = [], []
    try:
        for _ in range(3):
            parent, child = ctx.Pipe()
            process = ctx.Process(target=concurrent_worker, args=(str(gate.root), child))
            peers.append((parent, child))
            processes.append(process)
            process.start()
            if len(processes) < 3:
                assert parent.poll(5) and parent.recv() == "leased"
        assert not peers[2][0].poll(.15)
        assert sum(slot["state"] == "active" for slot in gate.inspect(KEY)["slots"]) == 2
        peers[0][0].send("release")
        assert peers[2][0].poll(5) and peers[2][0].recv() == "leased"
        for parent, _ in peers[1:]:
            parent.send("release")
        for process in processes:
            process.join(5)
            assert process.exitcode == 0
        assert not gate.inspect(KEY)["quarantined"]
    finally:
        for process in processes:
            if process.is_alive():
                process.kill()
                process.join(5)
        for parent, child in peers:
            parent.close()
            child.close()
