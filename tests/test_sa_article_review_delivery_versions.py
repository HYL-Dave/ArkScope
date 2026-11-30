"""Mechanical delivery changes cannot reuse old prompt or generation identity."""

from src.sa import article_review_dossiers as reading, article_review_decisions as comparison
from src.sa import article_review_delivery as delivery
from src.sa import article_review_wire_schema as schema


def test_new_delivery_instructions_and_versions_are_pinned():
    assert reading.PROMPT_VERSION == "8"
    assert comparison.PROMPT_VERSION == "16"
    assert delivery.DELIVERY_VERSION == "8"
    assert schema.WIRE_SCHEMA_VERSION == "8"
    assert schema.COMPARISON_DELIVERY_VERSION == "4"
    assert "p1" in reading.SYSTEM_PROMPT and "i1" in reading.SYSTEM_PROMPT
    assert "subject_claims" in comparison.SYSTEM_PROMPT and "claim_ref" in comparison.SYSTEM_PROMPT
    assert "additional_evidence" in comparison.SYSTEM_PROMPT
    assert "subject_claim_ids" not in comparison.SYSTEM_PROMPT
    assert "role_claim_ids" not in comparison.SYSTEM_PROMPT
    assert "contradiction_claim_ids" not in comparison.SYSTEM_PROMPT
    assert comparison.SYSTEM_PROMPT.count("104857600") == 2
    assert reading.VALIDATOR_VERSION == "6" and comparison.VALIDATOR_VERSION == "14"
