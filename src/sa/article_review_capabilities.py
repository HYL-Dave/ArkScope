"""Private product capability commands and narrowly scoped probe admission.

Supply a dedicated ReviewAssets owner, never the ordinary ReviewStore's assets.
No startup work, credential selection, automatic recovery dispatch, relationship
writer, or serialized dispatch authority lives here. Files remain immutable;
directory locks and durable command claims coordinate independent processes.
"""

import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from functools import lru_cache
import json
import os
import re
from uuid import uuid4

from packaging.version import Version

from src.llm_payload_limits import MAX_MODEL_PAYLOAD_BYTES
from src.sa.article_review_assets import ReviewAssetError, _json_bytes
from src.sa.article_review_attempt_runner import empty_counts, run_attempts
from src.sa.article_review_decode import RasterDecoder
from src.sa.article_review_images import MAX_PIXELS
from src.sa.article_review_io import durable
from src.sa.article_review_budget import effective_output_cap
from src.sa.article_review_completion import CompletionPolicy, completion_feedback, repair_request
from src.sa.article_review_failures import classify_failure, failure_dict
from src.sa.article_review_probe import (
    SyntheticProbe, bitmap, build_probe_request, prepare_probe, validate_probe_result,
)
from src.sa.article_review_route import (
    ADAPTER_VERSIONS, AUTH_VERSION, CHANNELS, TASK,
    CapabilityReceipt, DispatchAdmission, ReviewPairing, ReviewUnavailable, require_review_sdk, resolve_review_route,
    _check_route, _digest, _json, _receipt_matches, _stage, review_payload_preflight,
)
from src.sa.article_review_transport import _selected_secrets, run_review_transport
from src.sa.article_review_transport_archive import ArchiveError
from src.sa.article_review_transport_journal import AttemptJournal


_DIRECTORY = ("capabilities-v1",)
_RECORD_BYTES = 65536
_STAGES = ("dossier", "comparison")


def _failure_summary(value):
    failure = failure_dict(value)
    if failure is None:
        return None
    # Public probe status carries only fixed codes, status and cleanup evidence.
    return {key: failure[key] for key in ("kind", "detail", "http_status", "cleanup_failed", "cleanup_confirmed")
            if key in failure}


def _key(value):
    if type(value) is not str or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", value):
        raise ReviewUnavailable("review_probe_command_invalid")
    return value


def _preview_id(value):
    if type(value) is not str or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ReviewUnavailable("review_probe_not_found")
    return value


def _time(value):
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ReviewUnavailable("review_probe_clock_invalid")
    return value.astimezone(timezone.utc).isoformat()


def _schemas():
    return {stage: _digest(_stage(stage)[1]) for stage in _STAGES}


def _contract():
    from src.sa import article_review_dossiers, article_review_decisions
    return _digest([[_stage(stage), module.PROMPT_VERSION, module.SCHEMA_VERSION,
                     module.VALIDATOR_VERSION] for stage, module in zip(
                         _STAGES, (article_review_dossiers, article_review_decisions))])


@lru_cache(maxsize=1)
def _fixture_pixel():
    return RasterDecoder().decode(bitmap(82731), max_pixels=512 * 256).decoded_pixel_sha256


