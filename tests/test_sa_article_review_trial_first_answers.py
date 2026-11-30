"""Native one-answer scheduling; all providers and account stores are synthetic."""

import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
import inspect
import json
import time

import pytest

from src.sa import article_review_completion as completion
from tests import test_sa_article_review_trial_real as real_fixtures
from tests.test_sa_article_review_completion_trial import bounded
from tests.test_sa_article_review_completion_seeds import (
    approve, configured as seed_case, execute as seed_execute, grant as seed_grant,
    runner as seed_runner,
)
from tests.test_sa_article_review_dossiers import assets
from tests.test_sa_article_review_trial_entry import (
    build_stage, fake_openai, private_config, runner, setup_trial, validate_stage,
)
from tests.test_sa_article_review_trial_real import SDKPeer, attempts, configured, prepared_input
from tests.test_sa_article_review_trial_refresh import chatgpt_client, offline_auth, official_trial
from tools.dev.sa_review_trial import contracts, controller, real
from tools.dev.sa_review_trial.accounts import AccountGate
from tools.dev.sa_review_trial.rounds import physical_attempts


@pytest.fixture(autouse=True)
def completion_peer(monkeypatch):
    encode = real_fixtures.encode_result
    def encode_source(value, request):
        source = deepcopy(request)
        meta = completion.check_request(source)
        if meta is not None and meta.round:
            source["content"].pop()
        return encode(value, source)
    # The offline inverse encodes source evidence, not the appended repair packet.
    monkeypatch.setattr(real_fixtures, "encode_result", encode_source)


def options(function, value=True):
    # Exercise legacy behavior during RED rather than failing only on a keyword.
    return {"defer_repairs": value} if "defer_repairs" in inspect.signature(function).parameters else {}


def step(run, transport, value=True):
    return asyncio.run(run.run_stage("P1", "A", inputs={"stage": "dossier"},
        build=build_stage, validate=validate_stage, transport=transport,
        **options(run.run_stage, value)))


def deferred_type():
    cls = getattr(real, "StageDeferred", None)
    assert isinstance(cls, type) and issubclass(cls, Exception), "missing typed harmless stage deferral"
    return cls


def real_case(tmp_path, assets, *, concurrency=1, count=2, input_tokens=100_000_000):
    case = configured(tmp_path, prepared_input(assets, layout="independent", count=count),
        max_concurrency=concurrency, input_tokens=input_tokens)
    raw = case.auth.model_dump(mode="json")
    raw["id"] += "-bounded"
    for row in raw["rows"]:
        row["completion"] = {"version": "1", "max_repairs": 2}
    case.auth = contracts.TrialAuthorization.model_validate_json(json.dumps(raw))
    approve(case.ledger, case.auth)
    case.runner = controller.TrialRunner(case.ledger, case.auth.id,
        credential_store=case.ctx["credential_store"], token_store=case.ctx["token_store"], clock=lambda: 3.0)
    return case


def peer_for(case, defects=()):
    sent = []
    def mutate(key, wire):
        call = (key, peer.canonical_requests[key]["completion"]["round"])
        sent.append(call)
        if call in defects:
            wire.clear()
    peer = SDKPeer(case.inputs, mutate_wire=mutate)
    return peer, sent


async def schedule(case, peer, **kwargs):
    return await real.run_real(case.runner, case.inputs, run_notes=case.notes,
        transport_for=peer.transport_for, **options(real.run_real), **kwargs)


def test_opt_in_interfaces_are_explicit_and_default_false():
    for function in (controller.TrialRunner.run_stage, real.run_real):
        parameter = inspect.signature(function).parameters.get("defer_repairs")
        assert parameter is not None and parameter.default is False
    deferred_type()


