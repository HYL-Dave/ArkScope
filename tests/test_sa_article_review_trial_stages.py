"""Trial glue uses the real source-bound builders and validators, without apply."""

import importlib
import json
from pathlib import Path

import pytest

from src.sa import article_review_route as routing
from src.sa.article_review_transport import ModelResult
from tests.test_sa_article_review_dossiers import assets, make_article, prepare, raw_result
from tests.test_sa_article_review_decisions import packet_for, result as comparison_result, unit
from tests.test_sa_article_review_route import context


def test_trial_stage_glue_reuses_production_builders_and_semantic_validation(tmp_path, assets):
    path = Path(__file__).resolve().parents[1] / "tools/dev/sa_review_trial/stages.py"
    assert path.is_file(), "missing shared production stage glue"
    mod = importlib.import_module("tools.dev.sa_review_trial.stages")
    from src.sa.article_review_dossiers import build_dossier_request, validate_dossier
    from src.sa.article_review_decisions import build_comparison_request, validate_comparison
    route = routing.resolve_review_route(**context(tmp_path))
    article = make_article()
    images = prepare(article, assets)
    generation = routing.review_generation(route, stage="dossier", max_output_tokens=8192)
    inputs = dict(stage="dossier", article=article.model_dump(mode="json"), images=images.model_dump(mode="json"),
        assets_root=str(assets.root), profile_id=assets.profile_id, generation=generation)
    request = mod.build_request(route, inputs, {})
    assert request == build_dossier_request(article, images, assets=assets, generation=generation)
    raw = raw_result(request, article, images)
    response = ModelResult(schema_version=1, raw_json=json.dumps(raw), provenance=route.provenance,
        usage=dict(input_tokens=123, output_tokens=45, image_tokens=None, cost_usd=None),
        provider_request_id="synthetic", refusal=False, status="completed")
    evidence = mod.validate_result(inputs, {}, response)
    dossier = validate_dossier(raw, article=article, images=images, generation=generation)
    assert evidence.value == dossier.model_dump(mode="json")
    assert evidence.pixel_probe_sha256 is None
    packet = packet_for((article,))
    comparison_generation = routing.review_generation(route, stage="comparison", max_output_tokens=8192)
    unit_id = unit(packet)
    comparison_inputs = dict(stage="comparison", packet=packet.model_dump(mode="json"), unit_id=unit_id,
        assets_root=str(assets.root), profile_id=assets.profile_id, generation=comparison_generation)
    dependencies = {"A": evidence.value}
    actual = mod.build_request(route, comparison_inputs, dependencies)
    expected = build_comparison_request(packet, unit_id=unit_id, dossiers=(dossier,), assets=assets)
    expected["generation"] = comparison_generation
    assert actual == expected
    raw = comparison_result(packet, (dossier,))
    response = response.model_copy(update={"raw_json": json.dumps(raw)})
    decision = mod.validate_result(comparison_inputs, dependencies, response)
    assert decision.value == validate_comparison(raw, packet=packet, unit_id=unit_id,
                                               dossiers=(dossier,)).model_dump(mode="json")
    raw["input_claim_inventory"] = []
    with pytest.raises(ValueError):
        mod.validate_result(comparison_inputs, dependencies, response.model_copy(update={"raw_json": json.dumps(raw)}))
