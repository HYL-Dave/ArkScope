"""Explicit review-asset lifecycle; no scheduling, acquisition or article deletion."""

from contextlib import contextmanager
from datetime import datetime, timedelta
import hashlib
import json
import re
from typing import Literal
from uuid import uuid4

from src.sa.article_review_assets import ReviewAssetError
from src.sa.article_review_fingerprints import unit_id_for
from src.sa.article_review_process import process_status
from src.sa.article_review_store import (
    Digest, IdentityRecord, Key, ObjectRef, ResultRecord, _ObjectGeneration, _Record, _bytes, _generation_checkpoint_id,
    _identity, _key, _object_generation, _sha, _time, unit_owner_id,
)


def canonical_inventory_sha256(value):
    """Store-equivalent canonical JSON hash without its per-record size ceiling."""
    digest = hashlib.sha256()
    encoder = json.JSONEncoder(sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    try:
        for chunk in encoder.iterencode(value):
            digest.update(chunk.encode("utf-8"))
    except (TypeError, ValueError, UnicodeError, RecursionError):
        raise ValueError("review_inventory_json_invalid") from None
    return digest.hexdigest()


def _date(value):
    parsed = datetime.fromisoformat(value)
    _time(parsed)
    return parsed


def _retention_extensions(conn, *, checkpoint_id=None, batch_id=None):
    for row in conn.execute("SELECT state_json FROM sa_article_review_checkpoints"):
        state = json.loads(row[0])
        if (state.get("kind") == "review_reference_v1" and state.get("purpose") == "promotion"
                and state.get("released_at") is None
                and (checkpoint_id in state.get("checkpoint_ids", ())
                     or batch_id in state.get("batch_ids", ()))):
            yield state.get("expires_at")


def require_promotion_retained(conn, *, checkpoint_id, now):
    """Check source seal authority and TTL even when GC has never run.

    This is a promotion-only guard; historical audit/receipt reads remain valid.
    Another owner's identical blobs cannot revive expired source authority.
    """
    _key(checkpoint_id)
    _time(now)
    row = conn.execute("SELECT manifest_sha256,state_json,sealed_at FROM sa_article_review_checkpoints "
                       "WHERE checkpoint_id=?", (checkpoint_id,)).fetchone()
    if row is None:
        raise ValueError("review_promotion_expired")
    state = json.loads(row[1])
    if state.get("kind") != "promotion_seal_v1":
        raise ValueError("review_promotion_expired")
    bid = state.get("value", {}).get("manifest", {}).get("batch_id")
    batch = conn.execute("SELECT state,completed_at,expires_at FROM sa_article_review_batches WHERE batch_id=?",
                         (bid,)).fetchone()
    if batch is None or batch[0] == "expired":
        raise ValueError("review_promotion_expired")
    execution = _executions(conn).get(bid)
    completed = batch[1]
    if execution:
        if execution[0].get("state") not in {"completed", "completed_with_exceptions", "finalized_partial"}:
            raise ValueError("review_promotion_expired")
        completed = execution[1]
    if not completed:
        raise ValueError("review_promotion_expired")
    cutoff = _date(completed) + timedelta(days=30)
    if batch[2]:
        cutoff = max(cutoff, _date(batch[2]))
    extensions = tuple(_retention_extensions(conn, checkpoint_id=checkpoint_id, batch_id=bid))
    if None not in extensions:
        cutoff = max((cutoff, *(_date(value) for value in extensions)))
        if now >= cutoff:
            raise ValueError("review_promotion_expired")
    refs = conn.execute("SELECT r.digest,o.state FROM sa_article_review_refs r "
        "LEFT JOIN sa_article_review_objects o ON o.digest=r.digest WHERE r.owner_type='checkpoint' AND r.owner_id=?",
        (checkpoint_id,)).fetchall()
    if row[0] not in {r[0] for r in refs} or any(r[1] not in {"retained", "sealed"} for r in refs):
        raise ValueError("review_promotion_expired")


def _executions(conn):
    from src.sa.article_review_execution_state import current_rows
    latest = {}
    for row in current_rows(conn):
        match = re.fullmatch(r"exec-(.+)-([0-9]{8})", row[0])
        state = json.loads(row[1])
        if match is None or state.get("kind") != "execution_v2":
            raise ValueError("review_maintenance_execution_unknown")
        latest[match[1]] = (state, row[2])
    return latest


def _children(state):
    return {bid for step in state.get("steps", {}).values()
            for bid in (step.get("batch_id"), *step.get("attempts", ())) if bid}


@contextmanager
def maintenance_barrier(store):
    """Serialize lifecycle/backup with all DB writers, refusing active execution.

    Backup reads use a separate read-only connection while this reservation is
    held. No asset flock is held, and callers must not open nested DB writers.
    """
    with store._connection(write=True) as conn:
        require_quiescent_executions(conn)
        yield conn


def require_quiescent_executions(conn):
    """Preflight only unless the caller also holds the database writer barrier."""
    executions, accounted = _executions(conn), set()
    for bid, (state, _) in executions.items():
        if state.get("running") and process_status(state) != "dead":
            raise ValueError("review_maintenance_executor_active")
        accounted.update((bid, *_children(state)))
    if conn.execute("PRAGMA user_version").fetchone()[0] == 14:
        accounted.update(r[0] for r in conn.execute("SELECT child_id FROM sa_article_review_execution_children"))
    if any(row[0] not in accounted for row in conn.execute(
            "SELECT DISTINCT batch_id FROM sa_article_review_units WHERE state='running' AND result_sha256 IS NULL")):
        raise ValueError("review_maintenance_executor_active")
    return executions


_TABLES = (
    "sa_pick_article_links", "sa_article_link_provenance", "sa_article_background_relations",
    "sa_article_review_suppressions", "sa_article_focus_overrides", "sa_article_review_decisions",
    "sa_article_review_dossiers", "sa_article_review_batches", "sa_article_review_units",
    "sa_article_review_receipts", "sa_article_review_checkpoints",
)
_LINK_AUDIT_TABLES = ("sa_link_conversions", "sa_link_conversion_rows", "sa_link_content_reviews")
_PROMOTION_KINDS = {"copy_audit_v1", "promotion_approval_v1", "promotion_seal_v1", "promotion_group_v1"}
_TERMINAL = {"completed", "completed_with_exceptions", "finalized_partial", "failed", "cancelled"}


class _ReadOwner(_Record):
    owner_type: Literal["decision", "unit"]
    owner_id: Key
    batch_id: Key
    unit_id: Key
    record_sha256: Digest
    digests: tuple[Digest, ...]


class _ReadReference(_Record):
    kind: Literal["review_reference_v2"] = "review_reference_v2"
    purpose: Literal["save", "citation", "unresolved_correction"]
    article_ids: tuple[Key, ...]
    batch_ids: tuple[Key, ...]
    checkpoint_ids: tuple[Key, ...]
    digests: tuple[Digest, ...]
    created_at: str
    expires_at: None = None
    released_at: str | None = None
    read_owners: tuple[_ReadOwner, ...]


def _read_reference(state, manifest):
    record = _ReadReference.model_validate_json(_bytes(state))
    if (record.released_at is not None and _date(record.released_at) < _date(record.created_at)
            or _sha(_bytes(record.model_copy(update={"released_at": None}).model_dump(mode="json"))) != manifest
            or any(not set(owner.digests) <= set(record.digests) for owner in record.read_owners)):
        raise ValueError("review_retention_reference_invalid")
    return record


def _read_record_digest(row, kind):
    fields = ("decision_id", "batch_id", "unit_id", "origin", "output_sha256", "output_json", "supersedes_decision_id") \
        if kind == "decision" else ("batch_id", "unit_id", "dispatch_id", "input_sha256", "result_sha256", "stage")
    return canonical_inventory_sha256({key: row[key] for key in fields})


def _capture_read_owners(store, conn, inventory, owners):
    from src.sa.article_review_reader import _Evidence

    evidence = _Evidence(conn, assets=store.assets)
    # Failed attempts remain retained journal evidence, not readable decisions.
    pending = {owner for owner in owners if owner[0] == "decision" or owner[0] == "unit"
               and inventory.units[owner[1]]["stage"] == "comparison" and inventory.units[owner[1]]["result_sha256"]
               and inventory.units[owner[1]]["state"] not in {"failed", "interrupted"}}
    captured = {}
    while pending:
        owner = pending.pop()
        if owner in captured:
            continue
        kind, identifier = owner
        row = inventory.decisions[identifier] if kind == "decision" else inventory.units[identifier]
        read_id = identifier if kind == "decision" else row["dispatch_id"]
        evidence.evidence(read_id)
        refs = evidence.refs(kind, identifier)
        if kind == "unit":
            result = ResultRecord.model_validate_json(evidence.blob(refs, row["result_sha256"]))
            expected = {row["result_sha256"], result.input_sha256, result.output_sha256,
                        *(r.digest for r in result.dependencies)}
            if set(refs) != expected:
                raise ValueError("review_retention_source_unavailable")
        else:
            pending.update(("decision", did) for did in inventory.ancestors[identifier])
        captured[owner] = _ReadOwner(owner_type=kind, owner_id=identifier, batch_id=row["batch_id"],
            unit_id=row["unit_id"], record_sha256=_read_record_digest(row, kind), digests=tuple(sorted(refs)))
    return tuple(captured[owner] for owner in sorted(captured))


def _recheck_read_owners(conn, owners):
    # Asset verification precedes this writer; only the exact journal rows and
    # original reference sets are rechecked here, never recovered by shared hash.
    for owner in owners:
        if owner.owner_type == "decision":
            row = conn.execute("SELECT * FROM sa_article_review_decisions WHERE decision_id=?", (owner.owner_id,)).fetchone()
        else:
            if owner.owner_id != unit_owner_id(owner.batch_id, owner.unit_id):
                raise ValueError("review_retention_reference_invalid")
            row = conn.execute("SELECT * FROM sa_article_review_units WHERE batch_id=? AND unit_id=?",
                               (owner.batch_id, owner.unit_id)).fetchone()
        refs = conn.execute("SELECT r.digest,o.state FROM sa_article_review_refs r "
            "LEFT JOIN sa_article_review_objects o USING(digest) WHERE r.owner_type=? AND r.owner_id=?",
            (owner.owner_type, owner.owner_id)).fetchall()
        if (row is None or (row["batch_id"], row["unit_id"]) != (owner.batch_id, owner.unit_id)
                or _read_record_digest(row, owner.owner_type) != owner.record_sha256
                or {r[0] for r in refs} != set(owner.digests)
                or any(r[1] not in {"retained", "sealed"} for r in refs)):
            raise ValueError("review_retention_source_changed")


def _rows(conn, sql, parameters=()):
    cursor = conn.execute(sql, parameters)
    names = tuple(column[0] for column in cursor.description)
    return [dict(zip(names, row)) for row in cursor]


def _articles(value):
    found = set()
    if isinstance(value, dict):
        if isinstance(value.get("article_id"), str):
            found.add(value["article_id"])
        found.update(a for a in value.get("article_ids", ()) if isinstance(a, str))
        for item in value.values():
            found.update(_articles(item))
    elif isinstance(value, list):
        for item in value:
            found.update(_articles(item))
    return found


class _Inventory:
    def __init__(self, conn):
        self.identity = _identity(conn).model_dump(mode="json")
        self.records = {table: _rows(conn, f"SELECT * FROM {table}") for table in _TABLES}
        if conn.execute("PRAGMA user_version").fetchone()[0] == 14:
            self.records.update((table, _rows(conn, f"SELECT * FROM {table}")) for table in _LINK_AUDIT_TABLES)
            from src.sa.article_review_execution_state import INVENTORY_TABLES
            self.records.update((table, _rows(conn, f"SELECT * FROM {table}")) for table in INVENTORY_TABLES)
        self.refs = _rows(conn, "SELECT owner_type,owner_id,digest FROM sa_article_review_refs")
        self.objects = {r["digest"]: r for r in _rows(conn, "SELECT * FROM sa_article_review_objects")}
        self.by_owner = {}
        for ref in self.refs:
            self.by_owner.setdefault((ref["owner_type"], ref["owner_id"]), set()).add(ref["digest"])
        self.batches = {r["batch_id"]: r for r in self.records["sa_article_review_batches"]}
        self.units = {unit_owner_id(r["batch_id"], r["unit_id"]): r for r in self.records["sa_article_review_units"]}
        self.decisions = {r["decision_id"]: r for r in self.records["sa_article_review_decisions"]}
        self.outputs = {did: json.loads(r["output_json"]) for did, r in self.decisions.items()}
        self.checkpoints = {r["checkpoint_id"]: r for r in self.records["sa_article_review_checkpoints"]}
        self.states = {cid: json.loads(r["state_json"]) for cid, r in self.checkpoints.items()}
        self.read_references = {}
        self.read_holds = {}
        for cid, state in self.states.items():
            if state.get("kind") == "review_reference_v2":
                hold = _read_reference(state, self.checkpoints[cid]["manifest_sha256"])
                self.read_references[cid] = hold
                for owner in hold.read_owners:
                    self.read_holds.setdefault((owner.owner_type, owner.owner_id), []).append(hold)
        self.executions = _executions(conn)
        self.parents = {child: bid for bid, (state, _) in self.executions.items() for child in _children(state)}
        self.parents.update((r["child_id"], r["batch_id"]) for r in
                            self.records.get("sa_article_review_execution_children", ()))
        self.checkpoint_batches = {}
        for cid, state in self.states.items():
            bids = set()
            if cid.startswith("exec-"):
                bids.add(cid[5:-9])
            value = state.get("value", {})
            if isinstance(value, dict) and isinstance(value.get("manifest"), dict):
                bids.add(value["manifest"].get("batch_id"))
            digests = self.by_owner.get(("checkpoint", cid), set())
            if state.get("kind") in _PROMOTION_KINDS:
                bids.update(u["batch_id"] for u in self.units.values() if u["input_sha256"] in digests)
            self.checkpoint_batches[cid] = {self.parents.get(b, b) for b in bids if b in self.batches}
        self.protected = {}
        self.released = {did: _date(r["revoked_at"] or r["created_at"]) for did, r in self.decisions.items()}
        self.ancestors = {}
        for did, row in self.decisions.items():
            output = self.outputs[did]
            self.ancestors[did] = {p for p in (row["supersedes_decision_id"],
                *output.get("action", {}).get("selected_decision_ids", ())) if p in self.decisions}
        links = {r["link_id"]: r for r in self.records["sa_pick_article_links"]}
        for row in self.records["sa_article_link_provenance"]:
            link = links.get(row["link_id"])
            for did in (row["model_decision_id"], row["human_decision_id"]):
                self._authority(did, link and link["revoked_at"], "active_stock", active=link is not None)
        for row in self.records.get("sa_link_content_reviews", ()):
            link = links.get(row["link_id"])
            self._authority(row["decision_id"], link and link["revoked_at"], "content_review", active=link is not None)
        for row in self.records["sa_article_background_relations"]:
            for did in (row["model_decision_id"], row["human_decision_id"]):
                self._authority(did, row["revoked_at"], "active_" + row["tier"] + ":" + row["level"])
        for row in self.records["sa_article_review_suppressions"]:
            self._authority(row["decision_id"], row["released_at"], "source_version_suppression")
        for row in self.records["sa_article_focus_overrides"]:
            history = []
            for receipt in self.records["sa_article_review_receipts"]:
                for snapshot in json.loads(receipt["focus_json"]).get("after", ()):
                    if snapshot.get("table") == "sa_article_focus_overrides":
                        data = json.loads(snapshot["data_json"])
                        if data.get("period_id") == row["period_id"] and data.get("slot") == row.get("slot"):
                            history.append((data, receipt))
            for did, output in self.outputs.items():
                action = output.get("action", {})
                if (action.get("kind") == "set_focus" and action.get("target", {}).get("period_id") == row["period_id"]
                        and action.get("focus_slot") == row.get("slot")):
                    decision = self.decisions[did]
                    own = [(data, receipt) for data, receipt in history if
                        (receipt["batch_id"], receipt["unit_id"]) == (decision["batch_id"], decision["unit_id"])]
                    if len(own) != 1:
                        self._authority(did, None, "unknown_focus_history")
                    elif own[0][0] == row:
                        self._authority(did, row["released_at"], "human_focus")
                    else:
                        successors = [(data["revision"], receipt["created_at"]) for data, receipt in history
                                      if data["revision"] > own[0][0]["revision"]]
                        ended = min(successors)[1] if successors else row["released_at"]
                        self._authority(did, ended, "unknown_focus_history")
        changed = True
        while changed:
            changed = False
            for did, ancestors in self.ancestors.items():
                for parent in ancestors:
                    before = (self.released[parent], frozenset(self.protected.get(parent, ())))
                    self.released[parent] = max(self.released[parent], self.released[did])
                    if did in self.protected:
                        self.protected.setdefault(parent, set()).update(self.protected[did])
                    changed |= before != (self.released[parent], frozenset(self.protected.get(parent, ())))
        self.required = {sha for did in self.protected for sha in self.outputs[did].get("evidence_digests", ())}

    def _authority(self, did, ended, reason, *, active=True):
        if did not in self.decisions:
            return
        if active and ended is None:
            self.protected.setdefault(did, set()).add(reason)
        elif ended:
            self.released[did] = max(self.released[did], _date(ended))

    def batch_cutoff(self, bid):
        root = self.parents.get(bid, bid)
        row = self.batches.get(root)
        if row is None:
            return None
        state, ended = self.executions.get(root, ({"state": row["state"], "running": False}, row["completed_at"]))
        if row["state"] == "expired":
            return _date(row["expires_at"]) if row["expires_at"] else None
        if state.get("running") or state.get("state") not in _TERMINAL:
            return None
        if not ended:
            if json.loads(row["authorization_json"]).get("operation") == "human_relationship":
                ended = row["created_at"]
            else:
                return None
        cutoff = _date(ended) + (timedelta(hours=24) if state["state"] in {"failed", "cancelled"} else timedelta(days=30))
        if row["expires_at"]:
            cutoff = max(cutoff, _date(row["expires_at"]))
        for state in self.states.values():
            if state.get("kind") != "review_reference_v1" or state.get("purpose") != "promotion" or state.get("released_at"):
                continue
            targets = set(state.get("batch_ids", ()))
            targets.update(b for cid in state.get("checkpoint_ids", ()) for b in self.checkpoint_batches.get(cid, ()))
            if root in targets:
                if state.get("expires_at") is None:
                    return None
                cutoff = max(cutoff, _date(state["expires_at"]))
        return cutoff

    def owner_policy(self, owner, *, include_read_holds=True):
        holds = self.read_holds.get(owner, ()) if include_read_holds else ()
        if holds:
            cutoff, reasons = self.owner_policy(owner, include_read_holds=False)
            reasons = tuple(sorted(set(reasons) | {"explicit_" + hold.purpose for hold in holds}))
            if cutoff is None or any(hold.released_at is None for hold in holds):
                return None, reasons
            return max(cutoff, *(_date(hold.released_at) + timedelta(days=30) for hold in holds)), reasons
        kind, identifier = owner
        if kind == "batch" and identifier in self.batches:
            return self.batch_cutoff(identifier), ("batch",)
        if kind == "unit" and identifier in self.units:
            return self.batch_cutoff(self.units[identifier]["batch_id"]), ("unit",)
        if kind == "dossier":
            row = next((r for r in self.records["sa_article_review_dossiers"] if r["cache_key"] == identifier), None)
            if row:
                return _date(row["last_authorized_use"]) + timedelta(days=30), ("cache",)
        if kind == "decision" and identifier in self.decisions:
            if identifier in self.protected:
                return None, tuple(sorted(self.protected[identifier]))
            return self.released[identifier] + timedelta(days=30), ("released_evidence",)
        if kind == "receipt":
            row = next((r for r in self.records["sa_article_review_receipts"] if r["receipt_id"] == identifier), None)
            if row:
                decisions = [did for did, d in self.decisions.items() if (d["batch_id"], d["unit_id"]) == (row["batch_id"], row["unit_id"])]
                if any(did in self.protected for did in decisions):
                    return None, ("protected_receipt",)
                cutoff = self.batch_cutoff(row["batch_id"])
                if cutoff is None:
                    return None, ("active_receipt",)
                return max(cutoff, _date(row["created_at"]) + timedelta(days=30),
                           *(self.released[did] + timedelta(days=30) for did in decisions)), ("released_receipt",)
        if kind == "checkpoint" and identifier in self.states:
            state = self.states[identifier]
            if state.get("kind") == "comparison_cache_v1":
                return _date(state["last_authorized_use"]) + timedelta(days=30), ("cache",)
            if state.get("kind") == "review_preparation_v1":
                return _date(state["ended_at"]) + timedelta(hours=24), ("unused_preparation",)
            if state.get("kind") in {"review_reference_v1", "review_reference_v2"}:
                if state.get("released_at"):
                    return _date(state["released_at"]) + timedelta(days=30), ("released_evidence",)
                if state.get("expires_at"):
                    return _date(state["expires_at"]), ("explicit_" + state["purpose"],)
                return None, ("explicit_" + state["purpose"],)
            if state.get("kind") == "execution_v2" or state.get("kind") in _PROMOTION_KINDS:
                bids = self.checkpoint_batches[identifier]
                cutoffs = [self.batch_cutoff(bid) for bid in bids]
                if cutoffs and all(cutoff is not None for cutoff in cutoffs):
                    return max(cutoffs), ("batch_checkpoint",)
        return None, ("unknown_owner",)

    def scoped(self, article_ids):
        if type(article_ids) is not tuple or len(set(article_ids)) != len(article_ids):
            raise ValueError("review_retention_scope_invalid")
        for aid in article_ids:
            _key(aid)
        wanted = set(article_ids)
        if not wanted:
            return set(self.by_owner), self.records
        dids = {did for did, output in self.outputs.items() if wanted & _articles(output)}
        pending = set(dids)
        while pending:
            did = pending.pop()
            additions = self.ancestors.get(did, set()) - dids
            dids.update(additions)
            pending.update(additions)
        units = {(self.decisions[did]["batch_id"], self.decisions[did]["unit_id"]) for did in dids}
        unit_ids = {unit_id_for("article", aid) for aid in wanted}
        unit_ids.update(hashlib.sha256(("dossier:" + aid).encode()).hexdigest() for aid in wanted)
        units.update((u["batch_id"], u["unit_id"]) for u in self.units.values() if u["unit_id"] in unit_ids)
        # Keep the full frozen packet within its root batch, never by shared
        # bytes alone: another independent batch is not a dependency.
        planning_inputs = {(u["batch_id"], u["input_sha256"]) for u in self.units.values()
                           if (u["batch_id"], u["unit_id"]) in units and u["batch_id"] not in self.parents}
        units.update((u["batch_id"], u["unit_id"]) for u in self.units.values()
                     if (u["batch_id"], u["input_sha256"]) in planning_inputs)
        bids = {b for b, _ in units}
        bids.update(self.parents[b] for b in tuple(bids) if b in self.parents)
        for bid, (state, _) in self.executions.items():
            if any("dossier:" + aid in state.get("steps", {}) for aid in wanted):
                bids.add(bid)
        # Derived article/target IDs need not have owner decisions (suggestions
        # and unapplied results). Retain the selected packet's execution family,
        # including retries, using journal parentage rather than blob equality.
        roots = bids & self.executions.keys()
        execution_batches = roots | {child for root in roots for child in _children(self.executions[root][0])}
        execution_batches.update(child for child, parent in self.parents.items() if parent in roots)
        bids.update(execution_batches)
        units.update((u["batch_id"], u["unit_id"]) for u in self.units.values()
                     if u["batch_id"] in execution_batches)
        selected = {}
        selected["sa_article_review_decisions"] = [d for did, d in self.decisions.items() if did in dids]
        selected["sa_article_review_units"] = [u for u in self.units.values() if (u["batch_id"], u["unit_id"]) in units]
        selected["sa_article_review_batches"] = [b for bid, b in self.batches.items() if bid in bids]
        selected["sa_article_review_receipts"] = [r for r in self.records["sa_article_review_receipts"] if (r["batch_id"], r["unit_id"]) in units]
        read_owners = {("decision", did) for did in dids} | {("unit", unit_owner_id(b, u)) for b, u in units}
        read_checkpoints = {cid for cid, hold in self.read_references.items()
                            if any((owner.owner_type, owner.owner_id) in read_owners for owner in hold.read_owners)}
        selected["sa_article_review_checkpoints"] = [r for cid, r in self.checkpoints.items()
            if wanted & _articles(self.states[cid]) or bids & self.checkpoint_batches[cid] or cid in read_checkpoints]
        selected["sa_article_link_provenance"] = [r for r in self.records["sa_article_link_provenance"]
            if r["model_decision_id"] in dids or r["human_decision_id"] in dids]
        focus_periods = {self.outputs[did].get("action", {}).get("target", {}).get("period_id") for did in dids
                         if self.outputs[did].get("action", {}).get("kind") in {"set_focus", "clear_focus_override"}}
        selected["sa_article_focus_overrides"] = [r for r in self.records["sa_article_focus_overrides"]
            if r["article_id"] in wanted or r["period_id"] in focus_periods]
        for table in _TABLES:
            if table not in selected:
                selected[table] = [r for r in self.records[table] if r.get("article_id") in wanted]
        if "sa_link_conversion_rows" in self.records:
            links = {r["link_id"] for r in selected["sa_pick_article_links"]}
            selected["sa_link_conversion_rows"] = [r for r in self.records["sa_link_conversion_rows"] if r["link_id"] in links]
            migrations = {r["migration_id"] for r in selected["sa_link_conversion_rows"]}
            selected["sa_link_conversions"] = [r for r in self.records["sa_link_conversions"] if r["migration_id"] in migrations]
            selected["sa_link_content_reviews"] = [r for r in self.records["sa_link_content_reviews"] if r["link_id"] in links]
            from src.sa.article_review_execution_state import INVENTORY_TABLES
            for table in INVENTORY_TABLES:
                selected[table] = [r for r in self.records[table] if r["batch_id"] in bids]
        owners = {("decision", did) for did in dids} | {("batch", bid) for bid in bids}
        owners.update(("unit", unit_owner_id(b, u)) for b, u in units)
        for kind, table, key in (("dossier", "sa_article_review_dossiers", "cache_key"),
                ("receipt", "sa_article_review_receipts", "receipt_id"),
                ("checkpoint", "sa_article_review_checkpoints", "checkpoint_id")):
            owners.update((kind, r[key]) for r in selected[table])
        return owners, selected


def article_review_reference_closure(conn, *, article_ids):
    """Deterministic removal/backup inventory; reads never renew retention."""
    inventory = _Inventory(conn)
    owners, records = inventory.scoped(article_ids)
    selected = {sha for owner in owners for sha in inventory.by_owner.get(owner, ())}
    selected.update(sha for d in records["sa_article_review_decisions"]
                    for sha in inventory.outputs[d["decision_id"]].get("evidence_digests", ()))
    if not article_ids:
        selected.update(inventory.objects)
    refs = [r for r in inventory.refs if r["digest"] in selected]
    owners_by_digest = {}
    for ref in refs:
        owners_by_digest.setdefault(ref["digest"], []).append(
            {"owner_type": ref["owner_type"], "owner_id": ref["owner_id"]})
    required = inventory.required & selected
    required.update(r["digest"] for r in refs if r["owner_type"] != "dossier")
    objects, warnings, policies = [], set(), {}
    for sha in sorted(selected):
        owned = sorted(owners_by_digest.get(sha, ()),
                       key=lambda r: (r["owner_type"], r["owner_id"]))
        reasons = set()
        for owner in owned:
            key = (owner["owner_type"], owner["owner_id"])
            if key not in policies:
                policies[key] = inventory.owner_policy(key)
            _, why = policies[key]
            reasons.update(why)
            if "unknown_owner" in why:
                warnings.add("unknown_owner:" + owner["owner_type"] + ":" + owner["owner_id"])
        if sha in inventory.required:
            reasons.add("active_evidence")
        row = inventory.objects.get(sha, dict(digest=sha, relative_path="blobs/sha256/" + sha,
            kind="unknown", size=None, state="missing", expires_at=None))
        objects.append(dict(row, owners=tuple(owned), protection_reasons=tuple(sorted(reasons)), required=sha in required))
    return dict(schema_version=1, identity=inventory.identity, article_ids=tuple(sorted(set(article_ids) or
        {aid for rows in records.values() for row in rows for aid in _articles(row)})), objects=tuple(objects),
        required_digests=tuple(sorted(required)), omittable_digests=tuple(sorted(selected - required)),
        records={table: tuple(sorted(rows, key=canonical_inventory_sha256)) for table, rows in records.items()},
        references=tuple(sorted(refs, key=lambda r: (r["owner_type"], r["owner_id"], r["digest"]))),
        warnings=tuple(sorted(warnings)))


class ExpiryObject(_Record):
    digest: Digest
    relative_path: str
    kind: str
    size: int | None
    state: str
    cutoff: str | None
    protection_reasons: tuple[str, ...]
    eligible: bool
    fingerprint: Digest
    generation: Key | None = None


class ExpiryPlan(_Record):
    identity: IdentityRecord
    observed_at: str
    article_ids: tuple[str, ...]
    objects: tuple[ExpiryObject, ...]
    owners: tuple[dict, ...]
    batches: tuple[dict, ...]
    closure: dict

    @property
    def candidate_digests(self):
        return tuple(item.digest for item in self.objects if item.eligible)

    @property
    def digest(self):
        return canonical_inventory_sha256(self.model_dump(mode="json"))


def preview_review_expiry(conn, *, now, article_ids=()):
    _time(now)
    inventory = _Inventory(conn)
    owners, _ = inventory.scoped(article_ids)
    closure = article_review_reference_closure(conn, article_ids=article_ids)
    policies = {owner: inventory.owner_policy(owner) for owner in inventory.by_owner}
    release = []
    for owner in sorted(owners & set(inventory.by_owner)):
        cutoff, reasons = policies[owner]
        if cutoff is not None and cutoff <= now:
            refs = tuple(sorted(inventory.by_owner[owner]))
            release.append(dict(owner_type=owner[0], owner_id=owner[1], cutoff=_time(cutoff),
                                digests=refs, fingerprint=canonical_inventory_sha256([owner, refs, _time(cutoff), reasons])))
    objects = []
    for row in closure["objects"]:
        sha = row["digest"]
        refs = sorted((r["owner_type"], r["owner_id"]) for r in inventory.refs if r["digest"] == sha)
        cutoffs, reasons = [], set()
        blocked = sha in inventory.required
        if blocked:
            reasons.add("active_evidence")
        for owner in refs:
            cutoff, why = policies[owner]
            blocked |= cutoff is None
            reasons.update(why)
            if cutoff is not None:
                cutoffs.append(cutoff)
        if row["expires_at"]:
            cutoffs.append(_date(row["expires_at"]))
        cutoff = max(cutoffs) if cutoffs else None
        eligible = (not blocked and cutoff is not None and cutoff <= now
                    and row["state"] in {"retained", "sealed", "expired"})
        signature = [inventory.objects.get(sha), [(owner, policies[owner][0] and _time(policies[owner][0])) for owner in refs],
                     sha in inventory.required]
        generation = _object_generation(conn, sha, _generation_checkpoint_id(sha))
        token = generation.generation if generation else None
        signature.append(token)
        objects.append(ExpiryObject(digest=sha, relative_path=row["relative_path"], kind=row["kind"], size=row["size"],
            state=row["state"], cutoff=_time(cutoff) if cutoff else None, protection_reasons=tuple(sorted(reasons)),
            eligible=eligible, fingerprint=canonical_inventory_sha256(signature), generation=token))
    batches = []
    for row in closure["records"]["sa_article_review_batches"]:
        cutoff = inventory.batch_cutoff(row["batch_id"])
        if row["state"] != "expired" and cutoff is not None and cutoff <= now:
            batches.append(dict(batch_id=row["batch_id"], cutoff=_time(cutoff), fingerprint=canonical_inventory_sha256(row)))
    return ExpiryPlan(identity=IdentityRecord(**inventory.identity), observed_at=_time(now), article_ids=article_ids,
                      objects=tuple(objects), owners=tuple(release), batches=tuple(batches), closure=closure)


def apply_review_expiry(store, *, plan, now, authorization):
    """Recheck an approved preview, claim tombstones, then resume-safe unlink."""
    _time(now)
    if not isinstance(plan, ExpiryPlan):
        raise ValueError("review_expiry_authorization_invalid")
    expected = dict(**store.identity.model_dump(mode="json"), operation="expire_review_assets",
                    approved=True, plan_sha256=plan.digest)
    if (not isinstance(plan, ExpiryPlan) or plan.identity != store.identity or _date(plan.observed_at) > now
            or not isinstance(authorization, dict) or authorization.get("approved") is not True
            or type(authorization.get("schema_version")) is not int
            or set(authorization) != set(expected) | {"actor", "approved_at"}
            or any(authorization.get(k) != v for k, v in expected.items())):
        raise ValueError("review_expiry_authorization_invalid")
    _key(authorization["actor"])
    if not _date(plan.observed_at) <= _date(authorization["approved_at"]) <= now:
        raise ValueError("review_expiry_authorization_invalid")
    original = {item.digest: item for item in plan.objects if item.eligible}
    claimed, deferred, expired_batches = [], [], []
    with maintenance_barrier(store) as conn:
        fresh = preview_review_expiry(conn, now=now, article_ids=plan.article_ids)
        current = {item.digest: item for item in fresh.objects}
        ready = []
        for sha, item in original.items():
            other = current.get(sha)
            if other and other.state == "missing":
                continue
            generation = _object_generation(conn, sha, _generation_checkpoint_id(sha))
            resume = (other and other.state == "expired" and generation and not generation.unlinked
                and generation.previous_generation == item.generation
                and (other.relative_path, other.kind, other.size, other.cutoff) == (
                    item.relative_path, item.kind, item.size, item.cutoff))
            if other and other.eligible and (other.fingerprint == item.fingerprint or resume):
                ready.append(other)
            else:
                deferred.append(sha)
        allowed_owners = {o["fingerprint"] for o in plan.owners}
        released = {}
        for owner in fresh.owners:
            if owner["fingerprint"] not in allowed_owners:
                continue
            conn.execute("DELETE FROM sa_article_review_refs WHERE owner_type=? AND owner_id=?",
                         (owner["owner_type"], owner["owner_id"]))
            if owner["owner_type"] == "dossier":
                conn.execute("DELETE FROM sa_article_review_dossiers WHERE cache_key=?", (owner["owner_id"],))
            for sha in owner["digests"]:
                released[sha] = max(released.get(sha, _date(owner["cutoff"])), _date(owner["cutoff"]))
        for sha, cutoff in released.items():
            row = conn.execute("SELECT expires_at FROM sa_article_review_objects WHERE digest=?", (sha,)).fetchone()
            if row and row[0]:
                cutoff = max(cutoff, _date(row[0]))
            conn.execute("UPDATE sa_article_review_objects SET expires_at=? WHERE digest=? "
                "AND NOT EXISTS (SELECT 1 FROM sa_article_review_refs WHERE digest=?)", (_time(cutoff), sha, sha))
        allowed_batches = {b["fingerprint"] for b in plan.batches}
        for batch in fresh.batches:
            if batch["fingerprint"] in allowed_batches:
                conn.execute("UPDATE sa_article_review_batches SET state='expired',expires_at=? WHERE batch_id=?",
                             (batch["cutoff"], batch["batch_id"]))
                expired_batches.append(batch["batch_id"])
        for item in ready:
            if item.relative_path != "blobs/sha256/" + item.digest:
                raise ValueError("review_gc_path_invalid")
            changed = conn.execute("UPDATE sa_article_review_objects SET state='expired',expires_at=? WHERE digest=? "
                "AND state IN ('retained','sealed','expired') AND NOT EXISTS (SELECT 1 FROM sa_article_review_refs WHERE digest=?)",
                (item.cutoff, item.digest, item.digest)).rowcount
            if changed:
                cid = _generation_checkpoint_id(item.digest)
                generation = _object_generation(conn, item.digest, cid)
                if item.state != "expired" or generation is None:
                    generation = _ObjectGeneration(digest=item.digest, generation=uuid4().hex,
                        previous_generation=generation.generation if generation else None, unlinked=False)
                    conn.execute("INSERT INTO sa_article_review_checkpoints VALUES (?,?,?,?,?,?) "
                        "ON CONFLICT(checkpoint_id) DO UPDATE SET state_json=excluded.state_json,sealed_at=excluded.sealed_at",
                        (cid, store.identity.profile_id, store.identity.source_store_id, item.digest,
                         _bytes(generation.model_dump(mode="json")).decode(), _time(now)))
                elif generation.unlinked:
                    raise ValueError("review_object_generation_invalid")
                claimed.append(item.digest)
            else:
                deferred.append(item.digest)
        with store._metadata_lock:
            for sha in claimed:
                store._prepared.pop(sha, None)
    deleted, errors = [], {}
    for sha in claimed:
        try:
            with maintenance_barrier(store) as conn:
                row = conn.execute("SELECT relative_path,state FROM sa_article_review_objects WHERE digest=?", (sha,)).fetchone()
                if (row is None or tuple(row) != ("blobs/sha256/" + sha, "expired")
                        or conn.execute("SELECT 1 FROM sa_article_review_refs WHERE digest=?", (sha,)).fetchone()):
                    deferred.append(sha)
                    continue
                store.assets.unlink_blob(sha)
                conn.execute("UPDATE sa_article_review_objects SET state='missing' WHERE digest=?", (sha,))
                cid = _generation_checkpoint_id(sha)
                generation = _object_generation(conn, sha, cid)
                conn.execute("UPDATE sa_article_review_checkpoints SET state_json=? WHERE checkpoint_id=?",
                    (_bytes(generation.model_copy(update={"unlinked": True}).model_dump(mode="json")).decode(), cid))
                deleted.append(sha)
        except (ReviewAssetError, OSError):
            errors[sha] = "review_gc_unlink_failed"
    return dict(deleted=tuple(sorted(deleted)), deferred=tuple(sorted(set(deferred))),
                expired_batches=tuple(sorted(expired_batches)), errors=errors)


def _register_reference(store, reference_id, state, objects, now):
    _key(reference_id)
    _time(now)
    payload = _bytes(state)
    sha = store.assets.put_blob(payload)
    refs = tuple(ObjectRef.model_validate(r).model_dump(mode="json") for r in objects)
    refs += (ObjectRef(digest=sha, kind="checkpoint").model_dump(mode="json"),)
    store.prepare_objects(refs)
    with store._connection(write=True) as conn:
        if state.get("kind") == "review_reference_v2":
            _recheck_read_owners(conn, _read_reference(state, sha).read_owners)
        old = conn.execute("SELECT state_json FROM sa_article_review_checkpoints WHERE checkpoint_id=?", (reference_id,)).fetchone()
        if old and old[0] != payload.decode():
            raise ValueError("review_retention_reference_conflict")
        if not old:
            conn.execute("INSERT INTO sa_article_review_checkpoints VALUES (?,?,?,?,?,?)",
                (reference_id, store.identity.profile_id, store.identity.source_store_id, sha, payload.decode(), _time(now)))
        store.pin(conn, owner_type="checkpoint", owner_id=reference_id, digests=tuple(sorted({r["digest"] for r in refs})))
    return reference_id


def record_review_preparation(store, *, reference_id, objects, article_ids=(), outcome, ended_at):
    """Register a known failed/cancelled preparation and its trusted 24h clock.

    Unregistered files have no trustworthy clock and are never inferred from mtime.
    """
    if outcome not in {"failed", "cancelled"} or type(objects) is not tuple or not objects:
        raise ValueError("review_preparation_lifecycle_invalid")
    for aid in article_ids:
        _key(aid)
    state = dict(kind="review_preparation_v1", article_ids=sorted(set(article_ids)),
                 outcome=outcome, ended_at=_time(ended_at), digests=sorted({r["digest"] for r in objects}))
    return _register_reference(store, reference_id, state, objects, ended_at)


def retain_review_reference(store, *, reference_id, purpose, now, article_ids=(), batch_ids=(),
                            checkpoint_ids=(), expires_at=None):
    """Trusted explicit save/citation/correction/promotion retention command."""
    if purpose not in {"save", "citation", "unresolved_correction", "promotion"}:
        raise ValueError("review_retention_purpose_invalid")
    if not (article_ids or batch_ids or checkpoint_ids):
        raise ValueError("review_retention_scope_invalid")
    for values in (article_ids, batch_ids, checkpoint_ids):
        if type(values) is not tuple or len(set(values)) != len(values):
            raise ValueError("review_retention_scope_invalid")
        for value in values:
            _key(value)
    _time(now)
    if expires_at is not None and (_date(_time(expires_at)) <= now or purpose != "promotion"):
        raise ValueError("review_retention_expiry_invalid")
    with store._connection() as conn:
        inventory = _Inventory(conn)
        digests = set()
        read_sources = set()
        if article_ids:
            digests.update(r["digest"] for r in article_review_reference_closure(conn, article_ids=article_ids)["objects"])
            read_sources.update(inventory.scoped(article_ids)[0])
        read_batches = set(batch_ids)
        # Retain the execution journals independently of validated read authority.
        read_batches.update(child for child, parent in inventory.parents.items() if parent in batch_ids)
        for bid in read_batches:
            if bid not in inventory.batches or inventory.batches[bid]["state"] == "expired":
                raise ValueError("review_retention_source_unavailable")
            cutoff = inventory.batch_cutoff(bid)
            if purpose == "promotion" and cutoff is not None and cutoff <= now:
                raise ValueError("review_promotion_expired")
            digests.update(inventory.by_owner.get(("batch", bid), ()))
            for uid, unit in inventory.units.items():
                if unit["batch_id"] == bid:
                    digests.update(inventory.by_owner.get(("unit", uid), ()))
        for cid in checkpoint_ids:
            if cid not in inventory.checkpoints:
                raise ValueError("review_retention_source_unavailable")
            if purpose == "promotion":
                require_promotion_retained(conn, checkpoint_id=cid, now=now)
            digests.update(inventory.by_owner.get(("checkpoint", cid), ()))
            if purpose != "promotion" and inventory.states[cid].get("kind") == "review_reference_v2":
                inherited = _read_reference(inventory.states[cid], inventory.checkpoints[cid]["manifest_sha256"])
                _recheck_read_owners(conn, inherited.read_owners)
                read_sources.update((owner.owner_type, owner.owner_id) for owner in inherited.read_owners)
        read_sources.update(("unit", uid) for uid, unit in inventory.units.items() if unit["batch_id"] in read_batches)
        read_sources.update(("decision", did) for did, decision in inventory.decisions.items() if decision["batch_id"] in read_batches)
        read_owners = _capture_read_owners(store, conn, inventory, read_sources) if purpose != "promotion" else ()
        digests.update(sha for owner in read_owners for sha in owner.digests)
        objects = tuple(dict(digest=sha, kind=inventory.objects[sha]["kind"]) for sha in sorted(digests))
    state = dict(kind="review_reference_v1", purpose=purpose, article_ids=sorted(article_ids),
        batch_ids=sorted(batch_ids), checkpoint_ids=sorted(checkpoint_ids), digests=sorted(digests),
        created_at=_time(now), expires_at=_time(expires_at) if expires_at else None, released_at=None)
    if purpose != "promotion":
        state = _ReadReference.model_validate_json(_bytes(dict(state, kind="review_reference_v2",
            read_owners=[owner.model_dump(mode="json") for owner in read_owners]))).model_dump(mode="json")
    return _register_reference(store, reference_id, state, objects, now)


def release_review_reference(store, *, reference_id, now):
    """Release only this explicit protection; shared owners retain their pins."""
    _key(reference_id)
    _time(now)
    with store._connection(write=True) as conn:
        row = conn.execute("SELECT state_json,manifest_sha256 FROM sa_article_review_checkpoints WHERE checkpoint_id=?", (reference_id,)).fetchone()
        if row is None:
            raise ValueError("review_retention_reference_missing")
        state = json.loads(row[0])
        if state.get("kind") not in {"review_reference_v1", "review_reference_v2"} or _date(state["created_at"]) > now:
            raise ValueError("review_retention_reference_invalid")
        if state.get("kind") == "review_reference_v2":
            _read_reference(state, row[1])
        if state.get("released_at") is not None:
            return
        state["released_at"] = _time(now)
        # Keep finite pins through the release grace period, even when old cache
        # or another owner still references these bytes. GC releases them at cutoff.
        conn.execute("UPDATE sa_article_review_checkpoints SET state_json=? WHERE checkpoint_id=?",
                     (_bytes(state).decode(), reference_id))
