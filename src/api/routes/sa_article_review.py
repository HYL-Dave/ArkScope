"""Explicitly installed application commands; no ambient stores or live admission.

API possession alone is not write/spend authority. The trusted composition owner
supplies a profile binding and grants; the client cannot upload either. Unbound
installations remain closed. Only Start/resume wakes the process-local worker.
"""

import asyncio
from contextlib import contextmanager
from dataclasses import dataclass, field
import hmac
import logging
import re
import sqlite3
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

from src.sa.article_relationship_owner import HumanAction, _HumanBefore, apply_human_relationship
from src.sa.article_review_batches import BatchPolicy, bind_batch_route, load_batch_input, preflight_review, start_review
from src.sa.article_review_budget import token_reservation
from src.sa.article_review_evidence import ReviewScope
from src.sa.article_review_executor import _change, execution_state
from src.sa.article_review_reader import read_review, read_review_evidence
from src.sa.article_review_reader_versions import Document, Kind, ReaderVersions
from src.sa.article_review_store import HOST_RECORD_BYTES, _bytes, _identity, _sha


router = APIRouter(prefix="/sa/article-review", tags=["sa-article-review"])
Key = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")]


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Command(Closed):
    request_id: Key


class PreflightRequest(Command):
    scope: ReviewScope


class StartRequest(Command):
    preflight_id: Key
    policy: BatchPolicy

    @field_validator("policy", mode="before")
    @classmethod
    def wire_policy(cls, value):
        if type(value) is dict:
            from src.sa.article_review_completion import CompletionPolicy

            value = dict(value)
            value.setdefault("completion", CompletionPolicy().model_dump(mode="json"))
            return BatchPolicy.model_validate_json(_bytes(value, max_bytes=HOST_RECORD_BYTES))
        return value


class ResumeRequest(Command):
    acknowledge_uncertain_dispatch: bool = False


class TranslationPreview(Closed):
    excerpt: Annotated[str, Field(min_length=1, max_length=16000)] | None = None
    snapshot_id: Annotated[str, Field(min_length=1, max_length=128)]
    path: Annotated[list[Annotated[str, Field(max_length=200)] | Annotated[int, Field(ge=0)]], Field(max_length=24)]
    source_ref: Annotated[str, Field(pattern=r"^(?:cite-|clm-|p|i)[1-9][0-9]{0,6}$")] | None = None


class TranslationConfirm(Closed):
    ticket: Annotated[str, Field(pattern=r"^[a-f0-9]{40}$")]


class ReaderCommand(Closed):
    document: Document
    kind: Kind


class ReaderPreview(ReaderCommand):
    action: Literal["list"]


class ReaderPlanRequest(ReaderCommand):
    action: Literal["preview"]
    previous: Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")] | None = None


class ReaderSaved(ReaderCommand):
    action: Literal["read", "delete"]
    version: Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]


class ReaderConfirm(ReaderCommand):
    action: Literal["confirm"]
    ticket: Annotated[str, Field(pattern=r"^[a-f0-9]{40}$")]
    mode: Literal["whole", "sections", "translation"] | None = None
    retry_uncertain: StrictBool = False


class CapabilityStartRequest(Command):
    preview_id: Key


class HumanPreviewRequest(Command):
    action: HumanAction

    @field_validator("action", mode="before")
    @classmethod
    def wire_action(cls, value):
        return HumanAction.model_validate_json(_bytes(value)) if type(value) is dict else value


class HumanRequest(HumanPreviewRequest):
    expected_before: _HumanBefore

    @field_validator("expected_before", mode="before")
    @classmethod
    def wire_before(cls, value):
        return _HumanBefore.model_validate_json(_bytes(value)) if type(value) is dict else value


@dataclass(frozen=True)
class ReviewGrant:
    token: str = field(repr=False)
    actor: str
    application: bool
    can_write: bool
    can_spend: bool
    origins: tuple[str, ...]


def authorize_review(grants, request, *, write=False, spend=False):
    token = request.headers.get("x-arkscope-token", "").encode("utf-8")
    grant = next((g for g in grants if hmac.compare_digest(g.token.encode("utf-8"), token)), None)
    if grant is None:
        raise HTTPException(401, detail={"code": "review_auth_required"})
    if write or spend:
        if (not grant.application or request.headers.get("origin") not in grant.origins
                or write and not grant.can_write or spend and not grant.can_spend):
            raise HTTPException(403, detail={"code": "review_application_permission_required"})
    return grant


