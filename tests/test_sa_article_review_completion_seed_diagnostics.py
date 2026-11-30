"""Native terminal checks precede a retained failure, not an original result."""

import asyncio
from copy import deepcopy
import hashlib
import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.agents.shared.output_boundary import OutputGuard, activate_output_guard
from src.sa.article_review_completion import CompletionPolicy, initial_request
from src.sa.article_review_diagnostics import diagnostic_scope
from src.sa.article_review_route import ReviewUnavailable, ReviewUsage, _json, review_payload_preflight
from tests.test_sa_article_review_claude import no_real_execution, prepared_only
from tests.test_sa_article_review_chatgpt import synthetic_only
from tests.test_sa_article_review_completion_seed_compatibility import active, execute, pin, state
from tests.test_sa_article_review_completion_seeds import (
    approve, good_delivery, seeds, top_up, validate_seed_stage,
)
from tests.test_sa_article_review_trial_entry import build_stage, fake_openai, setup_trial
from tests.test_sa_article_review_route import private_config
from tools.dev.sa_review_trial import contracts, controller
from tools.dev.sa_review_trial.rounds import physical_attempts, round_summary


def diagnostic_api():
    module = seeds()
    assert hasattr(module, "HistoricalDiagnostic"), "missing typed diagnostic carrier"
    assert {"carrier", "diagnostic"} <= set(module.HistoricalSeed.model_fields)
    return module


def legacy_quote_decoder(value, content):
    # Synthetic old codec defect, downstream of real native protocol checks.
    raise ValueError("delivery_quote_missing")


def native_transport(adapter, route, value, monkeypatch, prepared_only):
    if adapter == "openai_api":
        from src.auth_drivers.article_review_openai_api import OpenAIReviewTransport
        _, peer = fake_openai(route.provenance.model)
        peer.reply.output[0].content[0].text = json.dumps(value)
        return OpenAIReviewTransport(client=peer, test_only=True), peer
    if adapter == "anthropic_api":
        from tests import test_sa_article_review_anthropic_api as fixtures
        peer = fixtures.FakeClient(fixtures.response(value, model=route.provenance.model))
        return fixtures.api().AnthropicReviewTransport(client=peer, test_only=True), peer
    if adapter == "chatgpt":
        from tests import test_sa_article_review_chatgpt as fixtures
        reply = fixtures.response(value)
        reply.model = route.provenance.model
        peer = fixtures.FakeClient(reply)
        return fixtures.api().ChatGPTReviewTransport(transport=peer, test_only=True), peer
    from tests import test_sa_article_review_claude as fixtures
    messages = fixtures.reply(value, model=route.provenance.model)
    terminal = messages[-1]
    terminal.stop_reason = "tool_use"
    terminal.total_cost_usd = .1
    terminal.model_usage[route.provenance.model]["costUSD"] = .1
    terminal.model_usage["claude-haiku-5-5"] = dict(inputTokens=17, outputTokens=11,
        cacheReadInputTokens=0, cacheCreationInputTokens=0, provider="firstParty",
        webSearchRequests=0, canonicalModel="claude-haiku-5-5", costUSD=0)
    peer = fixtures.Fake(messages)
    monkeypatch.setattr(prepared_only, "_claude_query", peer.query)
    return prepared_only.ClaudeReviewTransport(transport=peer, test_only=True), peer


