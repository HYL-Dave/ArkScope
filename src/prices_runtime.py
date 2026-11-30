from __future__ import annotations

import argparse
from datetime import date
import json
import re
from typing import Any

from src.price_defaults import DEFAULT_PRICE_LOOKBACK_DAYS


MAX_ERROR_LEN = 240
_PRICE_RESULT_STATUSES = frozenset({"succeeded", "partial", "failed"})
_PRICE_COUNT_FIELDS = (
    "tickers_scanned",
    "succeeded_ticker_count",
    "gaps_found",
    "rows_added",
    "unresolved_after_fetch_count",
)
_SAFE_TICKER = re.compile(r"^[A-Z0-9][A-Z0-9 ._-]{0,11}$")
_PRICE_REQUEST_TIMEOUT_CODES = frozenset({"ibkr_contract_qualification_timeout", "ibkr_historical_data_request_timeout"})
_SAFE_ERROR_CODES = frozenset({"ibkr_gateway_unavailable", "price_repair_not_prepared", "price_repair_integrity",
                               "price_collection_timeout", "price_worker_protocol_invalid",
                               "price_repair_plan_changed", "price_repair_scope_changed", "price_repair_clock_changed",
                               "price_repair_unplanned_request", "price_repair_unmetered_response", "price_repair_budget_exhausted",
                               "price_coverage_unavailable"})


def _provider_arg(value: str) -> str:
    if value == "ibkr":
        return value
    if value in {"massive", "polygon"}:
        return "polygon"
    raise argparse.ArgumentTypeError("provider must be ibkr or massive")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="ArkScope direct-local prices worker")
    parser.add_argument("--tickers", required=True)
    parser.add_argument("--lookback-days", type=int, default=DEFAULT_PRICE_LOOKBACK_DAYS)
    parser.add_argument(
        "--provider",
        type=_provider_arg,
        default="ibkr",
        metavar="{ibkr,massive}",
    )
    parser.add_argument("--gateway-lock-held", action="store_true")
    parser.add_argument("--no-provider-fallback", action="store_true")
    parser.add_argument("--as-of-date", type=date.fromisoformat)
    parser.add_argument("--repair-id")
    return parser.parse_args(argv)


def _apply_provider_config() -> None:
    from src.data_provider_config import DataProviderConfigStore, apply_env

    apply_env(DataProviderConfigStore())


def _is_retryable_error(message: str) -> bool:
    return "market_data.db write lock busy" in message


def _nonnegative_int(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"invalid {field}")
    return value


def _ticker_ids(value: Any, field: str) -> list[str]:
    if not isinstance(value, (list, tuple, set)):
        raise ValueError(f"invalid {field}")
    if any(not isinstance(item, str) for item in value):
        raise ValueError(f"invalid {field}")
    result = sorted({item.strip().upper() for item in value})
    if any(not _SAFE_TICKER.fullmatch(item) for item in result):
        raise ValueError(f"invalid {field}")
    return result


def sanitize_repair_execution(execution: Any) -> dict[str, Any]:
    fields = {"plan_sha256", "request_budget", "requests_total", "requests_this_execution", "retry", "fallback"}
    if not isinstance(execution, dict) or set(execution) != fields:
        raise ValueError("invalid repair_execution")
    if not isinstance(execution["plan_sha256"], str) or re.fullmatch(r"[a-f0-9]{64}", execution["plan_sha256"]) is None:
        raise ValueError("invalid repair_execution")
    budget = execution["request_budget"]
    if not isinstance(budget, dict) or set(budget) != {"qualification", "history", "total"}:
        raise ValueError("invalid repair_execution")
    for key, value in budget.items():
        _nonnegative_int(value, key)
    total = _nonnegative_int(execution["requests_total"], "requests_total")
    current = _nonnegative_int(execution["requests_this_execution"], "requests_this_execution")
    if (not current <= total <= budget["total"] or budget["total"] != budget["qualification"] + budget["history"]
            or execution["retry"] is not False or execution["fallback"] is not False):
        raise ValueError("invalid repair_execution")
    return {**execution, "request_budget": dict(budget)}


