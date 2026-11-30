"""Finite, connection-owned news waits for the pinned ib_insync wrapper."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

from ib_insync import IB
from ib_insync.objects import HistoricalNews
from ib_insync.util import parseIBDatetime


class IBKRNewsRequestError(RuntimeError):
    def __init__(self, reason: str, code: int | None = None):
        self.reason = reason
        self.code = code
        super().__init__(reason)


@dataclass(frozen=True)
class NewsRequestResult:
    rows: tuple[HistoricalNews, ...]
    has_more: bool | None
    error_code: str | None
    ibkr_error_code: int | None
    elapsed_seconds: float
    malformed_count: int = 0


class IBKRNewsRequestSession:
    def __init__(self, ib: IB, *, deadline: float, request_spacing_seconds: float):
        self.ib = ib
        self.deadline = deadline
        self.spacing_seconds = request_spacing_seconds
        self.last_sent_at = 0.0
        self.last_pacing_seconds = 0.0
        self.active: dict[int, str] = {}
        self.retired: set[int] = set()
        self.ends: dict[int, bool] = {}
        self.malformed: dict[int, int] = {}
        self._saved = {}
        for name in ("historicalNews", "historicalNewsEnd", "newsArticle", "error"):
            self._saved[name] = (name in ib.wrapper.__dict__, getattr(ib.wrapper, name))
        ib.wrapper.historicalNews = self._row
        ib.wrapper.historicalNewsEnd = self._end
        ib.wrapper.newsArticle = self._body
        ib.wrapper.error = self._error

    def _row(self, req_id, *args):
        if self.active.get(req_id) == "headlines":
            try:
                parseIBDatetime(args[0])
            except (ValueError, TypeError, AttributeError, IndexError, KeyError, OverflowError, OSError):
                self.malformed[req_id] = self.malformed.get(req_id, 0) + 1
                return
            self._saved["historicalNews"][1](req_id, *args)

    def _end(self, req_id, has_more):
        if self.active.get(req_id) == "headlines":
            self.ends[req_id] = bool(has_more)
            self._saved["historicalNewsEnd"][1](req_id, has_more)

    def _body(self, req_id, *args):
        if self.active.get(req_id) == "body":
            self._saved["newsArticle"][1](req_id, *args)

    def _error(self, req_id, code, message, *args):
        if req_id in self.retired:
            return
        kind = self.active.get(req_id)
        if kind is None:
            return self._saved["error"][1](req_id, code, message, *args)
        if kind == "body" and code == 10172:
            reason = "ibkr_news_body_unavailable"
        elif code == 321 and "not subscribed for" in message.lower():
            reason = "ibkr_news_subscription_denied"
        else:
            reason = "ibkr_news_request_failed"
        self.ib.wrapper._endReq(req_id, IBKRNewsRequestError(reason, int(code)), success=False)

    def _retire(self, req_id):
        self.active.pop(req_id, None)
        self.ends.pop(req_id, None)
        self.malformed.pop(req_id, None)
        self.retired.add(req_id)
        future = self.ib.wrapper._futures.pop(req_id, None)
        if future is not None and not future.done():
            future.cancel()
        self.ib.wrapper._results.pop(req_id, None)
        self.ib.wrapper._reqId2Contract.pop(req_id, None)

    async def wait(self, awaitable, *, timeout_seconds: float | None = None):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            if asyncio.isfuture(awaitable):
                awaitable.cancel()
            elif hasattr(awaitable, "close"):
                awaitable.close()
            raise IBKRNewsRequestError("ibkr_news_job_timeout")
        timeout = remaining if timeout_seconds is None else min(timeout_seconds, remaining)
        try:
            return await asyncio.wait_for(awaitable, timeout)
        except asyncio.TimeoutError:
            reason = "ibkr_news_job_timeout" if time.monotonic() >= self.deadline else "ibkr_news_request_timeout"
            raise IBKRNewsRequestError(reason) from None
        except (ConnectionError, OSError):
            raise IBKRNewsRequestError("ibkr_news_transport_failed") from None

    async def _pace(self):
        started = time.monotonic()
        delay = max(0.0, self.last_sent_at + self.spacing_seconds - started)
        if delay:
            await self.wait(asyncio.sleep(delay))
        if time.monotonic() >= self.deadline:
            raise IBKRNewsRequestError("ibkr_news_job_timeout")
        self.last_pacing_seconds = time.monotonic() - started
        self.last_sent_at = time.monotonic()

    async def historical_news(self, *, con_id: int, provider_codes: tuple[str, ...], start: str, end: str, total_results: int, timeout_seconds: float) -> NewsRequestResult:
        req_id = None
        rows = []
        has_more = None
        reason = None
        code = None
        malformed_count = 0
        started = time.monotonic()
        try:
            await self._pace()
            started = time.monotonic()
            req_id = self.ib.client.getReqId()
            future = self.ib.wrapper.startReq(req_id, container=rows)
            self.active[req_id] = "headlines"
            self.ib.client.reqHistoricalNews(req_id, con_id, "+".join(provider_codes), start, end, total_results, [])
            await self.wait(future, timeout_seconds=timeout_seconds)
            has_more = self.ends.get(req_id)
        except IBKRNewsRequestError as exc:
            reason, code = exc.reason, exc.code
        except (ConnectionError, OSError):
            reason = "ibkr_news_transport_failed"
        finally:
            if req_id is not None:
                malformed_count = self.malformed.get(req_id, 0)
                self._retire(req_id)
        return NewsRequestResult(tuple(rows), has_more, reason, code, time.monotonic() - started, malformed_count)

    async def article_body(self, provider_code: str, article_id: str, *, timeout_seconds: float) -> str | None:
        await self._pace()
        req_id = self.ib.client.getReqId()
        future = self.ib.wrapper.startReq(req_id)
        self.active[req_id] = "body"
        try:
            self.ib.client.reqNewsArticle(req_id, provider_code, article_id, [])
            try:
                article = await self.wait(future, timeout_seconds=timeout_seconds)
            except IBKRNewsRequestError as exc:
                if exc.reason == "ibkr_news_request_timeout":
                    raise IBKRNewsRequestError("ibkr_news_body_timeout") from None
                raise
            return getattr(article, "articleText", None)
        finally:
            self._retire(req_id)

    async def providers(self):
        try:
            return await self.wait(self.ib.reqNewsProvidersAsync())
        finally:
            self._retire("newsProviders")

    async def qualify(self, contract):
        prior = set(self.ib.wrapper._futures)
        try:
            return await self.wait(self.ib.qualifyContractsAsync(contract))
        finally:
            for req_id in set(self.ib.wrapper._futures) - prior:
                self._retire(req_id)

    def close(self) -> None:
        for req_id in tuple(self.active):
            self._retire(req_id)
        for name, (had_instance, callback) in self._saved.items():
            if had_instance:
                setattr(self.ib.wrapper, name, callback)
            else:
                self.ib.wrapper.__dict__.pop(name, None)
        self._saved.clear()
