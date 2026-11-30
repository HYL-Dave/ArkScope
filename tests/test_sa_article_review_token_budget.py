"""Token reservation assurance; synthetic prices never authorize live calls."""

from datetime import date
import importlib
import json
from types import SimpleNamespace

import pytest


def api():
    assert importlib.util.find_spec("src.sa.article_review_budget"), "missing token budget policy"
    return importlib.import_module("src.sa.article_review_budget")


def route(adapter="openai_api", model="gpt-6-luna", budget=None):
    return SimpleNamespace(provenance=SimpleNamespace(adapter=adapter, model=model,
        provider="anthropic" if adapter in {"claude", "anthropic_api"} else "openai"),
        receipt=SimpleNamespace(limits=SimpleNamespace(max_budget_usd=budget)))


def basis(**changes):
    values = dict(provider="anthropic", model="claude-sonnet-5-5", source="fixture:prices-not-live",
        as_of="2026-10-21", method="synthetic minima including cache/image/reasoning categories",
        input_usd_per_million_tokens_min=0.25, output_usd_per_million_tokens_min=2.0)
    values.update(changes)
    return api().ClaudePriceBasis.model_validate_json(json.dumps(values))


@pytest.mark.parametrize("adapter,model,want", [
    ("openai_api", "gpt-6-luna", 1_050_000),
    ("chatgpt", "gpt-6-luna", 1_050_000),
    ("anthropic_api", "claude-sonnet-5-5", 1_000_000),
])
def test_single_request_reserves_entire_exact_model_context_including_images(adapter, model, want):
    result = api().token_reservation(route(adapter, model), max_output_tokens=8192)
    assert result.input_tokens == want and result.output_tokens == 8192
    assert result.assurance == ("APPROXIMATE" if adapter == "chatgpt" else "CONSERVATIVE")
    assert result.method == ("registry_context_limit_plus_requested_output_siwc_no_server_output_cap"
                             if adapter == "chatgpt" else "registry_context_limit_plus_requested_output")


@pytest.mark.parametrize("model", ["gpt-6-luna", "gpt-6.1-sol"])
@pytest.mark.parametrize("output", [1, 8192, 128000])
def test_chatgpt_siwc_reserves_requested_tokens_without_claiming_a_server_output_cap(model, output):
    result = api().token_reservation(route("chatgpt", model), max_output_tokens=output)
    assert result.input_tokens == 1_050_000 and result.output_tokens == output
    assert result.assurance == "APPROXIMATE"
    assert result.method == "registry_context_limit_plus_requested_output_siwc_no_server_output_cap"
    assert api().TokenReservation.model_validate_json(result.model_dump_json()) == result


@pytest.mark.parametrize("model", ["gpt-6-luna-unknown", "gpt-fixture-alias", "unknown-model"])
def test_token_reservation_never_inherits_prefix_or_alias_limits(model):
    with pytest.raises(ValueError, match="exact_model"):
        api().token_reservation(route(model=model), max_output_tokens=8192)


def test_claude_run_reserves_budget_derived_totals_plus_one_full_request():
    result = api().token_reservation(route("claude", "claude-sonnet-5-5", 2.0),
        max_output_tokens=8192, claude_price_basis=basis())
    assert result.input_tokens == 9_000_000
    assert result.output_tokens == 1_008_192
    assert result.assurance == "APPROXIMATE"
    assert result.method == "run_budget_price_minima_plus_one_request"


@pytest.mark.parametrize("model", ["claude-haiku-5-5", "claude-sonnet-5-5"])
@pytest.mark.parametrize("output", [1, 8192, 128000])
@pytest.mark.parametrize("with_price", [False, True])
def test_uncapped_claude_reserves_approximate_request_without_a_whole_sdk_run_ceiling(model, output, with_price):
    result = api().token_reservation(route("claude", model), max_output_tokens=output,
        claude_price_basis=basis(model=model) if with_price else None)
    assert result.input_tokens == 1_000_000 and result.output_tokens == output
    assert result.assurance == "APPROXIMATE"
    assert result.method == "registry_context_limit_plus_requested_output_claude_no_sdk_run_ceiling"
    assert api().TokenReservation.model_validate_json(result.model_dump_json()) == result


@pytest.mark.parametrize("budget", [0.0, -1.0, True, "2.0", float("nan"), float("inf")])
def test_explicit_claude_budget_still_requires_positive_finite_value(budget):
    with pytest.raises(ValueError, match="execution_budget_required"):
        api().token_reservation(route("claude", "claude-sonnet-5-5", budget),
            max_output_tokens=8192, claude_price_basis=basis())


def test_claude_unknown_price_blocks_reservation_instead_of_guessing():
    with pytest.raises(ValueError, match="price_basis_required"):
        api().token_reservation(route("claude", "claude-sonnet-5-5", 2.0), max_output_tokens=8192)


@pytest.mark.parametrize("budget", [None, 2.0])
@pytest.mark.parametrize("changes", [{"model": "claude-opus-5-5"}, {"provider": "openai"}])
def test_claude_price_metadata_must_bind_exact_provider_model(changes, budget):
    with pytest.raises(ValueError, match="price_model_mismatch"):
        api().token_reservation(route("claude", "claude-sonnet-5-5", budget),
            max_output_tokens=8192, claude_price_basis=basis(**changes))


@pytest.mark.parametrize("field,value", [
    ("input_usd_per_million_tokens_min", 0.0), ("output_usd_per_million_tokens_min", -1.0),
    ("input_usd_per_million_tokens_min", float("inf")), ("source", ""),
    ("as_of", "not-a-date"), ("method", ""),
])
def test_claude_price_basis_rejects_unreviewable_or_nonpositive_data(field, value):
    with pytest.raises(ValueError):
        basis(**{field: value})


def test_claude_rounds_reservations_up_not_down():
    result = api().token_reservation(route("claude", "claude-sonnet-5-5", 0.000001),
        max_output_tokens=8192, claude_price_basis=basis(
            input_usd_per_million_tokens_min=3.0, output_usd_per_million_tokens_min=3.0))
    assert result.input_tokens == 1_000_001 and result.output_tokens == 8193


def test_unknown_estimate_is_not_zero_and_known_estimate_requires_dated_provenance():
    estimate = api().PriceEstimate()
    assert estimate.amount_usd is None and estimate.as_of is None
    with pytest.raises(ValueError):
        api().PriceEstimate(amount_usd=0.0)
    known = api().PriceEstimate(provider="openai", model="gpt-6-luna", source="fixture:reviewed",
        as_of=date(2026, 10, 21), method="synthetic", amount_usd=0.01)
    assert known.amount_usd == 0.01


@pytest.mark.parametrize("adapter,model", [
    ("openai_api", "gpt-6-luna"), ("chatgpt", "gpt-6-luna"),
    ("anthropic_api", "claude-sonnet-5-5"), ("claude", "claude-sonnet-5-5"),
])
@pytest.mark.parametrize("harness,expected", [(4096, 4096), (1_000_000, 128_000)])
def test_effective_output_cap_is_minimum_not_an_assumed_input_limit(adapter, model, harness, expected):
    candidate = route(adapter, model)
    candidate.receipt.limits.max_output_tokens = harness
    assert api().effective_output_cap(candidate) == expected
