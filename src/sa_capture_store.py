"""Schema and connection discipline for ``data/sa_capture.db``.

This is the write authority for Seeking Alpha captures. Captures land here
first and all reads use the same local store.

Writer process model: the native messaging host is a FRESH OS process per
browser message, and the sidecar/CLI may read concurrently — so in-process
locks provide zero exclusion here. Every connection therefore self-arms:
WAL + busy_timeout + PRAGMA foreign_keys=ON (the sa_comment_signals ON DELETE
CASCADE is load-bearing for comment dedupe), and schema setup is cross-process
safe (PRAGMA user_version fast-path; empty-store initialization is atomic).
Existing historical stores require explicit authorized deployment, never a
write-open migration. Private legacy migration functions remain for rehearsals.

Type conventions:
  - Timestamps use one canonical text format: UTC ISO-8601 seconds
    'YYYY-MM-DDTHH:MM:SS+00:00' (mark-stale becomes a lexicographic TEXT
    compare — format uniformity is correctness-critical; see canon_ts()).
  - Dates use 'YYYY-MM-DD' text, booleans use INTEGER 0/1, numeric values use
    REAL, structured data uses JSON text, and identifiers use INTEGER PRIMARY KEY.
  - Queryable lists use junction tables rather than JSON arrays:
    sa_market_news.tickers → sa_market_news_tickers;
    sa_comment_signals.ticker_mentions/candidate_mentions →
    sa_signal_ticker_mentions / sa_signal_candidate_mentions.
  - Full-text search uses FTS5 external-content tables kept in sync by triggers.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

_PROJECT_ROOT = Path(__file__).resolve().parents[1]

_SCHEMA_VERSION_V2 = 2
_SCHEMA_VERSION_V3 = 3
_SCHEMA_VERSION_V4 = 4
_SCHEMA_VERSION_V5 = 5
_SCHEMA_VERSION_V6 = 6
_SCHEMA_VERSION_V7 = 7
_SCHEMA_VERSION_V8 = 8
_SCHEMA_VERSION_V9 = 9
_SCHEMA_VERSION_V10 = 10
_SCHEMA_VERSION_V11 = 11
_SCHEMA_VERSION_V12 = 12
_SCHEMA_VERSION_V13 = 13
SCHEMA_VERSION = 14
USE_LOCAL_SA_KEY = "use_local_sa"  # profile_settings key for the persisted flip toggle


def resolve_sa_db_path() -> str:
    """Return ``ARKSCOPE_SA_DB`` or the absolute default capture path."""
    return os.environ.get("ARKSCOPE_SA_DB") or str(_PROJECT_ROOT / "data" / "sa_capture.db")


# --- canonical value encoding ---------------------------------------------------

def canon_ts(value) -> Optional[str]:
    """Canonicalize ANY timestamp-ish value to the ONE on-disk format:
    'YYYY-MM-DDTHH:MM:SS+00:00' (UTC, seconds). Lexicographic order == time order,
    which apply_sa_refresh's mark-stale comparison depends on. None passes through."""
    if value is None:
        return None
    if isinstance(value, str):
        s = value.strip().replace("Z", "+00:00")
        if not s:
            return None
        # fromisoformat needs '+HH:MM' — normalize before parsing.
        if len(s) >= 3 and s[-3] in "+-" and s[-2:].isdigit():
            s += ":00"
        elif len(s) >= 5 and s[-5] in "+-" and s[-4:].isdigit():
            s = s[:-2] + ":" + s[-2:]
        try:
            value = datetime.fromisoformat(s)
        except ValueError:
            logger.warning(f"canon_ts: unparseable timestamp {value!r}")
            return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)  # treat naive as UTC
        return value.astimezone(timezone.utc).isoformat(timespec="seconds")
    logger.warning(f"canon_ts: unsupported type {type(value).__name__}")
    return None


def canon_date(value) -> Optional[str]:
    """Canonicalize a date-ish value to 'YYYY-MM-DD' TEXT (or None)."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    s = str(value).strip()
    return s[:10] if s else None


def now_ts() -> str:
    """The canonical 'now' string (replaces SQL NOW())."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def canon_sa_pick_symbol(value: object) -> Optional[str]:
    """Separate an Alpha Picks source marker from the tradable symbol identity."""
    if not isinstance(value, str):
        return None
    normalized = value.strip().upper()
    if normalized.endswith("*"):
        normalized = normalized[:-1]
    if not normalized or "*" in normalized:
        return None
    return normalized


# --- schema ----------------------------------------------------------------------

