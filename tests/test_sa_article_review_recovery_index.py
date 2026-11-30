"""Cleared journals are not re-walked on startup/resume/backup."""

import asyncio

from src.sa.article_review_execution_state import recovery_batches
from src.sa.article_review_executor import execution_state
from tests.test_sa_article_review_attempt_executor import configure
from tests.test_sa_article_review_backup import backup, synthetic_profile
from tests.test_sa_article_review_executor import batch_case, private_config
from tests.test_sa_article_review_safeguard_followup import service_for


def test_cleared_attempts_need_no_repeated_archive_walk(batch_case, synthetic_profile, tmp_path, monkeypatch):
    from src.sa import article_review_transport_journal as journal
    executor, fake, bid, _ = configure(batch_case, retry_enabled=False)
    final = asyncio.run(executor.run(bid))
    assert final["state"] == "completed"
    assert not list(executor.assets.root.glob("transport-journals/*"))
    with executor.store._connection() as conn:
        assert recovery_batches(conn) == []
    repeated = []
    def forbidden(*args, **kwargs):
        repeated.append(1)
        raise AssertionError("cleared archive was walked again")
    monkeypatch.setattr(journal, "read_private_attempts", forbidden)
    monkeypatch.setattr(journal, "read_latest_attempt", forbidden)
    monkeypatch.setattr(journal, "remove_pinned_spool", forbidden)
    app = service_for(executor, batch_case[2])
    for _ in range(3):
        app.recover()
        assert not app.recovery_issues
        executor.recover_transport_archives(bid)
    assert repeated == []
    executor.resume(bid, request_id="completed-indexed-resume")
    done = asyncio.run(executor.run(bid))
    assert done["usage"] == final["usage"] and fake.calls == ["dossier", "comparison"]
    profile, path = synthetic_profile
    case = dict(store=executor.store, profile=profile, profile_path=path, tmp=tmp_path)
    assert backup(case).status == "sealed"
    assert repeated == []


def test_pending_cleanup_is_retried_without_revisiting_cleared_peer(batch_case, monkeypatch):
    from src.sa import article_review_transport_journal as journal
    executor, fake, bid, _ = configure(batch_case, retry_enabled=False)
    remove, attempts = journal.remove_pinned_spool, []
    blocked = [None]
    def fail_once_owner(store, head):
        attempts.append(head)
        if blocked[0] is None:
            blocked[0] = head
        if head == blocked[0]:
            raise PermissionError("synthetic cleanup unavailable")
        return remove(store, head)
    monkeypatch.setattr(journal, "remove_pinned_spool", fail_once_owner)
    final = asyncio.run(executor.run(bid))
    assert final["state"] == "completed" and len(attempts) == 2
    with executor.store._connection() as conn:
        assert recovery_batches(conn) == [bid]
    attempts.clear()
    executor.recover_transport_archives(bid)
    assert attempts == [blocked[0]]
    monkeypatch.setattr(journal, "remove_pinned_spool", remove)
    executor.recover_transport_archives(bid)
    with executor.store._connection() as conn:
        assert recovery_batches(conn) == []
    assert not list(executor.assets.root.glob("transport-journals/*"))
    assert execution_state(executor.store, bid) == final
