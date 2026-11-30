"""Model prose is lossless; total-byte and source/identity guards remain finite."""

from copy import deepcopy
import json

import pytest

from src.sa import article_review_dossiers as a
from src.sa import article_review_decisions as b
from src.sa import article_review_delivery as delivery
from src.sa import article_review_comparison_delivery as compact
from src.sa.article_review_dossier_delivery import DossierDelivery, encode, decode
from src.sa.article_review_fingerprints import dossier_key
from tests.test_sa_article_review_dossiers import assets, make_article, prepare, raw_result, request, validate
from tests.test_sa_article_review_decisions import packet_for, build, unit, source, result, check
from tests.test_sa_article_review_comparison_delivery import cases, semantic


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


@pytest.mark.parametrize("field", ["claim", "name", "gap"])
@pytest.mark.parametrize("length", [999, 1000, 1001, 1710])
def test_a_text_and_prefixed_gaps_round_trip_without_per_field_limit(assets, field, length):
    article = make_article(0)
    images = prepare(article, assets)
    req = request(article, images, assets)
    raw = raw_result(req, article, images)
    text = "\u6e2c" * length
    if field == "claim":
        raw["claims"][0]["text"] = text
    elif field == "name":
        raw["named_subjects"][0]["name"] = text
    else:
        raw["coverage"]["gaps"] = [text]
    dossier = validate(raw, article, images)
    assert decode(encode(raw, req["content"]), req["content"]) == raw
    assert a.ArticleDossier.model_validate_json(dossier.model_dump_json()) == dossier
    if field == "gap":
        assert dossier.coverage.gaps[0] == "model:" + text
        packet = packet_for((article,), event=False)
        built = build(packet, (dossier,), assets)
        projected = compact.project(json.loads(built["content"][0]["text"]))
        assert any(row["description"] == "model:" + text for row in projected["dossier_gaps"])


def replace_prose(value, text):
    if isinstance(value, dict):
        for key in value:
            if key in {"reason", "missing_evidence"}:
                value[key] = text
            elif key == "keypoints":
                value[key] = [text for _ in value[key]]
            else:
                replace_prose(value[key], text)
    elif isinstance(value, list):
        for child in value:
            replace_prose(child, text)


@pytest.mark.parametrize("event", [False, True])
@pytest.mark.parametrize("outcome", ["relation", "negative", "abstention"])
def test_all_b_prose_fields_survive_delivery_and_validation(cases, event, outcome):
    payload, raw, packet, uid, dossiers, built = cases(event=event, outcome=outcome)
    text = "\u5206\u6790" * 1200
    replace_prose(raw, text)
    checked = b.validate_comparison(raw, packet=packet, unit_id=uid, dossiers=dossiers)
    value = compact.encode(raw, payload)
    assert semantic(compact.decode(value, payload)) == semantic(raw)
    _, schema = delivery.project_content("comparison", built["content"])
    decoded = delivery.decode_result(value, stage="comparison", limit=b.MAX_RESULT_BYTES,
        wire=dict(response_schema=schema, canonical_content=built["content"],
                  canonical_schema=b.ComparisonResult.model_json_schema()))
    assert semantic(json.loads(decoded)) == semantic(raw)
    assert text in checked.model_dump_json()


def limits(value):
    if isinstance(value, dict):
        if "maxLength" in value:
            yield value["maxLength"]
        for child in value.values():
            yield from limits(child)
    elif isinstance(value, list):
        for child in value:
            yield from limits(child)


@pytest.mark.parametrize("model", [a.DossierResult, a.ArticleDossier, DossierDelivery,
    b.ComparisonResult, b.ValidatedDecision, compact.General, compact.Transaction, compact._Gap])
def test_generated_contracts_have_no_1000_or_1006_text_caps(model):
    assert not {1000, 1006}.intersection(limits(model.model_json_schema()))


def test_new_versions_and_prompt_request_bounds_remove_old_limits(assets):
    from tools.dev.sa_review_trial.real_budget import _B_BOUNDS
    assert (a.PROMPT_VERSION, a.SCHEMA_VERSION, a.VALIDATOR_VERSION) == ("8", "2", "6")
    assert (b.PROMPT_VERSION, b.SCHEMA_VERSION, b.VALIDATOR_VERSION) == ("16", "5", "14")
    assert delivery.DELIVERY_VERSION == "8"
    article, dossier, req_a = source(assets)
    req_b = build(packet_for((article,)), (dossier,), assets)
    assert _B_BOUNDS == req_b["bounds"]
    for req in (req_a, req_b):
        assert "1000 Unicode codepoints" not in req["system"]
        assert "1006" not in req["system"]
        assert not any("codepoints" in name for name in req["bounds"])
    assert a.MAX_DOSSIER_BYTES == b.MAX_RESULT_BYTES == 100 * 1024 * 1024


