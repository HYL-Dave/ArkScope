"""Only native-verified formerly working page scopes are parser-circuit evidence."""

from datetime import datetime, timezone
import json

import pytest

from src.sa.company_data import CompanyDataFailure
from src.sa.company_store import save_capture
from tests.test_sa_company_collector import NOW, SCOPE, call, control, module
from tests.test_sa_company_data import capture
from tests.test_sa_company_refresh import WATCHLIST, probe


NATIVE_HISTORY = """
function nativeHistory(scope,status='verified') {
  return {...scope,basis:'native_stored_financial_capture',currency:'USD',status,
    observation_id:status==='verified' ? 'a'.repeat(64) : null,
    last_success_at:status==='verified' ? new Date(clock-86400000).toISOString() : null};
}
function pageFailure(scope,code='sa_company_layout_unrecognized') {
  return {status:'error',error_code:code,failure_category:'page',financial_history:nativeHistory(scope)};
}
"""


@pytest.mark.parametrize("history_status", ["verified", "missing", "unknown"])
@pytest.mark.parametrize("category,code", [
    ("page", "sa_company_layout_unrecognized"),
    ("page", "sa_company_view_unsupported"),
    ("table_value", "sa_company_value_unrecognized"),
    ("table_value", "sa_company_units_unrecognized"),
    ("annual_cadence", "sa_company_annual_periods_unrecognized"),
    ("operational", "sa_company_structure_changed"),
])
def test_circuit_requires_typed_page_failure_and_scoped_native_history(history_status, category, code):
    result = probe(WATCHLIST + NATIVE_HISTORY + """
      members=['QXCC','QXAG','QXCD','QXCE'];
      await api.configure({...saved.companyFinancialRefresh.config,views:['annual']});
      deps.runScope=async scope=>{
        calls.push(scope.ticker);
        return {status:'error',error_code:CODE,failure_category:CATEGORY,
          financial_history:nativeHistory(scope,HISTORY_STATUS)};
      };
      for(let i=0;i<5;i++)await api.run(i ? {scheduled:true} : {force:false});
      return {calls,state:await api.status(),records:saved.companyFinancialRefresh.records};
    """.replace("CODE", json.dumps(code)).replace("CATEGORY", json.dumps(category))
        .replace("HISTORY_STATUS", json.dumps(history_status)))
    pauses = category == "page" and history_status == "verified"
    assert result["calls"] == ["QXCC", "QXAG", "QXCD", "QXCE"][:3 if pauses else 4]
    assert result["state"]["paused_reason"] == ("sa_company_parser_failures" if pauses else None)
    assert result["state"]["first_fill_rejection_count"] == (4 if category == "page" and history_status == "missing" else 0)
    assert all(r["review_required"] is True for r in result["records"].values())


@pytest.mark.parametrize("mutation", [
    {"ticker": "QXCB"}, {"statement": "balance_sheet"}, {"view": "quarterly"},
    {"currency": "EUR"}, {"basis": "browser_local_success"}, {"observation_id": None},
    {"last_success_at": "2999-01-01T00:00:00Z"},
])
def test_mismatched_or_unverified_history_cannot_fill_parser_circuit(mutation):
    result = probe(WATCHLIST + NATIVE_HISTORY + """
      members=['QXCC','QXAG','QXCD','QXCE'];
      await api.configure({...saved.companyFinancialRefresh.config,views:['annual']});
      deps.runScope=async scope=>{
        calls.push(scope.ticker);
        return {...pageFailure(scope),financial_history:{...nativeHistory(scope),...MUTATION},previously_successful:true};
      };
      for(let i=0;i<5;i++)await api.run(i ? {scheduled:true} : {force:false});
      return {calls,state:await api.status()};
    """.replace("MUTATION", json.dumps(mutation)))
    assert result["calls"] == ["QXCC", "QXAG", "QXCD", "QXCE"]
    assert result["state"]["paused_reason"] is None


