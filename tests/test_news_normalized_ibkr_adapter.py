from contextlib import contextmanager, nullcontext
from datetime import datetime
import logging
import sqlite3
import traceback
from types import SimpleNamespace

import pytest

import data_sources.ibkr_source as ibkr_source
from data_sources.ibkr_source import (
    IBKRDataSource,
    IBKRNewsArticleUnavailable,
    RequestError,
)
from src.news_normalized.ibkr_adapter import IBKRHeadline, IBKRNormalizedProvider
from src.news_normalized.models import (
    ArticleCandidate,
    BodyStatus,
    WriterBudget,
)
from src.news_normalized.store import NormalizedNewsStore
from src.news_normalized.writer import write_news_batch


class FakeGateway:
    def __init__(self):
        self.headlines = {}
        self.bodies = {}
        self.body_errors = {}
        self.body_calls = []

    def fetch_headlines(self, ticker, since_iso):
        return list(self.headlines.get(ticker, ()))

    def fetch_news_article_body_strict(self, provider_code, article_id):
        self.body_calls.append((provider_code, article_id))
        error = self.body_errors.pop((provider_code, article_id), None)
        if error:
            raise error
        return self.bodies.get((provider_code, article_id))


def test_ibkr_news_unavailable_exception_is_public():
    assert hasattr(ibkr_source, "IBKRNewsArticleUnavailable")


class BodyClient:
    def __init__(self, result=None, error=None, raise_request_errors=False):
        self.result = result
        self.error = error
        self.RaiseRequestErrors = raise_request_errors
        self.setting_seen = []

    def reqNewsArticle(self, provider_code, article_id):
        self.setting_seen.append(self.RaiseRequestErrors)
        if self.error is not None:
            raise self.error
        return self.result

    def disconnect(self):
        pass


class NewsProviderClient(BodyClient):
    def __init__(self, *, providers=None, error=None):
        super().__init__()
        self.providers = list(providers or ())
        self.provider_error = error
        self.provider_calls = 0

    def reqNewsProviders(self):
        self.provider_calls += 1
        if self.provider_error is not None:
            raise self.provider_error
        return self.providers


class HistoricalNewsClient(BodyClient):
    def __init__(self, *, headlines=(), has_more=None):
        super().__init__()
        self.headlines = list(headlines)
        self.has_more = has_more
        self.end_calls = []
        self.request_calls = []
        from ib_insync.wrapper import Wrapper
        self.wrapper = Wrapper(self)
        self.client = SimpleNamespace(getReqId=lambda: 41, reqHistoricalNews=self.send_history)
        original_end = self.wrapper.historicalNewsEnd

        def historical_news_end(req_id, has_more):
            self.end_calls.append((req_id, has_more))
            original_end(req_id, has_more)

        self.wrapper.historicalNewsEnd = historical_news_end

    def send_history(self, req_id, con_id, providers, start, end, total_results, options):
        self.request_calls.append(
            (con_id, providers, start, end, total_results)
        )
        self.wrapper._results[req_id].extend(self.headlines)
        if self.has_more is not None:
            self.wrapper.historicalNewsEnd(req_id, self.has_more)
        else:
            self.wrapper._futures[req_id].set_result(self.headlines)


def body_source(client):
    source = IBKRDataSource(host="offline", client_id=778)
    source._ib = client
    source._ensure_connected = lambda: None
    source._rate_limit_wait = lambda: None
    return source


def test_ibkr_strict_news_provider_discovery_distinguishes_empty_from_failure():
    empty = NewsProviderClient(providers=[])

    assert body_source(empty).get_news_providers_strict() == []
    assert empty.provider_calls == 1

    error = RuntimeError("provider list unavailable")
    failed = NewsProviderClient(error=error)
    with pytest.raises(RuntimeError) as caught:
        body_source(failed).get_news_providers_strict()

    assert caught.value is error
    assert failed.provider_calls == 1


def test_ibkr_compat_news_provider_discovery_still_returns_empty_on_failure():
    client = NewsProviderClient(error=RuntimeError("provider list unavailable"))

    assert body_source(client).get_news_providers() == []
    assert client.provider_calls == 1


def test_ibkr_historical_news_page_preserves_has_more_and_restores_callback():
    from data_sources.ibkr_source import IBKRNewsPage

    row = SimpleNamespace(
        headline="Headline",
        providerCode="DJ-N",
        articleId="DJ-N$one",
        time=datetime(2026, 8, 12, 10, 0),
    )
    client = HistoricalNewsClient(headlines=[row], has_more=True)
    original_callback = client.wrapper.historicalNewsEnd
    source = body_source(client)

    page = source._fetch_news_page(
        123,
        "DJ-N",
        datetime(2026, 8, 11),
        datetime(2026, 8, 12, 23, 59),
        "AAPL",
    )

    assert isinstance(page, IBKRNewsPage) and page.has_more is True and page.error_code is None
    assert page.request_evidence["wire_date_mode"] == "compact"
    assert [article.title for article in page.articles] == ["Headline"]
    assert client.end_calls == [(41, True)]
    assert client.wrapper.historicalNewsEnd is original_callback
    assert client.request_calls == [
        (123, "DJ-N", "20260811 00:00:00", "20260812 23:59:00", 300)
    ]


