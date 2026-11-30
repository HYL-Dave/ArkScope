"""Hermetic contracts for the current local SA capture backend."""

from __future__ import annotations

import sqlite3

import pytest

import src.sa_capture_store as scs
from src.tools.backends.local_market_backend import LocalMarketBackend
from src.tools.backends.sa_capture_backend import SACaptureBackend
from tests.sa_comment_time_fixtures import seed_utc_comment_events
from tests.sa_scope_fixtures import accepted_article_scope

T1 = "2026-06-13T01:00:00Z"            # JS-style Z suffix
T2 = "2026-06-13 02:00:00+00"
T1_CANON = "2026-06-13T01:00:00+00:00"
T2_CANON = "2026-06-13T02:00:00+00:00"


@pytest.fixture()
def backend(tmp_path, accepted_article_scope):
    return SACaptureBackend(
        sa_db=str(tmp_path / "sa_capture.db"),
        market_db=str(tmp_path / "market_data.db"),
    )


def _pick(symbol="AAPL", picked="2026-01-02", **kw):
    p = {
        "symbol": symbol,
        "company": f"{symbol} Inc",
        "picked_date": picked,
        "closed_date": None,
        "return_pct": 12.5,
        "sector": "Tech",
        "sa_rating": "STRONG BUY",
        "holding_pct": 3.1,
        "raw_data": {"src": "test"},
    }
    p.update(kw)
    return p


def _news(news_id="n1", **kw):
    item = {
        "news_id": news_id,
        "url": f"https://sa/{news_id}",
        "title": "Fed holds rates steady",
        "published_at": "2026-06-10T12:00:00Z",
        "published_text": "Today, 8:00 AM",
        "tickers": ["SPY", "QQQ"],
        "category": "Macro",
        "summary": "FOMC keeps target range",
        "comments_count": 5,
        "raw_data": {"id": news_id},
    }
    item.update(kw)
    return item


def _article(article_id="a1", **kw):
    a = {
        "article_id": article_id,
        "url": f"https://sa/{article_id}",
        "title": "NVDA: Strong Buy on datacenter momentum",
        "ticker": "NVDA",
        "published_date": "2026-06-01",
        "article_type": "analysis",
        "comments_count": 2,
        "raw_data": {"k": 1},
    }
    a.update(kw)
    return a


def _comments():
    return [
        {"comment_id": "c1", "parent_comment_id": None, "commenter": "alice",
         "comment_text": "Great analysis", "upvotes": 3,
         "comment_date": "2026-06-02T10:00:00Z"},
        {"comment_id": "c2", "parent_comment_id": "c1", "commenter": "bob",
         "comment_text": "Agreed on margins", "upvotes": 1,
         "comment_date": "2026-06-02T11:00:00Z"},
    ]


def _comment(comment_id: str) -> dict:
    return {
        "comment_id": comment_id,
        "parent_comment_id": None,
        "commenter": f"user-{comment_id}",
        "comment_text": f"text-{comment_id}",
        "upvotes": 0,
        "comment_date": "2026-07-19T00:00:00Z",
    }


# --- (1) direct local composition ---------------------------------------------------


def test_isinstance_gate_and_lazy_construction(backend):
    assert type(backend) is SACaptureBackend
    assert isinstance(backend, LocalMarketBackend)
    assert not hasattr(backend, "_dsn")
    assert callable(backend._sa_read)


# --- (2) apply_sa_refresh end-to-end + canon_ts mark-stale ordering ----------------


def test_apply_sa_refresh_marks_stale_and_updates_meta(backend):
    assert backend.apply_sa_refresh("current", [_pick("AAPL"), _pick("MSFT")], T1, T1) == 2
    assert {p["symbol"] for p in backend.query_sa_picks("current")} == {"AAPL", "MSFT"}

    # Second refresh with MSFT missing — mixed input formats (Z vs '+00') prove the
    # mark-stale TEXT compare runs on canon_ts-canonical values.
    assert backend.apply_sa_refresh("current", [_pick("AAPL")], T2, T2) == 1
    live = backend.query_sa_picks("current")
    assert [p["symbol"] for p in live] == ["AAPL"]
    assert live[0]["is_stale"] is False
    assert live[0]["last_seen_snapshot"] == T2_CANON

    everyone = {p["symbol"]: p for p in backend.query_sa_picks("current", include_stale=True)}
    assert everyone["MSFT"]["is_stale"] is True          # missing pick went stale
    assert everyone["MSFT"]["last_seen_snapshot"] == T1_CANON

    meta = backend.get_sa_refresh_meta()["current"]
    assert meta["ok"] is True
    assert meta["row_count"] == 1
    assert meta["snapshot_ts"] == T2_CANON
    assert meta["last_success_at"] == T2_CANON
    assert meta["last_error"] is None


def test_mark_stale_not_triggered_by_equal_snapshot(backend):
    # Strict '<' compare: re-running the SAME snapshot must not stale anything.
    backend.apply_sa_refresh("current", [_pick("AAPL")], T1, T1)
    backend.apply_sa_refresh("current", [_pick("AAPL")], T1, T1)
    assert backend.query_sa_picks("current")[0]["is_stale"] is False


