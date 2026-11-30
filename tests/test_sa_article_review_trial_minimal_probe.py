"""Independent one-shot probes use disposable evidence, never live authority."""

from copy import deepcopy
import importlib
import json

import pytest

from src.sa.article_review_assets import ReviewAssets, resolve_review_root
from src.sa.article_review_dossiers import validate_dossier
from tests.test_sa_article_review_trial_probe import answer, sample
from tools.dev.sa_review_trial import contracts as c, draft, stages, synthetic


def probe():
    name = "tools.dev.sa_review_trial.probe"
    assert importlib.util.find_spec(name), "missing independent minimal probe entry"
    return importlib.import_module(name)


def prepared(tmp_path):
    route, assets, original = sample(tmp_path)
    return route, probe().prepare_inputs(route, assets=assets, max_output_tokens=8192), original


def test_probe_templates_do_not_disclose_fixed_b_dossier_to_a(tmp_path):
    route, inputs, original = prepared(tmp_path)
    assert inputs["A"]["article"] == original["A"]["article"]
    assert inputs["A"]["images"] == original["A"]["images"]
    assert "fixed_dossier" not in inputs["A"]
    assert "Tavren" not in json.dumps(inputs["A"])
    assert probe().build_request(route, inputs["A"], {}) == synthetic.build_request(route, original["A"], {})
    assert inputs["B"]["input_mode"] == "fixed_synthetic_dossier"
    assert inputs["A"]["input_mode"] == "synthetic_pixels"


def test_fixed_a_revalidates_original_schema_and_source_rules(tmp_path):
    route, inputs, _ = prepared(tmp_path)
    fixed = inputs["B"]["fixed_dossier"]
    article, images = stages._reading(fixed["inputs"])
    actual = validate_dossier(fixed["raw"], article=article, images=images,
                              generation=fixed["inputs"]["generation"])
    assert actual.model_dump(mode="json") == fixed["value"]
    assert actual.provenance.generation["auth_mode"] == "none"
    assert actual.provenance.generation["provider"] == "fixture"
    assert actual.provenance.generation["credential_reference"] is None
    request = probe().build_request(route, inputs["B"], {})
    assert "Tavren shipped 82,731 units." in request["content"][0]["text"]
    assert request["generation"] == inputs["B"]["generation"]
    assert any(b["type"] == "image" for b in request["content"])


def test_b_is_independent_and_uses_production_comparison_validator(tmp_path):
    from tests.test_sa_article_review_trial_pixel_flow import comparison_raw
    route, inputs, _ = prepared(tmp_path)
    fixed = inputs["B"]["fixed_dossier"]["value"]
    raw = comparison_raw(inputs["B"], fixed)
    response = answer(route, inputs["A"]).model_copy(update={"raw_json": json.dumps(raw)})
    evidence = probe().validate_result(inputs["B"], {}, response)
    expected = stages.validate_result(inputs["B"], {"A": fixed}, response)
    assert evidence == expected and evidence.pixel_probe_sha256 is None
    raw["input_claim_inventory"] = []
    with pytest.raises(ValueError):
        probe().validate_result(inputs["B"], {}, response.model_copy(update={"raw_json": json.dumps(raw)}))
    for function in (probe().build_request, probe().validate_result):
        with pytest.raises(ValueError, match="trial_probe_dependencies_invalid"):
            if function is probe().build_request:
                function(route, inputs["B"], {"A": fixed})
            else:
                function(inputs["B"], {"A": fixed}, response)


