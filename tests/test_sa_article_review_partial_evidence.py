"""Partial evidence is retained; gap accounting is a closed result contract."""

from copy import deepcopy
import hashlib
import importlib
import json

import pytest

from src.sa import article_review_decisions as comparison
from src.sa import article_review_dossiers as reading
from src.sa.article_review_evidence import ResearchTarget
from src.sa.article_review_wire_schema import provider_schema, schema_complexity
from tests.test_sa_article_review_decisions import (
    assets, source, packet_for, unit, result, relation, build, check,
)
from tests.test_sa_article_review_dossiers import make_article, prepare, request, raw_result, validate


def gaps_api():
    assert importlib.util.find_spec('src.sa.article_review_gaps'), 'missing host gap accounting'
    return importlib.import_module('src.sa.article_review_gaps')


def partial(assets, *, aid='a1', missing_image=False, model_gap='p0: final sentence unreadable'):
    a = make_article(2 if missing_image else 0).model_copy(update={'article_id': aid})
    images = prepare(a, assets, missing=(1,) if missing_image else ())
    req = request(a, images, assets)
    raw = raw_result(req, a, images)
    raw['coverage']['gaps'] = [model_gap] if model_gap is not None else []
    return a, validate(raw, a, images)


def accounted(packet, dossiers):
    raw = result(packet, dossiers)
    raw.update(schema_version=5, gap_assessments=[])
    return add_accounting(raw, dossiers)


def add_accounting(raw, dossiers, impact='non_material'):
    rows = gaps_api().dossier_gap_index(tuple(dossiers))
    refs = {(item['article_id'], item['target']['target_key'], None)
            for name in ('relations', 'negative_stock_decisions', 'abstentions')
            for item in raw.get(name, [])}
    if raw['event_choice']:
        refs.update((item['article_id'], None, raw['event_choice']['event_id'])
                    for item in raw['event_choice']['alternatives'])
    raw['gap_assessments'] = [dict(article_id=aid, target_key=target, event_id=event,
        gap_id=g['gap_id'], impact=impact, reason='The retained original passage supports this outcome.')
        for aid, target, event in sorted(refs, key=str) for g in rows
        if g['article_id'] == aid and g['assessment_required']]
    return raw


def abstain(raw, packet, dossier):
    raw['relations'] = []
    raw['negative_stock_decisions'] = []
    raw['abstentions'] = [dict(article_id=dossier.article_id,
        target=packet.scope.targets[0].model_dump(mode='json'),
        reason_code='key_evidence_missing', reason='The unreadable evidence could change this classification.',
        missing_evidence='The unreadable section of the supplied source.', evidence=[])]
    return raw


def test_partial_dossier_is_admitted_without_becoming_complete(assets):
    a, d = partial(assets)
    packet = packet_for((a,), event=False)
    req = build(packet, (d,), assets)
    payload = json.loads(req['content'][0]['text'])
    assert payload['dossiers'][0]['coverage']['gaps'] == list(d.coverage.gaps)
    assert payload['dossier_gaps'] == list(gaps_api().dossier_gap_index((d,)))
    assert d.complete_cache_key is None and not d.coverage.retained_complete
    decision = check(accounted(packet, (d,)), packet, (d,))
    assert decision.relations[0].eligibility.outcome == 'auto_eligible'
    assert len(decision.gap_assessments) == 1
    assert decision.source_versions[0].dossier_sha256 == hashlib.sha256(d.model_dump_json().encode()).hexdigest()


def test_fixed_notice_is_indexed_but_never_assessed(assets):
    a, d = partial(assets)
    packet = packet_for((a,), event=False)
    rows = gaps_api().dossier_gap_index((d,))
    notices = [r for r in rows if r['validator_notice']]
    assert len(notices) == 1 and notices[0]['origin'] == 'system'
    assert not notices[0]['assessment_required']
    raw = accounted(packet, (d,))
    raw['gap_assessments'].append({**raw['gap_assessments'][0], 'gap_id': notices[0]['gap_id']})
    with pytest.raises(comparison.ComparisonError):
        check(raw, packet, (d,))


@pytest.mark.parametrize('origin', ['model', 'reference', 'preparation'])
def test_notice_text_in_other_origins_is_not_exempt(assets, origin):
    a = make_article(0, gaps=('provider_page_not_verified',) if origin == 'reference' else ())
    images = prepare(a, assets)
    if origin == 'preparation':
        images = images.model_copy(update={'gaps': ('provider_page_not_verified',), 'complete': False})
    raw = raw_result(request(a, images, assets), a, images)
    if origin == 'model':
        raw['coverage']['gaps'] = ['provider_page_not_verified']
    d = validate(raw, a, images)
    rows = gaps_api().dossier_gap_index((d,))
    assert sum(r['validator_notice'] for r in rows) == 1
    colliding = [r for r in rows if 'provider_page_not_verified' in r['description'] and not r['validator_notice']]
    assert colliding and all(r['assessment_required'] for r in colliding)
    assert {r['origin'] for r in colliding} == {'model' if origin == 'model' else 'system'}
    assert d.complete_cache_key is None


