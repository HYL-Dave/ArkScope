"""Large valid mixed answers remain readable through relationship projection."""

import asyncio
from copy import deepcopy
import json

import pytest

from src.sa import article_review_decisions as comparison
from src.sa.article_body_capture import encode_capture
from src.sa.article_relationship_projection import relationship_projection
from src.sa.article_review_dossiers import validate_dossier
from src.sa.article_review_evidence import ResearchTarget
from src.sa.article_review_schema import RECEIPT_RECORD_BYTES
from src.sa.holding_period_store import load_projection
from tests.test_sa_article_review_batches import batch_case, private_config
from tests.test_sa_article_review_decisions import relation
from tests.test_sa_article_review_executor import setup


MIB = 1048576


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode()


@pytest.mark.parametrize("character", ['"', "\\"], ids=["quotes", "backslashes"])
def test_large_mixed_negative_receipt_survives_subsequent_projection(batch_case, monkeypatch, character):
    conn = batch_case[0]
    body = character * 4500
    capture = dict(schema_version=1, extractor_version=2,
        links=dict(observed=0, retained=0), images=dict(observed=0, retained=0), unsupported_embeds=0)
    conn.execute("DELETE FROM sa_articles WHERE article_id != 'a000'")
    conn.execute("UPDATE sa_articles SET body_markdown=?,body_capture_json=?",
                 (body, encode_capture(body, capture)))
    conn.commit()
    markets = tuple(ResearchTarget(level="market", target_key=f"market-{i}") for i in range(99))
    scope = batch_case[3].model_copy(update={"targets": (*batch_case[3].targets, *markets)})
    executor, fake, bid = setup(batch_case, scope=scope)
    original = fake.run
    sizes = []

    async def reply(*, route, request):
        response = await original(route=route, request=request)
        raw = response.raw_value
        if request["stage"] == "dossier":
            raw["claims"] = [dict(deepcopy(raw["claims"][0]), id=f"c{i}") for i in range(1, 65)]
            article = fake.packet.articles[0]
            fake.dossiers[article.article_id] = validate_dossier(raw, article=article,
                images=fake.images[article.article_id], generation=request["generation"])
        else:
            dossier = fake.dossiers["a000"]
            raw["input_claim_inventory"] = comparison.provided_claim_inventory((dossier,))
            raw["negative_stock_decisions"] = [{key: value for key, value in raw["relations"][0].items()
                                               if key not in {"relationship", "keypoints"}}]
            raw["relations"] = [relation(dossier, target, kind="background") for target in markets]
            raw["event_choice"]["selected_article_id"] = None
            raw["event_choice"]["alternatives"][0]["assessment"] = "not_supported"
            raw = comparison.ComparisonResult.model_validate_json(encoded(raw)).model_dump(mode="json")
            remaining = MIB - len(encoded(raw))
            assert 0 < remaining < 99 * 963
            for item in raw["relations"]:
                count = min(1000 - len(item["reason"]), remaining)
                item["reason"] += "x" * count
                remaining -= count
            assert remaining == 0 and len(encoded(raw)) == MIB
            checked = comparison.validate_comparison(raw, packet=fake.packet,
                unit_id=fake.packet.events[0].event_id, dossiers=(dossier,))
            assert len(checked.relations) == 99 and len(checked.negative_stock_decisions) == 1
            assert all(item.eligibility.outcome == "auto_eligible" for item in
                       (*checked.relations, *checked.negative_stock_decisions))
            sizes.append(len(encoded(raw)))
        return response.model_copy(update={"raw_json": encoded(raw).decode()})

    monkeypatch.setattr(fake, "run", reply)
    report = asyncio.run(executor.run(bid))
    assert report["state"] == "completed" and not report["errors"], report["errors"]
    assert sizes == [MIB] and len(report["receipts"]) == 1
    receipt = report["receipts"][0]
    assert 2 * MIB < len(encoded(receipt)) < RECEIPT_RECORD_BYTES
    stored = conn.execute("SELECT after_json FROM sa_article_review_receipts WHERE receipt_id=?",
                          (receipt["receipt_id"],)).fetchone()[0]
    assert 2 * MIB < len(stored.encode()) < RECEIPT_RECORD_BYTES
    suppression = dict(conn.execute("SELECT * FROM sa_article_review_suppressions").fetchone())
    assert suppression["blocks_stock_promotion"] == 1
    assert (suppression["role"], suppression["subtype"], suppression["event_id"]) == (
        "entry", "entry", fake.packet.events[0].event_id)
    calls = tuple(fake.calls)
    before = list(conn.iterdump())
    projected = relationship_projection(conn, projection=load_projection(conn))
    assert len(projected["background_relations"]) == 99
    assert projected["suppressions"] == (suppression,)
    assert projected["canonical_exclusions"] == {}  # No selected canonical entry was revoked.
    assert tuple(fake.calls) == calls == ("dossier", "comparison")
    assert list(conn.iterdump()) == before
