"""Private trial declarations. These types do not authorize product admission."""

from dataclasses import dataclass
import hashlib
import inspect
import json
from pathlib import Path
import subprocess
from typing import Annotated, Literal

from pydantic import Field, model_validator

from src.model_routing import task_route_admission_detail
from src.sa.article_review_budget import ClaudePriceBasis
from src.sa.article_review_completion import CompletionPolicy
from src.sa.article_review_route import CapabilityReceipt, Digest, Identifier, ReviewRecord, TASK, _json

ROOT = Path(__file__).resolve().parents[3]
Positive = Annotated[int, Field(strict=True, gt=0)]
Time = Annotated[float, Field(ge=0, allow_inf_nan=False)]
MATRIX = frozenset((model, effort, adapter) for models, effort, adapters in (
    (("gpt-6-luna", "gpt-6.1-sol", "gpt-6.1-terra"), "medium", ("openai_api", "chatgpt")),
    (("claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"), "high", ("anthropic_api", "claude")),
) for model in models for adapter in adapters)
PROBE_MATRIX = frozenset(pair for pair in MATRIX if pair[0] in ("gpt-6-luna", "claude-haiku-5-5"))
LEGACY_MATRIX = frozenset(pair for pair in MATRIX if pair[0] not in ("gpt-6.1-terra", "claude-opus-5-5"))
MATRIX_ROWS = (
    ("P1", ("claude-haiku-5-5", "high", "anthropic_api")),
    ("P2", ("claude-haiku-5-5", "high", "claude")),
    ("P3", ("claude-sonnet-5-5", "high", "anthropic_api")),
    ("P4", ("claude-sonnet-5-5", "high", "claude")),
    ("P5", ("gpt-6-luna", "medium", "chatgpt")),
    ("P6", ("gpt-6-luna", "medium", "openai_api")),
    ("P7", ("gpt-6.1-sol", "medium", "chatgpt")),
    ("P8", ("gpt-6.1-sol", "medium", "openai_api")),
    ("P9", ("claude-opus-5-5", "high", "anthropic_api")),
    ("P10", ("claude-opus-5-5", "high", "claude")),
    ("P11", ("gpt-6.1-terra", "medium", "openai_api")),
    ("P12", ("gpt-6.1-terra", "medium", "chatgpt")),
)


def value_digest(value):
    return hashlib.sha256(_json(value)).hexdigest()


def callable_digest(function):
    if not inspect.isfunction(function) or function.__closure__:
        raise ValueError("trial_unfrozen_callable")
    path = Path(inspect.getsourcefile(function)).resolve()
    # Pin the whole defining module, not just one function's text. Callable
    # imports and production code are separately covered by the code identity.
    return value_digest([function.__module__, function.__qualname__,
                         hashlib.sha256(path.read_bytes()).hexdigest()])


class FrozenCode(ReviewRecord):
    revision: Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
    tree_sha256: Digest


