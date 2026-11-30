"""Bounded failure evidence, independent of routing, credentials and storage.

Only typed status, bounded identifiers and fixed diagnostic codes are projected.
Provider error prose is matched in memory only and is never diagnostic data.
"""

from __future__ import annotations

import asyncio
import json
import re
import socket
import ssl
import time
from typing import Annotated, Literal, get_args, get_origin

import httpx
import httpx2
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError, field_validator, model_validator

from src.agents.shared.output_boundary import OutputBoundaryError, OutputGuard, current_output_guard
from src.sa.article_review_diagnostics import DiagnosticSummary, safe_location, safe_location_text
from src.sa.article_review_feedback import RepairIssues
from src.sa.article_review_rate_limit import RateRejection, OverloadRejection, rate_limit_rejection, overload_rejection

FailureKind = Literal["local_admission", "network", "dns", "tls", "timeout", "http", "provider",
                      "response_structure", "response_validation", "cleanup", "transport"]
FailureDetail = Literal[
    "rate_wait_exhausted", "overload_wait_exhausted",
    "schema_limit_union", "schema_limit_optional", "schema_too_complex", "schema_regex", "schema_unsupported", "other",
    "response_object", "model_mismatch", "response_status", "response_terminal_conflict", "sdk_response_validation",
    "usage_invalid", "usage_over_limit", "output_shape", "reasoning_item", "message_shape",
    "message_annotations", "message_content_type", "message_text_type", "unexpected_item_type",
    "output_bytes", "message_count", "json_duplicate_key", "json_nonfinite", "json_invalid",
    "json_object", "json_bytes", "canonical_schema", "canonical_model", "output_secret",
    "delivery_quote_missing", "delivery_quote_ambiguous", "delivery_reference_invalid",
    "delivery_context_invalid", "delivery_schema_invalid", "delivery_canonical_invalid",
    "delivery_wire_limit", "delivery_expanded_limit",
    "compact_schema_invalid", "compact_input_invalid", "compact_result_bound", "compact_payload_invalid",
    "compact_duplicate_reference", "compact_reference_invalid", "compact_single_article_required",
    "compact_gap_scope", "compact_cross_article_reference", "compact_decision_bound", "compact_target_kind",
    "compact_coverage_invalid", "compact_event_scope", "compact_context_fields",
    "anthropic_response_object", "anthropic_stop_reason", "anthropic_content_shape",
    "anthropic_tool_shape", "anthropic_text_order", "anthropic_thinking_order",
    "anthropic_item_type", "anthropic_tool_missing", "anthropic_refusal_tool", "anthropic_server_tool",
    "anthropic_delivery_conflict", "anthropic_unexpected_tool", "anthropic_text_json_missing",
    "anthropic_text_json_multiple", "anthropic_text_json_surrounding_text", "anthropic_text_json_invalid",
    "anthropic_text_json_duplicate_key", "anthropic_text_json_nonfinite", "anthropic_text_json_prose",
    "anthropic_text_json_object", "anthropic_text_json_fence",
    "chatgpt_envelope", "chatgpt_usage_limit", "chatgpt_output_bytes", "chatgpt_output_secret",
    "transport_provenance", "transport_bytes", "transport_secret",
    "result_json_object", "result_json_bytes", "result_status",
    "claude_api_error", "claude_model_mismatch", "claude_stream_end", "claude_message_bytes", "claude_message_encoding",
    "claude_stream_bytes", "claude_system_sequence", "claude_init_tools", "claude_init_mcp",
    "claude_init_session", "claude_before_init", "claude_assistant_parent", "claude_assistant_error",
    "claude_structured_tool", "claude_unexpected_tool", "claude_assistant_block", "claude_user_origin",
    "claude_user_content", "claude_tool_result", "claude_message_type", "claude_result_session",
    "claude_rate_limited", "claude_rate_limit_invalid", "claude_rate_limit_session",
    "claude_notice_session", "claude_conversation_reset",
    "claude_result_permission_denials", "claude_result_deferred_tool", "claude_result_origin",
    "claude_result_api_status", "claude_result_turns", "claude_usage_provider", "claude_usage_web_search",
    "claude_result_subtype", "claude_result_error", "claude_result_errors", "claude_result_terminal_reason",
    "claude_result_stop_reason", "claude_result_text", "claude_result_text_bytes", "claude_output_schema",
    "claude_output_bytes", "claude_envelope_bytes", "claude_envelope_secret", "claude_final_bytes",
    "claude_final_secret", "claude_usage_shape", "claude_final_schema", "claude_final_model",
    "claude_subtype_execution_error", "claude_subtype_max_turns",
    "claude_subtype_structured_output_retries", "claude_subtype_budget_error",
    "claude_terminal_max_turns", "claude_terminal_aborted_streaming", "claude_terminal_aborted_tools",
    "claude_terminal_budget_exhausted", "claude_stop_sequence", "claude_stop_pause_turn", "claude_stop_tool_deferred",
    "claude_terminal_structured_output_retry_exhausted", "claude_terminal_blocking_limit",
    "claude_terminal_rapid_refill_breaker", "claude_terminal_prompt_too_long", "claude_terminal_image_error",
    "claude_terminal_model_error", "claude_terminal_api_error", "claude_terminal_malformed_tool_use_exhausted",
    "claude_terminal_stop_hook_prevented", "claude_terminal_hook_stopped", "claude_terminal_tool_deferred",
    "claude_terminal_background_requested", "claude_terminal_tool_deferred_unavailable", "claude_terminal_turn_setup_failed",
    "siwc_output_validation", "siwc_value_bytes", "siwc_envelope_bytes", "siwc_tree_bytes",
    "siwc_tree_depth", "siwc_tree_type", "siwc_secret_echo", "siwc_delta_type", "siwc_visible_bytes",
    "siwc_terminal_duplicate", "siwc_terminal_type", "siwc_terminal_status", "siwc_terminal_missing",
    "siwc_done_index", "siwc_done_duplicate", "siwc_done_gap", "siwc_done_count",
    "siwc_done_after_terminal", "siwc_done_mismatch",
]
CleanupStep = Literal["stream", "child", "reap"]
PROVIDER_MESSAGE_LIMIT = 16384
PROVIDER_DETAIL_RULES = (
    ("schema_limit_union", re.compile(r"(?:too many|max(?:imum)?|limit|exceed).{0,100}(?:union|anyof)|"
                                     r"(?:union|anyof).{0,100}(?:too many|max(?:imum)?|limit|exceed)", re.I)),
    ("schema_limit_optional", re.compile(r"(?:too many|max(?:imum)?|limit|exceed).{0,100}optional|"
                                        r"optional.{0,100}(?:too many|max(?:imum)?|limit|exceed)", re.I)),
    ("schema_too_complex", re.compile(r"(?:schema|grammar).{0,100}(?:too complex|too large|too big|size|complexity)|"
                                     r"(?:too complex|too large|too big|size|complexity).{0,100}(?:schema|grammar)", re.I)),
    ("schema_regex", re.compile(r"\b(?:regex(?:p)?|pattern|regular\s+expression)\b", re.I)),
    ("schema_unsupported", re.compile(r"(?:unsupported|not supported|not permitted).{0,100}(?:schema|keyword)|"
                                     r"(?:schema|keyword).{0,100}(?:unsupported|not supported|not permitted)", re.I)),
)
_IDENTIFIER = re.compile(r"[A-Za-z][A-Za-z0-9_.\[\]-]{0,95}\Z", re.ASCII)
_DANGEROUS = re.compile(r"(?:sk-|bearer|authorization|password|secret|access_token|refresh_token|eyJ)", re.I)
_FIELD_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,95}\Z", re.ASCII)
SDKMessageType = Literal["SystemMessage", "AssistantMessage", "UserMessage", "ResultMessage",
                         "StreamEvent", "RateLimitEvent", "ConversationResetMessage", "HookEventMessage",
                         "TaskStartedMessage", "TaskProgressMessage", "TaskNotificationMessage",
                         "TaskUpdatedMessage", "MirrorErrorMessage", "unknown"]
