"""Pinned historical native answers, never dispatch or receipt authority.

Historical request/validator pins are supplied by the reviewed private exporter.
The StagePlan digest authorizes that exact payload; this module independently
checks its new binding and decodes the entire answer under the current wire.
"""

from copy import deepcopy
import hashlib
import json
from types import SimpleNamespace
from typing import Annotated, Literal

from pydantic import Field, field_serializer, model_validator

from src.sa.article_review_completion import (
    MAX_ANSWER_BYTES, completion_feedback, repairable_failure, terminal_delivery,
)
from src.sa.article_review_decisions import ComparisonError
from src.sa.article_review_delivery import decode_result, project_content, wire_output_limit
from src.sa.article_review_diagnostics import DiagnosticSummary, diagnostic_scope
from src.sa.article_review_dossiers import DossierError
from src.sa.article_review_failures import ReviewFailure, failure_dict
from src.sa.article_review_route import (
    Digest, Identifier, ReviewPairing, ReviewRecord, ReviewUnavailable, ReviewUsage, _json,
)
from src.sa.article_review_transport import ModelResult

from .contracts import StageEvidence, value_digest


def response_record(response):
    """Preserve supplied native fields, including older omitted optional fields."""
    return response.model_dump(mode="json", exclude_unset=True)


def response_digest(response):
    return value_digest(response_record(response))


class HistoricalDiagnostic(ReviewRecord):
    """Original native failure facts plus reviewed pre-decode execution pins."""

    version: Literal["native-decode-after-terminal-v1"]
    original_execution_revision: Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
    original_attempt_sha256: Digest
    original_input_sha256: Digest
    original_generation_sha256: Digest
    original_diagnostic_sha256: Digest
    original_diagnostics_code_sha256: Digest
    original_protocol_sha256: Digest
    original_failure_sha256: Digest
    original_summary_sha256: Digest
    original_accounting_sha256: Digest
    original_delivery_sha256: Digest
    pairing: ReviewPairing
    failure: ReviewFailure
    summary: DiagnosticSummary
    accounting: ReviewUsage

    @field_serializer("failure", "summary")
    def retained_native_record(self, value):
        return response_record(value)


class HistoricalSeed(ReviewRecord):
    version: Literal["1"]
    mode: Literal["repair", "validated_dependency"]
    carrier: Literal["native_result", "diagnostic_delivery"] = Field(
        default="native_result", exclude_if=lambda value: value == "native_result")
    row_id: Identifier
    stage_id: Identifier
    stage: Literal["dossier", "comparison"]
    input_sha256: Digest
    dependencies_sha256: Digest
    source_sha256: Digest
    new_request_sha256: Digest
    pair_sha256: Digest
    original_request_sha256: Digest
    original_response_sha256: Digest | None = Field(default=None, exclude_if=lambda value: value is None)
    original_answer_sha256: Digest
    original_pair_sha256: Digest
    original_validator_sha256: Digest
    original_wire_sha256: Digest
    original_outcome: Literal["validated", "failed"]
    original_transport_sha256: Digest | None = Field(default=None, exclude_if=lambda value: value is None)
    original_code_sha256: Digest | None = Field(default=None, exclude_if=lambda value: value is None)
    original_dependency_projection_sha256: Digest | None = Field(default=None, exclude_if=lambda value: value is None)
    response: ModelResult | None = Field(default=None, exclude_if=lambda value: value is None)
    diagnostic: HistoricalDiagnostic | None = Field(default=None, exclude_if=lambda value: value is None)
    visible_output: Annotated[str, Field(max_length=MAX_ANSWER_BYTES)]
    historical_sdk_turns: Annotated[int, Field(strict=True, ge=0)] | None = None

    @field_serializer("response")
    def retained_response(self, value):
        return response_record(value) if value is not None else None

    @model_validator(mode="after")
    def dependency_proof(self):
        diagnostic = self.carrier == "diagnostic_delivery"
        if (diagnostic and (self.diagnostic is None or self.response is not None
                            or self.original_response_sha256 is not None or self.original_outcome != "failed")
                or not diagnostic and (self.diagnostic is not None or self.response is None
                                       or self.original_response_sha256 is None)):
            raise ValueError("trial_seed_carrier_invalid")
        pins = (self.original_transport_sha256, self.original_code_sha256,
                self.original_dependency_projection_sha256)
        needs_proof = diagnostic or self.mode == "validated_dependency"
        if (needs_proof and any(value is None for value in pins)
                or not needs_proof and any(value is not None for value in pins)):
            raise ValueError("trial_seed_dependency_proof_required")
        return self


