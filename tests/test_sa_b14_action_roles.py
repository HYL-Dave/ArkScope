"""Portfolio actions, not analytical changes, own event roles."""

import json

import pytest

from src.sa_article_reconciliation_store import list_events, _evaluation_for_article
from src.sa.article_review_evidence import EventKey
from tests.sa_period_article_fixtures import article, create_case
from tests.test_sa_article_review_dossiers import assets
from src.sa.holding_period_articles import plan_period_article_links, apply_period_article_links, article_evidence_sha256


@pytest.fixture
def portfolio(tmp_path):
    conn, projection = create_case(tmp_path / "portfolio.db")
    yield conn, projection
    conn.close()


def test_addition_event_uses_update_and_changes_only_new_event_identity(portfolio):
    conn, projection = portfolio
    before = list(conn.iterdump())
    events = list_events(conn)
    addition = next(e for e in events if e["lineage_id"] == 71 and e["event_anchor_date"] == "2052-01-01")
    assert addition["role"] == "update"
    assert addition["subtype"] == "addition"
    assert addition["reason_code"] == "holding_update_requires_preview"
    initial = next(e for e in events if e["lineage_id"] == 70 and e["event_anchor_date"] == "2051-01-01")
    assert (initial["role"], initial["subtype"]) == ("entry", "entry")
    trim = next(e for e in events if e["lineage_id"] == 70 and e["event_anchor_date"] == "2054-03-11")
    assert (trim["role"], trim["subtype"]) == ("update", "trim")
    full = next(e for e in events if e["lineage_id"] == 80 and e["event_anchor_date"] == "2054-06-30")
    assert (full["role"], full["subtype"]) == ("exit", "full_exit")
    pid = next(pid for pid, p in projection.periods.items() if p["security_key"] == "QXAT")
    old = EventKey(lineage_id=71, period_id=pid, role="entry", event_anchor_date="2052-01-01")
    new = old.model_copy(update={"role": "update"})
    assert old.event_id != new.event_id
    assert EventKey.model_validate(old.model_dump()).event_id == old.event_id
    assert list(conn.iterdump()) == before


@pytest.mark.parametrize("subtype", ["addition", "trim"])
def test_new_update_actions_validate_against_facts(assets, subtype):
    from tests.test_sa_article_review_decisions import source, packet_for, result, check, row
    article_, dossier, _ = source(assets)
    packet = packet_for((article_,), role="update", entry="2026-10-01")
    if subtype == "addition":
        period = packet.periods[0]
        tranche = period.tranches[0].data
        tranche.update(picked_date=packet.events[0].key.event_anchor_date, closed_dates=[])
        packet = packet.model_copy(update={"periods": (period.model_copy(update={
            "tranches": (row("sa_holding_period_members", "tranche1", **tranche),)}),)})
    raw = result(packet, (dossier,))
    raw["relations"][0]["subtype"] = subtype
    validated = check(raw, packet, (dossier,))
    assert validated.event_outcome == "resolved"
    assert validated.relations[0].eligibility.action == "stock_link"


def test_new_thesis_update_rejected_but_historical_model_parses(assets):
    from src.sa import article_review_decisions as decisions
    from tests.test_sa_article_review_decisions import source, packet_for, result, check
    article_, dossier, _ = source(assets)
    packet = packet_for((article_,), event=False)
    raw = result(packet, (dossier,))
    raw["relations"][0].update(role="update", subtype="thesis_update", role_claim_ids=["c1"])
    assert decisions.Relation.model_validate_json(json.dumps(raw["relations"][0])).subtype == "thesis_update"
    with pytest.raises(decisions.ComparisonError) as caught:
        check(raw, packet, (dossier,))
    assert caught.value.reason_code == "comparison_obsolete_action_subtype"


def test_new_delivery_excludes_obsolete_subtype():
    import json
    from src.sa import article_review_comparison_delivery as delivery
    from src.sa import article_review_decisions as decisions
    assert decisions.PROMPT_VERSION == "16"
    assert decisions.VALIDATOR_VERSION == "14"
    assert "thesis_update" not in json.dumps(delivery.StockRelation.model_json_schema())


