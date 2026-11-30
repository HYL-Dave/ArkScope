"""Audited same-result promotion; no acquisition, inference or winner selection.

Audit/approval recording are trusted operator commands, not model tools. A
serialized manifest alone is never authority. Sealing requires matching durable
owner records and retains their complete evidence closure. The HTTP admission
layer must separately authorize these commands; this module has no endpoint.
"""

from datetime import datetime
import json
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, PrivateAttr

from src.sa.article_review_batches import boundary_snapshot, load_batch_input, comparison_units, read_batch_policy
from src.sa.article_review_evidence import FrozenReviewInput
from src.sa.article_review_decisions import ValidatedDecision
from src.sa.article_review_executor import execution_state, record_stage
from src.sa.article_review_fingerprints import Digest
from src.sa.article_review_groups import conflict_groups, conflict_keys, potential_conflict_keys
from src.sa.article_review_route import ReviewRecord
from src.sa.article_review_store import (
    BatchAuthorization, BatchManifest, HOST_RECORD_BYTES, ObjectRef, ReviewStore, UnitInput,
    _bytes, _identity, _load, _parse, _sha, _time,
)
from src.sa.article_review_schema import RECEIPT_RECORD_BYTES
from src.sa.article_relationship_owner import (
    ApplyReceipt, ReviewApplyInput, apply_review_group, _hydrate_receipt, _receipt_reference,
)


VERSION = "frozen-promotion-v1"


class AuditUnit(ReviewRecord):
    unit_id: Digest
    child_batch_id: str
    input_sha256: Digest
    output_sha256: Digest
    action_sha256: Digest
    dependencies: tuple[ObjectRef, ...]
    receipt: ApplyReceipt
    source_versions: tuple[dict, ...]
    actions: tuple[dict, ...]
    provenance: dict
    usage: dict
    conflict_keys: tuple[str, ...]


class AuditManifest(ReviewRecord):
    policy_version: str = VERSION
    profile_id: str
    source_store_id: str
    copy_instance_id: str
    batch_id: str
    root_manifest_sha256: Digest
    observed_at: str
    units: tuple[AuditUnit, ...]
    groups: tuple[tuple[str, ...], ...]
    omitted_units: tuple[tuple[str, str], ...]
    usage: dict
    budget: dict
    boundary_deltas: dict
    _store: ReviewStore = PrivateAttr()

    @property
    def digest(self):
        return _sha(_bytes(_manifest_record(self)))


class ContextException(ReviewRecord):
    unit_id: Digest
    action_sha256: Digest
    target: dict
    error: Annotated[str, Field(min_length=1, max_length=1000)]
    disposition: Literal["accept_as_is"]
    evidence_sha256: Digest
    zero_event_focus_effect: Literal[True]
    zero_membership_acquisition_effect: Literal[True]


class AuditDecision(ReviewRecord):
    audit_id: str
    actor: str
    manifest_sha256: Digest
    audited_units: tuple[Digest, ...]
    event_focus_errors: Annotated[int, Field(ge=0)]
    membership_errors: Annotated[int, Field(ge=0)]
    acquisition_errors: Annotated[int, Field(ge=0)]
    contextual_errors: tuple[Digest, ...]
    exceptions: tuple[ContextException, ...]
    observed_at: str

    @property
    def digest(self):
        return _sha(_bytes(self.model_dump(mode="json")))


class PromotionApproval(ReviewRecord):
    approval_id: str
    actor: str
    manifest_sha256: Digest
    audit_sha256: Digest
    target_instance_id: str
    approved_at: str
    expires_at: str


class SealedPromotion(ReviewRecord):
    manifest: AuditManifest
    audit: AuditDecision
    approval: PromotionApproval
    seal_sha256: Digest
    _store: ReviewStore = PrivateAttr()


def _manifest_record(manifest):
    """Hash all public audit content without re-embedding retained large records."""
    value = manifest.model_dump(mode="json", exclude={"units"})
    value["record_version"] = 2
    value["units"] = []
    for unit in manifest.units:
        item = unit.model_dump(mode="json", exclude={"receipt", "actions"})
        item["receipt_sha256"] = _sha(_bytes(unit.receipt.model_dump(mode="json"), max_bytes=RECEIPT_RECORD_BYTES))
        item["actions_sha256"] = _sha(_bytes(unit.actions))
        value["units"].append(item)
    return value


