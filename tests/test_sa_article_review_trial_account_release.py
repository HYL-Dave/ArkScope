"""Real file-lock contention must not orphan a normally completed lease."""

import asyncio
from contextlib import contextmanager
import fcntl
from functools import partial
import hashlib
import os
import threading
import time

import pytest

from tools.dev.sa_review_trial.accounts import AccountGate


KEY = hashlib.sha256(b'release-contention-fixture').hexdigest()


@contextmanager
def held_mutex(root, seconds=None):
    fd = os.open(root / (KEY + '.lock'), os.O_RDWR)
    timer = None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if seconds is not None:
            timer = threading.Timer(seconds, fcntl.flock, args=(fd, fcntl.LOCK_UN))
            timer.start()
        yield
    finally:
        if timer is not None:
            timer.join()
        os.close(fd)


def test_release_waits_for_mutex_held_longer_than_five_seconds(tmp_path):
    gate = AccountGate.create(tmp_path / 'gate', {KEY: 1})

    async def execute():
        lease_context = gate.lease(KEY, 'P1/A1', deadline=time.monotonic() + 5)
        lease = await lease_context.__aenter__()
        lease.complete()
        with held_mutex(gate.root, 6.5):
            started = time.monotonic()
            await lease_context.__aexit__(None, None, None)
            assert time.monotonic() - started >= 6
        async with gate.lease(KEY, 'P2/A1', deadline=time.monotonic() + 5) as next_lease:
            next_lease.complete()

    asyncio.run(execute())
    state = gate.inspect(KEY)
    assert state['quarantined'] is False
    assert state['slots'] == [{'state': 'idle', 'owner': None}]
    assert [event['event'] for event in state['events']] == [
        'acquired', 'released', 'acquired', 'released']


def test_injected_release_timeout_leaves_active_then_quarantines(tmp_path, monkeypatch):
    gate = AccountGate.create(tmp_path / 'gate', {KEY: 1})
    monkeypatch.setattr(gate, '_release', partial(gate._release, timeout_s=.05))

    async def execute():
        lease_context = gate.lease(KEY, 'P1/A1', deadline=time.monotonic() + 5)
        lease = await lease_context.__aenter__()
        lease.complete()
        with held_mutex(gate.root):
            with pytest.raises(ValueError, match='^trial_account_wait_expired$'):
                await lease_context.__aexit__(None, None, None)
            state = gate.inspect(KEY)
            assert state['quarantined'] is False
            assert state['slots'][0]['state'] == 'active'
            assert [event['event'] for event in state['events']] == ['acquired']
        other = AccountGate.open(gate.root, {KEY: 1})
        with pytest.raises(ValueError, match='^trial_account_quarantined$'):
            async with other.lease(KEY, 'P2/A1', deadline=time.monotonic() + 5):
                pytest.fail('timed-out release was silently reclaimed')

    asyncio.run(execute())
    state = gate.inspect(KEY)
    assert state['quarantined'] is True
    assert state['slots'][0]['state'] == 'active'
    assert [event['event'] for event in state['events']] == ['acquired', 'orphan']


def test_lock_tries_after_event_loop_delay_when_mutex_is_now_free(tmp_path):
    gate = AccountGate.create(tmp_path / 'gate', {KEY: 1})
    fd = os.open(gate.root / (KEY + '.lock'), os.O_RDWR)

    async def execute():
        with held_mutex(gate.root, .02):
            started = time.monotonic()
            asyncio.get_running_loop().call_soon(time.sleep, .12)
            await gate._lock(fd, started + .04)
            assert time.monotonic() - started >= .1
        competing = os.open(gate.root / (KEY + '.lock'), os.O_RDWR)
        try:
            with pytest.raises(BlockingIOError):
                fcntl.flock(competing, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(competing)

    try:
        asyncio.run(execute())
    finally:
        os.close(fd)


def test_release_recovers_after_event_loop_delay(tmp_path, monkeypatch):
    gate = AccountGate.create(tmp_path / 'gate', {KEY: 1})
    monkeypatch.setattr(gate, '_release', partial(gate._release, timeout_s=.04))

    async def execute():
        lease_context = gate.lease(KEY, 'P1/A1', deadline=time.monotonic() + 5)
        lease = await lease_context.__aenter__()
        lease.complete()
        with held_mutex(gate.root, .02):
            asyncio.get_running_loop().call_soon(time.sleep, .12)
            await lease_context.__aexit__(None, None, None)

    asyncio.run(execute())
    state = gate.inspect(KEY)
    assert state['quarantined'] is False
    assert state['slots'] == [{'state': 'idle', 'owner': None}]
    assert [event['event'] for event in state['events']] == ['acquired', 'released']


def test_late_mutex_acquisition_does_not_admit_an_expired_lease(tmp_path):
    gate = AccountGate.create(tmp_path / 'gate', {KEY: 1})

    async def execute():
        with held_mutex(gate.root, .02):
            asyncio.get_running_loop().call_soon(time.sleep, .12)
            with pytest.raises(ValueError, match='^trial_account_wait_expired$'):
                async with gate.lease(KEY, 'P1/A1', deadline=time.monotonic() + .04):
                    pytest.fail('late final mutex attempt admitted an expired lease')

    asyncio.run(execute())
    state = gate.inspect(KEY)
    assert state['quarantined'] is False
    assert state['slots'] == [{'state': 'idle', 'owner': None}]
    assert state['events'] == []
