"""Reference-aware retention on explicit disposable stores, never live cleanup."""

from datetime import timedelta, timezone
import importlib.util
import json
import os
import sqlite3
from uuid import uuid4

import pytest

from src.sa.article_review_assets import ReviewAssetError, ReviewAssets
from src.sa.article_review_process import process_identity
from src.sa.article_review_reader import read_review_evidence
from src.sa.article_review_store import ReviewStore, _bytes, _sha
from src.sa.article_review_evidence import ResearchTarget
from tests.test_sa_article_review_store import (
    AT, IDENTITY, PROFILE, SOURCE, PROVENANCE, USAGE, case, start, obj, auth,
)
from tests.test_sa_article_relationship_owner import current_case as relationship_case, apply, journal, human
from tests.sa_period_article_fixtures import article


def api():
    assert importlib.util.find_spec("src.sa.article_review_retention"), "missing Task22 lifecycle policy"
    from src.sa import article_review_retention
    return article_review_retention


def execution(conn, batch_id, state, *, revision=1, at=AT):
    manifest = conn.execute("SELECT manifest_sha256 FROM sa_article_review_batches WHERE batch_id=?",
                            (batch_id,)).fetchone()[0]
    conn.execute("INSERT INTO sa_article_review_checkpoints VALUES (?,?,?,?,?,?)",
        (f"exec-{batch_id}-{revision:08d}", PROFILE, SOURCE, manifest,
         json.dumps(dict(kind="execution_v2", revision=revision, steps={}, **state)), at.isoformat()))
    conn.commit()


def test_maintenance_barrier_serializes_writers_not_prepared_batches(case):
    store, batch, _ = start(case)
    with api().maintenance_barrier(store) as conn:
        assert conn.in_transaction
        assert conn.execute("SELECT state FROM sa_article_review_batches").fetchone()[0] == "prepared"
        other = sqlite3.connect(case[0], timeout=0, isolation_level=None)
        try:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                other.execute("BEGIN IMMEDIATE")
        finally:
            other.close()
    with store._connection(write=True):
        pass


@pytest.mark.parametrize("uncertain", [False, True])
def test_maintenance_barrier_refuses_active_or_uncertain_executor(case, uncertain):
    store, batch, _ = start(case)
    state = dict(state="ready", running=True, pid=os.getpid())
    if not uncertain:
        state["process_identity"] = process_identity("retention-test")
    execution(case[1], batch["batch_id"], state)
    with pytest.raises(ValueError, match="review_maintenance_executor_active"):
        with api().maintenance_barrier(store):
            pytest.fail("active executor admitted")


def test_maintenance_barrier_checks_only_latest_execution_claim(case):
    store, batch, _ = start(case)
    execution(case[1], batch["batch_id"], dict(state="ready", running=True, pid=os.getpid()))
    execution(case[1], batch["batch_id"], dict(state="completed", running=False, pid=None), revision=2)
    case[1].execute("UPDATE sa_article_review_batches SET state='running'")
    case[1].execute("UPDATE sa_article_review_units SET state='validated'")
    case[1].commit()
    with api().maintenance_barrier(store):
        pass


def test_maintenance_barrier_refuses_unaccounted_running_dispatch(case):
    store, batch, _ = start(case)
    store.claim_dispatch(batch["batch_id"], "unit-1", expected_state="queued")
    with pytest.raises(ValueError, match="review_maintenance_executor_active"):
        with api().maintenance_barrier(store):
            pytest.fail("unaccounted dispatch admitted")


def test_safe_unlink_is_idempotent_and_never_touches_other_files(case, tmp_path):
    assets = case[2]
    sha = assets.put_blob(b"unused local fixture")
    other = assets.put_blob(b"other retained local fixture")
    unlink = getattr(assets, "unlink_blob", None)
    assert callable(unlink), "GC requires checked FD-relative unlink"
    assert unlink(sha) is True
    assert unlink(sha) is False
    assert assets.read_blob(other) == b"other retained local fixture"
    with pytest.raises(ReviewAssetError):
        unlink("../outside")


@pytest.mark.parametrize("damage", ["symlink", "corrupt", "hardlink"])
def test_safe_unlink_fails_closed_on_untrusted_file(case, tmp_path, damage):
    assets = case[2]
    sha = assets.put_blob(b"fixture")
    path = assets.root / "blobs" / "sha256" / sha
    outside = tmp_path / "outside"
    outside.write_bytes(b"external fixture")
    outside.chmod(0o600)
    if damage == "symlink":
        path.unlink()
        path.symlink_to(outside)
    elif damage == "hardlink":
        os.link(path, tmp_path / "second-link")
    else:
        path.write_bytes(b"altered bytes")
    unlink = getattr(assets, "unlink_blob", None)
    assert callable(unlink), "GC requires checked FD-relative unlink"
    with pytest.raises((ReviewAssetError, OSError)):
        unlink(sha)
    assert path.exists()
    assert outside.read_bytes() == b"external fixture"


def cache(store, article_id="a000", *, at=AT, body=b"retained body"):
    with store._connection(write=True) as conn:
        if not conn.execute("SELECT 1 FROM sa_articles WHERE article_id=?", (article_id,)).fetchone():
            article(conn, article_id, "QXAT", "2026-10-15")
    dependency = obj(store.assets, body, "body")
    output = obj(store.assets, _bytes(dict(article_id=article_id, dossier="retained")), "output")
    record = dict(schema_version=1, **IDENTITY, article_id=article_id, source_version_sha256="b" * 64,
                  output_sha256=output["digest"], dependencies=[dependency], provenance=PROVENANCE, usage=USAGE)
    key = _sha(article_id.encode())
    store.save_dossier(key, record, pins=(dependency["digest"],), now=at)
    return key, record, dependency


def expire(store, conn, at, *, plan=None, article_ids=()):
    plan = plan or api().preview_review_expiry(conn, now=at, article_ids=article_ids)
    authorization = dict(schema_version=1, **IDENTITY, operation="expire_review_assets", actor="operator",
                         approved=True, approved_at=at.isoformat(), plan_sha256=plan.digest)
    return api().apply_review_expiry(store, plan=plan, now=at, authorization=authorization)


