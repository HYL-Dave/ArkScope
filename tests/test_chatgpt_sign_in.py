"""Official login ownership exercised with real loopback and disposable stores."""

from dataclasses import replace
from datetime import timedelta
import json
import threading
import time
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import jwt
import pytest

from src.auth_drivers.chatgpt_oauth_login import ChatGPTOAuthLoginError, refresh_if_needed
from src.auth_drivers.oauth_status import OAuthObservationStore, project_oauth_lifecycle
from src.auth_drivers.token_store import PlaintextTokenStore, StoredTokenRecord
from src.model_credentials import CredentialStore
from tests.test_chatgpt_registration import CLIENT_ID, NOW, SCOPES, client, exchange, issuer


@pytest.fixture
def stores(tmp_path):
    return (CredentialStore(tmp_path / 'profile.db'), PlaintextTokenStore(tmp_path / 'tokens.json'),
            OAuthObservationStore(tmp_path / 'profile.db'))


@pytest.fixture
def manager(stores, issuer, tmp_path):
    from src.auth_drivers.chatgpt_sign_in import OfficialOAuthLoginManager
    manager = OfficialOAuthLoginManager(credential_store=stores[0], token_store=stores[1],
        observation_store=stores[2], client=client(issuer), host_path=tmp_path / 'host.json',
        clock=lambda: NOW, timeout=3)
    yield manager
    for state in list(manager._results):
        manager.cancel_login(state)
        manager._drop_server(state)


def response(issuer, **claims):
    return dict(access_token='test-access', refresh_token='test-refresh', token_type='Bearer',
                id_token=issuer['token'](**claims), expires_in=3600, scope=SCOPES)


def begin(manager, issuer, **kwargs):
    started = manager.begin(**kwargs)
    params = parse_qs(urlsplit(started['auth_url']).query)
    issuer['replies']['token'] = response(issuer, nonce=params['nonce'][0])
    return started, params


def callback(started, params, **overrides):
    values = dict(code='test-code', state=started['state'], client_id=CLIENT_ID)
    values.update(overrides)
    return httpx.get(params['redirect_uri'][0], params=values, timeout=2, trust_env=False)


def settled(manager, state):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        result = manager.status(state)
        if result['status'] != 'pending':
            return result
        time.sleep(.01)
    pytest.fail('login did not settle within its bounded test deadline')


def save(stores, record):
    row = stores[0].add_oauth_credential(provider='openai', auth_mode='chatgpt_oauth',
                                        alias='Account', make_active=False)
    cid = f'local:{row.id}'
    stores[1].save(provider='openai', auth_mode='chatgpt_oauth', credential_id=cid, record=record)
    return cid


def load(stores, cid):
    return stores[1].load(provider='openai', auth_mode='chatgpt_oauth', credential_id=cid)


def test_real_loopback_persists_verified_account_without_activation(manager, issuer, stores):
    started, params = begin(manager, issuer)
    assert params['redirect_uri'][0].startswith('http://127.0.0.1:')
    assert params['client_id'] == ['dynamic_agent_client']
    assert started['manual_code_supported'] is False
    assert callback(started, params).status_code == 200
    result = settled(manager, started['state'])
    assert result['status'] == 'success'
    cid = result['credential']['credential_id']
    assert result['credential']['id'] == cid
    assert result['credential']['oauth_protocol'] == 'siwc_v1'
    assert result['credential']['active'] is False
    record = load(stores, cid)
    assert record.metadata['client_id'] == CLIENT_ID
    assert record.metadata['subject'] == 'test-subject'
    assert not stores[0].get(cid).active
    assert all(value not in json.dumps(result) for value in
               (record.access_token, record.refresh_token, record.metadata['id_token']))


@pytest.mark.parametrize('bad', [{'state': 'foreign'}, {'client_id': ''}, {'code': ''}])
def test_bad_callback_does_not_consume_expected_login(manager, issuer, bad):
    started, params = begin(manager, issuer)
    assert callback(started, params, **bad).status_code == 400
    assert manager.status(started['state'])['status'] == 'pending'
    assert callback(started, params).status_code == 200
    assert settled(manager, started['state'])['status'] == 'success'


