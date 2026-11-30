"""Isolated row authority using fabricated accounts, ledgers and HTTP peers."""

import asyncio
from copy import deepcopy
from dataclasses import replace
import importlib
import json
import multiprocessing
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.test_sa_article_review_dossiers import assets
from tests.test_sa_article_review_route import CHANNELS, context, private_config
from tests.test_sa_article_review_trial_entry import (
    build_stage, execute, fake_openai, validate_stage,
)
from tools.dev.sa_review_trial import contracts, controller
from tools.dev.sa_review_trial.ledger import TrialLedger


def api():
    name = "tools.dev.sa_review_trial.parallel"
    assert importlib.util.find_spec(name), "missing isolated parallel-row runtime API"
    module = importlib.import_module(name)
    for name in ("RowBinding", "ParallelTrialGroup", "ParallelTrialApproval",
                 "IsolatedRowAuthorization", "make_group", "restore_group", "derive_row", "issue_row"):
        assert callable(getattr(module, name, None)), "missing parallel-row API: " + name
    return module


def configured(tmp_path, *, phase="synthetic", mutate=None, prepared=None):
    module = api()
    contexts, rows, ledgers, inputs = {}, [], {}, {}
    for index, channel in enumerate(CHANNELS):
        directory = tmp_path / f"account-{index}"
        directory.mkdir()
        ctx = context(directory, channel)
        models = (("gpt-6-luna", "gpt-6.1-sol") if channel[0] == "openai" else
                  ("claude-haiku-5-5", "claude-sonnet-5-5"))
        for model in models:
            row_id = f"P{len(rows) + 1}"
            receipt = deepcopy(ctx["admission_records"][0])
            receipt["pairing"].update(model=model, effort="medium" if channel[0] == "openai" else "high")
            price = None
            if channel[2] == "claude":
                receipt["limits"]["max_budget_usd"] = .2 if "haiku" in model else 1.0
                price = dict(provider="anthropic", model=model, source="synthetic-minima",
                    as_of="2026-10-24", method="synthetic-test-only",
                    input_usd_per_million_tokens_min=1.0, output_usd_per_million_tokens_min=1.0)
            stages = [dict(id=sid, stage=stage, input_sha256=contracts.value_digest({"stage": stage}),
                builder_sha256=contracts.callable_digest(build_stage),
                validator_sha256=contracts.callable_digest(validate_stage),
                dependencies=[] if sid == "A" else ["A"], max_output_tokens=8192)
                for sid, stage in (("A", "dossier"), ("B", "comparison"))]
            row = dict(id=row_id, receipt=receipt, input_tokens=10_000_000,
                output_tokens=10_000_000, stages=stages, claude_price_basis=price)
            if prepared is not None:
                from tools.dev.sa_review_trial import real

                plan = contracts.PairPlan.model_validate_json(json.dumps(row))
                route = controller.resolve_pair(plan, credential_store=ctx["credential_store"],
                                                token_store=ctx["token_store"])
                inputs[row_id] = real.prepare_inputs(route, prepared=prepared, max_output_tokens=8192)
                row["stages"] = [stage.model_dump(mode="json") for stage in real.stage_plans(inputs[row_id])]
            rows.append(row)
            contexts[row_id] = ctx
            ledgers[row_id] = TrialLedger.create(tmp_path / ("ledger-" + row_id))
    if mutate is not None:
        mutate(rows)
    template = contracts.TrialAuthorization.model_validate_json(json.dumps(dict(
        id="fabricated-parallel-group", ledger_instance_id="fabricated-group-journal",
        phase=phase, approval_reference="fabricated-group-approval",
        frozen_code=contracts.code_identity().model_dump(mode="json"),
        issued_at=1.0, expires_at=1000.0, rows=rows,
        row_approval_references={row["id"]: "approved-" + row["id"] for row in rows} if phase == "real" else {})))
    bindings = tuple(module.RowBinding(row_id=row.id, authorization_id="grant-" + row.id,
        ledger_instance_id=ledgers[row.id].read()["instance_id"]) for row in template.rows)
    group = module.make_group(template, bindings=bindings)
    approval = module.ParallelTrialApproval(group_sha256=group.sha256,
        approval_reference=template.approval_reference, phase=template.phase)
    return SimpleNamespace(module=module, template=template, group=group, approval=approval,
        contexts=contexts, ledgers=ledgers, inputs=inputs)


