"""Narrow dependency reuse trusts pinned original transport, never helper labels."""

import asyncio
from copy import deepcopy
from dataclasses import replace
import hashlib
import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.sa.article_review_completion import CompletionPolicy, initial_request
from src.sa.article_review_diagnostics import diagnostic_scope
from src.sa.article_review_route import review_payload_preflight
from tests.test_sa_article_review_claude import (
    Fake, admitted, no_real_execution, prepared_only, registered_sonnet_alias, reply,
)
from tests.test_sa_article_review_completion_seeds import (
    approve, configured, good_delivery, seeds, validate_seed_stage,
)
from tests.test_sa_article_review_route import private_config
from tests.test_sa_article_review_trial_entry import build_stage, setup_trial
from tools.dev.sa_review_trial import contracts, controller


PROOF_FIELDS = {"original_transport_sha256", "original_code_sha256", "original_dependency_projection_sha256"}


def compatibility_api():
    module = seeds()
    assert callable(getattr(module, "dependency_projection_digest", None)), "missing separately versioned dependency projection"
    assert PROOF_FIELDS <= set(module.HistoricalSeed.model_fields), "missing original transport/code/projection pins"
    return module


def dependency_pins(request, adapter):
    module = importlib.import_module("src.auth_drivers.article_review_" + adapter)
    return dict(original_transport_sha256=hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest(),
        original_code_sha256=contracts.code_identity().tree_sha256,
        original_dependency_projection_sha256=seeds().dependency_projection_digest(request, adapter))


def pin(case, seed):
    raw = case.auth.model_dump(mode="json")
    raw["id"] += "-pinned"
    row = next(row for row in raw["rows"] if row["id"] == case.row_id)
    row["stages"][0]["seed_sha256"] = contracts.value_digest(seed.model_dump(mode="json"))
    case.auth = contracts.TrialAuthorization.model_validate_json(json.dumps(raw))
    case.seed = seed
    approve(case.ledger, case.auth)


def active(case):
    ctx = case.contexts[case.row_id]
    return controller.TrialRunner(case.ledger, case.auth.id, credential_store=ctx["credential_store"],
        token_store=ctx["token_store"], clock=lambda: 3.0)


def execute(case, run, *, seed=None):
    return asyncio.run(run.run_stage(case.row_id, "A", inputs=case.inputs, build=build_stage,
        validate=validate_seed_stage, transport=case.transport, seed=case.seed if seed is None else seed))


def state(case):
    return case.ledger.read()["grants"][case.auth.id]


