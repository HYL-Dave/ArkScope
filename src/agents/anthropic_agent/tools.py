"""
Anthropic SDK tool definitions and execution.

Provides tool schemas in Anthropic format and execute_tool() for dispatching.
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from src.tools.retained_read_results import SA_ARTICLE_DEFAULT_BODY_LIMIT

if TYPE_CHECKING:
    from src.tools.data_access import DataAccessLayer

logger = logging.getLogger(__name__)


def get_anthropic_tools() -> List[Dict[str, Any]]:
    """
    Get tool definitions in Anthropic format.

    Returns list of tool schemas for messages.create(tools=[...]).
    The local browser tool is conditionally included based on AgentConfig.
    """
    from ..config import get_agent_config
    config = get_agent_config()

    tools = [
        # News Tools
        {
            "name": "get_ticker_news",
            "description": "Get recent news articles for a stock ticker. Returns up to `limit` most recent articles (default 20). The response includes `count` (total available) so you know if more exist.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "capture_id": {"type": "string", "description": "Read this exact saved market-news source for the ticker, rather than listing"},
                    "text_offset": {"type": "integer", "description": "Continuation offset from that saved source"},
                    "snapshot_id": {"type": "string", "description": "First-page identity on continuation"},
                    "ticker": {
                        "type": "string",
                        "description": "Stock ticker symbol (e.g. NVDA, AMD)"
                    },
                    "days": {
                        "type": "integer",
                        "description": "Lookback period in days (default: 30)"
                    },
                    "source": {
                        "type": "string",
                        "enum": ["auto", "ibkr", "massive"],
                        "description": "Data source (default: auto)"
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Max articles to return, 1-500 (default: 20)"
                    }
                },
                "required": ["ticker"]
            }
        },
        {
            "name": "search_news_by_keyword",
            "description": "Search news articles by keyword using full-text search. Returns up to `limit` most recent matches.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "keyword": {
                        "type": "string",
                        "description": "Search keyword"
                    },
                    "days": {
                        "type": "integer",
                        "description": "Lookback period in days (default: 30)"
                    },
                    "ticker": {
                        "type": "string",
                        "description": "Optionally filter by ticker"
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Max articles to return, 1-500 (default: 20)"
                    }
                },
                "required": ["keyword"]
            }
        },
        # News Tools — Smart Data Retrieval
        {
            "name": "get_news_brief",
            "description": (
                "Get a lightweight news overview for multiple tickers: "
                "article count, avg sentiment, avg risk, date range. "
                "Call this FIRST before get_ticker_news() to decide which "
                "tickers need detailed investigation. Very fast, minimal output."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "tickers": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "List of ticker symbols (default: watchlist)"
                    },
                    "days": {
                        "type": "integer",
                        "description": "Lookback period in days (default: 7)"
                    }
                },
                "required": []
            }
        },
        {
            "name": "search_news_advanced",
            "description": (
                "Advanced news search combining full-text search + multi-ticker + "
                "date range. Use for cross-ticker theme searches "
                "(e.g. 'tariff impact' across AI_CHIPS sector). All filtering at DB level."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Full-text search query"
                    },
                    "tickers": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Filter by multiple tickers"
                    },
                    "days": {
                        "type": "integer",
                        "description": "Lookback period in days (default: 30)"
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Max articles to return (default: 20)"
                    }
                },
                "required": []
            }
        },
        # Price Tools
        {
            "name": "get_ticker_prices",
            "description": "Get OHLCV price bars for a stock ticker.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "ticker": {
                        "type": "string",
                        "description": "Stock ticker symbol"
                    },
                    "interval": {
                        "type": "string",
                        "enum": ["15min", "1h", "1d"],
                        "description": "Bar interval (default: 15min)"
                    },
                    "days": {
                        "type": "integer",
                        "description": "Lookback period in days (default: 30)"
                    }
                },
                "required": ["ticker"]
            }
        },
        {
            "name": "get_current_quote",
            "description": (
                "Get a read-through current quote for a stock ticker. Uses IBKR snapshot "
                "when available; source='auto' may fall back to latest local bar."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "ticker": {
                        "type": "string",
                        "description": "Stock ticker symbol"
                    },
                    "source": {
                        "type": "string",
                        "enum": ["auto", "ibkr", "local"],
                        "description": "Quote source. auto=IBKR then explicit local fallback.",
                        "default": "auto"
                    },
                    "max_age_seconds": {
                        "type": "integer", "minimum": 0, "default": 60,
                        "description": "Maximum evidenced live trade age; receipt time is not trade time and unknown freshness stays unknown."
                    }
                },
                "required": ["ticker"]
            }
        },
        {
            "name": "get_price_change",
            "description": "Calculate price change percentage and high/low range for a ticker over a period.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "ticker": {
                        "type": "string",
                        "description": "Stock ticker symbol"
                    },
                    "days": {
                        "type": "integer",
                        "description": "Lookback period in days (default: 7)"
                    }
                },
                "required": ["ticker"]
            }
        },
        {
            "name": "get_ticker_data_coverage",
            "description": (
                "Explain local data coverage for a ticker. Returns latest local "
                "price/news/IV/fundamentals dates and whether missing price bars "
                "on a target date are expected (weekend/US market holiday) or a "
                "local data gap. Read-only; never fetches provider data."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "ticker": {
                        "type": "string",
                        "description": "Stock ticker symbol"
                    },
                    "target_date": {
                        "type": "string",
                        "description": "Optional YYYY-MM-DD date to explain price coverage for"
                    }
                },
                "required": ["ticker"]
            }
        },
        {
            "name": "get_sector_performance",
            "description": "Calculate average performance of all tickers in a sector.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "sector": {
                        "type": "string",
                        "description": "Sector name (e.g. AI_CHIPS, FINTECH, EV, SPACE)"
                    },
                    "days": {
                        "type": "integer",
                        "description": "Lookback period in days (default: 7)"
                    }
                },
                "required": ["sector"]
            }
        },
        # Options Tools
        {
            "name": "calculate_greeks",
            "description": "Calculate Black-Scholes Greeks (delta, gamma, theta, vega, rho) for an option.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "S": {
                        "type": "number",
                        "description": "Spot price of the underlying"
                    },
                    "K": {
                        "type": "number",
                        "description": "Strike price"
                    },
                    "T": {
                        "type": "number",
                        "description": "Time to expiry in years (e.g. 0.25 for 3 months)"
                    },
                    "r": {
                        "type": "number",
                        "description": "Risk-free rate (e.g. 0.05 for 5%)"
                    },
                    "sigma": {
                        "type": "number",
                        "description": "Volatility (e.g. 0.30 for 30%)"
                    },
                    "option_type": {
                        "type": "string",
                        "enum": ["C", "P"],
                        "description": "Option type: C for call, P for put (default: C)"
                    }
                },
                "required": ["S", "K", "T", "r", "sigma"]
            }
        },
        # Pure financial calculations
        {
            "name": "calculate_compound_growth",
            "description": (
                "Calculate total change and compound annual or period growth "
                "from explicit positive start/end values."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "start_value": {"type": "number"},
                    "end_value": {"type": "number"},
                    "periods": {"type": "number"},
                },
                "required": ["start_value", "end_value", "periods"],
            },
        },
        {
            "name": "calculate_dcf",
            "description": (
                "Discount an explicit free-cash-flow projection, calculate a "
                "perpetuity-growth terminal value, and bridge enterprise value "
                "to equity and optional per-share value."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "free_cash_flows": {
                        "type": "array",
                        "items": {"type": "number"},
                    },
                    "discount_rate": {"type": "number"},
                    "terminal_growth_rate": {"type": "number"},
                    "cash": {"type": "number", "default": 0.0},
                    "total_debt": {"type": "number", "default": 0.0},
                    "shares_outstanding": {"type": "number"},
                    "current_price": {"type": "number"},
                },
                "required": [
                    "free_cash_flows",
                    "discount_rate",
                    "terminal_growth_rate",
                ],
            },
        },
        {
            "name": "calculate_peer_statistics",
            "description": (
                "Calculate auditable peer mean, median, range, quartiles, "
                "dispersion, and population-z-score outliers."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "values": {
                        "type": "array",
                        "items": {"type": "number"},
                    },
                    "target_value": {"type": "number"},
                },
                "required": ["values"],
            },
        },
        {
            "name": "calculate_implied_valuation",
            "description": (
                "Apply explicit peer multiples to a target metric while keeping "
                "enterprise-value and equity-value bases distinct."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "target_metric": {"type": "number"},
                    "multiples": {
                        "type": "array",
                        "items": {"type": "number"},
                    },
                    "value_basis": {
                        "type": "string",
                        "enum": ["enterprise_value", "equity_value"],
                    },
                    "cash": {"type": "number", "default": 0.0},
                    "total_debt": {"type": "number", "default": 0.0},
                    "shares_outstanding": {"type": "number"},
                    "current_price": {"type": "number"},
                },
                "required": ["target_metric", "multiples", "value_basis"],
            },
        },
        {
            "name": "calculate_weighted_scenarios",
            "description": (
                "Calculate a probability-weighted value from explicit scenario "
                "values and weights that sum to one."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "values": {
                        "type": "array",
                        "items": {"type": "number"},
                    },
                    "weights": {
                        "type": "array",
                        "items": {"type": "number"},
                    },
                    "labels": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "current_price": {"type": "number"},
                },
                "required": ["values", "weights"],
            },
        },
        {
            "name": "get_option_chain",
            "description": (
                "Get live option chain from IBKR with analysis: "
                "call/put quotes around ATM, P/C ratio (volume + OI), max pain, "
                "OI concentration, IV term structure, and bid-ask quality. "
                "Requires IBKR gateway running. Takes ~30 seconds."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "ticker": {
                        "type": "string",
                        "description": "Stock ticker symbol"
                    },
                    "expiry": {
                        "type": "string",
                        "description": "Target expiration YYYYMMDD (default: nearest with >=7 DTE)"
                    },
                    "num_strikes": {
                        "type": "integer",
                        "description": "Strikes above/below ATM (default: 10)"
                    },
                    "max_expirations_for_term_structure": {
                        "type": "integer",
                        "description": "Expirations for IV term structure (default: 6)"
                    }
                },
                "required": ["ticker"]
            }
        },
        {
            "name": "get_iv_skew_analysis",
            "description": (
                "Analyze IV skew from live option chain: call-put skew, "
                "smile/smirk shape classification, 25-delta skew, skew gradient, "
                "and term structure skew across expirations. Requires IBKR gateway."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "ticker": {
                        "type": "string",
                        "description": "Stock ticker symbol"
                    },
                    "expiry": {
                        "type": "string",
                        "description": "Target expiration YYYYMMDD (default: nearest with >=7 DTE)"
                    },
                    "num_strikes": {
                        "type": "integer",
                        "description": "Strikes above/below ATM (default: 10)"
                    }
                },
                "required": ["ticker"]
            }
        },
        # Raw news event tools
        {
            "name": "detect_news_volume_anomaly",
            "description": "Detect a raw news-volume anomaly for a ticker.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "ticker": {
                        "type": "string",
                        "description": "Stock ticker symbol"
                    },
                    "days": {
                        "type": "integer",
                        "description": "Lookback period in days (default: 30)"
                    },
                    "as_of_date": {
                        "type": "string",
                        "description": "Anchor date YYYY-MM-DD (default: latest date in data)"
                    }
                },
                "required": ["ticker"]
            }
        },
        {
            "name": "detect_event_chains",
            "description": "Detect deterministic event sequences from raw news titles.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "ticker": {
                        "type": "string",
                        "description": "Stock ticker symbol"
                    },
                    "days": {
                        "type": "integer",
                        "description": "Lookback period in days (default: 30)"
                    }
                },
                "required": ["ticker"]
            }
        },
        # Analysis Tools
        {
            "name": "get_fundamentals_analysis",
            "description": (
                "Read selected SA/Financial Datasets statements and supported metrics with period/precision/input gaps. "
                "Auto prefers eligible local observations; stored never fetches or writes. "
                "Refresh requires a named source. Financial Datasets may incur charges and requires the configured paid budget. "
                "SA failure never permits paid fallback. History pins require stored. Pin read_id for paging; "
                "choose one statement and period_limit=1 for bounded pages. SA month labels are not fiscal end days."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "ticker": {"type": "string", "description": "Stock ticker symbol"},
                    "period": {"type": "string", "enum": ["annual", "quarterly"], "default": "annual"},
                    "source": {
                        "type": "string", "enum": ["auto", "seeking_alpha", "financial_datasets"], "default": "auto",
                        "description": "Provider must be selected in Settings; auto prefers eligible local observations."
                    },
                    "freshness": {
                        "type": "string", "enum": ["auto", "stored", "refresh"], "default": "auto",
                        "description": "Auto local reuse, stored only, or explicit refresh."
                    },
                    "max_age_seconds": {
                        "type": "integer", "minimum": 0,
                        "description": "Optional acquisition-age override for auto/stored; omit for refresh."
                    },
                    "currency": {"type": "string", "pattern": "^[A-Z]{3}$", "default": "USD"},
                    "statement": {"type": "string", "enum": ["income_statement", "balance_sheet", "cash_flow_statement"]},
                    "end_month": {"type": "string", "description": "YYYY-MM; stored only"},
                    "observation_id": {"type": "string", "description": "Retained SA ID; explicit SA and statement required"},
                    "read_id": {"type": "string", "description": "Pin unchanged values on later pages"},
                    "period_offset": {"type": "integer", "minimum": 0, "default": 0},
                    "period_limit": {"type": "integer", "minimum": 1, "maximum": 8, "default": 4}
                },
                "required": ["ticker"]
            }
        },
        {
            "name": "get_detailed_financials",
            "description": (
                "Unavailable: detailed valuation has not been ported. No acquisition occurs. "
                "Use get_fundamentals_analysis for supported SA/FD statements and input gaps."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "ticker": {
                        "type": "string",
                        "description": "Stock ticker symbol"
                    },
                    "freshness": {
                        "type": "string", "enum": ["auto", "stored", "refresh"], "default": "auto"
                    },
                    "max_age_seconds": {
                        "type": "integer", "minimum": 0,
                        "description": "Optional override for both reuse windows; omit for refresh."
                    }
                },
                "required": ["ticker"]
            }
        },
        {
            "name": "get_peer_comparison",
            "description": (
                "Unavailable: comparable peer valuation inputs have not been ported. "
                "No acquisition or rankings. Read individual statements with get_fundamentals_analysis."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "ticker": {
                        "type": "string",
                        "description": "Target ticker to rank vs peers"
                    },
                    "tickers": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Explicit peer list (overrides sector)"
                    },
                    "sector": {
                        "type": "string",
                        "description": "Sector from sectors.yaml (e.g. AI_CHIPS)"
                    }
                },
                "required": []
            }
        },
        {
            "name": "get_insider_trades",
            "description": (
                "Get recent insider trades (SEC Form 4) for a ticker. Fully parsed: "
                "insider name, title, transaction date, shares (negative=sale), "
                "price, and holdings before/after."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "ticker": {
                        "type": "string",
                        "description": "Stock ticker symbol"
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Maximum number of trades to return (default: 10)"
                    }
                },
                "required": ["ticker"]
            }
        },
        {
            "name": "get_watchlist_overview",
            "description": "Get a summary of all watchlist tickers' current status (price, sentiment, IV).",
            "input_schema": {
                "type": "object",
                "properties": {},
                "required": []
            }
        },
        {
            "name": "get_morning_brief",
            "description": "Generate a personalized morning briefing with holdings, sector highlights, and notable news.",
            "input_schema": {
                "type": "object",
                "properties": {},
                "required": []
            }
        },
        # Analyst Tools (Phase 11b)
        {
            "name": "get_analyst_consensus",
            "description": (
                "Get analyst consensus for a ticker: recommendation distribution "
                "(buy/hold/sell trend), last 4 quarters earnings (actual vs estimate with "
                "surprise %), upcoming earnings date and estimates, and analyst price "
                "target (if available). Uses Finnhub free API."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "ticker": {
                        "type": "string",
                        "description": "Stock ticker symbol"
                    }
                },
                "required": ["ticker"]
            }
        },
        # Portfolio Tools (Batch 3a)
        {
            "name": "get_portfolio_analysis",
            "description": (
                "Analyze portfolio or watchlist: P&L (if holdings provided), "
                "beta vs SPY, pairwise correlation matrix, and portfolio metrics "
                "(weighted beta, HHI concentration, sector diversification). "
                "Pass holdings dict for full P&L, or tickers for beta/correlation only."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "tickers": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "List of ticker symbols (default: watchlist)"
                    },
                    "holdings": {
                        "type": "object",
                        "description": 'Holdings: {"NVDA": {"qty": 100, "entry_price": 120.50}, ...}'
                    }
                },
                "required": []
            }
        },
        {
            "name": "get_portfolio_holdings",
            "description": (
                "Read the user's local portfolio holdings from profile_state.db. "
                "Paged stored values, not live account value. Never syncs or initializes schema. "
                "Totals cover all selected open positions, not just the page. "
                "Continue with snapshot_id and row_offset; changed snapshots require a fresh read."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "account_id": {
                        "type": "integer",
                        "description": "Optional portfolio account id"
                    },
                    "include_closed": {
                        "type": "boolean",
                        "description": "Include closed/archived positions"
                    },
                    "row_offset": {"type": "integer", "description": "Position offset; requires snapshot_id when nonzero", "default": 0},
                    "row_limit": {"type": "integer", "description": "Positions per page", "default": 10},
                    "snapshot_id": {"type": "string", "description": "First-page snapshot ID; detects changes, not a historical archive"},
                },
                "required": []
            }
        },
        # Earnings Impact (Batch 3c)
        {
            "name": "get_earnings_impact",
            "description": (
                "Describe retained earnings release reactions using the local Finnhub release calendar "
                "and exact US trading sessions. Five-session drift requires complete daily windows. "
                "Reports missing inputs and sample sizes, not a forecast. Does not fetch or update data."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "ticker": {
                        "type": "string",
                        "description": "Stock ticker symbol"
                    },
                    "quarters": {
                        "type": "integer",
                        "description": "Retained quarters to examine (default: 4; 1-999, calendar read limit)"
                    }
                },
                "required": ["ticker"]
            }
        },
        # Subagent Delegation
        {
            "name": "delegate_to_subagent",
            "description": (
                "Delegate a subtask to a specialized subagent. Each subagent has its own "
                "model, system prompt, and tool subset. Returns structured JSON results. "
                "Use for multi-step quantitative evidence review (code_analyst), deep investigation "
                "(deep_researcher), fast summarization (data_summarizer), or "
                "adversarial review of conclusions (reviewer)."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "subagent": {
                        "type": "string",
                        "enum": ["code_analyst", "deep_researcher", "data_summarizer", "reviewer"],
                        "description": (
                            "Subagent to delegate to: "
                            "code_analyst (quantitative evidence review using existing data tools), "
                            "deep_researcher (multi-source investigation), "
                            "data_summarizer (fast bulk summarization), "
                            "reviewer (critical analysis review, finds flaws/risks)"
                        )
                    },
                    "task": {
                        "type": "string",
                        "description": "Natural language task description for the subagent"
                    },
                    "context_json": {
                        "type": "string",
                        "description": "Optional JSON data context from earlier tool calls (max 5000 chars)"
                    }
                },
                "required": ["subagent", "task"]
            }
        },
    ]

    # ── Conditional local browser tool (Phase 10) ────────────────
    if config.web_playwright:
        tools.append({
            "name": "web_browse",
            "description": (
                "Browse a URL with headless Chromium browser (Playwright). "
                "Reads a known JavaScript-rendered page. "
                "Supports pagination via offset/max_chars."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "URL to browse"},
                    "wait_for": {"type": "string",
                                 "enum": ["networkidle", "load", "domcontentloaded"],
                                 "description": "Page load wait strategy (default: networkidle)"},
                    "extract_links": {"type": "boolean",
                                      "description": "Also extract page links (default: false)"},
                    "offset": {"type": "integer",
                               "description": "Start position in chars for pagination (default: 0)"},
                    "max_chars": {"type": "integer",
                                  "description": "Max chars to return per call (default: 5000)"},
                },
                "required": ["url"],
            },
        })

    # Report tools (Phase B)
    tools.extend([
        {
            "name": "save_report",
            "description": (
                "Save a research report after completing a thorough analysis. "
                "Persists full Markdown content to data/reports/ and metadata to DB. "
                "Call this at the end of any detailed analysis to preserve results for review."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Report title (e.g. 'AFRM Entry Analysis')"},
                    "tickers": {"type": "array", "items": {"type": "string"},
                                "description": "List of analyzed ticker symbols"},
                    "report_type": {"type": "string",
                                    "enum": ["entry_analysis", "sector_review", "earnings_review",
                                             "comparison", "thesis", "morning_brief", "custom"],
                                    "description": "Report category"},
                    "summary": {"type": "string", "description": "1-2 sentence conclusion"},
                    "content": {"type": "string",
                                "description": "Full Markdown report content with analysis details"},
                    "conclusion": {"type": "string",
                                   "enum": ["BUY", "HOLD", "SELL", "WATCH", "NEUTRAL"],
                                   "description": "Trading conclusion"},
                    "confidence": {"type": "number",
                                   "description": "Confidence score 0-1"},
                },
                "required": ["title", "tickers", "report_type", "summary", "content"],
            },
        },
        {
            "name": "list_reports",
            "description": "List saved research reports, optionally filtered by ticker or type.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "ticker": {"type": "string", "description": "Filter by ticker symbol"},
                    "days": {"type": "integer", "description": "Lookback period in days (default: 30)"},
                    "report_type": {"type": "string", "description": "Filter by report type"},
                    "limit": {"type": "integer", "description": "Max reports to return (default: 20)"},
                },
                "required": [],
            },
        },
        {
            "name": "get_report",
            "description": "Retrieve a saved research report by ID or file path.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "report_id": {"type": "integer", "description": "Report ID from database"},
                    "file_path": {"type": "string", "description": "Relative path to Markdown file"},
                },
                "required": [],
            },
        },
    ])

    # Memory tools (Phase 15)
    tools.extend([
        {
            "name": "save_memory",
            "description": (
                "Save a piece of knowledge to long-term memory for future recall. "
                "Use after completing analyses, discovering insights, or when the user "
                "asks to remember something. Memories persist across sessions."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Short descriptive title"},
                    "content": {"type": "string", "description": "Full content to remember (Markdown supported)"},
                    "category": {"type": "string",
                                 "enum": ["analysis", "insight", "preference", "fact", "note"],
                                 "description": "Memory category (default: note)"},
                    "tickers": {"type": "array", "items": {"type": "string"},
                                "description": "Related ticker symbols"},
                    "tags": {"type": "array", "items": {"type": "string"},
                             "description": "Free-form tags for categorization"},
                    "importance": {"type": "integer",
                                   "description": "Importance 1-10 (10=critical, 5=normal, 1=trivial)"},
                },
                "required": ["title", "content"],
            },
        },
        {
            "name": "recall_memories",
            "description": (
                "Search long-term memory for relevant past knowledge. "
                "Use when the user references past analyses, asks 'what did we discuss about X', "
                "or when you need context from previous sessions."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search query (keywords or natural language)"},
                    "category": {"type": "string",
                                 "enum": ["analysis", "insight", "preference", "fact", "note"],
                                 "description": "Filter by category"},
                    "tickers": {"type": "array", "items": {"type": "string"},
                                "description": "Filter by related tickers"},
                    "tags": {"type": "array", "items": {"type": "string"},
                             "description": "Filter by tags"},
                    "days": {"type": "integer", "description": "Lookback period in days (default: 90)"},
                    "limit": {"type": "integer", "description": "Max memories to return (default: 10)"},
                },
                "required": [],
            },
        },
        {
            "name": "list_memories",
            "description": "List saved memories (metadata only, no full content).",
            "input_schema": {
                "type": "object",
                "properties": {
                    "category": {"type": "string",
                                 "enum": ["analysis", "insight", "preference", "fact", "note"],
                                 "description": "Filter by category"},
                    "days": {"type": "integer", "description": "Lookback period in days (default: 90)"},
                    "limit": {"type": "integer", "description": "Max memories to return (default: 20)"},
                },
                "required": [],
            },
        },
        {
            "name": "delete_memory",
            "description": "Delete a memory by its ID.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "memory_id": {"type": "integer", "description": "Memory ID to delete"},
                },
                "required": ["memory_id"],
            },
        },
    ])

    # Monitor tools (Phase E1)
    tools.extend([
        {
            "name": "scan_alerts",
            "description": (
                "Scan watchlist or specific tickers for price, sentiment, signal, "
                "and sector alerts based on configured thresholds. "
                "Returns a summary of all triggered alerts."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "tickers": {
                        "type": "string",
                        "description": "Comma-separated ticker symbols (empty = scan full watchlist from config)",
                    },
                },
                "required": [],
            },
        },
        # Data Freshness
        {
            "name": "check_data_freshness",
            "description": (
                "Check health and freshness of all data sources (news, prices, IV, fundamentals). "
                "Returns staleness status, latest data timestamps, and record counts. "
                "Use to verify data quality before analysis."
            ),
            "input_schema": {
                "type": "object",
                "properties": {},
                "required": [],
            },
        },
    ])

    # SA Alpha Picks (Phase 11c)
    tools.extend([
        {
            "name": "get_sa_alpha_picks",
            "description": (
                "Get Seeking Alpha Alpha Picks portfolio. Returns current and/or "
                "closed picks with return %, sector, rating, and freshness metadata."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "status": {
                        "type": "string",
                        "description": "Filter: 'all' (default), 'current', or 'closed'",
                        "enum": ["all", "current", "closed"],
                    },
                    "sector": {
                        "type": "string",
                        "description": "Filter by sector prefix (e.g. 'Tech')",
                    },
                },
                "required": [],
            },
        },
        {
            "name": "get_sa_pick_detail",
            "description": (
                "Get detail report for a specific Alpha Pick. "
                "If picked_date is omitted, returns the latest current (non-stale) pick. "
                "articles.entry and articles.exit identify selection and sale/removal "
                "articles for that investment, with event dates and association evidence. "
                "articles.related has no confirmed event role. Read content with get_sa_article_detail."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "symbol": {
                        "type": "string",
                        "description": "Stock ticker symbol (e.g. NVDA)",
                    },
                    "picked_date": {
                        "type": "string",
                        "description": "Specific pick date (YYYY-MM-DD). Omit for latest.",
                    },
                    "related_offset": {
                        "type": "integer",
                        "description": "Related-article page offset (default 0). Follow articles.related_pagination.next_offset; event links stay included.",
                    },
                },
                "required": ["symbol"],
            },
        },
        {
            "name": "refresh_sa_alpha_picks",
            "description": (
                "Return the cached Alpha Picks state (current + closed picks, "
                "freshness) + a refresh_hint. Read-only status: the Chrome "
                "extension does the actual refresh; this does not scrape, write "
                "config, or change the watchlist."
            ),
            "input_schema": {
                "type": "object",
                "properties": {},
                "required": [],
            },
        },
        # SA Articles (Phase 11c-v3)
        {
            "name": "get_sa_articles",
            "description": (
                "Search SA Alpha Picks articles. Returns article list with title, "
                "date, ticker, type (analysis/recap/webinar/commentary/removal), "
                "and comment count. Ticker uses exact retained associations; results include "
                "entry/exit/related roles, auto/user/provider/legacy origin and evidence_codes. "
                "Use get_sa_article_detail for full content."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "ticker": {"type": "string", "description": "Filter by stock ticker"},
                    "keyword": {"type": "string", "description": "Full-text search in title and body"},
                    "article_type": {"type": "string", "enum": ["analysis", "recap", "webinar", "commentary", "removal"]},
                    "limit": {"type": "integer", "description": "Max results (default 10)"},
                },
                "required": [],
            },
        },
        {
            "name":"get_sa_holding_period",
            "description":"Read retained holding period/focus and paged evidence. Never acquire; continuation requires snapshot_id. First observed is not public event time.",
            "input_schema":{"type":"object", "properties":{
                "period_id":{"type":"string"},
                "view":{"type":"string", "enum":["timeline","articles","tranches"], "default":"timeline"},
                "offset":{"type":"integer", "default":0}, "limit":{"type":"integer", "default":5},
                "snapshot_id":{"type":"string"}}, "required":["period_id"]},
        },
        {
            "name": "get_sa_article_detail",
            "description": (
                "Read stored SA article Markdown and flat comments with parent IDs, never acquire. "
                "Article ids come from get_sa_feed article items. Capture coverage is separate for body/comments. "
                "Image URLs are remote references, not image pixels or chart values. "
                "Continue with snapshot_id and returned offsets; long comments use comment_id and "
                "comment_text_offset. Compact associations use association_offset; follow period_id "
                "with get_sa_holding_period. Changed snapshots require a fresh read."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "article_id": {"type": "string", "description": "Article ID (from get_sa_articles)"},
                    "body_offset": {"type": "integer", "description": "Markdown Unicode character offset", "default": 0},
                    "body_limit": {"type": "integer", "description": "Maximum Markdown characters; 0 omits body", "default": SA_ARTICLE_DEFAULT_BODY_LIMIT},
                    "comment_offset": {"type": "integer", "description": "Stored comment row offset", "default": 0},
                    "comment_limit": {"type": "integer", "description": "Comment rows; 0 omits comments", "default": 2},
                    "comment_id": {"type": "string", "description": "Read one comment, including an off-page parent"},
                    "comment_text_offset": {"type": "integer", "description": "Unicode character offset for comment_id only", "default": 0},
                    "comment_text_limit": {"type": "integer", "description": "Unicode characters per comment", "default": 500},
                    "association_offset":{"type":"integer", "default":0, "description":"Compact association row offset"},
                    "association_limit":{"type":"integer", "default":1, "description":"Association rows, 1-20"},
                    "snapshot_id": {"type": "string", "description": "First page ID; required for nonzero offsets, detects changed captures"},
                },
                "required": ["article_id"],
            },
        },
        {
            "name": "get_sa_market_news",
            "description": (
                "Search recent Seeking Alpha market-news feed items captured by the "
                "extension. Returns metadata only: title, URL, publication precision/date/source, "
                "tickers, summary, and comment count."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "ticker": {"type": "string", "description": "Filter by mentioned ticker"},
                    "keyword": {"type": "string", "description": "Full-text search in title and summary"},
                    "limit": {"type": "integer", "description": "Max results (default 20)"},
                },
                "required": [],
            },
        },
        {
            "name": "list_high_value_comments",
            "description": (
                "List high-scoring SA comments within a time window. Reads "
                "sa_comment_signals (rule-based: ticker_mentions, candidate_mentions, "
                "keyword_buckets with matched terms, high_value_score 0-10, "
                "needs_verification). Surfaces community signals like earnings "
                "hints, eligibility queries, and catalyst chatter."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "window_days": {"type": "integer", "description": "Lookback in days (1-90, default 7)"},
                    "ticker": {"type": "string", "description": "Filter by ticker_mentions (case-insensitive)"},
                    "min_score": {"type": "number", "description": "Minimum high_value_score (default 2.0)"},
                    "limit": {"type": "integer", "description": "Max comments returned (1-50, default 20)"},
                },
                "required": [],
            },
        },
        {
            "name": "get_sa_comment_focus",
            "description": (
                "Cross-ticker view of what the SA COMMENT crowd is focused on lately "
                "— deterministic, rule-based aggregation over sa_comment_signals (NOT "
                "LLM sentiment). Answers 'what is Seeking Alpha discussing recently': "
                "top_tickers ranked by recent high-value comment attention "
                "(sum_score desc, mention_count desc), top_keyword_buckets driving it, "
                "candidate_watch (off-universe tickers gaining mentions). Every figure "
                "traceable — samples carry comment_row_id/comment_id/article_id/url/"
                "score/preview. Use for portfolio-wide attention questions; use "
                "get_sa_digest for ONE ticker. Returns empty_reason (e.g. "
                "extraction_backlog_pending) so empty != 'no attention'."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "window_days": {"type": "integer", "description": "Lookback over corrected comment event time (1-90, default 14)"},
                    "min_score": {"type": "number", "description": "high_value_score floor (default 2.0, clamped >= 0)"},
                    "limit": {"type": "integer", "description": "Max tickers / candidates / buckets (1-50, default 10)"},
                },
                "required": [],
            },
        },
        {
            "name": "get_sa_feed",
            "description": (
                "Unified Seeking Alpha evidence feed — SA analysis articles + "
                "market-news items in ONE newest-first, paginated list with per-type/"
                "per-day facets. Score-free; reads the local sa_capture.db. Pull recent "
                "SA coverage for a ticker or topic as evidence (cite item url / "
                "detail_route). A complete known-symbol q uses exact associations unless "
                "ticker is supplied; quotes force text search. Other q uses FTS5 "
                "(short or punctuated text falls back to LIKE). ticker filters exact "
                "associations; item_type = article | market_news | alpha_picks. Date-only news has "
                "published_at=null, published_date, published_precision=date and a source timezone; "
                "a matching day is included by interval overlap, not an invented midnight. For "
                "per-ticker comment attention use get_sa_comment_focus; for one "
                "article's body+comments use get_sa_article_detail. Supply news_id to read one saved market-news item instead."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "news_id": {"type": "string", "description": "Read this exact saved market-news item instead of searching"},
                    "text_offset": {"type": "integer", "description": "Pass next_offset for additional saved text"},
                    "snapshot_id": {"type": "string", "description": "First page identity for a continuation"},
                    "q": {"type": "string", "description": "Known symbol or text; quotes force text. With ticker, q is text."},
                    "ticker": {"type": "string", "description": "Filter by exactly associated ticker"},
                    "item_type": {"type": "string", "enum": ["article", "market_news", "alpha_picks"], "description": "Filter item type"},
                    "days": {"type": "integer", "description": "Lookback window (1-3650, default 30)"},
                    "limit": {"type": "integer", "description": "Max items (1-200, default 50)"},
                    "offset": {"type": "integer", "description": "Pagination offset (default 0)"},
                },
                "required": [],
            },
        },
        {
            "name": "get_sa_digest",
            "description": (
                "Return a deterministic SA evidence pack for one ticker. Composes "
                "sa_articles + sa_market_news + sa_comment_signals over a "
                "configurable window. Output keys: recent_articles, "
                "high_discussion_news, high_value_comments.{ticker_mentions, "
                "candidate_mentions}, data_quality, source_notes. Comments come "
                "from Stage 1 rule-based scoring with ticker-vs-candidate split "
                "preserved; needs_verification rows pass through (investor "
                "opinion, not verified fact). No internal LLM call — agent "
                "produces any summary in its own context. Date-only news preserves published_date "
                "and published_precision=date; its exact published_at is null."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "ticker": {"type": "string", "description": "Symbol (case-insensitive)."},
                    "days": {"type": "integer", "description": "Lookback window 1-90 (default 14)."},
                    "max_articles": {"type": "integer", "description": "Cap on recent_articles 1-20 (default 5)."},
                    "max_news": {"type": "integer", "description": "Cap on high_discussion_news 1-20 (default 5)."},
                    "max_comments": {"type": "integer", "description": "Per-kind cap on comments 1-30 (default 8)."},
                    "min_comment_score": {"type": "number", "description": "Stage 1 high_value_score floor 0.0-10.0 (default 4.0)."},
                },
                "required": ["ticker"],
            },
        },
    ])

    # macro_calendar tools (P1.2 commit 6)
    tools.extend([
        {
            "name": "get_economic_calendar",
            "description": (
                "List recent + upcoming economic events (CPI, FOMC, GDP, unemployment, etc.) "
                "from the macro_calendar layer. Each row carries country, event_time (UTC), "
                "impact, actual / estimate / prev. Pass as_of (ISO timestamp) for "
                "lookahead-safe replay — events first observed AFTER as_of are excluded "
                "entirely. Requires macro_calendar.enabled=true."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "country": {
                        "type": "string",
                        "description": "ISO 2-letter country (US, CN, …); CSV like 'US,CN' supported.",
                    },
                    "importance": {
                        "type": "string",
                        "description": (
                            "Filter by impact level: 'low', 'medium', 'high'. "
                            "CSV multi-select like 'high,medium' supported."
                        ),
                    },
                    "days_back": {
                        "type": "integer",
                        "description": "Window start = today - days_back (default 7).",
                    },
                    "days_forward": {
                        "type": "integer",
                        "description": "Window end = today + days_forward (default 14).",
                    },
                    "as_of": {
                        "type": "string",
                        "description": (
                            "ISO-8601 date or timestamp for vintage replay. "
                            "Date inputs (YYYY-MM-DD) are interpreted as "
                            "end-of-day UTC. Omit for current view."
                        ),
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Hard cap on rows (1-500, default 50).",
                    },
                },
                "required": [],
            },
        },
        {
            "name": "get_macro_value",
            "description": (
                "Point-in-time macro lookup. Returns the value of a FRED series for a "
                "specific observation_date, optionally constrained by an as_of vintage "
                "(ALFRED replay). Use for lookahead-safe reads of CPI / FFR / GDP / "
                "unemployment / yield-spread values. Reads the local FRED snapshot even "
                "when automatic refresh is disabled."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "series_id": {
                        "type": "string",
                        "description": "FRED series id (CPIAUCNS, FEDFUNDS, GDP, UNRATE, DGS10, …).",
                    },
                    "observation_date": {
                        "type": "string",
                        "description": "ISO YYYY-MM-DD — the date the value REFERS to.",
                    },
                    "as_of": {
                        "type": "string",
                        "description": "ISO YYYY-MM-DD — caller's effective vintage date. Omit for current value.",
                    },
                },
                "required": ["series_id", "observation_date"],
            },
        },
        {
            "name": "list_security_lifecycle_reviews",
            "description": (
                "List current tracking exceptions or history with collection state, "
                "listing/continuation findings, source checks and next actions. "
                "Healthy listings are summarized; no provider request or write."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "ticker": {
                        "type": "string",
                        "description": "Optional ticker filter.",
                    },
                    "view": {
                        "type": "string",
                        "enum": ["attention", "history"],
                        "description": "Review view (default attention).",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Maximum reviews to return (1-200, default 50).",
                    },
                    "offset": {"type": "integer", "description": "Pagination offset (default 0)."},
                },
                "required": [],
            },
        },
        {
            "name": "get_security_lifecycle_review",
            "description": (
                "Read the operator's current review by review_id, with source checks "
                "and actual application state. Reading grants no consent. No provider or write."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "review_id": {
                        "type": "string",
                        "description": "Security-lifecycle review ID from the review list.",
                    },
                },
                "required": ["review_id"],
            },
        },
    ])

    from src.tools.registry import ToolRegistry
    sec = ToolRegistry()
    sec._register_sec_research_tools()
    sec._register_sa_company_tools()
    tools.extend(sec.to_anthropic_schema())
    review = ToolRegistry()
    review._register_sa_tools()
    tools.extend(item for item in review.to_anthropic_schema() if item["name"] in {
        "get_sa_article_review", "get_sa_article_review_evidence", "get_sa_article_research"})
    return tools


def _serialize_result(result: Any, tool_name: str = "") -> str:
    """Admit by trusted result policy before adding the API boundary tags."""
    from src.agents.shared.security import wrap_tool_result
    from src.tools.result_policy import serialize_tool_result

    content = serialize_tool_result(result, tool_name=tool_name)
    return wrap_tool_result(content, tool_name)


def _dispatch_subagent(tool_input: Dict[str, Any], dal: "DataAccessLayer") -> Dict:
    """Dispatch to a specialized subagent (Phase 6)."""
    from src.agents.shared.subagent import dispatch_subagent
    return dispatch_subagent(
        subagent_name=tool_input["subagent"],
        task=tool_input["task"],
        context_json=tool_input.get("context_json", ""),
        dal=dal,
    )


def _macro_get_economic_calendar(dal: "DataAccessLayer", tool_input: Dict[str, Any]) -> str:
    from src.tools.macro_calendar_tools import get_economic_calendar
    return get_economic_calendar(
        dal,
        country=tool_input.get("country"),
        importance=tool_input.get("importance"),
        days_back=tool_input.get("days_back", 7),
        days_forward=tool_input.get("days_forward", 14),
        as_of=tool_input.get("as_of"),
        limit=tool_input.get("limit", 50),
    )


def _macro_get_macro_value(dal: "DataAccessLayer", tool_input: Dict[str, Any]) -> str:
    from src.tools.macro_calendar_tools import get_macro_value
    return get_macro_value(
        dal,
        series_id=tool_input["series_id"],
        observation_date=tool_input["observation_date"],
        as_of=tool_input.get("as_of"),
    )


async def execute_tool_async(
    tool_name: str,
    tool_input: Dict[str, Any],
    dal: "DataAccessLayer",
) -> str:
    """Await acquisition workers and delegated children within the caller's lifetime."""
    from src.sec_research.tool_results import SEC_TOOL_NAMES

    if tool_name == "get_fundamentals_analysis":
        from src.fundamentals.execution import invoke_financial_tool
        return await invoke_financial_tool(lambda: execute_tool(tool_name, tool_input, dal))

    if tool_name not in SEC_TOOL_NAMES and tool_name != "delegate_to_subagent":
        return execute_tool(tool_name, tool_input, dal)

    from src.agents.shared.output_boundary import OutputBoundaryError
    from src.agents.shared.output_events import check_output_value
    from src.sec_research.tool_execution import invoke_sec_tool

    try:
        check_output_value({"tool": tool_name, "input": tool_input})
    except OutputBoundaryError as exc:
        return json.dumps({"error": exc.code})
    try:
        if tool_name == "delegate_to_subagent":
            from src.agents.shared.subagent import dispatch_subagent_async

            result = await dispatch_subagent_async(
                subagent_name=tool_input["subagent"],
                task=tool_input["task"],
                context_json=tool_input.get("context_json", ""),
                dal=dal,
            )
        else:
            result = await invoke_sec_tool(tool_name, tool_input)
        return _serialize_result(result, tool_name=tool_name)
    except Exception as exc:
        from src.tools.result_policy import sanitize_tool_error

        detail = sanitize_tool_error(exc)
        logger.error("Tool %s failed: %s", tool_name, detail)
        return json.dumps({"error": detail})