# Ports sql/007 + 014/015 final state: the original UNIQUE(symbol,picked_date[,status])
# constraints are GONE — identity is the two PARTIAL unique indexes only.
_SCHEMA = """
CREATE TABLE IF NOT EXISTS sa_pick_lineages (
    lineage_id   INTEGER PRIMARY KEY,
    symbol_key   TEXT NOT NULL CHECK(symbol_key <> '' AND symbol_key = UPPER(TRIM(symbol_key))),
    picked_date  TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    UNIQUE(symbol_key, picked_date)
);

CREATE TABLE IF NOT EXISTS sa_alpha_picks (
    id                  INTEGER PRIMARY KEY,
    lineage_id          INTEGER NOT NULL
                        REFERENCES sa_pick_lineages(lineage_id) ON DELETE RESTRICT,
    symbol              TEXT NOT NULL,
    company             TEXT NOT NULL,
    picked_date         TEXT NOT NULL,             -- 'YYYY-MM-DD'
    closed_date         TEXT,                      -- 'YYYY-MM-DD'
    portfolio_status    TEXT NOT NULL DEFAULT 'current',
    is_stale            INTEGER NOT NULL DEFAULT 0,
    return_pct          REAL,
    sector              TEXT,
    sa_rating           TEXT,
    holding_pct         REAL,
    detail_report       TEXT,
    detail_fetched_at   TEXT,
    raw_data            TEXT,                      -- JSON
    last_seen_snapshot  TEXT,                      -- canonical UTC ISO (mark-stale compares!)
    canonical_article_id TEXT,
    fetched_at          TEXT,
    updated_at          TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_sa_picks_current_unique
    ON sa_alpha_picks(symbol, picked_date, portfolio_status)
    WHERE portfolio_status = 'current';
CREATE UNIQUE INDEX IF NOT EXISTS idx_sa_picks_closed_unique
    ON sa_alpha_picks(symbol, picked_date, portfolio_status, closed_date)
    WHERE portfolio_status = 'closed';
CREATE INDEX IF NOT EXISTS idx_sa_picks_status ON sa_alpha_picks(portfolio_status);
CREATE INDEX IF NOT EXISTS idx_sa_picks_symbol ON sa_alpha_picks(symbol);
CREATE INDEX IF NOT EXISTS idx_sa_picks_snapshot ON sa_alpha_picks(last_seen_snapshot);
CREATE INDEX IF NOT EXISTS idx_sa_picks_stale ON sa_alpha_picks(is_stale) WHERE is_stale = 1;
CREATE INDEX IF NOT EXISTS idx_sa_picks_canonical_article ON sa_alpha_picks(canonical_article_id);
CREATE INDEX IF NOT EXISTS idx_sa_picks_lineage_status
    ON sa_alpha_picks(lineage_id, portfolio_status, is_stale);

CREATE TABLE IF NOT EXISTS sa_refresh_meta (
    scope            TEXT PRIMARY KEY,             -- 'current' / 'closed'
    last_attempt_at  TEXT,
    last_success_at  TEXT,
    snapshot_ts      TEXT,
    row_count        INTEGER DEFAULT 0,
    ok               INTEGER NOT NULL DEFAULT 0,
    last_error       TEXT,
    updated_at       TEXT
);

CREATE TABLE IF NOT EXISTS sa_articles (
    id                  INTEGER PRIMARY KEY,
    article_id          TEXT NOT NULL UNIQUE,
    url                 TEXT NOT NULL,
    title               TEXT NOT NULL,
    ticker              TEXT,
    author              TEXT,
    published_date      TEXT,                      -- 'YYYY-MM-DD'
    article_type        TEXT,
    body_markdown       TEXT,
    comments_count      INTEGER DEFAULT 0,
    detail_fetched_at   TEXT,
    comments_fetched_at TEXT,
    raw_data            TEXT,                      -- JSON
    fetched_at          TEXT,
    updated_at          TEXT,
    list_ticker                TEXT,
    list_ticker_observed_at    TEXT,
    detail_ticker              TEXT,
    detail_ticker_observed_at  TEXT,
    comments_count_observed_at TEXT,
    provider_comments_count_at_last_scan INTEGER
        CHECK(provider_comments_count_at_last_scan IS NULL
              OR provider_comments_count_at_last_scan >= 0),
    comment_recovery_state TEXT NOT NULL DEFAULT 'repaired'
        CHECK(comment_recovery_state IN
              ('repaired', 'pending', 'unreachable_terminal')),
    comment_recovery_started_at TEXT,
    comment_recovery_baseline_max_row_id INTEGER
        CHECK(comment_recovery_baseline_max_row_id IS NULL
              OR comment_recovery_baseline_max_row_id >= 0),
    comment_recovery_full_miss_count INTEGER NOT NULL DEFAULT 0
        CHECK(comment_recovery_full_miss_count >= 0),
    comment_recovery_parked_at TEXT,
    comment_recovery_last_terminal_at TEXT,
    comment_recovery_last_terminal_reason TEXT,
    comment_backfill_pending INTEGER NOT NULL DEFAULT 0
        CHECK(comment_backfill_pending IN (0, 1)),
    comment_scan_attempted_at TEXT,
    comment_scan_stop_reason TEXT,
    comment_scan_policy TEXT,
    comment_repair_target_revision INTEGER NOT NULL DEFAULT 0 CHECK(comment_repair_target_revision >= 0),
    comment_repair_target_count INTEGER CHECK(comment_repair_target_count IS NULL OR comment_repair_target_count >= 0),
    comment_repair_attempted_at TEXT,
    comment_repair_result TEXT,
    body_capture_json TEXT,
    structure_rebuilt_at TEXT,
    structure_scan_id TEXT,
    structure_target_revision INTEGER CHECK(structure_target_revision IS NULL OR structure_target_revision >= 0),
    structure_version INTEGER CHECK(structure_version IS NULL OR structure_version > 0),
    comment_archive_id TEXT CHECK(comment_archive_id IS NULL OR length(comment_archive_id) BETWEEN 1 AND 128)
);
CREATE INDEX IF NOT EXISTS idx_sa_articles_ticker ON sa_articles(ticker);
CREATE INDEX IF NOT EXISTS idx_sa_articles_published ON sa_articles(published_date DESC);
CREATE INDEX IF NOT EXISTS idx_sa_articles_type ON sa_articles(article_type);
CREATE INDEX IF NOT EXISTS idx_sa_articles_list_ticker ON sa_articles(list_ticker);
CREATE INDEX IF NOT EXISTS idx_sa_articles_detail_ticker ON sa_articles(detail_ticker);

CREATE TABLE IF NOT EXISTS sa_pick_article_links (
    link_id             INTEGER PRIMARY KEY,
    lineage_id          INTEGER NOT NULL
                        REFERENCES sa_pick_lineages(lineage_id) ON DELETE RESTRICT,
    article_id          TEXT NOT NULL
                        REFERENCES sa_articles(article_id) ON DELETE RESTRICT,
    role                TEXT NOT NULL CHECK(role IN ('entry', 'exit', 'update')),
    event_anchor_date   TEXT,
    link_source         TEXT NOT NULL CHECK(link_source IN ('auto', 'user')),
    evidence_codes      TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(evidence_codes)),
    supersedes_link_id  INTEGER
                        REFERENCES sa_pick_article_links(link_id) ON DELETE RESTRICT,
    linked_at           TEXT NOT NULL,
    revoked_at          TEXT,
    CHECK(role = 'update' OR event_anchor_date IS NOT NULL)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_sa_pick_links_active_entry
    ON sa_pick_article_links(lineage_id)
    WHERE role = 'entry' AND revoked_at IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS idx_sa_pick_links_active_exit
    ON sa_pick_article_links(lineage_id, event_anchor_date)
    WHERE role = 'exit' AND revoked_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_sa_pick_links_event
    ON sa_pick_article_links(lineage_id, role, event_anchor_date, revoked_at);

CREATE TABLE IF NOT EXISTS sa_pick_article_decisions (
    decision_id        INTEGER PRIMARY KEY,
    lineage_id         INTEGER NOT NULL
                       REFERENCES sa_pick_lineages(lineage_id) ON DELETE RESTRICT,
    article_id         TEXT NOT NULL
                       REFERENCES sa_articles(article_id) ON DELETE RESTRICT,
    role               TEXT NOT NULL CHECK(role IN ('entry', 'exit')),
    event_anchor_date  TEXT NOT NULL,
    decision           TEXT NOT NULL CHECK(decision = 'rejected'),
    reason_code        TEXT NOT NULL,
    decided_at         TEXT NOT NULL,
    UNIQUE(lineage_id, role, event_anchor_date, article_id)
);
CREATE INDEX IF NOT EXISTS idx_sa_pick_decisions_event
    ON sa_pick_article_decisions(lineage_id, role, event_anchor_date);

CREATE TABLE IF NOT EXISTS sa_article_comments (
    id                INTEGER PRIMARY KEY,
    article_id        TEXT NOT NULL REFERENCES sa_articles(article_id),
    comment_id        TEXT NOT NULL,
    parent_comment_id TEXT,
    commenter         TEXT,
    comment_text      TEXT NOT NULL,
    upvotes           INTEGER DEFAULT 0,
    comment_date      TEXT,
    fetched_at        TEXT,
    root_comment_id TEXT,
    root_relation_source TEXT NOT NULL DEFAULT 'unknown' CHECK(root_relation_source IN ('dom','unknown')),
    root_observed_at TEXT,
    root_scan_id TEXT,
    structure_version INTEGER CHECK(structure_version IS NULL OR structure_version > 0),
    addressed_comment_id TEXT,
    addressed_relation_source TEXT NOT NULL DEFAULT 'unknown' CHECK(addressed_relation_source IN ('mention_inferred','unknown')),
    last_seen_complete_scan_id TEXT,
    not_seen_in_complete_scan TEXT,
    comment_event_at TEXT,
    comment_event_source TEXT,
    comment_event_raw TEXT CHECK(comment_event_raw IS NULL OR length(comment_event_raw) <= 160),
    comment_event_observed_at TEXT,
    comment_event_browser_timezone TEXT CHECK(comment_event_browser_timezone IS NULL OR length(comment_event_browser_timezone) <= 64),
    UNIQUE(article_id, comment_id)
);
CREATE INDEX IF NOT EXISTS idx_sa_comments_article ON sa_article_comments(article_id);
CREATE INDEX IF NOT EXISTS idx_sa_comments_event ON sa_article_comments(comment_event_at, article_id, id);

CREATE TABLE IF NOT EXISTS sa_market_news (
    id                INTEGER PRIMARY KEY,
    news_id           TEXT NOT NULL UNIQUE,
    url               TEXT NOT NULL,
    title             TEXT NOT NULL,
    published_at      TEXT,
    published_text    TEXT,
    published_date    TEXT,
    published_precision TEXT CHECK(published_precision IN ('timestamp','date','unknown')),
    published_source  TEXT CHECK(published_source IN ('card_time','card_date','detail_time','unknown')),
    published_timezone TEXT,
    published_observed_at TEXT,
    published_window_start TEXT,
    published_window_end TEXT,
    category          TEXT,
    summary           TEXT,
    comments_count    INTEGER DEFAULT 0,
    raw_data          TEXT,                        -- JSON
    body_markdown     TEXT,
    detail_fetched_at TEXT,
    fetched_at        TEXT,
    updated_at        TEXT
);
CREATE INDEX IF NOT EXISTS idx_sa_market_news_published ON sa_market_news(published_at DESC);
CREATE INDEX IF NOT EXISTS idx_sa_market_news_detail_fetched ON sa_market_news(detail_fetched_at DESC);

-- TEXT[] tickers → junction (locked L8). Row-deletes cascade; the writer replaces
-- a news row's set with delete+insert inside its upsert transaction.
CREATE TABLE IF NOT EXISTS sa_market_news_tickers (
    news_row_id INTEGER NOT NULL REFERENCES sa_market_news(id) ON DELETE CASCADE,
    ticker      TEXT NOT NULL,
    PRIMARY KEY (news_row_id, ticker)
);
CREATE INDEX IF NOT EXISTS idx_sa_mn_tickers_ticker ON sa_market_news_tickers(ticker);

CREATE TABLE IF NOT EXISTS sa_comment_signals (
    comment_row_id     INTEGER PRIMARY KEY
                       REFERENCES sa_article_comments(id) ON DELETE CASCADE,
    article_id         TEXT NOT NULL,
    comment_id         TEXT NOT NULL,
    keyword_buckets    TEXT NOT NULL DEFAULT '{}', -- JSON
    high_value_score   REAL NOT NULL DEFAULT 0.0,
    needs_verification INTEGER NOT NULL DEFAULT 0,
    rule_set_version   TEXT NOT NULL,
    extracted_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sa_comment_signals_score ON sa_comment_signals(high_value_score DESC);
CREATE INDEX IF NOT EXISTS idx_sa_comment_signals_extracted
    ON sa_comment_signals(extracted_at DESC, rule_set_version);
CREATE INDEX IF NOT EXISTS idx_sa_comment_signals_article ON sa_comment_signals(article_id);

CREATE TABLE IF NOT EXISTS sa_signal_ticker_mentions (
    comment_row_id INTEGER NOT NULL REFERENCES sa_comment_signals(comment_row_id) ON DELETE CASCADE,
    ticker         TEXT NOT NULL,
    PRIMARY KEY (comment_row_id, ticker)
);
CREATE INDEX IF NOT EXISTS idx_sa_sig_tm_ticker ON sa_signal_ticker_mentions(ticker);

CREATE TABLE IF NOT EXISTS sa_signal_candidate_mentions (
    comment_row_id INTEGER NOT NULL REFERENCES sa_comment_signals(comment_row_id) ON DELETE CASCADE,
    ticker         TEXT NOT NULL,
    PRIMARY KEY (comment_row_id, ticker)
);

-- FTS5 mirrors (3b news precedent: porter+unicode61), kept in sync by triggers so
-- every writer — fresh host processes included — maintains them automatically.
CREATE VIRTUAL TABLE IF NOT EXISTS sa_articles_fts
    USING fts5(title, body_markdown, content='sa_articles', content_rowid='id',
               tokenize='porter unicode61');
CREATE TRIGGER IF NOT EXISTS sa_articles_fts_ai AFTER INSERT ON sa_articles BEGIN
    INSERT INTO sa_articles_fts(rowid, title, body_markdown)
        VALUES (new.id, new.title, new.body_markdown);
END;
CREATE TRIGGER IF NOT EXISTS sa_articles_fts_ad AFTER DELETE ON sa_articles BEGIN
    INSERT INTO sa_articles_fts(sa_articles_fts, rowid, title, body_markdown)
        VALUES ('delete', old.id, old.title, old.body_markdown);
END;
CREATE TRIGGER IF NOT EXISTS sa_articles_fts_au AFTER UPDATE ON sa_articles BEGIN
    INSERT INTO sa_articles_fts(sa_articles_fts, rowid, title, body_markdown)
        VALUES ('delete', old.id, old.title, old.body_markdown);
    INSERT INTO sa_articles_fts(rowid, title, body_markdown)
        VALUES (new.id, new.title, new.body_markdown);
END;

CREATE VIRTUAL TABLE IF NOT EXISTS sa_market_news_fts
    USING fts5(title, summary, content='sa_market_news', content_rowid='id',
               tokenize='porter unicode61');
CREATE TRIGGER IF NOT EXISTS sa_mn_fts_ai AFTER INSERT ON sa_market_news BEGIN
    INSERT INTO sa_market_news_fts(rowid, title, summary)
        VALUES (new.id, new.title, new.summary);
END;
CREATE TRIGGER IF NOT EXISTS sa_mn_fts_ad AFTER DELETE ON sa_market_news BEGIN
    INSERT INTO sa_market_news_fts(sa_market_news_fts, rowid, title, summary)
        VALUES ('delete', old.id, old.title, old.summary);
END;
CREATE TRIGGER IF NOT EXISTS sa_mn_fts_au AFTER UPDATE ON sa_market_news BEGIN
    INSERT INTO sa_market_news_fts(sa_market_news_fts, rowid, title, summary)
        VALUES ('delete', old.id, old.title, old.summary);
    INSERT INTO sa_market_news_fts(rowid, title, summary)
        VALUES (new.id, new.title, new.summary);
END;

CREATE TABLE IF NOT EXISTS schema_migrations (
    version    INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);
"""

