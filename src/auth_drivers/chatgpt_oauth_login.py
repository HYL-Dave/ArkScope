"""S3 — in-app ChatGPT/Codex OAuth login (PKCE) core for ArkScope.

ArkScope runs its OWN OAuth flow — no Codex CLI. Grounded in Novelloom's PROVEN
`chatgpt_oauth_login.py`. This module is the offline-TDD-able CORE:

  start_login()                  -> generate state + PKCE, stash the verifier in a
                                    short-TTL in-memory state store, return the auth_url.
  complete_login(state, code)    -> validate state -> exchange code+verifier for tokens
                                    -> write a CredentialStore metadata row + the token
                                    to the token-store (rollback on store-write failure)
                                    -> return masked metadata (NEVER the token).
  refresh_if_needed(credential_id) -> refresh only when expired (5-min buffer), under a
                                    per-credential lock; failures RAISE (no silent fallback).

Boundaries (per LLM_AUTH_DRIVER_PLAN.md "OAuth Login Fallback"): state mismatch / expiry,
PKCE mismatch, token exchange 400/401, incomplete tokens, refresh failure, and token-store
write failure all FAIL — none is ever masked by a fallback. The loopback HTTP server +
FastAPI routes + Settings UI are thin transport on top of this core; the copy-code path
reuses `complete_login` unchanged (it only changes how the code is delivered).

The OAuth `client_id` is the Codex app id (OpenAI exposes no third-party ChatGPT-OAuth
registration) — this is the documented "compatibility / reverse-engineered" path.
Token exchange + refresh go through monkeypatchable seams so this core needs no network.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import math
import os
import re
import secrets
import stat
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from urllib import error, request
from urllib.parse import parse_qs, urlencode, urlparse

from src.subscription_plan import normalize_subscription_plan

from .probe_harness import redact
from .token_store import StoredTokenRecord

# --- OAuth params (Codex-compatibility — borrowed client registration) ---------
OAUTH_CLIENT_ID = "app_EMoamEEZ73f0CkXaXp7hrann"  # Codex app id; no 3rd-party ChatGPT-OAuth app exists
OAUTH_AUTHORIZATION_URL = "https://auth.openai.com/oauth/authorize"
OAUTH_TOKEN_URL = "https://auth.openai.com/oauth/token"
OAUTH_REDIRECT_PORT = 1455
OAUTH_REDIRECT_URI = f"http://localhost:{OAUTH_REDIRECT_PORT}/auth/callback"  # fixed by the client_id
OAUTH_SCOPES = "openid profile email offline_access api.connectors.read api.connectors.invoke"
ORIGINATOR = "arkscope"

PROVIDER = "openai"
AUTH_MODE = "chatgpt_oauth"
_STATE_TTL = timedelta(minutes=10)
_EXPIRY_BUFFER = timedelta(minutes=5)
DEFAULT_OAUTH_LOCK_TIMEOUT_SECONDS = 45.0
_OAUTH_LOCK_POLL_SECONDS = 0.025


logger = logging.getLogger(__name__)


class ChatGPTOAuthLoginError(RuntimeError):
    """A login/refresh failure. Routes map it to an HTTP error; it NEVER carries a token.

    `status_code` carries the upstream HTTP status when one exists (set by
    `_http_post`; None for transport/parse failures). `reauth_required` marks
    failures only a fresh browser login can repair (set by `refresh_if_needed`:
    missing/unrefreshable stored tokens and invalid-grant-family refresh
    rejections); wiring and transient transport failures stay False."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        reauth_required: bool = False,
        error_code: str | None = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.reauth_required = reauth_required
        self.error_code = error_code


def provider_error_requires_reauth(exc: BaseException) -> bool:
    """Return whether a backend failure proves the OAuth login is invalid.

    Permission, model, rate-limit, and transport failures are not evidence that
    signing in again will help. OpenAI SDK authentication failures normally
    carry HTTP 401; the type-name fallback covers compatible SDK wrappers that
    omit the status attribute.
    """
    status_code = getattr(exc, "status_code", None)
    return status_code == 401 or (
        status_code is None and type(exc).__name__ == "AuthenticationError"
    )


# --- PKCE + state -------------------------------------------------------------
def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def generate_pkce_pair() -> tuple[str, str]:
    """Return (code_verifier, S256 code_challenge)."""
    verifier = _b64url(secrets.token_bytes(64))
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    return verifier, challenge


def generate_state() -> str:
    return _b64url(secrets.token_bytes(32))


def build_authorize_url(*, state: str, code_challenge: str) -> str:
    params = {
        "response_type": "code",
        "client_id": OAUTH_CLIENT_ID,
        "redirect_uri": OAUTH_REDIRECT_URI,
        "scope": OAUTH_SCOPES,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "state": state,
        "id_token_add_organizations": "true",
        "codex_cli_simplified_flow": "true",
        "originator": ORIGINATOR,
    }
    return f"{OAUTH_AUTHORIZATION_URL}?{urlencode(params)}"


