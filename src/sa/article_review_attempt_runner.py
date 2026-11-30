"""Opt-in bounded resend of known refusals, not slow or uncertain inference."""

import asyncio
import time
from contextlib import asynccontextmanager

from src.sa.article_review_failures import classify_failure, failure_dict, ReviewFailure
from src.sa.article_review_governor import GovernorRateWaitExhausted, GovernorStopped, GovernorDeadlineExceeded
from src.sa.article_review_admission import GovernorAdmissionBlocked, GovernorOverloadWaitExhausted
from src.sa.article_review_rate_limit import (
    MAX_RESENDS, MAX_WAIT_SECONDS, OVERLOAD_MAX_RESENDS, OVERLOAD_MAX_WAIT_SECONDS,
    retry_delay, overload_delay,
)
from src.sa.article_review_route import ReviewUnavailable
from src.sa.article_review_transport_archive import AttemptCapture, capture_scope, observe_payload_async
from src.sa.article_review_io import durable


class TransportRejected(ReviewUnavailable):
    def __init__(self, category, failure=None):
        self.category = category
        code = {'rate': 'review_rate_limited', 'overload': 'review_overloaded',
                'quota': 'review_quota_rejected'}[category]
        super().__init__(code, failure=failure or ReviewFailure(kind='local_admission'))


class RateLimited(TransportRejected):
    def __init__(self, failure=None):
        super().__init__('rate', failure)


@asynccontextmanager
async def _no_limit():
    yield {}


def empty_counts():
    return dict(physical_calls=0, retries=0, rate_retries=0, overload_retries=0,
        http_429=0, rate_rejections=0, overload_rejections=0, wait_seconds=0.0,
        rate_wait_seconds=0.0, overload_wait_seconds=0.0, answer_responses=0, inference_seconds=0.0,
        capacity=None, exhausted=False, history=[])


def recover_waits(counts):
    changed = False
    for row in counts.get('history', ()):
        if row['status'] == 'waiting':
            row.update(status='stopped', wait_unconfirmed=True)
            counts[row['category'] + '_wait_unconfirmed'] = True
            counts['exhausted'] = changed = True
    return changed


def retained_refusal(records, identity):
    """A last terminal refusal, not an old refusal before a newer dispatch."""
    start, failure, terminal = None, None, None
    for record in records:
        event = record['event']
        kind = event['kind']
        if kind == 'attempt_start':
            start = {field: record.get(field) for field in identity}
            failure, terminal = None, None
        elif kind == 'transport_outcome':
            failure = event.get('failure')
            terminal = None
        elif kind == 'attempt_end':
            category = {'rate_limited': 'rate', 'overloaded': 'overload', 'quota_rejected': 'quota'}.get(event['status'])
            terminal = (category, failure) if category and failure else None
        elif kind == 'archive_unfinished':
            if event['partial_tail_bytes']:
                terminal = None
        else:
            terminal = None
    if start != identity or terminal is None:
        return None
    category, value = terminal
    failure = ReviewFailure.model_validate(value)
    if failure.kind not in {'http', 'provider'} or not failure.cleanup_confirmed or failure.cleanup_failed:
        return None
    if (category == 'rate' and not (failure.http_status in {400, 409, 429}
                and failure.rate_rejection and failure.rate_rejection.reason == 'rate_limited')
            or category == 'quota' and not (failure.http_status in {400, 409, 429}
                and failure.rate_rejection and failure.rate_rejection.reason == 'billing_or_quota')
            or category == 'overload' and not (failure.http_status == 529
                and failure.overload_rejection and failure.overload_rejection.reason == 'overloaded')):
        return None
    return category, failure