_V3_SYMBOL_IDENTITY_TRIGGER_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TRIGGER IF NOT EXISTS sa_pick_lineages_reject_provider_marker_insert
    BEFORE INSERT ON sa_pick_lineages
    WHEN instr(NEW.symbol_key, '*') > 0
    BEGIN
        SELECT RAISE(ABORT, 'Alpha Picks symbol identity contains provider marker');
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS sa_pick_lineages_reject_provider_marker_update
    BEFORE UPDATE OF symbol_key ON sa_pick_lineages
    WHEN instr(NEW.symbol_key, '*') > 0
    BEGIN
        SELECT RAISE(ABORT, 'Alpha Picks symbol identity contains provider marker');
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS sa_alpha_picks_reject_provider_marker_insert
    BEFORE INSERT ON sa_alpha_picks
    WHEN instr(NEW.symbol, '*') > 0
    BEGIN
        SELECT RAISE(ABORT, 'Alpha Picks symbol identity contains provider marker');
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS sa_alpha_picks_reject_provider_marker_update
    BEFORE UPDATE OF symbol ON sa_alpha_picks
    WHEN instr(NEW.symbol, '*') > 0
    BEGIN
        SELECT RAISE(ABORT, 'Alpha Picks symbol identity contains provider marker');
    END
    """,
)
_SCHEMA += ";\n".join(_V3_SYMBOL_IDENTITY_TRIGGER_STATEMENTS) + ";\n"

_V4_COMPANY_STATEMENTS = (
    """CREATE TABLE IF NOT EXISTS sa_company_observations (
        observation_id TEXT PRIMARY KEY,
        ticker TEXT NOT NULL,
        statement TEXT NOT NULL,
        period_view TEXT NOT NULL,
        currency TEXT NOT NULL,
        captured_at TEXT NOT NULL,
        last_captured_at TEXT NOT NULL,
        received_at TEXT NOT NULL,
        body_json TEXT NOT NULL CHECK(json_valid(body_json)),
        byte_count INTEGER NOT NULL CHECK(byte_count > 0)
    )""",
    """CREATE INDEX IF NOT EXISTS idx_sa_company_scope
       ON sa_company_observations(ticker, statement, period_view, currency, last_captured_at DESC)""",
)
_SCHEMA += ";\n".join(_V4_COMPANY_STATEMENTS) + ";\n"


class SchemaDeploymentRequired(RuntimeError):
    code = "sa_capture_schema_deployment_required"
    retryable = False
    detail = "explicit authorized v14 deployment required"

    def __init__(self):
        super().__init__(self.code + ": " + self.detail)


class SchemaInspectionRequired(SchemaDeploymentRequired):
    detail = "read-only schema inspection unavailable; authorized inspection/recovery required"


def require_deployed(conn: sqlite3.Connection) -> None:
    """Check one schema snapshot without finishing a caller-owned transaction.

    A caller-supplied RW connection may already permit crash recovery. Path-based
    write opens must first use _deployment_preflight's genuine read-only handle.
    """
    owns_snapshot = not conn.in_transaction
    try:
        if owns_snapshot:
            conn.execute("BEGIN")
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if 0 < version < SCHEMA_VERSION or (
            version == 0 and conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
        ):
            raise SchemaDeploymentRequired()
    except sqlite3.Error as exc:
        raise SchemaInspectionRequired() from exc
    finally:
        if owns_snapshot:
            conn.rollback()


@contextmanager
def _deployment_preflight(path):
    """Refuse historical/uninspectable files before opening any RW handle."""
    conn = None
    try:
        try:
            if Path(path).exists():
                conn = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=30.0)
                # Keep the reader snapshot until the new RW handle has passed
                # its own gate. query_only on a RW handle cannot stop recovery.
                conn.execute("BEGIN")
                require_deployed(conn)
        except (sqlite3.Error, OSError) as exc:
            raise SchemaInspectionRequired() from exc
        yield
    finally:
        if conn is not None:
            conn.close()


def connect(db_path: Optional[str] = None, *, read_only: bool = False) -> sqlite3.Connection:
    """Open sa_capture.db with the per-connection discipline EVERY caller needs
    (fresh-per-message host processes get no help from in-process state):
    WAL + busy_timeout + foreign_keys=ON, schema ensured (rw only), Row factory.
    """
    path = db_path or resolve_sa_db_path()
    if read_only:
        if not Path(path).exists():
            # Fresh profile: the capture DB does not exist yet. Serve an empty
            # in-memory schema so readers get honest-empty rows without creating
            conn = sqlite3.connect(":memory:", timeout=10.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout = 10000")
            conn.execute("PRAGMA foreign_keys = ON")
            ensure_schema(conn)
            return conn
        conn = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 10000")
        return conn
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with _deployment_preflight(path):
        conn = sqlite3.connect(path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        try:
            require_deployed(conn)
        except Exception:
            conn.close()
            raise
    try:
        conn.execute("PRAGMA busy_timeout = 30000")
        try:
            conn.execute("PRAGMA journal_mode = WAL")
        except sqlite3.OperationalError:
            pass
        conn.execute("PRAGMA foreign_keys = ON")  # CASCADE is load-bearing (signals dedupe)
        ensure_schema(conn)
    except Exception:
        conn.close()
        raise
    return conn


def _capture_schema_version(conn: sqlite3.Connection) -> int:
    from src.sa.article_review_schema import validate_review_schema

    # Version and owner DDL must share a snapshot across concurrent migration commits.
    owns_snapshot = not conn.in_transaction
    if owns_snapshot:
        conn.execute("BEGIN")
    try:
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if version > SCHEMA_VERSION:
            raise RuntimeError(f"unsupported sa_capture schema version: {version}")
        validate_review_schema(conn, installed=version in (13, SCHEMA_VERSION))
        return version
    finally:
        if owns_snapshot:
            conn.rollback()


def _migrate_v2_to_v3(conn: sqlite3.Connection) -> None:
    """Atomically remove provider marker suffixes from persisted ticker identity."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = _capture_schema_version(conn)
        if version in {_SCHEMA_VERSION_V3, _SCHEMA_VERSION_V4, _SCHEMA_VERSION_V5, _SCHEMA_VERSION_V6, _SCHEMA_VERSION_V7, _SCHEMA_VERSION_V8, _SCHEMA_VERSION_V9, _SCHEMA_VERSION_V10, _SCHEMA_VERSION_V11, _SCHEMA_VERSION_V12, _SCHEMA_VERSION_V13, SCHEMA_VERSION}:
            conn.commit()
            return
        if version != _SCHEMA_VERSION_V2:
            raise RuntimeError(f"unsupported sa_capture schema version: {version}")

        lineage_updates: list[tuple[str, int]] = []
        for lineage_id, symbol_key, picked_date in conn.execute(
            "SELECT lineage_id, symbol_key, picked_date FROM sa_pick_lineages "
            "WHERE instr(symbol_key, '*') > 0 ORDER BY lineage_id"
        ):
            canonical = canon_sa_pick_symbol(symbol_key)
            if canonical is None or canonical == symbol_key:
                raise RuntimeError("invalid Alpha Picks provider-marked lineage symbol")
            collision = conn.execute(
                "SELECT lineage_id FROM sa_pick_lineages "
                "WHERE symbol_key=? AND picked_date=? AND lineage_id<>?",
                (canonical, picked_date, lineage_id),
            ).fetchone()
            if collision is not None:
                raise RuntimeError("Alpha Picks canonical symbol collision")
            lineage_updates.append((canonical, int(lineage_id)))

        pick_updates: list[tuple[str, int]] = []
        for pick_id, lineage_id, symbol in conn.execute(
            "SELECT id, lineage_id, symbol FROM sa_alpha_picks "
            "WHERE instr(symbol, '*') > 0 ORDER BY id"
        ):
            canonical = canon_sa_pick_symbol(symbol)
            if canonical is None or canonical == symbol:
                raise RuntimeError("invalid Alpha Picks provider-marked pick symbol")
            lineage = conn.execute(
                "SELECT symbol_key FROM sa_pick_lineages WHERE lineage_id=?",
                (lineage_id,),
            ).fetchone()
            if lineage is None or canon_sa_pick_symbol(lineage[0]) != canonical:
                raise RuntimeError("Alpha Picks pick and lineage symbol mismatch")
            pick_updates.append((canonical, int(pick_id)))

        conn.executemany(
            "UPDATE sa_alpha_picks SET symbol=? WHERE id=?",
            pick_updates,
        )
        conn.executemany(
            "UPDATE sa_pick_lineages SET symbol_key=? WHERE lineage_id=?",
            lineage_updates,
        )
        remaining = int(
            conn.execute(
                "SELECT "
                "(SELECT COUNT(*) FROM sa_alpha_picks WHERE instr(symbol, '*') > 0) + "
                "(SELECT COUNT(*) FROM sa_pick_lineages WHERE instr(symbol_key, '*') > 0)"
            ).fetchone()[0]
        )
        if remaining:
            raise RuntimeError("Alpha Picks provider marker migration incomplete")

        for statement in _V3_SYMBOL_IDENTITY_TRIGGER_STATEMENTS:
            conn.execute(statement)

        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (_SCHEMA_VERSION_V3, now_ts()),
        )
        conn.execute(f"PRAGMA user_version = {_SCHEMA_VERSION_V3}")
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def _migrate_v3_to_v4(conn: sqlite3.Connection) -> None:
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = _capture_schema_version(conn)
        if version in {_SCHEMA_VERSION_V4, _SCHEMA_VERSION_V5, _SCHEMA_VERSION_V6, _SCHEMA_VERSION_V7, _SCHEMA_VERSION_V8, _SCHEMA_VERSION_V9, _SCHEMA_VERSION_V10, _SCHEMA_VERSION_V11, _SCHEMA_VERSION_V12, _SCHEMA_VERSION_V13, SCHEMA_VERSION}:
            conn.commit()
            return
        if version != _SCHEMA_VERSION_V3:
            raise RuntimeError(f"unsupported sa_capture schema version: {version}")
        for statement in _V4_COMPANY_STATEMENTS:
            conn.execute(statement)
        conn.execute("INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                     (_SCHEMA_VERSION_V4, now_ts()))
        conn.execute(f"PRAGMA user_version = {_SCHEMA_VERSION_V4}")
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def _migrate_v4_to_v5(conn: sqlite3.Connection) -> None:
    """Keep unknown historical acquisition evidence unknown under a write lock."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = _capture_schema_version(conn)
        if version in {_SCHEMA_VERSION_V5, _SCHEMA_VERSION_V6, _SCHEMA_VERSION_V7, _SCHEMA_VERSION_V8, _SCHEMA_VERSION_V9, _SCHEMA_VERSION_V10, _SCHEMA_VERSION_V11, _SCHEMA_VERSION_V12, _SCHEMA_VERSION_V13, SCHEMA_VERSION}:
            conn.commit()
            return
        if version != _SCHEMA_VERSION_V4:
            raise RuntimeError(f"unsupported sa_capture schema version: {version}")
        conn.execute("ALTER TABLE sa_articles ADD COLUMN comment_backfill_pending "
                     "INTEGER NOT NULL DEFAULT 0 CHECK(comment_backfill_pending IN (0, 1))")
        conn.execute("ALTER TABLE sa_articles ADD COLUMN comment_scan_attempted_at TEXT")
        conn.execute("ALTER TABLE sa_articles ADD COLUMN comment_scan_stop_reason TEXT")
        conn.execute("INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                     (_SCHEMA_VERSION_V5, now_ts()))
        conn.execute(f"PRAGMA user_version = {_SCHEMA_VERSION_V5}")
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def _migrate_v5_to_v6(conn: sqlite3.Connection) -> None:
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = _capture_schema_version(conn)
        if version in {_SCHEMA_VERSION_V6, _SCHEMA_VERSION_V7, _SCHEMA_VERSION_V8, _SCHEMA_VERSION_V9, _SCHEMA_VERSION_V10, _SCHEMA_VERSION_V11, _SCHEMA_VERSION_V12, _SCHEMA_VERSION_V13, SCHEMA_VERSION}:
            conn.commit()
            return
        if version != _SCHEMA_VERSION_V5:
            raise RuntimeError(f"unsupported sa_capture schema version: {version}")
        conn.execute("ALTER TABLE sa_articles ADD COLUMN comment_scan_policy TEXT")
        conn.execute("INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                     (_SCHEMA_VERSION_V6, now_ts()))
        conn.execute(f"PRAGMA user_version = {_SCHEMA_VERSION_V6}")
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def _migrate_v6_to_v7(conn: sqlite3.Connection) -> None:
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = _capture_schema_version(conn)
        if version in {_SCHEMA_VERSION_V7, _SCHEMA_VERSION_V8, _SCHEMA_VERSION_V9, _SCHEMA_VERSION_V10, _SCHEMA_VERSION_V11, _SCHEMA_VERSION_V12, _SCHEMA_VERSION_V13, SCHEMA_VERSION}:
            conn.commit()
            return
        if version != _SCHEMA_VERSION_V6:
            raise RuntimeError(f"unsupported sa_capture schema version: {version}")
        conn.execute("ALTER TABLE sa_articles ADD COLUMN body_capture_json TEXT")
        conn.execute("INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                     (_SCHEMA_VERSION_V7, now_ts()))
        conn.execute(f"PRAGMA user_version = {_SCHEMA_VERSION_V7}")
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def _migrate_v7_to_v8(conn: sqlite3.Connection) -> None:
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = _capture_schema_version(conn)
        if version in {_SCHEMA_VERSION_V8, _SCHEMA_VERSION_V9, _SCHEMA_VERSION_V10, _SCHEMA_VERSION_V11, _SCHEMA_VERSION_V12, _SCHEMA_VERSION_V13, SCHEMA_VERSION}:
            conn.commit()
            return
        if version != _SCHEMA_VERSION_V7:
            raise RuntimeError(f"unsupported sa_capture schema version: {version}")
        for definition in (
            "comment_repair_target_revision INTEGER NOT NULL DEFAULT 0 CHECK(comment_repair_target_revision >= 0)",
            "comment_repair_target_count INTEGER CHECK(comment_repair_target_count IS NULL OR comment_repair_target_count >= 0)",
            "comment_repair_attempted_at TEXT", "comment_repair_result TEXT",
        ):
            conn.execute("ALTER TABLE sa_articles ADD COLUMN " + definition)
        conn.execute("INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                     (_SCHEMA_VERSION_V8, now_ts()))
        conn.execute(f"PRAGMA user_version = {_SCHEMA_VERSION_V8}")
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def _migrate_v8_to_v9(conn: sqlite3.Connection) -> None:
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = _capture_schema_version(conn)
        if version in {_SCHEMA_VERSION_V9, _SCHEMA_VERSION_V10, _SCHEMA_VERSION_V11, _SCHEMA_VERSION_V12, _SCHEMA_VERSION_V13, SCHEMA_VERSION}:
            conn.commit()
            return
        if version != _SCHEMA_VERSION_V8:
            raise RuntimeError(f"unsupported sa_capture schema version: {version}")
        for definition in (
            "structure_rebuilt_at TEXT", "structure_scan_id TEXT",
            "structure_target_revision INTEGER CHECK(structure_target_revision IS NULL OR structure_target_revision >= 0)",
            "structure_version INTEGER CHECK(structure_version IS NULL OR structure_version > 0)",
        ):
            conn.execute("ALTER TABLE sa_articles ADD COLUMN " + definition)
        for definition in (
            "root_comment_id TEXT",
            "root_relation_source TEXT NOT NULL DEFAULT 'unknown' CHECK(root_relation_source IN ('dom','unknown'))",
            "root_observed_at TEXT", "root_scan_id TEXT",
            "structure_version INTEGER CHECK(structure_version IS NULL OR structure_version > 0)",
            "addressed_comment_id TEXT",
            "addressed_relation_source TEXT NOT NULL DEFAULT 'unknown' CHECK(addressed_relation_source IN ('mention_inferred','unknown'))",
            "last_seen_complete_scan_id TEXT", "not_seen_in_complete_scan TEXT",
        ):
            conn.execute("ALTER TABLE sa_article_comments ADD COLUMN " + definition)
        conn.execute("INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                     (_SCHEMA_VERSION_V9, now_ts()))
        conn.execute(f"PRAGMA user_version = {_SCHEMA_VERSION_V9}")
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def _migrate_v9_to_v10(conn: sqlite3.Connection) -> None:
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = _capture_schema_version(conn)
        if version in {_SCHEMA_VERSION_V10, _SCHEMA_VERSION_V11, _SCHEMA_VERSION_V12, _SCHEMA_VERSION_V13, SCHEMA_VERSION}:
            conn.commit()
            return
        if version != _SCHEMA_VERSION_V9:
            raise RuntimeError(f"unsupported sa_capture schema version: {version}")
        for definition in (
            "published_date TEXT",
            "published_precision TEXT CHECK(published_precision IN ('timestamp','date','unknown'))",
            "published_source TEXT CHECK(published_source IN ('card_time','card_date','detail_time','unknown'))",
            "published_timezone TEXT", "published_observed_at TEXT",
            "published_window_start TEXT", "published_window_end TEXT",
        ):
            conn.execute("ALTER TABLE sa_market_news ADD COLUMN " + definition)
        conn.execute("INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                     (_SCHEMA_VERSION_V10, now_ts()))
        conn.execute(f"PRAGMA user_version = {_SCHEMA_VERSION_V10}")
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def _migrate_v10_to_v11(conn: sqlite3.Connection) -> None:
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = _capture_schema_version(conn)
        if version in {_SCHEMA_VERSION_V11, _SCHEMA_VERSION_V12, _SCHEMA_VERSION_V13, SCHEMA_VERSION}:
            conn.commit()
            return
        if version != _SCHEMA_VERSION_V10:
            raise RuntimeError(f"unsupported sa_capture schema version: {version}")
        conn.execute("ALTER TABLE sa_articles ADD COLUMN comment_archive_id TEXT "
                     "CHECK(comment_archive_id IS NULL OR length(comment_archive_id) BETWEEN 1 AND 128)")
        for definition in (
            "comment_event_at TEXT", "comment_event_source TEXT",
            "comment_event_raw TEXT CHECK(comment_event_raw IS NULL OR length(comment_event_raw) <= 160)",
            "comment_event_observed_at TEXT",
            "comment_event_browser_timezone TEXT CHECK(comment_event_browser_timezone IS NULL OR length(comment_event_browser_timezone) <= 64)",
        ):
            conn.execute("ALTER TABLE sa_article_comments ADD COLUMN " + definition)
        conn.execute("CREATE INDEX idx_sa_comments_event ON sa_article_comments(comment_event_at, article_id, id)")
        conn.execute("INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                     (_SCHEMA_VERSION_V11, now_ts()))
        conn.execute(f"PRAGMA user_version = {_SCHEMA_VERSION_V11}")
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def _migrate_v11_to_v12(conn: sqlite3.Connection) -> None:
    from src.sa.holding_period_store import install

    conn.execute("BEGIN IMMEDIATE")
    try:
        version = _capture_schema_version(conn)
        if version in {_SCHEMA_VERSION_V12, _SCHEMA_VERSION_V13, SCHEMA_VERSION}:
            conn.commit()
            return
        if version != _SCHEMA_VERSION_V11:
            raise RuntimeError(f"unsupported sa_capture schema version: {version}")
        install(conn)
        conn.execute("INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                     (_SCHEMA_VERSION_V12, now_ts()))
        conn.execute(f"PRAGMA user_version = {_SCHEMA_VERSION_V12}")
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def _review_integrity_gate(conn: sqlite3.Connection) -> None:
    if [tuple(row) for row in conn.execute("PRAGMA integrity_check")] != [("ok",)]:
        raise ValueError("sa_review_integrity_check_failed")
    if conn.execute("PRAGMA foreign_key_check").fetchall():
        raise ValueError("sa_review_foreign_key_check_failed")


def _initialize_empty_store(conn: sqlite3.Connection) -> None:
    from src.sa.article_review_schema import install_review_schema
    from src.sa.holding_period_store import install as install_period_schema

    if conn.in_transaction:
        raise ValueError("sa_review_migration_requires_idle_connection")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = _capture_schema_version(conn)
        if version == SCHEMA_VERSION:
            conn.commit()
            return
        require_deployed(conn)
        if version != 0:
            raise SchemaDeploymentRequired()
        # executescript commits implicitly; execute complete statements instead
        # so concurrent first opens never see a partially initialized v12 store.
        statement = ""
        for line in _SCHEMA.splitlines(keepends=True):
            statement += line
            if sqlite3.complete_statement(statement):
                conn.execute(statement)
                statement = ""
        if statement.strip():
            raise ValueError("incomplete capture schema statement")
        install_period_schema(conn)
        conn.execute("PRAGMA user_version=12")
        install_review_schema(conn)
        from src.sa.article_link_schema import install_link_schema
        install_link_schema(conn)
        _review_integrity_gate(conn)
        conn.executemany("INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                         [(version, now_ts()) for version in (11, 12, 13, 14)])
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Add owner tables without converting history or admitting portfolio facts."""
    require_deployed(conn)
    version = _capture_schema_version(conn)
    if version == SCHEMA_VERSION:
        return
    if version == 0:
        _initialize_empty_store(conn)
        return
    raise SchemaDeploymentRequired()


def _ensure_schema_through_v10(conn: sqlite3.Connection) -> None:
    """Ensure the current schema or migrate older versions under the correct lock.

    Current databases validate their owner DDL on the version fast path. Fresh
    version-0 creation retains the established idempotent ``executescript``
    guarantee: its implicit commit means concurrent creators may interleave, so
    every statement in ``_SCHEMA`` remains idempotent. The version stamp gets a
    new writer lock and recheck after that implicit commit. Versioned migrations run
    inside ``BEGIN IMMEDIATE`` transactions with version re-checks, so two native
    host processes cannot interleave the same migration.
    """
    version = _capture_schema_version(conn)
    if version in {_SCHEMA_VERSION_V10, _SCHEMA_VERSION_V11, _SCHEMA_VERSION_V12, _SCHEMA_VERSION_V13, SCHEMA_VERSION}:
        return
    if version == _SCHEMA_VERSION_V9:
        _migrate_v9_to_v10(conn)
        return
    if version == _SCHEMA_VERSION_V8:
        _migrate_v8_to_v9(conn)
        _migrate_v9_to_v10(conn)
        return
    if version == _SCHEMA_VERSION_V7:
        _migrate_v7_to_v8(conn)
        _migrate_v8_to_v9(conn)
        _migrate_v9_to_v10(conn)
        return
    if version == _SCHEMA_VERSION_V2:
        _migrate_v2_to_v3(conn)
        _migrate_v3_to_v4(conn)
        _migrate_v4_to_v5(conn)
        _migrate_v5_to_v6(conn)
        _migrate_v6_to_v7(conn)
        _migrate_v7_to_v8(conn)
        _migrate_v8_to_v9(conn)
        _migrate_v9_to_v10(conn)
        return
    if version == _SCHEMA_VERSION_V3:
        _migrate_v3_to_v4(conn)
        _migrate_v4_to_v5(conn)
        _migrate_v5_to_v6(conn)
        _migrate_v6_to_v7(conn)
        _migrate_v7_to_v8(conn)
        _migrate_v8_to_v9(conn)
        _migrate_v9_to_v10(conn)
        return
    if version == _SCHEMA_VERSION_V4:
        _migrate_v4_to_v5(conn)
        _migrate_v5_to_v6(conn)
        _migrate_v6_to_v7(conn)
        _migrate_v7_to_v8(conn)
        _migrate_v8_to_v9(conn)
        _migrate_v9_to_v10(conn)
        return
    if version == _SCHEMA_VERSION_V5:
        _migrate_v5_to_v6(conn)
        _migrate_v6_to_v7(conn)
        _migrate_v7_to_v8(conn)
        _migrate_v8_to_v9(conn)
        _migrate_v9_to_v10(conn)
        return
    if version == _SCHEMA_VERSION_V6:
        _migrate_v6_to_v7(conn)
        _migrate_v7_to_v8(conn)
        _migrate_v8_to_v9(conn)
        _migrate_v9_to_v10(conn)
        return
    if version != 0:
        raise RuntimeError(f"unsupported sa_capture schema version: {version}")

    conn.execute("BEGIN IMMEDIATE")
    try:
        version = _capture_schema_version(conn)
        if version in {_SCHEMA_VERSION_V11, _SCHEMA_VERSION_V12, _SCHEMA_VERSION_V13, SCHEMA_VERSION}:
            conn.commit()
            return
        if version in {_SCHEMA_VERSION_V2, _SCHEMA_VERSION_V3, _SCHEMA_VERSION_V4, _SCHEMA_VERSION_V5, _SCHEMA_VERSION_V6, _SCHEMA_VERSION_V7, _SCHEMA_VERSION_V8, _SCHEMA_VERSION_V9, _SCHEMA_VERSION_V10}:
            conn.commit()
            ensure_schema(conn)
            return
        if version != 0:
            raise RuntimeError(f"unsupported sa_capture schema version: {version}")
        conn.executescript(_SCHEMA)
        conn.execute("BEGIN IMMEDIATE")
        version = _capture_schema_version(conn)
        if version != 0:
            conn.commit()
            return
        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (_SCHEMA_VERSION_V11, now_ts()),
        )
        conn.execute(f"PRAGMA user_version = {_SCHEMA_VERSION_V11}")
        conn.commit()
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise


