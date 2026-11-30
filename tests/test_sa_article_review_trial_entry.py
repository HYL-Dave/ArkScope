"""Development-only admission; all accounts, grants and clients are synthetic."""

import importlib
import asyncio
from copy import deepcopy
from dataclasses import replace
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.test_sa_article_review_route import CHANNELS, api, context, private_config, request, ceiling


ROOT = Path(__file__).resolve().parents[1]


def trial():
    assert (ROOT / "tools/dev/sa_review_trial/controller.py").is_file(), "missing development controller"
    return importlib.import_module("tools.dev.sa_review_trial.controller")


def test_default_dispatch_admission_is_typed_and_denied(tmp_path):
    mod = api()
    assert hasattr(mod, "DispatchAdmission"), "missing default-deny in-process interface"
    route = mod.resolve_review_route(**context(tmp_path))
    req = request(route=route)
    admitted = mod.admit_review_payload(route, request=req, ceiling=ceiling(route, req))
    route._dispatch_admission = mod.DispatchAdmission()
    with pytest.raises(mod.ReviewUnavailable, match="review_live_admission_required"):
        mod.review_wire_payload(route, request=admitted)
    assert "dispatch_admission" not in route.model_dump_json()


def build_stage(route, inputs, dependencies):
    budget = route.receipt.limits.max_budget_usd
    generation = api().review_generation(route, stage=inputs["stage"],
        max_output_tokens=8192, max_budget_usd=budget)
    req = request(inputs["stage"], route=route)
    if inputs["stage"] == "dossier":
        from tests.sa_review_delivery_fixtures import _MemoryAssets
        from tests.test_sa_article_review_dossiers import make_article, prepare, request as dossier_request
        assets = _MemoryAssets()
        article = make_article(body="complete retained text " + "x" * 72500).model_copy(
            update={"article_id": "synthetic"})
        req.update(dossier_request(article, prepare(article, assets), assets, generation))
    if inputs["stage"] == "comparison":
        assert set(dependencies) == {"A"}
        req["content"].append(dict(type="text", text=json.dumps(dependencies, sort_keys=True)))
    req["generation"] = generation
    return req


def validate_stage(inputs, dependencies, result):
    from tools.dev.sa_review_trial.contracts import StageEvidence
    return StageEvidence(value=result.raw_value, pixel_probe_sha256="9" * 64)


def setup_trial(tmp_path, mutate=None, *, phase="synthetic"):
    mod = trial()
    from tools.dev.sa_review_trial import contracts as c
    from tools.dev.sa_review_trial.ledger import TrialLedger
    contexts, rows = {}, []
    for index, channel in enumerate(CHANNELS):
        directory = tmp_path / ("account-" + str(index))
        directory.mkdir()
        ctx = context(directory, channel)
        for model in (("gpt-6-luna", "gpt-6.1-sol") if channel[0] == "openai" else
                      ("claude-haiku-5-5", "claude-sonnet-5-5")):
            row_id = "P" + str(len(rows) + 1)
            receipt = deepcopy(ctx["admission_records"][0])
            receipt["pairing"].update(model=model, effort="medium" if channel[0] == "openai" else "high")
            price = None
            if channel[2] == "claude":
                receipt["limits"]["max_budget_usd"] = .2 if "haiku" in model else 1.0
                price = dict(provider="anthropic", model=model, source="synthetic-minima",
                    as_of="2026-10-24", method="synthetic-test-only",
                    input_usd_per_million_tokens_min=1.0, output_usd_per_million_tokens_min=1.0)
            stages = []
            for sid, stage in (("A", "dossier"), ("B", "comparison")):
                stages.append(dict(id=sid, stage=stage, input_sha256=c.value_digest({"stage": stage}),
                    builder_sha256=c.callable_digest(build_stage), validator_sha256=c.callable_digest(validate_stage),
                    dependencies=[] if sid == "A" else ["A"], max_output_tokens=8192))
            rows.append(dict(id=row_id, receipt=receipt, input_tokens=10_000_000,
                output_tokens=10_000_000, stages=stages, claude_price_basis=price))
            contexts[row_id] = ctx
    if mutate:
        mutate(rows)
    ledger = TrialLedger.create(tmp_path / "private")
    auth = c.TrialAuthorization.model_validate_json(json.dumps(dict(
        id="synthetic-grant", phase=phase, approval_reference="synthetic-conversation-approval",
        ledger_instance_id=ledger.read()["instance_id"],
        frozen_code=c.code_identity().model_dump(), issued_at=1.0, expires_at=1000.0, rows=rows,
        row_approval_references={r["id"]: "synthetic-row-approval" for r in rows} if phase == "real" else {})))
    approval = c.TrialApproval(authorization_sha256=c.value_digest(auth.model_dump(mode="json")),
        approval_reference=auth.approval_reference, phase=auth.phase)
    mod.issue(ledger, authorization=auth, approval=approval, now=2.0)
    # Each fake account store is explicitly scoped to its row; real callers use
    # the same application stores, never an "active" wrapper.
    return mod, c, auth, ledger, contexts, approval


