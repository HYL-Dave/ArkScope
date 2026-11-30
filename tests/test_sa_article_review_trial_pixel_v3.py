"""Sentence-local pixel negation; all evidence is synthetic and offline."""

import pytest

from tests.test_sa_article_review_trial_pixel_v2 import evaluate
from tests.test_sa_article_review_trial_probe import probe, sample


def test_exact_reviewed_text_with_missing_reporting_period_passes(tmp_path):
    text = ('The chart is titled "Units shipped" and displays 82,731 for Tavren. '
            'It does not show a reporting period.')
    evidence = evaluate(tmp_path, lambda raw: raw["claims"][0].update(text=text))
    assert evidence.pixel_assessment.status == "passed"
    assert evidence.pixel_assessment.reason_code == "pixel_supported"
    assert evidence.pixel_probe_sha256 == probe().fixture_pins().pixel_sha256
    assert evidence.value["claims"][0]["text"] == text
    assert evidence.pixel_input["rubric"]["version"] == 5


@pytest.mark.parametrize("aside,reason", [
    ("No reporting period is shown.", "pixel_supported"),
    ("No units are forecast.", "pixel_supported"),
    ("82,731 is not a reporting period.", "pixel_negated"),
    ("The chart does not show 2026 unit forecasts.", "pixel_supported"),
    ("No 82,731.5 unit forecast is provided.", "pixel_supported"),
    ("82,731 spaceships are not depicted.", "pixel_negated"),
    ("82,731 reunited items are not depicted.", "pixel_negated"),
])
@pytest.mark.parametrize("aside_first", [False, True])
def test_negation_requires_accepted_number_in_the_same_sentence(tmp_path, aside, reason, aside_first):
    supported = "Tavren shipped 82,731 units."
    text = f"{aside} {supported}" if aside_first else f"{supported} {aside}"
    evidence = evaluate(tmp_path, lambda raw: raw["claims"][0].update(text=text))
    passed = reason == "pixel_supported"
    assert evidence.pixel_assessment.status == ("passed" if passed else "failed")
    assert evidence.pixel_assessment.reason_code == reason
    assert evidence.pixel_probe_sha256 == probe().fixture_pins().pixel_sha256


@pytest.mark.parametrize("number", ["82,731", "82731"])
def test_numeric_rebuttal_without_metric_in_its_sentence_is_negated(tmp_path, number):
    text = f"The chart shows Tavren's units shipped. It is not {number}."
    evidence = evaluate(tmp_path, lambda raw: raw["claims"][0].update(text=text))
    assert evidence.pixel_assessment.status == "failed"
    assert evidence.pixel_assessment.reason_code == "pixel_negated"
    assert evidence.pixel_probe_sha256 == probe().fixture_pins().pixel_sha256
    assert evidence.value["claims"][0]["text"] == text


@pytest.mark.parametrize("boundary", [". ", "! ", "? ", ".\n", "."])
def test_sentence_endings_isolate_unrelated_negation(tmp_path, boundary):
    text = f"Tavren shipped 82,731 units{boundary}It does not show a reporting period."
    evidence = evaluate(tmp_path, lambda raw: raw["claims"][0].update(text=text))
    assert evidence.pixel_assessment.status == "passed"
    assert evidence.pixel_probe_sha256 == probe().fixture_pins().pixel_sha256


@pytest.mark.parametrize("text", [
    'The chart is titled "Units shipped" and does not display 82,731 for Tavren. '
    'A reporting period is shown.',
    "Tavren shipped 82,731 units. Tavren did not ship 82,731 units.",
    "Tavren did not ship 82731 units. A reporting period is shown.",
    "Tavren shipped 82,731 units in 1.5 days, not in the reported period.",
    "Not in 1.5 days did Tavren ship 82,731 units.",
    "Tavren shipped 82,731 units with a 1,500-unit forecast, not a reporting period.",
    "Not with a 1,500-unit forecast did Tavren ship 82,731 units.",
    "Tavren shipped 82,731 units, not 82,730 units.",
    "Tavren shipped 82,731 units; 82,731 is not a reporting period.",
    "Tavren shipped 82,731 units\nnot in the reported period.",
])
def test_negated_number_sentence_fails_without_splitting_numeric_punctuation(tmp_path, text):
    evidence = evaluate(tmp_path, lambda raw: raw["claims"][0].update(text=text))
    assert evidence.pixel_probe_sha256 == probe().fixture_pins().pixel_sha256
    assert evidence.pixel_assessment.status == "failed"
    assert evidence.pixel_assessment.reason_code == "pixel_negated"


@pytest.mark.parametrize("number", [
    "82,731.5", "1.82731", "1,82731", ".82731", "82731,5",
    "-82,731", "+82,731", "182,731", "82731x",
])
def test_negation_does_not_turn_invalid_numeric_tokens_into_accepted_numbers(tmp_path, number):
    evidence = evaluate(tmp_path, lambda raw: raw["claims"][0].update(
        text=f"The chart does not show {number} units shipped for Tavren."))
    assert evidence.pixel_probe_sha256 == probe().fixture_pins().pixel_sha256
    assert evidence.pixel_assessment.status == "failed"
    assert evidence.pixel_assessment.reason_code == "pixel_value_mismatch"


def test_known_limitation_separate_sentence_refuting_number_is_not_caught(tmp_path):
    evidence = evaluate(tmp_path, lambda raw: raw["claims"][0].update(
        text="Tavren shipped 82,731 units. That number is not correct."))
    # V5 cannot resolve a negation in another sentence without the number.
    assert evidence.pixel_assessment.status == "passed"
    assert evidence.pixel_probe_sha256 == probe().fixture_pins().pixel_sha256


@pytest.mark.parametrize("version", [2, 3])
def test_probe_pins_reject_stale_version(version):
    from tools.dev.sa_review_trial.contracts import ProbePins
    pins = probe().fixture_pins().model_dump(mode="json")
    pins["rubric_version"] = version
    with pytest.raises(ValueError, match="rubric_version"):
        ProbePins.model_validate(pins)


@pytest.mark.parametrize("version", [2, 3])
def test_stale_input_pins_fail_before_build(tmp_path, version):
    route, _, inputs = sample(tmp_path)
    inputs["A"]["probe"]["rubric_version"] = version
    with pytest.raises(ValueError, match="trial_probe_changed"):
        probe().build_request(route, inputs["A"], {})