def test_same_day_entry_and_trim_are_distinct_actions():
    from src.sa.portfolio_action_roles import portfolio_action
    period = dict(entry_date="2054-01-01", state="current", exit_date=None)
    tranche = dict(picked_date="2054-01-01", closed_dates=["2054-01-01"])
    assert portfolio_action(period, tranche, "2054-01-01", role="entry") == ("entry", "entry")
    assert portfolio_action(period, tranche, "2054-01-01", role="update") == ("update", "trim")


def test_same_day_addition_and_trim_do_not_silently_share_one_event():
    from src.sa.portfolio_action_roles import portfolio_action
    from src.sa.holding_period_articles import _role
    period = dict(entry_date="2053-01-01", state="current", exit_date=None)
    tranche = dict(picked_date="2054-01-01", closed_dates=["2054-01-01"])
    assert portfolio_action(period, tranche, "2054-01-01", role="update") is None
    assert portfolio_action(period, tranche, "2054-01-01") is None
    assert _role(period, tranche, "2054-01-01", None) == (None, None, None)


def test_colliding_position_actions_are_not_exposed_as_one_http_event(portfolio, monkeypatch):
    from src.sa import article_review_http_reads as reads
    from src.sa.article_review_evidence import ResearchTarget
    conn, projection = portfolio
    tranche = next(t for t in projection.tranches.values() if 71 in t["lineage_ids"])
    tranche["closed_dates"] = [tranche["picked_date"]]
    monkeypatch.setattr(reads, "_canonical_target", lambda *a, **kw: ResearchTarget(
        level="stock", target_key="QXAT", identity_id="QXAT", period_id=kw["period_id"]))
    monkeypatch.setattr(reads, "list_events", lambda _: [dict(lineage_id=71, role="update",
        subtype=subtype, event_anchor_date=tranche["picked_date"], reason_code="holding_update_requires_preview",
        symbol="QXAT", company="Cinder Group") for subtype in ("addition", "trim")])
    assert not reads._events(conn, projection)


def test_addition_evidence_is_not_trim(portfolio):
    conn, _ = portfolio
    article(conn, "9001", "QXAT", "2052-01-01")
    conn.commit()
    event = next(e for e in list_events(conn) if e["lineage_id"] == 71 and e["event_anchor_date"] == "2052-01-01")
    _, evaluation = _evaluation_for_article(conn, event, "9001")
    assert "update_addition" in evaluation.evidence_codes
    assert "update_trim" not in evaluation.evidence_codes


def test_http_event_selection_admits_addition(portfolio, monkeypatch):
    from src.sa import article_review_http_reads as reads
    from src.sa.article_review_evidence import ResearchTarget
    conn, projection = portfolio
    monkeypatch.setattr(reads, "_canonical_target", lambda *a, **kw: ResearchTarget(
        level="stock", target_key="QXAT", identity_id="QXAT", period_id=kw["period_id"]))
    rows = reads._events(conn, projection)
    addition = next(r for r in rows if r["event_key"]["lineage_id"] == 71
                    and r["event_key"]["event_anchor_date"] == "2052-01-01")
    assert addition["event_key"]["role"] == "update"
    assert addition["subtype"] == "addition"


@pytest.mark.parametrize("symbol,anchor,subtype,lineage", [("QXAT", "2052-01-01", "addition", 71), ("QXAG", "2053-10-31", "trim", 3)])
def test_manual_native_resolution_uses_recorded_position_action(portfolio, symbol, anchor, subtype, lineage):
    from types import SimpleNamespace
    from src.sa_native_host import _handle_resolve_reconciliation_event
    from src.sa_article_reconciliation_store import resolve_event
    conn, _ = portfolio
    before = list(conn.iterdump())
    dal = SimpleNamespace(resolve_sa_reconciliation_event=lambda **kw: resolve_event(conn, **kw))
    value = _handle_resolve_reconciliation_event(dal, dict(symbol=symbol, role="update", event_anchor_date=anchor))
    assert value == dict(status="ok", symbol=symbol, role="update", subtype=subtype,
                        lineage_id=lineage, event_anchor_date=anchor)
    assert list(conn.iterdump()) == before


