"""Every SA publication consumer keeps dates separate from exact timestamps."""

from datetime import datetime, timezone
import json
import sqlite3

import pytest

from src import sa_capture_store as store
from src.lifecycle_investigation.news import LocalNews
from src.service.sa_market_news_density import prepare_market_news_events
from src.tools import sa_tools, sa_digest_tools
from tests.test_sa_news_publication_store import backend, date_evidence, news, FIELDS


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 10, 6, 5, tzinfo=timezone.utc).astimezone(tz)


@pytest.fixture
def captured(backend, monkeypatch):
    monkeypatch.setattr(sa_tools, "datetime", Clock)
    assert backend.upsert_sa_market_news([
        news(**date_evidence(), comments_count=50, summary="A market news summary"),
        news("4650039", published_at="2026-10-06T01:00:00Z", comments_count=50),
    ]) == 2
    return backend


@pytest.mark.parametrize("query", [None, "Company", '"Company"'])
def test_feed_date_overlap_and_facets_without_exact_instant(captured, query):
    feed = sa_tools._sa_feed_local(captured._sa_db, q=query, ticker="NOW", item_type="market_news",
                                   days=1, limit=20, offset=0)
    assert feed["available"] is True
    assert feed["total"] == 2
    assert feed["by_day"] == {"2026-10-06": 1, "2026-10-05": 1}
    assert [r["id"] for r in feed["items"]] == ["4650039", "4650038"]
    item = feed["items"][1]
    assert item["published_at"] is None
    assert item["published_date"] == "2026-10-05"
    assert item["published_precision"] == "date"


def test_digest_does_not_drop_date_only_item_inside_cutoff(captured):
    rows = sa_digest_tools._query_news_local(captured._sa_db, "NOW", Clock(2026, 10, 5, 5, tzinfo=timezone.utc), 20)
    assert len(rows) == 2
    item = next(r for r in rows if r["news_id"] == "4650038")
    result = sa_digest_tools._normalize_news_row(item)
    assert result["published_at"] is None
    assert result["published_date"] == "2026-10-05"
    assert result["published_precision"] == "date"


def test_lifecycle_search_and_read_preserve_date_precision(captured):
    captured.save_sa_market_news_detail("4650038", "The original full text.")
    local = LocalNews(None, captured._sa_db)
    result = local.search(ticker="NOW", since="2026-10-05", until="2026-10-05")
    assert result["status"] == "ok"
    assert len(result["items"]) == 1
    meta = result["items"][0]
    assert meta["published_at"] is None
    assert meta["published_date"] == "2026-10-05"
    assert local.read(meta["candidate_id"])["published_precision"] == "date"


def test_reobserving_same_publication_does_not_invalidate_research_candidate(captured):
    captured.save_sa_market_news_detail("4650038", "The original full text.")
    local = LocalNews(None, captured._sa_db)
    candidate = local.search(ticker="NOW", since="2026-10-05", until="2026-10-05")["items"][0]
    captured.upsert_sa_market_news([news(**{**date_evidence(), "published_observed_at":"2026-10-07T21:31:00Z"}, summary="A market news summary")])
    assert local.read(candidate["candidate_id"])["published_date"] == "2026-10-05"


def test_recovery_readback_never_substitutes_capture_for_publication(captured):
    row = captured.query_sa_market_news_recovery_rows(["4650038"])[0]
    assert row["published_at"] is None
    assert row["body_present"] is False


def test_density_excludes_date_only_and_unknown_not_capture_fallback():
    rows = [
        {**date_evidence(), "fetched_at": "2026-10-07T00:00:00Z"},
        {"published_at": None, "published_precision": "unknown", "fetched_at": "2026-10-07T00:00:00Z"},
        {"published_at": "2026-10-05T12:30:00Z", "published_precision": "timestamp"},
    ]
    events = prepare_market_news_events(rows)
    assert len(events) == 1
    assert events.iloc[0]["event_ts"].isoformat() == "2026-10-05T12:30:00+00:00"


def test_health_separates_exact_publication_from_date_only_coverage(captured):
    from src.service.sa_market_news_health import _query_capture_stats_local
    report = _query_capture_stats_local(captured._sa_db, now=Clock(2026, 10, 12, 12, tzinfo=timezone.utc))
    assert report["items_7d"] == 2
    assert report["items_24h_published"] == 0
    assert report["date_only_items"] == 1
    assert report["unknown_publication_items"] == 0


def test_reading_v9_does_not_migrate_or_hide_legacy_news(captured):
    with sqlite3.connect(captured._sa_db) as conn:
        for field in FIELDS:
            conn.execute(f"ALTER TABLE sa_market_news DROP COLUMN {field}")
        conn.execute("PRAGMA user_version=9")
    rows = captured.query_sa_market_news()
    assert len(rows) == 2
    row = next(r for r in rows if r["news_id"] == "4650039")
    assert row["published_source"] == "legacy"
    with store.connect(captured._sa_db, read_only=True) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 9


def test_lifecycle_pagination_uses_same_day_window_order_as_sql(backend):
    backend.upsert_sa_market_news([
        news("a", title="A", published_at="2026-10-04T19:00:00Z"),
        news("b", title="B", published_at="2026-10-04T18:00:00Z"),
        news("c", title="C", **date_evidence()),
    ])
    local = LocalNews(None, backend._sa_db)
    pages = [local.search(ticker="NOW", offset=i, limit=1)["items"][0] for i in range(3)]
    assert [item["title"] for item in pages] == ["A", "B", "C"]


def test_history_source_preserves_date_precision():
    from src.ticker_identity_history import _source
    value = _source(gaps=[], published_at=None, published_date="2026-10-05", published_precision="date",
                    published_source="card_date", published_timezone="Asia/Taipei")
    assert value["published_date"] == "2026-10-05"
    assert value["published_at"] is None
    assert value["published_precision"] == "date"


@pytest.mark.parametrize("tool_name", ["get_sa_market_news", "get_sa_feed", "get_sa_digest"])
def test_agent_and_mcp_public_json_policy_keeps_publication_evidence(captured, tool_name):
    from src.tools.result_policy import serialize_tool_result
    row = next(item for item in captured.query_sa_market_news() if item["news_id"] == "4650038")
    value = json.loads(serialize_tool_result({"items":[row]}, tool_name=tool_name))
    assert value["items"][0]["published_at"] is None
    assert value["items"][0]["published_date"] == "2026-10-05"
    assert value["items"][0]["published_precision"] == "date"
    assert value["items"][0]["published_source"] == "card_date"
