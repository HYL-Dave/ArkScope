"""Retention races settle as durable exclusions, not completion or failure."""

import json

import pytest

from src import sa_capture_store as store
from src.sa_native_host import handle_message
from src.sa.extension_run_protocol import derive_run_result
from tests.test_sa_comment_repair_native import case, backend, control, accepted_article_scope, admit, evidence
from tests.test_sa_comment_backfill_backend import recent_policy
from tests.test_sa_comment_repair_settlement import SETUP, _run_background
from tests.test_sa_extension_reconciliation_flow import _DETAIL_FLOW_SETUP


REASON = "sa_article_comments_archived"


@pytest.mark.parametrize("during_save", [False, True])
def test_retention_race_settles_native_attempt_without_backoff(case, monkeypatch, during_save):
    from src.sa import comment_repair
    backend, obj, _ = case
    target, auth = admit(case)
    assert handle_message({"action": "claim_comment_repair", **auth, **target})["status"] == "ok"
    def archive():
        with store.connect(backend._sa_db) as conn:
            conn.execute("UPDATE sa_articles SET comment_archive_id='batch'")
    if during_save:
        original = comment_repair.validate_target
        def change(*args, **kwargs):
            result = original(*args, **kwargs)
            archive()
            return result
        monkeypatch.setattr(comment_repair, "validate_target", change)
    else:
        archive()
    receipt = evidence(obj, target, terminal=during_save)
    result = handle_message({"action": "save_comment_repair" if during_save else "settle_comment_repair_exclusion",
        **auth, **target, "comments": [{"comment_id": "late", "comment_text": "late"}],
        "comment_repair": receipt, "comment_scan_policy": recent_policy(scope="history", window_days=None, cutoff_at=None),
        "comment_scan_stop_reason": "stable_bottom", "comment_scan_stable_bottom_rounds": 5})
    assert result["status"] == "ok", result
    assert result["attempt_state"] == "excluded"
    assert result["comment_scope_reason"] == REASON
    assert result["comment_repair"]["next_eligible_at"] is None
    assert result["comment_repair"]["traversal_terminal"] is False
    assert result["comment_repair"]["net_new_comments"] == 0
    with store.connect(backend._sa_db, read_only=True) as conn:
        row = conn.execute("SELECT * FROM sa_articles").fetchone()
        record = json.loads(row["comment_repair_result"])
        assert record["state"] == "excluded" and record["backoff"] is None
        assert row["comment_backfill_pending"] == 1
        assert row["comments_fetched_at"] is None
        assert conn.execute("SELECT COUNT(*) FROM sa_article_comments").fetchone()[0] == 0
    assert handle_message({"action": "get_comment_repair_attempt", **auth, **target}) == result


@pytest.mark.parametrize("reason", [REASON, "sa_article_comments_source_excluded"])
@pytest.mark.parametrize("before_scan,lost_reply", [(True, False), (False, False), (False, True)])
def test_extension_exclusion_releases_without_failure_or_cooldown(before_scan, lost_reply, reason):
    result = _run_background(SETUP + r'''
      const native=sendNativeMessage2;let order=[],persisted;
      if(BEFORE)captureArticle=async()=>({comments:[],scroll:{scope_skipped:true,scope_reason:REASON}});
      sendNativeMessage2=async m=>{
        order.push(m.action);
        if(['save_comment_repair','settle_comment_repair_exclusion'].includes(m.action)){
          persisted={status:'ok',attempt_state:'excluded',comment_scope_reason:REASON,
            comment_repair:{...m.comment_repair,net_new_comments:0,traversal_terminal:false,stop_reason:'unknown',next_eligible_at:null}};
          return LOST?null:persisted;
        }
        if(m.action==='get_comment_repair_attempt')return persisted;
        return native(m);
      };
      const value=await execute();
      return {...value,order,protocol:attachExtensionRunProtocol('alpha_picks_comment_repair','manual',value.result).extension_run};
    '''.replace("BEFORE", str(before_scan).lower()).replace("LOST", str(lost_reply).lower()).replace("REASON", json.dumps(reason)))
    assert result["result"]["status"] == "skipped", result
    assert result["result"]["comment_exclusions"] == {reason: 1}
    assert "record_comment_repair_failure" not in result["order"]
    assert not result["pending"] and not result["recovery"]
    protocol = result["protocol"]
    assert protocol["derived_outcome"] == "skipped"
    assert protocol["comment_exclusions"] == {reason: 1}
    assert derive_run_result({k: v for k, v in protocol.items() if k not in {"job_name", "db_status"}}) == protocol


