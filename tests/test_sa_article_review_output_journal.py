"""Large synthetic answers retain bounded receipts without inflating checkpoints."""

import asyncio
from copy import deepcopy
from hashlib import sha256
import json

import pytest

from src.sa import article_relationship_owner as owner
from src.sa import article_review_executor as execution
from src.sa import article_review_promotion as promotion
from src.sa import article_review_store as journal
from src.sa.article_body_capture import encode_capture
from src.sa.article_review_dossiers import validate_dossier
from src.sa.article_review_evidence import ResearchTarget, ReviewScope, RowSnapshot
from tests.test_sa_article_review_batches import batch_case, private_config
from tests.test_sa_article_review_decisions import relation
from tests.test_sa_article_review_executor import setup
from tests.test_sa_article_review_promotion import audited, target_assets, target_copy
from tests.test_sa_article_review_store import AT


MIB = 1048576
RECEIPT_LIMIT = 16 * MIB


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode()


def large_setup(case, monkeypatch, *, character='"', article_ids=("a000",)):
    conn = case[0]
    body = character * 4500
    capture = dict(schema_version=1, extractor_version=2,
        links=dict(observed=0, retained=0), images=dict(observed=0, retained=0), unsupported_embeds=0)
    conn.execute("UPDATE sa_articles SET body_markdown=?,body_capture_json=?",
                 (body, encode_capture(body, capture)))
    conn.commit()
    targets = tuple(ResearchTarget(level="market", target_key=f"market-{i}") for i in range(100))
    scope = ReviewScope(mode="articles", article_ids=article_ids, targets=targets)
    executor, fake, bid = setup(case, scope=scope, kind="background")
    original = fake.run
    sizes = []

    async def reply(*, route, request):
        response = await original(route=route, request=request)
        raw = response.raw_value
        if request["stage"] == "dossier":
            raw["claims"] = [dict(deepcopy(raw["claims"][0]), id=f"c{i}") for i in range(1, 65)]
            article = next(a for a in fake.packet.articles if a.article_id == raw["article_id"])
            fake.dossiers[article.article_id] = validate_dossier(raw, article=article,
                images=fake.images[article.article_id], generation=request["generation"])
        else:
            aid = json.loads(request["content"][0]["text"])["dossiers"][0]["article_id"]
            dossier = fake.dossiers[aid]
            raw["input_claim_inventory"] = [dict(article_id=aid, claim_ids=[c.id for c in dossier.claims],
                status="provided", source="host_input")]
            raw["abstentions"] = []
            raw["relations"] = [relation(dossier, target, kind="background") for target in targets]
            remaining = MIB - len(encoded(raw))
            assert 0 < remaining < 100 * 963
            for item in raw["relations"]:
                count = min(1000 - len(item["reason"]), remaining)
                item["reason"] += "x" * count
                remaining -= count
            assert remaining == 0
            sizes.append(len(encoded(raw)))
        return response.model_copy(update={"raw_json": encoded(raw).decode()})

    monkeypatch.setattr(fake, "run", reply)
    return executor, fake, bid, sizes


def latest_checkpoint(conn, bid):
    return conn.execute("SELECT checkpoint_id,state_json FROM sa_article_review_checkpoints "
        "WHERE checkpoint_id LIKE ? ORDER BY checkpoint_id DESC LIMIT 1", (f"exec-{bid}-%",)).fetchone()


def assert_compact(conn, bid, receipts):
    _, payload = latest_checkpoint(conn, bid)
    assert len(payload.encode()) < MIB
    value = json.loads(payload)
    assert "receipts" not in value
    assert len(value["receipt_refs"]) == len(receipts)
    for reference, receipt in zip(value["receipt_refs"], receipts):
        assert reference["receipt_id"] == receipt["receipt_id"]
        assert reference["receipt_sha256"] == sha256(encoded(receipt)).hexdigest()
        assert "before" not in reference and "after" not in reference


