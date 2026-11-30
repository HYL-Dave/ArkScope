import json
from datetime import datetime, timedelta, timezone

import pytest

from src import sa_capture_store as store
from src.sa_native_host import handle_message
from tests.sa_scope_fixtures import accepted_article_scope
from tests.test_sa_comment_backfill_backend import backend, seed, row, comment, recent_policy
from tests.test_sa_comment_repair_store import request
from tests.test_sa_company_collector import control, call, FIREFOX


@pytest.fixture
def case(backend, control, monkeypatch):
    obj, clock = control
    monkeypatch.setenv("ARKSCOPE_SA_DB", backend._sa_db)
    monkeypatch.setattr("src.sa.company_collector.CompanyCollector", lambda *args, **kwargs: obj)
    monkeypatch.setattr("src.sa.article_acquisition_scope.read_article_scope_context", lambda **kwargs: {"status":"ok"})
    seed(backend, "9500136", count=637)
    request(backend, "9500136", 637)
    call(obj, "select")
    return backend, obj, clock


def admit(case):
    backend, obj, _ = case
    target = handle_message({"action":"get_comment_repair_state", "manual":True})["target"]
    permit = call(obj, "begin_task", request_id="comment-request", task_operation="alpha_picks_comment_repair",
        mode="manual", trigger="manual", intent_revision=0, build="test", protocol_version=2,
        comment_target=target)
    assert permit["status"] == "ok"
    return target, {"client":FIREFOX, "token":permit["token"], "generation":permit["generation"]}


def test_claim_is_native_owned_idempotent_and_binds_one_article(case):
    backend, obj, _ = case
    target, auth = admit(case)
    assert obj.handle({"operation":"status","client":FIREFOX})["active"]["priority"] == "background"
    msg = {"action":"claim_comment_repair", **auth, **target}
    first = handle_message(msg)
    assert first["status"] == "ok"
    assert handle_message(msg) == first
    wrong = handle_message({**msg,"article_id":"9500143"})
    assert wrong["status"] != "ok"
    with store.connect(backend._sa_db, read_only=True) as conn:
        record = json.loads(conn.execute("SELECT comment_repair_result FROM sa_articles").fetchone()[0])
    assert record["target"]["article_id"] == "9500136"


def test_stale_collector_token_and_excluded_scope_cannot_claim(case, monkeypatch):
    backend, _, _ = case
    target, auth = admit(case)
    assert handle_message({"action":"claim_comment_repair", **auth, **target, "token":"0"*32})["status"] != "ok"
    monkeypatch.setattr("src.sa.article_acquisition_scope.decide_article_acquisition", lambda *a, **k: {"allowed":False,"reason_code":"sa_article_permanently_excluded"})
    assert handle_message({"action":"claim_comment_repair", **auth, **target})["status"] != "ok"
    with store.connect(backend._sa_db, read_only=True) as conn:
        assert conn.execute("SELECT comment_repair_attempted_at FROM sa_articles").fetchone()[0] is None


def test_failed_attempt_keeps_pending_and_rotates_but_forged_success_does_not_release(case):
    backend, obj, _ = case
    target, auth = admit(case)
    assert handle_message({"action":"claim_comment_repair", **auth, **target})["status"] == "ok"
    result = call(obj, "finish", token=auth["token"], result={"status":"ok"})
    assert result["status"] != "ok"
    assert call(obj, "status")["active"] is not None


def test_pending_reader_reconstructs_from_database_not_browser_cache(case):
    backend, _, _ = case
    first = handle_message({"action":"get_comment_repair_state"})
    second = handle_message({"action":"get_comment_repair_state"})
    assert first["pending_articles"] == second["pending_articles"] == 1
    assert first["target"] == second["target"]


def evidence(obj, target, *, terminal=False):
    started = call(obj, "status")["active"]["started_at"]
    finished = (datetime.fromisoformat(started) + timedelta(seconds=3)).isoformat()
    return dict(article_id=target["article_id"], target_revision=target["target_revision"], scope="history",
                requested_budget_seconds=300, started_at=started, finished_at=finished, elapsed_ms=3000,
                navigation_ms=1000, scan_ms=2000, loaded_comments=999, net_new_comments=999,
                stop_reason="stable_bottom" if terminal else "timeout", traversal_terminal=terminal,
                stage="native_transport", next_eligible_at=None if terminal else finished)


