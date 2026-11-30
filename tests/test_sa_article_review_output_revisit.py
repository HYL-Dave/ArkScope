"""Large retained host context stays bounded without enlarging model limits."""

import asyncio
from hashlib import sha256

import pytest

from src.sa import article_review_batches as batches
from src.sa import article_review_executor as execution
from src.sa import article_review_promotion as promotion
from src.sa import article_review_reader as reader
from src.sa import article_review_store as journal
from src.sa.article_body_capture import encode_capture
from src.sa.article_review_decisions import MAX_RESULT_BYTES
from src.sa.article_review_dossiers import MAX_DOSSIER_BYTES
from src.sa.article_review_evidence import ResearchTarget, ReviewScope
from src.sa.article_review_route import resolve_review_route
from src.sa.article_review_schema import RECEIPT_RECORD_BYTES, RESULT_RECORD_BYTES
from tests.test_sa_article_review_batches import batch_case, policy, preview, private_config, start
from tests.test_sa_article_review_output_journal import encoded, large_setup
from tests.test_sa_article_review_store import AT


MIB = 1048576
HOST_LIMIT = 200 * MIB


def host_limit():
    value = getattr(journal, "HOST_RECORD_BYTES", None)
    assert value == HOST_LIMIT, "missing separate bounded host-record allowance"
    return value


def test_fresh_review_after_large_applied_answer_preserves_context_and_budgets(
        batch_case, monkeypatch):
    conn, store, initial_route, scope, ctx = batch_case
    initial_limits = initial_route.receipt.limits.model_dump(mode="json")
    ctx["admission_records"][0]["limits"]["max_context_bytes"] = 16 * MIB
    route = resolve_review_route(**ctx)
    assert route.receipt.limits.model_dump(mode="json") == {
        **initial_limits, "max_context_bytes": 16 * MIB}
    batch_case = (conn, store, route, scope, ctx)
    route_before = route.model_dump(mode="json")
    executor, fake, original_bid, sizes = large_setup(batch_case, monkeypatch)
    original = asyncio.run(executor.run(original_bid))
    assert original["state"] == "completed" and not original["errors"]
    assert sizes == [MIB]
    assert len(encoded(original["receipts"][0])) > 2 * MIB
    previous_rows = [dict(row) for row in conn.execute(
        "SELECT * FROM sa_article_background_relations ORDER BY relation_id")]
    assert len(previous_rows) == 100
    calls_before = tuple(fake.calls)
    before = list(conn.iterdump())

    # This is a new preflight, not a replay of the completed execution.
    fresh = preview(batch_case, fake.packet.scope)
    assert 2 * MIB < len(encoded(fresh.packet.model_dump(mode="json"))) < HOST_LIMIT
    assert len(fresh.packet.background_relations) == 100
    assert fresh.packet.owner_decisions
    assert fresh.route == route_before
    assert (fresh.article_calls, fresh.comparison_calls) == (0, 1)
    assert tuple(fake.calls) == calls_before and list(conn.iterdump()) == before

    approved = policy()
    started = start(batch_case, fresh, request_id="fresh-large-review", selected_policy=approved)
    bid = started["batch_id"]
    assert bid != original_bid
    root = batches.load_batch_input(store, bid)
    assert root["preflight"]["packet"] == fresh.packet.model_dump(mode="json")
    assert root["policy"] == approved.model_dump(mode="json")
    assert start(batch_case, fresh, request_id="fresh-large-review", selected_policy=approved) == started
    fake.packet = fresh.packet

    completed = asyncio.run(executor.run(bid))
    assert completed["state"] == "completed"

    assert not completed["errors"] and len(completed["receipts"]) == 1
    assert initial_limits["max_context_bytes"] < completed["usage"]["input_bytes"] <= 16 * MIB
    receipt = completed["receipts"][0]
    assert receipt["status"] == "reused" and len(receipt["background_relation_ids"]) == 100
    assert not receipt["before"] and not receipt["after"]
    assert tuple(fake.calls) == (*calls_before, "comparison") and sizes == [MIB, MIB]
    assert [dict(row) for row in conn.execute(
        "SELECT * FROM sa_article_background_relations ORDER BY relation_id")] == previous_rows
    comparison_step = next(step for key, step in completed["steps"].items() if key.startswith("comparison:"))
    _, unit, frozen = store._unit_context(comparison_step["batch_id"], receipt["unit_id"])
    assert 2 * MIB < len(store.assets.read_blob(frozen.input.digest)) < HOST_LIMIT
    manifest = promotion.build_audit_manifest(store, batch_id=bid)
    assert len(manifest.units) == 1 and manifest.units[0].receipt.receipt_id == receipt["receipt_id"]
    page = reader.read_review(store.db_path, batch_id=bid, limit=1, assets=store.assets)
    assert page["status"] == "ok" and page["rows"][0]["state"] == "applied"
    evidence = reader.read_review_evidence(store.db_path, decision_id=unit["dispatch_id"],
        limit=1, text_limit=30, assets=store.assets)
    assert evidence["status"] == "ok" and evidence["rows"]
    assert len(encoded(page)) <= 7744 and len(encoded(evidence)) <= 7744
    assert route.model_dump(mode="json") == route_before
    assert batches.load_batch_input(store, bid)["policy"] == approved.model_dump(mode="json")


