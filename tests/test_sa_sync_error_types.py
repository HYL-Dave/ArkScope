"""Safe browser error types survive redaction and native NEWS/BODY receipts."""

import base64
import json
import sqlite3
import subprocess

import pytest

from src.api.routes import jobs as jobs_route
from src.sa.company_collector import CompanyCollector
from src.sa.extension_run_protocol import derive_run_result
from src.sa_native_host import _handle_record_extension_job
from src.service.job_runs_store import JobRunsLocalStore
from tests.test_sa_acquisition_authority import activate, call, navigation, UNCAPPED
from tests.test_sa_article_acquisition_scope import scope_case
from tests.test_sa_article_body_recovery import NARRATIVE
from tests.test_sa_body_recovery_jobs import journal_case
from tests.sa_acquisition_helpers import ADMITTED_TASK, AUTHORITY
from tests.test_sa_extension_reconciliation_flow import BACKGROUND, ROOT, _NODE_RUNNER, _run_background
from tests.test_sa_sync_reliability import NEWS_SETUP


ERROR_SETUP = r"""
function rawFailure() {
  if (config.kind === 'TypeError') {
    try { const missing = undefined; missing.PRIVATE_UNDEFINED_PROPERTY; }
    catch (error) { return error; }
  }
  const message = 'NetworkError when attempting to fetch resource. ' +
    'https://private.invalid/path?key=PRIVATE_QUERY /home/private/key api_key=sk-PRIVATE_KEY';
  return config.kind === 'NetworkError' ? new DOMException(message, 'NetworkError')
    : Object.assign(new Error(message), {name:config.kind});
}
const raw = rawFailure();
if (config.own_name) Object.defineProperty(raw, 'name', {value:raw.name,enumerable:false});
const fail = async () => {throw raw;};
const returned = {ok:false,reason_code:'dom_not_ready',error:raw.message,error_type:raw.name};
"""


def _run_firefox_background(body):
    # Match the manifest: the shim loads before protocol/diagnostics, but calls
    # the real promise API only after background initialization completes.
    runner = _NODE_RUNNER.replace("vm.runInContext(source, context);", r"""
        context.chrome.runtime.onMessage.removeListener = function () {};
        context.browser = context.chrome;
        context.navigator = {locks:{request:(_name, work)=>Promise.resolve().then(work)}};
        context.importScripts('compat_firefox.js');
        vm.runInContext(source, context);
    """)
    encoded = base64.b64encode((ADMITTED_TASK + AUTHORITY + body).encode()).decode("ascii")
    completed = subprocess.run(["node", "-e", runner, str(BACKGROUND), encoded],
        cwd=ROOT, capture_output=True, text=True, check=False)
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


def news_error(kind, path, *, own_name=False):
    setup = NEWS_SETUP
    if path.startswith("helper_"):
        setup = setup.replace("fetchMarketNewsDetailWithRetry=async()=>({ok:true});", "")
    return _run_background("const config=" + json.dumps(dict(kind=kind, path=path, own_name=own_name)) + ";"
        + setup + ERROR_SETUP + r"""
        if (config.path === 'catch') installMarketNewsPageGuards=fail;
        else if (config.path === 'helper_catch') {
          waitForMarketNewsDetailReady=async()=>({ok:true});
          injectDetailScraper=fail;
        } else {
          managedSaTabs.reload=async()=>{};
          waitForMarketNewsDetailReady=async()=>returned;
        }
        const diagnostics=SAExtensionDiagnostics.createCollector();
        const result=await doMarketNewsRefresh('quick',{diagnostics});
        return {result,run:attachExtensionRunProtocol('market_news_sync','quick',result).extension_run,
          diagnostics:diagnostics.freeze(),rejected:diagnostics.rejectedCount(),
          name_enumerable:Object.prototype.propertyIsEnumerable.call(raw,'name'),
          error_instance:raw instanceof Error || raw instanceof DOMException};
    """)


