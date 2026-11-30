"""Discussion work follows effective membership without rewriting retained history."""

import json
import sqlite3
from types import SimpleNamespace
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from src.profile_state import ProfileStateStore
from src.sa.article_acquisition_settings import ARTICLE_SETTINGS_KEY
from src.tools.backends.sa_capture_backend import SACaptureBackend
from src.tools.data_access import DataAccessLayer
from tests.test_sa_article_acquisition_scope import scope_case, accept, AT
from tests.test_sa_article_body_recovery import pick, article, link, NARRATIVE


def seed_portfolio(case, aid="2001", *, age=10, article_type="recap", **fields):
    day = datetime.now(timezone.utc).astimezone(ZoneInfo("America/New_York")).date()
    article(case.conn, aid, published=(day - timedelta(days=age)).isoformat(), article_type=article_type,
            url=f"https://seekingalpha.com/article/{aid}-fixture")
    for key, value in fields.items():
        case.conn.execute(f"UPDATE sa_articles SET {key}=? WHERE article_id=?", (value, aid))
    case.conn.commit()


def portfolio_report(reply):
    return reply["comment_scope"]["portfolio_article"]


def test_portfolio_first_scan_uses_retained_inventory(scope_capture, monkeypatch):
    case = scope_capture
    seed_portfolio(case, comments_count=0)
    monkeypatch.setattr(case.dal._backend, "request_comment_repairs",
        lambda *a, **kw: pytest.fail("portfolio recent work must not request history"))
    reply = case.dal.save_sa_articles_meta([], mode="quick")
    item, = reply["need_comments"]
    assert item["article_id"] == "2001"
    assert item["comment_scan_scope"] == "recent"
    assert item["comment_scan_mode"] == "quick"
    assert item["comment_admission_until"]
    assert item["comment_acquisition_kind"] == "portfolio_article"
    assert portfolio_report(reply)["no_scan_evidence_count"] == 1
    assert portfolio_report(reply)["first_success_pending_count"] == 1
    assert portfolio_report(reply)["reserved_article_id"] == "2001"
    assert case.conn.execute("SELECT COUNT(*) FROM sa_pick_article_links").fetchone()[0] == 0
    assert case.conn.execute("SELECT body_markdown FROM sa_articles").fetchone()[0] is None
    assert "comment_backlog" not in reply


def test_portfolio_parked_first_success_cannot_take_reserved_slot(scope_capture):
    case = scope_capture
    seed_portfolio(case, "2001", age=29, comment_recovery_parked_at=AT)
    seed_portfolio(case, "2002", age=28)
    result = case.dal.save_sa_articles_meta([])
    report = portfolio_report(result)
    assert report["first_success_pending_count"] == 2
    assert report["reserved_article_id"] == "2002"
    assert case.conn.execute("SELECT comment_recovery_parked_at FROM sa_articles WHERE article_id='2001'").fetchone()[0] == AT


@pytest.mark.parametrize("evidence,unobserved,pending", [
    ("none", 1, 1), ("stored", 0, 0), ("fetched", 0, 0),
    ("checkpoint_zero", 0, 0), ("failed_policy", 0, 1), ("invalid_policy", 0, 1),
    ("zero_receipt", 0, 0),
])
@pytest.mark.parametrize("recovery", ["repaired", "pending"])
def test_portfolio_first_scan_evidence_legacy_rows(scope_capture, evidence, unobserved, pending, recovery):
    from tests.test_sa_comment_backfill_backend import recent_policy
    case = scope_capture
    seed_portfolio(case, comment_recovery_state=recovery)
    if evidence == "stored":
        case.conn.execute("INSERT INTO sa_article_comments(article_id,comment_id,comment_text) VALUES('2001','old','Retained')")
    elif evidence in {"fetched", "zero_receipt"}:
        case.conn.execute("UPDATE sa_articles SET comments_fetched_at=?", (AT,))
    elif evidence == "checkpoint_zero":
        case.conn.execute("UPDATE sa_articles SET provider_comments_count_at_last_scan=0")
    if evidence in {"failed_policy", "zero_receipt", "invalid_policy"}:
        raw = "broken" if evidence == "invalid_policy" else json.dumps(recent_policy(traversal_terminal=evidence == "zero_receipt", provider_count=0))
        case.conn.execute("UPDATE sa_articles SET comment_scan_policy=?,comment_scan_attempted_at=?", (raw, AT))
    case.conn.commit()
    before = case.history()
    report = portfolio_report(case.dal.save_sa_articles_meta([]))
    assert report["no_scan_evidence_count"] == unobserved
    assert report["first_success_pending_count"] == pending
    assert case.history() == before


