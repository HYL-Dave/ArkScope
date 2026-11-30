"""Task15 authority, deterministic ownership and atomic refresh regressions."""

import importlib
from dataclasses import replace
from datetime import timedelta
import json
import sqlite3
from uuid import uuid4

import pytest

from src import sa_capture_store
from src.sa import holding_link_maintenance as maintenance
from src.sa import holding_period_articles as planner
from src.sa.article_associations import associations_by_article
from src.sa.article_body_capture import encode_capture
from src.sa.article_review_schema import bind_review_identity
from src.sa.article_review_store import read_link_authority
from src.sa.holding_period_reader import read_holding_period
from src.sa.holding_period_store import load_projection, scope_rows
from tests.sa_article_review_fixtures import create_review_case, deploy_v13
from tests.sa_holding_period_fixtures import pick
from tests.sa_period_article_fixtures import article, link
from tests.test_sa_article_relationship_owner import case, apply, journal, human, active
from tests.test_sa_article_review_schema import approval
from tests.test_sa_article_review_store import PROFILE, SOURCE, AT
from tests.test_sa_holding_period_preview import profile_for


def projection_api():
    assert importlib.util.find_spec("src.sa.article_relationship_projection"), "missing Task15 shared authority projection"
    return importlib.import_module("src.sa.article_relationship_projection")


def body(conn, *, aid="a000", ticker=None, day="2026-10-16", kind="analysis", text=None):
    text = text or "Customers renew recurring agreements under lengthy service contracts. " * 12
    if conn.execute("SELECT 1 FROM sa_articles WHERE article_id=?", (aid,)).fetchone():
        conn.execute("UPDATE sa_articles SET title='Quiet developments',body_markdown=?,list_ticker=?,"
                     "detail_ticker=NULL,published_date=?,article_type=? WHERE article_id=?", (text, ticker, day, kind, aid))
    else:
        article(conn, aid, ticker, day, title="Quiet developments", body=text, article_type=kind)
    capture = dict(schema_version=1, extractor_version=2, links=dict(observed=0, retained=0),
                   images=dict(observed=0, retained=0), unsupported_embeds=0)
    conn.execute("UPDATE sa_articles SET body_capture_json=? WHERE article_id=?", (encode_capture(text, capture), aid))
    conn.commit()


def deterministic_apply(conn):
    projection = load_projection(conn)
    decisions = planner.plan_period_article_links(conn, projection)
    fence = planner.article_evidence_sha256(conn, projection)
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        return planner.apply_period_article_links(conn, decisions, expected_evidence_sha256=fence)


def read(case):
    return read_holding_period(case[1].db_path if hasattr(case[1], "db_path") else
        case[0].execute("PRAGMA database_list").fetchone()[2], case[2].period_id, view="articles")


def test_model_substantive_classification_survives_keyword_gate(case):
    conn, _, target = case
    body(conn)
    receipt = apply(case, **journal(case))
    lid = receipt.stock_link_ids[0].link_id
    decisions = planner.plan_period_article_links(conn, load_projection(conn))
    chosen = next(d for d in decisions if d.link_id == lid)
    assert (chosen.role, chosen.update_subtype, chosen.substantive, chosen.link_source, chosen.outcome) == (
        "entry", None, True, "llm", "accepted")
    assert read(case)["period"]["focus_article_id"] == "a000"
    assert associations_by_article(conn, ["a000"])["a000"][0]["link_source"] == "llm"
    projected = projection_api().relationship_projection(conn, projection=load_projection(conn))
    assert set(projected) >= {"stock_links", "background_relations", "suppressions", "focus_overrides"}
    assert projected["stock_links"][lid]["model_owned"] is True


@pytest.mark.parametrize("path", ["same-role", "role-change", "incremental", "activation", "preview-apply"])
def test_legacy_auto_paths_cannot_rewrite_model_owned_links(case, path, tmp_path):
    conn, _, target = case
    # On the picked date a legacy classifier would change this model thesis to entry.
    body(conn, day="2026-10-15" if path == "role-change" else "2026-10-16")
    receipt = apply(case, **journal(case))
    lid = receipt.stock_link_ids[0].link_id
    before = dict(conn.execute("SELECT * FROM sa_pick_article_links WHERE link_id=?", (lid,)).fetchone())
    provenance = tuple(conn.execute("SELECT * FROM sa_article_link_provenance").fetchone())
    if path == "activation":
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            maintenance.activate_period_links(conn, at=AT.isoformat())
    elif path == "incremental":
        with conn:
            conn.execute("INSERT INTO sa_holding_link_maintenance(id,enabled_at) VALUES(1,?)", (AT.isoformat(),))
        assert maintenance.maintain_period_links(conn, at=AT.isoformat())["inserted"] == 0
    else:
        if path == "preview-apply":
            from src.sa.holding_period_preview import preview_holding_periods
            profile = tmp_path / "profile.db"
            profile_for(profile, scope_rows(conn, "current") + scope_rows(conn, "closed"))
            preview = preview_holding_periods(sa_db=conn.execute("PRAGMA database_list").fetchone()[2],
                profile_db=profile, observed_at=AT.isoformat())
            assert next(d for d in preview["link_proposals"] if d["link_id"] == lid)["link_source"] == "llm"
        assert deterministic_apply(conn)["corrected"] == 0
    assert dict(conn.execute("SELECT * FROM sa_pick_article_links WHERE link_id=?", (lid,)).fetchone()) == before
    assert tuple(conn.execute("SELECT * FROM sa_article_link_provenance").fetchone()) == provenance
    assert [r["link_id"] for r in active(conn)] == [lid]
    assert maintenance.read_link_maintenance(conn, target.period_id)["pending_review_count"] == 0


