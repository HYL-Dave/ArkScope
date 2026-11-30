"""Near-verbatim recovery is source-bound, bounded and meaning-conservative."""

from copy import deepcopy
import json

import pytest

from src.sa import article_review_delivery_quote as quotes
from src.sa import article_review_diagnostics as diagnostics
from tests.test_sa_article_review_delivery_quote import case, LOCATION, LONG_QUOTE
from tests.test_sa_article_review_dossier_delivery import codec
from tests.test_sa_article_review_dossiers import assets, validate


SOURCE = "Reve\u00adnue rose strongly this quarter."


@pytest.mark.parametrize("source,quote", [
    (SOURCE, LONG_QUOTE),
    (LONG_QUOTE, SOURCE),
    ("Reve\u00adnue **rose** strongly this quarter.", LONG_QUOTE),
    ("Financial reve\u00adnue [rose](https://example.test/q) strongly.",
     "Financial revenue rose strongly."),
    ("\ufb01nancial reve\u00adnue rose strongly.", "financial revenue rose strongly."),
    ("ab\u00adcd\u00adef\u00adgh\u00adijklmnopqr", "abcdefghijklmnopqr"),
    ("abcdefghijklmnopqr", "ab\u00adcd\u00adef\u00adgh\u00adijklmnopqr"),
    ("ab\u00adcd\u00adefghijklmnopqr", "abcdefghijklmn\u00adop\u00adqr"),
])
def test_approximate_keeps_original_quote_offsets_and_real_correction(assets, source, quote):
    article, images, content, value = case(assets, ["Preface \U0001f680.", source], quote, reference="p2")
    before = deepcopy((content, value))
    with diagnostics.diagnostic_scope() as capture:
        result = codec().decode(value, content)
        assert capture.summary().model_dump(mode="json")["corrections"] == [
            dict(kind="citation_approximate", loc="claims.0.evidence.0")]
        public = capture.summary().model_dump_json()
        assert source not in public and quote not in public
    citation = result["claims"][0]["evidence"][0]
    assert citation == dict(kind="paragraph", paragraph_id="p1", quote=source,
                           start=12, end=12 + len(source),
                           source_version_sha256=result["source_version_sha256"])
    assert article.body[citation["start"]:citation["end"]] == source
    assert validate(result, article, images).claims[0].evidence[0].quote == source
    assert (content, value) == before


def test_approximate_can_retarget_only_to_unique_original_article_span(assets):
    article, images, content, value = case(assets, ["Unrelated.", SOURCE], LONG_QUOTE)
    with diagnostics.diagnostic_scope() as capture:
        result = codec().decode(value, content)
        assert [c.kind for c in capture.summary().corrections] == ["citation_approximate"]
    citation = result["claims"][0]["evidence"][0]
    assert citation["paragraph_id"] == "p1"
    assert (citation["quote"], citation["start"], citation["end"]) == (SOURCE, 12, 48)
    assert validate(result, article, images).claims[0].evidence[0].quote == SOURCE


@pytest.mark.parametrize("source,quote", [
    ("ab\u00adcd\u00adef\u00adgh\u00adij\u00adklmnopqr", "abcdefghijklmnopqr"),
    ("ab\u00adcd\u00adef\u00adghijklmnopqr", "abcdefghijkl\u00admn\u00adop\u00adqr"),
    ("Revenue rose 12 percent this quarter.", "Revenue rose 13 percent this quarter."),
    ("Revenue rose 1.2 percent this quarter.", "Revenue rose 12 percent this quarter."),
    ("Revenue rose -12 percent this quarter.", "Revenue rose 12 percent this quarter."),
    ("Revenue rose 12 percent this quarter.", "Revenue rose 1\u00ad2 percent this quarter."),
    ("Revenue rose twelve percent this quarter.", "Revenue rose eleven percent this quarter."),
    ("Revenue did not rise strongly this quarter.", "Revenue did rise strongly this quarter."),
    ("Revenue did rise strongly this quarter.", "Revenue did not rise strongly this quarter."),
    ("Revenue hasn't risen strongly this quarter.", "Revenue has risen strongly this quarter."),
    ("Revenue rose without subsidy this quarter.", "Revenue rose with subsidy this quarter."),
    (LONG_QUOTE, "Revenue rose strongly that quarter."),
    (LONG_QUOTE, "Revenue increased strongly this quarter."),
    (LONG_QUOTE, "Revenue rose strongly this quarter?"),
    (LONG_QUOTE, "Revenue ... strongly this quarter."),
    (LONG_QUOTE, "Revenue \u2026 strongly this quarter."),
    ("Reve\u00adnue ... rose strongly this quarter.", "Revenue ... rose strongly this quarter."),
    ("Revenue rose, strongly this quarter.", LONG_QUOTE),
    ("Revenue re-signed this quarter.", "Revenue resigned this quarter."),
    (SOURCE, "Reve\u200bnue rose strongly this quarter."),
    (SOURCE, "Revenue roes strongly this quarter."),
    ("Revenue\u00ad rose strongly this quarter.", LONG_QUOTE),
    ("\u00adRevenue rose strongly this quarter.", "Reve\u00adnue rose strongly this quarter."),
    ("Revenue rose strongly this quarter.\u00ad", SOURCE),
    ("Reve\u00ad\u00adnue rose strongly this quarter.", LONG_QUOTE),
])
def test_unsafe_or_below_threshold_near_matches_fail_closed(assets, source, quote):
    _, _, content, value = case(assets, [source], quote)
    with diagnostics.diagnostic_scope() as capture:
        with pytest.raises(ValueError, match="^delivery_quote_missing$") as caught:
            codec().decode(value, content)
        assert caught.value.diagnostic_location == (*LOCATION, "quote")
        assert capture.summary().corrections == ()


