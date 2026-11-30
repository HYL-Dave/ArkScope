"""Protected, offline relationship owner. No transport, default stores or migration.

Review authorization is exactly {store: ReviewStore, batch_id: str}. The store is
an explicit local capability, NOT approval. Its approved manifest must retain a
ReviewApplyInput as UnitInput.input and a journaled ValidatedDecision as output.
Dossiers and their complete dependencies must be pinned by that unit. All blob
reads/hash checks occur before BEGIN IMMEDIATE; only prepared metadata is pinned
inside it. A caller boolean or an eligible decision alone grants no writes.

Human actions are a separate trusted operator boundary, never a model tool.
Legacy event wrappers retain v12/unbound-v13 behavior without allocating identity.
Pending projections refresh after logical writes and before the atomic receipt;
this never enables deterministic maintenance or exposes a new endpoint.
"""

from __future__ import annotations

from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
import sqlite3
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.sa.article_review_decisions import (
    ValidatedDecision, validate_comparison, _stock_reasons, _protected, has_only_undecided_targets,
)
from src.sa.article_review_dossiers import ArticleDossier, Text, _source
from src.sa.article_review_evidence import (
    EventKey, FrozenReviewInput, ResearchTarget, RowSnapshot, Role, _article, _validate_target,
    freeze_review_input, review_article_identity,
)
from src.sa.article_review_fingerprints import Digest, _project, decision_fingerprint
from src.sa.article_review_schema import RECEIPT_RECORD_BYTES, validate_review_schema
from src.sa.article_review_store import (
    HOST_RECORD_BYTES, Key, ObjectRef, ProvenanceRecord, ReviewStore, _bytes, _digest, _dump, _identity,
    _key, _load, _parse, _sha, _time, read_link_authority, unit_owner_id,
)
from src.sa.holding_period_store import load_projection


PositiveID = Annotated[int, Field(strict=True, gt=0)]


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False)
    schema_version: Literal[1] = 1

    @field_validator("schema_version", mode="before")
    @classmethod
    def integer_version(cls, value):
        if type(value) is not int:
            raise ValueError("relationship_version_invalid")
        return value


class ReviewApplyInput(_Closed):
    operation: Literal["apply_relationships"]
    packet: FrozenReviewInput
    unit_id: Digest
    dossier_digests: Annotated[tuple[Digest, ...], Field(max_length=100)]
    allow_additions: bool
    allow_corrections: bool
    selected_stock_link_ids: Annotated[tuple[PositiveID, ...], Field(max_length=100)]
    selected_background_relation_ids: Annotated[tuple[Key, ...], Field(max_length=100)]
    expected_before: Annotated[tuple[RowSnapshot, ...], Field(max_length=200)]
    parent_batch_id: Key | None = None


class StockID(_Closed):
    logical_id: Digest
    link_id: PositiveID


class BackgroundID(_Closed):
    logical_id: Digest
    relation_id: Key


class FocusDelta(_Closed):
    before: tuple[RowSnapshot, ...] = ()
    after: tuple[RowSnapshot, ...] = ()
    refresh_period_ids: tuple[Key, ...] = ()


class ApplyReceipt(_Closed):
    receipt_id: Key
    status: Literal["applied", "reused", "audit_only"]
    reason: str
    replay_key: Key
    batch_id: Key | None = None
    unit_id: Key | None = None
    stock_link_ids: tuple[StockID, ...] = ()
    background_relation_ids: tuple[BackgroundID, ...] = ()
    before: tuple[RowSnapshot, ...] = ()
    after: tuple[RowSnapshot, ...] = ()
    revoked_stock_link_ids: tuple[PositiveID, ...] = ()
    revoked_background_relation_ids: tuple[Key, ...] = ()
    decision_ids: tuple[Key, ...] = ()
    focus: FocusDelta = FocusDelta()
    provenance: ProvenanceRecord | None = None
    legacy_response_json: str | None = None


class ReceiptReference(_Closed):
    kind: Literal["relationship_receipt_v1"] = "relationship_receipt_v1"
    receipt_id: Key
    batch_id: Key
    unit_id: Key
    manifest_sha256: Digest
    receipt_sha256: Digest


class HumanAction(_Closed):
    kind: Literal["accept_proposal", "replace_link", "link_event_article", "correct_background", "revoke_background",
                  "reject_relationship", "set_focus", "clear_focus_override"]
    target: ResearchTarget
    article_id: Key | None
    role: Role | None
    subtype: Literal["entry", "addition", "trim", "full_exit", "thesis_update"] | None
    event_id: Digest | None
    selected_stock_link_ids: Annotated[tuple[PositiveID, ...], Field(max_length=100)]
    selected_background_relation_ids: Annotated[tuple[Key, ...], Field(max_length=100)]
    selected_decision_ids: Annotated[tuple[Key, ...], Field(max_length=200)]
    reason: Text
    actor: Key
    tier: Literal["background", "incidental"] | None = None
    lineage_id: PositiveID | None = None
    event_anchor_date: str | None = None
    evidence_codes: tuple[str, ...] = ()
    focus_slot: Literal["entry_main", "latest_analysis", "exit_main"] | None = None
    review_source: Digest | None = Field(default=None, exclude_if=lambda v: v is None)


class _HumanBefore(_Closed):
    stock_links: tuple[dict, ...]
    background_relations: tuple[dict, ...]
    focus_overrides: tuple[dict, ...]
    canonical_entry_ids: tuple[Key, ...] | None = Field(default=None, exclude_if=lambda v: v is None)


class _LegacyAction(_Closed):
    kind: Literal["legacy_accept", "legacy_reject"]
    lineage_id: PositiveID
    role: Role
    event_anchor_date: str
    article_id: Key
    evidence_codes: tuple[str, ...] = ()
    replace_link_id: PositiveID | None = None
    reason_code: str = "human_review"


class RelationshipAuthority(_Closed):
    period_id: Key
    identity_id: str
    stock_links: tuple[RowSnapshot, ...]
    background_relations: tuple[RowSnapshot, ...]
    suppressions: tuple[RowSnapshot, ...]
    focus_overrides: tuple[RowSnapshot, ...]
    history: tuple[RowSnapshot, ...]


class _StockBinding(_Closed):
    logical_id: Digest
    article_id: Key
    target: ResearchTarget
    lineage_id: PositiveID
    role: Role | None
    subtype: Literal["entry", "addition", "trim", "full_exit", "thesis_update"] | None
    event_id: Digest | None
    event_anchor_date: str | None


class _ModelOutput(_Closed):
    validated_decision: ValidatedDecision
    stock_bindings: tuple[_StockBinding, ...]
    provenance: ProvenanceRecord
    evidence_digests: tuple[Digest, ...]


class _HumanOutput(_Closed):
    action: HumanAction
    expected_before: _HumanBefore
    evidence_digests: tuple[Digest, ...]


def _hash(value):
    return _sha(_bytes(value))


def _json(value):
    return _bytes(value).decode()


def _snapshot(table, row):
    keys = {"sa_pick_article_links": "link_id", "sa_article_background_relations": "relation_id",
            "sa_article_focus_overrides": "period_id", "sa_article_review_suppressions": "suppression_id"}
    key = row["override_id"] if table == "sa_article_focus_overrides" and "override_id" in row.keys() else row[keys[table]]
    return RowSnapshot(table=table, key=str(key), data_json=_json(dict(row)))


@contextmanager
def _write(conn):
    if conn.in_transaction:
        raise ValueError("relationship_caller_must_be_outside_transaction")
    if conn.row_factory is not sqlite3.Row or conn.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
        raise ValueError("relationship_row_factory_and_foreign_keys_required")
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def _decision_output(conn, decision_id):
    row = conn.execute("SELECT * FROM sa_article_review_decisions WHERE decision_id=?", (decision_id,)).fetchone()
    if row is None or row["revoked_at"] is not None or _sha(row["output_json"].encode()) != row["output_sha256"]:
        raise ValueError("relationship_provenance_unavailable")
    return _dump(_parse(_ModelOutput if row["origin"] == "model" else _HumanOutput,
                        _load(row["output_json"].encode())))


def _target(conn, target):
    projection = load_projection(conn)
    if projection is None:
        raise ValueError("relationship_admitted_projection_required")
    _validate_target(target, projection)
    if target.period_id:
        row = conn.execute("SELECT security_key FROM sa_holding_periods WHERE period_id=?", (target.period_id,)).fetchone()
        if row is None or row[0] != target.identity_id:
            raise ValueError("relationship_period_identity_mismatch")
    return projection


def read_relationship_authority(conn, *, period_id: str) -> RelationshipAuthority:
    """Task15 read fence: fail closed on identity convergence, never reuse it.

    Caller may own a snapshot/write transaction. Returns authority rows, not stock
    candidates or membership. History is explicitly non-actionable; only active
    rows must match current identity. Also validates model link original identity.
    Empty/unbound v13 handling belongs to legacy callers, not model authority.
    """
    _key(period_id)
    owned = not conn.in_transaction
    if owned:
        conn.execute("BEGIN")
    try:
        _identity(conn)
        period = conn.execute("SELECT security_key FROM sa_holding_periods WHERE period_id=?", (period_id,)).fetchone()
        if period is None:
            raise ValueError("relationship_period_not_admitted")
        active = {t: [] for t in ("sa_pick_article_links", "sa_article_background_relations",
                                 "sa_article_review_suppressions", "sa_article_focus_overrides")}
        history = []
        for table in ("sa_article_background_relations", "sa_article_review_suppressions"):
            for row in conn.execute(f"SELECT * FROM {table} WHERE period_id=? OR (period_id IS NULL AND identity_id=?)",
                                    (period_id, period[0])):
                terminal = "revoked_at" if table.endswith("relations") else "released_at"
                if row[terminal] is not None:
                    history.append(_snapshot(table, row))
                    continue
                if row["period_id"] and row["identity_id"] != period[0]:
                    raise ValueError("relationship_period_identity_mismatch")
                _decision_output(conn, row["model_decision_id"] if table.endswith("relations") else row["decision_id"])
                active[table].append(_snapshot(table, row))
        for row in conn.execute("SELECT l.* FROM sa_pick_article_links l JOIN sa_holding_period_members m "
                                "ON m.lineage_id=l.lineage_id WHERE m.period_id=?", (period_id,)):
            if row["revoked_at"] is not None:
                history.append(_snapshot("sa_pick_article_links", row))
                continue
            authority = read_link_authority(conn, link_id=row["link_id"])
            if authority.model_owned:
                output = _decision_output(conn, authority.model_decision_id)
                bindings = output.get("stock_bindings", [])
                matches = [b for b in bindings if (b["lineage_id"], b["article_id"], b["role"], b["event_anchor_date"]) ==
                           (row["lineage_id"], row["article_id"], row["role"], row["event_anchor_date"])]
                if len(matches) != 1 or (matches[0]["target"]["identity_id"], matches[0]["target"]["period_id"]) != (period[0], period_id):
                    raise ValueError("relationship_provenance_identity_mismatch")
            active["sa_pick_article_links"].append(_snapshot("sa_pick_article_links", row))
        for row in conn.execute("SELECT * FROM sa_article_focus_overrides WHERE period_id=?", (period_id,)):
            destination = history if row["released_at"] is not None else active["sa_article_focus_overrides"]
            destination.append(_snapshot("sa_article_focus_overrides", row))
        return RelationshipAuthority(period_id=period_id, identity_id=period[0], history=tuple(history),
            stock_links=tuple(active["sa_pick_article_links"]), background_relations=tuple(active["sa_article_background_relations"]),
            suppressions=tuple(active["sa_article_review_suppressions"]), focus_overrides=tuple(active["sa_article_focus_overrides"]))
    finally:
        if owned:
            conn.rollback()


