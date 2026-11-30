"""Quick completion covers selected work, never historical identity gaps."""

import json

import pytest

from src import sa_capture_store as store
from src.sa.article_reader import read_article
from src.sa.extension_run_protocol import ProtocolError, derive_run_result
from src.tools.data_access import DataAccessLayer
from tests.sa_scope_fixtures import accepted_article_scope
from tests.test_sa_comment_backfill_backend import backend, seed, scan, age_attempt, meta, comment, row, recent_policy
from tests.test_sa_partial_comments import _pending_payload, _js_result
from tests.test_sa_extension_reconciliation_flow import _DETAIL_FLOW_SETUP, _run_background


BACKLOG = {"pending_articles": 1, "recovery_mode": "backfill"}


def test_old_large_pending_thread_is_independent_of_quick_main_work(backend, tmp_path):
    seed(backend, "9500140", count=336)
    scan(backend, "9500140", comments=[comment(str(i)) for i in range(435)], reason="timeout", count=336)
    age_attempt(backend, "9500140")
    backend.update_article_comments("9500140", [comment("0")], provider_comments_count=336,
        comment_scan_mode="quick", comment_scan_stop_reason="timeout", comment_scan_policy=recent_policy())
    with store.connect(backend._sa_db) as conn:
        conn.execute("UPDATE sa_articles SET published_date='2020-01-01' WHERE article_id='9500140'")
    seed(backend, "recent", count=1)
    scan(backend, "recent", count=1)
    before = row(backend, "9500140")
    dal = DataAccessLayer(base_path=tmp_path, backend=backend)
    incoming = [dict(meta("9500140", 336), published_date="2020-01-01"), meta("recent", 2)]
    for _ in range(2):
        quick = dal.save_sa_articles_meta(incoming, mode="quick")
        assert [item["article_id"] for item in quick["need_comments"]] == ["recent"]
        assert quick["comment_backlog"] == BACKLOG
        assert quick["quick_workload"]["selected_article_ids"] == ["recent"]
    after = row(backend, "9500140")
    for key in ("comment_backfill_pending", "comment_recovery_state", "comment_scan_attempted_at",
                "comment_scan_stop_reason", "provider_comments_count_at_last_scan", "comments"):
        assert after[key] == before[key]
    coverage = read_article(backend._sa_db, "9500140")["coverage"]["comments"]
    assert coverage["backfill_pending"] is True
    assert coverage["complete"] is None
    backfill = dal.save_sa_articles_meta(incoming, mode="backfill")
    assert any(item["article_id"] == "9500140" and item["comment_scan_mode"] == "backfill"
               for item in backfill["need_comments"])


@pytest.mark.parametrize("published", [None, "invalid", "2020-01-01", "2026-09-15"])
def test_pending_thread_new_count_updates_background_target_independent_of_article_age(backend, tmp_path, published):
    seed(backend, "9500140", count=336)
    backend.update_article_comments("9500140", [comment()], provider_comments_count=336,
        comment_scan_mode="quick", comment_scan_stop_reason="timeout", comment_scan_policy=recent_policy())
    with store.connect(backend._sa_db) as conn:
        conn.execute("UPDATE sa_articles SET comment_recovery_state='pending' WHERE article_id='9500140'")
    dal = DataAccessLayer(base_path=tmp_path, backend=backend)
    incoming = dict(meta("9500140", 505), published_date=published)
    quick = dal.save_sa_articles_meta([incoming])
    assert quick["need_comments"] == []
    assert row(backend,"9500140")["comment_repair_target_count"] == 505
    assert quick["comment_backlog"] == BACKLOG
    assert row(backend, "9500140")["provider_comments_count_at_last_scan"] is None
    backend.update_article_comments("9500140", [comment()], provider_comments_count=505,
        comment_scan_mode="quick", comment_scan_stop_reason="timeout", comment_scan_policy=recent_policy())
    stable = dal.save_sa_articles_meta([incoming])
    assert stable["need_comments"] == []
    assert stable["comment_backlog"] == BACKLOG


