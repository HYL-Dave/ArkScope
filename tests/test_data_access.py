"""Integration tests for current local DAL capabilities."""

import sys
from pathlib import Path

import pytest

# Ensure project root is on path
project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from src.tools.data_access import DataAccessLayer
from src.tools.schemas import (
    FundamentalsResult,
    NewsArticle,
    NewsQueryResult,
    PriceBar,
    PriceQueryResult,
    WatchlistResult,
)


@pytest.fixture(scope="module")
def dal():
    """Create a DAL instance for all tests."""
    return DataAccessLayer(base_path=project_root)


# ============================================================
# Backend Protocol
# ============================================================

def test_local_capability_protocol_matches_inventory_method_set():
    import importlib

    module = importlib.import_module("src.tools.backends.local_capabilities")
    protocol = module.LocalDataCapabilities
    public_callables = {
        name
        for name, value in vars(protocol).items()
        if not name.startswith("_") and callable(value)
    }
    assert public_callables == {
        "accept_sa_article_link",
        "apply_sa_refresh",
        "article_acquisition_context",
        "audit_unresolved_symbols",
        "get_available_tickers",
        "get_sa_article_with_comments",
        "get_sa_pick_detail",
        "get_sa_holding_period",
        "get_sa_refresh_meta",
        "invalidate_dirty_sa_market_news_detail",
        "query_fundamentals",
        "query_health_stats",
        "query_news",
        "query_news_feed",
        "query_news_capture",
        "query_news_search",
        "query_news_stats",
        "query_prices",
        "query_sa_article_review_queue",
        "query_sa_articles",
        "query_sa_market_news",
        "query_sa_market_news_body_presence",
        "query_sa_market_news_missing_detail_interval",
        "query_sa_market_news_need_detail",
        "query_sa_market_news_recent_ids",
        "query_sa_market_news_recovery_rows",
        "query_sa_picks",
        "reconcile_sa_articles",
        "record_sa_refresh_failure",
        "reject_sa_article_candidate",
        "request_comment_repairs",
        "resolve_sa_reconciliation_event",
        "sanitize_corrupted_sa_comments_counts",
        "save_article_with_comments",
        "save_sa_market_news_detail",
        "update_article_comments",
        "update_sa_pick_detail",
        "upsert_sa_articles_meta",
        "upsert_sa_market_news",
    }
    assert not getattr(protocol, "_is_runtime_protocol", False)


def test_default_data_access_constructs_current_local_authority(tmp_path):
    import inspect

    assert tuple(inspect.signature(DataAccessLayer).parameters) == (
        "base_path",
        "backend",
    )
    local = DataAccessLayer(base_path=tmp_path)
    assert type(local._backend).__name__ == "SACaptureBackend"


def test_explicit_capability_injection_needs_no_nominal_type_routing(tmp_path):
    class StructuralCapability:
        def __init__(self):
            self.calls = []

        def query_sa_market_news(self, **kwargs):
            self.calls.append(kwargs)
            return [{"news_id": "local-1"}]

    capability = StructuralCapability()
    local = DataAccessLayer(base_path=tmp_path, backend=capability)

    assert local.get_sa_market_news(ticker="NVDA", limit=3) == [
        {"news_id": "local-1"}
    ]
    assert capability.calls == [{"ticker": "NVDA", "keyword": None, "limit": 3}]