def test_pending_return_precedes_repair_construction_and_releases_native_slot(tmp_path, monkeypatch):
    _, _, auth, ledger, contexts, _ = setup_trial(tmp_path, bounded)
    transport, client = fake_openai()
    good = client.reply.model_copy(deep=True)
    client.reply.output[0].content[0].text = '{"broken":'
    def forbidden(*args, **kwargs):
        pytest.fail("next repair was constructed before deferred return")
    with runner(ledger, contexts) as run:
        with monkeypatch.context() as patch:
            patch.setattr(completion, "repair_request", forbidden)
            assert step(run, transport) is None
        first = deepcopy(run._grant()["attempts"]["P1/A"])
        assert first["completion_stop"] == "pending" and first["completion"]["round"] == 0
        assert first["diagnostic_artifact"] and first["input_tokens"] == 123
        assert not run._active and len(client.calls) == client.closed == 1
        client.reply = good
        assert step(run, transport) is not None
        final = run._grant()["attempts"]["P1/A"]
        assert final["rounds"] == [{key: value for key, value in first.items() if key != "rounds"}]
        assert final["completion"]["parent_request_sha256"] == first["request_sha256"]
        assert final["completion"]["round"] == 1 and len(client.calls) == 2
        assert controller._charge(run._grant(), "P1", "input_tokens") == 246
    assert ledger.read()["grants"][auth.id]["status"] == "closed"


@pytest.mark.parametrize("max_repairs", [0, 1, 2])
def test_each_step_sends_once_and_exhaustion_cannot_reset(tmp_path, max_repairs):
    def policy(rows):
        rows[0]["completion"] = {"version": "1", "max_repairs": max_repairs}
    _, _, _, ledger, contexts, _ = setup_trial(tmp_path, policy)
    transport, client = fake_openai()
    client.reply.output[0].content[0].text = '{"broken":'
    with runner(ledger, contexts) as run:
        for index in range(max_repairs + 1):
            assert step(run, transport) is None
            last = run._grant()["attempts"]["P1/A"]
            assert len(client.calls) == index + 1
            assert last["completion"]["round"] == index
            assert last["completion_stop"] == ("exhausted" if index == max_repairs else "pending")
        with pytest.raises(ValueError, match="trial_attempt_consumed"):
            step(run, transport)
        assert [item["ordinal"] for item in physical_attempts(last)] == list(range(1, max_repairs + 2))


def test_noncontent_is_terminal_even_in_deferred_mode(tmp_path):
    _, _, _, ledger, contexts, _ = setup_trial(tmp_path, bounded)
    async def lost():
        raise ConnectionError("fabricated unavailable delivery")
    transport, client = fake_openai(action=lost)
    with runner(ledger, contexts) as run:
        assert step(run, transport) is None
        assert run._grant()["attempts"]["P1/A"]["completion_stop"] == "non_content"
        with pytest.raises(ValueError, match="trial_attempt_consumed"):
            step(run, transport)
    assert len(client.calls) == 1


def test_seed_import_yields_without_new_send_or_repair_construction(tmp_path, monkeypatch):
    case = seed_case(tmp_path)
    case.client.reply.output[0].content[0].text = '{"broken":'
    def forbidden(*args, **kwargs):
        pytest.fail("seed import constructed a repair before yielding")
    with seed_runner(case) as run:
        with monkeypatch.context() as patch:
            patch.setattr(completion, "repair_request", forbidden)
            assert seed_execute(case, run, **options(run.run_stage)) is None
        assert len(case.client.calls) == 0 and not run._active
        assert seed_grant(case)["attempts"]["P1/A"]["kind"] == "historical_seed"
        assert controller._charge(seed_grant(case), "P1", "input_tokens") == 0
        for index in (1, 2):
            assert seed_execute(case, run, seed=None, **options(run.run_stage)) is None
            assert len(case.client.calls) == index
        last = seed_grant(case)["attempts"]["P1/A"]
        assert last["completion_stop"] == "exhausted" and last["completion"]["round"] == 2
        assert len(physical_attempts(last)) == 2


def test_budget_pause_after_yield_preserves_history_and_charges_once(tmp_path):
    def limited(rows):
        bounded(rows)
        rows[0]["input_tokens"] = 1_050_000
    _, _, auth, ledger, contexts, _ = setup_trial(tmp_path, limited)
    transport, client = fake_openai()
    good = client.reply.model_copy(deep=True)
    client.reply.output[0].content[0].text = '{"broken":'
    with runner(ledger, contexts) as run:
        assert step(run, transport) is None
        before = deepcopy(run._grant()["attempts"])
        with pytest.raises(ValueError, match="trial_budget_paused"):
            run.preflight_budget("P1", "A")
        assert run._grant()["attempts"] == before and len(client.calls) == 1
    grant = ledger.read()["grants"][auth.id]
    addition = dict(row_id="P1", request_id="priority-topup", approval_reference="priority-budget",
        input_tokens=246, output_tokens=0)
    approval = contracts.TrialApproval(authorization_sha256=contracts.value_digest([grant["sha256"], addition]),
        approval_reference=addition["approval_reference"], phase="synthetic")
    controller.top_up(ledger, auth.id, **addition, approval=approval)
    client.reply = good
    with runner(ledger, contexts) as run:
        assert step(run, transport) is not None
        assert controller._charge(run._grant(), "P1", "input_tokens") == 246
    assert len(client.calls) == 2