def configured_diagnostic(tmp_path, monkeypatch, prepared_only, *, adapter="openai_api",
                          mode="repair", now_valid=False, max_repairs=2, limit=10_000_000, defect="missing"):
    module = diagnostic_api()
    _, _, base, ledger, contexts, _ = setup_trial(tmp_path)
    row = next(row for row in base.rows if row.receipt.pairing.adapter == adapter
        and (adapter != "claude" or row.receipt.pairing.model == "claude-sonnet-5-5"))
    ctx = contexts[row.id]
    if adapter == "chatgpt":
        from tests.test_sa_article_review_chatgpt import Tokens
        ctx["token_store"] = tokens = Tokens()
        raw = row.model_dump(mode="json")
        pair = raw["receipt"]["pairing"]
        pair["auth_revision"] = contracts.value_digest([pair["credential_id"], pair["auth_mode"],
            {k: v for k, v in tokens.record.metadata.items() if k != "id_token"}, "pro"])
        row = contracts.PairPlan.model_validate_json(json.dumps(raw))
    route = controller.resolve_pair(row, credential_store=ctx["credential_store"], token_store=ctx["token_store"])
    old_request = build_stage(route, {"stage": "dossier"}, {})
    old_measured = review_payload_preflight(route, request=old_request)
    value = good_delivery()
    if not now_valid:
        if defect == "schema":
            value["kinds"] = ["unknown-kind"]
        else:
            value["claims"][0]["evidence"][0]["quote"] = "x" if defect == "ambiguous" else "not in retained source"
    original_transport, peer = native_transport(adapter, route, value, monkeypatch, prepared_only)
    from tests.test_sa_article_review_claude import admitted
    from src.sa import article_review_dossier_delivery as delivery
    with diagnostic_scope(requested_model=route.provenance.model,
            request_sha256=old_measured["request_sha256"]) as capture:
        with monkeypatch.context() as old_codec:
            if now_valid:
                old_codec.setattr(delivery, "decode", legacy_quote_decoder)
            with pytest.raises(ReviewUnavailable) as caught:
                asyncio.run(original_transport.run(route=route, request=admitted(route, old_request)))
        capture.finish()
        artifact = capture.private_record()
        summary = capture.summary()
    expected = {"missing": "delivery_quote_missing", "ambiguous": "delivery_quote_ambiguous",
        "schema": "delivery_schema_invalid"}[defect]
    assert caught.value.failure.detail == expected
    assert len(peer.calls) == 1 and peer.closed
    failure = caught.value.failure.model_copy(update={"diagnostics": summary})
    accounting = ReviewUsage.model_validate(summary.usage.model_dump())
    snapshot = next(item for item in artifact["snapshots"] if item["kind"] == "delivery_value")
    assert snapshot["status"] == "complete" and snapshot["value"] == value
    original_attempt = dict(status="failed", result=None, failure=module.response_record(failure),
        diagnostics=module.response_record(summary), request_sha256=old_measured["request_sha256"],
        **accounting.model_dump(mode="json"))
    code = contracts.code_identity()
    diagnostic = module.HistoricalDiagnostic(version="native-decode-after-terminal-v1",
        original_execution_revision=code.revision,
        original_attempt_sha256=contracts.value_digest(original_attempt),
        original_input_sha256=contracts.value_digest({"stage": "dossier"}),
        original_generation_sha256=contracts.value_digest(old_request["generation"]),
        original_diagnostic_sha256=hashlib.sha256(_json(artifact)).hexdigest(),
        original_diagnostics_code_sha256=hashlib.sha256(Path(importlib.import_module(
            "src.sa.article_review_diagnostics").__file__).read_bytes()).hexdigest(),
        original_protocol_sha256=contracts.value_digest(dict(adapter=adapter,
            code=code.model_dump(mode="json"), failure=module.response_record(failure))),
        original_failure_sha256=contracts.value_digest(module.response_record(failure)),
        original_summary_sha256=contracts.value_digest(module.response_record(summary)),
        original_accounting_sha256=contracts.value_digest(accounting.model_dump(mode="json")),
        original_delivery_sha256=snapshot["sha256"], pairing=route.provenance,
        failure=failure, summary=summary, accounting=accounting)
    policy = CompletionPolicy(max_repairs=max_repairs)
    request = initial_request(old_request, policy)
    measured = review_payload_preflight(route, request=request)
    inputs = dict(stage="dossier", generation=request["generation"])
    visible = _json(value).decode()
    seed = module.HistoricalSeed(version="1", carrier="diagnostic_delivery", mode=mode,
        row_id=row.id, stage_id="A", stage="dossier", input_sha256=contracts.value_digest(inputs),
        dependencies_sha256=contracts.value_digest({}), source_sha256=request["completion"]["source_sha256"],
        new_request_sha256=measured["request_sha256"], pair_sha256=measured["pair_sha256"],
        original_request_sha256=old_measured["request_sha256"], original_response_sha256=None,
        original_answer_sha256=contracts.value_digest(visible),
        original_pair_sha256=contracts.value_digest(route.provenance.model_dump(mode="json")),
        original_validator_sha256=contracts.callable_digest(validate_seed_stage),
        original_wire_sha256=module.wire_digest(old_request, adapter), original_outcome="failed",
        original_transport_sha256=hashlib.sha256(Path(importlib.import_module(
            "src.auth_drivers.article_review_" + adapter).__file__).read_bytes()).hexdigest(),
        original_code_sha256=contracts.value_digest(dict(code=code.model_dump(mode="json"),
            old_codec=contracts.callable_digest(legacy_quote_decoder) if now_valid else None)),
        original_dependency_projection_sha256=module.dependency_projection_digest(old_request, adapter),
        response=None, diagnostic=diagnostic, visible_output=visible)
    raw = base.model_dump(mode="json")
    raw["id"] = "diagnostic-seed"
    index = next(index for index, entry in enumerate(raw["rows"]) if entry["id"] == row.id)
    raw["rows"][index] = row.model_dump(mode="json")
    raw["rows"][index].update(input_tokens=limit, completion=policy.model_dump(mode="json"))
    raw["rows"][index]["stages"][0].update(input_sha256=seed.input_sha256,
        validator_sha256=contracts.callable_digest(validate_seed_stage),
        seed_sha256=contracts.value_digest(seed.model_dump(mode="json")))
    auth = contracts.TrialAuthorization.model_validate_json(json.dumps(raw))
    approve(ledger, auth)
    if adapter == "openai_api":
        transport, client = fake_openai(route.provenance.model)
        client.reply.output[0].content[0].text = json.dumps(good_delivery())
        calls = client.calls
    else:
        transport = type(original_transport)()
        client, calls = None, []
        async def forbidden(**kwargs):
            calls.append(kwargs)
            pytest.fail("unexpected non-OpenAI synthetic repair")
        transport.run = forbidden
    return SimpleNamespace(ledger=ledger, auth=auth, contexts=contexts, row_id=row.id, seed=seed,
        request=request, inputs=inputs, route=route, transport=transport, client=client, calls=calls,
        original_attempt=original_attempt, artifact=artifact)


