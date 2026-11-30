"""Review-only run thresholds, never a cost or total-token hard ceiling."""

from copy import deepcopy

import pytest

from src.sa import article_review_route as routing
from tests.test_sa_article_review_route import CHANNELS, ceiling, context, private_config, request


def budget_case(tmp_path, budget=2.0):
    ctx = context(tmp_path, CHANNELS[3])
    ctx["admission_records"][0]["limits"]["max_budget_usd"] = 3.0
    route = routing.resolve_review_route(**ctx)
    req = request(route=route)
    req["generation"] = routing.review_generation(route, stage="dossier",
        max_output_tokens=8192, max_budget_usd=budget)
    return route, req


def budget_ceiling(route, req):
    return {**ceiling(route, req), "max_budget_usd": 2.0}


def test_execution_budget_is_fingerprinted_and_forwarded_outside_wire(tmp_path):
    route, req = budget_case(tmp_path)
    approved = budget_ceiling(route, req)
    admitted = routing.admit_review_payload(route, request=req, ceiling=approved)
    assert routing.review_transport_controls(route, request=admitted, test_only=True,
        supported_parameters=frozenset({"effort", "max_output_tokens", "max_budget_usd"})) == {
            "model": "claude-sonnet-5-5", "effort": "high", "max_output_tokens": 8192,
            "max_budget_usd": 2.0}
    wire = routing.review_wire_payload(route, request=admitted, test_only=True)
    assert set(wire) == {"system", "content", "response_schema", "canonical_content", "canonical_schema", "stage"}
    assert wire["canonical_content"] == req["content"]
    assert wire["canonical_schema"] == req["response_schema"]
    changed = deepcopy(req)
    changed["generation"]["parameters"]["max_budget_usd"] = 1.0
    assert routing.review_payload_preflight(route, request=changed)["request_sha256"] != approved["request_sha256"]
    with pytest.raises(routing.ReviewUnavailable):
        routing.admit_review_payload(route, request=changed, ceiling=approved)


@pytest.mark.parametrize("bad", [None, 0, -1.0, True, "2.0", float("nan"), float("inf")])
def test_execution_budget_requires_positive_finite_approval(tmp_path, bad):
    route, req = budget_case(tmp_path)
    approved = {**budget_ceiling(route, req), "max_budget_usd": bad}
    with pytest.raises(routing.ReviewUnavailable):
        routing.admit_review_payload(route, request=req, ceiling=approved)


def test_execution_budget_needs_both_receipt_and_approval_bounds(tmp_path):
    route, req = budget_case(tmp_path)
    for bound in ({}, {"max_budget_usd": 1.0}):
        approved = ceiling(route, req)
        approved.pop("max_budget_usd", None)
        with pytest.raises(routing.ReviewUnavailable):
            routing.admit_review_payload(route, request=req, ceiling={**approved, **bound})
    for bound in (None, 1.0):
        limited = route.model_copy(update={"receipt": route.receipt.model_copy(update={
            "limits": route.receipt.limits.model_copy(update={"max_budget_usd": bound})})})
        with pytest.raises(routing.ReviewUnavailable):
            routing.review_generation(limited, stage="dossier", max_output_tokens=8192, max_budget_usd=2.0)


@pytest.mark.parametrize("bad", [0, -1.0, True, "2.0", float("nan"), float("inf"), 4.0])
def test_execution_budget_invalid_generation_is_unavailable(tmp_path, bad):
    route, _ = budget_case(tmp_path)
    with pytest.raises(routing.ReviewUnavailable):
        routing.review_generation(route, stage="dossier", max_output_tokens=8192, max_budget_usd=bad)


@pytest.mark.parametrize("channel", CHANNELS[:3])
def test_single_request_channels_do_not_acquire_run_budget_or_retry_policy(tmp_path, channel):
    ctx = context(tmp_path, channel)
    route = routing.resolve_review_route(**ctx)
    assert routing.review_generation(route, stage="dossier", max_output_tokens=8192)["parameters"] == {
        "max_output_tokens": 8192, "effort": "high"}
    with pytest.raises(routing.ReviewUnavailable):
        routing.review_generation(route, stage="dossier", max_output_tokens=8192, max_budget_usd=2.0)


def test_execution_budget_none_preserves_output_control_without_cost_ceiling(tmp_path):
    from types import SimpleNamespace
    from src.sa.article_review_dossier_delivery import DossierDelivery

    route = routing.resolve_review_route(**context(tmp_path, CHANNELS[3]))
    generation = routing.review_generation(route, stage="dossier", max_output_tokens=8192)
    assert "max_budget_usd" not in generation["parameters"]
    from src.auth_drivers.article_review_claude import _prepare_call
    _, options = _prepare_call(wire=dict(content=[dict(type="text", text="fixture")],
        system="fixture", response_schema=DossierDelivery.model_json_schema()),
        controls={"model": route.provenance.model, **generation["parameters"]},
        token="synthetic", config_dir="/synthetic", runtime=SimpleNamespace(cli_path="/synthetic/claude"))
    assert options.max_budget_usd is None
    assert options.env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] == "8192"
    assert options.env["CLAUDE_CODE_MAX_RETRIES"] == "0"
