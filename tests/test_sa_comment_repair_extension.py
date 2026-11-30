import base64
import json
import subprocess

import pytest

from tests.test_sa_extension_reconciliation_flow import _DETAIL_FLOW_SETUP, _run_background, _NODE_RUNNER, ROOT, BACKGROUND
from tests.sa_acquisition_helpers import ADMITTED_TASK, AUTHORITY


def request(body):
    runner = _NODE_RUNNER.replace("onMessage: listener,", "onMessage: {addListener(fn) {context.requestListener=fn;}},")
    runner = runner.replace("vm.createContext(context);", "context.chrome.runtime.id='approved-extension';context.chrome.runtime.getURL=file=>'moz-extension://approved/'+file;vm.createContext(context);")
    encoded = base64.b64encode((ADMITTED_TASK + AUTHORITY + body).encode()).decode()
    result = subprocess.run(["node","-e",runner,str(BACKGROUND),encoded],cwd=ROOT,capture_output=True,text=True)
    assert result.returncode == 0,result.stderr
    return json.loads(result.stdout)


WORKER_SETUP = _DETAIL_FLOW_SETUP + r"""
const target={article_id:'9500136',url:'https://seekingalpha.com/article/9500136',target_revision:1,provider_comments_count:637};
const settings={comment_repair_budget_seconds:300,comment_repair_interval_seconds:900};
const started=new Date().toISOString();
let claimed=0,removed=0,unregistered=0,failures=[];
saAcquisitionTask.started_at=started;
saAcquisitionTask.commentCaptureContext=()=>({task_id:'b'.repeat(32),token:'a'.repeat(32),generation:1});
saAcquisitionTask.interrupt=function(detail,unknown){this.stop=detail;this.uncertain=!!unknown;};
getCompanyCollectorIdentity=async()=>({client_id:'f'.repeat(32),browser:'firefox'});
commentRepairAdmission=async()=>({allowed:true});
managedSaTabs.create=async()=>({id:1});
registerCollectorTab=async()=>{};
unregisterCollectorTab=async()=>{unregistered++;};
safeRemoveTab=async()=>{removed++;return true;};
captureArticle=async()=>({comments:[],scroll:{mode:'backfill',stop_reason:'stable_bottom',stable_bottom_rounds:5,comments_loaded:0,recency:{scope:'history'}}});
sendNativeMessage2=async m=>{
  calls.push(m);
  if(m.action==='get_comment_repair_state')return {status:'ok',target,settings};
  if(m.action==='claim_comment_repair'){claimed++;return {status:'ok',target,settings,started_at:started};}
  if(m.action==='save_comment_repair')return {status:'ok',comment_repair:m.comment_repair};
  if(m.action==='record_comment_repair_failure'){failures.push(m);return {status:'ok',comment_repair:m.comment_repair};}
  return {status:'ok'};
};
"""


def test_unknown_failure_before_claim_never_attaches_unpersisted_attempt():
    result = _run_background(WORKER_SETUP + r"""
      sendNativeMessage2=async()=>{throw new TypeError('transport setup failed');};
      const result=await captureCommentRepair(target,settings,true,null);
      return {result,claimed,uncertain:!!saAcquisitionTask.uncertain};
    """)
    assert result["claimed"] == 0
    assert "comment_repair" not in result["result"]
    assert result["result"]["error_type"] == "TypeError"


def test_unconfirmed_failure_persistence_keeps_collector_uncertain():
    result = _run_background(WORKER_SETUP + r"""
      const native=sendNativeMessage2;
      sendNativeMessage2=async m=>m.action==='record_comment_repair_failure'?null:native(m);
      captureArticle=async()=>{throw new TypeError('comment reader failed');};
      const result=await captureCommentRepair(target,settings,true,null);
      return {result,claimed,uncertain:!!saAcquisitionTask.uncertain,removed,unregistered};
    """)
    assert result["claimed"] == 1
    assert result["uncertain"] is True
    assert result["removed"] == result["unregistered"] == 1


def test_unconfirmed_save_keeps_collector_uncertain():
    result = _run_background(WORKER_SETUP + r"""
      const native=sendNativeMessage2;
      sendNativeMessage2=async m=>m.action==='save_comment_repair'?null:native(m);
      const result=await captureCommentRepair(target,settings,true,null);
      return {result,uncertain:!!saAcquisitionTask.uncertain,removed,unregistered};
    """)
    assert result["uncertain"] is True
    assert result["result"]["failure_phase"] == "persistence"
    assert result["removed"] == result["unregistered"] == 1


def test_unconfirmed_cleanup_does_not_unregister_the_tab_or_release_owner():
    result = _run_background(WORKER_SETUP + r"""
      safeRemoveTab=async()=>false;
      const result=await captureCommentRepair(target,settings,true,null);
      return {result,uncertain:!!saAcquisitionTask.uncertain,unregistered};
    """)
    assert result["uncertain"] is True
    assert result["unregistered"] == 0