# --- (3) closed scope: distinct close events coexist, same event upserts ----------


def test_closed_scope_distinct_events_and_idempotent_upsert(backend):
    e1 = _pick("TSLA", closed_date="2026-02-01")
    e2 = _pick("TSLA", closed_date="2026-03-01")
    assert backend.apply_sa_refresh("closed", [e1, e2], T1, T1) == 2
    assert len(backend.query_sa_picks("closed")) == 2

    # re-refresh of the same events: upsert via the closed partial index, no dupes
    assert backend.apply_sa_refresh("closed", [e1, e2], T2, T2) == 2
    rows = backend.query_sa_picks("closed")
    assert len(rows) == 2
    assert all(r["last_seen_snapshot"] == T2_CANON for r in rows)


# --- (4) upsert never clobbers detail ----------------------------------------------


def test_refresh_never_clobbers_detail_report(backend):
    backend.apply_sa_refresh("current", [_pick("NVDA")], T1, T1)
    assert backend.update_sa_pick_detail("NVDA", "2026-01-02", "DEEP DIVE") is True

    backend.apply_sa_refresh("current", [_pick("NVDA", return_pct=99.9)], T2, T2)
    d = backend.get_sa_pick_detail("NVDA")
    assert d["detail_report"] == "DEEP DIVE"       # survives the re-refresh
    assert d["detail_fetched_at"] is not None
    assert d["return_pct"] == 99.9                 # refreshed field did update
    assert d["raw_data"] == {"src": "test"}        # jsonb→dict parity (json.loads)
    assert d["is_stale"] is False


# --- (5) failure path: rollback + failure meta in a fresh transaction --------------


def test_failure_rolls_back_and_records_failure_meta(backend):
    backend.apply_sa_refresh("current", [_pick("AAPL")], T1, T1)

    bad = _pick("BAD")
    bad["symbol"] = None  # rejected before stale-marking transaction begins
    with pytest.raises(ValueError, match="symbol and picked_date"):
        backend.apply_sa_refresh("current", [_pick("GOOD2"), bad], T2, T2)

    rows = backend.query_sa_picks("current", include_stale=True)
    assert {r["symbol"] for r in rows} == {"AAPL"}          # GOOD2 rolled back
    assert rows[0]["is_stale"] is False                     # mark-stale rolled back
    assert rows[0]["last_seen_snapshot"] == T1_CANON

    meta = backend.get_sa_refresh_meta()["current"]
    assert meta["ok"] is False
    assert "symbol and picked_date" in meta["last_error"]
    assert meta["last_attempt_at"] == T2_CANON              # failed attempt recorded
    assert meta["last_success_at"] == T1_CANON              # success state preserved
    assert meta["snapshot_ts"] == T1_CANON
    assert meta["row_count"] == 1


def test_apply_sa_refresh_separates_provider_marker_from_canonical_symbol(backend):
    raw_data = {
        "cells": ["", "QXAX*", "11/15/2050", "10/30/2052", "301.41%"],
    }

    assert backend.apply_sa_refresh(
        "closed",
        [
            _pick(
                "QXAX*",
                picked="2050-11-15",
                closed_date="2052-10-30",
                raw_data=raw_data,
            ),
            _pick("QXBC.B", picked="2052-01-02", closed_date="2053-01-02"),
        ],
        T1,
        T1,
    ) == 2

    rows = {row["symbol"]: row for row in backend.query_sa_picks("closed")}
    assert set(rows) == {"QXBC.B", "QXAX"}
    assert backend.get_sa_pick_detail("QXAX", "2050-11-15")["raw_data"] == raw_data

    with sqlite3.connect(backend._sa_db) as conn:
        lineage_keys = {
            row[0]
            for row in conn.execute(
                "SELECT symbol_key FROM sa_pick_lineages ORDER BY symbol_key"
            )
        }
    assert lineage_keys == {"QXBC.B", "QXAX"}


def test_apply_sa_refresh_rejects_ambiguous_repeated_provider_marker(backend):
    with pytest.raises(ValueError, match="Alpha Picks refresh requires a valid symbol"):
        backend.apply_sa_refresh(
            "closed",
            [_pick("QXAX**", closed_date="2052-10-30")],
            T1,
            T1,
        )


# --- (6) get_sa_refresh_meta: TEXT passthrough (the .isoformat() fix) --------------


def test_get_sa_refresh_meta_returns_text_timestamps(backend):
    backend.apply_sa_refresh("current", [_pick("AAPL")], T1, T1)
    meta = backend.get_sa_refresh_meta()
    assert set(meta) == {"current"}
    cur = meta["current"]
    assert set(cur) == {"scope", "last_attempt_at", "last_success_at", "snapshot_ts",
                        "row_count", "ok", "last_error", "updated_at", "portfolio_observation_json"}
    assert cur["portfolio_observation_json"] is None
    for k in ("last_attempt_at", "last_success_at", "snapshot_ts", "updated_at"):
        assert isinstance(cur[k], str), k  # TEXT as-is; no AttributeError, no {} fallback


