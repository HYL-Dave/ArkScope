"""Historical answers are not new paid dispatches or dispatch authority."""

import asyncio
from copy import deepcopy
import importlib
import json
from types import SimpleNamespace

import pytest

from tests.test_sa_article_review_trial_entry import (
    build_stage, execute as execute_plain, fake_openai, private_config, setup_trial,
)
from tests.test_sa_article_review_dossiers import assets
from src.sa.article_review_completion import CompletionPolicy, initial_request
from src.sa.article_review_route import review_payload_preflight, admit_review_payload, review_wire_payload
from tools.dev.sa_review_trial import contracts, controller


def seeds():
    name = "tools.dev.sa_review_trial.seeds"
    assert importlib.util.find_spec(name), "native historical seed contract is missing"
    return importlib.import_module(name)


def validate_seed_stage(inputs, dependencies, response):
    from tests.sa_review_delivery_fixtures import _MemoryAssets
    from tests.test_sa_article_review_dossiers import make_article, prepare
    from src.sa.article_review_dossiers import validate_dossier

    article = make_article(body="complete retained text " + "x" * 72500).model_copy(
        update={"article_id": "synthetic"})
    value = validate_dossier(response.raw_value, article=article,
        images=prepare(article, _MemoryAssets()), generation=inputs["generation"])
    return contracts.StageEvidence(value=value.model_dump(mode="json"), pixel_probe_sha256="9" * 64)


def good_delivery():
    return dict(kinds=["mixed"], named_subjects=[], claims=[dict(id="c1", kind="assertion",
        subject_ids=[], text="Retained text is present.", evidence=[dict(kind="paragraph",
            paragraph_id="p1", quote="complete retained text ")])],
        coverage=dict(paragraph_ids=["p1"], image_ref_ids=[], gaps=[]))


def configured(tmp_path, *, invalid_json=False, old_valid=False, limit=10_000_000, max_repairs=2):
    mod = seeds()
    _, _, base, ledger, contexts, _ = setup_trial(tmp_path)
    row = base.rows[0]
    route = controller.resolve_pair(row, credential_store=contexts[row.id]["credential_store"],
        token_store=contexts[row.id]["token_store"])
    original = build_stage(route, {"stage": "dossier"}, {})
    policy = CompletionPolicy(max_repairs=max_repairs)
    current = initial_request(original, policy)
    inputs = dict(stage="dossier", generation=current["generation"])
    old_request = initial_request(original, CompletionPolicy()) if invalid_json else original
    measured = review_payload_preflight(route, request=old_request)
    ceiling = dict(schema_version=1, approved=True, allow_unknown_cost=True,
        pair_sha256=measured["pair_sha256"], request_sha256=measured["request_sha256"],
        max_context_bytes=measured["context_bytes"], max_images=measured["images"],
        max_image_bytes=measured["image_bytes"], max_output_bytes=measured["output_bytes"],
        max_output_tokens=8192)
    wire = review_wire_payload(route, request=admit_review_payload(route, request=old_request,
        ceiling=ceiling), test_only=True)
    from src.auth_drivers.article_review_openai_api import _parse_response
    from src.sa.article_review_diagnostics import diagnostic_scope

    _, historical_client = fake_openai()
    reply = historical_client.reply
    if invalid_json:
        reply.output[0].content[0].text = '{"broken":'
    elif old_valid:
        reply.output[0].content[0].text = json.dumps(good_delivery())
    visible = reply.output[0].content[0].text
    with diagnostic_scope(requested_model=route.provenance.model) as capture:
        result = _parse_response(reply, route=route, stage="dossier", limit=measured["output_bytes"],
            wire=wire, controls=dict(model=route.provenance.model, effort="medium", max_output_tokens=8192))
    result = result.model_copy(update={"diagnostics": capture.summary()})
    seed = mod.HistoricalSeed(version="1", mode="repair", row_id=row.id, stage_id="A", stage="dossier",
        input_sha256=contracts.value_digest(inputs), dependencies_sha256=contracts.value_digest({}),
        source_sha256=current["completion"]["source_sha256"],
        new_request_sha256=review_payload_preflight(route, request=current)["request_sha256"],
        pair_sha256=measured["pair_sha256"], original_request_sha256=measured["request_sha256"],
        original_response_sha256=mod.response_digest(result),
        original_answer_sha256=contracts.value_digest(visible),
        original_pair_sha256=contracts.value_digest(result.provenance.model_dump(mode="json")),
        original_validator_sha256="a" * 64,
        original_wire_sha256=mod.wire_digest(original, route.provenance.adapter),
        original_outcome="failed" if invalid_json else "validated", response=result,
        visible_output=visible)
    raw = base.model_dump(mode="json")
    raw["id"] = "seed-grant"
    raw["rows"][0]["completion"] = policy.model_dump(mode="json")
    raw["rows"][0]["input_tokens"] = limit
    raw["rows"][0]["stages"][0].update(input_sha256=contracts.value_digest(inputs),
        validator_sha256=contracts.callable_digest(validate_seed_stage),
        seed_sha256=contracts.value_digest(seed.model_dump(mode="json")))
    auth = contracts.TrialAuthorization.model_validate_json(json.dumps(raw))
    approve(ledger, auth)
    transport, client = fake_openai()
    client.reply.output[0].content[0].text = json.dumps(good_delivery())
    return SimpleNamespace(ledger=ledger, contexts=contexts, auth=auth, seed=seed,
        inputs=inputs, request=current, route=route, transport=transport, client=client)