def test_ibkr_historical_news_page_reports_unknown_when_end_callback_is_absent():
    client = HistoricalNewsClient(has_more=None)
    original_callback = client.wrapper.historicalNewsEnd

    page = body_source(client)._fetch_news_page(
        123,
        "DJ-N",
        datetime(2026, 8, 11),
        datetime(2026, 8, 12),
        "AAPL",
    )

    assert page.articles == ()
    assert page.has_more is None
    assert client.wrapper.historicalNewsEnd is original_callback


def test_ibkr_historical_news_page_restores_inherited_wrapper_callback_shape():
    from ib_insync.wrapper import Wrapper
    class InheritedWrapper(Wrapper):
        def __init__(self, ib):
            super().__init__(ib)
            self.end_calls = []

        def historicalNewsEnd(self, req_id, has_more):
            self.end_calls.append((req_id, has_more))
            super().historicalNewsEnd(req_id, has_more)

    client = HistoricalNewsClient(has_more=False)
    client.wrapper = InheritedWrapper(client)

    page = body_source(client)._fetch_news_page(
        123,
        "DJ-N",
        datetime(2026, 8, 11),
        datetime(2026, 8, 12),
        "AAPL",
    )

    assert page.has_more is False
    assert client.wrapper.end_calls == [(41, False)]
    assert "historicalNewsEnd" not in client.wrapper.__dict__


@pytest.mark.parametrize(
    ("result", "expected"),
    [(None, None), (SimpleNamespace(articleText="text"), "text")],
)
def test_ibkr_strict_body_scopes_request_errors_and_restores_on_success(
    result, expected
):
    client = BodyClient(result=result, raise_request_errors=False)

    assert (
        body_source(client).fetch_news_article_body_strict("DJ-N", "id")
        == expected
    )
    assert client.setting_seen == [True]
    assert client.RaiseRequestErrors is False


def test_ibkr_strict_body_translates_10172_without_leaking_provider_message():
    secret = "licensed provider payload"
    client = BodyClient(error=RequestError(4, 10172, secret))

    with pytest.raises(IBKRNewsArticleUnavailable) as caught:
        body_source(client).fetch_news_article_body_strict("DJ-N", "id")

    rendered = "".join(
        traceback.format_exception(
            type(caught.value), caught.value, caught.value.__traceback__
        )
    )
    assert caught.value.error_code == 10172
    assert secret not in str(caught.value)
    assert secret not in rendered
    assert caught.value.__suppress_context__ is True
    assert client.RaiseRequestErrors is False


def test_ibkr_strict_body_reraises_other_request_errors_and_restores():
    error = RequestError(5, 321, "other")
    client = BodyClient(error=error, raise_request_errors=True)

    with pytest.raises(RequestError) as caught:
        body_source(client).fetch_news_article_body_strict("DJ-N", "id")

    assert caught.value is error
    assert client.setting_seen == [True]
    assert client.RaiseRequestErrors is True


def test_ibkr_strict_body_restores_after_transport_error():
    client = BodyClient(error=TimeoutError("timeout"))

    with pytest.raises(TimeoutError):
        body_source(client).fetch_news_article_body_strict("DJ-N", "id")

    assert client.setting_seen == [True]
    assert client.RaiseRequestErrors is False


def test_ibkr_wrapper_filter_suppresses_raw_10172_message():
    secret = "licensed provider payload"
    record = logging.LogRecord(
        "ib_insync.wrapper",
        logging.ERROR,
        __file__,
        1,
        f"Error 10172, reqId 4: {secret}",
        (),
        None,
    )
    error_filter = IBKRDataSource._IbErrorFilter(
        IBKRDataSource._SUPPRESSED_ERROR_CODES
    )

    assert error_filter.filter(record) is False


def test_ibkr_error_handler_sanitizes_10172_message(caplog):
    secret = "licensed provider payload"
    source = IBKRDataSource.__new__(IBKRDataSource)
    source._ib = None
    source._connected = False

    with caplog.at_level(logging.DEBUG, logger="data_sources.ibkr_source"):
        source._on_ib_error(4, 10172, secret, None)

    assert "10172" in caplog.text
    assert "reqId 4" in caplog.text
    assert secret not in caplog.text


def headline(article_id, ticker):
    return IBKRHeadline(
        article_id=article_id,
        provider_code="DJ-N",
        title="Shared story",
        published_at="2026-06-27T10:00:00Z",
        observed_at="2026-06-27T10:01:00Z",
        ticker=ticker,
    )


def candidate(article_id="DJ-N$2"):
    return ArticleCandidate(
        source="ibkr",
        provider_article_id=article_id,
        title="Story",
        publisher="DJ-N",
        published_at="2026-06-27T10:00:00Z",
        primary_ticker="AAPL",
    )