def execute_tool(
    tool_name: str,
    tool_input: Dict[str, Any],
    dal: "DataAccessLayer"
) -> str:
    """
    Execute a tool by name with given input.

    Args:
        tool_name: Name of the tool to execute
        tool_input: Input parameters as dict
        dal: DataAccessLayer instance

    Returns:
        JSON string result
    """
    from src.sec_research.tool_results import SEC_TOOL_NAMES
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
    from src.tools.option_chain_tools import get_option_chain
    from src.tools.iv_skew_tools import get_iv_skew_analysis
    from src.tools.portfolio_tools import get_portfolio_analysis
    from src.tools.portfolio_holdings_tools import get_portfolio_holdings
    from src.tools.earnings_tools import get_earnings_impact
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
    from src.tools.web_tools import web_browse
    from src.tools.analyst_tools import get_analyst_consensus
    from src.tools.report_tools import save_report, list_reports, get_report
    from src.tools.memory_tools import (
        save_memory, recall_memories, list_memories, delete_memory,
    )
    from src.tools.monitor_tools import scan_alerts
    from src.tools.freshness import check_data_freshness
    from src.tools.data_coverage_tools import get_ticker_data_coverage
    from src.tools.security_lifecycle_tools import (
        get_security_lifecycle_review,
        list_security_lifecycle_reviews,
    )
    from src.tools.sa_tools import (
        get_sa_alpha_picks, get_sa_pick_detail, refresh_sa_alpha_picks,
        get_sa_articles, get_sa_article_detail, get_sa_market_news, get_sa_holding_period,
        get_sa_article_review, get_sa_article_review_evidence, get_sa_article_research,
        list_high_value_comments, get_sa_comment_focus, get_sa_feed,
    )
    from src.tools.sa_digest_tools import get_sa_digest

    # Tool dispatch map
    tool_map = {
        "get_ticker_news": lambda: get_ticker_news(
            dal,
            tool_input["ticker"],
            days=tool_input.get("days", 30),
            source=tool_input.get("source", "auto"),
            limit=tool_input.get("limit", 20),
            **({k: tool_input[k] for k in ("capture_id", "text_offset", "snapshot_id") if k in tool_input}
               if tool_input.get("capture_id") else {}),
        ),
        "search_news_by_keyword": lambda: search_news_by_keyword(
            dal,
            tool_input["keyword"],
            days=tool_input.get("days", 30),
            ticker=tool_input.get("ticker"),
            limit=tool_input.get("limit", 20),
        ),
        "get_news_brief": lambda: get_news_brief(
            dal,
            tickers=tool_input.get("tickers"),
            days=tool_input.get("days", 7),
        ),
        "search_news_advanced": lambda: search_news_advanced(
            dal,
            query=tool_input.get("query", ""),
            tickers=tool_input.get("tickers"),
            days=tool_input.get("days", 30),
            limit=tool_input.get("limit", 20),
        ),
        "get_ticker_prices": lambda: get_ticker_prices(
            dal,
            tool_input["ticker"],
            interval=tool_input.get("interval", "15min"),
            days=tool_input.get("days", 30)
        ),
        "get_current_quote": lambda: get_current_quote(
            dal,
            tool_input["ticker"],
            source=tool_input.get("source", "auto"),
            max_age_seconds=tool_input.get("max_age_seconds", 60),
        ),
        "get_price_change": lambda: get_price_change(
            dal,
            tool_input["ticker"],
            days=tool_input.get("days", 7)
        ),
        "get_sector_performance": lambda: get_sector_performance(
            dal,
            tool_input["sector"],
            days=tool_input.get("days", 7)
        ),
        "calculate_greeks": lambda: calculate_greeks(
            S=tool_input["S"],
            K=tool_input["K"],
            T=tool_input["T"],
            r=tool_input["r"],
            sigma=tool_input["sigma"],
            option_type=tool_input.get("option_type", "C")
        ),
        "calculate_compound_growth": lambda: calculate_compound_growth(
            start_value=tool_input["start_value"],
            end_value=tool_input["end_value"],
            periods=tool_input["periods"],
        ),
        "calculate_dcf": lambda: calculate_dcf(
            free_cash_flows=tool_input["free_cash_flows"],
            discount_rate=tool_input["discount_rate"],
            terminal_growth_rate=tool_input["terminal_growth_rate"],
            cash=tool_input.get("cash", 0.0),
            total_debt=tool_input.get("total_debt", 0.0),
            shares_outstanding=tool_input.get("shares_outstanding"),
            current_price=tool_input.get("current_price"),
        ),
        "calculate_peer_statistics": lambda: calculate_peer_statistics(
            values=tool_input["values"],
            target_value=tool_input.get("target_value"),
        ),
        "calculate_implied_valuation": lambda: calculate_implied_valuation(
            target_metric=tool_input["target_metric"],
            multiples=tool_input["multiples"],
            value_basis=tool_input["value_basis"],
            cash=tool_input.get("cash", 0.0),
            total_debt=tool_input.get("total_debt", 0.0),
            shares_outstanding=tool_input.get("shares_outstanding"),
            current_price=tool_input.get("current_price"),
        ),
        "calculate_weighted_scenarios": lambda: calculate_weighted_scenarios(
            values=tool_input["values"],
            weights=tool_input["weights"],
            labels=tool_input.get("labels"),
            current_price=tool_input.get("current_price"),
        ),
        "get_option_chain": lambda: get_option_chain(
            ticker=tool_input["ticker"],
            expiry=tool_input.get("expiry"),
            num_strikes=tool_input.get("num_strikes", 10),
            max_expirations_for_term_structure=tool_input.get(
                "max_expirations_for_term_structure", 6),
        ),
        "detect_news_volume_anomaly": lambda: detect_news_volume_anomaly(
            dal,
            tool_input["ticker"],
            days=tool_input.get("days", 30),
            as_of_date=tool_input.get("as_of_date"),
        ),
        "detect_event_chains": lambda: detect_event_chains(
            dal,
            tool_input["ticker"],
            days=tool_input.get("days", 30)
        ),
        "get_fundamentals_analysis": lambda: get_fundamentals_analysis(dal, **tool_input),
        "get_detailed_financials": lambda: get_detailed_financials(
            dal,
            tool_input["ticker"],
            freshness=tool_input.get("freshness", "auto"),
            max_age_seconds=tool_input.get("max_age_seconds"),
        ),
        "get_peer_comparison": lambda: get_peer_comparison(
            dal,
            ticker=tool_input.get("ticker"),
            tickers=tool_input.get("tickers"),
            sector=tool_input.get("sector"),
        ),
        "get_insider_trades": lambda: get_insider_trades(
            ticker=tool_input["ticker"],
            limit=tool_input.get("limit", 10),
        ),
        "get_watchlist_overview": lambda: get_watchlist_overview(dal),
        "get_morning_brief": lambda: get_morning_brief(dal),
        "delegate_to_subagent": lambda: _dispatch_subagent(tool_input, dal),
        # Analyst tools (Phase 11b) — no DAL needed
        "get_analyst_consensus": lambda: get_analyst_consensus(
            ticker=tool_input["ticker"],
        ),
        # IV Skew (Batch 3b) — no DAL needed
        "get_iv_skew_analysis": lambda: get_iv_skew_analysis(
            ticker=tool_input["ticker"],
            expiry=tool_input.get("expiry"),
            num_strikes=tool_input.get("num_strikes", 10),
        ),
        # Portfolio (Batch 3a)
        "get_portfolio_analysis": lambda: get_portfolio_analysis(
            dal,
            tickers=tool_input.get("tickers"),
            holdings=tool_input.get("holdings"),
        ),
        "get_portfolio_holdings": lambda: get_portfolio_holdings(
            account_id=tool_input.get("account_id"),
            include_closed=tool_input.get("include_closed", False),
            row_offset=tool_input.get("row_offset", 0), row_limit=tool_input.get("row_limit", 10),
            snapshot_id=tool_input.get("snapshot_id"),
        ),
        # Earnings Impact (Batch 3c)
        "get_earnings_impact": lambda: get_earnings_impact(
            dal,
            ticker=tool_input["ticker"],
            quarters=tool_input.get("quarters", 4),
        ),
        # Local browser tool (Phase 10) — no DAL needed
        "web_browse": lambda: web_browse(
            url=tool_input["url"],
            wait_for=tool_input.get("wait_for", "networkidle"),
            extract_links=tool_input.get("extract_links", False),
            offset=tool_input.get("offset", 0),
            max_chars=tool_input.get("max_chars", 5000),
        ),
        # Report tools (Phase B)
        "save_report": lambda: save_report(
            dal,
            title=tool_input["title"],
            tickers=tool_input["tickers"],
            report_type=tool_input["report_type"],
            summary=tool_input["summary"],
            content=tool_input["content"],
            conclusion=tool_input.get("conclusion"),
            confidence=tool_input.get("confidence"),
        ),
        "list_reports": lambda: list_reports(
            dal,
            ticker=tool_input.get("ticker"),
            days=tool_input.get("days", 30),
            report_type=tool_input.get("report_type"),
            limit=tool_input.get("limit", 20),
        ),
        "get_report": lambda: get_report(
            dal,
            report_id=tool_input.get("report_id"),
            file_path=tool_input.get("file_path"),
        ),
        # Memory tools (Phase 15)
        "save_memory": lambda: save_memory(
            dal,
            title=tool_input["title"],
            content=tool_input["content"],
            category=tool_input.get("category", "note"),
            tickers=tool_input.get("tickers"),
            tags=tool_input.get("tags"),
            importance=tool_input.get("importance", 5),
            source="agent_auto",
        ),
        "recall_memories": lambda: recall_memories(
            dal,
            query=tool_input.get("query", ""),
            category=tool_input.get("category"),
            tickers=tool_input.get("tickers"),
            tags=tool_input.get("tags"),
            days=tool_input.get("days", 90),
            limit=tool_input.get("limit", 10),
        ),
        "list_memories": lambda: list_memories(
            dal,
            category=tool_input.get("category"),
            days=tool_input.get("days", 90),
            limit=tool_input.get("limit", 20),
        ),
        "delete_memory": lambda: delete_memory(
            dal,
            memory_id=tool_input["memory_id"],
        ),
        # Monitor tools (Phase E1)
        "scan_alerts": lambda: scan_alerts(
            dal,
            tickers=tool_input.get("tickers", ""),
        ),
        # Data Freshness
        "check_data_freshness": lambda: check_data_freshness(dal),
        "get_ticker_data_coverage": lambda: get_ticker_data_coverage(
            ticker=tool_input["ticker"],
            target_date=tool_input.get("target_date"),
        ),
        "list_security_lifecycle_reviews": lambda: list_security_lifecycle_reviews(
            ticker=tool_input.get("ticker"),
            view=tool_input.get("view", "attention"),
            limit=tool_input.get("limit", 50),
            offset=tool_input.get("offset", 0),
        ),
        "get_security_lifecycle_review": lambda: get_security_lifecycle_review(
            review_id=tool_input["review_id"],
        ),
        # SA Alpha Picks (Phase 11c)
        "get_sa_alpha_picks": lambda: get_sa_alpha_picks(
            dal,
            status=tool_input.get("status", "all"),
            sector=tool_input.get("sector"),
        ),
        "get_sa_pick_detail": lambda: get_sa_pick_detail(
            dal,
            symbol=tool_input["symbol"],
            picked_date=tool_input.get("picked_date"),
            related_offset=tool_input.get("related_offset", 0),
        ),
        "refresh_sa_alpha_picks": lambda: refresh_sa_alpha_picks(dal),
        "get_sa_articles": lambda: get_sa_articles(
            dal,
            ticker=tool_input.get("ticker"),
            keyword=tool_input.get("keyword"),
            article_type=tool_input.get("article_type"),
            limit=tool_input.get("limit", 10),
        ),
        "get_sa_holding_period": lambda: get_sa_holding_period(dal, tool_input["period_id"],
            view=tool_input.get("view", "timeline"), offset=tool_input.get("offset", 0),
            limit=tool_input.get("limit", 5), snapshot_id=tool_input.get("snapshot_id")),
        "get_sa_article_review": lambda: get_sa_article_review(dal, **tool_input),
        "get_sa_article_review_evidence": lambda: get_sa_article_review_evidence(dal, **tool_input),
        "get_sa_article_research": lambda: get_sa_article_research(dal, **tool_input),
        "get_sa_article_detail": lambda: get_sa_article_detail(
            dal, tool_input["article_id"],
            body_offset=tool_input.get("body_offset", 0), body_limit=tool_input.get("body_limit", SA_ARTICLE_DEFAULT_BODY_LIMIT),
            comment_offset=tool_input.get("comment_offset", 0), comment_limit=tool_input.get("comment_limit", 2),
            comment_id=tool_input.get("comment_id"), comment_text_offset=tool_input.get("comment_text_offset", 0),
            comment_text_limit=tool_input.get("comment_text_limit", 500), snapshot_id=tool_input.get("snapshot_id"),
            association_offset=tool_input.get("association_offset", 0), association_limit=tool_input.get("association_limit", 1),
        ),
        "get_sa_market_news": lambda: get_sa_market_news(
            dal,
            ticker=tool_input.get("ticker"),
            keyword=tool_input.get("keyword"),
            limit=tool_input.get("limit", 20),
        ),
        "list_high_value_comments": lambda: list_high_value_comments(
            dal,
            window_days=tool_input.get("window_days", 7),
            ticker=tool_input.get("ticker"),
            min_score=tool_input.get("min_score", 2.0),
            limit=tool_input.get("limit", 20),
        ),
        "get_sa_comment_focus": lambda: get_sa_comment_focus(
            dal,
            window_days=tool_input.get("window_days", 14),
            min_score=tool_input.get("min_score", 2.0),
            limit=tool_input.get("limit", 10),
        ),
        "get_sa_feed": lambda: get_sa_feed(
            dal,
            q=tool_input.get("q"),
            ticker=tool_input.get("ticker"),
            item_type=tool_input.get("item_type"),
            days=tool_input.get("days", 30),
            limit=tool_input.get("limit", 50),
            offset=tool_input.get("offset", 0),
            **({k: tool_input[k] for k in ("news_id", "text_offset", "snapshot_id") if k in tool_input}
               if tool_input.get("news_id") else {}),
        ),
        "get_sa_digest": lambda: get_sa_digest(
            dal,
            ticker=tool_input.get("ticker", ""),
            days=tool_input.get("days", 14),
            max_articles=tool_input.get("max_articles", 5),
            max_news=tool_input.get("max_news", 5),
            max_comments=tool_input.get("max_comments", 8),
            min_comment_score=tool_input.get("min_comment_score", 4.0),
        ),
        # macro_calendar (P1.2 commit 6)
        "get_economic_calendar": lambda: _macro_get_economic_calendar(dal, tool_input),
        "get_macro_value": lambda: _macro_get_macro_value(dal, tool_input),
    }

    from src.tools.sa_company_tools import get_sa_company_data
    tool_map["get_sa_company_data"] = lambda: get_sa_company_data(dal, **tool_input)
    from src.tools.financial_comparison_tools import compare_financial_sources
    tool_map["compare_financial_sources"] = lambda: compare_financial_sources(dal, **tool_input)

    if tool_name not in tool_map and tool_name not in SEC_TOOL_NAMES:
        return json.dumps({"error": "Unknown tool", "code": "invalid_value"})

    from src.agents.shared.output_boundary import OutputBoundaryError
    from src.agents.shared.output_events import check_output_value

    try:
        check_output_value({"tool": tool_name, "input": tool_input})
    except OutputBoundaryError as exc:
        return json.dumps({"error": exc.code})

    try:
        if tool_name in {"get_fundamentals_analysis", "get_detailed_financials", "get_sa_article_detail",
                         "get_portfolio_holdings", "get_sa_comment_focus", "get_sa_holding_period",
                         "get_sa_article_review", "get_sa_article_review_evidence", "get_sa_article_research"}:
            allowed = next(item["input_schema"]["properties"] for item in get_anthropic_tools()
                           if item["name"] == tool_name)
            if not isinstance(tool_input, dict) or set(tool_input) - set(allowed):
                raise ValueError("financial_tool_arguments_invalid")
        if tool_name in SEC_TOOL_NAMES:
            import asyncio
            return asyncio.run(execute_tool_async(tool_name, tool_input, dal))
        result = tool_map[tool_name]()
        if tool_name == "get_fundamentals_analysis":
            from src.fundamentals.tool_results import apply_financial_result_budget
            return apply_financial_result_budget(_serialize_result(result, tool_name=tool_name), dal)
        return _serialize_result(result, tool_name=tool_name)
    except Exception as e:
        from src.tools.result_policy import sanitize_tool_error

        detail = sanitize_tool_error(e)
        logger.error("Tool %s failed: %s", tool_name, detail)
        return json.dumps({"error": detail})