@pytest.mark.parametrize("action,terminal", [
    ("save_comment_repair", True), ("save_comment_repair", False),
    ("record_comment_repair_failure", False),
])
def test_native_microseconds_survive_real_js_evidence_round_trip(case, action, terminal):
    from tests.test_sa_comment_repair_extension import WORKER_SETUP, _run_background

    backend, obj, clock = case
    clock[0] = datetime(2026, 10, 4, 16, 8, 29, 225359, tzinfo=timezone.utc).timestamp()
    target, auth = admit(case)
    claimed = handle_message({"action": "claim_comment_repair", **auth, **target})
    started = claimed["started_at"]
    assert started == "2026-10-04T16:08:29.225359+00:00"
    setup = WORKER_SETUP.replace("const started=new Date().toISOString();", "const started=" + json.dumps(started) + ";")
    script = r'''
      Date.now=()=>Date.parse(started)+3000;
      if (FAILURE) captureArticle=async()=>{throw new TypeError('scan failed');};
      else captureArticle=async()=>({comments:COMMENTS,scroll:{mode:'backfill',
        stop_reason:TERMINAL?'stable_bottom':'timeout',stable_bottom_rounds:TERMINAL?5:0,
        comments_loaded:0,progress:{max_scroll_y:250000},recency:POLICY}});
      await captureCommentRepair(target,settings,true,null);
      return calls.find(m=>m.action===ACTION);
    '''.replace("FAILURE", str(action == "record_comment_repair_failure").lower())
    script = script.replace("TERMINAL", str(terminal).lower()).replace("ACTION", json.dumps(action))
    script = script.replace("POLICY", json.dumps(recent_policy(scope="history", window_days=None, cutoff_at=None)))
    script = script.replace("COMMENTS", json.dumps([comment("roundtrip")]))
    wire = _run_background(setup + script)
    assert wire["comment_repair"]["started_at"] == "2026-10-04T16:08:29.225Z"
    if action == "save_comment_repair":
        assert wire["comment_repair"]["progress"] == {"max_scroll_y": 250000}
    clock[0] += 3
    reply = handle_message({**wire, **auth, **target})
    assert reply["status"] == "ok", reply
    with store.connect(backend._sa_db, read_only=True) as conn:
        stored = json.loads(conn.execute("SELECT comment_repair_result FROM sa_articles").fetchone()[0])
    assert stored["state"] == ("failed" if action == "record_comment_repair_failure" else "complete" if terminal else "partial")
    assert stored["comment_repair"] == reply["comment_repair"]
    finished = call(obj, "finish", token=auth["token"], result={
        "status": "ok" if terminal else "error" if action == "record_comment_repair_failure" else "partial",
        "comment_repair": reply["comment_repair"],
    })
    assert finished["status"] == "ok", finished
    assert call(obj, "status")["active"] is None


def saved_attempt(case, terminal=False):
    from tests.test_sa_comment_scan_metrics import metrics
    backend, obj, _ = case
    target, auth = admit(case)
    handle_message({"action": "claim_comment_repair", **auth, **target})
    receipt = evidence(obj, target, terminal=terminal)
    receipt["progress"] = {"max_scroll_y": 250000}
    receipt["scan_metrics"] = metrics()
    saved = handle_message({"action": "save_comment_repair", **auth, **target,
        "comments": [comment("saved")], "comment_scan_policy": recent_policy(scope="history", window_days=None, cutoff_at=None),
        "comment_scan_stop_reason": receipt["stop_reason"], "comment_scan_stable_bottom_rounds": 5 if terminal else 0,
        "comment_repair": receipt})
    assert saved["status"] == "ok"
    return target, auth, saved["comment_repair"]


