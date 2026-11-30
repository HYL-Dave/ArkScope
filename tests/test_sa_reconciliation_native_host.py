from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from unittest.mock import MagicMock

from src import sa_capture_store
import src.sa_native_host as host
from src.tools.backends.sa_capture_backend import SACaptureBackend
from src.tools.data_access import DataAccessLayer
from tests.sa_scope_fixtures import accepted_article_scope


def _dal_with_backend(backend) -> DataAccessLayer:
    dal = DataAccessLayer.__new__(DataAccessLayer)
    dal._backend = backend
    return dal


def test_native_article_metadata_reconcile_retains_corrected_trim(accepted_article_scope, tmp_path):
    from src.sa.holding_period_articles import plan_period_article_links, article_evidence_sha256, apply_period_article_links
    from tests.sa_period_article_fixtures import create_case
    path = tmp_path / "periods.db"
    conn, projection = create_case(path)
    decisions = plan_period_article_links(conn, projection)
    proof = article_evidence_sha256(conn, projection)
    conn.execute("BEGIN IMMEDIATE")
    apply_period_article_links(conn, decisions, expected_evidence_sha256=proof)
    conn.commit()
    backend = SACaptureBackend(sa_db=str(path), market_db=str(tmp_path / "unused.db"))
    result = host._handle_save_articles_meta(_dal_with_backend(backend), {"articles":[{
        "article_id":"9500138", "url":"https://seekingalpha.com/alpha-picks/articles/9500138-fixture",
        "title":"Stock Sell: QXAT partial sale", "published_date":"2054-09-08", "list_ticker":"QXAT"}]})
    assert result["status"] == "ok"
    roles = conn.execute("SELECT role FROM sa_pick_article_links WHERE article_id='9500138' AND revoked_at IS NULL").fetchall()
    assert [r[0] for r in roles] == ["update", "update"]
    conn.close()


def test_pick_refresh_and_article_meta_capture_commit_before_separate_reconciliation(accepted_article_scope):
    pick_calls = []

    class PickDal:
        def apply_sa_refresh(self, **kwargs):
            pick_calls.append(("capture_picks", kwargs["scope"]))
            return 1

        def reconcile_sa_articles(self, **kwargs):
            pick_calls.append(("reconcile", kwargs))
            raise RuntimeError("private sqlite path")

        def record_sa_refresh_failure(self, *args, **kwargs):
            raise AssertionError("reconciliation must not poison capture metadata")

    pick_result = host._handle_refresh(
        PickDal(),
        "current",
        [{"symbol": "QXAE", "picked_date": "2054-07-15"}],
        datetime(2054, 7, 18, tzinfo=timezone.utc),
    )
    assert pick_calls[0] == ("capture_picks", "current")
    assert pick_calls[1][0] == "reconcile"
    assert pick_calls[1][1]["pick_keys"] == [("QXAE", "2054-07-15")]
    assert pick_result["status"] == "ok"
    assert pick_result["count"] == 1
    assert pick_result["reconciliation"] == {
        "status": "failed",
        "error_code": "reconciliation_failed",
        "enrichment": [],
    }
    assert "private sqlite path" not in json.dumps(pick_result)

    meta_calls = []

    class MetaBackend:
        def __init__(self):
            self.captured = False

        def article_acquisition_context(self):
            return {"status": "ok"}

        def query_sa_articles(self, **kwargs):
            old = {
                "article_id": "old-bodyless",
                "url": "https://sa/old-bodyless",
                "has_content": False,
            }
            current = {
                "article_id": "9500133",
                "url": "https://sa/9500133",
                "has_content": False,
            }
            return [old, current] if self.captured else [old]

        def upsert_sa_articles_meta(self, articles):
            meta_calls.append(("capture_meta", tuple(a["article_id"] for a in articles)))
            self.captured = True
            return len(articles)

        def sanitize_corrupted_sa_comments_counts(self):
            return 0

        def request_comment_repairs(self, targets):
            return {aid:1 for aid in targets}

        def reconcile_sa_articles(self, **kwargs):
            meta_calls.append(("reconcile", kwargs))
            raise RuntimeError("secret database detail")

    meta_dal = _dal_with_backend(MetaBackend())
    meta_dal._compute_unresolved_symbols = lambda: []
    meta_result = meta_dal.save_sa_articles_meta(
        [{"article_id": "9500133", "url": "https://sa/9500133"}],
        mode="quick",
    )
    assert meta_calls[0] == ("capture_meta", ("9500133",))
    assert meta_calls[1][0] == "reconcile"
    assert meta_calls[1][1]["article_ids"] == ["9500133"]
    assert meta_result["need_content"] == [
        {"article_id": "9500133", "url": "https://sa/9500133", "comment_scan_mode": "backfill",
         "comments_allowed":False,"comment_target_revision":1}
    ]
    assert meta_result["reconciliation"]["status"] == "failed"
    assert "secret database detail" not in json.dumps(meta_result)


