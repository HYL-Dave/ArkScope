"""Attended security-lifecycle investigation and local case reads."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query

from src.api.dependencies import get_security_lifecycle_read_service, get_security_lifecycle_store
from src.security_lifecycle_investigation import LifecycleStoreUnavailable, SecurityLifecycleInvestigationStore
from src.security_lifecycle_population import LifecyclePopulationUnavailable
from src.tools.security_lifecycle_tools import SecurityLifecycleReadService


router = APIRouter(prefix="/security-lifecycle", tags=["security-lifecycle"])


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace(
        "+00:00", "Z"
    )


AssessmentOutcome = Literal[
    "undetermined",
    "listing_ended",
    "venue_transfer",
    "symbol_changed",
    "acquisition_cash",
    "acquisition_stock",
    "acquisition_mixed",
    "acquisition_terms_unknown",
    "issuer_security_change",
    "no_tracked_security_change",
    "other",
    "not_applicable",
]


def _store_error(exc: LifecycleStoreUnavailable) -> HTTPException:
    return HTTPException(
        status_code=503,
        detail={
            "code": f"security_lifecycle_{exc.store}_store_unavailable",
            "store": exc.store,
        },
    )


def _not_found(exc: KeyError) -> HTTPException:
    code = str(exc.args[0]) if exc.args else "security_lifecycle_not_found"
    return HTTPException(status_code=404, detail={"code": code})


@router.get("/reviews")
def list_current_reviews(
    view: Literal["attention", "history"] = Query(default="attention"),
    ticker: str | None = Query(default=None),
    case_id: str | None = Query(default=None, min_length=1),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    service: SecurityLifecycleReadService = Depends(get_security_lifecycle_read_service),
):
    try:
        return service.list_current_reviews(at=_utc_now(), view=view, ticker=ticker, case_id=case_id, limit=limit, offset=offset)
    except LifecyclePopulationUnavailable:
        raise HTTPException(status_code=503, detail={"code": "lifecycle_current_unavailable"}) from None
    except ValueError:
        raise HTTPException(status_code=422, detail={"code": "current_review_filter"}) from None


@router.get("/case-counts")
def case_counts(service: SecurityLifecycleReadService = Depends(get_security_lifecycle_read_service)):
    """Settings counts use the same population and admission rules as the local case reader."""
    try:
        cases = service.list_cases(limit=1)
    except LifecycleStoreUnavailable as exc:
        raise _store_error(exc) from None
    return {
        "count": cases["count"],
        "data_integrity": {"source_missing_count": cases["data_integrity"]["source_missing_count"]},
    }


@router.get("/investigations/{run_id}")
def get_investigation(
    run_id: str,
    store: SecurityLifecycleInvestigationStore = Depends(
        get_security_lifecycle_store
    ),
):
    try:
        return store.get_investigation_run(run_id)
    except KeyError as exc:
        raise _not_found(exc) from None
