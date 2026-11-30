"""Durable comment handoffs use the source store, not browser memory."""

from datetime import datetime, timezone

import pytest

from src import sa_capture_store as store
from src.tools.data_access import DataAccessLayer
from tests.sa_scope_fixtures import accepted_article_scope
from tests.test_sa_comment_backfill_backend import backend, seed, scan, meta, comment, row, recent_policy


def request(backend, aid, count):
    from src.sa.comment_repair import request_comment_repair
    with store.connect(backend._sa_db) as conn:
        conn.execute("BEGIN IMMEDIATE")
        return request_comment_repair(conn, aid, count)


@pytest.mark.parametrize("count", [200, 637, None])
def test_large_or_unknown_thread_handoff_is_durable_before_quick_completion(backend, tmp_path, count):
    seed(backend, "9500136", count=count or 0)
    incoming = meta("9500136", count or 0)
    if count is None:
        incoming.pop("comments_count_observed_at")
    result = DataAccessLayer(base_path=tmp_path, backend=backend).save_sa_articles_meta([incoming])
    assert result["need_comments"] == []
    assert result["comment_backlog"] == {"pending_articles": 1, "recovery_mode": "backfill"}
    with store.connect(backend._sa_db, read_only=True) as conn:
        target = dict(conn.execute("SELECT * FROM sa_articles WHERE article_id='9500136'").fetchone())
    assert target["comment_backfill_pending"] == 1
    assert target["comment_repair_target_revision"] == 1
    assert target["comments_fetched_at"] is None


def test_nonterminal_unchanged_thread_never_reenters_quick_scan(backend, tmp_path):
    seed(backend, "9500133", count=635)
    backend.update_article_comments("9500133", [comment()], provider_comments_count=635,
        comment_scan_mode="quick", comment_scan_stop_reason="timeout", comment_scan_policy=recent_policy())
    with store.connect(backend._sa_db) as conn:
        conn.execute("UPDATE sa_articles SET comment_scan_attempted_at='2020-01-01T00:00:00Z'")
    result = DataAccessLayer(base_path=tmp_path, backend=backend).save_sa_articles_meta([meta("9500133", 635)])
    assert result["need_comments"] == []
    assert result["comment_backlog"]["pending_articles"] == 1


def test_first_body_capture_is_not_held_behind_comment_handoff(backend, tmp_path):
    backend.upsert_sa_articles_meta([meta("9500143", 188)])
    result = DataAccessLayer(base_path=tmp_path, backend=backend).save_sa_articles_meta([meta("9500143", 188)])
    assert result["need_content"][0]["comments_allowed"] is False
    assert result["comment_backlog"]["pending_articles"] == 1
    assert row(backend, "9500143")["comments_fetched_at"] is None


def test_unchanged_pending_requests_coalesce_and_new_count_has_new_revision(backend):
    seed(backend, "9500140", count=532)
    assert request(backend, "9500140", 532) == 1
    assert request(backend, "9500140", 532) == 1
    assert request(backend, "9500140", 533) == 2


def test_old_terminal_result_cannot_clear_new_target(backend):
    seed(backend, "9500140", count=532)
    old = request(backend, "9500140", 532)
    request(backend, "9500140", 533)
    result = backend.update_article_comments("9500140", [comment()], provider_comments_count=532,
        comment_scan_mode="backfill", comment_scan_stop_reason="stable_bottom", comment_scan_stable_bottom_rounds=5,
        comment_target_revision=old)
    assert result["comment_backfill_pending"] is True
    assert result["comment_target_revision"] == 2
    assert row(backend, "9500140")["comments"][0]["comment_id"] == "c1"


def test_due_selection_rotates_attempted_target_behind_never_attempted(backend):
    from src.sa.comment_repair import repair_status
    from src.sa.article_acquisition_settings import ArticleAcquisitionSettings
    for aid in ["9500136", "9500140", "9500143"]:
        seed(backend, aid, count=500)
        request(backend, aid, 500)
    with store.connect(backend._sa_db) as conn:
        conn.execute("UPDATE sa_articles SET comment_repair_attempted_at='2026-10-01T00:00:00Z' WHERE article_id='9500136'")
        result = repair_status(conn, settings=ArticleAcquisitionSettings(), context={"status":"ok"},
            now=datetime(2026, 10, 3, tzinfo=timezone.utc))
    assert result["pending_articles"] == 3
    assert result["target"]["article_id"] == "9500140"
    assert result["target"]["target_revision"] == 1


