"""Pinned comparison results, separate from the next batch's write authority."""

from src.sa.article_review_assets import ReviewAssetError
from src.sa.article_review_decisions import ValidatedDecision, validate_comparison
from src.sa.article_review_fingerprints import comparison_key, reuse_generation, _generation
from src.sa.article_review_store import (
    Digest, Key, ObjectRef, ResultRecord, _Record, _bytes, _dump, _load, _objects, _parse, _sha, _time,
)


class ComparisonCacheEntry(_Record):
    cache_key: Digest
    article_ids: tuple[Key, ...]
    generation: dict
    record: ResultRecord
    raw_sha256: Digest


def reuse_info(source, current, output_sha256):
    return dict(source_sdk_package=source.get("sdk_package"),
        source_sdk_version=source.get("sdk_version"), current_sdk_version=current.get("sdk_version"),
        source_output_sha256=output_sha256)


def _key(packet, unit_id, dossiers, generation):
    return comparison_key(dict(packet=packet.model_dump(), unit_id=unit_id),
        dossier_hashes=tuple(_sha(_bytes(d.model_dump(mode="json"))) for d in dossiers), generation=generation)


def _owner(key):
    return _sha(_bytes(["comparison-cache-v1", key]))


def _row(store, key):
    with store._connection() as conn:
        value = conn.execute("SELECT * FROM sa_article_review_checkpoints WHERE checkpoint_id=?", (_owner(key),)).fetchone()
    return dict(value) if value else None


def _closure(entry, manifest):
    return _objects((*entry.record.dependencies,
        ObjectRef(digest=entry.record.output_sha256, kind="output"),
        ObjectRef(digest=entry.raw_sha256, kind="output"),
        ObjectRef(digest=manifest, kind="checkpoint")))


def cached_comparison(store, *, packet, unit_id, dossiers, generation):
    key = _key(packet, unit_id, dossiers, generation)
    row = _row(store, key)
    if row is None:
        return None
    try:
        state = _load(row["state_json"])
        entry = _parse(ComparisonCacheEntry, _load(store.assets.read_blob(row["manifest_sha256"])))
        store._match(entry.record)
        _generation(entry.generation)
        if (state.get("kind") != "comparison_cache_v1" or entry.cache_key != key
                or entry.record.unit_id != unit_id
                or list(entry.article_ids) != state.get("article_ids")
                or entry.article_ids != tuple(d.article_id for d in dossiers)
                or reuse_generation(entry.generation) != reuse_generation(generation)
                or row["profile_id"] != store.identity.profile_id
                or row["source_store_id"] != store.identity.source_store_id):
            return None
        for field, source in (("provider", "provider"), ("model", "model"),
                ("prompt_version", "prompt_version"), ("output_schema_version", "schema_version"),
                ("validator_version", "validator_version"), ("adapter_version", "adapter_version"),
                ("sdk_package", "sdk_package"), ("sdk_version", "sdk_version")):
            if getattr(entry.record.provenance, field) != entry.generation.get(source):
                return None
        refs = _closure(entry, row["manifest_sha256"])
        with store._connection() as conn:
            store._require_readonly_refs(conn, "checkpoint", _owner(key), refs)
        decision = ValidatedDecision.model_validate_json(store.assets.read_blob(entry.record.output_sha256))
        checked = validate_comparison(_load(store.assets.read_blob(entry.raw_sha256)),
            packet=packet, unit_id=unit_id, dossiers=dossiers)
        if checked != decision:
            return None
        return entry, decision, tuple(refs.values())
    except ReviewAssetError as exc:
        if str(exc) != "review_integrity_failed":
            raise
        return None
    except (ValueError, FileNotFoundError):
        return None


def save_comparison(store, *, packet, unit_id, dossiers, generation, raw, record, now):
    key = _key(packet, unit_id, dossiers, generation)
    previous = _row(store, key)
    if cached_comparison(store, packet=packet, unit_id=unit_id, dossiers=dossiers, generation=generation):
        return
    if store.get_result(record.dispatch_id) != record.model_dump(mode="json"):
        raise ValueError("review_comparison_cache_source_invalid")
    entry = ComparisonCacheEntry(cache_key=key, article_ids=tuple(d.article_id for d in dossiers),
        generation=_generation(generation), record=record, raw_sha256=store.assets.put_blob(_bytes(raw)))
    manifest = store.assets.put_blob(_bytes(entry.model_dump(mode="json")))
    refs = _closure(entry, manifest)
    store.prepare_objects(tuple(_dump(ref) for ref in refs.values()))
    state = dict(kind="comparison_cache_v1", article_ids=list(entry.article_ids), last_authorized_use=_time(now))
    owner = _owner(key)
    with store._connection(write=True) as conn:
        current = conn.execute("SELECT manifest_sha256 FROM sa_article_review_checkpoints WHERE checkpoint_id=?", (owner,)).fetchone()
        if (current[0] if current else None) != (previous["manifest_sha256"] if previous else None):
            return
        conn.execute("INSERT INTO sa_article_review_checkpoints VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(checkpoint_id) DO UPDATE SET manifest_sha256=excluded.manifest_sha256, "
            "state_json=excluded.state_json,sealed_at=excluded.sealed_at",
            (owner, store.identity.profile_id, store.identity.source_store_id, manifest, _bytes(state).decode(), _time(now)))
        store.replace_pins(conn, owner_type="checkpoint", owner_id=owner, digests=tuple(refs), now=now)


def touch_comparison(store, entry, *, now):
    key = entry.cache_key
    with store._connection(write=True) as conn:
        row = conn.execute("SELECT manifest_sha256,state_json FROM sa_article_review_checkpoints WHERE checkpoint_id=?", (_owner(key),)).fetchone()
        if row is None or row[0] != _sha(_bytes(entry.model_dump(mode="json"))):
            raise ValueError("review_comparison_cache_changed")
        state = _load(row[1])
        state["last_authorized_use"] = _time(now)
        conn.execute("UPDATE sa_article_review_checkpoints SET state_json=?,sealed_at=? WHERE checkpoint_id=?",
                     (_bytes(state).decode(), _time(now), _owner(key)))
