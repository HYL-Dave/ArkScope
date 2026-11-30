"""Explicit local execution only. Nothing here is a product admission source."""

from copy import deepcopy
from dataclasses import replace
import json
import os
from threading import RLock
import time
from types import SimpleNamespace

from src.model_routing import task_route_admission_detail
from src.sa.article_review_budget import effective_output_cap, token_reservation
from src.sa.article_review_route import (
    TASK, CapabilityReceipt, DispatchAdmission, PinnedTaskRoute, ReviewRoute,
    ReviewUnavailable, _check_route, _digest, _json, _stage, bind_review_credential,
    review_generation, review_payload_preflight,
)
from src.sa.article_review_transport import run_review_transport, safe_delivery
from src.sa.article_review_diagnostics import diagnostic_scope
from src.sa.article_review_dossiers import DossierError
from src.sa.article_review_decisions import ComparisonError

from .contracts import (
    MATRIX, PROBE_MATRIX, StageEvidence, TrialApproval, TrialAuthorization, callable_digest, code_identity,
    restore_authorization, value_digest,
)
from .refresh import TrialStoreGuard
from . import diagnostics
from .failure_policy import row_stop
from .synthetic_events import SyntheticOutcomeError


REQUEST_TIMEOUT_S = 1800.0


def environment_preflight():
    # Presence only. Never retain values, which can contain private configuration.
    names = tuple("ARKSCOPE_SA_ARTICLE_CLASSIFICATION_" + field for field in
                  ("PROVIDER", "MODEL", "EFFORT", "TIMEOUT_S"))
    return {"task_overrides_unset": all(name not in os.environ for name in names),
            "present_override_names": [name for name in names if name in os.environ]}


def _approval(approval, *, digest, reference, phase):
    if (type(approval) is not TrialApproval or approval.authorization_sha256 != digest or
            approval.approval_reference != reference or approval.phase != phase):
        raise ValueError("trial_typed_approval_required")


def issue(ledger, *, authorization, approval, now=None):
    if type(authorization) is not TrialAuthorization:
        raise ValueError("trial_typed_authorization_required")
    raw = authorization.model_dump(mode="json")
    digest = value_digest(raw)
    _approval(approval, digest=digest, reference=authorization.approval_reference, phase=authorization.phase)
    now = time.time() if now is None else now
    if not authorization.issued_at <= now < authorization.expires_at:
        raise ValueError("trial_authorization_expired")
    if code_identity() != authorization.frozen_code:
        raise ValueError("trial_code_changed")
    with ledger.edit() as state:
        if authorization.id in state["grants"]:
            raise ValueError("trial_authorization_exists")
        if authorization.ledger_instance_id != state["instance_id"]:
            raise ValueError("trial_wrong_ledger")
        state["grants"][authorization.id] = dict(authorization=raw, sha256=digest,
            status="issued", reason=None, attempts={}, additions=[],
            preflight=environment_preflight())


def resolve_pair(row, *, credential_store, token_store):
    """No task config, active-account selection, environment fallback or writes."""
    pair = row.receipt.pairing
    if task_route_admission_detail(pair.provider, pair.model, pair.effort, task=TASK):
        raise ValueError("trial_pairing_not_admitted")
    binding, policy, revision = bind_review_credential(provider=pair.provider,
        credential_id=pair.credential_id, credential_store=credential_store, token_store=token_store)
    if (binding.auth_mode, policy, revision) != (pair.auth_mode, pair.credential_policy, pair.auth_revision):
        raise ReviewUnavailable("review_pairing_changed")
    if len(row.receipt.schema_probes) != 2 or {
        p.stage: p.schema_sha256 for p in row.receipt.schema_probes
    } != {stage: _digest(_stage(stage)[1]) for stage in ("dossier", "comparison")}:
        raise ReviewUnavailable("review_schema_unverified")
    # Even real-phase private evidence does not turn this route into product
    # live admission: it always needs the one-request in-memory authority.
    receipt = row.receipt.model_copy(update={"status": "fixture_passed"})
    route = ReviewRoute(task_route=PinnedTaskRoute(task=TASK, provider=pair.provider,
        model=pair.model, effort=pair.effort), timeout_s=REQUEST_TIMEOUT_S, provenance=pair, receipt=receipt)
    route._binding = binding
    _check_route(route)
    return route


def _transport(adapter):
    from src.auth_drivers.article_review_openai_api import OpenAIReviewTransport
    from src.auth_drivers.article_review_anthropic_api import AnthropicReviewTransport
    from src.auth_drivers.article_review_chatgpt import ChatGPTReviewTransport
    from src.auth_drivers.article_review_claude import ClaudeReviewTransport
    return dict(openai_api=OpenAIReviewTransport, anthropic_api=AnthropicReviewTransport,
                chatgpt=ChatGPTReviewTransport, claude=ClaudeReviewTransport)[adapter]


