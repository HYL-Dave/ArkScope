"""Frozen local pixel challenge; no provider, database or remote image access."""

from copy import deepcopy
import asyncio
import hashlib
import importlib
import io
import json
from pathlib import Path

from PIL import Image
import pytest

from src.sa.article_review_assets import ReviewAssets, resolve_review_root
from src.sa.article_review_transport import ModelResult
from tests.test_sa_article_review_dossiers import raw_result
from tests.test_sa_article_review_trial_entry import setup_trial, runner, validate_stage, build_stage


def probe():
    name = "tools.dev.sa_review_trial.synthetic"
    assert importlib.util.find_spec(name), "missing reviewed synthetic pixel probe"
    return importlib.import_module(name)


def sample(tmp_path):
    mod, c, auth, ledger, contexts, _ = setup_trial(tmp_path)
    route = mod.resolve_pair(auth.rows[0], credential_store=contexts["P1"]["credential_store"],
                             token_store=contexts["P1"]["token_store"])
    assets = ReviewAssets(resolve_review_root(profile_id="synthetic", override=tmp_path / "probe"), "synthetic")
    inputs = probe().prepare_inputs(route, assets=assets, max_output_tokens=8192)
    return route, assets, inputs


def answer(route, inputs):
    from tools.dev.sa_review_trial.stages import _reading
    article, images = _reading(inputs)
    request = probe().build_request(route, inputs, {})
    raw = raw_result(request, article, images)
    # Independent, hand-read facts in the committed chart. Never request prose.
    raw["named_subjects"] = [dict(id="s1", name="Tavren")]
    raw["claims"][0].update(text="Tavren shipped 82,731 units.", subject_ids=["s1"],
                             evidence=[raw["claims"][0]["evidence"][-1]])
    return ModelResult(schema_version=1, raw_json=json.dumps(raw), provenance=route.provenance,
        usage=dict(input_tokens=None, output_tokens=None, image_tokens=None, cost_usd=None),
        provider_request_id="fixture", refusal=False, status="completed")


def test_synthetic_pixels_are_not_disclosed_in_request_text(tmp_path):
    route, _, inputs = sample(tmp_path)
    request = probe().build_request(route, inputs["A"], {})
    texts = json.dumps({k: v for k, v in request.items() if k != "content"}) + "\n".join(
        b["text"] for b in request["content"] if b["type"] == "text")
    assert all(s.casefold() not in texts.casefold() for s in ("Tavren", "82731", "82,731"))
    assert all(s.casefold() not in json.dumps(inputs).casefold() for s in ("Tavren", "82731", "82,731"))
    blocks = [b for b in request["content"] if b["type"] == "image"]
    assert len(blocks) == 1 and len(blocks[0]["data"]) <= 65536
    with Image.open(io.BytesIO(blocks[0]["data"])) as image:
        assert image.size == (512, 512)
        assert len(image.getcolors(512 * 512)) > 10


def test_pixel_evidence_requires_correct_cited_facts_after_official_validation(tmp_path):
    route, _, inputs = sample(tmp_path)
    response = answer(route, inputs["A"])
    evidence = probe().validate_result(inputs["A"], {}, response)
    assert evidence.pixel_probe_sha256 == probe().fixture_pins().pixel_sha256
    assert evidence.value["claims"][0]["text"] == "Tavren shipped 82,731 units."
    raw = json.loads(response.raw_json)
    raw["claims"][0]["evidence"][0]["blob_sha256"] = "0" * 64
    with pytest.raises(ValueError):
        probe().validate_result(inputs["A"], {}, response.model_copy(update={"raw_json": json.dumps(raw)}))


@pytest.mark.parametrize("claim", ["The chart reports that Tavren shipped 82,731 units.",
    "TAVREN shipments totaled 82731 units.", "Tavren: 82,731 units shipped.",
    "The chart shows 82,731 units shipped by Tavren."])
def test_reviewed_positive_claim_grammar_is_accepted(tmp_path, claim):
    route, _, inputs = sample(tmp_path)
    response = answer(route, inputs["A"])
    raw = json.loads(response.raw_json)
    raw["claims"][0]["text"] = claim
    assert probe().validate_result(inputs["A"], {}, response.model_copy(update={"raw_json": json.dumps(raw)})).pixel_probe_sha256


