"""A retained dependency is not permission to repair or send a fresh answer."""

import asyncio
from copy import deepcopy
import json

import pytest

from tests.test_sa_article_review_completion_seeds import (
    approve, configured, execute, grant, real_peer, real_runner, real_seed_case,
    repin, runner, seeds,
)
from tests.test_sa_article_review_dossiers import assets
from tests.test_sa_article_review_route import private_config
from tools.dev.sa_review_trial import contracts, controller
from tools.dev.sa_review_trial.rounds import answer_attempts, physical_attempts, round_summary
from tests.test_sa_article_review_completion_seed_compatibility import dependency_pins


def mode_api():
    module = seeds()
    assert "mode" in module.HistoricalSeed.model_fields, "missing explicit pinned seed mode"
    assert module.HistoricalSeed.model_fields["mode"].is_required(), "seed repair permission must not default"
    return module


def set_mode(case, mode):
    pins = dependency_pins(case.request, "openai_api") if mode == "validated_dependency" else {}
    repin(case, case.seed.model_copy(update={"mode": mode, **pins}))


@pytest.mark.parametrize("invalid_json", [False, True])
def test_invalid_validated_dependency_records_failure_without_any_new_dispatch(tmp_path, invalid_json):
    mode_api()
    case = configured(tmp_path, invalid_json=invalid_json)
    set_mode(case, "validated_dependency")
    old = case.seed.model_dump(mode="json")
    with runner(case) as run:
        if invalid_json:
            with pytest.raises(ValueError, match="trial_seed_noncontent"):
                execute(case, run)
            assert not case.client.calls and not grant(case)["attempts"]
            return
        outcome = execute(case, run)
        assert not case.client.calls
        assert outcome is None
        with pytest.raises(ValueError, match="trial_attempt_consumed"):
            execute(case, run, seed=None)
    assert not case.client.calls
    event = grant(case)["attempts"]["P1/A"]
    assert event["kind"] == "historical_seed" and event["status"] == "failed"
    assert event["completion_stop"] == "exhausted"
    assert event["completion"]["max_repairs"] == 2
    assert event["completion_feedback"]["code"] == "dossier_claims_empty"
    assert event["seed"] == old and not physical_attempts(event)
    assert controller._charge(grant(case), "P1", "input_tokens") == 0
    assert controller._charge(grant(case), "P1", "output_tokens") == 0
    summary = round_summary(event)
    assert summary["historical_seed_mode"] == "validated_dependency"
    assert summary["historical_seed_count"] == 1 and summary["physical_calls"] == 0
    assert summary["historical_usage"]["input_tokens"] == 123


def test_currently_valid_dependency_imports_without_budget_or_send(tmp_path):
    mode_api()
    case = configured(tmp_path, old_valid=True, limit=1)
    set_mode(case, "validated_dependency")
    with runner(case) as run:
        assert execute(case, run) is not None
    assert not case.client.calls
    event = grant(case)["attempts"]["P1/A"]
    assert event["status"] == event["completion_stop"] == "validated"
    assert event["evidence"] and controller._charge(grant(case), "P1", "input_tokens") == 0


@pytest.mark.parametrize("max_repairs", [0, 1, 2])
def test_explicit_repair_mode_keeps_original_row_bound(tmp_path, max_repairs):
    mode_api()
    case = configured(tmp_path, max_repairs=max_repairs)
    assert case.seed.mode == "repair"
    case.client.reply.output[0].content[0].text = '{"broken":'
    with runner(case) as run:
        assert execute(case, run) is None
    event = grant(case)["attempts"]["P1/A"]
    assert len(case.client.calls) == len(physical_attempts(event)) == max_repairs
    assert event["completion_stop"] == "exhausted"
    assert controller._charge(grant(case), "P1", "input_tokens") == 123 * max_repairs
    assert round_summary(event)["historical_seed_mode"] == "repair"


@pytest.mark.parametrize("mode", [None, True, 0, "", "validated", "automatic"])
def test_seed_mode_is_not_coerced_or_inferred(tmp_path, mode):
    module = mode_api()
    raw = configured(tmp_path).seed.model_dump(mode="json")
    raw["mode"] = mode
    with pytest.raises(ValueError):
        module.HistoricalSeed.model_validate_json(json.dumps(raw))


