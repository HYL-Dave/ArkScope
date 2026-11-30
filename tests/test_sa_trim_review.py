"""User trim review across the queue, native boundary and transaction owner."""

import json
import sqlite3

import pytest

from src import sa_native_host as host
from src.sa_article_reconciliation_store import accept_link, list_review_queue, reject_candidate
from src.tools.backends.sa_capture_backend import SACaptureBackend
from tests.sa_period_article_fixtures import article, create_case, link
from tests.test_sa_reconciliation_native_host import _dal_with_backend


@pytest.fixture
def trim_case(tmp_path):
    conn, projection = create_case(tmp_path / "sa.db")
    yield conn, projection
    conn.close()


def accept_trim(conn, **changes):
    fields = dict(lineage_id=2, role="update", event_anchor_date="2054-01-20",
                  article_id="9500121", link_source="user", evidence_codes=["user_confirmed"],
                  replace_link_id=117)
    return accept_link(conn, **(fields | changes))


def test_trim_queue_exposes_obsolete_exit_and_candidate(trim_case):
    conn, _ = trim_case
    event = next(e for e in list_review_queue(conn, limit=100)["events"]
                 if e["lineage_id"] == 2 and e["event_anchor_date"] == "2054-01-20")
    assert event["role"] == "update"
    assert event["current_link"]["link_id"] == 117
    assert event["current_link"]["role"] == "exit"
    candidate = next(c for c in event["candidates"] if c["article_id"] == "9500121")
    assert candidate["requires_confirmation"]
    assert "update_trim" in candidate["evidence_codes"]


def test_user_trim_supersedes_same_article_exit_and_replays_without_writes(trim_case):
    conn, _ = trim_case
    first = accept_trim(conn)
    row = conn.execute("SELECT * FROM sa_pick_article_links WHERE link_id=?", (first["link_id"],)).fetchone()
    assert row["role"] == "update" and row["link_source"] == "user"
    assert row["supersedes_link_id"] == 117
    assert "update_trim" in json.loads(row["evidence_codes"])
    assert conn.execute("SELECT revoked_at FROM sa_pick_article_links WHERE link_id=117").fetchone()[0]
    before = list(conn.iterdump())
    second = accept_trim(conn)
    assert second["idempotent"] and second["link_id"] == first["link_id"]
    assert list(conn.iterdump()) == before
    assert not conn.execute("PRAGMA foreign_key_check").fetchall()


@pytest.mark.parametrize("changes", [
    {"link_source":"auto"}, {"replace_link_id":None},
    {"lineage_id":70, "event_anchor_date":"2054-09-08", "article_id":"9500138"},
    {"event_anchor_date":"2054-07-17", "article_id":"9500134"},
    {"event_anchor_date":"2054-01-21"},
])
def test_trim_rejects_auto_missing_replacement_and_cross_event_replacement(trim_case, changes):
    conn, _ = trim_case
    before = list(conn.iterdump())
    with pytest.raises(ValueError):
        accept_trim(conn, **changes)
    assert list(conn.iterdump()) == before


def test_trim_cannot_be_accepted_without_admitted_sale_evidence(trim_case):
    conn, _ = trim_case
    conn.execute("DELETE FROM sa_portfolio_period_state")
    conn.commit()
    before = list(conn.iterdump())
    with pytest.raises(ValueError):
        accept_trim(conn)
    assert list(conn.iterdump()) == before


def test_failed_trim_insert_keeps_old_user_link_active(trim_case):
    conn, _ = trim_case
    before = list(conn.iterdump())
    conn.set_authorizer(lambda op, name, *_: sqlite3.SQLITE_DENY
        if op == sqlite3.SQLITE_INSERT and name == "sa_pick_article_links" else sqlite3.SQLITE_OK)
    with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
        accept_trim(conn)
    conn.set_authorizer(lambda *_: sqlite3.SQLITE_OK)
    assert list(conn.iterdump()) == before


def test_trim_rejection_remains_explicitly_unsupported(trim_case):
    conn, _ = trim_case
    with pytest.raises(ValueError, match="role"):
        reject_candidate(conn, lineage_id=2, role="update", event_anchor_date="2054-01-20",
                         article_id="9500121", reason_code="user_rejected")
    assert not conn.execute("SELECT 1 FROM sa_pick_article_decisions").fetchone()


def test_native_trim_requires_confirmation_then_real_owner_supersedes(trim_case, tmp_path):
    conn, _ = trim_case
    path = conn.execute("PRAGMA database_list").fetchone()[2]
    dal = _dal_with_backend(SACaptureBackend(sa_db=path, market_db=str(tmp_path / "unused.db")))
    payload = dict(lineage_id=2, role="update", event_anchor_date="2054-01-20", article_id="9500121",
                   article_url="https://seekingalpha.com/alpha-picks/articles/9500121-fixture", replace_link_id=117)
    warning = host._handle_accept_reconciliation_link(dal, payload)
    assert warning["status"] == "confirmation_required" and "replacement" in warning["warnings"]
    assert conn.execute("SELECT revoked_at FROM sa_pick_article_links WHERE link_id=117").fetchone()[0] is None
    result = host._handle_accept_reconciliation_link(dal, payload | {"confirm_warnings":True})
    assert result["status"] == "ok"
    row = conn.execute("SELECT role,evidence_codes,supersedes_link_id FROM sa_pick_article_links WHERE link_id=?",
                       (result["link_id"],)).fetchone()
    assert row["role"] == "update" and "update_trim" in json.loads(row["evidence_codes"])
    assert row["supersedes_link_id"] == 117
    assert host._handle_reject_reconciliation_candidate(dal, payload | {"reason_code":"user_rejected"}) == {
        "status":"error", "error_code":"invalid_rejection"}


def test_user_can_replace_trim_article_again_through_same_owner(trim_case):
    conn, _ = trim_case
    first = accept_trim(conn)
    article(conn, "9001", "QXAB", "2054-01-20")
    conn.commit()
    second = accept_trim(conn, article_id="9001", replace_link_id=first["link_id"])
    assert conn.execute("SELECT supersedes_link_id FROM sa_pick_article_links WHERE link_id=?",
                        (second["link_id"],)).fetchone()[0] == first["link_id"]


@pytest.mark.parametrize("lineage,anchor", [(70, "2054-01-20"), (2, "2054-07-17")])
def test_trim_idempotent_retry_cannot_disguise_foreign_replacement(trim_case, lineage, anchor):
    conn, _ = trim_case
    accept_trim(conn)
    prior = conn.execute("SELECT link_id FROM sa_pick_article_links WHERE lineage_id=? "
                         "AND role='exit' AND event_anchor_date=? AND revoked_at IS NULL", (lineage, anchor)).fetchone()
    foreign = prior[0] if prior else link(conn, lineage, "9500123", "exit", anchor)
    conn.commit()
    before = list(conn.iterdump())
    with pytest.raises(ValueError, match="same lineage and event anchor"):
        accept_trim(conn, replace_link_id=foreign)
    assert list(conn.iterdump()) == before
