"""
Interactive Brokers (IBKR) Data Source Implementation.

IBKR provides via TWS/IB Gateway:
- Historical OHLCV data (tick, minute, daily)
- Real-time quotes and market data
- Order execution

Requirements:
- TWS (Trader Workstation) or IB Gateway running locally
- API enabled in TWS/Gateway settings
- ib_insync library: pip install ib_insync

Free with IBKR account:
- Historical data included with trading account
- Rate limiting: ~60 requests per 10 minutes (pacing violations)

Documentation: https://ib-insync.readthedocs.io/
"""

import asyncio
import os
import time
import logging
import math
from datetime import datetime, date, timedelta, timezone
from typing import List, Dict, Optional, Any
from dataclasses import dataclass
from functools import partial
from contextlib import contextmanager

try:
    from ib_insync import (
        IB,
        Option,
        RequestError,
        ScannerSubscription,
        Stock,
        TagValue,
        util,
    )
    HAS_IB_INSYNC = True
except ImportError:
    HAS_IB_INSYNC = False

    class RequestError(Exception):
        def __init__(self, req_id, code, message):
            self.reqId = req_id
            self.code = code
            self.message = message
            super().__init__(req_id, code, message)

    class _MissingIBSync:
        def __init__(self, *args, **kwargs):
            raise ImportError(
                "ib_insync is required for IBKR data source. "
                "Install with: pip install ib_insync"
            )

    IB = Option = ScannerSubscription = Stock = TagValue = _MissingIBSync
    util = None

from .base import (
    BaseDataSource,
    DataSourceType,
    NewsArticle,
    StockPrice,
)

logger = logging.getLogger(__name__)

_IBKR_EQUITY_TIME_ZONE = "US/Eastern"


class IBKRNewsArticleUnavailable(RuntimeError):
    """IBKR explicitly reported that a requested news article is unavailable."""

    def __init__(self, error_code: int):
        self.error_code = int(error_code)
        super().__init__(f"IBKR news article unavailable ({self.error_code})")


@dataclass(frozen=True)
class IBKRNewsPage:
    """One historical-news response plus IBKR's continuation signal."""

    articles: tuple[NewsArticle, ...]
    has_more: Optional[bool]
    error_code: Optional[str] = None
    request_evidence: Optional[dict] = None


class IBKRPriceDataError(RuntimeError):
    """Safe, typed price error that may cross the worker telemetry boundary."""

    error_code: str

    def __init__(self, error_code: str):
        self.error_code = error_code
        super().__init__(error_code)


class IBKRSecurityDefinitionUnavailable(IBKRPriceDataError):
    """IBKR could not resolve the requested symbol to a contract."""

    def __init__(self):
        super().__init__("security_definition_unavailable")


class IBKRContractQualificationFailed(IBKRPriceDataError):
    """Contract qualification failed without establishing an unknown contract."""

    def __init__(self):
        super().__init__("ibkr_contract_qualification_failed")


class IBKRHistoricalDataRequestFailed(IBKRPriceDataError):
    """A resolved contract's historical-data request failed."""

    def __init__(self):
        super().__init__("ibkr_historical_data_request_failed")


def _ibkr_equity_end_of_day(trade_date: date) -> str:
    return f"{trade_date:%Y%m%d} 23:59:59 {_IBKR_EQUITY_TIME_ZONE}"


def historical_intraday_chunks(start_date: date, end_date: date, interval: str = '15 mins'):
    """The same inclusive chunk plan is used by execution and bounded repair."""
    max_days = {'1 min': 10, '5 mins': 30, '15 mins': 60, '30 mins': 120, '1 hour': 365}.get(interval, 60)
    chunk_start = start_date
    while chunk_start <= end_date:
        chunk_end = min(chunk_start + timedelta(days=max_days), end_date)
        yield chunk_start, chunk_end
        chunk_start = chunk_end + timedelta(days=1)


def historical_intraday_bars(ticker, bars, start_date, end_date):
    for bar in bars:
        at = bar.date
        if isinstance(at, date) and not isinstance(at, datetime):
            at = datetime.combine(at, datetime.min.time())
        if start_date <= at.date() <= end_date:
            yield IntradayBar(ticker=ticker, datetime=at, open=bar.open, high=bar.high,
                              low=bar.low, close=bar.close, volume=int(bar.volume),
                              wap=getattr(bar, 'wap', None), bar_count=getattr(bar, 'barCount', None))


@dataclass
class IntradayBar:
    """Intraday bar data structure."""
    ticker: str
    datetime: datetime
    open: float
    high: float
    low: float
    close: float
    volume: int
    wap: Optional[float] = None  # Volume-weighted average price
    bar_count: Optional[int] = None  # Number of trades


@dataclass
class OptionChainParams:
    """Option chain parameters from OPRA."""
    underlying: str
    exchange: str
    expirations: List[str]  # Format: YYYYMMDD
    strikes: List[float]
    multiplier: str


@dataclass
class OptionQuote:
    """Option quote data structure."""
    underlying: str
    expiry: str
    strike: float
    right: str  # 'C' or 'P'
    con_id: int
    bid: Optional[float] = None
    ask: Optional[float] = None
    last: Optional[float] = None
    close: Optional[float] = None
    volume: Optional[int] = None
    open_interest: Optional[int] = None
    # Greeks (may be None if not available)
    delta: Optional[float] = None
    gamma: Optional[float] = None
    theta: Optional[float] = None
    vega: Optional[float] = None
    implied_vol: Optional[float] = None


@dataclass
class OptionFilter:
    """
    Filter criteria for selecting "interesting" option contracts.

    Use this to narrow down the option chain to manageable contracts
    instead of fetching the entire chain (which can be hundreds of contracts).

    Example:
        # ATM options expiring in 7-45 days
        filter = OptionFilter(
            strike_range_pct=0.05,  # ±5% from current price
            min_dte=7,
            max_dte=45,
            rights=['C', 'P'],
        )
    """
    # Strike filtering (relative to current stock price)
    strike_range_pct: float = 0.10  # ±10% from ATM
    min_strike: Optional[float] = None  # Absolute min strike
    max_strike: Optional[float] = None  # Absolute max strike

    # Expiration filtering (days to expiration)
    min_dte: int = 7  # Minimum days to expiration
    max_dte: int = 60  # Maximum days to expiration
    specific_expiries: Optional[List[str]] = None  # Specific dates (YYYYMMDD)

    # Contract type
    rights: List[str] = None  # ['C'], ['P'], or ['C', 'P'] for both

    # Liquidity filtering (applied after fetching quotes)
    min_open_interest: int = 0  # Minimum OI
    min_volume: int = 0  # Minimum daily volume
    max_bid_ask_spread_pct: float = 1.0  # Max spread as % of mid price

    def __post_init__(self):
        if self.rights is None:
            self.rights = ['C', 'P']


@dataclass
class OptionHistoricalBar:
    """Historical bar data for an option contract."""
    underlying: str
    expiry: str
    strike: float
    right: str
    datetime: datetime
    open: float
    high: float
    low: float
    close: float
    volume: int
    wap: Optional[float] = None
    bar_count: Optional[int] = None


@dataclass
class ScannerResult:
    """
    Result from IBKR market scanner.

    Contains contract information and ranking data from scanner.
    """
    symbol: str
    sec_type: str  # STK, OPT, FUT, etc.
    exchange: str
    currency: str
    rank: int  # Scanner ranking position
    # Optional fields depending on scan type
    distance: Optional[float] = None  # Distance from scan criteria
    benchmark: Optional[str] = None
    projection: Optional[str] = None
    legs: Optional[str] = None
    # For options
    expiry: Optional[str] = None
    strike: Optional[float] = None
    right: Optional[str] = None  # C or P
    # Additional data
    con_id: Optional[int] = None
    local_symbol: Optional[str] = None


