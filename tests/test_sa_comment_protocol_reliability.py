"""Comment exceptions and dependent skips through the production JS/Python flow."""

import json

import pytest

from src.sa.extension_run_protocol import ProtocolError, derive_run_result
from tests.test_sa_extension_reconciliation_flow import _DETAIL_FLOW_SETUP, _run_background


@pytest.mark.parametrize("content", [False, True])
@pytest.mark.parametrize("name,message,reason", [
    ("TypeError", "detail.body is undefined", "unknown_failure"),
    ("NetworkError", "network failed", "unknown_failure"),
    ("TimeoutError", "operation timeout", "detail_timeout"),
    ("TimeoutError", "the operation expired", "detail_timeout"),
    ("Error", "Timeout waiting for tab load", "navigation_timeout"),
    ("TypeError api_key=sk-PRIVATE", "Bearer sk-PRIVATE", "unknown_failure"),
])
def test_comment_exception_keeps_stage_and_type_without_false_save_failure(content, name, message, reason):
    result = _run_background(_DETAIL_FLOW_SETUP + r"""
      const diagnostics=SAExtensionDiagnostics.createCollector();
      scrollToComments=async()=>{const error=new Error(MESSAGE);error.name=NAME;throw error;};
      sendNativeMessage2=async message=>{
        if(message.action==='save_articles_meta')return {status:'ok',saved:1,
          need_content:CONTENT?[{article_id:'9500135',url:'https://seekingalpha.com/article/9500135-fixture'}]:[],
          need_comments:CONTENT?[]:[{article_id:'9500135',url:'https://seekingalpha.com/article/9500135-fixture'}],
          reconciliation:{status:'ok',enrichment:[]}};
        return {status:'ok',unresolved_symbols:[],review_queue:{total:0}};
      };
      const details=await doDetailFetch(1,[],'quick',diagnostics);
      const run=buildAlphaPicksProtocolResult('quick',{current:{status:'ok'},closed:{status:'ok'},details});
      return {details,run,diagnostics:diagnostics.freeze()};
    """.replace("CONTENT", str(content).lower()).replace("NAME", json.dumps(name)).replace("MESSAGE", json.dumps(message)))
    assert result["details"]["failed"] == 1
    entry, = result["diagnostics"]["entries"]
    assert entry["target_kind"] == "article_comments"
    assert entry["target_ref"] == "9500135"
    assert entry["reason_code"] == reason
    assert entry["stage"] == ("tab_navigation" if reason == "navigation_timeout" else "extension_runtime")
    if name in {"Error", "TypeError", "NetworkError", "TimeoutError"}:
        assert entry["error_type"] == name
        assert result["run"]["phases"]["article_details"]["error_type"] == name
    else:
        assert "error_type" not in entry
    assert "sk-PRIVATE" not in json.dumps(result)
    assert result["run"]["phases"]["article_details"]["reason_code"] == "comment_scan_failed"
    assert result["run"]["phases"]["reconciliation"]["state"] == "complete"


def test_unknown_detail_failure_is_not_assumed_to_be_a_persistence_failure():
    result = _run_background("return buildAlphaPicksProtocolResult('quick',"
        "{current:{status:'ok'},closed:{status:'ok'},details:{failed:1}});")
    assert result["phases"]["article_details"]["reason_code"] == "article_detail_failed"


