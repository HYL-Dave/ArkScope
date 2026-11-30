"""A rejected table is not evidence that every financial page is broken."""

import json
from datetime import datetime, timezone

import pytest

from tests.test_sa_company_refresh import WATCHLIST, probe
from tests.test_sa_financial_parser_evidence import NATIVE_HISTORY


@pytest.mark.parametrize("code", ["layout_unrecognized", "structure_changed", "identity_mismatch", "units_unrecognized", "value_unrecognized", "view_unsupported"])
def test_one_parser_failure_preserves_error_and_continues_other_ticker_after_restart(code):
    result = probe(WATCHLIST + """
      await api.configure({...saved.companyFinancialRefresh.config,views:['annual']});
      deps.runScope = async scope => {
        calls.push(scope.ticker);
        return scope.ticker === 'AMD' ? {status:'error',error_code:CODE}
          : {status:'ok',currency:'USD',observation_id:'b'.repeat(64)};
      };
      await api.run({force:false});
      await SACompanyRefresh.create(deps).run({scheduled:true});
      return {calls,status:await api.status(),records:saved.companyFinancialRefresh.records};
    """.replace("CODE", json.dumps("sa_company_" + code)))
    assert result["calls"] == ["AMD", "AAPL"]
    assert result["status"]["paused_reason"] is None
    assert result["status"]["pending_count"] == 0
    assert result["records"]["AMD/income_statement/annual"]["last_error"] == "sa_company_" + code
    assert result["records"]["AMD/income_statement/annual"]["review_required"] is True
    assert not result["records"]["AMD/income_statement/annual"].get("observation_id")
    assert result["records"]["AAPL/income_statement/annual"]["observation_id"] == "b" * 64


@pytest.mark.parametrize("statement", ["income-statement", "balance-sheet", "cash-flow-statement"])
def test_three_native_annual_column_errors_are_review_isolated_without_circuit_pause(tmp_path, monkeypatch, statement):
    from src.sa_native_host import handle_message
    from tests.test_sa_company_data import capture

    db = tmp_path / "sa.db"
    monkeypatch.setenv("ARKSCOPE_SA_DB", str(db))
    failures = {}
    # Synthetic rejection inputs, not captured provider or bank fixtures.
    for ticker, month in (("QXCC", "Sep"), ("QXAG", "Jun"), ("QXCD", "Mar")):
        payload = capture(statement, ticker=ticker)
        payload["headers"][4] = {"id": month.lower() + "-2025-column-header", "label": month + " 2025"}
        failures[ticker] = handle_message({"action": "save_company_data", "capture": payload})
    assert not db.exists()
    result = probe(WATCHLIST + """
      members=['QXCC','QXAG','QXCD','AMD'];
      const failures=FAILURES;
      await api.configure({...saved.companyFinancialRefresh.config,enabled:true,statements:[STATEMENT]});
      deps.runScope=async scope=>{
        calls.push(scope.ticker+'/'+scope.view);
        return scope.view==='annual' && failures[scope.ticker] ? failures[scope.ticker]
          : {status:'ok',currency:'USD',observation_id:'b'.repeat(64)};
      };
      await api.run({force:false});
      for(let i=0;i<5;i++)await SACompanyRefresh.create(deps).run({scheduled:true});
      const rejected=await api.status(), parserFailures=structuredClone(saved.companyFinancialRefresh.parser_failures || {});
      for(let i=0;i<2;i++)await SACompanyRefresh.create(deps).run({scheduled:true});
      const swept=await api.status();
      clock+=8*86400000;
      for(let i=0;i<6;i++)await SACompanyRefresh.create(deps).run({scheduled:true});
      return {calls,rejected,parserFailures,swept,status:await api.status(),preview:await api.preview()};
    """.replace("FAILURES", json.dumps(failures)).replace("STATEMENT", json.dumps(statement.replace("-", "_"))))
    assert result["rejected"]["paused_reason"] is None
    assert result["rejected"]["parser_pause"] is None
    assert result["parserFailures"] == {}
    assert result["rejected"]["pending_count"] == 2
    assert result["swept"]["pending_count"] == 0
    assert result["status"]["paused_reason"] is None
    assert result["calls"][:8] == [ticker + "/" + view for ticker in ("QXCC", "QXAG", "QXCD", "AMD")
                                    for view in ("annual", "quarterly")]
    assert result["calls"][8:] == ["QXCC/quarterly", "QXAG/quarterly", "QXCD/quarterly", "AMD/annual", "AMD/quarterly"]
    for scope in result["status"]["scopes"]:
        if scope["ticker"] in failures and scope["view"] == "annual":
            assert scope["last_error"] == "sa_company_annual_periods_unrecognized"
            assert scope["review_required"] is True and scope["due"] is False
            assert scope["last_success_at"] is None and not scope.get("observation_id")
        else:
            assert scope["last_error"] is None and scope["observation_id"] == "b" * 64
    assert result["preview"]["counts"]["blocked"] == 3
    assert result["preview"]["counts"]["reusable"] == 5