def test_deadline_failure_records_timeout_and_next_retry_without_new_navigation():
    result = _run_background(WORKER_SETUP + r"""
      const native=sendNativeMessage2;
      sendNativeMessage2=async m=>m.action==='claim_comment_repair'?{status:'ok',target,settings:{...settings,comment_repair_budget_seconds:1},started_at:new Date(Date.now()-2000).toISOString()}:native(m);
      const result=await captureCommentRepair(target,settings,true,null);
      return {result,failures};
    """)
    assert result["result"]["reason_code"] == "detail_timeout"
    assert result["failures"][0]["comment_repair"]["stop_reason"] == "timeout"
    assert result["failures"][0]["comment_repair"]["traversal_terminal"] is False


def test_worker_invariant_includes_article_navigation_class():
    assert _run_background("return saDestination('https://seekingalpha.com/article/9500136-title');") == "article"


def test_effective_news_due_ignores_one_minute_heartbeat_until_work_really_due():
    result = _run_background(r"""
      const stamp=Date.parse('2026-10-03T03:00:00Z');
      chrome.storage.local.get=async()=>({alphaPicksAutoSyncEnabled:false,marketNewsAutoSyncEnabled:true,
        marketNewsAutoSyncIntervalMinutes:'auto',marketNewsAutoSyncLastStartedAt:new Date(stamp).toISOString()});
      getAllAlarms=async()=>[{name:MARKET_NEWS_AUTO_SYNC_ALARM,scheduledTime:stamp+60000}];
      acquisitionPaused=async()=>false;
      return {due:await nextEffectiveRoutineAt(stamp),stamp};
    """)
    assert result["due"] - result["stamp"] > 300_000


def test_manual_admission_uses_actual_enabled_routine_due_time():
    result = _run_background(r"""
      companyCollectorControl=async()=>({status:'ok',policy:{},is_owner:true});
      saAcquisitionQueue={status:()=>({pending:{routine:0}})};
      readAutoSyncIntent=async()=>({enabled:false});
      acquisitionUpgradeHeld=async()=>false;
      acquisitionPaused=async()=>false;
      nextEffectiveRoutineAt=async()=>Date.now()+60000;
      return commentRepairAdmission({settings:{comment_repair_budget_seconds:300,comment_repair_interval_seconds:900}},true);
    """)
    assert result["allowed"] is False
    assert result["reason"] == "waiting_for_routine_window"


@pytest.mark.parametrize("interval", [2**53-1, 10**12])
def test_extreme_interval_still_persists_failure_without_invalid_date(interval):
    result = _run_background(WORKER_SETUP + r"""
      settings.comment_repair_interval_seconds=INTERVAL;
      captureArticle=async()=>{throw new TypeError('comment reader failed');};
      const result=await captureCommentRepair(target,settings,true,null);
      return {result,failures};
    """.replace("INTERVAL", str(interval)))
    assert result["result"]["error_type"] == "TypeError"
    assert result["failures"][0]["comment_repair"]["next_eligible_at"] is None


@pytest.mark.parametrize("action", ["get_comment_repair_state","repair_next_comments"])
def test_comment_controls_reject_non_popup_sender_without_starting_work(action):
    result = request(r"""
      let calls=0;
      commentRepairWorker={status:async()=>{calls++;return {status:'ok'};},wake:async()=>{calls++;return {status:'ok'};}};
      const reply=await new Promise(resolve=>requestListener({action:ACTION},{id:chrome.runtime.id,url:'https://seekingalpha.com/article/9500136'},resolve));
      return {reply,calls};
    """.replace("ACTION",json.dumps(action)))
    assert result == {"reply":{"status":"error","error_code":"extension_request_rejected"},"calls":0}


def test_popup_status_forwards_manual_eligibility_without_starting_worker():
    result = request(r"""
      let received=null;
      commentRepairWorker={status:async options=>{received=options;return {status:'ok'};}};
      const reply=await new Promise(resolve=>requestListener({action:'get_comment_repair_state',manual:true},{id:chrome.runtime.id,url:chrome.runtime.getURL('popup.html')},resolve));
      return {reply,received};
    """)
    assert result["received"] == {"manual":True}


@pytest.mark.parametrize("during_navigation", [False,True])
def test_failure_keeps_time_spent_in_unfinished_stage(during_navigation):
    result = _run_background(WORKER_SETUP + r"""
      const initial=Date.now();let elapsed=0;
      Date.now=()=>initial+elapsed;
      const fail=async()=>{elapsed=6000;throw new TypeError('stage failed');};
      if(NAVIGATION)waitForTabLoad=fail;else captureArticle=fail;
      await captureCommentRepair(target,settings,true,null);
      return failures[0].comment_repair;
    """.replace("NAVIGATION",str(during_navigation).lower()))
    assert result["navigation_ms" if during_navigation else "scan_ms"] >= 6000
