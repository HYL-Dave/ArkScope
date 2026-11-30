"""Read-only, deterministic planning for the one-time link-role conversion.

This module does not install a schema, open a default database, or authorize a
write. A plan describes representation changes, never a content verdict.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3


CONTRACT = "sa-analysis-links-v2"
_INPUT_TABLES = (
    "sa_pick_article_links", "sa_pick_lineages", "sa_holding_period_members",
    "sa_holding_periods", "sa_portfolio_period_state",
)
_HISTORY_TABLES = (
    "sa_article_link_provenance", "sa_article_review_decisions",
    "sa_article_review_receipts", "sa_article_focus_overrides",
)


def _json(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _rows(conn, table):
    cursor = conn.execute(f"SELECT * FROM {table} ORDER BY 1")
    names = [column[0] for column in cursor.description]
    return [dict(zip(names, row)) for row in cursor]


def _object(value, reason):
    try:
        result = json.loads(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(reason) from exc
    if type(result) is not dict:
        raise ValueError(reason)
    return result


def _binding(link, inventory):
    """Use the admitted lineage -> tranche -> period chain, not a date guess."""
    members = [m for m in inventory["sa_holding_period_members"] if m["lineage_id"] == link["lineage_id"]]
    if len(members) != 1:
        raise ValueError("period_binding_missing" if not members else "period_binding_ambiguous")
    member = members[0]
    periods = [p for p in inventory["sa_holding_periods"] if p["period_id"] == member["period_id"]]
    states = inventory["sa_portfolio_period_state"]
    if len(periods) != 1 or len(states) != 1:
        raise ValueError("period_binding_unavailable")
    row = periods[0]
    period = _object(row["payload_json"], "period_binding_invalid")
    projection = _object(states[0]["projection_json"], "period_binding_invalid")
    binding = _object(member["binding_json"], "period_binding_invalid")
    tid = member["economic_tranche_id"]
    tranche = projection.get("tranches", {}).get(tid)
    if (type(tranche) is not dict or projection.get("periods", {}).get(row["period_id"]) != period
            or any(period.get(key) != row[key] for key in
                   ("period_id", "security_key", "state", "entry_date", "exit_date"))
            or tid not in period.get("tranche_ids", ())
            or link["lineage_id"] not in tranche.get("lineage_ids", ())
            or tranche.get("security_key") != row["security_key"]
            or binding.get("security_key") != row["security_key"]
            or binding.get("picked_date") != tranche.get("picked_date")):
        raise ValueError("period_binding_mismatch")
    if (row["state"] not in {"current", "closed"} or any(
            link["lineage_id"] in u.get("lineage_ids", ()) for u in projection.get("uncertainties", ()))):
        raise ValueError("period_binding_uncertain")
    return dict(period_id=row["period_id"], security_key=row["security_key"],
                economic_tranche_id=tid, lineage_id=link["lineage_id"],
                period_entry_date=row["entry_date"], period_exit_date=row["exit_date"],
                tranche_picked_date=tranche["picked_date"],
                source="admitted_lineage_tranche_period")


def _plan_row(link, inventory):
    try:
        codes = json.loads(link["evidence_codes"])
    except (TypeError, ValueError) as exc:
        raise ValueError("link_conversion_evidence_invalid") from exc
    if type(codes) is not list or any(type(code) is not str for code in codes):
        raise ValueError("link_conversion_evidence_invalid")
    markers = {code for code in codes if code in {"update_thesis_update", "update_addition", "update_trim"}}
    conflicts, review = [], []
    try:
        binding = _binding(link, inventory)
    except ValueError as exc:
        binding = None
        binding_error = str(exc)
    thesis = link["role"] == "update" and "update_thesis_update" in markers
    addition = link["role"] == "entry" and ("update_addition" in markers or bool(binding
        and link["event_anchor_date"] == binding["tranche_picked_date"]
        and binding["tranche_picked_date"] > binding["period_entry_date"]))
    conversion = "thesis_to_analysis" if thesis else "addition_to_update" if addition else None
    if len(markers) > 1:
        conflicts.append("conflicting_action_markers")
    if binding is None:
        conflicts.append(binding_error)
    if addition and binding and (link["event_anchor_date"] != binding["tranche_picked_date"]
            or binding["tranche_picked_date"] <= binding["period_entry_date"]):
        conflicts.append("addition_binding_mismatch")
    if thesis and link["link_source"] != "auto":
        conflicts.append("manual_legacy_thesis_requires_explicit_decision")
    if addition and link["link_source"] != "auto":
        conflicts.append("manual_legacy_addition_requires_explicit_decision")
    after = dict(link)
    if conversion:
        review.append("converted_not_reviewed")
        if not conflicts:
            if thesis:
                after.update(role=None, event_anchor_date=None,
                             evidence_codes=_json([code for code in codes if code != "update_thesis_update"]
                                                  + ["analysis_without_portfolio_action"]))
            else:
                after.update(role="update", evidence_codes=_json(sorted(set(codes) | {"update_addition"})))
    if link["link_source"] == "user":
        review.append("manual_content_not_verified")
    if binding is None and not conversion:
        review.append(binding_error)
    if not conversion and link["role"] == "update" and not markers:
        review.append("legacy_update_subtype_unclassified")
        conflicts.append("legacy_update_subtype_unclassified")
    # Extra new-contract fields are a proposal, not evidence that a conversion
    # has run. The application must not expose this plan as reviewed authority.
    if not conflicts:
        after.update(relationship_kind="analysis" if after["role"] is None else "action",
                     period_id=binding["period_id"] if binding else None)
        if after["role"] is not None and not after["event_anchor_date"]:
            conflicts.append("action_anchor_missing")
        proposed_codes = set(json.loads(after["evidence_codes"]))
        if ("update_thesis_update" in proposed_codes or
                proposed_codes.intersection({"update_addition", "update_trim"}) and after["role"] != "update"):
            conflicts.append("target_action_marker_conflict")
    changes = [{"field": key, "before": link.get(key), "after": value,
                "previously_present": key in link}
               for key, value in sorted(after.items()) if key not in link or link[key] != value]
    return dict(link_id=link["link_id"], conversion=conversion, before=link, after=after,
                binding=binding, changes=changes, conflicts=sorted(conflicts),
                review_reasons=sorted(review), content_reviewed=False)


def plan_link_conversion(conn: sqlite3.Connection) -> dict:
    """Return a stable plan in one read snapshot, preserving caller transactions."""
    own_snapshot = not conn.in_transaction
    if own_snapshot:
        conn.execute("BEGIN")
    try:
        schema = [tuple(r) for r in conn.execute(
            "SELECT type,name,tbl_name,sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY name")]
        tables = {row[1] for row in schema if row[0] == "table"}
        if not set(_INPUT_TABLES) <= tables:
            raise ValueError("link_conversion_period_schema_required")
        inventory = {table: _rows(conn, table) for table in _INPUT_TABLES}
        history = {table: _rows(conn, table) for table in _HISTORY_TABLES if table in tables}
        source = dict(schema=schema, user_version=conn.execute("PRAGMA user_version").fetchone()[0],
                      inventory=inventory, review_history=history)
        rows = [_plan_row(link, inventory) for link in inventory["sa_pick_article_links"]]
        slots = {}
        for row in rows:
            after = row["after"]
            if row["conflicts"] or after["revoked_at"] is not None:
                continue
            role = after["role"]
            key = (("entry", after["lineage_id"]) if role == "entry" else
                   ("exit", after["lineage_id"], after["event_anchor_date"]) if role == "exit" else
                   ("analysis", after["lineage_id"], after["period_id"], after["article_id"]) if role is None else
                   ("update", after["lineage_id"], after["article_id"], after["event_anchor_date"]))
            slots.setdefault(key, []).append(row)
        for group in slots.values():
            if len(group) > 1:
                for row in group:
                    row["conflicts"].append("target_unique_slot_conflict")
        blockers = [dict(link_id=row["link_id"], reason=reason) for row in rows for reason in row["conflicts"]]
        blockers += [dict(link_id=None, reason="source_foreign_key_violation", table=r[0], rowid=r[1])
                     for r in conn.execute("PRAGMA foreign_key_check")]
        # The approved production census contains no historical review authority.
        # An unexpected receipt/override is not silently reinterpreted or erased.
        blockers += [dict(link_id=None, reason="existing_review_authority_requires_separate_plan", table=table)
                     for table, contents in sorted(history.items()) if contents]
        result = dict(schema_version=1, operation="plan_link_conversion", target_contract=CONTRACT,
                      source_schema_version=source["user_version"],
                      writes_performed=False, source_sha256=_digest(source), rows=rows,
                      blockers=blockers, ready_for_conversion=not blockers,
                      counts=dict(total_links=len(rows),
                          thesis_to_analysis=sum(r["conversion"] == "thesis_to_analysis" for r in rows),
                          addition_to_update=sum(r["conversion"] == "addition_to_update" for r in rows),
                          manual_review=sum(r["before"]["link_source"] == "user" for r in rows),
                          converted_not_reviewed=sum(r["conversion"] is not None for r in rows),
                          review_required=sum(bool(r["review_reasons"]) for r in rows),
                          blocked_links=sum(bool(r["conflicts"]) for r in rows)))
        result["plan_sha256"] = _digest(result)
        return result
    finally:
        if own_snapshot:
            conn.rollback()
