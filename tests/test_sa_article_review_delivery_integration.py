"""Model-facing projection and independent raw/canonical byte admission."""

import json

import pytest

from src.sa import article_review_route as routing
from src.sa.article_review_delivery import project_content
from src.sa.article_review_comparison_delivery import MAX_WIRE_BYTES
from tests.test_sa_article_review_dossiers import assets
from tests.test_sa_article_review_route import context, private_config
from tests.test_sa_article_review_wire_http import _stage_case


def test_a_projection_exposes_short_refs_but_retains_original_host_snapshot(tmp_path, assets):
    route = routing.resolve_review_route(**context(tmp_path))
    request, _ = _stage_case(route, "dossier", assets)
    original = json.loads(request["content"][0]["text"])
    content, _ = project_content("dossier", request["content"])
    projected = json.loads(content[0]["text"])
    assert projected["article"]["paragraphs"][0]["id"] == "p1"
    assert projected["article"]["images"][0]["id"] == "i1"
    assert json.loads(request["content"][0]["text"]) == original
    assert projected["article"]["paragraphs"][0]["text"] == original["article"]["paragraphs"][0]["text"]


def test_b_admission_reserves_wire_cap_separately_from_canonical(tmp_path, assets):
    ctx = context(tmp_path)
    ctx["admission_records"][0]["limits"]["max_output_bytes"] = MAX_WIRE_BYTES
    route = routing.resolve_review_route(**ctx)
    request, _ = _stage_case(route, "comparison", assets)
    measured = routing.review_payload_preflight(route, request=request)
    assert measured["output_bytes"] == MAX_WIRE_BYTES
    assert request["bounds"]["max_serialized_bytes"] == 104857600
    original = dict(ctx["admission_records"][0]["limits"])
    ctx["admission_records"][0]["limits"]["max_output_bytes"] = 1048576
    smaller = routing.resolve_review_route(**ctx)
    with pytest.raises(routing.ReviewUnavailable, match="review_payload_limit"):
        routing.review_payload_preflight(smaller, request=request)
    assert original["max_output_bytes"] == MAX_WIRE_BYTES
