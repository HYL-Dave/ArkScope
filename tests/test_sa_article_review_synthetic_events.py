"""One real projected event unit must also answer an independent market target."""

import asyncio
from copy import deepcopy
import hashlib
import json

import pytest

from src.sa.article_review_assets import ReviewAssets, resolve_review_root
from src.sa.article_review_batches import comparison_units
from src.sa.article_review_evidence import FrozenReviewInput
from src.sa.article_review_fingerprints import _project
from tools.dev.sa_review_trial import synthetic, stages
from tests.test_sa_article_review_trial_probe import sample, answer
from tests.test_sa_article_review_trial_entry import setup_trial, runner
from tests.test_sa_article_review_trial_pixel_flow import resolved_dossiers, transport
from tests.test_sa_article_review_partial_evidence import add_accounting


def prepared(tmp_path):
    route, assets, original = sample(tmp_path)
    value = synthetic.prepare_inputs(route, assets=assets, max_output_tokens=8192, event_coverage=True)
    return route, value, original


def b_answer(inputs, dossier):
    packet, dossiers = stages._comparison(inputs, {"A": dossier})
    d = dossiers[0]
    market = next(t for t in packet.scope.targets if t.level == "market")
    raw = dict(schema_version=5, input_claim_inventory=[dict(article_id=d.article_id,
        claim_ids=[c.id for c in d.claims], status="provided", source="host_input")],
        relations=[], negative_stock_decisions=[], abstentions=[dict(article_id=d.article_id,
            target=market.model_dump(mode="json"), reason_code="key_evidence_missing",
            reason="The unread chart could affect the requested classification.",
            missing_evidence="The unavailable second chart.", evidence=[])],
        event_choice=dict(event_id=packet.events[0].event_id, selected_article_id=None,
            alternatives=[dict(article_id=d.article_id, assessment="insufficient",
                reason="The unavailable chart could affect event support.", counterclaim_assessments=[],
                evidence=[c.model_dump(mode="json") for c in d.claims[0].evidence])]))
    return add_accounting(raw, dossiers, impact="unresolved")


def test_event_projection_preserves_independent_target_and_original_pixels(tmp_path):
    route, inputs, original = prepared(tmp_path)
    packet = FrozenReviewInput.model_validate_json(json.dumps(inputs["B"]["packet"]))
    units = comparison_units(packet)
    assert len(units) == 1 and units[0] == inputs["B"]["unit_id"]
    projection, articles = _project(packet, units[0])
    assert projection["kind"] == "event" and len(articles) == 1
    assert {t["level"] for t in projection["targets"]} == {"stock", "market"}
    assert inputs["B"]["event_coverage_limitation"] == "single_candidate_not_competitive_selection"
    a, images = stages._reading(inputs["A"])
    assert len(a.images) == 2 and images.images[1].failure_code == "image_unavailable"
    assert images.images[0].model_dump(mode="json") == original["A"]["images"]["images"][0]
    assert inputs["A"]["probe"] == original["A"]["probe"]
    d = synthetic.validate_result(inputs["A"], {}, answer(route, inputs["A"]))
    assert d.pixel_assessment.status == "passed"
    assert d.value["evidence_mode"] == "text_only_suggestion"
    from src.sa.article_review_dossiers import ArticleDossier
    assert ArticleDossier.model_validate_json(json.dumps(d.value)).complete_cache_key is None


