"""Offline regressions for the nonfinancial sync reliability batch."""

import json

import pytest

from tests.test_sa_extension_reconciliation_flow import _run_background


NEWS_SETUP = r"""
cleanupCollectorTabs=async()=>{};
registerCollectorTab=unregisterCollectorTab=async()=>{};
managedSaTabs.create=async()=>({id:7});
managedSaTabs.update=async()=>{};
chrome.tabs.update=async()=>{};
safeRemoveTab=async()=>{};
sleep=async()=>{};
sendProgress=()=>{};
waitForMarketNewsPageLoad=async()=>{};
waitForMarketNewsReady=async()=>({ok:true});
getMarketNewsRecentIds=async()=>[];
scrollMarketNews=async()=>{};
injectMarketNewsScraper=async()=>[];
waitForTabLoad=async()=>{};
installMarketNewsPageGuards=async()=>{};
fetchMarketNewsDetailWithRetry=async()=>({ok:true});
saveMarketNewsState=async()=>{};
sendNativeMessage2=async()=>({status:'ok',saved:0,need_detail:
  [{news_id:'123',url:'https://seekingalpha.com/news/123-offline'}]});
"""


def news_failure(stage, message):
    setup = NEWS_SETUP.replace("fetchMarketNewsDetailWithRetry=async()=>({ok:true});", "") if stage.startswith("helper_") else NEWS_SETUP
    return _run_background(setup + "const config=" + json.dumps(dict(stage=stage, message=message)) + r""";
      const diagnostics=SAExtensionDiagnostics.createCollector();
      const fail=async()=>{throw Error(config.message);};
      if(config.stage==='helper_returned'){
        let clock=Date.now(); Date.now=()=>clock;
        sleep=async ms=>{clock+=ms || 500;};
        managedSaTabs.reload=async()=>{};
        inspectSaAccess=async()=>{};
        chrome.scripting.executeScript=async()=>[{result:{status:'loading'}}];
      }else if(config.stage==='helper_injection'){
        waitForMarketNewsDetailReady=async()=>({ok:true});
        injectDetailScraper=fail;
      }else if(config.stage==='navigation')waitForTabLoad=fail;
      else if(config.stage==='injection')installMarketNewsPageGuards=fail;
      else fetchMarketNewsDetailWithRetry=fail;
      const result=await doMarketNewsRefresh('quick',{diagnostics});
      return {result,run:attachExtensionRunProtocol('market_news_sync','quick',result).extension_run,
        diagnostics:diagnostics.freeze(),rejected:diagnostics.rejectedCount()};
    """)


@pytest.mark.parametrize("stage,message,reason,diagnostic_stage", [
    ("navigation", "Timeout waiting for tab load", "navigation_timeout", "tab_navigation"),
    ("detail", "market news detail timeout", "detail_timeout", "page_readiness"),
    ("helper_returned", "Timeout waiting for market news detail", "detail_timeout", "page_readiness"),
])
def test_news_timeout_catches_keep_reason_message_and_stage(stage, message, reason, diagnostic_stage):
    captured = news_failure(stage, message)
    assert captured["result"]["detail_failed"] == 1
    assert captured["result"]["detail_failures"][0]["reason_code"] == reason
    assert captured["run"]["item_outcomes"][0]["reason_code"] == reason
    entry = captured["diagnostics"]["entries"][0]
    assert entry["stage"] == diagnostic_stage
    assert entry["message"] == message
    assert entry["reason_code"] == reason
    assert captured["rejected"] == 0


@pytest.mark.parametrize("stage,message,expected_stage", [
    ("detail", "Could not establish connection. Receiving end does not exist.", "page_readiness"),
    ("injection", "Extension context invalidated.", "script_injection"),
    ("navigation", "No tab with id: 7.", "tab_navigation"),
    ("helper_injection", "Extension context invalidated.", "script_injection"),
])
def test_news_unknown_failures_preserve_known_browser_cause_and_actual_stage(stage, message, expected_stage):
    captured = news_failure(stage, message)
    entry = captured["diagnostics"]["entries"][0]
    assert entry["stage"] == expected_stage
    assert entry["message"] == message
    assert entry["reason_code"] == "unknown_failure"
    assert captured["run"]["item_outcomes"][0]["reason_code"] == "unknown_failure"
    assert captured["rejected"] == 0


@pytest.mark.parametrize("message", [
    "market news detail timeout https://seekingalpha.com/news/123?key=PRIVATE_QUERY",
    "market news detail timeout api_key=sk-proj-PRIVATE_CREDENTIAL",
    "market news detail timeout Bearer PRIVATE_TOKEN",
])
def test_news_error_text_is_sanitized_before_storage_and_diagnostics(message):
    captured = news_failure("detail", message)
    entry = captured["diagnostics"]["entries"][0]
    assert entry["message"]
    assert entry["reason_code"] == "detail_timeout"
    assert captured["rejected"] == 0
    serialized = json.dumps({"diagnostics": captured["diagnostics"], "run": captured["run"],
                             "detail_failures": captured["result"]["detail_failures"]})
    assert "PRIVATE_" not in serialized
    assert "https://" not in serialized
    assert "sk-proj-" not in serialized


