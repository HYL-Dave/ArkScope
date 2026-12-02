"""Seeking Alpha reads plus fixed, sidecar-owned Market News repair routes."""

from __future__ import annotations

from pathlib import Path
import sqlite3
from typing import Annotated, Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from src.agents.config import get_agent_config
from src.api.dependencies import get_dal, get_data_provider_store
from src.api.permissions import require_profile_state_write
from src.sa.article_acquisition_settings import (
    ARTICLE_SETTINGS_KEY, ArticleAcquisitionSettings, article_settings_view,
)
from src.sa.financial_acquisition_settings import (
    FINANCIAL_SETTINGS_KEY, FinancialAcquisitionSettings, financial_settings_view, read_financial_settings,
)
from src.service.sa_extension_health import collect_sa_extension_health
from src.service.sa_market_news_health import compute_market_news_health
from src.service.job_runs_store import get_job_runs_store
from src.sa.market_news_recovery import (
    MarketNewsRecoveryError,
    MarketNewsRecoveryService,
)
from src.tools.sa_tools import (
    _DISABLED_MSG,
    get_sa_alpha_picks,
    get_sa_article_detail,
    get_sa_article_research,
    get_sa_holding_period,
    get_sa_articles,
    get_sa_feed,
    get_sa_market_news,
    get_sa_pick_detail,
    read_saved_market_news,
)
from src.tools.retained_read_results import SA_ARTICLE_DEFAULT_BODY_LIMIT

router = APIRouter(prefix="/sa", tags=["seeking-alpha"])


def _page_int(value):
    if type(value) is str and value.isascii() and value.isdecimal():
        value = int(value)
    if type(value) is not int or value < 0 or value >= 2**63:
        raise ValueError("nonnegative integer required")
    return value


PageOffset = Annotated[int, BeforeValidator(_page_int), Query(ge=0)]
PageLimit = Annotated[int, BeforeValidator(_page_int), Query(ge=1, le=20)]
CommentLimit = Annotated[int, BeforeValidator(_page_int), Query(ge=0, le=20)]
TextLimit = Annotated[int, BeforeValidator(_page_int), Query(ge=1)]


@router.get("/financial-acquisition-settings")
def financial_acquisition_settings():
    from src.data_source_routing import DataSourcePolicyFailure
    try:
        return read_financial_settings()
    except DataSourcePolicyFailure as exc:
        raise HTTPException(503, detail={"code": exc.code}) from exc


@router.put("/financial-acquisition-settings")
def put_financial_acquisition_settings(body: FinancialAcquisitionSettings, store=Depends(get_data_provider_store)):
    require_profile_state_write("set_sa_financial_acquisition_settings", body.model_dump())
    raw = body.model_dump_json()
    try:
        store.set_setting(FINANCIAL_SETTINGS_KEY, raw)
    except Exception as exc:
        raise HTTPException(503, detail={"code": "data_source_settings_unavailable"}) from exc
    return financial_settings_view(raw)


@router.get("/article-acquisition-settings")
def article_acquisition_settings():
    from src.data_source_routing import DataSourcePolicyFailure, read_setting
    try:
        return article_settings_view(read_setting(ARTICLE_SETTINGS_KEY))
    except DataSourcePolicyFailure as exc:
        raise HTTPException(503, detail={"code": exc.code}) from exc


@router.put("/article-acquisition-settings")
def put_article_acquisition_settings(body: ArticleAcquisitionSettings, store=Depends(get_data_provider_store)):
    require_profile_state_write("set_sa_article_acquisition_settings", body.model_dump())
    raw = body.model_dump_json()
    try:
        store.set_setting(ARTICLE_SETTINGS_KEY, raw)
    except Exception as exc:
        raise HTTPException(503, detail={"code": "data_source_settings_unavailable"}) from exc
    return article_settings_view(raw)


@router.get("/body-recovery-status")
def body_recovery_status():
    from pathlib import Path
    from src.app_records_store import resolve_profile_state_db_path
    from src.sa.article_body_recovery_jobs import BodyRecoveryJobs
    from src.sa_capture_store import resolve_sa_db_path
    path = Path(resolve_sa_db_path())
    result = BodyRecoveryJobs(path.with_name("sa_company_refresh.db"), sa_db=path,
                              profile_db=resolve_profile_state_db_path()).public_status()
    if result["status"] != "ok":
        raise HTTPException(503, detail={"code": result["error_code"]})
    return result