def native_claude_case(tmp_path, monkeypatch, prepared_only, *, auxiliary=True, stop="tool_use", cost=.1,
                      selected_alias=None, auxiliary_alias=None, output_tokens=45):
    module = compatibility_api()
    _, _, base, ledger, contexts, _ = setup_trial(tmp_path)
    original = next(row for row in base.rows if row.receipt.pairing.adapter == "claude"
                    and row.receipt.pairing.model == "claude-sonnet-5-5")
    raw_row = original.model_dump(mode="json")
    raw_row["receipt"]["limits"]["max_budget_usd"] = .2
    old_row = contracts.PairPlan.model_validate_json(json.dumps(raw_row))
    ctx = contexts[old_row.id]
    old_route = controller.resolve_pair(old_row, credential_store=ctx["credential_store"],
        token_store=ctx["token_store"])
    old_request = build_stage(old_route, {"stage": "dossier"}, {})
    messages = reply(good_delivery(), model=old_route.provenance.model)
    if selected_alias:
        messages[0].data["model"] = selected_alias
        messages[1].model = selected_alias
    terminal = messages[-1]
    terminal.total_cost_usd, terminal.stop_reason = cost, stop
    terminal.model_usage[old_route.provenance.model]["costUSD"] = cost
    terminal.model_usage[old_route.provenance.model]["outputTokens"] = output_tokens
    if auxiliary:
        auxiliary_name = auxiliary_alias or "claude-haiku-5-5"
        terminal.model_usage[auxiliary_name] = dict(inputTokens=17, outputTokens=11,
            cacheReadInputTokens=0, cacheCreationInputTokens=0, provider="firstParty",
            webSearchRequests=0, canonicalModel=auxiliary_name, costUSD=0)
    fake = Fake(messages)
    monkeypatch.setattr(prepared_only, "_claude_query", fake.query)
    with diagnostic_scope(requested_model=old_route.provenance.model) as capture:
        response = asyncio.run(prepared_only.ClaudeReviewTransport(transport=fake, test_only=True).run(
            route=old_route, request=admitted(old_route, old_request)))
    response = response.model_copy(update={"diagnostics": capture.summary()})
    assert len(fake.calls) == 1
    raw_row["receipt"]["limits"]["max_budget_usd"] = None
    row = contracts.PairPlan.model_validate_json(json.dumps(raw_row))
    route = controller.resolve_pair(row, credential_store=ctx["credential_store"], token_store=ctx["token_store"])
    policy = CompletionPolicy()
    request = initial_request(build_stage(route, {"stage": "dossier"}, {}), policy)
    measured = review_payload_preflight(route, request=request)
    old_measured = review_payload_preflight(old_route, request=old_request)
    inputs = dict(stage="dossier", generation=request["generation"])
    visible = json.dumps(terminal.structured_output, sort_keys=True, separators=(",", ":"))
    seed = module.HistoricalSeed(version="1", mode="validated_dependency", row_id=row.id,
        stage_id="A", stage="dossier", input_sha256=contracts.value_digest(inputs),
        dependencies_sha256=contracts.value_digest({}), source_sha256=request["completion"]["source_sha256"],
        new_request_sha256=measured["request_sha256"], pair_sha256=measured["pair_sha256"],
        original_request_sha256=old_measured["request_sha256"],
        original_response_sha256=module.response_digest(response), original_answer_sha256=contracts.value_digest(visible),
        original_pair_sha256=contracts.value_digest(response.provenance.model_dump(mode="json")),
        original_validator_sha256=contracts.callable_digest(validate_seed_stage),
        original_wire_sha256=module.wire_digest(old_request, "claude"), original_outcome="validated",
        response=response, visible_output=visible, **dependency_pins(old_request, "claude"))
    raw = base.model_dump(mode="json")
    raw["id"] = "dependency-compatibility"
    index = next(index for index, item in enumerate(raw["rows"]) if item["id"] == row.id)
    raw["rows"][index] = row.model_dump(mode="json")
    raw["rows"][index]["completion"] = policy.model_dump(mode="json")
    raw["rows"][index]["stages"][0].update(input_sha256=seed.input_sha256,
        validator_sha256=contracts.callable_digest(validate_seed_stage),
        seed_sha256=contracts.value_digest(seed.model_dump(mode="json")))
    auth = contracts.TrialAuthorization.model_validate_json(json.dumps(raw))
    approve(ledger, auth)
    calls = []
    transport = prepared_only.ClaudeReviewTransport()

    async def forbidden(**kwargs):
        calls.append(kwargs)
        pytest.fail("dependency-only seed attempted a new model send")

    transport.run = forbidden
    return SimpleNamespace(ledger=ledger, auth=auth, contexts=contexts, row_id=row.id, seed=seed,
        request=request, old_request=old_request, inputs=inputs, route=route, transport=transport, calls=calls)


def native_openai_case(tmp_path):
    compatibility_api()
    case = configured(tmp_path, old_valid=True)
    case.row_id = "P1"
    case.calls = case.client.calls
    pin(case, case.seed.model_copy(update=dict(mode="validated_dependency",
        **dependency_pins(case.request, "openai_api"))))
    return case


