"""Real execution DAG and atomic ledgers with blocking fake inference."""

import asyncio
import json
from datetime import timedelta

import pytest

from src.model_capabilities import capability_for
from src.sa.article_review_batches import BatchPolicy
from src.sa.article_review_evidence import ReviewScope, ResearchTarget
from tests.sa_period_article_fixtures import article
from tests.test_sa_article_review_executor import setup, batch_case, private_config, policy, api


def fourth(case):
    conn = case[0]
    article(conn, "a003", "QXAT", "2026-10-15")
    conn.execute("UPDATE sa_articles SET body_markdown=(SELECT body_markdown FROM sa_articles WHERE article_id='a000'),"
        "body_capture_json=(SELECT body_capture_json FROM sa_articles WHERE article_id='a000') WHERE article_id='a003'")
    conn.commit()


def distinct_dossier_buckets(case):
    from tests.test_sa_article_review_batches import preview
    module = api()
    seen = set()
    generation = module.reuse_generation(module._route_generation(case[2], "dossier"))
    # Barrier tests need four independent leases. Select fixture titles before
    # freezing the batch; leave the production hash and lock pool unchanged.
    for item in preview(case).packet.articles:
        for suffix in range(4096):
            candidate = item.model_copy(update={"title": f"Concurrent fixture {item.article_id} {suffix}"})
            key = module._sha(module._bytes([str(case[1].db_path), candidate.model_dump(mode="json"), generation],
                                            max_bytes=module.HOST_RECORD_BYTES))
            bucket = int(key, 16) % module.DOSSIER_LOCK_BUCKETS
            if bucket not in seen:
                seen.add(bucket)
                case[0].execute("UPDATE sa_articles SET title=? WHERE article_id=?", (candidate.title, item.article_id))
                break
        else:
            raise AssertionError("could not construct independent fixture leases")
    case[0].commit()
    assert len(seen) == 4


def test_default_and_bounds_are_policy_not_model_identity():
    value = policy().model_dump()
    value.pop("api_concurrency")
    assert BatchPolicy.model_validate(value).api_concurrency == 4
    for concurrency in (0, 13, True):
        with pytest.raises(ValueError):
            BatchPolicy.model_validate(dict(value, api_concurrency=concurrency))


def test_unchanged_fresh_snapshot_skips_projection_but_changes_still_fence(batch_case, monkeypatch):
    executor, _, bid = setup(batch_case)
    from src.sa import article_review_executor as module
    root = module.load_batch_input(batch_case[1], bid)
    def forbidden(*args, **kwargs):
        raise AssertionError("identical fresh snapshot was projected again")
    original = module.decision_fingerprints
    monkeypatch.setattr(module, "decision_fingerprints", forbidden)
    executor._check(bid, root)
    monkeypatch.setattr(module, "decision_fingerprints", original)
    batch_case[0].execute("UPDATE sa_articles SET title='Changed source title' WHERE article_id='a001'")
    batch_case[0].commit()
    with pytest.raises(ValueError, match="review_sources_changed"):
        executor._check(bid, root)


def test_source_check_reads_receipts_in_one_scoped_connection(batch_case, monkeypatch):
    fourth(batch_case)
    scope = ReviewScope(mode="articles", article_ids=("a000", "a001", "a002", "a003"),
                        targets=(ResearchTarget(level="market", target_key="US"),))
    executor, _, bid = setup(batch_case, scope=scope, kind="background")
    module, store = api(), batch_case[1]
    root = module.load_batch_input(store, bid)
    packet = module.FrozenReviewInput.model_validate_json(module._bytes(root["preflight"]["packet"]))
    units = module.comparison_units(packet)
    module._change(store, bid, executor.clock(), lambda state, conn: state["steps"].update({
        "comparison:" + uid: {"batch_id": bid, "state": "queued"} for uid in units}))
    from contextlib import contextmanager
    original, connections = store._connection, []
    @contextmanager
    def counted(*args, **kwargs):
        connections.append(1)
        with original(*args, **kwargs) as conn:
            yield conn
    monkeypatch.setattr(store, "_connection", counted)
    assert store.get_receipts(tuple((bid, uid) for uid in units)) == {}
    assert len(connections) == 1
    def forbidden(*args):
        raise AssertionError("source fence opened one receipt connection per unit")
    monkeypatch.setattr(store, "get_receipt", forbidden)
    executor._check(bid, root)


