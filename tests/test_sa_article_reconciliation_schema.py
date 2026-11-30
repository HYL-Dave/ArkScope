from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

import src.sa_capture_store as scs
from tests.sa_schema_fixtures import connect_deployed


def _create_v2_with_provider_marked_symbol(
    path: Path,
    *,
    target_collision: bool = False,
) -> None:
    seeded = scs.connect(str(path))
    seeded.close()
    conn = sqlite3.connect(path)
    try:
        from tests.sa_schema_fixtures import drop_news_publication_columns
        drop_news_publication_columns(conn)
        for column in ("comment_backfill_pending", "comment_scan_attempted_at", "comment_scan_stop_reason", "comment_scan_policy", "body_capture_json",
                       "comment_repair_target_revision","comment_repair_target_count","comment_repair_attempted_at","comment_repair_result",
                       "structure_rebuilt_at", "structure_scan_id", "structure_target_revision", "structure_version"):
            conn.execute(f"ALTER TABLE sa_articles DROP COLUMN {column}")
        for column in ("root_comment_id", "root_relation_source", "root_observed_at", "root_scan_id",
                       "structure_version", "addressed_comment_id", "addressed_relation_source",
                       "last_seen_complete_scan_id", "not_seen_in_complete_scan"):
            conn.execute(f"ALTER TABLE sa_article_comments DROP COLUMN {column}")
        conn.execute("DELETE FROM schema_migrations WHERE version > 2")
        conn.execute(
            "INSERT OR REPLACE INTO schema_migrations(version, applied_at) "
            "VALUES (2, '2054-09-03T00:00:00+00:00')"
        )
        conn.execute("PRAGMA user_version = 2")
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='trigger' "
            "AND name LIKE '%reject_provider_marker%'"
        ).fetchall():
            conn.execute(f'DROP TRIGGER "{row[0]}"')
        conn.execute(
            "INSERT INTO sa_pick_lineages"
            "(lineage_id, symbol_key, picked_date, created_at) "
            "VALUES (79, 'QXAX*', '2050-11-15', '2054-07-19T00:00:00+00:00')"
        )
        conn.executemany(
            "INSERT INTO sa_alpha_picks "
            "(id, lineage_id, symbol, company, picked_date, closed_date, "
            "portfolio_status, is_stale, return_pct, raw_data) "
            "VALUES (?, 79, 'QXAX*', 'Ember Vale Systems', '2050-11-15', "
            "?, 'closed', 0, ?, ?)",
            [
                (
                    7901,
                    "2052-03-19",
                    968.59,
                    json.dumps({"cells": ["", "QXAX*", "11/15/2050"]}),
                ),
                (
                    7902,
                    "2052-10-30",
                    301.41,
                    json.dumps({"cells": ["", "QXAX*", "11/15/2050"]}),
                ),
            ],
        )
        conn.execute(
            "INSERT INTO sa_articles(article_id, url, title) "
            "VALUES ('qxax-exit', 'https://sa/qxax-exit', 'QXAX exit')"
        )
        conn.execute(
            "INSERT INTO sa_pick_article_links "
            "(link_id, lineage_id, article_id, role, event_anchor_date, "
            "link_source, evidence_codes, linked_at) "
            "VALUES (7903, 79, 'qxax-exit', 'exit', '2052-10-30', "
            "'user', '[]', '2054-07-19T00:00:00+00:00')"
        )
        if target_collision:
            conn.execute(
                "INSERT INTO sa_pick_lineages"
                "(lineage_id, symbol_key, picked_date, created_at) "
                "VALUES (80, 'QXAX', '2050-11-15', '2054-07-20T00:00:00+00:00')"
            )
        conn.commit()
    finally:
        conn.close()