@pytest.mark.parametrize("throw", [False, True])
def test_comment_persistence_failure_does_not_become_a_scan_failure(throw):
    result = _run_background(_DETAIL_FLOW_SETUP + r"""
      const diagnostics=SAExtensionDiagnostics.createCollector();
      sendNativeMessage2=async message=>{
        if(message.action==='save_articles_meta')return {status:'ok',saved:1,need_content:[],
          need_comments:[{article_id:'9500135',url:'https://seekingalpha.com/article/9500135-fixture'}],
          reconciliation:{status:'ok',enrichment:[]}};
        if(message.action==='save_comments_only') {
          if(THROW)throw new TypeError('invalid native response');
          return {status:'error',error_code:'database_write_failed'};
        }
        return {status:'ok',unresolved_symbols:[],review_queue:{total:0}};
      };
      const details=await doDetailFetch(1,[],'quick',diagnostics);
      return {diagnostics:diagnostics.freeze(),run:buildAlphaPicksProtocolResult('quick',
        {current:{status:'ok'},closed:{status:'ok'},details})};
    """.replace("THROW", str(throw).lower()))
    assert result["run"]["phases"]["article_details"]["reason_code"] == "detail_save_failed"
    assert result["diagnostics"]["entries"][0]["stage"] == ("native_transport" if throw else "local_persistence")


def test_dependent_skips_use_upstream_failed_in_all_operation_contracts():
    runs = _run_background(r"""
      return Object.entries(SAExtensionRunProtocol.OPERATION_CONTRACTS).map(([operation,contract])=>
        SAExtensionRunProtocol.deriveRunResult({schema_version:2,operation,mode:contract.modes[0],
          phases:failedProtocolPhases(operation,contract.phases[0],'unknown_failure'),item_outcomes:[]}));
    """)
    for run in runs:
        phases = list(run["phases"].values())
        assert phases[0] == {"state": "failed", "reason_code": "unknown_failure"}
        assert all(p == {"state": "skipped", "reason_code": "upstream_failed"} for p in phases[1:])
        payload = {key: value for key, value in run.items() if key not in {"job_name", "db_status"}}
        assert derive_run_result(payload) == run
        invalid = {**payload, "phases": {**payload["phases"]}}
        first = next(iter(invalid["phases"]))
        invalid["phases"][first] = {"state": "failed", "reason_code": "upstream_failed"}
        with pytest.raises(ProtocolError):
            derive_run_result(invalid)


def test_explicit_operator_cancellation_remains_cancellation():
    run = _run_background("return attachExtensionRunProtocol('market_news_sync','quick',"
        "{status:'cancelled'}).extension_run;")
    assert all(p == {"state": "skipped", "reason_code": "operator_cancelled"} for p in run["phases"].values())


@pytest.mark.parametrize("version", [1, 2])
@pytest.mark.parametrize("extraction,persistence", [
    ({"state": "complete", "reason_code": None}, {"state": "skipped", "reason_code": "upstream_failed"}),
    ({"state": "skipped", "reason_code": "upstream_failed"}, {"state": "skipped", "reason_code": "upstream_failed"}),
    ({"state": "skipped", "reason_code": "upstream_failed"}, {"state": "failed", "reason_code": "unknown_failure"}),
])
def test_upstream_failed_requires_an_actual_earlier_failure(version, extraction, persistence):
    payload = {"schema_version": version, "operation": "company_financial_capture", "mode": "manual",
        "phases": {"extraction": extraction, "persistence": persistence}, "item_outcomes": []}
    with pytest.raises(ProtocolError):
        derive_run_result(payload)
    result = _run_background("try {SAExtensionRunProtocol.deriveRunResult(" + json.dumps(payload)
        + ");return {accepted:true};} catch(error) {return {accepted:false,code:error.code};}")
    assert result == {"accepted": False, "code": "protocol_invalid"}