def issue(case, row_id="P1"):
    return case.module.issue_row(case.ledgers[row_id], group=case.group, row_id=row_id,
                                 approval=case.approval, now=2.0)


def runner(case, child):
    row_id = child.rows[0].id
    return controller.TrialRunner(case.ledgers[row_id], child.id,
        credential_store=case.contexts[row_id]["credential_store"],
        token_store=case.contexts[row_id]["token_store"], clock=lambda: 3.0)


def grant(case, child):
    return case.ledgers[child.rows[0].id].read()["grants"][child.id]


@pytest.mark.parametrize("phase", ["synthetic", "real"])
def test_group_roundtrip_binds_all_eight_rows_without_issuing_template(tmp_path, phase):
    case = configured(tmp_path, phase=phase)
    raw = case.group.model_dump(mode="json")
    restored = case.module.restore_group(deepcopy(raw))
    assert raw["kind"] == "parallel_trial_group_v1"
    assert restored == case.group and restored.sha256 == contracts.value_digest(raw)
    assert restored.authorization == case.template
    assert len(restored.bindings) == 8
    for row in case.template.rows:
        child = case.module.derive_row(restored, row.id)
        binding = next(item for item in restored.bindings if item.row_id == row.id)
        assert type(child) is case.module.IsolatedRowAuthorization
        assert child.kind == "isolated_trial_row_v1"
        assert child.rows == (row,) and child.phase == phase
        assert (child.id, child.ledger_instance_id) == (binding.authorization_id, binding.ledger_instance_id)
        assert (child.group_id, child.group_sha256) == (case.template.id, restored.sha256)
        assert (child.frozen_code, child.issued_at, child.expires_at, child.approval_reference) == (
            case.template.frozen_code, case.template.issued_at, case.template.expires_at,
            case.template.approval_reference)
        assert child.row_approval_references == ({row.id: "approved-" + row.id} if phase == "real" else {})
        assert contracts.restore_authorization(child.model_dump(mode="json")) == child
        assert not case.ledgers[row.id].read()["grants"]


def test_legacy_synthetic_still_requires_full_matrix(tmp_path):
    case = configured(tmp_path)
    raw = case.template.model_dump(mode="json")
    raw["rows"] = raw["rows"][:1]
    with pytest.raises(ValueError, match="trial_scope_invalid"):
        contracts.TrialAuthorization.model_validate_json(json.dumps(raw))
    assert contracts.restore_authorization(case.template.model_dump(mode="json")) == case.template


@pytest.mark.parametrize("defect", ["missing_binding", "extra_binding", "duplicate_row", "duplicate_grant",
    "duplicate_ledger", "foreign_row", "partial_matrix", "probe_phase", "unknown_field"])
def test_group_rejects_incomplete_or_ambiguous_authority(tmp_path, defect):
    case = configured(tmp_path, phase="real")
    raw = case.group.model_dump(mode="json")
    if defect == "missing_binding":
        raw["bindings"].pop()
    elif defect == "extra_binding":
        raw["bindings"].append(dict(row_id="P9", authorization_id="grant-P9", ledger_instance_id="ledger-P9"))
    elif defect.startswith("duplicate_"):
        field = {"duplicate_row": "row_id", "duplicate_grant": "authorization_id",
                 "duplicate_ledger": "ledger_instance_id"}[defect]
        raw["bindings"][1][field] = raw["bindings"][0][field]
    elif defect == "foreign_row":
        raw["bindings"][0]["row_id"] = "foreign-row"
    elif defect == "partial_matrix":
        raw["authorization"]["rows"] = raw["authorization"]["rows"][:1]
        raw["authorization"]["row_approval_references"] = {"P1": "approved-P1"}
        raw["bindings"] = raw["bindings"][:1]
    elif defect == "probe_phase":
        raw["authorization"]["phase"] = "probe"
    else:
        raw["worker_override"] = True
    with pytest.raises(ValueError):
        case.module.restore_group(raw)
    assert all(not ledger.read()["grants"] for ledger in case.ledgers.values())


@pytest.mark.parametrize("defect", ["two_rows", "foreign_approval", "synthetic_dependencies", "wrong_kind",
                                      "unknown_field"])
