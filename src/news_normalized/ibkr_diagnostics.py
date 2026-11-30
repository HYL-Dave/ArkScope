"""Allowlisted news telemetry shared by worker, parent and read-only API."""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Iterable

from .ibkr_settings import PROVIDER_CODE

MAX_NEWS_REPORT_BYTES = 512 * 1024
NEWS_PROGRESS_PREFIX = "IBKR_NEWS_PROGRESS "
STAGES = frozenset({"startup", "connect", "discovery", "qualification", "headlines", "body", "retry", "pacing", "commit", "cleanup", "complete", "failed"})
REASONS = frozenset({
    "ibkr_news_request_timeout", "ibkr_news_request_failed", "ibkr_news_subscription_denied",
    "ibkr_news_window_incomplete", "ibkr_news_range_unverified", "ibkr_news_body_timeout",
    "ibkr_news_body_unavailable", "ibkr_news_transport_failed", "ibkr_news_job_timeout",
    "ibkr_news_budget_deferred", "ibkr_news_no_providers_selected", "ibkr_news_settings_invalid",
    "ibkr_news_partial", "ibkr_news_provider_unavailable", "ibkr_gateway_unavailable",
    "ibkr_news_completion_unknown", "ibkr_news_provider_window_incomplete",
    "ibkr_news_worker_protocol_invalid",
    "ibkr_news_settings_unavailable",
})
_COUNTS = frozenset({"completed", "empty", "timeout", "denied", "failed", "not_requested", "retries", "attempts", "returned_rows", "body_completed", "body_timeout", "body_denied", "samples", "malformed_count", "out_of_window_count", "requested_results", "before_cursor_count", "older_rows_skipped", "duplicate_rows_skipped"})
_COMMITTED = frozenset({"articles_inserted", "bodies_fetched", "legacy_rows_inserted", "legacy_rows_updated"})
_TIMES = frozenset({"headline_seconds", "qualification_seconds", "body_seconds", "pacing_seconds", "retry_seconds", "elapsed_seconds", "median_seconds", "p95_seconds", "max_seconds"})


def _number(value, *, integer=False):
    if type(value) not in ((int,) if integer else (int, float)):
        raise ValueError
    if not math.isfinite(value) or not 0 <= value <= (10**9 if integer else 86403):
        raise ValueError
    return value


def _counts(value, keys):
    if not isinstance(value, dict):
        raise ValueError
    return {key: _number(item, integer=True) for key, item in value.items() if key in keys}


def _codes(value):
    if not isinstance(value, (tuple, list)) or len(value) > 64:
        raise ValueError
    if any(not isinstance(code, str) or not PROVIDER_CODE.fullmatch(code) for code in value):
        raise ValueError
    if len(set(value)) != len(value):
        raise ValueError
    return list(value)


def _ticker(value, scope):
    if not isinstance(value, str) or not 1 <= len(value) <= 24 or not value.isprintable():
        raise ValueError
    if value not in scope:
        raise ValueError
    return value


def _aggregate(item, scope):
    if not isinstance(item, dict):
        raise ValueError
    out = _counts(item, _COUNTS)
    for key in _TIMES & item.keys():
        out[key] = None if item[key] is None else _number(item[key])
    if "ticker" in item:
        out["ticker"] = _ticker(item["ticker"], scope)
    if "provider" in item:
        out["provider"] = _codes([item["provider"]])[0]
    if "providers" in item:
        out["providers"] = _codes(item["providers"])
    if "coverage" in item:
        if item["coverage"] not in {"verified", "incomplete", "unverified", "not_requested"}:
            raise ValueError
        out["coverage"] = item["coverage"]
    for key in ("query_start", "query_end", "observed_min", "observed_max"):
        if key in item:
            raw = item[key]
            if raw is None:
                out[key] = None
            else:
                if not isinstance(raw, str) or len(raw) > 40:
                    raise ValueError
                stamp = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                if stamp.tzinfo is None:
                    raise ValueError
                out[key] = stamp.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    if "wire_date_mode" in item:
        if item["wire_date_mode"] not in {"compact", "unknown"}:
            raise ValueError
        out["wire_date_mode"] = item["wire_date_mode"]
    return out


