"""Pure validation and derivation for SA extension run outcomes."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Mapping


SCHEMA_VERSION = 2
ERROR_TYPES = frozenset({
    "Error", "TypeError", "NetworkError", "DOMException", "RangeError", "ReferenceError",
    "SyntaxError", "URIError", "EvalError", "AggregateError", "InternalError", "AbortError", "TimeoutError",
})
COMMENT_PENDING_REASONS = frozenset({"comment_backfill_pending", "controls_unresolved"})
COMMENT_EXCLUSION_REASONS = frozenset({"sa_list_comment_target_changed", "sa_article_comments_source_excluded", "sa_article_comments_archived", "sa_article_comments_age_excluded",
                                       "sa_article_comments_age_unknown", "sa_article_comments_age_future",
                                       "sa_portfolio_article_window_expired", "sa_portfolio_article_source_changed",
                                       "sa_portfolio_article_authorization_missing", "sa_portfolio_article_recent_required"})
COMMENT_STOP_REASONS = frozenset({"timeout", "max_scrolls", "stable_bottom", "controls_unresolved", "no_progress", "unknown"})
DEFERRED_REASONS = frozenset({"capacity_exhausted", "site_pacing", "waiting_for_priority_work", "collector_unavailable",
                              "collector_other_installation", "site_paused", "article_scope_unavailable",
                              "waiting_for_routine_window", "quick_budget_exhausted", "comment_handoff_failed", "collector_recovery_required"}) | COMMENT_PENDING_REASONS
_V2_FAILURE_REASONS = frozenset({"human_verification_required", "rate_limited"})

REASON_CODES = frozenset(
    {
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
    }
)

_SKIPPED_REASONS = frozenset({"not_due", "already_pending", "operator_cancelled", "upstream_failed", "comment_policy_excluded"})
_FAILED_PHASE_REASONS = REASON_CODES - {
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
}
_OUTCOME_FATAL_REASONS = frozenset({"protocol_invalid", "manifest_invalid"})

_ITEM_REASON_MATRIX = {
    "repaired": frozenset({"body_saved", "body_present_during_run"}),
    "already_present": frozenset({"body_present_at_freeze"}),
    "unavailable_at_source": frozenset(
        {"source_http_404", "source_http_410", "source_removed_marker"}
    ),
    "failed_retryable": frozenset(
        {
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
        }
    ),
}

_EVIDENCE_BY_UNAVAILABLE_REASON = {
    "source_http_404": "http_404",
    "source_http_410": "http_410",
    "source_removed_marker": "source_removed",
}

OPERATION_CONTRACTS = {
    "alpha_picks_comment_repair": {
        "modes": ("manual", "scheduled"),
        "job_name": "sa_alpha_picks_comment_repair",
        "phases": ("extraction", "persistence"),
        "fatal_phases": ("extraction", "persistence"),
        "allows_items": False,
    },
    "alpha_picks_body_repair": {
        "modes": ("manual",),
        "job_name": "sa_alpha_picks_body_repair",
        "phases": ("extraction", "persistence"),
        "fatal_phases": ("extraction", "persistence"),
        "allows_items": False,
    },
    "company_financial_capture": {
        "modes": ("current_tab", "manual", "scheduled"),
        "job_name": "sa_company_financial_capture",
        "phases": ("extraction", "persistence"),
        "fatal_phases": ("extraction", "persistence"),
        "allows_items": False,
    },
    "alpha_picks_sync": {
        "modes": ("quick", "full", "backfill"),
        "job_name": "sa_alpha_picks_refresh",
        "phases": (
            "current_picks",
            "closed_picks",
            "article_details",
            "reconciliation",
        ),
        "fatal_phases": ("current_picks", "closed_picks"),
        "allows_items": False,
    },
    "alpha_picks_manual_fetch": {
        "modes": ("manual",),
        "job_name": "sa_extension:manual_fetch",
        "phases": ("manual_fetch", "reconciliation"),
        "fatal_phases": ("manual_fetch",),
        "allows_items": False,
    },
    "market_news_sync": {
        "modes": ("quick", "full", "catchup"),
        "job_name": "sa_market_news_refresh",
        "phases": (
            "list_navigation",
            "list_scrape",
            "metadata_save",
            "detail_fetch",
            "capture_readback",
        ),
        "fatal_phases": ("list_navigation", "list_scrape", "metadata_save"),
        "allows_items": True,
    },
    "market_news_retry_recorded": {
        "modes": ("recorded",),
        "job_name": "sa_market_news_retry_recorded",
        "phases": ("manifest", "detail_fetch", "capture_readback"),
        "fatal_phases": ("manifest",),
        "allows_items": True,
    },
    "market_news_incident_recovery": {
        "modes": ("incident",),
        "job_name": "sa_market_news_incident_recovery",
        "phases": (
            "manifest",
            "metadata_rediscovery",
            "detail_fetch",
            "capture_readback",
        ),
        "fatal_phases": ("manifest",),
        "allows_items": True,
    },
}

_TOP_LEVEL_KEYS = frozenset(
    {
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
    }
)
_PHASE_KEYS = frozenset({"state", "reason_code"})
_ITEM_KEYS = frozenset(
    {"news_id", "state", "reason_code", "attempt_count", "evidence_code"}
)
_COUNT_KEYS = (
    "phase_complete",
    "phase_failed",
    "phase_skipped",
    "item_total",
    "repaired",
    "already_present",
    "unavailable_at_source",
    "failed_retryable",
)
_COMMENT_REPAIR_KEYS = frozenset({
    "article_id", "target_revision", "scope", "requested_budget_seconds", "started_at", "finished_at",
    "elapsed_ms", "navigation_ms", "scan_ms", "loaded_comments", "net_new_comments", "stop_reason",
    "traversal_terminal", "stage", "next_eligible_at",
})
_COMMENT_REPAIR_INTEGER_KEYS = (
    "target_revision", "requested_budget_seconds", "elapsed_ms", "navigation_ms", "scan_ms",
    "loaded_comments", "net_new_comments",
)
_AWARE_ISO_RE = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]+)?(?:Z|[+-][0-9]{2}:[0-9]{2})"
)


class ProtocolError(ValueError):
    """A stable protocol validation failure."""

    def __init__(self, code: str, message: str = "") -> None:
        self.code = code
        super().__init__(message or code)


def _fail(code: str = "protocol_invalid", message: str = "") -> None:
    raise ProtocolError(code, message)


def _error_type_keys(value: Mapping[str, Any], required: frozenset[str]) -> bool:
    return set(value) in (required, required | {"error_type"})


def _project_error_type(value: Mapping[str, Any], projected: dict[str, Any], *, failed: bool) -> dict[str, Any]:
    if "error_type" in value:
        name = value["error_type"]
        if not failed or not isinstance(name, str) or name not in ERROR_TYPES:
            _fail(message="invalid error_type")
        projected["error_type"] = name
    return projected


def validate_comment_progress(value: Any) -> dict[str, Any]:
    """Validate the optional v2 saved-but-incomplete comment summary."""
    if not isinstance(value, Mapping) or set(value) != {"pending_articles", "net_new_comments", "stop_reasons"}:
        _fail(message="invalid comment progress")
    for name, minimum in (("pending_articles", 1), ("net_new_comments", 0)):
        count = value[name]
        if type(count) is not int or not minimum <= count <= 9007199254740991:
            _fail(message="invalid comment progress count")
    stops = value["stop_reasons"]
    if (not isinstance(stops, list) or not stops
            or any(not isinstance(stop, str) or stop not in COMMENT_STOP_REASONS for stop in stops)
            or len(set(stops)) != len(stops)):
        _fail(message="invalid comment stop reasons")
    return {"pending_articles": value["pending_articles"], "net_new_comments": value["net_new_comments"],
            "stop_reasons": sorted(stops)}


def validate_comment_backlog(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping) or set(value) != {"pending_articles", "recovery_mode"}:
        _fail(message="invalid comment backlog")
    count = value["pending_articles"]
    if type(count) is not int or not 1 <= count <= 9007199254740991 or value["recovery_mode"] != "backfill":
        _fail(message="invalid comment backlog")
    return {"pending_articles": count, "recovery_mode": "backfill"}


def validate_comment_exclusions(value):
    if (not isinstance(value, Mapping) or not value or not set(value) <= COMMENT_EXCLUSION_REASONS
            or any(type(count) is not int or not 1 <= count <= 1_000_000 for count in value.values())):
        _fail(message="invalid comment exclusions")
    return dict(sorted(value.items()))


def _validate_repair_timestamp(value: Any) -> None:
    if not isinstance(value, str) or not _AWARE_ISO_RE.fullmatch(value):
        _fail(message="invalid comment repair timestamp")
    if value[-1] != "Z" and (int(value[-5:-3]) > 23 or int(value[-2:]) > 59):
        _fail(message="invalid comment repair timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        _fail(message="invalid comment repair timestamp")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        _fail(message="invalid comment repair timestamp")


_SCAN_METRIC_KEYS = frozenset({
    "read_comments_ms", "classify_controls_ms", "click_controls_ms", "loading_ms", "traversal_ms",
    "rounds", "measured_rounds", "max_round_ms", "round_ms_total", "bottom_rounds", "loading_rounds", "unresolved_rounds",
    "render_wait_rounds", "clicks", "traversal_steps", "max_stable_bottom_rounds",
})
_SCAN_ROUND_KEYS = ("measured_rounds", "bottom_rounds", "loading_rounds", "unresolved_rounds",
                    "render_wait_rounds", "max_stable_bottom_rounds")
_SCAN_TIMING_KEYS = frozenset({
    "timing_measured_rounds", "timing_unavailable_rounds", "timed_round_ms_total",
    "dispatch_to_entry_ms_total", "page_execution_ms_total", "exit_to_receipt_ms_total",
})


def validate_comment_repair(value: Any) -> dict[str, Any]:
    """Validate bounded, sanitized one-article history traversal evidence."""
    # Diagnostics imports protocol constants; defer this import to avoid a cycle.
    from src.sa.extension_diagnostics import STAGES

    if not isinstance(value, Mapping) or not _error_type_keys(
            {key: item for key, item in value.items() if key not in {"progress", "scan_metrics"}}, _COMMENT_REPAIR_KEYS):
        _fail(message="invalid comment repair evidence")
    article_id = value["article_id"]
    if not isinstance(article_id, str) or not re.fullmatch(r"[0-9]{1,20}", article_id):
        _fail(message="invalid comment repair article_id")
    for name in _COMMENT_REPAIR_INTEGER_KEYS:
        count = value[name]
        if type(count) is not int or not 0 <= count <= 9007199254740991:
            _fail(message="invalid comment repair count or timing")
    if value["scope"] != "history":
        _fail(message="invalid comment repair scope")
    for name in ("started_at", "finished_at"):
        _validate_repair_timestamp(value[name])
    if value["next_eligible_at"] is not None:
        _validate_repair_timestamp(value["next_eligible_at"])
    if any(value[name] > value["elapsed_ms"] for name in ("navigation_ms", "scan_ms")):
        _fail(message="comment repair component exceeds elapsed time")
    stop = value["stop_reason"]
    if not isinstance(stop, str) or stop not in COMMENT_STOP_REASONS:
        _fail(message="invalid comment repair stop reason")
    terminal = value["traversal_terminal"]
    if type(terminal) is not bool or (terminal and stop != "stable_bottom"):
        _fail(message="invalid comment repair terminal evidence")
    if not isinstance(value["stage"], str) or value["stage"] not in STAGES:
        _fail(message="invalid comment repair stage")
    projected = {name: value[name] for name in _COMMENT_REPAIR_KEYS}
    if "progress" in value:
        progress = value["progress"]
        if (not isinstance(progress, Mapping) or set(progress) != {"max_scroll_y"}
                or type(progress["max_scroll_y"]) is not int or not 0 <= progress["max_scroll_y"] <= 9007199254740991):
            _fail(message="invalid comment repair progress")
        projected["progress"] = dict(progress)
    if "scan_metrics" in value:
        metrics = value["scan_metrics"]
        if (not isinstance(metrics, Mapping) or set(metrics) not in (_SCAN_METRIC_KEYS, _SCAN_METRIC_KEYS | _SCAN_TIMING_KEYS)
                or any(type(item) is not int or not 0 <= item <= 9007199254740991 for item in metrics.values())
                or any(metrics[key] > metrics["rounds"] for key in _SCAN_ROUND_KEYS)):
            _fail(message="invalid comment repair scan metrics")
        if "timing_measured_rounds" in metrics:
            if (metrics["timing_measured_rounds"] + metrics["timing_unavailable_rounds"] != metrics["rounds"]
                    or metrics["timed_round_ms_total"] > metrics["round_ms_total"]
                    or sum(metrics[key] for key in ("dispatch_to_entry_ms_total", "page_execution_ms_total",
                                                   "exit_to_receipt_ms_total")) > metrics["timed_round_ms_total"]
                    or (metrics["timing_measured_rounds"] == 0 and metrics["timed_round_ms_total"] != 0)):
                _fail(message="invalid comment repair scan timing")
        projected["scan_metrics"] = dict(metrics)
    return _project_error_type(value, projected, failed=True)


def _validate_phase(name: str, value: Any, version: int) -> dict[str, Any]:
    if not isinstance(value, Mapping) or not _error_type_keys(value, _PHASE_KEYS):
        _fail(message=f"invalid phase payload: {name}")

    state = value.get("state")
    reason = value.get("reason_code")
    if state == "complete":
        if reason is not None:
            _fail(message=f"complete phase has a reason: {name}")
    elif state == "failed":
        if reason not in _FAILED_PHASE_REASONS and not (version == 2 and reason in _V2_FAILURE_REASONS):
            _fail(message=f"invalid failed-phase reason: {name}")
    elif state == "skipped":
        if reason not in _SKIPPED_REASONS:
            _fail(message=f"invalid skipped-phase reason: {name}")
    elif state == "deferred" and version == 2:
        if reason not in DEFERRED_REASONS:
            _fail(message=f"invalid deferred-phase reason: {name}")
    else:
        _fail(message=f"invalid phase state: {name}")
    return _project_error_type(value, {"state": state, "reason_code": reason}, failed=state == "failed")


def _validate_item(value: Any, seen_ids: set[str]) -> dict[str, Any]:
    if not isinstance(value, Mapping) or not _error_type_keys(value, _ITEM_KEYS):
        _fail(message="invalid item payload")

    news_id = value.get("news_id")
    state = value.get("state")
    reason = value.get("reason_code")
    attempts = value.get("attempt_count")
    evidence = value.get("evidence_code")

    if not isinstance(news_id, str) or not news_id.strip() or news_id in seen_ids:
        _fail(message="invalid or duplicate news_id")
    seen_ids.add(news_id)

    allowed_reasons = _ITEM_REASON_MATRIX.get(state)
    if allowed_reasons is None:
        _fail(message="invalid item state")
    if reason not in allowed_reasons:
        _fail("incompatible_state_reason")
    if isinstance(attempts, bool) or not isinstance(attempts, int) or attempts < 0:
        _fail(message="invalid attempt_count")
    if state != "already_present" and attempts < 1:
        _fail(message="attempt_count must record an attempt")

    if state == "unavailable_at_source":
        if evidence != _EVIDENCE_BY_UNAVAILABLE_REASON[reason]:
            _fail("incompatible_state_reason")
    elif evidence is not None:
        _fail("incompatible_state_reason")

    return _project_error_type(value, {
        "news_id": news_id,
        "state": state,
        "reason_code": reason,
        "attempt_count": attempts,
        "evidence_code": evidence,
    }, failed=state == "failed_retryable")


def _derive_counts(phases: Mapping[str, Mapping[str, Any]], items: list[dict[str, Any]], version: int):
    counts = {key: 0 for key in _COUNT_KEYS}
    if version == 2:
        counts["phase_deferred"] = 0
    for phase in phases.values():
        counts[f"phase_{phase['state']}"] += 1
    counts["item_total"] = len(items)
    for item in items:
        counts[item["state"]] += 1
    return counts


def _derive_outcome(contract: Mapping[str, Any], phases, counts) -> str:
    phase_values = list(phases.values())
    if all(phase["state"] == "skipped" for phase in phase_values):
        if counts["item_total"] != 0:
            _fail(message="skipped run cannot contain item outcomes")
        return "skipped"

    fatal_phases = set(contract["fatal_phases"])
    if any(
        phases[name]["state"] == "failed"
        or phases[name]["reason_code"] in _OUTCOME_FATAL_REASONS
        for name in fatal_phases
    ):
        return "failed"
    if any(
        phase["state"] == "failed"
        and phase["reason_code"] in _OUTCOME_FATAL_REASONS
        for phase in phase_values
    ):
        return "failed"

    if any(phase["state"] == "skipped" and phase["reason_code"] != "comment_policy_excluded" for phase in phase_values):
        _fail(message="partially skipped run lacks a fatal failure")
    if any(phase["state"] == "failed" for phase in phase_values):
        return "degraded"
    if counts["failed_retryable"]:
        return "degraded"
    if any(phase["state"] == "deferred" for phase in phase_values):
        return "deferred"
    return "complete"


def derive_run_result(payload: Any) -> dict[str, Any]:
    """Validate a versioned result and derive its canonical aggregate truth."""

    if not isinstance(payload, Mapping) or "schema_version" not in payload:
        _fail("legacy_unstructured")
    if set(payload) - _TOP_LEVEL_KEYS:
        _fail(message="unknown top-level field")
    version = payload.get("schema_version")
    if type(version) is not int or version not in {1, 2}:
        _fail(message="unsupported schema version")

    operation = payload.get("operation")
    contract = OPERATION_CONTRACTS.get(operation)
    if contract is None or payload.get("mode") not in contract["modes"]:
        _fail(message="unknown operation or mode")

    raw_phases = payload.get("phases")
    expected_phases = tuple(contract["phases"])
    if not isinstance(raw_phases, Mapping) or set(raw_phases) != set(expected_phases):
        _fail(message="phase set does not match operation")
    phases = {
        name: _validate_phase(name, raw_phases[name], version)
        for name in expected_phases
    }
    earlier_failure = False
    for phase in phases.values():
        if phase["reason_code"] == "upstream_failed" and not earlier_failure:
            _fail(message="upstream skip lacks an earlier failure")
        if phase["state"] == "failed":
            earlier_failure = True
    comment_phase = {"alpha_picks_sync": "article_details", "alpha_picks_manual_fetch": "manual_fetch",
                     "alpha_picks_comment_repair": "extraction"}.get(operation)
    progress = None
    backlog = None
    repair = None
    exclusions = None
    if "comment_exclusions" in payload:
        if version != 2 or comment_phase is None:
            _fail(message="comment exclusions require v2 comment work")
        exclusions = validate_comment_exclusions(payload["comment_exclusions"])
    if "comment_repair" in payload:
        if version != 2 or operation != "alpha_picks_comment_repair":
            _fail(message="comment repair evidence requires v2 comment worker")
        repair = validate_comment_repair(payload["comment_repair"])
    if "comment_backlog" in payload:
        if version != 2 or operation != "alpha_picks_sync" or payload["mode"] != "quick":
            _fail(message="comment backlog requires quick sync")
        backlog = validate_comment_backlog(payload["comment_backlog"])
    if "comment_progress" in payload:
        if version != 2 or comment_phase is None or phases[comment_phase]["state"] not in {"deferred", "failed"}:
            _fail(message="comment progress requires unfinished comment work")
        progress = validate_comment_progress(payload["comment_progress"])
    for name, phase in phases.items():
        if phase["reason_code"] == "comment_policy_excluded" and (not exclusions or comment_phase is None):
            _fail(message="comment exclusion phase requires evidence")
        if phase["reason_code"] in COMMENT_PENDING_REASONS:
            if name != comment_phase or progress is None:
                _fail(message="comment deferral requires comment progress")
            if phase["reason_code"] == "controls_unresolved" and "controls_unresolved" not in progress["stop_reasons"]:
                _fail(message="unresolved controls missing from comment progress")

    raw_items = payload.get("item_outcomes")
    if not isinstance(raw_items, list):
        _fail(message="item_outcomes must be a list")
    seen_ids: set[str] = set()
    items = [_validate_item(item, seen_ids) for item in raw_items]
    if items and not contract["allows_items"]:
        _fail(message="operation does not allow item outcomes")

    counts = _derive_counts(phases, items, version)
    declared_counts = payload.get("counts")
    if declared_counts is not None:
        if not isinstance(declared_counts, Mapping):
            _fail("count_mismatch")
        if set(declared_counts) != set(counts):
            _fail("count_mismatch")
        if any(declared_counts[key] != counts[key] for key in counts):
            _fail("count_mismatch")

    derived_outcome = _derive_outcome(contract, phases, counts)
    if operation == "alpha_picks_comment_repair" and derived_outcome == "complete":
        if repair is None or not repair["traversal_terminal"]:
            _fail(message="complete comment worker requires terminal evidence")
    claimed_outcome = payload.get("derived_outcome")
    if claimed_outcome is not None and claimed_outcome != derived_outcome:
        _fail(message="derived outcome mismatch")

    if derived_outcome == "deferred":
        db_status = "deferred"
    else:
        db_status = "succeeded" if derived_outcome in {"complete", "skipped"} else "failed"
    healthy = backlog is None and derived_outcome == "complete" and operation in {
        "alpha_picks_sync",
        "market_news_sync",
    } and all(phase["state"] == "complete" for name, phase in phases.items() if name != comment_phase)
    claimed_healthy = payload.get("healthy_anchor_eligible")
    if claimed_healthy is not None and claimed_healthy is not healthy:
        _fail(message="healthy anchor mismatch")

    result = {
        "schema_version": version,
        "operation": operation,
        "mode": payload["mode"],
        "job_name": contract["job_name"],
        "derived_outcome": derived_outcome,
        "db_status": db_status,
        "healthy_anchor_eligible": healthy,
        "phases": phases,
        "counts": counts,
        "item_outcomes": items,
    }
    # Do not add defaults to historical receipts: their canonical hashes are durable.
    if progress is not None:
        result["comment_progress"] = progress
    if backlog is not None:
        result["comment_backlog"] = backlog
    if repair is not None:
        result["comment_repair"] = repair
    if exclusions is not None:
        result["comment_exclusions"] = exclusions
    return result


__all__ = [
    "DEFERRED_REASONS",
    "ERROR_TYPES",
    "OPERATION_CONTRACTS",
    "ProtocolError",
    "REASON_CODES",
    "SCHEMA_VERSION",
    "derive_run_result",
    "validate_comment_repair",
]
