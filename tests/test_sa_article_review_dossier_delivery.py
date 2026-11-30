"""Quote-only delivery must not guess positions or relax source validation."""

from copy import deepcopy
import importlib
import json

import pytest

from tests.test_sa_article_review_dossiers import assets, make_article, prepare, request, raw_result, validate


def codec():
    return importlib.import_module("src.sa.article_review_dossier_delivery")


def example(assets, *, body=None, n=1, missing=()):
    article = make_article(n, body=body)
    images = prepare(article, assets, missing=missing)
    req = request(article, images, assets)
    raw = raw_result(req, article, images)
    return article, images, req, raw


def delivered(raw):
    value = {key: deepcopy(raw[key]) for key in ("kinds", "named_subjects", "claims", "coverage")}
    paragraphs = {key: f"p{i}" for i, key in enumerate(raw["coverage"]["paragraph_ids"], 1)}
    images = {key: f"i{i}" for i, key in enumerate(raw["coverage"]["image_ref_ids"], 1)}
    for claim in value["claims"]:
        claim["evidence"] = [
            dict(kind="paragraph", paragraph_id=paragraphs[citation["paragraph_id"]], quote=citation["quote"])
            if citation["kind"] == "paragraph" else
            dict(kind="image", ref_id=images[citation["ref_id"]])
            for citation in claim["evidence"]
        ]
    value["coverage"]["paragraph_ids"] = list(paragraphs.values())
    value["coverage"]["image_ref_ids"] = list(images.values())
    return value


def test_quote_delivery_restores_exact_canonical_result_and_source_integrity(assets):
    article, images, req, raw = example(assets)
    value = delivered(raw)
    before = deepcopy(value)
    restored = codec().decode(value, req["content"])
    assert restored == raw
    assert value == before
    assert validate(restored, article, images).coverage.retained_complete is True
    assert codec().encode(raw, req["content"]) == value


def test_quote_offsets_are_unicode_absolute_not_bytes_or_paragraph_local(assets):
    article, images, req, raw = example(assets, body="Preface.\n\n\u7532\U0001f680 revenue rose.", n=0)
    value = delivered(raw)
    value["claims"][0]["evidence"] = [dict(kind="paragraph", paragraph_id="p2", quote="revenue rose")]
    citation = codec().decode(value, req["content"])["claims"][0]["evidence"][0]
    assert (citation["start"], citation["end"]) == (13, 25)
    assert article.body[13:25] == "revenue rose"


@pytest.mark.parametrize("body,quote,reason", [
    ("alpha alpha", "alpha", "delivery_quote_ambiguous"),
    ("aaaa", "aa", "delivery_quote_ambiguous"),
    ("Revenue rose.", "revenue ROSE.", "delivery_quote_missing"),
])
def test_no_first_match_or_fuzzy_quote_repair(assets, body, quote, reason):
    _, _, req, raw = example(assets, body=body, n=0)
    value = delivered(raw)
    value["claims"][0]["evidence"][0]["quote"] = quote
    with pytest.raises(ValueError, match="^" + reason + "$"):
        codec().decode(value, req["content"])


def test_quote_is_looked_up_only_in_the_named_paragraph(assets):
    _, _, req, raw = example(assets, n=0)
    value = delivered(raw)
    value["claims"][0]["evidence"][0]["paragraph_id"] = "p2"
    with pytest.raises(ValueError, match="^delivery_quote_missing$"):
        codec().decode(value, req["content"])


@pytest.mark.parametrize("attack", ["paragraph", "unavailable_image", "invented_image"])
def test_only_supplied_and_available_source_references_resolve(assets, attack):
    _, _, req, raw = example(assets, n=2, missing=(1,))
    value = delivered(raw)
    if attack == "paragraph":
        value["claims"][0]["evidence"][0]["paragraph_id"] = "p999"
    else:
        value["claims"][0]["evidence"][1]["ref_id"] = "i2" if attack == "unavailable_image" else "i999"
    with pytest.raises(ValueError, match="^delivery_reference_invalid$"):
        codec().decode(value, req["content"])


@pytest.mark.parametrize("attack", ["offset", "hash", "article_id", "legacy", "extra", "empty_text"])
def test_closed_delivery_rejects_model_owned_host_fields_and_original_local_limits(assets, attack):
    _, _, req, raw = example(assets)
    value = delivered(raw)
    if attack == "offset":
        value["claims"][0]["evidence"][0]["start"] = 0
    elif attack == "hash":
        value["claims"][0]["evidence"][1]["blob_sha256"] = "0" * 64
    elif attack == "article_id":
        value["article_id"] = "other"
    elif attack == "legacy":
        value = raw
    elif attack == "extra":
        value["claims"][0]["unexpected"] = True
    else:
        value["claims"][0]["text"] = ""
    with pytest.raises(ValueError, match="^delivery_schema_invalid$"):
        codec().decode(value, req["content"])


def test_canonical_unique_subject_check_still_runs_after_decode(assets):
    _, _, req, raw = example(assets)
    value = delivered(raw)
    value["named_subjects"].append(deepcopy(value["named_subjects"][0]))
    with pytest.raises(ValueError, match="^delivery_canonical_invalid$"):
        codec().decode(value, req["content"])


def test_expanded_result_cannot_exceed_the_canonical_byte_limit(assets, monkeypatch):
    monkeypatch.setattr(codec().canonical, "MAX_DOSSIER_BYTES", 1048576)
    _, _, req, raw = example(assets, body="A" * 900, n=0)
    value = delivered(raw)
    base = value["claims"][0]
    value["claims"] = [dict(deepcopy(base), id=f"c{i}", evidence=deepcopy(base["evidence"]) * 16)
                       for i in range(64)]
    assert len(json.dumps(value, separators=(",", ":")).encode()) < 1048576
    with pytest.raises(ValueError, match="^delivery_expanded_limit$"):
        codec().decode(value, req["content"])


def test_host_context_tampering_does_not_silently_change_quote_coordinates(assets):
    _, _, req, raw = example(assets, n=0)
    content = deepcopy(req["content"])
    payload = json.loads(content[0]["text"])
    payload["article"]["paragraphs"][0]["start"] = 1
    content[0]["text"] = json.dumps(payload)
    with pytest.raises(ValueError, match="^delivery_context_invalid$"):
        codec().decode(delivered(raw), content)
