"""Collect IBKR news through the normalized local writer in an isolated process."""

from __future__ import annotations

import argparse
from contextlib import contextmanager, nullcontext, redirect_stderr
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
import io
import json
import logging
import sqlite3
import time
from typing import Any, Iterable


DEFAULT_MAX_ARTICLES = 50_000
DEFAULT_MAX_BODY_FETCHES = 50_000
DEFAULT_MAX_RETRY_BODY_FETCHES = 25
_COUNT_KEYS = (
    "articles_seen",
    "articles_inserted",
    "bodies_fetched",
    "legacy_rows_inserted",
    "legacy_rows_updated",
    "projection_skipped_no_ticker",
    "retry_bodies_attempted",
    "retry_bodies_fetched",
    "tickers_scanned",
    "headline_pages_requested",
    "headline_saturated_tickers",
    "headline_incomplete_tickers",
)
_LEG_STATUSES = frozenset({"succeeded", "partial", "failed"})


def _parse_tickers(value: str) -> list[str]:
    tickers = [item.strip().upper() for item in value.split(",") if item.strip()]
    if not tickers:
        raise argparse.ArgumentTypeError("--tickers must contain at least one ticker")
    return tickers


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Write IBKR news directly to normalized SQLite tables."
    )
    parser.add_argument("--tickers", required=True, type=_parse_tickers)
    parser.add_argument(
        "--max-articles", type=int, default=DEFAULT_MAX_ARTICLES,
        help="Maximum headline records to process in this worker run.",
    )
    parser.add_argument(
        "--max-body-fetches", type=int, default=DEFAULT_MAX_BODY_FETCHES,
        help="Maximum article-body requests to spend in this worker run.",
    )
    parser.add_argument(
        "--max-retry-body-fetches",
        type=int,
        default=DEFAULT_MAX_RETRY_BODY_FETCHES,
        help="Maximum due local article-body retries after the independent fresh scan.",
    )
    parser.add_argument(
        "--gateway-lock-held",
        action="store_true",
        help="Parent scheduler already holds the shared IBKR Gateway lock.",
    )
    parser.add_argument("--news-settings-json", default=None)
    parser.add_argument("--news-budget-seconds", type=float, default=None)
    parser.add_argument("--news-progress", action="store_true")
    args = parser.parse_args(argv)
    if (
        args.max_articles < 0
        or args.max_body_fetches < 0
        or args.max_retry_body_fetches < 0
    ):
        parser.error("budgets must be non-negative")
    if args.news_budget_seconds is not None and not 0 < args.news_budget_seconds <= 86400:
        parser.error("news budget must be finite and positive")
    return args


def _mapping(value: Any) -> dict[str, Any]:
    if is_dataclass(value):
        return asdict(value)
    if isinstance(value, dict):
        return dict(value)
    return {}


def _continuation_counts(value: Any) -> dict[str, Any] | None:
    data = _mapping(value)
    if not data:
        return None
    ticker_count = len(data.get("deferred_tickers") or ())
    body_count = len(data.get("deferred_body_ids") or ())
    has_cursor = bool(data.get("cursor"))
    if not ticker_count and not body_count and not has_cursor:
        return None
    return {
        "deferred_ticker_count": ticker_count,
        "deferred_body_count": body_count,
        "has_cursor": has_cursor,
    }