def runner(ledger, contexts, row="P1", **kwargs):
    return trial().TrialRunner(ledger, "synthetic-grant",
        credential_store=contexts[row]["credential_store"], token_store=contexts[row]["token_store"],
        clock=kwargs.pop("clock", lambda: 3.0), **kwargs)


def fake_openai(model="gpt-6-luna", stage="dossier", *, action=None):
    from tests.test_sa_article_review_openai_api import FakeClient, response
    from src.auth_drivers.article_review_openai_api import OpenAIReviewTransport
    # Model-owned wire only; host identity is reconstructed from build_stage's source.
    raw = (dict(kinds=["mixed"], named_subjects=[], claims=[],
        coverage=dict(paragraph_ids=[], image_ref_ids=[], gaps=[])) if stage == "dossier" else
        dict(stock_relations=[], other_relations=[], rejected_stock_roles=[],
             abstentions=[], target_gap_assessments=[]))
    reply = response(raw)
    reply.model = model
    client = FakeClient(reply)
    client.action = action
    return OpenAIReviewTransport(client=client), client


def execute(run, stage="A", transport=None, row="P1"):
    return asyncio.run(run.run_stage(row, stage, inputs={"stage": "dossier" if stage == "A" else "comparison"},
        build=build_stage, validate=validate_stage, transport=transport))


def test_closed_grant_is_permanent_even_with_unused_calls(tmp_path):
    _, _, _, ledger, contexts, _ = setup_trial(tmp_path)
    with runner(ledger, contexts):
        pass
    with pytest.raises(ValueError, match="trial_closed"):
        with runner(ledger, contexts):
            pytest.fail("closed grant reopened")


def test_attempt_is_persistent_and_cannot_be_reissued(tmp_path):
    mod, _, auth, ledger, contexts, approval = setup_trial(tmp_path)
    transport, client = fake_openai()
    with runner(ledger, contexts) as run:
        assert execute(run, transport=transport).value["article_id"] == "synthetic"
        with pytest.raises(ValueError, match="trial_attempt_consumed"):
            execute(run, transport=transport)
        assert len(client.calls) == 1
    reloaded = type(ledger).open(ledger.root)
    assert reloaded.read()["grants"][auth.id]["attempts"]["P1/A"]["input_tokens"] == 123
    with pytest.raises(ValueError, match="trial_authorization_exists"):
        mod.issue(reloaded, authorization=auth, approval=approval, now=4.0)
    with pytest.raises(FileExistsError):
        type(ledger).create(ledger.root)


def test_failed_stage_keeps_reservation_and_blocks_stage_b(tmp_path):
    _, _, _, ledger, contexts, _ = setup_trial(tmp_path)
    async def fail():
        raise ConnectionError("untrusted provider text secret=not-for-evidence")
    transport, client = fake_openai(action=fail)
    with runner(ledger, contexts) as run:
        assert execute(run, transport=transport) is None
        with pytest.raises(ValueError, match="trial_dependency_unavailable"):
            execute(run, "B", transport=transport)
    attempt = ledger.read()["grants"]["synthetic-grant"]["attempts"]["P1/A"]
    assert attempt["input_tokens"] is None
    assert attempt["reservation"]["input_tokens"] > 0
    assert "untrusted provider" not in (ledger.root / "state.json").read_text()
    assert len(client.calls) == 1


