"""Native gap feedback survives actual executor/store/reader/HTTP boundaries."""

import asyncio
import json

import pytest

from src.sa.article_review_completion import completion_feedback
from src.sa.article_review_completion_reader import read_completion
from src.sa.article_review_decisions import validate_comparison, ComparisonError
from src.sa.article_review_dossiers import validate_dossier
from tests.test_sa_article_review_executor import setup, batch_case, private_config, policy
from tests.test_sa_article_review_partial_evidence import add_accounting
from tests.test_sa_article_review_routes import client_for, HEADERS


def test_native_gap_issues_through_app_and_http(batch_case):
    executor, fake, bid = setup(batch_case, selected_policy=policy(completion={'version': '1', 'max_repairs': 2}))
    original, expected = fake.run, []

    async def run(**kwargs):
        response = await original(**kwargs)
        raw, request = response.raw_value, kwargs['request']
        payload = json.loads(request['content'][0]['text'])
        if request['stage'] == 'dossier':
            aid = payload['article']['article_id']
            article = next(a for a in fake.packet.articles if a.article_id == aid)
            raw['coverage']['gaps'] = ['A synthetic optional section was not captured.']
            fake.dossiers[aid] = validate_dossier(raw, article=article, images=fake.images[aid],
                                                 generation=request['generation'])
        else:
            dossiers = tuple(fake.dossiers[a['article_id']] for a in payload['dossiers'])
            raw['relations'] = []
            add_accounting(raw, dossiers, 'material' if request['completion']['round'] == 0 else 'non_material')
            if request['completion']['round'] == 0:
                with pytest.raises(ComparisonError) as caught:
                    validate_comparison(raw, packet=fake.packet, unit_id=payload['context']['event']['event_id'],
                                        dossiers=dossiers)
                assert caught.value.reason_code == 'comparison_gap_material'
                expected.append(completion_feedback(response, caught.value).model_dump(mode='json'))
        return response.model_copy(update={'raw_json': json.dumps(raw), 'visible_output': json.dumps(raw)})

    fake.run = run
    state = asyncio.run(executor.run(bid))
    assert state['state'] == 'completed', state
    step = next(value for key, value in state['steps'].items() if key.startswith('comparison:'))
    assert len(step['completion_rounds']) == 2
    assert expected[0]['locations'] == ['gap_assessments']
    assert len(expected[0]['issues']) == 3
    assert {issue['location'] for issue in expected[0]['issues']} == {'event_gap_assessments'}
    args = dict(batch_id=bid, unit_id=step['unit_id'], round=0, assets=executor.assets)
    page = read_completion(executor.store.db_path, **args)
    assert page['feedback'] == expected[0]
    before = len(fake.calls)
    with client_for(batch_case) as (client, _, idle):
        response = client.get(f'/sa/article-review/batches/{bid}/completion/{step["unit_id"]}/0', headers=HEADERS)
        assert response.status_code == 200 and response.json()['status'] == 'ok', response.text
        assert response.json()['feedback'] == expected[0]
        assert 'transport_archive' not in response.text and 'raw_chunk' not in response.text
        assert not idle.calls
    assert len(fake.calls) == before
