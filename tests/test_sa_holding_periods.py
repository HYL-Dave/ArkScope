"""Dated tranche history, not ticker reuse or disappearance, defines periods."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest

from src.sa.holding_periods import plan_period_transition, semantic_membership
from tests.sa_holding_period_fixtures import AT, pick, pair, identity, inventory_shape, scope_replace


def transition(rows, previous=None, *, now=AT, identities=None, task="task-1"):
    return plan_period_transition(previous, pair(rows, now=now, pair_id=task), rows,
                                  identities or identity(rows), now=now)


def test_bootstrap_interval_union():
    rows = inventory_shape()
    result = transition(rows)
    assert result.status == "admitted"
    periods = list(result.projection.periods.values())
    assert len(periods) == 99
    assert sum(p["state"] == "current" for p in periods) == 48
    assert sum(p["state"] == "closed" for p in periods) == 51
    closed = {p["security_key"] for p in periods if p["state"] == "closed"}
    current = {p["security_key"] for p in periods if p["state"] == "current"}
    assert len(closed - current) == 50
    reentries = sorted((p for p in periods if p["security_key"] == "QXAK"), key=lambda p: p["entry_date"])
    assert [(p["entry_date"], p["exit_date"]) for p in reentries] == [
        ("2052-05-01", "2053-08-25"), ("2054-02-17", None)]
    assert all(p["source"] == "portfolio_dates_reconstructed" for p in periods)
    assert all(p["first_observed_at"] == AT.isoformat() for p in periods)
    assert result.events == ()


def test_current_plus_closed_is_trim():
    initial = (pick(weight="50"), pick(71, picked="2052-01-01", weight="50"))
    before = transition(initial).projection
    rows = initial + (pick(status="closed", closed="2054-10-15", weight=None),)
    result = transition(rows, before, task="task-2")
    assert result.status == "admitted"
    assert [e["kind"] for e in result.events] == ["trim"]
    assert result.projection.periods.keys() == before.periods.keys()
    assert list(result.projection.periods.values())[0]["state"] == "current"


def test_last_exposure_closes_period_and_confirmed_reentry_opens_another():
    original = (pick(weight="50"), pick(80, "OTHER", weight="50"))
    before = transition(original).projection
    tomorrow = AT+timedelta(days=1)
    sale = (pick(status="closed", closed="2054-10-16", weight=None), pick(80, "OTHER"))
    closed = transition(sale, before, now=tomorrow, task="task-2")
    assert closed.status == "admitted"
    assert [e["kind"] for e in closed.events] == ["exit"]
    old = next(p for p in closed.projection.periods.values() if p["security_key"] == "QXAT")
    assert old["exit_date"] == "2054-10-16"
    reentry = sale[:1] + (pick(72, picked="2054-10-17", weight="50"), pick(80, "OTHER", weight="50"))
    new = transition(reentry, closed.projection, now=AT+timedelta(days=2), task="task-3")
    assert new.status == "admitted"
    assert [e["kind"] for e in new.events] == ["reentry"]
    qxat = [p for p in new.projection.periods.values() if p["security_key"] == "QXAT"]
    assert len(qxat) == 2
    assert old["period_id"] in new.projection.periods


def test_addition_keeps_period_entry_and_id():
    before = transition((pick(),)).projection
    rows = (pick(weight="50"), pick(71, picked="2054-10-15", weight="50"))
    result = transition(rows, before, task="task-2")
    assert [e["kind"] for e in result.events] == ["addition"]
    assert result.projection.periods.keys() == before.periods.keys()
    assert list(result.projection.periods.values())[0]["entry_date"] == "2051-01-01"


def test_weight_only_change_does_not_change_semantic_revision_or_emit_event():
    initial = (pick(weight="50"), pick(71, "OTHER", weight="50"))
    before = transition(initial).projection
    changed = (replace(initial[0], holding_pct=Decimal("49")), replace(initial[1], holding_pct=Decimal("51")))
    result = transition(changed, before, now=AT+timedelta(hours=1), task="task-2")
    assert result.status == "admitted"
    assert result.events == ()
    assert not result.semantic_changed
    assert result.projection.semantic_revision == before.semantic_revision
    assert semantic_membership(result.projection) == semantic_membership(before)
    assert result.projection.last_pair["pair_id"] == "task-2"


def test_rejected_pair_cannot_partially_update_previous_projection():
    initial = (pick(),)
    before = transition(initial).projection
    rows = initial + (pick(status="closed", closed="2054-10-15", weight=None),)
    proof = scope_replace(pair(rows), skipped_count=1, visible_data_rows=2)
    result = plan_period_transition(before, proof, rows, identity(rows), now=AT)
    assert result.status == "unavailable"
    assert result.projection == before
    assert result.events == ()


def test_missing_closed_evidence_preserves_prior_state():
    before = transition((pick(weight="50"), pick(80, "OTHER", weight="50"))).projection
    result = transition((pick(80, "OTHER"),), before, task="task-2")
    assert result.status == "admitted"
    assert result.projection.tranches == before.tranches
    assert result.projection.periods == before.periods
    assert result.projection.uncertainties[0]["state"] == "exit_unresolved"
    assert result.events == ()


@pytest.mark.parametrize("sale_day", ["2054-09-08", "2054-10-15"])
def test_old_trim_does_not_supply_full_exit_date(sale_day):
    original = (pick(weight="50"), pick(80, "OTHER", weight="50"),
                pick(status="closed", closed=sale_day, weight=None))
    before = transition(original).projection
    result = transition((pick(80, "OTHER"), original[2]), before, task="task-2")
    assert result.status == "admitted"
    assert result.projection.tranches == before.tranches
    assert result.projection.uncertainties[0]["state"] == "exit_unresolved"


def test_late_discovered_trim_cannot_backdate_exit_before_known_current():
    before = transition((pick(weight="50"), pick(80, "OTHER", weight="50"))).projection
    rows = (pick(80, "OTHER"), pick(status="closed", closed="2054-09-08", weight=None))
    result = transition(rows, before, task="task-2")
    assert result.status == "admitted"
    assert result.projection.uncertainties[0]["reason_code"] == "sa_holding_exit_evidence_missing"
    assert result.projection.tranches == before.tranches


def test_later_closed_date_cannot_silently_rewrite_admitted_exit():
    original = (pick(), pick(71, "OTHER", status="closed", closed="2054-09-01", weight=None))
    before = transition(original).projection
    rows = original + (replace(original[1], closed_date="2054-09-02"),)
    result = transition(rows, before, task="task-2")
    assert result.status == "admitted"
    assert result.projection.uncertainties[0]["reason_code"] == "sa_holding_boundary_conflict"
    assert result.projection.tranches == before.tranches
    assert result.events == ()


def test_older_sale_in_closed_tranche_is_history_not_new_trim():
    original = (pick(), pick(71, "OTHER", status="closed", closed="2054-09-01", weight=None))
    before = transition(original).projection
    rows = original + (replace(original[1], closed_date="2054-08-01"),)
    result = transition(rows, before, task="task-2")
    assert result.status == "admitted"
    assert result.projection.periods == before.periods
    assert [event["kind"] for event in result.events] == ["history_reconstruction"]
    assert result.events[0]["source"] == "portfolio_dates_reconstructed"
    assert result.events[0]["effective_date"] == "2054-08-01"


def test_closed_missing_rows_do_not_retract_sale():
    original = (pick(), pick(71, "OTHER", status="closed", closed="2054-09-01", weight=None))
    before = transition(original).projection
    result = transition((original[0],), before, task="task-2")
    assert result.status == "admitted"
    assert semantic_membership(result.projection) == semantic_membership(before)
    assert result.events == ()


def test_identity_reuse_does_not_merge_related_or_terminal_securities():
    rows = (pick(security="QXAT-new"),
            pick(71, picked="2048-01-01", status="closed", closed="2050-01-01", weight=None, security="QXAT-old"))
    result = transition(rows)
    assert len(result.projection.periods) == 2
    assert {p["security_key"] for p in result.projection.periods.values()} == {"QXAT-new", "QXAT-old"}
    bad = replace(identity(rows), exclusions=(70,))
    isolated = transition(rows, identities=bad)
    assert isolated.status == "admitted"
    assert {p["security_key"] for p in isolated.projection.periods.values()} == {"QXAT-old"}
    assert isolated.projection.uncertainties[0]["lineage_ids"] == [70]


def test_provider_alias_preserves_local_ids_without_false_reentry():
    rows = (pick(), pick(49, "QXAO", "2052-12-16", "closed", "2054-02-02", None, "QXAM"),
            pick(42, "QXAM", "2052-12-16", "closed", "2054-02-02", None))
    bindings = identity(rows, aliases={70:"70", 49:"42", 42:"42"})
    result = transition(rows, identities=bindings)
    assert result.status == "admitted"
    assert len(result.projection.periods) == 2
    assert result.projection.tranches["42"]["lineage_ids"] == [42, 49]
    assert result.events == ()
    unknown = replace(bindings, securities={70:"QXAT", 42:"QXAM"})
    isolated = transition(rows, identities=unknown)
    assert isolated.status == "admitted"
    assert isolated.projection.tranches["42"]["lineage_ids"] == [42]
    assert isolated.projection.uncertainties[0]["lineage_ids"] == [49]


def test_identity_change_never_silently_rebinds_existing_tranche():
    rows = (pick(),)
    before = transition(rows).projection
    rebound = replace(identity(rows, fingerprint="changed"), securities={70:"OTHER"})
    result = transition(rows, before, identities=rebound, task="task-2")
    assert result.status == "admitted"
    assert result.projection.tranches == before.tranches
    assert result.projection.uncertainties


def test_new_authority_membership_can_admit_addition_without_rebinding_old_rows():
    before = transition((pick(),)).projection
    rows = (pick(weight="50"), pick(71, picked="2054-10-15", weight="50"))
    result = transition(rows, before, identities=identity(rows, fingerprint="new-member"), task="task-2")
    assert result.status == "admitted"
    assert [e["kind"] for e in result.events] == ["addition"]


def test_same_day_touch_does_not_invent_intraday_reentry():
    rows = (pick(picked="2054-02-01"),
            pick(71, picked="2053-01-01", status="closed", closed="2054-02-01", weight=None))
    result = transition(rows)
    assert len(result.projection.periods) == 1
    assert "date_grain_boundary" in next(iter(result.projection.periods.values()))["boundary_reasons"]


def test_replay_of_pair_and_reordered_rows_is_semantic_noop():
    rows = inventory_shape()
    before = transition(rows).projection
    result = transition(tuple(reversed(rows)), before)
    assert result.status == "admitted"
    assert result.events == ()
    assert result.projection.semantic_revision == before.semantic_revision


def test_duplicate_economic_current_tranches_are_rejected_after_identity_resolution():
    rows = (pick(weight="50"), pick(71, "ALIAS", weight="50", security="QXAT"))
    result = transition(rows, identities=identity(rows, aliases={70:"70", 71:"70"}))
    assert result.status == "admitted"
    assert result.projection.tranches == {}
    assert result.projection.uncertainties[0]["lineage_ids"] == [70, 71]


def test_late_historical_closed_row_is_reconstruction_not_new_transaction():
    before = transition((pick(),)).projection
    rows = (pick(), pick(38, "QXAK", "2052-05-01", "closed", "2053-08-25", None))
    result = transition(rows, before, task="task-2")
    assert result.status == "admitted"
    assert [e["kind"] for e in result.events] == ["history_reconstruction"]
    assert result.events[0]["source"] == "portfolio_dates_reconstructed"


def test_conflicting_alias_dates_are_not_silently_coalesced():
    rows = (pick(), pick(49, "QXAO", "2052-12-16", "closed", "2054-02-02", None, "QXAM"),
            pick(42, "QXAM", "2052-12-16", "closed", "2054-02-03", None))
    result = transition(rows, identities=identity(rows, aliases={70:"70", 49:"42", 42:"42"}))
    assert result.status == "admitted"
    assert set(result.projection.tranches) == {"70"}
    assert result.projection.uncertainties[0]["lineage_ids"] == [42, 49]
