"""Prepared real-phase stages through the existing private trial controller.

No source discovery, acquisition, grant issuance, product writes or capability
promotion. Generation uses the caller's bound route and its normal checks.
"""

from copy import deepcopy
from contextlib import nullcontext
import asyncio
import inspect
import json
import math

from src.sa.article_review_batches import comparison_units
from src.sa.article_review_budget import TokenReservation
from src.sa.article_review_evidence import ArticleInput, FrozenReviewInput
from src.sa.article_review_failures import RateLimitObservation, failure_dict, safe_failure
from src.sa.article_review_fingerprints import _project
from src.sa.article_review_images import ImagePreparation
from src.sa.article_review_route import ReviewUsage, review_generation
from src.sa.article_review_transport import safe_delivery

from . import stages
from .diagnostics import diagnostic_fields
from .failure_policy import row_stop
from .contracts import MATRIX, StagePlan, TrialAuthorization, callable_digest, value_digest
from .controller import TrialRunner
from .parallel import IsolatedRowAuthorization
from .real_inputs import PreparedRealInput, RealCase, inventory


_A_FIELDS = frozenset({"stage", "article", "images", "assets_root", "profile_id", "generation"})
_B_FIELDS = frozenset({"stage", "case_id", "packet", "unit_id", "assets_root", "profile_id", "generation"})
_SKIP_REASONS = frozenset({"trial_dependency_unavailable", "trial_row_failure_limit", "trial_row_safety_stop",
                         "trial_budget_paused", "trial_authorization_expired", "trial_interrupted"})
_ATTEMPT_REASONS = frozenset({"trial_result_invalid", "trial_result_refused", "trial_result_failed",
    "trial_result_incomplete", "trial_transport_failed", "trial_interrupted", "trial_reservation_exceeded",
    "trial_diagnostic_write_failed"})
_USAGE_FIELDS = ("input_tokens", "output_tokens", "image_tokens", "cost_usd")
_TOKEN_FIELDS = ("input_tokens", "output_tokens")


class StageDeferred(Exception):
    """Harmless scheduling decline before stage_scope yields to native execution."""


def _model(model, value):
    return model.model_validate_json(json.dumps(value, allow_nan=False))


def prepare_source_inputs(*, prepared: PreparedRealInput) -> dict[str, dict]:
    """Assemble complete native source inputs without credential-bound generation."""
    if type(prepared) is not PreparedRealInput:
        raise ValueError("trial_real_prepared_input_required")
    prepared = PreparedRealInput.model_validate_json(prepared.model_dump_json())
    counted = inventory(prepared.cases)
    if counted["articles"] + counted["units"] > 200:
        raise ValueError("trial_stage_plan_invalid")
    articles = {article.article_id: article for case in prepared.cases for article in case.packet.articles}
    images = {image.article_id: image for image in prepared.images}
    common = dict(assets_root=prepared.assets_root, profile_id=prepared.profile_id)
    inputs = {}
    for index, article_id in enumerate(sorted(articles), 1):
        inputs[f"A{index:04}"] = dict(**common, stage="dossier",
            article=articles[article_id].model_dump(mode="json"),
            images=images[article_id].model_dump(mode="json"))
    index = 0
    for case in sorted(prepared.cases, key=lambda case: case.id):
        for unit_id in comparison_units(case.packet):
            index += 1
            inputs[f"B{index:04}"] = dict(**common, stage="comparison", case_id=case.id,
                packet=case.packet.model_dump(mode="json"), unit_id=unit_id)
    return inputs


def prepare_inputs(route, *, prepared, max_output_tokens):
    """Bind deterministic stages to an already prepared input and explicit route."""
    inputs = prepare_source_inputs(prepared=prepared)
    generations = {stage: review_generation(route, stage=stage, max_output_tokens=max_output_tokens,
        max_budget_usd=route.receipt.limits.max_budget_usd) for stage in ("dossier", "comparison")}
    for value in inputs.values():
        value["generation"] = deepcopy(generations[value["stage"]])
    return inputs