def test_exact_expiry_clocks_and_reference_protection(case):
    store = ReviewStore(case[0], case[2])
    key, record, body = cache(store)
    cutoff = AT + timedelta(days=30)
    before = list(case[1].iterdump())
    assert store.get_dossier(key) == record
    assert not api().preview_review_expiry(case[1], now=cutoff - timedelta(microseconds=1)).candidate_digests
    assert list(case[1].iterdump()) == before
    plan = api().preview_review_expiry(case[1], now=cutoff)
    assert body["digest"] in plan.candidate_digests
    item = next(item for item in plan.objects if item.digest == body["digest"])
    assert item.cutoff == cutoff.isoformat()
    result = expire(store, case[1], cutoff, plan=plan)
    assert body["digest"] in result["deleted"]
    assert store.get_dossier(key) is None
    row = case[1].execute("SELECT state,expires_at FROM sa_article_review_objects WHERE digest=?", (body["digest"],)).fetchone()
    assert tuple(row) == ("missing", cutoff.isoformat())
    assert not (store.assets.root / "blobs" / "sha256" / body["digest"]).exists()
    before = list(case[1].iterdump())
    expire(store, case[1], cutoff, plan=plan)
    assert list(case[1].iterdump()) == before


def test_authorized_reuse_and_shared_cache_owner_extend_only_their_clock(case):
    store = ReviewStore(case[0], case[2])
    key, record, body = cache(store)
    cache(store, "a001", at=AT + timedelta(days=1))
    at = AT + timedelta(days=30)
    plan = api().preview_review_expiry(case[1], now=at)
    assert body["digest"] not in plan.candidate_digests
    expire(store, case[1], at, plan=plan)
    assert store.assets.read_blob(body["digest"]) == b"retained body"
    assert store.get_dossier(key) is None
    key2 = _sha(b"a001")
    record2 = store.get_dossier(key2)
    store.save_dossier(key2, record2, pins=(body["digest"],), now=at)
    assert body["digest"] not in api().preview_review_expiry(case[1], now=at + timedelta(days=29)).candidate_digests
    assert body["digest"] in api().preview_review_expiry(case[1], now=at + timedelta(days=30)).candidate_digests


def test_known_failed_preparation_24h_but_unknown_orphans_ignore_mtime(case):
    store = ReviewStore(case[0], case[2])
    known = obj(store.assets, b"failed preparation", "body")
    unknown = obj(store.assets, b"never registered preparation", "body")
    other = ReviewStore(case[0], ReviewAssets(store.assets.root, PROFILE))
    other.prepare_objects((unknown,))
    path = store.assets.root / "blobs" / "sha256" / unknown["digest"]
    os.utime(path, (1, 1))
    api().record_review_preparation(store, reference_id="failed-prep", objects=(known,),
        article_ids=("a000",), outcome="failed", ended_at=AT)
    cutoff = AT + timedelta(hours=24)
    assert known["digest"] not in api().preview_review_expiry(case[1], now=cutoff - timedelta(microseconds=1)).candidate_digests
    assert known["digest"] in expire(store, case[1], cutoff)["deleted"]
    assert path.read_bytes() == b"never registered preparation"
    assert case[1].execute("SELECT 1 FROM sa_article_review_objects WHERE digest=?", (unknown["digest"],)).fetchone() is None
    with other._connection(write=True) as conn:
        other.pin(conn, owner_type="checkpoint", owner_id="failed-prep", digests=(unknown["digest"],))
    assert other.assets.read_blob(unknown["digest"]) == b"never registered preparation"


@pytest.mark.parametrize("purpose", ["save", "citation", "unresolved_correction"])
def test_explicit_reference_pins_and_released_evidence_30d(case, purpose):
    store = ReviewStore(case[0], case[2])
    _, _, body = cache(store)
    api().retain_review_reference(store, reference_id=purpose, purpose=purpose, article_ids=("a000",), now=AT)
    later = AT + timedelta(days=45)
    assert body["digest"] not in expire(store, case[1], later)["deleted"]
    api().release_review_reference(store, reference_id=purpose, now=later)
    assert body["digest"] not in api().preview_review_expiry(case[1], now=later + timedelta(days=30) - timedelta(microseconds=1)).candidate_digests
    assert body["digest"] in expire(store, case[1], later + timedelta(days=30))["deleted"]


def test_new_reference_between_preview_and_delete_wins(case):
    store = ReviewStore(case[0], case[2])
    _, _, body = cache(store)
    at = AT + timedelta(days=30)
    plan = api().preview_review_expiry(case[1], now=at)
    assert body["digest"] in plan.candidate_digests
    other = ReviewStore(case[0], ReviewAssets(store.assets.root, PROFILE))
    api().retain_review_reference(other, reference_id="new-citation", purpose="citation", article_ids=("a000",), now=at)
    report = expire(store, case[1], at, plan=plan)
    assert body["digest"] in report["deferred"]
    assert store.assets.read_blob(body["digest"]) == b"retained body"


def test_authorized_cache_reuse_between_preview_and_delete_wins(case):
    store = ReviewStore(case[0], case[2])
    key, record, body = cache(store)
    at = AT + timedelta(days=30)
    plan = api().preview_review_expiry(case[1], now=at)
    other = ReviewStore(case[0], ReviewAssets(store.assets.root, PROFILE))
    other.save_dossier(key, record, pins=(body["digest"],), now=at)
    report = expire(store, case[1], at, plan=plan)
    assert body["digest"] in report["deferred"]
    assert other.get_dossier(key) == record


@pytest.mark.parametrize("cross_instance", [False, True])
def test_prepared_metadata_cannot_resurrect_gc_tombstone(case, cross_instance):
    store = ReviewStore(case[0], case[2])
    _, _, body = cache(store)
    stale = ReviewStore(case[0], ReviewAssets(store.assets.root, PROFILE)) if cross_instance else store
    stale.prepare_objects((body,))
    case[1].execute("INSERT INTO sa_article_review_checkpoints VALUES (?,?,?,?,?,?)",
        ("pending-backup", PROFILE, SOURCE, body["digest"], '{"kind":"backup_pending_v1"}', AT.isoformat()))
    case[1].commit()
    assert body["digest"] in expire(store, case[1], AT + timedelta(days=30))["deleted"]
    with stale._connection(write=True) as conn:
        with pytest.raises(ValueError, match="review_object_state_unavailable|review_object_not_prepared|review_object_preparation_stale"):
            stale.pin(conn, owner_type="checkpoint", owner_id="pending-backup", digests=(body["digest"],))
    assert case[1].execute("SELECT state FROM sa_article_review_objects WHERE digest=?", (body["digest"],)).fetchone()[0] == "missing"


