"""Bound-v13 review journal, not an executor or relationship writer.

All public dictionaries are the JSON forms of the closed records below. Manifest
units declare the complete flat, frozen dependency closure (including nested
dossiers' dependencies). ResultRecord retains an opaque semantic output blob;
Tasks 7/8 validate its contents, not this journal. No record grants transport,
stock, background, focus, or acquisition authority.

prepare_objects verifies immutable assets before a transaction. pin/release use
only bounded cached metadata and the caller's connection, never blob reads or
another connection. A bounded DB inode check fences journal replacement.
Metadata is an LRU of 4096 objects; callers must prepare their closure
before pinning, and an evicted entry fails closed. prepare_unit_owner registers a
bounded composite-key hint before pin/release; the caller transaction rechecks
the primary key, never scans history. Missing/evicted hints fail closed.
Release invalidates relevant local preparations even if its transaction rolls
back. Lifecycle checkpoints fence preparations across GC generations. Only bytes
hash-checked after a completed unlink can revive a missing object; expired claims
remain unavailable. Pin checks the observed generation under the caller's writer,
without filesystem IO, and preserves sealed state. Failed commits may leave
orphan files, never permission to delete them.

Recovery requires the executor's explicit quiescence assertion. This module does
not establish quiescence, retry dispatch, infer network outcomes or migrate DBs.
"""

from __future__ import annotations

from collections import OrderedDict
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import threading
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter, field_validator, model_validator

from src.sa.article_review_assets import ReviewAssetError, ReviewAssets
from src.sa.article_review_asset_journal import AssetJournal
from src.sa.article_review_schema import BindingApproval, RESULT_RECORD_BYTES, validate_review_schema
from src.llm_payload_limits import MODEL_RECORD_BYTES


Key = Annotated[str, StringConstraints(strict=True, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")]
Digest = Annotated[str, StringConstraints(strict=True, pattern=r"^[0-9a-f]{64}$")]
Label = Annotated[str, StringConstraints(strict=True, min_length=1, max_length=160)]
UnitState = Literal["queued", "preparing", "running", "validated", "applied", "reused",
                    "needs-evidence", "conflict", "failed", "interrupted"]
Outcome = Literal["context-only", "ambiguous", "protected-conflict"] | None
ObjectKind = Literal["body", "image", "input", "output", "manifest", "checkpoint", "dossier"]
# Journal records add trusted provenance/eligibility around an allowed answer.
# This envelope allowance does not change canonical answer validation.
_LIMIT = RESULT_RECORD_BYTES
# Frozen host inputs can include several independently bounded retained answers.
HOST_RECORD_BYTES = MODEL_RECORD_BYTES
_MAX_OBJECTS = 4096
_MAX_UNIT_OWNERS = 4096


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False)
    schema_version: Annotated[int, Field(ge=1, le=1)] = 1


class IdentityRecord(_Record):
    profile_id: str
    source_store_id: str
    target_instance_id: str

    @field_validator("profile_id", "source_store_id", "target_instance_id")
    @classmethod
    def uuid(cls, value):
        parsed = UUID(value)
        if not parsed.int or str(parsed) != value:
            raise ValueError("review_identity_invalid")
        return value


class ObjectRef(_Record):
    digest: Digest
    kind: ObjectKind


class UnitInput(_Record):
    unit_id: Key
    stage: Literal["dossier", "comparison", "apply"]
    input: ObjectRef
    dependencies: Annotated[tuple[ObjectRef, ...], Field(max_length=4094)]

    @model_validator(mode="after")
    def frozen_input(self):
        if self.input.kind != "input":
            raise ValueError("review_input_kind")
        _objects((self.input, *self.dependencies))
        return self


class BatchManifest(IdentityRecord):
    units: Annotated[tuple[UnitInput, ...], Field(min_length=1, max_length=256)]

    @model_validator(mode="after")
    def unique_units(self):
        if len({unit.unit_id for unit in self.units}) != len(self.units):
            raise ValueError("review_duplicate_unit")
        _objects(tuple(ref for unit in self.units for ref in (unit.input, *unit.dependencies)))
        return self


class BatchAuthorization(IdentityRecord):
    operation: Literal["start_review"]
    actor: Key
    approved_at: str
    manifest_sha256: Digest
    approved: bool

    @field_validator("approved_at")
    @classmethod
    def timestamp(cls, value):
        _time(datetime.fromisoformat(value))
        return value


class UsageRecord(_Record):
    input_tokens: Annotated[int, Field(ge=0)] | None
    output_tokens: Annotated[int, Field(ge=0)] | None


class ProvenanceRecord(_Record):
    provider: Label
    model: Label
    prompt_version: Label
    output_schema_version: Label
    validator_version: Label
    adapter_version: Label
    sdk_package: Label | None = Field(default=None, exclude_if=lambda value: value is None)
    sdk_version: Label | None = Field(default=None, exclude_if=lambda value: value is None)


class ResultRecord(IdentityRecord):
    batch_id: Key
    unit_id: Key
    dispatch_id: Key
    input_sha256: Digest
    output_sha256: Digest
    dependencies: Annotated[tuple[ObjectRef, ...], Field(max_length=4094)]
    provenance: ProvenanceRecord
    outcome: Outcome


class DossierRecord(IdentityRecord):
    article_id: Key
    source_version_sha256: Digest
    output_sha256: Digest
    dependencies: Annotated[tuple[ObjectRef, ...], Field(max_length=4094)]
    provenance: ProvenanceRecord
    usage: UsageRecord


class CompletionRecord(_Record):
    outcome: Outcome
    usage: UsageRecord


class BatchRecord(_Record):
    batch_id: Key
    request_id: Key
    manifest_sha256: Digest
    state: Literal["prepared", "running", "completed", "failed", "cancelled", "expired"]
    created_at: str


class UnitRecord(_Record):
    batch_id: Key
    unit_id: Key
    input_sha256: Digest
    stage: Literal["dossier", "comparison", "apply"]
    state: UnitState
    cancellation_requested: bool
    dispatch_id: Key | None
    result_sha256: Digest | None
    outcome: CompletionRecord | None


class ReceiptRecord(_Record):
    """Read-only locator, not semantic verification or replay/apply permission."""

    receipt_id: Key
    profile_id: str
    source_store_id: str
    manifest_sha256: Digest
    batch_id: Key
    unit_id: Key
    created_at: str


class LinkAuthority(_Record):
    stored_source: Literal["auto", "user"]
    effective_source: Literal["auto", "user", "llm"]
    model_owned: bool
    human_protected: bool
    model_decision_id: Key | None
    human_decision_id: Key | None


class _ObjectMetadata(ObjectRef):
    size: Annotated[int, Field(ge=0)]
    generation_checkpoint_id: Digest
    generation: Key | None
    observed_missing: bool


class _ObjectGeneration(_Record):
    kind: Literal["review_object_generation_v1"] = "review_object_generation_v1"
    digest: Digest
    generation: Key
    previous_generation: Key | None
    unlinked: bool


def _bytes(value, *, max_bytes=_LIMIT) -> bytes:
    try:
        data = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                          allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeError, RecursionError):
        raise ValueError("review_json_invalid") from None
    if len(data) > max_bytes:
        raise ValueError("review_record_too_large")
    return data


