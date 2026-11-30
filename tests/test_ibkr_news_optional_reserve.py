"""A ticker's optional reserve is not the whole batch's primary deadline."""

from dataclasses import asdict
from contextlib import nullcontext
from datetime import datetime, timezone
import json
import sqlite3
from types import SimpleNamespace

import pytest

from data_sources.ibkr_news_requests import IBKRNewsRequestError
from data_sources.ibkr_source import IBKRNewsPage
from src.news_normalized.ibkr_adapter import IBKRNormalizedProvider
from src.news_normalized.ibkr_runtime import IBKRNewsBudget, IBKRRuntimeGateway
from src.news_normalized.ibkr_settings import IBKRNewsSettings
from src.news_normalized.models import ArticleCandidate, WriterBudget
from src.news_normalized.store import NormalizedNewsStore
from src.news_normalized.writer import write_news_batch


CODES = ("BRFG", "BRFUPDN", "DJ-N", "DJ-RT", "DJ-RTA", "DJ-RTE", "DJ-RTG", "DJNL")
CURSOR = "2026-09-10T11:57:00Z"
LAST_SUCCESS = "2026-10-11T08:04:30+00:00"


def row(ticker, stamp, provider="BRFG"):
    return SimpleNamespace(
        source=provider, description=f"[Article ID: {provider}${ticker}-new]",
        title="Synthetic headline", ticker=ticker, published_date=stamp,
    )


def seed_mho(store):
    from src.market_data_direct import _ensure_provider_sync_tables

    _ensure_provider_sync_tables(store.conn)
    store.upsert(ArticleCandidate(
        source="ibkr", title="Synthetic old headline", published_at=CURSOR,
        provider_article_id="BRFG$MHO-old", publisher="BRFG", primary_ticker="MHO",
        related_tickers=("MHO",),
    ))
    store.conn.execute(
        "INSERT INTO provider_sync_meta "
        "(provider,ticker,interval,last_success,last_bar_datetime,updated_at) "
        "VALUES ('ibkr','MHO','news',?,?,?)", (LAST_SUCCESS, CURSOR, LAST_SUCCESS),
    )
    store.conn.commit()


def test_183_ticker_round_keeps_later_82_after_optional_fallback_reserve(monkeypatch):
    from src.news_normalized.ibkr_cli import sanitize_worker_result
    from src.service.data_scheduler import _parse_sanitized_worker_stdout

    tickers = [f"T{i:03}" for i in range(100)] + ["MHO"] + [f"T{i:03}" for i in range(101, 183)]
    costs = dict(zip(CODES, (9.816, 11.317, .257, 12.766, 8.380, 13.374, 13.382, 1)))
    clock, calls = [0.0], []
    stamp = datetime.now(timezone.utc)

    def sleep(seconds):
        clock[0] += seconds

    monkeypatch.setattr("src.news_normalized.ibkr_runtime.time.sleep", sleep)

    class Source:
        def get_news_providers_strict(self):
            return [{"code": code} for code in CODES]

        def fetch_news_page_strict(self, ticker, **kwargs):
            codes = kwargs["providers"]
            calls.append((ticker, codes))
            assert kwargs["total_results"] == 50
            if ticker == "MHO":
                assert kwargs["start_dt"].isoformat() == "2026-09-10T11:57:00+00:00"
                if "+" in codes:
                    clock[0] += 30
                    return IBKRNewsPage((), None, "ibkr_news_request_timeout")
                clock[0] += costs[codes]
                articles = (row(ticker, stamp, codes),) if codes == "BRFUPDN" else ()
                return IBKRNewsPage(articles, False)
            clock[0] += 9.4
            return IBKRNewsPage((row(ticker, stamp),), False)

        def fetch_news_article_body_strict(self, *args):
            return "Synthetic body"

    limits = IBKRNewsBudget(3600)
    limits.clock = lambda: clock[0]
    limits.set_remaining_tickers(183)
    gateway = IBKRRuntimeGateway(Source(), budget=limits, allowed_tickers=tickers)
    gateway.discover_news_provider_codes()
    attempted = []

    def admit(stage, ticker):
        if stage == "headline":
            attempted.append(ticker)
            limits.set_remaining_tickers(183 - len(attempted))
        return limits.allow_primary(30)

    with sqlite3.connect(":memory:") as conn:
        store = NormalizedNewsStore(conn)
        seed_mho(store)
        result = write_news_batch(
            store, IBKRNormalizedProvider(gateway, acquire_gateway_lock=False),
            tickers, WriterBudget(1000, 1000), admit_work=admit,
            audit_partial_as_failed=True,
        )
        assert result.tickers_scanned == 183
        assert [ticker for ticker, codes in calls if "+" in codes and ticker != "MHO"] == tickers[:100] + tickers[101:]
        assert [codes for ticker, codes in calls if ticker == "MHO"] == ["+".join(CODES)] * 2 + list(CODES[:-1])
        assert result.status == "partial"
        assert result.errors == {"MHO": "ibkr_news_budget_deferred"}
        assert result.headline_incomplete_tickers == 1
        assert result.continuation.deferred_tickers == ("MHO",)
        assert result.articles_inserted == result.bodies_fetched == 183
        assert tuple(conn.execute(
            "SELECT last_bar_datetime,last_success,last_error FROM provider_sync_meta WHERE ticker='MHO'",
        ).fetchone()) == (CURSOR, LAST_SUCCESS, "ibkr_news_budget_deferred")
        assert store.latest_cursor("ibkr", "MHO") == stamp.isoformat().replace("+00:00", "Z")
        for ticker in tickers[101:]:
            frontier, success, error = conn.execute(
                "SELECT last_bar_datetime,last_success,last_error FROM provider_sync_meta WHERE ticker=?", (ticker,),
            ).fetchone()
            assert frontier == stamp.isoformat().replace("+00:00", "Z")
            assert success is not None and error is None
        assert clock[0] == pytest.approx(1842.092)
        assert limits.allow_primary(30)
        gateway._counts_complete = True
        payload = sanitize_worker_result({
            **asdict(result), **gateway.headline_coverage_counts(),
            "news_requests": gateway.news_requests(deferred={"tickers": 1, "bodies": 0}),
        }, allowed_tickers=tickers)
        parsed = _parse_sanitized_worker_stdout(json.dumps(payload), allowed_tickers=tickers)
        assert parsed["headline_incomplete_tickers"] == 1
        assert parsed["tickers_scanned"] == 183
        assert parsed["continuation"]["deferred_ticker_count"] == 1
        assert parsed["news_requests"]["coverage"] == "incomplete"