# ---------------------------------------------------------------------------
# Comment-signal extraction API (the SQLite write CHOKE-POINT, slice follow-up #1)
#
# All sa_comment_signals writes for sa_capture.db go through upsert_comment_signal
# so rule re-runs, the scheduler/job trigger, and tests share ONE path (instead of
# ---------------------------------------------------------------------------


def count_pending_signals(conn: sqlite3.Connection, rule_set_version: str) -> int:
    """Comments with NO signal at THIS rule_set_version (re-extractable on a bump)."""
    return int(conn.execute(
        "SELECT COUNT(*) FROM sa_article_comments c WHERE NOT EXISTS ("
        " SELECT 1 FROM sa_comment_signals s"
        " WHERE s.comment_row_id = c.id AND s.rule_set_version = ?)",
        (rule_set_version,)).fetchone()[0])


def fetch_pending_comments(conn: sqlite3.Connection, *, last_id: int, limit: int,
                           rule_set_version: str) -> list:
    """Keyset page (id > last_id) of comments pending at this rule_set_version.
    Returns rows of (id, article_id, comment_id, comment_text, upvotes)."""
    return conn.execute(
        "SELECT c.id, c.article_id, c.comment_id, c.comment_text, c.upvotes"
        " FROM sa_article_comments c WHERE c.id > ? AND NOT EXISTS ("
        " SELECT 1 FROM sa_comment_signals s"
        " WHERE s.comment_row_id = c.id AND s.rule_set_version = ?)"
        " ORDER BY c.id LIMIT ?",
        (last_id, rule_set_version, limit)).fetchall()


