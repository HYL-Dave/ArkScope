"""Protected relationship writes against fresh, explicitly bound fixture stores."""

from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
import importlib
import json
import sqlite3
from uuid import uuid4

import pytest

from src import sa_capture_store
from src.sa.article_body_capture import encode_capture
from src.sa.article_review_decisions import validate_comparison
from src.sa.article_review_evidence import EventKey, ResearchTarget, ReviewScope, freeze_review_input
from src.sa.article_review_fingerprints import unit_id_for
from src.sa.article_review_schema import bind_review_identity
from src.sa.article_review_store import ReviewStore, read_link_authority, unit_owner_id
from src.sa.holding_period_store import apply_period_transition, load_projection
from src.sa.holding_periods import plan_period_transition
from src.sa_article_reconciliation_store import accept_link, reject_candidate
from tests.sa_article_review_fixtures import create_review_case, deploy_v13, deploy_v14
from tests.sa_holding_period_fixtures import identity, pair, pick
from tests.sa_period_article_fixtures import article, link
from tests.test_sa_article_review_decisions import relation, result
from tests.test_sa_article_review_dossiers import prepare, raw_result, request, validate
from tests.test_sa_article_review_store import (
    AT, IDENTITY, PROFILE, SOURCE, PROVENANCE, USAGE, auth, digest, encoded, obj,
)
from tests.test_sa_article_review_schema import approval
from src.sa.article_review_assets import ReviewAssets


def api():
    assert importlib.util.find_spec("src.sa.article_relationship_owner"), "missing Task14 protected owner"
    return importlib.import_module("src.sa.article_relationship_owner")


@pytest.fixture
def case(tmp_path, request):
    yield from _make_case(tmp_path, version=getattr(request, "param", 13))


@pytest.fixture
def current_case(tmp_path, request):
    yield from _make_case(tmp_path, version=getattr(request, "param", 14))


def _make_case(tmp_path, *, version):
    path = tmp_path / "owner.db"
    rows = (pick(70, "QXAT", "2026-10-15", weight="50"),
            pick(80, "OTHER", "2026-10-15", weight="50"))
    conn, projection = create_review_case(path, holding_rows=rows)
    (deploy_v14 if version == 14 else deploy_v13)(conn)
    conn.execute("BEGIN IMMEDIATE")
    bind_review_identity(conn, profile_id=PROFILE, source_store_id=SOURCE, approval=approval())
    body = "Revenue and valuation support the investment thesis. " * 12
    capture = dict(schema_version=1, extractor_version=2, links=dict(observed=0, retained=0),
                   images=dict(observed=0, retained=0), unsupported_embeds=0)
    conn.execute("UPDATE sa_articles SET body_markdown=?,body_capture_json=?",
                 (body, encode_capture(body, capture)))
    conn.commit()
    assets = ReviewAssets(tmp_path / "assets" / PROFILE, PROFILE)
    store = ReviewStore(path, assets)
    pid = next(p for p, v in projection.periods.items() if v["security_key"] == "QXAT" and v["state"] == "current")
    target = ResearchTarget(level="stock", target_key="QXAT", identity_id="QXAT", period_id=pid)
    try:
        yield conn, store, target
    finally:
        conn.close()


def journal(case, *, kind="substantive_update", selected=(), backgrounds=(), correction=False,
            additions=True, negative=False, event=None, target=None, mutate_input=None, article_id="a000",
            mutate_result=None, targets=None):
    conn, store, target0 = case
    target = target or target0
    if event is None:
        event = kind in {"primary_thesis", "substantive_update"} and target.level == "stock" and target.period_id is not None
    key = event if isinstance(event, EventKey) else None
    if event and key is None:
        projection = load_projection(conn)
        period = projection.periods[target.period_id]
        tranche = next(projection.tranches[t] for t in period["tranche_ids"]
                       if projection.tranches[t]["picked_date"] == period["entry_date"])
        key = EventKey(lineage_id=min(tranche["lineage_ids"]), period_id=target.period_id,
                       role="entry", event_anchor_date=period["entry_date"])
    scope = ReviewScope(mode="events" if event else "articles", article_ids=() if event else (article_id,),
        event_keys=(key,) if key else (), link_ids=tuple(str(i) for i in selected),
        background_relation_ids=tuple(backgrounds), targets=targets if targets is not None else (target,))
    conn.execute("BEGIN")
    packet = freeze_review_input(conn, scope=scope, profile_id=PROFILE, source_store_id=SOURCE)
    conn.rollback()
    dossiers = []
    dependencies = []
    for a in packet.articles:
        images = prepare(a, store.assets)
        d = validate(raw_result(request(a, images, store.assets), a, images), a, images)
        dossiers.append(d)
        dependencies += [obj(store.assets, d.model_dump_json().encode(), "dossier"),
                         obj(store.assets, a.body.encode(), "body")]
    raw = result(packet, dossiers)
    chosen = next(d for d in dossiers if d.article_id == article_id)
    if chosen != dossiers[0]:
        fields = {name: raw["relations"][0][name] for name in ("event_id", "role", "subtype")}
        raw["relations"] = [relation(chosen, target, **fields)]
        if raw["event_choice"]:
            raw["event_choice"]["selected_article_id"] = article_id
            for alternative in raw["event_choice"]["alternatives"]:
                alternative["assessment"] = "supported" if alternative["article_id"] == article_id else "not_supported"
    raw["relations"][0]["relationship"] = kind
    if kind in {"background", "incidental", "unrelated"}:
        raw["relations"] = [relation(dossiers[0], target, kind=kind)]
    if negative:
        if key is None:
            raw["relations"][0].update(role="entry", subtype="entry", role_claim_ids=[dossiers[0].claims[0].id])
        raw["negative_stock_decisions"] = [{k: v for k, v in raw["relations"][0].items()
                                             if k not in {"relationship", "keypoints"}}]
        raw["relations"] = []
        if raw["event_choice"]:
            raw["event_choice"]["selected_article_id"] = None
            for alternative in raw["event_choice"]["alternatives"]:
                alternative["assessment"] = "not_supported"
    if mutate_result:
        mutate_result(raw)
    uid = key.event_id if key else unit_id_for("article", article_id)
    decision = validate_comparison(raw, packet=packet, unit_id=uid, dossiers=tuple(dossiers))
    frozen = dict(schema_version=1, operation="apply_relationships", packet=packet.model_dump(mode="json"),
        unit_id=uid, dossier_digests=[r["digest"] for r in dependencies if r["kind"] == "dossier"],
        allow_additions=additions, allow_corrections=correction,
        selected_stock_link_ids=list(selected), selected_background_relation_ids=list(backgrounds),
        expected_before=[s.model_dump(mode="json") for s in packet.selected_before_images])
    if mutate_input:
        mutate_input(frozen)
    inp = obj(store.assets, encoded(frozen), "input")
    manifest = dict(schema_version=1, **IDENTITY, units=[dict(schema_version=1,
        unit_id=uid, stage="comparison", input=inp, dependencies=dependencies)])
    batch = store.create_batch(request_id=uuid4().hex, manifest=manifest, authorization=auth(manifest))
    dispatch = store.claim_dispatch(batch["batch_id"], uid, expected_state="queued")
    out = obj(store.assets, encoded(decision.model_dump(mode="json")), "output")
    record = dict(schema_version=1, **IDENTITY, batch_id=batch["batch_id"], unit_id=uid,
        dispatch_id=dispatch, input_sha256=inp["digest"], output_sha256=out["digest"],
        dependencies=[inp, *dependencies], provenance=PROVENANCE, outcome=None)
    store.record_result(dispatch, result_digest=store.assets.put_blob(encoded(record)), usage=USAGE, state="validated")
    return dict(decision=decision, authorization=dict(store=store, batch_id=batch["batch_id"]),
                expected_fingerprint=decision.input_sha256, replay_key=uuid4().hex, now=AT)


