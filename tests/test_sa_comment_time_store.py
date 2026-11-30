"""Raw event evidence survives both identity passes without rewriting legacy IDs."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
import sqlite3

import pytest

from src import sa_capture_store as store
from src.sa.comment_time import EVENT_FIELDS
from src.sa_native_host import _normalize_comment_ids
from tests.test_sa_comment_backfill_backend import backend, seed, scan
from tests.sa_scope_fixtures import accepted_article_scope
from tests.test_sa_comment_time import evidence


def rows(backend):
    with store.connect(backend._sa_db, read_only=True) as conn:
        return [dict(row) for row in conn.execute("SELECT * FROM sa_article_comments ORDER BY id")]


def test_v11_migration_is_additive_and_does_not_convert_or_remove(backend):
    from tests.sa_schema_fixtures import drop_review_schema

    seed(backend)
    scan(backend, comments=[dict(comment_id="imported-nonformula", commenter="A", comment_text="text", comment_date="2026-08-25T09:38:04Z")])
    with store.connect(backend._sa_db) as conn:
        drop_review_schema(conn)
        conn.execute("DROP INDEX idx_sa_comments_event")
        for field in EVENT_FIELDS:
            conn.execute("ALTER TABLE sa_article_comments DROP COLUMN " + field)
        conn.execute("ALTER TABLE sa_articles DROP COLUMN comment_archive_id")
        conn.execute("DELETE FROM schema_migrations WHERE version=11")
        conn.execute("PRAGMA user_version=10")
        old = tuple(conn.execute("SELECT * FROM sa_article_comments").fetchone())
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
        new = conn.execute("SELECT * FROM sa_article_comments").fetchone()
        assert tuple(new)[:len(old)] == old
        assert all(new[field] is None for field in EVENT_FIELDS)
        assert conn.execute("SELECT comment_archive_id FROM sa_articles").fetchone()[0] is None
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


@pytest.mark.parametrize("date,raw", [
    ("2026-08-25T09:38:04", "Aug 25, 2026, 9:38 AM"),
    ("2026-08-25T21:38:04", "2026-08-25T09:38:04-04:00"),
    ("2026-10-12T09:38:04", "Yesterday, 9:38 AM"),
])
def test_event_replay_keeps_identity_dates_links_and_signals(backend, date, raw):
    seed(backend)
    incoming = [dict(comment_id="import-root", commenter="A", comment_text="root", comment_date=date),
                dict(comment_id="import-reply", parent_comment_id="import-root", commenter="B", comment_text="reply", comment_date=date)]
    scan(backend, comments=_normalize_comment_ids("a", incoming))
    before = rows(backend)
    with store.connect(backend._sa_db) as conn:
        conn.execute("UPDATE sa_article_comments SET root_comment_id='import-root', root_relation_source='dom', addressed_comment_id='import-root' WHERE comment_id='import-reply'")
        conn.execute("INSERT INTO sa_comment_signals(comment_row_id,article_id,comment_id,rule_set_version,extracted_at) VALUES (?,'a','import-reply','test','2026-10-13T00:00:00Z')", (before[1]["id"],))
    enriched = [row | {"comment_time": evidence(raw)} for row in incoming]
    for _ in range(2):
        scan(backend, comments=_normalize_comment_ids("a", enriched))
    after = rows(backend)
    for old, new in zip(before, after):
        assert tuple(new[k] for k in ("id", "comment_id", "comment_date", "parent_comment_id")) == tuple(old[k] for k in ("id", "comment_id", "comment_date", "parent_comment_id"))
        assert new["comment_event_at"]
        assert new["comment_event_raw"] == raw
    assert after[1]["root_comment_id"] == after[1]["addressed_comment_id"] == "import-root"
    with store.connect(backend._sa_db) as conn:
        assert conn.execute("SELECT count(*) FROM sa_comment_signals").fetchone()[0] == 1
    scan(backend, comments=_normalize_comment_ids("a", incoming))
    assert [r["comment_event_at"] for r in rows(backend)] == [r["comment_event_at"] for r in after]


def test_unique_legacy_match_moves_raw_evidence_not_legacy_identity(backend):
    seed(backend)
    old = dict(comment_id="nonformula-import", commenter="A", comment_text="identical", comment_date="2026-08-25T09:38:00+00:00")
    scan(backend, comments=[old])
    new = old | {"comment_id": "syn_1", "comment_time": evidence("Aug 25, 2026, 9:38 AM")}
    scan(backend, comments=_normalize_comment_ids("a", [new]))
    saved = rows(backend)
    assert len(saved) == 1
    assert saved[0]["comment_id"] == "nonformula-import"
    assert saved[0]["comment_event_at"] == "2026-08-25T13:38:00.000000+00:00"


@pytest.mark.parametrize("native_first", [True, False])
def test_invalid_time_keeps_content_but_cannot_spoof_native_event(backend, native_first):
    seed(backend)
    bad = dict(comment_id="bad", commenter="A", comment_text="retained", comment_date="2026-08-25T09:38:00Z",
               comment_time=evidence("Aug 25, 2026, 9:38 AM") | {"source": "native_created_on_v1"},
               _event_time={"comment_event_at": "2026-08-25T13:38:00Z", "comment_event_source": "native_created_on_v1"})
    scan(backend, comments=_normalize_comment_ids("a", [bad]) if native_first else [bad])
    saved = rows(backend)[0]
    assert saved["comment_text"] == "retained"
    assert saved["comment_event_at"] is None
    assert saved["comment_event_source"] == "unknown_invalid"


def test_native_and_backend_dedupe_merge_event_evidence(backend):
    seed(backend)
    base = dict(commenter="A", comment_text="one", comment_date="2026-08-25T09:38:00Z")
    normalized = _normalize_comment_ids("a", [base | {"comment_id": "syn_1"}, base | {"comment_id": "syn_2", "comment_time": evidence("Aug 25, 2026, 9:38 AM")}])
    scan(backend, comments=normalized)
    assert len(rows(backend)) == 1
    assert rows(backend)[0]["comment_event_at"] == "2026-08-25T13:38:00.000000+00:00"


def test_ambiguous_signature_cannot_attach_time_to_an_arbitrary_legacy_row(backend):
    seed(backend)
    with store.connect(backend._sa_db) as conn:
        for cid in ("old-one", "old-two"):
            conn.execute("INSERT INTO sa_article_comments(article_id,comment_id,commenter,comment_text,comment_date) VALUES ('a',?,'A','same','2026-08-25T09:38:00+00:00')", (cid,))
    scan(backend, comments=[dict(comment_id="different", commenter="A", comment_text="same",
                                comment_date="2026-08-25T09:38:00+00:00", comment_time=evidence("Aug 25, 2026, 9:38 AM"))])
    assert all(row["comment_event_at"] is None for row in rows(backend))
    assert rows(backend)[0]["comment_event_source"] == "unknown_binding"


@pytest.mark.parametrize("reverse", [False, True])
def test_native_collapse_does_not_transfer_evidence_between_retained_ids(backend, reverse):
    seed(backend)
    base = dict(commenter="A", comment_text="identical", comment_date="2026-08-25T09:38:00+00:00")
    with store.connect(backend._sa_db) as conn:
        for cid in ("kept-A", "kept-B"):
            conn.execute("INSERT INTO sa_article_comments(article_id,comment_id,commenter,comment_text,comment_date) VALUES ('a',?,'A','identical',?)", (cid, base["comment_date"]))
    before = [(row["id"], row["comment_id"], row["comment_date"]) for row in rows(backend)]
    incoming = [base | {"comment_id": "kept-A"}, base | {"comment_id": "kept-B", "comment_time": evidence("Aug 25, 2026, 9:38 AM")}]
    scan(backend, comments=_normalize_comment_ids("a", list(reversed(incoming)) if reverse else incoming))
    after = rows(backend)
    assert [(row["id"], row["comment_id"], row["comment_date"]) for row in after] == before
    assert all(row["comment_event_at"] is None for row in after)


def test_padded_offset_conflict_survives_storage_and_weaker_replay(backend):
    seed(backend)
    row = dict(comment_id="retained", commenter="A", comment_text="same", comment_date="2026-08-25T09:38:00Z")
    for raw in ("2026-08-25T09:38:00-04:00", " 2026-08-25T10:38:00-04:00 ", "Aug 25, 2026, 9:38 AM"):
        scan(backend, comments=_normalize_comment_ids("a", [row | {"comment_time": evidence(raw)}]))
    assert rows(backend)[0]["comment_event_at"] is None
    assert rows(backend)[0]["comment_event_source"] == "unknown_conflict"


@pytest.mark.parametrize("reverse", [False, True])
def test_compatible_offset_precision_is_upgraded_in_storage(backend, reverse):
    seed(backend)
    row = dict(comment_id="retained", commenter="A", comment_text="same", comment_date="2026-08-25T09:38:00Z")
    raw_values = ["2026-08-25T09:38-04:00", "2026-08-25T09:38:42.123456-04:00"]
    for raw in reversed(raw_values) if reverse else raw_values:
        scan(backend, comments=_normalize_comment_ids("a", [row | {"comment_time": evidence(raw)}]))
    assert rows(backend)[0]["comment_event_at"] == "2026-08-25T13:38:42.123456+00:00"
    assert rows(backend)[0]["comment_event_source"] == "dom_offset_v1"