def test_child_restore_rejects_scope_and_shape_changes(tmp_path, defect):
    case = configured(tmp_path)
    raw = case.module.derive_row(case.group, "P1").model_dump(mode="json")
    if defect == "two_rows":
        raw["rows"].append(case.template.rows[1].model_dump(mode="json"))
    elif defect == "foreign_approval":
        raw["row_approval_references"] = {"P2": "approved-P2"}
    elif defect == "synthetic_dependencies":
        raw["rows"][0]["stages"][1]["dependencies"] = []
    elif defect == "wrong_kind":
        raw["kind"] = "parallel_trial_group_v1"
    else:
        raw["approved"] = True
    with pytest.raises(ValueError):
        contracts.restore_authorization(raw)


def test_unknown_row_cannot_derive_or_issue(tmp_path):
    case = configured(tmp_path)
    before = case.ledgers["P1"].read()
    with pytest.raises(ValueError, match="^trial_parallel_row_invalid$"):
        case.module.derive_row(case.group, "P9")
    with pytest.raises(ValueError, match="^trial_parallel_row_invalid$"):
        case.module.issue_row(case.ledgers["P1"], group=case.group, row_id="P9",
                              approval=case.approval, now=2.0)
    assert case.ledgers["P1"].read() == before


@pytest.mark.parametrize("defect", ["dictionary", "wrong_hash", "wrong_reference", "wrong_phase"])
def test_issuance_requires_exact_typed_group_approval_before_writes(tmp_path, defect):
    case = configured(tmp_path)
    bad = (case.approval.__dict__ if defect == "dictionary" else replace(case.approval, **{
        "wrong_hash": {"group_sha256": "0" * 64},
        "wrong_reference": {"approval_reference": "not-approved"},
        "wrong_phase": {"phase": "real"},
    }[defect]))
    before = case.ledgers["P1"].read()
    with pytest.raises(ValueError, match="^trial_typed_approval_required$"):
        case.module.issue_row(case.ledgers["P1"], group=case.group, row_id="P1", approval=bad, now=2.0)
    assert case.ledgers["P1"].read() == before


@pytest.mark.parametrize("defect", ["budget", "code", "stage", "row", "binding", "group"])
def test_original_approval_cannot_authorize_changed_group(tmp_path, defect):
    case = configured(tmp_path)
    raw = case.group.model_dump(mode="json")
    if defect == "budget":
        raw["authorization"]["rows"][0]["input_tokens"] += 1
    elif defect == "code":
        raw["authorization"]["frozen_code"]["tree_sha256"] = "0" * 64
    elif defect == "stage":
        raw["authorization"]["rows"][0]["stages"][0]["input_sha256"] = "0" * 64
    elif defect == "row":
        raw["authorization"]["rows"][0]["receipt"]["pairing"]["credential_id"] = "local:999"
    elif defect == "binding":
        raw["bindings"][0]["ledger_instance_id"], raw["bindings"][1]["ledger_instance_id"] = (
            raw["bindings"][1]["ledger_instance_id"], raw["bindings"][0]["ledger_instance_id"])
    else:
        raw["authorization"]["id"] = "another-group"
    changed = case.module.restore_group(raw)
    assert changed.sha256 != case.group.sha256
    before = case.ledgers["P1"].read()
    with pytest.raises(ValueError, match="^trial_typed_approval_required$"):
        case.module.issue_row(case.ledgers["P1"], group=changed, row_id="P1",
                              approval=case.approval, now=2.0)
    assert case.ledgers["P1"].read() == before


@pytest.mark.parametrize("defect", ["expired", "not_yet_valid", "code_changed", "wrong_ledger"])
def test_issue_rechecks_time_code_and_exact_child_ledger(tmp_path, defect):
    case = configured(tmp_path)
    group, approval, ledger, now = case.group, case.approval, case.ledgers["P1"], 2.0
    reason = "trial_authorization_expired"
    if defect == "expired":
        now = 1000.0
    elif defect == "not_yet_valid":
        now = 0.0
    elif defect == "code_changed":
        raw = group.model_dump(mode="json")
        raw["authorization"]["frozen_code"]["tree_sha256"] = "0" * 64
        group = case.module.restore_group(raw)
        approval = replace(approval, group_sha256=group.sha256)
        reason = "trial_code_changed"
    else:
        ledger, reason = case.ledgers["P2"], "trial_wrong_ledger"
    before = ledger.read()
    with pytest.raises(ValueError, match="^" + reason + "$"):
        case.module.issue_row(ledger, group=group, row_id="P1", approval=approval, now=now)
    assert ledger.read() == before


