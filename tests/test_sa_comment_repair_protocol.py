import json
import subprocess

import pytest

from src.sa.extension_run_protocol import ProtocolError, derive_run_result
from tests.test_sa_partial_comments import _js_result
from tests.test_sa_extension_run_protocol import JS_PROTOCOL
from tests.test_sa_extension_reconciliation_flow import _run_background


def assert_matching(tmp_path, value):
    js = _js_result(tmp_path, value)
    result = derive_run_result(value)
    assert js["ok"] is True
    assert js["result"] == result
    return result


def assert_rejected(tmp_path, value):
    with pytest.raises(ProtocolError) as error:
        derive_run_result(value)
    js = _js_result(tmp_path, value)
    assert js["ok"] is False
    assert js["error_code"] == error.value.code


def evidence(**changes):
    return {"article_id":"9500136", "target_revision":1, "scope":"history",
            "requested_budget_seconds":300, "started_at":"2026-10-03T00:00:00Z",
            "finished_at":"2026-10-03T00:04:00Z", "elapsed_ms":240000,
            "navigation_ms":20000, "scan_ms":210000, "loaded_comments":640,
            "net_new_comments":3, "stop_reason":"stable_bottom", "traversal_terminal":True,
            "stage":"native_transport", "next_eligible_at":None, **changes}


def payload(**changes):
    return {"schema_version":2, "operation":"alpha_picks_comment_repair", "mode":"scheduled",
            "phases":{"extraction":{"state":"complete","reason_code":None},
                      "persistence":{"state":"complete","reason_code":None}},
            "item_outcomes":[], "comment_repair":evidence(**changes)}


def test_terminal_history_repair_has_matching_cross_language_receipt(tmp_path):
    result = derive_run_result(payload())
    assert result["derived_outcome"] == "complete"
    assert result["healthy_anchor_eligible"] is False
    assert _js_result(tmp_path, payload())["result"] == result


def test_progress_roundtrip_is_bounded_and_numeric(tmp_path):
    value = payload(progress={"max_scroll_y": 250000})
    result = assert_matching(tmp_path, value)
    assert result["comment_repair"]["progress"] == {"max_scroll_y": 250000}


@pytest.mark.parametrize("progress", [None, [], {}, {"max_scroll_y": True}, {"max_scroll_y": -1},
    {"max_scroll_y": 1.5}, {"max_scroll_y": 2**53}, {"max_scroll_y": "250000"},
    {"max_scroll_y": 1, "url": "private"}])
def test_invalid_progress_rejected_on_both_sides(tmp_path, progress):
    assert_rejected(tmp_path, payload(progress=progress))


def test_partial_saved_history_is_deferred_and_retains_attempt_progress(tmp_path):
    value = payload(traversal_terminal=False, stop_reason="timeout", next_eligible_at="2026-10-03T00:15:00Z")
    value["phases"]["extraction"] = {"state":"deferred", "reason_code":"comment_backfill_pending"}
    value["comment_progress"] = {"pending_articles":1, "net_new_comments":3, "stop_reasons":["timeout"]}
    result = derive_run_result(value)
    assert result["derived_outcome"] == "deferred"
    assert result["phases"]["persistence"]["state"] == "complete"
    assert _js_result(tmp_path, value)["result"] == result


@pytest.mark.parametrize("changes", [
    {"article_id":"not-an-id"}, {"target_revision":True}, {"scope":"recent"},
    {"requested_budget_seconds":-1}, {"error_type":"sk-not-a-safe-type"},
    {"traversal_terminal":True,"stop_reason":"timeout"}, {"finished_at":"bad"},
    {"extra":"untrusted"}, {"navigation_ms":300001},
])
def test_malformed_or_untrusted_repair_evidence_is_rejected_both_sides(tmp_path, changes):
    value = payload(**changes)
    with pytest.raises(ProtocolError):
        derive_run_result(value)
    assert _js_result(tmp_path, value)["ok"] is False


