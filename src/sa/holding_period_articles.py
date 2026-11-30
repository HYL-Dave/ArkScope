"""Evidence-backed, preview-fenced article roles within admitted holding periods."""

from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date, datetime
import json
import re

from src.sa.article_body_quality import usable_body
from src.sa.holding_period_store import load_projection
from src.sa.holding_periods import semantic_membership
from src.sa.portfolio_observation import digest, instant
from src.sa.article_relationship_projection import (
    authority_inventory, _relationship_projection, _effective_focus,
    require_legacy_write_schema, stock_promotion_suppressed,
)
from src.sa.article_review_store import _snapshot
from src.sa_article_reconciliation import (
    ArticleAnalysis, ArticleEvidence, PickEvent, _evaluate_candidate,
)


@dataclass(frozen=True)
class PeriodArticleDecision:
    lineage_id: int
    period_id: str
    article_id: str
    role: str | None
    update_subtype: str | None
    event_anchor_date: str | None
    publication_value: str | None
    publication_precision: str
    substantive: bool | None
    rule_version: int
    evidence_codes: tuple[str, ...]
    link_source: str
    outcome: str
    link_id: int | None
    existing_role: str | None


def _day(value):
    try:
        if not isinstance(value, str):
            return None
        if len(value) == 10:
            return date.fromisoformat(value).isoformat()
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.utcoffset() is None:
            return None
        from zoneinfo import ZoneInfo
        return parsed.astimezone(ZoneInfo("America/New_York")).date().isoformat()
    except ValueError:
        return None


def _inventory(conn):
    with _snapshot(conn):
        result = {table:[dict(r) for r in conn.execute(f"SELECT * FROM {table} ORDER BY 1")]
                  for table in ("sa_articles", "sa_pick_lineages", "sa_pick_article_links", "sa_pick_article_decisions")}
        result["relationship_authority"] = authority_inventory(conn)
        return result


def article_evidence_sha256(conn, projection):
    return digest({"inventory":_inventory(conn), "periods":projection.periods,
                   "members":semantic_membership(projection), "uncertainties":projection.uncertainties})


def _evidence(row):
    body = usable_body(row["body_markdown"], title=row["title"] or "")
    return ArticleEvidence(str(row["article_id"]), row["published_date"], row["title"] or "", body,
                           row["article_type"], row["list_ticker"], row["detail_ticker"], bool(body))


_ARTICLE_INPUTS = ("article_id", "published_date", "title", "body_markdown", "article_type", "list_ticker", "detail_ticker")


@dataclass(frozen=True)
class _PreparedArticle:
    article: ArticleEvidence
    symbol_links: frozenset[str]
    substantive_by_role: tuple[tuple[str, bool | None], ...]
    candidate_text: str

    def substantive(self, role):
        return next(value for key, value in self.substantive_by_role if key == role)

    def evaluate_candidate(self, event, *, published_date):
        return _evaluate_candidate(event, replace(self.article, published_date=published_date), lambda: self.candidate_text)


@dataclass(frozen=True)
class _PreparedArticles:
    source_sha256: str
    articles: tuple[_PreparedArticle, ...]


def _article_inputs_sha256(rows):
    return digest([tuple(row[key] for key in _ARTICLE_INPUTS) for row in sorted(rows, key=lambda r: str(r["article_id"]))])


def _prepare_article_analyses(rows):
    facts = []
    for row in rows:
        analysis = ArticleAnalysis(_evidence(row))
        facts.append(_PreparedArticle(analysis.article, frozenset(analysis.symbol_links),
            tuple((role, analysis.substantive(role)) for role in ("entry", "exit", "update", "related")),
            analysis._candidate_text))
    # Only immutable derived facts survive; each transient token tree is discarded.
    return _PreparedArticles(_article_inputs_sha256(rows), tuple(facts))


def holding_symbol_groups(projection, names):
    groups = defaultdict(set)
    for tranche in projection.tranches.values():
        symbols = groups[tranche["security_key"]]
        symbols.add(tranche["security_key"])
        symbols.update(names[lid] for lid in tranche["lineage_ids"] if names.get(lid))
    return groups


def title_symbol_match(article, symbols):
    return any(s and re.search(rf"(?<![A-Z0-9.]){re.escape(s)}(?![A-Z0-9.])", article.title.upper()) for s in symbols)


def body_only_multi_security_mention(article, symbols, holding_groups, links, body_symbols, *, model_authorized=False):
    if model_authorized:
        return False
    explicit = {str(s).strip().upper() for s in (article.list_ticker, article.detail_ticker) if s}
    if len(explicit) == 1 and explicit & symbols or title_symbol_match(article, symbols):
        return False
    # A stored automatic thesis update is not independent evidence. Explicit
    # event links and user choices are; multiple tranches count as one security.
    if any(k["link_source"] == "user" or k["role"] in {"entry", "exit"}
           or {"update_trim", "update_addition"}.intersection(json.loads(k["evidence_codes"])) for k in links):
        return False
    return bool(body_symbols & symbols) and sum(bool(body_symbols & group) for group in holding_groups.values()) >= 3