def _category(failure, capture, governor):
    if (governor is None or not getattr(governor, 'supports_transport_retries', True)
            or failure is None or failure.kind not in {'http', 'provider'}
            or not failure.cleanup_confirmed or failure.cleanup_failed
            or any(name in capture.sources for name in ('sdk', 'result', 'cli', 'cli_stdout'))
            or capture.http_available and not capture.sources.get('http', {}).get('complete')):
        return None
    observed = failure.diagnostics
    if observed and (observed.output_item_count or observed.reasoning_tokens
            or observed.usage_status == 'invalid'
            or any(value for value in observed.usage.model_dump().values() if value is not None)):
        return None
    if failure.http_status in {400, 409, 429} and failure.rate_rejection:
        if failure.rate_rejection.reason == 'rate_limited':
            return 'rate'
        if failure.rate_rejection.reason == 'billing_or_quota':
            return 'quota'
    if (failure.http_status == 529 and failure.overload_rejection
            and failure.overload_rejection.reason == 'overloaded'):
        return 'overload'
    return None


async def run_attempts(*, invoke, request, secrets, emit, counts, save_counts,
                       check, governor=None, stop=None, deadline=None, retry_enabled=False, on_dispatch=None):
    """Counters survive repairs/resume; manual resume does not reset retry limits."""
    counts.update({**empty_counts(), 'rate_retries': counts.get('retries', 0),
                   'rate_wait_seconds': counts.get('wait_seconds', 0.0), **counts})
    pending = None
    last_failure = None

    async def save():
        # This callback may checkpoint a large batch: only at attempt/wait boundaries.
        await durable(save_counts, {**counts, 'history': [dict(row) for row in counts['history']]})

    def waited(category, seconds):
        counts['wait_seconds'] += seconds
        counts[category + '_wait_seconds'] += seconds
        if pending is not None and pending['category'] == category:
            pending['waited_seconds'] += seconds

    def rejected(category, failure):
        return RateLimited(failure) if category == 'rate' else TransportRejected(category, failure)

    def remaining_wait(category):
        limit = MAX_WAIT_SECONDS if category == 'rate' else OVERLOAD_MAX_WAIT_SECONDS
        return 0.0 if counts.get(category + '_wait_unconfirmed') else max(
            0.0, limit - counts[category + '_wait_seconds'])

    # A process crash can lose the last wait increment, not the saved wait plan.
    # Keep observed seconds truthful; do not grant a fresh automatic wait budget.
    recover_waits(counts)
    if any(counts.get(category + '_wait_unconfirmed') for category in ('rate', 'overload')):
        await save()

    while True:
        if not pending:
            await durable(check)
        if pending and pending['category'] == 'overload':
            try:
                await governor.wait_for_retry(pending['delay_seconds'], stop=stop, deadline=deadline,
                    on_wait=lambda seconds: waited('overload', seconds))
                if counts['overload_wait_seconds'] > OVERLOAD_MAX_WAIT_SECONDS:
                    counts['exhausted'] = True
                    pending['status'] = 'stopped'
                    raise TransportRejected('overload', last_failure)
            except (asyncio.CancelledError, GovernorStopped, GovernorDeadlineExceeded) as exc:
                pending['status'] = 'stopped'
                if isinstance(exc, asyncio.CancelledError):
                    exc.transport_rejection = last_failure
                    exc.transport_rejection_category = 'overload'
                    raise
                raise TransportRejected('overload', last_failure) from None
            finally:
                await save()
        shared = dict(on_overload_wait=lambda seconds: waited('overload', seconds),
            max_overload_wait_s=remaining_wait('overload')) if getattr(governor, 'shared_overload', False) else {}
        lease = (governor.lease(stop=stop, deadline=deadline, **shared,
                    on_rate_wait=lambda seconds: waited('rate', seconds),
                    max_rate_wait_s=remaining_wait('rate'))
                 if governor is not None else _no_limit())
        failure, category = None, None
        try:
            async with lease as info:
                await durable(check)
                counts['queue_seconds'] = counts.get('queue_seconds', 0.0) + info.get('queue_seconds', 0.0)
                if pending:
                    counts['retries'] += 1
                    counts[pending['category'] + '_retries'] += 1
                    pending['status'] = 'sent'
                counts['capacity'] = info.get('effective_capacity')
                capture = AttemptCapture(emit, secrets=secrets)
                await capture.aemit(dict(kind='attempt_start', ordinal=counts['physical_calls'],
                    transport_retry=bool(pending), retry_category=pending['category'] if pending else None))
                with capture_scope(capture):
                    await observe_payload_async('request', request)
                    await durable(check)
                    if on_dispatch is not None:
                        await durable(on_dispatch)
                    counts['physical_calls'] += 1
                    await save()
                    inference_started = time.monotonic()
                    try:
                        try:
                            response = await invoke()
                        finally:
                            counts['inference_seconds'] += max(0.0, time.monotonic() - inference_started)
                    except (Exception, asyncio.CancelledError) as exc:
                        cancelled = isinstance(exc, asyncio.CancelledError)
                        failure = None if cancelled else await durable(classify_failure, exc)
                        if getattr(governor, 'block_failure', None):
                            blocked = await durable(governor.block_failure, failure)
                            if blocked:
                                counts['admission_block_reason'] = blocked
                        if failure and failure.http_status == 429:
                            counts['http_429'] += 1
                        category = _category(failure, capture, governor)
                        if category in {'rate', 'overload'}:
                            counts[category + '_rejections'] += 1
                        await capture.aemit(dict(kind='transport_outcome',
                            failure={k: v for k, v in (failure_dict(failure) or {}).items()
                                     if k in {'kind', 'http_status', 'detail', 'cleanup_confirmed',
                                              'cleanup_failed', 'rate_rejection', 'overload_rejection'}},
                            retryable=category in {'rate', 'overload'}, retry_enabled=retry_enabled))
                        await capture.afinish('interrupted' if cancelled else
                            {'rate': 'rate_limited', 'overload': 'overloaded', 'quota': 'quota_rejected'}.get(category, 'failed'))
                        await save()
                        if category is None:
                            raise
                    else:
                        await capture.afinish('completed')
                        counts['answer_responses'] += 1
                        if governor is not None:
                            counts['capacity'] = (await durable(governor.succeeded))['capacity']
                        await save()
                        return response
        except GovernorAdmissionBlocked as exc:
            counts['admission_block_reason'] = str(exc)
            await save()
            raise
        except GovernorRateWaitExhausted:
            counts['exhausted'] = True
            if pending:
                pending['status'] = 'stopped'
            await save()
            raise RateLimited(ReviewFailure(kind='local_admission', detail='rate_wait_exhausted')) from None
        except GovernorOverloadWaitExhausted:
            counts['exhausted'] = True
            if pending:
                pending['status'] = 'stopped'
            await save()
            raise TransportRejected('overload', ReviewFailure(kind='local_admission', detail='overload_wait_exhausted')) from None
        except (asyncio.CancelledError, GovernorStopped, GovernorDeadlineExceeded) as exc:
            if pending and pending['status'] == 'waiting':
                pending['status'] = 'stopped'
                await save()
                if isinstance(exc, asyncio.CancelledError):
                    exc.transport_rejection = last_failure
                    exc.transport_rejection_category = pending['category']
                else:
                    raise rejected(pending['category'], last_failure) from None
            raise

        last_failure = failure
        delay = (retry_delay(failure.rate_rejection, counts['rate_retries']) if category == 'rate'
                 else overload_delay(failure.overload_rejection, counts['overload_retries']) if category == 'overload'
                 else 0.0)
        if category == 'rate':
            counts['capacity'] = (await durable(governor.rate_limited, delay))['capacity']
        if category == 'overload' and getattr(governor, 'shared_overload', False):
            await durable(governor.overloaded, delay)
        if not retry_enabled or category == 'quota':
            await save()
            raise rejected(category, failure)
        retry_limit = MAX_RESENDS if category == 'rate' else OVERLOAD_MAX_RESENDS
        if (counts[category + '_retries'] >= retry_limit
                or delay > remaining_wait(category)):
            counts['exhausted'] = True
            await save()
            raise rejected(category, failure)
        pending = dict(category=category, http_status=failure.http_status,
            ordinal=counts[category + '_retries'] + 1, delay_seconds=delay,
            waited_seconds=0.0, status='waiting')
        counts['history'].append(pending)
        await save()
