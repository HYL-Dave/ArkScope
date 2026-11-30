import json
import subprocess

import pytest

from tests.test_sa_comment_capture import DOM_RUNNER, _thread
from tests.test_sa_comment_repair_protocol import assert_matching, assert_rejected, payload
from tests.test_sa_extension_reconciliation_flow import ROOT, _run_background
from tests.sa_scope_fixtures import accepted_article_scope
from tests.test_sa_comment_repair_native import case, admit
from tests.test_sa_comment_backfill_backend import backend, comment, recent_policy
from tests.test_sa_company_collector import control, call


STAGES = ("read_comments_ms", "classify_controls_ms", "click_controls_ms", "loading_ms", "traversal_ms")
COUNTERS = ("rounds", "measured_rounds", "max_round_ms", "round_ms_total", "bottom_rounds", "loading_rounds",
            "unresolved_rounds", "render_wait_rounds", "clicks", "traversal_steps", "max_stable_bottom_rounds")
TIMING_KEYS = (
    "timing_measured_rounds", "timing_unavailable_rounds", "timed_round_ms_total",
    "dispatch_to_entry_ms_total", "page_execution_ms_total", "exit_to_receipt_ms_total",
)


def metrics():
    return {**dict.fromkeys(STAGES, 10), **dict.fromkeys(COUNTERS, 1),
            "max_round_ms": 100, "round_ms_total": 100}


def test_actual_dom_round_times_each_stage_without_changing_clicks():
    injected = _run_background("return {func:SACommentCapture.scanPage.toString(),args:[{}]};")
    runner = DOM_RUNNER.replace("w.clicked=[];", "let clock=0;w.performance.now=()=>++clock;w.clicked=[];")
    result = subprocess.run(["node", "-e", runner, json.dumps(dict(injected,
        html=_thread('<button id="replies" type="button">See More Replies</button>')))],
        cwd=ROOT, capture_output=True, text=True, check=True, timeout=10)
    observed = json.loads(result.stdout)
    assert observed["clicked"] == ["replies"]
    assert observed["result"]["stage_timings"] == dict.fromkeys(STAGES, 1)


def test_numeric_summary_is_fixed_size_and_counts_actual_bottom_observations():
    result = _run_background('''
      const metrics=SACommentCapture.createScanMetrics();
      for(let i=0;i<10000;i++) metrics.observe({atBottom:i%2===0,loading:i%3===0,
        control_audit:{unresolved_candidates:i%5===0?1:0},render_wait_incomplete:false,
        click_count:2,traversal_steps:3,stage_timings:STAGES},100);
      metrics.stableBottom(5);
      return metrics.summary();
    '''.replace("STAGES", json.dumps(dict.fromkeys(STAGES, 2))))
    assert set(result) == set(STAGES + COUNTERS + TIMING_KEYS)
    assert all(type(value) is int and value >= 0 for value in result.values())
    assert result["rounds"] == result["measured_rounds"] == 10000
    assert result["bottom_rounds"] == 5000
    assert result["max_stable_bottom_rounds"] == 5
    assert result["read_comments_ms"] == 20000
    assert result["round_ms_total"] == 1_000_000
    assert result["max_round_ms"] == 100
    assert result['timing_unavailable_rounds'] == 10000
    assert result['timing_measured_rounds'] == 0
    assert len(json.dumps(result)) < 1024


def test_round_total_saturates_without_requiring_page_stage_measurements():
    result = _run_background('''
      const metrics=SACommentCapture.createScanMetrics();
      metrics.observe({budget_exhausted:true},Number.MAX_SAFE_INTEGER);
      metrics.observe(null,Number.MAX_SAFE_INTEGER);
      return metrics.summary();
    ''')
    assert result["rounds"] == 2
    assert result["measured_rounds"] == 0
    assert result["round_ms_total"] == 9007199254740991
    assert result["max_round_ms"] == 9007199254740991
    assert all(result[key] == 0 for key in STAGES)