def apply(case, **kwargs):
    return api().apply_review_unit(case[0], **kwargs)


def active(conn):
    return [dict(r) for r in conn.execute("SELECT * FROM sa_pick_article_links WHERE revoked_at IS NULL ORDER BY link_id")]


def dump(conn):
    return list(conn.iterdump())


def test_autoapply_addition_and_selected_correction_without_row_confirmation(case):
    api()
    conn = case[0]
    wrong = link(conn, 70, "a000", "entry", "2026-10-15")
    other = link(conn, 80, "a000", "update", None)
    conn.commit()
    args = journal(case, selected=(wrong,), correction=True, negative=True)
    receipt = apply(case, **args)
    assert receipt.status == "applied"
    assert [r["link_id"] for r in active(conn)] == [other]
    assert receipt.revoked_stock_link_ids == (wrong,)
    assert conn.execute("SELECT blocks_stock_promotion FROM sa_article_review_suppressions").fetchone()[0] == 1
    before = dump(conn)
    assert apply(case, **args) == receipt
    assert dump(conn) == before


def test_already_correct_in_second_batch_has_no_duplicate_link(case):
    args = journal(case)
    first = apply(case, **args)
    second = apply(case, **journal(case))
    assert second.status == "reused"
    assert len(active(case[0])) == 1
    assert first.stock_link_ids == second.stock_link_ids
    authority = read_link_authority(case[0], link_id=active(case[0])[0]["link_id"])
    assert authority.stored_source == "auto" and authority.effective_source == "llm"
    uid = unit_owner_id(args["authorization"]["batch_id"], args["decision"].unit_id)
    closure = {r[0] for r in case[0].execute("SELECT digest FROM sa_article_review_refs WHERE owner_type='unit' AND owner_id=?", (uid,))}
    for kind, key in (("receipt", first.receipt_id), ("decision", first.decision_ids[0])):
        assert closure <= {r[0] for r in case[0].execute("SELECT digest FROM sa_article_review_refs WHERE owner_type=? AND owner_id=?", (kind, key))}


@pytest.mark.parametrize("fault", ["selected", "unselected-stock", "switch", "before", "addition-switch", "approved-only", "payload", "fingerprint", "cancelled"])
def test_authorization_is_bound_not_a_caller_approval_boolean(case, fault):
    api()
    conn = case[0]
    lid = link(conn, 70, "a000", "entry", "2026-10-15")
    conn.commit()
    def change(inp):
        if fault == "selected": inp["selected_stock_link_ids"] = []
        elif fault == "before": inp["expected_before"][0]["data_json"] = "{}"
    args = journal(case, selected=() if fault == "unselected-stock" else (lid,), negative=fault != "addition-switch",
        correction=fault != "switch", additions=fault != "addition-switch", mutate_input=change)
    if fault == "addition-switch":
        conn.execute("UPDATE sa_pick_article_links SET revoked_at='old' WHERE link_id=?", (lid,))
        conn.commit()
        args = journal(case, additions=False)
    elif fault == "approved-only": args["authorization"] = {"approved": True}
    elif fault == "payload":
        args["decision"] = args["decision"].model_copy(update={"negative_stock_decisions": ()})
    elif fault == "fingerprint": args["expected_fingerprint"] = "f" * 64
    elif fault == "cancelled": case[1].request_cancellation(args["authorization"]["batch_id"])
    before = dump(conn)
    with pytest.raises(ValueError):
        apply(case, **args)
    assert dump(conn) == before and not conn.in_transaction


