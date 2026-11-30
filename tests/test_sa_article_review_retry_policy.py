"""Opt-in refusal retries through the real owner and retained evidence."""

import asyncio
import json

import pytest

from src.sa.article_review_attempt_runner import empty_counts
from src.sa.article_review_batches import BatchPolicy
from src.sa.article_review_failures import ReviewFailure
from src.sa.article_review_rate_limit import OverloadRejection, overload_rejection, overload_delay, OVERLOAD_DELAYS
from src.sa.article_review_route import ReviewUnavailable
from tests.test_sa_article_review_attempt_executor import configure, reject, archives
from tests.test_sa_article_review_executor import batch_case, private_config, policy


def overload(delay=0.0, *, cleanup=True, partial=False):
    return ReviewUnavailable('review_transport_failed', failure=ReviewFailure(kind='http', http_status=529,
        cleanup_confirmed=True if cleanup else None,
        overload_rejection=OverloadRejection(reason='partial_response' if partial else 'overloaded',
                                             retry_after_s=delay)))


def test_policy_missing_flag_means_off_and_flag_is_strict():
    old = policy().model_dump(mode='json')
    old.pop('transport_retry_enabled')
    assert BatchPolicy.model_validate_json(json.dumps(old)).transport_retry_enabled is False
    for bad in (1, 'true', None):
        with pytest.raises(ValueError):
            BatchPolicy.model_validate_json(json.dumps({**old, 'transport_retry_enabled': bad}))


@pytest.mark.parametrize('error', [reject(), overload()])
def test_default_off_preserves_completed_a_and_manual_resume(error, batch_case):
    from src.sa.article_review_reader import read_review
    executor, fake, bid, clock = configure(batch_case, retry_enabled=False)
    original, calls = fake.run, []
    async def run(**kw):
        calls.append(kw['request'])
        if len(calls) == 2:
            raise error
        return await original(**kw)
    fake.run = run
    state = asyncio.run(executor.run(bid))
    assert len(calls) == 2 and not clock.waits
    assert state['steps']['dossier:a000']['state'] == 'validated'
    pending = next(s for s in state['steps'].values() if s['state'] == 'transport_pending')
    assert not pending.get('completion_rounds')
    assert pending['transport']['answer_responses'] == 0
    assert state['usage']['unknown_calls'] == 0
    page = read_review(executor.store.db_path, batch_id=bid, assets=executor.assets)
    assert page['transport_retry']['enabled'] is False
    assert page['rows'][0]['failure_category'] in {'rate_rejected', 'overload_rejected'}
    executor.resume(bid, request_id='known-refusal-resume')
    state = asyncio.run(executor.run(bid))
    assert state['state'] == 'completed', state
    assert len(calls) == 3 and calls[1] == calls[2]
    assert state['steps']['dossier:a000']['transport']['physical_calls'] == 1


def test_overload_succeeds_same_request_without_repair(batch_case):
    executor, fake, bid, clock = configure(batch_case)
    original, calls = fake.run, []
    async def run(**kw):
        calls.append(kw['request'])
        if len(calls) == 1:
            raise overload(delay=19)
        return await original(**kw)
    fake.run = run
    state = asyncio.run(executor.run(bid))
    assert state['state'] == 'completed', state
    step = state['steps']['dossier:a000']
    assert calls[0] == calls[1]
    assert sum(clock.waits) == 19
    assert len(step['completion_rounds']) == 1
    assert step['transport']['overload_retries'] == 1 and step['transport']['rate_retries'] == 0
    assert [r['event']['status'] for r in archives(executor, step)
        if r['event']['kind'] == 'attempt_end'] == ['overloaded', 'completed']


def test_overload_ten_resends_with_approved_table(batch_case):
    executor, fake, bid, clock = configure(batch_case)
    calls = []
    async def run(**kw):
        calls.append(kw['request'])
        raise overload()
    fake.run = run
    state = asyncio.run(executor.run(bid))
    step = state['steps']['dossier:a000']
    assert len(calls) == 11
    assert step['state'] == 'transport_pending'
    assert step['completion_stop'] == 'overloaded'
    assert step['transport']['overload_retries'] == 10
    assert step['transport']['rate_retries'] == 0
    assert step['transport']['exhausted']
    assert sum(clock.waits) == sum(OVERLOAD_DELAYS) == 1355
    assert [r['delay_seconds'] for r in step['transport']['history']] == list(OVERLOAD_DELAYS)
    assert len(step.get('completion_rounds', [])) == 0 and state['usage']['unknown_calls'] == 0