@pytest.mark.parametrize("anchor,status", [("2051-01-01", "event_not_found"), ("2048-01-01", "event_not_found"),
                                          ("2054-03-11", "ambiguous_event")])
def test_manual_update_requires_one_admitted_action(portfolio, anchor, status):
    from src.sa_article_reconciliation_store import resolve_event
    conn, _ = portfolio
    assert resolve_event(conn, symbol="QXAT", role="update", event_anchor_date=anchor) == dict(status=status)


def test_manual_update_does_not_choose_between_ambiguous_actions(portfolio, monkeypatch):
    from src import sa_article_reconciliation_store as store
    conn, _ = portfolio
    monkeypatch.setattr(store, "list_events", lambda *a, **kw: [dict(lineage_id=71, role="update",
        subtype=subtype, event_anchor_date="2052-01-01", reason_code="holding_action_date_ambiguous")
        for subtype in ("addition", "trim")])
    assert store.resolve_event(conn, symbol="QXAT", role="update", event_anchor_date="2052-01-01") == dict(status="ambiguous_event")


def test_new_analysis_is_role_null_and_writes_one_period_bound_link(portfolio):
    conn, projection = portfolio
    article(conn, "9002", "QXAT", "2054-10-01")
    conn.commit()
    decisions = plan_period_article_links(conn, projection)
    rows = [d for d in decisions if d.article_id == "9002"]
    assert rows and all((d.role, d.update_subtype, d.event_anchor_date) == (None, None, None) for d in rows)
    assert all(d.outcome == "accepted" for d in rows)
    proof = article_evidence_sha256(conn, projection)
    conn.execute("BEGIN IMMEDIATE")
    apply_period_article_links(conn, decisions, expected_evidence_sha256=proof)
    conn.commit()
    linked = conn.execute("SELECT role,event_anchor_date,period_id FROM sa_pick_article_links WHERE article_id='9002'").fetchall()
    assert len(linked) == 1
    assert tuple(linked[0]) == (None, None, rows[0].period_id)


def test_new_addition_links_use_update_but_old_addition_keeps_original_role(portfolio):
    from tests.sa_period_article_fixtures import link
    conn, projection = portfolio
    article(conn, "9003", "QXAT", "2052-01-01")
    conn.commit()
    new = next(d for d in plan_period_article_links(conn, projection)
               if d.article_id == "9003" and d.lineage_id == 71)
    assert (new.role, new.update_subtype, new.outcome) == ("update", "addition", "accepted")
    old_id = link(conn, 71, "9003", "entry", "2052-01-01", source="user")
    conn.commit()
    before = list(conn.iterdump())
    old = next(d for d in plan_period_article_links(conn, projection) if d.link_id == old_id)
    assert (old.role, old.update_subtype) == ("entry", "addition")
    assert list(conn.iterdump()) == before


def test_old_addition_suppression_blocks_new_role(portfolio):
    from src.sa.article_relationship_projection import stock_promotion_suppressed
    _, projection = portfolio
    period = next(p for p in projection.periods.values() if p["security_key"] == "QXAT")
    authority = dict(suppressions=[dict(blocks_stock_promotion=True, level="stock", identity_id="QXAT",
        period_id=period["period_id"], article_id="9003", role="entry", subtype="addition")])
    assert stock_promotion_suppressed(authority, period=period, article_id="9003", role="update", subtype="addition")


