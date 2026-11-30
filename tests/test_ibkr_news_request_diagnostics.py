"""Real ib_insync completion/error paths with an offline broker transport."""

from contextlib import closing, nullcontext
from datetime import datetime, timedelta, timezone
import socket
import sqlite3
import time

import pytest

from data_sources import ibkr_source
from src.news_normalized.ibkr_runtime import IBKRNewsCoverageIncomplete, IBKRRuntimeGateway


@pytest.fixture
def source(monkeypatch):
    def denied(*args, **kwargs):
        raise AssertionError("news_diagnostics_test_must_not_use_network")

    monkeypatch.setattr(socket.socket, "connect", denied)
    obj = ibkr_source.IBKRDataSource(host="offline", client_id=778)
    obj._ensure_event_loop()
    obj._ib = ibkr_source.IB()
    obj._ib.client._apiReady = True
    obj._connected = True
    obj.REQUEST_DELAY = 0
    yield obj
    obj._ib.client._apiReady = False
    obj.disconnect()


def fetch(source):
    return source._fetch_news_page(123, "FLY", datetime(2026, 9, 26), datetime(2026, 9, 27), "AAPL")


@pytest.mark.parametrize("strict", [False, True])
@pytest.mark.parametrize("message,expected", [
    ("Error validating request: Not subscribed for 'FLY' provider", "ibkr_news_subscription_denied"),
    ("PRIVATE_PROVIDER_TEXT", "ibkr_news_request_failed"),
])
def test_request_denial_is_typed_and_restores_callback_and_error_policy(source, monkeypatch, strict, message, expected):
    ib = source._ib
    ib.RaiseRequestErrors = strict

    def rejected(req_id, *args):
        ib.wrapper.error(req_id, 321, message, "")

    monkeypatch.setattr(ib.client, "reqHistoricalNews", rejected)
    callback = ib.wrapper.historicalNewsEnd
    page = fetch(source)
    assert page.error_code == expected
    assert page.has_more is None
    assert page.articles == ()
    assert ib.RaiseRequestErrors is strict
    assert ib.client.reqHistoricalNews is rejected
    assert ib.wrapper.historicalNewsEnd == callback
    assert "PRIVATE_PROVIDER_TEXT" not in str(page)


def test_late_unrelated_end_does_not_complete_current_request(source, monkeypatch):
    ib = source._ib

    def response(req_id, *args):
        ib.wrapper.historicalNewsEnd(req_id, True)
        ib.wrapper.historicalNewsEnd(req_id + 999, False)

    monkeypatch.setattr(ib.client, "reqHistoricalNews", response)
    page = fetch(source)
    assert page.has_more is True
    assert page.error_code is None


def test_successful_empty_response_is_not_denied(source, monkeypatch):
    ib = source._ib
    monkeypatch.setattr(ib.client, "reqHistoricalNews", lambda req_id, *args: ib.wrapper.historicalNewsEnd(req_id, False))
    page = fetch(source)
    assert page.has_more is False and page.articles == ()
    assert page.error_code is None


@pytest.mark.parametrize("wire_time", [
    "2026-10-02 14:23:00.0",
    "20261002 14:23:00 UTC",
    "20261002 10:23:00 US/Eastern",
])
def test_live_wire_time_is_utc_and_verifies_coverage(source, monkeypatch, wire_time):
    def response(req_id, *args):
        source._ib.client.decoder.interpret([
            "86", str(req_id), wire_time, "FLY", "FLY$valid", "Synthetic",
        ])
        source._ib.wrapper.historicalNewsEnd(req_id, False)

    monkeypatch.setattr(source._ib.client, "reqHistoricalNews", response)
    page = source._fetch_news_page(
        123, "FLY", datetime(2026, 10, 2, tzinfo=timezone.utc),
        datetime(2026, 10, 3, tzinfo=timezone.utc), "AAPL",
    )

    assert page.error_code is None and page.has_more is False
    assert page.request_evidence["range_unverified"] is False
    assert page.request_evidence["observed_min"] == "2026-10-02T14:23:00+00:00"
    assert page.request_evidence["observed_max"] == "2026-10-02T14:23:00+00:00"
    assert page.articles[0].published_date.utcoffset() == timedelta(0)
    assert page.articles[0].published_date.isoformat() == "2026-10-02T14:23:00+00:00"


