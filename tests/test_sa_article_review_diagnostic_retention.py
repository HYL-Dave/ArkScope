"""Final answer retention stays bounded without hiding discarded observations."""

import json

from src.sa import article_review_diagnostics as diagnostics


def test_claude_terminal_structured_answer_survives_following_result_text():
    with diagnostics.diagnostic_scope() as capture:
        for index in range(7):
            capture.observe_output("response_text", "early-" + str(index))
        diagnostics.observe_claude_result(dict(structured_output={"terminal": "PRIVATE-ANSWER"},
            result="A result summary, not the answer", model_usage={}))
        rows = capture.private_record()["snapshots"]
    assert any(row["kind"] == "structured_output" and row["value"] == {
        "terminal": "PRIVATE-ANSWER"} for row in rows)
    assert len(rows) == diagnostics.MAX_SNAPSHOTS
    assert capture.summary().capture_status == "truncated"
    assert capture.summary().dropped_snapshots == 1


def test_final_wire_answer_is_not_displaced_by_derived_canonical_observation():
    with diagnostics.diagnostic_scope() as capture:
        for index in range(7):
            capture.observe_output("response_text", "early-" + str(index))
        capture.observe_output("structured_output", {"wire": "PRIVATE-ORIGINAL"})
        capture.observe_output("canonical_result", {"expanded": "PRIVATE-DERIVED"})
        rows = capture.private_record()["snapshots"]
    assert any(row["kind"] == "structured_output" and row["status"] == "complete" for row in rows)
    assert capture.summary().dropped_snapshots == 1


def test_capacity_is_recalculated_after_eviction_before_retaining_terminal():
    with diagnostics.diagnostic_scope(max_capture_bytes=100) as capture:
        for index in range(8):
            capture.observe_output("response_text", str(index) + "x" * 9)
        capture.observe_output("structured_output", "terminal-" + "y" * 25)
        rows = capture.private_record()["snapshots"]
    terminal = next(row for row in rows if row["kind"] == "structured_output")
    assert terminal["status"] == "complete" and terminal["value"] == "terminal-" + "y" * 25
    assert sum(len(json.dumps(row["value"], separators=(",", ":")).encode())
               for row in rows if row["value"] is not None) <= 100
    assert capture.summary().capture_status == "truncated"
    assert capture.summary().dropped_snapshots > 0