@pytest.mark.parametrize("fault", ["source", "rejection", "authorization", "before", "sidecar", "receipt"])
def test_unit_race_and_receipt_atomicity(case, fault, monkeypatch):
    api()
    conn, store, _ = case
    wrong = link(conn, 70, "a000", "entry", "2026-10-15")
    conn.commit()
    args = journal(case, selected=(wrong,), correction=True, negative=True, event=True)
    if fault in {"sidecar", "receipt"}:
        conn.execute("UPDATE sa_pick_article_links SET revoked_at='old' WHERE link_id=?", (wrong,))
        conn.commit()
        args = journal(case)
        table = "sa_article_link_provenance" if fault == "sidecar" else "sa_article_review_receipts"
        # SQLite authorizer injects after real preceding writes, without changing owner DDL.
        def deny(op, name, *_):
            return sqlite3.SQLITE_DENY if op == sqlite3.SQLITE_INSERT and name == table else sqlite3.SQLITE_OK
        conn.set_authorizer(deny)
    else:
        original = store.prepare_objects
        fired = False
        def prepare_then_race(objects):
            nonlocal fired
            original(objects)
            if fired:
                return
            fired = True
            if fault == "source": conn.execute("UPDATE sa_articles SET body_markdown=body_markdown||' changed'")
            elif fault == "rejection":
                conn.execute("INSERT INTO sa_pick_article_decisions(lineage_id,article_id,role,event_anchor_date,decision,reason_code,decided_at) VALUES (70,'a000','entry','2026-10-15','rejected','human','now')")
            elif fault == "authorization":
                conn.execute("UPDATE sa_article_review_batches SET authorization_json=json_set(authorization_json,'$.approved',json('false'))")
            elif fault == "before": conn.execute("UPDATE sa_pick_article_links SET evidence_codes='[\"changed\"]' WHERE link_id=?", (wrong,))
            conn.commit()
        monkeypatch.setattr(store, "prepare_objects", prepare_then_race)
    with pytest.raises((ValueError, sqlite3.DatabaseError)):
        apply(case, **args)
    conn.set_authorizer(lambda *_: sqlite3.SQLITE_OK)
    assert not conn.in_transaction
    assert conn.execute("SELECT count(*) FROM sa_article_review_receipts").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM sa_article_review_decisions").fetchone()[0] == 0
    assert [r["link_id"] for r in active(conn)] == ([] if fault in {"sidecar", "receipt"} else [wrong])


@pytest.mark.parametrize("kind", ["background", "incidental", "unrelated"])
def test_background_autoapply_is_queryable_without_stock_membership(case, kind):
    target = ResearchTarget(level="market", target_key="US")
    args = journal(case, kind=kind, target=target)
    receipt = apply(case, **args)
    assert active(case[0]) == []
    rows = case[0].execute("SELECT * FROM sa_article_background_relations").fetchall()
    assert len(rows) == (0 if kind == "unrelated" else 1)
    assert receipt.status == ("audit_only" if kind == "unrelated" else "applied")
    retained = json.loads(case[0].execute("SELECT output_json FROM sa_article_review_decisions").fetchone()[0])
    assert retained["validated_decision"] == args["decision"].model_dump(mode="json")
    if rows:
        assert rows[0]["tier"] == kind and rows[0]["period_id"] is None
        assert json.loads(rows[0]["paragraph_refs"])[0]["quote"]
        assert apply(case, **journal(case, kind=kind, target=target)).status == "reused"


def human(case, kind, *, article_id="a000", stock=(), background=(), decision_ids=(), **extra):
    conn, _, target = case
    action = dict(schema_version=1, kind=kind, target=target.model_dump(mode="json"),
        article_id=article_id, role="update", subtype="thesis_update", event_id=None,
        selected_stock_link_ids=list(stock), selected_background_relation_ids=list(background),
        selected_decision_ids=list(decision_ids), reason="Explicit human review", actor="operator")
    action.update(extra)
    if kind in {"set_focus", "clear_focus_override"}:
        action.setdefault("focus_slot", "entry_main")
    before = dict(stock_links=[dict(conn.execute("SELECT * FROM sa_pick_article_links WHERE link_id=?", (i,)).fetchone()) for i in stock],
        background_relations=[dict(conn.execute("SELECT * FROM sa_article_background_relations WHERE relation_id=?", (i,)).fetchone()) for i in background],
        focus_overrides=[dict(r) for r in conn.execute("SELECT * FROM sa_article_focus_overrides WHERE period_id=?", (target.period_id,))
                         if not action.get("focus_slot") or r["slot"] == action["focus_slot"]])
    if len(before["stock_links"]) == 1 and not {"role", "subtype", "event_id"}.intersection(extra):
        from src.sa.article_review_http_reads import _resolve_human_action
        default = api().HumanAction.model_validate_json(json.dumps(dict(action, role=None, subtype=None, event_id=None)))
        # Accept and reject use the same factual binding, while preserving the command.
        resolved = _resolve_human_action(conn, default.model_copy(update={"kind": "reject_relationship"}),
                                         before, load_projection(conn))
        action.update({key: resolved[key] for key in ("role", "subtype", "event_id", "lineage_id", "event_anchor_date")})
    return api().apply_human_relationship(conn, action=action, expected_before=before, request_id=uuid4().hex, now=AT)