def test_duplicate_callback_fields_are_rejected(manager, issuer):
    started, params = begin(manager, issuer)
    query = urlencode(dict(code='test-code', state=started['state'], client_id=CLIENT_ID))
    reply = httpx.get(params['redirect_uri'][0] + '?' + query + '&client_id=attacker',
                      timeout=2, trust_env=False)
    assert reply.status_code == 400
    assert callback(started, params).status_code == 200
    assert settled(manager, started['state'])['status'] == 'success'


@pytest.mark.parametrize(('case', 'status', 'message'), [
    ('received', 200, 'Callback received. Sign-in is not confirmed yet.'),
    ('rejected', 400, 'Sign-in callback was rejected.'),
    ('declined', 200, 'Authorization was declined.'),
    ('wrong_path', 404, 'Invalid sign-in callback address.'),
    ('cancelled', 410, 'This sign-in callback is no longer accepting responses.'),
    ('replayed', 410, 'This sign-in callback is no longer accepting responses.'),
])
def test_official_callback_page_distinguishes_receipt_from_success(case, status, message):
    from src.auth_drivers.chatgpt_sign_in import OfficialLoopbackCallbackServer

    server = OfficialLoopbackCallbackServer('test-state')
    server.start()
    try:
        path = '/wrong-path' if case == 'wrong_path' else '/auth/callback'
        values = dict(code='private-test-code', state='test-state', client_id=CLIENT_ID)
        if case == 'rejected':
            values['state'] = 'private-wrong-state'
        elif case == 'declined':
            values = dict(state='test-state', error='private-provider-error')
        elif case == 'cancelled':
            server.cancel()
        elif case == 'replayed':
            first = httpx.get(f'http://127.0.0.1:{server.port}{path}', params=values,
                              timeout=2, trust_env=False)
            assert first.status_code == 200
            captured = (server._code, server._state, server._client_id)
            values.update(code='private-replayed-code', client_id='private-other-client')
        reply = httpx.get(f'http://127.0.0.1:{server.port}{path}', params=values,
                          timeout=2, trust_env=False)
        assert reply.status_code == status
        assert reply.text == message + ' Return to ArkScope to check sign-in status.'
        assert reply.headers['cache-control'] == 'no-store'
        assert reply.headers['referrer-policy'] == 'no-referrer'
        assert all(value not in reply.text for value in values.values())
        assert server._event.is_set() is (case not in {'rejected', 'wrong_path'})
        if case == 'replayed':
            assert (server._code, server._state, server._client_id) == captured
    finally:
        server.close()


def test_official_relogin_reuses_mapping_without_exporting_id_token(manager, issuer, stores):
    cid = save(stores, exchange(issuer))
    started, params = begin(manager, issuer, relogin_credential_id=cid)
    assert params['client_id'] == [CLIENT_ID]
    assert 'id_token_hint' not in params
    assert callback(started, params).status_code == 200
    assert settled(manager, started['state'])['credential']['credential_id'] == cid
    assert load(stores, cid).metadata['subject'] == 'test-subject'


