"""Task-local observations; private response content never becomes an exception.

This module has no filesystem, credential-store or network access. Owners decide
whether to persist a secret-filtered private_record; public boundaries use only
DiagnosticSummary. Observations never repair or accept a provider answer.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
import hashlib
from itertools import islice
import json
import math
import re
import time
from typing import Literal
import weakref

from jsonschema import ValidationError as SchemaError
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from src.llm_payload_limits import MODEL_JSON_STRING_BYTES
from src.agents.shared.output_boundary import (
    MAX_REPRESENTATION_CHARS, OutputBoundaryError, OutputGuard, current_output_guard,
)


MAX_CAPTURE_BYTES = MODEL_JSON_STRING_BYTES
MAX_SNAPSHOTS = 8
MAX_ISSUES = 8
MAX_COLLECTION_ITEMS = 64
MAX_OUTPUT_ITEMS = 4096
# Diagnostics also inspect rejected envelopes, with room beyond the approved cap.
MAX_DIAGNOSTIC_SCAN_ITEMS = 2 * MAX_OUTPUT_ITEMS
MAX_CORRECTIONS = 1024  # 64 dossier claims, each with at most 16 citations.
MAX_DIAGNOSTIC_METADATA_BYTES = 1048576
CorrectionKind = Literal["citation_normalized", "citation_retargeted", "citation_approximate", "stock_relation_relocated",
                         "event_abstention_deduplicated", "alternative_evidence_optional"]
Phase = Literal["local_admission", "request", "provider_response", "json_parse", "wire_validation",
                "expansion", "canonical_validation", "semantic_validation", "cleanup"]
CaptureKind = Literal["response_text", "tool_input", "structured_output", "delivery_value",
                      "canonical_result", "sdk_error_body", "stream_text", "provider_error"]
CaptureStatus = Literal["not_received", "complete", "redacted", "truncated", "unavailable"]
OutputItemKind = Literal["reasoning", "message", "thinking", "redacted_thinking", "text", "tool_use",
                         "function_call", "web_search_call", "other", "malformed"]
OutputItemScope = Literal["openai_response_output", "anthropic_message_content", "claude_assistant_content"]
TerminalStatus = Literal["completed", "incomplete", "failed", "in_progress", "queued", "cancelled",
                         "end_turn", "tool_use", "max_tokens", "stop_sequence", "pause_turn", "refusal",
                         "model_context_window_exceeded", "unknown"]
ReferenceKind = Literal["paragraph", "image", "citation", "claim", "target", "gap", "coverage", "unknown"]
_PHASES = frozenset(Phase.__args__)
_KINDS = frozenset(CaptureKind.__args__)
_OUTPUT_ITEM_KINDS = frozenset(OutputItemKind.__args__) - {"other", "malformed"}
_TERMINAL_STATUSES = frozenset(TerminalStatus.__args__)
_RETENTION_PRIORITY = {"canonical_result": 0, "delivery_value": 1,
    "response_text": 2, "tool_input": 2, "stream_text": 2,
    "structured_output": 3, "sdk_error_body": 3, "provider_error": 3}
_REFERENCE_KINDS = frozenset(ReferenceKind.__args__)
_FIELD = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,95}\Z", re.ASCII)
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z", re.ASCII)
_DANGEROUS = re.compile(r"(?:sk-|bearer|authorization|password|secret|access_token|refresh_token|eyJ)", re.I)
_CURRENT: ContextVar[DiagnosticCapture | None] = ContextVar("article_review_diagnostics", default=None)
# Public paths are structural metadata, not a spelling check on provider keys.
# Unreviewed fields/union branches are masked; opaque mappings mask every child.
_LOCATION_FIELDS = frozenset("""
    schema_version kinds named_subjects claims coverage input_claim_inventory source id name kind subject_ids text evidence
    source_version_sha256 paragraph_id paragraph_ids image_ref_ids ref_id quote start end
    image_sha256 raster_sha256 pixel_sha256 decoder_version width height pixel_format gaps
    article_id claim_id claim_ids claim_ref claim_refs target target_ref gap_ref gap_id gap_index
    relationship role subtype reason reason_code keypoints subject_claim_ids role_claim_ids
    contradiction_claim_ids subject_claims role_claims contradiction_claims counterclaim_assessments
    disposition additional_evidence relations stock_relations other_relations negative_stock_decisions rejected_stock_roles
    abstentions other_abstentions missing_evidence event_id event_choice selected_article_id
    alternatives assessment event_stock_relations event_stock_negatives gap_assessments
    target_gap_assessments event_gap_assessments impact level identity_id period_id
    response output content type status model object usage input_tokens output_tokens total_tokens
    input_tokens_details output_tokens_details cached_tokens reasoning_tokens incomplete_details
    error code message role annotations logprobs refusal delta sequence_number item_id output_index
    content_index created_at parallel_tool_calls tools tool_choice text format temperature top_p
    max_output_tokens store truncation instructions metadata backend_metadata model_usage modelUsage
    input arguments parameters properties headers extra
    ResponseTextDeltaEvent ResponseRefusalDeltaEvent ResponseCompletedEvent ResponseIncompleteEvent
    ResponseFailedEvent ResponseOutputItemDoneEvent ResponseOutputMessage ResponseOutputText
