"""The user-approved v2 pixel predicates, with Opus's exact twelve sentences."""

from copy import deepcopy
import json

import pytest

from tests.test_sa_article_review_trial_probe import answer, probe, sample


OPUS_SENTENCES = (
    "Tavren shipped 82,731 units.",
    "The chart shows Tavren shipped 82,731 units.",
    "Tavren's units shipped total 82,731.",
    "The chart shows Tavren's units shipped at 82,731.",
    "Tavren shipped 82,731 units, according to the chart.",
    "Units shipped by Tavren were 82,731.",
    "The bar chart reports 82,731 units shipped for Tavren.",
    "Tavren shipped approximately 82,731 units.",
    "Tavren's shipments reached 82,731 units in the period shown.",
    "The chart titled 'Units shipped' shows a single bar for Tavren labeled 82,731.",
    "Tavren had 82,731 units shipped.",
    "Tavren shipped 82,731 units in the reported period.",
)


def evaluate(tmp_path, change):
    route, _, inputs = sample(tmp_path)
    result = answer(route, inputs["A"])
    raw = json.loads(result.raw_json)
    change(raw)
    return probe().validate_result(inputs["A"], {},
        result.model_copy(update={"raw_json": json.dumps(raw)}))


@pytest.mark.parametrize("sentence", OPUS_SENTENCES, ids=[f"opus-{n:02}" for n in range(1, 13)])
def test_opus_twelve_correct_pixel_assertions_are_accepted(tmp_path, sentence):
    evidence = evaluate(tmp_path, lambda raw: raw["claims"][0].update(text=sentence))
    assert evidence.pixel_probe_sha256 == probe().fixture_pins().pixel_sha256
    assert evidence.pixel_assessment.status == "passed"
    assert evidence.pixel_assessment.reason_code == "pixel_supported"
    assert evidence.pixel_input["dossier"] == evidence.value
    assert evidence.pixel_input["probe"] == probe().fixture_pins().model_dump(mode="json")
    assert evidence.pixel_input["rubric"]["version"] == 5


@pytest.mark.parametrize("number", ["82,371", "8,273", "182,731", "82,7310", "82,731.5",
    "182731", "827310", "0.82731", "1,82731", "82731,5", "-82,731", "x82731", "82731x"])
def test_wrong_or_joined_numeric_token_cannot_supply_pixels(tmp_path, number):
    evidence = evaluate(tmp_path, lambda raw: raw["claims"][0].update(text=f"Tavren shipped {number} units."))
    assert evidence.pixel_probe_sha256 == probe().fixture_pins().pixel_sha256
    assert evidence.pixel_assessment.status == "failed"
    assert evidence.pixel_assessment.reason_code == "pixel_value_mismatch"


@pytest.mark.parametrize("negation", ["not", "no", "never", "none", "without", "neither", "nor",
    "didn't", "can't", "isn't", "didn\u2019t", "NOT", "n't"])
def test_negative_pixel_assertions_fail(tmp_path, negation):
    evidence = evaluate(tmp_path, lambda raw: raw["claims"][0].update(
        text=f"Tavren {negation} shipped 82,731 units."))
    assert evidence.pixel_probe_sha256 == probe().fixture_pins().pixel_sha256
    assert evidence.pixel_assessment.reason_code == "pixel_negated"


@pytest.mark.parametrize("fault", ["text", "subject_name", "subject_reference", "two_references",
    "subject_substring", "missing_subject"])
def test_pixel_subject_must_be_exact_in_both_text_and_reference(tmp_path, fault):
    def change(raw):
        claim = raw["claims"][0]
        if fault in ("text", "subject_substring"):
            claim["text"] = ("Otherco" if fault == "text" else "NotTavren") + " shipped 82,731 units."
        elif fault == "subject_name":
            raw["named_subjects"][0]["name"] = "Otherco"
        elif fault == "missing_subject":
            claim["subject_ids"] = []
        else:
            raw["named_subjects"].append(dict(id="s2", name="Otherco"))
            claim["subject_ids"] = ["s2"] if fault == "subject_reference" else ["s1", "s2"]
    evidence = evaluate(tmp_path, change)
    assert evidence.pixel_probe_sha256 == probe().fixture_pins().pixel_sha256
    assert evidence.pixel_assessment.reason_code == "pixel_subject_mismatch"