@pytest.mark.parametrize("changed", [False, True])
def test_contextual_negative_decision_prevents_stock_recreation(case, changed):
    conn, _, target = case
    body(conn, ticker="QXAT", day="2026-10-15", text="Revenue and valuation support the investment thesis. " * 12)
    assert any(d.outcome == "accepted" for d in planner.plan_period_article_links(conn, load_projection(conn)))
    apply(case, **journal(case, negative=True))
    apply(case, **journal(case, kind="background"))
    if changed:
        conn.execute("UPDATE sa_articles SET body_markdown=body_markdown||' New evidence.'")
        conn.commit()
    authority = projection_api().relationship_projection(conn, projection=load_projection(conn))
    assert not authority["stock_links"] and authority["suppressions"] and authority["background_relations"]
    assert not planner.plan_period_article_links(conn, load_projection(conn)), "negative authority is not a stock candidate"
    deterministic_apply(conn)
    assert not active(conn), "source change may reopen review, never automatically release suppression"
    assert maintenance.maintain_period_links(conn, at=AT.isoformat())["inserted"] == 0
    assert maintenance.read_link_maintenance(conn, target.period_id)["pending_review_count"] == 0
    assert read(case)["period"]["focus_article_id"] is None
    assert conn.execute("SELECT released_at FROM sa_article_review_suppressions").fetchone()[0] is None


def test_corrected_qxag_qxal_qxau_survive_unchanged_sync(tmp_path):
    from src.sa.article_review_assets import ReviewAssets
    from src.sa.article_review_store import ReviewStore
    from src.sa.article_review_evidence import ResearchTarget
    rows = tuple(pick(i, symbol, "2026-10-15", weight="25")
                 for i, symbol in ((70, "QXAG"), (71, "QXAL"), (72, "QXAU"), (80, "OTHER")))
    conn, projection = create_review_case(tmp_path / "corrected.db", holding_rows=rows)
    try:
        deploy_v13(conn)
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            bind_review_identity(conn, profile_id=PROFILE, source_store_id=SOURCE, approval=approval())
            conn.execute("DELETE FROM sa_articles")
        store = ReviewStore(tmp_path / "corrected.db", ReviewAssets(tmp_path / "assets" / PROFILE, PROFILE))
        targets = {}
        for lid, symbol, aid in ((70, "QXAG", "9500128"), (71, "QXAL", "9500106"), (72, "QXAU", "9500113")):
            body(conn, aid=aid, ticker=symbol, day="2026-10-15", text="Revenue and valuation support the investment thesis. " * 12)
            wrong = link(conn, lid, aid, "entry", "2026-10-15")
            legitimate = link(conn, 80, aid, "update", None, source="user")
            conn.commit()
            pid = next(pid for pid, p in projection.periods.items() if p["security_key"] == symbol)
            target = ResearchTarget(level="stock", target_key=symbol, identity_id=symbol, period_id=pid)
            local = (conn, store, target)
            apply(local, **journal(local, selected=(wrong,), negative=True, correction=True, article_id=aid))
            targets[pid] = (aid, legitimate)
        for _ in range(2):
            deterministic_apply(conn)
            assert maintenance.maintain_period_links(conn, at=AT.isoformat())["inserted"] == 0
        assert {r["link_id"] for r in active(conn)} == {x[1] for x in targets.values()}
        for pid in targets:
            assert read_holding_period(tmp_path / "corrected.db", pid)["period"]["focus_article_id"] is None
    finally:
        conn.close()


@pytest.mark.parametrize("enabled", [False, True])
def test_owner_refreshes_pending_before_receipt_without_enabling_maintenance(case, enabled):
    conn, _, target = case
    other = next(pid for pid in load_projection(conn).periods if pid != target.period_id)
    if enabled:
        pending = {target.period_id: dict(pending_review_count=1, pending_by_reason={"evidence_only": 1}, samples=[]),
                   other: dict(pending_review_count=7, pending_by_reason={"weak_evidence": 7}, samples=[])}
        with conn:
            conn.execute("INSERT INTO sa_holding_link_maintenance(id,enabled_at,pending_json) VALUES(1,?,?)",
                         (AT.isoformat(), json.dumps(pending)))
    statements = []
    conn.set_trace_callback(statements.append)
    apply(case, **journal(case))
    conn.set_trace_callback(None)
    state = conn.execute("SELECT * FROM sa_holding_link_maintenance").fetchone()
    if not enabled:
        assert state is None
    else:
        assert json.loads(state["pending_json"])[other] == pending[other]
        assert maintenance.read_link_maintenance(conn, target.period_id)["pending_review_count"] == 0
        refresh = next(i for i, s in enumerate(statements) if s.startswith("UPDATE sa_holding_link_maintenance"))
        receipt = next(i for i, s in enumerate(statements) if s.startswith("INSERT INTO sa_article_review_receipts"))
        assert refresh < receipt


