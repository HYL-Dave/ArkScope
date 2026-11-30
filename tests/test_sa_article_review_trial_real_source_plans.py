"""Credential-independent source planning keeps native bound planning unchanged."""

from copy import deepcopy
import socket
import sqlite3

import pytest

from src.sa import article_review_route as routing
from src.sa.article_review_assets import ReviewAssets
from src.sa.article_review_batches import comparison_units
from tools.dev.sa_review_trial import contracts, controller, real, stages
from tests.test_sa_article_review_dossiers import assets
from tests.test_sa_article_review_route import CHANNELS, context, private_config
from tests.test_sa_article_review_trial_real import prepared_input


def source_api():
    assert callable(getattr(real, "prepare_source_inputs", None)), "missing pure source input assembly"
    assert callable(getattr(real, "stage_source_plans", None)), "missing pure source stage plans"
    return real


def native_route(tmp_path, channel):
    ctx = context(tmp_path, channel)
    receipt = ctx["admission_records"][0]
    if channel[0] == "openai":
        receipt["pairing"].update(model="gpt-6-luna", effort="medium")
        ctx["route_store"].set(routing.TASK, "openai", "gpt-6-luna", "medium")
    if channel[2] == "claude":
        receipt["limits"]["max_budget_usd"] = 1.25
    return routing.resolve_review_route(**ctx)


def legacy_bound_recipe(route, prepared, cap):
    """Independent pre-extraction recipe, including real native generation checks."""
    generations = {stage: routing.review_generation(route, stage=stage, max_output_tokens=cap,
        max_budget_usd=route.receipt.limits.max_budget_usd) for stage in ("dossier", "comparison")}
    articles = {article.article_id: article for case in prepared.cases for article in case.packet.articles}
    images = {image.article_id: image for image in prepared.images}
    common = dict(assets_root=prepared.assets_root, profile_id=prepared.profile_id)
    expected = {}
    for index, article_id in enumerate(sorted(articles), 1):
        expected[f"A{index:04}"] = dict(**common, stage="dossier",
            article=articles[article_id].model_dump(mode="json"),
            images=images[article_id].model_dump(mode="json"), generation=deepcopy(generations["dossier"]))
    units = [(case, uid) for case in sorted(prepared.cases, key=lambda item: item.id)
             for uid in comparison_units(case.packet)]
    for index, (case, uid) in enumerate(units, 1):
        expected[f"B{index:04}"] = dict(**common, stage="comparison", case_id=case.id,
            packet=case.packet.model_dump(mode="json"), unit_id=uid,
            generation=deepcopy(generations["comparison"]))
    return expected


@pytest.mark.parametrize("channel", CHANNELS, ids=[channel[2] for channel in CHANNELS])
@pytest.mark.parametrize("layout", ["shared", "stock", "independent"])
def test_pure_sources_and_bound_plans_match_original_native_recipe(tmp_path, assets, channel, layout):
    module = source_api()
    prepared = prepared_input(assets, layout=layout, partial=True)
    route = native_route(tmp_path, channel)
    expected = legacy_bound_recipe(route, prepared, 8192)
    bound = module.prepare_inputs(route, prepared=prepared, max_output_tokens=8192)
    assert bound == expected
    source = module.prepare_source_inputs(prepared=prepared)
    assert source == {sid: {key: value for key, value in item.items() if key != "generation"}
                      for sid, item in expected.items()}
    b_dependencies = {
        "shared": [("A0001", "A0002"), ("A0002",)],
        "stock": [("A0001",), ("A0002",), ("A0001",), ("A0002",)],
        "independent": [("A0001",), ("A0002",)],
    }[layout]
    identities = [("A0001", "dossier", ()), ("A0002", "dossier", ())]
    identities += [(f"B{index:04}", "comparison", deps) for index, deps in enumerate(b_dependencies, 1)]
    expected_plans = tuple(contracts.StagePlan(id=sid, stage=stage, dependencies=deps,
        input_sha256=contracts.value_digest(expected[sid]),
        builder_sha256=contracts.callable_digest(stages.build_request),
        validator_sha256=contracts.callable_digest(stages.validate_result), max_output_tokens=8192)
        for sid, stage, deps in identities)
    assert module.stage_plans(bound) == expected_plans
    source_plans = module.stage_source_plans(source, max_output_tokens=8192)
    assert type(source_plans) is tuple
    assert len(source_plans) == len(expected_plans)
    for source_plan, plan in zip(source_plans, expected_plans):
        contract = plan.model_dump(mode="json", exclude={"input_sha256"})
        assert type(source_plan) is contracts.StagePlan
        assert source_plan.input_sha256 == contracts.value_digest(source[plan.id])
        assert source_plan.input_sha256 != plan.input_sha256
        assert source_plan.model_dump(mode="json", exclude={"input_sha256"}) == contract
        assert set(contract) == set(contracts.StagePlan.model_fields) - {"input_sha256"}
        assert contract["input_mode"] == "live"
        assert contract["probe"] is contract["fixed_dossier"] is contract["seed_sha256"] is None