def test_portfolio_first_success_reservation_rotates_retries(scope_capture, monkeypatch):
    from tests.test_sa_comment_backfill_backend import recent_policy
    case = scope_capture
    failed = json.dumps(recent_policy(traversal_terminal=False, provider_count=None))
    seed_portfolio(case, "2001", age=30)
    seed_portfolio(case, "2002", age=2, comment_scan_policy=failed, comment_scan_attempted_at="2026-10-01T00:00:00Z")
    seed_portfolio(case, "2003", age=1, comment_scan_policy=failed, comment_scan_attempted_at="2026-10-02T00:00:00Z")
    seed_portfolio(case, "2004", age=1, comment_scan_policy=failed)
    metadata = []
    for aid in ["3001", "3002", "3003", "3004", "3005"]:
        article(case.conn, aid, published=datetime.now(timezone.utc).date().isoformat())
        metadata.append({"article_id":aid, "url":f"https://seekingalpha.com/article/{aid}", "title":"Portfolio review"})
    case.conn.commit()
    monkeypatch.setattr(case.dal._backend, "request_comment_repairs", lambda *a, **kw: pytest.fail("no history handoff"))
    first = case.dal.save_sa_articles_meta(metadata)
    assert portfolio_report(first)["reserved_article_id"] == "2001"
    assert "2001" in first["quick_workload"]["selected_article_ids"]
    assert first["quick_workload"]["selected_count"] == 4
    # The formerly untouched article has now failed. The oldest retry gets the slot.
    case.conn.execute("UPDATE sa_articles SET comment_scan_policy=?,comment_scan_attempted_at='2026-10-03T00:00:00Z' WHERE article_id='2001'", (failed,))
    case.conn.commit()
    second = case.dal.save_sa_articles_meta(metadata)
    assert portfolio_report(second)["reserved_article_id"] == "2002"
    case.conn.execute("UPDATE sa_articles SET comment_scan_attempted_at='2026-10-04T00:00:00Z' WHERE article_id='2002'")
    case.conn.commit()
    third = case.dal.save_sa_articles_meta(metadata)
    assert portfolio_report(third)["reserved_article_id"] == "2003"
    assert "2004" != portfolio_report(third)["reserved_article_id"]
    assert all(x["quick_workload"]["selected_count"] <= 4 for x in (first, second, third))


@pytest.mark.parametrize("mode", ["quick", "full", "backfill"])
def test_portfolio_repeat_scan_and_partial_expire(scope_capture, mode):
    from tests.test_sa_comment_backfill_backend import recent_policy
    case = scope_capture
    seed_portfolio(case, age=30, comments_fetched_at=AT,
        comment_scan_policy=json.dumps(recent_policy(traversal_terminal=False, provider_count=38)),
        comment_backfill_pending=1, comment_recovery_state="pending",
        comment_repair_target_revision=7, comment_recovery_parked_at=AT)
    before = tuple(case.conn.execute("SELECT comment_backfill_pending,comment_recovery_state,comment_repair_target_revision,comment_recovery_parked_at FROM sa_articles").fetchone())
    reply = case.dal.save_sa_articles_meta([], mode=mode)
    assert [x["article_id"] for x in reply["need_comments"]] == ["2001"]
    assert reply["need_comments"][0]["comment_scan_scope"] == "recent"
    yesterday = datetime.now(timezone.utc).astimezone(ZoneInfo("America/New_York")).date() - timedelta(days=31)
    case.conn.execute("UPDATE sa_articles SET published_date=?", (yesterday.isoformat(),))
    case.conn.commit()
    for _ in range(2):
        expired = case.dal.save_sa_articles_meta([], mode=mode)
        assert expired["need_comments"] == []
        assert expired["comment_scope"]["excluded_reasons"] == {"sa_portfolio_article_window_expired":1}
        assert "comment_backlog" not in expired
    assert tuple(case.conn.execute("SELECT comment_backfill_pending,comment_recovery_state,comment_repair_target_revision,comment_recovery_parked_at FROM sa_articles").fetchone()) == before