@dataclass
class _PendingLogin:
    # repr=False so the PKCE code_verifier never renders in a repr/log/exception
    code_verifier: str = field(repr=False)
    expires_at: datetime = field()
    # The "set this credential active on completion?" choice is made at START and
    # carried here, so the SERVER-SIDE loopback callback honors it (it is not a
    # client cosmetic the callback path could bypass). Unified-activation policy.
    make_active: bool = field(default=True)
    # S3 re-login: when set, completion replaces THIS credential's token in
    # place (no new row). Carried in pending state exactly like make_active so
    # BOTH completion paths (loopback + copy-code) honor it.
    relogin_credential_id: str | None = field(default=None)


class _StateStore:
    """Short-TTL in-memory map state -> pending login (holds the PKCE verifier). The
    verifier NEVER touches the token-store or any response; entries are single-use."""

    def __init__(self) -> None:
        self._d: dict[str, _PendingLogin] = {}
        self._lock = threading.Lock()  # FastAPI route + loopback callback may run on different threads

    def put(self, state: str, code_verifier: str, *, expires_at: datetime, make_active: bool = True,
            relogin_credential_id: str | None = None) -> None:
        with self._lock:
            self._d[state] = _PendingLogin(
                code_verifier=code_verifier, expires_at=expires_at, make_active=make_active,
                relogin_credential_id=relogin_credential_id,
            )

    def pop(self, state: str, *, now: datetime) -> _PendingLogin | None:
        with self._lock:
            pending = self._d.pop(state, None)  # single-use: remove on any lookup
        if pending is None or now >= pending.expires_at:
            return None
        return pending

    def discard(self, state: str) -> None:
        # Evict a pending login (cancel): a later loopback callback's complete_login
        # then pops None → raises → no credential created. Idempotent.
        with self._lock:
            self._d.pop(state, None)


_STATE_STORE = _StateStore()


def start_login(*, now: datetime | None = None, state_store: _StateStore | None = None, make_active: bool = False,
                relogin_credential_id: str | None = None) -> dict:
    """Begin a login: mint state + PKCE, stash the verifier (+ the make_active choice),
    return the authorize URL. The response is safe to expose — it carries the
    code_challenge, never the verifier. `make_active` is carried in the pending state
    so the loopback callback completion honors it. Default FALSE (unified-activation
    policy): adding a credential never silently switches the active one — callers opt in.
    `relogin_credential_id` (S3) marks this login as an IN-PLACE token replacement for
    that existing chatgpt_oauth credential — validated again at completion."""
    now = now or datetime.now(timezone.utc)
    store = state_store if state_store is not None else _STATE_STORE
    verifier, challenge = generate_pkce_pair()
    state = generate_state()
    expires_at = now + _STATE_TTL
    store.put(state, verifier, expires_at=expires_at, make_active=make_active,
              relogin_credential_id=relogin_credential_id)
    return {
        "auth_url": build_authorize_url(state=state, code_challenge=challenge),
        "state": state,
        "expires_at": expires_at.isoformat(),
        "manual_code_supported": True,
    }


def extract_code_from_redirect_url(redirect_url: str) -> dict:
    """Pull {code, state} out of a pasted redirect URL (copy-code fallback). An OAuth
    `error` param or a missing code FAILS — it is not swallowed."""
    params = parse_qs(urlparse(redirect_url).query)
    if "error" in params:
        raise ChatGPTOAuthLoginError(f"OAuth error in redirect: {redact(params['error'][0])}")
    code = params.get("code", [None])[0]
    if not code:
        raise ChatGPTOAuthLoginError("the redirect URL is missing the authorization code")
    return {"code": code, "state": params.get("state", [None])[0]}


# --- error-body redaction (a backend/proxy could echo a secret) ----------------
# Redact the VALUE of any known-secret field by key, regardless of length/charset —
# the generic length/entropy heuristics in probe_harness.redact() can miss a short or
# oddly-shaped echo (e.g. a `code_verifier` value), so this fail-closed key pass runs
# FIRST, then redact() is the catch-all. Longer keys precede shorter so `code` can't
# shadow `code_verifier` (the closing quote already anchors it; ordering is belt-and-braces).
_SECRET_FIELD_RE = re.compile(
    r'("(?:code_verifier|code_challenge|access_token|refresh_token|id_token|'
    r'client_secret|authorization|code|secret|token)"\s*:\s*)"[^"]*"',
    re.I,
)


def _redact_oauth_error(text: str) -> str:
    """Strip known-secret field values, then fail-closed redact, then bound the length."""
    scrubbed = _SECRET_FIELD_RE.sub(r'\1"[REDACTED]"', text)
    return redact(scrubbed)[:200]