@pytest.mark.parametrize("source,quote", [
    ("Revenue never rose strongly this quarter.", "Revenue ever rose strongly this quarter."),
    ("\u6536\u00ad\u5165 rose strongly this quarter.", "\u6536\u5165 rose strongly this quarter."),
])
def test_unsafe_candidate_windows_still_count_as_ambiguity(assets, source, quote):
    _, _, content, value = case(assets, [source], quote)
    with diagnostics.diagnostic_scope() as capture:
        with pytest.raises(ValueError, match="^delivery_quote_ambiguous$"):
            codec().decode(value, content)
        assert capture.summary().corrections == ()


@pytest.mark.parametrize("paragraphs", [
    [SOURCE, SOURCE],
    [SOURCE + " " + SOURCE],
    [SOURCE, "Revenue rose strongly that quarter."],
    ["Revenue rose strongly that quarter.", SOURCE],
    [SOURCE, "Revenue rose strongly this quarter?"],
    ["Unrelated.", SOURCE, "Revenue rose strongly that quarter."],
    [SOURCE, "Z" * 1000, SOURCE],
])
def test_every_threshold_candidate_counts_before_semantic_guard(assets, paragraphs):
    _, _, content, value = case(assets, paragraphs, LONG_QUOTE)
    with diagnostics.diagnostic_scope() as capture:
        with pytest.raises(ValueError, match="^delivery_quote_ambiguous$"):
            codec().decode(value, content)
        assert capture.summary().corrections == ()


def test_full_body_uniqueness_includes_text_outside_paragraph_index(assets):
    _, _, content, value = case(assets, [SOURCE, "Revenue rose strongly that quarter."], LONG_QUOTE)
    payload = json.loads(content[0]["text"])
    payload["article"]["paragraphs"].pop()
    content[0]["text"] = json.dumps(payload)
    value["coverage"]["paragraph_ids"] = ["p1"]
    with pytest.raises(ValueError, match="^delivery_quote_ambiguous$"):
        codec().decode(value, content)


def test_unindexed_unique_match_cannot_supply_canonical_evidence(assets):
    _, _, content, value = case(assets, ["Unrelated.", SOURCE], LONG_QUOTE)
    payload = json.loads(content[0]["text"])
    payload["article"]["paragraphs"].pop()
    content[0]["text"] = json.dumps(payload)
    value["coverage"]["paragraph_ids"] = ["p1"]
    with pytest.raises(ValueError, match="^delivery_quote_missing$"):
        codec().decode(value, content)


@pytest.mark.parametrize("paragraphs,quote", [
    (["Reve\u00adnue rose", "strongly this quarter."], LONG_QUOTE),
    (["Unrelated.", "Reve\u00adnue rose today."], "Revenue rose today."),
    (["Unrelated.", "Still unrelated."], LONG_QUOTE),
])
def test_no_cross_paragraph_stitching_short_retarget_or_foreign_evidence(assets, paragraphs, quote):
    _, _, foreign, foreign_value = case(assets, [SOURCE], LONG_QUOTE, article_id="foreign")
    assert codec().decode(foreign_value, foreign)["article_id"] == "foreign"
    _, _, content, value = case(assets, paragraphs, quote)
    with pytest.raises(ValueError, match="^delivery_quote_missing$"):
        codec().decode(value, content)


def test_short_approximate_quote_stays_local_but_twenty_characters_requires_full_source(assets):
    short = "Reve\u00adnue rose today."
    _, _, content, value = case(assets, [short, short], "Revenue rose today.")
    assert codec().decode(value, content)["claims"][0]["evidence"][0]["paragraph_id"] == "p0"
    long = "Reve\u00adnue rises today."
    _, _, content, value = case(assets, [long, long], "Revenue rises today.")
    with pytest.raises(ValueError, match="^delivery_quote_ambiguous$"):
        codec().decode(value, content)


