"""Reviewed follow-up boundaries through real owners and synthetic stores."""

import asyncio
from contextlib import asynccontextmanager
import json
import os

import pytest

from src.sa.article_review_attempt_runner import RateLimited, empty_counts, run_attempts
from src.sa.article_review_executor import execution_state
from src.sa.article_review_governor import GovernorRateWaitExhausted
from tests.test_sa_article_review_attempt_executor import configure, archives, reject
from tests.test_sa_article_review_completion_executor import one_article_scope
from tests.test_sa_article_review_executor import setup, batch_case, private_config, policy
from tests.test_sa_article_review_retry_policy import overload
from tests.test_sa_article_review_store import AT


def spools(executor):
    return sorted(executor.assets.root.glob('transport-journals/*/events.bin'))


def service_for(executor, route):
    from src.api.routes.sa_article_review import ReviewApplication
    return ReviewApplication(store=executor.store, binding=executor.store.identity,
        route_loader=lambda: route, executor=executor, clock=lambda: AT, grants=())


def test_completed_attempts_release_spools_but_keep_private_bytes(batch_case):
    executor, fake, bid, _ = configure(batch_case)
    state = asyncio.run(executor.run(bid))
    assert state['state'] == 'completed'
    assert not spools(executor)
    for step in state['steps'].values():
        rows = archives(executor, step)
        assert rows[-1]['event']['status'] == 'completed'
        assert any(row.get('data') for row in rows)


@pytest.mark.parametrize('error', [reject(delay=5), overload(delay=5), reject(code='billing_or_quota')])
def test_repeated_manual_refusal_resume_does_not_spend_batch_limits(batch_case, error):
    from src.sa.article_body_capture import encode_capture
    body = batch_case[0].execute("SELECT body_markdown FROM sa_articles WHERE article_id='a000'").fetchone()[0]
    body += '\n\n![Synthetic chart](https://static.seekingalpha.com/refund.png)'
    capture = dict(schema_version=1, extractor_version=2, images=dict(observed=1, retained=1),
        links=dict(observed=0, retained=0), unsupported_embeds=0)
    batch_case[0].execute("UPDATE sa_articles SET body_markdown=?,body_capture_json=? WHERE article_id='a000'",
        (body, encode_capture(body, capture)))
    batch_case[0].commit()
    executor, fake, bid = setup(batch_case, scope=one_article_scope(), kind='background',
        selected_policy=policy(max_calls=2, transport_retry_enabled=False,
            completion={'version': '1', 'max_repairs': 2}))
    from src.sa.article_review_governor import AccountGovernor
    from tests.test_sa_article_review_rate_recovery import Clock
    clock = Clock()
    executor.governor_factory = lambda path, capacity: AccountGovernor(path, capacity, clock=clock, sleep=clock.sleep)
    prepare, preparations = executor.image_preparer, []
    async def images(*args, **kw):
        preparations.append(True)
        return await prepare(*args, **kw)
    executor.image_preparer = images
    original, sent = fake.run, []
    async def refused(**kw):
        sent.append(kw['request'])
        raise error
    fake.run = refused
    for index in range(4):
        state = asyncio.run(executor.run(bid))
        step = state['steps']['dossier:a000']
        assert step['state'] == 'transport_pending', state
        assert step['transport']['physical_calls'] == index + 1
        assert all(state['usage'][field] == 0 for field in
            ('calls', 'input_bytes', 'image_bytes', 'reserved_input_tokens', 'reserved_output_tokens', 'unknown_calls'))
        charge = state['token_reservations'][step['batch_id']]['batch_charge']
        assert charge['input_bytes'] > 0 and charge['image_bytes'] > 0
        assert state['usage']['image_download_bytes'] > 0
        assert not step.get('completion_rounds')
        from copy import deepcopy
        from src.sa.article_review_executor import _mark_transport_pending
        from src.sa.article_review_failures import ReviewFailure
        replay = deepcopy(state)
        _mark_transport_pending(replay, 'dossier:a000',
            'quota' if error.failure.rate_rejection and error.failure.rate_rejection.reason == 'billing_or_quota'
            else 'overload' if error.failure.overload_rejection else 'rate', ReviewFailure.model_validate(step['failure']))
        assert replay == state
        executor.resume(bid, request_id=f'manual-{index}')
    assert len(preparations) == 1
    fake.run = original
    state = asyncio.run(executor.run(bid))
    assert state['state'] == 'completed', state
    assert state['usage']['calls'] == 2
    assert state['steps']['dossier:a000']['transport']['physical_calls'] == 5
    assert state['steps']['dossier:a000']['transport']['answer_responses'] == 1