@router.get("/comment-repair-status")
def comment_repair_status():
    from src.sa.comment_repair import public_repair_status
    from src.sa.company_data import CompanyDataFailure
    from src.data_source_routing import DataSourcePolicyFailure
    import sqlite3
    try:
        return public_repair_status()
    except (DataSourcePolicyFailure, CompanyDataFailure, sqlite3.Error, OSError, ValueError) as exc:
        raise HTTPException(503, detail={"code": "sa_comment_repair_status_unavailable"}) from exc


class _RecoveryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MarketNewsRecoveryPreviewRequest(_RecoveryRequest):
    kind: Literal["recorded_failures", "incident_window", "historical_gaps"]
    source_run_ids: Optional[List[int]] = None


class MarketNewsRecoveryStartRequest(_RecoveryRequest):
    manifest: Dict[str, Any]
    manifest_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class MarketNewsRecoveryStateRequest(_RecoveryRequest):
    run_id: Optional[int] = Field(default=None, ge=1)


class MarketNewsRecoveryCheckpointRequest(_RecoveryRequest):
    run_id: int = Field(ge=1)
    manifest_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    news_id: str = Field(min_length=1, max_length=240)
    attempt_id: str = Field(min_length=1, max_length=160)
    state: Literal[
        "repaired", "already_present", "unavailable_at_source", "failed_retryable"
    ]
    reason_code: str = Field(min_length=1, max_length=64)
    attempt_count: int = Field(default=1, ge=0)
    evidence_code: Optional[str] = Field(default=None, max_length=64)


class MarketNewsRecoveryDiscoveryRequest(_RecoveryRequest):
    run_id: int = Field(ge=1)
    manifest_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    news_ids: List[str] = Field(max_length=10000)
    new_news_ids: List[str] = Field(default_factory=list, max_length=10000)
    discovery: Dict[str, Any]


class MarketNewsRecoveryFinalizeRequest(_RecoveryRequest):
    run_id: int = Field(ge=1)
    manifest_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    discovery: Optional[Dict[str, Any]] = None


class MarketNewsRecoveryCancelRequest(_RecoveryRequest):
    run_id: int = Field(ge=1)
    manifest_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


def _recovery_service(dal: Any, *, existing_only: bool = False) -> MarketNewsRecoveryService:
    return MarketNewsRecoveryService(dal, get_job_runs_store(dal, existing_only=existing_only))


def _recovery_error(exc: MarketNewsRecoveryError) -> HTTPException:
    if exc.code == "repair_not_found":
        status = 404
    elif exc.code in {
        "repair_not_running",
        "checkpoint_conflict",
        "repair_progress_changed",
        "target_not_in_manifest",
    }:
        status = 409
    elif exc.code == "recovery_data_unavailable":
        status = 503
    else:
        status = 400
    return HTTPException(status_code=status, detail={"code": exc.code})


def _unwrap_sa_result(result: dict) -> dict:
    """Translate tool-style SA responses into explicit HTTP semantics."""
    if result.get("error_code") == "sa_article_associations_unavailable":
        raise HTTPException(status_code=503, detail={"code": result["error_code"]})
    if result.get("error_code") == "sa_pick_related_offset_invalid":
        raise HTTPException(status_code=400, detail={"code": result["error_code"]})
    message = result.get("message")
    if message == _DISABLED_MSG:
        raise HTTPException(status_code=503, detail=message)

    error = result.get("error")
    if error not in (None, ""):
        text = str(error)
        if "not found" in text.lower():
            raise HTTPException(status_code=404, detail=text)
        raise HTTPException(status_code=500, detail=text)
    return result