def body_error(kind, path):
    firefox = path.startswith("firefox_")
    runner = _run_firefox_background if firefox else _run_background
    return runner("const config=" + json.dumps(dict(kind=kind, path=path, own_name=firefox)) + ";"
        + ERROR_SETUP + r"""
        const diagnostics=SAExtensionDiagnostics.createCollector();
        getCompanyCollectorIdentity=async()=>({client_id:'f'.repeat(32),browser:'firefox'});
        acquisitionPaused=async()=>false;
        managedSaTabs.create=async()=>({id:7});
        registerCollectorTab=unregisterCollectorTab=async()=>{};
        safeRemoveTab=async()=>true;
        waitForTabLoad=async()=>{};
        waitForArticleReady=async()=>({ok:true});
        beginArticleCapture=async()=>({assert:async()=>{},close:async()=>{}});
        settleArticleBeforeScroll=inspectSaAccess=async()=>{};
        injectDetailScraper=config.path === 'catch' ? fail : async()=>returned;
        const target={article_id:'1000',url:'https://seekingalpha.com/article/1000-offline',body_sha256:'a'.repeat(64)};
        let adapter, helper;
        if (config.path.startsWith('firefox_')) {
          browser.runtime.sendNativeMessage=()=>{
            if (config.path === 'firefox_sync') throw raw;
            return Promise.reject(raw);
          };
          adapter=await new Promise(resolve=>chrome.runtime.sendNativeMessage(NATIVE_HOST,{action:'ping'},
            ()=>resolve(Object.assign({},chrome.runtime.lastError))));
          helper=await sendNativeMessage2({action:'ping'});
        } else sendNativeMessage2=async()=>({status:'ok',target});
        let terminal;
        authorityReply=async(operation,message)=>{
          if(operation==='finish_task') terminal=message.result;
        };
        const result=await saAcquisition.runTask({operation:'alpha_picks_body_repair',mode:'manual'},async task=>{
          saAcquisitionTask=task;
          const captured=await captureArticleBodyRecovery(target,{body_job_id:'b'.repeat(32),cancelled:false},diagnostics);
          return attachExtensionRunProtocol('alpha_picks_body_repair','manual',captured);
        });
        return {result,run:result.extension_run,terminal,
          diagnostics:diagnostics.freeze(),rejected:diagnostics.rejectedCount(),adapter,helper,
          name_enumerable:Object.prototype.propertyIsEnumerable.call(raw,'name')};
    """)


def news_phase_error(kind, path, *, retry_kind=None):
    setup = NEWS_SETUP
    if path == "page_load":
        setup = setup.replace("waitForMarketNewsPageLoad=async()=>{};", "")
        setup = setup.replace("waitForTabLoad=async()=>{};", "")
    return _run_background(setup + "const config=" + json.dumps(dict(kind=kind, path=path, retry_kind=retry_kind)) + ";"
        + ERROR_SETUP + r"""
        let loadAttempts=0, probes=0, second=raw;
        if (config.retry_kind) {config.kind=config.retry_kind; second=rawFailure();}
        if (config.path === 'page_load') {
          chrome.tabs.onUpdated=chrome.tabs.onRemoved={addListener(){},removeListener(){}};
          chrome.tabs.get=async()=>{throw ++loadAttempts === 1 ? raw : second;};
          managedSaTabs.reload=async()=>{};
          chrome.scripting.executeScript=async()=>{
            probes++;
            return [{result:{status:'loading',readyState:'loading',count:0,textLength:0,
              url:'https://private.invalid/PRIVATE_PROBE?key=PRIVATE_QUERY'}}];
          };
        } else {
          sendNativeMessage2=async()=>({status:'error',error_code:'native_host_unavailable',
            error:raw.message,error_type:raw.name});
        }
        const diagnostics=SAExtensionDiagnostics.createCollector();
        const result=await doMarketNewsRefresh('quick',{diagnostics});
        return {result,run:attachExtensionRunProtocol('market_news_sync','quick',result).extension_run,
          diagnostics:diagnostics.freeze(),rejected:diagnostics.rejectedCount(),loadAttempts,probes};
    """)


def persist_job(captured, receipt, collector, tmp_path, monkeypatch):
    monkeypatch.setattr("src.sa.company_collector.CompanyCollector", lambda: collector)
    store = JobRunsLocalStore(tmp_path / "jobs.db")
    monkeypatch.setattr(jobs_route, "get_job_runs_store", lambda dal: store)
    monkeypatch.setattr("src.sa_native_host._post_extension_job_to_sidecar", lambda event:
        jobs_route.record_extension_job(jobs_route.ExtensionJobRecordRequest(**event), dal=None).model_dump())
    wire = {k: v for k, v in captured["run"].items() if k not in {"job_name", "db_status"}}
    occurred = captured["diagnostics"]["entries"][0]["occurred_at"]
    reply = _handle_record_extension_job(None, dict(client_event_id="safe-error-type",
        started_at=occurred, finished_at=occurred, result=wire, acquisition=receipt,
        extension_diagnostics=captured["diagnostics"]))
    assert reply["persisted"] is True, reply
    row = store.list_runs(limit=1)[0]
    assert row["payload"]["extension_diagnostics"]["status"] == "recorded"
    assert derive_run_result(wire) == captured["run"]
    return row