def test_account_cooldown_exhaustion_does_not_reuse_overload_failure():
    class Governor:
        enters = 0
        @asynccontextmanager
        async def lease(self, **kw):
            self.enters += 1
            if self.enters == 2:
                raise GovernorRateWaitExhausted()
            yield {'effective_capacity': 4}
        async def wait_for_retry(self, seconds, **kw):
            kw['on_wait'](seconds)
    async def invoke():
        raise overload()
    counts = empty_counts()
    with pytest.raises(RateLimited) as caught:
        asyncio.run(run_attempts(invoke=invoke, request={'stage': 'dossier'}, secrets=(),
            emit=lambda *args: None, counts=counts, save_counts=lambda value: None,
            check=lambda: None, governor=Governor(), retry_enabled=True))
    assert caught.value.failure.kind == 'local_admission'
    assert caught.value.failure.http_status is None
    assert caught.value.failure.detail == 'rate_wait_exhausted'
    from src.sa.article_review_failure_view import failure_category
    assert failure_category(caught.value.failure, code='review_rate_limited') == 'rate_wait_exhausted'
    assert counts['physical_calls'] == 1 and counts['overload_retries'] == 0


@pytest.mark.parametrize('crash,category', [
    (crash, category) for crash in ('wait', 'before_publish', 'new_attempt', 'partial_tail', 'after_unknown')
    for category in ('rate', 'overload')
] + [('before_publish', 'quota')])
def test_real_startup_proves_refusal_only_without_a_later_start(batch_case, monkeypatch, crash, category):
    from src.sa.article_review_transport_archive import AttemptCapture
    from src.sa.article_review_transport_journal import AttemptJournal
    executor, fake, bid, clock = configure(batch_case)
    async def refused(**kw):
        raise {'rate': reject(delay=5), 'overload': overload(delay=5), 'quota': reject(code='billing_or_quota')}[category]
    original = fake.run
    fake.run = refused
    pid = os.fork()
    if pid == 0:
        try:
            if crash == 'wait':
                async def die(seconds):
                    os._exit(0)
                clock.sleep = die
            elif crash in {'before_publish', 'partial_tail', 'after_unknown'}:
                seal = AttemptJournal.seal_segments
                def die(self):
                    seal(self)
                    if crash == 'partial_tail':
                        os.write(self.fd, b'\0\0\0')
                        os.fsync(self.fd)
                    os._exit(0)
                AttemptJournal.seal_segments = die
            else:
                emit = AttemptCapture._emit
                def die(self, event, data=None):
                    emit(self, event, data)
                    if event['kind'] == 'attempt_start' and event['ordinal'] == 1:
                        os._exit(0)
                AttemptCapture._emit = die
            asyncio.run(executor.run(bid))
        except BaseException:
            os._exit(2)
        os._exit(3)
    _, status = os.waitpid(pid, 0)
    assert os.waitstatus_to_exitcode(status) == 0
    before = execution_state(executor.store, bid)
    assert before['running'] and before['steps']['dossier:a000']['state'] == 'dispatching'
    if crash == 'after_unknown':
        from src.sa.article_review_executor import _account_observed_usage, _change
        from src.sa.article_review_route import ReviewUsage
        def settle_unknown(value, conn):
            step = value['steps']['dossier:a000']
            _account_observed_usage(value, step['batch_id'], ReviewUsage(
                input_tokens=None, output_tokens=None, image_tokens=None, cost_usd=None))
            step['state'] = 'interrupted'
        unknown = _change(executor.store, bid, executor.clock(), settle_unknown)
        assert unknown['usage']['unknown_calls'] == 1
    if crash != 'wait':
        assert spools(executor)
    app = service_for(executor, batch_case[2])
    app.recover()
    state = execution_state(executor.store, bid)
    step = state['steps']['dossier:a000']
    assert not state['running'] and not app.tasks and not app.recovery_issues
    assert not spools(executor)
    app.recover()
    assert execution_state(executor.store, bid) == state
    if crash in {'new_attempt', 'partial_tail'}:
        assert step['state'] in {'dispatching', 'interrupted'}
        with pytest.raises(ValueError, match='review_uncertain_dispatch_acknowledgement_required'):
            executor.resume(bid, request_id='still-unknown')
        assert state['usage']['calls'] == 1
        return
    assert step['state'] == 'transport_pending'
    assert step['completion_stop'] == {'rate': 'rate_limited', 'overload': 'overloaded', 'quota': 'quota_rejected'}[category]
    assert state['usage']['calls'] == state['usage']['input_bytes'] == state['usage']['image_bytes'] == 0
    assert state['usage']['unknown_calls'] == state['usage']['unknown_cost_calls'] == 0
    assert state['usage']['reserved_input_tokens'] == state['usage']['reserved_output_tokens'] == 0
    assert not step.get('completion_rounds')
    if crash == 'wait':
        assert step['transport'][category + '_wait_unconfirmed']
        assert step['transport'][category + '_wait_seconds'] == 0
    # The child populated this fake's in-memory image fixtures, not the parent.
    from src.sa.article_review_images import ImagePreparation
    _, _, unit = executor.store._unit_context(step['batch_id'], step['unit_id'])
    frozen = json.loads(executor.assets.read_blob(unit.input.digest))
    fake.images['a000'] = ImagePreparation.model_validate_json(json.dumps(frozen['images']))
    # Manual time passing does not refill the unknown automatic wait allowance.
    clock.now += 10
    executor.resume(bid, request_id='proven-refusal')
    fake.run = original
    completed = asyncio.run(executor.run(bid))
    assert completed['state'] == 'completed', completed


