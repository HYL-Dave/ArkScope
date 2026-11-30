import { useTranslation } from "react-i18next";
import type copy from "./i18n/resources/en/saArticleReview";
export type ReviewTextKey = keyof typeof copy;
export function useReviewText() {
  const { t } = useTranslation("explore");
  const labels = t(($) => $.saReview, { returnObjects: true });
  return labels;
}
export function reviewStatus(value: string | undefined, text: Record<ReviewTextKey, string>): string {
  if (value === "dispatching") return text.running;
  const semantic: Record<string, ReviewTextKey> = { preparation_pending: "imagePreparationPending", draining: "draining", stopped: "stopped", dependency_pending: "dependency_pending", ambiguous: "ambiguous", needs_evidence: "needsEvidence", protected_conflict: "protected", context_only: "contextOnly", transport_pending: "transportPending" };
  if (value && semantic[value]) return text[semantic[value]];
  const keys = ["ready", "running", "interrupted", "cancelled", "completed", "completed_with_exceptions", "applied", "reused", "suggested", "failed", "not_attempted", "validated", "prepared", "budget_paused", "finalized_partial", "finalizing_budget", "not_run_budget", "not_run_budget_group"] as const;
  const key = keys.find(key => key === value);
  return key ? text[key] : text.unknown;
}
export function reviewRequestId(): string { return crypto.randomUUID().replaceAll("-", ""); }

export function reviewChannel(value: string | undefined, text: Record<ReviewTextKey, string>): string {
  const names: Record<string, ReviewTextKey> = { claude: "channelClaude", chatgpt: "channelChatGPT",
    anthropic_api: "channelAnthropicApi", openai_api: "channelOpenAIApi" };
  return value && names[value] ? text[names[value]] : text.unknown;
}

export function reviewCode(value: string | null | undefined, text: Record<ReviewTextKey, string>): string {
  const labels: Record<string, ReviewTextKey> = {
    validated: "validated", completed: "completed", failed: "failed", cancelled: "cancelled",
    interrupted: "interrupted", non_content: "stopNonContent", exhausted: "stopExhausted",
    call_limit: "stopCallLimit", rate_limited: "stopRateLimited", review_rate_limited: "stopRateLimited",
    review_transport_retry_api_only: "retryApiOnly",
    review_sdk_incompatible: "sdkIncompatible",
    review_schema_setup_required: "runtimeSetup", review_store_unavailable: "runtimeStore",
    review_setup_required: "runtimeUnavailable", review_setup_unavailable: "runtimeUnavailable",
    review_auth_required: "runtimeAuth", review_auth_unavailable: "runtimeAuth",
    review_application_permission_required: "runtimePermission",
    review_route_unavailable: "runtimeRoute", review_probe_unavailable: "probeUnavailable",
    review_admission_required: "probeRequired", review_live_admission_required: "probeRequired",
    review_combination_not_open: "combinationNotOpen",
    review_subscription_output_limit_unknown: "subscriptionOutputLimitUnknown",
    review_probe_expired: "probeExpired", review_pairing_changed: "probeChanged", review_probe_changed: "probeChanged",
    review_probe_validation_failed: "probeFailed", review_probe_failed: "probeFailed",
    review_probe_pixels_failed: "probeFailed", review_probe_schema_failed: "feedbackSchema",
    review_probe_refused: "responseRefused", review_probe_incomplete: "responseIncomplete",
    review_probe_timeout: "localTimeout", review_probe_transport_failed: "transportFailure",
    review_probe_capture_failed: "outcomeUnknown",
    review_probe_interrupted: "outcomeUnknown", review_probe_status_unavailable: "probeStatusUnavailable",
    rate_wait_exhausted: "rateWaitExhausted",
    overload_wait_exhausted: "overloadWaitExhausted",
    review_model_access_rejected: "modelAccessRejected", review_account_auth_rejected: "accountAuthRejected",
    review_execution_state_capacity: "stateCapacityExceeded",
    review_batch_time_limit: "batchTimeLimit", review_executor_unexpected: "executorError",
    review_executor_cancelled: "executorInterrupted", review_execution_incomplete: "executionIncomplete",
    review_candidate_incomplete: "dependencyPending",
    review_publication_deadline: "imagePublicationDeadline",
    review_publication_uncertain: "imagePublicationUncertain",
    review_owner_unusable: "imagePublicationUncertain",
    review_profile_replaced: "imageAssetIdentityChanged",
    overloaded: "overloadRejected", review_overloaded: "overloadRejected", overload_rejected: "overloadRejected",
    quota_rejected: "quotaRejected", review_quota_rejected: "quotaRejected", rate_rejected: "rateRejected",
    local_timeout: "localTimeout", provider_timeout: "providerTimeout", output_exhausted: "outputExhausted",
    outcome_unknown: "outcomeUnknown", review_uncertain_dispatch: "outcomeUnknown",
    claude_rate_limit_invalid: "rateNoticeInvalid",
    invalid: "responseInvalid", incomplete: "responseIncomplete", refused: "responseRefused",
    timeout: "transportTimeout", review_timeout: "transportTimeout", network: "transportNetwork",
    dns: "transportNetwork", tls: "transportNetwork", transport: "transportFailure", cleanup: "transportFailure",
    local_admission: "transportAdmission", http: "transportProvider", provider: "transportProvider",
    response_structure: "feedbackSchema", response_validation: "feedbackSchema",
    maxLength: "ruleMaxLength", minLength: "ruleMinLength", maxItems: "ruleMaxItems", minItems: "ruleMinItems",
    type: "ruleType", required: "ruleRequired", additionalProperties: "ruleExtraFields",
    enum: "ruleEnum", pattern: "rulePattern", schema: "feedbackSchema",
    gap_row_required: "ruleGapRequired", gap_row_unexpected: "ruleGapUnexpected",
    gap_impact_conflicts_with_judgment: "ruleGapConflict",
    target_gap_requires_abstention: "ruleGapConflict", event_gap_requires_uncertain_assessment: "ruleGapConflict",
    gap_non_material_with_judgment_specific_reason: "fixNonMaterialJudgment",
    gap_non_material_with_conclusion_specific_reason: "fixNonMaterialConclusion",
    assessment_insufficient_or_contradictory: "fixInsufficient", abstain_for_target: "fixAbstain",
    comparison_gap_material: "ruleGapConflict", comparison_gap_selection: "feedbackGapSelection",
    comparison_gap_coverage: "feedbackGapCoverage", comparison_gap_reference: "feedbackReference",
    comparison_gap_duplicate: "feedbackDuplicate",
  };
  if (value && labels[value]) return text[labels[value]];
  if (value && /^review_publication_/.test(value)) return text.imagePublicationUncertain;
  if (value && /^(json_|anthropic_text_json_)/.test(value)) return text.feedbackJson;
  if (value && /^(canonical_|delivery_(schema|canonical)|compact_schema|siwc_output_validation|claude_(output_schema|final_schema))/.test(value)) return text.feedbackSchema;
  if (value && /^(delivery_quote_|dossier_quote_)/.test(value)) return text.feedbackQuote;
  if (value && /^(comparison_|dossier_|compact_|delivery_reference)/.test(value)) return text.feedbackContract;
  return text.unknown;
}