# --- (7) market news: conflict semantics, junction, FTS, need_detail ---------------


def test_market_news_upsert_conflict_semantics(backend, monkeypatch):
    assert backend.upsert_sa_market_news([_news()]) == 1
    assert backend.save_sa_market_news_detail("n1", "body text") is True
    first = backend.query_sa_market_news()[0]
    assert first["tickers"] == ["SPY", "QQQ"]
    fetched_0, detail_0 = first["fetched_at"], first["detail_fetched_at"]

    # freeze "now" so the updated_at bump is observable at seconds resolution
    bumped = "2026-06-11T11:11:11+00:00"
    monkeypatch.setattr(scs, "now_ts", lambda: bumped)
    assert backend.upsert_sa_market_news(
        [_news(title="Fed signals cuts", tickers=["TLT"], comments_count=3, summary=None)]
    ) == 1

    row = backend.query_sa_market_news()[0]
    assert row["title"] == "Fed signals cuts"
    assert row["updated_at"] == bumped                       # conflict bumps updated_at
    assert row["fetched_at"] == fetched_0                    # ... but NOT fetched_at
    assert row["body_markdown"] == "body text"               # preserved on conflict
    assert row["detail_fetched_at"] == detail_0              # preserved on conflict
    assert row["comments_count"] == 5                        # GREATEST → max
    assert row["summary"] == "FOMC keeps target range"       # COALESCE keeps old
    assert row["tickers"] == ["TLT"]                         # junction replaced

    # empty incoming tickers → existing junction set kept (array_length CASE parity)
    backend.upsert_sa_market_news([_news(tickers=[])])
    assert backend.query_sa_market_news()[0]["tickers"] == ["TLT"]


def test_market_news_query_by_ticker_and_fts_keyword(backend):
    backend.upsert_sa_market_news([
        _news("n1", tickers=["SPY"], title="Fed holds rates", summary="FOMC statement",
              published_at="2026-06-10T12:00:00Z"),
        _news("n2", tickers=["NVDA"], title="Nvidia datacenter surge", summary="AI capex",
              published_at="2026-06-11T12:00:00Z"),
    ])
    by_ticker = backend.query_sa_market_news(ticker="nvda")
    assert [r["news_id"] for r in by_ticker] == ["n2"]
    assert by_ticker[0]["tickers"] == ["NVDA"]

    by_kw = backend.query_sa_market_news(keyword="FOMC")
    assert [r["news_id"] for r in by_kw] == ["n1"]
    assert backend.query_sa_market_news(keyword="blockchain") == []

    # newest-first default ordering
    assert [r["news_id"] for r in backend.query_sa_market_news()] == ["n2", "n1"]


def test_market_news_need_detail_and_recent_ids_roundtrip(backend):
    backend.upsert_sa_market_news([
        _news("n1", published_at="2026-06-10T12:00:00Z"),
        _news("n2", published_at="2026-06-11T12:00:00Z"),
    ])
    backend.save_sa_market_news_detail("n2", "full body")

    need = backend.query_sa_market_news_need_detail()
    assert [r["news_id"] for r in need] == ["n1"]            # n2 has a fresh body
    assert set(need[0]) == {"news_id", "url"}

    # negative cache window → cutoff in the future → even fresh detail re-qualifies
    assert {r["news_id"] for r in
            backend.query_sa_market_news_need_detail(detail_cache_hours=-1)} == {"n1", "n2"}

    assert backend.query_sa_market_news_need_detail(exclude_news_ids=["n1"]) == []
    assert [r["news_id"] for r in
            backend.query_sa_market_news_need_detail(news_ids=["n1"])] == ["n1"]
    assert backend.query_sa_market_news_need_detail(limit=0) == []

    assert backend.query_sa_market_news_recent_ids() == ["n2", "n1"]


def test_invalidate_dirty_market_news_detail(backend):
    backend.upsert_sa_market_news([_news("n1"), _news("n2"), _news("n3")])
    backend.save_sa_market_news_detail("n1", "Perfectly clean article body.")
    backend.save_sa_market_news_detail("n2", "stuff\n\n### Recommended For You\nlinks")
    backend.save_sa_market_news_detail("n3", "# Title\n\n# Another title")  # regex branch
    assert backend.invalidate_dirty_sa_market_news_detail() == 2
    dirty = {r["news_id"] for r in backend.query_sa_market_news_need_detail()}
    assert dirty == {"n2", "n3"}                              # n1's body survived


# --- (8) articles: meta upsert, FTS query, save+comments, dedupe cascade -----------


