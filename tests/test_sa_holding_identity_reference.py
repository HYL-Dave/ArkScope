"""Approved renames extend an existing holding, never create another entry."""

from dataclasses import replace
from datetime import timedelta
import sqlite3

import pytest

from src import sa_capture_store
from src.sa.holding_period_store import (
    apply_period_transition, load_projection, read_identity_view, replay_membership,
)
from src.sa.holding_periods import semantic_membership
from src.sa_tracking_memberships import SaTrackingMembershipStore
from tests.sa_holding_period_fixtures import AT, identity, pick
from tests.test_sa_holding_period_store import seed_lineages
from tests.test_sa_holding_periods import transition


def bind(conn, rows):
    conn.execute("BEGIN")
    SaTrackingMembershipStore.reconcile_in_transaction(conn, [
        {"lineage_id":r.lineage_id, "ticker":r.symbol, "picked_date":r.picked_date,
         "portfolio_status":r.portfolio_status, "observed_at":AT.isoformat()} for r in rows],
        at=AT.isoformat(), bootstrap_actor="attended_user")
    conn.commit()


@pytest.fixture
def profile(tmp_path):
    conn = sqlite3.connect(tmp_path / "profile.db")
    conn.row_factory = sqlite3.Row
    SaTrackingMembershipStore.install(conn)
    conn.execute("CREATE TABLE ticker_identity_links (source_ticker TEXT, successor_ticker TEXT, reversed_at TEXT)")
    conn.commit()
    yield conn
    conn.close()


def project(conn, rows, previous=None, task="task-1"):
    view = read_identity_view(conn, rows)
    resolved = tuple(replace(r, security_key=view.securities.get(r.lineage_id, "")) for r in rows)
    return transition(resolved, previous, identities=view, task=task)


def test_later_approved_rename_converges_and_replays_original_period(profile, tmp_path):
    original = (pick(70, "QXAI", picked="2054-03-02"),)
    renamed = (pick(71, "QXAIX", picked="2054-03-02"),)
    bind(profile, original)
    first = project(profile, original)
    before = first.projection
    pending = project(profile, renamed, before, "task-2")
    assert pending.status == "admitted"
    assert {u["state"] for u in pending.projection.uncertainties} == {"uncertain", "exit_unresolved"}
    profile.execute("INSERT INTO ticker_identity_links VALUES ('QXAI','QXAIX',NULL)")
    profile.commit()
    bind(profile, renamed)
    resolved = project(profile, renamed, pending.projection, "task-3")
    assert resolved.status == "admitted"
    assert resolved.projection.uncertainties == []
    assert resolved.projection.periods.keys() == before.periods.keys()
    assert resolved.projection.tranches.keys() == before.tranches.keys()
    period = next(iter(resolved.projection.periods.values()))
    assert (period["security_key"], period["entry_date"], period["state"]) == ("QXAIX", "2054-03-02", "current")
    assert next(iter(resolved.projection.tranches.values()))["lineage_ids"] == [70, 71]
    assert [e["kind"] for e in resolved.events] == ["identity_reference"]
    repeated = project(profile, renamed, resolved.projection, "task-4")
    assert repeated.events == () and not repeated.semantic_changed
    assert repeated.projection.uncertainties == []
    with sa_capture_store.connect(str(tmp_path / "sa.db")) as conn:
        seed_lineages(conn, original+renamed)
        for candidate in (first, pending, resolved, repeated):
            prior = load_projection(conn)
            conn.execute("BEGIN IMMEDIATE")
            apply_period_transition(conn, candidate, expected_revision=prior.semantic_revision if prior else 0)
            conn.commit()
            assert replay_membership(conn) == semantic_membership(load_projection(conn))
        assert conn.execute("SELECT count(*) FROM sa_holding_periods").fetchone()[0] == 1
        assert [r[0] for r in conn.execute("SELECT kind FROM sa_holding_events")] == ["identity_reference"]
        assert conn.execute("SELECT count(DISTINCT economic_tranche_id) FROM sa_holding_period_members").fetchone()[0] == 1
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize("ambiguous", ["date", "many_to_one"])
def test_approved_rename_with_ambiguous_tranches_freezes_only_affected_security(profile, ambiguous):
    original = (pick(70, "QXAI", picked="2054-03-02", weight="50"), pick(80, "OK", weight="50"))
    if ambiguous == "many_to_one":
        original = (replace(original[0], holding_pct="25"), pick(72, "QXAIY", picked="2054-03-02", weight="25"), original[1])
    bind(profile, original)
    before = project(profile, original).projection
    renamed = (pick(71, "QXAIX", picked="2054-03-03" if ambiguous == "date" else "2054-03-02", weight="25"),
               pick(80, "OK", weight="25"), pick(90, "NEW", weight="50"))
    profile.execute("INSERT INTO ticker_identity_links VALUES ('QXAI','QXAIX',NULL)")
    if ambiguous == "many_to_one":
        profile.execute("INSERT INTO ticker_identity_links VALUES ('QXAIY','QXAIX',NULL)")
    profile.commit()
    bind(profile, renamed)
    result = project(profile, renamed, before, "task-2")
    assert result.status == "admitted"
    assert result.projection.uncertainties
    for tid, tranche in before.tranches.items():
        assert result.projection.tranches[tid] == tranche
    assert [e["kind"] for e in result.events] == ["entry"]
    assert {p["security_key"] for p in result.projection.periods.values()} == {r.symbol for r in original} | {"NEW"}