def sanitize_news_requests(value: object, *, allowed_tickers: Iterable[str] | None = None) -> dict | None:
    """Keep bounded telemetry; ticker identities require caller-owned authority."""
    if not isinstance(value, dict):
        return None
    try:
        if type(value.get("version")) is not int or value["version"] != 1 or value.get("stage") not in STAGES:
            return None
        scope = frozenset(allowed_tickers) if allowed_tickers is not None else frozenset()
        coverage = value.get("coverage", "unverified")
        if coverage not in {"verified", "incomplete", "unverified", "not_requested"} or type(value.get("counts_complete", False)) is not bool:
            return None
        out = {
            "version": 1, "stage": value["stage"], "coverage": coverage,
            "elapsed_seconds": _number(value.get("elapsed_seconds", 0)),
            "gateway_lock_seconds": None if value.get("gateway_lock_seconds") is None else _number(value["gateway_lock_seconds"]),
            "counts_complete": value.get("counts_complete", False),
            "attempts": _number(value.get("attempts", 0), integer=True),
            "outcomes": _counts(value.get("outcomes", {}), _COUNTS),
            "committed_counts": _counts(value.get("committed_counts", {}), _COMMITTED),
            "deferred": _counts(value.get("deferred", {}), {"tickers", "bodies", "providers"}),
        }
        if "observed_at" in value:
            raw = value["observed_at"]
            if not isinstance(raw, str) or len(raw) > 40:
                raise ValueError
            stamp = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                raise ValueError
            out["observed_at"] = stamp.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        for key in ("discovered_providers", "selected_providers", "requested_providers"):
            out[key] = _codes(value.get(key, []))
        for key, identifier, limit, omitted_key in (
            ("tickers", "ticker", 5000, "omitted_ticker_count"),
            ("providers", "provider", 64, "omitted_provider_count"),
            ("combined_requests", "providers", 64, "omitted_combined_request_count"),
        ):
            items = value.get(key, [])
            if not isinstance(items, list) or len(items) > limit:
                raise ValueError
            omitted = _number(value.get(omitted_key, 0), integer=True)
            out[key] = []
            for item in items:
                try:
                    aggregate = _aggregate(item, scope)
                    if identifier not in aggregate:
                        raise ValueError
                except (ValueError, TypeError, OverflowError):
                    omitted += 1
                    continue
                out[key].append(aggregate)
            # Saturate valid counters so dropping a row cannot invalidate totals.
            out[omitted_key] = min(10**9, omitted)
        failures = value.get("failures", [])
        if not isinstance(failures, list) or len(failures) > 5000:
            raise ValueError
        out["failures"] = []
        omitted = _number(value.get("omitted_failure_count", 0), integer=True)
        for item in failures:
            if len(out["failures"]) == 25:
                omitted += 1
                continue
            try:
                if not isinstance(item, dict) or item.get("stage") not in STAGES or item.get("reason") not in REASONS:
                    raise ValueError
                failure = {
                    "stage": item["stage"], "reason": item["reason"],
                    "elapsed_seconds": _number(item.get("elapsed_seconds", 0)),
                    "attempts": _number(item.get("attempts", 0), integer=True),
                    "providers": _codes(item.get("providers", [])),
                    "ibkr_code": None if item.get("ibkr_code") is None else _number(item["ibkr_code"], integer=True),
                }
                if item.get("ticker") is not None:
                    failure["ticker"] = _ticker(item["ticker"], scope)
            except (ValueError, TypeError, OverflowError):
                omitted += 1
                continue
            out["failures"].append(failure)
        out["omitted_failure_count"] = min(10**9, omitted)
        return out
    except (ValueError, TypeError, OverflowError):
        return None


def sanitize_news_progress(value: object, *, allowed_tickers: Iterable[str]) -> dict | None:
    scope = frozenset(allowed_tickers)
    out = sanitize_news_requests(value, allowed_tickers=scope)
    if out is None:
        return None
    progress = {key: out[key] for key in ("version", "stage", "elapsed_seconds", "attempts", "committed_counts", "counts_complete")}
    try:
        if value.get("ticker") is not None:
            progress["ticker"] = _ticker(value["ticker"], scope)
        progress["providers"] = _codes(value.get("requested_providers", []))
    except (ValueError, TypeError):
        return None
    return progress