def _role(period, tranche, day, existing, near_entry=False):
    from src.sa.portfolio_action_roles import portfolio_action
    if existing and existing["role"] is None:
        return None, None, None
    # A read/planning pass must not migrate historical addition bindings.
    if (existing and existing["role"] == "entry"
            and existing["event_anchor_date"] == tranche["picked_date"]
            and tranche["picked_date"] != period["entry_date"]):
        return "entry", "addition", existing["event_anchor_date"]
    if day == tranche["picked_date"]:
        action = portfolio_action(period, tranche, day)
        if action is None:
            return None, None, None
        role, subtype = action
        return role, subtype if role == "update" else None, day
    sales = tranche["closed_dates"]
    anchor = existing["event_anchor_date"] if existing and existing["event_anchor_date"] in sales else day
    if anchor in sales:
        if period["state"] == "closed" and anchor == period["exit_date"]:
            return "exit", None, anchor
        return "update", "trim", anchor
    if existing and existing["role"] == "entry" and existing["event_anchor_date"] == tranche["picked_date"]:
        return "entry", "addition" if tranche["picked_date"] > period["entry_date"] else None, tranche["picked_date"]
    if near_entry:
        action = portfolio_action(period, tranche, tranche["picked_date"])
        if action is None:
            return None, None, None
        role, subtype = action
        return role, subtype if role == "update" else None, tranche["picked_date"]
    if existing and existing["role"] == "update":
        from src.sa.holding_period_reader import link_subtype
        return "update", link_subtype(json.loads(existing["evidence_codes"])) or "thesis_update", existing["event_anchor_date"]
    return None, None, None