def test_background_correction_and_source_version_suppression_are_protected(case):
    apply(case, **journal(case, kind="background"))
    conn = case[0]
    row = dict(conn.execute("SELECT * FROM sa_article_background_relations").fetchone())
    before = dump(conn)
    with pytest.raises(ValueError):
        apply(case, **journal(case, kind="incidental", correction=True))
    # Journal creation is allowed; the relation cannot be changed without selection.
    assert dict(conn.execute("SELECT * FROM sa_article_background_relations").fetchone()) == row
    receipt = apply(case, **journal(case, kind="incidental", backgrounds=(row["relation_id"],), correction=True))
    assert receipt.revoked_background_relation_ids == (row["relation_id"],)
    current = dict(conn.execute("SELECT * FROM sa_article_background_relations WHERE revoked_at IS NULL").fetchone())
    assert current["supersedes_relation_id"] == row["relation_id"]
    human(case, "revoke_background", background=(current["relation_id"],), decision_ids=(current["model_decision_id"],))
    for changed in (False, True):
        if changed:
            conn.execute("UPDATE sa_articles SET body_markdown=body_markdown||' New evidence.'")
            body = conn.execute("SELECT body_markdown FROM sa_articles WHERE article_id='a000'").fetchone()[0]
            capture = dict(schema_version=1, extractor_version=2, links=dict(observed=0, retained=0),
                           images=dict(observed=0, retained=0), unsupported_embeds=0)
            conn.execute("UPDATE sa_articles SET body_capture_json=? WHERE article_id='a000'", (encode_capture(body, capture),))
            conn.commit()
        args = journal(case, kind="incidental")
        before = dump(conn)
        with pytest.raises(ValueError, match="protect|review|exception"):
            apply(case, **args)
        assert dump(conn) == before
    assert not conn.execute("SELECT 1 FROM sa_article_background_relations WHERE revoked_at IS NULL").fetchone()


def test_idempotent_human_accept_protects_existing_model_link(case):
    apply(case, **journal(case, event=True))
    conn = case[0]
    row = active(conn)[0]
    before_model = dict(conn.execute("SELECT * FROM sa_article_review_decisions WHERE origin='model'").fetchone())
    fields = dict(lineage_id=70, role="entry", event_anchor_date="2026-10-15", article_id="a000",
                  link_source="user", evidence_codes=["user_confirmed"])
    result0 = accept_link(conn, **fields)
    assert result0["idempotent"] and result0["link_id"] == row["link_id"]
    authority = read_link_authority(conn, link_id=row["link_id"])
    assert authority.human_protected and authority.effective_source == "llm" and authority.stored_source == "auto"
    assert dict(conn.execute("SELECT * FROM sa_article_review_decisions WHERE origin='model'").fetchone()) == before_model
    before = dump(conn)
    assert accept_link(conn, **fields) == result0
    assert dump(conn) == before
    assert conn.execute("SELECT count(*) FROM sa_article_review_refs WHERE owner_type='decision' AND owner_id=?", (authority.human_decision_id,)).fetchone()[0] > 0


@pytest.mark.parametrize("protection", ["accepted", "rejected", "empty-focus"])
def test_human_protection_includes_accepted_model_proposal(case, protection):
    api()
    conn = case[0]
    deploy_v14(conn)
    if protection == "accepted":
        apply(case, **journal(case))
        row = active(conn)[0]
        model = read_link_authority(conn, link_id=row["link_id"]).model_decision_id
        human(case, "accept_proposal", stock=(row["link_id"],), decision_ids=(model,))
    elif protection == "rejected":
        key = EventKey(lineage_id=70, period_id=case[2].period_id, role="entry", event_anchor_date="2026-10-15")
        human(case, "reject_relationship", role="entry", subtype="entry", event_id=key.event_id,
              lineage_id=70, event_anchor_date=key.event_anchor_date)
    else:
        human(case, "set_focus", article_id=None)
        assert conn.execute("SELECT explicit_none,article_id FROM sa_article_focus_overrides").fetchone()[:] == (1, None)
    args = journal(case)
    if protection == "empty-focus":
        assert apply(case, **args).status == "applied"
        from src.sa.holding_period_reader import period_reference
        assert period_reference(conn, 70)["focus_article_id"] is None
        return
    before = dump(conn)
    with pytest.raises(ValueError):
        apply(case, **args)
    assert dump(conn) == before


def test_replay_cannot_accept_changed_validated_payload(case):
    args = journal(case)
    apply(case, **args)
    before = dump(case[0])
    changed = args["decision"].model_copy(update={"relations": ()})
    with pytest.raises(ValueError):
        apply(case, **dict(args, decision=changed))
    with pytest.raises(ValueError):
        apply(case, **dict(args, replay_key="another-request"))
    assert dump(case[0]) == before


def rename_period(case):
    conn, _, target = case
    previous = load_projection(conn)
    rows = (pick(70, "QXAT", "2026-10-15", weight="50", security="NEW"),
            pick(80, "OTHER", "2026-10-15", weight="50"))
    authority = replace(identity(rows), security_references={"QXAT": "NEW"})
    transition = plan_period_transition(previous, pair(rows, pair_id="rename", now=AT), rows, authority, now=AT)
    assert transition.status == "admitted"
    conn.execute("BEGIN IMMEDIATE")
    apply_period_transition(conn, transition, expected_revision=previous.semantic_revision)
    conn.commit()
    assert conn.execute("SELECT security_key FROM sa_holding_periods WHERE period_id=?", (target.period_id,)).fetchone()[0] == "NEW"
    return ResearchTarget(level="stock", target_key="NEW", identity_id="NEW", period_id=target.period_id)


@pytest.mark.parametrize("kind", ["background", "substantive_update", "suppression"])
def test_period_security_key_upsert_invalidates_existing_identity_authority(case, kind):
    api()
    conn, _, target = case
    if kind == "suppression":
        human(case, "reject_relationship")
    else:
        apply(case, **journal(case, kind=kind))
    rename_period(case)
    before = dump(conn)
    with pytest.raises(ValueError, match="identity|admitted|provenance"):
        api().read_relationship_authority(conn, period_id=target.period_id)
    assert dump(conn) == before


@pytest.mark.parametrize("version", [12, 13])
def test_legacy_human_wrappers_work_without_review_binding(tmp_path, version):
    api()
    conn, _ = create_review_case(tmp_path / "legacy.db")
    try:
        if version == 13:
            deploy_v13(conn)
        fields = dict(lineage_id=70, role="entry", event_anchor_date="2026-10-15", article_id="a000")
        response = accept_link(conn, **fields, link_source="user", evidence_codes=[])
        assert response["status"] == "ok" and active(conn)[0]["link_source"] == "user"
        assert reject_candidate(conn, **fields, reason_code="human")["status"] == "ok"
        if version == 13:
            assert conn.execute("SELECT count(*) FROM sa_article_review_identity").fetchone()[0] == 0
            assert conn.execute("SELECT count(*) FROM sa_article_review_batches").fetchone()[0] == 0
    finally:
        conn.close()