def _schema_snapshot(conn: sqlite3.Connection) -> tuple:
    master = tuple(
        tuple(row)
        for row in conn.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master "
            "WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name"
        ).fetchall()
    )
    tables = {row[1] for row in master if row[0] == "table"}
    authority = []
    for table in (
        "schema_migrations",
        "sa_pick_lineages",
        "sa_alpha_picks",
        "sa_articles",
        "sa_pick_article_links",
        "sa_pick_article_decisions",
    ):
        if table in tables:
            rows = tuple(tuple(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY 1"))
            authority.append((table, rows))
    return (
        int(conn.execute("PRAGMA user_version").fetchone()[0]),
        master,
        tuple(authority),
    )


def _insert_lineage_and_article(conn: sqlite3.Connection) -> tuple[int, str]:
    conn.execute(
        "INSERT INTO sa_pick_lineages(symbol_key, picked_date, created_at) VALUES ('QXAE', '2054-07-15', ?)",
        (scs.now_ts(),),
    )
    lineage_id = int(conn.execute("SELECT lineage_id FROM sa_pick_lineages").fetchone()[0])
    article_id = "9500133"
    conn.execute(
        "INSERT INTO sa_articles(article_id, url, title) VALUES (?, ?, ?)",
        (article_id, "https://sa/9500133", "QXAE entry"),
    )
    return lineage_id, article_id


def test_current_schema_keeps_lineage_link_decision_and_provider_evidence_contract(tmp_path):
    conn = scs.connect(str(tmp_path / "fresh.db"))
    try:
        assert scs.SCHEMA_VERSION == 14
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert {"sa_pick_lineages", "sa_pick_article_links", "sa_pick_article_decisions"} <= tables

        pick_columns = {row[1]: row for row in conn.execute("PRAGMA table_info(sa_alpha_picks)")}
        assert pick_columns["lineage_id"][3] == 1
        article_columns = {row[1] for row in conn.execute("PRAGMA table_info(sa_articles)")}
        assert {
            "list_ticker",
            "list_ticker_observed_at",
            "detail_ticker",
            "detail_ticker_observed_at",
            "body_capture_json",
        } <= article_columns

        indexes = {
            row[0]: row[1]
            for row in conn.execute(
                "SELECT name, sql FROM sqlite_master WHERE type='index' AND sql IS NOT NULL"
            )
        }
        assert "WHERE role='entry' AND revoked_at IS NULL" in indexes["idx_sa_pick_links_active_entry"]
        assert "WHERE role='exit' AND revoked_at IS NULL" in indexes["idx_sa_pick_links_active_exit"]
        assert {
            "idx_sa_picks_lineage_status",
            "idx_sa_articles_list_ticker",
            "idx_sa_articles_detail_ticker",
            "idx_sa_pick_links_event",
            "idx_sa_pick_decisions_event",
        } <= indexes.keys()

        for table in ("sa_alpha_picks", "sa_pick_article_links", "sa_pick_article_decisions"):
            fks = list(conn.execute(f"PRAGMA foreign_key_list({table})"))
            assert fks
            assert all(row[6].upper() != "CASCADE" for row in fks)
        link_sql = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='sa_pick_article_links'"
        ).fetchone()[0]
        decision_sql = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='sa_pick_article_decisions'"
        ).fetchone()[0]
        assert "json_valid(evidence_codes)" in link_sql
        assert "'entry','exit','update'" in link_sql
        assert "decision = 'rejected'" in decision_sql
    finally:
        conn.close()


def test_v3_schema_rejects_provider_markers_in_persisted_symbol_identity(tmp_path):
    conn = scs.connect(str(tmp_path / "symbol-invariant.db"))
    try:
        with pytest.raises(sqlite3.IntegrityError, match="provider marker"):
            conn.execute(
                "INSERT INTO sa_pick_lineages(symbol_key, picked_date, created_at) "
                "VALUES ('QXAX*', '2050-11-15', ?)",
                (scs.now_ts(),),
            )

        conn.execute(
            "INSERT INTO sa_pick_lineages(symbol_key, picked_date, created_at) "
            "VALUES ('QXAX', '2050-11-15', ?)",
            (scs.now_ts(),),
        )
        lineage_id = conn.execute(
            "SELECT lineage_id FROM sa_pick_lineages WHERE symbol_key='QXAX'"
        ).fetchone()[0]
        with pytest.raises(sqlite3.IntegrityError, match="provider marker"):
            conn.execute(
                "INSERT INTO sa_alpha_picks "
                "(lineage_id, symbol, company, picked_date, portfolio_status) "
                "VALUES (?, 'QXAX*', 'Ember Vale Systems', '2050-11-15', 'closed')",
                (lineage_id,),
            )

        conn.execute(
            "INSERT INTO sa_alpha_picks "
            "(lineage_id, symbol, company, picked_date, portfolio_status) "
            "VALUES (?, 'QXAX', 'Ember Vale Systems', '2050-11-15', 'closed')",
            (lineage_id,),
        )
        with pytest.raises(sqlite3.IntegrityError, match="provider marker"):
            conn.execute(
                "UPDATE sa_pick_lineages SET symbol_key='QXAX*' WHERE lineage_id=?",
                (lineage_id,),
            )
        with pytest.raises(sqlite3.IntegrityError, match="provider marker"):
            conn.execute(
                "UPDATE sa_alpha_picks SET symbol='QXAX*' WHERE lineage_id=?",
                (lineage_id,),
            )
    finally:
        conn.close()


