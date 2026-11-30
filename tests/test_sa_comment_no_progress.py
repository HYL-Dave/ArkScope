import json
import subprocess

import pytest

from tests.test_sa_comment_capture import DOM_RUNNER, _thread
from tests.test_sa_extension_reconciliation_flow import ROOT, _run_background
from tests.test_sa_comment_repair_protocol import assert_matching, assert_rejected, payload


def scan(changes="", *, seconds=60, repair=True, round_ms=100):
    return _run_background('''
      let clock=0,monotonic=0,round=0;Date.now=()=>clock;
      globalThis.performance={now:()=>monotonic};
      sleep=async ms=>{clock+=ms;monotonic+=ms;};
      chrome.scripting.executeScript=async()=>{round++;clock+=ROUND_MS;monotonic+=ROUND_MS;
        const check={comments:1000,atBottom:false,clicked:false,loading:false,
          activity:{new_ids:round===1?1000:0,expanded_comments:0},
          progress:{scroll_y_after:250000}};
        CHANGES
        return [{result:check}];};
      return {...await scrollToComments(1,OPTIONS),monotonic_elapsed_ms:monotonic};
    '''.replace("ROUND_MS", str(round_ms)).replace("CHANGES", changes)
      .replace("OPTIONS", json.dumps({**({"repairSeconds": 600} if repair else {"mode": "backfill"}),
                                      "noProgressSeconds": seconds})))


def test_stall_stops_partial_before_budget_but_does_not_claim_completion():
    result = scan()
    assert result["stop_reason"] == "no_progress"
    assert 60000 <= result["elapsed_ms"] < 65000
    assert result["stable_bottom_rounds"] == 0
    assert result["comments_loaded"] == 1000


def test_stationary_fractional_scroll_position_is_not_continuous_progress():
    result = scan("check.progress.scroll_y_after=250000.5;")
    assert result["stop_reason"] == "no_progress"
    assert 60000 <= result["monotonic_elapsed_ms"] < 65000


@pytest.mark.parametrize("correction", [-30000, 30000])
def test_system_clock_correction_does_not_shorten_or_extend_idle_limit(correction):
    result = scan(f"if(round===10)clock+={correction};")
    assert result["stop_reason"] == "no_progress"
    assert 60000 <= result["monotonic_elapsed_ms"] < 65000


@pytest.mark.parametrize("progress", [
    "check.progress.scroll_y_after+=round*746;",
    "check.activity.new_ids=1;",
    "check.activity.expanded_comments=1;",
    "check.comments+=round;",
])
def test_real_progress_keeps_scanning_until_existing_budget(progress):
    result = scan(progress)
    assert result["stop_reason"] == "timeout"
    assert result["elapsed_ms"] == 600000


def test_repeated_clicks_without_materialized_progress_do_not_reset_idle_clock():
    result = scan("check.clicked=true;check.click_count=1;")
    assert result["stop_reason"] == "no_progress"
    assert result["elapsed_ms"] < 65000


@pytest.mark.parametrize("round_ms", [100, 25000])
def test_bottom_confirmation_is_never_counted_as_idle(round_ms):
    result = scan("check.atBottom=true;", seconds=30, round_ms=round_ms)
    assert result["stop_reason"] == "stable_bottom"
    assert result["stable_bottom_rounds"] == 5
    assert result["rounds"] == 6


def test_bottom_confirmation_begins_at_idle_limit_before_early_stop():
    result = scan("check.atBottom=round>=37;")
    assert result["stop_reason"] == "stable_bottom"
    assert result["stable_bottom_rounds"] == 5


def test_leaving_bottom_confirmation_gets_a_fresh_idle_window():
    result = scan("check.atBottom=round>=30&&round<=33;")
    assert result["stop_reason"] == "no_progress"
    assert result["elapsed_ms"] >= 110000