def test_pure_planning_never_binds_generation_or_opens_assets_or_authority(assets, monkeypatch):
    module = source_api()
    prepared = prepared_input(assets, partial=True)
    before = prepared.model_dump_json()

    def forbidden(*args, **kwargs):
        pytest.fail("source planning crossed the generation/asset/authority boundary")

    for owner, name in ((module, "review_generation"),
                        (routing, "resolve_review_route"), (routing, "bind_review_credential"),
                        (controller, "resolve_pair"), (controller, "issue"),
                        (ReviewAssets, "read_blob"), (ReviewAssets, "put_blob"),
                        (ReviewAssets, "assert_usable"), (sqlite3, "connect"), (socket, "create_connection")):
        monkeypatch.setattr(owner, name, forbidden)
    source = module.prepare_source_inputs(prepared=prepared)
    plans = module.stage_source_plans(source, max_output_tokens=8192)
    assert [item.id for item in plans] == ["A0001", "A0002", "B0001", "B0002"]
    assert all("generation" not in value for value in source.values())
    assert prepared.model_dump_json() == before


def test_source_assembly_is_deterministic_and_does_not_alias_prepared_data(assets):
    module = source_api()
    prepared = prepared_input(assets)
    before = prepared.model_dump_json()
    source = module.prepare_source_inputs(prepared=prepared)
    reordered = prepared.model_copy(update={"cases": prepared.cases[::-1], "images": prepared.images[::-1]})
    assert module.prepare_source_inputs(prepared=reordered) == source
    source["A0001"]["article"]["title"] = "edited returned map"
    assert prepared.model_dump_json() == before
    assert source["B0001"]["packet"]["articles"][0]["title"] != "edited returned map"


@pytest.mark.parametrize("value", [None, {}, (), "prepared"])
def test_source_assembly_requires_typed_prepared_input(value):
    module = source_api()
    with pytest.raises(ValueError, match="trial_real_prepared_input_required"):
        module.prepare_source_inputs(prepared=value)


def test_source_assembly_revalidates_model_copy_inputs(assets):
    module = source_api()
    prepared = prepared_input(assets).model_copy(update={"images": ()})
    with pytest.raises(ValueError):
        module.prepare_source_inputs(prepared=prepared)


@pytest.mark.parametrize("count", [100, 101])
def test_source_assembly_preserves_native_two_hundred_stage_cap(assets, count):
    module = source_api()
    prepared = prepared_input(assets, layout="independent", count=count)
    if count == 100:
        source = module.prepare_source_inputs(prepared=prepared)
        assert len(source) == len(module.stage_source_plans(source, max_output_tokens=8192)) == 200
    else:
        with pytest.raises(ValueError, match="trial_stage_plan_invalid"):
            module.prepare_source_inputs(prepared=prepared)


@pytest.mark.parametrize("fault", ["generation", "unknown", "dependencies", "probe", "input_mode", "seed_sha256",
    "missing_a", "missing_b", "duplicate_article", "source_mismatch", "wrong_unit", "wrong_case",
    "reordered_a", "reordered_b", "different_root", "unknown_stage", "missing_profile", "bad_images",
    "nonstring_id", "nondict_value", "over_stage_cap"])
