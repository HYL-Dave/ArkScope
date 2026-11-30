"""Real ib_insync request completion with an offline broker transport."""

import asyncio
from datetime import date
import os
from pathlib import Path
import socket
import subprocess
import sys

import pytest
from ib_insync import BarData, ContractDetails, Stock

from data_sources import ibkr_source


_SILENT_CASE_CHILD = "ARKSCOPE_OFFLINE_PRICE_REQUEST_CASE"
# Includes pytest startup under load; individual fake requests still use 10ms.
_SILENT_CASE_WALL_SECONDS = 10


def _run_silent_case_in_bounded_process(request):
    nodeid = request.node.nodeid
    if os.environ.get(_SILENT_CASE_CHILD) == nodeid:
        return False
    # Keep the real fixture and assertions in the child. A disabled library
    # timeout must fail the test without leaving blocked tasks or threads here.
    environment = {**os.environ, _SILENT_CASE_CHILD: nodeid}
    try:
        completed = subprocess.run(
            [sys.executable, "-m", "pytest", nodeid, "-q", "--tb=short"],
            cwd=Path(__file__).resolve().parents[1], env=environment,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            timeout=_SILENT_CASE_WALL_SECONDS,
        )
    except subprocess.TimeoutExpired:
        # subprocess.run kills and reaps the child before raising.
        pytest.fail(f"silent offline request exceeded {_SILENT_CASE_WALL_SECONDS}s outer wall-clock deadline: {nodeid}",
                    pytrace=False)
    if completed.returncode != 0:
        pytest.fail("isolated offline request assertions failed:\n" + completed.stdout, pytrace=False)
    return True


@pytest.fixture
def offline_source(monkeypatch):
    def denied(*args, **kwargs):
        raise AssertionError("price_diagnostics_test_must_not_use_network")

    monkeypatch.setattr(socket.socket, "connect", denied)
    monkeypatch.setattr(socket.socket, "connect_ex", denied)
    source = ibkr_source.IBKRDataSource(host="offline", client_id=777)
    source._ensure_event_loop()
    source._ib = ibkr_source.IB()
    source._ib.client._apiReady = True
    source._connected = True
    source.REQUEST_DELAY = 0
    calls = []
    ib = source._ib

    def details(req_id, contract):
        calls.append("qualification")
        ib.wrapper.contractDetails(
            req_id,
            ContractDetails(contract=Stock(contract.symbol, "SMART", "USD", conId=123)),
        )
        ib.wrapper.contractDetailsEnd(req_id)

    def history(req_id, contract, *args):
        calls.append("history")
        ib.wrapper.historicalData(
            req_id,
            BarData(date="20260903 13:30:00 UTC",
                    open=10, high=11, low=9, close=10.5, volume=100),
        )
        ib.wrapper.historicalDataEnd(req_id, "", "")

    monkeypatch.setattr(ib.client, "reqContractDetails", details)
    monkeypatch.setattr(ib.client, "reqHistoricalData", history)
    yield source, calls
    ib.client._apiReady = False
    source.disconnect()


def fetch(source, **kwargs):
    return source.fetch_historical_intraday(
        ["LIVE"], date(2026, 9, 3), date(2026, 9, 3), **kwargs
    )


@pytest.mark.parametrize("strict", [False, True])
def test_qualification_request_error_is_not_an_unknown_contract(
    offline_source, monkeypatch, strict,
):
    source, calls = offline_source
    source._ib.RaiseRequestErrors = strict

    def rejected(req_id, contract):
        calls.append("qualification")
        source._ib.wrapper.error(req_id, 321, "PRIVATE_PROVIDER_TEXT", "")

    monkeypatch.setattr(source._ib.client, "reqContractDetails", rejected)
    with pytest.raises(ibkr_source.IBKRPriceDataError) as caught:
        fetch(source)

    assert caught.value.error_code == "ibkr_contract_qualification_failed"
    assert isinstance(caught.value.__cause__, ibkr_source.RequestError)
    assert caught.value.__cause__.code == 321
    assert "PRIVATE_PROVIDER_TEXT" not in str(caught.value)
    assert calls == ["qualification"]
    assert source._ib.RaiseRequestErrors is strict