def _charge(grant, row_id, dimension):
    from .rounds import physical_attempts

    return sum(a[dimension] if a[dimension] is not None else a["reservation"][dimension]
               for logical in grant["attempts"].values() if logical["row_id"] == row_id
               for a in physical_attempts(logical))


def _budget_shortfall(grant, row, reservation=None):
    for dimension in ("input_tokens", "output_tokens"):
        limit = getattr(row, dimension) + sum(
            addition[dimension] for addition in grant["additions"] if addition["row_id"] == row.id)
        used = _charge(grant, row.id, dimension)
        reserved = getattr(reservation, dimension) if reservation is not None else 0
        if used + reserved > limit:
            return dict(row_id=row.id, dimension=dimension, charged=used, limit=limit)
    return None


def _check_row_failures(grant, row_id):
    stopped = row_stop(grant["attempts"], row_id)
    if stopped:
        raise ValueError(stopped["reason_code"])


def _pending_completion(attempt, row):
    return (attempt is not None and row.completion is not None
            and attempt.get("status") == "failed" and attempt.get("completion_stop") == "pending"
            and attempt.get("completion_feedback") is not None
            and attempt.get("completion", {}).get("round", 3) < row.completion.max_repairs)


def _seed_only_recovery(grant, authorization):
    from .seeds import check_seed_event

    if not grant["attempts"]:
        return False
    plans = {row.id + "/" + stage.id: (row, stage) for row in authorization.rows for stage in row.stages}
    for key, attempt in grant["attempts"].items():
        if key not in plans or attempt.get("kind") != "historical_seed" or attempt.get("rounds"):
            return False
        row, stage = plans[key]
        seed = check_seed_event(attempt)
        if (stage.seed_sha256 != value_digest(seed.model_dump(mode="json"))
                or not _pending_completion(attempt, row)):
            return False
    return True


def _check_seed_duplicate(state, seed):
    from .rounds import answer_attempts

    identity = (seed.original_request_sha256, seed.original_pair_sha256)
    for grant in state["grants"].values():
        for attempt in grant["attempts"].values():
            first = answer_attempts(attempt)[0]
            if first.get("kind") == "historical_seed":
                old = first["seed"]
                if identity == (old["original_request_sha256"], old["original_pair_sha256"]):
                    raise ValueError("trial_seed_duplicate")


class _Admission(DispatchAdmission):
    def __init__(self, runner, row, route, key, request_sha256, request):
        self.runner, self.row, self.route = runner, row, route
        self.key, self.request_sha256, self.active = key, request_sha256, True
        self.request = deepcopy(request)

    @property
    def active(self):
        return self._active and not self.runner._closed

    @active.setter
    def active(self, value):
        self._active = value

    def check(self, route, request):
        with self.runner._dispatch_lock:
            if not self.active or route is not self.route or self.key not in self.runner._active:
                raise ReviewUnavailable("review_live_admission_required")

        self.runner._check_running(allow_paused=True)
        current = self.runner._resolve_pair(self.row)
        if current.provenance != route.provenance:
            self.runner.close("credential_changed")
            raise ReviewUnavailable("review_pairing_changed")
        measured = review_payload_preflight(route, request=request)
        grant = self.runner._grant()
        attempt = grant["attempts"].get(self.key)
        if (attempt is None or attempt["status"] != "running" or
                measured["request_sha256"] != self.request_sha256 or
                attempt["request_sha256"] != self.request_sha256):
            raise ReviewUnavailable("review_live_admission_required")
        # Store/ledger I/O above may overlap a failed durable close.
        with self.runner._dispatch_lock:
            if not self.active or self.key not in self.runner._active:
                raise ReviewUnavailable("review_live_admission_required")

    def check_controls(self, controls):
        self.check(self.route, self.request)
        generation = self.request["generation"]
        expected = {"model": generation["model"], **generation["parameters"]}
        required = {"model", "effort", "max_output_tokens"}
        if self.route.receipt.limits.max_budget_usd is not None:
            required.add("max_budget_usd")
        if (self.route.provenance.adapter != "claude" or controls != expected or
                set(controls) != required):
            raise ReviewUnavailable("review_controls_unsupported")


