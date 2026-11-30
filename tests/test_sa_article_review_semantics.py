"""Specification checks, not a semantic oracle or a live model evaluation."""

import hashlib
import json
from copy import deepcopy
from pathlib import Path

import pytest

from src.sa import article_review_dossiers as reading, article_review_decisions as comparison
from src.sa.article_review_fingerprints import article_units, comparison_key, dossier_key
from src.sa.article_review_evidence import ResearchTarget
from tests.test_sa_article_review_decisions import assets, packet_for, source
from tests.test_sa_article_review_dossiers import prepare
from tests.test_sa_article_review_route import CHANNELS, api, ceiling, context, request


NAME_RULES = (
    "Each named_subjects.name must contain only the subject name as written in the source, "
    "without model-added explanations or annotations.",
    "Preserve punctuation and parenthetical text that belong to the source name; "
    "do not strip, correct or guess names.",
    "Facts the article never supplies are not reading gaps and are not claims.",
)
RELATION_RULES = (
    "Use unrelated when the subjects and scope are sufficiently clear to conclude that "
    "the article provides no relevant connection to the target.",
    "Name the specific missing fact and how it could change the decision.",
    "Failure to establish a connection is not proof of no connection.",
    "This concerns supplied sources, not proof that no relationship exists anywhere. "
    "Do not abstain over unspecified future information.",
    "Low relevance is not low confidence.",
    "An evidenced customer, supplier or competitor connection may support background, "
    "but does not transfer the original subject's facts.",
    "Explain indirect connections and their limits; do not require literal naming when original context establishes identity.",
)
SCHEMAS = {
    "dossier": "38bba9f60810468365e00794c9af7a525b1a57cb271f4f395be758301047ec36",
    "comparison": "4998281c0ee9a28747db341afe43ef6bfaf8110e5d69004de2fd7da9fc71e576",
}


@pytest.mark.parametrize("rule", NAME_RULES)
def test_name_guidance_is_explicit_without_name_repair(rule):
    assert rule in " ".join(reading.SYSTEM_PROMPT.split())


@pytest.mark.parametrize("rule", RELATION_RULES)
def test_relevance_guidance_balances_abstention_and_evidenced_low_relevance(rule):
    assert rule in " ".join(comparison.SYSTEM_PROMPT.split())


@pytest.mark.parametrize("stage,module,prompt,version,validator,model", [
    ("dossier", reading, "8", "2", "6", reading.DossierResult),
    ("comparison", comparison, "16", "5", "14", comparison.ComparisonResult),
])
def test_approved_prompt_and_schema_contract_is_pinned(stage, module, prompt, version, validator, model):
    assert module.PROMPT_VERSION == prompt
    assert module.SCHEMA_VERSION == version and module.VALIDATOR_VERSION == validator
    encoded = json.dumps(model.model_json_schema(), sort_keys=True, separators=(",", ":")).encode()
    assert hashlib.sha256(encoded).hexdigest() == SCHEMAS[stage]


def test_local_schema_preserves_optional_alternative_evidence_and_parent_capacity():
    previous = deepcopy(comparison.ComparisonResult.model_json_schema())
    for name in ("Abstention", "Alternative", "NegativeStockDecision", "Relation"):
        evidence = previous["$defs"][name]["properties"]["evidence"]
        assert evidence["maxItems"] == comparison.MAX_PARENT_EVIDENCE
    alternative = previous["$defs"]["Alternative"]
    assert alternative["properties"]["evidence"].pop("default") == []
    assert "minItems" not in alternative["properties"]["evidence"]
    assert "evidence" not in alternative["required"]


@pytest.mark.parametrize("channel", CHANNELS, ids=[c[2] for c in CHANNELS])
@pytest.mark.parametrize("stage,module,old_version,new_version", [
    ("dossier", reading, "7", "8"), ("comparison", comparison, "15", "16"),
])
def test_both_prompt_revisions_reject_old_generation_approval_and_cache(
        assets, tmp_path, monkeypatch, channel, stage, module, old_version, new_version):
    routes = api()
    route = routes.resolve_review_route(**context(tmp_path, channel))
    with monkeypatch.context() as previous:
        previous.setattr(module, "PROMPT_VERSION", old_version)
        previous.setattr(module, "SYSTEM_PROMPT", "Previous fictional instructions.")
        old = request(stage, route=route)
        approved = ceiling(route, old)
        approved["max_context_bytes"] = route.receipt.limits.max_context_bytes
    new = request(stage, route=route)
    assert new["system"] == module.SYSTEM_PROMPT
    assert new["generation"]["prompt_version"] == new_version
    assert old["generation"]["prompt_version"] == old_version
    assert routes.review_payload_preflight(route, request=new)["request_sha256"] != approved["request_sha256"]
    with pytest.raises(routes.ReviewUnavailable, match="review_generation_mismatch"):
        routes.review_payload_preflight(route, request=old)
    with pytest.raises(routes.ReviewUnavailable, match="review_ceiling_unapproved"):
        routes.admit_review_payload(route, request=new, ceiling=approved)
    assert routes.admit_review_payload(route, request=new, ceiling=ceiling(route, new))["system"] == module.SYSTEM_PROMPT
    article, dossier, _ = source(assets)
    if stage == "dossier":
        images = prepare(article, assets)
        key = lambda generation: dossier_key(article, image_versions=images.image_versions, generation=generation)
    else:
        packet = packet_for((article,), event=False)
        unit = dict(packet=packet.model_dump(), unit_id=article_units(packet.scope)[0][0])
        hashes = (hashlib.sha256(dossier.model_dump_json().encode()).hexdigest(),)
        key = lambda generation: comparison_key(unit, dossier_hashes=hashes, generation=generation)
    assert key(new["generation"]) != key(old["generation"])
    assert {key(old["generation"]): "old result"}.get(key(new["generation"])) is None