def change_diagnostic(case, **changes):
    diagnostic = case.seed.diagnostic.model_copy(update=changes)
    updates = dict(original_failure_sha256=contracts.value_digest(seeds().response_record(diagnostic.failure)),
        original_summary_sha256=contracts.value_digest(seeds().response_record(diagnostic.summary)),
        original_accounting_sha256=contracts.value_digest(diagnostic.accounting.model_dump(mode="json")))
    diagnostic = diagnostic.model_copy(update=updates)
    pin(case, case.seed.model_copy(update={"diagnostic": diagnostic}))


@pytest.mark.parametrize("adapter", ["openai_api", "anthropic_api", "chatgpt", "claude"])
def test_diagnostic_content_has_no_original_model_result(tmp_path, monkeypatch, prepared_only, synthetic_only, adapter):
    case = configured_diagnostic(tmp_path, monkeypatch, prepared_only, adapter=adapter, max_repairs=0)
    before = case.seed.model_dump(mode="json")
    assert case.seed.response is None and case.seed.original_response_sha256 is None
    assert "response" not in before and "original_response_sha256" not in before
    with active(case) as run:
        assert execute(case, run) is None
    event = state(case)["attempts"][case.row_id + "/A"]
    assert event["seed"] == before and event["result_origin"] == "current_seed_validation"
    assert event["original_response_sha256"] is None
    assert event["original_diagnostic_sha256"] == case.seed.diagnostic.original_diagnostic_sha256
    assert event["result"]["status"] == "invalid"
    assert event["completion_feedback"]["code"] == "delivery_quote_missing"
    assert event["completion_stop"] == "exhausted" and not case.calls
    assert controller._charge(state(case), case.row_id, "input_tokens") == 0
    report = round_summary(event)
    assert report["historical_seed_carrier"] == "diagnostic_delivery"
    assert report["historical_accounting"] == case.seed.diagnostic.accounting.model_dump(mode="json")
    assert report["historical_usage"] == case.seed.diagnostic.summary.usage.model_dump(mode="json")
    assert report["historical_seed_count"] == 1 and report["physical_calls"] == 0


