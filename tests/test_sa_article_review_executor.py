"""Serial paid-dispatch journals using synthetic evidence and fake transport."""

import asyncio
import importlib
import json
import sqlite3

import pytest

from src.sa.article_review_dossiers import validate_dossier
from src.sa.article_review_evidence import ReviewScope, ResearchTarget
from src.sa.article_review_transport import ModelResult
from tests.test_sa_article_review_batches import batch_case, private_config, preview, start, policy
from tests.test_sa_article_review_decisions import result, relation
from tests.test_sa_article_review_dossiers import prepare, raw_result
from tests.test_sa_article_review_store import AT
from tests.test_sa_article_review_route import CHANNELS, context
from src.sa.article_review_route import resolve_review_route
from src.sa import article_review_route as routing
from src.sa.article_review_batches import bind_batch_route
from src.sa.article_review_fingerprints import comparison_key, dossier_key
from tests.test_sa_article_review_route import unverified_sdk_successor


def api():
    assert importlib.util.find_spec("src.sa.article_review_executor"), "missing serial executor"
    return importlib.import_module("src.sa.article_review_executor")


class FakeTransport:
    def __init__(self, case, packet, *, failure=None, cancel=None, kind=None):
        self.case, self.packet = case, packet
        self.failure, self.cancel, self.kind = failure, cancel, kind
        self.calls, self.dossiers, self.images = [], {}, {}

    async def run(self, *, route, request):
        # A separate writer can acquire the DB while the provider is awaited.
        with sqlite3.connect(self.case[1].db_path, timeout=0.01) as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.rollback()
        self.calls.append(request["stage"])
        if self.failure == "lost":
            raise TimeoutError()
        if request["stage"] == "dossier":
            aid = json.loads(request["content"][0]["text"])["article"]["article_id"]
            a = next(a for a in self.packet.articles if a.article_id == aid)
            raw = raw_result(request, a, self.images[aid])
            self.dossiers[aid] = validate_dossier(raw, article=a, images=self.images[aid], generation=request["generation"])
        else:
            payload = json.loads(request["content"][0]["text"])
            ds = tuple(self.dossiers[a["article_id"]] for a in payload["dossiers"])
            event_id = payload["context"].get("event", {}).get("event_id")
            scoped = self.packet.model_copy(update={"events": tuple(e for e in self.packet.events if e.event_id == event_id)})
            raw = result(scoped, ds)
            if self.kind:
                target = getattr(self, "targets", {}).get(ds[0].article_id, self.packet.scope.targets[0])
                raw["relations"] = [relation(ds[0], target, kind=self.kind)]
        if self.failure == "malformed":
            raw = {"wrong": True}
        if self.cancel:
            self.cancel()
            self.cancel = None
        return ModelResult(schema_version=1, raw_json=json.dumps(raw),
            usage=dict(input_tokens=20, output_tokens=10, image_tokens=0, cost_usd=0.001),
            provider_request_id="fixture", refusal=False, status="completed", provenance=route.provenance)


def setup(case, *, selected_policy=None, scope=None, **kwargs):
    pre = preview(case, scope)
    batch = start(case, pre, selected_policy=selected_policy)
    fake = FakeTransport(case, pre.packet, **kwargs)
    async def images(article, *, authorization, assets, now):
        value = prepare(article, assets).model_copy(update={"batch_id": authorization["batch_id"]})
        fake.images[article.article_id] = value
        return value
    executor = api().ReviewExecutor(case[1], assets=case[1].assets, image_preparer=images,
        transport=fake, clock=lambda: AT, test_only=True)
    return executor, fake, batch["batch_id"]


def test_start_reads_three_articles_compares_and_autoapplies_once(batch_case):
    executor, fake, bid = setup(batch_case)
    report = asyncio.run(executor.run(bid))
    assert fake.calls == ["dossier"] * 3 + ["comparison"], report
    assert report["state"] == "completed" and len(report["receipts"]) == 1
    assert batch_case[0].execute("SELECT COUNT(*) FROM sa_article_link_provenance").fetchone()[0] == 1
    assert asyncio.run(executor.run(bid)) == report
    assert len(fake.calls) == 4


def test_provider_limits_each_request_not_elapsed_batch_time_or_total_tokens(batch_case):
    from datetime import timedelta
    executor, fake, bid = setup(batch_case, selected_policy=policy())
    original = fake.run
    timeouts = []

    async def run(**kwargs):
        timeouts.append(kwargs["route"].timeout_s)
        answer = await original(**kwargs)
        executor.clock = lambda: AT + timedelta(days=len(fake.calls))
        return answer.model_copy(update={"usage": answer.usage.model_copy(update={"input_tokens": 600_000})})

    fake.run = run
    state = asyncio.run(executor.run(bid))
    assert state["state"] == "completed", state["errors"]
    assert fake.calls == ["dossier"] * 3 + ["comparison"]
    assert len(set(timeouts)) == 1 and timeouts[0] > 0
    assert state["usage"]["input_tokens"] == 2_400_000
    assert state["usage"]["reserved_input_tokens"] == 0


class FixtureAbort(BaseException):
    pass