def build_wire_request(request):
    """Pure native delivery context; no live admission, credentials or sends."""
    from src.sa.article_review_completion import check_request

    meta = check_request(request)
    if meta is not None and meta.round:
        raise ValueError("trial_seed_initial_required")
    content, schema = project_content(request["stage"], request["content"])
    return dict(system=request["system"], content=content, response_schema=schema,
        canonical_content=deepcopy(request["content"]), canonical_schema=deepcopy(request["response_schema"]),
        stage=request["stage"], **({"completion": deepcopy(request["completion"])} if meta else {}))


def _wire_record(request, adapter):
    from src.sa.article_review_wire_schema import provider_schema

    wire = build_wire_request(request)
    wire.pop("completion", None)
    wire["provider_schema"] = provider_schema(wire["response_schema"], adapter=adapter, stage=request["stage"])
    for key in ("content", "canonical_content"):
        for block in wire[key]:
            if block["type"] == "image":
                block["data_sha256"] = hashlib.sha256(block.pop("data")).hexdigest()
    generation = {k: v for k, v in request["generation"].items()
                  if k not in {"schema_version", "validator_version", "adapter_version"}}
    return dict(wire=wire, generation=generation, bounds=request["bounds"], tools=request["tools"])


def wire_digest(request, adapter):
    return value_digest(_wire_record(request, adapter))


def _account_rebound_wire_digest(request, adapter, original_pair):
    """Compare historical task content without rewriting any request or result."""
    from src.sa.article_review_route import _credential_reference

    record = _wire_record(request, adapter)
    record["generation"]["credential_reference"] = _credential_reference(original_pair)
    return value_digest(record)


def dependency_projection_digest(request, adapter):
    """Separate dependency-only compatibility, not a replacement wire identity."""
    record = deepcopy(_wire_record(request, adapter))
    record["generation"].pop("credential_reference", None)
    record["generation"]["parameters"].pop("max_budget_usd", None)
    return value_digest(dict(version="validated-dependency-provider-projection-v1", **record))


def checked_payload(value, digest):
    if type(value) is not HistoricalSeed or digest is None:
        raise ValueError("trial_seed_pin_required")
    raw = value.model_dump(mode="json")
    if value_digest(raw) != digest:
        raise ValueError("trial_seed_pin_changed")
    try:
        # model_copy/model_construct do not validate nested native records.
        checked = HistoricalSeed.model_validate_json(_json(raw))
    except (ValueError, TypeError):
        raise ValueError("trial_seed_payload_invalid") from None
    if checked.model_dump(mode="json") != raw:
        raise ValueError("trial_seed_payload_invalid")
    return checked


def _same_pair(original, pair, *, dependency):
    old_pair = original.model_dump(mode="json")
    new_pair = pair.model_dump(mode="json")
    # Credentials are execution resources. Current route admission remains exact;
    # historical provider content is independently compared before seed import.
    local_fields = {"adapter_version", "credential_id", "auth_revision"}
    if ({k: v for k, v in old_pair.items() if k not in local_fields}
            != {k: v for k, v in new_pair.items() if k not in local_fields}):
        raise ValueError("trial_seed_pair_changed")


def _native_content(seed, request, pair):
    response = seed.response
    dependency = seed.mode == "validated_dependency"
    if dependency and (seed.original_outcome != "validated" or response.status != "completed"):
        raise ValueError("trial_seed_noncontent")
    _same_pair(response.provenance, pair, dependency=dependency)
    # CLI usage covers all native turns, not one model response's output cap.
    if (response.status not in {"completed", "invalid"} or response.refusal
            or response.status == "invalid" and not repairable_failure(response.failure)
            or response.rate_limit is not None and response.rate_limit.status == "rejected"
            or response.visible_output is not None and response.visible_output != seed.visible_output
            or pair.adapter != "claude" and response.usage.output_tokens is not None
            and response.usage.output_tokens > request["generation"]["parameters"]["max_output_tokens"]):
        raise ValueError("trial_seed_noncontent")
    from src.sa.article_review_wire_schema import comparison_text_delivery

    text_delivery = (comparison_text_delivery(pair.adapter, request["stage"])
                     or request["stage"] == "dossier" and bool(request.get("completion")))
    if response.delivery is not None and (pair.adapter != "anthropic_api" or not text_delivery):
        raise ValueError("trial_seed_noncontent")
    summaries = [response.diagnostics]
    if response.failure is not None and response.failure.diagnostics is not None:
        summaries.append(response.failure.diagnostics)
    _content_summaries(summaries, response.usage, pair, delivery=response.delivery, aggregate=dependency)