def approve(ledger, auth):
    controller.issue(ledger, authorization=auth, now=2.0,
        approval=contracts.TrialApproval(authorization_sha256=contracts.value_digest(auth.model_dump(mode="json")),
            approval_reference=auth.approval_reference, phase=auth.phase))


def runner(case):
    context = case.contexts["P1"]
    return controller.TrialRunner(case.ledger, case.auth.id, credential_store=context["credential_store"],
        token_store=context["token_store"], clock=lambda: 3.0)


def execute(case, run, *, seed=True, **kwargs):
    if seed is True:
        seed = case.seed
    return asyncio.run(run.run_stage("P1", "A", inputs=case.inputs, build=build_stage,
        validate=validate_seed_stage, transport=case.transport, seed=seed, **kwargs))


def grant(case):
    return case.ledger.read()["grants"][case.auth.id]


def repin(case, seed):
    raw = case.auth.model_dump(mode="json")
    raw["id"] += "-repinned"
    raw["rows"][0]["stages"][0]["seed_sha256"] = contracts.value_digest(seed.model_dump(mode="json"))
    case.auth = contracts.TrialAuthorization.model_validate_json(json.dumps(raw))
    case.seed = seed
    approve(case.ledger, case.auth)


def top_up(case, tokens):
    addition = dict(row_id="P1", request_id="seed-topup-" + str(len(grant(case)["additions"])),
        approval_reference="seed-budget", input_tokens=tokens, output_tokens=0)
    approval = contracts.TrialApproval(authorization_sha256=contracts.value_digest([grant(case)["sha256"], addition]),
        approval_reference=addition["approval_reference"], phase="synthetic")
    controller.top_up(case.ledger, case.auth.id, **addition, approval=approval)


def test_old_accepted_empty_is_redecoded_and_only_repair_is_charged(tmp_path):
    from tools.dev.sa_review_trial.rounds import answer_attempts, physical_attempts, round_summary
    case = configured(tmp_path)
    old = case.seed.model_dump(mode="json")
    with runner(case) as run:
        assert execute(case, run) is not None
        with pytest.raises(ValueError, match="trial_attempt_consumed"):
            execute(case, run)
    last = grant(case)["attempts"]["P1/A"]
    answers, calls = answer_attempts(last), physical_attempts(last)
    assert len(case.client.calls) == len(calls) == 1
    assert [v["completion"]["round"] for v in answers] == [0, 1]
    first = answers[0]
    assert first["kind"] == "historical_seed" and first["status"] == "failed"
    assert first["seed"] == old and first["completion_feedback"]["code"] == "dossier_claims_empty"
    assert first["original_request_sha256"] == case.seed.original_request_sha256
    assert first["original_response_sha256"] == case.seed.original_response_sha256
    assert first["new_validation_request_sha256"] == case.seed.new_request_sha256
    assert first["request_sha256"] != first["original_request_sha256"]
    assert last["completion"]["parent_request_sha256"] == first["new_validation_request_sha256"]
    assert "reservation" not in first and "token_refresh" not in first
    assert controller._charge(grant(case), "P1", "input_tokens") == 123
    assert controller._charge(grant(case), "P1", "output_tokens") == 45
    assert last["ordinal"] == last["completion_ordinal"] == 1
    assert case.seed.model_dump(mode="json") == old
    summary = round_summary(last)
    assert summary["physical_calls"] == summary["historical_seed_count"] == 1
    assert summary["historical_usage"]["input_tokens"] == 123
    assert summary["historical_sdk_turns"] is None
    assert summary["repairs_performed"] == 1
    prompt = case.client.calls[0][1]["body"]["input"][0]["content"][-1]["text"]
    assert json.loads(prompt)["previous_answer"] == case.seed.visible_output