@pytest.mark.parametrize("controls", [{"view": "YoY Growth"}, {"period": "Monthly"}])
def test_three_native_view_control_mismatches_still_pause_the_parser_circuit(tmp_path, monkeypatch, controls):
    from src.sa_native_host import handle_message
    from tests.test_sa_company_data import capture

    db = tmp_path / "sa.db"
    monkeypatch.setenv("ARKSCOPE_SA_DB", str(db))
    failures = {}
    for ticker in ("QXCC", "QXAG", "QXCD"):
        payload = capture(ticker=ticker)
        payload["controls"].update(controls)
        failures[ticker] = handle_message({"action": "save_company_data", "capture": payload})
    assert not db.exists()
    result = probe(WATCHLIST + NATIVE_HISTORY + """
      members=['QXCC','QXAG','QXCD','AMD'];
      const failures=FAILURES;
      await api.configure({...saved.companyFinancialRefresh.config,views:['annual']});
      deps.runScope=async scope=>{
        calls.push(scope.ticker);
        return failures[scope.ticker] ? {...failures[scope.ticker],financial_history:nativeHistory(scope)}
          : {status:'ok',currency:'USD',observation_id:'b'.repeat(64)};
      };
      await api.run({force:false});
      for(let i=0;i<4;i++)await SACompanyRefresh.create(deps).run({scheduled:true});
      return {calls,status:await api.status()};
    """.replace("FAILURES", json.dumps(failures)))
    assert result["calls"] == ["QXCC", "QXAG", "QXCD"]
    assert result["status"]["paused_reason"] == "sa_company_parser_failures"
    assert result["status"]["parser_pause"] == {"statement": "income_statement", "view": "annual",
                                              "tickers": ["QXCC", "QXAG", "QXCD"]}
    assert result["status"]["pending_count"] == 1
    for scope in result["status"]["scopes"][:3]:
        assert scope["last_error"] == "sa_company_view_unsupported"
        assert scope["review_required"] is True


def test_manual_first_fill_keeps_transient_failure_for_automatic_retry_after_other_scopes_finish():
    result = probe(WATCHLIST + """
      await api.configure({...saved.companyFinancialRefresh.config,views:['annual']});
      deps.runScope=async scope=>{
        calls.push(scope.ticker);
        return scope.ticker==='AMD' ? {status:'error',error_code:'sa_company_dom_not_ready'}
          : {status:'ok',currency:'USD',observation_id:'b'.repeat(64)};
      };
      await api.run({force:false});
      const failed=await api.status();
      await SACompanyRefresh.create(deps).run({scheduled:true});
      const swept=await api.status(), wake=alarms.at(-1).when;
      await SACompanyRefresh.create(deps).run({scheduled:true});
      const beforeRetry=calls.slice();
      clock=Date.parse(saved.companyFinancialRefresh.records['AMD/income_statement/annual'].retry_after);
      deps.runScope=async scope=>{calls.push(scope.ticker);return {status:'ok',currency:'USD',observation_id:'c'.repeat(64)};};
      await SACompanyRefresh.create(deps).run({scheduled:true});
      return {failed,swept,wake,beforeRetry,calls,status:await api.status()};
    """)
    assert result["failed"]["pending_count"] == 2
    assert result["swept"]["pending_count"] == 1
    assert result["swept"]["config"]["enabled"] is False
    assert result["wake"] == datetime(2026, 9, 22, 6, tzinfo=timezone.utc).timestamp() * 1000
    assert result["beforeRetry"] == ["AMD", "AAPL"]
    assert result["calls"] == ["AMD", "AAPL", "AMD"]
    assert result["status"]["pending_count"] == 0
    assert result["status"]["scopes"][0]["last_error"] is None
    assert result["status"]["scopes"][1]["observation_id"] == "b" * 64