def test_issuance_revalidates_model_copy_instead_of_trusting_nominal_type(tmp_path):
    case = configured(tmp_path)
    forged = case.group.model_copy(update={"bindings": case.group.bindings[:-1]})
    approval = replace(case.approval, group_sha256=contracts.value_digest(forged.model_dump(mode="json")))
    before = case.ledgers["P1"].read()
    with pytest.raises(ValueError):
        case.module.issue_row(case.ledgers["P1"], group=forged, row_id="P1", approval=approval, now=2.0)
    assert case.ledgers["P1"].read() == before


def test_issue_only_stores_derived_child_and_replay_is_non_consuming(tmp_path, monkeypatch):
    case = configured(tmp_path)

    def forbidden_resolution(*args, **kwargs):
        pytest.fail("group issuance resolved credentials")

    monkeypatch.setattr(controller, "resolve_pair", forbidden_resolution)
    child = issue(case)
    expected = case.module.derive_row(case.group, "P1")
    state = case.ledgers["P1"].read()
    assert child == expected
    assert set(state["grants"]) == {child.id}
    stored = state["grants"][child.id]
    assert stored["authorization"] == child.model_dump(mode="json")
    assert stored["sha256"] == contracts.value_digest(stored["authorization"])
    assert stored["status"] == "issued" and stored["attempts"] == {} and stored["additions"] == []
    assert [row["id"] for row in stored["authorization"]["rows"]] == ["P1"]
    with pytest.raises(ValueError, match="^trial_authorization_exists$"):
        issue(case)
    assert case.ledgers["P1"].read() == state
    assert all(not ledger.read()["grants"] for row_id, ledger in case.ledgers.items() if row_id != "P1")


def test_ordinary_issue_cannot_bypass_group_approval_with_a_child(tmp_path):
    case = configured(tmp_path)
    child = case.module.derive_row(case.group, "P1")
    approval = contracts.TrialApproval(authorization_sha256=contracts.value_digest(
        child.model_dump(mode="json")), approval_reference=child.approval_reference, phase=child.phase)
    with pytest.raises(ValueError, match="^trial_typed_authorization_required$"):
        controller.issue(case.ledgers["P1"], authorization=child, approval=approval, now=2.0)
    assert not case.ledgers["P1"].read()["grants"]


def test_child_runner_cannot_dispatch_or_preflight_sibling_row(tmp_path):
    case = configured(tmp_path)
    child = issue(case)
    transport, client = fake_openai()
    with runner(case, child) as run:
        for operation in (lambda: run.preflight_budget("P2", "A"),
                          lambda: execute(run, row="P2", transport=transport)):
            with pytest.raises(ValueError, match="^trial_stage_not_authorized$"):
                operation()
        assert not client.calls and not grant(case, child)["attempts"]
        assert execute(run, transport=transport) is not None
        with pytest.raises(ValueError, match="^trial_attempt_consumed$"):
            execute(run, transport=transport)
    assert len(client.calls) == 1 and set(grant(case, child)["attempts"]) == {"P1/A"}
    with pytest.raises(ValueError, match="^trial_closed$"):
        with runner(case, child):
            pytest.fail("closed child reopened")


def test_tampered_child_budget_cannot_enter_or_charge(tmp_path):
    case = configured(tmp_path)
    child = issue(case)
    with case.ledgers["P1"].edit() as state:
        state["grants"][child.id]["authorization"]["rows"][0]["output_tokens"] += 1
    with pytest.raises(ValueError, match="^trial_state_invalid$"):
        with runner(case, child):
            pytest.fail("changed child entered")
    assert not grant(case, child)["attempts"]


