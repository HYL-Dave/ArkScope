"""Independent frozen write slots remain independently finalizable."""

import asyncio
import json

import pytest

from src.sa import article_review_groups as groups
from src.sa.article_body_capture import encode_capture
from src.sa.article_review_assets import ReviewAssets
from src.sa.article_review_batches import comparison_units
from src.sa.article_review_evidence import ResearchTarget, ReviewScope
from src.sa.article_review_fingerprints import _project
from src.sa.article_review_route import resolve_review_route
from src.sa.article_review_schema import bind_review_identity
from src.sa.article_review_store import ReviewStore
from tests.sa_article_review_fixtures import create_review_case, deploy_v14
from tests.sa_holding_period_fixtures import pick
from tests.sa_period_article_fixtures import link
from tests.test_sa_article_review_batches import policy, preview
from tests.test_sa_article_review_executor import setup
from tests.test_sa_article_review_route import context, private_config
from tests.test_sa_article_review_schema import approval
from tests.test_sa_article_review_store import PROFILE, SOURCE


@pytest.fixture
def independent_case(tmp_path):
    path = tmp_path / "independent.db"
    body = "QXAT and QXAB revenue and valuation support the thesis. " * 12
    conn, projection = create_review_case(path, candidate_count=2, holding_rows=(
        pick(70, "QXAT", "2026-10-15", weight="50"), pick(71, "QXAB", "2026-10-15", weight="50")))
    deploy_v14(conn)
    conn.execute("BEGIN IMMEDIATE")
    bind_review_identity(conn, profile_id=PROFILE, source_store_id=SOURCE, approval=approval())
    capture = dict(schema_version=1, extractor_version=2, links=dict(observed=0, retained=0),
                   images=dict(observed=0, retained=0), unsupported_embeds=0)
    conn.execute("UPDATE sa_articles SET body_markdown=?,body_capture_json=?", (body, encode_capture(body, capture)))
    periods = {p["security_key"]: pid for pid, p in projection.periods.items()}
    links = (link(conn, 70, "a000", None, None, period_id=periods["QXAT"]),
             link(conn, 71, "a001", None, None, period_id=periods["QXAB"]))
    conn.commit()
    targets = tuple(ResearchTarget(level="stock", target_key=p["security_key"],
        identity_id=p["security_key"], period_id=pid) for pid, p in sorted(projection.periods.items()))
    scope = ReviewScope(mode="links", link_ids=tuple(map(str, links)), targets=targets)
    store = ReviewStore(path, ReviewAssets(tmp_path / "assets" / PROFILE, PROFILE))
    ctx = context(tmp_path)
    try:
        yield conn, store, resolve_review_route(**ctx), scope, ctx
    finally:
        conn.close()


def test_each_selected_link_has_only_its_own_frozen_write_slots(independent_case):
    packet = preview(independent_case).packet
    keys = {uid: groups.potential_conflict_keys(packet, uid) for uid in comparison_units(packet)}
    assert len(keys) == 2
    assert groups.conflict_groups(keys) == tuple(sorted((uid,) for uid in keys))
    for uid, slots in keys.items():
        context, articles = _project(packet, uid)
        selected = next(link for link in packet.stock_links if link.article_id == articles[0].article_id)
        assert {slot for slot in slots if slot.startswith("stock:")} == {"stock:" + selected.link_id}
        assert {p["period_id"] for p in context["periods"]} == {selected.period_id}
        assert len(context["targets"]) == 1


def test_links_sharing_article_but_not_target_do_not_import_neighbor_selection(independent_case):
    conn = independent_case[0]
    conn.execute("UPDATE sa_pick_article_links SET article_id='a000'")
    conn.commit()
    packet = preview(independent_case).packet
    keys = {uid: groups.potential_conflict_keys(packet, uid) for uid in comparison_units(packet)}
    assert groups.conflict_groups(keys) == tuple(sorted((uid,) for uid in keys))
    assert all(len([k for k in values if k.startswith("stock:")]) == 1 for values in keys.values())


def test_split_nonstock_targets_do_not_drift_after_neighbor_background_write(independent_case):
    extra = tuple(ResearchTarget(level="market", target_key=key) for key in ("US", "EU"))
    scope = ReviewScope(mode="articles", article_ids=("a000",), targets=(*independent_case[3].targets, *extra))
    executor, fake, bid = setup(independent_case, scope=scope, kind="background")
    _targeted_transport(fake)
    state = asyncio.run(executor.run(bid))
    assert state["state"] == "completed", state
    assert len(state["receipts"]) == 4
    assert independent_case[0].execute("SELECT count(*) FROM sa_article_background_relations").fetchone()[0] == 4


def test_multi_stock_articles_compare_per_target_without_repeating_dossier_reads(independent_case):
    scope = ReviewScope(mode="articles", article_ids=("a000", "a001"), targets=independent_case[3].targets)
    pre = preview(independent_case, scope)
    assert pre.article_calls == 2
    assert pre.comparison_calls == 4
    keys = {uid: groups.potential_conflict_keys(pre.packet, uid) for uid in comparison_units(pre.packet)}
    grouped = groups.conflict_groups(keys)
    assert sorted(map(len, grouped)) == [2, 2]
    for group in grouped:
        assert len({t["identity_id"] for uid in group for t in _project(pre.packet, uid)[0]["targets"]}) == 1


def test_expanded_target_units_still_obey_preflight_unit_bound(independent_case):
    scope = ReviewScope(mode="articles", article_ids=("a000", "a001"), targets=independent_case[3].targets,
                        max_decision_units=3)
    with pytest.raises(ValueError, match="sa_review_decision_unit_bound"):
        preview(independent_case, scope)


def test_same_stock_target_stays_atomic_across_articles(independent_case):
    scope = ReviewScope(mode="articles", article_ids=("a000", "a001"), targets=(independent_case[3].targets[0],))
    packet = preview(independent_case, scope).packet
    keys = {uid: groups.potential_conflict_keys(packet, uid) for uid in comparison_units(packet)}
    assert groups.conflict_groups(keys) == (tuple(sorted(keys)),)


def test_multi_target_pending_plan_remains_in_article_removal_closure(independent_case):
    from src.sa.article_review_retention import article_review_reference_closure
    from tests.test_sa_article_review_batches import start
    scope = ReviewScope(mode="articles", article_ids=("a000", "a001"), targets=independent_case[3].targets)
    pre = preview(independent_case, scope)
    batch = start(independent_case, pre)
    closure = article_review_reference_closure(independent_case[0], article_ids=("a000",))
    retained = {u["unit_id"] for u in closure["records"]["sa_article_review_units"] if u["batch_id"] == batch["batch_id"]}
    expected = {uid for uid in comparison_units(pre.packet) if "a000" in {a.article_id for a in _project(pre.packet, uid)[1]}}
    assert expected <= retained


def _targeted_transport(fake):
    original = fake.run
    async def run(**kwargs):
        response = await original(**kwargs)
        request = kwargs["request"]
        if request["stage"] == "comparison":
            payload = json.loads(request["content"][0]["text"])
            value = json.loads(response.raw_json)
            value["relations"][0]["target"] = payload["context"]["targets"][0]
            response = response.model_copy(update={"raw_json": json.dumps(value)})
        return response
    fake.run = run