@router.get("/feed")
def sa_feed(
    q: Optional[str] = Query(None, description="Known symbol or text; quotes force text. With ticker, q is text."),
    ticker: Optional[str] = Query(None),
    item_type: Optional[str] = Query(None, pattern="^(article|market_news|alpha_picks|other_analysis)$"),
    days: int = Query(30, ge=1, le=3650),
    archive: bool = False,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    dal=Depends(get_dal),
):
    """Unified Seeking Alpha evidence feed (articles + market news) for the 新聞·事件
    surface — newest first, paginated, with total + per-type/per-day facets over the
    same filters. Degraded states (e.g. SA not local-first) return available=False
    with an empty_reason, NOT an HTTP error — only the feature-disabled case is 503.
    """
    result = get_sa_feed(dal, q=q, ticker=ticker, item_type=item_type,
                         days=None if archive else days, limit=limit, offset=offset, content_facets=True)
    if result.get("message") == _DISABLED_MSG:
        raise HTTPException(status_code=503, detail=result["message"])
    return result


@router.get("/alpha-picks")
def alpha_picks(
    status: str = Query("all", pattern="^(all|current|closed)$"),
    sector: Optional[str] = Query(None),
    dal=Depends(get_dal),
):
    """Read cached Alpha Picks portfolio data from the backend."""
    return _unwrap_sa_result(get_sa_alpha_picks(dal, status=status, sector=sector))


@router.get("/picks/{symbol}")
def alpha_pick_detail(
    symbol: str,
    picked_date: Optional[str] = Query(None),
    related_offset: int = Query(0, ge=0),
    dal=Depends(get_dal),
):
    """Read one cached Alpha Picks detail report."""
    return _unwrap_sa_result(get_sa_pick_detail(
        dal, symbol=symbol, picked_date=picked_date, related_offset=related_offset,
    ))


@router.get("/articles")
def alpha_pick_articles(
    ticker: Optional[str] = Query(None),
    keyword: Optional[str] = Query(None, min_length=1),
    article_type: Optional[str] = Query(None),
    limit: int = Query(10, ge=1, le=100),
    dal=Depends(get_dal),
):
    """Search cached Alpha Picks articles."""
    return _unwrap_sa_result(
        get_sa_articles(
            dal,
            ticker=ticker,
            keyword=keyword,
            article_type=article_type,
            limit=limit,
        )
    )


@router.get("/articles/{article_id}")
def alpha_pick_article_detail(
    article_id: str,
    body_offset: PageOffset = 0,
    body_limit: PageOffset = SA_ARTICLE_DEFAULT_BODY_LIMIT,
    comment_offset: PageOffset = 0,
    comment_limit: CommentLimit = 2,
    comment_id: Optional[str] = Query(None, min_length=1, max_length=256),
    comment_text_offset: PageOffset = 0,
    comment_text_limit: TextLimit = 500,
    association_offset: PageOffset = 0,
    association_limit: PageLimit = 1,
    snapshot_id: Optional[str] = Query(None),
    dal=Depends(get_dal),
):
    """Read one cached Alpha Picks article body plus comments."""
    return _unwrap_sa_result(get_sa_article_detail(dal, article_id,
        body_offset=body_offset, body_limit=body_limit, comment_offset=comment_offset,
        comment_limit=comment_limit, comment_id=comment_id, comment_text_offset=comment_text_offset,
        comment_text_limit=comment_text_limit, association_offset=association_offset,
        association_limit=association_limit, snapshot_id=snapshot_id))


@router.get("/holding-periods/{period_id}")
def holding_period_detail(period_id: str, view: Literal["timeline", "articles", "tranches"] = "timeline",
                          offset: PageOffset = 0, limit: PageLimit = 5,
                          snapshot_id: Optional[str] = Query(None), dal=Depends(get_dal)):
    result = get_sa_holding_period(dal, period_id, view=view, offset=offset, limit=limit, snapshot_id=snapshot_id)
    if result.get("status") == "unavailable":
        code = result.get("error_code", "sa_holding_period_unavailable")
        status = 404 if code.endswith("_not_found") else 409 if code.endswith("_snapshot_changed") else 400 if code.endswith(("_snapshot_required", "_pagination_invalid")) else 503
        raise HTTPException(status, detail={"code":code})
    return result


def _research_parameters(
    section: Literal["stock_analysis", "recent_background", "incidental"] = "stock_analysis",
    q: Optional[str] = Query(None, max_length=200),
    published_from: Optional[str] = Query(None), published_to: Optional[str] = Query(None),
    offset: PageOffset = 0, limit: PageLimit = 5, snapshot_id: Optional[str] = Query(None),
):
    return dict(section=section, q=q, published_from=published_from, published_to=published_to,
                offset=offset, limit=limit, snapshot_id=snapshot_id)