def _error(exc):
    from src.sa.article_review_execution_state import ExecutionStateCapacityError
    value = str(exc)
    code = value if re.fullmatch(r"(?:review|relationship|sa_review)_[a-z0-9_]{1,100}", value) else "review_request_invalid"
    if isinstance(exc, ExecutionStateCapacityError):
        return HTTPException(409, detail={"code": code, "review_capacity": exc.capacity})
    return HTTPException(409, detail={"code": code})


def _require_recovery_state(state):
    if (not isinstance(state, dict) or type(state.get("running")) is not bool
            or type(state.get("revision")) is not int or not isinstance(state.get("state"), str)
            or not isinstance(state.get("steps"), dict) or not isinstance(state.get("errors"), dict)
            or any(not isinstance(step, dict)
                   or step.get("batch_id") is not None and not isinstance(step["batch_id"], str)
                   for step in state["steps"].values())):
        raise ValueError("review_recovery_checkpoint_invalid")


class ReviewApplication:
    def __init__(self, *, store, binding, route_loader, executor, clock, grants, promotions=None,
                 claude_price_basis=None, price_loader=None, require_product_route=False):
        if binding != store.identity or executor.store is not store:
            raise ValueError("review_application_binding_mismatch")
        if len({g.token for g in grants}) != len(grants) or any(not g.token for g in grants):
            raise ValueError("review_application_grants_invalid")
        self.store, self.binding, self.route_loader = store, binding, route_loader
        self.executor, self.clock, self.grants = executor, clock, tuple(grants)
        self.promotions = dict(promotions or {})
        self.claude_price_basis = claude_price_basis
        self.price_loader = price_loader
        self.require_product_route = require_product_route
        self.preflights, self.preflight_requests = {}, {}
        self.tasks, self.woken_requests = {}, set()
        self.lock = asyncio.Lock()
        self.recovery_issues = {}
        from src.sa.article_review_answer_translation import AnswerTranslations
        self.translations = AnswerTranslations()
        self.reader_versions = ReaderVersions(store)

    def price_basis(self, route):
        return self.price_loader(route) if self.price_loader else self.claude_price_basis

    def authorize(self, request, *, write=False, spend=False):
        grant = authorize_review(self.grants, request, write=write, spend=spend)
        if self.store.identity != self.binding:
            raise HTTPException(409, detail={"code": "review_application_binding_changed"})
        return grant

    def preflight(self, body, grant):
        if body.scope.allow_v12_fixture_state:
            raise ValueError("review_fixture_scope_forbidden")
        key = (grant.actor, body.request_id)
        fingerprint = _sha(_bytes(body.scope.model_dump(mode="json")))
        previous = self.preflight_requests.get(key)
        if previous:
            if previous[0] != fingerprint:
                raise ValueError("review_request_replay_conflict")
            return self._summary(previous[1])
        with self.store._connection() as conn:
            pre = preflight_review(conn=conn, scope=body.scope, route=self.route_loader(),
                                   store=self.store, now=self.clock())
        identifier = pre._seal
        self.preflights[identifier] = (grant.actor, pre)
        self.preflight_requests[key] = (fingerprint, identifier)
        return self._summary(identifier)

    def _summary(self, identifier):
        from src.sa.article_review_rate_limit import retry_policy
        from src.sa.article_review_execution_state import STATE_BYTES, CALL_STATE_BYTES, STAGE_STATE_BYTES, BASE_STATE_BYTES
        actor, pre = self.preflights[identifier]
        route = pre.route
        price_basis = self.price_basis(pre._route)
        usage = pre.usage.model_dump(mode="json")
        if route["provenance"]["adapter"] == "claude" and (
                price_basis is not None or pre._route.receipt.limits.max_budget_usd is None):
            reserved = token_reservation(pre._route, max_output_tokens=pre._route.receipt.limits.max_output_tokens,
                                         claude_price_basis=price_basis)
            usage.update(input_tokens=pre.total_calls * reserved.input_tokens,
                         output_tokens=pre.total_calls * reserved.output_tokens, token_assurance=reserved.assurance)
        return dict(status="ok", preflight_id=identifier, actor=actor, created_at=pre.created_at,
            concurrency=dict(default=4, minimum=1, maximum=12) if route['provenance']['adapter']
                in {"openai_api", "anthropic_api"} else dict(default=1, minimum=1, maximum=1),
            execution_state_bound_bytes=pre.execution_state_bound_bytes,
            execution_capacity=dict(limit_bytes=STATE_BYTES, per_call_bytes=CALL_STATE_BYTES,
                stages=len(pre.packet.articles) + len(pre.unit_fingerprints),
                per_stage_bytes=STAGE_STATE_BYTES, fixed_bytes=BASE_STATE_BYTES,
                base_bytes=pre.execution_state_bound_bytes - (len(pre.packet.articles) + len(pre.unit_fingerprints)) * 3 * CALL_STATE_BYTES),
            transport_retry=retry_policy(adapter=route['provenance']['adapter']),
            expires_at=pre.expires_at, article_calls=pre.article_calls, comparison_calls=pre.comparison_calls,
            total_calls=pre.total_calls, image_count=pre.image_count, reusable_dossiers=pre.reusable_dossiers,
            reusable_comparisons=pre.reusable_comparisons, transfer_article_ids=pre.transfer_article_ids,
            missing_bodies=pre.missing_bodies, missing_images=pre.missing_images,
            scope=pre.packet.scope.model_dump(mode="json"),
            before_images=[r.model_dump(mode="json") for r in pre.packet.selected_before_images],
            usage=usage, claude_price_basis=price_basis.model_dump(mode="json") if price_basis else None,
            route=dict(
                model=route["provenance"]["model"], provider=route["provenance"]["provider"],
                effort=route["provenance"]["effort"], adapter=route["provenance"]["adapter"],
                auth_mode=route["provenance"]["auth_mode"], status=route["receipt"]["status"],
                can_confirm_without_probe=self.require_product_route and pre._route.can_confirm_without_probe,
                sdk_compatibility=pre._route.sdk_compatibility,
                timeout_s=route["timeout_s"], limits=route["receipt"]["limits"]), target="copy")

    def _wake(self, bid, request_id):
        if (bid, request_id) in self.woken_requests:
            return
        old = self.tasks.get(bid)
        if old is not None and not old.done():
            return
        state = execution_state(self.store, bid)
        if state and state["state"] != "ready":
            return
        self.woken_requests.add((bid, request_id))
        task = asyncio.create_task(self.executor.run(bid), name="sa-article-review")
        self.tasks[bid] = task
        task.add_done_callback(lambda done: None if done.cancelled() else done.exception())

    def start(self, body, grant):
        from src.sa.article_review_rate_limit import require_retry_channel
        if body.policy.actor != grant.actor:
            raise HTTPException(403, detail={"code": "review_actor_mismatch"})
        with self.store._connection() as conn:
            previous = conn.execute("SELECT * FROM sa_article_review_batches WHERE request_id=?", (body.request_id,)).fetchone()
        if previous is not None:
            root = load_batch_input(self.store, previous["batch_id"])
            require_retry_channel(body.policy.transport_retry_enabled, root['preflight']['route']['provenance']['adapter'])
            root["policy"].setdefault("transport_retry_enabled", False)
            root["policy"].setdefault("allow_unchecked_model", False)
            root["policy"].setdefault("api_concurrency", 1)
            if (_sha(_bytes(root["preflight"], max_bytes=HOST_RECORD_BYTES)) != body.preflight_id
                    or root["policy"] != body.policy.model_dump(mode="json")):
                raise ValueError("review_request_replay_conflict")
            # Reopening a lost response is a stored receipt, not resume authority.
            return self.store._batch(previous)
        retained = self.preflights.get(body.preflight_id)
        if retained is None or retained[0] != grant.actor:
            raise ValueError("review_preflight_missing")
        route = retained[1]._route
        if self.require_product_route and not (route.live_admitted or
                body.policy.allow_unchecked_model and route.can_confirm_without_probe):
            raise ValueError("review_live_admission_required")
        require_retry_channel(body.policy.transport_retry_enabled, retained[1]._route.provenance.adapter)
        price_basis = self.price_basis(retained[1]._route)
        if retained[1]._route.provenance.adapter == "claude" and (
                body.policy.claude_price_basis != price_basis
                or price_basis is None and retained[1]._route.receipt.limits.max_budget_usd is not None):
            raise ValueError("review_approved_token_basis_required")
        result = start_review(store=self.store, preflight=retained[1], request_id=body.request_id,
                              policy=body.policy, now=self.clock())
        self.executor.authorize_admission_retry(result["batch_id"], action="start", request_id=body.request_id)
        self._wake(result["batch_id"], body.request_id)
        return result

    def stop(self, bid, body):
        load_batch_input(self.store, bid)
        result = self.executor.stop(bid, request_id=body.request_id)
        return {"state": result["state"], "batch_id": bid}

    def cancel(self, bid, body):
        load_batch_input(self.store, bid)
        result = self.executor.cancel(bid, request_id=body.request_id)
        task = self.tasks.get(bid)
        if task and not task.done():
            task.cancel()
        return {"state": result["state"], "batch_id": bid}

    def resume(self, bid, body):
        route = self.route_loader()
        if self.require_product_route and not route.live_admitted:
            policy = load_batch_input(self.store, bid)["policy"]
            if not (policy.get("allow_unchecked_model") is True and route.can_confirm_without_probe):
                raise ValueError("review_live_admission_required")
        bind_batch_route(self.store, bid, route)
        result = self.executor.resume(bid, request_id=body.request_id,
            acknowledge_uncertain_dispatch=body.acknowledge_uncertain_dispatch)
        self._wake(bid, body.request_id)
        return {"state": result["state"], "batch_id": bid}

    def recover(self):
        """Startup settles dead local journals; it never schedules a request."""
        from src.sa.article_review_execution_state import recovery_batches
        try:
            with self.store._connection() as conn:
                batches = recovery_batches(conn)
        except (ValueError, OSError, sqlite3.Error):
            self.recovery_issues["store"] = "review_store_unavailable"
            logging.getLogger(__name__).warning("review_startup_recovery_unavailable")
            return
        for bid in batches:
            try:
                load_batch_input(self.store, bid)
                state = execution_state(self.store, bid)
                if state is None:
                    continue
                _require_recovery_state(state)
                if not state["running"]:
                    self.executor.recover_transport_archives(bid)
                    continue
                self.executor._quiescent(state)
                self.executor.recover_transport_archives(bid)
                def interrupted(value, conn):
                    _require_recovery_state(value)
                    self.executor._quiescent(value)
                    value.update(state="interrupted", running=False, pid=None, process_identity=None)
                    value.pop("recovery", None)
                    value["errors"]["execution"] = "review_process_interrupted"
                state = _change(self.store, bid, self.clock(), interrupted)
                self.store.recover_interrupted(bid, executor_quiesced=True)
                for child in {s["batch_id"] for s in state["steps"].values() if s.get("batch_id")}:
                    self.store.recover_interrupted(child, executor_quiesced=True)
                self.recovery_issues.pop(bid, None)
            except (ValueError, KeyError, TypeError, OSError, sqlite3.Error) as exc:
                if str(exc) in {"review_root_manifest_invalid", "review_executor_not_quiescent"}:
                    continue
                reason = ("review_process_identity_uncertain" if isinstance(exc, PermissionError)
                          or str(exc) == "review_process_identity_uncertain" else "review_recovery_unavailable")
                self.recovery_issues[bid] = reason
                try:
                    # Keep malformed current state byte-for-byte for diagnosis.
                    # Only a valid state can receive an ordinary recovery marker.
                    _require_recovery_state(execution_state(self.store, bid))
                    _change(self.store, bid, self.clock(), lambda value, conn: value.update(
                        recovery=dict(status="manual_intervention", reason=reason)))
                except (ValueError, KeyError, TypeError, OSError, sqlite3.Error):
                    logging.getLogger(__name__).warning("review_startup_recovery_unavailable")

    async def close(self):
        tasks = tuple(self.tasks.values())
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    @contextmanager
    def owner_connection(self):
        conn = sqlite3.connect(self.store.db_path.as_uri() + "?mode=rw", uri=True, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA busy_timeout=10000")
            if _identity(conn) != self.binding:
                raise ValueError("review_application_binding_changed")
            yield conn
        finally:
            conn.close()


def application(request: Request, response: Response):
    value = getattr(request.app.state, "sa_article_review", None)
    if not isinstance(value, ReviewApplication):
        raise HTTPException(503, detail={"code": "review_application_unbound"})
    value.authorize(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return value


async def _command(request, service, call, *, write=False, spend=False):
    grant = service.authorize(request, write=write, spend=spend)
    async with service.lock:
        try:
            return call(grant)
        except ValueError as exc:
            raise _error(exc) from None
        except (OSError, sqlite3.Error):
            raise HTTPException(503, detail={"code": "review_store_unavailable"}) from None


@router.get("/capabilities")
def capabilities(request: Request, service=Depends(application)):
    grant = service.authorize(request)
    # Same-origin browser GETs may omit Origin. Commands still enforce it in
    # authorize(); this response describes grants, not a write authorization.
    local = grant.application
    return dict(actor=grant.actor, can_write=bool(local and grant.can_write),
                can_spend=bool(local and grant.can_spend), target="copy",
                **({"requires_product_route": True} if service.require_product_route else {}))


@router.post("/preflight")
async def preflight(body: PreflightRequest, request: Request, service=Depends(application)):
    return await _command(request, service, lambda grant: service.preflight(body, grant))


@router.post("/batches")
async def start(body: StartRequest, request: Request, service=Depends(application)):
    return await _command(request, service, lambda grant: service.start(body, grant), write=True, spend=True)


@router.post("/batches/{batch_id}/cancel")
async def cancel(batch_id: Key, body: Command, request: Request, service=Depends(application)):
    return await _command(request, service, lambda grant: service.cancel(batch_id, body), write=True)


@router.post("/batches/{batch_id}/stop")
async def stop(batch_id: Key, body: Command, request: Request, service=Depends(application)):
    return await _command(request, service, lambda grant: service.stop(batch_id, body), write=True)


@router.post("/batches/{batch_id}/resume")
async def resume(batch_id: Key, body: ResumeRequest, request: Request, service=Depends(application)):
    return await _command(request, service, lambda grant: service.resume(batch_id, body), write=True, spend=True)


@router.get("/batches/{batch_id}")
def batch(batch_id: Key, view: Literal["units", "articles", "decisions", "exceptions"] = "units",
          offset: int = Query(0, ge=0), limit: int = Query(5, ge=1, le=100),
          snapshot_id: str | None = None, service=Depends(application), workspace: bool = False,
          issue_filter: Annotated[str, Query(pattern=r"^[a-z][a-z0-9_]{0,79}$")] = "all",
          stage_filter: Literal["all", "not_attempted", "active", "saved", "reused", "attention", "uncertain"] = "all",
          decision_filter: Literal["all", "review", "ambiguous", "needs_evidence", "protected_conflict", "unable_to_judge", "not_answered", "context_only"] = "all"):
    return read_review(service.store.db_path, batch_id=batch_id, view=view,
                       offset=offset, limit=limit, snapshot_id=snapshot_id, assets=service.store.assets,
                       stage_filter=stage_filter, decision_filter=decision_filter, issue_filter=issue_filter, workspace=workspace)


@router.get("/batches/{batch_id}/articles/{article_id}")
def batch_article(batch_id: Key, article_id: Key, service=Depends(application), image_ref: Key | None = None):
    from src.sa.article_review_reader import read_batch_article
    try:
        return read_batch_article(service.store, batch_id, article_id, media=True, image_ref=image_ref)
    except ValueError as exc:
        raise _error(exc) from None


@router.get("/batches/{batch_id}/completion/{unit_id}/{round}")
def completion(batch_id: Key, unit_id: Key, round: Annotated[int, Field(ge=0, le=2)],
               text_offset: int = Query(0, ge=0), text_limit: int = Query(1000, ge=1, le=4000),
               snapshot_id: str | None = None, service=Depends(application), full: bool = False, article_body: bool = False,
               source_ref: str | None = Query(None, pattern=r"^(?:cite-|clm-|p|i)[1-9][0-9]{0,6}$"),
               image_ref: Key | None = None):
    from src.sa.article_review_completion_reader import read_completion

    return read_completion(service.store.db_path, batch_id=batch_id, unit_id=unit_id, round=round,
        text_offset=text_offset, text_limit=text_limit, snapshot_id=snapshot_id, assets=service.store.assets,
        full=full, source_ref=source_ref, article_body=article_body, image_ref=image_ref)


@router.get("/batches")
def batches(offset: int = Query(0, ge=0), limit: int = Query(5, ge=1, le=20),
            snapshot_id: str | None = None, service=Depends(application)):
    from src.sa.article_review_http_reads import read_batches
    try:
        return read_batches(service.store, offset=offset, limit=limit, snapshot_id=snapshot_id)
    except ValueError as exc:
        raise _error(exc) from None


@router.post("/batches/{batch_id}/completion/{unit_id}/{round}/translation")
def answer_translation(batch_id: Key, unit_id: Key, round: Annotated[int, Field(ge=0, le=2)],
                       body: TranslationPreview | TranslationConfirm, request: Request, service=Depends(application)):
    from src.sa.article_review_answer_translation import select_text
    from src.sa.article_review_completion_reader import read_completion
    grant = service.authorize(request, spend=True)
    target = batch_id, unit_id, round
    try:
        if isinstance(body, TranslationConfirm):
            return service.translations.confirm(grant.actor, target, body.ticket)
        page = read_completion(service.store.db_path, batch_id=batch_id, unit_id=unit_id, round=round,
                               full=True, snapshot_id=body.snapshot_id, source_ref=body.source_ref, assets=service.store.assets)
        if body.source_ref:
            source = page.get("source") or {}
            excerpt = ("".join(source.get(key, "") for key in ("before", "quote", "after"))
                       if source.get("kind") == "paragraph" else source.get("text"))
            if page["status"] != "ok" or body.path or not excerpt:
                raise ValueError("review_translation_source_unavailable")
        else:
            excerpt = select_text(page, body.path)
        if body.excerpt is not None:
            if body.excerpt not in excerpt:
                raise ValueError("review_translation_source_unavailable")
            excerpt = body.excerpt
        return service.translations.preview(grant.actor, target, excerpt)
    except ValueError as exc:
        raise _error(exc) from None
    except Exception:
        raise HTTPException(502, detail={"code": "review_translation_unavailable"}) from None


@router.post("/reader/versions")
def reader_versions(body: Annotated[ReaderPreview | ReaderPlanRequest | ReaderSaved | ReaderConfirm, Field(discriminator="action")],
                    request: Request, service=Depends(application)):
    grant = service.authorize(request, write=body.action in {"confirm", "delete"},
                              spend=body.action in {"preview", "confirm"})
    versions = service.reader_versions
    scope = versions.scope(grant.actor, body.document)
    try:
        if body.action == "list":
            return {"versions": versions.list_versions(scope, body.kind)}
        if isinstance(body, ReaderSaved):
            return versions.read(scope, body.kind, body.version, remove=body.action == "delete")
        if isinstance(body, ReaderConfirm):
            return versions.confirm(grant.actor, body.document, body.kind, body.ticket, mode=body.mode,
                                    retry_uncertain=body.retry_uncertain)
        return versions.preview(grant.actor, body.document, body.kind, previous=body.previous)
    except ValueError as exc:
        raise _error(exc) from None
    except Exception:
        raise HTTPException(502, detail={"code": "review_reader_unavailable"}) from None


@router.get("/decisions/{decision_id}/evidence")
def evidence(decision_id: Key, offset: int = Query(0, ge=0), limit: int = Query(2, ge=1, le=20),
             text_offset: int = Query(0, ge=0), text_limit: int = Query(1000, ge=1, le=4000),
             snapshot_id: str | None = None, service=Depends(application), full: bool = False):
    return read_review_evidence(service.store.db_path, decision_id=decision_id, offset=offset, limit=limit,
                               text_offset=text_offset, text_limit=text_limit, snapshot_id=snapshot_id, assets=service.store.assets, full=full)


@router.get("/selection")
def selection(mode: Literal["events", "articles", "links", "targets"] = "events", q: str | None = Query(None, max_length=200),
              offset: int = Query(0, ge=0), limit: int = Query(5, ge=1, le=100),
              snapshot_id: str | None = None, service=Depends(application),
              workspace: bool = False, history: Literal["all", "no_record", "has_result", "check_attempt"] | None = None):
    from src.sa.article_review_http_reads import read_selection
    try:
        return read_selection(service.store, mode=mode, q=q, offset=offset, limit=limit, snapshot_id=snapshot_id, history=history, workspace=workspace)
    except ValueError as exc:
        raise _error(exc) from None


@router.post("/relationships/preview")
async def human_preview(body: HumanPreviewRequest, request: Request, service=Depends(application)):
    from src.sa.article_review_http_reads import read_human_before
    def preview(grant):
        if body.action.actor != grant.actor:
            raise HTTPException(403, detail={"code": "review_actor_mismatch"})
        return read_human_before(service.store, action=body.action, resolve_action=True)
    return await _command(request, service, preview)


@router.post("/relationships/human")
async def human(body: HumanRequest, request: Request, service=Depends(application)):
    def apply(grant):
        if body.action.actor != grant.actor:
            raise HTTPException(403, detail={"code": "review_actor_mismatch"})
        with service.owner_connection() as conn:
            return apply_human_relationship(conn, action=body.action.model_dump(mode="json"),
                expected_before=body.expected_before.model_dump(mode="json"), request_id=body.request_id,
                now=service.clock()).model_dump(mode="json")
    return await _command(request, service, apply, write=True)


@router.post("/promotions/{promotion_id}/apply")
async def promote(promotion_id: Key, body: Command, request: Request, service=Depends(application)):
    from src.sa.article_review_promotion import promote_verified_results
    def apply(grant):
        sealed = service.promotions.get(promotion_id)
        if sealed is None or sealed.approval.actor != grant.actor:
            raise HTTPException(403, detail={"code": "review_promotion_not_authorized"})
        if body.request_id != sealed.approval.approval_id:
            raise ValueError("review_promotion_request_mismatch")
        with service.owner_connection() as conn:
            receipts = promote_verified_results(conn, sealed=sealed, assets=service.store.assets, now=service.clock())
        return {"status": "ok", "promotion_id": promotion_id,
                "receipts": [r.model_dump(mode="json") for r in receipts]}
    return await _command(request, service, apply, write=True)


@router.get("/assets/{digest}")
def asset(digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")], decision_id: Key,
          service=Depends(application)):
    from src.sa.article_review_http_reads import read_asset_png
    try:
        data = read_asset_png(service.store, digest=digest, decision_id=decision_id)
    except (ValueError, OSError) as exc:
        raise HTTPException(404, detail={"code": "review_asset_unavailable"}) from None
    return Response(data, media_type="image/png", headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox", "Cross-Origin-Resource-Policy": "same-origin"})


def runtime_owner(request: Request, response: Response):
    runtime = getattr(request.app.state, "sa_article_review_runtime", None)
    if runtime is None:
        raise HTTPException(503, detail={"code": "review_application_unbound"})
    runtime.authorize(request)
    response.headers["Cache-Control"] = "no-store"
    return runtime


@router.get("/runtime")
def runtime_status(request: Request, runtime=Depends(runtime_owner)):
    grant = runtime.authorize(request)
    return {**runtime.status(), "can_write": grant.can_write, "can_spend": grant.can_spend}


@router.post("/runtime/retry")
async def runtime_retry(body: Command, request: Request, runtime=Depends(runtime_owner)):
    runtime.authorize(request, write=True)
    async with runtime.lock:
        try:
            return runtime.start()
        except ValueError as exc:
            raise _error(exc) from None


def _capability_owner(runtime):
    if runtime.state != "ready" or runtime.capabilities is None:
        raise HTTPException(409, detail={"code": runtime.reason or "review_setup_required"})
    return runtime.capabilities


@router.post("/capability-checks/preview")
async def capability_preview(body: Command, request: Request, runtime=Depends(runtime_owner)):
    grant = runtime.authorize(request, write=True)
    async with runtime.lock:
        try:
            from src.sa.article_review_io import durable
            return await durable(_capability_owner(runtime).preview, actor=grant.actor, request_id=body.request_id)
        except (ValueError, OSError) as exc:
            raise _error(exc) from None


@router.post("/capability-checks")
async def capability_start(body: CapabilityStartRequest, request: Request, runtime=Depends(runtime_owner)):
    grant = runtime.authorize(request, write=True, spend=True)
    async with runtime.lock:
        try:
            return await _capability_owner(runtime).start(actor=grant.actor,
                request_id=body.request_id, preview_id=body.preview_id)
        except (ValueError, OSError) as exc:
            raise _error(exc) from None


@router.get("/capability-checks/{preview_id}")
def capability_status(preview_id: Key, request: Request, runtime=Depends(runtime_owner)):
    grant = runtime.authorize(request)
    try:
        return _capability_owner(runtime).status(preview_id, actor=grant.actor)
    except (ValueError, OSError) as exc:
        raise _error(exc) from None
