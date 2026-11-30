"""Additive capture-owner v13 DDL. Installation grants no model-write authority."""

from datetime import datetime
import json
import sqlite3
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from src.llm_payload_limits import MODEL_RECORD_BYTES


_KEY = Annotated[str, StringConstraints(strict=True, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")]
_DIGEST = Annotated[str, StringConstraints(strict=True, pattern=r"^[0-9a-f]{64}$")]
_JSON_LIMIT = 1048576
RESULT_RECORD_BYTES = MODEL_RECORD_BYTES
RECEIPT_RECORD_BYTES = MODEL_RECORD_BYTES


class BindingApproval(BaseModel):
    """Trusted owner input, not a substitute for the caller's approval verification."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False)
    schema_version: Literal[1]
    operation: Literal["bind_review_identity"]
    profile_id: str
    source_store_id: str
    target_instance_id: str
    source_schema_version: Literal[12, 13, 14]
    manifest_sha256: _DIGEST
    checkpoint_id: _KEY
    actor: _KEY
    approved_at: str
    migration_approved: Annotated[bool, Field(strict=True)]
    binding_approved: Annotated[bool, Field(strict=True)]

    @field_validator("schema_version", "source_schema_version", mode="before")
    @classmethod
    def integer_version(cls, value):
        if type(value) is not int:
            raise ValueError("sa_review_binding_version")
        return value

    @field_validator("profile_id", "source_store_id", "target_instance_id")
    @classmethod
    def canonical_uuid(cls, value):
        parsed = UUID(value)
        if not parsed.int or str(parsed) != value:
            raise ValueError("sa_review_binding_uuid")
        return value

    @field_validator("approved_at")
    @classmethod
    def aware_timestamp(cls, value):
        if datetime.fromisoformat(value).utcoffset() is None:
            raise ValueError("sa_review_binding_timestamp")
        return value


def _key(name, *, nullable=False):
    return (f"{name} TEXT " + ("" if nullable else "NOT NULL ") +
            f"CHECK({name} IS NULL OR (length({name}) BETWEEN 1 AND 64 "
            f"AND {name} NOT GLOB '*[^A-Za-z0-9_-]*' AND {name} GLOB '[A-Za-z0-9]*'))")


def _digest(name, *, nullable=False):
    return (f"{name} TEXT " + ("" if nullable else "NOT NULL ") +
            f"CHECK({name} IS NULL OR (length({name})=64 AND {name} NOT GLOB '*[^0-9a-f]*'))")


def _json_column(name, kind="object", *, nullable=False, max_bytes=_JSON_LIMIT):
    return (f"{name} TEXT " + ("" if nullable else "NOT NULL ") +
            f"CHECK({name} IS NULL OR (length(CAST({name} AS BLOB))<={max_bytes} "
            f"AND json_valid({name}) AND json_type({name})='{kind}'))")


_TARGET = """
    level TEXT NOT NULL CHECK(level IN ('stock','sector','portfolio','market')),
    target_key TEXT NOT NULL CHECK(length(target_key) BETWEEN 1 AND 64
        AND target_key NOT GLOB '*[^A-Za-z0-9_ .-]*' AND target_key GLOB '[A-Za-z0-9]*'),
    identity_id TEXT CHECK(identity_id IS NULL OR (length(identity_id) BETWEEN 1 AND 64
        AND identity_id GLOB '[A-Z]*' AND identity_id NOT GLOB '*[^A-Z0-9 .-]*')),
    period_id TEXT REFERENCES sa_holding_periods(period_id) ON DELETE RESTRICT,
"""
_TARGET_CHECK = """
    CHECK((level='stock' AND identity_id IS NOT NULL) OR
          (level!='stock' AND identity_id IS NULL AND period_id IS NULL
           AND target_key NOT GLOB '*[^A-Za-z0-9_-]*'))
"""

_TABLES = {
    "sa_article_review_identity": f"""
        singleton INTEGER PRIMARY KEY CHECK(singleton=1),
        profile_id TEXT NOT NULL, source_store_id TEXT NOT NULL,
        target_instance_id TEXT NOT NULL, {_json_column('approval_json')}, bound_at TEXT NOT NULL,
        UNIQUE(profile_id,source_store_id)
    """,
    "sa_article_review_batches": f"""
        {_key('batch_id')} PRIMARY KEY, {_key('request_id')} UNIQUE,
        schema_version INTEGER NOT NULL DEFAULT 1 CHECK(schema_version=1),
        {_json_column('authorization_json')}, {_digest('manifest_sha256')},
        state TEXT NOT NULL CHECK(state IN ('prepared','running','completed','failed','cancelled','expired')),
        created_at TEXT NOT NULL, completed_at TEXT, expires_at TEXT
    """,
    "sa_article_review_units": f"""
        {_key('batch_id')} REFERENCES sa_article_review_batches(batch_id) ON DELETE RESTRICT,
        {_key('unit_id')}, {_digest('input_sha256')},
        stage TEXT NOT NULL CHECK(stage IN ('dossier','comparison','apply')),
        state TEXT NOT NULL CHECK(state IN ('queued','preparing','running','validated','applied','reused',
            'needs-evidence','conflict','failed','interrupted')),
        cancellation_requested INTEGER NOT NULL DEFAULT 0 CHECK(cancellation_requested IN (0,1)),
        {_key('dispatch_id', nullable=True)} UNIQUE, {_digest('result_sha256', nullable=True)},
        {_json_column('outcome_json', nullable=True)}, PRIMARY KEY(batch_id,unit_id)
    """,
    "sa_article_review_dossiers": f"""
        {_digest('cache_key')} PRIMARY KEY,
        article_id TEXT NOT NULL REFERENCES sa_articles(article_id) ON DELETE RESTRICT,
        {_digest('source_version_sha256')}, {_digest('output_sha256')},
        {_json_column('provenance_json')}, {_json_column('usage_json')}, last_authorized_use TEXT NOT NULL
    """,
    "sa_article_review_decisions": f"""
        {_key('decision_id')} PRIMARY KEY, {_key('batch_id')}, {_key('unit_id')}, {_key('decision_key')},
        schema_version INTEGER NOT NULL CHECK(schema_version=1),
        origin TEXT NOT NULL CHECK(origin IN ('model','human')),
        {_json_column('output_json', max_bytes=RESULT_RECORD_BYTES)}, {_digest('output_sha256')}, {_digest('logical_action_sha256')},
        human_accepted_at TEXT, supersedes_decision_id TEXT REFERENCES sa_article_review_decisions(decision_id) ON DELETE RESTRICT,
        created_at TEXT NOT NULL, revoked_at TEXT,
        FOREIGN KEY(batch_id,unit_id) REFERENCES sa_article_review_units(batch_id,unit_id) ON DELETE RESTRICT,
        CHECK(supersedes_decision_id IS NULL OR supersedes_decision_id!=decision_id)
    """,
    "sa_article_link_provenance": """
        link_id INTEGER PRIMARY KEY REFERENCES sa_pick_article_links(link_id) ON DELETE RESTRICT,
        model_decision_id TEXT NOT NULL REFERENCES sa_article_review_decisions(decision_id) ON DELETE RESTRICT,
        human_decision_id TEXT REFERENCES sa_article_review_decisions(decision_id) ON DELETE RESTRICT
    """,
    "sa_article_background_relations": f"""
        {_key('relation_id')} PRIMARY KEY,
        article_id TEXT NOT NULL REFERENCES sa_articles(article_id) ON DELETE RESTRICT,
        {_TARGET}
        tier TEXT NOT NULL CHECK(tier IN ('background','incidental')),
        reason TEXT NOT NULL CHECK(length(reason) BETWEEN 1 AND 16384),
        {_json_column('keypoints', 'array')}, {_json_column('paragraph_refs', 'array')},
        {_json_column('image_version_refs', 'array')},
        model_decision_id TEXT NOT NULL REFERENCES sa_article_review_decisions(decision_id) ON DELETE RESTRICT,
        {_digest('source_version_sha256')},
        human_decision_id TEXT REFERENCES sa_article_review_decisions(decision_id) ON DELETE RESTRICT,
        supersedes_relation_id TEXT REFERENCES sa_article_background_relations(relation_id) ON DELETE RESTRICT,
        created_at TEXT NOT NULL, revoked_at TEXT, {_TARGET_CHECK},
        CHECK(supersedes_relation_id IS NULL OR supersedes_relation_id!=relation_id)
    """,
    "sa_article_review_suppressions": f"""
        {_key('suppression_id')} PRIMARY KEY,
        {_key('scope')},
        article_id TEXT NOT NULL REFERENCES sa_articles(article_id) ON DELETE RESTRICT,
        {_TARGET}
        {_key('kind')},
        role TEXT CHECK(role IN ('entry','exit','update')), {_key('subtype', nullable=True)},
        {_key('event_id', nullable=True)}, {_digest('source_version_sha256')},
        blocks_stock_promotion INTEGER NOT NULL CHECK(blocks_stock_promotion IN (0,1)),
        {_key('actor')}, decision_id TEXT NOT NULL REFERENCES sa_article_review_decisions(decision_id) ON DELETE RESTRICT,
        released_at TEXT, {_TARGET_CHECK}, CHECK(blocks_stock_promotion=0 OR level='stock')
    """,
    "sa_article_focus_overrides": f"""
        period_id TEXT NOT NULL PRIMARY KEY REFERENCES sa_holding_periods(period_id) ON DELETE RESTRICT,
        article_id TEXT REFERENCES sa_articles(article_id) ON DELETE RESTRICT,
        explicit_none INTEGER NOT NULL CHECK(explicit_none IN (0,1)),
        {_key('actor')}, revision INTEGER NOT NULL CHECK(revision>0), released_at TEXT,
        CHECK((explicit_none=1 AND article_id IS NULL) OR (explicit_none=0 AND article_id IS NOT NULL))
    """,
    "sa_article_review_receipts": f"""
        {_key('receipt_id')} PRIMARY KEY, profile_id TEXT NOT NULL, source_store_id TEXT NOT NULL,
        {_digest('manifest_sha256')}, {_key('batch_id')}, {_key('unit_id')},
        {_json_column('stock_link_ids_json')}, {_json_column('background_relation_ids_json')},
        {_json_column('before_json', max_bytes=RECEIPT_RECORD_BYTES)},
        {_json_column('after_json', max_bytes=RECEIPT_RECORD_BYTES)}, {_json_column('focus_json')},
        {_json_column('approval_json')}, created_at TEXT NOT NULL,
        FOREIGN KEY(profile_id,source_store_id) REFERENCES sa_article_review_identity(profile_id,source_store_id) ON DELETE RESTRICT,
        FOREIGN KEY(batch_id,unit_id) REFERENCES sa_article_review_units(batch_id,unit_id) ON DELETE RESTRICT,
        UNIQUE(profile_id,source_store_id,manifest_sha256,unit_id)
    """,
    "sa_article_review_objects": f"""
        {_digest('digest')} PRIMARY KEY,
        relative_path TEXT NOT NULL UNIQUE CHECK(length(relative_path) BETWEEN 1 AND 240
            AND relative_path NOT GLOB '*[^A-Za-z0-9_./-]*' AND substr(relative_path,1,1)!='/'
            AND instr(relative_path,'..')=0 AND instr(relative_path,'//')=0),
        kind TEXT NOT NULL CHECK(kind IN ('body','image','input','output','manifest','checkpoint','dossier')),
        size INTEGER NOT NULL CHECK(size>=0),
        state TEXT NOT NULL CHECK(state IN ('retained','sealed','expired','missing')),
        expires_at TEXT
    """,
    "sa_article_review_refs": f"""
        owner_type TEXT NOT NULL CHECK(owner_type IN ('batch','unit','dossier','decision','receipt','checkpoint')),
        {_key('owner_id')}, digest TEXT NOT NULL REFERENCES sa_article_review_objects(digest) ON DELETE RESTRICT,
        PRIMARY KEY(owner_type,owner_id,digest)
    """,
    "sa_article_review_checkpoints": f"""
        {_key('checkpoint_id')} PRIMARY KEY, profile_id TEXT NOT NULL, source_store_id TEXT NOT NULL,
        {_digest('manifest_sha256')}, {_json_column('state_json')}, sealed_at TEXT NOT NULL,
        FOREIGN KEY(profile_id,source_store_id) REFERENCES sa_article_review_identity(profile_id,source_store_id) ON DELETE RESTRICT
    """,
}

_DDL = {name: f"CREATE TABLE {name} ({columns})" for name, columns in _TABLES.items()}
_DDL.update({
    "idx_sa_article_background_active": """CREATE UNIQUE INDEX idx_sa_article_background_active
        ON sa_article_background_relations(article_id,level,target_key,COALESCE(identity_id,''),COALESCE(period_id,''))
        WHERE revoked_at IS NULL""",
    "idx_sa_article_review_decision_key": """CREATE INDEX idx_sa_article_review_decision_key
        ON sa_article_review_decisions(batch_id,unit_id,decision_key)""",
    "idx_sa_article_review_suppression_target": """CREATE INDEX idx_sa_article_review_suppression_target
        ON sa_article_review_suppressions(article_id,level,target_key,source_version_sha256) WHERE released_at IS NULL""",
})

# These triggers constrain only the new research tables; they grant no legacy writer authority.
_RETIREMENT_COLUMNS = {
    "sa_article_background_relations": ("revoked_at", "relation_id article_id level target_key identity_id period_id tier reason "
        "keypoints paragraph_refs image_version_refs model_decision_id source_version_sha256 human_decision_id "
        "supersedes_relation_id created_at".split()),
    "sa_article_review_suppressions": ("released_at", "suppression_id scope article_id level target_key identity_id period_id "
        "kind role subtype event_id source_version_sha256 blocks_stock_promotion actor decision_id".split()),
}
for _table, (_terminal, _columns) in _RETIREMENT_COLUMNS.items():
    for _operation in ("INSERT", "UPDATE"):
        _name = f"{_table}_period_{_operation.lower()}"
        _invalid = "NEW.period_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM sa_holding_periods " \
                   "WHERE period_id=NEW.period_id AND security_key=NEW.identity_id)"
        if _operation == "UPDATE":
            # Identity convergence quarantines old authority, but must not trap
            # it forever. Retirement preserves every historical evidence field.
            _old_invalid = "OLD.period_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM sa_holding_periods " \
                           "WHERE period_id=OLD.period_id AND security_key=OLD.identity_id)"
            _unchanged = " AND ".join(f"NEW.{column} IS OLD.{column}" for column in _columns)
            _invalid = f"(({_invalid}) OR ({_old_invalid})) AND NOT (OLD.{_terminal} IS NULL " \
                       f"AND NEW.{_terminal} IS NOT NULL AND length(trim(NEW.{_terminal}))>0 AND {_unchanged})"
        _DDL[_name] = f"""CREATE TRIGGER {_name} BEFORE {_operation} ON {_table}
            WHEN {_invalid}
            BEGIN SELECT RAISE(ABORT,'sa_review_period_identity_mismatch'); END"""


def _owner_objects(conn):
    return {name: sql for name, table, sql in conn.execute(
        "SELECT name,tbl_name,sql FROM sqlite_master WHERE sql IS NOT NULL")
        if name.startswith(("sa_article_review_", "sa_article_background_", "sa_article_focus_"))
        or name == "sa_article_link_provenance" or table in _TABLES or name in _DDL
        or name.startswith(("idx_sa_review_execution_", "idx_sa_review_cleanup_"))}


def validate_review_schema(conn: sqlite3.Connection, *, installed: bool) -> None:
    """Fail closed on unknown or partial owner objects, including on the v13 fast path."""
    actual = _owner_objects(conn)
    if not installed:
        if actual:
            raise ValueError("sa_review_schema_unexpected_owner_objects")
        return
    ddl = dict(_DDL)
    if conn.execute("PRAGMA user_version").fetchone()[0] == 14:
        from src.sa.article_link_schema import FOCUS_DDL, validate_link_schema
        from src.sa.article_review_execution_state import DDL as runtime_ddl
        ddl.update(runtime_ddl)
        ddl["sa_article_focus_overrides"] = FOCUS_DDL
        validate_link_schema(conn)
    expected = {name: " ".join(sql.split()) for name, sql in ddl.items()}
    if {name: " ".join(sql.split()) for name, sql in actual.items()} != expected:
        raise ValueError("sa_review_schema_incomplete_or_unknown")


def _require_transaction(conn):
    if not conn.in_transaction:
        raise ValueError("sa_review_transaction_required")
    if conn.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
        raise ValueError("sa_review_foreign_keys_required")


def install_review_schema(conn: sqlite3.Connection, *, require_foreign_keys=True) -> None:
    """Called only inside the capture owner's v12->v13 migration transaction."""
    if require_foreign_keys:
        _require_transaction(conn)
    elif not conn.in_transaction:
        raise ValueError("sa_review_transaction_required")
    if conn.execute("PRAGMA user_version").fetchone()[0] != 12:
        raise ValueError("sa_review_schema_requires_v12")
    validate_review_schema(conn, installed=False)
    for statement in _DDL.values():
        conn.execute(statement)
    validate_review_schema(conn, installed=True)


def bind_review_identity(conn: sqlite3.Connection, *, profile_id: str, source_store_id: str, approval: dict) -> None:
    """Bind once under separate reviewed approval; never allocate IDs or commit here."""
    _require_transaction(conn)
    if conn.execute("PRAGMA user_version").fetchone()[0] not in (13, 14):
        raise ValueError("sa_review_schema_requires_v13")
    validate_review_schema(conn, installed=True)
    reviewed = BindingApproval.model_validate(approval)
    if (not reviewed.migration_approved or not reviewed.binding_approved
            or (reviewed.profile_id, reviewed.source_store_id) != (profile_id, source_store_id)):
        raise ValueError("sa_review_binding_approval_mismatch")
    encoded = json.dumps(reviewed.model_dump(), sort_keys=True, separators=(",", ":"), allow_nan=False)
    existing = conn.execute("SELECT profile_id,source_store_id,approval_json FROM sa_article_review_identity").fetchall()
    if existing:
        if len(existing) == 1 and tuple(existing[0]) == (profile_id, source_store_id, encoded):
            return
        raise ValueError("sa_review_identity_already_bound")
    conn.execute("INSERT INTO sa_article_review_identity "
                 "(singleton,profile_id,source_store_id,target_instance_id,approval_json,bound_at) VALUES (1,?,?,?,?,?)",
                 (profile_id, source_store_id, reviewed.target_instance_id, encoded, reviewed.approved_at))