@pytest.mark.parametrize("enrichment", [False, True])
def test_portfolio_omission_does_not_request_history(scope_capture, monkeypatch, enrichment):
    case = scope_capture
    for index in range(6):
        seed_portfolio(case, str(2001 + index), age=30-index)
    if enrichment:
        monkeypatch.setattr(case.dal._backend, "reconcile_sa_articles", lambda **kw: {
            "status":"ok", "enrichment":[{"article_id":"2001", "url":"https://seekingalpha.com/article/2001"}]})
    monkeypatch.setattr(case.dal._backend, "request_comment_repairs", lambda *a, **kw: pytest.fail("no history handoff"))
    metadata = [{"article_id":"2001", "url":"https://seekingalpha.com/article/2001", "title":"Portfolio review"}]
    reply = case.dal.save_sa_articles_meta(metadata)
    assert "2001" in {x["article_id"] for x in reply["need_comments"]}
    assert not {x["article_id"] for x in reply["need_comments"]} & {
        x["article_id"] for x in reply["need_content"] + reply["reconciliation"]["enrichment"]}
    assert reply["quick_workload"]["selected_count"] == 4
    assert reply["quick_workload"]["deferred_count"] == 2
    assert "comment_backlog" not in reply
    assert case.conn.execute("SELECT MAX(comment_repair_target_revision) FROM sa_articles").fetchone()[0] == 0


@pytest.mark.parametrize("defect", ["count_missing", "fetched_invalid", "policy_invalid", "retry_time_missing"])
def test_portfolio_uncertain_evidence_is_reported_not_fabricated(scope_capture, monkeypatch, defect):
    from tests.test_sa_comment_backfill_backend import recent_policy
    case = scope_capture
    seed_portfolio(case)
    if defect == "count_missing":
        query = case.dal._backend.query_sa_articles
        def missing_count(**kwargs):
            rows = query(**kwargs)
            rows[0]["stored_comments_count"] = None
            return rows
        monkeypatch.setattr(case.dal._backend, "query_sa_articles", missing_count)
    elif defect == "fetched_invalid":
        case.conn.execute("UPDATE sa_articles SET comments_fetched_at=''")
    else:
        case.conn.execute("UPDATE sa_articles SET comment_scan_policy=?", (
            "broken" if defect == "policy_invalid" else json.dumps(recent_policy()),))
    case.conn.commit()
    reply = case.dal.save_sa_articles_meta([])
    report = portfolio_report(reply)
    assert report["no_scan_evidence_count"] == 0
    assert report["uncertain_evidence_count"] == 1
    assert report["first_success_pending_count"] == (1 if defect in {"policy_invalid", "retry_time_missing"} else 0)
    assert reply["need_comments"]


def test_portfolio_usable_zero_receipt_leaves_reserved_slot(scope_capture):
    from tests.test_sa_comment_backfill_backend import recent_policy
    case = scope_capture
    seed_portfolio(case, comments_count=0, comments_count_observed_at=AT,
        comments_fetched_at=AT, comment_scan_policy=json.dumps(recent_policy(traversal_terminal=True, provider_count=0)))
    reply = case.dal.save_sa_articles_meta([])
    assert portfolio_report(reply)["first_success_pending_count"] == 0
    assert portfolio_report(reply)["reserved_article_id"] is None
    assert reply["need_comments"] == []


