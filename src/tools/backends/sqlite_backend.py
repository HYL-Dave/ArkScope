"""
SqliteBackend — current local market-data storage.

This backend serves the *market_data* domain from ``market_data.db`` (SQLite,
WAL). It implements the storage methods used by ``LocalMarketBackend``:
3a = ``query_prices``; 3b = ``query_news`` (unscored) +
``query_news_search`` (FTS5); 3c-A = ``query_fundamentals``;
3c-C = ``get_financial_cache`` + ``set_financial_cache`` (LOCAL-PRIMARY cache);
plus ``get_available_tickers('prices'|'news'|'fundamentals')``.
Score-dependent reads remain outside this storage surface.

Reads open the DB **read-only** (``mode=ro``); the data tables are written only by
the migration/lifecycle (market_data_admin), never here — with ONE exception:
``set_financial_cache`` is the local-primary cache's single writable path (opens a
WAL + busy_timeout connection). Datetimes use canonical UTC strings so 15-minute
rows pass through unchanged and 1h/1d roll up by string-prefix grouping in pandas.
"""

from __future__ import annotations

import html as _html
import json
import logging
import re
import sqlite3
from datetime import date, timedelta
from pathlib import Path
from typing import List, Optional

import pandas as pd

from src.fundamentals.cache import stored_annual_sec_fundamentals
from src.news_content_availability import (
    ContentFilter,
    empty_content_counts,
    news_content_sql,
)

logger = logging.getLogger(__name__)

_PRICE_COLS = ["datetime", "open", "high", "low", "close", "volume"]
_INTERVAL_MAP = {"1h": "1h", "hourly": "1h", "1d": "1d", "daily": "1d", "15min": "15min"}
_TAG_RE = re.compile(r"<[^>]+>")


def clean_snippet(text, limit: int = 280):
    """Plain-text excerpt for feed previews: strip HTML tags, decode entities,
    collapse whitespace, truncate. IBKR (DJ-N etc.) descriptions are stored as
    raw ~500-char HTML fragments — rendered verbatim they read as markup junk.
    Read-time cleanup only; the stored mirror stays verbatim."""
    if not text:
        return text
    out = _html.unescape(_TAG_RE.sub(" ", text))
    out = re.sub(r"\s+", " ", out).strip()
    return out[:limit] + ("…" if len(out) > limit else "")

# Raw-news output shapes shared with the other backends.
_NEWS_COLS = [
    "date", "ticker", "title", "source", "url", "publisher", "description",
]
_NEWS_SEARCH_COLS = list(_NEWS_COLS)
_NEWS_STATS_COLS = ["ticker", "article_count", "earliest_date", "latest_date"]


