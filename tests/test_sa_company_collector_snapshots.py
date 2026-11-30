"""Collector readers must not combine ledger rows from different commits."""

from contextlib import closing
import json
import sqlite3

import pytest

from src.sa.company_collector import CompanyCollector
from tests.test_sa_acquisition_authority import activate, begin, call, navigation


READERS = ("public_status", "status", "validate", "reconcile_task", "verify_receipt")


@pytest.fixture
def snapshot_authority(tmp_path):
    obj = CompanyCollector(tmp_path / "control.db", clock=lambda: 100000.)
    activate(obj)
    # Let an independent writer commit while the read snapshot stays open.
    with closing(sqlite3.connect(obj.path)) as conn:
        assert conn.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
    first = begin(obj)
    finished = call(obj, "finish_task", token=first["token"], generation=1,
                    cleanup_confirmed=True, result={"status": "ok"})
    assert finished["status"] == "ok", finished
    permit = begin(obj, request_id="snapshot-reader")
    assert permit["status"] == "ok", permit
    return obj, permit, finished["acquisition"]


@pytest.fixture
def interleave_write(monkeypatch, snapshot_authority):
    obj, _, _ = snapshot_authority
    connect = sqlite3.connect

    def schedule(prefix, write):
        results = []

        def instrument_connect(database, *args, **kwargs):
            conn = connect(database, *args, **kwargs)
            if database == obj.path.resolve().as_uri() + "?mode=ro":
                def trace(statement):
                    if statement.startswith(prefix) and not results:
                        # Trace callback exceptions are swallowed by SQLite.
                        # Record first, then assert the real writer result outside.
                        results.append(None)
                        results[0] = write()
                conn.set_trace_callback(trace)
            return conn

        monkeypatch.setattr(sqlite3, "connect", instrument_connect)
        return results

    return schedule


def read(obj, reader, permit, receipt):
    if reader == "public_status":
        return obj.public_status()
    if reader == "verify_receipt":
        return obj.verify_receipt(receipt, {
            "operation": "market_news_sync", "mode": "quick", "derived_outcome": "complete",
        })
    return call(obj, reader, token=permit["token"], generation=1,
                ledger_id=permit["ledger_id"], request_id="snapshot-reader")


@pytest.mark.parametrize("reader", READERS)
def test_reader_keeps_one_snapshot_when_navigation_commits(
    snapshot_authority, interleave_write, reader,
):
    obj, permit, receipt = snapshot_authority
    writer = CompanyCollector(obj.path, clock=obj.clock)
    writes = interleave_write("SELECT count(*) FROM acquisition_navigations",
                              lambda: navigation(writer, permit))

    result = read(obj, reader, permit, receipt)

    assert len(writes) == 1 and writes[0]["status"] == "ok", writes
    assert writes[0]["allowed"] is True
    if reader == "verify_receipt":
        assert result is True
    else:
        assert result["status"] == "ok", result
        if reader == "public_status":
            assert result["unfinished_task"]["navigation_attempt_count"] == 0
        else:
            assert result["active"]["task_id"] == permit["task_id"]
            assert result["active"]["navigation_attempt_count"] == 0
            assert result["navigation_attempts"] == 0
            if reader == "reconcile_task":
                assert result["pending_task"]["state"] == "active"
    after = call(obj, "status")
    assert after["status"] == "ok", after
    assert after["navigation_attempts"] == 1
    assert after["active"]["navigation_attempt_count"] == 1


def test_reconciliation_keeps_snapshot_through_task_lookup(snapshot_authority, interleave_write):
    obj, permit, receipt = snapshot_authority
    writer = CompanyCollector(obj.path, clock=obj.clock)
    writes = interleave_write(
        "SELECT payload, finished_at, receipt FROM acquisition_tasks WHERE request_id=",
        lambda: call(writer, "finish_task", token=permit["token"], generation=1,
                     cleanup_confirmed=True, result={"status": "ok"}),
    )

    result = read(obj, "reconcile_task", permit, receipt)

    assert len(writes) == 1 and writes[0]["status"] == "ok", writes
    assert result["status"] == "ok", result
    assert result["active"]["task_id"] == permit["task_id"]
    assert result["pending_task"]["task_id"] == permit["task_id"]
    assert result["pending_task"]["state"] == "active"
    after = read(obj, "reconcile_task", permit, receipt)
    assert after["status"] == "ok", after
    assert after["active"] is None
    assert after["pending_task"]["state"] == "terminal"


@pytest.mark.parametrize("reader", READERS)
def test_reader_still_rejects_actual_ledger_count_mismatch(snapshot_authority, reader):
    obj, permit, receipt = snapshot_authority
    with closing(sqlite3.connect(obj.path)) as conn:
        state = json.loads(conn.execute("SELECT payload FROM company_collector WHERE id=1").fetchone()[0])
        state["navigation_attempts"] += 1
        conn.execute("UPDATE company_collector SET payload=? WHERE id=1", (json.dumps(state),))
        conn.commit()

    result = read(obj, reader, permit, receipt)

    if reader == "verify_receipt":
        assert result is False
    else:
        assert result == {"status": "error", "error_code": "sa_company_collector_unavailable"}
