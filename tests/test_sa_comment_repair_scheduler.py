import json
import os
import subprocess
from pathlib import Path

import pytest

MODULE = Path(__file__).resolve().parents[1] / "extensions/sa_alpha_picks/comment_repair.js"


def run(body):
    result = subprocess.run(["node", "-e", "require(process.argv[1]);(async()=>{" + body + "})().then(v=>console.log(JSON.stringify(v))).catch(e=>{console.error(e);process.exit(1)})", str(MODULE)],
                            env={**os.environ,"TZ":"Asia/Taipei"}, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_midnight_wrap_end_boundary_and_equal_all_day():
    value = run("const s={comment_repair_window_start:'22:00',comment_repair_window_end:'06:00'};"
                "return ['21:59','22:00','00:00','05:59','06:00'].map(t=>SACommentRepair.inWindow(s,new Date('2026-10-03T'+t+':00+08:00'))).concat(SACommentRepair.inWindow({...s,comment_repair_window_end:'22:00'},new Date('2026-10-03T12:00:00+08:00')));")
    assert value == [False,True,True,True,False,True]


def test_auto_unbounded_and_not_enough_routine_slot_wait_without_cancellation():
    value = run("const n=new Date('2026-10-03T02:00:00+08:00');"
                "const s={comment_repair_interval_seconds:900,comment_repair_budget_seconds:300,comment_repair_window_start:'00:00',comment_repair_window_end:'06:00'};"
                "return [SACommentRepair.admission(s,{now:n,enabled:true,nextRoutineAt:n.getTime()+299000}),SACommentRepair.admission({...s,comment_repair_budget_seconds:0},{now:n,enabled:true,nextRoutineAt:Infinity}),SACommentRepair.admission({...s,comment_repair_budget_seconds:0},{now:n,enabled:false,manual:true,nextRoutineAt:n.getTime()})];")
    assert value[0]["reason"] == "waiting_for_routine_window"
    assert value[1]["reason"] == "manual_required"
    assert value[2]["allowed"] is True


def test_manual_bypasses_only_automatic_window_interval_and_disabled_auto():
    value = run("const s={comment_repair_interval_seconds:0,comment_repair_budget_seconds:300,comment_repair_window_start:'00:00',comment_repair_window_end:'06:00'};const n=new Date('2026-10-03T12:00:00+08:00');return [SACommentRepair.admission(s,{now:n,enabled:true}),SACommentRepair.admission(s,{now:n,enabled:false,manual:true,hold:'site_paused'})];")
    assert value[0]["reason"] == "automatic_disabled"
    assert value[1]["allowed"] is False and value[1]["reason"] == "site_paused"


def test_duplicate_alarm_coalesces_one_selection_and_one_article_attempt():
    value = run("let selections=0,runs=0,release;const gate=new Promise(r=>release=r);"
                "const worker=SACommentRepair.create({status:async()=>{selections++;await gate;return {status:'ok',target:{article_id:'9500136'},settings:{}}},admission:async()=>({allowed:true}),enqueue:async()=>{runs++;return {status:'ok'}}});"
                "const one=worker.wake(),two=worker.wake();release();await Promise.all([one,two]);return {selections,runs};")
    assert value == {"selections":1,"runs":1}


def test_manual_status_reconstructs_target_even_inside_retry_interval():
    value = run("const requests=[];const worker=SACommentRepair.create({status:async manual=>{requests.push(manual);return {status:'ok',target:manual?{article_id:'9500136'}:null}},admission:async()=>({allowed:true}),enqueue:async()=>({status:'ok'})});"
                "return {status:await worker.status({manual:true}),requests};")
    assert value["requests"] == [True]
    assert value["status"]["target"]["article_id"] == "9500136"


def test_manual_bounded_attempt_still_respects_enabled_routine_due_time():
    value = run("const n=new Date('2026-10-03T12:00:00+08:00');"
                "const s={comment_repair_interval_seconds:900,comment_repair_budget_seconds:300,comment_repair_window_start:'00:00',comment_repair_window_end:'06:00'};"
                "return SACommentRepair.admission(s,{now:n,enabled:false,manual:true,nextRoutineAt:n.getTime()+60000});")
    assert value["allowed"] is False
    assert value["reason"] == "waiting_for_routine_window"


@pytest.mark.parametrize("interval", [2**53-1, 251611315200, 10**12])
def test_extreme_interval_keeps_waiting_without_serializing_an_invalid_date(interval):
    value = run("const n=new Date('2026-10-03T02:00:00+08:00');"
                "const s={comment_repair_interval_seconds:INTERVAL,comment_repair_budget_seconds:300,comment_repair_window_start:'00:00',comment_repair_window_end:'06:00'};"
                "return SACommentRepair.admission(s,{now:n,enabled:true,lastAttemptAt:'2026-10-03T00:00:00Z',nextRoutineAt:Infinity});".replace("INTERVAL", str(interval)))
    assert value["allowed"] is False
    assert value["reason"] == "not_due"
    assert value["next_eligible_at"] is None


def test_last_shared_iso_year_remains_representable():
    value = run("return SACommentRepair.isoTime(Date.parse('2026-10-03T00:00:00Z')+251611315199*1000);")
    assert value == "9999-12-31T23:59:59.000Z"