def _run_timestamp_worker(source, monkeypatch, tmp_path, *, bad_time=None):
    from data_sources.ibkr_news_requests import IBKRNewsRequestSession
    from src.market_data_admin import _NEWS_SCHEMA
    from src.market_data_direct import _ensure_provider_sync_tables
    from src.news_normalized.ibkr_cli import _run_worker
    from src.news_normalized.models import ArticleCandidate
    from src.news_normalized.store import NormalizedNewsStore

    published_at = (datetime.now(timezone.utc) - timedelta(minutes=15)).replace(microsecond=0)
    previous_at = published_at - timedelta(hours=1)
    previous_cursor = previous_at.strftime("%Y-%m-%dT%H:%M:%SZ")
    expected_cursor = published_at.strftime("%Y-%m-%dT%H:%M:%SZ")
    db = tmp_path / "market.db"
    with closing(sqlite3.connect(db)) as conn:
        conn.executescript(_NEWS_SCHEMA)
        store = NormalizedNewsStore(conn)
        store.upsert(ArticleCandidate(
            source="ibkr", provider_article_id="FLY$old", publisher="FLY",
            title="Previously stored synthetic headline", published_at=previous_cursor,
            related_tickers=("AAPL",),
        ))
        _ensure_provider_sync_tables(conn)
        conn.execute(
            "INSERT INTO provider_sync_meta "
            "(provider,ticker,interval,last_bar_datetime,last_success,updated_at) "
            "VALUES ('ibkr','AAPL','news',?,'2000-01-01T00:00:00Z','2000-01-01T00:00:00Z')",
            (previous_cursor,),
        )
        conn.commit()

    async def qualify(session, contract):
        contract.conId = 123
        return [contract]

    def response(req_id, *args):
        # Exercise the installed SDK's wire decoder, not a pre-parsed page fake.
        source._ib.client.decoder.interpret([
            "86", str(req_id), published_at.strftime("%Y-%m-%d %H:%M:%S.0"),
            "FLY", "FLY$new", "New synthetic headline",
        ])
        if bad_time:
            raw = "invalid-time" if bad_time == "malformed" else (
                published_at + timedelta(days=1) if bad_time == "future"
                else previous_at - timedelta(seconds=1)
            ).strftime("%Y-%m-%d %H:%M:%S.0")
            source._ib.client.decoder.interpret([
                "86", str(req_id), raw, "FLY", "FLY$bad", "Unverified synthetic headline",
            ])
        source._ib.wrapper.historicalNewsEnd(req_id, False)

    monkeypatch.setattr(IBKRNewsRequestSession, "qualify", qualify)
    monkeypatch.setattr(source, "get_news_providers_strict", lambda: [{"code": "FLY"}])
    monkeypatch.setattr(source._ib.client, "reqHistoricalNews", response)
    monkeypatch.setattr(source._ib.client, "reqNewsArticle", lambda req_id, *args: source._ib.wrapper.newsArticle(req_id, 0, "Synthetic body"))
    monkeypatch.setattr("data_sources.ibkr_source.IBKRDataSource", lambda **_: source)
    monkeypatch.setattr("src.market_data_admin.resolve_market_db_path", lambda: db)
    monkeypatch.setattr("src.market_data_direct.market_write_lock", lambda: nullcontext())
    result = _run_worker(
        ["AAPL"], max_articles=10, max_body_fetches=10, max_retry_body_fetches=0,
        gateway_lock_held=True, news_settings={"provider_codes": ["FLY"], "request_retry_count": 0},
    )
    return db, result, previous_cursor, expected_cursor


def test_live_naive_timestamp_advances_worker_cursor_and_last_success(source, monkeypatch, tmp_path):
    db, result, previous_cursor, expected_cursor = _run_timestamp_worker(source, monkeypatch, tmp_path)
    assert result["status"] == "succeeded", result.get("errors")
    assert result["news_requests"]["coverage"] == "verified"
    assert result["news_requests"]["tickers"][0]["coverage"] == "verified"
    with closing(sqlite3.connect(db)) as conn:
        cursor, last_success, error = conn.execute(
            "SELECT last_bar_datetime,last_success,last_error FROM provider_sync_meta",
        ).fetchone()
        assert cursor == expected_cursor and cursor != previous_cursor
        assert last_success is not None and last_success != "2000-01-01T00:00:00Z"
        assert error is None
        assert conn.execute("SELECT status,error FROM provider_sync_runs").fetchall() == [("succeeded", None)]
        stamps = dict(conn.execute("SELECT provider_article_id,published_at FROM news_articles"))
        assert stamps["FLY$old"] == previous_cursor
        assert stamps["FLY$new"] == expected_cursor
        assert datetime.fromisoformat(stamps["FLY$new"].replace("Z", "+00:00")) > datetime.fromisoformat(stamps["FLY$old"].replace("Z", "+00:00"))