def test_scroll_loop_attaches_aggregated_metrics_on_terminal_round():
    result = _run_background('''
      let clock=0;Date.now=()=>clock;sleep=async ms=>{clock+=ms;};
      globalThis.performance={now:()=>clock};
      chrome.scripting.executeScript=async()=>{clock+=100;return [{result:{
        comments:1,atBottom:true,loading:false,clicked:false,click_count:0,traversal_steps:1,
        stage_timings:STAGES}}];};
      return await scrollToComments(1,{repairSeconds:60});
    '''.replace("STAGES", json.dumps(dict.fromkeys(STAGES, 2))))
    observed = result["scan_metrics"]
    assert observed["rounds"] == observed["measured_rounds"] == result["rounds"]
    assert observed["bottom_rounds"] == result["rounds"]
    assert observed["max_stable_bottom_rounds"] == result["stable_bottom_rounds"] == 5
    assert observed["read_comments_ms"] == result["rounds"] * 2
    assert observed["round_ms_total"] == 600
    assert observed["max_round_ms"] == 100
    assert observed["round_ms_total"] < result["elapsed_ms"]


@pytest.mark.parametrize("correction", [-1000, 1000])
def test_round_total_uses_monotonic_rtt_and_excludes_settle_sleep(correction):
    result = _run_background('''
      let wall=0,monotonic=0,round=0;Date.now=()=>wall;
      globalThis.performance={now:()=>monotonic};
      sleep=async ms=>{wall+=ms;monotonic+=ms;};
      chrome.scripting.executeScript=async()=>{
        wall+=100;monotonic+=100.5;
        if(++round===2)wall+=CORRECTION;
        return [{result:{comments:1,atBottom:true,loading:false,clicked:false,
          stage_timings:STAGES}}];
      };
      return await scrollToComments(1,{repairSeconds:600});
    '''.replace("CORRECTION", str(correction)).replace("STAGES", json.dumps(dict.fromkeys(STAGES, 2))))
    observed = result["scan_metrics"]
    assert result["stop_reason"] == "stable_bottom"
    assert observed["rounds"] == 6
    assert observed["max_round_ms"] == 100
    assert observed["round_ms_total"] == 600
    assert sum(observed[key] for key in STAGES) == 60
    assert observed["round_ms_total"] < result["elapsed_ms"]


def test_metrics_survive_both_strict_protocols(tmp_path):
    result = assert_matching(tmp_path, payload(scan_metrics=metrics()))
    assert result["comment_repair"]["scan_metrics"] == metrics()


@pytest.mark.parametrize("bad", [None, [], {}, {"url": "private"},
    {**metrics(), "read_comments_ms": "10"}, {**metrics(), "read_comments_ms": True},
    {**metrics(), "read_comments_ms": -1}, {**metrics(), "read_comments_ms": 0.5},
    {**metrics(), "read_comments_ms": 2**53}, {**metrics(), "label": "private"},
    {**metrics(), "bottom_rounds": 2}, {**metrics(), "measured_rounds": 2}])
def test_invalid_metrics_rejected_on_both_sides(tmp_path, bad):
    assert_rejected(tmp_path, payload(scan_metrics=bad))


@pytest.mark.parametrize("total", [None, True, -1, 0.5, 2**53, "100"])
def test_round_total_must_be_a_nonnegative_safe_integer_on_both_sides(tmp_path, total):
    assert_rejected(tmp_path, payload(scan_metrics={**metrics(), "round_ms_total": total}))


def test_metrics_with_missing_round_total_are_rejected_on_both_sides(tmp_path):
    old_metrics = metrics()
    del old_metrics["round_ms_total"]
    assert_rejected(tmp_path, payload(scan_metrics=old_metrics))


