"""Source admission is independent of metric mapping and calculation eligibility."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest

from src.fundamentals.source_comparison import sa_records, source_value
from src.sa.company_data import CompanyDataFailure, normalize_capture
from src.sa.company_store import read_capture, save_capture
from src.tools.sa_company_tools import get_sa_company_data
from tests.test_sa_company_data import capture


def with_headers(payload, labels):
    payload["headers"][2:] = [
        {"id": label.lower().replace(" ", "-") + "-column-header", "label": label}
        for label in labels
    ]
    for row in payload["rows"]:
        if row["kind"] == "data":
            row["values"] = [""] + ["1.0"] * len(labels)
    return payload


def revenue(body):
    source = {"provider": "seeking_alpha", "status": "ok", "records": sa_records(body, "annual")}
    return source_value(source, "revenue", "Total Revenues", "money", "2025-12")


def test_table_without_ordinary_anchors_is_readable_but_metric_is_missing():
    payload = capture()
    payload["rows"][1]["label"] = "Fund investment income"
    body = normalize_capture(payload)["body"]
    assert body["rows"][0]["label"] == "Fund investment income"
    assert revenue(body)["status"] == "metric_missing"


FISCAL_HEADERS = json.loads(
    (Path(__file__).parent / "fixtures/sa_company/fiscal_transition_headers.json").read_text()
)["observations"]


@pytest.mark.parametrize("evidence", FISCAL_HEADERS, ids=lambda v: v["ticker"] + "/" + v["statement"])
def test_retained_dy_elf_header_sequences_are_admitted_without_duration_inference(evidence):
    from src.sa.company_table_diagnostics import period_qualification

    payload = with_headers(capture(evidence["statement"].replace("_", "-"), ticker=evidence["ticker"]),
                           evidence["labels"])
    body = normalize_capture(payload)["body"]
    qualification = period_qualification(body)
    assert len(qualification["unconfirmed_display_gaps"]) == 1
    assert all(column["period_end"] is None for column in body["columns"])
    assert all(column["duration_months"] is None for column in qualification["columns"])
    assert {column["duration_status"] for column in qualification["columns"]} == {
        "not_applicable" if evidence["statement"] == "balance_sheet" else "unverified"
    }


@pytest.mark.parametrize("labels", [
    ["Dec 2025", "Dec 2024", "Mar 2024", "Mar 2023", "Sep 2022", "Sep 2021"],
    ["Mar 2021", "Mar 2022", "Dec 2022", "Dec 2023"],
    ["Jan 2023"],
])
def test_isolated_short_gaps_reverse_order_and_single_column_remain_source_evidence(labels):
    from src.sa.company_table_diagnostics import period_qualification

    payload = with_headers(capture(), labels)
    if labels[0].endswith("2021"):
        payload["controls"]["order"] = "Latest on the Right"
    body = normalize_capture(payload)["body"]
    assert all(c["duration_months"] is None for c in period_qualification(body)["columns"])


@pytest.mark.parametrize("labels", [
    ["Dec 2025", "Sep 2025", "Jun 2025", "Mar 2025"],
    ["Dec 2025", "Sep 2025"],
    ["Dec 2025", "Dec 2024", "Sep 2024", "Jun 2024", "Jun 2023"],
])
def test_short_only_or_consecutive_short_annual_gaps_are_scope_review_not_page_drift(labels):
    payload = with_headers(capture(), labels)
    with pytest.raises(CompanyDataFailure, match="sa_company_annual_periods_unrecognized") as caught:
        normalize_capture(payload)
    assert caught.value.failure_category == "annual_cadence"


def test_exact_duplicate_month_headers_remain_rejected():
    with pytest.raises(CompanyDataFailure, match="sa_company_layout_unrecognized"):
        normalize_capture(with_headers(capture(), ["Dec 2025", "Dec 2025"]))


def test_generic_two_adjacent_raw_identical_rows_coalesce_losslessly():
    payload = capture()
    payload["rows"].insert(2, deepcopy(payload["rows"][1]))
    result = normalize_capture(payload)["body"]
    assert len(result["rows"]) == 3
    assert result["rows"][0]["source_row_indices"] == [1, 2]
    assert result["rows"][0]["source_occurrence_count"] == 2
    assert result["coverage"]["display_row_count"] == 4
    assert revenue(result)["normalized_value"] == "-12000000"


@pytest.mark.parametrize("variant", ["conflict", "raw_format", "nonadjacent", "section_marker", "triple"])
def test_repeats_that_are_not_lossless_pairs_stay_in_order_and_ambiguous(variant):
    payload = capture()
    duplicate = deepcopy(payload["rows"][1])
    if variant == "conflict":
        duplicate["values"][2] = "77.0"
    if variant == "raw_format":
        duplicate["values"][1] = "1,234.500"
    if variant == "nonadjacent":
        payload["rows"].append(duplicate)
    else:
        payload["rows"].insert(2, duplicate)
    if variant == "section_marker":
        payload["rows"].insert(2, deepcopy(payload["rows"][0]))
    if variant == "triple":
        payload["rows"].insert(3, deepcopy(duplicate))
    body = normalize_capture(payload)["body"]
    repeated = [r for r in body["rows"] if r["label"] == "Total Revenues"]
    assert len(repeated) == (3 if variant == "triple" else 2)
    assert [r["source_occurrence"] for r in repeated] == list(range(1, len(repeated) + 1))
    assert all(len(r["source_row_indices"]) == 1 for r in repeated)
    assert [[c["raw"] for c in r["cells"]] for r in body["rows"]] == [
        r["values"][1:] for r in payload["rows"] if r["kind"] == "data"
    ]
    assert revenue(body)["status"] == "label_ambiguous"


@pytest.mark.parametrize("field,value,category", [
    ("unit_note", "Unknown units", "table_value"),
    ("title", "Wrong company (QXCB) Income Statement", "page"),
])
def test_typed_admission_rejections_distinguish_page_and_table_evidence(field, value, category):
    payload = capture()
    payload[field] = value
    with pytest.raises(CompanyDataFailure) as caught:
        normalize_capture(payload)
    assert caught.value.failure_category == category


def next_capture(payload):
    result = deepcopy(payload)
    result["captured_at"] = (datetime.fromisoformat(payload["captured_at"]) + timedelta(minutes=1)).isoformat()
    return result


def test_source_structure_changes_save_and_db_read_recomputes_delta(tmp_path):
    db = tmp_path / "sa.db"
    payload = capture()
    first = save_capture(payload, db_path=db)
    assert first["previous_observation_id"] is None
    assert first["structural_changes"]["baseline_status"] == "none"
    updated = next_capture(payload)
    updated["rows"].pop(3)
    updated["rows"].insert(1, {"kind": "data", "label": "New business concept", "values": ["", "1", "2", "3"]})
    updated["rows"][2:] = updated["rows"][2:][::-1]
    second = save_capture(updated, db_path=db)
    assert second["previous_observation_id"] == first["observation_id"]
    delta = second["structural_changes"]
    assert delta["changed"] is True
    assert delta["added_rows"] == [{"section": "Financials", "label": "New business concept", "occurrence": 1}]
    assert delta["removed_rows"] == [{"section": "Financials", "label": "Basic EPS", "occurrence": 1}]
    assert delta["rows_reordered"] is True
    assert {r["label"] for r in delta["reordered_rows"]} == {"Total Revenues", "Net Income"}
    current = read_capture("AMD", "income_statement", "annual", "USD", db_path=db)
    assert current["previous_observation_id"] == first["observation_id"]
    assert current["structural_changes"] == {**delta, "basis": "adjacent_retained_snapshots"}
    old = read_capture("AMD", "income_statement", "annual", "USD", db_path=db,
                       observation_id=first["observation_id"])
    assert old["previous_observation_id"] is None
    assert old["rows"][2]["label"] == "Basic EPS"
    assert old["period_qualification"]["columns"][1]["duration_status"] == "unverified"
    with sqlite3.connect(db) as conn:
        body = conn.execute("SELECT body_json FROM sa_company_observations WHERE observation_id=?",
                            (first["observation_id"],)).fetchone()[0]
        assert json.loads(body) == normalize_capture(payload)["body"]


def test_number_only_recapture_and_identical_recapture_are_not_structural_changes(tmp_path):
    db = tmp_path / "sa.db"
    payload = capture()
    first = save_capture(payload, db_path=db)
    updated = next_capture(payload)
    updated["rows"][1]["values"][1] = "5.0"
    second = save_capture(updated, db_path=db)
    assert second["previous_observation_id"] == first["observation_id"]
    assert second["structural_changes"]["changed"] is False
    repeated = save_capture(next_capture(updated), db_path=db)
    assert repeated["observation_id"] == second["observation_id"]
    assert repeated["previous_observation_id"] == second["observation_id"]
    assert repeated["structural_changes"]["changed"] is False
    # A body reused later is still compared to a retained snapshot, not a fabricated event log.
    reused = save_capture(next_capture(next_capture(updated)) | {"rows": payload["rows"]}, db_path=db)
    assert reused["observation_id"] == first["observation_id"]
    assert reused["previous_observation_id"] == second["observation_id"]
    read = read_capture("AMD", "income_statement", "annual", "USD", db_path=db)
    assert read["observation_id"] == first["observation_id"]
    assert read["previous_observation_id"] == second["observation_id"]
    assert read["structural_changes"]["basis"] == "adjacent_retained_snapshots"


def test_insertion_does_not_report_common_row_reordering_and_column_scale_delta_is_explicit(tmp_path):
    db = tmp_path / "sa.db"
    payload = capture()
    save_capture(payload, db_path=db)
    updated = with_headers(next_capture(payload), ["TTM", "Dec 2025", "Dec 2024", "Dec 2023"])
    updated["unit_note"] = updated["unit_note"].replace("Millions", "Thousands")
    updated["rows"].insert(1, deepcopy(updated["rows"][1]) | {"label": "New concept"})
    delta = save_capture(updated, db_path=db)["structural_changes"]
    assert delta["rows_reordered"] is False
    assert delta["column_kinds"] == {"added": {"annual": 1}, "removed": {}}
    assert delta["unit_change"] == {"previous": payload["unit_note"], "current": updated["unit_note"]}


def test_retained_snapshot_timestamp_ties_do_not_invent_a_previous_capture(tmp_path):
    db = tmp_path / "sa.db"
    payload = capture()
    first = save_capture(payload, db_path=db)
    updated = deepcopy(payload)
    updated["rows"][1]["values"][1] = "5.0"
    second = save_capture(updated, db_path=db)
    for observation in (first, second):
        result = read_capture("AMD", "income_statement", "annual", "USD", db_path=db,
                              observation_id=observation["observation_id"])
        assert result["previous_observation_id"] is None
        assert result["structural_changes"]["baseline_status"] == "ordering_ambiguous"
        assert result["structural_changes"]["changed"] is None
    newest = save_capture(next_capture(updated) | {"rows": payload["rows"]}, db_path=db)
    assert newest["structural_changes"]["baseline_status"] == "ordering_ambiguous"


def test_delta_is_scoped_and_tool_period_qualifications_follow_pinned_pagination(tmp_path, monkeypatch):
    db = tmp_path / "sa.db"
    monkeypatch.setenv("ARKSCOPE_PROFILE_DB", str(tmp_path / "profile.db"))
    payload = capture()
    save_capture(capture(ticker="QXCB"), db_path=db)
    save_capture(capture("balance-sheet"), db_path=db)
    receipt = save_capture(payload, db_path=db)
    assert receipt["previous_observation_id"] is None
    dal = SimpleNamespace(_backend=SimpleNamespace(_sa_db=db))
    result = get_sa_company_data(dal, "AMD", observation_id=receipt["observation_id"],
                                 column_offset=1, column_limit=1)
    assert result["status"] == "ok"
    assert result["previous_observation_id"] is None
    assert [c["label"] for c in result["period_qualification"]["columns"]] == ["Dec 2025"]
    assert result["period_qualification"]["columns"][0]["column_index"] == 1


def test_failed_changed_capture_does_not_publish_delta_or_replace_baseline(tmp_path):
    db = tmp_path / "sa.db"
    payload = capture()
    receipt = save_capture(payload, db_path=db)
    updated = next_capture(payload)
    updated["rows"].append({"kind": "data", "label": "New concept", "values": ["", "bad", "1", "2"]})
    with pytest.raises(CompanyDataFailure, match="value_unrecognized"):
        save_capture(updated, db_path=db)
    assert read_capture("AMD", "income_statement", "annual", "USD", db_path=db)["observation_id"] == receipt["observation_id"]


def test_tool_delta_rows_are_paginated_even_when_removed_rows_exceed_current_table(tmp_path, monkeypatch):
    db = tmp_path / "sa.db"
    monkeypatch.setenv("ARKSCOPE_PROFILE_DB", str(tmp_path / "profile.db"))
    payload = capture()
    for index in range(8):
        payload["rows"].append({"kind": "data", "label": f"Old concept {index}", "values": ["", "1", "2", "3"]})
    save_capture(payload, db_path=db)
    updated = next_capture(payload)
    updated["rows"] = updated["rows"][:4]
    receipt = save_capture(updated, db_path=db)
    dal = SimpleNamespace(_backend=SimpleNamespace(_sa_db=db))
    result = get_sa_company_data(dal, "AMD", observation_id=receipt["observation_id"], row_limit=1)
    assert len(result["structural_changes"]["removed_rows"]) == 1
    assert result["structural_changes"]["pagination"]["total_removed_rows"] == 8
    assert result["structural_changes"]["pagination"]["next_row_offset"] == 1
    beyond_table = get_sa_company_data(dal, "AMD", observation_id=receipt["observation_id"], row_offset=7, row_limit=1)
    assert beyond_table["rows"] == []
    assert beyond_table["structural_changes"]["removed_rows"][0]["label"] == "Old concept 7"
    assert beyond_table["structural_changes"]["pagination"]["next_row_offset"] is None


@pytest.mark.parametrize("operation", ["save", "reuse"])
def test_large_native_financial_receipt_is_bounded_with_pinned_diagnostic_read(tmp_path, monkeypatch, operation):
    from src.sa.company_collector import CompanyCollector
    from src.sa_native_host import handle_message
    import src.data_source_routing as routing

    db = tmp_path / "sa.db"
    monkeypatch.setenv("ARKSCOPE_SA_DB", str(db))
    monkeypatch.setenv("ARKSCOPE_PROFILE_DB", str(tmp_path / "profile.db"))
    monkeypatch.setattr(routing, "load_route", lambda *args: SimpleNamespace(candidates=lambda *args: []))
    payload = capture()
    for index in range(3000):
        payload["rows"].append({"kind": "data", "label": f"Old {index} " + "X" * 180,
                                "values": ["", "1", "2", "3"]})
    first = save_capture(payload, db_path=db)
    updated = next_capture(payload)
    for row in updated["rows"][4:]:
        row["label"] = row["label"].replace("Old ", "New ", 1)
    assert len(json.dumps(updated).encode()) < 1048576
    if operation == "save":
        receipt = handle_message({"action": "save_company_data", "capture": updated})
    else:
        full = save_capture(updated, db_path=db)
        monkeypatch.setattr(CompanyCollector, "handle", lambda *args: {**full, "status": "reused"})
        receipt = handle_message({"action": "sa_acquisition_control", "operation": "begin_task",
                                  "task_operation": "company_financial_capture", "mode": "manual"})
    assert len(json.dumps(receipt).encode()) < 1048576
    assert receipt["status"] == ("ok" if operation == "save" else "reused")
    assert receipt["previous_observation_id"] == first["observation_id"]
    assert receipt["diagnostics_summary_only"] is True
    assert receipt["structural_changes"]["pagination"]["total_added_rows"] == 3000
    assert receipt["structural_changes"]["pagination"]["total_removed_rows"] == 3000
    assert receipt["structural_changes"]["pagination"]["next_row_offset"] == 0
    arguments = receipt["diagnostic_read"]["arguments"]
    assert receipt["diagnostic_read"]["tool"] == "get_sa_company_data"
    assert arguments["observation_id"] == receipt["observation_id"]
    page = get_sa_company_data(SimpleNamespace(_backend=SimpleNamespace(_sa_db=db)), **arguments)
    assert page["status"] == "ok"
    assert len(page["structural_changes"]["added_rows"]) == 20
    assert page["structural_changes"]["pagination"]["total_removed_rows"] == 3000
    assert page["structural_changes"]["pagination"]["next_row_offset"] == 20
    assert len(read_capture("AMD", "income_statement", "annual", "USD", db_path=db)["rows"]) == 3003