@pytest.mark.parametrize("cross_instance", [False, True])
@pytest.mark.parametrize("registered_before_prepare", [False, True])
def test_fresh_publication_after_gc_keeps_stale_preparations_fenced(case, cross_instance, registered_before_prepare):
    store = ReviewStore(case[0], case[2])
    body = obj(store.assets, b"retained body", "body")
    stale = ReviewStore(case[0], ReviewAssets(store.assets.root, PROFILE))
    if registered_before_prepare:
        cache(store)
    stale.prepare_objects((body,))
    if not registered_before_prepare:
        cache(store)
    at = AT + timedelta(days=30)
    assert body["digest"] in expire(store, case[1], at)["deleted"]
    fresh = ReviewStore(case[0], ReviewAssets(store.assets.root, PROFILE)) if cross_instance else store
    with pytest.raises(FileNotFoundError):
        fresh.prepare_objects((body,))
    assert fresh.assets.put_blob(b"retained body") == body["digest"]
    frozen = obj(fresh.assets, _bytes(dict(article_id="a001", body=body["digest"])), "input")
    manifest = dict(schema_version=1, **IDENTITY, units=[dict(schema_version=1, unit_id="fresh-unit",
        stage="comparison", input=frozen, dependencies=[body])])
    batch = fresh.create_batch(request_id="fresh-after-gc", manifest=manifest, authorization=auth(manifest))
    assert case[1].execute("SELECT state FROM sa_article_review_objects WHERE digest=?", (body["digest"],)).fetchone()[0] == "retained"
    before = list(case[1].iterdump())
    with stale._connection(write=True) as conn:
        with pytest.raises(ValueError, match="review_object_.*(unavailable|stale|prepared)"):
            stale.pin(conn, owner_type="batch", owner_id=batch["batch_id"], digests=(body["digest"],))
    assert list(case[1].iterdump()) == before

    first_generation = ReviewStore(case[0], ReviewAssets(store.assets.root, PROFILE))
    first_generation.prepare_objects((body,))
    case[1].execute("UPDATE sa_article_review_batches SET state='completed',completed_at=?", (at.isoformat(),))
    case[1].commit()
    assert body["digest"] in expire(store, case[1], at + timedelta(days=30))["deleted"]
    assert fresh.assets.put_blob(b"retained body") == body["digest"]
    cache(fresh, "a001", at=at + timedelta(days=30))
    with first_generation._connection(write=True) as conn:
        with pytest.raises(ValueError, match="review_object_.*(unavailable|stale|prepared)"):
            first_generation.pin(conn, owner_type="dossier", owner_id=_sha(b"a001"), digests=(body["digest"],))
    assert fresh.get_dossier(_sha(b"a001")) is not None


def test_preparation_during_pending_gc_never_pins_after_fresh_republication(case, tmp_path):
    store = ReviewStore(case[0], case[2])
    _, _, body = cache(store)
    path = store.assets.root / "blobs" / "sha256" / body["digest"]
    extra = tmp_path / "pending-unlink-link"
    os.link(path, extra)
    at = AT + timedelta(days=30)
    plan = api().preview_review_expiry(case[1], now=at)
    report = expire(store, case[1], at, plan=plan)
    assert report["errors"][body["digest"]] == "review_gc_unlink_failed"
    extra.unlink()
    pending = json.loads(case[1].execute("SELECT state_json FROM sa_article_review_checkpoints "
        "WHERE manifest_sha256=? AND state_json LIKE '%review_object_generation_v1%'",
        (body["digest"],)).fetchone()[0])
    assert pending["unlinked"] is False
    stale = ReviewStore(case[0], ReviewAssets(store.assets.root, PROFILE))
    try:
        stale.prepare_objects((body,))
    except ValueError as exc:
        assert str(exc) == "review_object_state_unavailable"

    assert body["digest"] in expire(store, case[1], at, plan=plan)["deleted"]
    fresh = ReviewStore(case[0], ReviewAssets(store.assets.root, PROFILE))
    assert fresh.assets.put_blob(b"retained body") == body["digest"]
    frozen = obj(fresh.assets, _bytes(dict(article_id="a001", body=body["digest"])), "input")
    manifest = dict(schema_version=1, **IDENTITY, units=[dict(schema_version=1, unit_id="fresh-unit",
        stage="comparison", input=frozen, dependencies=[body])])
    fresh.create_batch(request_id="fresh-after-pending-gc", manifest=manifest, authorization=auth(manifest))
    assert case[1].execute("SELECT state FROM sa_article_review_objects WHERE digest=?",
                          (body["digest"],)).fetchone()[0] == "retained"
    case[1].execute("INSERT INTO sa_article_review_checkpoints VALUES (?,?,?,?,?,?)",
        ("stale-owner", PROFILE, SOURCE, body["digest"], '{"kind":"backup_pending_v1"}', at.isoformat()))
    case[1].commit()
    before = list(case[1].iterdump())
    with stale._connection(write=True) as conn:
        with pytest.raises(ValueError, match="review_object_.*(unavailable|stale|prepared)"):
            stale.pin(conn, owner_type="checkpoint", owner_id="stale-owner", digests=(body["digest"],))
    assert list(case[1].iterdump()) == before


def hold_read_case(case, origin):
    conn, store, _ = case
    args = journal(case, kind="background")
    if origin == "suggestion":
        did = conn.execute("SELECT dispatch_id FROM sa_article_review_units WHERE batch_id=?",
                           (args["authorization"]["batch_id"],)).fetchone()[0]
    else:
        receipt = apply(case, **args)
        revoked = human(case, "revoke_background",
            background=(receipt.background_relation_ids[0].relation_id,), decision_ids=receipt.decision_ids)
        did = (revoked if origin == "human" else receipt).decision_ids[0]
    read_batch = conn.execute("SELECT batch_id FROM sa_article_review_decisions WHERE decision_id=?", (did,)).fetchone()
    conn.execute("UPDATE sa_article_review_batches SET state='completed',completed_at=?", (AT.isoformat(),))
    conn.commit()
    first = read_review_evidence(store.db_path, decision_id=did, assets=store.assets)
    assert first["status"] == "ok", first
    assert first["rows"][0]["kind"] == "paragraph"
    return did, read_batch[0] if read_batch else args["authorization"]["batch_id"], first["rows"]