def _prepare_review(decision, authorization, fingerprint, *, prepare_assets=True):
    if type(authorization) is not dict or set(authorization) != {"store", "batch_id"}:
        raise ValueError("relationship_journal_authorization_required")
    store = authorization["store"]
    if not isinstance(store, ReviewStore):
        raise ValueError("relationship_explicit_store_required")
    decision = ValidatedDecision.model_validate_json(decision.model_dump_json())
    batch_id = _key(authorization["batch_id"])
    batch, unit, frozen_unit = store._unit_context(batch_id, decision.unit_id)
    if unit["dispatch_id"] is None or unit["result_sha256"] is None:
        raise ValueError("relationship_validated_journal_required")
    read_result = store._result if prepare_assets else store._read_result
    record, _, _, closure = read_result(unit["dispatch_id"], unit["result_sha256"])
    retained = ValidatedDecision.model_validate_json(store.assets.read_blob(record.output_sha256))
    if decision != retained or _digest(fingerprint) != decision.input_sha256:
        raise ValueError("relationship_validated_payload_mismatch")
    frozen = ReviewApplyInput.model_validate_json(store.assets.read_blob(frozen_unit.input.digest))
    if frozen.unit_id != decision.unit_id or frozen_unit.stage not in {"comparison", "apply"}:
        raise ValueError("relationship_unit_mismatch")
    store._match(record)
    with store._connection() as source_conn:
        schema_version = source_conn.execute("PRAGMA user_version").fetchone()[0]
    if (decision.profile_id, decision.source_store_id, decision.source_schema_version) != (
            store.identity.profile_id, store.identity.source_store_id, schema_version):
        raise ValueError("relationship_identity_mismatch")
    dependencies = {r.digest: r.kind for r in record.dependencies}
    if len(set(frozen.dossier_digests)) != len(frozen.dossier_digests) or any(
            dependencies.get(sha) != "dossier" for sha in frozen.dossier_digests):
        raise ValueError("relationship_dossier_closure_required")
    dossiers = tuple(ArticleDossier.model_validate_json(store.assets.read_blob(sha)) for sha in frozen.dossier_digests)
    raw = dict(schema_version=decision.schema_version,
        input_claim_inventory=[_dump(c) for c in decision.input_claim_inventory],
        relations=[_dump(r.relation) for r in decision.relations],
        negative_stock_decisions=[_dump(n.decision) for n in decision.negative_stock_decisions],
        abstentions=[_dump(a) for a in decision.abstentions],
        gap_assessments=[_dump(a) for a in decision.gap_assessments],
        event_choice=_dump(decision.event_choice) if decision.event_choice else None)
    checked = validate_comparison(raw, packet=frozen.packet, unit_id=decision.unit_id, dossiers=dossiers)
    # The raw provider JSON can omit defaulted fields. Its retained digest is not
    # the digest of our normalized reconstruction; all semantic fields must match.
    if checked.model_copy(update={"result_sha256": decision.result_sha256}) != decision:
        raise ValueError("relationship_validation_mismatch")
    for sha, kind in ((batch["manifest_sha256"], "manifest"), (_sha(batch["authorization_json"].encode()), "input")):
        closure[sha] = ObjectRef(digest=sha, kind=kind)
    if prepare_assets:
        store.prepare_objects(tuple(_dump(r) for r in closure.values()))
    parent = None
    if frozen.parent_batch_id is not None:
        from src.sa.article_review_batches import BatchPolicy, load_batch_input
        root = load_batch_input(store, frozen.parent_batch_id)
        policy = BatchPolicy.model_validate_json(_bytes(root["policy"], max_bytes=HOST_RECORD_BYTES))
        packet = FrozenReviewInput.model_validate_json(_bytes(root["preflight"]["packet"], max_bytes=HOST_RECORD_BYTES))
        if (policy.mode != "auto_eligible" or not frozen.allow_additions
                or frozen.allow_corrections != policy.correction_enabled
                or frozen.selected_stock_link_ids != policy.selected_link_ids
                or frozen.selected_background_relation_ids != policy.selected_background_relation_ids
                or frozen.expected_before != policy.before_images or packet.scope != frozen.packet.scope
                or decision_fingerprint(packet, unit_id=decision.unit_id, image_versions=()) !=
                   decision_fingerprint(frozen.packet, unit_id=decision.unit_id, image_versions=())):
            raise ValueError("relationship_parent_policy_mismatch")
        with store._connection() as conn:
            parent = dict(conn.execute("SELECT * FROM sa_article_review_batches WHERE batch_id=?",
                                       (frozen.parent_batch_id,)).fetchone())
    return store, dict(batch), dict(unit), frozen, dossiers, closure, decision, record.provenance, parent


def _selected(conn, frozen):
    stock = frozen.selected_stock_link_ids
    backgrounds = frozen.selected_background_relation_ids
    if len(set(stock)) != len(stock) or len(set(backgrounds)) != len(backgrounds):
        raise ValueError("relationship_duplicate_selection")
    if set(map(str, stock)) != set(frozen.packet.scope.link_ids) or set(backgrounds) != set(frozen.packet.scope.background_relation_ids):
        raise ValueError("relationship_selected_ids_mismatch")
    expected = {(s.table, s.key): s.data for s in frozen.expected_before}
    if len(expected) != len(frozen.expected_before) or set(expected) != {
            *(('sa_pick_article_links', str(i)) for i in stock),
            *(('sa_article_background_relations', i) for i in backgrounds)}:
        raise ValueError("relationship_selected_before_images_required")
    if expected != {(s.table, s.key): s.data for s in frozen.packet.selected_before_images}:
        raise ValueError("relationship_frozen_before_mismatch")
    context, _ = _project(frozen.packet, frozen.unit_id)
    scoped = {(row["table"], row["key"]) for row in context["selected_before_images"]}
    for table, key, ids in (("sa_pick_article_links", "link_id", stock),
                            ("sa_article_background_relations", "relation_id", backgrounds)):
        for value in ids:
            if (table, str(value)) not in scoped:
                continue
            row = conn.execute(f"SELECT * FROM {table} WHERE {key}=?", (value,)).fetchone()
            if row is None or dict(row) != expected[table, str(value)] or row["revoked_at"] is not None:
                raise ValueError("relationship_stale_before_image")
            if table == "sa_pick_article_links":
                protected = read_link_authority(conn, link_id=value).human_protected
            else:
                protected = row["human_decision_id"] is not None
            if protected:
                raise ValueError("relationship_protected_selection")


def _matching_stock_links(packet, relation):
    from src.sa.holding_period_articles import _day
    from src.sa.portfolio_action_roles import action_aliases
    period = next(p for p in packet.periods if p.period_id == relation.target.period_id)
    tranches = {lid: t.data for t in period.tranches for lid in t.data["lineage_ids"]}
    candidates = [s for s in packet.stock_links if s.period_id == period.period_id
        and s.lineage_id in tranches and s.article_id == relation.article_id and s.role in action_aliases(relation.role, relation.subtype)
        and s.before_image.data["revoked_at"] is None]
    if relation.event_id:
        event = next(e for e in packet.events if e.event_id == relation.event_id)
        return [s for s in candidates if s.lineage_id == event.key.lineage_id
                and s.before_image.data["event_anchor_date"] == event.key.event_anchor_date]
    if relation.role is None and relation.subtype is None:
        return [s for s in candidates if s.before_image.data["event_anchor_date"] is None]
    if (relation.role, relation.subtype) != ("update", "thesis_update"):
        return []
    article = next(a for a in packet.articles if a.article_id == relation.article_id)
    day = _day(article.publication_value)
    matches = []
    for link in candidates:
        row, tranche = link.before_image.data, tranches[link.lineage_id]
        if row["event_anchor_date"] in (None, ""):
            matches.append(link)
            continue
        codes = set(_load(row["evidence_codes"].encode()))
        # The deterministic producer dates non-event theses by publication day.
        # A dated trim/addition or an unproven legacy update is not that binding.
        if (day and row["event_anchor_date"] == day and day > tranche["picked_date"]
                and day not in tranche["closed_dates"]
                and {"period_article_rule_v1", "accepted_period_link", "update_thesis_update"} <= codes
                and not {"update_trim", "update_addition"}.intersection(codes)):
            matches.append(link)
    return matches