def test_handoff_failure_cannot_report_complete_metadata_sync(backend, tmp_path, monkeypatch):
    seed(backend, "9500136", count=637)
    def unavailable(*args, **kwargs):
        raise RuntimeError("source store unavailable")
    monkeypatch.setattr(backend, "request_comment_repairs", unavailable, raising=False)
    result = DataAccessLayer(base_path=tmp_path, backend=backend).save_sa_articles_meta([meta("9500136", 637)])
    assert result["status"] == "deferred"
    assert result["reason"] == "comment_handoff_failed"
def test_navigation_cap_keeps_unfinished_bodies_explicit(backend, tmp_path):
    from tests.test_sa_comment_backfill_backend import meta
    dal = DataAccessLayer(base_path=tmp_path, backend=backend)
    result = dal.save_sa_articles_meta([meta(str(aid), 0) for aid in range(10001,10007)])
    assert len(result["need_content"]) == 4
    assert result["required_body_pending"] == 2


def test_unselected_small_probes_are_durable_before_routine_omits_them(backend, tmp_path):
    from tests.test_sa_comment_backfill_backend import meta, scan
    aids = [str(aid) for aid in range(10001,10007)]
    for aid in aids:
        seed(backend, aid, count=2)
        scan(backend, aid, count=2)
    result = DataAccessLayer(base_path=tmp_path,backend=backend).save_sa_articles_meta([meta(aid,3) for aid in aids])
    assert len(result["need_comments"]) == 4
    selected = {item["article_id"] for item in result["need_comments"]}
    with store.connect(backend._sa_db,read_only=True) as conn:
        held = {record[0] for record in conn.execute("SELECT article_id FROM sa_articles WHERE comment_backfill_pending=1")}
    assert held == set(aids)-selected
    assert result["comment_backlog"]["pending_articles"] == 2


@pytest.mark.parametrize("ack", [None,{}, {"9500136":False}])
def test_handoff_requires_ack_for_every_requested_target(backend,tmp_path,monkeypatch,ack):
    seed(backend,"9500136",count=637)
    monkeypatch.setattr(backend,"request_comment_repairs",lambda targets:ack)
    result = DataAccessLayer(base_path=tmp_path,backend=backend).save_sa_articles_meta([meta("9500136",637)])
    assert result["status"] == "deferred"
    assert result["reason"] == "comment_handoff_failed"


def test_body_only_capture_persists_changed_small_comment_work(backend, tmp_path):
    seed(backend, "9500143", count=2)
    scan(backend, "9500143", count=2)
    with store.connect(backend._sa_db) as conn:
        conn.execute("UPDATE sa_articles SET body_markdown=NULL, detail_fetched_at=NULL WHERE article_id='9500143'")
    result = DataAccessLayer(base_path=tmp_path, backend=backend).save_sa_articles_meta([meta("9500143", 3)])
    assert result["need_content"][0]["comments_allowed"] is False
    assert result["comment_backlog"]["pending_articles"] == 1
    with store.connect(backend._sa_db, read_only=True) as conn:
        target = conn.execute("SELECT comment_backfill_pending, comment_repair_target_count FROM sa_articles WHERE article_id='9500143'").fetchone()
    assert tuple(target) == (1, 3)


def test_body_enrichment_does_not_drop_changed_small_comment_probe(backend, tmp_path, monkeypatch):
    seed(backend, "9500143", count=2)
    scan(backend, "9500143", count=2)
    monkeypatch.setattr(backend, "reconcile_sa_articles", lambda **kwargs: {
        "status": "ok", "enrichment": [{"article_id": "9500143", "url": meta("9500143", 3)["url"]}]})
    result = DataAccessLayer(base_path=tmp_path, backend=backend).save_sa_articles_meta([meta("9500143", 3)])
    assert result["need_comments"] == []
    assert result["reconciliation"]["enrichment"][0]["comments_allowed"] is False
    assert result["comment_backlog"]["pending_articles"] == 1
    with store.connect(backend._sa_db, read_only=True) as conn:
        assert conn.execute("SELECT comment_backfill_pending FROM sa_articles WHERE article_id='9500143'").fetchone()[0] == 1


