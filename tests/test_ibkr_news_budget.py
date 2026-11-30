from datetime import datetime, timezone
from types import SimpleNamespace
import sqlite3

import pytest


def budget(clock, seconds=3600, count=183):
    from src.news_normalized.ibkr_runtime import IBKRNewsBudget
    obj = IBKRNewsBudget(seconds, headline_timeout_seconds=30, request_spacing_seconds=.5)
    obj.clock = lambda: clock[0]
    obj.set_remaining_tickers(count)
    return obj


def test_default_183_ticker_round_fetches_front_bodies():
    clock = [0.0]
    limits = budget(clock)
    bodies = []
    for index in range(183):
        limits.set_remaining_tickers(182 - index)
        assert limits.allow_primary(30)
        clock[0] += 11.5
        assert limits.allow_primary(10), f"front body wrongly deferred: {index}"
        bodies.append(index)
        clock[0] += .7
    assert bodies[0] == 0 and bodies[-1] == 182
    assert clock[0] == pytest.approx(2232.6)
    assert clock[0] < 3600


def test_dense_ticker_reserves_later_headlines_but_not_first_bodies():
    limits = budget([0.0])
    assert not limits.allow_optional(30)
    assert limits.allow_primary(10)
    limits.set_remaining_tickers(0)
    assert limits.allow_optional(30)


def test_slow_bodies_obey_job_deadline():
    clock = [0.0]
    limits = budget(clock, seconds=26, count=2)
    assert limits.allow_primary(10)
    clock[0] = 21.1
    assert not limits.allow_primary(10)
    assert not limits.allow_optional(10)


def test_combined_fallback_is_single_pass_and_honestly_attributed():
    from data_sources.ibkr_source import IBKRNewsPage
    from src.news_normalized.ibkr_runtime import IBKRRuntimeGateway, IBKRNewsCoverageIncomplete
    from src.news_normalized.ibkr_settings import parse_ibkr_news_settings

    calls = []
    class Source:
        def get_news_providers_strict(self):
            return [{"code": "BRFG"}, {"code": "DJ-N"}]

        def fetch_news_page_strict(self, ticker, **kwargs):
            providers = kwargs["providers"]
            calls.append(providers)
            if providers == "BRFG+DJ-N":
                return IBKRNewsPage((), None, "ibkr_news_request_timeout")
            if providers == "BRFG":
                return IBKRNewsPage((), False)
            return IBKRNewsPage((), None, "ibkr_news_subscription_denied")

    gateway = IBKRRuntimeGateway(Source(), settings=parse_ibkr_news_settings({"request_retry_count": 0}))
    gateway.discover_news_provider_codes()
    with pytest.raises(IBKRNewsCoverageIncomplete, match="ibkr_news_subscription_denied"):
        list(gateway.fetch_headlines("AAPL", None))
    assert calls == ["BRFG+DJ-N", "BRFG", "DJ-N"]
    report = gateway.news_requests()
    assert report["combined_requests"][0]["timeout"] == 1
    feeds = {item["provider"]: item for item in report["providers"]}
    assert feeds["BRFG"]["empty"] == 1
    assert feeds["BRFG"].get("timeout", 0) == 0
    assert feeds["DJ-N"]["denied"] == 1


def test_retry_preserves_partial_rows_and_clears_only_verified_coverage():
    from data_sources.ibkr_source import IBKRNewsPage
    from src.news_normalized.ibkr_runtime import IBKRRuntimeGateway
    from src.news_normalized.ibkr_settings import parse_ibkr_news_settings

    calls = []
    row = SimpleNamespace(source="FLY", description="[Article ID: FLY$one]", title="Synthetic", ticker="AAPL", published_date=datetime.now(timezone.utc))
    class Source:
        def get_news_providers_strict(self):
            return [{"code": "FLY"}]

        def fetch_news_page_strict(self, *args, **kwargs):
            calls.append(kwargs)
            return IBKRNewsPage((row,), None, "ibkr_news_request_timeout") if len(calls) == 1 else IBKRNewsPage((row,), False)

    gateway = IBKRRuntimeGateway(Source(), settings=parse_ibkr_news_settings({"retry_delay_seconds": 0}))
    gateway.discover_news_provider_codes()
    assert len(list(gateway.fetch_headlines("AAPL", None))) == 1
    assert len(calls) == 2
    assert gateway.news_requests()["outcomes"]["retries"] == 1


def test_range_uncertainty_keeps_rows_but_rejects_coverage():
    from data_sources.ibkr_source import IBKRNewsPage
    from src.news_normalized.ibkr_runtime import IBKRRuntimeGateway, IBKRNewsCoverageIncomplete

    row = SimpleNamespace(source="FLY", description="[Article ID: FLY$one]", title="Synthetic", ticker="AAPL", published_date=datetime(2026, 9, 27))
    class Source:
        def fetch_news_page_strict(self, *args, **kwargs):
            return IBKRNewsPage((row,), False, request_evidence={"range_unverified": True})
    iterator = iter(IBKRRuntimeGateway(Source()).fetch_headlines("AAPL", "2026-09-01T00:00:00Z"))
    assert next(iterator).title == "Synthetic"
    with pytest.raises(IBKRNewsCoverageIncomplete, match="ibkr_news_range_unverified"):
        next(iterator)


