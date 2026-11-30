"""Capture-owner persistence and fenced admission of holding-period evidence."""

from __future__ import annotations

from contextlib import closing
from dataclasses import asdict, replace
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3

from src.sa.holding_periods import plan_period_transition, semantic_membership
from src.sa.portfolio_observation import (
    HoldingProjection, HoldingTransition, IdentityView, PickObservation, PortfolioPair,
    ScopeEvidence, decimal_text, digest, instant, rows_digest, weight,
)


SCHEMA = (
    """CREATE TABLE IF NOT EXISTS sa_portfolio_period_state (
        id INTEGER PRIMARY KEY CHECK(id=1), baseline_json TEXT NOT NULL CHECK(json_valid(baseline_json)),
        projection_json TEXT NOT NULL CHECK(json_valid(projection_json)),
        semantic_revision INTEGER NOT NULL CHECK(semantic_revision>0))""",
    """CREATE TABLE IF NOT EXISTS sa_holding_periods (
        period_id TEXT PRIMARY KEY, security_key TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('current','closed','uncertain')),
        entry_date TEXT NOT NULL, exit_date TEXT,
        payload_json TEXT NOT NULL CHECK(json_valid(payload_json)))""",
    """CREATE TABLE IF NOT EXISTS sa_holding_period_members (
        lineage_id INTEGER PRIMARY KEY REFERENCES sa_pick_lineages(lineage_id) ON DELETE RESTRICT,
        period_id TEXT NOT NULL REFERENCES sa_holding_periods(period_id) ON DELETE RESTRICT,
        economic_tranche_id TEXT NOT NULL,
        binding_json TEXT NOT NULL CHECK(json_valid(binding_json)))""",
    """CREATE TABLE IF NOT EXISTS sa_holding_events (
        source_key TEXT PRIMARY KEY,
        period_id TEXT NOT NULL REFERENCES sa_holding_periods(period_id) ON DELETE RESTRICT,
        kind TEXT NOT NULL, effective_date TEXT, first_observed_at TEXT NOT NULL,
        source TEXT NOT NULL, payload_json TEXT NOT NULL CHECK(json_valid(payload_json)))""",
    """CREATE TABLE IF NOT EXISTS sa_holding_link_maintenance (
        id INTEGER PRIMARY KEY CHECK(id=1), enabled_at TEXT NOT NULL,
        last_maintained_at TEXT, input_sha256 TEXT, error_code TEXT,
        pending_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(pending_json)))""",
    """CREATE UNIQUE INDEX IF NOT EXISTS idx_sa_pick_links_active_update
        ON sa_pick_article_links(lineage_id, article_id, COALESCE(event_anchor_date,''))
        WHERE role='update' AND revoked_at IS NULL""",
)


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def install(conn):
    if not conn.in_transaction:
        raise ValueError("sa_holding_transaction_required")
    duplicate = conn.execute("SELECT 1 FROM sa_pick_article_links WHERE role='update' AND revoked_at IS NULL "
                             "GROUP BY lineage_id, article_id, COALESCE(event_anchor_date,'') HAVING count(*)>1 LIMIT 1").fetchone()
    if duplicate:
        raise ValueError("sa_holding_duplicate_update_links")
    columns = {r[1] for r in conn.execute("PRAGMA table_info(sa_refresh_meta)")}
    if "portfolio_observation_json" not in columns:
        conn.execute("ALTER TABLE sa_refresh_meta ADD COLUMN portfolio_observation_json TEXT "
                     "CHECK(portfolio_observation_json IS NULL OR json_valid(portfolio_observation_json))")
    for statement in SCHEMA:
        conn.execute(statement)


def load_projection(conn) -> HoldingProjection | None:
    row = conn.execute("SELECT projection_json FROM sa_portfolio_period_state WHERE id=1").fetchone()
    return HoldingProjection(**json.loads(row[0])) if row else None


def replay_membership(conn) -> dict:
    row = conn.execute("SELECT baseline_json FROM sa_portfolio_period_state WHERE id=1").fetchone()
    if not row:
        return {}
    baseline = HoldingProjection(**json.loads(row[0]))
    tranches = baseline.tranches
    for event_row in conn.execute("SELECT payload_json FROM sa_holding_events ORDER BY rowid"):
        tranches.update(json.loads(event_row[0])["membership_delta"])
    return semantic_membership(replace(baseline, tranches=tranches))


