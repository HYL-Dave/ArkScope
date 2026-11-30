"""Versioned provider dialects. Never use their output for local validation."""

from copy import deepcopy
from functools import lru_cache
import json
import re
import sre_parse

from jsonschema import Draft202012Validator


WIRE_SCHEMA_VERSION = "8"
COMPARISON_DELIVERY_VERSION = "4"
FAMILIES = {"openai_api": "openai_strict", "chatgpt": "openai_strict",
            "anthropic_api": "anthropic_strict", "claude": "anthropic_strict"}
_COMMON = frozenset({"type", "properties", "required", "additionalProperties", "items", "$defs", "$ref",
                     "title", "description", "enum", "anyOf", "format", "pattern"})
_ALLOW = {
    "openai_strict": _COMMON | {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum",
                                "multipleOf", "minItems", "maxItems"},
    "anthropic_strict": _COMMON | {"const", "default", "allOf", "minItems"},
}
_FORMATS = {"date-time", "time", "date", "duration", "email", "hostname", "ipv4", "ipv6", "uuid"}
_EXPLAIN = frozenset({"minLength", "maxLength", "minItems", "maxItems", "minimum", "maximum",
                      "exclusiveMinimum", "exclusiveMaximum", "multipleOf", "uniqueItems",
                      "minProperties", "maxProperties", "default", "examples", "readOnly", "writeOnly"})
# Official limits checked 2026-10-26. Reference multiplicity is unspecified, so
# enforce both serialized and per-use expanded counts, not unique definitions.
# https://developers.openai.com/api/docs/guides/structured-outputs
# https://platform.claude.com/docs/en/build-with-claude/structured-outputs
_BUDGETS = {
    "anthropic_strict": {"unions": 16, "optional_properties": 24},
    "openai_strict": {"object_properties": 5000, "max_nesting_depth": 10,
                      "enum_values": 1000, "string_characters": 120000,
                      "large_enum_string_characters": 15000},
}


class SchemaUnsupported(ValueError):
    def __init__(self):
        super().__init__("review_controls_unsupported")


def comparison_text_delivery(adapter, stage):
    return adapter == "anthropic_api" and stage == "comparison"


def schema_identity(adapter, *, stage=None):
    if adapter not in FAMILIES:
        raise SchemaUnsupported()
    from src.sa.article_review_delivery import DELIVERY_VERSION

    identity = f"{FAMILIES[adapter]}:{WIRE_SCHEMA_VERSION}:host_delivery:{DELIVERY_VERSION}"
    if comparison_text_delivery(adapter, stage):
        identity += f":comparison_non_strict_tool_or_text_json:{COMPARISON_DELIVERY_VERSION}"
    return identity


def anthropic_pattern_supported(pattern):
    """Conservative regex subset; larger/unknown constructs stay local only."""
    return _pattern_supported(pattern, noncapturing=False)


def _pattern_supported(pattern, *, noncapturing):
    if type(pattern) is not str or len(pattern) > 512:
        return False
    marker = r"\(\?(?!:)|\{," if noncapturing else r"\(\?|\{,"
    if re.search(marker, pattern) or any(
            m.group(1).isalnum() and m.group(1) not in "dDsSwW"
            for m in re.finditer(r"\\(.)", pattern)):
        return False
    try:
        compiled = re.compile(pattern)
        parsed = sre_parse.parse(pattern)
    except (re.error, ValueError, OverflowError):
        return False
    if compiled.groupindex or compiled.flags != re.UNICODE:
        return False

    def supported(tokens):
        for op, value in tokens:
            if op in (sre_parse.LITERAL, sre_parse.NOT_LITERAL, sre_parse.ANY):
                continue
            if op == sre_parse.AT and value in (sre_parse.AT_BEGINNING, sre_parse.AT_END):
                continue
            if op == sre_parse.IN:
                if all(k in (sre_parse.LITERAL, sre_parse.RANGE, sre_parse.NEGATE) or
                       k == sre_parse.CATEGORY and v in (sre_parse.CATEGORY_DIGIT, sre_parse.CATEGORY_NOT_DIGIT,
                           sre_parse.CATEGORY_SPACE, sre_parse.CATEGORY_NOT_SPACE,
                           sre_parse.CATEGORY_WORD, sre_parse.CATEGORY_NOT_WORD) for k, v in value):
                    continue
            if op == sre_parse.SUBPATTERN and value[1:3] == (0, 0) and supported(value[3]):
                continue
            if op == sre_parse.BRANCH and all(supported(branch) for branch in value[1]):
                continue
            if op in (sre_parse.MAX_REPEAT, sre_parse.MIN_REPEAT):
                low, high, body = value
                if low <= 256 and (high == sre_parse.MAXREPEAT or high <= 256) and supported(body):
                    continue
            return False
        return True

    return supported(parsed)