def _load(data: bytes, *, max_bytes=_LIMIT):
    if len(data) > max_bytes:
        raise ValueError("review_record_too_large")
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("review_duplicate_json_key")
            result[key] = value
        return result
    def constant(_):
        raise ValueError("review_json_invalid")
    return json.loads(data, object_pairs_hook=pairs, parse_constant=constant)


def _parse(cls, value, *, max_bytes=_LIMIT):
    if type(value) is not dict:
        raise ValueError("review_record_required")
    return cls.model_validate_json(_bytes(value, max_bytes=max_bytes))


def _dump(record):
    return record.model_dump(mode="json")


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _generation_checkpoint_id(digest):
    return _sha(_bytes(["review-object-generation-v1", digest]))


def _object_generation(conn, digest, checkpoint_id):
    row = conn.execute("SELECT manifest_sha256,state_json FROM sa_article_review_checkpoints WHERE checkpoint_id=?",
                       (checkpoint_id,)).fetchone()
    if row is None:
        return None
    record = _parse(_ObjectGeneration, _load(row[1].encode()))
    if row[0] != digest or record.digest != digest:
        raise ValueError("review_object_generation_invalid")
    return record


def _time(value):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("review_aware_timestamp_required")
    return value.isoformat()


def _key(value):
    return TypeAdapter(Key).validate_python(value)


def _digest(value):
    return TypeAdapter(Digest).validate_python(value)


def _objects(refs):
    result = {}
    for ref in refs:
        if ref.digest in result and result[ref.digest].kind != ref.kind:
            raise ValueError("review_object_kind_conflict")
        result[ref.digest] = ref
    if len(result) > _MAX_OBJECTS:
        raise ValueError("review_object_limit")
    return result


def unit_owner_id(batch_id: str, unit_id: str) -> str:
    """64-character domain-separated owner ID; logical units alone are not owners."""
    return _sha(_bytes(["sa-review-unit-owner-v1", _key(batch_id), _key(unit_id)]))


def _identity(conn):
    if conn.execute("PRAGMA user_version").fetchone()[0] not in (13, 14):
        raise ValueError("review_installed_v13_required")
    validate_review_schema(conn, installed=True)
    row = conn.execute("SELECT profile_id,source_store_id,target_instance_id,approval_json "
                       "FROM sa_article_review_identity WHERE singleton=1").fetchone()
    if row is None:
        raise ValueError("review_bound_identity_required")
    identity = IdentityRecord(profile_id=row[0], source_store_id=row[1], target_instance_id=row[2])
    approval = _parse(BindingApproval, _load(row[3].encode()))
    if (not approval.binding_approved or not approval.migration_approved or
            any(getattr(approval, field) != getattr(identity, field)
                for field in ("profile_id", "source_store_id", "target_instance_id"))):
        raise ValueError("review_binding_mismatch")
    return identity


@contextmanager
def _snapshot(conn):
    owned = not conn.in_transaction
    if owned:
        conn.execute("BEGIN")
    try:
        yield
    finally:
        if owned:
            conn.rollback()