def _content_summaries(summaries, usage, pair, *, delivery=None, aggregate=False):
    from .failure_policy import INTEGRITY_REASONS

    for summary in summaries:
        if (summary is None or summary.capture_status != "complete" or summary.dropped_snapshots
                or summary.model_name_rejected or summary.usage_status == "invalid"
                or summary.requested_model != pair.model or not summary.observed_models
                or any(issue.reason_code in INTEGRITY_REASONS for issue in summary.issues)):
            raise ValueError("trial_seed_noncontent")
        terminal = {"openai_api": {"completed"}, "chatgpt": {"completed"},
                    "anthropic_api": {"end_turn" if delivery == "text_json" else "tool_use"},
                    "claude": {None, "end_turn", "tool_use"} if aggregate else {None, "end_turn"}}
        if summary.finish_reason not in terminal[pair.adapter]:
            raise ValueError("trial_seed_noncontent")
        for name, value in usage.model_dump().items():
            observed = getattr(summary.usage, name)
            if value is not None and observed is not None and value != observed:
                raise ValueError("trial_seed_usage_changed")
        selected_seen = False
        for observed in summary.observed_models:
            try:
                if pair.adapter in {"openai_api", "chatgpt"}:
                    from src.openai_response_validation import require_response_model
                    require_response_model(SimpleNamespace(model=observed), pair.model)
                elif pair.adapter == "claude":
                    from src.auth_drivers.article_review_claude import _require_model
                    if aggregate:
                        # Pinned original native checks established answer identity;
                        # the summary merges answer and auxiliary usage names.
                        try:
                            _require_model(observed, pair.model)
                        except (ValueError, RuntimeError):
                            from src.model_capabilities import capability_for
                            cap = capability_for(observed)
                            if cap is None or cap.provider != "anthropic" or observed not in (cap.id, *cap.aliases):
                                raise ValueError
                        else:
                            selected_seen = True
                    else:
                        _require_model(observed, pair.model)
                elif observed != pair.model:
                    raise ValueError
            except (ValueError, RuntimeError):
                raise ValueError("trial_seed_model_changed") from None
        if aggregate and pair.adapter == "claude" and not selected_seen:
            raise ValueError("trial_seed_model_changed")


def _diagnostic_content(seed, request, pair):
    original = seed.diagnostic
    failure, summary = original.failure, original.summary
    phase = "wire_validation" if failure.detail == "delivery_schema_invalid" else "expansion"
    if (seed.stage != "dossier" or failure.kind != "response_validation"
            or failure.detail not in {"delivery_schema_invalid", "delivery_quote_missing", "delivery_quote_ambiguous"}
            or summary.phase != phase
            or failure.cleanup_failed or failure.http_status is not None or failure.rate_limit_status is not None
            or failure.diagnostics != summary
            or pair.adapter == "claude" and summary.finish_reason not in {"tool_use", "end_turn"}
            or pair.adapter != "claude" and summary.usage.output_tokens is not None
            and summary.usage.output_tokens > request["generation"]["parameters"]["max_output_tokens"]):
        raise ValueError("trial_seed_noncontent")
    _same_pair(original.pairing, pair, dependency=seed.mode == "validated_dependency")
    _content_summaries([summary], summary.usage, pair, aggregate=True)
    if (original.original_failure_sha256 != value_digest(response_record(failure))
            or original.original_summary_sha256 != value_digest(response_record(summary))
            or original.original_accounting_sha256 != value_digest(original.accounting.model_dump(mode="json"))
            or seed.original_dependency_projection_sha256 != dependency_projection_digest(request, pair.adapter)):
        raise ValueError("trial_seed_binding_changed")
    try:
        value = _json_object(seed.visible_output)
    except ReviewUnavailable:
        raise ValueError("trial_seed_binding_changed") from None
    if value_digest(value) != original.original_delivery_sha256:
        raise ValueError("trial_seed_binding_changed")