@pytest.mark.parametrize("adapter", ["openai_api", "anthropic_api", "chatgpt"])
def test_diagnostic_failed_original_can_now_validate_without_dispatch(
    tmp_path, monkeypatch, prepared_only, synthetic_only, adapter,
):
    case = configured_diagnostic(tmp_path, monkeypatch, prepared_only, adapter=adapter,
        mode="validated_dependency", now_valid=True, limit=1)
    with active(case) as run:
        assert execute(case, run) is not None
    event = state(case)["attempts"][case.row_id + "/A"]
    assert event["status"] == event["completion_stop"] == "validated"
    assert event["seed"]["original_outcome"] == "failed" and not case.calls
    assert not physical_attempts(event) and controller._charge(state(case), case.row_id, "input_tokens") == 0


def test_diagnostic_dependency_failure_cannot_repair_or_authorize_b(tmp_path, monkeypatch, prepared_only):
    case = configured_diagnostic(tmp_path, monkeypatch, prepared_only, mode="validated_dependency")
    from tests.test_sa_article_review_trial_entry import execute as execute_plain
    with active(case) as run:
        assert execute(case, run) is None
        with pytest.raises(ValueError, match="trial_dependency_unavailable"):
            execute_plain(run, stage="B", transport=case.transport)
    event = state(case)["attempts"]["P1/A"]
    assert event["completion_stop"] == "exhausted" and not case.calls


@pytest.mark.parametrize("max_repairs", [0, 1, 2])
def test_diagnostic_repair_bound_charges_new_physical_calls_only(tmp_path, monkeypatch, prepared_only, max_repairs):
    case = configured_diagnostic(tmp_path, monkeypatch, prepared_only, max_repairs=max_repairs)
    case.client.reply.output[0].content[0].text = '{"broken":'
    with active(case) as run:
        assert execute(case, run) is None
    event = state(case)["attempts"]["P1/A"]
    assert len(case.calls) == len(physical_attempts(event)) == max_repairs
    assert event["completion_stop"] == "exhausted"
    assert controller._charge(state(case), "P1", "input_tokens") == 123 * max_repairs


def test_diagnostic_budget_pause_resumes_without_reimport_or_charge(tmp_path, monkeypatch, prepared_only):
    case = configured_diagnostic(tmp_path, monkeypatch, prepared_only, limit=1)
    with active(case) as run, pytest.raises(ValueError, match="trial_budget_paused"):
        execute(case, run)
    before = deepcopy(state(case)["attempts"]["P1/A"])
    assert before["kind"] == "historical_seed" and not case.calls
    top_up(case, 3_000_000)
    with active(case) as run:
        assert execute(case, run) is not None
    assert state(case)["attempts"]["P1/A"]["rounds"] == [before]
    assert len(case.calls) == 1 and controller._charge(state(case), "P1", "input_tokens") == 123


@pytest.mark.parametrize("field", ["original_attempt_sha256", "original_input_sha256", "original_generation_sha256",
    "original_diagnostic_sha256", "original_diagnostics_code_sha256", "original_protocol_sha256",
    "original_failure_sha256", "original_summary_sha256", "original_accounting_sha256", "original_delivery_sha256"])
