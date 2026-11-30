"""Semicolon-local negation without changing formal dossier validation."""

import pytest

from tests.test_sa_article_review_trial_pixel_v2 import evaluate
from tests.test_sa_article_review_trial_probe import probe, sample
from tools.dev.sa_review_trial.contracts import ProbePins


@pytest.mark.parametrize("number", ["82,731", "82731"])
@pytest.mark.parametrize("boundary", ["; ", ";", ";\n", "\uFF1B "])
@pytest.mark.parametrize("aside_first", [False, True])
def test_semicolon_separates_independent_verification_disclaimer(tmp_path, number, boundary, aside_first):
    supported = f"The chart displays {number} units shipped for Tavren"
    aside = "it is not an independently verified measurement"
    text = (aside + boundary + supported if aside_first else supported + boundary + aside) + "."
    evidence = evaluate(tmp_path, lambda raw: raw["claims"][0].update(text=text))
    assert evidence.pixel_assessment.status == "passed"
    assert evidence.pixel_assessment.reason_code == "pixel_supported"
    assert evidence.pixel_probe_sha256 == probe().fixture_pins().pixel_sha256
    assert evidence.value["claims"][0]["text"] == text


@pytest.mark.parametrize("number", ["82,731", "82731"])
@pytest.mark.parametrize("template", [
    "The chart shows Tavren's units shipped; {number} is not the reported value.",
    "Tavren's units shipped are {number}, not an independently verified measurement; the chart is legible.",
])
def test_negation_in_the_numeric_clause_still_fails(tmp_path, number, template):
    text = template.format(number=number)
    evidence = evaluate(tmp_path, lambda raw: raw["claims"][0].update(text=text))
    assert evidence.pixel_assessment.status == "failed"
    assert evidence.pixel_assessment.reason_code == "pixel_negated"
    assert evidence.pixel_probe_sha256 == probe().fixture_pins().pixel_sha256
    assert evidence.value["claims"][0]["text"] == text


def test_previous_rubric_pins_do_not_admit_new_rules():
    pins = probe().fixture_pins().model_dump(mode="json")
    pins["rubric_version"] = 4
    with pytest.raises(ValueError, match="rubric_version"):
        ProbePins.model_validate(pins)


def test_old_input_pins_stop_before_request_build(tmp_path):
    route, _, inputs = sample(tmp_path)
    inputs["A"]["probe"]["rubric_version"] = 4
    inputs["A"]["probe"]["rubric_sha256"] = "ed254f3b3c0a707c18df62fc5b2ac01493b558383098bc83647bccec85cca889"
    with pytest.raises(ValueError, match="trial_probe_changed"):
        probe().build_request(route, inputs["A"], {})
