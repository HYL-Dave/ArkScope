"""Wire dialects cannot replace the full local article-review contract."""

from copy import deepcopy
import importlib
import json

import pytest
from jsonschema import Draft202012Validator

from src.sa.article_review_dossiers import DossierResult
from src.sa.article_review_decisions import ComparisonResult
from tests.test_sa_article_review_route import CHANNELS, ceiling, context, private_config, request


def conversion():
    name = "src.sa.article_review_wire_schema"
    assert importlib.util.find_spec(name), "provider wire-schema conversion is missing"
    return importlib.import_module(name)


COMMON = {"type", "properties", "required", "additionalProperties", "items", "$defs", "$ref",
          "title", "description", "enum", "anyOf", "format", "pattern"}
ALLOWED = {
    "openai_strict": COMMON | {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum",
                               "multipleOf", "minItems", "maxItems"},
    "anthropic_strict": COMMON | {"const", "default", "allOf", "minItems"},
}


def violations(schema, family):
    """Independent documented dialect checker, not the converter's own table."""
    found = []

    def visit(node, path):
        for key in node:
            if key not in ALLOWED[family]:
                found.append((path, key))
        if node.get("type") == "object":
            if node.get("additionalProperties") is not False:
                found.append((path, "additionalProperties"))
            if family == "openai_strict" and set(node.get("required", [])) != set(node.get("properties", {})):
                found.append((path, "required"))
        if family == "anthropic_strict" and node.get("minItems", 0) not in (0, 1):
            found.append((path, "minItems"))
        if family == "anthropic_strict" and "(?" in node.get("pattern", ""):
            found.append((path, "pattern"))
        for key in ("properties", "$defs"):
            for name, value in node.get(key, {}).items():
                visit(value, path + "/" + key + "/" + name)
        if isinstance(node.get("items"), dict):
            visit(node["items"], path + "/items")
        for key in ("oneOf", "anyOf", "allOf"):
            for i, value in enumerate(node.get(key, [])):
                visit(value, path + "/" + key + "/" + str(i))

    visit(schema, "#")
    return found


@pytest.mark.parametrize("model", [DossierResult, ComparisonResult])
@pytest.mark.parametrize("family", ALLOWED)
def test_documented_checker_rejects_original_and_accepts_converted(model, family):
    original = model.model_json_schema()
    before = deepcopy(original)
    assert violations(original, family), "checker failed to detect unsupported source keywords"
    result = conversion().transform_schema(original, family=family)
    assert not violations(result, family)
    assert original == before
    assert result == conversion().transform_schema(original, family=family)
    Draft202012Validator.check_schema(result)


@pytest.mark.parametrize("family", ALLOWED)
def test_transform_preserves_tagged_union_values_and_local_bounds(family):
    original = dict(type="object", additionalProperties=False, required=["entry"], properties={
        "entry": {"oneOf": [
            dict(type="object", additionalProperties=False, required=["kind", "value"],
                 properties={"kind": {"type": "string", "const": "text"},
                             "value": {"type": "string", "minLength": 1, "maxLength": 3}}),
            dict(type="object", additionalProperties=False, required=["kind", "value"],
                 properties={"kind": {"type": "string", "const": "number"},
                             "value": {"type": "integer", "minimum": 0}}),
        ], "discriminator": {"propertyName": "kind", "mapping": {}}}})
    result = conversion().transform_schema(original, family=family)
    assert "anyOf" in result["properties"]["entry"] and not violations(result, family)
    for value in ({"entry": {"kind": "text", "value": "ok"}}, {"entry": {"kind": "number", "value": 2}}):
        Draft202012Validator(original).validate(value)
        Draft202012Validator(result).validate(value)
    invalid = {"entry": {"kind": "text", "value": "too-long"}}
    Draft202012Validator(result).validate(invalid)
    assert not Draft202012Validator(original).is_valid(invalid)
    assert "maxLength" in json.dumps(result)


