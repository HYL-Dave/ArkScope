"""Admission rejects unusable source evidence without inferring absence."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest

from src.sa.portfolio_observation import validate_pair, rows_digest
from tests.sa_holding_period_fixtures import AT, pick, pair, scope_replace


def test_weight_gate_boundaries():
    for weights, accepted in [
        (("49.9", "50"), True), (("50.1", "50"), True),
        (("49.899", "50"), False), (("50.101", "50"), False),
        (("99.8", "0.2"), True), (("99.799", "0.201"), True),
        (("99.95", "0.05"), True), (("100", "0.00"), True),
    ]:
        rows = (pick(weight=weights[0]), pick(71, "QXAT", "2052-01-01", weight=weights[1]))
        assert (validate_pair(pair(rows), rows, now=AT) == ()) is accepted


@pytest.mark.parametrize("value", [None, True, False, "NaN", "Infinity", "-Infinity", "bad", -1])
def test_invalid_weights_fail_closed(value):
    original = (pick(),)
    rows = (replace(original[0], holding_pct=value),)
    assert validate_pair(pair(original), rows, now=AT)


@pytest.mark.parametrize("field,value,reason", [
    ("generation", 2, "sa_portfolio_pair_mixed_generation"),
    ("pair_id", "other-task", "sa_portfolio_pair_mixed_generation"),
    ("ledger_id", "other-ledger", "sa_portfolio_pair_mixed_generation"),
    ("skipped_count", 1, "sa_portfolio_rows_skipped"),
    ("visible_data_rows", 2, "sa_portfolio_rows_skipped"),
    ("parsed_count", 0, "sa_portfolio_rows_skipped"),
    ("rows_sha256", "0"*64, "sa_portfolio_pair_source_changed"),
    ("scope", "closed", "sa_portfolio_pair_incomplete"),
    ("weight_sum", "99", "sa_portfolio_weight_invalid"),
    ("minimum_weight", "99", "sa_portfolio_weight_invalid"),
    ("admission_basis", "complete", "sa_portfolio_pair_incomplete"),
])
def test_pair_fences(field, value, reason):
    rows = (pick(),)
    assert reason in validate_pair(scope_replace(pair(rows), **{field: value}), rows, now=AT)


@pytest.mark.parametrize("seconds,accepted", [(300, True), (301, False)])
def test_pair_skew_boundary(seconds, accepted):
    rows = (pick(),)
    earlier = (AT-timedelta(seconds=seconds)).isoformat()
    proof = scope_replace(pair(rows), observed_at=earlier, snapshot_ts=earlier)
    assert (validate_pair(proof, rows, now=AT) == ()) is accepted


@pytest.mark.parametrize("seconds,accepted", [(14400, True), (14401, False)])
def test_pair_age_boundary(seconds, accepted):
    rows = (pick(),)
    assert (validate_pair(pair(rows, now=AT-timedelta(seconds=seconds)), rows, now=AT) == ()) is accepted


@pytest.mark.parametrize("stamp", ["2054-10-15T15:00:01Z", "2054-10-15T15:00:00", "bad"])
def test_future_and_naive_observations_are_not_clamped(stamp):
    rows = (pick(),)
    assert validate_pair(scope_replace(pair(rows), observed_at=stamp), rows, now=AT)


def test_closed_rows_have_no_completeness_or_weight_requirement():
    rows = (pick(), pick(71, "XYZ", status="closed", closed="2054-09-01", weight=None))
    assert validate_pair(pair(rows), rows, now=AT) == ()
    assert "sa_portfolio_rows_skipped" in validate_pair(
        scope_replace(pair(rows), "closed", skipped_count=1, visible_data_rows=2), rows, now=AT)


@pytest.mark.parametrize("change", [
    {"picked_date": "2054-02-30"}, {"picked_date": None},
    {"portfolio_status": "other"}, {"lineage_id": True},
    {"closed_date": "2048-01-01", "portfolio_status": "closed"},
    {"picked_date": "2054-10-16"},
])
def test_invalid_identity_and_dates_fail(change):
    original = (pick(),)
    rows = (replace(original[0], **change),)
    assert validate_pair(pair(original), rows, now=AT)


def test_empty_or_duplicate_current_is_not_admitted():
    assert validate_pair(pair(()), (), now=AT)
    duplicate = (pick(weight="50"), pick(weight="50"))
    assert validate_pair(pair(duplicate), duplicate, now=AT)


def test_zero_weights_do_not_bypass_the_total_weight_gate():
    rows = (pick(weight="0"), pick(71, "QXAR", "2054-10-15", weight="0"))
    assert validate_pair(pair(rows), rows, now=AT) == ("sa_portfolio_weight_invalid",)


def test_source_digest_is_order_independent_but_binds_weight_and_dates():
    rows = (pick(weight="50"), pick(71, "XYZ", weight="50"))
    assert rows_digest(rows) == rows_digest(tuple(reversed(rows)))
    assert rows_digest(rows) != rows_digest((replace(rows[0], holding_pct=Decimal("49.9")), rows[1]))
    assert rows_digest(rows) != rows_digest((replace(rows[0], picked_date="2052-01-01"), rows[1]))


def test_small_unseen_weight_is_not_a_completeness_proof():
    rows = tuple(pick(i+1, f"S{i}", weight="2") for i in range(49)) + (pick(60, "LAST", weight="1.95"),)
    assert validate_pair(pair(rows), rows, now=AT) == ()


def test_future_closed_date_rejected_even_with_matching_hash_and_counts():
    rows = (pick(), pick(71, "XYZ", status="closed", closed="2054-10-16", weight=None))
    assert validate_pair(pair(rows), rows, now=AT) == ("sa_portfolio_pair_incomplete",)


@pytest.mark.parametrize("scope", ["current", "closed"])
def test_parsed_count_matches_saved_rows_not_only_visible_count(scope):
    rows = (pick(), pick(71, "XYZ", status="closed", closed="2054-09-01", weight=None))
    proof = scope_replace(pair(rows), scope, visible_data_rows=2, parsed_count=2)
    assert validate_pair(proof, rows, now=AT) == ("sa_portfolio_rows_skipped",)
