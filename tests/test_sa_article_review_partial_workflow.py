"""Real journals, owner revalidation and readers retain partial-evidence authority."""

import asyncio
import json

import pytest

from src.sa import article_review_executor as execution
from src.sa import article_review_reader as reader
from src.sa.article_review_dossiers import validate_dossier
from tests.test_sa_article_review_executor import batch_case, setup
from tests.test_sa_article_review_partial_evidence import add_accounting
from tests.test_sa_article_review_store import AT


def partial_transport(fake, monkeypatch):
    original = fake.run
    async def run(*, route, request):
        response = await original(route=route, request=request)
        raw = response.raw_value
        if request['stage'] == 'dossier':
            aid = raw['article_id']
            raw['coverage']['gaps'] = ['p0: part of the supplied paragraph is unreadable']
            article = next(a for a in fake.packet.articles if a.article_id == aid)
            fake.dossiers[aid] = validate_dossier(raw, article=article, images=fake.images[aid],
                                                 generation=request['generation'])
        else:
            add_accounting(raw, tuple(fake.dossiers.values()))
        return response.model_copy(update={'raw_json': json.dumps(raw)})
    monkeypatch.setattr(fake, 'run', run)


def test_partial_executor_round_trip_and_owner_revalidation(batch_case, monkeypatch):
    executor, fake, bid = setup(batch_case)
    monkeypatch.setenv('ARKSCOPE_ARTICLE_REVIEW_DIR', str(batch_case[1].assets.root.parent))
    partial_transport(fake, monkeypatch)
    report = asyncio.run(executor.run(bid))
    assert fake.calls == ['dossier'] * 3 + ['comparison'], report
    assert report['state'] == 'completed' and len(report['receipts']) == 1, report
    conn, store = batch_case[:2]
    assert conn.execute('SELECT COUNT(*) FROM sa_article_review_dossiers').fetchone()[0] == 0
    output = json.loads(conn.execute('SELECT output_json FROM sa_article_review_decisions').fetchone()[0])
    decision = output['validated_decision']
    assert decision['gap_assessments'] and all(g['impact'] == 'non_material' for g in decision['gap_assessments'])
    did = conn.execute('SELECT decision_id FROM sa_article_review_decisions').fetchone()[0]
    with store._connection() as reading_conn:
        rows, semantic, _ = reader._Evidence(reading_conn, assets=store.assets).evidence(did)
    gaps = [r for r in rows if r['kind'] == 'dossier_gap']
    assessments = [r for r in rows if r['kind'] == 'gap_assessment']
    assert gaps and len(assessments) == len(decision['gap_assessments'])
    assert {r['gap_id'] for r in assessments} <= {r['gap_id'] for r in gaps}
    assert semantic['output']['validated_decision']['gap_assessments'] == decision['gap_assessments']
    page = reader.read_review_evidence(store.db_path, decision_id=did, limit=2, text_limit=30)
    public_gaps = []
    while True:
        assert page['status'] == 'ok', page
        public_gaps.extend(r for r in page['rows'] if r['kind'] in {'dossier_gap', 'gap_assessment'})
        if not page['pagination']['has_more']:
            break
        page = reader.read_review_evidence(store.db_path, decision_id=did, limit=2, text_limit=30,
            offset=page['pagination']['next_offset'], snapshot_id=page['snapshot_id'])
    assert len(public_gaps) == len(gaps) + len(assessments)
    assert all('text_pagination' in r and len(r['text']) <= 30 for r in public_gaps)
    assert asyncio.run(executor.run(bid)) == report and len(fake.calls) == 4


@pytest.mark.parametrize('when', ['after_durable_response', 'after_checkpoint'])
def test_partial_resume_keeps_response_without_complete_cache_or_redispatch(batch_case, monkeypatch, when):
    executor, fake, bid = setup(batch_case)
    partial_transport(fake, monkeypatch)
    original = execution._change
    crashed = False
    def crash(store, batch, now, transform, **kwargs):
        nonlocal crashed
        if transform.__name__ == 'validated' and not crashed:
            crashed = True
            if when == 'after_checkpoint':
                original(store, batch, now, transform, **kwargs)
            raise RuntimeError('fixture interruption after retained partial A')
        return original(store, batch, now, transform, **kwargs)
    monkeypatch.setattr(execution, '_change', crash)
    with pytest.raises(RuntimeError, match='fixture interruption'):
        asyncio.run(executor.run(bid))
    assert len(fake.calls) == 1
    monkeypatch.setattr(execution, '_change', original)
    executor.resume(bid, request_id='resume-partial')
    report = asyncio.run(executor.run(bid))
    assert report['state'] == 'completed', report
    assert fake.calls == ['dossier'] * 3 + ['comparison']
    assert batch_case[0].execute('SELECT COUNT(*) FROM sa_article_review_dossiers').fetchone()[0] == 0


def test_apply_rejects_dropped_assessment_even_with_rehashed_raw_result(batch_case, monkeypatch):
    from src.sa import article_relationship_owner as owner
    executor, fake, bid = setup(batch_case)
    partial_transport(fake, monkeypatch)
    validate = owner.validate_comparison
    called = []
    def tampered(raw, **kwargs):
        called.append(True)
        assert raw['gap_assessments']
        raw = {**raw, 'gap_assessments': raw['gap_assessments'][1:]}
        return validate(raw, **kwargs)
    monkeypatch.setattr(owner, 'validate_comparison', tampered)
    report = asyncio.run(executor.run(bid))
    assert called and not report['receipts']
    assert not batch_case[0].execute('SELECT 1 FROM sa_article_link_provenance').fetchall()


def test_resume_does_not_silently_accept_changed_partial_dossier(batch_case, monkeypatch):
    executor, fake, bid = setup(batch_case)
    partial_transport(fake, monkeypatch)
    original = execution._change
    def crash(store, batch, now, transform, **kwargs):
        result = original(store, batch, now, transform, **kwargs)
        if transform.__name__ == 'validated':
            raise RuntimeError('retained')
        return result
    monkeypatch.setattr(execution, '_change', crash)
    with pytest.raises(RuntimeError):
        asyncio.run(executor.run(bid))
    monkeypatch.setattr(execution, '_change', original)
    executor.resume(bid, request_id='resume-corrupt-partial')
    read_blob = executor.assets.read_blob
    step = next(v for k, v in execution.execution_state(batch_case[1], bid)['steps'].items()
                if k.startswith('dossier:') and v.get('output_sha256'))
    def corrupt(digest):
        value = read_blob(digest)
        if digest == step['output_sha256']:
            return value.replace(b'unreadable', b'changed--')
        return value
    monkeypatch.setattr(executor.assets, 'read_blob', corrupt)
    with pytest.raises(ValueError):
        asyncio.run(executor.run(bid))
    assert fake.calls == ['dossier']
