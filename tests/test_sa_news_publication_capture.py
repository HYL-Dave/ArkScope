"""Publication evidence from real-shaped SA cards through the actual JS scraper."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EXTENSION = ROOT / "extensions" / "sa_alpha_picks"
RUNNER = ROOT / "tests" / "js" / "run_sa_extension_fixture.mjs"
OBSERVED = "2026-10-06T21:31:00.225Z"


def scrape(tmp_path, html, *, observed=OBSERVED, timezone="Asia/Taipei", detail=False, page_url=None):
    fixture = tmp_path / "publication.html"
    fixture.write_text(html, encoding="utf-8")
    clock = tmp_path / "clock.js"
    clock.write_text(
        "const RealDate = Date; globalThis.Date = class extends RealDate {"
        "constructor(...args) { super(...(args.length ? args : ["
        + json.dumps(observed)
        + "])); } static now() { return new RealDate("
        + json.dumps(observed)
        + ").getTime(); }};",
        encoding="utf-8",
    )
    scripts = [clock]
    scripts.extend(
        [EXTENSION / "article_identity.js", EXTENSION / "scrape_detail.js"]
        if detail else [EXTENSION / "list_comments.js", EXTENSION / "scrape_market_news.js"]
    )
    env = {**os.environ, "TZ": timezone, "ARKSCOPE_FIXTURE_URL": page_url or (
        "https://seekingalpha.com/news/4650038-provider-news" if detail
        else "https://seekingalpha.com/market-news"
    )}
    result = subprocess.run(
        ["node", str(RUNNER), str(fixture), *map(str, scripts)],
        cwd=ROOT, env=env, text=True, capture_output=True, check=True,
    )
    return json.loads(result.stdout)


def card(label, *, title="Market outlook and company activity", marked=True):
    marker = ' data-test-id="post-list-date"' if marked else ""
    return (
        '<article><h3><a href="/news/4650038-provider-news">' + title
        + '</a></h3>\n<a href="/symbol/NOW">NOW</a>\n'
        + f'<span{marker}>{label}</span>\n<a>12 Comments</a>\n'
        + '<button>Save</button>\n<button>Copy Link</button></article>'
    )


@pytest.mark.parametrize("marked", [False, True])
@pytest.mark.parametrize("title", [
    "Over 75% of stocks now trade above their averages",
    "UBS downgrades ServiceNow as market valuations rise",
])
def test_title_now_and_symbol_now_do_not_override_publication_line(tmp_path, marked, title):
    item = scrape(tmp_path, card("Yesterday, 10:35 AM", title=title, marked=marked))[0]
    assert item["published_text"] == "Yesterday, 10:35 AM"
    assert item["published_at"] == "2026-10-06T14:35:00.000Z"
    assert item["published_precision"] == "timestamp"
    assert item["published_source"] == "card_time"


@pytest.mark.parametrize("label,date", [
    ("Mon, Oct 5", "2026-10-05"),
    ("Sun, Oct 4", "2026-10-04"),
    ("Thu, Oct 1", "2026-10-01"),
    ("Oct 5, 2026", "2026-10-05"),
])
def test_date_only_card_keeps_date_precision_without_midnight(tmp_path, label, date):
    item = scrape(tmp_path, card(label))[0]
    assert item["published_text"] == label
    assert item["published_at"] is None
    assert item["published_date"] == date
    assert item["published_precision"] == "date"
    assert item["published_source"] == "card_date"
    assert item["published_timezone"] == "America/New_York"
    assert item["published_observed_at"] == OBSERVED
    assert item["raw_data"]["publication_observed_at"] == OBSERVED


@pytest.mark.parametrize("label,expected", [
    ("Today, 3:04 AM", "2026-10-06T07:04:00.000Z"),
    ("Yesterday, 12:00 AM", "2026-10-05T04:00:00.000Z"),
    ("Now", "2026-10-06T14:31:00.225Z"),
    ("Now!", "2026-10-06T14:31:00.225Z"),
    ("Oct 5, 2026, 9:43 AM", "2026-10-05T13:43:00.000Z"),
])
@pytest.mark.parametrize("timezone", ["Asia/Taipei", "UTC", "America/New_York"])
def test_scoped_time_labels_use_source_timezone(tmp_path, label, expected, timezone):
    # All three browser calendars agree here; cross-day cases are separate.
    item = scrape(tmp_path, card(label), observed="2026-10-06T14:31:00.225Z", timezone=timezone)[0]
    assert item["published_at"] == expected
    assert item["published_precision"] == "timestamp"
    assert item["published_date"] is None


def test_no_date_line_does_not_use_symbol_now(tmp_path):
    item = scrape(tmp_path, card("", title="Stocks now trade at a higher price"))[0]
    assert item["published_at"] is None
    assert item["published_precision"] == "unknown"
    assert item["published_text"] == ""


def test_yearless_december_in_january_uses_previous_year(tmp_path):
    item = scrape(tmp_path, card("Thu, Dec 31"), observed="2027-01-02T00:30:00Z")[0]
    assert item["published_date"] == "2026-12-31"
    assert item["published_at"] is None


@pytest.mark.parametrize("label", ["Tue, Oct 5", "Mon, Feb 30", "Today, 13:05 AM"])
def test_invalid_date_or_weekday_is_unknown_not_guessed(tmp_path, label):
    item = scrape(tmp_path, card(label))[0]
    assert item["published_at"] is None
    assert item["published_date"] is None
    assert item["published_precision"] == "unknown"


def test_browser_calendar_and_source_clock_zones_are_recorded_separately(tmp_path):
    item = scrape(tmp_path, card("Yesterday, 9:43 AM"), timezone="Asia/Taipei")[0]
    assert item["published_at"] == "2026-10-06T13:43:00.000Z"
    assert item["published_timezone"] == "America/New_York"
    assert item["raw_data"]["publication_timezone"] == "America/New_York"
    assert item["raw_data"]["publication_browser_timezone"] == "Asia/Taipei"


@pytest.mark.parametrize("label,observed,zone", [
    ("Today, 1:30 AM", "2026-11-01T14:00:00Z", "America/New_York"),
    ("Nov 1, 2026, 1:30 AM", "2026-11-01T14:00:00Z", "America/New_York"),
    ("Yesterday, 1:30 AM", "2026-11-01T14:00:00Z", "Australia/Lord_Howe"),
    ("Today, 2:30 AM", "2026-03-08T14:00:00Z", "America/New_York"),
])
def test_offsetless_ambiguous_or_nonexistent_local_clock_is_unknown(tmp_path, label, observed, zone):
    item = scrape(tmp_path, card(label), observed=observed, timezone=zone)[0]
    assert item["published_precision"] == "unknown"
    assert item["published_at"] is None


def test_unambiguous_clock_on_dst_transition_day_is_retained(tmp_path):
    item = scrape(tmp_path, card("Today, 3:30 AM"), observed="2026-11-01T14:00:00Z",
                  timezone="America/New_York")[0]
    assert item["published_at"] == "2026-11-01T08:30:00.000Z"


def test_detail_retains_exact_publication_but_not_comment_time(tmp_path):
    html = (
        '<div class="border-t-share-separator-thin"><time datetime="2026-10-06T00:00:00Z">'
        'A comment</time></div><h1>A news headline</h1>'
        '<header><time datetime="2026-10-04T09:43:00-04:00">Oct 4, 2026</time></header>'
        '<div data-test-id="content-container"><p>' + "Company news and market evidence. " * 20
        + '</p></div>'
    )
    detail = scrape(tmp_path, html, detail=True)
    assert detail["publication"]["published_at"] == "2026-10-04T13:43:00.000Z"
    assert detail["publication"]["published_precision"] == "timestamp"
    assert detail["publication"]["published_source"] == "detail_time"
    assert detail["publish_date"] == "2026-10-04"


def test_detail_date_attribute_is_not_an_exact_time(tmp_path):
    html = ('<h1>A news headline</h1><header><time datetime="2026-10-04">Oct 4</time></header>'
            '<div data-test-id="content-container">' + "Company market evidence. " * 30 + '</div>')
    detail = scrape(tmp_path, html, detail=True)
    assert detail.get("publication") is None


def test_detail_does_not_take_aside_timestamp_as_authoritative(tmp_path):
    html = ('<aside><time datetime="2026-10-06T00:00:00Z">Other news</time></aside>'
            '<h1>Actual news headline</h1><header><time datetime="2026-10-04T09:43:00-04:00">Oct 4</time></header>'
            '<div data-test-id="content-container">' + "Company market evidence. " * 30 + '</div>')
    assert scrape(tmp_path, html, detail=True)["publication"]["published_at"] == "2026-10-04T13:43:00.000Z"


def test_split_date_label_does_not_discard_conflicting_weekday(tmp_path):
    item = scrape(tmp_path, card("Tue, <b>Oct 5</b>", marked=False))[0]
    assert item["published_precision"] == "unknown"
    assert item["published_at"] is None


def test_explicit_date_in_headline_link_is_not_publication(tmp_path):
    item = scrape(tmp_path, card("Yesterday, 10:35 AM", title='Stocks <time>NOW</time> at record highs'))[0]
    assert item["published_text"] == "Yesterday, 10:35 AM"


def test_future_dated_card_remains_unknown(tmp_path):
    assert scrape(tmp_path, card("Oct 8, 2026"))[0]["published_precision"] == "unknown"


def test_detail_body_event_time_is_not_publication(tmp_path):
    html = ('<article><h1>Company news headline</h1><div data-test-id="content-container"><p>'
            + "Company market evidence. " * 30 + '<time datetime="2026-10-10T09:00:00Z">Earnings event</time></p></div></article>')
    assert scrape(tmp_path, html, detail=True)["publication"] is None


SOURCE_CLOCK_CASES = [
    (zone, label, observed, expected)
    for zone in ("Asia/Taipei", "UTC", "America/New_York")
    for label, observed, expected in [
        ("Today, 7:59 AM", "2026-10-12T12:04:31Z", "2026-10-12T11:59:00.000Z"),
        ("Today, 7:59 AM", "2026-01-12T13:04:31Z", "2026-01-12T12:59:00.000Z"),
        ("Today, 11:59 PM", "2026-10-06T04:01:00Z", None),
        ("Yesterday, 11:59 PM", "2026-10-06T04:01:00Z", "2026-10-06T03:59:00.000Z"),
        ("Yesterday, 12:30 AM", "2026-03-09T04:15:00Z", "2026-03-08T05:30:00.000Z"),
        ("Today, 12:01 AM", "2027-01-01T05:00:00Z", None),
        ("Yesterday, 11:59 PM", "2027-01-01T05:00:00Z", "2027-01-01T04:59:00.000Z"),
        ("Oct 12, 2026, 8:01 AM", "2026-10-12T12:00:00Z", None),
        ("Today, 2:30 AM", "2026-03-08T14:00:00Z", None),
        ("Today, 1:30 AM", "2026-11-01T14:00:00Z", None),
        ("Today, 3:30 AM", "2026-03-08T14:00:00Z", "2026-03-08T07:30:00.000Z"),
        ("Today, 3:30 AM", "2026-11-01T14:00:00Z", "2026-11-01T08:30:00.000Z"),
    ]
] + [
    ("Asia/Taipei", "Today, 11:59 PM", "2026-10-06T03:59:30Z", None),
    ("UTC", "Today, 11:59 PM", "2026-10-06T03:59:30Z", None),
    ("America/New_York", "Today, 11:59 PM", "2026-10-06T03:59:30Z", "2026-10-06T03:59:00.000Z"),
    ("Asia/Taipei", "Yesterday, 11:30 PM", "2026-11-02T04:30:00Z", "2026-11-02T04:30:00.000Z"),
    ("UTC", "Yesterday, 11:30 PM", "2026-11-02T04:30:00Z", "2026-11-02T04:30:00.000Z"),
    ("America/New_York", "Yesterday, 11:30 PM", "2026-11-02T04:30:00Z", "2026-11-01T03:30:00.000Z"),
    ("Asia/Taipei", "Today, 7:59 AM", "2026-10-12T15:59:59Z", "2026-10-12T11:59:00.000Z"),
    ("Asia/Taipei", "Yesterday, 7:59 AM", "2026-10-12T16:00:00Z", "2026-10-12T11:59:00.000Z"),
    ("Asia/Taipei", "Today, 12:22 PM", "2026-10-12T16:54:49Z", None),
    ("Asia/Taipei", "Yesterday, 12:22 PM", "2026-10-12T16:54:49Z", "2026-10-12T16:22:00.000Z"),
    ("Asia/Taipei", "Yesterday, 12:22 PM", "2026-01-12T18:00:00Z", "2026-01-12T17:22:00.000Z"),
    ("Asia/Taipei", "Yesterday, 12:22 PM", "2026-12-31T18:00:00Z", "2026-12-31T17:22:00.000Z"),
    # Western-zone labels are synthetic safety cases, not live SA witnesses.
    ("America/Los_Angeles", "Today, 11:59 PM", "2026-10-13T06:30:00Z", "2026-10-13T03:59:00.000Z"),
    ("America/Los_Angeles", "Today, 5:00 AM", "2026-10-13T08:00:00Z", None),
    ("Pacific/Honolulu", "Today, 11:59 PM", "2026-10-13T08:00:00Z", "2026-10-13T03:59:00.000Z"),
    ("Pacific/Honolulu", "Today, 7:00 AM", "2026-10-13T10:00:00Z", None),
]


@pytest.mark.parametrize("timezone,label,observed,expected", SOURCE_CLOCK_CASES)
def test_relative_calendar_source_clock_dst_and_future_guards(tmp_path, timezone, label, observed, expected):
    item = scrape(tmp_path, card(label), observed=observed, timezone=timezone)[0]
    assert item["published_at"] == expected
    assert item["published_precision"] == ("timestamp" if expected else "unknown")
    assert item["published_date"] is None
    assert item["published_timezone"] == "America/New_York"


@pytest.mark.parametrize("timezone", ["Asia/Taipei", "UTC", "America/New_York"])
@pytest.mark.parametrize("label,observed,expected", [
    ("Sun, Oct 4", "2026-10-04T23:00:00Z", "2026-10-04"),
    ("Thu, Dec 31", "2027-01-01T01:00:00Z", "2026-12-31"),
    ("Thu, Dec 31", "2027-01-01T06:00:00Z", "2026-12-31"),
    ("Jan 1, 2027", "2027-01-01T01:00:00Z", None),
    ("Fri, Jan 1", "2027-01-01T01:00:00Z", None),
])
def test_date_only_uses_source_calendar_not_browser_day(tmp_path, timezone, label, observed, expected):
    item = scrape(tmp_path, card(label), observed=observed, timezone=timezone)[0]
    assert item["published_date"] == expected
    assert item["published_at"] is None
    assert item["published_precision"] == ("date" if expected else "unknown")
