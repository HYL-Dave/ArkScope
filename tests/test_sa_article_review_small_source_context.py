"""Source provenance for B must be grounded without changing the retained A."""

import json

import pytest

from src.sa import article_review_decisions as comparison
from src.sa import article_review_dossiers as reading
from tests.test_sa_article_review_decisions import build, packet_for
from tests.test_sa_article_review_dossiers import (
    assets, make_article, prepare, raw_result, request, validate,
)


def candidate(assets, **metadata):
    article = make_article(0, body="Acme provides the stated analysis.\n\nUNCITED TAIL")
    article = article.model_copy(update=metadata)
    images = prepare(article, assets)
    req = request(article, images, assets)
    dossier = validate(raw_result(req, article, images), article, images)
    return article, dossier


@pytest.mark.parametrize("url,product", [
    ("https://seekingalpha.com/alpha-picks/articles/12345-original-analysis", "alpha_picks"),
    ("https://seekingalpha.com/article/12345-original-analysis", None),
    ("https://seekingalpha.com.evil.test/alpha-picks/articles/12345", None),
    ("https://seekingalpha.com@evil.test/alpha-picks/articles/12345", None),
    ("https://evil.test/alpha-picks/articles/12345", None),
    ("http://seekingalpha.com/alpha-picks/articles/12345", None),
])
def test_source_product_uses_retained_official_url_not_title_or_ticker(assets, url, product):
    article, dossier = candidate(assets, url=url, title="Alpha Picks selection", ticker="ACME")
    before = dossier.model_dump_json()
    req = build(packet_for((article,)), (dossier,), assets)
    metadata = json.loads(req["content"][0]["text"])["context"]["article_metadata"][0]
    assert metadata["url"] == url
    assert metadata["source_provenance"] == {
        "product": product,
        "basis": "retained_url_path" if product else "unknown",
        "url_article_id": "12345" if product else None,
    }
    assert dossier.model_dump_json() == before
    assert "UNCITED TAIL" not in req["content"][0]["text"]


def test_unknown_dates_and_badge_observation_times_are_not_invented(assets):
    article, dossier = candidate(assets, publication_value=None, publication_precision="unknown",
                                 ticker="ACME", list_ticker="ACME", detail_ticker=None)
    req = build(packet_for((article,), event=False), (dossier,), assets)
    metadata = json.loads(req["content"][0]["text"])["context"]["article_metadata"][0]
    assert metadata["publication_value"] is None
    assert metadata["publication_precision"] == "unknown"
    assert metadata["ticker_provenance"] == {
        "ticker": {"origin": "stored_ticker", "observed_at": None},
        "list_ticker": {"origin": "provider_list_badge", "observed_at": None},
        "detail_ticker": {"origin": "provider_detail_badge", "observed_at": None},
    }
    assert metadata["detail_ticker"] is None
    assert metadata["ticker"] == metadata["list_ticker"] == "ACME"


def test_current_a_b_rules_are_versioned_together():
    assert comparison.PROMPT_VERSION == "16"
    assert comparison.VALIDATOR_VERSION == "14"
    assert comparison.SCHEMA_VERSION == "5"
    assert (reading.PROMPT_VERSION, reading.SCHEMA_VERSION, reading.VALIDATOR_VERSION) == ("8", "2", "6")
    prompt = comparison.SYSTEM_PROMPT
    assert "An expectation that the publisher has a main article is not a guarantee" in prompt
    assert "A visible contradiction and a missing source that might resolve it may coexist." in prompt
    assert "When analysis supports no portfolio action, use null role/subtype and no role_claims," in prompt
    assert "Selecting an article records a judgment, not authorization to write." in prompt
