"""Pixels are an observed outcome, not a model-call admission score."""

import json

import pytest

from tests.test_sa_article_review_trial_pixel_flow import comparison_raw, execute, transport
from tests.test_sa_article_review_trial_entry import runner, private_config
from tests.test_sa_article_review_trial_probe import answer, configured_probe, probe


def run_wrong_pixel(tmp_path):
    route, inputs, (controller, _, auth, ledger, contexts, _) = configured_probe(tmp_path)
    raw = json.loads(answer(route, inputs["A"]).raw_json)
    raw["claims"][0]["text"] = "Tavren shipped 82,730 units."
    adapter, _ = transport(raw, route)
    with runner(ledger, contexts) as run:
        evidence = execute(run, "A", inputs, adapter)
        assert evidence is not None and evidence.pixel_assessment.status == "failed"
        comparison, _ = transport(comparison_raw(inputs["B"], evidence.value), route)
        assert execute(run, "B", inputs, comparison) is not None
    return controller, auth, ledger


def test_pixel_miss_is_recorded_but_does_not_block_private_receipt(tmp_path):
    controller, auth, ledger = run_wrong_pixel(tmp_path)
    receipt = controller.private_capability_receipt(ledger, auth.id, "P1")
    assert receipt.status == "live_passed" and receipt.pixel_probe_sha256 == probe().fixture_pins().pixel_sha256
    row = next(row for row in controller.matrix_report(auth, ledger.read()["grants"][auth.id]["attempts"])
               if row["row_id"] == "P1")
    assert row["pixel_assessment"]["status"] == "failed" and row["pixel_gate"] == "record_only"


@pytest.mark.parametrize("field,value", [("initial_images", 0), ("initial_image_bytes", 0), ("input_tokens", None)])
def test_receipt_requires_request_image_and_observed_usage(tmp_path, field, value):
    controller, auth, ledger = run_wrong_pixel(tmp_path)
    with ledger.edit() as state:
        state["grants"][auth.id]["attempts"]["P1/A"][field] = value
    with pytest.raises(ValueError, match="trial_evidence_not_ready"):
        controller.private_capability_receipt(ledger, auth.id, "P1")
