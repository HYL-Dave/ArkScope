"""Period facts, not title wording, distinguish a trim from a complete exit."""

from dataclasses import replace
import sqlite3

import pytest

from src.sa.holding_period_articles import (
    apply_period_article_links, article_evidence_sha256, focus_gaps,
    plan_period_article_links, select_focus, select_focus_slots,
)
from src.sa_article_reconciliation_store import reconcile_events
from tests.sa_period_article_fixtures import RATIONALE, article, create_case, link


@pytest.fixture
def period_articles(tmp_path):
    conn, projection = create_case(tmp_path / "sa.db")
    yield conn, projection
    conn.close()


def apply(conn, projection):
    decisions = plan_period_article_links(conn, projection)
    proof = article_evidence_sha256(conn, projection)
    conn.execute("BEGIN IMMEDIATE")
    result = apply_period_article_links(conn, decisions, expected_evidence_sha256=proof)
    conn.commit()
    return result


def test_six_auto_trims_and_user_conflict_preserve_retained_facts(period_articles):
    conn, projection = period_articles
    protected = {table:[tuple(r) for r in conn.execute(f"SELECT * FROM {table} ORDER BY 1")]
                 for table in ("sa_alpha_picks", "sa_articles", "sa_article_comments", "sa_pick_article_decisions")}
    user = tuple(conn.execute("SELECT * FROM sa_pick_article_links WHERE link_id=117").fetchone())
    decisions = plan_period_article_links(conn, projection)
    corrections = [d for d in decisions if d.existing_role == "exit" and d.link_source == "auto"]
    assert len(corrections) == 6
    assert {(d.role, d.update_subtype, d.outcome) for d in corrections} == {("update", "trim", "accepted")}
    manual = next(d for d in decisions if d.link_id == 117)
    assert manual.outcome == "conflict" and manual.role == "update"
    assert "user_link_conflict" in manual.evidence_codes
    assert next(d for d in decisions if d.article_id == "9500118").update_subtype == "trim"
    result = apply(conn, projection)
    assert result["corrected"] == 6 and result["conflicts"] == 1
    assert tuple(conn.execute("SELECT * FROM sa_pick_article_links WHERE link_id=117").fetchone()) == user
    codes = conn.execute("SELECT evidence_codes FROM sa_pick_article_links WHERE article_id='9500118' AND revoked_at IS NULL").fetchone()[0]
    assert '"update_trim"' in codes and '"substantive_true"' in codes
    for table, before in protected.items():
        assert [tuple(r) for r in conn.execute(f"SELECT * FROM {table} ORDER BY 1")] == before
    assert conn.execute("SELECT count(*) FROM sa_pick_article_links WHERE role='exit' AND revoked_at IS NULL AND link_source='auto'").fetchone()[0] == 2
    before = list(conn.iterdump())
    assert apply(conn, projection)["corrected"] == 0
    assert list(conn.iterdump()) == before
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_full_reconcile_cannot_recreate_trim_as_exit(period_articles):
    conn, projection = period_articles
    apply(conn, projection)
    conn.execute("UPDATE sa_articles SET title='Stock Sell: partial sale' WHERE article_id IN ('9500123','9500138','9500134','9500120')")
    conn.commit()
    for _ in range(2):
        reconcile_events(conn, lineage_ids=None, article_ids=None, max_events=100, enrichment_limit=0)
    auto = conn.execute("SELECT article_id,role FROM sa_pick_article_links WHERE revoked_at IS NULL AND link_source='auto'").fetchall()
    assert all(r["role"] == "update" for r in auto if r["article_id"] in {"9500123","9500138","9500134","9500120"})


def test_unadmitted_closed_rows_cannot_auto_link_full_exit(period_articles):
    conn, _ = period_articles
    conn.execute("DELETE FROM sa_portfolio_period_state")
    conn.execute("UPDATE sa_articles SET title='Stock Sell: partial sale' WHERE article_id IN ('9500123','9500138','9500134','9500120')")
    conn.execute("UPDATE sa_pick_article_links SET revoked_at='2054-10-15' WHERE link_source='auto'")
    conn.commit()
    before = [tuple(r) for r in conn.execute("SELECT * FROM sa_pick_article_links ORDER BY link_id")]
    result = reconcile_events(conn, lineage_ids=None, article_ids=None, max_events=100, enrichment_limit=0)
    assert result["auto_linked"] == 0
    assert [tuple(r) for r in conn.execute("SELECT * FROM sa_pick_article_links ORDER BY link_id")] == before


