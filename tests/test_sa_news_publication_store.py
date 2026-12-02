"""Date precision and stronger publication evidence survive the native boundary."""

from datetime import datetime
import sqlite3

import pytest

from src import sa_capture_store as store
from src.sa_native_host import _handle_save_market_news, _handle_save_market_news_detail
from src.tools.backends.sa_capture_backend import SACaptureBackend
from src.tools.data_access import DataAccessLayer
from tests.test_sa_news_publication_capture import card, scrape
from tests.test_sa_news_detail_time import article, news_page

FIELDS = (
    "published_date", "published_precision", "published_source", "published_timezone",
    "published_observed_at", "published_window_start", "published_window_end",
)


@pytest.fixture
def backend(tmp_path):
    return SACaptureBackend(sa_db=str(tmp_path / "sa.db"), market_db=str(tmp_path / "market.db"))


def news(news_id="4650038", **values):
    return {"news_id": news_id, "url": f"https://seekingalpha.com/news/{news_id}-headline",
            "title": "Company news", "tickers": ["NOW"], **values}


def date_evidence():
    return {"published_at": None, "published_date": "2026-10-05", "published_precision": "date",
            "published_source": "card_date", "published_timezone": "Asia/Taipei",
            "published_observed_at": "2026-10-06T21:31:00.225Z"}


def detail_evidence():
    return {"published_at": "2026-10-05T09:43:00-04:00", "published_date": None,
            "published_precision": "timestamp", "published_source": "detail_time",
            "published_timezone": "Asia/Taipei", "published_observed_at": "2026-10-07T00:00:00Z"}


def test_real_js_card_to_native_preserves_date_evidence(tmp_path, backend):
    payload = scrape(tmp_path, card("Mon, Oct 5"))
    dal = DataAccessLayer(backend=backend)
    saved = _handle_save_market_news(dal, {"items": payload, "detail_current_limit": 0})
    assert saved["saved"] == 1
    row = backend.query_sa_market_news()[0]
    assert row["published_at"] is None
    assert row["published_date"] == "2026-10-05"
    assert row["published_precision"] == "date"
    assert row["published_source"] == "card_date"
    assert row["published_timezone"] == "America/New_York"
    with store.connect(backend._sa_db, read_only=True) as conn:
        raw = conn.execute("SELECT * FROM sa_market_news").fetchone()
        assert raw["published_window_start"] == "2026-10-05T04:00:00+00:00"
        assert raw["published_window_end"] == "2026-10-06T04:00:00+00:00"


def test_date_overlap_includes_partial_day_not_midnight_and_respects_end(backend):
    assert backend.upsert_sa_market_news([news(**date_evidence())]) == 1
    assert [r["news_id"] for r in backend.query_sa_market_news_missing_detail_interval(
        "2026-10-05T05:00:00Z", "2026-10-05T06:00:00Z"
    )] == ["4650038"]
    assert backend.query_sa_market_news_missing_detail_interval(
        "2026-10-05T16:00:00Z", "2026-10-06T00:00:00Z"
    ) == []
    assert backend.query_sa_market_news_missing_detail_interval(
        "2026-10-04T00:00:00Z", "2026-10-04T15:59:59Z"
    ) == []


def test_incident_metadata_receipt_distinguishes_insert_from_upsert_and_preserves_day_bounds(backend):
    dal = DataAccessLayer(backend=backend)
    payload = {"items": [news("900001", **date_evidence())], "detail_current_limit": 0,
               "return_inserted_ids": True}
    first = _handle_save_market_news(dal, payload)
    assert first["inserted_news_ids"] == ["900001"]
    assert _handle_save_market_news(dal, payload)["inserted_news_ids"] == []
    row, = backend.query_sa_market_news_recovery_rows(["900001"])
    assert row["published_at"] is None
    assert row["published_window_start"] < row["published_window_end"]
    assert "inserted_news_ids" not in _handle_save_market_news(dal, {**payload, "return_inserted_ids": False})