@pytest.mark.parametrize('include_client_id', [False, True])
def test_official_relogin_replaces_expired_tokens_and_becomes_ready(
    manager, issuer, stores, include_client_id,
):
    original = replace(exchange(issuer), expires_at='2026-10-09T07:00:00Z')
    cid = save(stores, original)
    stores[0].update(cid, active=True, alias='Retained alias')
    before = project_oauth_lifecycle(provider='openai', auth_mode='chatgpt_oauth',
        credential_id=cid, db_expires_at=None, token_record=original,
        observation_store=stores[2], now=NOW)
    assert before.lifecycle_state.value == 'refresh_required'

    started, params = begin(manager, issuer, relogin_credential_id=cid)
    issuer['replies']['token'].update(access_token='renewed-access', refresh_token='renewed-refresh')
    issuer['requests'].clear()
    values = dict(code='returning-code', state=started['state'])
    if include_client_id:
        values['client_id'] = CLIENT_ID
    reply = httpx.get(params['redirect_uri'][0], params=values, timeout=2, trust_env=False)
    assert reply.status_code == 200
    result = settled(manager, started['state'])
    assert result['status'] == 'success'
    assert result['credential']['credential_id'] == cid
    renewed = load(stores, cid)
    assert renewed.access_token == 'renewed-access'
    assert renewed.refresh_token == 'renewed-refresh'
    assert renewed.expires_at == '2026-10-09T09:00:00Z'
    assert renewed.metadata['client_id'] == CLIENT_ID
    assert len(stores[0].list(provider='openai')) == 1
    assert stores[0].get(cid).alias == 'Retained alias'
    assert stores[0].get(cid).active
    posted = [parse_qs(request.content.decode()) for request in issuer['requests']
              if request.method == 'POST']
    assert len(posted) == 1
    assert posted[0]['client_id'] == [CLIENT_ID]
    assert posted[0]['code'] == ['returning-code']
    after = project_oauth_lifecycle(provider='openai', auth_mode='chatgpt_oauth',
        credential_id=cid, db_expires_at=None, token_record=renewed,
        observation_store=stores[2], now=NOW)
    assert after.lifecycle_state.value == 'ready'


def test_new_registration_without_client_id_remains_unconsumed(manager, issuer, stores):
    started, params = begin(manager, issuer)
    issuer['requests'].clear()
    reply = httpx.get(params['redirect_uri'][0],
        params=dict(code='new-code', state=started['state']), timeout=2, trust_env=False)
    assert reply.status_code == 400
    assert manager.status(started['state'])['status'] == 'pending'
    assert stores[0].list(provider='openai') == []
    assert issuer['requests'] == []
    assert callback(started, params).status_code == 200
    assert settled(manager, started['state'])['status'] == 'success'


@pytest.mark.parametrize('bad', ['blank_client', 'wrong_state', 'duplicate_client'])
def test_relogin_missing_client_support_does_not_accept_invalid_callback(
    manager, issuer, stores, bad,
):
    original = exchange(issuer)
    cid = save(stores, original)
    started, params = begin(manager, issuer, relogin_credential_id=cid)
    values = [('code', 'returning-code'), ('state', started['state'])]
    if bad == 'blank_client':
        values.append(('client_id', ''))
    elif bad == 'wrong_state':
        values[-1] = ('state', 'foreign-state')
    else:
        values.extend([('client_id', CLIENT_ID), ('client_id', 'different-client')])
    issuer['requests'].clear()
    reply = httpx.get(params['redirect_uri'][0] + '?' + urlencode(values),
                      timeout=2, trust_env=False)
    assert reply.status_code == 400
    assert manager.status(started['state'])['status'] == 'pending'
    assert load(stores, cid) == original
    assert issuer['requests'] == []
    assert callback(started, params).status_code == 200
    assert settled(manager, started['state'])['status'] == 'success'


@pytest.mark.parametrize('change', ['subject', 'scope', 'audience', 'nonce', 'missing_nonce'])
def test_relogin_without_client_id_still_validates_account_and_permission(
    manager, issuer, stores, change,
):
    original = exchange(issuer)
    cid = save(stores, original)
    started, params = begin(manager, issuer, relogin_credential_id=cid)
    claims = {'nonce': params['nonce'][0]}
    if change == 'subject':
        claims['sub'] = 'different-subject'
    if change == 'audience':
        claims['aud'] = 'different-client'
    if change == 'nonce':
        claims['nonce'] = 'different-nonce'
    issuer['replies']['token'] = response(issuer, **claims)
    if change == 'missing_nonce':
        claims = jwt.decode(issuer['replies']['token']['id_token'],
                            options={'verify_signature': False})
        del claims['nonce']
        issuer['replies']['token']['id_token'] = jwt.encode(
            claims, issuer['key'], algorithm='RS256', headers={'kid': 'test-key'})
    if change == 'scope':
        issuer['replies']['token']['scope'] = 'openid profile email'
    reply = httpx.get(params['redirect_uri'][0],
        params=dict(code='returning-code', state=started['state']), timeout=2, trust_env=False)
    assert reply.status_code == 200
    assert settled(manager, started['state'])['status'] == 'error'
    assert load(stores, cid) == original
    assert len(stores[0].list(provider='openai')) == 1


