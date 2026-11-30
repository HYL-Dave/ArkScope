"""Bounded Stage A recovery must return an actual contiguous source span."""

from copy import deepcopy

import pytest

from src.sa import article_review_diagnostics as diagnostics
from src.sa.article_review_evidence import ParagraphRef
from tests.test_sa_article_review_dossier_delivery import codec, delivered
from tests.test_sa_article_review_dossiers import (
    assets, make_article, prepare, raw_result, request, validate,
)


LOCATION = ("claims", 0, "evidence", 0)
LONG_QUOTE = "Revenue rose strongly this quarter."


@pytest.fixture(autouse=True)
def corrections(monkeypatch):
    events = []
    # The diagnostics owner adds the API independently of this decoder change.
    monkeypatch.setattr(diagnostics, "observe_correction",
                        lambda kind, loc: events.append((kind, loc)), raising=False)
    return events


def case(assets, paragraphs, quote, *, reference="p1", article_id="a1"):
    article = make_article(0, body="\n\n".join(paragraphs))
    refs, start = [], 0
    for i, text in enumerate(paragraphs):
        refs.append(ParagraphRef(id=f"p{i}", start=start, end=start + len(text), text=text))
        start += len(text) + 2
    article = article.model_copy(update={"paragraphs": tuple(refs), "article_id": article_id})
    images = prepare(article, assets)
    req = request(article, images, assets)
    value = delivered(raw_result(req, article, images))
    value["claims"][0]["evidence"] = [dict(kind="paragraph", paragraph_id=reference, quote=quote)]
    return article, images, req["content"], value


def assert_repaired(assets, paragraphs, quote, source, corrections, *, reference="p1", target=0):
    article, images, content, value = case(assets, paragraphs, quote, reference=reference)
    before = deepcopy((content, value))
    result = codec().decode(value, content)
    citation = result["claims"][0]["evidence"][0]
    start = article.body.index(source)
    assert citation == dict(kind="paragraph", paragraph_id=f"p{target}", quote=source,
                           start=start, end=start + len(source),
                           source_version_sha256=result["source_version_sha256"])
    assert article.body[citation["start"]:citation["end"]] == citation["quote"]
    assert (content, value) == before
    assert validate(result, article, images).claims[0].evidence[0].quote == source
    kind = "citation_normalized" if reference == f"p{target + 1}" else "citation_retargeted"
    assert corrections == [(kind, LOCATION)]


@pytest.mark.parametrize("source,quote", [
    ("Revenue  rose.", "Revenue rose."),
    ("Revenue\t\n rose.", "Revenue rose."),
    ("Revenue  \n rose.", "Revenue rose."),
    ("Revenue\u00a0rose.", "Revenue rose."),
    ("\u201cRevenue\u201d \u2018rose\u2019\u2014strongly\u2013again.", '"Revenue" \'rose\'-strongly-again.'),
    ("Profit\u2010growth\u2011rate\u2012rose\u2015again\u2212today.", "Profit-growth-rate-rose-again-today."),
    ("\uff32\uff45\uff56\uff45\uff4e\uff55\uff45 rose.", "Revenue rose."),
    ("Cafe\u0301 revenue rose.", "Caf\u00e9 revenue rose."),
    ("Caf\u00e9 revenue rose.", "Cafe\u0301 revenue rose."),
    ("Profit o\ufb03ce rose.", "Profit office rose."),
    ("Profit \u1100\u1161\u11a8 rose.", "Profit \uac01 rose."),
    ("Profit a\u0315\u0300 rose.", "Profit \u00e0\u0315 rose."),
    ("Revenue \u2026 rose.", "Revenue ... rose."),
    ("Revenue **rose** strongly.", "Revenue rose strongly."),
    ("Revenue **rose**", "Revenue rose"),
    ("**Revenue** rose", "Revenue rose"),
    ("[Cafe\u0301](https://example.test/q)", "Caf\u00e9"),
    ("Revenue [rose](https://example.test/q) strongly.", "Revenue rose strongly."),
    ("Revenue [rose](<https://example.test/q>) strongly.", "Revenue rose strongly."),
    ("Revenue [**rose**](https://example.test/a_(b_(c))) strongly.", "Revenue rose strongly."),
    ("Revenue [rose](<https://example.test/a_(b)>) strongly.", "Revenue rose strongly."),
    ("Revenue [rose](https://example.test/a\\(b\\)) strongly.", "Revenue rose strongly."),
    ("Revenue [rose [again]](https://example.test/a_(b)) strongly.", "Revenue rose [again] strongly."),
    ("Revenue [rose](https://example.test/1) [strongly](https://example.test/2).", "Revenue rose strongly."),
])
def test_normalization_recovers_original_absolute_span(assets, corrections, source, quote):
    assert_repaired(assets, ["Preface \U0001f680.", "Lead: " + source + " Tail."], quote,
                    source, corrections, reference="p2", target=1)