def _plan_entries(inputs, *, source_only=False):
    if type(inputs) is not dict or not 1 <= len(inputs) <= 200:
        raise ValueError("trial_real_plan_invalid")
    if any(type(key) is not str or type(value) is not dict for key, value in inputs.items()):
        raise ValueError("trial_real_plan_invalid")
    a_ids = sorted(key for key, value in inputs.items() if value.get("stage") == "dossier")
    b_ids = sorted(key for key, value in inputs.items() if value.get("stage") == "comparison")
    if (not a_ids or not b_ids or len(a_ids) + len(b_ids) != len(inputs)
            or a_ids != [f"A{i:04}" for i in range(1, len(a_ids) + 1)]
            or b_ids != [f"B{i:04}" for i in range(1, len(b_ids) + 1)]):
        raise ValueError("trial_real_plan_invalid")
    common = {name: inputs[a_ids[0]][name] for name in ("assets_root", "profile_id")}
    articles, images, a_by_article, cases = {}, [], {}, {}
    for sid in a_ids + b_ids:
        value = inputs[sid]
        fields = _A_FIELDS if sid in a_ids else _B_FIELDS
        if source_only:
            fields = fields - {"generation"}
        if (set(value) != fields
                or any(value[name] != expected for name, expected in common.items())):
            raise ValueError("trial_real_plan_invalid")
        if sid in a_ids:
            article = _model(ArticleInput, value["article"])
            if article.article_id in articles:
                raise ValueError("trial_real_plan_invalid")
            articles[article.article_id], a_by_article[article.article_id] = article, sid
            images.append(_model(ImagePreparation, value["images"]))
        else:
            case = RealCase(id=value["case_id"], packet=_model(FrozenReviewInput, value["packet"]))
            previous = cases.get(case.id)
            if previous is not None and previous != case:
                raise ValueError("trial_real_plan_invalid")
            cases[case.id] = case
    checked = PreparedRealInput(cases=tuple(cases[key] for key in sorted(cases)),
        images=tuple(images), **common)
    expected_articles = {article.article_id: article for case in checked.cases for article in case.packet.articles}
    if articles != expected_articles or [a_by_article[aid] for aid in sorted(articles)] != a_ids:
        raise ValueError("trial_real_plan_invalid")
    units = [(case, unit_id) for case in checked.cases for unit_id in comparison_units(case.packet)]
    if len(units) != len(b_ids):
        raise ValueError("trial_real_plan_invalid")
    entries = [(sid, "dossier", ()) for sid in a_ids]
    for sid, (case, unit_id) in zip(b_ids, units):
        value = inputs[sid]
        if (value["case_id"], value["unit_id"]) != (case.id, unit_id):
            raise ValueError("trial_real_plan_invalid")
        _, selected = _project(case.packet, unit_id)
        entries.append((sid, "comparison", tuple(a_by_article[article.article_id] for article in selected)))
    return entries


def stage_source_plans(inputs: dict, *, max_output_tokens: int) -> tuple[StagePlan, ...]:
    """Return native plans with source-only input hashes, not bound dispatch pins."""
    try:
        entries = _plan_entries(inputs, source_only=True)
        builder, validator = callable_digest(stages.build_request), callable_digest(stages.validate_result)
        return tuple(StagePlan(id=sid, stage=stage, dependencies=dependencies,
            input_sha256=value_digest(inputs[sid]), builder_sha256=builder, validator_sha256=validator,
            max_output_tokens=max_output_tokens) for sid, stage, dependencies in entries)
    except (ValueError, TypeError, KeyError, AttributeError):
        raise ValueError("trial_real_plan_invalid") from None