@pytest.mark.parametrize("fault", ["wrong", "missing", "no_image_citation", "negated", "wrong_subject",
    "Tavren earned 82,731 dollars.", "Tavren didn't ship 82,731 units.",
    "Another company shipped 82,731 units.", "Tavren shipped -82,731 units."])
def test_wrong_pixel_answer_retains_score_but_empty_dossier_still_fails(tmp_path, fault):
    route, _, inputs = sample(tmp_path)
    response = answer(route, inputs["A"])
    raw = json.loads(response.raw_json)
    if fault == "wrong":
        raw["claims"][0]["text"] = "Tavren shipped 82,730 units."
    elif fault == "missing":
        raw["claims"] = []
    elif fault == "no_image_citation":
        from tools.dev.sa_review_trial.stages import _reading
        article, images = _reading(inputs["A"])
        other = raw_result(probe().build_request(route, inputs["A"], {}), article, images)
        raw["claims"][0]["evidence"] = [other["claims"][0]["evidence"][0]]
    elif fault == "negated":
        raw["claims"][0]["text"] = "Tavren did not ship 82,731 units."
    elif fault == "wrong_subject":
        raw["named_subjects"][0]["name"] = "Another company"
    else:
        raw["claims"][0]["text"] = fault
    if fault == "missing":
        from src.sa.article_review_dossiers import DossierError
        with pytest.raises(DossierError) as caught:
            probe().validate_result(inputs["A"], {}, response.model_copy(update={"raw_json": json.dumps(raw)}))
        assert caught.value.reason_code == "dossier_claims_empty"
        return
    evidence = probe().validate_result(inputs["A"], {}, response.model_copy(update={"raw_json": json.dumps(raw)}))
    assert evidence.pixel_probe_sha256 == probe().fixture_pins().pixel_sha256
    assert evidence.pixel_assessment.status == "failed"


def test_probe_plan_pins_assets_rubric_and_reviewed_callables(tmp_path):
    from tools.dev.sa_review_trial.contracts import callable_digest, value_digest
    route, _, inputs = sample(tmp_path)
    plans = probe().stage_plans(inputs)
    for plan in plans:
        assert plan.probe == probe().fixture_pins()
        assert plan.validator_sha256 == callable_digest(probe().validate_result)
        assert plan.builder_sha256 == callable_digest(probe().build_request)
        assert plan.input_sha256 == value_digest(inputs[plan.id])
    assert plans[1].dependencies == ("A",)
    assert hashlib.sha256(probe().IMAGE.read_bytes()).hexdigest() == plans[0].probe.image_sha256
    assert hashlib.sha256(probe().RUBRIC.read_bytes()).hexdigest() == plans[0].probe.rubric_sha256


def configured_probe(tmp_path, mutate=None):
    source = tmp_path / "source"
    source.mkdir()
    route, _, inputs = sample(source)
    execution = tmp_path / "execution"
    execution.mkdir()
    def configure(rows):
        rows[0]["stages"] = [s.model_dump(mode="json") for s in probe().stage_plans(inputs)]
        rows[0]["receipt"]["limits"]["max_pixels_per_image"] = 512 * 512
        if mutate:
            mutate(rows)
    trial = setup_trial(execution, configure)
    return route, inputs, trial


@pytest.mark.parametrize("bad_claim", [None, "Tavren earned 82,731 dollars.",
    "Tavren didn't ship 82,731 units.", "Another company shipped 82,731 units.",
    "Tavren shipped -82,731 units."])