def _stock_research_target(dal, *, identity_id=None, period_id=None):
    from src.sa.article_review_http_reads import read_canonical_target
    from src.tools.sa_tools import _is_sa_enabled
    if not _is_sa_enabled():
        raise HTTPException(503, detail={"code": "sa_disabled"})
    path = getattr(getattr(dal, "_backend", None), "_sa_db", None)
    if not isinstance(path, (str, Path)):
        raise HTTPException(503, detail={"code": "sa_article_research_backend_unavailable"})
    try:
        return read_canonical_target(path, identity_id=identity_id, period_id=period_id).model_dump(mode="json")
    except ValueError:
        raise HTTPException(404, detail={"code": "sa_article_research_target_unavailable"}) from None


@router.get("/research-targets")
def research_targets(symbol: str = Query(..., min_length=1, max_length=64), dal=Depends(get_dal)):
    from src.sa.article_review_http_reads import stock_targets_for_symbol
    from src.tools.sa_tools import _is_sa_enabled
    if not _is_sa_enabled():
        raise HTTPException(503, detail={"code": "sa_disabled"})
    path = getattr(getattr(dal, "_backend", None), "_sa_db", None)
    if not isinstance(path, (str, Path)):
        raise HTTPException(503, detail={"code": "sa_article_research_backend_unavailable"})
    try:
        return {"targets": stock_targets_for_symbol(path, symbol.strip())}
    except (sqlite3.Error, OSError, ValueError):
        raise HTTPException(503, detail={"code": "sa_article_research_backend_unavailable"}) from None


@router.get("/stocks/{identity_id}/research")
def stock_research(identity_id: str, params=Depends(_research_parameters), dal=Depends(get_dal)):
    target = _stock_research_target(dal, identity_id=identity_id)
    return get_sa_article_research(dal, target, **params)


@router.get("/holding-periods/{period_id}/research")
def holding_period_research(period_id: str, params=Depends(_research_parameters), dal=Depends(get_dal)):
    target = _stock_research_target(dal, period_id=period_id)
    return get_sa_article_research(dal, target, **params)


@router.get("/research")
def nonstock_research(
    level: Literal["sector", "portfolio", "market"],
    target_key: str = Query(..., min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$"),
    params=Depends(_research_parameters), dal=Depends(get_dal),
):
    from src.sa.article_review_evidence import ResearchTarget
    target = ResearchTarget(level=level, target_key=target_key).model_dump(mode="json")
    return get_sa_article_research(dal, target, **params)


@router.get("/market-news")
def market_news(
    ticker: Optional[str] = Query(None),
    keyword: Optional[str] = Query(None, min_length=1),
    limit: int = Query(20, ge=1, le=100),
    dal=Depends(get_dal),
):
    """Read cached Seeking Alpha market-news items."""
    return _unwrap_sa_result(
        get_sa_market_news(dal, ticker=ticker, keyword=keyword, limit=limit)
    )


@router.get("/market-news/{news_id}/capture")
def saved_market_news(news_id: str, dal=Depends(get_dal)):
    from src.tools.saved_news import text_digest
    result = read_saved_market_news(dal, news_id)
    if code := result.get("error_code"):
        raise HTTPException(404 if code == "sa_market_news_not_found" else 503, detail={"code": code})
    return {**result, "text_sha256": text_digest(result)}


@router.get("/market-news/health")
def market_news_health(
    response: Response,
    strict: bool = Query(False, description="Return 503 when severity != ok."),
    dal=Depends(get_dal),
):
    """Return SA market-news pipeline health (P0.4).

    Three layers reported separately so callers can tell pipeline staleness
    from feed-content lulls from detail-body gaps:

      - ``freshness``     last fetch / latest published age
      - ``feed_health``   rows in 24h / 7d
      - ``detail_health`` 7d body completeness

    Severity ladder: ``ok`` / ``warning`` / ``critical``. Default returns
    200 with the structured payload regardless. ``?strict=true`` upgrades
    any non-``ok`` severity to HTTP 503 for healthcheck-style probes.
    """
    if not get_agent_config().sa_enabled:
        raise HTTPException(status_code=503, detail=_DISABLED_MSG)

    report = compute_market_news_health(dal)
    if strict and report.get("severity") != "ok":
        response.status_code = 503
    return report


@router.get("/extension-health")
def sa_extension_health(dal=Depends(get_dal)):
    """Return the local SA extension/native-host setup checklist."""
    try:
        return collect_sa_extension_health(dal=dal)
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "sa_extension_health_unavailable",
                "message": str(exc),
            },
        ) from exc


