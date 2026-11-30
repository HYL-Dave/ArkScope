"""Official registration lifecycle, isolated from legacy Codex authorization."""

from contextlib import nullcontext
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import hmac
import logging
from http.server import BaseHTTPRequestHandler
from pathlib import Path
import secrets
import threading
import time
from urllib.parse import parse_qs, urlsplit

from src.model_discovery_cache import ModelDiscoveryCache
from .chatgpt_oauth_callback_server import LoopbackCallbackServer
from .chatgpt_oauth_login import (
    AUTH_MODE, PROVIDER, ChatGPTOAuthLoginError, _record_refresh_error,
    _rollback_relogin_token, oauth_credential_lock,
)
from .chatgpt_oauth_manager import OAuthLoginManager
from .chatgpt_registration import (
    OfficialOAuthClient, PLAN_SCOPE, is_official_record, load_host_id,
)
from .token_store import StoredTokenRecord

logger = logging.getLogger(__name__)


def _error(message, code='official_auth_invalid'):
    return ChatGPTOAuthLoginError(message, error_code=code)


def _load(store, cid):
    return store.load(provider=PROVIDER, auth_mode=AUTH_MODE, credential_id=cid)


def _save(store, cid, record):
    store.save(provider=PROVIDER, auth_mode=AUTH_MODE, credential_id=cid, record=record)


def _signed_out(record):
    metadata = {key: value for key, value in record.metadata.items()
                if key not in {'id_token', 'oidc_nonce'}}
    return replace(record, access_token='', refresh_token=None, expires_at=None,
                   plan_type=None, plan_observed_at=None, metadata=metadata)


class OfficialLoopbackCallbackServer(LoopbackCallbackServer):
    def __init__(self, state, *, expected_client_id=None):
        super().__init__(port=0)
        self._expected_state = state
        self._expected_client_id = expected_client_id
        self._client_id = None

    def wait_for_callback(self, timeout):
        code, state = self.wait_for_code(timeout)
        return code, state, self._client_id

    def _make_handler(self):
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                parsed = urlsplit(self.path)
                if parsed.path != '/auth/callback':
                    self._respond(404)
                    return
                if server._event.is_set():
                    self._respond(410)
                    return
                try:
                    if len(self.path) > 32768:
                        raise ValueError('oversized callback')
                    fields = parse_qs(parsed.query, keep_blank_values=True, max_num_fields=16)
                    if (any(len(values) != 1 for values in fields.values())
                            or not hmac.compare_digest(fields.get('state', [''])[0], server._expected_state)):
                        raise ValueError('invalid callback')
                    if 'error' in fields:
                        server._error = 'authorization declined'
                    else:
                        # Returning sign-in may omit the ID, but cannot supply an empty one.
                        client_id = fields.get('client_id', [server._expected_client_id])[0]
                        if not fields.get('code', [''])[0] or not client_id:
                            raise ValueError('missing callback fields')
                        server._code = fields['code'][0]
                        server._state = fields['state'][0]
                        server._client_id = client_id
                except (ValueError, TypeError):
                    self._respond(400)
                    return
                server._event.set()
                self._respond(200)

            def _respond(self, status):
                if status == 200:
                    message = ('Authorization was declined.' if server._error else
                               'Callback received. Sign-in is not confirmed yet.')
                else:
                    message = {
                        400: 'Sign-in callback was rejected.',
                        404: 'Invalid sign-in callback address.',
                        410: 'This sign-in callback is no longer accepting responses.',
                    }[status]
                self.send_response(status)
                self.send_header('Content-Type', 'text/plain; charset=utf-8')
                self.send_header('Cache-Control', 'no-store')
                self.send_header('Referrer-Policy', 'no-referrer')
                self.end_headers()
                self.wfile.write((message + ' Return to ArkScope to check sign-in status.').encode('utf-8'))

            def log_message(self, *_args):
                return None

        return Handler


