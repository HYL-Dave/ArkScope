"""Runtime IBKR gateway adapter for isolated normalized-news workers."""

from __future__ import annotations

from datetime import date, datetime, timezone
from contextlib import nullcontext
import re
import math
from statistics import median
import time
from typing import Any, Optional

from src import news_collection_policy

from .ibkr_adapter import IBKRHeadline
from .ibkr_settings import IBKRNewsSettings, PROVIDER_CODE
from .ibkr_diagnostics import REASONS, sanitize_news_requests


_ARTICLE_ID_RE = re.compile(r"^\[Article ID:\s*([^\]\s]+)\]$")


class IBKRNewsBudget:
    """One monotonic deadline; reserve later headlines only for optional work."""

    def __init__(self, deadline, *, headline_timeout_seconds=30, request_spacing_seconds=.5):
        self.deadline = deadline
        self.clock = time.monotonic
        self.headline_timeout_seconds = headline_timeout_seconds
        self.request_spacing_seconds = request_spacing_seconds
        self.remaining_tickers = 0

    def set_remaining_tickers(self, count):
        self.remaining_tickers = max(0, count)

    def remaining_seconds(self):
        return max(0, self.deadline - self.clock())

    def allow_primary(self, seconds):
        return self.clock() < self.deadline - 5

    def allow_optional(self, seconds):
        return self.optional_deadline() - self.clock() >= seconds

    def optional_deadline(self):
        return self.deadline - self.remaining_tickers * (self.headline_timeout_seconds + self.request_spacing_seconds) - 5


class IBKRNewsCoverageIncomplete(RuntimeError):
    """The provider page could not prove coverage back to the local cursor."""

    def __init__(self, error_code: str):
        self.error_code = error_code
        super().__init__(error_code)


def _iso_timestamp(value: Any) -> str:
    if isinstance(value, datetime):
        parsed = value
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    return str(value or "")


def _date_from_cursor(since_iso: Optional[str]) -> Optional[date]:
    if not since_iso:
        return None
    value = since_iso.strip()
    parseable = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        return datetime.fromisoformat(parseable).date()
    except ValueError:
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None


