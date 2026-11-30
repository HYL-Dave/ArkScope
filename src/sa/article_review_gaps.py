"""Host-owned gap references and exact per-conclusion accounting, without IO."""

import hashlib
import json
from typing import Annotated, Literal

from pydantic import Field

from src.sa.article_review_dossiers import ArticleDossier, PROVIDER_PAGE_NOTICE, VALIDATOR_VERSION, Text, _Closed
from src.sa.article_review_evidence import OpaqueKey
from src.sa.article_review_fingerprints import Digest
from src.sa.article_review_feedback import RepairIssue
from src.llm_payload_limits import MAX_MODEL_PAYLOAD_BYTES


MAX_GAP_ASSESSMENTS = 1024


class GapAssessment(_Closed):
    article_id: OpaqueKey
    target_key: str | None = None
    event_id: Digest | None = None
    gap_id: Digest
    impact: Literal["non_material", "material", "unresolved"]
    reason: Text


GapAssessments = Annotated[tuple[GapAssessment, ...], Field(max_length=MAX_GAP_ASSESSMENTS)]


def _digest(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def dossier_gap_index(dossiers):
    """Fresh host index; only the validator-owned final notice is exempt."""
    rows = []
    seen = set()
    for value in dossiers:
        d = ArticleDossier.model_validate_json(value.model_dump_json())
        if d.article_id in seen or d.provenance.generation["validator_version"] != VALIDATOR_VERSION:
            raise ValueError("comparison_gap_provenance")
        seen.add(d.article_id)
        gaps = d.coverage.gaps
        if (not gaps or gaps[-1] != PROVIDER_PAGE_NOTICE or len(set(gaps)) != len(gaps)
                or d.coverage.retained_complete != (len(gaps) == 1)):
            raise ValueError("comparison_gap_provenance")
        digest = hashlib.sha256(d.model_dump_json().encode()).hexdigest()
        for i, description in enumerate(gaps):
            notice = i == len(gaps) - 1
            origin = "model" if description.startswith("model:") else "system"
            rows.append(dict(article_id=d.article_id, dossier_sha256=digest, gap_index=i,
                gap_id=_digest(["sa-review-gap-v1", d.article_id, digest, i, description]),
                origin=origin, description=description, validator_notice=notice,
                assessment_required=not d.coverage.retained_complete and not notice))
    return tuple(rows)


def check_gap_bound(dossiers, targets, event, *, max_result_bytes=MAX_MODEL_PAYLOAD_BYTES):
    index = dossier_gap_index(dossiers)
    required = [row for row in index if row["assessment_required"]]
    if len(required) * (len(targets) + bool(event)) > MAX_GAP_ASSESSMENTS:
        raise ValueError("comparison_gap_bound")
    # A lower bound, not a promise that arbitrary reasons/outcomes fit. Keep
    # normal full-result limits as well; never split or truncate to fit.
    minimum = dict(schema_version=3, coverage=[dict(article_id=d.article_id,
        claim_ids=[c.id for c in d.claims]) for d in dossiers], relations=[],
        negative_stock_decisions=[], event_choice=None, gap_assessments=[])
    selectors = [{"target_key": t.target_key} for t in targets]
    if event:
        selectors.append({"event_id": event.event_id})
    minimum["gap_assessments"] = [dict(article_id=g["article_id"], **selector,
        gap_id=g["gap_id"], impact="material", reason="x") for g in required for selector in selectors]
    if len(json.dumps(minimum, ensure_ascii=False, separators=(",", ":")).encode()) > max_result_bytes:
        raise ValueError("comparison_gap_result_bound")
    return index


class GapValidationError(ValueError):
    def __init__(self, code, issues):
        super().__init__(code)
        self.repair_issues = tuple(issues)


def validate_gap_assessments(result, dossiers, *, targets=()):
    index = dossier_gap_index(dossiers)
    obligations = {}
    for gap in index:
        if gap["assessment_required"]:
            obligations.setdefault(gap["article_id"], set()).add(gap["gap_id"])
    states = {}
    for kind in ("relations", "negative_stock_decisions", "abstentions"):
        for item in getattr(result, kind):
            key = (item.article_id, item.target.target_key, None)
            states.setdefault(key, set()).add(kind)
    choice = result.event_choice
    if choice is not None:
        for item in choice.alternatives:
            states[(item.article_id, None, choice.event_id)] = {item.assessment}
    expected = {(*key, gid) for key in states for gid in obligations.get(key[0], ())}
    gap_refs = {row["gap_id"]: f"gap-{i}" for i, row in enumerate(index, 1)}
    target_refs = {target.target_key: f"tgt-{i}" for i, target in enumerate(targets, 1)}

    def issue(kind, key, *, position=None, impact=None):
        event = key[2] is not None
        location = "event_gap_assessments" if event else "target_gap_assessments"
        if kind == "extra_gap":
            location += f".{position}"
        rule = {"missing_gap": "gap_row_required", "extra_gap": "gap_row_unexpected",
                "gap_judgment": "gap_impact_conflicts_with_judgment"}[kind]
        fixes = ()
        if kind == "gap_judgment":
            fixes = (("gap_non_material_with_judgment_specific_reason", "assessment_insufficient_or_contradictory")
                     if event else ("gap_non_material_with_conclusion_specific_reason", "abstain_for_target"))
        return RepairIssue(kind=kind, location=location, rule=rule,
            gap_ref=gap_refs.get(key[3]), target_ref=target_refs.get(key[1]), impact=impact,
            judgments=tuple(sorted(states[key[:3]])) if kind == "gap_judgment" else (), allowed_fixes=fixes)

    actual, positions = {}, {}
    counts = {False: 0, True: 0}
    for item in result.gap_assessments:
        if (item.target_key is None) == (item.event_id is None):
            raise ValueError("comparison_gap_reference")
        key = (item.article_id, item.target_key, item.event_id, item.gap_id)
        if key in actual:
            raise ValueError("comparison_gap_duplicate")
        actual[key] = item
        event = item.event_id is not None
        positions[key] = counts[event]
        counts[event] += 1
    if set(actual) != expected:
        missing = sorted(expected - set(actual), key=lambda key: tuple(value or "" for value in key))
        issues = [issue("missing_gap", key) for key in missing]
        issues.extend(issue("extra_gap", key, position=positions[key]) for key in actual if key not in expected)
        raise GapValidationError("comparison_gap_coverage", issues)
    conflicts, first_failure = [], None
    for key, item in actual.items():
        if item.impact != "non_material":
            allowed = {"abstentions"} if item.event_id is None else {"insufficient", "contradictory"}
            if not states[key[:3]] <= allowed:
                first_failure = first_failure or "comparison_gap_material"
                conflicts.append(issue("gap_judgment", key, impact=item.impact))
            elif item.event_id is not None and choice.selected_article_id == item.article_id:
                first_failure = first_failure or "comparison_gap_selection"
    # Preserve the old first failing rule, but report every judgment conflict.
    if first_failure == "comparison_gap_selection":
        raise ValueError(first_failure)
    if conflicts:
        conflicts.sort(key=lambda item: (item.location == "event_gap_assessments",
            int(item.target_ref.split("-")[-1]) if item.target_ref else 0,
            int(item.gap_ref.split("-")[-1])))
        raise GapValidationError("comparison_gap_material", conflicts[:2048])
    return result.gap_assessments