def test_unscanned_pending_request_keeps_its_count_and_revision(backend, tmp_path):
    seed(backend, "9500136", count=637)
    request(backend, "9500136", 637)
    DataAccessLayer(base_path=tmp_path, backend=backend).save_sa_articles_meta([meta("9500143", 3)])
    with store.connect(backend._sa_db, read_only=True) as conn:
        saved = conn.execute("SELECT comment_repair_target_revision, comment_repair_target_count FROM sa_articles WHERE article_id='9500136'").fetchone()
    assert tuple(saved) == (1, 637)


def test_terminal_small_probe_uses_current_target_revision(backend, tmp_path):
    seed(backend, "9500136", count=2)
    revision = request(backend, "9500136", 2)
    backend.update_article_comments("9500136", [comment()], provider_comments_count=2,
        comment_scan_mode="backfill", comment_scan_stop_reason="stable_bottom", comment_scan_stable_bottom_rounds=5,
        comment_scan_policy=recent_policy(scope="history", window_days=None, cutoff_at=None), comment_target_revision=revision)
    result = DataAccessLayer(base_path=tmp_path, backend=backend).save_sa_articles_meta([meta("9500136", 3)])
    assert result["need_comments"][0]["comment_target_revision"] == revision


def test_unusable_legacy_target_does_not_block_a_valid_due_target(backend):
    from src.sa.comment_repair import repair_status
    from src.sa.article_acquisition_settings import ArticleAcquisitionSettings
    for aid in ["9500136", "9500143"]:
        seed(backend, aid, count=637)
        request(backend, aid, 637)
    with store.connect(backend._sa_db) as conn:
        conn.execute("UPDATE sa_articles SET url=url||'?source=legacy' WHERE article_id='9500136'")
        result = repair_status(conn, settings=ArticleAcquisitionSettings(), context={"status": "ok"},
                               now=datetime(2026, 10, 3, tzinfo=timezone.utc))
        assert result["pending_articles"] == 2
        assert result["blocked_articles"] == 1
        assert result["target"]["article_id"] == "9500143"
        assert conn.execute("SELECT comment_backfill_pending FROM sa_articles WHERE article_id='9500136'").fetchone()[0] == 1


def test_large_representable_setting_never_overflows_status_time(backend):
    from src.sa.comment_repair import repair_status
    from src.sa.article_acquisition_settings import ArticleAcquisitionSettings
    seed(backend, "9500136", count=637)
    request(backend, "9500136", 637)
    with store.connect(backend._sa_db) as conn:
        conn.execute("UPDATE sa_articles SET comment_repair_attempted_at='2026-10-01T00:00:00Z'")
        result = repair_status(conn, settings=ArticleAcquisitionSettings(comment_repair_interval_seconds=2**53-1),
                               context={"status": "ok"}, now=datetime(2026, 10, 3, tzinfo=timezone.utc))
    assert result["pending_articles"] == 1
    assert result["target"] is None
    assert result["next_eligible_at"] is None


@pytest.mark.parametrize("mode", ["full", "backfill"])
@pytest.mark.parametrize("combined", [False, True])
@pytest.mark.parametrize("newer_request", [False, True])
def test_explicit_scan_finishes_only_the_revision_selected_before_traversal(backend, tmp_path, mode, combined, newer_request):
    from tests.test_sa_article_body_quality import PROSE
    seed(backend, "9500136", count=637)
    revision = request(backend, "9500136", 637)
    dal = DataAccessLayer(base_path=tmp_path, backend=backend)
    selected = dal.save_sa_articles_meta([meta("9500136", 637)], mode=mode)["need_comments"][0]
    assert selected["comment_target_revision"] == revision
    if newer_request:
        request(backend, "9500136", 638)
    kwargs = dict(provider_comments_count=637, comment_scan_mode=mode, comment_scan_stop_reason="stable_bottom",
                  comment_scan_stable_bottom_rounds=5, comment_target_revision=selected["comment_target_revision"])
    if combined:
        result = dal.save_sa_article_with_comments("9500136", PROSE, [comment()], **kwargs)
        assert result["body_saved"] is True
    else:
        result = dal.save_sa_comments_only("9500136", [comment()], **kwargs)
    assert result["comment_backfill_pending"] is newer_request
    assert result["comment_target_revision"] == revision + int(newer_request)


