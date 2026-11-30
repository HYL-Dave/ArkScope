"""Official registration protocol, with locally signed identities and fake HTTP."""

import base64
import hashlib
import hmac
import json
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives import serialization

from src.auth_drivers.chatgpt_oauth_login import ChatGPTOAuthLoginError

NOW = datetime(2026, 10, 9, 8, tzinfo=timezone.utc)
CALLBACK = 'http://127.0.0.1:34567/auth/callback'
CLIENT_ID = 'oaiapp_arkscope_test'
SCOPES = 'openid profile email offline_access resource.invoke chatgpt.tokens.use.direct'


@pytest.fixture
def issuer():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwk.update(kid='test-key', alg='RS256', use='sig')
    requests = []
    replies = {}

    def token(_headers=None, **overrides):
        claims = dict(iss='https://auth.openai.com', aud=CLIENT_ID, sub='test-subject',
                      exp=int((NOW + timedelta(hours=1)).timestamp()),
                      iat=int(NOW.timestamp()), nonce='nonce-1', email='test@example.invalid')
        claims.update(overrides)
        return jwt.encode(claims, key, algorithm='RS256',
                          headers={'kid': 'test-key', **(_headers or {})})

    def handler(request):
        requests.append(request)
        if request.url.path == '/.well-known/openid-configuration':
            return httpx.Response(200, json={'issuer': 'https://auth.openai.com',
                'jwks_uri': 'https://auth.openai.com/keys',
                'revocation_endpoint': 'https://auth.openai.com/api/accounts/oauth/revoke'})
        if request.url.path == '/keys':
            return httpx.Response(200, json={'keys': [jwk]})
        if request.url.path == '/api/accounts/oauth/token':
            return httpx.Response(200, json=replies.get('token', {
                'access_token': 'test-access', 'refresh_token': 'test-refresh',
                'id_token': token(), 'token_type': 'Bearer', 'expires_in': 3600,
                'scope': SCOPES}))
        if request.url.path.endswith('/revoke'):
            return httpx.Response(replies.get('revoke_status', 200))
        raise AssertionError('Unexpected endpoint')

    return dict(token=token, requests=requests, replies=replies, jwk=jwk, key=key,
                http=httpx.Client(transport=httpx.MockTransport(handler)))


def client(issuer):
    from src.auth_drivers.chatgpt_registration import OfficialOAuthClient
    return OfficialOAuthClient(http=issuer['http'])


def exchange(issuer, **overrides):
    kwargs = dict(code='code-1', verifier='verifier-1', redirect_uri=CALLBACK,
                  client_id=CLIENT_ID, host_id='urn:uuid:host-1', nonce='nonce-1', now=NOW)
    kwargs.update(overrides)
    return client(issuer).exchange(**kwargs)


def test_new_authorization_has_arkscope_registration_not_codex(issuer):
    url = client(issuer).authorize_url(state='state-1', nonce='nonce-1',
        verifier='verifier-1', redirect_uri=CALLBACK, host_id='urn:uuid:host-1')
    parsed = urlsplit(url)
    params = parse_qs(parsed.query)
    assert parsed.netloc == 'auth.openai.com'
    assert parsed.path == '/api/accounts/authorize'
    assert params['client_id'] == ['dynamic_agent_client']
    assert params['agent_name_hint'] == ['ArkScope']
    assert params['redirect_uri'] == [CALLBACK]
    assert params['resource'] == ['https://api.openai.com/v1']
    assert params['ext_agent_host_id'] == ['urn:uuid:host-1']
    assert params['nonce'] == ['nonce-1']
    assert set(params['scope'][0].split()) == set(SCOPES.split())
    assert params['code_challenge_method'] == ['S256']
    assert 'verifier-1' not in url
    assert not issuer['requests']


def test_returning_registration_reuses_identity_bound_client(issuer):
    registration = dict(client_id=CLIENT_ID, id_token='old-id-token', email='test@example.invalid')
    params = parse_qs(urlsplit(client(issuer).authorize_url(state='S', nonce='N', verifier='V',
        redirect_uri=CALLBACK, host_id='host', registration=registration)).query)
    assert params['client_id'] == [CLIENT_ID]
    assert params['id_token_hint'] == ['old-id-token']
    assert 'agent_name_hint' not in params