# --- token exchange / refresh (monkeypatchable seams) -------------------------
def _http_post(url: str, *, data: bytes, content_type: str, what: str) -> dict:
    req = request.Request(url, data=data, headers={"Content-Type": content_type}, method="POST")
    try:
        with request.urlopen(req, timeout=30) as resp:
            value = json.loads(resp.read())
    except error.HTTPError as exc:
        # A token-exchange/refresh error body could echo the code/code_verifier/
        # refresh_token (proxy, mock, or a future backend). Keep the status, but
        # fail-closed redact the body before it reaches a route/UI/log.
        detail = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
        raise ChatGPTOAuthLoginError(
            f"ChatGPT OAuth {what} failed ({exc.code}): {_redact_oauth_error(detail)}",
            status_code=exc.code,
        ) from None
    except (OSError, json.JSONDecodeError) as exc:
        raise ChatGPTOAuthLoginError(f"ChatGPT OAuth {what} failed: {_redact_oauth_error(str(exc))}") from None
    if not isinstance(value, dict):
        raise ChatGPTOAuthLoginError(f"ChatGPT OAuth {what} failed: expected a JSON object")
    return value


def _exchange_authorization_code(*, code: str, code_verifier: str) -> dict:  # seam for tests
    return _http_post(
        OAUTH_TOKEN_URL,
        data=urlencode({
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": OAUTH_REDIRECT_URI,
            "client_id": OAUTH_CLIENT_ID,
            "code_verifier": code_verifier,
        }).encode(),
        content_type="application/x-www-form-urlencoded",
        what="token exchange",
    )


def _refresh_token_grant(*, refresh_token: str) -> dict:  # seam for tests
    return _http_post(
        OAUTH_TOKEN_URL,
        data=json.dumps({
            "client_id": OAUTH_CLIENT_ID,
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
        }).encode(),
        content_type="application/json",
        what="refresh",
    )