def test_claude_dependency_keeps_multiturn_usage_above_single_request_cap(tmp_path, monkeypatch, prepared_only):
    case = native_claude_case(tmp_path, monkeypatch, prepared_only, output_tokens=128032)
    with active(case) as run:
        assert execute(case, run) is not None
    assert not case.calls
    attempt = state(case)["attempts"][case.row_id + "/A"]
    from tools.dev.sa_review_trial.rounds import round_summary
    assert round_summary(attempt)["historical_usage"]["output_tokens"] == 128043
    assert controller._charge(state(case), case.row_id, "output_tokens") == 0


@pytest.mark.parametrize("stop", ["tool_use", "end_turn"])
def test_completed_claude_dependency_reuses_auxiliary_usage_and_old_usd_cap(tmp_path, monkeypatch, prepared_only, stop):
    case = native_claude_case(tmp_path, monkeypatch, prepared_only, stop=stop)
    before = case.seed.model_dump(mode="json")
    assert case.seed.response.status == "completed"
    assert case.seed.response.diagnostics.observed_models == ("claude-sonnet-5-5", "claude-haiku-5-5")
    assert seeds().wire_digest(case.old_request, "claude") != seeds().wire_digest(case.request, "claude")
    assert case.seed.original_dependency_projection_sha256 == seeds().dependency_projection_digest(case.request, "claude")
    with active(case) as run:
        assert execute(case, run) is not None
    event = state(case)["attempts"][case.row_id + "/A"]
    assert not case.calls and event["status"] == event["completion_stop"] == "validated"
    assert event["seed"] == before and event["original_request_sha256"] != event["new_validation_request_sha256"]
    assert event["result"]["usage"]["input_tokens"] == 140
    assert controller._charge(state(case), case.row_id, "input_tokens") == 0
    assert "max_budget_usd" not in case.request["generation"]["parameters"]


def test_registered_selected_and_auxiliary_aliases_are_not_prefix_matching(
    tmp_path, monkeypatch, prepared_only, registered_sonnet_alias,
):
    from src import model_capabilities
    alias = "claude-haiku-reviewed-alias"
    cap = replace(model_capabilities.capability_for("claude-haiku-5-5"), aliases=(alias,))
    monkeypatch.setitem(model_capabilities._BY_EXACT, cap.id, cap)
    monkeypatch.setitem(model_capabilities._BY_EXACT, alias, cap)
    case = native_claude_case(tmp_path, monkeypatch, prepared_only,
        selected_alias=registered_sonnet_alias, auxiliary_alias=alias)
    assert registered_sonnet_alias in case.seed.response.diagnostics.observed_models
    assert alias in case.seed.response.diagnostics.observed_models
    with active(case) as run:
        assert execute(case, run) is not None
    assert not case.calls


def test_selected_model_guard_preserves_native_exact_selection_rule(tmp_path, monkeypatch, prepared_only):
    case = native_claude_case(tmp_path, monkeypatch, prepared_only)
    selected = "claude-sonnet-5-5-20990101"
    prepared_only._require_model(selected, selected)
    pair = case.route.provenance.model_copy(update={"model": selected})
    summary = case.seed.response.diagnostics.model_copy(update={"requested_model": selected,
        "observed_models": (selected, "claude-haiku-5-5")})
    response = case.seed.response.model_copy(update={"provenance": pair, "diagnostics": summary})
    seeds()._native_content(case.seed.model_copy(update={"response": response}), case.request, pair)
    assert not case.calls  # Identity-rule unit check, not route/model admission.


def test_actual_current_binding_is_still_required(tmp_path, monkeypatch):
    case = native_openai_case(tmp_path)
    with active(case) as run:
        def deny(*args, **kwargs):
            raise ValueError("current_binding_denied")
        monkeypatch.setattr(run, "_resolve_pair", deny)
        with pytest.raises(ValueError, match="current_binding_denied"):
            execute(case, run)
    assert not case.calls and not state(case)["attempts"]


