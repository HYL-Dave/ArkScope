"""Optional duplicate cleanup cannot discard a durably archived response."""

import asyncio
from copy import deepcopy
import json
import logging
import os
import sqlite3

import pytest

from src.sa.article_review_assets import ReviewAssets
from src.sa.article_review_executor import execution_state
from src.sa.article_review_reader import read_review
from tests.test_sa_article_review_attempt_executor import configure, archives, reject
from tests.test_sa_article_review_backup import backup, restore, synthetic_profile
from tests.test_sa_article_review_executor import batch_case, private_config
from tests.test_sa_article_review_retry_policy import overload
from tests.test_sa_article_review_safeguard_followup import spools, service_for
from tests.test_sa_article_review_store import PROFILE

PRIVATE_ERROR = 'SYNTHETIC-private-body-and-credential-not-for-logs'
WARNING = 'review_transport_cleanup_deferred'


def failing_cleanup(monkeypatch, error=PermissionError):
    from src.sa import article_review_transport_journal as journal
    original = journal.remove_pinned_spool
    control, calls = {'failing': True}, []
    def remove(store, head):
        calls.append(head)
        if control['failing']:
            raise error(PRIVATE_ERROR)
        return original(store, head)
    monkeypatch.setattr(journal, 'remove_pinned_spool', remove)
    return control, calls


def backup_case(executor, bid, tmp_path, synthetic_profile):
    profile, path = synthetic_profile
    return dict(store=executor.store, executor=executor, bid=bid, tmp=tmp_path,
                profile=profile, profile_path=path)


def assert_warnings(caplog, bid, heads):
    records = [row for row in caplog.records if row.getMessage().startswith(WARNING)]
    assert records
    for row in records:
        assert row.levelno == logging.WARNING and row.exc_info is None
        assert bid in row.getMessage()
        assert any(head in row.getMessage() for head in heads)
    assert PRIVATE_ERROR not in caplog.text


def answers(executor, state):
    values = {}
    for key, step in state['steps'].items():
        output = step['output_sha256']
        values[key] = (output, executor.assets.read_blob(output))
    return values


@pytest.mark.parametrize('error', [BlockingIOError, PermissionError, sqlite3.OperationalError, ValueError, RuntimeError])
def test_success_survives_cleanup_failure_and_all_owner_paths(
        batch_case, synthetic_profile, tmp_path, monkeypatch, caplog, error):
    executor, fake, bid, _ = configure(batch_case, retry_enabled=False)
    control, cleanup_calls = failing_cleanup(monkeypatch, error)
    state = asyncio.run(executor.run(bid))
    assert state['state'] == 'completed', state
    assert fake.calls == ['dossier', 'comparison']
    assert not state['errors'] and state['usage']['unknown_calls'] == 0
    assert state['usage']['calls'] == 2
    assert state['usage']['input_tokens'] == 40 and state['usage']['output_tokens'] == 20
    assert state['usage']['cost_usd'] == pytest.approx(0.002)
    retained = answers(executor, state)
    assert len(retained) == 2 and len(spools(executor)) == 2
    assert all(archives(executor, step)[-1]['event']['status'] == 'completed'
               for step in state['steps'].values())
    assert all(len(step['completion_rounds']) == 1 for step in state['steps'].values())
    app = service_for(executor, batch_case[2])
    app.recover()
    assert not app.recovery_issues and not app.tasks
    assert execution_state(executor.store, bid) == state
    executor.resume(bid, request_id='resume-completed-with-cleanup-pending')
    resumed = asyncio.run(executor.run(bid))
    assert resumed['state'] == 'completed' and resumed['usage'] == state['usage']
    assert answers(executor, resumed) == retained
    assert fake.calls == ['dossier', 'comparison']
    case = backup_case(executor, bid, tmp_path, synthetic_profile)
    checkpoint = backup(case)
    assert checkpoint.status == 'sealed' and len(spools(executor)) == 2
    copied = restore(case, checkpoint)
    from pathlib import Path
    copied_assets = ReviewAssets(Path(copied['asset_root']), PROFILE)
    before = read_review(executor.store.db_path, batch_id=bid, assets=executor.assets)
    after = read_review(Path(copied['db_path']), batch_id=bid, assets=copied_assets)
    assert before['status'] == after['status'] == 'ok'
    assert before['rows'] == after['rows'] and before['usage'] == after['usage']
    assert_warnings(caplog, bid, cleanup_calls)
    control['failing'] = False
    app.recover()
    assert not app.recovery_issues and not spools(executor)
    assert answers(executor, execution_state(executor.store, bid)) == retained
    assert fake.calls == ['dossier', 'comparison']