@pytest.mark.parametrize("outcome", ["unknown", "ambiguous", "error200"])
@pytest.mark.parametrize("strict", [False, True])
def test_genuine_unresolved_contract_remains_security_definition_unavailable(
    offline_source, monkeypatch, outcome, strict,
):
    source, calls = offline_source
    source._ib.RaiseRequestErrors = strict

    def unresolved(req_id, contract):
        calls.append("qualification")
        if outcome == "error200":
            source._ib.wrapper.error(req_id, 200, "No security definition", "")
            return
        if outcome == "ambiguous":
            for con_id in (123, 456):
                source._ib.wrapper.contractDetails(
                    req_id, ContractDetails(contract=Stock("LIVE", "SMART", "USD", conId=con_id)),
                )
        source._ib.wrapper.contractDetailsEnd(req_id)

    monkeypatch.setattr(source._ib.client, "reqContractDetails", unresolved)
    with pytest.raises(ibkr_source.IBKRSecurityDefinitionUnavailable):
        fetch(source)

    assert calls == ["qualification"]
    assert source._ib.RaiseRequestErrors is strict


@pytest.mark.parametrize("error_code", [162, 200, 321])
@pytest.mark.parametrize("strict", [False, True])
def test_history_request_errors_preserve_history_phase(
    offline_source, monkeypatch, error_code, strict,
):
    source, calls = offline_source
    source._ib.RaiseRequestErrors = strict

    def rejected(req_id, contract, *args):
        calls.append("history")
        source._ib.wrapper.error(req_id, error_code, "PRIVATE_PROVIDER_TEXT", "")

    monkeypatch.setattr(source._ib.client, "reqHistoricalData", rejected)
    with pytest.raises(ibkr_source.IBKRHistoricalDataRequestFailed) as caught:
        fetch(source)

    assert caught.value.__cause__.code == error_code
    assert calls == ["qualification", "history"]
    assert source._ib.RaiseRequestErrors is strict


@pytest.mark.parametrize("phase", ["qualification", "history"])
@pytest.mark.parametrize("exception", [TimeoutError, ConnectionError])
def test_transport_exceptions_keep_the_phase(offline_source, monkeypatch, phase, exception):
    source, calls = offline_source

    async def failed(*args, **kwargs):
        raise exception("PRIVATE_PROVIDER_TEXT")

    method = "qualifyContractsAsync" if phase == "qualification" else "reqHistoricalDataAsync"
    monkeypatch.setattr(source._ib, method, failed)
    with pytest.raises(ibkr_source.IBKRPriceDataError) as caught:
        fetch(source)

    expected = {
        "qualification": "ibkr_contract_qualification_failed",
        "history": "ibkr_historical_data_request_failed",
    }[phase]
    if exception is TimeoutError:
        expected = {"qualification": "ibkr_contract_qualification_timeout",
                    "history": "ibkr_historical_data_request_timeout"}[phase]
    assert caught.value.error_code == expected
    assert isinstance(caught.value.__cause__, exception)
    assert source._ib.RaiseRequestErrors is False


@pytest.mark.parametrize("strict", [False, True])
def test_success_restores_setting_and_does_not_change_another_connection(offline_source, strict):
    source, calls = offline_source
    source._ib.RaiseRequestErrors = strict
    other = ibkr_source.IB()
    states = []

    def runner(kind, context, operation, args, kwargs):
        states.append((source._ib.RaiseRequestErrors, other.RaiseRequestErrors))
        return operation(*args, **kwargs)

    result = fetch(source, request_runner=runner)

    assert [bar.close for bar in result["LIVE"]] == [10.5]
    assert calls == ["qualification", "history"]
    assert states == [(strict, False), (strict, False)]
    assert source._ib.RaiseRequestErrors is strict
    assert other.RaiseRequestErrors is False


def test_successful_empty_history_is_not_a_request_failure(offline_source, monkeypatch):
    source, calls = offline_source
    monkeypatch.setattr(
        source._ib.client, "reqHistoricalData",
        lambda req_id, *args: source._ib.wrapper.historicalDataEnd(req_id, "", ""),
    )

    assert fetch(source) == {"LIVE": []}
    assert source._ib.RaiseRequestErrors is False


def test_cancellation_restores_request_error_setting(offline_source, monkeypatch):
    source, calls = offline_source

    async def cancelled(*args, **kwargs):
        raise asyncio.CancelledError()

    monkeypatch.setattr(source._ib, "qualifyContractsAsync", cancelled)
    with pytest.raises(asyncio.CancelledError):
        fetch(source)

    assert source._ib.RaiseRequestErrors is False


