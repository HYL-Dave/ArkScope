"""Synthetic v14 conversion, shared writes and independent focus slots."""

import json
import sqlite3
from types import SimpleNamespace

import pytest

from src import sa_capture_store
from src.sa.article_link_conversion import plan_link_conversion
from src.sa.article_link_schema import apply_link_conversion, validate_link_schema
from src.sa.article_link_writer import insert_stock_link
from src.sa.article_review_schema import validate_review_schema
from src.sa.holding_period_articles import select_focus_slots
from tests.test_sa_article_link_conversion import census, snapshot
from tests.test_sa_article_relationship_owner import case, multilineage_case, journal, apply
from tests.test_sa_article_review_store import AT as CLOCK


AT = "2026-11-11T00:00:00+00:00"


def upgrade(conn):
    plan = json.loads(json.dumps(plan_link_conversion(conn)))
    return apply_link_conversion(conn, plan, approved_plan_sha256=plan["plan_sha256"],
                                 migration_id="synthetic-focus-v14", at=AT)


def test_empty_creation_installs_exact_v14(tmp_path):
    conn = sa_capture_store.connect(tmp_path / "new.db")
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 14
        validate_review_schema(conn, installed=True)
        validate_link_schema(conn)
    finally:
        conn.close()


def test_atomic_conversion_preserves_census_and_before_images(census):
    conn, _, _ = census
    old = {r["link_id"]: dict(r) for r in conn.execute("SELECT * FROM sa_pick_article_links")}
    plan = json.loads(json.dumps(plan_link_conversion(conn)))
    kw = dict(approved_plan_sha256=plan["plan_sha256"], migration_id="synthetic-v14", at=AT)
    assert apply_link_conversion(conn, plan, **kw)["status"] == "converted"
    validate_review_schema(conn, installed=True)
    assert not conn.execute("PRAGMA foreign_key_check").fetchall()
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    rows = [dict(r) for r in conn.execute("SELECT * FROM sa_pick_article_links")]
    assert len(rows) == 227
    assert sum(r["role"] is None for r in rows) == 55
    assert sum("update_addition" in json.loads(r["evidence_codes"]) for r in rows) == 9
    assert sum(r["link_source"] == "user" for r in rows) == 3
    assert sum(r["role"] == "entry" for r in rows) == 90
    assert sum(r["revoked_at"] is not None for r in rows) == 10
    assert sum(r["supersedes_link_id"] is not None for r in rows) == 10
    for row in rows:
        for field in ("link_id", "lineage_id", "article_id", "link_source", "linked_at", "revoked_at", "supersedes_link_id"):
            assert row[field] == old[row["link_id"]][field]
        before = conn.execute("SELECT before_json FROM sa_link_conversion_rows WHERE link_id=?", (row["link_id"],)).fetchone()[0]
        assert json.loads(before) == old[row["link_id"]]
    before = snapshot(conn)
    assert apply_link_conversion(conn, plan, **kw)["status"] == "reused"
    assert snapshot(conn) == before


def test_focus_title_is_complete_without_an_excerpt_marker(case):
    from src.sa.article_review_reader import _collections
    conn, _, target = case
    title = "Synthetic retained analysis with a complete title " * 9 + "TITLE-END"
    conn.execute("UPDATE sa_articles SET title=? WHERE article_id='a000'", (title,))
    conn.commit()
    upgrade(conn)
    apply(case, **journal(case, event=False))
    _, inventory = _collections(conn, target)
    row = inventory["focus_periods"][0]["articles"]["latest_analysis"]
    assert row["title"] == title and row["title"].endswith("TITLE-END")
    assert "title_excerpted" not in row


