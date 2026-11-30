"""Private pre-validation artifacts and truthful failed-stage accounting."""

import hashlib
import json

import pytest

from tests.test_sa_article_review_dossiers import assets
from tests.test_sa_article_review_trial_real import (
    MODEL_MARKER, SDKPeer, attempts, configured, prepared_input, report_row, run,
)
from tools.dev.sa_review_trial import diagnostics
from src.sa.article_review_diagnostics import DiagnosticSummary


def artifact(case, attempt):
    reference = attempt["diagnostic_artifact"]
    path = case.ledger.root / reference["path"]
    data = path.read_bytes()
    assert hashlib.sha256(data).hexdigest() == reference["sha256"]
    assert len(data) == reference["bytes"]
    assert path.stat().st_mode & 0o777 == 0o600
    return json.loads(data)


def test_decode_failure_keeps_raw_answer_usage_and_safe_report(tmp_path, assets):
    case = configured(tmp_path, prepared_input(assets))

    def invalid(key, wire):
        if key == "P1/A0001":
            wire["unexpected"] = "PRIVATE-INVALID-ANSWER-CANARY"

    peer = SDKPeer(case.inputs, mutate_wire=invalid)
    with case.runner:
        notes = run(case, peer)
    attempt = attempts(case)["P1/A0001"]
    assert attempt["status"] == "failed" and attempt["result"] is None
    assert attempt["input_tokens"] == 123 and attempt["output_tokens"] == 45
    private = artifact(case, attempt)
    assert "PRIVATE-INVALID-ANSWER-CANARY" in json.dumps(private)
    assert attempt["diagnostics"]["issues"]
    detail = report_row(case, notes)["stage_details"]["A0001"]
    assert detail["diagnostics"] == attempt["diagnostics"]
    assert detail["diagnostic_artifact"] == attempt["diagnostic_artifact"]
    assert "PRIVATE-INVALID-ANSWER-CANARY" not in json.dumps(detail)
    assert MODEL_MARKER not in json.dumps(detail)
    assert len(peer.requests) == 3


def test_semantic_failure_keeps_original_reason_and_canonical_answer(tmp_path, assets):
    case = configured(tmp_path, prepared_input(assets, partial=True))

    def invalid(key, wire):
        if key == "P1/B0001":
            wire["event_gap_assessments"] = []

    peer = SDKPeer(case.inputs, mutate_wire=invalid)
    with case.runner:
        notes = run(case, peer)
    attempt = attempts(case)["P1/B0001"]
    assert attempt["status"] == "failed"
    codes = [issue["reason_code"] for issue in attempt["diagnostics"]["issues"]]
    assert "comparison_gap_coverage" in codes
    assert DiagnosticSummary.model_validate(attempt["failure"]["diagnostics"]) == DiagnosticSummary.model_validate(
        attempt["diagnostics"])
    assert any(row["kind"] == "canonical_result" for row in artifact(case, attempt)["snapshots"])
    detail = report_row(case, notes)["stage_details"]["B0001"]
    assert detail["diagnostics"]["comparison_kind"] == "event"
    assert detail["diagnostics"]["candidate_count"] == 2
    assert MODEL_MARKER not in json.dumps(detail)


def test_diagnostic_storage_failure_closes_before_next_dispatch(tmp_path, assets, monkeypatch):
    case = configured(tmp_path, prepared_input(assets))
    peer = SDKPeer(case.inputs)

    def fail(*args, **kwargs):
        raise ValueError("trial_diagnostic_write_failed")

    monkeypatch.setattr(diagnostics, "persist_diagnostics", fail)
    with pytest.raises(ValueError, match="^trial_diagnostic_write_failed$"):
        with case.runner:
            run(case, peer)
    grant = case.ledger.read()["grants"][case.auth.id]
    assert grant["status"] == "closed" and grant["reason"] == "diagnostic_write_failed"
    attempt = grant["attempts"]["P1/A0001"]
    assert attempt["status"] == "interrupted" and attempt["evidence"] is None
    assert attempt["reason"] == "trial_diagnostic_write_failed"
    assert attempt["input_tokens"] == 123
    assert len(peer.requests) == 1


def test_success_keeps_safe_metadata_without_private_answer_in_report(tmp_path, assets):
    case = configured(tmp_path, prepared_input(assets))
    peer = SDKPeer(case.inputs)
    with case.runner:
        notes = run(case, peer)
    for attempt in attempts(case).values():
        assert attempt["status"] == "validated"
        assert artifact(case, attempt)["summary"] == attempt["diagnostics"]
    report = report_row(case, notes)
    assert all(detail["diagnostics"]["observed_models"] == ["gpt-6-luna"]
               for detail in report["stage_details"].values())
    assert MODEL_MARKER not in json.dumps(report)


def test_delivery_correction_persisted_in_stage_artifact_and_report(tmp_path, assets):
    case = configured(tmp_path, prepared_input(assets))

    def omit_optional_evidence(key, wire):
        if key == "P1/B0001":
            for row in wire["alternatives"]:
                assert row["assessment"] == "insufficient"
                row["additional_evidence"] = []

    peer = SDKPeer(case.inputs, mutate_wire=omit_optional_evidence)
    with case.runner:
        notes = run(case, peer)
    attempt = attempts(case)["P1/B0001"]
    assert attempt["status"] == "validated"
    expected = [dict(kind="alternative_evidence_optional", loc=f"alternatives.{i}.additional_evidence")
                for i in range(2)]
    assert attempt["diagnostics"]["corrections"] == expected
    assert artifact(case, attempt)["summary"]["corrections"] == expected
    detail = report_row(case, notes)["stage_details"]["B0001"]
    assert detail["diagnostics"]["corrections"] == expected
    assert len(peer.requests) == 4
    assert MODEL_MARKER not in json.dumps(detail)