def test_cancel_first_fill_also_cancels_a_failed_scope_waiting_for_retry():
    result = probe(WATCHLIST + """
      members=['AMD'];
      await api.configure({...saved.companyFinancialRefresh.config,views:['annual']});
      deps.runScope=async scope=>{calls.push(scope.ticker);return {status:'error',error_code:'sa_company_dom_not_ready'};};
      await api.run({force:false});
      const failed=await api.status();
      await api.cancelQueue();
      clock+=8*86400000;
      await SACompanyRefresh.create(deps).run({scheduled:true});
      return {failed,calls,status:await api.status()};
    """)
    assert result["failed"]["pending_count"] == 1
    assert result["calls"] == ["AMD"]
    assert result["status"]["pending_count"] == 0


def test_expired_retry_cannot_precede_unattempted_first_fill_after_browser_restart():
    result = probe(WATCHLIST + """
      await api.configure({...saved.companyFinancialRefresh.config,views:['annual']});
      deps.runScope=async scope=>{
        calls.push(scope.ticker);
        return {status:'error',error_code:'sa_company_dom_not_ready'};
      };
      await api.run({force:false});
      clock+=7*3600000;
      await SACompanyRefresh.create(deps).run({scheduled:true});
      return {calls,status:await api.status()};
    """)
    assert result["calls"] == ["AMD", "AAPL"]
    assert result["status"]["pending_count"] == 2


@pytest.mark.parametrize("code", ["sa_company_budget_exceeded", "sa_company_capture_too_large",
                                   "sa_company_scope_mismatch", "sa_company_receipt_invalid",
                                   "data_source_not_selected"])
def test_nontransient_failure_requires_operator_review_not_automatic_retry(code):
    result = probe(WATCHLIST + """
      await api.configure({...saved.companyFinancialRefresh.config,views:['annual']});
      deps.runScope=async scope=>{
        calls.push(scope.ticker);
        return scope.ticker==='AMD' ? {status:'error',error_code:CODE}
          : {status:'ok',currency:'USD',observation_id:'b'.repeat(64)};
      };
      await api.run({force:false});
      await api.run({scheduled:true});
      clock+=8*86400000;
      await SACompanyRefresh.create(deps).run({scheduled:true});
      return {calls,status:await api.status(),records:saved.companyFinancialRefresh.records};
    """.replace("CODE", json.dumps(code)))
    assert result["calls"] == ["AMD", "AAPL"]
    assert result["status"]["pending_count"] == 0
    assert result["status"]["config"]["enabled"] is False
    assert result["records"]["AMD/income_statement/annual"]["last_error"] == code
    assert result["records"]["AMD/income_statement/annual"]["review_required"] is True
    assert result["records"]["AAPL/income_statement/annual"]["observation_id"] == "b" * 64


@pytest.mark.parametrize("first_error", ["sa_company_budget_exceeded", "sa_company_layout_unrecognized"])
def test_explicit_retry_reclassifies_reviewed_scope_and_keeps_transient_backoff(first_error):
    result = probe(WATCHLIST + """
      members=['AMD'];
      await api.configure({...saved.companyFinancialRefresh.config,views:['annual']});
      const outcomes=[{status:'error',error_code:FIRST_ERROR},
        {status:'error',error_code:'sa_company_dom_not_ready'},
        {status:'ok',currency:'USD',observation_id:'c'.repeat(64)}];
      deps.runScope=async scope=>{calls.push(scope.ticker);return outcomes.shift();};
      await api.run({force:false});
      const rejected=await api.status();
      clock=Date.parse(saved.companyFinancialRefresh.records['AMD/income_statement/annual'].retry_after);
      await SACompanyRefresh.create(deps).run({scheduled:true});
      const beforeManual=calls.slice();
      await api.run({force:false});
      const retrying=await api.status(), wake=alarms.at(-1).when;
      await SACompanyRefresh.create(deps).run({scheduled:true});
      const beforeBackoff=calls.slice();
      clock=Date.parse(saved.companyFinancialRefresh.records['AMD/income_statement/annual'].retry_after);
      await SACompanyRefresh.create(deps).run({scheduled:true});
      return {rejected,beforeManual,retrying,wake,beforeBackoff,calls,status:await api.status()};
    """.replace("FIRST_ERROR", json.dumps(first_error)))
    assert result["rejected"]["pending_count"] == 0
    assert result["rejected"]["scopes"][0]["review_required"] is True
    assert result["beforeManual"] == ["AMD"]
    assert result["retrying"]["config"]["enabled"] is False
    assert result["retrying"]["pending_count"] == 1
    assert result["retrying"]["scopes"][0]["review_required"] is False
    assert result["retrying"]["scopes"][0]["last_error"] == "sa_company_dom_not_ready"
    assert result["wake"] == datetime(2026, 9, 22, 18, tzinfo=timezone.utc).timestamp() * 1000
    assert result["beforeBackoff"] == ["AMD", "AMD"]
    assert result["calls"] == ["AMD", "AMD", "AMD"]
    assert result["status"]["pending_count"] == 0
    assert result["status"]["scopes"][0]["last_error"] is None
    assert result["status"]["scopes"][0]["observation_id"] == "c" * 64