def _nonnegative_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _iso_timestamp(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or len(text) > 64:
        return None
    parseable = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        datetime.fromisoformat(parseable)
    except ValueError:
        return None
    return text


def _sanitize_body_backlog(value: Any) -> dict[str, Any] | None:
    data = _mapping(value)
    status = data.get("status")
    if status == "unavailable":
        return {"status": "unavailable"}
    if status != "ok":
        return None
    counts = {
        key: _nonnegative_int(data.get(key))
        for key in ("due_now", "scheduled_later", "never_attempted")
    }
    if any(value is None for value in counts.values()):
        return {"status": "unavailable"}
    provider_not_entitled = None
    if "provider_not_entitled" in data:
        provider_not_entitled = _nonnegative_int(
            data.get("provider_not_entitled")
        )
        if provider_not_entitled is None:
            return {"status": "unavailable"}
    earliest = _iso_timestamp(data.get("earliest_next_retry_at"))
    if data.get("earliest_next_retry_at") is not None and earliest is None:
        return {"status": "unavailable"}
    result = {
        "status": "ok",
        **counts,
        "earliest_next_retry_at": earliest,
    }
    if provider_not_entitled is not None:
        result["provider_not_entitled"] = provider_not_entitled
    return result


def _sanitize_legs(data: dict[str, Any]) -> dict[str, str] | None:
    retry = data.get("retry_status")
    fresh = data.get("fresh_status")
    if retry not in _LEG_STATUSES or fresh not in _LEG_STATUSES:
        return None
    return {"retry": retry, "fresh": fresh}


def sanitize_worker_result(result: Any, *, allowed_tickers: Iterable[str] = ()) -> dict[str, Any]:
    data = _mapping(result)
    payload: dict[str, Any] = {"status": str(data.get("status") or "unknown")}
    for key in _COUNT_KEYS:
        try:
            payload[key] = int(data.get(key) or 0)
        except (TypeError, ValueError):
            payload[key] = 0

    errors = data.get("errors") or {}
    error_count = len(errors) if isinstance(errors, dict) else 0
    payload["error_count"] = error_count
    error_classes: list[str] = []
    if isinstance(errors, dict):
        if any(key != "retry_queue" for key in errors):
            error_classes.append("ProviderError")
        if "retry_queue" in errors:
            error_classes.append("RetryBacklogError")
    payload["error_classes"] = error_classes

    continuation = _continuation_counts(data.get("continuation"))
    if continuation is not None:
        payload["continuation"] = continuation
    legs = _sanitize_legs(data)
    if legs is not None:
        payload["legs"] = legs
    backlog = _sanitize_body_backlog(data.get("body_backlog"))
    if backlog is not None:
        payload["body_backlog"] = backlog
    from .ibkr_diagnostics import sanitize_news_requests, REASONS
    report = sanitize_news_requests(data.get("news_requests"), allowed_tickers=allowed_tickers)
    if report is not None:
        payload["news_requests"] = report
    for key in ("reason_code", "error_code"):
        if data.get(key) in REASONS:
            payload[key] = data[key]
    return payload


_MAX_ERROR_LEN = 600


def _is_retryable_worker_error(message: str) -> bool:
    return "market_data.db write lock busy" in message


def sanitize_worker_error(exc: BaseException) -> dict[str, Any]:
    message = str(exc)[:_MAX_ERROR_LEN]
    retryable = _is_retryable_worker_error(message)
    payload = {"status": "failed"}
    for key in _COUNT_KEYS:
        payload[key] = None
    payload["counts_complete"] = False
    payload["error_count"] = 1
    payload["error_classes"] = [type(exc).__name__]
    payload["error"] = message if retryable else ""
    payload["retryable"] = retryable
    if isinstance(exc, ConnectionError):
        payload["error_code"] = "ibkr_gateway_unavailable"
    return payload


@contextmanager
def _suppress_provider_stderr_logging():
    previous_disable = logging.root.manager.disable
    try:
        logging.disable(logging.CRITICAL)
        with redirect_stderr(io.StringIO()):
            yield
    finally:
        logging.disable(previous_disable)


def _apply_provider_config() -> None:
    from src.data_provider_config import DataProviderConfigStore, apply_env

    apply_env(DataProviderConfigStore())


def _run_worker(
    tickers: Iterable[str],
    *,
    max_articles: int,
    max_body_fetches: int,
    max_retry_body_fetches: int,
    gateway_lock_held: bool,
    news_settings=None,
    news_budget_seconds=None,
    progress_cb=None,
) -> Any:
    from data_sources.ibkr_client_id import ibkr_client_id_for
    from data_sources.ibkr_source import IBKRDataSource
    from src.ibkr_gateway_lock import ibkr_gateway_lock
    from src.market_data_admin import resolve_market_db_path
    from src.market_data_direct import market_write_lock
    from src.news_normalized.ibkr_adapter import IBKRNormalizedProvider
    from src.news_normalized.ibkr_runtime import IBKRRuntimeGateway, IBKRNewsBudget
    from src.news_normalized.ibkr_settings import IBKRNewsSettings, parse_ibkr_news_settings
    from src.news_normalized.models import WriterBudget
    from src.news_normalized.store import NormalizedNewsStore
    from src.news_normalized.writer import write_news_batch

    settings = news_settings if isinstance(news_settings, IBKRNewsSettings) else parse_ibkr_news_settings(news_settings)
    if settings.provider_codes == ():
        return {"status": "skipped", "reason_code": "ibkr_news_no_providers_selected"}
    limits = IBKRNewsBudget(time.monotonic() + min(settings.job_timeout_seconds, news_budget_seconds if news_budget_seconds is not None else settings.job_timeout_seconds),
                            headline_timeout_seconds=settings.headline_timeout_seconds,
                            request_spacing_seconds=settings.request_spacing_seconds)
    tickers = tuple(tickers)
    limits.set_remaining_tickers(len(tickers))
    source = IBKRDataSource(client_id=ibkr_client_id_for("news"))
    gateway = IBKRRuntimeGateway(source, settings=settings, budget=limits, progress_cb=progress_cb,
                                 allowed_tickers=tickers)
    conn = None
    gateway_lock = nullcontext() if gateway_lock_held else ibkr_gateway_lock()
    try:
        with gateway_lock:
            has_provider_work = any(
                (
                    max_articles,
                    max_body_fetches,
                    max_retry_body_fetches,
                )
            )
            available_provider_codes = (
                gateway.discover_news_provider_codes()
                if has_provider_work
                else None
            )
            provider = IBKRNormalizedProvider(
                gateway,
                acquire_gateway_lock=False,
            )
            conn = sqlite3.connect(resolve_market_db_path(), timeout=10.0)
            store = NormalizedNewsStore(conn)
            if available_provider_codes is not None:
                with market_write_lock():
                    store.reconcile_ibkr_10172_retry_policy(
                        now=datetime.now(timezone.utc),
                        available_provider_codes=available_provider_codes if settings.provider_codes is None else available_provider_codes & frozenset(settings.provider_codes),
                    )
            retry_query_failed = False
            try:
                selection = store.select_ibkr_body_retries(
                    now=datetime.now(timezone.utc),
                    limit=max_retry_body_fetches,
                    available_provider_codes=available_provider_codes,
                    **({"selected_provider_codes": settings.provider_codes} if settings.provider_codes is not None else {}),
                )
                retry_body_ids = selection.article_ids
            except Exception:
                retry_query_failed = True
                retry_body_ids = ()

            body_backlog = {"status": "unavailable"}
            def check_retry_queue():
                nonlocal body_backlog
                try:
                    backlog = store.summarize_ibkr_body_backlog(
                        now=datetime.now(timezone.utc),
                        available_provider_codes=available_provider_codes,
                    )
                    body_backlog = {
                        "status": "ok", "due_now": backlog.due_now,
                        "scheduled_later": backlog.scheduled_later,
                        "never_attempted": backlog.never_attempted,
                        "earliest_next_retry_at": backlog.earliest_next_retry_at,
                        "provider_not_entitled": backlog.provider_not_entitled,
                    }
                except Exception:
                    return "unavailable"
                return "unavailable" if retry_query_failed else None

            headline_index = 0
            def admit_work(stage, ticker):
                nonlocal headline_index
                if stage == "headline":
                    headline_index += 1
                    limits.set_remaining_tickers(len(tickers) - headline_index)
                elif stage == "body_retry":
                    limits.set_remaining_tickers(0)
                return limits.allow_primary(settings.body_timeout_seconds if stage != "headline" else settings.headline_timeout_seconds)

            result = write_news_batch(
                store,
                provider,
                tickers,
                WriterBudget(max_articles, max_body_fetches),
                retry_body_ids=retry_body_ids,
                project_legacy=True,
                write_lock_factory=market_write_lock,
                retry_bodies_after_headlines=True,
                audit_partial_as_failed=True,
                admit_work=admit_work,
                commit_cb=gateway.acknowledge,
                check_retry_queue=check_retry_queue,
            )
            data = _mapping(result)
            coverage_counts = getattr(
                gateway, "headline_coverage_counts", lambda: {}
            )()
            for key in (
                "headline_pages_requested",
                "headline_saturated_tickers",
                "headline_incomplete_tickers",
            ):
                if key in coverage_counts:
                    # The writer can stop mid-iterator before the gateway records
                    # incomplete coverage. These are overlapping, not additive counts.
                    data[key] = max(data.get(key, 0), coverage_counts[key]) if key == "headline_incomplete_tickers" else coverage_counts[key]
            errors = dict(data.get("errors") or {})
            data["body_backlog"] = body_backlog

            retry_status = str(data.get("retry_status") or "succeeded")
            fresh_status = str(
                data.get("fresh_status") or data.get("status") or "failed"
            )
            data["retry_status"] = retry_status
            data["fresh_status"] = fresh_status
            data["errors"] = errors
            gateway._counts_complete = True
            gateway._progress("complete")
            continuation = _mapping(data.get("continuation"))
            data["news_requests"] = gateway.news_requests(deferred={
                "tickers": len(continuation.get("deferred_tickers") or ()),
                "bodies": len(continuation.get("deferred_body_ids") or ()),
            })
            if data["status"] != "succeeded":
                data["error_code"] = "ibkr_news_partial" if data["status"] == "partial" else "ibkr_news_request_failed"
            return data
    finally:
        if conn is not None:
            conn.close()
        gateway.close()


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    from .ibkr_diagnostics import NEWS_PROGRESS_PREFIX, sanitize_news_progress
    last_checkpoint = (None, 0.0)
    def checkpoint(value):
        nonlocal last_checkpoint
        safe = sanitize_news_progress(value, allowed_tickers=args.tickers)
        if safe is None:
            return
        now = time.monotonic()
        if safe["stage"] != last_checkpoint[0] or now - last_checkpoint[1] >= 1 or safe["stage"] == "complete":
            print(NEWS_PROGRESS_PREFIX + json.dumps(safe | {"requested_providers": safe.pop("providers", [])}, separators=(",", ":")), flush=True)
            last_checkpoint = (safe["stage"], now)
    try:
        with _suppress_provider_stderr_logging():
            _apply_provider_config()
            result = _run_worker(
                args.tickers,
                max_articles=args.max_articles,
                max_body_fetches=args.max_body_fetches,
                max_retry_body_fetches=args.max_retry_body_fetches,
                gateway_lock_held=args.gateway_lock_held,
                news_settings=args.news_settings_json,
                news_budget_seconds=args.news_budget_seconds,
                progress_cb=checkpoint if args.news_progress else None,
            )
        payload = sanitize_worker_result(result, allowed_tickers=args.tickers)
        code = 0
    except Exception as exc:  # noqa: BLE001 - stdout must remain sanitized.
        payload = sanitize_worker_error(exc)
        code = 1
    print(json.dumps(payload, sort_keys=True))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