@pytest.mark.parametrize("concurrency", [1, 2])
def test_ready_first_answers_and_new_b_precede_repairs_with_capacity_one(tmp_path, assets, concurrency):
    case = real_case(tmp_path, assets, concurrency=concurrency)
    peer, sent = peer_for(case, {("P1/A0001", 0)})
    gate = AccountGate.create(tmp_path / "fabricated-account", {"a" * 64: 1})
    exits = []
    @asynccontextmanager
    async def scope(row, sid):
        async with gate.lease("a" * 64, row + "/" + sid, deadline=time.monotonic() + 15) as lease:
            yield
            last = attempts(case)[row + "/" + sid]
            assert last["diagnostic_artifact"] and not case.runner._active
            exits.append((sid, last["completion"]["round"], last["completion_stop"]))
            lease.complete()
    with case.runner:
        asyncio.run(schedule(case, peer, stage_scope=scope))
    assert sent == [("P1/A0001", 0), ("P1/A0002", 0), ("P1/B0002", 0),
        ("P1/A0001", 1), ("P1/B0001", 0)]
    assert exits[0] == ("A0001", 0, "pending")
    assert len(exits) == 5 and all(item["status"] == "validated" for item in attempts(case).values())
    state = gate.inspect("a" * 64)
    assert not state["quarantined"] and state["slots"][0]["state"] == "idle"
    assert [event["event"] for event in state["events"]] == ["acquired", "released"] * 5


def test_invalid_a_never_unlocks_b_and_repair_cap_remains_two(tmp_path, assets):
    case = real_case(tmp_path, assets)
    peer, sent = peer_for(case, {("P1/A0001", index) for index in range(3)})
    with case.runner:
        asyncio.run(schedule(case, peer))
    assert sent == [("P1/A0001", 0), ("P1/A0002", 0), ("P1/B0002", 0),
        ("P1/A0001", 1), ("P1/A0001", 2)]
    assert case.notes["P1/B0001"]["reason_code"] == "trial_dependency_unavailable"
    assert "P1/B0001" not in attempts(case)


def test_first_answer_concurrency_is_preserved_and_repair_unlocks_priority_b(tmp_path, assets):
    case = real_case(tmp_path, assets, concurrency=2)
    peer, sent = peer_for(case, {("P1/A0001", 0), ("P1/A0002", 0)})
    original = peer.transport_for
    async def run():
        both = asyncio.Event()
        started = set()
        def factory(row, sid):
            transport = original(row, sid)
            dispatch = transport.run
            async def delivered(**kwargs):
                if kwargs["request"]["completion"]["round"] == 0 and sid.startswith("A"):
                    started.add(sid)
                    if len(started) == 2:
                        both.set()
                    await both.wait()
                return await dispatch(**kwargs)
            transport.run = delivered
            return transport
        peer.transport_for = factory
        await asyncio.wait_for(schedule(case, peer), 15)
    with case.runner:
        asyncio.run(run())
    assert set(sent[:2]) == {("P1/A0001", 0), ("P1/A0002", 0)}
    assert sent[2:] == [("P1/A0001", 1), ("P1/B0001", 0), ("P1/A0002", 1), ("P1/B0002", 0)]


