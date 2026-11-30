"""Selection may be recorded without making an unresolved event writable."""

import json

import pytest

from src.sa import article_review_decisions as comparison
from src.sa.article_review_gaps import validate_gap_assessments
from tests.test_sa_article_review_partial_evidence import partial, accounted, add_accounting
from tests.test_sa_article_review_decisions import assets, source, packet_for, check


@pytest.mark.parametrize('selected_has_gap', [False, True])
@pytest.mark.parametrize('impact', ['material', 'unresolved'])
def test_rival_gap_preserves_selected_main_without_write(assets, selected_has_gap, impact):
    if selected_has_gap:
        article, selected = partial(assets)
    else:
        article, selected, _ = source(assets)
    other, rival = partial(assets, aid='a2')
    packet = packet_for((article, other))
    dossiers = (selected, rival)
    raw = accounted(packet, dossiers)
    raw['event_choice']['alternatives'][1]['assessment'] = 'insufficient'
    for gap in raw['gap_assessments']:
        if gap['article_id'] == rival.article_id:
            gap['impact'] = impact
    validate_gap_assessments(comparison.ComparisonResult.model_validate_json(json.dumps(raw)), dossiers)
    result = check(raw, packet, dossiers)
    assert result.event_choice.selected_article_id == selected.article_id
    assert result.event_outcome == 'exception'
    assert result.relations
    assert all(r.eligibility.action == 'none' for r in result.relations)
    assert all(r.eligibility.outcome != 'auto_eligible' for r in result.relations)
    assert 'no_supported_main_selection' in result.relations[0].eligibility.reasons


@pytest.mark.parametrize('assessment,impact,code', [
    ('supported', 'material', 'comparison_gap_material'),
    ('supported', 'unresolved', 'comparison_gap_material'),
    ('insufficient', 'material', 'comparison_gap_selection'),
])
def test_selected_article_gap_keeps_exact_error_precedence(assets, assessment, impact, code):
    article, dossier = partial(assets)
    packet = packet_for((article,))
    raw = accounted(packet, (dossier,))
    raw['relations'] = []
    raw['event_choice']['alternatives'][0]['assessment'] = assessment
    add_accounting(raw, (dossier,), impact)
    with pytest.raises(ValueError, match='^' + code + '$'):
        validate_gap_assessments(comparison.ComparisonResult.model_validate_json(json.dumps(raw)), (dossier,))
    with pytest.raises(comparison.ComparisonError) as caught:
        check(raw, packet, (dossier,))
    assert caught.value.reason_code == code