@pytest.mark.parametrize("bad_time", ["malformed", "future"])
def test_invalid_wire_time_keeps_partial_rows_without_advancing_worker_cursor(source, monkeypatch, tmp_path, bad_time):
    db, result, previous_cursor, expected_cursor = _run_timestamp_worker(source, monkeypatch, tmp_path, bad_time=bad_time)
    assert result["status"] == "partial", result.get("errors")
    assert result["news_requests"]["tickers"][0]["coverage"] == "unverified"
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute(
            "SELECT last_bar_datetime,last_success,last_error FROM provider_sync_meta",
        ).fetchall() == [(previous_cursor, "2000-01-01T00:00:00Z", "ibkr_news_range_unverified")]
        assert conn.execute("SELECT status,error FROM provider_sync_runs").fetchall() == [("failed", "ibkr_news_partial")]
        assert conn.execute(
            "SELECT published_at FROM news_articles WHERE provider_article_id='FLY$new'",
        ).fetchone() == (expected_cursor,)
    ticker = result["news_requests"]["tickers"][0]
    assert ticker["malformed_count"] == (1 if bad_time == "malformed" else 0)
    assert ticker["out_of_window_count"] == (0 if bad_time == "malformed" else 1)


def test_old_wire_tail_is_not_written_and_does_not_block_completed_worker(source, monkeypatch, tmp_path):
    db, result, previous_cursor, expected_cursor = _run_timestamp_worker(source, monkeypatch, tmp_path, bad_time="before_cursor")
    assert result["status"] == "succeeded", result.get("errors")
    with closing(sqlite3.connect(db)) as conn:
        cursor, success, error = conn.execute("SELECT last_bar_datetime,last_success,last_error FROM provider_sync_meta").fetchone()
        assert cursor == expected_cursor and cursor != previous_cursor
        assert success != "2000-01-01T00:00:00Z" and error is None
        assert conn.execute("SELECT 1 FROM news_articles WHERE provider_article_id='FLY$bad'").fetchone() is None


@pytest.mark.parametrize("bad_time", ["invalid-time", "20260926 13:00:00 NOT_A_ZONE", "999999999999999999999999999999999"])
def test_malformed_wire_timestamp_is_not_dropped_before_coverage_validation(source, monkeypatch, bad_time):
    def response(req_id, *args):
        source._ib.client.decoder.interpret(["86", str(req_id), bad_time, "FLY", "FLY$bad", "Synthetic"])
        source._ib.client.decoder.interpret(["86", str(req_id), "20260926 13:00:00 UTC", "FLY", "FLY$valid", "Synthetic"])
        source._ib.wrapper.historicalNewsEnd(req_id, False)
    monkeypatch.setattr(source._ib.client, "reqHistoricalNews", response)
    page = fetch(source)
    assert len(page.articles) == 1
    assert page.request_evidence["malformed_count"] == 1
    assert page.error_code == "ibkr_news_range_unverified"


def test_optional_qualification_cannot_consume_later_ticker_reserve(source, monkeypatch):
    from data_sources.ibkr_news_requests import IBKRNewsRequestSession, IBKRNewsRequestError
    from src.news_normalized.ibkr_runtime import IBKRNewsBudget
    from src.news_normalized.ibkr_settings import IBKRNewsSettings
    clock, calls = [0.0], []
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    async def qualify(session, contract):
        needed = 90 if not calls else 0
        calls.append(contract.symbol)
        remaining = session.deadline - clock[0]
        clock[0] += min(needed, remaining)
        if needed >= remaining:
            raise IBKRNewsRequestError("ibkr_news_job_timeout")
        contract.conId = 123
        return [contract]
    monkeypatch.setattr(IBKRNewsRequestSession, "qualify", qualify)
    monkeypatch.setattr(source, "get_news_providers_strict", lambda: [{"code": "FLY"}])
    monkeypatch.setattr(source._ib.client, "reqHistoricalNews", lambda req_id, *args: source._ib.wrapper.historicalNewsEnd(req_id, False))
    limits = IBKRNewsBudget(100)
    limits.clock = lambda: clock[0]
    limits.set_remaining_tickers(1)
    gateway = IBKRRuntimeGateway(source, settings=IBKRNewsSettings(request_retry_count=0), budget=limits)
    gateway.discover_news_provider_codes()
    start, end = datetime(2026, 9, 26), datetime(2026, 9, 27)
    optional = gateway._page("AAPL", ("FLY",), start, end, optional=True)
    assert optional.error_code == "ibkr_news_budget_deferred"
    assert limits.remaining_seconds() >= 35.5
    assert source._news_requests.deadline == 95
    primary = gateway._page("MSFT", ("FLY",), start, end)
    assert primary.has_more is False and primary.error_code is None