def test_budget_pause_only_affects_selected_child_and_does_not_charge(tmp_path):
    def insufficient(rows):
        rows[0]["input_tokens"] = 1

    case = configured(tmp_path, mutate=insufficient)
    first, second = issue(case, "P1"), issue(case, "P2")
    with pytest.raises(ValueError, match="^trial_budget_paused$"):
        with runner(case, first) as run:
            run.preflight_budget("P1", "A")
    assert grant(case, first)["status"] == "paused" and not grant(case, first)["attempts"]
    assert grant(case, second)["status"] == "issued"
    transport, client = fake_openai(model=second.rows[0].receipt.pairing.model)
    with runner(case, second) as run:
        assert execute(run, row="P2", transport=transport) is not None
    assert len(client.calls) == 1 and grant(case, second)["status"] == "closed"
    assert grant(case, first)["status"] == "paused" and not grant(case, first)["attempts"]


@pytest.mark.parametrize("error,count,reason", [(ConnectionError, 3, "trial_row_failure_limit"),
    (RuntimeError, 1, "trial_row_safety_stop")])
def test_unknown_usage_failures_stop_only_that_row(tmp_path, error, count, reason):
    def independent(rows):
        first = rows[0]["stages"][0]
        rows[0]["stages"] = [{**first, "id": f"A{index}"} for index in range(1, 5)]

    case = configured(tmp_path, phase="real", mutate=independent)
    first, second = issue(case, "P1"), issue(case, "P2")

    async def unavailable():
        raise error("private-fabricated-provider-error")

    transport, client = fake_openai(action=unavailable)
    with runner(case, first) as run:
        for stage_id in (f"A{index}" for index in range(1, count + 1)):
            assert asyncio.run(run.run_stage("P1", stage_id, inputs={"stage": "dossier"},
                build=build_stage, validate=validate_stage, transport=transport)) is None
        with pytest.raises(ValueError, match="^" + reason + "$"):
            run.preflight_budget("P1", f"A{count + 1}")
        with pytest.raises(ValueError, match="^" + reason + "$"):
            asyncio.run(run.run_stage("P1", f"A{count + 1}", inputs={"stage": "dossier"},
                build=build_stage, validate=validate_stage, transport=transport))
    stored = grant(case, first)
    assert len(client.calls) == len(stored["attempts"]) == count
    assert all(attempt["input_tokens"] is None for attempt in stored["attempts"].values())
    assert controller._charge(stored, "P1", "input_tokens") == sum(
        attempt["reservation"]["input_tokens"] for attempt in stored["attempts"].values())
    transport, client = fake_openai(model=second.rows[0].receipt.pairing.model)
    with runner(case, second) as run:
        assert execute(run, row="P2", transport=transport) is not None
    assert len(client.calls) == 1


def _lock_worker(root, authorization_id, profile_path, row_id, model, release, outcomes):
    """Fresh interpreter; only fabricated SQLite and the reviewed fake client."""
    from src.agents import config as cfg
    from src.model_credentials import CredentialStore

    cfg.get_agent_config.cache_clear()
    ledger = TrialLedger.open(root)
    transport, client = fake_openai(model=model)
    run = controller.TrialRunner(ledger, authorization_id,
        credential_store=CredentialStore(profile_path), token_store=SimpleNamespace(load=lambda **kw: None),
        clock=lambda: 3.0)
    try:
        with run:
            assert execute(run, row=row_id, transport=transport) is not None
            outcomes.put(("entered", row_id, len(client.calls)))
            assert release.wait(60), "parent did not release fabricated worker"
    except ValueError as exc:
        if str(exc) != "trial_concurrent_execution":
            outcomes.put(("unexpected_failure", row_id, len(client.calls)))
            raise
        outcomes.put(("trial_concurrent_execution", row_id, len(client.calls)))


