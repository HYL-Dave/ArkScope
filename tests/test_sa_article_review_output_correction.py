"""Large retained correction policies keep strict approval and storage bounds."""

import asyncio
from copy import deepcopy
from types import SimpleNamespace

import pytest

from src.sa import article_review_batches as batches
from src.sa import article_review_promotion as promotion
from src.sa import article_review_reader as reader
from src.sa.article_review_evidence import ReviewScope
from src.sa.article_review_route import resolve_review_route
from src.sa.article_review_store import HOST_RECORD_BYTES
from tests.test_sa_article_review_batches import batch_case, policy, preview, private_config, start
from tests.test_sa_article_review_output_journal import encoded, large_setup
from tests.test_sa_article_review_routes import HEADERS, client_for, preflight
from tests.test_sa_article_review_store import AT


MIB = 1048576
CONTEXT_BYTES = 64 * MIB


@pytest.fixture
def correction_case(batch_case, monkeypatch):
    conn, store, initial_route, initial_scope, ctx = batch_case
    initial_limits = initial_route.receipt.limits.model_dump(mode="json")
    # Synthetic context admission isolates host serialization, not provider capacity.
    ctx["admission_records"][0]["limits"]["max_context_bytes"] = CONTEXT_BYTES
    route = resolve_review_route(**ctx)
    assert route.receipt.limits.model_dump(mode="json") == {
        **initial_limits, "max_context_bytes": CONTEXT_BYTES}
    case = (conn, store, route, initial_scope, ctx)
    executor, fake, original_bid, sizes = large_setup(case, monkeypatch)
    original = asyncio.run(executor.run(original_bid))
    assert original["state"] == "completed" and not original["errors"]
    assert sizes == [MIB]
    rows = [dict(row) for row in conn.execute(
        "SELECT * FROM sa_article_background_relations ORDER BY relation_id")]
    assert len(rows) == 100
    selected = rows[:99]
    selected_ids = tuple(row["relation_id"] for row in selected)
    scope = ReviewScope(mode="articles", article_ids=("a000",),
        background_relation_ids=selected_ids, targets=fake.packet.scope.targets)
    assert len(scope.article_ids) + len(scope.background_relation_ids) == scope.max_decision_units == 100
    case = (conn, store, route, scope, ctx)
    fresh = preview(case)
    assert (fresh.article_calls, fresh.comparison_calls) == (0, 1)
    snapshots = fresh.packet.selected_before_images
    assert {snapshot.key: snapshot.data for snapshot in snapshots} == {
        row["relation_id"]: row for row in selected}
    assert all(snapshot.table == "sa_article_background_relations" for snapshot in snapshots)
    before_images = [snapshot.model_dump(mode="json") for snapshot in snapshots]
    assert 2 * MIB < len(encoded(before_images)) < HOST_RECORD_BYTES
    approved = policy(correction_enabled=True, selected_background_relation_ids=selected_ids,
        before_images=before_images, max_input_bytes=128 * MIB)
    assert 2 * MIB < len(encoded(approved.model_dump(mode="json"))) < HOST_RECORD_BYTES
    frozen = dict(operation="review_batch", preflight=fresh.model_dump(mode="json"),
                  policy=approved.model_dump(mode="json"))
    assert len(encoded(frozen)) <= HOST_RECORD_BYTES == 200 * MIB
    fake.packet = fresh.packet
    return SimpleNamespace(case=case, conn=conn, store=store, route=route, scope=scope,
        executor=executor, fake=fake, sizes=sizes, fresh=fresh, approved=approved,
        selected=selected, selected_ids=selected_ids, calls=tuple(fake.calls))