def retained_journal(executor, step, *, unfinished=False):
    from src.sa.article_review_transport_journal import AttemptJournal, freeze_unfinished
    identity = {field: step[field] for field in ('batch_id', 'unit_id', 'request_sha256')}
    journal = AttemptJournal(executor.assets, dict(identity, round=0), None)
    journal.append({'kind': 'attempt_start'}, None, 'synthetic')
    opened = journal.descriptor()
    journal.append({'kind': 'raw_chunk'}, b'private evidence', 'synthetic')
    if unfinished:
        journal.close()
        descriptor = freeze_unfinished(executor.assets, opened)
    else:
        journal.append({'kind': 'attempt_end', 'status': 'completed'}, None, 'synthetic')
        descriptor = journal.descriptor(segments=journal.seal_segments())
    head = executor.assets.put_blob(json.dumps(descriptor).encode())
    refs = (dict(digest=head, kind='output'), *descriptor['segments'])
    return journal, head, refs, opened


def pin_journal(executor, step, refs):
    executor.store.prepare_objects(refs)
    with executor.store._connection(write=True) as conn:
        executor.store.pin(conn, owner_type='batch', owner_id=step['batch_id'],
                           digests=tuple(ref['digest'] for ref in refs))


@pytest.mark.parametrize('unfinished', [False, True])
def test_spool_cleanup_requires_committed_complete_closure(batch_case, unfinished):
    from src.sa.article_review_transport_journal import remove_pinned_spool, read_private_attempts
    executor, _, bid, _ = configure(batch_case)
    step = asyncio.run(executor.run(bid))['steps']['dossier:a000']
    journal, head, refs, _ = retained_journal(executor, step, unfinished=unfinished)
    journal.close()
    path = spools(executor)[0]
    with pytest.raises(ValueError, match='^review_reference_closure_missing$'):
        remove_pinned_spool(executor.store, head)
    assert path.exists()
    # A descriptor pin alone is not enough: every segment must also be pinned.
    pin_journal(executor, step, refs[:1])
    with pytest.raises(ValueError, match='^review_reference_closure_missing$'):
        remove_pinned_spool(executor.store, head)
    assert path.exists()
    pin_journal(executor, step, refs)
    assert remove_pinned_spool(executor.store, head)
    assert not path.exists()
    assert not remove_pinned_spool(executor.store, head)
    rows = list(read_private_attempts(executor.assets, head))
    assert rows[1]['data'] == b'private evidence'
    assert rows[-1]['event']['kind'] == ('archive_unfinished' if unfinished else 'attempt_end')


@pytest.mark.parametrize('damage', ['segment', 'missing_segment', 'spool', 'locked', 'open', 'anchor'])
def test_spool_cleanup_preserves_unverified_or_live_original(batch_case, monkeypatch, damage):
    from src.sa.article_review_transport_journal import remove_pinned_spool
    executor, _, bid, _ = configure(batch_case)
    step = asyncio.run(executor.run(bid))['steps']['dossier:a000']
    journal, head, refs, opened = retained_journal(executor, step)
    path = spools(executor)[0]
    if damage == 'anchor':
        value = json.loads(executor.assets.read_blob(head))
        value['head_sha256'] = '0' * 64
        head = executor.assets.put_blob(json.dumps(value).encode())
        refs = (dict(digest=head, kind='output'), *refs[1:])
    pin_journal(executor, step, refs)
    if damage != 'locked':
        journal.close()
    if damage in {'segment', 'missing_segment'}:
        read = executor.assets.read_blob
        def changed(digest, *args, **kwargs):
            if digest == refs[1]['digest']:
                if damage == 'missing_segment':
                    raise FileNotFoundError('synthetic missing segment')
                return b'corrupt' + read(digest, *args, **kwargs)
            return read(digest, *args, **kwargs)
        monkeypatch.setattr(executor.assets, 'read_blob', changed)
    elif damage == 'spool':
        fd = os.open(path, os.O_WRONLY | os.O_NOFOLLOW)
        try:
            os.pwrite(fd, b'X', 0)
            os.fsync(fd)
        finally:
            os.close(fd)
    elif damage == 'open':
        head = executor.assets.put_blob(json.dumps(opened).encode())
    try:
        with pytest.raises((ValueError, FileNotFoundError, BlockingIOError)):
            remove_pinned_spool(executor.store, head)
        assert path.exists()
    finally:
        journal.close()


def test_startup_retains_unpublished_orphan_spool(batch_case):
    executor, _, bid, _ = configure(batch_case)
    step = asyncio.run(executor.run(bid))['steps']['dossier:a000']
    journal, _, _, _ = retained_journal(executor, step)
    journal.close()
    paths = spools(executor)
    assert len(paths) == 1
    service_for(executor, batch_case[2]).recover()
    assert spools(executor) == paths

