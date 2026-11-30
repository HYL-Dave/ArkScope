"""Full-matrix approval with separately bound, single-row execution grants.

The group authorization is an unissued template. Process creation and audit
isolation belong to the private operator; no worker receives matrix authority.
"""

from dataclasses import dataclass
import json
import math
import time
from typing import Annotated, Literal

from pydantic import Field, model_validator

from src.sa.article_review_route import Digest, Identifier, ReviewRecord

from .contracts import (
    LEGACY_MATRIX, MATRIX, FrozenCode, PairPlan, Time, TrialAuthorization, code_identity, value_digest,
)


class RowBinding(ReviewRecord):
    row_id: Identifier
    authorization_id: Identifier
    ledger_instance_id: Identifier


class ParallelTrialGroup(ReviewRecord):
    kind: Literal["parallel_trial_group_v1"] = "parallel_trial_group_v1"
    authorization: TrialAuthorization
    bindings: tuple[RowBinding, ...]

    @model_validator(mode="after")
    def complete_group(self):
        authorization = self.authorization
        pairs = {(row.receipt.pairing.model, row.receipt.pairing.effort, row.receipt.pairing.adapter)
                 for row in authorization.rows}
        expected = (set(authorization.synthetic_pairings) if authorization.synthetic_pairings is not None
                    else LEGACY_MATRIX) if authorization.phase == "synthetic" else pairs
        if (authorization.phase not in {"synthetic", "real"} or pairs != expected
                or authorization.phase == "real" and pairs not in (LEGACY_MATRIX, MATRIX)
                or len(self.bindings) != len(authorization.rows)
                or {binding.row_id for binding in self.bindings} != {row.id for row in authorization.rows}
                or len({binding.authorization_id for binding in self.bindings}) != len(self.bindings)
                or len({binding.ledger_instance_id for binding in self.bindings}) != len(self.bindings)):
            raise ValueError("trial_parallel_scope_invalid")
        return self

    @property
    def sha256(self):
        return value_digest(self.model_dump(mode="json"))


@dataclass(frozen=True)
class ParallelTrialApproval:
    """Explicit approval of plans and all child bindings, never configuration."""

    group_sha256: str
    approval_reference: str
    phase: str


class IsolatedRowAuthorization(ReviewRecord):
    kind: Literal["isolated_trial_row_v1"] = "isolated_trial_row_v1"
    id: Identifier
    ledger_instance_id: Identifier
    phase: Literal["synthetic", "real"]
    approval_reference: Identifier
    frozen_code: FrozenCode
    issued_at: Time
    expires_at: Time
    rows: Annotated[tuple[PairPlan, ...], Field(min_length=1, max_length=1)]
    row_approval_references: dict[Identifier, Identifier] = Field(default_factory=dict)
    group_id: Identifier
    group_sha256: Digest

    @model_validator(mode="after")
    def single_row_scope(self):
        row = self.rows[0]
        if (self.expires_at <= self.issued_at
                or any(stage.input_mode != "live" or stage.fixed_dossier is not None for stage in row.stages)):
            raise ValueError("trial_parallel_scope_invalid")
        if self.phase == "synthetic":
            if (self.row_approval_references or
                    [(stage.id, stage.stage, stage.dependencies) for stage in row.stages] != [
                        ("A", "dossier", ()), ("B", "comparison", ("A",))]):
                raise ValueError("trial_parallel_scope_invalid")
        elif set(self.row_approval_references) != {row.id}:
            raise ValueError("trial_parallel_scope_invalid")
        return self


def restore_group(raw):
    """Validate a persisted group without creating any execution authority."""
    if type(raw) is not dict:
        raise ValueError("trial_parallel_scope_invalid")
    try:
        return ParallelTrialGroup.model_validate_json(json.dumps(raw, allow_nan=False))
    except (ValueError, TypeError):
        raise ValueError("trial_parallel_scope_invalid") from None


def make_group(authorization, *, bindings):
    if (type(authorization) is not TrialAuthorization or type(bindings) is not tuple
            or any(type(binding) is not RowBinding for binding in bindings)):
        raise ValueError("trial_parallel_scope_invalid")
    return restore_group(dict(kind="parallel_trial_group_v1",
        authorization=authorization.model_dump(mode="json"),
        bindings=[binding.model_dump(mode="json") for binding in bindings]))


def _checked_group(group):
    if type(group) is not ParallelTrialGroup:
        raise ValueError("trial_parallel_scope_invalid")
    # Reparse nested models too: model_copy and mutable approval maps can bypass
    # construction-time validation even though ReviewRecord itself is frozen.
    try:
        raw = group.model_dump(mode="json")
    except (ValueError, TypeError):
        raise ValueError("trial_parallel_scope_invalid") from None
    return restore_group(raw)


def _derive_row(group, row_id):
    binding = next((binding for binding in group.bindings if binding.row_id == row_id), None)
    if type(row_id) is not str or binding is None:
        raise ValueError("trial_parallel_row_invalid")
    template = group.authorization
    row = next(row for row in template.rows if row.id == row_id)
    raw = template.model_dump(mode="json")
    # The group hash binds its explicit matrix; a worker receives only one row.
    raw.pop("synthetic_pairings", None)
    raw.update(kind="isolated_trial_row_v1", id=binding.authorization_id,
        ledger_instance_id=binding.ledger_instance_id, rows=[row.model_dump(mode="json")],
        row_approval_references={row_id: template.row_approval_references[row_id]} if template.phase == "real" else {},
        group_id=template.id, group_sha256=group.sha256)
    return IsolatedRowAuthorization.model_validate_json(json.dumps(raw, allow_nan=False))


def derive_row(group, row_id):
    """Return a declaration only; the child cannot be passed to ordinary issue."""
    return _derive_row(_checked_group(group), row_id)


def issue_row(ledger, *, group, row_id, approval, now=None):
    """Issue once into the exact fresh ledger approved for this group member."""
    from .controller import environment_preflight

    group = _checked_group(group)
    template = group.authorization
    if (type(approval) is not ParallelTrialApproval or approval.group_sha256 != group.sha256
            or approval.approval_reference != template.approval_reference or approval.phase != template.phase):
        raise ValueError("trial_typed_approval_required")
    authorization = _derive_row(group, row_id)
    now = time.time() if now is None else now
    if (type(now) not in (int, float) or not math.isfinite(now)
            or not authorization.issued_at <= now < authorization.expires_at):
        raise ValueError("trial_authorization_expired")
    if code_identity() != authorization.frozen_code:
        raise ValueError("trial_code_changed")
    raw = authorization.model_dump(mode="json")
    with ledger.edit() as state:
        if state["instance_id"] != authorization.ledger_instance_id:
            raise ValueError("trial_wrong_ledger")
        # A row ledger is single-launch, including across group identities. A
        # different grant ID must not reset an already consumed row's budget.
        if state["grants"]:
            raise ValueError("trial_authorization_exists")
        state["grants"][authorization.id] = dict(authorization=raw, sha256=value_digest(raw),
            status="issued", reason=None, attempts={}, additions=[], preflight=environment_preflight())
    return authorization