@pytest.mark.parametrize("body", [RATIONALE, RATIONALE+" [QXAT](https://evil.test/symbol/QXAT)",
                                  RATIONALE+" [QXAT](https://seekingalpha.com.evil.test/symbol/QXAT)",
                                  RATIONALE+" `https://seekingalpha.com/symbol/QXAT`"])
def test_title_only_never_establishes_update(period_articles, body):
    conn, projection = period_articles
    article(conn, "9000", None, "2054-10-01", title="QXAT valuation update", body=body)
    conn.commit()
    decisions = [d for d in plan_period_article_links(conn, projection) if d.article_id == "9000"]
    assert decisions and all(d.outcome == "candidate" for d in decisions)
    assert all("title_symbol" in d.evidence_codes and "body_symbol_link" not in d.evidence_codes for d in decisions)


@pytest.mark.parametrize("body", [RATIONALE+" QXAT", RATIONALE+" [QXAT](https://evil.test/symbol/QXAT)",
                                  RATIONALE+" [QXAT](https://seekingalpha.com.evil.test/symbol/QXAT)",
                                  RATIONALE+" `https://seekingalpha.com/symbol/QXAT`"])
def test_plain_body_ticker_and_untrusted_links_never_establish_update(period_articles, body):
    conn, projection = period_articles
    article(conn, "9000", None, "2054-10-01", title="Company valuation update", body=body)
    conn.commit()
    assert not [d for d in plan_period_article_links(conn, projection) if d.article_id == "9000"]


def test_sa_body_symbol_and_rationale_do_not_invent_portfolio_action(period_articles):
    conn, projection = period_articles
    article(conn, "9000", None, "2054-10-01", title="Company thesis", body=RATIONALE+" Read [QXAT](https://seekingalpha.com/symbol/QXAT).")
    conn.commit()
    decisions = [d for d in plan_period_article_links(conn, projection) if d.article_id == "9000"]
    assert decisions and all(d.outcome == "accepted" and d.role is None and d.update_subtype is None for d in decisions)
    assert len(decisions) == 1  # One period-level analysis, not one copy per tranche.
    assert all("body_symbol_link" in d.evidence_codes for d in decisions)


@pytest.mark.parametrize("body,kind,expected", [
    ("We sell half of the position today.", "analysis", None),
    ("We sell half of the position following higher valuation and earnings.", "analysis", None),
    ("# Valuation and revenue\n\nWe sell half of the position.", "analysis", None),
    ("We sell half.\n\nAnalyst's Disclosure: valuation revenue earnings outlook", "analysis", None),
    ("Revaluation and marginless guidancework.", "analysis", None),
    (RATIONALE, "webinar", False), (RATIONALE, "recap", False), (RATIONALE, "transcript", False),
])
def test_notice_headings_disclosure_and_recap_cannot_replace_focus(period_articles, body, kind, expected):
    conn, projection = period_articles
    article(conn, "9000", "QXAT", "2054-10-01", body=body, article_type=kind)
    link(conn, 70, "9000", "update", "2054-10-01")
    conn.commit()
    decisions = plan_period_article_links(conn, projection)
    latest = next(d for d in decisions if d.article_id == "9000")
    assert latest.substantive is expected
    assert select_focus_slots(decisions, period_id=latest.period_id)["latest_analysis"] == "9500138"
    assert select_focus(decisions, period_id=latest.period_id) is None


def test_focus_ties_and_unresolved_newest_are_visible_without_hiding_old_discussion(period_articles):
    conn, projection = period_articles
    for aid, day, body in [("9001", "2054-10-01", RATIONALE), ("9002", "2054-10-01", RATIONALE), ("9003", "2054-10-02", None)]:
        article(conn, aid, "QXAT", day, body=body)
        link(conn, 70, aid, "update", day)
    conn.commit()
    decisions = plan_period_article_links(conn, projection)
    pid = next(p["period_id"] for p in projection.periods.values() if p["security_key"] == "QXAT")
    assert select_focus_slots(decisions, period_id=pid)["latest_analysis"] == "9002"
    assert select_focus(decisions, period_id=pid) is None
    assert next(d for d in decisions if d.article_id == "9002").publication_precision == "date"
    assert {d.article_id for d in decisions if d.period_id == pid} >= {"9500138", "9500123", "9002", "9003"}
    gaps = focus_gaps(decisions, projection)
    assert any(r["period_id"] == pid and r["article_id"] == "9003" for r in gaps["newest_substantive_unknown_periods"])
    assert {r["period_id"] for r in gaps["focus_missing_periods"]} == {
        p["period_id"] for p in projection.periods.values() if p["state"] == "current"}


