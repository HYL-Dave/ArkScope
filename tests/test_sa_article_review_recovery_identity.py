"""Pin the integrated text contract without changing role/photo semantics."""

import hashlib
import json

import pytest

from src.sa import article_review_dossiers as reading, article_review_decisions as comparison
from src.sa.article_review_dossier_delivery import DossierDelivery
from src.sa.article_review_comparison_delivery import General, Transaction
from src.sa.article_review_wire_schema import provider_schema


# Current A8/B16 schemas, including the reviewed B14/B15 contract.
SCHEMAS = {
    "anthropic": (
        "782b0e6e179e3f3663c185ba2f63d043faed9cefd5553515a1eac77480727c3c",
        "2dd4b22bbff778900571a1d1b789ef0caad1d9ef118c6a3787ed4136dee26067",
        "260cb386e2546cb2959bfe7cb24f3c3e4e9e5a6014de080ff6c94c24c7dadee6",
    ),
    "openai": (
        "ad0a445119b4528f0aabd421dd2857e9731f42dee13c4388b566b634ffcea551",
        "36b59fd30c6d8fbaf363ccd02cbd6539bd18676b26907d8fa27ac69b9fb6215a",
        "a7d7b87d6eacd4eb87b62fb9ce3445f738ee6b9f05421f4978a5db88e4b0b0e7",
    ),
}


@pytest.mark.parametrize("adapter", ["anthropic_api", "claude", "openai_api", "chatgpt"])
def test_integrated_provider_contract_preserves_rejected_role_semantics(adapter):
    family = "anthropic" if adapter in {"anthropic_api", "claude"} else "openai"
    for expected, (stage, model) in zip(SCHEMAS[family], (
            ("dossier", DossierDelivery), ("comparison", General), ("comparison", Transaction))):
        value = provider_schema(model.model_json_schema(), adapter=adapter, stage=stage)
        if stage == "comparison":
            old_name = "negative_stock_decisions" if model is General else "event_stock_negatives"
            assert "rejected_stock_roles" in value["required"] and old_name not in value["properties"]
            description = value["properties"]["rejected_stock_roles"]["description"]
            assert "sell/removal" in description
        encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
                             allow_nan=False).encode()
        assert hashlib.sha256(encoded).hexdigest() == expected


def test_integrated_prompts_have_explicit_identity():
    assert hashlib.sha256(reading.SYSTEM_PROMPT.encode()).hexdigest() == (
        "23f4c86b121268e434c0ee0ab00a6260da1e993a85a5dcfe85e769e233d68af4")
    assert hashlib.sha256(comparison.SYSTEM_PROMPT.encode()).hexdigest() == (
        "5375e9624f777603010067ea2b614f8a450b1dc01ed78d9768acffdeb23ab918")
    assert reading.PROMPT_VERSION == "8"
    assert comparison.PROMPT_VERSION == "16"