@pytest.mark.parametrize("threshold,attempted", [(0, 4), (2, 2), (3, 3)])
def test_distinct_ticker_threshold_is_configurable_and_durable(threshold, attempted):
    result = probe(WATCHLIST + NATIVE_HISTORY + """
      members=['AMD','AAPL','MSFT','QXCA'];
      deps.control=async()=>({status:'ok',is_owner:true,financial_settings:{values:{parser_failure_ticker_threshold:THRESHOLD},error_code:null}});
      await api.configure({...saved.companyFinancialRefresh.config,views:['annual']});
      deps.runScope=async scope=>{calls.push(scope.ticker);return pageFailure(scope);};
      await api.run({force:false});
      for(let i=0;i<4;i++)await SACompanyRefresh.create(deps).run({scheduled:true});
      return {calls,status:await api.status()};
    """.replace("THRESHOLD", str(threshold)))
    assert result["calls"] == ["AMD", "AAPL", "MSFT", "QXCA"][:attempted]
    assert result["status"]["paused_reason"] == ("sa_company_parser_failures" if threshold else None)


def test_success_resets_only_its_own_statement_and_period_streak():
    result = probe(WATCHLIST + NATIVE_HISTORY + """
      members=['AMD','AAPL','MSFT','QXCA'];
      deps.runScope=async scope=>{
        calls.push(scope.ticker+'/'+scope.view);
        return scope.view === 'annual' ? pageFailure(scope)
          : {status:'ok',currency:'USD',observation_id:'b'.repeat(64)};
      };
      await api.run({force:false});
      for(let i=0;i<8;i++)await SACompanyRefresh.create(deps).run({scheduled:true});
      return {calls,status:await api.status()};
    """)
    assert result["calls"] == ["AMD/annual", "AMD/quarterly", "AAPL/annual", "AAPL/quarterly", "MSFT/annual"]
    assert result["status"]["paused_reason"] == "sa_company_parser_failures"


def test_same_kind_success_breaks_failure_streak():
    result = probe(WATCHLIST + NATIVE_HISTORY + """
      members=['AMD','AAPL','MSFT','QXCA'];
      await api.configure({...saved.companyFinancialRefresh.config,views:['annual']});
      deps.runScope=async scope=>{
        calls.push(scope.ticker);
        return scope.ticker === 'AAPL' ? {status:'ok',currency:'USD',observation_id:'b'.repeat(64)}
          : pageFailure(scope);
      };
      await api.run({force:false});
      for(let i=0;i<4;i++)await SACompanyRefresh.create(deps).run({scheduled:true});
      return {calls,status:await api.status()};
    """)
    assert result["calls"] == ["AMD", "AAPL", "MSFT", "QXCA"]
    assert result["status"]["paused_reason"] is None


def test_repeating_one_ticker_never_counts_as_multiple_tickers():
    result = probe(WATCHLIST + NATIVE_HISTORY + """
      members=['AMD'];
      await api.configure({...saved.companyFinancialRefresh.config,views:['annual']});
      deps.runScope=async scope=>{calls.push(scope.ticker);return pageFailure(scope);};
      for(let i=0;i<4;i++){
        await SACompanyRefresh.create(deps).run({force:false});
        clock+=7*86400000;
      }
      return {calls,status:await api.status()};
    """)
    assert result["calls"] == ["AMD"] * 4
    assert result["status"]["paused_reason"] is None


