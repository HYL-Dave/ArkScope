"""Explicit v14 relationship conversion; ordinary connections never migrate."""

from datetime import datetime
import hashlib
import json
import sqlite3

from src.sa.article_link_conversion import plan_link_conversion


FOCUS_SLOTS = ("entry_main", "latest_analysis", "exit_main")
LINK_COLUMNS = ("link_id", "lineage_id", "article_id", "role", "event_anchor_date",
                "link_source", "evidence_codes", "supersedes_link_id", "linked_at",
                "revoked_at", "relationship_kind", "period_id")
LINK_DDL = """CREATE TABLE sa_pick_article_links (
    link_id INTEGER PRIMARY KEY,
    lineage_id INTEGER NOT NULL REFERENCES sa_pick_lineages(lineage_id) ON DELETE RESTRICT,
    article_id TEXT NOT NULL REFERENCES sa_articles(article_id) ON DELETE RESTRICT,
    role TEXT CHECK(role IN ('entry','exit','update')),
    event_anchor_date TEXT,
    link_source TEXT NOT NULL CHECK(link_source IN ('auto','user')),
    evidence_codes TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(evidence_codes) AND json_type(evidence_codes)='array'),
    supersedes_link_id INTEGER REFERENCES sa_pick_article_links(link_id) ON DELETE RESTRICT,
    linked_at TEXT NOT NULL, revoked_at TEXT,
    relationship_kind TEXT NOT NULL DEFAULT 'action' CHECK(relationship_kind IN ('action','analysis')),
    period_id TEXT REFERENCES sa_holding_periods(period_id) ON DELETE RESTRICT,
    CHECK((relationship_kind='analysis' AND role IS NULL AND event_anchor_date IS NULL AND period_id IS NOT NULL)
       OR (relationship_kind='action' AND role IS NOT NULL AND event_anchor_date IS NOT NULL AND length(event_anchor_date)>0))
)"""
FOCUS_DDL = """CREATE TABLE sa_article_focus_overrides (
    override_id TEXT PRIMARY KEY NOT NULL CHECK(length(override_id)=64 AND override_id NOT GLOB '*[^0-9a-f]*'),
    period_id TEXT NOT NULL REFERENCES sa_holding_periods(period_id) ON DELETE RESTRICT,
    slot TEXT NOT NULL CHECK(slot IN ('entry_main','latest_analysis','exit_main')),
    article_id TEXT REFERENCES sa_articles(article_id) ON DELETE RESTRICT,
    explicit_none INTEGER NOT NULL CHECK(explicit_none IN (0,1)),
    actor TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision>0), released_at TEXT,
    UNIQUE(period_id,slot),
    CHECK((explicit_none=1 AND article_id IS NULL) OR (explicit_none=0 AND article_id IS NOT NULL))
)"""
DDL = {
    "sa_pick_article_links": LINK_DDL,
    "idx_sa_pick_links_active_entry": "CREATE UNIQUE INDEX idx_sa_pick_links_active_entry ON sa_pick_article_links(lineage_id) WHERE role='entry' AND revoked_at IS NULL",
    "idx_sa_pick_links_active_exit": "CREATE UNIQUE INDEX idx_sa_pick_links_active_exit ON sa_pick_article_links(lineage_id,event_anchor_date) WHERE role='exit' AND revoked_at IS NULL",
    "idx_sa_pick_links_active_analysis": "CREATE UNIQUE INDEX idx_sa_pick_links_active_analysis ON sa_pick_article_links(lineage_id,period_id,article_id) WHERE role IS NULL AND revoked_at IS NULL",
    "idx_sa_pick_links_active_update": "CREATE UNIQUE INDEX idx_sa_pick_links_active_update ON sa_pick_article_links(lineage_id,article_id,event_anchor_date) WHERE role='update' AND revoked_at IS NULL",
    "idx_sa_pick_links_event": "CREATE INDEX idx_sa_pick_links_event ON sa_pick_article_links(lineage_id,role,event_anchor_date,revoked_at)",
    "sa_link_conversions": """CREATE TABLE sa_link_conversions (
        migration_id TEXT PRIMARY KEY NOT NULL, plan_sha256 TEXT NOT NULL UNIQUE,
        source_sha256 TEXT NOT NULL, converted_at TEXT NOT NULL, plan_json TEXT NOT NULL CHECK(json_valid(plan_json)))""",
    "sa_link_conversion_rows": """CREATE TABLE sa_link_conversion_rows (
        migration_id TEXT NOT NULL REFERENCES sa_link_conversions(migration_id) ON DELETE RESTRICT,
        link_id INTEGER NOT NULL REFERENCES sa_pick_article_links(link_id) ON DELETE RESTRICT,
        before_json TEXT NOT NULL CHECK(json_valid(before_json)), after_json TEXT NOT NULL CHECK(json_valid(after_json)),
        review_status TEXT NOT NULL CHECK(review_status IN ('converted_not_reviewed','pending_content_review','unchanged')),
        PRIMARY KEY(migration_id,link_id))""",
    "sa_link_content_reviews": """CREATE TABLE sa_link_content_reviews (
        link_id INTEGER NOT NULL REFERENCES sa_pick_article_links(link_id) ON DELETE RESTRICT,
        decision_id TEXT NOT NULL REFERENCES sa_article_review_decisions(decision_id) ON DELETE RESTRICT,
        reviewed_at TEXT NOT NULL, PRIMARY KEY(link_id,decision_id))""",
}
for _op in ("INSERT", "UPDATE"):
    _name = "sa_pick_links_contract_" + _op.lower()
    _retirement = "0" if _op == "INSERT" else (
        "OLD.revoked_at IS NULL AND NEW.revoked_at IS NOT NULL AND length(NEW.revoked_at)>0 AND " +
        " AND ".join(f"NEW.{c} IS OLD.{c}" for c in LINK_COLUMNS if c != "revoked_at"))
    DDL[_name] = f"""CREATE TRIGGER {_name} BEFORE {_op} ON sa_pick_article_links
        WHEN EXISTS (SELECT 1 FROM json_each(NEW.evidence_codes) WHERE value='update_thesis_update'
            OR (value IN ('update_addition','update_trim') AND NEW.role IS NOT 'update'))
        OR (NEW.period_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM sa_holding_period_members
            WHERE lineage_id=NEW.lineage_id AND period_id=NEW.period_id) AND NOT ({_retirement}))
        BEGIN SELECT RAISE(ABORT,'sa_link_contract_mismatch'); END"""


