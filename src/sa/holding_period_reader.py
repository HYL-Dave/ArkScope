"""Snapshot-stable retained holding evidence; never acquires or upgrades data."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace

from src.llm_payload_limits import MAX_MODEL_PAYLOAD_BYTES
from src.sa.holding_period_articles import (
    _day, _evidence, body_only_multi_security_mention, holding_symbol_groups,
)
from src.sa.article_relationship_projection import relationship_projection, _effective_focus, effective_focus_slots, stock_promotion_suppressed
from src.sa_article_reconciliation import article_substantive, article_symbol_links
from src.sa.holding_period_store import load_projection
from src.sa.holding_periods import semantic_membership
from src.sa.portfolio_observation import instant
from src.tools.retained_read_results import (
    RetainedReadFailure, bounded_result, canonical_json, content_id, page_integer,
    require, valid_snapshot_id,
)

_LIMIT = MAX_MODEL_PAYLOAD_BYTES


def stored_projection(conn):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='sa_portfolio_period_state'").fetchone():
        return None
    return load_projection(conn)


def link_subtype(codes):
    return next((s for s in ("trim", "addition", "thesis_update") if "update_"+s in codes), None)


def _linked_articles(conn, projection, period_id, *, authority=None, prepared_articles=None):
    if authority is None:
        authority = relationship_projection(conn, projection=projection)
    rows = conn.execute(
        "SELECT k.*,m.economic_tranche_id,a.title,a.published_date,a.body_markdown,a.article_type,a.list_ticker,a.detail_ticker FROM sa_pick_article_links k "
        "JOIN sa_holding_period_members m USING(lineage_id) JOIN sa_articles a USING(article_id) "
        "WHERE m.period_id=? AND k.revoked_at IS NULL ORDER BY k.article_id,k.link_id", (period_id,)).fetchall()
    grouped, focus_candidates, substantive_by_role, mentions = {}, [], {}, {}
    period = projection.periods[period_id]
    names = dict(conn.execute("SELECT lineage_id,symbol_key FROM sa_pick_lineages"))
    holding_groups = holding_symbol_groups(projection, names)
    symbols = {period["security_key"]} | {names.get(lid) for tid in period["tranche_ids"]
                                       for lid in projection.tranches[tid]["lineage_ids"]}
    uncertain = {lid for u in projection.uncertainties for lid in u["lineage_ids"]}
    rejected = {(r[0], str(r[1])) for r in conn.execute(
        "SELECT lineage_id,article_id FROM sa_pick_article_decisions WHERE decision='rejected'")}
    for row in rows:
        r = dict(row)
        stock = authority["stock_links"][r["link_id"]]
        aid = str(r["article_id"])
        codes = json.loads(r["evidence_codes"])
        subtype = stock["update_subtype"] if stock["model_owned"] else link_subtype(codes)
        tranche = projection.tranches[r["economic_tranche_id"]]
        if (not stock["model_owned"] and r["role"] == "entry"
                and r["event_anchor_date"] == tranche["picked_date"]
                and tranche["picked_date"] != period["entry_date"]):
            subtype = "addition"
        day = _day(r["published_date"])
        precision = "date" if day and len(r["published_date"]) == 10 else "timestamp" if day else "unknown"
        key = (aid, r["role"])
        if key not in substantive_by_role:
            analysis = prepared_articles[aid] if prepared_articles is not None else None
            article = analysis.article if analysis is not None else _evidence(r)
            substantive_by_role[key] = (stock["substantive"] if stock["model_owned"] else
                analysis.substantive(r["role"] or "update") if analysis is not None else article_substantive(article, r["role"] or "update"))
            if aid not in mentions:
                links = [k for k in rows if str(k["article_id"]) == aid]
                mentions[aid] = body_only_multi_security_mention(
                    article, symbols, holding_groups, links,
                    analysis.symbol_links if analysis is not None else article_symbol_links(article.body_markdown),
                    model_authorized=any(authority["stock_links"][k["link_id"]]["model_owned"] for k in links))
        if stock["model_owned"]:
            substantive_by_role[key] = stock["substantive"]
        eligible = bool(not mentions[aid] and day and day >= max(period["entry_date"], tranche["picked_date"])
                        and (period["exit_date"] is None or day <= period["exit_date"])
                        and r["lineage_id"] not in uncertain and (r["lineage_id"], aid) not in rejected
                        and not stock_promotion_suppressed(authority, period=period, article_id=aid, role=r["role"],
                            subtype=subtype or ("entry" if r["role"] == "entry" else "full_exit")))
        focus_candidates.append(SimpleNamespace(period_id=period_id, outcome="accepted" if eligible else "conflict", role=r["role"],
            substantive=substantive_by_role[key], article_id=aid, update_subtype=subtype,
            publication_value=r["published_date"], publication_precision=precision))
        item = grouped.setdefault(aid, {"article_id":aid, "title":r["title"] or "", "published_at":r["published_date"],
            "precision":precision, "substantive":substantive_by_role[key], "roles":set(), "update_subtypes":set(), "links":[],
            "focus_exclusion":"body_multi_security_mention" if mentions[aid] else "period_evidence_unresolved",
            "first_observed_at":r["linked_at"], "source_ref":{"tool":"get_sa_article_detail", "article_id":aid}})
        if r["role"] is not None:
            item["roles"].add(r["role"])
        if substantive_by_role[key] is True:
            item["substantive"] = True
        if eligible:
            item["focus_exclusion"] = None
        if subtype:
            item["update_subtypes"].add(subtype)
        item["first_observed_at"] = min(item["first_observed_at"], r["linked_at"])
        item["links"].append({"link_id":r["link_id"], "lineage_id":r["lineage_id"], "source":stock["effective_source"],
                              "human_protected":stock["human_protected"],
                              "role":r["role"], "evidence_codes":codes, "anchor_date":r["event_anchor_date"],
                              "relationship_kind":"analysis" if r["role"] is None else "action",
                              "conversion":stock.get("conversion")})
    for item in grouped.values():
        item["roles"] = sorted(item["roles"])
        item["update_subtypes"] = sorted(item["update_subtypes"])
    focus = _effective_focus(authority, period_id=period_id, candidates=focus_candidates)
    slots = effective_focus_slots(authority, period_id=period_id, candidates=focus_candidates)
    articles = sorted(grouped.values(), key=lambda r:(_day(r["published_at"]) or "", r["article_id"]), reverse=True)
    for item in articles:
        item["is_focus"] = item["article_id"] == focus
        item["focus_slots"] = [slot for slot, aid in slots.items() if aid == item["article_id"]]
    return articles, focus


def period_reference(conn, lineage_id):
    projection = stored_projection(conn)
    if projection is None:
        return None
    row = conn.execute("SELECT period_id FROM sa_holding_period_members WHERE lineage_id=?", (lineage_id,)).fetchone()
    if not row:
        return None
    p = projection.periods[row[0]]
    articles, focus = _linked_articles(conn, projection, row[0])
    return {"period_id":row[0], "state":p["state"], "focus_article_id":focus,
            **_focus_summary(articles, p),
            "last_admitted_at":projection.last_pair["observed_at"]}


def _focus_summary(articles, period):
    from src.sa.article_link_schema import FOCUS_SLOTS
    slots = {slot: next((a["article_id"] for a in articles if slot in a["focus_slots"]), None) for slot in FOCUS_SLOTS}
    basis = "exit_main" if period["state"] == "closed" else "entry_main"
    return dict(focus_contract_version=2, focus_articles=slots, focus_basis=basis,
                focus_missing_reason="action_main_missing" if slots[basis] is None else None)


def _collections(conn, projection, pid, *, authority=None):
    period = projection.periods[pid]
    articles, focus = _linked_articles(conn, projection, pid, authority=authority)
    members = [projection.tranches[tid] for tid in period["tranche_ids"]]
    lids = {lid for t in members for lid in t["lineage_ids"]}
    reasons = set(period["boundary_reasons"])
    for u in projection.uncertainties:
        if lids.intersection(u["lineage_ids"]) or u.get("security_key") == period["security_key"]:
            reasons.add(u["reason_code"])
    summary = {k:period[k] for k in ("period_id", "security_key", "state", "entry_date", "exit_date", "precision", "source", "first_observed_at")}
    summary.update(focus_article_id=focus, member_count=len(members), article_count=len(articles), boundary_reasons=sorted(reasons))
    summary.update(_focus_summary(articles, period))
    tranches = []
    for tid in period["tranche_ids"]:
        t = projection.tranches[tid]
        for lid in t["lineage_ids"]:
            tranches.append({"economic_tranche_id":tid, "lineage_id":lid, "security_key":t["security_key"],
                "picked_date":t["picked_date"], "current":t["current"], "terminal":bool(t.get("terminal")),
                "sale_count":len(t["closed_dates"]), "last_sale_date":max(t["closed_dates"], default=None)})
    baseline = json.loads(conn.execute("SELECT baseline_json FROM sa_portfolio_period_state WHERE id=1").fetchone()[0])
    timeline = []
    for tid in period["tranche_ids"]:
        t = baseline["tranches"].get(tid)
        if not t:
            continue
        dates = [(t["picked_date"], "entry" if t["picked_date"] == period["entry_date"] else "addition")]
        dates += [(d, "exit" if period["state"] == "closed" and d == period["exit_date"] else "trim") for d in t["closed_dates"]]
        for day, kind in dates:
            timeline.append({"event_id":content_id(["baseline",tid,day,kind]), "kind":kind,
                "effective_date":day, "precision":"date", "economic_tranche_id":tid,
                "first_observed_at":period["first_observed_at"], "source":"portfolio_dates_reconstructed"})
    for r in conn.execute("SELECT source_key,kind,effective_date,first_observed_at,source FROM sa_holding_events WHERE period_id=?", (pid,)):
        timeline.append({"event_id":r[0], "kind":r[1], "effective_date":r[2], "precision":"date" if r[2] else "unknown",
                         "first_observed_at":r[3], "source":r[4]})
    for a in articles:
        timeline.append({"event_id":content_id(["article",a["article_id"]]), "kind":"article", "effective_date":a["published_at"],
            "precision":a["precision"], "article_id":a["article_id"], "roles":a["roles"], "is_focus":a["is_focus"],
            "focus_slots":a["focus_slots"],
            "source_ref":a["source_ref"], "first_observed_at":a["first_observed_at"], "source":"retained_article_link"})
    rank = {k:i for i,k in enumerate(("entry","reentry","addition","trim","exit","identity_reference","history_reconstruction","article"))}
    timeline.sort(key=lambda r:(_day(r["effective_date"]) or "",
        instant(r["effective_date"]).isoformat() if r["precision"] == "timestamp" else "",
        rank.get(r["kind"], 99), r["event_id"]))
    return summary, {"timeline":timeline, "articles":articles, "tranches":tranches}


def _article_page(row):
    # Full titles/links remain in the fingerprint; detail is read through the
    # existing article tool. Repeated tranche links do not expand the envelope.
    result = {k:v for k,v in row.items() if k not in {"links", "title"}}
    result.update(title=row["title"][:180], title_characters=len(row["title"]), link_count=len(row["links"]))
    return result


def article_period_context(conn, projection, associations):
    if projection is None:
        return {}, {}
    contexts, focuses = {}, {}
    authority = relationship_projection(conn, projection=projection)
    for pid in sorted({a["period_id"] for a in associations if a.get("period_id")}):
        summary, collections = _collections(conn, projection, pid, authority=authority)
        contexts[pid] = {"summary":summary, "collections":collections}
        focuses[pid] = summary["focus_article_id"]
    return contexts, focuses


def read_holding_period(db_path, period_id, *, view="timeline", offset=0, limit=5, snapshot_id=None):
    def failure(code):
        return {"status":"unavailable", "provider":"seeking_alpha", "retrieval":"stored", "error_code":code}
    try:
        require(type(period_id) is str and 0 < len(period_id) <= 256, "sa_holding_period_not_found")
        require(view in ("timeline", "articles", "tranches") and page_integer(offset)
                and page_integer(limit, minimum=1) and limit <= 20 and valid_snapshot_id(snapshot_id),
                "sa_holding_period_pagination_invalid")
        require(offset == 0 or snapshot_id is not None, "sa_holding_period_snapshot_required")
        with closing(sqlite3.connect(Path(db_path).resolve().as_uri()+"?mode=ro", uri=True, timeout=5)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON")
            conn.execute("BEGIN")
            projection = stored_projection(conn)
            require(projection is not None, "sa_holding_period_unavailable")
            require(period_id in projection.periods, "sa_holding_period_not_found")
            summary, collections = _collections(conn, projection, period_id)
            from src.sa.holding_link_maintenance import read_link_maintenance
            maintenance = read_link_maintenance(conn, period_id)
            from src.sa.article_review_reader import period_research_descriptors
            research_sections = period_research_descriptors(conn, period_id)
            fingerprint = content_id({"version":1, "period":summary, "collections":collections,
                "research_sections":research_sections,
                "link_maintenance":{k:v for k,v in maintenance.items() if k != "last_maintained_at"},
                "revision":projection.semantic_revision, "membership":{
                    tid:semantic_membership(projection)[tid] for tid in projection.periods[period_id]["tranche_ids"]}})
            require(snapshot_id is None or snapshot_id == fingerprint, "sa_holding_period_snapshot_changed")
            rows = collections[view]
            require(offset <= len(rows), "sa_holding_period_pagination_invalid")
            page = rows[offset:offset+limit]
            if view == "articles":
                page = [_article_page(r) for r in page]
            result = {"status":"ok", "provider":"seeking_alpha", "retrieval":"stored", "period_id":period_id,
                "period":summary, "view":view, "rows":page, "snapshot_id":fingerprint,
                "research_sections":research_sections,
                "link_maintenance":maintenance,
                "observation":{"last_admitted_at":projection.last_pair["observed_at"], "freshness":"not_live"},
                "pagination":{"offset":offset, "limit":limit, "total":len(rows),
                              "next_offset":offset+len(page) if offset+len(page) < len(rows) else None},
                "source_ref":{"tool":"get_sa_holding_period", "period_id":period_id, "view":view, "snapshot_id":fingerprint},
                "limitations":["retained_capture_not_live", "first_observed_is_not_public_event_time", "date_precision_does_not_imply_intraday_order"]}
            return bounded_result("get_sa_holding_period", result, max_bytes=_LIMIT)
    except RetainedReadFailure as exc:
        return failure(exc.code)
    except (sqlite3.Error, OSError, ValueError, TypeError, KeyError):
        return failure("sa_holding_period_unavailable")
