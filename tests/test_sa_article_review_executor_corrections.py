"""Retain recovery metadata without growing execution checkpoints per citation."""

import asyncio
import json

import pytest

from src.sa.article_review_diagnostics import MAX_CORRECTIONS, observe_correction
from src.sa.article_review_route import ReviewUnavailable
from tests.test_sa_article_review_batches import batch_case, private_config
from tests.test_sa_article_review_executor import api, setup
from tests.test_sa_article_review_uncapped_budget import uncapped_case
from tests.test_sa_article_review_batches import policy


@pytest.mark.parametrize("fail", [False, True])
def test_corrections_are_persisted_as_pinned_stage_blobs(batch_case, fail):
    executor, fake, bid = setup(batch_case)
    original = fake.run
    corrections = [dict(kind="citation_normalized", loc=f"claims.{i}.evidence.0.quote")
                   for i in range(MAX_CORRECTIONS)]

    async def corrected(**kwargs):
        response = await original(**kwargs)
        for correction in corrections:
            observe_correction(correction["kind"], tuple(correction["loc"].split(".")))
        if fail:
            raise ReviewUnavailable("review_result_invalid", detail="dossier_quote_mismatch")
        return response

    fake.run = corrected
    state = asyncio.run(executor.run(bid))
    store = batch_case[1]
    persisted = api().execution_state(store, bid)
    assert state == persisted
    steps = [step for step in persisted["steps"].values() if step.get("batch_id")]
    assert len(steps) == (1 if fail else 4)
    for step in steps:
        trace = step["delivery_corrections"]
        assert trace["count"] == MAX_CORRECTIONS
        retained = json.loads(store.assets.read_blob(trace["sha256"]))
        assert retained == dict(schema_version=1, corrections=corrections)
        with store._connection() as conn:
            assert conn.execute("SELECT 1 FROM sa_article_review_refs WHERE owner_type='batch' "
                                "AND owner_id=? AND digest=?", (step["batch_id"], trace["sha256"])).fetchone()
        assert not step.get("failure", {}).get("diagnostics", {}).get("corrections")
    assert "citation_normalized" not in json.dumps(persisted)
    assert len(json.dumps(persisted)) < 15000
    assert len(fake.calls) == (1 if fail else 4)


def test_uncorrected_results_do_not_create_correction_blobs(batch_case):
    executor, fake, bid = setup(batch_case)
    state = asyncio.run(executor.run(bid))
    assert state["state"] == "completed" and len(fake.calls) == 4
    assert all("delivery_corrections" not in step for step in state["steps"].values())


@pytest.mark.parametrize("transport_failed", [False, True])
@pytest.mark.parametrize("boundary", ["prepare", "pin"])
def test_correction_storage_failure_keeps_usage_and_stops_dispatch(
        batch_case, tmp_path, monkeypatch, transport_failed, boundary):
    case = uncapped_case(batch_case, tmp_path)
    executor, fake, bid = setup(case, selected_policy=policy())
    original = fake.run

    async def corrected(**kwargs):
        from src.sa.article_review_diagnostics import current_diagnostics
        from src.sa.article_review_route import ReviewUsage

        response = await original(**kwargs)
        usage = ReviewUsage(input_tokens=2_100_000, output_tokens=10, image_tokens=0, cost_usd=.3)
        observe_correction("citation_normalized", ("claims", 0, "evidence", 0, "quote"))
        if transport_failed:
            current_diagnostics().observe_usage(**usage.model_dump(mode="json"))
            raise ReviewUnavailable("review_result_invalid", detail="dossier_quote_mismatch")
        return response.model_copy(update={"usage": usage})

    operation = "_correction_ref" if boundary == "prepare" else "_pin_corrections"
    original_store = getattr(api(), operation)

    def unavailable(*args, **kwargs):
        if boundary == "prepare" and args[1] is None or boundary == "pin" and args[-1] is None:
            return original_store(*args, **kwargs)
        raise ValueError("synthetic correction storage failure")

    fake.run = corrected
    monkeypatch.setattr(api(), operation, unavailable)
    report = asyncio.run(executor.run(bid))
    assert report["state"] == "interrupted"
    assert len(fake.calls) == 1
    assert report["usage"]["input_tokens"] == 2_100_000
    assert report["usage"]["reserved_input_tokens"] == 0
    assert not report["receipts"]