def upsert_comment_signal(conn: sqlite3.Connection, *, row_id: int, article_id: str,
                          comment_id: str, signals) -> None:
    """Write one comment's signal: scalar row + BOTH mention junctions.

    ⚠️ Runs inside the CALLER's transaction (caller wraps a batch in ``with conn:``)
    so the scalar upsert and the junction delete/reinsert commit together — a crash
    can never leave a half-updated comment (scalar without its mentions). Does NOT
    commit. ``keyword_buckets`` → JSON TEXT; TEXT[]→junction (ON CONFLICT DO UPDATE
    on the scalar does NOT cascade, so mentions are explicitly delete-then-reinsert).
    """
    conn.execute(
        "INSERT INTO sa_comment_signals"
        " (comment_row_id, article_id, comment_id, keyword_buckets, high_value_score,"
        "  needs_verification, rule_set_version, extracted_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(comment_row_id) DO UPDATE SET"
        "  article_id=excluded.article_id, comment_id=excluded.comment_id,"
        "  keyword_buckets=excluded.keyword_buckets, high_value_score=excluded.high_value_score,"
        "  needs_verification=excluded.needs_verification, rule_set_version=excluded.rule_set_version,"
        "  extracted_at=excluded.extracted_at",
        (row_id, article_id, comment_id, json.dumps(signals.keyword_buckets),
         float(signals.high_value_score), 1 if signals.needs_verification else 0,
         signals.rule_set_version, now_ts()))
    conn.execute("DELETE FROM sa_signal_ticker_mentions WHERE comment_row_id = ?", (row_id,))
    if signals.ticker_mentions:
        conn.executemany(
            "INSERT OR IGNORE INTO sa_signal_ticker_mentions (comment_row_id, ticker) VALUES (?, ?)",
            [(row_id, t) for t in signals.ticker_mentions])
    conn.execute("DELETE FROM sa_signal_candidate_mentions WHERE comment_row_id = ?", (row_id,))
    if signals.candidate_mentions:
        conn.executemany(
            "INSERT OR IGNORE INTO sa_signal_candidate_mentions (comment_row_id, ticker) VALUES (?, ?)",
            [(row_id, t) for t in signals.candidate_mentions])


def apply_comment_time_retention(conn: sqlite3.Connection, plan: dict, *,
                                 approved_manifest_sha256: str, cold_backup,
                                 cold_backup_sha256: str) -> dict:
    """Explicit approved maintenance, separate from normal connects/migrations."""
    from src.sa.comment_retention import _apply_comment_time_retention

    return _apply_comment_time_retention(
        conn, plan, approved_manifest_sha256=approved_manifest_sha256,
        cold_backup=cold_backup, cold_backup_sha256=cold_backup_sha256,
    )
