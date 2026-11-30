"""Offline liveness regressions; never connect to the operator's Gateway."""

import json
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone

import pytest

from tests.fake_ibkr_gateway import SilentGateway
from tests.test_data_scheduler import hermetic, _REAL_JOB_RUNS_LOCAL_STORE
from src.service import data_scheduler as ds
from src import ibkr_gateway_lock as locks


@pytest.mark.parametrize("phase", ["qualification", "history"])
@pytest.mark.parametrize("partial", [False, True])
def test_real_ib_request_to_silent_fake_gateway_is_bounded(phase, partial):
    script = '''
import json, sys
from datetime import date
from ib_insync import Stock
from data_sources.ibkr_source import IBKRDataSource, IBKRPriceDataError
source = IBKRDataSource(host="127.0.0.1", port=int(sys.argv[1]), client_id=997, timeout=1)
source.request_timeout = 0.05
source.REQUEST_DELAY = 0
try:
    assert source.connect(), "fake_gateway_handshake_failed"
    if sys.argv[2] == "history":
        async def qualified(*contracts):
            return [Stock("TEST", "SMART", "USD", conId=123)]
        source._ib.qualifyContractsAsync = qualified
    try:
        source.fetch_historical_intraday(["TEST"], date(2026,9,3), date(2026,9,3))
    except IBKRPriceDataError as exc:
        print(json.dumps({"error_code":exc.error_code}))
finally:
    source.disconnect()
'''
    with SilentGateway(partial=partial) as gateway:
        started = time.monotonic()
        try:
            process = subprocess.run([sys.executable, "-c", script, str(gateway.port), phase],
                                     capture_output=True, text=True, timeout=3)
        except subprocess.TimeoutExpired:
            pytest.fail("silent IB request outlived its request budget")
        assert gateway.error is None
        assert process.returncode == 0, process.stderr
        assert time.monotonic() - started < 2.5
        assert json.loads(process.stdout)["error_code"] == {
            "qualification": "ibkr_contract_qualification_timeout",
            "history": "ibkr_historical_data_request_timeout",
        }[phase]
        assert gateway.requests.count(9 if phase == "qualification" else 20) == 2
        assert gateway.disconnected.wait(1)


def test_whole_worker_timeout_preserves_safe_phase_and_reaps_child(hermetic):
    hermetic.set_setting("schedule.ibkr_prices.job_timeout_seconds", "1")
    script = '''
import json, sys, time
print("ARKSCOPE_PRICE_PROGRESS "+json.dumps({"stage":"history","done":1,"total":2,"current":"AAPL"}),file=sys.stderr,flush=True)
time.sleep(5)
'''
    started = time.monotonic()
    result = ds._run_sanitized_prices_worker_subprocess([sys.executable, "-c", script])
    assert time.monotonic() - started < 3
    assert result["returncode"] != 0
    assert result["payload"]["error_code"] == "price_collection_timeout"
    assert result["payload"]["counts_confirmed"] is False
    assert result["payload"]["progress"] == {"stage":"history", "done":1, "total":2, "current":"AAPL"}


def test_gateway_busy_writes_audit_without_overwriting_prior_outcome(hermetic, monkeypatch):
    monkeypatch.setattr("src.service.job_runs_store.JobRunsLocalStore", _REAL_JOB_RUNS_LOCAL_STORE)
    ds._state_store().record_outcome("ibkr_news", status="succeeded", result={"status":"succeeded"})
    owner = {"source":"ibkr_prices", "job_name":"collect.ibkr_prices", "started_at":"2026-10-03T03:51:58+00:00", "run_id":33312}
    with locks.ibkr_gateway_lock(timeout=0.1):
        locks.IBKR_FILE_LOCK.set_owner(owner)
        monkeypatch.setattr(ds, "_IBKR_LOCK_TIMEOUT_S", 0.01)
        result = ds.run_source("ibkr_news")
    assert result["status"] == "skipped"
    assert result["reason_code"] == "ibkr_gateway_busy"
    assert result["blocked_by"]["job_name"] == "collect.ibkr_prices"
    store = _REAL_JOB_RUNS_LOCAL_STORE(hermetic.db_path)
    row = store.list_runs(job_name="collect.ibkr_news", limit=1)[0]
    assert row["status"] == "deferred"
    assert row["result"]["blocked_by"]["run_id"] == 33312
    assert ds._state_store().get("ibkr_news")["last_status"] == "succeeded"
    assert not ds._IBKR_LOCK.locked()
    assert locks.IBKR_FILE_LOCK.read_owner() is None