def test_probe_plans_freeze_artifact_input_build_validator_and_no_dependencies(tmp_path):
    _, inputs, _ = prepared(tmp_path)
    plans = probe().stage_plans(inputs)
    assert [(p.id, p.stage, p.dependencies) for p in plans] == [("A", "dossier", ()), ("B", "comparison", ())]
    for plan in plans:
        assert plan.input_sha256 == c.value_digest(inputs[plan.id])
        assert plan.builder_sha256 == c.callable_digest(probe().build_request)
        assert plan.validator_sha256 == c.callable_digest(probe().validate_result)
        probe().check_stage(plan, inputs=inputs[plan.id], build=probe().build_request, validate=probe().validate_result)
    fixed = inputs["B"]["fixed_dossier"]
    pins = plans[1].fixed_dossier
    assert pins.artifact_sha256 == c.value_digest(fixed["value"])
    assert pins.input_sha256 == c.value_digest(fixed["inputs"])
    assert pins.builder_sha256 == c.callable_digest(probe().build_fixed_dossier)
    assert pins.validator_sha256 == c.callable_digest(validate_dossier)


@pytest.mark.parametrize("fault", ["raw", "value", "source", "pins", "mode", "callable"])
def test_fixed_probe_rejects_tampering_before_dispatch(tmp_path, fault):
    route, inputs, _ = prepared(tmp_path)
    plan = probe().stage_plans(inputs)[1]
    value = deepcopy(inputs["B"])
    build = probe().build_request
    if fault == "raw":
        value["fixed_dossier"]["raw"]["claims"][0]["evidence"][0]["blob_sha256"] = "0" * 64
    elif fault == "value":
        value["fixed_dossier"]["value"]["claims"][0]["text"] = "Changed fixture"
    elif fault == "source":
        value["fixed_dossier"]["inputs"]["article"]["body"] = "Changed source"
    elif fault == "pins":
        value["fixed_dossier_pins"]["artifact_sha256"] = "0" * 64
    elif fault == "mode":
        value["input_mode"] = "live"
    else:
        build = synthetic.build_request
    with pytest.raises(ValueError, match="trial_probe_changed|trial_input_changed"):
        probe().check_stage(plan, inputs=value, build=build, validate=probe().validate_result)
    if fault != "callable":
        with pytest.raises(ValueError):
            probe().build_request(route, value, {})


def probe_authorization(tmp_path):
    from tests.test_sa_article_review_trial_entry import setup_trial
    (tmp_path / "source").mkdir()
    _, _, existing, _, _, _ = setup_trial(tmp_path / "source")
    assets = ReviewAssets(resolve_review_root(profile_id="synthetic", override=tmp_path / "assets"), "synthetic")
    templates = probe().prepare_templates(assets=assets)
    raw = existing.model_dump(mode="json")
    raw.update(phase="probe", rows=[r for r in raw["rows"] if
        (r["receipt"]["pairing"]["model"], r["receipt"]["pairing"]["effort"],
         r["receipt"]["pairing"]["adapter"]) in c.PROBE_MATRIX])
    for row in raw["rows"]:
        inputs = deepcopy(templates)
        for value in inputs.values():
            value["generation"] = deepcopy(templates["B"]["fixed_dossier"]["inputs"]["generation"])
        row["stages"] = [p.model_dump(mode="json") for p in probe().stage_plans(inputs)]
    return raw


def test_probe_phase_is_exact_four_set_and_not_live_capability_evidence(tmp_path):
    from tools.dev.sa_review_trial.controller import private_capability_receipt
    raw = probe_authorization(tmp_path)
    auth = c.restore_authorization(raw)
    assert len(auth.rows) == 4 and sum(len(r.stages) for r in auth.rows) == 8
    assert len(c.MATRIX) == 12 and len(c.LEGACY_MATRIX) == 8
    class Ledger:
        def read(self):
            return {"grants": {auth.id: {"authorization": raw, "status": "closed"}}}
    with pytest.raises(ValueError, match="trial_evidence_not_ready"):
        private_capability_receipt(Ledger(), auth.id, auth.rows[0].id)


