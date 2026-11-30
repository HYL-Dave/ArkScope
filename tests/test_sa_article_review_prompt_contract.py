"""Generic prompt contracts; no sealed study cases or real provider content."""

from copy import deepcopy
import hashlib
import json

import pytest

from src.sa.article_review_evidence import IdentityInput, LineageSymbol, ResearchTarget
from src.sa.article_review_fingerprints import article_units, comparison_key
from tests.test_sa_article_review_decisions import (
    api, assets, packet_for, relation, result, source,
)
from tests.test_sa_article_review_dossiers import prepare, raw_result, request, validate
from tests.test_sa_article_review_route import (
    CHANNELS, api as route_api, ceiling, context, private_config,
    request as routed_request,
)


FORMAT_RULE = (
    "Non-stock ResearchTargets (sector, portfolio, market) may return only "
    "background, incidental, unrelated, or an explicit abstention. "
    "Only stock ResearchTargets may use primary_thesis or substantive_update."
)
EVIDENCE_RULE = (
    "This output-format restriction does not exclude policy, sector, market or "
    "options evidence from supporting an evidenced background relation or stock "
    "analysis (including substantive_update) for an explicitly supplied stock "
    "ResearchTarget."
)


@pytest.mark.parametrize("rule", [FORMAT_RULE, EVIDENCE_RULE], ids=["format", "evidence"])
def test_prompt_states_non_stock_format_without_excluding_stock_evidence(rule):
    assert rule in " ".join(api().SYSTEM_PROMPT.split())


def test_prompt_version_and_partial_result_contract():
    assert api().PROMPT_VERSION == "16"
    assert (api().SCHEMA_VERSION, api().VALIDATOR_VERSION) == ("5", "14")
    assert api().ComparisonResult.model_json_schema()["properties"]["schema_version"]["const"] == 5


@pytest.mark.parametrize("stock_count", [1, 2])
def test_mixed_market_stock_units_receive_exact_new_system(assets, stock_count):
    article, dossier, _ = source(assets, n=1)
    stocks = (
        ResearchTarget(level="stock", target_key="ACME", identity_id="ACME", period_id="period1"),
        ResearchTarget(level="stock", target_key="BETA", identity_id="BETA"),
    )[:stock_count]
    market = ResearchTarget(level="market", target_key="US")
    packet = packet_for((article,), event=False, targets=(*stocks, market))
    if stock_count == 2:
        packet = packet.model_copy(update={"identities": (*packet.identities,
            IdentityInput(identity_id="BETA", lineage_ids=(8,), symbols=("BETA",),
                lineage_symbols=(LineageSymbol(lineage_id=8, symbol="BETA"),)))})
    units = article_units(packet.scope)
    assert len(units) == (1 if stock_count == 1 else 3)
    for uid, aid, targets in units:
        built = api().build_comparison_request(packet, unit_id=uid, dossiers=(dossier,), assets=assets)
        assert built["system"] == api().SYSTEM_PROMPT
        for rule in (FORMAT_RULE, EVIDENCE_RULE):
            assert rule in " ".join(built["system"].split())
        payload = json.loads(built["content"][0]["text"])
        assert aid == article.article_id
        assert payload["context"]["targets"] == [t.model_dump(mode="json") for t in targets]
        assert payload["dossiers"][0]["claims"] == dossier.model_dump(mode="json")["claims"]
        assert any(block["type"] == "image" for block in built["content"])


@pytest.mark.parametrize("topic", ["policy", "sector", "market", "options"])
@pytest.mark.parametrize("relationship", ["background", "substantive_update"])
def test_market_commentary_still_supports_supplied_stock(assets, topic, relationship):
    body = f"The {topic} evidence supports Acme: its documented exposure changes the outlook."
    article, _, _ = source(assets, body=body)
    images = prepare(article, assets)
    raw_dossier = raw_result(request(article, images, assets), article, images)
    raw_dossier["kinds"] = ["market_sector_commentary"]
    raw_dossier["claims"][0]["text"] = body
    dossier = validate(raw_dossier, article, images)
    market = ResearchTarget(level="market", target_key="US")
    packet = packet_for((article,), event=False)
    stock = packet.scope.targets[0]
    packet = packet.model_copy(update={"scope": packet.scope.model_copy(update={"targets": (stock, market)})})
    uid = article_units(packet.scope)[0][0]
    built = api().build_comparison_request(packet, unit_id=uid, dossiers=(dossier,), assets=assets)
    assert EVIDENCE_RULE in " ".join(built["system"].split())
    raw = result(packet, (dossier,))
    raw["relations"] = [relation(dossier, stock, kind=relationship), relation(dossier, market, kind="background")]
    validated = api().validate_comparison(raw, packet=packet, unit_id=uid, dossiers=(dossier,))
    assert validated.article_kinds[0].kinds == ("market_sector_commentary",)
    stock_result, market_result = validated.relations
    assert stock_result.relation.relationship == relationship
    assert stock_result.relation.evidence == dossier.claims[0].evidence
    assert stock_result.eligibility.outcome == "auto_eligible"
    assert stock_result.eligibility.action == ("stock_link" if relationship == "substantive_update" else "background_relation")
    assert market_result.eligibility.action == "background_relation"


