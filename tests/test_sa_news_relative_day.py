"""Mixed browser-calendar / Eastern-clock regression from real paired evidence."""

from datetime import datetime
import json
from pathlib import Path

import pytest

from src.sa_native_host import _handle_save_market_news, _handle_save_market_news_detail
from src.tools.data_access import DataAccessLayer
from tests.test_sa_news_detail_time import article, news_page
from tests.test_sa_news_publication_capture import card, scrape
from tests.test_sa_news_publication_store import backend

EVIDENCE = json.loads((Path(__file__).parent / "fixtures" / "sa_news_relative_day_20261013.json").read_text())
PAIRS = EVIDENCE["pairs"]


@pytest.mark.parametrize("pair", PAIRS, ids=lambda pair: pair["news_id"])
def test_real_relative_card_matches_detail_instant_at_minute_resolution(tmp_path, pair):
    item = scrape(tmp_path, card(pair["label"]), observed=EVIDENCE["observed_at"],
                  timezone=EVIDENCE["browser_timezone"])[0]
    assert item["published_precision"] == "timestamp"
    assert item["published_source"] == "card_time"
    assert datetime.fromisoformat(item["published_at"].replace("Z", "+00:00")) == datetime.fromisoformat(
        pair["detail_at"]
    ).replace(second=0)
    assert item["published_timezone"] == "America/New_York"
    assert item["raw_data"]["publication_browser_timezone"] == EVIDENCE["browser_timezone"]


def test_real_relative_pairs_survive_js_native_storage_and_query(tmp_path, backend):
    html = "".join(card(pair["label"]).replace("/news/4650038-", f'/news/{pair["news_id"]}-') for pair in PAIRS)
    items = scrape(tmp_path, html, observed=EVIDENCE["observed_at"], timezone=EVIDENCE["browser_timezone"])
    result = _handle_save_market_news(DataAccessLayer(backend=backend), {"items": items, "detail_current_limit": 0})
    assert result["saved"] == len(PAIRS) == 22
    rows = {row["news_id"]: row for row in backend.query_sa_market_news(limit=22)}
    assert rows.keys() == {pair["news_id"] for pair in PAIRS}
    for pair in PAIRS:
        row = rows[pair["news_id"]]
        assert datetime.fromisoformat(row["published_at"]) == datetime.fromisoformat(pair["detail_at"]).replace(second=0)
        assert row["published_source"] == "card_time"
        assert row["published_timezone"] == "America/New_York"


def test_natural_reobservation_corrects_card_day_without_creating_a_row(tmp_path, backend):
    dal = DataAccessLayer(backend=backend)
    items = scrape(tmp_path, card("Yesterday, 12:22 PM"), observed=EVIDENCE["observed_at"])
    old = {**items[0], "published_at": "2026-10-11T16:22:00Z", "published_observed_at": "2026-10-12T16:39:45.861Z"}
    assert _handle_save_market_news(dal, {"items": [old], "detail_current_limit": 0})["saved"] == 1
    before = backend.query_sa_market_news()[0]
    assert before["published_at"] == "2026-10-11T16:22:00+00:00"
    assert _handle_save_market_news(dal, {"items": items, "detail_current_limit": 0})["saved"] == 1
    rows = backend.query_sa_market_news()
    assert len(rows) == 1
    assert rows[0]["news_id"] == before["news_id"]
    assert rows[0]["published_at"] == "2026-10-12T16:22:00+00:00"


@pytest.mark.parametrize("detail_first", [False, True])
def test_rolling_card_update_is_not_a_detail_publication_conflict(tmp_path, backend, detail_first):
    dal = DataAccessLayer(backend=backend)
    items = scrape(tmp_path, card("Yesterday, 12:22 PM"), observed=EVIDENCE["observed_at"])
    detail = scrape(tmp_path, news_page(meta="2026-10-12T09:43:27-04:00",
                                      structured=article(datePublished="2026-10-12T13:43:27Z")),
                    observed=EVIDENCE["observed_at"], detail=True)
    assert detail["publication"]["published_at"] == "2026-10-12T13:43:27.000Z"
    assert detail.get("publication_reason") != "conflict"
    assert items[0]["published_at"] == "2026-10-12T16:22:00.000Z"
    assert backend.upsert_sa_market_news([{**items[0], "published_at": None,
                                          "published_precision": "unknown", "published_source": "unknown"}]) == 1

    def save_detail():
        assert _handle_save_market_news_detail(dal, {"news_id": "4650038", "body_markdown": detail["body_markdown"],
                                                    "publication": detail["publication"]})["ok"]

    if detail_first:
        save_detail()
    assert _handle_save_market_news(dal, {"items": items, "detail_current_limit": 0})["saved"] == 1
    if not detail_first:
        save_detail()
    row = backend.query_sa_market_news()[0]
    assert row["published_at"] == "2026-10-12T13:43:27+00:00"
    assert row["published_source"] == "detail_time"
    assert row["body_markdown"] == detail["body_markdown"]