def test_articles_meta_upsert_and_query(backend):
    assert backend.upsert_sa_articles_meta([
        _article("a1", comments_count_observed_at=T1),
        _article("a2", title="Quick note", ticker="AAPL",
                 published_date="2026-06-05", article_type="news",
                 comments_count=0, raw_data=None),
    ]) == 2

    # conflict: COALESCE keeps ticker/published_date/type when incoming is None
    backend.upsert_sa_articles_meta([
        _article("a1", title="NVDA thesis updated", url="https://sa/a1b",
                 ticker=None, published_date=None, article_type=None,
                 comments_count=7, raw_data=None),
    ])
    rows = backend.query_sa_articles(ticker="NVDA")
    assert len(rows) == 1
    a1 = rows[0]
    assert a1["title"] == "NVDA thesis updated"
    assert a1["url"] == "https://sa/a1b"
    assert a1["ticker"] == "NVDA"
    assert a1["published_date"] == "2026-06-01"
    assert a1["article_type"] == "analysis"
    assert a1["comments_count"] == 2
    assert a1["comments_count_observed_at"] == T1_CANON
    assert a1["has_content"] is False
    assert a1["stored_comments_count"] == 0

    assert [r["article_id"] for r in backend.query_sa_articles(keyword="updated")] == ["a1"]
    assert [r["article_id"] for r in backend.query_sa_articles(article_type="news")] == ["a2"]
    # newest first
    assert [r["article_id"] for r in backend.query_sa_articles()] == ["a2", "a1"]


def test_save_article_with_comments_shape_and_pick_sync(backend):
    # Historical node name retained for collection accounting. The v2 contract
    # deliberately proves capture no longer mutates pick/article links in the
    # same transaction; reconciliation is a separate call.
    backend.apply_sa_refresh("current", [_pick("NVDA", picked="2026-06-01")], T1, T1)
    backend.upsert_sa_articles_meta([_article("a1")])

    res = backend.save_article_with_comments("a1", "## Thesis\nbody", _comments())
    assert res["ok"] is True
    assert res["prepared_comments"] == 2
    assert res["stored_comments_total"] == 2
    assert res["net_new_comments"] == 2
    assert "synced_picks" not in res

    art = backend.get_sa_article_with_comments("a1")
    assert art["body_markdown"] == "## Thesis\nbody"
    assert art["raw_data"] == {"k": 1}                       # jsonb→dict parity
    assert isinstance(art["comments"], list)
    assert [c["comment_id"] for c in art["comments"]] == ["c1", "c2"]
    assert art["comments"][1]["parent_comment_id"] == "c1"

    pick = backend.get_sa_pick_detail("NVDA")
    assert pick["detail_report"] is None
    assert pick["canonical_article_id"] is None

    # comments-only refresh: one new comment, totals move by exactly one
    extra = _comments() + [
        {"comment_id": "c3", "parent_comment_id": None, "commenter": "carol",
         "comment_text": "What about valuation?", "upvotes": 0,
         "comment_date": "2026-06-03T09:00:00Z"},
    ]
    stats = backend.update_article_comments("a1", extra)
    assert stats["stored_comments_total"] == 3
    assert stats["net_new_comments"] == 1

    missing = backend.get_sa_article_with_comments("nope")
    assert missing is None


def test_comment_scan_checkpoint_advances_only_on_usable_terminal_observation(backend):
    backend.upsert_sa_articles_meta([
        _article("positive"),
        _article("zero"),
        _article("empty"),
        _article("zero-pending"),
    ])

    positive = backend.update_article_comments(
        "positive", _comments(), provider_comments_count=12,
        comment_scan_stop_reason="stable_bottom", comment_scan_stable_bottom_rounds=2,
    )
    zero = backend.update_article_comments(
        "zero", [], provider_comments_count=0,
        comment_scan_stop_reason="stable_bottom", comment_scan_stable_bottom_rounds=2,
    )
    empty = backend.update_article_comments(
        "empty", [], provider_comments_count=7
    )
    backend.update_article_comments(
        "zero-pending", [_comment("zero-old")], provider_comments_count=1
    )
    backend.update_article_comments(
        "zero-pending", [_comment("zero-new")], provider_comments_count=2
    )
    zero_pending = backend.update_article_comments(
        "zero-pending", [], provider_comments_count=0,
        comment_scan_stop_reason="stable_bottom", comment_scan_stable_bottom_rounds=2,
    )

    rows = {row["article_id"]: row for row in backend.query_sa_articles()}
    assert positive["comment_scan_usable"] is True
    assert rows["positive"]["provider_comments_count_at_last_scan"] == 12
    assert positive["prepared_comments"] == 2
    assert zero["comment_scan_usable"] is True
    assert rows["zero"]["provider_comments_count_at_last_scan"] == 0
    assert empty["comment_scan_usable"] is False
    assert rows["empty"]["provider_comments_count_at_last_scan"] is None
    assert rows["empty"]["comments_fetched_at"] is None
    assert zero_pending["comment_scan_usable"] is True
    assert rows["zero-pending"]["provider_comments_count_at_last_scan"] == 0
    assert rows["zero-pending"]["comment_recovery_state"] == "repaired"
    assert rows["zero-pending"]["comment_recovery_started_at"] is None
    assert rows["zero-pending"]["comment_recovery_baseline_max_row_id"] is None
    assert rows["zero-pending"]["comment_recovery_full_miss_count"] == 0
    assert rows["zero-pending"]["comment_recovery_parked_at"] is None