def test_manual_rejection_blocks_new_automatic_role(period_articles):
    conn, projection = period_articles
    article(conn, "9000", "QXAT", "2054-09-08", title="QXAT Sell", body=RATIONALE)
    conn.execute("INSERT INTO sa_pick_article_decisions(lineage_id,article_id,role,event_anchor_date,decision,reason_code,decided_at) VALUES (70,'9000','exit','2054-09-08','rejected','manual','2054-10-15')")
    conn.commit()
    decisions = [d for d in plan_period_article_links(conn, projection) if d.article_id == "9000" and d.lineage_id == 70]
    assert decisions and decisions[0].outcome == "conflict"
    assert "user_rejected" in decisions[0].evidence_codes
    apply(conn, projection)
    assert conn.execute("SELECT count(*) FROM sa_pick_article_links WHERE article_id='9000' AND lineage_id=70").fetchone()[0] == 0


def test_article_id_is_not_exit_evidence_and_uncertain_period_does_not_infer_exit(period_articles):
    conn, projection = period_articles
    conn.execute("UPDATE sa_articles SET published_date='2054-10-01',list_ticker='OTHER' WHERE article_id='9500130'")
    conn.commit()
    assert not any(d.outcome == "accepted" for d in plan_period_article_links(conn, projection) if d.article_id == "9500130")
    pending = replace(projection, uncertainties=[{"lineage_ids":[81], "security_key":"QXAQ", "state":"uncertain", "reason_code":"sa_holding_boundary_conflict"}])
    assert not any(d.outcome == "accepted" for d in plan_period_article_links(conn, pending) if d.article_id == "9500106")


def test_owner_requires_current_preview_and_rejects_forged_user_override(period_articles):
    conn, projection = period_articles
    decisions = plan_period_article_links(conn, projection)
    proof = article_evidence_sha256(conn, projection)
    conn.execute("UPDATE sa_articles SET body_markdown='changed' WHERE article_id='9500138'")
    conn.commit()
    before = list(conn.iterdump())
    conn.execute("BEGIN IMMEDIATE")
    with pytest.raises(ValueError, match="source_changed"):
        apply_period_article_links(conn, decisions, expected_evidence_sha256=proof)
    conn.rollback()
    assert list(conn.iterdump()) == before
    decisions = plan_period_article_links(conn, projection)
    proof = article_evidence_sha256(conn, projection)
    forged = tuple(replace(d, outcome="accepted") if d.link_id == 117 else d for d in decisions)
    conn.execute("BEGIN IMMEDIATE")
    with pytest.raises(ValueError, match="decision_changed"):
        apply_period_article_links(conn, forged, expected_evidence_sha256=proof)
    conn.rollback()
    assert list(conn.iterdump()) == before


def test_multiple_entry_candidates_do_not_replace_an_existing_user_choice(period_articles):
    conn, projection = period_articles
    for aid in ("9100", "9101"):
        article(conn, aid, "QXAT", "2051-01-01", title="Stock Buy: QXAT", body=RATIONALE)
    link(conn, 70, "9100", "entry", "2051-01-01", source="user")
    conn.commit()
    decisions = plan_period_article_links(conn, projection)
    other = next(d for d in decisions if d.article_id == "9101" and d.lineage_id == 70)
    assert other.outcome != "accepted"
    apply(conn, projection)
    assert conn.execute("SELECT article_id FROM sa_pick_article_links WHERE lineage_id=70 AND role='entry' AND revoked_at IS NULL").fetchone()[0] == "9100"


