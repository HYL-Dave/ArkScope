"""Direct financial calculator, schema and cache contracts."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest


class TestTechMetrics:
    """Test FinancialMetricsCalculator.get_tech_metrics()."""

    def _make_calculator(self, income_data, cashflow_data):
        """Create a calculator with mocked SEC data."""
        from data_sources.financial_metrics_calculator import FinancialMetricsCalculator

        calc = FinancialMetricsCalculator.__new__(FinancialMetricsCalculator)
        calc.ticker = "TEST"
        calc.sec = MagicMock()
        calc.years_for_growth = 2
        def with_basis(rows):
            return [{"report_period": f"{2025 - i}-12-31", "fiscal_period": f"{2025 - i}-FY",
                     "period": "annual", "currency": "USD", "input_basis_version":"sec-period-debt-v1", **row} for i, row in enumerate(rows)]
        calc._income_statements = with_basis(income_data)
        calc._balance_sheets = None
        calc._cash_flow_statements = with_basis(cashflow_data)
        return calc

    def test_sbc_to_revenue(self):
        income = [{"revenue": 100_000, "research_and_development": 10_000}]
        cashflow = [{"share_based_compensation": 5_000, "free_cash_flow": 30_000}]
        calc = self._make_calculator(income, cashflow)
        tech = calc.get_tech_metrics()
        assert tech["sbc_to_revenue"] == 0.05
        assert tech["sbc_absolute"] == 5_000

    def test_rd_to_revenue(self):
        income = [{"revenue": 200_000, "research_and_development": 30_000}]
        cashflow = [{"share_based_compensation": None, "free_cash_flow": 50_000}]
        calc = self._make_calculator(income, cashflow)
        tech = calc.get_tech_metrics()
        assert tech["rd_to_revenue"] == 0.15
        assert tech["rd_absolute"] == 30_000
        assert tech["sbc_to_revenue"] is None

    def test_rule_of_40(self):
        # Two years of income for growth calculation
        income = [
            {"revenue": 120_000, "research_and_development": 10_000,
             "net_income": 40_000, "operating_income": 50_000,
             "earnings_per_share": 2.0},
            {"revenue": 100_000, "research_and_development": 8_000,
             "net_income": 30_000, "operating_income": 40_000,
             "earnings_per_share": 1.5},
        ]
        cashflow = [
            {"share_based_compensation": 5_000, "free_cash_flow": 36_000,
             "depreciation_and_amortization": 10_000},
            {"share_based_compensation": 4_000, "free_cash_flow": 25_000,
             "depreciation_and_amortization": 8_000},
        ]
        calc = self._make_calculator(income, cashflow)
        # Need balance sheets for growth calc
        calc._balance_sheets = [
            {"shareholders_equity": 200_000},
            {"shareholders_equity": 180_000},
        ]
        tech = calc.get_tech_metrics()
        # revenue_growth = (120000 - 100000) / 100000 = 0.2 (20%)
        # fcf_margin = 36000 / 120000 = 0.3 (30%)
        # rule_of_40 = (0.2 + 0.3) * 100 = 50.0
        assert tech["rule_of_40"] == 50.0

    def test_no_revenue_returns_none(self):
        income = [{"revenue": 0}]
        cashflow = [{"share_based_compensation": 5_000, "free_cash_flow": 10_000}]
        calc = self._make_calculator(income, cashflow)
        tech = calc.get_tech_metrics()
        assert tech["sbc_to_revenue"] is None
        assert tech["rd_to_revenue"] is None

    def test_empty_statements(self):
        calc = self._make_calculator([], [])
        tech = calc.get_tech_metrics()
        assert all(v is None for v in tech.values())


# ============================================================
# DetailedFinancials Schema
# ============================================================

class TestDetailedFinancialsSchema:
    """Test DetailedFinancials Pydantic model."""

    def test_minimal_creation(self):
        from src.tools.schemas import DetailedFinancials
        df = DetailedFinancials(ticker="TEST")
        assert df.ticker == "TEST"
        assert df.data_source == "sec_edgar"
        assert df.ev_to_ebitda is None
        assert df.valuation_price_basis.available is False
        assert df.valuation_price_basis.empty_reason == "no_qualified_price"

    def test_full_creation(self):
        from src.tools.schemas import DetailedFinancials
        df = DetailedFinancials(
            ticker="NVDA",
            ev_to_ebitda=55.0,
            sbc_to_revenue=0.036,
            rd_to_revenue=0.099,
            rule_of_40=160.8,
            valuation_price_basis={
                "available": True,
                "source": "local_market_db",
                "interval": "15min",
                "required_market_date": "2026-06-23",
                "market_date": "2026-06-23",
                "timestamp": "2026-06-23T20:00:00+00:00",
                "price": 107.0,
                "empty_reason": None,
            },
        )
        assert df.ev_to_ebitda == 55.0
        assert df.rule_of_40 == 160.8
        assert df.valuation_price_basis.price == 107.0
        assert df.valuation_price_basis.source == "local_market_db"

    def test_model_dump(self):
        from src.tools.schemas import DetailedFinancials
        df = DetailedFinancials(ticker="TEST", pe_ratio=25.0)
        d = df.model_dump()
        assert d["ticker"] == "TEST"
        assert d["pe_ratio"] == 25.0
        assert d["valuation_price_basis"] == {
            "available": False,
            "source": None,
            "interval": None,
            "required_market_date": None,
            "market_date": None,
            "timestamp": None,
            "price": None,
            "empty_reason": "no_qualified_price",
        }


# ============================================================
# DB Cache
# ============================================================

class TestFinancialCache:
    """Test financial cache read/write in DB backend."""

    def test_cache_miss_returns_none(self, tmp_path):
        """The current local cache returns no value for an unknown key."""
        from src.tools.backends.local_market_backend import LocalMarketBackend

        backend = LocalMarketBackend(
            market_db=str(tmp_path / "market_data.db"),
        )

        assert backend.get_financial_cache("metrics_TEST_annual") is None


class TestLiveTechMetrics:
    """Live tests against SEC EDGAR (requires network)."""

    @pytest.mark.skipif(
        True,  # Set to False to run manually
        reason="Live SEC EDGAR test — run manually"
    )
    def test_nvda_tech_metrics(self):
        from data_sources.financial_metrics_calculator import FinancialMetricsCalculator
        calc = FinancialMetricsCalculator("NVDA")
        tech = calc.get_tech_metrics()
        # NVDA should have meaningful SBC and R&D
        assert tech["sbc_to_revenue"] is not None
        assert tech["rd_to_revenue"] is not None
        assert tech["rule_of_40"] is not None
        # NVDA Rule of 40 should be very high
        assert tech["rule_of_40"] > 50