def test_synthetic_success_does_not_release_real_phase(tmp_path):
    _, _, _, ledger, contexts, _ = setup_trial(tmp_path)
    with runner(ledger, contexts) as run:
        execute(run, transport=fake_openai()[0])
        execute(run, "B", transport=fake_openai(stage="comparison")[0])
    receipt = trial().private_capability_receipt(ledger, "synthetic-grant", "P1")
    assert receipt.status == "live_passed"
    assert contexts["P1"]["admission_records"][0]["status"] == "fixture_passed"
    with pytest.raises(ValueError, match="trial_closed"):
        with runner(ledger, contexts):
            pytest.fail("private evidence reopened closed trial")


def test_scope_hashes_checked_before_dispatch(tmp_path):
    _, _, _, ledger, contexts, _ = setup_trial(tmp_path)
    transport, client = fake_openai()
    with runner(ledger, contexts) as run:
        with pytest.raises(ValueError, match="trial_input_changed"):
            asyncio.run(run.run_stage("P1", "A", inputs={"stage": "dossier", "extra": True},
                build=build_stage, validate=validate_stage, transport=transport))
    assert not client.calls


def test_restart_after_crash_closes_instead_of_resetting_attempt(tmp_path):
    _, _, _, ledger, contexts, _ = setup_trial(tmp_path)
    run = runner(ledger, contexts).__enter__()
    execute(run, transport=fake_openai()[0])
    # Simulate the only OS effect of death: flock is released; the durable
    # running record remains. The new controller must not call __exit__ for it.
    ledger.release_session(run._session)
    run._session = None
    reloaded = type(ledger).open(ledger.root)
    with pytest.raises(ValueError, match="trial_interrupted_recovery"):
        with runner(reloaded, contexts):
            pytest.fail("crashed grant resumed")
    state = reloaded.read()["grants"]["synthetic-grant"]
    assert state["status"] == "closed" and state["reason"] == "interrupted_recovery"
    assert state["attempts"]["P1/A"]["input_tokens"] == 123


def test_concurrent_session_is_rejected(tmp_path):
    _, _, _, ledger, contexts, _ = setup_trial(tmp_path)
    with runner(ledger, contexts):
        with pytest.raises(ValueError, match="trial_concurrent_execution"):
            with runner(type(ledger).open(ledger.root), contexts):
                pytest.fail("concurrent session admitted")


def test_expiry_is_terminal(tmp_path):
    _, _, _, ledger, contexts, _ = setup_trial(tmp_path)
    with pytest.raises(ValueError, match="trial_authorization_expired"):
        with runner(ledger, contexts, clock=lambda: 1000.0):
            pytest.fail("expired grant admitted")
    assert ledger.read()["grants"]["synthetic-grant"]["status"] == "closed"


def test_grant_cannot_be_loaded_into_new_ledger(tmp_path):
    mod, _, auth, ledger, _, approval = setup_trial(tmp_path)
    other = type(ledger).create(tmp_path / "other-ledger")
    with pytest.raises(ValueError, match="trial_wrong_ledger"):
        mod.issue(other, authorization=auth, approval=approval, now=4.0)


def test_issuance_requires_typed_phase_and_dialogue_reference(tmp_path):
    mod, c, auth, ledger, _, approval = setup_trial(tmp_path)
    altered = auth.model_copy(update={"id": "new-synthetic-grant"})
    approval = replace(approval, authorization_sha256=c.value_digest(altered.model_dump(mode="json")))
    for bad in (approval.__dict__, replace(approval, phase="real"),
                replace(approval, approval_reference="unapproved-dialogue"),
                replace(approval, authorization_sha256="0" * 64)):
        with pytest.raises(ValueError, match="trial_typed_approval_required"):
            mod.issue(ledger, authorization=altered, approval=bad, now=4.0)
    assert list(ledger.read()["grants"]) == [auth.id]
    mod.issue(ledger, authorization=altered, approval=approval, now=4.0)
    assert set(ledger.read()["grants"]) == {auth.id, altered.id}