@pytest.mark.parametrize("observed", [
    ["claude-haiku-5-5"], ["claude-sonnet-5-5", "helper"],
    ["claude-sonnet-5-5", "claude-haiku-5-5-unregistered"],
    ["claude-sonnet-5-5", "gpt-6-luna"], ["claude-opus-5-5", "claude-haiku-5-5"],
])
def test_aggregate_model_names_are_not_answer_authority(tmp_path, monkeypatch, prepared_only, observed):
    case = native_claude_case(tmp_path, monkeypatch, prepared_only)
    summary = case.seed.response.diagnostics.model_copy(update={"observed_models": tuple(observed)})
    response = case.seed.response.model_copy(update={"diagnostics": summary})
    pin(case, case.seed.model_copy(update={"response": response,
        "original_response_sha256": seeds().response_digest(response)}))
    with active(case) as run, pytest.raises(ValueError, match="trial_seed_"):
        execute(case, run)
    assert not case.calls and not state(case)["attempts"]


@pytest.mark.parametrize("field", ["capture_status", "model_name_rejected", "dropped_snapshots", "usage_status", "finish_reason"])
def test_success_claim_does_not_override_incomplete_or_rejected_diagnostics(tmp_path, field):
    case = native_openai_case(tmp_path)
    values = dict(capture_status="truncated", model_name_rejected=True, dropped_snapshots=1,
        usage_status="invalid", finish_reason="length")
    summary = case.seed.response.diagnostics.model_copy(update={field: values[field]})
    response = case.seed.response.model_copy(update={"diagnostics": summary})
    pin(case, case.seed.model_copy(update={"response": response,
        "original_response_sha256": seeds().response_digest(response)}))
    with active(case) as run, pytest.raises(ValueError, match="trial_seed_"):
        execute(case, run)
    assert not case.calls


def test_cost_blocked_original_is_not_a_validated_dependency(tmp_path, monkeypatch, prepared_only):
    case = native_claude_case(tmp_path, monkeypatch, prepared_only, cost=.3)
    assert case.seed.response.status == "incomplete"
    with active(case) as run, pytest.raises(ValueError, match="trial_seed_noncontent"):
        execute(case, run)
    assert not case.calls and not state(case)["attempts"]


def test_previously_failed_original_cannot_use_dependency_compatibility(tmp_path):
    case = native_openai_case(tmp_path)
    pin(case, case.seed.model_copy(update={"original_outcome": "failed"}))
    with active(case) as run, pytest.raises(ValueError, match="trial_seed_noncontent"):
        execute(case, run)
    assert not case.calls and not state(case)["attempts"]


@pytest.mark.parametrize("field", sorted(PROOF_FIELDS))
def test_original_proof_pins_are_required_and_bound_by_stage_pin(tmp_path, field):
    case = native_openai_case(tmp_path)
    with active(case) as run, pytest.raises(ValueError, match="trial_seed_pin_changed"):
        execute(case, run, seed=case.seed.model_copy(update={field: "f" * 64}))
    assert not case.calls and not state(case)["attempts"]
    raw = case.seed.model_dump(mode="json")
    del raw[field]
    with pytest.raises(ValueError):
        seeds().HistoricalSeed.model_validate_json(json.dumps(raw))


def test_repinned_wrong_dependency_projection_rejects_before_import(tmp_path):
    case = native_openai_case(tmp_path)
    pin(case, case.seed.model_copy(update={"original_dependency_projection_sha256": "f" * 64}))
    with active(case) as run, pytest.raises(ValueError, match="trial_seed_binding_changed"):
        execute(case, run)
    assert not case.calls and not state(case)["attempts"]


@pytest.mark.parametrize("field", sorted(PROOF_FIELDS))
def test_repair_mode_cannot_carry_dependency_exception_proof(tmp_path, field):
    raw = configured(tmp_path).seed.model_dump(mode="json")
    raw[field] = "f" * 64
    with pytest.raises(ValueError, match="trial_seed_dependency_proof_required"):
        seeds().HistoricalSeed.model_validate_json(json.dumps(raw))