def test_body_capture_commits_when_comment_scan_is_unusable(backend):
    backend.upsert_sa_articles_meta([_article("body-only")])
    result = backend.save_article_with_comments(
        "body-only", "Provider body", [], provider_comments_count=9
    )
    article = backend.get_sa_article_with_comments("body-only")
    assert result["ok"] is True
    assert result["comment_scan_usable"] is False
    assert article["body_markdown"] == "Provider body"
    assert article["detail_fetched_at"] is not None
    assert article["comments_fetched_at"] is None
    assert article["provider_comments_count_at_last_scan"] is None


@pytest.mark.parametrize("provider_count", [0, 3])
@pytest.mark.parametrize("body", [False, True])
def test_unresolved_controls_preserve_comments_and_checkpoint(backend, provider_count, body):
    backend.upsert_sa_articles_meta([_article("a1")])
    backend.save_article_with_comments("a1", "Old body", _comments(), provider_comments_count=2)
    before = backend.get_sa_article_with_comments("a1")
    truncated = [dict(_comments()[0], comment_text="Great")]
    kwargs = dict(provider_comments_count=provider_count, comment_scan_stop_reason="controls_unresolved")
    result = (backend.save_article_with_comments("a1", "New body", truncated, **kwargs)
              if body else backend.update_article_comments("a1", truncated, **kwargs))
    after = backend.get_sa_article_with_comments("a1")
    assert result["comment_scan_usable"] is False
    assert result["net_new_comments"] == 0
    assert after["comments"] == before["comments"]
    for key in ("comments_fetched_at", "provider_comments_count_at_last_scan", "comment_recovery_state"):
        assert after[key] == before[key]
    assert after["body_markdown"] == ("New body" if body else "Old body")


@pytest.mark.parametrize("body", [False, True])
def test_unresolved_scan_does_not_run_duplicate_cleanup(backend, body):
    backend.upsert_sa_articles_meta([_article("a1")])
    conn = backend._sa_conn()
    try:
        for row_id, date in [(101, None), (102, T1)]:
            conn.execute("INSERT INTO sa_article_comments (id,article_id,comment_id,commenter,comment_text,comment_date,fetched_at) VALUES (?,'a1',?,'alice','same text',?,?)",
                         (row_id,str(row_id),date,T1))
        conn.execute("INSERT INTO sa_comment_signals (comment_row_id,article_id,comment_id,high_value_score,rule_set_version,extracted_at) VALUES (101,'a1','101',1,'test',?)",(T1,))
        conn.commit()
        before = [tuple(row) for row in conn.execute("SELECT * FROM sa_article_comments ORDER BY id")]
        signals = [tuple(row) for row in conn.execute("SELECT * FROM sa_comment_signals")]
        kwargs = dict(comment_scan_stop_reason="controls_unresolved")
        if body:
            backend.save_article_with_comments("a1","valid body",[],**kwargs)
        else:
            backend.update_article_comments("a1",[],**kwargs)
        assert [tuple(row) for row in conn.execute("SELECT * FROM sa_article_comments ORDER BY id")] == before
        assert [tuple(row) for row in conn.execute("SELECT * FROM sa_comment_signals")] == signals
    finally:
        conn.close()


def test_first_comment_scan_establishes_baseline_without_pending_recovery(backend):
    backend.upsert_sa_articles_meta([_article("first")])
    result = backend.update_article_comments(
        "first",
        [_comment("first-c1")],
        provider_comments_count=1,
        comment_scan_mode="quick",
    )
    row = backend.query_sa_articles()[0]
    assert result["comment_scan_usable"] is True
    assert row["comment_recovery_state"] == "repaired"
    assert row["comment_recovery_baseline_max_row_id"] is None


def test_recovery_watermark_is_pre_upsert_and_new_generation_cannot_self_repair(backend):
    backend.upsert_sa_articles_meta([_article("gap")])
    backend.update_article_comments(
        "gap", [_comment("old")],
        provider_comments_count=1, comment_scan_mode="quick",
    )
    raised = backend.update_article_comments(
        "gap", [_comment("new")],
        provider_comments_count=2, comment_scan_mode="quick",
    )
    with backend._sa_read() as conn:
        ids = {
            row["comment_id"]: row["id"]
            for row in conn.execute(
                "SELECT id, comment_id FROM sa_article_comments "
                "WHERE article_id='gap'"
            )
        }
    row = next(a for a in backend.query_sa_articles() if a["article_id"] == "gap")
    assert raised["comment_recovery_state"] == "pending"
    assert row["comment_recovery_baseline_max_row_id"] == ids["old"]
    assert ids["new"] > row["comment_recovery_baseline_max_row_id"]

    repeated = backend.update_article_comments(
        "gap", [_comment("new")],
        provider_comments_count=2, comment_scan_mode="full",
    )
    assert repeated["comment_recovery_state"] == "pending"
    assert repeated["comment_scan_baseline_overlap_count"] == 0


