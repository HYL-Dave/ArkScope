"""Explicit offline v13 payload-capacity upgrade; no startup or live migration."""

import sqlite3

from src.sa import article_review_schema as schema


_TABLES = ("sa_article_review_decisions", "sa_article_review_receipts")


def _legacy_ddl():
    expected = dict(schema._DDL)
    for table, fields, previous in (
        (_TABLES[0], ("output_json",), 2 * 1048576),
        (_TABLES[1], ("before_json", "after_json"), 16 * 1048576),
    ):
        for field in fields:
            current = schema.RESULT_RECORD_BYTES if field == "output_json" else schema.RECEIPT_RECORD_BYTES
            expected[table] = expected[table].replace(
                schema._json_column(field, max_bytes=current),
                schema._json_column(field, max_bytes=previous), 1)
    return expected


def _normalized(values):
    return {name: " ".join(sql.split()) for name, sql in values.items()}


def upgrade_payload_capacity(conn: sqlite3.Connection) -> bool:
    """Upgrade only the known old v13 shape inside the owner's offline transaction.

    Back up and quiesce the database first. The caller must disable foreign keys
    before BEGIN IMMEDIATE, call this function, commit, then re-enable them. This
    function never commits, changes identity, or grants execution authority.
    Unknown schema variants require their own reviewed migration.
    """
    if not conn.in_transaction:
        raise ValueError("sa_review_transaction_required")
    if conn.execute("PRAGMA foreign_keys").fetchone()[0] != 0:
        raise ValueError("sa_review_payload_offline_connection_required")
    if conn.execute("PRAGMA user_version").fetchone()[0] != 13:
        raise ValueError("sa_review_schema_requires_v13")
    actual = _normalized(schema._owner_objects(conn))
    if actual == _normalized(schema._DDL):
        return False
    if actual != _normalized(_legacy_ddl()):
        raise ValueError("sa_review_schema_incomplete_or_unknown")
    if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise ValueError("sa_review_payload_foreign_key_violation")
    conn.execute("SAVEPOINT review_payload_capacity")
    try:
        # Temporary copies preserve rowids and exact stored JSON while allowing
        # the authoritative CREATE statements to retain their canonical shape.
        for table in _TABLES:
            temporary = "payload_backup_" + table
            columns = [row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')]
            names = ",".join('"' + name + '"' for name in columns)
            conn.execute(f'CREATE TEMP TABLE "{temporary}" AS '
                         f'SELECT rowid AS saved_rowid,{names} FROM "{table}"')
            conn.execute(f'DROP TABLE "{table}"')
            conn.execute(schema._DDL[table])
            conn.execute(f'INSERT INTO "{table}"(rowid,{names}) '
                         f'SELECT saved_rowid,{names} FROM "{temporary}"')
            conn.execute(f'DROP TABLE temp."{temporary}"')
        conn.execute(schema._DDL["idx_sa_article_review_decision_key"])
        schema.validate_review_schema(conn, installed=True)
        if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise ValueError("sa_review_payload_foreign_key_violation")
    except BaseException:
        conn.execute("ROLLBACK TO review_payload_capacity")
        conn.execute("RELEASE review_payload_capacity")
        raise
    conn.execute("RELEASE review_payload_capacity")
    return True