def read_link_authority(conn: sqlite3.Connection, *, link_id: int) -> LinkAuthority:
    """Shared read-only structural provenance; corruption raises, never legacy-auto.

    Callers must not catch unavailability and fall back to stored link_source.
    Semantic decision/target validation and writer permissions remain downstream.
    """
    if type(link_id) is not int or link_id <= 0:
        raise ValueError("review_link_id_invalid")
    with _snapshot(conn):
        _identity(conn)
        row = conn.execute("SELECT l.link_source,p.link_id,p.model_decision_id,p.human_decision_id "
                           "FROM sa_pick_article_links l LEFT JOIN sa_article_link_provenance p "
                           "ON p.link_id=l.link_id WHERE l.link_id=?", (link_id,)).fetchone()
        if row is None:
            raise ValueError("review_link_unavailable")
        source, sidecar, model, human = row
        if sidecar is not None:
            for decision_id, origin in ((model, "model"), (human, "human")):
                if decision_id is None and origin == "human":
                    continue
                decision = conn.execute("SELECT d.origin,d.schema_version,d.output_json,d.output_sha256,d.revoked_at "
                    "FROM sa_article_review_decisions d JOIN sa_article_review_units u "
                    "ON (u.batch_id,u.unit_id)=(d.batch_id,d.unit_id) "
                    "JOIN sa_article_review_batches b ON b.batch_id=u.batch_id WHERE d.decision_id=?",
                    (decision_id,)).fetchone()
                try:
                    _key(decision_id)
                    if (decision is None or decision[0] != origin or decision[1] != 1 or decision[4] is not None
                            or _sha(decision[2].encode()) != decision[3]
                            or type(_load(decision[2].encode())) is not dict):
                        raise ValueError
                except (ValueError, TypeError):
                    raise ValueError("review_provenance_unavailable") from None
        return LinkAuthority(stored_source=source, effective_source="llm" if sidecar is not None else source,
            model_owned=sidecar is not None, human_protected=source == "user" or human is not None,
            model_decision_id=model, human_decision_id=human)