@pytest.mark.parametrize("level", ["sector", "portfolio", "market"])
@pytest.mark.parametrize("relationship", ["primary_thesis", "substantive_update"])
def test_non_stock_analysis_still_invalidates_whole_mixed_result(assets, level, relationship):
    article, dossier, _ = source(assets)
    packet = packet_for((article,), event=False)
    stock = packet.scope.targets[0]
    non_stock = ResearchTarget(level=level, target_key="scope")
    packet = packet.model_copy(update={"scope": packet.scope.model_copy(update={"targets": (stock, non_stock)})})
    uid = article_units(packet.scope)[0][0]
    raw = result(packet, (dossier,))
    raw["relations"].append(relation(dossier, non_stock, kind="background"))
    control = api().validate_comparison(raw, packet=packet, unit_id=uid, dossiers=(dossier,))
    assert control.relations[0].eligibility.action == "stock_link"
    raw["relations"][1] = relation(dossier, non_stock, kind=relationship)
    with pytest.raises(api().ComparisonError, match="comparison_result_invalid"):
        api().validate_comparison(raw, packet=packet, unit_id=uid, dossiers=(dossier,))


@pytest.mark.parametrize("channel", CHANNELS, ids=[channel[2] for channel in CHANNELS])
def test_prompt_revision_invalidates_approval_generation_and_comparison_key(assets, tmp_path, monkeypatch, channel):
    comparison = api()
    routes = route_api()
    route = routes.resolve_review_route(**context(tmp_path, channel))
    current_system = comparison.SYSTEM_PROMPT
    schema = deepcopy(comparison.ComparisonResult.model_json_schema())
    with monkeypatch.context() as previous:
        previous.setattr(comparison, "PROMPT_VERSION", "8")
        previous.setattr(comparison, "SYSTEM_PROMPT", "Previous synthetic comparison instructions.")
        reading_generation = routes.review_generation(route, stage="dossier", max_output_tokens=8192)
        old = routed_request("comparison", route=route)
        approved = ceiling(route, old)
        approved["max_context_bytes"] = route.receipt.limits.max_context_bytes
    new = routed_request("comparison", route=route)
    assert comparison.PROMPT_VERSION == "16"
    assert new["system"] == current_system
    assert new["generation"]["prompt_version"] == "16"
    assert old["generation"]["prompt_version"] == "8"
    assert (new["generation"]["schema_version"], new["generation"]["validator_version"]) == ("5", "14")
    assert comparison.ComparisonResult.model_json_schema() == schema
    assert routes.review_generation(route, stage="dossier", max_output_tokens=8192) == reading_generation
    measured = routes.review_payload_preflight(route, request=new)
    assert measured["request_sha256"] != approved["request_sha256"]
    with pytest.raises(routes.ReviewUnavailable, match="review_generation_mismatch"):
        routes.review_payload_preflight(route, request=old)
    with pytest.raises(routes.ReviewUnavailable, match="review_ceiling_unapproved"):
        routes.admit_review_payload(route, request=new, ceiling=approved)
    assert routes.admit_review_payload(route, request=new, ceiling=ceiling(route, new))["system"] == current_system
    article, dossier, _ = source(assets)
    packet = packet_for((article,), event=False)
    unit = {"packet": packet.model_dump(), "unit_id": article_units(packet.scope)[0][0]}
    dossier_hashes = (hashlib.sha256(dossier.model_dump_json().encode()).hexdigest(),)
    old_key = comparison_key(unit, dossier_hashes=dossier_hashes, generation=old["generation"])
    new_key = comparison_key(unit, dossier_hashes=dossier_hashes, generation=new["generation"])
    assert old_key != new_key
    assert {old_key: "previous result"}.get(new_key) is None