@pytest.mark.parametrize("enabled", [False, True])
def test_identity_wide_rejection_refreshes_all_matching_periods_before_receipt(tmp_path, monkeypatch, enabled):
    from src.sa.article_review_evidence import ResearchTarget
    rows = (pick(69, "OLD", "2020-01-01", "closed", "2021-01-01", None, security="QXAT"),
            pick(70, "QXAT", "2026-10-15", weight="50"),
            pick(80, "OTHER", "2026-10-15", weight="50"))
    conn, projection = create_review_case(tmp_path / "identity-wide.db", holding_rows=rows)
    try:
        deploy_v13(conn)
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            bind_review_identity(conn, profile_id=PROFILE, source_store_id=SOURCE, approval=approval())
        body(conn)
        target = ResearchTarget(level="stock", target_key="QXAT", identity_id="QXAT")
        affected = tuple(sorted(pid for pid, p in projection.periods.items() if p["security_key"] == "QXAT"))
        other = next(pid for pid, p in projection.periods.items() if p["security_key"] == "OTHER")
        assert len(affected) == 2
        pending = {pid: dict(pending_review_count=1, pending_by_reason={"weak_evidence":1}, samples=[])
                   for pid in affected}
        pending[other] = dict(pending_review_count=7, pending_by_reason={"weak_evidence":7}, samples=[])
        if enabled:
            with conn:
                conn.execute("INSERT INTO sa_holding_link_maintenance(id,enabled_at,pending_json) VALUES(1,?,?)",
                             (AT.isoformat(), json.dumps(pending)))
        parsed, plans, statements = [], [], []
        original_evidence, original_plan = planner._evidence, maintenance._plan
        def evidence(*args, **kwargs):
            parsed.append(conn.in_transaction)
            return original_evidence(*args, **kwargs)
        def plan(conn, **kwargs):
            plans.append(conn.in_transaction)
            return original_plan(conn, **kwargs)
        monkeypatch.setattr(planner, "_evidence", evidence)
        monkeypatch.setattr(maintenance, "_plan", plan)
        conn.set_trace_callback(statements.append)
        receipt = human((conn, None, target), "reject_relationship")
        conn.set_trace_callback(None)
        assert receipt.focus.refresh_period_ids == affected
        assert parsed == [False] and plans == ([True] if enabled else [])
        assert not planner.plan_period_article_links(conn, load_projection(conn))
        assert not active(conn)
        if enabled:
            state = conn.execute("SELECT * FROM sa_holding_link_maintenance").fetchone()
            assert state["enabled_at"] == AT.isoformat()
            assert json.loads(state["pending_json"]) == {other: pending[other]}
            assert all(maintenance.read_link_maintenance(conn, pid)["pending_review_count"] == 0 for pid in affected)
            refresh = next(i for i, s in enumerate(statements) if s.startswith("UPDATE sa_holding_link_maintenance"))
            saved = next(i for i, s in enumerate(statements) if s.startswith("INSERT INTO sa_article_review_receipts"))
            assert refresh < saved
        else:
            assert not conn.execute("SELECT 1 FROM sa_holding_link_maintenance").fetchone()
    finally:
        conn.close()


@pytest.mark.parametrize("change", ["body", "identity"])
def test_identity_wide_refresh_revalidates_source_and_target_inside_transaction(case, monkeypatch, change):
    from contextlib import contextmanager
    from src.sa import article_relationship_owner as owner
    from tests.test_sa_article_relationship_owner import rename_period
    conn, store, target = case
    body(conn)
    with conn:
        conn.execute("INSERT INTO sa_holding_link_maintenance(id,enabled_at) VALUES(1,?)", (AT.isoformat(),))
    before = dict(conn.execute("SELECT * FROM sa_holding_link_maintenance").fetchone())
    original = owner._write
    @contextmanager
    def race(conn):
        assert not conn.in_transaction
        if change == "identity":
            rename_period(case)
        else:
            conn.execute("UPDATE sa_articles SET body_markdown=body_markdown||' Changed source.'")
            conn.commit()
        with original(conn):
            yield
    monkeypatch.setattr(owner, "_write", race)
    with pytest.raises(ValueError):
        human((conn, store, target.model_copy(update={"period_id": None})), "reject_relationship")
    assert dict(conn.execute("SELECT * FROM sa_holding_link_maintenance").fetchone()) == before
    for table in ("sa_article_review_suppressions", "sa_article_review_decisions", "sa_article_review_receipts"):
        assert not conn.execute(f"SELECT 1 FROM {table}").fetchone()
    assert not conn.in_transaction


def test_refresh_failure_rolls_back_relationship_and_receipt(case, monkeypatch):
    module = projection_api()
    conn = case[0]
    args = journal(case)
    def fail(conn, **kwargs):
        assert conn.in_transaction and active(conn)
        raise ValueError("fixture_refresh_failure")
    monkeypatch.setattr(module, "refresh_relationship_projections", fail)
    with pytest.raises(ValueError, match="fixture_refresh_failure"):
        apply(case, **args)
    assert not active(conn)
    assert not conn.execute("SELECT 1 FROM sa_article_review_receipts").fetchone()


@pytest.mark.parametrize("bound", [False, True])
@pytest.mark.parametrize("action", ["accept", "reject"])
def test_legacy_human_owner_refreshes_pending_inside_its_transaction(case, bound, action):
    from src.sa_article_reconciliation_store import accept_link, reject_candidate
    conn, _, target = case
    if not bound:
        conn.execute("DELETE FROM sa_article_review_identity")
    stale = {target.period_id: dict(pending_review_count=3, pending_by_reason={"weak_evidence":3}, samples=[])}
    conn.execute("INSERT INTO sa_holding_link_maintenance(id,enabled_at,pending_json) VALUES(1,?,?)", (AT.isoformat(), json.dumps(stale)))
    conn.commit()
    options = dict(link_source="user", evidence_codes=()) if action == "accept" else dict(reason_code="human_review")
    (accept_link if action == "accept" else reject_candidate)(conn, lineage_id=70,
        role="entry", event_anchor_date="2026-10-15", article_id="a000", **options)
    pending = maintenance.read_link_maintenance(conn, target.period_id)
    assert pending["pending_review_count"] == (0 if action == "accept" else 1)
    assert pending["pending_by_reason"] == ({} if action == "accept" else {"user_rejected":1})


