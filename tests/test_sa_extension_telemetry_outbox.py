"""Bounded, idempotent browser telemetry outbox contract."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / "tests" / "js" / "run_sa_extension_telemetry_fixture.mjs"
PROTOCOL = ROOT / "extensions" / "sa_alpha_picks" / "extension_run_protocol.js"
TELEMETRY = ROOT / "extensions" / "sa_alpha_picks" / "extension_telemetry.js"
FIXTURE = ROOT / "tests" / "fixtures" / "sa_extension" / "run_outcomes.json"


def _run(scenario: str) -> dict:
    completed = subprocess.run(
        ["node", str(RUNNER), str(PROTOCOL), str(TELEMETRY), str(FIXTURE), scenario],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(completed.stdout)


def replay_event(tmp_path, event):
    fixture = tmp_path / "telemetry-event.json"
    fixture.write_text(json.dumps(event), encoding="utf-8")
    completed = subprocess.run(
        ["node", str(RUNNER), str(PROTOCOL), str(TELEMETRY), str(fixture), "event_roundtrip"],
        cwd=ROOT, check=True, capture_output=True, text=True, timeout=20,
    )
    return json.loads(completed.stdout)


def repair_event(state):
    from tests.test_sa_comment_repair_protocol import payload

    result = payload(traversal_terminal=state == "complete",
                     stop_reason="stable_bottom" if state == "complete" else "timeout")
    if state == "partial":
        result["phases"]["extraction"] = {"state":"deferred", "reason_code":"comment_backfill_pending"}
        result["comment_progress"] = {"pending_articles":1, "net_new_comments":3, "stop_reasons":["timeout"]}
    elif state == "failed":
        result["phases"] = {
            "extraction":{"state":"failed", "reason_code":"comment_scan_failed", "error_type":"TypeError"},
            "persistence":{"state":"skipped", "reason_code":"upstream_failed"},
        }
        result["comment_repair"].update(stage="extension_runtime", stop_reason="unknown", error_type="TypeError")
    return {"client_event_id":"evt-repair-" + state, "started_at":"2026-10-03T00:00:00Z",
            "finished_at":"2026-10-03T00:04:00Z", "result":result}


@pytest.mark.parametrize("state,outcome", [("complete","complete"), ("partial","deferred"), ("failed","failed")])
def test_comment_repair_evidence_survives_queue_delivery_and_worker_restart(tmp_path, state, outcome):
    from src.sa.extension_run_protocol import derive_run_result

    event = repair_event(state)
    result = replay_event(tmp_path, event)
    assert result["submitted"]["delivery"] == "pending"
    assert len(result["delivered"]) == 2
    assert result["queue"] == []
    assert result["flushed"][0]["delivery"] == "persisted"
    for record in [*result["pending"], *result["delivered"]]:
        assert record["result"].get("comment_repair") == event["result"]["comment_repair"]
        assert derive_run_result(record["result"])["derived_outcome"] == outcome
    for summary in (result["pendingSummary"], result["summary"]):
        assert summary.get("comment_repair") == event["result"]["comment_repair"]
        assert summary["derived_outcome"] == outcome
    assert result["delivered"][0] == result["delivered"][1]


@pytest.mark.parametrize("change", [
    {"secret":"must-not-pass"}, {"error_type":"Bearer secret"},
    {"traversal_terminal":True, "stop_reason":"timeout"}, {"loaded_comments":-1},
])
def test_outbox_rejects_invalid_repair_evidence_instead_of_dropping_it(tmp_path, change):
    event = repair_event("partial")
    event["result"]["comment_repair"].update(change)
    result = replay_event(tmp_path, event)
    assert result["submitted"]["reason_code"] == "invalid_extension_event"
    assert result["delivered"] == result["pending"] == result["queue"] == []


def test_outbox_wait_without_attempt_does_not_fabricate_repair_evidence(tmp_path):
    event = repair_event("partial")
    event["result"] = {"schema_version":2, "operation":"alpha_picks_comment_repair", "mode":"scheduled",
        "phases":{name:{"state":"deferred", "reason_code":"waiting_for_routine_window"}
                  for name in ("extraction", "persistence")}, "item_outcomes":[]}
    result = replay_event(tmp_path, event)
    assert result["summary"]["derived_outcome"] == "deferred"
    assert "comment_repair" not in result["summary"]
    assert all("comment_repair" not in record["result"] for record in result["delivered"])


def test_outbox_commits_record_before_native_delivery():
    result = _run("commit_before_delivery")
    assert result["order"][0] == "set"
    assert result["order"].index("set") < result["order"].index("deliver")
    assert result["queueLengthAtDelivery"] == 1
    assert result["result"]["delivery"] == "persisted"
    assert result["queue"] == []


def test_acquisition_identity_is_frozen_and_replayed_after_worker_restart():
    result = _run("acquisition_identity")
    assert len(result["delivered"]) == 2
    assert result["delivered"][0]["acquisition"] == result["original"]
    assert result["delivered"][1]["acquisition"] == result["original"]
    assert result["queue"] == []


def test_persisted_delivery_removes_only_the_matching_event():
    result = _run("remove_matching_only")
    assert [row["client_event_id"] for row in result["queue"]] == ["evt-second"]
    assert result["summary"]["client_event_id"] == "evt-second"
    assert result["summary"]["audit_state"] == "pending"


def test_sidecar_unavailable_keeps_a_pending_record():
    result = _run("sidecar_unavailable")
    assert result["result"] == {
        "client_event_id": "evt-pending",
        "delivery": "pending",
        "reason_code": "sidecar_unavailable",
        "run_id": None,
    }
    assert [row["client_event_id"] for row in result["queue"]] == ["evt-pending"]
    assert result["summary"]["audit_state"] == "pending"


def test_duplicate_flush_reuses_the_same_client_event_id():
    result = _run("duplicate_retry")
    assert result["ids"] == ["evt-duplicate", "evt-duplicate"]
    assert result["queue"] == []


def test_startup_popup_open_and_next_job_share_one_serialized_flush():
    result = _run("serialized_flush")
    assert result == {"deliveries": 1, "queue": []}


def test_outbox_count_and_total_byte_bounds_evict_oldest_and_surface_loss():
    result = _run("count_and_bytes")
    assert [row["client_event_id"] for row in result["countQueue"]] == [
        "evt-count-2",
        "evt-count-3",
    ]
    assert result["countState"]["evicted_count"] == 1
    assert result["countState"]["reason_code"] == "count_limit"
    assert result["byteQueue"] == []
    assert result["byteState"]["evicted_count"] == 1
    assert result["byteState"]["reason_code"] == "total_byte_limit"


def test_outbox_age_bound_evicts_expired_and_surfaces_the_loss():
    result = _run("age_bound")
    assert [row["client_event_id"] for row in result["queue"]] == ["evt-current"]
    assert result["state"]["evicted_count"] == 1
    assert result["state"]["reason_code"] == "age_limit"


def test_oversize_storage_failure_or_event_conflict_is_visible_and_never_persisted():
    result = _run("unavailable_cases")
    assert result["oversize"]["delivery"] == "unavailable"
    assert result["oversize"]["reason_code"] == "record_too_large"
    assert result["oversizeQueue"] == []
    assert result["storageFailure"]["delivery"] == "unavailable"
    assert result["storageFailure"]["reason_code"] == "storage_unavailable"
    assert result["storageQueue"] == []
    assert result["conflict"]["delivery"] == "unavailable"
    assert result["conflict"]["reason_code"] == "event_conflict"
    assert result["conflictQueue"] == []
    assert result["conflictSummary"]["audit_state"] == "unavailable"
    assert result["conflictSummary"]["audit_reason_code"] == "event_conflict"