def test_save_article_content_commits_before_reconciliation_failure_and_stays_ok(monkeypatch):
    monkeypatch.setattr(host, "_article_scope_decision", lambda msg: {"status":"ok", "allowed":True})
    calls = []

    class Backend:
        def __init__(self):
            pass

        def save_article_with_comments(
            self, article_id, body_markdown, comments, *,
            body_capture=None,
            detail_ticker=None, detail_ticker_observed_at=None,
            provider_comments_count=None, comment_scan_mode="quick",
            comment_scan_stop_reason=None, comment_scan_stable_bottom_rounds=0,
            comment_scan_policy=None,
        ):
            assert body_capture is None
            calls.append((
                "capture_body", article_id, body_markdown, detail_ticker,
                provider_comments_count, comment_scan_mode,
                comment_scan_stop_reason, comment_scan_stable_bottom_rounds,
            ))
            return {
                "ok": True,
                "prepared_comments": 0,
                "stored_comments_total": 0,
                "net_new_comments": 0,
            }

        def reconcile_sa_articles(self, **kwargs):
            calls.append((
                "reconcile",
                tuple(kwargs["article_ids"]),
                kwargs["max_events"],
                kwargs["enrichment_limit"],
            ))
            raise RuntimeError("synthetic sql failure")

    response = host._handle_save_article_content(_dal_with_backend(Backend()), {
        "article_id": "9500133",
        "body_markdown": "body",
        "detail_ticker": "QXAE",
        "detail_ticker_observed_at": "2054-07-18T12:00:00Z",
        "provider_comments_count": 265,
        "comment_scan_mode": "full",
        "comment_scan_stop_reason": "stable_bottom",
        "comment_scan_stable_bottom_rounds": 4,
        "comments": [],
    })
    assert calls == [
        (
            "capture_body", "9500133", "body", "QXAE", 265, "full",
            "stable_bottom", 4,
        ),
        ("reconcile", ("9500133",), 100, 4),
    ]
    assert response["status"] == "ok"
    assert response["article_id"] == "9500133"
    assert response["reconciliation"] == {
        "status": "failed",
        "error_code": "reconciliation_failed",
        "enrichment": [],
    }
    assert "synthetic sql failure" not in json.dumps(response)


def test_save_article_content_passes_detail_ticker_without_manual_symbol_injection(monkeypatch):
    monkeypatch.setattr(host, "_article_scope_decision", lambda msg: {"status":"ok", "allowed":True})
    class Dal:
        def __init__(self):
            self.capture_kwargs = None

        def save_sa_article_with_comments(self, *args, **kwargs):
            self.capture_kwargs = kwargs
            return {
                "ok": True,
                "reconciliation": {"status": "ok", "enrichment": []},
            }

    dal = Dal()
    result = host._handle_save_article_content(dal, {
        "article_id": "9500133",
        "body_markdown": "body",
        "detail_ticker": "QXAE",
        "detail_ticker_observed_at": "2054-07-18T12:00:00Z",
        "provider_comments_count": 265,
        "comment_scan_mode": "backfill",
        "comment_scan_stop_reason": "stable_bottom",
        "comment_scan_stable_bottom_rounds": 5,
        "symbol": "WRONG-MANUAL-SYMBOL",
        "comments": [],
    })
    assert result["status"] == "ok"
    assert dal.capture_kwargs == {
        "body_capture": None,
        "comment_scan_policy": None,
        "detail_ticker": "QXAE",
        "detail_ticker_observed_at": "2054-07-18T12:00:00Z",
        "provider_comments_count": 265,
        "comment_scan_mode": "backfill",
        "comment_scan_stop_reason": "stable_bottom",
        "comment_scan_stable_bottom_rounds": 5,
    }