@pytest.mark.parametrize("contention", ["thread", "file"])
def test_production_gateway_admission_is_nonblocking_and_retries_after_sixty_seconds(
    hermetic, monkeypatch, contention,
):
    from src.news_normalized.routing import NewsWriteMode, NewsWriteRoute

    # Validate the actual policy before attempting contention, so a changed
    # production timeout fails immediately instead of hanging the test runner.
    assert ds._IBKR_LOCK_TIMEOUT_S == 0
    monkeypatch.setattr("src.service.job_runs_store.JobRunsLocalStore", _REAL_JOB_RUNS_LOCAL_STORE)
    monkeypatch.setattr(ds, "_read_news_write_route_for_scheduler",
                        lambda source: NewsWriteRoute(mode=NewsWriteMode.NORMALIZED, reason="test"))
    monkeypatch.setattr(ds, "_run_sanitized_json_subprocess",
                        lambda argv: pytest.fail("busy admission must not start a provider worker"))
    ds.set_source_config("ibkr_news", enabled=True, interval_minutes=120)
    ds._state_store().record_outcome("ibkr_news", status="succeeded", result={"status":"succeeded"})
    blocker = locks.FileLock("ibkr_gateway")
    assert blocker.acquire()
    blocker.set_owner({"source":"ibkr_prices", "job_name":"collect.ibkr_prices",
                       "started_at":"2026-10-03T03:51:58+00:00", "run_id":33312})
    thread_held = False
    try:
        if contention == "thread":
            thread_held = ds._IBKR_LOCK.acquire(False)
            assert thread_held
        before = datetime.now(timezone.utc)
        started = time.monotonic()
        result = ds.run_source("ibkr_news", "scheduler")
        elapsed = time.monotonic() - started
        after = datetime.now(timezone.utc)
        assert elapsed < 1
        assert result["status"] == "skipped" and result["reason_code"] == "ibkr_gateway_busy"
        assert result["blocked_by"]["run_id"] == 33312
        row = _REAL_JOB_RUNS_LOCAL_STORE(hermetic.db_path).list_runs(job_name="collect.ibkr_news", limit=1)[0]
        assert row["status"] == "deferred" and row["trigger_source"] == "scheduler"
        assert row["result"]["reason_code"] == "ibkr_gateway_busy"
        retry_at = ds._IBKR_ADMISSION_RETRY_AT["ibkr_news"]
        assert before + timedelta(seconds=60) <= retry_at <= after + timedelta(seconds=60)
        assert ds._is_due("ibkr_news", retry_at - timedelta(seconds=1)) is False
        assert ds._is_due("ibkr_news", retry_at) is True
        assert ds._state_store().get("ibkr_news")["last_status"] == "succeeded"
    finally:
        if thread_held:
            ds._IBKR_LOCK.release()
        blocker.release()
    assert not ds._IBKR_LOCK.locked()
    assert not ds._SOURCE_LOCKS["ibkr_news"].locked()
    assert ds._SOURCE_FLOCKS["ibkr_news"].acquire()
    ds._SOURCE_FLOCKS["ibkr_news"].release()


def test_price_watchdog_configuration_is_strict_and_source_specific(hermetic):
    assert ds.source_config("ibkr_prices")["job_timeout_seconds"] == 1800
    assert ds.set_source_config("ibkr_prices", job_timeout_seconds=720)["job_timeout_seconds"] == 720
    for value in (0, -1, True, 1.5, 86401):
        with pytest.raises(ValueError):
            ds.set_source_config("ibkr_prices", enabled=True, job_timeout_seconds=value)
    assert ds.source_config("ibkr_prices")["enabled"] is False
    with pytest.raises(ValueError):
        ds.set_source_config("ibkr_news", job_timeout_seconds=720)


def test_price_stale_marker_uses_its_watchdog_threshold(hermetic):
    ds.set_source_config("ibkr_prices", job_timeout_seconds=600)
    ds._state_store().record_attempt("ibkr_prices", datetime.now(timezone.utc)-timedelta(seconds=310))
    assert ds._SOURCE_LOCKS["ibkr_prices"].acquire(False)
    try:
        state = ds.status_snapshot()["ibkr_prices"]["durable_state"]
        assert state["running_for_seconds"] >= 310
        assert state["running_stale"] is True
    finally:
        ds._SOURCE_LOCKS["ibkr_prices"].release()