@dataclass
class _Attempt:
    nonce: str
    verifier: str
    redirect_uri: str
    host_id: str
    expires_at: datetime
    target: str | None
    previous: StoredTokenRecord | None
    make_active: bool


class ChatGPTLoginCoordinator:
    """Only official sign-in can start; old records and pending attempts stay intact."""

    def __init__(self, *, token_store, official, legacy):
        self._ts = token_store
        self._official = official
        self._legacy = legacy

    def begin(self, make_active=False, relogin_credential_id=None):
        if relogin_credential_id:
            with oauth_credential_lock(relogin_credential_id):
                try:
                    record = _load(self._ts, relogin_credential_id)
                except Exception:
                    raise _error('Token store is unavailable', 'token_store_unavailable') from None
            if not is_official_record(record):
                raise _error("Use Sign in with ChatGPT to add a new registration; the existing login was not changed.",
                             "official_sign_in_required")
        return self._official.begin(make_active=make_active, relogin_credential_id=relogin_credential_id)

    def _manager(self, state):
        return self._official if state.startswith('siwc_') else self._legacy

    def status(self, state):
        return self._manager(state).status(state)

    def cancel_login(self, state):
        self._manager(state).cancel_login(state)

    def complete_manual(self, *, state, code):
        return self._manager(state).complete_manual(state=state, code=code)