def test_v2_to_v3_migration_canonicalizes_identity_and_preserves_provider_literal(
    tmp_path,
):
    path = tmp_path / "provider-marker-v2.db"
    _create_v2_with_provider_marked_symbol(path)

    conn = connect_deployed(str(path))
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 13
        picks = conn.execute(
            "SELECT id, symbol, closed_date, return_pct, raw_data, lineage_id "
            "FROM sa_alpha_picks ORDER BY id"
        ).fetchall()
        assert [tuple(row[:4]) for row in picks] == [
            (7901, "QXAX", "2052-03-19", 968.59),
            (7902, "QXAX", "2052-10-30", 301.41),
        ]
        assert {row[5] for row in picks} == {79}
        assert all(json.loads(row[4])["cells"][1] == "QXAX*" for row in picks)
        assert tuple(
            conn.execute(
                "SELECT symbol_key, picked_date FROM sa_pick_lineages WHERE lineage_id=79"
            ).fetchone()
        ) == ("QXAX", "2050-11-15")
        assert conn.execute(
            "SELECT lineage_id FROM sa_pick_article_links WHERE link_id=7903"
        ).fetchone()[0] == 79
        assert conn.execute(
            "SELECT COUNT(*) FROM schema_migrations WHERE version=3"
        ).fetchone()[0] == 1
        with pytest.raises(sqlite3.IntegrityError, match="provider marker"):
            conn.execute(
                "UPDATE sa_alpha_picks SET symbol='QXAX*' WHERE id=7901"
            )
        with pytest.raises(sqlite3.IntegrityError, match="provider marker"):
            conn.execute(
                "UPDATE sa_pick_lineages SET symbol_key='QXAX*' WHERE lineage_id=79"
            )
    finally:
        conn.close()


def test_v2_to_v3_symbol_collision_fails_closed_without_partial_rewrite(tmp_path):
    path = tmp_path / "provider-marker-collision-v2.db"
    _create_v2_with_provider_marked_symbol(path, target_collision=True)
    before_conn = sqlite3.connect(path)
    before_conn.row_factory = sqlite3.Row
    before = _schema_snapshot(before_conn)
    before_conn.close()

    with pytest.raises(RuntimeError, match="Alpha Picks canonical symbol collision"):
        connect_deployed(str(path))

    after_conn = sqlite3.connect(path)
    after_conn.row_factory = sqlite3.Row
    try:
        assert _schema_snapshot(after_conn) == before
        assert after_conn.execute("PRAGMA user_version").fetchone()[0] == 2
    finally:
        after_conn.close()


def test_active_entry_and_exit_uniqueness_retains_revoked_history(tmp_path):
    conn = scs.connect(str(tmp_path / "fresh.db"))
    try:
        lineage_id, article_id = _insert_lineage_and_article(conn)
        values = (lineage_id, article_id, "entry", "2054-07-15", "auto", "[]", scs.now_ts())
        conn.execute(
            "INSERT INTO sa_pick_article_links "
            "(lineage_id, article_id, role, event_anchor_date, link_source, evidence_codes, linked_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            values,
        )
        conn.commit()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO sa_pick_article_links "
                "(lineage_id, article_id, role, event_anchor_date, link_source, evidence_codes, linked_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                values,
            )
        conn.rollback()
        first_id = int(conn.execute("SELECT link_id FROM sa_pick_article_links").fetchone()[0])
        conn.execute(
            "UPDATE sa_pick_article_links SET revoked_at=? WHERE link_id=?",
            (scs.now_ts(), first_id),
        )
        conn.commit()
        conn.execute(
            "INSERT INTO sa_pick_article_links "
            "(lineage_id, article_id, role, event_anchor_date, link_source, evidence_codes, "
            "supersedes_link_id, linked_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (*values[:6], first_id, values[6]),
        )
        conn.commit()
        assert conn.execute("SELECT COUNT(*) FROM sa_pick_article_links").fetchone()[0] == 2
    finally:
        conn.close()


def test_link_and_decision_foreign_keys_restrict_history_deletion(tmp_path):
    conn = scs.connect(str(tmp_path / "fresh.db"))
    try:
        lineage_id, article_id = _insert_lineage_and_article(conn)
        conn.execute(
            "INSERT INTO sa_pick_article_links "
            "(lineage_id, article_id, role, event_anchor_date, link_source, linked_at) "
            "VALUES (?, ?, 'entry', '2054-07-15', 'auto', ?)",
            (lineage_id, article_id, scs.now_ts()),
        )
        conn.execute(
            "INSERT INTO sa_pick_article_decisions "
            "(lineage_id, article_id, role, event_anchor_date, decision, reason_code, decided_at) "
            "VALUES (?, ?, 'entry', '2054-07-15', 'rejected', 'operator_rejected', ?)",
            (lineage_id, article_id, scs.now_ts()),
        )
        conn.commit()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM sa_articles WHERE article_id=?", (article_id,))
        conn.rollback()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM sa_pick_lineages WHERE lineage_id=?", (lineage_id,))
        conn.rollback()
    finally:
        conn.close()


def test_future_pick_rows_require_lineage(tmp_path):
    conn = scs.connect(str(tmp_path / "fresh.db"))
    try:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO sa_alpha_picks "
                "(lineage_id, symbol, company, picked_date, portfolio_status) "
                "VALUES (NULL, 'QXAE', 'Juniper Vale', '2054-07-15', 'current')"
            )
    finally:
        conn.close()