def test_model_acceptance_through_legacy_adapter_refreshes_only_once(case, monkeypatch):
    from src.sa_article_reconciliation_store import accept_link
    conn, _, target = case
    apply(case, **journal(case, event=True))
    with conn:
        conn.execute("INSERT INTO sa_holding_link_maintenance(id,enabled_at) VALUES(1,?)", (AT.isoformat(),))
    original = maintenance._plan
    calls = []
    def plan(conn, **kwargs):
        assert conn.in_transaction
        calls.append(True)
        return original(conn, **kwargs)
    monkeypatch.setattr(maintenance, "_plan", plan)
    accept_link(conn, lineage_id=70, role="entry", event_anchor_date="2026-10-15",
                article_id="a000", link_source="user", evidence_codes=())
    assert len(calls) == 1
    assert read_link_authority(conn, link_id=active(conn)[0]["link_id"]).human_protected


@pytest.mark.parametrize("bound", [False, True])
def test_legacy_schema_capability_is_explicit_read_only_and_unbound_is_not_bound(tmp_path, bound):
    conn, projection = create_review_case(tmp_path / "legacy.db")
    try:
        if bound:
            deploy_v13(conn)
        before = list(conn.iterdump())
        decisions = planner.plan_period_article_links(conn, projection)
        authority = projection_api().relationship_projection(conn, projection=projection)
        assert not authority["background_relations"] and not authority["suppressions"]
        assert list(conn.iterdump()) == before
        if bound:  # Fresh v13 supports legacy maintenance, but never binds implicitly.
            deterministic_apply(conn)
            assert not conn.execute("SELECT 1 FROM sa_article_review_identity").fetchone()
        else:
            fence = planner.article_evidence_sha256(conn, projection)
            with pytest.raises(ValueError, match="review_installed_v13_required"):
                with conn:
                    conn.execute("BEGIN IMMEDIATE")
                    planner.apply_period_article_links(conn, decisions, expected_evidence_sha256=fence)
            assert list(conn.iterdump()) == before
    finally:
        conn.close()


@pytest.mark.parametrize("corruption", ["identity", "period", "provenance", "unbound-state", "partial"])
def test_invalid_authority_never_falls_back_to_auto(case, corruption):
    conn, _, target = case
    apply(case, **journal(case))
    if corruption == "identity":
        conn.execute("UPDATE sa_article_review_identity SET target_instance_id='drift'")
    elif corruption == "period":
        conn.execute("UPDATE sa_holding_periods SET security_key='RENAMED' WHERE period_id=?", (target.period_id,))
    elif corruption == "provenance":
        conn.execute("UPDATE sa_article_review_decisions SET output_sha256=?", ("f" * 64,))
    elif corruption == "partial":
        conn.execute("DROP INDEX idx_sa_article_background_active")
    else:
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("DELETE FROM sa_article_review_identity")
    conn.commit()
    with pytest.raises(ValueError):
        planner.plan_period_article_links(conn, load_projection(conn))
    assert read(case)["status"] == "unavailable"


@pytest.mark.parametrize("path", ["evidence-update", "blocked-revoke", "occupied-insert", "incremental-insert"])
def test_sql_exclusions_protect_model_even_if_legacy_classification_is_faulted(case, monkeypatch, path):
    conn = case[0]
    body(conn)
    receipt = apply(case, **journal(case))
    lid = receipt.stock_link_ids[0].link_id
    before = [dict(r) for r in conn.execute("SELECT * FROM sa_pick_article_links")]
    decision = next(d for d in planner.plan_period_article_links(conn, load_projection(conn)) if d.link_id == lid)
    faulted = replace(decision, link_source="auto", evidence_codes=("legacy_evidence_rewrite",))
    if path == "blocked-revoke":
        faulted = replace(faulted, role="entry", event_anchor_date="2026-10-15")
    elif path in {"occupied-insert", "incremental-insert"}:
        faulted = replace(faulted, link_id=None, existing_role=None)
    if path == "incremental-insert":
        with conn:
            conn.execute("INSERT INTO sa_holding_link_maintenance(id,enabled_at) VALUES(1,?)", (AT.isoformat(),))
        monkeypatch.setattr(maintenance, "_classify", lambda *args: ([faulted], {}))
        assert maintenance.maintain_period_links(conn, at=AT.isoformat()) == {"status":"ok", "inserted":0}
    else:
        # A fault at the prepared-classification boundary must still hit the real
        # UPDATE/INSERT SQL guards, not reclassify or duplicate an owned DB-auto.
        monkeypatch.setattr(planner, "plan_period_article_links", lambda *args, **kwargs: (faulted,))
        result = deterministic_apply(conn)
        assert result["applied"] == result["corrected"] == 0
    assert [dict(r) for r in conn.execute("SELECT * FROM sa_pick_article_links")] == before
    assert read_link_authority(conn, link_id=lid).model_owned


