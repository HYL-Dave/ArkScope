"""Explicit private checkpoints and authenticated historical evidence reads.

The source checkpoint row is a PREPARATION, not proof of a completed backup.
Only the external manifest seals verified SQLite backups and their asset closure.
Restore approval pins that manifest's hash into the new instance's binding; the
resulting locator authorizes reads of named old artifacts, never old writes.
No default database discovery, credential export, acquisition or model repair.
"""

from contextlib import contextmanager, closing
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import sqlite3
import stat
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import Field

from src.sqlite_backup import backup_connection
from src.sa.article_review_assets import ReviewAssets, _directories, _git, _path, _private
from src.sa.article_review_asset_journal import AssetJournal
from src.sa.article_review_schema import BindingApproval
from src.sa.article_review_retention import canonical_inventory_sha256
from src.sa.article_review_store import (
    Digest, IdentityRecord, Key, ObjectKind, ReviewStore, _Record, _bytes, _identity,
    _load, _sha, _time, unit_owner_id,
)

_PIN_PAGE_SIZE = 4096


class BackupAuthorization(IdentityRecord):
    operation: Literal["create_review_checkpoint"]
    approved: Literal[True]
    actor: Key
    capture_db_path: str
    profile_db_path: str
    destination: str


class RestoreAuthorization(IdentityRecord):
    """Approve a new instance, including invalidation of old dossier cache indexes."""
    operation: Literal["restore_review_checkpoint"]
    approved: Literal[True]
    actor: Key
    manifest_path: str
    expected_manifest_sha256: Digest
    destination_db: str
    destination_profile_db: str
    destination_asset_base: str


class _Object(_Record):
    digest: Digest
    kind: ObjectKind
    size: Annotated[int, Field(ge=0)]
    relative_path: str


class _Reference(_Record):
    owner_type: str
    owner_id: str
    digest: Digest


class _Core(IdentityRecord):
    kind: Literal["review_checkpoint_core_v1"] = "review_checkpoint_core_v1"
    checkpoint_id: Key
    created_at: str
    authorization: BackupAuthorization
    source_binding: BindingApproval
    ancestry_depth: Annotated[int, Field(ge=0, le=7)]
    # The serialized core keeps the existing overall byte limit. A backup can
    # span many per-request object sets; pin those sets in bounded pages.
    objects: tuple[_Object, ...]
    omitted_digests: tuple[Digest, ...]
    references: tuple[_Reference, ...]
    record_hashes: dict[str, tuple[Digest, ...]]
    inventory_sha256: Digest


class _Database(_Record):
    relative_path: str
    sha256: Digest
    size: Annotated[int, Field(gt=0)]
    user_version: int


class _Seal(IdentityRecord):
    kind: Literal["review_checkpoint_seal_v1"] = "review_checkpoint_seal_v1"
    status: Literal["sealed"] = "sealed"
    checkpoint_id: Key
    core_sha256: Digest
    databases: dict[Literal["capture", "profile"], _Database]


class _Locator(IdentityRecord):
    kind: Literal["review_restore_locator_v1"] = "review_restore_locator_v1"
    checkpoint_id: Key
    seal_sha256: Digest
    core_sha256: Digest
    authorization: RestoreAuthorization


@dataclass(frozen=True)
class CheckpointManifest:
    status: str
    manifest_path: Path
    manifest_sha256: str


def _need(condition, reason="review_checkpoint_invalid"):
    if not condition:
        raise ValueError(reason)


def _parse(cls, data):
    return cls.model_validate_json(_bytes(_load(data)))


def _json(record):
    return _bytes(record.model_dump(mode="json"))


def _ids(record):
    return {key: getattr(record, key) for key in ("profile_id", "source_store_id", "target_instance_id")}


def _approved(value, cls, paths):
    _need(type(value) is cls, "review_checkpoint_authorization_required")
    result = _parse(cls, _json(value))
    _need(value.approved is True, "review_checkpoint_authorization_required")
    for name, path in paths.items():
        _path(path)
        _need(str(path) == getattr(result, name), "review_checkpoint_authorization_mismatch")
    return result