def test_large_record_helpers_require_explicit_bounded_allowance():
    value = dict(payload="x" * (3 * MIB))
    assert journal._load(journal._bytes(value)) == value
    with pytest.raises(ValueError, match="^review_record_too_large$"):
        journal._bytes(value, max_bytes=2 * MIB)
    with pytest.raises(ValueError, match="^review_record_too_large$"):
        journal._load(encoded(value), max_bytes=2 * MIB)
    data = journal._bytes(value, max_bytes=RECEIPT_LIMIT)
    assert journal._load(data, max_bytes=RECEIPT_LIMIT) == value
    oversized = dict(payload="x" * RECEIPT_LIMIT)
    with pytest.raises(ValueError, match="^review_record_too_large$"):
        journal._bytes(oversized, max_bytes=RECEIPT_LIMIT)
    with pytest.raises(ValueError, match="^review_record_too_large$"):
        journal._load(encoded(oversized), max_bytes=RECEIPT_LIMIT)


@pytest.mark.parametrize("character", ['"', "\\"])
def test_exact_mib_escaped_answer_applies_checkpoints_and_replays(batch_case, monkeypatch, character):
    executor, fake, bid, sizes = large_setup(batch_case, monkeypatch, character=character)
    report = asyncio.run(executor.run(bid))
    assert report["state"] == "completed" and not report["errors"]
    assert sizes == [MIB] and len(report["receipts"]) == 1
    receipt = report["receipts"][0]
    assert 2 * MIB < len(encoded(receipt)) < RECEIPT_LIMIT
    assert len(receipt["after"]) == 100
    assert_compact(batch_case[0], bid, report["receipts"])
    calls = tuple(fake.calls)
    before = list(batch_case[0].iterdump())
    assert execution.execution_state(batch_case[1], bid) == report
    assert asyncio.run(executor.run(bid)) == report
    assert tuple(fake.calls) == calls and list(batch_case[0].iterdump()) == before


def test_large_before_and_after_receipt_roundtrips_with_owner_replay(batch_case, monkeypatch):
    executor, _, bid = setup(batch_case)
    report = asyncio.run(executor.run(bid))
    receipt = owner.ApplyReceipt.model_validate_json(encoded(report["receipts"][0]))
    snapshot = RowSnapshot(table="sa_article_background_relations", key="synthetic-large-row",
        data_json=encoded(dict(paragraph_refs=encoded([dict(quote='"\\' * 225000)]).decode())).decode())
    large = receipt.model_copy(update={"before": (snapshot,), "after": (snapshot,)})
    assert 4 * MIB < len(encoded(large.model_dump(mode="json"))) < RECEIPT_LIMIT
    conn, store = batch_case[:2]
    saved = dict(conn.execute("SELECT * FROM sa_article_review_receipts WHERE receipt_id=?",
                             (receipt.receipt_id,)).fetchone())
    request_hash = json.loads(saved["approval_json"])["request_sha256"]
    with conn:
        conn.execute("DELETE FROM sa_article_review_receipts WHERE receipt_id=?", (receipt.receipt_id,))
        owner._save_receipt(conn, large, store.identity, saved["manifest_sha256"], request_hash, AT.isoformat())
    restored = owner._replay(conn, receipt.receipt_id, request_hash, batch_id=receipt.batch_id,
                            unit_id=receipt.unit_id, manifest=saved["manifest_sha256"])
    assert restored == large
    with pytest.raises(ValueError, match="^relationship_replay_conflict$"):
        owner._replay(conn, receipt.receipt_id, "0" * 64)
    oversized = large.model_copy(update={"after": (snapshot,) * 5})
    monkeypatch.setattr(owner, "RECEIPT_RECORD_BYTES", RECEIPT_LIMIT)
    with pytest.raises(ValueError, match="^review_record_too_large$"):
        owner._save_receipt(conn, oversized, store.identity, saved["manifest_sha256"], request_hash, AT.isoformat())