@pytest.mark.parametrize("error", [RuntimeError, asyncio.CancelledError, FixtureAbort])
def test_unexpected_preparation_abort_is_interrupted_and_resumable(batch_case, error):
    executor, fake, bid = setup(batch_case)
    prepare_images = executor.image_preparer
    async def abort_second(article, **kwargs):
        if article.article_id == "a001":
            raise error("private provider details must not be retained")
        return await prepare_images(article, **kwargs)
    executor.image_preparer = abort_second
    with pytest.raises(error):
        asyncio.run(executor.run(bid))
    state = api().execution_state(batch_case[1], bid)
    assert state["state"] == "interrupted" and not state["running"]
    assert state["errors"]["execution"] == (
        "review_executor_cancelled" if error is asyncio.CancelledError else "review_executor_unexpected")
    assert fake.calls == ["dossier"] and not state["receipts"]
    assert "private provider details" not in json.dumps(state)
    assert asyncio.run(executor.run(bid)) == state
    executor.image_preparer = prepare_images
    executor.resume(bid, request_id="resume-preparation")
    completed = asyncio.run(executor.run(bid))
    assert completed["state"] == "completed" and not completed["errors"]
    assert fake.calls == ["dossier"] * 3 + ["comparison"]


def test_image_publication_uncertainty_is_batch_local_and_explicitly_resumable(batch_case, monkeypatch):
    from src.sa.article_review_assets import ReviewAssetError
    executor, fake, bid = setup(batch_case)
    original = executor.image_preparer
    owners = []
    claim = batch_case[1]._claim_asset_journal

    async def uncertain(article, **kwargs):
        owner = kwargs["assets"]
        owners.append(owner)
        if article.article_id == "a001":
            owner.invalidate_publication()
            # Failure/finalization only update the existing execution head.
            monkeypatch.setattr(batch_case[1], "_claim_asset_journal",
                lambda: pytest.fail("status-only transition claimed the asset journal"))
            raise ReviewAssetError("review_publication_deadline")
        return await original(article, **kwargs)

    executor.image_preparer = uncertain
    state = asyncio.run(executor.run(bid))
    assert state["state"] == "interrupted" and not state["running"]
    assert state["errors"]["dossier:a001"] == "review_publication_deadline"
    assert state["steps"]["dossier:a001"]["state"] == "preparation_pending"
    assert state["steps"]["dossier:a001"]["failure_domain"] == "operational"
    assert fake.calls == ["dossier"] and state["usage"]["unknown_calls"] == 0
    assert state["steps"]["dossier:a000"]["state"] == "validated"
    assert owners[0] is owners[1] and owners[0] is not batch_case[1].assets
    with pytest.raises(ReviewAssetError, match="^review_owner_unusable$"):
        owners[0].put_blob(b"must not retry an uncertain owner")
    assert api().execution_state(batch_case[1], bid) == state
    assert asyncio.run(executor.run(bid)) == state
    assert len(owners) == 2 and fake.calls == ["dossier"]
    monkeypatch.setattr(batch_case[1], "_claim_asset_journal", claim)

    async def fresh(article, **kwargs):
        assert kwargs["assets"] is not owners[0]
        return await original(article, **kwargs)

    executor.image_preparer = fresh
    executor.resume(bid, request_id="resume-image-publication")
    completed = asyncio.run(executor.run(bid))
    assert completed["state"] == "completed" and not completed["errors"]
    assert fake.calls == ["dossier"] * 3 + ["comparison"]


def test_image_publisher_cannot_adopt_replaced_root(batch_case):
    from src.sa.article_review_assets import ReviewAssetError, ReviewAssets
    owner = batch_case[1].assets
    owner.put_blob(b"bind the original namespace")
    root = owner.root
    root.rename(root.with_name(root.name + "-original"))
    root.mkdir(mode=0o700)
    replacement = ReviewAssets(root, owner.profile_id)
    replacement.put_blob(b"replacement is not the authorized namespace")
    with pytest.raises(ReviewAssetError, match="^review_profile_replaced$"):
        owner.publication_owner()
    with pytest.raises(ReviewAssetError, match="^review_profile_replaced$"):
        batch_case[1].prepare_objects(())


def test_checkpoint_only_connection_cannot_add_asset_references(batch_case):
    executor, _, bid = setup(batch_case)
    api()._change(batch_case[1], bid, AT, lambda state, conn: None)
    other = batch_case[1].assets.put_blob(b"retained but not this checkpoint's manifest")
    batch_case[1].prepare_objects((dict(digest=other, kind="manifest"),))
    with batch_case[1]._connection(write=True) as conn:
        batch_case[1].pin(conn, owner_type="batch", owner_id=bid, digests=(other,))
    with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
        with batch_case[1]._connection(write=True, checkpoint_only=True) as conn:
            conn.execute("DELETE FROM sa_article_review_refs")
    state = api().execution_state(batch_case[1], bid)
    changed = {**state, "revision": state["revision"] + 1}
    with pytest.raises(ValueError, match="^review_checkpoint_manifest_unavailable$"):
        with batch_case[1]._connection(write=True, checkpoint_only=True) as conn:
            api().execution_storage.write(conn, batch_case[1], bid, other, changed,
                api()._checkpoint_state(conn, changed), json.dumps(state), AT.isoformat(), reuse_manifest=True)
    assert api().execution_state(batch_case[1], bid) == state


def test_missing_expected_comparison_never_counts_as_completed(batch_case, monkeypatch):
    executor, _, bid = setup(batch_case)
    def lost_step(*args):
        def remove(state, conn):
            for key in tuple(state["steps"]):
                if key.startswith("comparison:"):
                    del state["steps"][key]
        api()._change(batch_case[1], bid, AT, remove)
    monkeypatch.setattr(executor, "_apply_ready", lost_step)
    state = asyncio.run(executor.run(bid))
    assert state["state"] == "interrupted"
    assert state["errors"]["execution"] == "review_execution_incomplete"


