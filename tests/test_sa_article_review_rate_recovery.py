"""Explicit rejection policy and per-account resource adaptation, offline."""

import asyncio
from datetime import datetime, timezone
from email.utils import format_datetime

import pytest

from src.sa.article_review_rate_limit import rate_limit_rejection, retry_delay
from src.sa.article_review_governor import AccountGovernor, GovernorRateWaitExhausted


@pytest.mark.parametrize('status,body,expected', [
    (429, {'error': {'type': 'rate_limit_error'}}, True),
    (400, {'error': {'code': 'rate_limit_exceeded'}}, True),
    (409, {'error': {'code': 'too_many_requests'}}, True),
    (500, {'error': {'type': 'rate_limit_error'}}, False),
    (503, {}, False), (401, {}, False), (400, {}, False),
    (429, {'error': {'code': 'insufficient_quota'}}, False),
    (429, {'error': {'message': 'monthly spend limit reached'}}, False),
    (429, {'output': [{'type': 'reasoning'}]}, False),
    (429, {'usage': {'output_tokens': 1}}, False),
    (429, {'usage': {'input_tokens': 1}}, False),
    (429, {'status': 'in_progress'}, False),
])
def test_only_definite_rejections(status, body, expected):
    result = rate_limit_rejection(status, body, {}, now=1000)
    assert bool(result and result.retryable) is expected


@pytest.mark.parametrize('headers,expected', [
    ({'retry-after': '17.5'}, 17.5), ({'retry-after-ms': '250'}, 0.25),
    ({'Retry-After': '12'}, 12),
    ({'retry-after': format_datetime(datetime.fromtimestamp(1020, timezone.utc))}, 20),
    ({'retry-after': 'nan'}, None), ({'retry-after': '-1'}, None),
    ({'retry-after': 'garbage'}, None),
])
def test_retry_after(headers, expected):
    signal = rate_limit_rejection(429, {}, headers, now=1000)
    assert signal.retry_after_s == expected
    assert retry_delay(signal, 0, jitter=lambda: 0) == (expected if expected is not None else 2)


class Clock:
    def __init__(self):
        self.now = 1000.0
        self.waits = []

    def __call__(self):
        return self.now

    async def sleep(self, seconds):
        self.waits.append(seconds)
        self.now += seconds
        await asyncio.sleep(0)


def test_account_cooldown_halves_and_gradually_recovers(tmp_path):
    asyncio.run(_account_cooldown(tmp_path))


async def _account_cooldown(tmp_path):
    clock = Clock()
    first = AccountGovernor(tmp_path / 'account', 4, clock=clock, sleep=clock.sleep)
    second = AccountGovernor(tmp_path / 'account', 4, clock=clock, sleep=clock.sleep)
    assert first.rate_limited(5)['capacity'] == 4
    assert second.rate_limited(8)['capacity'] == 2
    waited = []
    async with first.lease(on_rate_wait=waited.append, max_rate_wait_s=900) as info:
        assert info['effective_capacity'] == 2
        assert clock.now == 1008
        assert second.snapshot()['active'] == 1
    assert sum(waited) == 8
    assert second.snapshot()['active'] == 0
    assert first.succeeded()['capacity'] == 2
    clock.now += 60
    assert second.succeeded()['capacity'] == 3
    assert first.succeeded()['capacity'] == 3
    clock.now += 60
    assert first.succeeded()['capacity'] == 4


def test_rate_wait_bound_does_not_dispatch_or_hold_slot(tmp_path):
    asyncio.run(_rate_wait_bound(tmp_path))


async def _rate_wait_bound(tmp_path):
    clock = Clock()
    governor = AccountGovernor(tmp_path / 'account', 4, clock=clock, sleep=clock.sleep)
    governor.rate_limited(1000)
    waited = []
    with pytest.raises(GovernorRateWaitExhausted):
        async with governor.lease(on_rate_wait=waited.append, max_rate_wait_s=900):
            pytest.fail('must not dispatch')
    assert sum(waited) == 900
    assert governor.snapshot()['active'] == 0