def test_original_invalid_json_is_repairable(tmp_path):
    case = configured(tmp_path, invalid_json=True)
    with runner(case) as run:
        assert execute(case, run) is not None
    assert len(case.client.calls) == 1
    assert grant(case)["attempts"]["P1/A"]["rounds"][0]["completion_feedback"]["code"] == "json_invalid"


@pytest.mark.parametrize("text,detail", [
    ('{"bad":' + '1' * 5000 + '}', "json_invalid"),
    ('{"bad":' + '[' * 1100 + '0' + ']' * 1100 + '}', "json_invalid"),
    ('{"bad":1,"bad":2}', "json_duplicate_key"),
    ('{"bad":NaN}', "json_nonfinite"),
], ids=["integer_digits", "nesting_depth", "duplicate_key", "nonfinite"])
def test_seed_decoder_limits_preserve_failure_and_charge_only_new_call(tmp_path, text, detail):
    case = configured(tmp_path, invalid_json=True)
    response = case.seed.response.model_copy(update={"visible_output": text})
    repin(case, case.seed.model_copy(update={"response": response, "visible_output": text,
        "original_response_sha256": seeds().response_digest(response),
        "original_answer_sha256": contracts.value_digest(text)}))
    with runner(case) as run:
        assert execute(case, run) is not None
    first = grant(case)["attempts"]["P1/A"]["rounds"][0]
    assert first["completion_feedback"]["code"] == detail
    assert first["result"]["visible_output"] == text
    assert len(case.client.calls) == 1
    assert controller._charge(grant(case), "P1", "input_tokens") == 123


def test_two_new_calls_exhaust_seed_without_fresh_initial_send(tmp_path):
    case = configured(tmp_path)
    case.client.reply.output[0].content[0].text = '{"broken":'
    with runner(case) as run:
        assert execute(case, run) is None
        with pytest.raises(ValueError, match="trial_attempt_consumed"):
            execute(case, run)
    last = grant(case)["attempts"]["P1/A"]
    assert len(case.client.calls) == 2 and last["completion"]["round"] == 2
    assert last["completion_stop"] == "exhausted"
    assert controller._charge(grant(case), "P1", "input_tokens") == 246


def test_old_valid_now_valid_is_imported_without_dispatch(tmp_path):
    case = configured(tmp_path, old_valid=True, limit=1)
    with runner(case) as run:
        run.preflight_budget("P1", "A")
        assert execute(case, run) is not None
    assert not case.client.calls
    assert grant(case)["attempts"]["P1/A"]["completion_stop"] == "validated"
    assert controller._charge(grant(case), "P1", "input_tokens") == 0


def test_policy_zero_imports_but_never_repairs(tmp_path):
    case = configured(tmp_path, max_repairs=0)
    with runner(case) as run:
        assert execute(case, run) is None
    assert not case.client.calls
    assert grant(case)["attempts"]["P1/A"]["completion_stop"] == "exhausted"


@pytest.mark.parametrize("field", ["input_sha256", "dependencies_sha256", "source_sha256",
    "new_request_sha256", "pair_sha256", "original_response_sha256", "original_answer_sha256",
    "original_pair_sha256", "original_wire_sha256"])
def test_changed_binding_or_content_pin_rejected_even_if_payload_repinned(tmp_path, field):
    case = configured(tmp_path)
    repin(case, case.seed.model_copy(update={field: "f" * 64}))
    with runner(case) as run, pytest.raises(ValueError, match="trial_seed_"):
        execute(case, run)
    assert not case.client.calls and not grant(case)["attempts"]


@pytest.mark.parametrize("field", ["original_request_sha256", "original_validator_sha256",
    "original_answer_sha256", "original_response_sha256", "new_request_sha256"])
def test_any_unreviewed_pin_change_rejected(tmp_path, field):
    case = configured(tmp_path)
    tampered = case.seed.model_copy(update={field: "f" * 64})
    with runner(case) as run, pytest.raises(ValueError, match="trial_seed_"):
        execute(case, run, seed=tampered)
    assert not case.client.calls


@pytest.mark.parametrize("field", ["row_id", "stage_id", "stage"])
def test_cross_row_or_stage_replay_is_rejected(tmp_path, field):
    case = configured(tmp_path)
    repin(case, case.seed.model_copy(update={field: {"row_id": "P2", "stage_id": "B", "stage": "comparison"}[field]}))
    with runner(case) as run, pytest.raises(ValueError, match="trial_seed_"):
        execute(case, run)
    assert not case.client.calls


