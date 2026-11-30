"""Historical SA schema fixtures, independent of newer owner migrations."""

import sqlite3


def migrate_legacy_to_v12(conn):
    """Explicit private old-chain exercise, not an ordinary runtime connect."""
    from src import sa_capture_store as store

    conn.execute("PRAGMA foreign_keys=ON")
    store._ensure_schema_through_v10(conn)
    store._migrate_v10_to_v11(conn)
    store._migrate_v11_to_v12(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 12


def connect_deployed(db_path):
    """Historical v13 owner, independent of the current deployment boundary."""
    from src import sa_capture_store as store
    from tests.sa_article_review_fixtures import deploy_v13
    from src.sa.article_review_schema import validate_review_schema

    conn = sqlite3.connect(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            conn.executescript(store._SCHEMA)
            conn.execute("PRAGMA user_version=11")
            version = 11
        if version < 12:
            migrate_legacy_to_v12(conn)
            version = 12
        if version == 12:
            deploy_v13(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 13
        validate_review_schema(conn, installed=True)
        return conn
    except BaseException:
        conn.close()
        raise


def connect_v12(db_path):
    """Fixed historical owner adapter, never current connect or a head relabel."""
    from src import sa_capture_store as store
    conn = sqlite3.connect(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version == 0:
        conn.executescript(store._SCHEMA)
        conn.execute("PRAGMA user_version=11")
    elif version not in (11, 12):
        conn.close()
        raise ValueError("historical fixture requires v11 or v12")
    store._migrate_v11_to_v12(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 12
    assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name LIKE 'sa_article_review_%'").fetchall()
    return conn


def drop_review_schema(conn):
    """Remove later owner DDL before constructing an explicitly historical fixture."""
    for name in ("transport_cleanup", "execution_children", "execution_commands",
                 "execution_deltas", "execution_heads", "refs", "receipts", "checkpoints", "suppressions"):
        conn.execute(f"DROP TABLE IF EXISTS sa_article_review_{name}")
    for table in ("sa_article_focus_overrides", "sa_article_background_relations", "sa_article_link_provenance"):
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    for name in ("decisions", "dossiers", "units", "batches", "objects", "identity"):
        conn.execute(f"DROP TABLE IF EXISTS sa_article_review_{name}")
    for table in ("sa_link_content_reviews", "sa_link_conversion_rows", "sa_link_conversions"):
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    if "relationship_kind" in {r[1] for r in conn.execute("PRAGMA table_info(sa_pick_article_links)")}:
        from src import sa_capture_store as store
        from contextlib import closing
        # Construct a true historical table, not a version-number relabel.
        with closing(sqlite3.connect(":memory:")) as reference:
            reference.executescript(store._SCHEMA)
            ddl = reference.execute("SELECT sql FROM sqlite_master WHERE name='sa_pick_article_links'").fetchone()[0]
            indexes = reference.execute("SELECT sql FROM sqlite_master WHERE tbl_name='sa_pick_article_links' AND type='index' AND sql IS NOT NULL").fetchall()
            columns = [r[1] for r in reference.execute("PRAGMA table_info(sa_pick_article_links)")]
        assert not conn.execute("SELECT 1 FROM sa_pick_article_links WHERE role IS NULL").fetchone()
        names = ",".join(columns)
        data = conn.execute(f"SELECT {names} FROM sa_pick_article_links").fetchall()
        conn.execute("DROP TABLE sa_pick_article_links")
        conn.execute(ddl)
        conn.executemany(f"INSERT INTO sa_pick_article_links ({names}) VALUES ({','.join('?' for _ in columns)})", data)
        for (sql,) in indexes:
            conn.execute(sql)
    conn.execute("DELETE FROM schema_migrations WHERE version>=13")

LEGACY_MARKET_NEWS_SCHEMA = """
CREATE TABLE sa_market_news (
    id INTEGER PRIMARY KEY, news_id TEXT NOT NULL UNIQUE, url TEXT NOT NULL,
    title TEXT NOT NULL, published_at TEXT, published_text TEXT, category TEXT,
    summary TEXT, comments_count INTEGER DEFAULT 0, raw_data TEXT,
    body_markdown TEXT, detail_fetched_at TEXT, fetched_at TEXT, updated_at TEXT
);
"""


def drop_news_publication_columns(conn):
    drop_comment_event_columns(conn)
    for field in ("published_date", "published_precision", "published_source", "published_timezone",
                  "published_observed_at", "published_window_start", "published_window_end"):
        conn.execute(f"ALTER TABLE sa_market_news DROP COLUMN {field}")


def drop_comment_event_columns(conn):
    drop_review_schema(conn)
    conn.execute("DROP INDEX IF EXISTS idx_sa_comments_event")
    for table, fields in (
        ("sa_articles", ("comment_archive_id",)),
        ("sa_article_comments", ("comment_event_at", "comment_event_source", "comment_event_raw",
                                  "comment_event_observed_at", "comment_event_browser_timezone")),
    ):
        columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        for field in fields:
            if field in columns:
                conn.execute(f"ALTER TABLE {table} DROP COLUMN {field}")


def drop_thread_structure_columns(conn):
    drop_news_publication_columns(conn)
    for table, fields in (
        ("sa_articles", ("structure_rebuilt_at", "structure_scan_id", "structure_target_revision", "structure_version")),
        ("sa_article_comments", ("root_comment_id", "root_relation_source", "root_observed_at", "root_scan_id",
                                 "structure_version", "addressed_comment_id", "addressed_relation_source",
                                 "last_seen_complete_scan_id", "not_seen_in_complete_scan")),
    ):
        for field in fields:
            conn.execute(f"ALTER TABLE {table} DROP COLUMN {field}")