def test_large_correction_policy_http_start_replay_and_approval_checks(correction_case):
    fixture = correction_case
    with client_for(fixture.case) as (client, service, idle):
        response = preflight(client, fixture.case)
        assert response.status_code == 200
        body = dict(request_id="large-correction-http", preflight_id=response.json()["preflight_id"],
                    policy=fixture.approved.model_dump(mode="json"))
        first = client.post("/sa/article-review/batches", headers=HEADERS, json=body)
        assert first.status_code == 200
        bid = first.json()["batch_id"]
        assert batches.load_batch_input(fixture.store, bid)["policy"] == body["policy"]
        before = list(fixture.conn.iterdump())
        replay = client.post("/sa/article-review/batches", headers=HEADERS, json=body)
        assert replay.status_code == 200 and replay.json() == first.json()
        assert idle.calls == [("run", bid)] and list(fixture.conn.iterdump()) == before

        changed = deepcopy(body)
        changed["policy"]["max_calls"] += 1
        assert client.post("/sa/article-review/batches", headers=HEADERS, json=changed).status_code == 409
        for fault in ("missing_before", "missing_selection", "disabled"):
            changed = deepcopy(body)
            changed["request_id"] = "large-correction-" + fault
            if fault == "missing_before":
                changed["policy"]["before_images"].pop()
            elif fault == "missing_selection":
                changed["policy"]["selected_background_relation_ids"].pop()
            else:
                changed["policy"]["correction_enabled"] = False
            assert client.post("/sa/article-review/batches", headers=HEADERS, json=changed).status_code == 409
        assert list(fixture.conn.iterdump()) == before and idle.calls == [("run", bid)]

    with client_for(fixture.case) as (client, service, idle):
        def forbidden():
            raise AssertionError("stored correction replay resolved a model route")

        service.route_loader = forbidden
        before = list(fixture.conn.iterdump())
        replay = client.post("/sa/article-review/batches", headers=HEADERS, json=body)
        assert replay.status_code == 200 and replay.json() == first.json()
        assert not idle.calls and not service.preflights
        assert list(fixture.conn.iterdump()) == before
    assert tuple(fixture.fake.calls) == fixture.calls


def test_large_correction_policy_prepared_reader_is_bounded_and_readonly(correction_case):
    fixture = correction_case
    started = start(fixture.case, fixture.fresh, request_id="large-correction-read",
                    selected_policy=fixture.approved)
    before = list(fixture.conn.iterdump())
    page = reader.read_review(fixture.store.db_path, batch_id=started["batch_id"],
                              limit=1, assets=fixture.store.assets)
    assert page["status"] == "ok" and page["rows"]
    assert len(encoded(page)) <= 7744
    assert list(fixture.conn.iterdump()) == before and tuple(fixture.fake.calls) == fixture.calls


def test_large_correction_policy_reaches_owner_reader_and_promotion(correction_case, monkeypatch):
    fixture = correction_case
    started = start(fixture.case, fixture.fresh, request_id="large-correction-execute",
                    selected_policy=fixture.approved)
    bid = started["batch_id"]
    original_run = fixture.fake.run
    selected_targets = {row["target_key"] for row in fixture.selected}

    async def correct_selected(*, route, request):
        response = await original_run(route=route, request=request)
        if request["stage"] == "comparison":
            raw = response.raw_value
            for relation in raw["relations"]:
                if relation["target"]["target_key"] in selected_targets:
                    relation["relationship"] = "incidental"
            assert len(encoded(raw)) == MIB
            return response.model_copy(update={"raw_json": encoded(raw).decode()})
        return response

    monkeypatch.setattr(fixture.fake, "run", correct_selected)
    completed = asyncio.run(fixture.executor.run(bid))
    assert completed["state"] == "completed"

    assert not completed["errors"] and len(completed["receipts"]) == 1
    assert completed["usage"]["input_bytes"] <= CONTEXT_BYTES < fixture.approved.max_input_bytes
    receipt = completed["receipts"][0]
    assert receipt["status"] == "applied"
    assert set(receipt["revoked_background_relation_ids"]) == set(fixture.selected_ids)
    assert len(receipt["before"]) == len(receipt["after"]) == 99
    assert 2 * MIB < len(encoded(receipt["before"])) < 16 * MIB
    assert fixture.conn.execute("SELECT COUNT(*) FROM sa_article_background_relations "
        "WHERE tier='incidental' AND revoked_at IS NULL").fetchone()[0] == 99
    assert fixture.conn.execute("SELECT COUNT(*) FROM sa_article_background_relations "
        "WHERE tier='background' AND revoked_at IS NULL").fetchone()[0] == 1
    assert tuple(fixture.fake.calls) == (*fixture.calls, "comparison") and fixture.sizes == [MIB, MIB]
    assert batches.load_batch_input(fixture.store, bid)["policy"] == fixture.approved.model_dump(mode="json")

    manifest = promotion.build_audit_manifest(fixture.store, batch_id=bid)
    assert len(manifest.units) == 1 and manifest.units[0].receipt.receipt_id == receipt["receipt_id"]
    page = reader.read_review(fixture.store.db_path, batch_id=bid, limit=1, assets=fixture.store.assets)
    assert page["status"] == "ok" and page["rows"][0]["state"] == "applied"
    assert len(encoded(page)) <= 7744
    before = list(fixture.conn.iterdump())
    assert asyncio.run(fixture.executor.run(bid)) == completed
    assert list(fixture.conn.iterdump()) == before
    assert tuple(fixture.fake.calls) == (*fixture.calls, "comparison")