@pytest.mark.parametrize("error", [TimeoutError, asyncio.CancelledError])
def test_interrupted_dispatch_does_not_apply_previously_validated_group(batch_case, error):
    scope = ReviewScope(mode="articles", article_ids=("a000", "a001"),
        targets=(ResearchTarget(level="market", target_key="US"),))
    executor, fake, bid = setup(batch_case, scope=scope, kind="background")
    run = fake.run
    comparisons = []
    async def abort_second_comparison(**kwargs):
        if kwargs["request"]["stage"] == "comparison":
            comparisons.append(1)
            if len(comparisons) == 2:
                raise error("interrupted response")
        return await run(**kwargs)
    fake.run = abort_second_comparison
    if error is asyncio.CancelledError:
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(executor.run(bid))
    else:
        asyncio.run(executor.run(bid))
    state = api().execution_state(batch_case[1], bid)
    assert state["state"] == "interrupted" and not state["receipts"]
    assert any(k.startswith("comparison:") and s["state"] == "validated" for k, s in state["steps"].items())
    assert not batch_case[0].execute("SELECT 1 FROM sa_article_background_relations").fetchall()
    fake.run = run
    executor.resume(bid, request_id="resume-interrupted-comparison", acknowledge_uncertain_dispatch=True)
    completed = asyncio.run(executor.run(bid))
    assert completed["state"] == "completed" and len(completed["receipts"]) == 2


@pytest.mark.parametrize("kind", ["background", "incidental"])
def test_nonstock_contextual_only_autoapplies_without_event(batch_case, kind):
    scope = ReviewScope(mode="articles", article_ids=("a000",),
        targets=(ResearchTarget(level="market", target_key="US"),))
    executor, fake, bid = setup(batch_case, scope=scope, kind=kind)
    report = asyncio.run(executor.run(bid))
    assert report["state"] == "completed", report
    assert batch_case[0].execute("SELECT tier FROM sa_article_background_relations").fetchone()[0] == kind
    assert batch_case[0].execute("SELECT COUNT(*) FROM sa_article_link_provenance").fetchone()[0] == 0


def test_cancel_and_restart_preserve_completed_dossiers(batch_case):
    executor, fake, bid = setup(batch_case)
    fake.cancel = lambda: executor.cancel(bid, request_id="cancel-1")
    stopped = asyncio.run(executor.run(bid))
    assert stopped["state"] == "cancelled" and fake.calls == ["dossier"]
    assert stopped["usage"]["output_tokens"] == 10
    assert not batch_case[0].execute("SELECT 1 FROM sa_article_link_provenance").fetchall()
    executor.resume(bid, request_id="resume-1")
    assert asyncio.run(executor.run(bid))["state"] == "completed"
    assert fake.calls == ["dossier"] * 3 + ["comparison"]


def test_old_cancel_replay_cannot_cancel_a_resumed_batch(batch_case):
    executor, _, bid = setup(batch_case)
    executor.cancel(bid, request_id="cancel-once")
    ready = executor.resume(bid, request_id="resume-once")
    assert executor.cancel(bid, request_id="cancel-once") == ready
    assert asyncio.run(executor.run(bid))["state"] == "completed"


def test_uncertain_outcome_needs_explicit_retry_authorization(batch_case):
    executor, fake, bid = setup(batch_case, failure="lost")
    first = asyncio.run(executor.run(bid))
    assert first["state"] == "interrupted" and first["usage"]["unknown_calls"] == 1
    asyncio.run(executor.run(bid))
    assert len(fake.calls) == 1
    with pytest.raises(ValueError, match="uncertain"):
        executor.resume(bid, request_id="r1")
    executor.resume(bid, request_id="r1", acknowledge_uncertain_dispatch=True)
    fake.failure = None
    assert asyncio.run(executor.run(bid))["state"] == "completed"
    assert len(fake.calls) == 5
    assert batch_case[0].execute("SELECT COUNT(*) FROM sa_article_review_units WHERE dispatch_id IS NOT NULL").fetchone()[0] == 5


def test_suggest_only_never_calls_relationship_writer(batch_case, monkeypatch):
    executor, fake, bid = setup(batch_case, selected_policy=policy().model_copy(update={"mode": "suggest_only"}))
    def forbidden(*a, **kw):
        raise AssertionError("suggest-only called writer")
    monkeypatch.setattr("src.sa.article_relationship_owner.apply_review_unit", forbidden)
    assert asyncio.run(executor.run(bid))["state"] == "completed"
    assert not batch_case[0].execute("SELECT 1 FROM sa_article_link_provenance").fetchall()


def test_route_changed_after_start_never_dispatches(batch_case):
    executor, fake, bid = setup(batch_case)
    batch_case[4]["route_store"].set("sa_article_classification", "openai", "gpt-6-luna", "medium")
    assert asyncio.run(executor.run(bid))["state"] == "deferred"
    assert not fake.calls


def test_malformed_dossier_blocks_only_its_dependents(batch_case):
    executor, fake, bid = setup(batch_case, failure="malformed")
    report = asyncio.run(executor.run(bid))
    assert report["state"] == "completed_with_exceptions"
    assert "comparison" not in fake.calls
    assert not report["receipts"]


def test_one_bad_article_does_not_block_independent_comparison(batch_case):
    scope = ReviewScope(mode="articles", article_ids=("a000", "a001"),
        targets=(ResearchTarget(level="market", target_key="US"),))
    executor, fake, bid = setup(batch_case, scope=scope, kind="background")
    original = fake.run
    async def selectively_bad(**kwargs):
        request = kwargs["request"]
        fake.failure = "malformed" if (request["stage"] == "dossier" and
            json.loads(request["content"][0]["text"])["article"]["article_id"] == "a000") else None
        return await original(**kwargs)
    fake.run = selectively_bad
    report = asyncio.run(executor.run(bid))
    assert report["state"] == "completed_with_exceptions"
    assert len(report["receipts"]) == 1
    assert batch_case[0].execute("SELECT article_id FROM sa_article_background_relations").fetchone()[0] == "a001"