def test_substituted_callback_client_cannot_replace_registration(manager, issuer, stores):
    original = exchange(issuer)
    cid = save(stores, original)
    started, params = begin(manager, issuer, relogin_credential_id=cid)
    callback(started, params, client_id='different-issued-client')
    assert settled(manager, started['state'])['status'] == 'error'
    assert load(stores, cid) == original


def test_same_subject_other_valid_app_client_preserves_active_registration(manager, issuer, stores):
    from src.auth_drivers.chatgpt_registration import require_plan_permission

    original = exchange(issuer)
    cid = save(stores, original)
    stores[0].update(cid, active=True)
    before = stores[0].get(cid)
    started, params = begin(manager, issuer, relogin_credential_id=cid)
    other_client = 'oaiapp_other_registered_app'
    issuer['replies']['token'] = response(issuer, nonce=params['nonce'][0],
        aud=other_client, sub=original.metadata['subject'])
    issuer['replies']['token']['access_token'] = 'other-app-access'
    issuer['replies']['token']['refresh_token'] = 'other-app-refresh'
    issuer['requests'].clear()

    assert callback(started, params, client_id=other_client).status_code == 200
    result = settled(manager, started['state'])
    assert result['status'] == 'error'
    assert load(stores, cid) == original
    require_plan_permission(load(stores, cid))
    assert stores[0].get(cid) == before
    assert stores[0].get(cid).active
    assert len(stores[0].list(provider='openai')) == 1
    assert issuer['requests'] == []


@pytest.mark.parametrize('change', ['subject', 'scope'])
def test_changed_identity_or_denied_plan_keeps_working_registration(manager, issuer, stores, change):
    original = exchange(issuer)
    cid = save(stores, original)
    started, params = begin(manager, issuer, relogin_credential_id=cid)
    if change == 'subject':
        issuer['replies']['token'] = response(issuer, nonce=params['nonce'][0], sub='other')
    else:
        issuer['replies']['token']['scope'] = 'openid profile email'
    callback(started, params)
    assert settled(manager, started['state'])['status'] == 'error'
    assert load(stores, cid) == original


def test_official_manager_never_overwrites_legacy_harness_grant(manager, stores):
    original = StoredTokenRecord(access_token='legacy-access')
    cid = save(stores, original)
    with pytest.raises(ChatGPTOAuthLoginError, match='legacy'):
        manager.begin(relogin_credential_id=cid)
    assert load(stores, cid) == original


