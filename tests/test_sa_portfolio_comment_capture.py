"""Real temporary authority + native/writer boundaries for recent portfolio work."""

from datetime import datetime, timezone
import json
import sqlite3

import pytest

from src.sa_native_host import _article_scope_decision, _handle_save_comments_only, _handle_save_article_content
from src.sa.article_acquisition_settings import ArticleAcquisitionSettings
from tests.test_sa_article_acquisition_scope import scope_case, context, accept
from tests.test_sa_article_body_recovery import article, pick, link, NARRATIVE
from tests.test_sa_comment_acquisition_scope import scope_capture, seed_portfolio
from tests.test_sa_comment_backfill_backend import recent_policy, comment


def message(case, *, rows=None, **overrides):
    decision = _article_scope_decision({"article_id":"2001", "operation":"comments"})
    return {"article_id":"2001", "body_markdown":NARRATIVE,
            "comments":[comment("new")] if rows is None else rows,
            "comment_scope_proof":decision.get("comment_scope_proof"),
            "provider_comments_count":38, "comment_scan_mode":"quick",
            "comment_scan_stop_reason":"timeout", "comment_scan_stable_bottom_rounds":0,
            "comment_scan_policy":recent_policy(), **overrides}


@pytest.mark.parametrize("body", [False, True])
@pytest.mark.parametrize("prior_history", [False, True])
def test_portfolio_partial_does_not_mint_repair_revision(scope_capture, body, prior_history):
    case = scope_capture
    seed_portfolio(case, comment_backfill_pending=int(prior_history),
        comment_repair_target_revision=7 if prior_history else 0,
        comment_recovery_state="pending" if prior_history else "repaired",
        comment_recovery_full_miss_count=2, comment_recovery_parked_at="2026-10-01T00:00:00Z")
    fields = "comment_backfill_pending,comment_repair_target_revision,comment_recovery_state,comment_recovery_full_miss_count,comment_recovery_parked_at,structure_rebuilt_at"
    before = tuple(case.conn.execute("SELECT " + fields + " FROM sa_articles").fetchone())
    reply = (_handle_save_article_content if body else _handle_save_comments_only)(case.dal, message(case))
    assert reply["status"] == "ok", reply
    assert reply["comment_scan_usable"] is True
    assert reply["comment_acquisition_kind"] == "portfolio_article"
    assert reply["comment_recent_pending"] is True
    assert reply["comment_scan_policy"]["coverage"] == "unverified"
    assert tuple(case.conn.execute("SELECT " + fields + " FROM sa_articles").fetchone()) == before
    assert case.conn.execute("SELECT COUNT(*) FROM sa_article_comments").fetchone()[0] == 1
    assert case.conn.execute("SELECT comments_fetched_at FROM sa_articles").fetchone()[0]
    assert case.conn.execute("SELECT provider_comments_count_at_last_scan FROM sa_articles").fetchone()[0] is None


@pytest.mark.parametrize("body", [False, True])
@pytest.mark.parametrize("defect", ["missing_proof", "forged_proof", "history", "missing_policy"])
def test_portfolio_native_rejects_legacy_or_forged_history_packets(scope_capture, body, defect):
    case = scope_capture
    seed_portfolio(case)
    packet = message(case)
    if defect == "missing_proof":
        packet.pop("comment_scope_proof")
    elif defect == "forged_proof":
        packet["comment_scope_proof"] = {"comment_acquisition_kind":"stock"}
        packet["comment_scope_authorization"] = {"allowed":True}
    elif defect == "history":
        packet["comment_scan_policy"] = recent_policy(scope="history", window_days=None, cutoff_at=None)
    else:
        packet["comment_scan_policy"] = None
    result = (_handle_save_article_content if body else _handle_save_comments_only)(case.dal, packet)
    assert result["comments_scope_skipped"] is True
    assert case.conn.execute("SELECT COUNT(*) FROM sa_article_comments").fetchone()[0] == 0
    assert case.conn.execute("SELECT comment_scan_attempted_at FROM sa_articles").fetchone()[0] is None
    if body:
        assert result["body_saved"] is True