def _stock_binding(packet, relation, *, reuse=False):
    period = next(p for p in packet.periods if p.period_id == relation.target.period_id)
    if relation.event_id:
        ev = next(e for e in packet.events if e.event_id == relation.event_id)
        lid, anchor = ev.key.lineage_id, ev.key.event_anchor_date
    else:
        tranche = min((t.data for t in period.tranches), key=lambda t: (t["picked_date"], min(t["lineage_ids"])))
        lid, anchor = min(tranche["lineage_ids"]), None
        if reuse:
            matches = _matching_stock_links(packet, relation)
            if matches:
                # Period-level reuse retains one exact physical binding; other
                # existing rows remain untouched, even when already duplicated.
                current = min(matches, key=lambda link: int(link.link_id))
                lid, anchor = current.lineage_id, current.before_image.data["event_anchor_date"]
    data = dict(article_id=relation.article_id, target=_dump(relation.target), lineage_id=lid,
                role=relation.role, subtype=relation.subtype, event_id=relation.event_id, event_anchor_date=anchor)
    return dict(logical_id=_hash(["stock", data]), **data)


def _background_key(relation):
    return _hash(["background", relation.article_id, _dump(relation.target)])


def _current_stock(conn, binding):
    if binding["role"] is None:
        return conn.execute("SELECT * FROM sa_pick_article_links WHERE lineage_id=? AND article_id=? "
            "AND role IS NULL AND revoked_at IS NULL", (binding["lineage_id"], binding["article_id"])).fetchone()
    if binding["role"] == "update" and binding["subtype"] == "addition":
        rows = conn.execute("SELECT * FROM sa_pick_article_links WHERE lineage_id=? "
            "AND role IN ('entry','update') AND event_anchor_date=? AND revoked_at IS NULL",
            (binding["lineage_id"], binding["event_anchor_date"])).fetchall()
        if len(rows) > 1:
            raise ValueError("relationship_ambiguous_addition_links")
        return rows[0] if rows else None
    if binding["role"] == "update":
        return conn.execute("SELECT * FROM sa_pick_article_links WHERE lineage_id=? AND article_id=? AND role='update' "
            "AND COALESCE(event_anchor_date,'')=COALESCE(?,'') AND revoked_at IS NULL",
            (binding["lineage_id"], binding["article_id"], binding["event_anchor_date"])).fetchone()
    return conn.execute("SELECT * FROM sa_pick_article_links WHERE lineage_id=? AND role=? "
        "AND event_anchor_date IS ? AND revoked_at IS NULL", (binding["lineage_id"], binding["role"], binding["event_anchor_date"])).fetchone()


def _current_background(conn, relation):
    t = relation.target
    return conn.execute("SELECT * FROM sa_article_background_relations WHERE article_id=? AND level=? AND target_key=? "
        "AND identity_id IS ? AND period_id IS ? AND revoked_at IS NULL",
        (relation.article_id, t.level, t.target_key, t.identity_id, t.period_id)).fetchone()


def _suppression(conn, *, article_id, target, kind, role, subtype, event_id, version, decision_id, actor, blocks):
    if kind == "stock" and role is None:
        kind = "analysis"
    conn.execute("INSERT INTO sa_article_review_suppressions "
        "(suppression_id,scope,article_id,level,target_key,identity_id,period_id,kind,role,subtype,event_id,"
        "source_version_sha256,blocks_stock_promotion,actor,decision_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (uuid4().hex, "relationship", article_id, target.level, target.target_key, target.identity_id,
         target.period_id, kind, role, subtype, event_id, version, int(blocks), actor, decision_id))


def _insert_decision(conn, *, did, batch_id, unit_id, origin, output, at, supersedes=None):
    output = _dump(_parse(_ModelOutput if origin == "model" else _HumanOutput, output))
    payload = _json(output)
    conn.execute("INSERT INTO sa_article_review_decisions "
        "(decision_id,batch_id,unit_id,decision_key,schema_version,origin,output_json,output_sha256,logical_action_sha256,"
        "human_accepted_at,supersedes_decision_id,created_at) VALUES (?,?,?,?,1,?,?,?,?,?,?,?)",
        (did, batch_id, unit_id, did, origin, payload, _sha(payload.encode()), _hash(output),
         at if origin == "human" else None, supersedes, at))


def _receipt_id(identity, replay_key, origin):
    return _hash(["relationship-receipt-v1", origin, identity.profile_id, identity.source_store_id, replay_key])


def _replay(conn, rid, request_hash, *, batch_id=None, unit_id=None, manifest=None):
    rows = conn.execute("SELECT * FROM sa_article_review_receipts WHERE receipt_id=? OR (batch_id=? AND unit_id=?) "
                        "OR (manifest_sha256=? AND unit_id=?)", (rid, batch_id, unit_id, manifest, unit_id)).fetchall()
    if not rows:
        return None
    if len(rows) != 1 or rows[0]["receipt_id"] != rid or _load(rows[0]["approval_json"].encode()).get("request_sha256") != request_hash:
        raise ValueError("relationship_replay_conflict")
    return _stored_receipt(conn, rows[0])[1]


def _stored_receipt(conn, row):
    if row is None:
        raise ValueError("relationship_receipt_unavailable")
    identity = _identity(conn)
    batch = conn.execute("SELECT manifest_sha256 FROM sa_article_review_batches WHERE batch_id=?",
                         (row["batch_id"],)).fetchone()
    value = _load(row["after_json"].encode(), max_bytes=RECEIPT_RECORD_BYTES)
    if type(value) is not dict or set(value) != {"receipt"}:
        raise ValueError("relationship_receipt_corrupt")
    receipt = _parse(ApplyReceipt, value["receipt"], max_bytes=RECEIPT_RECORD_BYTES)
    if (batch is None or batch[0] != row["manifest_sha256"]
            or (row["profile_id"], row["source_store_id"]) != (identity.profile_id, identity.source_store_id)
            or (receipt.receipt_id, receipt.batch_id, receipt.unit_id) !=
               (row["receipt_id"], row["batch_id"], row["unit_id"])):
        raise ValueError("relationship_receipt_corrupt")
    return row, receipt


def _receipt_reference(conn, receipt):
    """Bind a checkpoint locator to the existing SQL owner, never grant authority."""
    receipt = _parse(ApplyReceipt, _dump(receipt), max_bytes=RECEIPT_RECORD_BYTES)
    row, stored = _stored_receipt(conn, conn.execute(
        "SELECT * FROM sa_article_review_receipts WHERE receipt_id=?", (receipt.receipt_id,)).fetchone())
    if stored != receipt:
        raise ValueError("relationship_receipt_changed")
    return _dump(ReceiptReference(receipt_id=receipt.receipt_id, batch_id=receipt.batch_id,
        unit_id=receipt.unit_id, manifest_sha256=row["manifest_sha256"],
        receipt_sha256=_sha(_bytes(_dump(receipt), max_bytes=RECEIPT_RECORD_BYTES))))


def _hydrate_receipt(conn, reference):
    reference = _parse(ReceiptReference, reference)
    row, receipt = _stored_receipt(conn, conn.execute(
        "SELECT * FROM sa_article_review_receipts WHERE receipt_id=?", (reference.receipt_id,)).fetchone())
    if ((reference.batch_id, reference.unit_id, reference.manifest_sha256) !=
            (row["batch_id"], row["unit_id"], row["manifest_sha256"])
            or reference.receipt_sha256 != _sha(_bytes(_dump(receipt), max_bytes=RECEIPT_RECORD_BYTES))):
        raise ValueError("relationship_receipt_changed")
    return receipt


def _save_receipt(conn, receipt, identity, manifest, request_hash, at):
    # Citation JSON is embedded in SQL row JSON, then in RowSnapshot.data_json:
    # two additional string encodings can expand a 1 MiB answer by up to 4x,
    # before fixed row metadata. Old before-images have an independent budget.
    # Check the ENTIRE wrapper (before + after + focus + metadata) against 16 MiB;
    # this is bounded receipt headroom, not a larger canonical model allowance.
    receipt = _parse(ApplyReceipt, _dump(receipt), max_bytes=RECEIPT_RECORD_BYTES)
    before = _bytes(dict(rows=[_dump(r) for r in receipt.before]), max_bytes=RECEIPT_RECORD_BYTES).decode()
    after = _bytes(dict(receipt=_dump(receipt)), max_bytes=RECEIPT_RECORD_BYTES).decode()
    conn.execute("INSERT INTO sa_article_review_receipts "
        "(receipt_id,profile_id,source_store_id,manifest_sha256,batch_id,unit_id,stock_link_ids_json,background_relation_ids_json,"
        "before_json,after_json,focus_json,approval_json,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (receipt.receipt_id, identity.profile_id, identity.source_store_id, manifest, receipt.batch_id, receipt.unit_id,
         _json({s.logical_id: s.link_id for s in receipt.stock_link_ids}),
         _json({b.logical_id: b.relation_id for b in receipt.background_relation_ids}),
         before, after,
         _json(_dump(receipt.focus)), _json(dict(request_sha256=request_hash)), at))


def apply_review_unit(conn, *, decision: ValidatedDecision, authorization: dict,
                      expected_fingerprint: str, replay_key: str, now: datetime) -> ApplyReceipt:
    return _apply_review_unit(conn, decision=decision, authorization=authorization,
        expected_fingerprint=expected_fingerprint, replay_key=replay_key, now=now)


def _check_review_group_consistency(decisions):
    claims = {}
    for decision in decisions:
        current = {}
        for item in (*decision.relations, *decision.negative_stock_decisions):
            relation = item.relation if hasattr(item, "relation") else item.decision
            target = relation.target
            identity = ("stock", target.identity_id) if target.identity_id else (target.level, target.target_key)
            key = (relation.article_id, identity)
            classification = relation.relationship if hasattr(item, "relation") else "negative_stock"
            current.setdefault(key, set()).add((classification, relation.role, relation.subtype))
        for item in (*decision.abstentions, *decision.missing_targets):
            target = item.target
            identity = ("stock", target.identity_id) if target.identity_id else (target.level, target.target_key)
            key = (item.article_id, identity)
            if key in current and current[key] != {("undecided", None, None)}:
                raise ValueError("relationship_group_conflicting_decisions")
            current[key] = {("undecided", None, None)}
        # Event/period bindings may differ; the shared article's classification
        # and roles must agree. Keep valid multi-relation decisions intact.
        for key, value in current.items():
            if key in claims and claims[key] != value:
                raise ValueError("relationship_group_conflicting_decisions")
            claims[key] = value