@pytest.mark.parametrize("flag", ["absent", False])
def test_resume_keeps_legacy_missing_or_false_review_flag_order_deadline_and_intent(flag):
    result = probe(WATCHLIST + NATIVE_HISTORY + """
      members=['QXCE','QXCF','QXCA'];
      await api.configure({...saved.companyFinancialRefresh.config,views:['annual']});
      const s=saved.companyFinancialRefresh;
      s.paused_reason='sa_company_parser_failures';
      s.parser_pause={statement:'cash_flow_statement',view:'quarterly',tickers:['QXCA','QQQ','SPY']};
      s.pending_scopes=['QXCF/income_statement/annual','QXCE/income_statement/annual','QXCA/income_statement/annual'];
      s.pending_requested_at=new Date(clock-60000).toISOString();s.pending_force=false;
      s.records={};
      for(const ticker of members) s.records[ticker+'/income_statement/annual']={
        last_error:'sa_company_view_unsupported',last_success_at:null,
        retry_after:new Date(clock+60000).toISOString(),failures:1};
      if(FLAG!=='absent')for(const r of Object.values(s.records))r.review_required=FLAG;
      s.records['QXCA/income_statement/annual'].review_required=true;
      const before=structuredClone(s);
      await api.resumeParser();
      const after=structuredClone(saved.companyFinancialRefresh);
      await api.run({scheduled:true});const early=calls.slice();
      clock+=60000;
      deps.runScope=async scope=>{calls.push(scope.ticker);return pageFailure(scope);};
      await SACompanyRefresh.create(deps).run({scheduled:true});
      return {before,after,early,calls,state:await api.status()};
    """.replace("FLAG", json.dumps(flag)))
    assert result["after"]["pending_scopes"] == ["QXCF/income_statement/annual", "QXCE/income_statement/annual"]
    assert result["after"]["records"] == result["before"]["records"]
    for key in ("intent_revision", "pending_requested_at", "pending_force", "config"):
        assert result["after"].get(key) == result["before"].get(key)
    assert result["early"] == []
    assert result["calls"] == ["QXCF"]
    record = next(r for r in result["state"]["scopes"] if r["ticker"] == "QXCF")
    assert record["review_required"] is True and record["failure_category"] == "page"
    assert result["state"]["pending_count"] == 1


def test_scope_success_caches_db_receipt_diagnostics_outside_observation_body():
    result = probe(WATCHLIST + """
      const receipt={currency:'USD',observation_id:'b'.repeat(64),previous_observation_id:'a'.repeat(64),
        diagnostics_summary_only:true,diagnostic_read:{tool:'get_sa_company_data',arguments:{observation_id:'b'.repeat(64)}},
        structural_changes:{basis:'capture_baseline',baseline_status:'available',changed:true,
          added_rows:[{section:'Financials',label:'New row',occurrence:1}],removed_rows:[],rows_reordered:false,
          reordered_rows:[],column_kinds:{added:{},removed:{}},unit_change:null},
        period_qualification:{basis:'source_display_labels_only',columns:[],unconfirmed_display_gaps:[]}};
      await api.noteSuccess({ticker:'AMD',statement:'income_statement',view:'annual'},receipt);
      return saved.companyFinancialRefresh.records['AMD/income_statement/annual'];
    """)
    assert result["previous_observation_id"] == "a" * 64
    assert result["structural_changes"]["changed"] is True
    assert result["period_qualification"]["basis"] == "source_display_labels_only"
    assert result["diagnostics_summary_only"] is True
    assert result["diagnostic_read"]["arguments"]["observation_id"] == "b" * 64


def test_legacy_untyped_parser_streak_cannot_fill_new_verified_page_circuit():
    result = probe(WATCHLIST + NATIVE_HISTORY + """
      members=['QXCE','QXCF'];
      await api.configure({...saved.companyFinancialRefresh.config,views:['annual']});
      saved.companyFinancialRefresh.parser_failures={'income_statement/annual':['QXCA','QQQ','SPY']};
      deps.runScope=async scope=>{calls.push(scope.ticker);return pageFailure(scope);};
      await api.run({force:false});
      return {status:await api.status(),failures:saved.companyFinancialRefresh.parser_failures};
    """)
    assert result["status"]["paused_reason"] is None
    assert result["failures"] == {"income_statement/annual": ["QXCE"]}


