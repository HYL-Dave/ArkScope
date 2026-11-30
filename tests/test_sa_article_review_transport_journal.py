"""Crash-visible evidence and bounded private journals, without model calls."""

import json
import os
import stat

import pytest

from src.sa.article_review_assets import ReviewAssets
from src.sa.article_review_transport_journal import AttemptJournal, read_private_attempts


@pytest.fixture
def assets(tmp_path):
    return ReviewAssets(tmp_path / 'private' / 'test', 'test')


IDENTITY = dict(batch_id='batch', unit_id='unit', request_sha256='a' * 64, round=0)


def pin(assets, value):
    return assets.put_blob(json.dumps(value).encode())


def test_sealed_segments_are_independent_of_live_journal(assets):
    journal = AttemptJournal(assets, IDENTITY, None)
    try:
        journal.append({'kind': 'attempt_start'}, None, 'now')
        journal.append({'kind': 'raw_chunk'}, b'visible response', 'now')
        journal.append({'kind': 'attempt_end'}, None, 'now')
        head = pin(assets, journal.descriptor(segments=journal.seal_segments()))
        path = assets.root / 'transport-journals' / journal.journal_id / 'events.bin'
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    finally:
        journal.close()
    path.unlink()
    rows = list(read_private_attempts(assets, head))
    assert len(rows) == 3 and rows[1]['data'] == b'visible response'
    assert rows[0]['request_sha256'] == IDENTITY['request_sha256']


def test_process_exit_leaves_synced_open_chain(assets):
    journal = AttemptJournal(assets, IDENTITY, None)
    journal.append({'kind': 'attempt_start'}, None, 'now')
    head = pin(assets, journal.descriptor())
    # A child dies without close/seal; the previously pinned start remains readable.
    pid = os.fork()
    if pid == 0:
        try:
            journal.append({'kind': 'raw_chunk'}, b'persisted before parser', 'now')
            os._exit(0)
        except BaseException:
            os._exit(1)
    _, status = os.waitpid(pid, 0)
    journal.close()
    assert os.waitstatus_to_exitcode(status) == 0
    rows = list(read_private_attempts(assets, head))
    assert rows[1]['data'] == b'persisted before parser'
    assert rows[-1]['event'] == {'kind': 'archive_unfinished', 'partial_tail_bytes': 0}


def test_partial_frame_is_retained_but_never_marked_complete(assets):
    journal = AttemptJournal(assets, IDENTITY, None)
    journal.append({'kind': 'attempt_start'}, None, 'now')
    head = pin(assets, journal.descriptor())
    os.write(journal.fd, b'\0\0\0')
    os.fsync(journal.fd)
    journal.close()
    rows = list(read_private_attempts(assets, head))
    assert rows[-1]['event']['partial_tail_bytes'] == 3


@pytest.mark.parametrize('alter', ['frame', 'anchor', 'identity'])
def test_integrity_and_start_anchor_are_checked(assets, alter):
    journal = AttemptJournal(assets, IDENTITY, None)
    journal.append({'kind': 'attempt_start'}, None, 'now')
    descriptor = journal.descriptor()
    if alter == 'frame':
        fd = os.open('events.bin', os.O_WRONLY | os.O_NOFOLLOW, dir_fd=journal.directory)
        try:
            os.pwrite(fd, b'X', 0)
        finally:
            os.close(fd)
    elif alter == 'anchor':
        descriptor['head_sha256'] = 'e' * 64
    else:
        descriptor['round'] = 1
    head = pin(assets, descriptor)
    journal.close()
    with pytest.raises(ValueError, match='journal_integrity'):
        list(read_private_attempts(assets, head))


def test_changed_permissions_or_replaced_path_fail_closed(assets):
    journal = AttemptJournal(assets, IDENTITY, None)
    path = assets.root / 'transport-journals' / journal.journal_id / 'events.bin'
    try:
        path.chmod(0o644)
        with pytest.raises(ValueError, match='review_path_unsafe'):
            journal.append({'kind': 'raw_chunk'}, b'not saved', 'now')
    finally:
        journal.close()
    other = AttemptJournal(assets, IDENTITY, None)
    directory = path.parent.parent / other.journal_id
    try:
        directory.rename(directory.with_name('replaced'))
        directory.mkdir(mode=0o700)
        with pytest.raises(ValueError, match='review_path_unsafe'):
            other.append({'kind': 'raw_chunk'}, b'not saved', 'now')
    finally:
        other.close()


def test_synced_before_return_and_write_failure_is_permanent(assets, monkeypatch):
    from src.sa import article_review_transport_journal as module
    journal = AttemptJournal(assets, IDENTITY, None)
    original, seen = os.fsync, []
    def sync(fd):
        if fd == journal.fd:
            seen.append(os.fstat(fd).st_size)
        return original(fd)
    monkeypatch.setattr(module.os, 'fsync', sync)
    try:
        journal.append({'kind': 'raw_chunk'}, b'durable', 'now')
        assert seen == [journal.size]
        def broken(fd):
            raise OSError('fixture')
        monkeypatch.setattr(module.os, 'fsync', broken)
        with pytest.raises(OSError):
            journal.append({'kind': 'raw_chunk'}, b'tail', 'now')
        with pytest.raises(ValueError, match='journal_unavailable'):
            journal.descriptor()
    finally:
        journal.close()


def test_legacy_private_events_are_still_readable(assets):
    old_body = assets.put_blob(b'legacy response')
    old = pin(assets, dict(schema_version=1, kind='private_transport_event', **IDENTITY,
        previous=None, event={'kind': 'raw_chunk'}, body={'digest': old_body, 'kind': 'output'}))
    journal = AttemptJournal(assets, IDENTITY, old)
    try:
        journal.append({'kind': 'attempt_start'}, None, 'now')
        journal.append({'kind': 'attempt_end'}, None, 'now')
        head = pin(assets, journal.descriptor(segments=journal.seal_segments()))
    finally:
        journal.close()
    rows = list(read_private_attempts(assets, head))
    assert rows[0]['data'] == b'legacy response'
    assert [r['event']['kind'] for r in rows] == ['raw_chunk', 'attempt_start', 'attempt_end']


def test_framing_limit_does_not_silently_drop_evidence(assets, monkeypatch):
    from src.sa import article_review_transport_journal as module
    journal = AttemptJournal(assets, IDENTITY, None)
    monkeypatch.setattr(module, '_JOURNAL_BYTES', journal.size + 10)
    try:
        with pytest.raises(ValueError, match='journal_limit'):
            journal.append({'kind': 'raw_chunk'}, b'evidence', 'now')
    finally:
        journal.close()