def _review_changes(conn, *, packet, frozen, decision, dossiers, check_selection=True):
    """Read-only relationship admission shared by preview and the writer."""
    _check_review_group_consistency((decision,))
    if has_only_undecided_targets(decision):
        raise ValueError("relationship_no_decidable_actions")
    if check_selection:
        _selected(conn, frozen)
    context, _ = _project(packet, decision.unit_id)
    for period in context["periods"]:
        read_relationship_authority(conn, period_id=period["period_id"])
    results = (*decision.relations, *decision.negative_stock_decisions)
    if any(item.eligibility.outcome == "exception" for item in results):
        raise ValueError("relationship_protected_or_evidence_exception")
    by_article = {d.article_id: d for d in dossiers}
    event = next((e for e in packet.events if e.event_id == decision.unit_id), None)
    positives, negatives = [], []
    for item in results:
        rel = item.relation if hasattr(item, "relation") else item.decision
        _target(conn, rel.target)
        stock = item.eligibility.action in {"stock_link", "stock_suppression"}
        reasons = _protected(rel, context, by_article[rel.article_id], stock=stock)
        if stock:
            article = next(a for a in packet.articles if a.article_id == rel.article_id)
            reasons += _stock_reasons(rel, packet, article, event, context.get("candidate_query", {}).get("window_days"))
        if reasons:
            raise ValueError("relationship_protected_or_unadmitted")
        if item.eligibility.action == "stock_suppression":
            candidates = _matching_stock_links(packet, rel)
            if candidates and (not frozen.allow_corrections or any(int(s.link_id) not in frozen.selected_stock_link_ids for s in candidates)):
                raise ValueError("relationship_selected_stock_correction_required")
            if not candidates and not frozen.allow_additions:
                raise ValueError("relationship_additions_not_authorized")
            negatives.append(rel)
        elif item.eligibility.action == "stock_link":
            current = _current_stock(conn, _stock_binding(packet, rel, reuse=True))
            if current is not None and (current["article_id"], current["role"]) != (rel.article_id, rel.role) and (
                    not frozen.allow_corrections or current["link_id"] not in frozen.selected_stock_link_ids):
                raise ValueError("relationship_selected_stock_correction_required")
            if current is None and not frozen.allow_additions:
                raise ValueError("relationship_additions_not_authorized")
            positives.append((item.eligibility.action, rel))
        elif item.eligibility.action != "none":
            current = _current_background(conn, rel)
            same = current is not None and current["tier"] == rel.relationship and (
                current["source_version_sha256"] == by_article[rel.article_id].source_version_sha256)
            if current is not None and not same and (not frozen.allow_corrections
                    or current["relation_id"] not in frozen.selected_background_relation_ids):
                raise ValueError("relationship_selected_background_correction_required")
            if current is None and not frozen.allow_additions:
                raise ValueError("relationship_additions_not_authorized")
            positives.append((item.eligibility.action, rel))
    return positives, negatives


def _require_review_refs(conn, store, batch, unit, closure, *, read_only=False):
    require = store._require_readonly_refs if read_only else store._require_refs
    batch_digests = {batch["manifest_sha256"], _sha(batch["authorization_json"].encode())}
    require(conn, "unit", unit_owner_id(batch["batch_id"], unit["unit_id"]),
            {sha: ref for sha, ref in closure.items() if sha not in batch_digests})
    require(conn, "batch", batch["batch_id"],
            {sha: ref for sha, ref in closure.items() if sha in batch_digests})


def preview_review_unit(conn, *, decision, authorization, expected_fingerprint, now):
    """Validate retained proof and write permissions without preparing or writing."""
    prepared = _prepare_review(decision, authorization, expected_fingerprint, prepare_assets=False)
    store, batch, unit, frozen, dossiers, closure, decision, _, parent = prepared
    store._check_connection(conn)
    current_batch = conn.execute("SELECT * FROM sa_article_review_batches WHERE batch_id=?", (batch["batch_id"],)).fetchone()
    current_unit = conn.execute("SELECT * FROM sa_article_review_units WHERE batch_id=? AND unit_id=?", (batch["batch_id"], decision.unit_id)).fetchone()
    if current_batch is None or current_unit is None or dict(current_batch) != batch or dict(current_unit) != unit:
        raise ValueError("relationship_journal_changed")
    _require_review_refs(conn, store, batch, unit, closure, read_only=True)
    if parent is not None:
        current_parent = conn.execute("SELECT * FROM sa_article_review_batches WHERE batch_id=?", (parent["batch_id"],)).fetchone()
        row = conn.execute("SELECT cancellation_requested FROM sa_article_review_units WHERE batch_id=? AND unit_id=?",
                           (parent["batch_id"], decision.unit_id)).fetchone()
        if (current_parent is None or dict(current_parent) != parent
                or parent["state"] not in {"prepared", "running"} or row is None or row[0]):
            raise ValueError("relationship_parent_not_authorized")
    if (batch["state"] not in {"prepared", "running"} or unit["state"] != "validated"
            or unit["cancellation_requested"] or batch["expires_at"] is not None
            and datetime.fromisoformat(batch["expires_at"]) <= now):
        raise ValueError("relationship_unit_not_authorized")
    packet = freeze_review_input(conn, scope=frozen.packet.scope,
        profile_id=decision.profile_id, source_store_id=decision.source_store_id)
    versions = tuple(v for d in dossiers for v in d.provenance.fingerprint_image_versions)
    if decision_fingerprint(packet, unit_id=decision.unit_id, image_versions=versions) != expected_fingerprint:
        raise ValueError("relationship_stale_sources_or_authority")
    _review_changes(conn, packet=packet, frozen=frozen, decision=decision, dossiers=dossiers)


def apply_review_group(conn, *, requests: tuple[dict, ...], now: datetime) -> tuple[ApplyReceipt, ...]:
    """Atomic promotion group. Prepare IO once, fence every source before writes."""
    if conn.in_transaction or not requests or len(requests) > 100:
        raise ValueError("relationship_group_invalid")
    prepared = tuple(_prepare_review(r["decision"], r["authorization"], r["expected_fingerprint"]) for r in requests)
    if len({(p[1]["batch_id"], p[3].unit_id) for p in prepared}) != len(prepared):
        raise ValueError("relationship_group_duplicate_unit")
    _check_review_group_consistency(p[6] for p in prepared)
    from src.sa.article_relationship_projection import _prepare_relationship_refresh
    refresh = _prepare_relationship_refresh(conn)
    with _write(conn):
        packets = []
        for p, request in zip(prepared, requests):
            store, _, _, frozen, dossiers, _, decision, _, _ = p
            store._check_connection(conn)
            packet = freeze_review_input(conn, scope=frozen.packet.scope,
                profile_id=decision.profile_id, source_store_id=decision.source_store_id)
            versions = tuple(v for d in dossiers for v in d.provenance.fingerprint_image_versions)
            # A wholly replayed group needs no new source authorization.
            replayed = conn.execute("SELECT 1 FROM sa_article_review_receipts WHERE batch_id=? AND unit_id=?",
                                   (p[1]["batch_id"], decision.unit_id)).fetchone()
            if not replayed:
                if decision_fingerprint(packet, unit_id=decision.unit_id, image_versions=versions) != request["expected_fingerprint"]:
                    raise ValueError("relationship_stale_sources_or_authority")
                _selected(conn, frozen)
            packets.append(packet)
        return tuple(_apply_review_unit(conn, **request, now=now, _prepared=p,
            _refresh=refresh, _packet=packet, _group=True) for request, p, packet in zip(requests, prepared, packets))


