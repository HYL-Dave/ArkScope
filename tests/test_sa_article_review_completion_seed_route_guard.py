"""Seed admission uses the selected native route guard without an ambient scope."""

import hashlib
import json

import pytest

from src.agents.shared.output_boundary import (
    OutputBoundaryError, OutputGuard, activate_output_guard, current_output_guard,
)
from src.sa.article_review_completion import initial_request
from src.sa.article_review_diagnostics import DiagnosticIssue
from src.sa.article_review_route import review_payload_preflight
from tests.test_sa_article_review_claude import no_real_execution, prepared_only
from tests.test_sa_article_review_chatgpt import synthetic_only
from tests.test_sa_article_review_completion_seed_compatibility import (
    active, execute, native_openai_case, pin, state,
)
from tests.test_sa_article_review_completion_seed_diagnostics import change_diagnostic, configured_diagnostic
from tests.test_sa_article_review_completion_seeds import approve, seeds, validate_seed_stage
from tests.test_sa_article_review_route import private_config
from tests.test_sa_article_review_trial_entry import build_stage
from tools.dev.sa_review_trial import contracts, controller


def guarded_api():
    function = getattr(seeds(), "guarded_seed_event", None)
    assert callable(function), "missing shared current-route seed guard"
    return function


def inject_visible(case, text):
    value = json.loads(case.seed.visible_output)
    value["claims"][0]["text"] = text
    visible = json.dumps(value)
    updates = dict(visible_output=visible, original_answer_sha256=contracts.value_digest(visible))
    if case.seed.diagnostic is not None:
        updates["diagnostic"] = case.seed.diagnostic.model_copy(update={
            "original_delivery_sha256": contracts.value_digest(value)})
    pin(case, case.seed.model_copy(update=updates))


def inject_old_metadata(case, marker):
    native = case.seed.response
    summary = native.diagnostics if native is not None else case.seed.diagnostic.summary
    summary = summary.model_copy(update={"issues": (*summary.issues,
        DiagnosticIssue(phase=summary.phase, loc="claims", type=marker))})
    if native is not None:
        response = native.model_copy(update={"diagnostics": summary})
        pin(case, case.seed.model_copy(update=dict(response=response,
            original_response_sha256=seeds().response_digest(response))))
    else:
        change_diagnostic(case, summary=summary,
            failure=case.seed.diagnostic.failure.model_copy(update={"diagnostics": summary}))


def rotate_synthetic_api_key(case, secret):
    ctx = case.contexts[case.row_id]
    cid = case.route.provenance.credential_id
    ctx["credential_store"].update(cid, secret=secret)
    raw = case.auth.model_dump(mode="json")
    raw["id"] += "-rotated"
    row = next(row for row in raw["rows"] if row["id"] == case.row_id)
    row["receipt"]["pairing"]["auth_revision"] = hashlib.sha256(secret.encode()).hexdigest()
    admitted = contracts.PairPlan.model_validate_json(json.dumps(row))
    case.route = controller.resolve_pair(admitted, credential_store=ctx["credential_store"],
        token_store=ctx["token_store"])
    case.request = initial_request(build_stage(case.route, {"stage": "dossier"}, {}), admitted.completion)
    measured = review_payload_preflight(case.route, request=case.request)
    case.inputs = dict(stage="dossier", generation=case.request["generation"])
    case.seed = case.seed.model_copy(update=dict(input_sha256=contracts.value_digest(case.inputs),
        source_sha256=case.request["completion"]["source_sha256"], new_request_sha256=measured["request_sha256"],
        pair_sha256=measured["pair_sha256"]))
    row["stages"][0].update(input_sha256=case.seed.input_sha256,
        seed_sha256=contracts.value_digest(case.seed.model_dump(mode="json")))
    case.auth = contracts.TrialAuthorization.model_validate_json(json.dumps(raw))
    approve(case.ledger, case.auth)


def arguments(case):
    row = next(row for row in case.auth.rows if row.id == case.row_id)
    return dict(row=row, stage=row.stages[0], request=case.request,
        measured=review_payload_preflight(case.route, request=case.request),
        inputs=case.inputs, dependencies={}, validate=validate_seed_stage)


@pytest.mark.parametrize("carrier", ["native_result", "diagnostic_delivery"])
@pytest.mark.parametrize("location", ["retained", "decoded"])
def test_naked_trial_runner_rejects_current_selected_secret_without_import(
    tmp_path, monkeypatch, prepared_only, carrier, location,
):
    case = (native_openai_case(tmp_path) if carrier == "native_result" else
        configured_diagnostic(tmp_path, monkeypatch, prepared_only, mode="validated_dependency", now_valid=True))
    if location == "retained":
        inject_visible(case, "synthetic-key")
    else:
        # Same admitted synthetic account, new key; only canonical host identity
        # contains it. The old response was captured under a different key.
        rotate_synthetic_api_key(case, "synthetic")
        assert "synthetic" not in case.seed.visible_output
    assert current_output_guard() is None
    with active(case) as run, pytest.raises(ValueError, match="trial_seed_output_unsafe"):
        execute(case, run)
    assert current_output_guard() is None
    assert not case.calls and not state(case)["attempts"]
    assert controller._charge(state(case), case.row_id, "input_tokens") == 0


@pytest.mark.parametrize("secret", ["synthetic-access", "synthetic-refresh", "synthetic-id-token"])
def test_naked_oauth_seed_guard_uses_native_selected_token_components(
    tmp_path, monkeypatch, prepared_only, synthetic_only, secret,
):
    case = configured_diagnostic(tmp_path, monkeypatch, prepared_only, adapter="chatgpt",
        mode="validated_dependency", now_valid=True)
    inject_visible(case, secret)
    assert current_output_guard() is None
    with active(case) as run, pytest.raises(ValueError, match="trial_seed_output_unsafe"):
        execute(case, run)
    assert current_output_guard() is None and not case.calls and not state(case)["attempts"]