@pytest.mark.parametrize('uri', ['http://localhost:1455/auth/callback',
    'https://127.0.0.1:1455/auth/callback', 'http://127.0.0.1:1455/callback',
    'http://127.0.0.1:1455/auth/callback?code=x', 'http://evil.invalid/auth/callback'])
def test_authorization_rejects_noncanonical_loopback(issuer, uri):
    with pytest.raises(ChatGPTOAuthLoginError):
        client(issuer).authorize_url(state='S', nonce='N', verifier='V',
            redirect_uri=uri, host_id='host')


def test_exchange_verifies_identity_and_keeps_registration_separate(issuer):
    from src.auth_drivers.chatgpt_registration import is_official_record
    record = exchange(issuer)
    assert is_official_record(record)
    assert record.metadata['client_id'] == CLIENT_ID
    assert record.metadata['subject'] == 'test-subject'
    assert record.metadata['email'] == 'test@example.invalid'
    assert record.metadata['host_id'] == 'urn:uuid:host-1'
    assert record.metadata['scopes'] == sorted(SCOPES.split())
    assert record.expires_at == '2026-10-09T09:00:00Z'
    posted = parse_qs(issuer['requests'][0].content.decode())
    assert posted['client_id'] == [CLIENT_ID]
    assert posted['redirect_uri'] == [CALLBACK]
    assert posted['code_verifier'] == ['verifier-1']
    assert posted['resource'] == ['https://api.openai.com/v1']


@pytest.mark.parametrize('overrides', [dict(nonce='wrong'), dict(aud='wrong'),
    dict(iss='https://evil.invalid'), dict(exp=0), dict(sub=''), dict(nonce=None)])
def test_bad_identity_is_rejected_before_it_can_be_saved(issuer, overrides):
    issuer['replies']['token'] = dict(access_token='secret-access', refresh_token='secret-refresh',
        id_token=issuer['token'](**overrides), token_type='Bearer', expires_in=3600, scope=SCOPES)
    with pytest.raises(ChatGPTOAuthLoginError) as caught:
        exchange(issuer)
    assert 'secret' not in str(caught.value)
    assert caught.value.__cause__ is None


def test_invalid_signature_is_rejected(issuer):
    token = issuer['token']()
    head, payload, signature = token.split('.')
    signature = ('A' if signature[0] != 'A' else 'B') + signature[1:]
    issuer['replies']['token'] = dict(access_token='a', refresh_token='r',
        id_token='.'.join([head, payload, signature]), token_type='Bearer', expires_in=3600, scope=SCOPES)
    with pytest.raises(ChatGPTOAuthLoginError):
        exchange(issuer)


@pytest.mark.parametrize('algorithm', ['HS256', 'none'])
def test_untrusted_algorithm_is_rejected_before_fetching_keys(issuer, algorithm):
    # Construct the attack ourselves; a signing library may refuse this key use.
    def encoded(value):
        return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b'=')

    claims = jwt.decode(issuer['token'](), options={'verify_signature': False})
    signing_input = encoded({'alg': algorithm, 'kid': 'test-key'}) + b'.' + encoded(claims)
    public_der = issuer['key'].public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    signature = (base64.urlsafe_b64encode(hmac.new(public_der, signing_input, hashlib.sha256).digest())
                 .rstrip(b'=') if algorithm == 'HS256' else b'')
    forged = (signing_input + b'.' + signature).decode()
    with pytest.raises(ChatGPTOAuthLoginError, match='identity validation'):
        client(issuer).validate_identity(forged, client_id=CLIENT_ID, nonce='nonce-1', now=NOW)
    assert issuer['requests'] == []


@pytest.mark.parametrize('key_change', [
    {'kid': 'other-key'}, {'kty': 'oct'}, {'kty': 'EC'}, {'use': 'enc'}, {'alg': 'HS256'},
])
def test_identity_requires_matching_rsa_signing_jwk(issuer, key_change):
    issuer['jwk'].update(key_change)
    with pytest.raises(ChatGPTOAuthLoginError, match='identity validation'):
        client(issuer).validate_identity(issuer['token'](), client_id=CLIENT_ID,
                                        nonce='nonce-1', now=NOW)


def test_identity_does_not_use_first_jwk_for_unknown_token_kid(issuer):
    with pytest.raises(ChatGPTOAuthLoginError, match='identity validation'):
        client(issuer).validate_identity(issuer['token'](_headers={'kid': 'not-published'}),
                                        client_id=CLIENT_ID, nonce='nonce-1', now=NOW)