class TrialRunner:
    def __init__(self, ledger, authorization_id, *, credential_store, token_store, clock=time.time,
                 official_refresh_credential_id=None):
        self.ledger, self.authorization_id = ledger, authorization_id
        self.clock = clock
        self._stores = TrialStoreGuard(credential_store=credential_store, token_store=token_store,
                                      on_violation=self.close)
        self.credential_store, self.token_store = self._stores.credential_store, self._stores.token_store
        self.official_refresh_credential_id = official_refresh_credential_id
        self._session = None
        self._active = {}
        self._dispatch_lock = RLock()
        self._closed = False
        self.authorization = None

    def _grant(self):
        state = self.ledger.read()
        grant = state["grants"].get(self.authorization_id)
        if grant is None:
            raise ValueError("trial_authorization_missing")
        if value_digest(grant["authorization"]) != grant["sha256"]:
            raise ValueError("trial_state_invalid")
        if state["instance_id"] != grant["authorization"]["ledger_instance_id"]:
            raise ValueError("trial_wrong_ledger")
        return grant

    def __enter__(self):
        if self._session is not None:
            raise ValueError("trial_concurrent_execution")
        self._session = self.ledger.acquire_session()
        try:
            grant = self._grant()
            self.authorization = restore_authorization(grant["authorization"])
            if grant["status"] == "closed":
                raise ValueError("trial_closed")
            recovering_seed = grant["status"] == "running" and _seed_only_recovery(grant, self.authorization)
            if grant["status"] == "running" and not recovering_seed:
                self.close("interrupted_recovery")
                raise ValueError("trial_interrupted_recovery")
            if grant["status"] != "issued" and not recovering_seed:
                raise ValueError("trial_budget_paused")
            self._check_identity()
            with self.ledger.edit() as state:
                current = state["grants"][self.authorization_id]
                if current["status"] == "closed":
                    raise ValueError("trial_closed")
                if current["status"] != grant["status"] or current["sha256"] != grant["sha256"]:
                    raise ValueError("trial_state_changed")
                current["status"] = "running"
            return self
        except BaseException:
            self.ledger.release_session(self._session)
            self._session = None
            raise

    def __exit__(self, exc_type, exc, tb):
        try:
            budget_pause = (exc_type is None or (type(exc) is ValueError and str(exc) == "trial_budget_paused"))
            if not budget_pause or self._grant()["status"] != "paused":
                self.close("interrupted" if exc_type else "operator_finished")
        finally:
            self.ledger.release_session(self._session)
            self._session = None

    def close(self, reason="operator_closed"):
        allowed = {"operator_closed", "operator_finished", "interrupted", "interrupted_recovery",
                   "expired", "code_changed", "reservation_exceeded", "completed", "credential_changed",
                   "token_save_forbidden", "token_delete_forbidden", "settings_write_forbidden",
                   "token_save_failed", "official_refresh_failed", "diagnostic_write_failed"}
        if reason not in allowed:
            raise ValueError("trial_reason_invalid")
        # Revocation must survive failure of the durable close write.
        self._closed = True
        with self._stores.lock, self.ledger.edit() as state:
            grant = state["grants"][self.authorization_id]
            if grant["status"] != "closed":
                grant.update(status="closed", reason=reason)

    def block_settings_write(self, *args, **kwargs):
        self._stores.block_settings_write()

    def _resolve_pair(self, row):
        try:
            return resolve_pair(row, credential_store=self.credential_store, token_store=self.token_store)
        except ReviewUnavailable:
            self.close("credential_changed")
            raise

    def _check_identity(self):
        if not self.authorization.issued_at <= self.clock() < self.authorization.expires_at:
            self.close("expired")
            raise ValueError("trial_authorization_expired")
        if code_identity() != self.authorization.frozen_code:
            self.close("code_changed")
            raise ValueError("trial_code_changed")

    def _check_running(self, *, allow_paused=False):
        if self._closed:
            raise ValueError("trial_closed")
        if self._session is None:
            raise ValueError("trial_session_required")
        grant = self._grant()
        if grant["status"] == "closed":
            raise ValueError("trial_closed")
        self._stores.check()
        if grant["status"] != "running" and not (allow_paused and grant["status"] == "paused"):
            raise ValueError("trial_budget_paused")
        if grant["authorization"] != self.authorization.model_dump(mode="json"):
            raise ValueError("trial_state_invalid")
        self._check_identity()

    def preflight_budget(self, row_id, stage_id):
        """Pause before callbacks without resolving credentials or consuming an attempt."""
        self._check_running()
        row = next((row for row in self.authorization.rows if row.id == row_id), None)
        stage = next((stage for stage in row.stages if stage.id == stage_id), None) if row else None
        if stage is None:
            raise ValueError("trial_stage_not_authorized")
        key = row_id + "/" + stage_id
        with self.ledger.edit() as state:
            grant = state["grants"][self.authorization_id]
            if grant["status"] == "closed":
                raise ValueError("trial_closed")
            if grant["status"] != "running":
                raise ValueError("trial_state_changed")
            if key in grant["attempts"] and not _pending_completion(grant["attempts"][key], row):
                raise ValueError("trial_attempt_consumed")
            _check_row_failures(grant, row_id)
            for dependency in stage.dependencies:
                if (grant["attempts"].get(row_id + "/" + dependency) or {}).get("status") != "validated":
                    raise ValueError("trial_dependency_unavailable")
            # An imported answer can validate without budget. Reserve only after
            # its atomic import if current validation actually requires a send.
            if stage.seed_sha256 is not None and key not in grant["attempts"]:
                return
            # Reservation math needs capability metadata, not a bound credential
            # or a dispatch-capable route. Dispatch rechecks the actual route.
            metadata = SimpleNamespace(provenance=row.receipt.pairing, receipt=row.receipt)
            if stage.max_output_tokens > effective_output_cap(metadata):
                raise ValueError("trial_output_limit")
            reservation = token_reservation(metadata, max_output_tokens=stage.max_output_tokens,
                                            claude_price_basis=row.claude_price_basis)
            shortfall = _budget_shortfall(grant, row, reservation)
            if shortfall is not None:
                grant.update(status="paused", reason="budget", paused=shortfall)
        if shortfall is not None:
            raise ValueError("trial_budget_paused")

    async def run_stage(self, row_id, stage_id, *, inputs, build, validate, transport=None, seed=None,
                        defer_repairs: bool = False):
        if type(defer_repairs) is not bool:
            raise ValueError("trial_completion_scheduling_invalid")
        key = row_id + "/" + stage_id
        with self._dispatch_lock:
            if self.authorization is None:
                raise ValueError("trial_session_required")
            row = next((row for row in self.authorization.rows if row.id == row_id), None)
            stage = next((stage for stage in row.stages if stage.id == stage_id), None) if row else None
            if stage is None:
                raise ValueError("trial_stage_not_authorized")
            if (key in self._active or len(self._active) >= row.max_concurrency
                    or any(active_row != row_id for active_row, _ in self._active.values())
                    or stage.stage == "comparison" and any(
                        kind == "comparison" for _, kind in self._active.values())):
                raise ValueError("trial_concurrent_execution")
            self._active[key] = (row_id, stage.stage)
        try:
            return await self._run_stage(row_id, stage_id, inputs=inputs, build=build,
                validate=validate, transport=transport, seed=seed, defer_repairs=defer_repairs)
        finally:
            with self._dispatch_lock:
                self._active.pop(key, None)

    async def _run_stage(self, row_id, stage_id, *, inputs, build, validate, transport, seed, defer_repairs):
        self._check_running()
        inputs = deepcopy(inputs)
        row = next((r for r in self.authorization.rows if r.id == row_id), None)
        stage = next((s for s in row.stages if s.id == stage_id), None) if row else None
        if stage is None:
            raise ValueError("trial_stage_not_authorized")
        key = row_id + "/" + stage_id
        grant = self._grant()
        previous = grant["attempts"].get(key)
        if previous is not None and not _pending_completion(previous, row):
            raise ValueError("trial_attempt_consumed")
        from .rounds import answer_attempts
        from .seeds import HistoricalSeed, checked_payload, guarded_seed_event

        retained_seed = None
        if previous is not None:
            first = answer_attempts(previous)[0]
            if first.get("kind") == "historical_seed":
                retained_seed = first
                stored_seed = HistoricalSeed.model_validate_json(_json(first["seed"]))
                checked_payload(stored_seed, stage.seed_sha256)
                if seed is not None and checked_payload(seed, stage.seed_sha256) != stored_seed:
                    raise ValueError("trial_seed_pin_changed")
                seed = stored_seed
        if seed is not None or stage.seed_sha256 is not None:
            checked_payload(seed, stage.seed_sha256)
            if previous is not None and retained_seed is None:
                raise ValueError("trial_seed_history_invalid")
        _check_row_failures(grant, row_id)
        if value_digest(inputs) != stage.input_sha256:
            raise ValueError("trial_input_changed")
        if callable_digest(build) != stage.builder_sha256 or callable_digest(validate) != stage.validator_sha256:
            raise ValueError("trial_callable_changed")
        if self.authorization.phase == "probe":
            from .probe import check_stage
            check_stage(stage, inputs=inputs, build=build, validate=validate)
        elif stage.probe is not None:
            from .synthetic import check_stage
            check_stage(stage, inputs=inputs, build=build, validate=validate)
        dependencies = {}
        for dependency in stage.dependencies:
            earlier = grant["attempts"].get(row_id + "/" + dependency)
            if earlier is None or earlier["status"] != "validated":
                raise ValueError("trial_dependency_unavailable")
            dependencies[dependency] = deepcopy(earlier["evidence"]["value"])
        route = self._resolve_pair(row)
        if stage.max_output_tokens > effective_output_cap(route):
            raise ValueError("trial_output_limit")
        request = build(route, deepcopy(inputs), deepcopy(dependencies))
        expected = review_generation(route, stage=stage.stage, max_output_tokens=stage.max_output_tokens,
                                     max_budget_usd=row.receipt.limits.max_budget_usd)
        if request["stage"] != stage.stage or request["generation"] != expected:
            raise ValueError("trial_request_changed")
        if row.completion is not None:
            from src.sa.article_review_completion import initial_request

            request = initial_request(request, row.completion)
        measured = review_payload_preflight(route, request=request)
        ceiling = dict(schema_version=1, approved=True, allow_unknown_cost=True,
            pair_sha256=measured["pair_sha256"], request_sha256=measured["request_sha256"],
            max_context_bytes=measured["context_bytes"], max_images=measured["images"],
            max_image_bytes=measured["image_bytes"], max_output_bytes=measured["output_bytes"],
            max_output_tokens=stage.max_output_tokens, max_budget_usd=row.receipt.limits.max_budget_usd)
        reservation = token_reservation(route, max_output_tokens=stage.max_output_tokens,
                                        claude_price_basis=row.claude_price_basis)
        cls = _transport(route.provenance.adapter)
        transport = cls() if transport is None else transport
        if type(transport) is not cls or getattr(transport, "_test_only", False):
            raise ValueError("trial_reviewed_transport_required")
        original = deepcopy(request)
        if seed is not None:
            event = guarded_seed_event(seed, route=route, row=row, stage=stage, request=request, measured=measured,
                inputs=inputs, dependencies=dependencies, validate=validate)
            if retained_seed is not None:
                for field in ("completion", "completion_feedback", "status", "evidence", "result"):
                    if retained_seed[field] != event[field]:
                        raise ValueError("trial_seed_history_invalid")
            else:
                self._check_running()
                with self.ledger.edit() as state:
                    current = state["grants"][self.authorization_id]
                    if current["status"] != "running" or key in current["attempts"]:
                        raise ValueError("trial_state_changed")
                    _check_row_failures(current, row_id)
                    _check_seed_duplicate(state, seed)
                    current["attempts"][key] = event
                previous = event
                if event["completion_stop"] != "pending":
                    return StageEvidence.model_validate_json(_json(event["evidence"])) if event["evidence"] else None
                if defer_repairs:
                    return None
        if previous is not None:
            from src.sa.article_review_completion import CompletionFeedback, completion_feedback, repair_request
            from src.sa.article_review_transport import ModelResult

            for retained in answer_attempts(previous):
                if (retained["completion"] != request["completion"]
                        or retained["request_sha256"] != measured["request_sha256"]
                        or retained["status"] != "failed"):
                    raise ValueError("trial_completion_history_invalid")
                response = ModelResult.model_validate_json(_json(retained["result"]))
                error = None
                if response.status == "completed":
                    try:
                        validate(deepcopy(inputs), deepcopy(dependencies), response)
                    except (DossierError, ComparisonError) as exc:
                        error = exc
                feedback = completion_feedback(response, error)
                if feedback is None or feedback != CompletionFeedback.model_validate_json(
                        _json(retained["completion_feedback"])):
                    raise ValueError("trial_completion_history_invalid")
                request = repair_request(original, previous_request=request,
                    previous_request_sha256=retained["request_sha256"], response=response, feedback=feedback)
                measured = review_payload_preflight(route, request=request)
            ceiling.update(request_sha256=measured["request_sha256"], max_context_bytes=measured["context_bytes"],
                           max_images=measured["images"], max_image_bytes=measured["image_bytes"])
        while True:
            evidence = await self._dispatch(row, stage, key, route, request, ceiling, measured,
                reservation, transport, validate, inputs, dependencies)
            if row.completion is None:
                return evidence
            from src.sa.article_review_completion import CompletionFeedback, repair_request
            from src.sa.article_review_transport import ModelResult

            last = self._grant()["attempts"][key]
            if evidence is not None:
                stop = "validated"
            elif not last.get("completion_feedback"):
                stop = "non_content"
            elif last["completion"]["round"] >= row.completion.max_repairs:
                stop = "exhausted"
            else:
                stop = None
            if stop:
                with self.ledger.edit() as state:
                    state["grants"][self.authorization_id]["attempts"][key]["completion_stop"] = stop
                return evidence
            with self.ledger.edit() as state:
                state["grants"][self.authorization_id]["attempts"][key]["completion_stop"] = "pending"
            self._check_running()
            if defer_repairs:
                return None
            request = repair_request(original, previous_request=request,
                previous_request_sha256=last["request_sha256"],
                response=ModelResult.model_validate_json(_json(last["result"])),
                feedback=CompletionFeedback.model_validate_json(_json(last["completion_feedback"])))
            route = self._resolve_pair(row)
            measured = review_payload_preflight(route, request=request)
            ceiling = {**ceiling, "pair_sha256": measured["pair_sha256"],
                "request_sha256": measured["request_sha256"], "max_context_bytes": measured["context_bytes"],
                "max_images": measured["images"], "max_image_bytes": measured["image_bytes"]}

    async def _dispatch(self, row, stage, key, route, request, ceiling, measured, reservation,
                        transport, validate, inputs, dependencies):
        with diagnostic_scope(requested_model=route.provenance.model,
                              request_sha256=measured["request_sha256"]) as capture:
            return await self._captured_dispatch(row, stage, key, route, request, ceiling, measured,
                reservation, transport, validate, inputs, dependencies, capture)

    async def _captured_dispatch(self, row, stage, key, route, request, ceiling, measured, reservation,
                                transport, validate, inputs, dependencies, capture):
        self._check_running()
        paused = False
        with self.ledger.edit() as state:
            grant = state["grants"][self.authorization_id]
            if grant["status"] == "closed":
                raise ValueError("trial_closed")
            if grant["status"] != "running":
                raise ValueError("trial_state_changed")
            previous = grant["attempts"].get(key)
            completion = request.get("completion")
            if previous is not None:
                from .rounds import answer_attempts

                history = answer_attempts(previous)
                if (row.completion is None or completion is None or previous["status"] != "failed"
                        or completion["round"] != len(history)
                        or completion["parent_request_sha256"] != previous["request_sha256"]
                        or completion["round"] > row.completion.max_repairs
                        or not previous.get("completion_feedback")):
                    raise ValueError("trial_attempt_consumed")
            _check_row_failures(grant, row.id)
            shortfall = _budget_shortfall(grant, row, reservation)
            if shortfall is not None:
                grant.update(status="paused", reason="budget", paused=shortfall)
                paused = True
            if not paused:
                from .rounds import physical_attempts

                ordinal = 1 + max((a["ordinal"] for logical in grant["attempts"].values()
                                   for a in physical_attempts(logical)), default=0)
                history = ([*previous.get("rounds", []), {k: v for k, v in previous.items() if k != "rounds"}]
                           if previous is not None else [])
                grant["attempts"][key] = dict(row_id=row.id, stage=stage.stage,
                    ordinal=ordinal,
                    status="running", request_sha256=measured["request_sha256"],
                    reservation=reservation.model_dump(), input_tokens=None, output_tokens=None,
                    cost_usd=None, image_tokens=None, initial_images=measured["images"],
                    initial_image_bytes=measured["image_bytes"], seconds=None,
                    evidence=None, result=None, reason=None)
                if completion is not None:
                    grant["attempts"][key].update(rounds=history, completion=deepcopy(completion))
        if paused:
            raise ValueError("trial_budget_paused")
        admission = _Admission(self, row, route, key, measured["request_sha256"], request)
        route._dispatch_admission = admission
        tokens = self._stores.for_attempt(admission, allowed_credential_id=self.official_refresh_credential_id)
        if route.binding.token_store is not None:
            route._binding = replace(route.binding, token_store=tokens)
        from src.sa.article_review_failures import classify_failure, failure_dict, failure_for_code
        started, result, evidence, status, reason = time.monotonic(), None, None, "failed", None
        failure = feedback = None
        try:
            result = await run_review_transport(route=route, request=request, ceiling=ceiling, transport=transport)
            if result.status == "completed":
                try:
                    evidence = validate(deepcopy(inputs), deepcopy(dependencies), result)
                    if type(evidence) is not StageEvidence:
                        raise ValueError("trial_validation_required")
                    status = "validated"
                except ValueError as exc:
                    known_result_error = isinstance(exc, (DossierError, ComparisonError)) and str(exc) in {
                        "dossier_result_invalid", "comparison_result_invalid"}
                    if not known_result_error and type(exc) is not SyntheticOutcomeError:
                        raise
                    capture.observe_error(exc)
                    evidence, reason = None, "trial_result_invalid"
                    failure = failure_dict(failure_for_code(reason))
                    if row.completion is not None:
                        from src.sa.article_review_completion import completion_feedback

                        feedback = completion_feedback(result, exc)
            elif result.status == "invalid":
                from src.sa.article_review_completion import completion_feedback

                reason = "trial_result_invalid"
                failure = failure_dict(result.failure)
                feedback = completion_feedback(result) if row.completion is not None else None
            else:
                reason = "trial_result_" + result.status
        except ReviewUnavailable as exc:
            reason = "trial_transport_failed"
            failure = failure_dict(classify_failure(exc))
        except BaseException as exc:
            capture.observe_error(exc)
            status, reason = "interrupted", "trial_interrupted"
            self.close("interrupted")
            raise
        finally:
            tokens.revoke()
            admission.active = False
            if (route.provenance.adapter == "chatgpt" and not tokens.refresh_completed
                    and (result is None or result.status not in {"completed", "invalid"})):
                self.close("official_refresh_failed")
            exceeded = False
            if result is not None and result.stream_notes and failure:
                failure = failure_dict({**failure, "stream_notes": result.stream_notes})
            capture.finish()
            summary = capture.summary().model_dump(mode="json")
            if failure is not None:
                failure = failure_dict({**failure, "diagnostics": summary})
            artifact, storage_failed = None, False
            try:
                artifact_key = key + "/round-" + str(completion["round"]) if completion is not None else key
                artifact = diagnostics.persist_diagnostics(self.ledger, self.authorization_id, artifact_key, capture)
            except Exception:
                storage_failed = True
                status, reason, evidence = "interrupted", "trial_diagnostic_write_failed", None
                self.close("diagnostic_write_failed")
            usage = result.usage.model_dump() if result else summary["usage"]
            with self.ledger.edit() as state:
                grant = state["grants"][self.authorization_id]
                attempt = grant["attempts"][key]
                from .rounds import physical_attempts

                attempt["completion_ordinal"] = 1 + max((item.get("completion_ordinal", 0)
                    for logical in grant["attempts"].values() for item in physical_attempts(logical)), default=0)
                attempt.update(status=status, reason=reason, seconds=time.monotonic() - started,
                    failure=failure, diagnostics=summary, diagnostic_artifact=artifact,
                    evidence=evidence.model_dump(mode="json") if evidence else None,
                    result=result.model_dump(mode="json") if result else None,
                    gap_accounting=_gap_accounting(request, result, evidence, status))
                attempt.update(usage)
                if row.completion is not None:
                    attempt["completion_feedback"] = feedback.model_dump(mode="json") if feedback else None
                uncapped_claude = (route.provenance.adapter == "claude"
                                  and row.receipt.limits.max_budget_usd is None)
                if uncapped_claude:
                    # Settle actuals and outstanding estimates under the same
                    # ledger lock; a planning estimate is not a per-stage cap.
                    exceeded = _budget_shortfall(grant, row) is not None
                else:
                    exceeded = any(usage[d] is not None and usage[d] > getattr(reservation, d)
                                   for d in ("input_tokens", "output_tokens"))
                if exceeded:
                    attempt.update(status="interrupted", evidence=None, reason="trial_reservation_exceeded")
                    if uncapped_claude:
                        grant.update(status="closed", reason="reservation_exceeded")
            if exceeded:
                self.close("reservation_exceeded")
            if storage_failed:
                raise ValueError("trial_diagnostic_write_failed") from None
        if exceeded:
            raise ValueError("trial_reservation_exceeded")
        return evidence


