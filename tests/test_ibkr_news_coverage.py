"""Observed newest-N response shapes, without a Gateway or production database."""

from contextlib import closing, nullcontext
from datetime import datetime, timedelta, timezone
import sqlite3
from types import SimpleNamespace

import pytest

from data_sources.ibkr_source import IBKRNewsPage
from src.news_normalized.ibkr_runtime import IBKRNewsCoverageIncomplete, IBKRRuntimeGateway
from tests.test_ibkr_news_request_diagnostics import source


START = datetime(2026, 10, 4, 6, tzinfo=timezone.utc)
END = datetime(2026, 10, 5, 12, 33, 24, tzinfo=timezone.utc)


def article(identity, published):
    return SimpleNamespace(
        ticker="AAPL", title=f"Synthetic {identity}", source="FLY",
        description=f"[Article ID: FLY${identity}]", published_date=published, url="",
    )


def test_old_tail_is_coverage_evidence_not_a_range_error(source, monkeypatch):
    def response(req_id, *args):
        for identity, stamp in (("new", END - timedelta(hours=1)), ("old", START - timedelta(days=1))):
            source._ib.client.decoder.interpret([
                "86", str(req_id), stamp.strftime("%Y-%m-%d %H:%M:%S.0"),
                "FLY", f"FLY${identity}", "Synthetic headline",
            ])
        source._ib.wrapper.historicalNewsEnd(req_id, True)

    monkeypatch.setattr(source._ib.client, "reqHistoricalNews", response)
    page = source._fetch_news_page(123, "FLY", START, END, "AAPL")
    assert page.error_code is None
    assert page.request_evidence["range_unverified"] is False
    assert page.request_evidence["out_of_window_count"] == 0
    assert page.request_evidence["before_cursor_count"] == 1
    assert len(page.articles) == 2  # Retain the boundary until coverage is checked.


@pytest.mark.parametrize("seconds,unverified", [(5, False), (6, True)])
def test_upper_bound_tolerance_is_small_and_future_rows_are_not_writable(source, monkeypatch, seconds, unverified):
    def response(req_id, *args):
        source._ib.client.decoder.interpret([
            "86", str(req_id), (END + timedelta(seconds=seconds)).strftime("%Y-%m-%d %H:%M:%S.0"),
            "FLY", "FLY$clock", "Synthetic clock boundary",
        ])
        source._ib.wrapper.historicalNewsEnd(req_id, False)

    monkeypatch.setattr(source._ib.client, "reqHistoricalNews", response)
    page = source._fetch_news_page(123, "FLY", START, END, "AAPL")
    assert page.request_evidence["range_unverified"] is unverified
    assert len(page.articles) == (0 if unverified else 1)


class WindowSource:
    def __init__(self, small, large=None):
        self.pages = {50: small, 300: large if large is not None else small}
        self.calls = []

    def fetch_news_page_strict(self, ticker, **kwargs):
        limit = kwargs.get("total_results", 300)
        self.calls.append(limit)
        return self.pages[limit]


def test_small_window_stops_when_it_reaches_cursor_and_drops_only_strictly_older_rows():
    page = IBKRNewsPage((article("new", END), article("same-second", START), article("old", START - timedelta(seconds=1))), True)
    source = WindowSource(page)
    gateway = IBKRRuntimeGateway(source)
    rows = list(gateway.fetch_headlines("AAPL", START.isoformat()))
    assert source.calls == [50]
    assert [row.article_id for row in rows] == ["FLY$new", "FLY$same-second"]
    assert gateway.news_requests()["tickers"][0]["older_rows_skipped"] == 1


def test_expansion_keeps_new_articles_once_and_verifies_unfiltered_tail():
    new = article("new", END)
    source = WindowSource(IBKRNewsPage((new,), True), IBKRNewsPage((new, article("old", START - timedelta(seconds=1))), True))
    gateway = IBKRRuntimeGateway(source)
    rows = list(gateway.fetch_headlines("AAPL", START.isoformat()))
    assert source.calls == [50, 300]
    assert [row.article_id for row in rows] == ["FLY$new"]
    assert gateway.news_requests()["tickers"][0]["coverage"] == "verified"


def test_full_window_above_cursor_keeps_frontier_incomplete():
    source = WindowSource(IBKRNewsPage((article("new", END),), True))
    gateway = IBKRRuntimeGateway(source)
    rows = gateway.fetch_headlines("AAPL", START.isoformat())
    assert next(rows).article_id == "FLY$new"
    with pytest.raises(IBKRNewsCoverageIncomplete, match="ibkr_news_window_incomplete"):
        next(rows)
    assert source.calls == [50, 300]