def _anthropic_pattern(pattern):
    # Admission of the original forbids backreferences/conditionals, so adding
    # captures cannot change the matched language. Never edit escaped literals
    # or character classes. Residual '(?' constructs remain local constraints.
    if not _pattern_supported(pattern, noncapturing=True):
        return None
    converted = re.sub(r"\\.|\[\^?\]?(?:\\.|[^\\\]])*\]|\(\?:",
                       lambda match: "(" if match[0] == "(?:" else match[0], pattern)
    return converted if anthropic_pattern_supported(converted) else None


def _reference(root, reference):
    if type(reference) is not str or not reference.startswith("#/$defs/"):
        raise SchemaUnsupported()
    name = reference.removeprefix("#/$defs/")
    if "/" in name or "~" in name or name not in root.get("$defs", {}):
        raise SchemaUnsupported()
    return root["$defs"][name]


def _check_references(root, node, active=(), checked=None):
    if checked is None:
        checked = set()
    if type(node) is not dict:
        raise SchemaUnsupported()
    if id(node) in checked:
        return
    if "$ref" in node:
        ref = node["$ref"]
        target = _reference(root, ref)
        # Recursive contracts are outside the reviewed article-review dialect.
        if ref in active:
            raise SchemaUnsupported()
        _check_references(root, target, (*active, ref), checked)
    for key in ("properties", "$defs"):
        for child in node.get(key, {}).values():
            _check_references(root, child, active, checked)
    if "items" in node:
        _check_references(root, node["items"], active, checked)
    for key in ("anyOf", "oneOf", "allOf"):
        for child in node.get(key, []):
            _check_references(root, child, active, checked)
    checked.add(id(node))


def schema_complexity(schema):
    """Fresh JSON-compatible raw and conservatively expanded schema counts.

    Raw counts include definition bodies once. Expanded counts follow each ref
    occurrence, every alternative, and one array item schema, not maxItems.
    Definition names count once in both views, even if unused. Nesting includes
    both object and array containers; refs/unions do not themselves add a level.
    oneOf counts as a union for canonical inventories. No wire refs are inlined.
    This is a local admission bound, not a provider grammar-compilation promise.
    """
    try:
        Draft202012Validator.check_schema(schema)
        _check_references(schema, schema)
        memo = {}

        def count(node, expanded):
            cache_key = (id(node), expanded)
            if cache_key in memo:
                return memo[cache_key]
            properties = node.get("properties", {})
            definitions = node.get("$defs", {}) if not expanded else {}
            enums = node.get("enum", [])
            enum_chars = sum(len(value) for value in enums if type(value) is str)
            definition_chars = sum(map(len, definitions))
            types = node.get("type", [])
            types = [types] if type(types) is str else types
            depth = int(bool(set(types) & {"object", "array"}) or bool(properties))
            result = dict(
                unions=sum(key in node for key in ("anyOf", "oneOf")) +
                       int(type(node.get("type")) is list),
                optional_properties=len(set(properties) - set(node.get("required", []))),
                object_properties=len(properties), max_nesting_depth=depth,
                enum_values=len(enums), definition_name_characters=definition_chars,
                string_characters=sum(map(len, properties)) + definition_chars + enum_chars +
                    (len(node["const"]) if type(node.get("const")) is str else 0),
                large_enum_string_characters=enum_chars if len(enums) > 250 else 0,
            )

            def add(child, offset=0):
                for key, value in count(child, expanded).items():
                    if key == "max_nesting_depth":
                        result[key] = max(result[key], offset + value)
                    elif key == "large_enum_string_characters":
                        result[key] = max(result[key], value)
                    else:
                        result[key] += value

            for child in properties.values():
                add(child, depth)
            if "items" in node:
                add(node["items"], depth)
            for key in ("anyOf", "oneOf", "allOf"):
                for child in node.get(key, []):
                    add(child)
            for child in definitions.values():
                add(child)
            if expanded and "$ref" in node:
                add(_reference(schema, node["$ref"]))
            # Memoize summaries, never materialize an exponentially expanded DAG.
            memo[cache_key] = result
            return result

        raw, expanded = count(schema, False), dict(count(schema, True))
        expanded["definition_name_characters"] = raw["definition_name_characters"]
        expanded["string_characters"] += raw["definition_name_characters"]
        return {"raw": raw, "expanded": expanded}
    except SchemaUnsupported:
        raise
    except Exception:
        raise SchemaUnsupported() from None


