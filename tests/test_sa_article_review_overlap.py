"""Frozen conflict inputs and atomic overlap handling on disposable stores."""

import asyncio
import json
from uuid import uuid4

import pytest

from src import sa_capture_store
from src.sa import article_relationship_owner as owner
from src.sa import article_review_groups as groups
from src.sa.article_body_capture import encode_capture
from src.sa.article_review_assets import ReviewAssets
from src.sa.article_review_batches import comparison_units
from src.sa.article_review_decisions import validate_comparison
from src.sa.article_review_evidence import EventKey, ResearchTarget, ReviewScope, freeze_review_input
from src.sa.article_review_executor import ReviewExecutor
from src.sa.article_review_fingerprints import unit_id_for
from src.sa.article_review_route import resolve_review_route
from src.sa.article_review_schema import bind_review_identity
from src.sa.article_review_store import ReviewStore, _bytes, _sha
from src.sa.article_review_transport import ModelResult
from tests.sa_article_review_fixtures import create_review_case, read_snapshot, deploy_v14
from tests.sa_holding_period_fixtures import pick
from tests.sa_period_article_fixtures import link
from tests.test_sa_article_review_batches import batch_case, policy, preview, start
from tests.test_sa_article_review_decisions import relation, result
from tests.test_sa_article_review_dossiers import prepare, raw_result, request, validate
from tests.test_sa_article_review_executor import FakeTransport
from tests.test_sa_article_relationship_owner import human, journal
from tests.test_sa_article_review_route import context, private_config
from tests.test_sa_article_review_schema import approval
from tests.test_sa_article_review_store import AT, IDENTITY, PROFILE, SOURCE, PROVENANCE, USAGE, auth, encoded, obj


def potential(packet, unit_id):
    function = getattr(groups, "potential_conflict_keys", None)
    assert callable(function), "frozen comparison units need potential conflict keys"
    return function(packet, unit_id)


def article_slot(article_id, target):
    return "article-target:" + _sha(_bytes([article_id, target.model_dump(mode="json")]))


def test_unattempted_stock_unit_shares_frozen_period_and_identity(batch_case):
    target = batch_case[3].targets[0]
    scope = ReviewScope(mode="articles", article_ids=("a000", "a001"), targets=(target,))
    packet = preview(batch_case, scope).packet
    units = comparison_units(packet)
    keys = {uid: potential(packet, uid) for uid in units}
    for aid, uid in zip(scope.article_ids, units):
        assert {"identity:QXAT", "period:" + target.period_id, article_slot(aid, target)} <= set(keys[uid])
        assert keys[uid] == tuple(sorted(set(keys[uid])))
    assert groups.conflict_groups(keys) == (tuple(sorted(units)),)


def test_nonstock_frozen_slots_do_not_merge_different_articles(batch_case):
    targets = tuple(ResearchTarget(level="market", target_key=key) for key in ("US", "EU"))
    scope = ReviewScope(mode="articles", article_ids=("a000", "a001"), targets=targets)
    packet = preview(batch_case, scope).packet
    keys = {uid: potential(packet, uid) for uid in comparison_units(packet)}
    for aid in scope.article_ids:
        assert set(keys[unit_id_for("article", aid)]) == {article_slot(aid, target) for target in targets}
    assert groups.conflict_groups(keys) == tuple(sorted((uid,) for uid in keys))


def test_implicit_event_target_has_frozen_slots_without_a_result(batch_case):
    scope = batch_case[3].model_copy(update={"targets": ()})
    packet = preview(batch_case, scope).packet
    event = packet.events[0]
    keys = potential(packet, event.event_id)
    target = batch_case[3].targets[0]
    assert {"event:" + event.event_id, "period:" + target.period_id, "identity:QXAT"} <= set(keys)
    assert {article_slot(aid, target) for aid in event.candidate_article_ids} <= set(keys)


def test_potential_keys_reject_unit_outside_frozen_selection(batch_case):
    packet = preview(batch_case).packet
    with pytest.raises(ValueError, match="explicit selection"):
        potential(packet, unit_id_for("article", "a000"))


