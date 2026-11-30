"""Shared stock authority and separate research/negative/focus projections."""

import json

from src.sa.article_review_schema import RECEIPT_RECORD_BYTES, _TABLES, validate_review_schema
from src.sa.article_review_store import _identity, _snapshot, read_link_authority
from src.sa.holding_period_store import load_projection


_AUTHORITY_TABLES = (
    "sa_article_review_identity", "sa_article_review_decisions", "sa_article_link_provenance",
    "sa_article_background_relations", "sa_article_review_suppressions", "sa_article_focus_overrides",
)


def authority_inventory(conn):
    """Cheap deterministic fence, including history but never journal heartbeat.

    Old schemas are read-only here. An unbound v13 is legacy-only iff every review
    table is empty; SQL/schema/provenance failures are never empty authority.
    """
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    # v2 introduced the lineage/link tables used by the retained capture readers.
    if version in (2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12):
        validate_review_schema(conn, installed=False)
        return {"schema_version": version, "bound": False, "tables": {}}
    if version not in (13, 14):
        raise ValueError("review_installed_v13_required")
    validate_review_schema(conn, installed=True)
    bound = conn.execute("SELECT 1 FROM sa_article_review_identity").fetchone() is not None
    if bound:
        _identity(conn)
    elif any(conn.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() for table in _TABLES):
        raise ValueError("relationship_unbound_authority_present")
    return {"schema_version": version, "bound": bound, "tables": {
        table: [dict(r) for r in conn.execute(f"SELECT * FROM {table} ORDER BY 1")]
        for table in _AUTHORITY_TABLES}}


def require_legacy_write_schema(conn):
    if authority_inventory(conn)["schema_version"] not in (13, 14):
        raise ValueError("review_installed_v13_required")


def relationship_projection(conn, *, projection) -> dict:
    with _snapshot(conn):
        return _relationship_projection(conn, projection, authority_inventory(conn))


def _relationship_projection(conn, projection, inventory):
    from src.sa.article_relationship_owner import _decision_output, _target, read_relationship_authority
    from src.sa.article_review_evidence import ResearchTarget

    result = {"stock_links": {}, "background_relations": (), "suppressions": (), "focus_overrides": {},
              "canonical_exclusions": {}, "period_states": {
                  pid: p["state"] for pid, p in projection.periods.items()} if projection is not None else {}}
    rows = [dict(r) for r in conn.execute("SELECT * FROM sa_pick_article_links WHERE revoked_at IS NULL ORDER BY link_id")]
    tables = inventory["tables"]
    members = {lid: pid for pid, period in (projection.periods.items() if projection is not None else ())
               for tid in period["tranche_ids"] for lid in projection.tranches[tid]["lineage_ids"]}
    periods = {r["link_id"]: members[r["lineage_id"]] for r in rows if r["lineage_id"] in members}
    outputs = {}
    converted, reviewed = {}, set()
    if inventory["schema_version"] == 14:
        converted = {r["link_id"]: dict(r) for r in conn.execute("SELECT * FROM sa_link_conversion_rows")}
        reviewed = {r[0] for r in conn.execute("SELECT DISTINCT link_id FROM sa_link_content_reviews")}
    if inventory["bound"]:
        if projection is not None:
            for pid, period in projection.periods.items():
                authority = read_relationship_authority(conn, period_id=pid)
                if authority.identity_id != period["security_key"]:
                    raise ValueError("relationship_period_identity_mismatch")
                periods.update((int(row.key), pid) for row in authority.stock_links)
        for key, table, terminal in (
            ("background_relations", "sa_article_background_relations", "revoked_at"),
            ("suppressions", "sa_article_review_suppressions", "released_at"),
        ):
            active = tuple(r for r in tables[table] if r[terminal] is None)
            for row in active:
                target = ResearchTarget(**{k: row[k] for k in ("level", "target_key", "identity_id", "period_id")})
                _target(conn, target)
                for did in (row.get("model_decision_id") or row.get("decision_id"), row.get("human_decision_id")):
                    if did and did not in outputs:
                        outputs[did] = _decision_output(conn, did)
            result[key] = active
        result["focus_overrides"] = {(r["period_id"], r.get("slot")): r
            for r in tables["sa_article_focus_overrides"] if r["released_at"] is None}
    for row in rows:
        if inventory["bound"]:
            authority = read_link_authority(conn, link_id=row["link_id"]).model_dump(exclude={"schema_version"})
        else:
            authority = dict(stored_source=row["link_source"], effective_source=row["link_source"],
                model_owned=False, human_protected=row["link_source"] == "user", model_decision_id=None, human_decision_id=None)
        subtype, substantive = None, None
        if authority["model_owned"]:
            if row["link_id"] not in periods:
                raise ValueError("relationship_provenance_identity_mismatch")
            did = authority["model_decision_id"]
            if did not in outputs:
                outputs[did] = _decision_output(conn, did)
            binding = next(b for b in outputs[did]["stock_bindings"] if
                (b["lineage_id"], b["article_id"], b["role"], b["event_anchor_date"]) ==
                (row["lineage_id"], row["article_id"], row["role"], row["event_anchor_date"]))
            subtype = binding["subtype"] if row["role"] == "update" or binding["subtype"] == "addition" else None
            substantive = True
        if row.get("period_id") is not None and row["period_id"] != periods.get(row["link_id"]):
            raise ValueError("relationship_period_identity_mismatch")
        conversion = converted.get(row["link_id"])
        result["stock_links"][row["link_id"]] = {**row, **authority, "period_id": periods.get(row["link_id"]),
            "substantive": substantive, "update_subtype": subtype,
            "conversion": dict(conversion, review_status="reviewed") if conversion and row["link_id"] in reviewed else conversion}
    if result["suppressions"]:
        result["canonical_exclusions"] = _canonical_exclusions(
            conn, projection, result, identity=tables["sa_article_review_identity"][0])
    return result


