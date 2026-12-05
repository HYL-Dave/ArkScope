"""Manual listing checks and archived model results. Reads never dispatch or install journals."""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from src.api.dependencies import get_ticker_identity_service
from src.api.permissions import require_db_write, require_profile_state_write
from src.api.routes.ticker_identity import _canonical_date
from src.lifecycle_investigation.archive import project_job
from src.lifecycle_investigation.provider_review import provider_decision, prepare_provider_review
from src.lifecycle_investigation.store import InvestigationStore
from src.lifecycle_investigation.schema import installed
from src.lifecycle_investigation.target import Target, provider_observations
from src.security_lifecycle_review import project_packet, now
from src.security_lifecycle_provider_scan import run_provider_scan
from src.ticker_identity_service import TickerIdentityConflict
from src.ticker_identity_transition import TransitionOptions

router = APIRouter(prefix="/security-lifecycle/investigations", tags=["security-lifecycle"])


def operation(call):
    try:
        return call()
    except HTTPException:
        raise
    except KeyError:
        raise HTTPException(404, detail={"code": "investigation_not_found"}) from None
    except Exception as exc:
        if isinstance(exc, ValueError) and str(exc) == "execute_on":
            raise HTTPException(422, detail={"code": "execute_on"}) from None
        errors = {"provider_review_ineligible", "provider_snapshot_changed", "provider_recheck_required", "target_not_tracked"}
        code = "review_changed" if isinstance(exc, TickerIdentityConflict) else str(exc)
        if code in errors or code == "review_changed":
            raise HTTPException(409, detail={"code": code}) from None
        if code not in {"provider_review_unavailable", "tracking_state_unavailable", "investigation_integrity",
                        "investigation_not_installed", "investigation_schema_mismatch"}:
            code = "investigation_unavailable"
        raise HTTPException(503, detail={"code": code}) from None


@router.get("/targets")
def targets(service=Depends(get_ticker_identity_service)):
    def read():
        sources = service._read_service.sources_by_ticker()
        if sources is None:
            raise ValueError("tracking_state_unavailable")
        return {"version": 2, "targets": [{"ticker": ticker} for ticker in sorted(sources) if sources[ticker]]}
    return operation(read)


@router.get("/targets/{ticker}/providers")
def providers(ticker: str, service=Depends(get_ticker_identity_service)):
    def read():
        Target(ticker=ticker, as_of=now(service)[:10])
        with service._profile_connection(write=False) as conn:
            conn.execute("BEGIN")
            observations, _ = provider_observations(conn, ticker)
            decision = provider_decision(service, ticker, conn=conn)
        return {"version": 2, "ticker": ticker, "observations": observations, "decision": decision}
    return operation(read)


@router.post("/targets/{ticker}/providers/check")
def check_providers(ticker: str, service=Depends(get_ticker_identity_service)):
    def check():
        Target(ticker=ticker, as_of=now(service)[:10])
        sources = service._read_service.sources_by_ticker()
        if sources is None:
            raise ValueError("tracking_state_unavailable")
        if not sources.get(ticker):
            raise ValueError("target_not_tracked")
        require_db_write("lifecycle_investigation_provider_check", {"ticker": ticker})
        require_profile_state_write("lifecycle_investigation_provider_check", {"ticker": ticker})
        run_provider_scan(profile_path=service.profile_db_path, tickers=(ticker,), at=now(service), target_ticker=ticker)
        return providers(ticker, service)
    return operation(check)


class ProviderReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    check_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    execute_on: str | None = None
    priority_resolution: Literal["source", "successor"] | None = None
    unhide_successor: bool = False


@router.post("/targets/{ticker}/providers/prepare")
def prepare_providers(ticker: str, body: ProviderReviewRequest, service=Depends(get_ticker_identity_service)):
    def before_write():
        require_db_write("lifecycle_provider_review_prepare", {"ticker": ticker})
        require_profile_state_write("lifecycle_provider_review_prepare", {"ticker": ticker})
    return operation(lambda: project_packet(prepare_provider_review(service, ticker, check_sha256=body.check_sha256,
        options=TransitionOptions(execute_on=_canonical_date(body.execute_on), priority_resolution=body.priority_resolution,
            unhide_successor=body.unhide_successor), before_write=before_write)))


@router.get("/actions")
def pending_actions(service=Depends(get_ticker_identity_service)):
    def read():
        with service._profile_connection(write=False) as conn:
            conn.execute("BEGIN")
            rows = conn.execute("SELECT transition_id FROM ticker_identity_transitions WHERE status IN ('approved','needs_review') ORDER BY execute_on,transition_id").fetchall()
            store, actions = service._store(conn), []
            for row in rows:
                action = store.get(row[0])
                actions.append({key: action[key] for key in ("transition_id", "source_ticker", "successor_ticker", "kind", "execute_on", "approved_preview_sha256")} | {
                    "state": "legacy_reapproval" if action["approval_authority"] == "automation_policy" else
                    "blocked" if action["status"] == "needs_review" else "scheduled" if action["execute_on"] > service._new_york_date() else "approved"})
        return {"version": 2, "actions": actions}
    return operation(read)


@router.get("/targets/{ticker}/latest")
def latest(ticker: str, service=Depends(get_ticker_identity_service)):
    def read():
        with service._profile_connection(write=False) as conn:
            if not installed(conn):
                return None
        row = InvestigationStore(service.profile_db_path).latest(ticker)
        return None if row is None else project_job(row, at=now(service))
    return operation(read)


@router.get("/runs/{run_id}")
def archived_run(run_id: str, service=Depends(get_ticker_identity_service)):
    return operation(lambda: project_job(InvestigationStore(service.profile_db_path).read(run_id, include_sources=False), at=now(service)))
