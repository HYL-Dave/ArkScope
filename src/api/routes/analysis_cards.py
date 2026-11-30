"""
§2 AI result-card routes: generate · list · detail · save-as-report · archive.

The product's core surface. ``POST /analysis/card/{ticker}`` runs the §2.4
pipeline — deterministic objective EvidencePacket → forced-structured synthesis →
validated ResultCard — and auto-caches the run locally (CardRunStore). Generated
runs are short-term/traceable; "Save as report" promotes one to a durable report.

Card-run writes funnel through the ``db_write`` choke-point — a generated card is
an *additive analysis record*, not a research-universe/profile-state mutation. A
single card's LLM inference is NOT metered_spend-gated (that gate is reserved for
batch / fan-out spend), matching the locked permission taxonomy.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from src.agents.config import get_agent_config, task_route
from src.api.dependencies import get_card_store, get_dal
from src.api.permissions import require_db_write
from src.card_runs import CardRun, CardRunStore
from src.card_execution import CardExecutionAdmissionError, ExecutionReceipt, capture_card_execution
from src.auth_drivers.runtime_binding import (
    NoActiveCredential, RuntimeAuthUnavailable, activate_runtime_auth, sanitize_runtime_error,
)
from src.auth_drivers.subscription_structured_output import SubscriptionStructuredOutputError
from src.model_routing import ModelRouteUnavailable
from src.card_synthesis import (
    ModelExecutionTimeout,
    confidence_to_score,
    card_has_translatable_prose,
    render_card_markdown,
    synthesize_card,
    translate_card,
    translation_harness,
)
from src.content_translation_failures import classify_content_translation_failure
from src.evidence_packet import gather_evidence
from src.fixed_task_runtime_config import resolve_fixed_task_runtime
from src.api.personalization import (
    resolve_personalization,
    validate_assistant_stance,
)
from src.result_card import ResultCard
from src.tools.data_access import DataAccessLayer
from src.tools.report_tools import save_report

logger = logging.getLogger(__name__)

router = APIRouter(tags=["analysis-cards"])

_VALID_PROVIDERS = {"anthropic", "openai"}
_ALLOWED_LANGS = {"zh-Hant", "zh-Hans"}


class GenerateBody(BaseModel):
    question: Optional[str] = None
    horizon: Optional[str] = None
    provider: Optional[str] = None
    # Track A: per-run Assistant Stance override (invalid → 400 before gather).
    assistant_stance: Optional[str] = None
    include_sa: Optional[bool] = None  # override config.sa_enabled for this run
    # Evidence news window: how recent + how many headlines feed the card.
    # Defaults (None) → gather_evidence's 21 days / 12 most-recent articles.
    news_days: Optional[int] = None
    max_news: Optional[int] = None


class ArchiveBody(BaseModel):
    archived: bool


class TranslateBody(BaseModel):
    lang: str = "zh-Hant"
    refresh: bool = False


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _capture_execution(task: str, *, provider: str | None = None):
    try:
        return capture_card_execution(task, task_route(task), provider=provider)
    except ModelRouteUnavailable:
        raise HTTPException(status_code=503, detail={"code": "model_route_unavailable"}) from None
    except NoActiveCredential:
        raise HTTPException(status_code=409, detail={"code": "missing_active_credential"}) from None
    except RuntimeAuthUnavailable:
        raise HTTPException(status_code=503, detail={"code": "runtime_auth_unavailable"}) from None
    except CardExecutionAdmissionError as exc:
        raise HTTPException(status_code=400, detail=exc.detail) from None


def _summary(run: CardRun) -> dict:
    """Light list-row view — no full card / packet."""
    card = run.result_card or {}
    return {
        "run_id": run.id,
        "ticker": run.ticker,
        "question": run.question,
        "horizon": run.horizon,
        "card_type": run.card_type,
        "status": run.status,
        "provider": run.provider,
        "model": run.model,
        "execution_receipt": run.execution_receipt.model_dump(),
        "generated_at": run.generated_at,
        "saved_report_id": run.saved_report_id,
        "conclusion": card.get("conclusion"),
        "confidence_level": card.get("confidence_level"),
        "personalization": run.personalization,
    }


@router.post("/analysis/card/{ticker}")
def generate_card(
    ticker: str,
    body: GenerateBody,
    dal: DataAccessLayer = Depends(get_dal),
    store: CardRunStore = Depends(get_card_store),
):
    """Generate a §2 card: gather objective evidence → synthesize → cache the run."""
    if body.provider and body.provider.lower() not in _VALID_PROVIDERS:
        raise HTTPException(status_code=400, detail="unknown provider")
    execution = _capture_execution("card_synthesis", provider=body.provider)
    provider, model = execution.provider, execution.model
    # Validate before evidence work, then sample at the synthesis boundary.
    validate_assistant_stance(body.assistant_stance)
    runtime = resolve_fixed_task_runtime("card_synthesis")

    now = _utcnow()
    sa_enabled = body.include_sa if body.include_sa is not None else get_agent_config().sa_enabled

    # Optional news-window overrides, clamped to sane bounds (else gather defaults).
    gather_kwargs: dict = {}
    if body.news_days is not None:
        gather_kwargs["news_days"] = max(1, min(int(body.news_days), 90))
    if body.max_news is not None:
        gather_kwargs["max_news"] = max(1, min(int(body.max_news), 50))

    packet = gather_evidence(
        dal,
        ticker,
        now_iso=now,
        question=body.question,
        horizon=body.horizon,
        sa_enabled=sa_enabled,
        **gather_kwargs,
    )
    personalization_context, personalization = resolve_personalization(
        body.assistant_stance
    )
    _pctx = (
        {"personalization_context": personalization_context}
        if personalization_context
        else {}
    )

    try:
        card, meta = synthesize_card(
            packet,
            now_iso=now,
            provider=provider,  # type: ignore[arg-type]
            model=model,
            execution=execution,
            question=body.question,
            horizon=body.horizon,
            model_timeout_s=runtime.model_timeout_s,
            **_pctx,
        )
    except ModelExecutionTimeout as exc:
        logger.warning("Card synthesis timed out for %s: %s", ticker, sanitize_runtime_error(exc, binding=execution.auth))
        raise HTTPException(status_code=502, detail=exc.detail("card_synthesis")) from None
    except CardExecutionAdmissionError as exc:
        raise HTTPException(status_code=400, detail=exc.detail) from None
    except Exception as exc:
        if isinstance(exc, SubscriptionStructuredOutputError) and exc.code == "reauth_required":
            logger.warning("Card synthesis requires subscription sign-in for %s", ticker)
            raise HTTPException(status_code=502, detail={
                "code": "reauth_required",
                "task": "card_synthesis",
                "provider": execution.provider,
                "model": execution.model,
                "effort": execution.effort,
                "auth_mode": execution.auth.auth_mode,
            }) from None
        detail = sanitize_runtime_error(exc, binding=execution.auth)
        logger.warning("Card synthesis failed for %s: %s", ticker, detail)
        raise HTTPException(status_code=502, detail=f"synthesis failed: {detail}") from None

    require_db_write(
        "card_generate", {"ticker": packet.ticker, "provider": provider}
    )
    run = store.record(
        ticker=packet.ticker,
        result_card=card.model_dump(),
        evidence_packet=packet.model_dump(),
        question=body.question,
        horizon=body.horizon,
        execution_receipt=execution.receipt,
        as_of=now,
        generated_at=now,
        personalization=personalization,
    )
    return {
        "run_id": run.id,
        "status": run.status,
        "provider": run.provider,
        "model": run.model,
        "execution_receipt": run.execution_receipt.model_dump(),
        "effort": run.execution_receipt.effort,
        "fallback_effort": meta.get("fallback_effort"),
        "warning": meta.get("warning"),
        "generated_at": run.generated_at,
        "card": card.model_dump(),
        "evidence_packet": packet.model_dump(),
        "personalization": run.personalization,
    }


@router.get("/analysis/cards")
def list_cards(
    ticker: Optional[str] = None,
    limit: int = 20,
    include_archived: bool = False,
    store: CardRunStore = Depends(get_card_store),
):
    """Recent card runs (default: generated + saved; archived hidden)."""
    statuses = ("generated", "saved", "archived") if include_archived else ("generated", "saved")
    runs = store.recent(ticker=ticker, limit=limit, statuses=statuses)
    return {"cards": [_summary(r) for r in runs]}


@router.get("/analysis/cards/{run_id}")
def get_card(
    run_id: int,
    store: CardRunStore = Depends(get_card_store),
):
    """Full run: the validated card + the evidence packet it was built from."""
    run = store.get(run_id)
    if not run or run.status == "deleted":
        raise HTTPException(status_code=404, detail="card run not found")
    return {
        "run_id": run.id,
        "ticker": run.ticker,
        "question": run.question,
        "horizon": run.horizon,
        "card_type": run.card_type,
        "status": run.status,
        "provider": run.provider,
        "model": run.model,
        "execution_receipt": run.execution_receipt.model_dump(),
        "generated_at": run.generated_at,
        "as_of": run.as_of,
        "saved_report_id": run.saved_report_id,
        "personalization": run.personalization,
        "card": run.result_card,
        "evidence_packet": run.evidence_packet,
    }


@router.post("/analysis/cards/{run_id}/save")
def save_card(
    run_id: int,
    dal: DataAccessLayer = Depends(get_dal),
    store: CardRunStore = Depends(get_card_store),
):
    """Promote a generated run to a durable report; flip status to 'saved'."""
    run = store.get(run_id)
    if not run or run.status == "deleted":
        raise HTTPException(status_code=404, detail="card run not found")
    if run.status == "saved" and run.saved_report_id is not None:
        return {
            "run_id": run_id,
            "status": run.status,
            "saved_report_id": run.saved_report_id,
            "report": None,
            "already_saved": True,
        }
    try:
        card = ResultCard(**run.result_card)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"stored card is malformed: {exc}")

    require_db_write("card_save", {"run_id": run_id, "ticker": run.ticker})
    rep = save_report(
        dal,
        title=f"{run.ticker} — research card",
        tickers=[run.ticker],
        report_type="thesis",
        summary=card.conclusion[:280],
        content=render_card_markdown(card),
        confidence=confidence_to_score(card.confidence_level),
        provider=run.provider,
        model=run.model,
    )
    report_id = rep.get("id")
    updated = store.mark_saved(run_id, saved_report_id=report_id)
    return {
        "run_id": run_id,
        "status": updated.status if updated else run.status,
        "saved_report_id": report_id,
        "report": rep,
    }


@router.post("/analysis/cards/{run_id}/translate")
def translate_card_route(
    run_id: int,
    body: TranslateBody,
    store: CardRunStore = Depends(get_card_store),
):
    """Translate a card into ``body.lang`` on demand; cache it on the run + return it.

    Cached per language, so re-toggling EN/繁中 costs no further tokens.
    """
    run = store.get(run_id)
    if not run or run.status == "deleted":
        raise HTTPException(status_code=404, detail="card run not found")
    lang = (body.lang or "zh-Hant").strip()
    if lang not in _ALLOWED_LANGS:
        raise HTTPException(status_code=400, detail=f"unsupported lang: {lang}")
    cached = (run.translations or {}).get(lang)
    if cached and not body.refresh:
        receipt = run.translation_receipts.get(lang, ExecutionReceipt())
        return {"run_id": run_id, "lang": lang, "card": cached, "cached": True,
                "execution_receipt": receipt.model_dump()}
    if not card_has_translatable_prose(run.result_card):
        return {"run_id": run_id, "lang": lang, "card": run.result_card, "cached": False,
                "no_op": True, "execution_receipt": None}
    execution = _capture_execution("card_translation")
    provider, model = execution.provider, execution.model
    with activate_runtime_auth(execution.auth):
        harness = translation_harness(provider, model)
    runtime = resolve_fixed_task_runtime("card_translation")
    # Gate BEFORE spending tokens, so a future permission engine can deny pre-LLM.
    require_db_write("card_translate", {"run_id": run_id, "lang": lang})
    try:
        translated = translate_card(
            run.result_card,
            lang=lang,
            model_timeout_s=runtime.model_timeout_s,
            execution=execution,
        )
    except ModelExecutionTimeout as exc:
        logger.warning("Card translate timed out for run %s: %s", run_id, sanitize_runtime_error(exc, binding=execution.auth))
        raise HTTPException(status_code=502, detail=exc.detail("card_translation")) from None
    except CardExecutionAdmissionError as exc:
        raise HTTPException(status_code=400, detail=exc.detail) from None
    except Exception as exc:
        failure = classify_content_translation_failure(exc)
        logger.warning(
            "Card translate failed for run %s (%s)",
            run_id,
            failure.code,
        )
        raise HTTPException(
            status_code=502,
            detail={
                "code": failure.code,
                "retryable": failure.retryable,
                "provider": provider,
                "model": model,
                "harness": harness,
            },
        ) from None
    store.set_translation(run_id, lang, translated, execution_receipt=execution.receipt)
    return {"run_id": run_id, "lang": lang, "card": translated, "cached": False,
            "execution_receipt": execution.receipt.model_dump()}


@router.post("/analysis/cards/{run_id}/archive")
def archive_card(
    run_id: int,
    body: ArchiveBody,
    store: CardRunStore = Depends(get_card_store),
):
    """Archive (hide from default list) or restore a run."""
    run = store.get(run_id)
    if not run or run.status == "deleted":
        raise HTTPException(status_code=404, detail="card run not found")
    action = "card_archive" if body.archived else "card_restore"
    require_db_write(action, {"run_id": run_id})
    if body.archived:
        target = "archived"
    else:
        # Restore to the real prior status: a promoted card returns to 'saved'
        # (not 'generated'), so it stays out of the auto-archive sweep and keeps
        # its report link consistent.
        target = "saved" if run.saved_report_id is not None else "generated"
    updated = store.set_status(run_id, target)
    return {"run_id": run_id, "status": updated.status if updated else run.status}


@router.delete("/analysis/cards/{run_id}")
def delete_card(
    run_id: int,
    store: CardRunStore = Depends(get_card_store),
):
    """Soft-delete a run (status='deleted')."""
    run = store.get(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="card run not found")
    require_db_write("card_delete", {"run_id": run_id})
    store.set_status(run_id, "deleted")
    return {"deleted": True, "id": run_id}