class ReviewStore:
    def __init__(self, db_path: Path, assets: ReviewAssets):
        if not isinstance(db_path, Path) or not db_path.is_absolute() or ".." in db_path.parts:
            raise ValueError("review_db_path_invalid")
        self.db_path = db_path
        self.assets = assets
        self._prepared = OrderedDict()
        self._unit_owners = OrderedDict()
        self._metadata_lock = threading.RLock()
        with self._connection(initial=True) as conn:
            self.identity = _identity(conn)
            if self.identity.profile_id != assets.profile_id:
                raise ValueError("review_profile_mismatch")
        self._asset_journal = AssetJournal(db_path, assets, _dump(self.identity))
        self._asset_journal.validate()

    def _claim_asset_journal(self):
        if self._asset_journal.validate():
            return
        with self._connection() as conn:
            populated = conn.execute("SELECT 1 FROM sa_article_review_objects LIMIT 1").fetchone()
        if populated and not self._asset_journal.validate():
            raise ValueError("review_asset_journal_unbound")
        self._asset_journal.claim()

    @contextmanager
    def _connection(self, *, write=False, initial=False, checkpoint_only=False):
        self.assets.assert_usable()
        if checkpoint_only and (not write or initial):
            raise ValueError("review_checkpoint_connection_invalid")
        if write and not checkpoint_only:
            self._claim_asset_journal()
        conn = sqlite3.connect(self.db_path.as_uri() + ("?mode=rw" if write else "?mode=ro"),
                               uri=True, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            if not initial:
                self._check_connection(conn)
            if checkpoint_only:
                # Finishing a run must not claim an uncertain asset namespace.
                # This connection cannot create references or modify results.
                allowed = {"sa_article_review_checkpoints", "sa_article_review_execution_heads",
                           "sa_article_review_execution_deltas"}
                def authorize(action, table, column, database, trigger):
                    if action in {sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE}:
                        return sqlite3.SQLITE_OK if table in allowed else sqlite3.SQLITE_DENY
                    if action == sqlite3.SQLITE_PRAGMA and column is None:
                        return sqlite3.SQLITE_OK
                    return (sqlite3.SQLITE_OK if action in {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ,
                        sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_TRANSACTION, sqlite3.SQLITE_RECURSIVE}
                        else sqlite3.SQLITE_DENY)
                conn.set_authorizer(authorize)
            yield conn
            if write:
                conn.commit()
        finally:
            conn.close()

    def _check_connection(self, conn):
        from src.sa.article_review_execution_state import check_owner
        check_owner(conn, self.db_path)
        self.assets.assert_usable()
        self._asset_journal.check_database()
        if not conn.in_transaction or conn.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
            raise ValueError("review_caller_transaction_required")
        main = next(row[2] for row in conn.execute("PRAGMA database_list") if row[1] == "main")
        if main != str(self.db_path):
            raise ValueError("review_connection_mismatch")
        if _identity(conn) != self.identity or self.assets.profile_id != self.identity.profile_id:
            raise ValueError("review_identity_mismatch")

    def _match(self, record):
        if any(getattr(record, field) != getattr(self.identity, field)
               for field in ("profile_id", "source_store_id", "target_instance_id")):
            raise ValueError("review_identity_mismatch")

    def prepare_objects(self, objects: tuple[dict, ...]) -> None:
        """Hash-check complete objects before acquiring a writer transaction."""
        if type(objects) is not tuple or len(objects) > _MAX_OBJECTS:
            raise ValueError("review_object_limit")
        refs = _objects(tuple(_parse(ObjectRef, obj) for obj in objects))
        self._claim_asset_journal()
        observed = {}
        with self._connection() as conn:
            for ref in refs.values():
                cid = _generation_checkpoint_id(ref.digest)
                generation = _object_generation(conn, ref.digest, cid)
                if generation is not None and not generation.unlinked:
                    raise ValueError("review_object_state_unavailable")
                row = conn.execute("SELECT state FROM sa_article_review_objects WHERE digest=?", (ref.digest,)).fetchone()
                observed[ref.digest] = dict(generation_checkpoint_id=cid,
                    generation=generation.generation if generation else None,
                    observed_missing=bool(row and row[0] == "missing" and generation and generation.unlinked))
        metadata = []
        for ref in refs.values():
            data = self.assets.read_blob(ref.digest)
            metadata.append(_ObjectMetadata(**_dump(ref), size=len(data), **observed[ref.digest]))
        with self._metadata_lock:
            for item in metadata:
                previous = self._prepared.get(item.digest)
                if previous is not None and (previous.kind, previous.size) != (item.kind, item.size):
                    raise ValueError("review_object_metadata_conflict")
            for item in metadata:
                self._prepared[item.digest] = item
                self._prepared.move_to_end(item.digest)
            while len(self._prepared) > _MAX_OBJECTS:
                self._prepared.popitem(last=False)

    def prepare_unit_owner(self, batch_id: str, unit_id: str) -> str:
        """Register a lookup hint before a writer transaction, not ownership.

        The unchanged external hash is collision-checked against retained hints.
        Eviction requires explicit preparation again; there is no scan fallback.
        """
        self.assets.assert_usable()
        key = (_key(batch_id), _key(unit_id))
        owner_id = unit_owner_id(*key)
        with self._metadata_lock:
            previous = self._unit_owners.get(owner_id)
            if previous is not None and previous != key:
                raise ValueError("review_unit_owner_collision")
            self._unit_owners[owner_id] = key
            self._unit_owners.move_to_end(owner_id)
            while len(self._unit_owners) > _MAX_UNIT_OWNERS:
                self._unit_owners.popitem(last=False)
        return owner_id

    def _owner(self, conn, owner_type, owner_id):
        _key(owner_id)
        owners = {"batch": ("sa_article_review_batches", "batch_id"),
                  "dossier": ("sa_article_review_dossiers", "cache_key"),
                  "decision": ("sa_article_review_decisions", "decision_id"),
                  "receipt": ("sa_article_review_receipts", "receipt_id"),
                  "checkpoint": ("sa_article_review_checkpoints", "checkpoint_id")}
        if owner_type == "unit":
            with self._metadata_lock:
                key = self._unit_owners.get(owner_id)
            if key is None:
                raise ValueError("review_unit_owner_not_prepared")
            if unit_owner_id(*key) != owner_id:
                raise ValueError("review_unit_owner_collision")
            row = conn.execute("SELECT 1 FROM sa_article_review_units "
                               "WHERE batch_id=? AND unit_id=?", key).fetchone()
        elif owner_type in owners:
            table, key = owners[owner_type]
            row = conn.execute(f"SELECT 1 FROM {table} WHERE {key}=?", (owner_id,)).fetchone()
        else:
            raise ValueError("review_owner_kind_invalid")
        if row is None:
            raise ValueError("review_owner_missing")

    def pin(self, conn, *, owner_type: str, owner_id: str, digests: tuple[str, ...]) -> None:
        self._check_connection(conn)
        self._owner(conn, owner_type, owner_id)
        if type(digests) is not tuple or len(digests) > _MAX_OBJECTS:
            raise ValueError("review_object_limit")
        with self._metadata_lock:
            metadata = [self._prepared.get(_digest(sha)) for sha in dict.fromkeys(digests)]
        if any(item is None for item in metadata):
            raise ValueError("review_object_not_prepared")
        for item in metadata:
            expected = ("blobs/sha256/" + item.digest, item.kind, item.size)
            generation = _object_generation(conn, item.digest, item.generation_checkpoint_id)
            if item.generation != (generation.generation if generation else None):
                raise ValueError("review_object_preparation_stale")
            row = conn.execute("SELECT relative_path,kind,size,state FROM sa_article_review_objects WHERE digest=?",
                               (item.digest,)).fetchone()
            if row is None and generation is not None:
                raise ValueError("review_object_state_unavailable")
            if row is not None:
                republished = (row[3] == "missing" and item.observed_missing and generation is not None
                    and generation.unlinked and not conn.execute("SELECT 1 FROM sa_article_review_refs WHERE digest=?",
                                                                 (item.digest,)).fetchone())
                if row[3] not in {"retained", "sealed"} and not republished:
                    raise ValueError("review_object_state_unavailable")
                if tuple(row[:3]) != expected:
                    raise ValueError("review_object_metadata_conflict")
        for item in metadata:
            conn.execute("INSERT INTO sa_article_review_objects(digest,relative_path,kind,size,state) "
                         "VALUES (?,?,?,?,'retained') ON CONFLICT(digest) DO UPDATE SET expires_at=NULL, "
                         "state=CASE WHEN state='missing' THEN 'retained' ELSE state END",
                         (item.digest, "blobs/sha256/" + item.digest, item.kind, item.size))
            conn.execute("INSERT OR IGNORE INTO sa_article_review_refs VALUES (?,?,?)", (owner_type, owner_id, item.digest))

    def release(self, conn, *, owner_type: str, owner_id: str, now: datetime) -> None:
        self._check_connection(conn)
        self._owner(conn, owner_type, owner_id)
        _time(now)
        digests = [row[0] for row in conn.execute("SELECT digest FROM sa_article_review_refs WHERE owner_type=? AND owner_id=?",
                                                (owner_type, owner_id))]
        # Conservative on rollback: a later pin must hash-check the bytes again.
        with self._metadata_lock:
            for sha in digests:
                self._prepared.pop(sha, None)
        conn.execute("DELETE FROM sa_article_review_refs WHERE owner_type=? AND owner_id=?", (owner_type, owner_id))
        for sha in digests:
            conn.execute("UPDATE sa_article_review_objects SET expires_at=? WHERE digest=? AND NOT EXISTS "
                         "(SELECT 1 FROM sa_article_review_refs WHERE digest=?)",
                         (_time(now + timedelta(days=30)), sha, sha))

    def replace_pins(self, conn, *, owner_type, owner_id, digests, now):
        """Move a cache locator without releasing overlapping live preparations."""
        self.pin(conn, owner_type=owner_type, owner_id=owner_id, digests=digests)
        old = {row[0] for row in conn.execute(
            "SELECT digest FROM sa_article_review_refs WHERE owner_type=? AND owner_id=?", (owner_type, owner_id))}
        for sha in old - set(digests):
            with self._metadata_lock:
                self._prepared.pop(sha, None)
            conn.execute("DELETE FROM sa_article_review_refs WHERE owner_type=? AND owner_id=? AND digest=?",
                         (owner_type, owner_id, sha))
            conn.execute("UPDATE sa_article_review_objects SET expires_at=? WHERE digest=? AND NOT EXISTS "
                         "(SELECT 1 FROM sa_article_review_refs WHERE digest=?)",
                         (_time(now + timedelta(days=30)), sha, sha))

    @staticmethod
    def _batch(row):
        return _dump(BatchRecord(**{field: row[field] for field in
            ("batch_id", "request_id", "manifest_sha256", "state", "created_at")}))

    def create_batch(self, *, request_id: str, manifest: dict, authorization: dict) -> dict:
        _key(request_id)
        frozen = _parse(BatchManifest, manifest)
        approved = _parse(BatchAuthorization, authorization)
        self._match(frozen)
        self._match(approved)
        manifest = _dump(frozen)
        authorization = _dump(approved)
        manifest_sha = _sha(_bytes(manifest))
        auth_json = _bytes(authorization).decode()
        if not approved.approved or approved.manifest_sha256 != manifest_sha:
            raise ValueError("review_authorization_mismatch")
        with self._connection() as conn:
            previous = conn.execute("SELECT * FROM sa_article_review_batches WHERE request_id=?", (request_id,)).fetchone()
        if previous is not None:
            if (previous["manifest_sha256"], previous["authorization_json"]) != (manifest_sha, auth_json):
                raise ValueError("review_request_replay_conflict")
            self._manifest(previous)
            return self._batch(previous)
        batch_id = uuid4().hex
        objects = tuple(ref for unit in frozen.units for ref in (unit.input, *unit.dependencies))
        manifest_ref = ObjectRef(digest=self.assets.write_batch_json(batch_id, "manifest.json", manifest), kind="manifest")
        auth_ref = ObjectRef(digest=self.assets.write_batch_json(batch_id, "authorization.json", authorization), kind="input")
        closure = _objects((*objects, manifest_ref, auth_ref))
        self.prepare_objects(tuple(_dump(ref) for ref in closure.values()))
        owners = {unit.unit_id: self.prepare_unit_owner(batch_id, unit.unit_id) for unit in frozen.units}
        with self._connection(write=True) as conn:
            previous = conn.execute("SELECT * FROM sa_article_review_batches WHERE request_id=?", (request_id,)).fetchone()
            if previous is not None:
                if (previous["manifest_sha256"], previous["authorization_json"]) != (manifest_sha, auth_json):
                    raise ValueError("review_request_replay_conflict")
                return self._batch(previous)
            conn.execute("INSERT INTO sa_article_review_batches "
                "(batch_id,request_id,authorization_json,manifest_sha256,state,created_at) VALUES (?,?,?,?,'prepared',?)",
                (batch_id, request_id, auth_json, manifest_sha, _time(datetime.now(timezone.utc))))
            for unit in frozen.units:
                conn.execute("INSERT INTO sa_article_review_units(batch_id,unit_id,input_sha256,stage,state) "
                             "VALUES (?,?,?,?,'queued')", (batch_id, unit.unit_id, unit.input.digest, unit.stage))
                self.pin(conn, owner_type="unit", owner_id=owners[unit.unit_id],
                         digests=tuple(_objects((unit.input, *unit.dependencies))))
            self.pin(conn, owner_type="batch", owner_id=batch_id, digests=tuple(closure))
            return self._batch(conn.execute("SELECT * FROM sa_article_review_batches WHERE batch_id=?", (batch_id,)).fetchone())

    def _manifest(self, batch):
        record = _parse(BatchManifest, _load(self.assets.read_blob(batch["manifest_sha256"])))
        approved = _parse(BatchAuthorization, _load(batch["authorization_json"].encode()))
        self._match(record)
        self._match(approved)
        if not approved.approved or approved.manifest_sha256 != batch["manifest_sha256"]:
            raise ValueError("review_authorization_mismatch")
        return record

    def _unit_context(self, batch_id, unit_id):
        _key(batch_id)
        _key(unit_id)
        with self._connection() as conn:
            batch = conn.execute("SELECT * FROM sa_article_review_batches WHERE batch_id=?", (batch_id,)).fetchone()
            unit = conn.execute("SELECT * FROM sa_article_review_units WHERE batch_id=? AND unit_id=?", (batch_id, unit_id)).fetchone()
        if batch is None or unit is None:
            raise ValueError("review_unit_missing")
        manifest = self._manifest(batch)
        frozen = next((value for value in manifest.units if value.unit_id == unit_id), None)
        if frozen is None or (frozen.input.digest, frozen.stage) != (unit["input_sha256"], unit["stage"]):
            raise ValueError("review_frozen_unit_mismatch")
        return batch, unit, frozen

    def claim_dispatch(self, batch_id: str, unit_id: str, *, expected_state: str,
                       parent_batch_id: str | None = None) -> str | None:
        if expected_state not in {"queued", "preparing"}:
            raise ValueError("review_dispatch_state_invalid")
        batch, unit, frozen = self._unit_context(batch_id, unit_id)
        if unit["dispatch_id"] is not None or unit["cancellation_requested"] or unit["state"] != expected_state:
            return None
        inputs = _objects((frozen.input, *frozen.dependencies))
        batch_refs = _objects((*inputs.values(), ObjectRef(digest=batch["manifest_sha256"], kind="manifest"),
                               ObjectRef(digest=_sha(batch["authorization_json"].encode()), kind="input")))
        self.prepare_objects(tuple(_dump(ref) for ref in batch_refs.values()))
        dispatch_id = uuid4().hex
        with self._connection(write=True) as conn:
            if parent_batch_id is not None:
                parent = conn.execute("SELECT u.cancellation_requested,b.state FROM sa_article_review_units u "
                    "JOIN sa_article_review_batches b ON b.batch_id=u.batch_id WHERE u.batch_id=? AND u.unit_id=?",
                    (parent_batch_id, unit_id)).fetchone()
                if parent is None or parent[0] or parent[1] not in {"prepared", "running"}:
                    return None
            self._require_refs(conn, "unit", unit_owner_id(batch_id, unit_id), inputs)
            self._require_refs(conn, "batch", batch_id, batch_refs)
            changed = conn.execute("UPDATE sa_article_review_units SET state='running',dispatch_id=? "
                "WHERE batch_id=? AND unit_id=? AND state=? AND dispatch_id IS NULL AND cancellation_requested=0 "
                "AND input_sha256=? AND EXISTS (SELECT 1 FROM sa_article_review_batches b WHERE b.batch_id=? "
                "AND b.state IN ('prepared','running') AND b.manifest_sha256=? AND b.authorization_json=?) "
                "AND NOT EXISTS (SELECT 1 FROM sa_article_review_receipts r WHERE "
                "r.batch_id=sa_article_review_units.batch_id AND r.unit_id=sa_article_review_units.unit_id)",
                (dispatch_id, batch_id, unit_id, expected_state, frozen.input.digest, batch_id,
                 batch["manifest_sha256"], batch["authorization_json"])).rowcount
            if not changed:
                return None
            conn.execute("UPDATE sa_article_review_batches SET state='running' WHERE batch_id=?", (batch_id,))
            return dispatch_id

    def get_unit(self, batch_id: str, unit_id: str) -> dict:
        _key(batch_id)
        _key(unit_id)
        with self._connection() as conn:
            row = conn.execute("SELECT * FROM sa_article_review_units WHERE batch_id=? AND unit_id=?", (batch_id, unit_id)).fetchone()
        if row is None:
            raise ValueError("review_unit_missing")
        data = dict(row)
        data["cancellation_requested"] = bool(data["cancellation_requested"])
        outcome = data.pop("outcome_json")
        data["outcome"] = _load(outcome.encode()) if outcome else None
        return _dump(_parse(UnitRecord, data))

    def request_cancellation(self, batch_id: str) -> None:
        _key(batch_id)
        with self._connection(write=True) as conn:
            self._owner(conn, "batch", batch_id)
            conn.execute("UPDATE sa_article_review_units SET cancellation_requested=1 WHERE batch_id=?", (batch_id,))

    def recover_interrupted(self, batch_id: str, *, executor_quiesced: bool) -> int:
        if executor_quiesced is not True:
            raise ValueError("review_executor_quiescence_required")
        _key(batch_id)
        with self._connection(write=True) as conn:
            self._owner(conn, "batch", batch_id)
            return conn.execute("UPDATE sa_article_review_units SET state='interrupted' "
                "WHERE batch_id=? AND state IN ('preparing','running') AND result_sha256 IS NULL "
                "AND NOT EXISTS (SELECT 1 FROM sa_article_review_receipts r WHERE "
                "r.batch_id=sa_article_review_units.batch_id AND r.unit_id=sa_article_review_units.unit_id)", (batch_id,)).rowcount

    def _read_result(self, dispatch_id, sha):
        record = _parse(ResultRecord, _load(self.assets.read_blob(sha)))
        self._match(record)
        if record.dispatch_id != dispatch_id:
            raise ValueError("review_dispatch_mismatch")
        batch, unit, frozen = self._unit_context(record.batch_id, record.unit_id)
        if unit["dispatch_id"] != dispatch_id or record.input_sha256 != frozen.input.digest:
            raise ValueError("review_dispatch_mismatch")
        if _objects(record.dependencies) != _objects((frozen.input, *frozen.dependencies)):
            raise ValueError("review_dependency_closure_mismatch")
        closure = _objects((*record.dependencies, ObjectRef(digest=record.output_sha256, kind="output"),
                            ObjectRef(digest=sha, kind="output")))
        return record, batch, unit, closure

    def _result(self, dispatch_id, sha):
        record, batch, unit, closure = self._read_result(dispatch_id, sha)
        self.prepare_objects(tuple(_dump(ref) for ref in closure.values()))
        self.prepare_unit_owner(record.batch_id, record.unit_id)
        return record, batch, unit, closure

    def record_result(self, dispatch_id: str, *, result_digest: str, usage: dict, state: str) -> None:
        _key(dispatch_id)
        _digest(result_digest)
        if state not in {"validated", "needs-evidence", "conflict", "failed", "interrupted"}:
            raise ValueError("review_result_state_invalid")
        usage = _parse(UsageRecord, usage)
        record, batch, unit, closure = self._result(dispatch_id, result_digest)
        completion = _bytes(_dump(CompletionRecord(outcome=record.outcome, usage=usage))).decode()
        with self._connection(write=True) as conn:
            current = conn.execute("SELECT * FROM sa_article_review_units WHERE dispatch_id=?", (dispatch_id,)).fetchone()
            if current is None:
                raise ValueError("review_dispatch_missing")
            if current["result_sha256"] is not None:
                if (current["result_sha256"], current["state"], current["outcome_json"]) != (result_digest, state, completion):
                    raise ValueError("review_result_replay_conflict")
                self._require_refs(conn, "unit", unit_owner_id(record.batch_id, record.unit_id), closure)
                return
            if current["state"] != "running" or current["input_sha256"] != record.input_sha256:
                raise ValueError("review_result_state_conflict")
            current_batch = conn.execute("SELECT manifest_sha256,authorization_json FROM sa_article_review_batches WHERE batch_id=?",
                                         (record.batch_id,)).fetchone()
            if tuple(current_batch) != (batch["manifest_sha256"], batch["authorization_json"]):
                raise ValueError("review_authorization_mismatch")
            self.pin(conn, owner_type="unit", owner_id=unit_owner_id(record.batch_id, record.unit_id), digests=tuple(closure))
            conn.execute("UPDATE sa_article_review_units SET state=?,result_sha256=?,outcome_json=? WHERE dispatch_id=?",
                         (state, result_digest, completion, dispatch_id))

    def _require_refs(self, conn, owner_type, owner_id, closure):
        actual = {row[0]: tuple(row[1:]) for row in conn.execute("SELECT r.digest,o.relative_path,o.kind,o.size FROM sa_article_review_refs r "
            "JOIN sa_article_review_objects o ON o.digest=r.digest WHERE r.owner_type=? AND r.owner_id=? "
            "AND o.state IN ('retained','sealed')", (owner_type, owner_id))}
        with self._metadata_lock:
            for sha in closure:
                item = self._prepared.get(sha)
                if item is None or actual.get(sha) != ("blobs/sha256/" + sha, item.kind, item.size):
                    raise ValueError("review_reference_closure_missing")

    def _require_readonly_refs(self, conn, owner_type, owner_id, closure):
        """Check retained authority and bytes without claiming or preparing assets."""
        actual = {row[0]: tuple(row[1:]) for row in conn.execute("SELECT r.digest,o.relative_path,o.kind,o.size FROM sa_article_review_refs r "
            "JOIN sa_article_review_objects o ON o.digest=r.digest WHERE r.owner_type=? AND r.owner_id=? "
            "AND o.state IN ('retained','sealed')", (owner_type, owner_id))}
        for sha, ref in closure.items():
            generation = _object_generation(conn, sha, _generation_checkpoint_id(sha))
            if generation is not None and not generation.unlinked:
                raise ValueError("review_object_state_unavailable")
            size = len(self.assets.read_blob(sha))
            if actual.get(sha) != ("blobs/sha256/" + sha, ref.kind, size):
                raise ValueError("review_reference_closure_missing")

    def get_result(self, dispatch_id: str) -> dict | None:
        _key(dispatch_id)
        with self._connection() as conn:
            row = conn.execute("SELECT result_sha256 FROM sa_article_review_units WHERE dispatch_id=?", (dispatch_id,)).fetchone()
        if row is None or row[0] is None:
            return None
        record, _, _, closure = self._result(dispatch_id, row[0])
        with self._connection() as conn:
            self._require_refs(conn, "unit", unit_owner_id(record.batch_id, record.unit_id), closure)
        return _dump(record)

    def save_dossier(self, cache_key: str, dossier: dict, *, pins: tuple[str, ...], now: datetime) -> None:
        _digest(cache_key)
        at = _time(now)
        record = _parse(DossierRecord, dossier)
        self._match(record)
        dependencies = _objects(record.dependencies)
        if type(pins) is not tuple or {_digest(sha) for sha in pins} != set(dependencies):
            raise ValueError("review_dependency_closure_mismatch")
        sha = self.assets.put_blob(_bytes(_dump(record)))
        closure = _objects((*record.dependencies, ObjectRef(digest=record.output_sha256, kind="output"),
                            ObjectRef(digest=sha, kind="dossier")))
        self.prepare_objects(tuple(_dump(ref) for ref in closure.values()))
        provenance = _bytes(_dump(record.provenance)).decode()
        usage = _bytes(_dump(record.usage)).decode()
        with self._connection(write=True) as conn:
            existing = conn.execute("SELECT output_sha256 FROM sa_article_review_dossiers WHERE cache_key=?", (cache_key,)).fetchone()
            if existing is not None and existing[0] != sha:
                raise ValueError("review_dossier_replay_conflict")
            conn.execute("INSERT INTO sa_article_review_dossiers VALUES (?,?,?,?,?,?,?) "
                "ON CONFLICT(cache_key) DO UPDATE SET last_authorized_use=excluded.last_authorized_use",
                (cache_key, record.article_id, record.source_version_sha256, sha, provenance, usage, at))
            self.pin(conn, owner_type="dossier", owner_id=cache_key, digests=tuple(closure))

    def get_dossier(self, cache_key: str) -> dict | None:
        _digest(cache_key)
        with self._connection() as conn:
            row = conn.execute("SELECT * FROM sa_article_review_dossiers WHERE cache_key=?", (cache_key,)).fetchone()
        if row is None:
            return None
        try:
            record = _parse(DossierRecord, _load(self.assets.read_blob(row["output_sha256"])))
            self._match(record)
            if (record.article_id, record.source_version_sha256, _bytes(_dump(record.provenance)).decode(),
                _bytes(_dump(record.usage)).decode()) != (row["article_id"], row["source_version_sha256"], row["provenance_json"], row["usage_json"]):
                return None
            closure = _objects((*record.dependencies, ObjectRef(digest=record.output_sha256, kind="output"),
                                ObjectRef(digest=row["output_sha256"], kind="dossier")))
            self.prepare_objects(tuple(_dump(ref) for ref in closure.values()))
            with self._connection() as conn:
                self._require_refs(conn, "dossier", cache_key, closure)
            return _dump(record)
        except ReviewAssetError as exc:
            if str(exc) != "review_integrity_failed":
                raise
            return None
        except (FileNotFoundError, ValueError):
            return None

    def get_receipt(self, batch_id: str, unit_id: str) -> dict | None:
        return self.get_receipts(((batch_id, unit_id),)).get((batch_id, unit_id))

    def get_receipts(self, keys: tuple[tuple[str, str], ...]) -> dict:
        """Read one scoped receipt set without opening a connection per unit."""
        if type(keys) is not tuple or len(keys) > _MAX_UNIT_OWNERS:
            raise ValueError("review_object_limit")
        for batch_id, unit_id in keys:
            _key(batch_id)
            _key(unit_id)
        found = {}
        with self._connection() as conn:
            for batch_id, unit_id in keys:
                row = conn.execute("SELECT r.receipt_id,r.profile_id,r.source_store_id,r.manifest_sha256,r.batch_id,r.unit_id,r.created_at "
                    "FROM sa_article_review_receipts r JOIN sa_article_review_batches b ON b.batch_id=r.batch_id "
                    "WHERE r.batch_id=? AND r.unit_id=? AND r.profile_id=? AND r.source_store_id=? AND r.manifest_sha256=b.manifest_sha256",
                    (batch_id, unit_id, self.identity.profile_id, self.identity.source_store_id)).fetchone()
                if row:
                    found[(batch_id, unit_id)] = _dump(_parse(ReceiptRecord, dict(row)))
        return found
