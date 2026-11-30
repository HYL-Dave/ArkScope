"""Production budget settlement over disposable batches and fake responses."""

import asyncio

import pytest

from src.sa.article_review_batches import load_batch_input
from src.sa.article_review_route import resolve_review_route
from tests.test_sa_article_review_batches import batch_case, policy, private_config
from tests.test_sa_article_review_executor import api, claude_case, setup


def uncapped_case(batch_case, tmp_path):
    case = claude_case(batch_case, tmp_path, budget=None)
    ctx = case[4]
    ctx["admission_records"][0]["limits"]["max_output_tokens"] = 128000
    return case[0], case[1], resolve_review_route(**ctx), case[3], ctx


def test_uncapped_executor_accounts_usage_over_estimate_without_altering_frozen_totals(batch_case, tmp_path):
    case = uncapped_case(batch_case, tmp_path)
    executor, fake, bid = setup(case, selected_policy=policy())
    root = load_batch_input(case[1], bid)
    original = fake.run
    async def continued(**kwargs):
        parameters = kwargs["request"]["generation"]["parameters"]
        assert parameters["max_output_tokens"] == 128000 and "max_budget_usd" not in parameters
        response = await original(**kwargs)
        return response.model_copy(update={"usage": response.usage.model_copy(update={
            "input_tokens": 2_000_000, "output_tokens": 200000})})
    fake.run = continued
    report = asyncio.run(executor.run(bid))
    assert report["state"] == "completed" and len(fake.calls) == 4
    assert report["usage"]["input_tokens"] == 8_000_000 and report["usage"]["output_tokens"] == 800000
    assert report["usage"]["reserved_input_tokens"] == report["usage"]["reserved_output_tokens"] == 0
    assert all(entry["reservation"]["input_tokens"] == 1_000_000
               and entry["reservation"]["output_tokens"] == 128000
               for entry in report["token_reservations"].values())
    assert load_batch_input(case[1], bid) == root
    assert not report.get("quota_additions")


@pytest.mark.parametrize("dimension,reserved", [("input_tokens", 1_000_000), ("output_tokens", 128000)])
@pytest.mark.parametrize("unknown_first", [False, True])
def test_reported_usage_does_not_discard_answers_or_invent_unknown_usage(
        batch_case, tmp_path, dimension, reserved, unknown_first):
    case = uncapped_case(batch_case, tmp_path)
    executor, fake, bid = setup(case)
    root = load_batch_input(case[1], bid)
    original = fake.run
    async def response(**kwargs):
        value = await original(**kwargs)
        observed = None if unknown_first and len(fake.calls) == 1 else reserved + 1
        return value.model_copy(update={"usage": value.usage.model_copy(update={dimension: observed})})
    fake.run = response
    report = asyncio.run(executor.run(bid))
    assert report["state"] == "completed" and len(fake.calls) == 4
    assert report["usage"][dimension] == (4 - int(unknown_first)) * (reserved + 1)
    assert report["usage"]["reserved_" + dimension] == (reserved if unknown_first else 0)
    assert load_batch_input(case[1], bid) == root
