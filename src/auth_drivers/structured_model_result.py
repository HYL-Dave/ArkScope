"""Validate structured model responses without dispatching requests."""

import json
from typing import Any

from jsonschema import Draft202012Validator, ValidationError

from src.model_capabilities import capability_for


class WebModelError(RuntimeError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _field(value: Any, name: str, default=None):
    return value.get(name, default) if isinstance(value, dict) else getattr(value, name, default)


def require_response_model(value: Any, selected: str) -> None:
    actual = _field(value, "model")
    expected_capability = capability_for(selected)
    actual_capability = capability_for(actual) if isinstance(actual, str) else None
    if (actual_capability is None or expected_capability is None
            or actual_capability.id != expected_capability.id):
        raise WebModelError("execution_identity_changed")


def validate_output(value: Any, schema: dict) -> dict:
    def unique_object(pairs):
        result = {}
        for key, item in pairs:
            if key in result:
                raise ValueError("duplicate key")
            result[key] = item
        return result

    def invalid_constant(value):
        raise ValueError("invalid JSON constant")

    try:
        if isinstance(value, str):
            value = json.loads(value, object_pairs_hook=unique_object, parse_constant=invalid_constant)
        if not isinstance(value, dict):
            raise ValueError("not an object")
        json.dumps(value, allow_nan=False)
        Draft202012Validator(schema).validate(value)
    except (ValueError, TypeError, ValidationError) as exc:
        from src.sa.article_review_diagnostics import observe_error

        observe_error(exc, phase="wire_validation")
        raise WebModelError("model_output_invalid") from None
    return value