def _datetime_from_value(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        parsed = value
    else:
        text = str(value or "").strip()
        if not text:
            return None
        parseable = text[:-1] + "+00:00" if text.endswith("Z") else text
        try:
            parsed = datetime.fromisoformat(parseable)
        except ValueError:
            return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _page_covers_since(page: Any, coverage_start: Optional[datetime]) -> bool:
    if page.has_more is False:
        return True
    if page.has_more is not True or coverage_start is None:
        return False
    published = tuple(
        parsed
        for article in page.articles or ()
        if (parsed := _datetime_from_value(
            getattr(article, "published_date", None)
        )) is not None
    )
    # A truncated page grouped by feed is not a globally ordered newest-N page.
    # Its single oldest row cannot establish coverage for the other feeds.
    return (bool(published) and len(published) == len(page.articles)
            and all(newer >= older for newer, older in zip(published, published[1:]))
            and published[-1] <= coverage_start)


def _dedupe_articles(articles: list[Any]) -> list[Any]:
    unique: dict[tuple[str, str], Any] = {}
    for article in articles:
        provider_code = str(getattr(article, "source", "") or "").strip()
        description = str(getattr(article, "description", "") or "")
        provider_id = extract_provider_article_id(description, provider_code)
        unique.setdefault((provider_code, provider_id), article)
    return sorted(unique.values(), key=lambda article: (
        _datetime_from_value(getattr(article, "published_date", None))
        or datetime.min.replace(tzinfo=timezone.utc)
    ), reverse=True)


def extract_provider_article_id(description: str, provider_code: str) -> str:
    """Extract and validate the IBKR provider article ID from the headline marker."""
    provider = (provider_code or "").strip()
    match = _ARTICLE_ID_RE.match(description or "")
    if not provider or not match:
        raise ValueError("malformed IBKR article ID")
    article_id = match.group(1).strip()
    if not article_id.startswith(f"{provider}$") or len(article_id) <= len(provider) + 1:
        raise ValueError("malformed IBKR article ID")
    return article_id


class IBKRRuntimeGateway:
    """Small adapter around one ``IBKRDataSource`` with deterministic cleanup."""

    def __init__(self, source, *, settings=None, budget=None, progress_cb=None, allowed_tickers=None):
        self.source = source
        self.allowed_tickers = frozenset(allowed_tickers) if allowed_tickers is not None else None
        self.settings = settings or IBKRNewsSettings()
        self.budget = budget or IBKRNewsBudget(
            time.monotonic() + self.settings.job_timeout_seconds,
            headline_timeout_seconds=self.settings.headline_timeout_seconds,
            request_spacing_seconds=self.settings.request_spacing_seconds,
        )
        configure = getattr(source, "configure_news_requests", None)
        if callable(configure):
            configure(deadline=self.budget.deadline - 5,
                      headline_timeout_seconds=self.settings.headline_timeout_seconds,
                      body_timeout_seconds=self.settings.body_timeout_seconds,
                      request_spacing_seconds=self.settings.request_spacing_seconds)
        self.progress_cb = progress_cb
        self.started_at = self.budget.clock()
        self.stage = "startup"
        self.current_ticker = None
        self._outcomes = {}
        self._tickers = {}
        self._feeds = {}
        self._combined = {}
        self._latencies = {}
        self._failures = []
        self._omitted = 0
        self._requested = set()
        self._committed = {}
        self._counts_complete = False
        self._provider_codes: frozenset[str] | None = None
        self._headline_pages_requested = 0
        self._headline_saturated_tickers = 0
        self._headline_incomplete_tickers = 0
        if callable(configure):
            source._news_progress = lambda stage, ticker=None: self._progress(stage, ticker=ticker or self.current_ticker)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    def close(self) -> None:
        disconnect = getattr(self.source, "disconnect", None)
        if callable(disconnect):
            disconnect()

    def discover_news_provider_codes(self) -> frozenset[str]:
        self._progress("discovery")
        rows = self.source.get_news_providers_strict()
        self._provider_codes = frozenset(
            code
            for row in rows
            if (code := str(row.get("code", "")).strip().upper())
            and PROVIDER_CODE.fullmatch(code)
        )
        return self._provider_codes

    def selected_provider_codes(self):
        return frozenset(self.settings.provider_codes) if self.settings.provider_codes is not None else self._provider_codes

    def _progress(self, stage, *, ticker=None, providers=()):
        self.stage = stage
        self.current_ticker = ticker
        if self.progress_cb:
            self.progress_cb({"version": 1, "stage": stage, "ticker": ticker,
                              "requested_providers": list(providers),
                              "elapsed_seconds": max(0, self.budget.clock() - self.started_at),
                              "attempts": self._outcomes.get("attempts", 0),
                              "committed_counts": dict(self._committed), "counts_complete": False})

    def acknowledge(self, counts):
        self._committed = dict(counts)
        self._progress("commit", ticker=self.current_ticker)

    def _failure(self, stage, reason, ticker, codes, seconds, ibkr_code=None):
        if len(self._failures) < 25:
            self._failures.append({"stage": stage, "reason": reason if reason in REASONS else "ibkr_news_request_failed",
                                   "ticker": ticker, "providers": list(codes), "elapsed_seconds": round(seconds, 3),
                                   "attempts": 1, "ibkr_code": ibkr_code})
        else:
            self._omitted += 1

    def _record(self, ticker, codes, *, reason=None, seconds=0, rows=0, body=False, evidence=None):
        key = "timeout" if reason and "timeout" in reason else "denied" if reason == "ibkr_news_subscription_denied" else "failed" if reason else "completed" if rows or body else "empty"
        self._outcomes["attempts"] = self._outcomes.get("attempts", 0) + 1
        self._outcomes[key] = self._outcomes.get(key, 0) + 1
        if body:
            group = self._feeds.setdefault(codes[0], {"provider": codes[0]})
            key = "body_timeout" if key == "timeout" else "body_denied" if key == "denied" else "body_completed" if not reason else "failed"
        elif len(codes) == 1:
            group = self._feeds.setdefault(codes[0], {"provider": codes[0]})
        else:
            group = self._combined.setdefault(tuple(codes), {"providers": list(codes)})
        group[key] = group.get(key, 0) + 1
        group["attempts"] = group.get("attempts", 0) + 1
        if ticker:
            tick = self._tickers.setdefault(ticker, {"ticker": ticker})
            field = "body_seconds" if body else "headline_seconds"
            tick[field] = round(tick.get(field, 0) + seconds, 3)
            tick["attempts"] = tick.get("attempts", 0) + 1
            if not body:
                tick["returned_rows"] = tick.get("returned_rows", 0) + rows
            if evidence:
                for field in ("qualification_seconds", "pacing_seconds"):
                    tick[field] = round(tick.get(field, 0) + evidence.get(field, 0), 3)
                for field in ("query_start", "query_end", "observed_min", "observed_max", "wire_date_mode", "malformed_count", "out_of_window_count", "before_cursor_count", "requested_results"):
                    if field in evidence:
                        tick[field] = evidence[field]
        if reason:
            self._failure("body" if body else "headlines", reason, ticker, codes, seconds,
                          (evidence or {}).get("ibkr_code"))
        elif not body:
            self._latencies.setdefault(tuple(codes), []).append(seconds)

    def news_requests(self, *, deferred=None):
        for codes, samples in self._latencies.items():
            group = self._feeds[codes[0]] if len(codes) == 1 else self._combined[codes]
            ordered = sorted(samples)
            group.update(samples=len(ordered), median_seconds=round(median(ordered), 3),
                         p95_seconds=round(ordered[max(0, math.ceil(len(ordered)*.95)-1)], 3), max_seconds=round(ordered[-1], 3))
        selected = self.selected_provider_codes() or ()
        for code in self._provider_codes or ():
            if code not in self._requested:
                self._feeds.setdefault(code, {"provider": code, "not_requested": 1})
        return sanitize_news_requests({
            "version": 1, "stage": self.stage, "observed_at": datetime.now(timezone.utc).isoformat(),
            "coverage": "incomplete" if self._headline_incomplete_tickers or (deferred or {}).get("tickers", 0) else "verified" if self._counts_complete and self._tickers and all(row.get("coverage") == "verified" for row in self._tickers.values()) else "unverified",
            "elapsed_seconds": round(max(0, self.budget.clock() - self.started_at), 3),
            "counts_complete": self._counts_complete, "attempts": self._outcomes.get("attempts", 0),
            "outcomes": self._outcomes, "committed_counts": self._committed,
            "deferred": deferred or {},
            "discovered_providers": sorted(self._provider_codes or ()), "selected_providers": sorted(selected),
            "requested_providers": sorted(self._requested), "tickers": list(self._tickers.values()),
            "providers": list(self._feeds.values()), "combined_requests": list(self._combined.values()),
            "failures": self._failures, "omitted_failure_count": self._omitted,
        }, allowed_tickers=self.allowed_tickers if self.allowed_tickers is not None else self._tickers)

    def _pause_retry(self, seconds):
        if not self.budget.allow_optional(seconds + self.settings.retry_delay_seconds):
            return False
        self._progress("retry", ticker=self.current_ticker)
        if self.settings.retry_delay_seconds:
            time.sleep(self.settings.retry_delay_seconds)
        self._outcomes["retries"] = self._outcomes.get("retries", 0) + 1
        return True

    @staticmethod
    def _coverage_error(page, start):
        if getattr(page, "error_code", None):
            return page.error_code
        if (getattr(page, "request_evidence", None) or {}).get("range_unverified"):
            return "ibkr_news_range_unverified"
        if page.has_more is None:
            return "ibkr_news_completion_unknown"
        if not _page_covers_since(page, start):
            return "ibkr_news_window_incomplete"
        return None

    def _page(self, ticker, codes, start, end, *, optional=False, total_results=None):
        from data_sources.ibkr_news_requests import IBKRNewsRequestError
        from data_sources.ibkr_source import IBKRNewsPage
        rows = []
        total_results = self.settings.headline_initial_results if total_results is None else total_results
        for attempt in range(self.settings.request_retry_count + 1):
            optional_attempt = optional or attempt > 0
            if not self.budget.allow_primary(self.settings.headline_timeout_seconds):
                return IBKRNewsPage(tuple(rows), None, "ibkr_news_job_timeout")
            if optional_attempt and not self.budget.allow_optional(self.settings.headline_timeout_seconds):
                return IBKRNewsPage(tuple(rows), None, "ibkr_news_budget_deferred")
            self._requested.update(codes)
            self._progress("headlines", ticker=ticker, providers=codes)
            before = self.budget.clock()
            self._headline_pages_requested += 1
            try:
                with self._attempt_scope(optional_attempt):
                    page = self.source.fetch_news_page_strict(ticker, start_dt=start, end_dt=end,
                                                             providers="+".join(codes) if self._provider_codes is not None else None,
                                                             total_results=total_results)
            except IBKRNewsRequestError as exc:
                page = IBKRNewsPage((), None, exc.reason, {"ibkr_code": exc.code})
            except (ConnectionError, OSError):
                page = IBKRNewsPage((), None, "ibkr_news_transport_failed")
            # The source may return its attempt deadline as a page or an exception.
            # An optional deadline does not exhaust later tickers' primary budget.
            if optional_attempt and page.error_code == "ibkr_news_job_timeout" and self.budget.allow_primary(0):
                page = IBKRNewsPage(page.articles, page.has_more, "ibkr_news_budget_deferred", page.request_evidence)
            elapsed = max(0, self.budget.clock() - before)
            evidence = getattr(page, "request_evidence", None) or {}
            measured = evidence.get("elapsed_seconds")
            if isinstance(measured, (int, float)) and not isinstance(measured, bool) and math.isfinite(measured) and measured >= 0:
                elapsed = measured
            reason = self._coverage_error(page, start)
            self._record(ticker, codes, reason=reason, seconds=elapsed,
                         rows=evidence.get("returned_rows", len(page.articles)), evidence=evidence)
            rows.extend(page.articles)
            if reason not in {"ibkr_news_request_timeout", "ibkr_news_transport_failed"} or attempt >= self.settings.request_retry_count or not self._pause_retry(self.settings.headline_timeout_seconds):
                return IBKRNewsPage(tuple(self._unique_articles(ticker, rows)), page.has_more, reason, evidence)
        raise AssertionError("unreachable")

    def _unique_articles(self, ticker, articles):
        unique = _dedupe_articles(articles)
        tick = self._tickers.setdefault(ticker, {"ticker": ticker})
        tick["duplicate_rows_skipped"] = tick.get("duplicate_rows_skipped", 0) + len(articles) - len(unique)
        return unique

    def _covering_page(self, ticker, codes, start, end, *, optional=False):
        from data_sources.ibkr_source import IBKRNewsPage

        page = self._page(ticker, codes, start, end, optional=optional)
        if page.error_code != "ibkr_news_window_incomplete" or self.settings.headline_initial_results == 300:
            return page
        # Expanding fresh coverage is ordinary work, not an optional retry.
        expanded = self._page(ticker, codes, start, end, optional=optional, total_results=300)
        articles = self._unique_articles(ticker, list(page.articles) + list(expanded.articles))
        return IBKRNewsPage(tuple(articles), expanded.has_more, expanded.error_code, expanded.request_evidence)

    def _attempt_scope(self, optional):
        constrain = getattr(self.source, "news_attempt_deadline", None)
        return constrain(self.budget.optional_deadline()) if optional and callable(constrain) else nullcontext()

    def headline_coverage_counts(self) -> dict[str, int]:
        return {
            "headline_pages_requested": self._headline_pages_requested,
            "headline_saturated_tickers": self._headline_saturated_tickers,
            "headline_incomplete_tickers": self._headline_incomplete_tickers,
        }

    def fetch_headlines(self, ticker: str, since_iso: Optional[str]):
        start_date = _date_from_cursor(since_iso)
        coverage_start: Optional[datetime] = None
        coverage_error: Optional[str] = None
        if self._provider_codes == frozenset():
            self._headline_incomplete_tickers += 1
            self._tickers.setdefault(ticker, {"ticker": ticker})["coverage"] = "incomplete"
            raise IBKRNewsCoverageIncomplete("ibkr_news_provider_unavailable")
        elif callable(getattr(self.source, "fetch_news_page_strict", None)):
            now = datetime.now(timezone.utc)
            coverage_start = _datetime_from_value(since_iso) or (
                now - news_collection_policy.INITIAL_NEWS_LOOKBACK
            )
            selected = self.selected_provider_codes()
            provider_codes = tuple(sorted(frozenset(selected or ()) & self._provider_codes)) if self._provider_codes is not None else ()
            if self._provider_codes is not None and not provider_codes:
                self._headline_incomplete_tickers += 1
                self._tickers.setdefault(ticker, {"ticker": ticker})["coverage"] = "incomplete"
                raise IBKRNewsCoverageIncomplete("ibkr_news_provider_unavailable")
            page = self._covering_page(ticker, provider_codes, coverage_start, now)
            articles = list(page.articles)
            if page.has_more is True:
                self._headline_saturated_tickers += 1
            coverage_error = self._coverage_error(page, coverage_start)
            if coverage_error in {"ibkr_news_request_timeout", "ibkr_news_completion_unknown", "ibkr_news_subscription_denied", "ibkr_news_window_incomplete"} and len(provider_codes) > 1:
                provider_pages = []
                for provider_code in provider_codes:
                    provider_page = self._covering_page(ticker, (provider_code,), coverage_start, now, optional=True)
                    provider_pages.append(provider_page)
                    articles.extend(provider_page.articles)
                articles = self._unique_articles(ticker, articles)
                request_errors = [code for page in provider_pages if (code := self._coverage_error(page, coverage_start))]
                if request_errors:
                    coverage_error = "ibkr_news_provider_window_incomplete" if request_errors[0] == "ibkr_news_window_incomplete" else request_errors[0]
                elif any(page.has_more is None for page in provider_pages):
                    coverage_error = "ibkr_news_completion_unknown"
                elif all(
                    _page_covers_since(provider_page, coverage_start)
                    for provider_page in provider_pages
                ):
                    coverage_error = None
                else:
                    coverage_error = "ibkr_news_provider_window_incomplete"
            if selected and self._provider_codes is not None and not selected <= self._provider_codes:
                coverage_error = coverage_error or "ibkr_news_provider_unavailable"
        else:
            kwargs = {
                "start_date": start_date,
                "end_date": date.today(),
            }
            if self._provider_codes is not None:
                kwargs["providers"] = "+".join(sorted(self._provider_codes))
            articles = self.source.fetch_news([ticker], **kwargs)
        self._tickers.setdefault(ticker, {"ticker": ticker})["coverage"] = (
            "unverified" if coverage_error == "ibkr_news_range_unverified" else "incomplete" if coverage_error else "verified"
        )
        tick = self._tickers[ticker]
        tick["older_rows_skipped"] = 0
        for article in articles or ():
            published = _datetime_from_value(getattr(article, "published_date", None))
            if coverage_start is not None and published is not None and published < coverage_start:
                tick["older_rows_skipped"] += 1
                continue
            provider_code = str(getattr(article, "source", "") or "").strip()
            provider_id = extract_provider_article_id(
                str(getattr(article, "description", "") or ""),
                provider_code,
            )
            observed_ticker = str(getattr(article, "ticker", "") or ticker).strip().upper()
            yield IBKRHeadline(
                article_id=provider_id,
                provider_code=provider_code,
                title=str(getattr(article, "title", "") or ""),
                published_at=_iso_timestamp(getattr(article, "published_date", "")),
                observed_at=datetime.now(timezone.utc).isoformat(),
                ticker=observed_ticker or ticker,
            )

        if coverage_error is not None:
            self._headline_incomplete_tickers += 1
            raise IBKRNewsCoverageIncomplete(coverage_error)

    def fetch_news_article_body_strict(
        self, provider_code: str, article_id: str
    ) -> Optional[str]:
        extract_provider_article_id(f"[Article ID: {article_id}]", provider_code)
        from data_sources.ibkr_news_requests import IBKRNewsRequestError
        if not self.budget.allow_primary(self.settings.body_timeout_seconds):
            raise IBKRNewsRequestError("ibkr_news_budget_deferred")
        for attempt in range(self.settings.request_retry_count + 1):
            self._progress("body", ticker=self.current_ticker, providers=(provider_code,))
            before = self.budget.clock()
            try:
                with self._attempt_scope(attempt > 0):
                    result = self.source.fetch_news_article_body_strict(provider_code, article_id)
            except Exception as exc:
                reason = getattr(exc, "reason", None) or (
                    "ibkr_news_body_unavailable" if type(exc).__name__ == "IBKRNewsArticleUnavailable" else "ibkr_news_request_failed"
                )
                if attempt > 0 and reason == "ibkr_news_job_timeout" and self.budget.allow_primary(0):
                    exc = IBKRNewsRequestError("ibkr_news_budget_deferred")
                    reason = exc.reason
                self._record(self.current_ticker, (provider_code,), reason=reason, seconds=max(0, self.budget.clock() - before), body=True)
                if reason in {"ibkr_news_body_timeout", "ibkr_news_transport_failed"} and attempt < self.settings.request_retry_count and self._pause_retry(self.settings.body_timeout_seconds):
                    continue
                raise exc
            self._record(self.current_ticker, (provider_code,), seconds=max(0, self.budget.clock() - before), body=True, rows=int(bool(result)))
            return result