def test_legacy_payload_without_explicit_mode_rejects(tmp_path):
    module = mode_api()
    raw = configured(tmp_path).seed.model_dump(mode="json")
    del raw["mode"]
    with pytest.raises(ValueError):
        module.HistoricalSeed.model_validate_json(json.dumps(raw))


def test_dependency_mode_cannot_be_changed_without_new_stage_pin(tmp_path):
    mode_api()
    case = configured(tmp_path)
    set_mode(case, "validated_dependency")
    changed = case.seed.model_copy(update={"mode": "repair"})
    with runner(case) as run, pytest.raises(ValueError, match="trial_seed_pin_changed"):
        execute(case, run, seed=changed)
    assert not case.client.calls and not grant(case)["attempts"]


def test_dependency_event_cannot_be_reopened_by_pending_metadata_tamper(tmp_path):
    mode_api()
    case = configured(tmp_path)
    set_mode(case, "validated_dependency")
    with runner(case) as run:
        assert execute(case, run) is None
        with case.ledger.edit() as state:
            state["grants"][case.auth.id]["attempts"]["P1/A"]["completion_stop"] = "pending"
        with pytest.raises(ValueError, match="trial_seed_history_invalid"):
            execute(case, run, seed=None)
    assert not case.client.calls


def test_dependency_seed_cannot_head_a_physical_answer_history(tmp_path):
    module = mode_api()
    case = configured(tmp_path)
    with runner(case) as run:
        assert execute(case, run) is not None
    history = deepcopy(grant(case)["attempts"]["P1/A"])
    first = history["rounds"][0]
    first["seed"]["mode"] = "validated_dependency"
    first["seed"].update(dependency_pins(case.request, "openai_api"))
    first["seed_sha256"] = contracts.value_digest(first["seed"])
    first["completion_stop"] = "exhausted"
    assert module.check_seed_event(first).mode == "validated_dependency"
    with pytest.raises(ValueError, match="trial_completion_history_invalid"):
        answer_attempts(history)
    with pytest.raises(ValueError, match="trial_completion_history_invalid"):
        physical_attempts(history)


@pytest.mark.parametrize("concurrency", [1, 2])
def test_failed_dependency_seed_blocks_b_without_new_a_send(tmp_path, assets, monkeypatch, concurrency):
    mode_api()
    case = real_seed_case(tmp_path, assets, concurrency=concurrency)
    from tools.dev.sa_review_trial.stages import build_request
    request = build_request(case.routes["P1"], case.inputs["P1"]["A0001"], {})
    case.seed = case.seed.model_copy(update={"mode": "validated_dependency",
        **dependency_pins(request, "openai_api")})
    raw = case.auth.model_dump(mode="json")
    raw["id"] += "-dependency"
    raw["rows"][0]["stages"][0]["seed_sha256"] = contracts.value_digest(case.seed.model_dump(mode="json"))
    case.auth = contracts.TrialAuthorization.model_validate_json(json.dumps(raw))
    approve(case.ledger, case.auth)
    peer, notes = real_peer(case, monkeypatch), {}
    with real_runner(case) as run:
        asyncio.run(case.module.run_real(run, case.inputs, run_notes=notes,
            historical_seeds={"P1/A0001": case.seed}, transport_for=peer.transport_for))
    assert not peer.requests
    assert set(grant(case)["attempts"]) == {"P1/A0001"}
    assert notes == {"P1/B0001": dict(status="not_run", reason_code="trial_dependency_unavailable")}
    assert controller._charge(grant(case), "P1", "input_tokens") == 0
    report = next(row for row in case.module.real_report(case.auth, grant(case)["attempts"],
        case.inputs, notes) if row["row_id"] == "P1")
    assert report["stages"] == {"A0001": "failed", "B0001": "not_run"}
    assert report["stage_details"]["A0001"]["historical_seed_mode"] == "validated_dependency"