def _check_complexity(schema, family):
    for counts in schema_complexity(schema).values():
        if any(counts[key] > limit for key, limit in _BUDGETS[family].items()):
            raise SchemaUnsupported()


def _contains_reference(value):
    if isinstance(value, dict):
        return "$ref" in value or any(_contains_reference(child) for child in value.values())
    return isinstance(value, list) and any(_contains_reference(child) for child in value)


def _simplify_anyof(node):
    if "anyOf" not in node:
        return node
    branches = {}
    for branch in node["anyOf"]:
        key = json.dumps(branch, sort_keys=True, ensure_ascii=True, allow_nan=False)
        branches.setdefault(key, branch)
    node = {**node, "anyOf": list(branches.values())}
    if len(branches) != 1:
        return node
    branch = next(iter(branches.values()))
    # Collapsing a singleton must not overwrite an intersecting constraint.
    annotations = {"title", "description", "default"}
    if any(json.dumps(node[key], sort_keys=True) != json.dumps(branch[key], sort_keys=True)
           for key in (node.keys() & branch.keys()) - annotations):
        return node
    result = {**branch, **{key: value for key, value in node.items() if key != "anyOf"}}
    if branch.get("description") and node.get("description"):
        result["description"] = branch["description"] + "\n" + node["description"]
    return result


def _omit_optional_null(prop, converted, original):
    branches = prop.get("anyOf", [])
    if ("default" not in prop or prop["default"] is not None or len(branches) != 2
            or {"type": "null"} not in branches or not original.evolve(schema=prop).is_valid(None)):
        return converted
    value = next((branch for branch in branches if branch != {"type": "null"}), None)
    if value is None or original.evolve(schema=value).is_valid(None):
        return converted
    remaining = [branch for branch in converted.get("anyOf", []) if branch != {"type": "null"}]
    if len(remaining) != 1:
        return converted
    narrowed = _simplify_anyof({**converted, "anyOf": remaining})
    narrowed.pop("default", None)
    narrowed["description"] = (narrowed.get("description", "") +
        "\nWire encoding: omit this optional property for null; explicit null is not emitted.").strip()
    return narrowed


