"""Reported costs survive a rejected answer; dispatch is still not retried."""

import asyncio

import pytest

from src.sa.article_review_diagnostics import current_diagnostics
from src.sa.article_review_route import ReviewUnavailable
from tests.test_sa_article_review_batches import batch_case, private_config
from tests.test_sa_article_review_executor import setup


@pytest.mark.parametrize("fault", (None, "missing_output", "invalid_output", "invalid_reasoning"))
def test_executor_accounts_observed_usage_even_when_answer_is_rejected(batch_case, fault):
    executor, fake, bid = setup(batch_case)
    calls = []
    partial = fault in {"missing_output", "invalid_output"}
    async def failed(**kwargs):
        calls.append(1)
        current_diagnostics().observe_usage(input_tokens=123,
            output_tokens=-1 if fault == "invalid_output" else None if partial else 45,
            cost_usd=None if partial else 0.02, reasoning_tokens=-1 if fault == "invalid_reasoning" else None)
        raise ReviewUnavailable("review_result_invalid", detail="delivery_quote_missing")
    fake.run = failed
    state = asyncio.run(executor.run(bid))
    assert calls == [1]
    assert state["state"] == "interrupted"
    assert state["usage"]["input_tokens"] == 123
    assert state["usage"]["reserved_input_tokens"] == 0
    assert state["usage"]["output_tokens"] == (0 if partial else 45)
    assert (state["usage"]["reserved_output_tokens"] > 0) is partial
    assert state["usage"]["known_cost_usd"] == (0 if partial else 0.02)
    assert state["steps"]["dossier:a000"]["failure"]["diagnostics"]["usage"]["input_tokens"] == 123
    if fault in {"invalid_output", "invalid_reasoning"}:
        assert state["steps"]["dossier:a000"]["failure"]["diagnostics"]["usage_status"] == "invalid"
    assert asyncio.run(executor.run(bid)) == state
    assert calls == [1]