def plan_period_article_links(conn, projection, *, authority=None, prepared_articles=None) -> tuple[PeriodArticleDecision, ...]:
    with _snapshot(conn):
        inventory = _inventory(conn)
        if authority is None:
            authority = _relationship_projection(conn, projection, inventory["relationship_authority"])
    if prepared_articles is not None:
        if prepared_articles.source_sha256 != _article_inputs_sha256(inventory["sa_articles"]):
            raise ValueError("relationship_refresh_sources_changed")
        analyses = prepared_articles.articles
    else:
        analyses = (ArticleAnalysis(_evidence(row)) for row in inventory["sa_articles"])
    active = list(authority["stock_links"].values())
    names = {r["lineage_id"]:r["symbol_key"] for r in inventory["sa_pick_lineages"]}
    holding_groups = holding_symbol_groups(projection, names)
    uncertain = {lid for u in projection.uncertainties for lid in u["lineage_ids"]}
    result = []
    for analysis in analyses:
        article = analysis.article
        day = _day(article.published_date)
        explicit = {str(s).strip().upper() for s in (article.list_ticker, article.detail_ticker) if s}
        body_symbols = analysis.symbol_links
        matches = []
        for pid, period in projection.periods.items():
            tids = period["tranche_ids"]
            members = [(lid, projection.tranches[tid]) for tid in tids for lid in projection.tranches[tid]["lineage_ids"]]
            symbols = {period["security_key"]} | {names.get(lid) for lid, _ in members}
            links = [k for k in active if str(k["article_id"]) == article.article_id and k["lineage_id"] in {lid for lid, _ in members}]
            in_period = bool(day and period["entry_date"] <= day and (period["exit_date"] is None or day <= period["exit_date"]))
            title_match = title_symbol_match(article, symbols)
            provider = len(explicit) == 1 and bool(explicit & symbols)
            body_match = bool(body_symbols & symbols) and not explicit
            if links or in_period and (provider or body_match or title_match):
                mention = body_only_multi_security_mention(article, symbols, holding_groups, links, body_symbols,
                    model_authorized=any(k["model_owned"] for k in links))
                matches.append((pid, period, members, links, provider, body_match, in_period, mention, title_match))
        for pid, period, members, links, provider, body_match, in_period, mention, title_match in matches:
            # Provider-only evidence at a shared date boundary cannot pick one
            # of two periods. Explicit lineage links resolve that ambiguity.
            ambiguous = not links and sum(p[1]["security_key"] == period["security_key"] for p in matches) > 1
            for lid, tranche in members:
                relevant = [k for k in links if k["lineage_id"] == lid]
                if links and not relevant:
                    continue
                for existing in relevant or [None]:
                    codes = ["period_article_rule_v1"]
                    near_entry = False
                    if day and 0 < (date.fromisoformat(day) - date.fromisoformat(tranche["picked_date"])).days <= 3:
                        entry = analysis.evaluate_candidate(PickEvent(lid, period["security_key"], "", "entry", tranche["picked_date"]),
                                                            published_date=day)
                        near_entry = entry.date_band == "near" and entry.auto_eligible
                    role, subtype, anchor = _role(period, tranche, day, existing, near_entry)
                    model_owned = bool(existing and existing["model_owned"])
                    if model_owned:
                        role, subtype, anchor = existing["role"], existing["update_subtype"], existing["event_anchor_date"]
                    if near_entry and role == "entry":
                        codes.extend(("date_near", "role_entry_strong"))
                    if mention:
                        role, subtype, anchor = "related", None, None
                        codes.append("body_multi_security_mention")
                    substantive = existing["substantive"] if model_owned else analysis.substantive(role or "update")
                    codes.append("substantive_true" if substantive is True else "substantive_false" if substantive is False else "substantive_unknown")
                    if subtype:
                        codes.append("update_"+subtype)
                    if existing:
                        codes.append("accepted_period_link")
                    elif provider:
                        codes.append("provider_symbol")
                    elif body_match:
                        codes.append("body_symbol_link")
                    else:
                        codes.append("title_symbol_only")
                    if title_match:
                        codes.append("title_symbol")
                    supported = bool(existing or provider or body_match)
                    event_supported = role in {"entry", "exit"} or subtype in {"trim", "addition"}
                    analysis_supported = role is None and substantive is True and in_period
                    outcome = "accepted" if not mention and supported and (existing or event_supported or analysis_supported) else "candidate"
                    if role is None and existing is None:
                        from src.sa.article_link_writer import analysis_carrier
                        if lid != analysis_carrier(period, projection.tranches):
                            continue
                    if (not model_owned and (len(explicit) > 1 or explicit and not provider and not existing) or not day
                            or not in_period or day < tranche["picked_date"] or ambiguous or lid in uncertain):
                        outcome = "conflict" if existing else "candidate"
                        codes.append("period_evidence_unresolved")
                    source = existing["effective_source"] if existing else "auto"
                    if existing and source == "user" and role != existing["role"]:
                        outcome = "conflict"
                        codes.append("user_link_conflict")
                    if any(d["lineage_id"] == lid and str(d["article_id"]) == article.article_id
                           and d["decision"] == "rejected" for d in inventory["sa_pick_article_decisions"]):
                        outcome = "conflict"
                        codes.append("user_rejected")
                    if model_owned:
                        codes = json.loads(existing["evidence_codes"])
                    elif existing and existing["role"] == role:
                        prior_codes = json.loads(existing["evidence_codes"])
                        codes = [c for c in prior_codes if isinstance(c, str)
                                 and not c.startswith(("period_article_rule_", "substantive_", "update_"))] + codes
                    if stock_promotion_suppressed(authority, period=period, article_id=article.article_id,
                                                  role=role, subtype=subtype or ("entry" if role == "entry" else "full_exit")):
                        continue
                    codes = sorted(set(codes))
                    result.append(PeriodArticleDecision(lid, pid, article.article_id, role, subtype, anchor,
                        article.published_date, "date" if day and len(article.published_date) == 10 else "timestamp" if day else "unknown",
                        substantive, 1, tuple(codes), source, outcome,
                        existing["link_id"] if existing else None, existing["role"] if existing else None))
    slots = defaultdict(set)
    for d in result:
        if d.role in {"entry", "exit"} and d.outcome == "accepted":
            slots[(d.lineage_id, d.role, d.event_anchor_date)].add(d.article_id)
    protected = []
    for d in result:
        if d.role in {"entry", "exit"} and d.outcome == "accepted" and d.link_id is None:
            occupied = any(k["lineage_id"] == d.lineage_id and k["role"] == d.role
                           and (d.role == "entry" or k["event_anchor_date"] == d.event_anchor_date)
                           and str(k["article_id"]) != d.article_id for k in active)
            if occupied or len(slots[(d.lineage_id, d.role, d.event_anchor_date)]) > 1:
                d = replace(d, outcome="candidate", evidence_codes=d.evidence_codes+(
                    "active_event_link_retained" if occupied else "ambiguous_article_candidates",))
        protected.append(d)
    return tuple(sorted(protected, key=lambda d:(d.period_id, d.article_id, d.lineage_id, d.link_id or 0)))


def _order(decision):
    value = decision.publication_value or ""
    aid = decision.article_id
    clock = instant(value).isoformat() if decision.publication_precision == "timestamp" else ""
    return _day(value) or "", clock, int(aid) if aid.isdigit() else -1, aid