def _transform_schema(schema, *, family, strict=True):
    """Project a wire encoding without changing the canonical validator.

    OpenAI requires explicit property presence; only valid declared defaults
    justify adding optional properties to required. Values are never rewritten
    and null is never added. Existing fully materialized instances stay valid.
    Anthropic encodes optional nullable/default-null properties by omission;
    explicit null is deliberately excluded on the wire, still valid locally.
    """
    if (family not in _ALLOW or type(schema) is not dict or schema.get("type") != "object"
            or type(strict) is not bool or not strict and family != "anthropic_strict"):
        raise SchemaUnsupported()
    try:
        Draft202012Validator.check_schema(schema)
        _check_references(schema, schema)
        original = Draft202012Validator(schema)
        omitted_nulls = []

        def visit(node):
            if type(node) is not dict:
                raise SchemaUnsupported()
            if "type" in node and type(node["type"]) is not str:
                raise SchemaUnsupported()
            result, notes = {}, []
            for key, value in node.items():
                if key == "discriminator":
                    if (type(value) is not dict or set(value) - {"propertyName", "mapping"}
                            or "oneOf" not in node):
                        raise SchemaUnsupported()
                    continue
                if key == "oneOf":
                    if "anyOf" in node:
                        raise SchemaUnsupported()
                    result["anyOf"] = [visit(child) for child in value]
                    notes.append("oneOf: exactly one original branch must match")
                    continue
                if key == "const" and family == "openai_strict":
                    if "enum" in node and node["enum"] != [value]:
                        raise SchemaUnsupported()
                    result["enum"] = [deepcopy(value)]
                    continue
                if key in ("properties", "$defs"):
                    result[key] = {name: visit(child) for name, child in value.items()}
                    continue
                if key in ("anyOf", "allOf"):
                    if key not in _ALLOW[family] or key == "allOf" and _contains_reference(value):
                        raise SchemaUnsupported()
                    result[key] = [visit(child) for child in value]
                    continue
                if key == "items":
                    result[key] = visit(value)
                    continue
                if key == "pattern" and family == "anthropic_strict":
                    notes.append("pattern: " + value)
                    continue
                allowed = key in _ALLOW[family]
                if family == "anthropic_strict":
                    allowed = allowed and not (key == "minItems" and value not in (0, 1))
                if key == "format":
                    allowed = allowed and value in (_FORMATS | ({"uri"} if family == "anthropic_strict" else set()))
                if allowed:
                    result[key] = deepcopy(value)
                elif key in _EXPLAIN or key in ("pattern", "format"):
                    notes.append(key + ": " + (value if type(value) is str else
                        json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False)))
                else:
                    raise SchemaUnsupported()
            if node.get("type") == "object":
                if node.get("additionalProperties") is not False:
                    raise SchemaUnsupported()
                if family == "openai_strict":
                    for name, prop in node.get("properties", {}).items():
                        if name not in node.get("required", []):
                            if "default" not in prop or not original.evolve(schema=prop).is_valid(prop["default"]):
                                raise SchemaUnsupported()
                    result["required"] = list(node.get("properties", {}))
                else:
                    for name, prop in node.get("properties", {}).items():
                        if name not in node.get("required", []):
                            converted = result["properties"][name]
                            narrowed = _omit_optional_null(prop, converted, original)
                            result["properties"][name] = narrowed
                            if narrowed is not converted:
                                omitted_nulls.append(narrowed)
            if notes:
                result["description"] = (result.get("description", "") + "\nOriginal local constraints: " +
                                         "; ".join(notes)).strip()
            return _simplify_anyof(result) if family == "anthropic_strict" else result

        result = visit(schema)
        Draft202012Validator.check_schema(result)
        projected = Draft202012Validator(result)
        # Recheck against converted ref targets, which can have weaker constraints.
        if any(projected.evolve(schema=prop).is_valid(None) for prop in omitted_nulls):
            raise SchemaUnsupported()
        if strict:
            _check_complexity(result, family)
        return result
    except SchemaUnsupported:
        raise
    except Exception:
        raise SchemaUnsupported() from None


@lru_cache(maxsize=32)
def _converted_json(original_json, family, version, strict):
    # Cache only immutable contract text, never requests, account data or results.
    return json.dumps(_transform_schema(json.loads(original_json), family=family, strict=strict),
                      sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def transform_schema(schema, *, family, strict=True):
    """Return a fresh projection; repeated admission checks reuse pure work only."""
    try:
        encoded = json.dumps(schema, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
        if json.loads(encoded) != schema:
            raise SchemaUnsupported()
        return json.loads(_converted_json(encoded, family, WIRE_SCHEMA_VERSION, strict))
    except SchemaUnsupported:
        raise
    except Exception:
        raise SchemaUnsupported() from None


def provider_schema(schema, *, adapter, stage=None):
    """Adapter boundary maps unsupported dialects to the existing reason code."""
    from src.sa.article_review_route import ReviewUnavailable

    try:
        schema_identity(adapter, stage=stage)
        return transform_schema(schema, family=FAMILIES[adapter],
                                strict=not comparison_text_delivery(adapter, stage))
    except SchemaUnsupported:
        raise ReviewUnavailable("review_controls_unsupported") from None