def _apply_review_unit(conn, *, decision, authorization, expected_fingerprint, replay_key, now,
                       _prepared=None, _refresh=None, _packet=None, _group=False):
    if conn.in_transaction and not _group:
        raise ValueError("relationship_caller_must_be_outside_transaction")
    at, replay_key = _time(now), _key(replay_key)
    store, batch, unit, frozen, dossiers, closure, decision, provenance, parent = (
        _prepared if _prepared is not None else _prepare_review(decision, authorization, expected_fingerprint))
    # State changes are expected after commit, not part of replay payload identity.
    request_hash = _hash([batch["batch_id"], batch["manifest_sha256"], batch["authorization_json"],
        unit["unit_id"], unit["input_sha256"], unit["result_sha256"], _dump(decision), expected_fingerprint, replay_key])
    rid = _receipt_id(store.identity, replay_key, "model")
    from src.sa.article_relationship_projection import (
        _prepare_relationship_refresh, _projection_state, _refresh_projection_delta,
    )
    prepared = _refresh if _refresh is not None else (_prepare_relationship_refresh(conn) if any(
        r.eligibility.action in {"stock_link", "stock_suppression"} for r in (*decision.relations, *decision.negative_stock_decisions)) else None)
    with nullcontext() if _group else _write(conn):
        store._check_connection(conn)
        current_batch = conn.execute("SELECT * FROM sa_article_review_batches WHERE batch_id=?", (batch["batch_id"],)).fetchone()
        current_unit = conn.execute("SELECT * FROM sa_article_review_units WHERE batch_id=? AND unit_id=?", (batch["batch_id"], decision.unit_id)).fetchone()
        if dict(current_batch) != batch or dict(current_unit) != unit:
            raise ValueError("relationship_journal_changed")
        _require_review_refs(conn, store, batch, unit, closure)
        previous = _replay(conn, rid, request_hash, batch_id=batch["batch_id"], unit_id=decision.unit_id, manifest=batch["manifest_sha256"])
        if previous:
            return previous
        if parent is not None:
            current_parent = conn.execute("SELECT * FROM sa_article_review_batches WHERE batch_id=?", (parent["batch_id"],)).fetchone()
            parent_unit = conn.execute("SELECT cancellation_requested FROM sa_article_review_units WHERE batch_id=? AND unit_id=?",
                                       (parent["batch_id"], decision.unit_id)).fetchone()
            if (current_parent is None or dict(current_parent) != parent
                    or parent["state"] not in {"prepared", "running"}
                    or parent_unit is None or parent_unit[0]):
                raise ValueError("relationship_parent_not_authorized")
        if (batch["state"] not in {"prepared", "running"} or unit["state"] != "validated"
                or unit["cancellation_requested"] or current_batch["expires_at"] is not None
                and datetime.fromisoformat(current_batch["expires_at"]) <= now):
            raise ValueError("relationship_unit_not_authorized")
        packet = _packet if _packet is not None else freeze_review_input(conn, scope=frozen.packet.scope,
            profile_id=decision.profile_id, source_store_id=decision.source_store_id)
        versions = tuple(v for d in dossiers for v in d.provenance.fingerprint_image_versions)
        if decision_fingerprint(packet, unit_id=decision.unit_id, image_versions=versions) != expected_fingerprint:
            raise ValueError("relationship_stale_sources_or_authority")
        # Group selections were fenced together before any group writes. An
        # identical earlier correction may now have revoked the selected row.
        positives, negatives = _review_changes(conn, packet=packet, frozen=frozen,
            decision=decision, dossiers=dossiers, check_selection=not _group)
        by_article = {d.article_id: d for d in dossiers}
        stock_bindings = [_stock_binding(packet, r, reuse=True) for kind, r in positives if kind == "stock_link"]
        focus_periods = tuple(sorted({r.target.period_id for r in negatives} |
            {r.target.period_id for kind, r in positives if kind == "stock_link"}))
        focus_before = _projection_state(conn, period_ids=focus_periods, prepared=prepared)
        did = uuid4().hex
        before, after, stock_ids, background_ids, revoked_stock, revoked_background = [], [], [], [], [], []
        refresh, changed = set(), False
        _insert_decision(conn, did=did, batch_id=batch["batch_id"], unit_id=decision.unit_id, origin="model", at=at,
            output=dict(schema_version=1, validated_decision=_dump(decision), stock_bindings=stock_bindings,
                 provenance=_dump(provenance), evidence_digests=tuple(closure)))
        for negative in negatives:
            candidates = _matching_stock_links(packet, negative)
            if candidates and (not frozen.allow_corrections or any(int(s.link_id) not in frozen.selected_stock_link_ids for s in candidates)):
                raise ValueError("relationship_selected_stock_correction_required")
            if not candidates and not frozen.allow_additions:
                raise ValueError("relationship_additions_not_authorized")
            for selected in candidates:
                before.append(selected.before_image)
                conn.execute("UPDATE sa_pick_article_links SET revoked_at=? WHERE link_id=?", (at, int(selected.link_id)))
                revoked_stock.append(int(selected.link_id))
            _suppression(conn, article_id=negative.article_id, target=negative.target, kind="stock", role=negative.role,
                subtype=negative.subtype, event_id=negative.event_id, version=by_article[negative.article_id].source_version_sha256,
                decision_id=did, actor="model", blocks=True)
            refresh.add(negative.target.period_id)
            changed = True
        for kind, rel in positives:
            version = by_article[rel.article_id].source_version_sha256
            if kind == "stock_link":
                binding = _stock_binding(packet, rel, reuse=True)
                current = _current_stock(conn, binding)
                supersedes = None
                if current is not None and (current["article_id"], current["role"]) == (rel.article_id, rel.role):
                    stock_ids.append(StockID(logical_id=binding["logical_id"], link_id=current["link_id"]))
                    if conn.execute("PRAGMA user_version").fetchone()[0] == 14:
                        conn.execute("INSERT INTO sa_link_content_reviews VALUES(?,?,?)", (current["link_id"], did, at))
                    continue
                if current is not None:
                    if not frozen.allow_corrections or current["link_id"] not in frozen.selected_stock_link_ids:
                        raise ValueError("relationship_selected_stock_correction_required")
                    supersedes = current["link_id"]
                    before.append(_snapshot("sa_pick_article_links", current))
                    conn.execute("UPDATE sa_pick_article_links SET revoked_at=? WHERE link_id=?", (at, supersedes))
                    revoked_stock.append(supersedes)
                    _suppression(conn, article_id=current["article_id"], target=rel.target, kind="stock", role=current["role"],
                        subtype=rel.subtype, event_id=rel.event_id,
                        version=by_article[current["article_id"]].source_version_sha256 if current["article_id"] in by_article else
                            _hash(_source(_article(conn.execute("SELECT * FROM sa_articles WHERE article_id=?", (current["article_id"],)).fetchone()))),
                        decision_id=did, actor="model", blocks=True)
                elif not frozen.allow_additions:
                    raise ValueError("relationship_additions_not_authorized")
                codes = ["llm_validated", "substantive_true", "update_" + rel.subtype] if rel.role == "update" else ["llm_validated", "substantive_true"]
                from src.sa.article_link_writer import insert_stock_link
                lid = insert_stock_link(conn, lineage_id=binding["lineage_id"], article_id=rel.article_id,
                    role=rel.role, anchor=binding["event_anchor_date"], source="auto", codes=codes, at=at,
                    period_id=rel.target.period_id, supersedes=supersedes, writer="review")
                conn.execute("INSERT INTO sa_article_link_provenance(link_id,model_decision_id) VALUES (?,?)", (lid, did))
                stock_ids.append(StockID(logical_id=binding["logical_id"], link_id=lid))
                after.append(_snapshot("sa_pick_article_links", conn.execute("SELECT * FROM sa_pick_article_links WHERE link_id=?", (lid,)).fetchone()))
                refresh.add(rel.target.period_id)
            else:
                current = _current_background(conn, rel)
                logical = _background_key(rel)
                if current is not None and current["tier"] == rel.relationship and current["source_version_sha256"] == version:
                    background_ids.append(BackgroundID(logical_id=logical, relation_id=current["relation_id"]))
                    continue
                supersedes = None
                if current is not None:
                    if not frozen.allow_corrections or current["relation_id"] not in frozen.selected_background_relation_ids:
                        raise ValueError("relationship_selected_background_correction_required")
                    supersedes = current["relation_id"]
                    before.append(_snapshot("sa_article_background_relations", current))
                    conn.execute("UPDATE sa_article_background_relations SET revoked_at=? WHERE relation_id=?", (at, supersedes))
                    revoked_background.append(supersedes)
                    _suppression(conn, article_id=rel.article_id, target=rel.target, kind=current["tier"], role=None, subtype=None,
                        event_id=None, version=current["source_version_sha256"], decision_id=did, actor="model", blocks=False)
                elif not frozen.allow_additions:
                    raise ValueError("relationship_additions_not_authorized")
                relation_id = uuid4().hex
                t = rel.target
                conn.execute("INSERT INTO sa_article_background_relations "
                    "(relation_id,article_id,level,target_key,identity_id,period_id,tier,reason,keypoints,paragraph_refs,image_version_refs,"
                    "model_decision_id,source_version_sha256,supersedes_relation_id,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (relation_id, rel.article_id, t.level, t.target_key, t.identity_id, t.period_id, rel.relationship, rel.reason,
                     _json(rel.keypoints), _json([_dump(r) for r in rel.evidence if r.kind == "paragraph"]),
                     _json([_dump(r) for r in rel.evidence if r.kind == "image"]), did, version, supersedes, at))
                background_ids.append(BackgroundID(logical_id=logical, relation_id=relation_id))
                after.append(_snapshot("sa_article_background_relations", conn.execute("SELECT * FROM sa_article_background_relations WHERE relation_id=?", (relation_id,)).fetchone()))
            changed = True
        focus_delta = _refresh_projection_delta(conn, before=focus_before,
            period_ids=tuple(sorted(refresh)), at=at, prepared=prepared)
        receipt = ApplyReceipt(receipt_id=rid, status="applied" if changed else "reused" if positives else "audit_only",
            reason="eligible_relationships" if changed else "already_correct" if positives else "audit_only",
            replay_key=replay_key, batch_id=batch["batch_id"], unit_id=decision.unit_id,
            stock_link_ids=tuple(stock_ids), background_relation_ids=tuple(background_ids), before=tuple(before), after=tuple(after),
            revoked_stock_link_ids=tuple(revoked_stock), revoked_background_relation_ids=tuple(revoked_background),
            decision_ids=(did,), provenance=provenance, focus=FocusDelta(**focus_delta, refresh_period_ids=tuple(sorted(refresh))))
        _save_receipt(conn, receipt, store.identity, batch["manifest_sha256"], request_hash, at)
        store.pin(conn, owner_type="decision", owner_id=did, digests=tuple(closure))
        store.pin(conn, owner_type="receipt", owner_id=rid, digests=tuple(closure))
        conn.execute("UPDATE sa_article_review_units SET state=? WHERE batch_id=? AND unit_id=?",
                     ("reused" if receipt.status == "reused" else "applied", batch["batch_id"], decision.unit_id))
        return receipt


def _copy_decision_refs(conn, decision_ids, owner_type, owner_id):
    """Transfer existing retained closure in this transaction; never open assets."""
    for did in decision_ids:
        output = _decision_output(conn, did)
        refs = conn.execute("SELECT r.digest,o.state FROM sa_article_review_refs r "
            "JOIN sa_article_review_objects o ON o.digest=r.digest WHERE r.owner_type='decision' AND r.owner_id=?", (did,)).fetchall()
        if {r["digest"] for r in refs} != set(output["evidence_digests"]) or any(r["state"] not in {"retained", "sealed"} for r in refs):
            raise ValueError("relationship_evidence_closure_unavailable")
        conn.executemany("INSERT OR IGNORE INTO sa_article_review_refs(owner_type,owner_id,digest) VALUES (?,?,?)",
                         ((owner_type, owner_id, r["digest"]) for r in refs))


