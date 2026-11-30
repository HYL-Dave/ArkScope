"""Generic R01 regression cases; no benchmark question data or model calls."""

from copy import deepcopy
import json

import pytest

from src.sa import article_review_comparison_delivery as delivery
from src.sa import article_review_decisions as decisions
from tests.test_sa_article_review_comparison_delivery import cases
from tests.test_sa_article_review_dossiers import assets


@pytest.mark.parametrize("event", [False, True])
def test_b_retains_candidate_metadata_without_full_bodies(cases, event):
    payload, _, packet, _, _, _ = cases(event=event, gaps=False)
    metadata = payload["context"]["article_metadata"]
    original_fields = ("article_id", "title", "article_type", "publication_value",
                       "publication_precision", "ticker", "list_ticker", "detail_ticker")
    assert [{field: row[field] for field in original_fields} for row in metadata] == [
        dict(article_id=a.article_id, title=a.title, article_type=a.article_type,
             publication_value=a.publication_value, publication_precision=a.publication_precision,
             ticker=a.ticker, list_ticker=a.list_ticker, detail_ticker=a.detail_ticker)
        for a in sorted(packet.articles, key=lambda item: item.article_id)
    ]
    assert "articles" not in payload["context"]
    assert all("body" not in row and "paragraphs" not in row for row in metadata)
    assert payload["context"]["periods"]
    assert payload["context"]["identities"]
    if event:
        assert payload["context"]["event"]["company"] == packet.events[0].company
        assert payload["context"]["event"]["symbol"] == packet.events[0].symbol


@pytest.mark.parametrize("event", [False, True])
def test_model_delivery_does_not_echo_host_claim_inventory(cases, event):
    payload, raw, packet, uid, dossiers, _ = cases(event=event, gaps=False)
    encoded = delivery.encode(raw, payload)
    assert "coverage" not in encoded
    assert "input_claim_inventory" not in encoded
    properties = delivery.response_model(payload).model_json_schema()["properties"]
    assert "coverage" not in properties
    assert "input_claim_inventory" not in properties
    decoded = delivery.decode(encoded, payload)
    expected = [dict(article_id=d.article_id, claim_ids=[c.id for c in d.claims],
                     status="provided", source="host_input") for d in dossiers]
    assert decoded["input_claim_inventory"] == expected
    validated = decisions.validate_comparison(decoded, packet=packet, unit_id=uid, dossiers=dossiers)
    assert [row.model_dump(mode="json") for row in validated.input_claim_inventory] == expected
    assert "reviewed" not in json.dumps(expected)


def test_several_supporting_candidates_can_have_one_selected_main(cases):
    _, raw, packet, uid, dossiers, _ = cases(event=True, gaps=False)
    raw["event_choice"]["alternatives"][1]["assessment"] = "supported"
    raw["event_choice"]["alternatives"][1]["reason"] = "A later discussion corroborates the event."
    validated = decisions.validate_comparison(raw, packet=packet, unit_id=uid, dossiers=dossiers)
    assert validated.event_outcome == "resolved"
    assert validated.event_choice.selected_article_id == dossiers[0].article_id
    assert [row.assessment for row in validated.event_choice.alternatives] == ["supported", "supported"]


def test_analysis_and_update_can_coexist_for_the_same_stock_role(cases):
    _, raw, packet, uid, dossiers, _ = cases(gaps=False)
    stock = raw["relations"][0]
    stock["relationship"] = "primary_thesis"
    update = deepcopy(stock)
    update["relationship"] = "substantive_update"
    update["reason"] = "The source revises an existing view and explains the change."
    raw["relations"].append(update)
    validated = decisions.validate_comparison(raw, packet=packet, unit_id=uid, dossiers=dossiers)
    assert {row.relation.relationship for row in validated.relations
            if row.relation.target.level == "stock"} == {"primary_thesis", "substantive_update"}


def test_exact_duplicate_relation_still_rejected(cases):
    _, raw, packet, uid, dossiers, _ = cases(gaps=False)
    raw["relations"].append(deepcopy(raw["relations"][0]))
    with pytest.raises(decisions.ComparisonError):
        decisions.validate_comparison(raw, packet=packet, unit_id=uid, dossiers=dossiers)


@pytest.mark.parametrize("fault", ["missing", "claims", "source", "status"])
def test_host_inventory_fault_is_not_model_feedback(cases, fault):
    from types import SimpleNamespace
    from src.sa.article_review_completion import completion_feedback

    payload, raw, packet, uid, dossiers, _ = cases(gaps=False)
    if fault == "missing":
        del raw["input_claim_inventory"]
    elif fault == "claims":
        raw["input_claim_inventory"][0]["claim_ids"] = []
    else:
        raw["input_claim_inventory"][0][fault] = "model_reviewed"
    with pytest.raises(decisions.ComparisonError) as caught:
        decisions.validate_comparison(raw, packet=packet, unit_id=uid, dossiers=dossiers)
    assert caught.value.reason_code == "comparison_input_inventory_invalid"
    assert caught.value.locations == (("input_claim_inventory",),)
    assert completion_feedback(SimpleNamespace(status="completed"), caught.value) is None


@pytest.mark.parametrize("field", ["coverage", "input_claim_inventory"])
def test_model_cannot_supply_or_override_inventory(cases, field):
    payload, raw, *_ = cases(gaps=False)
    encoded = delivery.encode(raw, payload)
    encoded[field] = raw["input_claim_inventory"]
    with pytest.raises(delivery.CompactDeliveryError, match="^compact_schema_invalid$"):
        delivery.decode(encoded, payload)


def test_inventory_tampering_cannot_be_encoded_as_a_model_answer(cases):
    payload, raw, *_ = cases(gaps=False)
    raw["input_claim_inventory"][0]["claim_ids"] = []
    with pytest.raises(delivery.CompactDeliveryError, match="^compact_input_inventory_invalid$"):
        delivery.encode(raw, payload)