def test_frozen_identity_joins_events_in_distinct_periods(tmp_path):
    path = tmp_path / "periods.db"
    rows = (pick(69, "QXAT", "2020-01-01", "closed", "2020-02-01", None),
            pick(70, "QXAT", "2026-10-15"))
    conn, projection = create_review_case(path, holding_rows=rows)
    try:
        conn.execute("UPDATE sa_alpha_picks SET canonical_article_id='a000'")
        conn.commit()
        events = tuple(EventKey(lineage_id=lid, period_id=pid, role="entry", event_anchor_date=tranche["picked_date"])
            for pid, period in projection.periods.items() for tid in period["tranche_ids"]
            for tranche in (projection.tranches[tid],) for lid in tranche["lineage_ids"])
        assert len({e.period_id for e in events}) == 2
        scope = ReviewScope(mode="events", event_keys=events, allow_v12_fixture_state=True)
        with read_snapshot(path) as snapshot:
            packet = freeze_review_input(snapshot, scope=scope, profile_id=PROFILE, source_store_id=SOURCE)
        keys = {uid: potential(packet, uid) for uid in comparison_units(packet)}
        first, second = keys.values()
        assert set(first) & set(second) == {"identity:QXAT"}
        assert groups.conflict_groups(keys) == (tuple(sorted(keys)),)
    finally:
        conn.close()


@pytest.fixture
def overlap_case(tmp_path, request):
    anchor = getattr(request, "param", "2026-10-03")
    path = tmp_path / "overlap.db"
    rows = (pick(70, "QXAT", "2026-10-01"),
            pick(70, "QXAT", "2026-10-01", "closed", anchor, None))
    conn, projection = create_review_case(path, holding_rows=rows)
    deploy_v14(conn)
    conn.execute("BEGIN IMMEDIATE")
    bind_review_identity(conn, profile_id=PROFILE, source_store_id=SOURCE, approval=approval())
    body = "QXAT revenue and valuation support the investment thesis. " * 12
    capture = dict(schema_version=1, extractor_version=2, links=dict(observed=0, retained=0),
                   images=dict(observed=0, retained=0), unsupported_embeds=0)
    conn.execute("UPDATE sa_articles SET body_markdown=?,body_capture_json=?,published_date='2026-10-01'",
                 (body, encode_capture(body, capture)))
    conn.execute("UPDATE sa_alpha_picks SET canonical_article_id='a000'")
    conn.commit()
    pid = next(iter(projection.periods))
    target = ResearchTarget(level="stock", target_key="QXAT", identity_id="QXAT", period_id=pid)
    scope = ReviewScope(mode="events", targets=(target,), event_keys=(
        EventKey(lineage_id=70, period_id=pid, role="entry", event_anchor_date="2026-10-01"),
        EventKey(lineage_id=70, period_id=pid, role="update", event_anchor_date=anchor)))
    store = ReviewStore(path, ReviewAssets(tmp_path / "assets" / PROFILE, PROFILE))
    ctx = context(tmp_path)
    try:
        yield conn, store, resolve_review_route(**ctx), scope, ctx
    finally:
        conn.close()


def event_result(packet, event, dossiers, kind):
    selected = packet.model_copy(update={"events": (event,)})
    raw = result(selected, dossiers)
    if kind == "stock":
        return raw
    raw["relations"] = [relation(d, packet.scope.targets[0], kind=kind) for d in dossiers]
    raw["event_choice"]["selected_article_id"] = None
    for alternative in raw["event_choice"]["alternatives"]:
        alternative["assessment"] = "not_supported"
    return raw


def event_requests(case, kinds):
    packet = preview(case).packet
    store = case[1]
    dossiers, dependencies = [], []
    for article in packet.articles:
        assert not article.images
        images = prepare(article, store.assets)
        dossier = validate(raw_result(request(article, images, store.assets), article, images), article, images)
        dossiers.append(dossier)
        dependencies.extend((obj(store.assets, dossier.model_dump_json().encode(), "dossier"),
                             obj(store.assets, article.body.encode(), "body")))
    requests = []
    for event, kind in zip(packet.events, kinds):
        ds = tuple(d for d in dossiers if d.article_id in event.candidate_article_ids)
        raw = event_result(packet, event, ds, kind)
        decision = validate_comparison(raw, packet=packet, unit_id=event.event_id, dossiers=ds)
        assert decision.event_outcome in {"resolved", "resolved_contextual"}
        frozen = owner.ReviewApplyInput(operation="apply_relationships", packet=packet, unit_id=event.event_id,
            dossier_digests=tuple(r["digest"] for r in dependencies if r["kind"] == "dossier"),
            allow_additions=True, allow_corrections=bool(packet.scope.link_ids or packet.scope.background_relation_ids),
            selected_stock_link_ids=tuple(map(int, packet.scope.link_ids)),
            selected_background_relation_ids=packet.scope.background_relation_ids,
            expected_before=packet.selected_before_images)
        inp = obj(store.assets, frozen.model_dump_json().encode(), "input")
        manifest = dict(schema_version=1, **IDENTITY, units=[dict(schema_version=1,
            unit_id=event.event_id, stage="comparison", input=inp, dependencies=dependencies)])
        batch = store.create_batch(request_id=uuid4().hex, manifest=manifest, authorization=auth(manifest))
        dispatch = store.claim_dispatch(batch["batch_id"], event.event_id, expected_state="queued")
        out = obj(store.assets, decision.model_dump_json().encode(), "output")
        record = dict(schema_version=1, **IDENTITY, batch_id=batch["batch_id"], unit_id=event.event_id,
            dispatch_id=dispatch, input_sha256=inp["digest"], output_sha256=out["digest"],
            dependencies=[inp, *dependencies], provenance=PROVENANCE, outcome=None)
        store.record_result(dispatch, result_digest=store.assets.put_blob(encoded(record)), usage=USAGE, state="validated")
        requests.append(dict(decision=decision, authorization=dict(store=store, batch_id=batch["batch_id"]),
                             expected_fingerprint=decision.input_sha256, replay_key=uuid4().hex))
    return packet, tuple(requests)