def test_overload_retry_after_cannot_be_shortened_to_fit_budget(batch_case):
    executor, fake, bid, clock = configure(batch_case)
    calls = []
    async def run(**kw):
        calls.append(kw)
        raise overload(delay=1000)
    fake.run = run
    state = asyncio.run(executor.run(bid))
    assert len(calls) == 2 and sum(clock.waits) == 1000
    assert state['steps']['dossier:a000']['transport']['exhausted']


def test_rate_and_overload_budgets_are_independent(batch_case):
    executor, fake, bid, clock = configure(batch_case)
    original, calls = fake.run, []
    async def run(**kw):
        calls.append(kw['request'])
        if len(calls) == 1:
            raise reject(delay=800)
        if len(calls) == 2:
            raise overload(delay=1000)
        return await original(**kw)
    fake.run = run
    state = asyncio.run(executor.run(bid))
    assert state['state'] == 'completed', state
    counts = state['steps']['dossier:a000']['transport']
    assert counts['rate_wait_seconds'] == 800
    assert counts['overload_wait_seconds'] == 1000
    assert counts['retries'] == 2 and sum(clock.waits) == 1800
    assert len(state['steps']['dossier:a000']['completion_rounds']) == 1


@pytest.mark.parametrize('error', [overload(cleanup=False), overload(partial=True), reject(status=503)])
def test_incomplete_or_other_5xx_are_never_resent(error, batch_case):
    executor, fake, bid, clock = configure(batch_case)
    calls = []
    async def run(**kw):
        calls.append(kw)
        raise error
    fake.run = run
    state = asyncio.run(executor.run(bid))
    assert len(calls) == 1 and not clock.waits
    assert state['steps']['dossier:a000']['state'] == 'interrupted'


def test_partial_capture_prevents_retry_even_with_typed_rejection(batch_case):
    from src.sa.article_review_transport_archive import _CURRENT
    executor, fake, bid, clock = configure(batch_case)
    calls = []
    async def run(**kw):
        calls.append(kw)
        capture = _CURRENT.get()
        capture.http_available = True
        capture.raw('http', b'incomplete body')
        raise overload()
    fake.run = run
    state = asyncio.run(executor.run(bid))
    assert len(calls) == 1 and not clock.waits
    assert state['steps']['dossier:a000']['state'] == 'interrupted'


@pytest.mark.parametrize('status,body,expected', [
    (529, {'error': {'type': 'overloaded_error'}}, 'overloaded'),
    (529, {'error': {'type': 'overloaded_error'}, 'usage': {'output_tokens': 1}}, 'partial_response'),
    (529, {'error': {'type': 'overloaded_error'}, 'usage': {'input_tokens_details': {'cached_tokens': 1}}}, 'partial_response'),
    (529, {'error': {'type': 'overloaded_error'}, 'output': [{}]}, 'partial_response'),
    (529, {}, None), (503, {'error': {'type': 'overloaded_error'}}, None), (500, {}, None),
])
def test_only_explicit_empty_overload_is_eligible(status, body, expected):
    value = overload_rejection(status, body, {}, now=1)
    assert (value.reason if value else None) == expected


@pytest.mark.parametrize('status', [429, 529])
@pytest.mark.parametrize('extra', [dict(status='queued'), dict(status='cancelled'),
    dict(usage=None), dict(usage={'output_tokens': None}), dict(usage={'output_tokens': '0'})])
def test_unknown_or_pending_response_cannot_prove_an_empty_refusal(status, extra):
    from src.sa.article_review_rate_limit import rate_limit_rejection
    classify = rate_limit_rejection if status == 429 else overload_rejection
    body = {'error': {'type': 'rate_limit_error' if status == 429 else 'overloaded_error'}, **extra}
    assert classify(status, body, {}, now=1).reason == 'partial_response'


def test_malformed_usage_traversal_is_bounded():
    usage = {}
    usage['cycle'] = usage
    body = {'error': {'type': 'overloaded_error'}, 'usage': usage}
    assert overload_rejection(529, body, {}, now=1).reason == 'partial_response'


def test_retry_after_is_a_minimum_for_overload():
    assert overload_delay(OverloadRejection(reason='overloaded', retry_after_s=1.0), 0) == 5
    assert overload_delay(OverloadRejection(reason='overloaded', retry_after_s=70.0), 2) == 70