def test_diagnostic_pins_are_required_and_cannot_change_without_stage_pin(tmp_path, monkeypatch, prepared_only, field):
    case = configured_diagnostic(tmp_path, monkeypatch, prepared_only)
    changed = case.seed.diagnostic.model_copy(update={field: "f" * 64})
    with active(case) as run, pytest.raises(ValueError, match="trial_seed_pin_changed"):
        execute(case, run, seed=case.seed.model_copy(update={"diagnostic": changed}))
    raw = case.seed.model_dump(mode="json")
    del raw["diagnostic"][field]
    with pytest.raises(ValueError):
        seeds().HistoricalSeed.model_validate_json(json.dumps(raw))
    assert not case.calls and not state(case)["attempts"]


@pytest.mark.parametrize("field", ["original_failure_sha256", "original_summary_sha256",
    "original_accounting_sha256", "original_delivery_sha256"])
def test_repinning_does_not_hide_inconsistent_diagnostic_records(tmp_path, monkeypatch, prepared_only, field):
    case = configured_diagnostic(tmp_path, monkeypatch, prepared_only)
    pin(case, case.seed.model_copy(update={"diagnostic": case.seed.diagnostic.model_copy(update={field: "f" * 64})}))
    with active(case) as run, pytest.raises(ValueError, match="trial_seed_"):
        execute(case, run)
    assert not case.calls and not state(case)["attempts"]


@pytest.mark.parametrize("field,value", [("kind", "network"), ("kind", "auth"),
    ("http_status", 429), ("rate_limit_status", "rejected"), ("cleanup_failed", True),
    ("detail", "transport_secret"), ("detail", "usage_over_limit")])
def test_noncontent_failure_cannot_become_diagnostic_seed(tmp_path, monkeypatch, prepared_only, field, value):
    case = configured_diagnostic(tmp_path, monkeypatch, prepared_only)
    change_diagnostic(case, failure=case.seed.diagnostic.failure.model_copy(update={field: value}))
    with active(case) as run, pytest.raises(ValueError, match="trial_seed_"):
        execute(case, run)
    assert not case.calls and not state(case)["attempts"]


@pytest.mark.parametrize("field,value", [("capture_status", "redacted"), ("capture_status", "truncated"),
    ("dropped_snapshots", 1), ("model_name_rejected", True), ("phase", "response_structure"),
    ("finish_reason", "refusal"), ("finish_reason", "max_tokens"), ("usage_status", "invalid")])
def test_diagnostic_complete_json_is_not_terminal_or_capture_proof(tmp_path, monkeypatch, prepared_only, field, value):
    case = configured_diagnostic(tmp_path, monkeypatch, prepared_only)
    summary = case.seed.diagnostic.summary.model_copy(update={field: value})
    change_diagnostic(case, summary=summary, failure=case.seed.diagnostic.failure.model_copy(update={"diagnostics": summary}))
    with active(case) as run, pytest.raises(ValueError, match="trial_seed_"):
        execute(case, run)
    assert not case.calls and not state(case)["attempts"]


@pytest.mark.parametrize("secret", ["not in retained source", "synthetic"])
def test_current_output_guard_checks_visible_and_newly_decoded_result(tmp_path, monkeypatch, prepared_only, secret):
    case = configured_diagnostic(tmp_path, monkeypatch, prepared_only, now_valid=secret == "synthetic")
    with activate_output_guard(OutputGuard([secret])):
        with active(case) as run, pytest.raises(ValueError, match="trial_seed_output_unsafe"):
            execute(case, run)
    assert not case.calls and not state(case)["attempts"]


def test_diagnostic_history_mode_and_original_pins_remain_inspectable(tmp_path, monkeypatch, prepared_only):
    case = configured_diagnostic(tmp_path, monkeypatch, prepared_only)
    old = case.seed.model_dump(mode="json")
    with active(case) as run:
        assert execute(case, run) is not None
    event = state(case)["attempts"]["P1/A"]
    assert event["rounds"][0]["seed"] == old and len(case.calls) == 1
    assert event["rounds"][0]["result_origin"] == "current_seed_validation"
    assert case.original_attempt["status"] == "failed" and case.original_attempt["result"] is None
    pin(case, case.seed)
    with active(case) as run, pytest.raises(ValueError, match="trial_seed_duplicate"):
        execute(case, run)
    assert len(case.calls) == 1 and not state(case)["attempts"]