def test_missing_seed_never_falls_back_to_initial_dispatch(tmp_path):
    case = configured(tmp_path)
    with runner(case) as run, pytest.raises(ValueError, match="trial_seed_"):
        execute(case, run, seed=None)
    assert not case.client.calls


@pytest.mark.parametrize("flag", ["status", "refusal", "cleanup", "auth", "quota", "truncation", "model", "usage", "delivery"])
def test_noncontent_native_result_rejected_before_dispatch(tmp_path, flag):
    case = configured(tmp_path, invalid_json=True)
    raw = case.seed.response.model_dump(mode="json")
    if flag == "status":
        raw.update(status="incomplete", failure=None, visible_output=None)
    elif flag == "refusal":
        raw.update(status="refused", refusal=True, failure=None, visible_output=None)
    elif flag == "cleanup":
        raw["failure"]["cleanup_failed"] = True
    elif flag == "auth":
        raw["failure"].update(kind="http", http_status=401)
    elif flag == "quota":
        raw["rate_limit"] = dict(status="rejected")
    elif flag == "truncation":
        raw["diagnostics"]["capture_status"] = "truncated"
    elif flag == "model":
        raw["diagnostics"]["observed_models"] = ["gpt-6.1-sol"]
    elif flag == "delivery":
        raw["delivery"] = "text_json"
    else:
        raw["usage"]["output_tokens"] = 8193
    from src.sa.article_review_transport import ModelResult
    response = ModelResult.model_validate_json(json.dumps(raw))
    repin(case, case.seed.model_copy(update={"response": response,
        "original_response_sha256": seeds().response_digest(response)}))
    with runner(case) as run, pytest.raises(ValueError, match="trial_seed_"):
        execute(case, run)
    assert not case.client.calls


def test_stale_raw_json_never_bypasses_full_visible_decode(tmp_path):
    case = configured(tmp_path, old_valid=True)
    visible = case.seed.visible_output + "\nextra prose"
    repin(case, case.seed.model_copy(update={"visible_output": visible,
        "original_answer_sha256": contracts.value_digest(visible)}))
    with runner(case) as run:
        assert execute(case, run) is not None
    first = grant(case)["attempts"]["P1/A"]["rounds"][0]
    assert first["result"]["status"] == "invalid" and first["result"]["raw_json"] is None
    assert len(case.client.calls) == 1


def test_budget_pause_retains_seed_without_charge_then_resumes_once(tmp_path):
    case = configured(tmp_path, limit=1)
    with runner(case) as run, pytest.raises(ValueError, match="trial_budget_paused"):
        run.preflight_budget("P1", "A")
        execute(case, run)
    before = deepcopy(grant(case)["attempts"]["P1/A"])
    assert before["kind"] == "historical_seed" and before["completion_stop"] == "pending"
    assert not case.client.calls and controller._charge(grant(case), "P1", "input_tokens") == 0
    top_up(case, 3_000_000)
    with runner(case) as run:
        assert execute(case, run, seed=None) is not None
    last = grant(case)["attempts"]["P1/A"]
    assert last["rounds"] == [before] and len(case.client.calls) == 1
    assert controller._charge(grant(case), "P1", "input_tokens") == 123


def test_budget_pause_after_first_repair_does_not_reset_two_send_limit(tmp_path):
    case = configured(tmp_path, limit=1_050_000)
    case.client.reply.output[0].content[0].text = '{"broken":'
    with runner(case) as run, pytest.raises(ValueError, match="trial_budget_paused"):
        execute(case, run)
    assert len(case.client.calls) == 1
    top_up(case, 123)
    with runner(case) as run:
        assert execute(case, run, seed=None) is None
    assert len(case.client.calls) == 2
    assert grant(case)["attempts"]["P1/A"]["completion_stop"] == "exhausted"


def test_crash_after_import_before_first_repair_can_resume_without_reimport(tmp_path, monkeypatch):
    case = configured(tmp_path)
    run = runner(case).__enter__()
    async def crash(*args, **kwargs):
        raise RuntimeError("synthetic crash before dispatch intent")
    with monkeypatch.context() as patch:
        patch.setattr(run, "_dispatch", crash)
        with pytest.raises(RuntimeError, match="synthetic crash"):
            execute(case, run)
    before = deepcopy(grant(case)["attempts"]["P1/A"])
    case.ledger.release_session(run._session)
    run._session = None
    with runner(case) as resumed:
        assert execute(case, resumed, seed=None) is not None
    assert grant(case)["attempts"]["P1/A"]["rounds"] == [before]
    assert len(case.client.calls) == 1


