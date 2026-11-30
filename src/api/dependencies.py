"""
Dependency injection for the API layer.

Provides a singleton DataAccessLayer and ToolRegistry
that all route handlers share.
"""

from __future__ import annotations

import hmac
import logging
import os
import sqlite3
import threading
from concurrent.futures import Future, TimeoutError as FutureTimeoutError
from functools import lru_cache
from pathlib import Path

from src.tools.data_access import DataAccessLayer
from src.tools.registry import ToolRegistry, create_default_registry


logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def get_dal() -> DataAccessLayer:
    """Singleton DataAccessLayer instance. Auto-detects Supabase from .env."""
    return DataAccessLayer()


@lru_cache(maxsize=1)
def get_registry() -> ToolRegistry:
    """Singleton ToolRegistry with all tools registered."""
    return create_default_registry()


def get_security_lifecycle_read_service():
    """Read-only composition of the market and profile lifecycle stores."""
    from src.market_data_admin import resolve_market_db_path
    from src.tools.security_lifecycle_tools import SecurityLifecycleReadService

    return SecurityLifecycleReadService(
        market_db_path=resolve_market_db_path(),
        profile_db_path=_local_state_db_path(),
    )


def get_ticker_identity_service():
    """Request-owned ticker identity transition service."""
    from src.market_data_admin import resolve_market_db_path
    from src.ticker_identity_service import TickerIdentityService

    return TickerIdentityService(
        market_db_path=resolve_market_db_path(),
        profile_db_path=_local_state_db_path(),
    )


def get_security_lifecycle_store():
    """Request-owned profile-side investigation store."""
    from fastapi import HTTPException

    from src.security_lifecycle_investigation import SecurityLifecycleInvestigationStore
    from src.security_lifecycle_schema import (
        LifecycleSchemaMismatch,
        verify_profile_connection,
    )

    path = Path(_local_state_db_path())
    conn = None
    try:
        if not path.is_file():
            raise LifecycleSchemaMismatch("profile lifecycle schema is absent")
        conn = sqlite3.connect(
            f"file:{path.resolve()}?mode=rw",
            uri=True,
            timeout=10.0,
            check_same_thread=False,
        )
        verify_profile_connection(conn)
    except (OSError, sqlite3.Error, LifecycleSchemaMismatch):
        if conn is not None:
            conn.close()
        raise HTTPException(
            status_code=503,
            detail={
                "code": "security_lifecycle_profile_store_unavailable",
                "store": "profile",
            },
        ) from None
    try:
        yield SecurityLifecycleInvestigationStore(conn)
    finally:
        conn.close()


@lru_cache(maxsize=1)
def get_profile_store():
    """Singleton local profile-state store (SQLite).

    Holds user research-universe state (followed / archived / notes) — local,
    in the local profile store. Path overridable via ``ARKSCOPE_PROFILE_DB``; defaults
    to ``<repo>/data/profile_state.db``.
    """
    from src.profile_state import ProfileStateStore

    return ProfileStateStore(_local_state_db_path())


@lru_cache(maxsize=1)
def get_card_store():
    """Singleton local store for generated §2 AI card runs (same local SQLite).

    Auto-cached generated cards live alongside profile state in the local DB,
    in the local profile store. Path overridable via ``ARKSCOPE_PROFILE_DB``.
    """
    from src.card_runs import CardRunStore

    return CardRunStore(_local_state_db_path())


@lru_cache(maxsize=1)
def get_investor_profile_store():
    """Singleton Investor Profile store (same local SQLite as profile state).

    Track A personalization: durable investor profile + assistant stance live
    in the local profile database. Path overridable via
    ``ARKSCOPE_PROFILE_DB``.
    """
    from src.investor_profile import InvestorProfileStore

    return InvestorProfileStore(_local_state_db_path())


@lru_cache(maxsize=1)
def get_investor_calibration_store():
    """Singleton Investor Profile calibration journal/proposal store.

    Track A.5 calibration messages and inert proposals live in the same local
    profile DB as the approved investor profile. Raw calibration text is never
    research history and never a prompt input. Construction only asserts the
    startup-owned v2 schema; it never migrates or reconciles state.
    """
    from src.investor_profile_calibration import CalibrationStore

    return CalibrationStore(_local_state_db_path())


@lru_cache(maxsize=1)
def get_portfolio_store():
    """Singleton local portfolio/holdings store (same local SQLite profile DB)."""
    from src.portfolio_state import PortfolioStore

    return PortfolioStore(_local_state_db_path())