def test_human_background_correction_preserves_origin_and_selected_history(case):
    apply(case, **journal(case, kind="background"))
    conn = case[0]
    old = dict(conn.execute("SELECT * FROM sa_article_background_relations").fetchone())
    human(case, "correct_background", background=(old["relation_id"],),
          decision_ids=(old["model_decision_id"],), tier="incidental")
    new = dict(conn.execute("SELECT * FROM sa_article_background_relations WHERE revoked_at IS NULL").fetchone())
    assert new["tier"] == "incidental" and new["supersedes_relation_id"] == old["relation_id"]
    assert new["model_decision_id"] == old["model_decision_id"] and new["human_decision_id"]
    assert active(conn) == []
    before = dump(conn)
    with pytest.raises(ValueError):
        human(case, "revoke_background", background=(new["relation_id"],), decision_ids=("foreign-decision",))
    assert dump(conn) == before


def test_human_replay_and_before_image_are_bound(case):
    api()
    conn = case[0]
    deploy_v14(conn)
    target = case[2]
    action = dict(schema_version=1, kind="set_focus", target=target.model_dump(mode="json"),
        article_id=None, role=None, subtype=None, event_id=None, selected_stock_link_ids=[],
        selected_background_relation_ids=[], selected_decision_ids=[], reason="Empty by choice", actor="operator",
        focus_slot="entry_main")
    before = dict(stock_links=[], background_relations=[], focus_overrides=[])
    args = dict(action=action, expected_before=before, request_id="human-request", now=AT)
    receipt = api().apply_human_relationship(conn, **args)
    retained = dump(conn)
    assert api().apply_human_relationship(conn, **args) == receipt
    with pytest.raises(ValueError, match="replay"):
        api().apply_human_relationship(conn, **dict(args, action=action | {"reason": "changed"}))
    with pytest.raises(ValueError, match="before"):
        api().apply_human_relationship(conn, **dict(args, request_id="new-request"))
    assert dump(conn) == retained
    human(case, "clear_focus_override", article_id=None)
    assert conn.execute("SELECT released_at FROM sa_article_focus_overrides").fetchone()[0]


def test_background_revoke_insert_receipt_failure_is_atomic(case):
    apply(case, **journal(case, kind="background"))
    conn = case[0]
    rid = conn.execute("SELECT relation_id FROM sa_article_background_relations").fetchone()[0]
    args = journal(case, kind="incidental", backgrounds=(rid,), correction=True)
    before = dump(conn)
    def deny(op, name, *_):
        return sqlite3.SQLITE_DENY if op == sqlite3.SQLITE_INSERT and name == "sa_article_review_receipts" else sqlite3.SQLITE_OK
    conn.set_authorizer(deny)
    with pytest.raises(sqlite3.DatabaseError):
        apply(case, **args)
    conn.set_authorizer(lambda *_: sqlite3.SQLITE_OK)
    assert dump(conn) == before


def test_human_model_accept_sidecar_failure_is_atomic(case):
    apply(case, **journal(case, event=True))
    conn = case[0]
    before = dump(conn)
    def deny(op, name, *_):
        return sqlite3.SQLITE_DENY if op == sqlite3.SQLITE_UPDATE and name == "sa_article_link_provenance" else sqlite3.SQLITE_OK
    conn.set_authorizer(deny)
    with pytest.raises(sqlite3.DatabaseError):
        accept_link(conn, lineage_id=70, role="entry", event_anchor_date="2026-10-15",
                    article_id="a000", link_source="user", evidence_codes=[])
    conn.set_authorizer(lambda *_: sqlite3.SQLITE_OK)
    assert dump(conn) == before


def test_owner_refuses_nested_transactions(case):
    args = journal(case)
    case[0].execute("BEGIN")
    with pytest.raises(ValueError, match="outside|transaction"):
        apply(case, **args)
    assert case[0].in_transaction
    case[0].rollback()


def test_legacy_model_replacement_preserves_human_audit_and_suppression(case):
    first = apply(case, **journal(case, event=True))
    conn = case[0]
    old = active(conn)[0]
    article(conn, "replacement", "QXAT", "2026-10-15")
    conn.commit()
    result0 = accept_link(conn, lineage_id=70, role="entry", event_anchor_date="2026-10-15",
        article_id="replacement", link_source="user", evidence_codes=[], replace_link_id=old["link_id"])
    assert result0["status"] == "ok"
    assert active(conn)[0]["supersedes_link_id"] == old["link_id"]
    assert active(conn)[0]["link_source"] == "user"
    suppression = conn.execute("SELECT * FROM sa_article_review_suppressions WHERE article_id='a000'").fetchone()
    assert suppression and suppression["blocks_stock_promotion"] == 1
    assert conn.execute("SELECT origin FROM sa_article_review_decisions WHERE decision_id=?", (suppression["decision_id"],)).fetchone()[0] == "human"
    assert conn.execute("SELECT count(*) FROM sa_article_review_decisions WHERE decision_id=?", (first.decision_ids[0],)).fetchone()[0] == 1


def test_human_accept_rejects_partially_missing_evidence_closure(case):
    first = apply(case, **journal(case, event=True))
    conn = case[0]
    conn.execute("DELETE FROM sa_article_review_refs WHERE owner_type='decision' AND owner_id=? AND digest=("
                 "SELECT min(digest) FROM sa_article_review_refs WHERE owner_type='decision' AND owner_id=?)",
                 (first.decision_ids[0], first.decision_ids[0]))
    conn.commit()
    before = dump(conn)
    with pytest.raises(ValueError, match="closure|reference|evidence"):
        accept_link(conn, lineage_id=70, role="entry", event_anchor_date="2026-10-15",
                    article_id="a000", link_source="user", evidence_codes=[])
    assert dump(conn) == before


