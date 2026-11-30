"""Explicit offline capacity migration; never touches a deployed database."""

from contextlib import closing
import importlib
import sqlite3

import pytest

from src.sa import article_review_schema as schema
from tests.test_sa_article_review_schema import (
    AT, PROFILE, SHA, SOURCE, approval, gates, seed_decision, snapshot, upgraded,
)


def migration():
    return importlib.import_module("src.sa.article_review_payload_migration")


def old_store(tmp_path, monkeypatch):
    legacy = dict(schema._DDL)
    for table, limit in (("sa_article_review_decisions", 2), ("sa_article_review_receipts", 16)):
        legacy[table] = legacy[table].replace("<=209715200", "<=" + str(limit * 1048576))
    with monkeypatch.context() as previous:
        previous.setattr(schema, "_DDL", legacy)
        conn, _ = upgraded(tmp_path)
        seed_decision(conn)
        seed_decision(conn, "model-2")
        schema.bind_review_identity(conn, profile_id=PROFILE, source_store_id=SOURCE, approval=approval())
        conn.execute("INSERT INTO sa_article_review_receipts(receipt_id,profile_id,source_store_id,"
            "manifest_sha256,batch_id,unit_id,stock_link_ids_json,background_relation_ids_json,"
            "before_json,after_json,focus_json,approval_json,created_at) "
            "VALUES ('receipt',?,?,?,'batch-1','unit-1','{}','{}',?,?,'{}','{}',?)",
            (PROFILE, SOURCE, SHA, '{"before":"retained history"}', '{"after":"retained result"}', AT))
    conn.execute("UPDATE sa_article_review_decisions SET supersedes_decision_id='model-1' "
                 "WHERE decision_id='model-2'")
    conn.commit()
    return conn


def begin(conn):
    conn.execute("PRAGMA foreign_keys=OFF")
    conn.execute("BEGIN IMMEDIATE")


def test_explicit_migration_preserves_history_and_supports_larger_output(tmp_path, monkeypatch):
    with closing(old_store(tmp_path, monkeypatch)) as conn:
        before = snapshot(conn)[1]
        rowids = list(conn.execute("SELECT rowid,* FROM sa_article_review_decisions ORDER BY rowid"))
        with pytest.raises(ValueError, match="sa_review_schema"):
            schema.validate_review_schema(conn, installed=True)
        begin(conn)
        assert migration().upgrade_payload_capacity(conn)
        assert conn.in_transaction
        schema.validate_review_schema(conn, installed=True)
        assert snapshot(conn)[1] == before
        assert list(conn.execute("SELECT rowid,* FROM sa_article_review_decisions ORDER BY rowid")) == rowids
        assert not migration().upgrade_payload_capacity(conn)
        conn.commit()
        conn.execute("PRAGMA foreign_keys=ON")
        gates(conn)
        value = '{"payload":"' + "x" * (3 * 1048576) + '"}'
        conn.execute("UPDATE sa_article_review_decisions SET output_json=?", (value,))
        conn.rollback()


@pytest.mark.parametrize("state", ["no_transaction", "foreign_keys_on", "wrong_version", "unknown_schema", "broken_fk"])
def test_migration_rejects_unreviewed_state_without_changes(tmp_path, monkeypatch, state):
    with closing(old_store(tmp_path, monkeypatch)) as conn:
        if state == "foreign_keys_on":
            conn.execute("BEGIN IMMEDIATE")
        elif state != "no_transaction":
            begin(conn)
        if state == "wrong_version":
            conn.execute("PRAGMA user_version=12")
        if state == "unknown_schema":
            conn.execute("CREATE INDEX extra_decision_index ON sa_article_review_decisions(origin)")
        if state == "broken_fk":
            conn.execute("UPDATE sa_article_review_decisions SET supersedes_decision_id='missing'")
        before = snapshot(conn)
        with pytest.raises(ValueError, match="sa_review_"):
            migration().upgrade_payload_capacity(conn)
        assert snapshot(conn) == before


def test_migration_error_rolls_back_to_legacy_shape(tmp_path, monkeypatch):
    with closing(old_store(tmp_path, monkeypatch)) as conn:
        begin(conn)
        before = snapshot(conn)
        module = migration()
        original = schema.validate_review_schema
        monkeypatch.setattr(schema, "validate_review_schema", lambda *a, **kw:
                            (_ for _ in ()).throw(ValueError("injected_postcheck")))
        with pytest.raises(ValueError, match="injected_postcheck"):
            module.upgrade_payload_capacity(conn)
        assert conn.in_transaction and snapshot(conn) == before
        monkeypatch.setattr(schema, "validate_review_schema", original)
        assert module.upgrade_payload_capacity(conn)
        conn.rollback()
        with pytest.raises(ValueError, match="sa_review_schema"):
            schema.validate_review_schema(conn, installed=True)
