(function (root) {
  "use strict";

  var SCHEMA_VERSION = 2;
  var ERROR_TYPES = Object.freeze([
    "Error", "TypeError", "NetworkError", "DOMException", "RangeError", "ReferenceError",
    "SyntaxError", "URIError", "EvalError", "AggregateError", "InternalError", "AbortError", "TimeoutError",
  ]);
  var COMMENT_PENDING_REASONS = ["comment_backfill_pending", "controls_unresolved"];
  var COMMENT_EXCLUSION_REASONS = Object.freeze(["sa_article_comments_source_excluded", "sa_article_comments_archived", "sa_article_comments_age_excluded",
    "sa_article_comments_age_unknown", "sa_article_comments_age_future",
    "sa_list_comment_target_changed", "sa_portfolio_article_window_expired", "sa_portfolio_article_source_changed",
    "sa_portfolio_article_authorization_missing", "sa_portfolio_article_recent_required"]);
  var COMMENT_STOP_REASONS = Object.freeze(["timeout", "max_scrolls", "stable_bottom", "controls_unresolved", "no_progress", "unknown"]);
  var DEFERRED_REASONS = Object.freeze(["capacity_exhausted", "site_pacing", "waiting_for_priority_work", "collector_unavailable", "collector_other_installation", "site_paused", "article_scope_unavailable",
    "waiting_for_routine_window", "quick_budget_exhausted", "comment_handoff_failed", "collector_recovery_required"].concat(COMMENT_PENDING_REASONS));
  var V2_FAILURE_REASONS = ["human_verification_required", "rate_limited"];
  var REASON_CODES = Object.freeze([
    "body_saved",
    "body_present_at_freeze",
    "body_present_during_run",
    "source_http_404",
    "source_http_410",
    "source_removed_marker",
    "access_restricted",
    "login_required",
    "modal_blocked",
    "navigation_timeout",
    "detail_timeout",
    "dom_not_ready",
    "parser_empty",
    "sa_article_body_missing",
    "sa_article_body_comment_thread",
    "sa_article_body_disclosure_only",
    "sa_article_body_metadata_only",
    "native_host_unavailable",
    "detail_save_failed",
    "extension_dependency_missing",
    "interrupted",
    "unknown_failure",
    "not_due",
    "already_pending",
    "comment_policy_excluded",
    "operator_cancelled",
    "upstream_failed",
    "protocol_invalid",
    "manifest_invalid",
    "telemetry_unavailable",
    "current_scope_failed",
    "closed_scope_failed",
    "article_metadata_failed",
    "article_detail_failed",
    "comment_scan_failed",
    "reconciliation_failed",
    "list_navigation_failed",
    "list_scrape_failed",
    "metadata_save_failed",
    "detail_queue_failed",
    "capture_readback_failed",
    "company_layout_unrecognized",
    "company_capture_rejected",
  ]);

  var SKIPPED_REASONS = Object.freeze(["not_due", "already_pending", "operator_cancelled", "upstream_failed", "comment_policy_excluded"]);
  var FAILED_PHASE_REASONS = REASON_CODES.filter(function (reason) {
    return [
      "body_saved",
      "body_present_at_freeze",
      "body_present_during_run",
      "source_http_404",
      "source_http_410",
      "source_removed_marker",
      "not_due",
      "already_pending",
      "comment_policy_excluded",
      "operator_cancelled",
      "upstream_failed",
      "telemetry_unavailable",
    ].indexOf(reason) === -1;
  });
  var OUTCOME_FATAL_REASONS = Object.freeze(["protocol_invalid", "manifest_invalid"]);

  var ITEM_REASON_MATRIX = Object.freeze({
    repaired: Object.freeze(["body_saved", "body_present_during_run"]),
    already_present: Object.freeze(["body_present_at_freeze"]),
    unavailable_at_source: Object.freeze([
      "source_http_404",
      "source_http_410",
      "source_removed_marker",
    ]),
    failed_retryable: Object.freeze([
      "access_restricted",
      "login_required",
      "modal_blocked",
      "navigation_timeout",
      "detail_timeout",
      "dom_not_ready",
      "parser_empty",
      "native_host_unavailable",
      "detail_save_failed",
      "extension_dependency_missing",
      "interrupted",
      "unknown_failure",
    ]),
  });

  var EVIDENCE_BY_UNAVAILABLE_REASON = Object.freeze({
    source_http_404: "http_404",
    source_http_410: "http_410",
    source_removed_marker: "source_removed",
  });

  var OPERATION_CONTRACTS = Object.freeze({
    alpha_picks_comment_repair: Object.freeze({
      modes: Object.freeze(["manual", "scheduled"]),
      job_name: "sa_alpha_picks_comment_repair",
      phases: Object.freeze(["extraction", "persistence"]),
      fatal_phases: Object.freeze(["extraction", "persistence"]),
      allows_items: false,
    }),
    alpha_picks_body_repair: Object.freeze({
      modes: Object.freeze(["manual"]),
      job_name: "sa_alpha_picks_body_repair",
      phases: Object.freeze(["extraction", "persistence"]),
      fatal_phases: Object.freeze(["extraction", "persistence"]),
      allows_items: false,
    }),
    company_financial_capture: Object.freeze({
      modes: Object.freeze(["current_tab", "manual", "scheduled"]),
      job_name: "sa_company_financial_capture",
      phases: Object.freeze(["extraction", "persistence"]),
      fatal_phases: Object.freeze(["extraction", "persistence"]),
      allows_items: false,
    }),
    alpha_picks_sync: Object.freeze({
      modes: Object.freeze(["quick", "full", "backfill"]),
      job_name: "sa_alpha_picks_refresh",
      phases: Object.freeze(["current_picks", "closed_picks", "article_details", "reconciliation"]),
      fatal_phases: Object.freeze(["current_picks", "closed_picks"]),
      allows_items: false,
    }),
    alpha_picks_manual_fetch: Object.freeze({
      modes: Object.freeze(["manual"]),
      job_name: "sa_extension:manual_fetch",
      phases: Object.freeze(["manual_fetch", "reconciliation"]),
      fatal_phases: Object.freeze(["manual_fetch"]),
      allows_items: false,
    }),
    market_news_sync: Object.freeze({
      modes: Object.freeze(["quick", "full", "catchup"]),
      job_name: "sa_market_news_refresh",
      phases: Object.freeze([
        "list_navigation",
        "list_scrape",
        "metadata_save",
        "detail_fetch",
        "capture_readback",
      ]),
      fatal_phases: Object.freeze(["list_navigation", "list_scrape", "metadata_save"]),
      allows_items: true,
    }),
    market_news_retry_recorded: Object.freeze({
      modes: Object.freeze(["recorded"]),
      job_name: "sa_market_news_retry_recorded",
      phases: Object.freeze(["manifest", "detail_fetch", "capture_readback"]),
      fatal_phases: Object.freeze(["manifest"]),
      allows_items: true,
    }),
    market_news_incident_recovery: Object.freeze({
      modes: Object.freeze(["incident"]),
      job_name: "sa_market_news_incident_recovery",
      phases: Object.freeze(["manifest", "metadata_rediscovery", "detail_fetch", "capture_readback"]),
      fatal_phases: Object.freeze(["manifest"]),
      allows_items: true,
    }),
  });

  var TOP_LEVEL_KEYS = Object.freeze([
    "schema_version",
    "operation",
    "mode",
    "phases",
    "item_outcomes",
    "counts",
    "derived_outcome",
    "healthy_anchor_eligible",
    "comment_progress",
    "comment_backlog",
    "comment_repair",
    "comment_exclusions",
  ]);
  var PHASE_KEYS = Object.freeze(["state", "reason_code"]);
  var ITEM_KEYS = Object.freeze([
    "news_id",
    "state",
    "reason_code",
    "attempt_count",
    "evidence_code",
  ]);
  var COUNT_KEYS = Object.freeze([
    "phase_complete",
    "phase_failed",
    "phase_skipped",
    "item_total",
    "repaired",
    "already_present",
    "unavailable_at_source",
    "failed_retryable",
  ]);
  var COMMENT_REPAIR_KEYS = Object.freeze([
    "article_id", "target_revision", "scope", "requested_budget_seconds", "started_at", "finished_at",
    "elapsed_ms", "navigation_ms", "scan_ms", "loaded_comments", "net_new_comments", "stop_reason",
    "traversal_terminal", "stage", "next_eligible_at",
  ]);
  var COMMENT_REPAIR_INTEGER_KEYS = Object.freeze([
    "target_revision", "requested_budget_seconds", "elapsed_ms", "navigation_ms", "scan_ms",
    "loaded_comments", "net_new_comments",
  ]);
  // Keep the pure protocol usable without loading extension_diagnostics.js.
  var COMMENT_REPAIR_STAGES = Object.freeze([
    "tab_navigation", "page_readiness", "script_injection", "content_parse", "native_transport",
    "local_persistence", "reconciliation", "extension_runtime",
  ]);
  var AWARE_ISO_RE = /^([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})(?:\.[0-9]+)?(?:Z|[+-]([0-9]{2}):([0-9]{2}))$/;

  class ProtocolError extends Error {
    constructor(code, message) {
      super(message || code);
      this.name = "ProtocolError";
      this.code = code;
    }
  }

  function fail(code, message) {
    throw new ProtocolError(code || "protocol_invalid", message || "");
  }

  function isObject(value) {
    return value !== null && typeof value === "object" && !Array.isArray(value);
  }

  function sortedKeys(value) {
    return Object.keys(value).sort();
  }

  function hasExactKeys(value, expected) {
    if (!isObject(value)) return false;
    var actual = sortedKeys(value);
    var wanted = expected.slice().sort();
    if (actual.length !== wanted.length) return false;
    for (var i = 0; i < actual.length; i++) {
      if (actual[i] !== wanted[i]) return false;
    }
    return true;
  }

  function includes(values, value) {
    return values.indexOf(value) !== -1;
  }

  function hasErrorTypeKeys(value, required) {
    return hasExactKeys(value, required)
      || hasExactKeys(value, required.concat(["error_type"]));
  }

  function projectErrorType(value, projected, failed) {
    if (Object.prototype.hasOwnProperty.call(value, "error_type")) {
      if (!failed || !includes(ERROR_TYPES, value.error_type)) {
        fail("protocol_invalid", "invalid error_type");
      }
      projected.error_type = value.error_type;
    }
    return projected;
  }

  function validateCommentProgress(value) {
    if (!hasExactKeys(value, ["pending_articles", "net_new_comments", "stop_reasons"])) {
      fail("protocol_invalid", "invalid comment progress");
    }
    if (!Number.isSafeInteger(value.pending_articles) || value.pending_articles < 1
        || !Number.isSafeInteger(value.net_new_comments) || value.net_new_comments < 0) {
      fail("protocol_invalid", "invalid comment progress count");
    }
    var stops = value.stop_reasons;
    if (!Array.isArray(stops) || !stops.length || stops.some(function (stop, index) {
      return !includes(COMMENT_STOP_REASONS, stop) || stops.indexOf(stop) !== index;
    })) fail("protocol_invalid", "invalid comment stop reasons");
    return {pending_articles:value.pending_articles, net_new_comments:value.net_new_comments,
      stop_reasons:stops.slice().sort()};
  }

  function validateRepairTimestamp(value) {
    var match = typeof value === "string" && AWARE_ISO_RE.exec(value);
    // JS $ also matches before a trailing newline; require the entire string.
    if (!match || match[0] !== value) fail("protocol_invalid", "invalid comment repair timestamp");
    var year = Number(match[1]), month = Number(match[2]), day = Number(match[3]);
    var calendar = new Date(0);
    calendar.setUTCFullYear(year, month - 1, day);
    if (year < 1 || calendar.getUTCFullYear() !== year || calendar.getUTCMonth() !== month - 1
        || calendar.getUTCDate() !== day || Number(match[4]) > 23 || Number(match[5]) > 59
        || Number(match[6]) > 59 || (match[7] && (Number(match[7]) > 23 || Number(match[8]) > 59))) {
      fail("protocol_invalid", "invalid comment repair timestamp");
    }
  }

  var SCAN_METRIC_KEYS = Object.freeze([
    "read_comments_ms", "classify_controls_ms", "click_controls_ms", "loading_ms", "traversal_ms",
    "rounds", "measured_rounds", "max_round_ms", "round_ms_total", "bottom_rounds", "loading_rounds", "unresolved_rounds",
    "render_wait_rounds", "clicks", "traversal_steps", "max_stable_bottom_rounds",
  ]);
  var SCAN_ROUND_KEYS = Object.freeze(["measured_rounds", "bottom_rounds", "loading_rounds", "unresolved_rounds",
    "render_wait_rounds", "max_stable_bottom_rounds"]);
  var SCAN_TIMING_KEYS = Object.freeze([
    "timing_measured_rounds", "timing_unavailable_rounds", "timed_round_ms_total",
    "dispatch_to_entry_ms_total", "page_execution_ms_total", "exit_to_receipt_ms_total",
  ]);

  function validateCommentRepair(value) {
    var base = value && typeof value === "object" ? Object.assign({}, value) : value;
    if (base) delete base.progress;
    if (base) delete base.scan_metrics;
    if (!hasErrorTypeKeys(base, COMMENT_REPAIR_KEYS)) {
      fail("protocol_invalid", "invalid comment repair evidence");
    }
    if (typeof value.article_id !== "string" || !value.article_id.length
        || value.article_id.length > 20 || /[^0-9]/.test(value.article_id)) {
      fail("protocol_invalid", "invalid comment repair article_id");
    }
    COMMENT_REPAIR_INTEGER_KEYS.forEach(function (name) {
      if (!Number.isSafeInteger(value[name]) || value[name] < 0) {
        fail("protocol_invalid", "invalid comment repair count or timing");
      }
    });
    if (value.scope !== "history") fail("protocol_invalid", "invalid comment repair scope");
    validateRepairTimestamp(value.started_at);
    validateRepairTimestamp(value.finished_at);
    if (value.next_eligible_at !== null) validateRepairTimestamp(value.next_eligible_at);
    if (value.navigation_ms > value.elapsed_ms || value.scan_ms > value.elapsed_ms) {
      fail("protocol_invalid", "comment repair component exceeds elapsed time");
    }
    if (!includes(COMMENT_STOP_REASONS, value.stop_reason)) {
      fail("protocol_invalid", "invalid comment repair stop reason");
    }
    if (typeof value.traversal_terminal !== "boolean"
        || (value.traversal_terminal && value.stop_reason !== "stable_bottom")) {
      fail("protocol_invalid", "invalid comment repair terminal evidence");
    }
    if (!includes(COMMENT_REPAIR_STAGES, value.stage)) fail("protocol_invalid", "invalid comment repair stage");
    var projected = {};
    COMMENT_REPAIR_KEYS.forEach(function (name) { projected[name] = value[name]; });
    if (Object.prototype.hasOwnProperty.call(value, "progress")) {
      var progress = value.progress;
      if (!progress || typeof progress !== "object" || Array.isArray(progress)
          || Object.keys(progress).length !== 1 || !Number.isSafeInteger(progress.max_scroll_y) || progress.max_scroll_y < 0) {
        fail("protocol_invalid", "invalid comment repair progress");
      }
      projected.progress = {max_scroll_y:progress.max_scroll_y};
    }
    if (Object.prototype.hasOwnProperty.call(value, "scan_metrics")) {
      var metrics = value.scan_metrics;
      var metricKeys = metrics && Object.keys(metrics).length === SCAN_METRIC_KEYS.length
        ? SCAN_METRIC_KEYS : SCAN_METRIC_KEYS.concat(SCAN_TIMING_KEYS);
      if (!metrics || typeof metrics !== "object" || Array.isArray(metrics)
          || Object.keys(metrics).length !== metricKeys.length
          || metricKeys.some(function (key) {return !Number.isSafeInteger(metrics[key]) || metrics[key] < 0;})
          || SCAN_ROUND_KEYS.some(function (key) {return metrics[key] > metrics.rounds;})) {
        fail("protocol_invalid", "invalid comment repair scan metrics");
      }
      if (metricKeys.length !== SCAN_METRIC_KEYS.length
          && (metrics.timing_measured_rounds + metrics.timing_unavailable_rounds !== metrics.rounds
            || metrics.timed_round_ms_total > metrics.round_ms_total
            || metrics.dispatch_to_entry_ms_total + metrics.page_execution_ms_total + metrics.exit_to_receipt_ms_total > metrics.timed_round_ms_total
            || (metrics.timing_measured_rounds === 0 && metrics.timed_round_ms_total !== 0))) {
        fail("protocol_invalid", "invalid comment repair scan timing");
      }
      projected.scan_metrics = Object.assign({}, metrics);
    }
    return projectErrorType(value, projected, true);
  }

  function validatePhase(name, value, version) {
    if (!hasErrorTypeKeys(value, PHASE_KEYS)) {
      fail("protocol_invalid", "invalid phase payload: " + name);
    }
    var state = value.state;
    var reason = value.reason_code;
    if (state === "complete") {
      if (reason !== null) fail("protocol_invalid", "complete phase has a reason: " + name);
    } else if (state === "failed") {
      if (!includes(FAILED_PHASE_REASONS, reason) && !(version === 2 && includes(V2_FAILURE_REASONS, reason))) {
        fail("protocol_invalid", "invalid failed-phase reason: " + name);
      }
    } else if (state === "skipped") {
      if (!includes(SKIPPED_REASONS, reason)) {
        fail("protocol_invalid", "invalid skipped-phase reason: " + name);
      }
    } else if (state === "deferred" && version === 2) {
      if (!includes(DEFERRED_REASONS, reason)) fail("protocol_invalid", "invalid deferred-phase reason: " + name);
    } else {
      fail("protocol_invalid", "invalid phase state: " + name);
    }
    return projectErrorType(value, {state: state, reason_code: reason}, state === "failed");
  }

  function validateItem(value, seenIds) {
    if (!hasErrorTypeKeys(value, ITEM_KEYS)) {
      fail("protocol_invalid", "invalid item payload");
    }
    var newsId = value.news_id;
    var state = value.state;
    var reason = value.reason_code;
    var attempts = value.attempt_count;
    var evidence = value.evidence_code;
    if (typeof newsId !== "string" || !newsId.trim() || seenIds[newsId]) {
      fail("protocol_invalid", "invalid or duplicate news_id");
    }
    seenIds[newsId] = true;

    var allowedReasons = ITEM_REASON_MATRIX[state];
    if (!allowedReasons) fail("protocol_invalid", "invalid item state");
    if (!includes(allowedReasons, reason)) fail("incompatible_state_reason");
    if (!Number.isInteger(attempts) || attempts < 0) {
      fail("protocol_invalid", "invalid attempt_count");
    }
    if (state !== "already_present" && attempts < 1) {
      fail("protocol_invalid", "attempt_count must record an attempt");
    }

    if (state === "unavailable_at_source") {
      if (evidence !== EVIDENCE_BY_UNAVAILABLE_REASON[reason]) {
        fail("incompatible_state_reason");
      }
    } else if (evidence !== null) {
      fail("incompatible_state_reason");
    }
    return projectErrorType(value, {
      news_id: newsId,
      state: state,
      reason_code: reason,
      attempt_count: attempts,
      evidence_code: evidence,
    }, state === "failed_retryable");
  }

  function deriveCounts(phases, items, version) {
    var counts = {
      phase_complete: 0,
      phase_failed: 0,
      phase_skipped: 0,
      item_total: items.length,
      repaired: 0,
      already_present: 0,
      unavailable_at_source: 0,
      failed_retryable: 0,
    };
    if (version === 2) counts.phase_deferred = 0;
    Object.keys(phases).forEach(function (name) {
      counts["phase_" + phases[name].state] += 1;
    });
    items.forEach(function (item) {
      counts[item.state] += 1;
    });
    return counts;
  }

  function deriveOutcome(contract, phases, counts) {
    var phaseValues = contract.phases.map(function (name) { return phases[name]; });
    if (phaseValues.every(function (phase) { return phase.state === "skipped"; })) {
      if (counts.item_total !== 0) fail("protocol_invalid", "skipped run cannot contain items");
      return "skipped";
    }

    var fatalFailure = contract.fatal_phases.some(function (name) {
      return phases[name].state === "failed"
        || includes(OUTCOME_FATAL_REASONS, phases[name].reason_code);
    });
    if (fatalFailure) return "failed";
    if (phaseValues.some(function (phase) {
      return phase.state === "failed" && includes(OUTCOME_FATAL_REASONS, phase.reason_code);
    })) return "failed";

    if (phaseValues.some(function (phase) { return phase.state === "skipped" && phase.reason_code !== "comment_policy_excluded"; })) {
      fail("protocol_invalid", "partially skipped run lacks a fatal failure");
    }
    if (phaseValues.some(function (phase) { return phase.state === "failed"; })) return "degraded";
    if (counts.failed_retryable > 0) return "degraded";
    if (phaseValues.some(function (phase) { return phase.state === "deferred"; })) return "deferred";
    return "complete";
  }

  function deriveRunResult(payload) {
    if (!isObject(payload) || !("schema_version" in payload)) fail("legacy_unstructured");
    if (Object.keys(payload).some(function (key) { return !includes(TOP_LEVEL_KEYS, key); })) {
      fail("protocol_invalid", "unknown top-level field");
    }
    var version = payload.schema_version;
    if (version !== 1 && version !== 2) {
      fail("protocol_invalid", "unsupported schema version");
    }

    var operation = payload.operation;
    var contract = OPERATION_CONTRACTS[operation];
    if (!contract || !includes(contract.modes, payload.mode)) {
      fail("protocol_invalid", "unknown operation or mode");
    }
    if (!isObject(payload.phases)) fail("protocol_invalid", "phases must be an object");
    var actualPhaseNames = sortedKeys(payload.phases);
    var expectedPhaseNames = contract.phases.slice().sort();
    if (actualPhaseNames.length !== expectedPhaseNames.length
        || actualPhaseNames.some(function (name, index) { return name !== expectedPhaseNames[index]; })) {
      fail("protocol_invalid", "phase set does not match operation");
    }
    var phases = {};
    var earlierFailure = false;
    contract.phases.forEach(function (name) {
      phases[name] = validatePhase(name, payload.phases[name], version);
      if (phases[name].reason_code === "upstream_failed" && !earlierFailure) {
        fail("protocol_invalid", "upstream skip lacks an earlier failure");
      }
      if (phases[name].state === "failed") earlierFailure = true;
    });
    var commentPhase = {alpha_picks_sync:"article_details", alpha_picks_manual_fetch:"manual_fetch",
      alpha_picks_comment_repair:"extraction"}[operation];
    var progress = null;
    var backlog = null;
    var repair = null;
    var exclusions = null;
    if (Object.prototype.hasOwnProperty.call(payload, "comment_exclusions")) {
      var rawExclusions = payload.comment_exclusions;
      if (version !== 2 || !commentPhase || !rawExclusions || typeof rawExclusions !== "object"
          || Array.isArray(rawExclusions) || !Object.keys(rawExclusions).length
          || Object.keys(rawExclusions).some(function (key) {
            return !includes(COMMENT_EXCLUSION_REASONS,key) || !Number.isSafeInteger(rawExclusions[key])
              || rawExclusions[key] < 1 || rawExclusions[key] > 1000000;
          })) fail("protocol_invalid", "invalid comment exclusions");
      exclusions = Object.assign({},rawExclusions);
    }
    if (Object.prototype.hasOwnProperty.call(payload, "comment_repair")) {
      if (version !== 2 || operation !== "alpha_picks_comment_repair") {
        fail("protocol_invalid", "comment repair evidence requires v2 comment worker");
      }
      repair = validateCommentRepair(payload.comment_repair);
    }
    if (Object.prototype.hasOwnProperty.call(payload, "comment_backlog")) {
      var rawBacklog = payload.comment_backlog;
      if (version !== 2 || operation !== "alpha_picks_sync" || payload.mode !== "quick"
          || !hasExactKeys(rawBacklog, ["pending_articles", "recovery_mode"])
          || !Number.isSafeInteger(rawBacklog.pending_articles) || rawBacklog.pending_articles < 1
          || rawBacklog.recovery_mode !== "backfill") fail("protocol_invalid", "invalid comment backlog");
      backlog = {pending_articles:rawBacklog.pending_articles, recovery_mode:"backfill"};
    }
    if (Object.prototype.hasOwnProperty.call(payload, "comment_progress")) {
      if (version !== 2 || !commentPhase || !includes(["deferred", "failed"], phases[commentPhase].state)) {
        fail("protocol_invalid", "comment progress requires unfinished comment work");
      }
      progress = validateCommentProgress(payload.comment_progress);
    }
    Object.keys(phases).forEach(function (name) {
      if (phases[name].reason_code === "comment_policy_excluded" && (!exclusions || !commentPhase)) {
        fail("protocol_invalid", "comment exclusion phase requires evidence");
      }
      if (!includes(COMMENT_PENDING_REASONS, phases[name].reason_code)) return;
      if (name !== commentPhase || !progress) fail("protocol_invalid", "comment deferral requires comment progress");
      if (phases[name].reason_code === "controls_unresolved" && !includes(progress.stop_reasons, "controls_unresolved")) {
        fail("protocol_invalid", "unresolved controls missing from comment progress");
      }
    });

    if (!Array.isArray(payload.item_outcomes)) {
      fail("protocol_invalid", "item_outcomes must be a list");
    }
    var seenIds = Object.create(null);
    var items = payload.item_outcomes.map(function (item) {
      return validateItem(item, seenIds);
    });
    if (items.length && !contract.allows_items) {
      fail("protocol_invalid", "operation does not allow item outcomes");
    }

    var counts = deriveCounts(phases, items, version);
    if (payload.counts !== undefined) {
      if (!hasExactKeys(payload.counts, Object.keys(counts))) fail("count_mismatch");
      if (Object.keys(counts).some(function (key) { return payload.counts[key] !== counts[key]; })) {
        fail("count_mismatch");
      }
    }

    var derivedOutcome = deriveOutcome(contract, phases, counts);
    if (operation === "alpha_picks_comment_repair" && derivedOutcome === "complete"
        && (!repair || !repair.traversal_terminal)) {
      fail("protocol_invalid", "complete comment worker requires terminal evidence");
    }
    if (payload.derived_outcome !== undefined && payload.derived_outcome !== derivedOutcome) {
      fail("protocol_invalid", "derived outcome mismatch");
    }
    var dbStatus = derivedOutcome === "deferred" ? "deferred"
      : includes(["complete", "skipped"], derivedOutcome) ? "succeeded" : "failed";
    var healthy = !backlog && derivedOutcome === "complete"
      && includes(["alpha_picks_sync", "market_news_sync"], operation)
      && Object.keys(phases).every(function (name) { return name === commentPhase || phases[name].state === "complete"; });
    if (payload.healthy_anchor_eligible !== undefined
        && payload.healthy_anchor_eligible !== healthy) {
      fail("protocol_invalid", "healthy anchor mismatch");
    }

    var result = {
      schema_version: version,
      operation: operation,
      mode: payload.mode,
      job_name: contract.job_name,
      derived_outcome: derivedOutcome,
      db_status: dbStatus,
      healthy_anchor_eligible: healthy,
      phases: phases,
      counts: counts,
      item_outcomes: items,
    };
    // Missing optional fields must not change historical receipt identities.
    if (progress) result.comment_progress = progress;
    if (backlog) result.comment_backlog = backlog;
    if (repair) result.comment_repair = repair;
    if (exclusions) result.comment_exclusions = exclusions;
    return result;
  }

  root.SAExtensionRunProtocol = Object.freeze({
    COMMENT_EXCLUSION_REASONS: COMMENT_EXCLUSION_REASONS,
    DEFERRED_REASONS: DEFERRED_REASONS,
    ERROR_TYPES: ERROR_TYPES,
    OPERATION_CONTRACTS: OPERATION_CONTRACTS,
    ProtocolError: ProtocolError,
    REASON_CODES: REASON_CODES,
    COMMENT_STOP_REASONS: COMMENT_STOP_REASONS,
    SCHEMA_VERSION: SCHEMA_VERSION,
    deriveRunResult: deriveRunResult,
    validateCommentRepair: validateCommentRepair,
  });
}(globalThis));
