"""Real App executor, journals and private retention, with fake inference."""

import asyncio
import json

import pytest

from src.sa.article_review_failures import ReviewFailure
from src.sa.article_review_governor import AccountGovernor
from src.sa.article_review_rate_limit import RateRejection
from src.sa.article_review_route import ReviewUnavailable
from tests.test_sa_article_review_completion_executor import one_article_scope, with_complete_answer
from tests.test_sa_article_review_executor import setup, batch_case, private_config, policy
from tests.test_sa_article_review_rate_recovery import Clock


def reject(*, status=429, code='rate_limited', delay=0.0, cleanup=True):
    return ReviewUnavailable('review_transport_failed', failure=ReviewFailure(
        kind='http', http_status=status, cleanup_confirmed=True if cleanup else None,
        rate_rejection=RateRejection(reason=code, retry_after_s=delay)))


def archives(executor, step):
    from src.sa.article_review_transport_journal import read_private_attempts
    return list(read_private_attempts(executor.assets, step['transport_archive']))


def configure(batch_case, *, retry_enabled=True):
    executor, fake, bid = setup(batch_case, scope=one_article_scope(), kind='background',
        selected_policy=policy(completion={'version': '1', 'max_repairs': 2},
            transport_retry_enabled=retry_enabled, api_concurrency=4))
    clock = Clock()
    executor.governor_factory = lambda path, capacity: AccountGovernor(path, capacity, clock=clock, sleep=clock.sleep)
    return executor, fake, bid, clock


def test_429_then_success_same_request_without_repair(batch_case):
    executor, fake, bid, clock = configure(batch_case)
    original, requests = fake.run, []
    async def run(**kwargs):
        requests.append(kwargs['request'])
        if len(requests) == 1:
            raise reject(delay=3)
        return await original(**kwargs)
    fake.run = run
    state = asyncio.run(executor.run(bid))
    assert state['state'] == 'completed', state
    assert len(requests) == 3 and state['usage']['calls'] == 2
    assert requests[0] == requests[1]
    assert requests[1]['completion']['round'] == 0
    step = state['steps']['dossier:a000']
    assert len(step['completion_rounds']) == 1
    expected = dict(physical_calls=2, retries=1, rate_retries=1, overload_retries=0,
        http_429=1, rate_rejections=1, overload_rejections=0, wait_seconds=3.0,
        rate_wait_seconds=3.0, overload_wait_seconds=0.0, answer_responses=1, capacity=4, exhausted=False)
    assert {k: step['transport'][k] for k in expected} == expected
    assert step['transport']['history'] == [dict(category='rate', http_status=429, ordinal=1,
        delay_seconds=3.0, waited_seconds=3.0, status='sent')]
    assert sum(clock.waits) == 3
    records = archives(executor, step)
    ends = [r['event']['status'] for r in records if r['event']['kind'] == 'attempt_end']
    assert ends == ['rate_limited', 'completed']
    assert len({r['request_sha256'] for r in records}) == 1
    assert b'synthetic-key' not in b''.join(r.get('data', b'') for r in records)
    assert state['usage']['unknown_calls'] == 0


def test_rate_exhausted_is_operational_and_never_a_model_answer(batch_case):
    executor, fake, bid, _ = configure(batch_case)
    calls = []
    async def run(**kwargs):
        calls.append(kwargs)
        raise reject()
    fake.run = run
    state = asyncio.run(executor.run(bid))
    assert len(calls) == 7
    step = state['steps']['dossier:a000']
    assert step['completion_stop'] == 'rate_limited'
    assert step['failure_domain'] == 'operational'
    assert not step.get('completion_rounds')
    assert step['transport']['retries'] == 6
    assert step['transport']['http_429'] == 7
    assert step['transport']['answer_responses'] == 0
    assert step['transport']['capacity'] == 1
    assert step['transport']['exhausted']
    assert state['usage']['input_tokens'] == state['usage']['output_tokens'] == 0
    assert state['usage']['unknown_calls'] == 0


def test_wait_bound_including_previous_rounds(batch_case):
    executor, fake, bid, clock = configure(batch_case)
    calls = []
    async def run(**kwargs):
        calls.append(kwargs)
        raise reject(delay=600)
    fake.run = run
    state = asyncio.run(executor.run(bid))
    assert len(calls) == 2
    assert sum(clock.waits) == 600
    assert state['steps']['dossier:a000']['completion_stop'] == 'rate_limited'


@pytest.mark.parametrize('error', [TimeoutError(), reject(status=500), reject(status=503),
    reject(status=401), reject(code='billing_or_quota'), reject(code='partial_response'), reject(cleanup=False)])
def test_no_retry_for_ambiguous_errors_quota_or_unclosed_transport(batch_case, error):
    executor, fake, bid, _ = configure(batch_case)
    calls = []
    async def run(**kwargs):
        calls.append(kwargs)
        raise error
    fake.run = run
    state = asyncio.run(executor.run(bid))
    assert len(calls) == 1
    assert state['state'] == 'interrupted'
    assert state['steps']['dossier:a000']['failure_domain'] == 'operational'
    assert state['steps']['dossier:a000']['transport']['retries'] == 0