def test_reports_exclude_historical_elapsed_refresh_and_charge(tmp_path):
    from tools.dev.sa_review_trial.real import _usage, _telemetry
    from tools.dev.sa_review_trial.rounds import round_summary
    case = configured(tmp_path)
    with runner(case) as run:
        execute(case, run)
    last = grant(case)["attempts"]["P1/A"]
    last["seconds"] = 7.0
    assert _telemetry(last)["seconds"] == 7.0
    assert _telemetry(last)["token_refreshed"] is False
    assert _usage([last])["charged"]["input_tokens"] == 123
    assert round_summary(last)["historical_usage"]["input_tokens"] == 123


@pytest.mark.parametrize("change", ["prompt", "schema", "source"])
def test_native_wire_binding_changes_for_model_visible_drift(tmp_path, change):
    case = configured(tmp_path)
    changed = deepcopy(case.request)
    changed.pop("completion")
    if change == "prompt":
        changed["system"] += " changed"
    elif change == "schema":
        changed["response_schema"]["title"] += "Changed"
    else:
        changed["content"][0]["text"] += " "
    assert seeds().wire_digest(changed, "openai_api") != case.seed.original_wire_sha256


def test_wire_binding_ignores_only_local_generation_stamps(tmp_path):
    case = configured(tmp_path)
    changed = deepcopy(case.request)
    changed.pop("completion")
    for field in ("adapter_version", "validator_version", "schema_version"):
        changed["generation"][field] = "historical"
    assert seeds().wire_digest(changed, "openai_api") == case.seed.original_wire_sha256


def test_same_historical_answer_cannot_reset_bound_in_second_authorization(tmp_path):
    case = configured(tmp_path)
    with runner(case) as run:
        assert execute(case, run) is not None
    repin(case, case.seed)
    with runner(case) as run, pytest.raises(ValueError, match="trial_seed_duplicate"):
        execute(case, run)
    assert len(case.client.calls) == 1 and not grant(case)["attempts"]


def test_import_write_failure_never_dispatches_and_retry_imports_once(tmp_path, monkeypatch):
    case = configured(tmp_path)
    write = case.ledger._write
    def fail_import(state):
        if state["grants"][case.auth.id]["attempts"]:
            raise OSError("synthetic import write failure")
        write(state)
    with runner(case) as run:
        with monkeypatch.context() as patch:
            patch.setattr(case.ledger, "_write", fail_import)
            with pytest.raises(OSError, match="synthetic import"):
                execute(case, run)
        assert not case.client.calls and not grant(case)["attempts"]
        assert execute(case, run) is not None
    assert len(case.client.calls) == 1


def test_crash_after_physical_intent_remains_terminal(tmp_path, monkeypatch):
    case = configured(tmp_path)
    run = runner(case).__enter__()
    def crash(*args, **kwargs):
        raise SystemExit("synthetic process death")
    with monkeypatch.context() as patch:
        patch.setattr(controller, "_Admission", crash)
        with pytest.raises(SystemExit, match="synthetic process death"):
            execute(case, run)
    case.ledger.release_session(run._session)
    run._session = None
    with pytest.raises(ValueError, match="trial_interrupted_recovery"):
        with runner(case):
            pytest.fail("uncertain physical dispatch recovered")
    assert grant(case)["status"] == "closed" and not case.client.calls


def test_import_cannot_mint_new_capability_receipt(tmp_path):
    from tests.sa_review_delivery_fixtures import canonical_result, delivery_result

    case = configured(tmp_path)
    with runner(case) as run:
        evidence = execute(case, run)
        assert evidence is not None
        request = build_stage(case.route, {"stage": "comparison"}, {"A": evidence.value})
        transport, client = fake_openai(stage="comparison")
        client.reply.output[0].content[0].text = json.dumps(
            delivery_result(canonical_result(request), request))
        assert execute_plain(run, "B", transport=transport) is not None
    with pytest.raises(ValueError, match="trial_evidence_not_ready"):
        controller.private_capability_receipt(case.ledger, case.auth.id, "P1")


@pytest.mark.parametrize("tamper", ["payload", "revalidation", "feedback"])
def test_resume_rejects_tampered_seed_journal(tmp_path, tamper):
    case = configured(tmp_path, limit=1)
    with runner(case) as run, pytest.raises(ValueError, match="trial_budget_paused"):
        execute(case, run)
    with case.ledger.edit() as state:
        first = state["grants"][case.auth.id]["attempts"]["P1/A"]
        if tamper == "payload":
            first["seed"]["original_request_sha256"] = "f" * 64
        elif tamper == "revalidation":
            first["result"]["raw_json"] = '{}'
        else:
            first["completion_feedback"] = dict(code="json_invalid", locations=[])
    top_up(case, 3_000_000)
    with runner(case) as run, pytest.raises(ValueError, match="trial_seed_"):
        execute(case, run, seed=None)
    assert not case.client.calls