def finish_news_task(collector):
    activate(collector, UNCAPPED)
    permit = call(collector, "begin_task", generation=1, request_id="news-error-type",
        task_operation="market_news_sync", mode="quick", trigger="manual",
        intent_revision=0, build="test", protocol_version=2)
    navigation(collector, permit)
    return call(collector, "finish_task", token=permit["token"], generation=1,
        cleanup_confirmed=True, result={"status": "partial"})["acquisition"]


@pytest.mark.parametrize("kind", ["TypeError", "NetworkError"])
@pytest.mark.parametrize("path", ["catch", "helper_catch", "helper_return"])
def test_news_redacted_error_type_survives_native_receipt(tmp_path, monkeypatch, kind, path):
    captured = news_error(kind, path)
    collector = CompanyCollector(tmp_path / "control.db", clock=lambda: 100000.)
    receipt = finish_news_task(collector)
    row = persist_job(captured, receipt, collector, tmp_path, monkeypatch)
    diagnostic = row["payload"]["extension_diagnostics"]["entries"][0]
    assert diagnostic["message"] == "Error details redacted"
    assert diagnostic.get("error_type") == kind
    assert row["result"]["item_outcomes"][0]["error_type"] == kind
    assert captured["result"]["detail_failures"][0]["error_type"] == kind
    assert captured["rejected"] == 0
    assert row["status"] == "failed"
    assert row["result"]["derived_outcome"] == "degraded"
    assert "PRIVATE_" not in json.dumps(row)
    assert diagnostic["stage"] == ("page_readiness" if path == "helper_return" else "script_injection")
    from src.service.sa_extension_health import _diagnostics_projection
    assert _diagnostics_projection(row)["entries"][0]["error_type"] == kind


@pytest.mark.parametrize("kind", ["Error", "TypeError", "NetworkError", "TypeError api_key=sk-PRIVATE_NAME"])
def test_non_enumerable_error_name_is_classified_before_native_receipt(tmp_path, monkeypatch, kind):
    captured = news_error(kind, "helper_catch", own_name=True)
    assert captured["error_instance"] is True
    assert captured["name_enumerable"] is False
    collector = CompanyCollector(tmp_path / "control.db", clock=lambda: 100000.)
    row = persist_job(captured, finish_news_task(collector), collector, tmp_path, monkeypatch)
    entry = row["payload"]["extension_diagnostics"]["entries"][0]
    if kind == "TypeError api_key=sk-PRIVATE_NAME":
        assert "error_type" not in entry
    else:
        assert entry["error_type"] == kind
        assert row["result"]["item_outcomes"][0]["error_type"] == kind
    assert entry["message"] == "Error details redacted"
    assert "PRIVATE_" not in json.dumps(row)


@pytest.mark.parametrize("kind", ["TypeError", "NetworkError"])
@pytest.mark.parametrize("path", ["catch", "helper_return"])
def test_body_redacted_error_type_survives_native_receipt_and_retry_status(journal_case, tmp_path, monkeypatch, kind, path):
    captured = body_error(kind, path)
    case = journal_case
    job = case.start()
    permit = case.begin(job)
    receipt = call(case.collector, "finish_task", token=permit["token"], generation=1,
        cleanup_confirmed=True, result=captured["terminal"])["acquisition"]
    row = persist_job(captured, receipt, case.collector, tmp_path, monkeypatch)
    diagnostic = row["payload"]["extension_diagnostics"]["entries"][0]
    assert diagnostic.get("message") == "Error details redacted"
    assert diagnostic.get("error_type") == kind
    assert row["result"]["phases"]["extraction"]["error_type"] == kind
    assert captured["terminal"]["error_type"] == kind
    assert captured["result"]["error"] == "Error details redacted"
    assert captured["rejected"] == 0
    assert row["status"] == "failed"
    checkpoint = case.control("checkpoint", job_id=job["job_id"], revision=job["revision"],
        article_id="1000", task_id=receipt["task_id"])
    assert checkpoint["status"] == "ok", checkpoint
    page = case.control("items", job_id=job["job_id"])
    item = page["items"][0]
    assert item["error_type"] == kind
    assert item["state"] == "pending"
    assert item["failure_count"] == item["attempt_count"] == 1
    assert item["next_eligible_at"]
    with sqlite3.connect(case.collector.path) as db:
        task = json.loads(db.execute("SELECT payload FROM acquisition_tasks WHERE task_id=?",
            (receipt["task_id"],)).fetchone()[0])
    assert task["result"]["error_type"] == kind
    assert "PRIVATE_" not in json.dumps([row, task["result"], page])


