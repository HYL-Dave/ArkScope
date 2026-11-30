"""Event authority cannot be recovered from a missing holding period."""

import pytest

from src.sa import article_review_decisions as comparison
from src.sa.article_review_evidence import ResearchTarget
from tests.test_sa_article_review_decisions import assets, source, packet_for, result, check


@pytest.mark.parametrize("event", [False, True])
@pytest.mark.parametrize("has_period", [False, True])
@pytest.mark.parametrize("negative", [False, True])
def test_foreign_event_is_rejected_before_period_eligibility(assets, event, has_period, negative):
    article, dossier, _ = source(assets, n=0)
    target = ResearchTarget(level="stock", target_key="ACME", identity_id="ACME",
                            period_id="period1" if has_period else None)
    packet = packet_for((article,), event=event, targets=(target,))
    raw = result(packet, (dossier,))
    raw["relations"][0]["event_id"] = "f" * 64
    if negative:
        raw["negative_stock_decisions"] = [{k: v for k, v in raw["relations"].pop().items()
            if k in comparison.NegativeStockDecision.model_fields}]
    with pytest.raises(comparison.ComparisonError, match="comparison_result_invalid"):
        check(raw, packet, (dossier,))


@pytest.mark.parametrize("negative", [False, True])
def test_missing_period_with_in_scope_event_remains_an_eligibility_exception(assets, negative):
    article, dossier, _ = source(assets, n=0)
    target = ResearchTarget(level="stock", target_key="ACME", identity_id="ACME", period_id=None)
    packet = packet_for((article,), event=False, targets=(target,))
    raw = result(packet, (dossier,))
    raw["relations"][0].update(role="entry", subtype="entry", role_claim_ids=[dossier.claims[0].id])
    if negative:
        raw["negative_stock_decisions"] = [{k: v for k, v in raw["relations"].pop().items()
            if k in comparison.NegativeStockDecision.model_fields}]
    checked = check(raw, packet, (dossier,))
    item = checked.negative_stock_decisions[0] if negative else checked.relations[0]
    assert item.eligibility.outcome == "exception"
    assert "period_required" in item.eligibility.reasons