def apply_period_transition(conn: sqlite3.Connection, transition: HoldingTransition, *, expected_revision: int) -> dict:
    if not conn.in_transaction:
        raise ValueError("sa_holding_transaction_required")
    if transition.status != "admitted" or transition.projection is None:
        return {"status":"unavailable", "reason_codes":list(transition.reason_codes)}
    projected = transition.projection
    prior = load_projection(conn)
    if prior and (prior.last_pair["ledger_id"], prior.last_pair["pair_id"]) == (
            projected.last_pair["ledger_id"], projected.last_pair["pair_id"]):
        if (prior.last_pair != projected.last_pair or semantic_membership(prior) != semantic_membership(projected)
                or prior.periods != projected.periods or prior.uncertainties != projected.uncertainties):
            raise ValueError("sa_holding_replay_conflict")
        return {"status":"admitted", "replayed":True, "semantic_revision":prior.semantic_revision,
                "uncertainties":prior.uncertainties}
    revision = prior.semantic_revision if prior else 0
    if type(expected_revision) is not int or expected_revision != revision:
        raise ValueError("sa_holding_revision_stale")
    if projected.semantic_revision != revision + int(transition.semantic_changed):
        raise ValueError("sa_holding_revision_invalid")
    conn.execute("SAVEPOINT holding_period_apply")
    try:
        for pid, period in projected.periods.items():
            conn.execute("INSERT INTO sa_holding_periods VALUES (?,?,?,?,?,?) "
                         "ON CONFLICT(period_id) DO UPDATE SET security_key=excluded.security_key,state=excluded.state,"
                         "entry_date=excluded.entry_date,exit_date=excluded.exit_date,payload_json=excluded.payload_json",
                         (pid, period["security_key"], period["state"], period["entry_date"], period["exit_date"], _json(period)))
            for tid in period["tranche_ids"]:
                tranche = projected.tranches[tid]
                for lid in tranche["lineage_ids"]:
                    conn.execute("INSERT INTO sa_holding_period_members VALUES (?,?,?,?) "
                                 "ON CONFLICT(lineage_id) DO UPDATE SET period_id=excluded.period_id,"
                                 "economic_tranche_id=excluded.economic_tranche_id,binding_json=excluded.binding_json",
                                 (lid, pid, tid, _json({"security_key":tranche["security_key"], "picked_date":tranche["picked_date"]})))
        for event in transition.events:
            conn.execute("INSERT INTO sa_holding_events VALUES (?,?,?,?,?,?,?)",
                         (event["source_key"], event["period_id"], event["kind"], event["effective_date"],
                          event["first_observed_at"], event["source"], _json(event)))
        encoded = _json(asdict(projected))
        conn.execute("INSERT INTO sa_portfolio_period_state VALUES (1,?,?,?) "
                     "ON CONFLICT(id) DO UPDATE SET projection_json=excluded.projection_json,semantic_revision=excluded.semantic_revision",
                     (encoded, encoded, projected.semantic_revision))
        conn.execute("RELEASE holding_period_apply")
    except Exception:
        conn.execute("ROLLBACK TO holding_period_apply")
        conn.execute("RELEASE holding_period_apply")
        raise
    return {"status":"admitted", "replayed":False, "semantic_revision":projected.semantic_revision,
            "uncertainties":projected.uncertainties}


def scope_rows(conn, scope):
    return tuple(PickObservation(r["lineage_id"], r["symbol"], r["picked_date"], r["portfolio_status"],
                                 r["closed_date"], r["symbol"], r["holding_pct"])
                 for r in conn.execute("SELECT * FROM sa_alpha_picks WHERE portfolio_status=? AND is_stale=0 ORDER BY id", (scope,)))


def record_scope_proof(conn, scope, observation, snapshot):
    """Called inside the same raw-row/meta transaction; old packets clear proof."""
    conn.execute("UPDATE sa_refresh_meta SET portfolio_observation_json=NULL WHERE scope=?", (scope,))
    if not isinstance(observation, dict):
        return
    expected_url = "https://seekingalpha.com/alpha-picks/picks/" + ("current" if scope == "current" else "removed")
    if observation.get("scope") != scope or observation.get("url") != expected_url:
        return
    try:
        for key in ("pair_id", "ledger_id"):
            if not isinstance(observation[key], str) or not 1 <= len(observation[key]) <= 160:
                return
        for key in ("visible_data_rows", "parsed_count", "skipped_count"):
            if type(observation[key]) is not int or not 0 <= observation[key] <= 100000:
                return
        if type(observation["generation"]) is not int or observation["generation"] < 1:
            return
        observed = instant(observation["observed_at"]).isoformat()
        snapshot = instant(snapshot.isoformat() if isinstance(snapshot, datetime) else snapshot).isoformat()
        rows = scope_rows(conn, scope)
        weights = [weight(r.holding_pct) for r in rows] if scope == "current" else []
        current = load_projection(conn)
        proof = ScopeEvidence(scope, observed, snapshot, rows_digest(rows),
                              observation["visible_data_rows"], observation["parsed_count"], observation["skipped_count"],
                              decimal_text(sum(weights)) if weights else None, decimal_text(min(weights)) if weights else None,
                              "current_weight_v1" if scope == "current" else "closed_positive_rows",
                              observation["pair_id"], observation["ledger_id"], observation["generation"],
                              current.semantic_revision if current else 0)
    except (ValueError, TypeError, KeyError, OverflowError):
        # Raw per-tab capture remains useful when period evidence is unavailable.
        return
    conn.execute("UPDATE sa_refresh_meta SET portfolio_observation_json=? WHERE scope=?", (_json(asdict(proof)), scope))


