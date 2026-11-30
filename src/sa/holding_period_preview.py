"""Read-only retained inventory preview, never a live admission or apply path."""

import argparse
from collections import defaultdict
from contextlib import closing
from dataclasses import asdict, replace
from datetime import timedelta
import json
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo

from src.active_universe import _read_identity_links
from src.sa.article_acquisition_scope import _context, decide_article_acquisition
from src.sa.article_acquisition_settings import ARTICLE_SETTINGS_KEY, parse_article_settings
from src.sa.holding_period_articles import (
    article_evidence_sha256, focus_gaps, plan_period_article_links,
)
from src.sa.article_relationship_projection import relationship_projection, _effective_focus, effective_focus_slots
from src.sa.holding_period_reader import _linked_articles, stored_projection
from src.sa.holding_period_store import read_identity_view, scope_rows
from src.sa.holding_periods import _normalize, _periods
from src.sa.portfolio_observation import HoldingProjection, calendar_date, digest, instant


def inspect_database(conn):
    integrity = [tuple(r) for r in conn.execute("PRAGMA integrity_check")]
    if integrity != [("ok",)]:
        raise ValueError("sa_holding_database_invalid")
    foreign_keys = [tuple(r) for r in conn.execute("PRAGMA foreign_key_check")]
    if foreign_keys:
        raise ValueError("sa_holding_database_invalid")
    return {"integrity_check":"ok", "foreign_key_violations":0,
            "sqlite_version":conn.execute("SELECT sqlite_version()").fetchone()[0],
            "sqlite_source_id":conn.execute("SELECT sqlite_source_id()").fetchone()[0],
            "journal_mode":conn.execute("PRAGMA journal_mode").fetchone()[0],
            "schema_version":conn.execute("PRAGMA user_version").fetchone()[0]}


def _read(path):
    conn = sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    conn.execute("BEGIN")
    return conn


def reconstruct_history(rows, identities, *, at):
    """Dated interval union only; no task, lease, proof or event is invented."""
    groups, tranches, uncertainties = defaultdict(list), {}, []
    for row in rows:
        security = identities.securities.get(row.lineage_id)
        groups[security or f"unresolved:{row.lineage_id}"].append(replace(row, security_key=security or ""))
    today = at.astimezone(ZoneInfo("America/New_York")).date()
    for key, group in sorted(groups.items()):
        reason = None
        try:
            for row in group:
                start = calendar_date(row.picked_date)
                if start > today or row.portfolio_status not in {"current", "closed"}:
                    raise ValueError
                if row.portfolio_status == "closed" and not start <= calendar_date(row.closed_date) <= today:
                    raise ValueError
                if row.portfolio_status == "current" and row.closed_date is not None:
                    raise ValueError
        except (TypeError, ValueError):
            reason = "sa_holding_date_invalid"
        if reason is None:
            try:
                tranches.update(_normalize(group, identities))
            except ValueError as exc:
                reason = str(exc)
        if reason:
            uncertainties.append({"security_key":None if key.startswith("unresolved:") else key,
                "lineage_ids":sorted({r.lineage_id for r in group}), "state":"uncertain", "reason_code":reason})
    origin = ["historical-preview", identities.fingerprint]
    periods = _periods(tranches, None, None, None, origin_key=origin)
    return HoldingProjection(digest(origin), periods, tranches, 0, {}, identities.fingerprint, uncertainties)


def _rows(conn, table):
    return [dict(r) for r in conn.execute(f"SELECT * FROM {table} ORDER BY 1")]


def _identity_proposals(picks, identities):
    proposals = {}
    for old in picks:
        if not old["is_stale"] or old["symbol"] in identities:
            continue
        candidates = [p for p in picks if not p["is_stale"] and p["picked_date"] == old["picked_date"]
                      and p["symbol"] != old["symbol"]]
        for new in candidates:
            key = (old["lineage_id"], new["lineage_id"])
            proposals[key] = {"source_ticker":old["symbol"], "successor_ticker":new["symbol"],
                "source_lineage_id":key[0], "successor_lineage_id":key[1], "status":"authority_missing",
                "evidence":"same_picked_date_only", "automatic_merge":False}
    return [proposals[k] for k in sorted(proposals)]