def test_cleanup_error_after_verified_unlink_keeps_archived_answer(batch_case, monkeypatch, caplog):
    from src.sa import article_review_transport_journal as journal
    executor, fake, bid, _ = configure(batch_case, retry_enabled=False)
    remove, heads = journal.remove_pinned_spool, []
    def failed_after_unlink(store, head):
        heads.append(head)
        removed = remove(store, head)
        if removed:
            raise OSError(PRIVATE_ERROR)
        return removed
    monkeypatch.setattr(journal, 'remove_pinned_spool', failed_after_unlink)
    state = asyncio.run(executor.run(bid))
    assert state['state'] == 'completed' and state['usage']['unknown_calls'] == 0
    assert state['usage']['input_tokens'] == 40 and state['usage']['output_tokens'] == 20
    assert state['usage']['cost_usd'] == pytest.approx(0.002)
    assert not spools(executor) and len(answers(executor, state)) == 2
    assert all(archives(executor, step)[-1]['event']['status'] == 'completed'
               for step in state['steps'].values())
    assert_warnings(caplog, bid, heads)
    app = service_for(executor, batch_case[2])
    app.recover()
    assert not app.recovery_issues and execution_state(executor.store, bid) == state
    assert fake.calls == ['dossier', 'comparison']


@pytest.mark.parametrize('category', ['rate', 'overload', 'quota'])
def test_refusal_cleanup_failure_keeps_pending_and_refunds_through_resume(
        batch_case, synthetic_profile, tmp_path, monkeypatch, caplog, category):
    executor, fake, bid, clock = configure(batch_case, retry_enabled=False)
    control, cleanup_calls = failing_cleanup(monkeypatch)
    original, requests = fake.run, []
    async def refused(**kw):
        requests.append(kw['request'])
        raise {'rate': reject(), 'overload': overload(), 'quota': reject(code='billing_or_quota')}[category]
    fake.run = refused
    state = asyncio.run(executor.run(bid))
    step = state['steps']['dossier:a000']
    assert step['state'] == 'transport_pending', state
    reason = {'rate': 'rate_limited', 'overload': 'overloaded', 'quota': 'quota_rejected'}[category]
    assert step['completion_stop'] == reason and step['transport']['physical_calls'] == 1
    assert step['transport']['retries'] == 0 and not step.get('completion_rounds')
    assert state['token_reservations'][step['batch_id']]['batch_charge_refunded']
    assert all(state['usage'][field] == 0 for field in ('calls', 'input_bytes', 'image_bytes',
        'reserved_input_tokens', 'reserved_output_tokens', 'unknown_calls', 'unknown_cost_calls'))
    assert archives(executor, step)[-1]['event']['status'] == reason
    assert len(spools(executor)) == 1
    app = service_for(executor, batch_case[2])
    app.recover()
    assert not app.recovery_issues and not app.tasks and len(requests) == 1
    case = backup_case(executor, bid, tmp_path, synthetic_profile)
    assert backup(case).status == 'sealed'
    assert execution_state(executor.store, bid) == state
    clock.now += 10
    executor.resume(bid, request_id='resume-known-refusal-with-cleanup-pending')
    fake.run = original
    completed = asyncio.run(executor.run(bid))
    assert completed['state'] == 'completed', completed
    assert len(requests) == 1 and fake.calls == ['dossier', 'comparison']
    assert completed['usage']['calls'] == 2 and completed['usage']['unknown_calls'] == 0
    assert completed['usage']['input_tokens'] == 40 and completed['usage']['output_tokens'] == 20
    assert completed['steps']['dossier:a000']['transport']['physical_calls'] == 2
    assert len(spools(executor)) == 3
    assert_warnings(caplog, bid, cleanup_calls)
    control['failing'] = False
    app.recover()
    assert not app.recovery_issues and not spools(executor)
    assert execution_state(executor.store, bid) == completed
    assert fake.calls == ['dossier', 'comparison']


def crash_after_refusal_end(executor, fake, bid):
    from src.sa.article_review_transport_journal import AttemptJournal
    async def refused(**kw):
        raise reject()
    fake.run = refused
    pid = os.fork()
    if pid == 0:
        try:
            def die(self):
                os._exit(0)
            AttemptJournal.seal_segments = die
            asyncio.run(executor.run(bid))
        except BaseException:
            os._exit(2)
        os._exit(3)
    _, status = os.waitpid(pid, 0)
    assert os.waitstatus_to_exitcode(status) == 0