def top_up(ledger, authorization_id, *, row_id, request_id, approval_reference,
           input_tokens, output_tokens, approval):
    session = ledger.acquire_session()
    try:
        return _top_up(ledger, authorization_id, row_id=row_id, request_id=request_id,
            approval_reference=approval_reference, input_tokens=input_tokens,
            output_tokens=output_tokens, approval=approval)
    finally:
        ledger.release_session(session)


def _top_up(ledger, authorization_id, *, row_id, request_id, approval_reference,
            input_tokens, output_tokens, approval):
    addition = dict(row_id=row_id, request_id=request_id, approval_reference=approval_reference,
                    input_tokens=input_tokens, output_tokens=output_tokens)
    if (type(input_tokens) is not int or type(output_tokens) is not int or
            min(input_tokens, output_tokens) < 0 or input_tokens + output_tokens == 0):
        raise ValueError("trial_budget_addition_invalid")
    with ledger.edit() as state:
        grant = state["grants"][authorization_id]
        if grant["status"] != "paused":
            raise ValueError("trial_not_paused")
        auth = restore_authorization(grant["authorization"])
        _approval(approval, digest=value_digest([grant["sha256"], addition]),
                  reference=approval_reference, phase=auth.phase)
        if row_id not in {row.id for row in auth.rows} or any(a["request_id"] == request_id for a in grant["additions"]):
            raise ValueError("trial_budget_addition_invalid")
        grant["additions"].append(addition)
        grant.update(status="issued", reason=None)