def preview_holding_periods(*, sa_db, profile_db, observed_at):
    at = instant(observed_at)
    with closing(_read(sa_db)) as sa, closing(_read(profile_db)) as profile:
        checks = {"sa":inspect_database(sa), "profile":inspect_database(profile)}
        projection = stored_projection(sa)
        basis = "retained_admitted" if projection else "portfolio_dates_reconstructed"
        raw = scope_rows(sa, "current") + scope_rows(sa, "closed")
        identities = read_identity_view(profile, raw)
        if projection is None:
            projection = reconstruct_history(raw, identities, at=at)
        relationship_authority = relationship_projection(sa, projection=projection)
        decisions = plan_period_article_links(sa, projection, authority=relationship_authority)
        articles, lineages, picks, links = [_rows(sa, table) for table in
            ("sa_articles", "sa_pick_lineages", "sa_alpha_picks", "sa_pick_article_links")]
        links = [r for r in links if r["revoked_at"] is None]
        authority = _read_identity_links(profile)
        tracked = {r["membership_id"]:r for r in _rows(profile, "sa_tracking_memberships")}
        bindings = {r["lineage_id"]:r for r in _rows(profile, "sa_tracking_bindings")}
        context = _context(articles, lineages, picks, links, tracked, bindings, authority)
        settings_row = profile.execute("SELECT value FROM profile_settings WHERE key=?", (ARTICLE_SETTINGS_KEY,)).fetchone()
        settings = parse_article_settings(settings_row[0] if settings_row else None)
        focuses = {pid:_effective_focus(relationship_authority, period_id=pid, candidates=decisions) for pid in projection.periods}
        slots = {pid: effective_focus_slots(relationship_authority, period_id=pid, candidates=decisions)
                 for pid in projection.periods}
        before = {pid:_linked_articles(sa, projection, pid, authority=relationship_authority)[1]
                  for pid in projection.periods} if basis == "retained_admitted" else {}
        by_article = defaultdict(list)
        for d in decisions:
            by_article[d.article_id].append(d)
        recent = set()
        for r in sa.execute("SELECT article_id,comment_event_at FROM sa_article_comments WHERE comment_event_at IS NOT NULL"):
            try:
                if at-timedelta(days=30) <= instant(r[1]) <= at:
                    recent.add(r[0])
            except ValueError:
                pass
        inventory = []
        for a in articles:
            aid = a["article_id"]
            accepted = [d for d in by_article[aid] if d.outcome == "accepted"]
            pids = sorted({d.period_id for d in accepted})
            current = [pid for pid in pids if projection.periods[pid]["state"] == "current"]
            focal = any(aid in slots[pid].values() for pid in current)
            activity = "recent_active" if aid in recent else "unknown"
            archived = bool(a["comment_archive_id"])
            bucket = ("archived_current_focus" if archived and focal else
                      "archived_current_recent_active" if archived and current and aid in recent else
                      "archived_current_activity_unknown" if archived and current else
                      "archived_other" if archived else "current_period" if current else
                      "other_period" if pids else "membership_unresolved")
            inventory.append({"article_id":aid, "published_date":a["published_date"], "body_sha256":digest(a["body_markdown"]),
                "archive_id":a["comment_archive_id"], "period_ids":pids, "activity":activity,
                "recovery_bucket":bucket, "focus_before":[p for p in before if before[p] == aid],
                "focus_proposed":[p for p in focuses if focuses[p] == aid],
                "focus_slots_proposed": {p: [slot for slot, selected in values.items() if selected == aid]
                    for p, values in slots.items() if aid in values.values()},
                "legacy_acquisition":decide_article_acquisition(aid, operation="comments", settings=settings, context=context, now=at),
                "proposed_period_scope":{"current_period":bool(current), "automatic_activation":False,
                    "reason_code":"current_period" if current else "closed_period" if pids else "membership_unresolved"}})
        columns = {r[1] for r in sa.execute("PRAGMA table_info(sa_refresh_meta)")}
        proofs = _rows(sa, "sa_refresh_meta") if "portfolio_observation_json" in columns else []
        diagnostics = ["preview_does_not_admit_live_pair"] if len(proofs) == 2 and all(r.get("portfolio_observation_json") for r in proofs) else ["scope_proof_unavailable"]
        return {"status":"ok", "preview_version":2, "observed_at":at.isoformat(), "live_admission":False,
            "projection_basis":basis, "live_pair_diagnostics":diagnostics, "database_checks":checks,
            "source_evidence_sha256":article_evidence_sha256(sa, projection),
            "periods":[projection.periods[k] for k in sorted(projection.periods)],
            "uncertainties":projection.uncertainties, "articles":inventory,
            "link_proposals":[asdict(d) for d in decisions], "identity_proposals":_identity_proposals(picks, authority),
            **focus_gaps(decisions, projection, authority=relationship_authority),
            "limitations":["preview_not_recovery_manifest", "missing_activity_is_not_inactivity",
                            "historical_dates_do_not_prove_live_current_completeness", "no_schedule_or_archive_changes"]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sa-db", required=True)
    parser.add_argument("--profile-db", required=True)
    parser.add_argument("--observed-at", required=True)
    args = parser.parse_args(argv)
    try:
        result = preview_holding_periods(sa_db=args.sa_db, profile_db=args.profile_db, observed_at=args.observed_at)
    except (sqlite3.Error, OSError, ValueError) as exc:
        code = str(exc) if isinstance(exc, ValueError) else "sa_holding_preview_unavailable"
        print(json.dumps({"status":"unavailable", "error_code":code}))
        return 1
    print(json.dumps(result, sort_keys=True, indent=2, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