def _json_object(visible):
    from src.auth_drivers.article_review_openai_api import _unique_object, _invalid_constant
    try:
        value = json.loads(visible, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
    except ReviewUnavailable:
        raise
    except (ValueError, RecursionError):
        raise ReviewUnavailable("review_result_invalid", detail="json_invalid") from None
    if type(value) is not dict:
        raise ReviewUnavailable("review_result_invalid", detail="json_object")
    return value


def _decode(visible, wire, limit, *, adapter, delivery=None):
    if adapter == "anthropic_api" and delivery == "text_json":
        from src.auth_drivers.article_review_anthropic_api import _text_object
        value = _text_object(visible)
    else:
        value = _json_object(visible)
    return decode_result(value, wire=wire, stage=wire["stage"], limit=limit)


def _check_output(value):
    from src.agents.shared.output_boundary import OutputBoundaryError, OutputGuard, current_output_guard

    try:
        OutputGuard().check(value)
        guard = current_output_guard()
        if guard is not None:
            guard.check(value)
    except OutputBoundaryError:
        raise ValueError("trial_seed_output_unsafe") from None


def guarded_seed_event(seed, *, route, row, stage, request, measured, inputs, dependencies, validate):
    """Use only after normal current-route admission; never admit or dispatch."""
    from src.agents.shared.output_boundary import output_scope
    from src.sa.article_review_transport import _selected_secrets

    if route.provenance != row.receipt.pairing:
        raise ValueError("trial_seed_pair_changed")
    with output_scope(*_selected_secrets(route), inherit=True) as guard:
        event = seed_event(seed, row=row, stage=stage, request=request, measured=measured,
            inputs=inputs, dependencies=dependencies, validate=validate)
        for secret in _selected_secrets(route):
            guard.add_secret(secret)
        _check_output(event)
        return event


def seed_event(seed, *, row, stage, request, measured, inputs, dependencies, validate):
    seed = checked_payload(seed, stage.seed_sha256)
    diagnostic = seed.carrier == "diagnostic_delivery"
    old_pair = seed.diagnostic.pairing if diagnostic else seed.response.provenance
    compatible = (seed.original_dependency_projection_sha256 == dependency_projection_digest(request, row.receipt.pairing.adapter)
        if seed.mode == "validated_dependency"
        else seed.original_wire_sha256 in {
            wire_digest(request, row.receipt.pairing.adapter),
            _account_rebound_wire_digest(request, row.receipt.pairing.adapter, old_pair)})
    if (row.completion is None or request["completion"]["round"] != 0
            or (seed.row_id, seed.stage_id, seed.stage) != (row.id, stage.id, stage.stage)
            or seed.input_sha256 != stage.input_sha256 or seed.input_sha256 != value_digest(inputs)
            or seed.dependencies_sha256 != value_digest(dependencies)
            or seed.source_sha256 != request["completion"]["source_sha256"]
            or seed.new_request_sha256 != measured["request_sha256"]
            or seed.pair_sha256 != measured["pair_sha256"]
            or not compatible
            or not diagnostic and seed.original_response_sha256 != response_digest(seed.response)
            or seed.original_pair_sha256 != value_digest(old_pair.model_dump(mode="json"))
            or seed.original_answer_sha256 != value_digest(seed.visible_output)):
        raise ValueError("trial_seed_binding_changed")
    _check_output(seed.visible_output)
    if diagnostic:
        _diagnostic_content(seed, request, row.receipt.pairing)
        metadata = dict(usage=ReviewUsage.model_validate(seed.diagnostic.summary.usage.model_dump()),
            provider_request_id=None, delivery=None, rate_limit=None,
            stream_notes=seed.diagnostic.failure.stream_notes)
    else:
        _native_content(seed, request, row.receipt.pairing)
        old = seed.response
        metadata = dict(usage=old.usage, provider_request_id=old.provider_request_id,
            delivery=old.delivery, rate_limit=old.rate_limit, stream_notes=old.stream_notes)
    wire = build_wire_request(request)
    limit = wire_output_limit(stage.stage, request["bounds"]["max_serialized_bytes"])
    error = evidence = None
    with diagnostic_scope(requested_model=row.receipt.pairing.model) as capture:
        response = terminal_delivery(wire=wire, stage=stage.stage, limit=limit, visible=seed.visible_output,
            decode=lambda: _decode(seed.visible_output, wire, limit, adapter=row.receipt.pairing.adapter,
                delivery=metadata["delivery"]), provenance=old_pair, **metadata)
        _check_output(response.model_dump(mode="json"))
        if response.status == "completed":
            try:
                evidence = validate(deepcopy(inputs), deepcopy(dependencies), response)
            except (DossierError, ComparisonError) as exc:
                error = exc
                capture.observe_error(exc)
            else:
                if type(evidence) is not StageEvidence:
                    raise ValueError("trial_validation_required")
                _check_output(evidence.model_dump(mode="json"))
        feedback = completion_feedback(response, error)
    if evidence is None and feedback is None:
        raise ValueError("trial_seed_noncontent")
    can_repair = seed.mode == "repair" and row.completion.max_repairs > 0
    stop = "validated" if evidence is not None else "pending" if can_repair else "exhausted"
    failure = None if evidence else failure_dict(response.failure or dict(kind="response_validation",
        detail="canonical_model", diagnostics=capture.summary().model_dump(mode="json")))
    return dict(kind="historical_seed", row_id=row.id, stage=stage.stage, stage_id=stage.id,
        history_version=2, result_origin="current_seed_validation",
        validation_pair_sha256=seed.pair_sha256,
        ordinal=0, status="validated" if evidence else "failed", seed=seed.model_dump(mode="json"),
        seed_sha256=stage.seed_sha256, original_request_sha256=seed.original_request_sha256,
        original_response_sha256=seed.original_response_sha256,
        **(dict(original_diagnostic_sha256=seed.diagnostic.original_diagnostic_sha256) if diagnostic else {}),
        new_validation_request_sha256=seed.new_request_sha256, request_sha256=seed.new_request_sha256,
        completion=deepcopy(request["completion"]), completion_stop=stop,
        completion_feedback=feedback.model_dump(mode="json") if feedback else None,
        reason=None if evidence else "trial_result_invalid", failure=failure,
        evidence=evidence.model_dump(mode="json") if evidence else None,
        result=response.model_dump(mode="json"))


def check_seed_event(event):
    """Structural integrity before excluding a historical event from charges."""
    try:
        seed = HistoricalSeed.model_validate_json(_json(event["seed"]))
        checked_payload(seed, event["seed_sha256"])
        if "history_version" in event:
            original_pair = seed.diagnostic.pairing if seed.carrier == "diagnostic_delivery" else seed.response.provenance
            if (type(event["history_version"]) is not int or event["history_version"] != 2
                    or event["result_origin"] != "current_seed_validation"
                    or event["validation_pair_sha256"] != seed.pair_sha256
                    or event["result"]["provenance"] != original_pair.model_dump(mode="json")):
                raise ValueError
        if seed.carrier == "diagnostic_delivery" and (
                event["original_diagnostic_sha256"] != seed.diagnostic.original_diagnostic_sha256
                or event["result_origin"] != "current_seed_validation"):
            raise ValueError
        if seed.mode == "validated_dependency" and (event["status"], event["completion_stop"]) not in {
                ("validated", "validated"), ("failed", "exhausted")}:
            raise ValueError
        if (event["completion"]["round"] != 0 or event["ordinal"] != 0
                or event["completion"]["source_sha256"] != seed.source_sha256
                or (event["row_id"], event["stage_id"], event["stage"]) != (seed.row_id, seed.stage_id, seed.stage)
                or event["original_request_sha256"] != seed.original_request_sha256
                or event["original_response_sha256"] != seed.original_response_sha256
                or event["new_validation_request_sha256"] != seed.new_request_sha256
                or event["request_sha256"] != seed.new_request_sha256
                or any(k in event for k in ("reservation", "token_refresh", "completion_ordinal", "seconds"))):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise ValueError("trial_seed_history_invalid") from None
    return seed
