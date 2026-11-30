"""Model delivery projections; canonical contracts remain the acceptance boundary."""

from copy import deepcopy
from itertools import chain
import json

from jsonschema import Draft202012Validator, ValidationError as SchemaError
from pydantic import ValidationError as ModelError


DELIVERY_VERSION = "8"


def wire_output_limit(stage, canonical_limit):
    if stage == "comparison":
        from src.sa.article_review_comparison_delivery import MAX_WIRE_BYTES

        return MAX_WIRE_BYTES
    if stage == "dossier":
        return canonical_limit
    raise ValueError("delivery_stage_invalid")


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def project_content(stage, content):
    if stage == "dossier":
        from src.sa.article_review_dossier_delivery import DossierDelivery, project

        return project(content), DossierDelivery.model_json_schema()
    if stage == "comparison":
        from src.sa.article_review_comparison_delivery import project, response_model

        payload = json.loads(content[0]["text"])
        result = deepcopy(content)
        result[0] = dict(type="text", text=_json(project(payload)))
        return result, response_model(payload).model_json_schema()
    raise ValueError("delivery_stage_invalid")


def decode_result(value, *, wire, stage, limit):
    """Validate delivery, expand bound IDs, then validate the full original schema."""
    from src.sa.article_review_route import ReviewUnavailable
    from src.sa.article_review_failures import FailureDetail, ReviewFailure, ValidationLocation
    from src.sa.article_review_feedback import schema_issues, collect_schema_issues
    from typing import get_args

    detail, issues = None, ()
    from src.sa.article_review_diagnostics import mark_phase, observe_output, observe_error

    def validate_schema(schema, instance):
        nonlocal issues
        errors = Draft202012Validator(schema).iter_errors(instance)
        first = next(errors, None)
        if first is not None:
            issues = collect_schema_issues(chain((first,), errors))
            raise first

    observe_output("delivery_value", value)
    mark_phase("wire_validation")
    try:
        if len(_json(value).encode()) > limit:
            raise ValueError("delivery_wire_limit")
        validate_schema(wire["response_schema"], value)
        mark_phase("expansion")
        if stage == "dossier":
            from src.sa.article_review_dossier_delivery import decode
            from src.sa.article_review_dossiers import DossierResult as Model

            raw = decode(value, wire["canonical_content"])
        else:
            from src.sa.article_review_comparison_delivery import decode
            from src.sa.article_review_decisions import ComparisonResult as Model

            raw = decode(value, json.loads(wire["canonical_content"][0]["text"]))
        encoded = _json(raw)
        from src.sa.article_review_route import _stage
        if len(encoded.encode()) > min(limit, _stage(stage)[2]):
            raise ValueError("delivery_expanded_limit")
        observe_output("canonical_result", raw)
        mark_phase("canonical_validation")
        validate_schema(wire["canonical_schema"], raw)
        Model.model_validate_json(encoded)
        return encoded
    except (SchemaError, ModelError) as exc:
        observe_error(exc)
        detail = "delivery_schema_invalid"
        issues = issues or schema_issues(exc)
    except ValueError as exc:
        observe_error(exc)
        detail = str(exc) if str(exc) in get_args(FailureDetail) else "delivery_canonical_invalid"
    except (KeyError, IndexError, TypeError) as exc:
        observe_error(exc)
        detail = "delivery_reference_invalid"
    code = "review_result_limit" if detail in {
        "delivery_wire_limit", "delivery_expanded_limit", "compact_result_bound", "compact_decision_bound"
    } else "review_result_invalid"
    # No raw validation exception or model-owned values remain in __context__.
    locations = tuple(ValidationLocation(loc=item.location, type=item.rule) for item in issues[:8])
    raise ReviewUnavailable(code, failure=ReviewFailure(kind="response_validation", detail=detail,
        validation_errors=locations or None, repair_issues=issues))


def encode_result(value, request):
    """Offline inverse used to prove canonical fixtures survive the projection."""
    if request["stage"] == "dossier":
        from src.sa.article_review_dossier_delivery import encode

        return encode(value, request["content"])
    from src.sa.article_review_comparison_delivery import encode

    return encode(value, json.loads(request["content"][0]["text"]))
