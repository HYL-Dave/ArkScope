"""
Seeking Alpha Alpha Picks tool functions.

7 tools: get_sa_alpha_picks, get_sa_pick_detail, refresh_sa_alpha_picks,
         get_sa_articles, get_sa_article_detail, get_sa_market_news,
         list_high_value_comments
All require DAL. Alpha Picks tools are category="portfolio"; market news + comments are category="news".
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote, urlsplit

from src.app_records_store import resolve_profile_state_db_path
from src.service.job_runs_store import read_job_activity_if_exists
from src.tools.retained_read_results import RetainedReadFailure, SA_ARTICLE_DEFAULT_BODY_LIMIT, page_integer

logger = logging.getLogger(__name__)

_DISABLED_MSG = (
    "Seeking Alpha Alpha Picks is not enabled. "
    "To enable: set seeking_alpha.enabled: true in the active profile's user_profile.yaml "
    "and install the SA Alpha Picks Chrome extension (see extensions/sa_alpha_picks/)"
)

SA_STORE_ACTIVITY_JOB_NAMES = frozenset(
    {
        "sa_alpha_picks_refresh",
        "sa_alpha_picks_body_repair",
        "sa_alpha_picks_comment_repair",
        "sa_company_financial_capture",
        "sa_extension:manual_fetch",
        "sa_market_news_refresh",
        "sa_market_news_retry_recorded",
        "sa_market_news_incident_recovery",
        "sa_market_news_repair",
        "extract_sa_comment_signals",
    }
)


def _is_sa_enabled() -> bool:
    """Check if SA Alpha Picks is enabled in config."""
    try:
        from src.agents.config import get_agent_config
        return get_agent_config().sa_enabled
    except Exception:
        return False


def _get_client(dal):
    """Create SAAlphaPicksClient with config values."""
    from src.agents.config import get_agent_config
    from data_sources.sa_alpha_picks_client import SAAlphaPicksClient

    config = get_agent_config()
    return SAAlphaPicksClient(
        dal=dal,
        cache_hours=config.sa_cache_hours,
        detail_cache_days=config.sa_detail_cache_days,
    )


def get_sa_alpha_picks(
    dal: Any, status: str = "all", sector: Optional[str] = None
) -> Dict:
    """Get SA Alpha Picks portfolio (cached, auto-refresh if stale).

    Returns current and/or closed picks with freshness metadata.
    is_partial = not (freshness.current.ok and freshness.closed.ok).
    """
    if not _is_sa_enabled():
        return {"message": _DISABLED_MSG}

    try:
        client = _get_client(dal)
        result = client.get_portfolio()

        if "error" in result and result["error"]:
            return result

        # Filter by status
        response = {}
        if status in ("all", "current"):
            response["current"] = result.get("current", [])
        if status in ("all", "closed"):
            response["closed"] = result.get("closed", [])

        # Filter by sector if specified
        if sector:
            sector_lower = sector.lower()
            for key in ("current", "closed"):
                if key in response:
                    response[key] = [
                        p for p in response[key]
                        if (p.get("sector") or "").lower().startswith(sector_lower)
                    ]

        response["freshness"] = result.get("freshness", {})
        response["is_partial"] = result.get("is_partial", False)
        if result.get("stale_warning"):
            response["stale_warning"] = result["stale_warning"]
        if result.get("refresh_hint"):
            response["refresh_hint"] = result["refresh_hint"]
        return response

    except Exception as e:
        logger.error("get_sa_alpha_picks error: %s", e)
        return {"error": str(e)}


def get_sa_pick_detail(
    dal: Any, symbol: str, picked_date: Optional[str] = None, related_offset: int = 0,
) -> Dict:
    """Get detail for a specific Alpha Pick.

    picked_date=None: latest current (non-stale first), then stale, then hint.
    """
    if not _is_sa_enabled():
        return {"message": _DISABLED_MSG}

    if not page_integer(related_offset):
        return {"status": "invalid_request", "error_code": "sa_pick_related_offset_invalid"}

    try:
        client = _get_client(dal)
        result = client.get_pick_detail(symbol, picked_date, related_offset=related_offset)

        if result is None:
            # Check if symbol exists in closed
            closed = dal.get_sa_portfolio(portfolio_status="closed", symbol=symbol)
            if closed:
                latest = sorted(closed, key=lambda x: x.get("picked_date", ""), reverse=True)[0]
                return {
                    "error": None,
                    "detail": None,
                    "hint": (
                        f"{symbol} is not in current Alpha Picks. "
                        f"It was picked on {latest.get('picked_date', '?')} (now closed). "
                        f"Use: /ap {symbol} {latest.get('picked_date', '')}"
                    ),
                }
            return {"error": f"{symbol} not found in Alpha Picks"}

        return result

    except RetainedReadFailure as e:
        return {"status": "unavailable", "error_code": e.code}
    except Exception as e:
        logger.error("get_sa_pick_detail error: %s", e)
        return {"error": str(e)}


def refresh_sa_alpha_picks(dal: Any) -> Dict:
    """Return current SA data state + refresh instructions (read-only status).

    Actual refresh is done by the Chrome extension. This returns cached data
    with a refresh_hint directing the user to click the extension.

    Read-only: this does not modify profile/universe state. An explicit, gated
    "follow Alpha Picks" action (``profile_state_write``) is a desktop-phase
    tool — see ARKSCOPE_TOOL_CATALOG §1.5.
    """
    if not _is_sa_enabled():
        return {"message": _DISABLED_MSG}

    try:
        client = _get_client(dal)
        return client.refresh_portfolio()
    except Exception as e:
        logger.error("refresh_sa_alpha_picks error: %s", e)
        return {"error": str(e)}


def get_sa_articles(
    dal: Any,
    ticker: Optional[str] = None,
    keyword: Optional[str] = None,
    article_type: Optional[str] = None,
    limit: int = 10,
) -> Dict:
    """Search SA Alpha Picks articles.

    Returns article list with title, date, ticker, type, comments_count.
    Use get_sa_article_detail for available article text and independent comments.
    """
    if not _is_sa_enabled():
        return {"message": _DISABLED_MSG}

    try:
        articles = dal.get_sa_articles(
            ticker=ticker, keyword=keyword,
            article_type=article_type, limit=limit,
        )
        return {"articles": articles, "count": len(articles)}
    except RetainedReadFailure as e:
        return {"status": "unavailable", "error_code": e.code}
    except Exception as e:
        logger.error("get_sa_articles error: %s", e)
        return {"error": str(e)}


def get_sa_article_detail(
    dal: Any, article_id: str, body_offset: int = 0, body_limit: int = SA_ARTICLE_DEFAULT_BODY_LIMIT,
    comment_offset: int = 0, comment_limit: int = 2,
    comment_id: Optional[str] = None, comment_text_offset: int = 0,
    comment_text_limit: int = 500, snapshot_id: Optional[str] = None,
    association_offset: int = 0, association_limit: int = 1,
) -> Dict:
    """Read stored Markdown and flat comments with parent IDs, never acquire.

    Return snapshot_id on every page; continuation offsets require that ID.
    Long comments have their own text continuation, addressed by comment_id.
    Body and comment capture coverage are independent, not completeness claims.
    Image URLs are remote references, not image pixels or chart values.
    """
    from src.sa.article_reader import article_unavailable, read_article

    if not _is_sa_enabled():
        return article_unavailable("sa_disabled")

    path = getattr(getattr(dal, "_backend", None), "_sa_db", None)
    if not isinstance(path, (str, Path)):
        return article_unavailable("sa_article_backend_unavailable")
    from src.sa.article_acquisition_settings import load_article_settings
    from src.data_source_routing import DataSourcePolicyFailure
    try:
        comment_settings = load_article_settings(dal)
    except DataSourcePolicyFailure as exc:
        return article_unavailable(exc.code)
    return read_article(
        path, article_id, body_offset=body_offset, body_limit=body_limit,
        comment_offset=comment_offset, comment_limit=comment_limit,
        comment_id=comment_id, comment_text_offset=comment_text_offset,
        comment_text_limit=comment_text_limit, snapshot_id=snapshot_id, comment_settings=comment_settings,
        association_offset=association_offset, association_limit=association_limit,
    )


def get_sa_holding_period(dal: Any, period_id: str, view: str = "timeline", offset: int = 0,
                          limit: int = 5, snapshot_id: Optional[str] = None) -> Dict:
    """Read retained period evidence only; continuation requires its snapshot."""
    if not _is_sa_enabled():
        return {"status":"unavailable", "provider":"seeking_alpha", "retrieval":"stored", "error_code":"sa_disabled"}
    return dal.get_sa_holding_period(period_id, view=view, offset=offset, limit=limit, snapshot_id=snapshot_id)


def get_sa_article_review(dal: Any, batch_id: str, view: str = "units", offset: int = 0,
                          limit: int = 5, snapshot_id: Optional[str] = None) -> Dict:
    """Read a stored review batch; never start or resume a review."""
    if not _is_sa_enabled():
        return {"status": "unavailable", "provider": "seeking_alpha", "retrieval": "stored", "error_code": "sa_disabled"}
    return dal.get_sa_article_review(batch_id, view=view, offset=offset, limit=limit, snapshot_id=snapshot_id)


def get_sa_article_review_evidence(dal: Any, decision_id: str, offset: int = 0, limit: int = 2,
                                   text_offset: int = 0, text_limit: int = 1000,
                                   snapshot_id: Optional[str] = None) -> Dict:
    """Read paged stored evidence references, never image pixels or acquisition."""
    if not _is_sa_enabled():
        return {"status": "unavailable", "provider": "seeking_alpha", "retrieval": "stored", "error_code": "sa_disabled"}
    return dal.get_sa_article_review_evidence(decision_id, offset=offset, limit=limit,
        text_offset=text_offset, text_limit=text_limit, snapshot_id=snapshot_id)


def get_sa_article_research(dal: Any, target: dict, section: str = "stock_analysis", q: Optional[str] = None,
                            published_from: Optional[str] = None, published_to: Optional[str] = None,
                            offset: int = 0, limit: int = 5, snapshot_id: Optional[str] = None) -> Dict:
    """Read stored stock, background or incidental relationships for an explicit target."""
    if not _is_sa_enabled():
        return {"status": "unavailable", "provider": "seeking_alpha", "retrieval": "stored", "error_code": "sa_disabled"}
    return dal.get_sa_article_research(target, section=section, q=q, published_from=published_from,
        published_to=published_to, offset=offset, limit=limit, snapshot_id=snapshot_id)


def get_sa_market_news(
    dal: Any,
    ticker: Optional[str] = None,
    keyword: Optional[str] = None,
    limit: int = 20,
) -> Dict:
    """Search recent Seeking Alpha market-news items.

    Returns metadata-only feed items captured from /market-news: title, URL,
    tickers, publish time text, summary, and comment count. When detail pages
    have been fetched, results also include `body_markdown` and `detail_fetched_at`.
    The Chrome extension performs the refresh; this tool reads the local DB cache.
    """
    if not _is_sa_enabled():
        return {"message": _DISABLED_MSG}

    try:
        items = dal.get_sa_market_news(ticker=ticker, keyword=keyword, limit=limit)
        return {"items": items, "count": len(items)}
    except Exception as e:
        logger.error("get_sa_market_news error: %s", e)
        return {"error": str(e)}


def list_high_value_comments(
    dal: Any,
    window_days: int = 7,
    ticker: Optional[str] = None,
    min_score: float = 2.0,
    limit: int = 20,
) -> Dict:
    """List high-scoring SA comments within a time window.

    Reads from sa_comment_signals (rule-based extraction; see
    docs/design/SA_COMMENT_INTELLIGENCE_PLAN.md §5.1). Comments are ranked
    by ``high_value_score`` (0..10 weighted sum of ticker mentions, keyword
    bucket hits, external links, and log(upvotes)).

    Args:
        window_days: lookback using corrected comment event time (1..90).
        ticker: optional filter — only comments whose ``ticker_mentions``
            includes this symbol (case-insensitive).
        min_score: cutoff (default 2.0). Anything below is filtered out.
        limit: max comments returned (1..50).

    Returns:
        ``{count, window_days, min_score, comments: [{...}]}`` where each
        comment dict carries: comment_id, article_id, commenter, comment_date,
        upvotes, preview (first 300 chars), high_value_score, ticker_mentions,
        candidate_mentions, keyword_buckets, needs_verification.
    """
    if not _is_sa_enabled():
        return {"message": _DISABLED_MSG}

    backend = getattr(dal, "_backend", None)
    if backend is None:
        return {
            "error": "SA capture local backend unavailable.",
            "comments": [],
            "count": 0,
        }

    try:
        from src.sa.comment_signals import RULE_SET_VERSION as _CURRENT_VERSION
        window_days = max(1, min(int(window_days), 90))
        limit = max(1, min(int(limit), 50))
        min_score = float(min_score)

        rows, unknown_count = _query_high_value_comments_local(
            backend._sa_db,
            window_days=window_days,
            min_score=min_score,
            rule_set_version=_CURRENT_VERSION,
            ticker=ticker,
            limit=limit,
        )

        comments: List[Dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            cd = d.get("comment_date")
            if cd is not None and hasattr(cd, "isoformat"):
                d["comment_date"] = cd.isoformat()
            score = d.get("high_value_score")
            if score is not None:
                d["high_value_score"] = float(score)
            comments.append(d)

        return {
            "count": len(comments),
            "window_days": window_days,
            "min_score": min_score,
            "rule_set_version": _CURRENT_VERSION,
            "ticker_filter": ticker.upper() if ticker else None,
            "comments": comments,
            "data_quality": {"unknown_event_time_in_fetched_window": unknown_count},
        }
    except Exception as e:
        logger.error("list_high_value_comments error: %s", e)
        return {"error": str(e), "comments": [], "count": 0}


def _query_high_value_comments_local(
    sa_db: str,
    *,
    window_days: int,
    min_score: float,
    rule_set_version: str,
    ticker: Optional[str],
    limit: int,
) -> tuple[List[Dict[str, Any]], int]:
    """Read high-value comments from sa_capture.db.

    Mention junctions are returned as Python lists, keyword buckets as decoded
    objects, and ``needs_verification`` as a bool.
    """
    from src import sa_capture_store as store

    from src.sa.comment_time import canonical_event
    now = datetime.now(timezone.utc)
    cutoff = canonical_event(now - timedelta(days=window_days))
    params: List[Any] = [cutoff, min_score, rule_set_version]
    ticker_clause = ""
    if ticker:
        ticker_clause = (
            " AND EXISTS (SELECT 1 FROM sa_signal_ticker_mentions tm "
            "WHERE tm.comment_row_id = s.comment_row_id AND tm.ticker = ?)"
        )
        params.append(ticker.upper())
    params.append(limit)

    conn = store.connect(sa_db, read_only=True)
    try:
        from src.sa.comment_time_read import CommentTimeSQL
        conn.execute("BEGIN")
        event = CommentTimeSQL(conn, "c")
        unknown_count = event.unknown_in_fetched_window(conn, cutoff, canonical_event(now), ticker=ticker)
        rows = conn.execute(
            f"""
            SELECT
                c.id AS comment_row_id,
                c.article_id,
                c.comment_id,
                c.commenter,
                c.upvotes,
                {event.projection},
                substr(c.comment_text, 1, 300) AS preview,
                s.high_value_score,
                s.keyword_buckets,
                s.needs_verification,
                s.rule_set_version
            FROM sa_comment_signals s
            JOIN sa_article_comments c ON c.id = s.comment_row_id
            WHERE {event.event} >= ?
              AND s.high_value_score >= ?
              AND s.rule_set_version = ?
              {ticker_clause}
            ORDER BY s.high_value_score DESC, {event.event} DESC, c.id DESC
            LIMIT ?
            """,
            tuple(params),
        ).fetchall()

        # Reassemble mention junctions with one query per table, not per row.
        row_ids = [r["comment_row_id"] for r in rows]
        mentions: Dict[str, Dict[int, List[str]]] = {"ticker": {}, "candidate": {}}
        if row_ids:
            placeholders = ",".join("?" * len(row_ids))
            for kind, table in (
                ("ticker", "sa_signal_ticker_mentions"),
                ("candidate", "sa_signal_candidate_mentions"),
            ):
                for jr in conn.execute(
                    f"SELECT comment_row_id, ticker FROM {table} "
                    f"WHERE comment_row_id IN ({placeholders}) ORDER BY rowid",
                    tuple(row_ids),
                ):
                    mentions[kind].setdefault(
                        jr["comment_row_id"], []
                    ).append(jr["ticker"])

        out: List[Dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            rid = d["comment_row_id"]
            d["ticker_mentions"] = mentions["ticker"].get(rid, [])
            d["candidate_mentions"] = mentions["candidate"].get(rid, [])
            kb = d.get("keyword_buckets")
            if isinstance(kb, str):
                try:
                    d["keyword_buckets"] = json.loads(kb)
                except ValueError:
                    pass
            d["needs_verification"] = bool(d["needs_verification"])
            out.append(d)
        return out, unknown_count
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Cross-ticker comment FOCUS (follow-up #1 Layer B) — an agent research primitive
# ---------------------------------------------------------------------------

_FOCUS_SIGNAL_TYPE = "deterministic_rule_based (NOT LLM sentiment)"
# A comment naming >= this many distinct tickers (universe + candidate) is
# "radar-style" — one such comment props up many tickers' rankings at once.
# data_quality.broad_comment_count surfaces how many are in the window so an
# agent can tell a broad-based focus from a few multi-ticker round-up posts.
_FOCUS_BROAD_COMMENT_TICKERS = 8


def _empty_focus(window_days, min_score, *, error=None, rule_set_version=None,
                 empty_reason=None):
    out = {
        "status": "unavailable" if error else "ok",
        "provider": "seeking_alpha", "retrieval": "stored",
        "window_days": window_days,
        "min_score": min_score,
        "rule_set_version": rule_set_version,
        "signal_type": _FOCUS_SIGNAL_TYPE,
        "generated_at": None,  # contract: key always present (success path sets it)
        "comment_count": 0,
        "top_tickers": [],
        "top_keyword_buckets": [],
        "candidate_watch": [],
        "data_quality": {},
        "empty_reason": empty_reason,
    }
    if error:
        out["error"] = error
        out["error_code"] = "sa_comment_focus_" + (empty_reason or "unavailable")
    return out


def get_sa_comment_focus(
    dal: Any,
    window_days: int = 14,
    min_score: float = 2.0,
    limit: int = 10,
) -> Dict:
    """What the SA comment crowd is focused on lately — cross-ticker, DETERMINISTIC.

    A rule-based aggregation over sa_comment_signals (NOT LLM sentiment): ranks
    tickers by recent high-value-comment attention, the keyword buckets driving
    the discussion, and off-universe *candidate* tickers gaining mentions. Built
    for an agent answering "what is Seeking Alpha discussing recently" — every
    figure is traceable to comment/article ids (+ url) so the agent can cite it.

    Args:
        window_days: lookback over corrected event time (1..90, default 14).
        min_score: ``high_value_score`` floor (default 2.0; clamped >= 0).
        limit: max tickers / candidates / buckets returned (1..50, default 10).

    Returns (keys always present; empty sources → [] with an ``empty_reason``):
        window_days, min_score, rule_set_version, signal_type, generated_at,
        comment_count, top_tickers[], top_keyword_buckets[], candidate_watch[],
        data_quality{}, empty_reason. Ranking is deterministic
        (sum_score desc, mention_count desc, ticker asc). Each sample carries
        comment_row_id, comment_id, article_id, url, comment_date,
        high_value_score, preview. Each top_keyword_buckets entry carries
        {bucket, comment_count, tickers, candidate_tickers} (off-universe
        mentions kept separate). data_quality.broad_comment_count flags
        radar-style multi-ticker round-up comments that can skew the ranking.
    """
    if not _is_sa_enabled():
        return {**_empty_focus(window_days, min_score, error="SA is disabled", empty_reason="disabled"),
                "message": _DISABLED_MSG}

    try:
        from src.sa.comment_signals import RULE_SET_VERSION as ver

        # clamp BEFORE any return so every path (incl. degraded) echoes clamped params
        window_days = max(1, min(int(window_days), 90))
        limit = max(1, min(int(limit), 50))
        min_score = max(0.0, float(min_score))

        backend = getattr(dal, "_backend", None)
        if backend is None:
            return _empty_focus(
                window_days, min_score, rule_set_version=ver,
                empty_reason="backend_unavailable",
                error="SA capture local backend unavailable.")

        try:
            sa_db = backend._sa_db
        except AttributeError:
            return _empty_focus(
                window_days, min_score, rule_set_version=ver,
                empty_reason="requires_local_sa",
                error="get_sa_comment_focus requires the local sa_capture.db "
                      "routing; this backend has no SA capture store.")

        from src import sa_capture_store as store

        if not Path(sa_db).is_file():
            return _empty_focus(window_days, min_score, rule_set_version=ver,
                                empty_reason="store_missing", error="Stored comment signals are unavailable")
        data = _focus_local(
            sa_db, window_days=window_days, min_score=min_score,
            rule_set_version=ver, limit=limit,
        )
        from src.tools.retained_read_results import bounded_result

        return bounded_result("get_sa_comment_focus", {
            "status": "ok", "provider": "seeking_alpha", "retrieval": "stored",
            "window_days": window_days,
            "min_score": min_score,
            "rule_set_version": ver,
            "signal_type": _FOCUS_SIGNAL_TYPE,
            "generated_at": store.now_ts(),
            "comment_count": data["comment_count"],
            "top_tickers": data["top_tickers"],
            "top_keyword_buckets": data["top_keyword_buckets"],
            "candidate_watch": data["candidate_watch"],
            "data_quality": data["data_quality"],
            "empty_reason": data["empty_reason"],
            "required_action": "run_extract_sa_comment_signals_explicitly"
            if data["data_quality"]["pending_extraction_in_window"] else None,
        })
    except RetainedReadFailure as e:
        return {**_empty_focus(window_days, min_score, empty_reason="store_unavailable", error=str(e)),
                "error_code": e.code}
    except Exception as e:
        logger.error("get_sa_comment_focus error: %s", e)
        return _empty_focus(window_days, min_score, empty_reason="store_unavailable", error="Stored comment signals are unavailable")


def _focus_local(
    sa_db: str,
    *,
    window_days: int,
    min_score: float,
    rule_set_version: str,
    limit: int,
    sample_per: int = 2,
    kw_cap: int = 900,  # < 999 so the IN(...) placeholder list is safe on pre-3.32 SQLite too
) -> Dict[str, Any]:
    """SQLite aggregation for get_sa_comment_focus. Counts come from SQL GROUP BY
    over the junction tables (accurate — NOT capped to a top-N comment sample);
    keyword buckets are parsed from the window's high-value signals (capped at
    kw_cap for memory). Reads only sa_capture.db."""
    from src import sa_capture_store as store

    from src.sa.comment_time import canonical_event
    now = datetime.now(timezone.utc)
    cutoff = canonical_event(now - timedelta(days=window_days))
    wp = (cutoff, min_score, rule_set_version)

    conn = _open_sa_feed_read_only(sa_db)
    try:
        conn.execute("BEGIN")
        from src.sa.comment_time_read import CommentTimeSQL
        event = CommentTimeSQL(conn, "c")
        unknown_count = event.unknown_in_fetched_window(conn, cutoff, canonical_event(now))
        where = (f"{event.event} >= ? AND s.high_value_score >= ? "
                 "AND s.rule_set_version = ?")
        comment_count = conn.execute(
            f"SELECT COUNT(*) FROM sa_comment_signals s "
            f"JOIN sa_article_comments c ON c.id = s.comment_row_id WHERE {where}",
            wp).fetchone()[0]
        comments_in_window = conn.execute(
            f"SELECT COUNT(*) FROM sa_article_comments c WHERE {event.event} >= ?",
            (cutoff,)).fetchone()[0]
        pending_in_window = conn.execute(
            f"SELECT COUNT(*) FROM sa_article_comments c WHERE {event.event} >= ? "
            "AND NOT EXISTS (SELECT 1 FROM sa_comment_signals s "
            "WHERE s.comment_row_id = c.id AND s.rule_set_version = ?)",
            (cutoff, rule_set_version)).fetchone()[0]

        def _agg(junction):
            return conn.execute(
                f"SELECT m.ticker, COUNT(*) n, ROUND(SUM(s.high_value_score), 2) sm, "
                f"ROUND(AVG(s.high_value_score), 2) av FROM {junction} m "
                f"JOIN sa_comment_signals s ON s.comment_row_id = m.comment_row_id "
                f"JOIN sa_article_comments c ON c.id = s.comment_row_id WHERE {where} "
                f"GROUP BY m.ticker ORDER BY sm DESC, n DESC, m.ticker ASC LIMIT ?",
                wp + (limit,)).fetchall()

        def _samples(junction, syms):
            out = {s: [] for s in syms}
            if not syms:
                return out
            ph = ",".join("?" * len(syms))
            for r in conn.execute(
                f"SELECT m.ticker, c.id comment_row_id, c.comment_id, s.article_id, "
                f"{event.projection}, s.high_value_score, substr(c.comment_text, 1, 200) preview, "
                f"a.url FROM {junction} m "
                f"JOIN sa_comment_signals s ON s.comment_row_id = m.comment_row_id "
                f"JOIN sa_article_comments c ON c.id = s.comment_row_id "
                f"LEFT JOIN sa_articles a ON a.article_id = s.article_id "
                f"WHERE m.ticker IN ({ph}) AND {where} "
                f"ORDER BY m.ticker, s.high_value_score DESC, {event.event} DESC, c.id DESC",
                tuple(syms) + wp,
            ):
                lst = out[r["ticker"]]
                if len(lst) < sample_per:
                    lst.append({
                        "comment_row_id": r["comment_row_id"],
                        "comment_id": r["comment_id"],
                        "article_id": r["article_id"],
                        "url": r["url"],
                        "comment_date": r["comment_date"],
                        "comment_time_source": r["comment_time_source"],
                        "comment_time_reason": r["comment_time_reason"],
                        "high_value_score": float(r["high_value_score"]),
                        "preview": r["preview"],
                    })
            return out

        def _rows(agg, junction):
            samples = _samples(junction, [r["ticker"] for r in agg])
            return [{
                "ticker": r["ticker"],
                "mention_count": r["n"],
                "sum_score": float(r["sm"]),
                "avg_score": float(r["av"]),
                "samples": samples.get(r["ticker"], []),
            } for r in agg]

        top_tickers = _rows(_agg("sa_signal_ticker_mentions"), "sa_signal_ticker_mentions")
        candidate_watch = _rows(_agg("sa_signal_candidate_mentions"), "sa_signal_candidate_mentions")

        # keyword buckets: parse JSON of the window's high-value signals (capped),
        # associating each bucket with the tickers mentioned in the same comments.
        kb_rows = conn.execute(
            f"SELECT s.comment_row_id, s.keyword_buckets FROM sa_comment_signals s "
            f"JOIN sa_article_comments c ON c.id = s.comment_row_id WHERE {where} "
            f"ORDER BY s.high_value_score DESC, s.comment_row_id DESC LIMIT ?",
            wp + (kw_cap,)).fetchall()
        kb_ids = [r["comment_row_id"] for r in kb_rows]
        ment: Dict[int, List[str]] = {}
        ment_cand: Dict[int, List[str]] = {}
        if kb_ids:
            ph = ",".join("?" * len(kb_ids))
            for tbl, acc in (("sa_signal_ticker_mentions", ment),
                             ("sa_signal_candidate_mentions", ment_cand)):
                for jr in conn.execute(
                    f"SELECT comment_row_id, ticker FROM {tbl} "
                    f"WHERE comment_row_id IN ({ph})", tuple(kb_ids)):
                    acc.setdefault(jr["comment_row_id"], []).append(jr["ticker"])
        buckets: Dict[str, Dict[str, Any]] = {}
        broad_comment_count = 0
        for r in kb_rows:
            rid = r["comment_row_id"]
            try:
                kb = json.loads(r["keyword_buckets"] or "{}")
            except ValueError:
                kb = {}
            tks = ment.get(rid, [])
            cands = ment_cand.get(rid, [])
            if len(tks) + len(cands) >= _FOCUS_BROAD_COMMENT_TICKERS:
                broad_comment_count += 1  # radar-style multi-ticker comment
            for name in kb:
                b = buckets.setdefault(name, {"count": 0, "tickers": set(), "cand": set()})
                b["count"] += 1
                b["tickers"].update(tks)
                b["cand"].update(cands)  # off-universe discussion is complete in the bucket view
        top_keyword_buckets = sorted(
            ({"bucket": k, "comment_count": v["count"],
              "tickers": sorted(v["tickers"]),
              "candidate_tickers": sorted(v["cand"])}
             for k, v in buckets.items()),
            key=lambda x: (-x["comment_count"], x["bucket"]))[:limit]

        empty_reason = None
        if comment_count == 0:
            if pending_in_window > 0:
                empty_reason = "extraction_backlog_pending"
            elif comments_in_window > 0:
                empty_reason = "no_comment_above_min_score"
            else:
                empty_reason = "no_comments_in_window"

        return {
            "comment_count": comment_count,
            "top_tickers": top_tickers,
            "candidate_watch": candidate_watch,
            "top_keyword_buckets": top_keyword_buckets,
            "data_quality": {
                "unknown_event_time_in_fetched_window": unknown_count,
                "comments_in_window": comments_in_window,
                "scored_at_min_score": comment_count,
                "pending_extraction_in_window": pending_in_window,
                # how many scanned high-value comments name >= 8 tickers (radar-style
                # round-ups that inflate many rankings at once) — lets the agent tell
                # a broad-based focus from a few multi-ticker posts.
                "broad_comment_count": broad_comment_count,
                "keyword_scan_capped_at": kw_cap if len(kb_rows) >= kw_cap else None,
            },
            "empty_reason": empty_reason,
        }
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# SA evidence FEED (Layer C-1) — unified articles + market-news for the News
# surface and as an agent evidence primitive. A DEDICATED UNION query (not a
# 2-reader compose) so total / facets / pagination are accurate.
# ---------------------------------------------------------------------------

_SA_FEED_REQUIRED_SCHEMA = {
    "sa_articles": frozenset(
        {
            "id",
            "article_id",
            "title",
            "ticker",
            "list_ticker",
            "detail_ticker",
            "published_date",
            "url",
            "body_markdown",
            "comments_count",
        }
    ),
    "sa_market_news": frozenset(
        {
            "id",
            "news_id",
            "title",
            "published_at",
            "url",
            "summary",
            "body_markdown",
            "comments_count",
        }
    ),
    "sa_market_news_tickers": frozenset({"news_row_id", "ticker"}),
    "sa_articles_fts": frozenset({"title", "body_markdown"}),
    "sa_market_news_fts": frozenset({"title", "summary"}),
    "sa_pick_lineages": frozenset({"lineage_id", "symbol_key", "picked_date"}),
    "sa_pick_article_links": frozenset({
        "link_id", "lineage_id", "article_id", "role", "event_anchor_date",
        "link_source", "evidence_codes", "revoked_at",
    }),
}


def _empty_feed(days, *, query=None, empty_reason=None):
    return {
        "available": False,
        "days": days,
        "query": query,
        "total": 0,
        "items": [],
        "by_type": {},
        "by_day": {},
        "empty_reason": empty_reason,
    }


def get_sa_feed(
    dal: Any,
    q: Optional[str] = None,
    ticker: Optional[str] = None,
    item_type: Optional[str] = None,
    days: Optional[int] = 30,
    limit: int = 50,
    offset: int = 0,
    news_id: Optional[str] = None, text_offset: int = 0, snapshot_id: Optional[str] = None,
    *, content_facets: bool = False,
) -> Dict:
    """Unified, paginated Seeking Alpha evidence feed (SA articles + market news).

    Score-free, newest-first, with accurate total + per-type/per-day facets over
    the same filters — for the News (新聞·事件) surface and as an agent evidence
    primitive (NO summary; the agent composes). Reads the local sa_capture.db
    (SA reads the current local capture store and reports unavailable state clearly).

    Args:
        q: a complete known symbol (optionally $-prefixed) uses exact association
           lookup unless ticker is also provided. Quotes force text search.
           Empty → pure time sort. len < 3 (incl. 2-char CJK) or any
           non-alphanumeric char → LIKE substring fallback (SA is full of short
           tickers/abbrevs that FTS tokenizes poorly; %/_ are escaped). Otherwise
           FTS5 (tokenized AND) over the sa_*_fts mirrors.
        ticker: exact retained article association / market-news junction
           (NOT text search).
        item_type: 'article' (all analysis), 'alpha_picks', 'other_analysis',
           'market_news', or None (all content).
        news_id: instead of listing, read a specific stored market-news item by ID. Continue using next_offset as text_offset and snapshot_id.
        days: published window 1..3650 (default 30); None includes all saved items, even undated ones.
        limit: 1..200 (default 50). offset: >= 0.

    Returns: {available, days, query, total, items[], by_type{}, by_day{},
        empty_reason}. Each item: {type, id, title, tickers[], published_at, url,
        source, snippet, has_detail, comments_count, detail_route}.
        Articles also carry has_content, body_quality, and stored_comments_count;
        has_detail means usable article text or independently retained comments.
        Article text searches include limitations because matching uses the raw
        capture index, while snippets and has_content use usable article text.
    """
    if not _is_sa_enabled():
        return {"message": _DISABLED_MSG}
    if news_id:
        return _market_news_text_page(dal, news_id, text_offset, snapshot_id or None)
    try:
        days = None if days is None else max(1, min(int(days), 3650))
        limit = max(1, min(int(limit), 200))
        offset = max(0, int(offset))
        item_type = item_type if item_type in ("article", "market_news", "alpha_picks", "other_analysis") else None
        q = (q or "").strip() or None
        tkr = ticker.strip().upper() if ticker else None

        backend = getattr(dal, "_backend", None)
        if backend is None:
            return _empty_feed(
                days, query=q, empty_reason="backend_unavailable"
            )
        try:
            sa_db = backend._sa_db
        except AttributeError:
            return _empty_feed(
                days, query=q, empty_reason="requires_local_sa"
            )
        if not os.path.lexists(sa_db):
            history = read_job_activity_if_exists(
                resolve_profile_state_db_path(dal),
                SA_STORE_ACTIVITY_JOB_NAMES,
            )
            reason = "store_not_created" if history == "none" else "store_missing"
            return _empty_feed(days, query=q, empty_reason=reason)
        return _sa_feed_local(sa_db, q=q, ticker=tkr, item_type=item_type,
                              days=days, limit=limit, offset=offset, content_facets=content_facets)
    except Exception as e:
        logger.error("get_sa_feed error: %s", e)
        safe_days = days if isinstance(days, int) else 30
        safe_query = (q.strip() or None) if isinstance(q, str) else None
        return _empty_feed(
            safe_days, query=safe_query, empty_reason="store_query_failed"
        )


def _display_snippet(raw: Optional[str], title: Optional[str]) -> str:
    """Clean plain-text list snippet (markdown stripped, SA boilerplate dropped,
    leading ``# {title}`` heading de-duplicated against the title shown above it).
    Returns "" when nothing new is left to display (e.g. a pure heading+byline
    article body). Raw body_markdown remains in the DB and search index;
    article read projections assess its quality before serving it."""
    from src.text_snippet import markdown_to_plain_snippet

    return markdown_to_plain_snippet(raw, drop_title=title)


def _open_sa_feed_read_only(sa_db: str | os.PathLike[str]) -> sqlite3.Connection:
    path = Path(sa_db).expanduser()
    conn = sqlite3.connect(
        f"{path.resolve().as_uri()}?mode=ro",
        uri=True,
        timeout=5.0,
    )
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON")
    except Exception:
        conn.close()
        raise
    return conn


def read_saved_market_news(dal: Any, news_id: str) -> dict:
    """Read one captured item, not the feed excerpt or a new provider fetch."""
    if not _is_sa_enabled():
        return {"error_code": "sa_disabled"}
    path = getattr(getattr(dal, "_backend", None), "_sa_db", None)
    if not isinstance(path, (str, Path)):
        return {"error_code": "sa_market_news_store_unavailable"}
    return read_market_news_path(path, news_id)


def read_market_news_path(path, news_id):
    from src.sa.news_publication import PublicationSQL
    try:
        with closing(_open_sa_feed_read_only(path)) as conn:
            publication = PublicationSQL(conn)
            row = conn.execute(
                "SELECT news_id, title, url, summary, body_markdown, "
                + publication.projection + " FROM sa_market_news WHERE news_id = ?", (news_id,),
            ).fetchone()
    except (OSError, sqlite3.Error):
        return {"error_code": "sa_market_news_store_unavailable"}
    return dict(row) if row is not None else {"error_code": "sa_market_news_not_found"}


def _market_news_text_page(dal, news_id, text_offset, snapshot_id):
    from src.tools.retained_read_results import content_id
    row = read_saved_market_news(dal, news_id)
    if "error_code" in row:
        return row
    edition = content_id(row)
    summary, body = row.pop("summary") or "", row.pop("body_markdown") or ""
    text = "\n\n".join(part for part in (summary, body) if part)
    if not page_integer(text_offset):
        return {"error_code": "sa_market_news_offset_invalid"}
    if text_offset and not snapshot_id:
        return {"error_code": "sa_market_news_snapshot_required"}
    if snapshot_id is not None and snapshot_id != edition:
        return {"error_code": "sa_market_news_snapshot_changed"}
    if text_offset > len(text):
        return {"error_code": "sa_market_news_offset_invalid"}
    end = min(len(text), text_offset + 2000)
    return {**row, "snapshot_id": edition, "has_body": bool(body.strip()), "has_summary": bool(summary.strip()),
            "text": text[text_offset:end], "text_offset": text_offset, "next_offset": end if end < len(text) else None}


def _sa_feed_schema_is_compatible(conn: sqlite3.Connection) -> bool:
    for table, required_columns in _SA_FEED_REQUIRED_SCHEMA.items():
        table_row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table,),
        ).fetchone()
        if table_row is None:
            return False
        columns = {
            str(row[1])
            for row in conn.execute(f'PRAGMA table_info("{table}")').fetchall()
        }
        if not required_columns.issubset(columns):
            return False
    return True


def _sa_feed_local(sa_db, *, q, ticker, item_type, days, limit, offset, content_facets=False) -> Dict[str, Any]:
    if not os.path.isfile(sa_db):
        return _empty_feed(days, query=q, empty_reason="store_unreadable")

    try:
        conn = _open_sa_feed_read_only(sa_db)
    except (OSError, sqlite3.Error) as exc:
        logger.error("SA feed store open failed: %s", exc)
        return _empty_feed(days, query=q, empty_reason="store_unreadable")

    try:
        try:
            compatible = _sa_feed_schema_is_compatible(conn)
        except sqlite3.Error as exc:
            logger.error("SA feed store inspection failed: %s", exc)
            return _empty_feed(days, query=q, empty_reason="store_unreadable")
        if not compatible:
            return _empty_feed(
                days, query=q, empty_reason="store_schema_incompatible"
            )
        try:
            conn.execute("BEGIN")
            return _sa_feed_local_conn(
                conn,
                q=q,
                ticker=ticker,
                item_type=item_type,
                days=days,
                limit=limit,
                offset=offset,
                content_facets=content_facets,
            )
        except Exception as exc:
            logger.error("SA feed query failed: %s", exc)
            return _empty_feed(days, query=q, empty_reason="store_query_failed")
    finally:
        conn.close()


def _sa_feed_local_conn(
    conn: sqlite3.Connection,
    *,
    q,
    ticker,
    item_type,
    days,
    limit,
    offset,
    content_facets=False,
) -> Dict[str, Any]:
    """Query a validated feed connection without acquiring another store."""
    from src import sa_capture_store as store
    from src.sa.article_associations import (
        ASSOCIATIONS_CTE, ARTICLE_TICKER_FILTER, associations_by_article, known_query_symbol,
    )
    from src.sa.article_body_quality import assess_body
    from src.sa.news_publication import PublicationSQL, project
    from src.sa_article_reconciliation import parse_alpha_picks_article_id

    publication = PublicationSQL(conn)
    def picks_url(url, article_id):
        if not isinstance(url, str):
            return False
        if url.startswith("/alpha-picks/articles/"):
            url = "https://seekingalpha.com" + url
        try:
            parts = urlsplit(url)
        except ValueError:
            return False
        if parts.scheme != "https" or parts.netloc.lower() not in {"seekingalpha.com", "www.seekingalpha.com"}:
            return False
        return parse_alpha_picks_article_id("https://seekingalpha.com" + parts.path) == str(article_id)

    conn.create_function("picks_url", 2, picks_url, deterministic=True)
    product = "picks_url(url, article_id)"
    if any(col[1] == "canonical_article_id" for col in conn.execute("PRAGMA table_info(sa_alpha_picks)")):
        product = "(" + product + " OR article_id IN (SELECT canonical_article_id FROM sa_alpha_picks WHERE canonical_article_id IS NOT NULL))"

    start = datetime.now(timezone.utc) - timedelta(days=days) if days is not None else None

    resolved_ticker = known_query_symbol(conn, q) if not ticker else None
    ticker = ticker.strip().upper() if ticker else resolved_ticker
    text_query = None if resolved_ticker else q
    quoted = bool(text_query and len(text_query) >= 2 and text_query[0] == text_query[-1] == '"')
    if quoted:
        text_query = text_query[1:-1]
    simple = bool(text_query) and len(text_query) >= 3 and all(c.isalnum() or c.isspace() for c in text_query)
    fts_match = " ".join(f'"{t}"' for t in text_query.split()) if simple else None
    if quoted and text_query:
        fts_match = '"' + text_query.replace('"', '""') + '"'
    # LIKE fallback: escape % / _ / \ so a literal symbol in q is matched literally
    # (q routes here precisely BECAUSE it has such chars), via ESCAPE '\' below.
    if not text_query or fts_match is not None:
        like = None
    else:
        esc = text_query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        like = f"%{esc}%"

    def _branch(kind):
        if kind == "article":
            where, params = (["published_date >= ?"], [store.canon_date(start)]) if start else (["1=1"], [])
            if item_type == "alpha_picks":
                where.append(product)
            elif item_type == "other_analysis":
                where.append(f"NOT ({product})")
            if ticker:
                where.append(ARTICLE_TICKER_FILTER); params.append(ticker)
            if fts_match is not None:
                where.append("id IN (SELECT rowid FROM sa_articles_fts WHERE sa_articles_fts MATCH ?)")
                params.append(fts_match)
            elif like is not None:
                where.append("(title LIKE ? ESCAPE '\\' OR body_markdown LIKE ? ESCAPE '\\')")
                params += [like, like]
            sql = ("SELECT 'article' type, id row_id, article_id item_id, title, "
                   "ticker single_ticker, published_date published_at, url, "
                   "published_date, 'date' published_precision, 'article_date' published_source, "
                   "NULL published_timezone, NULL published_observed_at, published_date _sort_at, "
                   "body_markdown snippet_src, NULL has_detail, "
                   f"COALESCE(comments_count,0) comments_count, {product} AS is_alpha_picks "
                   f"FROM sa_articles WHERE {' AND '.join(where)}")
            return sql, params
        overlap, params = publication.overlaps(store.canon_ts(start) if start is not None else None)
        where = [overlap]
        if ticker:
            where.append("id IN (SELECT news_row_id FROM sa_market_news_tickers WHERE ticker = ?)")
            params.append(ticker)
        if fts_match is not None:
            where.append("id IN (SELECT rowid FROM sa_market_news_fts WHERE sa_market_news_fts MATCH ?)")
            params.append(fts_match)
        elif like is not None:
            where.append("(title LIKE ? ESCAPE '\\' OR summary LIKE ? ESCAPE '\\')")
            params += [like, like]
        sql = ("SELECT 'market_news' type, id row_id, news_id item_id, title, "
               "NULL single_ticker, published_at, url, "
               + ", ".join(f"{publication.fields[key]} AS {key}" for key in (
                   "published_date", "published_precision", "published_source", "published_timezone", "published_observed_at"))
               + f", {publication.sort} AS _sort_at, "
               "substr(COALESCE(NULLIF(summary,''), NULLIF(body_markdown,''), title), 1, 1000) snippet_src, "
               "CASE WHEN COALESCE(body_markdown,'')!='' THEN 1 ELSE 0 END has_detail, "
               "COALESCE(comments_count,0) comments_count, 0 AS is_alpha_picks "
               f"FROM sa_market_news WHERE {' AND '.join(where)}")
        return sql, params

    kinds = ["article", "market_news"] if item_type is None else [
        "article" if item_type in ("alpha_picks", "other_analysis") else item_type]
    parts = [_branch(k) for k in kinds]
    base = " UNION ALL ".join(s for s, _ in parts)
    bp = [p for _, ps in parts for p in ps]

    extra = {}
    if content_facets:
        by_type, by_content = {}, {}
        for kind, picks, count in conn.execute(ASSOCIATIONS_CTE +
                f"SELECT type, is_alpha_picks, COUNT(*) FROM ({base}) GROUP BY type, is_alpha_picks", bp):
            by_type[kind] = by_type.get(kind, 0) + count
            content = ("alpha_picks" if picks else "other_analysis") if kind == "article" else kind
            by_content[content] = count
        # Availability is archive-wide, not limited to the current search or page.
        has_other = "other_analysis" in by_content or bool(conn.execute(
            f"SELECT EXISTS(SELECT 1 FROM sa_articles WHERE NOT ({product}))").fetchone()[0])
        extra = {"by_content": by_content, "has_other_analysis": has_other}
    else:
        by_type = dict(conn.execute(ASSOCIATIONS_CTE + f"SELECT type, COUNT(*) FROM ({base}) GROUP BY type", bp))
    total = sum(by_type.values())
    by_day = {r[0] or "unknown": r[1] for r in conn.execute(
        ASSOCIATIONS_CTE + f"SELECT COALESCE(published_date,substr(published_at,1,10)) d, COUNT(*) FROM ({base}) GROUP BY d ORDER BY d DESC", bp)}
    rows = conn.execute(
        ASSOCIATIONS_CTE + f"SELECT * FROM ({base}) ORDER BY _sort_at DESC, item_id DESC, type LIMIT ? OFFSET ?",
        bp + [limit, offset]).fetchall()

    article_ids = [r["item_id"] for r in rows if r["type"] == "article"]
    article_associations = associations_by_article(conn, article_ids)
    article_comment_counts = {}
    if article_ids:
        placeholders = ",".join("?" * len(article_ids))
        article_comment_counts = {
            row["article_id"]: row["stored_count"]
            for row in conn.execute(
                "SELECT article_id, COUNT(*) AS stored_count FROM sa_article_comments "
                f"WHERE article_id IN ({placeholders}) GROUP BY article_id", article_ids,
            )
        }

    news_ids = [r["row_id"] for r in rows if r["type"] == "market_news"]
    news_tk: Dict[int, List[str]] = {}
    if news_ids:
        ph = ",".join("?" * len(news_ids))
        for jr in conn.execute(
            f"SELECT news_row_id, ticker FROM sa_market_news_tickers WHERE news_row_id IN ({ph})",
            news_ids):
            news_tk.setdefault(jr["news_row_id"], []).append(jr["ticker"])

    items = []
    for r in rows:
        snippet_src = r["snippet_src"]
        has_detail = bool(r["has_detail"])
        article_content = {}
        if r["type"] == "article":
            quality = assess_body(snippet_src, title=r["title"] or "")
            has_content = quality["status"] == "available"
            body = snippet_src if has_content else ""
            snippet_src = body[:1000]
            stored_count = article_comment_counts.get(r["item_id"], 0)
            has_detail = has_content or stored_count > 0
            article_content = {
                "has_content": has_content, "body_quality": quality,
                "stored_comments_count": stored_count,
            }
            associations = article_associations.get(r["item_id"], [])
            tickers = sorted({a["symbol"] for a in associations})
            detail_route = f"/sa/articles/{r['item_id']}" if has_detail else None
        else:
            tickers = sorted(news_tk.get(r["row_id"], []))
            detail_route = f"/sa/market-news/{quote(str(r['item_id']), safe='')}/capture"
            associations = []
        items.append({
            "type": r["type"],
            "id": r["item_id"],
            "title": r["title"],
            "tickers": tickers,
            "associations": associations,
            **project(r),
            "url": r["url"],
            "source": "seeking_alpha",
            "is_alpha_picks": bool(r["is_alpha_picks"]),
            "snippet": _display_snippet(snippet_src, r["title"]),
            "has_detail": has_detail,
            "comments_count": r["comments_count"],
            "detail_route": detail_route,
            **article_content,
        })

    result = {
        "available": True,
        "days": days,
        "query": q,
        "query_mode": "ticker" if resolved_ticker else ("text" if q else None),
        "resolved_ticker": resolved_ticker,
        "total": total,
        "items": items,
        "by_type": by_type,
        **extra,
        "by_day": by_day,
        "empty_reason": "no_items_in_window" if total == 0 else None,
    }
    if text_query and "article" in kinds:
        result["limitations"] = ["article_text_search_matches_raw_capture"]
    return result