@pytest.fixture
def scope_capture(scope_case, monkeypatch, tmp_path):
    capture, profile, conn = scope_case
    monkeypatch.setenv("ARKSCOPE_PROFILE_DB", str(profile))
    monkeypatch.setenv("ARKSCOPE_SA_DB", str(capture))
    backend = SACaptureBackend(sa_db=str(capture), market_db=str(tmp_path / "market.db"))
    dal = DataAccessLayer(base_path=tmp_path, backend=backend)
    published = datetime.now(timezone.utc).astimezone(ZoneInfo("America/New_York")).date().isoformat()

    def setup(state, path="count"):
        pick(conn, 1, "LIVE", status="current" if state == "current" else "closed")
        if state in {"partial", "reentered"}:
            pick(conn, 1 if state == "partial" else 2, "LIVE", picked="2024-01-10" if state == "partial" else "2026-01-01")
        article(conn, "1001", ticker="LIVE", published=published, body=None if path == "first_detail" else NARRATIVE,
                url="https://seekingalpha.com/article/1001-fixture")
        link(conn, 1, 1, "1001")
        accept(scope_case)
        if state == "terminal":
            with sqlite3.connect(profile) as p:
                p.execute("UPDATE sa_tracking_memberships SET reason='terminal_delisting',removed_at=?,current_tracking=0", (AT,))
        if path != "first_detail":
            backend.update_article_comments("1001", [{"comment_id":"old", "commenter":"reader", "comment_text":"Retained old discussion"}],
                provider_comments_count=1,comment_scan_mode="backfill",comment_scan_stop_reason="stable_bottom",comment_scan_stable_bottom_rounds=5)
            conn.execute("UPDATE sa_articles SET comments_fetched_at='2020-01-01T00:00:00+00:00',comment_scan_attempted_at='2020-01-01T00:00:00+00:00'")
            if path == "pending":
                conn.execute("UPDATE sa_articles SET comment_backfill_pending=1,comment_recovery_state='pending'")
            conn.commit()
        if path == "enrichment":
            monkeypatch.setattr(backend, "reconcile_sa_articles", lambda **kw: {"status":"ok","enrichment":[{"article_id":"1001", "url":"https://seekingalpha.com/article/1001-fixture"}]})

    def history():
        return {
            "links": conn.execute("SELECT * FROM sa_pick_article_links").fetchall(),
            "comments": conn.execute("SELECT * FROM sa_article_comments").fetchall(),
            "scan": conn.execute("SELECT comments_fetched_at,comment_backfill_pending,comment_scan_attempted_at,comment_scan_policy FROM sa_articles").fetchall(),
        }

    def select_comments(mode="quick", path="count"):
        metadata = [] if path in {"ttl", "pending"} else [{"article_id":"1001", "url":"https://seekingalpha.com/article/1001-fixture",
            "title":"Portfolio review", "published_date":published, "ticker":"LIVE",
            "comments_count":2, "comments_count_observed_at":"2026-09-28T04:00:00Z"}]
        return dal.save_sa_articles_meta(metadata, mode=mode)

    return SimpleNamespace(setup=setup,history=history,select_comments=select_comments,conn=conn,profile=profile,capture=capture,dal=dal)


@pytest.mark.parametrize("state", ["current", "partial", "reentered", "former", "terminal"])
@pytest.mark.parametrize("mode,path", [(mode,path) for mode in ("quick","full","backfill")
    for path in ("count","pending","enrichment","first_detail")] + [("full","ttl"),("backfill","ttl")])
def test_every_selector_uses_current_first_membership(scope_capture, state, mode, path):
    scope_capture.setup(state,path)
    before = scope_capture.history()
    reply = scope_capture.select_comments(mode,path)
    assert reply["status"] == "ok", reply
    groups = reply["need_content"] + reply["need_comments"] + reply["reconciliation"].get("enrichment",[])
    eligible_ids = {item["article_id"] for item in groups if item.get("comments_allowed",True)}
    if state in {"current","partial","reentered"}:
        if mode == "quick" and path in {"pending","first_detail","enrichment"}:
            assert not eligible_ids
            assert reply["comment_backlog"] == {"pending_articles":1,"recovery_mode":"backfill"}
            if path in {"first_detail","enrichment"}:
                assert any(item["article_id"] == "1001" for item in groups)
        else:
            assert "1001" in eligible_ids, reply
    else:
        assert "1001" not in eligible_ids, reply
        assert reply["comment_scope"]["excluded_count"] == 1
        if state == "terminal":
            assert not groups, "permanent exclusions cannot be requeued by fresh metadata"
    after = scope_capture.history()
    if mode == "quick" and path in {"first_detail", "enrichment"} and state in {"current","partial","reentered"}:
        assert after["links"] == before["links"] and after["comments"] == before["comments"]
        assert tuple(after["scan"][0]) == (before["scan"][0][0],1,*before["scan"][0][2:])
    else:
        assert after == before