@pytest.mark.parametrize("revision", [0, 1])
@pytest.mark.parametrize("combined", [False, True])
def test_terminal_recent_scan_keeps_an_existing_history_request(backend, tmp_path, revision, combined):
    from src.sa.comment_repair import repair_status
    from src.sa.article_acquisition_settings import ArticleAcquisitionSettings
    from tests.test_sa_article_body_quality import PROSE
    seed(backend, "9500136", count=637)
    scan(backend, "9500136", count=637)
    assert row(backend, "9500136")["comment_recovery_state"] == "repaired"
    if revision:
        assert request(backend, "9500136", 637) == revision
    else:
        with store.connect(backend._sa_db) as conn:
            conn.execute("UPDATE sa_articles SET comment_backfill_pending=1 WHERE article_id='9500136'")
    dal = DataAccessLayer(base_path=tmp_path, backend=backend)
    kwargs = dict(provider_comments_count=637, comment_scan_mode="backfill", comment_scan_stop_reason="stable_bottom",
                  comment_scan_stable_bottom_rounds=5, comment_scan_policy=recent_policy(deferred_historical_controls=2),
                  comment_target_revision=revision)
    if combined:
        result = dal.save_sa_article_with_comments("9500136", PROSE, [comment()], **kwargs)
    else:
        result = dal.save_sa_comments_only("9500136", [comment()], **kwargs)
    assert result["comment_scan_usable"] is True
    assert result["comment_backfill_pending"] is True
    with store.connect(backend._sa_db, read_only=True) as conn:
        status = repair_status(conn, settings=ArticleAcquisitionSettings(), context={"status": "ok"},
                               now=datetime.now(timezone.utc), manual=True)
    assert status["pending_articles"] == 1
    assert status["target"]["target_revision"] == revision


@pytest.mark.parametrize("path", ["body", "enrichment", "inline"])
@pytest.mark.parametrize("count", [0, 2])
def test_first_positive_observation_is_durable_only_when_its_small_probe_is_omitted(backend, tmp_path, monkeypatch, path, count):
    from tests.test_sa_article_body_quality import PROSE
    unknown = meta("9500143", 0)
    unknown.pop("comments_count_observed_at")
    dal = DataAccessLayer(base_path=tmp_path, backend=backend)
    dal.save_sa_articles_meta([unknown])
    revision = row(backend, "9500143")["comment_repair_target_revision"]
    backend.update_article_comments("9500143", [comment()], provider_comments_count=None,
        comment_scan_mode="backfill", comment_scan_stop_reason="stable_bottom", comment_scan_stable_bottom_rounds=5,
        comment_scan_policy=recent_policy(scope="history", window_days=None, cutoff_at=None),
        comment_target_revision=revision)
    before = row(backend, "9500143")
    assert before["provider_comments_count_at_last_scan"] is None
    assert before["comment_backfill_pending"] == 0
    if path != "body":
        backend.save_article_with_comments("9500143", PROSE, [], capture_comments=False)
    if path == "enrichment":
        monkeypatch.setattr(backend, "reconcile_sa_articles", lambda **kwargs: {
            "status": "ok", "enrichment": [{"article_id": "9500143", "url": unknown["url"]}]})
    result = dal.save_sa_articles_meta([meta("9500143", count)])
    assert len(result["need_content"]) == int(path == "body")
    omitted = path in {"body", "enrichment"} and count > 0
    assert len(result["need_comments"]) == int(path == "inline" and count > 0)
    assert bool(row(backend, "9500143")["comment_backfill_pending"]) is omitted
    if omitted:
        assert result["comment_backlog"]["pending_articles"] == 1
        assert row(backend, "9500143")["comment_repair_target_revision"] == revision + 1
    else:
        assert "comment_backlog" not in result
