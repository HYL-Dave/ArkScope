"""One normalized link insertion path shared by rules and reviewed decisions."""

import json

from src.sa.holding_period_store import load_projection


def analysis_carrier(period, tranches):
    tranche = min((tranches[t] for t in period["tranche_ids"]),
                  key=lambda t: (t["picked_date"], min(t["lineage_ids"])))
    return min(tranche["lineage_ids"])


def insert_stock_link(conn, *, lineage_id, article_id, role, anchor, source,
                      codes, at, period_id=None, supersedes=None, writer):
    if not conn.in_transaction or writer not in {"rules", "review", "human"}:
        raise ValueError("relationship_writer_transaction_required")
    if (source == "user") != (writer == "human"):
        raise ValueError("relationship_writer_source_mismatch")
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version not in (12, 13, 14) or role is None and version != 14:
        raise ValueError("relationship_analysis_schema_required")
    if role not in {None, "entry", "exit", "update"} or "update_thesis_update" in codes:
        raise ValueError("relationship_action_role_invalid")
    members = conn.execute("SELECT period_id FROM main.sa_holding_period_members WHERE lineage_id=?", (lineage_id,)).fetchall()
    if period_id is None and len(members) == 1:
        period_id = members[0][0]
    if period_id is not None and (len(members) != 1 or members[0][0] != period_id):
        raise ValueError("relationship_period_binding_mismatch")
    if role is None:
        projection = load_projection(conn)
        if (anchor is not None or period_id is None or projection is None
                or period_id not in projection.periods):
            raise ValueError("relationship_analysis_period_required")
        period = projection.periods[period_id]
        if period["state"] not in {"current", "closed"} or any(
                lineage_id in u.get("lineage_ids", ()) for u in projection.uncertainties):
            raise ValueError("relationship_analysis_period_uncertain")
    elif not anchor:
        raise ValueError("relationship_action_anchor_required")
    # Rules cannot manufacture a second authority over a model/human-owned slot.
    # Review/human callers have already checked their frozen explicit selection.
    occupied = conn.execute("SELECT k.link_id,k.link_source FROM main.sa_pick_article_links k "
        "WHERE k.lineage_id=? AND k.revoked_at IS NULL AND k.role IS ? AND "
        "(?='entry' OR (?='exit' AND k.event_anchor_date IS ?) OR "
        "(? IS NULL AND k.article_id=?) OR (?='update' AND k.article_id=? AND k.event_anchor_date IS ?))",
        (lineage_id, role, role, role, anchor, role, article_id, role, article_id, anchor)).fetchall()
    if occupied:
        if writer == "rules":
            return None
        raise ValueError("relationship_link_slot_occupied")
    values = (lineage_id, article_id, role, anchor, source,
              json.dumps(sorted(set(codes))), supersedes, at)
    if version == 14:
        cursor = conn.execute("INSERT INTO main.sa_pick_article_links "
            "(lineage_id,article_id,role,event_anchor_date,link_source,evidence_codes,supersedes_link_id,linked_at,"
            "relationship_kind,period_id) VALUES (?,?,?,?,?,?,?,?,?,?)",
            values + ("analysis" if role is None else "action", period_id))
    else:
        cursor = conn.execute("INSERT INTO main.sa_pick_article_links "
            "(lineage_id,article_id,role,event_anchor_date,link_source,evidence_codes,supersedes_link_id,linked_at) "
            "VALUES (?,?,?,?,?,?,?,?)", values)
    return cursor.lastrowid
