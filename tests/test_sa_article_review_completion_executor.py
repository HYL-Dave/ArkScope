"""Production owner shares bounded policy and journals every physical call."""

import asyncio
import json

import pytest

from src.sa.article_review_delivery import encode_result
from src.sa.article_review_route import review_wire_payload
from tests.test_sa_article_review_executor import setup, batch_case, private_config, policy


def one_article_scope():
    from src.sa.article_review_evidence import ResearchTarget, ReviewScope
    return ReviewScope(mode="articles", article_ids=("a000",),
                       targets=(ResearchTarget(level="market", target_key="US"),))


def test_a_specific_schema_feedback_and_all_rounds_survive_app_storage(batch_case):
    from src.sa.article_review_delivery import decode_result
    from src.sa.article_review_route import ReviewUnavailable
    from src.sa.article_review_completion_reader import read_completion

    executor, fake, bid = setup(batch_case, scope=one_article_scope(), kind="background",
        selected_policy=policy(completion={"version": "1", "max_repairs": 2}))
    run = fake.run
    requests, visible = [], []

    async def respond(*, route, request):
        requests.append(request)
        response = await run(route=route, request=request)
        wire = review_wire_payload(route, request=request, test_only=True)
        value = encode_result(response.raw_value, {**request, "content": wire["canonical_content"]})
        if request["stage"] == "dossier" and request["completion"]["round"] == 0:
            value["kinds"] = ["PRIVATE-UNKNOWN-TYPE"]
            value["claims"][0]["text"] = None
            with pytest.raises(ReviewUnavailable) as caught:
                decode_result(value, wire=wire, stage="dossier", limit=104857600)
            assert caught.value.failure.detail == "delivery_schema_invalid"
            assert len(caught.value.failure.repair_issues) == 2
            text = json.dumps(value)
            visible.append(text)
            return response.model_copy(update={"status": "invalid", "raw_json": None,
                "visible_output": text, "failure": caught.value.failure})
        text = json.dumps(value)
        visible.append(text)
        return response.model_copy(update={"visible_output": text})

    fake.run = respond
    state = asyncio.run(executor.run(bid))
    assert state["state"] == "completed", state
    assert len(requests) == state["usage"]["calls"] == 3
    assert [request["completion"]["round"] for request in requests] == [0, 1, 0]
    feedback = json.loads(requests[1]["content"][-1]["text"])["feedback"]
    assert {issue["location"] for issue in feedback["issues"]} == {"kinds.0", "claims.0.text"}
    assert "PRIVATE" not in json.dumps(feedback)
    step = state["steps"]["dossier:a000"]
    for index in (0, 1):
        page = read_completion(executor.store.db_path, batch_id=bid, unit_id=step["unit_id"],
            round=index, text_limit=4000, assets=executor.assets)
        assert page["status"] == "ok", page
        assert page["text"] == visible[index]
        assert page["answer_status"] == ("failed" if index == 0 else "validated")
    assert asyncio.run(executor.run(bid)) == state
    assert len(requests) == 3


def terminal_answers(fake, *, bad_stage="dossier", bad_rounds=1, interrupt_round=None):
    from src.sa.article_review_failures import ReviewFailure
    original = fake.run
    fake.kind = "background"
    calls = []
    interrupted = False
    async def run(*, route, request):
        nonlocal interrupted
        calls.append(request)
        round_number = request["completion"]["round"]
        if request["stage"] == bad_stage and round_number == interrupt_round and not interrupted:
            interrupted = True
            raise TimeoutError("fabricated unknown dispatch")
        result = await original(route=route, request=request)
        wire = review_wire_payload(route, request=request, test_only=True)
        delivered = encode_result(result.raw_value, {**request, "content": wire["canonical_content"]})
        if request["stage"] == bad_stage and round_number < bad_rounds:
            return result.model_copy(update={"status": "invalid", "raw_json": None,
                "visible_output": '{"incomplete":',
                "failure": ReviewFailure(kind="response_validation", detail="json_invalid")})
        return result.model_copy(update={"visible_output": json.dumps(delivered)})
    fake.run = run
    return calls