def private_capability_receipt(ledger, authorization_id, row_id):
    """Return private evidence only; never write to a product admission source."""
    grant = ledger.read()["grants"][authorization_id]
    auth = restore_authorization(grant["authorization"])
    if auth.phase != "synthetic" or grant["status"] != "closed":
        raise ValueError("trial_evidence_not_ready")
    row = next((r for r in auth.rows if r.id == row_id), None)
    if row is None:
        raise ValueError("trial_evidence_not_ready")
    attempts = [grant["attempts"].get(row_id + "/" + stage) for stage in ("A", "B")]
    if any(a is None or a["status"] != "validated" for a in attempts) or not attempts[0]["evidence"]["pixel_probe_sha256"]:
        raise ValueError("trial_evidence_not_ready")
    probe = row.stages[0].probe
    if probe is not None:
        evidence = attempts[0]["evidence"]
        if (evidence["pixel_probe_sha256"] != probe.pixel_sha256
                or not (attempts[0].get("initial_images") or 0) > 0
                or not (attempts[0].get("initial_image_bytes") or 0) > 0
                or not (attempts[0].get("input_tokens") or 0) > 0):
            raise ValueError("trial_evidence_not_ready")
    from .rounds import answer_attempts, physical_attempts
    if any(a.get("kind") == "historical_seed" for attempt in attempts for a in answer_attempts(attempt)):
        raise ValueError("trial_evidence_not_ready")
    physical = [a for attempt in attempts for a in physical_attempts(attempt)]
    usage = {dimension: (None if any(a[dimension] is None for a in physical) else
                        sum(a[dimension] for a in physical)) for dimension in (
                            "input_tokens", "output_tokens", "image_tokens", "cost_usd")}
    value = row.receipt.model_dump(mode="json")
    value.update(status="live_passed", receipt_id=value_digest([grant["sha256"], row_id]),
        pixel_probe_sha256=attempts[0]["evidence"]["pixel_probe_sha256"], observed_usage=usage,
        schema_probes=[dict(stage=a["stage"], schema_sha256=_digest(_stage(a["stage"])[1]),
                           probe_sha256=a["request_sha256"]) for a in attempts])
    return CapabilityReceipt.model_validate_json(json.dumps(value))