@lru_cache(maxsize=1)
def get_portfolio_observation_store():
    """Singleton append-only Portfolio capture observation store."""
    from src.portfolio_observations import PortfolioObservationStore

    return PortfolioObservationStore(_local_state_db_path())


@lru_cache(maxsize=1)
def get_portfolio_activity_store():
    """Singleton provider-free portfolio activity projection store."""
    from src.portfolio_activity import PortfolioActivityStore

    return PortfolioActivityStore(_local_state_db_path())


@lru_cache(maxsize=1)
def get_portfolio_capture_service():
    """Singleton Portfolio capture coordinator shared by routes and scheduler."""
    from src.portfolio_capture import PortfolioCaptureService
    from src.portfolio_capture_ibkr import read_ibkr_capture

    return PortfolioCaptureService(
        observations=get_portfolio_observation_store(),
        portfolio=get_portfolio_store(),
        reader=read_ibkr_capture,
        provider_readiness=_ibkr_capture_readiness,
        write_allowed=_portfolio_capture_write_allowed,
    )


def _ibkr_capture_readiness():
    from src.data_provider_config import (
        ProviderConfigMissing,
        require_provider_configured,
    )
    from src.portfolio_capture_types import ProviderReadiness

    try:
        require_provider_configured("ibkr", get_data_provider_store())
    except ProviderConfigMissing as exc:
        detail = exc.as_dict()
        return ProviderReadiness(
            configured=False,
            code=detail["code"],
            status=detail["status"],
            provider=detail["provider"],
            field=detail["field"],
        )
    return ProviderReadiness(configured=True)


def _portfolio_capture_write_allowed(action: str, detail: dict) -> bool:
    from src.api.permissions import require_profile_state_write

    require_profile_state_write(action, detail)
    return True


@lru_cache(maxsize=1)
def get_thread_store():
    """Singleton local store for AI 研究 conversation threads/messages (same local
    SQLite). Threads live alongside profile state in the local database."""
    from src.research_threads import ResearchThreadStore

    return ResearchThreadStore(_local_state_db_path())


@lru_cache(maxsize=1)
def get_run_store():
    """Singleton local store for server-owned AI 研究 runs/events.

    On process boot, any queued/running rows from a previous sidecar lifetime are
    reconciled from committed records so the UI never shows stale work as live.
    """
    from src.research_runs import ResearchRunStore
    from src.research_threads import ResearchThreadStore

    store = ResearchRunStore(_local_state_db_path())
    store.reconcile_interrupted(thread_store=ResearchThreadStore(_local_state_db_path()))
    return store


@lru_cache(maxsize=1)
def get_research_history_store():
    """Singleton read-only Research history projection over local state."""
    from src.research_history import ResearchHistoryStore
    from src.research_runs import ResearchRunStore
    from src.research_threads import ResearchThreadStore

    db_path = _local_state_db_path()
    ResearchThreadStore(db_path)
    ResearchRunStore(db_path)
    return ResearchHistoryStore(db_path)


@lru_cache(maxsize=1)
def get_credential_store():
    """Singleton local LLM credential store (same ignored local SQLite DB)."""
    from src.model_credentials import CredentialStore

    return CredentialStore(_local_state_db_path())


def require_active_runtime_auth(provider: str, *, store=None):
    """Translate local selection failures before an interactive operation writes or dispatches."""
    from fastapi import HTTPException
    from src.auth_drivers.runtime_binding import NoActiveCredential, RuntimeAuthUnavailable, capture_runtime_auth

    try:
        return capture_runtime_auth(provider, store=store)
    except NoActiveCredential:
        raise HTTPException(status_code=409, detail={
            "code": "missing_active_credential", "provider": provider,
            "message": "No active sign-in. Activate one for this provider in Settings.",
        }) from None
    except RuntimeAuthUnavailable:
        raise HTTPException(status_code=503, detail={"code": "runtime_auth_unavailable", "provider": provider}) from None


@lru_cache(maxsize=1)
def get_oauth_token_store():
    """Singleton OAuth token store for LLM subscription auth (keyring-first, with
    a flagged plaintext dev fallback). Holds the real OAuth/setup tokens — NEVER
    the credential DB. See src/auth_drivers/token_store.py."""
    from src.auth_drivers import get_token_store

    return get_token_store()


@lru_cache(maxsize=1)
def get_oauth_observation_store():
    """Singleton no-create view over bounded OAuth lifecycle observations."""
    from src.auth_drivers.oauth_status import OAuthObservationStore

    return OAuthObservationStore(_local_state_db_path())


