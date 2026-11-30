"""A discussion belongs to its Alpha Picks article, not to a holding."""

from datetime import datetime, timedelta, timezone
import json
from zoneinfo import ZoneInfo

import pytest

from src.profile_state import ProfileStateStore
from src.sa.article_acquisition_settings import ARTICLE_SETTINGS_KEY
from src.sa_native_host import _handle_save_comments_only, handle_message
from tests.test_sa_article_acquisition_scope import scope_case
from tests.test_sa_article_body_recovery import article
from tests.test_sa_comment_acquisition_scope import scope_capture
from tests.test_sa_comment_backfill_backend import recent_policy
from tests.test_sa_company_collector import control, call, FIREFOX


def list_request(message):
    return handle_message({**message, "list_comment_refresh_version": 1})


def save_list_receipt(dal, message):
    return _handle_save_comments_only(dal, {**message, "list_comment_refresh_version": 1})


@pytest.fixture
def capture(scope_capture):
    store = ProfileStateStore(scope_capture.profile)
    store.set_setting(ARTICLE_SETTINGS_KEY, json.dumps({
        "comment_max_article_age_days": 30, "comment_repair_interval_seconds": 28800,
        "body_scope": "current", "comment_scope": "current",
    }))
    return scope_capture


def seed(case, aid="92001", *, age=5, kind="analysis", url=None, checkpoint=None):
    today = datetime.now(timezone.utc).astimezone(ZoneInfo("America/New_York")).date()
    row = {"article_id": aid, "url": url or f"https://seekingalpha.com/alpha-picks/articles/{aid}-fixture",
           "title": "Synthetic report", "article_type": kind, "published_date": (today - timedelta(days=age)).isoformat()}
    article(case.conn, aid, title=row["title"], published=row["published_date"], article_type=kind, url=row["url"])
    if checkpoint is not None:
        case.conn.execute("UPDATE sa_articles SET provider_comments_count_at_last_scan=? WHERE article_id=?", (checkpoint, aid))
    case.conn.commit()
    return row


def observation(row, n, sec=1):
    return dict(row, comments_count=n, comments_count_observed_at=f"2026-01-01T00:00:{sec:02}Z")


def plan(case, records, mode="quick"):
    reply = case.dal.save_sa_articles_meta(records, mode=mode)
    assert reply["status"] == "ok", reply
    return reply


def status(manual=False):
    reply = list_request({"action":"get_comment_repair_state", "manual":manual})
    assert reply["status"] == "ok", reply
    return reply


def save_recent(case, item, *, complete=True):
    decision = list_request({"action":"get_article_acquisition_eligibility","operation":"comments","article_id":item["article_id"]})
    assert decision["allowed"], decision
    reply = save_list_receipt(case.dal, dict(article_id=item["article_id"],
        comments=[{"comment_id":"synthetic-reply","comment_text":"Synthetic reply"}] if item["provider_comments_count"] else [],
        comment_target_revision=item["comment_target_revision"], comment_scope_proof=decision.get("comment_scope_proof"),
        provider_comments_count=item["provider_comments_count"], comment_scan_mode="quick",
        comment_scan_policy=recent_policy(), comment_scan_stop_reason="stable_bottom" if complete else "timeout",
        comment_scan_stable_bottom_rounds=2 if complete else 0))
    assert reply["status"] == "ok" and not reply.get("comments_scope_skipped"), reply
    return reply


@pytest.mark.parametrize("kind", ["analysis", "removal", "commentary", "webinar", "recap"])
def test_known_change_is_one_recent_update_independent_of_holdings(capture, kind):
    row = seed(capture, kind=kind, checkpoint=12)
    aid = row["article_id"]
    for n, sec in [(15,1), (16,2), (16,3)]:
        reply = plan(capture, [observation(row, n, sec)])
        item, = reply["need_comments"]
        assert (item["article_id"], item["comment_scan_scope"], item["comment_scan_mode"],
                item["provider_comments_count"]) == (aid, "recent", "quick", n)
        assert not reply.get("comment_backlog") and status()["target"] is None
    # A missing badge cannot forget or duplicate the last observed target.
    item, = plan(capture, [row])["need_comments"]
    assert item["provider_comments_count"] == 16
    save_recent(capture, item)
    assert plan(capture, [observation(row,16,4)])["need_comments"] == []
    assert plan(capture, [row])["need_comments"] == []
    item, = plan(capture, [observation(row,0,5)])["need_comments"]
    assert item["provider_comments_count"] == 0
    save_recent(capture, item)
    assert plan(capture, [])["need_comments"] == []
    assert capture.conn.execute("SELECT COUNT(*) FROM sa_pick_article_links").fetchone()[0] == 0
    assert capture.conn.execute("SELECT body_markdown FROM sa_articles").fetchone()[0] is None


