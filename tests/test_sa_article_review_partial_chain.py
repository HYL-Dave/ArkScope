"""Real A -> retained partial dossier -> B through the trial admission and ledger."""

import asyncio
from copy import deepcopy
import json

import pytest

from src.sa.article_review_assets import ReviewAssets, resolve_review_root
from src.sa.article_review_budget import token_reservation
from src.sa.article_review_route import _oauth_revision
from tests.test_sa_article_review_trial_entry import setup_trial, runner
from tests.test_sa_article_review_trial_probe import answer
from tests.test_sa_article_review_trial_pixel_flow import comparison_raw
from tests.test_sa_article_review_trial_probe_flow import ADAPTERS, selected
from tools.dev.sa_review_trial import contracts, controller, probe, stages, synthetic
from tools.dev.sa_review_trial.ledger import TrialLedger
from tools.dev.sa_review_trial.refresh import TrialGuardViolation


def configured_chain(tmp_path, scenario):
    seed = tmp_path / 'seed'
    seed.mkdir()
    _, _, previous, _, contexts, _ = setup_trial(seed)
    raw = previous.model_dump(mode='json')
    assets = ReviewAssets(resolve_review_root(profile_id='synthetic', override=tmp_path / 'assets'), 'synthetic')
    prepared = {}
    for row in raw['rows']:
        pair = row['receipt']['pairing']
        if pair['adapter'] == 'chatgpt':
            from tests.test_sa_article_review_chatgpt import Tokens
            tokens = Tokens()
            contexts[row['id']]['token_store'] = tokens
            pair['auth_revision'] = _oauth_revision(pair['credential_id'], pair['auth_mode'], tokens.record)
        row['receipt']['limits']['max_pixels_per_image'] = 262144
        ctx = contexts[row['id']]
        route = controller.resolve_pair(contracts.PairPlan.model_validate_json(json.dumps(row)),
            credential_store=ctx['credential_store'], token_store=ctx['token_store'])
        inputs = synthetic.prepare_inputs(route, assets=assets, max_output_tokens=8192)
        if scenario in {'system', 'both'}:
            fixed = probe.prepare_templates(assets=assets)['B']
            inputs['A'].update(article=fixed['fixed_dossier']['inputs']['article'],
                               images=fixed['fixed_dossier']['inputs']['images'])
            inputs['B']['packet'] = fixed['packet']
        if scenario == 'budget':
            reservation = token_reservation(route, max_output_tokens=8192,
                claude_price_basis=contracts.PairPlan.model_validate_json(json.dumps(row)).claude_price_basis)
            row.update(input_tokens=reservation.input_tokens, output_tokens=reservation.output_tokens)
        row['stages'] = [s.model_dump(mode='json') for s in synthetic.stage_plans(inputs)]
        prepared[row['id']] = inputs
    ledger = TrialLedger.create(tmp_path / 'ledger')
    raw.update(ledger_instance_id=ledger.read()['instance_id'], frozen_code=contracts.code_identity().model_dump())
    auth = contracts.restore_authorization(raw)
    approval = contracts.TrialApproval(authorization_sha256=contracts.value_digest(raw),
        approval_reference=auth.approval_reference, phase='synthetic')
    controller.issue(ledger, authorization=auth, approval=approval, now=2.0)
    return auth, ledger, contexts, prepared