def test_blockquote_markers_are_removed_only_at_line_starts(assets, corrections):
    source = "Revenue **rose**\n> strongly this quarter."
    assert_repaired(assets, ["> " + source], LONG_QUOTE, source, corrections)


def test_recovered_visible_span_does_not_count_hidden_destination_as_a_second_match(assets, corrections):
    source = "Revenue **rose**."
    paragraph = source + " [extra](<https://example.test/" + source + ">)"
    assert_repaired(assets, [paragraph], "Revenue rose.", source, corrections)


def test_exact_ambiguity_still_counts_hidden_link_destination(assets, corrections):
    quote = "Revenue **rose**."
    paragraph = quote + " [extra](<https://example.test/" + quote + ">)"
    _, _, content, value = case(assets, [paragraph], quote)
    with pytest.raises(ValueError, match="^delivery_quote_ambiguous$"):
        codec().decode(value, content)
    assert corrections == []


@pytest.mark.parametrize("source,quote", [
    ("Revenue **rose** strongly this quarter.", LONG_QUOTE),
    (LONG_QUOTE, "Revenue **rose** strongly this quarter."),
    ("ABCDEFGHIJKLMNOPQRST", "ABCDEFGHIJKLMNOPQRST"),
])
def test_unique_other_paragraph_retargets_with_one_correction(assets, corrections, source, quote):
    assert_repaired(assets, ["Unrelated preface.", source, "Unrelated conclusion."], quote,
                    source, corrections, target=1)


def test_cited_normalized_match_wins_over_other_paragraph(assets, corrections):
    source = "Revenue **rose** strongly this quarter."
    assert_repaired(assets, [source, LONG_QUOTE], LONG_QUOTE, source, corrections)


@pytest.mark.parametrize("unrelated", [
    "*A presentation transcript.*",
    "![Decorative header](https://example.test/image.png)",
    "A `publication` label.",
])
def test_unrelated_unmapped_markdown_does_not_block_unique_retarget(assets, corrections, unrelated):
    assert_repaired(assets, ["Unrelated introduction.", unrelated, LONG_QUOTE],
                    LONG_QUOTE, LONG_QUOTE, corrections, target=2)


@pytest.mark.parametrize("source,quote", [
    ("Revenue rose strongly this quarter.", "revenue rose strongly this quarter."),
    ("Lead: sector ranking, 4 out of 277.", "Sector ranking, 4 out of 277."),
])
def test_initial_capitalization_recovers_source_without_changing_claim(assets, corrections, source, quote):
    article, images, content, value = case(assets, [source, "*Unrelated.*"], quote)
    before = deepcopy(value)
    result = codec().decode(value, content)
    citation = result["claims"][0]["evidence"][0]
    expected = quote[0].swapcase() + quote[1:]
    assert citation["quote"] == expected
    assert article.body[citation["start"]:citation["end"]] == expected
    assert result["claims"][0]["text"] == before["claims"][0]["text"]
    assert value == before
    assert validate(result, article, images).claims[0].evidence[0].quote == expected
    assert corrections == [("citation_approximate", LOCATION)]


def test_initial_capitalization_does_not_choose_between_duplicates(assets, corrections):
    _, _, content, value = case(assets, ["sector ranking, 4 out of 277. " * 2],
                               "Sector ranking, 4 out of 277.")
    with pytest.raises(ValueError, match="^delivery_quote_ambiguous$"):
        codec().decode(value, content)
    assert corrections == []


@pytest.mark.parametrize("source,quote", [
    ("US revenue rose strongly this quarter.", "us revenue rose strongly this quarter."),
    ("Revenue rose 12 percent this quarter.", "revenue rose 13 percent this quarter."),
    ("Revenue did not rise strongly this quarter.", "revenue did rise strongly this quarter."),
    ("And then revenue rose strongly this quarter.", "And revenue rose strongly this quarter."),
])
def test_capitalization_recovery_does_not_change_acronyms_facts_or_words(assets, corrections, source, quote):
    _, _, content, value = case(assets, [source], quote)
    with pytest.raises(ValueError, match="^delivery_quote_(missing|ambiguous)$"):
        codec().decode(value, content)
    assert corrections == []