@pytest.mark.parametrize("permit_status", ["verified", "missing", "absent"])
def test_acquisition_client_exposes_only_history_bound_to_native_permit(permit_status):
    from tests.test_sa_extension_popup import _run_background_probe
    from tests.sa_acquisition_helpers import AUTHORITY

    result = _run_background_probe(AUTHORITY + """
      const scope={ticker:'AMD',statement:'income_statement',view:'annual'};
      const fake={...scope,basis:'native_stored_financial_capture',currency:'USD',status:'verified',
        observation_id:'f'.repeat(64),last_success_at:'2026-09-01T00:00:00Z'};
      let exposed;
      authorityReply=async operation=>operation==='begin_task' ? {
        status:'ok',token:'a'.repeat(32),task_id:'b'.repeat(32),generation:1,
        financial_history:PERMIT_STATUS==='absent' ? undefined : {...fake,status:PERMIT_STATUS,
          observation_id:PERMIT_STATUS==='verified' ? 'a'.repeat(64) : null,
          last_success_at:PERMIT_STATUS==='verified' ? fake.last_success_at : null}} : null;
      await saAcquisition.runTask({operation:'company_financial_capture',mode:'manual',scope,financial_history:fake},async task=>{
        exposed=task.financialCaptureHistory();
        return {status:'error',error_code:'sa_company_dom_not_ready'};
      });
      return exposed;
    """.replace("PERMIT_STATUS", json.dumps(permit_status)))
    assert result["status"] == ("unknown" if permit_status == "absent" else permit_status)
    assert result["observation_id"] == ("a" * 64 if permit_status == "verified" else None)


@pytest.mark.parametrize("prior", ["same_scope", "other_ticker", "other_statement", "other_view", "other_currency", "research", "none", "future", "unreadable"])
def test_native_admission_binds_history_from_database_not_request_flags(control, monkeypatch, tmp_path, prior):
    from tests.test_sa_company_research import research_capture

    obj, clock = control
    db = tmp_path / "sa.db"
    monkeypatch.setenv("ARKSCOPE_SA_DB", str(db))
    if prior not in {"none", "unreadable"}:
        payload = research_capture("valuation") if prior == "research" else capture()
        payload["captured_at"] = datetime.fromtimestamp(NOW + (60 if prior == "future" else -9*86400), timezone.utc).isoformat()
        if prior == "other_ticker":
            payload = capture(ticker="QXCB") | {"captured_at": payload["captured_at"]}
        if prior == "other_statement":
            payload = capture("balance-sheet") | {"captured_at": payload["captured_at"]}
        if prior == "other_view":
            payload["controls"]["period"] = "Quarterly"
            payload["headers"].pop(2)
            for row in payload["rows"][1:]:
                row["values"].pop(1)
        if prior == "other_currency":
            payload["controls"]["currency"] = "Euro (EUR)"
            payload["unit_note"] = "In Millions of Euro (EUR) except per share items"
        receipt = save_capture(payload, db_path=db)
    if prior == "unreadable":
        def unavailable(*args, **kwargs):
            raise CompanyDataFailure("sa_company_store_unavailable")
        monkeypatch.setattr(module().company_store, "read_capture", unavailable)
    call(obj, "select")
    permit = call(obj, "begin", scope=SCOPE, interval_days=7, force=True,
                  previously_successful=True, financial_history={"status": "verified", "observation_id": "f"*64})
    assert permit["status"] == "ok"
    history = permit["financial_history"]
    assert {k: history[k] for k in SCOPE} == SCOPE
    assert history["basis"] == "native_stored_financial_capture" and history["currency"] == "USD"
    expected = "verified" if prior == "same_scope" else "unknown" if prior in {"future", "unreadable"} else "missing"
    assert history["status"] == expected
    assert history["observation_id"] == (receipt["observation_id"] if expected == "verified" else None)
    assert permit["active"]["financial_history"] == history


@pytest.mark.parametrize("phase,category,code", [
    ("extraction", "page", "sa_company_layout_unrecognized"),
    ("persistence", "table_value", "sa_company_value_unrecognized"),
    ("persistence", "annual_cadence", "sa_company_annual_periods_unrecognized"),
    ("persistence", "operational", "sa_company_store_unavailable"),
])
def test_failure_evidence_survives_content_native_and_refresh_boundaries(phase, category, code):
    from tests.test_sa_extension_popup import _run_background_probe
    from tests.sa_acquisition_helpers import ADMITTED_TASK

    result = _run_background_probe(ADMITTED_TASK + """
      const scope={ticker:'AMD',statement:'income_statement',view:'annual'};
      const history={...scope,basis:'native_stored_financial_capture',currency:'USD',status:'verified',
        observation_id:'a'.repeat(64),last_success_at:'2026-09-01T00:00:00Z'};
      saAcquisitionTask.financialCaptureHistory=()=>history;
      chrome.tabs.get=async()=>({url:PAYLOAD.source_url});
      chrome.scripting.executeScript=async request=>request.files
        ? [{result:PHASE==='extraction' ? {status:'error',error_code:CODE} : {status:'ok',capture:PAYLOAD}}]
        : [{result:null}];
      sendNativeMessage2=async request=>request.action==='get_company_capture_admission'
        ? {status:'ok',dataset:'financials'} : {status:'error',error_code:CODE,failure_category:CATEGORY};
      const result=await captureCompanyData({id:5,url:PAYLOAD.source_url},null,scope);
      return {result,stored:(await chrome.storage.local.get('lastCompanyCapture')).lastCompanyCapture};
    """.replace("PAYLOAD", json.dumps(capture())).replace("PHASE", json.dumps(phase))
        .replace("CODE", json.dumps(code)).replace("CATEGORY", json.dumps(category)))
    assert result["result"]["failure_category"] == category
    assert result["result"]["financial_history"]["status"] == "verified"
    assert result["stored"]["financial_history"]["ticker"] == "AMD"


