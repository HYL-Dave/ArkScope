"""SQLite persistence and projections for Alpha Picks article reconciliation."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from collections.abc import Collection, Sequence
from typing import Any

from . import sa_capture_store as capture_store
from .sa.article_body_quality import assess_body, usable_body
from .sqlite_id_sets import integer_ids_json, text_ids_query
from .sa_article_reconciliation import (
    ArticleEvidence,
    CandidateEvaluation,
    PickEvent,
    ReconciliationDecision,
    decide_reconciliation,
    evaluate_candidate,
    normalize_symbol,
)


MAX_EVENTS_PER_RECONCILIATION = 100
MAX_CANDIDATES_PER_EVENT = 20


def resolve_lineage(conn: sqlite3.Connection, *, symbol: str, picked_date: str) -> int:
    symbol_key = normalize_symbol(symbol)
    canonical_date = capture_store.canon_date(picked_date)
    if not symbol_key or not canonical_date:
        raise ValueError("symbol and picked_date are required for Alpha Picks lineage")
    conn.execute(
        "INSERT OR IGNORE INTO sa_pick_lineages(symbol_key, picked_date, created_at) "
        "VALUES (?, ?, ?)",
        (symbol_key, canonical_date, capture_store.now_ts()),
    )
    row = conn.execute(
        "SELECT lineage_id FROM sa_pick_lineages WHERE symbol_key=? AND picked_date=?",
        (symbol_key, canonical_date),
    ).fetchone()
    if row is None:
        raise RuntimeError("failed to resolve Alpha Picks lineage")
    return int(row[0])


def _lineage_ids_clause(lineage_ids: Collection[int] | None) -> tuple[str, list[str]]:
    if lineage_ids is None:
        return "", []
    normalized = sorted({int(value) for value in lineage_ids if int(value) > 0})
    if not normalized:
        return " AND 0", []
    return " AND l.lineage_id IN (SELECT value FROM json_each(?))", [integer_ids_json(normalized)]


def list_events(
    conn: sqlite3.Connection,
    *,
    lineage_ids: Collection[int] | None = None,
) -> list[dict[str, Any]]:
    lineage_clause, params = _lineage_ids_clause(lineage_ids)
    rows = conn.execute(
        "SELECT l.lineage_id, l.symbol_key, l.picked_date, "
        "COALESCE((SELECT p.company FROM sa_alpha_picks p "
        " WHERE p.lineage_id=l.lineage_id "
        " ORDER BY p.is_stale ASC, (p.portfolio_status='current') DESC, p.id DESC LIMIT 1), '') "
        "AS company "
        "FROM sa_pick_lineages l WHERE EXISTS ("
        " SELECT 1 FROM sa_alpha_picks p WHERE p.lineage_id=l.lineage_id)"
        + lineage_clause
        + " ORDER BY l.symbol_key, l.picked_date, l.lineage_id",
        tuple(params),
    ).fetchall()
    from src.sa.holding_period_store import load_projection
    projection = load_projection(conn) if conn.execute(
        "SELECT 1 FROM sqlite_master WHERE name='sa_portfolio_period_state'").fetchone() else None
    members = {lid:(p, projection.tranches[tid]) for p in projection.periods.values()
               for tid in p["tranche_ids"] for lid in projection.tranches[tid]["lineage_ids"]} if projection else {}
    uncertain = {lid for u in projection.uncertainties for lid in u["lineage_ids"]} if projection else set()
    events: list[dict[str, Any]] = []
    for row in rows:
        base = {
            "lineage_id": int(row["lineage_id"]),
            "symbol": row["symbol_key"],
            "company": row["company"],
        }
        from src.sa.portfolio_action_roles import portfolio_action
        member = members.get(row["lineage_id"])
        role, subtype, reason = "entry", "entry", None
        if member and row["lineage_id"] not in uncertain:
            if row["picked_date"] != member[0]["entry_date"]:
                role, subtype, reason = "update", "addition", "holding_update_requires_preview"
            if portfolio_action(*member, row["picked_date"], role=role) is None:
                reason = "holding_action_date_ambiguous"
        events.append({
            **base,
            "role": role,
            "subtype": subtype,
            "event_anchor_date": row["picked_date"],
            "reason_code": reason,
        })
        closed_rows = conn.execute(
            "SELECT DISTINCT closed_date FROM sa_alpha_picks "
            "WHERE lineage_id=? AND portfolio_status='closed' "
            "ORDER BY (closed_date IS NULL), closed_date",
            (row["lineage_id"],),
        ).fetchall()
        for closed_row in closed_rows:
            anchor = capture_store.canon_date(closed_row["closed_date"])
            role, reason = "exit", "holding_exit_unconfirmed" if anchor else "missing_event_anchor"
            member = members.get(row["lineage_id"])
            if member and row["lineage_id"] not in uncertain and anchor in member[1]["closed_dates"]:
                period, _ = member
                if period["state"] == "closed" and anchor == period["exit_date"]:
                    reason = None
                else:
                    role, reason = "update", "holding_update_requires_preview"
                if portfolio_action(*member, anchor, role=role) is None:
                    reason = "holding_action_date_ambiguous"
            events.append({
                **base,
                "role": role,
                "subtype": "trim" if role == "update" else "full_exit",
                "event_anchor_date": anchor,
                "reason_code": reason,
            })
    return events


def _find_event(
    conn: sqlite3.Connection,
    *,
    lineage_id: int,
    role: str,
    event_anchor_date: str | None,
) -> dict[str, Any]:
    canonical_anchor = capture_store.canon_date(event_anchor_date)
    matches = [
        event
        for event in list_events(conn, lineage_ids=[lineage_id])
        if event["role"] == role and event["event_anchor_date"] == canonical_anchor
    ]
    if len(matches) != 1:
        raise ValueError("reconciliation event not found or ambiguous")
    return matches[0]


def _current_link(
    conn: sqlite3.Connection,
    *,
    lineage_id: int,
    role: str,
    event_anchor_date: str | None,
) -> sqlite3.Row | None:
    if role == "entry":
        return conn.execute(
            "SELECT * FROM sa_pick_article_links "
            "WHERE lineage_id=? AND role='entry' AND revoked_at IS NULL",
            (lineage_id,),
        ).fetchone()
    return conn.execute(
        "SELECT * FROM sa_pick_article_links "
        "WHERE lineage_id=? AND role=? AND event_anchor_date=? "
        "AND revoked_at IS NULL",
        (lineage_id, role, event_anchor_date),
    ).fetchone()


def _article_evidence(row: sqlite3.Row) -> ArticleEvidence:
    body = usable_body(row["body_markdown"], title=row["title"] or "")
    return ArticleEvidence(
        article_id=str(row["article_id"]),
        published_date=row["published_date"],
        title=row["title"] or "",
        body_markdown=body,
        article_type=row["article_type"],
        list_ticker=row["list_ticker"],
        detail_ticker=row["detail_ticker"],
        has_content=bool(body),
    )


def _pick_event(event: dict[str, Any]) -> PickEvent:
    return PickEvent(
        lineage_id=int(event["lineage_id"]),
        symbol_key=str(event["symbol"]),
        company=str(event["company"] or ""),
        role=event["role"],
        event_anchor_date=event["event_anchor_date"],
    )


def _candidate_predicate(
    conn: sqlite3.Connection,
    event: dict[str, Any],
    *,
    article_ids: Collection[str] | None = None,
) -> tuple[str, list[Any]]:
    anchor = event["event_anchor_date"]
    if not anchor:
        return "0", []
    params: list[Any] = []
    predicates: list[str] = []
    if article_ids is not None:
        normalized_ids = sorted({str(value) for value in article_ids if str(value)})
        if not normalized_ids:
            return "0", []
        ids_query, ids_params = text_ids_query(conn, normalized_ids)
        predicates.append(f"a.article_id IN ({ids_query})")
        params.extend(ids_params)
    predicates.append(
        "(ABS(julianday(a.published_date) - julianday(?)) <= 3 "
        " OR a.article_id IN (SELECT canonical_article_id FROM sa_alpha_picks "
        " WHERE lineage_id=? AND canonical_article_id IS NOT NULL))"
    )
    params.extend((anchor, event["lineage_id"]))
    return " AND ".join(predicates), params


def _candidate_rows(
    conn: sqlite3.Connection,
    event: dict[str, Any],
    *,
    article_ids: Collection[str] | None = None,
    limit: int = MAX_CANDIDATES_PER_EVENT,
) -> list[sqlite3.Row]:
    predicate, params = _candidate_predicate(conn, event, article_ids=article_ids)
    return conn.execute(
        "SELECT a.* FROM sa_articles a WHERE "
        + predicate
        + " ORDER BY (a.published_date IS NULL), a.published_date DESC, a.article_id DESC "
        "LIMIT ?",
        (*params, max(1, min(int(limit), MAX_CANDIDATES_PER_EVENT))),
    ).fetchall()


def review_candidate_rows(
    conn: sqlite3.Connection,
    event: dict[str, Any],
    *,
    article_ids: tuple[str, ...] | None = None,
    limit: int = MAX_CANDIDATES_PER_EVENT,
) -> tuple[list[sqlite3.Row], int]:
    """Count the full predicate; the caller owns snapshot transaction consistency."""
    if type(limit) is not int or not 1 <= limit <= MAX_CANDIDATES_PER_EVENT:
        raise ValueError("review candidate limit must be between 1 and 20")
    predicate, params = _candidate_predicate(conn, event, article_ids=article_ids)
    count = conn.execute("SELECT COUNT(*) FROM sa_articles a WHERE " + predicate, params).fetchone()[0]
    rows = _candidate_rows(conn, event, article_ids=article_ids, limit=limit)
    return rows, count


def _rejected_ids(conn: sqlite3.Connection, event: dict[str, Any]) -> set[str]:
    if not event["event_anchor_date"]:
        return set()
    from src.sa.portfolio_action_roles import action_aliases
    roles = tuple(sorted(action_aliases(event["role"], event.get("subtype"))))
    placeholders = ",".join("?" for _ in roles)
    rows = conn.execute(
        "SELECT article_id FROM sa_pick_article_decisions "
        f"WHERE lineage_id=? AND role IN ({placeholders}) AND event_anchor_date=? AND decision='rejected'",
        (event["lineage_id"], *roles, event["event_anchor_date"]),
    ).fetchall()
    return {str(row[0]) for row in rows}


def _evaluation_for_article(
    conn: sqlite3.Connection,
    event: dict[str, Any],
    article_id: str,
) -> tuple[sqlite3.Row, CandidateEvaluation]:
    article = conn.execute(
        "SELECT * FROM sa_articles WHERE article_id=?", (article_id,)
    ).fetchone()
    if article is None:
        raise ValueError("article not found")
    evaluation = evaluate_candidate(_pick_event(event), _article_evidence(article))
    if event["reason_code"]:
        evaluation = replace(evaluation, auto_eligible=False, reason_code=event["reason_code"])
    if event["role"] == "update":
        evaluation = replace(evaluation, evidence_codes=tuple(sorted(set(evaluation.evidence_codes) | {"update_" + event["subtype"]})))
    return article, evaluation


def project_entry_article(conn, *, lineage_id, article, linked_at):
    body = usable_body(article["body_markdown"], title=article["title"] or "")
    if body:
        conn.execute(
            "UPDATE sa_alpha_picks SET canonical_article_id=?, detail_report=?, "
            "detail_fetched_at=?, updated_at=? WHERE lineage_id=?",
            (str(article["article_id"]), body, article["detail_fetched_at"], linked_at, lineage_id),
        )
    else:
        conn.execute("UPDATE sa_alpha_picks SET canonical_article_id=?, updated_at=? WHERE lineage_id=?",
                     (str(article["article_id"]), linked_at, lineage_id))


def accept_link(
    conn: sqlite3.Connection,
    *,
    lineage_id: int,
    role: str,
    event_anchor_date: str,
    article_id: str,
    link_source: str,
    evidence_codes: Sequence[str],
    replace_link_id: int | None = None,
) -> dict[str, Any]:
    if role not in ("entry", "exit", "update") or link_source != "user":
        raise ValueError("invalid reconciliation link role or source")
    from .sa.article_relationship_owner import legacy_human_relationship
    return legacy_human_relationship(conn, action=dict(kind="legacy_accept", lineage_id=int(lineage_id),
        role=role, event_anchor_date=event_anchor_date, article_id=str(article_id),
        evidence_codes=[str(value) for value in evidence_codes if str(value)], replace_link_id=replace_link_id))


def reject_candidate(
    conn: sqlite3.Connection,
    *,
    lineage_id: int,
    role: str,
    event_anchor_date: str,
    article_id: str,
    reason_code: str,
) -> dict[str, Any]:
    if role not in ("entry", "exit"):
        raise ValueError("invalid rejection role")
    from .sa.article_relationship_owner import legacy_human_relationship
    return legacy_human_relationship(conn, action=dict(kind="legacy_reject", lineage_id=int(lineage_id),
        role=role, event_anchor_date=event_anchor_date, article_id=str(article_id), reason_code=str(reason_code)))


def _decision(
    conn: sqlite3.Connection,
    event: dict[str, Any],
    *,
    article_ids: Collection[str] | None = None,
) -> tuple[Any, list[sqlite3.Row]]:
    rows = _candidate_rows(conn, event, article_ids=article_ids)
    rejected = _rejected_ids(conn, event)
    decision = decide_reconciliation(
        _pick_event(event),
        [_article_evidence(row) for row in rows],
        rejected_article_ids=rejected,
    )
    if event["reason_code"]:
        decision = ReconciliationDecision(None, tuple(
            replace(c, auto_eligible=False, reason_code=event["reason_code"], needs_enrichment=False,
                    evidence_codes=tuple(sorted(set(c.evidence_codes) | ({"update_" + event["subtype"]} if event["role"] == "update" else set()))))
            for c in decision.candidates), event["reason_code"])
    return decision, rows


def reconcile_events(
    conn: sqlite3.Connection,
    *,
    lineage_ids: Collection[int] | None,
    article_ids: Collection[str] | None,
    max_events: int,
    enrichment_limit: int,
) -> dict[str, Any]:
    event_limit = max(1, min(int(max_events), MAX_EVENTS_PER_RECONCILIATION))
    events = list_events(conn, lineage_ids=lineage_ids)
    selected: list[tuple[dict[str, Any], Any, list[sqlite3.Row]]] = []
    for event in events:
        if len(selected) >= event_limit:
            break
        if _current_link(
            conn,
            lineage_id=event["lineage_id"],
            role=event["role"],
            event_anchor_date=event["event_anchor_date"],
        ) is not None:
            continue
        decision, rows = _decision(conn, event, article_ids=article_ids)
        if article_ids is not None and not rows:
            continue
        selected.append((event, decision, rows))

    enrichment_rows: dict[str, tuple[str, str | None]] = {}
    for event, decision, rows in selected:
        by_id = {str(row["article_id"]): row for row in rows}
        for candidate in decision.candidates:
            if candidate.needs_enrichment and candidate.article_id in by_id:
                row = by_id[candidate.article_id]
                enrichment_rows[candidate.article_id] = (
                    str(row["url"]),
                    row["published_date"],
                )

    ordered_enrichment = sorted(
        enrichment_rows.items(),
        key=lambda item: (item[1][1] or "", item[0]),
        reverse=True,
    )[:max(0, int(enrichment_limit))]
    return {
        "status": "ok",
        "events_scanned": len(selected),
        "auto_linked": 0,
        "review_required": len(selected),
        "enrichment": [
            {"article_id": article_id, "url": values[0]}
            for article_id, values in ordered_enrichment
        ],
    }


def _candidate_projection(
    row: sqlite3.Row,
    evaluation: CandidateEvaluation,
    *,
    current_link: sqlite3.Row | None,
) -> dict[str, Any]:
    quality = assess_body(row["body_markdown"], title=row["title"] or "")
    return {
        "article_id": str(row["article_id"]),
        "url": str(row["url"]),
        "published_date": row["published_date"],
        "title": row["title"],
        "evidence_codes": list(evaluation.evidence_codes),
        "reason_code": evaluation.reason_code,
        "content_state": "missing" if quality["status"] == "not_captured" else quality["status"],
        "requires_confirmation": (
            not evaluation.auto_eligible
            or (
                current_link is not None
                and str(current_link["article_id"]) != str(row["article_id"])
            )
        ),
    }


def list_review_queue(conn: sqlite3.Connection, *, limit: int) -> dict[str, Any]:
    projected: list[dict[str, Any]] = []
    for event in list_events(conn):
        current = _current_link(
            conn,
            lineage_id=event["lineage_id"],
            role=event["role"],
            event_anchor_date=event["event_anchor_date"],
        )
        if current is not None:
            continue
        obsolete = _current_link(conn, lineage_id=event["lineage_id"],
                                 role="entry" if event["subtype"] == "addition" else "exit",
                                 event_anchor_date=event["event_anchor_date"]) if event["role"] == "update" else None
        decision, rows = _decision(conn, event)
        by_id = {str(row["article_id"]): row for row in rows}
        candidates = [
            _candidate_projection(by_id[item.article_id], item, current_link=obsolete)
            for item in decision.candidates
            if item.article_id in by_id
        ]
        reason_code = event["reason_code"] or decision.reason_code or "review_required"
        projected.append({
            "lineage_id": event["lineage_id"],
            "symbol": event["symbol"],
            "company": event["company"],
            "role": event["role"],
            "subtype": event["subtype"],
            "event_anchor_date": event["event_anchor_date"],
            "reason_code": reason_code,
            "current_link": {"link_id":obsolete["link_id"], "role":obsolete["role"],
                             "article_id":str(obsolete["article_id"])} if obsolete is not None else None,
            "candidates": candidates,
        })
    total = len(projected)
    return {"events": projected[:max(0, int(limit))], "total": total}


def resolve_event(
    conn: sqlite3.Connection,
    *,
    symbol: str,
    role: str,
    event_anchor_date: str,
) -> dict[str, Any]:
    symbol_key = normalize_symbol(symbol)
    anchor = capture_store.canon_date(event_anchor_date)
    if not symbol_key or role not in ("entry", "exit", "update") or not anchor:
        return {"status": "event_not_found"}
    if role == "update":
        lids = [row[0] for row in conn.execute(
            "SELECT lineage_id FROM sa_pick_lineages WHERE symbol_key=?", (symbol_key,))]
        events = [event for event in list_events(conn, lineage_ids=lids) if event["role"] == "update"
                  and event["event_anchor_date"] == anchor] if lids else []
        if not events:
            return {"status": "event_not_found"}
        if len(events) != 1 or events[0]["reason_code"] != "holding_update_requires_preview":
            return {"status": "ambiguous_event"}
        return dict(status="ok", lineage_id=events[0]["lineage_id"], symbol=symbol_key,
                    role=role, subtype=events[0]["subtype"], event_anchor_date=anchor)
    if role == "entry":
        rows = conn.execute(
            "SELECT lineage_id FROM sa_pick_lineages WHERE symbol_key=? AND picked_date=?",
            (symbol_key, anchor),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT DISTINCT l.lineage_id FROM sa_pick_lineages l "
            "JOIN sa_alpha_picks p ON p.lineage_id=l.lineage_id "
            "WHERE l.symbol_key=? AND p.portfolio_status='closed' AND p.closed_date=?",
            (symbol_key, anchor),
        ).fetchall()
    if not rows:
        return {"status": "event_not_found"}
    if len(rows) != 1:
        return {"status": "ambiguous_event"}
    return {
        "status": "ok",
        "lineage_id": int(rows[0][0]),
        "symbol": symbol_key,
        "role": role,
        "event_anchor_date": anchor,
    }


def preview_legacy_links(conn: sqlite3.Connection, *, limit: int) -> dict[str, Any]:
    rows = conn.execute(
        "SELECT DISTINCT l.lineage_id, l.symbol_key, l.picked_date, "
        "p.canonical_article_id, a.* "
        "FROM sa_pick_lineages l "
        "JOIN sa_alpha_picks p ON p.lineage_id=l.lineage_id "
        "JOIN sa_articles a ON a.article_id=p.canonical_article_id "
        "WHERE p.canonical_article_id IS NOT NULL "
        "ORDER BY l.symbol_key, l.picked_date, a.article_id"
    ).fetchall()
    items = []
    for row in rows:
        company_row = conn.execute(
            "SELECT company FROM sa_alpha_picks WHERE lineage_id=? ORDER BY id DESC LIMIT 1",
            (row["lineage_id"],),
        ).fetchone()
        event = PickEvent(
            int(row["lineage_id"]),
            row["symbol_key"],
            company_row[0] if company_row else "",
            "entry",
            row["picked_date"],
        )
        evaluation = evaluate_candidate(event, _article_evidence(row))
        items.append({
            "lineage_id": int(row["lineage_id"]),
            "symbol": row["symbol_key"],
            "event_anchor_date": row["picked_date"],
            "article_id": str(row["canonical_article_id"]),
            "evidence_codes": list(evaluation.evidence_codes),
            "reason_code": evaluation.reason_code,
        })
    return {"items": items[:max(0, int(limit))], "total": len(items)}