def test_multiple_large_receipts_keep_checkpoints_small_and_promotion_replayable(batch_case, tmp_path, monkeypatch):
    target, instance = target_copy(batch_case, tmp_path)
    try:
        executor, fake, bid, sizes = large_setup(batch_case, monkeypatch, article_ids=("a000", "a001"))
        # Copy article inputs, not a populated journal into an unbound asset root.
        target.executemany("UPDATE sa_articles SET body_markdown=?,body_capture_json=? WHERE article_id=?",
            batch_case[0].execute("SELECT body_markdown,body_capture_json,article_id FROM sa_articles"))
        assert target.execute("SELECT COUNT(*) FROM sa_article_review_objects").fetchone()[0] == 0
        report = asyncio.run(executor.run(bid))
        assert report["state"] == "completed" and not report["errors"]
        assert sizes == [MIB, MIB] and len(report["receipts"]) == 2
        assert_compact(batch_case[0], bid, report["receipts"])
        manifest, audit, approval = audited(batch_case, bid, instance)
        assert len(manifest.units) == 2
        assert all(len(unit.receipt.after) == 100 for unit in manifest.units)
        sealed = promotion.seal_audit(manifest=manifest, audit=audit, approval=approval)
        calls = tuple(fake.calls)
        assets = target_assets(target)
        receipts = promotion.promote_verified_results(target, sealed=sealed, assets=assets, now=AT)
        assert len(receipts) == 2 and all(len(receipt.after) == 100 for receipt in receipts)
        before = list(target.iterdump())
        assert promotion.promote_verified_results(target, sealed=sealed, assets=assets, now=AT) == receipts
        assert list(target.iterdump()) == before and tuple(fake.calls) == calls
        for conn in (batch_case[0], target):
            assert conn.execute("SELECT MAX(length(CAST(state_json AS BLOB))) "
                                "FROM sa_article_review_checkpoints").fetchone()[0] <= MIB
    finally:
        target.close()


@pytest.mark.parametrize("fault", ["digest", "missing", "payload", "identity", "cross_unit"])
def test_checkpoint_receipt_corruption_fails_closed_without_writes(batch_case, fault):
    executor, _, bid = setup(batch_case)
    report = asyncio.run(executor.run(bid))
    conn, store = batch_case[:2]
    checkpoint, encoded_state = latest_checkpoint(conn, bid)
    state = json.loads(encoded_state)
    reference = state["receipt_refs"][0]
    rid = report["receipts"][0]["receipt_id"]
    if fault == "digest":
        reference["receipt_sha256"] = "0" * 64
    elif fault == "missing":
        reference["receipt_id"] = "missing-receipt"
    elif fault == "cross_unit":
        reference["unit_id"] = "0" * 64
    elif fault == "payload":
        raw = json.loads(conn.execute("SELECT after_json FROM sa_article_review_receipts WHERE receipt_id=?", (rid,)).fetchone()[0])
        raw["receipt"]["reason"] = "tampered"
        conn.execute("UPDATE sa_article_review_receipts SET after_json=? WHERE receipt_id=?", (encoded(raw).decode(), rid))
    else:
        # Same-store identity still matches; the stored receipt must match its SQL owner too.
        raw = json.loads(conn.execute("SELECT after_json FROM sa_article_review_receipts WHERE receipt_id=?", (rid,)).fetchone()[0])
        raw["receipt"]["batch_id"] = "other-batch"
        reference["receipt_sha256"] = sha256(encoded(raw["receipt"])).hexdigest()
        conn.execute("UPDATE sa_article_review_receipts SET after_json=? WHERE receipt_id=?", (encoded(raw).decode(), rid))
    conn.execute("UPDATE sa_article_review_checkpoints SET state_json=? WHERE checkpoint_id=?",
                 (encoded(state).decode(), checkpoint))
    conn.commit()
    before = list(conn.iterdump())
    with pytest.raises(ValueError):
        execution.execution_state(store, bid)
    with pytest.raises(ValueError):
        execution._change(store, bid, AT, lambda value, current: value.update(state="completed"))
    assert list(conn.iterdump()) == before