@pytest.mark.parametrize('failure,diagnostic,expected', [
    ({'kind': 'timeout'}, None, 'local_timeout'),
    ({'kind': 'http', 'http_status': 504}, None, 'provider_timeout'),
    ({'kind': 'response_structure'}, {'finish_reason': 'max_tokens'}, 'output_exhausted'),
    (None, {'finish_reason': 'max_output_tokens'}, 'output_exhausted'),
    ({'kind': 'network'}, None, 'outcome_unknown'),
    ({'kind': 'provider', 'rate_limit_status': 'rejected', 'rate_limit_type': 'five_hour'}, None, 'quota_rejected'),
])
def test_failure_categories_do_not_conflate_time_tokens_and_limits(failure, diagnostic, expected):
    from src.sa.article_review_failure_view import failure_category
    assert failure_category(failure, diagnostics=diagnostic) == expected


@pytest.mark.parametrize('diagnostic', [dict(usage={'input_tokens': 1}), dict(reasoning_tokens=1),
    dict(output_item_count=1, output_items_scanned=1, output_item_type_counts={'thinking': 1}),
    dict(usage_status='invalid')])
@pytest.mark.parametrize('error', [reject(), overload()])
def test_observed_output_or_usage_overrides_empty_rejection(diagnostic, error, batch_case):
    from src.sa.article_review_diagnostics import current_diagnostics
    executor, fake, bid, clock = configure(batch_case)
    calls = []
    async def run(**kw):
        calls.append(kw)
        capture = current_diagnostics()
        capture.observe_usage(**diagnostic.get('usage', {}), reasoning_tokens=diagnostic.get('reasoning_tokens'),
            invalid=diagnostic.get('usage_status') == 'invalid')
        if diagnostic.get('output_item_count'):
            capture.output_collection([{'type': 'thinking'}], scope='anthropic_message_content')
        raise error
    fake.run = run
    state = asyncio.run(executor.run(bid))
    assert len(calls) == 1 and not clock.waits
    assert state['steps']['dossier:a000']['state'] == 'interrupted'
    assert state['steps']['dossier:a000']['transport']['retries'] == 0


@pytest.mark.parametrize('reason', ['max_tokens', 'max_output_tokens', 'length'])
def test_output_exhaustion_reaches_app_progress_and_retained_round(reason, batch_case):
    from src.sa.article_review_diagnostics import current_diagnostics
    from src.sa.article_review_completion_reader import read_completion
    from src.sa.article_review_reader import read_review
    executor, fake, bid, clock = configure(batch_case)
    original = fake.run
    async def run(**kw):
        result = await original(**kw)
        current_diagnostics().observe_finish(reason)
        return result.model_copy(update={'status': 'incomplete', 'raw_json': None})
    fake.run = run
    state = asyncio.run(executor.run(bid))
    step = state['steps']['dossier:a000']
    assert len(fake.calls) == 1 and not clock.waits
    assert step['completion_stop'] == 'non_content'
    page = read_review(executor.store.db_path, batch_id=bid, view='articles', assets=executor.assets)
    assert page['status'] == 'ok' and page['rows'][0]['failure_category'] == 'output_exhausted'
    answer = read_completion(executor.store.db_path, batch_id=bid, unit_id=step['unit_id'],
        round=0, assets=executor.assets)
    assert answer['status'] == 'ok' and answer['failure_category'] == 'output_exhausted'


@pytest.mark.parametrize('stage', ['dossier', 'comparison'])
def test_output_exhaustion_reaches_progress_for_legacy_no_completion_policy(batch_case, stage):
    from src.sa.article_review_diagnostics import current_diagnostics
    from src.sa.article_review_reader import read_review
    from tests.test_sa_article_review_completion_executor import one_article_scope
    from tests.test_sa_article_review_executor import setup
    executor, fake, bid = setup(batch_case, scope=one_article_scope(), kind='background',
        selected_policy=policy(completion=None))
    original = fake.run
    async def run(**kw):
        result = await original(**kw)
        if kw['request']['stage'] != stage:
            return result
        current_diagnostics().observe_finish('max_tokens')
        return result.model_copy(update={'status': 'incomplete', 'raw_json': None})
    fake.run = run
    state = asyncio.run(executor.run(bid))
    key, step = next((k, s) for k, s in state['steps'].items() if k.startswith(stage + ':'))
    assert len(fake.calls) == (1 if stage == 'dossier' else 2) and not step.get('completion_rounds')
    assert state['errors'][key] == f'review_{stage}_not_validated'
    page = read_review(executor.store.db_path, batch_id=bid,
        view='articles' if stage == 'dossier' else 'units', assets=executor.assets)
    assert page['status'] == 'ok' and page['rows'][0]['failure_category'] == 'output_exhausted'