def test_download_budget_is_reserved_before_image_preparation(batch_case):
    from src.sa.article_body_capture import encode_capture
    body = "![Synthetic chart](https://static.seekingalpha.com/chart.png)\n\nPOWL analysis."
    capture = dict(schema_version=1, extractor_version=2, links=dict(observed=0, retained=0),
                   images=dict(observed=1, retained=1), unsupported_embeds=0)
    batch_case[0].execute("UPDATE sa_articles SET body_markdown=?,body_capture_json=?",
                          (body, encode_capture(body, capture)))
    batch_case[0].commit()
    executor, fake, bid = setup(batch_case, selected_policy=policy(max_image_bytes=1))
    calls = []
    async def bounded(article, **kwargs):
        calls.append(article.article_id)
        assert kwargs["authorization"]["max_bytes"] == 1
        raise TimeoutError("unknown transferred bytes")
    executor.image_preparer = bounded
    report = asyncio.run(executor.run(bid))
    assert calls == ["a000"]
    assert report["usage"]["image_download_bytes"] == 1
    assert not fake.calls


def test_parent_cancel_before_child_claim_prevents_paid_dispatch(batch_case, monkeypatch):
    executor, fake, bid = setup(batch_case)
    original = batch_case[1].claim_dispatch
    def raced(*args, **kwargs):
        executor.cancel(bid, request_id="cancel-before-claim")
        return original(*args, **kwargs)
    monkeypatch.setattr(batch_case[1], "claim_dispatch", raced)
    report = asyncio.run(executor.run(bid))
    assert report["state"] == "cancelled" and not fake.calls
    monkeypatch.setattr(batch_case[1], "claim_dispatch", original)
    executor.resume(bid, request_id="resume-unclaimed")
    assert asyncio.run(executor.run(bid))["state"] == "completed"
    assert len(fake.calls) == 4


def test_dead_process_recovers_durable_response_without_uncertain_retry(batch_case, monkeypatch):
    executor, fake, bid = setup(batch_case)
    original = batch_case[1].save_dossier
    monkeypatch.setattr(batch_case[1], "save_dossier", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("crash")))
    with pytest.raises(RuntimeError):
        asyncio.run(executor.run(bid))
    api()._change(batch_case[1], bid, AT, lambda s, c: s.update(running=True, pid=999999, state="ready"))
    monkeypatch.setattr(batch_case[1], "save_dossier", original)
    def dead(*args):
        raise ProcessLookupError()
    monkeypatch.setattr(api().os, "kill", dead)
    executor.resume(bid, request_id="recover-dead-process")
    assert asyncio.run(executor.run(bid))["state"] == "completed"
    assert len(fake.calls) == 4


def test_two_no_action_analyses_are_recorded_without_inventing_updates(batch_case):
    scope = ReviewScope(mode="articles", article_ids=("a000", "a001"), targets=batch_case[3].targets)
    executor, fake, bid = setup(batch_case, scope=scope)
    report = asyncio.run(executor.run(bid))
    assert report["state"] == "completed", report
    assert len(report["receipts"]) == 2
    assert batch_case[0].execute("SELECT COUNT(*) FROM sa_article_link_provenance").fetchone()[0] == 2
    assert [tuple(row) for row in batch_case[0].execute(
        "SELECT article_id,role,event_anchor_date,relationship_kind FROM sa_pick_article_links ORDER BY article_id"
    )] == [("a000", None, None, "analysis"), ("a001", None, None, "analysis")]
    assert batch_case[0].execute("SELECT COUNT(*) FROM sa_article_review_decisions WHERE origin='model'").fetchone()[0] == 2


def test_owner_rechecks_root_cancellation_inside_write_transaction(batch_case, monkeypatch):
    executor, fake, bid = setup(batch_case)
    from src.sa import article_relationship_owner as owner
    original = owner._prepare_review
    def raced(*args, **kwargs):
        prepared = original(*args, **kwargs)
        executor.cancel(bid, request_id="cancel-before-lock")
        return prepared
    monkeypatch.setattr(owner, "_prepare_review", raced)
    report = asyncio.run(executor.run(bid))
    assert len(fake.calls) == 4
    assert report["state"] == "cancelled"
    assert "relationship_parent_not_authorized" in report["errors"].values()
    assert not batch_case[0].execute("SELECT 1 FROM sa_article_link_provenance").fetchall()
    monkeypatch.setattr(owner, "_prepare_review", original)
    executor.resume(bid, request_id="resume-comparison")
    assert asyncio.run(executor.run(bid))["state"] == "completed"
    assert len(fake.calls) == 4


def test_completed_provider_reply_survives_checkpoint_failure_without_paid_retry(batch_case, monkeypatch):
    executor, fake, bid = setup(batch_case)
    original = batch_case[1].save_dossier
    def crash(*args, **kwargs):
        raise RuntimeError("fixture crash after durable response")
    monkeypatch.setattr(batch_case[1], "save_dossier", crash)
    with pytest.raises(RuntimeError):
        asyncio.run(executor.run(bid))
    assert len(fake.calls) == 1
    assert api().execution_state(batch_case[1], bid)["state"] == "interrupted"
    monkeypatch.setattr(batch_case[1], "save_dossier", original)
    executor.resume(bid, request_id="recover-reply")
    assert asyncio.run(executor.run(bid))["state"] == "completed"
    assert len(fake.calls) == 4


