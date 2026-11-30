"""Per-security uncertainty must not stop unrelated portfolio changes."""

from dataclasses import replace
from datetime import datetime, timedelta
import sqlite3

from src.sa.holding_period_store import read_identity_view
from src.sa.holding_periods import plan_period_transition
from src.sa_tracking_memberships import SaTrackingMembershipStore
from tests.sa_holding_period_fixtures import AT, identity, inventory_shape, pair, pick, scope_replace
from tests.test_sa_holding_periods import transition


def test_missing_exit_and_new_entry_admit_independently_then_resolve():
    original = (pick(weight="50"), pick(80, "OTHER", weight="50"))
    before = transition(original).projection
    rows = (pick(80, "OTHER", weight="50"),
            pick(81, "NEW", picked="2054-10-15", weight="50"))
    pending = transition(rows, before, now=AT+timedelta(hours=1), task="task-2")
    assert pending.status == "admitted"
    assert pending.projection.tranches["70"] == before.tranches["70"]
    assert pending.projection.tranches["80"]["last_current_at"] != before.tranches["80"]["last_current_at"]
    assert [e["kind"] for e in pending.events] == ["entry"]
    assert pending.projection.uncertainties == [{
        "lineage_ids":[70], "security_key":"QXAT", "state":"exit_unresolved",
        "reason_code":"sa_holding_exit_evidence_missing"}]
    again = transition(rows, pending.projection, now=AT+timedelta(hours=2), task="task-3")
    assert again.events == ()
    assert again.projection.semantic_revision == pending.projection.semantic_revision
    assert again.projection.uncertainties == pending.projection.uncertainties
    assert again.projection.tranches["70"]["last_current_at"] == AT.isoformat()
    # Closed can lag by a day: the last *confirmed* Current date, not the last
    # attempted sync, determines whether this sale can close the exposure.
    complete = rows + (pick(status="closed", closed="2054-10-15", weight=None),)
    resolved = transition(complete, again.projection, now=AT+timedelta(days=1), task="task-4")
    assert resolved.status == "admitted"
    assert resolved.projection.uncertainties == []
    assert [e["kind"] for e in resolved.events] == ["exit"]
    old_pid = next(pid for pid, p in before.periods.items() if p["security_key"] == "QXAT")
    assert resolved.projection.periods[old_pid]["exit_date"] == "2054-10-15"
    assert resolved.projection.periods[old_pid]["state"] == "closed"


def test_unlinked_rename_isolated_without_rebinding_or_false_entry():
    original = (pick(70, "QXAI", weight="50"), pick(80, "OTHER", weight="50"))
    before = transition(original).projection
    rows = (pick(70, "QXAIX", weight="25"), pick(80, "OTHER", weight="25"),
            pick(81, "NEW", picked="2054-10-15", weight="50"))
    view = replace(identity(rows), exclusions=(70,))
    result = transition(rows, before, identities=view, task="task-2")
    assert result.status == "admitted"
    assert result.projection.tranches["70"] == before.tranches["70"]
    assert {p["security_key"] for p in result.projection.periods.values()} == {"QXAI", "OTHER", "NEW"}
    assert [e["kind"] for e in result.events] == ["entry"]
    assert all(u["reason_code"] == "sa_holding_identity_unresolved" for u in result.projection.uncertainties)
    assert {lid for u in result.projection.uncertainties for lid in u["lineage_ids"]} == {70}


def test_closed_tranche_cannot_revive_but_unrelated_entry_still_admits():
    original = (pick(), pick(80, "OLD", status="closed", closed="2054-09-01", weight=None))
    before = transition(original).projection
    rows = (pick(weight="25"), pick(80, "OLD", weight="25"),
            pick(81, "NEW", picked="2054-10-15", weight="50"))
    result = transition(rows, before, task="task-2")
    assert result.status == "admitted"
    assert result.projection.tranches["80"] == before.tranches["80"]
    old_pid = next(pid for pid, p in before.periods.items() if p["security_key"] == "OLD")
    assert result.projection.periods[old_pid] == before.periods[old_pid]
    assert [e["kind"] for e in result.events] == ["entry"]
    assert result.projection.uncertainties == [{
        "lineage_ids":[80], "security_key":"OLD", "state":"uncertain",
        "reason_code":"sa_holding_boundary_conflict"}]


def test_identity_uncertainty_cannot_close_other_tranche_of_same_security():
    original = (pick(weight="25"), pick(71, picked="2052-01-01", weight="25"),
                pick(80, "OTHER", weight="50"))
    before = transition(original).projection
    rows = (pick(weight="25"), pick(80, "OTHER", weight="75"),
            pick(71, picked="2052-01-01", status="closed", closed="2054-10-15", weight=None))
    result = transition(rows, before, identities=replace(identity(rows), exclusions=(70,)), task="task-2")
    assert result.status == "admitted"
    for tid in ("70", "71"):
        assert result.projection.tranches[tid] == before.tranches[tid]
    assert result.events == ()
    assert result.projection.uncertainties


def test_same_day_trim_then_absence_remains_visible_not_a_global_stall():
    original = (pick(weight="50"), pick(80, "OTHER", weight="50"),
                pick(status="closed", closed="2054-10-15", weight=None))
    before = transition(original).projection
    rows = (pick(80, "OTHER", weight="50"), pick(81, "NEW", weight="50"), original[2])
    result = transition(rows, before, task="task-2")
    assert result.status == "admitted"
    assert result.projection.tranches["70"] == before.tranches["70"]
    assert result.projection.uncertainties[0]["state"] == "exit_unresolved"
    assert [e["kind"] for e in result.events] == ["entry"]


