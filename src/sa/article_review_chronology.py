"""Workbench-only dates: the frozen comparison and today's local holdings are distinct."""

from collections import defaultdict
from datetime import date
import sqlite3

from src.sa.article_review_evidence import review_article_identity
from src.sa.holding_period_articles import _day
from src.sa.holding_period_store import load_projection
from src.sa.portfolio_action_roles import portfolio_action


def _action(period, tranches, key):
    matching = [t for t in tranches if key.lineage_id in t.get("lineage_ids", ())
                and t.get("security_key") and t["security_key"] == period.get("security_key")]
    if len(matching) == 1:
        action = portfolio_action(period, matching[0], key.event_anchor_date, role=key.role)
        return action[1] if action else None
    return None


def _membership(periods):
    changes = []
    for p in periods:
        start, end = p["entry_date"], p["exit_date"]
        if (not start or _day(start) != start or p["state"] not in {"closed", "current"}
                or (p["state"] == "closed") != (end is not None)
                or end is not None and (_day(end) != end or end < start)):
            return None
        changes.append((start, "entry", p["period_id"]))
        if end:
            changes.append((end, "full_exit", p["period_id"]))
    if not changes:
        return None
    last = max(d for d, _, _ in changes)
    latest = [(a, pid) for d, a, pid in changes if d == last]
    action, pid = latest[0] if len(latest) == 1 else ("same_day", None)
    if action == "entry":
        period = next(p for p in periods if p["period_id"] == pid)
        if period.get("boundary_reasons"):
            return None
        if any(p["exit_date"] and p["exit_date"] < last for p in periods):
            action = "reentry"
    return last, action, pid


def live_events(conn, packet):
    """One holdings snapshot per page; no article title or ticker used as an identity."""
    if not packet.events:
        return {}
    try:
        projection = load_projection(conn)
        if not projection:
            return {}
        periods = defaultdict(list)
        for p in projection.periods.values():
            periods[p["security_key"]].append(p)
        frozen = {p.period_id: p for p in packet.periods}
        identities = {i.identity_id: set(i.lineage_ids) for i in packet.identities}
        changes = {}
        for sec in {p.identity_id for p in frozen.values()}:
            group = periods[sec]
            lids = identities.get(sec, set()) | {lid for p in group for tid in p["tranche_ids"]
                    for lid in projection.tranches[tid]["lineage_ids"]}
            if any(u.get("security_key") == sec or lids.intersection(u["lineage_ids"])
                   for u in projection.uncertainties):
                continue
            latest = _membership(group)
            if latest is None:
                continue
            changes[sec] = latest
        observations = {}
        pids = {pid for _, _, pid in changes.values() if pid is not None}
        if pids:
            for pid, day, direction, at in conn.execute(
                    "SELECT period_id, effective_date, CASE kind WHEN 'exit' THEN 'full_exit' ELSE 'entry' END, "
                    "min(first_observed_at) FROM sa_holding_events WHERE source='paired_observation' "
                    "AND kind IN ('entry','reentry','exit') AND period_id IN (" + ",".join("?" for _ in pids) +
                    ") GROUP BY 1, 2, 3", tuple(pids)):
                observations[pid, day, direction] = at
        latest_by_security = {}
        for sec, (day, action, pid) in changes.items():
            direction = "entry" if action == "reentry" else action
            latest_by_security[sec] = dict(day=day, action=action, observed_at=observations.get((pid, day, direction)),
                                           as_of=projection.last_pair.get("observed_at"))
        links = defaultdict(list)
        lids = {e.key.lineage_id for e in packet.events}
        for lid, role, link_id, aid, anchor, title in conn.execute(
                "SELECT l.lineage_id,l.role,l.link_id,l.article_id,l.event_anchor_date,a.title "
                "FROM sa_pick_article_links l LEFT JOIN sa_articles a ON a.article_id=l.article_id "
                "WHERE l.revoked_at IS NULL AND l.role IN ('entry','exit') AND l.lineage_id IN (" +
                ",".join("?" for _ in lids) + ")", tuple(lids)):
            links[lid, role, None if role == "entry" else anchor].append((link_id, aid, anchor, title))
        result = {}
        for e in packet.events:
            key = e.key
            period = projection.periods.get(key.period_id)
            if not period or period["security_key"] != frozen[key.period_id].identity_id:
                continue
            sec = period["security_key"]
            tranches = [projection.tranches[tid] for tid in period["tranche_ids"]]
            if not any(key.lineage_id in t["lineage_ids"] for t in tranches):
                continue
            current_action = _action(period, tranches, key)
            # Only an entry or a full exit has a single event article slot here.
            editable = sec in changes and current_action in {"entry", "full_exit"}
            link = None
            if editable:
                record = links[key.lineage_id, key.role, None if key.role == "entry" else key.event_anchor_date]
                editable = len(record) <= 1 and all(r[2] == key.event_anchor_date for r in record)
                if editable and record:
                    link = dict(link_id=record[0][0], article_id=str(record[0][1]), title=record[0][3])
            result[e.event_id] = dict(latest=latest_by_security.get(sec), current_action=current_action,
                                      editable=editable, link=link)
        return result
    except (sqlite3.Error, KeyError, TypeError, ValueError, AttributeError):
        # Missing/incompatible live holdings must never prevent a historical read.
        return {}


def article_dates(articles, *, event=None, decision=None):
    choice = (decision or {}).get("event_choice") or {}
    alternatives = {r["article_id"]: r for r in choice.get("alternatives", ())}
    kinds = {r["article_id"]: r["kinds"] for r in (decision or {}).get("article_kinds", ())}
    anchor = date.fromisoformat(event.key.event_anchor_date) if event else None
    rows = []
    for a in articles:
        day = _day(a.publication_value) if a.publication_precision != "unknown" else None
        alternative = alternatives.get(a.article_id, {})
        quotes = []
        for cite in alternative.get("evidence", ()):
            if cite["kind"] != "paragraph":
                continue
            start, end = cite["start"], cite["end"]
            if 0 <= start < end <= len(a.body) and a.body[start:end] == cite["quote"] and cite["quote"] not in quotes:
                quotes.append(cite["quote"])
        rows.append(dict(article_id=a.article_id, title=a.title, review_source=review_article_identity(a),
            published_at=a.publication_value if day else None,
            precision=a.publication_precision if day else "unknown", day=day,
            delta=(date.fromisoformat(day) - anchor).days if day and anchor else None,
            kinds=kinds.get(a.article_id, []), assessment=alternative.get("assessment"), reason=alternative.get("reason"),
            quotes=quotes))
    if event:
        rows.sort(key=lambda r: (r["delta"] is None, abs(r["delta"] or 0), r["delta"] or 0, r["article_id"]))
    return rows


def event_dates(event, period, live, decision):
    action = None if period.uncertainties else _action(period.facts.data, (t.data for t in period.tranches), event.key)
    live = live.get(event.event_id, {})
    choice = (decision or {}).get("event_choice")
    return dict(symbol=event.symbol, company=event.company, key=event.key.model_dump(mode="json"),
        action=action, identity_id=period.identity_id, latest=live.get("latest"),
        can_correct=bool(live.get("editable") and live["current_action"] == action),
        current_link=live.get("link"), outcome=(decision or {}).get("event_outcome"),
        nominated=choice.get("selected_article_id") if choice else None)
