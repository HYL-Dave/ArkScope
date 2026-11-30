"""Only independent answer failures are allowed to continue without a streak cap."""

import pytest

from tests.test_sa_article_review_dossiers import assets
from tests.test_sa_article_review_trial_real import SDKPeer, attempts, configured, prepared_input, run
from tools.dev.sa_review_trial import controller
from tools.dev.sa_review_trial.failure_policy import row_stop


def failed(detail=None, *, kind="response_structure", ordinal=1, http_status=None):
    return dict(row_id="P1", ordinal=ordinal, status="failed", reason="trial_transport_failed",
        failure=dict(kind=kind, detail=detail, http_status=http_status))


@pytest.mark.parametrize("detail", ["compact_reference_invalid", "compact_cross_article_reference",
    "delivery_quote_missing", "canonical_schema", "json_invalid", "anthropic_text_json_multiple"])
def test_content_failures_do_not_exhaust_transport_streak(detail):
    grant = dict(attempts={f"P1/A{i}": failed(detail, ordinal=i) for i in range(4)})
    controller._check_row_failures(grant, "P1")


@pytest.mark.parametrize("failure", [failed(kind="network"), failed(kind="timeout"),
    failed(kind="http", http_status=503)])
def test_three_transient_transport_failures_still_stop(failure):
    grant = dict(attempts={f"P1/A{i}": {**failure, "ordinal": i} for i in range(3)})
    with pytest.raises(ValueError, match="^trial_row_failure_limit$"):
        controller._check_row_failures(grant, "P1")


@pytest.mark.parametrize("failure", [failed("model_mismatch"), failed("transport_secret"),
    failed("sdk_response_validation"), failed(kind="cleanup"), failed(kind="local_admission"),
    failed(kind="http", http_status=401), failed(kind="http", http_status=429),
    failed("claude_rate_limited", kind="provider")])
def test_noncontent_safety_failure_does_not_dispatch_another_article(failure):
    with pytest.raises(ValueError, match="^trial_row_safety_stop$"):
        controller._check_row_failures(dict(attempts={"P1/A1": failure}), "P1")


def test_four_bad_independent_answers_are_all_observed_without_retry(tmp_path, assets):
    case = configured(tmp_path, prepared_input(assets, layout="independent", count=4))

    def invalid(key, wire):
        wire["unknown_model_field"] = True

    peer = SDKPeer(case.inputs, mutate_wire=invalid)
    with case.runner:
        notes = run(case, peer)
    assert [key for key, _ in peer.requests] == [f"P1/A{i:04}" for i in range(1, 5)]
    assert len(attempts(case)) == 4
    assert all(value["status"] == "failed" for value in attempts(case).values())
    assert set(notes) == {f"P1/B{i:04}" for i in range(1, 5)}
    assert all(value["reason_code"] == "trial_dependency_unavailable" for value in notes.values())


def test_streak_uses_terminal_order_and_stays_stopped_after_late_success():
    records = {"a": {**failed(kind="network", ordinal=1), "completion_ordinal": 2},
        "b": {**failed(kind="network", ordinal=2), "completion_ordinal": 3},
        "c": dict(row_id="P1", ordinal=3, completion_ordinal=1, status="validated"),
        "d": {**failed(kind="network", ordinal=4), "completion_ordinal": 4}}
    assert row_stop(records, "P1")["reason_code"] == "trial_row_failure_limit"
    records["e"] = dict(row_id="P1", ordinal=5, completion_ordinal=5, status="validated")
    assert row_stop(records, "P1")["reason_code"] == "trial_row_failure_limit"


@pytest.mark.parametrize("source_reason", ["comparison_dossier_stale", "comparison_body_integrity",
    "comparison_gap_provenance", "comparison_dossier_incomplete"])
def test_source_integrity_failure_is_not_an_answer_error(source_reason):
    attempt = failed(kind="response_validation")
    attempt["failure"]["diagnostics"] = dict(issues=[dict(phase="semantic_validation", loc="",
        type="validation", reason_code=source_reason)])
    assert row_stop({"a": attempt}, "P1")["reason_code"] == "trial_row_safety_stop"


def test_secret_detail_overrides_an_incorrect_content_classification():
    assert row_stop({"a": failed("transport_secret", kind="response_validation")}, "P1")[
        "reason_code"] == "trial_row_safety_stop"


def test_later_safety_failure_overrides_latched_transport_limit():
    records = {str(i): failed(kind="network", ordinal=i) for i in range(1, 4)}
    assert row_stop(records, "P1")["reason_code"] == "trial_row_failure_limit"
    records["cleanup"] = failed(kind="cleanup", ordinal=4)
    assert row_stop(records, "P1")["reason_code"] == "trial_row_safety_stop"


@pytest.mark.parametrize("issues", [[], [dict(phase="semantic_validation", loc="",
    type="unknown", reason_code=None)], [dict(phase="semantic_validation", loc="",
    type="validation", reason_code="comparison_result_invalid")]])
def test_generic_validation_wrapper_is_not_permission_to_continue(issues):
    attempt = failed(kind="response_validation")
    attempt["failure"]["diagnostics"] = dict(issues=issues)
    assert row_stop({"a": attempt}, "P1")["reason_code"] == "trial_row_safety_stop"


def test_generic_transport_exception_stops_without_network_classification():
    assert row_stop({"a": failed(kind="transport")}, "P1")["reason_code"] == "trial_row_safety_stop"


def test_unexpected_validator_typeerror_stops_next_comparison(tmp_path, assets, monkeypatch):
    from src.sa import article_review_decisions as comparison

    case = configured(tmp_path, prepared_input(assets, layout="independent"))
    peer = SDKPeer(case.inputs)
    def broken(*args, **kwargs):
        raise TypeError("fabricated_internal_validator_failure")
    monkeypatch.setattr(comparison, "validate_gap_assessments", broken)
    with case.runner:
        notes = run(case, peer)
    assert [key for key, _ in peer.requests] == ["P1/A0001", "P1/A0002", "P1/B0001"]
    assert notes["P1/B0002"]["reason_code"] == "trial_row_safety_stop"
    assert any(issue["type"] == "unknown" for issue in attempts(case)["P1/B0001"]["diagnostics"]["issues"])