def stage_plans(inputs):
    """Pin the unchanged production stage glue and exact projected dependencies."""
    try:
        entries = _plan_entries(inputs)
        builder, validator = callable_digest(stages.build_request), callable_digest(stages.validate_result)
        return tuple(StagePlan(id=sid, stage=stage, dependencies=dependencies,
            input_sha256=value_digest(inputs[sid]), builder_sha256=builder, validator_sha256=validator,
            max_output_tokens=inputs[sid]["generation"]["parameters"]["max_output_tokens"])
            for sid, stage, dependencies in entries)
    except (ValueError, TypeError, KeyError, AttributeError):
        raise ValueError("trial_real_plan_invalid") from None


def select_stage_plans(inputs, *, stage_ids) -> tuple[StagePlan, ...]:
    """Validate the full native input map, then select without expanding closure."""
    plans = stage_plans(inputs)
    if (type(stage_ids) not in (list, tuple) or not stage_ids
            or any(type(sid) is not str for sid in stage_ids)
            or len(set(stage_ids)) != len(stage_ids)):
        raise ValueError("trial_real_selection_invalid")
    ids = set(stage_ids)
    selected = tuple(plan for plan in plans if plan.id in ids)
    if (tuple(plan.id for plan in selected) != tuple(stage_ids)
            or any(not set(plan.dependencies) <= ids for plan in selected)):
        raise ValueError("trial_real_selection_invalid")
    return selected


def _bound_inputs(authorization, inputs_by_row, *, selected_stage_ids_by_row=None):
    if type(authorization) not in (TrialAuthorization, IsolatedRowAuthorization) or authorization.phase != "real":
        raise ValueError("trial_real_phase_required")
    if type(inputs_by_row) is not dict or set(inputs_by_row) != {row.id for row in authorization.rows}:
        raise ValueError("trial_real_rows_changed")
    if selected_stage_ids_by_row is not None and (type(selected_stage_ids_by_row) is not dict
            or set(selected_stage_ids_by_row) != {row.id for row in authorization.rows}):
        raise ValueError("trial_real_selection_invalid")
    inputs = deepcopy(inputs_by_row)
    for row in authorization.rows:
        selected = inputs[row.id]
        if (type(selected) is not dict or not {stage.id for stage in row.stages} <= set(selected)
                or (selected_stage_ids_by_row is None and set(selected) != {stage.id for stage in row.stages})):
            raise ValueError("trial_real_plan_invalid")
        for stage in row.stages:
            if (type(selected[stage.id]) is not dict or selected[stage.id].get("stage") != stage.stage
                    or value_digest(selected[stage.id]) != stage.input_sha256):
                raise ValueError("trial_input_changed")
        plans = (stage_plans(selected) if selected_stage_ids_by_row is None else
            select_stage_plans(selected, stage_ids=selected_stage_ids_by_row[row.id]))
        if plans != tuple(stage.model_copy(update={"seed_sha256": None}) for stage in row.stages):
            raise ValueError("trial_real_plan_invalid")
    return inputs


def _row_stopped(attempts, row_id):
    return row_stop(attempts, row_id)


