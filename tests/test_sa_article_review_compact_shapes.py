"""Question-specific fields and legal source fixtures, not synthetic authority."""

import json
from datetime import datetime, timezone

import pytest

from src.sa import article_review_evidence as evidence
from src.sa.article_review_batches import comparison_units
from src.sa.article_review_fingerprints import _project
from src.sa.article_review_wire_schema import transform_schema, schema_complexity
from tests.sa_article_review_fixtures import create_review_case, read_snapshot
from tests.sa_holding_period_fixtures import pick
from tests.test_sa_article_review_evidence import scope_for, freeze
from tests.test_sa_article_review_compact import assets, case, codec, unit
from tests.test_sa_article_review_synthetic_events import prepared


def test_event_plus_independent_market_is_produced_by_formal_freeze(tmp_path):
    root = tmp_path / 'local'
    root.mkdir()
    _, inputs, _ = prepared(root)
    synthetic = evidence.FrozenReviewInput.model_validate_json(json.dumps(inputs['B']['packet']))
    article = synthetic.articles[0]
    assert article.ticker is None and article.list_ticker is None and article.detail_ticker is None
    path = tmp_path / 'source.db'
    writer, projection = create_review_case(path, candidate_count=1,
        observed_at=datetime(2026, 10, 25, tzinfo=timezone.utc), holding_rows=(
        pick(70, 'SYNTHETIC', '2026-10-24'),))
    writer.execute('UPDATE sa_articles SET title=?,body_markdown=?,list_ticker=NULL,'
                   'detail_ticker=NULL,published_date=?',
                   (article.title, article.body, '2026-01-01'))
    writer.commit()
    market = evidence.ResearchTarget(level='market', target_key='industrial-activity')
    scope = scope_for(evidence, projection, targets=(market,), event_keys=(evidence.EventKey(
        lineage_id=70, period_id=next(iter(projection.periods)), role='entry',
        event_anchor_date='2026-10-24'),))
    with read_snapshot(path) as conn:
        outside = freeze(evidence, conn, scope)
    assert outside.events[0].candidate_count == 0
    writer.execute('UPDATE sa_articles SET published_date=?', (article.publication_value,))
    writer.commit()
    writer.close()
    with read_snapshot(path) as conn:
        packet = freeze(evidence, conn, scope)
    units = comparison_units(packet)
    projected, articles = _project(packet, units[0])
    assert len(units) == 1 and projected['kind'] == 'event' and len(articles) == 1
    assert {r['level'] for r in projected['targets']} == {'market', 'stock'}
    assert packet.events[0].canonical_article_ids == synthetic.events[0].canonical_article_ids == ()
    assert articles[0].list_ticker is None and articles[0].detail_ticker is None
    other, selected = _project(synthetic, comparison_units(synthetic)[0])
    assert {r['level'] for r in other['targets']} == {r['level'] for r in projected['targets']}
    assert len(selected) == len(articles) == synthetic.events[0].candidate_count
    assert not synthetic.scope.article_ids and not packet.scope.article_ids


@pytest.mark.parametrize('name', ['Mixed', 'General', 'Transaction'])
@pytest.mark.parametrize('family', ['openai_strict', 'anthropic_strict'])
def test_every_candidate_format_fits_published_complexity_guards(name, family):
    model = getattr(codec(), name)
    wire = transform_schema(model.model_json_schema(), family=family)
    counts = schema_complexity(wire)['expanded']
    assert counts['unions'] <= 16 and counts['optional_properties'] <= 24
    if name == 'General':
        assert not {'selected_article_id', 'alternatives', 'event_choice', 'event_gap_assessments'} & wire['properties'].keys()
    if name != 'Mixed':
        other = wire['$defs']['SingleContextRelation' if name == 'General' else 'ContextRelation']['properties']
        assert not {'role', 'subtype', 'role_claim_ids', 'event_id', 'negative_stock_decisions'} & other.keys()


@pytest.mark.parametrize('text', ['{"coverage":[],"coverage":[]}', '{"coverage":NaN}'])
def test_duplicate_keys_and_nonfinite_json_rejected(assets, text):
    packet, dossiers, _ = case(assets)
    with pytest.raises(ValueError):
        codec().decode(text, packet=packet, unit_id=unit(packet), dossiers=dossiers)


def test_general_unit_keeps_claim_inventory_host_owned(assets):
    packet, dossiers, raw = case(assets, gap=True)
    api = codec()
    kwargs = dict(packet=packet, unit_id=unit(packet), dossiers=dossiers)
    value = api.encode(raw, **kwargs)
    assert 'article_id' not in json.dumps(api.General.model_json_schema())
    assert 'coverage' not in value and 'input_claim_inventory' not in value
    assert api.decode(value, **kwargs) == raw
    value['coverage'] = []
    with pytest.raises(ValueError):
        api.decode(value, **kwargs)


@pytest.mark.parametrize('kind', ['mixed', 'by_type'])
def test_gap_identity_already_determines_its_article(assets, kind):
    packet, dossiers, raw = case(assets, event=True, gap=True)
    api = codec()
    kwargs = dict(packet=packet, unit_id=unit(packet), dossiers=dossiers, kind=kind)
    value = api.encode(raw, **kwargs)
    groups = ('gap_assessments',) if kind == 'mixed' else ('target_gap_assessments', 'event_gap_assessments')
    assert all('article_id' not in row for group in groups for row in value[group])
    assert api.decode(value, **kwargs) == raw
