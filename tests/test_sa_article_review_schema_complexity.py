"""Offline, hand-counted provider budget boundaries and schema inventory."""

from copy import deepcopy
import json

import pytest
from jsonschema import Draft202012Validator

from src.sa import article_review_wire_schema as wire
from src.sa.article_review_decisions import ComparisonResult
from src.sa.article_review_dossiers import DossierResult


ADAPTERS = ("openai_api", "chatgpt", "anthropic_api", "claude")


def closed(properties, required=None, definitions=None):
    result = dict(type="object", additionalProperties=False, properties=properties,
                  required=list(properties) if required is None else required)
    if definitions is not None:
        result["$defs"] = definitions
    return result


def shared(count, leaf):
    return closed({f"p{i}": {"$ref": "#/$defs/Leaf"} for i in range(count)}, definitions={"Leaf": leaf})


def metrics(schema):
    assert hasattr(wire, "schema_complexity"), "missing raw/expanded complexity sidecar"
    return wire.schema_complexity(schema)


def test_counts_shared_refs_per_occurrence_without_counting_definitions_twice():
    schema = shared(3, closed({"choice": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                               "mode": {"type": "string", "enum": ["aa", "bbb"], "default": "aa"}},
                              required=["choice"]))
    counts = metrics(schema)
    for view, expected in (("raw", (1, 1, 5, 2, 25, 1)), ("expanded", (3, 3, 9, 6, 55, 2))):
        assert tuple(counts[view][key] for key in (
            "unions", "optional_properties", "object_properties", "enum_values",
            "string_characters", "max_nesting_depth")) == expected
    counts["expanded"]["unions"] = 0
    assert metrics(schema)["expanded"]["unions"] == 3


def test_counts_type_array_oneof_and_ignores_annotation_payloads():
    schema = closed({"x": {"type": ["string", "null"]}, "y": {"oneOf": [
        {"type": "string", "const": "aa"}, {"type": "integer", "enum": [1, 2]}]}},
        definitions={"Unused": {"type": "string", "description": "x" * 120001,
                                "default": "y" * 120001}})
    for count in metrics(schema).values():
        assert count["unions"] == 2
        assert count["enum_values"] == 2
        assert count["string_characters"] == 10


@pytest.mark.parametrize("count,allowed", [(16, True), (17, False)])
@pytest.mark.parametrize("adapter", ["anthropic_api", "claude"])
def test_anthropic_expanded_union_budget(count, allowed, adapter):
    schema = shared(count, {"anyOf": [{"type": "string"}, {"type": "null"}]})
    if allowed:
        result = wire.provider_schema(schema, adapter=adapter)
        assert metrics(result)["expanded"]["unions"] == 16
    else:
        from src.sa.article_review_route import ReviewUnavailable
        with pytest.raises(ReviewUnavailable, match="^review_controls_unsupported$"):
            wire.provider_schema(schema, adapter=adapter)


@pytest.mark.parametrize("count,allowed", [(24, True), (25, False)])
def test_anthropic_expanded_optional_budget(count, allowed):
    schema = shared(count, closed({"x": {"type": "string", "default": ""}}, required=[]))
    if allowed:
        result = wire.transform_schema(schema, family="anthropic_strict")
        assert metrics(result)["expanded"]["optional_properties"] == 24
    else:
        with pytest.raises(wire.SchemaUnsupported, match="^review_controls_unsupported$"):
            wire.transform_schema(schema, family="anthropic_strict")


@pytest.mark.parametrize("extra,allowed", [(0, True), (1, False)])
def test_openai_expanded_property_budget(extra, allowed):
    schema = shared(2, closed({f"n{i}": {"type": "integer"} for i in range(2499)}))
    if extra:
        schema["properties"]["extra"] = {"type": "integer"}
        schema["required"].append("extra")
    if allowed:
        result = wire.transform_schema(schema, family="openai_strict")
        assert metrics(result)["expanded"]["object_properties"] == 5000
    else:
        with pytest.raises(wire.SchemaUnsupported):
            wire.transform_schema(schema, family="openai_strict")


@pytest.mark.parametrize("depth,allowed", [(10, True), (11, False)])
@pytest.mark.parametrize("container", ["object", "array"])
def test_openai_conservative_nesting_budget(depth, allowed, container):
    value = {"type": "string"}
    for _ in range(depth - 1):
        value = closed({"child": value}) if container == "object" else {"type": "array", "items": value}
    schema = closed({"child": value})
    if allowed:
        result = wire.transform_schema(schema, family="openai_strict")
        assert metrics(result)["expanded"]["max_nesting_depth"] == 10
    else:
        with pytest.raises(wire.SchemaUnsupported):
            wire.transform_schema(schema, family="openai_strict")


@pytest.mark.parametrize("extra,allowed", [(0, True), (1, False)])
def test_openai_expanded_enum_budget(extra, allowed):
    schema = shared(2, {"type": "integer", "enum": list(range(500))})
    if extra:
        schema["properties"]["extra"] = {"type": "integer", "enum": [0]}
        schema["required"].append("extra")
    if allowed:
        result = wire.transform_schema(schema, family="openai_strict")
        assert metrics(result)["expanded"]["enum_values"] == 1000
    else:
        with pytest.raises(wire.SchemaUnsupported):
            wire.transform_schema(schema, family="openai_strict")


