"""Typed semantic failures expose only bounded, structural repair metadata."""

import pytest

from src.sa import article_review_decisions as comparison
from src.sa import article_review_dossiers as reading
from tests.test_sa_article_review_decisions import assets, check, packet_for, result, source
from tests.test_sa_article_review_dossiers import make_article, prepare, raw_result, request, validate


@pytest.fixture
def validation_case(assets):
    def make(stage):
        if stage == "dossier":
            article = make_article(0)
            images = prepare(article, assets)
            raw = raw_result(request(article, images, assets), article, images)
            return raw, lambda: validate(raw, article, images), reading.DossierError
        article, dossier, _ = source(assets)
        packet = packet_for((article,), event=False)
        raw = result(packet, (dossier,))
        return raw, lambda: check(raw, packet, (dossier,)), comparison.ComparisonError
    return make


def detached(error, stage):
    assert str(error) == f"{stage}_result_invalid"
    assert error.__cause__ is None and error.__context__ is None
    assert isinstance(error.locations, tuple) and len(error.locations) <= 8
    assert all(isinstance(path, tuple) and len(".".join(map(str, path))) <= 512
               for path in error.locations)


@pytest.mark.parametrize("stage,field", [("dossier", "claims"), ("comparison", "relations")])
def test_canonical_omission_exposes_typed_structural_metadata(validation_case, stage, field):
    raw, run, error_type = validation_case(stage)
    del raw[field]
    with pytest.raises(error_type) as caught:
        run()
    detached(caught.value, stage)
    assert caught.value.reason_code == "canonical_model"
    assert caught.value.locations == ((field,),)


@pytest.mark.parametrize("stage", ["dossier", "comparison"])
def test_unknown_extra_keys_and_values_never_enter_metadata(validation_case, stage):
    raw, run, error_type = validation_case(stage)
    for i in range(12):
        raw[f"private-input-key-{i}"] = "private-input-value"
    with pytest.raises(error_type) as caught:
        run()
    detached(caught.value, stage)
    assert caught.value.reason_code == "canonical_model"
    assert caught.value.locations == (("[key]",),) * 8
    assert "private-input" not in repr(vars(caught.value)) + repr(caught.value)


@pytest.mark.parametrize("stage,field", [("dossier", "claims"), ("comparison", "relations")])
def test_extra_trusted_field_name_is_still_masked(validation_case, stage, field):
    raw, run, error_type = validation_case(stage)
    raw[field][0]["text" if stage == "comparison" else "target"] = "private-input-value"
    with pytest.raises(error_type) as caught:
        run()
    detached(caught.value, stage)
    assert caught.value.reason_code == "canonical_model"
    assert caught.value.locations == ((field, 0, "[key]"),)


@pytest.mark.parametrize("stage", ["dossier", "comparison"])
def test_unrecognized_error_message_is_not_promoted_to_semantic_code(validation_case, stage):
    raw, run, error_type = validation_case(stage)
    raw["not-json"] = float("nan")
    with pytest.raises(error_type) as caught:
        run()
    detached(caught.value, stage)
    assert caught.value.reason_code is None and caught.value.locations == ()


def test_host_inventory_omission_keeps_its_fixed_integrity_reason(validation_case):
    raw, run, error_type = validation_case("comparison")
    raw["input_claim_inventory"][0]["claim_ids"] = []
    with pytest.raises(error_type) as caught:
        run()
    detached(caught.value, "comparison")
    assert caught.value.reason_code == "comparison_input_inventory_invalid"
    assert caught.value.locations == (("input_claim_inventory",),)


def test_source_error_keeps_reason_without_retaining_source_value(validation_case):
    raw, run, error_type = validation_case("dossier")
    raw["claims"][0]["evidence"][0]["quote"] = "private-input-value"
    with pytest.raises(error_type) as caught:
        run()
    detached(caught.value, "dossier")
    assert caught.value.reason_code == "dossier_quote_mismatch"
    assert caught.value.locations == (("claims", 0, "evidence", 0),)
    assert "private-input-value" not in repr(vars(caught.value)) + repr(caught.value)


@pytest.mark.parametrize("error_type", [reading.DossierError, comparison.ComparisonError])
def test_input_errors_have_no_repair_metadata_by_default(error_type):
    error = error_type("input_invalid")
    assert error.reason_code is None and error.locations == ()
