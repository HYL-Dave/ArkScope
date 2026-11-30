"""Uncapped Claude accounting with synthetic stores and no SDK execution."""

import asyncio
import pytest

from src.sa.article_review_route import review_generation, review_transport_controls
from src.sa.article_review_transport import ModelResult
from tests.test_sa_article_review_trial_entry import (
    build_stage, runner, setup_trial, validate_stage,
)
from tools.dev.sa_review_trial import contracts, controller


def build_budget_stage(route, inputs, dependencies):
    request = build_stage(route, inputs, dependencies)
    request["generation"] = review_generation(route, stage="dossier",
        max_output_tokens=128000, max_budget_usd=route.receipt.limits.max_budget_usd)
    return request


def trial_case(tmp_path, *, adapter="claude", budget=None, concurrency=1, **limits):
    def bounded(rows):
        row = next(row for row in rows if row["receipt"]["pairing"]["adapter"] == adapter)
        rows[:] = [row]
        row["receipt"]["limits"].update(max_budget_usd=budget, max_output_tokens=128000)
        if budget is None:
            row["claude_price_basis"] = None
        row.update(max_concurrency=concurrency, **limits)
        first = row["stages"][0]
        row["stages"] = [{**first, "id": sid, "max_output_tokens": 128000,
            "builder_sha256": contracts.callable_digest(build_budget_stage)} for sid in ("A1", "A2", "A3")]
    _, _, auth, ledger, contexts, _ = setup_trial(tmp_path, bounded, phase="real")
    return auth.rows[0], ledger, contexts


def response_transport(row, *, input_tokens=20, output_tokens=10, before=None, check_controls=False):
    transport = controller._transport(row.receipt.pairing.adapter)()
    async def run(*, route, request):
        assert request["generation"]["parameters"]["max_output_tokens"] == 128000
        if row.receipt.limits.max_budget_usd is None:
            assert "max_budget_usd" not in request["generation"]["parameters"]
        if check_controls:
            controls = review_transport_controls(route, request=request, supported_parameters=frozenset({"effort"}))
            assert controls == {"model": route.provenance.model, **request["generation"]["parameters"]}
        if before is not None:
            await before()
        return ModelResult(schema_version=1, raw_json='{"answer":"fixture"}',
            usage=dict(input_tokens=input_tokens, output_tokens=output_tokens,
                       image_tokens=None, cost_usd=None),
            provider_request_id="fixture", refusal=False, status="completed", provenance=route.provenance)
    transport.run = run
    return transport


async def execute(run, row, stage, **usage):
    return await run.run_stage(row.id, stage, inputs={"stage": "dossier"},
        build=build_budget_stage, validate=validate_stage, transport=response_transport(row, **usage))


@pytest.mark.parametrize("budget", [None, .2])
def test_claude_trial_admission_accepts_exact_controls_with_optional_budget(tmp_path, budget):
    row, ledger, contexts = trial_case(tmp_path, budget=budget)
    with runner(ledger, contexts, row=row.id) as run:
        assert asyncio.run(execute(run, row, "A1", check_controls=True))
        attempt = ledger.read()["grants"]["synthetic-grant"]["attempts"][row.id + "/A1"]
        assert attempt["status"] == "validated" and attempt["input_tokens"] == 20


@pytest.mark.parametrize("adapter,budget,accepted", [
    ("claude", None, True), ("claude", .2, False),
    ("openai_api", None, False), ("anthropic_api", None, False), ("chatgpt", None, False),
])
def test_only_uncapped_claude_accepts_usage_above_estimate_with_row_headroom(tmp_path, adapter, budget, accepted):
    row, ledger, contexts = trial_case(tmp_path, adapter=adapter, budget=budget)
    original = row.model_dump(mode="json")
    with runner(ledger, contexts, row=row.id) as run:
        if accepted:
            assert asyncio.run(execute(run, row, "A1", input_tokens=2_000_000, output_tokens=200000))
        else:
            with pytest.raises(ValueError, match="^trial_reservation_exceeded$"):
                asyncio.run(execute(run, row, "A1", input_tokens=2_000_000, output_tokens=400000))
        grant = ledger.read()["grants"]["synthetic-grant"]
        attempt = grant["attempts"][row.id + "/A1"]
        assert attempt["input_tokens"] == 2_000_000
        assert (attempt["evidence"] is not None) == accepted
        assert grant["authorization"]["rows"] == [original]
        assert grant["additions"] == []