def sanitize_result(result: dict[str, Any]) -> dict[str, Any]:
    status = result.get("status")
    if status not in _PRICE_RESULT_STATUSES:
        raise ValueError("invalid price collection status")
    provider = result.get("provider")
    if provider not in {"ibkr", "polygon"}:
        raise ValueError("invalid provider")
    counts = {
        field: _nonnegative_int(result.get(field), field)
        for field in _PRICE_COUNT_FIELDS
    }
    errors = result.get("errors")
    if not isinstance(errors, dict):
        raise ValueError("invalid errors")
    error_tickers = _ticker_ids(list(errors), "error_tickers")
    unresolved = _ticker_ids(
        result.get("unresolved_after_fetch_tickers"),
        "unresolved_after_fetch_tickers",
    )
    error_count = len(error_tickers)
    if counts["unresolved_after_fetch_count"] != len(unresolved):
        raise ValueError("invalid unresolved_after_fetch_count")
    if not set(unresolved).issubset(error_tickers):
        raise ValueError("unresolved tickers must be issue tickers")
    scanned = counts["tickers_scanned"]
    if counts["succeeded_ticker_count"] != scanned - error_count:
        raise ValueError("invalid succeeded_ticker_count")
    expected = (
        "succeeded" if error_count == 0
        else "failed" if scanned > 0 and error_count == scanned
        else "partial"
    )
    if scanned <= 0 or status != expected:
        raise ValueError("status does not match price collection facts")
    payload = {
        "status": status,
        "provider": provider,
        **counts,
        "error_count": error_count,
        "error_tickers": error_tickers[:25],
        "unresolved_after_fetch_tickers": unresolved[:25],
    }
    timeouts = {ticker.strip().upper(): code for ticker, code in errors.items()
                if isinstance(code, str) and code in _PRICE_REQUEST_TIMEOUT_CODES}
    timeouts = {ticker: timeouts[ticker] for ticker in error_tickers[:25] if ticker in timeouts}
    if timeouts:
        payload["request_timeouts"] = timeouts
    if "repair_execution" in result:
        payload["repair_execution"] = sanitize_repair_execution(result["repair_execution"])
    return payload


def sanitize_error(exc: BaseException) -> dict[str, Any]:
    raw = str(exc)
    retryable = _is_retryable_error(raw)
    payload = {
        "status": "failed",
        "error_class": exc.__class__.__name__,
        "error": raw[:MAX_ERROR_LEN] if retryable else "",
        "retryable": retryable,
    }
    error_code = getattr(exc, "error_code", None)
    if error_code in _SAFE_ERROR_CODES:
        payload["error_code"] = error_code
    return payload


def _run_worker(
    *,
    tickers: str,
    lookback_days: int,
    provider: str,
    gateway_lock_held: bool,
    no_provider_fallback: bool = False,
    as_of_date: date | None = None,
    repair_id: str | None = None,
) -> dict[str, Any]:
    from src.price_progress import PriceProgress

    progress = PriceProgress(len([item for item in tickers.split(",") if item.strip()]))
    progress.stage("starting")
    if repair_id is not None:
        from src.price_repair_execution import prepared_repair_request, execute_price_repair
        from src.universe_scope import resolve_active_universe
        plan, directory = prepared_repair_request(
            repair_id=repair_id, tickers=tickers, lookback_days=lookback_days, provider=provider,
            no_provider_fallback=no_provider_fallback, as_of_date=as_of_date)
        return execute_price_repair(plan, directory, active_scope=resolve_active_universe,
                                    acquire_gateway_lock=not gateway_lock_held,
                                    diagnostic_cb=progress.stage, progress_cb=progress.completed)
    from src.market_data_direct import backfill_prices_direct

    options = {}
    if no_provider_fallback:
        options["allow_provider_fallback"] = False
    if as_of_date is not None:
        options["today"] = as_of_date
    return backfill_prices_direct(
        tickers_arg=tickers,
        lookback_days=lookback_days,
        provider=provider,
        acquire_gateway_lock=not gateway_lock_held,
        diagnostic_cb=progress.stage,
        progress_cb=progress.completed,
        **options,
    )


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        if args.repair_id is not None:
            from src.price_repair_execution import prepared_repair_request
            prepared_repair_request(repair_id=args.repair_id, tickers=args.tickers, lookback_days=args.lookback_days,
                                    provider=args.provider, no_provider_fallback=args.no_provider_fallback, as_of_date=args.as_of_date)
        _apply_provider_config()
        options = {}
        if args.no_provider_fallback:
            options["no_provider_fallback"] = True
        if args.as_of_date is not None:
            options["as_of_date"] = args.as_of_date
        if args.repair_id is not None:
            options["repair_id"] = args.repair_id
        result = _run_worker(
            tickers=args.tickers,
            lookback_days=args.lookback_days,
            provider=args.provider,
            gateway_lock_held=args.gateway_lock_held,
            **options,
        )
        payload = sanitize_result(result)
        code = 1 if payload["status"] == "failed" else 0
    except Exception as exc:  # noqa: BLE001 - worker boundary sanitizes every failure
        payload = sanitize_error(exc)
        code = 1
    print(json.dumps(payload, sort_keys=True))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