def test_old_current_pending_thread_keeps_new_observations_in_durable_background_work(scope_capture):
    from tests.test_sa_comment_backfill_backend import recent_policy

    case = scope_capture
    case.setup("current", "pending")
    ProfileStateStore(case.profile).set_setting(ARTICLE_SETTINGS_KEY, json.dumps({"comment_max_article_age_days": 0}))
    case.conn.execute("UPDATE sa_articles SET published_date='2020-01-01' WHERE article_id='1001'")
    case.conn.commit()
    backend = case.dal._backend
    backend.update_article_comments("1001", [], provider_comments_count=336, comment_scan_mode="quick",
        comment_scan_stop_reason="timeout", comment_scan_policy=recent_policy())
    incoming = {"article_id":"1001","url":"https://seekingalpha.com/article/1001-fixture","title":"Portfolio review",
                "ticker":"LIVE","published_date":"2020-01-01","comments_count":505,"comments_count_observed_at":AT}
    before = case.history()
    reply = case.dal.save_sa_articles_meta([incoming], mode="quick")
    assert reply["comment_scope"]["eligible_count"] == 1
    assert reply["need_comments"] == []
    assert case.conn.execute("SELECT comment_repair_target_count FROM sa_articles WHERE article_id='1001'").fetchone()[0] == 505
    assert reply["comment_backlog"]["pending_articles"] == 1
    assert case.history() == before
    backend.update_article_comments("1001", [], provider_comments_count=505, comment_scan_mode="quick",
        comment_scan_stop_reason="timeout", comment_scan_policy=recent_policy())
    stable = case.dal.save_sa_articles_meta([incoming], mode="quick")
    assert stable["need_comments"] == []
    assert stable["comment_backlog"]["pending_articles"] == 1
    with sqlite3.connect(case.capture) as conn:
        assert conn.execute("SELECT provider_comments_count_at_last_scan,comment_backfill_pending,comment_recovery_state FROM sa_articles").fetchone() == (1,1,"pending")


def test_tracked_scope_is_opt_in_and_rechecked_after_narrowing(scope_capture):
    scope_capture.setup("former")
    store = ProfileStateStore(scope_capture.profile)
    store.set_setting(ARTICLE_SETTINGS_KEY,json.dumps({"comment_scope":"tracked"}))
    assert scope_capture.select_comments()["need_comments"]
    store.set_setting(ARTICLE_SETTINGS_KEY,json.dumps({"comment_scope":"current"}))
    assert scope_capture.select_comments()["need_comments"] == []


def test_missing_authority_is_deferred_not_empty_success(scope_capture):
    scope_capture.setup("current")
    with sqlite3.connect(scope_capture.profile) as p:
        p.execute("DROP TABLE sa_tracking_memberships")
    reply = scope_capture.select_comments()
    assert reply["status"] == "deferred"
    assert reply["error_code"] == "sa_article_scope_unavailable"
    assert reply["need_comments"] == []


def test_native_eligibility_is_fresh_read_only_and_exact(scope_capture):
    from src.sa_native_host import handle_message
    scope_capture.setup("reentered")
    message = {"action":"get_article_acquisition_eligibility","operation":"comments","article_id":"1001"}
    before = scope_capture.history()
    assert handle_message(message)["allowed"] is True
    with sqlite3.connect(scope_capture.profile) as p:
        p.execute("UPDATE sa_tracking_memberships SET reason='terminal_delisting',removed_at=?,current_tracking=0", (AT,))
    assert handle_message(message)["allowed"] is False
    assert handle_message({**message,"operation":"delete"})["status"] == "error"
    assert handle_message({**message,"article_id":"1001-extra"})["status"] == "error"
    assert scope_capture.history() == before


@pytest.mark.parametrize("delay", [3600,1800,0])
@pytest.mark.parametrize("receipt_count", [505, None])
def test_unfinished_recent_scan_stays_outside_routine_regardless_of_repair_interval(scope_capture, delay, receipt_count):
    from datetime import datetime, timedelta, timezone
    from tests.test_sa_comment_backfill_backend import recent_policy
    case = scope_capture
    case.setup("current", "pending")
    ProfileStateStore(case.profile).set_setting(ARTICLE_SETTINGS_KEY, json.dumps({"comment_repair_interval_seconds": delay}))
    case.dal._backend.update_article_comments("1001", [], provider_comments_count=receipt_count, comment_scan_mode="quick",
        comment_scan_stop_reason="timeout", comment_scan_policy=recent_policy())
    attempted = (datetime.now(timezone.utc) - timedelta(seconds=1801)).isoformat()
    case.conn.execute("UPDATE sa_articles SET comment_scan_attempted_at=? WHERE article_id='1001'", (attempted,))
    case.conn.commit()
    metadata = [{"article_id":"1001", "url":"https://seekingalpha.com/article/1001-fixture", "ticker":"LIVE",
        "title":"Portfolio review", "comments_count":505, "comments_count_observed_at":AT}]
    reply = case.dal.save_sa_articles_meta(metadata, mode="quick")
    assert reply["need_comments"] == []
    assert reply["comment_backlog"]["pending_articles"] == 1
    assert case.conn.execute("SELECT comment_repair_target_count FROM sa_articles WHERE article_id='1001'").fetchone()[0] == 505


