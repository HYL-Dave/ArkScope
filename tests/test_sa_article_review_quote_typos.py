"""Requested lexical typo contract, beyond mechanical soft-hyphen recovery."""

from copy import deepcopy

import pytest

from src.sa import article_review_diagnostics as diagnostics
from tests.test_sa_article_review_delivery_quote import case, LOCATION
from tests.test_sa_article_review_dossier_delivery import codec
from tests.test_sa_article_review_dossiers import assets, validate


SOURCE = "Regional development supports productivity."


@pytest.mark.parametrize("reference", ["p1", "p2"])
@pytest.mark.parametrize("source,quote", [
    (SOURCE, "Regional develpment supports productivity."),
    (SOURCE, "Regional developement supports productivity."),
    ("Corporate management improves productivity.", "Corporate managment improves productivity."),
    ("Corporate management improves productivity.", "Corporate managemment improves productivity."),
    ("Regional marketing supports productivity.", "Regional markting supports productivity."),
    ("Development improves organizational productivity.", "Developement improves organizational productivity."),
    ("Regional **development** supports productivity.", "Regional develpment supports productivity."),
    ("Regional development supports 12 employees.", "Regional develpment supports 12 employees."),
    ("International development cannot proceed independently.",
     "International develpment cannot proceed independently."),
])
def test_single_missing_or_extra_letter_recovers_original_evidence(assets, reference, source, quote):
    article, images, content, value = case(assets, ["Unrelated.", source], quote, reference=reference)
    before = deepcopy((content, value))
    with diagnostics.diagnostic_scope() as capture:
        result = codec().decode(value, content)
        assert capture.summary().model_dump(mode="json")["corrections"] == [
            dict(kind="citation_approximate", loc="claims.0.evidence.0")]
        assert quote not in capture.summary().model_dump_json()
        assert source not in capture.summary().model_dump_json()
    citation = result["claims"][0]["evidence"][0]
    assert citation == dict(kind="paragraph", paragraph_id="p1", quote=source,
                           start=12, end=12 + len(source),
                           source_version_sha256=result["source_version_sha256"])
    assert article.body[citation["start"]:citation["end"]] == source
    assert validate(result, article, images).claims[0].evidence[0].quote == source
    assert (content, value) == before


@pytest.mark.parametrize("source,quote", [
    (SOURCE, "Regional development advances productivity."),
    (SOURCE, "Regional productivity supports development."),
    (SOURCE, "Regional develpment supports productivty."),
    (SOURCE, "Regional develpment supports productivity?"),
    (SOURCE, "Regional developmant supports productivity."),
    (SOURCE, "Regional devxlopement supports productivity."),
    (SOURCE, "Regional develpoment supports productivity."),
    (SOURCE, "Regional developpeement supports productivity."),
    (SOURCE, "Regional dvelopment supports productivity."),
    (SOURCE, "Regional developmen supports productivity."),
    ("Regional planning supports productivity.", "Regional planing supports productivity."),
    ("Regional d\u00e9veloppement supports productivity.", "Regional d\u00e9veloppment supports productivity."),
    ("Regional q\u0338development supports productivity.", "Regional q\u0338develpment supports productivity."),
    ("Regional q\u200ddevelopment supports productivity.", "Regional q\u200ddevelpment supports productivity."),
    ("Regional part_development supports productivity.", "Regional part_develpment supports productivity."),
    ("Regional Q3development supports productivity.", "Regional Q3develpment supports productivity."),
    ("Regional 12 development projects continued.", "Regional 12 develpment projects continued."),
    ("Regional twelve development projects continued.", "Regional twelve develpment projects continued."),
    ("Observations measured 12 milligrams precisely.", "Observations measured 12 milligrms precisely."),
    ("Generators supplied 12 megawatts continuously.", "Generators supplied 12 megawats continuously."),
    ("Generators supplied megawatts continuously.", "Generators supplied megawats continuously."),
    ("International renminbi transactions.", "International renminbbi transactions."),
    ("Regional seventeen subscriptions continued.", "Regional seventen subscriptions continued."),
    ("Observers recorded 12.5 percent consistently.", "Observers recorded 125 percent consistently."),
    ("Observers recorded -12 percent consistently.", "Observers recorded 12 percent consistently."),
    ("Production reached millions annually.", "Production reached billions annually."),
    ("Observers described ineffective interventions.", "Observers described effective interventions."),
    ("Observers described unprofitable operations.", "Observers described profitable operations."),
    ("Observers described unprofitable operations.", "Observers described unprofitale operations."),
    ("Observers described potentially variable forecasts.", "Observers described potentally variable forecasts."),
    ("Managers considered necessarily variable forecasts.", "Managers considered necessarly variable forecasts."),
    ("Management will approve regional development.", "Management may approve regional development."),
    ("Management did not approve regional development.", "Management did approve regional development."),
    ("Management scheduled september announcements.", "Management scheduled septemer announcements."),
    ("Management scheduled 2026-11-02 announcements.", "Management scheduled 2026-11-03 announcements."),
    ("International potentially complex configurations.", "International potentally complex configurations."),
    ("International necessarily complex configurations.", "International necessarly complex configurations."),
    ("International unprofitable manufacturing.", "International unprofitale manufacturing."),
    ("International prohibited manufacturing.", "International prohibted manufacturing."),
    ("International september announcements.", "International septemer announcements."),
])
def test_spelling_like_semantic_or_protected_changes_never_succeed(assets, source, quote):
    _, _, content, value = case(assets, [source], quote)
    with diagnostics.diagnostic_scope() as capture:
        with pytest.raises(ValueError, match="^delivery_quote_(missing|ambiguous)$") as caught:
            codec().decode(value, content)
        assert caught.value.diagnostic_location == (*LOCATION, "quote")
        assert capture.summary().corrections == ()


@pytest.mark.parametrize("paragraphs,quote", [
    (["Regional soldering improves productivity.", "Regional soldiering improves productivity."],
     "Regional solderring improves productivity."),
    (["Specialists documented prostate abnormalities.", "Specialists documented prostrate abnormalities."],
     "Specialists documented prosttrate abnormalities."),
    (["Regional depreciation affected profitability.", "Regional deprecation affected profitability."],
     "Regional deprecciation affected profitability."),
])
def test_valid_word_alternatives_are_ambiguous_not_a_lexical_proof(assets, paragraphs, quote):
    _, _, content, value = case(assets, paragraphs, quote)
    with diagnostics.diagnostic_scope() as capture:
        with pytest.raises(ValueError, match="^delivery_quote_ambiguous$"):
            codec().decode(value, content)
        assert capture.summary().corrections == ()


@pytest.mark.parametrize("paragraphs", [
    [SOURCE, SOURCE],
    [SOURCE + " " + SOURCE],
    [SOURCE, "Regional developments supports productivity."],
    ["Regional developments supports productivity.", SOURCE],
])
def test_typo_never_selects_best_or_first_of_repeated_similar_windows(assets, paragraphs):
    _, _, content, value = case(assets, paragraphs, "Regional develpment supports productivity.")
    with diagnostics.diagnostic_scope() as capture:
        with pytest.raises(ValueError, match="^delivery_quote_ambiguous$"):
            codec().decode(value, content)
        assert capture.summary().corrections == ()
