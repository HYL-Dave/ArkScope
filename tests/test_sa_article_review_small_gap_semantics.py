"""A genuine contradiction can coexist with unavailable clarification evidence."""

from copy import deepcopy

import pytest

from src.sa import article_review_decisions as comparison
from tests.test_sa_article_review_decisions import assets, source, packet_for, check
from tests.test_sa_article_review_partial_evidence import partial, accounted, add_accounting


@pytest.mark.parametrize("impact", ["material", "unresolved"])
def test_contradictory_rival_preserves_both_findings_and_independent_selection(assets, impact):
    article, selected, _ = source(assets)
    other, rival = partial(assets, aid="a2")
    packet = packet_for((article, other))
    dossiers = (selected, rival)
    raw = accounted(packet, dossiers)
    raw["event_choice"]["alternatives"][1].update(
        assessment="contradictory", reason="The source disagrees; an unavailable clarification may resolve it.")
    for gap in raw["gap_assessments"]:
        if gap["article_id"] == rival.article_id:
            gap["impact"] = impact
    before = deepcopy(raw)
    validated = check(raw, packet, dossiers)
    assert raw == before
    assert validated.event_choice.selected_article_id == selected.article_id
    assert validated.event_choice.alternatives[1].assessment == "contradictory"
    assert validated.gap_assessments[0].impact == impact
    assert validated.event_outcome == "exception"
    assert all(r.eligibility.action == "none" for r in validated.relations)


@pytest.mark.parametrize("assessment,code", [
    ("supported", "comparison_gap_material"),
    ("not_supported", "comparison_gap_material"),
    ("insufficient", "comparison_gap_selection"),
    ("contradictory", "comparison_gap_selection"),
])
def test_selected_candidate_with_own_material_gap_remains_rejected(assets, assessment, code):
    article, dossier = partial(assets)
    packet = packet_for((article,))
    raw = accounted(packet, (dossier,))
    raw["relations"] = []
    raw["event_choice"]["alternatives"][0]["assessment"] = assessment
    add_accounting(raw, (dossier,), "material")
    with pytest.raises(comparison.ComparisonError) as caught:
        check(raw, packet, (dossier,))
    assert caught.value.reason_code == code


def test_foreign_gap_is_not_accepted_as_contradiction_clarification(assets):
    article, dossier = partial(assets)
    packet = packet_for((article,))
    raw = accounted(packet, (dossier,))
    raw["relations"] = []
    raw["event_choice"]["selected_article_id"] = None
    raw["event_choice"]["alternatives"][0]["assessment"] = "contradictory"
    add_accounting(raw, (dossier,), "material")
    raw["gap_assessments"][0]["gap_id"] = "0" * 64
    with pytest.raises(comparison.ComparisonError) as caught:
        check(raw, packet, (dossier,))
    assert caught.value.reason_code == "comparison_gap_coverage"