@pytest.mark.parametrize("field", ["original_request_sha256", "original_response_sha256",
    "original_validator_sha256", "original_answer_sha256", "original_pair_sha256", "original_wire_sha256"])
def test_missing_historical_pins_are_not_defaulted(tmp_path, field):
    case = configured(tmp_path)
    raw = case.seed.model_dump(mode="json")
    del raw[field]
    with pytest.raises(ValueError):
        seeds().HistoricalSeed.model_validate_json(json.dumps(raw))


def test_wire_projection_matches_native_transport_context(tmp_path):
    case = configured(tmp_path)
    measured = review_payload_preflight(case.route, request=case.request)
    approved = dict(schema_version=1, approved=True, allow_unknown_cost=True,
        pair_sha256=measured["pair_sha256"], request_sha256=measured["request_sha256"],
        max_context_bytes=measured["context_bytes"], max_images=measured["images"],
        max_image_bytes=measured["image_bytes"], max_output_bytes=measured["output_bytes"], max_output_tokens=8192)
    native = review_wire_payload(case.route, request=admit_review_payload(case.route,
        request=case.request, ceiling=approved), test_only=True)
    assert seeds().build_wire_request(case.request) == native


def real_seed_case(tmp_path, assets, *, limit=100_000_000, concurrency=1):
    from tests.test_sa_article_review_trial_real import configured as real_configured, prepared_input
    from tools.dev.sa_review_trial import stages
    from src.auth_drivers.article_review_openai_api import _parse_response
    from src.sa.article_review_diagnostics import diagnostic_scope

    case = real_configured(tmp_path, prepared_input(assets, layout="independent", count=1),
        input_tokens=limit, max_concurrency=concurrency)
    route = case.routes["P1"]
    original = stages.build_request(route, case.inputs["P1"]["A0001"], {})
    current = initial_request(original, CompletionPolicy())
    wire = seeds().build_wire_request(current)
    old_hash = review_payload_preflight(route, request=original)["request_sha256"]
    _, peer = fake_openai()
    reply = peer.reply
    visible = reply.output[0].content[0].text
    with diagnostic_scope(requested_model=route.provenance.model) as capture:
        response = _parse_response(reply, route=route, stage="dossier", limit=1048576,
            wire=wire, controls=dict(model=route.provenance.model, effort="medium", max_output_tokens=8192))
    response = response.model_copy(update={"diagnostics": capture.summary()})
    measured = review_payload_preflight(route, request=current)
    seed = seeds().HistoricalSeed(version="1", mode="repair", row_id="P1", stage_id="A0001", stage="dossier",
        input_sha256=contracts.value_digest(case.inputs["P1"]["A0001"]),
        dependencies_sha256=contracts.value_digest({}), source_sha256=current["completion"]["source_sha256"],
        new_request_sha256=measured["request_sha256"], pair_sha256=measured["pair_sha256"],
        original_request_sha256=old_hash,
        original_response_sha256=seeds().response_digest(response),
        original_answer_sha256=contracts.value_digest(visible),
        original_pair_sha256=contracts.value_digest(response.provenance.model_dump(mode="json")),
        original_validator_sha256="a" * 64, original_wire_sha256=seeds().wire_digest(original, "openai_api"),
        original_outcome="validated", response=response, visible_output=visible)
    raw = case.auth.model_dump(mode="json")
    raw["id"] = "seeded-real-grant"
    raw["rows"][0]["completion"] = CompletionPolicy().model_dump(mode="json")
    raw["rows"][0]["stages"][0]["seed_sha256"] = contracts.value_digest(seed.model_dump(mode="json"))
    case.auth = contracts.TrialAuthorization.model_validate_json(json.dumps(raw))
    approve(case.ledger, case.auth)
    case.seed = seed
    return case


def real_runner(case):
    return controller.TrialRunner(case.ledger, case.auth.id, credential_store=case.ctx["credential_store"],
        token_store=case.ctx["token_store"], clock=lambda: 3.0)