async def run_real(runner, inputs_by_row, *, run_notes, before_stage=None, transport_for=None,
                   stage_scope=None, historical_seeds=None, selected_stage_ids_by_row=None,
                   defer_repairs: bool = False):
    """Follow frozen concurrency; never recover dispatch, guard or assembly errors."""
    if type(defer_repairs) is not bool:
        raise ValueError("trial_completion_scheduling_invalid")
    if type(run_notes) is not dict or run_notes:
        raise ValueError("trial_real_run_notes_invalid")
    if type(runner) is not TrialRunner:
        raise ValueError("trial_real_runner_required")
    inputs = _bound_inputs(runner.authorization, inputs_by_row,
        selected_stage_ids_by_row=selected_stage_ids_by_row)
    runner._check_running()
    from .seeds import HistoricalSeed, checked_payload
    from .rounds import answer_attempts

    historical_seeds = {} if historical_seeds is None else historical_seeds
    pinned = {row.id + "/" + stage.id: stage for row in runner.authorization.rows for stage in row.stages
              if stage.seed_sha256 is not None}
    if type(historical_seeds) is not dict or not set(historical_seeds) <= set(pinned):
        raise ValueError("trial_seed_pin_required")
    for key, seed in historical_seeds.items():
        checked_payload(seed, pinned[key].seed_sha256)
    prior = runner._grant()["attempts"]
    if prior and not pinned:
        raise ValueError("trial_attempt_consumed")
    for key, stage in pinned.items():
        if key in prior:
            first = answer_attempts(prior[key])[0]
            if first.get("kind") != "historical_seed":
                raise ValueError("trial_seed_history_invalid")
            retained = HistoricalSeed.model_validate_json(json.dumps(first["seed"]))
            checked_payload(retained, stage.seed_sha256)
    if any(key not in historical_seeds and key not in prior for key in pinned):
        raise ValueError("trial_seed_pin_required")
    notes = run_notes
    for row in runner.authorization.rows:
        if row.max_concurrency > 1 or defer_repairs:
            await _run_parallel_row(runner, row, inputs[row.id], notes,
                before_stage=before_stage, transport_for=transport_for, stage_scope=stage_scope,
                historical_seeds=historical_seeds, defer_repairs=defer_repairs)
            continue
        for index, stage in enumerate(row.stages):
            runner._check_running()
            current = runner._grant()["attempts"]
            from .controller import _pending_completion

            earlier = current.get(row.id + "/" + stage.id)
            if earlier is not None and not _pending_completion(earlier, row):
                continue
            # Match the controller's ordinal-based rule before hooks or a new
            # reservation. This is a row stop, never exception recovery.
            stopped = _row_stopped(current, row.id)
            if stopped:
                for remaining in row.stages[index:]:
                    notes[row.id + "/" + remaining.id] = dict(status="not_run",
                        reason_code=stopped["reason_code"])
                break
            missing = [dependency for dependency in stage.dependencies
                if (current.get(row.id + "/" + dependency) or {}).get("status") != "validated"]
            if missing:
                notes[row.id + "/" + stage.id] = dict(status="not_run",
                    reason_code="trial_dependency_unavailable")
                continue
            await _dispatch_stage(runner, row, stage, inputs[row.id][stage.id],
                before_stage=before_stage, transport_for=transport_for, stage_scope=stage_scope,
                seed=historical_seeds.get(row.id + "/" + stage.id))
    return notes


def _deferral_state(runner, key):
    grant = runner._grant()
    attempts = grant.pop("attempts")
    return value_digest([grant, {key: attempts[key]} if key in attempts else {}])


async def _dispatch_stage(runner, row, stage, inputs, *, before_stage, transport_for, stage_scope,
                          seed=None, defer_repairs=False):
    key = row.id + "/" + stage.id
    before = _deferral_state(runner, key) if defer_repairs else None
    entered = False
    try:
        scope = stage_scope(row.id, stage.id) if stage_scope is not None else nullcontext()
        async with scope:
            entered = True
            runner.preflight_budget(row.id, stage.id)
            if before_stage is not None:
                value = before_stage(row.id, stage.id)
                if inspect.isawaitable(value):
                    await value
            runner._check_running()
            transport = transport_for(row.id, stage.id) if transport_for is not None else None
            if inspect.isawaitable(transport):
                transport = await transport
            return await runner.run_stage(row.id, stage.id, inputs=inputs,
                build=stages.build_request, validate=stages.validate_result, transport=transport, seed=seed,
                defer_repairs=defer_repairs)
    except StageDeferred as error:
        if type(error) is not StageDeferred or not defer_repairs:
            raise
        if entered or before != _deferral_state(runner, key):
            raise ValueError("trial_stage_deferral_invalid") from None
        raise


