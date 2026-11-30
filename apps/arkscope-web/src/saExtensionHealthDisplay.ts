import type {
  SAExtensionDiagnosticEntry,
  SAExtensionDiagnosticRecurrence,
  SAExtensionHealthSegment,
  SAExtensionJobName,
} from "./api";
import { saSegmentLabel } from "./settings/settingsBackendCopy";
import type { SettingsT } from "./settings/settingsCopy";
import { formatSystemTimestamp } from "./timeDisplay";

const ORDER = [
  "config",
  "manifests",
  "launcher",
  "host_ping",
  "telemetry_binding",
  "telemetry_last",
  "market_news_repair",
  "capture_readback",
];

const SETUP_SEGMENTS = new Set([
  "config",
  "manifests",
  "launcher",
  "host_ping",
  "telemetry_binding",
  "capture_readback",
]);

const HASH_PREFIX = /^[a-f0-9]{8,12}$/;
const TARGET_REF = /^[A-Za-z0-9._:-]{1,128}$/;
const ERROR_TYPES = new Set([
  "Error", "TypeError", "NetworkError", "DOMException", "RangeError", "ReferenceError",
  "SyntaxError", "URIError", "EvalError", "AggregateError", "InternalError", "AbortError", "TimeoutError",
]);

const MARKS: Record<SAExtensionHealthSegment["state"], string> = {
  ok: "✓",
  warn: "—",
  fail: "✗",
};

export interface SAExtensionHealthDisplayRow {
  key: string;
  label: string;
  mark: string;
  tone: SAExtensionHealthSegment["state"];
  statusLabel?: string;
  copy: string;
  diagnostic: string | null;
  showDetail: boolean;
}

function count(segment: SAExtensionHealthSegment, key: string): number {
  const value = segment.counts?.[key];
  return typeof value === "number" && Number.isFinite(value) && value >= 0
    ? Math.floor(value)
    : 0;
}

function safePositiveInteger(value: unknown, maximum: number): number | null {
  return typeof value === "number"
    && Number.isInteger(value)
    && value >= 0
    && value <= maximum
    ? value
    : null;
}

function safeTimestamp(value: unknown): string | null {
  if (typeof value !== "string" || value.length > 64) return null;
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? null : formatSystemTimestamp(value);
}

function workloadLabel(value: unknown, t: SettingsT): string | null {
  switch (value) {
    case "sa_alpha_picks_refresh":
      return t(($) => $.dataSources.extension.workloads.alphaPicks);
    case "sa_market_news_refresh":
      return t(($) => $.dataSources.extension.workloads.marketNews);
    default:
      return null;
  }
}

function operationLabel(value: unknown, t: SettingsT): string | null {
  switch (value) {
    case "alpha_picks_sync":
    case "alpha_picks_body_repair":
    case "alpha_picks_comment_repair":
      return t(($) => $.dataSources.extension.workloads.alphaPicks);
    case "market_news_sync":
      return t(($) => $.dataSources.extension.workloads.marketNews);
    case "company_financial_capture":
      return t(($) => $.dataSources.extension.workloads.financials);
    default:
      return null;
  }
}

function stageLabel(value: unknown, t: SettingsT): string | null {
  switch (value) {
    case "tab_navigation": return t(($) => $.dataSources.extension.stages.tabNavigation);
    case "page_readiness": return t(($) => $.dataSources.extension.stages.pageReadiness);
    case "script_injection": return t(($) => $.dataSources.extension.stages.scriptInjection);
    case "content_parse": return t(($) => $.dataSources.extension.stages.contentParse);
    case "native_transport": return t(($) => $.dataSources.extension.stages.nativeTransport);
    case "local_persistence": return t(($) => $.dataSources.extension.stages.localPersistence);
    case "reconciliation": return t(($) => $.dataSources.extension.stages.reconciliation);
    case "extension_runtime": return t(($) => $.dataSources.extension.stages.extensionRuntime);
    default: return null;
  }
}