@pytest.mark.parametrize("mode", ["manual", "scheduled"])
def test_worker_contract_and_cooperative_overrun(tmp_path, mode):
    value = payload(requested_budget_seconds=1, elapsed_ms=400000,
                    navigation_ms=400000, scan_ms=400000)
    value["mode"] = mode
    result = assert_matching(tmp_path, value)
    assert result["job_name"] == "sa_alpha_picks_comment_repair"
    assert result["comment_repair"] == value["comment_repair"]
    assert result["healthy_anchor_eligible"] is False


@pytest.mark.parametrize("reason", ["waiting_for_routine_window", "quick_budget_exhausted", "comment_handoff_failed"])
def test_new_wait_reasons_are_deferred_not_operator_cancellation(tmp_path, reason):
    value = payload()
    del value["comment_repair"]
    value["phases"]["extraction"] = {"state": "deferred", "reason_code": reason}
    result = assert_matching(tmp_path, value)
    assert result["derived_outcome"] == "deferred"
    assert result["db_status"] == "deferred"
    value["phases"]["extraction"]["state"] = "skipped"
    assert_rejected(tmp_path, value)


def test_shared_deferred_reason_export_is_immutable_and_matches_python():
    from src.sa import extension_run_protocol as protocol

    exported = _run_background("return {reasons:SAExtensionRunProtocol.DEFERRED_REASONS,"
                               "frozen:Object.isFrozen(SAExtensionRunProtocol.DEFERRED_REASONS)};")
    assert set(exported["reasons"]) == protocol.DEFERRED_REASONS
    assert exported["frozen"] is True
    assert "operator_cancelled" not in exported["reasons"]
    assert "DEFERRED_REASONS" in protocol.__all__


@pytest.mark.parametrize("mode", ["manual", "scheduled"])
@pytest.mark.parametrize("reason", ["waiting_for_routine_window", "quick_budget_exhausted", "comment_handoff_failed"])
def test_attached_worker_wait_remains_deferred(mode, reason):
    run = _run_background("return attachExtensionRunProtocol('alpha_picks_comment_repair',"
        + json.dumps(mode) + "," + json.dumps({"status": "deferred", "reason": reason}) + ").extension_run;")
    assert run["derived_outcome"] == run["db_status"] == "deferred"
    assert run["healthy_anchor_eligible"] is False
    assert run["phases"] == {name: {"state": "deferred", "reason_code": reason}
                             for name in ("extraction", "persistence")}
    wire = {key: value for key, value in run.items() if key not in {"job_name", "db_status"}}
    assert derive_run_result(wire) == run


@pytest.mark.parametrize("status,terminal,stop,outcome", [
    ("ok", True, "stable_bottom", "complete"),
    ("partial", False, "timeout", "deferred"),
    ("partial", False, "controls_unresolved", "deferred"),
])
def test_attached_saved_worker_evidence_preserves_receipt_truth(status, terminal, stop, outcome):
    saved = evidence(traversal_terminal=terminal, stop_reason=stop)
    run = _run_background("return attachExtensionRunProtocol('alpha_picks_comment_repair','scheduled',"
        + json.dumps({"status": status, "comment_repair": saved}) + ").extension_run;")
    assert run["derived_outcome"] == outcome
    assert run["healthy_anchor_eligible"] is False
    assert run["phases"]["persistence"] == {"state": "complete", "reason_code": None}
    assert run["comment_repair"] == saved
    if not terminal:
        assert run["comment_progress"] == {"pending_articles": 1, "net_new_comments": 3, "stop_reasons": [stop]}
    wire = {key: value for key, value in run.items() if key not in {"job_name", "db_status"}}
    assert derive_run_result(wire) == run


def test_attached_worker_rejects_timeout_disguised_as_terminal_success():
    saved = evidence(stop_reason="timeout", traversal_terminal=True)
    result = _run_background("try {attachExtensionRunProtocol('alpha_picks_comment_repair','scheduled',"
        + json.dumps({"status": "ok", "comment_repair": saved})
        + ");return {accepted:true};} catch(error) {return {accepted:false,code:error.code};}")
    assert result == {"accepted": False, "code": "protocol_invalid"}