def test_overlapping_paragraphs_make_full_source_mapping_unprovable(assets):
    _, _, content, value = case(assets, [SOURCE], LONG_QUOTE)
    payload = json.loads(content[0]["text"])
    paragraph = payload["article"]["paragraphs"][0]
    payload["article"]["paragraphs"].append(dict(paragraph, id="overlap"))
    content[0]["text"] = json.dumps(payload)
    with pytest.raises(ValueError, match="^delivery_quote_missing$"):
        codec().decode(value, content)


def test_approximate_diagnostics_stay_structural_and_task_local(assets):
    _, _, content, value = case(assets, [SOURCE], LONG_QUOTE)
    with diagnostics.diagnostic_scope() as capture:
        index = codec().Index(content)
        index.citation(value["claims"][0]["evidence"][0], ("claims", "private-canary", "evidence", 0))
        assert capture.summary().model_dump(mode="json")["corrections"] == [
            dict(kind="citation_approximate", loc="claims.[key].evidence.0")]
        assert "private-canary" not in capture.summary().model_dump_json()
    with diagnostics.diagnostic_scope() as fresh:
        assert fresh.summary().corrections == ()


def matcher():
    assert hasattr(quotes, "ApproximateQuoteMatcher"), "bounded approximate search is missing"
    return quotes.ApproximateQuoteMatcher()


def test_approximate_size_limits_cannot_be_used_as_prefix_only_search():
    assert matcher().find_spans(SOURCE + " " + "x" * 32768, LONG_QUOTE) == [None]
    assert matcher().find_spans("a" * 257 + "\u00ad" + "a" * 256, "a" * 513) == [None]
    # NFKC expands the source after the raw length check.
    assert matcher().find_spans(SOURCE + " " + "\ufb03" * 11000, LONG_QUOTE) == [None]


def test_work_exhaustion_discards_a_provisional_unique_match():
    quote = "a" * 512
    source = "a" * 256 + "\u00ad" + "a" * 256
    assert matcher().find_spans(source + (" " + "z" * 512) * 20, quote) == [None]


def test_work_budget_is_shared_across_citations_not_reset_per_search():
    quote = "a" * 512
    source = "a" * 256 + "\u00ad" + "a" * 256
    text = source + (" " + "z" * 512) * 9
    search = matcher()
    assert search.find_spans(text, quote) == [(0, 513)]
    assert search.find_spans(text, quote) == [None]


def test_candidate_count_bound_discards_a_provisional_unique_match():
    # 19 characters keeps individual comparisons cheap; count is the bound here.
    source = "Reve\u00adnue rose today."
    text = source + " separatorword" + " z" * 3000
    assert matcher().find_spans(text, "Revenue rose today.") == [None]


def test_decode_shares_approximate_work_budget_across_evidence(assets):
    source = "a" * 256 + "\u00ad" + "a" * 256
    _, _, content, value = case(assets, [source], "a" * 512)
    evidence = value["claims"][0]["evidence"]
    value["claims"][0]["evidence"] = evidence * 16
    with pytest.raises(ValueError, match="^delivery_quote_missing$"):
        codec().decode(value, content)


def test_excessive_paragraph_partitions_fail_closed(assets):
    _, _, content, value = case(assets, [SOURCE] + ["Unrelated."] * 256, LONG_QUOTE)
    with pytest.raises(ValueError, match="^delivery_quote_missing$"):
        codec().decode(value, content)


def test_search_breaks_are_bounded_and_cannot_stitch_text():
    assert matcher().find_spans(SOURCE, LONG_QUOTE, breaks=(13,)) == []
    assert matcher().find_spans(SOURCE, LONG_QUOTE, breaks=(-1,)) == [None]
    assert matcher().find_spans(SOURCE, LONG_QUOTE, breaks=(0,) * 513) == [None]


@pytest.mark.parametrize("paragraphs,quote,reference,kind", [
    ([LONG_QUOTE, SOURCE], LONG_QUOTE, "p1", None),
    (["Revenue **rose** strongly this quarter.", SOURCE], LONG_QUOTE, "p1", "citation_normalized"),
    (["Unrelated.", LONG_QUOTE, SOURCE], LONG_QUOTE, "p1", "citation_retargeted"),
])
def test_exact_and_mechanical_paths_do_not_run_approximate_search(assets, monkeypatch, paragraphs, quote, reference, kind):
    def forbidden(*args, **kwargs):
        raise AssertionError("legacy success must not enter approximate search")

    assert hasattr(quotes, "ApproximateQuoteMatcher")
    monkeypatch.setattr(quotes.ApproximateQuoteMatcher, "find_spans", forbidden)
    article, images, content, value = case(assets, paragraphs, quote, reference=reference)
    with diagnostics.diagnostic_scope() as capture:
        result = codec().decode(value, content)
        assert [c.kind for c in capture.summary().corrections] == ([] if kind is None else [kind])
    assert validate(result, article, images).claims[0].evidence[0].quote == result["claims"][0]["evidence"][0]["quote"]