@pytest.mark.parametrize("dimension,limit,first,second", [
    ("input_tokens", 2_500_000, 1_500_000, 1_000_001),
    ("output_tokens", 328000, 200000, 128001),
])
@pytest.mark.parametrize("unknown_first", [False, True])
def test_uncapped_claude_charges_actual_plus_unknown_reservations_against_row_totals(
        tmp_path, dimension, limit, first, second, unknown_first):
    row, ledger, contexts = trial_case(tmp_path, **{dimension: limit})
    if unknown_first:
        second = first + 1
        first = None
    with runner(ledger, contexts, row=row.id) as run:
        assert asyncio.run(execute(run, row, "A1", **{dimension: first}))
        run.preflight_budget(row.id, "A2")
        with pytest.raises(ValueError, match="^trial_reservation_exceeded$"):
            asyncio.run(execute(run, row, "A2", **{dimension: second}))
        grant = ledger.read()["grants"]["synthetic-grant"]
        assert grant["status"] == "closed" and grant["reason"] == "reservation_exceeded"
        assert controller._charge(grant, row.id, dimension) == limit + 1
        assert grant["attempts"][row.id + "/A1"][dimension] == first
        assert grant["attempts"][row.id + "/A2"][dimension] == second
        assert grant["attempts"][row.id + "/A2"]["evidence"] is None
        with pytest.raises(ValueError, match="^trial_closed$"):
            run.preflight_budget(row.id, "A3")
        assert len(grant["attempts"]) == 2 and not grant["additions"]


@pytest.mark.parametrize("dimension,limit", [("input_tokens", 999999), ("output_tokens", 127999)])
def test_uncapped_preflight_does_not_enlarge_insufficient_frozen_totals(tmp_path, monkeypatch, dimension, limit):
    row, ledger, contexts = trial_case(tmp_path, **{dimension: limit})
    def forbidden(*args, **kwargs):
        pytest.fail("budget preflight resolved credentials")
    monkeypatch.setattr(controller, "resolve_pair", forbidden)
    with runner(ledger, contexts, row=row.id) as run:
        with pytest.raises(ValueError, match="^trial_budget_paused$"):
            run.preflight_budget(row.id, "A1")
    grant = ledger.read()["grants"]["synthetic-grant"]
    assert grant["paused"] == dict(row_id=row.id, dimension=dimension, charged=0, limit=limit)
    assert grant["attempts"] == {} and grant["additions"] == []
    assert grant["authorization"]["rows"][0][dimension] == limit


@pytest.mark.parametrize("actual,exceeded", [(1_500_000, False), (1_500_001, True)])
def test_concurrent_uncapped_settlement_checks_totals_and_closes_in_same_ledger_write(
        tmp_path, monkeypatch, actual, exceeded):
    row, ledger, contexts = trial_case(tmp_path, concurrency=2, input_tokens=3_000_000)
    writes = []
    original_write = ledger._write
    def observe(state):
        grant = state["grants"]["synthetic-grant"]
        second = grant["attempts"].get(row.id + "/A2", {})
        if second.get("input_tokens") == actual:
            writes.append((grant["status"], second["status"]))
        return original_write(state)
    monkeypatch.setattr(ledger, "_write", observe)

    async def concurrent(run):
        both_started, release_second = asyncio.Event(), asyncio.Event()
        count = 0
        async def before(first):
            nonlocal count
            count += 1
            if count == 2:
                both_started.set()
            await both_started.wait()
            if not first:
                await release_second.wait()
        first = asyncio.create_task(execute(run, row, "A1", input_tokens=actual, before=lambda: before(True)))
        second = asyncio.create_task(execute(run, row, "A2", input_tokens=actual, before=lambda: before(False)))
        try:
            assert await asyncio.wait_for(first, 5)
            grant = ledger.read()["grants"]["synthetic-grant"]
            assert controller._charge(grant, row.id, "input_tokens") == actual + 1_000_000
            release_second.set()
            if exceeded:
                with pytest.raises(ValueError, match="^trial_reservation_exceeded$"):
                    await asyncio.wait_for(second, 5)
            else:
                assert await asyncio.wait_for(second, 5)
            grant = ledger.read()["grants"]["synthetic-grant"]
            assert controller._charge(grant, row.id, "input_tokens") == 2 * actual
            assert grant["authorization"]["rows"][0]["input_tokens"] == 3_000_000
            assert grant["additions"] == []
            assert writes[0] == (("closed", "interrupted") if exceeded else ("running", "validated"))
        finally:
            release_second.set()
            for task in (first, second):
                if not task.done():
                    task.cancel()
            await asyncio.gather(first, second, return_exceptions=True)

    with runner(ledger, contexts, row=row.id) as run:
        asyncio.run(concurrent(run))