@pytest.mark.parametrize("change", ["linked", "type", "url", "archive", "expired"])
def test_portfolio_to_stock_transition_reauthorizes(scope_capture, change):
    case = scope_capture
    seed_portfolio(case)
    packet = message(case)
    if change == "linked":
        pick(case.conn, 1)
        link(case.conn, 1, 1, "2001")
        accept((case.capture, case.profile, case.conn))
    else:
        updates = {"type":("article_type", "analysis"), "url":("url","https://seekingalpha.com/article/2002-other"),
                   "archive":("comment_archive_id","cold"), "expired":("published_date","2020-01-01")}
        key, value = updates[change]
        case.conn.execute(f"UPDATE sa_articles SET {key}=?", (value,))
        case.conn.commit()
    result = _handle_save_comments_only(case.dal, packet)
    assert result["comments_scope_skipped"] is True
    assert case.conn.execute("SELECT COUNT(*) FROM sa_article_comments").fetchone()[0] == 0
    if change == "linked":
        fresh = _handle_save_comments_only(case.dal, message(case))
        assert fresh["comment_scan_usable"] is True


@pytest.mark.parametrize("change", ["linked", "type", "archive", "expired"])
def test_portfolio_writer_rechecks_after_native_authorization(scope_capture, monkeypatch, change):
    case = scope_capture
    seed_portfolio(case)
    original = case.dal._backend.update_article_comments
    def changed_before_transaction(aid, rows, **kwargs):
        assert kwargs.get("comment_scope_authorization"), "only server constructs writer authority"
        if change == "linked":
            pick(case.conn, 1)
            link(case.conn, 1, 1, aid)
            accept((case.capture, case.profile, case.conn))
        else:
            key, value = {"type":("article_type","analysis"), "archive":("comment_archive_id","cold"),
                          "expired":("published_date","2020-01-01")}[change]
            case.conn.execute(f"UPDATE sa_articles SET {key}=?", (value,))
            case.conn.commit()
        return original(aid, rows, **kwargs)
    monkeypatch.setattr(case.dal._backend, "update_article_comments", changed_before_transaction)
    result = _handle_save_comments_only(case.dal, message(case))
    assert result["comments_scope_skipped"] is True
    assert case.conn.execute("SELECT COUNT(*) FROM sa_article_comments").fetchone()[0] == 0


@pytest.mark.parametrize("change", ["membership", "title", "authority_missing"])
def test_portfolio_writer_rechecks_tracking_boundary(scope_capture, monkeypatch, change):
    case = scope_capture
    seed_portfolio(case, age=1, title="KEEP: A portfolio review")
    published = case.conn.execute("SELECT published_date FROM sa_articles").fetchone()[0]
    pick(case.conn, 1, picked=published)
    accept((case.capture, case.profile, case.conn))
    packet = message(case)
    assert packet["comment_scope_proof"]
    original = case.dal._backend.update_article_comments
    def changed_before_transaction(aid, rows, **kwargs):
        if change == "title":
            case.conn.execute("UPDATE sa_articles SET title='KEEP: Another portfolio review'")
            case.conn.commit()
        else:
            with sqlite3.connect(case.profile) as profile:
                if change == "authority_missing":
                    profile.execute("DROP TABLE sa_tracking_bindings")
                else:
                    profile.execute("UPDATE sa_tracking_memberships SET current_tracking=0,removed_at='2026-10-19T00:00:00Z',reason='user_removed'")
            assert _article_scope_decision({"article_id":aid,"operation":"comments"})["allowed"] is False
        return original(aid, rows, **kwargs)
    monkeypatch.setattr(case.dal._backend, "update_article_comments", changed_before_transaction)
    result = _handle_save_comments_only(case.dal, packet)
    assert result["comments_scope_skipped"] is True
    assert case.conn.execute("SELECT COUNT(*) FROM sa_article_comments").fetchone()[0] == 0


def test_portfolio_direct_writer_cannot_authorize_from_article_type_alone(scope_capture):
    case = scope_capture
    seed_portfolio(case)
    result = case.dal._backend.update_article_comments("2001", [comment()],
        provider_comments_count=1, comment_scan_policy=recent_policy())
    assert result["comments_scope_skipped"] is True
    assert case.conn.execute("SELECT COUNT(*) FROM sa_article_comments").fetchone()[0] == 0


def test_portfolio_writer_requires_recent_even_with_server_authority(scope_capture):
    from src.sa_native_host import _comment_save_authority
    case = scope_capture
    seed_portfolio(case)
    authorization, reason = _comment_save_authority(message(case))
    assert reason is None
    result = case.dal._backend.update_article_comments("2001", [comment()],
        provider_comments_count=1, comment_scope_authorization=authorization,
        comment_scan_policy=recent_policy(scope="history", window_days=None, cutoff_at=None))
    assert result["comments_scope_skipped"] is True
    assert result["comment_scope_reason"] == "sa_portfolio_article_recent_required"