def test_detail_corrects_timestamp_and_cannot_be_downgraded_by_list(backend):
    backend.upsert_sa_market_news([news(published_at="2026-10-06T21:31:00Z", published_text="NOW")])
    dal = DataAccessLayer(backend=backend)
    result = _handle_save_market_news_detail(dal, {
        "news_id": "4650038", "body_markdown": "The saved article body.", "publication": detail_evidence(),
    })
    assert result["ok"] is True
    row = backend.query_sa_market_news()[0]
    assert row["published_at"] == "2026-10-05T13:43:00+00:00"
    assert row["published_source"] == "detail_time"
    backend.upsert_sa_market_news([news(**date_evidence())])
    backend.upsert_sa_market_news([news(published_at="2026-10-08T00:00:00Z")])
    row = backend.query_sa_market_news()[0]
    assert row["published_at"] == "2026-10-05T13:43:00+00:00"
    assert row["published_source"] == "detail_time"
    assert row["body_markdown"] == "The saved article body."


def test_detail_timestamp_survives_newer_card_timestamp(tmp_path, backend):
    assert backend.upsert_sa_market_news([news()]) == 1
    dal = DataAccessLayer(backend=backend)
    result = _handle_save_market_news_detail(dal, {
        "news_id": "4650038", "body_markdown": "The saved article body.",
        "publication": {
            **detail_evidence(),
            "published_at": "2026-10-05T09:43:27-04:00",
            "published_timezone": "America/New_York",
            "published_observed_at": "2026-10-05T14:00:00Z",
        },
    })
    assert result["ok"] is True
    stored = backend.query_sa_market_news()[0]
    assert stored["published_source"] == "detail_time"

    # The later card observation rounds the article's exact instant to a minute.
    incoming = scrape(tmp_path, card("Today, 9:43 AM"),
                      observed="2026-10-05T14:05:00Z", timezone="America/New_York")[0]
    assert incoming["published_at"] == "2026-10-05T13:43:00.000Z"
    assert incoming["published_precision"] == "timestamp"
    assert incoming["published_source"] == "card_time"
    assert datetime.fromisoformat(incoming["published_observed_at"].replace("Z", "+00:00")) > datetime.fromisoformat(
        stored["published_observed_at"]
    )
    saved = _handle_save_market_news(dal, {"items": [incoming], "detail_current_limit": 0})
    assert saved["saved"] == 1
    row = backend.query_sa_market_news()[0]
    assert row["published_at"] == "2026-10-05T13:43:27+00:00"
    assert row["published_date"] is None
    assert row["published_precision"] == "timestamp"
    assert row["published_source"] == "detail_time"
    assert row["published_timezone"] == "America/New_York"
    assert row["published_observed_at"] == "2026-10-05T14:00:00+00:00"
    assert row["published_text"] == "Today, 9:43 AM"
    assert row["body_markdown"] == "The saved article body."


def test_card_timestamp_survives_newer_date_only_evidence(tmp_path, backend):
    initial = scrape(tmp_path, card("Today, 9:43 AM"),
                     observed="2026-10-05T14:00:00Z", timezone="America/New_York")
    assert backend.upsert_sa_market_news(initial) == 1
    stored = backend.query_sa_market_news()[0]
    assert stored["published_at"] == "2026-10-05T13:43:00+00:00"
    assert stored["published_source"] == "card_time"

    # An older article's card can show only its date when observed again later.
    incoming = scrape(tmp_path, card("Mon, Oct 5"),
                      observed="2026-10-08T14:00:00Z", timezone="America/New_York")[0]
    assert incoming["published_at"] is None
    assert incoming["published_date"] == "2026-10-05"
    assert incoming["published_precision"] == "date"
    assert incoming["published_source"] == "card_date"
    assert datetime.fromisoformat(incoming["published_observed_at"].replace("Z", "+00:00")) > datetime.fromisoformat(
        stored["published_observed_at"]
    )
    dal = DataAccessLayer(backend=backend)
    saved = _handle_save_market_news(dal, {"items": [incoming], "detail_current_limit": 0})
    assert saved["saved"] == 1
    row = backend.query_sa_market_news()[0]
    assert row["published_at"] == "2026-10-05T13:43:00+00:00"
    assert row["published_date"] is None
    assert row["published_precision"] == "timestamp"
    assert row["published_source"] == "card_time"
    assert row["published_timezone"] == "America/New_York"
    assert row["published_observed_at"] == "2026-10-05T14:00:00+00:00"
    assert row["published_text"] == "Mon, Oct 5"