def test_denied_comparison_repair_leaves_slot_and_exclusion_for_new_first(tmp_path, assets):
    declined = deferred_type()
    case = real_case(tmp_path, assets, concurrency=2)
    peer, sent = peer_for(case, {("P1/A0001", 0), ("P1/B0002", 0)})
    denials = []
    gate = AccountGate.create(tmp_path / "deferral-account", {"b" * 64: 1})
    @asynccontextmanager
    async def scope(row, sid):
        denied = False
        async with gate.lease("b" * 64, row + "/" + sid, deadline=time.monotonic() + 15) as lease:
            before = case.runner._grant()
            current = before["attempts"]
            if sid == "B0002" and row + "/" + sid in current and (
                    current.get("P1/B0001", {}).get("status") != "validated"):
                denials.append(sid)
                denied = True
                assert case.runner._grant() == before
            else:
                yield
            lease.complete()
        if denied:
            raise declined()
    with case.runner:
        asyncio.run(asyncio.wait_for(schedule(case, peer, stage_scope=scope), 15))
    assert denials and len(denials) < 10
    assert sent == [("P1/A0001", 0), ("P1/A0002", 0), ("P1/B0002", 0),
        ("P1/A0001", 1), ("P1/B0001", 0), ("P1/B0002", 1)]
    state = gate.inspect("b" * 64)
    assert not state["quarantined"] and state["slots"][0]["state"] == "idle"
    assert [event["event"] for event in state["events"]] == ["acquired", "released"] * (6 + len(denials))


def test_pre_entry_deferral_does_not_run_callbacks_or_consume_attempt(tmp_path, assets):
    declined = deferred_type()
    case = real_case(tmp_path, assets)
    peer, sent = peer_for(case)
    denied, hooks = [], []
    @asynccontextmanager
    async def scope(row, sid):
        if sid == "A0001" and not denied:
            denied.append(True)
            assert not attempts(case)
            raise declined()
        yield
    def before(row, sid):
        hooks.append(sid)
    with case.runner:
        asyncio.run(schedule(case, peer, stage_scope=scope, before_stage=before))
    assert [key for key, _ in sent] == ["P1/A0002", "P1/B0002", "P1/A0001", "P1/B0001"]
    assert hooks == ["A0002", "B0002", "A0001", "B0001"]


@pytest.mark.parametrize("fault", ["grant", "attempt", "body", "exit"])
def test_deferral_after_state_change_or_body_entry_is_not_requeued(tmp_path, assets, fault):
    declined = deferred_type()
    case = real_case(tmp_path, assets)
    peer, sent = peer_for(case)
    @asynccontextmanager
    async def scope(row, sid):
        if fault in {"grant", "attempt"}:
            with case.ledger.edit() as state:
                grant = state["grants"][case.auth.id]
                if fault == "grant":
                    grant["reason"] = "fabricated-change"
                else:
                    grant["attempts"][row + "/" + sid] = {"status": "fabricated-change"}
            raise declined()
        yield
        if fault == "exit":
            raise declined()
    def before(row, sid):
        if fault == "body":
            raise declined()
    with case.runner, pytest.raises(ValueError, match="trial_stage_deferral_invalid"):
        asyncio.run(schedule(case, peer, stage_scope=scope, before_stage=before))
    assert len(sent) == int(fault == "exit")


def test_cancel_while_all_work_is_deferred_has_no_attempt_or_native_slot(tmp_path, assets):
    declined = deferred_type()
    case = real_case(tmp_path, assets)
    peer, sent = peer_for(case)
    async def run():
        refused = asyncio.Event()
        @asynccontextmanager
        async def scope(row, sid):
            refused.set()
            raise declined()
            yield
        task = asyncio.create_task(schedule(case, peer, stage_scope=scope))
        await refused.wait()
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    with case.runner:
        asyncio.run(run())
        assert not attempts(case) and not case.runner._active
    assert not sent


def test_expiry_while_deferred_is_not_extended_by_scheduler(tmp_path, assets):
    declined = deferred_type()
    case = real_case(tmp_path, assets)
    peer, sent = peer_for(case)
    now = [3.0]
    case.runner.clock = lambda: now[0]
    @asynccontextmanager
    async def scope(row, sid):
        now[0] = 1001.0
        raise declined()
        yield
    with case.runner, pytest.raises(ValueError, match="trial_authorization_expired"):
        asyncio.run(schedule(case, peer, stage_scope=scope))
    assert not sent and not attempts(case)


