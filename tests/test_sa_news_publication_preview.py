"""Historical correction proposals cannot invent an observation or write data."""

import json
import sqlite3

from src.sa.news_publication_preview import preview_database, preview_row


def row(label, **changes):
    return {"news_id":"4650038", "title":"Stocks now trade above averages", "published_at":None,
            "published_text":"", "fetched_at":"2026-10-06T21:31:00Z", "updated_at":"2026-10-06T21:32:00Z",
            "body_markdown":"", "raw_data":json.dumps({"card_text":"Stocks now trade above averages\nNOW\n"+label}),
            **changes}


def test_unrecorded_timezone_is_unknown_not_assumed_taipei():
    result = preview_row(row("Mon, Oct 5"))
    assert result["proposed"]["published_at"] is None
    assert result["reason"] == "timezone_unproven"
    assert result["write_authorized"] is False


def test_date_year_and_weekday_use_proven_observation():
    result = preview_row(row("Mon, Oct 5"), confirmed_timezone="Asia/Taipei")
    assert result["proposed"]["published_date"] == "2026-10-05"
    assert result["proposed"]["published_at"] is None
    bad = preview_row(row("Tue, Oct 5"), confirmed_timezone="Asia/Taipei")
    assert bad["proposed"]["published_precision"] == "unknown"


def test_relative_time_requires_proven_capture_or_same_local_day():
    known = preview_row(row("Yesterday, 10:35 AM"), confirmed_timezone="Asia/Taipei")
    assert known["proposed"]["published_at"] == "2026-10-06T02:35:00+00:00"
    stale = preview_row(row("Yesterday, 10:35 AM", updated_at="2026-10-08T01:00:00Z"), confirmed_timezone="Asia/Taipei")
    assert stale["reason"] == "observation_unproven"
    assert stale["proposed"]["published_at"] is None


def test_raw_observation_is_bound_to_card_and_never_refetches_existing_body():
    raw = {"card_text":"Today, 9:43 AM", "publication_timezone":"America/New_York",
           "publication_observed_at":"2026-04-09T16:07:00Z"}
    result = preview_row(row("", raw_data=json.dumps(raw), body_markdown="Saved body",
                             published_at="2026-04-09T15:48:07Z", published_text="now"))
    assert result["proposed"]["published_at"] == "2026-04-09T13:43:00+00:00"
    assert result["needs_body"] is False
    assert "Saved body" not in json.dumps(result)
    assert "Stocks now" not in json.dumps(result)


def test_yearless_cross_year_and_ambiguous_lines():
    result = preview_row(row("Thu, Dec 31", fetched_at="2027-01-02T00:00:00Z", updated_at="2027-01-02T01:00:00Z"), confirmed_timezone="UTC")
    assert result["proposed"]["published_date"] == "2026-12-31"
    result = preview_row(row("Mon, Oct 5\nSun, Oct 4"), confirmed_timezone="UTC")
    assert result["reason"] == "date_line_ambiguous"


def test_database_preview_does_not_migrate_or_change_any_bytes(tmp_path):
    path = tmp_path / "historical.db"
    value = row("Mon, Oct 5")
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE sa_market_news(" + ','.join(key+' TEXT' for key in value) + ")")
        conn.execute("INSERT INTO sa_market_news VALUES(" + ','.join('?' for _ in value) + ")", list(value.values()))
        conn.execute("PRAGMA user_version=9")
    before = path.read_bytes()
    result = preview_database(path)
    assert len(result["candidates"]) == 1
    assert path.read_bytes() == before
    assert result["write_authorized"] is False
