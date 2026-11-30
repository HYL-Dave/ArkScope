"""Identity-bound news metadata, including the two live timezone witnesses."""

import json

import pytest

from tests.test_sa_news_publication_capture import scrape

URL = "https://seekingalpha.com/news/4650038-provider-news"
BODY = '<div data-test-id="content-container"><p>' + "Company market evidence. " * 30 + '</p></div>'


def news_page(*, identity=URL, meta=None, structured=None, extra_head="", content=""):
    head = f'<link rel="canonical" href="{identity}">' if identity is not None else ""
    if meta is not None:
        head += f'<meta property="article:published_time" content="{meta}">'
    if structured is not None:
        head += '<script type="application/ld+json">' + json.dumps(structured) + '</script>'
    return '<html><head>' + head + extra_head + '</head><body><h1>Company news headline</h1>' + content + BODY + '</body></html>'


def article(**changes):
    return {"@context": "https://schema.org", "@type": "NewsArticle", "url": URL,
            "datePublished": "2026-10-04T16:10:25.000Z", **changes}


@pytest.mark.parametrize("timezone", ["Asia/Taipei", "UTC", "America/New_York"])
@pytest.mark.parametrize("news_id,meta,instant,observed", [
    ("4652039", "2026-10-12T07:59:10-04:00", "2026-10-12T11:59:10.000Z", "2026-10-12T12:04:31Z"),
    ("4650038", "2026-10-04T12:10:25-04:00", "2026-10-04T16:10:25.000Z", "2026-10-06T21:31:00Z"),
])
def test_live_shaped_meta_and_jsonld_agree_in_every_browser_zone(tmp_path, timezone, news_id, meta, instant, observed):
    url = f"https://seekingalpha.com/news/{news_id}-provider-news"
    html = news_page(identity=url, meta=meta, structured=article(url=url, datePublished=instant,
                    dateModified="2026-10-12T12:00:21.000Z"))
    result = scrape(tmp_path, html, detail=True, observed=observed, timezone=timezone, page_url=url)
    assert result["publication"] == {
        "published_at": instant, "published_date": None, "published_precision": "timestamp",
        "published_source": "detail_time", "published_timezone": "America/New_York",
        "published_observed_at": observed.replace("Z", ".000Z"),
    }
    assert result["publish_date"] == instant[:10]


@pytest.mark.parametrize("kind", ["meta", "jsonld", "graph", "array", "main_entity", "id", "og"])
def test_each_identity_scoped_metadata_surface_can_supply_time(tmp_path, kind):
    value = article()
    options = {"structured": value}
    if kind == "meta":
        options = {"meta": value["datePublished"]}
    elif kind == "graph":
        options["structured"] = {"@graph": [article(url=URL.replace("4650038", "9999999")), value]}
    elif kind == "array":
        options["structured"] = [article(url=URL.replace("4650038", "9999999")), value]
    elif kind == "main_entity":
        del value["url"]
        value["mainEntityOfPage"] = {"@id": URL, "@type": "WebPage"}
    elif kind == "id":
        del value["url"]
        value["@id"] = URL + "#article"
    elif kind == "og":
        options = {"identity": None, "meta": value["datePublished"],
                   "extra_head": f'<meta property="og:url" content="{URL}">'}
    result = scrape(tmp_path, news_page(**options), detail=True)
    assert result["publication"]["published_at"] == "2026-10-04T16:10:25.000Z"


@pytest.mark.parametrize("foreign", [
    "https://seekingalpha.com/news/9999999-unrelated",
    "https://example.com/news/4650038-provider-news",
    "https://seekingalpha.com.evil.example/news/4650038-provider-news",
    "https://seekingalpha.com/article/4650038-provider-news",
    "https://seekingalpha.com/news/46500380-unrelated",
])
def test_other_article_jsonld_cannot_supply_publication(tmp_path, foreign):
    result = scrape(tmp_path, news_page(structured=article(url=foreign)), detail=True)
    assert result["publication"] is None