def test_source_plans_reject_unbound_or_noncanonical_maps(assets, fault):
    module = source_api()
    source = module.prepare_source_inputs(prepared=prepared_input(assets, layout="stock"))
    if fault in {"generation", "unknown", "dependencies", "probe", "input_mode", "seed_sha256"}:
        source["B0001"][fault] = None
    elif fault == "missing_a":
        del source["A0002"]
    elif fault == "missing_b":
        del source["B0004"]
    elif fault == "duplicate_article":
        source["A0002"] = deepcopy(source["A0001"])
    elif fault == "source_mismatch":
        source["B0001"]["packet"]["articles"][0]["title"] = "changed source"
    elif fault == "wrong_unit":
        source["B0001"]["unit_id"] = "missing-unit"
    elif fault == "wrong_case":
        source["B0001"]["case_id"] = "different-case"
    elif fault in {"reordered_a", "reordered_b"}:
        prefix = "A" if fault == "reordered_a" else "B"
        first, second = prefix + "0001", prefix + "0002"
        source[first], source[second] = source[second], source[first]
    elif fault == "different_root":
        source["B0001"]["assets_root"] += "-different"
    elif fault == "unknown_stage":
        source["B0001"]["stage"] = "unknown"
    elif fault == "missing_profile":
        del source["A0001"]["profile_id"]
    elif fault == "bad_images":
        source["A0001"]["images"]["input_sha256"] = "0" * 64
    elif fault == "nonstring_id":
        source[1] = source.pop("A0001")
    elif fault == "nondict_value":
        source["A0001"] = None
    else:
        source = {f"A{index:04}": source["A0001"] for index in range(1, 202)}
    with pytest.raises(ValueError, match="trial_real_plan_invalid"):
        module.stage_source_plans(source, max_output_tokens=8192)


@pytest.mark.parametrize("source", [None, {}, (), []])
def test_source_plans_reject_missing_or_wrong_container(source):
    with pytest.raises(ValueError, match="trial_real_plan_invalid"):
        source_api().stage_source_plans(source, max_output_tokens=8192)


@pytest.mark.parametrize("cap", [None, True, False, 0, -1, 1.5, "8192"])
def test_source_plan_output_cap_remains_a_strict_positive_integer(assets, cap):
    module = source_api()
    source = module.prepare_source_inputs(prepared=prepared_input(assets))
    with pytest.raises(ValueError, match="trial_real_plan_invalid"):
        module.stage_source_plans(source, max_output_tokens=cap)


def test_source_plan_hash_binds_nonbinding_cap_without_mutating_templates(assets):
    module = source_api()
    source = module.prepare_source_inputs(prepared=prepared_input(assets))
    before = deepcopy(source)
    lower = module.stage_source_plans(source, max_output_tokens=8192)
    higher = module.stage_source_plans(source, max_output_tokens=16384)
    for first, second in zip(lower, higher):
        assert first.input_sha256 == second.input_sha256
        assert contracts.value_digest(first.model_dump(mode="json")) != contracts.value_digest(second.model_dump(mode="json"))
        assert second.max_output_tokens == 16384
    assert source == before
    assert lower[-1].dependencies == ("A0002",)
    assert module.stage_source_plans(source, max_output_tokens=8192) == lower


def test_source_metadata_is_not_receipt_specific_output_authority(tmp_path, assets):
    module = source_api()
    prepared = prepared_input(assets)
    route = native_route(tmp_path, CHANNELS[0])
    cap = route.receipt.limits.max_output_tokens + 1
    plans = module.stage_source_plans(module.prepare_source_inputs(prepared=prepared), max_output_tokens=cap)
    assert all(item.max_output_tokens == cap for item in plans)
    with pytest.raises(ValueError, match="review_output_tokens_limit"):
        module.prepare_inputs(route, prepared=prepared, max_output_tokens=cap)
