"""Explicit serial batch execution with bounded, audited rate rejection retries.

Root authorization is immutable. Prepared stages get immutable child journals
after their dependencies exist. Append-only execution checkpoints account for
all attempts, including outcomes whose usage cannot be recovered.
"""

import asyncio
from contextlib import closing, nullcontext
from contextvars import ContextVar
from copy import deepcopy
from datetime import datetime, timedelta
import hashlib
import json
import inspect
import logging
import os
import sqlite3
from pathlib import Path
from uuid import uuid4

from src.sa.article_review_batches import (
    cached_dossier, comparison_units, load_batch_input, read_batch_policy, _route_generation, require_batch_route,
)
from src.sa.article_review_assets import ReviewAssetError
from src.sa.article_review_decisions import (
    ValidatedDecision, build_comparison_request, validate_comparison,
    has_only_undecided_targets,
)
from src.sa.article_review_dossiers import ArticleDossier, build_dossier_request, validate_dossier
from src.sa.article_review_evidence import FrozenReviewInput, freeze_review_input
from src.sa.article_review_fingerprints import decision_fingerprint, decision_fingerprints, dossier_key, _project, reuse_generation
from src.sa.article_review_reuse import cached_comparison, save_comparison, touch_comparison, reuse_info
from src.sa.article_review_groups import conflict_groups, conflict_keys, potential_conflict_keys
from src.sa.article_review_route import ReviewUnavailable, ReviewUsage, refresh_review_route, review_payload_preflight
from src.sa.article_review_failures import classify_failure, failure_dict, failure_for_code
from src.sa.article_review_diagnostics import DiagnosticSummary
from src.sa.article_review_store import (
    BatchManifest, BatchAuthorization, UnitInput, ObjectRef, ResultRecord, DossierRecord,
    HOST_RECORD_BYTES, ProvenanceRecord, UsageRecord, _bytes, _load, _parse, _sha, _time,
)
from src.sa.article_review_schema import RECEIPT_RECORD_BYTES
from src.sa.article_review_transport import run_review_transport
from src.sa.article_review_product_transport import batch_request_scope
from src.sa.article_review_budget import effective_output_cap, require_token_ledger, token_reservation
from src.sa.article_review_process import process_identity, process_status
from src.sa.article_review_governor import AccountGovernor
from src.sa.article_review_admission import AccountAdmission
from src.sa.article_review_rate_limit import API_CHANNELS
from src.sa.article_review_attempt_runner import run_attempts, empty_counts, TransportRejected
from src.sa import article_review_execution_state as execution_storage


class WorkStopped(Exception):
    """The batch was stopped while this work was waiting to start."""


class BudgetContended(Exception):
    """Another in-flight reservation may settle and release this headroom."""


class ImagePublicationInterrupted(Exception):
    """Image bytes were not confirmed; only an explicit resume can retry."""


_image_publisher = ContextVar("review_image_publisher", default=None)


_CHECKPOINT_BYTES = execution_storage.STATE_BYTES
_BUDGET_POLL_SECONDS = 0.5
DOSSIER_LOCK_BUCKETS = 256


def _cleanup_transport_spool(store, head, *, batch_id):
    from src.sa.article_review_transport_journal import remove_pinned_spool, remove_empty_journal_directory
    try:
        remove_pinned_spool(store, head)
        remove_empty_journal_directory(store, head)
        with store._connection(write=True) as conn:
            if execution_storage.installed(conn):
                conn.execute("DELETE FROM sa_article_review_transport_cleanup WHERE batch_id=? AND head_sha256=?",
                             (batch_id, head))
    except Exception:
        # The published archive is authoritative; this only removes a duplicate.
        logging.getLogger(__name__).warning(
            "review_transport_cleanup_deferred batch_id=%s archive_sha256=%s", batch_id, head)
        try:
            with store._connection(write=True) as conn:
                if execution_storage.installed(conn):
                    conn.execute("UPDATE sa_article_review_transport_cleanup SET warning_code=? "
                        "WHERE batch_id=? AND head_sha256=?", ("review_transport_cleanup_deferred", batch_id, head))
        except Exception:
            pass  # The queued cleanup remains durable even if a warning cannot be added.


def _require_completion_capacity(state, policy, key):
    if policy.completion is not None:
        charged = {bid for bid in state["steps"].get(key, {}).get("attempts", ())
            if bid in state["token_reservations"] and not state["token_reservations"][bid].get("transport_rejected")}
        if len(charged) >= policy.completion.max_repairs + 1:
            raise ValueError("review_completion_call_limit")


def _account_observed_usage(state, batch_id, usage):
    require_token_ledger(state)
    entry = state["token_reservations"][batch_id]
    if entry["accounted"]:
        return
    used = state["usage"]
    for field in ("input_tokens", "output_tokens"):
        value = getattr(usage, field)
        if value is not None:
            used[field] += value
            used["reserved_" + field] -= entry["reservation"][field]
            entry[field] = value
    if usage.cost_usd is not None:
        used["known_cost_usd"] += usage.cost_usd
        used["unknown_cost_calls"] -= 1
    entry["observed_cost_usd"] = usage.cost_usd
    used["cost_usd"] = used["known_cost_usd"] if not used["unknown_cost_calls"] else None
    entry["accounted"] = True
    if any(getattr(usage, field) is None for field in ("input_tokens", "output_tokens", "cost_usd")):
        used["unknown_calls"] += 1


def _mark_transport_pending(state, key, category, failure):
    step = state['steps'][key]
    entry = state['token_reservations'][step['batch_id']]
    if entry['accounted'] and not entry.get('transport_rejected') and 'observed_cost_usd' in entry:
        observed = [entry[field] for field in ('input_tokens', 'output_tokens', 'observed_cost_usd')]
        if any(value is not None and value != 0 for value in observed):
            raise ValueError('review_transport_refusal_usage_conflict')
        # Undo a prior unknown-outcome settlement before recording proven zero usage.
        for field in ('input_tokens', 'output_tokens'):
            if entry[field] is not None:
                state['usage']['reserved_' + field] += entry['reservation'][field]
        if entry['observed_cost_usd'] is not None:
            state['usage']['unknown_cost_calls'] += 1
        if any(value is None for value in observed):
            state['usage']['unknown_calls'] -= 1
        entry['accounted'] = False
    _account_observed_usage(state, step['batch_id'], ReviewUsage(
        input_tokens=0, output_tokens=0, image_tokens=0, cost_usd=0.0))
    if not entry.get('batch_charge_refunded') and entry.get('batch_charge') is not None:
        for field, amount in entry['batch_charge'].items():
            if state['usage'][field] < amount:
                raise ValueError('review_transport_refusal_charge_invalid')
            state['usage'][field] -= amount
        entry['batch_charge_refunded'] = True
    entry['transport_rejected'] = True
    reason = {'rate': 'rate_limited', 'overload': 'overloaded', 'quota': 'quota_rejected'}[category]
    step.update(state='transport_pending', failure=failure_dict(failure),
                completion_stop=reason, failure_domain='operational')
    state['errors'][key] = 'review_' + reason
    if state['state'] != 'cancelled':
        state['state'] = 'interrupted'


def _completion_outcome(response, validate):
    from src.sa.article_review_completion import completion_feedback

    error = None
    if response.status == "completed":
        try:
            validate(response.raw_value)
        except ValueError as exc:
            error = exc
    else:
        error = ReviewUnavailable("review_result_incomplete", failure=response.failure)
    return error, completion_feedback(response, error)


def _receipt_step(state, receipt):
    step = state["steps"].get("comparison:" + receipt.unit_id, {})
    if step.get("batch_id") != receipt.batch_id:
        raise ValueError("review_execution_receipt_mismatch")


def _checkpoint_state(conn, state):
    from src.sa.article_relationship_owner import ApplyReceipt, _receipt_reference
    if "receipt_refs" in state or type(state.get("receipts")) is not list:
        raise ValueError("review_execution_receipts_invalid")
    value = {key: item for key, item in state.items() if key != "receipts"}
    references, seen = [], set()
    for item in state["receipts"]:
        receipt = _parse(ApplyReceipt, item, max_bytes=RECEIPT_RECORD_BYTES)
        _receipt_step(state, receipt)
        if receipt.receipt_id in seen:
            raise ValueError("review_execution_receipt_duplicate")
        seen.add(receipt.receipt_id)
        references.append(_receipt_reference(conn, receipt))
    value["receipt_refs"] = references
    return value


def _read_execution_state(conn, encoded):
    from src.sa.article_relationship_owner import ApplyReceipt, _hydrate_receipt, _receipt_reference
    value = _load(encoded.encode(), max_bytes=_CHECKPOINT_BYTES)
    if type(value) is not dict or value.get("kind") != "execution_v2":
        raise ValueError("review_execution_state_invalid")
    if "receipt_refs" in value:
        references = value.pop("receipt_refs")
        if "receipts" in value or type(references) is not list:
            raise ValueError("review_execution_receipts_invalid")
        receipts = [_hydrate_receipt(conn, ref) for ref in references]
    else:
        # Read legacy inline checkpoints, but never write them again.
        if type(value.get("receipts")) is not list:
            raise ValueError("review_execution_receipts_invalid")
        receipts = [_parse(ApplyReceipt, item, max_bytes=RECEIPT_RECORD_BYTES) for item in value["receipts"]]
        for receipt in receipts:
            _receipt_reference(conn, receipt)
    seen = set()
    for receipt in receipts:
        _receipt_step(value, receipt)
        if receipt.receipt_id in seen:
            raise ValueError("review_execution_receipt_duplicate")
        seen.add(receipt.receipt_id)
    value["receipts"] = [receipt.model_dump(mode="json") for receipt in receipts]
    return value


def execution_state(store, batch_id):
    with store._connection() as conn:
        row = execution_storage.latest(conn, batch_id)
        return _read_execution_state(conn, row[0]) if row else None


def _initial(now):
    return dict(kind="execution_v2", revision=0, state="ready", running=False, pid=None,
        started_at=_time(now), steps={}, receipts=[], errors={}, requests={}, token_reservations={},
        usage=dict(calls=0, input_bytes=0, image_bytes=0, input_tokens=0, output_tokens=0,
                   image_download_bytes=0, cost_usd=None, known_cost_usd=0.0, unknown_cost_calls=0,
                   unknown_calls=0, reserved_input_tokens=0, reserved_output_tokens=0))