@pytest.mark.parametrize("failure", ["approval", "drift", "ledger"])
def test_conversion_failures_rollback_every_row(census, failure):
    conn, _, _ = census
    plan = plan_link_conversion(conn)
    digest = plan["plan_sha256"]
    if failure == "approval":
        digest = "0" * 64
    if failure == "drift":
        conn.execute("UPDATE sa_pick_article_links SET linked_at='changed' WHERE link_id=1")
        conn.commit()
    before = snapshot(conn)[0]
    if failure == "ledger":
        conn.set_authorizer(lambda op, name, *args: sqlite3.SQLITE_DENY
            if op == sqlite3.SQLITE_INSERT and name == "sa_link_conversion_rows" else sqlite3.SQLITE_OK)
    try:
        with pytest.raises((ValueError, sqlite3.DatabaseError)):
            apply_link_conversion(conn, plan, approved_plan_sha256=digest, migration_id="synthetic", at=AT)
    finally:
        conn.set_authorizer(lambda *args: sqlite3.SQLITE_OK)
    assert snapshot(conn)[0] == before
    assert not conn.in_transaction and conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_cross_row_conversion_collision_is_a_preflight_blocker(census):
    conn, _, _ = census
    conn.execute("UPDATE sa_pick_article_links SET article_id=(SELECT article_id FROM sa_pick_article_links WHERE link_id=1), "
                 "event_anchor_date='2026-10-13' WHERE link_id=2")
    conn.commit()
    plan = plan_link_conversion(conn)
    assert not plan["ready_for_conversion"]
    assert [b["link_id"] for b in plan["blockers"] if b["reason"] == "target_unique_slot_conflict"] == [1, 2]
    with pytest.raises(ValueError, match="link_conversion_blocked"):
        apply_link_conversion(conn, plan, approved_plan_sha256=plan["plan_sha256"], migration_id="collision", at=AT)


def test_three_slots_do_not_promote_an_addition_over_entry():
    def row(aid, role, day, subtype=None):
        return SimpleNamespace(period_id="p", outcome="accepted", substantive=True, article_id=aid,
                               role=role, update_subtype=subtype, publication_value=day, publication_precision="date")
    rows = [row("original", "entry", "2026-01-01"), row("addition", "update", "2026-02-01", "addition"),
            row("analysis", None, "2026-03-01"), row("exit", "exit", "2026-04-01")]
    assert select_focus_slots(rows, period_id="p", closed=True) == {
        "entry_main":"original", "latest_analysis":"exit", "exit_main":"exit"}
    assert select_focus_slots(rows[:-1], period_id="p") == {
        "entry_main":"original", "latest_analysis":"analysis", "exit_main":None}
    assert select_focus_slots(rows[1:3], period_id="p")["entry_main"] is None
    assert select_focus_slots(rows, period_id="unrelated", closed=True) == {
        "entry_main":None, "latest_analysis":None, "exit_main":None}


def test_real_review_owner_persists_no_action_analysis(case):
    conn, _, target = case
    upgrade(conn)
    def analysis(raw):
        raw["relations"][0].update(role=None, subtype=None, event_id=None, role_claim_ids=[])
    args = journal(case, event=False, mutate_result=analysis)
    assert args["decision"].relations[0].eligibility.action == "stock_link"
    receipt = apply(case, **args)
    assert receipt.status == "applied"
    row = conn.execute("SELECT * FROM sa_pick_article_links").fetchone()
    assert row["role"] is None and row["event_anchor_date"] is None
    assert row["period_id"] == target.period_id and row["relationship_kind"] == "analysis"
    from src.sa.holding_period_reader import _collections
    from src.sa.holding_period_store import load_projection
    summary, _ = _collections(conn, load_projection(conn), target.period_id)
    assert summary["focus_article_id"] is None
    assert summary["focus_articles"] == {"entry_main":None, "latest_analysis":"a000", "exit_main":None}


def test_shared_writer_requires_explicit_period_for_analysis(case):
    conn, _, target = case
    upgrade(conn)
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        kwargs = dict(lineage_id=70, article_id="a000", role=None, anchor=None, source="auto",
                      codes=["substantive_true"], at=AT, writer="rules")
        with pytest.raises(ValueError, match="relationship_period_binding_mismatch"):
            insert_stock_link(conn, **kwargs, period_id="different-period")
        lid = insert_stock_link(conn, **kwargs, period_id=target.period_id)
        assert lid is not None
        assert insert_stock_link(conn, **kwargs, period_id=target.period_id) is None
        assert conn.execute("SELECT COUNT(*) FROM sa_pick_article_links").fetchone()[0] == 1


@pytest.mark.parametrize("lineage", [70, 71])
def test_period_analysis_reuses_exact_existing_member(multilineage_case, lineage):
    conn, _, target = multilineage_case
    upgrade(conn)
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        lid = insert_stock_link(conn, lineage_id=lineage, article_id="a000", role=None, anchor=None,
            source="auto", codes=["substantive_true"], at=AT, period_id=target.period_id, writer="rules")
    before = dict(conn.execute("SELECT * FROM sa_pick_article_links WHERE link_id=?", (lid,)).fetchone())
    receipt = apply(multilineage_case, **journal(multilineage_case, event=False))
    assert receipt.status == "reused" and receipt.stock_link_ids[0].link_id == lid
    assert dict(conn.execute("SELECT * FROM sa_pick_article_links WHERE link_id=?", (lid,)).fetchone()) == before
    assert conn.execute("SELECT COUNT(*) FROM sa_pick_article_links").fetchone()[0] == 1


