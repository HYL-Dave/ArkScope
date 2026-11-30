"""Only result-bearing SQL envelopes gain headroom; old DDL fails closed."""

from contextlib import closing
import json
import sqlite3

import pytest

from src.sa import article_review_schema as schema
from tests.test_sa_article_review_schema import (
    AT, PROFILE, SOURCE, SHA, approval, gates, seed_decision, snapshot, upgraded,
)


LIMIT = 1048576


def payload(size):
    return json.dumps({"value": "x" * (size - 12)}, separators=(",", ":"))


@pytest.mark.parametrize("field,multiplier", [("output_json", 200), ("before_json", 200), ("after_json", 200)])
def test_result_bearing_sql_envelopes_keep_separate_finite_bounds(tmp_path, field, multiplier):
    conn, _ = upgraded(tmp_path)
    with closing(conn):
        seed_decision(conn)
        table = "sa_article_review_decisions"
        if field != "output_json":
            table = "sa_article_review_receipts"
            schema.bind_review_identity(conn, profile_id=PROFILE, source_store_id=SOURCE, approval=approval())
            conn.execute("INSERT INTO sa_article_review_receipts(receipt_id,profile_id,source_store_id,"
                "manifest_sha256,batch_id,unit_id,stock_link_ids_json,background_relation_ids_json,"
                "before_json,after_json,focus_json,approval_json,created_at) "
                "VALUES ('receipt',?,?,?,'batch-1','unit-1','{}','{}','{}','{}','{}','{}',?)",
                (PROFILE, SOURCE, SHA, AT))
        value = payload(multiplier * LIMIT)
        assert len(value.encode()) == multiplier * LIMIT
        conn.execute(f"UPDATE {table} SET {field}=?", (value,))
        assert conn.execute(f"SELECT {field} FROM {table}").fetchone()[0] == value
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(f"UPDATE {table} SET {field}=?", (payload(multiplier * LIMIT + 1),))
        gates(conn)


def test_authorization_json_keeps_its_original_bound(tmp_path):
    conn, _ = upgraded(tmp_path)
    with closing(conn):
        seed_decision(conn)
        conn.execute("UPDATE sa_article_review_batches SET authorization_json=?", (payload(LIMIT),))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE sa_article_review_batches SET authorization_json=?", (payload(LIMIT + 1),))
        gates(conn)


def test_old_v13_result_envelope_shape_is_not_silently_repaired(tmp_path, monkeypatch):
    current = dict(schema._DDL)
    legacy = {name: text.replace("<=209715200", "<=1048576")
              for name, text in current.items()}
    assert legacy != current
    with monkeypatch.context() as previous:
        previous.setattr(schema, "_DDL", legacy)
        conn, _ = upgraded(tmp_path)
    with closing(conn):
        before = snapshot(conn)
        with pytest.raises(ValueError, match="sa_review_schema"):
            schema.validate_review_schema(conn, installed=True)
        assert snapshot(conn) == before