def select_focus_slots(decisions, *, period_id, closed=False):
    eligible = [d for d in decisions if d.period_id == period_id and d.outcome == "accepted"
                and d.substantive is True and d.role in {None, "entry", "exit", "update"}]
    def main(role):
        ids = {d.article_id for d in eligible if d.role == role
               and getattr(d, "update_subtype", None) != "addition"}
        return next(iter(ids)) if len(ids) == 1 else None
    return dict(entry_main=main("entry"), exit_main=main("exit") if closed else None,
                latest_analysis=max(eligible, key=_order).article_id if eligible else None)


def select_focus(decisions, *, period_id, closed=False):
    slots = select_focus_slots(decisions, period_id=period_id, closed=closed)
    return slots["exit_main" if closed else "entry_main"]


def focus_gaps(decisions, projection, *, authority=None):
    missing, unknown = [], []
    for pid, period in sorted(projection.periods.items()):
        associated = [d for d in decisions if d.period_id == pid]
        focus = (select_focus(decisions, period_id=pid, closed=period["state"] == "closed") if authority is None else
                 _effective_focus(authority, period_id=pid, candidates=decisions))
        if focus is None:
            missing.append({"period_id":pid, "security_key":period["security_key"], "reason_code":"focus_missing",
                            "entry_date":period["entry_date"], "exit_date":period["exit_date"],
                            "article_ids":sorted({d.article_id for d in associated})})
        if associated:
            latest = max(associated, key=_order)
            if latest.substantive is None:
                unknown.append({"period_id":pid, "article_id":latest.article_id, "published_date":latest.publication_value,
                                "reason_code":"substantive_unknown"})
    return {"focus_missing_periods":missing, "newest_substantive_unknown_periods":unknown}


def apply_period_article_links(conn, decisions, *, expected_evidence_sha256):
    if not conn.in_transaction:
        raise ValueError("sa_holding_transaction_required")
    require_legacy_write_schema(conn)
    projection = load_projection(conn)
    if projection is None or article_evidence_sha256(conn, projection) != expected_evidence_sha256:
        raise ValueError("sa_holding_article_source_changed")
    if tuple(decisions) != plan_period_article_links(conn, projection):
        raise ValueError("sa_holding_article_decision_changed")
    from src.sa_capture_store import now_ts
    applied, corrected = 0, 0
    conn.execute("SAVEPOINT holding_article_apply")
    try:
        for decision in decisions:
            if decision.outcome != "accepted":
                continue
            if decision.link_source in {"user", "llm"}:
                continue
            if decision.link_id is not None and (decision.update_subtype == "thesis_update"
                    or (decision.existing_role, decision.update_subtype) == ("entry", "addition")):
                continue
            stored_codes = sorted(set(decision.evidence_codes) | {"accepted_period_link"})
            if decision.link_id is not None and decision.existing_role == decision.role:
                old = conn.execute("SELECT evidence_codes FROM sa_pick_article_links WHERE link_id=?", (decision.link_id,)).fetchone()[0]
                if json.loads(old) != stored_codes:
                    changed = conn.execute("UPDATE sa_pick_article_links SET evidence_codes=? "
                        "WHERE link_id=? AND link_source='auto' AND revoked_at IS NULL "
                        "AND NOT EXISTS (SELECT 1 FROM main.sa_article_link_provenance p "
                        "WHERE p.link_id=sa_pick_article_links.link_id)", (json.dumps(stored_codes), decision.link_id))
                    applied += changed.rowcount
                continue
            stamp = now_ts()
            if decision.link_id is not None:
                changed = conn.execute("UPDATE sa_pick_article_links SET revoked_at=? "
                    "WHERE link_id=? AND link_source='auto' AND revoked_at IS NULL "
                    "AND NOT EXISTS (SELECT 1 FROM main.sa_article_link_provenance p "
                    "WHERE p.link_id=sa_pick_article_links.link_id)", (stamp, decision.link_id))
                if not changed.rowcount:
                    continue
                corrected += changed.rowcount
            from src.sa.article_link_writer import insert_stock_link
            inserted = insert_stock_link(conn, lineage_id=decision.lineage_id, article_id=decision.article_id,
                role=decision.role, anchor=decision.event_anchor_date, source="auto", codes=stored_codes,
                at=stamp, period_id=decision.period_id, supersedes=decision.link_id, writer="rules")
            applied += int(inserted is not None)
        from src.sa.holding_link_maintenance import activate_period_links
        activate_period_links(conn, at=now_ts())
        conn.execute("RELEASE holding_article_apply")
    except Exception:
        conn.execute("ROLLBACK TO holding_article_apply")
        conn.execute("RELEASE holding_article_apply")
        raise
    return {"status":"ok", "applied":applied, "corrected":corrected,
            "conflicts":sum(d.outcome == "conflict" for d in decisions)}