def test_sibling_finalization_is_not_attributed_to_declined_stage(tmp_path, assets):
    declined = deferred_type()
    case = real_case(tmp_path, assets, concurrency=2)
    peer, sent = peer_for(case)
    async def run():
        finished = asyncio.Event()
        denials = []
        @asynccontextmanager
        async def scope(row, sid):
            if sid == "A0001" and not denials:
                await finished.wait()
                assert attempts(case)["P1/A0002"]["status"] == "validated"
                denials.append(sid)
                raise declined()
            yield
            if sid == "A0002":
                finished.set()
        await asyncio.wait_for(schedule(case, peer, stage_scope=scope), 15)
        assert denials == ["A0001"]
    with case.runner:
        asyncio.run(run())
    assert len(sent) == 4 and all(item["status"] == "validated" for item in attempts(case).values())


@pytest.mark.parametrize("kind", ["subclass", "value_error", "default_false"])
def test_only_exact_opt_in_deferral_is_requeued(tmp_path, assets, kind):
    class Subclass(deferred_type()):
        pass
    error = (Subclass() if kind == "subclass" else ValueError("trial_stage_deferred")
        if kind == "value_error" else deferred_type()())
    case = real_case(tmp_path, assets)
    peer, sent = peer_for(case)
    @asynccontextmanager
    async def scope(row, sid):
        raise error
        yield
    with case.runner, pytest.raises(type(error)) as caught:
        asyncio.run(real.run_real(case.runner, case.inputs, run_notes=case.notes,
            transport_for=peer.transport_for, stage_scope=scope, defer_repairs=kind != "default_false"))
    assert caught.value is error and not sent and not attempts(case)


def test_explicit_default_still_completes_all_rounds_in_one_call(tmp_path):
    _, _, _, ledger, contexts, _ = setup_trial(tmp_path, bounded)
    transport, client = fake_openai()
    client.reply.output[0].content[0].text = '{"broken":'
    with runner(ledger, contexts) as run:
        assert step(run, transport, value=False) is None
        assert run._grant()["attempts"]["P1/A"]["completion_stop"] == "exhausted"
    assert len(client.calls) == 3


def test_resumed_round_resets_refresh_state_but_retains_first_refresh(tmp_path):
    _, auth, ledger, contexts, tokens = official_trial(tmp_path)
    raw = auth.model_dump(mode="json")
    raw["id"] += "-bounded"
    raw["rows"][4]["completion"] = {"version": "1", "max_repairs": 2}
    auth = contracts.TrialAuthorization.model_validate_json(json.dumps(raw))
    approve(ledger, auth)
    transport, client = chatgpt_client()
    good = client.reply.model_copy(deep=True)
    client.reply.output[0].content[0].text = '{"broken":'
    context = contexts["P5"]
    with controller.TrialRunner(ledger, auth.id, credential_store=context["credential_store"],
            token_store=tokens, official_refresh_credential_id="local:1", clock=lambda: 3.0) as run:
        async def invoke():
            return await run.run_stage("P5", "A", inputs={"stage": "dossier"}, build=build_stage,
                validate=validate_stage, transport=transport, defer_repairs=True)
        assert asyncio.run(invoke()) is None
        first = deepcopy(run._grant()["attempts"]["P5/A"])
        assert first["token_refresh"]["status"] == "saved"
        async def delivered():
            assert "token_refresh" not in run._grant()["attempts"]["P5/A"]
            return good
        client.action = delivered
        assert asyncio.run(invoke()) is not None
        last = run._grant()["attempts"]["P5/A"]
        assert last["rounds"][0]["token_refresh"] == first["token_refresh"]
        assert "token_refresh" not in last
    assert len(tokens.saves) == 1 and len(client.calls) == client.closed == 2


def test_budget_stop_does_not_mark_existing_pending_answer_as_not_run(tmp_path, assets):
    case = real_case(tmp_path, assets, input_tokens=1_050_000)
    peer, sent = peer_for(case, {("P1/A0001", 0)})
    with case.runner, pytest.raises(ValueError, match="^trial_budget_paused$"):
        asyncio.run(schedule(case, peer))
    saved = attempts(case)
    assert sent == [("P1/A0001", 0)]
    assert saved["P1/A0001"]["completion_stop"] == "pending"
    assert "P1/A0001" not in case.notes
    assert case.notes["P1/A0002"]["reason_code"] == "trial_budget_paused"
    row = next(item for item in real.real_report(case.auth, saved, case.inputs, case.notes)
        if item["row_id"] == "P1")
    assert row["usage"]["charged"]["input_tokens"] == 123