def test_openai_optional_fields_become_required_without_adding_null():
    original = dict(type="object", additionalProperties=False, properties={
        "items": {"type": "array", "items": {"type": "string"}, "default": []},
        "label": {"type": "string", "default": "unknown"}}, required=[])
    result = conversion().transform_schema(original, family="openai_strict")
    assert result["required"] == ["items", "label"]
    assert result["properties"]["items"]["type"] == "array"
    assert result["properties"]["label"]["type"] == "string"
    for value in ({"items": [], "label": "unknown"}, {"items": ["a"], "label": "x"}):
        Draft202012Validator(original).validate(value)
        Draft202012Validator(result).validate(value)
    assert not Draft202012Validator(result).is_valid({"items": None, "label": "x"})


@pytest.mark.parametrize("extra", [{"$ref": "https://example.invalid/schema"},
    {"unknownStructuralRule": {"type": "string"}}, {"additionalProperties": {"type": "string"}}])
def test_unsafe_schema_features_fail_closed(extra):
    schema = dict(type="object", properties={}, required=[], additionalProperties=False)
    schema.update(extra)
    with pytest.raises(conversion().SchemaUnsupported):
        conversion().transform_schema(schema, family="openai_strict")


def test_optional_invalid_default_is_not_silently_made_required():
    original = dict(type="object", additionalProperties=False, required=[],
                    properties={"label": {"type": "string", "minLength": 2, "default": ""}})
    with pytest.raises(conversion().SchemaUnsupported):
        conversion().transform_schema(original, family="openai_strict")


@pytest.mark.parametrize("pattern", [r"(x)\1", r"(?=x)x", r"(?<=x)y", r"\bword\b", r"x{1,1000000}",
    r"\N{LATIN CAPITAL LETTER A}", r"\U00000041", r"(?u)a", r"a{,3}"])
def test_unsupported_anthropic_regex_moves_to_description(pattern):
    schema = dict(type="object", additionalProperties=False, required=["value"],
                  properties={"value": {"type": "string", "pattern": pattern}})
    result = conversion().transform_schema(schema, family="anthropic_strict")
    assert "pattern" not in result["properties"]["value"]
    assert pattern in result["properties"]["value"]["description"]


@pytest.mark.parametrize("family", ALLOWED)
def test_type_array_cannot_bypass_object_strictness(family):
    schema = dict(type="object", additionalProperties=False, required=["value"], properties={
        "value": dict(type=["object", "null"], additionalProperties=True,
                      properties={"optional": {"type": "string"}})})
    with pytest.raises(conversion().SchemaUnsupported):
        conversion().transform_schema(schema, family=family)


def test_cached_projection_is_not_shared_mutable_state():
    original = DossierResult.model_json_schema()
    first = conversion().transform_schema(original, family="openai_strict")
    expected = deepcopy(first)
    first["properties"].clear()
    first["required"].clear()
    second = conversion().transform_schema(original, family="openai_strict")
    assert second == expected and first != second


@pytest.mark.parametrize("adapter", ["anthropic_api", "claude"])
def test_anthropic_deduplicates_identical_converted_anyof_branches(adapter):
    branch = {"type": "string", "pattern": "^[A-Z]+$"}
    original = dict(type="object", additionalProperties=False, required=["renamed"],
                    properties={"renamed": {"anyOf": [branch, deepcopy(branch)], "title": "Label"}})
    before = deepcopy(original)
    result = conversion().provider_schema(original, adapter=adapter)
    assert result["properties"]["renamed"]["type"] == "string"
    assert result["properties"]["renamed"]["title"] == "Label"
    assert "pattern" not in result["properties"]["renamed"]
    assert branch["pattern"] in result["properties"]["renamed"]["description"]
    for payload in ({"renamed": "ABC"}, {"renamed": "abc"}, {"renamed": None}):
        if Draft202012Validator(original).is_valid(payload):
            Draft202012Validator(result).validate(payload)
    assert original == before


