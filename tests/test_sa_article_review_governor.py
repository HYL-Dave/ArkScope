"""Offline tests of the production governor, real flock leases, and private state."""

import asyncio
from contextlib import AsyncExitStack
import fcntl
from functools import lru_cache
import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import threading

import pytest


HERE = Path(__file__).resolve().parents[1]


@lru_cache(maxsize=1)
def api():
    path = HERE / 'src' / 'sa' / 'article_review_governor.py'
    assert path.is_file(), 'production api_governor.py has not been implemented'
    spec = importlib.util.spec_from_file_location('_tested_api_governor', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def root(tmp_path):
    directory = tmp_path / 'opaque-private-account'
    directory.mkdir(mode=0o700)
    return directory


class Clock:
    def __init__(self):
        self.now = 1000.0
        self.sleeps = []

    def __call__(self):
        return self.now

    async def sleep(self, delay):
        assert delay > 0
        self.sleeps.append(delay)
        self.now = round(self.now + delay, 9)
        await asyncio.sleep(0)


@pytest.mark.parametrize('capacity', range(1, 13))
def test_configured_capacity_and_safe_initial_snapshot(root, capacity):
    governor = api().AccountGovernor(root, capacity, clock=Clock())
    assert governor.snapshot() == dict(capacity=capacity, max_concurrency=capacity,
        active=0, next_allowed_at=0.0, cooldown_remaining=0.0)


@pytest.mark.parametrize('capacity', [0, -1, 13, True, False, 2.0, '2', None])
def test_invalid_capacity_is_rejected_without_creating_state(root, capacity):
    with pytest.raises(ValueError, match='^governor_capacity_invalid$'):
        api().AccountGovernor(root, capacity)
    assert list(root.iterdir()) == []


@pytest.mark.parametrize('capacity', [1, 3, 12])
def test_two_instances_bound_concurrent_leases_and_release_all(root, capacity):
    async def scenario():
        governors = [api().AccountGovernor(root, capacity) for _ in range(2)]
        active, peak = 0, 0

        async def call(index):
            nonlocal active, peak
            async with governors[index % 2].lease() as lease:
                assert lease == {'effective_capacity': capacity}
                active += 1
                peak = max(peak, active)
                assert governors[1].snapshot()['active'] == active
                await asyncio.sleep(0.002)
                active -= 1

        await asyncio.wait_for(asyncio.gather(*(call(i) for i in range(capacity * 3))), 5)
        assert peak == capacity
        assert governors[0].snapshot()['active'] == 0

    asyncio.run(scenario())


def test_reduction_counts_high_slots_and_never_cancels_active_calls(root):
    async def scenario():
        governor = api().AccountGovernor(root, 4)
        other = api().AccountGovernor(root, 4)
        entered = [asyncio.Event() for _ in range(5)]
        release = [asyncio.Event() for _ in range(5)]
        completed = []

        async def call(index):
            async with other.lease() as lease:
                entered[index].set()
                await release[index].wait()
                completed.append(index)
                return lease

        tasks = []
        try:
            for i in range(4):
                tasks.append(asyncio.create_task(call(i)))
                await asyncio.wait_for(entered[i].wait(), 2)
            governor.rate_limited(0)
            assert governor.rate_limited(0)['capacity'] == 2
            assert governor.snapshot()['active'] == 4
            tasks.append(asyncio.create_task(call(4)))
            await asyncio.sleep(0.08)
            assert not entered[4].is_set()
            assert all(not task.done() for task in tasks)

            # Leave only the high-numbered slots occupied: both still count.
            for i in (0, 1):
                release[i].set()
                await tasks[i]
            await asyncio.sleep(0.08)
            assert governor.snapshot()['active'] == 2
            assert not entered[4].is_set()
            assert not tasks[2].done() and not tasks[3].done()

            release[2].set()
            await tasks[2]
            await asyncio.wait_for(entered[4].wait(), 2)
            assert governor.snapshot()['active'] == 2
            release[3].set()
            release[4].set()
            results = await asyncio.gather(*tasks)
            assert results == [{'effective_capacity': 4}] * 4 + [{'effective_capacity': 2}]
            assert sorted(completed) == [0, 1, 2, 3, 4]
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        assert governor.snapshot()['active'] == 0

    asyncio.run(scenario())


@pytest.mark.parametrize('capacity, reduced, twice', [(12, 6, 3), (5, 2, 1), (1, 1, 1)])
def test_two_rejections_halve_and_clear_streak(root, capacity, reduced, twice):
    clock = Clock()
    first = api().AccountGovernor(root, capacity, clock=clock)
    second = api().AccountGovernor(root, capacity, clock=clock)
    assert first.rate_limited(2) == dict(capacity=capacity, previous_capacity=capacity,
        next_allowed_at=1002.0)
    assert second.rate_limited(1) == dict(capacity=reduced, previous_capacity=capacity,
        next_allowed_at=1002.0)
    assert first.rate_limited(0)['capacity'] == reduced
    assert second.rate_limited(0)['capacity'] == twice
    assert api().AccountGovernor(root, capacity, clock=clock).snapshot()['capacity'] == twice


@pytest.mark.parametrize('elapsed, expected', [(59.999, 4), (60.0, 4), (60.001, 8)])
def test_rejection_window_includes_sixty_seconds_only(root, elapsed, expected):
    clock = Clock()
    governor = api().AccountGovernor(root, 8, clock=clock)
    governor.rate_limited(0)
    clock.now += elapsed
    assert governor.rate_limited(0)['capacity'] == expected


def test_success_does_not_erase_recent_rejection(root):
    clock = Clock()
    governor = api().AccountGovernor(root, 8, clock=clock)
    governor.rate_limited(0)
    clock.now += 10
    governor.succeeded()
    assert governor.rate_limited(0)['capacity'] == 4


def test_cooldown_never_shortens_and_is_shared_by_waiters(root):
    async def scenario():
        clock = Clock()
        governor = api().AccountGovernor(root, 4, clock=clock, sleep=clock.sleep)
        other = api().AccountGovernor(root, 4, clock=clock, sleep=clock.sleep)
        governor.rate_limited(1)
        clock.now = 1000.25
        assert other.rate_limited(0.1)['next_allowed_at'] == 1001.0
        assert governor.snapshot()['cooldown_remaining'] == 0.75
        async with other.lease() as lease:
            assert clock.now == pytest.approx(1001)
            assert lease == {'effective_capacity': 2}
        assert clock.sleeps
        assert governor.rate_limited(3600)['next_allowed_at'] == pytest.approx(4601)

    asyncio.run(scenario())


def test_recovery_requires_both_quiet_window_and_adjustment_spacing(root):
    clock = Clock()
    governor = api().AccountGovernor(root, 8, clock=clock)
    governor.rate_limited(0)
    governor.rate_limited(0)
    for now, expected in [(1000, 4), (1059.999, 4), (1060, 5), (1060, 5),
                          (1119.999, 5), (1120, 6)]:
        clock.now = now
        assert governor.succeeded()['capacity'] == expected
    clock.now = 1121
    assert governor.rate_limited(0)['capacity'] == 6
    for now, expected in [(1180, 6), (1181, 7), (1181, 7), (1241, 8), (1301, 8)]:
        clock.now = now
        assert governor.succeeded()['capacity'] == expected
    assert api().AccountGovernor(root, 8, clock=clock).snapshot()['capacity'] == 8


@pytest.mark.parametrize('delay', [-1, float('inf'), float('-inf'), float('nan'), True, '1'])
def test_invalid_retry_delay_leaves_state_unchanged(root, delay):
    governor = api().AccountGovernor(root, 4, clock=Clock())
    before = (root / 'state.json').read_bytes()
    with pytest.raises(ValueError, match='^governor_retry_after_invalid$'):
        governor.rate_limited(delay)
    assert (root / 'state.json').read_bytes() == before


@pytest.mark.parametrize('reason', ['stop', 'deadline'])
@pytest.mark.parametrize('waiting', ['none', 'slot', 'cooldown'])
def test_stop_and_deadline_only_prevent_dispatch(root, reason, waiting):
    async def scenario():
        clock = Clock()
        stopped = waiting == 'none'

        async def sleep(delay):
            nonlocal stopped
            await clock.sleep(delay)
            stopped = True

        governor = api().AccountGovernor(root, 1, clock=clock, sleep=sleep)
        exception = api().GovernorStopped if reason == 'stop' else api().GovernorDeadlineExceeded
        code = 'governor_stopped' if reason == 'stop' else 'governor_deadline_exceeded'
        kwargs = {'stop': lambda: stopped} if reason == 'stop' else {
            'deadline': clock.now if waiting == 'none' else clock.now + 0.03}
        async with AsyncExitStack() as stack:
            if waiting == 'slot':
                await stack.enter_async_context(governor.lease())
            elif waiting == 'cooldown':
                governor.rate_limited(1)
            with pytest.raises(exception) as caught:
                async with governor.lease(**kwargs):
                    pytest.fail('stopped or expired work was dispatched')
            assert caught.value.code == code
            assert str(caught.value) == code
            assert governor.snapshot()['active'] == (1 if waiting == 'slot' else 0)
            if reason == 'deadline':
                assert clock.now == pytest.approx(kwargs['deadline'])
        assert governor.snapshot()['active'] == 0

    asyncio.run(scenario())


def test_stop_deadline_and_cooldown_changes_do_not_interrupt_lease_body(root):
    async def scenario():
        clock = Clock()
        stopped = False
        governor = api().AccountGovernor(root, 4, clock=clock)
        async with governor.lease(stop=lambda: stopped, deadline=1001) as lease:
            stopped = True
            clock.now = 1100
            governor.rate_limited(10)
            governor.rate_limited(10)
            await asyncio.sleep(0)
            assert lease == {'effective_capacity': 4}
            assert governor.snapshot()['active'] == 1
        assert governor.snapshot()['active'] == 0

    asyncio.run(scenario())


def test_lease_body_failure_and_task_cancellation_release_slots(root):
    async def scenario():
        governor = api().AccountGovernor(root, 1)
        with pytest.raises(RuntimeError, match='body failed'):
            async with governor.lease():
                raise RuntimeError('body failed')
        entered = asyncio.Event()

        async def hold():
            async with governor.lease():
                entered.set()
                await asyncio.Event().wait()

        active = asyncio.create_task(hold())
        await asyncio.wait_for(entered.wait(), 2)
        queued = asyncio.create_task(hold())
        await asyncio.sleep(0.02)
        queued.cancel()
        with pytest.raises(asyncio.CancelledError):
            await queued
        assert governor.snapshot()['active'] == 1
        active.cancel()
        with pytest.raises(asyncio.CancelledError):
            await active
        assert governor.snapshot()['active'] == 0
        async with governor.lease():
            assert governor.snapshot()['active'] == 1

    asyncio.run(scenario())


def test_process_death_releases_kernel_slot_without_stale_active_count(root, tmp_path):
    async def scenario():
        governor = api().AccountGovernor(root, 1)
        ready = tmp_path / 'child-ready'
        source = '''
import asyncio
from pathlib import Path
import sys
from src.sa.article_review_governor import AccountGovernor
async def main():
    governor = AccountGovernor(Path(sys.argv[1]), 1)
    async with governor.lease():
        Path(sys.argv[2]).touch(mode=0o600)
        await asyncio.Event().wait()
asyncio.run(main())
'''
        child = subprocess.Popen([sys.executable, '-B', '-c', source, str(root), str(ready)],
            cwd=HERE, env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1', PYTHONPATH=str(HERE)),
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        waiter = None
        try:
            async def wait_ready():
                while not ready.exists():
                    assert child.poll() is None, child.stderr.read().decode()
                    await asyncio.sleep(0.01)

            await asyncio.wait_for(wait_ready(), 5)
            assert governor.snapshot()['active'] == 1
            acquired = asyncio.Event()

            async def acquire():
                async with governor.lease():
                    acquired.set()

            waiter = asyncio.create_task(acquire())
            await asyncio.sleep(0.08)
            assert not acquired.is_set()
            child.kill()
            child.wait(timeout=5)
            await asyncio.wait_for(waiter, 2)
            assert acquired.is_set()
            assert governor.snapshot()['active'] == 0
            assert 'active' not in json.loads((root / 'state.json').read_text())
        finally:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=5)
            child.stderr.close()
            if waiter is not None and not waiter.done():
                waiter.cancel()
                await asyncio.gather(waiter, return_exceptions=True)

    asyncio.run(scenario())


def test_accounts_do_not_share_capacity_cooldown_or_slots(root, tmp_path):
    async def scenario():
        clock = Clock()
        other_root = tmp_path / 'another-private-account'
        other_root.mkdir(mode=0o700)
        first = api().AccountGovernor(root, 4, clock=clock)
        second = api().AccountGovernor(other_root, 2, clock=clock)
        async with first.lease():
            first.rate_limited(60)
            first.rate_limited(60)
            async with second.lease() as lease:
                assert lease == {'effective_capacity': 2}
                assert second.snapshot() == dict(capacity=2, max_concurrency=2,
                    active=1, next_allowed_at=0.0, cooldown_remaining=0.0)
                assert first.snapshot()['active'] == 1
        report = json.dumps([first.snapshot(), second.snapshot(), first.succeeded()])
        assert str(root) not in report and root.name not in report
        assert other_root.name not in report

    asyncio.run(scenario())


def test_state_files_are_private_and_reopening_preserves_adaptation(root):
    clock = Clock()
    governor = api().AccountGovernor(root, 8, clock=clock)
    governor.rate_limited(100)
    governor.rate_limited(2)
    before = (root / 'state.json').read_bytes()
    locks = {path.name: path.stat().st_ino for path in root.glob('*.lock')}
    reopened = api().AccountGovernor(root, 8, clock=clock)
    assert reopened.snapshot() == dict(capacity=4, max_concurrency=8,
        active=0, next_allowed_at=1100.0, cooldown_remaining=100.0)
    assert (root / 'state.json').read_bytes() == before
    assert {path.name: path.stat().st_ino for path in root.glob('*.lock')} == locks
    for path in root.iterdir():
        metadata = path.stat()
        assert stat.S_ISREG(metadata.st_mode)
        assert stat.S_IMODE(metadata.st_mode) == 0o600
        assert metadata.st_uid == os.getuid()
    with pytest.raises(ValueError, match='^governor_capacity_mismatch$'):
        api().AccountGovernor(root, 12, clock=clock)
    assert (root / 'state.json').read_bytes() == before


@pytest.mark.parametrize('reason', ['stop', 'deadline'])
def test_mutex_queue_is_cooperative_without_threads(root, monkeypatch, reason):
    async def scenario():
        clock = Clock()
        stopped = False

        async def sleep(delay):
            nonlocal stopped
            await clock.sleep(delay)
            stopped = True

        def forbidden(*args, **kwargs):
            raise AssertionError('queue attempted to use a thread')

        monkeypatch.setattr(threading.Thread, 'start', forbidden)
        monkeypatch.setattr(asyncio, 'to_thread', forbidden)
        monkeypatch.setattr(asyncio.get_running_loop(), 'run_in_executor', forbidden)
        governor = api().AccountGovernor(root, 1, clock=clock, sleep=sleep)
        mutex = os.open(root / 'governor.lock', os.O_RDWR)
        fcntl.flock(mutex, fcntl.LOCK_EX)
        try:
            exception = api().GovernorStopped if reason == 'stop' else api().GovernorDeadlineExceeded
            kwargs = {'stop': lambda: stopped} if reason == 'stop' else {'deadline': 1000.03}
            with pytest.raises(exception):
                async with governor.lease(**kwargs):
                    pytest.fail('mutex was held by another instance')
            assert clock.sleeps
            if reason == 'deadline':
                assert clock.now == pytest.approx(1000.03)
        finally:
            os.close(mutex)
        assert governor.snapshot()['active'] == 0

    asyncio.run(scenario())


def test_waiter_observes_cooldown_extension(root):
    async def scenario():
        clock = Clock()
        other = api().AccountGovernor(root, 4, clock=clock)
        extended = False
        next_allowed = None

        async def sleep(delay):
            nonlocal extended, next_allowed
            await clock.sleep(delay)
            if not extended:
                extended = True
                next_allowed = other.rate_limited(0.3)['next_allowed_at']

        governor = api().AccountGovernor(root, 4, clock=clock, sleep=sleep)
        governor.rate_limited(0.2)
        async with governor.lease() as lease:
            assert clock.now == pytest.approx(next_allowed)
            assert lease == {'effective_capacity': 2}

    asyncio.run(scenario())


@pytest.mark.parametrize('mode', [0o755, 0o770])
def test_nonprivate_root_is_rejected_without_chmod(root, mode):
    root.chmod(mode)
    with pytest.raises(ValueError, match='^governor_root_invalid$'):
        api().AccountGovernor(root, 1)
    assert stat.S_IMODE(root.stat().st_mode) == mode
    assert list(root.iterdir()) == []


def test_missing_phase_parents_and_account_root_are_created_privately(tmp_path):
    root = tmp_path / 'phase' / 'transport-resources' / 'opaque-private-account'
    parent_mode = stat.S_IMODE(tmp_path.stat().st_mode)
    mask = os.umask(0)
    try:
        governor = api().AccountGovernor(root, 3)
        other = api().AccountGovernor(root, 3)
    finally:
        os.umask(mask)
    for directory in (root, root.parent, root.parent.parent):
        assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert stat.S_IMODE(tmp_path.stat().st_mode) == parent_mode
    governor.rate_limited(0)
    assert other.rate_limited(0)['capacity'] == 1


def test_invalid_capacity_does_not_create_missing_root(tmp_path):
    root = tmp_path / 'missing' / 'account'
    with pytest.raises(ValueError, match='^governor_capacity_invalid$'):
        api().AccountGovernor(root, 13)
    assert not root.parent.exists()


def test_root_must_not_be_a_symlink(root, tmp_path):
    link = tmp_path / 'link'
    link.symlink_to(root, target_is_directory=True)
    with pytest.raises(ValueError, match='^governor_root_invalid$'):
        api().AccountGovernor(link, 1)
    assert list(root.iterdir()) == []


@pytest.mark.parametrize('name', ['governor.lock', 'state.json', 'slot-0.lock'])
@pytest.mark.parametrize('fault', ['mode', 'symlink', 'hardlink', 'directory', 'owner'])
def test_unsafe_files_are_rejected_without_modifying_them(root, tmp_path, monkeypatch, name, fault):
    governor = api().AccountGovernor(root, 1)
    target = root / name
    original = target.read_bytes()
    outside = tmp_path / 'outside'
    outside.write_bytes(original)
    outside.chmod(0o600)
    if fault == 'mode':
        target.chmod(0o644)
    elif fault == 'owner':
        original_fstat = os.fstat
        inode = target.stat().st_ino

        def foreign_owner(fd):
            metadata = original_fstat(fd)
            if metadata.st_ino == inode:
                values = list(metadata)
                values[4] += 1
                return os.stat_result(values)
            return metadata

        monkeypatch.setattr(os, 'fstat', foreign_owner)
    else:
        target.unlink()
        if fault == 'symlink':
            target.symlink_to(outside)
        elif fault == 'hardlink':
            os.link(outside, target)
        else:
            target.mkdir(mode=0o700)
    with pytest.raises(ValueError, match='^governor_file_invalid$'):
        governor.snapshot()
    assert outside.read_bytes() == original
    if fault == 'mode':
        assert stat.S_IMODE(target.stat().st_mode) == 0o644


def test_foreign_root_owner_is_rejected(root, monkeypatch):
    uid = os.getuid()
    monkeypatch.setattr(os, 'getuid', lambda: uid + 1)
    with pytest.raises(ValueError, match='^governor_root_invalid$'):
        api().AccountGovernor(root, 1)
    assert list(root.iterdir()) == []


@pytest.mark.parametrize('payload', ['{', '[]', '{}', '{"capacity": NaN}'])
def test_invalid_json_state_is_not_silently_reset(root, payload):
    governor = api().AccountGovernor(root, 2)
    state = root / 'state.json'
    state.write_text(payload)
    with pytest.raises(ValueError, match='^governor_state_invalid$'):
        governor.rate_limited(1)
    with pytest.raises(ValueError, match='^governor_state_invalid$'):
        api().AccountGovernor(root, 2)
    assert state.read_text() == payload


def test_rate_wait_reports_other_jobs_cooldown_without_holding_slot_or_mutex(root):
    async def scenario():
        clock, waited = Clock(), []
        governor = api().AccountGovernor(root, 2, clock=clock, sleep=clock.sleep)
        other = api().AccountGovernor(root, 2, clock=clock)
        other.rate_limited(0.125)
        before = (root / 'state.json').read_bytes()

        def report(seconds):
            assert seconds > 0
            # Reentrant inspection also proves the callback runs outside the mutex.
            assert other.snapshot()['active'] == 0
            waited.append(seconds)

        async with governor.lease(on_rate_wait=report) as lease:
            assert lease == {'effective_capacity': 2}
            assert sum(waited) == pytest.approx(0.125)
            assert clock.now == pytest.approx(1000.125)
            before_inference = list(waited)
            clock.now += 100
            await asyncio.sleep(0)
            assert waited == before_inference
        assert (root / 'state.json').read_bytes() == before

    asyncio.run(asyncio.wait_for(scenario(), 2))


@pytest.mark.parametrize('queue', ['slot', 'mutex'])
def test_zero_rate_wait_budget_allows_normal_queuing_and_inference(root, queue):
    async def scenario():
        clock, waited = Clock(), []
        stack, mutex = AsyncExitStack(), None

        async def sleep(delay):
            nonlocal mutex
            assert delay == pytest.approx(0.05)
            assert not waited
            clock.now += 10
            await stack.aclose()
            if mutex is not None:
                os.close(mutex)
                mutex = None
            await asyncio.sleep(0)

        governor = api().AccountGovernor(root, 1, clock=clock, sleep=sleep)
        if queue == 'slot':
            await stack.enter_async_context(governor.lease())
        else:
            mutex = os.open(root / 'governor.lock', os.O_RDWR)
            fcntl.flock(mutex, fcntl.LOCK_EX)
        try:
            async with governor.lease(on_rate_wait=waited.append, max_rate_wait_s=0):
                assert clock.now == 1010
                clock.now += 100
                await asyncio.sleep(0)
                assert governor.snapshot()['active'] == 1
            assert waited == []
            assert governor.snapshot()['active'] == 0
        finally:
            if mutex is not None:
                os.close(mutex)
            await stack.aclose()

    asyncio.run(asyncio.wait_for(scenario(), 2))


@pytest.mark.parametrize('budget', [0, 0.03, 0.125])
@pytest.mark.parametrize('with_callback', [True, False])
def test_rate_wait_budget_caps_sleeps_and_preserves_an_active_lease(root, budget, with_callback):
    async def scenario():
        clock, waited = Clock(), []

        async def sleep(delay):
            remaining = 1000 + budget - clock.now
            assert delay <= remaining or delay == pytest.approx(remaining)
            assert governor.snapshot()['active'] == 1
            await clock.sleep(delay)

        governor = api().AccountGovernor(root, 2, clock=clock, sleep=sleep)
        async with governor.lease():
            governor.rate_limited(10)
            before = (root / 'state.json').read_bytes()
            with pytest.raises(api().GovernorRateWaitExhausted) as caught:
                async with governor.lease(max_rate_wait_s=budget,
                        on_rate_wait=waited.append if with_callback else None):
                    pytest.fail('exhausted rate-wait budget dispatched a call')
            assert caught.value.code == 'governor_rate_wait_exhausted'
            assert str(caught.value) == 'governor_rate_wait_exhausted'
            assert clock.now == pytest.approx(1000 + budget)
            assert sum(waited) == pytest.approx(budget if with_callback else 0)
            assert governor.snapshot()['active'] == 1
            assert (root / 'state.json').read_bytes() == before
            await asyncio.sleep(0)
        assert governor.snapshot()['active'] == 0
        if budget == 0:
            assert clock.sleeps == []

    asyncio.run(asyncio.wait_for(scenario(), 2))


@pytest.mark.parametrize('budget', [0.03, 0.1, 0.125])
def test_rate_wait_can_finish_exactly_at_budget_and_then_dispatch(root, budget):
    async def scenario():
        clock, waited = Clock(), []
        governor = api().AccountGovernor(root, 1, clock=clock, sleep=clock.sleep)
        governor.rate_limited(budget)
        async with governor.lease(on_rate_wait=waited.append, max_rate_wait_s=budget):
            assert clock.now == pytest.approx(1000 + budget)
            assert sum(waited) == pytest.approx(budget)
            clock.now += 10
            await asyncio.sleep(0)
        assert sum(waited) == pytest.approx(budget)

    asyncio.run(asyncio.wait_for(scenario(), 2))


def test_rate_wait_excludes_slot_queue_before_and_after_cooldown(root):
    async def scenario():
        clock, waited = Clock(), []
        stack = AsyncExitStack()

        async def sleep(delay):
            assert governor.snapshot()['active'] == 1
            if clock.now == 1000:
                clock.now += 0.25
                other.rate_limited(0.125)
            elif clock.now < 1000.375:
                await clock.sleep(delay)
            else:
                clock.now += 0.5
                await stack.aclose()
            await asyncio.sleep(0)

        governor = api().AccountGovernor(root, 1, clock=clock, sleep=sleep)
        other = api().AccountGovernor(root, 1, clock=clock)
        async with stack:
            await stack.enter_async_context(other.lease())
            async with governor.lease(on_rate_wait=waited.append, max_rate_wait_s=0.125):
                assert clock.now == 1000.875
                assert sum(waited) == pytest.approx(0.125)
        assert governor.snapshot()['active'] == 0

    asyncio.run(asyncio.wait_for(scenario(), 2))


def test_rate_wait_cooldown_extension_does_not_reset_allowance(root):
    async def scenario():
        clock, waited = Clock(), []
        other = api().AccountGovernor(root, 2, clock=clock)

        async def sleep(delay):
            await clock.sleep(delay)
            if len(clock.sleeps) == 1:
                other.rate_limited(1)

        governor = api().AccountGovernor(root, 2, clock=clock, sleep=sleep)
        other.rate_limited(0.1)
        with pytest.raises(api().GovernorRateWaitExhausted):
            async with governor.lease(on_rate_wait=waited.append, max_rate_wait_s=0.125):
                pytest.fail('extended cooldown bypassed the rate-wait budget')
        assert sum(waited) == pytest.approx(0.125)
        assert clock.now == 1000.125
        assert governor.snapshot()['active'] == 0
        assert other.snapshot()['next_allowed_at'] > clock.now

    asyncio.run(asyncio.wait_for(scenario(), 2))


def test_caller_can_accumulate_rate_wait_across_lease_attempts(root):
    async def scenario():
        clock, question_waited = Clock(), 1.0
        governor = api().AccountGovernor(root, 2, clock=clock, sleep=clock.sleep)
        other = api().AccountGovernor(root, 2, clock=clock)

        def report(seconds):
            nonlocal question_waited
            question_waited += seconds

        other.rate_limited(0.125)
        async with governor.lease(on_rate_wait=report, max_rate_wait_s=1.25 - question_waited):
            pass
        assert question_waited == pytest.approx(1.125)
        other.rate_limited(1)
        with pytest.raises(api().GovernorRateWaitExhausted):
            async with governor.lease(on_rate_wait=report, max_rate_wait_s=1.25 - question_waited):
                pytest.fail('prior attempts were not deducted by the caller')
        assert question_waited == pytest.approx(1.25)
        # This lease's budget is not an account-wide ban on other questions.
        clock.now = other.snapshot()['next_allowed_at']
        async with other.lease(max_rate_wait_s=0):
            assert other.snapshot()['active'] == 1

    asyncio.run(asyncio.wait_for(scenario(), 2))


def test_rate_wait_reports_actual_oversleep_and_rejects_dispatch(root):
    async def scenario():
        clock, waited, requested = Clock(), [], []

        async def sleep(delay):
            requested.append(delay)
            clock.now += 0.25
            await asyncio.sleep(0)

        governor = api().AccountGovernor(root, 1, clock=clock, sleep=sleep)
        governor.rate_limited(1)
        with pytest.raises(api().GovernorRateWaitExhausted):
            async with governor.lease(on_rate_wait=waited.append, max_rate_wait_s=0.125):
                pytest.fail('scheduler oversleep exceeded the allowance before dispatch')
        assert waited == [0.25]
        assert len(requested) == 1 and requested[0] <= 0.125
        assert governor.snapshot()['active'] == 0

    asyncio.run(asyncio.wait_for(scenario(), 2))


def test_rate_wait_does_not_charge_time_after_known_cooldown_expires(root):
    async def scenario():
        clock, waited = Clock(), []

        async def sleep(delay):
            clock.now += 0.25
            await asyncio.sleep(0)

        governor = api().AccountGovernor(root, 1, clock=clock, sleep=sleep)
        governor.rate_limited(0.125)
        async with governor.lease(on_rate_wait=waited.append, max_rate_wait_s=0.125):
            assert clock.now == 1000.25
            assert waited == [0.125]

    asyncio.run(asyncio.wait_for(scenario(), 2))


@pytest.mark.parametrize('reason', ['stop', 'deadline', 'cancel'])
def test_partial_rate_wait_is_reported_when_wait_is_interrupted(root, reason):
    async def scenario():
        clock, waited, stopped = Clock(), [], False

        async def sleep(delay):
            nonlocal stopped
            await clock.sleep(0.015625)
            if reason == 'cancel':
                raise asyncio.CancelledError
            stopped = True

        governor = api().AccountGovernor(root, 1, clock=clock, sleep=sleep)
        governor.rate_limited(1)
        exception = {'stop': api().GovernorStopped, 'deadline': api().GovernorDeadlineExceeded,
                     'cancel': asyncio.CancelledError}[reason]
        kwargs = {'deadline': 1000.015625} if reason == 'deadline' else {'stop': lambda: stopped}
        with pytest.raises(exception):
            async with governor.lease(on_rate_wait=waited.append, max_rate_wait_s=1, **kwargs):
                pytest.fail('interrupted rate wait was dispatched')
        assert waited == [0.015625]
        assert governor.snapshot()['active'] == 0

    asyncio.run(asyncio.wait_for(scenario(), 2))


def test_rate_wait_callback_failure_leaves_no_slot(root):
    async def scenario():
        clock = Clock()
        governor = api().AccountGovernor(root, 1, clock=clock, sleep=clock.sleep)
        governor.rate_limited(1)

        def report(seconds):
            assert governor.snapshot()['active'] == 0
            raise RuntimeError('budget accounting failed')

        with pytest.raises(RuntimeError, match='^budget accounting failed$'):
            async with governor.lease(on_rate_wait=report):
                pytest.fail('callback failure dispatched a call')
        assert governor.snapshot()['active'] == 0

    asyncio.run(asyncio.wait_for(scenario(), 2))


@pytest.mark.parametrize('budget', [-1, float('nan'), float('inf'), True, '1'])
def test_invalid_rate_wait_budget_is_rejected_without_dispatch(root, budget):
    async def scenario():
        governor = api().AccountGovernor(root, 1)
        with pytest.raises(ValueError, match='^governor_rate_wait_invalid$'):
            async with governor.lease(max_rate_wait_s=budget):
                pytest.fail('invalid rate-wait allowance dispatched a call')
        assert governor.snapshot()['active'] == 0

    asyncio.run(asyncio.wait_for(scenario(), 2))


def test_cooldown_reports_once_per_second_with_a_final_partial_wait(root):
    async def scenario():
        clock, waited = Clock(), []
        governor = api().AccountGovernor(root, 1, clock=clock, sleep=clock.sleep)
        governor.rate_limited(3.25)

        def report(seconds):
            assert governor.snapshot()['active'] == 0
            waited.append(seconds)

        async with governor.lease(on_rate_wait=report):
            assert clock.now == 1003.25
        assert clock.sleeps == [1.0, 1.0, 1.0, 0.25]
        assert waited == [1.0, 1.0, 1.0, 0.25]

    asyncio.run(asyncio.wait_for(scenario(), 2))


def test_cooldown_observes_cooperative_stop_within_one_second(root):
    async def scenario():
        clock, waited, stopped = Clock(), [], False
        sleeping = asyncio.Event()

        async def stop_during_sleep():
            nonlocal stopped
            await sleeping.wait()
            stopped = True

        async def sleep(delay):
            assert governor.snapshot()['active'] == 0
            sleeping.set()
            await clock.sleep(delay)

        governor = api().AccountGovernor(root, 1, clock=clock, sleep=sleep)
        governor.rate_limited(30)
        stopper = asyncio.create_task(stop_during_sleep())
        try:
            with pytest.raises(api().GovernorStopped):
                async with governor.lease(stop=lambda: stopped, on_rate_wait=waited.append):
                    pytest.fail('stopped cooldown dispatched a call')
            assert clock.sleeps == [1.0]
            assert clock.now - 1000 <= 1.0
            assert waited == [1.0]
            assert governor.snapshot()['active'] == 0
        finally:
            stopper.cancel()
            await asyncio.gather(stopper, return_exceptions=True)

    asyncio.run(asyncio.wait_for(scenario(), 2))


@pytest.mark.parametrize('budget, deadline, expected_sleeps, reason', [
    (1.25, None, [1.0, 0.25], 'budget'),
    (1.25, 1000.75, [0.75], 'deadline'),
    (0.25, 1001.5, [0.25], 'budget'),
])
def test_one_second_cooldown_is_clipped_to_remaining_budget_and_deadline(
        root, budget, deadline, expected_sleeps, reason):
    async def scenario():
        clock, waited = Clock(), []
        governor = api().AccountGovernor(root, 1, clock=clock, sleep=clock.sleep)
        governor.rate_limited(30)
        exception = api().GovernorRateWaitExhausted if reason == 'budget' else api().GovernorDeadlineExceeded
        with pytest.raises(exception):
            async with governor.lease(on_rate_wait=waited.append,
                    max_rate_wait_s=budget, deadline=deadline):
                pytest.fail('cooldown dispatched beyond the budget or deadline')
        assert clock.sleeps == expected_sleeps
        assert waited == expected_sleeps
        assert governor.snapshot()['active'] == 0

    asyncio.run(asyncio.wait_for(scenario(), 2))