def _canonical_exclusions(conn, projection, authority, *, identity):
    from src.sa.article_relationship_owner import ApplyReceipt
    from src.sa.article_review_store import _load, _parse
    from src.sa.article_review_evidence import EventKey
    exclusions, corrections = {}, {}
    protected = {(r["lineage_id"], str(r["article_id"])) for r in authority["stock_links"].values()
                 if r["role"] == "entry" and r["human_protected"]}
    projected = {r["link_id"]: dict(r) for r in conn.execute(
        "SELECT * FROM sa_pick_article_links WHERE role='entry' AND revoked_at IS NOT NULL")
        if {"accepted_period_link", "period_incremental_v1"} <= set(json.loads(r["evidence_codes"]))}
    for row in authority["suppressions"]:
        if (not row["blocks_stock_promotion"] or row["level"] != "stock" or row["role"] not in (None, "entry", "update")
                or row["subtype"] not in (None, "entry", "addition")):
            continue
        did = row["decision_id"]
        if did not in corrections:
            retained = conn.execute("SELECT r.* FROM sa_article_review_receipts r "
                "JOIN sa_article_review_decisions d ON d.batch_id=r.batch_id AND d.unit_id=r.unit_id "
                "WHERE d.decision_id=?", (did,)).fetchone()
            corrections[did] = set()
            if retained is not None:
                receipt = _parse(ApplyReceipt,
                    _load(retained["after_json"].encode(), max_bytes=RECEIPT_RECORD_BYTES)["receipt"],
                    max_bytes=RECEIPT_RECORD_BYTES)
                if (receipt.receipt_id != retained["receipt_id"] or did not in receipt.decision_ids
                        or (receipt.batch_id, receipt.unit_id) != (retained["batch_id"], retained["unit_id"])
                        or any(retained[k] != identity[k] for k in ("profile_id", "source_store_id"))
                        or _load(retained["before_json"].encode(), max_bytes=RECEIPT_RECORD_BYTES) != {
                            "rows": [r.model_dump(mode="json") for r in receipt.before]}):
                    raise ValueError("relationship_receipt_corrupt")
                for before in receipt.before:
                    if before.table != "sa_pick_article_links" or int(before.key) not in receipt.revoked_stock_link_ids:
                        continue
                    old = projected.get(int(before.key))
                    if old is not None and before.data == dict(old, revoked_at=None):
                        corrections[did].add((old["lineage_id"], str(old["article_id"])))
        for pid, period in projection.periods.items():
            if period["security_key"] != row["identity_id"] or row["period_id"] not in (None, pid):
                continue
            for tid in period["tranche_ids"]:
                tranche = projection.tranches[tid]
                for lid in tranche["lineage_ids"]:
                    roles = {"entry", "update"} if tranche["picked_date"] != period["entry_date"] else {"entry"}
                    if row["event_id"] and row["event_id"] not in {EventKey(lineage_id=lid, period_id=pid,
                            role=role, event_anchor_date=tranche["picked_date"]).event_id for role in roles}:
                        continue
                    key = (lid, str(row["article_id"]))
                    # The incremental producer writes this projection atomically
                    # with its entry. Only that selected, retained correction is
                    # authority to exclude it; a bare canonical has no origin log.
                    if key in corrections[did] and key not in protected:
                        exclusions[key] = "entry_relationship_rejected_projected"
    return exclusions