def test_applied_receipt_survives_lost_parent_checkpoint(batch_case, monkeypatch):
    executor, fake, bid = setup(batch_case)
    original = api()._change
    def crash(store, batch, now, transform, **kwargs):
        if transform.__name__ == "applied":
            raise RuntimeError("fixture crash after owner commit")
        return original(store, batch, now, transform, **kwargs)
    monkeypatch.setattr(api(), "_change", crash)
    with pytest.raises(RuntimeError):
        asyncio.run(executor.run(bid))
    assert batch_case[0].execute("SELECT COUNT(*) FROM sa_article_link_provenance").fetchone()[0] == 1
    assert api().execution_state(batch_case[1], bid)["state"] == "interrupted"
    monkeypatch.setattr(api(), "_change", original)
    executor.resume(bid, request_id="recover-receipt")
    report = asyncio.run(executor.run(bid))
    assert report["state"] == "completed" and len(report["receipts"]) == 1
    assert len(fake.calls) == 4


@pytest.mark.parametrize("missing", ["input_tokens", "output_tokens", "cost_usd", None])
def test_known_usage_dimensions_release_only_their_own_reservations(batch_case, missing):
    executor, fake, bid = setup(batch_case)
    run = fake.run
    async def usage(**kwargs):
        response = await run(**kwargs)
        values = dict(input_tokens=120, output_tokens=45, image_tokens=80, cost_usd=0.001)
        if missing:
            values[missing] = None
        return response.model_copy(update={"usage": response.usage.model_copy(update=values)})
    fake.run = usage
    report = asyncio.run(executor.run(bid))
    assert report["state"] == "completed"
    used = report["usage"]
    assert used["input_tokens"] == (0 if missing == "input_tokens" else 480)
    assert used["output_tokens"] == (0 if missing == "output_tokens" else 180)
    assert used["reserved_input_tokens"] == (4_200_000 if missing == "input_tokens" else 0)
    assert used["reserved_output_tokens"] == (262144 if missing == "output_tokens" else 0)
    assert used["cost_usd"] == (None if missing == "cost_usd" else 0.004)


def test_lost_reservations_survive_reopen_and_acknowledged_retries(batch_case):
    executor, fake, bid = setup(batch_case, failure="lost", selected_policy=policy(max_calls=4))
    for attempt in range(4):
        state = asyncio.run(executor.run(bid))
        assert state["usage"]["reserved_input_tokens"] == (attempt + 1) * 1_050_000
        assert state["usage"]["reserved_output_tokens"] == (attempt + 1) * 65536
        assert len(fake.calls) == attempt + 1
        executor = api().ReviewExecutor(batch_case[1], assets=batch_case[1].assets,
            image_preparer=executor.image_preparer, transport=fake, clock=lambda: AT, test_only=True)
        executor.resume(bid, request_id=f"retry-{attempt}", acknowledge_uncertain_dispatch=True)
    stopped = asyncio.run(executor.run(bid))
    assert len(fake.calls) == 4
    assert stopped["usage"]["reserved_input_tokens"] == 4_200_000
    assert stopped["usage"]["cost_usd"] is None
    assert not stopped["receipts"]


def test_dated_price_estimate_never_becomes_a_batch_spending_cap(batch_case):
    estimate = dict(provider="openai", model="gpt-6-luna", source="fixture:reviewed",
        as_of="2026-10-21", method="synthetic estimate", amount_usd=0.00001)
    executor, fake, bid = setup(batch_case, selected_policy=policy(price_estimate=estimate))
    report = asyncio.run(executor.run(bid))
    assert report["state"] == "completed" and len(fake.calls) == 4
    assert report["usage"]["cost_usd"] == 0.004


def test_reservation_is_durable_before_transport(batch_case):
    executor, fake, bid = setup(batch_case)
    run = fake.run
    async def inspect_reservation(**kwargs):
        used = api().execution_state(batch_case[1], bid)["usage"]
        assert used["reserved_input_tokens"] == 1_050_000
        assert used["reserved_output_tokens"] == 65536
        return await run(**kwargs)
    fake.run = inspect_reservation
    assert asyncio.run(executor.run(bid))["state"] == "completed"


@pytest.mark.parametrize("dimension,value", [
    ("input_tokens", 1_000_000), ("output_tokens", 60_000),
])
def test_known_usage_and_lost_reservations_are_added_not_maxed(batch_case, dimension, value):
    executor, fake, bid = setup(batch_case, failure="lost")
    asyncio.run(executor.run(bid))
    executor.resume(bid, request_id="mixed-known-unknown", acknowledge_uncertain_dispatch=True)
    fake.failure = None
    run = fake.run
    async def known(**kwargs):
        response = await run(**kwargs)
        return response.model_copy(update={"usage": response.usage.model_copy(update={dimension: value, "cost_usd": None})})
    fake.run = known
    report = asyncio.run(executor.run(bid))
    assert len(fake.calls) == 5 and report["state"] == "completed"
    assert report["usage"][dimension] == 4 * value
    assert report["usage"]["reserved_" + dimension] == (1_050_000 if dimension == "input_tokens" else 65536)