def test_zero_disables_early_stop_and_non_repair_scans_are_unchanged():
    assert scan(seconds=0)["stop_reason"] == "timeout"
    result = scan(repair=False)
    assert result["stop_reason"] != "no_progress"


def test_no_progress_is_partial_on_both_strict_protocols(tmp_path):
    value = payload(traversal_terminal=False, stop_reason="no_progress")
    value["phases"]["extraction"] = {"state": "deferred", "reason_code": "comment_backfill_pending"}
    value["comment_progress"] = {"pending_articles": 1, "net_new_comments": 0, "stop_reasons": ["no_progress"]}
    result = assert_matching(tmp_path, value)
    assert result["db_status"] == "deferred"
    assert result["comment_repair"]["traversal_terminal"] is False
    assert_rejected(tmp_path, payload(stop_reason="no_progress"))


def test_actual_dom_reader_detects_new_ids_at_constant_count_and_text_expansion():
    injected = _run_background('''return {func:(async function(){
      SACommentCapture.documentState({phase:'begin',articleId:'123456',token:'test'});
      let rows=[{comment_id:'a',comment_text:'short',dom_index:0}];
      globalThis.__arkReadComments=()=>({comments:rows});
      const options={token:'test',trackProgress:true};
      const first=await SACommentCapture.scanPage(options);
      const same=await SACommentCapture.scanPage(options);
      rows=[{...rows[0],comment_id:'b'}];
      const replaced=await SACommentCapture.scanPage(options);
      rows=[{...rows[0],comment_text:'expanded content'}];
      const expanded=await SACommentCapture.scanPage(options);
      const repeated=await SACommentCapture.scanPage(options);
      SACommentCapture.documentState({phase:'end',articleId:'123456',token:'test'});
      return [first,same,replaced,expanded,repeated].map(r=>r.activity);
    }).toString(),args:[]};''')
    result = subprocess.run(["node", "-e", DOM_RUNNER, json.dumps(dict(injected, html=_thread("")))],
        cwd=ROOT, capture_output=True, text=True, check=True, timeout=10)
    assert json.loads(result.stdout)["result"] == [
        {"new_ids": 1, "expanded_comments": 0}, {"new_ids": 0, "expanded_comments": 0},
        {"new_ids": 1, "expanded_comments": 0}, {"new_ids": 0, "expanded_comments": 1},
        {"new_ids": 0, "expanded_comments": 0}]


def test_early_stop_setting_is_bounded_and_can_be_disabled():
    from pydantic import ValidationError
    from src.sa.article_acquisition_settings import ArticleAcquisitionSettings
    assert ArticleAcquisitionSettings().comment_repair_no_progress_seconds == 60
    for value in (0, 30, 60, 3600):
        assert ArticleAcquisitionSettings(comment_repair_no_progress_seconds=value).comment_repair_no_progress_seconds == value
    for value in (-1, 1, 29, 3601, True, 1.5):
        with pytest.raises(ValidationError):
            ArticleAcquisitionSettings(comment_repair_no_progress_seconds=value)


@pytest.mark.parametrize("seconds", [0, 47, 120])
def test_claimed_setting_reaches_actual_capture_and_scroll_call(seconds):
    from tests.test_sa_comment_repair_extension import WORKER_SETUP
    result = _run_background("const actualCapture=captureArticle;" + WORKER_SETUP + '''
      settings.comment_repair_no_progress_seconds=SECONDS;
      captureArticle=actualCapture;
      articleCommentEligibility=async()=>({allowed:true});
      let observed;
      scrollToComments=async(tab,options)=>{observed=options;return {
        stop_reason:'stable_bottom',stable_bottom_rounds:5,comments_loaded:1};};
      await captureCommentRepair(target,settings,true,null);
      return observed;
    '''.replace("SECONDS", str(seconds)))
    assert result["noProgressSeconds"] == seconds
    assert result["repairSeconds"] == 300
    assert result["startAtComments"] is True