def test_background_rejection_does_not_suppress_independent_stock_support(case):
    apply(case, **journal(case, kind="background"))
    conn = case[0]
    row = dict(conn.execute("SELECT * FROM sa_article_background_relations").fetchone())
    human(case, "reject_relationship", background=(row["relation_id"],),
          decision_ids=(row["model_decision_id"],), tier="background", role=None, subtype=None)
    assert conn.execute("SELECT revoked_at FROM sa_article_background_relations").fetchone()[0]
    assert conn.execute("SELECT blocks_stock_promotion FROM sa_article_review_suppressions").fetchone()[0] == 0
    assert apply(case, **journal(case)).status == "applied"


def test_unbound_current_trim_replay_does_not_allocate_identity(tmp_path):
    from tests.sa_period_article_fixtures import create_case
    from tests.test_sa_trim_review import accept_trim
    conn, _ = create_case(tmp_path / "unbound-trim.db")
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 14
        first = accept_trim(conn)
        before = dump(conn)
        assert accept_trim(conn)["link_id"] == first["link_id"]
        assert dump(conn) == before
        assert conn.execute("SELECT count(*) FROM sa_article_review_identity").fetchone()[0] == 0
    finally:
        conn.close()


def test_apply_prepares_assets_outside_single_write_transaction(case, monkeypatch):
    args = journal(case)
    conn, store, _ = case
    read = store.assets.read_blob
    def read_without_write_lock(sha):
        assert not conn.in_transaction
        return read(sha)
    monkeypatch.setattr(store.assets, "read_blob", read_without_write_lock)
    statements = []
    conn.set_trace_callback(statements.append)
    apply(case, **args)
    assert sum(s == "BEGIN IMMEDIATE" for s in statements) == 1
    assert sum(s == "COMMIT" for s in statements) == 1


def test_explicit_human_action_still_requires_an_admitted_event_role(case):
    before = dump(case[0])
    with pytest.raises(ValueError, match="admitted|event|role"):
        human(case, "reject_relationship", role="exit", subtype="full_exit")
    assert dump(case[0]) == before


@pytest.mark.parametrize("kind", ["background", "substantive_update", "suppression"])
def test_inactive_history_does_not_grant_or_quarantine_current_authority(case, kind):
    conn = case[0]
    if kind == "suppression":
        human(case, "reject_relationship")
    else:
        receipt = apply(case, **journal(case, kind=kind))
        if kind == "background":
            human(case, "revoke_background", background=(receipt.background_relation_ids[0].relation_id,), decision_ids=receipt.decision_ids)
        else:
            human(case, "reject_relationship", stock=(receipt.stock_link_ids[0].link_id,), decision_ids=receipt.decision_ids)
    conn.execute("UPDATE sa_article_review_suppressions SET released_at=?", (AT.isoformat(),))
    conn.commit()
    renamed = rename_period(case)
    authority = api().read_relationship_authority(conn, period_id=renamed.period_id)
    assert authority.history
    assert not authority.stock_links and not authority.background_relations and not authority.suppressions


def test_explicit_human_stock_retirement_resolves_identity_quarantine(case):
    first = apply(case, **journal(case))
    renamed = rename_period(case)
    conn, store, _ = case
    human((conn, store, renamed), "reject_relationship", stock=(first.stock_link_ids[0].link_id,), decision_ids=first.decision_ids)
    authority = api().read_relationship_authority(conn, period_id=renamed.period_id)
    assert not authority.stock_links and authority.history
    assert authority.suppressions


def test_explicit_human_background_retirement_resolves_identity_quarantine(case):
    receipt = apply(case, **journal(case, kind="background"))
    renamed = rename_period(case)
    conn, store, _ = case
    before = dict(conn.execute("SELECT * FROM sa_article_background_relations").fetchone())
    human((conn, store, renamed), "revoke_background", background=(receipt.background_relation_ids[0].relation_id,),
          decision_ids=receipt.decision_ids)
    after = dict(conn.execute("SELECT * FROM sa_article_background_relations").fetchone())
    assert after == dict(before, revoked_at=AT.isoformat())
    authority = api().read_relationship_authority(conn, period_id=renamed.period_id)
    assert not authority.background_relations and authority.history
    args = journal((conn, store, renamed), kind="background")
    assert args["decision"].relations[0].eligibility.outcome == "exception"


def test_retired_background_does_not_quarantine_new_identity_review(case):
    receipt = apply(case, **journal(case, kind="background"))
    human(case, "revoke_background", background=(receipt.background_relation_ids[0].relation_id,), decision_ids=receipt.decision_ids)
    conn = case[0]
    conn.execute("UPDATE sa_article_review_suppressions SET released_at=?", (AT.isoformat(),))
    conn.commit()
    renamed = rename_period(case)
    conn.execute("BEGIN")
    packet = freeze_review_input(conn, scope=ReviewScope(mode="articles", article_ids=("a000",), targets=(renamed,)),
                                 profile_id=PROFILE, source_store_id=SOURCE)
    assert packet.background_relations[0].data["identity_id"] == "QXAT"
    conn.rollback()
    assert apply((conn, case[1], renamed), **journal((conn, case[1], renamed), kind="background")).status == "applied"


def test_human_event_selection_cannot_override_its_real_anchor(case):
    first = apply(case, **journal(case, event=True))
    before = dump(case[0])
    with pytest.raises(ValueError, match="event|anchor|target"):
        human(case, "accept_proposal", stock=(first.stock_link_ids[0].link_id,), decision_ids=first.decision_ids,
              role="entry", subtype="entry", event_id=EventKey(lineage_id=70, period_id=case[2].period_id,
              role="entry", event_anchor_date="2026-10-15").event_id, event_anchor_date="2026-10-15", lineage_id=80)
    assert dump(case[0]) == before