@pytest.mark.parametrize("carrier", ["native_result", "diagnostic_delivery"])
def test_naked_guard_checks_secret_only_in_original_metadata(tmp_path, monkeypatch, prepared_only, carrier):
    case = (native_openai_case(tmp_path) if carrier == "native_result" else
        configured_diagnostic(tmp_path, monkeypatch, prepared_only, mode="validated_dependency", now_valid=True))
    marker = "synthetic-key"
    inject_old_metadata(case, marker)
    assert current_output_guard() is None
    event = seeds().seed_event(case.seed, **arguments(case))
    assert event["status"] == "validated" and marker in json.dumps(event["seed"])
    assert marker not in json.dumps({key: value for key, value in event.items() if key != "seed"})
    with active(case) as run, pytest.raises(ValueError, match="trial_seed_output_unsafe"):
        execute(case, run)
    assert current_output_guard() is None and not case.calls and not state(case)["attempts"]
    assert controller._charge(state(case), case.row_id, "input_tokens") == 0


def test_guard_reregisters_native_selected_secrets_after_validation(
    tmp_path, monkeypatch, prepared_only, synthetic_only,
):
    from src.sa import article_review_transport
    case = configured_diagnostic(tmp_path, monkeypatch, prepared_only, adapter="chatgpt",
        mode="validated_dependency", now_valid=True)
    marker = "post-validation-token"
    inject_visible(case, marker)
    tokens = case.contexts[case.row_id]["token_store"]
    validated, reads = [], []
    original = article_review_transport._selected_secrets
    def observe(route):
        assert route is case.route
        reads.append(bool(validated))
        return original(route)
    def validate(inputs, dependencies, response):
        evidence = validate_seed_stage(inputs, dependencies, response)
        tokens.record.access_token = marker
        validated.append(True)
        return evidence
    monkeypatch.setattr(article_review_transport, "_selected_secrets", observe)
    args = {**arguments(case), "validate": validate}
    assert current_output_guard() is None
    with pytest.raises(ValueError, match="trial_seed_output_unsafe"):
        guarded_api()(case.seed, route=case.route, **args)
    assert reads == [False, True] and validated == [True]
    assert current_output_guard() is None and not case.calls and not state(case)["attempts"]


def test_guarded_helper_uses_exact_route_and_preserves_outer_guard(tmp_path, monkeypatch):
    guarded = guarded_api()
    from src.sa import article_review_transport
    case = native_openai_case(tmp_path)
    original = article_review_transport._selected_secrets
    calls = []
    def observe(route):
        calls.append(route)
        return original(route)
    monkeypatch.setattr(article_review_transport, "_selected_secrets", observe)
    outer = OutputGuard(["Retained text is present."])
    with activate_output_guard(outer):
        with pytest.raises(ValueError, match="trial_seed_output_unsafe"):
            guarded(case.seed, route=case.route, **arguments(case))
        assert current_output_guard() is outer
        for secret in ("Retained text is present.", "synthetic-key"):
            with pytest.raises(OutputBoundaryError):
                outer.check(secret)
    assert len(calls) == 1 and calls[0] is case.route and current_output_guard() is None
    assert not case.calls and not state(case)["attempts"]


def test_wrong_route_rejects_before_any_selected_secret_lookup(tmp_path, monkeypatch):
    guarded = guarded_api()
    from src.sa import article_review_transport
    case = native_openai_case(tmp_path)
    wrong = case.route.model_copy(update={"provenance": case.route.provenance.model_copy(update={
        "credential_id": "another-account"})})
    def forbidden(*args):
        pytest.fail("secret lookup outside the already admitted pair")
    monkeypatch.setattr(article_review_transport, "_selected_secrets", forbidden)
    with pytest.raises(ValueError, match="trial_seed_pair_changed"):
        guarded(case.seed, route=wrong, **arguments(case))
    assert not state(case)["attempts"]


def test_pure_proof_does_not_claim_route_secret_protection(tmp_path, monkeypatch):
    guarded = guarded_api()
    from src.sa import article_review_transport
    case = native_openai_case(tmp_path)
    inject_visible(case, "synthetic-key")
    original = article_review_transport._selected_secrets
    def forbidden(*args):
        pytest.fail("unadmitted pure proof performed a credential lookup")
    monkeypatch.setattr(article_review_transport, "_selected_secrets", forbidden)
    assert seeds().seed_event(case.seed, **arguments(case))["status"] == "validated"
    monkeypatch.setattr(article_review_transport, "_selected_secrets", original)
    with pytest.raises(ValueError, match="trial_seed_output_unsafe"):
        guarded(case.seed, route=case.route, **arguments(case))
    assert not case.calls and not state(case)["attempts"]


@pytest.mark.parametrize("carrier", ["native_result", "diagnostic_delivery"])
def test_naked_selected_guard_accepts_safe_seed_without_dispatch(tmp_path, monkeypatch, prepared_only, carrier):
    case = (native_openai_case(tmp_path) if carrier == "native_result" else
        configured_diagnostic(tmp_path, monkeypatch, prepared_only, mode="validated_dependency", now_valid=True))
    assert current_output_guard() is None
    with active(case) as run:
        assert execute(case, run) is not None
    assert current_output_guard() is None and not case.calls
    assert controller._charge(state(case), case.row_id, "input_tokens") == 0