def test_any_mode_overlap_repairs_pending_recovery(backend):
    for mode in ("quick", "full", "backfill"):
        article_id = f"repair-{mode}"
        backend.upsert_sa_articles_meta([_article(article_id)])
        backend.update_article_comments(
            article_id, [_comment(f"{mode}-old")],
            provider_comments_count=1, comment_scan_mode="quick",
        )
        backend.update_article_comments(
            article_id, [_comment(f"{mode}-new")],
            provider_comments_count=2, comment_scan_mode="quick",
        )
        if mode == "quick":
            for _ in range(2):
                backend.update_article_comments(
                    article_id, [_comment(f"{mode}-new")],
                    provider_comments_count=2, comment_scan_mode="full",
                )
        repaired = backend.update_article_comments(
            article_id, [_comment(f"{mode}-new"), _comment(f"{mode}-old")],
            provider_comments_count=2, comment_scan_mode=mode,
        )
        assert repaired["comment_recovery_state"] == "repaired"
        assert repaired["comment_scan_baseline_overlap_count"] == 1
        assert repaired["comment_recovery_parked"] is False


def test_unusable_scan_freezes_comment_recovery_state(backend):
    backend.upsert_sa_articles_meta([_article("frozen")])
    backend.update_article_comments(
        "frozen", [_comment("frozen-old")],
        provider_comments_count=1, comment_scan_mode="quick",
    )
    backend.update_article_comments(
        "frozen", [_comment("frozen-new")],
        provider_comments_count=2, comment_scan_mode="quick",
    )
    before = next(a for a in backend.query_sa_articles() if a["article_id"] == "frozen")
    result = backend.update_article_comments(
        "frozen", [], provider_comments_count=3,
        comment_scan_mode="backfill", comment_scan_stop_reason="stable_bottom",
        comment_scan_stable_bottom_rounds=5,
    )
    after = next(a for a in backend.query_sa_articles() if a["article_id"] == "frozen")
    assert result["comment_scan_usable"] is False
    for key in (
        "comments_fetched_at", "provider_comments_count_at_last_scan",
        "comment_recovery_state", "comment_recovery_started_at",
        "comment_recovery_baseline_max_row_id",
        "comment_recovery_full_miss_count", "comment_recovery_parked_at",
        "comment_recovery_last_terminal_at",
        "comment_recovery_last_terminal_reason",
    ):
        assert after[key] == before[key]


def test_two_usable_full_misses_park_without_terminalizing(backend):
    backend.upsert_sa_articles_meta([_article("park")])
    backend.update_article_comments(
        "park", [_comment("park-old")],
        provider_comments_count=1, comment_scan_mode="quick",
    )
    backend.update_article_comments(
        "park", [_comment("park-new")],
        provider_comments_count=2, comment_scan_mode="quick",
    )
    raised_row = next(
        a for a in backend.query_sa_articles() if a["article_id"] == "park"
    )
    frozen_watermark = raised_row["comment_recovery_baseline_max_row_id"]
    frozen_started_at = raised_row["comment_recovery_started_at"]
    assert frozen_watermark is not None
    assert frozen_started_at is not None

    first = backend.update_article_comments(
        "park", [_comment("park-new")],
        provider_comments_count=2, comment_scan_mode="full",
    )
    second = backend.update_article_comments(
        "park", [_comment("park-new")],
        provider_comments_count=2, comment_scan_mode="full",
    )
    assert first["comment_recovery_full_miss_count"] == 1
    assert first["comment_recovery_parked"] is False
    assert second["comment_recovery_full_miss_count"] == 2
    assert second["comment_recovery_parked"] is True
    assert second["comment_recovery_state"] == "pending"

    quick = backend.update_article_comments(
        "park", [_comment("park-new"), _comment("park-latest")],
        provider_comments_count=3, comment_scan_mode="quick",
    )
    assert quick["net_new_comments"] == 1
    assert quick["comment_recovery_state"] == "pending"
    assert quick["comment_recovery_full_miss_count"] == 2
    assert quick["comment_recovery_parked"] is True
    after_quick = next(
        a for a in backend.query_sa_articles() if a["article_id"] == "park"
    )
    assert after_quick["comment_recovery_baseline_max_row_id"] == frozen_watermark
    assert after_quick["comment_recovery_started_at"] == frozen_started_at