def test_anthropic_dedup_keeps_distinct_constraints_and_parent_constraints():
    original = dict(type="object", additionalProperties=False, required=["value"], properties={
        "value": {"anyOf": [{"type": "string", "pattern": "^A"},
                              {"type": "string", "pattern": "^B"},
                              {"type": "string", "pattern": "^A"}], "pattern": "Z$"}})
    result = conversion().transform_schema(original, family="anthropic_strict")
    assert len(result["properties"]["value"]["anyOf"]) == 2
    for value in ("AZ", "BZ", "A", "CZ"):
        payload = {"value": value}
        if Draft202012Validator(original).is_valid(payload):
            Draft202012Validator(result).validate(payload)


@pytest.mark.parametrize("adapter", ["anthropic_api", "claude"])
def test_anthropic_moves_distinct_target_key_patterns_to_local_constraints(adapter):
    expected = {"title": "Target Key", "anyOf": [
        {"type": "string", "pattern": "^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$"},
        {"type": "string", "pattern": "^[A-Z][A-Z0-9]*(?:[ .-][A-Z0-9]+)*$"},
    ]}
    original = ComparisonResult.model_json_schema()
    projected = conversion().provider_schema(original, adapter=adapter)
    assert original["$defs"]["ResearchTarget"]["properties"]["target_key"] == expected
    rewritten = projected["$defs"]["ResearchTarget"]["properties"]["target_key"]
    assert len(rewritten["anyOf"]) == 2
    for original_branch, projected_branch in zip(expected["anyOf"], rewritten["anyOf"]):
        assert "pattern" not in projected_branch
        assert original_branch["pattern"] in projected_branch["description"]
    first, second = (Draft202012Validator(branch) for branch in expected["anyOf"])
    assert first.is_valid("abc") and not second.is_valid("abc")
    assert second.is_valid("BRK B") and not first.is_valid("BRK B")
    assert not Draft202012Validator(expected).is_valid("a b")


def test_anthropic_singleton_merge_distinguishes_json_booleans_from_numbers():
    original = dict(type="object", additionalProperties=False, required=["value"], properties={
        "value": {"enum": [1], "anyOf": [{"enum": [True]}, {"enum": [True]}]}})
    result = conversion().transform_schema(original, family="anthropic_strict")
    for value in (1, True):
        assert not Draft202012Validator(result).is_valid({"value": value})


@pytest.mark.parametrize("referenced", [False, True])
def test_optional_null_narrowing_cannot_reintroduce_null_through_conversion(referenced):
    value = {"oneOf": [{"type": "string"}, {"type": "null"}, {"type": "null"}]}
    original = dict(type="object", additionalProperties=False, required=[], properties={
        "value": {"default": None, "anyOf": [
            {"$ref": "#/$defs/Value"} if referenced else value, {"type": "null"}]}},
        **{"$defs": {"Value": value}})
    Draft202012Validator(original).validate({"value": None})
    with pytest.raises(conversion().SchemaUnsupported):
        conversion().transform_schema(original, family="anthropic_strict")


@pytest.mark.parametrize("adapter", ["anthropic_api", "claude"])
@pytest.mark.parametrize("reverse", [False, True])
def test_optional_null_default_is_omission_only_on_anthropic_wire(adapter, reverse):
    branches = [{"$ref": "#/$defs/Value"}, {"type": "null"}]
    if reverse:
        branches.reverse()
    original = dict(type="object", additionalProperties=False, required=[], properties={
        "arbitrary_name": {"anyOf": branches, "default": None, "description": "Original description"}},
        **{"$defs": {"Value": {"type": "string", "pattern": "^[A-Z]+$"}}})
    before = deepcopy(original)
    result = conversion().provider_schema(original, adapter=adapter)
    prop = result["properties"]["arbitrary_name"]
    assert "anyOf" not in prop and "default" not in prop
    assert prop["$ref"] == "#/$defs/Value"
    assert "Original description" in prop["description"]
    assert "omit" in prop["description"] and "null" in prop["description"]
    assert result["$defs"]["Value"]["type"] == "string"
    assert original["$defs"]["Value"]["pattern"] in result["$defs"]["Value"]["description"]
    for payload in ({}, {"arbitrary_name": "ABC"}):
        Draft202012Validator(result).validate(payload)
        Draft202012Validator(original).validate(payload)
    assert not Draft202012Validator(result).is_valid({"arbitrary_name": None})
    Draft202012Validator(original).validate({"arbitrary_name": None})
    assert original == before


