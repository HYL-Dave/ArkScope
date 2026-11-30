"""Bounded semantic regressions using synthetic sources and production boundaries."""

from copy import deepcopy
import json

import pytest
from jsonschema import Draft202012Validator

from src.sa import article_review_comparison_delivery as delivery
from src.sa import article_review_decisions as decisions
from src.sa import article_review_delivery
from src.sa.article_review_evidence import IdentityInput, LineageSymbol, ResearchTarget
from src.sa.article_review_wire_schema import provider_schema
from tests.test_sa_article_review_decisions import (
    assets, build, check, packet_for, relation, result, source,
)


def negative(row):
    value = {key: deepcopy(value) for key, value in row.items()
             if key in decisions.NegativeStockDecision.model_fields}
    if value["role"] is None:
        value.update(role="entry", subtype="entry", role_claim_ids=list(row["subject_claim_ids"]))
    return value


def rejection_case(assets, *, event=False):
    article, dossier, _ = source(assets, body="We did not add Acme; this text denies the entry role.")
    packet = packet_for((article,), event=event)
    raw = result(packet, (dossier,))
    raw["negative_stock_decisions"] = [negative(raw["relations"].pop())]
    if event:
        raw["event_choice"]["selected_article_id"] = None
        raw["event_choice"]["alternatives"][0]["assessment"] = "not_supported"
    return packet, dossier, raw


@pytest.mark.parametrize("event", [False, True])
def test_rejected_stock_roles_round_trip_without_changing_canonical_field(assets, event):
    packet, dossier, raw = rejection_case(assets, event=event)
    request = build(packet, (dossier,), assets)
    payload = json.loads(request["content"][0]["text"])
    before = deepcopy((raw, payload))
    encoded = delivery.encode(raw, payload)
    assert "rejected_stock_roles" in encoded
    assert "negative_stock_decisions" not in encoded and "event_stock_negatives" not in encoded
    assert len(encoded["rejected_stock_roles"]) == 1
    assert ("article_id" in encoded["rejected_stock_roles"][0]) == event
    decoded = delivery.decode(encoded, payload)
    assert decoded["negative_stock_decisions"] == raw["negative_stock_decisions"]
    assert "rejected_stock_roles" not in decoded
    assert check(decoded, packet, (dossier,)).negative_stock_decisions[0].eligibility.action == ("stock_suppression" if event else "none")
    assert (raw, payload) == before


@pytest.mark.parametrize("event", [False, True])
@pytest.mark.parametrize("adapter", ["openai_api", "chatgpt", "anthropic_api", "claude"])
def test_provider_rejection_field_defines_role_denial_not_sell_or_sentiment(assets, event, adapter):
    packet, dossier, raw = rejection_case(assets, event=event)
    request = build(packet, (dossier,), assets)
    _, local_schema = article_review_delivery.project_content("comparison", request["content"])
    schema = provider_schema(local_schema, adapter=adapter, stage="comparison")
    field = schema["properties"].get("rejected_stock_roles")
    assert field is not None
    description = field.get("description", "").lower()
    assert "denies" in description and "stock role" in description
    assert "sell/removal" in description and "negative sentiment" in description
    assert "normal relation" in description
    encoded = delivery.encode(raw, json.loads(request["content"][0]["text"]))
    Draft202012Validator(schema).validate(encoded)


@pytest.mark.parametrize("event", [False, True])
def test_legacy_model_rejection_field_is_not_accepted(assets, event):
    packet, dossier, raw = rejection_case(assets, event=event)
    payload = json.loads(build(packet, (dossier,), assets)["content"][0]["text"])
    encoded = delivery.encode(raw, payload)
    assert "rejected_stock_roles" in encoded
    encoded["event_stock_negatives" if event else "negative_stock_decisions"] = encoded.pop("rejected_stock_roles")
    with pytest.raises(delivery.CompactDeliveryError, match="^compact_schema_invalid$"):
        delivery.decode(encoded, payload)


@pytest.mark.parametrize("event", [False, True])
@pytest.mark.parametrize("different_subtype", [False, True])
def test_same_article_target_role_cannot_be_relation_and_rejected(assets, event, different_subtype):
    article, dossier, _ = source(assets)
    packet = packet_for((article,), event=event)
    raw = result(packet, (dossier,))
    if not event:
        raw["relations"][0].update(role="entry", subtype="entry", role_claim_ids=["c1"])
    rejected = negative(raw["relations"][0])
    if different_subtype:
        rejected["subtype"] = "addition" if event else "trim"
    raw["negative_stock_decisions"] = [rejected]
    with pytest.raises(decisions.ComparisonError, match="^comparison_result_invalid$") as caught:
        check(raw, packet, (dossier,))
    assert caught.value.reason_code == "comparison_stock_role_conflict"
    assert caught.value.locations == (("negative_stock_decisions", 0),)
    assert caught.value.__context__ is None and caught.value.__cause__ is None


@pytest.mark.parametrize("selected,assessment", [(True, "supported"), (True, "not_supported"),
                                                 (False, "supported")])
@pytest.mark.parametrize("period_bound", [False, True])
def test_selected_or_supported_event_alternative_cannot_reject_its_stock_role(
        assets, selected, assessment, period_bound):
    target = ResearchTarget(level="stock", target_key="ACME" if period_bound else "ACME-all", identity_id="ACME",
                            period_id="period1" if period_bound else None)
    article, dossier, _ = source(assets)
    packet = packet_for((article,), targets=(target,))
    raw = result(packet, (dossier,))
    raw["negative_stock_decisions"] = [negative(raw["relations"].pop())]
    raw["event_choice"].update(selected_article_id=article.article_id if selected else None)
    raw["event_choice"]["alternatives"][0]["assessment"] = assessment
    with pytest.raises(decisions.ComparisonError, match="^comparison_result_invalid$") as caught:
        check(raw, packet, (dossier,))
    assert caught.value.reason_code == "comparison_stock_role_conflict"