@pytest.mark.parametrize("same_ledger", [True, False], ids=["duplicate-worker", "independent-rows"])
def test_process_session_locks_prevent_duplicate_dispatch_and_allow_independent_rows(tmp_path, same_ledger):
    case = configured(tmp_path)
    first = issue(case, "P1")
    second = first if same_ledger else issue(case, "P2")
    process_context = multiprocessing.get_context("spawn")
    release, outcomes = process_context.Event(), process_context.Queue()
    processes = []
    try:
        for child in (first, second):
            row = child.rows[0]
            process = process_context.Process(target=_lock_worker, args=(str(case.ledgers[row.id].root),
                child.id, str(case.contexts[row.id]["credential_store"].db_path), row.id,
                row.receipt.pairing.model, release, outcomes))
            process.start()
            processes.append(process)
        observed = [outcomes.get(timeout=60) for _ in processes]
        if same_ledger:
            assert sorted(observed) == [("entered", "P1", 1), ("trial_concurrent_execution", "P1", 0)]
        else:
            assert sorted(observed) == [("entered", "P1", 1), ("entered", "P2", 1)]
        assert grant(case, first)["status"] == "running"
        if not same_ledger:
            assert grant(case, second)["status"] == "running"
    finally:
        release.set()
        for process in processes:
            process.join(timeout=30)
            if process.is_alive():
                process.terminate()
                process.join(timeout=10)
        outcomes.close()
        outcomes.join_thread()
    assert all(process.exitcode == 0 for process in processes)
    for child in (first,) if same_ledger else (first, second):
        stored = grant(case, child)
        assert stored["status"] == "closed"
        assert len(stored["attempts"]) == 1
        assert controller._charge(stored, child.rows[0].id, "input_tokens") == 123
        with pytest.raises(ValueError, match="^trial_closed$"):
            with runner(case, child):
                pytest.fail("finished worker dispatched again")


def test_interrupted_child_is_closed_on_reentry_without_resetting_charge(tmp_path):
    case = configured(tmp_path)
    child = issue(case)

    async def unavailable():
        raise RuntimeError("fabricated unknown-usage response")

    transport, client = fake_openai(action=unavailable)
    run = runner(case, child).__enter__()
    try:
        assert execute(run, transport=transport) is None
        before = grant(case, child)
    finally:
        # Model the OS releasing flock while the durable grant remains running.
        run.ledger.release_session(run._session)
        run._session = None
    with pytest.raises(ValueError, match="^trial_interrupted_recovery$"):
        with runner(case, child):
            pytest.fail("interrupted child resumed")
    after = grant(case, child)
    assert after["status"] == "closed" and after["reason"] == "interrupted_recovery"
    assert after["attempts"] == before["attempts"] and len(client.calls) == 1
    assert controller._charge(after, "P1", "input_tokens") == after["attempts"]["P1/A"]["reservation"]["input_tokens"]


def test_synthetic_child_retains_private_receipt_rules_and_true_phase(tmp_path):
    case = configured(tmp_path)
    child = issue(case)
    with runner(case, child) as run:
        assert run.authorization.phase == "synthetic"
        assert execute(run, transport=fake_openai()[0]) is not None
        assert execute(run, "B", transport=fake_openai(stage="comparison")[0]) is not None
    receipt = controller.private_capability_receipt(case.ledgers["P1"], child.id, "P1")
    assert receipt.status == "live_passed"
    assert case.contexts["P1"]["admission_records"][0]["status"] == "fixture_passed"
    with pytest.raises(ValueError):
        controller.private_capability_receipt(case.ledgers["P1"], child.id, "P2")


def test_real_child_uses_actual_scheduler_sdk_and_bounded_report(tmp_path, assets):
    api()
    from tests.test_sa_article_review_trial_real import (
        ERROR_MARKER, MODEL_MARKER, SOURCE_MARKER, SDKPeer, prepared_input,
    )
    from tools.dev.sa_review_trial import real

    prepared = prepared_input(assets, layout="independent", count=1)
    case = configured(tmp_path, phase="real", prepared=prepared)
    child = issue(case)
    selected = {"P1": case.inputs["P1"]}
    peer, notes = SDKPeer(selected), {}
    with runner(case, child) as run:
        assert asyncio.run(real.run_real(run, selected, run_notes=notes,
                                        transport_for=peer.transport_for)) is notes
    stored = grant(case, child)
    assert [key for key, _ in peer.requests] == ["P1/A0001", "P1/B0001"]
    assert all(attempt["status"] == "validated" for attempt in stored["attempts"].values())
    report = real.real_report(child, stored["attempts"], selected, notes)
    assert len(report) == 12 and sum(row.get("row_id") == "P1" for row in report) == 1
    assert all(marker not in json.dumps(report) for marker in (SOURCE_MARKER, MODEL_MARKER, ERROR_MARKER))
    assert all(not ledger.read()["grants"] for row_id, ledger in case.ledgers.items() if row_id != "P1")
    with pytest.raises(ValueError):
        controller.private_capability_receipt(case.ledgers["P1"], child.id, "P1")