function reasonLabel(value: unknown, t: SettingsT): string | null {
  switch (value) {
    case "access_restricted": return t(($) => $.dataSources.extension.reasons.accessRestricted);
    case "login_required": return t(($) => $.dataSources.extension.reasons.loginRequired);
    case "modal_blocked": return t(($) => $.dataSources.extension.reasons.modalBlocked);
    case "navigation_timeout": return t(($) => $.dataSources.extension.reasons.navigationTimeout);
    case "detail_timeout": return t(($) => $.dataSources.extension.reasons.detailTimeout);
    case "dom_not_ready": return t(($) => $.dataSources.extension.reasons.domNotReady);
    case "parser_empty": return t(($) => $.dataSources.extension.reasons.parserEmpty);
    case "sa_article_body_missing": return t(($) => $.dataSources.extension.reasons.articleBodyMissing);
    case "sa_article_body_comment_thread": return t(($) => $.dataSources.extension.reasons.articleBodyCommentThread);
    case "sa_article_body_disclosure_only": return t(($) => $.dataSources.extension.reasons.articleBodyDisclosureOnly);
    case "sa_article_body_metadata_only": return t(($) => $.dataSources.extension.reasons.articleBodyMetadataOnly);
    case "native_host_unavailable": return t(($) => $.dataSources.extension.reasons.nativeHostUnavailable);
    case "extension_dependency_missing": return t(($) => $.dataSources.extension.reasons.extensionDependencyMissing);
    case "reconciliation_failed": return t(($) => $.dataSources.extension.reasons.reconciliationFailed);
    case "comment_scan_failed": return t(($) => $.dataSources.extension.reasons.commentScanFailed);
    case "article_context_changed": return t(($) => $.dataSources.extension.reasons.articleContextChanged);
    case "unknown_failure": return t(($) => $.dataSources.extension.reasons.unknownFailure);
    case "tab_closed": return t(($) => $.dataSources.extension.reasons.tabClosed);
    case "browser_api_failed": return t(($) => $.dataSources.extension.reasons.browserApiFailed);
    case "script_injection_failed": return t(($) => $.dataSources.extension.reasons.scriptInjectionFailed);
    case "native_response_invalid": return t(($) => $.dataSources.extension.reasons.nativeResponseInvalid);
    case "database_busy": return t(($) => $.dataSources.extension.reasons.databaseBusy);
    case "database_integrity_failed": return t(($) => $.dataSources.extension.reasons.databaseIntegrityFailed);
    case "database_write_failed": return t(($) => $.dataSources.extension.reasons.databaseWriteFailed);
    default: return null;
  }
}

function safeTarget(value: unknown): string | null {
  switch (value) {
    case "article_detail":
    case "article_comments":
    case "market_news_detail":
    case "phase":
      return value;
    default:
      return null;
  }
}

function admittedDiagnostic(
  value: SAExtensionDiagnosticEntry,
  t: SettingsT,
): {
  entry: SAExtensionDiagnosticEntry;
  stage: string;
  reason: string;
  target: string;
  occurredAt: string;
  attemptCount: number;
} | null {
  const stage = stageLabel(value?.stage, t);
  const reason = reasonLabel(value?.reason_code, t);
  const targetKind = safeTarget(value?.target_kind);
  const occurredAt = safeTimestamp(value?.occurred_at);
  const attemptCount = safePositiveInteger(value?.attempt_count, 1000);
  if (
    !stage
    || !reason
    || !targetKind
    || !occurredAt
    || attemptCount === null
    || attemptCount < 1
    || typeof value?.retryable !== "boolean"
  ) return null;
  const targetRef = typeof value.target_ref === "string" && TARGET_REF.test(value.target_ref)
    ? value.target_ref
    : null;
  const errorType = typeof value.error_type === "string" && ERROR_TYPES.has(value.error_type)
    ? value.error_type : null;
  return {
    entry: value,
    stage,
    reason: errorType ? `${reason} (${errorType})` : reason,
    target: targetRef ? `${targetKind} (${targetRef})` : targetKind,
    occurredAt,
    attemptCount,
  };
}

function admittedDiagnostics(
  segment: SAExtensionHealthSegment,
  t: SettingsT,
) {
  if (segment.diagnostics_status !== "recorded" || !Array.isArray(segment.diagnostics)) {
    return [];
  }
  return segment.diagnostics
    .slice(0, 32)
    .map((entry) => admittedDiagnostic(entry, t))
    .filter((entry): entry is NonNullable<typeof entry> => entry !== null);
}