@pytest.mark.parametrize("purpose", ["save", "citation", "unresolved_correction"])
@pytest.mark.parametrize("origin", ["model", "human", "suggestion"])
@pytest.mark.parametrize("scope", ["article", "batch"])
def test_explicit_hold_preserves_original_public_read_closure(relationship_case, purpose, origin, scope):
    conn, store, _ = relationship_case
    did, bid, expected = hold_read_case(relationship_case, origin)
    api().retain_review_reference(store, reference_id="read-hold", purpose=purpose,
                                 now=AT, **({"article_ids": ("a000",)} if scope == "article" else {"batch_ids": (bid,)}))
    conn.execute("UPDATE sa_article_review_suppressions SET released_at=?", ((AT + timedelta(days=1)).isoformat(),))
    conn.commit()
    later = AT + timedelta(days=45)
    expire(ReviewStore(store.db_path, ReviewAssets(store.assets.root, PROFILE)), conn, later)
    retained = read_review_evidence(store.db_path, decision_id=did, assets=store.assets)
    assert retained["status"] == "ok", retained
    assert retained["rows"] == expected
    api().release_review_reference(store, reference_id="read-hold", now=later)
    cutoff = later + timedelta(days=30)
    expire(store, conn, cutoff - timedelta(microseconds=1))
    assert read_review_evidence(store.db_path, decision_id=did, assets=store.assets)["status"] == "ok"
    expire(store, conn, cutoff)
    assert read_review_evidence(store.db_path, decision_id=did, assets=store.assets)["status"] == "unavailable"


def test_shared_read_holds_release_only_after_last_grace(relationship_case):
    conn, store, _ = relationship_case
    did, _, _ = hold_read_case(relationship_case, "human")
    for ref in ("first-save", "second-citation"):
        api().retain_review_reference(store, reference_id=ref, purpose="citation", article_ids=("a000",), now=AT)
    conn.execute("UPDATE sa_article_review_suppressions SET released_at=?", (AT.isoformat(),))
    conn.commit()
    api().release_review_reference(store, reference_id="first-save", now=AT + timedelta(days=45))
    expire(store, conn, AT + timedelta(days=75))
    assert read_review_evidence(store.db_path, decision_id=did, assets=store.assets)["status"] == "ok"
    api().release_review_reference(store, reference_id="second-citation", now=AT + timedelta(days=75))
    expire(store, conn, AT + timedelta(days=105) - timedelta(microseconds=1))
    assert read_review_evidence(store.db_path, decision_id=did, assets=store.assets)["status"] == "ok"
    expire(store, conn, AT + timedelta(days=105))
    assert read_review_evidence(store.db_path, decision_id=did, assets=store.assets)["status"] == "unavailable"


@pytest.mark.parametrize("race", [False, True])
@pytest.mark.parametrize("drift_kind", ["reference", "record"])
def test_hold_rejects_missing_original_refs_despite_shared_bytes(relationship_case, monkeypatch, race, drift_kind):
    conn, store, _ = relationship_case
    did, _, _ = hold_read_case(relationship_case, "model")
    digest = conn.execute("SELECT digest FROM sa_article_review_refs WHERE owner_type='decision' AND owner_id=?",
                          (did,)).fetchone()[0]
    other = ReviewStore(store.db_path, ReviewAssets(store.assets.root, PROFILE))

    def remove_original():
        with other._connection(write=True) as writer:
            if drift_kind == "reference":
                writer.execute("DELETE FROM sa_article_review_refs WHERE owner_type='decision' AND owner_id=? AND digest=?",
                               (did, digest))
            else:
                row = writer.execute("SELECT output_json FROM sa_article_review_decisions WHERE decision_id=?", (did,)).fetchone()
                output = json.loads(row[0])
                output["provenance"]["adapter_version"] = "changed-after-snapshot"
                payload = _bytes(output)
                writer.execute("UPDATE sa_article_review_decisions SET output_json=?,output_sha256=? WHERE decision_id=?",
                               (payload.decode(), _sha(payload) if race else "f" * 64, did))
        assert conn.execute("SELECT 1 FROM sa_article_review_refs WHERE digest=?", (digest,)).fetchone()
        assert store.assets.read_blob(digest)

    if race:
        prepare = store.prepare_objects

        def drift(objects):
            prepare(objects)
            remove_original()

        monkeypatch.setattr(store, "prepare_objects", drift)
    else:
        remove_original()
    with pytest.raises(ValueError, match="retention|evidence|reference"):
        api().retain_review_reference(store, reference_id="must-not-register", purpose="save", article_ids=("a000",), now=AT)
    assert not conn.execute("SELECT 1 FROM sa_article_review_checkpoints WHERE checkpoint_id='must-not-register'").fetchone()
    assert not conn.execute("SELECT 1 FROM sa_article_review_refs WHERE owner_type='checkpoint' AND owner_id='must-not-register'").fetchone()
    if drift_kind == "reference" or not race:
        assert read_review_evidence(store.db_path, decision_id=did, assets=store.assets)["status"] == "unavailable"


def test_legacy_hold_keeps_bytes_without_fabricating_read_authentication(relationship_case):
    conn, store, _ = relationship_case
    did, _, _ = hold_read_case(relationship_case, "model")
    objects = tuple(dict(r) for r in conn.execute("SELECT o.digest,o.kind FROM sa_article_review_refs r "
        "JOIN sa_article_review_objects o USING(digest) WHERE r.owner_type='decision' AND r.owner_id=?", (did,)))
    state = dict(kind="review_reference_v1", purpose="save", article_ids=["a000"], batch_ids=[], checkpoint_ids=[],
                 digests=sorted(r["digest"] for r in objects), created_at=AT.isoformat(), expires_at=None, released_at=None)
    api()._register_reference(store, "legacy-save", state, objects, AT)
    conn.execute("UPDATE sa_article_review_suppressions SET released_at=?", (AT.isoformat(),))
    conn.commit()
    later = AT + timedelta(days=45)
    expire(store, conn, later)
    assert all(store.assets.read_blob(r["digest"]) for r in objects)
    assert read_review_evidence(store.db_path, decision_id=did, assets=store.assets)["status"] == "unavailable"
    assert json.loads(conn.execute("SELECT state_json FROM sa_article_review_checkpoints WHERE checkpoint_id='legacy-save'")
                      .fetchone()[0]) == state
    api().release_review_reference(store, reference_id="legacy-save", now=later)
    assert {r["digest"] for r in objects} <= set(expire(store, conn, later + timedelta(days=30))["deleted"])