def _seal_record(sealed):
    # Retention resolves the root batch from this locator; approval binds its hash.
    return dict(manifest=dict(batch_id=sealed.manifest.batch_id, manifest_sha256=sealed.manifest.digest),
        audit=sealed.audit.model_dump(mode="json"), approval=sealed.approval.model_dump(mode="json"),
        seal_sha256=sealed.seal_sha256)


def _deferred_receipt(seal, uid):
    return ApplyReceipt(receipt_id=_sha(_bytes([seal, uid, "deferred"])), status="audit_only",
        reason="promotion_group_deferred", replay_key=_sha(_bytes([seal, uid])), batch_id=None, unit_id=uid)


def _group_receipts(conn, references, seal, group, instance):
    if type(references) is not list or len(references) != len(group):
        raise ValueError("review_promotion_replay_conflict")
    receipts = []
    for uid, reference in zip(group, references):
        if type(reference) is dict and set(reference) == {"deferred"}:
            receipt = _parse(ApplyReceipt, reference["deferred"])
            if receipt != _deferred_receipt(seal, uid):
                raise ValueError("review_promotion_replay_conflict")
        else:
            receipt = _hydrate_receipt(conn, reference)
            if receipt.unit_id != uid or receipt.replay_key != _sha(_bytes([seal, instance, uid])):
                raise ValueError("review_promotion_replay_conflict")
        receipts.append(receipt)
    return tuple(receipts)


def _actions(decision):
    return tuple(r.model_dump(mode="json") for r in (*decision.relations, *decision.negative_stock_decisions))


def _conflicts(decision, frozen):
    return conflict_keys(decision, frozen)


def _groups(units):
    return conflict_groups({u.unit_id: u.conflict_keys for u in units})


def build_audit_manifest(store, *, batch_id):
    root = load_batch_input(store, batch_id)
    policy = read_batch_policy(root)
    state = execution_state(store, batch_id)
    if not state or state["running"] or state["state"] not in {"completed", "completed_with_exceptions"}:
        raise ValueError("review_copy_execution_incomplete")
    if root["policy"]["target"] != "copy" or root["policy"]["mode"] != "auto_eligible":
        raise ValueError("review_copy_apply_required")
    receipts = {r["unit_id"]: _parse(ApplyReceipt, r, max_bytes=RECEIPT_RECORD_BYTES) for r in state["receipts"]}
    units, omitted = [], []
    packet = FrozenReviewInput.model_validate_json(_bytes(root["preflight"]["packet"], max_bytes=HOST_RECORD_BYTES))
    for uid in sorted(comparison_units(packet)):
        key = "comparison:" + uid
        step = state["steps"].get(key, {})
        if step.get("state") != "applied":
            omitted.append((key, state["errors"].get(key, step.get("state", "not_attempted"))))
            continue
        batch, unit, frozen = store._unit_context(step["batch_id"], uid)
        result = store.get_result(unit["dispatch_id"])
        decision = ValidatedDecision.model_validate_json(store.assets.read_blob(result["output_sha256"]))
        original = ReviewApplyInput.model_validate_json(store.assets.read_blob(frozen.input.digest))
        receipt = receipts[uid]
        locator = store.get_receipt(step["batch_id"], uid)
        if locator is None or locator["receipt_id"] != receipt.receipt_id or original.parent_batch_id != batch_id:
            raise ValueError("review_copy_receipt_mismatch")
        actions = _actions(decision)
        units.append(AuditUnit(unit_id=uid, child_batch_id=step["batch_id"],
            input_sha256=frozen.input.digest, output_sha256=result["output_sha256"],
            action_sha256=_sha(_bytes(actions)), dependencies=frozen.dependencies, receipt=receipt,
            source_versions=tuple(v.model_dump(mode="json") for v in decision.source_versions), actions=actions,
            provenance=result["provenance"], usage=unit["outcome_json"] and json.loads(unit["outcome_json"])["usage"],
            conflict_keys=tuple(sorted(set(_conflicts(decision, original)) | set(potential_conflict_keys(packet, uid))))))
    if not units:
        raise ValueError("review_no_auditable_actions")
    with store._connection() as conn:
        manifest_sha = conn.execute("SELECT manifest_sha256 FROM sa_article_review_batches WHERE batch_id=?", (batch_id,)).fetchone()[0]
        before = root["preflight"]["boundary_snapshot"]
        after = boundary_snapshot(conn, before["comment_scope_sources"])
    manifest = AuditManifest(profile_id=store.identity.profile_id, source_store_id=store.identity.source_store_id,
        copy_instance_id=store.identity.target_instance_id, batch_id=batch_id,
        root_manifest_sha256=manifest_sha, observed_at=root["preflight"]["created_at"], units=tuple(units),
        groups=_groups(units), omitted_units=tuple(omitted), usage=state["usage"],
        budget={key: getattr(policy, key) for key in ("max_calls", "max_input_bytes", "max_image_bytes")},
        boundary_deltas=dict(before=before, after=after,
            holdings_changed=before["holdings_sha256"] != after["holdings_sha256"],
            events_changed=before["events_sha256"] != after["events_sha256"],
            acquisition_source_changed=tuple(aid for aid in before["comment_scope_sources"]
                if before["comment_scope_sources"][aid] != after["comment_scope_sources"][aid])))
    manifest._store = store
    return manifest