def _change(store, batch_id, now, transform, *, checkpoint_only=False):
    with store._connection() as conn:
        sha = conn.execute("SELECT manifest_sha256 FROM sa_article_review_batches WHERE batch_id=?", (batch_id,)).fetchone()[0]
        existing = execution_storage.latest(conn, batch_id)
    if existing is None:
        load_batch_input(store, batch_id)
    # Preparation is bounded and evictable; an existing head is not evidence
    # that its manifest is still prepared in this process.
    if checkpoint_only:
        if existing is None:
            raise ValueError("review_checkpoint_manifest_unavailable")
    else:
        store.prepare_objects(({"digest": sha, "kind": "manifest"},))
    with store._connection(write=True, checkpoint_only=checkpoint_only) as conn:
        row = execution_storage.latest(conn, batch_id)
        state = _read_execution_state(conn, row[0]) if row else _initial(now)
        before = deepcopy(state)
        transform(state, conn)
        if row and state == before:
            return state
        state["revision"] += 1
        if execution_storage.installed(conn):
            if not checkpoint_only:
                execution_storage.compact(conn, batch_id, state, before, _time(now))
            execution_storage.write(conn, store, batch_id, sha, state, _checkpoint_state(conn, state),
                                    row[0] if row else None, _time(now), reuse_manifest=checkpoint_only)
            return state
        if checkpoint_only:
            raise ValueError("review_execution_schema_required")
        checkpoint = f"exec-{batch_id}-{state['revision']:08d}"
        conn.execute("INSERT INTO sa_article_review_checkpoints VALUES (?,?,?,?,?,?)",
            (checkpoint, store.identity.profile_id, store.identity.source_store_id, sha,
             _bytes(_checkpoint_state(conn, state), max_bytes=_CHECKPOINT_BYTES).decode(), _time(now)))
        store.pin(conn, owner_type="checkpoint", owner_id=checkpoint, digests=(sha,))
    return state


def _blob(store, value, kind):
    data = _bytes(value, max_bytes=HOST_RECORD_BYTES) if kind == "input" else _bytes(value)
    return ObjectRef(digest=store.assets.put_blob(data), kind=kind)


def _correction_ref(store, diagnostics):
    if diagnostics is None:
        return None
    summary = DiagnosticSummary.model_validate(diagnostics)
    if not summary.corrections:
        return None
    ref = _blob(store, dict(schema_version=1, corrections=[
        item.model_dump(mode="json") for item in summary.corrections]), "output")
    store.prepare_objects((ref.model_dump(mode="json"),))
    return dict(sha256=ref.digest, count=len(summary.corrections))


def _pin_corrections(store, state, conn, key, ref):
    if ref is not None:
        step = state["steps"][key]
        store.pin(conn, owner_type="batch", owner_id=step["batch_id"], digests=(ref["sha256"],))
        step["delivery_corrections"] = ref


def _separate_corrections(failure):
    diagnostics = (failure or {}).get("diagnostics")
    if diagnostics and diagnostics.get("corrections"):
        # Keep checkpoints bounded; the retained stage blob owns the full list.
        failure["diagnostics"] = {**diagnostics, "corrections": []}
    return diagnostics


def _provenance(generation):
    return ProvenanceRecord(schema_version=1, sdk_package=generation.get("sdk_package"),
        sdk_version=generation.get("sdk_version"), **{name: generation[key] for name, key in (
        ("provider", "provider"), ("model", "model"), ("prompt_version", "prompt_version"),
        ("output_schema_version", "schema_version"), ("validator_version", "validator_version"),
        ("adapter_version", "adapter_version"))})


def create_stage(store, *, root_batch_id, unit_id, stage, value, dependencies, attempt, now):
    root = load_batch_input(store, root_batch_id)
    inp = _blob(store, value, "input")
    manifest = BatchManifest(**store.identity.model_dump(), units=(UnitInput(
        unit_id=unit_id, stage=stage, input=inp, dependencies=tuple(dependencies)),)).model_dump(mode="json")
    auth = BatchAuthorization(**store.identity.model_dump(), operation="start_review",
        actor=root["policy"]["actor"], approved_at=root["preflight"]["created_at"],
        manifest_sha256=_sha(_bytes(manifest)), approved=True).model_dump(mode="json")
    rid = _sha(_bytes(["stage", root_batch_id, unit_id, attempt]))
    batch = store.create_batch(request_id=rid, manifest=manifest, authorization=auth)
    return batch, inp


def record_stage(store, batch, unit_id, dispatch, *, value, generation, usage, state, outcome=None):
    _, _, frozen = store._unit_context(batch["batch_id"], unit_id)
    output = _blob(store, value, "output")
    record = ResultRecord(**store.identity.model_dump(), batch_id=batch["batch_id"], unit_id=unit_id,
        dispatch_id=dispatch, input_sha256=frozen.input.digest, output_sha256=output.digest,
        dependencies=(frozen.input, *frozen.dependencies), provenance=_provenance(generation), outcome=outcome)
    sha = store.assets.put_blob(record.model_dump_json().encode())
    store.record_result(dispatch, result_digest=sha, usage=usage, state=state)
    return output.digest, record