@pytest.mark.parametrize("required,prop", [
    (True, {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None}),
    (False, {"anyOf": [{"type": "string"}, {"type": "null"}]}),
    (False, {"anyOf": [{"type": "string"}, {"type": "null"}], "default": "text"}),
    (False, {"type": "string", "default": None}),
    (False, {"type": "string", "default": "text"}),
    (False, {"anyOf": [{"enum": ["x", None]}, {"type": "null"}], "default": None}),
    (False, {"anyOf": [{"type": "string"}, {"type": "integer"}, {"type": "null"}], "default": None}),
    (False, {"type": "string", "anyOf": [{"type": "string"}, {"type": "null"}], "default": None}),
])
def test_anthropic_does_not_narrow_other_default_or_nullable_shapes(required, prop):
    original = dict(type="object", additionalProperties=False, required=["value"] if required else [],
                    properties={"value": prop})
    result = conversion().transform_schema(original, family="anthropic_strict")
    assert result["properties"]["value"] == prop


@pytest.mark.parametrize("adapter", ["openai_api", "chatgpt"])
def test_openai_keeps_explicit_nullable_default_encoding(adapter):
    original = dict(type="object", additionalProperties=False, required=[], properties={
        "value": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None}})
    result = conversion().provider_schema(original, adapter=adapter)
    assert result["required"] == ["value"]
    Draft202012Validator(result).validate({"value": None})
    assert not Draft202012Validator(result).is_valid({})


@pytest.mark.parametrize("adapter", ["openai_api", "chatgpt", "anthropic_api", "claude"])
def test_comparison_wire_omission_roundtrips_through_unchanged_canonical_model(adapter):
    raw = dict(schema_version=5, gap_assessments=[], input_claim_inventory=[], relations=[], negative_stock_decisions=[],
        event_choice=None, abstentions=[dict(article_id="a1", target=dict(level="market", target_key="market"),
            reason_code="key_evidence_missing", reason="No original evidence", missing_evidence="Source")])
    canonical = ComparisonResult.model_json_schema()
    before = deepcopy(canonical)
    materialized = ComparisonResult.model_validate_json(json.dumps(raw)).model_dump(mode="json")
    Draft202012Validator(canonical).validate(raw)
    Draft202012Validator(canonical).validate(materialized)
    projected = conversion().provider_schema(canonical, adapter=adapter)
    encoded = deepcopy(materialized)
    if adapter in ("anthropic_api", "claude"):
        assert not Draft202012Validator(projected).is_valid(materialized)
        target = encoded["abstentions"][0]["target"]
        assert target.pop("identity_id") is target.pop("period_id") is None
    Draft202012Validator(projected).validate(encoded)
    Draft202012Validator(canonical).validate(encoded)
    assert ComparisonResult.model_validate_json(json.dumps(encoded)).model_dump(mode="json") == materialized
    assert canonical == before
    assert encoded["event_choice"] is None
    assert projected["$defs"]["Abstention"]["properties"]["target"] == {"$ref": "#/$defs/ResearchTarget"}
    assert projected["$defs"]["Abstention"]["properties"]["evidence"]["items"]["anyOf"] == [
        {"$ref": "#/$defs/ParagraphCitation"}, {"$ref": "#/$defs/ImageCitation"}]


def test_anthropic_allof_with_nested_reference_fails_closed():
    schema = dict(type="object", additionalProperties=False, required=["value"],
        properties={"value": {"allOf": [{"anyOf": [{"$ref": "#/$defs/Label"}, {"type": "null"}]}]}},
        **{"$defs": {"Label": {"type": "string"}}})
    with pytest.raises(conversion().SchemaUnsupported):
        conversion().transform_schema(schema, family="anthropic_strict")


