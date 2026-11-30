"""Official ChatGPT registration protocol; no implicit credential-store writes."""

from __future__ import annotations

import base64
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import tempfile
from typing import Any
from urllib.parse import urlencode, urlsplit
import uuid

import httpx
import jwt

from .chatgpt_oauth_login import ChatGPTOAuthLoginError
from .token_store import StoredTokenRecord

PROTOCOL = 'siwc_v1'
ISSUER = 'https://auth.openai.com'
RESOURCE = 'https://api.openai.com/v1'
AUTHORIZE_URL = ISSUER + '/api/accounts/authorize'
TOKEN_URL = ISSUER + '/api/accounts/oauth/token'
PLAN_SCOPE = 'chatgpt.tokens.use.direct'
SCOPES = ('openid', 'profile', 'email', 'offline_access', 'resource.invoke', PLAN_SCOPE)
USAGE_URL = 'https://chatgpt.com/settings/usage'


def _error(message: str, code: str = 'official_auth_invalid') -> ChatGPTOAuthLoginError:
    return ChatGPTOAuthLoginError(message, error_code=code)


def is_official_record(record: StoredTokenRecord | None) -> bool:
    return bool(record and record.metadata.get('protocol') == PROTOCOL)


def require_plan_permission(record: StoredTokenRecord) -> None:
    if not is_official_record(record) or PLAN_SCOPE not in record.metadata.get('scopes', []):
        raise _error('ChatGPT plan permission is not enabled for this registration', 'plan_permission_required')
    if not record.access_token:
        raise ChatGPTOAuthLoginError('Sign in to this ChatGPT registration again',
                                    error_code='missing_token', reauth_required=True)


def _client_id(value: Any) -> str:
    if (not isinstance(value, str) or value == 'dynamic_agent_client'
            or not re.fullmatch(r'[A-Za-z0-9_-]{1,160}', value)):
        raise _error('Official sign-in did not supply a valid issued client ID')
    return value


def _loopback(uri: str) -> None:
    try:
        parsed = urlsplit(uri)
        valid = (parsed.scheme == 'http' and parsed.hostname == '127.0.0.1'
                 and parsed.port and parsed.path == '/auth/callback'
                 and not parsed.username and not parsed.password
                 and not parsed.query and not parsed.fragment)
    except ValueError:
        valid = False
    if not valid:
        raise _error('Official sign-in requires a 127.0.0.1 loopback callback')