def test_parser_failures_are_not_silently_retried_by_maintenance():
    result = probe(WATCHLIST + """
      members=['AMD'];
      await api.configure({...saved.companyFinancialRefresh.config,views:['annual'],enabled:true});
      deps.runScope=async scope=>{calls.push(scope.ticker);return {status:'error',error_code:'sa_company_layout_unrecognized'};};
      await api.run({scheduled:true});
      clock+=8*86400000;
      await SACompanyRefresh.create(deps).run({scheduled:true});
      return {calls,status:await api.status(),preview:await api.preview()};
    """)
    assert result["calls"] == ["AMD"]
    assert result["status"]["paused_reason"] is None
    assert result["preview"]["counts"]["blocked"] == 1


def test_restart_after_parser_failure_write_does_not_requeue_failed_scope():
    result = probe(WATCHLIST + """
      await api.configure({...saved.companyFinancialRefresh.config,views:['annual']});
      let failed;
      const failureSaved=new Promise(resolve=>{failed=resolve;});
      deps.runScope=async(scope,_mode,_admitted,observeFailure)=>{
        calls.push(scope.ticker);
        await observeFailure('sa_company_layout_unrecognized');
        failed();
        await new Promise(()=>{});
      };
      api.run({force:false});
      await failureSaved;
      const checkpoint=structuredClone(saved.companyFinancialRefresh);
      clock+=7*3600000;
      deps.runScope=async scope=>{calls.push(scope.ticker);return {status:'ok',currency:'USD',observation_id:'b'.repeat(64)};};
      const restarted=SACompanyRefresh.create(deps);
      await restarted.run({scheduled:true});
      const continued=await restarted.status();
      await restarted.run({force:false});
      return {checkpoint,continued,calls};
    """)
    assert result["checkpoint"]["records"]["AMD/income_statement/annual"]["review_required"] is True
    assert result["checkpoint"]["pending_scopes"] == ["AAPL/income_statement/annual"]
    assert result["continued"]["pending_count"] == 0
    assert result["continued"]["scopes"][0]["review_required"] is True
    assert result["calls"] == ["AMD", "AAPL", "AMD"]


def test_gap_only_change_keeps_pending_order_intent_and_successes():
    result = probe(WATCHLIST + """
      await api.run({force:false});
      const before=structuredClone(saved.companyFinancialRefresh);
      await api.configure({...before.config,financial_gap_seconds:15});
      const after=structuredClone(saved.companyFinancialRefresh);
      await SACompanyRefresh.create(deps).run({scheduled:true});
      return {before,after,calls,status:await api.status()};
    """)
    for field in ("pending_scopes", "pending_requested_at", "pending_force", "intent_revision", "records"):
        assert result["after"].get(field) == result["before"].get(field), field
    assert result["after"]["config"]["financial_gap_seconds"] == 15
    assert [call["scope"]["view"] for call in result["calls"]] == ["annual", "quarterly"]
    assert result["status"]["pending_count"] == 2


def test_invalid_financial_policy_blocks_financial_only_without_replacing_intent():
    result = probe(WATCHLIST + """
      await api.run({force:false});
      const before=structuredClone(saved.companyFinancialRefresh.pending_scopes);
      deps.control=async()=>({status:'ok',is_owner:true,financial_settings:{values:null,error_code:'sa_financial_settings_invalid'}});
      await api.run({scheduled:true});
      return {calls,before,after:saved.companyFinancialRefresh.pending_scopes,status:await api.status()};
    """)
    assert len(result["calls"]) == 1
    assert result["before"] == result["after"]
    assert result["status"]["blocked_reason"] == "sa_financial_settings_invalid"
    assert result["status"]["collector"]["status"] == "ok"