def test_four_parallel_requests_and_exact_usage(batch_case):
    fourth(batch_case)
    distinct_dossier_buckets(batch_case)
    executor, fake, bid = setup(batch_case, selected_policy=policy(api_concurrency=4))
    async def exercise():
        original = fake.run
        gate = asyncio.Event()
        all_four = asyncio.Event()
        active = peak = 0
        async def run(**kwargs):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            if active == 4:
                all_four.set()
            try:
                if kwargs["request"]["stage"] == "dossier":
                    await gate.wait()
                return await original(**kwargs)
            finally:
                active -= 1
        fake.run = run
        task = asyncio.create_task(executor.run(bid))
        try:
            await asyncio.wait_for(all_four.wait(), 10)
            snapshot = api().execution_state(batch_case[1], bid)
            assert snapshot["scheduler"]["in_flight"] == 4
            assert len(snapshot["token_reservations"]) == 4
        finally:
            gate.set()
        done = await asyncio.wait_for(task, 15)
        assert peak == 4 and done["state"] == "completed", done
        assert done["usage"]["calls"] == 5 and done["usage"]["input_tokens"] == 100
        assert done["usage"]["output_tokens"] == 50 and done["usage"]["reserved_input_tokens"] == 0
    asyncio.run(exercise())


def test_uncertain_image_publisher_does_not_cancel_another_batch_on_shared_executor(batch_case):
    from src.sa.article_review_assets import ReviewAssetError
    from tests.test_sa_article_review_batches import preview, start
    scope = ReviewScope(mode="articles", article_ids=("a000",),
                        targets=(ResearchTarget(level="market", target_key="US"),))
    executor, fake, bad_bid = setup(batch_case, scope=scope, kind="background")
    good_scope = scope.model_copy(update={"article_ids": ("a001",)})
    good_bid = start(batch_case, preview(batch_case, good_scope), request_id="independent-batch")["batch_id"]
    fake.packet = preview(batch_case, scope.model_copy(update={"article_ids": ("a000", "a001")})).packet

    async def exercise():
        sent, release = asyncio.Event(), asyncio.Event()
        original_run, original_images = fake.run, executor.image_preparer
        publishers = {}
        async def images(article, **kwargs):
            publishers[article.article_id] = kwargs["assets"]
            if article.article_id == "a000":
                kwargs["assets"].invalidate_publication()
                raise ReviewAssetError("review_publication_uncertain")
            return await original_images(article, **kwargs)
        async def run(**kwargs):
            if kwargs["request"]["stage"] == "dossier":
                sent.set()
                await release.wait()
            return await original_run(**kwargs)
        executor.image_preparer, fake.run = images, run
        good = asyncio.create_task(executor.run(good_bid))
        try:
            await asyncio.wait_for(sent.wait(), 10)
            failed = await asyncio.wait_for(executor.run(bad_bid), 10)
            assert failed["state"] == "interrupted" and not failed["running"]
            assert failed["errors"]["dossier:a000"] == "review_publication_uncertain"
            assert failed["usage"]["calls"] == failed["usage"]["unknown_calls"] == 0
            assert not good.done()
            assert publishers["a000"] is not publishers["a001"]
        finally:
            release.set()
        completed = await asyncio.wait_for(good, 20)
        assert completed["state"] == "completed" and completed["usage"]["calls"] == 2
        assert completed["usage"]["unknown_calls"] == 0
        assert fake.calls == ["dossier", "comparison"]
    asyncio.run(exercise())