def _declaration(pair):
    from src.auth_drivers.claude_agent_sdk_runtime import review_request_output_cap
    from src.model_capabilities import capability_for
    from src.model_routing import task_route_admission_detail

    if (pair.adapter not in {"claude", "chatgpt"}
            or CHANNELS.get((pair.provider, pair.auth_mode)) != (pair.adapter, pair.sdk_package)
            or pair.adapter_version != ADAPTER_VERSIONS[pair.adapter]
            or pair.auth_version != AUTH_VERSION or pair.credential_policy != pair.auth_mode
            or task_route_admission_detail(pair.provider, pair.model, pair.effort, task=TASK)):
        return None
    try:
        require_review_sdk(pair)
    except ReviewUnavailable:
        return None
    model = capability_for(pair.model)
    if model is None or model.id != pair.model or model.max_output is None:
        return None
    cap = model.max_output
    if pair.adapter == "claude":
        try:
            cap = review_request_output_cap(pair.model, cap)
        except ReviewUnavailable as exc:
            if str(exc) != "review_controls_unsupported":
                raise
            raise ReviewUnavailable("review_subscription_output_limit_unknown") from exc
    # Availability and host bounds are declarations, not evidence of a live or
    # offline check on this user's route. Confirming a batch never creates probe evidence.
    return CapabilityReceipt.model_validate_json(_json(dict(schema_version=1,
        receipt_id="product-probe-available-v1", pairing=pair.model_dump(), status="probe_available",
        pixel_probe_sha256=_fixture_pixel(), schema_probes=[dict(stage=stage, schema_sha256=digest,
            probe_sha256=_digest(["product-probe-declaration-v1", stage, digest]))
            for stage, digest in _schemas().items()],
        # Host envelope ceilings, not the small synthetic probe's spending scope
        # or a claim that the provider accepts every byte/image combination.
        limits=dict(max_context_bytes=MAX_MODEL_PAYLOAD_BYTES, max_images=100 * 20,
            max_image_bytes=MAX_MODEL_PAYLOAD_BYTES, max_pixels_per_image=MAX_PIXELS,
            max_output_bytes=MAX_MODEL_PAYLOAD_BYTES,
            max_output_tokens=cap, max_budget_usd=None),
        observed_usage=dict(input_tokens=None, output_tokens=None, image_tokens=None, cost_usd=None))))


def bind_declared_subscription(route):
    """Pin registry limits for an explicitly confirmed batch, independently of later probe evidence."""
    if not (route.can_confirm_without_probe or route.live_admitted):
        raise ReviewUnavailable("review_live_admission_required")

    def declaration_only(pair):
        receipt = _declaration(pair)
        return (receipt.model_dump(mode="json"),) if receipt else ()

    return resolve_review_route(**{**route._resolution, "admission_records": declaration_only})


class _ProbeAdmission(DispatchAdmission):

    def __init__(self, owner, preview, route, request, measured):
        self.owner, self.preview, self.route = owner, preview, route
        self.request, self.measured = deepcopy(request), dict(measured)
        self.active = True

    def __reduce_ex__(self, protocol):
        raise TypeError("probe admission is memory-only")

    def check(self, route, request):
        pid = self.preview["preview_id"]
        if not self.active or route is not self.route or self.owner._active.get(pid) is not self:
            raise ReviewUnavailable("review_live_admission_required")
        self.owner._check_current(self.preview)
        accepted = self.owner._read_record("accepted-" + pid)
        attempt = self.owner._read_record("attempt-" + pid + "-" + _attempt_key(self.request))
        candidate = {k: v for k, v in request.items() if k not in {"_review_ceiling", "response_schema_name"}}
        if (accepted is None or accepted["owner_id"] != self.owner._owner_id or attempt is None
                or attempt["request_sha256"] != self.measured["request_sha256"]
                or candidate != self.request
                or review_payload_preflight(route, request=request) != self.measured):
            raise ReviewUnavailable("review_live_admission_required")

    def check_controls(self, controls):
        self.check(self.route, self.request)
        if controls != dict(model=self.route.provenance.model, effort=self.route.provenance.effort,
                            max_output_tokens=effective_output_cap(self.route)):
            raise ReviewUnavailable("review_controls_unsupported")


def _attempt_key(request):
    return f"{request['stage']}-{request['completion']['round']}"