def test_old_a_remains_readable_but_cannot_authorize_new_b_or_cache(assets):
    article, current, _ = source(assets)
    old = current.model_dump(mode="json")
    old["schema_version"] = 1
    generation = current.provenance.generation
    generation.update(prompt_version="7", schema_version="1", validator_version="5")
    old["provenance"]["generation_json"] = encoded(generation)
    old["dossier_key"] = dossier_key(article,
        image_versions=current.provenance.fingerprint_image_versions, generation=generation)
    serialized = encoded(old)
    restored = a.ArticleDossier.model_validate_json(serialized)
    assert restored.model_dump(mode="json") == old
    assert restored.complete_cache_key is None
    packet = packet_for((article,))
    with pytest.raises(b.ComparisonError):
        build(packet, (restored,), assets)
    assert encoded(old) == serialized


def test_old_validated_b_retains_original_schema_and_payload(assets):
    article, dossier, _ = source(assets)
    packet = packet_for((article,))
    checked = check(result(packet, (dossier,)), packet, (dossier,))
    old = checked.model_dump(mode="json")
    old["schema_version"] = 4
    restored = b.ValidatedDecision.model_validate_json(encoded(old))
    assert restored.model_dump(mode="json") == old
    assert restored.schema_version == 4


def test_old_schema_cannot_be_relabelled_by_new_generation_metadata(assets):
    article, current, _ = source(assets)
    old = a.ArticleDossier.model_validate_json(current.model_copy(update={"schema_version": 1}).model_dump_json())
    assert old.complete_cache_key is None
    with pytest.raises(b.ComparisonError):
        build(packet_for((article,)), (old,), assets)


@pytest.mark.parametrize("stage", ["a", "b"])
def test_old_canonical_response_is_not_a_new_model_answer(assets, stage):
    from pydantic import ValidationError
    article, dossier, req = source(assets)
    if stage == "a":
        raw = raw_result(req, article, prepare(article, assets))
        raw["schema_version"] = 1
        model = a.DossierResult
    else:
        raw = result(packet_for((article,)), (dossier,))
        raw["schema_version"] = 4
        model = b.ComparisonResult
    with pytest.raises(ValidationError):
        model.model_validate_json(encoded(raw))


@pytest.mark.parametrize("stage", ["a", "b"])
def test_total_utf8_bound_still_rejects_long_otherwise_valid_answer(assets, monkeypatch, stage):
    article, dossier, req = source(assets)
    images = prepare(article, assets)
    if stage == "a":
        raw = raw_result(req, article, images)
        raw["claims"][0]["text"] = "\u6e2c" * 2000
        accepted = validate(raw, article, images)
        length = len(accepted.model_dump_json().encode())
        monkeypatch.setattr(a, "MAX_DOSSIER_BYTES", length)
        assert validate(raw, article, images) == accepted
        raw["claims"][0]["text"] += "x"
        with pytest.raises(a.DossierError) as caught:
            validate(raw, article, images)
        assert caught.value.reason_code in {"dossier_size_limit", "canonical_model"}
    else:
        packet = packet_for((article,))
        raw = result(packet, (dossier,))
        raw["relations"][0]["reason"] = "\u6e2c" * 2000
        length = len(encoded(raw).encode())
        monkeypatch.setattr(b, "MAX_RESULT_BYTES", length)
        check(raw, packet, (dossier,))
        raw["relations"][0]["reason"] += "x"
        with pytest.raises(b.ComparisonError) as caught:
            check(raw, packet, (dossier,))
        assert caught.value.reason_code == "comparison_result_bound"


@pytest.mark.parametrize("value", ["", 42, None])
def test_removing_text_cap_does_not_relax_nonempty_strict_type(assets, value):
    article = make_article(0)
    images = prepare(article, assets)
    raw = raw_result(request(article, images, assets), article, images)
    raw["claims"][0]["text"] = value
    with pytest.raises(a.DossierError):
        validate(raw, article, images)