@pytest.mark.parametrize("mode", ["quick", "full", "backfill"])
def test_first_known_positive_only_and_stale_list_cannot_undo_target(capture, mode):
    row = seed(capture)
    assert plan(capture, [row], mode)["need_comments"] == []
    assert plan(capture, [observation(row,0)], mode)["need_comments"] == []
    item, = plan(capture, [observation(row,8,4)], mode)["need_comments"]
    assert (item["provider_comments_count"],item["comment_scan_mode"]) == (8,"quick")
    item, = plan(capture, [observation(row,2,2)], mode)["need_comments"]
    assert item["provider_comments_count"] == 8
    save_recent(capture,item)
    assert plan(capture, [], mode)["need_comments"] == []


@pytest.mark.parametrize("age,eligible", [(30,True),(31,False),(-1,False)])
def test_age_source_and_archive_still_gate(capture, age, eligible):
    row = seed(capture, age=age)
    generic = seed(capture, "92002", url="https://seekingalpha.com/article/92002-fixture")
    mismatch = seed(capture, "92003", url="https://seekingalpha.com/alpha-picks/articles/92002-fixture")
    archived = seed(capture, "92004")
    capture.conn.execute("UPDATE sa_articles SET comment_archive_id='archive' WHERE article_id='92004'")
    capture.conn.commit()
    result = plan(capture,[observation(r,1) for r in (row,generic,mismatch,archived)])
    assert [i["article_id"] for i in result["need_comments"]] == ([row["article_id"]] if eligible else [])


def test_navigation_overflow_rediscovered_without_duplicate_history(capture):
    rows = [seed(capture,str(92100+i)) for i in range(6)]
    first = plan(capture,[observation(row,2) for row in rows])
    assert first["quick_workload"]["deferred_count"] == 2
    assert len(first["need_comments"]) == 4 and status()["target"] is None
    for item in first["need_comments"]:
        save_recent(capture,item)
    later = plan(capture,[])
    assert len(later["need_comments"]) == 2 and status()["target"] is None
    assert {x["article_id"] for x in first["need_comments"]+later["need_comments"]} == {r["article_id"] for r in rows}


def test_older_inflight_reply_cannot_acknowledge_newer_count(capture):
    row = seed(capture)
    old, = plan(capture,[observation(row,10)])["need_comments"]
    proof = list_request({"action":"get_article_acquisition_eligibility","operation":"comments",
                            "article_id":row["article_id"]})["comment_scope_proof"]
    new, = plan(capture,[observation(row,11,2)])["need_comments"]
    stale = save_list_receipt(capture.dal,dict(article_id=row["article_id"],
        provider_comments_count=old["provider_comments_count"],comment_scope_proof=proof,
        comment_scan_mode="quick",comment_scan_policy=recent_policy(),comments=[]))
    assert stale["comments_scope_skipped"] and status()["target"] is None
    assert plan(capture, [])["need_comments"] == [new]


@pytest.mark.parametrize("bad", ["missing", None, -1, True, "invalid", 1.5, 2**63])
def test_invalid_observed_count_cannot_overwrite_known_count(capture, bad):
    row = seed(capture)
    item, = plan(capture, [observation(row, 7)])["need_comments"]
    save_recent(capture, item)
    bad_row = observation(row, bad, 2)
    if bad == "missing":
        del bad_row["comments_count"]
    assert not plan(capture, [bad_row])["need_comments"]
    assert capture.conn.execute("SELECT comments_count FROM sa_articles").fetchone()[0] == 7