@pytest.mark.parametrize("phase", ["qualification", "history"])
@pytest.mark.parametrize("prepared", [False, True])
def test_timeout_retries_are_finite_and_cancel_actual_request(offline_source, monkeypatch, phase, prepared, request):
    if _run_silent_case_in_bounded_process(request):
        return
    source, calls = offline_source
    source.request_timeout = 0.01
    original_timeout = source._ib.RequestTimeout
    cancelled = []

    def silent(req_id, *args):
        calls.append(phase)

    method = "reqContractDetails" if phase == "qualification" else "reqHistoricalData"
    monkeypatch.setattr(source._ib.client, method, silent)
    monkeypatch.setattr(source._ib.client, "cancelHistoricalData", cancelled.append)
    options = {}
    if prepared:
        monkeypatch.setattr(source._ib, "isConnected", lambda: True)
        options["request_runner"] = lambda kind, context, operation, args, kwargs: operation(*args, **kwargs)
    with pytest.raises(ibkr_source.IBKRPriceDataError, match="_timeout$"):
        fetch(source, **options)
    assert calls.count(phase) == (1 if prepared else 2)
    assert len(cancelled) == (len(calls)-1 if phase == "history" else 0)
    assert source._ib.RequestTimeout == original_timeout
    assert source._ib.RaiseRequestErrors is False
    assert source._ib.wrapper._futures == {}
    assert source._ib.wrapper._results == {}


def test_single_request_timeout_preserves_other_ticker_and_honest_partial(offline_source, monkeypatch, tmp_path, request):
    if _run_silent_case_in_bounded_process(request):
        return
    import sqlite3
    from datetime import datetime, timezone
    from src import market_data_direct as writer, prices_runtime

    source, calls = offline_source
    source.request_timeout = 0.01
    monkeypatch.setattr(source, "connect", lambda: True)
    normal = source._ib.client.reqHistoricalData

    def one_silent(req_id, contract, *args):
        if contract.symbol == "STUCK":
            calls.append("history_timeout")
        else:
            normal(req_id, contract, *args)

    monkeypatch.setattr(source._ib.client, "reqHistoricalData", one_silent)
    monkeypatch.setattr(source._ib.client, "cancelHistoricalData", lambda req_id: None)
    monkeypatch.setenv("ARKSCOPE_LOCK_DIR", str(tmp_path / "locks"))
    db = tmp_path / "market.db"
    result = writer.backfill_prices_direct(
        tickers_arg="STUCK,LIVE", lookback_days=1, provider="ibkr", db_path=str(db),
        ibkr_src=source, allow_provider_fallback=False,
        now_et=datetime(2026, 9, 4, 14, tzinfo=timezone.utc),
    )
    assert result["status"] == "partial"
    assert result["errors"] == {"STUCK":"ibkr_historical_data_request_timeout"}
    assert result["succeeded_ticker_count"] == 1
    assert result["tickers_scanned"] == 2 and result["rows_added"] == 1
    assert calls.count("history_timeout") == 2
    payload = prices_runtime.sanitize_result(result)
    assert payload["status"] == "partial"
    assert payload["request_timeouts"] == {"STUCK": "ibkr_historical_data_request_timeout"}
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT ticker FROM prices").fetchall() == [("LIVE",)]
        assert conn.execute("SELECT status,error FROM provider_sync_runs").fetchone() == ("failed", "price_collection_partial")


@pytest.mark.parametrize("method,args", [
    ("fetch_prices", (["TEST"], date(2026, 9, 3), date(2026, 9, 3))),
    ("fetch_intraday_prices", ("TEST", date(2026, 9, 3))),
    ("fetch_historical_volatility", ("TEST", date(2026, 9, 3), date(2026, 9, 3))),
    ("fetch_short_borrow_rate", ("TEST", date(2026, 9, 3), date(2026, 9, 3))),
    ("fetch_adjusted_prices", (["TEST"], date(2026, 9, 3), date(2026, 9, 3))),
    ("fetch_option_historical_prices", ("TEST", "20261016", 100, "C", date(2026, 9, 3), date(2026, 9, 3))),
])
def test_other_historical_paths_cancel_before_returning_timeout(offline_source, monkeypatch, method, args, request):
    if _run_silent_case_in_bounded_process(request):
        return
    source, _ = offline_source
    source.request_timeout = source._ib.RequestTimeout = 0.02
    sent, cancelled = [], []
    send = lambda req_id, *values: sent.append(req_id)
    monkeypatch.setattr(source._ib.client, "reqHistoricalData", send)
    monkeypatch.setattr(source._ib.client, "cancelHistoricalData", cancelled.append)

    assert getattr(source, method)(*args) == []
    assert len(sent) == 1
    assert cancelled == sent
    assert source._ib.wrapper._futures == {}
    assert source._ib.wrapper._results == {}
    assert source._ib.client.reqHistoricalData is send
    assert source._ib.RequestTimeout == 0.02
    assert source._ib.RaiseRequestErrors is False