def boundary(monkeypatch, ledger, auth, inputs, adapter, scenario):
    calls = []
    async def run(self, *, route, request):
        route._dispatch_admission.check(route, request)
        if adapter == 'chatgpt':
            from src.auth_drivers.chatgpt_official_transport import require_current_registration
            record = route.binding.token_store.load(provider='openai', auth_mode='chatgpt_oauth',
                                                   credential_id=route.provenance.credential_id)
            require_current_registration(record, route.binding.token_store, route.provenance.credential_id)
        row = next(r for r in auth.rows if r.receipt.pairing == route.provenance)
        sid = 'A' if request['stage'] == 'dossier' else 'B'
        calls.append((row.id, sid))
        response = answer(route, inputs[row.id]['A'])
        raw = response.raw_value
        if sid == 'A':
            if scenario in {'model', 'both'}:
                raw['coverage']['gaps'] = ['p0: last phrase cannot be understood']
            elif scenario == 'invalid_a':
                raw['coverage']['paragraph_ids'] = ['unknown']
            elif scenario == 'missing_raster':
                raw['claims'][0]['evidence'][0]['blob_sha256'] = '0' * 64
        else:
            saved = ledger.read()['grants'][auth.id]['attempts'][row.id + '/A']['evidence']['value']
            payload = json.loads(request['content'][0]['text'])
            assert payload['dossiers'] == [{k: v for k, v in saved.items() if k != 'provenance'}]
            assert payload['dossier_gaps']
            raw = comparison_raw(inputs[row.id]['B'], saved)
        usage = response.usage.model_copy(update={'input_tokens': None if scenario == 'budget' else 10,
                                                  'output_tokens': None if scenario == 'budget' else 5})
        return response.model_copy(update={'raw_json': json.dumps(raw), 'usage': usage})
    monkeypatch.setattr(controller._transport(adapter), 'run', run)
    return calls


def execute(run, row, sid, inputs):
    return asyncio.run(run.run_stage(row.id, sid, inputs=inputs[row.id][sid],
        build=synthetic.build_request, validate=synthetic.validate_result))


@pytest.mark.parametrize('adapter', ADAPTERS)
@pytest.mark.parametrize('scenario', ['complete', 'system', 'model', 'both'])
def test_live_dependency_with_all_origins_and_next_row(tmp_path, monkeypatch, adapter, scenario):
    auth, ledger, contexts, inputs = configured_chain(tmp_path, scenario)
    rows = [r for r in auth.rows if r.receipt.pairing.adapter == adapter]
    calls = boundary(monkeypatch, ledger, auth, inputs, adapter, scenario)
    with runner(ledger, contexts, row=rows[0].id) as run:
        for row in rows:
            a = execute(run, row, 'A', inputs)
            assert a and a.value['coverage']['retained_complete'] == (scenario == 'complete')
            b = execute(run, row, 'B', inputs)
            assert b and b.value['abstentions']
            assert bool(b.value['gap_assessments']) == (scenario != 'complete')
    assert calls == [(r.id, sid) for r in rows for sid in ('A', 'B')]
    report = controller.matrix_report(auth, ledger.read()['grants'][auth.id]['attempts'])
    for row in report:
        if row['adapter'] == adapter and row['approved']:
            assert row['b_gap_accounting']['status'] == 'validated'
            assert row['model_gap_count'] == (1 if scenario in {'model', 'both'} else 0)


@pytest.mark.parametrize('adapter', ADAPTERS)
@pytest.mark.parametrize('scenario', ['invalid_a', 'missing_raster', 'assembly', 'budget', 'audit'])
def test_partial_chain_keeps_existing_fail_closed_boundaries(tmp_path, monkeypatch, adapter, scenario):
    auth, ledger, contexts, inputs = configured_chain(tmp_path, scenario)
    row = selected(auth, adapter)
    calls = boundary(monkeypatch, ledger, auth, inputs, adapter, scenario)
    with runner(ledger, contexts, row=row.id) as run:
        a = execute(run, row, 'A', inputs)
        if scenario in {'invalid_a', 'missing_raster'}:
            assert a is None
            code = 'trial_dependency_unavailable'
        elif scenario == 'assembly':
            def broken(*args, **kwargs):
                raise ValueError('unrelated_assembly_error')
            monkeypatch.setattr(stages, 'build_comparison_request', broken)
            code = 'unrelated_assembly_error'
        elif scenario == 'audit':
            with pytest.raises(TrialGuardViolation, match='trial_settings_write_forbidden'):
                run.block_settings_write()
            code = 'trial_closed'
        else:
            code = 'trial_budget_paused'
        with pytest.raises(ValueError, match=code):
            execute(run, row, 'B', inputs)
    assert calls == [(row.id, 'A')]
    assert row.id + '/B' not in ledger.read()['grants'][auth.id]['attempts']