def with_complete_answer(executor, fake, *, forever=False, cancel=False):
    original = fake.run
    requests = []
    async def run(*, route, request):
        result = await original(route=route, request=request)
        requests.append(request)
        value = result.raw_value
        wire = review_wire_payload(route, request=request, test_only=True)
        delivered = encode_result(value, {**request, "content": wire["canonical_content"]})
        if request["stage"] == "dossier" and (forever or len(requests) == 1):
            value["coverage"]["paragraph_ids"] = ["missing"]
            delivered["coverage"]["paragraph_ids"] = ["p999"]
        visible = json.dumps(delivered)
        if cancel and len(requests) == 1:
            executor.cancel(executor._test_bid, request_id="cancel-completion")
        return result.model_copy(update={"raw_json": json.dumps(value), "visible_output": visible})
    fake.run = run
    return requests


def test_executor_semantic_repair_uses_new_journal_and_all_usage(batch_case):
    executor, fake, bid = setup(batch_case, selected_policy=policy(completion={"version": "1", "max_repairs": 2}))
    requests = with_complete_answer(executor, fake)
    state = asyncio.run(executor.run(bid))
    assert len(requests) == state["usage"]["calls"] == 5, state
    assert state["usage"]["input_tokens"] == 100 and state["usage"]["output_tokens"] == 50
    assert state["state"] == "completed"
    step = state["steps"]["dossier:a000"]
    assert len(step["attempts"]) == 2 and len(step["completion_rounds"]) == 2
    assert requests[0]["completion"]["round"] == 0 and requests[1]["completion"]["round"] == 1
    assert requests[1]["content"][:-1] == requests[0]["content"]
    assert asyncio.run(executor.run(bid)) == state
    assert len(requests) == 5


def test_executor_exhausts_content_without_ambiguous_dispatch(batch_case):
    executor, fake, bid = setup(batch_case, selected_policy=policy(completion={"version": "1", "max_repairs": 2}))
    requests = with_complete_answer(executor, fake, forever=True)
    state = asyncio.run(executor.run(bid))
    assert len(requests) == 9, state
    assert state["usage"]["unknown_calls"] == 0
    assert state["state"] != "interrupted"
    for article in ("a000", "a001", "a002"):
        step = state["steps"]["dossier:" + article]
        assert len(step["completion_rounds"]) == 3 and step["completion_stop"] == "exhausted"
    assert not state["receipts"]


def test_executor_cancellation_between_rounds_never_sends_repair(batch_case):
    executor, fake, bid = setup(batch_case, selected_policy=policy(completion={"version": "1", "max_repairs": 2}))
    executor._test_bid = bid
    requests = with_complete_answer(executor, fake, cancel=True)
    state = asyncio.run(executor.run(bid))
    assert state["state"] == "cancelled" and len(requests) == 1
    assert state["usage"]["input_tokens"] == 20


@pytest.mark.parametrize("stage", ["dossier", "comparison"])
def test_sdk_upgrade_resumes_interrupted_repair_without_reset_or_reacquisition(batch_case, monkeypatch, stage):
    from tests.test_sa_article_review_executor import upgrade_sdk_route
    executor, fake, bid = setup(batch_case, scope=one_article_scope(), selected_policy=policy(
        completion={"version": "1", "max_repairs": 2}))
    requests = terminal_answers(fake, bad_stage=stage, interrupt_round=1)
    prepared = []
    prepare = executor.image_preparer
    async def count(article, **kwargs):
        prepared.append(article.article_id)
        return await prepare(article, **kwargs)
    executor.image_preparer = count
    stopped = asyncio.run(executor.run(bid))
    assert stopped["state"] == "interrupted", stopped
    with pytest.raises(ValueError, match="acknowledgement_required"):
        executor.resume(bid, request_id="no-ack")
    route = upgrade_sdk_route(batch_case, monkeypatch)[2]
    from src.sa.article_review_batches import bind_batch_route
    bind_batch_route(executor.store, bid, route)
    executor.resume(bid, request_id="ack", acknowledge_uncertain_dispatch=True)
    final = asyncio.run(executor.run(bid))
    assert final["state"] == "completed", final
    assert len(requests) == final["usage"]["calls"] == 4
    assert [r["completion"]["round"] for r in requests if r["stage"] == stage] == [0, 1, 1]
    assert requests[-1]["generation"]["sdk_version"] == route.provenance.sdk_version
    assert prepared == ["a000"]