class SqliteBackend:
    """Local market-data backend over ``market_data.db`` (3a prices + 3b news/FTS5)."""

    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)

    def _connect(self) -> sqlite3.Connection:
        # Read-only: the backend never writes (migration owns writes).
        conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        return conn

    def _canon(self, ticker: str) -> str:
        """Resolve a query ticker to its canonical spelling via ticker_aliases, so an alias
        (e.g. 'BRK.B') reaches the canonical rows ('BRK B') across domains. Upper-cased first
        (callers already do). No-op + safe on a pre-canon DB with no ticker_aliases table."""
        t = ticker.upper()
        try:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT canonical FROM ticker_aliases WHERE alias = ?", (t,)).fetchone()
            finally:
                conn.close()
            return row[0] if row else t
        except sqlite3.OperationalError:
            return t  # no ticker_aliases table (pre-canon DB) → passthrough

    def query_prices(self, ticker: str, interval: str = "15min", days: int = 30) -> pd.DataFrame:
        """OHLCV bars for ``ticker`` over the last ``days`` at ``interval``.

        Returns native rows at the requested interval; for 1d/1h with no native
        rows, rolls up from stored 15min bars (first-open / max-high / min-low /
        last-close / sum-volume). A miss returns an honest empty frame.
        """
        ticker = self._canon(ticker)
        db_interval = _INTERVAL_MAP.get(interval, interval)
        # cutoff is a date string; ISO datetime strings sort lexicographically, so
        # `datetime >= 'YYYY-MM-DD'` correctly includes all of that day onward.
        cutoff = (date.today() - timedelta(days=days)).isoformat()
        empty = pd.DataFrame(columns=_PRICE_COLS)

        try:
            conn = self._connect()
        except sqlite3.OperationalError:
            return empty
        try:
            native = conn.execute(
                "SELECT datetime, open, high, low, close, volume FROM prices "
                "WHERE ticker = ? AND interval = ? AND datetime >= ? ORDER BY datetime ASC",
                (ticker, db_interval, cutoff),
            ).fetchall()
            if native:
                return pd.DataFrame([tuple(r) for r in native], columns=_PRICE_COLS)

            if db_interval in ("1d", "1h"):
                raw = conn.execute(
                    "SELECT datetime, open, high, low, close, volume FROM prices "
                    "WHERE ticker = ? AND interval = '15min' AND datetime >= ? ORDER BY datetime ASC",
                    (ticker, cutoff),
                ).fetchall()
                if raw:
                    return self._rollup(
                        pd.DataFrame([tuple(r) for r in raw], columns=_PRICE_COLS), db_interval
                    )
        except sqlite3.OperationalError as e:
            logger.warning(f"SqliteBackend.query_prices({ticker}): {e}")
            return empty
        finally:
            conn.close()
        return empty

    @staticmethod
    def _rollup(df: pd.DataFrame, db_interval: str) -> pd.DataFrame:
        """Aggregate 15-minute bars to daily or hourly UTC buckets."""
        if df.empty:
            return df
        prefix = 10 if db_interval == "1d" else 13  # 'YYYY-MM-DD' | 'YYYY-MM-DDTHH'
        suffix = "T00:00:00+0000" if db_interval == "1d" else ":00:00+0000"
        df = df.sort_values("datetime")
        bucket = df["datetime"].str.slice(0, prefix)
        agg = df.groupby(bucket, sort=True).agg(
            open=("open", "first"),
            high=("high", "max"),
            low=("low", "min"),
            close=("close", "last"),
            volume=("volume", "sum"),
        )
        agg.index = [k + suffix for k in agg.index]
        out = agg.reset_index().rename(columns={"index": "datetime"})
        return out[_PRICE_COLS]

    # --- news (3b): article corpus, NO scores; FTS5 full-text search ---------

    def query_news(
        self,
        ticker: Optional[str] = None,
        days: int = 30,
        source: str = "auto",
    ) -> pd.DataFrame:
        """Return raw local news articles."""
        cutoff = (date.today() - timedelta(days=days)).isoformat()
        conds, params = ["published_at >= ?"], [cutoff]
        if ticker:
            conds.append("ticker = ?")
            params.append(self._canon(ticker))
        if source != "auto":
            conds.append("source = ?")
            params.append(source)
        sql = (
            f"SELECT substr(published_at, 1, 10) AS date, ticker, title, source, url, publisher, "
            "description "
            f"FROM news WHERE {' AND '.join(conds)} ORDER BY published_at DESC"
        )
        return self._news_df(sql, params, _NEWS_COLS)

    def query_health_stats(self) -> dict:
        """Recompute freshness/health stats from market_data.db.

        The shape is ``{news,prices,financial_cache}``,
        each ``{"rows": [positional tuples], "error": str|None}``. A missing
        optional table is an honest empty result rather than a failure.
        """
        from datetime import datetime, timedelta, timezone

        now = datetime.now(timezone.utc)
        news_cutoff = (now - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%S+0000")
        now_iso = now.isoformat(timespec="seconds")
        stats: dict = {}

        def _q(key: str, table: str, sql: str, params: tuple = ()) -> None:
            try:
                conn = self._connect()
                try:
                    exists = conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
                    ).fetchone()
                    rows = [tuple(r) for r in conn.execute(sql, params).fetchall()] if exists else []
                finally:
                    conn.close()
                stats[key] = {"rows": rows, "error": None}
            except Exception as e:  # noqa: BLE001
                stats[key] = {"rows": [], "error": str(e)}

        _q("news", "news",
           "SELECT source, MAX(published_at) AS latest, "
           "SUM(CASE WHEN published_at > ? THEN 1 ELSE 0 END) AS recent_count "
           "FROM news GROUP BY source", (news_cutoff,))
        _q("prices", "prices", "SELECT MAX(datetime) FROM prices")
        _q("financial_cache", "financial_cache",
           "SELECT source, "
           "SUM(CASE WHEN expires_at > ? THEN 1 ELSE 0 END) AS cached, "
           "SUM(CASE WHEN expires_at <= ? THEN 1 ELSE 0 END) AS expired, "
           "MAX(fetched_at) AS latest_fetched "
           "FROM financial_cache GROUP BY source", (now_iso, now_iso))
        return stats

    @staticmethod
    def _news_content_projection(conn: sqlite3.Connection) -> tuple[str, str, str]:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        map_tables = [
            table
            for table in (
                "news_legacy_migration_map",
                "news_legacy_projection_map",
            )
            if table in tables
        ]
        if not {
            "news_articles",
            "news_article_bodies",
        }.issubset(tables) or not map_tables:
            return "", "'unknown'", "NULL"

        joins: list[str] = []
        article_ids: list[str] = []
        if "news_legacy_migration_map" in map_tables:
            joins.append(
                "LEFT JOIN news_legacy_migration_map m "
                "ON m.legacy_news_id = n.id"
            )
            article_ids.append("m.article_id")
        if "news_legacy_projection_map" in map_tables:
            joins.append(
                "LEFT JOIN news_legacy_projection_map p "
                "ON p.legacy_news_id = n.id"
            )
            article_ids.append("p.article_id")

        article_expr = (
            f"COALESCE({', '.join(article_ids)})"
            if len(article_ids) > 1
            else article_ids[0]
        )
        joins.extend(
            (
                f"LEFT JOIN news_articles a ON a.id = {article_expr}",
                "LEFT JOIN news_article_bodies b ON b.article_id = a.id",
            )
        )
        availability_sql, recovery_sql = news_content_sql(
            "b.body_status", "a.source"
        )
        return " ".join(joins), availability_sql, recovery_sql

    def query_news_search(
        self,
        query: str = "",
        ticker: Optional[str] = None,
        days: int = 30,
        limit: int = 20,
    ) -> pd.DataFrame:
        """Local full-text news search via SQLite FTS5 with a short-query LIKE path.

        The result contains only raw article fields."""
        cutoff = (date.today() - timedelta(days=days)).isoformat()
        cols = (f"substr(n.published_at, 1, 10) AS date, n.ticker, n.title, n.source, n.url, "
                "n.publisher, n.description")
        q = (query or "").strip()
        conds, params = ["n.published_at >= ?"], [cutoff]
        if ticker:
            conds.append("n.ticker = ?")
            params.append(self._canon(ticker))
        if len(q) >= 3:
            match = self._fts_match(q)
            sql = (
                f"SELECT {cols} FROM news_fts f JOIN news n ON n.id = f.rowid "
                f"WHERE news_fts MATCH ? AND {' AND '.join(conds)} "
                "ORDER BY bm25(news_fts), n.published_at DESC LIMIT ?"
            )
            params = [match, *params, limit]
        else:
            if q:  # short query → LIKE fallback
                conds.append("(n.title LIKE ? OR n.description LIKE ?)")
                params += [f"%{q}%", f"%{q}%"]
            sql = (f"SELECT {cols} FROM news n WHERE {' AND '.join(conds)} "
                   "ORDER BY n.published_at DESC LIMIT ?")
            params.append(limit)
        return self._news_df(sql, params, _NEWS_SEARCH_COLS)

    def query_news_stats(self, ticker: Optional[str] = None, days: int = 30) -> pd.DataFrame:
        """Return raw article counts and date ranges by ticker."""
        cutoff = (date.today() - timedelta(days=days)).isoformat()
        conds, params = ["published_at >= ?"], [cutoff]
        if ticker:
            conds.append("ticker = ?")
            params.append(self._canon(ticker))
        sql = (
            "SELECT ticker, COUNT(*) AS article_count, "
            "substr(MIN(published_at), 1, 10) AS earliest_date, "
            "substr(MAX(published_at), 1, 10) AS latest_date "
            f"FROM news WHERE {' AND '.join(conds)} "
            "GROUP BY ticker ORDER BY article_count DESC"
        )
        return self._news_df(sql, params, _NEWS_STATS_COLS)

    @staticmethod
    def _fts_match(q: str) -> str:
        """Tokenized-AND FTS5 MATCH expression: each whitespace token is quoted
        (neutralizing operator syntax — quotes, AND/OR, parens) and AND-joined.
        This uses tokenized AND rather than an exact phrase match.
        """
        tokens = [t.replace('"', '""') for t in q.split()]
        return " AND ".join(f'"{t}"' for t in tokens)

    def query_news_feed(self, q: Optional[str] = None, ticker: Optional[str] = None,
                        source: Optional[str] = None, days: int = 30,
                        limit: int = 50, offset: int = 0,
                        content: ContentFilter = "all") -> dict:
        """Score-free local news feed for the 新聞·事件 surface: FULL
        ``published_at`` timestamps, newest first, paginated, with window facets
        (total / per-source / per-day counts over the SAME filters). Search uses
        FTS5 tokenized-AND (≥3 chars) or LIKE for shorter queries.

        ``available`` is false when the local database or table is missing; an
        available but empty result is an honest zero.
        """
        empty = {
            "available": False,
            "items": [],
            "total": 0,
            "sources": {},
            "days": {},
            "content_counts": empty_content_counts(),
        }
        try:
            conn = self._connect()
        except sqlite3.OperationalError:
            return empty
        try:
            cutoff = (date.today() - timedelta(days=days)).isoformat()
            conds, params = ["n.published_at >= ?"], [cutoff]
            base_from = "news n"
            content_joins, availability_sql, recovery_sql = (
                self._news_content_projection(conn)
            )
            if ticker:
                conds.append("n.ticker = ?")
                params.append(self._canon(ticker))
            if source and source != "auto":
                conds.append("n.source = ?")
                params.append(source)
            ql = (q or "").strip()
            if len(ql) >= 3:
                base_from = "news_fts f JOIN news n ON n.id = f.rowid"
                conds.insert(0, "news_fts MATCH ?")
                params.insert(0, self._fts_match(ql))
            elif ql:
                conds.append("(n.title LIKE ? OR n.description LIKE ?)")
                params += [f"%{ql}%", f"%{ql}%"]
            if content_joins:
                base_from = f"{base_from} {content_joins}"
            common_where = " AND ".join(conds)

            content_counts = empty_content_counts()
            total = 0
            sources: dict[str, int] = {}
            day_counts: dict[str, int] = {}
            facet_rows = conn.execute(
                f"SELECT {availability_sql} AS availability, n.source, "
                "substr(n.published_at, 1, 10) AS published_day, "
                "COUNT(*) AS all_count, "
                f"SUM(CASE WHEN ? = 'all' OR ({availability_sql}) = ? "
                "THEN 1 ELSE 0 END) AS selected_count "
                f"FROM {base_from} WHERE {common_where} "
                "GROUP BY availability, n.source, published_day",
                [content, content, *params],
            ).fetchall()
            for (
                availability,
                source_key,
                day_key,
                all_count,
                selected_count,
            ) in facet_rows:
                if availability in content_counts:
                    content_counts[availability] += int(all_count)
                selected = int(selected_count)
                total += selected
                if selected:
                    sources[source_key] = sources.get(source_key, 0) + selected
                    day_counts[day_key] = day_counts.get(day_key, 0) + selected
            sources = dict(sorted(sources.items()))
            day_counts = dict(sorted(day_counts.items()))

            selected_params = list(params)
            selected_where = common_where
            if content != "all":
                selected_where += f" AND ({availability_sql}) = ?"
                selected_params.append(content)

            # Searching → RELEVANCE order (bm25, title weighted 10x over
            # description so passing mentions in summaries rank below real title
            # hits); browsing → chronological. bm25 is ascending-better in FTS5.
            order = (
                "bm25(news_fts, 10.0, 1.0), n.published_at DESC, n.id DESC"
                if base_from.startswith("news_fts")
                else "n.published_at DESC, n.id DESC"
            )
            rows = conn.execute(
                f"SELECT n.published_at, n.ticker, n.title, n.url, n.publisher, "
                f"n.source, n.description, {availability_sql}, {recovery_sql}, n.id "
                f"FROM {base_from} WHERE {selected_where} "
                f"ORDER BY {order} LIMIT ? OFFSET ?",
                [*selected_params, max(1, min(200, limit)), max(0, offset)]
            ).fetchall()
            from src.tools.saved_news import capture_key
            items = [{"capture_id": capture_key(r[9], r[5], r[1], r[0], r[2]),
                      "published_at": r[0], "ticker": r[1], "title": r[2],
                      "url": r[3], "publisher": r[4], "source": r[5],
                      "description": clean_snippet(r[6]),
                      "content_availability": r[7],
                      "content_recovery": r[8]} for r in rows]
            return {"available": True, "items": items, "total": total,
                    "sources": sources, "days": day_counts,
                    "content_counts": content_counts}
        except sqlite3.OperationalError as e:
            logger.warning(f"SqliteBackend.query_news_feed: {e}")
            return empty
        finally:
            conn.close()

    def query_news_capture(self, capture_id: str) -> dict:
        from contextlib import closing
        from src.news_normalized.cleaner import clean_news_body
        from src.tools.saved_news import capture_key, row_number, text_digest

        pk = row_number(capture_id)
        missing = {"error_code": "news_capture_not_found"}
        if pk is None:
            return missing
        try:
            with closing(self._connect()) as conn:
                joins, _, _ = self._news_content_projection(conn)
                body = "CASE WHEN b.body_status='fetched' THEN b.body_text END" if joins else "NULL"
                row = conn.execute(
                    f"SELECT n.id,n.source,n.ticker,n.published_at,n.title,n.url,n.publisher,n.description,{body} "
                    f"FROM news n {joins} WHERE n.id=?", (pk,),
                ).fetchone()
        except sqlite3.Error:
            return {"error_code": "news_capture_unavailable"}
        if not row or capture_key(*row[:5]) != capture_id:
            return missing
        summary = clean_news_body(row[7] or "", raw_format=None, source=row[1]).text
        # A normalized projection uses the beginning of its body as the legacy
        # description. Don't translate that text twice.
        body = row[8] or None
        if body and (body == summary or " ".join(body.split()).startswith(" ".join(summary.rstrip("…").split()))):
            summary = ""
        result = dict(capture_id=capture_id, source=row[1], ticker=row[2], published_at=row[3], title=row[4],
                      url=row[5], publisher=row[6], summary=summary or None, body_markdown=body)
        return {**result, "text_sha256": text_digest(result)}

    def _news_df(self, sql: str, params: list, cols: list) -> pd.DataFrame:
        try:
            conn = self._connect()
        except sqlite3.OperationalError:
            return pd.DataFrame(columns=cols)
        try:
            rows = conn.execute(sql, params).fetchall()
            return pd.DataFrame([tuple(r) for r in rows], columns=cols) if rows \
                else pd.DataFrame(columns=cols)
        except sqlite3.OperationalError as e:
            logger.warning(f"SqliteBackend news query failed ({e})")
            return pd.DataFrame(columns=cols)
        finally:
            conn.close()

    def query_fundamentals(self, ticker: str) -> dict:
        """Return the latest local fundamentals snapshot for ``ticker``.

        The result exposes ``snapshot``, ``fin_summary``, and ``ownership`` from
        stored report data. Any miss returns an empty dictionary.
        """
        ticker = self._canon(ticker)
        try:
            conn = self._connect()
        except sqlite3.OperationalError:
            return {}
        try:
            row = conn.execute(
                "SELECT data, snapshot_date FROM fundamentals "
                "WHERE ticker = ? ORDER BY snapshot_date DESC, id DESC LIMIT 1",
                (ticker,),
            ).fetchone()
        except sqlite3.OperationalError as e:
            logger.warning(f"SqliteBackend.query_fundamentals({ticker}): {e}")
            return {}
        finally:
            conn.close()
        if row is None:
            return {}
        try:
            data = json.loads(row["data"]) if isinstance(row["data"], str) else row["data"]
        except (ValueError, TypeError):
            return {}
        reports = data.get("reports", data) if isinstance(data, dict) else {}
        if not isinstance(reports, dict):
            reports = {}
        return {
            "ticker": ticker,
            "collected_at": row["snapshot_date"] or "",
            "snapshot": reports.get("ReportSnapshot", {}),
            "fin_summary": reports.get("ReportsFinSummary", {}),
            "ownership": reports.get("ReportsOwnership", {}),
        }

    # --- financial_cache (3c-C): the ONE writable path, local-primary -----------

    @staticmethod
    def _utc_now_iso() -> str:
        # Same format the cache stores expires_at in → string compare is chronological.
        from datetime import datetime, timezone
        return datetime.now(timezone.utc).isoformat(timespec="seconds")

    def _connect_rw(self) -> sqlite3.Connection:
        """Writable connection — used ONLY by ``set_financial_cache`` (every other
        method here is read-only). WAL + busy_timeout so a cache write is safe
        alongside the read-only routing reads."""
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.execute("PRAGMA busy_timeout = 10000")
        try:
            conn.execute("PRAGMA journal_mode = WAL")
        except sqlite3.OperationalError:
            pass
        return conn

    def get_financial_cache(self, cache_key: str) -> Optional[dict]:
        """LOCAL financial_cache read (cache_key-keyed), expiry-checked against now.
        Returns None on miss, expiry, or a missing table."""
        try:
            conn = self._connect()  # read-only
        except sqlite3.OperationalError:
            return None
        try:
            row = conn.execute(
                "SELECT data FROM financial_cache WHERE cache_key = ? AND expires_at > ?",
                (cache_key, self._utc_now_iso()),
            ).fetchone()
        except sqlite3.OperationalError:
            return None  # table absent (pre-3c-C DB) etc.
        finally:
            conn.close()
        if row is None:
            return None
        try:
            return json.loads(row["data"]) if isinstance(row["data"], str) else row["data"]
        except (ValueError, TypeError):
            return None

    def list_financial_cache_keys(self, ticker: str, source: str) -> list[str]:
        """Inventory retained request scopes without installing a missing database."""
        try:
            conn = self._connect()
        except sqlite3.OperationalError:
            return []
        try:
            return [row[0] for row in conn.execute(
                "SELECT cache_key FROM financial_cache WHERE ticker = ? AND source = ?",
                (ticker, source),
            )]
        except sqlite3.OperationalError:
            return []
        finally:
            conn.close()

    def get_financial_cache_entry(self, cache_key: str) -> Optional[dict]:
        """Read stored bytes and original timestamps, including expired entries.

        The caller must explicitly decide freshness; the legacy TTL-aware getter
        above is unchanged for other consumers. This method never creates a DB.
        """
        try:
            conn = self._connect()
        except sqlite3.OperationalError:
            return None
        try:
            row = conn.execute(
                "SELECT source, ticker, data, fetched_at, expires_at FROM financial_cache WHERE cache_key = ?",
                (cache_key,),
            ).fetchone()
        except sqlite3.OperationalError:
            return None
        finally:
            conn.close()
        if row is None:
            return None
        try:
            return {**dict(row), "data": json.loads(row["data"])}
        except (ValueError, TypeError):
            return None

    def set_financial_cache(self, cache_key: str, ticker: str, data: dict,
                            ttl_days: int = 90, source: str = "sec_edgar",
                            *, fetched_at: Optional[str] = None,
                            expires_at: Optional[str] = None) -> bool:
        """LOCAL-only financial_cache write — the single writable entry point of this
        backend. ``fetched_at``/``expires_at`` may be passed explicitly to promote an
        existing local row verbatim (preserving its TTL); otherwise derived from
        ``ttl_days`` at now. Best-effort: returns False on any failure.

        Serialized against a bootstrap rebuild via ``_CACHE_WRITE_LOCK`` so a write
        racing the swap is queued (lands in the swapped-in DB) rather than dropped
        with the old inode."""
        from datetime import datetime, timezone, timedelta
        now = datetime.now(timezone.utc)
        if fetched_at is None:
            fetched_at = now.isoformat(timespec="seconds")
        if expires_at is None:
            expires_at = (now + timedelta(days=ttl_days)).isoformat(timespec="seconds")
        from src.market_data_admin import _FIN_CACHE_SCHEMA, _CACHE_WRITE_LOCK
        with _CACHE_WRITE_LOCK:
            try:
                conn = self._connect_rw()
            except sqlite3.OperationalError as e:
                # must not be silent: a False here can mean a PAID response goes
                # uncached upstream (FinancialDatasetsClient warns + file-falls-back)
                logger.warning(f"SqliteBackend.set_financial_cache({cache_key}): "
                               f"cannot open DB for write ({e})")
                return False
            try:
                conn.executescript(_FIN_CACHE_SCHEMA)  # tolerate a pre-3c-C DB
                conn.execute(
                    "INSERT INTO financial_cache "
                    "(cache_key, source, ticker, data, fetched_at, expires_at) "
                    "VALUES (?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(cache_key) DO UPDATE SET "
                    "  source=excluded.source, ticker=excluded.ticker, data=excluded.data, "
                    "  fetched_at=excluded.fetched_at, expires_at=excluded.expires_at",
                    (cache_key, source, ticker.upper(), json.dumps(data), fetched_at, expires_at),
                )
                conn.commit()
                return True
            except (sqlite3.OperationalError, sqlite3.IntegrityError, TypeError, ValueError) as e:
                logger.warning(f"SqliteBackend.set_financial_cache({cache_key}): {e}")
                return False
            finally:
                conn.close()

    def get_available_tickers(self, data_type: str) -> List[str]:
        """Distinct tickers for a local domain."""
        table = {"prices": "prices", "news": "news"}.get(data_type)
        if data_type == "fundamentals":
            try:
                conn = self._connect()
            except sqlite3.OperationalError:
                return []
            try:
                return sorted(stored_annual_sec_fundamentals(conn))
            finally:
                conn.close()
        if table is None:
            return []
        try:
            conn = self._connect()
        except sqlite3.OperationalError:
            return []
        try:
            rows = conn.execute(f"SELECT DISTINCT ticker FROM {table} ORDER BY ticker").fetchall()
            return [r[0] for r in rows]
        except sqlite3.OperationalError:
            return []
        finally:
            conn.close()

    def close(self) -> None:
        """No persistent connection is held by this backend."""
        pass
