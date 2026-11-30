"""Actual trial stage dependencies and a genuinely unavailable probe image."""

import asyncio
from copy import deepcopy
import json

import pytest

from src.sa.article_review_dossiers import validate_dossier
from tests.test_sa_article_review_trial_entry import runner
from tests.test_sa_article_review_trial_minimal_probe import prepared
from tests.test_sa_article_review_trial_probe_flow import (
    ADAPTERS, configured, selected, fake_boundary, execute,
)
from tools.dev.sa_review_trial import controller, probe, stages


def test_fixed_probe_gap_is_real_and_b_is_hash_bound(tmp_path):
    route, inputs, original = prepared(tmp_path)
    assert inputs['A']['article'] == original['A']['article']
    fixed = inputs['B']['fixed_dossier']
    article, images = stages._reading(fixed['inputs'])
    assert len(article.images) == 2 and len(images.image_versions) == 1
    assert images.images[1].failure_code == 'image_unavailable'
    assert images.images[1].blob_sha256 is None
    d = validate_dossier(fixed['raw'], article=article, images=images, generation=fixed['inputs']['generation'])
    assert not d.coverage.retained_complete and d.complete_cache_key is None
    assert d.model_dump(mode='json') == fixed['value']
    request = probe.build_request(route, inputs['B'], {})
    gaps = json.loads(request['content'][0]['text'])['dossier_gaps']
    assert any(g['assessment_required'] and 'r1' in g['description'] for g in gaps)
    assert all(not g['assessment_required'] for g in gaps if g['validator_notice'])


@pytest.mark.parametrize('adapter', ADAPTERS)
def test_probe_reports_accounting_for_every_channel(tmp_path, monkeypatch, adapter):
    auth, ledger, contexts, prepared_inputs = configured(tmp_path)
    row = selected(auth, adapter)
    inputs = prepared_inputs[row.id]
    calls = fake_boundary(monkeypatch, ledger, auth, row, inputs)
    with runner(ledger, contexts, row=row.id) as run:
        assert execute(run, row, 'A', inputs)
        assert execute(run, row, 'B', inputs)
    assert len(calls) == 2
    attempts = ledger.read()['grants'][auth.id]['attempts']
    report = next(r for r in controller.matrix_report(auth, attempts) if r['row_id'] == row.id)
    assert report['a_evidence_mode'] == 'complete' and report['model_gap_count'] == 0
    accounting = report['b_gap_accounting']
    assert accounting['status'] == 'validated' and accounting['assessable_gaps'] > 0
    assert accounting['assessments_received'] == len(report['gap_assessments']) > 0
    assert attempts[row.id + '/B']['gap_accounting'] == accounting


@pytest.mark.parametrize('adapter', ADAPTERS)
def test_missing_one_probe_assessment_fails_whole_b_without_retry(tmp_path, monkeypatch, adapter):
    from tests.test_sa_article_review_trial_probe import answer
    from tests.test_sa_article_review_trial_pixel_flow import comparison_raw
    auth, ledger, contexts, prepared_inputs = configured(tmp_path)
    row = selected(auth, adapter)
    inputs = prepared_inputs[row.id]
    calls = []
    async def run(self, *, route, request):
        calls.append(request)
        route._dispatch_admission.check(route, request)
        if adapter == 'chatgpt':
            from src.auth_drivers.chatgpt_official_transport import require_current_registration
            record = route.binding.token_store.load(provider='openai', auth_mode='chatgpt_oauth',
                                                   credential_id=route.provenance.credential_id)
            require_current_registration(record, route.binding.token_store, route.provenance.credential_id)
        raw = comparison_raw(inputs['B'], inputs['B']['fixed_dossier']['value'])
        assert raw['gap_assessments']
        raw['gap_assessments'].pop()
        response = answer(route, inputs['A'])
        return response.model_copy(update={'raw_json': json.dumps(raw)})
    monkeypatch.setattr(controller._transport(adapter), 'run', run)
    with runner(ledger, contexts, row=row.id) as run:
        assert execute(run, row, 'B', inputs) is None
        with pytest.raises(ValueError, match='trial_attempt_consumed'):
            execute(run, row, 'B', inputs)
    assert len(calls) == 1
    attempts = ledger.read()['grants'][auth.id]['attempts']
    report = next(r for r in controller.matrix_report(auth, attempts) if r['row_id'] == row.id)
    assert report['b_result']['status'] == 'failed'
    assert report['b_gap_accounting']['status'] == 'invalid'
    assert report['gap_assessments'] == []