@pytest.mark.parametrize("kind,expected_type", [
    ("NetworkError", "NetworkError"), ("TypeError", "TypeError"),
    ("NetworkError api_key=sk-PRIVATE_NAME", None),
])
@pytest.mark.parametrize("path", ["firefox_async", "firefox_sync"])
def test_firefox_native_adapter_type_survives_body_terminal_and_receipt(journal_case, tmp_path, monkeypatch, kind, expected_type, path):
    captured = body_error(kind, path)
    assert captured["name_enumerable"] is False
    assert captured["adapter"].get("error_type") == expected_type
    assert captured["helper"].get("error_type") == expected_type
    assert captured["helper"]["error_code"] == "native_host_unavailable"
    assert captured["adapter"]["message"] == captured["helper"]["error"] == "Error details redacted"
    assert captured["terminal"].get("error_type") == expected_type
    assert captured["result"]["error"] == "Error details redacted"
    case = journal_case
    job = case.start()
    permit = case.begin(job)
    receipt = call(case.collector, "finish_task", token=permit["token"], generation=1,
        cleanup_confirmed=True, result=captured["terminal"])["acquisition"]
    row = persist_job(captured, receipt, case.collector, tmp_path, monkeypatch)
    entry = row["payload"]["extension_diagnostics"]["entries"][0]
    assert entry.get("error_type") == expected_type
    assert entry["stage"] == "native_transport"
    assert entry["message"] == "Error details redacted"
    phase = row["result"]["phases"]["extraction"]
    assert phase.get("error_type") == expected_type
    assert phase["reason_code"] == "native_host_unavailable"
    assert row["status"] == "failed"
    checkpoint = case.control("checkpoint", job_id=job["job_id"], revision=job["revision"],
        article_id="1000", task_id=receipt["task_id"])
    assert checkpoint["status"] == "ok", checkpoint
    item = case.control("items", job_id=job["job_id"])["items"][0]
    assert item.get("error_type") == expected_type
    assert item["state"] == "pending"
    assert item["failure_count"] == item["attempt_count"] == 1
    assert item["next_eligible_at"]
    assert captured["rejected"] == 0
    assert "PRIVATE_" not in json.dumps([captured, row, item])


@pytest.mark.parametrize("kind,retry_kind,expected_type", [
    ("TypeError", None, "TypeError"), ("NetworkError", None, "NetworkError"),
    ("TypeError", "NetworkError", "NetworkError"),
    ("TypeError api_key=sk-PRIVATE_NAME", None, None),
])
def test_news_page_load_retry_preserves_underlying_type_in_native_receipt(tmp_path, monkeypatch, kind, retry_kind, expected_type):
    captured = news_phase_error(kind, "page_load", retry_kind=retry_kind)
    assert captured["loadAttempts"] == captured["probes"] == 2
    collector = CompanyCollector(tmp_path / "control.db", clock=lambda: 100000.)
    row = persist_job(captured, finish_news_task(collector), collector, tmp_path, monkeypatch)
    entry = row["payload"]["extension_diagnostics"]["entries"][0]
    assert entry.get("error_type") == expected_type
    assert entry["stage"] == "extension_runtime"
    assert entry["reason_code"] == "unknown_failure"
    assert entry["message"] == "Error details redacted"
    assert captured["result"].get("error_type") == expected_type
    phase = row["result"]["phases"]["list_navigation"]
    assert phase.get("error_type") == expected_type
    assert phase["reason_code"] == "list_navigation_failed"
    assert row["status"] == "failed"
    assert captured["rejected"] == 0
    assert "PRIVATE_" not in json.dumps([captured, row])