function captureCounts(segment: SAExtensionHealthSegment, t: SettingsT): string | null {
  if (!segment.counts || typeof segment.counts !== "object") return null;
  const total = count(segment, "item_total");
  const retryable = count(segment, "failed_retryable");
  const complete = total > 0
    ? Math.max(0, total - retryable)
    : count(segment, "repaired") + count(segment, "already_present");
  if (total === 0 && retryable === 0 && complete === 0) return null;
  return t(($) => $.dataSources.extension.status.captureCounts, {
    complete,
    retryable,
    total,
  });
}

function commentStopLabel(value: unknown, t: SettingsT): string | null {
  switch (value) {
    case "timeout": return t(($) => $.dataSources.extension.commentProgress.stops.timeout);
    case "max_scrolls": return t(($) => $.dataSources.extension.commentProgress.stops.maxScrolls);
    case "stable_bottom": return t(($) => $.dataSources.extension.commentProgress.stops.stableBottom);
    case "controls_unresolved": return t(($) => $.dataSources.extension.commentProgress.stops.controlsUnresolved);
    case "unknown": return t(($) => $.dataSources.extension.commentProgress.stops.unknown);
    default: return null;
  }
}

function commentProgressCopy(segment: SAExtensionHealthSegment, t: SettingsT): string | null {
  if (
    segment.code !== "capture_deferred"
    && segment.code !== "capture_degraded"
    && segment.code !== "capture_failed"
  ) return null;
  const progress = segment.comment_progress;
  if (!progress || typeof progress !== "object") return null;
  const pending = safePositiveInteger(progress.pending_articles, Number.MAX_SAFE_INTEGER);
  const saved = safePositiveInteger(progress.net_new_comments, Number.MAX_SAFE_INTEGER);
  if (
    pending === null || pending < 1 || saved === null
    || !Array.isArray(progress.stop_reasons)
    || progress.stop_reasons.length < 1
    || progress.stop_reasons.length > 5
    || new Set(progress.stop_reasons).size !== progress.stop_reasons.length
  ) return null;
  const stops = progress.stop_reasons.map((reason) => commentStopLabel(reason, t));
  if (stops.some((label) => label === null)) return null;
  const savedCopy = saved === 1
    ? t(($) => $.dataSources.extension.commentProgress.saved_one, { count: saved })
    : t(($) => $.dataSources.extension.commentProgress.saved_other, { count: saved });
  const pendingCopy = pending === 1
    ? t(($) => $.dataSources.extension.commentProgress.pending_one, { count: pending })
    : t(($) => $.dataSources.extension.commentProgress.pending_other, { count: pending });
  return [savedCopy, pendingCopy, ...stops].join(" · ");
}

function commentBacklogCopy(segment: SAExtensionHealthSegment, t: SettingsT): string | null {
  const backlog = segment.comment_backlog;
  if (
    segment.job_name !== "sa_alpha_picks_refresh"
    || !backlog || typeof backlog !== "object" || Array.isArray(backlog)
    || Object.keys(backlog).length !== 2
    || backlog.recovery_mode !== "backfill"
    || segment.code === "comment_backlog_pending" && segment.outcome !== "complete"
  ) return null;
  const pending = safePositiveInteger(backlog.pending_articles, Number.MAX_SAFE_INTEGER);
  if (pending === null || pending < 1) return null;
  const pendingCopy = pending === 1
    ? t(($) => $.dataSources.extension.commentBacklog.pending_one, { count: pending })
    : t(($) => $.dataSources.extension.commentBacklog.pending_other, { count: pending });
  return [pendingCopy, t(($) => $.dataSources.extension.commentBacklog.coverageUnverified)].join(" · ");
}

function diagnosticCopy(segment: SAExtensionHealthSegment, t: SettingsT): string | null {
  if (segment.diagnostics_status === "rejected") {
    return t(($) => $.dataSources.extension.status.diagnosticsRejected);
  }
  if (
    segment.diagnostics_status === "absent"
    && (segment.outcome === "degraded" || segment.outcome === "failed")
  ) {
    return t(($) => $.dataSources.extension.status.legacyCauseAbsent);
  }
  const latest = admittedDiagnostics(segment, t).at(-1);
  return latest ? `${latest.stage} · ${latest.reason}` : null;
}

function captureContext(segment: SAExtensionHealthSegment, t: SettingsT): string[] {
  const parts: string[] = [];
  const workload = workloadLabel(segment.job_name, t);
  const occurredAt = safeTimestamp(segment.occurred_at);
  if (workload) parts.push(workload);
  if (occurredAt) parts.push(occurredAt);
  return parts;
}