@pytest.mark.parametrize("optional_path", ["retry", "fallback"])
@pytest.mark.parametrize("outcome", ["raised", "returned"])
def test_optional_deadline_during_request_preserves_rows_and_continues(optional_path, outcome):
    clock, calls = [0.0], []
    codes = ("BRFG",) if optional_path == "retry" else ("BRFG", "DJNL")
    stamp = datetime.now(timezone.utc)
    limits = IBKRNewsBudget(100)
    limits.clock = lambda: clock[0]
    limits.set_remaining_tickers(1)

    class Source:
        def get_news_providers_strict(self):
            return [{"code": code} for code in codes]

        def fetch_news_page_strict(self, ticker, **kwargs):
            calls.append((ticker, kwargs["providers"]))
            if ticker != "MHO":
                return IBKRNewsPage((row(ticker, stamp),), False)
            if len(calls) == 1:
                clock[0] = 30
                return IBKRNewsPage((row(ticker, stamp),), None, "ibkr_news_request_timeout")
            clock[0] = 64.5
            if outcome == "raised":
                raise IBKRNewsRequestError("ibkr_news_job_timeout")
            return IBKRNewsPage((row(ticker, stamp),), None, "ibkr_news_job_timeout")

        def fetch_news_article_body_strict(self, *args):
            return "Synthetic body"

    gateway = IBKRRuntimeGateway(Source(), budget=limits, settings=IBKRNewsSettings(
        request_retry_count=1 if optional_path == "retry" else 0, retry_delay_seconds=0,
    ))
    gateway.discover_news_provider_codes()
    with sqlite3.connect(":memory:") as conn:
        store = NormalizedNewsStore(conn)
        seed_mho(store)
        result = write_news_batch(
            store, IBKRNormalizedProvider(gateway, acquire_gateway_lock=False),
            ("MHO", "NEXT"), WriterBudget(10, 10),
            admit_work=lambda *_: limits.allow_primary(30),
        )
        assert result.tickers_scanned == 2
        assert result.errors == {"MHO": "ibkr_news_budget_deferred"}
        assert result.continuation.deferred_tickers == ("MHO",)
        assert result.articles_inserted == 2
        assert tuple(conn.execute("SELECT last_bar_datetime,last_success FROM provider_sync_meta WHERE ticker='MHO'").fetchone()) == (CURSOR, LAST_SUCCESS)
        assert tuple(conn.execute("SELECT last_error FROM provider_sync_meta WHERE ticker='NEXT'").fetchone()) == (None,)
        assert calls[-1][0] == "NEXT"
        assert gateway.news_requests()["failures"][-1]["reason"] == "ibkr_news_budget_deferred"


