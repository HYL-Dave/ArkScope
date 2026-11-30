"""Explicit, approved comment maintenance; never called by schema setup.

Manifests contain identifiers, proposed event fields and hashes, not captured
content. A cold backup and the locked current state both have to reproduce the
approved plan. Only the store owner's facade should invoke the write helper.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
import hashlib
import json
from pathlib import Path
import re
import sqlite3

from src.sa.comment_time import (
    EVENT_FIELDS, SOURCES, UNKNOWN_REASONS, aware_time, canonical_event, legacy_comment_time,
)


_ARTICLES = "sa_articles"
_COMMENTS = "sa_article_comments"
_DEPENDENCIES = {
    "signals": "sa_comment_signals",
    "ticker_mentions": "sa_signal_ticker_mentions",
    "candidate_mentions": "sa_signal_candidate_mentions",
}
_REFERENCES = ("sa_pick_lineages", "sa_alpha_picks", "sa_pick_article_links", "sa_pick_article_decisions")
_ORDER = {
    _ARTICLES: "id", _COMMENTS: "id", "sa_comment_signals": "comment_row_id",
    "sa_signal_ticker_mentions": "comment_row_id, ticker",
    "sa_signal_candidate_mentions": "comment_row_id, ticker",
    "sa_pick_lineages": "lineage_id", "sa_alpha_picks": "id",
    "sa_pick_article_links": "link_id", "sa_pick_article_decisions": "decision_id",
}
_IDENTITY_FIELDS = ("id", "article_id", "comment_id", "comment_date")
_RELATION_FIELDS = ("id", "article_id", "comment_id", "parent_comment_id", "root_comment_id",
                    "root_relation_source", "root_observed_at", "root_scan_id", "structure_version",
                    "addressed_comment_id", "addressed_relation_source", "last_seen_complete_scan_id",
                    "not_seen_in_complete_scan")
_ARCHIVE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z", re.ASCII)
_SHA256 = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)


def digest(plan: dict) -> str:
    """SHA-256 of canonical, ASCII-escaped JSON with no optional whitespace."""
    payload = json.dumps(plan, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    return hashlib.sha256(payload.encode("ascii")).hexdigest()


def _data_digest(value) -> str:
    # SQLite BLOBs are distinct from strings, even in nominally TEXT columns.
    def encode(item):
        if isinstance(item, bytes):
            return {"sqlite_blob_hex": item.hex()}
        raise TypeError("unsupported_sqlite_value")
    payload = json.dumps(value, default=encode, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=True, allow_nan=False)
    return hashlib.sha256(payload.encode("ascii")).hexdigest()


@contextmanager
def _read_transaction(conn):
    owned = not conn.in_transaction
    if owned:
        conn.execute("BEGIN")
    try:
        yield
    finally:
        if owned:
            conn.rollback()


def _columns(conn, table):
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def _event_shape_valid(source, instant):
    if source in SOURCES:
        parsed = aware_time(instant)
        return parsed is not None and canonical_event(parsed) == instant
    return source in UNKNOWN_REASONS and instant is None


def assert_event_cutover_ready(conn) -> None:
    """Read-only barrier, deliberately never reading legacy identity dates."""
    with _read_transaction(conn):
        columns = _columns(conn, _COMMENTS)
        if not columns:
            return
        if not set(EVENT_FIELDS).issubset(columns):
            if conn.execute("SELECT 1 FROM sa_article_comments LIMIT 1").fetchone() is not None:
                raise ValueError("sa_comment_time_conversion_required")
            return
        # Writers and maintenance validate shape; reads only detect unmigrated rows.
        if conn.execute(
            "SELECT 1 FROM sa_article_comments WHERE comment_event_at IS NULL "
            "AND comment_event_source IS NULL LIMIT 1"
        ).fetchone() is not None:
            raise ValueError("sa_comment_time_conversion_required")


def _assert_event_shapes_valid(conn):
    for instant, source in conn.execute(
        "SELECT comment_event_at, comment_event_source FROM sa_article_comments"
    ):
        if not _event_shape_valid(source, instant):
            raise ValueError("sa_comment_time_conversion_required")


def _snapshot(conn):
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version not in (10, 11):
        raise ValueError("sa_comment_retention_schema_unsupported")
    if version == 11:
        _require_v11(conn)
    snapshot = {}
    for table, order in _ORDER.items():
        cursor = conn.execute(f"SELECT * FROM {table} ORDER BY {order}")
        columns = [column[0] for column in cursor.description]
        rows = [dict(zip(columns, row)) for row in cursor]
        for row in rows:
            if table == _COMMENTS:
                for field in EVENT_FIELDS:
                    row.setdefault(field, None)
            elif table == _ARTICLES:
                row.setdefault("comment_archive_id", None)
        snapshot[table] = rows
    return snapshot


def _summary(snapshot, archive_ids):
    retained = [row for row in snapshot[_COMMENTS] if row["article_id"] not in archive_ids]
    retained_ids = {row["id"] for row in retained}
    tables = {table: {"count": len(rows), "sha256": _data_digest(rows)} for table, rows in snapshot.items()}
    references = {table: snapshot[table] for table in _REFERENCES}
    references["comment_relations"] = [{field: row[field] for field in _RELATION_FIELDS} for row in retained]
    for table in _DEPENDENCIES.values():
        references[table] = [row for row in snapshot[table] if row["comment_row_id"] in retained_ids]
    return {
        "tables": tables,
        "managed_sha256": digest(tables),
        "retained_identity_sha256": _data_digest([{field: row[field] for field in _IDENTITY_FIELDS} for row in retained]),
        "retained_reference_sha256": _data_digest(references),
        "article_preservation_sha256": _data_digest([
            {field: value for field, value in row.items() if field != "comment_archive_id"}
            for row in snapshot[_ARTICLES]
        ]),
    }


def _validate_selection(archive_article_ids, archive_id):
    if not isinstance(archive_id, str) or not _ARCHIVE_ID.fullmatch(archive_id):
        raise ValueError("sa_comment_retention_invalid_archive_id")
    if (type(archive_article_ids) is not list or
            any(type(value) is not str or not value for value in archive_article_ids) or
            len(set(archive_article_ids)) != len(archive_article_ids)):
        raise ValueError("sa_comment_retention_invalid_articles")
    return sorted(archive_article_ids)


def _build_plan(snapshot, archive_article_ids, archive_id):
    ids = _validate_selection(archive_article_ids, archive_id)
    selected = set(ids)
    articles = {row["article_id"]: row for row in snapshot[_ARTICLES]}
    if any(row["comment_archive_id"] == archive_id for row in articles.values()):
        raise ValueError("sa_comment_retention_archive_id_used")
    if not selected.issubset(articles):
        raise ValueError("sa_comment_retention_article_missing")
    if any(articles[article_id]["comment_archive_id"] is not None for article_id in ids):
        raise ValueError("sa_comment_retention_article_archived")

    removed_ids = {row["id"] for row in snapshot[_COMMENTS] if row["article_id"] in selected}
    removed = {"comments": len(removed_ids)}
    expected = {table: list(rows) for table, rows in snapshot.items()}
    for name, table in _DEPENDENCIES.items():
        expected[table] = [row for row in snapshot[table] if row["comment_row_id"] not in removed_ids]
        removed[name] = len(snapshot[table]) - len(expected[table])
    expected[_ARTICLES] = [row | {"comment_archive_id": archive_id} if row["article_id"] in selected else row
                           for row in snapshot[_ARTICLES]]
    expected[_COMMENTS] = []
    conversions = []
    for row in snapshot[_COMMENTS]:
        if row["id"] in removed_ids:
            continue
        source, instant = row["comment_event_source"], row["comment_event_at"]
        if source in (None, "unknown_missing") and instant is None:
            proposed = legacy_comment_time(row["comment_date"], row["fetched_at"]).fields()
            conversions.append({"id": row["id"], "comment_id": row["comment_id"],
                                "before_sha256": _data_digest(row), "proposed": proposed})
            row = row | proposed
        elif not _event_shape_valid(source, instant):
            raise ValueError("sa_comment_time_conversion_required")
        expected[_COMMENTS].append(row)

    archived = []
    for article_id in ids:
        comments = [row for row in snapshot[_COMMENTS] if row["article_id"] == article_id]
        comment_ids = {row["id"] for row in comments}
        counts, dependencies = {"comments": len(comments)}, {}
        for name, table in _DEPENDENCIES.items():
            rows = [row for row in snapshot[table] if row["comment_row_id"] in comment_ids]
            counts[name] = len(rows)
            dependencies[name] = {"count": len(rows), "sha256": _data_digest(rows)}
        archived.append({
            "id": articles[article_id]["id"], "article_id": article_id,
            "before_sha256": _data_digest(articles[article_id]), "counts": counts,
            "comments": [{"id": row["id"], "comment_id": row["comment_id"], "before_sha256": _data_digest(row)}
                         for row in comments], "dependencies": dependencies,
        })
    return {
        "version": 1, "archive_id": archive_id, "archive_article_ids": ids,
        "articles": archived, "removed": removed, "conversions": conversions,
        "before": _summary(snapshot, selected), "expected_after": _summary(expected, selected),
    }


def build_plan(conn, *, archive_article_ids: list[str], archive_id: str) -> dict:
    """Preview the exact supplied cohort and complementary retained conversion."""
    _validate_selection(archive_article_ids, archive_id)
    with _read_transaction(conn):
        return _build_plan(_snapshot(conn), archive_article_ids, archive_id)


def _check_integrity(conn):
    if ([row[0] for row in conn.execute("PRAGMA integrity_check")] != ["ok"] or
            conn.execute("PRAGMA foreign_key_check").fetchone() is not None):
        raise ValueError("sa_comment_retention_integrity_failed")


def _file_sha256(path):
    sha = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            sha.update(chunk)
    return sha.hexdigest()


def _cold_file(path):
    path = Path(path).resolve(strict=True)
    if not path.is_file():
        raise ValueError("sa_comment_retention_backup_required")
    # A file digest cannot stand for uncheckpointed WAL/journal contents.
    for suffix in ("-wal", "-journal"):
        sidecar = Path(str(path) + suffix)
        if sidecar.exists() and sidecar.stat().st_size:
            raise ValueError("sa_comment_retention_backup_not_cold")
    return path


def _check_cold_digest(path, expected):
    try:
        if _file_sha256(_cold_file(path)) != expected:
            raise ValueError("sa_comment_retention_backup_changed")
    except OSError as exc:
        raise ValueError("sa_comment_retention_backup_invalid") from exc


def _manifest_selection(plan):
    if type(plan) is not dict or plan.get("version") != 1:
        raise ValueError("sa_comment_retention_invalid_manifest")
    try:
        return _validate_selection(plan["archive_article_ids"], plan["archive_id"]), plan["archive_id"]
    except (KeyError, TypeError) as exc:
        raise ValueError("sa_comment_retention_invalid_manifest") from exc


def verify_cold_backup(path, plan) -> dict:
    """Verify a standalone v10/v11 cold backup, without migrating or restoring."""
    ids, archive_id = _manifest_selection(plan)
    try:
        path = _cold_file(path)
        before_sha = _file_sha256(path)
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
            conn.execute("PRAGMA query_only=ON")
            with _read_transaction(conn):
                _check_integrity(conn)
                expected = _build_plan(_snapshot(conn), ids, archive_id)
                if digest(expected) != digest(plan):
                    raise ValueError("sa_comment_retention_backup_manifest_mismatch")
        _cold_file(path)
        if _file_sha256(path) != before_sha:
            raise ValueError("sa_comment_retention_backup_changed")
        return {"sha256": before_sha, "before_managed_sha256": expected["before"]["managed_sha256"],
                **{"removed_" + key: value for key, value in expected["removed"].items()}}
    except (OSError, TypeError, sqlite3.DatabaseError) as exc:
        raise ValueError("sa_comment_retention_backup_invalid") from exc


def _require_v11(conn):
    if (conn.execute("PRAGMA user_version").fetchone()[0] != 11 or
            not set(EVENT_FIELDS).issubset(_columns(conn, _COMMENTS)) or
            "comment_archive_id" not in _columns(conn, _ARTICLES)):
        raise ValueError("sa_comment_retention_v11_required")


def _apply_comment_time_retention(conn, plan, *, approved_manifest_sha256, cold_backup,
                                  cold_backup_sha256):
    if conn.in_transaction:
        raise ValueError("sa_comment_retention_transaction_active")
    _require_v11(conn)
    if conn.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
        raise ValueError("sa_comment_retention_foreign_keys_required")
    ids, archive_id = _manifest_selection(plan)
    approved_digest = digest(plan)
    if approved_manifest_sha256 != approved_digest:
        raise ValueError("sa_comment_retention_approval_required")
    if not isinstance(cold_backup_sha256, str) or not _SHA256.fullmatch(cold_backup_sha256):
        raise ValueError("sa_comment_retention_backup_digest_required")
    try:
        path = _cold_file(cold_backup)
        for _, name, database in conn.execute("PRAGMA database_list"):
            if database and Path(database).samefile(path):
                raise ValueError("sa_comment_retention_backup_is_active_database")
    except (OSError, TypeError) as exc:
        raise ValueError("sa_comment_retention_backup_invalid") from exc
    verified = verify_cold_backup(path, plan)
    if verified["sha256"] != cold_backup_sha256:
        raise ValueError("sa_comment_retention_backup_digest_mismatch")

    conn.execute("BEGIN IMMEDIATE")
    try:
        _require_v11(conn)
        _check_cold_digest(path, cold_backup_sha256)
        current = _snapshot(conn)
        summary = _summary(current, set(ids))
        if summary == plan["expected_after"]:
            applied = False
        else:
            if summary != plan["before"]:
                raise ValueError("sa_comment_retention_stale_manifest")
            fresh = _build_plan(current, ids, archive_id)
            if digest(fresh) != approved_digest:
                raise ValueError("sa_comment_retention_stale_manifest")
            _check_integrity(conn)
            conn.executemany(
                "UPDATE sa_article_comments SET " + ",".join(field + "=?" for field in EVENT_FIELDS) + " WHERE id=?",
                [tuple(row["proposed"][field] for field in EVENT_FIELDS) + (row["id"],)
                 for row in fresh["conversions"]],
            )
            conn.executemany("DELETE FROM sa_article_comments WHERE article_id=?", [(value,) for value in ids])
            conn.executemany("UPDATE sa_articles SET comment_archive_id=? WHERE article_id=?",
                             [(archive_id, value) for value in ids])
            if _summary(_snapshot(conn), set(ids)) != fresh["expected_after"]:
                raise ValueError("sa_comment_retention_postcheck_failed")
            applied = True
        _assert_event_shapes_valid(conn)
        _check_integrity(conn)
        _check_cold_digest(path, cold_backup_sha256)
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return {"applied": applied, "manifest_sha256": approved_digest,
            "converted_comments": len(plan["conversions"]) if applied else 0,
            **{"removed_" + key: value if applied else 0 for key, value in plan["removed"].items()}}