def test_backfill_terminal_requires_five_stable_bottom_rounds(backend):
    backend.upsert_sa_articles_meta([_article("terminal")])
    backend.update_article_comments(
        "terminal", [_comment("terminal-old")],
        provider_comments_count=1, comment_scan_mode="quick",
    )
    backend.update_article_comments(
        "terminal", [_comment("terminal-new")],
        provider_comments_count=2, comment_scan_mode="quick",
    )
    for reason, rounds in (("timeout", 5), ("stable_bottom", 4)):
        result = backend.update_article_comments(
            "terminal", [_comment("terminal-new")],
            provider_comments_count=2, comment_scan_mode="backfill",
            comment_scan_stop_reason=reason,
            comment_scan_stable_bottom_rounds=rounds,
        )
        assert result["comment_recovery_state"] == "pending"
    result = backend.update_article_comments(
        "terminal", [_comment("terminal-new")],
        provider_comments_count=2, comment_scan_mode="backfill",
        comment_scan_stop_reason="stable_bottom",
        comment_scan_stable_bottom_rounds=5,
    )
    assert result["comment_recovery_state"] == "unreachable_terminal"
    assert result["comment_recovery_last_terminal_reason"] == "provider_bottom_unbridged"


def test_terminal_reanchors_future_epoch_and_preserves_audit(backend):
    backend.upsert_sa_articles_meta([_article("epoch")])
    backend.update_article_comments(
        "epoch", [_comment("epoch-old")],
        provider_comments_count=1, comment_scan_mode="quick",
    )
    backend.update_article_comments(
        "epoch", [_comment("epoch-new")],
        provider_comments_count=2, comment_scan_mode="quick",
    )
    terminal = backend.update_article_comments(
        "epoch", [_comment("epoch-new")],
        provider_comments_count=2, comment_scan_mode="backfill",
        comment_scan_stop_reason="stable_bottom",
        comment_scan_stable_bottom_rounds=5,
    )
    terminal_at = terminal["comment_recovery_last_terminal_at"]
    incidental = backend.update_article_comments(
        "epoch", [_comment("epoch-old"), _comment("epoch-new")],
        provider_comments_count=2, comment_scan_mode="backfill",
    )
    assert incidental["comment_recovery_state"] == "unreachable_terminal"
    assert incidental["comment_recovery_last_terminal_at"] == terminal_at

    current = backend.update_article_comments(
        "epoch", [_comment("epoch-new"), _comment("epoch-latest")],
        provider_comments_count=3, comment_scan_mode="quick",
    )
    assert current["comment_recovery_state"] == "repaired"
    assert current["comment_recovery_last_terminal_at"] == terminal_at
    assert current["comment_recovery_last_terminal_reason"] == "provider_bottom_unbridged"


def test_comment_dedupe_cascade_leaves_no_orphan_signals(backend):
    backend.upsert_sa_articles_meta([_article("a1")])
    # Seed a null-date duplicate, its dated twin, a child pointing at the dupe, and
    # a signal row on the dupe (signal WRITES are the paused job — direct SQL here).
    conn = scs.connect(backend._sa_db)
    now = scs.now_ts()
    conn.execute(
        "INSERT INTO sa_article_comments (id, article_id, comment_id, commenter, "
        "comment_text, upvotes, comment_date, fetched_at) "
        "VALUES (101, 'a1', 'dup', 'alice', 'same text', 0, NULL, ?)", (now,))
    conn.execute(
        "INSERT INTO sa_article_comments (id, article_id, comment_id, commenter, "
        "comment_text, upvotes, comment_date, fetched_at) "
        "VALUES (102, 'a1', 'keep', 'alice', 'same text', 2, '2026-06-02T10:00:00+00:00', ?)",
        (now,))
    conn.execute(
        "INSERT INTO sa_article_comments (id, article_id, comment_id, commenter, "
        "comment_text, upvotes, comment_date, fetched_at) "
        "VALUES (103, 'a1', 'child', 'carol', 'reply', 0, '2026-06-02T12:00:00+00:00', ?)",
        (now,))
    conn.execute("UPDATE sa_article_comments SET parent_comment_id = 'dup' WHERE id = 103")
    conn.execute(
        "INSERT INTO sa_comment_signals (comment_row_id, article_id, comment_id, "
        "keyword_buckets, high_value_score, needs_verification, rule_set_version, "
        "extracted_at) VALUES (101, 'a1', 'dup', '{}', 1.0, 0, 'v1', ?)", (now,))
    conn.execute("INSERT INTO sa_signal_ticker_mentions VALUES (101, 'NVDA')")
    seed_utc_comment_events(conn)
    conn.commit()
    conn.close()

    backend.save_article_with_comments("a1", "body", [])

    # Acquisition must not run destructive maintenance or cascade signals.
    before_cleanup = backend.get_sa_article_with_comments("a1")
    assert {c["comment_id"] for c in before_cleanup["comments"]} == {"dup", "keep", "child"}
    with scs.connect(backend._sa_db) as check:
        assert check.execute("SELECT COUNT(*) FROM sa_comment_signals").fetchone()[0] == 1
        assert check.execute("SELECT COUNT(*) FROM sa_signal_ticker_mentions").fetchone()[0] == 1
    backend.cleanup_mixed_null_date_comment_duplicates()

    art = backend.get_sa_article_with_comments("a1")
    by_id = {c["comment_id"]: c for c in art["comments"]}
    assert set(by_id) == {"keep", "child"}                   # 'dup' deleted
    assert by_id["child"]["parent_comment_id"] == "keep"     # re-parented to canonical

    check = scs.connect(backend._sa_db)
    assert check.execute("SELECT COUNT(*) FROM sa_comment_signals").fetchone()[0] == 0
    assert check.execute("SELECT COUNT(*) FROM sa_signal_ticker_mentions").fetchone()[0] == 0
    assert check.execute("PRAGMA foreign_key_check").fetchall() == []
    check.close()