def test_qxab_223_superseding_117_rejections_and_manual_focus_are_untouched(tmp_path):
    from tests.sa_period_article_fixtures import create_case
    path = tmp_path / "qxab.db"
    conn, projection = create_case(path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        bind_review_identity(conn, profile_id=PROFILE, source_store_id=SOURCE, approval=approval())
        conn.execute("UPDATE sa_pick_article_links SET revoked_at=? WHERE link_id=117", (AT.isoformat(),))
        link(conn, 2, "9500121", "update", "2026-01-20", source="user", link_id=223)
        conn.execute("UPDATE sa_pick_article_links SET supersedes_link_id=117 WHERE link_id=223")
        conn.execute("INSERT INTO sa_pick_article_decisions(lineage_id,article_id,role,event_anchor_date,decision,reason_code,decided_at) "
                     "VALUES (2,'9500121','entry','2023-02-01','rejected','human',?)", (AT.isoformat(),))
        body = "QXAB revenue and valuation support the investment thesis. " * 12
        capture = dict(schema_version=1, extractor_version=2, links=dict(observed=0, retained=0),
                       images=dict(observed=0, retained=0), unsupported_embeds=0)
        conn.execute("UPDATE sa_articles SET body_markdown=?,body_capture_json=? WHERE article_id='9500121'",
                     (body, encode_capture(body, capture)))
        conn.commit()
        pid = next(p for p, value in projection.periods.items() if value["security_key"] == "QXAB")
        target = ResearchTarget(level="stock", target_key="QXAB", identity_id="QXAB", period_id=pid)
        store = ReviewStore(path, ReviewAssets(tmp_path / "assets" / PROFILE, PROFILE))
        local = (conn, store, target)
        human(local, "set_focus", article_id=None)
        args = journal(local, article_id="9500121", selected=(223,), correction=True, event=False)
        before = dump(conn)
        with pytest.raises(ValueError, match="relationship_protected_selection"):
            apply(local, **args)
        assert dump(conn) == before
        assert conn.execute("SELECT revoked_at,supersedes_link_id,link_source FROM sa_pick_article_links WHERE link_id=223").fetchone()[:] == (None, 117, "user")
    finally:
        conn.close()


def test_comment_and_observation_clock_churn_does_not_invalidate_review(case):
    args = journal(case)
    case[0].execute("UPDATE sa_articles SET comments_count=99,detail_fetched_at='later'")
    case[0].commit()
    assert apply(case, **args).status == "applied"


@pytest.mark.parametrize("human_accepted", [False, True])
def test_legacy_same_link_accept_fails_closed_after_identity_change(case, human_accepted):
    apply(case, **journal(case, event=True))
    fields = dict(lineage_id=70, role="entry", event_anchor_date="2026-10-15",
                  article_id="a000", link_source="user", evidence_codes=[])
    if human_accepted:
        accept_link(case[0], **fields)
    renamed = rename_period(case)
    with pytest.raises(ValueError, match="identity|admitted|provenance"):
        api().read_relationship_authority(case[0], period_id=renamed.period_id)
    before = dump(case[0])
    with pytest.raises(ValueError, match="identity|admitted|provenance"):
        accept_link(case[0], **fields)
    assert dump(case[0]) == before and not case[0].in_transaction


@pytest.mark.parametrize("human_accepted", [False, True])
def test_retired_stock_history_is_not_current_identity_authority(case, human_accepted):
    conn, store, _ = case
    first = apply(case, **journal(case))
    lid = first.stock_link_ids[0].link_id
    if human_accepted:
        human(case, "accept_proposal", stock=(lid,), decision_ids=first.decision_ids)
    authority = read_link_authority(conn, link_id=lid)
    decisions = tuple(d for d in (authority.model_decision_id, authority.human_decision_id) if d)
    human(case, "reject_relationship", stock=(lid,), decision_ids=decisions)
    conn.execute("UPDATE sa_article_review_suppressions SET released_at=?", (AT.isoformat(),))
    conn.commit()
    historical = dict(conn.execute("SELECT * FROM sa_pick_article_links WHERE link_id=?", (lid,)).fetchone())
    provenance = dict(conn.execute("SELECT * FROM sa_article_link_provenance WHERE link_id=?", (lid,)).fetchone())
    renamed = rename_period(case)
    current = api().read_relationship_authority(conn, period_id=renamed.period_id)
    assert current.history and not current.stock_links and not current.suppressions
    updated = (conn, store, renamed)
    args = journal(updated)
    assert args["decision"].relations[0].eligibility.outcome == "auto_eligible"
    assert apply(updated, **args).status == "applied"
    assert dict(conn.execute("SELECT * FROM sa_pick_article_links WHERE link_id=?", (lid,)).fetchone()) == historical
    assert dict(conn.execute("SELECT * FROM sa_article_link_provenance WHERE link_id=?", (lid,)).fetchone()) == provenance


@pytest.fixture
def multilineage_case(tmp_path, monkeypatch):
    create = create_review_case

    def admitted(path, **kwargs):
        kwargs["holding_rows"] = (
            pick(69, "OLD", "2020-01-01", "closed", "2021-01-01", None, security="QXAT"),
            pick(70, "QXAT", "2026-10-15", weight="50"),
            pick(71, "LOCAL", "2026-10-15", "closed", "2026-10-15", None, security="QXAT"),
            pick(80, "OTHER", "2026-10-15", weight="50"),
        )
        return create(path, **kwargs)

    monkeypatch.setattr(__name__ + ".create_review_case", admitted)
    yield from _make_case(tmp_path, version=13)


@pytest.mark.parametrize("existing_lineage", [70, 71])
@pytest.mark.parametrize("anchor", [None, ""])
def test_legacy_non_event_link_requires_explicit_conversion(multilineage_case, existing_lineage, anchor):
    conn, _, target = multilineage_case
    members = {r[0] for r in conn.execute(
        "SELECT lineage_id FROM sa_holding_period_members WHERE period_id=?", (target.period_id,))}
    assert {70, 71} <= members and 69 not in members and 80 not in members
    original = link(conn, existing_lineage, "a000", "update", anchor)
    conn.commit()
    before = active(conn)
    args = journal(multilineage_case, event=False)
    retained = dump(conn)
    with pytest.raises(ValueError, match="relationship_analysis_schema_required"):
        apply(multilineage_case, **args)
    assert active(conn) == before
    assert dump(conn) == retained
    assert not conn.execute("SELECT 1 FROM sa_article_link_provenance").fetchone()


def test_non_event_reuse_does_not_delete_preexisting_member_duplicates(multilineage_case):
    conn = multilineage_case[0]
    first = link(conn, 71, "a000", "update", None)
    link(conn, 70, "a000", "update", None)
    conn.commit()
    before = active(conn)
    with pytest.raises(ValueError, match="relationship_analysis_schema_required"):
        apply(multilineage_case, **journal(multilineage_case, event=False))
    assert active(conn) == before


@pytest.mark.parametrize("lineage,anchor,retired", [
    (69, None, False), (80, None, False), (71, "2026-10-15", False), (71, None, True),
])
def test_non_event_reuse_does_not_cross_period_anchor_or_revocation(multilineage_case, lineage, anchor, retired):
    conn = multilineage_case[0]
    old = link(conn, lineage, "a000", "update", anchor)
    if retired:
        conn.execute("UPDATE sa_pick_article_links SET revoked_at=? WHERE link_id=?", (AT.isoformat(), old))
    conn.commit()
    before = dict(conn.execute("SELECT * FROM sa_pick_article_links WHERE link_id=?", (old,)).fetchone())
    with pytest.raises(ValueError, match="relationship_analysis_schema_required"):
        apply(multilineage_case, **journal(multilineage_case, event=False))
    assert dict(conn.execute("SELECT * FROM sa_pick_article_links WHERE link_id=?", (old,)).fetchone()) == before
    assert conn.execute("SELECT COUNT(*) FROM sa_pick_article_links").fetchone()[0] == 1


@pytest.mark.parametrize("role,lineage,anchor", [
    ("entry", 71, "2026-10-15"),
    ("update", 70, "2026-10-15"),
    ("update", 71, "2026-10-14"),
    ("update", 71, None),
])
def test_event_reuse_keeps_its_exact_tranche_and_anchor(multilineage_case, role, lineage, anchor):
    conn, _, target = multilineage_case
    old = link(conn, lineage, "a000", role, anchor)
    conn.commit()
    before = dict(conn.execute("SELECT * FROM sa_pick_article_links WHERE link_id=?", (old,)).fetchone())
    event = EventKey(lineage_id=70 if role == "entry" else 71, period_id=target.period_id,
                     role=role, event_anchor_date="2026-10-15")
    receipt = apply(multilineage_case, **journal(multilineage_case, event=event))
    assert receipt.status == "applied" and receipt.stock_link_ids[0].link_id != old
    assert dict(conn.execute("SELECT * FROM sa_pick_article_links WHERE link_id=?", (old,)).fetchone()) == before
    new = conn.execute("SELECT * FROM sa_pick_article_links WHERE link_id=?", (receipt.stock_link_ids[0].link_id,)).fetchone()
    assert (new["lineage_id"], new["event_anchor_date"]) == (event.lineage_id, event.event_anchor_date)


def test_reused_model_binding_and_provenance_survive_new_lower_member(tmp_path, monkeypatch):
    from tests.test_sa_holding_period_store import seed_lineages

    rows = (pick(71, "QXAT", "2026-10-15", weight="50"), pick(80, "OTHER", "2026-10-15", weight="50"))
    create = create_review_case

    def admitted(path, **kwargs):
        return create(path, **dict(kwargs, holding_rows=rows))

    monkeypatch.setattr(__name__ + ".create_review_case", admitted)
    fixture = _make_case(tmp_path, version=13)
    local = next(fixture)
    try:
        conn = local[0]
        event = EventKey(lineage_id=71, period_id=local[2].period_id, role="entry", event_anchor_date="2026-10-15")
        first = apply(local, **journal(local, event=event))
        before = active(conn)
        sidecar = dict(conn.execute("SELECT * FROM sa_article_link_provenance").fetchone())
        original = dict(conn.execute("SELECT * FROM sa_article_review_decisions WHERE decision_id=?", (first.decision_ids[0],)).fetchone())
        previous = load_projection(conn)
        extended = (*rows, pick(70, "LOCAL", "2026-10-15", "closed", "2026-10-15", None, security="QXAT"))
        seed_lineages(conn, extended)
        transition = plan_period_transition(previous, pair(extended, pair_id="new-member", now=AT), extended, identity(extended), now=AT)
        assert transition.status == "admitted"
        conn.execute("BEGIN IMMEDIATE")
        apply_period_transition(conn, transition, expected_revision=previous.semantic_revision)
        conn.commit()
        second = apply(local, **journal(local, event=event))
        assert second.status == "reused" and second.stock_link_ids == first.stock_link_ids
        assert active(conn) == before
        assert dict(conn.execute("SELECT * FROM sa_article_link_provenance").fetchone()) == sidecar
        assert dict(conn.execute("SELECT * FROM sa_article_review_decisions WHERE decision_id=?", (first.decision_ids[0],)).fetchone()) == original
        output = json.loads(conn.execute("SELECT output_json FROM sa_article_review_decisions WHERE decision_id=?", (second.decision_ids[0],)).fetchone()[0])
        assert output["stock_bindings"] == json.loads(original["output_json"])["stock_bindings"]
        assert api().read_relationship_authority(conn, period_id=local[2].period_id).stock_links[0].data == before[0]
    finally:
        fixture.close()