@pytest.mark.parametrize("path,shadow", [
    (path, shadow) for path in ("evidence-update", "blocked-revoke", "occupied-insert", "incremental-insert")
    for shadow in ("cte-sidecar", "temp-sidecar")
] + [(path, "cte-occupied-links") for path in ("occupied-insert", "incremental-insert")])
def test_legacy_sql_guards_read_main_ownership_under_sqlite_shadowing(case, monkeypatch, path, shadow):
    from types import SimpleNamespace
    conn = case[0]
    body(conn)
    receipt = apply(case, **journal(case))
    lid = receipt.stock_link_ids[0].link_id
    before = [dict(r) for r in conn.execute("SELECT * FROM main.sa_pick_article_links")]
    provenance = [dict(r) for r in conn.execute("SELECT * FROM main.sa_article_link_provenance")]
    decision = next(d for d in planner.plan_period_article_links(conn, load_projection(conn)) if d.link_id == lid)
    faulted = replace(decision, link_source="auto", evidence_codes=("legacy_evidence_rewrite",))
    if path == "blocked-revoke":
        faulted = replace(faulted, role="entry", event_anchor_date="2026-10-15")
    elif path in {"occupied-insert", "incremental-insert"}:
        faulted = replace(faulted, link_id=None, existing_role=None)
    writes = []

    class ShadowedWrites:
        """Inject SQL name shadowing only at the real writer's DML boundary."""
        def __getattr__(self, name):
            return getattr(conn, name)

        def __enter__(self):
            conn.__enter__()
            return self

        def __exit__(self, *args):
            return conn.__exit__(*args)

        def execute(self, sql, parameters=()):
            update = sql.startswith("UPDATE sa_pick_article_links SET")
            insert = sql.startswith("WITH candidate(")
            slot_check = sql.startswith("SELECT k.link_id,k.link_source FROM main.sa_pick_article_links k ")
            if not (update or insert or slot_check):
                return conn.execute(sql, parameters)
            writes.append(sql)
            if shadow == "temp-sidecar":
                conn.execute("CREATE TEMP TABLE sa_article_link_provenance(link_id INTEGER)")
                try:
                    cursor = conn.execute(sql, parameters)
                    if slot_check:
                        values = cursor.fetchall()
                        return SimpleNamespace(fetchall=lambda: values)
                    return cursor
                finally:
                    conn.execute("DROP TABLE temp.sa_article_link_provenance")
            if shadow == "cte-sidecar":
                cte = "sa_article_link_provenance AS (SELECT NULL AS link_id WHERE 0)"
            else:
                cte = ("sa_pick_article_links AS (SELECT NULL AS link_id,NULL AS lineage_id,NULL AS role,"
                       "NULL AS event_anchor_date,NULL AS article_id,NULL AS revoked_at WHERE 0)")
            statement = "WITH " + cte + ("," + sql[5:] if insert else " " + sql)
            cursor = conn.execute(statement, parameters)
            # sqlite3 reports -1 for WITH UPDATE; preserve the original UPDATE
            # cursor contract so the test isolates name resolution, not rowcount.
            return SimpleNamespace(rowcount=conn.execute("SELECT changes()").fetchone()[0]) if update else cursor

    writer = ShadowedWrites()
    if path == "incremental-insert":
        with conn:
            conn.execute("INSERT INTO sa_holding_link_maintenance(id,enabled_at) VALUES(1,?)", (AT.isoformat(),))
        monkeypatch.setattr(maintenance, "_classify", lambda *args: ([faulted], {}))
        result = maintenance.maintain_period_links(writer, at=AT.isoformat())
        assert result == {"status":"ok", "inserted":0}
    else:
        monkeypatch.setattr(planner, "plan_period_article_links", lambda *args, **kwargs: (faulted,))
        result = deterministic_apply(writer)
        assert result["applied"] == result["corrected"] == 0
    assert len(writes) == 1
    assert [dict(r) for r in conn.execute("SELECT * FROM main.sa_pick_article_links")] == before
    assert [dict(r) for r in conn.execute("SELECT * FROM main.sa_article_link_provenance")] == provenance
    assert read_link_authority(conn, link_id=lid).model_owned


def test_owner_heartbeat_is_not_a_deterministic_authority_change(case):
    conn = case[0]
    apply(case, **journal(case))
    projection = load_projection(conn)
    before = planner.article_evidence_sha256(conn, projection)
    with conn:
        conn.execute("UPDATE sa_article_review_batches SET completed_at='2026-10-20T12:00:00+00:00'")
        conn.execute("UPDATE sa_article_review_units SET outcome_json='{}'")
    assert planner.article_evidence_sha256(conn, projection) == before


def test_unproven_substantive_codes_do_not_bypass_the_legacy_focus_gate(case):
    conn, _, target = case
    body(conn)
    lid = link(conn, 70, "a000", "update", None)
    conn.execute("UPDATE sa_pick_article_links SET evidence_codes='[\"llm_validated\",\"substantive_true\"]' WHERE link_id=?", (lid,))
    conn.commit()
    d = next(d for d in planner.plan_period_article_links(conn, load_projection(conn)) if d.link_id == lid)
    assert d.link_source == "auto" and d.substantive is None
    assert read(case)["period"]["focus_article_id"] is None


def test_v12_public_associations_and_recovery_keep_legacy_stock_rows(tmp_path):
    from src.sa.article_body_recovery import _read_inventory
    from src.sa.article_associations import ASSOCIATIONS_CTE
    conn, projection = create_review_case(tmp_path / "v12-read.db")
    try:
        lid = link(conn, 70, "a000", "entry", "2026-10-15", source="user")
        conn.commit()
        before = list(conn.iterdump())
        assert conn.execute(ASSOCIATIONS_CTE + "SELECT COUNT(*) FROM article_associations").fetchone()[0] == 1
        rows = associations_by_article(conn, ["a000"])["a000"]
        assert rows[0]["link_source"] == "user" and rows[0]["human_protected"]
        links = _read_inventory(tmp_path / "v12-read.db")[3]
        assert len(links) == 1 and links[0]["link_id"] == lid and links[0]["link_source"] == "user"
        assert list(conn.iterdump()) == before
    finally:
        conn.close()