@pytest.mark.parametrize("row_index", range(8))
def test_all_eight_exact_pairings_ignore_task_overrides_and_active_account(tmp_path, monkeypatch, row_index):
    mod, _, auth, _, contexts, _ = setup_trial(tmp_path)
    row = auth.rows[row_index]
    ctx = contexts[row.id]
    pair = row.receipt.pairing
    ctx["credential_store"].add(provider=pair.provider, alias="synthetic-active-other", auth_type="api_key",
                                secret="unapproved-other-synthetic", make_active=True)
    before = [(r.id, r.active) for r in ctx["credential_store"].list()]
    for field, value in (("MODEL", "unapproved-model"), ("PROVIDER", "other"), ("EFFORT", "low")):
        monkeypatch.setenv("ARKSCOPE_SA_ARTICLE_CLASSIFICATION_" + field, value)
    selected = mod.resolve_pair(row, credential_store=ctx["credential_store"], token_store=ctx["token_store"])
    assert selected.timeout_s == 1800.0
    assert selected.provenance == pair
    assert selected.binding.credential_id == pair.credential_id
    assert not selected.live_admitted
    assert before == [(r.id, r.active) for r in ctx["credential_store"].list()]
    report = mod.environment_preflight()
    assert not report["task_overrides_unset"] and "unapproved-model" not in repr(report)


@pytest.mark.parametrize("field,value", [("model", "gpt-6.1-sol"), ("effort", "low"), ("adapter", "chatgpt")])
def test_unapproved_model_effort_channel_never_get_a_grant(tmp_path, field, value):
    def mutate(rows):
        rows[0]["receipt"]["pairing"][field] = value
    with pytest.raises(ValueError):
        setup_trial(tmp_path, mutate)


def test_account_revision_is_rechecked_before_sdk_dispatch(tmp_path, monkeypatch):
    mod, _, _, ledger, contexts, _ = setup_trial(tmp_path)
    store = contexts["P1"]["credential_store"]
    original = store.get
    reads = []
    def changed(cid):
        row = original(cid)
        reads.append(cid)
        if len(reads) > 1:
            return replace(row, secret="changed-synthetic-key")
        return row
    monkeypatch.setattr(store, "get", changed)
    transport, client = fake_openai()
    with runner(ledger, contexts) as run:
        assert execute(run, transport=transport) is None
    assert len(reads) > 1 and not client.calls


def test_code_change_closes_grant_before_transport(tmp_path, monkeypatch):
    mod, _, auth, ledger, contexts, _ = setup_trial(tmp_path)
    monkeypatch.setattr(mod, "code_identity", lambda: auth.frozen_code.model_copy(update={"tree_sha256": "0" * 64}))
    with pytest.raises(ValueError, match="trial_code_changed"):
        with runner(ledger, contexts):
            pytest.fail("changed code admitted")
    assert ledger.read()["grants"][auth.id]["reason"] == "code_changed"


def test_budget_pause_preserves_grant_and_requires_audited_top_up(tmp_path):
    def smaller(rows):
        rows[0]["input_tokens"] = 1
    mod, c, auth, ledger, contexts, _ = setup_trial(tmp_path, smaller)
    transport, client = fake_openai()
    with pytest.raises(ValueError, match="trial_budget_paused"):
        with runner(ledger, contexts) as run:
            execute(run, transport=transport)
    state = ledger.read()["grants"][auth.id]
    assert state["status"] == "paused" and state["attempts"] == {}
    assert not client.calls and state["paused"]["dimension"] == "input_tokens"
    addition = dict(row_id="P1", request_id="additional-budget", approval_reference="synthetic-top-up",
                    input_tokens=3_000_000, output_tokens=0)
    approval = c.TrialApproval(authorization_sha256=c.value_digest([state["sha256"], addition]),
        approval_reference=addition["approval_reference"], phase="synthetic")
    with pytest.raises(ValueError, match="trial_typed_approval_required"):
        mod.top_up(ledger, auth.id, **addition, approval=approval.__dict__)
    mod.top_up(ledger, auth.id, **addition, approval=approval)
    with runner(type(ledger).open(ledger.root), contexts) as run:
        assert execute(run, transport=transport) is not None
    assert len(client.calls) == 1
    assert ledger.read()["grants"][auth.id]["additions"] == [addition]