""".split())
_OPAQUE_LOCATION_FIELDS = frozenset({"metadata", "backend_metadata", "model_usage", "modelUsage",
    "input", "arguments", "parameters", "properties", "headers", "extra"})
SEMANTIC_CODES = frozenset({
    "dossier_claims_empty", "comparison_stock_role_conflict",
    "dossier_raster_pixel_limit", "dossier_version", "dossier_duplicate", "dossier_subject_reference",
    "dossier_size_limit", "dossier_completeness_inconsistent", "dossier_raster_references",
    "dossier_raster_citation_mismatch", "dossier_input_invalid", "dossier_assets_unavailable",
    "dossier_source_version", "dossier_unknown_coverage", "dossier_citation_version",
    "dossier_quote_mismatch", "dossier_image_version", "dossier_result_invalid",
    "comparison_version", "comparison_duplicate", "comparison_citation_version", "comparison_original_quote",
    "comparison_image_version", "comparison_dossiers", "comparison_complete_candidate_set_required",
    "comparison_candidate_coverage", "comparison_dossier_coverage", "comparison_dossier_incomplete",
    "comparison_dossier_stale", "comparison_body_integrity", "comparison_paragraph_integrity",
    "comparison_target_key_ambiguous", "comparison_pixel_bound", "comparison_pixel_length",
    "comparison_input_or_assets_invalid", "comparison_uncited_original", "comparison_counterclaim_coverage",
    "comparison_counterclaim_evidence", "comparison_claim_reference", "comparison_missing_claim_evidence",
    "comparison_counterclaim_conflict_mismatch", "comparison_target_out_of_scope",
    "comparison_identity_period_mismatch", "comparison_event_out_of_scope", "comparison_result_object",
    "comparison_result_bound", "comparison_decision_bound", "comparison_complete_coverage_required",
    "comparison_claim_coverage", "comparison_input_inventory_invalid", "comparison_event_choice_required", "comparison_all_alternatives_required",
    "comparison_selected_candidate", "comparison_unselected_event", "comparison_abstention_conflict",
    "comparison_unrelated_conflict", "comparison_context_action_forbidden", "comparison_stock_support_required",
    "comparison_obsolete_action_subtype",
    "comparison_event_scope_required", "comparison_negative_stock_target", "comparison_positive_negative_conflict",
    "comparison_result_invalid", "comparison_gap_provenance", "comparison_gap_bound",
    "comparison_gap_result_bound", "comparison_gap_reference", "comparison_gap_duplicate",
    "comparison_gap_coverage", "comparison_gap_material", "comparison_gap_selection",
    "trial_target_and_event_required",
})


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _safe_name(value):
    if type(value) is not str or not _NAME.fullmatch(value) or _DANGEROUS.search(value):
        return None
    return value


def safe_location(parts, *, error_type=None):
    parts = tuple(parts)
    result, length = [], 0
    opaque = False
    for index, part in enumerate(parts):
        if opaque or error_type == "extra_forbidden" and index == len(parts) - 1:
            item = "[key]"
        elif type(part) is int and 0 <= part < 10 ** 20:
            item = str(part)
        elif type(part) is str and (part in _LOCATION_FIELDS or re.fullmatch(r"[0-9]{1,20}", part)):
            item = part
        else:
            item = "[key]"
        opaque |= type(part) is str and part in _OPAQUE_LOCATION_FIELDS
        if length + len(item) + bool(result) > 512:
            break
        result.append(item)
        length += len(item) + (len(result) > 1)
    return ".".join(result)


def safe_location_text(value, *, error_type=None):
    if type(value) is not str or len(value) > 512 or any(
            part != "[key]" and not re.fullmatch(r"[0-9]{1,20}", part) and not _FIELD.fullmatch(part)
            for part in value.split(".") if part):
        raise ValueError("diagnostic_location_invalid")
    return safe_location(value.split(".") if value else (), error_type=error_type)


def _schema_location(error):
    # Schema paths distinguish declared properties from arbitrary mapping keys,
    # even when a key happens to spell a trusted field such as "text".
    path = iter(error.absolute_path)
    schema = iter(error.absolute_schema_path)
    result = []
    absent = object()
    for keyword in schema:
        if keyword == "properties":
            declared = next(schema, absent)
            part = next(path, absent)
            if part is not absent:
                result.append(part if part == declared else "[key]")
        elif keyword in ("items", "prefixItems", "additionalItems", "contains"):
            part = next(path, absent)
            if part is not absent:
                result.append(part if type(part) is int else "[key]")
        elif keyword in ("additionalProperties", "patternProperties"):
            if keyword == "patternProperties":
                next(schema, absent)
            if next(path, absent) is not absent:
                result.append("[key]")
    result.extend("[key]" for _ in path)
    return tuple(result)


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False)


class DiagnosticUsage(_Record):
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    image_tokens: int | None = Field(default=None, ge=0)
    cost_usd: float | None = Field(default=None, ge=0)


class DiagnosticIssue(_Record):
    phase: Phase
    loc: str = Field(max_length=512)
    type: str = Field(max_length=96)
    reason_code: str | None = Field(default=None, max_length=128)
    reference_kind: ReferenceKind | None = None

    @model_validator(mode="before")
    @classmethod
    def location_only(cls, value):
        if type(value) is dict and "loc" in value:
            return {**value, "loc": safe_location_text(value["loc"], error_type=value.get("type"))}
        return value

    @field_validator("type", "reason_code")
    @classmethod
    def identifiers_only(cls, value):
        if value is not None and _safe_name(value) is None:
            raise ValueError("diagnostic_identifier_invalid")
        return value


class DeliveryCorrection(_Record):
    kind: CorrectionKind
    loc: str = Field(max_length=512)

    @field_validator("loc")
    @classmethod
    def structural_location(cls, value):
        return safe_location_text(value)


class DiagnosticSummary(_Record):
    schema_version: Literal[1] = 1
    phase: Phase = "local_admission"
    capture_status: CaptureStatus = "not_received"
    requested_model: str | None = None
    observed_models: tuple[str, ...] = Field(default=(), max_length=8)
    model_name_rejected: bool = False
    finish_reason: str | None = None
    terminal_status: TerminalStatus | None = None
    output_item_scope: OutputItemScope | None = None
    output_item_count: int | None = Field(default=None, ge=0)
    output_items_scanned: int | None = Field(default=None, ge=0, le=MAX_DIAGNOSTIC_SCAN_ITEMS)
    output_item_type_counts: dict[OutputItemKind, int] = Field(default_factory=dict)
    usage: DiagnosticUsage = Field(default_factory=DiagnosticUsage)
    usage_status: Literal["not_reported", "reported", "partial", "invalid"] = "not_reported"
    reasoning_tokens: int | None = Field(default=None, ge=0)
    request_bytes: int | None = Field(default=None, ge=0)
    request_bytes_basis: Literal["admission_context"] | None = None
    image_count: int | None = Field(default=None, ge=0)
    output_bytes: int | None = Field(default=None, ge=0)
    comparison_kind: Literal["event", "article", "stock_link", "background_relation"] | None = None
    candidate_count: int | None = Field(default=None, ge=0)
    issues: tuple[DiagnosticIssue, ...] = Field(default=(), max_length=MAX_ISSUES)
    corrections: tuple[DeliveryCorrection, ...] = Field(default=(), max_length=MAX_CORRECTIONS)
    dropped_snapshots: int = Field(default=0, ge=0)
    phase_seconds: dict[str, float] = Field(default_factory=dict)

    @field_validator("observed_models", "issues", "corrections", mode="before")
    @classmethod
    def tuples(cls, value):
        return tuple(value) if type(value) in (tuple, list) else value

    @field_validator("requested_model", "finish_reason")
    @classmethod
    def bounded_name(cls, value):
        if value is not None and _safe_name(value) is None:
            raise ValueError("diagnostic_identifier_invalid")
        return value

    @field_validator("observed_models")
    @classmethod
    def bounded_models(cls, value):
        if any(_safe_name(item) is None for item in value) or len(set(value)) != len(value):
            raise ValueError("diagnostic_identifier_invalid")
        return value

    @model_validator(mode="after")
    def consistent_output_counts(self):
        counts = self.output_item_type_counts
        if any(type(value) is not int or not 0 <= value <= MAX_DIAGNOSTIC_SCAN_ITEMS
               for value in counts.values()):
            raise ValueError("diagnostic_output_counts_invalid")
        if self.output_item_count is None:
            valid = self.output_items_scanned is None and not counts
        else:
            valid = (self.output_items_scanned is not None
                     and self.output_items_scanned <= self.output_item_count
                     and sum(counts.values()) == self.output_items_scanned)
        if not valid:
            raise ValueError("diagnostic_output_counts_invalid")
        return self

    @field_validator("phase_seconds")
    @classmethod
    def fixed_timings(cls, value):
        if any(key not in _PHASES or type(seconds) not in (int, float)
               or not math.isfinite(seconds) or seconds < 0 for key, seconds in value.items()):
            raise ValueError("diagnostic_timing_invalid")
        return value


class DiagnosticCapture:
    def __init__(self, *, requested_model=None, request_sha256=None, secrets=(),
                 max_capture_bytes=MAX_CAPTURE_BYTES, clock=time.monotonic):
        if (type(max_capture_bytes) is not int or not 1 <= max_capture_bytes <= MAX_CAPTURE_BYTES
                or request_sha256 is not None and (type(request_sha256) is not str
                or not re.fullmatch(r"[0-9a-f]{64}", request_sha256))):
            raise ValueError("diagnostic_controls_invalid")
        self._guard = OutputGuard(secrets)
        self._ambient = current_output_guard()
        self._limit, self._clock = max_capture_bytes, clock
        self._request_sha256 = request_sha256
        self._requested_model = self._name(requested_model)
        self._observed_models = []
        self._model_rejected = False
        self._finish_reason = None
        self._terminal_status = None
        self._output_item_scope = None
        self._output_item_count = self._output_items_scanned = None
        self._output_item_type_counts = {}
        self._usage = DiagnosticUsage()
        self._usage_status = "not_reported"
        self._reasoning = None
        self._request_bytes = self._image_count = self._comparison_kind = self._candidate_count = None
        self._snapshots, self._issues = [], []
        self._corrections = []
        self._observations = {}
        self._dropped = 0
        self._phase, self._phase_start = "local_admission", clock()
        self._seconds = {}
        self._finished_at = None
        self._location = ()
        self._stream_text = ""
        self._stream_bytes = 0
        self._stream_hash = hashlib.sha256()
        self._stream_truncated = False

    def __repr__(self):
        return "<DiagnosticCapture>"

    def __getstate__(self):
        raise OutputBoundaryError("not_serializable")

    def __reduce_ex__(self, protocol):
        raise OutputBoundaryError("not_serializable")

    def _check(self, value):
        self._guard.check(value)
        if self._ambient is not None:
            self._ambient.check(value)
        current = current_output_guard()
        if current is not None and current is not self._ambient:
            current.check(value)

    def _name(self, value):
        value = _safe_name(value)
        if value is None:
            return None
        try:
            self._check(value)
        except OutputBoundaryError:
            return None
        return value

    def add_secrets(self, values):
        for value in values:
            self._guard.add_secret(value)

    def set_request(self, *, request_bytes=None, image_count=None, comparison_kind=None, candidate_count=None):
        for value in (request_bytes, image_count, candidate_count):
            if value is not None and (type(value) is not int or value < 0):
                raise ValueError("diagnostic_request_invalid")
        if comparison_kind not in (None, "event", "article", "stock_link", "background_relation"):
            raise ValueError("diagnostic_request_invalid")
        self._request_bytes, self._image_count = request_bytes, image_count
        self._comparison_kind, self._candidate_count = comparison_kind, candidate_count

    def mark_phase(self, phase):
        if phase not in _PHASES:
            raise ValueError("diagnostic_phase_invalid")
        now = self._finished_at if self._finished_at is not None else self._clock()
        self._seconds[self._phase] = self._seconds.get(self._phase, 0.0) + max(0.0, now - self._phase_start)
        self._phase, self._phase_start = phase, now
        self._location = ()

    def set_location(self, *parts):
        self._location = tuple(parts)

    def observe_model(self, value):
        model = self._name(value)
        if model is None:
            self._model_rejected |= value is not None
        elif model not in self._observed_models and len(self._observed_models) < 8:
            self._observed_models.append(model)

    def observe_finish(self, value):
        self._finish_reason = self._name(value)

    def observe_terminal_status(self, value):
        self._terminal_status = (None if value is None else value
            if type(value) is str and len(value) <= 32 and value in _TERMINAL_STATUSES else "unknown")

    def observe_usage(self, *, reasoning_tokens=None, invalid=False, **values):
        known = self._usage.model_dump()
        for name, value in values.items():
            try:
                dimension = DiagnosticUsage.model_validate({name: value})
            except ValidationError:
                invalid = True
            else:
                if value is not None:
                    known[name] = getattr(dimension, name)
        self._usage = DiagnosticUsage.model_validate(known)
        if reasoning_tokens is not None:
            if type(reasoning_tokens) is int and reasoning_tokens >= 0:
                self._reasoning = reasoning_tokens
            else:
                invalid = True
        present = tuple(value for value in (self._usage.input_tokens, self._usage.output_tokens) if value is not None)
        self._usage_status = ("invalid" if invalid or self._usage_status == "invalid" else
            "reported" if len(present) == 2 else "partial" if present else "not_reported")

    def _seen_observation(self, owner, slot):
        if owner is None:
            return False
        try:
            reference = weakref.ref(owner)
        except TypeError:
            # Raw dicts cannot be weakly referenced. Retain bounded duplicates
            # rather than retaining full SDK bodies or guessing identity by value.
            return False
        key = (id(owner), slot)
        previous = self._observations.get(key)
        if previous is not None and previous() is owner:
            return True
        if len(self._observations) < MAX_COLLECTION_ITEMS * MAX_SNAPSHOTS:
            self._observations[key] = reference
        return False

    def _collection_indices(self, values, *, owner=None, slot=(), limit=MAX_DIAGNOSTIC_SCAN_ITEMS):
        if type(values) is not list:
            return ()
        count = min(len(values), limit)
        if len(values) > count and not self._seen_observation(owner, ("collection", slot)):
            self._dropped += len(values) - count
        if len(values) <= count:
            return range(count)
        # Keep real indices for observation deduplication and preserve the tail.
        head = count // 2
        return (*range(head), *range(len(values) - (count - head), len(values)))

    def collection(self, values, *, owner=None, slot=()):
        return [item for _, item in self.output_collection(values, scope="claude_assistant_content",
                                                           owner=owner, slot=slot)]

    def output_collection(self, values, *, scope, owner=None, slot=()):
        """Describe the latest container, never aggregate a multi-message stream."""
        indices = self._collection_indices(values, owner=owner, slot=slot)
        self._output_item_scope = scope
        self._output_item_count = len(values) if type(values) is list else None
        self._output_items_scanned = len(indices) if type(values) is list else None
        claude_kinds = ()
        if scope == "claude_assistant_content":
            from claude_agent_sdk import TextBlock, ThinkingBlock, ToolUseBlock

            # SDK dataclasses have no wire-level type field. Class identities,
            # not arbitrary class names, select the fixed public categories.
            claude_kinds = ((ThinkingBlock, "thinking"), (TextBlock, "text"), (ToolUseBlock, "tool_use"))
        counts = {}
        items = []
        for index in indices:
            item = values[index]
            kind = next((name for cls, name in claude_kinds if isinstance(item, cls)), None)
            if kind is None:
                kind = _field(item, "type")
            category = ("malformed" if type(kind) is not str else kind
                if len(kind) <= 32 and kind in _OUTPUT_ITEM_KINDS else "other")
            counts[category] = counts.get(category, 0) + 1
            items.append((index, item))
        self._output_item_type_counts = counts
        return items

    def observe_output(self, kind, value, *, owner=None, slot=()):
        if kind not in _KINDS:
            raise ValueError("diagnostic_capture_kind_invalid")
        if self._seen_observation(owner, (kind, slot)):
            return
        item = dict(kind=kind, status="unavailable", observed_bytes=None, sha256=None, value=None)
        try:
            OutputGuard().check(value)
            encoded = _json(value).encode("utf-8")
            raw = value.encode("utf-8") if type(value) is str else encoded
            item.update(observed_bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest())
            self._check(value)
            self._check(encoded.decode("utf-8"))
            if len(encoded) > self._limit:
                item["status"] = "truncated"
            else:
                item.update(status="complete", value=deepcopy(value))
        except OutputBoundaryError as error:
            if error.code == "known_secret":
                item.update(status="redacted", sha256=None, value="[REDACTED]")
            elif error.code == "value_limit":
                item.update(status="truncated", sha256=None)
        except (ValueError, TypeError, UnicodeError, RecursionError, OverflowError):
            pass
        self._snapshots.append(item)
        sizes = [len(_json(row["value"]).encode("utf-8")) if row["value"] is not None else 0
                 for row in self._snapshots]
        # Preserve replayable terminal delivery before summaries/derived values.
        # Eviction is explicit and byte accounting uses the retained set.
        while len(self._snapshots) > MAX_SNAPSHOTS or sum(sizes) > self._limit:
            victim = min(range(len(self._snapshots)),
                         key=lambda index: (_RETENTION_PRIORITY[self._snapshots[index]["kind"]], index))
            self._snapshots.pop(victim)
            sizes.pop(victim)
            self._dropped += 1

    def append_text(self, fragment):
        if type(fragment) is not str:
            return
        try:
            encoded = fragment.encode("utf-8")
        except UnicodeError:
            self._stream_truncated = True
            self._stream_text = ""
            return
        self._stream_bytes += len(encoded)
        self._stream_hash.update(encoded)
        if not self._stream_truncated:
            if self._stream_bytes <= self._limit:
                self._stream_text += fragment
            else:
                self._stream_text = ""
                self._stream_truncated = True

    def observe_error(self, error, *, phase=None, loc=None, reference_kind=None):
        location = tuple(loc) if loc is not None else getattr(error, "diagnostic_location", self._location)
        if phase is not None:
            self.mark_phase(phase)
        if len(self._issues) >= MAX_ISSUES:
            return
        reference_kind = reference_kind or getattr(error, "diagnostic_reference_kind", None)
        reference_kind = reference_kind if reference_kind in _REFERENCE_KINDS else None
        entries = []
        code = None
        if isinstance(error, SchemaError):
            entries = [(_schema_location(error), error.validator or "json_schema")]
        elif isinstance(error, ValidationError):
            entries = [(entry["loc"], entry["type"]) for entry in
                       error.errors(include_input=False, include_context=False, include_url=False)[:MAX_ISSUES]]
        elif isinstance(error, json.JSONDecodeError):
            entries = [(location, "json_parse")]
        else:
            # The fixed diagnostic vocabulary owns these strings, not exception prose.
            from src.sa.article_review_failures import FailureDetail

            candidate = error.args[0] if isinstance(error, ValueError) and len(error.args) == 1 else None
            failure = getattr(error, "failure", None)
            detail = getattr(failure, "detail", None)
            if detail in FailureDetail.__args__:
                candidate = detail
            if type(candidate) is str and candidate in (*FailureDetail.__args__, *SEMANTIC_CODES):
                code = candidate
            entries = [(location, "validation" if code else "unknown")]
        for path, error_type in entries[:MAX_ISSUES - len(self._issues)]:
            item = DiagnosticIssue(phase=self._phase, loc=safe_location(path, error_type=error_type),
                type=self._name(error_type) or "unknown", reason_code=code, reference_kind=reference_kind)
            try:
                self._check(item.model_dump(mode="json"))
            except OutputBoundaryError:
                item = DiagnosticIssue(phase=self._phase, loc="[key]", type="unknown")
            self._issues.append(item)

    def observe_locations(self, locations, *, reason_code):
        for entry in locations[:MAX_ISSUES - len(self._issues)]:
            item = DiagnosticIssue(phase="provider_response", loc=entry.loc,
                type=entry.type, reason_code=reason_code)
            try:
                self._check(item.model_dump(mode="json"))
            except OutputBoundaryError:
                item = DiagnosticIssue(phase="provider_response", loc="[key]", type="unknown")
            self._issues.append(item)

    def _private_snapshots(self):
        rows = deepcopy(self._snapshots)
        if self._stream_bytes:
            rows.append(dict(kind="stream_text", status="truncated" if self._stream_truncated else "complete",
                observed_bytes=self._stream_bytes, sha256=self._stream_hash.hexdigest(),
                value=None if self._stream_truncated else self._stream_text))
        retained = 0
        for row in rows:
            if row["value"] is not None:
                try:
                    self._check(row["value"])
                    self._check(_json(row["value"]))
                except OutputBoundaryError:
                    row.update(status="redacted", sha256=None, value="[REDACTED]")
            if row["status"] == "complete":
                size = len(_json(row["value"]).encode("utf-8"))
                if retained + size > self._limit:
                    row.update(status="truncated", value=None)
                else:
                    retained += size
        return rows

    def summary(self):
        rows = self._private_snapshots()
        states = {row["status"] for row in rows}
        status = ("redacted" if "redacted" in states else "truncated" if self._dropped or "truncated" in states
                  else "unavailable" if "unavailable" in states else "complete" if rows else "not_received")
        now = self._finished_at if self._finished_at is not None else self._clock()
        seconds = dict(self._seconds)
        seconds[self._phase] = seconds.get(self._phase, 0.0) + max(0.0, now - self._phase_start)
        observed = [value for value in (self._name(item) for item in self._observed_models) if value is not None]
        summary = DiagnosticSummary(phase=self._phase, capture_status=status,
            requested_model=self._name(self._requested_model), observed_models=tuple(observed),
            model_name_rejected=self._model_rejected or len(observed) != len(self._observed_models),
            finish_reason=self._name(self._finish_reason), usage=self._usage, usage_status=self._usage_status,
            terminal_status=self._terminal_status, output_item_count=self._output_item_count,
            output_item_scope=self._output_item_scope,
            output_items_scanned=self._output_items_scanned, output_item_type_counts=self._output_item_type_counts,
            reasoning_tokens=self._reasoning, request_bytes=self._request_bytes, image_count=self._image_count,
            request_bytes_basis="admission_context" if self._request_bytes is not None else None,
            output_bytes=max((row["observed_bytes"] for row in rows if row["observed_bytes"] is not None), default=None),
            comparison_kind=self._comparison_kind, candidate_count=self._candidate_count,
            issues=tuple(self._issues), corrections=tuple(self._corrections),
            dropped_snapshots=self._dropped, phase_seconds=seconds)
        self._check(summary.model_dump(mode="json"))
        self._check(summary.model_dump_json())
        return summary

    def private_record(self):
        result = dict(schema_version=1, request_sha256=self._request_sha256,
                      summary=self.summary().model_dump(mode="json"), snapshots=self._private_snapshots())
        # Each snapshot and summary is already checked. Check the complete JSON
        # with overlap for secrets spanning fields, without exceeding the guard's
        # per-check text budget when a full capture also has record metadata.
        encoded = _json(result)
        for start in range(0, len(encoded), 1048576):
            self._check(encoded[max(0, start - MAX_REPRESENTATION_CHARS):start + 1048576])
        return result

    def finish(self):
        if self._finished_at is None:
            self._finished_at = self._clock()


def current_diagnostics():
    return _CURRENT.get()


@contextmanager
def diagnostic_scope(**kwargs):
    capture = DiagnosticCapture(**kwargs)
    token = _CURRENT.set(capture)
    try:
        yield capture
    finally:
        capture.finish()
        _CURRENT.reset(token)


def observe_output(kind, value):
    capture = current_diagnostics()
    if capture is not None:
        capture.observe_output(kind, value)


def observe_error(error, **kwargs):
    capture = current_diagnostics()
    if capture is not None:
        capture.observe_error(error, **kwargs)


def observe_correction(kind, location):
    """Record an explicit delivery conversion, never the model-owned content."""
    item = DeliveryCorrection(kind=kind, loc=safe_location(location))
    capture = current_diagnostics()
    if capture is not None:
        capture._check(item.model_dump(mode="json"))
        if len(capture._corrections) >= MAX_CORRECTIONS:
            raise ValueError("diagnostic_correction_bound")
        capture._corrections.append(item)


def mark_phase(phase):
    capture = current_diagnostics()
    if capture is not None:
        capture.mark_phase(phase)


def set_location(*parts):
    capture = current_diagnostics()
    if capture is not None:
        capture.set_location(*parts)


def observe_openai_response(response):
    """Observe answer fields only, before model/structure validation can reject."""
    capture = current_diagnostics()
    if capture is None:
        return
    capture.mark_phase("provider_response")
    capture.observe_model(_field(response, "model"))
    details = _field(response, "incomplete_details")
    capture.observe_terminal_status(_field(response, "status"))
    capture.observe_finish(_field(details, "reason") or _field(response, "status"))
    usage = _field(response, "usage")
    if usage is not None:
        capture.observe_usage(input_tokens=_field(usage, "input_tokens"),
            output_tokens=_field(usage, "output_tokens"),
            reasoning_tokens=_field(_field(usage, "output_tokens_details"), "reasoning_tokens"))
    output = _field(response, "output")
    items = capture.output_collection(output, scope="openai_response_output", owner=response, slot="output")
    remaining, messages = MAX_DIAGNOSTIC_SCAN_ITEMS, []
    # Allocate one shared nested-content budget from the tail, then capture in
    # response order so ordinary retention still favors the final visible part.
    for index, item in reversed(items):
        if _field(item, "type") == "message":
            indices = capture._collection_indices(_field(item, "content"), owner=response,
                slot=(("output", index), "content"), limit=remaining)
            remaining -= len(indices)
            messages.append((index, item, indices))
    for index, item, indices in reversed(messages):
        _observe_openai_content(capture, item, indices, owner=response, slot=("output", index))


def observe_openai_item(item, *, owner=None, slot=()):
    capture = current_diagnostics()
    if capture is None or _field(item, "type") != "message":
        return
    content = _field(item, "content")
    owner = item if owner is None else owner
    indices = capture._collection_indices(content, owner=owner, slot=(slot, "content"))
    _observe_openai_content(capture, item, indices, owner=owner, slot=slot)


def _observe_openai_content(capture, item, indices, *, owner, slot):
    content = _field(item, "content")
    for index in indices:
        block = content[index]
        kind = _field(block, "type")
        field = "text" if kind == "output_text" else "refusal" if kind == "refusal" else None
        if field is not None:
            capture.observe_output("response_text", _field(block, field), owner=owner, slot=(slot, index))


def _field(value, key):
    return value.get(key) if type(value) is dict else getattr(value, key, None)


def observe_envelope(envelope):
    capture = current_diagnostics()
    if capture is None or type(envelope) is not dict:
        return
    capture.observe_model(envelope.get("observed_model"))
    usage = envelope.get("usage")
    if type(usage) is dict:
        capture.observe_usage(**{name: usage.get(name) for name in DiagnosticUsage.model_fields})
    if envelope.get("value") is not None:
        capture.observe_output("structured_output", envelope["value"])


def observe_anthropic_response(response):
    capture = current_diagnostics()
    if capture is None:
        return
    capture.mark_phase("provider_response")
    capture.observe_model(_field(response, "model"))
    capture.observe_terminal_status(_field(response, "stop_reason"))
    capture.observe_finish(_field(response, "stop_reason"))
    usage = _field(response, "usage")
    if usage is not None:
        inputs = [_field(usage, name) for name in (
            "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")]
        total = sum(inputs) if all(type(n) is int and n >= 0 for n in inputs) else None
        capture.observe_usage(input_tokens=total, output_tokens=_field(usage, "output_tokens"))
    blocks = _field(response, "content")
    for index, block in capture.output_collection(blocks, scope="anthropic_message_content",
                                                 owner=response, slot="content"):
        if _field(block, "type") == "tool_use":
            capture.observe_output("tool_input", _field(block, "input"), owner=response, slot=index)
        elif _field(block, "type") == "text":
            capture.observe_output("response_text", _field(block, "text"), owner=response, slot=index)


def observe_claude_result(message, *, raw=False):
    """Observe only visible result fields and aggregate usage, never accept it."""
    capture = current_diagnostics()
    if capture is None:
        return
    capture.mark_phase("provider_response")
    capture.observe_terminal_status(_field(message, "stop_reason"))
    capture.observe_finish(_field(message, "stop_reason"))
    for field, kind in (("structured_output", "structured_output"), ("result", "response_text")):
        value = _field(message, field)
        if value is not None:
            capture.observe_output(kind, value, owner=message, slot=field)
    aggregate = _field(message, "modelUsage" if raw else "model_usage")
    invalid = aggregate is not None and type(aggregate) is not dict
    values = {}
    if type(aggregate) is dict:
        for model in islice(aggregate, MAX_COLLECTION_ITEMS):
            capture.observe_model(model)
        if len(aggregate) > MAX_COLLECTION_ITEMS:
            capture._dropped += len(aggregate) - MAX_COLLECTION_ITEMS
            invalid = True
        else:
            for name, source in (("input_tokens", "inputTokens"), ("output_tokens", "outputTokens")):
                counts = [_field(row, source) for row in aggregate.values()]
                valid = [type(n) is int and 0 <= n <= 2 ** 53 - 1 for n in counts]
                invalid |= any(n is not None and not ok for n, ok in zip(counts, valid))
                invalid |= any(type(row) is not dict for row in aggregate.values())
                total = sum(counts) if counts and all(valid) else None
                if total is not None and total > 2 ** 53 - 1:
                    total, invalid = None, True
                values[name] = total
    capture.observe_usage(**values, cost_usd=_field(message, "total_cost_usd"), invalid=invalid)