@pytest.mark.parametrize("reject_save", [False, True])
@pytest.mark.parametrize("stop", ["stable_bottom", "no_progress"])
def test_actual_js_scan_summary_reaches_native_receipt_and_readback(case, reject_save, stop):
    from src.sa_native_host import handle_message
    from tests.test_sa_comment_repair_extension import WORKER_SETUP
    _, obj, clock = case
    target, auth = admit(case)
    claim = handle_message({"action": "claim_comment_repair", **auth, **target})
    setup = WORKER_SETUP.replace("const started=new Date().toISOString();", "const started=" + json.dumps(claim["started_at"]) + ";")
    wire = _run_background("const actualScroll=scrollToComments;" + setup + '''
      scrollToComments=actualScroll;
      let clock=Date.parse(started);Date.now=()=>clock;sleep=async ms=>{clock+=ms;};
      globalThis.performance={timeOrigin:1000000,now:()=>clock};
      chrome.scripting.executeScript=async()=>{const before=clock;clock+=100;return [{result:{comments:1,
        atBottom:AT_BOTTOM,clicked:false,loading:false,stage_timings:STAGES,
        page_timing:{time_origin_ms:1000500,entry_ms:before-500+20,exit_ms:before-500+70}}}];};
      captureArticle=async()=>({comments:COMMENTS,scroll:{...await scrollToComments(1,{repairSeconds:60,noProgressSeconds:30}),recency:POLICY}});
      const native=sendNativeMessage2;
      if(REJECT)sendNativeMessage2=async m=>m.action==='save_comment_repair'?
        {status:'error',write_outcome:'rejected',error_code:'fixture_rejected'}:native(m);
      await captureCommentRepair(target,settings,true,null);
      const wire=calls.find(m=>m.action===ACTION);
      return {...wire,comment_repair:SAExtensionRunProtocol.validateCommentRepair(wire.comment_repair)};
    '''.replace("STAGES", json.dumps(dict.fromkeys(STAGES, 2)))
      .replace("POLICY", json.dumps(recent_policy(scope="history", window_days=None, cutoff_at=None)))
      .replace("COMMENTS", json.dumps([comment("timed")]))
      .replace("AT_BOTTOM", str(stop == "stable_bottom").lower())
      .replace("REJECT", str(reject_save).lower())
      .replace("ACTION", json.dumps("record_comment_repair_failure" if reject_save else "save_comment_repair")))
    assert wire["comment_repair"]["scan_metrics"]["measured_rounds"] == (6 if stop == "stable_bottom" else 19)
    assert wire["comment_repair"]["scan_metrics"]["round_ms_total"] == (600 if stop == "stable_bottom" else 1900)
    rounds = 6 if stop == 'stable_bottom' else 19
    assert wire['comment_repair']['scan_metrics']['timing_measured_rounds'] == rounds
    assert wire['comment_repair']['scan_metrics']['dispatch_to_entry_ms_total'] == rounds * 20
    assert wire['comment_repair']['scan_metrics']['page_execution_ms_total'] == rounds * 50
    assert wire['comment_repair']['scan_metrics']['exit_to_receipt_ms_total'] == rounds * 30
    if not reject_save:
        assert wire["comment_repair"]["stop_reason"] == stop
    result = handle_message({**wire, **auth, **target})
    assert result["status"] == "ok", result
    assert result["comment_repair"]["scan_metrics"] == wire["comment_repair"]["scan_metrics"]
    assert result["comment_repair"]["scan_metrics"]["round_ms_total"] == (600 if stop == "stable_bottom" else 1900)
    readback = handle_message({"action": "get_comment_repair_attempt", **auth, **target})
    assert readback["comment_repair"] == result["comment_repair"]
    clock[0] += 40
    finished = call(obj, "finish", token=auth["token"], result={
        "status": "error" if reject_save else "ok" if stop == "stable_bottom" else "partial",
        "comment_repair": result["comment_repair"]})
    assert finished["status"] == "ok", finished
    assert call(obj, "status")["active"] is None