def _human_journal(conn, identity, action, before, request_id, at):
    request_hash = _hash(["human", _dump(action), _dump(before), request_id])
    rid = _receipt_id(identity, request_id, "human")
    previous = _replay(conn, rid, request_hash)
    if previous:
        return previous, None, None, None, request_hash
    batch_id, uid, did = uuid4().hex, uuid4().hex, uuid4().hex
    conn.execute("INSERT INTO sa_article_review_batches(batch_id,request_id,authorization_json,manifest_sha256,state,created_at) "
        "VALUES (?,?,?,?,'completed',?)", (batch_id, rid, _json(dict(operation="human_relationship", action=_dump(action))), request_hash, at))
    conn.execute("INSERT INTO sa_article_review_units(batch_id,unit_id,input_sha256,stage,state) VALUES (?,?,?,'apply','applied')",
                 (batch_id, uid, request_hash))
    _insert_decision(conn, did=did, batch_id=batch_id, unit_id=uid, origin="human", at=at,
        output=dict(schema_version=1, action=_dump(action), expected_before=_dump(before),
                    evidence_digests=sorted({sha for old in action.selected_decision_ids
                                            for sha in _decision_output(conn, old)["evidence_digests"]})),
        supersedes=action.selected_decision_ids[-1] if action.selected_decision_ids else None)
    if action.selected_decision_ids:
        _copy_decision_refs(conn, action.selected_decision_ids, "decision", did)
    return None, batch_id, uid, did, request_hash


def _human_rows(conn, action):
    stock, background = [], []
    for values, table, key, result in (
            (action.selected_stock_link_ids, "sa_pick_article_links", "link_id", stock),
            (action.selected_background_relation_ids, "sa_article_background_relations", "relation_id", background)):
        if len(set(values)) != len(values):
            raise ValueError("relationship_duplicate_selection")
        for value in values:
            row = conn.execute(f"SELECT * FROM {table} WHERE {key}=?", (value,)).fetchone()
            if row is None or row["revoked_at"] is not None:
                raise ValueError("relationship_selected_row_not_active")
            result.append(dict(row))
    focus = [dict(r) for r in conn.execute("SELECT * FROM sa_article_focus_overrides WHERE period_id=?", (action.target.period_id,))]
    if action.focus_slot is not None:
        focus = [r for r in focus if r.get("slot") == action.focus_slot]
    canonical = None
    if action.review_source is not None and action.role == "entry":
        canonical = tuple(str(r[0]) for r in conn.execute("SELECT DISTINCT canonical_article_id FROM sa_alpha_picks "
            "WHERE lineage_id=? AND canonical_article_id IS NOT NULL ORDER BY canonical_article_id", (action.lineage_id,)))
    return _HumanBefore(stock_links=tuple(stock), background_relations=tuple(background), focus_overrides=tuple(focus),
                        canonical_entry_ids=canonical)


def _human_source(conn, action, background):
    if background:
        return background[0]["source_version_sha256"]
    row = conn.execute("SELECT * FROM sa_articles WHERE article_id=?", (action.article_id,)).fetchone()
    if row is None:
        raise ValueError("relationship_article_not_found")
    return _hash(["sa-review-human-source-v1", _source(_article(row))])


def _human_event_admission(action, stock, projection):
    if (action.kind in {"set_focus", "clear_focus_override", "correct_background", "revoke_background"}
            or action.selected_background_relation_ids or action.target.level != "stock"):
        return
    if action.event_id is None:
        if (action.role is None and action.subtype is None and action.target.period_id is not None
                and action.kind in {"reject_relationship", "accept_proposal", "replace_link"}
                and all(r["role"] is None for r in stock)):
            return
        if not ((action.role, action.subtype) == ("update", "thesis_update")
                and action.kind in {"reject_relationship", "accept_proposal"}
                and (action.kind == "reject_relationship" or stock)
                and all(r["role"] == "update" for r in stock)):
            raise ValueError("relationship_event_role_not_admitted")
        return
    lid = action.lineage_id or (stock[0]["lineage_id"] if len(stock) == 1 else None)
    anchor = action.event_anchor_date or (stock[0]["event_anchor_date"] if len(stock) == 1 else None)
    if lid is None or anchor is None or action.target.period_id is None or action.role is None:
        raise ValueError("relationship_event_not_admitted")
    key = EventKey(lineage_id=lid, period_id=action.target.period_id, role=action.role, event_anchor_date=anchor)
    period = projection.periods[action.target.period_id]
    tranches = [projection.tranches[t] for t in period["tranche_ids"] if lid in projection.tranches[t]["lineage_ids"]]
    expected = None
    if len(tranches) == 1:
        tranche = tranches[0]
        from src.sa.portfolio_action_roles import portfolio_action
        admitted = portfolio_action(period, tranche, anchor, role=action.role)
        if admitted:
            expected = admitted[1]
        elif (action.kind in {"reject_relationship", "accept_proposal"}
                and action.role == "entry" and anchor == tranche["picked_date"]
                and stock and all(r["role"] == "entry" for r in stock)):
            expected = "addition"
    if action.event_id != key.event_id or expected is None or action.subtype != expected:
        raise ValueError("relationship_event_not_admitted")


def _check_review_source(conn, action, stock, projection):
    if (action.kind not in {"link_event_article", "replace_link"} or not action.article_id
            or not action.lineage_id or not action.event_anchor_date or not action.event_id
            or action.target.level != "stock" or not action.target.period_id
            or (action.role, action.subtype) not in {("entry", "entry"), ("exit", "full_exit")}):
        raise ValueError("relationship_event_not_admitted")
    if action.kind == "replace_link" and (len(stock) != 1 or
            (stock[0]["lineage_id"], stock[0]["role"], stock[0]["event_anchor_date"]) !=
            (action.lineage_id, action.role, action.event_anchor_date)):
        raise ValueError("relationship_stale_human_before_image")
    row = conn.execute("SELECT * FROM sa_articles WHERE article_id=?", (action.article_id,)).fetchone()
    if row is None or review_article_identity(_article(row)) != action.review_source:
        raise ValueError("relationship_review_article_changed")
    if conn.execute("SELECT 1 FROM sa_pick_article_decisions WHERE lineage_id=? AND article_id=? AND role=? "
                    "AND event_anchor_date=? AND decision='rejected'", (action.lineage_id, action.article_id,
                        action.role, action.event_anchor_date)).fetchone():
        raise ValueError("relationship_event_article_protected")
    from src.sa.article_relationship_projection import stock_promotion_suppressed
    suppressed = conn.execute("SELECT * FROM sa_article_review_suppressions WHERE released_at IS NULL "
        "AND identity_id=? AND article_id=?", (action.target.identity_id, action.article_id))
    if stock_promotion_suppressed({"suppressions": map(dict, suppressed)}, period=projection.periods[action.target.period_id],
                                  article_id=action.article_id, role=action.role, subtype=action.subtype):
        raise ValueError("relationship_event_article_protected")


def _empty_event_slot(conn, action, projection):
    """A manual first assignment cannot replace existing authority."""
    if (not action.review_source or action.selected_stock_link_ids or action.selected_background_relation_ids
            or action.selected_decision_ids or action.focus_slot or action.tier or action.evidence_codes):
        raise ValueError("relationship_event_not_admitted")
    _human_event_admission(action, (), projection)
    from src.sa_article_reconciliation_store import _current_link
    if _current_link(conn, lineage_id=action.lineage_id, role=action.role, event_anchor_date=action.event_anchor_date):
        raise ValueError("relationship_link_slot_occupied")