@pytest.mark.parametrize("failure,phase_reason,stage", [
    ("scrollToComments", "comment_scan_failed", "extension_runtime"),
    ("save_article_content", "detail_save_failed", "native_transport"),
])
def test_manual_fetch_keeps_comment_and_persistence_exceptions_distinct(failure, phase_reason, stage):
    result = _run_background(_DETAIL_FLOW_SETUP + r"""
      cleanupCollectorTabs=registerCollectorTab=unregisterCollectorTab=safeRemoveTab=async()=>{};
      chrome.tabs.create=async()=>({id:1});
      if(FAILURE==='scrollToComments')scrollToComments=async()=>{throw new TypeError('invalid comment node');};
      sendNativeMessage2=async message=>{
        if(message.action===FAILURE)throw new TypeError('invalid native response');
        return {status:'ok',ok:true,body_saved:true,comment_scan_usable:true};
      };
      const diagnostics=SAExtensionDiagnostics.createCollector();
      const summary=await doManualFetch([{symbol:'TEST',role:'entry',event_anchor_date:'2026-07-15',
        lineage_id:7,url:'https://seekingalpha.com/alpha-picks/articles/9500143-fixture'}],diagnostics);
      return {run:buildAlphaPicksManualProtocolResult(summary),diagnostics:diagnostics.freeze()};
    """.replace("FAILURE", json.dumps(failure)))
    assert result["run"]["phases"]["manual_fetch"]["reason_code"] == phase_reason
    assert result["run"]["phases"]["manual_fetch"]["error_type"] == "TypeError"
    assert result["diagnostics"]["entries"][0]["stage"] == stage


@pytest.mark.parametrize("manual", [False, True])
@pytest.mark.parametrize("persistence_first", [False, True])
def test_mixed_failures_do_not_pair_one_items_reason_with_anothers_error_type(manual, persistence_first):
    result = _run_background(_DETAIL_FLOW_SETUP + r"""
      const diagnostics=SAExtensionDiagnostics.createCollector();
      cleanupCollectorTabs=registerCollectorTab=unregisterCollectorTab=safeRemoveTab=async()=>{};
      chrome.tabs.create=async()=>({id:1});
      let current;
      captureArticle=async(_tab,item)=>{
        current=item.article_id;
        if(current==='9500135'){
          const error=new Error('comment operation expired');error.name='TimeoutError';
          error.article_capture_target='article_comments';error.article_capture_stage='extension_runtime';throw error;
        }
        return {detail:{body_markdown:'body'},comments:[],scroll:{mode:'quick',stop_reason:'stable_bottom'}};
      };
      const ids=PERSISTENCE_FIRST?['9500143','9500135']:['9500135','9500143'];
      const articles=ids.map(id=>({article_id:id,url:'https://seekingalpha.com/alpha-picks/articles/'+id+'-fixture'}));
      sendNativeMessage2=async message=>{
        if(message.action==='save_articles_meta')return {status:'ok',saved:2,need_content:articles,need_comments:[],
          reconciliation:{status:'ok',enrichment:[]}};
        if(message.action==='save_article_content')throw new TypeError('invalid native response');
        return {status:'ok',ok:true,review_queue:{total:0}};
      };
      const summary=MANUAL?await doManualFetch(articles.map(item=>({...item,symbol:'TEST',role:'entry',
        event_anchor_date:'2026-07-15',lineage_id:7})),diagnostics):await doDetailFetch(1,[],'quick',diagnostics);
      const run=MANUAL?buildAlphaPicksManualProtocolResult(summary):buildAlphaPicksProtocolResult('quick',
        {current:{status:'ok'},closed:{status:'ok'},details:summary});
      return {summary,run,diagnostics:diagnostics.freeze()};
    """.replace("MANUAL", str(manual).lower()).replace("PERSISTENCE_FIRST", str(persistence_first).lower()))
    phase = result["run"]["phases"]["manual_fetch" if manual else "article_details"]
    assert result["summary"]["failed"] == 2
    assert phase["reason_code"] == "comment_scan_failed"
    assert "error_type" not in result["summary"]
    assert "error_type" not in phase
    entries = {entry["target_ref"]: entry for entry in result["diagnostics"]["entries"]}
    assert entries["9500135"]["error_type"] == "TimeoutError"
    assert entries["9500135"]["stage"] == "extension_runtime"
    assert entries["9500143"]["error_type"] == "TypeError"
    assert entries["9500143"]["stage"] == "native_transport"