def test_host_allowance_does_not_enlarge_other_record_or_answer_limits():
    assert host_limit() == HOST_LIMIT
    assert RESULT_RECORD_BYTES == 200 * MIB
    assert RECEIPT_RECORD_BYTES == HOST_LIMIT
    assert MAX_RESULT_BYTES == MAX_DOSSIER_BYTES == 100 * MIB
    from src.sa.article_review_execution_state import STATE_BYTES, state_forecast
    assert execution._CHECKPOINT_BYTES == STATE_BYTES == 16 * MIB
    assert state_forecast(200, 600) <= STATE_BYTES
    with pytest.raises(ValueError, match="^review_execution_state_capacity$"):
        state_forecast(300, 900)
    value = {"payload": "x" * (2 * MIB)}
    assert journal._load(journal._bytes(value)) == value
    with pytest.raises(ValueError, match="^review_record_too_large$"):
        journal._bytes(value, max_bytes=2 * MIB)
    with pytest.raises(ValueError, match="^review_record_too_large$"):
        journal._load(encoded(value), max_bytes=2 * MIB)


def test_http_large_preflight_start_replay_keeps_hash_binding_without_reawakening(batch_case, monkeypatch):
    from tests.test_sa_article_review_routes import HEADERS, client_for, preflight, start_body

    conn, store = batch_case[:2]
    executor, fake, original_bid, _ = large_setup(batch_case, monkeypatch)
    report = asyncio.run(executor.run(original_bid))
    assert report["state"] == "completed" and not report["errors"]
    calls = tuple(fake.calls)
    with client_for(batch_case) as (client, service, idle):
        pre = preflight(client, batch_case, scope=fake.packet.scope.model_dump(mode="json"))
        assert pre.status_code == 200
        body = start_body(pre.json())
        first = client.post("/sa/article-review/batches", headers=HEADERS, json=body)
        assert first.status_code == 200
        bid = first.json()["batch_id"]
        assert bid != original_bid
        assert len(encoded(batches.load_batch_input(store, bid)["preflight"])) > 2 * MIB
        before = list(conn.iterdump())
        replay = client.post("/sa/article-review/batches", headers=HEADERS, json=body)
        assert replay.status_code == 200 and replay.json() == first.json()
        assert idle.calls == [("run", bid)] and list(conn.iterdump()) == before
        for changed in ({**body, "preflight_id": "0" * 64},
                        {**body, "policy": policy(max_calls=17).model_dump(mode="json")}):
            rejected = client.post("/sa/article-review/batches", headers=HEADERS, json=changed)
            assert rejected.status_code == 409
        assert list(conn.iterdump()) == before and idle.calls == [("run", bid)]

    with client_for(batch_case) as (client, service, idle):
        assert not service.preflights and not service.tasks

        def forbidden():
            raise AssertionError("stored start replay resolved a model route")

        service.route_loader = forbidden
        before = list(conn.iterdump())
        replay = client.post("/sa/article-review/batches", headers=HEADERS, json=body)
        assert replay.status_code == 200 and replay.json() == first.json()
        assert not idle.calls and list(conn.iterdump()) == before
    assert tuple(fake.calls) == calls


