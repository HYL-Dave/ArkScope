"""A private asset namespace has exactly one writable journal owner."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import os
import sqlite3
from threading import Barrier

import pytest

from src.sa.article_review_assets import ReviewAssets
from src.sa.article_review_store import ReviewStore
from src.sa.article_review_reader import read_review_evidence
from tests.test_sa_article_review_store import AT, PROFILE, case, start
from tests.test_sa_article_review_batches import batch_case
from tests.test_sa_article_review_executor import setup
from tests.test_sa_article_review_promotion import api, audited, target_copy


def test_read_only_store_construction_does_not_create_asset_root(case):
    path, _, assets = case
    assert not assets.root.exists()
    ReviewStore(path, assets)
    assert not assets.root.exists()


@pytest.mark.parametrize("same_identity", [True, False])
def test_independent_database_cannot_share_claimed_asset_journal(case, tmp_path, same_identity):
    store, _, _ = start(case)
    other_path = tmp_path / "independent.db"
    other = sqlite3.connect(other_path)
    try:
        case[1].backup(other)
        if not same_identity:
            from tests.test_sa_article_review_schema import approval
            import json
            identity = "40000000-0000-4000-8000-000000000004"
            other.execute("UPDATE sa_article_review_identity SET target_instance_id=?,approval_json=?",
                (identity, json.dumps(approval(target_instance_id=identity))))
            other.commit()
        before = list(other.iterdump())
        with pytest.raises(ValueError, match="review_asset_journal_mismatch"):
            foreign = ReviewStore(other_path, ReviewAssets(store.assets.root, PROFILE))
            foreign.prepare_objects(())
        assert list(other.iterdump()) == before
        assert ReviewStore(case[0], ReviewAssets(store.assets.root, PROFILE)).identity == store.identity
    finally:
        other.close()


def test_promotion_copies_only_frozen_evidence_into_independent_root(batch_case, tmp_path, monkeypatch):
    target, instance = target_copy(batch_case, tmp_path)
    try:
        executor, fake, bid = setup(batch_case)
        assert asyncio.run(executor.run(bid))["state"] == "completed"
        manifest, audit, approval = audited(batch_case, bid, instance)
        sealed = api().seal_audit(manifest=manifest, audit=audit, approval=approval)
        destination = ReviewAssets(tmp_path / "target-assets" / PROFILE, PROFILE)
        assert not destination.root.exists()

        def forbidden(*args, **kwargs):
            raise AssertionError("frozen promotion must not acquire or infer")

        monkeypatch.setattr(fake, "run", forbidden)
        monkeypatch.setattr(executor, "image_preparer", forbidden)
        receipts = api().promote_verified_results(target, sealed=sealed, assets=destination, now=AT)
        assert len(receipts) == 1 and receipts[0].status == "applied"
        expected = {sha for unit in manifest.units for sha in (
            unit.input_sha256, unit.output_sha256, *(ref.digest for ref in unit.dependencies))}
        for digest in expected:
            assert destination.read_blob(digest) == batch_case[1].assets.read_blob(digest)
            source_path = batch_case[1].assets.root / "blobs" / "sha256" / digest
            target_path = destination.root / "blobs" / "sha256" / digest
            assert (source_path.stat().st_dev, source_path.stat().st_ino) != (
                target_path.stat().st_dev, target_path.stat().st_ino)
        assert api().promote_verified_results(target, sealed=sealed, assets=destination, now=AT) == receipts
    finally:
        target.close()


def test_shared_root_promotion_is_rejected_without_target_writes(batch_case, tmp_path):
    target, instance = target_copy(batch_case, tmp_path)
    try:
        executor, _, bid = setup(batch_case)
        asyncio.run(executor.run(bid))
        manifest, audit, approval = audited(batch_case, bid, instance)
        sealed = api().seal_audit(manifest=manifest, audit=audit, approval=approval)
        before = list(target.iterdump())
        with pytest.raises(ValueError, match="review_asset_journal_mismatch"):
            api().promote_verified_results(target, sealed=sealed, assets=batch_case[1].assets, now=AT)
        assert list(target.iterdump()) == before
    finally:
        target.close()


def test_source_gc_cannot_remove_promoted_target_evidence(batch_case, tmp_path):
    from src.sa.article_review_evidence import ResearchTarget, ReviewScope
    from tests.test_sa_article_relationship_owner import human
    from tests.test_sa_article_review_retention import expire
    target, instance = target_copy(batch_case, tmp_path)
    try:
        scope = ReviewScope(mode="articles", article_ids=("a000",),
            targets=(ResearchTarget(level="market", target_key="US"),))
        executor, _, bid = setup(batch_case, scope=scope, kind="background")
        source_result = asyncio.run(executor.run(bid))
        manifest, audit, approval = audited(batch_case, bid, instance)
        sealed = api().seal_audit(manifest=manifest, audit=audit, approval=approval)
        assets = ReviewAssets(tmp_path / "promoted-assets" / PROFILE, PROFILE)
        receipt = api().promote_verified_results(target, sealed=sealed, assets=assets, now=AT)[0]
        target_path = tmp_path / "target.db"
        before = read_review_evidence(target_path, decision_id=receipt.decision_ids[0], assets=assets)
        assert before["status"] == "ok"
        original = source_result["receipts"][0]
        human((batch_case[0], batch_case[1], scope.targets[0]), "revoke_background",
            background=(original["background_relation_ids"][0]["relation_id"],),
            decision_ids=original["decision_ids"])
        batch_case[0].execute("UPDATE sa_article_review_suppressions SET released_at=?", (AT.isoformat(),))
        batch_case[0].execute("UPDATE sa_article_review_batches SET state='completed',completed_at=?", (AT.isoformat(),))
        batch_case[0].commit()
        deleted = expire(batch_case[1], batch_case[0], AT + timedelta(days=45))["deleted"]
        assert manifest.units[0].output_sha256 in deleted
        assert read_review_evidence(target_path, decision_id=receipt.decision_ids[0], assets=assets) == before
    finally:
        target.close()


@pytest.mark.parametrize("damage", ["missing", "changed", "oversized", "symlink"])
def test_marker_damage_cannot_rebind_populated_journal(case, tmp_path, damage):
    store, _, _ = start(case)
    path = store.assets.root / "journal.json"
    outside = tmp_path / "outside"
    outside.write_bytes(b"outside fixture")
    if damage in {"missing", "symlink"}:
        path.unlink()
        if damage == "symlink":
            path.symlink_to(outside)
    else:
        path.write_bytes(b"x" * (4097 if damage == "oversized" else 20))
    before = list(case[1].iterdump())
    with pytest.raises((ValueError, OSError)):
        other = ReviewStore(case[0], ReviewAssets(store.assets.root, PROFILE))
        other.prepare_objects(())
    assert list(case[1].iterdump()) == before
    assert outside.read_bytes() == b"outside fixture"


def test_database_file_replacement_does_not_inherit_asset_authority(case, tmp_path):
    store, _, _ = start(case)
    replacement = tmp_path / "replacement.db"
    with sqlite3.connect(replacement) as conn:
        case[1].backup(conn)
    os.replace(replacement, case[0])
    with pytest.raises(ValueError, match="review_asset_journal_database_replaced"):
        store.prepare_objects(())
    with pytest.raises(ValueError, match="review_asset_journal_mismatch"):
        ReviewStore(case[0], store.assets)


def test_asset_journal_claim_is_atomic_across_database_copies(case, tmp_path):
    copy_path = tmp_path / "copy.db"
    with sqlite3.connect(copy_path) as conn:
        case[1].backup(conn)
    stores = [ReviewStore(path, ReviewAssets(case[2].root, PROFILE)) for path in (case[0], copy_path)]
    barrier = Barrier(2)

    def claim(store):
        barrier.wait()
        try:
            store.prepare_objects(())
            return "claimed"
        except ValueError as exc:
            return str(exc)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(claim, stores))
    assert sorted(results) == ["claimed", "review_asset_journal_mismatch"]