def test_retarget_length_uses_nfkc_expansion(assets, corrections):
    source = "\ufb03" * 7
    assert_repaired(assets, ["Unrelated.", source], source, source, corrections, target=1)


@pytest.mark.parametrize("paragraphs,quote", [
    (["Revenue  rose. Revenue\u00a0rose."], "Revenue rose."),
    (["\uff21\uff21\uff21"], "AA"),
    (["Unrelated.", LONG_QUOTE, LONG_QUOTE], LONG_QUOTE),
    (["Unrelated.", LONG_QUOTE + " " + LONG_QUOTE], LONG_QUOTE),
    (["Unrelated.", LONG_QUOTE, "Revenue **rose** strongly this quarter."], LONG_QUOTE),
    (["Revenue  rose strongly this quarter. " * 2, LONG_QUOTE], LONG_QUOTE),
])
def test_normalized_or_retarget_ambiguity_never_picks_first(assets, corrections, paragraphs, quote):
    _, _, content, value = case(assets, paragraphs, quote)
    with pytest.raises(ValueError, match="^delivery_quote_ambiguous$") as exc:
        codec().decode(value, content)
    assert exc.value.diagnostic_location == (*LOCATION, "quote")
    assert corrections == []


@pytest.mark.parametrize("paragraphs,quote,reason", [
    (["\ufb03abcdefghijklmnopqr", "fiabcdefghijklmnopqr"],
     "fiabcdefghijklmnopqr", "delivery_quote_missing"),
    (["Unrelated.", "\ufb03abcdefghijklmnopqr", "fiabcdefghijklmnopqr"],
     "fiabcdefghijklmnopqr", "delivery_quote_ambiguous"),
    ([LONG_QUOTE + " `extra`", LONG_QUOTE], "Revenue **rose** strongly this quarter.", "delivery_quote_missing"),
    (["Unrelated.", LONG_QUOTE + " `extra`", LONG_QUOTE], LONG_QUOTE, "delivery_quote_ambiguous"),
])
def test_unprovable_span_is_not_treated_as_absent_for_retarget(assets, corrections, paragraphs, quote, reason):
    _, _, content, value = case(assets, paragraphs, quote)
    with pytest.raises(ValueError, match="^" + reason + "$"):
        codec().decode(value, content)
    assert corrections == []


@pytest.mark.parametrize("source,quote", [
    (LONG_QUOTE, "Revenue increased strongly this quarter."),
    (LONG_QUOTE, "Revenue ... this quarter."),
    (LONG_QUOTE, "Revenue \u2026 this quarter."),
    ("Revenue > rose strongly this quarter.", LONG_QUOTE),
    ("Revenue was weak but rose strongly this quarter.", LONG_QUOTE),
    ("Revenue [rose](https://example.test/a_(b) strongly.", "Revenue rose strongly."),
    ("Revenue [outer [rose](https://example.test/x)](https://example.test/y).", "Revenue outer rose."),
    ("Revenue `**rose**` strongly.", "Revenue `rose` strongly."),
    ("Revenue ![rose](https://example.test/x) strongly.", "Revenue rose strongly."),
    ("Revenue [rose](https://example.test/hidden) strongly.", "Revenue hidden strongly."),
    ("Revenue **\ufb03** rose.", "fi rose."),
    ("Revenue **e\u0301** rose.", "e rose."),
    ("Revenue **a\u0315\u0300** rose.", "\u00e0 rose."),
])
def test_no_paraphrase_ellipsis_or_unsafe_markdown_unicode_slicing(assets, corrections, source, quote):
    _, _, content, value = case(assets, [source], quote)
    with pytest.raises(ValueError, match="^delivery_quote_missing$"):
        codec().decode(value, content)
    assert corrections == []


@pytest.mark.parametrize("quote", ["Short quote.", "ABCDEFGHIJKLMNOPQRS", "\uff21" * 19, "  A   B  "])
def test_retarget_threshold_counts_normalized_characters(assets, corrections, quote):
    _, _, content, value = case(assets, ["Unrelated.", quote], quote)
    with pytest.raises(ValueError, match="^delivery_quote_missing$"):
        codec().decode(value, content)
    assert corrections == []


def test_other_article_cannot_supply_a_retarget(assets, corrections):
    _, _, foreign, foreign_value = case(assets, [LONG_QUOTE], LONG_QUOTE, article_id="other")
    assert codec().decode(foreign_value, foreign)["article_id"] == "other"
    _, _, content, value = case(assets, ["Unrelated.", "Still unrelated."], LONG_QUOTE)
    with pytest.raises(ValueError, match="^delivery_quote_missing$"):
        codec().decode(value, content)
    assert corrections == []


