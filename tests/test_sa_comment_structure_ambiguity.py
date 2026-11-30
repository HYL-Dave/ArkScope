"""Structural evidence must survive identity ambiguity and revision changes."""
import pytest

from src import sa_capture_store as store
from src.sa_native_host import _normalize_comment_ids
from src.tools.backends.sa_capture_backend import _prepare_comments_for_upsert
from tests.sa_scope_fixtures import accepted_article_scope
from tests.test_sa_comment_backfill_backend import backend, recent_policy
from tests.test_sa_comment_structure_store import setup_article, save, state
from tests.test_sa_comment_thread_structure import evidence


@pytest.mark.parametrize("incoming_id", ["B", "unknown-alias"])
def test_duplicate_retained_signatures_do_not_misidentify_observed_rows(backend, incoming_id):
    setup_article(backend)
    with store.connect(backend._sa_db) as conn:
        for cid in ("A", "B"):
            conn.execute("INSERT INTO sa_article_comments(article_id,comment_id,commenter,comment_text,comment_date) "
                         "VALUES ('9500129',?,'same author','Same retained text','2026-08-24T09:50:00+00:00')", (cid,))
    root = dict(evidence(incoming_id, incoming_id), commenter="same author", comment_text="Same retained text")
    save(backend, [root, evidence("child", incoming_id)])
    article, rows = state(backend)
    if incoming_id == "B":
        assert rows["B"]["root_comment_id"] == "B"
        assert rows["B"]["not_seen_in_complete_scan"] is None
        assert rows["child"]["root_comment_id"] == "B"
    else:
        assert article["structure_rebuilt_at"] is None
        assert all(row["root_relation_source"] == "unknown" for row in rows.values())
        assert all(row["not_seen_in_complete_scan"] is None for row in rows.values())


@pytest.mark.parametrize("stage", ["native", "writer"])
def test_many_to_one_mapping_cannot_promote_reply_or_dependent_rows_to_dom_root(stage):
    root = dict(evidence("syn_root", "syn_root"), commenter="same", comment_text="Repeated text", comment_date=None)
    reply = dict(evidence("syn_reply", "syn_root"), commenter="same", comment_text="Repeated text")
    raw = [root, reply, evidence("child", "syn_root")]
    prepared = _normalize_comment_ids("9500129", raw) if stage == "native" else _prepare_comments_for_upsert([], raw)
    assert len(prepared) == 2
    assert all(row["root_comment_id"] is None and row["root_relation_source"] == "unknown" for row in prepared)
    assert all(not row["structure_snapshot_complete"] for row in prepared)


def test_quick_capture_reappearance_is_not_invalidated_by_its_own_repair_request(backend):
    setup_article(backend)
    save(backend, [evidence("root", "root")])
    before, rows = state(backend)
    assert rows["retained"]["not_seen_in_complete_scan"] and not before["comment_backfill_pending"]
    backend.update_article_comments("9500129", [dict(evidence("retained", "retained"), comment_text="Retained content")],
        provider_comments_count=3, comment_scan_mode="quick", comment_scan_stop_reason="timeout",
        comment_target_revision=1, comment_scan_policy=recent_policy(scope="history", window_days=None, cutoff_at=None,
                                                                   deferred_historical_controls=0))
    after, rows = state(backend)
    assert after["comment_repair_target_revision"] == 2 and after["comment_backfill_pending"]
    assert after["structure_scan_id"] == before["structure_scan_id"]
    assert rows["retained"]["not_seen_in_complete_scan"] is None
    assert rows["retained"]["root_comment_id"] == "retained"
