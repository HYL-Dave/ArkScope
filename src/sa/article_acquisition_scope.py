"""Read-only article eligibility; historical closure is not a security exclusion."""

from __future__ import annotations

from collections import defaultdict
from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
import sqlite3
from typing import Literal
from zoneinfo import ZoneInfo

from src.active_universe import _read_identity_links, _IdentityLinksInvalid
from src.sa.article_body_recovery import _cohorts, _memberships, _provider_identity, _read_inventory, _safe_url
from src.sa.article_acquisition_settings import ArticleAcquisitionSettings
from src.sa import list_comment_refresh
from src.sa.article_relationship_projection import canonical_article_id, canonical_pick_authority, relationship_projection
from src.sa.holding_period_reader import stored_projection
from src.sa_tracking_memberships import SaTrackingMembershipStore, _identity
from src.tools.retained_read_results import content_id


def _read_tracking_authority(profile_db):
    with closing(sqlite3.connect(Path(profile_db).resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        if not SaTrackingMembershipStore.installed(conn):
            raise ValueError("tracking_schema_absent")
        identities = _read_identity_links(conn)
        tracked = {r["membership_id"]: dict(r) for r in conn.execute(
            "SELECT * FROM sa_tracking_memberships ORDER BY membership_id")}
        bindings = {r["lineage_id"]: dict(r) for r in conn.execute(
            "SELECT * FROM sa_tracking_bindings ORDER BY lineage_id")}
    return tracked, bindings, identities


def read_article_scope_context(*, sa_db: str | Path, profile_db: str | Path) -> dict:
    try:
        inventory = _read_inventory(sa_db)
        articles, lineages, picks, links = inventory
        tracked, bindings, identities = _read_tracking_authority(profile_db)
        # Fail closed if the capture changed between its snapshot and authority read.
        check = _read_inventory(sa_db)
        if content_id(inventory) != content_id(check):
            raise ValueError("source_changed")
        result = _context(articles, lineages, picks, links, tracked, bindings, identities)
        result["inventory_id"] = content_id(inventory)
        return result
    except (sqlite3.Error, OSError, ValueError, _IdentityLinksInvalid):
        return {"status": "unavailable", "error_code": "sa_article_scope_unavailable",
                "context_id": None, "articles": {}, "cohorts": {}, "securities": {}, "exclusions": []}


def _context(articles, lineages, picks, links, tracked, bindings, identities):
    cohorts = _cohorts(lineages, picks, links)
    securities = defaultdict(list)
    exclusions = []
    for lid, cohort in cohorts.items():
        binding = bindings.get(lid, {})
        member = tracked.get(binding.get("membership_id"), {})
        security = _identity(cohort["symbol"], identities)
        cohort["security"] = security
        reason = member.get("reason")
        if member and (binding["ticker"], binding["picked_date"]) != (cohort["symbol"], cohort["picked_date"]):
            raise ValueError("tracking_binding_conflict")
        state = "unknown"
        if reason == "terminal_delisting":
            state = "terminal"
        elif member.get("removed_at") and not member.get("current_tracking"):
            state = "removed"
        elif member.get("accepted_at") and reason not in {"identity_ambiguous", "related_security"}:
            if member.get("current_tracking"):
                state = "current"
            elif member.get("portfolio_status") == "closed":
                state = "former"
            # A newer capture may await writer-side tracking reconciliation. Do not
            # resurrect a stale Current or infer an exit from an unapplied snapshot.
            observed = cohort.get("latest_snapshot_at")
            if observed and observed > binding.get("observed_at", ""):
                expected = "current" if cohort["membership_status"] == "current" else "former"
                if cohort["membership_status"] == "unknown" or state != expected:
                    state = "unknown"
        cohort["effective_membership"] = state
        if state in {"terminal", "removed"}:
            exclusions.append({"lineage_id": lid, "security": security, "reason": state})
        securities[security].append(lid)
    by_article = defaultdict(list)
    for link in links:
        by_article[link["article_id"]].append(link)
    decisions = {}
    for article in articles:
        canonical = sorted({p["lineage_id"] for p in picks if canonical_article_id(p) == article["article_id"] and p.get("lineage_id") is not None})
        memberships, conflicts = _memberships(article, cohorts, by_article[article["article_id"]])
        direct = {m["lineage_id"] for m in memberships if m["basis"] in {"accepted_link", "canonical_id"}}
        has_stock_association = bool(direct or by_article[article["article_id"]] or canonical)
        provider, _ = _provider_identity(article)
        if not direct and provider:
            identity = _identity(provider, identities)
            direct = set(securities.get(identity, []))
        candidate_only = not direct
        if not direct:
            direct = {m["lineage_id"] for m in memberships if m["basis"] == "entry_candidate"}
        states = {cohorts[lid]["effective_membership"] for lid in direct}
        if not by_article[article["article_id"]] and "terminal" in states and "current" in states:
            conflicts.append("reused_symbol_without_article_binding")
        # Only expand ordinary retained cohorts to current cohorts of the same
        # established identity. An old terminal/removal cannot be undone by reuse.
        ordinary = {lid for lid in direct if cohorts[lid]["effective_membership"] in {"current", "former"}}
        current = any(cohorts[other]["effective_membership"] == "current"
                      for lid in ordinary for other in securities[cohorts[lid]["security"]])
        state = ("current" if current else "former" if "former" in states else
                 "terminal" if "terminal" in states else "removed" if "removed" in states else "unknown")
        decisions[article["article_id"]] = {
            "article_id": article["article_id"],
            "effective_membership": state, "conflict": bool(conflicts),
            "candidate_only": candidate_only,
            "lineage_ids": sorted(direct),
            "published_date": article.get("published_date"),
            "comment_archive_id": article.get("comment_archive_id"),
            "article_type": article.get("article_type"),
            "url": _safe_url(article.get("url"), article["article_id"]),
            "provider_identity": provider,
            "has_stock_association": has_stock_association,
            "source_fingerprint": _comment_source_fingerprint(article, by_article[article["article_id"]], canonical),
        }
        decisions[article["article_id"]]["authority_fingerprint"] = content_id({
            "membership": state, "conflicts": sorted(conflicts), "candidate_only": candidate_only,
            "lineages": [(lid, cohorts[lid]["security"], cohorts[lid]["effective_membership"]) for lid in sorted(direct)]})
    result = {"status": "ok", "articles": decisions, "cohorts": cohorts,
              "securities": dict(securities), "exclusions": exclusions}
    # Internal sets used for candidate recognition are not JSON provenance.
    result["cohorts"] = {lid: {k: v for k, v in c.items() if not k.startswith("_")}
                         for lid, c in cohorts.items()}
    result["context_id"] = content_id(result)
    return result


def comment_acquisition_exclusion(article: dict, settings: ArticleAcquisitionSettings, *, now: datetime | None = None) -> str | None:
    """Retention gate shared by planning, claim, save and structure recording."""
    if article.get("comment_archive_id"):
        return "sa_article_comments_archived"
    if settings.comment_scope == "alpha_picks_only" and not list_comment_refresh.matches_source(
            article.get("article_id"), article.get("url")):
        return "sa_article_comments_source_excluded"
    if not settings.comment_max_article_age_days and settings.comment_scope != "alpha_picks_only":
        return None
    raw = article.get("published_date")
    try:
        published = date.fromisoformat(raw) if isinstance(raw, str) and len(raw) == 10 else None
    except ValueError:
        published = None
    if published is None:
        return "sa_article_comments_age_unknown"
    current = now or datetime.now(timezone.utc)
    age = (current.astimezone(ZoneInfo("America/New_York")).date() - published).days
    if age < 0:
        return "sa_article_comments_age_future"
    if settings.comment_max_article_age_days and age > settings.comment_max_article_age_days:
        return "sa_article_comments_age_excluded"
    return None


def portfolio_comment_window(item: dict, *, now: datetime | None = None, settings=None) -> dict | None:
    """An unlinked portfolio article has a publication-date admission window."""
    if (item.get("article_type") not in {"recap", "commentary", "webinar"}
            or item.get("provider_identity") or item.get("has_stock_association")):
        return None
    if list_comment_refresh.window(item.get("article_id"), item, now, settings=settings) is not None:
        return None  # A verified list article uses the shared recent/repair path.
    result = {"comment_acquisition_kind": "portfolio_article",
              "required_comment_scan_scope": "recent", "comment_admission_until": None,
              "allowed": False, "reason_code": None}
    if not item.get("url"):
        return result | {"reason_code": "sa_portfolio_article_url_invalid"}
    raw = item.get("published_date")
    try:
        published = date.fromisoformat(raw) if isinstance(raw, str) and len(raw) == 10 else None
        deadline = datetime.combine(published + timedelta(days=31), time(), ZoneInfo("America/New_York")) if published else None
    except (ValueError, OverflowError):
        deadline = None
    if deadline is None:
        return result | {"reason_code": "sa_article_comments_age_unknown"}
    result["comment_admission_until"] = deadline.astimezone(timezone.utc).isoformat()
    age = ((now or datetime.now(timezone.utc)).astimezone(ZoneInfo("America/New_York")).date() - published).days
    reason = ("sa_article_comments_age_future" if age < 0 else
              "sa_portfolio_article_window_expired" if age > 30 else None)
    return result | {"allowed": reason is None, "reason_code": reason}


def _comment_source_fingerprint(article, links, canonical):
    return content_id({"article": {key: article.get(key) for key in (
        "article_id", "title", "published_date", "article_type", "url", "ticker", "list_ticker", "detail_ticker", "comment_archive_id")},
        "links": sorted((row["link_id"], row["lineage_id"], row["role"]) for row in links),
        "canonical_lineages": canonical})


def read_comment_scope_source(conn, article_id, *, authority=None):
    """Read the relevant capture evidence inside the caller's transaction."""
    row = conn.execute("SELECT article_id,title,published_date,article_type,url,ticker,list_ticker,detail_ticker,comment_archive_id "
                       "FROM sa_articles WHERE article_id=?", (article_id,)).fetchone()
    if row is None:
        raise ValueError("sa_article_not_retained")
    article = dict(row)
    if authority is None:
        authority = relationship_projection(conn, projection=stored_projection(conn))
    links = [r for r in authority["stock_links"].values() if str(r["article_id"]) == article_id]
    picks = canonical_pick_authority([dict(r) for r in conn.execute(
        "SELECT DISTINCT lineage_id,canonical_article_id FROM sa_alpha_picks "
        "WHERE canonical_article_id=? AND lineage_id IS NOT NULL ORDER BY lineage_id", (article_id,))], authority)
    canonical = [p["lineage_id"] for p in picks if canonical_article_id(p) is not None]
    return {**article, "url": _safe_url(article.get("url"), article_id),
            "provider_identity": _provider_identity(article)[0], "has_stock_association": bool(links or canonical),
            "source_fingerprint": _comment_source_fingerprint(article, links, canonical)}


def _writer_comment_authority(conn, article, *, authority=None):
    # Reuse scope semantics for this article, without reading any retained bodies.
    from src.app_records_store import resolve_profile_state_db_path
    tracked, bindings, identities = _read_tracking_authority(resolve_profile_state_db_path())
    if authority is None:
        authority = relationship_projection(conn, projection=stored_projection(conn))
    lineages = [dict(row) for row in conn.execute("SELECT * FROM sa_pick_lineages ORDER BY lineage_id")]
    picks = canonical_pick_authority([dict(row) for row in conn.execute("SELECT * FROM sa_alpha_picks ORDER BY id")], authority)
    links = list(authority["stock_links"].values())
    return _context([article], lineages, picks, links, tracked, bindings, identities)["articles"][article["article_id"]]


def portfolio_comment_write_gate(conn, article_id, authorization, policy, *, settings=None):
    """A browser proof is not authority; this accepts only server-produced data."""
    relationships = relationship_projection(conn, projection=stored_projection(conn))
    item = read_comment_scope_source(conn, article_id, authority=relationships)
    window = portfolio_comment_window(item, settings=settings)
    if window is None and authorization is None:
        return None, False  # Preserve the existing stock writer contract.
    if window is not None and not window["allowed"]:
        return window["reason_code"], True
    if window is None or (isinstance(authorization, dict) and
            authorization.get("source_fingerprint") != item["source_fingerprint"]):
        return "sa_portfolio_article_source_changed", True
    if (not isinstance(authorization, dict) or authorization.get("article_id") != article_id
            or not authorization.get("context_id") or any(authorization.get(key) != window[key] for key in (
                "comment_acquisition_kind", "required_comment_scan_scope", "comment_admission_until"))):
        return "sa_portfolio_article_authorization_missing", True
    if not policy or policy["scope"] != "recent":
        return "sa_portfolio_article_recent_required", True
    try:
        authority = _writer_comment_authority(conn, item, authority=relationships)
    except (sqlite3.Error, OSError, ValueError, _IdentityLinksInvalid):
        return "sa_portfolio_article_source_changed", True
    if authority["authority_fingerprint"] != authorization.get("authority_fingerprint"):
        return "sa_portfolio_article_source_changed", True
    return None, True


def decide_article_acquisition(article_id: str, *, operation: Literal["body", "comments"],
                               settings: ArticleAcquisitionSettings, context: dict,
                               now: datetime | None = None) -> dict:
    result = {"allowed": False, "reason_code": None, "effective_membership": "unknown",
              "context_id": context.get("context_id"), "comment_acquisition_kind": None,
              "required_comment_scan_scope": None, "comment_admission_until": None}
    if operation not in {"body", "comments"}:
        return result | {"reason_code": "sa_article_operation_invalid"}
    if context.get("status") != "ok":
        return result | {"reason_code": "sa_article_scope_unavailable"}
    item = context.get("articles", {}).get(article_id)
    if item is None:
        return result | {"reason_code": "sa_article_not_retained"}
    state = item["effective_membership"]
    result["effective_membership"] = state
    if operation == "comments":
        exclusion = comment_acquisition_exclusion(item, settings, now=now)
        if exclusion:
            return result | {"reason_code": exclusion}
        until = list_comment_refresh.window(article_id, item, now, settings=settings)
        if until:
            return result | {"allowed": True, "comment_acquisition_kind": list_comment_refresh.KIND,
                             "comment_admission_until": until}
    if item.get("conflict"):
        return result | {"reason_code": "sa_article_identity_conflict"}
    if state in {"terminal", "removed"}:
        return result | {"reason_code": "sa_article_permanently_excluded" if state == "terminal" else "sa_article_membership_removed"}
    if operation == "comments":
        window = portfolio_comment_window(item, now=now, settings=settings)
        if window is not None:
            return result | window
    if operation == "comments" and item.get("candidate_only"):
        return result | {"reason_code": "sa_article_membership_unresolved"}
    allowed = (state == "current" or operation == "body" and settings.body_scope == "all_retained"
               or operation == "comments" and settings.comment_scope == "tracked" and state == "former")
    return result | {"allowed": allowed, "reason_code": None if allowed else
                     "sa_article_former_out_of_scope" if state == "former" else "sa_article_membership_unresolved"}