def test_known_zero_tokens_release_reservations_without_counting_image_subtotals_again(batch_case):
    executor, fake, bid = setup(batch_case)
    run = fake.run
    async def zero(**kwargs):
        response = await run(**kwargs)
        return response.model_copy(update={"usage": response.usage.model_copy(update={
            "input_tokens": 0, "output_tokens": 0, "image_tokens": 0})})
    fake.run = zero
    report = asyncio.run(executor.run(bid))
    assert report["state"] == "completed" and len(fake.calls) == 4
    assert report["usage"]["input_tokens"] == report["usage"]["output_tokens"] == 0
    assert report["usage"]["reserved_input_tokens"] == report["usage"]["reserved_output_tokens"] == 0


@pytest.mark.parametrize("damage", ["kind", "reserved_input_tokens", "token_reservations"])
def test_resume_never_initializes_missing_or_legacy_token_accounting(batch_case, damage):
    executor, fake, bid = setup(batch_case, failure="lost")
    asyncio.run(executor.run(bid))
    def corrupt(state, conn):
        if damage == "kind":
            state["kind"] = "execution_v1"
        elif damage == "token_reservations":
            state.pop(damage, None)
        else:
            state["usage"].pop(damage, None)
    api()._change(batch_case[1], bid, AT, corrupt)
    with batch_case[1]._connection() as conn:
        before = tuple(conn.iterdump())
    error = "review_execution_state_invalid" if damage == "kind" else "token_ledger"
    if damage == "kind":
        with pytest.raises(ValueError, match=error):
            api().execution_state(batch_case[1], bid)
    with pytest.raises(ValueError, match=error):
        executor.resume(bid, request_id="no-reset", acknowledge_uncertain_dispatch=True)
    with batch_case[1]._connection() as conn:
        assert tuple(conn.iterdump()) == before
    assert len(fake.calls) == 1


def test_unclaimed_dispatch_releases_both_token_reservations(batch_case, monkeypatch):
    executor, fake, bid = setup(batch_case)
    original = batch_case[1].claim_dispatch
    def cancelled(*args, **kwargs):
        executor.cancel(bid, request_id="cancel-unclaimed-tokens")
        return original(*args, **kwargs)
    monkeypatch.setattr(batch_case[1], "claim_dispatch", cancelled)
    report = asyncio.run(executor.run(bid))
    assert report["state"] == "cancelled" and not fake.calls
    assert report["usage"]["reserved_input_tokens"] == 0
    assert report["usage"]["reserved_output_tokens"] == 0
    assert report["usage"]["calls"] == 0


def claude_case(case, tmp_path, budget=2.0):
    folder = tmp_path / "claude-route"
    folder.mkdir()
    ctx = context(folder, CHANNELS[3])
    ctx["admission_records"][0]["limits"]["max_budget_usd"] = budget
    return case[0], case[1], resolve_review_route(**ctx), case[3], ctx


def test_claude_unknown_price_blocks_batch_creation(batch_case, tmp_path):
    case = claude_case(batch_case, tmp_path)
    before = list(case[0].iterdump())
    with pytest.raises(ValueError, match="review_price_basis_required"):
        setup(case)
    assert list(case[0].iterdump()) == before


def test_claude_uses_approximate_whole_run_reservation_and_aggregate_usage(batch_case, tmp_path):
    case = claude_case(batch_case, tmp_path)
    basis = dict(provider="anthropic", model="claude-sonnet-5-5", source="fixture:prices-not-live",
        as_of="2026-10-21", method="synthetic minima including cache/image/reasoning categories",
        input_usd_per_million_tokens_min=0.25, output_usd_per_million_tokens_min=2.0)
    executor, fake, bid = setup(case, selected_policy=policy(
        claude_price_basis=basis))
    run = fake.run
    async def continued(**kwargs):
        state = api().execution_state(case[1], bid)
        assert state["usage"]["reserved_input_tokens"] == 9_000_000
        assert state["usage"]["reserved_output_tokens"] == 1_065_536
        entry = next(reversed(state["token_reservations"].values()))
        assert entry["reservation"]["assurance"] == "APPROXIMATE"
        response = await run(**kwargs)
        return response.model_copy(update={"usage": response.usage.model_copy(update={
            "input_tokens": 2_000_000, "output_tokens": 200_000, "image_tokens": 100, "cost_usd": None})})
    fake.run = continued
    report = asyncio.run(executor.run(bid))
    assert report["state"] == "completed" and len(fake.calls) == 4
    assert report["usage"]["input_tokens"] == 8_000_000
    assert report["usage"]["output_tokens"] == 800_000
    assert report["usage"]["reserved_input_tokens"] == report["usage"]["reserved_output_tokens"] == 0


def test_unchanged_next_batch_reuses_complete_dossiers(batch_case):
    executor, fake, bid = setup(batch_case, selected_policy=policy().model_copy(update={"mode": "suggest_only"}))
    assert asyncio.run(executor.run(bid))["state"] == "completed"
    pre = preview(batch_case)
    assert pre.reusable_dossiers == 3 and pre.article_calls == 0
    assert pre.total_calls == 0
    second = start(batch_case, pre, request_id="second", selected_policy=policy(mode="suggest_only", max_calls=0))
    assert asyncio.run(executor.run(second["batch_id"]))["state"] == "completed"
    assert fake.calls == ["dossier"] * 3 + ["comparison"]


def upgrade_sdk_route(case, monkeypatch):
    old = case[2]
    newer = unverified_sdk_successor(old.provenance)
    actual_version = routing.version
    monkeypatch.setattr(routing, "version", lambda package:
        newer if package == old.provenance.sdk_package else actual_version(package))
    with pytest.warns(UserWarning, match="sdk_unverified"):
        current = routing.resolve_review_route(**case[4])
    return (*case[:2], current, *case[3:])