def test_native_scope_returns_current_comment_budget_without_writing(scope_capture):
    from src.sa_native_host import handle_message
    scope_capture.setup("current")
    store = ProfileStateStore(scope_capture.profile)
    store.set_setting(ARTICLE_SETTINGS_KEY, json.dumps({"comment_recent_scan_seconds": 37}))
    before = scope_capture.history()
    reply = handle_message({"action":"get_article_acquisition_eligibility","operation":"comments","article_id":"1001"})
    assert reply["comment_recent_scan_seconds"] == 37
    store.set_setting(ARTICLE_SETTINGS_KEY, json.dumps({"comment_recent_scan_seconds": 0}))
    assert handle_message({"action":"get_article_acquisition_eligibility","operation":"comments","article_id":"1001"})["comment_recent_scan_seconds"] == 0
    assert scope_capture.history() == before


def test_body_only_capture_does_not_create_a_comment_attempt(scope_capture):
    scope_capture.setup("former")
    before = scope_capture.history()
    result = scope_capture.dal.save_sa_article_with_comments("1001",NARRATIVE,[],capture_comments=False)
    assert result["body_saved"] is True
    assert result["comments_scope_skipped"] is True
    assert scope_capture.history() == before


def test_native_body_only_receipt_never_advances_comment_checkpoint(scope_capture):
    from src.sa_native_host import _handle_save_article_content
    scope_capture.setup("former")
    before = scope_capture.history()
    result = _handle_save_article_content(scope_capture.dal,{"article_id":"1001","body_markdown":NARRATIVE,
        "comments":[],"comments_scope_skipped":True})
    assert result["status"] == "ok"
    assert result["body_saved"] is True
    assert result["comments_scope_skipped"] is True
    assert scope_capture.history() == before


def test_permanent_exclusion_after_selection_rejects_initial_body_write(scope_capture):
    from src.sa_native_host import _handle_save_article_content
    scope_capture.setup("current", "first_detail")
    assert scope_capture.select_comments("quick", "first_detail")["need_content"]
    with sqlite3.connect(scope_capture.profile) as conn:
        conn.execute("UPDATE sa_tracking_memberships SET reason='terminal_delisting',removed_at=?,current_tracking=0", (AT,))
    reply = _handle_save_article_content(scope_capture.dal, {"article_id":"1001", "body_markdown":NARRATIVE,
        "comments":[], "comments_scope_skipped":True})
    assert reply.get("body_saved") is False, reply
    assert scope_capture.conn.execute("SELECT body_markdown FROM sa_articles WHERE article_id='1001'").fetchone()[0] is None


def test_native_observes_full_exit_then_reentry_without_moving_old_link(scope_capture):
    from src.sa_native_host import handle_message
    from src.sa_tracking_memberships import SaTrackingMembershipStore, read_sa_tracking_observations
    scope_capture.setup("current")
    message = {"action":"get_article_acquisition_eligibility","operation":"comments","article_id":"1001"}
    old_links = scope_capture.history()["links"]
    assert handle_message(message)["allowed"] is True
    scope_capture.conn.execute("UPDATE sa_alpha_picks SET is_stale=1 WHERE portfolio_status='current'")
    pick(scope_capture.conn,1,"LIVE",status="closed")
    at = "2026-09-28T04:00:00+00:00"
    scope_capture.conn.execute("UPDATE sa_alpha_picks SET last_seen_snapshot=? WHERE is_stale=0", (at,))
    scope_capture.conn.commit()
    tracking = SaTrackingMembershipStore(scope_capture.profile)
    tracking.reconcile(read_sa_tracking_observations(scope_capture.capture),at=at)
    assert handle_message(message)["allowed"] is False
    pick(scope_capture.conn,2,"LIVE",picked="2026-09-28")
    at = "2026-09-28T05:00:00+00:00"
    scope_capture.conn.execute("UPDATE sa_alpha_picks SET last_seen_snapshot=? WHERE is_stale=0", (at,))
    scope_capture.conn.commit()
    tracking.reconcile(read_sa_tracking_observations(scope_capture.capture),at=at)
    assert handle_message(message)["allowed"] is True
    assert scope_capture.history()["links"] == old_links