@pytest.mark.parametrize("version", [2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12])
@pytest.mark.parametrize("review_storage", ["absent", "empty", "partial", "bound"])
def test_historical_read_capability_requires_absent_review_storage(tmp_path, version, review_storage):
    from src.sa.article_body_recovery import _read_inventory
    path = tmp_path / "historical.db"
    conn, projection = create_review_case(path)
    try:
        if review_storage != "absent":
            deploy_v13(conn)
        if review_storage == "partial":
            conn.execute("DROP INDEX idx_sa_article_background_active")
        elif review_storage == "bound":
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                bind_review_identity(conn, profile_id=PROFILE, source_store_id=SOURCE, approval=approval())
        lid = link(conn, 70, "a000", "entry", "2026-10-15", source="user")
        conn.execute(f"PRAGMA user_version={version}")
        conn.commit()
        before = list(conn.iterdump())
        if review_storage != "absent":
            with pytest.raises(ValueError):
                projection_api().relationship_projection(conn, projection=projection)
        else:
            authority = projection_api().relationship_projection(conn, projection=projection)
            assert authority["stock_links"][lid]["effective_source"] == "user"
            assert associations_by_article(conn, ["a000"])["a000"][0]["link_source"] == "user"
            assert _read_inventory(path)[3][0]["link_source"] == "user"
            with pytest.raises(ValueError, match="review_installed_v13_required"):
                projection_api().require_legacy_write_schema(conn)
        assert list(conn.iterdump()) == before
    finally:
        conn.close()


@pytest.mark.parametrize("version", [0, 1, 15])
def test_unknown_read_versions_do_not_gain_legacy_authority(tmp_path, version):
    conn, projection = create_review_case(tmp_path / "unsupported.db")
    try:
        conn.execute(f"PRAGMA user_version={version}")
        conn.commit()
        with pytest.raises(ValueError, match="review_installed_v13_required"):
            projection_api().relationship_projection(conn, projection=projection)
    finally:
        conn.close()


@pytest.mark.parametrize("case", [14], indirect=True)
def test_each_plan_and_preview_capture_authority_and_parse_articles_once(case, monkeypatch, tmp_path, record_property):
    from time import perf_counter
    from src.sa import article_relationship_projection as shared
    from src.sa.holding_period_preview import preview_holding_periods
    from src.sa_article_reconciliation import ArticleAnalysis
    conn = case[0]
    body(conn)
    apply(case, **journal(case))
    for i in range(30):
        article(conn, str(9100+i), "QXAT", "2026-10-16")
    conn.commit()
    counts = {"authority":0, "articles":0}
    original_authority, original_analysis = shared._relationship_projection, ArticleAnalysis.__init__
    def capture(*args, **kwargs):
        counts["authority"] += 1
        return original_authority(*args, **kwargs)
    def parse(self, *args, **kwargs):
        counts["articles"] += 1
        original_analysis(self, *args, **kwargs)
    monkeypatch.setattr(shared, "_relationship_projection", capture)
    monkeypatch.setattr(planner, "_relationship_projection", capture)
    monkeypatch.setattr(ArticleAnalysis, "__init__", parse)
    start = perf_counter()
    planner.plan_period_article_links(conn, load_projection(conn))
    record_property("bound_plan_seconds", round(perf_counter()-start, 6))
    assert counts == {"authority":1, "articles":31}
    counts.update(authority=0, articles=0)
    profile = tmp_path / "performance-profile.db"
    profile_for(profile, scope_rows(conn, "current") + scope_rows(conn, "closed"))
    preview_holding_periods(sa_db=conn.execute("PRAGMA database_list").fetchone()[2], profile_db=profile, observed_at=AT.isoformat())
    assert counts == {"authority":1, "articles":31}
    counts.update(authority=0, articles=0)
    with conn:
        conn.execute("INSERT INTO sa_holding_link_maintenance(id,enabled_at) VALUES(1,?)", (AT.isoformat(),))
    start = perf_counter()
    human(case, "set_focus", article_id=None)
    record_property("owner_refresh_seconds", round(perf_counter()-start, 6))
    assert counts == {"authority":2, "articles":31}


@pytest.mark.parametrize("action", ["model", "human", "legacy"])
@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("case", [14], indirect=True)
def test_owner_refresh_prepares_lightweight_article_facts_outside_transaction(case, monkeypatch, action, enabled):
    from dataclasses import is_dataclass
    from src import sa_article_reconciliation as policy
    from src.sa_article_reconciliation_store import accept_link
    conn = case[0]
    body(conn)
    args = journal(case, event=True)
    if action != "model":
        apply(case, **args)
    for i in range(6):
        article(conn, str(9900+i), "QXAT", "2026-11-16")
    if enabled:
        conn.execute("INSERT INTO sa_holding_link_maintenance(id,enabled_at) VALUES(1,?)", (AT.isoformat(),))
    conn.commit()
    states = {"evidence":[], "analysis":[], "markdown":[]}
    def count(name, original):
        def measured(*args, **kwargs):
            states[name].append(conn.in_transaction)
            return original(*args, **kwargs)
        return measured
    monkeypatch.setattr(planner, "_evidence", count("evidence", planner._evidence))
    monkeypatch.setattr(policy.ArticleAnalysis, "__init__", count("analysis", policy.ArticleAnalysis.__init__))
    monkeypatch.setattr(policy._ARTICLE_MARKDOWN, "parse", count("markdown", policy._ARTICLE_MARKDOWN.parse))
    prepared_values = []
    prepare = projection_api()._prepare_relationship_refresh
    def retain_prepared(conn):
        value = prepare(conn)
        prepared_values.append(value)
        return value
    monkeypatch.setattr(projection_api(), "_prepare_relationship_refresh", retain_prepared)
    plans = []
    original = maintenance._plan
    def plan(conn, **kwargs):
        assert conn.in_transaction
        plans.append(kwargs)
        return original(conn, **kwargs)
    monkeypatch.setattr(maintenance, "_plan", plan)
    if action == "model":
        apply(case, **args)
    elif action == "human":
        human(case, "set_focus", article_id=None)
    else:
        accept_link(conn, lineage_id=70, role="entry", event_anchor_date="2026-10-15",
                    article_id="a000", link_source="user", evidence_codes=())
    assert states == {name:[False]*7 for name in states}, "inventory parsing belongs outside the owner transaction"
    assert len(plans) == (1 if enabled else 0)
    assert len(prepared_values) == 1
    prepared = prepared_values[0]
    assert is_dataclass(prepared) and prepared.__dataclass_params__.frozen
    assert len(prepared.articles) == 7
    assert all(is_dataclass(a) and a.__dataclass_params__.frozen and not hasattr(a, "_tokens")
               and isinstance(a.symbol_links, frozenset) for a in prepared.articles)
    assert bool(conn.execute("SELECT 1 FROM sa_holding_link_maintenance").fetchone()) == enabled


