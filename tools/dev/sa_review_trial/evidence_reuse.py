"""Rebind private trial resources without inventing a new live capability pass."""

import json

from src.sa.article_review_route import CapabilityReceipt, ReviewLimits, ReviewPairing
from tools.dev.sa_review_trial.contracts import value_digest


def execution_receipt(source: CapabilityReceipt, *, pairing: ReviewPairing,
                      limits: ReviewLimits) -> tuple[CapabilityReceipt, dict]:
    """Caller must first verify the original synthetic ledger and its closure."""
    if source.status not in {"live_passed", "fixture_passed"}:
        raise ValueError("trial_capability_evidence_required")
    fields = set(ReviewPairing.model_fields) - {"credential_id", "auth_revision"}
    if any(getattr(source.pairing, field) != getattr(pairing, field) for field in fields):
        raise ValueError("trial_capability_task_changed")
    if (limits.max_output_tokens != source.limits.max_output_tokens
            or limits.max_budget_usd != source.limits.max_budget_usd):
        raise ValueError("trial_capability_generation_changed")
    original = source.model_dump(mode="json")
    basis = dict(version=1, source_receipt=original,
        execution_pairing=pairing.model_dump(mode="json"),
        execution_limits=limits.model_dump(mode="json"),
        remote_capacity_verified=False, new_model_call=False)
    result = {**original, "receipt_id": value_digest(basis),
        "pairing": basis["execution_pairing"], "limits": basis["execution_limits"],
        "status": "fixture_passed",
        "observed_usage": dict(input_tokens=None, output_tokens=None, image_tokens=None, cost_usd=None)}
    return CapabilityReceipt.model_validate_json(json.dumps(result)), basis