def test_pixel_score_does_not_block_receipt_but_empty_dossier_does(tmp_path, bad_claim):
    from tests.test_sa_article_review_openai_api import FakeClient, response
    from tests.test_sa_article_review_trial_pixel_flow import comparison_raw
    from src.auth_drivers.article_review_openai_api import OpenAIReviewTransport
    route, inputs, (mod, _, auth, ledger, contexts, _) = configured_probe(tmp_path)
    raw = json.loads(answer(route, inputs["A"]).raw_json)
    if bad_claim is None:
        raw["claims"] = []
    else:
        raw["claims"][0]["text"] = bad_claim
    request = probe().build_request(route, inputs["A"], {})
    reply = response(raw, request=request)
    reply.model = route.provenance.model
    client = FakeClient(reply)
    with runner(ledger, contexts) as run:
        result = asyncio.run(run.run_stage("P1", "A", inputs=inputs["A"], build=probe().build_request,
            validate=probe().validate_result, transport=OpenAIReviewTransport(client=client)))
        if bad_claim is None:
            assert result is None
            attempts = ledger.read()["grants"][auth.id]["attempts"]
            assert attempts["P1/A"]["status"] == "failed" and "P1/B" not in attempts
            assert len(client.calls) == 1
            with pytest.raises(ValueError, match="trial_evidence_not_ready"):
                mod.private_capability_receipt(ledger, auth.id, "P1")
            return
        assert result is not None and result.pixel_probe_sha256 == probe().fixture_pins().pixel_sha256
        b_request = probe().build_request(route, inputs["B"], {"A": result.value})
        b_reply = response(comparison_raw(inputs["B"], result.value), request=b_request)
        b_reply.model = route.provenance.model
        b_client = FakeClient(b_reply)
        assert asyncio.run(run.run_stage("P1", "B", inputs=inputs["B"], build=probe().build_request,
            validate=probe().validate_result, transport=OpenAIReviewTransport(client=b_client))) is not None
    assert len(client.calls) == len(b_client.calls) == 1
    attempt = ledger.read()["grants"][auth.id]["attempts"]["P1/A"]
    assert attempt["status"] == "validated" and attempt["reason"] is None and attempt["input_tokens"] == 123
    assert attempt["evidence"]["pixel_assessment"]["status"] == "failed"
    assert mod.private_capability_receipt(ledger, auth.id, "P1").status == "live_passed"


@pytest.mark.parametrize("fault", ["plan_image", "plan_rubric", "plan_pixels", "fake_validator",
                                  "pinned_fake_validator", "pinned_fake_builder"])
def test_reviewed_probe_plan_rejects_tampering_before_transport(tmp_path, fault):
    from tests.test_sa_article_review_trial_entry import fake_openai
    from tools.dev.sa_review_trial.contracts import callable_digest
    def mutate(rows):
        if fault.startswith("plan_"):
            name = {"plan_image": "image_sha256", "plan_rubric": "rubric_sha256", "plan_pixels": "pixel_sha256"}[fault]
            rows[0]["stages"][0]["probe"][name] = "0" * 64
        elif fault == "pinned_fake_validator":
            rows[0]["stages"][0]["validator_sha256"] = callable_digest(validate_stage)
        elif fault == "pinned_fake_builder":
            rows[0]["stages"][0]["builder_sha256"] = callable_digest(build_stage)
    _, inputs, (_, _, _, ledger, contexts, _) = configured_probe(tmp_path, mutate)
    transport, client = fake_openai()
    with runner(ledger, contexts) as run:
        with pytest.raises(ValueError, match="trial_callable_changed|trial_probe_changed"):
            asyncio.run(run.run_stage("P1", "A", inputs=inputs["A"],
                build=build_stage if fault == "pinned_fake_builder" else probe().build_request,
                validate=validate_stage if "fake_validator" in fault else probe().validate_result, transport=transport))
    assert not client.calls
    assert ledger.read()["grants"]["synthetic-grant"]["attempts"] == {}


@pytest.mark.parametrize("file_name", ["IMAGE", "RUBRIC"])
def test_frozen_probe_rejects_changed_fixture_before_build(tmp_path, monkeypatch, file_name):
    route, _, inputs = sample(tmp_path)
    path = tmp_path / "changed"
    if file_name == "IMAGE":
        with Image.open(probe().IMAGE) as raster:
            raster.putpixel((0, 0), (0, 0, 0))
            raster.save(path, format="PNG")
    else:
        path.write_bytes(probe().RUBRIC.read_bytes() + b"\n")
    monkeypatch.setattr(probe(), file_name, path)
    with pytest.raises(ValueError, match="trial_probe_changed"):
        probe().build_request(route, inputs["A"], {})