def test_real_parser_and_extension_wire_preserve_thread_structure_to_native(case):
    from tests.test_sa_comment_repair_extension import WORKER_SETUP, _run_background
    from tests.test_sa_comment_thread_structure import captured, observed_thread
    from src.sa_native_host import _normalize_comment_ids

    backend, obj, clock = case
    target, auth = admit(case)
    claim = handle_message({"action":"claim_comment_repair", **auth, **target})
    assert claim["status"] == "ok"
    raw = captured(observed_thread())
    setup = WORKER_SETUP.replace("const started=new Date().toISOString();", "const started=" + json.dumps(claim["started_at"]) + ";")
    script = r'''
      Date.now=()=>Date.parse(started)+3000;
      captureArticle=async()=>({comments:COMMENTS,scroll:{mode:'backfill',
        stop_reason:'stable_bottom',stable_bottom_rounds:5,comments_loaded:4,
        progress:{max_scroll_y:1000},recency:POLICY}});
      await captureCommentRepair(target,settings,true,null);
      return calls.find(m=>m.action==='save_comment_repair');
    '''.replace("COMMENTS", json.dumps(raw)).replace("POLICY", json.dumps(recent_policy(
        scope="history", window_days=None, cutoff_at=None, deferred_historical_controls=0)))
    wire = _run_background(setup + script)
    assert wire["comments"] == raw
    clock[0] += 3
    reply = handle_message({**wire, **auth, **target})
    assert reply["status"] == "ok", reply
    expected = _normalize_comment_ids(target["article_id"], raw)
    with store.connect(backend._sa_db, read_only=True) as conn:
        article = conn.execute("SELECT structure_rebuilt_at,structure_scan_id,comment_repair_result FROM sa_articles WHERE article_id=?", (target["article_id"],)).fetchone()
        rows = {r["comment_id"]:dict(r) for r in conn.execute("SELECT * FROM sa_article_comments WHERE article_id=?", (target["article_id"],))}
    assert article["structure_rebuilt_at"]
    assert article["structure_scan_id"] == json.loads(article["comment_repair_result"])["task_id"]
    assert rows[expected[2]["comment_id"]]["root_comment_id"] == expected[0]["comment_id"]
    assert rows[expected[2]["comment_id"]]["addressed_comment_id"] == expected[1]["comment_id"]
    finished = call(obj, "finish", token=auth["token"], result={"status":"ok", "comment_repair":reply["comment_repair"]})
    assert finished["status"] == "ok" and call(obj, "status")["active"] is None


@pytest.mark.parametrize("state,db_status", [("complete","succeeded"), ("partial","deferred"), ("failed","failed")])
def test_saved_repair_outbox_replay_reaches_native_api_and_job_history(case, tmp_path, monkeypatch, state, db_status):
    import src.sa_native_host as host
    from src.api.routes import jobs
    from src.service.job_runs_store import JobRunsLocalStore
    from tests.test_sa_extension_reconciliation_flow import _run_background
    from tests.test_sa_extension_telemetry_outbox import replay_event

    _, obj, clock = case
    if state == "failed":
        from tests.test_sa_comment_scan_metrics import metrics
        target, auth = admit(case)
        assert handle_message({"action":"claim_comment_repair", **auth, **target})["status"] == "ok"
        attempt = evidence(obj, target)
        attempt.update(stage="extension_runtime", stop_reason="unknown", error_type="TypeError")
        attempt["scan_metrics"] = metrics()
        saved = handle_message({"action":"record_comment_repair_failure", **auth, **target, "comment_repair":attempt})
        assert saved["status"] == "ok"
        attempt = saved["comment_repair"]
    else:
        _, auth, attempt = saved_attempt(case, terminal=state == "complete")
    worker_result = {"status":{"complete":"ok", "partial":"partial", "failed":"error"}[state], "comment_repair":attempt}
    if state == "failed":
        worker_result.update(failure_phase="extraction", reason_code="comment_scan_failed", error_type="TypeError")
    clock[0] += 3
    finished = call(obj, "finish", token=auth["token"], result=worker_result)
    assert finished["status"] == "ok"
    assert call(obj, "status")["active"] is None
    protocol = _run_background("return attachExtensionRunProtocol('alpha_picks_comment_repair','manual',"
        + json.dumps(worker_result) + ").extension_run;")
    event = {"client_event_id":"repair-e2e-" + state, "started_at":attempt["started_at"],
             "finished_at":attempt["finished_at"], "result":protocol, "acquisition":finished["acquisition"]}
    replay = replay_event(tmp_path, event)
    assert replay["submitted"]["delivery"] == "pending"
    assert len(replay["delivered"]) == 2
    local = JobRunsLocalStore(tmp_path / "jobs.db")
    monkeypatch.setattr(jobs, "get_job_runs_store", lambda dal: local)
    monkeypatch.setattr(host, "_post_extension_job_to_sidecar", lambda message:
        jobs.record_extension_job(jobs.ExtensionJobRecordRequest(**message), dal=None).model_dump())
    receipts = [host.handle_message({"action":"record_extension_job", **wire}) for wire in replay["delivered"]]
    assert all(reply["persisted"] for reply in receipts), receipts
    assert receipts[0]["run_id"] == receipts[1]["run_id"]
    runs = local.list_runs(limit=10)
    assert len(runs) == 1
    assert runs[0]["status"] == db_status
    assert runs[0]["result"]["comment_repair"] == attempt