class ReviewExecutor:
    def __init__(self, store, *, assets, image_preparer, transport, clock, test_only=False,
                 api_concurrency=4, governor_factory=None, admission_root=None, account_groups=None):
        if assets is not store.assets:
            raise ValueError("review_asset_owner_mismatch")
        self.store, self.assets = store, assets
        self.image_preparer, self.transport, self.clock = image_preparer, transport, clock
        self.test_only = test_only
        self.instance_nonce = uuid4().hex
        if type(api_concurrency) is not int or not 1 <= api_concurrency <= 12:
            raise ValueError("review_api_concurrency_invalid")
        self.api_concurrency, self.governor_factory = api_concurrency, governor_factory
        if governor_factory is not None and not test_only:
            raise ValueError("review_test_governor_forbidden")
        self.admission_root = Path(admission_root) if admission_root is not None else (
            self.assets.root / "inference-admission-v2" if test_only else
            Path.home() / ".local" / "state" / "arkscope" / "sa-review-admission-v2")
        self.account_groups = dict(account_groups or {})
        self._budget_waiters = {}

    def _governor(self, bid, route, policy):
        binding = route.binding
        api = route.provenance.adapter in API_CHANNELS
        if api:
            key = _sha(_bytes([route.provenance.provider, binding._api_key]))
            group = self.account_groups.get(key)
            account = _sha(_bytes([route.provenance.provider, "group", group])) if group else key
        else:
            record = binding.token_store.load(provider=binding.provider, auth_mode=binding.auth_mode,
                                               credential_id=binding.credential_id)
            # Unknown setup-token identity shares a conservative provider-wide slot.
            metadata = record.metadata if record else {}
            identity = metadata.get("account_id") or metadata.get("account_uuid") or "unidentified-subscription"
            account = _sha(_bytes([route.provenance.provider, "subscription", identity]))
        path = self.admission_root / account
        if self.governor_factory is not None:
            governor = self.governor_factory(path, policy.api_concurrency if api else 1)
            if not api:
                governor.supports_transport_retries = False
            return governor
        return AccountAdmission(path, policy.api_concurrency if api else 1,
            batch_key=_sha(_bytes([str(self.store.db_path), bid])), model=route.provenance.model,
            subscription=not api)

    def authorize_admission_retry(self, batch_id, *, action, request_id):
        if action not in {"start", "resume"}:
            raise ValueError("review_admission_retry_action_invalid")
        root = load_batch_input(self.store, batch_id)
        route = self._route(batch_id, root)
        governor = self._governor(batch_id, route, read_batch_policy(root))
        if not hasattr(governor, "authorize_retry"):
            return
        command = "admission-" + _sha(_bytes([action, request_id]))
        def record(reasons):
            accepted = []
            def audit(state, conn):
                prior = execution_storage.command_payload(conn, batch_id, command, state)
                if prior is not None:
                    if prior[:2] != ["admission_retry", action]:
                        raise ValueError("review_request_replay_conflict")
                    return
                self._quiescent(state)
                state["requests"][command] = ["admission_retry", action, list(reasons)]
                state["admission_retry"] = dict(action=action, at=_time(self.clock()),
                    reason_codes=list(reasons), request_id=request_id)
                accepted.append(True)
            _change(self.store, batch_id, self.clock(), audit)
            return bool(accepted)
        governor.authorize_retry(record)

    def cancel(self, batch_id, *, request_id):
        read_batch_policy(load_batch_input(self.store, batch_id))
        def change(state, conn):
            old = execution_storage.command_payload(conn, batch_id, request_id, state)
            if old not in (None, "cancel"):
                raise ValueError("review_request_replay_conflict")
            if old == "cancel":
                return
            state["requests"][request_id] = "cancel"
            state["state"] = "cancelled"
            conn.execute("UPDATE sa_article_review_units SET cancellation_requested=1 WHERE batch_id=?", (batch_id,))
        return _change(self.store, batch_id, self.clock(), change)

    def stop(self, batch_id, *, request_id):
        read_batch_policy(load_batch_input(self.store, batch_id))
        def change(state, conn):
            old = execution_storage.command_payload(conn, batch_id, request_id, state)
            if old not in (None, "stop"):
                raise ValueError("review_request_replay_conflict")
            if old == "stop":
                return
            state["requests"][request_id] = "stop"
            if state["state"] == "ready":
                state["state"] = "draining" if state["running"] else "stopped"
        return _change(self.store, batch_id, self.clock(), change)

    def resume(self, batch_id, *, request_id, acknowledge_uncertain_dispatch=False):
        root = load_batch_input(self.store, batch_id)
        read_batch_policy(root)
        self._route(batch_id, root)
        require_token_ledger(execution_state(self.store, batch_id))
        self._quiescent(execution_state(self.store, batch_id))
        self.recover_transport_archives(batch_id)
        recovered = self._recover_responses(batch_id)
        def change(state, conn):
            payload = ["resume", acknowledge_uncertain_dispatch]
            old = execution_storage.command_payload(conn, batch_id, request_id, state)
            if old is not None:
                if old != payload:
                    raise ValueError("review_request_replay_conflict")
                return
            self._quiescent(state)
            require_token_ledger(state)
            for key, (child, output, recovered_state) in recovered.items():
                step = state["steps"].get(key)
                if step and step["batch_id"] == child:
                    step.update(state=recovered_state)
                    if output is not None:
                        step["output_sha256"] = output
                    state["errors"].pop(key, None)
            uncertain = execution_storage.uncertain_dispatches(state)
            if uncertain and not acknowledge_uncertain_dispatch:
                raise ValueError("review_uncertain_dispatch_acknowledgement_required")
            for step in uncertain:
                step["state"] = "retry_authorized"
            for key, step in state["steps"].items():
                if step["state"] in {"transport_pending", "preparation_pending"}:
                    step["state"] = "retry_authorized"
                    state["errors"].pop(key, None)
                elif state["errors"].get(key) in {"review_account_auth_rejected", "review_model_access_rejected"}:
                    step["state"] = "retry_authorized"
                    state["errors"].pop(key, None)
                if step["state"] == "retry_authorized":
                    # Retire the current refusal, not its historical counters or audit.
                    step.get("transport", {}).pop("admission_block_reason", None)
            state.update(state="ready", running=False, pid=None, process_identity=None)
            state.pop("failure", None)
            state.pop("recovery", None)
            state["errors"].pop("execution", None)
            state["requests"][request_id] = payload
            conn.execute("UPDATE sa_article_review_units SET cancellation_requested=0 WHERE batch_id=?", (batch_id,))
        result = _change(self.store, batch_id, self.clock(), change)
        self.authorize_admission_retry(batch_id, action="resume", request_id=request_id)
        return execution_state(self.store, batch_id)

    def _ready_groups(self, packet, state):
        from src.sa.article_relationship_owner import ReviewApplyInput
        ready = {}
        keys = {uid: potential_conflict_keys(packet, uid) for uid in comparison_units(packet)}
        for key, step in state["steps"].items():
            if not key.startswith("comparison:") or step["state"] not in {"validated", "applied"}:
                continue
            decision = ValidatedDecision.model_validate_json(self.assets.read_blob(step["output_sha256"]))
            _, _, unit = self.store._unit_context(step["batch_id"], decision.unit_id)
            frozen = ReviewApplyInput.model_validate_json(self.assets.read_blob(unit.input.digest))
            keys[decision.unit_id] = tuple(set(keys[decision.unit_id]) | set(conflict_keys(decision, frozen)))
            ready[decision.unit_id] = (key, step, decision)
        return ready, conflict_groups(keys)

    def _require_capacity(self, bid, policy, key):
        state = execution_state(self.store, bid)
        require_token_ledger(state)
        _require_completion_capacity(state, policy, key)
        if state["state"] != "ready":
            raise WorkStopped()

    async def _wait_for_budget(self, bid, key, reserve):
        waiting = False
        def publish():
            count = len(self._budget_waiters.get(bid, ()))
            _change(self.store, bid, self.clock(), lambda state, conn:
                state.setdefault("scheduler", {}).update(waiting_for_budget=count))
        try:
            while True:
                try:
                    return reserve()
                except BudgetContended:
                    if not waiting:
                        self._budget_waiters.setdefault(bid, set()).add(key)
                        waiting = True
                        publish()
                    if self._stopped(bid):
                        raise WorkStopped()
                    # Full state is not a 100 Hz signal. Recheck at most twice a
                    # second; the reservation transaction remains authoritative.
                    await asyncio.sleep(_BUDGET_POLL_SECONDS)
        finally:
            if waiting:
                self._budget_waiters[bid].discard(key)
                if not self._budget_waiters[bid]:
                    del self._budget_waiters[bid]
                publish()

    @staticmethod
    def _quiescent(state):
        if state and state["running"]:
            status = process_status(state)
            if status == "live":
                raise ValueError("review_executor_not_quiescent")
            if status != "dead":
                raise ValueError("review_process_identity_uncertain")

    def _recover_responses(self, bid):
        state = execution_state(self.store, bid)
        if not state:
            return {}
        recovered = {}
        for key, step in state["steps"].items():
            if step["state"] not in {"dispatching", "interrupted", "reuse_pending"}:
                continue
            unit = self.store.get_unit(step["batch_id"], step["unit_id"])
            if not unit["dispatch_id"]:
                continue
            if unit["state"] != "validated":
                rounds = step.get("completion_rounds", [])
                if rounds and rounds[-1]["batch_id"] == step["batch_id"]:
                    record, response, _ = self._retained_completion(bid, rounds[-1])
                    if record["unit_id"] != step["unit_id"]:
                        raise ValueError("review_completion_history_invalid")
                    # This marks a known terminal response, not a validated answer.
                    # run() reconstructs its request and revalidates before finalizing.
                    recovered[key] = (step["batch_id"], None, "completion_retained")
                continue
            record = self.store.get_result(unit["dispatch_id"])
            if record is None:
                continue
            if key.startswith("dossier:"):
                retained = json.loads(self.assets.read_blob(record["output_sha256"]))
                dossier = ArticleDossier.model_validate_json(_bytes(retained["dossier"]))
                cached = DossierRecord(**self.store.identity.model_dump(), article_id=dossier.article_id,
                    source_version_sha256=dossier.source_version_sha256, output_sha256=record["output_sha256"],
                    dependencies=tuple(ObjectRef(**ref) for ref in record["dependencies"]),
                    provenance=ProvenanceRecord(**record["provenance"]), usage=UsageRecord(**unit["outcome"]["usage"]))
                if dossier.complete_cache_key is not None:
                    self.store.save_dossier(dossier.complete_cache_key, cached.model_dump(mode="json"),
                        pins=tuple(r.digest for r in cached.dependencies), now=self.clock())
            recovered[key] = (step["batch_id"], record["output_sha256"], "validated")
        return recovered

    def recover_transport_archives(self, bid):
        from src.sa.article_review_transport_journal import freeze_unfinished
        state = execution_state(self.store, bid)
        self._quiescent(state)
        with self.store._connection() as conn:
            indexed = execution_storage.installed(conn)
            pending = [(r[0], r[1]) for r in conn.execute(
                "SELECT stage_key,head_sha256 FROM sa_article_review_transport_cleanup WHERE batch_id=? ORDER BY journal_id",
                (bid,))] if indexed else [(key, step.get("transport_archive")) for key, step in (state or {}).get("steps", {}).items()]
        for key, head in pending:
            if not head:
                continue
            step = (state or {}).get("steps", {}).get(key, {})
            descriptor = json.loads(self.assets.read_blob(head))
            if descriptor.get("kind") != "private_transport_journal":
                continue
            if descriptor.get('status') == 'open':
                if any(descriptor.get(field) != step.get(field) for field in ("batch_id", "unit_id", "request_sha256")):
                    raise ValueError("review_transport_archive_order")
                frozen = freeze_unfinished(self.assets, descriptor)
                record = _blob(self.store, frozen, "output")
                refs = (*frozen["segments"], record.model_dump(mode="json"))
                self.store.prepare_objects(refs)
                def pin(value, conn):
                    self._quiescent(value)
                    if value["steps"][key].get("transport_archive") != head:
                        raise ValueError("review_transport_archive_order")
                    self.store.pin(conn, owner_type="batch", owner_id=step["batch_id"],
                        digests=tuple(ref["digest"] for ref in refs))
                    value["steps"][key]["transport_archive"] = record.digest
                    execution_storage.queue_cleanup(conn, batch_id=bid, stage_key=key,
                        descriptor=frozen, head=record.digest, now=_time(self.clock()))
                _change(self.store, bid, self.clock(), pin)
                head = record.digest
            seen = set()
            while head:
                if head in seen:
                    raise ValueError('review_transport_journal_cycle')
                seen.add(head)
                descriptor = json.loads(self.assets.read_blob(head))
                if descriptor.get('kind') == 'private_transport_journal':
                    _cleanup_transport_spool(self.store, head, batch_id=bid)
                head = None if indexed else descriptor['previous']
        self._recover_transport_refusals(bid)
        self._recover_unsent(bid)

    def _recover_unsent(self, bid):
        def recover(state, conn):
            self._quiescent(state)
            for key, step in state["steps"].items():
                if step.get("dispatch_started") is not False or step.get("state") not in {"dispatching", "interrupted"}:
                    continue
                entry = state["token_reservations"][step["batch_id"]]
                if entry["accounted"]:
                    continue
                _account_observed_usage(state, step["batch_id"], ReviewUsage(
                    input_tokens=0, output_tokens=0, image_tokens=0, cost_usd=0.0))
                for field, amount in entry["batch_charge"].items():
                    state["usage"][field] -= amount
                entry.update(batch_charge_refunded=True, transport_rejected=True, not_dispatched=True)
                step.update(state="retry_authorized", not_dispatched_recovered=True, failure_domain="operational")
                state["errors"].pop(key, None)
        if execution_state(self.store, bid):
            _change(self.store, bid, self.clock(), recover)

    def _recover_transport_refusals(self, bid):
        from src.sa.article_review_attempt_runner import retained_refusal, recover_waits
        from src.sa.article_review_transport_journal import read_private_attempts, read_latest_attempt
        state = execution_state(self.store, bid)
        self._quiescent(state)
        for key, step in (state or {}).get('steps', {}).items():
            head = step.get('transport_archive')
            if not head or step['state'] not in {'dispatching', 'interrupted'}:
                continue
            identity = {field: step[field] for field in ('batch_id', 'unit_id', 'request_sha256')}
            descriptor = json.loads(self.assets.read_blob(head))
            records = (read_latest_attempt(self.assets, head) if descriptor.get("kind") == "private_transport_journal"
                       else read_private_attempts(self.assets, head))
            proof = retained_refusal(records, identity)
            if proof is None:
                continue
            def recover(value, conn):
                self._quiescent(value)
                current = value['steps'][key]
                if current.get('transport_archive') != head or any(current[field] != identity[field] for field in identity):
                    raise ValueError('review_transport_archive_order')
                _mark_transport_pending(value, key, *proof)
                recover_waits(current.get('transport', {}))
                current['transport_refusal_proof'] = head
            _change(self.store, bid, self.clock(), recover)

    def _retained_dossier(self, step, article, generation):
        """Resume this batch's validated A, not a reusable complete-cache entry."""
        from src.sa.article_review_images import ImagePreparation
        unit = self.store.get_unit(step["batch_id"], step["unit_id"])
        record = self.store.get_result(unit["dispatch_id"]) if unit["dispatch_id"] else None
        if (unit["state"] != "validated" or record is None
                or record["output_sha256"] != step["output_sha256"]):
            raise ValueError("review_retained_dossier_invalid")
        encoded = self.assets.read_blob(record["output_sha256"])
        if _sha(encoded) != record["output_sha256"]:
            raise ValueError("review_retained_dossier_invalid")
        dossier = ArticleDossier.model_validate_json(_bytes(json.loads(encoded)["dossier"]))
        inputs = json.loads(self.assets.read_blob(record["input_sha256"]))
        if (inputs.get("operation") != "read_article" or reuse_generation(inputs["generation"]) != reuse_generation(generation)
                or inputs["article"] != article.model_dump(mode="json")
                or dossier.dossier_key != dossier_key(article,
                    image_versions=dossier.provenance.fingerprint_image_versions, generation=generation)):
            raise ValueError("review_retained_dossier_invalid")
        raw = dossier.model_dump(mode="json", exclude={"provenance", "dossier_key", "evidence_mode"})
        raw["coverage"] = dict(paragraph_ids=raw["coverage"]["paragraph_ids"],
            image_ref_ids=raw["coverage"]["image_ref_ids"],
            gaps=[g.removeprefix("model:") for g in dossier.coverage.gaps if g.startswith("model:")])
        images = ImagePreparation.model_validate_json(_bytes(inputs["images"]))
        if validate_dossier(raw, article=article, images=images, generation=inputs["generation"]) != dossier:
            raise ValueError("review_retained_dossier_invalid")
        return record, dossier

    def _apply_ready(self, bid, root, policy):
        from src.sa.article_relationship_owner import apply_review_group, _check_review_group_consistency
        state = execution_state(self.store, bid)
        if state["state"] != "ready":
            return
        packet = FrozenReviewInput.model_validate_json(_bytes(root["preflight"]["packet"], max_bytes=HOST_RECORD_BYTES))
        ready, grouped = self._ready_groups(packet, state)
        for group in grouped:
            if any(uid not in ready for uid in group):
                if any(state["steps"].get("comparison:" + uid, {}).get("state") in {"failed", "dependency_pending"} for uid in group):
                    for uid in group:
                        if uid in ready and ready[uid][1]["state"] == "validated":
                            self._failure(bid, ready[uid][0], ValueError("review_conflict_group_incomplete"))
                            _change(self.store, bid, self.clock(), lambda value, conn:
                                value["steps"][ready[uid][0]].update(failure_domain="dependency"))
                continue
            if all(ready[uid][1]["state"] == "applied" for uid in group):
                continue
            try:
                requests = []
                deferred_group = any(has_only_undecided_targets(ready[uid][2]) for uid in group)
                if not deferred_group:
                    _check_review_group_consistency(ready[uid][2] for uid in group)
                for uid in group:
                    key, step, decision = ready[uid]
                    self._check(bid, root, unit_id=uid)
                    if not deferred_group:
                        requests.append(dict(decision=decision, authorization=dict(store=self.store, batch_id=step["batch_id"]),
                            expected_fingerprint=decision.input_sha256, replay_key=_sha(_bytes([bid, uid]))))
                receipts = ()
                if policy.mode == "auto_eligible" and requests:
                    with closing(sqlite3.connect(self.store.db_path, isolation_level=None)) as conn:
                        conn.row_factory = sqlite3.Row
                        conn.execute("PRAGMA foreign_keys=ON")
                        receipts = apply_review_group(conn, requests=tuple(requests), now=self.clock())
                def applied(state, conn):
                    for uid in group:
                        key = ready[uid][0]
                        state["steps"][key]["state"] = "applied" if receipts and not has_only_undecided_targets(ready[uid][2]) else "suggested"
                        if deferred_group:
                            state["steps"][key]["review_reason_code"] = (
                                "review_conflict_group_undecided" if len(group) > 1 else "relationship_no_decidable_actions")
                        state["errors"].pop(key, None)
                        state["steps"][key].pop("failure", None)
                    for receipt in receipts:
                        if receipt.model_dump(mode="json") not in state["receipts"]:
                            state["receipts"].append(receipt.model_dump(mode="json"))
                _change(self.store, bid, self.clock(), applied)
            except ValueError as exc:
                for uid in group:
                    self._failure(bid, ready[uid][0], exc)

    def _route(self, bid, root):
        route = getattr(self.store, "_batch_routes", {}).get(bid)
        if route is None:
            raise ValueError("review_route_rebind_required")
        route = refresh_review_route(route)
        require_batch_route(root, route)
        return route

    def _check(self, bid, root, *, unit_id=None):
        state = execution_state(self.store, bid)
        require_token_ledger(state)
        if state and state["state"] in {"cancelled", "interrupted", "draining", "stopped"}:
            raise ValueError("review_" + state["state"])
        policy = read_batch_policy(root)
        route = self._route(bid, root)
        packet = FrozenReviewInput.model_validate_json(_bytes(root["preflight"]["packet"], max_bytes=HOST_RECORD_BYTES))
        units = (unit_id,) if unit_id else comparison_units(packet)
        receipts = self.store.get_receipts(tuple((step["batch_id"], uid) for uid in units
            if (step := (state or {}).get("steps", {}).get("comparison:" + uid, {})).get("batch_id")))
        remaining = []
        for uid in units:
            step = (state or {}).get("steps", {}).get("comparison:" + uid, {})
            if (step.get("batch_id"), uid) not in receipts:
                remaining.append(uid)
        if not remaining:
            return route, policy, packet
        with self.store._connection() as conn:
            fresh = freeze_review_input(conn, scope=packet.scope, profile_id=packet.profile_id, source_store_id=packet.source_store_id)
        # Identical fresh snapshots need no per-unit projection. Otherwise keep
        # the semantic fence, including its tolerance for unrelated comment churn.
        if (fresh.model_dump() != packet.model_dump()
                and decision_fingerprints(fresh, unit_ids=tuple(remaining), image_versions=()) != decision_fingerprints(
                    packet, unit_ids=tuple(remaining), image_versions=())):
            raise ValueError("review_sources_changed")
        return route, policy, packet

    def _retain_corrections(self, bid, key, diagnostics):
        try:
            ref = _correction_ref(self.store, diagnostics)
            if ref is not None:
                _change(self.store, bid, self.clock(),
                    lambda state, conn: _pin_corrections(self.store, state, conn, key, ref))
        except (ValueError, OSError, sqlite3.Error):
            def interrupted(state, conn):
                if state["state"] != "cancelled":
                    state["state"] = "interrupted"
                state["steps"][key].update(state="interrupted", correction_storage_failed=True)
                state["errors"][key] = "review_diagnostic_write_failed"
            _change(self.store, bid, self.clock(), interrupted)
            raise ValueError("review_diagnostic_write_failed") from None

    async def _dispatch(self, bid, root, key, *, batch, unit_id, request, generation, validate=None):
        route, policy, _ = self._check(bid, root, unit_id=unit_id if request["stage"] == "comparison" else None)
        if "completion" in request and validate is None:
            raise ValueError("review_completion_validator_missing")
        estimate = review_payload_preflight(route, request=request)
        reservation = token_reservation(route, max_output_tokens=estimate["max_output_tokens"],
                                        claude_price_basis=policy.claude_price_basis)
        cap = dict(schema_version=1, approved=True, allow_unknown_cost=True,
            pair_sha256=estimate["pair_sha256"], request_sha256=estimate["request_sha256"],
            max_context_bytes=min(policy.max_input_bytes, route.receipt.limits.max_context_bytes),
            max_images=route.receipt.limits.max_images, max_image_bytes=min(policy.max_image_bytes, route.receipt.limits.max_image_bytes),
            max_output_bytes=route.receipt.limits.max_output_bytes,
            max_output_tokens=route.receipt.limits.max_output_tokens,
            max_budget_usd=route.receipt.limits.max_budget_usd)
        def reserve(state, conn):
            if state["state"] != "ready":
                raise ValueError("review_" + state["state"])
            require_token_ledger(state)
            _require_completion_capacity(state, policy, key)
            used = state["usage"]
            if (used["calls"] + 1 > policy.max_calls or used["input_bytes"] + estimate["context_bytes"] > policy.max_input_bytes
                    or used["image_bytes"] + estimate["image_bytes"] > policy.max_image_bytes):
                if any(not entry["accounted"] for entry in state["token_reservations"].values()):
                    raise BudgetContended()
                raise ValueError("review_batch_budget_exhausted")
            if batch["batch_id"] in state["token_reservations"]:
                raise ValueError("review_token_reservation_replay")
            used["calls"] += 1
            used["input_bytes"] += estimate["context_bytes"]
            used["image_bytes"] += estimate["image_bytes"]
            used["reserved_input_tokens"] += reservation.input_tokens
            used["reserved_output_tokens"] += reservation.output_tokens
            used["unknown_cost_calls"] += 1
            used["cost_usd"] = None
            state["token_reservations"][batch["batch_id"]] = dict(
                reservation=reservation.model_dump(mode="json"), input_tokens=None, output_tokens=None, accounted=False,
                batch_charge=dict(calls=1, input_bytes=estimate['context_bytes'], image_bytes=estimate['image_bytes']))
            previous = state["steps"].get(key, {})
            state["steps"][key] = dict(state="dispatching", batch_id=batch["batch_id"], unit_id=unit_id,
                attempt=previous.get("attempt", 0) + 1, attempts=[*previous.get("attempts", []), batch["batch_id"]],
                request_sha256=estimate["request_sha256"], dispatch_started=False)
            if "completion_rounds" in previous:
                state["steps"][key]["completion_rounds"] = previous["completion_rounds"]
            for field in ("transport", "transport_archive"):
                if field in previous:
                    state["steps"][key][field] = previous[field]
        await self._wait_for_budget(bid, key, lambda: _change(self.store, bid, self.clock(), reserve))
        dispatch = self.store.claim_dispatch(batch["batch_id"], unit_id, expected_state="queued", parent_batch_id=bid)
        if dispatch is None:
            def unclaimed(state, conn):
                state["steps"][key]["state"] = "retry_authorized"
                used = state["usage"]
                used["calls"] -= 1
                used["input_bytes"] -= estimate["context_bytes"]
                used["image_bytes"] -= estimate["image_bytes"]
                used["reserved_input_tokens"] -= reservation.input_tokens
                used["reserved_output_tokens"] -= reservation.output_tokens
                used["unknown_cost_calls"] -= 1
                used["cost_usd"] = used["known_cost_usd"] if used["calls"] and not used["unknown_cost_calls"] else None
                del state["token_reservations"][batch["batch_id"]]
            _change(self.store, bid, self.clock(), unclaimed)
            raise ValueError("review_dispatch_already_claimed")
        try:
            response = await self._transport_attempts(bid, root, key, route, request, cap)
        except TransportRejected as exc:
            self._transport_pending(bid, key, batch, unit_id, dispatch, generation, exc.category, exc.failure)
            raise
        except (Exception, asyncio.CancelledError) as exc:
            from src.sa.article_review_transport_archive import ArchiveError
            if execution_state(self.store, bid)["steps"][key].get("dispatch_started") is False:
                record_stage(self.store, batch, unit_id, dispatch, value={"failure": "not_dispatched"},
                    generation=generation, usage=dict(schema_version=1, input_tokens=0, output_tokens=0), state="interrupted")
                def unsent(state, conn):
                    entry = state["token_reservations"][batch["batch_id"]]
                    _account_observed_usage(state, batch["batch_id"], ReviewUsage(
                        input_tokens=0, output_tokens=0, image_tokens=0, cost_usd=0.0))
                    for field, amount in entry["batch_charge"].items():
                        state["usage"][field] -= amount
                    entry.update(batch_charge_refunded=True, transport_rejected=True, not_dispatched=True)
                    state["steps"][key].update(state="retry_authorized", failure_domain="operational")
                _change(self.store, bid, self.clock(), unsent)
                from src.sa.article_review_governor import GovernorStopped, GovernorDeadlineExceeded
                if isinstance(exc, (GovernorStopped, GovernorDeadlineExceeded)):
                    status = execution_state(self.store, bid)["state"]
                    raise ValueError("review_" + status if status != "ready" else "review_" + exc.code) from None
                raise
            if isinstance(exc, asyncio.CancelledError) and getattr(exc, "transport_rejection", None):
                self._transport_pending(bid, key, batch, unit_id, dispatch, generation,
                    exc.transport_rejection_category, exc.transport_rejection)
                raise
            failure = failure_dict(classify_failure(exc)) if not isinstance(exc, asyncio.CancelledError) else None
            diagnostics = _separate_corrections(failure)
            reported = ((failure or {}).get("diagnostics") or {}).get("usage") or {}
            observed = ReviewUsage(**{name: reported.get(name) for name in ReviewUsage.model_fields})
            usage = dict(schema_version=1, input_tokens=observed.input_tokens, output_tokens=observed.output_tokens)
            def unknown(state, conn):
                _account_observed_usage(state, batch["batch_id"], observed)
                state["steps"][key]["state"] = "interrupted"
                state["steps"][key]["failure_domain"] = ("response" if failure and failure["kind"] in
                    {"response_structure", "response_validation"} else "operational")
                if failure is not None:
                    state["steps"][key]["failure"] = failure
                if state["state"] != "cancelled":
                    state["state"] = "interrupted"
            _change(self.store, bid, self.clock(), unknown)
            record_stage(self.store, batch, unit_id, dispatch, value={"failure": "dispatch_outcome_unknown"},
                generation=generation, usage=usage, state="interrupted")
            self._retain_corrections(bid, key, diagnostics)
            if isinstance(exc, asyncio.CancelledError):
                raise
            if isinstance(exc, ArchiveError):
                raise ReviewUnavailable("review_transport_archive_failed", failure=failure) from None
            raise ReviewUnavailable("review_uncertain_dispatch", failure=failure) from None
        def account(state, conn):
            from src.sa.article_review_failure_view import failure_category
            _account_observed_usage(state, batch["batch_id"], response.usage)
            state["steps"][key]["response_failure_category"] = failure_category(
                response.failure, diagnostics=response.diagnostics)
        if "completion" in request:
            error, feedback = _completion_outcome(response, validate)
            try:
                self._retain_completion_round(bid, key, batch, request, response, feedback,
                    validated=error is None, request_sha256=estimate["request_sha256"])
            except (ValueError, OSError, sqlite3.Error):
                def storage_failed(state, conn):
                    account(state, conn)
                    if state["state"] != "cancelled":
                        state["state"] = "interrupted"
                    state["steps"][key]["state"] = "interrupted"
                _change(self.store, bid, self.clock(), storage_failed)
                raise ValueError("review_completion_storage_failed") from None
        else:
            _change(self.store, bid, self.clock(), account)
        # The answer and usage are durable before optional diagnostics.
        try:
            self._retain_corrections(bid, key, response.diagnostics)
        except ValueError:
            record_stage(self.store, batch, unit_id, dispatch, value={"failure": "diagnostic_write_failed"},
                generation=generation, usage=dict(schema_version=1, input_tokens=response.usage.input_tokens,
                output_tokens=response.usage.output_tokens), state="interrupted")
            raise
        return response, dispatch

    def _transport_pending(self, bid, key, batch, unit_id, dispatch, generation, category, failure):
        reason = {"rate": "rate_limited", "overload": "overloaded", "quota": "quota_rejected"}[category]
        record_stage(self.store, batch, unit_id, dispatch, value={"failure": reason},
            generation=generation, usage=dict(schema_version=1, input_tokens=0, output_tokens=0), state="failed")
        def rejected(state, conn):
            _mark_transport_pending(state, key, category, failure)
        _change(self.store, bid, self.clock(), rejected)

    async def _transport_attempts(self, bid, root, key, route, request, cap):
        from src.sa.article_review_transport import _selected_secrets
        from src.sa.article_review_transport_journal import AttemptJournal
        from src.sa.article_review_io import durable

        def current():
            return execution_state(self.store, bid)["steps"][key]

        stage = await durable(current)
        identity = dict(batch_id=stage["batch_id"], unit_id=stage["unit_id"],
            request_sha256=stage["request_sha256"], round=request.get("completion", {}).get("round", 0))
        journal = None
        archive_head = stage.get("transport_archive")

        def publish(descriptor, segments=()):
            nonlocal archive_head
            previous = archive_head
            refs = [ObjectRef(**ref) for ref in segments]
            record = _blob(self.store, descriptor, "output")
            refs.append(record)
            self.store.prepare_objects(tuple(ref.model_dump(mode="json") for ref in refs))
            def pin(state, conn):
                step = state["steps"][key]
                if step["batch_id"] != identity["batch_id"] or step.get("transport_archive") != previous:
                    raise ValueError("review_transport_archive_order")
                self.store.pin(conn, owner_type="batch", owner_id=identity["batch_id"],
                               digests=tuple(ref.digest for ref in refs))
                step["transport_archive"] = record.digest
                execution_storage.queue_cleanup(conn, batch_id=bid, stage_key=key,
                    descriptor=descriptor, head=record.digest, now=_time(self.clock()))
            _change(self.store, bid, self.clock(), pin)
            archive_head = record.digest

        def emit(event, data):
            nonlocal journal
            if event["kind"] == "attempt_start":
                if journal is not None:
                    raise ValueError("review_transport_archive_order")
                journal = AttemptJournal(self.assets, identity, archive_head)
            if journal is None:
                raise ValueError("review_transport_archive_order")
            journal.append(event, data, _time(self.clock()))
            if event["kind"] == "attempt_start":
                publish(journal.descriptor())
            elif event["kind"] == "attempt_end":
                segments = journal.seal_segments()
                publish(journal.descriptor(segments=segments), segments)
                journal.close()
                journal = None
                _cleanup_transport_spool(self.store, archive_head, batch_id=bid)

        def save_counts(counts):
            def save(state, conn):
                state["steps"][key].update(transport=counts)
                if counts.get("capacity") is not None:
                    state.setdefault("scheduler", {})["observed_account_capacity"] = counts["capacity"]
            _change(self.store, bid, self.clock(), save)

        policy = read_batch_policy(root)
        governor = await durable(self._governor, bid, route, policy)

        async def invoke():
            scope = (batch_request_scope(route, request, allow_unchecked_model=True)
                     if policy.allow_unchecked_model and route.can_confirm_without_probe else nullcontext(route))
            with scope as approved:
                return await run_review_transport(route=approved, request=request, ceiling=cap,
                    transport=self.transport, test_only=self.test_only)

        def stopped():
            return self._stopped(bid)

        def sent():
            from src.sa.article_review_governor import GovernorStopped

            def mark(state, conn):
                # Source checking and the dispatch intent are separate awaited
                # operations. A stop can arrive between them.
                if state["state"] != "ready":
                    raise GovernorStopped()
                state["steps"][key].update(dispatch_started=True)
            _change(self.store, bid, self.clock(), mark)

        try:
            secrets = await durable(_selected_secrets, route)
            counts = dict((await durable(current)).get("transport", empty_counts()))
            return await run_attempts(invoke=invoke, request=request, secrets=secrets,
                emit=emit, counts=counts, save_counts=save_counts,
                check=lambda: self._check(bid, root), governor=governor,
                stop=stopped, retry_enabled=policy.transport_retry_enabled, on_dispatch=sent)
        finally:
            if journal is not None:
                await durable(journal.close)

    def _retain_completion_round(self, bid, key, batch, request, response, feedback, *, validated, request_sha256):
        """Keep large answer bodies separate from bounded checkpoints and metadata."""
        from src.sa.article_review_failure_view import failure_category
        refs = []
        bodies = {}
        for name in ("visible_output", "raw_json"):
            value = getattr(response, name)
            if value is not None:
                ref = ObjectRef(digest=self.assets.put_blob(value.encode("utf-8")), kind="output")
                refs.append(ref)
                bodies[name] = ref.model_dump(mode="json")
        changes = None
        if request["stage"] == "comparison" and request["completion"]["round"]:
            from src.sa.article_review_answer_changes import comparison_changes

            previous = execution_state(self.store, bid)["steps"][key]["completion_rounds"][-1]
            _, prior_response, _ = self._retained_completion(bid, previous)
            changes = comparison_changes(prior_response.raw_json, response.raw_json)
        record = dict(schema_version=1, completion=request["completion"], batch_id=batch["batch_id"],
            unit_id=execution_state(self.store, bid)["steps"][key]["unit_id"],
            request_sha256=request_sha256, status="validated" if validated else "failed",
            response=response.model_dump(mode="json", exclude={"visible_output", "raw_json"}),
            bodies=bodies, feedback=feedback.model_dump(mode="json") if feedback else None,
            decision_changes=changes)
        retained = _blob(self.store, record, "output")
        refs.append(retained)
        self.store.prepare_objects(tuple(r.model_dump(mode="json") for r in refs))
        def pin(state, conn):
            step = state["steps"][key]
            rows = step.setdefault("completion_rounds", [])
            if (len(rows) != request["completion"]["round"] or step["batch_id"] != batch["batch_id"]
                    or step["request_sha256"] != request_sha256):
                raise ValueError("review_completion_history_invalid")
            self.store.pin(conn, owner_type="batch", owner_id=batch["batch_id"],
                           digests=tuple(r.digest for r in refs))
            rows.append(dict(round=len(rows), sha256=retained.digest, status=record["status"], batch_id=batch["batch_id"],
                request_sha256=request_sha256))
            step["response_failure_category"] = (None if validated else
                failure_category(response.failure, diagnostics=response.diagnostics))
            _account_observed_usage(state, batch["batch_id"], response.usage)
        _change(self.store, bid, self.clock(), pin)
        return retained, tuple(refs), request_sha256

    def _resume_completion(self, bid, root, key, original, validate):
        from src.sa.article_review_completion import CompletionFeedback, completion_feedback, repair_request
        from src.sa.article_review_route import retained_payload_preflight

        rows = execution_state(self.store, bid)["steps"].get(key, {}).get("completion_rounds", [])
        request, latest_refs = original, ()
        if len(rows) > original["completion"]["max_repairs"] + 1:
            raise ValueError("review_completion_exhausted")
        route = self._route(bid, root)
        for index, entry in enumerate(rows):
            record, response, refs = self._retained_completion(bid, entry)
            request = {**request, "generation": {**request["generation"], "sdk_version": response.provenance.sdk_version}}
            if (entry["round"] != index or entry["status"] != record["status"]
                    or record["completion"] != request["completion"]
                    or record["request_sha256"] != entry["request_sha256"]
                    or retained_payload_preflight(route, request=request, provenance=response.provenance)
                        ["request_sha256"] != entry["request_sha256"]):
                raise ValueError("review_completion_history_invalid")
            error = None
            if response.status == "completed":
                try:
                    validate(response.raw_value)
                except ValueError as exc:
                    error = exc
            if record["status"] == "validated":
                if (index != len(rows) - 1 or response.status != "completed"
                        or error is not None or record["feedback"] is not None):
                    raise ValueError("review_completion_history_invalid")
                self._reopen_retained_journal(record)
                return request, tuple(refs), (response, record)
            feedback = completion_feedback(response, error)
            retained_feedback = (CompletionFeedback.model_validate_json(_bytes(record["feedback"]))
                                 if record["feedback"] is not None else None)
            if feedback != retained_feedback or response.status == "completed" and error is None:
                raise ValueError("review_completion_history_invalid")
            self._reopen_retained_journal(record)
            retained_batch, unit, _ = self.store._unit_context(record["batch_id"], record["unit_id"])
            record_stage(self.store, self.store._batch(retained_batch), record["unit_id"], unit["dispatch_id"],
                value=dict(failure="answer_not_validated", completion_round_sha256=entry["sha256"]),
                generation=request["generation"], usage=dict(schema_version=1,
                    input_tokens=response.usage.input_tokens, output_tokens=response.usage.output_tokens), state="failed")
            if feedback is None or index >= original["completion"]["max_repairs"]:
                stop = "non_content" if feedback is None else "exhausted"
                _change(self.store, bid, self.clock(), lambda s, c: s["steps"][key].update(
                    state="failed", completion_stop=stop))
                raise ValueError("review_completion_" + stop)
            request = repair_request(original, previous_request=request,
                previous_request_sha256=entry["request_sha256"], response=response, feedback=feedback)
            latest_refs = tuple(refs)
        return request, latest_refs, None

    def _retained_completion(self, bid, entry):
        from src.sa.article_review_completion import CompletionMeta, restore_response

        record = json.loads(self.assets.read_blob(entry["sha256"]))
        if (record["schema_version"] != 1 or record["batch_id"] != entry["batch_id"]
                or record["status"] not in {"validated", "failed"}
                or not set(record["bodies"]) <= {"visible_output", "raw_json"}):
            raise ValueError("review_completion_history_invalid")
        CompletionMeta.model_validate(record["completion"])
        _, unit, frozen = self.store._unit_context(record["batch_id"], record["unit_id"])
        source = json.loads(self.assets.read_blob(frozen.input.digest))
        settled = execution_state(self.store, bid)["token_reservations"].get(record["batch_id"], {})
        if source.get("parent_batch_id") != bid or not unit["dispatch_id"] or not settled.get("accounted"):
            raise ValueError("review_completion_history_invalid")
        refs, response = [], dict(record["response"], raw_json=None, visible_output=None)
        for name in ("visible_output", "raw_json"):
            if name in record["bodies"]:
                ref = ObjectRef(**record["bodies"][name])
                if ref.kind != "output":
                    raise ValueError("review_completion_history_invalid")
                refs.append(ref)
                response[name] = self.assets.read_blob(ref.digest).decode("utf-8")
        refs.append(ObjectRef(digest=entry["sha256"], kind="output"))
        with self.store._connection() as conn:
            self.store._require_readonly_refs(conn, "batch", entry["batch_id"], {ref.digest: ref for ref in refs})
        response = restore_response(response)
        if any(settled[name] != getattr(response.usage, name) for name in ("input_tokens", "output_tokens")):
            raise ValueError("review_completion_history_invalid")
        return record, response, tuple(refs)

    def _reopen_retained_journal(self, record):
        # Startup can mark an unfinalized journal interrupted. Only a pinned,
        # already-accounted and revalidated terminal response reaches this path.
        with self.store._connection(write=True) as conn:
            conn.execute("UPDATE sa_article_review_units SET state='running' "
                "WHERE batch_id=? AND unit_id=? AND state='interrupted' AND result_sha256 IS NULL",
                (record["batch_id"], record["unit_id"]))

    def _next_completion_stage(self, bid, key, batch, unit_id, stage, refs):
        _, _, frozen = self.store._unit_context(batch["batch_id"], unit_id)
        value = json.loads(self.assets.read_blob(frozen.input.digest))
        if "generation" in value:
            value["generation"] = _route_generation(self._route(bid, load_batch_input(self.store, bid)), stage)
        state = execution_state(self.store, bid)
        dependencies = {ref.digest: ref for ref in (*frozen.dependencies, *refs)}
        batch, _ = create_stage(self.store, root_batch_id=bid, unit_id=unit_id,
            stage=stage, value=value, dependencies=tuple(dependencies.values()),
            attempt=state["steps"][key]["attempt"] + 1, now=self.clock())
        return batch

    async def _complete_stage(self, bid, root, key, *, batch, unit_id, request, generation, validate):
        from src.sa.article_review_completion import CompletionFeedback, initial_request, repair_request

        _, policy, _ = self._check(bid, root)
        if policy.completion is None:
            response, dispatch = await self._dispatch(bid, root, key, batch=batch, unit_id=unit_id,
                request=request, generation=generation)
            return response, dispatch, batch
        original = initial_request(request, policy.completion)
        request, retained_refs, terminal = self._resume_completion(bid, root, key, original, validate)
        if terminal is not None:
            response, record = terminal
            retained_batch, unit, _ = self.store._unit_context(record["batch_id"], record["unit_id"])
            _change(self.store, bid, self.clock(), lambda s, c: s["steps"][key].update(completion_stop="validated"))
            return response, unit["dispatch_id"], self.store._batch(retained_batch)
        if retained_refs:
            batch = self._next_completion_stage(bid, key, batch, unit_id, request["stage"], retained_refs)
        while True:
            response, dispatch = await self._dispatch(bid, root, key, batch=batch, unit_id=unit_id,
                request=request, generation=generation, validate=validate)
            entry = execution_state(self.store, bid)["steps"][key]["completion_rounds"][-1]
            record, response, refs = self._retained_completion(bid, entry)
            feedback = (CompletionFeedback.model_validate_json(_bytes(record["feedback"]))
                        if record["feedback"] is not None else None)
            request_sha = record["request_sha256"]
            if record["status"] == "validated":
                _change(self.store, bid, self.clock(), lambda s, c: s["steps"][key].update(
                    completion_stop="validated"))
                return response, dispatch, batch
            usage = dict(schema_version=1, input_tokens=response.usage.input_tokens,
                         output_tokens=response.usage.output_tokens)
            record_stage(self.store, batch, unit_id, dispatch,
                value=dict(failure="answer_not_validated", completion_round_sha256=entry["sha256"]),
                generation=generation, usage=usage, state="failed")
            stop = ("non_content" if feedback is None else
                    "exhausted" if request["completion"]["round"] >= policy.completion.max_repairs else None)
            _change(self.store, bid, self.clock(), lambda s, c: s["steps"][key].update(
                state="failed" if stop is not None else "completion_pending", completion_stop=stop))
            if stop is not None:
                raise ValueError("review_completion_" + stop)
            self._check(bid, root)
            request = repair_request(original, previous_request=request, previous_request_sha256=request_sha,
                                     response=response, feedback=feedback)
            # Each replacement has its own immutable child journal and budget
            # reservation. Earlier output objects remain in the dependency chain.
            batch = self._next_completion_stage(bid, key, batch, unit_id, request["stage"], refs)

    async def _prepare_images(self, bid, article, policy):
        from src.sa.article_review_images import MAX_ARTICLE_BYTES
        from src.sa.article_review_image_worker import image_job_seconds
        capacity = []
        def reserve(state, conn):
            remaining = policy.max_image_bytes - state["usage"]["image_download_bytes"]
            if state["state"] != "ready":
                raise ValueError("review_" + state["state"])
            wanted = min(policy.max_image_bytes, MAX_ARTICLE_BYTES) if article.images else 0
            pending = state.setdefault("image_pending", {})
            if remaining < wanted and pending:
                raise BudgetContended()
            if remaining <= 0 and wanted:
                raise ValueError("review_image_budget_exhausted")
            capacity.append(min(remaining, wanted))
            state["usage"]["image_download_bytes"] += capacity[0]
            if wanted:
                pending[article.article_id] = capacity[0]
        await self._wait_for_budget(bid, "dossier:" + article.article_id,
            lambda: _change(self.store, bid, self.clock(), reserve))
        auth = dict(profile_id=self.store.identity.profile_id, batch_id=bid, article_id=article.article_id,
            input_sha256=hashlib.sha256(article.model_dump_json().encode()).hexdigest(), operation="fresh",
            max_bytes=max(1, capacity[0]))
        try:
            from src.sa.article_review_io import image_section
            state = execution_state(self.store, bid)
            if state["state"] != "ready":
                raise WorkStopped()
            publisher = _image_publisher.get()
            if publisher is None:
                raise ValueError("review_image_publisher_missing")
            seconds = image_job_seconds(len(article.images))
            def prepare():
                now = self.clock()
                return self.image_preparer(article, authorization={**auth, "expires_at": now + timedelta(seconds=seconds)},
                                           assets=publisher, now=now)
            if inspect.iscoroutinefunction(self.image_preparer):
                images = await prepare()
            else:
                # Retain the single-threaded boundary for legacy synchronous
                # preparers; product composition installs the fresh-process path.
                async with image_section():
                    images = prepare()
                if inspect.isawaitable(images):
                    images = await images
        except ReviewAssetError as exc:
            raise ImagePublicationInterrupted(str(exc)) from exc
        except (OSError, TimeoutError):
            raise ValueError("review_image_acquisition_failed") from None
        finally:
            _change(self.store, bid, self.clock(), lambda s, c: s.get("image_pending", {}).pop(article.article_id, None),
                    checkpoint_only=True)
        actual = sum(image.compressed_bytes for image in images.images)
        if actual > capacity[0]:
            raise ValueError("review_image_budget_exceeded")
        if images.complete:
            _change(self.store, bid, self.clock(), lambda s, c: s["usage"].update(
                image_download_bytes=s["usage"]["image_download_bytes"] - capacity[0] + actual))
        return images

    async def _article_work(self, batch_id, root, route, policy, packet, article, dossiers, refs, closures):
        generation = _route_generation(route, "dossier")
        key = "dossier:" + article.article_id
        state = execution_state(self.store, batch_id)
        if state["state"] != "ready":
            return
        step = state["steps"].get(key, {})
        if step.get("state") == "validated":
            retained, dossiers[article.article_id] = self._retained_dossier(step, article, generation)
            refs[article.article_id] = _blob(self.store, dossiers[article.article_id].model_dump(mode="json"), "dossier")
            closures[article.article_id] = tuple(ObjectRef(**r) for r in retained["dependencies"])
            if dossiers[article.article_id].provenance.generation.get("sdk_version") != generation.get("sdk_version"):
                _change(self.store, batch_id, self.clock(), lambda value, conn: value["steps"][key].update(
                    reuse=reuse_info(dossiers[article.article_id].provenance.generation, generation, step["output_sha256"])))
            return
        hit = cached_dossier(self.store, article, generation)
        if hit:
            cached, dossiers[article.article_id] = hit
            refs[article.article_id] = _blob(self.store, dossiers[article.article_id].model_dump(mode="json"), "dossier")
            closures[article.article_id] = tuple(ObjectRef(**r) for r in cached["dependencies"])
            _change(self.store, batch_id, self.clock(), lambda state, conn: state["steps"].update({
                key: dict(state="reused", output_sha256=cached["output_sha256"],
                          cache_key=dossiers[article.article_id].complete_cache_key,
                          reuse=reuse_info(dossiers[article.article_id].provenance.generation,
                                           generation, cached["output_sha256"]))}))
            return
        if step.get("state") == "failed":
            return
        try:
            self._check(batch_id, root)
            retained_completion = (step.get("state") in {"completion_pending", "completion_retained"}
                or step.get("state") == "retry_authorized" and step.get("completion_rounds"))
            if step.get("state") != "completion_retained":
                self._require_capacity(batch_id, policy, key)
            reuse_images = retained_completion or (step.get('state') == 'retry_authorized'
                and state['token_reservations'].get(step.get('batch_id'), {}).get('transport_rejected'))
            if reuse_images:
                from src.sa.article_review_images import ImagePreparation
                retained_batch, _, frozen = self.store._unit_context(step["batch_id"], step["unit_id"])
                value = json.loads(self.assets.read_blob(frozen.input.digest))
                if (value["article"] != article.model_dump(mode="json")
                        or reuse_generation(value["generation"]) != reuse_generation(generation)):
                    raise ValueError("review_completion_source_changed")
                images = ImagePreparation.model_validate_json(_bytes(value["images"]))
            else:
                images = await self._prepare_images(batch_id, article, policy)
            request = build_dossier_request(article, images, assets=self.assets, generation=generation)
            uid = hashlib.sha256(key.encode()).hexdigest()
            deps = tuple(ObjectRef(digest=sha, kind=kind) for img in images.images if img.failure_code is None
                         for sha, kind in ((img.blob_sha256, "image"), (img.decoded_pixel_sha256, "image")))
            if retained_completion:
                batch = self.store._batch(retained_batch)
            else:
                batch, _ = create_stage(self.store, root_batch_id=batch_id, unit_id=uid, stage="dossier",
                    value=dict(operation="read_article", parent_batch_id=batch_id, article=article.model_dump(mode="json"),
                               images=images.model_dump(mode="json"), generation=generation), dependencies=deps,
                    attempt=step.get("attempt", 0) + 1, now=self.clock())
            response, dispatch, batch = await self._complete_stage(batch_id, root, key,
                batch=batch, unit_id=uid, request=request, generation=generation,
                validate=lambda raw: validate_dossier(raw, article=article, images=images, generation=generation))
            generation = {**generation, "sdk_version": response.provenance.sdk_version}
            usage = dict(schema_version=1, input_tokens=response.usage.input_tokens, output_tokens=response.usage.output_tokens)
            try:
                if response.status != "completed":
                    raise ValueError("review_result_incomplete")
                dossier = validate_dossier(response.raw_value, article=article, images=images, generation=generation)
            except ValueError:
                record_stage(self.store, batch, uid, dispatch, value={"failure": "dossier_not_validated"},
                    generation=generation, usage=usage, state="failed")
                raise ValueError("review_dossier_not_validated") from None
            output, record = record_stage(self.store, batch, uid, dispatch,
                value=dict(schema_version=1, dossier=dossier.model_dump(mode="json")),
                generation=generation, usage=usage, state="validated")
            cached = DossierRecord(**self.store.identity.model_dump(), article_id=article.article_id,
                source_version_sha256=dossier.source_version_sha256, output_sha256=output,
                dependencies=record.dependencies, provenance=record.provenance, usage=UsageRecord(**usage))
            if dossier.complete_cache_key is not None:
                self.store.save_dossier(dossier.complete_cache_key, cached.model_dump(mode="json"),
                    pins=tuple(r.digest for r in record.dependencies), now=self.clock())
            dossiers[article.article_id] = dossier
            refs[article.article_id] = _blob(self.store, dossier.model_dump(mode="json"), "dossier")
            closures[article.article_id] = record.dependencies
            def validated(state, conn):
                state["steps"][key].update(state="validated", output_sha256=output,
                    evidence_mode=dossier.evidence_mode,
                    model_gap_count=sum(g.startswith("model:") for g in dossier.coverage.gaps))
                if generation["sdk_version"] != route.provenance.sdk_version:
                    state["steps"][key]["reuse"] = reuse_info(generation, _route_generation(route, "dossier"), output)
                state["errors"].pop(key, None)
            _change(self.store, batch_id, self.clock(), validated)
        except ImagePublicationInterrupted as exc:
            def interrupt(state, conn):
                if state["state"] != "cancelled":
                    state["state"] = "interrupted"
                state["errors"][key] = str(exc)
                state["errors"]["execution"] = str(exc)
                state["steps"].setdefault(key, {}).update(state="preparation_pending", failure_domain="operational")
            _change(self.store, batch_id, self.clock(), interrupt, checkpoint_only=True)
        except ValueError as exc:
            self._failure(batch_id, key, exc)

    async def _comparison_work(self, batch_id, root, route, policy, packet, uid, dossiers, refs, closures):
        state = execution_state(self.store, batch_id)
        if state["state"] != "ready":
            return
        key = "comparison:" + uid
        step = state["steps"].get(key, {})
        generation = _route_generation(route, "comparison")
        if step.get("state") in {"applied", "suggested", "validated"}:
            unit = self.store.get_unit(step["batch_id"], step["unit_id"])
            record = self.store.get_result(unit["dispatch_id"])
            if record is None or record["output_sha256"] != step["output_sha256"]:
                raise ValueError("review_retained_comparison_invalid")
            source = record["provenance"]
            if source.get("sdk_version") != generation.get("sdk_version"):
                _change(self.store, batch_id, self.clock(), lambda value, conn: value["steps"][key].update(
                    reuse=reuse_info(source, generation, step["output_sha256"])))
            return
        if step.get("state") == "failed":
            return
        _, articles = _project(packet, uid)
        if any(a.article_id not in dossiers for a in articles):
            self._failure(batch_id, key, ValueError("review_candidate_incomplete"))
            return
        selected = tuple(dossiers[a.article_id] for a in articles)
        try:
            from src.sa.article_relationship_owner import ReviewApplyInput
            frozen = ReviewApplyInput(operation="apply_relationships", packet=packet, unit_id=uid,
                dossier_digests=tuple(refs[a.article_id].digest for a in articles), allow_additions=True,
                allow_corrections=policy.correction_enabled, selected_stock_link_ids=policy.selected_link_ids,
                selected_background_relation_ids=policy.selected_background_relation_ids, expected_before=policy.before_images,
                parent_batch_id=batch_id)
            hit = cached_comparison(self.store, packet=packet, unit_id=uid, dossiers=selected, generation=generation)
            if hit is not None:
                self._check(batch_id, root, unit_id=uid)
                entry, decision, cached_refs = hit
                dependencies = {ref.digest: ref for ref in (*cached_refs,
                    *(ref for a in articles for ref in (refs[a.article_id], *closures[a.article_id])))}
                attempt = step.get("attempt", 0) + 1
                batch, _ = create_stage(self.store, root_batch_id=batch_id, unit_id=uid, stage="comparison",
                    value=frozen.model_dump(mode="json"), dependencies=tuple(dependencies.values()),
                    attempt=attempt, now=self.clock())
                def pending(value, conn):
                    if value["state"] != "ready":
                        raise ValueError("review_" + value["state"])
                    value["steps"][key] = dict(state="reuse_pending", batch_id=batch["batch_id"], unit_id=uid,
                        attempt=attempt, local_reuse=True,
                        reuse=reuse_info(entry.generation, generation, entry.record.output_sha256))
                _change(self.store, batch_id, self.clock(), pending)
                dispatch = self.store.claim_dispatch(batch["batch_id"], uid, expected_state="queued", parent_batch_id=batch_id)
                if dispatch is None:
                    raise ValueError("review_dispatch_not_claimed")
                output, _ = record_stage(self.store, batch, uid, dispatch, value=decision.model_dump(mode="json"),
                    generation=entry.generation, usage=dict(schema_version=1, input_tokens=0, output_tokens=0), state="validated")
                _change(self.store, batch_id, self.clock(), lambda value, conn:
                    value["steps"][key].update(state="validated", output_sha256=output))
                try:
                    touch_comparison(self.store, entry, now=self.clock())
                except (ValueError, OSError, sqlite3.Error):
                    logging.getLogger(__name__).warning("review_comparison_cache_deferred batch_id=%s unit_id=%s", batch_id, uid)
                return
            if step.get("state") != "completion_retained":
                self._require_capacity(batch_id, policy, key)
            request = build_comparison_request(packet, unit_id=uid, dossiers=selected, assets=self.assets)
            request["generation"] = generation
            if (step.get("state") in {"completion_pending", "completion_retained"}
                    or step.get("state") == "retry_authorized" and step.get("completion_rounds")):
                retained_batch, _, previous = self.store._unit_context(step["batch_id"], uid)
                if json.loads(self.assets.read_blob(previous.input.digest)) != frozen.model_dump(mode="json"):
                    raise ValueError("review_completion_source_changed")
                batch = self.store._batch(retained_batch)
            else:
                batch, _ = create_stage(self.store, root_batch_id=batch_id, unit_id=uid, stage="comparison",
                    value=frozen.model_dump(mode="json"), dependencies=tuple(
                        ref for a in articles for ref in (refs[a.article_id], *closures[a.article_id])),
                    attempt=step.get("attempt", 0) + 1, now=self.clock())
            response, dispatch, batch = await self._complete_stage(batch_id, root, key,
                batch=batch, unit_id=uid, request=request, generation=generation,
                validate=lambda raw: validate_comparison(raw, packet=packet, unit_id=uid, dossiers=selected))
            source_generation = {**generation, "sdk_version": response.provenance.sdk_version}
            usage = dict(schema_version=1, input_tokens=response.usage.input_tokens, output_tokens=response.usage.output_tokens)
            try:
                if response.status != "completed":
                    raise ValueError("review_result_incomplete")
                decision = validate_comparison(response.raw_value, packet=packet, unit_id=uid, dossiers=selected)
            except ValueError:
                record_stage(self.store, batch, uid, dispatch, value={"failure": "comparison_not_validated"},
                    generation=generation, usage=usage, state="failed")
                raise ValueError("review_comparison_not_validated") from None
            output, record = record_stage(self.store, batch, uid, dispatch, value=decision.model_dump(mode="json"),
                generation=source_generation, usage=usage, state="validated")
            def validated(value, conn):
                value["steps"][key].update(state="validated", output_sha256=output)
                if source_generation["sdk_version"] != generation["sdk_version"]:
                    value["steps"][key]["reuse"] = reuse_info(source_generation, generation, output)
            _change(self.store, batch_id, self.clock(), validated)
            try:
                save_comparison(self.store, packet=packet, unit_id=uid, dossiers=selected, generation=source_generation,
                    raw=response.raw_value, record=record, now=self.clock())
            except (ValueError, OSError, sqlite3.Error):
                # A cache is not the authoritative completed result journal.
                logging.getLogger(__name__).warning("review_comparison_cache_deferred batch_id=%s unit_id=%s", batch_id, uid)
        except ValueError as exc:
            self._failure(batch_id, key, exc)

    async def _article_work_shared(self, bid, root, route, policy, packet, article, dossiers, refs, closures):
        from src.sa.article_review_governor import GovernorStopped
        key = _sha(_bytes([str(self.store.db_path), article.model_dump(mode="json"), reuse_generation(_route_generation(route, "dossier"))],
                          max_bytes=HOST_RECORD_BYTES))
        # Stable lock inodes cannot be unlinked while another process may hold
        # them. A bounded stripe pool trades rare serialization for fixed space;
        # the complete cache key is still checked by _article_work.
        bucket = format(int(key, 16) % DOSSIER_LOCK_BUCKETS, "02x")
        governor = AccountGovernor(self.admission_root / "dossier-leases-v2" / bucket, 1)
        try:
            async with governor.lease(stop=lambda: self._stopped(bid)):
                await self._article_work(bid, root, route, policy, packet, article, dossiers, refs, closures)
        except GovernorStopped:
            return

    def _stopped(self, bid):
        return execution_state(self.store, bid)["state"] != "ready"

    async def _run_dag(self, bid, root, route, policy, packet):
        dossiers, refs, closures = {}, {}, {}
        pending_a = list(packet.articles)
        pending_b = list(comparison_units(packet))
        dependencies = {uid: {a.article_id for a in _project(packet, uid)[1]} for uid in pending_b}
        capacity = policy.api_concurrency if route.provenance.adapter in API_CHANNELS else 1
        tasks, stage_keys, order, prefer_b = {}, {}, 0, True
        _change(self.store, bid, self.clock(), lambda state, conn: state.update(
            scheduler=dict(capacity=capacity, in_flight=0, queued_articles=len(pending_a),
                           queued_comparisons=len(pending_b), waiting_for_budget=0)))
        try:
            while pending_a or pending_b or tasks:
                while len(tasks) < capacity and not self._stopped(bid):
                    ready = [uid for uid in pending_b if dependencies[uid] <= dossiers.keys()]
                    # A single slot retains the existing serial order. With multiple
                    # slots, alternate newly ready B and A to avoid starving either.
                    use_b = bool(ready and (not pending_a or capacity > 1 and prefer_b))
                    if use_b:
                        uid = ready[0]
                        pending_b.remove(uid)
                        work = self._comparison_work(bid, root, route, policy, packet, uid, dossiers, refs, closures)
                        stage_key = "comparison:" + uid
                        prefer_b = False
                    elif pending_a:
                        article = pending_a.pop(0)
                        work = self._article_work_shared(bid, root, route, policy, packet, article, dossiers, refs, closures)
                        stage_key = "dossier:" + article.article_id
                        prefer_b = True
                    else:
                        break
                    order += 1
                    task = asyncio.create_task(work)
                    tasks[task], stage_keys[task] = order, stage_key
                _change(self.store, bid, self.clock(), lambda state, conn: state["scheduler"].update(
                    in_flight=len(tasks), queued_articles=len(pending_a), queued_comparisons=len(pending_b)),
                    checkpoint_only=True)
                if not tasks:
                    break
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                errors = []
                for task in sorted(done, key=tasks.get):
                    del tasks[task]
                    try:
                        task.result()
                    except WorkStopped:
                        pass
                    except Exception as exc:
                        errors.append((stage_keys[task], exc))
                if errors:
                    def interrupted(state, conn, keys):
                        if state["state"] != "cancelled":
                            state["state"] = "interrupted"
                        state["errors"]["execution"] = "review_executor_unexpected"
                        completed_states = {"validated", "reused", "applied", "suggested", "failed", "transport_pending"}
                        for key in keys:
                            step = state["steps"].get(key)
                            # The worker may fail after its result checkpoint
                            # committed. Do not make that durable result uncertain.
                            if step and step.get("state") in completed_states:
                                continue
                            if step and step.get("state") == "dispatching" and step.get("dispatch_started"):
                                step.update(state="interrupted", failure_domain="operational")
                            state["errors"][key] = "review_executor_unexpected"
                    _change(self.store, bid, self.clock(), lambda state, conn:
                        interrupted(state, conn, [key for key, _ in errors]))
                    # A local worker failure stops new sends, not already-sent
                    # requests. Explicit cancellation still cancels this gather.
                    remaining = tuple(tasks)
                    results = await asyncio.gather(*remaining, return_exceptions=True)
                    extra = [stage_keys[task] for task, result in zip(remaining, results)
                             if isinstance(result, Exception) and not isinstance(result, WorkStopped)]
                    if extra:
                        _change(self.store, bid, self.clock(), lambda state, conn: interrupted(state, conn, extra))
                    tasks.clear()
                    raise errors[0][1]
            if pending_b and not pending_a:
                def dependencies_pending(state, conn):
                    for uid in pending_b:
                        if not dependencies[uid] <= dossiers.keys():
                            key = "comparison:" + uid
                            step = state["steps"].setdefault(key, {})
                            if step.get("state") not in {"applied", "suggested", "validated", "failed"}:
                                step.update(state="dependency_pending", failure_domain="dependency")
                                state["errors"][key] = "review_candidate_incomplete"
                _change(self.store, bid, self.clock(), dependencies_pending, checkpoint_only=True)
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            _change(self.store, bid, self.clock(), lambda state, conn: state["scheduler"].update(in_flight=0),
                    checkpoint_only=True)

    async def run(self, batch_id):
        root = load_batch_input(self.store, batch_id)
        old = execution_state(self.store, batch_id)
        if old and (old["running"] or old["state"] != "ready"):
            return old
        # Never create an execution checkpoint from a retired spending authorization.
        read_batch_policy(root)
        try:
            route, policy, packet = self._check(batch_id, root)
        except ValueError as exc:
            failure = failure_dict(classify_failure(exc, phase="local_admission"))
            return _change(self.store, batch_id, self.clock(), lambda s, c: s.update(state="deferred", failure=failure))
        run_token = uuid4().hex
        claimed_at = self.clock()
        def claim(state, conn):
            if state["running"] or state["state"] != "ready":
                raise ValueError("review_executor_busy")
            if not execution_storage.installed(conn):
                raise ValueError("review_execution_schema_required")
            state.setdefault("first_run_at", state.get("started_at") if state.get("generation") else _time(claimed_at))
            state.pop("run_ended_at", None)
            state.update(running=True, pid=os.getpid(), process_identity=process_identity(self.instance_nonce),
                         generation=state.get("generation", 0) + 1, run_token=run_token)
        _change(self.store, batch_id, claimed_at, claim)
        with execution_storage.run_owner(self.store.db_path, batch_id, run_token):
            publisher_token = None
            try:
                publisher_token = _image_publisher.set(self.assets.publication_owner())
                await self._run_dag(batch_id, root, route, policy, packet)
                self._apply_ready(batch_id, root, policy)
            except WorkStopped:
                pass
            except BaseException as exc:
                def interrupted(state, conn):
                    if state["state"] != "cancelled":
                        state["state"] = "interrupted"
                    state["errors"]["execution"] = (
                        "review_executor_cancelled" if isinstance(exc, asyncio.CancelledError)
                        else "review_executor_unexpected")
                _change(self.store, batch_id, self.clock(), interrupted, checkpoint_only=True)
                raise
            finally:
                if publisher_token is not None:
                    _image_publisher.reset(publisher_token)
                ended = self.clock()
                def finish(state, conn):
                    state.update(running=False, pid=None, process_identity=None, run_ended_at=_time(ended))
                    if state["state"] == "draining":
                        state["state"] = "stopped"
                    if state["state"] == "ready":
                        unfinished = any(state["steps"].get("comparison:" + uid, {}).get("state")
                            not in {"applied", "suggested", "failed", "dependency_pending"} for uid in comparison_units(packet))
                        unfinished |= any(s["state"] in {"dispatching", "interrupted"} for s in state["steps"].values())
                        if unfinished:
                            state["errors"]["execution"] = "review_execution_incomplete"
                        state["state"] = "interrupted" if unfinished else "completed_with_exceptions" if state["errors"] else "completed"
                final = _change(self.store, batch_id, ended, finish, checkpoint_only=True)
        return final

    def _failure(self, bid, key, exc):
        # Persist bounded owner reason codes, never provider responses or secrets.
        code = str(exc)
        if not code.startswith("review_") and not code.startswith("relationship_"):
            code = "review_unit_invalid"
        failure = failure_dict(classify_failure(exc, phase=failure_for_code(code).kind))
        diagnostics = _separate_corrections(failure)
        def change(state, conn):
            if code == "review_" + state["state"] and state["state"] != "ready":
                return
            state["errors"][key] = code[:160]
            if code == "review_completion_call_limit":
                state["steps"].setdefault(key, {})["completion_stop"] = "call_limit"
            if failure is not None:
                state["steps"].setdefault(key, {})["failure"] = failure
            if state["state"] == "ready":
                state["steps"].setdefault(key, {})["state"] = "failed"
        state = _change(self.store, bid, self.clock(), change)
        if (diagnostics and diagnostics.get("corrections")
                and not state["steps"][key].get("correction_storage_failed")):
            self._retain_corrections(bid, key, diagnostics)