def real_peer(case, monkeypatch):
    from tests import test_sa_article_review_trial_real as fixtures
    encode = fixtures.encode_result
    def encode_source(raw, request):
        # The older fixture inverse expects source blocks, not repair feedback.
        source = deepcopy(request)
        if source.get("completion", {}).get("round"):
            source["content"].pop()
        return encode(raw, source)
    monkeypatch.setattr(fixtures, "encode_result", encode_source)
    return fixtures.SDKPeer(case.inputs)


@pytest.mark.parametrize("concurrency", [1, 2])
def test_real_orchestrator_repairs_seed_then_runs_dependent_stage(tmp_path, assets, concurrency, monkeypatch):
    case = real_seed_case(tmp_path, assets, concurrency=concurrency)
    peer = real_peer(case, monkeypatch)
    with real_runner(case) as run:
        asyncio.run(case.module.run_real(run, case.inputs, run_notes={}, transport_for=peer.transport_for,
            historical_seeds={"P1/A0001": case.seed}))
    assert [key for key, body in peer.requests] == ["P1/A0001", "P1/B0001"]
    state = grant(case)
    assert state["attempts"]["P1/A0001"]["completion"]["round"] == 1
    assert state["attempts"]["P1/B0001"]["completion"]["round"] == 0
    report = next(r for r in case.module.real_report(case.auth, state["attempts"], case.inputs, {}) if r["row_id"] == "P1")
    assert report["stage_details"]["A0001"]["historical_seed_count"] == 1
    assert report["stage_details"]["A0001"]["physical_calls"] == 1
    assert report["usage"]["charged"]["input_tokens"] == 246
    assert not case.ledger.read()["grants"]["fabricated-real-grant"]["attempts"]


@pytest.mark.parametrize("concurrency", [1, 2])
def test_real_orchestrator_budget_resume_uses_retained_seed(tmp_path, assets, concurrency, monkeypatch):
    case = real_seed_case(tmp_path, assets, limit=1, concurrency=concurrency)
    peer = real_peer(case, monkeypatch)
    with real_runner(case) as run, pytest.raises(ValueError, match="trial_budget_paused"):
        asyncio.run(case.module.run_real(run, case.inputs, run_notes={}, transport_for=peer.transport_for,
            historical_seeds={"P1/A0001": case.seed}))
    assert not peer.requests and grant(case)["attempts"]["P1/A0001"]["kind"] == "historical_seed"
    addition = dict(row_id="P1", request_id="real-seed-topup", approval_reference="real-budget",
        input_tokens=3_000_000, output_tokens=0)
    approval = contracts.TrialApproval(authorization_sha256=contracts.value_digest([grant(case)["sha256"], addition]),
        approval_reference=addition["approval_reference"], phase="real")
    controller.top_up(case.ledger, case.auth.id, **addition, approval=approval)
    with real_runner(case) as run:
        asyncio.run(case.module.run_real(run, case.inputs, run_notes={}, transport_for=peer.transport_for))
    assert [key for key, body in peer.requests] == ["P1/A0001", "P1/B0001"]


def test_native_old_adapter_stamp_can_differ_without_model_alias_ban(tmp_path):
    case = configured(tmp_path)
    old = case.seed.response.model_copy(update={
        "provenance": case.seed.response.provenance.model_copy(update={"adapter_version": "6"})})
    repin(case, case.seed.model_copy(update={"response": old,
        "original_response_sha256": seeds().response_digest(old),
        "original_pair_sha256": contracts.value_digest(old.provenance.model_dump(mode="json"))}))
    with runner(case) as run:
        assert execute(case, run) is not None
    assert len(case.client.calls) == 1


def test_unpinned_or_untyped_seed_cannot_authorize_fresh_dispatch(tmp_path):
    case = configured(tmp_path)
    with runner(case) as run:
        with pytest.raises(ValueError, match="trial_seed_"):
            execute(case, run, seed=case.seed.model_dump(mode="json"))
        with pytest.raises(ValueError, match="trial_seed_"):
            asyncio.run(run.run_stage("P1", "B", inputs={"stage": "comparison"}, build=build_stage,
                validate=validate_seed_stage, transport=case.transport, seed=case.seed))
    assert not case.client.calls