@pytest.mark.parametrize("lineage,retired", [(69, False), (80, False), (71, True)])
def test_period_analysis_never_reuses_other_period_or_retired(multilineage_case, lineage, retired):
    conn, _, target = multilineage_case
    upgrade(conn)
    pid = conn.execute("SELECT period_id FROM sa_holding_period_members WHERE lineage_id=?", (lineage,)).fetchone()[0]
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        old = insert_stock_link(conn, lineage_id=lineage, article_id="a000", role=None, anchor=None,
            source="auto", codes=["substantive_true"], at=AT, period_id=pid, writer="rules")
        if retired:
            conn.execute("UPDATE sa_pick_article_links SET revoked_at=? WHERE link_id=?", (AT, old))
    before = dict(conn.execute("SELECT * FROM sa_pick_article_links WHERE link_id=?", (old,)).fetchone())
    receipt = apply(multilineage_case, **journal(multilineage_case, event=False))
    assert receipt.status == "applied" and receipt.stock_link_ids[0].link_id != old
    assert dict(conn.execute("SELECT * FROM sa_pick_article_links WHERE link_id=?", (old,)).fetchone()) == before
    new = conn.execute("SELECT * FROM sa_pick_article_links WHERE link_id=?", (receipt.stock_link_ids[0].link_id,)).fetchone()
    assert (new["lineage_id"], new["period_id"], new["role"]) == (70, target.period_id, None)


def test_analysis_focus_change_is_in_receipt_projection_delta(case):
    upgrade(case[0])
    receipt = apply(case, **journal(case, event=False))
    rows = [r.data for r in receipt.focus.after if r.table == "sa_holding_period_projection"]
    assert rows and rows[0]["focus_article_id"] is None
    assert rows[0]["focus_articles"]["latest_analysis"] == "a000"


def test_conversion_reports_action_anchor_before_any_write(census):
    conn, _, _ = census
    link_id = conn.execute("SELECT link_id FROM sa_pick_article_links WHERE role='update' "
                           "AND EXISTS (SELECT 1 FROM json_each(evidence_codes) WHERE value='update_trim') "
                           "AND link_source='auto' ORDER BY link_id LIMIT 1").fetchone()[0]
    conn.execute("UPDATE sa_pick_article_links SET event_anchor_date=NULL WHERE link_id=?", (link_id,))
    conn.commit()
    plan = plan_link_conversion(conn)
    assert not plan["ready_for_conversion"]
    assert dict(link_id=link_id, reason="action_anchor_missing") in plan["blockers"]


def human_command(case, kind, *, slot=None, aid="a000", links=(), request_id="human-slot"):
    from src.sa.article_relationship_owner import HumanAction, apply_human_relationship
    from src.sa.article_review_http_reads import read_human_before
    conn, store, target = case
    action = HumanAction.model_validate_json(json.dumps(dict(kind=kind, target=target.model_dump(mode="json"),
        article_id=aid, role=None, subtype=None, event_id=None, focus_slot=slot,
        selected_stock_link_ids=list(links), selected_background_relation_ids=[], selected_decision_ids=[],
        actor="operator", reason="Explicit synthetic confirmation")))
    prepared = read_human_before(store, action, resolve_action=True)
    return apply_human_relationship(conn, action=prepared["action"], expected_before=prepared["before"],
                                    request_id=request_id, now=CLOCK)


def test_independent_manual_slots_preserve_other_slots_and_history(case):
    conn, _, target = case
    upgrade(conn)
    receipt = apply(case, **journal(case))
    lid = receipt.stock_link_ids[0].link_id
    human_command(case, "set_focus", slot="entry_main", links=(lid,), request_id="entry")
    human_command(case, "set_focus", slot="latest_analysis", aid=None, request_id="latest-none")
    rows = [dict(r) for r in conn.execute("SELECT * FROM sa_article_focus_overrides ORDER BY slot")]
    assert len(rows) == 2 and rows[0]["article_id"] == "a000" and rows[1]["explicit_none"] == 1
    from src.sa.holding_period_reader import _collections
    from src.sa.holding_period_store import load_projection
    summary, _ = _collections(conn, load_projection(conn), target.period_id)
    assert summary["focus_articles"] == {"entry_main":"a000", "latest_analysis":None, "exit_main":None}
    cleared = human_command(case, "clear_focus_override", slot="latest_analysis", aid=None, request_id="clear")
    assert len([r for r in cleared.focus.before if r.table == "sa_article_focus_overrides"]) == 1
    assert conn.execute("SELECT released_at FROM sa_article_focus_overrides WHERE slot='entry_main'").fetchone()[0] is None
    summary, _ = _collections(conn, load_projection(conn), target.period_id)
    assert summary["focus_articles"]["latest_analysis"] == "a000"
    assert conn.execute("SELECT count(*) FROM sa_article_review_receipts").fetchone()[0] == 4