def test_all_feeds_off_does_not_construct_source_or_database(monkeypatch):
    from src.news_normalized.ibkr_cli import _run_worker
    monkeypatch.setattr("data_sources.ibkr_source.IBKRDataSource", lambda **_: pytest.fail("source created"))
    out = _run_worker(["AAPL"], max_articles=10, max_body_fetches=10, max_retry_body_fetches=25, gateway_lock_held=True, news_settings={"provider_codes": []})
    assert out["status"] == "skipped"
    assert out["reason_code"] == "ibkr_news_no_providers_selected"


def test_selected_unavailable_feed_is_not_sent_as_all_feeds():
    from src.news_normalized.ibkr_runtime import IBKRRuntimeGateway, IBKRNewsCoverageIncomplete
    from src.news_normalized.ibkr_settings import parse_ibkr_news_settings
    class Source:
        def get_news_providers_strict(self):
            return [{"code": "FLY"}]
        def fetch_news_page_strict(self, *args, **kwargs):
            pytest.fail("unavailable selection must not issue an empty provider request")
    gateway = IBKRRuntimeGateway(Source(), settings=parse_ibkr_news_settings({"provider_codes": ["DJ-N"]}))
    gateway.discover_news_provider_codes()
    with pytest.raises(IBKRNewsCoverageIncomplete, match="ibkr_news_provider_unavailable"):
        list(gateway.fetch_headlines("AAPL", None))
    assert gateway.news_requests()["selected_providers"] == ["DJ-N"]
    assert gateway.news_requests()["requested_providers"] == []


def test_real_writer_183_ticker_budget_integration():
    from data_sources.ibkr_source import IBKRNewsPage
    from src.news_normalized.ibkr_runtime import IBKRRuntimeGateway
    from src.news_normalized.ibkr_adapter import IBKRNormalizedProvider
    from src.news_normalized.store import NormalizedNewsStore
    from src.news_normalized.writer import write_news_batch
    from src.news_normalized.models import WriterBudget
    clock = [0.0]
    limits = budget(clock)
    body_calls = []
    class Source:
        def get_news_providers_strict(self):
            return [{"code": "FLY"}]
        def fetch_news_page_strict(self, ticker, **kwargs):
            clock[0] += 11.5
            row = SimpleNamespace(source="FLY", description=f"[Article ID: FLY${ticker}]", title=f"Synthetic {ticker}", ticker=ticker, published_date=datetime.now(timezone.utc))
            return IBKRNewsPage((row,), False)
        def fetch_news_article_body_strict(self, provider, article):
            clock[0] += .7
            body_calls.append(article)
            return "Synthetic body"
    gateway = IBKRRuntimeGateway(Source(), budget=limits)
    gateway.discover_news_provider_codes()
    conn = sqlite3.connect(":memory:")
    store = NormalizedNewsStore(conn)
    def admit(stage, ticker):
        if stage == "headline":
            limits.set_remaining_tickers(limits.remaining_tickers - 1)
        return limits.allow_primary(10)
    result = write_news_batch(store, IBKRNormalizedProvider(gateway, acquire_gateway_lock=False), [f"T{i}" for i in range(183)], WriterBudget(183, 183), admit_work=admit, commit_cb=gateway.acknowledge, audit_partial_as_failed=True)
    assert result.status == "succeeded" and result.bodies_fetched == 183
    assert body_calls[0] == "FLY$T0" and body_calls[-1] == "FLY$T182"
    assert clock[0] == pytest.approx(2232.6)
    assert gateway.news_requests()["committed_counts"]["bodies_fetched"] == 183
    conn.close()


def test_wire_body_retries_count_as_one_logical_attempt():
    from data_sources.ibkr_news_requests import IBKRNewsRequestError
    from src.news_normalized.ibkr_runtime import IBKRRuntimeGateway
    from src.news_normalized.ibkr_settings import parse_ibkr_news_settings
    from src.news_normalized.ibkr_adapter import IBKRNormalizedProvider
    from src.news_normalized.store import NormalizedNewsStore
    from src.news_normalized.models import ArticleCandidate
    calls = []
    class Source:
        def fetch_news_article_body_strict(self, *args):
            calls.append(args)
            raise IBKRNewsRequestError("ibkr_news_body_timeout")
    gateway = IBKRRuntimeGateway(Source(), settings=parse_ibkr_news_settings({"retry_delay_seconds": 0}))
    provider = IBKRNormalizedProvider(gateway, acquire_gateway_lock=False)
    conn = sqlite3.connect(":memory:")
    store = NormalizedNewsStore(conn)
    row = ArticleCandidate(source="ibkr", provider_article_id="FLY$one", publisher="FLY", title="Synthetic", published_at="2026-10-04T00:00:00Z", related_tickers=("AAPL",))
    saved = store.upsert(row)
    store.update_body(row, provider.fetch_body(row))
    assert len(calls) == 2
    assert store.candidate_by_article_id(saved.article_id).body.fetch_attempts == 1
    assert store.candidate_by_article_id(saved.article_id).body.next_retry_at is not None
    conn.close()