def test_request_pair_cannot_gain_allowance_by_changing_response_identity(tmp_path, monkeypatch, prepared_only):
    case = configured_diagnostic(tmp_path, monkeypatch, prepared_only)
    with active(case) as run:
        assert execute(case, run) is not None
    identity = SimpleNamespace(original_request_sha256=case.seed.original_request_sha256,
        original_pair_sha256=case.seed.original_pair_sha256, original_response_sha256="f" * 64)
    with pytest.raises(ValueError, match="trial_seed_duplicate"):
        controller._check_seed_duplicate(case.ledger.read(), identity)
    assert len(case.calls) == 1


def test_quote_failure_must_match_pinned_expansion_site(tmp_path, monkeypatch, prepared_only):
    case = configured_diagnostic(tmp_path, monkeypatch, prepared_only)
    summary = case.seed.diagnostic.summary.model_copy(update={"phase": "wire_validation"})
    change_diagnostic(case, summary=summary, failure=case.seed.diagnostic.failure.model_copy(update={"diagnostics": summary}))
    with active(case) as run, pytest.raises(ValueError, match="trial_seed_noncontent"):
        execute(case, run)
    assert not case.calls and not state(case)["attempts"]


@pytest.mark.parametrize("field,value", [("row_id", "P2"), ("stage_id", "B")])
def test_diagnostic_cannot_replay_across_row_or_stage(tmp_path, monkeypatch, prepared_only, field, value):
    case = configured_diagnostic(tmp_path, monkeypatch, prepared_only)
    pin(case, case.seed.model_copy(update={field: value}))
    with active(case) as run, pytest.raises(ValueError, match="trial_seed_binding_changed"):
        execute(case, run)
    assert not case.calls and not state(case)["attempts"]


@pytest.mark.parametrize("field", ["provider_delivery_complete", "trusted_helper", "original_ModelResult"])
def test_diagnostic_does_not_accept_normalized_authority_flags(tmp_path, monkeypatch, prepared_only, field):
    case = configured_diagnostic(tmp_path, monkeypatch, prepared_only)
    raw = case.seed.model_dump(mode="json")
    raw["diagnostic"][field] = True
    with pytest.raises(ValueError):
        seeds().HistoricalSeed.model_validate_json(json.dumps(raw))


def test_diagnostic_crash_after_import_resumes_before_first_repair(tmp_path, monkeypatch, prepared_only):
    case = configured_diagnostic(tmp_path, monkeypatch, prepared_only)
    run = active(case).__enter__()
    async def crash(*args, **kwargs):
        raise RuntimeError("synthetic before-dispatch crash")
    with monkeypatch.context() as patch:
        patch.setattr(run, "_dispatch", crash)
        with pytest.raises(RuntimeError, match="before-dispatch"):
            execute(case, run)
    before = deepcopy(state(case)["attempts"]["P1/A"])
    case.ledger.release_session(run._session)
    run._session = None
    with active(case) as resumed:
        assert execute(case, resumed) is not None
    assert state(case)["attempts"]["P1/A"]["rounds"] == [before] and len(case.calls) == 1


def test_diagnostic_pause_after_one_repair_never_resets_two_call_bound(tmp_path, monkeypatch, prepared_only):
    case = configured_diagnostic(tmp_path, monkeypatch, prepared_only, limit=1_050_000)
    case.client.reply.output[0].content[0].text = '{"broken":'
    with active(case) as run, pytest.raises(ValueError, match="trial_budget_paused"):
        execute(case, run)
    assert len(case.calls) == 1
    top_up(case, 123)
    with active(case) as resumed:
        assert execute(case, resumed) is None
    assert len(case.calls) == 2
    assert state(case)["attempts"]["P1/A"]["completion_stop"] == "exhausted"