def test_nonchronological_truncated_page_cannot_claim_coverage_from_one_old_row():
    source = WindowSource(IBKRNewsPage((article("old", START - timedelta(days=1)), article("new", END)), True))
    with pytest.raises(IBKRNewsCoverageIncomplete, match="ibkr_news_window_incomplete"):
        list(IBKRRuntimeGateway(source).fetch_headlines("AAPL", START.isoformat()))


def test_failed_expansion_does_not_erase_small_page_or_claim_coverage():
    source = WindowSource(IBKRNewsPage((article("new", END),), True), IBKRNewsPage((), None, "ibkr_news_request_failed"))
    gateway = IBKRRuntimeGateway(source)
    rows = gateway.fetch_headlines("AAPL", START.isoformat())
    assert next(rows).article_id == "FLY$new"
    with pytest.raises(IBKRNewsCoverageIncomplete, match="ibkr_news_request_failed"):
        next(rows)


@pytest.mark.parametrize("initial_results", [50, 300])
def test_real_shaped_page_advances_worker_and_drops_old_rows_before_writer(
    source, monkeypatch, tmp_path, initial_results,
):
    from data_sources.ibkr_news_requests import IBKRNewsRequestSession
    from src.market_data_admin import _NEWS_SCHEMA
    from src.market_data_direct import _ensure_provider_sync_tables
    from src.news_normalized.ibkr_cli import _run_worker
    from src.news_normalized.models import ArticleCandidate, BodyCandidate, BodyStatus
    from src.news_normalized.store import NormalizedNewsStore

    now = datetime.now(timezone.utc).replace(microsecond=0)
    start = now - timedelta(days=1)
    cursor = start.isoformat().replace("+00:00", "Z")
    db = tmp_path / "market.db"
    with closing(sqlite3.connect(db)) as conn:
        conn.executescript(_NEWS_SCHEMA)
        store = NormalizedNewsStore(conn)
        store.upsert(ArticleCandidate(
            source="ibkr", provider_article_id="FLY$boundary", publisher="FLY",
            title="Synthetic boundary", published_at=cursor, related_tickers=("AAPL",),
            body=BodyCandidate(status=BodyStatus.FETCHED, raw_body="Previously stored synthetic body"),
        ))
        _ensure_provider_sync_tables(conn)
        conn.execute("INSERT INTO provider_sync_meta (provider,ticker,interval,last_bar_datetime,last_success,updated_at) VALUES ('ibkr','AAPL','news',?,'2000-01-01T00:00:00Z','2000-01-01T00:00:00Z')", (cursor,))
        conn.commit()

    async def qualify(session, contract):
        contract.conId = 123
        return [contract]

    headline_calls, body_calls = [], []
    def response(req_id, con_id, providers, start_wire, end_wire, limit, options):
        headline_calls.append(limit)
        rows = [(f"new-{i}", now - timedelta(minutes=i + 1)) for i in range(5)]
        rows += [("boundary", start)]
        rows += [(f"old-{i}", start - timedelta(hours=i + 1)) for i in range(294)]
        for identity, stamp in rows[:limit]:
            source._ib.client.decoder.interpret([
                "86", str(req_id), stamp.strftime("%Y-%m-%d %H:%M:%S.0"),
                "FLY", f"FLY${identity}", f"Synthetic {identity}",
            ])
        source._ib.wrapper.historicalNewsEnd(req_id, True)

    def body(req_id, code, identity, options):
        body_calls.append(identity)
        source._ib.wrapper.newsArticle(req_id, 0, "Synthetic new article body")

    monkeypatch.setattr(IBKRNewsRequestSession, "qualify", qualify)
    monkeypatch.setattr(source, "get_news_providers_strict", lambda: [{"code": "FLY"}])
    monkeypatch.setattr(source._ib.client, "reqHistoricalNews", response)
    monkeypatch.setattr(source._ib.client, "reqNewsArticle", body)
    monkeypatch.setattr("data_sources.ibkr_source.IBKRDataSource", lambda **_: source)
    monkeypatch.setattr("src.market_data_admin.resolve_market_db_path", lambda: db)
    monkeypatch.setattr("src.market_data_direct.market_write_lock", lambda: nullcontext())
    result = _run_worker(["AAPL"], max_articles=1000, max_body_fetches=10, max_retry_body_fetches=0,
                         gateway_lock_held=True, news_settings={"provider_codes": ["FLY"], "request_retry_count": 0, "headline_initial_results": initial_results})
    assert result["status"] == "succeeded", result.get("errors")
    assert result["articles_inserted"] == 5 and result["bodies_fetched"] == 5
    assert headline_calls == [initial_results]
    assert body_calls == [f"FLY$new-{i}" for i in range(5)]
    diagnostic = result["news_requests"]["tickers"][0]
    assert diagnostic["returned_rows"] == initial_results
    assert diagnostic["older_rows_skipped"] == initial_results - 6
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT count(*) FROM news_articles").fetchone()[0] == 6
        stored_cursor, last_success, error = conn.execute("SELECT last_bar_datetime,last_success,last_error FROM provider_sync_meta").fetchone()
        assert stored_cursor == (now - timedelta(minutes=1)).isoformat().replace("+00:00", "Z")
        assert last_success != "2000-01-01T00:00:00Z" and error is None