def read_identity_view(conn, rows) -> IdentityView:
    from src.active_universe import _IdentityLinksInvalid, _read_identity_links
    from src.sa_tracking_memberships import SaTrackingMembershipStore, _identity
    if not SaTrackingMembershipStore.installed(conn):
        raise ValueError("sa_holding_identity_unresolved")
    try:
        links = _read_identity_links(conn)
    except _IdentityLinksInvalid as exc:
        raise ValueError("sa_holding_identity_unresolved") from exc
    bindings = {r["lineage_id"]: dict(r) for r in conn.execute(
        "SELECT b.lineage_id,b.ticker,b.picked_date,b.membership_id,m.accepted_at,m.removed_at,"
        "m.current_tracking,m.reason FROM sa_tracking_bindings b JOIN sa_tracking_memberships m USING(membership_id)")}
    securities, tranches, exclusions, terminal = {}, {}, set(), set()
    for row in rows:
        b = bindings.get(row.lineage_id)
        if not b or (b["ticker"], b["picked_date"]) != (row.symbol, row.picked_date) or not b["accepted_at"]:
            exclusions.add(row.lineage_id)
            continue
        is_terminal = b["reason"] == "terminal_delisting"
        if (b["reason"] in {"identity_ambiguous", "related_security"}
                or not is_terminal and b["removed_at"] and not b["current_tracking"]):
            exclusions.add(row.lineage_id)
            continue
        # Removed tracking intent does not erase terminal Closed history or
        # authorize folding that security into its acquirer.
        security = row.symbol if is_terminal else _identity(row.symbol, links)
        if is_terminal:
            terminal.add(row.lineage_id)
        securities[row.lineage_id] = security
        tranches[row.lineage_id] = digest(["sa-economic-tranche-v1", security, row.picked_date])
    return IdentityView(securities, tranches, digest({"bindings":bindings,"links":links}),
                        tuple(sorted(exclusions)), tuple(sorted(terminal)),
                        {source:_identity(source, links) for source in links})


def _profile_read(path):
    conn = sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    conn.execute("BEGIN")
    return conn


def admit_pair(*, sa_db, profile_db, message, active, ledger_id, now, interval_seconds=7200):
    """Keep the caller's task fence; release the capture writer before link planning."""
    from src import sa_capture_store
    try:
        proofs = tuple(ScopeEvidence(**message[scope]) for scope in ("current", "closed"))
        pair = PortfolioPair(active["task_id"], ledger_id, active["generation"], *proofs)
        if any(instant(p.observed_at) < instant(active["started_at"]) for p in proofs):
            raise ValueError("sa_portfolio_pair_stale")
        with closing(_profile_read(profile_db)) as profile:
            with closing(sa_capture_store.connect(str(sa_db))) as conn:
                conn.execute("BEGIN IMMEDIATE")
                rows = ()
                for proof in proofs:
                    meta = conn.execute("SELECT * FROM sa_refresh_meta WHERE scope=?", (proof.scope,)).fetchone()
                    if (not meta or not meta["ok"] or meta["snapshot_ts"] != sa_capture_store.canon_ts(proof.snapshot_ts)
                            or not meta["portfolio_observation_json"]
                            or json.loads(meta["portfolio_observation_json"]) != asdict(proof)):
                        raise ValueError("sa_portfolio_pair_source_changed")
                    if conn.execute("SELECT 1 FROM sa_alpha_picks WHERE portfolio_status=? AND is_stale=0 "
                                    "AND last_seen_snapshot IS NOT ? LIMIT 1", (proof.scope, meta["snapshot_ts"])).fetchone():
                        raise ValueError("sa_portfolio_pair_source_changed")
                    part = scope_rows(conn, proof.scope)
                    if rows_digest(part) != proof.rows_sha256:
                        raise ValueError("sa_portfolio_pair_source_changed")
                    rows += part
                authority = read_identity_view(profile, rows)
                rows = tuple(replace(r, security_key=authority.securities.get(r.lineage_id, "")) for r in rows)
                prior = load_projection(conn)
                transition = plan_period_transition(prior, pair, rows, authority,
                    now=datetime.fromtimestamp(now, timezone.utc), interval_seconds=interval_seconds)
                with closing(_profile_read(profile_db)) as check:
                    if read_identity_view(check, rows).fingerprint != authority.fingerprint:
                        raise ValueError("sa_holding_identity_changed")
                expected = message.get("expected_revision")
                if expected != proofs[1].expected_revision or proofs[0].expected_revision != proofs[1].expected_revision:
                    raise ValueError("sa_holding_revision_stale")
                result = apply_period_transition(conn, transition, expected_revision=expected)
                conn.commit()
                if result["status"] == "admitted" and not result["replayed"]:
                    from src.sa.holding_link_maintenance import maintain_period_links
                    result["link_maintenance"] = maintain_period_links(
                        conn, at=datetime.fromtimestamp(now, timezone.utc).isoformat())
                return result
    except (ValueError, TypeError, KeyError, sqlite3.Error, OSError) as exc:
        code = str(exc) if isinstance(exc, ValueError) and str(exc).startswith("sa_") else "sa_portfolio_pair_unavailable"
        return {"status":"unavailable", "reason_codes":[code]}