def _apply_human(conn, action, before, request_id, at, *, prepared=None):
    identity = _identity(conn)
    request_hash = _hash(["human", _dump(action), _dump(before), request_id])
    rid = _receipt_id(identity, request_id, "human")
    previous = _replay(conn, rid, request_hash)
    if previous:
        return previous
    projection = _target(conn, action.target)
    if action.target.period_id and action.kind not in {"replace_link", "reject_relationship", "revoke_background"}:
        read_relationship_authority(conn, period_id=action.target.period_id)
    actual = _human_rows(conn, action)
    if actual != before:
        raise ValueError("relationship_stale_human_before_image")
    stock, background = before.stock_links, before.background_relations
    if action.review_source is not None:
        _check_review_source(conn, action, stock, projection)
    if action.kind == "link_event_article":
        _empty_event_slot(conn, action, projection)
    else:
        _human_event_admission(action, stock, projection)
    lids = {lid for p in projection.periods.values() if p["security_key"] == action.target.identity_id
        and (action.target.period_id is None or p["period_id"] == action.target.period_id)
        for tid in p["tranche_ids"] for lid in projection.tranches[tid]["lineage_ids"]}
    references = set()
    for row in stock:
        trim_replacement = (action.kind == "replace_link" and row["role"] == "exit"
                            and action.role == "update" and action.subtype == "trim")
        addition_replacement = (action.kind == "replace_link" and row["role"] == "entry"
                                and action.role == "update" and action.subtype == "addition")
        if row["lineage_id"] not in lids or row["role"] != action.role and not (trim_replacement or addition_replacement):
            raise ValueError("relationship_selected_stock_target_mismatch")
        authority = read_link_authority(conn, link_id=row["link_id"])
        references.update(i for i in (authority.model_decision_id, authority.human_decision_id) if i)
    for row in background:
        retiring_stale = (action.kind in {"revoke_background", "reject_relationship"}
            and row["period_id"] is not None and row["period_id"] == action.target.period_id
            and row["identity_id"] != action.target.identity_id
            and row["level"] == action.target.level == "stock" and row["article_id"] == action.article_id)
        if (row["article_id"], row["level"], row["target_key"], row["identity_id"], row["period_id"]) != (
                action.article_id, action.target.level, action.target.target_key, action.target.identity_id, action.target.period_id) and not retiring_stale:
            raise ValueError("relationship_selected_background_target_mismatch")
        references.update(i for i in (row["model_decision_id"], row["human_decision_id"]) if i)
    if len(set(action.selected_decision_ids)) != len(action.selected_decision_ids) or references != set(action.selected_decision_ids):
        raise ValueError("relationship_selected_decision_mismatch")
    if action.kind in {"set_focus", "clear_focus_override"}:
        from src.sa.article_link_schema import FOCUS_SLOTS
        if action.focus_slot not in FOCUS_SLOTS or conn.execute("PRAGMA user_version").fetchone()[0] != 14:
            raise ValueError("relationship_focus_slot_required")
        if action.target.level != "stock" or action.target.period_id is None or background:
            raise ValueError("relationship_focus_requires_stock_period")
        if action.kind == "set_focus" and action.article_id is not None:
            roles = {"entry"} if action.focus_slot == "entry_main" else {"exit"} if action.focus_slot == "exit_main" else {None, "entry", "exit", "update"}
            if (not any(r["article_id"] == action.article_id and r["role"] in roles for r in stock)
                    or action.focus_slot == "exit_main" and projection.periods[action.target.period_id]["state"] != "closed"):
                raise ValueError("relationship_focus_requires_selected_stock_link")
        if action.kind == "clear_focus_override" and not before.focus_overrides:
            raise ValueError("relationship_focus_override_missing")
    elif action.article_id is None:
        raise ValueError("relationship_article_required")
    if action.kind in {"correct_background", "revoke_background"} and (len(background) != 1 or stock):
        raise ValueError("relationship_selected_background_required")
    if action.kind == "correct_background" and action.tier is None:
        raise ValueError("relationship_background_tier_required")
    if action.kind == "accept_proposal" and (not stock and not background or any(r["article_id"] != action.article_id for r in stock)):
        raise ValueError("relationship_selected_proposal_required")
    if action.kind == "replace_link" and (len(stock) != 1 or background or action.target.period_id is None):
        raise ValueError("relationship_selected_stock_required")
    if (action.kind == "reject_relationship" and action.target.level == "stock" and not background
            and action.role is None and (action.target.period_id is None or action.subtype is not None)):
        raise ValueError("relationship_rejection_role_required")
    if action.article_id is not None and conn.execute("SELECT 1 FROM sa_articles WHERE article_id=?", (action.article_id,)).fetchone() is None:
        raise ValueError("relationship_article_not_found")
    refresh = tuple(sorted(pid for pid, period in projection.periods.items()
        if period["security_key"] == action.target.identity_id
        and (action.target.period_id is None or pid == action.target.period_id)
    )) if action.target.level == "stock" and action.kind not in {"correct_background", "revoke_background"} and not background else ()
    from src.sa.article_relationship_projection import _projection_state, _refresh_projection_delta
    projection_before = _projection_state(conn, period_ids=refresh, prepared=prepared,
        allow_stale_identity=action.kind in {"replace_link", "reject_relationship"})
    _, batch, uid, did, request_hash = _human_journal(conn, identity, action, before, request_id, at)
    revoked_stock, revoked_background, stock_ids, background_ids = [], [], [], []
    if action.kind == "link_event_article":
        from src.sa.article_link_writer import insert_stock_link
        link_id = insert_stock_link(conn, lineage_id=action.lineage_id, article_id=action.article_id,
            role=action.role, anchor=action.event_anchor_date, source="user", codes=("human_review",),
            at=at, period_id=action.target.period_id, writer="human")
        stock_ids.append(StockID(logical_id=_hash(["human-stock", _dump(action)]), link_id=link_id))
        if action.role == "entry":
            from src.sa_article_reconciliation_store import project_entry_article
            article = conn.execute("SELECT * FROM sa_articles WHERE article_id=?", (action.article_id,)).fetchone()
            project_entry_article(conn, lineage_id=action.lineage_id, article=article, linked_at=at)
    elif action.kind == "accept_proposal":
        for row in stock:
            authority = read_link_authority(conn, link_id=row["link_id"])
            if authority.model_owned:
                conn.execute("UPDATE sa_article_link_provenance SET human_decision_id=? WHERE link_id=?", (did, row["link_id"]))
            else:
                conn.execute("UPDATE sa_pick_article_links SET link_source='user' WHERE link_id=?", (row["link_id"],))
            stock_ids.append(StockID(logical_id=_hash(["human-stock", row["link_id"]]), link_id=row["link_id"]))
            if conn.execute("PRAGMA user_version").fetchone()[0] == 14:
                conn.execute("INSERT INTO sa_link_content_reviews VALUES(?,?,?)", (row["link_id"], did, at))
        for row in background:
            conn.execute("UPDATE sa_article_background_relations SET human_decision_id=? WHERE relation_id=?", (did, row["relation_id"]))
            background_ids.append(BackgroundID(logical_id=_hash(["human-background", row["relation_id"]]), relation_id=row["relation_id"]))
    elif action.kind in {"replace_link", "reject_relationship"} and not background:
        for row in stock:
            if action.kind == "reject_relationship" and row["article_id"] != action.article_id:
                raise ValueError("relationship_selected_article_mismatch")
            conn.execute("UPDATE sa_pick_article_links SET revoked_at=? WHERE link_id=?", (at, row["link_id"]))
            revoked_stock.append(row["link_id"])
            old_action = action.model_copy(update={"article_id": row["article_id"]})
            _suppression(conn, article_id=row["article_id"], target=action.target, kind="stock", role=row["role"],
                subtype=action.subtype, event_id=action.event_id, version=_human_source(conn, old_action, ()), decision_id=did, actor=action.actor, blocks=True)
        if action.kind == "replace_link":
            row = stock[0]
            codes = action.evidence_codes or ("human_review",)
            if action.role == "update":
                codes = tuple(sorted(set(codes) | {"update_" + action.subtype}))
            from src.sa.article_link_writer import insert_stock_link
            link_id = insert_stock_link(conn, lineage_id=row["lineage_id"], article_id=action.article_id,
                role=action.role, anchor=row["event_anchor_date"], source="user", codes=codes, at=at,
                period_id=action.target.period_id, supersedes=row["link_id"], writer="human")
            stock_ids.append(StockID(logical_id=_hash(["human-stock", _dump(action)]), link_id=link_id))
            if action.role == "entry":
                from src.sa_article_reconciliation_store import project_entry_article
                article_row = conn.execute("SELECT * FROM sa_articles WHERE article_id=?", (action.article_id,)).fetchone()
                project_entry_article(conn, lineage_id=row["lineage_id"], article=article_row, linked_at=at)
        else:
            _suppression(conn, article_id=action.article_id, target=action.target,
                kind="stock" if action.target.level == "stock" else action.tier or "background", role=action.role,
                subtype=action.subtype, event_id=action.event_id, version=_human_source(conn, action, background),
                decision_id=did, actor=action.actor, blocks=action.target.level == "stock")
    elif action.kind in {"correct_background", "revoke_background", "reject_relationship"}:
        row = background[0]
        conn.execute("UPDATE sa_article_background_relations SET revoked_at=? WHERE relation_id=?", (at, row["relation_id"]))
        revoked_background.append(row["relation_id"])
        _suppression(conn, article_id=row["article_id"], target=action.target, kind=row["tier"], role=None, subtype=None,
            event_id=None, version=row["source_version_sha256"], decision_id=did, actor=action.actor, blocks=False)
        if action.kind == "correct_background":
            new = dict(row, relation_id=uuid4().hex, tier=action.tier, reason=action.reason, human_decision_id=did,
                       supersedes_relation_id=row["relation_id"], created_at=at, revoked_at=None)
            columns = tuple(row)
            conn.execute("INSERT INTO sa_article_background_relations (" + ",".join(columns) + ") VALUES (" +
                         ",".join("?" for _ in columns) + ")", tuple(new[c] for c in columns))
            background_ids.append(BackgroundID(logical_id=_hash(["human-background", _dump(action)]), relation_id=new["relation_id"]))
    elif action.kind == "set_focus":
        from src.sa.article_link_schema import focus_key
        revision = before.focus_overrides[0]["revision"] + 1 if before.focus_overrides else 1
        conn.execute("INSERT INTO sa_article_focus_overrides(override_id,period_id,slot,article_id,explicit_none,actor,revision,released_at) "
            "VALUES (?,?,?,?,?,?,?,NULL) ON CONFLICT(period_id,slot) DO UPDATE SET article_id=excluded.article_id,"
            "explicit_none=excluded.explicit_none,actor=excluded.actor,revision=excluded.revision,released_at=NULL",
            (focus_key(action.target.period_id, action.focus_slot), action.target.period_id, action.focus_slot,
             action.article_id, int(action.article_id is None), action.actor, revision))
    else:
        conn.execute("UPDATE sa_article_focus_overrides SET released_at=?,revision=revision+1,actor=? WHERE period_id=? AND slot=?",
                     (at, action.actor, action.target.period_id, action.focus_slot))
    focus_before = tuple(_snapshot("sa_article_focus_overrides", r) for r in before.focus_overrides)
    focus_after = tuple(_snapshot("sa_article_focus_overrides", r) for r in conn.execute(
        "SELECT * FROM sa_article_focus_overrides WHERE period_id=?", (action.target.period_id,))
        if action.focus_slot is None or r["slot"] == action.focus_slot)
    after = []
    for table, key, ids in (("sa_pick_article_links", "link_id", [*action.selected_stock_link_ids, *(s.link_id for s in stock_ids)]),
                           ("sa_article_background_relations", "relation_id", [*action.selected_background_relation_ids, *(b.relation_id for b in background_ids)])):
        after.extend(_snapshot(table, conn.execute(f"SELECT * FROM {table} WHERE {key}=?", (i,)).fetchone()) for i in dict.fromkeys(ids))
    focus_delta = _refresh_projection_delta(conn, before=projection_before, period_ids=refresh, at=at, prepared=prepared)
    receipt = ApplyReceipt(receipt_id=rid, status="applied", reason="explicit_human_action", replay_key=request_id,
        batch_id=batch, unit_id=uid, decision_ids=(did,), stock_link_ids=tuple(stock_ids), background_relation_ids=tuple(background_ids),
        before=tuple([*(_snapshot("sa_pick_article_links", r) for r in stock),
                      *(_snapshot("sa_article_background_relations", r) for r in background)]), after=tuple(after),
        revoked_stock_link_ids=tuple(revoked_stock), revoked_background_relation_ids=tuple(revoked_background),
        focus=FocusDelta(before=focus_before + focus_delta["before"], after=focus_after + focus_delta["after"],
                         refresh_period_ids=refresh))
    _save_receipt(conn, receipt, identity, request_hash, request_hash, at)
    if action.selected_decision_ids:
        _copy_decision_refs(conn, action.selected_decision_ids, "receipt", rid)
    return receipt