def test_gap_ids_bind_entire_dossier_and_are_stable(assets):
    _, d = partial(assets)
    index = gaps_api().dossier_gap_index
    assert index((d,)) == index((reading.ArticleDossier.model_validate_json(d.model_dump_json()),))
    altered = d.model_copy(update={'coverage': d.coverage.model_copy(update={
        'gaps': ('model:p0: a different part unreadable', *d.coverage.gaps[1:])})})
    assert {r['gap_id'] for r in index((d,))}.isdisjoint(r['gap_id'] for r in index((altered,)))


def test_gap_order_change_invalidates_all_assessment_ids(assets):
    a = make_article(0)
    images = prepare(a, assets)
    raw = raw_result(request(a, images, assets), a, images)
    raw['coverage']['gaps'] = ['p0: first phrase unclear', 'p0: last phrase unclear']
    first = validate(raw, a, images)
    raw['coverage']['gaps'].reverse()
    second = validate(raw, a, images)
    packet = packet_for((a,), event=False)
    with pytest.raises(comparison.ComparisonError):
        check(accounted(packet, (first,)), packet, (second,))


def test_output_assessment_bound_is_checked_before_dispatch(assets):
    a = make_article(0)
    images = prepare(a, assets)
    raw = raw_result(request(a, images, assets), a, images)
    raw['coverage']['gaps'] = [f'p0: part {i} unreadable' for i in range(32)]
    d = validate(raw, a, images)
    targets = tuple(ResearchTarget(level='market', target_key=f'target-{i}') for i in range(33))
    with pytest.raises(ValueError, match='comparison_gap_bound'):
        gaps_api().check_gap_bound((d,), targets, None)
    assert gaps_api().check_gap_bound((d,), targets[:32], None)


def test_minimum_accounting_that_cannot_fit_result_limit_is_predispatch_failure(assets):
    a = make_article(0)
    images = prepare(a, assets)
    raw = raw_result(request(a, images, assets), a, images)
    raw['coverage']['gaps'] = [f'p0: part {i} unreadable' for i in range(32)]
    d = validate(raw, a, images)
    targets = tuple(ResearchTarget(level='market', target_key=f'target-{i}') for i in range(32))
    with pytest.raises(ValueError, match='comparison_gap_result_bound'):
        gaps_api().check_gap_bound((d,), targets, None, max_result_bytes=131072)


def test_a_does_not_accept_pre_origin_validator_identity(assets):
    from tests.test_sa_article_review_dossiers import GENERATION
    a = make_article(0)
    images = prepare(a, assets)
    with pytest.raises(reading.DossierError):
        reading.build_dossier_request(a, images, assets=assets, generation={**GENERATION, 'validator_version': '1'})


def test_5l_examples_do_not_turn_absent_facts_into_claims():
    from pathlib import Path
    path = Path(__file__).parents[1] / 'docs/maintenance/SA_ARTICLE_REVIEW_SEMANTIC_EXAMPLES_20261028.json'
    data = json.loads(path.read_text())
    cases = {r['case']: r for r in data['reading_gaps']}
    assert cases['unreadable_supplied_legend']['model_gaps']
    assert not cases['absent_period']['model_gaps'] and not cases['system_verification_notice']['model_gaps']
    assert not any(r['claim_about_missing_content'] for r in cases.values())
    assert {r['impact'] for r in data['partial_evidence']} == {'non_material', 'unresolved', None}


@pytest.mark.parametrize('fault', ['missing', 'duplicate', 'unknown_gap', 'other_article',
    'other_target', 'both_selectors', 'neither_selector', 'no_array', 'complete_assessment'])
def test_accounting_is_exact_not_free_text(assets, fault):
    a, d = partial(assets)
    packet = packet_for((a,), event=False)
    raw = accounted(packet, (d,))
    if fault == 'missing':
        raw['gap_assessments'] = []
    elif fault == 'duplicate':
        raw['gap_assessments'] *= 2
    elif fault == 'no_array':
        del raw['gap_assessments']
    elif fault == 'complete_assessment':
        a, d, _ = source(assets)
        packet = packet_for((a,), event=False)
    else:
        key, value = {'unknown_gap': ('gap_id', '0' * 64), 'other_article': ('article_id', 'other'),
            'other_target': ('target_key', 'OTHER'), 'both_selectors': ('event_id', '0' * 64),
            'neither_selector': ('target_key', None)}[fault]
        raw['gap_assessments'][0][key] = value
    with pytest.raises(comparison.ComparisonError):
        check(raw, packet, (d,))