def code_identity():
    revision = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"],
        text=True, stderr=subprocess.DEVNULL).strip()
    files = {}
    for directory in (ROOT / "src", ROOT / "tools/dev/sa_review_trial"):
        for path in sorted(directory.rglob("*.py")):
            if path.is_symlink():
                raise ValueError("trial_source_symlink")
            files[path.relative_to(ROOT).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return FrozenCode(revision=revision, tree_sha256=value_digest(files))


class ProbePins(ReviewRecord):
    rubric_version: Literal[5]
    image_sha256: Digest
    pixel_sha256: Digest
    rubric_sha256: Digest


class FixedDossierPins(ReviewRecord):
    artifact_sha256: Digest
    input_sha256: Digest
    builder_sha256: Digest
    validator_sha256: Digest


class StagePlan(ReviewRecord):
    id: Identifier
    stage: Literal["dossier", "comparison"]
    input_sha256: Digest
    builder_sha256: Digest
    validator_sha256: Digest
    dependencies: tuple[Identifier, ...] = ()
    max_output_tokens: Positive
    probe: ProbePins | None = None
    input_mode: Literal["live", "synthetic_pixels", "fixed_synthetic_dossier"] = "live"
    fixed_dossier: FixedDossierPins | None = None
    seed_sha256: Digest | None = None


class PairPlan(ReviewRecord):
    id: Identifier
    receipt: CapabilityReceipt
    input_tokens: Positive
    output_tokens: Positive
    stages: tuple[StagePlan, ...]
    claude_price_basis: ClaudePriceBasis | None = None
    max_concurrency: Annotated[int, Field(strict=True, ge=1, le=4)] = 1
    completion: CompletionPolicy | None = None

    @model_validator(mode="after")
    def exact_pair_and_stages(self):
        pair = self.receipt.pairing
        if ((pair.model, pair.effort, pair.adapter) not in MATRIX or
                task_route_admission_detail(pair.provider, pair.model, pair.effort, task=TASK)):
            raise ValueError("trial_pairing_not_admitted")
        if self.receipt.status not in ("fixture_passed", "live_passed"):
            raise ValueError("trial_fixture_required")
        if not self.stages or len(self.stages) > 200:
            raise ValueError("trial_stage_plan_invalid")
        seen = set()
        for stage in self.stages:
            if stage.id in seen or not set(stage.dependencies) <= seen:
                raise ValueError("trial_stage_plan_invalid")
            seen.add(stage.id)
            if stage.seed_sha256 is not None and self.completion is None:
                raise ValueError("trial_seed_completion_required")
        if pair.adapter == "claude":
            if self.receipt.limits.max_budget_usd is not None and self.claude_price_basis is None:
                raise ValueError("trial_sdk_budget_required")
            if self.claude_price_basis is not None and (
                    self.claude_price_basis.provider, self.claude_price_basis.model) != (pair.provider, pair.model):
                raise ValueError("review_price_model_mismatch")
        elif self.receipt.limits.max_budget_usd is not None or self.claude_price_basis is not None:
            raise ValueError("trial_sdk_budget_not_applicable")
        return self


class TrialAuthorization(ReviewRecord):
    id: Identifier
    ledger_instance_id: Identifier
    phase: Literal["synthetic", "real", "probe"]
    approval_reference: Identifier
    frozen_code: FrozenCode
    issued_at: Time
    expires_at: Time
    rows: tuple[PairPlan, ...]
    row_approval_references: dict[Identifier, Identifier] = Field(default_factory=dict)
    synthetic_pairings: tuple[tuple[str, str, str], ...] | None = None

    @model_validator(mode="after")
    def complete_matrix(self):
        pairs = {(r.receipt.pairing.model, r.receipt.pairing.effort, r.receipt.pairing.adapter)
                 for r in self.rows}
        ids = {row.id for row in self.rows}
        if (self.expires_at <= self.issued_at or not self.rows or
                len(ids) != len(self.rows) or len(pairs) != len(self.rows) or not pairs <= MATRIX):
            raise ValueError("trial_scope_invalid")
        if self.synthetic_pairings is not None and (self.phase != "synthetic"
                or set(self.synthetic_pairings) != pairs or len(self.synthetic_pairings) != len(pairs)):
            raise ValueError("trial_scope_invalid")
        if self.phase == "probe":
            if pairs != PROBE_MATRIX or self.row_approval_references:
                raise ValueError("trial_scope_invalid")
            fixed = set()
            pixels = set()
            for row in self.rows:
                if [(s.id, s.stage, s.dependencies, s.input_mode) for s in row.stages] != [
                        ("A", "dossier", (), "synthetic_pixels"),
                        ("B", "comparison", (), "fixed_synthetic_dossier")]:
                    raise ValueError("trial_probe_stage_plan_invalid")
                a, b = row.stages
                if (a.probe is None or b.probe != a.probe or a.fixed_dossier is not None
                        or b.fixed_dossier is None):
                    raise ValueError("trial_probe_stage_plan_invalid")
                fixed.add(value_digest(b.fixed_dossier.model_dump(mode="json")))
                pixels.add(value_digest(a.probe.model_dump(mode="json")))
            if len(fixed) != 1 or len(pixels) != 1:
                raise ValueError("trial_probe_stage_plan_invalid")
            return self
        if any(s.input_mode != "live" or s.fixed_dossier is not None for row in self.rows for s in row.stages):
            raise ValueError("trial_probe_phase_required")
        if self.phase == "synthetic":
            expected = set(self.synthetic_pairings) if self.synthetic_pairings is not None else LEGACY_MATRIX
            if pairs != expected or self.row_approval_references:
                raise ValueError("trial_scope_invalid")
            for row in self.rows:
                if [(s.id, s.stage, s.dependencies) for s in row.stages] != [
                        ("A", "dossier", ()), ("B", "comparison", ("A",))]:
                    raise ValueError("trial_synthetic_stage_plan_invalid")
        elif set(self.row_approval_references) != ids:
            raise ValueError("trial_row_approval_required")
        return self


@dataclass(frozen=True)
class TrialApproval:
    """An explicit operator action in memory, never loaded from configuration."""
    authorization_sha256: str
    approval_reference: str
    phase: str


class PixelAssessment(ReviewRecord):
    status: Literal["passed", "failed"]
    reason_code: Literal["pixel_supported", "pixel_no_assertion", "pixel_subject_mismatch",
        "pixel_metric_missing", "pixel_negated", "pixel_value_mismatch",
        "pixel_image_citation_missing", "pixel_conflicting_value"]


class StageEvidence(ReviewRecord):
    value: dict
    pixel_probe_sha256: Digest | None = None
    pixel_assessment: PixelAssessment | None = None
    pixel_input: dict | None = None


def restore_authorization(raw):
    if type(raw) is dict and raw.get("kind") == "isolated_trial_row_v1":
        from .parallel import IsolatedRowAuthorization

        try:
            return IsolatedRowAuthorization.model_validate_json(json.dumps(raw, allow_nan=False))
        except (ValueError, TypeError):
            raise ValueError("trial_parallel_scope_invalid") from None
    return TrialAuthorization.model_validate_json(json.dumps(raw))