@contextmanager
def _file(path, *, private=False):
    """Pin ancestors and the regular file; never follow a leaf symlink."""
    path = _path(path)
    with _directories(path.parent, path.parent if private else path) as chain:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC,
                     dir_fd=chain.entries[-1][1])
        try:
            info = os.fstat(fd)
            _need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "review_checkpoint_path_unsafe")
            if private:
                _private(info, directory=False)
            def check():
                chain.assert_current()
                current = os.stat(path.name, dir_fd=chain.entries[-1][1], follow_symlinks=False)
                _need((current.st_dev, current.st_ino) == (info.st_dev, info.st_ino),
                      "review_checkpoint_path_replaced")
            check()
            yield fd, check
            check()
        finally:
            os.close(fd)


def _digest_file(fd):
    digest, size, offset = hashlib.sha256(), 0, 0
    while data := os.pread(fd, 1048576, offset):
        digest.update(data)
        size += len(data)
        offset += len(data)
    return digest.hexdigest(), size


def _read_json(path):
    with _file(path, private=True) as (fd, check):
        data = os.pread(fd, 1048577, 0)
        _load(data)
        check()
        return data


def _absent(path):
    path = _path(path)
    with _directories(path.parent, path, missing_ok=True) as chain:
        _git(chain, path)
        if chain.entries[-1][0] == path.parent:
            try:
                os.stat(path.name, dir_fd=chain.entries[-1][1], follow_symlinks=False)
            except FileNotFoundError:
                return
            raise ValueError("review_checkpoint_destination_exists")


@contextmanager
def _new_directory(path):
    _absent(path)
    with _directories(path.parent, path, create=True) as parent:
        _git(parent, path)
        os.mkdir(path.name, 0o700, dir_fd=parent.entries[-1][1])
        os.fsync(parent.entries[-1][1])
        with _directories(path, path) as chain:
            yield chain
            chain.assert_current()


def _publish(path, data):
    with _directories(path.parent, path.parent, create=True) as chain:
        _git(chain, path)
        fd = os.open(path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600,
                     dir_fd=chain.entries[-1][1])
        try:
            with os.fdopen(os.dup(fd), "wb") as output:
                output.write(data)
                output.flush()
                os.fsync(output.fileno())
            chain.assert_current()
            _private(os.fstat(fd), directory=False)
            os.fsync(chain.entries[-1][1])
        finally:
            os.close(fd)