@pytest.mark.parametrize("change", [
    "body", "title", "publication", "type", "list-ticker", "detail-ticker", "added", "removed", "comment-clock",
])
@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("case", [14], indirect=True)
def test_prepared_refresh_rejects_semantic_source_change_but_not_comment_clock(case, monkeypatch, change, enabled):
    from contextlib import contextmanager
    from src.sa import article_relationship_owner as owner
    conn, _, target = case
    body(conn)
    apply(case, **journal(case))
    article(conn, "9900", "QXAT", "2026-10-16")
    if enabled:
        conn.execute("INSERT INTO sa_holding_link_maintenance(id,enabled_at) VALUES(1,?)", (AT.isoformat(),))
    conn.commit()
    tables = ("sa_pick_article_links", "sa_article_review_decisions", "sa_article_review_receipts",
              "sa_article_focus_overrides", "sa_holding_link_maintenance")
    before = {table:[dict(r) for r in conn.execute(f"SELECT * FROM {table}")] for table in tables}
    original = owner._write
    @contextmanager
    def race(conn):
        assert not conn.in_transaction
        if change == "added":
            article(conn, "9901", "QXAT", "2026-10-17")
        elif change == "removed":
            conn.execute("DELETE FROM sa_articles WHERE article_id='9900'")
        elif change == "comment-clock":
            conn.execute("UPDATE sa_articles SET comments_count=42,detail_fetched_at='later' WHERE article_id='9900'")
        else:
            column, value = {
                "body":("body_markdown", "Changed body. " * 100), "title":("title", "Changed title"),
                "publication":("published_date", "2026-10-17"), "type":("article_type", "recap"),
                "list-ticker":("list_ticker", "OTHER"), "detail-ticker":("detail_ticker", "OTHER"),
            }[change]
            conn.execute(f"UPDATE sa_articles SET {column}=? WHERE article_id='9900'", (value,))
        conn.commit()
        with original(conn):
            yield
    monkeypatch.setattr(owner, "_write", race)
    if change == "comment-clock":
        human(case, "set_focus", article_id=None)
        assert (maintenance.read_link_maintenance(conn, target.period_id)["last_maintained_at"] is not None) == enabled
    else:
        with pytest.raises(ValueError, match="relationship_refresh_sources_changed"):
            human(case, "set_focus", article_id=None)
        assert {table:[dict(r) for r in conn.execute(f"SELECT * FROM {table}")] for table in tables} == before


@pytest.mark.parametrize("negative", [False, True])
def test_old_dated_thesis_is_preserved_until_explicit_human_rejection(case, negative):
    conn = case[0]
    body(conn, ticker="QXAT", day="2026-10-20",
         text="Revenue and valuation support the investment thesis. " * 12)
    with pytest.raises(ValueError, match="relationship_analysis_schema_required"):
        deterministic_apply(conn)
    lid = link(conn, 70, "a000", "update", "2026-10-20")
    codes = ["period_article_rule_v1", "update_thesis_update", "accepted_period_link"]
    conn.execute("UPDATE sa_pick_article_links SET evidence_codes=? WHERE link_id=?", (json.dumps(codes), lid))
    conn.commit()
    old = active(conn)[0]
    assert (old["role"], old["event_anchor_date"]) == ("update", "2026-10-20")
    assert {"period_article_rule_v1", "update_thesis_update", "accepted_period_link"} <= set(json.loads(old["evidence_codes"]))
    args = journal(case, event=False)
    args["now"] = AT + timedelta(days=2)
    with pytest.raises(ValueError, match="relationship_analysis_schema_required"):
        apply(case, **args)
    assert active(conn) == [old]
    if negative:
        rejected = human(case, "reject_relationship", stock=(old["link_id"],))
        assert rejected.revoked_stock_link_ids == (old["link_id"],)
        assert not active(conn)
        assert rejected.before[0].data == old


@pytest.mark.parametrize("codes,anchor", [
    (["update_trim"], "2026-10-20"),
    (["period_article_rule_v1", "accepted_period_link", "update_trim", "update_thesis_update"], "2026-10-20"),
    (["update_thesis_update"], "2026-10-20"),
    (["period_article_rule_v1", "accepted_period_link", "update_thesis_update"], "2026-10-15"),
])
@pytest.mark.parametrize("negative", [False, True])
def test_dated_update_without_non_event_proof_is_not_thesis_reuse(case, codes, anchor, negative):
    conn = case[0]
    body(conn, ticker="QXAT", day="2026-10-20")
    old = link(conn, 70, "a000", "update", anchor)
    conn.execute("UPDATE sa_pick_article_links SET evidence_codes=? WHERE link_id=?", (json.dumps(codes), old))
    conn.commit()
    before = active(conn)[0]
    args = journal(case, negative=negative, event=False)
    args["now"] = AT + timedelta(days=2)
    if negative:
        before_db = list(conn.iterdump())
        with pytest.raises(ValueError, match="relationship_protected_or_evidence_exception"):
            apply(case, **args)
        assert list(conn.iterdump()) == before_db
        return
    with pytest.raises(ValueError, match="relationship_analysis_schema_required"):
        apply(case, **args)
    assert dict(conn.execute("SELECT * FROM sa_pick_article_links WHERE link_id=?", (old,)).fetchone()) == before