async def _run_parallel_row(runner, row, inputs, notes, *, before_stage, transport_for, stage_scope,
                            historical_seeds=None, defer_repairs=False):
    from .controller import _pending_completion

    historical_seeds = historical_seeds or {}
    prior = runner._grant()["attempts"]
    pending = [s for s in row.stages if row.id + "/" + s.id not in prior
               or _pending_completion(prior[row.id + "/" + s.id], row)]
    tasks = {}
    deferred = set()

    def skip_remaining(reason):
        existing = runner._grant()["attempts"] if defer_repairs else {}
        for stage in pending:
            key = row.id + "/" + stage.id
            if key not in existing:
                notes[key] = dict(status="not_run", reason_code=reason)
        pending.clear()

    paused = False
    try:
        while pending or tasks:
            runner._check_running(allow_paused=paused)
            current = runner._grant()["attempts"]
            stopped = row_stop(current, row.id)
            if stopped:
                skip_remaining(stopped["reason_code"])
                if stopped["reason_code"] == "trial_row_safety_stop":
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                    tasks.clear()
                    return
            for stage in tuple(pending):
                if any((current.get(row.id + "/" + dependency) or {}).get("status")
                       in {"failed", "interrupted"} and not _pending_completion(
                           current.get(row.id + "/" + dependency), row) for dependency in stage.dependencies):
                    notes[row.id + "/" + stage.id] = dict(status="not_run",
                        reason_code="trial_dependency_unavailable")
                    pending.remove(stage)
            while pending and not paused and len(tasks) < row.max_concurrency:
                comparison_running = any(stage.stage == "comparison" for stage in tasks.values())
                ready = [stage for stage in pending if all(
                    (current.get(row.id + "/" + dependency) or {}).get("status") == "validated"
                    for dependency in stage.dependencies) and not (
                    stage.stage == "comparison" and comparison_running) and stage.id not in deferred
                    and not (defer_repairs and tasks and row.id + "/" + stage.id in current)]
                if not ready:
                    break
                stage = min(ready, key=lambda item: (
                    defer_repairs and row.id + "/" + item.id in current,
                    item.stage != "comparison", item.id))
                pending.remove(stage)
                tasks[asyncio.create_task(_dispatch_stage(runner, row, stage, inputs[stage.id],
                    before_stage=before_stage, transport_for=transport_for, stage_scope=stage_scope,
                    seed=historical_seeds.get(row.id + "/" + stage.id),
                    defer_repairs=defer_repairs))] = stage
            if not tasks:
                if pending and deferred:
                    # No lease/task is held while external readiness can change.
                    await asyncio.sleep(1)
                    deferred.clear()
                    continue
                if pending:
                    raise ValueError("trial_dependency_unavailable")
                break
            # Poll the authorization deadline even if every provider is silent.
            done, _ = await asyncio.wait(tasks, timeout=1, return_when=asyncio.FIRST_COMPLETED)
            errors = []
            progressed = False
            declined = set()
            for task in done:
                stage = tasks.pop(task)
                try:
                    task.result()
                    progressed = True
                    if defer_repairs and _pending_completion(
                            runner._grant()["attempts"].get(row.id + "/" + stage.id), row):
                        pending.append(stage)
                except BaseException as error:
                    if defer_repairs and type(error) is StageDeferred:
                        pending.append(stage)
                        declined.add(stage.id)
                    elif type(error) is ValueError and str(error) == "trial_budget_paused":
                        paused = True
                        if row.id + "/" + stage.id not in runner._grant()["attempts"]:
                            notes[row.id + "/" + stage.id] = dict(status="not_run",
                                reason_code="trial_budget_paused")
                    else:
                        errors.append(error)
            if progressed:
                deferred.clear()
            deferred.update(declined)
            if errors:
                raise errors[0]
            if paused:
                skip_remaining("trial_budget_paused")
        if paused:
            raise ValueError("trial_budget_paused")
    except BaseException as error:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        reason = str(error) if type(error) is ValueError and str(error) in {
            "trial_budget_paused", "trial_authorization_expired"} else "trial_interrupted"
        skip_remaining(reason)
        raise