@pytest.mark.parametrize("identity", [None, "https://seekingalpha.com/news/9999999-other", "https://example.com/news/4650038"])
def test_head_metadata_requires_current_page_identity(tmp_path, identity):
    result = scrape(tmp_path, news_page(identity=identity, meta="2026-10-04T12:10:25-04:00"), detail=True)
    assert result["publication"] is None
    assert result["publication_reason"] == "identity_unverified"


def test_contradictory_canonical_and_og_identity_reject_even_matching_jsonld(tmp_path):
    html = news_page(meta="2026-10-04T12:10:25-04:00", structured=article(),
                     extra_head='<meta property="og:url" content="https://seekingalpha.com/news/9999999-other">')
    result = scrape(tmp_path, html, detail=True)
    assert result["publication"] is None
    assert result["publication_reason"] == "identity_unverified"


@pytest.mark.parametrize("kind", ["meta_jsonld", "two_meta", "two_jsonld", "header_meta"])
def test_contradictory_publication_sources_are_conflict_not_first_match(tmp_path, kind):
    later = "2026-10-04T16:11:25Z"
    options = {"meta": "2026-10-04T12:10:25-04:00"}
    if kind == "meta_jsonld":
        options["structured"] = article(datePublished=later)
    elif kind == "two_meta":
        options["extra_head"] = f'<meta property="article:published_time" content="{later}">'
    elif kind == "two_jsonld":
        options = {"structured": [article(), article(datePublished=later)]}
    else:
        options["content"] = f'<header><time datetime="{later}">October 4</time></header>'
    result = scrape(tmp_path, news_page(**options), detail=True)
    assert result["publication"] is None
    assert result["publication_reason"] == "conflict"


@pytest.mark.parametrize("value,reason", [
    ("2026-10-07T01:00:00Z", "future"),
    ("2026-10-04T12:10:25", "invalid"),
    ("2026-02-30T12:10:25-05:00", "invalid"),
    ("2026-10-04T24:00:00-04:00", "invalid"),
    ("2026-10-04T12:60:00-04:00", "invalid"),
    ("2026-10-04T12:10:60-04:00", "invalid"),
    ("2026-10-04T12:10:25+25:00", "invalid"),
    ("2026-10-04T12:10:25+04:60", "invalid"),
])
@pytest.mark.parametrize("kind", ["meta", "jsonld", "header"])
def test_invalid_or_future_detail_never_manufactures_an_instant(tmp_path, value, reason, kind):
    options = {"meta": value} if kind == "meta" else {"structured": article(datePublished=value)}
    if kind == "header":
        options = {"content": f'<header><time datetime="{value}">October 4</time></header>'}
    result = scrape(tmp_path, news_page(**options), detail=True)
    assert result["publication"] is None
    assert result["publication_reason"] == reason


@pytest.mark.parametrize("offset,expected", [("-04:00", "2026-11-01T05:30:00.000Z"),
                                            ("-05:00", "2026-11-01T06:30:00.000Z")])
def test_explicit_offset_resolves_fall_fold(tmp_path, offset, expected):
    html = news_page(meta="2026-11-01T01:30:00" + offset)
    assert scrape(tmp_path, html, detail=True, observed="2026-11-02T00:00:00Z")["publication"]["published_at"] == expected


def test_date_is_source_day_even_when_exact_metadata_is_utc_next_day(tmp_path):
    result = scrape(tmp_path, news_page(meta="2026-10-05T03:59:00Z"), detail=True)
    assert result["publish_date"] == "2026-10-04"


def test_modified_comments_nested_recommendations_and_body_metadata_are_not_publication(tmp_path):
    nested = {"@type": "WebPage", "hasPart": article()}
    modified = article(datePublished=None, dateModified="2026-10-04T16:10:25Z")
    html = news_page(structured=[nested, modified, {"@type": "Comment", "url": URL, "datePublished": "2026-10-04T16:10:25Z"}],
        extra_head='<meta property="article:modified_time" content="2026-10-04T16:10:25Z">',
        content='<header><time itemprop="dateModified" datetime="2026-10-04T16:10:25Z">Updated</time></header>'
        '<aside><header><time datetime="2026-10-04T16:10:25Z">Recommended</time></header></aside>'
        '<div class="border-t-share-separator-thin"><meta property="article:published_time" content="2026-10-04T16:10:25Z"></div>')
    assert scrape(tmp_path, html, detail=True)["publication"] is None