def test_ready_b_does_not_wait_for_unrelated_a(batch_case):
    scope = ReviewScope(mode="articles", article_ids=("a000", "a001", "a002"),
                        targets=(ResearchTarget(level="market", target_key="US"),))
    executor, fake, bid = setup(batch_case, scope=scope, kind="background", selected_policy=policy(api_concurrency=2))
    async def exercise():
        original = fake.run
        held = asyncio.Event()
        b_ready = asyncio.Event()
        async def run(**kwargs):
            payload = json.loads(kwargs["request"]["content"][0]["text"])
            if kwargs["request"]["stage"] == "dossier" and payload["article"]["article_id"] == "a001":
                await held.wait()
            if kwargs["request"]["stage"] == "comparison":
                ids = [d["article_id"] for d in payload["dossiers"]]
                assert all(aid in fake.dossiers for aid in ids)
                if ids == ["a000"]:
                    assert not held.is_set()
                    b_ready.set()
            return await original(**kwargs)
        fake.run = run
        task = asyncio.create_task(executor.run(bid))
        try:
            await asyncio.wait_for(b_ready.wait(), 10)
        finally:
            held.set()
        assert (await asyncio.wait_for(task, 20))["state"] == "completed"
    asyncio.run(exercise())


def test_normal_stop_drains_answers_and_resume_reuses_all_completed_a(batch_case):
    fourth(batch_case)
    distinct_dossier_buckets(batch_case)
    executor, fake, bid = setup(batch_case, selected_policy=policy(api_concurrency=4))
    async def exercise():
        original, entered = fake.run, 0
        gate, all_four = asyncio.Event(), asyncio.Event()
        async def run(**kwargs):
            nonlocal entered
            if kwargs["request"]["stage"] == "dossier":
                entered += 1
                if entered == 4:
                    all_four.set()
                await gate.wait()
            return await original(**kwargs)
        fake.run = run
        task = asyncio.create_task(executor.run(bid))
        try:
            await asyncio.wait_for(all_four.wait(), 10)
            assert executor.stop(bid, request_id="drain")["state"] == "draining"
        finally:
            gate.set()
        stopped = await asyncio.wait_for(task, 15)
        assert stopped["state"] == "stopped" and stopped["usage"]["calls"] == 4
        assert all(step["state"] == "validated" for key, step in stopped["steps"].items() if key.startswith("dossier:"))
        assert stopped["usage"]["unknown_calls"] == 0
        executor.resume(bid, request_id="continue")
        done = await asyncio.wait_for(executor.run(bid), 20)
        assert done["state"] == "completed" and done["usage"]["calls"] == 5
        assert entered == 4
    asyncio.run(exercise())


def test_two_batches_share_a_cache_claim_without_duplicate_inference(batch_case):
    from tests.test_sa_article_review_batches import preview, start
    chosen = policy(api_concurrency=4, mode="suggest_only")
    executor, fake, first = setup(batch_case, selected_policy=chosen)
    second = start(batch_case, preview(batch_case), request_id="second-batch", selected_policy=chosen)["batch_id"]
    async def exercise():
        original = fake.run
        async def run(**kwargs):
            await asyncio.sleep(.02)
            return await original(**kwargs)
        fake.run = run
        results = await asyncio.wait_for(asyncio.gather(executor.run(first), executor.run(second)), 30)
        assert all(row["state"] == "completed" for row in results), results
        assert fake.calls.count("dossier") == 3 and fake.calls.count("comparison") == 2
        assert sum(step["state"] == "reused" for row in results for step in row["steps"].values()) == 3
        assert sum(row["usage"]["calls"] for row in results) == 5
    asyncio.run(exercise())


