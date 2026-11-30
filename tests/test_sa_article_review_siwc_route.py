"""SIWC version admission with synthetic stores and no subscription dispatch."""

import asyncio

import pytest

from src.auth_drivers import article_review_chatgpt as adapter
from src.sa import article_review_route as routing
from tests.test_sa_article_review_route import (
    CHANNELS, ceiling, context, private_config, request,
)


def versioned_context(tmp_path, channel=CHANNELS[2], adapter_version=None):
    ctx = context(tmp_path, channel)
    if adapter_version is not None:
        ctx["admission_records"][0]["pairing"]["adapter_version"] = adapter_version
    return ctx


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("stage", ["dossier", "comparison"])
def test_exact_adapter_version_retains_generation_and_output_controls(tmp_path, channel, stage):
    route = routing.resolve_review_route(**versioned_context(tmp_path, channel))
    adapter_version = route.provenance.adapter_version
    req = request(stage, route=route)
    assert req["generation"]["adapter_version"] == (
        f"sa-review-generation-v2:{channel[2]}:{adapter_version}:1:wire:"
        f"{'openai' if channel[0] == 'openai' else 'anthropic'}_strict:8:host_delivery:8" +
        (":comparison_non_strict_tool_or_text_json:4" if channel[2] == "anthropic_api" and stage == "comparison" else ""))
    assert req["generation"]["sdk_package"] == channel[3] and req["generation"]["sdk_version"] == channel[4]
    assert req["generation"]["parameters"] == {"max_output_tokens": 8192, "effort": "high"}
    admitted = routing.admit_review_payload(route, request=req, ceiling=ceiling(route, req))
    assert routing.review_transport_controls(route, request=admitted, test_only=True,
        supported_parameters=frozenset({"effort", "max_output_tokens"})) == {
            "model": route.provenance.model, "max_output_tokens": 8192, "effort": "high"}


def test_old_chatgpt_pairing_cannot_admit_a_route(tmp_path):
    ctx = versioned_context(tmp_path, adapter_version="1")
    with pytest.raises(routing.ReviewUnavailable, match="^review_admission_required$"):
        routing.resolve_review_route(**ctx)


@pytest.mark.parametrize("stage", ["dossier", "comparison"])
def test_old_chatgpt_generation_cannot_reuse_v2_admission(tmp_path, stage):
    route = routing.resolve_review_route(**versioned_context(tmp_path))
    req = request(stage, route=route)
    approved = ceiling(route, req)
    req["generation"]["adapter_version"] = "sa-review-generation-v1:chatgpt:1:openai:3.26.1:1"
    with pytest.raises(routing.ReviewUnavailable, match="^review_generation_mismatch$"):
        routing.admit_review_payload(route, request=req, ceiling=approved)


def test_old_chatgpt_pairing_cannot_generate_after_freeze(tmp_path):
    route = routing.resolve_review_route(**versioned_context(tmp_path))
    old_pair = route.provenance.model_copy(update={"adapter_version": "1"})
    old_route = route.model_copy(update={"provenance": old_pair,
        "receipt": route.receipt.model_copy(update={"pairing": old_pair})})
    with pytest.raises(routing.ReviewUnavailable, match="^review_pairing_changed$"):
        routing.review_generation(old_route, stage="dossier", max_output_tokens=8192)


def test_chatgpt_adapter_accepts_v2_and_retains_local_output_control(tmp_path, monkeypatch):
    route = routing.resolve_review_route(**versioned_context(tmp_path))
    req = request(route=route)
    admitted = routing.admit_review_payload(route, request=req, ceiling=ceiling(route, req))

    def forbidden_transport(**kwargs):
        pytest.fail("version test attempted a subscription request")

    async def subscription_boundary(**kwargs):
        assert kwargs["model"] == "gpt-6-luna"
        assert kwargs["max_output_tokens"] == 8192 and kwargs["effort"] == "high"
        assert kwargs["max_output_bytes"] == 104857600
        assert kwargs["transport"] is forbidden_transport and kwargs["test_only"] is True
        checked_route, _, controls = kwargs["admission"]()
        assert checked_route.provenance.adapter_version == route.provenance.adapter_version
        assert controls["max_output_tokens"] == 8192
        return dict(value=None, observed_model="gpt-6-luna", status="incomplete", refusal=False,
            provider_request_id=None, usage=dict(input_tokens=None, output_tokens=None,
                                               image_tokens=None, cost_usd=None))

    monkeypatch.setattr(adapter, "run_subscription_multimodal_output_async", subscription_boundary)
    result = asyncio.run(adapter.ChatGPTReviewTransport(transport=forbidden_transport, test_only=True).run(
        route=route, request=admitted))
    assert result.status == "incomplete" and result.raw_json is None
    assert result.provenance.adapter_version == route.provenance.adapter_version


@pytest.mark.parametrize("channel,old_version", [(CHANNELS[0], "2"), (CHANNELS[1], "2"),
    (CHANNELS[2], "3"), (CHANNELS[3], "2")])
def test_round5e_pairing_cannot_admit_round5f(tmp_path, channel, old_version):
    with pytest.raises(routing.ReviewUnavailable, match="^review_admission_required$"):
        routing.resolve_review_route(**versioned_context(tmp_path, channel, old_version))
