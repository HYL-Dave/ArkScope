"""Explicit native subsets retain full source maps and never expand authority."""

import asyncio
from copy import deepcopy
import json
import socket
import sqlite3

import pytest

from src.sa import article_review_route as routing
from src.sa.article_review_assets import ReviewAssets
from tools.dev.sa_review_trial import contracts, controller, real
from tests.test_sa_article_review_dossiers import assets
from tests.test_sa_article_review_route import CHANNELS, private_config
from tests.test_sa_article_review_trial_real import (
    MODEL_MARKER, SOURCE_MARKER, SDKPeer, attempts, configured, prepared_input,
)
from tests.test_sa_article_review_trial_real_source_plans import native_route


def selected_api():
    assert callable(getattr(real, "select_stage_plans", None)), "missing native explicit stage selector"
    return real


def bound_inputs(tmp_path, assets, *, layout="independent"):
    return real.prepare_inputs(native_route(tmp_path, CHANNELS[0]),
        prepared=prepared_input(assets, layout=layout, partial=True), max_output_tokens=8192)


def approve_subset(case, stage_ids):
    raw = case.auth.model_dump(mode="json")
    raw["id"] += "-selected"
    available = {stage["id"]: stage for stage in raw["rows"][0]["stages"]}
    raw["rows"][0]["stages"] = [available[sid] for sid in stage_ids]
    case.auth = contracts.TrialAuthorization.model_validate_json(json.dumps(raw))
    controller.issue(case.ledger, authorization=case.auth, now=2.0,
        approval=contracts.TrialApproval(authorization_sha256=contracts.value_digest(
            case.auth.model_dump(mode="json")), approval_reference=case.auth.approval_reference, phase="real"))
    case.runner = controller.TrialRunner(case.ledger, case.auth.id,
        credential_store=case.ctx["credential_store"], token_store=case.ctx["token_store"], clock=lambda: 3.0)
    return {"P1": stage_ids}


def selected_case(tmp_path, assets, *, concurrency=1):
    case = configured(tmp_path, prepared_input(assets, layout="independent", partial=True),
        max_concurrency=concurrency)
    return case, approve_subset(case, ("A0002", "B0002"))


@pytest.mark.parametrize("stage_ids", [
    ("A0002",), ("A0002", "B0002"), ["A0002", "B0002"],
    ("A0001", "A0002", "B0002"), ("A0001", "A0002", "B0001", "B0002"),
])
def test_selector_preserves_full_inputs_original_ids_and_exact_native_plans(tmp_path, assets, stage_ids):
    module = selected_api()
    inputs = bound_inputs(tmp_path, assets)
    before = deepcopy(inputs)
    plans = module.select_stage_plans(inputs, stage_ids=stage_ids)
    assert type(plans) is tuple
    assert tuple(plan.id for plan in plans) == tuple(stage_ids)
    assert plans == tuple(plan for plan in module.stage_plans(inputs) if plan.id in stage_ids)
    assert inputs == before and len(inputs) == 4


@pytest.mark.parametrize("stage_ids", [None, (), [], "A0001", {"A0001"}, {"A0001": True},
    (True,), ("A9999",), ("A0001", "A0001"), ("A0002", "A0001"),
    ("B0002", "A0002"), ("B0002",), ("A0001", "B0002")])
def test_selector_rejects_unknown_duplicate_unordered_or_open_dependency_sets(tmp_path, assets, stage_ids):
    module = selected_api()
    with pytest.raises(ValueError, match="trial_real_selection_invalid"):
        module.select_stage_plans(bound_inputs(tmp_path, assets), stage_ids=stage_ids)


def test_selector_does_not_expand_shared_case_dependencies(tmp_path, assets):
    module = selected_api()
    inputs = bound_inputs(tmp_path, assets, layout="shared")
    with pytest.raises(ValueError, match="trial_real_selection_invalid"):
        module.select_stage_plans(inputs, stage_ids=("A0001", "B0001"))
    plans = module.select_stage_plans(inputs, stage_ids=("A0001", "A0002", "B0001"))
    assert plans[-1].dependencies == ("A0001", "A0002")
    assert len(inputs["B0001"]["packet"]["articles"]) == 2


@pytest.mark.parametrize("fault", ["unknown", "source", "missing", "cap", "generation"])
def test_selector_validates_unselected_inputs_before_selecting(tmp_path, assets, fault):
    module = selected_api()
    inputs = bound_inputs(tmp_path, assets)
    if fault == "unknown":
        inputs["B0001"]["ignored"] = True
    elif fault == "source":
        inputs["A0001"]["article"]["title"] = "mismatched unselected source"
    elif fault == "missing":
        del inputs["B0001"]
    elif fault == "cap":
        inputs["A0001"]["generation"]["parameters"]["max_output_tokens"] = 0
    else:
        del inputs["A0001"]["generation"]
    with pytest.raises(ValueError, match="trial_real_plan_invalid"):
        module.select_stage_plans(inputs, stage_ids=("A0002", "B0002"))