def _focus_projection(receipt, side, pid):
    rows = [row.data for row in getattr(receipt.focus, side)
            if row.table == "sa_holding_period_projection" and row.key == pid]
    assert len(rows) == 1, "receipt must retain the actual effective projection, not an override row"
    return rows[0]


@pytest.mark.parametrize("enabled", [False, True])
def test_receipt_captures_actual_focus_and_pending_before_after(case, enabled):
    conn, _, target = case
    body(conn, day="2026-10-16")
    if enabled:
        with conn:
            pending = {target.period_id: dict(pending_review_count=2, pending_by_reason={"weak_evidence": 2}, samples=[])}
            conn.execute("INSERT INTO sa_holding_link_maintenance(id,enabled_at,last_maintained_at,pending_json) VALUES(1,?,?,?)",
                         (AT.isoformat(), AT.isoformat(), json.dumps(pending)))
    before = read(case)["period"]["focus_article_id"]
    args = journal(case)
    args["now"] = AT + timedelta(days=2)
    receipt = apply(case, **args)
    after = read(case)["period"]["focus_article_id"]
    assert before is None and after == "a000"
    prior = _focus_projection(receipt, "before", target.period_id)
    current = _focus_projection(receipt, "after", target.period_id)
    assert prior["focus_article_id"] == before and current["focus_article_id"] == after
    assert prior["pending_review_count"] == (2 if enabled else None)
    assert current["pending_review_count"] == (0 if enabled else None)
    assert bool(conn.execute("SELECT 1 FROM sa_holding_link_maintenance").fetchone()) == enabled
    persisted = json.loads(conn.execute("SELECT focus_json FROM sa_article_review_receipts WHERE receipt_id=?",
                                       (receipt.receipt_id,)).fetchone()[0])
    assert persisted == receipt.focus.model_dump(mode="json")
    retained = list(conn.iterdump())
    assert apply(case, **args) == receipt and list(conn.iterdump()) == retained


def test_focus_receipt_is_reader_state_not_unlinked_planner_candidates(case):
    conn, _, target = case
    body(conn, ticker="QXAT", day="2026-10-15",
         text="Revenue and valuation support the investment thesis. " * 12)
    assert any(d.outcome == "accepted" for d in planner.plan_period_article_links(conn, load_projection(conn)))
    assert read(case)["period"]["focus_article_id"] is None
    args = journal(case)
    args["now"] = AT + timedelta(days=2)
    receipt = apply(case, **args)
    assert _focus_projection(receipt, "before", target.period_id)["focus_article_id"] is None
    assert _focus_projection(receipt, "after", target.period_id)["focus_article_id"] == "a000"


@pytest.mark.parametrize("case", [14], indirect=True)
def test_focus_receipt_tracks_chosen_none_release_and_rejection(case):
    conn, _, target = case
    body(conn)
    initial = apply(case, **journal(case))
    lid, did = initial.stock_link_ids[0].link_id, initial.decision_ids[0]
    body(conn, aid="later", day="2026-10-17")
    later = apply(case, **journal(case, article_id="later", selected=(lid,), correction=True))
    assert read(case)["period"]["focus_article_id"] == "later"
    # A distinct analysis can be chosen without replacing the entry field.
    body(conn, aid="legacy-focus", day="2026-10-16", ticker="QXAT",
         text="Revenue and valuation support the investment thesis. " * 12)
    from src.sa.article_link_writer import insert_stock_link
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        historical = insert_stock_link(conn, lineage_id=70, article_id="legacy-focus", role=None,
            anchor=None, source="user", codes=[], at=AT.isoformat(), period_id=target.period_id, writer="human")
    chosen = human(case, "set_focus", stock=(historical,), article_id="legacy-focus", focus_slot="latest_analysis")
    cleared = human(case, "set_focus", article_id=None, focus_slot="latest_analysis")
    released = human(case, "clear_focus_override", article_id=None, focus_slot="latest_analysis")
    rejected = human(case, "reject_relationship", article_id="later",
                     stock=(later.stock_link_ids[0].link_id,), decision_ids=later.decision_ids)
    for receipt, old, new in ((chosen, "later", "legacy-focus"), (cleared, "legacy-focus", None),
                              (released, None, "later"), (rejected, "later", "legacy-focus")):
        assert _focus_projection(receipt, "before", target.period_id)["focus_articles"]["latest_analysis"] == old
        assert _focus_projection(receipt, "after", target.period_id)["focus_articles"]["latest_analysis"] == new
    assert any(row.table == "sa_article_focus_overrides" for row in chosen.focus.after)
    assert read(case)["period"]["focus_article_id"] is None
    assert read(case)["period"]["focus_articles"]["latest_analysis"] == "legacy-focus"


def test_background_receipt_has_no_projection_delta_or_preparation(case, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("background-only write cannot prepare focus or pending work")
    monkeypatch.setattr(projection_api(), "_prepare_relationship_refresh", forbidden)
    receipt = apply(case, **journal(case, kind="background"))
    assert not receipt.focus.before and not receipt.focus.after and not receipt.focus.refresh_period_ids