def test_cancellation_keeps_attempt_and_unknown_usage(tmp_path):
    _, _, auth, ledger, contexts, _ = setup_trial(tmp_path)
    async def cancel():
        raise asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        with runner(ledger, contexts) as run:
            execute(run, transport=fake_openai(action=cancel)[0])
    state = ledger.read()["grants"][auth.id]
    assert state["status"] == "closed"
    assert state["attempts"]["P1/A"]["status"] == "interrupted"
    assert state["attempts"]["P1/A"]["input_tokens"] is None


def test_response_over_reservation_interrupts_without_evidence(tmp_path):
    _, _, auth, ledger, contexts, _ = setup_trial(tmp_path)
    transport, client = fake_openai()
    client.reply.usage.input_tokens = 999_999_999
    with pytest.raises(ValueError, match="trial_reservation_exceeded"):
        with runner(ledger, contexts) as run:
            execute(run, transport=transport)
    state = ledger.read()["grants"][auth.id]
    assert state["status"] == "closed" and state["reason"] == "reservation_exceeded"
    assert state["attempts"]["P1/A"]["input_tokens"] == 999_999_999
    assert state["attempts"]["P1/A"]["evidence"] is None


def test_consumed_in_memory_permission_cannot_be_used_after_return(tmp_path, monkeypatch):
    from src.auth_drivers import article_review_openai_api as adapter
    _, _, _, ledger, contexts, _ = setup_trial(tmp_path)
    original = adapter.review_wire_payload
    retained = []
    def capture(route, **kwargs):
        retained.append((route, kwargs["request"]))
        return original(route, **kwargs)
    monkeypatch.setattr(adapter, "review_wire_payload", capture)
    with runner(ledger, contexts) as run:
        execute(run, transport=fake_openai()[0])
        route, admitted = retained[0]
        with pytest.raises(api().ReviewUnavailable, match="review_live_admission_required"):
            original(route, request=admitted)
    with pytest.raises(api().ReviewUnavailable, match="review_live_admission_required"):
        original(route, request=admitted)


def test_normal_resolver_selection_stays_unchanged(tmp_path):
    mod = api()
    ctx = context(tmp_path)
    normal = mod.resolve_review_route(**ctx)
    assert normal._dispatch_admission is None
    assert normal.task_route.model == "gpt-6-luna"
    assert not normal.live_admitted
    ctx["credential_store"].add(provider="openai", alias="inactive-fixture", auth_type="api_key",
                                secret="other-fixture-key", make_active=False)
    assert mod.resolve_review_route(**ctx).provenance == normal.provenance
    ctx["route_store"].set("sa_article_classification", "openai", "gpt-6-luna", "medium")
    with pytest.raises(mod.ReviewUnavailable, match="review_admission_required"):
        mod.resolve_review_route(**ctx)


def test_concurrent_close_cannot_be_overwritten_during_entry(tmp_path, monkeypatch):
    _, _, auth, ledger, contexts, _ = setup_trial(tmp_path)
    run = runner(ledger, contexts)
    check = run._check_identity
    def close_between_check_and_claim():
        check()
        runner(ledger, contexts).close()
    monkeypatch.setattr(run, "_check_identity", close_between_check_and_claim)
    with pytest.raises(ValueError, match="trial_closed"):
        with run:
            pytest.fail("closed grant was reopened")
    assert ledger.read()["grants"][auth.id]["status"] == "closed"