def test_real_resume_rechecks_finished_seed_pin_before_dependent_dispatch(tmp_path, assets, monkeypatch):
    case = real_seed_case(tmp_path, assets, limit=1_050_000)
    peer = real_peer(case, monkeypatch)
    with real_runner(case) as run, pytest.raises(ValueError, match="trial_budget_paused"):
        asyncio.run(case.module.run_real(run, case.inputs, run_notes={}, transport_for=peer.transport_for,
            historical_seeds={"P1/A0001": case.seed}))
    assert len(peer.requests) == 1
    with case.ledger.edit() as state:
        first = state["grants"][case.auth.id]["attempts"]["P1/A0001"]["rounds"][0]
        first["seed"]["original_validator_sha256"] = "f" * 64
        first["seed_sha256"] = contracts.value_digest(first["seed"])
    addition = dict(row_id="P1", request_id="tamper-topup", approval_reference="real-budget",
        input_tokens=123, output_tokens=0)
    approval = contracts.TrialApproval(authorization_sha256=contracts.value_digest([grant(case)["sha256"], addition]),
        approval_reference=addition["approval_reference"], phase="real")
    controller.top_up(case.ledger, case.auth.id, **addition, approval=approval)
    with real_runner(case) as run, pytest.raises(ValueError, match="trial_seed_"):
        asyncio.run(case.module.run_real(run, case.inputs, run_notes={}, transport_for=peer.transport_for))
    assert len(peer.requests) == 1


def drifted_builder(route, inputs, dependencies):
    request = build_stage(route, inputs, dependencies)
    if inputs["change"] == "prompt":
        request["system"] += " changed"
    elif inputs["change"] == "schema":
        request["response_schema"]["title"] += "Changed"
    else:
        request["content"][0]["text"] += " "
    return request


@pytest.mark.parametrize("change", ["prompt", "schema", "source"])
def test_actual_changed_request_is_rejected_without_fresh_dispatch(tmp_path, change):
    case = configured(tmp_path)
    case.inputs["change"] = change
    seed = case.seed.model_copy(update={"input_sha256": contracts.value_digest(case.inputs)})
    raw = case.auth.model_dump(mode="json")
    raw["id"] += "-drift"
    raw["rows"][0]["stages"][0].update(seed_sha256=contracts.value_digest(seed.model_dump(mode="json")),
        input_sha256=seed.input_sha256, builder_sha256=contracts.callable_digest(drifted_builder))
    case.auth = contracts.TrialAuthorization.model_validate_json(json.dumps(raw))
    approve(case.ledger, case.auth)
    with runner(case) as run, pytest.raises(ValueError):
        asyncio.run(run.run_stage("P1", "A", inputs=case.inputs, build=drifted_builder,
            validate=validate_seed_stage, transport=case.transport, seed=seed))
    assert not case.client.calls and not grant(case)["attempts"]


def test_saved_native_response_shape_and_hash_are_retained_without_new_flags(tmp_path):
    from src.sa.article_review_transport import ModelResult
    case = configured(tmp_path)
    saved = case.seed.response.model_dump(mode="json")
    saved.pop("visible_output", None)
    saved.pop("failure", None)
    response = ModelResult.model_validate_json(json.dumps(saved))
    repin(case, case.seed.model_copy(update={"response": response,
        "original_response_sha256": contracts.value_digest(saved)}))
    with runner(case) as run:
        assert execute(case, run) is not None
    event = grant(case)["attempts"]["P1/A"]["rounds"][0]
    assert event["seed"]["response"] == saved
    assert event["original_response_sha256"] == contracts.value_digest(saved)
    assert "visible_output" not in event["seed"]["response"]
    assert "failure" not in event["seed"]["response"]


def test_matrix_report_uses_stable_matrix_order_without_renumbering_plans(tmp_path, monkeypatch):
    case = configured(tmp_path)
    order = tuple(reversed(sorted(contracts.MATRIX)))
    monkeypatch.setattr(contracts, "MATRIX_ROWS", tuple(("canonical-" + str(i), pair)
        for i, pair in enumerate(order)), raising=False)
    report = controller.matrix_report(case.auth, {})
    assert len(report) == 12
    assert [(r["model"], r["effort"], r["adapter"]) for r in report] == list(order)
    assert next(r for r in report if r["model"] == "gpt-6-luna" and r["adapter"] == "openai_api")["row_id"] == "P1"
    assert sum(r["status"] == "not_run" for r in report) == 12


def test_real_report_uses_stable_matrix_order_without_renumbering_plans(tmp_path, assets, monkeypatch):
    case = real_seed_case(tmp_path, assets)
    order = tuple(reversed(sorted(contracts.MATRIX)))
    monkeypatch.setattr(contracts, "MATRIX_ROWS", tuple(("canonical-" + str(i), pair)
        for i, pair in enumerate(order)), raising=False)
    report = case.module.real_report(case.auth, {}, case.inputs, {})
    assert len(report) == 12
    assert [(r["model"], r["effort"], r["adapter"]) for r in report] == list(order)
    assert next(r for r in report if r["approved"])["row_id"] == "P1"