def _key(kind, identifier):
    return _sha(_bytes([kind, identifier]))


def _write_record(store, manifest, *, kind, identifier, value, at):
    _time(datetime.fromisoformat(at))
    ref = ObjectRef(digest=store.assets.put_blob(_bytes(_manifest_record(manifest))), kind="manifest")
    refs = [ref]
    for unit in manifest.units:
        refs.extend((ObjectRef(digest=unit.input_sha256, kind="input"),
                     ObjectRef(digest=unit.output_sha256, kind="output"), *unit.dependencies))
    store.prepare_objects(tuple(r.model_dump() for r in refs))
    cid, payload = _key(kind, identifier), _bytes(dict(kind=kind, value=value), max_bytes=1048576).decode()
    with store._connection(write=True) as conn:
        row = conn.execute("SELECT state_json FROM sa_article_review_checkpoints WHERE checkpoint_id=?", (cid,)).fetchone()
        if row:
            if row[0] != payload:
                raise ValueError("review_approval_replay_conflict")
            return
        conn.execute("INSERT INTO sa_article_review_checkpoints VALUES (?,?,?,?,?,?)",
            (cid, manifest.profile_id, manifest.source_store_id, manifest.digest, payload, at))
        store.pin(conn, owner_type="checkpoint", owner_id=cid, digests=tuple(dict.fromkeys(r.digest for r in refs)))


def _require_record(store, *, kind, identifier, value, retained_at=None):
    with store._connection() as conn:
        checkpoint_id = _key(kind, identifier)
        row = conn.execute("SELECT state_json FROM sa_article_review_checkpoints WHERE checkpoint_id=?",
                           (checkpoint_id,)).fetchone()
        if row is None or json.loads(row[0]) != dict(kind=kind, value=value):
            raise ValueError("review_trusted_approval_required")
        if retained_at is not None:
            from src.sa.article_review_retention import require_promotion_retained
            require_promotion_retained(conn, checkpoint_id=checkpoint_id, now=retained_at)


def record_copy_audit(*, manifest, audit):
    """Trusted review-operator command; persists even a rejected audit for history."""
    if build_audit_manifest(manifest._store, batch_id=manifest.batch_id).digest != manifest.digest or audit.manifest_sha256 != manifest.digest:
        raise ValueError("review_audit_manifest_changed")
    _write_record(manifest._store, manifest, kind="copy_audit_v1", identifier=audit.audit_id,
                  value=audit.model_dump(mode="json"), at=audit.observed_at)


def record_promotion_approval(*, manifest, audit, approval):
    """Separate trusted user command, never inferred from the model or audit."""
    _require_record(manifest._store, kind="copy_audit_v1", identifier=audit.audit_id, value=audit.model_dump(mode="json"))
    if approval.manifest_sha256 != manifest.digest or approval.audit_sha256 != audit.digest or approval.actor == audit.actor:
        raise ValueError("review_promotion_approval_mismatch")
    _write_record(manifest._store, manifest, kind="promotion_approval_v1", identifier=approval.approval_id,
                  value=approval.model_dump(mode="json"), at=approval.approved_at)