def test_concurrent_close_cannot_be_overwritten_by_budget_pause(tmp_path, monkeypatch):
    def small(rows):
        rows[0]["input_tokens"] = 1
    _, _, auth, ledger, contexts, _ = setup_trial(tmp_path, small)
    with runner(ledger, contexts) as run:
        check = run._check_running
        calls = []
        def close_before_reservation():
            check()
            calls.append(1)
            if len(calls) == 2:
                runner(ledger, contexts).close()
        monkeypatch.setattr(run, "_check_running", close_before_reservation)
        with pytest.raises(ValueError, match="trial_closed"):
            execute(run, transport=fake_openai()[0])
        state = ledger.read()["grants"][auth.id]
        assert state["status"] == "closed" and state["attempts"] == {}


def validate_context(inputs, dependencies, result):
    evidence = validate_stage(inputs, dependencies, result)
    return evidence.model_copy(update={"value": {**evidence.value, "validated_stage": inputs["stage"]}})


def test_validation_uses_same_frozen_inputs_as_builder(tmp_path):
    from tools.dev.sa_review_trial.contracts import callable_digest
    def selected_validator(rows):
        rows[0]["stages"][0]["validator_sha256"] = callable_digest(validate_context)
    _, _, _, ledger, contexts, _ = setup_trial(tmp_path, selected_validator)
    inputs = {"stage": "dossier"}
    transport, client = fake_openai()
    async def change_inputs_before_response():
        inputs["stage"] = "comparison"
        return client.reply
    client.action = change_inputs_before_response
    with runner(ledger, contexts) as run:
        evidence = asyncio.run(run.run_stage("P1", "A", inputs=inputs, build=build_stage,
            validate=validate_context, transport=transport))
    assert evidence.value["validated_stage"] == "dossier"


def test_same_runner_cannot_dispatch_concurrently_during_preflight(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    import threading
    mod, _, _, ledger, contexts, _ = setup_trial(tmp_path)
    original = mod.resolve_pair
    outcomes = []
    with runner(ledger, contexts) as run:
        owner = threading.get_ident()
        def reenter(row, **kwargs):
            if threading.get_ident() == owner and not outcomes:
                with ThreadPoolExecutor(max_workers=1) as pool:
                    def other_thread():
                        try:
                            execute(run, transport=fake_openai()[0])
                        except ValueError as exc:
                            return str(exc)
                        return "dispatched"
                    outcomes.append(pool.submit(other_thread).result(timeout=15))
            return original(row, **kwargs)
        monkeypatch.setattr(mod, "resolve_pair", reenter)
        execute(run, transport=fake_openai()[0])
    assert outcomes == ["trial_concurrent_execution"]
    assert len(ledger.read()["grants"]["synthetic-grant"]["attempts"]) == 1


def test_three_consecutive_transport_failures_stop_only_that_row_before_fourth_call(tmp_path):
    def more_stages(rows):
        for row in rows:
            first = row["stages"][0]
            row["stages"] = [{**first, "id": "A" + str(i)} for i in range(4)]
    _, _, _, ledger, contexts, _ = setup_trial(tmp_path, more_stages, phase="real")
    async def fail():
        raise ConnectionError("synthetic connection failure")
    transport, client = fake_openai(action=fail)
    with runner(ledger, contexts) as run:
        for stage in ("A2", "A0", "A1"):
            assert asyncio.run(run.run_stage("P1", stage, inputs={"stage": "dossier"},
                build=build_stage, validate=validate_stage, transport=transport)) is None
        with pytest.raises(ValueError, match="trial_row_failure_limit"):
            asyncio.run(run.run_stage("P1", "A3", inputs={"stage": "dossier"},
                build=build_stage, validate=validate_stage, transport=transport))
        assert asyncio.run(run.run_stage("P2", "A0", inputs={"stage": "dossier"},
            build=build_stage, validate=validate_stage, transport=fake_openai("gpt-6.1-sol")[0])) is not None
    assert len(client.calls) == 3