def test_read_hold_does_not_renew_promotion_authority_or_dossier_cache(relationship_case):
    conn, store, _ = relationship_case
    did, bid, _ = hold_read_case(relationship_case, "suggestion")
    key, _, _ = cache(store)
    sha = conn.execute("SELECT manifest_sha256 FROM sa_article_review_batches WHERE batch_id=?", (bid,)).fetchone()[0]
    conn.execute("INSERT INTO sa_article_review_checkpoints VALUES (?,?,?,?,?,?)", ("read-seal", PROFILE, SOURCE, sha,
        json.dumps(dict(kind="promotion_seal_v1", value=dict(manifest=dict(batch_id=bid)))), AT.isoformat()))
    conn.commit()
    store.prepare_objects((dict(digest=sha, kind="manifest"),))
    with store._connection(write=True) as writer:
        store.pin(writer, owner_type="checkpoint", owner_id="read-seal", digests=(sha,))
    api().retain_review_reference(store, reference_id="saved-read", purpose="save",
                                 article_ids=("a000",), batch_ids=(bid,), now=AT)
    cutoff = AT + timedelta(days=30)
    with pytest.raises(ValueError, match="review_promotion_expired"):
        api().require_promotion_retained(conn, checkpoint_id="read-seal", now=cutoff)
    assert bid in expire(store, conn, cutoff)["expired_batches"]
    assert store.get_dossier(key) is None
    assert read_review_evidence(store.db_path, decision_id=did, assets=store.assets)["status"] == "ok"
    with pytest.raises(ValueError, match="review_promotion_expired"):
        api().require_promotion_retained(conn, checkpoint_id="read-seal", now=cutoff)


def test_batch_read_hold_expires_in_article_scoped_gc(relationship_case):
    conn, store, _ = relationship_case
    did, bid, _ = hold_read_case(relationship_case, "suggestion")
    api().retain_review_reference(store, reference_id="batch-read-hold", purpose="save", batch_ids=(bid,), now=AT)
    later = AT + timedelta(days=45)
    expire(store, conn, later, article_ids=("a000",))
    assert read_review_evidence(store.db_path, decision_id=did, assets=store.assets)["status"] == "ok"
    objects = {r[0] for r in conn.execute("SELECT digest FROM sa_article_review_refs "
                                        "WHERE owner_type='checkpoint' AND owner_id='batch-read-hold'")}
    assert objects
    api().release_review_reference(store, reference_id="batch-read-hold", now=later)
    assert objects <= set(expire(store, conn, later + timedelta(days=30), article_ids=("a000",))["deleted"])


def test_read_hold_does_not_authenticate_later_journal_with_shared_bytes(relationship_case):
    conn, store, _ = relationship_case
    first, _, _ = hold_read_case(relationship_case, "suggestion")
    api().retain_review_reference(store, reference_id="first-journal-only", purpose="save", article_ids=("a000",), now=AT)
    args = journal(relationship_case, kind="incidental")
    later = conn.execute("SELECT dispatch_id FROM sa_article_review_units WHERE batch_id=?",
                         (args["authorization"]["batch_id"],)).fetchone()[0]
    assert read_review_evidence(store.db_path, decision_id=later, assets=store.assets)["status"] == "ok"
    conn.execute("UPDATE sa_article_review_batches SET state='completed',completed_at=?", (AT.isoformat(),))
    conn.commit()
    expire(store, conn, AT + timedelta(days=45))
    assert read_review_evidence(store.db_path, decision_id=first, assets=store.assets)["status"] == "ok"
    assert read_review_evidence(store.db_path, decision_id=later, assets=store.assets)["status"] == "unavailable"


def test_checkpoint_citation_preserves_authenticated_original_read_owners(relationship_case):
    conn, store, _ = relationship_case
    did, _, _ = hold_read_case(relationship_case, "human")
    api().retain_review_reference(store, reference_id="original-save", purpose="save", article_ids=("a000",), now=AT)
    api().retain_review_reference(store, reference_id="saved-citation", purpose="citation",
                                 checkpoint_ids=("original-save",), now=AT)
    conn.execute("UPDATE sa_article_review_suppressions SET released_at=?", (AT.isoformat(),))
    conn.commit()
    api().release_review_reference(store, reference_id="original-save", now=AT + timedelta(days=1))
    later = AT + timedelta(days=45)
    expire(store, conn, later)
    assert read_review_evidence(store.db_path, decision_id=did, assets=store.assets)["status"] == "ok"
    api().release_review_reference(store, reference_id="saved-citation", now=later)
    expire(store, conn, later + timedelta(days=30))
    assert read_review_evidence(store.db_path, decision_id=did, assets=store.assets)["status"] == "unavailable"


def test_checkpoint_shared_input_does_not_grant_original_read_ownership(relationship_case):
    conn, store, _ = relationship_case
    did, bid, _ = hold_read_case(relationship_case, "suggestion")
    sha = conn.execute("SELECT input_sha256 FROM sa_article_review_units WHERE batch_id=?", (bid,)).fetchone()[0]
    conn.execute("INSERT INTO sa_article_review_checkpoints VALUES (?,?,?,?,?,?)",
        ("digest-only-group", PROFILE, SOURCE, sha, '{"kind":"promotion_group_v1"}', AT.isoformat()))
    conn.commit()
    store.prepare_objects((dict(digest=sha, kind="input"),))
    with store._connection(write=True) as writer:
        store.pin(writer, owner_type="checkpoint", owner_id="digest-only-group", digests=(sha,))
    api().retain_review_reference(store, reference_id="digest-only-save", purpose="save",
                                 checkpoint_ids=("digest-only-group",), now=AT)
    expire(store, conn, AT + timedelta(days=45))
    assert store.assets.read_blob(sha)
    assert read_review_evidence(store.db_path, decision_id=did, assets=store.assets)["status"] == "unavailable"


def test_expired_dossier_index_allows_new_result_without_mutating_frozen_evidence(case):
    store = ReviewStore(case[0], case[2])
    key, old, body = cache(store)
    api().retain_review_reference(store, reference_id="old-citation", purpose="citation", article_ids=("a000",), now=AT)
    expire(store, case[1], AT + timedelta(days=30))
    assert store.get_dossier(key) is None
    output = obj(store.assets, b"new authorized dossier output", "output")
    new = dict(old, output_sha256=output["digest"])
    store.save_dossier(key, new, pins=(body["digest"],), now=AT + timedelta(days=31))
    assert store.get_dossier(key) == new
    assert store.assets.read_blob(old["output_sha256"])
    assert store.assets.read_blob(_sha(_bytes(old))) == _bytes(old)
    with pytest.raises(ValueError, match="review_dossier_replay_conflict"):
        store.save_dossier(key, old, pins=(body["digest"],), now=AT + timedelta(days=32))