def test_save_comments_only_forwards_recovery_scan_evidence():
    dal = MagicMock()
    dal.save_sa_comments_only.return_value = {
        "prepared_comments": 0,
        "stored_comments_total": 592,
        "net_new_comments": 0,
        "comment_scan_usable": False,
        "comment_recovery_state": "pending",
    }
    result = host._handle_save_comments_only(dal, {
        "article_id": "a1",
        "comments": [],
        "provider_comments_count": 12,
        "comment_scan_mode": "backfill",
        "comment_scan_stop_reason": "stable_bottom",
        "comment_scan_stable_bottom_rounds": 5,
    })
    dal.save_sa_comments_only.assert_called_once_with(
        "a1",
        [],
        provider_comments_count=12,
        comment_scan_mode="backfill",
        comment_scan_stop_reason="stable_bottom",
        comment_scan_stable_bottom_rounds=5,
        comment_scan_policy=None,
    )
    assert result["status"] == "ok"
    assert result["comment_scan_usable"] is False
    assert result["comment_recovery_state"] == "pending"


def test_get_reconciliation_queue_action_is_read_only_and_sanitized(
    tmp_path, monkeypatch
):
    path = tmp_path / "current.db"
    with closing(sa_capture_store.connect(str(path))) as conn, conn:
        conn.execute("INSERT INTO sa_pick_lineages(lineage_id,symbol_key,picked_date,created_at) "
                     "VALUES(7,'QXAE','2054-07-15','synthetic')")
        conn.execute("INSERT INTO sa_alpha_picks(lineage_id,symbol,company,picked_date,portfolio_status,raw_data) "
                     "VALUES(7,'QXAE','Juniper Vale','2054-07-15','current','do-not-expose')")
    backend = SACaptureBackend(
        sa_db=str(path),
        market_db=str(tmp_path / "market_data.db"),
    )
    dal = _dal_with_backend(backend)
    monkeypatch.setattr(
        "src.tools.data_access.DataAccessLayer", lambda *args, **kwargs: dal
    )

    def state():
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            return (db.execute("PRAGMA user_version").fetchone()[0],
                    db.execute("SELECT COUNT(*) FROM sa_pick_article_links").fetchone()[0],
                    db.execute("SELECT COUNT(*) FROM sa_pick_article_decisions").fetchone()[0])

    before = state()
    first = host.handle_message({"action": "get_reconciliation_queue", "limit": 50})
    assert set(first) == {"status", "total", "events"}
    assert (first["status"], first["total"]) == ("ok", 1)
    event, = first["events"]
    assert set(event) == {"lineage_id", "symbol", "company", "role", "subtype", "event_anchor_date",
                          "reason_code", "current_link", "candidates"}
    assert (event["lineage_id"], event["symbol"], event["role"], event["event_anchor_date"]) == (
        7, "QXAE", "entry", "2054-07-15")
    assert event["current_link"] is None and event["candidates"] == []
    assert state() == before
    assert host.handle_message({"action": "get_reconciliation_queue", "limit": 50}) == first
    assert state() == before == (sa_capture_store.SCHEMA_VERSION, 0, 0)