@pytest.mark.parametrize("extra", ["trusted_helper", "approved", "auxiliary_models", "native_validated"])
def test_helper_names_and_normalized_flags_are_not_provenance(tmp_path, extra):
    case = native_openai_case(tmp_path)
    raw = case.seed.model_dump(mode="json")
    raw[extra] = "reviewed-helper"
    with pytest.raises(ValueError):
        seeds().HistoricalSeed.model_validate_json(json.dumps(raw))
    raw.pop(extra)
    raw["original_code_sha256"] = "reviewed-helper"
    with pytest.raises(ValueError):
        seeds().HistoricalSeed.model_validate_json(json.dumps(raw))


@pytest.mark.parametrize("field,value", [
    ("credential_policy", "api_key_pool"),
    ("provider", "anthropic"), ("model", "gpt-6.1-sol"), ("effort", "high"),
    ("sdk_version", "unreviewed-version"), ("sdk_package", "different-sdk"),
    ("auth_mode", "chatgpt_oauth"), ("auth_version", "different-auth"), ("adapter", "chatgpt"),
])
def test_dependency_revision_exception_does_not_allow_other_pair_changes(tmp_path, field, value):
    case = native_openai_case(tmp_path)
    changed = case.route.provenance.model_copy(update={field: value, "auth_revision": "f" * 64})
    with pytest.raises(ValueError, match="trial_seed_pair_changed"):
        seeds()._native_content(case.seed, case.request, changed)
    assert not case.calls


@pytest.mark.parametrize("mode", ["validated_dependency", "repair"])
def test_execution_account_and_revision_are_not_answer_identity(tmp_path, mode):
    case = native_openai_case(tmp_path)
    changed = case.route.provenance.model_copy(update={"credential_id": "explicit-new-account",
        "auth_revision": "f" * 64})
    before = case.seed.model_dump(mode="json")
    seed = case.seed if mode == "validated_dependency" else case.seed.model_copy(
        update={"mode": "repair", **dict.fromkeys(PROOF_FIELDS)})
    seeds()._native_content(seed, case.request, changed)
    assert case.seed.model_dump(mode="json") == before


@pytest.mark.parametrize("mode", ["validated_dependency", "repair"])
def test_cross_account_seed_keeps_provider_origin_and_never_dispatches(tmp_path, mode):
    from src.sa.article_review_route import _credential_reference
    case = native_openai_case(tmp_path)
    old_pair = case.seed.response.provenance.model_copy(update={
        "credential_id": "old-explicit-account", "auth_revision": "f" * 64})
    old_request = deepcopy(case.request)
    old_request.pop("completion", None)
    old_request["generation"]["credential_reference"] = _credential_reference(old_pair)
    response = case.seed.response.model_copy(update={"provenance": old_pair})
    changes = dict(mode=mode, response=response, original_response_sha256=seeds().response_digest(response),
        original_pair_sha256=contracts.value_digest(old_pair.model_dump(mode="json")),
        original_wire_sha256=seeds().wire_digest(old_request, "openai_api"))
    if mode == "repair":
        changes.update(dict.fromkeys(PROOF_FIELDS))
    pin(case, case.seed.model_copy(update=changes))
    before = case.seed.model_dump(mode="json")
    with active(case) as run:
        assert execute(case, run) is not None
    event = state(case)["attempts"][case.row_id + "/A"]
    assert not case.calls
    assert event["seed"] == before
    assert event["result"]["provenance"] == old_pair.model_dump(mode="json")
    assert event["result_origin"] == "current_seed_validation"
    assert event["validation_pair_sha256"] == case.seed.pair_sha256
    assert event["status"] == "validated"
    assert seeds().check_seed_event(event) == case.seed
    corrupt = deepcopy(event)
    corrupt["result"]["provenance"] = case.route.provenance.model_dump(mode="json")
    with pytest.raises(ValueError, match="trial_seed_history_invalid"):
        seeds().check_seed_event(corrupt)