class OAuthAccountSyncService:
    """One bounded account read per credential, shared by concurrent callers."""

    def __init__(
        self,
        *,
        observation_store,
        token_store,
        adapter,
        anthropic_adapter=None,
        wait_timeout_seconds: float = 35.0,
    ):
        self.observation_store = observation_store
        self.token_store = token_store
        self.adapter = adapter
        self.anthropic_adapter = anthropic_adapter
        self.wait_timeout_seconds = wait_timeout_seconds
        self._inflight: dict[str, Future] = {}
        self._inflight_guard = threading.Lock()

    def sync(self, *, credential_id: str, provider: str, auth_mode: str):
        from src.auth_drivers.oauth_status import cached_account_usage

        with self._inflight_guard:
            future = self._inflight.get(credential_id)
            leader = future is None
            if future is None:
                future = Future()
                self._inflight[credential_id] = future

        if not leader:
            try:
                return future.result(timeout=self.wait_timeout_seconds)
            except FutureTimeoutError:
                cached = cached_account_usage(credential_id, self.observation_store)
                return cached.model_copy(
                    update={"sync_status": "failed", "sync_error_code": "sync_busy"}
                )

        try:
            result = self._sync_once(
                credential_id=credential_id,
                provider=provider,
                auth_mode=auth_mode,
            )
            future.set_result(result)
            return result
        except BaseException as exc:
            future.set_exception(exc)
            raise
        finally:
            with self._inflight_guard:
                if self._inflight.get(credential_id) is future:
                    self._inflight.pop(credential_id, None)

    def _sync_once(self, *, credential_id: str, provider: str, auth_mode: str):
        from src.auth_drivers.anthropic_account_usage import AnthropicAccountUsageError
        from src.auth_drivers.codex_account_usage import CodexAccountUsageError
        from src.auth_drivers.chatgpt_oauth_login import oauth_credential_lock
        from src.auth_drivers.oauth_status import cached_account_usage

        cached = cached_account_usage(credential_id, self.observation_store)
        if provider == "openai" and auth_mode == "chatgpt_oauth":
            account_adapter = self.adapter
        elif (
            provider == "anthropic"
            and auth_mode == "claude_code_oauth"
            and self.anthropic_adapter is not None
        ):
            account_adapter = self.anthropic_adapter
        else:
            return cached.model_copy(
                update={
                    "sync_status": "unsupported",
                    "sync_error_code": "unsupported_auth_mode",
                }
            )
        try:
            record = self.token_store.load(
                provider=provider,
                auth_mode=auth_mode,
                credential_id=credential_id,
            )
        except Exception:  # noqa: BLE001 - token-store diagnostics are secret-adjacent
            return cached.model_copy(
                update={
                    "sync_status": "failed",
                    "sync_error_code": "token_store_unavailable",
                }
            )
        from src.auth_drivers.chatgpt_registration import is_official_record
        if provider == "openai" and is_official_record(record):
            return cached.model_copy(update={"snapshot": None, "sync_status": "unsupported",
                                             "sync_error_code": "official_usage_unverified"})
        if record is None or not getattr(record, "access_token", None):
            return cached.model_copy(
                update={"sync_status": "failed", "sync_error_code": "missing_token"}
            )
        try:
            observed_plan = None
            if provider == "openai":
                observation, observed_plan = account_adapter.read_account_usage_with_plan(
                    credential_id=credential_id,
                    record=record,
                )
            else:
                observation = account_adapter.read_account_usage(
                    credential_id=credential_id,
                    record=record,
                )
        except (AnthropicAccountUsageError, CodexAccountUsageError) as exc:
            return cached.model_copy(
                update={"sync_status": "failed", "sync_error_code": exc.code}
            )
        except Exception:  # noqa: BLE001 - never expose raw adapter/storage diagnostics
            return cached.model_copy(
                update={
                    "sync_status": "failed",
                    "sync_error_code": "adapter_unavailable",
                }
            )
        try:
            with oauth_credential_lock(credential_id):
                current = self.token_store.load(
                    provider=provider,
                    auth_mode=auth_mode,
                    credential_id=credential_id,
                )
                if current is None or not self._same_token_generation(record, current):
                    return cached.model_copy(
                        update={
                            "snapshot": None,
                            "sync_status": "failed",
                            "sync_error_code": "credential_changed_during_sync",
                        }
                    )
                if observed_plan is not None:
                    from src.auth_drivers.chatgpt_oauth_login import (
                        merge_chatgpt_plan_observation,
                    )

                    current = merge_chatgpt_plan_observation(
                        current,
                        plan_type=observed_plan,
                        observed_at=observation.observed_at,
                    )
                    try:
                        self.token_store.save(
                            provider=provider,
                            auth_mode=auth_mode,
                            credential_id=credential_id,
                            record=current,
                        )
                    except Exception:  # noqa: BLE001 - plan metadata is diagnostic only
                        logger.warning("ChatGPT plan diagnostic could not be stored")
                snapshot = self.observation_store.record_account_snapshot(
                    credential_id=credential_id,
                    provider=provider,
                    auth_mode=auth_mode,
                    observation=observation,
                )
        except Exception as exc:  # noqa: BLE001 - no lock/storage diagnostic leaves this layer
            error_code = getattr(exc, "error_code", None)
            return cached.model_copy(
                update={
                    "sync_status": "failed",
                    "sync_error_code": (
                        "sync_busy" if error_code == "oauth_lock_busy" else "adapter_unavailable"
                    ),
                }
            )
        return cached.model_copy(
            update={
                "snapshot": snapshot,
                "sync_status": "succeeded",
                "sync_error_code": None,
            }
        )

    @staticmethod
    def _same_token_generation(before, after) -> bool:
        def values(record):
            metadata = getattr(record, "metadata", None) or {}
            return (
                str(getattr(record, "access_token", None) or ""),
                str(getattr(record, "refresh_token", None) or ""),
                str(metadata.get("account_id") or ""),
                str(metadata.get("id_token") or ""),
            )

        return all(
            hmac.compare_digest(left, right)
            for left, right in zip(values(before), values(after))
        )


