"""Pinned SDK integration without a broker connection."""

import asyncio
import socket
import threading
import time
from datetime import datetime, timezone

import pytest
from ib_insync import IB


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(socket.socket, "connect", lambda *_: pytest.fail("live Gateway forbidden"))


def controller(ib, *, seconds=5):
    from data_sources.ibkr_news_requests import IBKRNewsRequestSession

    ib.client._apiReady = True  # Only the transport's readiness; no socket.
    return IBKRNewsRequestSession(ib, deadline=time.monotonic() + seconds, request_spacing_seconds=0)


async def fetch(session, *, timeout=.05):
    return await session.historical_news(con_id=123, provider_codes=("FLY",), start="20260926 00:00:00", end="20260927 00:00:00", total_results=300, timeout_seconds=timeout)


def test_headline_arriving_after_six_seconds_is_accepted():
    results = []

    def run():
        async def scenario():
            ib = IB()
            ib.RequestTimeout = .001  # Must not silently cap our explicit wait.
            original = ib.wrapper.historicalNews
            session = controller(ib, seconds=12)
            def send(req_id, *_):
                def response():
                    ib.wrapper.historicalNews(req_id, "20260926 13:00:00 UTC", "FLY", "FLY$one", "Synthetic headline")
                    ib.wrapper.historicalNewsEnd(req_id, False)
                asyncio.get_running_loop().call_later(6, response)
            ib.client.reqHistoricalNews = send
            try:
                page = await fetch(session, timeout=30)
                assert len(page.rows) == 1 and page.error_code is None
                assert page.has_more is False
                assert ib.RequestTimeout == .001
            finally:
                session.close()
            assert ib.wrapper.historicalNews == original
        try:
            asyncio.run(scenario())
        except BaseException as exc:
            results.append(exc)

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(15)
    assert not worker.is_alive(), "request timeout mutation must fail instead of hanging"
    assert results == []


def test_partial_timeout_fresh_ids_and_late_frames_do_not_recreate_state():
    async def scenario():
        ib = IB()
        session = controller(ib)
        ids = []
        def partial(req_id, *_):
            ids.append(req_id)
            ib.wrapper.historicalNews(req_id, "20260926 13:00:00 UTC", "FLY", "FLY$partial", "Synthetic partial")
        ib.client.reqHistoricalNews = partial
        first = await fetch(session)
        assert len(first.rows) == 1
        assert first.error_code == "ibkr_news_request_timeout" and first.has_more is None
        retired = ids[0]
        for mapping in (ib.wrapper._futures, ib.wrapper._results, ib.wrapper._reqId2Contract):
            assert retired not in mapping
        ib.wrapper.historicalNews(retired, "20260926 13:00:00 UTC", "FLY", "FLY$late", "Synthetic late")
        ib.wrapper.historicalNewsEnd(retired, False)
        ib.wrapper.error(retired, 321, "Synthetic private text", "")
        assert retired not in ib.wrapper._results
        def empty(req_id, *_):
            ids.append(req_id)
            ib.wrapper.historicalNewsEnd(req_id, False)
        ib.client.reqHistoricalNews = empty
        second = await fetch(session)
        assert second.error_code is None and second.rows == () and second.has_more is False
        assert ids[0] != ids[1]
        session.close()
    asyncio.run(asyncio.wait_for(scenario(), timeout=2))