def legacy_wire_digest(request, adapter):
    from src.sa.article_review_wire_schema import provider_schema
    wire = seeds().build_wire_request(request)
    wire.pop("completion", None)
    wire["provider_schema"] = provider_schema(wire["response_schema"], adapter=adapter, stage=request["stage"])
    for key in ("content", "canonical_content"):
        for block in wire[key]:
            if block["type"] == "image":
                block["data_sha256"] = hashlib.sha256(block.pop("data")).hexdigest()
    generation = {k: v for k, v in request["generation"].items()
                  if k not in {"schema_version", "validator_version", "adapter_version"}}
    return contracts.value_digest(dict(wire=wire, generation=generation,
        bounds=request["bounds"], tools=request["tools"]))


def test_projection_is_distinct_and_only_additionally_omits_two_host_controls(tmp_path):
    module = compatibility_api()
    case = configured(tmp_path)
    before = deepcopy(case.request)
    first = module.dependency_projection_digest(case.request, "openai_api")
    changed = deepcopy(case.request)
    changed.pop("completion")
    changed["generation"]["credential_reference"] = "f" * 64
    changed["generation"]["parameters"]["max_budget_usd"] = .2
    assert module.dependency_projection_digest(changed, "openai_api") == first
    assert module.wire_digest(changed, "openai_api") != module.wire_digest(case.request, "openai_api")
    assert first != module.wire_digest(case.request, "openai_api")
    assert module.wire_digest(case.request, "openai_api") == legacy_wire_digest(case.request, "openai_api")
    assert module.wire_digest(changed, "openai_api") == legacy_wire_digest(changed, "openai_api")
    assert case.request == before
    raw = case.seed.model_dump(mode="json")
    assert not PROOF_FIELDS & set(raw)
    assert module.HistoricalSeed.model_validate_json(json.dumps(raw)).model_dump(mode="json") == raw


@pytest.mark.parametrize("field", ["system", "model", "provider", "auth_mode", "effort", "output",
    "prompt", "schema", "bounds", "tools", "content", "unknown"])
def test_dependency_projection_keeps_every_other_model_visible_control(tmp_path, field):
    module = compatibility_api()
    case = configured(tmp_path)
    changed = deepcopy(case.request)
    changed.pop("completion")
    if field == "system":
        changed["system"] += " changed"
    elif field in {"model", "provider", "auth_mode"}:
        changed["generation"][field] = "different"
    elif field in {"effort", "output"}:
        changed["generation"]["parameters"]["effort" if field == "effort" else "max_output_tokens"] = "high" if field == "effort" else 8193
    elif field == "prompt":
        changed["generation"]["prompt_version"] = "different"
    elif field == "schema":
        changed["response_schema"]["title"] += "Changed"
    elif field == "bounds":
        changed["bounds"]["max_serialized_bytes"] += 1
    elif field == "tools":
        changed["tools"] = ["unapproved"]
    elif field == "content":
        next(block for block in changed["content"] if block["type"] == "text")["text"] += " changed"
    else:
        changed["generation"]["parameters"]["unknown"] = True
    try:
        digest = module.dependency_projection_digest(changed, "openai_api")
    except ValueError:
        return
    assert digest != module.dependency_projection_digest(case.request, "openai_api")


def test_repair_seed_does_not_acquire_dependency_host_control_or_model_exceptions(tmp_path, monkeypatch, prepared_only):
    case = native_claude_case(tmp_path, monkeypatch, prepared_only)
    pin(case, case.seed.model_copy(update={"mode": "repair", **dict.fromkeys(PROOF_FIELDS)}))
    with active(case) as run, pytest.raises(ValueError, match="trial_seed_binding_changed"):
        execute(case, run)
    assert not case.calls and not state(case)["attempts"]