def test_sdk_only_upgrade_reuses_both_stages_without_relabelling_originals(batch_case, monkeypatch):
    executor, transport, bid = setup(batch_case, selected_policy=policy(mode="suggest_only"))
    first = asyncio.run(executor.run(bid))
    assert first["state"] == "completed"
    old_outputs = {key: step["output_sha256"] for key, step in first["steps"].items()}
    old_bytes = {digest: executor.assets.read_blob(digest) for digest in old_outputs.values()}
    current = upgrade_sdk_route(batch_case, monkeypatch)
    pre = preview(current)
    assert (pre.reusable_dossiers, pre.reusable_comparisons, pre.total_calls) == (3, 1, 0)
    second = start(current, pre, request_id="after-sdk-upgrade", selected_policy=policy(mode="suggest_only"))
    completed = asyncio.run(executor.run(second["batch_id"]))
    assert completed["state"] == "completed"
    assert transport.calls == ["dossier"] * 3 + ["comparison"]
    assert completed["usage"]["calls"] == 0
    assert completed["usage"]["input_tokens"] == completed["usage"]["output_tokens"] == 0
    for key, step in completed["steps"].items():
        assert step["reuse"]["source_sdk_version"] == batch_case[2].provenance.sdk_version
        assert step["reuse"]["current_sdk_version"] == current[2].provenance.sdk_version
        assert step["reuse"]["source_output_sha256"] == old_outputs[key]
    assert all(executor.assets.read_blob(digest) == value for digest, value in old_bytes.items())
    assert api().execution_state(batch_case[1], bid) == first
    from src.sa.article_review_reader import read_review
    for view in ("units", "articles"):
        page = read_review(executor.store.db_path, batch_id=second["batch_id"], view=view, assets=executor.assets)
        assert page["status"] == "ok", page
        assert all(row["reuse"]["source_sdk_version"] == batch_case[2].provenance.sdk_version for row in page["rows"])
        assert all(row["reuse"]["current_sdk_version"] == current[2].provenance.sdk_version for row in page["rows"])


def test_completed_comparison_and_dossiers_survive_sdk_upgrade_on_explicit_resume(batch_case, monkeypatch):
    scope = ReviewScope(mode="articles", article_ids=("a000", "a001"),
        targets=(ResearchTarget(level="market", target_key="US"),))
    executor, transport, bid = setup(batch_case, scope=scope, kind="background")
    original = transport.run
    attempted = []

    async def fail_second_comparison(**kwargs):
        request = kwargs["request"]
        if request["stage"] == "comparison":
            attempted.append(json.loads(request["content"][0]["text"])["dossiers"][0]["article_id"])
            if len(attempted) == 2:
                raise TimeoutError("synthetic ambiguous result")
        return await original(**kwargs)

    transport.run = fail_second_comparison
    stopped = asyncio.run(executor.run(bid))
    assert stopped["state"] == "interrupted" and stopped["usage"]["unknown_calls"] == 1
    completed_before = {key: step["output_sha256"] for key, step in stopped["steps"].items()
                        if step["state"] == "validated"}
    assert len(completed_before) == 3
    current = upgrade_sdk_route(batch_case, monkeypatch)
    bind_batch_route(batch_case[1], bid, current[2])
    with pytest.raises(ValueError, match="uncertain_dispatch_acknowledgement"):
        executor.resume(bid, request_id="still-needs-ack")
    transport.run = original
    executor.resume(bid, request_id="explicit-new-sdk-resume", acknowledge_uncertain_dispatch=True)
    completed = asyncio.run(executor.run(bid))
    assert completed["state"] == "completed"
    assert transport.calls == ["dossier", "dossier", "comparison", "comparison"]
    assert all(completed["steps"][key]["output_sha256"] == digest for key, digest in completed_before.items())
    actual_sources = {}
    for key, step in completed["steps"].items():
        if key.startswith("comparison:"):
            unit = executor.store.get_unit(step["batch_id"], step["unit_id"])
            record = executor.store.get_result(unit["dispatch_id"])
            actual_sources[key] = record["provenance"]["sdk_version"]
    assert set(actual_sources.values()) == {batch_case[2].provenance.sdk_version, current[2].provenance.sdk_version}
    latest = upgrade_sdk_route(current, monkeypatch)
    bind_batch_route(batch_case[1], bid, latest[2])
    executor.resume(bid, request_id="second-sdk-upgrade")
    reused = asyncio.run(executor.run(bid))
    assert reused["state"] == "completed" and len(transport.calls) == 4
    for key, source_version in actual_sources.items():
        assert reused["steps"][key]["reuse"]["source_sdk_version"] == source_version
        assert reused["steps"][key]["reuse"]["current_sdk_version"] == latest[2].provenance.sdk_version


def test_reuse_identity_excludes_only_sdk_version(batch_case, monkeypatch):
    packet = preview(batch_case).packet
    module = api()
    old_a = module._route_generation(batch_case[2], "dossier")
    old_b = module._route_generation(batch_case[2], "comparison")
    current = upgrade_sdk_route(batch_case, monkeypatch)
    new_a = module._route_generation(current[2], "dossier")
    new_b = module._route_generation(current[2], "comparison")
    article = packet.articles[0]
    unit = dict(packet=packet.model_dump(), unit_id=module.comparison_units(packet)[0])
    hashes = tuple("a" * 64 for _ in packet.articles)
    first_a = dossier_key(article, image_versions=(), generation=old_a)
    first_b = comparison_key(unit, dossier_hashes=hashes, generation=old_b)
    assert dossier_key(article, image_versions=(), generation=new_a) == first_a
    assert comparison_key(unit, dossier_hashes=hashes, generation=new_b) == first_b
    for field in ("model", "prompt_version", "schema_version", "validator_version", "adapter_version",
                  "credential_reference", "sdk_package"):
        changed_a, changed_b = {**new_a, field: "different"}, {**new_b, field: "different"}
        assert dossier_key(article, image_versions=(), generation=changed_a) != first_a
        assert comparison_key(unit, dossier_hashes=hashes, generation=changed_b) != first_b
    for key, value in (("effort", "medium"), ("max_output_tokens", 1234)):
        changed = {**new_a, "parameters": {**new_a["parameters"], key: value}}
        assert dossier_key(article, image_versions=(), generation=changed) != first_a