def _audit_gate(manifest, audit, approval):
    for at in (audit.observed_at, approval.approved_at, approval.expires_at):
        _time(datetime.fromisoformat(at))
    if (manifest.policy_version != VERSION or audit.manifest_sha256 != manifest.digest
            or approval.manifest_sha256 != manifest.digest or approval.audit_sha256 != audit.digest
            or approval.actor == audit.actor or manifest.copy_instance_id == approval.target_instance_id
            or set(audit.audited_units) != {u.unit_id for u in manifest.units}
            or len(audit.audited_units) != len(manifest.units)
            or audit.event_focus_errors or audit.membership_errors or audit.acquisition_errors
            or manifest.boundary_deltas["holdings_changed"] or manifest.boundary_deltas["events_changed"]
            or datetime.fromisoformat(approval.expires_at) <= datetime.fromisoformat(approval.approved_at)
            or manifest.groups != _groups(manifest.units)):
        raise ValueError("review_audit_not_passed")
    stock_articles = {a["relation"]["article_id"] for unit in manifest.units for a in unit.actions
                      if a.get("eligibility", {}).get("action") == "stock_link"}
    stock_articles.update(a["decision"]["article_id"] for unit in manifest.units for a in unit.actions
                          if a.get("eligibility", {}).get("action") == "stock_suppression")
    stock_articles.update(str(row.data["article_id"]) for unit in manifest.units for row in unit.receipt.before
                          if row.table == "sa_pick_article_links"
                          and int(row.key) in unit.receipt.revoked_stock_link_ids)
    if not set(manifest.boundary_deltas["acquisition_source_changed"]) <= stock_articles:
        raise ValueError("review_acquisition_boundary_changed")
    if set(audit.contextual_errors) != {e.action_sha256 for e in audit.exceptions} or len(audit.contextual_errors) != len(audit.exceptions):
        raise ValueError("review_context_exception_not_enumerated")
    for exception in audit.exceptions:
        unit = next((u for u in manifest.units if u.unit_id == exception.unit_id), None)
        if (unit is None or exception.evidence_sha256 not in {
                unit.input_sha256, unit.output_sha256, *(r.digest for r in unit.dependencies)}
                or unit.receipt.stock_link_ids or unit.receipt.revoked_stock_link_ids or unit.receipt.focus.after
                or not any(
            _sha(_bytes(action)) == exception.action_sha256
            and action.get("relation", {}).get("target") == exception.target
            and action.get("relation", {}).get("relationship") in {"background", "incidental"}
            and action["eligibility"]["action"] == "background_relation" for action in unit.actions)):
            raise ValueError("review_context_exception_invalid")


def seal_audit(*, manifest, audit, approval):
    _audit_gate(manifest, audit, approval)
    store = manifest._store
    if build_audit_manifest(store, batch_id=manifest.batch_id).digest != manifest.digest:
        raise ValueError("review_audit_manifest_changed")
    _require_record(store, kind="copy_audit_v1", identifier=audit.audit_id, value=audit.model_dump(mode="json"))
    _require_record(store, kind="promotion_approval_v1", identifier=approval.approval_id, value=approval.model_dump(mode="json"))
    seal = _sha(_bytes([manifest.digest, audit.model_dump(mode="json"), approval.model_dump(mode="json")]))
    sealed = SealedPromotion(manifest=manifest, audit=audit, approval=approval, seal_sha256=seal)
    sealed._store = store
    _write_record(store, manifest, kind="promotion_seal_v1", identifier=seal,
                  value=_seal_record(sealed), at=approval.approved_at)
    return sealed