def test_conflicting_tranche_key_cannot_cross_security_partition():
    rows = (pick(weight="25"), pick(71, "OTHER", weight="25"), pick(80, "OK", weight="50"))
    view = identity(rows, aliases={70:"shared", 71:"shared", 80:"80"})
    result = transition(rows, identities=view)
    assert result.status == "admitted"
    assert set(result.projection.tranches) == {"80"}
    assert {p["security_key"] for p in result.projection.periods.values()} == {"OK"}
    assert {u["security_key"] for u in result.projection.uncertainties} == {"QXAT", "OTHER"}


def test_prior_tranche_key_cannot_be_claimed_by_another_security():
    before = transition((pick(weight="50"), pick(80, "OK", weight="50"))).projection
    rows = (pick(71, "OTHER", weight="50"), pick(80, "OK", weight="50"))
    view = identity(rows, aliases={71:"70", 80:"80"})
    result = transition(rows, before, identities=view, task="task-2")
    assert result.status == "admitted"
    assert result.projection.tranches == before.tranches
    assert result.projection.periods == before.periods
    assert result.events == ()
    assert {u["security_key"] for u in result.projection.uncertainties} == {"QXAT", "OTHER"}


def test_three_terminal_histories_keep_99_period_bootstrap_and_noop(tmp_path):
    replacements = {"X10":(8, "QXAD"), "X11":(52, "QXAP"), "X12":(87, "QXAY")}
    rows = tuple(replace(r, lineage_id=replacements[r.symbol][0], symbol=replacements[r.symbol][1],
                         security_key=replacements[r.symbol][1]) if r.symbol in replacements else r
                 for r in inventory_shape())
    assert len(rows) == 107
    # Synthetic profile bindings with the reviewed terminal reason, never a
    # production copy. All dates other than the QXAK example remain fixtures.
    with sqlite3.connect(tmp_path / "profile.db") as conn:
        conn.row_factory = sqlite3.Row
        SaTrackingMembershipStore.install(conn)
        conn.execute("BEGIN")
        SaTrackingMembershipStore.reconcile_in_transaction(conn, [
            {"lineage_id":r.lineage_id, "ticker":r.symbol, "picked_date":r.picked_date,
             "portfolio_status":r.portfolio_status, "observed_at":AT.isoformat()} for r in rows],
            at=AT.isoformat(), bootstrap_actor="attended_user")
        conn.execute("UPDATE sa_tracking_memberships SET reason='terminal_delisting', removed_at=?, "
                     "current_tracking=0 WHERE ticker IN ('QXAD','QXAP','QXAY')", (AT.isoformat(),))
        conn.commit()
        view = read_identity_view(conn, rows)
    assert view.terminal_lineages == (8, 52, 87)
    result = transition(rows, identities=view)
    assert result.status == "admitted" and result.projection.uncertainties == []
    periods = list(result.projection.periods.values())
    assert len(periods) == 99
    assert sum(p["state"] == "current" for p in periods) == 48
    assert sum(p["state"] == "closed" for p in periods) == 51
    assert len([p for p in periods if p["security_key"] == "QXAK"]) == 2
    qxat = [p for p in periods if p["security_key"] == "QXAT"]
    assert len(qxat) == 1 and len(qxat[0]["tranche_ids"]) == 2
    for p in periods:
        if p["security_key"] in {"QXAD", "QXAP", "QXAY"}:
            assert p["state"] == "closed"
            assert all(result.projection.tranches[tid]["terminal"] for tid in p["tranche_ids"])
    repeated = transition(rows, result.projection, identities=view,
                          task="task-2", now=AT+timedelta(hours=1))
    assert repeated.events == ()
    assert not repeated.semantic_changed
    assert repeated.projection.uncertainties == []


def test_current_reappearing_clears_exit_uncertainty_without_entry_event():
    rows = (pick(weight="50"), pick(80, "OTHER", weight="50"))
    before = transition(rows).projection
    missing = transition((pick(80, "OTHER"),), before, task="task-2")
    assert missing.projection.uncertainties
    reappeared = transition(rows, missing.projection, task="task-3", now=AT+timedelta(hours=1))
    assert reappeared.status == "admitted"
    assert reappeared.projection.uncertainties == []
    assert reappeared.events == ()
    assert reappeared.projection.periods.keys() == before.periods.keys()
    assert reappeared.projection.tranches["70"]["last_current_at"] == (AT+timedelta(hours=1)).isoformat()


def test_last_current_uses_current_page_time_when_closed_page_crosses_midnight():
    now = datetime.fromisoformat("2054-10-15T04:01:00+00:00")
    current_at = "2054-10-15T03:59:00+00:00"  # 10/14 23:59 in New York.
    rows = (pick(weight="50"), pick(80, "OTHER", weight="50"))
    proof = scope_replace(pair(rows, now=now), observed_at=current_at, snapshot_ts=current_at)
    before = plan_period_transition(None, proof, rows, identity(rows), now=now).projection
    assert before.tranches["70"]["last_current_at"] == current_at
    complete = (pick(80, "OTHER"), pick(status="closed", closed="2054-10-14", weight=None))
    resolved = transition(complete, before, now=now+timedelta(hours=1), task="task-2")
    assert resolved.status == "admitted" and resolved.projection.uncertainties == []
    assert [e["kind"] for e in resolved.events] == ["exit"]
    assert resolved.events[0]["effective_date"] == "2054-10-14"