def frozen_request(request):
    store = request["authorization"]["store"]
    _, _, unit = store._unit_context(request["authorization"]["batch_id"], request["decision"].unit_id)
    return owner.ReviewApplyInput.model_validate_json(store.assets.read_blob(unit.input.digest))


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("kinds", [("stock", "background"), ("stock", "unrelated"),
                                   ("background", "incidental"), ("stock", "stock")])
def test_cross_event_conflicts_rejected_before_any_writes(overlap_case, kinds, reverse):
    packet, requests = event_requests(overlap_case, kinds)
    assert len(comparison_units(packet)) == 2
    assert all(e.canonical_article_ids == e.candidate_article_ids == ("a000",) for e in packet.events)
    assert all(r.eligibility.outcome != "exception" for request in requests for r in request["decision"].relations)
    conn = overlap_case[0]
    before, changes = list(conn.iterdump()), conn.total_changes
    with pytest.raises(ValueError, match="relationship_group_conflicting_decisions"):
        owner.apply_review_group(conn, requests=requests[::-1] if reverse else requests, now=AT)
    assert list(conn.iterdump()) == before
    assert conn.total_changes == changes
    assert not conn.in_transaction


@pytest.mark.parametrize("overlap_case", ["2026-10-13"], indirect=True)
@pytest.mark.parametrize("reverse", [False, True])
def test_canonical_overlap_reuses_identical_binding_and_replays(overlap_case, reverse):
    packet, requests = event_requests(overlap_case, ("background", "background"))
    units = tuple(sorted(comparison_units(packet)))
    assert len(units) == 2
    assert {e.key.event_anchor_date for e in packet.events} == {"2026-10-01", "2026-10-13"}
    assert all(e.canonical_article_ids == e.candidate_article_ids == ("a000",) for e in packet.events)
    keys = {r["decision"].unit_id: groups.conflict_keys(r["decision"], frozen_request(r)) for r in requests}
    assert groups.conflict_groups(keys) == (units,)
    assert groups.conflict_groups(dict(reversed(tuple(keys.items())))) == (units,)
    frozen = {uid: potential(packet, uid) for uid in units}
    assert groups.conflict_groups(frozen) == (units,)
    assert all(set(keys[uid]) <= set(frozen[uid]) for uid in units)
    ordered = requests[::-1] if reverse else requests
    conn = overlap_case[0]
    receipts = owner.apply_review_group(conn, requests=ordered, now=AT)
    assert [r.status for r in receipts] == ["applied", "reused"]
    assert receipts[0].background_relation_ids == receipts[1].background_relation_ids
    assert conn.execute("SELECT COUNT(*) FROM sa_article_background_relations WHERE revoked_at IS NULL").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM sa_pick_article_links").fetchone()[0] == 0
    before = list(conn.iterdump())
    assert owner.apply_review_group(conn, requests=ordered, now=AT) == receipts
    assert owner.apply_review_group(conn, requests=ordered[::-1], now=AT) == receipts[::-1]
    assert list(conn.iterdump()) == before


def test_shared_selected_human_link_stays_protected(overlap_case):
    conn = overlap_case[0]
    lid = link(conn, 70, "a000", "entry", "2026-10-01", source="user")
    conn.commit()
    selected = (*overlap_case[:3], overlap_case[3].model_copy(update={"link_ids": (str(lid),)}), overlap_case[4])
    packet, requests = event_requests(selected, ("background", "background"))
    for uid in comparison_units(packet):
        assert "stock:" + str(lid) in potential(packet, uid)
    before = list(conn.iterdump())
    with pytest.raises(ValueError, match="relationship_protected_selection"):
        owner.apply_review_group(conn, requests=requests, now=AT)
    assert list(conn.iterdump()) == before