def apply_human_relationship(conn, *, action: dict, expected_before: dict,
                             request_id: str, now: datetime) -> ApplyReceipt:
    """Explicit operator authority. Callers must authenticate outside this module."""
    at, request_id = _time(now), _key(request_id)
    from src.sa.article_relationship_projection import _prepare_relationship_refresh
    if type(action) is dict and action.get("kind") in {"legacy_accept", "legacy_reject"}:
        action = _parse(_LegacyAction, action)
        prepared = _prepare_relationship_refresh(conn)
        with _write(conn):
            if expected_before != _legacy_before(conn, action):
                raise ValueError("relationship_stale_human_before_image")
            response = _apply_legacy(conn, action, request_id, at, prepared=prepared)
            return ApplyReceipt(receipt_id=request_id, status="reused" if response["idempotent"] else "applied",
                reason="legacy_human_action", replay_key=request_id, legacy_response_json=_json(response))
    action, before = _parse(HumanAction, action), _parse(_HumanBefore, expected_before)
    prepared = (_prepare_relationship_refresh(conn) if action.target.level == "stock"
        and action.kind not in {"correct_background", "revoke_background"} and not action.selected_background_relation_ids else None)
    with _write(conn):
        return _apply_human(conn, action, before, request_id, at, prepared=prepared)


def _legacy_bound(conn):
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version < 13:
        validate_review_schema(conn, installed=False)
        return False
    validate_review_schema(conn, installed=True)
    if conn.execute("SELECT 1 FROM sa_article_review_identity").fetchone():
        _identity(conn)
        return True
    if any(conn.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() for table in (
            "sa_article_link_provenance", "sa_article_review_decisions", "sa_article_background_relations",
            "sa_article_review_suppressions", "sa_article_focus_overrides")):
        raise ValueError("relationship_unbound_model_authority")
    return False


def _legacy_before(conn, action):
    result = dict(links=[dict(r) for r in conn.execute("SELECT * FROM sa_pick_article_links WHERE lineage_id=? ORDER BY link_id", (action.lineage_id,))],
        rejections=[dict(r) for r in conn.execute("SELECT * FROM sa_pick_article_decisions WHERE lineage_id=? ORDER BY decision_id", (action.lineage_id,))])
    if conn.execute("PRAGMA user_version").fetchone()[0] in (13, 14):
        result["provenance"] = [dict(r) for r in conn.execute("SELECT p.* FROM sa_article_link_provenance p JOIN sa_pick_article_links l "
            "ON l.link_id=p.link_id WHERE l.lineage_id=? ORDER BY p.link_id", (action.lineage_id,))]
    return result


def legacy_human_relationship(conn, *, action: dict) -> dict:
    """Compatibility adapter only; acquires no nested writer transaction."""
    if conn.in_transaction:
        raise ValueError("relationship_caller_must_be_outside_transaction")
    parsed = _parse(_LegacyAction, action)
    conn.execute("BEGIN")
    try:
        before = _legacy_before(conn, parsed)
    finally:
        conn.rollback()
    receipt = apply_human_relationship(conn, action=_dump(parsed), expected_before=before,
                                       request_id=uuid4().hex, now=datetime.now(timezone.utc))
    return _load(receipt.legacy_response_json.encode())


def _protect_legacy_model(conn, current, action, request_id, at, *, prepared=None):
    authority = read_link_authority(conn, link_id=current["link_id"])
    if not authority.model_owned:
        return
    data = _decision_output(conn, authority.model_decision_id)
    binding = next((b for b in data.get("stock_bindings", []) if (b["lineage_id"], b["article_id"], b["role"], b["event_anchor_date"]) ==
        (current["lineage_id"], current["article_id"], current["role"], current["event_anchor_date"])), None)
    if binding is None:
        raise ValueError("relationship_provenance_identity_mismatch")
    target = ResearchTarget.model_validate(binding["target"])
    _target(conn, target)
    if authority.human_protected:
        return
    human = HumanAction(kind="accept_proposal", target=target,
        article_id=action.article_id, role=action.role, subtype=binding["subtype"], event_id=binding["event_id"],
        selected_stock_link_ids=(current["link_id"],), selected_background_relation_ids=(),
        selected_decision_ids=(authority.model_decision_id,), reason="Explicit legacy human acceptance", actor="operator")
    _apply_human(conn, human, _human_rows(conn, human), request_id, at, prepared=prepared)


def _refresh_legacy_period(conn, lineage_id, at, *, prepared=None):
    from src.sa.article_relationship_projection import refresh_relationship_projections
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sa_holding_period_members'").fetchone():
        period_ids = tuple(r[0] for r in conn.execute(
            "SELECT period_id FROM sa_holding_period_members WHERE lineage_id=? ORDER BY period_id", (lineage_id,)))
        refresh_relationship_projections(conn, period_ids=period_ids, at=at, prepared=prepared)


def _apply_legacy(conn, action, request_id, at, *, prepared=None):
    from src import sa_article_reconciliation_store as legacy

    bound = _legacy_bound(conn)
    event = legacy._find_event(conn, lineage_id=action.lineage_id, role=action.role, event_anchor_date=action.event_anchor_date)
    if not event["event_anchor_date"]:
        raise ValueError("missing event anchor cannot be accepted or rejected")
    if action.kind == "legacy_reject":
        if action.role not in {"entry", "exit"}:
            raise ValueError("invalid rejection role")
        if conn.execute("SELECT 1 FROM sa_articles WHERE article_id=?", (action.article_id,)).fetchone() is None:
            raise ValueError("article not found")
        conn.execute("INSERT OR IGNORE INTO sa_pick_article_decisions "
            "(lineage_id,article_id,role,event_anchor_date,decision,reason_code,decided_at) VALUES (?,?,?,?,'rejected',?,?)",
            (action.lineage_id, action.article_id, action.role, event["event_anchor_date"], action.reason_code, at))
        did = conn.execute("SELECT decision_id FROM sa_pick_article_decisions WHERE lineage_id=? AND article_id=? AND role=? AND event_anchor_date=?",
            (action.lineage_id, action.article_id, action.role, event["event_anchor_date"])).fetchone()[0]
        _refresh_legacy_period(conn, action.lineage_id, at, prepared=prepared)
        return dict(status="ok", decision_id=int(did), idempotent=True)
    if action.role == "update" and event["reason_code"] != "holding_update_requires_preview":
        raise ValueError("update must be an admitted position-size event")
    article, evaluation = legacy._evaluation_for_article(conn, event, action.article_id)
    current = legacy._current_link(conn, lineage_id=action.lineage_id, role=action.role, event_anchor_date=event["event_anchor_date"])
    if action.role == "update" and action.replace_link_id is not None:
        replacement = conn.execute("SELECT * FROM sa_pick_article_links WHERE link_id=?", (action.replace_link_id,)).fetchone()
        if (not replacement or replacement["lineage_id"] != action.lineage_id
                or replacement["event_anchor_date"] != event["event_anchor_date"]
                or replacement["role"] not in ({"entry", "update"} if event["subtype"] == "addition" else {"exit", "update"})):
            raise ValueError("replace_link_id must belong to the same lineage and event anchor")
        replay = current is not None and current["supersedes_link_id"] == action.replace_link_id and current["article_id"] == action.article_id
        if replacement["revoked_at"] is not None and not replay:
            raise ValueError("replace_link_id is no longer active")
    if action.role == "update" and current is None:
        current = legacy._current_link(conn, lineage_id=action.lineage_id,
            role="entry" if event["subtype"] == "addition" else "exit", event_anchor_date=event["event_anchor_date"])
    if action.role == "update" and current is None and action.replace_link_id is not None:
        raise ValueError("replace_link_id must match the active link")
    warnings = [] if evaluation.auto_eligible else [evaluation.reason_code]
    if current is not None and current["role"] == action.role and current["article_id"] == action.article_id:
        if bound:
            _protect_legacy_model(conn, current, action, request_id, at, prepared=prepared)
        return dict(status="ok", link_id=int(current["link_id"]), article_id=action.article_id, idempotent=True, warnings=warnings)
    supersedes = None
    if current is not None:
        if action.replace_link_id != current["link_id"]:
            raise ValueError("replace_link_id must match the active link")
        if bound:
            authority = read_link_authority(conn, link_id=current["link_id"])
            if authority.model_owned:
                output = _decision_output(conn, authority.model_decision_id)
                binding = next((b for b in output["stock_bindings"] if (b["article_id"], b["lineage_id"], b["role"], b["event_anchor_date"]) ==
                    (current["article_id"], current["lineage_id"], current["role"], current["event_anchor_date"])), None)
                if binding is None:
                    raise ValueError("relationship_provenance_identity_mismatch")
                target = ResearchTarget.model_validate(binding["target"])
                key = EventKey(lineage_id=action.lineage_id, period_id=target.period_id, role=action.role,
                               event_anchor_date=event["event_anchor_date"])
                human = HumanAction(kind="replace_link", target=target, article_id=action.article_id,
                    role=action.role, subtype=event["subtype"], event_id=key.event_id,
                    selected_stock_link_ids=(current["link_id"],), selected_background_relation_ids=(),
                    selected_decision_ids=tuple(i for i in (authority.model_decision_id, authority.human_decision_id) if i),
                    reason="Explicit legacy human replacement", actor="operator", evidence_codes=action.evidence_codes or evaluation.evidence_codes)
                receipt = _apply_human(conn, human, _human_rows(conn, human), request_id, at, prepared=prepared)
                return dict(status="ok", link_id=receipt.stock_link_ids[0].link_id, article_id=action.article_id,
                            idempotent=False, warnings=warnings)
        supersedes = current["link_id"]
        conn.execute("UPDATE sa_pick_article_links SET revoked_at=? WHERE link_id=?", (at, supersedes))
    codes = tuple(v for v in action.evidence_codes if v) or evaluation.evidence_codes
    if action.role == "update":
        codes = tuple(sorted(set(codes) | {"update_" + event["subtype"]}))
    from src.sa.article_link_writer import insert_stock_link
    link_id = insert_stock_link(conn, lineage_id=action.lineage_id, article_id=action.article_id,
        role=action.role, anchor=event["event_anchor_date"], source="user", codes=codes,
        supersedes=supersedes, at=at, writer="human")
    if action.role == "entry":
        legacy.project_entry_article(conn, lineage_id=action.lineage_id, article=article, linked_at=at)
    _refresh_legacy_period(conn, action.lineage_id, at, prepared=prepared)
    return dict(status="ok", link_id=int(link_id), article_id=action.article_id, idempotent=False, warnings=warnings)