# --- JWT claim/expiry extraction ----------------------------------------------
def _str(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _decode_jwt_payload(token: str) -> dict:
    parts = token.split(".")
    if len(parts) != 3:
        raise ChatGPTOAuthLoginError("invalid JWT: expected header.payload.signature")
    payload = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        value = json.loads(base64.urlsafe_b64decode(payload))
    except (ValueError, TypeError):
        # static message + `from None`: never interpolate/chain anything derived from the
        # JWT segment (defense-in-depth; this is swallowed by both callers regardless).
        raise ChatGPTOAuthLoginError("invalid JWT payload") from None
    if not isinstance(value, dict):
        raise ChatGPTOAuthLoginError("invalid JWT payload: expected an object")
    return value


def _extract_access_token_expiry(access_token: str) -> str | None:
    try:
        payload = _decode_jwt_payload(access_token)
    except ChatGPTOAuthLoginError:
        return None
    exp = payload.get("exp")
    if isinstance(exp, (int, float)):
        return datetime.fromtimestamp(float(exp), tz=timezone.utc).isoformat()
    return None


def _extract_id_token_claims(id_token: str) -> dict:
    try:
        payload = _decode_jwt_payload(id_token)
    except ChatGPTOAuthLoginError:
        return {}
    auth_claims = payload.get("https://api.openai.com/auth", {})
    if not isinstance(auth_claims, dict):
        auth_claims = {}
    return {
        "account_id": _str(auth_claims.get("chatgpt_account_id")),
        "plan_type": _str(auth_claims.get("chatgpt_plan_type")),
    }


def _account_label(plan_type: str) -> str:
    # NON-PII display label (no email) — raw account internals stay in the token metadata.
    return f"ChatGPT {plan_type}".strip() if plan_type else "ChatGPT subscription"


def _token_response_to_record(
    resp: dict, *, observed_at: datetime | None = None
) -> tuple[StoredTokenRecord, str, str]:
    access = _str(resp.get("access_token"))
    refresh = _str(resp.get("refresh_token"))
    id_token = _str(resp.get("id_token"))
    if not access or not refresh:
        raise ChatGPTOAuthLoginError("OAuth token exchange returned incomplete token data (missing access/refresh token)")
    claims = _extract_id_token_claims(id_token) if id_token else {}
    plan_type = claims.get("plan_type", "")
    label = _account_label(plan_type)
    record = StoredTokenRecord(
        access_token=access,
        refresh_token=refresh,
        expires_at=_extract_access_token_expiry(access),
        plan_type=plan_type or None,
        plan_observed_at=(
            _plan_observation_time(observed_at).isoformat() if plan_type else None
        ),
        account_label=label,
        metadata={"account_id": claims.get("account_id", ""), "id_token": id_token},
    )
    return record, plan_type, label


def complete_login(
    *,
    state: str,
    code: str,
    credential_store: Any,
    token_store: Any,
    alias: str = "ChatGPT subscription",
    now: datetime | None = None,
    state_store: _StateStore | None = None,
    exchange: Callable[..., dict] | None = None,
    invalidate_relogin_cache: Callable[[str], int] | None = None,
    observation_store: Any | None = None,
) -> dict:
    """Finish a login (used by BOTH the loopback callback and the copy-code paste). Returns
    masked metadata only — the token is NEVER echoed. Any failure raises; nothing is left
    half-built (a token-store write failure rolls back the credential row). The
    make_active choice comes from the pending state (set at start_login), NOT an arg —
    so the server-side callback completion can't bypass it.

    When the pending state carries `relogin_credential_id` (S3), completion REPLACES that
    credential's token in place instead of creating a row — see `_complete_relogin`.
    `invalidate_relogin_cache` (the manager-supplied discovery-cache invalidator) is
    REQUIRED for that path and unused for creates."""
    now = now or datetime.now(timezone.utc)
    store = state_store if state_store is not None else _STATE_STORE
    pending = store.pop(state, now=now)
    if pending is None:
        raise ChatGPTOAuthLoginError("OAuth state is unknown or expired — the login was not started here or it timed out")

    exchange = exchange or _exchange_authorization_code
    resp = exchange(code=code, code_verifier=pending.code_verifier)  # 400/401 raises — NO fallback; BEFORE any lock
    record, plan_type, label = _token_response_to_record(resp, observed_at=now)

    if pending.relogin_credential_id:
        return _complete_relogin(
            target=pending.relogin_credential_id, record=record, plan_type=plan_type, label=label,
            credential_store=credential_store, token_store=token_store,
            invalidate_relogin_cache=invalidate_relogin_cache,
            observation_store=observation_store,
        )

    cred = credential_store.add_oauth_credential(
        provider=PROVIDER, auth_mode=AUTH_MODE, alias=alias, make_active=pending.make_active,
        expires_at=None, account_label=label,
    )
    cid = f"local:{cred.id}"
    try:
        token_store.save(provider=PROVIDER, auth_mode=AUTH_MODE, credential_id=cid, record=record)
    except Exception:  # noqa: BLE001 — roll back so no half-built credential remains
        credential_store.delete(cid)
        # `from None`: the cause (a token_store.save failure) can wrap the full serialized
        # record; the message is static, so sever the chain rather than carry that cause.
        raise ChatGPTOAuthLoginError("failed to store the token securely; nothing was saved") from None

    return {
        "credential_id": cid,
        "alias": cred.alias,
        "expires_at": record.expires_at,
        "account_label": cred.account_label,
        "plan_type": plan_type,
    }


def _complete_relogin(
    *,
    target: str,
    record: StoredTokenRecord,
    plan_type: str,
    label: str,
    credential_store: Any,
    token_store: Any,
    invalidate_relogin_cache: Callable[[str], int] | None,
    observation_store: Any | None,
) -> dict:
    """In-place token replacement for an EXISTING openai chatgpt_oauth credential
    (plan D2/D3). Ordering inside the lifecycle lock: re-validate the target →
    clear its discovery cache (old-account entitlement must not survive) → save
    the new token → refresh row metadata. Atomicity is the INVERSE of the create
    path: every failure leaves the OLD token in place (or removes the new one) —
    never a half-adopted login, never a fallback to creating a new row.
    alias and active are deliberately untouched."""
    if invalidate_relogin_cache is None:
        raise ChatGPTOAuthLoginError("re-login requires a discovery-cache invalidator; nothing was changed")
    with oauth_credential_lock(target):
        cred = credential_store.get(target)
        if cred is None or getattr(cred, "provider", None) != PROVIDER \
                or getattr(cred, "auth_type", None) != AUTH_MODE:
            raise ChatGPTOAuthLoginError(
                "re-login target is not an existing openai chatgpt_oauth credential; nothing was changed",
            )
        old_record = token_store.load(provider=PROVIDER, auth_mode=AUTH_MODE, credential_id=target)
        try:
            rows_deleted = invalidate_relogin_cache(target)
        except Exception:  # noqa: BLE001 — abort while token + metadata are untouched
            # An empty cache is safe (picker returns to never_discovered); a stale
            # one serving the previous account's entitlement is not.
            raise ChatGPTOAuthLoginError(
                "re-login aborted: could not clear the discovery cache; nothing was changed",
            ) from None
        if observation_store is not None:
            try:
                observation_store.delete_credential_observations(target)
            except Exception:  # noqa: BLE001 - old account observations cannot survive adoption
                raise ChatGPTOAuthLoginError(
                    "re-login aborted: could not clear prior OAuth observations; "
                    "the previous token is unchanged",
                ) from None
        try:
            token_store.save(provider=PROVIDER, auth_mode=AUTH_MODE, credential_id=target, record=record)
        except Exception:  # noqa: BLE001 — static message; never carry the record via the cause
            raise ChatGPTOAuthLoginError("failed to store the new token; the previous token is unchanged") from None
        try:
            updated = credential_store.update(target, account_label=label)
        except Exception as exc:
            compensated = _rollback_relogin_token(target=target, old_record=old_record, token_store=token_store)
            # The ORIGINAL metadata error stays the cause; the message is redacted+bounded
            # and reports the REAL compensation outcome (F2: never claim a rollback
            # that did not land).
            raise ChatGPTOAuthLoginError(
                f"re-login metadata update failed: {redact(str(exc))[:200]}; "
                f"{_relogin_rollback_outcome(compensated, old_record)}",
            ) from exc
        if updated is None:
            compensated = _rollback_relogin_token(target=target, old_record=old_record, token_store=token_store)
            raise ChatGPTOAuthLoginError(
                "re-login target row vanished during completion; "
                f"{_relogin_rollback_outcome(compensated, old_record)}",
            )
        return {
            "credential_id": target,
            "alias": updated.alias,
            "expires_at": record.expires_at,
            "account_label": updated.account_label,
            "plan_type": plan_type,
            "relogin": True,
            "discovery_cache_cleared": True,
            "discovery_cache_rows_deleted": rows_deleted,
        }


def _rollback_relogin_token(*, target: str, old_record: StoredTokenRecord | None, token_store: Any) -> bool:
    """Best-effort compensation for a failed re-login after the new token landed:
    restore the old record, or drop the new one when none existed. Returns
    whether the compensation LANDED. A rollback failure is LOGGED and never
    replaces the original error — a double storage failure cannot honestly
    promise a clean terminal state."""
    try:
        if old_record is not None:
            token_store.save(provider=PROVIDER, auth_mode=AUTH_MODE, credential_id=target, record=old_record)
            return True
        if token_store.delete(provider=PROVIDER, auth_mode=AUTH_MODE, credential_id=target):
            return True
        # Round-5 MF2: keyring-shaped stores collapse backend exceptions into
        # False — treat it as UNPROVEN unless a verify-read shows nothing is
        # stored (then the terminal state is clean and removal counts).
        try:
            still_there = token_store.load(
                provider=PROVIDER, auth_mode=AUTH_MODE, credential_id=target,
            ) is not None
        except Exception:  # noqa: BLE001 — unverifiable → fail closed
            still_there = True
        if still_there:
            logger.warning(
                "re-login rollback unproven for %s; the token store may still hold the new token",
                target,
            )
            return False
        return True
    except Exception:  # noqa: BLE001
        logger.warning(
            "re-login rollback failed for %s; the token store may still hold the new token",
            target, exc_info=True,
        )
        return False


def _relogin_rollback_outcome(compensated: bool, old_record: StoredTokenRecord | None) -> str:
    """The honest one-liner for a failed re-login's terminal token state (F2)."""
    if not compensated:
        return "the token store may still hold the new token"
    return "the previous token was restored" if old_record is not None else "the new token was removed"


# --- refresh ------------------------------------------------------------------
_refresh_locks: dict[str, threading.Lock] = {}
_refresh_locks_guard = threading.Lock()


def _lock_for(credential_id: str) -> threading.Lock:
    with _refresh_locks_guard:
        lock = _refresh_locks.get(credential_id)
        if lock is None:
            lock = threading.Lock()
            _refresh_locks[credential_id] = lock
        return lock


def _oauth_lock_path(credential_id: str) -> Path:
    if not isinstance(credential_id, str) or not credential_id.strip():
        raise ChatGPTOAuthLoginError(
            "OAuth credential lifecycle lock is unavailable; retry later",
            error_code="oauth_lock_busy",
        )
    configured = os.environ.get("ARKSCOPE_LOCK_DIR")
    if configured:
        root = Path(configured) / "oauth_credentials"
    else:
        profile_db = Path(
            os.environ.get("ARKSCOPE_PROFILE_DB")
            or Path(__file__).resolve().parents[2] / "data" / "profile_state.db"
        )
        root = profile_db.parent / "locks" / "oauth_credentials"
    digest = hashlib.sha256(credential_id.encode("utf-8")).hexdigest()
    return root / f"credential-{digest}.lock"


def _lock_unavailable() -> ChatGPTOAuthLoginError:
    return ChatGPTOAuthLoginError(
        "OAuth credential lifecycle is busy or unavailable; retry later",
        reauth_required=False,
        error_code="oauth_lock_busy",
    )


def _open_oauth_lock_fd(path: Path) -> int:
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        parent_mode = path.parent.lstat().st_mode
        if stat.S_ISLNK(parent_mode) or not stat.S_ISDIR(parent_mode):
            raise OSError("invalid OAuth lock directory")
        os.chmod(path.parent, 0o700)
        flags = os.O_RDWR | os.O_CREAT
        flags |= getattr(os, "O_CLOEXEC", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags, 0o600)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError("invalid OAuth lock file")
            os.fchmod(fd, 0o600)
        except BaseException:
            os.close(fd)
            raise
        return fd
    except (OSError, ValueError):
        raise _lock_unavailable() from None


@contextmanager
def oauth_credential_lock(
    credential_id: str,
    *,
    timeout: float = DEFAULT_OAUTH_LOCK_TIMEOUT_SECONDS,
):
    """The per-credential lifecycle lock (plan D2): token refresh, re-login
    completion, and ChatGPT-OAuth credential deletion all serialize on it, so a
    stale in-flight refresh can never clobber a freshly authorized token or
    resurrect a deleted one. The thread lock is paired with one profile-local
    POSIX flock whose filename contains only a credential-id digest. Both layers
    are bounded and fail closed; an unavailable or busy file lock never degrades
    to unlocked mutation. Never hold it across browser interaction or the
    authorization-code exchange; it covers completion/storage work only. The
    lock is NOT re-entrant — callers must not nest it for the same id."""
    try:
        bounded_timeout = float(timeout)
    except (TypeError, ValueError):
        raise _lock_unavailable() from None
    if bounded_timeout < 0 or not math.isfinite(bounded_timeout):
        raise _lock_unavailable()
    try:
        import fcntl
    except ImportError:
        raise _lock_unavailable() from None

    deadline = time.monotonic() + bounded_timeout
    thread_lock = _lock_for(credential_id)
    if not thread_lock.acquire(timeout=max(0.0, deadline - time.monotonic())):
        raise _lock_unavailable()

    fd: int | None = None
    file_held = False
    try:
        path = _oauth_lock_path(credential_id)
        fd = _open_oauth_lock_fd(path)
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                file_held = True
                break
            except BlockingIOError:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise _lock_unavailable() from None
                time.sleep(min(_OAUTH_LOCK_POLL_SECONDS, remaining))
            except OSError:
                raise _lock_unavailable() from None
        yield
    finally:
        if fd is not None:
            if file_held:
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    logger.warning("OAuth credential file-lock release failed", exc_info=True)
            try:
                os.close(fd)
            except OSError:
                logger.warning("OAuth credential lock fd close failed", exc_info=True)
        thread_lock.release()


def _token_generation_matches(before: StoredTokenRecord, after: StoredTokenRecord) -> bool:
    def values(record: StoredTokenRecord) -> tuple[str, str, str, str]:
        metadata = record.metadata or {}
        return (
            str(record.access_token or ""),
            str(record.refresh_token or ""),
            str(metadata.get("account_id") or ""),
            str(metadata.get("id_token") or ""),
        )

    return all(
        hmac.compare_digest(left, right)
        for left, right in zip(values(before), values(after))
    )


def _plan_observation_time(value: datetime | str | None) -> datetime:
    if value is None:
        observed = datetime.now(timezone.utc)
    elif isinstance(value, datetime):
        observed = value
    elif isinstance(value, str):
        try:
            observed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            raise ChatGPTOAuthLoginError(
                "ChatGPT plan observation time is invalid",
                error_code="protocol_incompatible",
            ) from None
    else:
        raise ChatGPTOAuthLoginError(
            "ChatGPT plan observation time is invalid",
            error_code="protocol_incompatible",
        )
    if observed.tzinfo is None:
        raise ChatGPTOAuthLoginError(
            "ChatGPT plan observation time is invalid",
            error_code="protocol_incompatible",
        )
    return observed.astimezone(timezone.utc)


def merge_chatgpt_plan_observation(
    record: StoredTokenRecord,
    *,
    plan_type: str,
    observed_at: datetime | str | None = None,
) -> StoredTokenRecord:
    """Merge one live account/read plan without touching token material."""
    normalized = normalize_subscription_plan(plan_type)
    if normalized is None:
        raise ChatGPTOAuthLoginError(
            "ChatGPT account plan is unavailable",
            error_code="account_plan_unavailable",
        )
    observed = _plan_observation_time(observed_at)
    if record.plan_observed_at:
        previous = _plan_observation_time(record.plan_observed_at)
        if previous >= observed:
            return record
    return replace(
        record,
        plan_type=normalized,
        plan_observed_at=observed.isoformat(),
        account_label=f"ChatGPT {normalized}",
    )


def persist_chatgpt_plan_observation(
    *,
    credential_id: str,
    token_store: Any,
    expected_record: StoredTokenRecord,
    plan_type: str,
    observed_at: datetime | str | None = None,
) -> StoredTokenRecord:
    """Persist a live plan only while the observed token generation is current."""
    with oauth_credential_lock(credential_id):
        try:
            current = token_store.load(
                provider=PROVIDER,
                auth_mode=AUTH_MODE,
                credential_id=credential_id,
            )
        except Exception:
            raise ChatGPTOAuthLoginError(
                "OAuth token store is unavailable; retry later",
                error_code="token_store_unavailable",
            ) from None
        if current is None or not _token_generation_matches(expected_record, current):
            raise ChatGPTOAuthLoginError(
                "OAuth credential changed while its account plan was being read",
                error_code="credential_changed_during_sync",
            )
        updated = merge_chatgpt_plan_observation(
            current,
            plan_type=plan_type,
            observed_at=observed_at,
        )
        if updated == current:
            return current
        try:
            token_store.save(
                provider=PROVIDER,
                auth_mode=AUTH_MODE,
                credential_id=credential_id,
                record=updated,
            )
        except Exception:
            raise ChatGPTOAuthLoginError(
                "OAuth account plan could not be stored; retry later",
                error_code="plan_observation_store_failed",
            ) from None
        return updated


def _is_expired(record: StoredTokenRecord, *, now: datetime) -> bool:
    if not record.expires_at:
        return False  # unknown expiry — don't auto-refresh; callers force before critical ops
    try:
        exp = datetime.fromisoformat(record.expires_at.replace("Z", "+00:00"))
    except ValueError:
        return False
    if exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    return now >= exp - _EXPIRY_BUFFER


def _refresh_response_to_record(
    resp: dict, prev: StoredTokenRecord, *, observed_at: datetime | None = None
) -> StoredTokenRecord:
    access = _str(resp.get("access_token")) or prev.access_token
    refresh = _str(resp.get("refresh_token")) or prev.refresh_token
    response_id_token = _str(resp.get("id_token"))
    id_token = response_id_token or _str((prev.metadata or {}).get("id_token"))
    # A retained ID token is storage material, not a new plan observation.
    claims = _extract_id_token_claims(response_id_token) if response_id_token else {}
    observed_plan = claims.get("plan_type") or ""
    plan_type = observed_plan or (prev.plan_type or "")
    return StoredTokenRecord(
        access_token=access,
        refresh_token=refresh,
        expires_at=_extract_access_token_expiry(access),
        plan_type=plan_type or None,
        plan_observed_at=(
            _plan_observation_time(observed_at).isoformat()
            if observed_plan
            else prev.plan_observed_at
        ),
        account_label=_account_label(plan_type) if plan_type else (prev.account_label or "ChatGPT subscription"),
        metadata={"account_id": claims.get("account_id") or (prev.metadata or {}).get("account_id", ""), "id_token": id_token},
    )


def _runtime_observation_store():
    from .oauth_status import OAuthObservationStore

    profile_db = Path(
        os.environ.get("ARKSCOPE_PROFILE_DB")
        or Path(__file__).resolve().parents[2] / "data" / "profile_state.db"
    )
    return OAuthObservationStore(profile_db)


def _refresh_error_code(exc: ChatGPTOAuthLoginError) -> str:
    if exc.error_code in {
        "invalid_grant",
        "missing_refresh_token",
        "missing_token",
        "oauth_lock_busy",
        "protocol_incompatible",
        "token_store_unavailable",
        "transport_error",
    }:
        return exc.error_code
    if exc.reauth_required or exc.status_code in (400, 401):
        return "invalid_grant"
    return "transport_error"


def _record_refresh_error(
    observation_store: Any,
    *,
    credential_id: str,
    error_code: str,
    detail: str,
    observed_at: datetime,
) -> None:
    try:
        observation_store.record_refresh_error(
            credential_id=credential_id,
            provider=PROVIDER,
            auth_mode=AUTH_MODE,
            error_code=error_code,
            detail=detail,
            observed_at=observed_at,
        )
    except Exception:  # noqa: BLE001 - never replace the classified auth failure
        logger.warning("OAuth refresh error witness could not be persisted")


def _sync_account_after_token_mutation(account_sync: Any | None, credential_id: str) -> None:
    if account_sync is None:
        return
    try:
        account_sync.sync(
            credential_id=credential_id,
            provider=PROVIDER,
            auth_mode=AUTH_MODE,
        )
    except Exception:  # noqa: BLE001 - account telemetry cannot roll back valid auth
        logger.warning("OAuth account sync failed after token mutation")


def refresh_if_needed(
    *,
    credential_id: str,
    token_store: Any,
    now: datetime | None = None,
    force: bool = False,
    refresh: Callable[..., dict] | None = None,
    observation_store: Any | None = None,
    account_sync: Any | None = None,
) -> StoredTokenRecord:
    """Return a fresh token record, refreshing iff expired (5-min buffer) or forced. Runs
    under a per-credential lock so concurrent agents don't double-refresh. A missing
    refresh_token or a failed refresh RAISES — never a silent fallback to a stale/other token.

    INTERNAL ONLY — the returned StoredTokenRecord carries the live access_token /
    refresh_token / id_token. A ROUTE MUST NEVER serialize this return value. The
    chatgpt_oauth driver reads only `record.access_token` for the Bearer header; any
    Settings/route surface exposes masked metadata only (the credential DTO or
    `token_store.status()`, which omit the secrets)."""
    now = now or datetime.now(timezone.utc)
    observations = observation_store or _runtime_observation_store()
    with oauth_credential_lock(credential_id):
        try:
            record = token_store.load(
                provider=PROVIDER,
                auth_mode=AUTH_MODE,
                credential_id=credential_id,
            )
        except Exception:  # noqa: BLE001 - token-store diagnostics may contain secrets
            _record_refresh_error(
                observations,
                credential_id=credential_id,
                error_code="token_store_unavailable",
                detail="token store unavailable",
                observed_at=now,
            )
            raise ChatGPTOAuthLoginError(
                "OAuth token store is unavailable; retry later",
                error_code="token_store_unavailable",
            ) from None
        if record is None:
            # An OAuth row without a stored token is only repairable by re-login.
            error = ChatGPTOAuthLoginError(
                "no stored token for this credential",
                reauth_required=True,
                error_code="missing_token",
            )
            _record_refresh_error(
                observations,
                credential_id=credential_id,
                error_code="missing_token",
                detail=str(error),
                observed_at=now,
            )
            raise error
        from .chatgpt_registration import is_official_record
        if is_official_record(record):
            from .chatgpt_sign_in import refresh_official_locked
            return refresh_official_locked(credential_id=credential_id, record=record,
                token_store=token_store, observation_store=observations, now=now, force=force)
        if not force and not _is_expired(record, now=now):
            return record
        if not record.refresh_token:
            error = ChatGPTOAuthLoginError(
                "cannot refresh: no refresh_token is stored for this credential",
                reauth_required=True,
                error_code="missing_refresh_token",
            )
            _record_refresh_error(
                observations,
                credential_id=credential_id,
                error_code="missing_refresh_token",
                detail=str(error),
                observed_at=now,
            )
            raise error
        try:
            observations.record_refresh_attempt(
                credential_id=credential_id,
                provider=PROVIDER,
                auth_mode=AUTH_MODE,
                observed_at=now,
            )
        except Exception:  # noqa: BLE001 - do not spend a rotating grant without a witness
            raise ChatGPTOAuthLoginError(
                "OAuth refresh status is unavailable; retry later",
                error_code="protocol_incompatible",
            ) from None
        refresh = refresh or _refresh_token_grant
        try:
            resp = refresh(refresh_token=record.refresh_token)  # failure raises — NO silent fallback
        except ChatGPTOAuthLoginError as exc:
            # Classify (plan D4): 401/400 on a refresh grant is the invalid-grant
            # family — the login itself is stale and only a fresh browser login
            # repairs it. Transport failures (status_code None) stay transient.
            exc.reauth_required = exc.reauth_required or exc.status_code in (400, 401)
            code = _refresh_error_code(exc)
            exc.error_code = code
            _record_refresh_error(
                observations,
                credential_id=credential_id,
                error_code=code,
                detail=str(exc),
                observed_at=now,
            )
            raise
        except Exception:  # noqa: BLE001 - unknown grant failure stays transient and redacted
            _record_refresh_error(
                observations,
                credential_id=credential_id,
                error_code="transport_error",
                detail="OAuth refresh transport failed",
                observed_at=now,
            )
            raise ChatGPTOAuthLoginError(
                "OAuth refresh transport failed; retry later",
                error_code="transport_error",
            ) from None
        try:
            new_record = _refresh_response_to_record(resp, record, observed_at=now)
        except Exception:  # noqa: BLE001 - malformed provider payload
            _record_refresh_error(
                observations,
                credential_id=credential_id,
                error_code="protocol_incompatible",
                detail="OAuth refresh response was incompatible",
                observed_at=now,
            )
            raise ChatGPTOAuthLoginError(
                "OAuth refresh response was incompatible; retry later",
                error_code="protocol_incompatible",
            ) from None
        try:
            token_store.save(
                provider=PROVIDER,
                auth_mode=AUTH_MODE,
                credential_id=credential_id,
                record=new_record,
            )
        except Exception:  # noqa: BLE001 - storage diagnostics may contain the record
            _record_refresh_error(
                observations,
                credential_id=credential_id,
                error_code="token_store_unavailable",
                detail="refreshed token could not be stored",
                observed_at=now,
            )
            raise ChatGPTOAuthLoginError(
                "failed to store the refreshed token; retry later",
                error_code="token_store_unavailable",
            ) from None
        try:
            observations.record_refresh_success(
                credential_id=credential_id,
                provider=PROVIDER,
                auth_mode=AUTH_MODE,
                observed_at=now,
            )
        except Exception:  # noqa: BLE001 - the valid token remains committed
            raise ChatGPTOAuthLoginError(
                "the token was refreshed but its status could not be recorded",
                error_code="protocol_incompatible",
            ) from None
    _sync_account_after_token_mutation(account_sync, credential_id)
    return new_record