def test_legacy_pending_attempt_without_count_receipt_is_durable_not_inline(backend, tmp_path):
    seed(backend, "legacy", count=336)
    scan(backend, "legacy", count=300)
    backend.update_article_comments("legacy", [comment()], provider_comments_count=336,
        comment_scan_mode="quick", comment_scan_stop_reason="timeout")
    dal = DataAccessLayer(base_path=tmp_path, backend=backend)
    incoming = meta("legacy", 336)
    before = row(backend, "legacy")
    assert before["provider_comments_count_at_last_scan"] == 300
    assert before["comment_scan_policy"] is None

    waiting = dal.save_sa_articles_meta([incoming])
    assert waiting["need_comments"] == []
    assert waiting["comment_backlog"] == BACKLOG
    assert row(backend, "legacy")["comment_scan_attempted_at"] == before["comment_scan_attempted_at"]

    age_attempt(backend, "legacy")
    retry = dal.save_sa_articles_meta([incoming])
    assert retry["need_comments"] == []
    assert row(backend,"legacy")["comment_repair_target_count"] == 336
    assert retry["comment_backlog"] == BACKLOG

    backend.update_article_comments("legacy", [comment()], provider_comments_count=336,
        comment_scan_mode="quick", comment_scan_stop_reason="timeout", comment_scan_policy=recent_policy())
    stable = dal.save_sa_articles_meta([incoming])
    assert stable["need_comments"] == []
    assert stable["comment_backlog"] == BACKLOG
    assert row(backend, "legacy")["provider_comments_count_at_last_scan"] == 300


def complete_payload():
    payload = _pending_payload()
    payload.pop("comment_progress")
    payload["phases"]["article_details"] = {"state": "complete", "reason_code": None}
    payload["comment_backlog"] = BACKLOG
    return payload


@pytest.mark.parametrize("pending", [False, True])
def test_backlog_protocol_keeps_main_completion_and_partial_truth_distinct(tmp_path, pending):
    payload = _pending_payload() if pending else complete_payload()
    payload["comment_backlog"] = BACKLOG
    result = derive_run_result(payload)
    assert _js_result(tmp_path, payload)["result"] == result
    assert result["derived_outcome"] == ("deferred" if pending else "complete")
    assert result["healthy_anchor_eligible"] is False
    assert result["comment_backlog"] == BACKLOG


@pytest.mark.parametrize("change", [{"schema_version": 1}, {"mode": "full"},
    {"comment_backlog": {"pending_articles": 0, "recovery_mode": "backfill"}},
    {"comment_backlog": {"pending_articles": True, "recovery_mode": "backfill"}},
    {"comment_backlog": {"pending_articles": 1, "recovery_mode": "quick"}},
    {"comment_backlog": {**BACKLOG, "message": "untrusted"}}])
def test_backlog_is_strictly_scoped_in_both_protocols(tmp_path, change):
    payload = {**complete_payload(), **change}
    with pytest.raises(ProtocolError):
        derive_run_result(payload)
    assert _js_result(tmp_path, payload)["ok"] is False


