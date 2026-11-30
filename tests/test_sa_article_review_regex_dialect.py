"""Round 5G: provider regex projection preserves matching, not capture groups."""

from copy import deepcopy
import hashlib
import json
import re

import pytest

from src.sa import article_review_wire_schema as wire
from src.sa.article_review_decisions import ComparisonResult
from src.sa.article_review_dossiers import DossierResult
from tests.test_sa_article_review_route import CHANNELS, context, request
from tests.test_sa_article_review_wire_schema import violations


def patterns(node):
    if "pattern" in node:
        yield node["pattern"]
    for key in ("properties", "$defs"):
        for child in node.get(key, {}).values():
            yield from patterns(child)
    if "items" in node:
        yield from patterns(node["items"])
    for key in ("anyOf", "oneOf", "allOf"):
        for child in node.get(key, []):
            yield from patterns(child)


@pytest.mark.parametrize("adapter", tuple(wire.FAMILIES))
@pytest.mark.parametrize("model", [DossierResult, ComparisonResult])
def test_all_stage_wire_patterns_use_the_provider_dialect(adapter, model):
    canonical = model.model_json_schema()
    before = deepcopy(canonical)
    result = wire.provider_schema(canonical, adapter=adapter)
    assert not violations(result, wire.FAMILIES[adapter])
    if adapter in {"anthropic_api", "claude"}:
        assert not list(patterns(result))
    else:
        assert set(patterns(result)) == set(patterns(canonical))
        # This projects canonical records, not the compact model-facing schema.
        previous = {
            "DossierResult": "a66f334121de54a4ce03e9f51aca91c1a43d83aacac550244f214d02d11a09f9",
            "ComparisonResult": "ed15d8d00aea1f1c5fec402b6f8562c943cdc422979e2f300e62a864c169fc29",
        }
        encoded = json.dumps(result, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
        assert hashlib.sha256(encoded).hexdigest() == previous[model.__name__]
    assert canonical == before


@pytest.mark.parametrize("field", ["target_key", "identity_id", "period_id"])
def test_real_target_patterns_remain_original_local_constraints(field):
    canonical = ComparisonResult.model_json_schema()["$defs"]["ResearchTarget"]["properties"][field]
    rewritten = wire.provider_schema(ComparisonResult.model_json_schema(), adapter="anthropic_api")
    rewritten = rewritten["$defs"]["ResearchTarget"]["properties"][field]
    source = list(patterns(canonical))
    assert not list(patterns(rewritten))
    assert any("(?:" in p for p in source) == (field != "period_id")
    examples = ["ABC", "A1", "BRK B", "BRK.B", "ABC-12", "A.B C-D", "a", "a_b", "market", "",
                "1ABC", "a b", "ABC..B", "A--B", " A", "A ", "A/B", "A\nB", "_A", "A" * 65]
    for old in source:
        assert old in json.dumps(rewritten).replace("\\\\", "\\")
        new = old.replace("(?:", "(")
        for value in examples:
            assert bool(re.search(old, value)) == bool(re.search(new, value)), (field, value)


@pytest.mark.parametrize("pattern,expected", [
    (r"^(?:ab|cd)+(?:-\d+)?$", r"^(ab|cd)+(-\d+)?$"),
    (r"^(a(?:b|c))+$", r"^(a(b|c))+$"),
    (r"^\\(?:ab)$", r"^\\(ab)$"),
    (r"^\(\?:ab\)$", r"^\(\?:ab\)$"),
])
def test_generic_noncapturing_rewrite_has_no_literal_or_escape_corruption(pattern, expected):
    schema = dict(type="object", additionalProperties=False, required=["x"],
                  properties={"x": dict(type="string", pattern=pattern)})
    converted = wire.provider_schema(schema, adapter="anthropic_api")["properties"]["x"]
    assert "pattern" not in converted and pattern in converted["description"]
    for value in ("ab", "cd", "abcd-12", "abx", "ac", "abab", "\\ab", "(?:ab)", "", "ab-", "AB"):
        assert bool(re.search(pattern, value)) == bool(re.search(expected, value))


@pytest.mark.parametrize("pattern", [r"^(?:a)(b)\1$", r"^(?P<x>a)(?:b)(?P=x)$",
    r"^(?=a)(?:a)$", r"^(?!b)a$", r"^(?<=a)b$", r"^(?i:a)$", r"^(a)?(?(1)b|c)$",
    r"^[(?:]+$", r"^\(?:ab\)$"])
def test_unsafe_or_literal_group_markers_remain_local_only(pattern):
    schema = dict(type="object", additionalProperties=False, required=["x"],
                  properties={"x": dict(type="string", pattern=pattern)})
    converted = wire.provider_schema(schema, adapter="anthropic_api")["properties"]["x"]
    assert "pattern" not in converted
    assert pattern in converted["description"]


def test_anthropic_checker_rejects_nonconverted_groups():
    assert not wire.anthropic_pattern_supported("^(?:ABC)$")
    assert wire.anthropic_pattern_supported("^(ABC)$")
    schema = dict(type="object", additionalProperties=False, properties={
        "x": dict(type="string", pattern="^(?:ABC)$")}, required=["x"])
    assert violations(schema, "anthropic_strict")


@pytest.mark.parametrize("channel", CHANNELS)
def test_wire_v4_rejects_v3_generation_for_every_channel(tmp_path, channel):
    from src.sa.article_review_route import resolve_review_route, review_payload_preflight, ReviewUnavailable
    assert wire.WIRE_SCHEMA_VERSION == "8"
    route = resolve_review_route(**context(tmp_path, channel))
    req = request(route=route)
    review_payload_preflight(route, request=req)
    identity = req["generation"]["adapter_version"]
    assert identity.endswith(":wire:" + wire.FAMILIES[channel[2]] + ":8:host_delivery:8")
    req["generation"]["adapter_version"] = identity[:-1] + "2"
    with pytest.raises(ReviewUnavailable, match="review_generation_mismatch"):
        review_payload_preflight(route, request=req)