def test_news_no_new_items_is_complete_without_diagnostics():
    captured = _run_background(NEWS_SETUP + r"""
      sendNativeMessage2=async()=>({status:'ok',saved:0,need_detail:[]});
      const diagnostics=SAExtensionDiagnostics.createCollector();
      const result=await doMarketNewsRefresh('quick',{diagnostics});
      return {result,run:attachExtensionRunProtocol('market_news_sync','quick',result).extension_run,
        diagnostics:diagnostics.freeze()};
    """)
    assert captured["result"]["count"] == captured["result"]["detail_failed"] == 0
    assert captured["run"]["derived_outcome"] == "complete"
    assert captured["run"]["db_status"] == "succeeded"
    assert captured["diagnostics"]["entries"] == []


@pytest.mark.parametrize("stage,message,reason,expected_stage", [
    ("detail", "market news detail timeout", "detail_timeout", "page_readiness"),
    ("injection", "Extension context invalidated.", "unknown_failure", "script_injection"),
    ("detail", "Could not establish connection. Receiving end does not exist.", "unknown_failure", "page_readiness"),
    ("helper_returned", "Timeout waiting for market news detail", "detail_timeout", "page_readiness"),
    ("helper_injection", "Extension context invalidated.", "unknown_failure", "script_injection"),
])
def test_news_error_diagnostics_survive_native_job_receipt(tmp_path, monkeypatch, stage, message, reason, expected_stage):
    from src.api.routes import jobs as jobs_route
    from src.sa.company_collector import CompanyCollector
    from src.sa_native_host import _handle_record_extension_job
    from src.service.job_runs_store import JobRunsLocalStore
    from tests.test_sa_acquisition_authority import activate, call, navigation, UNCAPPED

    captured = news_failure(stage, message)
    collector = CompanyCollector(tmp_path / "control.db", clock=lambda: 100000.)
    activate(collector, UNCAPPED)
    permit = call(collector, "begin_task", generation=1, request_id="offline-news-timeout",
                  task_operation="market_news_sync", mode="quick", trigger="manual",
                  intent_revision=0, build="test", protocol_version=2)
    navigation(collector, permit)
    receipt = call(collector, "finish_task", token=permit["token"], generation=1,
                   cleanup_confirmed=True, result={"status": "partial"})["acquisition"]
    monkeypatch.setattr("src.sa.company_collector.CompanyCollector", lambda: collector)
    store = JobRunsLocalStore(tmp_path / "jobs.db")
    monkeypatch.setattr(jobs_route, "get_job_runs_store", lambda dal: store)
    monkeypatch.setattr("src.sa_native_host._post_extension_job_to_sidecar", lambda event:
                        jobs_route.record_extension_job(jobs_route.ExtensionJobRecordRequest(**event), dal=None).model_dump())
    wire = {k: v for k, v in captured["run"].items() if k not in {"job_name", "db_status"}}
    occurred = captured["diagnostics"]["entries"][0]["occurred_at"]
    event = dict(client_event_id="offline-news-timeout", started_at=occurred,
                 finished_at=occurred, result=wire, acquisition=receipt,
                 extension_diagnostics=captured["diagnostics"])
    result = _handle_record_extension_job(None, event)
    assert result["persisted"] is True, result
    entry = store.list_runs(limit=1)[0]["payload"]["extension_diagnostics"]["entries"][0]
    assert entry["message"] == message
    assert entry["stage"] == expected_stage
    assert entry["reason_code"] == reason


@pytest.mark.parametrize("stage,reason", [("navigation", "navigation_timeout"), ("detail", "detail_timeout"),
                                         ("hanging_detail", "detail_timeout")])
def test_body_timeout_is_a_failure_not_operator_cancellation(stage, reason):
    captured = _run_background("const config=" + json.dumps(dict(stage=stage)) + r""";
      const diagnostics=SAExtensionDiagnostics.createCollector();
      getCompanyCollectorIdentity=async()=>({client_id:'f'.repeat(32),browser:'firefox'});
      saAcquisitionTask.bodyCaptureContext=()=>({});
      acquisitionPaused=async()=>false;
      managedSaTabs.create=async()=>({id:7});
      registerCollectorTab=unregisterCollectorTab=async()=>{};
      safeRemoveTab=async()=>{};
      waitForTabLoad=async()=>{if(config.stage==='navigation')throw Error('Timeout waiting for tab load');};
      waitForArticleReady=async()=>({ok:true});
      beginArticleCapture=async()=>({assert:async()=>{},close:async()=>{}});
      settleArticleBeforeScroll=inspectSaAccess=async()=>{};
      if(config.stage==='hanging_detail'){
        const realTimeout=setTimeout;
        setTimeout=(fn,ms)=>realTimeout(fn,Math.min(ms,1));
        injectDetailScraper=()=>new Promise(()=>{});
      }else injectDetailScraper=async()=>{throw Error('article body detail timeout');};
      const target={article_id:'1000',url:'https://seekingalpha.com/article/1000-offline',body_sha256:'a'.repeat(64)};
      sendNativeMessage2=async()=>({status:'ok',target});
      const result=await captureArticleBodyRecovery(target,{body_job_id:'b'.repeat(32),cancelled:false},diagnostics);
      return {result,run:attachExtensionRunProtocol('alpha_picks_body_repair','manual',result).extension_run,
        diagnostics:diagnostics.freeze()};
    """)
    assert captured["result"]["status"] == "error"
    assert captured["result"]["reason_code"] == reason
    assert captured["run"]["derived_outcome"] == "failed"
    assert captured["diagnostics"]["entries"][0]["reason_code"] == reason