def test_empty_detail_evidence_is_rejected_without_erasing_saved_timestamp(backend):
    backend.upsert_sa_market_news([news(**date_evidence())])
    backend.save_sa_market_news_detail("4650038", "Original body", publication=detail_evidence())
    assert backend.save_sa_market_news_detail("4650038", "Invalid body", publication={}) is False
    result = backend.query_sa_market_news()[0]
    assert result["published_source"] == "detail_time"
    assert result["body_markdown"] == "Original body"


def test_legacy_writer_cannot_replace_new_date_evidence(backend):
    backend.upsert_sa_market_news([news(**date_evidence())])
    backend.upsert_sa_market_news([news(published_at="2026-10-07T00:00:00Z", published_text="NOW")])
    row = backend.query_sa_market_news()[0]
    assert row["published_at"] is None
    assert row["published_precision"] == "date"


@pytest.mark.parametrize("change", [
    {"published_timezone": "invalid/zone"}, {"published_date": "2026-02-30"},
    {"published_at": "2026-10-05T00:00:00Z"}, {"published_source": "detail_time"},
    {"published_observed_at": "2026-10-07"},
])
def test_malformed_date_evidence_is_not_silently_saved(backend, change):
    evidence = {**date_evidence(), **change}
    assert backend.upsert_sa_market_news([news(**evidence)]) == 0
    assert backend.query_sa_market_news() == []


def test_date_window_uses_dst_day_length(backend):
    evidence = {**date_evidence(), "published_date": "2026-11-01", "published_timezone": "America/New_York",
                "published_observed_at": "2026-11-03T00:00:00Z"}
    assert backend.upsert_sa_market_news([news(**evidence)]) == 1
    with store.connect(backend._sa_db, read_only=True) as conn:
        row = conn.execute("SELECT * FROM sa_market_news").fetchone()
        assert row["published_window_start"] == "2026-11-01T04:00:00+00:00"
        assert row["published_window_end"] == "2026-11-02T05:00:00+00:00"


def test_migration_preserves_old_columns_bodies_and_fts(backend):
    from tests.sa_schema_fixtures import drop_comment_event_columns
    backend.upsert_sa_market_news([news(published_at="2026-10-06T21:31:00Z", published_text="NOW")])
    backend.save_sa_market_news_detail("4650038", "Historical body")
    with sqlite3.connect(backend._sa_db) as conn:
        drop_comment_event_columns(conn)
        columns = {r[1] for r in conn.execute("PRAGMA table_info(sa_market_news)")}
        for field in FIELDS:
            if field in columns:
                conn.execute(f"ALTER TABLE sa_market_news DROP COLUMN {field}")
        conn.execute("DELETE FROM schema_migrations WHERE version>9")
        conn.execute("PRAGMA user_version=9")
        before = conn.execute("SELECT * FROM sa_market_news").fetchall()
        old_columns = [r[1] for r in conn.execute("PRAGMA table_info(sa_market_news)")]
    from tests.sa_schema_fixtures import connect_deployed
    with connect_deployed(backend._sa_db) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 13
        assert [tuple(r) for r in conn.execute("SELECT " + ",".join(old_columns) + " FROM sa_market_news")] == before
        assert conn.execute("SELECT published_source FROM sa_market_news").fetchone()[0] is None
        assert conn.execute("SELECT count(*) FROM sa_market_news_fts WHERE sa_market_news_fts MATCH 'Company'").fetchone()[0] == 1
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    with store.connect(backend._sa_db, read_only=True) as conn:
        assert conn.execute("SELECT count(*) FROM schema_migrations WHERE version=10").fetchone()[0] == 1