RateLimitStatus = Literal["allowed", "allowed_warning", "rejected"]
RateLimitType = Annotated[str, Field(max_length=96)]


def _identifier(value, *, secrets=()):
    if (type(value) is not str or len(value) > 96 or not _IDENTIFIER.fullmatch(value)
            or _DANGEROUS.search(value)):
        return None
    try:
        OutputGuard(secrets).check(value)
        guard = current_output_guard()
        if guard is not None:
            guard.check(value)
    except OutputBoundaryError:
        return None
    return value


def _field_identifier(value):
    if type(value) is not str or not _FIELD_IDENTIFIER.fullmatch(value):
        return None
    try:
        guard = current_output_guard()
        if guard is not None:
            guard.check(value)
    except OutputBoundaryError:
        return None
    return value


class ValidationLocation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    loc: str = Field(max_length=512)
    type: str = Field(max_length=96)

    @model_validator(mode="before")
    @classmethod
    def structural_location(cls, value):
        if type(value) is dict and "loc" in value:
            return {**value, "loc": safe_location_text(value["loc"], error_type=value.get("type"))}
        return value

    @field_validator("loc", mode="before")
    @classmethod
    def safe_location(cls, value):
        if type(value) is not str or len(value) > 512:
            raise ValueError("invalid validation location")
        parts = value.split(".") if value else []
        if any(part != "[key]" and not re.fullmatch(r"[0-9]{1,20}", part)
               and _field_identifier(part) is None for part in parts):
            raise ValueError("invalid validation location")
        OutputGuard().check(value)
        guard = current_output_guard()
        if guard is not None:
            guard.check(value)
        return value

    @field_validator("type", mode="before")
    @classmethod
    def safe_error_type(cls, value):
        return _field_identifier(value) or "unknown"