@pytest.mark.parametrize("timestamp,expected_rows,error,before_cursor,outside", [
    ("20260924 13:00:00 UTC", 1, None, 1, 0),
    ("20260928 13:00:00 UTC", 0, "ibkr_news_range_unverified", 0, 1),
])
def test_old_tail_survives_coverage_check_but_future_row_is_rejected(
    timestamp, expected_rows, error, before_cursor, outside,
):
    from data_sources.ibkr_source import IBKRDataSource
    source = IBKRDataSource()
    source.configure_news_requests(deadline=time.monotonic() + 10, headline_timeout_seconds=1, body_timeout_seconds=1, request_spacing_seconds=.5)
    source._ib = IB()
    source._ib.client._apiReady = True
    def send(req_id, *_):
        source._ib.wrapper.historicalNews(req_id, timestamp, "FLY", "FLY$one", "Synthetic outside")
        source._ib.wrapper.historicalNewsEnd(req_id, False)
    source._ib.client.reqHistoricalNews = send
    try:
        page = source._fetch_news_page(123, "FLY", datetime(2026, 9, 26, tzinfo=timezone.utc), datetime(2026, 9, 27, tzinfo=timezone.utc), "AAPL")
        assert len(page.articles) == expected_rows
        assert page.error_code == error
        assert page.request_evidence["before_cursor_count"] == before_cursor
        assert page.request_evidence["out_of_window_count"] == outside
    finally:
        source.disconnect()


def test_owned_error_is_typed_without_changing_sdk_error_policy():
    async def scenario():
        ib = IB()
        session = controller(ib)
        def denied(req_id, *_):
            ib.wrapper.error(req_id, 321, "Not subscribed for 'FLY' provider; private text", "")
        ib.client.reqHistoricalNews = denied
        page = await fetch(session)
        assert page.error_code == "ibkr_news_subscription_denied"
        assert page.ibkr_error_code == 321
        assert "private" not in repr(page)
        assert ib.RaiseRequestErrors is False
        session.close()
    asyncio.run(asyncio.wait_for(scenario(), timeout=2))


def test_body_timeout_is_not_empty_and_late_body_is_ignored():
    async def scenario():
        from data_sources.ibkr_news_requests import IBKRNewsRequestError
        ib = IB()
        session = controller(ib)
        ids = []
        ib.client.reqNewsArticle = lambda req_id, *_: ids.append(req_id)
        with pytest.raises(IBKRNewsRequestError, match="ibkr_news_body_timeout"):
            await session.article_body("FLY", "FLY$one", timeout_seconds=.02)
        ib.wrapper.newsArticle(ids[0], 0, "Synthetic late body")
        assert ids[0] not in ib.wrapper._results
        session.close()
    asyncio.run(asyncio.wait_for(scenario(), timeout=2))


def test_deadline_bounds_pacing_and_does_not_send_after_expiry():
    async def scenario():
        ib = IB()
        session = controller(ib, seconds=.02)
        ib.client.reqHistoricalNews = lambda *_: pytest.fail("sent after deadline")
        session.last_sent_at = time.monotonic()
        session.spacing_seconds = 1
        page = await fetch(session, timeout=30)
        assert page.error_code == "ibkr_news_job_timeout"
        session.close()
    asyncio.run(asyncio.wait_for(scenario(), timeout=2))


def test_configured_source_discovery_is_bounded_and_restores_on_close(monkeypatch):
    from data_sources.ibkr_source import IBKRDataSource
    from data_sources.ibkr_news_requests import IBKRNewsRequestError

    source = IBKRDataSource(host="offline", client_id=778)
    source._ensure_event_loop()
    source._ib = IB()
    source._ib.client._apiReady = True
    monkeypatch.setattr(source, "_ensure_connected", lambda: None)
    monkeypatch.setattr(source._ib.client, "reqNewsProviders", lambda: None)
    original = source._ib.wrapper.historicalNews
    stages = []
    source._news_progress = lambda stage, ticker=None: stages.append(stage)
    source.configure_news_requests(deadline=time.monotonic() + .03, headline_timeout_seconds=30, body_timeout_seconds=10, request_spacing_seconds=.5)
    try:
        with pytest.raises(IBKRNewsRequestError, match="ibkr_news_job_timeout"):
            source.get_news_providers_strict()
        assert "newsProviders" not in source._ib.wrapper._results
        assert stages == ["discovery"]
    finally:
        source._ib.client._apiReady = False
        source.disconnect()
    assert source._ib.wrapper.historicalNews == original