def test_watchdog_releases_all_locks_and_following_fake_news_run_succeeds(hermetic, monkeypatch):
    from src.news_normalized.routing import NewsWriteMode, NewsWriteRoute
    from data_sources.ibkr_source import IBKRDataSource

    monkeypatch.setattr("src.service.job_runs_store.JobRunsLocalStore", _REAL_JOB_RUNS_LOCAL_STORE)
    monkeypatch.setattr(ds, "_resolve_price_scope", lambda: ["TEST"])
    monkeypatch.setattr(ds, "_read_news_write_route_for_scheduler",
                        lambda source: NewsWriteRoute(mode=NewsWriteMode.NORMALIZED, reason="test"))
    hermetic.set_setting("schedule.ibkr_prices.job_timeout_seconds", "1")
    script = '''
import sys
from datetime import date
from data_sources.ibkr_source import IBKRDataSource
from src.price_progress import PriceProgress
p=PriceProgress(1)
s=IBKRDataSource(host='127.0.0.1',port=int(sys.argv[1]),client_id=997,timeout=1,request_timeout=30)
s.price_progress_cb=p.stage
s.REQUEST_DELAY=0
assert s.connect()
s.fetch_historical_intraday(['TEST'],date(2026,9,3),date(2026,9,3))
'''
    helper = ds._run_sanitized_prices_worker_subprocess
    with SilentGateway() as gateway:
        monkeypatch.setattr(ds, "_run_sanitized_prices_worker_subprocess",
                            lambda argv: helper([sys.executable, "-c", script, str(gateway.port)]))
        started = time.monotonic()
        result = ds.run_source("ibkr_prices")
        assert time.monotonic() - started < 3
        assert result["status"] == "failed" and result["error"] == "price_collection_timeout"
        assert result["collect"]["progress"]["stage"] == "qualification"
        assert result["collect"]["tickers_scanned"] == 0
        assert gateway.disconnected.wait(1)
    assert not ds._IBKR_LOCK.locked()
    assert not ds._SOURCE_LOCKS["ibkr_prices"].locked()
    assert ds._IBKR_FLOCK.read_owner() is None
    assert ds._SOURCE_FLOCKS["ibkr_prices"].acquire()
    ds._SOURCE_FLOCKS["ibkr_prices"].release()
    with SilentGateway() as gateway:
        def fake_news(argv):
            source = IBKRDataSource(host="127.0.0.1", port=gateway.port, client_id=998, timeout=1)
            try:
                assert source.connect()
            finally:
                source.disconnect()
            return {"returncode":0, "payload":{"status":"succeeded"}}

        monkeypatch.setattr(ds, "_run_sanitized_json_subprocess", fake_news)
        assert ds.run_source("ibkr_news")["status"] == "succeeded"
        assert gateway.disconnected.wait(1)
    rows = _REAL_JOB_RUNS_LOCAL_STORE(hermetic.db_path).list_runs(job_name="collect.ibkr_prices", limit=1)
    assert rows[0]["status"] == "failed" and rows[0]["error"] == "price_collection_timeout"
    assert rows[0]["result"]["collect"]["progress"]["stage"] == "qualification"
    assert ds.status_snapshot()["ibkr_prices"]["progress"] is None


def test_schedule_timeout_route_validates_before_any_setting_write(hermetic, monkeypatch):
    from fastapi import HTTPException
    from pydantic import ValidationError
    from src.api.routes import schedule

    permissions = []
    monkeypatch.setattr(schedule, "require_profile_state_write", lambda *args: permissions.append(args))
    for invalid in (0, -1, 1.5, True, "1800", 86401):
        with pytest.raises(ValidationError):
            schedule.ScheduleUpdate(enabled=True, job_timeout_seconds=invalid)
    with pytest.raises(HTTPException):
        schedule.put_schedule("ibkr_news", schedule.ScheduleUpdate(enabled=True, job_timeout_seconds=720))
    assert permissions == [] and ds.source_config("ibkr_news")["enabled"] is False
    result = schedule.put_schedule("ibkr_prices", schedule.ScheduleUpdate(job_timeout_seconds=720))
    assert result["job_timeout_seconds"] == 720
    assert result["enabled"] is False


