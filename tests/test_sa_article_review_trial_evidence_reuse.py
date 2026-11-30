"""Private capability evidence is independent of execution account and ceilings."""

import pytest

from src.sa.article_review_route import CapabilityReceipt
from tests.test_sa_article_review_route import context


def source_receipt(tmp_path):
    import json
    return CapabilityReceipt.model_validate_json(json.dumps(context(tmp_path)["admission_records"][0]))


def test_private_reuse_preserves_source_and_is_not_a_new_live_pass(tmp_path):
    from tools.dev.sa_review_trial.evidence_reuse import execution_receipt
    source = source_receipt(tmp_path)
    before = source.model_dump(mode="json")
    pair = source.pairing.model_copy(update={"credential_id": "other-operator-account", "auth_revision": "f" * 64})
    limits = source.limits.model_copy(update={"max_images": source.limits.max_images + 3,
        "max_context_bytes": source.limits.max_context_bytes + 4096})
    receipt, basis = execution_receipt(source, pairing=pair, limits=limits)
    assert source.model_dump(mode="json") == before
    assert receipt.pairing == pair and receipt.limits == limits
    assert receipt.status == "fixture_passed"
    assert receipt.observed_usage.cost_usd is None
    assert basis["source_receipt"] == before
    assert basis["remote_capacity_verified"] is False
    assert basis["new_model_call"] is False
    assert receipt.receipt_id != source.receipt_id


@pytest.mark.parametrize("field,value", [("model", "different-model"), ("adapter", "chatgpt"),
    ("effort", "medium"), ("sdk_version", "different-version"), ("auth_mode", "chatgpt_oauth")])
def test_evidence_cannot_change_channel_or_analysis_configuration(tmp_path, field, value):
    from tools.dev.sa_review_trial.evidence_reuse import execution_receipt
    source = source_receipt(tmp_path)
    with pytest.raises(ValueError, match="trial_capability_task_changed"):
        execution_receipt(source, pairing=source.pairing.model_copy(update={field: value}), limits=source.limits)


def test_output_generation_change_is_not_only_a_resource_ceiling(tmp_path):
    from tools.dev.sa_review_trial.evidence_reuse import execution_receipt
    source = source_receipt(tmp_path)
    with pytest.raises(ValueError, match="trial_capability_generation_changed"):
        execution_receipt(source, pairing=source.pairing,
            limits=source.limits.model_copy(update={"max_output_tokens": source.limits.max_output_tokens + 1}))


@pytest.mark.parametrize("status", ["failed", "unknown"])
def test_unaccepted_evidence_cannot_be_promoted(tmp_path, status):
    from tools.dev.sa_review_trial.evidence_reuse import execution_receipt
    source = source_receipt(tmp_path).model_copy(update={"status": status})
    with pytest.raises(ValueError, match="trial_capability_evidence_required"):
        execution_receipt(source, pairing=source.pairing, limits=source.limits)


def test_private_reuse_still_requires_actual_payload_and_dispatch_admission(tmp_path):
    import json
    from tools.dev.sa_review_trial.evidence_reuse import execution_receipt
    from tests.test_sa_article_review_route import api, request, ceiling
    ctx = context(tmp_path)
    source = CapabilityReceipt.model_validate_json(json.dumps(ctx['admission_records'][0]))
    receipt, _ = execution_receipt(source, pairing=source.pairing,
        limits=source.limits.model_copy(update={'max_images': 1}))
    ctx['admission_records'] = (receipt.model_dump(mode='json'),)
    route = api().resolve_review_route(**ctx)
    with pytest.raises(api().ReviewUnavailable, match='review_payload_limit'):
        api().review_payload_preflight(route, request=request(n=2, route=route))
    req = request(n=1, route=route)
    admitted = api().admit_review_payload(route, request=req, ceiling=ceiling(route, req))
    with pytest.raises(api().ReviewUnavailable, match='review_live_admission_required'):
        api().review_wire_payload(route, request=admitted)