@pytest.mark.parametrize("kind,expected_type", [
    ("NetworkError", "NetworkError"), ("TypeError", "TypeError"),
    ("NetworkError api_key=sk-PRIVATE_NAME", None),
])
def test_news_metadata_rejection_preserves_type_in_return_and_native_receipt(tmp_path, monkeypatch, kind, expected_type):
    captured = news_phase_error(kind, "metadata_save")
    collector = CompanyCollector(tmp_path / "control.db", clock=lambda: 100000.)
    row = persist_job(captured, finish_news_task(collector), collector, tmp_path, monkeypatch)
    entry = row["payload"]["extension_diagnostics"]["entries"][0]
    assert entry.get("error_type") == expected_type
    assert entry["stage"] == "native_transport"
    assert captured["result"].get("error_type") == expected_type
    assert captured["result"]["error"] == "Error details redacted"
    phase = row["result"]["phases"]["metadata_save"]
    assert phase.get("error_type") == expected_type
    assert phase["reason_code"] == "metadata_save_failed"
    assert row["result"]["phases"]["list_navigation"]["state"] == "complete"
    assert row["result"]["phases"]["list_scrape"]["state"] == "complete"
    assert row["status"] == "failed"
    assert captured["rejected"] == 0
    assert "PRIVATE_" not in json.dumps([captured, row])


@pytest.mark.parametrize("transition", ["cancel", "body_present"])
def test_body_error_type_is_not_attached_to_later_skipped_state(journal_case, transition):
    case = journal_case
    job = case.start()
    permit = case.begin(job)
    finished = call(case.collector, "finish_task", token=permit["token"], generation=1,
        cleanup_confirmed=True, result={"status": "error", "error_code": "parser_empty", "error_type": "TypeError"})
    assert finished["status"] == "ok"
    case.control("checkpoint", job_id=job["job_id"], revision=job["revision"], article_id="1000", task_id=permit["task_id"])
    assert case.control("items", job_id=job["job_id"])["items"][0]["error_type"] == "TypeError"
    if transition == "cancel":
        case.control("cancel", job_id=job["job_id"], revision=job["revision"])
    else:
        case.conn.execute("UPDATE sa_articles SET body_markdown=?", (NARRATIVE,))
        case.conn.commit()
        case.now[0] += 61
        case.control("next", job_id=job["job_id"], revision=job["revision"])
    item = case.control("items", job_id=job["job_id"])["items"][0]
    assert item["state"] == "skipped"
    assert "error_type" not in item


@pytest.mark.parametrize("value", [{"name": "TypeError", "error": "PRIVATE_OBJECT_NAME"}, ["TypeError"], "toString", None])
def test_collector_error_type_field_must_be_an_allowlisted_string(value):
    captured = _run_background("const value=" + json.dumps(value) + r""";
        const collector=SAExtensionDiagnostics.createCollector();
        const accepted=collector.record({stage:'script_injection',reason_code:'unknown_failure',
          target_kind:'market_news_detail',retryable:true,attempt_count:1,error_type:value});
        return {accepted,diagnostics:collector.freeze()};
    """)
    assert captured["accepted"] is False
    assert captured["diagnostics"]["entries"] == []
    assert "PRIVATE_" not in json.dumps(captured)


@pytest.mark.parametrize("kind", ["TypeError PRIVATE_NAME api_key=sk-PRIVATE_KEY", "https://private.invalid/PRIVATE_NAME", "/home/private/PRIVATE_NAME"])
@pytest.mark.parametrize("flow,path", [("news", "catch"), ("news", "helper_catch"), ("news", "helper_return"),
    ("body", "catch"), ("body", "helper_return")])
def test_custom_error_name_and_unknown_message_do_not_leak(journal_case, tmp_path, monkeypatch, flow, path, kind):
    captured = news_error(kind, path) if flow == "news" else body_error(kind, path)
    assert captured["rejected"] == 0
    assert len(captured["diagnostics"]["entries"]) == 1
    assert "error_type" not in captured["diagnostics"]["entries"][0]
    assert "PRIVATE_" not in json.dumps(captured)
    assert "https://private.invalid" not in json.dumps(captured)
    assert "/home/private" not in json.dumps(captured)
    if flow == "news":
        collector = CompanyCollector(tmp_path / "control.db", clock=lambda: 100000.)
        receipt = finish_news_task(collector)
    else:
        collector = journal_case.collector
        job = journal_case.start()
        permit = journal_case.begin(job)
        receipt = call(collector, "finish_task", token=permit["token"], generation=1,
            cleanup_confirmed=True, result=captured["terminal"])["acquisition"]
    row = persist_job(captured, receipt, collector, tmp_path, monkeypatch)
    assert "error_type" not in row["payload"]["extension_diagnostics"]["entries"][0]
    assert "PRIVATE_" not in json.dumps(row)
    assert "/home/private" not in json.dumps(row)
