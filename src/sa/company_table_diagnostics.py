"""Display evidence and snapshot diagnostics, never inferred accounting periods."""

from collections import Counter
from copy import deepcopy
import json


def native_financial_receipt(receipt):
    """Keep browser replies below the protocol limit; full diagnostics stay in DB."""
    if not isinstance(receipt.get("structural_changes"), dict) or len(json.dumps(receipt).encode("utf-8")) <= 256 * 1024:
        return receipt
    result = deepcopy(receipt)
    delta = result["structural_changes"]
    counts = {"total_" + name: len(delta[name]) for name in ("added_rows", "removed_rows", "reordered_rows")}
    for name in ("added_rows", "removed_rows", "reordered_rows"):
        delta[name] = []
    delta["pagination"] = {"row_offset": 0, **counts, "next_row_offset": 0 if max(counts.values()) else None}
    qualification = result["period_qualification"]
    qualification["pagination"] = {"total_columns": len(qualification["columns"]),
                                    "total_unconfirmed_display_gaps": len(qualification["unconfirmed_display_gaps"]),
                                    "next_column_offset": 0 if qualification["columns"] else None}
    qualification["columns"] = []
    qualification["unconfirmed_display_gaps"] = []
    result["diagnostics_summary_only"] = True
    result["diagnostic_read"] = {"tool": "get_sa_company_data", "basis": "adjacent_retained_snapshots",
        "arguments": {key: receipt[key] for key in ("ticker", "statement", "view", "currency", "observation_id")}}
    result["diagnostic_read"]["arguments"].update(row_offset=0, row_limit=20, column_offset=0, column_limit=4)
    return result


def _month_number(month):
    return int(month[:4]) * 12 + int(month[5:])


def annual_cadence_recognized(months):
    gaps = [abs(_month_number(a) - _month_number(b)) for a, b in zip(months, months[1:])]
    if not gaps:
        return True
    short = [gap < 11 for gap in gaps]
    return any(not flag for flag in short) and not any(a and b for a, b in zip(short, short[1:]))


def period_qualification(body):
    point_in_time = body["statement"] == "balance_sheet"
    columns = [{"column_index": i, "label": c["label"], "display_kind": c["kind"],
                "end_month": c["end_month"], "exact_period_status": "unverified",
                "duration_status": "not_applicable" if point_in_time else "unverified",
                "duration_months": None}
               for i, c in enumerate(body["columns"])]
    dated = [c for c in columns if c["end_month"] and c["display_kind"] == "annual"]
    gaps = [{"column_indices": [a["column_index"], b["column_index"]],
             "labels": [a["label"], b["label"]], "status": "unconfirmed_display_cadence"}
            for a, b in zip(dated, dated[1:])
            if abs(_month_number(a["end_month"]) - _month_number(b["end_month"])) < 11]
    return {"basis": "source_display_labels_only", "columns": columns,
            "unconfirmed_display_gaps": gaps}


def _row_identities(body):
    counts, identities = Counter(), []
    for row in body["rows"]:
        key = (row["section"], row["label"])
        counts[key] += 1
        identities.append((*key, counts[key]))
    return identities


def _row_descriptor(identity):
    return dict(zip(("section", "label", "occurrence"), identity))


def structural_changes(previous, current, *, basis, baseline_status="available"):
    result = {"basis": basis, "baseline_status": baseline_status, "changed": None,
              "added_rows": [], "removed_rows": [], "rows_reordered": False,
              "reordered_rows": [], "column_kinds": {"added": {}, "removed": {}},
              "unit_change": None}
    if previous is None:
        return result
    old, new = _row_identities(previous), _row_identities(current)
    old_set, new_set = set(old), set(new)
    result["added_rows"] = [_row_descriptor(r) for r in new if r not in old_set]
    result["removed_rows"] = [_row_descriptor(r) for r in old if r not in new_set]
    old_common, new_common = [r for r in old if r in new_set], [r for r in new if r in old_set]
    result["rows_reordered"] = old_common != new_common
    if result["rows_reordered"]:
        result["reordered_rows"] = [
            {**_row_descriptor(r), "previous_index": old.index(r), "current_index": new.index(r)}
            for i, r in enumerate(new_common) if old_common[i] != r
        ]
    old_kinds = Counter(c["kind"] for c in previous["columns"])
    new_kinds = Counter(c["kind"] for c in current["columns"])
    result["column_kinds"] = {"added": dict(new_kinds - old_kinds), "removed": dict(old_kinds - new_kinds)}
    if previous["unit_note"] != current["unit_note"]:
        result["unit_change"] = {"previous": previous["unit_note"], "current": current["unit_note"]}
    result["changed"] = bool(result["added_rows"] or result["removed_rows"] or result["rows_reordered"]
                             or any(result["column_kinds"].values()) or result["unit_change"])
    return result