def test_stage_b_uses_actual_a_and_official_comparison_validation(tmp_path):
    from src.sa.article_review_decisions import validate_comparison
    from tools.dev.sa_review_trial.stages import _comparison
    route, _, inputs = sample(tmp_path)
    evidence = probe().validate_result(inputs["A"], {}, answer(route, inputs["A"]))
    dependencies = {"A": evidence.value}
    request = probe().build_request(route, inputs["B"], dependencies)
    assert "Tavren shipped 82,731 units." in request["content"][0]["text"]
    assert sum(b["type"] == "image" for b in request["content"]) == 1
    packet, dossiers = _comparison(inputs["B"], dependencies)
    target = packet.scope.targets[0].model_dump(mode="json")
    raw = dict(schema_version=5, gap_assessments=[], input_claim_inventory=[dict(
        article_id=dossiers[0].article_id, claim_ids=["c1"], status="provided", source="host_input")],
        relations=[dict(article_id=dossiers[0].article_id, target=target, relationship="background",
            event_id=None, role=None, subtype=None, reason="Industrial shipments are market background.",
            keypoints=[], subject_claim_ids=["c1"], role_claim_ids=[], contradiction_claim_ids=[],
            counterclaim_assessments=[], evidence=[c.model_dump(mode="json") for c in dossiers[0].claims[0].evidence])],
        negative_stock_decisions=[], event_choice=None)
    response = answer(route, inputs["A"]).model_copy(update={"raw_json": json.dumps(raw)})
    actual = probe().validate_result(inputs["B"], dependencies, response)
    assert actual.value == validate_comparison(raw, packet=packet, unit_id=inputs["B"]["unit_id"],
                                                dossiers=dossiers).model_dump(mode="json")
    raw["input_claim_inventory"] = []
    with pytest.raises(ValueError):
        probe().validate_result(inputs["B"], dependencies, response.model_copy(update={"raw_json": json.dumps(raw)}))


@pytest.mark.parametrize("indices", [(0,), (0, 3, 5), tuple(range(8))])
def test_real_matrix_accepts_only_explicitly_approved_rows_and_reports_not_run(tmp_path, indices):
    from tools.dev.sa_review_trial import contracts as c
    _, _, auth, _, _, _ = setup_trial(tmp_path)
    raw = auth.model_dump(mode="json")
    raw.update(phase="real", rows=[raw["rows"][i] for i in indices],
               row_approval_references={auth.rows[i].id: "user-real-row-approval" for i in indices})
    real = c.restore_authorization(raw)
    report = importlib.import_module("tools.dev.sa_review_trial.controller").matrix_report(real, {})
    assert len(report) == 12
    assert sum(r["status"] == "not_run" for r in report) == 12
    assert sum(r["approved"] for r in report) == len(indices)
    assert {r["row_id"] for r in report if r["approved"]} == {auth.rows[i].id for i in indices}


@pytest.mark.parametrize("fault", ["empty", "duplicate_pair", "duplicate_id", "unapproved", "extra_approval", "synthetic_subset"])
def test_matrix_rejects_missing_duplicate_or_unapproved_rows(tmp_path, fault):
    from tools.dev.sa_review_trial import contracts as c
    _, _, auth, _, _, _ = setup_trial(tmp_path)
    raw = auth.model_dump(mode="json")
    raw.update(phase="real", row_approval_references={r["id"]: "user-real-row-approval" for r in raw["rows"]})
    if fault == "empty":
        raw.update(rows=[], row_approval_references={})
    elif fault == "duplicate_pair":
        raw["rows"][1]["receipt"] = deepcopy(raw["rows"][0]["receipt"])
    elif fault == "duplicate_id":
        raw["rows"][1]["id"] = raw["rows"][0]["id"]
    elif fault == "unapproved":
        raw["row_approval_references"].pop("P1")
    elif fault == "extra_approval":
        raw["row_approval_references"]["P9"] = "not-in-matrix"
    else:
        raw.update(phase="synthetic", rows=raw["rows"][:1], row_approval_references={})
    with pytest.raises(ValueError):
        c.restore_authorization(raw)
