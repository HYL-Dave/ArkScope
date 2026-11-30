"""Opt-in period links: read-snapshot planning, evidence-fenced short writes."""

from collections import Counter, defaultdict
import json
import sqlite3

from src.sa.holding_period_store import load_projection
from src.sa.portfolio_observation import digest, instant


def _require_transaction(conn):
    if not conn.in_transaction:
        raise ValueError("sa_holding_transaction_required")


def _state(conn):
    return conn.execute("SELECT * FROM sa_holding_link_maintenance WHERE id=1").fetchone()


def _plan(conn, *, prepared_articles=None, authority=None):
    from src.sa.holding_period_articles import plan_period_article_links
    projection = load_projection(conn)
    if projection is None:
        raise ValueError("sa_holding_period_unavailable")
    decisions = (plan_period_article_links(conn, projection) if prepared_articles is None and authority is None else
                 plan_period_article_links(conn, projection, prepared_articles=prepared_articles, authority=authority))
    return projection, decisions


def _classify(conn, decisions):
    active = {r["link_id"]:dict(r) for r in conn.execute(
        "SELECT * FROM sa_pick_article_links WHERE revoked_at IS NULL")}
    insertions, pending = [], defaultdict(dict)
    for d in decisions:
        codes = set(d.evidence_codes)
        if d.link_source == "llm":
            continue
        if d.role == "related" and "body_multi_security_mention" in codes:
            continue
        old = active.get(d.link_id)
        if old is not None and (d.update_subtype == "thesis_update"
                or (d.existing_role, d.update_subtype) == ("entry", "addition")):
            continue
        user_conflict = any(k["link_source"] == "user" and k["lineage_id"] == d.lineage_id
            and (str(k["article_id"]) == d.article_id
                 or d.event_anchor_date is not None and k["event_anchor_date"] == d.event_anchor_date
                 or d.role == "entry" and k["role"] == "entry")
            for k in active.values())
        if "user_rejected" in codes:
            reason = "user_rejected"
        elif "user_link_conflict" in codes or user_conflict and old is None:
            reason = "user_conflict"
        elif old is not None:
            if d.existing_role != d.role:
                reason = "role_change"
            elif d.outcome != "accepted":
                reason = "evidence_unresolved"
            elif d.link_source == "user":
                continue
            elif sorted(codes | {"accepted_period_link"}) != json.loads(old["evidence_codes"]):
                reason = "evidence_only"
            else:
                continue
        elif any(k["lineage_id"] == d.lineage_id and d.event_anchor_date is not None
                 and k["event_anchor_date"] == d.event_anchor_date and k["role"] != d.role
                 for k in active.values()):
            reason = "role_change"
        elif not ("provider_symbol" in codes or {"body_symbol_link", "title_symbol"} <= codes):
            reason = "weak_evidence"
        elif d.outcome != "accepted" or d.link_source == "user" or d.role not in {None, "entry", "exit", "update"}:
            reason = "evidence_unresolved"
        else:
            insertions.append(d)
            continue
        # Count each article once per period, even when it has several tranches.
        reasons = pending[d.period_id].setdefault(d.article_id, set())
        reasons.add(reason)
    priority = ("user_rejected", "user_conflict", "role_change", "evidence_unresolved", "weak_evidence", "evidence_only")
    summaries = {}
    for pid, articles in pending.items():
        samples = [{"article_id":aid, "reason":next(r for r in priority if r in reasons)}
                   for aid, reasons in sorted(articles.items())]
        summaries[pid] = {"pending_review_count":len(samples),
                          "pending_by_reason":dict(sorted(Counter(s["reason"] for s in samples).items())),
                          "samples":samples[:3]}
    return insertions, summaries


def _record(conn, *, at, projection, pending):
    # Hash the persisted decisions, not observation clocks or a second full plan.
    links = [dict(r) for r in conn.execute("SELECT * FROM sa_pick_article_links WHERE revoked_at IS NULL ORDER BY link_id")]
    fingerprint = digest({"periods":projection.periods, "links":links, "pending":pending})
    encoded = json.dumps(pending, sort_keys=True, separators=(",", ":"))
    conn.execute("UPDATE sa_holding_link_maintenance SET last_maintained_at=?,input_sha256=?,"
                 "pending_json=?,error_code=NULL WHERE id=1 AND "
                 "(input_sha256 IS NOT ? OR pending_json!=? OR error_code IS NOT NULL)",
                 (at, fingerprint, encoded, fingerprint, encoded))


def activate_period_links(conn, *, at):
    """Only the evidence-fenced batch owner calls this, inside its savepoint."""
    _require_transaction(conn)
    from src.sa.article_relationship_projection import require_legacy_write_schema
    require_legacy_write_schema(conn)
    instant(at)
    if _state(conn) is None:
        conn.execute("INSERT INTO sa_holding_link_maintenance(id,enabled_at) VALUES(1,?)", (at,))
    projection, decisions = _plan(conn)
    _, pending = _classify(conn, decisions)
    _record(conn, at=at, projection=projection, pending=pending)