def canonical_pick_authority(picks, authority):
    """Annotate eligibility without changing any retained holding value."""
    exclusions = authority["canonical_exclusions"]
    return [dict(p, canonical_authority_reason=exclusions.get((p["lineage_id"], str(p["canonical_article_id"]))))
            for p in picks]


def canonical_article_id(pick):
    return None if pick.get("canonical_authority_reason") else pick.get("canonical_article_id")


def stock_promotion_suppressed(authority, *, period, article_id, role, subtype):
    # A new source can reopen explicit review, never release an active negative.
    from src.sa.portfolio_action_roles import action_aliases
    roles = action_aliases(role, subtype) | {None}
    return any(r["blocks_stock_promotion"] and r["level"] == "stock"
        and (r.get("kind") != "analysis" or role is None)
        and r["identity_id"] == period["security_key"] and r["period_id"] in (None, period["period_id"])
        and str(r["article_id"]) == article_id and r["role"] in roles
        and r["subtype"] in (None, subtype)
        for r in authority["suppressions"])


def effective_focus_slots(authority, *, period_id, candidates):
    from src.sa.holding_period_articles import select_focus_slots
    closed = authority.get("period_states", {}).get(period_id) == "closed"
    slots = select_focus_slots(candidates, period_id=period_id, closed=closed)
    for slot in slots:
        override = authority["focus_overrides"].get((period_id, slot))
        if override is None:
            continue
        chosen = str(override["article_id"])
        roles = {"entry"} if slot == "entry_main" else {"exit"} if slot == "exit_main" else {None, "entry", "exit", "update"}
        linked = {str(r["article_id"]) for r in authority["stock_links"].values()
                  if r["period_id"] == period_id and r["role"] in roles}
        eligible = (not override["explicit_none"] and chosen in linked and (slot != "exit_main" or closed)
            and any(d.period_id == period_id and d.article_id == chosen
                and d.outcome == "accepted" and d.role in roles for d in candidates))
        slots[slot] = chosen if eligible else None
    return slots


def _effective_focus(authority, *, period_id, candidates):
    slot = "exit_main" if authority.get("period_states", {}).get(period_id) == "closed" else "entry_main"
    return effective_focus_slots(authority, period_id=period_id, candidates=candidates)[slot]


def effective_focus(conn, *, period_id: str, candidates: tuple) -> str | None:
    with _snapshot(conn):
        authority = relationship_projection(conn, projection=load_projection(conn))
        return _effective_focus(authority, period_id=period_id, candidates=candidates)


def _prepare_relationship_refresh(conn):
    from src.sa.holding_period_articles import _ARTICLE_INPUTS, _prepare_article_analyses
    if conn.in_transaction:
        raise ValueError("relationship_refresh_preparation_requires_autocommit")
    with _snapshot(conn):
        rows = [dict(r) for r in conn.execute("SELECT " + ",".join(_ARTICLE_INPUTS) + " FROM sa_articles ORDER BY article_id")]
    return _prepare_article_analyses(rows)