def test_human_new_addition_admission(portfolio):
    from types import SimpleNamespace
    from src.sa.article_relationship_owner import _human_event_admission
    conn, projection = portfolio
    period = next(p for p in projection.periods.values() if p["security_key"] == "QXAT")
    key = EventKey(lineage_id=71, period_id=period["period_id"], role="update", event_anchor_date="2052-01-01")
    action = SimpleNamespace(kind="replace_link", selected_background_relation_ids=(),
        target=SimpleNamespace(level="stock", period_id=period["period_id"]), event_id=key.event_id,
        lineage_id=71, role="update", subtype="addition", event_anchor_date="2052-01-01")
    _human_event_admission(action, [], projection)


def test_addition_keeps_old_rejection_and_suppression_in_fingerprint(assets):
    from tests.test_sa_article_review_decisions import source, packet_for, row, result, check
    from src.sa.article_review_fingerprints import _project
    a, dossier, _ = source(assets)
    packet = packet_for((a,), entry="2054-10-01")
    old = packet.events[0]
    key = old.key.model_copy(update={"role": "update"})
    new = old.model_copy(update={"key": key, "event_id": key.event_id})
    packet = packet.model_copy(update={"events": (new,),
        "scope": packet.scope.model_copy(update={"event_keys": (key,)}),
        "rejections": (row("sa_pick_article_decisions", "1", lineage_id=7, article_id=a.article_id,
            role="entry", event_anchor_date=key.event_anchor_date, decision="rejected"),),
        "suppressions": (row("sa_article_review_suppressions", "s1", article_id=a.article_id,
            level="stock", target_key="ACME", identity_id="ACME", period_id="period1",
            role="entry", subtype="addition", event_id=old.event_id, blocks_stock_promotion=True,
            source_version_sha256=dossier.source_version_sha256, released_at=None),)})
    context, _ = _project(packet, key.event_id)
    assert len(context["rejections"]) == len(context["suppressions"]) == 1
    raw = result(packet, (dossier,))
    raw["relations"][0]["subtype"] = "addition"
    checked = check(raw, packet, (dossier,))
    assert {"protected_rejection", "protected_suppression"} <= set(checked.relations[0].eligibility.reasons)


def test_human_preview_does_not_call_addition_thesis_update(portfolio):
    from src.sa.article_review_schema import bind_review_identity
    from tests.test_sa_article_review_schema import approval, PROFILE, SOURCE
    from src.sa.article_review_http_reads import _resolve_human_action
    from src.sa.article_relationship_owner import HumanAction
    from src.sa.article_review_evidence import ResearchTarget
    from tests.sa_period_article_fixtures import link
    conn, projection = portfolio
    conn.execute("BEGIN IMMEDIATE")
    bind_review_identity(conn, profile_id=PROFILE, source_store_id=SOURCE, approval=approval())
    conn.commit()
    article(conn, "9004", "QXAT", "2052-01-01")
    lid = link(conn, 71, "9004", "update", "2052-01-01", source="user")
    conn.commit()
    pid = next(pid for pid, p in projection.periods.items() if p["security_key"] == "QXAT")
    action = HumanAction(kind="reject_relationship", target=ResearchTarget(level="stock",
        target_key="QXAT", identity_id="QXAT", period_id=pid), article_id="9004",
        role=None, subtype=None, event_id=None, selected_stock_link_ids=(lid,),
        selected_background_relation_ids=(), selected_decision_ids=(), reason="operator review", actor="operator")
    before = dict(stock_links=[dict(conn.execute("SELECT * FROM sa_pick_article_links WHERE link_id=?", (lid,)).fetchone())],
                  background_relations=[])
    resolved = _resolve_human_action(conn, action, before, projection)
    assert (resolved["role"], resolved["subtype"]) == ("update", "addition")
    assert resolved["event_id"] == EventKey(lineage_id=71, period_id=pid, role="update",
                                           event_anchor_date="2052-01-01").event_id