def test_selector_is_pure_after_normal_native_binding(tmp_path, assets, monkeypatch):
    module = selected_api()
    inputs = bound_inputs(tmp_path, assets)

    def forbidden(*args, **kwargs):
        pytest.fail("selector crossed authority or asset I/O boundary")

    for owner, name in ((module, "review_generation"), (routing, "resolve_review_route"),
                        (routing, "bind_review_credential"), (controller, "resolve_pair"),
                        (controller, "issue"), (ReviewAssets, "read_blob"), (ReviewAssets, "assert_usable"),
                        (sqlite3, "connect"), (socket, "create_connection")):
        monkeypatch.setattr(owner, name, forbidden)
    assert [plan.id for plan in module.select_stage_plans(inputs, stage_ids=("A0002",))] == ["A0002"]


@pytest.mark.parametrize("concurrency", [1, 2])
def test_selected_dispatch_and_report_use_only_authorized_original_stages(tmp_path, assets, concurrency):
    module = selected_api()
    case, selection = selected_case(tmp_path, assets, concurrency=concurrency)
    before = deepcopy(case.inputs)
    peer = SDKPeer(case.inputs)
    hooks = []
    with case.runner:
        asyncio.run(module.run_real(case.runner, case.inputs, run_notes=case.notes,
            selected_stage_ids_by_row=selection, before_stage=lambda *args: hooks.append(args),
            transport_for=peer.transport_for))
    assert [key for key, _ in peer.requests] == ["P1/A0002", "P1/B0002"]
    assert hooks == [("P1", "A0002"), ("P1", "B0002")]
    saved = attempts(case)
    assert set(saved) == {"P1/A0002", "P1/B0002"}
    assert all(attempt["status"] == "validated" for attempt in saved.values())
    assert not case.notes and case.inputs == before
    assert len(case.inputs["P1"]) == 4
    report = module.real_report(case.auth, saved, case.inputs, case.notes,
        selected_stage_ids_by_row=selection)
    assert len(report) == 12
    row = next(row for row in report if row["row_id"] == "P1")
    assert row["approved"] and row["status"] == "validated"
    assert tuple(row["stages"]) == ("A0002", "B0002")
    assert row["stage_details"]["A0002"]["article_id"] == "a2"
    assert row["stage_details"]["B0002"]["article_ids"] == ["a2"]
    assert row["usage"]["charged"]["input_tokens"] == 246
    assert all(marker not in json.dumps(report) for marker in
        (SOURCE_MARKER, MODEL_MARKER, "credential_reference", "raw_json"))
    assert not case.ledger.read()["grants"]["fabricated-real-grant"]["attempts"]


@pytest.mark.parametrize("selection", [{}, {"P2": ("A0002", "B0002")},
    {"P1": ("A0002", "B0002"), "P2": ()}, {"P1": ("A0002",)},
    {"P1": ("A0001", "A0002", "B0002")}, {"P1": ("B0002", "A0002")},
    {"P1": ("A0002", "B0002", "B0002")}, {"P1": ("B0002",)}, [], "P1"])
def test_selection_metadata_cannot_change_authorized_scope_before_hooks(tmp_path, assets, selection):
    module = selected_api()
    case, _ = selected_case(tmp_path, assets)
    hooks, factories = [], []
    with case.runner, pytest.raises(ValueError):
        asyncio.run(module.run_real(case.runner, case.inputs, run_notes={},
            selected_stage_ids_by_row=selection, before_stage=lambda *args: hooks.append(args),
            transport_for=lambda *args: factories.append(args)))
    assert not hooks and not factories and not attempts(case)
    with pytest.raises(ValueError):
        module.real_report(case.auth, {}, case.inputs, {}, selected_stage_ids_by_row=selection)


def test_no_selection_metadata_keeps_full_plan_requirement(tmp_path, assets):
    module = selected_api()
    case, _ = selected_case(tmp_path, assets)
    with case.runner, pytest.raises(ValueError, match="trial_real_plan_invalid"):
        asyncio.run(module.run_real(case.runner, case.inputs, run_notes={}))
    assert not attempts(case)
    with pytest.raises(ValueError, match="trial_real_plan_invalid"):
        module.real_report(case.auth, {}, case.inputs, {})


