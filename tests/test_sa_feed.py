"""Layer C-1: get_sa_feed — unified SA articles + market-news evidence feed.

Verifies the dedicated UNION query: both types newest-first, item_type/ticker
filters, FTS5 vs LIKE-fallback search routing, the per-column-type days cutoff
(date-only articles not dropped by a timestamp cutoff), accurate total +
by_type/by_day facets, the item shape (has_detail/comments_count/detail_route),
and typed degraded outcomes.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest

from src import sa_capture_store as store
from src.tools import sa_tools


@pytest.fixture(autouse=True)
def _sa_enabled(monkeypatch):
    monkeypatch.setattr(sa_tools, "_is_sa_enabled", lambda: True)


def _d(days_ago):
    return store.canon_date(datetime.now(timezone.utc) - timedelta(days=days_ago))


def _ts(days_ago):
    return store.canon_ts(datetime.now(timezone.utc) - timedelta(days=days_ago))


def _seed(db_path):
    conn = store.connect(str(db_path))
    try:
        conn.executemany(
            "INSERT INTO sa_articles (id, article_id, url, title, ticker, "
            "published_date, body_markdown, comments_count) VALUES (?,?,?,?,?,?,?,?)",
            [
                (1, "A1", "https://sa/a1", "NVDA datacenter momentum", "NVDA",
                 _d(2), "Long body about datacenter momentum and demand.", 5),
                (2, "A2", "https://sa/a2", "AAPL services flywheel", "AAPL",
                 _d(3), None, 0),  # no body → has_detail=False
            ],
        )
        conn.executemany(
            "INSERT INTO sa_market_news (id, news_id, url, title, published_at, "
            "summary, body_markdown, comments_count) VALUES (?,?,?,?,?,?,?,?)",
            [
                (1, "N1", "https://sa/n1", "Fed decision market reaction",
                 _ts(1), "Markets react to the Fed decision.", "Detail body.", 12),
                (2, "N2", "https://sa/n2", "NVDA chip demand surges",
                 _ts(4), "NVDA demand commentary.", None, 3),
            ],
        )
        conn.executemany(
            "INSERT INTO sa_market_news_tickers (news_row_id, ticker) VALUES (?,?)",
            [(1, "SPY"), (1, "QQQ"), (2, "NVDA")],
        )
        conn.commit()
    finally:
        conn.close()


def _dal(db_path):
    dal = MagicMock()
    backend = MagicMock()
    backend._sa_db = str(db_path)
    dal._backend = backend
    return dal, backend


def _feed(db_path, **kw):
    dal, backend = _dal(db_path)
    res = sa_tools.get_sa_feed(dal, **kw)
    return res


def _missing_store_dal(db_path):
    dal = MagicMock()
    backend = MagicMock()
    backend._sa_db = str(db_path)
    dal._backend = backend
    return dal, backend


def _seed_job_activity(path, job_name, status):
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE job_runs (job_name TEXT NOT NULL, status TEXT NOT NULL)"
        )
        conn.execute(
            "INSERT INTO job_runs (job_name, status) VALUES (?, ?)",
            (job_name, status),
        )


def _assert_activity_history_marks_missing(tmp_path, monkeypatch, job_name):
    sa_db = tmp_path / "missing-sa.db"
    for status in ("running", "succeeded", "failed"):
        profile_db = tmp_path / f"profile-{status}.db"
        _seed_job_activity(profile_db, job_name, status)
        monkeypatch.setenv("ARKSCOPE_PROFILE_DB", str(profile_db))
        dal, backend = _missing_store_dal(sa_db)

        result = sa_tools.get_sa_feed(dal, days=30)

        assert result["available"] is False, (job_name, status, result)
        assert result["empty_reason"] == "store_missing", (job_name, status, result)
        assert not sa_db.exists()


def test_missing_store_without_profile_is_not_created_and_creates_nothing(
    tmp_path, monkeypatch
):
    sa_db = tmp_path / "sa" / "sa_capture.db"
    profile_db = tmp_path / "profile" / "profile_state.db"
    monkeypatch.setenv("ARKSCOPE_PROFILE_DB", str(profile_db))
    dal, backend = _missing_store_dal(sa_db)

    result = sa_tools.get_sa_feed(
        dal, q="  private query  ", days=99999, limit=99999, offset=-5
    )

    assert result["available"] is False
    assert result["empty_reason"] == "store_not_created"
    assert result["days"] == 3650
    assert result["query"] == "private query"
    assert not sa_db.exists() and not sa_db.parent.exists()
    assert not profile_db.exists() and not profile_db.parent.exists()


def test_missing_store_with_empty_profile_is_not_created_without_mutation(
    tmp_path, monkeypatch
):
    sa_db = tmp_path / "missing-sa.db"
    profile_db = tmp_path / "profile_state.db"
    with sqlite3.connect(profile_db) as conn:
        conn.execute("CREATE TABLE unrelated (id INTEGER PRIMARY KEY)")
    before = profile_db.stat()
    monkeypatch.setenv("ARKSCOPE_PROFILE_DB", str(profile_db))
    dal, backend = _missing_store_dal(sa_db)

    result = sa_tools.get_sa_feed(dal)

    after = profile_db.stat()
    assert result["available"] is False
    assert result["empty_reason"] == "store_not_created"
    assert (after.st_size, after.st_mtime_ns) == (before.st_size, before.st_mtime_ns)
    assert not sa_db.exists()


def test_missing_store_history_sa_alpha_picks_refresh_is_missing(tmp_path, monkeypatch):
    _assert_activity_history_marks_missing(
        tmp_path, monkeypatch, "sa_alpha_picks_refresh"
    )


def test_missing_store_history_sa_extension_manual_fetch_is_missing(tmp_path, monkeypatch):
    _assert_activity_history_marks_missing(
        tmp_path, monkeypatch, "sa_extension:manual_fetch"
    )


def test_missing_store_history_sa_market_news_refresh_is_missing(tmp_path, monkeypatch):
    _assert_activity_history_marks_missing(
        tmp_path, monkeypatch, "sa_market_news_refresh"
    )


def test_missing_store_history_sa_market_news_retry_recorded_is_missing(
    tmp_path, monkeypatch
):
    _assert_activity_history_marks_missing(
        tmp_path, monkeypatch, "sa_market_news_retry_recorded"
    )


def test_missing_store_history_sa_market_news_incident_recovery_is_missing(
    tmp_path, monkeypatch
):
    _assert_activity_history_marks_missing(
        tmp_path, monkeypatch, "sa_market_news_incident_recovery"
    )


def test_missing_store_history_sa_market_news_repair_is_missing(tmp_path, monkeypatch):
    _assert_activity_history_marks_missing(
        tmp_path, monkeypatch, "sa_market_news_repair"
    )


def test_missing_store_history_extract_sa_comment_signals_is_missing(
    tmp_path, monkeypatch
):
    _assert_activity_history_marks_missing(
        tmp_path, monkeypatch, "extract_sa_comment_signals"
    )


def test_missing_store_with_unreadable_history_fails_closed_as_missing(
    tmp_path, monkeypatch
):
    sa_db = tmp_path / "missing-sa.db"
    profile_db = tmp_path / "profile_state.db"
    profile_db.mkdir()
    monkeypatch.setenv("ARKSCOPE_PROFILE_DB", str(profile_db))
    dal, backend = _missing_store_dal(sa_db)

    result = sa_tools.get_sa_feed(dal)

    assert result["available"] is False
    assert result["empty_reason"] == "store_missing"
    assert not sa_db.exists()


def test_backend_unavailable_precedes_store_and_history_checks(tmp_path, monkeypatch):
    monkeypatch.setattr(
        sa_tools,
        "read_job_activity_if_exists",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("history inspected before backend availability")
        ),
        raising=False,
    )
    dal = MagicMock()
    dal._backend = None

    result = sa_tools.get_sa_feed(dal, q="  query  ", days=99999)

    assert result["available"] is False
    assert result["empty_reason"] == "backend_unavailable"
    assert result["days"] == 3650
    assert result["query"] == "query"


_REQUIRED_FEED_COLUMNS = {
    "sa_articles": (
        "id INTEGER PRIMARY KEY",
        "article_id TEXT",
        "title TEXT",
        "ticker TEXT",
        "list_ticker TEXT",
        "detail_ticker TEXT",
        "published_date TEXT",
        "url TEXT",
        "body_markdown TEXT",
        "comments_count INTEGER",
    ),
    "sa_market_news": (
        "id INTEGER PRIMARY KEY",
        "news_id TEXT",
        "title TEXT",
        "published_at TEXT",
        "url TEXT",
        "summary TEXT",
        "body_markdown TEXT",
        "comments_count INTEGER",
    ),
    "sa_market_news_tickers": ("news_row_id INTEGER", "ticker TEXT"),
    "sa_pick_lineages": ("lineage_id INTEGER", "symbol_key TEXT", "picked_date TEXT"),
    "sa_pick_article_links": (
        "link_id INTEGER", "lineage_id INTEGER", "article_id TEXT", "role TEXT",
        "event_anchor_date TEXT", "link_source TEXT", "evidence_codes TEXT", "revoked_at TEXT",
    ),
}


def _create_minimal_feed_db(
    path,
    *,
    missing_table=None,
    missing_column=None,
    additive=False,
):
    with sqlite3.connect(path) as conn:
        for table, declarations in _REQUIRED_FEED_COLUMNS.items():
            if table == missing_table:
                continue
            columns = tuple(
                declaration
                for declaration in declarations
                if declaration.split()[0] != missing_column
            )
            conn.execute(f"CREATE TABLE {table} ({', '.join(columns)})")
        if missing_table != "sa_articles_fts":
            conn.execute(
                "CREATE VIRTUAL TABLE sa_articles_fts USING fts5(title, body_markdown)"
            )
        if missing_table != "sa_market_news_fts":
            conn.execute(
                "CREATE VIRTUAL TABLE sa_market_news_fts USING fts5(title, summary)"
            )
        if additive:
            conn.execute("ALTER TABLE sa_articles ADD COLUMN future_field TEXT")
            conn.execute("CREATE TABLE future_capability (value TEXT)")


def _assert_store_failure(result, reason, *, query="private query"):
    assert result["available"] is False
    assert result["empty_reason"] == reason
    assert result["days"] == 3650
    assert result["query"] == query
    assert "error" not in result


def test_directory_sa_store_is_unreadable(tmp_path, monkeypatch):
    sa_db = tmp_path / "sa_capture.db"
    sa_db.mkdir()
    monkeypatch.setenv("ARKSCOPE_PROFILE_DB", str(tmp_path / "profile.db"))
    dal, backend = _missing_store_dal(sa_db)

    result = sa_tools.get_sa_feed(dal, q="  private query  ", days=99999)

    _assert_store_failure(result, "store_unreadable")


def test_broken_symlink_sa_store_is_unreadable(tmp_path, monkeypatch):
    sa_db = tmp_path / "sa_capture.db"
    sa_db.symlink_to(tmp_path / "absent-target.db")
    monkeypatch.setenv("ARKSCOPE_PROFILE_DB", str(tmp_path / "profile.db"))
    dal, backend = _missing_store_dal(sa_db)

    result = sa_tools.get_sa_feed(dal, q="  private query  ", days=99999)

    _assert_store_failure(result, "store_unreadable")
    assert sa_db.is_symlink()


def test_malformed_sa_store_is_unreadable(tmp_path, monkeypatch):
    sa_db = tmp_path / "sa_capture.db"
    sa_db.write_bytes(b"not a sqlite database")
    monkeypatch.setenv("ARKSCOPE_PROFILE_DB", str(tmp_path / "profile.db"))
    dal, backend = _missing_store_dal(sa_db)

    result = sa_tools.get_sa_feed(dal, q="  private query  ", days=99999)

    _assert_store_failure(result, "store_unreadable")


def test_sa_store_open_failure_is_unreadable_and_sanitized(tmp_path, monkeypatch):
    sa_db = tmp_path / "private-store.db"
    _create_minimal_feed_db(sa_db)
    marker = f"sqlite could not open {sa_db}"
    monkeypatch.setattr(
        sa_tools,
        "_open_sa_feed_read_only",
        lambda _path: (_ for _ in ()).throw(sqlite3.OperationalError(marker)),
        raising=False,
    )
    dal, backend = _missing_store_dal(sa_db)

    result = sa_tools.get_sa_feed(dal, q="  private query  ", days=99999)

    _assert_store_failure(result, "store_unreadable")
    assert marker not in repr(result)
    assert str(sa_db) not in repr(result)


@pytest.mark.parametrize(
    "missing_table",
    (
        "sa_articles",
        "sa_market_news",
        "sa_market_news_tickers",
        "sa_articles_fts",
        "sa_market_news_fts",
        "sa_pick_article_links",
        "sa_pick_lineages",
    ),
    ids=(
        "sa_articles",
        "sa_market_news",
        "sa_market_news_tickers",
        "sa_articles_fts",
        "sa_market_news_fts",
        "sa_pick_article_links",
        "sa_pick_lineages",
    ),
)
def test_missing_required_feed_table_is_schema_incompatible(
    tmp_path, missing_table
):
    sa_db = tmp_path / "sa_capture.db"
    _create_minimal_feed_db(sa_db, missing_table=missing_table)
    dal, backend = _missing_store_dal(sa_db)

    result = sa_tools.get_sa_feed(dal, q=None, days=99999)

    _assert_store_failure(result, "store_schema_incompatible", query=None)


def test_missing_required_feed_column_is_schema_incompatible(tmp_path):
    sa_db = tmp_path / "sa_capture.db"
    _create_minimal_feed_db(sa_db, missing_column="body_markdown")
    dal, backend = _missing_store_dal(sa_db)

    result = sa_tools.get_sa_feed(dal, q=None, days=99999)

    _assert_store_failure(result, "store_schema_incompatible", query=None)


def test_extra_feed_schema_remains_compatible(tmp_path):
    sa_db = tmp_path / "sa_capture.db"
    _create_minimal_feed_db(sa_db, additive=True)
    dal, backend = _missing_store_dal(sa_db)

    result = sa_tools.get_sa_feed(dal, days=30)

    assert result["available"] is True
    assert result["empty_reason"] == "no_items_in_window"
    assert result["total"] == 0


def test_post_validation_query_failure_is_typed_sanitized_and_preserves_request(
    tmp_path, monkeypatch
):
    sa_db = tmp_path / "private-store.db"
    _create_minimal_feed_db(sa_db)
    marker = f"sqlite query failed at {sa_db}"
    monkeypatch.setattr(
        sa_tools,
        "_sa_feed_local_conn",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            sqlite3.OperationalError(marker)
        ),
        raising=False,
    )
    dal, backend = _missing_store_dal(sa_db)

    result = sa_tools.get_sa_feed(dal, q="  private query  ", days=99999)

    _assert_store_failure(result, "store_query_failed")
    assert marker not in repr(result)
    assert str(sa_db) not in repr(result)


def test_unexpected_internal_failure_is_typed_sanitized_and_preserves_request():
    marker = "private failure at /tmp/sa-outer-catch.db"

    class UnexpectedBackend:
        @property
        def _sa_db(self):
            raise RuntimeError(marker)

    class UnexpectedDal:
        _backend = UnexpectedBackend()

    result = sa_tools.get_sa_feed(
        UnexpectedDal(), q="  private query  ", days=99999
    )

    _assert_store_failure(result, "store_query_failed")
    assert marker not in repr(result)


def test_route_returns_typed_200_for_every_unavailable_store_reason(monkeypatch):
    import asyncio
    from contextlib import closing

    import fastapi.routing
    import httpx
    from fastapi import FastAPI

    from src.api.routes import seeking_alpha as routes

    app = FastAPI()
    app.include_router(routes.router)

    async def get_test_dal():
        return object()

    async def run_sync_endpoint_inline(func, *args, **kwargs):
        return func(*args, **kwargs)

    app.dependency_overrides[routes.get_dal] = get_test_dal
    # Keep real ASGI transport while bypassing this sandbox's AnyIO threadpool hang.
    monkeypatch.setattr(
        fastapi.routing, "run_in_threadpool", run_sync_endpoint_inline
    )
    unavailable_reasons = (
        "backend_unavailable",
        "requires_local_sa",
        "store_not_created",
        "store_missing",
        "store_unreadable",
        "store_schema_incompatible",
        "store_query_failed",
    )

    async def exercise_route():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            results = []
            for reason in unavailable_reasons:
                monkeypatch.setattr(
                    routes,
                    "get_sa_feed",
                    lambda *_args, _reason=reason, **_kwargs: {
                        "available": False,
                        "days": 30,
                        "query": None,
                        "total": 0,
                        "items": [],
                        "by_type": {},
                        "by_day": {},
                        "empty_reason": _reason,
                    },
                )
                response = await client.get("/sa/feed")
                results.append((reason, response))
            return results

    # asyncio.run clears the main thread's policy loop for subsequent app imports.
    with closing(asyncio.new_event_loop()) as loop:
        results = loop.run_until_complete(exercise_route())
    for reason, response in results:
        assert response.status_code == 200, reason
        assert response.json()["empty_reason"] == reason


def test_feed_both_types_newest_first(tmp_path):
    db = tmp_path / "sa.db"; _seed(db)
    res = _feed(db, days=30)
    assert res["available"] is True
    assert res["total"] == 4
    assert res["by_type"] == {"article": 2, "market_news": 2}
    # newest-first: N1 (-1d) > A1 (-2d) > A2 (-3d) > N2 (-4d)
    assert [i["id"] for i in res["items"]] == ["N1", "A1", "A2", "N2"]
    assert len(res["by_day"]) == 4


def test_feed_item_shape_and_detail_route(tmp_path):
    db = tmp_path / "sa.db"; _seed(db)
    items = {i["id"]: i for i in _feed(db, days=30)["items"]}
    a1 = items["A1"]
    assert a1["type"] == "article" and a1["source"] == "seeking_alpha"
    assert a1["tickers"] == ["NVDA"] and a1["comments_count"] == 5
    assert a1["has_detail"] is True and a1["detail_route"] == "/sa/articles/A1"
    assert items["A2"]["has_detail"] is False and items["A2"]["detail_route"] is None
    n1 = items["N1"]
    assert n1["type"] == "market_news" and n1["tickers"] == ["QQQ", "SPY"]  # junction, sorted
    assert n1["comments_count"] == 12 and n1["detail_route"] == "/sa/market-news/N1/capture"


def test_feed_item_type_filter(tmp_path):
    db = tmp_path / "sa.db"; _seed(db)
    arts = _feed(db, days=30, item_type="article")
    assert arts["total"] == 2 and {i["type"] for i in arts["items"]} == {"article"}
    news = _feed(db, days=30, item_type="market_news")
    assert news["total"] == 2 and {i["type"] for i in news["items"]} == {"market_news"}


def test_saved_market_news_reader_and_research_use_public_id_without_acquisition(tmp_path):
    from fastapi import HTTPException
    from src.api.routes.seeking_alpha import saved_market_news

    db = tmp_path / "sa.db"
    _seed(db)
    dal, _ = _dal(db)
    body = "本機正文" * 1050 + " end"
    with store.connect(str(db)) as conn:
        conn.execute("UPDATE sa_market_news SET body_markdown=?,raw_data='private-capture' WHERE news_id='N1'", (body,))
    row = saved_market_news("N1", dal)
    assert row["body_markdown"] == body and row["summary"] == "Markets react to the Fed decision."
    assert "raw_data" not in row and saved_market_news("N2", dal)["body_markdown"] is None
    with pytest.raises(HTTPException) as missing:
        saved_market_news("1", dal)
    assert missing.value.status_code == 404
    first = page = sa_tools.get_sa_feed(dal, news_id="N1")
    combined = page["text"]
    while page["next_offset"] is not None:
        page = sa_tools.get_sa_feed(dal, news_id="N1", text_offset=page["next_offset"], snapshot_id=first["snapshot_id"])
        combined += page["text"]
    assert combined == row["summary"] + "\n\n" + body
    from types import SimpleNamespace
    from src.sa.article_review_reader_versions import NewsCapture, source_text
    doc = NewsCapture(kind="market_news", capture_id="N1", text_sha256=row["text_sha256"])
    assert source_text(SimpleNamespace(db_path=db), doc) == combined
    with store.connect(str(db)) as conn:
        conn.execute("UPDATE sa_market_news SET body_markdown='another revision' WHERE news_id='N1'")
    with pytest.raises(ValueError, match="review_reader_source_changed"):
        source_text(SimpleNamespace(db_path=db), doc)
    assert sa_tools.get_sa_feed(dal, news_id="N1", text_offset=2000, snapshot_id=first["snapshot_id"]) == {
        "error_code": "sa_market_news_snapshot_changed"}
    missing_path = tmp_path / "not-created.db"
    with pytest.raises(HTTPException) as unavailable:
        saved_market_news("N1", _dal(missing_path)[0])
    assert unavailable.value.status_code == 503 and not missing_path.exists()


def test_alpha_picks_filter_includes_old_captures_without_inferring_from_a_title(tmp_path):
    db = tmp_path / "sa.db"; _seed(db)
    with store.connect(str(db)) as conn:
        conn.execute("UPDATE sa_articles SET article_id='123',url='/alpha-picks/articles/123-issue',published_date='2020-01-01' WHERE id=1")
        conn.execute("UPDATE sa_articles SET title='Alpha Picks',url='https://news.example/alpha-picks/articles/456' WHERE id=2")
    assert _feed(db, item_type="alpha_picks", days=7)["total"] == 0
    picks = _feed(db, item_type="alpha_picks", days=None, content_facets=True)
    assert [(r["id"], r["type"],r["is_alpha_picks"]) for r in picks["items"]] == [("123","article",True)]
    assert picks["by_type"] == {"article":1}
    assert picks["has_other_analysis"] is True
    combined = _feed(db, days=None, limit=1, content_facets=True)
    assert combined["by_content"] == {"alpha_picks": 1, "other_analysis": 1, "market_news": 2}
    other = _feed(db, days=None, item_type="other_analysis")
    assert other["total"] == 1 and other["items"][0]["title"] == "Alpha Picks"
    with store.connect(str(db)) as conn:
        conn.execute("UPDATE sa_articles SET url='https://www.seekingalpha.com/alpha-picks/articles/123-issue?utm_source=link' WHERE id=1")
        conn.execute("INSERT INTO sa_pick_lineages VALUES (98,'TEST','2020-01-01','2020-01-02')")
        conn.execute("INSERT INTO sa_alpha_picks(lineage_id,symbol,company,picked_date,canonical_article_id) "
                     "VALUES (98,'TEST','Test Corp','2020-01-01',(SELECT article_id FROM sa_articles WHERE id=2))")
    assert _feed(db, item_type="alpha_picks", days=None)["total"] == 2
    assert not _feed(db, item_type="market_news", days=None, content_facets=True)["has_other_analysis"]
    assert not _feed(db, item_type="other_analysis", days=None)["items"]


def test_feed_ticker_filter_column_and_junction(tmp_path):
    db = tmp_path / "sa.db"; _seed(db)
    res = _feed(db, days=30, ticker="nvda")  # case-insensitive
    ids = {i["id"] for i in res["items"]}
    assert ids == {"A1", "N2"}  # A1 via article.ticker column, N2 via junction
    assert res["total"] == 2


def test_feed_fts_search(tmp_path):
    db = tmp_path / "sa.db"; _seed(db)
    res = _feed(db, days=30, q="datacenter")  # len>=3, simple → FTS5
    assert [i["id"] for i in res["items"]] == ["A1"]
    res2 = _feed(db, days=30, q="Fed")
    assert [i["id"] for i in res2["items"]] == ["N1"]


def test_archive_stock_search_includes_old_and_undated_associated_articles(tmp_path):
    from src.api.routes.seeking_alpha import sa_feed

    db = tmp_path / "sa.db"
    conn = store.connect(str(db))
    try:
        conn.executemany("INSERT INTO sa_articles (article_id,url,title,ticker,published_date) VALUES (?,?,?,?,?)",
            [("a", "https://example.test/a", "First", "MU", "2004-01-01"),
             ("b", "https://example.test/b", "Second", "MU", None),
             ("c", "https://example.test/c", "Mentions MU but not linked", "ZZ", None)])
        conn.execute("INSERT INTO sa_market_news (news_id,url,title) VALUES ('n','/news/example','Undated market news')")
        conn.commit()
    finally:
        conn.close()
    dal, _ = _dal(db)
    args = dict(q=None,ticker="mu",item_type="article",days=7,limit=1,dal=dal)
    assert sa_feed(**args,offset=0)["total"] == 0
    first = sa_feed(**args,offset=0,archive=True)
    second = sa_feed(**args,offset=1,archive=True)
    assert (first["total"], first["days"], [first["items"][0]["id"],second["items"][0]["id"]]) == (2,None,["a","b"])
    all_items = sa_feed(q=None,ticker=None,item_type=None,days=7,archive=True,limit=50,offset=0,dal=dal)
    assert {i["id"] for i in all_items["items"]} == {"a", "b", "c", "n"}


def test_feed_like_fallback_short_and_symbol(tmp_path):
    db = tmp_path / "sa.db"; _seed(db)
    # len < 3 → LIKE (FTS tokenizes short tokens poorly)
    short = _feed(db, days=30, q="NV")
    assert {i["id"] for i in short["items"]} == {"A1", "N2"}  # both NVDA-titled
    # symbol present → LIKE
    sym = _feed(db, days=30, q="NVDA chip")  # 'NVDA chip' is simple→FTS; use a symbol case:
    # a dotted/symbol query routes to LIKE and must not raise
    res = _feed(db, days=30, q="da.ta")
    assert res["available"] is True  # no FTS-syntax crash


def test_feed_days_window_keeps_date_only_article_on_cutoff_day(tmp_path):
    """Reminder #1: an article dated exactly the cutoff DAY (date-only) must NOT be
    dropped by a timestamp cutoff — articles compare against canon_date, not canon_ts."""
    db = tmp_path / "sa.db"
    conn = store.connect(str(db))
    try:
        days = 7
        cutoff_day = store.canon_date(datetime.now(timezone.utc) - timedelta(days=days))
        conn.execute(
            "INSERT INTO sa_articles (id, article_id, url, title, ticker, published_date) "
            "VALUES (1, 'ACUT', 'https://sa/acut', 'Edge of window', 'MU', ?)", (cutoff_day,))
        conn.commit()
    finally:
        conn.close()
    res = _feed(db, days=days)
    assert any(i["id"] == "ACUT" for i in res["items"]), "date-only cutoff-day article was dropped"


def test_feed_pagination_accurate_total(tmp_path):
    db = tmp_path / "sa.db"; _seed(db)
    page1 = _feed(db, days=30, limit=2, offset=0)
    page2 = _feed(db, days=30, limit=2, offset=2)
    assert page1["total"] == 4 and page2["total"] == 4  # total is over the full filtered set
    assert len(page1["items"]) == 2 and len(page2["items"]) == 2
    assert [i["id"] for i in page1["items"]] == ["N1", "A1"]
    assert [i["id"] for i in page2["items"]] == ["A2", "N2"]


def test_feed_empty_window(tmp_path):
    db = tmp_path / "sa.db"; _seed(db)
    res = _feed(db, days=30, ticker="ZZZZ")
    assert res["total"] == 0 and res["items"] == []
    assert res["empty_reason"] == "no_items_in_window"




def test_feed_clamps_params(tmp_path):
    db = tmp_path / "sa.db"; _seed(db)
    res = _feed(db, days=99999, limit=99999, offset=-5)
    assert res["days"] == 3650
    assert len(res["items"]) <= 200


def test_route_handler_happy_and_disabled(tmp_path, monkeypatch):
    """Spec §5: handler-level route smoke (NOT TestClient — see feedback_route_unit_tests)."""
    from fastapi import HTTPException

    from src.api.routes.seeking_alpha import sa_feed

    db = tmp_path / "sa.db"; _seed(db)
    dal, _ = _dal(db)
    res = sa_feed(q=None, ticker=None, item_type=None, days=30, limit=50, offset=0, dal=dal)
    assert res["available"] is True and res["total"] == 4 and len(res["items"]) == 4

    monkeypatch.setattr(sa_tools, "_is_sa_enabled", lambda: False)  # feature-disabled → 503
    with pytest.raises(HTTPException) as ei:
        sa_feed(q=None, ticker=None, item_type=None, days=30, limit=50, offset=0, dal=dal)
    assert ei.value.status_code == 503


def test_feed_snippet_is_clean_plain_text(tmp_path):
    """Display-text contract: /sa/feed `snippet` is cleaned plain text (no raw
    markdown / no SA byline-disclosure); the raw body_markdown is left untouched
    in the DB (FTS / detail / agent evidence still see the original)."""
    db = tmp_path / "sa.db"
    conn = store.connect(str(db))
    try:
        conn.execute(
            "INSERT INTO sa_articles (id, article_id, url, title, ticker, published_date, "
            "body_markdown, comments_count) VALUES (?,?,?,?,?,?,?,?)",
            (1, "A1", "https://sa/a1", "NVDA momentum", "NVDA", _d(1),
             "# NVDA momentum\n\n*Author: Seeking Alpha*\n\nAnalyst's Disclosure: none.\n\n"
             "NVIDIA posted **record** revenue on [AI demand](https://x/y).", 5))
        # body is only the title heading + byline → nothing new to show → snippet dropped
        conn.execute(
            "INSERT INTO sa_articles (id, article_id, url, title, ticker, published_date, "
            "body_markdown, comments_count) VALUES (?,?,?,?,?,?,?,?)",
            (2, "A2", "https://sa/a2", "Weekly recap", "MU", _d(2),
             "# Weekly recap\n\n*Author: Seeking Alpha*", 0))
        conn.execute(
            "INSERT INTO sa_market_news (id, news_id, url, title, published_at, summary, "
            "body_markdown, comments_count) VALUES (?,?,?,?,?,?,?,?)",
            (1, "N1", "https://sa/n1", "Apple news", _ts(1), "",
             "# Apple news\n\n![credit](u) Apple raised prices.", 2))
        conn.commit()
    finally:
        conn.close()
    items = {i["id"]: i for i in _feed(db, days=30)["items"]}
    # A1: leading `# {title}` heading dropped (no title dup), byline + disclosure gone,
    # emphasis/link flattened — snippet is the real lede, not a repeat of the title
    assert items["A1"]["snippet"] == "NVIDIA posted record revenue on AI demand."
    assert not items["A1"]["snippet"].startswith("NVDA momentum")  # title not duplicated
    assert "*" not in items["A1"]["snippet"] and "#" not in items["A1"]["snippet"]
    # A2: body is only the title heading + byline → nothing new → dropped to ""
    assert items["A2"]["snippet"] == ""
    # N1: market-news markdown cleaned + leading title heading dropped
    assert items["N1"]["snippet"] == "credit Apple raised prices."
    assert not items["N1"]["snippet"].startswith("Apple news")
    # raw body_markdown preserved in the DB (not mutated by the display cleanup)
    rconn = store.connect(str(db), read_only=True)
    try:
        raw = rconn.execute(
            "SELECT body_markdown FROM sa_articles WHERE article_id='A1'").fetchone()[0]
    finally:
        rconn.close()
    assert raw.startswith("# NVDA momentum") and "*Author:" in raw


def test_like_escapes_sql_wildcards(tmp_path):
    """A literal % in q must match literally, not as a SQL LIKE wildcard."""
    db = tmp_path / "sa.db"
    conn = store.connect(str(db))
    try:
        conn.executemany(
            "INSERT INTO sa_articles (id, article_id, url, title, published_date) "
            "VALUES (?, ?, ?, ?, ?)",
            [
                (1, "P1", "https://x/p1", "Margins up 50% this quarter", _d(1)),
                (2, "P2", "https://x/p2", "Revenue hit 5000 units", _d(1)),
            ],
        )
        conn.commit()
    finally:
        conn.close()
    res = _feed(db, days=30, q="50%")  # '%' → LIKE path; escaped → literal '50%'
    assert {i["id"] for i in res["items"]} == {"P1"}  # '5000' must NOT wildcard-match