def test_routine_save_time_exclusion_is_counted_and_survives_protocol():
    result = _run_background(_DETAIL_FLOW_SETUP + r'''
      injectContentScript=async()=>[{article_id:'9500136',url:'https://seekingalpha.com/article/9500136'}];
      sendNativeMessage2=async m=>{
        if(m.action==='save_articles_meta')return {status:'ok',need_content:[],need_comments:[{article_id:'9500136',url:'https://seekingalpha.com/article/9500136'}]};
        if(m.action==='save_comments_only')return {status:'ok',ok:true,comments_scope_skipped:true,
          comment_scope_reason:'sa_article_comments_archived',comment_scan_usable:false,comment_backfill_pending:true};
        return {status:'ok'};
      };
      captureArticle=async()=>({comments:[],scroll:{mode:'backfill',stop_reason:'stable_bottom',stable_bottom_rounds:5}});
      const details=await doDetailFetch(1,[],'backfill');
      return {details,protocol:attachExtensionRunProtocol('alpha_picks_sync','backfill',{current:{status:'ok'},closed:{status:'ok'},details}).extension_run};
    ''')
    assert result["details"]["comment_scope_skipped"] == 1
    assert result["details"]["failed"] == 0
    assert result["protocol"]["comment_exclusions"] == {REASON: 1}
    assert result["protocol"]["phases"]["article_details"]["state"] == "skipped"
    assert result["protocol"]["healthy_anchor_eligible"] is True


@pytest.mark.parametrize("retention", [False, True])
def test_scope_change_closes_running_attempt_without_false_recovery(retention):
    result = _run_background(SETUP + r'''
      const native=sendNativeMessage2;let order=[];
      captureArticle=async()=>({comments:[],scroll:{scope_skipped:true,
        scope_reason:RETENTION?'sa_article_comments_age_excluded':'sa_article_former_out_of_scope'}});
      sendNativeMessage2=async m=>{
        order.push(m.action);
        if(m.action==='settle_comment_repair_exclusion')return {status:'deferred',write_outcome:'rejected',error_code:'sa_comment_repair_exclusion_invalid'};
        if(m.action==='get_comment_repair_attempt')return {status:'ok',attempt_state:'running'};
        return native(m);
      };
      return {...await execute(),order};
    '''.replace("RETENTION", str(retention).lower()))
    assert not result["pending"] and not result["recovery"], result
    assert "record_comment_repair_failure" in result["order"]
    assert ("settle_comment_repair_exclusion" in result["order"]) is retention


@pytest.mark.parametrize("mode,enrichment,excluded", [(m, e, x) for m in ("full", "backfill")
                                                    for e in (False, True) for x in (False, True)])
def test_planned_body_only_work_keeps_specific_exclusion(mode, enrichment, excluded):
    result = _run_background(_DETAIL_FLOW_SETUP + r'''
      let scrolls=0;
      const item={article_id:'9500136',url:'https://seekingalpha.com/article/9500136',comments_allowed:false,
        ...(EXCLUDED?{comment_scope_reason:'sa_article_comments_archived'}:{})};
      injectContentScript=async()=>[item];
      beginArticleCapture=async()=>({assert:async()=>{},close:async()=>{}});
      settleArticleBeforeScroll=async()=>{};
      injectDetailScraper=async()=>({url:item.url,body_markdown:'body'});
      scrollToComments=async()=>{scrolls++;throw new Error('must not scan');};
      sendNativeMessage2=async m=>{
        if(m.action==='save_articles_meta')return {status:'ok',need_content:ENRICHMENT?[]:[item],need_comments:[],
          reconciliation:{status:'ok',enrichment:ENRICHMENT?[item]:[]}};
        if(m.action==='save_article_content')return {status:'ok',ok:true,body_saved:true,comments_scope_skipped:true};
        return {status:'ok'};
      };
      const details=await doDetailFetch(1,[],MODE);
      return {details,scrolls,protocol:attachExtensionRunProtocol('alpha_picks_sync',MODE,{current:{status:'ok'},closed:{status:'ok'},details}).extension_run};
    '''.replace("MODE", json.dumps(mode)).replace("ENRICHMENT", str(enrichment).lower()).replace("EXCLUDED", str(excluded).lower()))
    assert result["details"]["fetched"] == 1, result
    assert result["scrolls"] == 0
    assert result["protocol"].get("comment_exclusions") == ({REASON: 1} if excluded else None)
    assert result["protocol"]["healthy_anchor_eligible"] is True