def test_cache_owner_release_preserves_later_absolute_expiry_with_other_timezone(case):
    store = ReviewStore(case[0], case[2])
    _, _, body = cache(store)
    at = AT + timedelta(days=30)
    later = (at + timedelta(hours=1)).astimezone(timezone(timedelta(hours=-8)))
    case[1].execute("UPDATE sa_article_review_objects SET expires_at=? WHERE digest=?", (later.isoformat(), body["digest"]))
    case[1].commit()
    assert body["digest"] not in expire(store, case[1], at)["deleted"]
    assert body["digest"] not in api().preview_review_expiry(case[1], now=at).candidate_digests
    assert body["digest"] in expire(store, case[1], later)["deleted"]


@pytest.mark.parametrize("level,tier", [("market", "background"), ("portfolio", "incidental"),
                                       ("stock", "background"), ("stock", "incidental"),
                                       ("stock", "substantive_update")])
def test_active_contextual_evidence_outlives_closed_batch_without_human_suppression(relationship_case, level, tier):
    conn, store, stock = relationship_case
    scoped = conn, store, stock if level == "stock" else ResearchTarget(level=level, target_key="US")
    receipt = apply(scoped, **journal(scoped, kind=tier))
    evidence = set(json.loads(conn.execute("SELECT output_json FROM sa_article_review_decisions WHERE decision_id=?",
        (receipt.decision_ids[0],)).fetchone()[0])["evidence_digests"])
    conn.execute("UPDATE sa_article_review_batches SET state='completed',completed_at=?", (AT.isoformat(),))
    conn.commit()
    assert evidence
    assert not evidence.intersection(expire(store, conn, AT + timedelta(days=90))["deleted"])
    assert conn.execute("SELECT 1 FROM sa_article_review_refs WHERE owner_type='decision' AND owner_id=?",
                        (receipt.decision_ids[0],)).fetchone()


@pytest.mark.parametrize("level,tier", [("market", "background"), ("portfolio", "incidental"),
                                       ("stock", "background"), ("stock", "incidental")])
def test_contextual_relations_and_human_suppression_pin_evidence(relationship_case, level, tier):
    conn, store, stock = relationship_case
    target = stock if level == "stock" else ResearchTarget(level=level, target_key="US")
    scoped = conn, store, target
    receipt = apply(scoped, **journal(scoped, kind=tier))
    rid = receipt.background_relation_ids[0].relation_id
    closure = api().article_review_reference_closure(conn, article_ids=("a000",))
    assert {r["relation_id"] for r in closure["records"]["sa_article_background_relations"]} == {rid}
    evidence = set(json.loads(conn.execute("SELECT output_json FROM sa_article_review_decisions WHERE decision_id=?",
        (receipt.decision_ids[0],)).fetchone()[0])["evidence_digests"])
    assert evidence <= set(closure["required_digests"])
    human(scoped, "revoke_background", background=(rid,), decision_ids=receipt.decision_ids)
    conn.execute("UPDATE sa_article_review_batches SET state='completed',completed_at=?", (AT.isoformat(),))
    conn.commit()
    at = AT + timedelta(days=31)
    conn.execute("UPDATE sa_articles SET comments_count=900,detail_fetched_at=? WHERE article_id='a000'", (at.isoformat(),))
    conn.commit()
    closure = api().article_review_reference_closure(conn, article_ids=("a000",))
    assert closure["records"]["sa_article_review_suppressions"]
    assert evidence <= set(closure["required_digests"])
    assert not evidence.intersection(expire(store, conn, at)["deleted"])
    conn.execute("UPDATE sa_article_review_suppressions SET released_at=?", (at.isoformat(),))
    conn.commit()
    assert not evidence.intersection(api().preview_review_expiry(conn, now=at + timedelta(days=30) - timedelta(microseconds=1)).candidate_digests)
    assert evidence <= set(expire(store, conn, at + timedelta(days=30))["deleted"])


def test_scoped_closure_includes_sidecars_but_not_unrelated_cache(relationship_case):
    conn, store, _ = relationship_case
    receipt = apply(relationship_case, **journal(relationship_case))
    cache(store, "a001", body=b"unrelated article bytes")
    closure = api().article_review_reference_closure(conn, article_ids=("a000",))
    assert {r["model_decision_id"] for r in closure["records"]["sa_article_link_provenance"]} == set(receipt.decision_ids)
    assert all(r["article_id"] == "a000" for r in closure["records"]["sa_article_review_dossiers"])
    assert all(r["decision_id"] in receipt.decision_ids for r in closure["records"]["sa_article_review_decisions"])


def test_expired_promotion_requires_explicit_retention_even_before_gc(case):
    store, batch, _ = start(case)
    sha = batch["manifest_sha256"]
    case[1].execute("UPDATE sa_article_review_batches SET state='completed',completed_at=?", (AT.isoformat(),))
    value = dict(manifest=dict(batch_id=batch["batch_id"]), approval=dict(expires_at=(AT + timedelta(days=60)).isoformat()))
    case[1].execute("INSERT INTO sa_article_review_checkpoints VALUES (?,?,?,?,?,?)",
        ("seal", PROFILE, SOURCE, sha, json.dumps(dict(kind="promotion_seal_v1", value=value)), AT.isoformat()))
    case[1].commit()
    store.prepare_objects((dict(digest=sha, kind="manifest"),))
    with store._connection(write=True) as conn:
        store.pin(conn, owner_type="checkpoint", owner_id="seal", digests=(sha,))
    api().require_promotion_retained(case[1], checkpoint_id="seal", now=AT + timedelta(days=30) - timedelta(microseconds=1))
    with pytest.raises(ValueError, match="review_promotion_expired"):
        api().require_promotion_retained(case[1], checkpoint_id="seal", now=AT + timedelta(days=30))
    api().retain_review_reference(store, reference_id="retain-seal", purpose="promotion", checkpoint_ids=("seal",),
        now=AT + timedelta(days=29), expires_at=AT + timedelta(days=45))
    api().require_promotion_retained(case[1], checkpoint_id="seal", now=AT + timedelta(days=31))
    with pytest.raises(ValueError, match="review_promotion_expired"):
        api().require_promotion_retained(case[1], checkpoint_id="seal", now=AT + timedelta(days=45))