def test_reauthorization_rejects_different_verified_subject(issuer):
    with pytest.raises(ChatGPTOAuthLoginError):
        exchange(issuer, expected_subject='another-subject')


def test_identity_only_is_preserved_but_cannot_use_plan(issuer):
    from src.auth_drivers.chatgpt_registration import require_plan_permission
    issuer['replies']['token'] = dict(access_token='a', refresh_token='r',
        id_token=issuer['token'](), token_type='Bearer', expires_in=3600, scope='openid email profile')
    record = exchange(issuer)
    assert record.metadata['subject'] == 'test-subject'
    with pytest.raises(ChatGPTOAuthLoginError, match='permission'):
        require_plan_permission(record)


def test_revocation_sends_refresh_token_and_issued_client(issuer):
    record = exchange(issuer)
    assert client(issuer).revoke(record) is True
    posted = parse_qs(issuer['requests'][-1].content.decode())
    assert posted == dict(token=['test-refresh'], token_type_hint=['refresh_token'], client_id=[CLIENT_ID])


def test_host_identity_persists_and_is_private(tmp_path):
    from src.auth_drivers.chatgpt_registration import load_host_id
    path = tmp_path / 'host.json'
    first = load_host_id(path)
    assert first.startswith('urn:uuid:')
    assert load_host_id(path) == first
    assert path.stat().st_mode & 0o777 == 0o600


def test_host_identity_refuses_symlink(tmp_path):
    from src.auth_drivers.chatgpt_registration import load_host_id
    target = tmp_path / 'other.json'
    target.write_text('{"host_id":"urn:uuid:wrong"}')
    path = tmp_path / 'host.json'
    path.symlink_to(target)
    with pytest.raises(ChatGPTOAuthLoginError):
        load_host_id(path)


@pytest.mark.parametrize('claims', [
    {'aud': [CLIENT_ID, 'other-client']},
    {'aud': [CLIENT_ID, 'other-client'], 'azp': 'other-client'},
    {'azp': 'other-client'},
])
def test_identity_rejects_ambiguous_or_substituted_authorized_party(issuer, claims):
    issuer['replies']['token'] = dict(access_token='a', refresh_token='r',
        id_token=issuer['token'](**claims), token_type='Bearer', expires_in=3600, scope=SCOPES)
    with pytest.raises(ChatGPTOAuthLoginError, match='identity validation'):
        exchange(issuer)


def test_multiple_audiences_require_matching_authorized_party(issuer):
    issuer['replies']['token'] = dict(access_token='a', refresh_token='r',
        id_token=issuer['token'](aud=[CLIENT_ID, 'other-client'], azp=CLIENT_ID),
        token_type='Bearer', expires_in=3600, scope=SCOPES)
    assert exchange(issuer).metadata['client_id'] == CLIENT_ID


@pytest.mark.parametrize('token_type', [None, False, 1, {}])
def test_malformed_token_type_has_only_a_sanitized_error(issuer, token_type):
    issuer['replies']['token'] = dict(access_token='secret-access', refresh_token='secret-refresh',
        id_token=issuer['token'](), token_type=token_type, expires_in=3600, scope=SCOPES)
    with pytest.raises(ChatGPTOAuthLoginError, match='incomplete'):
        exchange(issuer)


def test_revocation_requires_the_documented_200_confirmation(issuer):
    record = exchange(issuer)
    issuer['replies']['revoke_status'] = 204
    with pytest.raises(ChatGPTOAuthLoginError) as caught:
        client(issuer).revoke(record)
    assert caught.value.status_code == 204


def test_same_email_does_not_merge_distinct_registrations(issuer):
    first = exchange(issuer)
    other = 'oaiapp_separate'
    issuer['replies']['token'] = dict(access_token='a2', refresh_token='r2',
        id_token=issuer['token'](aud=other, sub='second-subject'), token_type='Bearer',
        expires_in=3600, scope=SCOPES)
    second = exchange(issuer, client_id=other)
    assert first.metadata['email'] == second.metadata['email']
    assert first.metadata['client_id'] != second.metadata['client_id']
    assert first.metadata['subject'] != second.metadata['subject']


def test_host_identity_refuses_public_permissions(tmp_path):
    from src.auth_drivers.chatgpt_registration import load_host_id
    path = tmp_path / 'host.json'
    load_host_id(path)
    path.chmod(0o644)
    with pytest.raises(ChatGPTOAuthLoginError):
        load_host_id(path)