@pytest.mark.parametrize("body", [False, True], ids=["comments_only", "body_and_comments"])
@pytest.mark.parametrize("save_at,expired", [
    ("2026-10-19T03:59:59+00:00", False),
    ("2026-10-19T04:00:00+00:00", True),
], ids=["day_30", "day_31"])
def test_portfolio_dal_writer_rechecks_day_31_with_day_30_authority(
    scope_capture, monkeypatch, body, save_at, expired,
):
    from src import sa_capture_store, sa_native_host
    from src.sa import article_acquisition_scope

    case = scope_capture
    clock = datetime.fromisoformat("2026-10-19T03:59:59+00:00")

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock.astimezone(tz) if tz is not None else clock.replace(tzinfo=None)

    monkeypatch.setattr(article_acquisition_scope, "datetime", FrozenDateTime)
    monkeypatch.setattr(sa_capture_store, "now_ts", lambda: clock.isoformat(timespec="seconds"))
    article(case.conn, "2001", published="2026-09-18", article_type="recap")
    case.conn.commit()
    policy = recent_policy(reference_at="2026-10-19T03:59:59Z",
        cutoff_at="2026-09-19T03:59:59Z", older_count=0, deferred_historical_controls=0)
    authorization, reason = sa_native_host._comment_save_authority(
        message(case, comment_scan_policy=policy))
    assert reason is None
    assert authorization["comment_admission_until"] == "2026-10-19T04:00:00+00:00"

    # Nothing in the source changes: only the writer's clock crosses NY midnight.
    clock = datetime.fromisoformat(save_at)
    kwargs = dict(provider_comments_count=1, comment_scan_mode="quick",
        comment_scan_stop_reason="stable_bottom", comment_scan_stable_bottom_rounds=2,
        comment_scan_policy=policy, comment_scope_authorization=authorization)
    rows = [comment("late")]
    if body:
        result = case.dal.save_sa_article_with_comments("2001", NARRATIVE, rows, **kwargs)
        assert result["body_saved"] is True
    else:
        result = case.dal.save_sa_comments_only("2001", rows, **kwargs)

    assert result["comment_scan_usable"] is (not expired)
    assert case.conn.execute("SELECT COUNT(*) FROM sa_article_comments").fetchone()[0] == (0 if expired else 1)
    evidence = case.conn.execute("SELECT comments_fetched_at,provider_comments_count_at_last_scan,"
        "comment_scan_attempted_at,comment_scan_policy,comment_backfill_pending,"
        "comment_repair_target_revision,structure_rebuilt_at FROM sa_articles").fetchone()
    if expired:
        assert result["comments_scope_skipped"] is True
        assert result["comment_scope_reason"] == "sa_portfolio_article_window_expired"
        assert result["net_new_comments"] == 0
        assert tuple(evidence) == (None, None, None, None, 0, 0, None)
    else:
        assert result.get("comments_scope_skipped", False) is False
        assert evidence[0] == save_at
        assert json.loads(evidence[3])["scope"] == "recent"


@pytest.mark.parametrize("usable", [False, True])
def test_portfolio_zero_receipt_completes_first_success_only_when_usable(scope_capture, usable):
    case = scope_capture
    seed_portfolio(case)
    result = _handle_save_comments_only(case.dal, message(case, rows=[],
        provider_comments_count=0 if usable else None,
        comment_scan_stop_reason="stable_bottom" if usable else "timeout",
        comment_scan_stable_bottom_rounds=2 if usable else 0))
    assert result["comment_scan_usable"] is usable
    planned = case.dal.save_sa_articles_meta([])
    assert planned["comment_scope"]["portfolio_article"]["first_success_pending_count"] == (0 if usable else 1)
    assert case.conn.execute("SELECT provider_comments_count_at_last_scan FROM sa_articles").fetchone()[0] is None


def test_portfolio_history_planner_manual_claim_and_owner_all_reject(scope_capture):
    from src.sa import comment_repair
    from src.sa.company_data import CompanyDataFailure
    case = scope_capture
    seed_portfolio(case, comment_backfill_pending=1, comment_repair_target_revision=3)
    ctx = context((case.capture, case.profile, case.conn))
    for manual in (False, True):
        result = comment_repair.repair_status(case.conn, settings=ArticleAcquisitionSettings(),
            context=ctx, now=datetime.now(timezone.utc), manual=manual)
        assert result["target"] is None
        assert result["pending_articles"] == 0
    case.conn.commit()
    target = {"article_id":"2001", "url":"https://seekingalpha.com/article/2001-fixture",
              "target_revision":3, "provider_comments_count":None}
    with pytest.raises(CompanyDataFailure):
        comment_repair.validate_target(target)
    with pytest.raises(CompanyDataFailure):
        comment_repair.request_comment_repair(case.conn, "2001", 38)
    result = comment_repair.handle({"action":"handoff_comment_repairs", "article_ids":["2001"]})
    assert result["write_outcome"] == "rejected"