@pytest.mark.parametrize('category,error', [('rate', reject(delay=5)), ('overload', overload(delay=5))])
def test_unclean_wait_recovery_does_not_reset_allowance_or_invent_elapsed_time(tmp_path, category, error):
    from src.sa.article_review_attempt_runner import run_attempts, TransportRejected
    from src.sa.article_review_governor import AccountGovernor
    from tests.test_sa_article_review_rate_recovery import Clock
    clock, calls, saved = Clock(), [], []
    counts = empty_counts()
    counts['history'].append(dict(category=category, http_status=error.failure.http_status,
        ordinal=1, delay_seconds=5.0, waited_seconds=0.0, status='waiting'))
    async def invoke():
        calls.append(True)
        raise error
    with pytest.raises(TransportRejected):
        asyncio.run(run_attempts(invoke=invoke, request={}, secrets=(), emit=lambda *args: None,
            counts=counts, save_counts=lambda value: saved.append(value), check=lambda: None,
            governor=AccountGovernor(tmp_path / 'gate', 4, clock=clock, sleep=clock.sleep), retry_enabled=True))
    assert len(calls) == 1 and not clock.waits
    assert counts['history'][0]['wait_unconfirmed']
    assert counts['history'][0]['status'] == 'stopped'
    assert counts['wait_seconds'] == 0 and counts[category + '_wait_unconfirmed']
    assert counts['exhausted'] and counts['retries'] == 0 and saved


@pytest.mark.parametrize('error', [reject(delay=5), overload(delay=5)])
def test_cancelling_wait_keeps_known_refusal_and_accounts_partial_wait(tmp_path, error):
    from src.sa.article_review_attempt_runner import run_attempts
    from src.sa.article_review_governor import AccountGovernor
    from tests.test_sa_article_review_rate_recovery import Clock
    clock, calls = Clock(), []
    counts = empty_counts()
    async def sleep(seconds):
        await clock.sleep(seconds / 2)
        raise asyncio.CancelledError()
    async def invoke():
        calls.append(True)
        raise error
    async def scenario():
        with pytest.raises(asyncio.CancelledError) as caught:
            await run_attempts(invoke=invoke, request={}, secrets=(), emit=lambda *args: None,
                counts=counts, save_counts=lambda value: None, check=lambda: None,
                governor=AccountGovernor(tmp_path / 'gate', 4, clock=clock, sleep=sleep), retry_enabled=True)
        assert caught.value.transport_rejection == error.failure
    asyncio.run(scenario())
    assert len(calls) == 1 and counts['retries'] == 0
    assert counts['history'][0]['status'] == 'stopped'
    assert counts['wait_seconds'] == 0.5


@pytest.mark.parametrize('delay,expected_calls,expected_wait', [(1800, 2, 1800), (1801, 1, 0)])
def test_overload_cumulative_wait_boundary(tmp_path, delay, expected_calls, expected_wait):
    from src.sa.article_review_attempt_runner import run_attempts, TransportRejected
    from src.sa.article_review_governor import AccountGovernor
    from tests.test_sa_article_review_rate_recovery import Clock
    clock, calls = Clock(), []
    counts = empty_counts()
    async def invoke():
        calls.append(True)
        raise overload(delay=delay)
    with pytest.raises(TransportRejected):
        asyncio.run(run_attempts(invoke=invoke, request={}, secrets=(), emit=lambda *args: None,
            counts=counts, save_counts=lambda value: None, check=lambda: None,
            governor=AccountGovernor(tmp_path / 'gate', 4, clock=clock, sleep=clock.sleep), retry_enabled=True))
    assert len(calls) == expected_calls and sum(clock.waits) == expected_wait
    assert counts['exhausted']


def test_scheduler_oversleep_stops_overload_resend(tmp_path):
    from src.sa.article_review_attempt_runner import run_attempts, TransportRejected
    from src.sa.article_review_governor import AccountGovernor
    from tests.test_sa_article_review_rate_recovery import Clock
    clock, calls = Clock(), []
    counts = empty_counts()
    async def sleep(seconds):
        await clock.sleep(1801)
    async def invoke():
        calls.append(True)
        raise overload()
    with pytest.raises(TransportRejected):
        asyncio.run(run_attempts(invoke=invoke, request={}, secrets=(), emit=lambda *args: None,
            counts=counts, save_counts=lambda value: None, check=lambda: None,
            governor=AccountGovernor(tmp_path / 'gate', 4, clock=clock, sleep=sleep), retry_enabled=True))
    assert len(calls) == 1 and counts['overload_wait_seconds'] == 1801
    assert counts['exhausted'] and counts['history'][0]['status'] == 'stopped'