def test_ibkr_adapter_fetches_one_body_for_article_seen_through_many_tickers(
    monkeypatch,
):
    gateway = FakeGateway()
    gateway.headlines = {
        "AAPL": [headline("DJ-N$1", "AAPL")],
        "MSFT": [headline("DJ-N$1", "MSFT")],
    }
    gateway.bodies[("DJ-N", "DJ-N$1")] = "<p>body</p>"
    lock_entries = []

    @contextmanager
    def counting_lock():
        lock_entries.append("enter")
        yield

    monkeypatch.setattr(
        "src.news_normalized.ibkr_adapter.ibkr_gateway_lock", counting_lock
    )
    conn = sqlite3.connect(":memory:")
    store = NormalizedNewsStore(conn)

    result = write_news_batch(
        store,
        IBKRNormalizedProvider(gateway),
        ["AAPL", "MSFT"],
        WriterBudget(10, 10),
    )

    assert lock_entries == ["enter"]
    assert gateway.body_calls == [("DJ-N", "DJ-N$1")]
    assert result.articles_inserted == 1
    assert conn.execute("SELECT COUNT(*) FROM news_article_tickers").fetchone()[0] == 2
    assert conn.execute("SELECT content_kind FROM news_articles").fetchone()[0] == "full_text"
    conn.close()


def test_ibkr_incomplete_headline_window_persists_page_and_marks_batch_partial():
    from src.news_normalized.ibkr_runtime import IBKRNewsCoverageIncomplete

    class IncompleteGateway(FakeGateway):
        def fetch_headlines(self, ticker, since_iso):
            yield headline("DJ-N$partial", ticker)
            raise IBKRNewsCoverageIncomplete("ibkr_news_window_incomplete")

    conn = sqlite3.connect(":memory:")
    store = NormalizedNewsStore(conn)

    result = write_news_batch(
        store,
        IBKRNormalizedProvider(IncompleteGateway(), acquire_gateway_lock=False),
        ["AAPL"],
        WriterBudget(10, 0),
    )

    assert result.status == "partial"
    assert result.fresh_status == "partial"
    assert result.articles_inserted == 1
    assert result.errors == {"AAPL": "ibkr_news_window_incomplete"}
    assert conn.execute("SELECT COUNT(*) FROM news_articles").fetchone()[0] == 1
    conn.close()


def test_ibkr_adapter_lock_can_be_skipped_when_parent_holds_gateway_lock(
    monkeypatch,
):
    gateway = FakeGateway()
    lock_entries = []

    @contextmanager
    def forbidden_lock():
        lock_entries.append("enter")
        raise AssertionError("scheduler child must not re-acquire gateway lock")
        yield

    monkeypatch.setattr(
        "src.news_normalized.ibkr_adapter.ibkr_gateway_lock", forbidden_lock
    )

    provider = IBKRNormalizedProvider(gateway, acquire_gateway_lock=False)
    operation = provider.operation()

    assert isinstance(operation, nullcontext)
    with operation:
        pass
    assert lock_entries == []


def test_ibkr_adapter_lock_is_acquired_by_default(monkeypatch):
    gateway = FakeGateway()
    lock_events = []

    @contextmanager
    def recording_lock():
        lock_events.append("enter")
        yield
        lock_events.append("exit")

    monkeypatch.setattr(
        "src.news_normalized.ibkr_adapter.ibkr_gateway_lock", recording_lock
    )

    with IBKRNormalizedProvider(gateway).operation():
        lock_events.append("body")

    assert lock_events == ["enter", "body", "exit"]


def test_ibkr_failed_body_is_retryable_and_not_cached():
    gateway = FakeGateway()
    key = ("DJ-N", "DJ-N$2")
    gateway.body_errors[key] = TimeoutError("timeout")
    provider = IBKRNormalizedProvider(gateway)

    first = provider.fetch_body(candidate())
    gateway.bodies[key] = "recovered"
    second = provider.fetch_body(candidate())

    assert first.status is BodyStatus.FAILED
    assert "timeout" in first.error
    assert second.status is BodyStatus.FETCHED
    assert gateway.body_calls == [key, key]


def test_ibkr_successful_empty_response_is_terminal_empty():
    provider = IBKRNormalizedProvider(FakeGateway())

    body = provider.fetch_body(candidate())

    assert body.status is BodyStatus.EMPTY
    assert body.raw_body is None


def test_ibkr_unavailable_body_is_failed_and_sanitized():
    gateway = FakeGateway()
    key = ("DJ-N", "DJ-N$2")
    unavailable = IBKRNewsArticleUnavailable(10172)
    unavailable.args = ("licensed provider payload",)
    gateway.body_errors[key] = unavailable

    body = IBKRNormalizedProvider(gateway).fetch_body(candidate())

    assert body.status is BodyStatus.FAILED
    assert body.error == "IBKR news article unavailable (10172)"
    assert body.error_code == 10172
    assert body.raw_body is None


def test_ibkr_strict_body_method_propagates_but_compatibility_method_catches():
    source = body_source(BodyClient(error=TimeoutError("gateway timeout")))

    with pytest.raises(TimeoutError):
        source.fetch_news_article_body_strict("DJ-N", "DJ-N$2")
    assert source.fetch_news_article_body("DJ-N", "DJ-N$2") is None