@pytest.mark.parametrize("timezone", ["Asia/Taipei", "UTC", "America/New_York"])
def test_real_card_detail_native_read_roundtrip_preserves_source_time(tmp_path, backend, timezone):
    dal = DataAccessLayer(backend=backend)
    observed = "2026-10-05T14:00:00Z"
    items = scrape(tmp_path, card("Today, 9:43 AM"), observed=observed, timezone=timezone)
    assert _handle_save_market_news(dal, {"items": items, "detail_current_limit": 0})["saved"] == 1
    row = backend.query_sa_market_news()[0]
    assert row["published_at"] == "2026-10-05T13:43:00+00:00"
    assert row["published_timezone"] == "America/New_York"
    html = news_page(meta="2026-10-05T09:43:27-04:00",
                     structured=article(datePublished="2026-10-05T13:43:27Z"))
    detail = scrape(tmp_path, html, observed=observed, timezone=timezone, detail=True)
    assert _handle_save_market_news_detail(dal, {"news_id": "4650038", "body_markdown": detail["body_markdown"],
                                                "publication": detail["publication"]})["ok"]
    later = scrape(tmp_path, card("Today, 9:43 AM"), observed="2026-10-05T14:05:00Z", timezone=timezone)
    assert _handle_save_market_news(dal, {"items": later, "detail_current_limit": 0})["saved"] == 1
    row = backend.query_sa_market_news()[0]
    assert row["published_at"] == "2026-10-05T13:43:27+00:00"
    assert row["published_precision"] == "timestamp"
    assert row["published_source"] == "detail_time"
    assert row["published_timezone"] == "America/New_York"
    assert row["body_markdown"] == detail["body_markdown"]


@pytest.mark.parametrize("label,observed,start,end", [
    ("Sun, Mar 8", "2026-03-09T12:00:00Z", "2026-03-08T05:00:00+00:00", "2026-03-09T04:00:00+00:00"),
    ("Sun, Nov 1", "2026-11-02T12:00:00Z", "2026-11-01T04:00:00+00:00", "2026-11-02T05:00:00+00:00"),
])
def test_real_js_date_only_native_window_keeps_source_dst_day(tmp_path, backend, label, observed, start, end):
    items = scrape(tmp_path, card(label), observed=observed)
    assert _handle_save_market_news(DataAccessLayer(backend=backend), {"items": items, "detail_current_limit": 0})["saved"] == 1
    row = backend.query_sa_market_news()[0]
    assert row["published_at"] is None
    assert row["published_precision"] == "date"
    assert row["published_timezone"] == "America/New_York"
    assert backend.query_sa_market_news_missing_detail_interval(start, start)[0]["news_id"] == "4650038"
    assert backend.query_sa_market_news_missing_detail_interval(end, end) == []
    with store.connect(backend._sa_db, read_only=True) as conn:
        raw = conn.execute("SELECT * FROM sa_market_news").fetchone()
        assert raw["published_window_start"] == start
        assert raw["published_window_end"] == end


def test_conflicting_detail_keeps_saved_good_time_and_still_saves_body(tmp_path, backend):
    backend.upsert_sa_market_news([news()])
    backend.save_sa_market_news_detail("4650038", "Prior body", publication=detail_evidence())
    detail = scrape(tmp_path, news_page(meta="2026-10-04T12:10:25-04:00", structured=article(datePublished="2026-10-04T16:11:25Z")), detail=True)
    assert detail["publication"] is None
    assert detail["publication_reason"] == "conflict"
    assert _handle_save_market_news_detail(DataAccessLayer(backend=backend), {
        "news_id": "4650038", "body_markdown": detail["body_markdown"], "publication": detail["publication"],
    })["ok"]
    row = backend.query_sa_market_news()[0]
    assert row["published_at"] == "2026-10-05T13:43:00+00:00"
    assert row["published_source"] == "detail_time"
    assert row["body_markdown"] == detail["body_markdown"]


def test_native_rejects_future_card_instead_of_saving_it(backend):
    value = {**detail_evidence(), "published_source": "card_time", "published_at": "2026-10-07T00:00:01Z"}
    assert backend.upsert_sa_market_news([news(**value)]) == 0
    assert backend.query_sa_market_news() == []


def test_native_rejects_future_detail_without_replacing_body_or_time(backend):
    backend.upsert_sa_market_news([news(**date_evidence())])
    backend.save_sa_market_news_detail("4650038", "Prior body", publication=detail_evidence())
    assert not backend.save_sa_market_news_detail("4650038", "Bad body", publication={
        **detail_evidence(), "published_at": "2026-10-07T00:00:00.001Z",
    })
    row = backend.query_sa_market_news()[0]
    assert row["published_at"] == "2026-10-05T13:43:00+00:00"
    assert row["body_markdown"] == "Prior body"
