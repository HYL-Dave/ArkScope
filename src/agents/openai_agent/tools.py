"""
OpenAI Agents SDK tool wrappers.

Wraps the 18 tool functions with @function_tool decorator for use with
the OpenAI Agents SDK.
"""

from __future__ import annotations

import json
import logging
from functools import wraps
from typing import TYPE_CHECKING, Annotated, Any, Dict, List, Literal, Optional

from pydantic import Field
from src.tools.retained_read_results import SA_ARTICLE_DEFAULT_BODY_LIMIT
from src.sa.article_review_evidence import ResearchTarget

try:
    from agents import function_tool as _sdk_function_tool, RunContextWrapper
except ImportError:
    # Fallback for when openai-agents is not installed
    def _sdk_function_tool(fn, **kwargs):
        return fn
    RunContextWrapper = Any

if TYPE_CHECKING:
    from src.tools.data_access import DataAccessLayer

logger = logging.getLogger(__name__)


def function_tool(fn):
    from inspect import iscoroutinefunction
    from src.agents.shared.output_boundary import OutputBoundaryError
    from src.tools.result_policy import sanitize_tool_error

    @wraps(fn)
    def guarded(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except OutputBoundaryError as exc:
            raise OutputBoundaryError(exc.code) from None
        except Exception as exc:
            raise RuntimeError(sanitize_tool_error(exc)) from None

    @wraps(fn)
    async def guarded_async(*args, **kwargs):
        try:
            return await fn(*args, **kwargs)
        except OutputBoundaryError as exc:
            raise OutputBoundaryError(exc.code) from None
        except Exception as exc:
            raise RuntimeError(sanitize_tool_error(exc)) from None

    handler = guarded_async if iscoroutinefunction(fn) else guarded
    tool = _sdk_function_tool(handler, failure_error_function=None)
    if not hasattr(tool, "on_invoke_tool"):
        return tool
    invoke = tool.on_invoke_tool

    @wraps(invoke)
    async def safe_invoke(context, arguments):
        try:
            from src.agents.shared.output_events import check_output_value

            # The SDK parses/logs arguments before calling the Python handler.
            check_output_value(arguments)
            parsed = json.loads(arguments) if arguments else {}
            check_output_value(parsed)
            if tool.name in {"tool_get_fundamentals_analysis", "tool_get_detailed_financials", "tool_get_sa_company_data",
                             "tool_compare_financial_sources", "tool_get_sa_article_detail", "tool_get_portfolio_holdings",
                             "tool_get_sa_comment_focus", "tool_get_sa_holding_period", "tool_get_sa_article_review",
                             "tool_get_sa_article_review_evidence", "tool_get_sa_article_research"}:
                if not isinstance(parsed, dict) or set(parsed) - set(tool.params_json_schema["properties"]):
                    raise ValueError("financial_tool_arguments_invalid")
            return await invoke(context, arguments)
        except Exception as exc:
            from agents.tracing import get_current_span

            span = get_current_span()
            if span is not None:
                span.set_error({"message": "Tool execution failed", "data": None})
            return sanitize_tool_error(exc)

    # SDK handled-error logging includes its original exception and arguments.
    # Let it propagate directly here, before either logging or formatting it.
    tool.on_invoke_tool = safe_invoke
    return tool


def _serialize_result(result: Any, tool_name: str = "") -> str:
    """Admit by trusted result policy before adding the API boundary tags."""
    from src.agents.shared.security import wrap_tool_result
    from src.tools.result_policy import serialize_tool_result

    content = serialize_tool_result(result, tool_name=tool_name)
    return wrap_tool_result(content, tool_name)


def create_openai_tools(dal: "DataAccessLayer") -> List:
    """
    Create OpenAI function tools that are bound to a DataAccessLayer instance.

    Returns a list of @function_tool decorated functions ready for Agent.tools.
    """
    from src.tools.news_tools import (
        get_ticker_news,
        search_news_by_keyword,
        get_news_brief,
        search_news_advanced,
    )
    from src.tools.current_quote import get_current_quote
    from src.tools.price_tools import (
        get_ticker_prices,
        get_price_change,
        get_sector_performance,
    )
    from src.tools.options_tools import calculate_greeks
    from src.tools.financial_calculation_tools import (
        calculate_compound_growth,
        calculate_dcf,
        calculate_implied_valuation,
        calculate_peer_statistics,
        calculate_weighted_scenarios,
    )
    from src.tools.option_chain_tools import get_option_chain as _get_option_chain
    from src.tools.iv_skew_tools import get_iv_skew_analysis as _get_iv_skew_analysis
    from src.tools.portfolio_tools import get_portfolio_analysis as _get_portfolio_analysis
    from src.tools.portfolio_holdings_tools import get_portfolio_holdings as _get_portfolio_holdings
    from src.tools.earnings_tools import get_earnings_impact as _get_earnings_impact
    from src.tools.news_event_tools import (
        detect_event_chains,
        detect_news_volume_anomaly,
    )
    from src.tools.analysis_tools import (
        get_fundamentals_analysis,
        get_detailed_financials,
        get_peer_comparison,
        get_watchlist_overview,
        get_morning_brief,
    )
    from src.tools.sec_tools import (
        get_insider_trades,
    )
    from src.tools.analyst_tools import get_analyst_consensus
    from src.tools.report_tools import (
        save_report as _save_report,
        list_reports as _list_reports,
        get_report as _get_report,
    )
    from src.tools.memory_tools import (
        save_memory as _save_memory,
        recall_memories as _recall_memories,
        list_memories as _list_memories,
        delete_memory as _delete_memory,
    )
    from src.tools.monitor_tools import scan_alerts as _scan_alerts
    from src.tools.freshness import check_data_freshness as _check_data_freshness
    from src.tools.data_coverage_tools import get_ticker_data_coverage as _get_ticker_data_coverage
    from src.tools.security_lifecycle_tools import (
        get_security_lifecycle_review as _get_security_lifecycle_review,
        list_security_lifecycle_reviews as _list_security_lifecycle_reviews,
    )
    from src.tools.sa_tools import (
        get_sa_alpha_picks as _get_sa_alpha_picks,
        get_sa_pick_detail as _get_sa_pick_detail,
        refresh_sa_alpha_picks as _refresh_sa_alpha_picks,
        get_sa_articles as _get_sa_articles,
        get_sa_article_detail as _get_sa_article_detail,
        get_sa_holding_period as _get_sa_holding_period,
        get_sa_article_review as _get_sa_article_review,
        get_sa_article_review_evidence as _get_sa_article_review_evidence,
        get_sa_article_research as _get_sa_article_research,
        get_sa_market_news as _get_sa_market_news,
        list_high_value_comments as _list_high_value_comments,
        get_sa_comment_focus as _get_sa_comment_focus,
        get_sa_feed as _get_sa_feed,
    )
    from src.tools.sa_digest_tools import (
        get_sa_digest as _get_sa_digest,
    )

    # ================================================================
    # News Tools
    # ================================================================

    @function_tool
    def tool_get_ticker_news(
        ticker: str,
        days: int = 30,
        source: Literal["auto", "ibkr", "massive"] = "auto",
        limit: int = 20,
        capture_id: Optional[str] = None,
        text_offset: int = 0,
        snapshot_id: Optional[str] = None,
    ) -> str:
        """Get recent news articles for a stock ticker. Returns up to `limit` most recent articles. The response includes `count` (total available) so you know if more exist.

        Args:
            ticker: Stock ticker symbol (e.g. NVDA, AMD)
            days: Lookback period in days (default: 30)
            source: Data source - auto, ibkr, or massive (default: auto)
            limit: Max articles to return, 1-500 (default: 20)
        """
        result = get_ticker_news(dal, ticker, days=days, source=source, limit=limit,
            **(dict(capture_id=capture_id, text_offset=text_offset, snapshot_id=snapshot_id) if capture_id else {}))
        return _serialize_result(result, "get_ticker_news")

    @function_tool
    def tool_search_news_by_keyword(
        keyword: str,
        days: int = 30,
        ticker: Optional[str] = None,
        limit: int = 20,
    ) -> str:
        """Search news articles by keyword using full-text search. Returns up to `limit` most recent matches.

        Args:
            keyword: Search keyword (supports multi-word)
            days: Lookback period in days (default: 30)
            ticker: Optionally filter by ticker
            limit: Max articles to return, 1-500 (default: 20)
        """
        result = search_news_by_keyword(dal, keyword, days=days, ticker=ticker, limit=limit)
        return _serialize_result(result, "search_news_by_keyword")

    # ================================================================
    # News Tools — Smart Data Retrieval
    # ================================================================

    @function_tool
    def tool_get_news_brief(
        tickers: Optional[List[str]] = None,
        days: int = 7,
    ) -> str:
        """Get a lightweight news overview for multiple tickers: article count, avg sentiment, avg risk, date range. Call this FIRST before get_ticker_news() to decide which tickers need detailed investigation. Very fast, minimal output.

        Args:
            tickers: List of ticker symbols (default: watchlist from config)
            days: Lookback period in days (default: 7)
        """
        result = get_news_brief(dal, tickers=tickers, days=days)
        return _serialize_result(result, "get_news_brief")

    @function_tool
    def tool_search_news_advanced(
        query: str = "",
        tickers: Optional[List[str]] = None,
        days: int = 30,
        limit: int = 20,
    ) -> str:
        """Advanced raw-news search combining full-text search, tickers, and date range.

        Args:
            query: Full-text search query
            tickers: Filter by multiple tickers
            days: Lookback period in days (default: 30)
            limit: Max articles to return (default: 20)
        """
        result = search_news_advanced(
            dal, query=query, tickers=tickers, days=days,
            limit=limit,
        )
        return _serialize_result(result, "search_news_advanced")

    # ================================================================
    # Price Tools
    # ================================================================

    @function_tool
    def tool_get_ticker_prices(
        ticker: str,
        interval: str = "15min",
        days: int = 30
    ) -> str:
        """Get OHLCV price bars for a stock ticker.

        Args:
            ticker: Stock ticker symbol
            interval: Bar interval - 15min, 1h, or 1d (default: 15min)
            days: Lookback period in days (default: 30)
        """
        result = get_ticker_prices(dal, ticker, interval=interval, days=days)
        return _serialize_result(result, "get_ticker_prices")

    # The SDK preserves Field metadata, but strips a standalone StrictInt marker.
    @function_tool
    def tool_get_current_quote(
        ticker: str, source: str = "auto",
        max_age_seconds: Annotated[int, Field(strict=True)] = 60,
    ) -> str:
        """Get a read-through current quote for a stock ticker.

        source='auto' tries IBKR first and may fall back to latest local bar.
        source='ibkr' is strict IBKR snapshot.
        source='local' returns latest stored local bar only.
        Price basis, feed mode and timestamp are separate. stale=null is unknown.
        max_age_seconds limits evidenced trade age, not acquisition time.
        """
        result = get_current_quote(dal, ticker, source=source, max_age_seconds=max_age_seconds)
        return _serialize_result(result, "get_current_quote")

    @function_tool
    def tool_get_price_change(ticker: str, days: int = 7) -> str:
        """Calculate price change percentage and high/low range for a ticker.

        Args:
            ticker: Stock ticker symbol
            days: Lookback period in days (default: 7)

        Returns change_pct, period_high, period_low, and total_volume.
        """
        result = get_price_change(dal, ticker, days=days)
        return _serialize_result(result, "get_price_change")

    @function_tool
    def tool_get_sector_performance(sector: str, days: int = 7) -> str:
        """Calculate average performance of all tickers in a sector.

        Args:
            sector: Sector name (e.g. AI_CHIPS, FINTECH, EV, SPACE)
            days: Lookback period in days (default: 7)

        Returns avg_change_pct, best/worst ticker, and per-ticker details.
        """
        result = get_sector_performance(dal, sector, days=days)
        return _serialize_result(result, "get_sector_performance")

    # ================================================================
    # Options Tools
    # ================================================================

    @function_tool
    def tool_calculate_greeks(
        S: float,
        K: float,
        T: float,
        r: float,
        sigma: float,
        option_type: str = "C"
    ) -> str:
        """Calculate Black-Scholes Greeks for an option.

        Args:
            S: Spot price of the underlying
            K: Strike price
            T: Time to expiry in years (e.g. 0.25 for 3 months)
            r: Risk-free rate (e.g. 0.05 for 5%)
            sigma: Volatility (e.g. 0.30 for 30%)
            option_type: C for call, P for put (default: C)

        Returns delta, gamma, theta, vega, and rho.
        """
        result = calculate_greeks(S=S, K=K, T=T, r=r, sigma=sigma, option_type=option_type)
        return _serialize_result(result, "calculate_greeks")

    @function_tool
    def tool_calculate_compound_growth(
        start_value: float,
        end_value: float,
        periods: float,
    ) -> str:
        """Calculate total change and compound growth from explicit values."""
        result = calculate_compound_growth(
            start_value=start_value,
            end_value=end_value,
            periods=periods,
        )
        return _serialize_result(result, "calculate_compound_growth")

    @function_tool
    def tool_calculate_dcf(
        free_cash_flows: List[float],
        discount_rate: float,
        terminal_growth_rate: float,
        cash: float = 0.0,
        total_debt: float = 0.0,
        shares_outstanding: Optional[float] = None,
        current_price: Optional[float] = None,
    ) -> str:
        """Calculate an explicit DCF projection and EV-to-equity bridge."""
        result = calculate_dcf(
            free_cash_flows=free_cash_flows,
            discount_rate=discount_rate,
            terminal_growth_rate=terminal_growth_rate,
            cash=cash,
            total_debt=total_debt,
            shares_outstanding=shares_outstanding,
            current_price=current_price,
        )
        return _serialize_result(result, "calculate_dcf")

    @function_tool
    def tool_calculate_peer_statistics(
        values: List[float],
        target_value: Optional[float] = None,
    ) -> str:
        """Calculate deterministic peer statistics and population-z-score outliers."""
        result = calculate_peer_statistics(
            values=values,
            target_value=target_value,
        )
        return _serialize_result(result, "calculate_peer_statistics")

    @function_tool
    def tool_calculate_implied_valuation(
        target_metric: float,
        multiples: List[float],
        value_basis: Literal["enterprise_value", "equity_value"],
        cash: float = 0.0,
        total_debt: float = 0.0,
        shares_outstanding: Optional[float] = None,
        current_price: Optional[float] = None,
    ) -> str:
        """Apply explicit multiples without conflating EV and equity value."""
        result = calculate_implied_valuation(
            target_metric=target_metric,
            multiples=multiples,
            value_basis=value_basis,
            cash=cash,
            total_debt=total_debt,
            shares_outstanding=shares_outstanding,
            current_price=current_price,
        )
        return _serialize_result(result, "calculate_implied_valuation")

    @function_tool
    def tool_calculate_weighted_scenarios(
        values: List[float],
        weights: List[float],
        labels: Optional[List[str]] = None,
        current_price: Optional[float] = None,
    ) -> str:
        """Calculate a probability-weighted value from explicit scenarios."""
        result = calculate_weighted_scenarios(
            values=values,
            weights=weights,
            labels=labels,
            current_price=current_price,
        )
        return _serialize_result(result, "calculate_weighted_scenarios")

    @function_tool
    def tool_get_option_chain(
        ticker: str,
        expiry: Optional[str] = None,
        num_strikes: int = 10,
        max_expirations_for_term_structure: int = 6,
    ) -> str:
        """Get live option chain from IBKR: P/C ratio, max pain, OI concentration, IV term structure. Takes ~30 seconds.

        Args:
            ticker: Stock ticker symbol
            expiry: Target expiration YYYYMMDD (default: nearest with >=7 DTE)
            num_strikes: Strikes above/below ATM (default: 10)
            max_expirations_for_term_structure: Expirations for IV term structure (default: 6)
        """
        result = _get_option_chain(
            ticker=ticker, expiry=expiry,
            num_strikes=num_strikes,
            max_expirations_for_term_structure=max_expirations_for_term_structure,
        )
        return _serialize_result(result, "get_option_chain")

    @function_tool
    def tool_get_iv_skew_analysis(
        ticker: str,
        expiry: Optional[str] = None,
        num_strikes: int = 10,
    ) -> str:
        """Analyze IV skew: shape classification (put_skew/smile/call_skew/flat), 25-delta skew, gradient, term structure skew. Requires IBKR.

        Args:
            ticker: Stock ticker symbol
            expiry: Target expiration YYYYMMDD (default: nearest with >=7 DTE)
            num_strikes: Strikes above/below ATM (default: 10)
        """
        result = _get_iv_skew_analysis(ticker=ticker, expiry=expiry, num_strikes=num_strikes)
        return _serialize_result(result, "get_iv_skew_analysis")

    # ================================================================
    # Raw news event tools
    # ================================================================

    @function_tool
    def tool_detect_news_volume_anomaly(
        ticker: str, days: int = 30, as_of_date: Optional[str] = None
    ) -> str:
        """Detect a raw news-volume anomaly for a ticker.

        Args:
            ticker: Stock ticker symbol
            days: Lookback period in days (default: 30)
            as_of_date: Anchor date YYYY-MM-DD (default: latest date in data)

        Returns the current count, historical mean, and z-score.
        """
        result = detect_news_volume_anomaly(dal, ticker, days=days, as_of_date=as_of_date)
        return _serialize_result(result, "detect_news_volume_anomaly")

    @function_tool
    def tool_detect_event_chains(ticker: str, days: int = 30) -> str:
        """Detect deterministic event sequences from raw news titles.

        Args:
            ticker: Stock ticker symbol
            days: Lookback period in days (default: 30)

        Returns sequences with typed unavailable impact.
        """
        result = detect_event_chains(dal, ticker, days=days)
        return _serialize_result(result, "detect_event_chains")

    # ================================================================
    # Analysis Tools
    # ================================================================

    @function_tool
    async def tool_get_fundamentals_analysis(
        ticker: str, period: str = "annual", freshness: str = "auto",
        max_age_seconds: Annotated[Optional[int], Field(strict=True)] = None,
        source: str = "auto",
        currency: str = "USD", statement: Optional[Literal["income_statement", "balance_sheet", "cash_flow_statement"]] = None,
        end_month: Optional[str] = None, observation_id: Optional[str] = None, read_id: Optional[str] = None,
        period_offset: Annotated[int, Field(strict=True)] = 0,
        period_limit: Annotated[int, Field(strict=True)] = 4,
    ) -> str:
        """Read selected SA/Financial Datasets statements and supported metrics with input gaps.

        Auto prefers eligible local observations; stored never fetches or writes.
        Refresh requires a named source. Financial Datasets acquisition may incur
        charges and requires the configured paid budget. SA failure never permits
        paid fallback. History pins require stored; SA observation_id also requires
        explicit SA and one statement. Pin read_id for subsequent pages, use one
        statement and period_limit=1 for bounded pages (maximum 8). Currency is not
        converted. SA month labels are not exact fiscal end days; unsupported
        ratios and missing valuation inputs are gaps, not zero values.
        """
        from src.fundamentals.execution import invoke_financial_tool
        result = await invoke_financial_tool(lambda: get_fundamentals_analysis(dal, ticker, period=period,
            freshness=freshness, max_age_seconds=max_age_seconds, source=source, currency=currency,
            statement=statement, end_month=end_month, observation_id=observation_id, read_id=read_id,
            period_offset=period_offset, period_limit=period_limit))
        from src.fundamentals.tool_results import apply_financial_result_budget
        return apply_financial_result_budget(_serialize_result(result, "get_fundamentals_analysis"), dal)

    @function_tool
    def tool_get_detailed_financials(
        ticker: str, freshness: str = "auto",
        max_age_seconds: Annotated[Optional[int], Field(strict=True)] = None,
    ) -> str:
        """Unavailable: detailed valuation is not ported to the common SA/FD reader.
        No acquisition occurs. Use get_fundamentals_analysis for statements and supported ratios.
        """
        result = get_detailed_financials(dal, ticker, freshness=freshness, max_age_seconds=max_age_seconds)
        return _serialize_result(result, "get_detailed_financials")

    @function_tool
    def tool_get_peer_comparison(
        ticker: Optional[str] = None,
        tickers: Optional[List[str]] = None,
        sector: Optional[str] = None,
    ) -> str:
        """Unavailable: comparable peer valuation inputs are not ported.
        No acquisition or ranking occurs. Use the common financial reader for individual statements.
        """
        result = get_peer_comparison(dal, ticker=ticker, tickers=tickers, sector=sector)
        return _serialize_result(result, "get_peer_comparison")

    def sec_function_tool(public):
        from functools import wraps
        from inspect import signature
        from src.sec_research.tool_execution import invoke_sec_tool
        parameters = signature(public)

        @wraps(public)
        async def invoke(*args, **kwargs):
            arguments = parameters.bind(*args, **kwargs)
            arguments.apply_defaults()
            result = await invoke_sec_tool(public.__name__, dict(arguments.arguments))
            return _serialize_result(result, public.__name__)

        invoke.__name__ = "tool_" + public.__name__
        return function_tool(invoke)

    from src.tools.sec_research_tools import list_sec_filings, get_sec_financial_facts, read_sec_filing

    @function_tool
    def tool_get_insider_trades(
        ticker: str,
        limit: int = 10,
    ) -> str:
        """Get recent insider trades (SEC Form 4) for a ticker. Fully parsed: insider name, title, transaction date, shares (negative=sale), price, and holdings before/after.

        Args:
            ticker: Stock ticker symbol
            limit: Maximum number of trades to return (default: 10)
        """
        result = get_insider_trades(ticker=ticker, limit=limit)
        return _serialize_result(result, "get_insider_trades")

    @function_tool
    def tool_get_watchlist_overview() -> str:
        """Get a summary of all watchlist tickers' current status.

        Returns ticker_count, sector breakdown, and top movers.
        """
        result = get_watchlist_overview(dal)
        return _serialize_result(result, "get_watchlist_overview")

    @function_tool
    def tool_get_morning_brief() -> str:
        """Generate a personalized morning briefing with holdings, sector highlights, and notable news.

        Returns date, holdings status, sector performance, and news highlights.
        """
        result = get_morning_brief(dal)
        return _serialize_result(result, "get_morning_brief")

    # ================================================================
    # Analyst Tools (Phase 11b)
    # ================================================================

    @function_tool
    def tool_get_analyst_consensus(ticker: str) -> str:
        """Get analyst consensus for a ticker: recommendation distribution (buy/hold/sell trend), last 4 quarters earnings (actual vs estimate with surprise %), upcoming earnings date and estimates, and analyst price target (if available). Uses Finnhub free API."""
        result = get_analyst_consensus(ticker=ticker)
        return _serialize_result(result, "get_analyst_consensus")

    # ================================================================
    # Portfolio Tools (Batch 3a)
    # ================================================================

    @function_tool
    def tool_get_portfolio_analysis(
        tickers: Optional[List[str]] = None,
        holdings_json: str = "",
    ) -> str:
        """Analyze portfolio or watchlist: P&L, beta vs SPY, correlation matrix, portfolio metrics (weighted beta, HHI, sector diversification).

        Args:
            tickers: List of ticker symbols (default: watchlist from config)
            holdings_json: Holdings as JSON string, e.g. '{"NVDA": {"qty": 100, "entry_price": 120.50}}'
        """
        holdings = None
        if holdings_json:
            try:
                holdings = json.loads(holdings_json)
            except (json.JSONDecodeError, TypeError):
                from src.agents.shared.output_boundary import OutputBoundaryError

                raise OutputBoundaryError("invalid_value") from None
        result = _get_portfolio_analysis(dal, tickers=tickers, holdings=holdings)
        return _serialize_result(result, "get_portfolio_analysis")

    @function_tool
    def tool_get_portfolio_holdings(
        account_id: Annotated[Optional[int], Field(strict=True)] = None,
        include_closed: Annotated[bool, Field(strict=True)] = False,
        row_offset: Annotated[int, Field(strict=True)] = 0,
        row_limit: Annotated[int, Field(strict=True)] = 10,
        snapshot_id: Optional[str] = None,
    ) -> str:
        """Read stored holdings, not live values. Totals cover all selected open positions.

        No sync/schema initialization. Continue with snapshot_id and row_offset;
        changed snapshots must be read again. row_limit defaults to 10.
        """
        result = _get_portfolio_holdings(
            account_id=account_id,
            include_closed=include_closed,
            row_offset=row_offset, row_limit=row_limit, snapshot_id=snapshot_id,
        )
        return _serialize_result(result, "get_portfolio_holdings")

    # ================================================================
    # Earnings Impact (Batch 3c)
    # ================================================================

    @function_tool
    def tool_get_earnings_impact(
        ticker: str,
        quarters: int = 4,
    ) -> str:
        """Describe retained release reactions using the local Finnhub calendar and exact US trading sessions.

        Five-session drift requires complete daily windows. Returns gaps and sample sizes,
        not a forecast; does not fetch or update data.

        Args:
            ticker: Stock ticker symbol
            quarters: Retained quarters to examine (default: 4; 1-999, calendar read limit)
        """
        result = _get_earnings_impact(dal, ticker=ticker, quarters=quarters)
        return _serialize_result(result, "get_earnings_impact")

    # ================================================================
    # Subagent Delegation
    # ================================================================

    @function_tool
    async def tool_delegate_to_subagent(
        subagent: str,
        task: str,
        context_json: str = "",
    ) -> str:
        """Delegate a subtask to a specialized subagent. Each subagent has its own model, system prompt, and tool subset. Returns structured JSON results.

        Available subagents:
        - code_analyst: Multi-step quantitative evidence review using existing ArkScope data tools
        - deep_researcher: Thorough multi-source investigation (news, prices, fundamentals, options, signals)
        - data_summarizer: Fast bulk data retrieval and concise summarization
        - reviewer: Critical analysis review — finds logical flaws, overlooked risks, confidence adjustment

        Args:
            subagent: Subagent name - code_analyst, deep_researcher, data_summarizer, or reviewer
            task: Natural language task description for the subagent
            context_json: Optional JSON data context from earlier tool calls (max 5000 chars)
        """
        from src.agents.shared.subagent import dispatch_subagent_async
        result = await dispatch_subagent_async(
            subagent_name=subagent,
            task=task,
            context_json=context_json,
            dal=dal,
        )
        return _serialize_result(result, "delegate_to_subagent")

    # ================================================================
    # Local Browser Tool (Phase 10) — conditional on config
    # ================================================================

    from ..config import get_agent_config
    from src.tools.web_tools import web_browse
    web_config = get_agent_config()

    @function_tool
    def tool_web_browse(
        url: str,
        wait_for: str = "networkidle",
        extract_links: bool = False,
        offset: int = 0,
        max_chars: int = 5000,
    ) -> str:
        """Browse a known URL with headless Chromium browser (Playwright). Supports pagination via offset/max_chars.

        Args:
            url: URL to browse
            wait_for: Page load wait strategy - networkidle, load, or domcontentloaded (default: networkidle)
            extract_links: Also extract page links (default: false)
            offset: Start position in chars for pagination (default: 0)
            max_chars: Max chars to return per call (default: 5000)
        """
        result = web_browse(
            url=url, wait_for=wait_for, extract_links=extract_links,
            offset=offset, max_chars=max_chars,
        )
        return _serialize_result(result, "web_browse")

    # ================================================================
    # Report Tools (Phase B)
    # ================================================================

    @function_tool
    def tool_save_report(
        title: str,
        tickers: List[str],
        report_type: str,
        summary: str,
        content: str,
        conclusion: Optional[str] = None,
        confidence: Optional[float] = None,
    ) -> str:
        """Save a research report after completing a thorough analysis. Persists full Markdown to data/reports/ and metadata to DB.

        Args:
            title: Report title (e.g. "AFRM Entry Analysis")
            tickers: List of analyzed ticker symbols
            report_type: Category - entry_analysis, sector_review, earnings_review, comparison, thesis, morning_brief, custom
            summary: 1-2 sentence conclusion
            content: Full Markdown report with analysis details
            conclusion: Trading conclusion - BUY, HOLD, SELL, WATCH, or NEUTRAL
            confidence: Confidence score 0-1
        """
        result = _save_report(
            dal, title=title, tickers=tickers, report_type=report_type,
            summary=summary, content=content, conclusion=conclusion,
            confidence=confidence,
        )
        return _serialize_result(result, "save_report")

    @function_tool
    def tool_list_reports(
        ticker: Optional[str] = None,
        days: int = 30,
        report_type: Optional[str] = None,
        limit: int = 20,
    ) -> str:
        """List saved research reports, optionally filtered by ticker or type.

        Args:
            ticker: Filter by ticker symbol
            days: Lookback period in days (default: 30)
            report_type: Filter by report type
            limit: Max reports to return (default: 20)
        """
        result = _list_reports(dal, ticker=ticker, days=days, report_type=report_type, limit=limit)
        return _serialize_result(result, "list_reports")

    @function_tool
    def tool_get_report(
        report_id: Optional[int] = None,
        file_path: Optional[str] = None,
    ) -> str:
        """Retrieve a saved research report by ID or file path.

        Args:
            report_id: Report ID from database
            file_path: Relative path to Markdown file
        """
        result = _get_report(dal, report_id=report_id, file_path=file_path)
        return _serialize_result(result, "get_report")

    # ================================================================
    # Memory Tools (Phase 15)
    # ================================================================

    @function_tool
    def tool_save_memory(
        title: str,
        content: str,
        category: str = "note",
        tickers: Optional[List[str]] = None,
        tags: Optional[List[str]] = None,
        importance: int = 5,
    ) -> str:
        """Save a piece of knowledge to long-term memory for future recall. Use after completing analyses, discovering insights, or when the user asks to remember something. Memories persist across sessions.

        Args:
            title: Short descriptive title for this memory
            content: Full content to remember (Markdown supported)
            category: Memory category - analysis, insight, preference, fact, or note (default: note)
            tickers: Related ticker symbols
            tags: Free-form tags for categorization
            importance: Importance 1-10 (10=critical, 5=normal, 1=trivial)
        """
        result = _save_memory(
            dal, title=title, content=content, category=category,
            tickers=tickers, tags=tags, importance=importance,
            source="agent_auto",
        )
        return _serialize_result(result, "save_memory")

    @function_tool
    def tool_recall_memories(
        query: str = "",
        category: Optional[str] = None,
        tickers: Optional[List[str]] = None,
        tags: Optional[List[str]] = None,
        days: int = 90,
        limit: int = 10,
    ) -> str:
        """Search long-term memory for relevant past knowledge. Use when the user references past analyses, asks 'what did we discuss about X', or when you need context from previous sessions.

        Args:
            query: Search query (keywords or natural language)
            category: Filter by category - analysis, insight, preference, fact, or note
            tickers: Filter by related tickers
            tags: Filter by tags
            days: Lookback period in days (default: 90)
            limit: Max memories to return (default: 10)
        """
        result = _recall_memories(
            dal, query=query, category=category,
            tickers=tickers, tags=tags, days=days, limit=limit,
        )
        return _serialize_result(result, "recall_memories")

    @function_tool
    def tool_list_memories(
        category: Optional[str] = None,
        days: int = 90,
        limit: int = 20,
    ) -> str:
        """List saved memories (metadata only, no full content).

        Args:
            category: Filter by category - analysis, insight, preference, fact, or note
            days: Lookback period in days (default: 90)
            limit: Max memories to return (default: 20)
        """
        result = _list_memories(dal, category=category, days=days, limit=limit)
        return _serialize_result(result, "list_memories")

    @function_tool
    def tool_delete_memory(memory_id: int) -> str:
        """Delete a memory by its ID.

        Args:
            memory_id: Memory ID to delete
        """
        result = _delete_memory(dal, memory_id=memory_id)
        return _serialize_result(result, "delete_memory")

    # ================================================================
    # Monitor Tools (Phase E1)
    # ================================================================

    @function_tool
    def tool_scan_alerts(tickers: str = "") -> str:
        """Scan watchlist or specific tickers for price, sentiment, signal, and sector alerts.

        Args:
            tickers: Comma-separated ticker symbols (empty = scan full watchlist from config)
        """
        result = _scan_alerts(dal, tickers=tickers)
        return _serialize_result(result, "scan_alerts")

    # ================================================================
    # Data Freshness
    # ================================================================

    @function_tool
    def tool_check_data_freshness() -> str:
        """Check health and freshness of all data sources (news, prices, IV, fundamentals).

        Returns staleness status, latest data timestamps, and record counts.
        Use to verify data quality before analysis.
        """
        result = _check_data_freshness(dal)
        return _serialize_result(result, "check_data_freshness")

    @function_tool
    def tool_get_ticker_data_coverage(ticker: str, target_date: Optional[str] = None) -> str:
        """Explain local data coverage for a ticker.

        Args:
            ticker: Stock ticker symbol
            target_date: Optional YYYY-MM-DD date to explain missing price bars

        Returns latest local price/news/IV/fundamentals dates and whether missing
        price data on target_date is expected (weekend/US market holiday) or a
        local data gap. Read-only; never fetches provider data.
        """
        result = _get_ticker_data_coverage(ticker=ticker, target_date=target_date)
        return _serialize_result(result, "get_ticker_data_coverage")

    # ================================================================
    # SA Alpha Picks (Phase 11c)
    # ================================================================

    @function_tool
    def tool_get_sa_alpha_picks(status: str = "all", sector: str = "") -> str:
        """Get Seeking Alpha Alpha Picks portfolio with return %, sector, rating, freshness.

        Args:
            status: Filter: 'all' (default), 'current', or 'closed'
            sector: Filter by sector prefix (e.g. 'Tech')
        """
        result = _get_sa_alpha_picks(
            dal, status=status, sector=sector or None,
        )
        return _serialize_result(result, "get_sa_alpha_picks")

    @function_tool
    def tool_get_sa_pick_detail(
        symbol: str, picked_date: str = "", related_offset: Annotated[int, Field(strict=True)] = 0,
    ) -> str:
        """Get detail report for a specific Alpha Pick.

        articles.entry and articles.exit identify selection and sale/removal
        articles for this investment, with event dates and association evidence.
        articles.related has no confirmed event role. Read content with
        tool_get_sa_article_detail.

        Args:
            symbol: Stock ticker symbol (e.g. NVDA)
            picked_date: Specific pick date (YYYY-MM-DD). Omit for latest current.
            related_offset: Related-article page offset. Follow articles.related_pagination.next_offset; event links stay included.
        """
        result = _get_sa_pick_detail(
            dal, symbol=symbol, picked_date=picked_date or None, related_offset=related_offset,
        )
        return _serialize_result(result, "get_sa_pick_detail")

    @function_tool
    def tool_refresh_sa_alpha_picks() -> str:
        """Return cached Alpha Picks state (current + closed picks, freshness) + a refresh_hint. Read-only: the Chrome extension does the actual refresh; does not scrape, write config, or change the watchlist."""
        result = _refresh_sa_alpha_picks(dal)
        return _serialize_result(result, "refresh_sa_alpha_picks")

    @function_tool
    def tool_get_sa_articles(
        ticker: str = "", keyword: str = "", article_type: str = "", limit: int = 10
    ) -> str:
        """Search SA Alpha Picks articles by exact ticker association, keyword or type.

        Results preserve entry/exit/related roles, auto/user/provider/legacy
        association origin and evidence_codes; never infer an event from related.
        """
        result = _get_sa_articles(
            dal,
            ticker=ticker or None,
            keyword=keyword or None,
            article_type=article_type or None,
            limit=limit,
        )
        return _serialize_result(result, "get_sa_articles")

    @function_tool
    def tool_get_sa_holding_period(period_id: str, view: Literal["timeline", "articles", "tranches"] = "timeline",
                                   offset: Annotated[int, Field(strict=True)] = 0,
                                   limit: Annotated[int, Field(strict=True)] = 5, snapshot_id: Optional[str] = None) -> str:
        """Read retained period/focus and paged evidence. Never acquire. Continue with snapshot_id."""
        return _serialize_result(_get_sa_holding_period(dal, period_id, view=view, offset=offset,
                                  limit=limit, snapshot_id=snapshot_id), "get_sa_holding_period")

    @function_tool
    def tool_get_sa_article_review(batch_id: str,
        view: Literal["units", "articles", "decisions", "exceptions"] = "units",
        offset: Annotated[int, Field(strict=True)] = 0, limit: Annotated[int, Field(strict=True)] = 5,
        snapshot_id: Optional[str] = None) -> str:
        """Read a retained article review batch. Never start, resume or apply work."""
        return _serialize_result(_get_sa_article_review(dal, batch_id, view=view, offset=offset,
            limit=limit, snapshot_id=snapshot_id), "get_sa_article_review")

    @function_tool
    def tool_get_sa_article_review_evidence(decision_id: str,
        offset: Annotated[int, Field(strict=True)] = 0, limit: Annotated[int, Field(strict=True)] = 2,
        text_offset: Annotated[int, Field(strict=True)] = 0,
        text_limit: Annotated[int, Field(strict=True)] = 1000, snapshot_id: Optional[str] = None) -> str:
        """Read frozen original paragraphs and image evidence references, never fetch pixels."""
        return _serialize_result(_get_sa_article_review_evidence(dal, decision_id, offset=offset,
            limit=limit, text_offset=text_offset, text_limit=text_limit, snapshot_id=snapshot_id),
            "get_sa_article_review_evidence")

    @function_tool
    def tool_get_sa_article_research(target: ResearchTarget,
        section: Literal["stock_analysis", "recent_background", "incidental"] = "stock_analysis",
        q: Optional[str] = None, published_from: Optional[str] = None, published_to: Optional[str] = None,
        offset: Annotated[int, Field(strict=True)] = 0, limit: Annotated[int, Field(strict=True)] = 5,
        snapshot_id: Optional[str] = None) -> str:
        """Read separate stock, background or incidental research using a supplied canonical target."""
        return _serialize_result(_get_sa_article_research(dal, target.model_dump(mode="json"), section=section,
            q=q, published_from=published_from, published_to=published_to, offset=offset, limit=limit,
            snapshot_id=snapshot_id), "get_sa_article_research")

    @function_tool
    def tool_get_sa_article_detail(
        article_id: str, body_offset: Annotated[int, Field(strict=True)] = 0,
        body_limit: Annotated[int, Field(strict=True)] = SA_ARTICLE_DEFAULT_BODY_LIMIT,
        comment_offset: Annotated[int, Field(strict=True)] = 0,
        comment_limit: Annotated[int, Field(strict=True)] = 2,
        comment_id: Optional[str] = None, comment_text_offset: Annotated[int, Field(strict=True)] = 0,
        comment_text_limit: Annotated[int, Field(strict=True)] = 500, snapshot_id: Optional[str] = None,
        association_offset: Annotated[int, Field(strict=True)] = 0,
        association_limit: Annotated[int, Field(strict=True)] = 1,
    ) -> str:
        """Read stored article Markdown and flat comments with parent IDs. Never acquire.

        article_id comes from get_sa_feed article items. Continue with snapshot_id
        and returned offsets. Body/comment text offsets are Unicode characters;
        comment_offset counts rows. Set body_limit/comment_limit=0 to omit that
        section. For long comments use comment_id and comment_text_offset.
        Compact associations use association_offset; follow period_id with tool_get_sa_holding_period.
        Body/comment coverage is separate; snapshot changes require a fresh read.
        Image URLs are remote references, not image pixels or chart values.
        """
        result = _get_sa_article_detail(
            dal, article_id, body_offset=body_offset, body_limit=body_limit,
            comment_offset=comment_offset, comment_limit=comment_limit,
            comment_id=comment_id, comment_text_offset=comment_text_offset,
            comment_text_limit=comment_text_limit, snapshot_id=snapshot_id,
            association_offset=association_offset, association_limit=association_limit,
        )
        return _serialize_result(result, "get_sa_article_detail")

    @function_tool
    def tool_get_sa_market_news(
        ticker: str = "", keyword: str = "", limit: int = 20
    ) -> str:
        """Search local SA news. published_precision=date means a calendar date,
        not an exact timestamp; published_at is null for these items.
        """
        result = _get_sa_market_news(
            dal,
            ticker=ticker or None,
            keyword=keyword or None,
            limit=limit,
        )
        return _serialize_result(result, "get_sa_market_news")

    @function_tool
    def tool_list_high_value_comments(
        window_days: int = 7,
        ticker: str = "",
        min_score: float = 2.0,
        limit: int = 20,
    ) -> str:
        """List high-scoring SA comments (rule-based extraction).

        Returns ranked comments with ticker_mentions, candidate_mentions,
        keyword_buckets (matched terms), high_value_score (0-10), and
        needs_verification flag. Use to surface community signals like
        earnings hints, eligibility queries, catalyst chatter.
        """
        result = _list_high_value_comments(
            dal,
            window_days=window_days,
            ticker=ticker or None,
            min_score=min_score,
            limit=limit,
        )
        return _serialize_result(result, "list_high_value_comments")

    @function_tool
    def tool_get_sa_comment_focus(
        window_days: int = 14,
        min_score: float = 2.0,
        limit: int = 10,
    ) -> str:
        """What the SA comment crowd is focused on lately — cross-ticker, deterministic.

        Rule-based aggregation over sa_comment_signals (NOT LLM sentiment):
        top_tickers ranked by recent high-value comment attention
        (sum_score desc, mention_count desc), top_keyword_buckets driving it,
        and candidate_watch (off-universe tickers gaining mentions). Each sample
        is traceable (comment/article ids + url). Use for portfolio-wide
        'what is SA discussing recently' questions; use tool_get_sa_digest for a
        single ticker. Returns empty_reason so empty != 'no attention'.
        """
        result = _get_sa_comment_focus(
            dal,
            window_days=window_days,
            min_score=min_score,
            limit=limit,
        )
        return _serialize_result(result, "get_sa_comment_focus")

    @function_tool
    def tool_get_sa_feed(
        q: str = "",
        ticker: str = "",
        item_type: str = "",
        days: int = 30,
        limit: int = 50,
        offset: int = 0,
        news_id: str = "", text_offset: int = 0, snapshot_id: str = "",
    ) -> str:
        """Unified Seeking Alpha evidence feed — SA analysis articles + market news.

        Newest-first, paginated, with per-type/per-day facets. Score-free; reads
        the local sa_capture.db. Pull recent SA coverage for a ticker or topic as
        evidence (cite item url / detail_route). A complete known-symbol q uses
        exact associations unless ticker is supplied; quotes force text search.
        Other q uses FTS5 (short or punctuated text falls back to LIKE).
        ticker filters exact associations; item_type = article | market_news | alpha_picks. For
        per-ticker comment attention use tool_get_sa_comment_focus; for one
        article's body + comments use tool_get_sa_article_detail. Supply news_id for stored market-news text;
        continue with next_offset as text_offset and the returned snapshot_id.
        """
        result = _get_sa_feed(
            dal,
            q=q or None,
            ticker=ticker or None,
            item_type=item_type or None,
            days=days,
            limit=limit,
            offset=offset,
            **({"news_id": news_id, "text_offset": text_offset, "snapshot_id": snapshot_id or None} if news_id else {}),
        )
        return _serialize_result(result, "get_sa_feed")

    @function_tool
    def tool_get_sa_digest(
        ticker: str,
        days: int = 14,
        max_articles: int = 5,
        max_news: int = 5,
        max_comments: int = 8,
        min_comment_score: float = 4.0,
    ) -> str:
        """Return a deterministic SA evidence pack for one ticker.

        Composes sa_articles + sa_market_news + sa_comment_signals over a
        configurable window. Returns recent_articles, high_discussion_news,
        high_value_comments split by ticker / candidate mentions,
        data_quality, and source_notes. needs_verification rows are kept —
        treat as investor opinion needing audit, not verified fact.
        """
        result = _get_sa_digest(
            dal,
            ticker=ticker,
            days=days,
            max_articles=max_articles,
            max_news=max_news,
            max_comments=max_comments,
            min_comment_score=min_comment_score,
        )
        return _serialize_result(result, "get_sa_digest")

    # macro_calendar tools (P1.2 commit 6)
    @function_tool
    def tool_get_economic_calendar(
        country: str = "",
        importance: str = "",
        days_back: int = 7,
        days_forward: int = 14,
        as_of: str = "",
        limit: int = 50,
    ) -> str:
        """List recent + upcoming economic events from the macro_calendar layer.

        Each row carries country, event_time (UTC), impact, actual / estimate
        / prev. Pass as_of (ISO timestamp) for lookahead-safe replay — events
        first observed AFTER as_of are excluded entirely. country/importance
        accept CSV (e.g. "US,CN").
        """
        from src.tools.macro_calendar_tools import get_economic_calendar
        result = get_economic_calendar(
            dal,
            country=country or None,
            importance=importance or None,
            days_back=days_back,
            days_forward=days_forward,
            as_of=as_of or None,
            limit=limit,
        )
        return _serialize_result(result, "get_economic_calendar")

    @function_tool
    def tool_get_macro_value(
        series_id: str,
        observation_date: str,
        as_of: str = "",
    ) -> str:
        """Point-in-time macro lookup with ALFRED vintage replay.

        Returns the value of a FRED series (CPIAUCNS, FEDFUNDS, GDP, UNRATE,
        DGS10, …) for a specific observation_date. Pass as_of (ISO YYYY-MM-DD)
        to read the value as it was known on that date — required for
        lookahead-safe backtesting.
        """
        from src.tools.macro_calendar_tools import get_macro_value
        result = get_macro_value(
            dal,
            series_id=series_id,
            observation_date=observation_date,
            as_of=as_of or None,
        )
        return _serialize_result(result, "get_macro_value")

    @function_tool
    def tool_list_security_lifecycle_reviews(
        ticker: Optional[str] = None,
        view: Literal["attention", "history"] = "attention",
        limit: int = 50,
        offset: int = 0,
    ) -> str:
        """List current tracking exceptions or history, source checks and actions. No provider or write."""
        result = _list_security_lifecycle_reviews(
            ticker=ticker,
            view=view,
            limit=limit,
            offset=offset,
        )
        return _serialize_result(result, "list_security_lifecycle_reviews")

    @function_tool
    def tool_get_security_lifecycle_review(review_id: str) -> str:
        """Read one operator review with source checks and actual application state. No provider or write."""
        result = _get_security_lifecycle_review(review_id=review_id)
        return _serialize_result(result, "get_security_lifecycle_review")

    # Return all tools as a list
    @function_tool
    def tool_get_sa_company_data(
        ticker: str,
        statement: Optional[Literal["income_statement", "balance_sheet", "cash_flow_statement"]] = None,
        view: Optional[Literal["annual", "quarterly", "snapshot"]] = None,
        currency: Optional[str] = None,
        observation_id: Optional[str] = None,
        row_offset: Annotated[int, Field(strict=True)] = 0,
        row_limit: Annotated[int, Field(strict=True)] = 20,
        column_offset: Annotated[int, Field(strict=True)] = 0,
        column_limit: Annotated[int, Field(strict=True)] = 4,
        dataset: Literal["financials", "valuation", "peers", "estimates", "revisions"] = "financials",
        table: Optional[str] = None,
    ) -> str:
        """Read captured SA financials, valuation, peers, annual estimates or revisions, local-only.

        Values retain provider display units and missing reasons; they are not
        rescaled. Month labels do not establish exact fiscal dates. Pin the
        returned observation_id for subsequent pages or historical reads.
        Forecasts, ratings and displayed peer selection are not filing facts.
        Snapshot time is not price time. statement/currency apply to financials
        only; use table IDs from available_tables to read research sections.
        """
        from src.tools.sa_company_tools import get_sa_company_data
        result = get_sa_company_data(dal, ticker, statement, view, currency, observation_id,
                                     row_offset, row_limit, column_offset, column_limit, dataset, table)
        return _serialize_result(result, "get_sa_company_data")

    @function_tool
    def tool_compare_financial_sources(
        ticker: str,
        statement: Literal["income_statement", "balance_sheet", "cash_flow_statement"] = "income_statement",
        period: Literal["annual", "quarterly"] = "annual",
        sources: Optional[list[Literal["seeking_alpha", "financial_datasets"]]] = None,
        end_month: Optional[str] = None, currency: str = "USD",
        row_offset: Annotated[int, Field(strict=True)] = 0,
        row_limit: Annotated[int, Field(strict=True)] = 3,
        comparison_id: Optional[str] = None,
    ) -> str:
        """Compare stored statement rows across enabled providers, without fetching or spending.

        Period/currency/scale and display rounding remain visible. A month match
        is not exact fiscal-date equivalence; deltas do not prove GAAP agreement,
        materiality or a cause. No mixed-source ratios. Pin comparison_id across
        pages; the old provider caches cannot promise historical reopening.
        """
        from src.tools.financial_comparison_tools import compare_financial_sources
        result = compare_financial_sources(dal, ticker, statement, period, sources, end_month,
                                           currency, row_offset, row_limit, comparison_id)
        return _serialize_result(result, "compare_financial_sources")

    tools = [
        tool_get_ticker_news,
        tool_search_news_by_keyword,
        tool_get_news_brief,
        tool_search_news_advanced,
        tool_get_ticker_prices,
        tool_get_current_quote,
        tool_get_price_change,
        tool_get_sector_performance,
        tool_calculate_greeks,
        tool_calculate_compound_growth,
        tool_calculate_dcf,
        tool_calculate_implied_valuation,
        tool_calculate_peer_statistics,
        tool_calculate_weighted_scenarios,
        tool_get_option_chain,
        tool_get_iv_skew_analysis,
        tool_detect_news_volume_anomaly,
        tool_detect_event_chains,
        tool_get_fundamentals_analysis,
        tool_get_detailed_financials,
        tool_get_peer_comparison,
        sec_function_tool(list_sec_filings),
        sec_function_tool(get_sec_financial_facts),
        sec_function_tool(read_sec_filing),
        tool_get_insider_trades,
        tool_get_watchlist_overview,
        tool_get_morning_brief,
        tool_get_analyst_consensus,
        tool_get_portfolio_analysis,
        tool_get_portfolio_holdings,
        tool_get_earnings_impact,
        tool_delegate_to_subagent,
        tool_save_report,
        tool_list_reports,
        tool_get_report,
        tool_save_memory,
        tool_recall_memories,
        tool_list_memories,
        tool_delete_memory,
        tool_scan_alerts,
        tool_check_data_freshness,
        tool_get_ticker_data_coverage,
        tool_list_security_lifecycle_reviews,
        tool_get_security_lifecycle_review,
        tool_get_sa_alpha_picks,
        tool_get_sa_pick_detail,
        tool_refresh_sa_alpha_picks,
        tool_get_sa_articles,
        tool_get_sa_article_detail,
        tool_get_sa_holding_period,
        tool_get_sa_article_review,
        tool_get_sa_article_review_evidence,
        tool_get_sa_article_research,
        tool_get_sa_market_news,
        tool_get_sa_company_data,
        tool_compare_financial_sources,
        tool_list_high_value_comments,
        tool_get_sa_comment_focus,
        tool_get_sa_feed,
        tool_get_sa_digest,
        # macro_calendar (P1.2 commit 6)
        tool_get_economic_calendar,
        tool_get_macro_value,
    ]

    # Conditionally add the local browser tool.
    if web_config.web_playwright:
        tools.append(tool_web_browse)

    return tools