def test_later_seal_does_not_restart_batch_completion_clock(case):
    store, batch, _ = start(case)
    execution(case[1], batch["batch_id"], dict(state="completed", running=False, pid=None))
    sha = batch["manifest_sha256"]
    value = dict(manifest=dict(batch_id=batch["batch_id"]))
    case[1].execute("INSERT INTO sa_article_review_checkpoints VALUES (?,?,?,?,?,?)",
        ("later-seal", PROFILE, SOURCE, sha, json.dumps(dict(kind="promotion_seal_v1", value=value)),
         (AT + timedelta(days=20)).isoformat()))
    case[1].commit()
    store.prepare_objects((dict(digest=sha, kind="manifest"),))
    with store._connection(write=True) as conn:
        store.pin(conn, owner_type="checkpoint", owner_id="later-seal", digests=(sha,))
    with pytest.raises(ValueError, match="review_promotion_expired"):
        api().require_promotion_retained(case[1], checkpoint_id="later-seal", now=AT + timedelta(days=30))


def test_superseded_focus_does_not_protect_old_evidence_forever(relationship_case):
    from tests.sa_article_review_fixtures import add_trim_observations
    from src.sa.article_review_evidence import EventKey
    conn, store, target = relationship_case
    add_trim_observations(conn, lineage_id=70, dates=("2026-10-25",))
    receipt = apply(relationship_case, **journal(relationship_case))
    link_ids = tuple(r.link_id for r in receipt.stock_link_ids)
    article(conn, "a001", "QXAT", "2026-10-25")
    conn.execute("UPDATE sa_articles SET body_markdown=(SELECT body_markdown FROM sa_articles WHERE article_id='a000'), "
                 "body_capture_json=(SELECT body_capture_json FROM sa_articles WHERE article_id='a000') WHERE article_id='a001'")
    conn.commit()
    second_model = apply(relationship_case, **journal(relationship_case, article_id="a001",
        event=EventKey(lineage_id=70, period_id=target.period_id, role="update", event_anchor_date="2026-10-25")))
    first = human(relationship_case, "set_focus", stock=link_ids, decision_ids=receipt.decision_ids)
    second = human(relationship_case, "set_focus", article_id=None,
        stock=tuple(r.link_id for r in second_model.stock_link_ids), decision_ids=second_model.decision_ids)
    human(relationship_case, "reject_relationship", stock=link_ids, decision_ids=receipt.decision_ids)
    evidence = set(json.loads(conn.execute("SELECT output_json FROM sa_article_review_decisions WHERE decision_id=?",
        (first.decision_ids[0],)).fetchone()[0])["evidence_digests"])
    assert evidence
    active = set(json.loads(conn.execute("SELECT output_json FROM sa_article_review_decisions WHERE decision_id=?",
        (second.decision_ids[0],)).fetchone()[0])["evidence_digests"])
    shared, unique = evidence & active, evidence - active
    assert shared and unique
    conn.execute("UPDATE sa_article_review_suppressions SET released_at=?", (AT.isoformat(),))
    conn.execute("UPDATE sa_article_review_batches SET state='completed',completed_at=?", (AT.isoformat(),))
    conn.commit()
    assert conn.execute("SELECT explicit_none FROM sa_article_focus_overrides WHERE released_at IS NULL").fetchone()[0] == 1
    deleted = set(expire(store, conn, AT + timedelta(days=30))["deleted"])
    assert unique <= deleted
    assert not active & deleted
    assert not conn.execute("SELECT 1 FROM sa_article_review_refs WHERE owner_type='decision' AND owner_id=?",
                            (first.decision_ids[0],)).fetchone()
    assert conn.execute("SELECT 1 FROM sa_article_review_refs WHERE owner_type='decision' AND owner_id=?",
                        (second.decision_ids[0],)).fetchone()


def test_unlink_failure_retains_claim_and_cross_instance_resume_is_safe(case, tmp_path):
    store = ReviewStore(case[0], case[2])
    _, _, body = cache(store)
    path = store.assets.root / "blobs" / "sha256" / body["digest"]
    extra = tmp_path / "second-link"
    os.link(path, extra)
    at = AT + timedelta(days=30)
    plan = api().preview_review_expiry(case[1], now=at)
    report = expire(store, case[1], at, plan=plan)
    assert report["errors"][body["digest"]] == "review_gc_unlink_failed"
    assert path.exists()
    assert case[1].execute("SELECT state FROM sa_article_review_objects WHERE digest=?", (body["digest"],)).fetchone()[0] == "expired"
    extra.unlink()
    reopened = ReviewStore(case[0], ReviewAssets(store.assets.root, PROFILE))
    with pytest.raises(ValueError, match="review_object_state_unavailable"):
        reopened.prepare_objects((body,))
    generation_owner = case[1].execute("SELECT checkpoint_id FROM sa_article_review_checkpoints "
        "WHERE manifest_sha256=? AND state_json LIKE '%review_object_generation_v1%'", (body["digest"],)).fetchone()[0]
    with reopened._connection(write=True) as conn:
        with pytest.raises(ValueError, match="review_object_not_prepared"):
            reopened.pin(conn, owner_type="checkpoint", owner_id=generation_owner, digests=(body["digest"],))
    assert body["digest"] in expire(reopened, case[1], at, plan=plan)["deleted"]
    assert not path.exists()
    assert case[1].execute("SELECT state FROM sa_article_review_objects WHERE digest=?", (body["digest"],)).fetchone()[0] == "missing"


def test_unknown_checkpoint_owner_is_protected_for_backup(case):
    store = ReviewStore(case[0], case[2])
    _, _, body = cache(store)
    case[1].execute("INSERT INTO sa_article_review_checkpoints VALUES (?,?,?,?,?,?)",
        ("pending-backup", PROFILE, SOURCE, body["digest"], '{"kind":"backup_pending_v1"}', AT.isoformat()))
    case[1].commit()
    store.prepare_objects((body,))
    with store._connection(write=True) as conn:
        store.pin(conn, owner_type="checkpoint", owner_id="pending-backup", digests=(body["digest"],))
    closure = api().article_review_reference_closure(case[1], article_ids=())
    assert body["digest"] in closure["required_digests"]
    assert "unknown_owner:checkpoint:pending-backup" in closure["warnings"]
    assert body["digest"] not in expire(store, case[1], AT + timedelta(days=300))["deleted"]