def test_approved_rename_maps_two_dated_tranches_one_to_one(profile):
    original = (pick(70, "QXAI", picked="2051-03-02", weight="50"),
                pick(72, "QXAI", picked="2052-03-02", weight="50"))
    bind(profile, original)
    before = project(profile, original).projection
    renamed = (pick(71, "QXAIX", picked="2051-03-02", weight="50"),
               pick(73, "QXAIX", picked="2052-03-02", weight="50"))
    profile.execute("INSERT INTO ticker_identity_links VALUES ('QXAI','QXAIX',NULL)")
    profile.commit()
    bind(profile, renamed)
    result = project(profile, renamed, before, "task-2")
    assert result.status == "admitted" and result.projection.uncertainties == []
    assert result.projection.periods.keys() == before.periods.keys()
    assert result.projection.tranches.keys() == before.tranches.keys()
    assert sorted(t["lineage_ids"] for t in result.projection.tranches.values()) == [[70, 71], [72, 73]]
    assert [e["kind"] for e in result.events] == ["identity_reference"]


def test_approved_reference_cannot_revive_a_closed_tranche(profile):
    original = (pick(70, "QXAI", status="closed", closed="2054-09-01", weight=None), pick(80, "OK"))
    bind(profile, original)
    before = project(profile, original).projection
    renamed = (pick(71, "QXAIX", weight="50"), pick(80, "OK", weight="50"))
    profile.execute("INSERT INTO ticker_identity_links VALUES ('QXAI','QXAIX',NULL)")
    profile.commit()
    bind(profile, renamed)
    result = project(profile, renamed, before, "task-2")
    assert result.status == "admitted"
    assert result.projection.tranches == before.tranches
    assert result.projection.periods == before.periods
    assert result.events == ()
    assert result.projection.uncertainties[0]["reason_code"] == "sa_holding_boundary_conflict"


def test_arbitrary_existing_binding_change_is_not_an_authorized_rename():
    original = (pick(weight="50"), pick(80, "OTHER", weight="50"))
    before = transition(original).projection
    # Everything except the economic binding agrees; no earlier validation may
    # hide removal of the old-binding guard.
    view = identity(original, aliases={70:"replacement-key", 80:"80"})
    result = transition(original, before, identities=view, task="task-2")
    assert result.status == "admitted"
    assert result.projection.tranches == before.tranches
    assert result.projection.periods == before.periods
    assert result.events == ()
    assert result.projection.uncertainties == [{"lineage_ids":[70], "security_key":"QXAT",
        "state":"uncertain", "reason_code":"sa_holding_identity_unresolved"}]


def test_uncertainty_only_changes_increment_semantic_revision():
    rows = (pick(weight="50"), pick(80, "OTHER", weight="50"))
    before = transition(rows).projection
    result = transition(rows, before, identities=replace(identity(rows), exclusions=(70,)), task="task-2")
    assert result.events == ()
    assert semantic_membership(result.projection) == semantic_membership(before)
    assert result.projection.periods == before.periods
    assert result.semantic_changed
    assert result.projection.semantic_revision == before.semantic_revision + 1
    cleared = transition(rows, result.projection, task="task-3", now=AT+timedelta(hours=1))
    assert cleared.events == () and cleared.projection.uncertainties == []
    assert cleared.projection.semantic_revision == result.projection.semantic_revision + 1


def test_terminal_current_is_rejected_at_reducer_boundary(profile):
    rows = (pick(70, "QXAD", weight="50"), pick(80, "OK", weight="50"))
    bind(profile, rows)
    profile.execute("UPDATE sa_tracking_memberships SET reason='terminal_delisting', removed_at=?, current_tracking=0 WHERE ticker='QXAD'", (AT.isoformat(),))
    profile.commit()
    view = read_identity_view(profile, rows)
    # The owner retains terminal evidence; the reducer is the single Current
    # exclusion boundary, also exercised by pure/offline callers.
    assert view.terminal_lineages == (70,)
    assert 70 not in view.exclusions
    result = transition(rows, identities=view)
    assert result.status == "admitted"
    assert {p["security_key"] for p in result.projection.periods.values()} == {"OK"}
    assert result.projection.uncertainties[0]["lineage_ids"] == [70]