@pytest.mark.parametrize("reverse", [False, True])
def test_shared_selected_correction_uses_initial_group_fence(overlap_case, reverse):
    conn, store = overlap_case[:2]
    seed = (conn, store, overlap_case[3].targets[0])
    receipt = owner.apply_review_unit(conn, **journal(seed, kind="incidental"))
    rid = receipt.background_relation_ids[0].relation_id
    selected = (*overlap_case[:3], overlap_case[3].model_copy(update={"background_relation_ids": (rid,)}), overlap_case[4])
    _, requests = event_requests(selected, ("background", "background"))
    ordered = requests[::-1] if reverse else requests
    before = list(conn.iterdump())
    with store._connection() as preview_conn:
        for request in ordered:
            owner.preview_review_unit(preview_conn, **{key: value for key, value in request.items()
                                      if key != "replay_key"}, now=AT)
    assert list(conn.iterdump()) == before
    receipts = owner.apply_review_group(conn, requests=ordered, now=AT)
    assert [r.status for r in receipts] == ["applied", "reused"]
    assert receipts[0].revoked_background_relation_ids == (rid,)
    assert receipts[0].background_relation_ids == receipts[1].background_relation_ids
    assert conn.execute("SELECT count(*) FROM sa_article_background_relations WHERE revoked_at IS NULL").fetchone()[0] == 1
    assert owner.apply_review_group(conn, requests=ordered, now=AT) == receipts


def test_shared_selected_human_background_stays_protected(overlap_case):
    conn, store = overlap_case[:2]
    market_case = (conn, store, ResearchTarget(level="market", target_key="US"))
    receipt = owner.apply_review_unit(conn, **journal(market_case, kind="background"))
    human(market_case, "correct_background", background=(receipt.background_relation_ids[0].relation_id,),
          decision_ids=receipt.decision_ids, tier="incidental")
    rid = conn.execute("SELECT relation_id FROM sa_article_background_relations WHERE revoked_at IS NULL").fetchone()[0]
    selected = (*overlap_case[:3], overlap_case[3].model_copy(update={"background_relation_ids": (rid,)}), overlap_case[4])
    packet, requests = event_requests(selected, ("background", "background"))
    for request in requests:
        uid = request["decision"].unit_id
        assert "background:" + rid in potential(packet, uid)
        assert "background:" + rid in groups.conflict_keys(request["decision"], frozen_request(request))
    before = list(conn.iterdump())
    with pytest.raises(ValueError, match="relationship_protected_selection"):
        owner.apply_review_group(conn, requests=requests, now=AT)
    assert list(conn.iterdump()) == before


class EventTransport(FakeTransport):
    async def run(self, *, route, request):
        if request["stage"] == "dossier":
            return await super().run(route=route, request=request)
        payload = json.loads(request["content"][0]["text"])
        event_id = payload["context"]["event"]["event_id"]
        event = next(e for e in self.packet.events if e.event_id == event_id)
        dossiers = tuple(self.dossiers[d["article_id"]] for d in payload["dossiers"])
        self.calls.append(event_id)
        raw = event_result(self.packet, event, dossiers, "background")
        return ModelResult(schema_version=1, raw_json=json.dumps(raw),
            usage=dict(input_tokens=20, output_tokens=10, image_tokens=0, cost_usd=0.001),
            provider_request_id="overlap-fixture", refusal=False, status="completed", provenance=route.provenance)


def event_executor(case, *, selected_policy=None):
    pre = preview(case)
    assert pre.comparison_calls == 2
    batch = start(case, pre, selected_policy=selected_policy)
    fake = EventTransport(case, pre.packet)

    async def images(article, *, authorization, assets, now):
        assert not article.images
        value = prepare(article, assets).model_copy(update={"batch_id": authorization["batch_id"]})
        fake.images[article.article_id] = value
        return value

    executor = ReviewExecutor(case[1], assets=case[1].assets,
        image_preparer=images, transport=fake, clock=lambda: AT, test_only=True)
    return executor, fake, batch["batch_id"], pre.packet


def test_executor_processes_both_real_event_keys_and_replays(overlap_case):
    executor, fake, bid, packet = event_executor(overlap_case)
    report = asyncio.run(executor.run(bid))
    assert report["state"] == "completed", report
    assert set(fake.calls) == {"dossier", *(e.event_id for e in packet.events)}
    assert len(report["receipts"]) == 2
    assert sorted(r["status"] for r in report["receipts"]) == ["applied", "reused"]
    assert overlap_case[0].execute("SELECT COUNT(*) FROM sa_article_background_relations").fetchone()[0] == 1
    assert asyncio.run(executor.run(bid)) == report
    assert len(fake.calls) == 3
