"""Real SDK serialization must use delivery schemas but return canonical data."""

import asyncio
import json

import pytest

from src.sa import article_review_route as routing
from tests.test_sa_article_review_dossier_delivery import delivered
from tests.test_sa_article_review_dossiers import assets
from tests.test_sa_article_review_route import private_config
from tests.test_sa_article_review_chatgpt import synthetic_only
from tests.test_sa_article_review_chatgpt_sse import wire
from tests.test_sa_article_review_wire_http import _route, _stage_case, _http_transport


@pytest.mark.parametrize("adapter", ("openai_api", "anthropic_api", "chatgpt"))
def test_actual_http_accepts_quote_only_delivery_and_returns_canonical(tmp_path, assets, wire, adapter):
    route = _route(tmp_path, adapter, wire)
    request, expected = _stage_case(route, "dossier", assets)
    transport, state = _http_transport(adapter, delivered(expected), wire)
    result = asyncio.run(transport.run(route=route, request=request))
    assert result.raw_value == expected
    assert len(state.requests) == 1
    body = json.loads(state.requests[0].content)
    schema = body["tools"][0]["input_schema"] if adapter == "anthropic_api" else body["text"]["format"]["schema"]
    assert set(schema["properties"]) == {"kinds", "named_subjects", "claims", "coverage"}
    assert set(schema["$defs"]["ParagraphQuote"]["properties"]) == {"kind", "paragraph_id", "quote"}
    assert set(schema["$defs"]["ImageReference"]["properties"]) == {"kind", "ref_id"}


def test_host_context_change_invalidates_an_approved_ceiling(tmp_path, assets, wire):
    route = _route(tmp_path, "openai_api", wire)
    request, _ = _stage_case(route, "dossier", assets)
    payload = json.loads(request["content"][0]["text"])
    payload["source_version_sha256"] = "f" * 64
    request["content"][0]["text"] = json.dumps(payload)
    with pytest.raises(routing.ReviewUnavailable, match="review_ceiling_unapproved"):
        routing.review_wire_payload(route, request=request)


@pytest.mark.parametrize("adapter", ("openai_api", "anthropic_api", "chatgpt"))
def test_actual_http_quote_not_in_source_fails_once_without_repair(tmp_path, assets, wire, adapter):
    route = _route(tmp_path, adapter, wire)
    request, canonical = _stage_case(route, "dossier", assets)
    value = delivered(canonical)
    value["claims"][0]["evidence"][0]["quote"] = "This sentence never appeared in the supplied article."
    transport, state = _http_transport(adapter, value, wire)
    with pytest.raises(routing.ReviewUnavailable) as error:
        asyncio.run(transport.run(route=route, request=request))
    assert str(error.value) == "review_result_invalid"
    assert error.value.failure.detail == "delivery_quote_missing"
    assert len(state.requests) == 1