def test_resolve_and_accept_reconciliation_link_validates_exact_event_and_canonical_url(
    monkeypatch,
):
    class Dal:
        def __init__(self):
            self.accepted = []

        def resolve_sa_reconciliation_event(self, **kwargs):
            assert kwargs == {
                "symbol": "QXAE",
                "role": "entry",
                "event_anchor_date": "2054-07-15",
            }
            return {
                "status": "ok",
                "lineage_id": 7,
                "symbol": "QXAE",
                "role": "entry",
                "event_anchor_date": "2054-07-15",
            }

        def get_sa_article_detail(self, article_id):
            return {"article_id": article_id, "published_date": "2054-07-15"}

        def accept_sa_article_link(self, **kwargs):
            self.accepted.append(kwargs)
            return {"status": "ok", "link_id": 9, "article_id": kwargs["article_id"]}

    dal = Dal()
    monkeypatch.setattr(
        "src.tools.data_access.DataAccessLayer", lambda *args, **kwargs: dal
    )
    resolved = host.handle_message({
        "action": "resolve_reconciliation_event",
        "symbol": "QXAE",
        "role": "entry",
        "event_anchor_date": "2054-07-15",
    })
    assert resolved["status"] == "ok"
    accepted = host.handle_message({
        "action": "accept_reconciliation_link",
        "lineage_id": resolved["lineage_id"],
        "role": "entry",
        "event_anchor_date": "2054-07-15",
        "article_id": "9500133",
        "article_url": (
            "https://seekingalpha.com/alpha-picks/articles/"
            "9500133-stock-buy-synthetic-services-expansion"
        ),
        "replace_link_id": None,
        "confirm_warnings": False,
    })
    assert accepted["status"] == "ok"
    assert dal.accepted[0]["lineage_id"] == 7

    invalid = host.handle_message({
        "action": "accept_reconciliation_link",
        "lineage_id": 7,
        "role": "entry",
        "event_anchor_date": "2054-07-15",
        "article_id": "9500133",
        "article_url": "https://seekingalpha.com/alpha-picks/articles/999999-wrong",
    })
    assert invalid == {"status": "error", "error_code": "invalid_article_url"}
    assert len(dal.accepted) == 1


def test_accept_reconciliation_link_requires_confirmation_for_mismatch_or_replacement():
    class Dal:
        def __init__(self):
            self.accepted = []

        def get_sa_article_detail(self, article_id):
            return {"article_id": article_id, "published_date": "2054-07-12"}

        def accept_sa_article_link(self, **kwargs):
            self.accepted.append(kwargs)
            return {"status": "ok", "article_id": kwargs["article_id"]}

    dal = Dal()
    payload = {
        "lineage_id": 7,
        "role": "entry",
        "event_anchor_date": "2054-07-15",
        "article_id": "9500133",
        "article_url": "https://seekingalpha.com/alpha-picks/articles/9500133-qxae",
        "replace_link_id": 4,
        "confirm_warnings": False,
    }
    warning = host._handle_accept_reconciliation_link(dal, payload)
    assert warning == {
        "status": "confirmation_required",
        "warnings": ["date_mismatch", "replacement"],
        "candidate": {"article_id": "9500133", "published_date": "2054-07-12"},
    }
    assert dal.accepted == []

    confirmed = host._handle_accept_reconciliation_link(
        dal, {**payload, "confirm_warnings": True}
    )
    assert confirmed["status"] == "ok"
    assert dal.accepted[0]["replace_link_id"] == 4
    assert dal.accepted[0]["link_source"] == "user"


def test_reject_reconciliation_candidate_is_event_scoped_and_idempotent(monkeypatch):
    class Dal:
        def __init__(self):
            self.keys = []

        def reject_sa_article_candidate(self, **kwargs):
            self.keys.append(kwargs)
            return {"status": "ok", "decision_id": 12, "idempotent": True}

    dal = Dal()
    payload = {
        "lineage_id": 7,
        "role": "entry",
        "event_anchor_date": "2054-07-15",
        "article_id": "9500133",
        "reason_code": "user_rejected",
    }
    monkeypatch.setattr(
        "src.tools.data_access.DataAccessLayer", lambda *args, **kwargs: dal
    )
    first = host.handle_message({"action": "reject_reconciliation_candidate", **payload})
    second = host.handle_message({"action": "reject_reconciliation_candidate", **payload})
    assert first == second == {"status": "ok", "decision_id": 12, "idempotent": True}
    assert dal.keys == [payload, payload]


def test_compatibility_audit_returns_queue_without_mutation():
    class Dal:
        def query_sa_article_review_queue(self, limit=50):
            return {
                "events": [{
                    "lineage_id": 7,
                    "symbol": "QXAE",
                    "role": "entry",
                    "event_anchor_date": "2054-07-15",
                    "candidates": [],
                }],
                "total": 1,
            }

        def accept_sa_article_link(self, **kwargs):
            raise AssertionError("compatibility audit must be read-only")

        def reject_sa_article_candidate(self, **kwargs):
            raise AssertionError("compatibility audit must be read-only")

    result = host._handle_audit_unresolved(Dal())
    assert result["status"] == "ok"
    assert result["unresolved_symbols"] == ["QXAE"]
    assert result["resolved_by_fulltext"] == 0
    assert result["review_queue"]["total"] == 1