def test_multiple_unlinked_entry_candidates_stay_unresolved(period_articles):
    conn, projection = period_articles
    for aid in ("9100", "9101"):
        article(conn, aid, "QXAT", "2051-01-01", title="Stock Buy: QXAT", body=RATIONALE)
    conn.commit()
    entries = [d for d in plan_period_article_links(conn, projection) if d.role == "entry"]
    assert len(entries) == 2 and all(d.outcome == "candidate" for d in entries)
    apply(conn, projection)
    assert conn.execute("SELECT count(*) FROM sa_pick_article_links WHERE role='entry'").fetchone()[0] == 0


def test_multiple_tranches_do_not_receive_update_before_their_pick_date(period_articles):
    conn, projection = period_articles
    article(conn, "9100", "QXAT", "2051-03-01", body=RATIONALE)
    conn.commit()
    decisions = [d for d in plan_period_article_links(conn, projection) if d.article_id == "9100"]
    assert [d.lineage_id for d in decisions if "period_evidence_unresolved" not in d.evidence_codes] == [70]
    assert len(decisions) == 1 and decisions[0].outcome == "accepted" and decisions[0].role is None


def test_real_backend_reconcile_cannot_write_even_supported_full_exit(period_articles):
    from src.tools.backends.sa_capture_backend import SACaptureBackend
    conn, _ = period_articles
    path = conn.execute("PRAGMA database_list").fetchone()[2]
    backend = SACaptureBackend(sa_db=path, market_db=path+".unused")
    result = backend.reconcile_sa_articles(pick_keys=[("QXAV", "2052-01-01")], article_ids=["9500130"], enrichment_limit=0)
    assert result["auto_linked"] == 0
    row = conn.execute("SELECT role,event_anchor_date FROM sa_pick_article_links WHERE article_id='9500130' AND revoked_at IS NULL").fetchone()
    assert row is None


def test_reentry_does_not_reassign_old_period_article(tmp_path):
    from src import sa_capture_store
    from src.sa.holding_period_store import apply_period_transition
    from tests.sa_holding_period_fixtures import pick
    from tests.test_sa_holding_period_store import seed_lineages
    from tests.test_sa_holding_periods import transition
    rows = (pick(38, "QXAK", "2052-05-01", "closed", "2053-08-25", None),
            pick(39, "QXAK", "2054-02-17"))
    with sa_capture_store.connect(str(tmp_path / "reentry.db")) as conn:
        seed_lineages(conn, rows)
        initial = transition(rows)
        conn.execute("BEGIN IMMEDIATE")
        apply_period_transition(conn, initial, expected_revision=0)
        conn.commit()
        article(conn, "9100", "QXAK", "2053-07-01", body=RATIONALE)
        article(conn, "9101", "QXAK", "2054-03-01", body=RATIONALE)
        conn.commit()
        decisions = plan_period_article_links(conn, initial.projection)
        assert {(d.article_id, d.lineage_id) for d in decisions} == {("9100",38), ("9101",39)}
        assert len({d.period_id for d in decisions}) == 2
        assert all(d.outcome == "accepted" and d.role is None for d in decisions)


def test_focus_orders_aware_publication_times_as_instants(period_articles):
    conn, projection = period_articles
    for aid, stamp in [("9200", "2054-10-01T14:00:00+00:00"), ("9201", "2054-10-01T11:00:00-04:00")]:
        article(conn, aid, "QXAT", stamp)
        link(conn, 70, aid, "update", "2054-10-01")
    conn.commit()
    decisions = plan_period_article_links(conn, projection)
    pid = next(d.period_id for d in decisions if d.article_id == "9200")
    assert select_focus_slots(decisions, period_id=pid)["latest_analysis"] == "9201"


def test_link_owner_rolls_back_metadata_and_supersession_when_insert_fails(period_articles):
    conn, projection = period_articles
    before = list(conn.iterdump())
    decisions = plan_period_article_links(conn, projection)
    proof = article_evidence_sha256(conn, projection)
    def deny(op, name, *_):
        return sqlite3.SQLITE_DENY if op == sqlite3.SQLITE_INSERT and name == "sa_pick_article_links" else sqlite3.SQLITE_OK
    conn.set_authorizer(deny)
    conn.execute("BEGIN IMMEDIATE")
    with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
        apply_period_article_links(conn, decisions, expected_evidence_sha256=proof)
    conn.commit()
    conn.set_authorizer(lambda *_: sqlite3.SQLITE_OK)
    assert list(conn.iterdump()) == before