@pytest.mark.parametrize("phase,stage,reason", [
    ("extraction", "tab_navigation", "navigation_timeout"),
    ("extraction", "content_parse", "comment_scan_failed"),
    ("persistence", "native_transport", "detail_save_failed"),
    ("persistence", "local_persistence", "detail_save_failed"),
])
def test_attached_worker_failure_preserves_safe_stage_and_phase(phase, stage, reason):
    saved = evidence(traversal_terminal=False, stop_reason="unknown", stage=stage, error_type="TypeError")
    run = _run_background("return attachExtensionRunProtocol('alpha_picks_comment_repair','manual',"
        + json.dumps({"status": "error", "failure_phase": phase, "reason_code": reason,
                      "error_type": "TypeError", "comment_repair": saved}) + ").extension_run;")
    assert run["derived_outcome"] == "failed"
    assert run["phases"][phase] == {"state": "failed", "reason_code": reason, "error_type": "TypeError"}
    assert run["comment_repair"]["stage"] == stage
    wire = {key: value for key, value in run.items() if key not in {"job_name", "db_status"}}
    assert derive_run_result(wire) == run


def test_controls_unresolved_worker_requires_existing_progress(tmp_path):
    value = payload(traversal_terminal=False, stop_reason="controls_unresolved")
    value["phases"]["extraction"] = {"state": "deferred", "reason_code": "controls_unresolved"}
    value["comment_progress"] = {"pending_articles": 1, "net_new_comments": 3,
                                 "stop_reasons": ["controls_unresolved"]}
    assert assert_matching(tmp_path, value)["derived_outcome"] == "deferred"
    value["comment_progress"]["stop_reasons"] = ["timeout"]
    assert_rejected(tmp_path, value)
    del value["comment_progress"]
    assert_rejected(tmp_path, value)


@pytest.mark.parametrize("mutation", ["missing_evidence", "nonterminal", "wrong_operation", "v1", "mode", "items"])
def test_worker_receipt_cannot_claim_unproved_completion(tmp_path, mutation):
    value = payload()
    if mutation == "missing_evidence":
        del value["comment_repair"]
    elif mutation == "nonterminal":
        value["comment_repair"].update(traversal_terminal=False, stop_reason="timeout")
    elif mutation == "wrong_operation":
        value["operation"] = "alpha_picks_body_repair"
        value["mode"] = "manual"
    elif mutation == "v1":
        value["schema_version"] = 1
    elif mutation == "mode":
        value["mode"] = "quick"
    else:
        value["item_outcomes"] = [{"news_id": "1", "state": "repaired", "reason_code": "body_saved",
                                   "attempt_count": 1, "evidence_code": None}]
    assert_rejected(tmp_path, value)


@pytest.mark.parametrize("field", list(evidence()))
def test_every_repair_evidence_field_is_required(tmp_path, field):
    value = payload()
    del value["comment_repair"][field]
    assert_rejected(tmp_path, value)


@pytest.mark.parametrize("field", ["target_revision", "requested_budget_seconds", "elapsed_ms", "navigation_ms",
                                 "scan_ms", "loaded_comments", "net_new_comments"])
@pytest.mark.parametrize("invalid", [True, -1, 9007199254740992, "1", None, 1.5])
def test_repair_counts_and_timings_are_nonnegative_safe_integers(tmp_path, field, invalid):
    assert_rejected(tmp_path, payload(**{field: invalid}))


@pytest.mark.parametrize("field", ["started_at", "finished_at", "next_eligible_at"])
@pytest.mark.parametrize("invalid", ["2026-10-03T00:00:00", "2026-02-30T00:00:00Z", "2026-10-03",
                                   "2026-10-03T24:00:00Z", "2026-10-03T00:00:00+24:00",
                                   "0000-10-03T00:00:00Z", "bad", True])
def test_repair_timestamps_require_valid_aware_iso(tmp_path, field, invalid):
    assert_rejected(tmp_path, payload(**{field: invalid}))


@pytest.mark.parametrize("invalid", [None, 1, "true"])
def test_terminal_is_strictly_boolean(tmp_path, invalid):
    assert_rejected(tmp_path, payload(traversal_terminal=invalid))


