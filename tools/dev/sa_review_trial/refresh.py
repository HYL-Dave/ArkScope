"""Local store proxies, not global auth hooks or authority to sign in."""

from datetime import datetime
import sys
from threading import RLock

from src.auth_drivers.chatgpt_oauth_login import _is_expired
from src.auth_drivers.chatgpt_official_transport import (
    refresh_review_registration, require_current_registration,
)
from src.auth_drivers.chatgpt_registration import require_plan_permission
from src.auth_drivers.chatgpt_sign_in import _save, refresh_official_locked
from src.auth_drivers.token_store import StoredTokenRecord
from src.sa.article_review_route import _oauth_revision


class TrialGuardViolation(BaseException):
    """Must escape provider Exception handlers; the grant is already closed."""


def official_refresh_preflight(record, *, now):
    """Classify an already loaded record. No stores, refresh, login or issuance."""
    unavailable = dict(status="unavailable", refresh_eligible=False)
    try:
        if (type(record) is not StoredTokenRecord or not record.refresh_token
                or not record.expires_at):
            return unavailable
        require_plan_permission(record)
        expiry = datetime.fromisoformat(record.expires_at.replace("Z", "+00:00"))
        if expiry.tzinfo is None:
            return unavailable
        expired = _is_expired(record, now=now)
    except Exception:
        return unavailable
    return dict(status="refresh_required" if expired else "ready", refresh_eligible=True)


class TrialStoreGuard:
    def __init__(self, *, credential_store, token_store, on_violation):
        self.lock = RLock()
        self._on_violation = on_violation
        self._blocked = None
        self.credential_store = _ReadOnlyCredentials(credential_store, self)
        self.token_store = _Tokens(token_store, self)

    def _deny(self, code):
        with self.lock:
            self._blocked = self._blocked or code
            self._on_violation(self._blocked.removeprefix("trial_"))
            raise TrialGuardViolation(self._blocked) from None

    def block_settings_write(self, *args, **kwargs):
        self._deny("trial_settings_write_forbidden")

    def check(self):
        with self.lock:
            if self._blocked:
                self._deny(self._blocked)

    def for_attempt(self, admission, *, allowed_credential_id):
        return _Tokens(self.token_store._store, self, admission, allowed_credential_id)


class _ReadOnlyCredentials:
    def __init__(self, store, guard):
        self._store, self._guard = store, guard

    def get(self, credential_id):
        return self._store.get(credential_id)

    def list(self, provider=None):
        return self._store.list(provider)

    def __getattr__(self, name):
        self._guard.block_settings_write()


class _Tokens:
    def __init__(self, store, guard, admission=None, allowed_credential_id=None):
        self._store, self._guard = store, guard
        self._admission, self._allowed_id = admission, allowed_credential_id
        self._active = admission is not None
        self._save_started = False
        self.refresh_completed = False

    def load(self, **kwargs):
        caller = sys._getframe(1)
        try:
            official_refresh = caller.f_code is refresh_review_registration.__code__
            if official_refresh:
                with self._guard.lock:
                    admission = self._refresh_scope(**kwargs)
                    if caller.f_locals.get("binding") is not admission.route.binding:
                        self._guard._deny("trial_token_save_forbidden")
            record = self._store.load(**kwargs)
            if official_refresh:
                with self._guard.lock:
                    self._refresh_scope(**kwargs)
            if (self._admission is not None
                    and caller.f_code is require_current_registration.__code__
                    and caller.f_locals.get("token_store") is self):
                with self._guard.lock:
                    if not self._active or self._guard._blocked:
                        self._guard._deny("trial_token_save_forbidden")
                    if record is None or record != caller.f_locals.get("record"):
                        self._guard._deny("trial_credential_changed")
                    # This checkpoint occurs only after the official refresh returns.
                    self.refresh_completed = True
        finally:
            del caller
        return record

    def status(self, **kwargs):
        return self._store.status(**kwargs)

    def delete(self, **kwargs):
        self._guard._deny("trial_token_delete_forbidden")

    def revoke(self):
        with self._guard.lock:
            self._active = False

    def _refresh_scope(self, *, provider, auth_mode, credential_id):
        # The caller holds the guard lock. Only memory checks belong here.
        admission = self._admission
        if (self._guard._blocked or not self._active or self._save_started
                or admission is None or not admission.active
                or (provider, auth_mode, credential_id) != ("openai", "chatgpt_oauth", self._allowed_id)
                or admission.route.provenance.adapter != "chatgpt"
                or credential_id != admission.route.provenance.credential_id):
            self._guard._deny("trial_token_save_forbidden")
        return admission

    def save(self, *, provider, auth_mode, credential_id, record):
        with self._guard.lock:
            admission = self._refresh_scope(provider=provider, auth_mode=auth_mode, credential_id=credential_id)

            # Pin the immediate call chain and the actual renewed object, not a
            # filename, a stack-name match, or a reusable "refresh armed" flag.
            caller = sys._getframe(1)
            refresh = caller.f_back
            review = refresh.f_back if refresh else None
            try:
                if (caller.f_code is not _save.__code__
                        or caller.f_locals.get("store") is not self
                        or refresh is None or refresh.f_code is not refresh_official_locked.__code__
                        or refresh.f_locals.get("token_store") is not self
                        or refresh.f_locals.get("renewed") is not record
                        or review is None or review.f_code is not refresh_review_registration.__code__
                        or review.f_locals.get("binding") is not admission.route.binding):
                    self._guard._deny("trial_token_save_forbidden")
                previous = refresh.f_locals.get("record")
            finally:
                del caller, refresh, review

        runner = admission.runner
        try:
            admission.check(admission.route, admission.request)
            current = self._store.load(provider=provider, auth_mode=auth_mode, credential_id=credential_id)
            if current != previous or type(record) is not StoredTokenRecord or not record.refresh_token:
                self._guard._deny("trial_credential_changed")
            require_plan_permission(record)
            if _oauth_revision(credential_id, auth_mode, record) != admission.route.provenance.auth_revision:
                self._guard._deny("trial_credential_changed")
        except Exception:
            self._guard._deny("trial_credential_changed")

        try:
            with self._guard.lock:
                self._refresh_scope(provider=provider, auth_mode=auth_mode, credential_id=credential_id)
                runner.ledger.refresh_save_started(runner.authorization_id, admission.key, at=runner.clock())
                self._save_started = True
            # Admission is now committed and journaled. Revocation must not wait
            # for this backend operation, which cannot be cancelled atomically.
            try:
                self._store.save(provider=provider, auth_mode=auth_mode, credential_id=credential_id, record=record)
            except BaseException:
                runner.ledger.refresh_save_finished(runner.authorization_id, admission.key,
                    at=runner.clock(), saved=False)
                raise
            runner.ledger.refresh_save_finished(runner.authorization_id, admission.key,
                at=runner.clock(), saved=True)
        except BaseException:
            self._guard._deny("trial_token_save_failed")