def test_legacy_parser_resume_keeps_order_successes_and_excludes_failed_scope():
    result = probe(WATCHLIST + """
      await api.run({force:false});
      const state=saved.companyFinancialRefresh;
      const failed='AMD/income_statement/quarterly';
      state.paused_reason='sa_company_layout_unrecognized';
      state.records[failed]={last_error:state.paused_reason,last_attempt_at:new Date(clock).toISOString(),failures:1,review_required:true};
      const before=structuredClone(state);
      await api.resumeParser();
      const after=structuredClone(saved.companyFinancialRefresh);
      await SACompanyRefresh.create(deps).run({scheduled:true});
      return {before,after,calls,status:await api.status()};
    """)
    assert result["after"]["paused_reason"] is None
    assert result["after"]["pending_scopes"] == ["AAPL/income_statement/annual", "AAPL/income_statement/quarterly"]
    assert result["after"]["intent_revision"] == result["before"]["intent_revision"]
    assert result["after"]["records"]["AMD/income_statement/annual"] == result["before"]["records"]["AMD/income_statement/annual"]
    assert result["after"]["records"]["AMD/income_statement/quarterly"]["review_required"] is True
    assert result["calls"][-1]["scope"]["ticker"] == "AAPL"


@pytest.mark.parametrize("restriction", [{"paused_reason": "login_required"}, {"paused_reason": "human_verification_required"},
    {"rate_limited": True}, {"capability_pauses": {"financials": "access_restricted"}}, {"is_owner": False}, {"active": {"task_id": "busy"}}])
def test_parser_resume_never_bypasses_shared_restrictions_or_ownership(restriction):
    result = probe(WATCHLIST + """
      saved.companyFinancialRefresh.paused_reason='sa_company_layout_unrecognized';
      deps.control=async()=>({status:'ok',is_owner:true,generation:7,...RESTRICTION});
      const before=JSON.stringify(saved);
      const result=await api.resumeParser(7);
      return {result,before,after:JSON.stringify(saved),calls};
    """.replace("RESTRICTION", json.dumps(restriction)))
    assert result["result"]["status"] != "ok"
    assert result["before"] == result["after"]
    assert result["calls"] == []


def test_access_resume_does_not_clear_an_independent_parser_pause():
    result = probe(WATCHLIST + """
      saved.companyFinancialRefresh.paused_reason='sa_company_parser_failures';
      await api.resume();
      return await api.status();
    """)
    assert result["paused_reason"] == "sa_company_parser_failures"


def test_parser_resume_rejects_stale_generation_without_touching_queue():
    result = probe(WATCHLIST + """
      saved.companyFinancialRefresh.paused_reason='sa_company_layout_unrecognized';
      deps.control=async()=>({status:'ok',is_owner:true,generation:8});
      const before=JSON.stringify(saved);
      const result=await api.resumeParser(7);
      return {result,before,after:JSON.stringify(saved)};
    """)
    assert result["result"]["error_code"] == "sa_acquisition_generation_stale"
    assert result["before"] == result["after"]


def test_parser_resume_skips_held_scopes_without_recreating_completed_work():
    result = probe(WATCHLIST + NATIVE_HISTORY + """
      members=['AMD','AAPL','MSFT','QXCA'];
      await api.configure({...saved.companyFinancialRefresh.config,views:['annual']});
      deps.runScope=async scope=>{calls.push(scope.ticker);return pageFailure(scope);};
      await api.run({force:false});
      await api.run({scheduled:true});
      await api.run({scheduled:true});
      const before=await api.status();
      await api.resumeParser();
      await api.run({scheduled:true});
      return {calls,before,after:await api.status()};
    """)
    assert result["before"]["paused_reason"] == "sa_company_parser_failures"
    assert result["calls"] == ["AMD", "AAPL", "MSFT", "QXCA"]
    assert result["after"]["paused_reason"] is None
    assert result["after"]["pending_count"] == 0


def test_gap_change_during_success_readback_does_not_lose_success_or_retry_it():
    result = probe(WATCHLIST + """
      let signal,release;
      const entered=new Promise(resolve=>{signal=resolve;});
      const wait=new Promise(resolve=>{release=resolve;});
      deps.resolveWatchlist=async()=>{signal();await wait;return {status:'ok',tickers:members,total_count:members.length};};
      const success=api.noteSuccess({ticker:'AMD',statement:'income_statement',view:'annual'},
        {currency:'USD',observation_id:'b'.repeat(64)});
      await entered;
      const configuring=api.configure({...saved.companyFinancialRefresh.config,financial_gap_seconds:15});
      for(let i=0;i<20;i++)await Promise.resolve();
      release();await configuring;await success;
      await api.run({force:false});
      return {calls,records:saved.companyFinancialRefresh.records};
    """)
    assert result["records"]["AMD/income_statement/annual"]["observation_id"] == "b" * 64
    assert result["calls"][0]["scope"]["view"] == "quarterly"