class CapabilityOwner:
    def __init__(self, *, assets, route_loader, transport, governor_factory,
                 clock=lambda: datetime.now(timezone.utc)):
        if not callable(route_loader) or not callable(governor_factory) or not callable(clock):
            raise ReviewUnavailable("review_probe_configuration_invalid")
        self.assets, self.route_loader, self.transport = assets, route_loader, transport
        self.governor_factory, self.clock = governor_factory, clock
        self._owner_id, self._closed = uuid4().hex, False
        self._tasks, self._active, self._starting = {}, {}, set()

    def _scope(self):
        return _digest(["sa-capability-store-v1", str(self.assets.root),
                        self.assets.profile_id, self.assets._bound])

    @staticmethod
    def _filename(name):
        if type(name) is not str or not re.fullmatch(r"[a-z][a-z0-9-]{0,159}", name):
            raise ReviewUnavailable("review_probe_record_invalid")
        return name + ".json"

    def _read_locked(self, directory, name):
        filename = self._filename(name)
        try:
            size = os.stat(filename, dir_fd=directory, follow_symlinks=False).st_size
            if not 0 < size <= _RECORD_BYTES:
                raise ReviewUnavailable("review_probe_record_invalid")
            wrapped = json.loads(self.assets._read(directory, filename))
        except FileNotFoundError:
            return None
        if (type(wrapped) is not dict or set(wrapped) != {"version", "scope", "value"}
                or wrapped["version"] != 1 or wrapped["scope"] != self._scope()
                or type(wrapped["value"]) is not dict):
            raise ReviewUnavailable("review_probe_record_invalid")
        return wrapped["value"]

    def _write_locked(self, chain, directory, name, value):
        encoded = _json_bytes(dict(version=1, scope=self._scope(), value=value))
        if len(encoded) > _RECORD_BYTES:
            raise ReviewUnavailable("review_probe_record_invalid")
        self.assets._publish(chain, directory, self._filename(name), encoded)

    def _read_record(self, name):
        try:
            with self.assets._directory(_DIRECTORY, create=False) as (_, directory):
                return self._read_locked(directory, name)
        except FileNotFoundError:
            return None

    def _write_record(self, name, value):
        with self.assets._directory(_DIRECTORY, create=True) as (chain, directory):
            self._write_locked(chain, directory, name, value)

    def _consumed_locked(self, directory, pid):
        for name in os.listdir(directory):
            if re.fullmatch(r"command-[0-9a-f]{64}\.json", name):
                if self._read_locked(directory, name[:-5])["preview_id"] == pid:
                    return True
        return False

    def _consumed(self, pid):
        with self.assets._directory(_DIRECTORY, create=False) as (_, directory):
            return self._consumed_locked(directory, pid)

    def records(self, pair) -> tuple[dict, ...]:
        """Trusted resolver callback, not a public endpoint or receipt importer."""
        if not isinstance(pair, ReviewPairing):
            pair = ReviewPairing.model_validate(pair)
        if pair.adapter in {"openai_api", "anthropic_api"}:
            raise ReviewUnavailable("review_combination_not_open")
        declaration = _declaration(pair)
        if declaration is None:
            return ()
        matches = []
        try:
            with self.assets._directory(_DIRECTORY, create=False) as (_, directory):
                # Enumerate through the validated, locked directory descriptor.
                for name in os.listdir(directory):
                    if not re.fullmatch(r"terminal-[0-9a-f]{64}\.json", name):
                        continue
                    value = self._read_locked(directory, name[:-5])
                    if value["status"] != "passed":
                        continue
                    receipt = CapabilityReceipt.model_validate_json(_json(value["receipt"]))
                    if (receipt.status != "live_passed" or value["completed_stages"] != 2
                            or not 2 <= len(value["attempt_heads"]) <= 6):
                        raise ReviewUnavailable("review_probe_record_invalid")
                    if (value.get("contract") == _contract()
                            and _receipt_matches(receipt.pairing, pair) and len(receipt.schema_probes) == 2
                            and {p.stage: p.schema_sha256 for p in receipt.schema_probes} == _schemas()):
                        matches.append((Version(receipt.pairing.sdk_version), value["finished_at"],
                                        name, receipt))
        except FileNotFoundError:
            pass
        selected = max(matches, key=lambda row: row[:3])[-1] if matches else declaration
        return (selected.model_dump(mode="json"),)

    def current_status(self):
        """Safe selected-route status; never expose the credential-bearing pairing."""
        try:
            route = self.route_loader()
        except ReviewUnavailable as exc:
            return dict(status="unavailable", reason_code=str(exc))
        result = dict(status="passed" if route.live_admitted else "not_checked", reason_code=None,
            adapter=route.provenance.adapter, model=route.provenance.model, effort=route.provenance.effort,
            checked_at=None, sdk_version=None)
        if route.live_admitted:
            with self.assets._directory(_DIRECTORY, create=False) as (_, directory):
                for name in os.listdir(directory):
                    if not re.fullmatch(r"terminal-[0-9a-f]{64}\.json", name):
                        continue
                    value = self._read_locked(directory, name[:-5])
                    if (value.get("receipt") or {}).get("receipt_id") == route.receipt.receipt_id:
                        result.update(checked_at=value["finished_at"], sdk_version=route.receipt.pairing.sdk_version)
                        break
        return result

    def _load_preview(self, preview_id, actor):
        _key(actor)
        value = self._read_record("preview-" + _preview_id(preview_id))
        if value is None or value["actor"] != actor or value["preview_id"] != preview_id:
            raise ReviewUnavailable("review_probe_not_found")
        return value

    def preview(self, actor, request_id):
        if self._closed:
            raise ReviewUnavailable("review_probe_owner_closed")
        pid = _digest(["sa-capability-preview-v1", _key(actor), _key(request_id)])
        old = self._read_record("preview-" + pid)
        if old is None:
            route = self.route_loader()
            if _declaration(route.provenance) is None:
                raise ReviewUnavailable("review_probe_unavailable")
            _check_route(route)
            now = self.clock()
            probe = prepare_probe(assets=self.assets, now=now, preview_id=pid)
            request = build_probe_request(probe, route, assets=self.assets, stage="dossier")
            measured = review_payload_preflight(route, request=request)
            record = dict(preview_id=pid, actor=actor, request_id=request_id,
                pairing=route.provenance.model_dump(mode="json"), schemas=_schemas(), contract=_contract(),
                created_at=_time(now), expires_at=_time(now + timedelta(minutes=15)),
                probe_sha256=self.assets.put_blob(_json(probe.dump())),
                dossier_request_sha256=measured["request_sha256"])
            with self.assets._directory(_DIRECTORY, create=True) as (chain, directory):
                if self._read_locked(directory, "preview-" + pid) is None:
                    self._write_locked(chain, directory, "preview-" + pid, record)
        return self.status(pid, actor)

    def _check_current(self, preview):
        current = self.route_loader()
        if (current.provenance.model_dump(mode="json") != preview["pairing"]
                or _contract() != preview["contract"] or _declaration(current.provenance) is None):
            raise ReviewUnavailable("review_pairing_changed")
        _check_route(current)
        return current

    def _claim(self, actor, request_id, pid):
        preview = self._load_preview(pid, actor)
        command = "command-" + _digest([_key(actor), _key(request_id)])

        def replay(chain, directory):
            old = self._read_locked(directory, command)
            if old is not None:
                if old != dict(actor=actor, request_id=request_id, preview_id=pid):
                    raise ReviewUnavailable("review_probe_command_conflict")
                return True
            return (self._read_locked(directory, "accepted-" + pid) is not None
                    or self._consumed_locked(directory, pid))

        with self.assets._directory(_DIRECTORY, create=False) as (chain, directory):
            if replay(chain, directory):
                self._write_locked(chain, directory, command,
                    dict(actor=actor, request_id=request_id, preview_id=pid))
                return False
        if _time(self.clock()) >= preview["expires_at"]:
            raise ReviewUnavailable("review_probe_expired")
        self._check_current(preview)
        with self.assets._directory(_DIRECTORY, create=False) as (chain, directory):
            if replay(chain, directory):
                return False
            # Publish the command first. A crash between these files consumes
            # the command without authorizing dispatch on a later process.
            self._write_locked(chain, directory, command,
                dict(actor=actor, request_id=request_id, preview_id=pid))
            self._write_locked(chain, directory, "accepted-" + pid,
                dict(actor=actor, request_id=request_id, preview_id=pid,
                     owner_id=self._owner_id, accepted_at=_time(self.clock())))
        return True

    async def start(self, actor, request_id, preview_id):
        if self._closed:
            raise ReviewUnavailable("review_probe_owner_closed")
        _preview_id(preview_id)
        command = asyncio.current_task()
        self._starting.add(command)
        try:
            accepted = await durable(self._claim, actor, request_id, preview_id)
            if accepted and not self._closed:
                self._tasks[preview_id] = asyncio.create_task(self._run(preview_id, actor),
                                                            name="sa-capability-probe")
            return await durable(self.status, preview_id, actor)
        finally:
            self._starting.discard(command)

    async def _attempt(self, preview, route, request, governor, heads, counts):
        pid, stage = preview["preview_id"], request["stage"]
        attempt = _attempt_key(request)
        measured = await durable(review_payload_preflight, route, request=request)
        if stage == "dossier" and request["completion"]["round"] == 0 and measured["request_sha256"] != preview["dossier_request_sha256"]:
            raise ReviewUnavailable("review_probe_changed")
        ceiling = dict(schema_version=1, approved=True, allow_unknown_cost=True,
            pair_sha256=measured["pair_sha256"], request_sha256=measured["request_sha256"],
            max_context_bytes=measured["context_bytes"], max_images=measured["images"],
            max_image_bytes=measured["image_bytes"], max_output_bytes=measured["output_bytes"],
            max_output_tokens=effective_output_cap(route))
        journal = None
        admission = _ProbeAdmission(self, preview, route, request, measured)
        route._dispatch_admission = admission
        self._active[pid] = admission
        try:
            def open_journal():
                nonlocal journal
                journal = AttemptJournal(self.assets, dict(batch_id=pid, unit_id=stage,
                    request_sha256=measured["request_sha256"], round=request["completion"]["round"]), None)
                # Pin a nonempty recoverable anchor before capturing dispatch.
                journal.append(dict(kind="probe_prepared"), None, _time(self.clock()))
            await durable(open_journal)
            head = await durable(lambda: self.assets.put_blob(_json(journal.descriptor())))
            heads.append(head)
            def retain_request():
                value = deepcopy(request)
                for block in value["content"]:
                    if block["type"] == "image":
                        block["data"] = dict(blob_sha256=self.assets.put_blob(block["data"]))
                return self.assets.put_blob(_json(value))
            request_blob = await durable(retain_request)
            await durable(self._write_record, "attempt-" + pid + "-" + attempt,
                dict(request_sha256=measured["request_sha256"], journal_head=head,
                     request_blob=request_blob, pairing=preview["pairing"], started_at=_time(self.clock())))
            ordinal = 0

            def save_counts(value):
                nonlocal ordinal
                self._write_record(f"counts-{pid}-{attempt}-{ordinal}", value)
                ordinal += 1

            def dispatched():
                self._write_record("dispatch-" + pid + "-" + attempt,
                    dict(request_sha256=measured["request_sha256"], at=_time(self.clock())))

            result = await run_attempts(
                invoke=lambda: run_review_transport(route=route, request=request, ceiling=ceiling,
                                                   transport=self.transport),
                request=request, secrets=await durable(_selected_secrets, route),
                emit=lambda event, data=None: journal.append(event, data, _time(self.clock())),
                counts=counts, save_counts=save_counts, check=lambda: admission.check(route, request),
                governor=governor, deadline=governor._clock() + route.timeout_s
                    if hasattr(governor, "_clock") else None,
                retry_enabled=False, on_dispatch=dispatched)
            return result, measured
        finally:
            admission.active = False
            self._active.pop(pid, None)
            if journal is not None:
                try:
                    sealed = await durable(lambda: self.assets.put_blob(_json(
                        journal.descriptor(segments=journal.seal_segments()))))
                    await durable(self._write_record, "archive-" + pid + "-" + attempt,
                        dict(head=sealed, request_sha256=measured["request_sha256"]))
                    if heads:
                        heads[-1] = sealed
                finally:
                    await durable(journal.close)

    async def _run(self, pid, actor):
        heads, evidence, probes, usages = [], [], [], []
        completed, calls = 0, 0
        counts = empty_counts()
        status, reason, receipt = "unknown", "review_probe_interrupted", None
        failure = None
        stage, attempt, contract = None, None, None
        try:
            preview = await durable(self._load_preview, pid, actor)
            contract = preview["contract"]
            route = await durable(self._check_current, preview)
            probe = await durable(lambda: SyntheticProbe.restore(json.loads(
                self.assets.read_blob(preview["probe_sha256"]))))
            governor = await durable(self.governor_factory, pid, route)
            if governor is None or not callable(getattr(governor, "lease", None)):
                raise ReviewUnavailable("review_probe_governor_required")
            dossier = None
            for stage in _STAGES:
                route = await durable(self._check_current, preview)
                request = await durable(build_probe_request, probe, route, assets=self.assets,
                                        stage=stage, dossier=dossier)
                original = request
                value = None
                while True:
                    attempt = request["completion"]["round"] + 1
                    failure = None
                    counts = empty_counts()
                    result, measured = await self._attempt(preview, route, request, governor, heads, counts)
                    usages.append(result.usage.model_dump(mode="json"))
                    calls += 1
                    error = None
                    if result.status == "completed":
                        try:
                            value = await durable(validate_probe_result, probe, route, result,
                                                  stage=stage, dossier=dossier)
                        except ValueError as exc:
                            error = exc
                    feedback = completion_feedback(result, error)
                    retained = await durable(self.assets.put_blob, _json(dict(
                        response=result.model_dump(mode="json"),
                        feedback=feedback.model_dump(mode="json") if feedback else None)))
                    await durable(self._write_record, f"result-{pid}-{_attempt_key(request)}",
                                  dict(blob_sha256=retained, validated=value is not None))
                    if value is not None:
                        break
                    failure = _failure_summary(result.failure)
                    status = "failed"
                    reason = ("review_probe_pixels_failed" if isinstance(error, ReviewUnavailable)
                        and str(error) == "review_probe_pixels_failed" else {
                            "refused": "review_probe_refused", "incomplete": "review_probe_incomplete",
                            "failed": "review_probe_transport_failed",
                        }.get(result.status, "review_probe_schema_failed"))
                    if feedback is None or request["completion"]["round"] >= CompletionPolicy().max_repairs:
                        break
                    try:
                        request = repair_request(original, previous_request=request,
                            previous_request_sha256=measured["request_sha256"], response=result, feedback=feedback)
                    except ValueError:
                        break
                if value is None:
                    break
                evidence.append(await durable(self.assets.put_blob, _json(value.model_dump(mode="json"))))
                completed += 1
                probes.append(dict(stage=stage, schema_sha256=preview["schemas"][stage],
                                   probe_sha256=measured["request_sha256"]))
                if stage == "dossier":
                    dossier = value
            else:
                await durable(self._check_current, preview)
                receipt = CapabilityReceipt.model_validate_json(_json(dict(schema_version=1,
                    receipt_id="probe-" + pid[:56], pairing=route.provenance.model_dump(mode="json"),
                    status="live_passed", pixel_probe_sha256=probe.images.images[0].decoded_pixel_sha256,
                    schema_probes=probes, limits=route.receipt.limits.model_dump(mode="json"),
                    observed_usage=self._usage(usages, image=True)))).model_dump(mode="json")
                status, reason = "passed", None
        except asyncio.CancelledError:
            status, reason = "unknown", "review_probe_interrupted"
        except (ArchiveError, ReviewAssetError):
            status, reason = "unknown", "review_probe_capture_failed"
        except ReviewUnavailable as exc:
            status = "unknown"
            failure = _failure_summary(classify_failure(exc))
            reason = {"review_timeout": "review_probe_timeout",
                "review_pairing_changed": "review_pairing_changed",
                "review_probe_changed": "review_probe_changed",
                "review_probe_request_limit": "review_probe_request_limit",
                "review_probe_governor_required": "review_probe_governor_required",
                "review_controls_unsupported": "review_controls_unsupported",
                "review_sdk_incompatible": "review_sdk_incompatible",
                "review_transport_failed": "review_probe_transport_failed",
            }.get(str(exc), "review_probe_failed")
        except Exception as exc:
            # Provider exception strings, parser details and source excerpts are
            # retained only by AttemptCapture, never interpolated into status.
            status, reason = "unknown", "review_probe_failed"
            failure = _failure_summary(classify_failure(exc))
        finally:
            terminal = dict(status=status, reason_code=reason, finished_at=_time(self.clock()),
                receipt=receipt, attempt_heads=heads, evidence=evidence,
                contract=contract, failure=failure, failure_stage=stage if status != "passed" else None,
                failure_attempt=attempt if status != "passed" else None,
                completed_stages=completed, calls_completed=calls, usage=self._usage(usages))
            try:
                await durable(self._write_record, "terminal-" + pid, terminal)
            except (Exception, asyncio.CancelledError):
                # A durable claim remains unknown; never reconstruct approval
                # from an uncommitted result or retry a lost terminal write.
                pass

    @staticmethod
    def _usage(usages, *, image=False):
        keys = ("input_tokens", "output_tokens", "cost_usd", "image_tokens") if image else (
            "input_tokens", "output_tokens", "cost_usd")
        return {key: sum(row[key] for row in usages)
            if usages and all(row[key] is not None for row in usages) else None for key in keys}

    def status(self, preview_id, actor):
        preview = self._load_preview(preview_id, actor)
        pid = preview["preview_id"]
        terminal = self._read_record("terminal-" + pid)
        accepted = self._read_record("accepted-" + pid)
        task = self._tasks.get(pid)
        status = (terminal["status"] if terminal else "running" if task is not None and not task.done()
                  else "unknown" if accepted or self._consumed(pid) else "preview")
        pair = preview["pairing"]
        return dict(preview_id=pid, status=status, model=pair["model"], adapter=pair["adapter"],
            effort=pair["effort"], initial_calls=2, max_calls=2 * (1 + CompletionPolicy().max_repairs),
            cost_usd=None,
            reason_code=terminal["reason_code"] if terminal else "review_probe_interrupted" if status == "unknown" else None,
            failure_stage=terminal.get("failure_stage") if terminal else None,
            failure_attempt=terminal.get("failure_attempt") if terminal else None,
            failure=_failure_summary(terminal.get("failure")) if terminal else None,
            usage=terminal["usage"] if terminal else self._usage([]),
            calls_completed=terminal["calls_completed"] if terminal else 0,
            completed_stages=terminal["completed_stages"] if terminal else 0,
            dispatched_calls=sum(self._read_record(f"dispatch-{pid}-{stage}-{round}") is not None
                for stage in _STAGES for round in range(1 + CompletionPolicy().max_repairs)),
            requires_unknown_cost_confirmation=True, provider_request_count="unknown",
            expires_at=preview["expires_at"])

    async def close(self):
        """Drain accepted work; a new owner never resumes it automatically."""
        self._closed = True
        commands = tuple(self._starting)
        if commands:
            await asyncio.gather(*(asyncio.shield(command) for command in commands), return_exceptions=True)
        tasks = tuple(self._tasks.values())
        if tasks:
            await asyncio.gather(*(asyncio.shield(task) for task in tasks))
