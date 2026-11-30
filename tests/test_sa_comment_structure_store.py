"""Versioned, non-destructive structural observations in isolated SA stores."""

from concurrent.futures import ThreadPoolExecutor
import sqlite3

import pytest

from src import sa_capture_store as store
from src.sa.article_reader import read_article
from src.sa_native_host import _normalize_comment_ids
from tests.sa_scope_fixtures import accepted_article_scope
from tests.test_sa_comment_backfill_backend import backend, seed, recent_policy
from tests.test_sa_comment_repair_store import request
from tests.test_sa_comment_thread_structure import captured, evidence, observed_thread


ARTICLE_FIELDS = ("structure_rebuilt_at", "structure_scan_id", "structure_target_revision", "structure_version")
COMMENT_FIELDS = ("root_comment_id", "root_relation_source", "root_observed_at", "root_scan_id",
                  "structure_version", "addressed_comment_id", "addressed_relation_source",
                  "last_seen_complete_scan_id", "not_seen_in_complete_scan")


def state(backend, aid="9500129"):
    with store.connect(backend._sa_db, read_only=True) as conn:
        article = dict(conn.execute("SELECT * FROM sa_articles WHERE article_id=?", (aid,)).fetchone())
        comments = {r["comment_id"]: dict(r) for r in conn.execute(
            "SELECT * FROM sa_article_comments WHERE article_id=?", (aid,))}
    return article, comments


def save(backend, comments, *, aid="9500129", reason="stable_bottom", revision=1, scope="history"):
    return backend.update_article_comments(aid, comments, provider_comments_count=3,
        comment_scan_mode="backfill", comment_scan_stop_reason=reason,
        comment_scan_stable_bottom_rounds=5 if reason == "stable_bottom" else 0,
        comment_target_revision=revision,
        comment_scan_policy=recent_policy(scope=scope, window_days=None if scope == "history" else 30,
                                         cutoff_at=None if scope == "history" else "2026-08-25T12:00:00Z",
                                         deferred_historical_controls=0))


def setup_article(backend):
    seed(backend, "9500129", count=3)
    assert request(backend, "9500129", 3) == 1
    save(backend, [{"comment_id":"retained", "comment_text":"Retained content", "commenter":"retained"}], reason="timeout")


def test_terminal_scan_preserves_ids_text_signals_and_marks_absence_without_deletion(backend):
    setup_article(backend)
    _, before = state(backend)
    with store.connect(backend._sa_db) as conn:
        conn.execute("INSERT INTO sa_comment_signals(comment_row_id,article_id,comment_id,rule_set_version,extracted_at) "
                     "VALUES (?,'9500129','retained','fixture','2026-10-11T00:00:00Z')", (before["retained"]["id"],))
        conn.execute("INSERT INTO sa_signal_ticker_mentions VALUES (?, 'AAPL')", (before["retained"]["id"],))
        signal_before = tuple(conn.execute("SELECT * FROM sa_comment_signals").fetchone())
    result = save(backend, [evidence("root", "root"), evidence("reply", "root", addressed="root")])
    assert result["prepared_comments"] == 2
    article, comments = state(backend)
    assert article.get("structure_rebuilt_at")
    assert article["structure_version"] == 1 and article["structure_target_revision"] == 1
    assert set(comments) == {"root", "reply", "retained"}
    assert comments["retained"]["id"] == before["retained"]["id"]
    assert comments["retained"]["comment_text"] == "Retained content"
    assert comments["retained"]["not_seen_in_complete_scan"] == article["structure_scan_id"]
    for cid in ("root", "reply"):
        assert comments[cid]["root_comment_id"] == "root"
        assert comments[cid]["root_relation_source"] == "dom"
        assert comments[cid]["root_scan_id"] == article["structure_scan_id"]
        assert comments[cid]["last_seen_complete_scan_id"] == article["structure_scan_id"]
        assert comments[cid]["not_seen_in_complete_scan"] is None
    assert comments["reply"]["addressed_comment_id"] == "root"
    with store.connect(backend._sa_db, read_only=True) as conn:
        assert tuple(conn.execute("SELECT * FROM sa_comment_signals").fetchone()) == signal_before
        assert tuple(conn.execute("SELECT * FROM sa_signal_ticker_mentions").fetchone()) == (before["retained"]["id"], "AAPL")