def _usage(attempts):
    from .rounds import physical_attempts

    actual, reservations = [], []
    for attempt in (a for logical in attempts for a in physical_attempts(logical)):
        actual.append(ReviewUsage(**{name: attempt.get(name) for name in _USAGE_FIELDS}))
        reservations.append(TokenReservation.model_validate(attempt["reservation"]))
    return dict(actual={name: None if not actual or any(getattr(value, name) is None for value in actual)
        else sum(getattr(value, name) for value in actual) for name in _USAGE_FIELDS},
        charged={name: sum(getattr(value, name) if getattr(value, name) is not None else getattr(reserve, name)
            for value, reserve in zip(actual, reservations)) for name in _TOKEN_FIELDS})


def _gap_accounting(value):
    if value is None:
        return None
    if type(value) is not dict or value.get("status") not in {"validated", "invalid", "not_evaluated"}:
        raise ValueError("trial_real_report_invalid")
    result = {"status": value["status"]}
    for name in ("indexed_gaps", "assessable_gaps", "assessments_received"):
        count = value.get(name)
        if not (name == "assessments_received" and count is None) and (type(count) is not int or count < 0):
            raise ValueError("trial_real_report_invalid")
        result[name] = count
    return result


def _outcome(attempt, note):
    if attempt is None:
        if note is not None and (type(note) is not dict or set(note) != {"status", "reason_code"}
                or note["status"] != "not_run" or note["reason_code"] not in _SKIP_REASONS):
            raise ValueError("trial_real_report_invalid")
        return dict(status="not_run", reason_code=note["reason_code"] if note else None, failure=None)
    if note is not None or attempt.get("status") not in {"running", "validated", "failed", "interrupted"}:
        raise ValueError("trial_real_report_invalid")
    reason = attempt.get("reason")
    if reason is not None and reason not in _ATTEMPT_REASONS:
        raise ValueError("trial_real_report_invalid")
    source = attempt.get("result") or attempt.get("failure") or {}
    stream = safe_failure(dict(kind="transport", stream_notes=source.get("stream_notes")))
    delivery = safe_delivery(source.get("delivery"))
    return dict(status=attempt["status"], reason_code=reason, failure=failure_dict(attempt.get("failure")),
        **diagnostic_fields(attempt),
        **(dict(stream_notes=stream.model_dump(mode="json", exclude_none=True)["stream_notes"])
           if stream and stream.stream_notes else {}), **(dict(delivery=delivery) if delivery else {}))


def _refresh(attempts):
    from .rounds import physical_attempts

    events = [attempt["token_refresh"] for logical in attempts for attempt in physical_attempts(logical)
              if attempt.get("token_refresh")]
    for event in events:
        if event.get("status") not in {"save_started", "saved", "save_uncertain"}:
            raise ValueError("trial_real_report_invalid")
        if event.get("attempted_at") is None or (event["status"] == "saved") != (event.get("saved_at") is not None):
            raise ValueError("trial_real_report_invalid")
        for name in ("attempted_at", "saved_at"):
            value = event.get(name)
            if value is not None and (type(value) not in (int, float) or not math.isfinite(value) or value < 0):
                raise ValueError("trial_real_report_invalid")
    saved = [event["saved_at"] for event in events if event["status"] == "saved"]
    return dict(token_refreshed=bool(saved), token_refreshed_at=max(saved, default=None),
        token_refresh_attempted_at=max((event["attempted_at"] for event in events), default=None),
        token_refresh_uncertain=any(event["status"] != "saved" for event in events))


def _telemetry(attempt):
    from .rounds import physical_attempts

    durations = [value.get("seconds") for value in physical_attempts(attempt)] if attempt else []
    for seconds in durations:
        if seconds is not None and (type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds < 0):
            raise ValueError("trial_real_report_invalid")
    seconds = sum(durations) if durations and all(value is not None for value in durations) else None
    rate_limit = ((attempt or {}).get("result") or {}).get("rate_limit")
    if rate_limit is None:
        failure = safe_failure((attempt or {}).get("failure"))
        if failure and failure.rate_limit_status is not None:
            rate_limit = dict(status=failure.rate_limit_status, rate_limit_type=failure.rate_limit_type)
    if rate_limit is not None:
        rate_limit = RateLimitObservation.model_validate(rate_limit).model_dump(mode="json")
    return dict(seconds=seconds, rate_limit=rate_limit, **_refresh([attempt] if attempt else []))