@pytest.mark.parametrize("fault", ["subset", "extra", "dependency", "mode", "pins", "approval", "synthetic", "real"])
def test_probe_scope_rejects_weak_or_relabelled_authorizations(tmp_path, fault):
    raw = probe_authorization(tmp_path)
    if fault == "subset":
        raw["rows"].pop()
    elif fault == "extra":
        raw["rows"][0]["receipt"]["pairing"]["model"] = "gpt-6.1-sol"
    elif fault == "dependency":
        raw["rows"][0]["stages"][1]["dependencies"] = ["A"]
    elif fault == "mode":
        raw["rows"][0]["stages"][1]["input_mode"] = "live"
    elif fault == "pins":
        raw["rows"][0]["stages"][1]["fixed_dossier"] = None
    elif fault == "approval":
        raw["row_approval_references"] = {r["id"]: "wrong-scope" for r in raw["rows"]}
    else:
        raw["phase"] = fault
        if fault == "real":
            raw["row_approval_references"] = {r["id"]: "wrong-scope" for r in raw["rows"]}
    with pytest.raises(ValueError):
        c.restore_authorization(raw)


def test_unsigned_probe_draft_pins_fixture_modes_and_leaves_auth_bound_hashes_pending(tmp_path, monkeypatch):
    from tools.dev.sa_review_trial import controller
    def forbidden(*args, **kwargs):
        pytest.fail("unsigned preparation accessed accounts or authority")
    monkeypatch.setattr(controller, "issue", forbidden)
    monkeypatch.setattr(controller, "resolve_pair", forbidden)
    accounts = {a: {"id": i, "alias": "private"} for i, a in enumerate(
        ("openai_api", "chatgpt", "anthropic_api", "claude"), 101)}
    value = draft.make_draft(accounts=accounts, assets_root=tmp_path / "assets", phase="probe",
        created_at="2026-10-26T00:00:00+00:00", expires_at="2026-10-27T00:00:00+00:00")
    assert value["phase"] == "probe" and value["issuable"] is False
    assert len(value["rows"]) == 4 and value["live_capability_eligible"] is False
    assert "fixed" in draft.summary(value).lower()
    for row in value["rows"]:
        assert row["input_modes"] == {"A": "synthetic_pixels", "B": "fixed_synthetic_dossier"}
        assert row["dependencies"] == {"A": [], "B": []}
        assert row["fixed_dossier_pins"] == value["input_templates"]["B"]["fixed_dossier_pins"]
        for name in ("input_sha256", "generation_sha256", "request_sha256"):
            assert row[name] == {"A": None, "B": None}
        for dim in ("input_tokens", "output_tokens"):
            assert row["budget"][dim] == 2 * row["budget"]["estimated_" + dim] + row["budget"]["reservation"][dim]
    assert not any("actual validated Stage A" in b for b in value["blockers"])


def test_unsigned_draft_rejects_unknown_phase_without_artifacts(tmp_path):
    with pytest.raises(ValueError, match="trial_draft_phase_invalid"):
        draft.make_draft(accounts={}, assets_root=tmp_path / "assets", phase="real",
            created_at="2026-10-26T00:00:00+00:00", expires_at="2026-10-27T00:00:00+00:00")
    assert not (tmp_path / "assets").exists()


def test_unsigned_draft_does_not_infer_claude_live_schema_support_from_sdk_metadata(tmp_path):
    accounts = {a: {"id": i, "alias": "fixture"} for i, a in enumerate(
        ("openai_api", "chatgpt", "anthropic_api", "claude"), 101)}
    value = draft.make_draft(accounts=accounts, assets_root=tmp_path / "assets", phase="probe",
        created_at="2026-10-26T00:00:00+00:00", expires_at="2026-10-27T00:00:00+00:00")
    assert len(value["rows"]) == 4
    for row in value["rows"]:
        assert row["wire_schema_evidence"]["live_support"] == "unverified_no_live_probe"
        assert row["wire_schema_evidence"]["cli_internal_mapping"] == (
            "unverified" if row["pairing"]["adapter"] == "claude" else "not_applicable")
    assert any("Claude CLI-internal schema mapping remains unverified" in b for b in value["blockers"])