@pytest.mark.parametrize("action", ["stop", "cancel"])
def test_dispatch_intent_rechecks_operator_stop_or_cancel(batch_case, monkeypatch, action):
    from tests.test_sa_article_review_completion_executor import one_article_scope

    executor, fake, bid = setup(batch_case, scope=one_article_scope(), kind="background",
        selected_policy=policy(api_concurrency=1))
    original = api().run_attempts
    now = [executor.clock()]
    executor.clock = lambda: now[0]

    async def intercepted(**kwargs):
        sent = kwargs["on_dispatch"]
        def before_mark():
            getattr(executor, action)(bid, request_id="command-at-dispatch-intent")
            return sent()
        kwargs["on_dispatch"] = before_mark
        return await original(**kwargs)

    monkeypatch.setattr(api(), "run_attempts", intercepted)
    result = asyncio.run(executor.run(bid))
    assert not fake.calls, fake.calls
    assert result["state"] == {"stop": "stopped", "cancel": "cancelled"}[action], result["errors"]
    for field in ("calls", "reserved_input_tokens", "reserved_output_tokens", "unknown_calls"):
        assert result["usage"][field] == 0
    stage = next(s for key, s in result["steps"].items() if key.startswith("dossier:"))
    assert stage["dispatch_started"] is False
    assert stage.get("transport", {}).get("physical_calls", 0) == 0


@pytest.mark.parametrize("channel", [2, 3])
def test_subscription_real_owners_share_one_slot_across_batches(batch_case, tmp_path, channel):
    from tests.test_sa_article_review_executor import FakeTransport
    from tests.test_sa_article_review_batches import preview, start
    from tests.test_sa_article_review_dossiers import prepare
    from tests.test_sa_article_review_route import context, CHANNELS
    from tests.test_sa_article_review_token_budget import basis
    from src.sa.article_review_route import resolve_review_route
    folder = tmp_path / "subscription-route"
    folder.mkdir()
    context_value = context(folder, CHANNELS[channel])
    if channel == 3:
        context_value["admission_records"][0]["limits"]["max_budget_usd"] = 2.0
    case = (batch_case[0], batch_case[1], resolve_review_route(**context_value), batch_case[3], context_value)
    chosen = policy(api_concurrency=12, mode="suggest_only",
        **({"claude_price_basis": basis().model_dump(mode="json")} if channel == 3 else {}))
    scopes = [ReviewScope(mode="articles", article_ids=(aid,),
        targets=(ResearchTarget(level="market", target_key="US"),)) for aid in ("a000", "a001")]
    first, fake, bid = setup(case, scope=scopes[0], kind="background", selected_policy=chosen)
    pre = preview(case, scopes[1])
    second_bid = start(case, pre, request_id="second-subscription", selected_policy=chosen)["batch_id"]
    second_fake = FakeTransport(case, pre.packet, kind="background")
    async def images(article, *, authorization, assets, now):
        value = prepare(article, assets).model_copy(update={"batch_id": authorization["batch_id"]})
        second_fake.images[article.article_id] = value
        return value
    second = api().ReviewExecutor(case[1], assets=case[1].assets, image_preparer=images,
        transport=second_fake, clock=first.clock, test_only=True)
    async def exercise():
        active = peak = 0
        def wrap(original):
            async def run(**kwargs):
                nonlocal active, peak
                active += 1
                peak = max(peak, active)
                try:
                    await asyncio.sleep(.05)
                    return await original(**kwargs)
                finally:
                    active -= 1
            return run
        fake.run, second_fake.run = wrap(fake.run), wrap(second_fake.run)
        results = await asyncio.wait_for(asyncio.gather(first.run(bid), second.run(second_bid)), 30)
        assert peak == 1 and all(row["state"] == "completed" for row in results), results
        assert all(row["scheduler"]["capacity"] == 1 for row in results)
        assert len(fake.calls) == len(second_fake.calls) == 2
    asyncio.run(exercise())