@pytest.mark.parametrize("kind", ["input", "output", "dossier"])
def test_host_and_answer_blobs_both_allow_more_than_old_two_mib(batch_case, kind):
    value = {"payload": "x" * (2 * MIB)}
    store = batch_case[1]
    ref = execution._blob(store, value, kind)
    assert ref.kind == kind and store.assets.read_blob(ref.digest) == encoded(value)


def test_host_input_blob_exact_bound_and_one_more_byte(batch_case, monkeypatch):
    limit = host_limit()
    value = {"payload": "x" * (limit - len(encoded({"payload": ""})))}
    published = []

    def publish(data):
        published.append(len(data))
        return sha256(data).hexdigest()

    monkeypatch.setattr(batch_case[1].assets, "put_blob", publish)
    execution._blob(batch_case[1], value, "input")
    assert published == [limit]
    value["payload"] += "x"
    with pytest.raises(ValueError, match="^review_record_too_large$"):
        execution._blob(batch_case[1], value, "input")
    assert published == [limit]


@pytest.mark.parametrize("extra", [0, 1])
def test_root_loader_checks_full_host_blob_bytes(batch_case, extra):
    conn, store = batch_case[:2]
    original = start(batch_case, preview(batch_case))
    root = batches.load_batch_input(store, original["batch_id"])
    payload = encoded(root)
    # Legal trailing JSON whitespace keeps the original typed payload intact.
    payload += b" " * (HOST_LIMIT + extra - len(payload))
    ref = journal.ObjectRef(digest=store.assets.put_blob(payload), kind="input")
    saved = conn.execute("SELECT * FROM sa_article_review_batches WHERE batch_id=?",
                         (original["batch_id"],)).fetchone()
    manifest = store._manifest(saved)
    manifest = manifest.model_copy(update={"units": tuple(
        unit.model_copy(update={"input": ref}) for unit in manifest.units)}).model_dump(mode="json")
    authorization = journal.BatchAuthorization(**store.identity.model_dump(), operation="start_review",
        actor="operator", approved_at=AT.isoformat(), manifest_sha256=sha256(encoded(manifest)).hexdigest(),
        approved=True).model_dump(mode="json")
    padded = store.create_batch(request_id="padded-host-root", manifest=manifest, authorization=authorization)
    before = list(conn.iterdump())
    if extra:
        with pytest.raises(ValueError, match="^review_record_too_large$"):
            batches.load_batch_input(store, padded["batch_id"])
    else:
        assert batches.load_batch_input(store, padded["batch_id"]) == root
    assert list(conn.iterdump()) == before


def test_oversized_fresh_host_packet_is_rejected_before_publication(batch_case, monkeypatch):
    conn, store = batch_case[:2]
    body = "x" * HOST_LIMIT
    capture = dict(schema_version=1, extractor_version=2, links=dict(observed=0, retained=0),
        images=dict(observed=0, retained=0), unsupported_embeds=0)
    conn.execute("UPDATE sa_articles SET body_markdown=?,body_capture_json=? WHERE article_id='a000'",
                 (body, encode_capture(body, capture)))
    conn.commit()
    before = conn.total_changes

    def forbidden(*args, **kwargs):
        raise AssertionError("oversized preflight published host data")

    monkeypatch.setattr(store.assets, "put_blob", forbidden)
    monkeypatch.setattr(store, "create_batch", forbidden)
    scope = ReviewScope(mode="articles", article_ids=("a000",),
        targets=(ResearchTarget(level="market", target_key="market"),))
    with pytest.raises(ValueError, match="^review_record_too_large$"):
        preview(batch_case, scope)
    assert conn.total_changes == before
    assert conn.execute("SELECT COUNT(*) FROM sa_article_review_batches").fetchone()[0] == 0