function recurrenceDiagnostic(
  value: SAExtensionDiagnosticRecurrence,
  t: SettingsT,
): string | null {
  const workload = workloadLabel(value?.job_name, t);
  const stage = stageLabel(value?.stage, t);
  const reason = reasonLabel(value?.reason_code, t);
  const affected = safePositiveInteger(value?.affected_run_count, 20);
  const occurredAt = safeTimestamp(value?.latest_occurred_at);
  if (!workload || !stage || !reason || affected === null || affected < 1 || !occurredAt) {
    return null;
  }
  return t(($) => $.dataSources.extension.developer.recurrence, {
    value: `${workload} / ${stage} / ${reason} / ${affected} / ${occurredAt}`,
  });
}

function developerDiagnostic(segment: SAExtensionHealthSegment, t: SettingsT): string | null {
  if (segment.diagnostics_status !== "recorded") return null;
  const values: string[] = [];
  const workload = workloadLabel(segment.job_name, t);
  if (workload) {
    values.push(t(($) => $.dataSources.extension.developer.jobName, { value: workload }));
  }
  for (const item of admittedDiagnostics(segment, t)) {
    values.push(t(($) => $.dataSources.extension.developer.stage, { value: item.stage }));
    values.push(t(($) => $.dataSources.extension.developer.reason, { value: item.reason }));
    values.push(t(($) => $.dataSources.extension.developer.target, { value: item.target }));
    values.push(t(($) => $.dataSources.extension.developer.occurredAt, { value: item.occurredAt }));
    values.push(t(($) => $.dataSources.extension.developer.retryable, {
      value: String(item.entry.retryable),
    }));
    values.push(t(($) => $.dataSources.extension.developer.attemptCount, {
      value: item.attemptCount,
    }));
  }
  const omitted = safePositiveInteger(segment.diagnostics_omitted_count, 10_000);
  if (omitted !== null && omitted > 0) {
    values.push(t(($) => $.dataSources.extension.developer.omittedCount, { value: omitted }));
  }
  if (Array.isArray(segment.diagnostic_recurrence)) {
    for (const item of segment.diagnostic_recurrence.slice(0, 640)) {
      const recurrence = recurrenceDiagnostic(item, t);
      if (recurrence) values.push(recurrence);
    }
  }
  return values.length > 0 ? values.join(" · ") : null;
}