def test_cancel_during_exchange_cannot_create_credential(manager, issuer, stores, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    original = manager._client.exchange

    def delayed(**kwargs):
        entered.set()
        assert release.wait(2)
        return original(**kwargs)

    monkeypatch.setattr(manager._client, 'exchange', delayed)
    started, params = begin(manager, issuer)
    callback(started, params)
    assert entered.wait(2)
    manager.cancel_login(started['state'])
    release.set()
    manager._drop_server(started['state'])
    assert settled(manager, started['state'])['status'] == 'error'
    assert stores[0].list(provider='openai') == []


def test_failed_token_save_preserves_previously_active_account(manager, issuer, stores, monkeypatch):
    original = stores[0].add(provider='openai', auth_type='api_key', alias='API',
                            secret='test-key', make_active=True)
    def fail(**kwargs):
        raise OSError('secret-content-must-not-escape')
    monkeypatch.setattr(stores[1], 'save', fail)
    started, params = begin(manager, issuer, make_active=True)
    callback(started, params)
    result = settled(manager, started['state'])
    assert result['status'] == 'error'
    assert 'secret-content' not in json.dumps(result)
    assert stores[0].get(f'local:{original.id}').active
    assert len(stores[0].list(provider='openai')) == 1


def test_official_refresh_uses_issued_client_and_rotates_under_owner(stores, issuer, monkeypatch):
    from src.auth_drivers import chatgpt_sign_in
    monkeypatch.setattr(chatgpt_sign_in, 'OfficialOAuthClient', lambda: client(issuer))
    original = exchange(issuer)
    cid = save(stores, original)
    issuer['replies']['token'] = dict(access_token='rotated-access', refresh_token='rotated-refresh',
        token_type='Bearer', expires_in=3600, scope=SCOPES)
    newer = refresh_if_needed(credential_id=cid, token_store=stores[1],
        observation_store=stores[2], now=NOW + timedelta(hours=1))
    posted = parse_qs(issuer['requests'][-1].content.decode())
    assert posted == {'grant_type': ['refresh_token'], 'client_id': [CLIENT_ID],
                      'refresh_token': ['test-refresh'], 'resource': ['https://api.openai.com/v1']}
    assert newer.access_token == 'rotated-access'
    assert newer.refresh_token == 'rotated-refresh'
    assert newer.metadata['subject'] == original.metadata['subject']
    assert load(stores, cid) == newer
    assert stores[2].read_refresh_status(cid).last_refresh_success_at is not None


@pytest.mark.parametrize('status,attempts', [(200, 1), (400, 1), (503, 2)])
def test_signout_clears_tokens_but_retains_registration(stores, issuer, status, attempts):
    from src.auth_drivers.chatgpt_sign_in import sign_out_official
    cid = save(stores, exchange(issuer))
    issuer['replies']['revoke_status'] = status
    result = sign_out_official(credential_id=cid, token_store=stores[1],
        credential_store=stores[0], observation_store=stores[2], client=client(issuer), sleep=lambda _: None)
    record = load(stores, cid)
    assert result == {'revocation_confirmed': status == 200}
    assert not record.access_token and not record.refresh_token
    assert 'id_token' not in record.metadata
    assert record.metadata['client_id'] == CLIENT_ID
    assert record.metadata['subject'] == 'test-subject'
    assert len([r for r in issuer['requests'] if r.url.path.endswith('/revoke')]) == attempts
    assert not stores[1].status(provider='openai', auth_mode='chatgpt_oauth', credential_id=cid)['logged_in']
    with pytest.raises(ChatGPTOAuthLoginError):
        refresh_if_needed(credential_id=cid, token_store=stores[1], observation_store=stores[2], now=NOW)


def test_refresh_then_signout_does_not_resurrect_tokens(stores, issuer, monkeypatch):
    from src.auth_drivers import chatgpt_sign_in
    cid = save(stores, exchange(issuer))
    entered, release = threading.Event(), threading.Event()
    errors = []
    real = client(issuer)
    original_refresh = real.refresh

    def delayed(*args, **kwargs):
        entered.set()
        assert release.wait(2)
        return original_refresh(*args, **kwargs)

    monkeypatch.setattr(real, 'refresh', delayed)
    monkeypatch.setattr(chatgpt_sign_in, 'OfficialOAuthClient', lambda: real)
    issuer['replies']['token'] = dict(access_token='rotated', refresh_token='rotated-refresh',
        token_type='Bearer', expires_in=3600, scope=SCOPES)

    def refreshing():
        try:
            refresh_if_needed(credential_id=cid, token_store=stores[1], observation_store=stores[2],
                              now=NOW + timedelta(hours=1))
        except Exception as exc:
            errors.append(type(exc).__name__)

    def signing_out():
        try:
            chatgpt_sign_in.sign_out_official(credential_id=cid, token_store=stores[1],
                credential_store=stores[0], observation_store=stores[2], client=real)
        except Exception as exc:
            errors.append(type(exc).__name__)

    refresh_thread = threading.Thread(target=refreshing, daemon=True)
    refresh_thread.start()
    assert entered.wait(2)
    logout_thread = threading.Thread(target=signing_out, daemon=True)
    logout_thread.start()
    release.set()
    refresh_thread.join(3)
    logout_thread.join(3)
    assert not refresh_thread.is_alive() and not logout_thread.is_alive()
    assert errors == []
    assert not load(stores, cid).access_token
    posted = parse_qs(issuer['requests'][-1].content.decode())
    assert posted['token'] == ['rotated-refresh']


def test_exchange_finishing_after_deadline_cannot_save(manager, issuer, stores, monkeypatch):
    original = manager._client.exchange
    def expired(**kwargs):
        result = original(**kwargs)
        monkeypatch.setattr(manager, '_clock', lambda: NOW + timedelta(minutes=5))
        return result
    monkeypatch.setattr(manager._client, 'exchange', expired)
    started, params = begin(manager, issuer)
    callback(started, params)
    assert settled(manager, started['state'])['status'] == 'error'
    assert stores[0].list(provider='openai') == []


@pytest.mark.parametrize('code,status,cleared', [
    ('invalid_grant', 400, True), ('transport_error', None, False),
    ('oauth_http_error', 503, False), ('oauth_http_error', 429, False),
])
def test_refresh_failure_preserves_or_clears_only_its_registration(
        stores, issuer, monkeypatch, code, status, cleared):
    from src.auth_drivers import chatgpt_sign_in
    original = exchange(issuer)
    cid = save(stores, original)
    other = save(stores, original)
    oauth = client(issuer)
    def fail(*args, **kwargs):
        raise ChatGPTOAuthLoginError('secret-value', error_code=code, status_code=status)
    monkeypatch.setattr(oauth, 'refresh', fail)
    monkeypatch.setattr(chatgpt_sign_in, 'OfficialOAuthClient', lambda: oauth)
    with pytest.raises(ChatGPTOAuthLoginError) as error:
        refresh_if_needed(credential_id=cid, token_store=stores[1],
            observation_store=stores[2], now=NOW, force=True)
    assert error.value.reauth_required == cleared
    assert 'secret-value' not in str(error.value)
    assert load(stores, other) == original
    assert (not load(stores, cid).access_token) == cleared
    if not cleared:
        assert load(stores, cid) == original


def test_refresh_observation_failure_aborts_before_spending_grant(stores, issuer, monkeypatch):
    cid = save(stores, exchange(issuer))
    issuer['requests'].clear()
    def fail(**kwargs):
        raise OSError('secret-value')
    monkeypatch.setattr(stores[2], 'record_refresh_attempt', fail)
    with pytest.raises(ChatGPTOAuthLoginError, match='status is unavailable') as error:
        refresh_if_needed(credential_id=cid, token_store=stores[1],
            observation_store=stores[2], now=NOW, force=True)
    assert 'secret-value' not in str(error.value)
    assert issuer['requests'] == []


def test_signout_network_failure_is_bounded_and_clears_local(stores, issuer, monkeypatch):
    from src.auth_drivers.chatgpt_sign_in import sign_out_official
    cid = save(stores, exchange(issuer))
    oauth = client(issuer)
    calls = []
    def fail(*args):
        calls.append(1)
        raise ChatGPTOAuthLoginError('secret-value', error_code='transport_error')
    monkeypatch.setattr(oauth, 'revoke', fail)
    result = sign_out_official(credential_id=cid, token_store=stores[1],
        credential_store=stores[0], observation_store=stores[2], client=oauth, sleep=lambda _: None)
    assert result == {'revocation_confirmed': False}
    assert calls == [1, 1]
    assert not load(stores, cid).access_token


def test_signout_blocks_dispatch_before_remote_revocation(stores, issuer, monkeypatch):
    from src.auth_drivers.chatgpt_sign_in import sign_out_official
    from src.auth_drivers.chatgpt_official_transport import (
        OfficialTransportError, require_current_registration,
    )
    original = exchange(issuer)
    cid, other = save(stores, original), save(stores, original)
    oauth = client(issuer)
    calls = []

    def revoke(record):
        calls.append(record.refresh_token)
        with pytest.raises(OfficialTransportError, match='identity changed'):
            require_current_registration(original, stores[1], cid)
        require_current_registration(original, stores[1], other)
        return True

    monkeypatch.setattr(oauth, 'revoke', revoke)
    result = sign_out_official(credential_id=cid, token_store=stores[1],
        credential_store=stores[0], observation_store=stores[2], client=oauth)
    assert result == {'revocation_confirmed': True}
    assert calls == [original.refresh_token]
    assert not load(stores, cid).access_token
    assert load(stores, other) == original


def test_signout_during_relogin_prevents_late_token_restore(manager, stores, issuer, monkeypatch):
    from src.auth_drivers.chatgpt_sign_in import sign_out_official
    cid = save(stores, exchange(issuer))
    original = manager._client.exchange
    def signing_out(**kwargs):
        result = original(**kwargs)
        sign_out_official(credential_id=cid, token_store=stores[1], credential_store=stores[0],
                         observation_store=stores[2], client=client(issuer))
        return result
    monkeypatch.setattr(manager._client, 'exchange', signing_out)
    started, params = begin(manager, issuer, relogin_credential_id=cid)
    callback(started, params)
    assert settled(manager, started['state'])['status'] == 'error'
    assert not load(stores, cid).access_token


@pytest.mark.parametrize('claims', [{'sub': 'other'}, {'nonce': 'other'}, {'aud': 'other'}])
def test_refresh_rejects_changed_id_token(issuer, claims):
    original = exchange(issuer)
    issuer['replies']['token'] = response(issuer, **claims)
    with pytest.raises(ChatGPTOAuthLoginError):
        client(issuer).refresh(original, now=NOW)


def test_official_account_sync_never_uses_codex_or_legacy_snapshot(stores, issuer):
    from src.api.dependencies import OAuthAccountSyncService
    class ForbiddenAdapter:
        def read_account_usage_with_plan(self, **kwargs):
            pytest.fail('official grant must not reach Codex account adapter')
    cid = save(stores, exchange(issuer))
    service = OAuthAccountSyncService(observation_store=stores[2], token_store=stores[1],
                                      adapter=ForbiddenAdapter())
    result = service.sync(credential_id=cid, provider='openai', auth_mode='chatgpt_oauth')
    assert result.snapshot is None
    assert result.sync_status == 'unsupported'
    assert result.sync_error_code == 'official_usage_unverified'


def test_login_coordinator_keeps_existing_legacy_login_separate(stores, issuer, tmp_path):
    from src.auth_drivers.chatgpt_sign_in import ChatGPTLoginCoordinator
    from unittest.mock import Mock
    official, legacy = Mock(), Mock()
    coordinator = ChatGPTLoginCoordinator(token_store=stores[1], official=official, legacy=legacy)
    old_id = save(stores, StoredTokenRecord(access_token='legacy'))
    new_id = save(stores, exchange(issuer))
    coordinator.begin()
    coordinator.begin(relogin_credential_id=new_id)
    previous = stores[1].load(provider="openai", auth_mode="chatgpt_oauth", credential_id=old_id)
    with pytest.raises(ChatGPTOAuthLoginError) as blocked:
        coordinator.begin(relogin_credential_id=old_id)
    assert blocked.value.error_code == "official_sign_in_required"
    assert stores[1].load(provider="openai", auth_mode="chatgpt_oauth", credential_id=old_id) == previous
    assert official.begin.call_count == 2
    legacy.begin.assert_not_called()
    coordinator.status('siwc_test')
    official.status.assert_called_once_with('siwc_test')
    coordinator.cancel_login('legacy-state')
    legacy.cancel_login.assert_called_once_with('legacy-state')


def test_signout_route_gates_write_and_returns_only_confirmation(stores, issuer, monkeypatch):
    from src.api.routes import config_routes as cr
    from src.auth_drivers import chatgpt_sign_in
    cid = save(stores, exchange(issuer))
    monkeypatch.setattr(chatgpt_sign_in, 'OfficialOAuthClient', lambda: client(issuer))
    calls = []
    monkeypatch.setattr(cr, 'require_profile_state_write', lambda *a: calls.append(a))
    result = cr.sign_out_openai_oauth(cid, store=stores[0], token_store=stores[1],
                                    observation_store=stores[2])
    assert result == {'revocation_confirmed': True}
    assert calls == [('oauth_sign_out', {'credential_id': cid})]
    assert not load(stores, cid).access_token