def test_cancel_awaits_all_workers_and_never_automatically_resends_unknowns(batch_case):
    fourth(batch_case)
    distinct_dossier_buckets(batch_case)
    executor, fake, bid = setup(batch_case, selected_policy=policy(api_concurrency=4))
    async def exercise():
        original, active = fake.run, 0
        ready = asyncio.Event()
        async def run(**kwargs):
            nonlocal active
            active += 1
            if active == 4:
                ready.set()
            try:
                await asyncio.Event().wait()
            finally:
                active -= 1
        fake.run = run
        task = asyncio.create_task(executor.run(bid))
        await asyncio.wait_for(ready.wait(), 15)
        executor.cancel(bid, request_id="cancel-all")
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 15)
        state = api().execution_state(executor.store, bid)
        assert active == 0 and not state["running"] and state["state"] == "cancelled"
        assert state["usage"]["calls"] == state["usage"]["unknown_calls"] == 4
        with pytest.raises(ValueError, match="review_uncertain_dispatch_acknowledgement_required"):
            executor.resume(bid, request_id="without-ack")
        assert fake.calls == []
        fake.run = original
        executor.resume(bid, request_id="authorized-ack", acknowledge_uncertain_dispatch=True)
        final = await asyncio.wait_for(executor.run(bid), 30)
        assert final["state"] == "completed" and final["usage"]["calls"] == 9
        assert final["usage"]["unknown_calls"] == 4
    asyncio.run(exercise())


def test_peer_refusal_does_not_discard_already_inflight_successes(batch_case):
    from tests.test_sa_article_review_attempt_executor import reject
    fourth(batch_case)
    distinct_dossier_buckets(batch_case)
    executor, fake, bid = setup(batch_case, selected_policy=policy(api_concurrency=4))
    async def exercise():
        original, entered = fake.run, 0
        ready = asyncio.Event()
        async def run(**kwargs):
            nonlocal entered
            payload = json.loads(kwargs["request"]["content"][0]["text"])
            entered += 1
            if entered == 4:
                ready.set()
            await ready.wait()
            if payload["article"]["article_id"] == "a000":
                raise reject()
            await asyncio.sleep(.05)
            return await original(**kwargs)
        fake.run = run
        result = await asyncio.wait_for(executor.run(bid), 30)
        assert result["state"] == "interrupted"
        assert result["steps"]["dossier:a000"]["state"] == "transport_pending"
        assert sum(step["state"] == "validated" for step in result["steps"].values()) == 3
        assert result["usage"]["calls"] == 3 and result["usage"]["input_tokens"] == 60
        assert result["usage"]["unknown_calls"] == 0
        assert any(step["state"] == "dependency_pending" for step in result["steps"].values())
    asyncio.run(exercise())


def test_private_group_binding_shares_slots_but_unrelated_keys_do_not(batch_case):
    from src.sa.article_review_executor import _bytes, _sha
    from tests.test_sa_article_review_route import context
    from src.sa.article_review_route import resolve_review_route
    chosen = policy(api_concurrency=4)
    executor, _, bid = setup(batch_case, selected_policy=chosen)
    route = batch_case[2]
    other_context = context(batch_case[1].db_path.parent / "other-credential")
    import hashlib
    row = other_context["credential_store"].add(provider="openai", alias="different", auth_type="api_key",
                                              secret="synthetic-other-key", make_active=True)
    other_context["admission_records"][0]["pairing"].update(credential_id=f"local:{row.id}",
        auth_revision=hashlib.sha256(b"synthetic-other-key").hexdigest())
    other = resolve_review_route(**other_context)
    original = executor._governor(bid, route, chosen)
    separate = executor._governor(bid, other, chosen)
    assert original._root != separate._root
    executor.account_groups = {_sha(_bytes([value.provenance.provider, value.binding._api_key])): "synthetic-organization"
                               for value in (route, other)}
    assert executor._governor(bid, route, chosen)._root == executor._governor(bid, other, chosen)._root