def test_reused_comparison_uses_new_batch_authority_not_old_policy(batch_case):
    executor, transport, bid = setup(batch_case, selected_policy=policy(mode="suggest_only"))
    first = asyncio.run(executor.run(bid))
    assert first["state"] == "completed"
    assert not batch_case[0].execute("SELECT 1 FROM sa_article_link_provenance").fetchall()
    pre = preview(batch_case)
    assert pre.reusable_comparisons == 1
    approved = start(batch_case, pre, request_id="explicit-new-auto-policy", selected_policy=policy(mode="auto_eligible"))
    second = asyncio.run(executor.run(approved["batch_id"]))
    assert second["state"] == "completed" and second["usage"]["calls"] == 0
    assert transport.calls == ["dossier"] * 3 + ["comparison"]
    assert batch_case[0].execute("SELECT COUNT(*) FROM sa_article_link_provenance").fetchone()[0] == 1
    assert api().execution_state(batch_case[1], bid) == first


def test_comparison_cache_touch_failure_keeps_completed_answer(batch_case, monkeypatch):
    executor, transport, bid = setup(batch_case, selected_policy=policy(mode="suggest_only"))
    assert asyncio.run(executor.run(bid))["state"] == "completed"
    second = start(batch_case, preview(batch_case), request_id="reuse-touch-failure",
                   selected_policy=policy(mode="suggest_only"))
    def unavailable(*args, **kwargs):
        raise ValueError("review_comparison_cache_changed")
    monkeypatch.setattr(api(), "touch_comparison", unavailable)
    state = asyncio.run(executor.run(second["batch_id"]))
    assert state["state"] == "completed" and not state["errors"], state
    assert state["usage"]["calls"] == 0 and len(transport.calls) == 4


def test_comparison_cache_evidence_is_pinned_scoped_and_replaceable_after_a_miss(batch_case):
    from datetime import timedelta
    from src.sa import article_review_reuse as cache
    from src.sa.article_review_retention import _Inventory, article_review_reference_closure
    executor, transport, bid = setup(batch_case, selected_policy=policy(mode="suggest_only"))
    first = asyncio.run(executor.run(bid))
    pre = preview(batch_case)
    uid = pre.unit_fingerprints[0][0]
    generation = api()._route_generation(batch_case[2], "comparison")
    dossiers = tuple(transport.dossiers[a.article_id] for a in pre.packet.articles)
    entry, _, refs = cache.cached_comparison(executor.store, packet=pre.packet,
        unit_id=uid, dossiers=dossiers, generation=generation)
    owner = cache._owner(entry.cache_key)
    with executor.store._connection() as conn:
        inventory = _Inventory(conn)
        cutoff, reasons = inventory.owner_policy(("checkpoint", owner))
        assert cutoff == AT + timedelta(days=30) and reasons == ("cache",)
        closure = article_review_reference_closure(conn, article_ids=(pre.packet.articles[0].article_id,))
        assert all(ref.digest in {obj["digest"] for obj in closure["objects"]} for ref in refs)
    historical = {sha: executor.assets.read_blob(sha) for sha in (entry.record.output_sha256,
        *[step["output_sha256"] for step in first["steps"].values()])}
    with executor.store._connection(write=True) as conn:
        conn.execute("DELETE FROM sa_article_review_refs WHERE owner_type='checkpoint' AND owner_id=? AND digest=?",
                     (owner, entry.raw_sha256))
    assert preview(batch_case).reusable_comparisons == 0
    second = start(batch_case, preview(batch_case), request_id="replace-incomplete-cache",
                   selected_policy=policy(mode="suggest_only"))
    assert asyncio.run(executor.run(second["batch_id"]))["state"] == "completed"
    assert transport.calls == ["dossier"] * 3 + ["comparison"] * 2
    assert preview(batch_case).reusable_comparisons == 1
    assert all(executor.assets.read_blob(sha) == raw for sha, raw in historical.items())


def test_reused_comparison_crash_recovers_without_unknown_charge_or_dispatch(batch_case, monkeypatch):
    executor, transport, bid = setup(batch_case, selected_policy=policy(mode="suggest_only"))
    assert asyncio.run(executor.run(bid))["state"] == "completed"
    second = start(batch_case, preview(batch_case), request_id="reuse-crash", selected_policy=policy(mode="suggest_only"))
    record = api().record_stage
    def crash(*args, **kwargs):
        record(*args, **kwargs)
        raise FixtureAbort()
    monkeypatch.setattr(api(), "record_stage", crash)
    with pytest.raises(FixtureAbort):
        asyncio.run(executor.run(second["batch_id"]))
    monkeypatch.setattr(api(), "record_stage", record)
    executor.resume(second["batch_id"], request_id="recover-local-cache-write")
    state = asyncio.run(executor.run(second["batch_id"]))
    assert state["state"] == "completed" and state["usage"]["unknown_calls"] == 0
    assert state["usage"]["calls"] == 0 and len(transport.calls) == 4
