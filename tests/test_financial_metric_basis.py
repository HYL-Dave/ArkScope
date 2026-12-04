"""Financial claims need matching periods and retained input evidence."""

from dataclasses import replace

import pytest

from data_sources.sec_edgar_financials import BalanceSheet, IncomeStatement
from src.tools.analysis_tools import _build_result_from_statements
from src.fundamentals.metric_basis import SEC_STATEMENT_BASIS_VERSION


def income(end="2025-12-31", fiscal="2025-FY", period="annual", **values):
    return IncomeStatement("TEST", end, fiscal, period, "USD", input_basis_version=SEC_STATEMENT_BASIS_VERSION, **values)


def balance(**values):
    return BalanceSheet("TEST", "2025-12-31", "2025-FY", "annual", "USD", input_basis_version=SEC_STATEMENT_BASIS_VERSION, **values)


def analyze(inc=(), bal=(), cash=()):
    return _build_result_from_statements("TEST", "sec_edgar", list(inc), list(bal), list(cash))


@pytest.mark.parametrize("debt,want", [(20, 0.5), (0, 0.0), (None, None)])
def test_debt_is_not_total_liabilities_and_missing_is_not_zero(debt, want):
    result = analyze(bal=[balance(total_debt=debt, total_liabilities=80, shareholders_equity=40)])
    assert result.debt_to_equity == want
    if want is not None:
        assert result.metric_basis["debt_to_equity"]["numerator"] == "total_debt"
    else:
        assert result.metric_gaps["debt_to_equity"] == "debt_unavailable"


@pytest.mark.parametrize("change", [{"report_period": "2016-12-31"}, {"currency": "EUR"}])
def test_roe_cannot_mix_independent_periods_or_currencies(change):
    result = analyze([income(net_income=10)], [replace(balance(shareholders_equity=40, total_assets=100), **change)])
    assert result.roe is None and result.roa is None
    assert result.metric_gaps["roe"] == "statement_basis_mismatch"


def test_quarterly_earnings_are_not_silently_annualized():
    result = analyze([income(period="quarterly", fiscal="2025-Q4", net_income=10)],
                     [replace(balance(shareholders_equity=40), period="quarterly", fiscal_period="2025-Q4")])
    assert result.roe is None
    assert result.metric_gaps["roe"] == "annual_income_required"


def test_annual_return_discloses_period_end_not_average_equity():
    result = analyze([income(net_income=10)], [balance(shareholders_equity=40)])
    assert result.roe == 0.25
    assert result.metric_basis["roe"]["denominator_basis"] == "period_end"


def test_nonconsecutive_years_do_not_claim_year_over_year_growth():
    result = analyze([income(revenue=120), income("2023-12-31", "2023-FY", revenue=100)])
    assert result.revenue_growth is None
    assert result.metric_gaps["revenue_growth"] == "comparable_previous_period_unavailable"


def test_quarter_growth_requires_adjacent_fiscal_quarters_and_names_its_basis():
    latest = income("2025-09-30", "2025-Q3", "quarterly", revenue=120)
    adjacent = income("2025-06-30", "2025-Q2", "quarterly", revenue=100)
    valid = analyze([latest, adjacent])
    assert valid.revenue_growth == 0.2
    assert valid.metric_basis["revenue_growth"]["comparison"] == "quarter_over_quarter"
    invalid = analyze([latest, replace(adjacent, report_period="2025-03-31", fiscal_period="2025-Q1")])
    assert invalid.revenue_growth is None


def test_cached_legacy_fundamentals_are_recomputed_without_mutating_payload():
    from src.fundamentals.cache import validate_positive_annual_sec_payload

    payload = analyze([income(net_income=10)], [balance(total_debt=20, shareholders_equity=40)]).model_dump()
    payload["debt_to_equity"] = 999
    payload["roe"] = 999
    result = validate_positive_annual_sec_payload(payload, ticker="TEST")
    assert result.debt_to_equity == 0.5 and result.roe == 0.25
    assert payload["debt_to_equity"] == 999


def test_cached_legacy_ratio_without_inputs_is_withheld_not_trusted():
    from src.fundamentals.cache import validate_positive_annual_sec_payload

    result = validate_positive_annual_sec_payload({"ticker":"TEST", "data_source":"sec_edgar",
        "snapshot_date":"2025-12-31", "roe":999, "debt_to_equity":999}, ticker="TEST")
    assert result is not None
    assert result.roe is None and result.debt_to_equity is None
    assert result.metric_gaps["roe"] == "income_unavailable"


def test_extreme_numeric_input_cannot_crash_ratio_validation():
    from src.fundamentals.metric_basis import ratio
    assert ratio(10**1000, 1) is None


def test_unverified_latest_input_cannot_silently_select_an_older_year():
    latest = replace(income(revenue=200, net_income=40), input_basis_version=None)
    prior = income("2024-12-31", "2024-FY", revenue=100, net_income=10)
    assert analyze([latest, prior]).net_margin is None