@pytest.mark.parametrize('impact', ['material', 'unresolved'])
@pytest.mark.parametrize('outcome', ['relation', 'unrelated', 'negative', 'abstention'])
def test_material_or_unresolved_only_allows_abstention(assets, impact, outcome):
    a, d = partial(assets)
    packet = packet_for((a,), event=False)
    raw = accounted(packet, (d,))
    if outcome == 'unrelated':
        raw['relations'] = [relation(d, packet.scope.targets[0], kind='unrelated')]
    elif outcome == 'negative':
        fields = comparison.NegativeStockDecision.model_fields
        raw['negative_stock_decisions'] = [{k: v for k, v in raw['relations'][0].items() if k in fields}]
        raw['relations'] = []
    elif outcome == 'abstention':
        abstain(raw, packet, d)
    add_accounting(raw, (d,), impact)
    if outcome == 'abstention':
        assert check(raw, packet, (d,)).abstentions
    else:
        with pytest.raises(comparison.ComparisonError):
            check(raw, packet, (d,))


@pytest.mark.parametrize('impact', ['material', 'unresolved'])
def test_unresolved_rival_cannot_be_hidden_by_complete_selected_article(assets, impact):
    a, d, _ = source(assets)
    b, rival = partial(assets, aid='a2')
    packet = packet_for((a, b))
    raw = accounted(packet, (d, rival))
    raw['gap_assessments'][0]['impact'] = impact
    with pytest.raises(comparison.ComparisonError):
        check(raw, packet, (d, rival))
    raw['event_choice']['alternatives'][1]['assessment'] = 'insufficient'
    recorded = check(raw, packet, (d, rival))
    assert recorded.event_choice.selected_article_id == d.article_id
    assert recorded.event_outcome == 'exception'
    assert all(r.eligibility.action == 'none' for r in recorded.relations)
    raw['event_choice']['selected_article_id'] = None
    checked = check(raw, packet, (d, rival))
    assert checked.event_outcome == 'exception'
    assert all(r.eligibility.action == 'none' for r in checked.relations)


def test_two_targets_may_have_different_impacts(assets):
    a, d = partial(assets)
    targets = tuple(ResearchTarget(level='sector', target_key=k) for k in ('sector-one', 'sector-two'))
    packet = packet_for((a,), event=False, targets=targets)
    raw = accounted(packet, (d,))
    raw['relations'] = [relation(d, targets[0], kind='background')]
    raw['abstentions'] = [dict(article_id=d.article_id, target=targets[1].model_dump(mode='json'),
        reason_code='key_evidence_missing', reason='This target depends on the unreadable part.',
        missing_evidence='p0 unreadable section', evidence=[])]
    add_accounting(raw, (d,))
    next(r for r in raw['gap_assessments'] if r['target_key'] == 'sector-two')['impact'] = 'unresolved'
    checked = check(raw, packet, (d,))
    assert checked.relations[0].eligibility.outcome == 'auto_eligible' and checked.abstentions


def test_ambiguous_existing_target_key_is_rejected_before_dispatch(assets):
    a, d, _ = source(assets)
    targets = tuple(ResearchTarget(level=level, target_key='shared') for level in ('sector', 'market'))
    packet = packet_for((a,), event=False, targets=targets)
    with pytest.raises(comparison.ComparisonError):
        build(packet, (d,), assets)


@pytest.mark.parametrize('adapter', ['anthropic_api', 'claude', 'chatgpt', 'openai_api'])
def test_new_required_array_stays_within_wire_budgets(adapter):
    schema = comparison.ComparisonResult.model_json_schema()
    assert 'gap_assessments' in schema['required']
    wire = provider_schema(schema, adapter=adapter, stage='comparison')
    counts = schema_complexity(wire)['expanded']
    if adapter in {'anthropic_api', 'claude'}:
        assert counts['unions'] <= 16 and counts['optional_properties'] <= 24
    else:
        assert counts['object_properties'] <= 5000 and counts['max_nesting_depth'] <= 10
    assert 'GapAssessment' in wire['$defs']


def test_5l_versions_and_reading_field_boundaries():
    from src.sa.article_review_wire_schema import WIRE_SCHEMA_VERSION
    assert (reading.PROMPT_VERSION, reading.SCHEMA_VERSION, reading.VALIDATOR_VERSION) == ('8', '2', '6')
    assert (comparison.PROMPT_VERSION, comparison.SCHEMA_VERSION, comparison.VALIDATOR_VERSION) == ('16', '5', '14')
    assert WIRE_SCHEMA_VERSION == '8'
    assert 'genuinely missing information in coverage.gaps' not in reading.SYSTEM_PROMPT
    assert 'paragraph or image ref' in reading.SYSTEM_PROMPT
    assert 'gap_assessments' in comparison.SYSTEM_PROMPT
    assert 'Low relevance is not low confidence.' in comparison.SYSTEM_PROMPT