@pytest.mark.parametrize("terminal", [False, True])
def test_lost_save_reply_readback_preserves_durable_attempt(case, terminal):
    backend, obj, _ = case
    target, auth, stored = saved_attempt(case, terminal)
    result = handle_message({"action": "get_comment_repair_attempt", **auth, **target})
    assert result["status"] == "ok", result
    assert result["attempt_state"] == ("complete" if terminal else "partial")
    assert result["comment_repair"] == stored
    late_failure = handle_message({"action": "record_comment_repair_failure", **auth, **target,
                                   "comment_repair": evidence(obj, target)})
    assert late_failure["status"] == "ok", late_failure
    assert late_failure["comment_repair"] == stored
    assert late_failure["attempt_state"] == result["attempt_state"]


def test_failure_closure_fences_delayed_save_and_readback_is_task_bound(case):
    backend, obj, _ = case
    target, auth = admit(case)
    handle_message({"action": "claim_comment_repair", **auth, **target})
    read = {"action": "get_comment_repair_attempt", **auth, **target}
    assert handle_message(read)["attempt_state"] == "running"
    assert handle_message({**read, "token": "0" * 32})["status"] != "ok"
    failure = evidence(obj, target)
    reply = handle_message({"action": "record_comment_repair_failure", **auth, **target, "comment_repair": failure})
    assert reply["status"] == "ok"
    saved = handle_message({"action": "save_comment_repair", **auth, **target, "comments": [comment("late")],
        "comment_scan_policy": recent_policy(scope="history", window_days=None, cutoff_at=None),
        "comment_scan_stop_reason": "stable_bottom", "comment_scan_stable_bottom_rounds": 5,
        "comment_repair": evidence(obj, target, terminal=True)})
    assert saved["status"] != "ok"
    assert handle_message(read)["comment_repair"] == failure
    with store.connect(backend._sa_db, read_only=True) as conn:
        assert conn.execute("SELECT COUNT(*) FROM sa_article_comments").fetchone()[0] == 0


def test_native_rejection_is_explicit_but_storage_error_remains_unknown(case, monkeypatch):
    target, auth = admit(case)
    reply = handle_message({"action": "save_comment_repair", **auth, **target, "comment_repair": {}})
    assert reply["write_outcome"] == "rejected"
    def broken(*args, **kwargs):
        raise OSError("storage unavailable")
    monkeypatch.setattr("src.sa.comment_repair.save", broken)
    reply = handle_message({"action": "save_comment_repair", **auth, **target})
    assert reply["write_outcome"] == "unknown"


@pytest.mark.parametrize("terminal", [False, True])
def test_actual_save_is_atomic_and_native_receipt_uses_stored_counts(case, terminal):
    backend, obj, clock = case
    target, auth = admit(case)
    assert handle_message({"action":"claim_comment_repair", **auth, **target})["status"] == "ok"
    receipt = evidence(obj, target, terminal=terminal)
    policy = recent_policy(scope="history", window_days=None, cutoff_at=None)
    saved = handle_message({"action":"save_comment_repair", **auth, **target, "comments":[comment("c1"), comment("c2")],
                            "comment_scan_policy":policy, "comment_scan_stop_reason":receipt["stop_reason"],
                            "comment_scan_stable_bottom_rounds":5 if terminal else 0, "comment_repair":receipt})
    assert saved["status"] == "ok"
    assert saved["comment_repair"]["loaded_comments"] == saved["comment_repair"]["net_new_comments"] == 2
    assert saved["comment_repair"]["traversal_terminal"] is terminal
    assert bool(row(backend, target["article_id"])["comment_backfill_pending"]) is not terminal
    with store.connect(backend._sa_db, read_only=True) as conn:
        result = json.loads(conn.execute("SELECT comment_repair_result FROM sa_articles").fetchone()[0])
    assert result["comment_repair"] == saved["comment_repair"]
    assert result["state"] == ("complete" if terminal else "partial")
    assert result["started_at"] == receipt["started_at"]
    forged = call(obj, "finish", token=auth["token"], result={"status":"ok" if terminal else "partial", "comment_repair":receipt})
    assert forged["status"] != "ok"
    assert call(obj, "status")["active"] is not None
    clock[0] += 3
    finished = call(obj, "finish", token=auth["token"], result={"status":"ok" if terminal else "partial", "comment_repair":saved["comment_repair"]})
    assert finished["status"] == "ok"
    assert call(obj, "status")["active"] is None