def _projection_state(conn, *, period_ids, prepared, authority=None, allow_stale_identity=False):
    from src.sa.article_review_evidence import RowSnapshot
    from src.sa.holding_link_maintenance import _require_transaction, read_link_maintenance
    from src.sa.holding_period_articles import _ARTICLE_INPUTS, _article_inputs_sha256
    from src.sa.holding_period_reader import _linked_articles
    _require_transaction(conn)
    if not period_ids:
        return ()
    if prepared is None:
        raise ValueError("relationship_refresh_preparation_required")
    rows = conn.execute("SELECT " + ",".join(_ARTICLE_INPUTS) + " FROM sa_articles ORDER BY article_id").fetchall()
    if prepared.source_sha256 != _article_inputs_sha256(rows):
        raise ValueError("relationship_refresh_sources_changed")
    projection = load_projection(conn)
    if projection is None or not set(period_ids) <= projection.periods.keys():
        raise ValueError("relationship_period_not_admitted")
    unavailable = None
    if authority is None:
        try:
            authority = relationship_projection(conn, projection=projection)
        except ValueError as exc:
            if not allow_stale_identity or str(exc) not in {
                    "relationship_provenance_identity_mismatch", "relationship_period_identity_mismatch"}:
                raise
            # Explicit terminal human correction may retire stale identity rows.
            # Its before-reader is unavailable, not an empty/valid focus.
            unavailable = str(exc)
    facts = {a.article.article_id: a for a in prepared.articles}
    result = []
    for pid in period_ids:
        articles, focus = ([], None) if unavailable else _linked_articles(
            conn, projection, pid, authority=authority, prepared_articles=facts)
        from src.sa.holding_period_reader import _focus_summary
        pending = read_link_maintenance(conn, pid)
        data = dict(period_id=pid, focus_article_id=focus, focus_status="unavailable" if unavailable else "ok",
                    **_focus_summary(articles, projection.periods[pid]),
                    focus_error=unavailable, pending_review_count=pending["pending_review_count"],
                    pending_by_reason=pending["pending_by_reason"])
        result.append(RowSnapshot(table="sa_holding_period_projection", key=pid,
                                  data_json=json.dumps(data, sort_keys=True, separators=(",", ":"))))
    return tuple(result)


def _refresh_projection_delta(conn, *, before, period_ids, at, prepared):
    if not period_ids:
        return {"before": (), "after": ()}
    authority = relationship_projection(conn, projection=load_projection(conn))
    refresh_relationship_projections(conn, period_ids=period_ids, at=at, prepared=prepared, authority=authority)
    after = _projection_state(conn, period_ids=period_ids, prepared=prepared, authority=authority)
    old = {row.key: row for row in before}
    changed = [row for row in after if old[row.key] != row]
    return {"before": tuple(old[row.key] for row in changed), "after": tuple(changed)}


def refresh_relationship_projections(conn, *, period_ids: tuple[str, ...], at: str, prepared=None, authority=None) -> None:
    """Enabled owners must supply facts prepared before their write transaction."""
    from src.sa.holding_link_maintenance import _require_transaction, _state, _plan, _classify, _record
    from src.sa.portfolio_observation import instant
    _require_transaction(conn)
    instant(at)
    if not period_ids:
        return
    state = _state(conn)
    if state is None:
        return
    if prepared is None:
        raise ValueError("relationship_refresh_preparation_required")
    # Reclassify once against current owner authority, without parsing any body.
    projection, decisions = _plan(conn, prepared_articles=prepared, authority=authority)
    if not set(period_ids) <= projection.periods.keys():
        raise ValueError("relationship_period_not_admitted")
    _, refreshed = _classify(conn, [d for d in decisions if d.period_id in period_ids])
    pending = json.loads(state["pending_json"])
    for pid in period_ids:
        pending.pop(pid, None)
    pending.update(refreshed)
    _record(conn, at=at, projection=projection, pending=pending)