@pytest.mark.parametrize("stage,module", [("dossier", reading), ("comparison", comparison)])
def test_prompt_text_itself_is_bound_to_request_but_generation_requires_version_bump(tmp_path, monkeypatch, stage, module):
    routes = api()
    route = routes.resolve_review_route(**context(tmp_path))
    old = request(stage, route=route)
    old_hash = routes.review_payload_preflight(route, request=old)["request_sha256"]
    monkeypatch.setattr(module, "SYSTEM_PROMPT", module.SYSTEM_PROMPT + "\nAdditional generic instruction.")
    new = request(stage, route=route)
    assert old["generation"] == new["generation"]
    assert routes.review_payload_preflight(route, request=new)["request_sha256"] != old_hash
    with pytest.raises(routes.ReviewUnavailable, match="review_request_invalid"):
        routes.review_payload_preflight(route, request=old)


def test_fixed_probe_fixture_tracks_reading_version_without_changing_schema():
    from tools.dev.sa_review_trial.probe import _fixture_generation
    generation = _fixture_generation()
    assert generation["prompt_version"] == reading.PROMPT_VERSION == "8"
    assert generation["schema_version"] == "2" and generation["validator_version"] == "6"


def test_real_reading_and_mixed_target_builders_include_every_new_rule(assets):
    article, dossier, built_reading = source(assets)
    assert built_reading["system"] == reading.SYSTEM_PROMPT
    assert all(rule in " ".join(built_reading["system"].split()) for rule in NAME_RULES)
    packet = packet_for((article,), event=False)
    packet = packet.model_copy(update={"scope": packet.scope.model_copy(update={
        "targets": (*packet.scope.targets, ResearchTarget(level="market", target_key="fictional-region"))})})
    for uid, _, _ in article_units(packet.scope):
        built = comparison.build_comparison_request(packet, unit_id=uid, dossiers=(dossier,), assets=assets)
        assert built["system"] == comparison.SYSTEM_PROMPT
        assert all(rule in " ".join(built["system"].split()) for rule in RELATION_RULES)


@pytest.mark.parametrize("field,stale", [("prompt_version", "7"), ("schema_version", "1"), ("validator_version", "5")])
def test_comparison_rejects_old_or_mismatched_reading_identity_even_with_recomputed_key(assets, field, stale):
    article, dossier, _ = source(assets)
    packet = packet_for((article,), event=False)
    uid = article_units(packet.scope)[0][0]
    assert comparison.build_comparison_request(packet, unit_id=uid, dossiers=(dossier,), assets=assets)
    generation = dict(dossier.provenance.generation)
    generation[field] = stale
    changed = dossier.model_copy(update={
        "dossier_key": dossier_key(article, image_versions=dossier.provenance.fingerprint_image_versions,
                                   generation=generation),
        "provenance": dossier.provenance.model_copy(update={"generation_json": json.dumps(generation)})})
    with pytest.raises(comparison.ComparisonError, match="comparison_input_or_assets_invalid"):
        comparison.build_comparison_request(packet, unit_id=uid, dossiers=(changed,), assets=assets)


def test_fictional_examples_cover_both_errors_without_becoming_runtime_rules():
    path = Path(__file__).parents[1] / "docs/maintenance/SA_ARTICLE_REVIEW_SEMANTIC_EXAMPLES_20261028.json"
    data = json.loads(path.read_text())
    assert data["purpose"] == "specification_examples_not_model_evaluation"
    assert data["all_entities_fictional"] is True
    names = data["names"]
    assert {n["case"] for n in names} == {"plain_name", "source_parentheses", "added_commentary"}
    for item in names:
        assert reading.NamedSubject(id="subject1", name=item["expected_name"]).name == item["expected_name"]
        assert item["expected_name"] in item["source"]
    cases = data["classification"]
    assert len({c["case"] for c in cases}) == len(cases)
    assert {c["expected"] for c in cases} == {"unrelated", "abstention", "background", "incidental"}
    for item in cases:
        assert item["source"] and item["target"] and item["reason"]
        if item["expected"] == "abstention":
            assert item["missing_fact"] and item["classification_impact"]
        else:
            assert item["missing_fact"] is None
    low = {c["case"]: c["expected"] for c in cases}
    assert low["evidenced_indirect_context"] == "background"
    assert low["passing_mention"] == "incidental"
    assert low["hypothetical_unknowns_only"] == "unrelated"
    assert data["later_evidence_policy"] == "new_assessment_preserves_previous_evidence_and_judgment"
