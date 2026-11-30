"""Same-result promotion between disposable, independently bound fixtures."""

import asyncio
from dataclasses import asdict
from datetime import timedelta
import importlib
from pathlib import Path
import sqlite3
from uuid import uuid4

import pytest

from src.sa.article_review_schema import bind_review_identity
from src.sa.article_review_assets import ReviewAssets
from src.sa.article_review_evidence import ReviewScope, ResearchTarget
from tests.test_sa_article_review_batches import batch_case, private_config, preview, policy
from tests.test_sa_article_review_executor import setup
from tests.test_sa_article_review_schema import approval
from tests.test_sa_article_review_store import AT, PROFILE, SOURCE
from tests.sa_period_article_fixtures import article, link
from src.sa.article_review_store import _bytes, _sha
from src.sa.article_body_capture import encode_capture
from src.sa.article_review_dossiers import ArticleDossier
from src.sa.article_review_batches import comparison_units
from src.sa.article_review_executor import _change


def api():
    assert importlib.util.find_spec("src.sa.article_review_promotion"), "missing frozen-result promotion"
    return importlib.import_module("src.sa.article_review_promotion")


def target_copy(case, tmp_path):
    path = tmp_path / "target.db"
    conn = sqlite3.connect(path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    case[0].backup(conn)
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("DELETE FROM sa_article_review_identity")
    instance = str(uuid4())
    bind_review_identity(conn, profile_id=PROFILE, source_store_id=SOURCE,
                        approval=approval(target_instance_id=instance))
    article(conn, "unrelated-allocation", "OTHER", "2010-01-01")
    conn.execute("INSERT INTO sa_pick_lineages(lineage_id,symbol_key,picked_date,created_at) VALUES (9999,'OTHER','2010-01-01','2010-01-01')")
    lid = link(conn, 9999, "unrelated-allocation", "update", "2026-10-01")
    conn.execute("UPDATE sa_pick_article_links SET link_id=1000,revoked_at='2026-01-01' WHERE link_id=?", (lid,))
    conn.commit()
    return conn, instance


def target_assets(conn):
    path = Path(next(row[2] for row in conn.execute("PRAGMA database_list") if row[1] == "main"))
    return ReviewAssets(path.with_suffix(".assets") / PROFILE, PROFILE)


def audited(case, batch_id, target_instance, *, persist=True, errors=0):
    manifest = api().build_audit_manifest(case[1], batch_id=batch_id)
    audit = api().AuditDecision(audit_id="opus-audit", actor="reviewer", manifest_sha256=manifest.digest,
        audited_units=tuple(u.unit_id for u in manifest.units), event_focus_errors=errors,
        membership_errors=0, acquisition_errors=0, contextual_errors=(), exceptions=(), observed_at=AT.isoformat())
    approval = api().PromotionApproval(approval_id="user-approval", actor="operator", manifest_sha256=manifest.digest,
        audit_sha256=audit.digest, target_instance_id=target_instance, approved_at=AT.isoformat(),
        expires_at=(AT + timedelta(hours=1)).isoformat())
    if persist:
        api().record_copy_audit(manifest=manifest, audit=audit)
        api().record_promotion_approval(manifest=manifest, audit=audit, approval=approval)
    return manifest, audit, approval


def test_promotion_uses_same_actions_no_network_or_model(batch_case, tmp_path, monkeypatch):
    target, instance = target_copy(batch_case, tmp_path)
    try:
        executor, fake, bid = setup(batch_case)
        report = asyncio.run(executor.run(bid))
        manifest, audit, approval = audited(batch_case, bid, instance)
        sealed = api().seal_audit(manifest=manifest, audit=audit, approval=approval)
        def forbidden(*args, **kwargs):
            raise AssertionError("promotion must not invoke models, images or rank candidates")
        monkeypatch.setattr(fake, "run", forbidden)
        monkeypatch.setattr(executor, "image_preparer", forbidden)
        monkeypatch.setattr("src.sa.holding_period_articles.plan_period_article_links", forbidden)
        receipts = api().promote_verified_results(target, sealed=sealed, assets=target_assets(target), now=AT)
        assert len(receipts) == 1 and receipts[0].status == "applied"
        assert receipts[0].stock_link_ids[0].link_id > 1000
        assert receipts[0].stock_link_ids[0].logical_id == report["receipts"][0]["stock_link_ids"][0]["logical_id"]
        assert api().promote_verified_results(target, sealed=sealed, assets=target_assets(target), now=AT + timedelta(minutes=1)) == receipts
        assert target.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not target.execute("PRAGMA foreign_key_check").fetchall()
    finally:
        target.close()


@pytest.mark.parametrize("approval_delay", [0, 20])
def test_default_promotion_expiry_is_independent_of_shared_evidence(batch_case, tmp_path, monkeypatch, approval_delay):
    target, instance = target_copy(batch_case, tmp_path)
    try:
        executor, fake, bid = setup(batch_case)
        assert asyncio.run(executor.run(bid))["state"] == "completed"
        manifest, audit, approval = audited(batch_case, bid, instance, persist=False)
        approval = approval.model_copy(update={
            "approved_at": (AT + timedelta(days=approval_delay)).isoformat(),
            "expires_at": (AT + timedelta(days=60)).isoformat()})
        api().record_copy_audit(manifest=manifest, audit=audit)
        api().record_promotion_approval(manifest=manifest, audit=audit, approval=approval)
        sealed = api().seal_audit(manifest=manifest, audit=audit, approval=approval)
        before = list(target.iterdump())

        def forbidden(*args, **kwargs):
            raise AssertionError("expired promotion cannot regenerate evidence")

        monkeypatch.setattr(fake, "run", forbidden)
        monkeypatch.setattr(executor, "image_preparer", forbidden)
        with pytest.raises(ValueError, match="^review_promotion_expired$"):
            api().promote_verified_results(target, sealed=sealed, assets=target_assets(target),
                                          now=AT + timedelta(days=30))
        assert list(target.iterdump()) == before
        assert batch_case[1].assets.read_blob(manifest.units[0].output_sha256)
    finally:
        target.close()


def test_audit_enumerates_unattempted_comparisons_from_frozen_packet(batch_case):
    scope = ReviewScope(mode="articles", article_ids=("a000", "a001"),
        targets=(ResearchTarget(level="market", target_key="US"),))
    executor, _, bid = setup(batch_case, scope=scope, kind="background")
    asyncio.run(executor.run(bid))
    absent = comparison_units(preview(batch_case, scope).packet)[1]
    def old_incomplete_state(state, conn):
        state["steps"].pop("comparison:" + absent)
        state["receipts"] = [r for r in state["receipts"] if r["unit_id"] != absent]
    _change(batch_case[1], bid, AT, old_incomplete_state)
    manifest = api().build_audit_manifest(batch_case[1], batch_id=bid)
    assert manifest.omitted_units == (("comparison:" + absent, "not_attempted"),)


def test_selected_event_replacement_audits_old_and_new_acquisition_sources(batch_case, tmp_path):
    wrong = link(batch_case[0], 70, "a001", "entry", "2026-10-15")
    batch_case[0].commit()
    target, instance = target_copy(batch_case, tmp_path)
    try:
        scope = batch_case[3].model_copy(update={"link_ids": (str(wrong),)})
        pre = preview(batch_case, scope)
        selected = policy().model_copy(update={"correction_enabled": True, "selected_link_ids": (wrong,),
            "before_images": pre.packet.selected_before_images})
        executor, fake, bid = setup(batch_case, scope=scope, selected_policy=selected)
        report = asyncio.run(executor.run(bid))
        assert report["state"] == "completed", report
        assert len(report["receipts"]) == 1
        assert report["receipts"][0]["revoked_stock_link_ids"] == [wrong]
        manifest, audit, approval = audited(batch_case, bid, instance)
        assert {"a000", "a001"} <= set(manifest.boundary_deltas["acquisition_source_changed"])
        sealed = api().seal_audit(manifest=manifest, audit=audit, approval=approval)
        receipt = api().promote_verified_results(target, sealed=sealed, assets=target_assets(target), now=AT)[0]
        assert receipt.revoked_stock_link_ids == (wrong,)
        assert target.execute("SELECT supersedes_link_id FROM sa_pick_article_links WHERE link_id=?",
            (receipt.stock_link_ids[0].link_id,)).fetchone()[0] == wrong
    finally:
        target.close()


@pytest.mark.parametrize("fault", ["self_asserted", "errors", "tampered", "expired", "target"])
def test_high_impact_error_or_tampered_approval_blocks_promotion(batch_case, tmp_path, fault):
    target, instance = target_copy(batch_case, tmp_path)
    try:
        executor, _, bid = setup(batch_case)
        asyncio.run(executor.run(bid))
        manifest, audit, approval = audited(batch_case, bid, instance, persist=fault != "self_asserted", errors=int(fault == "errors"))
        before = list(target.iterdump())
        with pytest.raises(ValueError):
            sealed = api().seal_audit(manifest=manifest, audit=audit, approval=approval)
            if fault == "tampered":
                sealed = sealed.model_copy(update={"manifest": manifest.model_copy(update={"policy_version": "forged"})})
            if fault == "target":
                sealed = sealed.model_copy(update={"approval": approval.model_copy(update={"target_instance_id": str(uuid4())})})
            api().promote_verified_results(target, sealed=sealed, assets=target_assets(target),
                now=AT + timedelta(hours=2) if fault == "expired" else AT)
        assert list(target.iterdump()) == before
    finally:
        target.close()


@pytest.mark.parametrize("drift", ["comments", "article"])
def test_relevant_drift_defers_group_but_comment_clock_does_not(batch_case, tmp_path, drift):
    target, instance = target_copy(batch_case, tmp_path)
    try:
        executor, _, bid = setup(batch_case)
        asyncio.run(executor.run(bid))
        manifest, audit, approval = audited(batch_case, bid, instance)
        sealed = api().seal_audit(manifest=manifest, audit=audit, approval=approval)
        target.execute("UPDATE sa_articles SET " + ("comments_count=999,updated_at='later'" if drift == "comments" else "title='changed'") + " WHERE article_id='a000'")
        receipts = api().promote_verified_results(target, sealed=sealed, assets=target_assets(target), now=AT)
        assert receipts[0].status == ("applied" if drift == "comments" else "audit_only")
        assert target.execute("SELECT COUNT(*) FROM sa_article_link_provenance").fetchone()[0] == (drift == "comments")
    finally:
        target.close()


@pytest.mark.parametrize("kind", ["background", "incidental"])
def test_background_promotion_preserves_targets_and_evidence(batch_case, tmp_path, kind):
    target, instance = target_copy(batch_case, tmp_path)
    try:
        scope = ReviewScope(mode="articles", article_ids=("a000",), targets=(ResearchTarget(level="market", target_key="US"),))
        executor, _, bid = setup(batch_case, scope=scope, kind=kind)
        original = asyncio.run(executor.run(bid))
        manifest, audit, approval = audited(batch_case, bid, instance)
        sealed = api().seal_audit(manifest=manifest, audit=audit, approval=approval)
        receipt = api().promote_verified_results(target, sealed=sealed, assets=target_assets(target), now=AT)[0]
        row = target.execute("SELECT * FROM sa_article_background_relations").fetchone()
        old = batch_case[0].execute("SELECT * FROM sa_article_background_relations").fetchone()
        assert row["relation_id"] != old["relation_id"]
        for name in ("target_key", "level", "tier", "source_version_sha256", "paragraph_refs", "image_version_refs"):
            assert row[name] == old[name]
        assert receipt.background_relation_ids[0].logical_id == original["receipts"][0]["background_relation_ids"][0]["logical_id"]
        assert not target.execute("SELECT 1 FROM sa_article_link_provenance").fetchall()
    finally:
        target.close()


@pytest.mark.parametrize("shared,same_market", [(True, False), (False, False), (False, True)],
                         ids=["shared-stock", "different-markets", "same-market"])
def test_drift_defers_entire_conflict_group_only(batch_case, tmp_path, shared, same_market):
    target, instance = target_copy(batch_case, tmp_path)
    try:
        us, eu = (ResearchTarget(level="market", target_key=t) for t in ("US", "EU"))
        targets = batch_case[3].targets if shared else (us, eu)
        scope = ReviewScope(mode="articles", article_ids=("a000", "a001"), targets=targets)
        executor, fake, bid = setup(batch_case, scope=scope, kind="background")
        fake.targets = {"a000": targets[0], "a001": targets[0] if shared or same_market else eu}
        assert asyncio.run(executor.run(bid))["state"] == "completed"
        manifest, audit, approval = audited(batch_case, bid, instance)
        assert len(manifest.groups) == (1 if shared else 2)
        sealed = api().seal_audit(manifest=manifest, audit=audit, approval=approval)
        target.execute("UPDATE sa_articles SET title='changed' WHERE article_id='a001'")
        receipts = api().promote_verified_results(target, sealed=sealed, assets=target_assets(target), now=AT)
        assert sum(r.status == "applied" for r in receipts) == (0 if shared else 1)
        assert target.execute("SELECT COUNT(*) FROM sa_article_background_relations").fetchone()[0] == (0 if shared else 1)
    finally:
        target.close()


def test_promotion_group_rolls_back_first_write_on_second_failure(batch_case, tmp_path, monkeypatch):
    target, instance = target_copy(batch_case, tmp_path)
    try:
        scope = ReviewScope(mode="articles", article_ids=("a000", "a001"),
            targets=batch_case[3].targets)
        executor, _, bid = setup(batch_case, scope=scope, kind="background")
        assert asyncio.run(executor.run(bid))["state"] == "completed"
        manifest, audit, approval = audited(batch_case, bid, instance)
        assert len(manifest.groups) == 1 and len(manifest.groups[0]) == 2
        sealed = api().seal_audit(manifest=manifest, audit=audit, approval=approval)
        from src.sa import article_relationship_owner as owner
        original, calls = owner._apply_review_unit, []
        def fail_second(*args, **kwargs):
            calls.append(kwargs["decision"].unit_id)
            if len(calls) == 2:
                raise ValueError("relationship_stale_before_image")
            return original(*args, **kwargs)
        monkeypatch.setattr(owner, "_apply_review_unit", fail_second)
        receipts = api().promote_verified_results(target, sealed=sealed, assets=target_assets(target), now=AT)
        assert len(calls) == 2 and all(r.status == "audit_only" for r in receipts)
        assert target.execute("SELECT COUNT(*) FROM sa_article_background_relations").fetchone()[0] == 0
        assert target.execute("SELECT COUNT(*) FROM sa_article_review_receipts").fetchone()[0] == 0
    finally:
        target.close()


def test_contextual_errors_require_enumerated_audit_exceptions(batch_case):
    scope = ReviewScope(mode="articles", article_ids=("a000",), targets=(ResearchTarget(level="market", target_key="US"),))
    executor, _, bid = setup(batch_case, scope=scope, kind="background")
    asyncio.run(executor.run(bid))
    manifest, audit, approval = audited(batch_case, bid, str(uuid4()), persist=False)
    unit = manifest.units[0]
    action = unit.actions[0]
    exception = api().ContextException(unit_id=unit.unit_id, action_sha256=_sha(_bytes(action)),
        target=action["relation"]["target"], error="minor context emphasis", disposition="accept_as_is",
        evidence_sha256=unit.output_sha256, zero_event_focus_effect=True, zero_membership_acquisition_effect=True)
    audit = audit.model_copy(update={"contextual_errors": (exception.action_sha256,)})
    approval = approval.model_copy(update={"audit_sha256": audit.digest})
    with pytest.raises(ValueError, match="enumerated"):
        api().seal_audit(manifest=manifest, audit=audit, approval=approval)
    audit = audit.model_copy(update={"exceptions": (exception,)})
    approval = approval.model_copy(update={"audit_sha256": audit.digest})
    api().record_copy_audit(manifest=manifest, audit=audit)
    api().record_promotion_approval(manifest=manifest, audit=audit, approval=approval)
    assert api().seal_audit(manifest=manifest, audit=audit, approval=approval)


def test_audit_records_and_refuses_unexpected_holding_boundary_changes(batch_case):
    executor, _, bid = setup(batch_case)
    asyncio.run(executor.run(bid))
    from src.sa.holding_period_store import load_projection
    projection = load_projection(batch_case[0])
    period = next(iter(projection.periods.values()))
    period["exit_date"] = "2026-10-18"
    batch_case[0].execute("UPDATE sa_portfolio_period_state SET projection_json=?", (api()._bytes(asdict(projection)).decode(),))
    batch_case[0].commit()
    manifest, audit, approval = audited(batch_case, bid, str(uuid4()))
    assert manifest.boundary_deltas["holdings_changed"]
    with pytest.raises(ValueError, match="audit_not_passed"):
        api().seal_audit(manifest=manifest, audit=audit, approval=approval)


def test_deferred_result_is_durable_not_silently_retried(batch_case, tmp_path):
    target, instance = target_copy(batch_case, tmp_path)
    try:
        executor, _, bid = setup(batch_case)
        asyncio.run(executor.run(bid))
        manifest, audit, approval = audited(batch_case, bid, instance)
        sealed = api().seal_audit(manifest=manifest, audit=audit, approval=approval)
        title = target.execute("SELECT title FROM sa_articles WHERE article_id='a000'").fetchone()[0]
        target.execute("UPDATE sa_articles SET title='changed' WHERE article_id='a000'")
        first = api().promote_verified_results(target, sealed=sealed, assets=target_assets(target), now=AT)
        assert first[0].status == "audit_only"
        target.execute("UPDATE sa_articles SET title=? WHERE article_id='a000'", (title,))
        assert api().promote_verified_results(target, sealed=sealed, assets=target_assets(target), now=AT) == first
        assert not target.execute("SELECT 1 FROM sa_article_link_provenance").fetchall()
    finally:
        target.close()


def test_promotion_pins_every_original_and_normalized_image(batch_case, tmp_path):
    conn = batch_case[0]
    body = conn.execute("SELECT body_markdown FROM sa_articles WHERE article_id='a000'").fetchone()[0]
    body += "\n\n![Revenue chart](https://static.seekingalpha.com/chart.png)\n"
    capture = dict(schema_version=1, extractor_version=2, links=dict(observed=0, retained=0),
        images=dict(observed=1, retained=1), unsupported_embeds=0)
    conn.execute("UPDATE sa_articles SET body_markdown=?,body_capture_json=? WHERE article_id='a000'", (body, encode_capture(body, capture)))
    conn.commit()
    target, instance = target_copy(batch_case, tmp_path)
    try:
        executor, _, bid = setup(batch_case)
        assert asyncio.run(executor.run(bid))["state"] == "completed"
        manifest, audit, approval = audited(batch_case, bid, instance)
        unit = manifest.units[0]
        dossier = next(ArticleDossier.model_validate_json(batch_case[1].assets.read_blob(r.digest))
            for r in unit.dependencies if r.kind == "dossier" and ArticleDossier.model_validate_json(
                batch_case[1].assets.read_blob(r.digest)).article_id == "a000")
        images = dossier.provenance.image_versions
        expected = {sha for image in images for sha in (image.blob_sha256, image.decoded_pixel_sha256)}
        assert expected and expected <= {r.digest for r in unit.dependencies}
        sealed = api().seal_audit(manifest=manifest, audit=audit, approval=approval)
        receipt = api().promote_verified_results(target, sealed=sealed, assets=target_assets(target), now=AT)[0]
        pinned = {r[0] for r in target.execute("SELECT digest FROM sa_article_review_refs WHERE owner_type='receipt' AND owner_id=?", (receipt.receipt_id,))}
        assert expected <= pinned
    finally:
        target.close()