def load_host_id(path: Path) -> str:
    """Publish a complete private host ID atomically, retaining an existing ID."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not path.exists() and not path.is_symlink():
        fd, temporary = tempfile.mkstemp(prefix='.chatgpt-host-', dir=path.parent)
        try:
            with os.fdopen(fd, 'w') as handle:
                json.dump({'host_id': 'urn:uuid:' + str(uuid.uuid4())}, handle)
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.link(temporary, path)
            except FileExistsError:
                pass
        finally:
            os.unlink(temporary)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd) as handle:
            info = os.fstat(handle.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o077 or info.st_size > 1024):
                raise ValueError('not private')
            host_id = json.load(handle)['host_id']
        if not isinstance(host_id, str) or not host_id.startswith('urn:uuid:'):
            raise ValueError('invalid host')
        uuid.UUID(host_id.removeprefix('urn:uuid:'))
        return host_id
    except (OSError, ValueError, KeyError, TypeError):
        raise _error('ChatGPT host identity is unavailable or invalid') from None


class OfficialOAuthClient:
    def __init__(self, *, http: httpx.Client | None = None):
        self._http = http

    def _request(self, method: str, url: str, *, data: dict | None = None,
                 empty_success: bool = False) -> dict:
        try:
            if self._http is not None:
                response = self._http.request(method, url, data=data, timeout=5,
                                              follow_redirects=False)
            else:
                with httpx.Client(timeout=5, follow_redirects=False) as http:
                    response = http.request(method, url, data=data)
            if not 200 <= response.status_code < 300 or (empty_success and response.status_code != 200):
                code = 'oauth_http_error'
                try:
                    value = response.json().get('error')
                    if isinstance(value, dict):
                        value = value.get('code')
                    if isinstance(value, str) and re.fullmatch(r'[a-z0-9_]{1,80}', value):
                        code = value
                except (ValueError, AttributeError):
                    pass
                raise ChatGPTOAuthLoginError('Official ChatGPT authorization request failed',
                                            status_code=response.status_code, error_code=code)
            if empty_success:
                return {}
            if len(response.content) > 1024 * 1024:
                raise ValueError('response too large')
            result = response.json()
            if not isinstance(result, dict):
                raise ValueError('response not an object')
            return result
        except ChatGPTOAuthLoginError:
            raise
        except httpx.HTTPError:
            raise _error('Official ChatGPT authorization connection failed', 'transport_error') from None
        except (ValueError, TypeError):
            raise _error('Official ChatGPT authorization response was invalid') from None

    def _configuration(self) -> dict:
        config = self._request('GET', ISSUER + '/.well-known/openid-configuration')
        if config.get('issuer') != ISSUER:
            raise _error('Official identity provider issuer did not match')
        return config

    @staticmethod
    def _endpoint(value: Any) -> str:
        if not isinstance(value, str):
            raise _error('Official identity provider endpoint is missing')
        parsed = urlsplit(value)
        if (parsed.scheme != 'https' or parsed.netloc != 'auth.openai.com'
                or parsed.fragment or parsed.username or parsed.password):
            raise _error('Official identity provider endpoint did not match')
        return value

    def authorize_url(self, *, state: str, nonce: str, verifier: str,
                      redirect_uri: str, host_id: str, registration: dict | None = None) -> str:
        _loopback(redirect_uri)
        if not all(isinstance(v, str) and v for v in (state, nonce, verifier, host_id)):
            raise _error('Official authorization attempt is incomplete')
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
        params = dict(client_id=_client_id(registration.get('client_id')) if registration else 'dynamic_agent_client',
                      ext_agent_host_id=host_id, response_type='code', redirect_uri=redirect_uri,
                      scope=' '.join(SCOPES), resource=RESOURCE, state=state, nonce=nonce,
                      code_challenge_method='S256', code_challenge=challenge)
        if registration:
            for field, hint in [('id_token', 'id_token_hint'), ('email', 'login_hint')]:
                if registration.get(field):
                    params[hint] = registration[field]
        else:
            params['agent_name_hint'] = 'ArkScope'
        return AUTHORIZE_URL + '?' + urlencode(params)

    def validate_identity(self, id_token: str, *, client_id: str, nonce: str,
                          now: datetime, expected_subject: str | None = None,
                          require_nonce: bool = True) -> dict:
        try:
            if not isinstance(id_token, str) or not id_token or len(id_token) > 32768:
                raise ValueError('invalid ID token')
            header = jwt.get_unverified_header(id_token)
            if header.get('alg') != 'RS256' or not isinstance(header.get('kid'), str):
                raise ValueError('unsupported signing key')
            config = self._configuration()
            keys = self._request('GET', self._endpoint(config.get('jwks_uri'))).get('keys')
            if not isinstance(keys, list) or len(keys) > 64:
                raise ValueError('invalid key set')
            matching = [key for key in keys if isinstance(key, dict) and key.get('kid') == header['kid']
                        and key.get('use', 'sig') == 'sig' and key.get('alg', 'RS256') == 'RS256']
            if len(matching) != 1:
                raise ValueError('ambiguous key')
            key = jwt.PyJWK.from_dict(matching[0], algorithm='RS256').key
            claims = jwt.decode(id_token, key=key, algorithms=['RS256'],
                audience=_client_id(client_id), issuer=ISSUER, options={
                    'require': ['exp', 'iat', 'sub', 'iss', 'aud'] + (['nonce'] if require_nonce else []),
                    'verify_exp': False, 'verify_iat': False, 'verify_nbf': False})
            authorized_party = claims.get('azp')
            multiple_audiences = isinstance(claims['aud'], list) and len(claims['aud']) > 1
            if ((multiple_audiences or 'azp' in claims) and authorized_party != client_id):
                raise ValueError('authorized party mismatch')
            timestamp = now.timestamp()
            for field in ('exp', 'iat', 'nbf'):
                value = claims.get(field, timestamp)
                if type(value) not in (int, float) or not math.isfinite(value):
                    raise ValueError('invalid token time')
            if (claims['exp'] <= timestamp or claims['iat'] > timestamp + 30
                    or claims.get('nbf', timestamp) > timestamp + 30
                    or ((require_nonce or 'nonce' in claims) and claims.get('nonce') != nonce)
                    or not claims['sub']
                    or (expected_subject is not None and claims['sub'] != expected_subject)):
                raise ValueError('identity mismatch')
            return claims
        except ChatGPTOAuthLoginError:
            raise
        except (jwt.PyJWTError, ValueError, TypeError, KeyError):
            raise _error('Official ChatGPT identity validation failed') from None

    def exchange(self, *, code: str, verifier: str, redirect_uri: str,
                 client_id: str, host_id: str, nonce: str, now: datetime,
                 expected_subject: str | None = None) -> StoredTokenRecord:
        _loopback(redirect_uri)
        client_id = _client_id(client_id)
        response = self._request('POST', TOKEN_URL, data=dict(grant_type='authorization_code',
            client_id=client_id, code=code, code_verifier=verifier,
            redirect_uri=redirect_uri, resource=RESOURCE))
        claims = self.validate_identity(response.get('id_token'), client_id=client_id,
            nonce=nonce, now=now, expected_subject=expected_subject)
        access, refresh = response.get('access_token'), response.get('refresh_token')
        lifetime, scope = response.get('expires_in'), response.get('scope')
        token_type = response.get('token_type')
        if (not isinstance(access, str) or not access or not isinstance(refresh, str) or not refresh
                or not isinstance(token_type, str) or token_type.lower() != 'bearer'
                or type(lifetime) not in (int, float) or not math.isfinite(lifetime)
                or not 0 < lifetime <= 366 * 86400 or not isinstance(scope, str)):
            raise _error('Official ChatGPT token response was incomplete')
        email = claims.get('email')
        if not isinstance(email, str) or len(email) > 320:
            email = None
        return StoredTokenRecord(access_token=access, refresh_token=refresh,
            expires_at=(now + timedelta(seconds=lifetime)).astimezone(timezone.utc).isoformat().replace('+00:00', 'Z'),
            account_label='ChatGPT', metadata=dict(protocol=PROTOCOL, client_id=client_id,
                host_id=host_id, issuer=ISSUER, subject=claims['sub'], email=email,
                scopes=sorted(set(scope.split())), id_token=response['id_token'], oidc_nonce=nonce))

    def refresh(self, record: StoredTokenRecord, *, now: datetime) -> StoredTokenRecord:
        if not is_official_record(record) or not record.refresh_token:
            raise _error('Official renewable session is unavailable', 'missing_refresh_token')
        metadata = dict(record.metadata)
        client_id = _client_id(metadata.get('client_id'))
        if metadata.get('issuer') != ISSUER or not isinstance(metadata.get('subject'), str) or not metadata['subject']:
            raise _error('Official registration identity is unavailable')
        response = self._request('POST', TOKEN_URL, data=dict(grant_type='refresh_token',
            client_id=client_id, refresh_token=record.refresh_token, resource=RESOURCE))
        access, refresh = response.get('access_token'), response.get('refresh_token')
        lifetime, token_type = response.get('expires_in'), response.get('token_type')
        scope = response.get('scope', ' '.join(metadata.get('scopes', [])))
        if (not isinstance(access, str) or not access or not isinstance(refresh, str) or not refresh
                or not isinstance(token_type, str) or token_type.lower() != 'bearer'
                or type(lifetime) not in (int, float) or not math.isfinite(lifetime)
                or not 0 < lifetime <= 366 * 86400 or not isinstance(scope, str)):
            raise _error('Official ChatGPT refresh response was incomplete')
        if 'id_token' in response:
            self.validate_identity(response['id_token'], client_id=client_id,
                nonce=metadata.get('oidc_nonce', ''), now=now,
                expected_subject=metadata['subject'], require_nonce=False)
            metadata['id_token'] = response['id_token']
        metadata['scopes'] = sorted(set(scope.split()))
        return replace(record, access_token=access, refresh_token=refresh, metadata=metadata,
            expires_at=(now + timedelta(seconds=lifetime)).astimezone(timezone.utc).isoformat().replace('+00:00', 'Z'))

    def revoke(self, record: StoredTokenRecord) -> bool:
        if not is_official_record(record) or not record.refresh_token:
            raise _error('Official renewable session is unavailable')
        config = self._configuration()
        self._request('POST', self._endpoint(config.get('revocation_endpoint')), data=dict(
            token=record.refresh_token, token_type_hint='refresh_token',
            client_id=_client_id(record.metadata.get('client_id'))), empty_success=True)
        return True