def test_portfolio_repair_claim_rechecks_after_preflight(scope_capture, monkeypatch):
    from src.sa import comment_repair
    from src.sa.company_data import CompanyDataFailure
    case = scope_capture
    seed_portfolio(case, comment_backfill_pending=1, comment_repair_target_revision=3)
    pick(case.conn, 1)
    link(case.conn, 1, 1, "2001")
    accept((case.capture, case.profile, case.conn))
    target = {"article_id":"2001", "url":"https://seekingalpha.com/article/2001-fixture",
              "target_revision":3, "provider_comments_count":None}
    monkeypatch.setattr(comment_repair, "_active", lambda msg: {
        "task_id":"local-claim", "started_at":"2026-10-19T00:00:00Z", "comment_target":target})
    original = comment_repair.validate_target
    def changed_after_validation(value):
        result = original(value)
        case.conn.execute("UPDATE sa_pick_article_links SET revoked_at='2026-10-19T00:00:00Z'")
        case.conn.commit()
        return result
    monkeypatch.setattr(comment_repair, "validate_target", changed_after_validation)
    with pytest.raises(CompanyDataFailure, match="sa_comment_repair_recent_only"):
        comment_repair.claim({})
    assert case.conn.execute("SELECT comment_repair_result,comment_repair_attempted_at FROM sa_articles").fetchone()[:] == (None,None)


def test_portfolio_expiry_is_expected_protocol_exclusion():
    from src.sa.extension_run_protocol import validate_comment_exclusions
    assert validate_comment_exclusions({"sa_portfolio_article_window_expired":1}) == {"sa_portfolio_article_window_expired":1}


def test_portfolio_first_scan_js_native_store_round_trip(scope_capture):
    from datetime import timedelta
    from tests.test_sa_extension_reconciliation_flow import _DETAIL_FLOW_SETUP, _run_background
    from tests.test_sa_comment_time import evidence
    case = scope_capture
    seed_portfolio(case)
    planned = case.dal.save_sa_articles_meta([])
    decision = _article_scope_decision({"article_id":"2001", "operation":"comments"})
    now = datetime.now(timezone.utc)
    rows = [comment("root", comment_time=evidence((now-timedelta(days=40)).isoformat(), kind="dom_datetime", observed=now.isoformat())),
            comment("reply", parent_comment_id="root", comment_time=evidence((now-timedelta(minutes=2)).isoformat(), kind="dom_datetime", observed=now.isoformat())),
            comment("unknown")]
    script = _DETAIL_FLOW_SETUP + "\nconst plan=" + json.dumps(planned) + ";const decision=" + json.dumps(decision) + ";"
    script += "injectCommentsScraper=async()=>({comments:" + json.dumps(rows) + "});"
    script += r'''
      sendNativeMessage2=async msg=>{
        calls.push(msg);
        if(msg.action==='save_articles_meta')return plan;
        if(msg.action==='get_article_acquisition_eligibility')return decision;
        if(msg.action==='save_comments_only')return {status:'ok',comment_scan_usable:true,
          comment_acquisition_kind:'portfolio_article',comment_recent_pending:false};
        return {status:'ok',review_queue:{total:0}};
      };
      const details=await doDetailFetch(1,[],'quick');
      return {details,wire:calls.find(x=>x.action==='save_comments_only'),handoffs:calls.filter(x=>x.action==='handoff_comment_repairs')};
    '''
    result = _run_background(script, real_scope=True)
    assert result["handoffs"] == []
    wire = result["wire"]
    assert wire["comment_scope_proof"] == decision["comment_scope_proof"]
    policy = wire["comment_scan_policy"]
    assert (policy["scope"],policy["recent_count"],policy["older_count"],policy["context_count"],policy["unknown_date_count"]) == ("recent",1,1,1,1)
    reply = _handle_save_comments_only(case.dal, wire)
    assert reply["comment_scan_usable"] and not reply["comment_recent_pending"]
    assert reply["stored_comments_total"] == 3
    assert case.conn.execute("SELECT COUNT(*) FROM sa_article_comments WHERE parent_comment_id IS NOT NULL").fetchone()[0] == 1
    assert case.conn.execute("SELECT comment_repair_target_revision,structure_rebuilt_at FROM sa_articles").fetchone()[:] == (0,None)