@pytest.mark.parametrize("quote", [LONG_QUOTE, "Revenue ... this quarter.", "Revenue \u2026 this quarter."])
def test_recovery_never_stitches_paragraphs(assets, corrections, quote):
    _, _, content, value = case(assets, ["Revenue rose", "strongly this quarter."], quote)
    with pytest.raises(ValueError, match="^delivery_quote_missing$"):
        codec().decode(value, content)
    assert corrections == []


def test_whitespace_only_normalized_quote_is_not_an_empty_match(assets, corrections):
    _, _, content, value = case(assets, [LONG_QUOTE], "   \t ")
    with pytest.raises(ValueError, match="^delivery_quote_missing$"):
        codec().decode(value, content)
    assert corrections == []


@pytest.mark.parametrize("reference,code", [
    ("p999", "delivery_reference_invalid"), ("p0", "delivery_schema_invalid"),
    ("p01", "delivery_schema_invalid"), ("p-1", "delivery_schema_invalid"),
])
def test_bad_paragraph_reference_is_not_recovered(assets, corrections, reference, code):
    _, _, content, value = case(assets, [LONG_QUOTE], LONG_QUOTE, reference=reference)
    with pytest.raises(ValueError, match="^" + code + "$"):
        codec().decode(value, content)
    assert corrections == []


@pytest.mark.parametrize("paragraphs,quote", [
    (["Revenue rose. Revenue  rose."], "Revenue rose."),
    ([LONG_QUOTE, LONG_QUOTE], LONG_QUOTE),
    (["**Revenue** [rose](https://example.test)"], "**Revenue** [rose](https://example.test)"),
    (["Revenue...rose."], "Revenue...rose."),
    (["Revenue \ufb03 rose."], "\ufb03"),
])
def test_exact_success_has_no_repair_even_if_normalization_would_be_ambiguous(assets, corrections, paragraphs, quote):
    article, images, content, value = case(assets, paragraphs, quote)
    result = codec().decode(value, content)
    citation = result["claims"][0]["evidence"][0]
    assert citation["quote"] == quote
    assert citation["paragraph_id"] == "p0"
    assert citation["start"] == article.body.index(quote)
    assert citation["end"] == citation["start"] + len(quote)
    assert validate(result, article, images).claims[0].evidence[0].quote == quote
    assert corrections == []


def test_exact_ambiguity_does_not_fall_through_to_unique_other_paragraph(assets, corrections):
    _, _, content, value = case(assets, [LONG_QUOTE + LONG_QUOTE, LONG_QUOTE], LONG_QUOTE)
    with pytest.raises(ValueError, match="^delivery_quote_ambiguous$"):
        codec().decode(value, content)
    assert corrections == []


def test_each_repaired_evidence_reports_its_structural_location(assets, corrections):
    _, _, content, value = case(assets, ["Revenue **rose** strongly this quarter.", "Unrelated."], LONG_QUOTE)
    claim = value["claims"][0]
    claim["evidence"] = [deepcopy(claim["evidence"][0]) for _ in range(2)]
    value["claims"].append(dict(deepcopy(claim), id="c2"))
    value["claims"][1]["evidence"][1]["paragraph_id"] = "p2"
    result = codec().decode(value, content)
    assert len(result["claims"]) == 2
    assert corrections == [
        ("citation_normalized", ("claims", 0, "evidence", 0)),
        ("citation_normalized", ("claims", 0, "evidence", 1)),
        ("citation_normalized", ("claims", 1, "evidence", 0)),
        ("citation_retargeted", ("claims", 1, "evidence", 1)),
    ]


def test_maximum_stage_a_citations_each_report_one_correction(assets, corrections):
    _, _, content, value = case(assets, ["Revenue  rose."], "Revenue rose.")
    claim = value["claims"][0]
    claim["evidence"] = [deepcopy(claim["evidence"][0]) for _ in range(16)]
    value["claims"] = [dict(deepcopy(claim), id=f"c{i}") for i in range(64)]
    result = codec().decode(value, content)
    assert len(result["claims"]) == 64
    assert all(citation["quote"] == "Revenue  rose."
               for item in result["claims"] for citation in item["evidence"])
    assert corrections == [("citation_normalized", ("claims", i, "evidence", j))
                           for i in range(64) for j in range(16)]