@pytest.mark.parametrize("defect,code,phase", [("ambiguous", "delivery_quote_ambiguous", "expansion"),
    ("schema", "delivery_schema_invalid", "wire_validation")])
def test_other_reviewed_native_decode_sites_retain_fixed_feedback(tmp_path, monkeypatch, prepared_only, defect, code, phase):
    case = configured_diagnostic(tmp_path, monkeypatch, prepared_only, max_repairs=0, defect=defect)
    assert case.seed.diagnostic.summary.phase == phase
    with active(case) as run:
        assert execute(case, run) is None
    assert state(case)["attempts"]["P1/A"]["completion_feedback"]["code"] == code
    assert not case.calls


def test_new_decoded_result_is_guarded_before_semantic_callback(tmp_path, monkeypatch, prepared_only):
    from src.sa import article_review_dossiers
    case = configured_diagnostic(tmp_path, monkeypatch, prepared_only, now_valid=True)
    original = article_review_dossiers.validate_dossier
    calls = []
    def observed(*args, **kwargs):
        calls.append(True)
        return original(*args, **kwargs)
    monkeypatch.setattr(article_review_dossiers, "validate_dossier", observed)
    with activate_output_guard(OutputGuard(["synthetic"])):
        with active(case) as run, pytest.raises(ValueError, match="trial_seed_output_unsafe"):
            execute(case, run)
    assert not calls and not case.calls and not state(case)["attempts"]


@pytest.mark.parametrize("field,value", [("carrier", "native_result"), ("original_outcome", "validated"),
    ("original_response_sha256", "f" * 64), ("original_transport_sha256", None),
    ("original_code_sha256", None), ("original_dependency_projection_sha256", None)])
def test_diagnostic_carrier_cannot_claim_native_success_or_drop_code_proof(tmp_path, monkeypatch, prepared_only, field, value):
    case = configured_diagnostic(tmp_path, monkeypatch, prepared_only)
    raw = case.seed.model_dump(mode="json")
    raw[field] = value
    with pytest.raises(ValueError):
        seeds().HistoricalSeed.model_validate_json(json.dumps(raw))


def test_seed_output_guard_does_not_charge_json_escaping_again(tmp_path, monkeypatch):
    from src.agents.shared import output_boundary
    from src.auth_drivers.article_review_openai_api import _parse_response
    from tests.test_sa_article_review_completion_seeds import configured, execute as native_execute, repin, runner
    case = configured(tmp_path, invalid_json=True, max_repairs=0)
    # Three retained copies fit the guard; JSON escaping still exceeds its cap.
    visible = "\x00" * 15_000
    _, old_client = fake_openai(case.route.provenance.model)
    old_client.reply.output[0].content[0].text = visible
    with diagnostic_scope(requested_model=case.route.provenance.model) as capture:
        response = _parse_response(old_client.reply, route=case.route, stage="dossier", limit=1048576,
            wire=seeds().build_wire_request(case.request), controls=dict(model=case.route.provenance.model,
                effort="medium", max_output_tokens=8192))
        capture.finish()
        response = response.model_copy(update={"diagnostics": capture.summary()})
    repin(case, case.seed.model_copy(update=dict(response=response, visible_output=visible,
        original_response_sha256=seeds().response_digest(response),
        original_answer_sha256=contracts.value_digest(visible))))
    monkeypatch.setattr(output_boundary, "MAX_TEXT_CHARS", 64_000)
    with runner(case) as run:
        assert native_execute(case, run) is None
    assert not case.client.calls


def test_historical_report_keeps_unreported_usage_unknown():
    from tools.dev.sa_review_trial.rounds import _historical_usage
    assert _historical_usage(dict(seed=dict(carrier="diagnostic_delivery",
        diagnostic=dict(summary={})))) == dict(input_tokens=None, output_tokens=None, image_tokens=None, cost_usd=None)