def test_receipt_with_obsolete_revision_cannot_acknowledge_same_number(capture):
    row = seed(capture)
    item, = plan(capture, [observation(row, 9)])["need_comments"]
    decision = list_request({"action": "get_article_acquisition_eligibility", "operation": "comments",
                               "article_id": row["article_id"]})
    capture.conn.execute("UPDATE sa_articles SET comment_repair_target_revision=comment_repair_target_revision+1")
    capture.conn.commit()
    reply = capture.dal._backend.update_article_comments(row["article_id"], [],
        provider_comments_count=9, comment_scan_mode="quick", comment_scan_policy=recent_policy(),
        comment_scan_stop_reason="stable_bottom", comment_scan_stable_bottom_rounds=2,
        comment_scope_authorization=decision["comment_scope_proof"], comment_target_revision=item["comment_target_revision"])
    assert reply["comments_scope_skipped"] and reply["comment_scope_reason"] == "sa_list_comment_target_changed"
    assert plan(capture, [])["need_comments"]


def test_duplicate_list_work_neither_navigates_again_nor_rearms_a_completed_count(capture):
    from tests.test_sa_extension_reconciliation_flow import _run_background
    row = seed(capture)
    item, = plan(capture, [observation(row, 3)])["need_comments"]
    request = {"action":"get_article_acquisition_eligibility","operation":"comments","article_id":row["article_id"]}
    initial = list_request(request)
    # Running out of navigation slots isn't an incomplete scan.
    list_request({"action":"handoff_comment_repairs","article_ids":[row["article_id"]]})
    assert capture.conn.execute("SELECT comment_repair_target_revision FROM sa_articles").fetchone()[0] == 0
    save_recent(capture, item)
    after = list_request(request)
    script = """
      let decision=initial;
      sendNativeMessage2=async()=>decision;
      const before=await articleCommentEligibility(item);
      decision=after;
      return [before.allowed,(await articleCommentEligibility(item)).allowed];
    """
    assert _run_background("const [item,initial,after]="+json.dumps([item,initial,after])+";"+script,
                           real_scope=True) == [True, False]
    duplicate = save_list_receipt(capture.dal, dict(article_id=row["article_id"],
        comment_scope_proof=initial["comment_scope_proof"], provider_comments_count=3,
        comment_target_revision=item["comment_target_revision"], comment_scan_mode="quick",
        comment_scan_policy=recent_policy(), comment_scan_stop_reason="timeout", comments=[]))
    assert duplicate["comments_scope_skipped"] and status()["target"] is None


@pytest.mark.parametrize("guard", ["former", "terminal", "conflicting_tickers"])
def test_verified_source_overrides_only_the_discussion_membership_filter(capture, guard):
    capture.setup("current" if guard == "conflicting_tickers" else guard)
    aid = "1001"
    url = f"https://seekingalpha.com/alpha-picks/articles/{aid}-fixture"
    capture.conn.execute("UPDATE sa_articles SET url=?", (url,))
    if guard == "conflicting_tickers":
        capture.conn.execute("UPDATE sa_articles SET list_ticker='ONE',detail_ticker='TWO'")
    capture.conn.commit()
    before = capture.history()["links"]
    row = {"article_id": aid, "url": url, "title": "Synthetic report"}
    item, = plan(capture, [observation(row, 17)])["need_comments"]
    assert item["article_id"] == aid and item["comment_acquisition_kind"] == "alpha_picks_list"
    assert capture.history()["links"] == before


