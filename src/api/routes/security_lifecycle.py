"""Attended security-lifecycle investigation and local case reads."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query

from src.api.dependencies import get_security_lifecycle_read_service
from src.security_lifecycle_investigation import LifecycleStoreUnavailable
from src.security_lifecycle_population import LifecyclePopulationUnavailable
from src.tools.security_lifecycle_tools import SecurityLifecycleReadService


router = APIRouter(prefix="/security-lifecycle", tags=["security-lifecycle"])


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace(
        "+00:00", "Z"
    )


def _store_error(exc: LifecycleStoreUnavailable) -> HTTPException:
    return HTTPException(
        status_code=503,
        detail={
            "code": f"security_lifecycle_{exc.store}_store_unavailable",
            "store": exc.store,
        },
    )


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
        integrity = cases.get("data_integrity") if isinstance(cases, dict) else None
        if not isinstance(integrity, dict):
            raise ValueError("data_integrity")
        count, missing = cases.get("count"), integrity.get("source_missing_count")
        if any(type(n) is not int or n < 0 for n in (count, missing)):
            raise ValueError("count")
    except LifecycleStoreUnavailable as exc:
        raise _store_error(exc) from None
    except ValueError:
        raise HTTPException(status_code=422, detail={"code": "lifecycle_case_counts_invalid"}) from None
    return {"count": count, "data_integrity": {"source_missing_count": missing}}