@pytest.mark.parametrize("expired_at", ["admission", "page_guard", "primary_request", "fallback_request"])
def test_global_deadline_still_stops_the_batch(expired_at):
    calls, clock = [], [100.0 if expired_at == "admission" else 0.0]
    limits = IBKRNewsBudget(100)
    limits.clock = lambda: clock[0]

    class Source:
        def get_news_providers_strict(self):
            return [{"code": "BRFG"}, {"code": "DJNL"}]

        def fetch_news_page_strict(self, ticker, **kwargs):
            calls.append(ticker)
            if expired_at == "fallback_request" and len(calls) == 1:
                return IBKRNewsPage((), None, "ibkr_news_request_timeout")
            # A primary request's job_timeout remains fatal even if the adapter's
            # clock still has headroom (e.g. a source-owned earlier deadline).
            clock[0] = 50 if expired_at == "primary_request" else 100
            raise IBKRNewsRequestError("ibkr_news_job_timeout")

    gateway = IBKRRuntimeGateway(Source(), budget=limits, settings=IBKRNewsSettings(request_retry_count=0))
    gateway.discover_news_provider_codes()

    def admit(stage, ticker):
        allowed = limits.allow_primary(30)
        if expired_at == "page_guard":
            clock[0] = 100
        return allowed

    with sqlite3.connect(":memory:") as conn:
        store = NormalizedNewsStore(conn)
        seed_mho(store)
        result = write_news_batch(
            store, IBKRNormalizedProvider(gateway, acquire_gateway_lock=False),
            ("MHO", "NEXT"), WriterBudget(10, 10), admit_work=admit,
        )
        assert result.continuation.deferred_tickers == ("MHO", "NEXT")
        assert "NEXT" not in calls
        assert result.tickers_scanned == (0 if expired_at == "admission" else 1)
        if expired_at != "admission":
            assert result.errors == {"MHO": "ibkr_news_job_timeout"}
        assert tuple(conn.execute("SELECT last_bar_datetime,last_success FROM provider_sync_meta WHERE ticker='MHO'").fetchone()) == (CURSOR, LAST_SUCCESS)
        assert conn.execute("SELECT 1 FROM provider_sync_meta WHERE ticker='NEXT'").fetchone() is None


@pytest.mark.parametrize("earlier_gap,interrupted_gap", [(False, False), (True, False), (False, True)])
def test_worker_counts_writer_truncation_even_before_gateway_iterator_finishes(monkeypatch, tmp_path, earlier_gap, interrupted_gap):
    from src.market_data_admin import _NEWS_SCHEMA
    from src.news_normalized.ibkr_cli import _run_worker, sanitize_worker_result
    from src.service.data_scheduler import _parse_sanitized_worker_stdout

    stamp, calls = datetime.now(timezone.utc), []
    tickers = (["EARLY"] if earlier_gap else []) + ["MHO", "NEXT"]
    db = tmp_path / "market.db"
    with sqlite3.connect(db) as conn:
        conn.executescript(_NEWS_SCHEMA)
        seed_mho(NormalizedNewsStore(conn))

    class Source:
        def get_news_providers_strict(self):
            return [{"code": "BRFG"}]

        def fetch_news_page_strict(self, ticker, **kwargs):
            calls.append(ticker)
            if ticker == "EARLY":
                return IBKRNewsPage((), None, "ibkr_news_range_unverified")
            second = row(ticker, stamp)
            second.description = f"[Article ID: BRFG${ticker}-second]"
            return IBKRNewsPage((row(ticker, stamp), second), False,
                                "ibkr_news_request_failed" if interrupted_gap else None)

    monkeypatch.setattr("data_sources.ibkr_source.IBKRDataSource", lambda **_: Source())
    monkeypatch.setattr("src.market_data_admin.resolve_market_db_path", lambda: db)
    monkeypatch.setattr("src.market_data_direct.market_write_lock", lambda: nullcontext())
    result = _run_worker(tickers, max_articles=1, max_body_fetches=0,
                         max_retry_body_fetches=0, gateway_lock_held=True,
                         news_settings={"provider_codes": ["BRFG"], "request_retry_count": 0})
    assert calls == tickers[:-1]
    assert result["status"] == "partial"
    assert result["articles_inserted"] == 1
    assert result["tickers_scanned"] == 1 + earlier_gap
    assert result["headline_incomplete_tickers"] == 1 + earlier_gap
    # The earlier range failure is not in continuation; these sets can overlap
    # partially, so max(gateway failures, deferred minus unrequested) is wrong.
    assert result["continuation"]["deferred_tickers"] == ("MHO", "NEXT")
    payload = sanitize_worker_result(result, allowed_tickers=tickers)
    parsed = _parse_sanitized_worker_stdout(json.dumps(payload), allowed_tickers=tickers)
    assert parsed["headline_incomplete_tickers"] == 1 + earlier_gap
    assert parsed["tickers_scanned"] == 1 + earlier_gap
    assert parsed["continuation"]["deferred_ticker_count"] == 2
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT last_bar_datetime,last_success,last_error FROM provider_sync_meta WHERE ticker='MHO'").fetchone() == (CURSOR, LAST_SUCCESS, "news_writer_article_budget_exhausted")
        assert conn.execute("SELECT 1 FROM provider_sync_meta WHERE ticker='NEXT'").fetchone() is None


def test_body_backlog_does_not_count_as_incomplete_headlines():
    class Source:
        def fetch_news_page_strict(self, ticker, **kwargs):
            return IBKRNewsPage((row(ticker, datetime.now(timezone.utc)),), False)

    with sqlite3.connect(":memory:") as conn:
        result = write_news_batch(NormalizedNewsStore(conn),
                                  IBKRNormalizedProvider(IBKRRuntimeGateway(Source()), acquire_gateway_lock=False),
                                  ("MHO",), WriterBudget(10, 0))
        assert result.status == "partial"
        assert result.headline_incomplete_tickers == 0
        assert result.continuation.deferred_tickers == ()
        assert len(result.continuation.deferred_body_ids) == 1