class RateLimitObservation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    status: RateLimitStatus
    rate_limit_type: RateLimitType | None = None

    @field_validator("rate_limit_type", mode="before")
    @classmethod
    def safe_window_name(cls, value):
        # Window names are optional telemetry, not the permission to continue.
        return _identifier(value)


def _note_name(value, *, secrets=()):
    if (type(value) is not str or len(value) > 96
            or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*", value, re.ASCII)
            or _identifier(value, secrets=secrets) is None):
        return "unknown"
    return value


class StreamNote(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    type: str
    subtype: str | None = None
    count: int = Field(ge=1, le=2147483647)

    @field_validator("type", "subtype", mode="before")
    @classmethod
    def safe_name(cls, value, info):
        return None if value is None and info.field_name == "subtype" else _note_name(value)


StreamNotes = Annotated[tuple[StreamNote, ...], Field(min_length=1, max_length=16),
                       BeforeValidator(lambda value: tuple(value) if type(value) in (tuple, list) else value)]


class StreamNoteCollector:
    """Keep 15 named categories plus an overflow bucket, never event contents."""

    def __init__(self, *, secrets=()):
        self.secrets = secrets
        self._counts = {}

    def add(self, kind, subtype=None):
        key = (_note_name(kind, secrets=self.secrets),
               _note_name(subtype, secrets=self.secrets) if subtype is not None else None)
        if key not in self._counts and len(self._counts) >= 15:
            key = ("other", None)
        self._counts[key] = min(self._counts.get(key, 0) + 1, 2147483647)

    def snapshot(self):
        return [StreamNote(type=kind, subtype=subtype, count=count).model_dump(exclude_none=True)
                for (kind, subtype), count in self._counts.items()] or None

    def attach(self, failure):
        notes = self.snapshot()
        if not notes:
            return failure
        return ReviewFailure.model_validate({**failure.model_dump(exclude_none=True), "stream_notes": notes})


class ReviewFailure(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    kind: FailureKind
    http_status: int | None = Field(default=None, ge=100, le=599)
    provider_type: str | None = None
    provider_code: str | None = None
    provider_param: str | None = None
    cleanup_failed: Literal[True] | None = None
    cleanup_confirmed: Literal[True] | None = None
    detail: FailureDetail | None = None
    cleanup_steps: tuple[CleanupStep, ...] | None = Field(default=None, min_length=1, max_length=3)
    validation_errors: tuple[ValidationLocation, ...] | None = Field(default=None, min_length=1, max_length=8)
    repair_issues: RepairIssues = Field(default=(), exclude_if=lambda v: not v)
    sdk_message_type: SDKMessageType | None = None
    system_subtype: str | None = None
    rate_limit_status: RateLimitStatus | None = None
    rate_limit_type: RateLimitType | None = None
    stream_notes: StreamNotes | None = None
    rate_rejection: RateRejection | None = Field(default=None, exclude_if=lambda v: v is None)
    overload_rejection: OverloadRejection | None = Field(default=None, exclude_if=lambda v: v is None)
    diagnostics: DiagnosticSummary | None = None

    @model_validator(mode="after")
    def consistent_cleanup(self):
        if self.cleanup_confirmed and (self.cleanup_failed or self.cleanup_steps):
            raise ValueError("conflicting_cleanup_evidence")
        return self

    @field_validator("validation_errors", mode="before")
    @classmethod
    def bounded_locations(cls, value):
        return tuple(item.model_dump() if isinstance(item, ValidationLocation) else item
                     for item in value) if type(value) in (tuple, list) else value

    @field_validator("system_subtype", mode="before")
    @classmethod
    def safe_subtype(cls, value):
        return _field_identifier(value)

    @field_validator("cleanup_steps", mode="before")
    @classmethod
    def fixed_cleanup_steps(cls, value):
        if type(value) in (tuple, list):
            if any(type(step) is not str or step not in {"stream", "child", "reap"} for step in value):
                raise ValueError("invalid cleanup step")
            if len(set(value)) != len(value):
                raise ValueError("duplicate cleanup step")
            return tuple(value)
        return value

    @field_validator("provider_type", "provider_code", "provider_param", "rate_limit_type", mode="before")
    @classmethod
    def safe_identifier(cls, value):
        return _identifier(value)


def safe_failure(value, *, secrets=()) -> ReviewFailure | None:
    """Recheck stored/attached diagnostics before they cross another boundary."""
    if isinstance(value, ReviewFailure):
        value = value.model_dump(exclude_none=True, warnings=False)
    if type(value) is not dict:
        return None
    try:
        result = ReviewFailure.model_validate(value)
        fields = {name: _identifier(getattr(result, name), secrets=secrets)
                  for name in ("provider_type", "provider_code", "provider_param", "rate_limit_type")}
        result = result.model_copy(update=fields)
        projected = result.model_dump(mode="json", exclude_none=True)
        OutputGuard(secrets).check(projected)
        guard = current_output_guard()
        if guard is not None:
            guard.check(projected)
        return result
    except (ValidationError, OutputBoundaryError):
        return None


def _sdk_event_branch(chain):
    """Diagnostic selection only; never parse, repair or accept a response here."""
    from openai import APIResponseValidationError
    from openai.types.responses import ResponseStreamEvent

    for error in chain:
        if not isinstance(error, APIResponseValidationError) or type(error.body) is not dict:
            continue
        kind = error.body.get("type")
        if type(kind) is not str:
            continue
        union = ResponseStreamEvent
        if get_origin(union) is Annotated:
            union = get_args(union)[0]
        for model in get_args(union):
            field = getattr(model, "model_fields", {}).get("type")
            if field is not None and get_origin(field.annotation) is Literal and kind in get_args(field.annotation):
                return model.__name__
    return None


def _validation_locations(chain, *, secrets):
    """Keep only the first eight locations/types; no input, context or prose."""
    for error in chain:
        if not isinstance(error, ValidationError):
            continue
        result = []
        entries = error.errors(include_input=False, include_context=False, include_url=False)
        branch = _sdk_event_branch(chain)
        selected = [entry for entry in entries if entry["loc"] and entry["loc"][0] == branch] if branch else []
        for entry in (selected or entries)[:8]:
            try:
                item = ValidationLocation(loc=safe_location(entry["loc"], error_type=entry["type"]),
                    type=entry["type"])
                OutputGuard(secrets).check(item.model_dump())
                result.append(item)
            except (ValidationError, OutputBoundaryError):
                continue
        return tuple(result) or None
    return None


def failure_dict(value, *, secrets=()) -> dict | None:
    result = safe_failure(value, secrets=secrets)
    return result.model_dump(mode="json", exclude_none=True) if result is not None else None


def failure_for_code(code, *, detail: FailureDetail | None = None) -> ReviewFailure:
    """Map legacy owner codes without retaining them or accepting provider prose."""
    if code == "review_timeout":
        kind = "timeout"
    elif code == "review_cleanup_failed":
        kind = "cleanup"
    elif code in {"review_result_invalid", "review_result_limit"}:
        kind = "response_structure"
    elif code in {"review_dossier_not_validated", "review_comparison_not_validated", "trial_result_invalid"}:
        kind = "response_validation"
    elif code in {"review_transport_failed", "review_uncertain_dispatch"}:
        kind = "transport"
    elif type(code) is str and code.startswith(("review_", "relationship_")):
        kind = "local_admission"
    else:
        kind = "transport"
    return ReviewFailure(kind=kind, detail=detail)


def provider_detail(message) -> FailureDetail | None:
    """Classify bounded decoded error prose without retaining it or its matches."""
    if type(message) is not str:
        return None
    if len(message) <= PROVIDER_MESSAGE_LIMIT:
        for detail, pattern in PROVIDER_DETAIL_RULES:
            if pattern.search(message):
                return detail
    return "other"


def provider_failure(error, *, http_status=None, secrets=()) -> ReviewFailure:
    """Project an error JSON object, never an arbitrary body or exception repr."""
    status = http_status if type(http_status) is int and 100 <= http_status <= 599 else None
    fields = {}
    if type(error) is dict:
        fields = {"provider_" + name: _identifier(error.get(name), secrets=secrets)
                  for name in ("type", "code", "param")}
    detail = provider_detail(error.get("message")) if type(error) is dict else None
    return ReviewFailure(kind="http" if status is not None else "provider", http_status=status, detail=detail, **fields)


def classify_failure(exc: BaseException, *, phase: FailureKind = "transport", secrets=()) -> ReviewFailure:
    from claude_agent_sdk._errors import MessageParseError
    from src.sa.article_review_diagnostics import (
        current_diagnostics, observe_openai_response, observe_anthropic_response, observe_claude_result,
    )

    failure = _classify_failure(exc, phase=phase, secrets=secrets)
    capture = current_diagnostics()
    if capture is None:
        return failure
    capture.add_secrets(secrets)
    if failure.detail == "sdk_response_validation":
        current, seen = exc, set()
        for _ in range(8):
            if current is None or id(current) in seen:
                break
            seen.add(id(current))
            if isinstance(current, MessageParseError):
                body = current.data
                if type(body) is dict and body.get("type") == "result":
                    observe_claude_result(body, raw=True)
                elif type(body) is dict and body.get("type") == "assistant":
                    observe_anthropic_response(body.get("message"))
            else:
                body = getattr(current, "body", None)
                if type(body) is dict:
                    # Only visible answer/usage fields, never full SDK bodies.
                    if body.get("type") == "message":
                        observe_anthropic_response(body)
                    else:
                        observe_openai_response(body.get("response", body))
            current = current.__cause__ or current.__context__
    if failure.validation_errors:
        capture.observe_locations(failure.validation_errors, reason_code=failure.detail)
    else:
        capture.observe_error(exc)
    return safe_failure({**failure.model_dump(exclude_none=True),
        "diagnostics": capture.summary()}, secrets=secrets) or failure


def _classify_failure(exc: BaseException, *, phase: FailureKind = "transport", secrets=()) -> ReviewFailure:
    """Walk at most eight typed causes, including exceptions hidden by facades.

    Exception text is never read. SDK status exceptions already contain decoded
    JSON; their error object's message is mapped to a fixed code in memory only.
    """
    from anthropic import APIConnectionError as AnthropicConnection, APIResponseValidationError as AnthropicValidation
    from anthropic import APIStatusError as AnthropicStatus, APITimeoutError as AnthropicTimeout
    from openai import APIConnectionError as OpenAIConnection, APIResponseValidationError as OpenAIValidation
    from openai import APIStatusError as OpenAIStatus, APITimeoutError as OpenAITimeout
    from jsonschema.exceptions import ValidationError as SchemaValidation
    from claude_agent_sdk._errors import MessageParseError

    chain, seen = [], set()
    fallback = None

    def retained(result):
        if fallback is None:
            return result
        fields = {**fallback.model_dump(exclude_none=True), **result.model_dump(exclude_none=True)}
        steps = tuple(dict.fromkeys((*(fallback.cleanup_steps or ()), *(result.cleanup_steps or ()))))
        if steps:
            fields["cleanup_steps"] = steps
        return safe_failure(fields, secrets=secrets) or result

    current = exc
    for _ in range(8):
        if current is None or id(current) in seen:
            break
        seen.add(id(current))
        chain.append(current)
        attached = safe_failure(getattr(current, "failure", None), secrets=secrets)
        if attached is not None and (attached.kind != "transport" or attached.detail is not None):
            return retained(attached)
        if attached is not None and fallback is None:
            # Keep observations while looking for a more specific typed cause.
            fallback = attached
        if isinstance(current, ValidationError):
            for error in current.errors(include_input=False, include_url=False)[:64]:
                cause = error.get("ctx", {}).get("error")
                attached = safe_failure(getattr(cause, "failure", None), secrets=secrets)
                if attached is not None:
                    return retained(attached)
        current = current.__cause__ or current.__context__
    for current in chain:
        from src.sa.article_review_transport_archive import observe_exception
        observe_exception(current)
        if isinstance(current, (OpenAIStatus, AnthropicStatus)):
            body = current.body
            error = body.get("error", body) if type(body) is dict else None
            failure = provider_failure(error, http_status=current.status_code, secrets=secrets)
            rejection = rate_limit_rejection(current.status_code, body, current.response.headers, now=time.time())
            if rejection is not None:
                failure = failure.model_copy(update={"rate_rejection": rejection})
            overload = overload_rejection(current.status_code, body, current.response.headers, now=time.time())
            if overload is not None:
                failure = failure.model_copy(update={"overload_rejection": overload})
            return retained(failure)
    # SDK connection wrappers are less specific than their DNS/TLS causes.
    for kind, classes in (
        ("timeout", (TimeoutError, asyncio.TimeoutError, httpx.TimeoutException, httpx2.TimeoutException,
                     OpenAITimeout, AnthropicTimeout)),
        ("dns", (socket.gaierror,)), ("tls", (ssl.SSLError,)),
        ("network", (httpx.NetworkError, httpx2.NetworkError, OpenAIConnection, AnthropicConnection, ConnectionError)),
        ("response_structure", (OpenAIValidation, AnthropicValidation, MessageParseError)),
        ("response_validation", (ValidationError, SchemaValidation, json.JSONDecodeError)),
    ):
        if any(isinstance(item, classes) for item in chain):
            return retained(ReviewFailure(kind=kind,
                detail="sdk_response_validation" if kind == "response_structure" else None,
                validation_errors=_validation_locations(chain, secrets=secrets)
                    if kind == "response_structure" else None))
    return fallback or ReviewFailure(kind=phase)
