"""Owner-only additive migration, transactional projection and event replay."""

from dataclasses import replace
from datetime import timedelta
import json
import sqlite3

import pytest

from src import sa_capture_store as store
from src.sa.holding_period_store import apply_period_transition, load_projection, replay_membership
from src.sa.holding_periods import plan_period_transition, semantic_membership
from tests.sa_holding_period_fixtures import AT, pick, pair, identity
from tests.sa_schema_fixtures import connect_deployed, migrate_legacy_to_v12


def seed_lineages(conn, rows):
    for row in rows:
        conn.execute("INSERT OR IGNORE INTO sa_pick_lineages VALUES (?,?,?,?)",
                     (row.lineage_id, row.symbol, row.picked_date, AT.isoformat()))
    conn.commit()


def plan(rows, previous=None, task="task-1", now=AT):
    return plan_period_transition(previous, pair(rows, pair_id=task, now=now), rows, identity(rows), now=now)


def test_v11_upgrade_preserves_all_existing_rows_and_fks(tmp_path):
    path = str(tmp_path / "v11.db")
    conn = sqlite3.connect(path)
    # _SCHEMA is the complete v11 base; v12 is additive owner DDL.
    conn.executescript(store._SCHEMA)
    conn.execute("PRAGMA user_version=11")
    conn.execute("INSERT INTO schema_migrations VALUES (11, ?)", (AT.isoformat(),))
    conn.execute("INSERT INTO sa_articles(article_id,url,title) VALUES ('a','https://sa/a','retained')")
    conn.execute("INSERT INTO sa_article_comments(article_id,comment_id,comment_text,comment_date) VALUES ('a','id','text','2054-01-01T00:00:00+00:00')")
    seed_lineages(conn, (pick(),))
    conn.execute("INSERT INTO sa_pick_article_links(lineage_id,article_id,role,link_source,evidence_codes,linked_at) "
                 "VALUES (70,'a','update','user','[]',?)", (AT.isoformat(),))
    conn.execute("INSERT INTO sa_alpha_picks(lineage_id,symbol,company,picked_date,portfolio_status) "
                 "VALUES (70,'QXAT','retained','2051-01-01','current')")
    conn.execute("INSERT INTO sa_refresh_meta(scope,snapshot_ts,row_count,ok) VALUES ('current',?,1,1)", (AT.isoformat(),))
    conn.commit()
    protected = {}
    for (table,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name!='schema_migrations'"):
        columns = [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')]
        query = 'SELECT ' + ','.join(f'"{column}"' for column in columns) + f' FROM "{table}" ORDER BY 1'
        protected[query] = conn.execute(query).fetchall()
    assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    conn.close()
    conn = connect_deployed(path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 13
    for query, before in protected.items():
        assert [tuple(r) for r in conn.execute(query)] == before
    assert conn.execute("SELECT COUNT(*) FROM sa_portfolio_period_state").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM sa_holding_link_maintenance").fetchone()[0] == 0
    assert [tuple(r) for r in conn.execute("PRAGMA integrity_check")] == [("ok",)]
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    upgraded = {r["name"]: r["sql"] for r in conn.execute("SELECT name,sql FROM sqlite_master WHERE sql IS NOT NULL")}
    conn.close()
    fresh = connect_deployed(str(tmp_path / "fresh.db"))
    assert {r["name"]: r["sql"] for r in fresh.execute("SELECT name,sql FROM sqlite_master WHERE sql IS NOT NULL")} == upgraded
    fresh.close()


def test_duplicate_updates_stop_migration_without_deleting_links(tmp_path):
    conn = sqlite3.connect(tmp_path / "duplicates.db")
    conn.executescript(store._SCHEMA)
    conn.execute("PRAGMA user_version=11")
    seed_lineages(conn, (pick(),))
    conn.execute("INSERT INTO sa_articles(article_id,url,title) VALUES ('a','https://sa/a','retained')")
    for _ in range(2):
        conn.execute("INSERT INTO sa_pick_article_links(lineage_id,article_id,role,link_source,evidence_codes,linked_at) VALUES (70,'a','update','auto','[]',?)", (AT.isoformat(),))
    conn.commit()
    with pytest.raises((ValueError, RuntimeError, sqlite3.IntegrityError)):
        migrate_legacy_to_v12(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 11
    assert conn.execute("SELECT count(*) FROM sa_pick_article_links").fetchone()[0] == 2
    assert conn.execute("SELECT count(*) FROM sqlite_master WHERE name='sa_holding_periods'").fetchone()[0] == 0
    conn.close()


def test_active_update_uniqueness_includes_null_anchor_but_allows_revoked(tmp_path):
    from tests.sa_schema_fixtures import connect_deployed
    conn = connect_deployed(str(tmp_path / "historical-v13.db"))
    seed_lineages(conn, (pick(),))
    conn.execute("INSERT INTO sa_articles(article_id,url,title) VALUES ('a','https://sa/a','retained')")
    sql = ("INSERT INTO sa_pick_article_links(lineage_id,article_id,role,link_source,evidence_codes,linked_at,event_anchor_date,revoked_at) "
           "VALUES (70,'a','update','auto','[]',?,?,?)")
    conn.execute(sql, (AT.isoformat(), None, None))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(sql, (AT.isoformat(), "", None))
    conn.execute(sql, (AT.isoformat(), None, AT.isoformat()))
    conn.execute(sql, (AT.isoformat(), "2054-10-15", None))
    assert conn.execute("SELECT count(*) FROM sa_pick_article_links").fetchone()[0] == 3
    conn.rollback()
    conn.close()


def test_one_baseline_noop_replay_and_change_event_membership(tmp_path):
    conn = store.connect(str(tmp_path / "sa.db"))
    rows = (pick(),)
    seed_lineages(conn, rows)
    first = plan(rows)
    with pytest.raises(ValueError, match="transaction_required"):
        apply_period_transition(conn, first, expected_revision=0)
    conn.execute("BEGIN IMMEDIATE")
    apply_period_transition(conn, first, expected_revision=0)
    conn.commit()
    baseline = conn.execute("SELECT baseline_json FROM sa_portfolio_period_state").fetchone()[0]
    before = load_projection(conn)
    repeated = plan(rows, before, "task-2", AT+timedelta(hours=1))
    conn.execute("BEGIN IMMEDIATE")
    apply_period_transition(conn, repeated, expected_revision=1)
    conn.commit()
    assert load_projection(conn).semantic_revision == 1
    assert conn.execute("SELECT count(*) FROM sa_holding_events").fetchone()[0] == 0
    sold = rows + (pick(status="closed", closed="2054-10-15", weight=None),)
    changed = plan(sold, load_projection(conn), "task-3", AT+timedelta(hours=2))
    conn.execute("BEGIN IMMEDIATE")
    result = apply_period_transition(conn, changed, expected_revision=1)
    conn.commit()
    assert result["semantic_revision"] == 2
    assert conn.execute("SELECT baseline_json FROM sa_portfolio_period_state").fetchone()[0] == baseline
    assert replay_membership(conn) == semantic_membership(load_projection(conn))
    conn.execute("BEGIN IMMEDIATE")
    replay = apply_period_transition(conn, changed, expected_revision=1)
    conn.commit()
    assert replay["replayed"] is True
    assert conn.execute("SELECT count(*) FROM sa_holding_events").fetchone()[0] == 1
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    conn.close()


def test_stale_revision_and_midwrite_failure_leave_no_partial_projection(tmp_path):
    conn = store.connect(str(tmp_path / "sa.db"))
    rows = (pick(),)
    seed_lineages(conn, rows+(pick(80, "OTHER"),))
    conn.execute("BEGIN IMMEDIATE")
    apply_period_transition(conn, plan(rows), expected_revision=0)
    conn.commit()
    before = load_projection(conn)
    changed = plan((pick(status="closed", closed="2054-10-15", weight=None), pick(80, "OTHER")), before, "task-2")
    tables = ("sa_portfolio_period_state", "sa_holding_periods", "sa_holding_period_members", "sa_holding_events")
    contents = {table:[tuple(r) for r in conn.execute(f"SELECT * FROM {table} ORDER BY 1")] for table in tables}
    conn.execute("BEGIN IMMEDIATE")
    with pytest.raises(ValueError, match="revision"):
        apply_period_transition(conn, changed, expected_revision=0)
    conn.rollback()
    conn.execute("CREATE TRIGGER fail_event BEFORE INSERT ON sa_holding_events BEGIN SELECT RAISE(ABORT,'injected'); END")
    conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    with pytest.raises(sqlite3.IntegrityError, match="injected"):
        apply_period_transition(conn, changed, expected_revision=1)
    assert load_projection(conn) == before
    assert {table:[tuple(r) for r in conn.execute(f"SELECT * FROM {table} ORDER BY 1")] for table in tables} == contents
    conn.commit()
    conn.close()
    reopened = store.connect(str(tmp_path / "sa.db"))
    assert load_projection(reopened) == before
    assert {table:[tuple(r) for r in reopened.execute(f"SELECT * FROM {table} ORDER BY 1")] for table in tables} == contents
    assert reopened.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert reopened.execute("PRAGMA foreign_key_check").fetchall() == []
    reopened.close()


def test_same_task_changed_proof_is_not_treated_as_replay(tmp_path):
    conn = store.connect(str(tmp_path / "sa.db"))
    rows = (pick(),)
    seed_lineages(conn, rows)
    original = plan(rows)
    conn.execute("BEGIN IMMEDIATE")
    apply_period_transition(conn, original, expected_revision=0)
    conn.commit()
    altered = plan(rows+(pick(status="closed", closed="2054-10-15", weight=None),), load_projection(conn))
    conn.execute("BEGIN IMMEDIATE")
    with pytest.raises(ValueError, match="replay_conflict"):
        apply_period_transition(conn, altered, expected_revision=1)
    conn.rollback()
    conn.close()


def test_uncertainty_persists_and_replays_without_false_holding_event(tmp_path):
    with store.connect(str(tmp_path / "sa.db")) as conn:
        initial = (pick(weight="50"), pick(80, "OTHER", weight="50"))
        seed_lineages(conn, initial+(pick(81, "NEW"),))
        conn.execute("BEGIN IMMEDIATE")
        apply_period_transition(conn, plan(initial), expected_revision=0)
        conn.commit()
        before = load_projection(conn)
        rows = (pick(80, "OTHER", weight="50"), pick(81, "NEW", weight="50"))
        changed = plan(rows, before, task="task-2", now=AT+timedelta(hours=1))
        assert changed.status == "admitted"
        conn.execute("BEGIN IMMEDIATE")
        result = apply_period_transition(conn, changed, expected_revision=1)
        conn.commit()
        projected = load_projection(conn)
        assert projected == changed.projection
        assert result["uncertainties"] == projected.uncertainties
        assert result["uncertainties"][0]["state"] == "exit_unresolved"
        assert projected.tranches["70"]["last_current_at"] == AT.isoformat()
        assert replay_membership(conn) == semantic_membership(projected)
        assert [r[0] for r in conn.execute("SELECT kind FROM sa_holding_events")] == ["entry"]
        conn.execute("BEGIN IMMEDIATE")
        replay = apply_period_transition(conn, changed, expected_revision=1)
        conn.commit()
        assert replay == {**result, "replayed":True}
        forged = replace(changed, projection=replace(projected, uncertainties=[]))
        conn.execute("BEGIN IMMEDIATE")
        with pytest.raises(ValueError, match="replay_conflict"):
            apply_period_transition(conn, forged, expected_revision=1)
        conn.rollback()
        complete = rows + (pick(status="closed", closed="2054-10-15", weight=None),)
        resolved = plan(complete, projected, task="task-3", now=AT+timedelta(days=1))
        conn.execute("BEGIN IMMEDIATE")
        result = apply_period_transition(conn, resolved, expected_revision=projected.semantic_revision)
        conn.commit()
        assert result["uncertainties"] == []
        assert replay_membership(conn) == semantic_membership(load_projection(conn))
        assert [r[0] for r in conn.execute("SELECT kind FROM sa_holding_events ORDER BY rowid")] == ["entry", "exit"]
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