class OfficialOAuthLoginManager(OAuthLoginManager):
    """Reuse bounded status/server ownership; never call the legacy code exchange."""

    def __init__(self, *, client=None, host_path, **kwargs):
        super().__init__(**kwargs)
        self._client = client or OfficialOAuthClient()
        self._host_path = Path(host_path)
        self._pending = {}
        self._lock = threading.RLock()

    def begin(self, make_active=False, relogin_credential_id=None):
        now = self._clock()
        previous = None
        if relogin_credential_id:
            with oauth_credential_lock(relogin_credential_id):
                credential = self._cs.get(relogin_credential_id)
                previous = _load(self._ts, relogin_credential_id)
                if (credential is None or credential.provider != PROVIDER
                        or credential.auth_type != AUTH_MODE or not is_official_record(previous)):
                    raise _error('A legacy credential cannot be replaced by official sign-in')
        host_id = previous.metadata['host_id'] if previous else load_host_id(self._host_path)
        state = 'siwc_' + secrets.token_urlsafe(32)
        server = OfficialLoopbackCallbackServer(state,
            expected_client_id=previous.metadata['client_id'] if previous else None)
        with self._lock:
            self._prune_locked(now)
            if any(row['status'] == 'pending' for row in self._results.values()):
                raise _error('A ChatGPT sign-in is already pending')
            self._results[state] = {'status': 'pending', 'credential': None, 'detail': None,
                                    'manual_completable': False}
            self._result_ts[state] = now
        try:
            server.start()
            redirect_uri = f'http://127.0.0.1:{server.port}/auth/callback'
            attempt = _Attempt(secrets.token_urlsafe(32), secrets.token_urlsafe(64), redirect_uri,
                               host_id, now + timedelta(seconds=self._timeout),
                               relogin_credential_id, previous, make_active)
            # The callback verifies identity; no ID token is put in frontend URLs.
            registration = {'client_id': previous.metadata['client_id']} if previous else None
            auth_url = self._client.authorize_url(state=state, nonce=attempt.nonce,
                verifier=attempt.verifier, redirect_uri=redirect_uri, host_id=host_id,
                registration=registration)
            with self._lock:
                self._pending[state] = attempt
                self._servers[state] = server
            threading.Thread(target=self._await_callback, args=(state, server), daemon=True).start()
            return dict(auth_url=auth_url, state=state, expires_at=attempt.expires_at.isoformat(),
                        manual_code_supported=False)
        except Exception:
            server.close()
            self._finish(state, status='error', detail='Official sign-in could not start',
                         manual_completable=False)
            raise _error('Official sign-in could not start') from None

    def complete_manual(self, **_kwargs):
        raise _error('Official sign-in requires the verified browser callback')

    def cancel_login(self, state):
        with self._lock:
            self._pending.pop(state, None)
            super().cancel_login(state)

    def _forget_locked(self, state):
        self._pending.pop(state, None)
        super()._forget_locked(state)

    def _await_callback(self, state, server):
        try:
            code, received, client_id = server.wait_for_callback(self._timeout)
            if not hmac.compare_digest(received, state):
                raise _error('Official callback state did not match')
            self._complete_official(state, code, client_id)
        except ChatGPTOAuthLoginError as exc:
            self._finish(state, status='error', detail=str(exc), manual_completable=False)
        except Exception:
            self._finish(state, status='error', detail='Official sign-in could not be completed',
                         manual_completable=False)
        finally:
            with self._lock:
                self._pending.pop(state, None)
            self._drop_server(state)

    def _complete_official(self, state, code, client_id):
        with self._lock:
            attempt = self._pending.pop(state, None)
        if attempt is None or self._clock() >= attempt.expires_at:
            raise _error('Official sign-in is expired or was cancelled')
        previous = attempt.previous
        if previous and client_id != previous.metadata['client_id']:
            raise _error('Official callback client did not match the registration')
        record = self._client.exchange(code=code, verifier=attempt.verifier,
            redirect_uri=attempt.redirect_uri, client_id=client_id, host_id=attempt.host_id,
            nonce=attempt.nonce, now=self._clock(),
            expected_subject=previous.metadata['subject'] if previous else None)
        if (previous and PLAN_SCOPE in previous.metadata.get('scopes', [])
                and PLAN_SCOPE not in record.metadata.get('scopes', [])):
            raise _error('ChatGPT plan permission was not renewed', 'plan_permission_required')
        guard = oauth_credential_lock(attempt.target) if attempt.target else nullcontext()
        with guard, self._lock:
            if (self._results.get(state, {}).get('status') != 'pending'
                    or self._clock() >= attempt.expires_at):
                raise _error('Official sign-in expired or was cancelled')
            credential = self._persist(attempt, record)
            self._finish(state, status='success', credential=credential, manual_completable=False)

    def _persist(self, attempt, record):
        target = attempt.target
        if target:
            credential = self._cs.get(target)
            if credential is None or _load(self._ts, target) != attempt.previous:
                raise _error('Registration changed during sign-in; start again')
            self._invalidate_discovery_cache(target)
            if self._observation_store is not None:
                self._observation_store.delete_credential_observations(target)
            try:
                _save(self._ts, target, record)
                updated = self._cs.update(target, account_label='ChatGPT')
                if updated is None:
                    raise ValueError('credential removed')
            except Exception:
                restored = _rollback_relogin_token(target=target, old_record=attempt.previous, token_store=self._ts)
                message = ('Official sign-in was not saved; previous credentials restored' if restored
                           else 'Official sign-in storage failed; local credential state is unconfirmed')
                raise _error(message, 'token_store_unavailable') from None
        else:
            credential = self._cs.add_oauth_credential(provider=PROVIDER, auth_mode=AUTH_MODE,
                alias=self._alias, make_active=False, account_label='ChatGPT')
            target = f'local:{credential.id}'
            try:
                _save(self._ts, target, record)
                if attempt.make_active and PLAN_SCOPE in record.metadata.get('scopes', []):
                    if self._cs.update(target, active=True) is None:
                        raise ValueError('credential removed')
            except Exception:
                removed = _rollback_relogin_token(target=target, old_record=None, token_store=self._ts)
                if removed:
                    self._cs.delete(target)
                raise _error('Official sign-in storage failed; check the local account status',
                             'token_store_unavailable') from None
        from src.model_credentials import ProviderCredential, chatgpt_account_display
        credential = self._cs.get(target)
        usable = PLAN_SCOPE in record.metadata.get('scopes', [])
        display = ProviderCredential(id=target, provider=PROVIDER, auth_type=AUTH_MODE,
            label=credential.alias, account_label=credential.account_label, source='profile_state.db',
            expires_at=record.expires_at, active=credential.active, available=usable, editable=True,
            can_discover_models=usable, **chatgpt_account_display(record, target)).model_dump()
        return dict(display, credential_id=target)