@contextmanager
def _database(path, *, write=False):
    with _file(path) as (_, check):
        # Use the original filename so SQLite sees its WAL. Ancestors and leaf
        # remain pinned and are checked before/after the snapshot transaction.
        with closing(sqlite3.connect(path.as_uri() + ("?mode=rw" if write else "?mode=ro"),
                                     uri=True, isolation_level=None, timeout=0)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys=ON")
            if not write:
                conn.execute("PRAGMA query_only=ON")
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            check()
            yield conn
            check()


def _integrity(conn):
    _need([r[0] for r in conn.execute("PRAGMA integrity_check")] == ["ok"], "review_checkpoint_database_corrupt")
    _need(not conn.execute("PRAGMA foreign_key_check").fetchall(), "review_checkpoint_database_corrupt")
    return conn.execute("PRAGMA user_version").fetchone()[0]


def _closure(conn):
    from src.sa.article_review_retention import article_review_reference_closure
    return {**article_review_reference_closure(conn, article_ids=()),
            "binding": _binding(conn).model_dump(mode="json")}


def _inventory(closure, *, own_id=None, core_sha=None):
    # Exclude only this preparation's changes when fencing the original view.
    refs = [r for r in closure["references"] if not (r["owner_type"] == "checkpoint" and r["owner_id"] == own_id)]
    records = {table: [r for r in rows if not (table == "sa_article_review_checkpoints" and r["checkpoint_id"] == own_id)]
               for table, rows in closure["records"].items()}
    required = set(closure["required_digests"]) - {core_sha}
    objects = [{k: o[k] for k in ("digest", "relative_path", "kind", "size")} for o in closure["objects"]
               if o["digest"] in required]
    _need({o["digest"] for o in objects} == required, "review_checkpoint_asset_missing")
    _need(all(o["state"] in {"retained", "sealed"} for o in closure["objects"] if o["digest"] in required),
          "review_checkpoint_asset_missing")
    for obj in objects:
        _need(obj["relative_path"] == "blobs/sha256/" + obj["digest"], "review_checkpoint_asset_path")
    return dict(identity=closure["identity"], binding=closure["binding"], objects=objects,
                omitted_digests=list(closure["omittable_digests"]), references=refs, records=records)


def _copy_database(conn, path):
    _absent(path)
    with _directories(path.parent, path.parent, create=True) as chain:
        _git(chain, path)
        backup_connection(conn, Path("/proc/self/fd") / str(chain.entries[-1][1]) / path.name)
        chain.assert_current()
        with _file(path, private=True) as (fd, check):
            os.fsync(fd)
            digest, size = _digest_file(fd)
            check()
        with _database(path) as copied:
            version = _integrity(copied)
        os.fsync(chain.entries[-1][1])
    return _Database(relative_path=path.name, sha256=digest, size=size, user_version=version)


def _pin_checkpoint(store, conn, checkpoint_id, digest, state, now, digests):
    conn.execute("INSERT INTO sa_article_review_checkpoints "
        "(checkpoint_id,profile_id,source_store_id,manifest_sha256,state_json,sealed_at) VALUES (?,?,?,?,?,?)",
        (checkpoint_id, store.identity.profile_id, store.identity.source_store_id, digest, _bytes(state).decode(), now))
    store.pin(conn, owner_type="checkpoint", owner_id=checkpoint_id, digests=tuple(digests))


def create_review_checkpoint(*, store: ReviewStore, profile_db_path: Path, destination: Path,
                             now: datetime, authorization: BackupAuthorization) -> CheckpointManifest:
    """Two-phase pin then fenced, WAL-safe copies. Failed preparations stay pinned."""
    from src.sa.article_review_retention import maintenance_barrier, require_quiescent_executions
    from src.sa.article_review_executor import ReviewExecutor
    from src.sa.article_review_execution_state import recovery_batches
    authorization = _approved(authorization, BackupAuthorization,
        dict(capture_db_path=store.db_path, profile_db_path=profile_db_path, destination=destination))
    _need(_ids(authorization) == _ids(store.identity), "review_checkpoint_authorization_mismatch")
    _need(profile_db_path != store.db_path, "review_checkpoint_paths_overlap")
    _absent(destination)
    timestamp = _time(now)
    # Freeze only already-quiescent private evidence. No dispatch or result recovery.
    with store._connection() as conn:
        require_quiescent_executions(conn)
        batches = recovery_batches(conn)
    owner = ReviewExecutor(store, assets=store.assets, image_preparer=None, transport=None, clock=lambda: now)
    for bid in batches:
        owner.recover_transport_archives(bid)
    with _database(profile_db_path) as profile:
        _integrity(profile)
    with store._connection() as conn:
        inventory = _inventory(_closure(conn))
        binding = _binding(conn)
        depth = len(tuple(_ancestry(conn, store.assets))) if binding.checkpoint_id.startswith("restore-") else 0
    checkpoint_id = "backup-" + uuid4().hex
    core = _Core(**_ids(store.identity), checkpoint_id=checkpoint_id, created_at=timestamp,
        authorization=authorization, source_binding=binding, ancestry_depth=depth,
        objects=tuple(_Object(**o) for o in inventory["objects"]),
        omitted_digests=tuple(inventory["omitted_digests"]),
        references=tuple(_Reference(**r) for r in inventory["references"]),
        record_hashes={table: tuple(canonical_inventory_sha256(r) for r in rows) for table, rows in inventory["records"].items()},
        inventory_sha256=canonical_inventory_sha256(inventory))
    core_bytes = _json(core)
    core_sha = store.assets.put_blob(core_bytes)
    metadata = (dict(digest=core_sha, kind="checkpoint"),) + tuple(dict(digest=o.digest, kind=o.kind) for o in core.objects)
    pages = tuple(metadata[i:i + _PIN_PAGE_SIZE] for i in range(0, len(metadata), _PIN_PAGE_SIZE))
    try:
        store.prepare_objects(pages[0])
    except FileNotFoundError:
        raise ValueError("review_checkpoint_asset_missing") from None
    with (_new_directory(destination) as directory, _file(store.db_path) as (_, capture_current),
          _file(profile_db_path) as (_, profile_current)):
        with maintenance_barrier(store) as conn:
            _need(canonical_inventory_sha256(_inventory(_closure(conn))) == core.inventory_sha256, "review_checkpoint_changed")
            _pin_checkpoint(store, conn, checkpoint_id, core_sha,
                dict(kind="review_checkpoint_preparation_v1", status="prepared", core_sha256=core_sha),
                timestamp, (o["digest"] for o in pages[0]))
        for page in pages[1:]:
            try:
                store.prepare_objects(page)
            except FileNotFoundError:
                raise ValueError("review_checkpoint_asset_missing") from None
            with maintenance_barrier(store) as conn:
                store.pin(conn, owner_type="checkpoint", owner_id=checkpoint_id,
                          digests=tuple(o["digest"] for o in page))
        with maintenance_barrier(store) as conn, _database(profile_db_path, write=True):
            current = _inventory(_closure(conn), own_id=checkpoint_id, core_sha=core_sha)
            _need(canonical_inventory_sha256(current) == core.inventory_sha256, "review_checkpoint_changed")
            with _database(store.db_path) as capture, _database(profile_db_path) as profile:
                _need(_identity(capture) == store.identity, "review_checkpoint_identity_mismatch")
                _integrity(capture)
                _integrity(profile)
                databases = dict(capture=_copy_database(capture, destination / "capture.sqlite3"),
                                 profile=_copy_database(profile, destination / "profile.sqlite3"))
            copied_assets = ReviewAssets(destination / "assets" / store.identity.profile_id, store.identity.profile_id)
            for obj in core.objects:
                try:
                    data = store.assets.read_blob(obj.digest)
                except FileNotFoundError:
                    raise ValueError("review_checkpoint_asset_missing") from None
                _need(len(data) == obj.size, "review_checkpoint_asset_corrupt")
                _need(copied_assets.put_blob(data) == obj.digest, "review_checkpoint_asset_corrupt")
            _need(copied_assets.put_blob(core_bytes) == core_sha)
            seal = _Seal(**_ids(store.identity), checkpoint_id=checkpoint_id, core_sha256=core_sha, databases=databases)
            directory.assert_current()
            raw = _json(seal)
            capture_current()
            profile_current()
            _publish(destination / "manifest.json", raw)
    return CheckpointManifest("sealed", destination / "manifest.json", _sha(raw))


def _check_core(seal, core):
    _need(_ids(core) == _ids(seal) == _ids(core.authorization) and core.checkpoint_id == seal.checkpoint_id)
    _need(_ids(core.source_binding) == _ids(core))
    _need(core.source_binding.checkpoint_id.startswith("restore-") == (core.ancestry_depth > 0))
    _need(set(seal.databases) == {"capture", "profile"})
    _need(len({o.digest for o in core.objects}) == len(core.objects))
    _need(all(o.relative_path == "blobs/sha256/" + o.digest for o in core.objects))
    present = {o.digest for o in core.objects}
    omitted = set(core.omitted_digests)
    _need(not present & omitted)
    _need(all(r.digest in present | omitted for r in core.references))


def _verify_bundle(manifest_path, authorization):
    raw = _read_json(manifest_path)
    _need(_sha(raw) == authorization.expected_manifest_sha256, "review_checkpoint_seal_mismatch")
    seal = _parse(_Seal, raw)
    _need(_ids(seal) == _ids(authorization), "review_checkpoint_identity_mismatch")
    assets = ReviewAssets(manifest_path.parent / "assets" / seal.profile_id, seal.profile_id)
    core_bytes = assets.read_blob(seal.core_sha256)
    core = _parse(_Core, core_bytes)
    _check_core(seal, core)
    for name, database in seal.databases.items():
        _need(database.relative_path == name + ".sqlite3", "review_checkpoint_database_path")
        path = manifest_path.parent / database.relative_path
        with _file(path, private=True) as (fd, check):
            _need(_digest_file(fd) == (database.sha256, database.size), "review_checkpoint_database_corrupt")
            check()
        with _database(path) as conn:
            _need(_integrity(conn) == database.user_version)
            if name == "capture":
                _need(_ids(_identity(conn)) == _ids(seal), "review_checkpoint_identity_mismatch")
                _need(_binding(conn) == core.source_binding, "review_checkpoint_binding_mismatch")
                prepared = conn.execute("SELECT manifest_sha256,state_json FROM sa_article_review_checkpoints WHERE checkpoint_id=?",
                                       (seal.checkpoint_id,)).fetchone()
                _need(prepared is not None and prepared[0] == seal.core_sha256)
                current = _inventory(_closure(conn), own_id=seal.checkpoint_id, core_sha=seal.core_sha256)
                _need(canonical_inventory_sha256(current) == core.inventory_sha256, "review_checkpoint_closure_mismatch")
    for obj in core.objects:
        _need(len(assets.read_blob(obj.digest)) == obj.size, "review_checkpoint_asset_corrupt")
    return raw, seal, core_bytes, core, assets


def restore_review_checkpoint(*, manifest_path: Path, destination_db: Path, destination_profile_db: Path,
                              destination_asset_base: Path, expected_profile_id: str,
                              authorization: RestoreAuthorization) -> dict:
    authorization = _approved(authorization, RestoreAuthorization, dict(manifest_path=manifest_path,
        destination_db=destination_db, destination_profile_db=destination_profile_db,
        destination_asset_base=destination_asset_base))
    _need(expected_profile_id == authorization.profile_id, "review_checkpoint_profile_mismatch")
    destinations = (destination_db, destination_profile_db, destination_asset_base)
    _need(all(a != b and not a.is_relative_to(b) and not b.is_relative_to(a)
              for i, a in enumerate(destinations) for b in destinations[i + 1:]), "review_checkpoint_paths_overlap")
    for path in destinations:
        _absent(path)
        _need(not path.is_relative_to(manifest_path.parent), "review_checkpoint_paths_overlap")
    try:
        raw, seal, core_bytes, core, assets = _verify_bundle(manifest_path, authorization)
    except (FileNotFoundError, KeyError, TypeError):
        raise ValueError("review_checkpoint_incomplete") from None
    new_identity = IdentityRecord(profile_id=seal.profile_id, source_store_id=seal.source_store_id,
                                  target_instance_id=str(uuid4()))
    checkpoint_id = "restore-" + uuid4().hex
    locator = _Locator(**_ids(new_identity), checkpoint_id=checkpoint_id, seal_sha256=_sha(raw),
                       core_sha256=seal.core_sha256, authorization=authorization)
    locator_bytes = _json(locator)
    with _new_directory(destination_asset_base):
        restored_assets = ReviewAssets(destination_asset_base / seal.profile_id, seal.profile_id)
        for obj in core.objects:
            data = assets.read_blob(obj.digest)
            _need(len(data) == obj.size and restored_assets.put_blob(data) == obj.digest)
        restored_assets.put_blob(core_bytes)
        seal_sha = restored_assets.put_blob(raw)
        locator_sha = restored_assets.put_blob(locator_bytes)
        for name, path in (("capture", destination_db), ("profile", destination_profile_db)):
            with _database(manifest_path.parent / seal.databases[name].relative_path) as conn:
                copied = _copy_database(conn, path)
                _need(copied.sha256 == seal.databases[name].sha256, "review_checkpoint_database_corrupt")
        restored_at = datetime.now(timezone.utc)
        now = _time(restored_at)
        approval = BindingApproval(schema_version=1, operation="bind_review_identity", **_ids(new_identity),
            source_schema_version=seal.databases["capture"].user_version,
            manifest_sha256=locator_sha, checkpoint_id=checkpoint_id,
            actor=authorization.actor, approved_at=now, migration_approved=True, binding_approved=True)
        with _database(destination_db, write=True) as conn:
            conn.execute("UPDATE sa_article_review_identity SET target_instance_id=?,approval_json=?,bound_at=? WHERE singleton=1",
                         (new_identity.target_instance_id, _json(approval).decode(), now))
            conn.commit()
        # Only this verified restore may claim a fresh root for a populated copy.
        AssetJournal(destination_db, restored_assets, new_identity.model_dump(mode="json")).claim()
        store = ReviewStore(destination_db, restored_assets)
        store.prepare_objects(tuple(dict(digest=sha, kind="checkpoint") for sha in (locator_sha, seal_sha, seal.core_sha256)))
        with store._connection(write=True) as conn:
            _pin_checkpoint(store, conn, checkpoint_id, locator_sha,
                dict(kind="review_restore_locator_v1", status="verified", seal_sha256=seal_sha),
                now, (locator_sha, seal_sha, seal.core_sha256))
            # Cache keys do not include instance identity. Keep frozen evidence
            # and checkpoint pins, but let newly authorized work refill indexes.
            for row in conn.execute("SELECT cache_key FROM sa_article_review_dossiers").fetchall():
                store.release(conn, owner_type="dossier", owner_id=row[0], now=restored_at)
            conn.execute("DELETE FROM sa_article_review_dossiers")
    return dict(identity=new_identity.model_dump(mode="json"), db_path=str(destination_db),
                profile_db_path=str(destination_profile_db), asset_root=str(restored_assets.root),
                checkpoint_id=checkpoint_id, manifest_sha256=seal_sha)


def _binding(conn):
    return _parse(BindingApproval, conn.execute(
        "SELECT approval_json FROM sa_article_review_identity WHERE singleton=1").fetchone()[0].encode())


def _covered(core, *, digest, owner_type, owner_id):
    _need(any(r.owner_type == owner_type and r.owner_id == owner_id and r.digest == digest for r in core.references))
    _need(digest in {o.digest for o in core.objects})


def _ancestry(conn, assets):
    """Each older binding is itself covered by the immediately newer seal."""
    current, approval, parent = _identity(conn), _binding(conn), None
    db_path = next(r[2] for r in conn.execute("PRAGMA database_list") if r[1] == "main")
    seen = set()
    for _ in range(8):
        _need(approval.manifest_sha256 not in seen, "review_restore_ancestry_invalid")
        seen.add(approval.manifest_sha256)
        row = conn.execute("SELECT * FROM sa_article_review_checkpoints WHERE checkpoint_id=?",
                           (approval.checkpoint_id,)).fetchone()
        _need(row is not None and row["manifest_sha256"] == approval.manifest_sha256, "review_restore_locator_unavailable")
        state = _load(row["state_json"].encode())
        _need(state.get("kind") == "review_restore_locator_v1" and state.get("status") == "verified")
        if parent:
            _need(canonical_inventory_sha256(dict(row)) in parent.record_hashes.get("sa_article_review_checkpoints", ()))
        def pinned(sha):
            if parent:
                _covered(parent, digest=sha, owner_type="checkpoint", owner_id=approval.checkpoint_id)
            meta = conn.execute("SELECT o.* FROM sa_article_review_refs r JOIN sa_article_review_objects o USING(digest) "
                "WHERE r.owner_type='checkpoint' AND r.owner_id=? AND r.digest=?", (approval.checkpoint_id, sha)).fetchone()
            _need(meta is not None and meta["state"] in {"retained", "sealed"}, "review_restore_locator_unavailable")
            data = assets.read_blob(sha)
            _need(len(data) == meta["size"], "review_restore_locator_unavailable")
            return data
        locator = _parse(_Locator, pinned(approval.manifest_sha256))
        _need(_ids(locator) == _ids(approval) and locator.checkpoint_id == approval.checkpoint_id)
        auth = locator.authorization
        if parent is None:
            _need(_ids(locator) == _ids(current) and auth.destination_db == db_path
                  and assets.root == Path(auth.destination_asset_base) / current.profile_id)
        else:
            _need(_ids(locator) == _ids(parent) and auth.destination_db == parent.authorization.capture_db_path
                  and auth.destination_profile_db == parent.authorization.profile_db_path)
        _need(auth.expected_manifest_sha256 == locator.seal_sha256 and approval.actor == auth.actor)
        seal = _parse(_Seal, pinned(locator.seal_sha256))
        core = _parse(_Core, pinned(locator.core_sha256))
        _need(locator.core_sha256 == seal.core_sha256 and _ids(auth) == _ids(seal))
        _check_core(seal, core)
        _need(current.profile_id == core.profile_id and current.source_store_id == core.source_store_id
              and locator.target_instance_id != core.target_instance_id)
        if parent:
            _need(parent.ancestry_depth == core.ancestry_depth + 1)
        yield core
        if core.ancestry_depth == 0:
            return
        approval, parent = core.source_binding, core
    raise ValueError("review_restore_ancestry_limit")


def authorize_historical_read(conn, *, assets: ReviewAssets, record: IdentityRecord,
                              digest: str, owner_type: str, owner_id: str) -> None:
    """Exact artifact/owner coverage at every sealed hop; never write authority."""
    if owner_type == "batch":
        table = "sa_article_review_batches"
        owner = conn.execute("SELECT * FROM sa_article_review_batches WHERE batch_id=?", (owner_id,)).fetchone()
    elif owner_type == "unit":
        table = "sa_article_review_units"
        owner = conn.execute("SELECT * FROM sa_article_review_units WHERE batch_id=? AND unit_id=?",
                             (record.batch_id, record.unit_id)).fetchone()
        _need(owner_id == unit_owner_id(record.batch_id, record.unit_id))
    else:
        raise ValueError("review_restore_locator_owner_invalid")
    _need(owner is not None)
    for core in _ancestry(conn, assets):
        _covered(core, digest=digest, owner_type=owner_type, owner_id=owner_id)
        _need(canonical_inventory_sha256(dict(owner)) in core.record_hashes.get(table, ()))
        if _ids(record) == _ids(core):
            return
    raise ValueError("review_restore_artifact_not_covered")