@pytest.mark.parametrize("changes", [{"article_id": "1" * 21}, {"article_id": "123\n"},
                                     {"article_id": "\uff11\uff12\uff13"}, {"article_id": 123},
                                     {"scan_ms": 240001}, {"stage": "Bearer secret"},
                                     {"stage": []}, {"stop_reason": "raw provider prose"},
                                     {"stop_reason": []}, {"error_type": None}, {"error_type": []}])
def test_untrusted_evidence_values_fail_closed(tmp_path, changes):
    assert_rejected(tmp_path, payload(**changes))


def test_exported_validators_preserve_only_validated_evidence(tmp_path):
    from src.sa.extension_run_protocol import validate_comment_repair

    value = evidence(article_id="1" * 20, target_revision=0, requested_budget_seconds=0,
                     started_at="2026-10-03T08:00:00.123456+08:00", error_type="TimeoutError")
    assert validate_comment_repair(value) == value
    fixture = tmp_path / "evidence.json"
    fixture.write_text(json.dumps(value))
    js = subprocess.run(["node", "-e",
        "require(process.argv[1]);const v=JSON.parse(require('fs').readFileSync(process.argv[2],'utf8'));"
        "console.log(JSON.stringify(SAExtensionRunProtocol.validateCommentRepair(v)));",
        str(JS_PROTOCOL), str(fixture)], check=True, capture_output=True, text=True)
    assert json.loads(js.stdout) == value


def test_worker_failure_and_upstream_guards_remain_strict(tmp_path):
    value = payload()
    del value["comment_repair"]
    value["phases"] = {"extraction": {"state": "failed", "reason_code": "comment_scan_failed",
                                      "error_type": "TimeoutError"},
                       "persistence": {"state": "skipped", "reason_code": "upstream_failed"}}
    assert assert_matching(tmp_path, value)["derived_outcome"] == "failed"
    value["phases"]["extraction"]["error_type"] = "Bearer secret"
    assert_rejected(tmp_path, value)
    value["phases"]["extraction"] = {"state": "complete", "reason_code": None}
    assert_rejected(tmp_path, value)


@pytest.mark.parametrize("stage", ["tab_navigation", "page_readiness", "script_injection", "content_parse",
                                   "native_transport", "local_persistence", "reconciliation", "extension_runtime"])
def test_existing_safe_diagnostic_stages_are_admitted(tmp_path, stage):
    assert_matching(tmp_path, payload(stage=stage))


@pytest.mark.parametrize("stop", ["timeout", "max_scrolls", "stable_bottom", "controls_unresolved", "unknown"])
def test_existing_stops_allow_saved_nonterminal_worker_progress(tmp_path, stop):
    value = payload(stop_reason=stop, traversal_terminal=False)
    value["phases"]["extraction"] = {"state": "deferred", "reason_code": "comment_backfill_pending"}
    value["comment_progress"] = {"pending_articles": 1, "net_new_comments": 3, "stop_reasons": [stop]}
    assert_matching(tmp_path, value)


def test_safe_integer_upper_bound_is_admitted(tmp_path):
    value = payload(**dict.fromkeys(["target_revision", "requested_budget_seconds", "elapsed_ms", "navigation_ms",
                                    "scan_ms", "loaded_comments", "net_new_comments"], 9007199254740991))
    assert_matching(tmp_path, value)


@pytest.mark.parametrize("state", ["complete", "deferred", "skipped"])
def test_worker_phase_error_type_still_requires_failure(tmp_path, state):
    value = payload()
    reason = {"complete": None, "deferred": "waiting_for_routine_window", "skipped": "operator_cancelled"}[state]
    value["phases"] = {name: {"state": state, "reason_code": reason, "error_type": "TypeError"}
                       for name in ("extraction", "persistence")}
    assert_rejected(tmp_path, value)


def test_existing_receipt_canonical_bytes_are_unchanged():
    import hashlib
    from tests.test_sa_extension_run_protocol import _fixture, _python_result

    # Captured from the existing corpus before adding optional worker evidence.
    canonical = json.dumps([_python_result(entry) for entry in _fixture()["protocol_cases"]],
                           sort_keys=True, separators=(",", ":"))
    assert hashlib.sha256(canonical.encode()).hexdigest() == (
        "78052b8352653785374ddc698be418b171e0dd343462118f29c23dea82294df2"
    )
