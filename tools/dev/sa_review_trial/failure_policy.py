"""Answer quality never consumes the bounded transport failure streak."""

from src.sa.article_review_failures import failure_dict, safe_failure
from src.sa.article_review_diagnostics import SEMANTIC_CODES


CONTENT_DETAILS = frozenset({
    "json_duplicate_key", "json_nonfinite", "json_invalid", "json_object", "json_bytes",
    "canonical_schema", "canonical_model", "delivery_quote_missing", "delivery_quote_ambiguous",
    "delivery_reference_invalid", "delivery_schema_invalid", "delivery_canonical_invalid",
    "delivery_wire_limit", "delivery_expanded_limit", "compact_schema_invalid", "compact_result_bound",
    "compact_duplicate_reference", "compact_reference_invalid", "compact_gap_scope",
    "compact_cross_article_reference", "compact_decision_bound", "compact_target_kind",
    "compact_coverage_invalid", "compact_event_scope", "compact_context_fields", "output_bytes",
    "anthropic_tool_missing", "anthropic_delivery_conflict", "anthropic_text_json_missing",
    "anthropic_text_json_multiple", "anthropic_text_json_surrounding_text", "anthropic_text_json_invalid",
    "anthropic_text_json_duplicate_key", "anthropic_text_json_nonfinite", "anthropic_text_json_prose",
    "anthropic_text_json_object", "anthropic_text_json_fence", "claude_output_schema",
    "claude_output_bytes", "claude_final_schema", "claude_final_model", "siwc_output_validation",
})
SAFETY_DETAILS = frozenset({"transport_provenance", "model_mismatch", "claude_model_mismatch",
    "transport_secret", "output_secret", "chatgpt_output_secret", "claude_final_secret",
    "claude_envelope_secret", "siwc_secret_echo", "usage_over_limit", "chatgpt_usage_limit"})
INTEGRITY_REASONS = frozenset({"dossier_input_invalid", "dossier_assets_unavailable",
    "comparison_dossiers", "comparison_complete_candidate_set_required", "comparison_candidate_coverage",
    "comparison_dossier_coverage", "comparison_dossier_incomplete", "comparison_dossier_stale",
    "comparison_body_integrity", "comparison_paragraph_integrity", "comparison_target_key_ambiguous",
    "comparison_pixel_bound", "comparison_pixel_length", "comparison_input_or_assets_invalid",
    "comparison_gap_provenance", "comparison_gap_bound"})
ANSWER_REASONS = SEMANTIC_CODES - INTEGRITY_REASONS - {
    "dossier_result_invalid", "comparison_result_invalid"}


def _answer_failure(failure):
    issues = failure.diagnostics.issues if failure.diagnostics else ()
    if any(issue.type == "unknown" for issue in issues):
        return False
    if failure.detail in CONTENT_DETAILS:
        return True
    return failure.kind == "response_validation" and any(
        issue.reason_code in ANSWER_REASONS or issue.reason_code is None
        and issue.type != "validation" and issue.phase in {
            "json_parse", "wire_validation", "canonical_validation", "semantic_validation"}
        for issue in issues)


def failure_disposition(attempt):
    if attempt.get("status") == "validated":
        return "success"
    if attempt.get("status") == "running":
        return "pending"
    if attempt.get("status") != "failed":
        return "stop"
    failure = safe_failure(attempt.get("failure"))
    if failure is None:
        return "content" if attempt.get("reason") in {
            "trial_result_refused", "trial_result_incomplete"} else "stop"
    if (failure.cleanup_failed or failure.kind in {"cleanup", "local_admission"}
            or failure.detail in SAFETY_DETAILS or failure.diagnostics and any(
                issue.reason_code in INTEGRITY_REASONS for issue in failure.diagnostics.issues)):
        return "stop"
    if _answer_failure(failure):
        return "content"
    if failure.kind in {"network", "dns", "tls", "timeout"} and failure.detail is None:
        return "transient"
    if failure.kind == "http" and failure.http_status is not None and 500 <= failure.http_status <= 599:
        return "transient"
    return "stop"


def row_stop(attempts, row_id):
    ordered = sorted((a for a in attempts.values() if a["row_id"] == row_id and a["status"] != "running"),
                     key=lambda a: a.get("completion_ordinal", a["ordinal"]))
    streak, reason = 0, None
    for attempt in ordered:
        disposition = failure_disposition(attempt)
        if disposition == "stop":
            reason = "trial_row_safety_stop"
            break
        if reason is not None:
            continue
        if disposition == "success":
            streak = 0
        elif disposition == "transient":
            streak += 1
            if streak >= 3:
                reason = "trial_row_failure_limit"
    if reason is None:
        return None
    return dict(reason_code=reason, last_failures=[dict(ordinal=a["ordinal"],
        reason_code=a.get("reason"), failure=failure_dict(a.get("failure")))
        for a in ordered if a["status"] in {"failed", "interrupted"}][-3:])