def focus_key(period_id, slot):
    if slot not in FOCUS_SLOTS:
        raise ValueError("relationship_focus_slot_required")
    return hashlib.sha256(json.dumps(["focus-slot-v1", period_id, slot], separators=(",", ":")).encode()).hexdigest()


def validate_link_schema(conn):
    actual = {name: " ".join(sql.replace('"sa_pick_article_links"', 'sa_pick_article_links').split())
              for name, table, sql in conn.execute(
                  "SELECT name,tbl_name,sql FROM sqlite_master WHERE sql IS NOT NULL")
              if name in DDL or table == "sa_pick_article_links" or name.startswith(("sa_link_conversion", "sa_link_content_"))}
    if actual != {name: " ".join(sql.split()) for name, sql in DDL.items()}:
        raise ValueError("sa_link_schema_incomplete_or_unknown")


def install_link_schema(conn, rows=()):
    """Transaction-internal rebuild; populated conversion uses apply below."""
    if not conn.in_transaction:
        raise ValueError("sa_link_transaction_required")
    if conn.execute("SELECT 1 FROM sa_article_focus_overrides LIMIT 1").fetchone():
        raise ValueError("link_conversion_existing_focus_authority")
    # Copy into a new table before dropping the old name, so external FK targets
    # keep their original name. The explicit migration disables FK enforcement
    # only across this rebuild and checks every FK before committing.
    conn.execute(LINK_DDL.replace("CREATE TABLE sa_pick_article_links", "CREATE TABLE sa_pick_article_links_new", 1))
    for row in rows:
        conn.execute("INSERT INTO sa_pick_article_links_new (" + ",".join(LINK_COLUMNS) + ") VALUES (" +
                     ",".join("?" for _ in LINK_COLUMNS) + ")", tuple(row.get(k) for k in LINK_COLUMNS))
    conn.execute("DROP TABLE sa_pick_article_links")
    conn.execute("ALTER TABLE sa_pick_article_links_new RENAME TO sa_pick_article_links")
    conn.execute("DROP TABLE sa_article_focus_overrides")
    conn.execute(FOCUS_DDL)
    for name, sql in DDL.items():
        if name != "sa_pick_article_links":
            conn.execute(sql)
    from src.sa.article_review_execution_state import install
    install(conn)