@lru_cache(maxsize=1)
def get_oauth_account_sync_service():
    """Singleton account sync coordinator; constructing it starts no process."""
    from src.auth_drivers.anthropic_account_usage import AnthropicAccountUsageAdapter
    from src.auth_drivers.codex_account_usage import CodexAccountUsageAdapter

    return OAuthAccountSyncService(
        observation_store=get_oauth_observation_store(),
        token_store=get_oauth_token_store(),
        adapter=CodexAccountUsageAdapter(),
        anthropic_adapter=AnthropicAccountUsageAdapter(),
    )


@lru_cache(maxsize=1)
def get_oauth_login_manager():
    """Singleton in-app ChatGPT-OAuth login orchestrator. Holds in-memory login
    state (pending PKCE/state + results) across the start→status→complete requests,
    so it MUST be a process singleton. Writes the resulting credential through the
    same two-store split (CredentialStore metadata + token-store secret)."""
    from src.auth_drivers.chatgpt_oauth_manager import OAuthLoginManager
    from src.auth_drivers.chatgpt_sign_in import ChatGPTLoginCoordinator, OfficialOAuthLoginManager

    owners = dict(
        credential_store=get_credential_store(),
        token_store=get_oauth_token_store(),
        observation_store=get_oauth_observation_store(),
    )
    return ChatGPTLoginCoordinator(
        token_store=owners['token_store'],
        official=OfficialOAuthLoginManager(
            host_path=Path(_local_state_db_path()).parent / 'chatgpt-host.json', **owners),
        legacy=OAuthLoginManager(account_sync=get_oauth_account_sync_service(), **owners),
    )


@lru_cache(maxsize=1)
def get_data_provider_store():
    """Singleton DATA-provider config store (API keys / IBKR host+port — same
    ignored local SQLite DB). Values are injected into os.environ via apply_env."""
    from src.data_provider_config import DataProviderConfigStore

    return DataProviderConfigStore(_local_state_db_path())


@lru_cache(maxsize=1)
def get_consensus_cache():
    """Singleton daily cache of analyst consensus (Finnhub) — a local DATA cache
    (its own data/cache/ SQLite), NOT user state. Overridable via
    ``ARKSCOPE_CONSENSUS_DB``."""
    from src.analyst_consensus import AnalystConsensusCache

    path = os.environ.get("ARKSCOPE_CONSENSUS_DB") or str(
        Path(__file__).resolve().parents[2] / "data" / "cache" / "analyst_consensus.db"
    )
    return AnalystConsensusCache(path)


def _local_state_db_path() -> str:
    return os.environ.get("ARKSCOPE_PROFILE_DB") or str(
        Path(__file__).resolve().parents[2] / "data" / "profile_state.db"
    )