@pytest.mark.parametrize("failure", ["navigation", "readiness", "capture"])
def test_portfolio_failed_navigation_records_retry_not_empty_success(scope_capture, failure):
    from tests.test_sa_extension_reconciliation_flow import _DETAIL_FLOW_SETUP, _run_background
    case = scope_capture
    seed_portfolio(case, "2001", age=20, comments_count=0)
    seed_portfolio(case, "2002", age=10)
    plan = case.dal.save_sa_articles_meta([])
    plan["need_comments"] = [x for x in plan["need_comments"] if x["article_id"] == "2001"]
    decision = _article_scope_decision({"article_id":"2001", "operation":"comments"})
    script = _DETAIL_FLOW_SETUP + "\nconst plan=" + json.dumps(plan) + ";const decision=" + json.dumps(decision) + ";"
    script += {
        "navigation":"managedSaTabs.update=async(_id,opts)=>{if(new URL(opts.url).pathname.includes('/2001'))throw new Error('Navigation timeout');};",
        "readiness":"waitForArticleReady=async()=>({ok:false,reason_code:'detail_timeout'});",
        "capture":"injectCommentsScraper=async()=>{throw new Error('Capture timeout');};",
    }[failure]
    script += r'''
      sendNativeMessage2=async msg=>{
        calls.push(msg);
        if(msg.action==='save_articles_meta')return plan;
        if(msg.action==='get_article_acquisition_eligibility')return decision;
        if(msg.action==='save_comments_only')return {status:'ok',comment_scan_usable:false};
        return {status:'ok',review_queue:{total:0}};
      };
      const details=await doDetailFetch(1,[],'quick');
      return {details,packets:calls.filter(x=>x.action==='save_comments_only')};
    '''
    result = _run_background(script, real_scope=True)
    assert result["details"]["failed"] > 0
    packet, = result["packets"]
    assert packet["comments"] == [] and packet["provider_comments_count"] is None
    saved = _handle_save_comments_only(case.dal, packet)
    assert saved["comment_scan_usable"] is False
    row = case.conn.execute("SELECT comments_fetched_at,comment_scan_attempted_at,comment_backfill_pending FROM sa_articles WHERE article_id='2001'").fetchone()
    assert row[0] is None and row[1] and row[2] == 0
    next_plan = case.dal.save_sa_articles_meta([])
    assert next_plan["comment_scope"]["portfolio_article"]["first_success_pending_count"] == 2
    assert next_plan["comment_scope"]["portfolio_article"]["reserved_article_id"] == "2002"


def test_portfolio_exact_day31_late_save_is_excluded(scope_capture, monkeypatch):
    case = scope_capture
    seed_portfolio(case, age=30)
    packet = message(case)
    deadline = datetime.fromisoformat(packet["comment_scope_proof"]["comment_admission_until"])
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return deadline.astimezone(tz) if tz else deadline.replace(tzinfo=None)
    monkeypatch.setattr("src.sa.article_acquisition_scope.datetime", Clock)
    result = _handle_save_comments_only(case.dal, packet)
    assert result["comment_scope_reason"] == "sa_portfolio_article_window_expired"
    assert result["comments_scope_skipped"]
    assert case.conn.execute("SELECT COUNT(*) FROM sa_article_comments").fetchone()[0] == 0
    assert case.conn.execute("SELECT comment_scan_attempted_at,comment_backfill_pending FROM sa_articles").fetchone()[:] == (None,0)


def test_portfolio_comment_count_churn_does_not_invalidate_authority(scope_capture):
    case = scope_capture
    seed_portfolio(case)
    packet = message(case)
    case.conn.execute("UPDATE sa_articles SET comments_count=39,updated_at='2026-10-19T00:00:00Z'")
    case.conn.commit()
    result = _handle_save_comments_only(case.dal, packet)
    assert result["comment_scan_usable"] is True


def test_portfolio_direct_structure_history_cannot_mark_complete(scope_capture):
    from src.sa.comment_structure import record_thread_scan
    case = scope_capture
    seed_portfolio(case)
    case.conn.execute("INSERT INTO sa_article_comments(article_id,comment_id,comment_text) VALUES('2001','old','Retained')")
    rows = [{"comment_id":"old", "structure_version":1, "root_comment_id":"old", "root_relation_source":"dom",
             "structure_snapshot_complete":True, "addressed_relation_source":"unknown"}]
    record_thread_scan(case.conn, "2001", rows, now=datetime.now(timezone.utc).isoformat(), terminal=True, history=True, expected_revision=0)
    assert case.conn.execute("SELECT structure_rebuilt_at FROM sa_articles").fetchone()[0] is None