def test_primary_retry_qualification_cannot_consume_later_ticker_reserve(source, monkeypatch):
    from data_sources.ibkr_news_requests import IBKRNewsRequestError, IBKRNewsRequestSession
    from src.news_normalized.ibkr_runtime import IBKRNewsBudget
    from src.news_normalized.ibkr_settings import IBKRNewsSettings
    clock, calls = [0.0], []
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    async def qualify(session, contract):
        calls.append(contract.symbol)
        if len(calls) == 1:
            raise IBKRNewsRequestError("ibkr_news_transport_failed")
        needed = 90 if len(calls) == 2 else 0
        remaining = session.deadline - clock[0]
        clock[0] += min(needed, remaining)
        if needed >= remaining:
            raise IBKRNewsRequestError("ibkr_news_job_timeout")
        contract.conId = 123
        return [contract]
    monkeypatch.setattr(IBKRNewsRequestSession, "qualify", qualify)
    monkeypatch.setattr(source, "get_news_providers_strict", lambda: [{"code": "FLY"}])
    monkeypatch.setattr(source._ib.client, "reqHistoricalNews", lambda req_id, *args: source._ib.wrapper.historicalNewsEnd(req_id, False))
    limits = IBKRNewsBudget(100)
    limits.clock = lambda: clock[0]
    limits.set_remaining_tickers(1)
    gateway = IBKRRuntimeGateway(source, settings=IBKRNewsSettings(retry_delay_seconds=0), budget=limits)
    gateway.discover_news_provider_codes()
    start, end = datetime(2026, 9, 26), datetime(2026, 9, 27)
    retried = gateway._page("AAPL", ("FLY",), start, end)
    assert retried.error_code == "ibkr_news_budget_deferred"
    assert limits.remaining_seconds() >= 35.5
    assert source._news_requests.deadline == 95
    primary = gateway._page("MSFT", ("FLY",), start, end)
    assert primary.has_more is False and primary.error_code is None


def test_empty_discovery_worker_never_advances_cursor_or_last_success(tmp_path, monkeypatch):
    import sqlite3
    from contextlib import nullcontext
    from src.news_normalized.ibkr_cli import _run_worker
    class Source:
        def get_news_providers_strict(self):
            return []
        def disconnect(self):
            pass
    db = tmp_path / "market.db"
    monkeypatch.setattr("data_sources.ibkr_source.IBKRDataSource", lambda **_: Source())
    monkeypatch.setattr("src.market_data_admin.resolve_market_db_path", lambda: db)
    monkeypatch.setattr("src.market_data_direct.market_write_lock", lambda: nullcontext())
    result = _run_worker(["AAPL"], max_articles=10, max_body_fetches=10, max_retry_body_fetches=25,
                         gateway_lock_held=True, news_settings={"provider_codes": ["FLY"]})
    assert result["status"] == "failed"
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT last_bar_datetime,last_success FROM provider_sync_meta").fetchall() == [(None, None)]
        assert conn.execute("SELECT status FROM provider_sync_runs").fetchall() == [("failed",)]


def test_timeout_preserves_partial_headlines_and_late_end_cannot_claim_completion(source, monkeypatch):
    ib = source._ib
    calls = []

    def partial(req_id, *args):
        calls.append(req_id)
        ib.wrapper.historicalNews(req_id, "20260926 13:00:00", "FLY", "FLY$one", "Stored partial headline")
        ib.wrapper.historicalNewsEnd(req_id + 999, False)

    monkeypatch.setattr(ib.client, "reqHistoricalNews", partial)
    source.configure_news_requests(deadline=time.monotonic() + 2, headline_timeout_seconds=.02, body_timeout_seconds=1, request_spacing_seconds=0)
    page = fetch(source)
    assert page.error_code == "ibkr_news_request_timeout"
    assert page.has_more is None
    assert [article.title for article in page.articles] == ["Stored partial headline"]
    assert len(calls) == 1


@pytest.mark.parametrize("code", ["ibkr_news_request_timeout", "ibkr_news_subscription_denied", "ibkr_news_request_failed"])
def test_runtime_emits_partial_articles_before_request_outcome(code):
    from tests.test_normalized_ibkr_worker import _runtime_news_article
    page = ibkr_source.IBKRNewsPage(
        articles=(_runtime_news_article("saved", datetime(2026, 9, 26)),), has_more=None, error_code=code,
    )

    class Source:
        def fetch_news_page_strict(self, *args, **kwargs):
            return page

    iterator = iter(IBKRRuntimeGateway(Source()).fetch_headlines("AAPL", "2026-09-01T00:00:00Z"))
    assert next(iterator).article_id == "DJ-N$saved"
    with pytest.raises(IBKRNewsCoverageIncomplete, match=code):
        next(iterator)