def test_missing_slot_and_analysis_as_entry_are_not_accepted(case):
    conn, _, _ = case
    upgrade(conn)
    def analysis(raw):
        raw["relations"][0].update(role=None, subtype=None, event_id=None, role_claim_ids=[])
    receipt = apply(case, **journal(case, event=False, mutate_result=analysis))
    lid = receipt.stock_link_ids[0].link_id
    with pytest.raises(ValueError, match="focus_slot_required"):
        human_command(case, "set_focus", links=(lid,))
    with pytest.raises(ValueError, match="selected_focus_required"):
        human_command(case, "set_focus", slot="entry_main", links=(lid,))
    human_command(case, "set_focus", slot="latest_analysis", links=(lid,))


def test_analysis_rejection_does_not_suppress_action_role(case):
    conn, _, target = case
    upgrade(conn)
    def analysis(raw):
        raw["relations"][0].update(role=None, subtype=None, event_id=None, role_claim_ids=[])
    receipt = apply(case, **journal(case, event=False, mutate_result=analysis))
    lid = receipt.stock_link_ids[0].link_id
    human_command(case, "reject_relationship", links=(lid,))
    from src.sa.article_relationship_projection import relationship_projection, stock_promotion_suppressed
    from src.sa.holding_period_store import load_projection
    projection = load_projection(conn)
    authority = relationship_projection(conn, projection=projection)
    args = dict(period=projection.periods[target.period_id], article_id="a000")
    assert stock_promotion_suppressed(authority, **args, role=None, subtype=None)
    assert not stock_promotion_suppressed(authority, **args, role="entry", subtype="entry")


def test_converted_analysis_and_content_review_are_in_retention_closure(case):
    from tests.sa_period_article_fixtures import link
    from src.sa.article_review_retention import article_review_reference_closure
    conn, _, target = case
    old = link(conn, 70, "a000", "update", "2026-10-15")
    conn.execute("UPDATE sa_pick_article_links SET evidence_codes='[\"update_thesis_update\"]' WHERE link_id=?", (old,))
    conn.commit()
    upgrade(conn)
    def analysis(raw):
        raw["relations"][0].update(role=None, subtype=None, event_id=None, role_claim_ids=[])
    receipt = apply(case, **journal(case, event=False, mutate_result=analysis))
    assert receipt.stock_link_ids[0].link_id == old
    records = article_review_reference_closure(conn, article_ids=("a000",))["records"]
    assert len(records["sa_link_conversions"]) == 1
    row, = records["sa_link_conversion_rows"]
    assert row["link_id"] == old and json.loads(row["before_json"])["role"] == "update"
    assert json.loads(row["after_json"])["role"] is None
    review, = records["sa_link_content_reviews"]
    assert review["link_id"] == old
    assert review["decision_id"] in {r["decision_id"] for r in records["sa_article_review_decisions"]}


def test_stale_analysis_can_only_be_retired_without_rewriting_evidence(case):
    conn, _, target = case
    upgrade(conn)
    conn.execute("BEGIN IMMEDIATE")
    lid = insert_stock_link(conn, lineage_id=70, article_id="a000", role=None, anchor=None,
        source="auto", codes=[], at=AT, period_id=target.period_id, writer="rules")
    conn.commit()
    conn.execute("DELETE FROM sa_holding_period_members WHERE lineage_id=70")
    conn.commit()
    for sql, args in (("UPDATE sa_pick_article_links SET revoked_at='' WHERE link_id=?", (lid,)),
                      ("UPDATE sa_pick_article_links SET revoked_at=?,evidence_codes='[\"changed\"]' WHERE link_id=?", (AT, lid))):
        with pytest.raises(sqlite3.IntegrityError, match="sa_link_contract_mismatch"):
            conn.execute(sql, args)
    conn.execute("UPDATE sa_pick_article_links SET revoked_at=? WHERE link_id=?", (AT, lid))
    conn.commit()
    assert conn.execute("SELECT revoked_at,evidence_codes FROM sa_pick_article_links WHERE link_id=?", (lid,)).fetchone()[:] == (AT, '[]')