def test_failure_keeps_pending_and_next_status_rotates_to_unattempted_article(case):
    backend, obj, clock = case
    seed(backend, "9500143", count=188)
    request(backend, "9500143", 188)
    target, auth = admit(case)
    assert handle_message({"action":"claim_comment_repair", **auth, **target})["status"] == "ok"
    receipt = evidence(obj, target)
    receipt.update(stage="extension_runtime", stop_reason="unknown", error_type="TypeError")
    assert handle_message({"action":"record_comment_repair_failure", **auth, **target, "comment_repair":receipt})["status"] == "ok"
    clock[0] += 3
    assert call(obj,"finish",token=auth["token"],result={"status":"error","comment_repair":receipt})["status"] == "ok"
    status = handle_message({"action":"get_comment_repair_state", "manual":True})
    assert status["pending_articles"] == 2
    assert status["target"]["article_id"] == "9500143"
    assert status["latest"]["state"] == "failed"
    assert status["latest"]["comment_repair"]["error_type"] == "TypeError"


@pytest.mark.parametrize("count", [False, -1, "637", 638])
def test_admission_rejects_forged_provider_count(case, count):
    _, obj, _ = case
    target = handle_message({"action":"get_comment_repair_state", "manual":True})["target"]
    result = call(obj, "begin_task", request_id="bad-count", task_operation="alpha_picks_comment_repair",
                  mode="manual", trigger="manual", intent_revision=0, build="test", protocol_version=2,
                  comment_target={**target, "provider_comments_count":count})
    assert result["status"] != "ok"
    assert call(obj, "status")["active"] is None


def test_combined_native_save_forwards_the_selected_revision(monkeypatch):
    from types import SimpleNamespace
    from src.sa_native_host import _handle_save_article_content
    calls = []
    def capture(*args, **kwargs):
        calls.append(kwargs)
        return {"ok": True, "body_saved": True}
    monkeypatch.setattr("src.sa_native_host._article_scope_decision", lambda msg: {"status": "ok", "allowed": True})
    result = _handle_save_article_content(SimpleNamespace(save_sa_article_with_comments=capture),
        {"article_id": "9500136", "body_markdown": "Retained article", "comments": [], "comment_target_revision": 3})
    assert result["status"] == "ok"
    assert calls[0]["comment_target_revision"] == 3


@pytest.mark.parametrize("legacy", [False, True])
def test_comment_eligibility_snapshots_revision_without_migrating_or_writing(case, legacy):
    backend, _, _ = case
    with store.connect(backend._sa_db) as conn:
        if legacy:
            conn.execute("ALTER TABLE sa_articles DROP COLUMN comment_repair_target_revision")
        before = list(conn.iterdump())
    result = handle_message({"action": "get_article_acquisition_eligibility", "operation": "comments", "article_id": "9500136"})
    assert result["status"] == "ok"
    assert result["allowed"] is True
    assert result["comment_target_revision"] == (0 if legacy else 1)
    with store.connect(backend._sa_db, read_only=True) as conn:
        assert list(conn.iterdump()) == before


@pytest.mark.parametrize("revision", [1.5, 2**53])
def test_comment_eligibility_refuses_invalid_stored_revision(case, revision):
    backend, _, _ = case
    with store.connect(backend._sa_db) as conn:
        conn.execute("UPDATE sa_articles SET comment_repair_target_revision=?", (revision,))
    result = handle_message({"action": "get_article_acquisition_eligibility", "operation": "comments", "article_id": "9500136"})
    assert result["status"] == "deferred"
    assert result["allowed"] is False


def test_manual_recent_combined_save_cannot_remove_durable_history_target(case, tmp_path):
    from src.sa_native_host import _handle_save_article_content
    from src.tools.data_access import DataAccessLayer
    from tests.test_sa_article_body_quality import PROSE
    from tests.test_sa_comment_backfill_backend import scan
    backend, _, _ = case
    scan(backend, "9500136", count=637)
    assert row(backend, "9500136")["comment_recovery_state"] == "repaired"
    revision = request(backend, "9500136", 637)
    decision = handle_message({"action": "get_article_acquisition_eligibility", "operation": "comments", "article_id": "9500136"})
    result = _handle_save_article_content(DataAccessLayer(base_path=tmp_path, backend=backend), {
        "article_id": "9500136", "body_markdown": PROSE, "comments": [comment()],
        "comment_target_revision": decision["comment_target_revision"], "comment_scan_mode": "backfill",
        "comment_scan_stop_reason": "stable_bottom", "comment_scan_stable_bottom_rounds": 5,
        "comment_scan_policy": recent_policy(deferred_historical_controls=2),
    })
    assert result["status"] == "ok"
    assert result["comment_backfill_pending"] is True
    status = handle_message({"action": "get_comment_repair_state", "manual": True})
    assert status["pending_articles"] == 1
    assert status["target"]["target_revision"] == revision
