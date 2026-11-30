"""Closed semantic reasons survive validation without revealing answer content."""

from copy import deepcopy

import pytest

from src.sa.article_review_diagnostics import diagnostic_scope
from tests.test_sa_article_review_dossiers import assets, make_article, prepare, request, raw_result, validate
from tests.test_sa_article_review_decisions import source, packet_for, result, check


def test_dossier_quote_failure_records_citation_location(assets):
    article = make_article(0)
    images = prepare(article, assets)
    raw = raw_result(request(article, images, assets), article, images)
    raw["claims"][0]["evidence"][0]["quote"] = "PRIVATE-QUOTE-CANARY"
    with diagnostic_scope() as capture:
        with pytest.raises(ValueError, match="dossier_result_invalid"):
            validate(raw, article, images)
    issues = capture.summary().issues
    assert any(i.reason_code == "dossier_quote_mismatch"
               and i.loc == "claims.0.evidence.0" for i in issues)
    assert "CANARY" not in capture.summary().model_dump_json()


@pytest.mark.parametrize("key", ["PRIVATE_OUTPUT_CANARY", "coverage"])
def test_canonical_extra_key_remains_rejected_and_private(assets, key):
    article = make_article(0)
    images = prepare(article, assets)
    raw = raw_result(request(article, images, assets), article, images)
    raw["claims"][0][key] = "PRIVATE-VALUE-CANARY"
    with diagnostic_scope() as capture:
        with pytest.raises(ValueError, match="dossier_result_invalid") as caught:
            validate(raw, article, images)
    assert any(issue.loc == "claims.0.[key]" and issue.type == "extra_forbidden"
               for issue in capture.summary().issues)
    assert "CANARY" not in capture.summary().model_dump_json()
    assert caught.value.__context__ is caught.value.__cause__ is None


def test_missing_claim_evidence_records_exact_decision_field(assets):
    article, dossier, _ = source(assets, n=1)
    packet = packet_for((article,), event=False)
    raw = result(packet, (dossier,))
    second = dossier.claims[0].model_copy(update={"id": "extra", "evidence": (dossier.claims[0].evidence[-1],)})
    first = dossier.claims[0].model_copy(update={"evidence": (dossier.claims[0].evidence[0],)})
    dossier = dossier.model_copy(update={"claims": (first, second)})
    raw["input_claim_inventory"][0]["claim_ids"].append("extra")
    row = raw["relations"][0]
    row["subject_claim_ids"] = ["extra"]
    row["evidence"] = [first.evidence[0].model_dump(mode="json")]
    with diagnostic_scope() as capture:
        with pytest.raises(ValueError, match="comparison_result_invalid"):
            check(deepcopy(raw), packet, (dossier,))
    assert any(i.reason_code == "comparison_missing_claim_evidence"
               and i.loc == "relations.0.subject_claim_ids.0" for i in capture.summary().issues)


@pytest.mark.parametrize("stage", ("dossier", "comparison"))
def test_semantic_failure_does_not_retain_raw_validation_exception(assets, stage):
    if stage == "dossier":
        article = make_article(0)
        images = prepare(article, assets)
        raw = raw_result(request(article, images, assets), article, images)
        raw["claims"][0]["text"] = {"private": "PRIVATE-VALIDATION-CANARY"}
        invoke = lambda: validate(raw, article, images)
    else:
        article, dossier, _ = source(assets)
        packet = packet_for((article,), event=False)
        raw = result(packet, (dossier,))
        raw["relations"][0]["reason"] = {"private": "PRIVATE-VALIDATION-CANARY"}
        invoke = lambda: check(raw, packet, (dossier,))
    with diagnostic_scope() as capture:
        with pytest.raises(ValueError) as caught:
            invoke()
    assert caught.value.__context__ is None
    assert caught.value.__cause__ is None
    assert "CANARY" not in capture.summary().model_dump_json()