@pytest.mark.parametrize("kind", ["timeout", "recent", "stale_revision", "missing_revision", "unknown_root", "skipped_row", "controls_unresolved"])
def test_partial_or_unverified_capture_cannot_complete_structure_or_mark_absent(backend, kind):
    setup_article(backend)
    comments = [evidence("root", "root"), evidence("reply", "root")]
    if kind == "unknown_root":
        comments[1]["root_comment_id"] = "missing"
    if kind == "skipped_row":
        comments[0]["structure_snapshot_complete"] = False
    if kind == "stale_revision":
        assert request(backend, "9500129", 4) == 2
    result = save(backend, comments, reason=kind if kind in {"timeout", "controls_unresolved"} else "stable_bottom",
                  revision=None if kind == "missing_revision" else 1,
                  scope="recent" if kind == "recent" else "history")
    assert result["prepared_comments"] == (0 if kind == "controls_unresolved" else 2)
    article, saved = state(backend)
    assert article.get("structure_rebuilt_at") is None
    assert article.get("structure_scan_id") is None
    assert all(c.get("not_seen_in_complete_scan") is None for c in saved.values())
    if kind not in {"controls_unresolved", "stale_revision"}:
        assert saved["root"].get("root_comment_id") == "root"


def test_reappearance_clears_absence_even_in_partial_scan(backend):
    setup_article(backend)
    save(backend, [evidence("root", "root")])
    before, comments = state(backend)
    assert comments["retained"].get("not_seen_in_complete_scan")
    save(backend, [{"comment_id":"retained", "comment_text":"Retained content", "commenter":"retained"}], reason="timeout")
    after, comments = state(backend)
    assert comments["retained"]["not_seen_in_complete_scan"] is None
    assert after["structure_scan_id"] == before["structure_scan_id"]


def test_real_js_native_store_and_both_readers_keep_dom_root_separate(backend):
    setup_article(backend)
    raw = captured(observed_thread())
    normalized = _normalize_comment_ids("9500129", raw)
    save(backend, normalized)
    article, stored = state(backend)
    root_id, first_id, second_id, last_id = [c["comment_id"] for c in normalized]
    assert stored[second_id].get("root_comment_id") == root_id
    assert stored[second_id]["addressed_comment_id"] == first_id
    assert stored[last_id]["root_comment_id"] == root_id
    direct = backend.get_sa_article_with_comments("9500129")
    comment = next(c for c in direct["comments"] if c["comment_id"] == second_id)
    assert comment["root_comment_id"] == root_id and comment["root_relation_source"] == "dom"
    detail = read_article(backend._sa_db, "9500129", comment_id=second_id)
    assert detail["status"] == "ok"
    assert detail["comments"][0]["root_comment_id"] == root_id
    assert detail["comments"][0]["addressed_comment_id"] == first_id
    assert article["structure_rebuilt_at"]
    assert "structure_rebuilt_at" not in detail
    assert "parent_comment_id_is_inferred_not_dom_structure" in detail["limitations"]


def test_unknown_partial_observation_preserves_verified_root(backend):
    setup_article(backend)
    save(backend, [evidence("root", "root"), evidence("reply", "root")])
    before, rows = state(backend)
    save(backend, [evidence("reply", "missing")], reason="timeout")
    after, updated = state(backend)
    assert after["structure_scan_id"] == before["structure_scan_id"]
    for field in ("root_comment_id", "root_relation_source", "root_scan_id", "root_observed_at"):
        assert updated["reply"][field] == rows["reply"][field]


def test_old_revision_cannot_replace_a_verified_root_observation(backend):
    setup_article(backend)
    save(backend, [evidence("root", "root"), evidence("reply", "root")])
    assert request(backend, "9500129", 4) == 2
    before, rows = state(backend)
    save(backend, [evidence("root", "root"), evidence("reply", "reply")], revision=1)
    after, updated = state(backend)
    assert after["structure_scan_id"] == before["structure_scan_id"]
    assert after["structure_target_revision"] == 1
    assert after["comment_repair_target_revision"] == 2 and after["comment_backfill_pending"]
    assert updated["reply"]["root_comment_id"] == rows["reply"]["root_comment_id"] == "root"
    assert updated["reply"]["root_scan_id"] == rows["reply"]["root_scan_id"]


def test_failure_after_structure_update_rolls_back_comments_and_markers(backend, monkeypatch):
    from src.sa import comment_structure
    setup_article(backend)
    before = state(backend)
    original = comment_structure.record_thread_scan

    def fail_after(*args, **kwargs):
        original(*args, **kwargs)
        raise ValueError("injected_after_structure_update")

    monkeypatch.setattr(comment_structure, "record_thread_scan", fail_after)
    with pytest.raises(ValueError, match="injected_after_structure_update"):
        save(backend, [evidence("root", "root"), evidence("reply", "root")])
    assert state(backend) == before