@router.get("/acquisition-status")
def sa_acquisition_status():
    """Read local acquisition restrictions without DAL installation or website I/O."""
    from src.sa.company_collector import CompanyCollector
    return CompanyCollector().public_status()


@router.post("/market-news-recovery/preview")
def market_news_recovery_preview(
    request: MarketNewsRecoveryPreviewRequest,
    dal=Depends(get_dal),
):
    """Build a read-only, immutable repair manifest preview."""

    try:
        if request.kind == "historical_gaps":
            return _recovery_service(dal, existing_only=True).historical_gaps(request.source_run_ids)
        service = _recovery_service(dal)
        if request.kind == "incident_window":
            if request.source_run_ids is not None:
                raise MarketNewsRecoveryError("manifest_invalid")
            return service.preview_incident()
        return service.preview_recorded_failures(source_run_ids=request.source_run_ids)
    except MarketNewsRecoveryError as exc:
        raise _recovery_error(exc) from exc


@router.post("/market-news-recovery/start")
def market_news_recovery_start(
    request: MarketNewsRecoveryStartRequest,
    dal=Depends(get_dal),
):
    """Atomically start one repair or return the actual running manifest."""

    try:
        bounds = request.manifest.get("bounds")
        historical = isinstance(bounds, dict) and "depth_days" in bounds
        return _recovery_service(dal, existing_only=historical).start(request.manifest, request.manifest_hash)
    except MarketNewsRecoveryError as exc:
        raise _recovery_error(exc) from exc


@router.post("/market-news-recovery/state")
def market_news_recovery_state(
    request: MarketNewsRecoveryStateRequest,
    dal=Depends(get_dal),
):
    """Return the full machine contract only on the fixed repair route."""

    try:
        return _recovery_service(dal).state(request.run_id)
    except MarketNewsRecoveryError as exc:
        raise _recovery_error(exc) from exc


@router.post("/market-news-recovery/checkpoint")
def market_news_recovery_checkpoint(
    request: MarketNewsRecoveryCheckpointRequest | MarketNewsRecoveryDiscoveryRequest,
    dal=Depends(get_dal),
):
    """Merge one idempotent item attempt into durable repair progress."""

    try:
        if isinstance(request, MarketNewsRecoveryDiscoveryRequest):
            return _recovery_service(dal).checkpoint_discovery(request.run_id, request.manifest_hash,
                news_ids=request.news_ids, new_news_ids=request.new_news_ids, discovery=request.discovery)
        return _recovery_service(dal).checkpoint(
            request.run_id,
            request.manifest_hash,
            news_id=request.news_id,
            attempt_id=request.attempt_id,
            state=request.state,
            reason_code=request.reason_code,
            attempt_count=request.attempt_count,
            evidence_code=request.evidence_code,
        )
    except MarketNewsRecoveryError as exc:
        raise _recovery_error(exc) from exc


@router.post("/market-news-recovery/finalize")
def market_news_recovery_finalize(
    request: MarketNewsRecoveryFinalizeRequest,
    dal=Depends(get_dal),
):
    """Reconcile body presence and derive the only terminal repair truth."""

    try:
        return _recovery_service(dal).finalize(
            request.run_id,
            request.manifest_hash,
            discovery=request.discovery,
        )
    except MarketNewsRecoveryError as exc:
        raise _recovery_error(exc) from exc


@router.post("/market-news-recovery/cancel")
def market_news_recovery_cancel(
    request: MarketNewsRecoveryCancelRequest,
    dal=Depends(get_dal),
):
    """Explicitly cancel one repair while retaining its immutable audit manifest."""

    try:
        return _recovery_service(dal).cancel(request.run_id, request.manifest_hash)
    except MarketNewsRecoveryError as exc:
        raise _recovery_error(exc) from exc
