"""Empty extraction is a repair signal, not a reason to fabricate source claims."""

from copy import deepcopy
import hashlib
import json

import pytest

from src.sa import article_review_dossier_delivery as delivery
from src.sa import article_review_dossiers as dossier
from src.sa.article_review_images import ImagePreparation
from tests.test_sa_article_review_dossiers import (
    assets, make_article, prepare, raw_result, request, validate,
)


@pytest.mark.parametrize("partial", ["none", "model-gap", "omitted-paragraph", "missing-image"])
@pytest.mark.parametrize("subjects", [False, True])
def test_readable_paragraphs_with_zero_claims_have_fixed_repair_reason(assets, partial, subjects):
    article = make_article(1 if partial == "missing-image" else 0)
    images = prepare(article, assets, missing=(0,) if partial == "missing-image" else ())
    built = request(article, images, assets)
    raw = raw_result(built, article, images)
    raw["claims"] = []
    if not subjects:
        raw["named_subjects"] = []
    if partial == "model-gap":
        raw["coverage"]["gaps"] = ["p0: one word could not be understood."]
    elif partial == "omitted-paragraph":
        raw["coverage"]["paragraph_ids"] = []
    wire = delivery.encode(raw, built["content"])
    decoded = delivery.decode(wire, built["content"])
    before = deepcopy(decoded)
    with pytest.raises(dossier.DossierError, match="^dossier_result_invalid$") as caught:
        validate(decoded, article, images)
    assert caught.value.reason_code == "dossier_claims_empty"
    assert caught.value.locations == (("claims",),)
    assert caught.value.__context__ is None and caught.value.__cause__ is None
    assert decoded == before


@pytest.mark.parametrize("fault", ["source", "unknown-paragraph", "unknown-image", "extra-field"])
def test_invalid_empty_result_does_not_masquerade_as_repairable_extraction(assets, fault):
    article = make_article(0)
    images = prepare(article, assets)
    raw = raw_result(request(article, images, assets), article, images)
    raw["claims"] = []
    if fault == "source":
        raw["source_version_sha256"] = "0" * 64
    elif fault == "unknown-paragraph":
        raw["coverage"]["paragraph_ids"] = ["unknown"]
    elif fault == "unknown-image":
        raw["coverage"]["image_ref_ids"] = ["unknown"]
    else:
        raw["extra"] = "not allowed"
    with pytest.raises(dossier.DossierError, match="^dossier_result_invalid$") as caught:
        validate(raw, article, images)
    assert caught.value.__cause__ is None


@pytest.mark.parametrize("body,status", [("", "not_captured"), (" \t\n", "unusable")])
def test_absent_or_blank_unusable_text_does_not_require_fabricated_claims(assets, body, status):
    article = make_article(0, body=body)
    article = article.model_copy(update={
        "paragraphs": article.paragraphs if body else (),
        "body_coverage": article.body_coverage.model_copy(update={"status": status}),
    })
    images = ImagePreparation(article_id=article.article_id, batch_id="batch1",
        input_sha256=hashlib.sha256(article.model_dump_json().encode()).hexdigest(), images=(),
        body_coverage=article.body_coverage, reference_coverage=article.reference_coverage,
        gaps=("body_unavailable",), complete=False)
    built = request(article, images, assets)
    raw = dict(schema_version=2, article_id=article.article_id,
        source_version_sha256=built["source_version_sha256"], kinds=["uncertain"],
        named_subjects=[], claims=[], coverage=dict(
            paragraph_ids=[p.id for p in article.paragraphs], image_ref_ids=[], gaps=[]))
    checked = validate(delivery.decode(delivery.encode(raw, built["content"]), built["content"]), article, images)
    assert checked.claims == () and checked.complete_cache_key is None
    assert not checked.coverage.retained_complete and "body_unavailable" in checked.coverage.gaps


def test_source_assertion_without_named_subjects_remains_valid(assets):
    article = make_article(0, body="The broad market declined during the reported session.")
    images = prepare(article, assets)
    raw = raw_result(request(article, images, assets), article, images)
    raw["named_subjects"] = []
    raw["claims"][0].update(subject_ids=[], text=article.body)
    checked = validate(raw, article, images)
    assert checked.named_subjects == () and len(checked.claims) == 1
    assert checked.complete_cache_key is not None


def test_empty_claim_guard_is_source_aware_not_a_schema_minimum(assets):
    article = make_article(0)
    images = prepare(article, assets)
    built = request(article, images, assets)
    for schema in (built["response_schema"], delivery.DossierDelivery.model_json_schema()):
        claims = schema["properties"]["claims"]
        assert claims["maxItems"] == 64 and claims.get("minItems", 0) == 0
    assert built["bounds"]["max_serialized_bytes"] == 104857600
    raw = raw_result(built, article, images)
    raw["claims"] = []
    assert dossier.DossierResult.model_validate_json(json.dumps(raw)).claims == ()