class IBKRDataSource(BaseDataSource):
    """
    Interactive Brokers data source implementation.

    Connects to TWS or IB Gateway for market data and historical prices.

    Usage:
        # Default connection (localhost:7497 for TWS Paper Trading)
        ibkr = IBKRDataSource()

        # Connect to live TWS (port 7496)
        ibkr = IBKRDataSource(port=7496)

        # Connect to IB Gateway (port 4001 for live, 4002 for paper)
        ibkr = IBKRDataSource(port=4002)

        # Fetch daily prices
        prices = ibkr.fetch_prices(['AAPL'], start_date=date(2023, 1, 1))

        # Fetch 15-minute bars
        bars = ibkr.fetch_intraday_prices('AAPL', date(2024, 1, 15), interval='15 mins')

        # Always disconnect when done
        ibkr.disconnect()
    """

    # Supported intervals for historical data
    VALID_INTERVALS = [
        '1 secs', '5 secs', '10 secs', '15 secs', '30 secs',
        '1 min', '2 mins', '3 mins', '5 mins', '10 mins', '15 mins',
        '20 mins', '30 mins',
        '1 hour', '2 hours', '3 hours', '4 hours', '8 hours',
        '1 day', '1 week', '1 month',
    ]

    # Available data types for whatToShow parameter
    # Reference: https://interactivebrokers.github.io/tws-api/historical_bars.html
    WHAT_TO_SHOW_TYPES = [
        'TRADES',              # Trade prices OHLCV
        'MIDPOINT',            # Midpoint prices (bid+ask)/2
        'BID',                 # Bid prices
        'ASK',                 # Ask prices
        'BID_ASK',             # Time-averaged bid/ask spread
        'ADJUSTED_LAST',       # Split/dividend adjusted prices (TWS 967+)
        'HISTORICAL_VOLATILITY',  # Historical volatility
        'OPTION_IMPLIED_VOLATILITY',  # Option IV
        'FEE_RATE',            # Short borrow fee rate
    ]

    # Request pacing rules (from IBKR docs):
    # - No identical requests within 15 seconds
    # - Max 6 requests for same contract/exchange/type in 2 seconds
    # - Max 60 requests in any 10-minute period
    # - Max 50 concurrent requests
    REQUEST_DELAY = 0.5  # Conservative delay between requests
    MAX_REQUESTS_PER_10MIN = 60

    def __init__(
        self,
        host: Optional[str] = None,
        port: Optional[int] = None,
        client_id: Optional[int] = None,
        timeout: int = 60,
        readonly: bool = True,
        request_timeout: float = 60,
    ):
        """
        Initialize IBKR data source.

        Connection settings are read from environment variables if not provided:
        - IBKR_HOST: TWS/Gateway hostname (default: 127.0.0.1)
        - IBKR_PORT: TWS/Gateway port (default: 7497)
        - IBKR_CLIENT_ID: Client ID (default: 1)

        Args:
            host: TWS/Gateway hostname. If None, reads from IBKR_HOST env var.
            port: TWS/Gateway port:
                  - 7497: TWS Paper Trading
                  - 7496: TWS Live
                  - 4002: IB Gateway Paper
                  - 4001: IB Gateway Live
                  If None, reads from IBKR_PORT env var.
            client_id: Client ID for connection (must be unique per connection).
                       If None, reads from IBKR_CLIENT_ID env var.
            timeout: Connection timeout in seconds.
            readonly: If True, only allows data requests (no orders).
            request_timeout: Finite budget for each blocking request, separate from connection setup.
        """
        super().__init__(api_key=None)  # IBKR doesn't use API keys

        self._ib: Optional[IB] = None
        self._connected = False
        self._owned_event_loop = None
        self._last_request_time = 0
        self._request_count = 0
        self._news_config = None
        self._news_requests = None
        self._news_qualification_seconds = 0.0

        if not HAS_IB_INSYNC:
            raise ImportError(
                "ib_insync is required for IBKR data source. "
                "Install with: pip install ib_insync"
            )

        # Load from environment variables if not provided
        self.host = host or os.getenv('IBKR_HOST', '127.0.0.1')
        self.port = port or int(os.getenv('IBKR_PORT', '7497'))
        # `is not None` (not `or`): an explicit derived id of 0 must never be
        # silently swapped for the env base (data_sources/ibkr_client_id.py).
        self.client_id = client_id if client_id is not None else int(os.getenv('IBKR_CLIENT_ID', '1'))
        self.timeout = timeout
        if isinstance(request_timeout, bool) or not 0 < request_timeout < float("inf"):
            raise ValueError("request_timeout must be finite and positive")
        self.request_timeout = request_timeout
        self.price_progress_cb = None
        self.readonly = readonly

        logger.info(f"IBKR config: {self.host}:{self.port} (client_id={self.client_id})")

    @property
    def source_name(self) -> str:
        return "Interactive Brokers"

    @property
    def source_type(self) -> DataSourceType:
        return DataSourceType.POLYGON  # Reuse enum for now

    @property
    def supports_news(self) -> bool:
        return True  # IBKR news available with subscription (DJ, FLY, Briefing, etc.)

    @property
    def supports_prices(self) -> bool:
        return True

    @property
    def supports_sec_filings(self) -> bool:
        return False

    def connect(self) -> bool:
        """
        Connect to TWS/IB Gateway.

        Returns:
            True if connection successful.
        """
        if self._connected and self._ib and self._ib.isConnected():
            return True

        try:
            self._ensure_event_loop()
            if self._news_config is not None:
                if self._news_requests is not None:
                    self._news_requests.close()
                    self._news_requests = None
                if self._ib is not None:
                    self._ib.disconnect()
                self._news_stage("connect")
            self._ib = IB()
            self._ib.RequestTimeout = self.request_timeout

            # Register error handler to suppress noisy non-critical errors
            self._ib.errorEvent += self._on_ib_error

            # Suppress ib_insync internal logger for subscription errors
            ib_logger = logging.getLogger('ib_insync.wrapper')
            ib_logger.addFilter(self._IbErrorFilter(self._SUPPRESSED_ERROR_CODES))

            if self._news_config is not None:
                if self._news_requests is not None:
                    self._news_requests.close()
                    self._news_requests = None
                session = self._news_session()
                self._run_news(session.wait(self._ib.connectAsync(
                    self.host, self.port, clientId=self.client_id,
                    timeout=min(self.timeout, max(.001, session.deadline - time.monotonic())),
                    readonly=self.readonly,
                )))
            else:
                self._ib.connect(
                    self.host,
                    self.port,
                    clientId=self.client_id,
                    timeout=self.timeout,
                    readonly=self.readonly,
                )
            self._connected = True
            logger.info(f"Connected to IBKR at {self.host}:{self.port}")
            return True
        except Exception as e:
            logger.error(f"Failed to connect to IBKR: {e}")
            self._connected = False
            self._release_owned_event_loop()
            return False

    def disconnect(self):
        """Disconnect from TWS/IB Gateway."""
        try:
            if self._news_requests is not None:
                self._news_requests.close()
                self._news_requests = None
            if self._ib:
                self._ib.disconnect()
        except Exception as e:
            logger.warning(f"Error during disconnect: {e}")
        finally:
            self._connected = False
            self._release_owned_event_loop()
            logger.info("Disconnected from IBKR")

    def _ensure_event_loop(self):
        """Provide the current worker thread with a loop for ib_insync."""
        try:
            loop = asyncio.get_event_loop()
        except RuntimeError:
            loop = None
        if loop is None or loop.is_closed():
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._owned_event_loop = loop
        return loop

    def _release_owned_event_loop(self):
        loop = getattr(self, "_owned_event_loop", None)
        if loop is None:
            return
        self._owned_event_loop = None
        if not loop.is_closed():
            loop.close()
        try:
            current = asyncio.get_event_loop()
        except RuntimeError:
            current = None
        if current is loop:
            asyncio.set_event_loop(None)

    class _IbErrorFilter(logging.Filter):
        """Filter to suppress non-critical ib_insync error messages."""

        def __init__(self, suppressed_codes):
            super().__init__()
            self._patterns = [f'Error {code}' for code in suppressed_codes]

        def filter(self, record):
            msg = record.getMessage()
            return not any(p in msg for p in self._patterns)

    # Non-critical IBKR error codes that should be logged at debug level
    _SUPPRESSED_ERROR_CODES = {
        10091,  # Market data requires additional subscription
        10089,  # Requested market data is not subscribed
        10090,  # Part of requested market data is not subscribed
        10167,  # Not subscribed, displaying delayed data
        10168,  # Not subscribed, delayed data not enabled
        10172,  # Requested news article is unavailable
        354,    # Requested market data is not subscribed (older code)
        2104,   # Market data farm connection is OK
        2106,   # HMDS data farm connection is OK
        2107,   # HMDS data farm connection inactive but available on demand
        2108,   # Market data farm connection inactive but available on demand
        2119,   # Market data farm is connecting
        2158,   # Sec-def data farm connection is OK
    }

    def _on_ib_error(self, reqId, errorCode, errorString, contract):
        """
        Custom IBKR error handler.

        Downgrades non-critical subscription errors to debug level
        to reduce noise in scanner output.
        """
        if errorCode == 10172:
            logger.debug(
                f"IBKR news article unavailable 10172, reqId {reqId}"
            )
        elif errorCode in self._SUPPRESSED_ERROR_CODES:
            logger.debug(f"IBKR info {errorCode}, reqId {reqId}: {errorString}")
        else:
            logger.error(f"IBKR error {errorCode}, reqId {reqId}: {errorString}")

    def _ensure_connected(self):
        """Ensure we have an active connection."""
        if not self._connected or not self._ib or not self._ib.isConnected():
            if not self.connect():
                raise ConnectionError("Cannot connect to TWS/IB Gateway")

    def _rate_limit_wait(self):
        """Wait to respect IBKR pacing limits."""
        elapsed = time.time() - self._last_request_time
        if elapsed < self.REQUEST_DELAY:
            time.sleep(self.REQUEST_DELAY - elapsed)
        self._last_request_time = time.time()
        self._request_count += 1

    def _create_contract(self, ticker: str) -> Stock:
        """Create a stock contract for the given ticker."""
        return Stock(ticker, "SMART", "USD")

    def _calculate_duration(self, start_date: date, end_date: date) -> str:
        """
        Calculate IBKR duration string.

        IBKR accepts: 'S' (seconds), 'D' (days), 'W' (weeks), 'M' (months), 'Y' (years)
        """
        duration_days = (end_date - start_date).days

        if duration_days <= 0:
            return "1 D"
        elif duration_days <= 365:
            return f"{duration_days} D"
        else:
            years = math.ceil(duration_days / 365)
            return f"{years} Y"

    def validate_credentials(self) -> bool:
        """
        Validate connection by attempting to connect and query.

        Returns:
            True if connection works.
        """
        try:
            self._ensure_connected()
            # Test with a simple contract query
            contract = self._create_contract("AAPL")
            self._ib.qualifyContracts(contract)
            return True
        except Exception as e:
            logger.error(f"Credential validation failed: {e}")
            return False

    def get_news_providers_strict(self) -> List[Dict[str, str]]:
        """Return the account's API news providers without hiding failures."""
        self._ensure_connected()
        self._news_stage("discovery")
        providers = (
            self._run_news(self._news_session().providers())
            if self._news_config is not None else self._ib.reqNewsProviders()
        )
        return [{'code': p.code, 'name': p.name} for p in providers]

    def _news_stage(self, stage, ticker=None):
        callback = getattr(self, "_news_progress", None)
        if self._news_config is not None and callback is not None:
            callback(stage, ticker)

    def configure_news_requests(self, *, deadline: float, headline_timeout_seconds: int,
                                body_timeout_seconds: int, request_spacing_seconds: float) -> None:
        """Opt only this owned source into finite news-specific async waits."""
        values = (deadline, headline_timeout_seconds, body_timeout_seconds, request_spacing_seconds)
        if any(isinstance(value, bool) or not math.isfinite(value) for value in values):
            raise ValueError("ibkr_news_settings_invalid")
        if headline_timeout_seconds <= 0 or body_timeout_seconds <= 0 or request_spacing_seconds < 0:
            raise ValueError("ibkr_news_settings_invalid")
        if self._news_requests is not None:
            self._news_requests.close()
            self._news_requests = None
        self._news_config = values

    def _news_session(self):
        from .ibkr_news_requests import IBKRNewsRequestSession
        if self._news_requests is None:
            deadline, _, _, spacing = self._news_config
            self._news_requests = IBKRNewsRequestSession(self._ib, deadline=deadline, request_spacing_seconds=spacing)
        return self._news_requests

    @contextmanager
    def news_attempt_deadline(self, deadline):
        """Bound optional work, including reconnect, qualification and pacing."""
        previous = self._news_config
        if previous is None:
            yield
            return
        self._news_config = (min(previous[0], deadline), *previous[1:])
        if self._news_requests is not None:
            self._news_requests.deadline = self._news_config[0]
        try:
            yield
        finally:
            self._news_config = previous
            if self._news_requests is not None:
                self._news_requests.deadline = previous[0]

    def _run_news(self, awaitable):
        # IB._run applies the price RequestTimeout; news owns its explicit waits.
        return self._ensure_event_loop().run_until_complete(awaitable)

    def get_news_providers(self) -> List[Dict[str, str]]:
        """Compatibility wrapper that returns an empty list on discovery failure."""
        try:
            return self.get_news_providers_strict()
        except Exception as e:
            logger.error(f"Error fetching news providers: {e}")
            return []

    def _fetch_news_page(
        self,
        con_id: int,
        providers: str,
        start_dt: datetime,
        end_dt: datetime,
        ticker: str,
        *,
        total_results: int = 300,
    ) -> IBKRNewsPage:
        """
        Run one IBKR news query without discarding ``historicalNewsEnd.hasMore``.

        ``ib_insync`` 0.9.86 ends the request but drops the callback's
        continuation flag. The worker uses that flag together with its local
        cursor to decide whether the returned newest-N window is complete.

        Args:
            start_dt: Start datetime (with time precision)
            end_dt: End datetime (with time precision)
        """
        if type(total_results) is not int or not 1 <= total_results <= 300:
            raise ValueError("ibkr_news_settings_invalid")
        start_dt = (start_dt.replace(tzinfo=timezone.utc) if start_dt.tzinfo is None
                    else start_dt.astimezone(timezone.utc))
        end_dt = (end_dt.replace(tzinfo=timezone.utc) if end_dt.tzinfo is None
                  else end_dt.astimezone(timezone.utc))
        start_str = start_dt.strftime('%Y%m%d %H:%M:%S')
        end_str = end_dt.strftime('%Y%m%d %H:%M:%S')
        self._news_stage("headlines", ticker)

        from .ibkr_news_requests import IBKRNewsRequestSession
        temporary = self._news_config is None
        if temporary:
            self._rate_limit_wait()
            session = IBKRNewsRequestSession(self._ib, deadline=time.monotonic() + 35, request_spacing_seconds=self.REQUEST_DELAY)
            timeout = 30
        else:
            session = self._news_session()
            timeout = self._news_config[1]
        try:
            response = self._run_news(session.historical_news(
                con_id=con_id, provider_codes=tuple(providers.split("+")),
                start=start_str, end=end_str, total_results=total_results, timeout_seconds=timeout,
            ))
        finally:
            if temporary:
                session.close()

        articles = []
        malformed = response.malformed_count
        outside = 0
        before_cursor = 0
        known_dates = []
        for h in response.rows:
            # Parse the headline metadata
            # Format: {A:conId:L:lang:K:sentiment:C:confidence}headline
            headline_text = h.headline
            sentiment = None

            # Extract sentiment if present
            if headline_text.startswith('{'):
                try:
                    end_meta = headline_text.index('}')
                    meta = headline_text[1:end_meta]
                    headline_text = headline_text[end_meta + 1:]

                    # Parse K: (sentiment) value
                    for part in meta.split(':'):
                        if part.startswith('K:'):
                            try:
                                sentiment = float(part[2:])
                            except ValueError:
                                pass
                except (ValueError, IndexError):
                    pass

            # Convert time to datetime
            pub_time = h.time
            if isinstance(pub_time, str):
                try:
                    pub_time = datetime.fromisoformat(pub_time.replace("Z", "+00:00"))
                except ValueError:
                    malformed += 1
                    continue
            if not isinstance(pub_time, datetime):
                malformed += 1
                continue
            # IBKR news keeps the existing UTC interpretation of naive wire times.
            pub_time = (pub_time.replace(tzinfo=timezone.utc) if pub_time.tzinfo is None
                        else pub_time.astimezone(timezone.utc))
            known_dates.append(pub_time)
            # Older tails prove overlap; they are filtered only after coverage.
            # A small clock/serialization allowance is not permission to store
            # materially future-dated rows that could poison the next cursor.
            if pub_time > end_dt + timedelta(seconds=5):
                outside += 1
                continue
            if pub_time < start_dt:
                before_cursor += 1

            articles.append(NewsArticle(
                ticker=ticker,
                title=headline_text,
                published_date=pub_time,
                source=h.providerCode,
                description=f"[Article ID: {h.articleId}]",  # Store article_id for later body fetch
                url='',  # IBKR doesn't provide URL in headlines
                data_source='ibkr',
            ))

        return IBKRNewsPage(
            articles=tuple(articles),
            has_more=response.has_more if not response.error_code else None,
            error_code=response.error_code or ("ibkr_news_range_unverified" if malformed or outside else None),
            request_evidence={
                "elapsed_seconds": response.elapsed_seconds, "ibkr_code": response.ibkr_error_code,
                "pacing_seconds": session.last_pacing_seconds, "qualification_seconds": self._news_qualification_seconds,
                "malformed_count": malformed, "out_of_window_count": outside,
                "before_cursor_count": before_cursor,
                "returned_rows": len(response.rows), "requested_results": total_results,
                "range_unverified": bool(malformed or outside),
                "wire_date_mode": "compact",
                "query_start": start_dt.isoformat(),
                "query_end": end_dt.isoformat(),
                "observed_min": min(known_dates).isoformat() if known_dates else None,
                "observed_max": max(known_dates).isoformat() if known_dates else None,
            },
        )

    def _fetch_news_single_query(
        self,
        con_id: int,
        providers: str,
        start_dt: datetime,
        end_dt: datetime,
        ticker: str,
    ) -> List[NewsArticle]:
        """Compatibility wrapper for callers that only consume headlines."""
        return list(
            self._fetch_news_page(
                con_id, providers, start_dt, end_dt, ticker
            ).articles
        )

    def fetch_news_page_strict(
        self,
        ticker: str,
        *,
        start_dt: datetime,
        end_dt: datetime,
        providers: Optional[str] = None,
        total_results: int = 300,
    ) -> IBKRNewsPage:
        """Fetch one ticker page while preserving errors and completeness."""
        self._ensure_connected()
        if providers is None:
            available = self.get_news_providers_strict()
            if not available:
                return IBKRNewsPage(articles=(), has_more=False)
            providers = "+".join(row["code"] for row in available)

        contract = self._create_contract(ticker)
        if self._news_config is not None:
            self._news_stage("qualification", ticker)
            started = time.monotonic()
            qualified = self._run_news(self._news_session().qualify(contract))
            self._news_qualification_seconds = time.monotonic() - started
            if not qualified or not contract.conId:
                from .ibkr_news_requests import IBKRNewsRequestError
                raise IBKRNewsRequestError("ibkr_news_request_failed")
        else:
            self._ib.qualifyContracts(contract)
        return self._fetch_news_page(
            contract.conId,
            providers,
            start_dt,
            end_dt,
            ticker,
            total_results=total_results,
        )

    def fetch_news(
        self,
        tickers: List[str],
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
        days_back: int = 7,
        limit: Optional[int] = None,
        providers: Optional[str] = None,
    ) -> List[NewsArticle]:
        """
        Fetch news articles from IBKR news providers.

        Requires news subscription (DJ, FLY, Briefing, etc.)

        IMPORTANT API LIMITATION:
            IBKR's reqHistoricalNews API IGNORES the date range parameters!
            It always returns the 300 most recent articles regardless of
            start_date/end_date. See docs/data/IBKR_NEWS_API_LIMITATIONS.md
            for details and workarounds.

        Args:
            tickers: List of stock symbols.
            start_date: Start date (IGNORED by IBKR API - see note above).
            end_date: End date (IGNORED by IBKR API - see note above).
            days_back: Days to look back if start_date not specified (IGNORED).
            limit: Max articles per ticker (max 300 due to API limit).
            providers: Provider codes separated by '+' (e.g., 'DJ-N+FLY').
                      If None, uses all available providers.

        Returns:
            List of NewsArticle objects (max 300 per ticker for this
            compatibility call). The normalized runtime may issue separate
            provider-filter requests when the aggregate page is saturated.
        """
        self._ensure_connected()

        # Get available providers if not specified
        if providers is None:
            available = self.get_news_providers()
            if not available:
                logger.warning("No news providers available for this account")
                return []
            providers = '+'.join([p['code'] for p in available])
            logger.info(f"Using providers: {providers}")

        # Set date range (note: IBKR ignores these, but we still need them for the API call)
        if end_date is None:
            end_date = date.today()
        if start_date is None:
            start_date = end_date - timedelta(days=days_back)

        all_articles = []

        for ticker in tickers:
            logger.info(f"Fetching news for {ticker}")

            try:
                contract = self._create_contract(ticker)
                self._ib.qualifyContracts(contract)

                # Convert dates to datetimes for the query
                # Note: IBKR ignores these - always returns 300 most recent
                start_dt = datetime.combine(start_date, datetime.min.time())
                end_dt = datetime.combine(end_date, datetime.max.time())

                ticker_articles = self._fetch_news_single_query(
                    contract.conId, providers, start_dt, end_dt, ticker
                )

                if ticker_articles:
                    all_articles.extend(ticker_articles)
                    logger.info(f"  Got {len(ticker_articles)} headlines for {ticker}")
                else:
                    logger.info(f"  No news for {ticker}")

            except Exception as e:
                logger.error(f"Error fetching news for {ticker}: {e}")

        logger.info(f"Fetched {len(all_articles)} total news articles")
        return all_articles

    def fetch_news_article_body_strict(
        self, provider_code: str, article_id: str
    ) -> Optional[str]:
        """Fetch one body while preserving the distinction between empty and failed."""
        self._ensure_connected()
        if self._news_config is not None:
            from .ibkr_news_requests import IBKRNewsRequestError
            try:
                return self._run_news(self._news_session().article_body(
                    provider_code, article_id, timeout_seconds=self._news_config[2],
                ))
            except IBKRNewsRequestError as exc:
                if exc.code == 10172:
                    raise IBKRNewsArticleUnavailable(exc.code) from None
                raise
        self._rate_limit_wait()
        previous_raise_request_errors = self._ib.RaiseRequestErrors
        self._ib.RaiseRequestErrors = True
        try:
            body = self._ib.reqNewsArticle(provider_code, article_id)
        except RequestError as exc:
            if exc.code == 10172:
                raise IBKRNewsArticleUnavailable(exc.code) from None
            raise
        finally:
            self._ib.RaiseRequestErrors = previous_raise_request_errors
        return body.articleText if body else None

    def fetch_news_article_body(self, provider_code: str, article_id: str) -> Optional[str]:
        """
        Fetch the full body of a news article.

        Args:
            provider_code: Provider code (e.g., 'DJ-N', 'FLY').
            article_id: Article ID from headline.

        Returns:
            Article body text or None.
        """
        try:
            return self.fetch_news_article_body_strict(provider_code, article_id)
        except Exception as e:
            logger.error(f"Error fetching article body: {e}")
            return None

    def fetch_prices(
        self,
        tickers: List[str],
        start_date: date,
        end_date: Optional[date] = None,
        frequency: str = 'daily',
    ) -> List[StockPrice]:
        """
        Fetch historical stock prices from IBKR.

        Args:
            tickers: List of stock symbols.
            start_date: Start date for price data.
            end_date: End date (default: today).
            frequency: 'daily', 'weekly', or 'monthly'.

        Returns:
            List of StockPrice objects.
        """
        if end_date is None:
            end_date = date.today()

        # Map frequency to IBKR bar size
        bar_size_map = {
            'daily': '1 day',
            'weekly': '1 week',
            'monthly': '1 month',
        }
        bar_size = bar_size_map.get(frequency, '1 day')

        all_prices = []
        self._ensure_connected()

        for ticker in tickers:
            logger.info(f"Fetching {frequency} prices for {ticker}")

            try:
                self._rate_limit_wait()

                contract = self._create_contract(ticker)
                self._ib.qualifyContracts(contract)

                duration = self._calculate_duration(start_date, end_date)
                end_datetime = datetime.combine(end_date, datetime.max.time())

                bars = self._price_request(
                    "history", self._ib.reqHistoricalData, contract, retry=False,
                    endDateTime=end_datetime,
                    durationStr=duration,
                    barSizeSetting=bar_size,
                    whatToShow='TRADES',
                    useRTH=False,  # Include extended hours
                    formatDate=1,
                )

                if bars:
                    for bar in bars:
                        bar_date = bar.date
                        if isinstance(bar_date, datetime):
                            bar_date = bar_date.date()

                        # Filter by date range
                        if start_date <= bar_date <= end_date:
                            all_prices.append(StockPrice(
                                ticker=ticker,
                                date=bar_date,
                                open=bar.open,
                                high=bar.high,
                                low=bar.low,
                                close=bar.close,
                                volume=int(bar.volume),
                                data_source='ibkr',
                            ))

                    logger.info(f"  Got {len(bars)} price records for {ticker}")
                else:
                    logger.warning(f"  No price data for {ticker}")

            except Exception as e:
                logger.error(f"Error fetching prices for {ticker}: {e}")

        logger.info(f"Fetched {len(all_prices)} price records total")
        return all_prices

    def fetch_intraday_prices(
        self,
        ticker: str,
        trade_date: date,
        interval: str = '15 mins',
        include_extended: bool = False,
    ) -> List[IntradayBar]:
        """
        Fetch intraday (minute-level) prices for a single day.

        Args:
            ticker: Stock symbol.
            trade_date: Date to fetch data for.
            interval: Bar interval:
                      '1 min', '5 mins', '15 mins', '30 mins', '1 hour'
            include_extended: Include pre/post market hours.

        Returns:
            List of IntradayBar objects.
        """
        if interval not in self.VALID_INTERVALS:
            raise ValueError(f"Invalid interval '{interval}'. Valid options: {self.VALID_INTERVALS}")

        logger.info(f"Fetching {interval} data for {ticker} on {trade_date}")

        self._ensure_connected()
        self._rate_limit_wait()

        try:
            contract = self._create_contract(ticker)
            self._ib.qualifyContracts(contract)

            end_datetime = _ibkr_equity_end_of_day(trade_date)

            bars = self._price_request(
                "history", self._ib.reqHistoricalData, contract, retry=False,
                endDateTime=end_datetime,
                durationStr='1 D',
                barSizeSetting=interval,
                whatToShow='TRADES',
                useRTH=not include_extended,
                formatDate=1,
            )

            result = []
            for bar in bars:
                bar_datetime = bar.date
                if isinstance(bar_datetime, date) and not isinstance(bar_datetime, datetime):
                    bar_datetime = datetime.combine(bar_datetime, datetime.min.time())

                result.append(IntradayBar(
                    ticker=ticker,
                    datetime=bar_datetime,
                    open=bar.open,
                    high=bar.high,
                    low=bar.low,
                    close=bar.close,
                    volume=int(bar.volume),
                    wap=getattr(bar, 'wap', None),
                    bar_count=getattr(bar, 'barCount', None),
                ))

            logger.info(f"  Got {len(result)} intraday bars")
            return result

        except Exception as e:
            logger.error(f"Error fetching intraday data for {ticker}: {e}")
            return []

    def _price_request(self, phase, operation, *args, retry=True, **kwargs):
        # Scope strict errors and cancellation to one sequential dispatch, not
        # journal cache reads. Non-worker history paths do not add retries.
        ib = self._ib
        previous_raise_request_errors = ib.RaiseRequestErrors
        previous_timeout = ib.RequestTimeout
        ib.RaiseRequestErrors = True
        ib.RequestTimeout = getattr(self, "request_timeout", 60)
        failure = (IBKRContractQualificationFailed if phase == "qualification"
                   else IBKRHistoricalDataRequestFailed)
        client = getattr(ib, "client", None)
        method = "reqContractDetails" if phase == "qualification" else "reqHistoricalData"
        send = getattr(client, method, None)
        had_instance_send = method in getattr(client, "__dict__", {})
        request_ids = []
        if callable(send):
            def capture(req_id, *values, **options):
                request_ids.append(req_id)
                return send(req_id, *values, **options)
            setattr(client, method, capture)
        if phase == "history":
            # The library's inner timeout silently returns empty bars. Let the
            # finite outer request budget raise, then cancel the actual request.
            kwargs["timeout"] = 0
        try:
            for attempt in range(2 if retry else 1):
                callback = getattr(self, "price_progress_cb", None)
                if callback is not None:
                    callback(phase, getattr(args[0], "symbol", "") if args else "")
                try:
                    return operation(*args, **kwargs)
                except (TimeoutError, asyncio.TimeoutError) as exc:
                    for req_id in request_ids:
                        try:
                            if phase == "history":
                                client.cancelHistoricalData(req_id)
                            ib.wrapper._endReq(req_id)
                        except Exception:
                            pass
                    request_ids.clear()
                    if retry and attempt == 0:
                        self._rate_limit_wait()
                        continue
                    code = ("ibkr_contract_qualification_timeout" if phase == "qualification"
                            else "ibkr_historical_data_request_timeout")
                    raise IBKRPriceDataError(code) from exc
                except IBKRPriceDataError:
                    raise
                except RequestError as exc:
                    if phase == "qualification" and exc.code == 200:
                        raise IBKRSecurityDefinitionUnavailable() from exc
                    raise failure() from exc
                except Exception as exc:
                    raise failure() from exc
        finally:
            ib.RaiseRequestErrors = previous_raise_request_errors
            ib.RequestTimeout = previous_timeout
            if callable(send):
                if had_instance_send:
                    setattr(client, method, send)
                else:
                    delattr(client, method)

    def fetch_historical_intraday(
        self,
        tickers: List[str],
        start_date: date,
        end_date: Optional[date] = None,
        interval: str = '15 mins',
        include_extended: bool = False,
        *,
        request_runner=None,
    ) -> Dict[str, List[IntradayBar]]:
        """
        Fetch historical intraday data for multiple days.

        IBKR limits historical intraday data requests. For minute bars:
        - Max ~10 days of 1-min bars per request
        - Max ~30 days of 5-min bars per request
        - Longer history for larger intervals

        This method handles chunking automatically.

        Args:
            tickers: List of stock symbols.
            start_date: Start date.
            end_date: End date (default: today).
            interval: Bar interval ('15 mins' recommended for RL training).
            include_extended: Include pre/post market hours.

        Returns:
            Dictionary mapping ticker to list of IntradayBar objects.
        """
        if end_date is None:
            end_date = date.today()

        result: Dict[str, List[IntradayBar]] = {}

        if request_runner is None:
            self._ensure_connected()
        elif not self._connected or not self._ib or not self._ib.isConnected():
            raise IBKRPriceDataError("ibkr_gateway_unavailable")

        qualify = partial(self._price_request, "qualification", self._ib.qualifyContracts, retry=request_runner is None)
        history = partial(self._price_request, "history", self._ib.reqHistoricalData, retry=request_runner is None)
        for ticker in tickers:
            logger.info(f"Fetching historical {interval} data for {ticker}")
            result[ticker] = []

            for chunk_start, chunk_end in historical_intraday_chunks(start_date, end_date, interval):
                logger.info(f"  Chunk: {chunk_start} to {chunk_end}")

                phase = "qualification"
                try:
                    self._rate_limit_wait()

                    contract = self._create_contract(ticker)
                    context = {"ticker": ticker, "start": chunk_start.isoformat(), "end": chunk_end.isoformat(),
                               "interval": interval, "extended": include_extended}
                    qualified = (qualify(contract) if request_runner is None else
                                 request_runner("qualification", context, qualify, (contract,), {}))
                    if not qualified:
                        raise IBKRSecurityDefinitionUnavailable()
                    contract = qualified[0]

                    phase = "history"
                    duration_days = (chunk_end - chunk_start).days + 1
                    end_datetime = _ibkr_equity_end_of_day(chunk_end)

                    options = dict(endDateTime=end_datetime, durationStr=f"{duration_days} D", barSizeSetting=interval,
                                   whatToShow='TRADES', useRTH=not include_extended, formatDate=1)
                    bars = (history(contract, **options) if request_runner is None else
                            request_runner("history", context, history, (contract,), options))
                    result[ticker].extend(historical_intraday_bars(ticker, bars, start_date, end_date))

                    logger.info(f"    Retrieved {len(bars)} bars for chunk")

                except IBKRPriceDataError:
                    raise
                except Exception as e:
                    logger.error(f"  Error in chunk {chunk_start}-{chunk_end}: {e}")
                    if phase == "qualification":
                        raise IBKRContractQualificationFailed() from e
                    raise IBKRHistoricalDataRequestFailed() from e

            logger.info(f"  Total: {len(result[ticker])} bars for {ticker}")

        return result

    def get_contract_details(self, ticker: str) -> Optional[Dict[str, Any]]:
        """
        Get contract details for a ticker.

        Returns info like exchange, trading hours, etc.
        """
        self._ensure_connected()
        self._rate_limit_wait()

        try:
            contract = self._create_contract(ticker)
            details = self._ib.reqContractDetails(contract)

            if details:
                d = details[0]
                return {
                    'ticker': ticker,
                    'long_name': d.longName,
                    'industry': d.industry,
                    'category': d.category,
                    'subcategory': d.subcategory,
                    'timezone': d.timeZoneId,
                    'trading_hours': d.tradingHours,
                    'liquid_hours': d.liquidHours,
                    'min_tick': d.minTick,
                }
            return None
        except Exception as e:
            logger.error(f"Error getting contract details for {ticker}: {e}")
            return None

    def get_current_quote(self, ticker: str) -> Optional[Dict[str, Any]]:
        """
        Get current quote for a ticker.

        Note: Requires market data subscription for real-time quotes.
        """
        self._ensure_connected()
        self._rate_limit_wait()

        previous_timeout = self._ib.RequestTimeout
        self._ib.RequestTimeout = self.timeout
        try:
            contract = self._create_contract(ticker)
            qualified = self._ib.qualifyContracts(contract)
            if len(qualified) != 1 or not qualified[0].conId:
                return {'ticker': ticker, 'error': 'ibkr_contract_unresolved'}
            from .ibkr_quote_snapshot import request_quote_snapshot
            return request_quote_snapshot(self._ib, qualified[0], ticker)
        except TimeoutError:
            return {'ticker': ticker, 'error': 'ibkr_quote_timeout'}
        except Exception as e:
            logger.warning("Quote request failed for %s (%s)", ticker, type(e).__name__)
            return {'ticker': ticker, 'error': 'ibkr_quote_request_failed'}
        finally:
            self._ib.RequestTimeout = previous_timeout

    def fetch_historical_volatility(
        self,
        ticker: str,
        start_date: date,
        end_date: Optional[date] = None,
        interval: str = '1 day',
    ) -> List[Dict[str, Any]]:
        """
        Fetch historical volatility data.

        Args:
            ticker: Stock symbol.
            start_date: Start date.
            end_date: End date (default: today).
            interval: Bar interval.

        Returns:
            List of volatility data points.
        """
        if end_date is None:
            end_date = date.today()

        self._ensure_connected()
        self._rate_limit_wait()

        try:
            contract = self._create_contract(ticker)
            self._ib.qualifyContracts(contract)

            duration = self._calculate_duration(start_date, end_date)
            end_datetime = datetime.combine(end_date, datetime.max.time())

            bars = self._price_request(
                "history", self._ib.reqHistoricalData, contract, retry=False,
                endDateTime=end_datetime,
                durationStr=duration,
                barSizeSetting=interval,
                whatToShow='HISTORICAL_VOLATILITY',
                useRTH=True,
                formatDate=1,
            )

            result = []
            for bar in bars:
                bar_date = bar.date
                if isinstance(bar_date, datetime):
                    bar_date = bar_date.date()

                result.append({
                    'ticker': ticker,
                    'date': bar_date,
                    'volatility': bar.close,  # HV is in the close field
                })

            logger.info(f"Fetched {len(result)} volatility records for {ticker}")
            return result

        except Exception as e:
            logger.error(f"Error fetching volatility for {ticker}: {e}")
            return []

    def fetch_fundamental_ratios(self, ticker: str) -> Optional[Dict[str, Any]]:
        """
        Fetch fundamental ratios (P/E, EPS, etc.) using generic tick 258.

        Returns:
            Dictionary of fundamental ratios or None.
        """
        self._ensure_connected()
        self._rate_limit_wait()

        try:
            contract = self._create_contract(ticker)
            self._ib.qualifyContracts(contract)

            # Request fundamental ratios with generic tick 258
            ticker_data = self._ib.reqMktData(contract, '258', False, False)
            self._ib.sleep(3)  # Wait for data

            if ticker_data.fundamentalRatios:
                ratios = ticker_data.fundamentalRatios
                return {
                    'ticker': ticker,
                    'pe_ratio': getattr(ratios, 'PEEXCLXOR', None),
                    'eps': getattr(ratios, 'AEPSNORM', None),
                    'price_to_book': getattr(ratios, 'PRICE2BK', None),
                    'price_to_sales': getattr(ratios, 'PRICE2SAL', None),
                    'dividend_yield': getattr(ratios, 'YIELD', None),
                    'beta': getattr(ratios, 'BETA', None),
                    'market_cap': getattr(ratios, 'MKTCAP', None),
                    'revenue': getattr(ratios, 'TTMREV', None),
                    'gross_margin': getattr(ratios, 'GROSMGN', None),
                    'roe': getattr(ratios, 'TTMROEPCT', None),
                }
            return None

        except Exception as e:
            logger.error(f"Error fetching fundamental ratios for {ticker}: {e}")
            return None
        finally:
            # Cancel market data subscription
            try:
                self._ib.cancelMktData(contract)
            except:
                pass

    def fetch_dividends(self, ticker: str) -> Optional[Dict[str, Any]]:
        """
        Fetch dividend information using generic tick 456.

        Returns:
            Dictionary with dividend info or None.
        """
        self._ensure_connected()
        self._rate_limit_wait()

        try:
            contract = self._create_contract(ticker)
            self._ib.qualifyContracts(contract)

            # Request dividends with generic tick 456
            ticker_data = self._ib.reqMktData(contract, '456', False, False)
            self._ib.sleep(2)

            if ticker_data.dividends:
                # Format: "past12Months,next12Months,nextDate,nextAmount"
                parts = ticker_data.dividends.split(',')
                return {
                    'ticker': ticker,
                    'past_12_months': float(parts[0]) if len(parts) > 0 and parts[0] else None,
                    'next_12_months': float(parts[1]) if len(parts) > 1 and parts[1] else None,
                    'next_date': parts[2] if len(parts) > 2 else None,
                    'next_amount': float(parts[3]) if len(parts) > 3 and parts[3] else None,
                }
            return None

        except Exception as e:
            logger.error(f"Error fetching dividends for {ticker}: {e}")
            return None
        finally:
            try:
                self._ib.cancelMktData(contract)
            except:
                pass

    def fetch_short_borrow_rate(
        self,
        ticker: str,
        start_date: date,
        end_date: Optional[date] = None,
    ) -> List[Dict[str, Any]]:
        """
        Fetch historical short borrow fee rate.

        Useful for understanding short selling costs.

        Args:
            ticker: Stock symbol.
            start_date: Start date.
            end_date: End date (default: today).

        Returns:
            List of fee rate data points.
        """
        if end_date is None:
            end_date = date.today()

        self._ensure_connected()
        self._rate_limit_wait()

        try:
            contract = self._create_contract(ticker)
            self._ib.qualifyContracts(contract)

            duration = self._calculate_duration(start_date, end_date)
            end_datetime = datetime.combine(end_date, datetime.max.time())

            bars = self._price_request(
                "history", self._ib.reqHistoricalData, contract, retry=False,
                endDateTime=end_datetime,
                durationStr=duration,
                barSizeSetting='1 day',
                whatToShow='FEE_RATE',
                useRTH=True,
                formatDate=1,
            )

            result = []
            for bar in bars:
                bar_date = bar.date
                if isinstance(bar_date, datetime):
                    bar_date = bar_date.date()

                result.append({
                    'ticker': ticker,
                    'date': bar_date,
                    'fee_rate': bar.close,  # Fee rate in the close field
                })

            logger.info(f"Fetched {len(result)} fee rate records for {ticker}")
            return result

        except Exception as e:
            logger.error(f"Error fetching fee rate for {ticker}: {e}")
            return []

    def fetch_adjusted_prices(
        self,
        tickers: List[str],
        start_date: date,
        end_date: Optional[date] = None,
    ) -> List[StockPrice]:
        """
        Fetch split and dividend adjusted historical prices.

        Uses ADJUSTED_LAST data type (requires TWS 967+).

        Args:
            tickers: List of stock symbols.
            start_date: Start date.
            end_date: End date (default: today).

        Returns:
            List of adjusted StockPrice objects.
        """
        if end_date is None:
            end_date = date.today()

        all_prices = []
        self._ensure_connected()

        for ticker in tickers:
            logger.info(f"Fetching adjusted prices for {ticker}")

            try:
                self._rate_limit_wait()

                contract = self._create_contract(ticker)
                self._ib.qualifyContracts(contract)

                duration = self._calculate_duration(start_date, end_date)
                end_datetime = datetime.combine(end_date, datetime.max.time())

                bars = self._price_request(
                    "history", self._ib.reqHistoricalData, contract, retry=False,
                    endDateTime=end_datetime,
                    durationStr=duration,
                    barSizeSetting='1 day',
                    whatToShow='ADJUSTED_LAST',
                    useRTH=True,
                    formatDate=1,
                )

                if bars:
                    for bar in bars:
                        bar_date = bar.date
                        if isinstance(bar_date, datetime):
                            bar_date = bar_date.date()

                        if start_date <= bar_date <= end_date:
                            all_prices.append(StockPrice(
                                ticker=ticker,
                                date=bar_date,
                                open=bar.open,
                                high=bar.high,
                                low=bar.low,
                                close=bar.close,
                                volume=int(bar.volume),
                                adj_close=bar.close,  # Already adjusted
                                data_source='ibkr_adjusted',
                            ))

                    logger.info(f"  Got {len(bars)} adjusted prices for {ticker}")

            except Exception as e:
                logger.error(f"Error fetching adjusted prices for {ticker}: {e}")

        return all_prices

    # =========================================================================
    # OPRA - Option Chain and Quote Methods (requires OPRA subscription $1.50/month)
    # =========================================================================

    def get_option_chain_params(
        self,
        ticker: str,
        exchange: str = '',
    ) -> List[OptionChainParams]:
        """
        Get option chain parameters (expirations, strikes) for a stock.

        Requires OPRA subscription ($1.50/month, waived if commissions > $20).

        Args:
            ticker: Underlying stock symbol.
            exchange: Exchange filter ('' for all exchanges).

        Returns:
            List of OptionChainParams for each exchange.

        Example:
            >>> ibkr = IBKRDataSource()
            >>> chains = ibkr.get_option_chain_params('AAPL')
            >>> for c in chains[:3]:
            ...     print(f"{c.exchange}: {len(c.expirations)} expirations, {len(c.strikes)} strikes")
            CBOE: 21 expirations, 113 strikes
            ISE: 21 expirations, 113 strikes
            PHLX: 21 expirations, 113 strikes
        """
        self._ensure_connected()
        self._rate_limit_wait()

        try:
            contract = self._create_contract(ticker)
            self._ib.qualifyContracts(contract)

            chains = self._ib.reqSecDefOptParams(
                contract.symbol,
                exchange,
                contract.secType,
                contract.conId,
            )

            result = []
            for chain in chains:
                result.append(OptionChainParams(
                    underlying=ticker,
                    exchange=chain.exchange,
                    expirations=sorted(list(chain.expirations)),
                    strikes=sorted(list(chain.strikes)),
                    multiplier=chain.multiplier,
                ))

            logger.info(f"Got {len(result)} option chains for {ticker}")
            return result

        except Exception as e:
            logger.error(f"Error getting option chain for {ticker}: {e}")
            return []

    def get_option_expirations(self, ticker: str) -> List[str]:
        """
        Get all available option expiration dates for a stock.

        Args:
            ticker: Underlying stock symbol.

        Returns:
            Sorted list of expiration dates in YYYYMMDD format.
        """
        chains = self.get_option_chain_params(ticker)
        if not chains:
            return []

        # Use SMART exchange if available, otherwise first
        chain = next((c for c in chains if c.exchange == 'SMART'), chains[0])
        return chain.expirations

    def get_option_strikes(
        self,
        ticker: str,
        near_price: Optional[float] = None,
        range_pct: float = 0.1,
    ) -> List[float]:
        """
        Get available option strikes for a stock.

        Args:
            ticker: Underlying stock symbol.
            near_price: Filter strikes near this price (e.g., current stock price).
            range_pct: Range as percentage (default 10% above/below near_price).

        Returns:
            Sorted list of strike prices.
        """
        chains = self.get_option_chain_params(ticker)
        if not chains:
            return []

        chain = next((c for c in chains if c.exchange == 'SMART'), chains[0])
        strikes = chain.strikes

        if near_price is not None:
            low = near_price * (1 - range_pct)
            high = near_price * (1 + range_pct)
            strikes = [s for s in strikes if low <= s <= high]

        return strikes

    def _create_option_contract(
        self,
        ticker: str,
        expiry: str,
        strike: float,
        right: str,
        exchange: str = 'SMART',
    ) -> Option:
        """
        Create an option contract.

        Args:
            ticker: Underlying stock symbol.
            expiry: Expiration date (YYYYMMDD format).
            strike: Strike price.
            right: 'C' for Call, 'P' for Put.
            exchange: Exchange (default SMART).

        Returns:
            Option contract object.
        """
        return Option(ticker, expiry, strike, right, exchange)

    def get_option_quote(
        self,
        ticker: str,
        expiry: str,
        strike: float,
        right: str,
        delayed: bool = True,
        include_greeks: bool = True,
        timeout: float = 5.0,
    ) -> Optional[OptionQuote]:
        """
        Get option quote (bid, ask, last) and optionally Greeks.

        Requires OPRA subscription ($1.50/month).

        Note on data types:
        - delayed=True: Uses 15-minute delayed data (included with OPRA)
        - delayed=False: Requires additional subscription (underlying stock data)

        Args:
            ticker: Underlying stock symbol.
            expiry: Expiration date (YYYYMMDD format).
            strike: Strike price.
            right: 'C' for Call, 'P' for Put.
            delayed: Use delayed data (True) or real-time (False).
            include_greeks: Request Greeks (requires option pricing model).
            timeout: Seconds to wait for data.

        Returns:
            OptionQuote object or None if contract not found.

        Example:
            >>> ibkr = IBKRDataSource()
            >>> quote = ibkr.get_option_quote('AAPL', '20260123', 230.0, 'C')
            >>> print(f"Bid: {quote.bid}, Ask: {quote.ask}")
            Bid: 15.5, Ask: 17.65
        """
        self._ensure_connected()
        self._rate_limit_wait()

        try:
            # Set market data type (3 = delayed, 1 = real-time)
            self._ib.reqMarketDataType(3 if delayed else 1)

            # Create and qualify option contract
            opt = self._create_option_contract(ticker, expiry, strike, right)
            qualified = self._ib.qualifyContracts(opt)

            if not qualified:
                logger.warning(f"Could not qualify option: {ticker} {expiry} {strike} {right}")
                return None

            # Request market data with optional Greeks (tick 106)
            generic_ticks = '106' if include_greeks else ''
            ticker_data = self._ib.reqMktData(opt, generic_ticks, False, False)
            self._ib.sleep(timeout)

            # Build result
            result = OptionQuote(
                underlying=ticker,
                expiry=expiry,
                strike=strike,
                right=right,
                con_id=opt.conId,
                bid=ticker_data.bid if not math.isnan(ticker_data.bid) else None,
                ask=ticker_data.ask if not math.isnan(ticker_data.ask) else None,
                last=ticker_data.last if not math.isnan(ticker_data.last) else None,
                close=ticker_data.close if not math.isnan(ticker_data.close) else None,
                volume=ticker_data.volume if ticker_data.volume and ticker_data.volume > 0 else None,
            )

            # Extract Greeks if available
            if include_greeks and ticker_data.modelGreeks:
                g = ticker_data.modelGreeks
                result.delta = g.delta
                result.gamma = g.gamma
                result.theta = g.theta
                result.vega = g.vega
                result.implied_vol = g.impliedVol

            # Cancel subscription
            self._ib.cancelMktData(opt)

            return result

        except Exception as e:
            logger.error(f"Error getting option quote: {e}")
            return None

    def get_option_chain_quotes(
        self,
        ticker: str,
        expiry: str,
        strikes: Optional[List[float]] = None,
        right: str = 'C',
        delayed: bool = True,
        max_strikes: int = 10,
    ) -> List[OptionQuote]:
        """
        Get quotes for multiple strikes in an option chain.

        Args:
            ticker: Underlying stock symbol.
            expiry: Expiration date (YYYYMMDD format).
            strikes: List of strikes to quote. If None, uses ATM +/- range.
            right: 'C' for Calls, 'P' for Puts.
            delayed: Use delayed data.
            max_strikes: Maximum number of strikes to quote.

        Returns:
            List of OptionQuote objects.
        """
        if strikes is None:
            # Get current price and find nearby strikes
            quote = self.get_current_quote(ticker)
            if quote and quote.get('last'):
                price = quote['last']
                all_strikes = self.get_option_strikes(ticker, near_price=price)
                strikes = all_strikes[:max_strikes]
            else:
                logger.warning(f"Could not get price for {ticker} to determine strikes")
                return []

        results = []
        for strike in strikes[:max_strikes]:
            quote = self.get_option_quote(ticker, expiry, strike, right, delayed)
            if quote:
                results.append(quote)
            time.sleep(0.2)  # Small delay between requests

        return results

    def get_option_contract_details(
        self,
        ticker: str,
        expiry: str,
        strike: float,
        right: str,
    ) -> Optional[Dict[str, Any]]:
        """
        Get detailed contract information for an option.

        Args:
            ticker: Underlying stock symbol.
            expiry: Expiration date (YYYYMMDD format).
            strike: Strike price.
            right: 'C' for Call, 'P' for Put.

        Returns:
            Dictionary with contract details or None.
        """
        self._ensure_connected()
        self._rate_limit_wait()

        try:
            opt = self._create_option_contract(ticker, expiry, strike, right)
            self._ib.qualifyContracts(opt)

            details = self._ib.reqContractDetails(opt)

            if details:
                d = details[0]
                return {
                    'underlying': ticker,
                    'expiry': expiry,
                    'strike': strike,
                    'right': right,
                    'con_id': opt.conId,
                    'local_symbol': opt.localSymbol,
                    'multiplier': opt.multiplier,
                    'trading_class': opt.tradingClass,
                    'long_name': d.longName,
                    'min_tick': d.minTick,
                    'valid_exchanges': d.validExchanges,
                    'market_name': d.marketName,
                }
            return None

        except Exception as e:
            logger.error(f"Error getting option contract details: {e}")
            return None

    # =========================================================================
    # Option Historical Prices (requires OPRA subscription $1.50/month)
    # =========================================================================

    def filter_interesting_options(
        self,
        ticker: str,
        filter_config: Optional[OptionFilter] = None,
        current_price: Optional[float] = None,
    ) -> List[Dict[str, Any]]:
        """
        Filter option chain to find "interesting" contracts based on criteria.

        This method helps reduce the number of contracts to fetch, since a full
        option chain can have hundreds of strike/expiration combinations.

        Args:
            ticker: Underlying stock symbol.
            filter_config: OptionFilter with criteria. Defaults to sensible values.
            current_price: Current stock price. If None, will fetch automatically.

        Returns:
            List of contract specs: [{'expiry': 'YYYYMMDD', 'strike': float, 'right': 'C'/'P'}, ...]

        Example:
            >>> ibkr = IBKRDataSource()
            >>> # Get ATM options expiring in 2-4 weeks
            >>> filter = OptionFilter(strike_range_pct=0.05, min_dte=14, max_dte=30)
            >>> contracts = ibkr.filter_interesting_options('AAPL', filter)
            >>> print(f"Found {len(contracts)} interesting contracts")
            Found 24 interesting contracts
        """
        self._ensure_connected()

        if filter_config is None:
            filter_config = OptionFilter()

        # Get current stock price if not provided
        if current_price is None:
            quote = self.get_current_quote(ticker)
            if quote and quote.get('last'):
                current_price = quote['last']
            elif quote and quote.get('close'):
                current_price = quote['close']
            else:
                logger.error(f"Cannot get current price for {ticker}")
                return []

        logger.info(f"Filtering options for {ticker} @ ${current_price:.2f}")

        # Get option chain parameters
        chains = self.get_option_chain_params(ticker)
        if not chains:
            return []

        # Use SMART exchange
        chain = next((c for c in chains if c.exchange == 'SMART'), chains[0])

        # Filter expirations by DTE
        today = date.today()
        valid_expiries = []

        if filter_config.specific_expiries:
            # Use specific expiries if provided
            valid_expiries = [e for e in filter_config.specific_expiries if e in chain.expirations]
        else:
            # Filter by DTE range
            for exp_str in chain.expirations:
                try:
                    exp_date = datetime.strptime(exp_str, '%Y%m%d').date()
                    dte = (exp_date - today).days
                    if filter_config.min_dte <= dte <= filter_config.max_dte:
                        valid_expiries.append(exp_str)
                except ValueError:
                    continue

        logger.info(f"  Expirations in range: {len(valid_expiries)}")

        # Filter strikes by range from current price
        low_strike = current_price * (1 - filter_config.strike_range_pct)
        high_strike = current_price * (1 + filter_config.strike_range_pct)

        # Apply absolute limits if specified
        if filter_config.min_strike:
            low_strike = max(low_strike, filter_config.min_strike)
        if filter_config.max_strike:
            high_strike = min(high_strike, filter_config.max_strike)

        valid_strikes = [s for s in chain.strikes if low_strike <= s <= high_strike]
        logger.info(f"  Strikes in range (${low_strike:.2f}-${high_strike:.2f}): {len(valid_strikes)}")

        # Build contract list
        contracts = []
        for expiry in valid_expiries:
            for strike in valid_strikes:
                for right in filter_config.rights:
                    contracts.append({
                        'underlying': ticker,
                        'expiry': expiry,
                        'strike': strike,
                        'right': right,
                    })

        logger.info(f"  Total contracts to fetch: {len(contracts)}")
        return contracts

    def fetch_option_historical_prices(
        self,
        ticker: str,
        expiry: str,
        strike: float,
        right: str,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
        interval: str = '15 mins',
        what_to_show: str = 'TRADES',
    ) -> List[OptionHistoricalBar]:
        """
        Fetch historical price bars for a single option contract.

        Args:
            ticker: Underlying stock symbol.
            expiry: Expiration date (YYYYMMDD format).
            strike: Strike price.
            right: 'C' for Call, 'P' for Put.
            start_date: Start date (default: 30 days ago).
            end_date: End date (default: today).
            interval: Bar size ('1 min', '5 mins', '15 mins', '1 hour', '1 day').
            what_to_show: Data type ('TRADES', 'MIDPOINT', 'BID', 'ASK').

        Returns:
            List of OptionHistoricalBar objects.

        Example:
            >>> ibkr = IBKRDataSource()
            >>> bars = ibkr.fetch_option_historical_prices(
            ...     'AAPL', '20260220', 250.0, 'C',
            ...     interval='15 mins'
            ... )
            >>> print(f"Got {len(bars)} bars")
        """
        self._ensure_connected()
        self._rate_limit_wait()

        if interval not in self.VALID_INTERVALS:
            logger.error(f"Invalid interval: {interval}. Valid: {self.VALID_INTERVALS}")
            return []

        # Default date range
        if end_date is None:
            end_date = date.today()
        if start_date is None:
            start_date = end_date - timedelta(days=30)

        try:
            # Create and qualify option contract
            opt = self._create_option_contract(ticker, expiry, strike, right)
            qualified = self._ib.qualifyContracts(opt)

            if not qualified:
                logger.warning(f"Cannot qualify option: {ticker} {expiry} {strike} {right}")
                return []

            # Calculate duration string
            days = (end_date - start_date).days + 1
            if days <= 1:
                duration = '1 D'
            elif days <= 7:
                duration = f'{days} D'
            elif days <= 30:
                duration = f'{math.ceil(days/7)} W'
            elif days <= 365:
                duration = f'{math.ceil(days/30)} M'
            else:
                duration = f'{math.ceil(days/365)} Y'

            end_datetime = datetime.combine(end_date, datetime.max.time())

            logger.debug(f"Fetching {ticker} {expiry} {strike}{right} from {start_date} to {end_date}")

            bars = self._price_request(
                "history", self._ib.reqHistoricalData, opt, retry=False,
                endDateTime=end_datetime,
                durationStr=duration,
                barSizeSetting=interval,
                whatToShow=what_to_show,
                useRTH=True,
                formatDate=1,
            )

            if not bars:
                logger.warning(f"No data returned for {ticker} {expiry} {strike} {right}")
                return []

            # Convert to OptionHistoricalBar
            result = []
            for bar in bars:
                bar_dt = bar.date if isinstance(bar.date, datetime) else datetime.strptime(str(bar.date), '%Y-%m-%d')
                result.append(OptionHistoricalBar(
                    underlying=ticker,
                    expiry=expiry,
                    strike=strike,
                    right=right,
                    datetime=bar_dt,
                    open=bar.open,
                    high=bar.high,
                    low=bar.low,
                    close=bar.close,
                    volume=bar.volume,
                    wap=getattr(bar, 'wap', None) or getattr(bar, 'average', None),
                    bar_count=getattr(bar, 'barCount', None),
                ))

            logger.info(f"Fetched {len(result)} bars for {ticker} {expiry} {strike}{right}")
            return result

        except Exception as e:
            logger.error(f"Error fetching option historical prices: {e}")
            return []

    def fetch_multiple_option_historical_prices(
        self,
        contracts: List[Dict[str, Any]],
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
        interval: str = '15 mins',
        what_to_show: str = 'TRADES',
        delay_between_requests: float = 0.5,
    ) -> Dict[str, List[OptionHistoricalBar]]:
        """
        Fetch historical prices for multiple option contracts.

        Use filter_interesting_options() first to get the contract list.

        Args:
            contracts: List of contract specs from filter_interesting_options().
            start_date: Start date.
            end_date: End date.
            interval: Bar size.
            what_to_show: Data type.
            delay_between_requests: Seconds between requests (rate limiting).

        Returns:
            Dict mapping contract key to list of bars.
            Key format: "{ticker}_{expiry}_{strike}_{right}"

        Example:
            >>> ibkr = IBKRDataSource()
            >>> filter = OptionFilter(strike_range_pct=0.05, max_dte=30)
            >>> contracts = ibkr.filter_interesting_options('AAPL', filter)
            >>> data = ibkr.fetch_multiple_option_historical_prices(contracts[:10])
            >>> print(f"Fetched data for {len(data)} contracts")
        """
        result = {}
        total = len(contracts)

        for i, contract in enumerate(contracts, 1):
            ticker = contract['underlying']
            expiry = contract['expiry']
            strike = contract['strike']
            right = contract['right']

            key = f"{ticker}_{expiry}_{strike}_{right}"
            logger.info(f"[{i}/{total}] Fetching {key}...")

            bars = self.fetch_option_historical_prices(
                ticker=ticker,
                expiry=expiry,
                strike=strike,
                right=right,
                start_date=start_date,
                end_date=end_date,
                interval=interval,
                what_to_show=what_to_show,
            )

            if bars:
                result[key] = bars

            # Rate limiting
            if i < total:
                time.sleep(delay_between_requests)

        logger.info(f"Fetched historical data for {len(result)}/{total} contracts")
        return result

    # =========================================================================
    # Market Scanner Methods (for unusual options activity detection)
    # =========================================================================

    # Available Option-related scan codes
    OPTION_SCAN_CODES = {
        # Implied Volatility
        'TOP_OPT_IMP_VOLAT_GAIN': 'Top Option IV Gainers',
        'TOP_OPT_IMP_VOLAT_LOSE': 'Top Option IV Losers',
        'HIGH_OPT_IMP_VOLAT': 'High Option Implied Volatility',
        'LOW_OPT_IMP_VOLAT': 'Low Option Implied Volatility',
        'HIGH_OPT_IMP_VOLAT_OVER_HIST': 'High IV Over Historical',
        'LOW_OPT_IMP_VOLAT_OVER_HIST': 'Low IV Over Historical',
        # Volume
        'TOP_OPT_VOLUME': 'Top Option Volume',
        'OPT_VOLUME_MOST_ACTIVE': 'Most Active Options',
        'HIGH_OPT_VOLUME_PUT_CALL_RATIO': 'High Option Volume P/C Ratio',
        'LOW_OPT_VOLUME_PUT_CALL_RATIO': 'Low Option Volume P/C Ratio',
        # Open Interest
        'TOP_OPT_OPEN_INTEREST': 'Top Open Interest',
        'OPT_OPEN_INTEREST_MOST_ACTIVE': 'Most Active by OI',
        'HIGH_OPT_OPEN_INTEREST_PUT_CALL_RATIO': 'High OI P/C Ratio',
        'LOW_OPT_OPEN_INTEREST_PUT_CALL_RATIO': 'Low OI P/C Ratio',
        # Stock-related (useful for finding stocks with unusual option activity)
        'HOT_BY_OPT_VOLUME': 'Stocks Hot by Option Volume',
        'HIGH_VS_13W_HL': 'High vs 13-Week High/Low',
    }

    def get_scanner_parameters(self) -> Optional[str]:
        """
        Get all available scanner parameters as XML.

        This returns the full list of available scan codes, instruments,
        locations, and filter tags. Useful for discovering available options.

        Returns:
            XML string with all scanner parameters, or None on error.
        """
        self._ensure_connected()

        try:
            xml = self._ib.reqScannerParameters()
            logger.info(f"Retrieved scanner parameters ({len(xml)} chars)")
            return xml
        except Exception as e:
            logger.error(f"Error getting scanner parameters: {e}")
            return None

    def scan_market(
        self,
        scan_code: str,
        instrument: str = 'STK',
        location: str = 'STK.US.MAJOR',
        above_price: Optional[float] = None,
        below_price: Optional[float] = None,
        above_volume: Optional[int] = None,
        market_cap_above: Optional[float] = None,
        market_cap_below: Optional[float] = None,
        additional_filters: Optional[List[tuple]] = None,
        max_results: int = 50,
    ) -> List[ScannerResult]:
        """
        Run a market scanner and return results.

        Args:
            scan_code: Scanner code (e.g., 'TOP_OPT_VOLUME', 'HOT_BY_OPT_VOLUME').
            instrument: Instrument type ('STK', 'OPT', 'FUT', etc.).
            location: Market location ('STK.US.MAJOR', 'STK.US', 'STK.NASDAQ', etc.).
            above_price: Minimum price filter.
            below_price: Maximum price filter.
            above_volume: Minimum volume filter.
            market_cap_above: Minimum market cap (in millions).
            market_cap_below: Maximum market cap (in millions).
            additional_filters: List of (tag, value) tuples for TagValue filters.
            max_results: Maximum results (capped at 50 by IBKR).

        Returns:
            List of ScannerResult objects.

        Example:
            >>> ibkr = IBKRDataSource()
            >>> # Find stocks with high option volume
            >>> results = ibkr.scan_market(
            ...     scan_code='HOT_BY_OPT_VOLUME',
            ...     above_price=10,
            ...     above_volume=1000000
            ... )
            >>> for r in results[:5]:
            ...     print(f"{r.rank}. {r.symbol}")
        """
        self._ensure_connected()
        self._rate_limit_wait()

        try:
            # Create scanner subscription
            sub = ScannerSubscription(
                instrument=instrument,
                locationCode=location,
                scanCode=scan_code,
                numberOfRows=min(max_results, 50),  # IBKR limit
            )

            # Apply built-in filters
            if above_price is not None:
                sub.abovePrice = above_price
            if below_price is not None:
                sub.belowPrice = below_price
            if above_volume is not None:
                sub.aboveVolume = above_volume
            if market_cap_above is not None:
                sub.marketCapAbove = market_cap_above
            if market_cap_below is not None:
                sub.marketCapBelow = market_cap_below

            # Build TagValue filters
            tag_values = []
            if additional_filters:
                for tag, value in additional_filters:
                    tag_values.append(TagValue(tag, str(value)))

            # Run scanner
            logger.info(f"Running scanner: {scan_code} on {location}")
            scan_data = self._ib.reqScannerData(sub, [], tag_values)

            # Convert to ScannerResult objects
            results = []
            for i, sd in enumerate(scan_data):
                contract = sd.contractDetails.contract
                result = ScannerResult(
                    symbol=contract.symbol,
                    sec_type=contract.secType,
                    exchange=contract.exchange,
                    currency=contract.currency,
                    rank=sd.rank,
                    distance=sd.distance if hasattr(sd, 'distance') else None,
                    benchmark=sd.benchmark if hasattr(sd, 'benchmark') else None,
                    projection=sd.projection if hasattr(sd, 'projection') else None,
                    legs=sd.legsStr if hasattr(sd, 'legsStr') else None,
                    con_id=contract.conId,
                    local_symbol=contract.localSymbol,
                )

                # Add option-specific fields if applicable
                if contract.secType == 'OPT':
                    result.expiry = contract.lastTradeDateOrContractMonth
                    result.strike = contract.strike
                    result.right = contract.right

                results.append(result)

            logger.info(f"Scanner returned {len(results)} results")
            return results

        except Exception as e:
            logger.error(f"Error running scanner {scan_code}: {e}")
            return []

    def scan_unusual_option_volume(
        self,
        above_price: float = 5.0,
        above_volume: int = 500000,
        location: str = 'STK.US.MAJOR',
    ) -> List[ScannerResult]:
        """
        Scan for stocks with unusually high option volume.

        Similar to Unusual Whales' basic unusual activity detection.

        Args:
            above_price: Minimum stock price.
            above_volume: Minimum average volume.
            location: Market location.

        Returns:
            List of stocks sorted by option volume activity.
        """
        return self.scan_market(
            scan_code='HOT_BY_OPT_VOLUME',
            instrument='STK',
            location=location,
            above_price=above_price,
            above_volume=above_volume,
        )

    def scan_high_iv_stocks(
        self,
        above_price: float = 5.0,
        location: str = 'STK.US.MAJOR',
    ) -> List[ScannerResult]:
        """
        Scan for stocks with high implied volatility.

        Args:
            above_price: Minimum stock price.
            location: Market location.

        Returns:
            List of stocks sorted by IV.
        """
        return self.scan_market(
            scan_code='HIGH_OPT_IMP_VOLAT',
            instrument='STK',
            location=location,
            above_price=above_price,
        )

    def scan_iv_gainers(
        self,
        above_price: float = 5.0,
        location: str = 'STK.US.MAJOR',
    ) -> List[ScannerResult]:
        """
        Scan for stocks with biggest IV increases.

        Useful for detecting upcoming events or unusual activity.

        Args:
            above_price: Minimum stock price.
            location: Market location.

        Returns:
            List of stocks sorted by IV change.
        """
        return self.scan_market(
            scan_code='TOP_OPT_IMP_VOLAT_GAIN',
            instrument='STK',
            location=location,
            above_price=above_price,
        )

    def scan_iv_over_historical(
        self,
        above_price: float = 5.0,
        location: str = 'STK.US.MAJOR',
    ) -> List[ScannerResult]:
        """
        Scan for stocks where IV is elevated vs historical volatility.

        High IV/HV ratio often indicates expected moves (earnings, events).

        Args:
            above_price: Minimum stock price.
            location: Market location.

        Returns:
            List of stocks sorted by IV/HV ratio.
        """
        return self.scan_market(
            scan_code='HIGH_OPT_IMP_VOLAT_OVER_HIST',
            instrument='STK',
            location=location,
            above_price=above_price,
        )

    def scan_high_put_call_ratio(
        self,
        above_price: float = 5.0,
        by_volume: bool = True,
        location: str = 'STK.US.MAJOR',
    ) -> List[ScannerResult]:
        """
        Scan for stocks with high put/call ratio.

        High P/C ratio may indicate bearish sentiment or hedging.

        Args:
            above_price: Minimum stock price.
            by_volume: Use volume (True) or open interest (False).
            location: Market location.

        Returns:
            List of stocks sorted by P/C ratio.
        """
        scan_code = ('HIGH_OPT_VOLUME_PUT_CALL_RATIO' if by_volume
                     else 'HIGH_OPT_OPEN_INTEREST_PUT_CALL_RATIO')
        return self.scan_market(
            scan_code=scan_code,
            instrument='STK',
            location=location,
            above_price=above_price,
        )

    def scan_low_put_call_ratio(
        self,
        above_price: float = 5.0,
        by_volume: bool = True,
        location: str = 'STK.US.MAJOR',
    ) -> List[ScannerResult]:
        """
        Scan for stocks with low put/call ratio.

        Low P/C ratio may indicate bullish sentiment.

        Args:
            above_price: Minimum stock price.
            by_volume: Use volume (True) or open interest (False).
            location: Market location.

        Returns:
            List of stocks sorted by P/C ratio (ascending).
        """
        scan_code = ('LOW_OPT_VOLUME_PUT_CALL_RATIO' if by_volume
                     else 'LOW_OPT_OPEN_INTEREST_PUT_CALL_RATIO')
        return self.scan_market(
            scan_code=scan_code,
            instrument='STK',
            location=location,
            above_price=above_price,
        )

    def run_multiple_scans(
        self,
        scan_codes: List[str],
        above_price: float = 5.0,
        location: str = 'STK.US.MAJOR',
        delay_between_scans: float = 1.0,
    ) -> Dict[str, List[ScannerResult]]:
        """
        Run multiple scanners and aggregate results.

        Args:
            scan_codes: List of scan codes to run.
            above_price: Minimum stock price for all scans.
            location: Market location for all scans.
            delay_between_scans: Delay between scans (rate limiting).

        Returns:
            Dictionary mapping scan_code to results.
        """
        results = {}

        for i, code in enumerate(scan_codes):
            logger.info(f"Running scan {i+1}/{len(scan_codes)}: {code}")

            results[code] = self.scan_market(
                scan_code=code,
                location=location,
                above_price=above_price,
            )

            if i < len(scan_codes) - 1:
                time.sleep(delay_between_scans)

        return results

    def find_unusual_activity_candidates(
        self,
        above_price: float = 5.0,
        location: str = 'STK.US.MAJOR',
    ) -> List[Dict[str, Any]]:
        """
        Find stocks with unusual options activity by combining multiple scans.

        This is similar to what Unusual Whales provides, but using IBKR's
        built-in scanners. Combines:
        - High option volume
        - IV gainers
        - High IV vs historical
        - Extreme P/C ratios

        Args:
            above_price: Minimum stock price.
            location: Market location.

        Returns:
            List of candidates with combined scores.
        """
        logger.info("Running unusual activity scan suite...")

        # Run multiple scans
        scans = self.run_multiple_scans(
            scan_codes=[
                'HOT_BY_OPT_VOLUME',
                'TOP_OPT_IMP_VOLAT_GAIN',
                'HIGH_OPT_IMP_VOLAT_OVER_HIST',
                'HIGH_OPT_VOLUME_PUT_CALL_RATIO',
                'LOW_OPT_VOLUME_PUT_CALL_RATIO',
            ],
            above_price=above_price,
            location=location,
        )

        # Count appearances across scans
        appearance_count = {}
        scan_details = {}

        for scan_code, results in scans.items():
            for result in results:
                symbol = result.symbol
                if symbol not in appearance_count:
                    appearance_count[symbol] = 0
                    scan_details[symbol] = {
                        'symbol': symbol,
                        'scans_appeared': [],
                        'best_rank': 999,
                    }

                appearance_count[symbol] += 1
                scan_details[symbol]['scans_appeared'].append(scan_code)
                scan_details[symbol]['best_rank'] = min(
                    scan_details[symbol]['best_rank'],
                    result.rank
                )

        # Build sorted list
        candidates = []
        for symbol, count in appearance_count.items():
            detail = scan_details[symbol]
            detail['appearance_count'] = count
            detail['score'] = count * 10 + (50 - detail['best_rank'])  # Simple scoring
            candidates.append(detail)

        # Sort by score (higher = more unusual)
        candidates.sort(key=lambda x: x['score'], reverse=True)

        logger.info(f"Found {len(candidates)} unusual activity candidates")
        return candidates

    def __enter__(self):
        """Context manager entry."""
        self.connect()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """Context manager exit."""
        self.disconnect()

    def __del__(self):
        """Cleanup on deletion."""
        self.disconnect()