def refresh_official_locked(*, credential_id, record, token_store, observation_store,
                            now, force=False, client=None):
    """Caller holds oauth_credential_lock and has re-read this record under it."""
    from .chatgpt_oauth_login import _is_expired
    if not record.access_token or not record.refresh_token:
        raise ChatGPTOAuthLoginError('Sign in to this registration again',
                                    error_code='missing_token', reauth_required=True)
    if not force and not _is_expired(record, now=now):
        return record
    try:
        observation_store.record_refresh_attempt(credential_id=credential_id,
            provider=PROVIDER, auth_mode=AUTH_MODE, observed_at=now)
    except Exception:
        raise _error('OAuth refresh status is unavailable; retry later', 'protocol_incompatible') from None
    try:
        renewed = (client or OfficialOAuthClient()).refresh(record, now=now)
    except ChatGPTOAuthLoginError as exc:
        terminal = exc.error_code in {'invalid_grant', 'invalid_token'}
        if terminal:
            try:
                _save(token_store, credential_id, _signed_out(record))
            except Exception:
                raise _error('Invalid local token could not be cleared', 'token_store_unavailable') from None
        code = 'invalid_grant' if terminal else ('transport_error' if
            exc.error_code == 'transport_error' or (exc.status_code or 0) >= 500
            or exc.status_code == 429 else 'protocol_incompatible')
        _record_refresh_error(observation_store, credential_id=credential_id, error_code=code,
                              detail='Official ChatGPT refresh failed', observed_at=now)
        raise ChatGPTOAuthLoginError('Official ChatGPT refresh failed', error_code=code,
                                    reauth_required=terminal) from None
    try:
        _save(token_store, credential_id, renewed)
    except Exception:
        raise _error('Official refreshed token could not be stored', 'token_store_unavailable') from None
    try:
        observation_store.record_refresh_success(credential_id=credential_id,
            provider=PROVIDER, auth_mode=AUTH_MODE, observed_at=now)
    except Exception:
        logger.warning('Official refresh succeeded but its observation could not be stored')
    return renewed


def sign_out_official(*, credential_id, token_store, credential_store, observation_store,
                      client=None, sleep=time.sleep):
    with oauth_credential_lock(credential_id):
        record = _load(token_store, credential_id)
        if not is_official_record(record):
            raise _error('This is not an official ChatGPT registration')
        try:
            ModelDiscoveryCache(credential_store.db_path).delete_scope(
                provider=PROVIDER, credential_id=credential_id, auth_mode=AUTH_MODE)
        except Exception:
            raise _error('Discovery cache could not be cleared; sign-out was not started') from None
        # Stop dispatch while remote revocation is pending; keep its token only
        # in this owner-locked call, never in the persisted signed-out record.
        try:
            _save(token_store, credential_id, _signed_out(record))
        except Exception:
            raise _error('Local sign-out could not be confirmed', 'token_store_unavailable') from None
        confirmed = False
        oauth = client or OfficialOAuthClient()
        if record.refresh_token:
            for attempt in range(2):
                try:
                    confirmed = oauth.revoke(record)
                    break
                except ChatGPTOAuthLoginError as exc:
                    retryable = exc.error_code == 'transport_error' or (exc.status_code or 0) >= 500
                    if not retryable or attempt:
                        break
                    sleep(.25)
        try:
            observation_store.delete_credential_observations(credential_id)
        except Exception:
            logger.warning('Official sign-out cleared tokens but observations could not be removed')
        return {'revocation_confirmed': confirmed}