def test_unselected_source_is_validated_by_scheduler_and_report(tmp_path, assets):
    module = selected_api()
    case, selection = selected_case(tmp_path, assets)
    case.inputs["P1"]["B0001"]["extra"] = "not an ignored stage"
    factories = []
    with case.runner, pytest.raises(ValueError, match="trial_real_plan_invalid"):
        asyncio.run(module.run_real(case.runner, case.inputs, run_notes={},
            selected_stage_ids_by_row=selection, transport_for=lambda *args: factories.append(args)))
    assert not factories and not attempts(case)
    with pytest.raises(ValueError, match="trial_real_plan_invalid"):
        module.real_report(case.auth, {}, case.inputs, {}, selected_stage_ids_by_row=selection)


@pytest.mark.parametrize("field,value", [
    ("input_sha256", "f" * 64), ("builder_sha256", "f" * 64), ("validator_sha256", "f" * 64),
    ("max_output_tokens", 8193), ("dependencies", ("A0001",)), ("stage", "dossier"),
    ("id", "B0001"), ("input_mode", "synthetic_pixels"),
    ("probe", dict(rubric_version=5, image_sha256="f" * 64, pixel_sha256="f" * 64, rubric_sha256="f" * 64)),
    ("fixed_dossier", dict(artifact_sha256="f" * 64, input_sha256="f" * 64,
                          builder_sha256="f" * 64, validator_sha256="f" * 64)),
])
def test_selected_binding_compares_every_plan_field_except_seed(tmp_path, assets, field, value):
    module = selected_api()
    case, selection = selected_case(tmp_path, assets)
    row = case.auth.rows[0]
    changed = row.stages[-1].model_copy(update={field: value})
    auth = case.auth.model_copy(update={"rows": (row.model_copy(update={
        "stages": (*row.stages[:-1], changed)}),)})
    with pytest.raises(ValueError):
        module._bound_inputs(auth, case.inputs, selected_stage_ids_by_row=selection)


def test_report_rejects_attempts_and_notes_for_unselected_stages(tmp_path, assets):
    module = selected_api()
    case, selection = selected_case(tmp_path, assets)
    for saved, notes in (({"P1/A0001": {}}, {}), ({}, {"P1/A0001": {}})):
        with pytest.raises(ValueError, match="trial_real_report_invalid"):
            module.real_report(case.auth, saved, case.inputs, notes, selected_stage_ids_by_row=selection)


@pytest.mark.parametrize("concurrency", [1, 2])
def test_selected_historical_seed_budget_resume_never_dispatches_unselected_b(tmp_path, assets, monkeypatch, concurrency):
    module = selected_api()
    from tests.test_sa_article_review_completion_seeds import grant, real_peer, real_runner, real_seed_case

    case = real_seed_case(tmp_path, assets, limit=1, concurrency=concurrency)
    selection = approve_subset(case, ("A0001",))
    peer = real_peer(case, monkeypatch)
    with real_runner(case) as runner, pytest.raises(ValueError, match="trial_budget_paused"):
        asyncio.run(module.run_real(runner, case.inputs, run_notes={},
            selected_stage_ids_by_row=selection, historical_seeds={"P1/A0001": case.seed},
            transport_for=peer.transport_for))
    assert not peer.requests
    assert grant(case)["attempts"]["P1/A0001"]["kind"] == "historical_seed"
    assert controller._charge(grant(case), "P1", "input_tokens") == 0
    addition = dict(row_id="P1", request_id="selected-topup", approval_reference="selected-budget",
        input_tokens=100_000_000, output_tokens=0)
    controller.top_up(case.ledger, case.auth.id, **addition, approval=contracts.TrialApproval(
        authorization_sha256=contracts.value_digest([grant(case)["sha256"], addition]),
        approval_reference=addition["approval_reference"], phase="real"))
    with real_runner(case) as runner:
        asyncio.run(module.run_real(runner, case.inputs, run_notes={}, selected_stage_ids_by_row=selection,
            transport_for=peer.transport_for))
    assert [key for key, _ in peer.requests] == ["P1/A0001"]
    assert set(grant(case)["attempts"]) == {"P1/A0001"} and len(case.inputs["P1"]) == 2
    assert controller._charge(grant(case), "P1", "input_tokens") == 123
    report = module.real_report(case.auth, grant(case)["attempts"], case.inputs, {},
        selected_stage_ids_by_row=selection)
    row = next(row for row in report if row["row_id"] == "P1")
    assert tuple(row["stages"]) == ("A0001",)
    assert row["stage_details"]["A0001"]["historical_seed_count"] == 1
    assert row["stage_details"]["A0001"]["physical_calls"] == 1