def _gap_accounting(request, result, evidence, status):
    if request["stage"] != "comparison":
        return None
    try:
        payload = json.loads(request["content"][0]["text"])
        gaps = payload.get("dossier_gaps", [])
    except (ValueError, KeyError, IndexError, AttributeError, TypeError):
        return None  # Non-comparison fixture payloads carry no gap accounting.
    received = None
    if result is not None:
        try:
            raw = result.raw_value
            if type(raw.get("gap_assessments")) is list:
                received = len(raw["gap_assessments"])
        except (ValueError, TypeError, AttributeError):
            pass
    return dict(status="validated" if status == "validated" and evidence else
                "invalid" if result and result.status == "completed" else "not_evaluated",
                indexed_gaps=len(gaps), assessable_gaps=sum(g["assessment_required"] for g in gaps),
                assessments_received=received)


def _matrix_pairs(*, probe=False):
    from . import contracts

    scope = PROBE_MATRIX if probe else MATRIX
    ordered = tuple(pair for _, pair in getattr(contracts, "MATRIX_ROWS", ()) if pair in scope)
    # The isolated integration snapshot predates the parent's stable row table.
    return (*ordered, *sorted(scope - set(ordered)))


def matrix_report(authorization, attempts):
    """Report formal stages separately from pixels; retain every matrix row."""
    from src.sa.article_review_failures import failure_dict, safe_failure

    def outcome(attempt):
        from .rounds import round_summary
        source = (attempt.get("result") or attempt.get("failure") or {}) if attempt else {}
        notes = safe_failure(dict(kind="transport", stream_notes=source.get("stream_notes")))
        delivery = safe_delivery(source.get("delivery"))
        return dict(status=attempt["status"] if attempt else "not_run",
                    failure=failure_dict(attempt.get("failure")) if attempt else None,
                    **(dict(stream_notes=notes.model_dump(mode="json", exclude_none=True)["stream_notes"])
                       if notes and notes.stream_notes else {}),
                    **(dict(delivery=delivery) if delivery else {}),
                    **diagnostics.diagnostic_fields(attempt),
                    **round_summary(attempt),
                    reason_code=attempt.get("reason") if attempt else None)

    def pixels(attempt):
        if not attempt:
            return dict(status="not_run", reason_code=None)
        evidence = attempt.get("evidence") or {}
        if attempt["status"] == "validated" and evidence.get("pixel_assessment"):
            return deepcopy(evidence["pixel_assessment"])
        return dict(status="not_evaluated", reason_code=attempt.get("reason"))

    rows = {(r.receipt.pairing.model, r.receipt.pairing.effort, r.receipt.pairing.adapter): r
            for r in authorization.rows}
    report = []
    is_probe = authorization.phase == "probe"
    staged = authorization.phase in {"synthetic", "probe"}
    for model, effort, adapter in _matrix_pairs(probe=is_probe):
        row = rows.get((model, effort, adapter))
        stages = {s.id: attempts.get(row.id + "/" + s.id) for s in row.stages} if row else {}
        attempted = [a for a in stages.values() if a is not None]
        from .rounds import physical_attempts

        refreshes = [a["token_refresh"] for logical in attempted for a in physical_attempts(logical)
                     if a.get("token_refresh")]
        saved_at = [event["saved_at"] for event in refreshes if event["status"] == "saved"]
        status = ("not_run" if not attempted else "validated" if len(attempted) == len(stages)
                  and all(a["status"] == "validated" for a in attempted) else "incomplete")
        a_value = ((stages.get("A") or {}).get("evidence") or {}).get("value") or {}
        b_value = ((stages.get("B") or {}).get("evidence") or {}).get("value") or {}
        report.append(dict(model=model, effort=effort, adapter=adapter, approved=row is not None,
            row_id=row.id if row else None, status=status,
            token_refreshed=bool(saved_at), token_refreshed_at=max(saved_at, default=None),
            token_refresh_attempted_at=max((event["attempted_at"] for event in refreshes), default=None),
            token_refresh_uncertain=any(event["status"] != "saved" for event in refreshes),
            stages={sid: a["status"] if a else "not_run" for sid, a in stages.items()},
            stage_details={sid: outcome(a) for sid, a in stages.items()},
            a_validation=outcome(stages.get("A")) if staged else None,
            pixel_assessment=pixels(stages.get("A")) if staged else None,
            pixel_gate="record_only" if staged else None,
            b_result=outcome(stages.get("B")) if staged else None,
            a_evidence_mode=a_value.get("evidence_mode"),
            model_gap_count=(sum(g.startswith("model:") for g in a_value["coverage"]["gaps"])
                             if a_value.get("coverage") else None),
            b_gap_accounting=deepcopy((stages.get("B") or {}).get("gap_accounting")),
            gap_assessments=deepcopy(b_value.get("gap_assessments", [])),
            **(dict(input_modes={s.id: s.input_mode for s in row.stages} if row else {},
                    live_capability_eligible=False) if is_probe else {})))
    return report