def apply_link_conversion(conn, plan, *, approved_plan_sha256, migration_id, at):
    """Apply one explicitly approved offline plan atomically; no implicit backup."""
    from src.sa.article_review_schema import install_review_schema, validate_review_schema
    if conn.in_transaction:
        raise ValueError("link_conversion_requires_idle_connection")
    if not migration_id or not isinstance(migration_id, str) or len(migration_id) > 64:
        raise ValueError("link_conversion_migration_id")
    if datetime.fromisoformat(at).utcoffset() is None:
        raise ValueError("link_conversion_timestamp")
    expected = dict(plan)
    claimed = expected.pop("plan_sha256", None)
    encoded = json.dumps(expected, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)
    if claimed != approved_plan_sha256 or hashlib.sha256(encoded.encode()).hexdigest() != claimed:
        raise ValueError("link_conversion_approval_mismatch")
    foreign_keys = conn.execute("PRAGMA foreign_keys").fetchone()[0]
    conn.execute("PRAGMA foreign_keys=OFF")
    try:
        conn.execute("BEGIN IMMEDIATE")
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version == 14:
            validate_link_schema(conn)
            row = conn.execute("SELECT plan_sha256 FROM sa_link_conversions WHERE migration_id=?", (migration_id,)).fetchone()
            if not row or row[0] != claimed:
                raise ValueError("link_conversion_already_converted")
            conn.commit()
            return dict(status="reused", migration_id=migration_id, plan_sha256=claimed)
        if version not in (12, 13):
            raise ValueError("link_conversion_source_version")
        current = plan_link_conversion(conn)
        if current != plan:
            raise ValueError("link_conversion_source_changed")
        if current["blockers"]:
            raise ValueError("link_conversion_blocked")
        validate_review_schema(conn, installed=version == 13)
        if version == 12:
            install_review_schema(conn, require_foreign_keys=False)
            conn.execute("INSERT INTO schema_migrations(version,applied_at) VALUES(13,?)", (at,))
        install_link_schema(conn, [r["after"] for r in current["rows"]])
        conn.execute("INSERT INTO sa_link_conversions VALUES(?,?,?,?,?)", (
            migration_id, claimed, plan["source_sha256"], at, json.dumps(plan, sort_keys=True)))
        for row in current["rows"]:
            conn.execute("INSERT INTO sa_link_conversion_rows VALUES(?,?,?,?,?)", (
                migration_id, row["link_id"], json.dumps(row["before"], sort_keys=True),
                json.dumps(row["after"], sort_keys=True), "converted_not_reviewed" if row["conversion"] else
                "pending_content_review" if row["before"]["link_source"] == "user" else "unchanged"))
        conn.execute("PRAGMA user_version=14")
        conn.execute("INSERT INTO schema_migrations(version,applied_at) VALUES(14,?)", (at,))
        validate_review_schema(conn, installed=True)
        if conn.execute("PRAGMA foreign_key_check").fetchall():
            raise ValueError("link_conversion_foreign_key_check")
        if [r[0] for r in conn.execute("PRAGMA integrity_check")] != ["ok"]:
            raise ValueError("link_conversion_integrity_check")
        conn.commit()
        return dict(status="converted", migration_id=migration_id, plan_sha256=claimed, links=len(current["rows"]))
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.execute(f"PRAGMA foreign_keys={foreign_keys}")
