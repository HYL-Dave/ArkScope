"""Recognized QXCA detail/subtotal repeats must not duplicate financial values."""

from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.sa.company_data import CompanyDataFailure, normalize_capture
from src.sa.company_store import save_capture
from src.tools.sa_company_tools import get_sa_company_data


FIXTURES = Path(__file__).parent / "fixtures/sa_company"
LABEL = "Common & Preferred Stock Dividends Paid"
SECTION = "Cash Flow From Financing Activities"


def sample_capture(view):
    saved = json.loads((FIXTURES / f"sample_cash_flow_{view}.json").read_text())
    assert saved["status"] == "ok"
    return deepcopy(saved["capture"])


def repeated_indices(payload):
    return [index for index, row in enumerate(payload["rows"])
            if row["kind"] == "data" and row["label"] == LABEL]


@pytest.mark.parametrize("view, indices", [("annual", [30, 31]), ("quarterly", [28, 29])])
def test_sample_table_canonicalizes_one_recognized_repeat_with_provenance(view, indices):
    payload = sample_capture(view)
    first, second = repeated_indices(payload)
    assert [first, second] == indices
    assert payload["rows"][first] == payload["rows"][second]
    observation = normalize_capture(payload)
    assert observation["observation_id"] == {
        "annual": "0685ee6b8895833810ead19b430c4871fbe577f73c067459acd82f1ca66ca737",
        "quarterly": "4c14c61a6e29340d130c309c7b57a99e9d03caebdae3de95cad2c641d4c726cb",
    }[view]
    normalized = observation["body"]
    dividends = [row for row in normalized["rows"] if row["label"] == LABEL]
    assert len(dividends) == 1
    row = dividends[0]
    assert row["section"] == SECTION
    assert row["source_row_indices"] == [first, second]
    assert row["source_occurrence_count"] == 2
    assert [cell["raw"] for cell in row["cells"]] == payload["rows"][first]["values"][1:]
    expected_rows = [source for index, source in enumerate(payload["rows"])
                     if source["kind"] == "data" and index != second]
    assert [row["label"] for row in normalized["rows"]] == [row["label"] for row in expected_rows]
    assert [[cell["raw"] for cell in row["cells"]] for row in normalized["rows"]] == [
        row["values"][1:] for row in expected_rows
    ]
    assert normalized["coverage"]["row_count"] == len(expected_rows)
    assert normalized["coverage"]["display_row_count"] == len(expected_rows) + 1
    assert normalized["coverage"]["repeated_display_row_count"] == 1
    assert normalized["columns"][0]["label"] == payload["headers"][2]["label"]
    assert normalized["view"] == view
    assert normalized["unit_note"] == payload["unit_note"]


@pytest.mark.parametrize("view", ["annual", "quarterly"])
@pytest.mark.parametrize("mutation", [
    "different_value", "different_raw_format", "nonadjacent", "third_repeat",
    "different_label", "different_section", "different_statement",
])
def test_source_repeats_outside_sample_pair_are_preserved_or_losslessly_coalesced(tmp_path, view, mutation):
    payload = sample_capture(view)
    first, second = repeated_indices(payload)
    if mutation == "different_value":
        payload["rows"][second]["values"][1] = "0.0"
    elif mutation == "different_raw_format":
        payload["rows"][second]["values"][1] = " " + payload["rows"][second]["values"][1]
    elif mutation == "nonadjacent":
        payload["rows"][second], payload["rows"][second + 1] = (
            payload["rows"][second + 1], payload["rows"][second]
        )
    elif mutation == "third_repeat":
        payload["rows"].insert(second + 1, deepcopy(payload["rows"][first]))
    elif mutation == "different_label":
        for index in (first, second):
            payload["rows"][index]["label"] = "Unrecognized Dividend Presentation"
    elif mutation == "different_section":
        for row in payload["rows"]:
            if row["kind"] == "section" and row["label"] == SECTION:
                row["label"] = "Unrecognized Financing Section"
    elif mutation == "different_statement":
        payload["source_url"] = payload["source_url"].replace("cash-flow-statement", "income-statement")
        payload["title"] = "Fixture Bank (QXCA) Income Statement | Seeking Alpha"
        payload["rows"].append({"kind": "section", "label": "Income Statement Control", "values": []})
        payload["rows"].extend({"kind": "data", "label": label,
                                "values": deepcopy(payload["rows"][first]["values"])}
                               for label in ("Total Revenues", "Net Income"))
        control = deepcopy(payload)
        control["rows"].pop(second)
        assert normalize_capture(control)["body"]["statement"] == "income_statement"
    db = tmp_path / "source.db"
    receipt = save_capture(payload, db_path=db)
    assert receipt["status"] == "ok"
    rows = normalize_capture(payload)["body"]["rows"]
    label = "Unrecognized Dividend Presentation" if mutation == "different_label" else LABEL
    repeated = [row for row in rows if row["label"] == label]
    expected = (3 if mutation == "third_repeat" else 2
                if mutation in {"different_value", "different_raw_format", "nonadjacent"} else 1)
    assert len(repeated) == expected
    assert sum(row.get("source_occurrence_count", 1) for row in repeated) == (3 if mutation == "third_repeat" else 2)


@pytest.mark.parametrize("view", ["annual", "quarterly"])
def test_duplicate_presentation_does_not_waive_number_validation(tmp_path, view):
    payload = sample_capture(view)
    for index in repeated_indices(payload):
        payload["rows"][index]["values"][1] = "broken value"
    with pytest.raises(CompanyDataFailure, match="sa_company_value_unrecognized"):
        save_capture(payload, db_path=tmp_path / "invalid.db")


@pytest.mark.parametrize("view", ["annual", "quarterly"])
def test_reopened_company_tool_retains_repeat_provenance_without_duplicate_values(tmp_path, monkeypatch, view):
    db = tmp_path / "sa.db"
    monkeypatch.setenv("ARKSCOPE_SA_DB", str(db))
    monkeypatch.setenv("ARKSCOPE_PROFILE_DB", str(tmp_path / "profile.db"))
    monkeypatch.delenv("ARKSCOPE_SA_COMPANY_BUDGET_BYTES", raising=False)
    payload = sample_capture(view)
    indices = repeated_indices(payload)
    receipt = save_capture(payload, db_path=db)
    repeated = save_capture(deepcopy(payload), db_path=db)
    assert repeated["deduplicated"] is True
    assert repeated["observation_id"] == receipt["observation_id"]
    dal = SimpleNamespace(_backend=SimpleNamespace(_sa_db=db))
    result = get_sa_company_data(
        dal, "QXCA", statement="cash_flow_statement", view=view,
        observation_id=receipt["observation_id"], row_limit=50, column_limit=20,
    )
    assert result["status"] == "ok"
    rows = [row for row in result["rows"] if row["label"] == LABEL]
    assert len(rows) == 1
    assert rows[0]["source_row_indices"] == indices
    assert rows[0]["source_occurrence_count"] == 2
    assert rows[0]["cells"][0]["raw"] == payload["rows"][indices[0]]["values"][1]