def test_failed_success_receipt_cache_does_not_undo_native_save_or_create_failure():
    from tests.test_sa_extension_popup import _run_background_probe
    from tests.sa_acquisition_helpers import ADMITTED_TASK

    result = _run_background_probe(ADMITTED_TASK + """
      chrome.tabs.get=async()=>({url:PAYLOAD.source_url});
      chrome.scripting.executeScript=async request=>request.files
        ? [{result:{status:'ok',capture:PAYLOAD}}] : [{result:null}];
      sendNativeMessage2=async request=>request.action==='get_company_capture_admission' ? {status:'ok',dataset:'financials'}
        : {status:'ok',observation_id:'b'.repeat(64),ticker:'AMD',statement:'income_statement',view:'annual',currency:'USD',
          coverage:{scope:'displayed_table'},deduplicated:false};
      chrome.storage.local.set=async()=>{throw new Error('receipt cache unavailable');};
      const diagnostics=SAExtensionDiagnostics.createCollector();
      return {result:await captureCompanyData({id:5,url:PAYLOAD.source_url},diagnostics,
        {ticker:'AMD',statement:'income_statement',view:'annual'}),diagnostics:diagnostics.freeze()};
    """.replace("PAYLOAD", json.dumps(capture())))
    assert result["result"]["status"] == "ok"
    assert result["result"]["schedule_warning"] == "sa_company_receipt_cache_unavailable"
    assert result["result"]["observation_id"] == "b" * 64
    assert result["diagnostics"]["entries"] == []


def test_financial_scope_receipt_cache_failure_is_visible_without_backoff_or_false_failure():
    result = probe(WATCHLIST + """
      const originalSet=deps.storage.set;
      deps.runScope=async scope=>{
        calls.push(scope.ticker);
        deps.storage.set=async()=>{throw new Error('cache unavailable');};
        return {status:'ok',currency:'USD',observation_id:'b'.repeat(64)};
      };
      const status=await api.run({force:false});
      deps.storage.set=originalSet;
      return {status,records:saved.companyFinancialRefresh.records,calls};
    """)
    assert result["status"]["receipt_warning"] == "sa_company_receipt_cache_unavailable"
    assert result["calls"] == ["AMD"]
    assert result["records"]["AMD/income_statement/annual"].get("failures", 0) == 0


@pytest.mark.parametrize("persistent", [False, True])
def test_confirmed_receipt_reconciles_after_cache_recovers_without_false_six_hour_wait(persistent):
    result = probe(WATCHLIST + """
      members=['AMD'];
      await api.configure({...saved.companyFinancialRefresh.config,views:['annual']});
      const originalSet=deps.storage.set;let unavailable=true;
      deps.runScope=async scope=>{
        calls.push(scope.ticker);
        deps.storage.set=async values=>{
          if(unavailable){if(!PERSISTENT)unavailable=false;throw new Error('cache unavailable');}
          return originalSet(values);
        };
        return {status:'ok',currency:'USD',observation_id:'b'.repeat(64)};
      };
      const first=await api.run({force:false});
      unavailable=false;clock+=60000;
      const recovered=await api.status();
      await api.run({scheduled:true});
      const persisted=structuredClone(saved.companyFinancialRefresh);
      const reloaded=await SACompanyRefresh.create(deps).status();
      return {first,recovered,persisted,reloaded,calls};
    """.replace("PERSISTENT", json.dumps(persistent)))
    scope = result["recovered"]["scopes"][0]
    assert scope["last_error"] is None
    assert scope["retry_after"] is None
    assert scope["observation_id"] == "b" * 64
    assert scope["last_attempt_at"] == result["first"]["scopes"][0]["last_attempt_at"]
    assert result["persisted"]["pending_scopes"] == []
    assert result["reloaded"]["scopes"][0]["observation_id"] == "b" * 64
    assert result["calls"] == ["AMD"]