def test_structure_only_change_invalidates_reader_continuation(backend):
    setup_article(backend)
    save(backend, [evidence("root", "root"), evidence("reply", "root")])
    first = read_article(backend._sa_db, "9500129", comment_limit=1)
    with store.connect(backend._sa_db) as conn:
        conn.execute("UPDATE sa_article_comments SET addressed_comment_id='root', "
                     "addressed_relation_source='mention_inferred' WHERE comment_id='reply'")
    next_page = read_article(backend._sa_db, "9500129", comment_offset=1, snapshot_id=first["snapshot_id"])
    assert next_page["error_code"] == "sa_article_snapshot_changed"


def test_pre_migration_structure_is_unknown_and_event_readers_require_conversion(backend):
    from src.sa.comment_structure import comment_columns_sql
    from src.tools.retained_read_results import RetainedReadFailure
    from tests.sa_schema_fixtures import drop_news_publication_columns
    setup_article(backend)
    with store.connect(backend._sa_db) as conn:
        drop_news_publication_columns(conn)
        for table, fields in (("sa_articles", ARTICLE_FIELDS), ("sa_article_comments", COMMENT_FIELDS)):
            for field in fields:
                conn.execute(f"ALTER TABLE {table} DROP COLUMN {field}")
        conn.execute("DELETE FROM schema_migrations WHERE version=9")
        conn.execute("PRAGMA user_version=8")
    detail = read_article(backend._sa_db, "9500129")
    assert detail["status"] == "unavailable"
    assert detail["error_code"] == "sa_comment_time_conversion_required"
    with pytest.raises(RetainedReadFailure, match="sa_comment_time_conversion_required"):
        backend.get_sa_article_with_comments("9500129")
    with sqlite3.connect(backend._sa_db) as conn:
        conn.row_factory = sqlite3.Row
        projection = comment_columns_sql(conn)
        row = conn.execute(f"SELECT {projection} FROM sa_article_comments").fetchone()
        assert row["root_comment_id"] is None
        assert row["root_relation_source"] == "unknown"
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 8


def test_v8_migration_is_preserving_idempotent_and_serialized(backend):
    from tests.sa_schema_fixtures import drop_news_publication_columns
    setup_article(backend)
    assert store.SCHEMA_VERSION == 14
    with store.connect(backend._sa_db) as conn:
        drop_news_publication_columns(conn)
        for table, columns in (("sa_articles", ARTICLE_FIELDS), ("sa_article_comments", COMMENT_FIELDS)):
            for column in columns:
                conn.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
        conn.execute("DELETE FROM schema_migrations WHERE version=9")
        conn.execute("PRAGMA user_version=8")
        preserved = {}
        for (table,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE '%fts%' AND name != 'schema_migrations'"):
            fields = [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')]
            preserved[table] = (fields, conn.execute(f'SELECT * FROM "{table}" ORDER BY rowid').fetchall())

    def migrate(_):
        from tests.sa_schema_fixtures import migrate_legacy_to_v12
        with sqlite3.connect(backend._sa_db, timeout=30) as conn:
            migrate_legacy_to_v12(conn)
            return conn.execute("PRAGMA user_version").fetchone()[0]
    with ThreadPoolExecutor(max_workers=3) as pool:
        assert list(pool.map(migrate, range(3))) == [12] * 3
    from tests.sa_schema_fixtures import connect_deployed
    with connect_deployed(backend._sa_db) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 13
    with store.connect(backend._sa_db, read_only=True) as conn:
        for table, (fields, rows) in preserved.items():
            selected = ",".join('"' + f + '"' for f in fields)
            assert conn.execute(f'SELECT {selected} FROM "{table}" ORDER BY rowid').fetchall() == rows
        assert conn.execute("SELECT COUNT(*) FROM schema_migrations WHERE version=9").fetchone()[0] == 1
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
    article, rows = state(backend)
    assert article["structure_rebuilt_at"] is None
    assert rows["retained"]["root_relation_source"] == "unknown"


def test_v8_migration_midway_failure_rolls_back_all_schema_and_data(backend):
    from tests.sa_schema_fixtures import drop_thread_structure_columns
    setup_article(backend)
    with store.connect(backend._sa_db) as conn:
        drop_thread_structure_columns(conn)
        conn.execute("DELETE FROM schema_migrations WHERE version=9")
        conn.execute("PRAGMA user_version=8")
        before = list(conn.iterdump())

    class FailingConnection(sqlite3.Connection):
        def execute(self, sql, *args, **kwargs):
            if sql == "ALTER TABLE sa_article_comments ADD COLUMN root_observed_at TEXT":
                raise sqlite3.OperationalError("injected_migration_failure")
            return super().execute(sql, *args, **kwargs)

    with sqlite3.connect(backend._sa_db, factory=FailingConnection) as conn:
        with pytest.raises(sqlite3.OperationalError, match="injected_migration_failure"):
            store._migrate_v8_to_v9(conn)
        assert not conn.in_transaction
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 8
        assert list(conn.iterdump()) == before