@pytest.mark.parametrize("size,allowed", [(120000, True), (120001, False)])
@pytest.mark.parametrize("source", ["property", "definition", "enum", "const", "expanded"])
def test_openai_total_string_budget(size, allowed, source):
    if source == "property":
        schema = closed({"x" * size: {"type": "integer"}})
    elif source == "definition":
        schema = closed({}, definitions={"d" * size: {"type": "string"}})
    elif source in ("enum", "const"):
        value = "s" * (size - 1)
        schema = closed({"x": {"type": "string", source: [value] if source == "enum" else value}})
    else:
        # 4 name characters, 4 definition characters, duplicated enum string.
        schema = shared(2, {"type": "string", "enum": ["v" * 59996]})
        if size == 120001:
            schema["properties"]["p"] = {"type": "integer"}
            schema["required"].append("p")
    if allowed:
        result = wire.transform_schema(schema, family="openai_strict")
        assert max(view["string_characters"] for view in metrics(result).values()) == 120000
    else:
        with pytest.raises(wire.SchemaUnsupported):
            wire.transform_schema(schema, family="openai_strict")


@pytest.mark.parametrize("count,size,allowed", [(250, 15001, True), (251, 15000, True), (251, 15001, False)])
def test_openai_large_enum_string_budget(count, size, allowed):
    values = [f"v{i:03}" for i in range(count - 1)]
    values.append("z" * (size - sum(map(len, values))))
    schema = closed({"x": {"type": "string", "enum": values}})
    if allowed:
        wire.transform_schema(schema, family="openai_strict")
    else:
        with pytest.raises(wire.SchemaUnsupported):
            wire.transform_schema(schema, family="openai_strict")


@pytest.mark.parametrize("family", ["openai_strict", "anthropic_strict"])
@pytest.mark.parametrize("kind", ["self", "mutual", "missing", "external", "root"])
def test_reference_cycles_and_unknown_targets_fail_closed(family, kind):
    refs = {"self": "#/$defs/Leaf", "mutual": "#/$defs/Other", "missing": "#/$defs/Missing",
            "external": "https://example.invalid/schema", "root": "#"}
    schema = closed({}, definitions={"Leaf": {"$ref": refs[kind]}, "Other": {"$ref": "#/$defs/Leaf"}})
    with pytest.raises(wire.SchemaUnsupported):
        wire.transform_schema(schema, family=family)
    with pytest.raises(wire.SchemaUnsupported):
        metrics(schema)


def test_shared_dag_counts_without_exponential_traversal_or_mutation():
    definitions = {"D0": {"anyOf": [{"type": "string"}, {"type": "null"}]}}
    for i in range(1, 26):
        definitions[f"D{i}"] = closed({"a": {"$ref": f"#/$defs/D{i - 1}"},
                                       "b": {"$ref": f"#/$defs/D{i - 1}"}})
    schema = closed({"value": {"$ref": "#/$defs/D25"}}, definitions=definitions)
    before = deepcopy(schema)
    assert metrics(schema)["expanded"]["unions"] == 33554432
    with pytest.raises(wire.SchemaUnsupported):
        wire.transform_schema(schema, family="anthropic_strict")
    assert schema == before


@pytest.mark.parametrize("family,leaf", [
    ("anthropic_strict", closed({f"p{i}": {"type": "string"} for i in range(25)}, required=[])),
    ("openai_strict", {"type": "integer", "enum": list(range(1001))}),
])
def test_unused_definitions_cannot_bypass_raw_budgets(family, leaf):
    with pytest.raises(wire.SchemaUnsupported):
        wire.transform_schema(closed({}, definitions={"Unused": leaf}), family=family)


@pytest.mark.parametrize("adapter", ADAPTERS)
@pytest.mark.parametrize("stage,model", [("dossier", DossierResult), ("comparison", ComparisonResult)])
def test_all_channel_stage_inventory_and_immutable_versioned_projection(adapter, stage, model):
    original = model.model_json_schema()
    before = deepcopy(original)
    projected = wire.provider_schema(original, adapter=adapter)
    family = "anthropic_strict" if adapter in ("claude", "anthropic_api") else "openai_strict"
    assert wire.schema_identity(adapter) == family + ":8:host_delivery:8"
    canonical, converted = metrics(original), metrics(projected)
    assert canonical["expanded"]["unions"] == (1 if stage == "dossier" else 24)
    # Distinct canonical patterns remain distinct descriptions; do not collapse
    # these branches merely because provider-side regex enforcement is removed.
    assert converted["expanded"]["unions"] == (
        1 if stage == "dossier" else 16 if family == "anthropic_strict" else 24)
    assert converted["expanded"]["optional_properties"] == (
        14 if stage == "comparison" and family == "anthropic_strict" else 0)
    Draft202012Validator.check_schema(projected)
    print("SCHEMA_INVENTORY=" + json.dumps(dict(adapter=adapter, stage=stage, family=family,
        identity=wire.schema_identity(adapter), canonical=canonical, wire=converted), sort_keys=True))
    projected["$defs"].clear()
    assert wire.provider_schema(original, adapter=adapter)["$defs"]
    assert original == before