@pytest.mark.parametrize("change_during_depth", [False, True])
def test_scheduled_depth_claim_and_receipt_for_unlinked_article(capture, control, monkeypatch, change_during_depth):
    from tests.test_sa_comment_repair_native import evidence
    obj, clock = control
    monkeypatch.setattr("src.sa.company_collector.CompanyCollector", lambda *a, **kw: obj)
    call(obj, "select")
    row = seed(capture, kind="webinar")
    item, = plan(capture, [observation(row, 7)])["need_comments"]
    save_recent(capture, item, complete=False)
    target = status()["target"]
    permit = call(obj, "begin_task", request_id="synthetic-depth", task_operation="alpha_picks_comment_repair",
                  mode="scheduled", trigger="alarm", intent_revision=0, build="test", protocol_version=2,
                  comment_target=target)
    assert permit["status"] == "ok", permit
    auth = {"client": FIREFOX, "token": permit["token"], "generation": permit["generation"]}
    claim = {"action": "claim_comment_repair", **auth, **target}
    before = tuple(capture.conn.iterdump())
    old = handle_message(claim)
    assert (old["error_code"], old["write_outcome"]) == ("sa_list_comment_extension_update_required", "rejected")
    assert tuple(capture.conn.iterdump()) == before
    first = list_request(claim)
    assert first["status"] == "ok" and list_request(claim) == first
    if change_during_depth:
        plan(capture, [observation(row, 8, 2)])
    receipt = evidence(obj, target)
    clock[0] += 3
    saved = list_request({"action": "save_comment_repair", **auth, **target, "comments": [],
                            "comment_scan_policy": recent_policy(scope="history", window_days=None, cutoff_at=None),
                            "comment_scan_stop_reason": "timeout", "comment_scan_stable_bottom_rounds": 0,
                            "comment_repair": receipt})
    assert saved["status"] == "ok", saved
    if change_during_depth:
        assert saved["attempt_state"] == "excluded" and saved["comment_scope_reason"] == "sa_list_comment_target_changed"
        newest, = plan(capture, [])["need_comments"]
        assert newest["provider_comments_count"] == 8 and status()["target"] is None
    else:
        finished = call(obj, "finish", token=auth["token"], result={"status": "partial", "comment_repair": saved["comment_repair"]})
        assert finished["status"] == "ok", finished
        assert not plan(capture, [observation(row, 7, 2)])["need_comments"]
        assert status()["target"] is None and status(manual=True)["target"] == target
        # A different, newly eligible article gets no independent eight-hour allowance.
        from tests.test_sa_extension_reconciliation_flow import _run_background
        second = seed(capture, "92002", kind="analysis")
        next_item, = plan(capture, [observation(second, 9)])["need_comments"]
        save_recent(capture, next_item, complete=False)
        fresh = status()
        assert fresh["target"]["article_id"] == second["article_id"]
        assert fresh["latest"]["target"] == target
        script = r"""
          companyCollectorControl=async()=>({status:'ok',policy:{},is_owner:true});
          saAcquisitionQueue={status:()=>({pending:{routine:0}})};
          readAutoSyncIntent=async()=>({enabled:true});
          acquisitionUpgradeHeld=acquisitionPaused=async()=>false;
          nextEffectiveRoutineAt=async()=>Infinity;
          fresh.settings.comment_repair_window_start=fresh.settings.comment_repair_window_end='00:00';
          const RealDate=Date, start=RealDate.parse(fresh.latest.started_at);
          let now=start+28799999;
          globalThis.Date=class extends RealDate {
            constructor(...args){super(...(args.length?args:[now]));}
            static now(){return now;}
          };
          const before=await commentRepairAdmission(fresh,false);
          now+=1;
          return [before.reason,(await commentRepairAdmission(fresh,false)).allowed];
        """
        assert _run_background("const fresh="+json.dumps(fresh)+";"+script) == ["not_due", True]


def test_routine_browser_uses_recent_budget_even_when_parent_is_backfill():
    from tests.test_sa_extension_reconciliation_flow import _DETAIL_FLOW_SETUP, _run_background
    result = _run_background(_DETAIL_FLOW_SETUP + r"""
      const until=Date.now()+180000;
      let options;
      beginArticleCapture=async()=>({assert:async()=>{},close:async()=>{}});
      articleCommentEligibility=async()=>({status:'ok',allowed:true,comment_acquisition_kind:'alpha_picks_list',
        comment_admission_until:new Date(until).toISOString(),comment_recent_scan_seconds:60});
      scrollToComments=async(_tab,opts)=>{options=opts;return {mode:opts.mode,stop_reason:'timeout'};};
      const item={article_id:'92001',comment_acquisition_kind:'alpha_picks_list',comment_scan_scope:'recent'};
      await captureArticle(1,item,'backfill',false);
      const quick=[options.mode,options.scope,options.recentSeconds,options.deadlineMs===until];
      await captureArticle(1,{article_id:'92001',comment_scan_mode:'backfill'},'backfill',false,
                           {scope:'history',repairSeconds:600});
      return {quick,deep:[options.mode,options.scope,options.repairSeconds]};
    """)
    assert result == {"quick":["quick","recent",60,True],"deep":["backfill","history",600]}