@pytest.mark.parametrize("phase,state,reason,backlog,healthy", [
    ("article_details", "complete", None, False, True),
    ("article_details", "skipped", "comment_policy_excluded", False, True),
    ("article_details", "failed", "article_detail_failed", False, False),
    ("article_details", "complete", None, True, False),
    ("current_picks", "skipped", "comment_policy_excluded", False, False),
    ("closed_picks", "skipped", "comment_policy_excluded", False, False),
    ("reconciliation", "skipped", "comment_policy_excluded", False, False),
])
def test_policy_exclusions_do_not_hide_healthy_sync_anchor(tmp_path, phase, state, reason, backlog, healthy):
    import hashlib
    from tests.test_sa_extension_telemetry_outbox import replay_event
    from src.sa.extension_run_protocol import OPERATION_CONTRACTS
    from src.service.job_runs_store import JobRunsLocalStore
    phases = {name: {"state": "complete", "reason_code": None}
              for name in OPERATION_CONTRACTS["alpha_picks_sync"]["phases"]}
    phases[phase] = {"state": state, "reason_code": reason}
    payload = {"schema_version": 2, "operation": "alpha_picks_sync", "mode": "quick",
               "phases": phases, "item_outcomes": [], "comment_exclusions": {REASON: 1}}
    if backlog:
        payload["comment_backlog"] = {"pending_articles": 1, "recovery_mode": "backfill"}
    result = replay_event(tmp_path, {"client_event_id": "evt-sync-excluded", "result": payload,
        "started_at": "2026-10-14T00:00:00Z", "finished_at": "2026-10-14T00:01:00Z"})
    assert len(result["delivered"]) == 2 and result["queue"] == []
    saved = JobRunsLocalStore(tmp_path / "profile.db")
    ids = []
    for delivered in result["delivered"]:
        verified = derive_run_result(delivered["result"])
        assert verified["healthy_anchor_eligible"] is healthy
        assert delivered["result"]["healthy_anchor_eligible"] is healthy
        ids.append(saved.record_extension_event_once(
            client_event_id=delivered["client_event_id"],
            event_hash=hashlib.sha256(json.dumps(delivered, sort_keys=True).encode()).hexdigest(),
            job_name=verified["job_name"], status=verified["db_status"],
            started_at=delivered["started_at"], finished_at=delivered["finished_at"],
            duration_ms=60000, result=verified,
        ))
    assert ids[0] == ids[1]
    summary = saved.structured_extension_summary_by_name(["sa_alpha_picks_refresh"])["sa_alpha_picks_refresh"]
    anchor = summary["latest_derived_complete"]
    assert (anchor is not None) is healthy
    if healthy:
        assert anchor["id"] == ids[0]
    assert summary["latest_attempt"]["result"]["comment_exclusions"] == {REASON: 1}


def test_exclusion_round_trip_survives_outbox_native_storage_and_replay(tmp_path, monkeypatch):
    from tests.test_sa_extension_telemetry_outbox import repair_event, replay_event
    from src.api.routes import jobs
    from src.service.job_runs_store import JobRunsLocalStore
    event = repair_event("failed")
    event["result"]["phases"] = {name: {"state": "skipped", "reason_code": "comment_policy_excluded"}
                                    for name in ("extraction", "persistence")}
    event["result"]["comment_exclusions"] = {REASON: 1}
    result = replay_event(tmp_path, event)
    assert result["queue"] == [] and len(result["delivered"]) == 2
    saved = JobRunsLocalStore(tmp_path / "profile.db")
    monkeypatch.setattr(jobs, "get_job_runs_store", lambda dal: saved)
    ids = []
    for delivered in result["delivered"]:
        assert delivered["result"]["comment_exclusions"] == {REASON: 1}
        response = jobs.record_extension_job(jobs.ExtensionJobRecordRequest(**delivered), dal=None)
        assert response.persisted
        ids.append(response.run_id)
    assert ids[0] == ids[1]
    assert saved.list_runs(limit=1)[0]["result"]["comment_exclusions"] == {REASON: 1}
    assert result["summary"]["comment_exclusions"] == {REASON: 1}


@pytest.mark.parametrize("exclusions", [{}, [], None, {REASON: True}, {REASON: -1}, {REASON: 1000001},
                                       {"untrusted": 1}])
def test_invalid_exclusions_rejected_by_both_validators(tmp_path, exclusions):
    from tests.test_sa_comment_repair_protocol import payload, assert_rejected
    value = payload()
    value["comment_exclusions"] = exclusions
    assert_rejected(tmp_path, value)