def test_cleanup_mixed_null_date_comment_duplicates(backend):
    backend.upsert_sa_articles_meta([_article("a1")])
    conn = scs.connect(backend._sa_db)
    now = scs.now_ts()
    for cid, cdate in (("x1", None), ("x2", "2026-06-02T10:00:00+00:00")):
        conn.execute(
            "INSERT INTO sa_article_comments (article_id, comment_id, commenter, "
            "comment_text, upvotes, comment_date, fetched_at) "
            "VALUES ('a1', ?, 'dave', 'duplicated body', 0, ?, ?)", (cid, cdate, now))
    seed_utc_comment_events(conn)
    conn.commit()
    conn.close()

    out = backend.cleanup_mixed_null_date_comment_duplicates()
    assert out == {"groups_processed": 1, "comments_deleted": 1,
                   "parent_links_repointed": 0}
    art = backend.get_sa_article_with_comments("a1")
    assert [c["comment_id"] for c in art["comments"]] == ["x2"]  # dated row kept


def test_sanitize_corrupted_comments_counts(backend):
    backend.upsert_sa_articles_meta([
        _article("a1", ticker="X", published_date="2025-04-01",
                 article_type="news", comments_count=202542, raw_data=None),
        _article("a2", ticker="Y", published_date="2025-04-01",
                 article_type="news", comments_count=250, raw_data=None),
    ])
    assert backend.sanitize_corrupted_sa_comments_counts() == 1
    arts = {a["article_id"]: a for a in backend.query_sa_articles(limit=10)}
    assert arts["a1"]["comments_count"] == 42                # '2025' year prefix stripped
    assert arts["a2"]["comments_count"] == 250               # sane value untouched


def test_audit_unresolved_symbols_exact_and_like_fallback(backend):
    # Historical node name retained for collection accounting. The compatibility
    # audit is now a read-only alias for event-scoped review; it never performs
    # the retired exact/prefix/full-text mutation.
    backend.apply_sa_refresh("current", [
        _pick("NVDA", picked="2026-06-01"),
        _pick("TSM", picked="2026-06-01"),
        _pick("ZZZQ", picked="2026-06-01"),
    ], T1, T1)
    backend.upsert_sa_articles_meta([
        _article("a1"),                                       # ticker NVDA, analysis
        _article("a2", title="Why TSM wins the foundry war", ticker=None,
                 published_date="2026-06-03"),
    ])
    backend.save_article_with_comments("a1", "NVDA body", [])
    backend.save_article_with_comments("a2", "TSM thesis body", [])

    conn = scs.connect(backend._sa_db)
    before = [tuple(row) for row in conn.execute(
        "SELECT id, canonical_article_id, detail_report FROM sa_alpha_picks ORDER BY id"
    )]
    conn.close()

    out = backend.audit_unresolved_symbols()
    assert out["unresolved_symbols"] == ["NVDA", "TSM", "ZZZQ"]
    assert out["resolved_by_fulltext"] == 0
    assert out["review_queue"]["total"] == 3
    conn = scs.connect(backend._sa_db)
    after = [tuple(row) for row in conn.execute(
        "SELECT id, canonical_article_id, detail_report FROM sa_alpha_picks ORDER BY id"
    )]
    conn.close()
    assert after == before


# --- (9) honest local empty results -------------------------------------------------


def test_empty_results_are_honest_local_results(backend):
    scs.connect(backend._sa_db).close()  # create the (empty) schema

    assert backend.query_sa_picks() == []
    assert backend.query_sa_picks(portfolio_status="current", symbol="AAPL") == []
    assert backend.get_sa_pick_detail("AAPL") is None
    assert backend.get_sa_refresh_meta() == {}
    assert backend.query_sa_market_news() == []
    assert backend.query_sa_market_news(ticker="AAPL", keyword="anything") == []
    assert backend.query_sa_market_news_recent_ids() == []
    assert backend.query_sa_market_news_need_detail() == []
    assert backend.query_sa_articles() == []
    assert backend.get_sa_article_with_comments("missing") is None
    assert backend.audit_unresolved_symbols() == {
        "unresolved_symbols": [],
        "resolved_by_fulltext": 0,
        "review_queue": {"events": [], "total": 0},
    }
    assert backend.invalidate_dirty_sa_market_news_detail() == 0
    assert backend.sanitize_corrupted_sa_comments_counts() == 0
    assert backend.cleanup_mixed_null_date_comment_duplicates() == {
        "groups_processed": 0, "comments_deleted": 0, "parent_links_repointed": 0}