def test_content_repairs_and_transport_retries_are_independent(batch_case):
    executor, fake, bid, _ = configure(batch_case)
    with_complete_answer(executor, fake)
    original, seen, requests = fake.run, set(), []
    async def run(**kwargs):
        request = kwargs['request']
        requests.append(request)
        key = (request['stage'], request['completion']['round'])
        if key not in seen:
            seen.add(key)
            raise reject()
        return await original(**kwargs)
    fake.run = run
    state = asyncio.run(executor.run(bid))
    assert state['state'] == 'completed', state
    assert len(requests) == 6 and state['usage']['calls'] == 3
    step = state['steps']['dossier:a000']
    assert len(step['completion_rounds']) == 2
    assert step['transport']['retries'] == 2
    assert step['transport']['answer_responses'] == 2
    assert 'transport_archive' not in json.dumps(requests)


def test_cancelled_inference_retains_partial_response_and_no_retry(batch_case):
    from src.sa.article_review_executor import execution_state
    from src.sa.article_review_transport_archive import observe_payload
    executor, fake, bid, _ = configure(batch_case)
    async def run(**kwargs):
        observe_payload('sdk', {'delta': 'partial text', 'access_token': 'hidden'})
        raise asyncio.CancelledError()
    fake.run = run
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(executor.run(bid))
    state = execution_state(executor.store, bid)
    step = state['steps']['dossier:a000']
    assert step['transport']['physical_calls'] == 1 and step['transport']['retries'] == 0
    records = archives(executor, step)
    assert records[-1]['event']['status'] == 'interrupted'
    body = b''.join(r.get('data', b'') for r in records)
    assert b'partial text' in body and b'hidden' not in body


def test_six_resends_are_shared_with_a_later_content_repair(batch_case):
    executor, fake, bid, _ = configure(batch_case)
    with_complete_answer(executor, fake)
    original, calls = fake.run, []
    async def run(**kwargs):
        calls.append(kwargs['request'])
        if len(calls) <= 5 or kwargs['request']['completion']['round'] == 1:
            raise reject()
        return await original(**kwargs)
    fake.run = run
    state = asyncio.run(executor.run(bid))
    step = state['steps']['dossier:a000']
    assert len(calls) == 8 and state['usage']['calls'] == 1
    assert step['transport']['physical_calls'] == 8
    assert state['token_reservations'][step['batch_id']]['batch_charge_refunded']
    assert len(step['completion_rounds']) == 1
    assert step['transport']['retries'] == 6 and step['transport']['answer_responses'] == 1
    assert step['completion_stop'] == 'rate_limited'


def test_archive_write_failure_is_operational_and_never_resent(batch_case, monkeypatch):
    from src.sa.article_review_transport_archive import AttemptCapture
    executor, fake, bid, _ = configure(batch_case)
    original = AttemptCapture._emit
    def broken(self, event, data=None):
        if event['kind'] == 'raw_chunk' and event['source'] == 'result':
            self.failed = True
        return original(self, event, data)
    monkeypatch.setattr(AttemptCapture, '_emit', broken)
    state = asyncio.run(executor.run(bid))
    assert fake.calls == ['dossier']
    assert state['errors']['dossier:a000'] == 'review_transport_archive_failed'
    step = state['steps']['dossier:a000']
    assert step['failure_domain'] == 'operational' and step['transport']['retries'] == 0


@pytest.mark.parametrize('mixed', [False, True])
def test_old_unmeasured_transport_is_not_presented_as_zero(batch_case, mixed):
    from src.sa.article_review_executor import _change
    from src.sa.article_review_reader import read_review
    executor, fake, bid, _ = configure(batch_case)
    asyncio.run(executor.run(bid))
    def legacy(state, conn):
        for key, step in state['steps'].items():
            if not mixed or key.startswith('dossier:'):
                step.pop('transport', None)
    _change(executor.store, bid, executor.clock(), legacy)
    page = read_review(executor.store.db_path, batch_id=bid, assets=executor.assets)
    assert page['status'] == 'ok'
    if mixed:
        assert page['transport']['unmeasured_stages'] == 1
        assert page['transport']['physical_calls'] == 1
    else:
        assert page['transport'] is None
    assert 'transport_archive' not in json.dumps(page)


def test_pending_inference_is_never_timed_by_the_rate_retry_loop(batch_case):
    executor, fake, bid, clock = configure(batch_case)
    original, calls = fake.run, []
    async def scenario():
        started, finish = asyncio.Event(), asyncio.Event()
        async def delayed(**kwargs):
            calls.append(kwargs['request'])
            started.set()
            await finish.wait()
            return await original(**kwargs)
        fake.run = delayed
        task = asyncio.create_task(executor.run(bid))
        await started.wait()
        for _ in range(5):
            await asyncio.sleep(0)
        assert len(calls) == 1 and not clock.waits and not task.done()
        finish.set()
        result = await task
        assert result['state'] == 'completed'
        assert all(step['transport']['retries'] == 0 for step in result['steps'].values())
    asyncio.run(scenario())