@pytest.mark.parametrize("source,interval", [("ibkr_news", 120), ("ibkr_prices", 720)])
def test_busy_scheduled_admission_retries_without_losing_configured_cadence(hermetic, monkeypatch, source, interval):
    clock = [datetime(2026, 10, 3, 12, tzinfo=timezone.utc)]

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0]

    monkeypatch.setattr(ds, "datetime", Clock)
    ds.set_source_config(source, enabled=True, interval_minutes=interval)
    ds._LAST_ATTEMPT[source] = clock[0] - timedelta(days=1)
    ds.record_ibkr_busy(source, "scheduler")
    assert ds._is_due(source, clock[0] + timedelta(seconds=59)) is False
    assert ds._is_due(source, clock[0] + timedelta(seconds=60)) is True
    ds._record_result({"source": source, "status": "skipped", "skip_kind": "market_writer_backpressure"})
    assert ds._is_due(source, clock[0] + timedelta(seconds=60)) is True
    clock[0] += timedelta(seconds=60)
    ds.record_ibkr_busy(source, "scheduler")
    assert ds._is_due(source, clock[0] + timedelta(seconds=59)) is False
    assert ds._SOURCE_LOCKS[source].acquire(False)
    try:
        assert ds._is_due(source, clock[0] + timedelta(seconds=61)) is False
    finally:
        ds._SOURCE_LOCKS[source].release()


def test_manual_busy_admission_does_not_accelerate_scheduled_collection(hermetic):
    now = datetime.now(timezone.utc)
    ds.set_source_config("ibkr_news", enabled=True, interval_minutes=120)
    ds._LAST_ATTEMPT["ibkr_news"] = now - timedelta(minutes=1)
    ds.record_ibkr_busy("ibkr_news", "api")
    assert ds._IBKR_ADMISSION_RETRY_AT == {}
    assert ds._is_due("ibkr_news", now + timedelta(minutes=2)) is False


def test_restart_does_not_turn_busy_audit_into_full_interval_wait(hermetic, monkeypatch):
    monkeypatch.setattr("src.service.job_runs_store.JobRunsLocalStore", _REAL_JOB_RUNS_LOCAL_STORE)
    now = datetime.now(timezone.utc)
    ds.set_source_config("ibkr_news", enabled=True, interval_minutes=120)
    ds.record_ibkr_busy("ibkr_news", "scheduler")
    ds._IBKR_ADMISSION_RETRY_AT.clear()
    ds._LAST_ATTEMPT.clear()
    ds._seed_from_local_job_history(("ibkr_news",))
    assert ds._is_due("ibkr_news", now + timedelta(seconds=62)) is True


def test_real_admission_clears_busy_retry_and_restores_interval(hermetic, monkeypatch):
    from tests.test_data_scheduler import _scheduled_price_payload

    ds.set_source_config("ibkr_prices", enabled=True, interval_minutes=720)
    ds.record_ibkr_busy("ibkr_prices", "scheduler")
    monkeypatch.setattr(ds, "_run_sanitized_prices_worker_subprocess",
                        lambda argv: {"returncode": 0, "payload": _scheduled_price_payload()})
    assert ds.run_source("ibkr_prices")["status"] == "succeeded"
    assert ds._IBKR_ADMISSION_RETRY_AT == {}
    attempted = ds._LAST_ATTEMPT["ibkr_prices"]
    assert ds._is_due("ibkr_prices", attempted + timedelta(minutes=2)) is False
    assert ds._is_due("ibkr_prices", attempted + timedelta(minutes=720)) is True


@pytest.mark.parametrize("previous_job", ["collect.ibkr_news", "daily_update.ibkr_news"])
def test_restart_ignores_manual_busy_audit_and_retains_real_history(hermetic, monkeypatch, previous_job):
    from src.service import job_runs_store

    monkeypatch.setattr(job_runs_store, "JobRunsLocalStore", _REAL_JOB_RUNS_LOCAL_STORE)
    now = datetime.now(timezone.utc)
    completed = (now - timedelta(minutes=10)).replace(microsecond=0)
    store = _REAL_JOB_RUNS_LOCAL_STORE(hermetic.db_path)
    with monkeypatch.context() as clock:
        clock.setattr(job_runs_store, "_now_iso", lambda: completed.isoformat())
        run = store.create_run(previous_job, trigger_source="scheduler")
        assert store.finish_run(run, status="succeeded", result={})
    ds.set_source_config("ibkr_news", enabled=True, interval_minutes=120)
    ds.record_ibkr_busy("ibkr_news", "api")
    assert store.latest_runs_by_name()["collect.ibkr_news"]["status"] == "deferred"
    ds._LAST_ATTEMPT.clear()
    ds._seed_from_local_job_history(("ibkr_news",))
    assert ds._IBKR_ADMISSION_RETRY_AT == {}
    assert ds._LAST_ATTEMPT["ibkr_news"] == completed
    assert ds._is_due("ibkr_news", now + timedelta(seconds=62)) is False