@pytest.mark.parametrize("count", [None, 12])
def test_explicit_body_capture_accepts_retained_count_without_inventing_one(capture, count):
    from src.sa_native_host import _handle_save_article_content
    from tests.test_sa_article_body_quality import PROSE
    from tests.test_sa_extension_reconciliation_flow import _DETAIL_FLOW_SETUP, _run_background
    capture.setup("current")
    url = "https://seekingalpha.com/alpha-picks/articles/1001-fixture"
    capture.conn.execute("UPDATE sa_articles SET url=?", (url,))
    capture.conn.commit()
    if count is not None:
        plan(capture, [observation({"article_id":"1001", "url":url, "title":"Synthetic report"}, count)])
    decision = list_request({"action":"get_article_acquisition_eligibility","operation":"comments","article_id":"1001"})
    script = r"""
      sendNativeMessage2=async()=>decision;
      scrollToComments=async(_tab, opts)=>({mode:opts.mode,stop_reason:'timeout'});
      const item={article_id:'1001',url:decision.comment_scope_proof.source_url};
      const automatic=await articleCommentEligibility(item);
      const explicit=await captureArticle(1,item,'backfill',true,{scope:'recent',explicitArticle:true});
      return [automatic.allowed, explicit.comment_scope_proof, explicit.comment_target_revision, explicit.scroll.mode];
    """
    automatic, proof, revision, mode = _run_background(
        _DETAIL_FLOW_SETUP+"const decision="+json.dumps(decision)+";"+script, real_scope=True)
    assert not automatic and proof == decision["comment_scope_proof"] and mode == "quick"
    msg = dict(article_id="1001", provider_comments_count=proof["provider_count"], comment_scope_proof=proof,
               comment_target_revision=revision, comment_scan_mode=mode, comment_scan_policy=recent_policy(),
               comment_scan_stop_reason="timeout", comments=[{"comment_id":"manual","comment_text":"Synthetic observation"}])
    if count is None:
        assert save_list_receipt(capture.dal, msg)["comments_scope_skipped"]
    saved = _handle_save_article_content(capture.dal, dict(msg, body_markdown=PROSE, list_comment_refresh_version=1))
    assert saved["status"] == "ok" and not saved.get("comments_scope_skipped") and saved["net_new_comments"] == 1
    if count is None:
        assert status()["target"] is None
        assert capture.conn.execute("SELECT comment_repair_target_revision FROM sa_articles").fetchone()[0] == 0


@pytest.mark.parametrize("kind", ["analysis","recap"])
def test_partial_only_escalates_once_per_observed_count(capture, kind):
    row = seed(capture, kind=kind)
    item, = plan(capture, [observation(row,15)])["need_comments"]
    save_recent(capture, item, complete=False)
    target = status()["target"]
    assert target and target["article_id"] == row["article_id"] and target["provider_comments_count"] == 15
    assert plan(capture, [observation(row,15,2)])["need_comments"] == []
    assert plan(capture, [row]).get("comment_backlog",{}).get("pending_articles") == 1
    assert status()["target"] == target
    # A spent attempt stays inspectable, but is not auto-claimed again, even long after cooldown.
    stamp = (datetime.now(timezone.utc)-timedelta(days=2)).isoformat()
    record = {"task_id":"synthetic-task","state":"partial","target":target,"started_at":stamp}
    capture.conn.execute("UPDATE sa_articles SET comment_repair_result=?,comment_repair_attempted_at=?",
                         (json.dumps(record),stamp))
    capture.conn.commit()
    repeat = plan(capture,[observation(row,15,3)])
    assert not repeat["need_comments"] and not repeat.get("comment_backlog")
    assert status()["target"] is None and status(manual=True)["target"] == target
    updated, = plan(capture, [observation(row,16,4)])["need_comments"]
    assert updated["provider_comments_count"] == 16 and status()["target"] is None
    save_recent(capture, updated, complete=False)
    newer = status()["target"]
    assert newer["provider_comments_count"] == 16 and newer["target_revision"] > target["target_revision"]
    plan(capture,[dict(row, published_date=(datetime.now(timezone.utc)-timedelta(days=32)).date().isoformat())])
    assert status()["target"] is None and status(manual=True)["target"] is None
