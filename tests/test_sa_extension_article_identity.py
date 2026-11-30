from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
EXTENSION = ROOT / "extensions" / "sa_alpha_picks"
FIXTURES = ROOT / "tests" / "fixtures" / "sa_alpha_picks"
RUNNER = ROOT / "tests" / "js" / "run_sa_extension_fixture.mjs"
IDENTITY = EXTENSION / "article_identity.js"
LIST_SCRAPER = EXTENSION / "scrape_articles_list.js"
DETAIL_SCRAPER = EXTENSION / "scrape_detail.js"


def _run_fixture(fixture: Path, *scripts: Path):
    scripts = [part for script in scripts for part in (
        [EXTENSION / "list_comments.js", script] if script == LIST_SCRAPER else [script]
    )]
    completed = subprocess.run(
        ["node", str(RUNNER), str(fixture), *(str(path) for path in scripts)],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(completed.stdout)


def _run_probe(tmp_path: Path, fixture: Path, expression: str):
    probe = tmp_path / "probe.js"
    probe.write_text(expression, encoding="utf-8")
    return _run_fixture(fixture, IDENTITY, probe)


@pytest.mark.parametrize("title,kind", [
    ("Market Recap: This Week In Alpha Picks", "recap"),
    ("Portfolio Review: Looking At The New Quarter", "recap"),
    ("A Review Of The Market And Its Changing Risks", "commentary"),
    ("Webinar Transcript: Market Recap And Portfolio Review", "webinar"),
])
def test_unlinked_portfolio_article_types_from_real_card_shape(tmp_path, title, kind):
    fixture = tmp_path / "portfolio-card.html"
    fixture.write_text(
        f"<article><h3><a href='/alpha-picks/articles/9500144-review'>{title}</a></h3>"
        "<span>Oct 2, 2054, 12:00 PM</span><a data-test-id='post-list-comments' "
        "href='/alpha-picks/articles/9500144-review#scroll_comments'>64 Comments</a></article>",
        encoding="utf-8",
    )
    row, = _run_fixture(fixture, IDENTITY, LIST_SCRAPER)
    assert row["article_type"] == kind
    assert row["list_ticker"] is None
    assert row["comments_count"] == 64


def test_qxae_real_list_fixture_extracts_ticker_after_optional_time_and_separator():
    payload = _run_fixture(
        FIXTURES / "qxae_articles_list_card.html",
        IDENTITY,
        LIST_SCRAPER,
    )
    assert len(payload) == 1
    assert payload[0]["article_id"] == "9500133"
    assert payload[0]["url"].startswith(
        "https://seekingalpha.com/alpha-picks/articles/9500133"
    )
    assert payload[0]["title"] == (
        "Stock Buy: Synthetic Services Expansion"
    )
    assert payload[0]["ticker"] == payload[0]["list_ticker"] == "QXAE"
    assert payload[0]["date"] == "Jul 15, 2054"
    assert payload[0]["comments_count"] == 265
    assert payload[0]["comments_count_observed_at"].endswith("Z")
    assert payload[0]["article_type"] == "analysis"
    assert payload[0]["list_ticker_observed_at"].endswith("Z")


def test_qxae_list_fixture_keeps_date_comments_and_article_id_intact():
    payload = _run_fixture(
        FIXTURES / "qxae_articles_list_card.html", IDENTITY, LIST_SCRAPER
    )[0]
    assert payload["article_id"] == "9500133"
    assert payload["date"] == "Jul 15, 2054"
    assert payload["comments_count"] == 265
    assert payload["comments_count_observed_at"].endswith("Z")
    assert payload["list_ticker"] == "QXAE"


def test_comment_count_observation_distinguishes_zero_from_unknown(tmp_path):
    fixture = tmp_path / "comment-counts.html"
    fixture.write_text(
        """<article><h3><a href='/alpha-picks/articles/10-zero'>
        A sufficiently long zero comments article title</a></h3>
        <span>Jul 19, 2054, 12:00 PM</span><a data-test-id='post-list-comments'
        href='/alpha-picks/articles/10-zero#scroll_comments'>0 Comments</a></article>
        <article><h3><a href='/alpha-picks/articles/11-unknown'>
        A sufficiently long unknown comments article title</a></h3>
        <span>Jul 18, 2054, 12:00 PM</span></article>""",
        encoding="utf-8",
    )
    payload = _run_fixture(fixture, IDENTITY, LIST_SCRAPER)
    by_id = {item["article_id"]: item for item in payload}
    explicit_zero = by_id["10"]
    unknown = by_id["11"]

    assert explicit_zero["comments_count"] == 0
    assert explicit_zero["comments_count_observed_at"].endswith("Z")
    assert "comments_count" not in unknown
    assert unknown["comments_count_observed_at"] is None


def test_list_ticker_bearing_node_wins_over_normalized_text_fallback(tmp_path):
    fixture = tmp_path / "explicit-wins.html"
    fixture.write_text(
        """<article><h3><a href='/alpha-picks/articles/1-test'>A sufficiently long article title</a></h3>
        <span>Jul 15, 2054, 12:00 PM</span><a data-test-id='post-list-ticker'
        href='/symbol/QXAE'>QXAE</a><span>WRONG</span><a>3 Comments</a></article>""",
        encoding="utf-8",
    )
    payload = _run_fixture(fixture, IDENTITY, LIST_SCRAPER)
    assert payload[0]["list_ticker"] == "QXAE"


def test_list_parser_does_not_scan_unrelated_uppercase_page_text(tmp_path):
    fixture = tmp_path / "scoped.html"
    fixture.write_text(
        """<div data-test-id='post-list-ticker'>WRONG</div>
        <article><h3><a href='/alpha-picks/articles/2-test'>Another sufficiently long article title</a></h3>
        <span>Jul 15, 2054, 12:00 PM</span><a>3 Comments</a></article>""",
        encoding="utf-8",
    )
    payload = _run_fixture(fixture, IDENTITY, LIST_SCRAPER)
    assert payload[0]["list_ticker"] is None


def test_qxae_real_detail_fixture_extracts_security_header_ticker(tmp_path):
    payload = _run_probe(
        tmp_path,
        FIXTURES / "qxae_article_detail_header.html",
        "ArkScopeArticleIdentity.extractDetailTicker(document, document.querySelector('h1'))",
    )
    assert payload == "QXAE"


def test_detail_ticker_is_independent_of_generic_title_and_absent_body_mention(tmp_path):
    fixture = FIXTURES / "qxae_article_detail_header.html"
    payload = _run_probe(
        tmp_path,
        fixture,
        "({ticker: ArkScopeArticleIdentity.extractDetailTicker(document, document.querySelector('h1')), "
        "title: document.querySelector('h1').textContent, body: document.body.textContent})",
    )
    assert "QXAE" not in payload["title"]
    assert "Business Overview" not in payload["body"]
    assert payload["ticker"] == "QXAE"


def test_unreviewed_relative_date_shape_returns_null_instead_of_guessing(tmp_path):
    fixture = tmp_path / "relative.html"
    fixture.write_text(
        """<article><h3><a href='/alpha-picks/articles/3-test'>A third sufficiently long article title</a></h3>
        <span>Today, 12:00 PM</span><span>QXAE</span><a>3 Comments</a></article>""",
        encoding="utf-8",
    )
    payload = _run_probe(
        tmp_path,
        fixture,
        "ArkScopeArticleIdentity.extractListTicker(document.querySelector('article'), 'Today')",
    )
    assert payload is None


def test_list_and_detail_scrapers_emit_distinct_observation_fields(tmp_path):
    list_payload = _run_fixture(
        FIXTURES / "qxae_articles_list_card.html", IDENTITY, LIST_SCRAPER
    )[0]
    detail_html = (FIXTURES / "qxae_article_detail_header.html").read_text(
        encoding="utf-8"
    ).replace(
        "</body>",
        "<main><p>" + ("Provider-captured article content. " * 20) + "</p></main></body>",
    )
    detail_fixture = tmp_path / "detail-with-body.html"
    detail_fixture.write_text(detail_html, encoding="utf-8")
    detail_payload = _run_fixture(detail_fixture, IDENTITY, DETAIL_SCRAPER)

    assert list_payload["list_ticker"] == "QXAE"
    assert "detail_ticker" not in list_payload
    assert detail_payload["detail_ticker"] == "QXAE"
    assert detail_payload["detail_ticker_observed_at"].endswith("Z")
    assert "list_ticker" not in detail_payload


def test_detail_scraper_prefers_provider_main_content_over_disclosure_article(tmp_path):
    fixture = tmp_path / "detail-main-content.html"
    fixture.write_text(
        """<!doctype html><html><body>
        <h1>Stock Buy: A Provider Title Without A Ticker</h1>
        <article><p>Analyst's Disclosure: no positions. """
        + ("Disclosure boilerplate. " * 30)
        + """</p></article>
        <div data-test-id="content-container">
          <h2>Business Overview</h2>
          <p>Provider-captured investment analysis. """
        + ("Fundamental operating evidence. " * 30)
        + """</p>
        </div>
        <div data-test-id="content-container">
          <p>Seeking Alpha's Disclosure: informational purposes only.</p>
        </div>
        </body></html>""",
        encoding="utf-8",
    )

    payload = _run_fixture(fixture, IDENTITY, DETAIL_SCRAPER)

    assert "Business Overview" in payload["body_markdown"]
    assert "Fundamental operating evidence" in payload["body_markdown"]
    assert "Analyst's Disclosure" not in payload["body_markdown"]