@pytest.mark.parametrize("published_at", [
    datetime(2026, 10, 2, 14, 23),
    datetime(2026, 10, 2, 14, 23, tzinfo=timezone.utc),
])
def test_ibkr_publication_time_keeps_existing_utc_storage_format(published_at):
    from src.news_normalized.ibkr_runtime import _iso_timestamp
    assert _iso_timestamp(published_at) == "2026-10-02T14:23:00Z"


def test_headline_latency_excludes_qualification_and_pacing():
    from data_sources.ibkr_source import IBKRNewsPage
    from src.news_normalized.ibkr_runtime import IBKRRuntimeGateway

    clock = [0.0]
    class Source:
        def get_news_providers_strict(self):
            return [{"code": "FLY"}]

        def fetch_news_page_strict(self, *args, **kwargs):
            clock[0] += 13.5
            return IBKRNewsPage((), False, request_evidence={
                "elapsed_seconds": 11, "qualification_seconds": 2, "pacing_seconds": .5,
            })

    gateway = IBKRRuntimeGateway(Source(), budget=budget(clock))
    gateway.discover_news_provider_codes()
    list(gateway.fetch_headlines("AAPL", None))
    report = gateway.news_requests()
    ticker = report["tickers"][0]
    assert ticker["headline_seconds"] == 11
    assert ticker["qualification_seconds"] == 2
    assert ticker["pacing_seconds"] == .5
    assert report["providers"][0]["median_seconds"] == 11


def test_latency_median_averages_the_two_middle_completed_samples():
    from src.news_normalized.ibkr_runtime import IBKRRuntimeGateway

    gateway = IBKRRuntimeGateway(object())
    gateway._record("AAPL", ("FLY",), seconds=10, rows=1)
    gateway._record("MSFT", ("FLY",), seconds=12, rows=1)
    assert gateway.news_requests()["providers"][0]["median_seconds"] == 11


def test_empty_discovery_does_not_attest_selected_feed_coverage():
    from src.news_normalized.ibkr_runtime import IBKRRuntimeGateway, IBKRNewsCoverageIncomplete
    from src.news_normalized.ibkr_settings import parse_ibkr_news_settings
    class Source:
        def get_news_providers_strict(self):
            return []
    gateway = IBKRRuntimeGateway(Source(), settings=parse_ibkr_news_settings({"provider_codes": ["FLY"]}))
    gateway.discover_news_provider_codes()
    with pytest.raises(IBKRNewsCoverageIncomplete, match="ibkr_news_provider_unavailable"):
        list(gateway.fetch_headlines("AAPL", None))


def test_finalized_counts_do_not_attest_deferred_headline_coverage():
    from src.news_normalized.ibkr_runtime import IBKRRuntimeGateway
    gateway = IBKRRuntimeGateway(object())
    gateway._counts_complete = True
    assert gateway.news_requests(deferred={"tickers": 1, "bodies": 0})["coverage"] == "incomplete"


def test_failed_feed_followed_by_empty_feed_does_not_attest_ticker_coverage():
    from data_sources.ibkr_source import IBKRNewsPage
    from src.news_normalized.ibkr_runtime import IBKRRuntimeGateway, IBKRNewsCoverageIncomplete
    from src.news_normalized.ibkr_settings import parse_ibkr_news_settings
    class Source:
        def get_news_providers_strict(self):
            return [{"code": "DJ-N"}, {"code": "FLY"}]
        def fetch_news_page_strict(self, ticker, **kwargs):
            if kwargs["providers"] == "FLY":
                return IBKRNewsPage((), False)
            return IBKRNewsPage((), None, "ibkr_news_subscription_denied")
    gateway = IBKRRuntimeGateway(Source(), settings=parse_ibkr_news_settings({"request_retry_count": 0}))
    gateway.discover_news_provider_codes()
    with pytest.raises(IBKRNewsCoverageIncomplete):
        list(gateway.fetch_headlines("AAPL", None))
    assert gateway.news_requests()["tickers"][0]["coverage"] == "incomplete"


def test_no_completed_required_work_is_failed_not_partial():
    from src.news_normalized.store import NormalizedNewsStore
    from src.news_normalized.writer import write_news_batch
    from src.news_normalized.models import WriterBudget
    class Provider:
        source = "ibkr"
        def fetch_articles(self, *args):
            raise RuntimeError("ibkr_news_subscription_denied")
    conn = sqlite3.connect(":memory:")
    result = write_news_batch(NormalizedNewsStore(conn), Provider(), ["AAPL"], WriterBudget(10, 10), audit_partial_as_failed=True)
    assert result.status == "failed"
    assert result.fresh_status == "failed"
    conn.close()