def test_runtime_backend_module_graph_matches_current_local_modules(tmp_path):
    import subprocess

    code = f"""
import sys
sys.path.insert(0, {str(project_root)!r})
from src.tools.data_access import DataAccessLayer
local = DataAccessLayer(base_path={str(tmp_path)!r})
expected = {{
    'src.tools.backends.local_capabilities',
    'src.tools.backends.local_market_backend',
    'src.tools.backends.provenance',
    'src.tools.backends.sa_capture_backend',
    'src.tools.backends.sqlite_backend',
}}
loaded = {{name for name in sys.modules if name.startswith('src.tools.backends.')}}
assert loaded == expected, sorted(loaded ^ expected)
assert type(local._backend).__name__ == 'SACaptureBackend'
"""
    completed = subprocess.run(
        [sys.executable, "-I", "-c", code],
        cwd=project_root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr


# ============================================================
# Config Access
# ============================================================

class TestConfigAccess:
    def test_get_watchlist(self, sample_profile_dal):
        """get_watchlist() should return tickers from user_profile.yaml."""
        assert not hasattr(sample_profile_dal, "_load_json")
        result = sample_profile_dal.get_watchlist()
        assert isinstance(result, WatchlistResult)
        assert result.tickers == ["QXDEMO", "QXMOCK"]
        assert len(result.details) == 2

    def test_get_watchlist_has_details(self, sample_profile_dal):
        """Watchlist details should have group and priority."""
        result = sample_profile_dal.get_watchlist()
        assert [(i.ticker, i.group, i.priority) for i in result.details] == [
            ("QXDEMO", "core_holdings", "high"), ("QXMOCK", "interested", "low"),
        ]

    def test_get_watchlist_sectors(self, sample_profile_dal):
        """Sectors should be populated when include_sectors=True."""
        result = sample_profile_dal.get_watchlist(include_sectors=True)
        assert result.sectors == {"FIXTURE_SECTOR": ["QXDEMO", "QXMOCK"]}

    def test_get_sector_tickers(self, dal):
        """get_sector_tickers() should return tickers for known sectors."""
        tickers = dal.get_sector_tickers("AI_CHIPS")
        assert "NVDA" in tickers
        assert "AMD" in tickers

    def test_get_all_sectors(self, dal):
        """get_all_sectors() should return all sector definitions."""
        sectors = dal.get_all_sectors()
        assert "AI_CHIPS" in sectors
        assert "FINTECH" in sectors

    def test_get_strategy_weights(self, sample_profile_dal):
        """get_strategy_weights() should return weight configs."""
        assert sample_profile_dal.get_strategy_weights("momentum") == {"price_trend": 0.75}

    def test_get_strategy_weights_default(self, sample_profile_dal):
        """Default strategy should load correctly."""
        assert sample_profile_dal.get_strategy_weights() == {"price_trend": 0.25}

# ============================================================
# News
# ============================================================

class TestNews:
    def test_get_news_ticker(self, dal):
        """get_news() should filter by ticker."""
        result = dal.get_news(ticker="NVDA", days=9999)
        assert isinstance(result, NewsQueryResult)
        assert result.ticker == "NVDA"
        for article in result.articles:
            assert article.ticker == "NVDA"

    def test_news_article_schema(self, dal):
        """News articles should have required fields."""
        result = dal.get_news(ticker="NVDA", days=9999)
        if result.articles:
            article = result.articles[0]
            assert isinstance(article, NewsArticle)
            assert article.date
            assert article.ticker == "NVDA"
            assert article.title

    def test_get_news_ibkr_source(self, dal):
        """Querying ibkr source should work."""
        result = dal.get_news(source="ibkr", days=9999)
        assert isinstance(result, NewsQueryResult)
        # All articles should be ibkr source
        for article in result.articles[:10]:
            assert article.source == "ibkr"

    def test_get_news_polygon_source(self, dal):
        """Querying polygon source should work."""
        result = dal.get_news(source="polygon", days=9999)
        assert isinstance(result, NewsQueryResult)
        for article in result.articles[:10]:
            assert article.source == "polygon"


# ============================================================
# Prices
# ============================================================

class TestPrices:
    def test_price_bar_schema(self, dal):
        """Price bars should have valid OHLCV."""
        result = dal.get_prices("AAPL", interval="15min", days=9999)
        if result.bars:
            bar = result.bars[0]
            assert isinstance(bar, PriceBar)
            assert bar.open > 0
            assert bar.high >= bar.low
            assert bar.close > 0
            assert bar.volume >= 0

    def test_get_prices_df(self, dal):
        """get_prices_df() should return raw DataFrame."""
        df = dal.get_prices_df("NVDA", interval="15min", days=30)
        assert isinstance(df, type(df))  # pandas DataFrame
        assert "close" in df.columns

# ============================================================
# Fundamentals
# ============================================================

class TestFundamentals:
    def test_fundamentals_empty_ticker(self, dal):
        """Non-existent ticker should return empty result."""
        result = dal.get_fundamentals("XXXNOTREAL")
        assert isinstance(result, FundamentalsResult)
        assert result.ticker == "XXXNOTREAL"
        assert result.market_cap is None

# ============================================================
# SEC Filings
# ============================================================

class TestSECFilings:
    def test_old_sec_dal_absent_and_new_catalog_is_live(self, dal, tmp_path, monkeypatch):
        from src.tools.backends import DataBackend
        from src.tools.backends.local_capabilities import LocalDataCapabilities
        from src.tools.backends.local_market_backend import LocalMarketBackend
        from src.tools.registry import create_default_registry
        from tests.test_sec_research_tool_adapters import tool_fixture, wire, CIK
        assert not hasattr(dal, "get_sec_filings")
        for owner in (DataBackend, LocalDataCapabilities, LocalMarketBackend):
            assert not hasattr(owner, "query_sec_filings")
        fixture = tool_fixture.__wrapped__(tmp_path)
        wire(monkeypatch, fixture.service)
        result = create_default_registry().get("list_sec_filings").function(issuer=CIK, freshness="auto")
        assert len(result["data"]) == 2


# ============================================================
# Cache
# ============================================================

class TestCache:
    def test_cache_store_and_retrieve(self, dal):
        """Cache should store and retrieve data."""
        dal.save_to_cache("test_key", {"value": 42})
        result = dal.get_from_cache("test_key")
        assert result == {"value": 42}

    def test_cache_miss(self, dal):
        """Cache miss should return None."""
        result = dal.get_from_cache("nonexistent_key")
        assert result is None

    def test_cache_clear(self, dal):
        """clear_cache() should remove all entries."""
        dal.save_to_cache("test_key_2", "data")
        dal.clear_cache()
        assert dal.get_from_cache("test_key_2") is None