@pytest.mark.parametrize("stage", ["dossier", "comparison"])
@pytest.mark.parametrize("successful_round", [0, 2])
def test_retained_terminal_success_survives_sdk_upgrade_without_dispatch(batch_case, monkeypatch, stage, successful_round):
    from tests.test_sa_article_review_executor import FixtureAbort, api, upgrade_sdk_route
    from src.sa.article_review_batches import bind_batch_route
    executor, fake, bid = setup(batch_case, scope=one_article_scope(), selected_policy=policy(
        completion={"version": "1", "max_repairs": 2}))
    requests = terminal_answers(fake, bad_stage=stage, bad_rounds=successful_round)
    retain = executor._retain_completion_round
    def crash(*args, **kwargs):
        result = retain(*args, **kwargs)
        if args[3]["stage"] == stage and kwargs["validated"]:
            raise FixtureAbort()
        return result
    monkeypatch.setattr(executor, "_retain_completion_round", crash)
    with pytest.raises(FixtureAbort):
        asyncio.run(executor.run(bid))
    before = api().execution_state(executor.store, bid)
    assert before["usage"]["unknown_calls"] == 0
    for step in before["steps"].values():
        executor.store.recover_interrupted(step["batch_id"], executor_quiesced=True)
    monkeypatch.setattr(executor, "_retain_completion_round", retain)
    source_sdk = requests[-1]["generation"]["sdk_version"]
    route = upgrade_sdk_route(batch_case, monkeypatch)[2]
    bind_batch_route(executor.store, bid, route)
    executor.resume(bid, request_id="recover-known-response")
    final = asyncio.run(executor.run(bid))
    assert final["state"] == "completed", final
    assert len(requests) == final["usage"]["calls"] == 2 + successful_round
    assert final["usage"]["input_tokens"] == 20 * len(requests)
    key = next(key for key in final["steps"] if key.startswith(stage + ":"))
    step = final["steps"][key]
    unit = executor.store.get_unit(step["batch_id"], step["unit_id"])
    record = executor.store.get_result(unit["dispatch_id"])
    assert record["provenance"]["sdk_version"] == source_sdk


def test_cancellation_survives_completion_retention_failure(batch_case, monkeypatch):
    executor, fake, bid = setup(batch_case, selected_policy=policy(completion={"version": "1", "max_repairs": 2}))
    executor._test_bid = bid
    requests = with_complete_answer(executor, fake, cancel=True)
    def storage_error(*args, **kwargs):
        raise OSError("fabricated unavailable storage")
    monkeypatch.setattr(executor, "_retain_completion_round", storage_error)
    final = asyncio.run(executor.run(bid))
    assert final["state"] == "cancelled", final
    assert len(requests) == final["usage"]["calls"] == 1
    assert final["usage"]["input_tokens"] == 20


def test_unknown_dispatch_acknowledgement_does_not_reset_physical_call_cap(batch_case):
    executor, fake, bid = setup(batch_case, scope=one_article_scope(), failure="lost", selected_policy=policy(
        completion={"version": "1", "max_repairs": 2}))
    for index in range(3):
        stopped = asyncio.run(executor.run(bid))
        assert stopped["state"] == "interrupted" and len(fake.calls) == index + 1
        executor.resume(bid, request_id="ack-" + str(index), acknowledge_uncertain_dispatch=True)
    final = asyncio.run(executor.run(bid))
    assert len(fake.calls) == final["usage"]["calls"] == 3
    assert final["steps"]["dossier:a000"]["completion_stop"] == "call_limit"


def test_failed_round_checkpoint_is_always_pending_or_terminal(batch_case, monkeypatch):
    from tests.test_sa_article_review_executor import api
    executor, fake, bid = setup(batch_case, scope=one_article_scope(), selected_policy=policy(
        completion={"version": "1", "max_repairs": 2}))
    terminal_answers(fake)
    change = api()._change
    def checked(*args, **kwargs):
        state = change(*args, **kwargs)
        for step in state["steps"].values():
            if step.get("completion_rounds") and step["state"] == "failed":
                assert step.get("completion_stop"), "repairable answer was checkpointed as terminal failure"
        return state
    monkeypatch.setattr(api(), "_change", checked)
    assert asyncio.run(executor.run(bid))["state"] == "completed"


def test_known_failed_round_crash_resumes_without_uncertain_acknowledgement(batch_case, monkeypatch):
    from tests.test_sa_article_review_executor import api, FixtureAbort
    executor, fake, bid = setup(batch_case, scope=one_article_scope(), selected_policy=policy(
        completion={"version": "1", "max_repairs": 2}))
    calls = terminal_answers(fake)
    record = api().record_stage
    def crash(*args, **kwargs):
        value = record(*args, **kwargs)
        if kwargs["value"].get("failure") == "answer_not_validated":
            raise FixtureAbort()
        return value
    monkeypatch.setattr(api(), "record_stage", crash)
    with pytest.raises(FixtureAbort):
        asyncio.run(executor.run(bid))
    monkeypatch.setattr(api(), "record_stage", record)
    state = api().execution_state(executor.store, bid)
    executor.store.recover_interrupted(state["steps"]["dossier:a000"]["batch_id"], executor_quiesced=True)
    executor.resume(bid, request_id="known-failed-resume")
    final = asyncio.run(executor.run(bid))
    assert final["state"] == "completed", final
    assert len(calls) == final["usage"]["calls"] == 3