def test_quick_details_and_telemetry_preserve_backlog_without_false_deferral():
    result = _run_background(_DETAIL_FLOW_SETUP + r"""
      sendNativeMessage2=async message=>{
        if(message.action==='save_articles_meta')return {status:'ok',saved:1,need_content:[],need_comments:[],
          comment_backlog:{pending_articles:1,recovery_mode:'backfill'},reconciliation:{status:'ok',enrichment:[]}};
        return {status:'ok',review_queue:{total:0}};
      };
      const details=await doDetailFetch(1,[],'quick');
      const run=attachExtensionRunProtocol('alpha_picks_sync','quick',{current:{status:'ok'},closed:{status:'ok'},details}).extension_run;
      const data={},delivered=[];
      const controller=SAExtensionTelemetry.createController({storage:{get:async()=>data,set:async v=>Object.assign(data,v)},
        deliver:async event=>{delivered.push(event);return {persisted:true,run_id:1};}});
      const wire=Object.fromEntries(Object.entries(run).filter(([key])=>!['job_name','db_status'].includes(key)));
      await controller.submit({client_event_id:'old-backlog',started_at:'2026-09-30T01:00:00Z',finished_at:'2026-09-30T01:01:00Z',result:wire});
      return {details,run,delivered,summary:data[SAExtensionTelemetry.LAST_RUN_STORAGE_KEY]};
    """)
    assert result["run"]["derived_outcome"] == "complete"
    for value in (result["details"], result["run"], result["delivered"][0]["result"], result["summary"]):
        assert value["comment_backlog"] == BACKLOG


def test_popup_reports_complete_main_sync_and_separate_backlog():
    from tests.test_sa_extension_popup import _run

    result = _run("click_alpha_refresh", refreshResult={"status":"ok", "details":{"failed":0,"comment_backlog":BACKLOG},
                  "extension_run":{"derived_outcome":"complete"}}, storage={
        "arkscope.sa.lastRun.v1":{"operation":"alpha_picks_sync","mode":"quick","derived_outcome":"complete",
                                  "counts":{"phase_complete":4},"comment_backlog":BACKLOG}})
    assert "1 article with comment repair pending" in result["refreshAttemptStatus"]
    assert "1 article with comment repair pending" in result["lastRunStatus"]
    assert "Main sync complete" in result["refreshAttemptStatus"]
    assert "total comment coverage unverified" in result["lastRunStatus"]
    assert "4/4 phases complete" in result["lastRunStatus"]
    assert "Failed" not in result["lastRunStatus"]


def test_separate_backlog_survives_native_receipt_and_health_readback(tmp_path, monkeypatch):
    from src.api.routes import jobs as jobs_route
    from src.sa.company_collector import CompanyCollector
    from src.sa_native_host import _handle_record_extension_job
    from src.service.job_runs_store import JobRunsLocalStore
    from src.service.sa_extension_health import _telemetry_last_segment
    from tests.test_sa_acquisition_authority import activate, call, navigation, UNCAPPED

    collector = CompanyCollector(tmp_path / "control.db", clock=lambda: 100000.)
    activate(collector, UNCAPPED)
    permit = call(collector, "begin_task", generation=1, request_id="backlog",
                  task_operation="alpha_picks_sync", mode="quick", trigger="manual",
                  intent_revision=0, build="test", protocol_version=2)
    navigation(collector, permit)
    receipt = call(collector, "finish_task", token=permit["token"], generation=1,
                   cleanup_confirmed=True, result={"status":"ok"})["acquisition"]
    monkeypatch.setattr("src.sa.company_collector.CompanyCollector", lambda: collector)
    jobs = JobRunsLocalStore(tmp_path / "jobs.db")
    monkeypatch.setattr(jobs_route, "get_job_runs_store", lambda dal: jobs)
    monkeypatch.setattr("src.sa_native_host._post_extension_job_to_sidecar", lambda event:
                        jobs_route.record_extension_job(jobs_route.ExtensionJobRecordRequest(**event), dal=None).model_dump())
    event = dict(client_event_id="backlog", started_at="2026-09-30T01:00:00Z", finished_at="2026-09-30T01:01:00Z",
                 result=complete_payload(), acquisition=receipt)
    reply = _handle_record_extension_job(None, event)
    assert reply["persisted"] is True, reply
    run = jobs.list_runs(limit=1)[0]
    assert run["status"] == "succeeded"
    assert run["result"]["comment_backlog"] == BACKLOG
    health = _telemetry_last_segment(jobs)
    assert health["comment_backlog"] == BACKLOG
    assert (health["state"], health["code"]) == ("warn", "comment_backlog_pending")