def test_explicit_addition_replacement_retains_old_link(portfolio):
    from src.sa_article_reconciliation_store import accept_link
    from tests.sa_period_article_fixtures import link
    conn, _ = portfolio
    article(conn, "9005", "QXAT", "2052-01-01")
    old = link(conn, 71, "9005", "entry", "2052-01-01", source="user")
    conn.commit()
    before = dict(conn.execute("SELECT * FROM sa_pick_article_links WHERE link_id=?", (old,)).fetchone())
    answer = accept_link(conn, lineage_id=71, role="update", event_anchor_date="2052-01-01",
                         article_id="9005", link_source="user", evidence_codes=[], replace_link_id=old)
    current = dict(conn.execute("SELECT * FROM sa_pick_article_links WHERE link_id=?", (answer["link_id"],)).fetchone())
    retained = dict(conn.execute("SELECT * FROM sa_pick_article_links WHERE link_id=?", (old,)).fetchone())
    assert current["role"] == "update" and "update_addition" in current["evidence_codes"]
    assert "update_trim" not in current["evidence_codes"]
    assert current["supersedes_link_id"] == old
    assert retained["revoked_at"] is not None
    assert {**retained, "revoked_at": None} == before


def test_model_addition_finds_legacy_event_slot_before_writing(portfolio):
    from src.sa.article_relationship_owner import _current_stock
    from tests.sa_period_article_fixtures import link
    conn, _ = portfolio
    article(conn, "9006", "QXAT", "2052-01-01")
    old = link(conn, 71, "9006", "entry", "2052-01-01")
    conn.commit()
    binding = dict(lineage_id=71, article_id="9006", role="update", subtype="addition", event_anchor_date="2052-01-01")
    assert _current_stock(conn, binding)["link_id"] == old


def test_old_addition_rejection_still_filters_new_candidates(portfolio):
    from src.sa_article_reconciliation_store import list_events, _rejected_ids
    conn, _ = portfolio
    article(conn, "9007", "QXAT", "2052-01-01")
    conn.execute("INSERT INTO sa_pick_article_decisions(lineage_id,article_id,role,event_anchor_date,decision,reason_code,decided_at) "
                 "VALUES(71,'9007','entry','2052-01-01','rejected','human','2052-01-02')")
    conn.commit()
    event = next(e for e in list_events(conn) if e["subtype"] == "addition")
    assert _rejected_ids(conn, event) == {"9007"}


def test_queue_exposes_old_addition_link_for_explicit_correction(portfolio):
    from src.sa_article_reconciliation_store import list_review_queue
    from tests.sa_period_article_fixtures import link
    conn, _ = portfolio
    article(conn, "9008", "QXAT", "2052-01-01")
    old = link(conn, 71, "9008", "entry", "2052-01-01", source="user")
    conn.commit()
    before = list(conn.iterdump())
    result = list_review_queue(conn, limit=100)
    item = next(row for row in result["events"] if row["lineage_id"] == 71 and row["event_anchor_date"] == "2052-01-01")
    assert item["role"] == "update" and item["subtype"] == "addition"
    assert item["current_link"]["link_id"] == old and item["current_link"]["role"] == "entry"
    assert list(conn.iterdump()) == before


@pytest.mark.parametrize("lineage,role,day", [(71, "entry", "2052-01-01"), (70, "update", "2054-10-01")])
def test_deterministic_apply_does_not_rewrite_historical_roles(portfolio, lineage, role, day):
    from tests.sa_period_article_fixtures import link
    conn, projection = portfolio
    article(conn, "9009", "QXAT", day)
    lid = link(conn, lineage, "9009", role, day)
    conn.commit()
    before = dict(conn.execute("SELECT * FROM sa_pick_article_links WHERE link_id=?", (lid,)).fetchone())
    decisions = plan_period_article_links(conn, projection)
    proof = article_evidence_sha256(conn, projection)
    conn.execute("BEGIN IMMEDIATE")
    apply_period_article_links(conn, decisions, expected_evidence_sha256=proof)
    conn.commit()
    assert dict(conn.execute("SELECT * FROM sa_pick_article_links WHERE link_id=?", (lid,)).fetchone()) == before