def test_post_success_queue_cleanup_cache_failure_keeps_confirmed_save_visible():
    result = probe(WATCHLIST + """
      const originalSet=deps.storage.set;
      deps.runScope=async scope=>{
        calls.push(scope.ticker);let writes=0;
        deps.storage.set=async values=>{
          if(++writes>1)throw new Error('queue cleanup cache unavailable');
          return originalSet(values);
        };
        return {status:'ok',currency:'USD',observation_id:'b'.repeat(64)};
      };
      const status=await api.run({force:false});deps.storage.set=originalSet;
      return {status,records:saved.companyFinancialRefresh.records,calls};
    """)
    assert result["status"]["receipt_warning"] == "sa_company_receipt_cache_unavailable"
    assert result["records"]["AMD/income_statement/annual"]["observation_id"] == "b" * 64
    assert result["records"]["AMD/income_statement/annual"]["last_error"] is None


@pytest.mark.parametrize("currency", ["EUR", None])
def test_receipt_reconciliation_does_not_waive_existing_usd_success_gate(currency):
    result = probe(WATCHLIST + """
      members=['AMD'];
      await api.configure({...saved.companyFinancialRefresh.config,views:['annual']});
      deps.runScope=async()=>({status:'ok',currency:CURRENCY,observation_id:'b'.repeat(64)});
      await api.run({force:false});
      return (await api.status()).scopes[0];
    """.replace("CURRENCY", json.dumps(currency)))
    assert not result.get("last_success_at")


def test_native_reuse_receipt_preserves_db_derived_structure_diagnostics(control, monkeypatch, tmp_path):
    from src.sa.company_store import read_capture

    obj, clock = control
    db = tmp_path / "sa.db"
    monkeypatch.setenv("ARKSCOPE_SA_DB", str(db))
    payload = capture()
    payload["captured_at"] = datetime.fromtimestamp(NOW-60, timezone.utc).isoformat()
    save_capture(payload, db_path=db)
    payload["captured_at"] = datetime.fromtimestamp(NOW-30, timezone.utc).isoformat()
    payload["rows"][3]["label"] = "New EPS concept"
    receipt = save_capture(payload, db_path=db)
    call(obj, "select")
    reused = call(obj, "begin", scope=SCOPE, interval_days=7, force=False)
    assert reused["status"] == "reused" and reused["observation_id"] == receipt["observation_id"]
    stored = read_capture("AMD", "income_statement", "annual", "USD", db_path=db)
    for key in ("previous_observation_id", "structural_changes", "period_qualification"):
        assert reused[key] == stored[key]


def test_popup_shows_first_fill_rejections_and_inspectable_source_delta():
    from tests.test_sa_acquisition_popup import run, state

    snapshot = state()
    snapshot["first_fill_rejection_count"] = 6
    snapshot["receipt_warning"] = "sa_company_receipt_cache_unavailable"
    snapshot["scopes"] = [{"ticker": "AMD", "statement": "income_statement", "view": "annual",
        "last_success_at": "2026-10-02T00:00:00Z", "previous_observation_id": "a" * 64,
        "structural_changes": {"basis": "capture_baseline", "changed": True,
            "added_rows": [{"section": "Financials", "label": "<script>not markup</script>", "occurrence": 1}],
            "removed_rows": [], "column_kinds": {"added": {}, "removed": {}}, "rows_reordered": False,
            "unit_change": None}}]
    result = run(companyRefresh=snapshot)
    text = result["companyRefreshStatus"]
    assert "First-fill page rejections: 6" in text
    assert "Source structure changed" in text
    assert "<script>not markup</script>" in text
    assert "capture_baseline" in text and "sa_company_receipt_cache_unavailable" in text


def test_popup_marks_native_summary_and_preserves_pinned_diagnostic_read():
    from tests.test_sa_acquisition_popup import run, state

    snapshot = state()
    snapshot["scopes"] = [{"ticker": "AMD", "statement": "income_statement", "view": "annual",
        "diagnostics_summary_only": True,
        "diagnostic_read": {"tool": "get_sa_company_data", "arguments": {"observation_id": "b" * 64}},
        "structural_changes": {"changed": True, "added_rows": [], "removed_rows": [],
                               "pagination": {"total_added_rows": 3000, "total_removed_rows": 3000}}}]
    text = run(companyRefresh=snapshot)["companyRefreshStatus"]
    assert "Summary only" in text
    assert "total_added_rows" in text and "3000" in text
    assert "get_sa_company_data" in text and "b" * 64 in text