def _prepare(conn):
    from src.sa.holding_period_articles import article_evidence_sha256
    query_only = conn.execute("PRAGMA query_only").fetchone()[0]
    conn.execute("PRAGMA query_only=ON")
    try:
        conn.execute("BEGIN")
        state = _state(conn)
        if state is None:
            return None
        projection, decisions = _plan(conn)
        source = article_evidence_sha256(conn, projection)
        insertions, _ = _classify(conn, decisions)
        return state["enabled_at"], source, projection, decisions, insertions
    finally:
        conn.rollback()
        conn.execute(f"PRAGMA query_only={query_only}")


def _record_error(conn, code):
    conn.execute("UPDATE sa_holding_link_maintenance SET error_code=? WHERE id=1 AND error_code IS NOT ?",
                 (code, code))


def _pending_after_insertions(conn, decisions, insertions):
    # An accepted article is scoped to its linked tranches by the planner.
    # Remove now-irrelevant candidates (e.g. a later addition's entry) without
    # reparsing every article under the writer lock.
    newly_linked = {(d.period_id, d.article_id) for d in insertions}
    linked = {(d.period_id, d.article_id, d.lineage_id) for d in decisions if d.link_id is not None}
    linked.update((d.period_id, d.article_id, d.lineage_id) for d in insertions)
    scoped = [d for d in decisions if (d.period_id, d.article_id) not in newly_linked
              or (d.period_id, d.article_id, d.lineage_id) in linked]
    return _classify(conn, scoped)[1]


def maintain_period_links(conn, *, at):
    from src.sa.holding_period_articles import article_evidence_sha256
    from src.sa.article_relationship_projection import require_legacy_write_schema
    if conn.in_transaction:
        raise ValueError("sa_holding_incremental_requires_autocommit")
    try:
        instant(at)
        prepared = _prepare(conn)
        if prepared is None:
            return {"status":"not_enabled", "inserted":0}
        enabled_at, source, projection, decisions, insertions = prepared
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            state = _state(conn)
            if state is None:
                return {"status":"not_enabled", "inserted":0}
            try:
                current = load_projection(conn)
                current_source = article_evidence_sha256(conn, current) if current is not None else None
            except ValueError:
                # Invalid identity/schema is unavailable authority, never an
                # empty legacy inventory eligible for the prepared insertion.
                code = "sa_holding_link_source_changed"
                _record_error(conn, code)
                return {"status":"deferred", "inserted":0, "reason_code":code}
            if (state["enabled_at"] != enabled_at or current is None
                    or current_source != source):
                code = "sa_holding_link_source_changed"
                _record_error(conn, code)
                return {"status":"deferred", "inserted":0, "reason_code":code}
            require_legacy_write_schema(conn)
            inserted = []
            for d in insertions:
                codes = sorted(set(d.evidence_codes) | {"accepted_period_link", "period_incremental_v1"})
                from src.sa.article_link_writer import insert_stock_link
                link_id = insert_stock_link(conn, lineage_id=d.lineage_id, article_id=d.article_id,
                    role=d.role, anchor=d.event_anchor_date, source="auto", codes=codes, at=at,
                    period_id=d.period_id, writer="rules")
                if link_id is None:
                    continue
                inserted.append(d)
                if d.role == "entry":
                    from src.sa_article_reconciliation_store import project_entry_article
                    article = conn.execute("SELECT * FROM sa_articles WHERE article_id=?", (d.article_id,)).fetchone()
                    project_entry_article(conn, lineage_id=d.lineage_id, article=article, linked_at=at)
            pending = _pending_after_insertions(conn, decisions, inserted)
            _record(conn, at=at, projection=projection, pending=pending)
        return {"status":"ok", "inserted":len(inserted)}
    except Exception:
        conn.rollback()
        code = "sa_holding_link_incremental_failed"
        try:
            with conn:
                _record_error(conn, code)
        except sqlite3.Error:
            # Admission is already committed; its receipt still reports failure
            # if even the diagnostic write is blocked by another writer.
            pass
        return {"status":"error", "inserted":0, "reason_code":code}


def read_link_maintenance(conn, period_id):
    state = _state(conn)
    if state is None:
        return {"status":"not_enabled", "last_maintained_at":None, "pending_review_count":None,
                "pending_by_reason":{}, "samples":[], "error_code":None}
    pending = json.loads(state["pending_json"]).get(period_id, {
        "pending_review_count":0, "pending_by_reason":{}, "samples":[]})
    if state["last_maintained_at"] is None:
        pending["pending_review_count"] = None
    status = "deferred" if state["error_code"] == "sa_holding_link_source_changed" else "error" if state["error_code"] else "enabled"
    return {"status":status,
            "last_maintained_at":state["last_maintained_at"], "error_code":state["error_code"], **pending}