@pytest.mark.parametrize("channel", CHANNELS)
def test_all_adapters_invalidate_previous_pairings(tmp_path, channel):
    from src.sa import article_review_route as routing
    previous = {"openai_api": "8", "anthropic_api": "9", "chatgpt": "10", "claude": "11"}
    ctx = context(tmp_path, channel)
    routing.resolve_review_route(**ctx)
    old = deepcopy(ctx["admission_records"][0])
    old["pairing"]["adapter_version"] = previous[channel[2]]
    ctx["admission_records"] = (old,)
    with pytest.raises(routing.ReviewUnavailable, match="^review_admission_required$"):
        routing.resolve_review_route(**ctx)


def test_transform_version_changes_generation_and_rejects_old_request(tmp_path, monkeypatch):
    from src.sa import article_review_route as routing
    mod = conversion()
    route = routing.resolve_review_route(**context(tmp_path))
    req = request(route=route)
    old = req["generation"]
    assert ":wire:openai_strict:" + mod.WIRE_SCHEMA_VERSION in old["adapter_version"]
    monkeypatch.setattr(mod, "WIRE_SCHEMA_VERSION", "next")
    new = routing.review_generation(route, stage="dossier", max_output_tokens=8192)
    assert old != new
    with pytest.raises(routing.ReviewUnavailable, match="review_generation_mismatch"):
        routing.review_payload_preflight(route, request=req)


def test_request_identity_and_context_measure_converted_schema(tmp_path, monkeypatch):
    from src.sa import article_review_route as routing
    mod = conversion()
    route = routing.resolve_review_route(**context(tmp_path))
    req = request(route=route)
    original = deepcopy(req["response_schema"])
    before = routing.review_payload_preflight(route, request=req)
    approved = ceiling(route, req)
    real = mod.provider_schema

    def longer(schema, *, adapter, stage=None):
        changed = real(schema, adapter=adapter, stage=stage)
        changed["description"] = changed.get("description", "") + "x" * 500
        return changed

    monkeypatch.setattr(mod, "provider_schema", longer)
    after = routing.review_payload_preflight(route, request=req)
    assert before["request_sha256"] != after["request_sha256"]
    assert after["context_bytes"] >= before["context_bytes"] + 500
    assert req["response_schema"] == original
    with pytest.raises(routing.ReviewUnavailable, match="review_ceiling_unapproved"):
        routing.admit_review_payload(route, request=req, ceiling=approved)


@pytest.mark.parametrize("family", ALLOWED)
@pytest.mark.parametrize("stage", ["dossier", "comparison"])
def test_existing_fixtures_with_explicit_defaults_remain_valid(tmp_path, family, stage):
    from tests.test_sa_article_review_openai_api import small_case
    _, req, raw = small_case(tmp_path, stage)
    model = DossierResult if stage == "dossier" else ComparisonResult
    # OpenAI requires presence; serialize declared defaults, not a new null type.
    value = model.model_validate_json(json.dumps(raw)).model_dump(mode="json")
    Draft202012Validator(req["response_schema"]).validate(value)
    wire = conversion().transform_schema(req["response_schema"], family=family)
    Draft202012Validator(wire).validate(value)


def test_all_production_patterns_are_audited_for_anthropic():
    patterns = []

    def walk(node):
        if isinstance(node, dict):
            if "pattern" in node:
                patterns.append(node["pattern"])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(DossierResult.model_json_schema())
    walk(ComparisonResult.model_json_schema())
    assert len(patterns) == 43
    assert sum("(?:" in pattern for pattern in patterns) == 2
    canonical = list(patterns)
    patterns.clear()
    walk(conversion().provider_schema(DossierResult.model_json_schema(), adapter="anthropic_api"))
    walk(conversion().provider_schema(ComparisonResult.model_json_schema(), adapter="anthropic_api"))
    assert not patterns
    serialized = json.dumps([conversion().provider_schema(model.model_json_schema(), adapter="anthropic_api")
                             for model in (DossierResult, ComparisonResult)])
    assert all(json.dumps(pattern)[1:-1] in serialized for pattern in canonical)