function structuredDetail(
  segment: SAExtensionHealthSegment,
  t: SettingsT,
  commentProgress: string | null,
  commentBacklog: string | null,
  partial: boolean,
): string {
  const status = segment.code;
  const stoppedDeferred = segment.deferred_reason === "collector_recovery_required";
  let value: string;
  switch (status) {
    case "collector_recovery_required": {
      const operation = operationLabel(segment.operation, t);
      const startedAt = safeTimestamp(segment.occurred_at);
      const recoverySince = safeTimestamp(segment.recovery_since);
      value = [
        t(($) => $.dataSources.extension.reasons.collectorRecoveryRequired),
        ...(operation ? [operation] : []),
        ...(startedAt ? [t(($) => $.dataSources.extension.status.taskStarted, { when: startedAt })] : []),
        ...(recoverySince ? [t(($) => $.dataSources.extension.status.recoverySince, { when: recoverySince })] : []),
      ].join(" · ");
      break;
    }
    case "login_required":
      value = t(($) => $.dataSources.extension.reasons.loginRequired);
      break;
    case "access_restricted":
      value = t(($) => $.dataSources.extension.reasons.accessRestricted);
      break;
    case "human_verification_required":
      value = t(($) => $.dataSources.extension.reasons.verificationRequired);
      break;
    case "rate_limited":
      value = t(($) => $.dataSources.extension.reasons.rateLimited);
      break;
    case "capture_complete":
      value = t(($) => $.dataSources.extension.status.captureComplete);
      break;
    case "comment_backlog_pending":
      value = commentBacklog && segment.state !== "fail"
        ? t(($) => $.dataSources.extension.commentBacklog.mainComplete)
        : t(($) => $.dataSources.extension.status.unknownWarning);
      break;
    case "capture_skipped":
      value = t(($) => $.dataSources.extension.status.captureSkipped);
      break;
    case "capture_deferred":
      value = stoppedDeferred ? t(($) => $.dataSources.extension.reasons.collectorRecoveryRequired)
        : partial ? t(($) => $.dataSources.extension.status.capturePartial)
          : t(($) => $.dataSources.extension.status.captureDeferred);
      break;
    case "capture_degraded":
      value = t(($) => $.dataSources.extension.status.captureDegraded);
      break;
    case "capture_failed":
      value = t(($) => $.dataSources.extension.status.captureFailed);
      if (stoppedDeferred) value += " · " + t(($) => $.dataSources.extension.reasons.collectorRecoveryRequired);
      break;
    case "telemetry_not_recorded":
      value = t(($) => $.dataSources.extension.status.telemetryNotRecorded);
      break;
    case "repair_active":
      value = t(($) => $.dataSources.extension.status.repairActive);
      break;
    case "repair_complete":
      value = t(($) => $.dataSources.extension.status.repairComplete);
      break;
    case "repair_retryable": {
      const failed = count(segment, "failed_retryable");
      value = failed === 1
        ? t(($) => $.dataSources.extension.status.repairRetryable_one, { count: failed })
        : t(($) => $.dataSources.extension.status.repairRetryable_other, { count: failed });
      break;
    }
    default:
      value = t(($) => $.dataSources.extension.status.unknownWarning);
      break;
  }

  if (
    status === "capture_complete"
    || status === "comment_backlog_pending"
    || status === "capture_skipped"
    || status === "capture_deferred"
    || status === "capture_degraded"
    || status === "capture_failed"
  ) {
    const context = captureContext(segment, t);
    const counts = captureCounts(segment, t);
    const cause = stoppedDeferred ? null : diagnosticCopy(segment, t);
    value = [
      ...context, value,
      ...(counts ? [counts] : []),
      ...(cause ? [cause] : []),
      ...(commentProgress ? [commentProgress] : []),
      ...(commentBacklog ? [commentBacklog] : []),
    ]
      .join(" · ");
    const omitted = safePositiveInteger(segment.diagnostics_omitted_count, 10_000);
    if (segment.diagnostics_status === "recorded" && omitted !== null && omitted > 0) {
      value += ` · ${t(($) => $.dataSources.extension.status.additionalDiagnostics, { count: omitted })}`;
    }
  } else if (status?.startsWith("repair_")) {
    const occurredAt = safeTimestamp(segment.occurred_at);
    if (occurredAt) value += ` · ${occurredAt}`;
  }

  const prefix = segment.manifest_hash_prefix?.toLowerCase();
  if (prefix && HASH_PREFIX.test(prefix)) {
    value += ` · ${t(($) => $.dataSources.extension.status.manifestPrefix, { hash: prefix })}`;
  }
  return value;
}

export function displaySAExtensionSegments(
  segments: SAExtensionHealthSegment[],
  t: SettingsT,
  developerMode = false,
): SAExtensionHealthDisplayRow[] {
  const byKey = new Map(segments.map((segment) => [segment.key, segment]));
  const ordered = [
    ...ORDER.filter((key) => byKey.has(key)).map((key) => byKey.get(key)!),
    ...segments.filter((segment) => !ORDER.includes(segment.key)),
  ];
  return ordered.map((segment) => {
    const isSetup = SETUP_SEGMENTS.has(segment.key) && !segment.code;
    const commentProgress = commentProgressCopy(segment, t);
    const commentBacklog = commentBacklogCopy(segment, t);
    const tone = segment.code === "comment_backlog_pending" && segment.state === "ok" ? "warn" : segment.state;
    const partial = commentProgress !== null
      && segment.code === "capture_deferred"
      && segment.state === "warn"
      && (segment.outcome == null || segment.outcome === "deferred");
    return {
      key: segment.key,
      label: saSegmentLabel(segment.key, t),
      mark: MARKS[tone] ?? "—",
      tone,
      ...(partial ? { statusLabel: t(($) => $.dataSources.extension.status.partial) } : {}),
      copy: isSetup
        ? String(segment.detail ?? "")
        : structuredDetail(segment, t, commentProgress, commentBacklog, partial),
      diagnostic: developerMode
        ? isSetup
          ? String(segment.detail ?? "").trim() || null
          : developerDiagnostic(segment, t)
        : null,
      showDetail: !isSetup,
    };
  });
}