def test_conflicting_identity_inside_one_jsonld_node_is_not_bound(tmp_path):
    html = news_page(structured=article(mainEntityOfPage={"@id": URL.replace("4650038", "9999999")}))
    assert scrape(tmp_path, html, detail=True)["publication"] is None


def test_multiple_equivalent_offset_witnesses_are_not_a_conflict(tmp_path):
    html = news_page(meta="2026-10-04T12:10:25-04:00", structured=article(),
                    content='<header><time datetime="2026-10-04T16:10:25Z">October 4</time></header>')
    assert scrape(tmp_path, html, detail=True)["publication"]["published_at"] == "2026-10-04T16:10:25.000Z"


@pytest.mark.parametrize("primary", [False, True])
@pytest.mark.parametrize("marker", ["post-date", "article-meta"])
def test_secondary_article_metadata_cannot_supply_or_conflict_with_primary_time(tmp_path, primary, marker):
    other = ('<article><h2><a href="/news/9999999-other">Other news</a></h2>'
             f'<div data-test-id="{marker}"><time datetime="2026-10-04T16:11:25Z">Oct 4</time></div></article>')
    result = scrape(tmp_path, news_page(meta="2026-10-04T16:10:25Z" if primary else None, content=other), detail=True)
    if primary:
        assert result["publication"]["published_at"] == "2026-10-04T16:10:25.000Z"
        assert result["publication_reason"] is None
    else:
        assert result["publication"] is None


@pytest.mark.parametrize("primary", [False, True])
@pytest.mark.parametrize("css_class", ["comments", "related-news", "sidebar", "comment-thread"])
def test_embedded_jsonld_in_excluded_class_cannot_supply_or_conflict(tmp_path, primary, css_class):
    embedded = f'<div class="{css_class}"><script type="application/ld+json">' + json.dumps(
        article(datePublished="2026-10-04T16:11:25Z")) + '</script></div>'
    result = scrape(tmp_path, news_page(meta="2026-10-04T16:10:25Z" if primary else None, content=embedded), detail=True)
    if primary:
        assert result["publication"]["published_at"] == "2026-10-04T16:10:25.000Z"
        assert result["publication_reason"] is None
    else:
        assert result["publication"] is None


@pytest.mark.parametrize("wrapper", ["", "div", "header"])
def test_primary_title_metadata_remains_supported(tmp_path, wrapper):
    title = '<h1>Current news</h1><div data-test-id="article-meta"><span data-test-id="post-date"><time datetime="2026-10-04T16:10:25Z">Oct 4</time></span></div>'
    if wrapper:
        title = f'<{wrapper}>' + title + f'</{wrapper}>'
    html = '<html><head></head><body>' + title + BODY + '</body></html>'
    assert scrape(tmp_path, html, detail=True)["publication"]["published_at"] == "2026-10-04T16:10:25.000Z"


def test_primary_jsonld_in_body_without_excluded_ancestors_is_supported(tmp_path):
    embedded = '<script type="application/ld+json">' + json.dumps(article()) + '</script>'
    assert scrape(tmp_path, news_page(content=embedded), detail=True)["publication"]["published_at"] == "2026-10-04T16:10:25.000Z"


def test_title_adjacent_secondary_article_without_heading_is_not_primary_metadata(tmp_path):
    other = ('<article itemid="https://seekingalpha.com/news/9999999-other">'
             '<div data-test-id="post-date"><time datetime="2026-10-04T16:11:25Z">Oct 4</time></div></article>')
    assert scrape(tmp_path, news_page(content=other), detail=True)["publication"] is None