def test_startup_freezes_open_archive_despite_cleanup_failure(
        batch_case, synthetic_profile, tmp_path, monkeypatch, caplog):
    executor, fake, bid, _ = configure(batch_case, retry_enabled=False)
    crash_after_refusal_end(executor, fake, bid)
    control, cleanup_calls = failing_cleanup(monkeypatch)
    app = service_for(executor, batch_case[2])
    app.recover()
    state = execution_state(executor.store, bid)
    step = state['steps']['dossier:a000']
    assert not state['running'] and not app.recovery_issues and not app.tasks
    assert step['state'] == 'transport_pending'
    assert state['usage']['calls'] == state['usage']['unknown_calls'] == 0
    assert json.loads(executor.assets.read_blob(step['transport_archive']))['status'] == 'sealed_unfinished'
    assert archives(executor, step)[-1]['event']['kind'] == 'archive_unfinished'
    assert len(spools(executor)) == 1
    case = backup_case(executor, bid, tmp_path, synthetic_profile)
    assert backup(case).status == 'sealed'
    executor.resume(bid, request_id='resume-frozen-refusal')
    assert_warnings(caplog, bid, cleanup_calls)
    before_cleanup = deepcopy(execution_state(executor.store, bid))
    control['failing'] = False
    app.recover()
    assert not spools(executor) and not app.recovery_issues
    assert execution_state(executor.store, bid) == before_cleanup
    assert not fake.calls


@pytest.mark.parametrize('boundary', ['frame', 'fsync', 'seal', 'publish'])
def test_archive_failure_still_fails_closed(batch_case, monkeypatch, caplog, boundary):
    from src.sa import article_review_transport_journal as journal
    executor, fake, bid, _ = configure(batch_case)
    _, cleanup_calls = failing_cleanup(monkeypatch)
    append = journal.AttemptJournal.append
    if boundary in {'frame', 'fsync'}:
        def broken(self, event, data, observed_at):
            if event['kind'] == 'raw_chunk' and event['source'] == 'result':
                if boundary == 'frame':
                    raise OSError(PRIVATE_ERROR)
                def fail_sync(fd):
                    raise OSError(PRIVATE_ERROR)
                with monkeypatch.context() as patch:
                    patch.setattr(journal.os, 'fsync', fail_sync)
                    return append(self, event, data, observed_at)
            return append(self, event, data, observed_at)
        monkeypatch.setattr(journal.AttemptJournal, 'append', broken)
    elif boundary == 'seal':
        def broken(self):
            raise OSError(PRIVATE_ERROR)
        monkeypatch.setattr(journal.AttemptJournal, 'seal_segments', broken)
    else:
        pin = executor.store.pin
        def broken(conn, **kw):
            for digest in kw['digests']:
                try:
                    value = json.loads(executor.assets.read_blob(digest))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    continue
                if isinstance(value, dict) and value.get('kind') == 'private_transport_journal' and value.get('status') == 'sealed':
                    raise sqlite3.OperationalError(PRIVATE_ERROR)
            return pin(conn, **kw)
        monkeypatch.setattr(executor.store, 'pin', broken)
    state = asyncio.run(executor.run(bid))
    assert state['state'] == 'interrupted' and fake.calls == ['dossier']
    step = state['steps']['dossier:a000']
    assert state['errors']['dossier:a000'] == 'review_transport_archive_failed'
    assert state['usage']['unknown_calls'] == 1 and not step.get('output_sha256')
    assert step['transport']['retries'] == 0
    assert not cleanup_calls and spools(executor)
    assert WARNING not in caplog.text and PRIVATE_ERROR not in caplog.text


def test_freeze_failure_still_blocks_recovery_resume_and_backup(
        batch_case, synthetic_profile, tmp_path, monkeypatch, caplog):
    from src.sa import article_review_transport_journal as journal
    executor, fake, bid, _ = configure(batch_case, retry_enabled=False)
    crash_after_refusal_end(executor, fake, bid)
    _, cleanup_calls = failing_cleanup(monkeypatch)
    def broken(*args):
        raise ValueError('review_transport_journal_integrity')
    monkeypatch.setattr(journal, 'freeze_unfinished', broken)
    app = service_for(executor, batch_case[2])
    app.recover()
    assert app.recovery_issues[bid] == 'review_recovery_unavailable'
    for action in (lambda: executor.resume(bid, request_id='freeze-is-not-cleanup'),
                   lambda: backup(backup_case(executor, bid, tmp_path, synthetic_profile))):
        with pytest.raises(ValueError, match='^review_transport_journal_integrity$'):
            action()
    assert spools(executor) and not cleanup_calls and not fake.calls
    assert WARNING not in caplog.text