def test_supported_rival_rejection_conflicts_even_when_another_article_is_selected(assets):
    a, first, _ = source(assets)
    b, second, _ = source(assets, "a2")
    packet = packet_for((a, b))
    raw = result(packet, (first, second))
    raw["event_choice"]["alternatives"][1]["assessment"] = "supported"
    row = negative(raw["relations"][0])
    row.update(article_id=b.article_id, evidence=[c.model_dump(mode="json") for c in second.claims[0].evidence])
    raw["negative_stock_decisions"] = [row]
    with pytest.raises(decisions.ComparisonError, match="^comparison_result_invalid$") as caught:
        check(raw, packet, (first, second))
    assert caught.value.reason_code == "comparison_stock_role_conflict"


@pytest.mark.parametrize("distinct", ["article", "role", "target", "period"])
def test_distinct_event_rejection_does_not_conflict(assets, distinct):
    a, first, _ = source(assets)
    b, second, _ = source(assets, "a2")
    stock = ResearchTarget(level="stock", target_key="ACME", identity_id="ACME", period_id="period1")
    other = ResearchTarget(level="stock", target_key="BETA", identity_id="BETA")
    if distinct == "period":
        other = ResearchTarget(level="stock", target_key="ACME-old", identity_id="ACME", period_id="period2")
    packet = packet_for((a, b), targets=(stock, other) if distinct in {"target", "period"} else (stock,))
    if distinct == "target":
        packet = packet.model_copy(update={"identities": (*packet.identities,
            IdentityInput(identity_id="BETA", lineage_ids=(8,), symbols=("BETA",),
                          lineage_symbols=(LineageSymbol(lineage_id=8, symbol="BETA"),)))})
    elif distinct == "period":
        period = packet.periods[0].model_copy(update={"period_id": "period2"})
        packet = packet.model_copy(update={"periods": (*packet.periods, period)})
    raw = result(packet, (first, second))
    row = negative(raw["relations"][0])
    if distinct == "article":
        row.update(article_id=b.article_id, evidence=[c.model_dump(mode="json") for c in second.claims[0].evidence])
    elif distinct == "role":
        row.update(role="exit", subtype="full_exit")
    else:
        row["target"] = other.model_dump(mode="json")
    raw["negative_stock_decisions"] = [row]
    if distinct in {"target", "period"}:
        # Event projections exclude other stocks and periods before semantic comparison.
        with pytest.raises(decisions.ComparisonError, match="^comparison_result_invalid$"):
            check(raw, packet, (first, second))
    else:
        checked = check(raw, packet, (first, second))
        assert len(checked.negative_stock_decisions) == 1
        assert checked.relations[0].eligibility.action == "stock_link"


@pytest.mark.parametrize("role,state,subtype,body", [
    ("update", "current", "trim", "We sold part of Acme, retaining the rest."),
    ("exit", "closed", "full_exit", "We removed Acme and sold the entire position."),
])
def test_sell_and_removal_affirmations_remain_normal_relations(assets, role, state, subtype, body):
    article, dossier, _ = source(assets, body=body)
    packet = packet_for((article,), role=role, state=state, entry="2026-10-01")
    raw = result(packet, (dossier,))
    assert raw["relations"][0]["subtype"] == subtype
    checked = check(raw, packet, (dossier,))
    assert checked.relations[0].eligibility.action == "stock_link"
    assert checked.negative_stock_decisions == ()


@pytest.mark.parametrize("relationship", ["background", "incidental", "unrelated"])
def test_context_and_unrelated_do_not_reject_an_independent_stock_role(assets, relationship):
    packet, dossier, raw = rejection_case(assets)
    raw["relations"] = [relation(dossier, packet.scope.targets[0], kind=relationship)]
    checked = check(raw, packet, (dossier,))
    assert checked.negative_stock_decisions[0].eligibility.action == "none"
    assert checked.relations[0].eligibility.action == ("none" if relationship == "unrelated" else "background_relation")


@pytest.mark.parametrize("level", ["market", "sector", "portfolio"])
def test_non_stock_rejection_remains_invalid(assets, level):
    article, dossier, _ = source(assets)
    target = ResearchTarget(level=level, target_key="scope")
    packet = packet_for((article,), event=False, targets=(target,))
    raw = result(packet, (dossier,))
    raw["negative_stock_decisions"] = [negative(raw["relations"].pop())]
    with pytest.raises(decisions.ComparisonError, match="^comparison_result_invalid$"):
        check(raw, packet, (dossier,))


def test_delivered_prompt_distinguishes_role_denial_and_decorative_missing_photos(assets):
    article, dossier, _ = source(assets)
    request = build(packet_for((article,), event=False), (dossier,), assets)
    prompt = " ".join(request["system"].split())
    assert "rejected_stock_roles" in prompt and "negative_stock_decisions" not in prompt
    assert "text that denies this article's stock role" in prompt
    assert "An affirmative removal is a normal relation" in prompt
    assert "negative sentiment" in prompt
    assert "Captions, copyright and placement can help" in prompt
    assert "not automatic exemptions" in prompt
    assert "An unlabeled image might contain anything; that speculation alone does not justify withholding" in prompt
    assert "Visible text or admitted facts that suffice for a conclusion remain usable" in prompt
    assert "specific missing fact" in prompt
