"""Research snapshots describe retained evidence, not individual scan receipts."""

import json

import pytest

from src import sa_capture_store as store
from src.sa.article_reader import read_article
from tests.sa_scope_fixtures import accepted_article_scope
from tests.test_sa_comment_backfill_backend import backend
from tests.test_sa_comment_structure_store import save, setup_article, state
from tests.test_sa_comment_thread_structure import evidence


@pytest.fixture
def retained(backend):
    setup_article(backend)
    save(backend, [evidence("root", "root"), evidence("reply", "root", addressed="root")])
    return backend


def test_both_readers_expose_semantic_structure_without_scan_receipts(retained):
    for result in (read_article(retained._sa_db, "9500129", comment_limit=10),
                   retained.get_sa_article_with_comments("9500129")):
        assert not {"structure_rebuilt_at", "structure_scan_id", "structure_target_revision",
                    "structure_version"} & result.keys()
        rows = {row["comment_id"]: row for row in result["comments"]}
        assert rows["root"]["root_comment_id"] == rows["reply"]["root_comment_id"] == "root"
        assert rows["reply"]["root_relation_source"] == "dom"
        assert rows["reply"]["addressed_comment_id"] == "root"
        assert rows["reply"]["addressed_relation_source"] == "mention_inferred"
        assert rows["retained"]["not_seen_in_complete_scan"] is True
        assert rows["reply"]["not_seen_in_complete_scan"] is False
        for row in rows.values():
            assert not {"root_scan_id", "root_observed_at", "structure_version",
                        "last_seen_complete_scan_id"} & row.keys()
    article, rows = state(retained)
    assert article["structure_scan_id"] and article["structure_rebuilt_at"]
    assert rows["reply"]["root_scan_id"] == article["structure_scan_id"]
    assert rows["retained"]["not_seen_in_complete_scan"] == article["structure_scan_id"]


@pytest.mark.parametrize("sql", [
    "UPDATE sa_article_comments SET root_scan_id='next-scan'",
    "UPDATE sa_article_comments SET root_observed_at='2026-10-12T00:00:00Z'",
    "UPDATE sa_article_comments SET structure_version=2",
    "UPDATE sa_article_comments SET last_seen_complete_scan_id='next-complete-scan'",
    "UPDATE sa_article_comments SET not_seen_in_complete_scan='next-absent-scan' WHERE comment_id='retained'",
    "UPDATE sa_articles SET structure_scan_id='next-scan'",
    "UPDATE sa_articles SET structure_rebuilt_at='2026-10-12T00:00:00Z'",
    "UPDATE sa_articles SET structure_version=2, structure_target_revision=2",
])
def test_scan_bookkeeping_alone_does_not_invalidate_continuation(retained, sql):
    first = read_article(retained._sa_db, "9500129", comment_limit=1)
    with store.connect(retained._sa_db) as conn:
        conn.execute(sql)
    page = read_article(retained._sa_db, "9500129", comment_offset=1, snapshot_id=first["snapshot_id"])
    assert page["status"] == "ok", page
    assert page["snapshot_id"] == first["snapshot_id"]


def test_real_identical_rescan_preserves_continuation_with_fresh_receipts(retained, monkeypatch):
    first = read_article(retained._sa_db, "9500129", comment_limit=1)
    before, _ = state(retained)
    monkeypatch.setattr(store, "now_ts", lambda: "2026-10-12T00:00:00+00:00")
    result = save(retained, [evidence("root", "root"), evidence("reply", "root", addressed="root")])
    after, _ = state(retained)
    assert result["net_new_comments"] == result["changed_comments"] == 0
    assert after["structure_scan_id"] != before["structure_scan_id"]
    assert after["comments_fetched_at"] != before["comments_fetched_at"]
    page = read_article(retained._sa_db, "9500129", comment_offset=1, snapshot_id=first["snapshot_id"])
    assert page["status"] == "ok", page
    assert page["snapshot_id"] == first["snapshot_id"]
    assert page["coverage"]["comments"]["fetched_at"] == after["comments_fetched_at"]


@pytest.mark.parametrize("sql", [
    "UPDATE sa_article_comments SET root_comment_id='reply' WHERE comment_id='reply'",
    "UPDATE sa_article_comments SET root_relation_source='unknown' WHERE comment_id='reply'",
    "UPDATE sa_article_comments SET addressed_comment_id='retained' WHERE comment_id='reply'",
    "UPDATE sa_article_comments SET addressed_relation_source='unknown' WHERE comment_id='reply'",
    "UPDATE sa_article_comments SET not_seen_in_complete_scan=NULL WHERE comment_id='retained'",
    "UPDATE sa_article_comments SET not_seen_in_complete_scan='absent' WHERE comment_id='reply'",
    "UPDATE sa_articles SET comment_scan_stop_reason='timeout'",
    "UPDATE sa_articles SET comment_backfill_pending=1",
])
def test_semantic_structure_or_coverage_change_invalidates_continuation(retained, sql):
    first = read_article(retained._sa_db, "9500129", comment_limit=1)
    with store.connect(retained._sa_db) as conn:
        conn.execute(sql)
    page = read_article(retained._sa_db, "9500129", comment_offset=1, snapshot_id=first["snapshot_id"])
    assert page["error_code"] == "sa_article_snapshot_changed"


@pytest.mark.parametrize("scope", ["history", "recent"])
def test_policy_reference_time_is_only_semantic_for_a_moving_recent_window(retained, scope):
    with store.connect(retained._sa_db) as conn:
        policy = json.loads(conn.execute("SELECT comment_scan_policy FROM sa_articles").fetchone()[0])
        if scope == "recent":
            policy.update(scope="recent", window_days=30, cutoff_at="2026-08-25T12:00:00Z")
            conn.execute("UPDATE sa_articles SET comment_scan_policy=?", (json.dumps(policy),))
    first = read_article(retained._sa_db, "9500129", comment_limit=1)
    policy["reference_at"] = "2026-09-25T12:00:00Z"
    if scope == "recent":
        policy["cutoff_at"] = "2026-08-26T12:00:00Z"
    with store.connect(retained._sa_db) as conn:
        conn.execute("UPDATE sa_articles SET comment_scan_policy=?", (json.dumps(policy),))
    page = read_article(retained._sa_db, "9500129", comment_offset=1, snapshot_id=first["snapshot_id"])
    if scope == "history":
        assert page["status"] == "ok", page
    else:
        assert page["error_code"] == "sa_article_snapshot_changed"


@pytest.mark.parametrize("before,after,changed", [
    (None, "2026-10-12T00:00:00Z", True),
    ("2026-10-11T00:00:00Z", None, True),
    ("2026-10-11T00:00:00Z", "2026-10-12T00:00:00Z", False),
])
def test_comment_capture_time_preserves_missingness_not_receipt_value(retained, before, after, changed):
    with store.connect(retained._sa_db) as conn:
        conn.execute("UPDATE sa_article_comments SET fetched_at=? WHERE comment_id='reply'", (before,))
    first = read_article(retained._sa_db, "9500129", comment_limit=1)
    with store.connect(retained._sa_db) as conn:
        conn.execute("UPDATE sa_article_comments SET fetched_at=? WHERE comment_id='reply'", (after,))
    page = read_article(retained._sa_db, "9500129", comment_id="reply", snapshot_id=first["snapshot_id"])
    if changed:
        assert page["error_code"] == "sa_article_snapshot_changed"
    else:
        assert page["status"] == "ok"
        assert page["comments"][0]["fetched_at"] == after