def test_known_answer_survives_route_change_after_dispatch(batch_case, monkeypatch):
    executor, fake, bid = setup(batch_case, scope=one_article_scope(), selected_policy=policy(
        completion={"version": "1", "max_repairs": 2}))
    calls = terminal_answers(fake)
    dispatch = executor._dispatch

    async def change_route(*args, **kwargs):
        response = await dispatch(*args, **kwargs)
        batch_case[4]["route_store"].set("sa_article_classification", "openai", "gpt-6-luna", "medium")
        return response

    monkeypatch.setattr(executor, "_dispatch", change_route)
    state = asyncio.run(executor.run(bid))
    assert len(calls) == state["usage"]["calls"] == 1
    assert state["usage"]["input_tokens"] == 20 and not state["receipts"]
    rows = state["steps"]["dossier:a000"].get("completion_rounds", [])
    assert len(rows) == 1
    record, response, _ = executor._retained_completion(bid, rows[0])
    assert response.visible_output == '{"incomplete":'
    assert record["request_sha256"] == rows[0]["request_sha256"]


def test_known_answer_survives_route_change_before_transport_returns(batch_case):
    executor, fake, bid = setup(batch_case, scope=one_article_scope(), selected_policy=policy(
        completion={"version": "1", "max_repairs": 2}))
    calls = terminal_answers(fake)
    run = fake.run

    async def change_route(**kwargs):
        response = await run(**kwargs)
        batch_case[4]["route_store"].set("sa_article_classification", "openai", "gpt-6-luna", "medium")
        return response

    fake.run = change_route
    state = asyncio.run(executor.run(bid))
    assert len(calls) == state["usage"]["calls"] == 1
    assert state["usage"]["input_tokens"] == 20 and not state["receipts"]
    rows = state["steps"]["dossier:a000"].get("completion_rounds", [])
    assert len(rows) == 1
    record, response, _ = executor._retained_completion(bid, rows[0])
    assert response.visible_output == '{"incomplete":'
    assert record["request_sha256"] == rows[0]["request_sha256"]


def test_cancellation_preserves_terminal_answer_and_reported_usage(batch_case, tmp_path):
    from tests.test_sa_article_review_uncapped_budget import uncapped_case

    executor, fake, bid = setup(uncapped_case(batch_case, tmp_path), scope=one_article_scope(),
        selected_policy=policy(completion={"version": "1", "max_repairs": 2}))
    calls = terminal_answers(fake, bad_rounds=0)
    run = fake.run

    async def cancel_then_return(**kwargs):
        response = await run(**kwargs)
        executor.cancel(bid, request_id="cancel-before-known-overrun")
        return response.model_copy(update={"usage": response.usage.model_copy(update={"input_tokens": 1_000_001})})

    fake.run = cancel_then_return
    state = asyncio.run(executor.run(bid))
    assert len(calls) == state["usage"]["calls"] == 1 and not state["receipts"]
    assert state["usage"]["input_tokens"] == 1_000_001
    assert len(state["steps"]["dossier:a000"]["completion_rounds"]) == 1
    assert state["state"] == "cancelled"


def test_known_response_settlement_and_answer_pin_share_one_checkpoint(batch_case, monkeypatch):
    from tests.test_sa_article_review_executor import api

    executor, fake, bid = setup(batch_case, scope=one_article_scope(), selected_policy=policy(
        completion={"version": "1", "max_repairs": 2}))
    calls = terminal_answers(fake)
    change = api()._change

    def checked(*args, **kwargs):
        state = change(*args, **kwargs)
        pinned = {row["batch_id"] for step in state["steps"].values()
                  for row in step.get("completion_rounds", [])}
        for batch_id, entry in state["token_reservations"].items():
            if entry["accounted"]:
                assert batch_id in pinned, "known usage was committed without its received answer"
        return state

    monkeypatch.setattr(api(), "_change", checked)
    final = asyncio.run(executor.run(bid))
    assert final["state"] == "completed" and len(calls) == final["usage"]["calls"] == 3