def promote_verified_results(conn, *, sealed, assets, now):
    _time(now)
    manifest, audit, approval = sealed.manifest, sealed.audit, sealed.approval
    _audit_gate(manifest, audit, approval)
    source = sealed._store
    _require_record(source, kind="promotion_seal_v1", identifier=sealed.seal_sha256,
                    value=_seal_record(sealed), retained_at=now)
    if sealed.seal_sha256 != _sha(_bytes([manifest.digest, audit.model_dump(mode="json"), approval.model_dump(mode="json")])):
        raise ValueError("review_seal_mismatch")
    identity = _identity(conn)
    if (identity.profile_id, identity.source_store_id, identity.target_instance_id) != (
            manifest.profile_id, manifest.source_store_id, approval.target_instance_id):
        raise ValueError("review_promotion_target_mismatch")
    if not datetime.fromisoformat(approval.approved_at) <= now < datetime.fromisoformat(approval.expires_at):
        raise ValueError("review_promotion_expired")
    if conn.in_transaction:
        raise ValueError("review_promotion_transaction_required")
    path = Path(next(r[2] for r in conn.execute("PRAGMA database_list") if r[1] == "main"))
    store = ReviewStore(path, assets)
    store._claim_asset_journal()
    # Each durable group receipt pins the whole approved manifest. Transfer its
    # closed evidence set before the first group, not just that group's files.
    digests = dict.fromkeys(digest for unit in manifest.units for digest in (
        unit.input_sha256, unit.output_sha256, *(ref.digest for ref in unit.dependencies)))
    for digest in digests:
        if assets.put_blob(source.assets.read_blob(digest)) != digest:
            raise ValueError("review_frozen_evidence_changed")
    results = []
    for group in manifest.groups:
        group_key = _sha(_bytes([sealed.seal_sha256, identity.target_instance_id, group]))
        with store._connection() as read:
            old = read.execute("SELECT state_json FROM sa_article_review_checkpoints WHERE checkpoint_id=?",
                               (_key("promotion_group_v1", group_key),)).fetchone()
            if old is not None:
                retained = _load(old[0].encode(), max_bytes=1048576)
                if (retained.get("kind") != "promotion_group_v1" or retained["value"].get("seal") != sealed.seal_sha256
                        or retained["value"].get("group") != list(group)):
                    raise ValueError("review_promotion_replay_conflict")
                results.extend(_group_receipts(read, retained["value"]["receipt_refs"],
                    sealed.seal_sha256, group, identity.target_instance_id))
        if old is not None:
            continue
        requests = []
        for uid in group:
            unit = next(u for u in manifest.units if u.unit_id == uid)
            decision = ValidatedDecision.model_validate_json(assets.read_blob(unit.output_sha256))
            if _sha(_bytes(_actions(decision))) != unit.action_sha256:
                raise ValueError("review_frozen_actions_changed")
            original = ReviewApplyInput.model_validate_json(assets.read_blob(unit.input_sha256))
            # The target creates its own journal/IDs; it never imports copy rows.
            frozen = original.model_copy(update={"parent_batch_id": None})
            inp = ObjectRef(digest=assets.put_blob(frozen.model_dump_json().encode()), kind="input")
            stage = BatchManifest(**store.identity.model_dump(), units=(UnitInput(unit_id=uid,
                stage="apply", input=inp, dependencies=unit.dependencies),)).model_dump(mode="json")
            auth = BatchAuthorization(**store.identity.model_dump(), operation="start_review", actor=approval.actor,
                approved_at=approval.approved_at, manifest_sha256=_sha(_bytes(stage)), approved=True).model_dump(mode="json")
            replay = _sha(_bytes([sealed.seal_sha256, identity.target_instance_id, uid]))
            batch = store.create_batch(request_id=replay, manifest=stage, authorization=auth)
            dispatch = store.claim_dispatch(batch["batch_id"], uid, expected_state="queued")
            if dispatch:
                generation = {**unit.provenance, "schema_version": unit.provenance["output_schema_version"]}
                record_stage(store, batch, uid, dispatch, value=decision.model_dump(mode="json"),
                    generation=generation, usage=unit.usage, state="validated")
            requests.append(dict(decision=decision, authorization=dict(store=store, batch_id=batch["batch_id"]),
                expected_fingerprint=decision.input_sha256, replay_key=replay))
        try:
            group_results = apply_review_group(conn, requests=tuple(requests), now=now)
        except ValueError as exc:
            if str(exc) not in {"relationship_stale_sources_or_authority", "relationship_stale_before_image",
                                "relationship_protected_selection", "relationship_protected_or_unadmitted"}:
                raise
            group_results = tuple(_deferred_receipt(sealed.seal_sha256, uid) for uid in group)
        with store._connection() as read:
            references = [_receipt_reference(read, receipt) if receipt.batch_id is not None
                          else dict(deferred=receipt.model_dump(mode="json")) for receipt in group_results]
        _write_record(store, manifest, kind="promotion_group_v1", identifier=group_key,
            value=dict(seal=sealed.seal_sha256, group=group, receipt_refs=references), at=_time(now))
        results.extend(group_results)
    return tuple(results)