def _stage_detail(stage, value, attempt, note):
    from .rounds import round_summary

    detail = _outcome(attempt, note)
    detail.update(stage=stage.stage, usage=_usage([attempt] if attempt else []), **_telemetry(attempt))
    detail.update(round_summary(attempt))
    evidence = ((attempt or {}).get("evidence") or {}).get("value") or {}
    if (attempt or {}).get("status") != "validated":
        evidence = {}
    if stage.stage == "dossier":
        coverage = evidence.get("coverage") or {}
        mode = evidence.get("evidence_mode")
        retained = coverage.get("retained_complete")
        if mode not in (None, "complete", "incomplete_evidence", "text_only_suggestion"):
            raise ValueError("trial_real_report_invalid")
        if retained is not None and type(retained) is not bool:
            raise ValueError("trial_real_report_invalid")
        detail.update(article_id=value["article"]["article_id"], evidence_mode=mode,
            retained_complete=retained, gap_count=len(coverage["gaps"]) if coverage else None,
            model_gap_count=sum(gap.startswith("model:") for gap in coverage["gaps"]) if coverage else None)
    else:
        packet = _model(FrozenReviewInput, value["packet"])
        _, articles = _project(packet, value["unit_id"])
        event_outcome = evidence.get("event_outcome")
        if event_outcome not in (None, "not_applicable", "resolved", "resolved_contextual", "exception"):
            raise ValueError("trial_real_report_invalid")
        detail.update(case_id=value["case_id"], unit_id=value["unit_id"],
            article_ids=[article.article_id for article in articles],
            gap_accounting=_gap_accounting((attempt or {}).get("gap_accounting")), event_outcome=event_outcome,
            abstention_count=len(evidence["abstentions"]) if evidence else None,
            missing_target_count=len(evidence["missing_targets"]) if evidence else None,
            gap_assessment_count=len(evidence["gap_assessments"]) if evidence else None)
    return detail


def real_report(authorization, attempts, inputs_by_row, run_notes, *, selected_stage_ids_by_row=None):
    """Content-free matrix metadata; full canonical evidence stays private."""
    inputs = _bound_inputs(authorization, inputs_by_row,
        selected_stage_ids_by_row=selected_stage_ids_by_row)
    try:
        if type(attempts) is not dict or type(run_notes) is not dict:
            raise ValueError
        expected = {row.id + "/" + stage.id for row in authorization.rows for stage in row.stages}
        if not set(attempts) <= expected or not set(run_notes) <= expected:
            raise ValueError
        rows = {(row.receipt.pairing.model, row.receipt.pairing.effort, row.receipt.pairing.adapter): row
                for row in authorization.rows}
        report = []
        from .controller import _matrix_pairs

        for model, effort, adapter in _matrix_pairs():
            row = rows.get((model, effort, adapter))
            details, attempted = {}, []
            for stage in row.stages if row else ():
                key = row.id + "/" + stage.id
                attempt = attempts.get(key)
                if attempt is not None:
                    if attempt["row_id"] != row.id or attempt["stage"] != stage.stage:
                        raise ValueError
                    attempted.append(attempt)
                details[stage.id] = _stage_detail(stage, inputs[row.id][stage.id], attempt, run_notes.get(key))
            status = "not_run" if not attempted else "validated" if (
                len(attempted) == len(details) and all(attempt["status"] == "validated" for attempt in attempted)) else "incomplete"
            report.append(dict(model=model, effort=effort, adapter=adapter, approved=row is not None,
                row_id=row.id if row else None, status=status, live_capability_eligible=False,
                row_stop=row_stop(attempts, row.id) if row else None,
                stages={sid: detail["status"] for sid, detail in details.items()}, stage_details=details,
                usage=_usage(attempted), **_refresh(attempted)))
        return report
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ValueError("trial_real_report_invalid") from None
