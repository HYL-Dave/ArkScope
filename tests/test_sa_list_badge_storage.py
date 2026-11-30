from src.tools.backends.sa_capture_backend import SACaptureBackend


def test_reobserved_multiple_listings_keep_evidence_without_stale_primary(tmp_path):
    backend = SACaptureBackend(sa_db=str(tmp_path / "sa.db"), market_db=str(tmp_path / "market.db"))
    row = {"article_id": "synthetic-list", "title": "Synthetic example", "url": "https://example.invalid/",
           "ticker": "QZQ", "list_ticker": "QZQ", "raw_data": {"other": "keep"}}
    assert backend.upsert_sa_articles_meta([row]) == 1
    badges = [{"label": sym, "href": "/symbol/" + sym + "#listing"} for sym in ("QZQ", "QZX")]
    update = dict(row, raw_data={"list_ticker_badges": badges}, ticker=None, list_ticker=None,
                  list_ticker_observed_at="2096-04-04T10:00:00Z", list_ticker_status="ambiguous")
    assert backend.upsert_sa_articles_meta([update]) == 1
    saved = backend.get_sa_article_with_comments(row["article_id"])
    assert saved["raw_data"] == {"other": "keep", "list_ticker_badges": badges}
    assert saved["list_ticker"] is None and saved["ticker"] is None
    assert backend.upsert_sa_articles_meta([dict(row, raw_data=None, ticker=None, list_ticker=None)]) == 1
    assert backend.get_sa_article_with_comments(row["article_id"])["raw_data"] == saved["raw_data"]
    newer = dict(row, ticker="QZX", list_ticker="QZX", list_ticker_status="primary",
                 list_ticker_observed_at="2096-04-04T11:00:00Z", raw_data={"list_ticker_badges": badges[-1:]})
    assert backend.upsert_sa_articles_meta([newer, update]) == 2
    saved = backend.get_sa_article_with_comments(row["article_id"])
    assert saved["list_ticker"] == saved["ticker"] == "QZX"
    assert saved["raw_data"]["list_ticker_badges"] == badges[-1:]