@pytest.mark.parametrize("fault", [None, "target_gap", "event_gap", "whole_target", "alternative"])
def test_real_a_to_b_requires_both_kinds_of_accounting(tmp_path, fault):
    root = tmp_path / "inputs"
    root.mkdir()
    route, inputs, _ = prepared(root)
    execution = tmp_path / "trial"
    execution.mkdir()
    def configure(rows):
        rows[0]["stages"] = [s.model_dump(mode="json") for s in synthetic.stage_plans(inputs)]
        rows[0]["receipt"]["limits"]["max_pixels_per_image"] = 512 * 512
    mod, _, auth, ledger, contexts, _ = setup_trial(execution, configure)
    a_transport, a_client = transport(json.loads(answer(route, inputs["A"]).raw_json), route)
    with runner(ledger, contexts) as run:
        a = asyncio.run(run.run_stage("P1", "A", inputs=inputs["A"], build=synthetic.build_request,
                                     validate=synthetic.validate_result, transport=a_transport))
        assert a is not None and a.value["evidence_mode"] == "text_only_suggestion"
        raw = b_answer(inputs["B"], a.value)
        expected = deepcopy(raw)
        if fault in {"target_gap", "event_gap"}:
            selector = "target_key" if fault == "target_gap" else "event_id"
            expected["gap_assessments"].remove(next(g for g in expected["gap_assessments"] if g[selector]))
        elif fault == "whole_target":
            expected["abstentions"] = []
            expected["gap_assessments"] = [g for g in expected["gap_assessments"] if g["event_id"]]
        elif fault == "alternative":
            expected["event_choice"]["alternatives"] = []
            expected["gap_assessments"] = [g for g in expected["gap_assessments"] if g["target_key"]]
        def mutate_wire(wire):
            if fault == "target_gap":
                wire["target_gap_assessments"].pop(0)
            elif fault == "event_gap":
                wire["event_gap_assessments"].pop(0)
            elif fault == "whole_target":
                wire["other_abstentions"] = []
                wire["target_gap_assessments"] = []
            elif fault == "alternative":
                wire["alternatives"] = []
                wire["event_gap_assessments"] = []
        b_transport, b_client = transport(raw, route, mutate_wire=mutate_wire if fault else None)
        b = asyncio.run(run.run_stage("P1", "B", inputs=inputs["B"], build=synthetic.build_request,
                                     validate=synthetic.validate_result, transport=b_transport))
        assert (b is not None) == (fault is None)
        with pytest.raises(ValueError, match="trial_attempt_consumed"):
            asyncio.run(run.run_stage("P1", "B", inputs=inputs["B"], build=synthetic.build_request,
                                     validate=synthetic.validate_result, transport=b_transport))
    assert len(a_client.calls) == len(b_client.calls) == 1
    assert len(a_client.options) == len(b_client.options) == a_client.closed == b_client.closed == 1
    path, options = b_client.calls[0]
    assert path == "/responses"
    content = options["body"]["input"][0]["content"]
    payload = json.loads(content[0]["text"])
    assert {t["level"] for t in payload["context"]["targets"]} == {"stock", "market"}
    assert resolved_dossiers(payload, [a.value]) == [{k: v for k, v in a.value.items() if k != "provenance"}]
    images = [c["image_url"] for c in content if c["type"] == "input_image"]
    assert len(images) == 1
    assert images == [c["image_url"] for c in a_client.calls[0][1]["body"]["input"][0]["content"]
                      if c["type"] == "input_image"]
    reloaded = type(ledger).open(ledger.root)
    attempts = reloaded.read()["grants"][auth.id]["attempts"]
    report = next(r for r in mod.matrix_report(auth, attempts)
                  if r["row_id"] == "P1")
    assert report["b_result"]["status"] == ("validated" if fault is None else "failed")
    assert attempts["P1/A"]["status"] == "validated"
    assert attempts["P1/B"]["result"] is not None
    retained = json.loads(attempts["P1/B"]["result"]["raw_json"])
    assert retained == expected
    assert report["b_gap_accounting"] == attempts["P1/B"]["gap_accounting"] == {
        "status": "validated" if fault is None else "invalid",
        "indexed_gaps": len(payload["dossier_gaps"]),
        "assessable_gaps": sum(g["assessment_required"] for g in payload["dossier_gaps"]),
        "assessments_received": len(expected["gap_assessments"])}
    if fault is not None:
        from tests.test_sa_article_review_trial_pixel_flow import outcome_core
        assert outcome_core(report["b_result"]) == {"status": "failed", "reason_code": "trial_result_invalid",
            "failure": {"kind": "response_validation"}}
        assert attempts["P1/B"]["evidence"] is None
        if fault == "whole_target":
            issues = attempts["P1/B"]["diagnostics"]["issues"]
            assert any(issue["reason_code"] == "trial_target_and_event_required" for issue in issues)
        from src.sa.article_review_transport import ModelResult
        saved = ModelResult.model_validate_json(json.dumps(attempts["P1/B"]["result"]))
        with pytest.raises(ValueError):
            synthetic.validate_result(inputs["B"], {"A": a.value}, saved)
        with pytest.raises(ValueError, match="trial_evidence_not_ready"):
            mod.private_capability_receipt(reloaded, auth.id, "P1")


def test_original_probe_templates_do_not_change_after_event_opt_in(tmp_path):
    from tools.dev.sa_review_trial import probe
    route, assets, _ = sample(tmp_path)
    before = probe.prepare_templates(assets=assets)
    synthetic.prepare_inputs(route, assets=assets, max_output_tokens=8192, event_coverage=True)
    assert probe.prepare_templates(assets=assets) == before


def test_empty_host_target_set_is_not_a_model_answer_failure(tmp_path):
    from tools.dev.sa_review_trial.synthetic_events import require_both_outcomes, SyntheticOutcomeError
    _, inputs, _ = prepared(tmp_path)
    invalid = deepcopy(inputs["B"])
    invalid["packet"]["scope"]["targets"] = []
    decision = dict(relations=[], abstentions=[], missing_targets=[], event_choice=None)
    with pytest.raises(ValueError, match="^trial_event_fixture_shape$") as caught:
        require_both_outcomes(invalid, decision)
    assert type(caught.value) is not SyntheticOutcomeError