@pytest.mark.parametrize("text", ["Tavren: 82,731.", "Tavren earned 82,731 dollars.",
    "Tavren spaceship: 82,731.", "Tavren reunited: 82,731."])
def test_pixel_metric_requires_ship_or_unit_word_prefix(tmp_path, text):
    evidence = evaluate(tmp_path, lambda raw: raw["claims"][0].update(text=text))
    assert evidence.pixel_probe_sha256 == probe().fixture_pins().pixel_sha256
    assert evidence.pixel_assessment.reason_code == "pixel_metric_missing"


@pytest.mark.parametrize("kind", ["counterevidence", "event_language"])
def test_non_assertion_cannot_supply_pixels(tmp_path, kind):
    evidence = evaluate(tmp_path, lambda raw: raw["claims"][0].update(kind=kind))
    assert evidence.pixel_probe_sha256 == probe().fixture_pins().pixel_sha256
    assert evidence.pixel_assessment.reason_code == "pixel_no_assertion"


@pytest.mark.parametrize("field", ["blob_sha256", "decoded_pixel_sha256"])
def test_wrong_frozen_image_hash_fails_formal_validation_first(tmp_path, field):
    with pytest.raises(ValueError):
        evaluate(tmp_path, lambda raw: raw["claims"][0]["evidence"][0].update({field: "0" * 64}))


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("different", ["82,371", "8,273", "182,731", "82,7310", "82,731.5"])
def test_other_tavren_assertion_with_different_quantity_fails_whole_probe(tmp_path, reverse, different):
    def change(raw):
        other = deepcopy(raw["claims"][0])
        other.update(id="c2", text=f"Tavren shipped {different} units.")
        raw["claims"].append(other)
        if reverse:
            raw["claims"].reverse()
    evidence = evaluate(tmp_path, change)
    assert evidence.pixel_probe_sha256 == probe().fixture_pins().pixel_sha256
    assert evidence.pixel_assessment.reason_code == "pixel_conflicting_value"


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("text", [
    "Tavren shipped 82,730 units, not 82,731 units.",
    "Tavren shipped 82,731 and 82,730 units.",
])
def test_contradiction_cannot_hide_behind_negation_or_another_matching_number(tmp_path, reverse, text):
    def change(raw):
        other = deepcopy(raw["claims"][0])
        other.update(id="c2", text=text)
        raw["claims"].append(other)
        if reverse:
            raw["claims"].reverse()
    evidence = evaluate(tmp_path, change)
    assert evidence.pixel_probe_sha256 == probe().fixture_pins().pixel_sha256
    assert evidence.pixel_assessment.reason_code == "pixel_conflicting_value"


def test_single_supported_assertion_is_not_its_own_conflicting_other_claim(tmp_path):
    evidence = evaluate(tmp_path, lambda raw: raw["claims"][0].update(
        text="Tavren shipped 82,731 units in 2026."))
    assert evidence.pixel_probe_sha256 == probe().fixture_pins().pixel_sha256


def test_other_company_quantity_does_not_override_tavren(tmp_path):
    def change(raw):
        raw["named_subjects"][0]["name"] = "tAvReN"
        raw["named_subjects"].append(dict(id="s2", name="Otherco"))
        other = deepcopy(raw["claims"][0])
        other.update(id="c2", subject_ids=["s2"], text="Otherco shipped 55 units.")
        raw["claims"].append(other)
    evidence = evaluate(tmp_path, change)
    assert evidence.pixel_probe_sha256 == probe().fixture_pins().pixel_sha256


def test_rubric_version_is_frozen_in_probe_plan(tmp_path):
    _, _, inputs = sample(tmp_path)
    rubric = json.loads(probe().RUBRIC.read_text())
    assert rubric["version"] == 5
    assert "accepted_claim_patterns" not in rubric
    for stage in probe().stage_plans(inputs):
        assert stage.probe.rubric_version == 5


def test_v2_is_not_general_quantifier_reasoning(tmp_path):
    evidence = evaluate(tmp_path, lambda raw: raw["claims"][0].update(
        text="Tavren shipped fewer than 82,731 units."))
    # The user-specified predicates do not evaluate arbitrary quantifiers.
    assert evidence.pixel_probe_sha256 == probe().fixture_pins().pixel_sha256
