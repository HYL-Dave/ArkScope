"""Bounded repair coordinates, never source prose or suggested judgments."""

from typing import Annotated, Literal

from jsonschema import ValidationError as SchemaError
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError, field_validator, model_validator

from src.sa.article_review_diagnostics import _schema_location, safe_location


class RepairIssue(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    kind: Literal["schema", "missing_gap", "extra_gap", "gap_judgment"]
    location: str = Field(max_length=512)
    rule: Literal["maxLength", "minLength", "maxItems", "minItems", "type", "required",
                  "additionalProperties", "enum", "pattern", "schema",
                  "gap_row_required", "gap_row_unexpected", "target_gap_requires_abstention",
                  "event_gap_requires_uncertain_assessment", "gap_impact_conflicts_with_judgment"]
    limit: int | None = Field(default=None, ge=0, exclude_if=lambda v: v is None)
    expected_type: Literal["array", "object", "string", "integer", "number", "boolean", "null"] | None = Field(
        default=None, exclude_if=lambda v: v is None)
    gap_ref: str | None = Field(default=None, pattern=r"^gap-[1-9][0-9]*$", max_length=32,
                                exclude_if=lambda v: v is None)
    target_ref: str | None = Field(default=None, pattern=r"^tgt-[1-9][0-9]*$", max_length=32,
                                   exclude_if=lambda v: v is None)
    impact: Literal["non_material", "material", "unresolved"] | None = Field(
        default=None, exclude_if=lambda v: v is None)
    judgments: tuple[Literal["relations", "negative_stock_decisions", "abstentions",
                            "supported", "not_supported", "insufficient", "contradictory"], ...] = Field(
        default=(), max_length=7, exclude_if=lambda v: not v)
    allowed_fixes: tuple[Literal["gap_non_material_with_judgment_specific_reason",
                                "assessment_insufficient_or_contradictory",
                                "gap_non_material_with_conclusion_specific_reason", "abstain_for_target"], ...] = Field(
        default=(), max_length=2, exclude_if=lambda v: not v)

    @field_validator("location")
    @classmethod
    def structural_location(cls, value):
        if safe_location(value.split(".") if value else ()) != value:
            raise ValueError("completion_feedback_invalid")
        return value

    @field_validator("judgments", "allowed_fixes", mode="before")
    @classmethod
    def recorded_judgments(cls, value):
        return tuple(value) if type(value) is list else value

    @model_validator(mode="after")
    def complete_alternatives(self):
        # Legacy records retain their old names and absent fields verbatim.
        if self.rule == "gap_impact_conflicts_with_judgment":
            expected = {
                "event_gap_assessments": ("gap_non_material_with_judgment_specific_reason",
                                          "assessment_insufficient_or_contradictory"),
                "target_gap_assessments": ("gap_non_material_with_conclusion_specific_reason", "abstain_for_target"),
            }.get(self.location)
            if self.kind != "gap_judgment" or self.allowed_fixes != expected:
                raise ValueError("completion_feedback_invalid")
        return self


# At most 1024 missing rows and 1024 unexpected rows in a bounded comparison.
RepairIssues = Annotated[tuple[RepairIssue, ...], Field(max_length=2048),
                        BeforeValidator(lambda value: tuple(value) if type(value) is list else value)]


def schema_issues(error):
    """Copy only schema-owned limits and declared structural field locations."""
    if isinstance(error, SchemaError):
        rule = error.validator
        path = _schema_location(error)
        if rule == "required" and isinstance(error.instance, dict):
            fields = sorted(name for name in error.validator_value if name not in error.instance)
            return tuple(RepairIssue(kind="schema", location=safe_location((*path, name)), rule="required")
                         for name in fields[:8])
        allowed = {"maxLength", "minLength", "maxItems", "minItems", "type",
                   "additionalProperties", "enum", "pattern"}
        rule = rule if rule in allowed else "schema"
        limit = error.validator_value if rule in {"maxLength", "minLength", "maxItems", "minItems"} else None
        expected = error.validator_value if rule == "type" and type(error.validator_value) is str else None
        return (RepairIssue(kind="schema", location=safe_location(path), rule=rule,
                            limit=limit, expected_type=expected),)
    if isinstance(error, ValidationError):
        issues = []
        for item in error.errors(include_input=False, include_url=False)[:8]:
            rule, key = {"string_too_long": ("maxLength", "max_length"),
                         "string_too_short": ("minLength", "min_length"),
                         "missing": ("required", None)}.get(item["type"], ("schema", None))
            limit = item.get("ctx", {}).get(key) if key else None
            issues.append(RepairIssue(kind="schema", location=safe_location(item["loc"], error_type=item["type"]),
                                      rule=rule, limit=limit))
        return tuple(issues)
    return ()


def collect_schema_issues(errors):
    """Stable top eight structural issues, without retaining unbounded error text."""
    selected = {}
    for error in errors:
        for item in schema_issues(error):
            path = tuple((0, int(part)) if part.isdigit() else (1, part)
                         for part in item.location.split("."))
            key = (path, item.rule, item.limit if item.limit is not None else -1, item.expected_type or "")
            selected[key] = item
        selected = dict(sorted(selected.items())[:8])
    return tuple(selected.values())