def test_existing_ibkr_headline_is_not_rewritten_or_refetched_but_new_relation_is_saved(tmp_path):
    from src.market_data_admin import _NEWS_SCHEMA
    from src.news_normalized.models import ArticleCandidate, BodyCandidate, BodyStatus, WriterBudget
    from src.news_normalized.store import NormalizedNewsStore
    from src.news_normalized.writer import write_news_batch

    class Provider:
        source = "ibkr"
        body_calls = []

        def operation(self):
            return nullcontext()

        def fetch_articles(self, ticker, since):
            yield ArticleCandidate(source="ibkr", provider_article_id="FLY$same", publisher="FLY",
                                   title="Synthetic shared headline", published_at="2026-10-05T01:00:00Z",
                                   related_tickers=(ticker,))

        def fetch_body(self, candidate):
            self.body_calls.append(candidate.provider_article_id)
            return BodyCandidate(status=BodyStatus.FETCHED, raw_body="Synthetic body")

    with closing(sqlite3.connect(tmp_path / "market.db")) as conn:
        conn.executescript(_NEWS_SCHEMA)
        store, provider = NormalizedNewsStore(conn), Provider()
        budget = WriterBudget(max_articles=100, max_body_fetches=10)
        first = write_news_batch(store, provider, ["AAPL"], budget, project_legacy=True)
        assert first.articles_inserted == first.bodies_fetched == 1
        statements = []
        conn.set_trace_callback(statements.append)
        second = write_news_batch(store, provider, ["AAPL"], budget, project_legacy=True)
        conn.set_trace_callback(None)
        assert second.status == "succeeded" and second.articles_inserted == second.bodies_fetched == 0
        news_writes = [sql for sql in statements if sql.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
                       and any(table in sql for table in ("news_articles", "news_article_", "news_legacy_projection_map", "news_fts", "news_search"))]
        assert news_writes == []
        third = write_news_batch(store, provider, ["MSFT"], budget, project_legacy=True)
        assert third.status == "succeeded" and third.articles_inserted == third.bodies_fetched == 0
        assert provider.body_calls == ["FLY$same"]
        assert [row[0] for row in conn.execute("SELECT ticker FROM news_article_tickers ORDER BY ticker")] == ["AAPL", "MSFT"]


def test_known_title_variant_does_not_rewrite_a_body_backed_article(tmp_path):
    from dataclasses import replace
    from src.news_normalized.models import ArticleCandidate, BodyCandidate, BodyStatus
    from src.news_normalized.store import NormalizedNewsStore

    with closing(sqlite3.connect(tmp_path / "market.db")) as conn:
        store = NormalizedNewsStore(conn)
        initial = ArticleCandidate(source="ibkr", provider_article_id="FLY$revision", publisher="FLY",
                                   title="Initial synthetic title", published_at="2026-10-05T01:00:00Z",
                                   related_tickers=("AAPL",), body=BodyCandidate(status=BodyStatus.FETCHED, raw_body="Synthetic body"))
        first = store.upsert(initial)
        revision = replace(initial, title="Revised synthetic title", body=BodyCandidate())
        store.upsert(revision)
        assert conn.execute("SELECT canonical_title FROM news_articles").fetchone()[0] == initial.title
        assert conn.execute("SELECT 1 FROM news_article_titles WHERE title=?", (revision.title,)).fetchone() is not None
        before = conn.total_changes
        result = store.upsert(revision)
        assert result.article_id == first.article_id and not result.inserted
        assert conn.total_changes == before
        store.upsert(replace(revision, title="Newly observed synthetic title"))
        assert conn.execute("SELECT 1 FROM news_article_titles WHERE title='Newly observed synthetic title'").fetchone() is not None