def test_required_missing_evidence_is_reported_not_reconstructed(relationship_case):
    conn, store, _ = relationship_case
    receipt = apply(relationship_case, **journal(relationship_case, kind="background"))
    sha = conn.execute("SELECT digest FROM sa_article_review_refs WHERE owner_type='decision' AND owner_id=? LIMIT 1",
                       (receipt.decision_ids[0],)).fetchone()[0]
    conn.execute("UPDATE sa_article_review_objects SET state='missing' WHERE digest=?", (sha,))
    conn.commit()
    before = list(conn.iterdump())
    closure = api().article_review_reference_closure(conn, article_ids=("a000",))
    assert sha in closure["required_digests"]
    assert next(r for r in closure["objects"] if r["digest"] == sha)["state"] == "missing"
    assert list(conn.iterdump()) == before


@pytest.mark.parametrize("change", [{"approved": 1}, {"approved": False}, {"actor": "../bad"},
    {"plan_sha256": "f" * 64}, {"source_store_id": PROFILE}, {"extra": True}])
def test_expiry_authorization_is_exact_and_has_no_side_effects(case, change):
    store = ReviewStore(case[0], case[2])
    cache(store)
    at = AT + timedelta(days=30)
    plan = api().preview_review_expiry(case[1], now=at)
    authorization = dict(schema_version=1, **IDENTITY, operation="expire_review_assets", actor="operator",
                         approved=True, approved_at=at.isoformat(), plan_sha256=plan.digest)
    authorization.update(change)
    before = list(case[1].iterdump())
    with pytest.raises(ValueError):
        api().apply_review_expiry(store, plan=plan, now=at, authorization=authorization)
    assert list(case[1].iterdump()) == before


def test_expiry_disables_promotion_without_discarding_another_owners_bytes(case):
    store, batch, _ = start(case)
    sha = batch["manifest_sha256"]
    case[1].execute("UPDATE sa_article_review_batches SET state='completed',completed_at=?", (AT.isoformat(),))
    state = dict(kind="promotion_seal_v1", value=dict(manifest=dict(batch_id=batch["batch_id"])))
    case[1].execute("INSERT INTO sa_article_review_checkpoints VALUES (?,?,?,?,?,?)",
        ("seal", PROFILE, SOURCE, sha, json.dumps(state), AT.isoformat()))
    case[1].commit()
    store.prepare_objects((dict(digest=sha, kind="manifest"),))
    with store._connection(write=True) as conn:
        store.pin(conn, owner_type="checkpoint", owner_id="seal", digests=(sha,))
    api().retain_review_reference(store, reference_id="citation", purpose="citation", batch_ids=(batch["batch_id"],), now=AT)
    before_seal = case[1].execute("SELECT state_json FROM sa_article_review_checkpoints WHERE checkpoint_id='seal'").fetchone()[0]
    result = expire(store, case[1], AT + timedelta(days=30))
    assert batch["batch_id"] in result["expired_batches"]
    assert store.assets.read_blob(sha)
    assert case[1].execute("SELECT state_json FROM sa_article_review_checkpoints WHERE checkpoint_id='seal'").fetchone()[0] == before_seal
    with pytest.raises(ValueError, match="review_promotion_expired"):
        api().require_promotion_retained(case[1], checkpoint_id="seal", now=AT + timedelta(days=30))


def test_current_human_focus_retains_evidence_after_prior_relation_retires(relationship_case):
    conn, store, _ = relationship_case
    receipt = apply(relationship_case, **journal(relationship_case))
    lids = tuple(row.link_id for row in receipt.stock_link_ids)
    focus = human(relationship_case, "set_focus", stock=lids, decision_ids=receipt.decision_ids)
    human(relationship_case, "reject_relationship", stock=lids, decision_ids=receipt.decision_ids)
    conn.execute("UPDATE sa_article_review_suppressions SET released_at=?", (AT.isoformat(),))
    conn.execute("UPDATE sa_article_review_batches SET state='completed',completed_at=?", (AT.isoformat(),))
    conn.commit()
    evidence = set(json.loads(conn.execute("SELECT output_json FROM sa_article_review_decisions WHERE decision_id=?",
        (focus.decision_ids[0],)).fetchone()[0])["evidence_digests"])
    assert evidence
    assert not evidence.intersection(expire(store, conn, AT + timedelta(days=90))["deleted"])


def test_scoped_closure_follows_explicit_none_human_decision_ancestry(relationship_case):
    conn, _, target = relationship_case
    receipt = apply(relationship_case, **journal(relationship_case))
    focus = human(relationship_case, "set_focus", article_id=None,
        stock=tuple(row.link_id for row in receipt.stock_link_ids), decision_ids=receipt.decision_ids)
    closure = api().article_review_reference_closure(conn, article_ids=("a000",))
    assert set(focus.decision_ids) <= {r["decision_id"] for r in closure["records"]["sa_article_review_decisions"]}
    assert any(r["period_id"] == target.period_id and r["explicit_none"]
               for r in closure["records"]["sa_article_focus_overrides"])


@pytest.mark.parametrize("shared", [False, True])
def test_release_grace_survives_stale_cache_refs_without_prior_gc(case, shared):
    store = ReviewStore(case[0], case[2])
    _, _, body = cache(store)
    api().retain_review_reference(store, reference_id="citation", purpose="citation", article_ids=("a000",), now=AT)
    if shared:
        cache(store, "a001", at=AT + timedelta(days=40))
    api().release_review_reference(store, reference_id="citation", now=AT + timedelta(days=45))
    cutoff = AT + timedelta(days=75)
    assert body["digest"] not in api().preview_review_expiry(case[1], now=cutoff - timedelta(microseconds=1)).candidate_digests
    assert body["digest"] in expire(store, case[1], cutoff)["deleted"]


def test_large_inventory_hash_keeps_individual_record_bound(case):
    store = ReviewStore(case[0], case[2])
    _, _, body = cache(store)
    for index in range(24):
        state = dict(kind="backup_pending_v1", note="x" * 100_000)
        payload = _bytes(state)
        case[1].execute("INSERT INTO sa_article_review_checkpoints VALUES (?,?,?,?,?,?)",
            (f"backup-{index}", PROFILE, SOURCE, body["digest"], payload.decode(), AT.isoformat()))
    case[1].commit()
    plan = api().preview_review_expiry(case[1], now=AT + timedelta(days=30))
    value = plan.model_dump(mode="json")
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()
    assert len(encoded) > 2 * 1048576
    assert plan.digest == api().canonical_inventory_sha256(value) == _sha(encoded)
    with pytest.raises(ValueError, match="review_record_too_large"):
        _bytes(value, max_bytes=2 * 1048576)
