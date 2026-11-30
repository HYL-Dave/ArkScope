"""Every temporal consumer reads event evidence, never the identity clock."""

from datetime import datetime, timedelta, timezone
import sqlite3

import pytest

from src import sa_capture_store as store
from src.sa.article_reader import read_article
from src.sa.comment_signals import RULE_SET_VERSION
from src.tools.backends.sa_capture_backend import SACaptureBackend
from src.tools.sa_tools import _focus_local, _query_high_value_comments_local
from src.tools.sa_digest_tools import _query_comments_local, _normalize_comment_row


@pytest.fixture
def retained(tmp_path):
    path = str(tmp_path / "sa.db")
    now = datetime.now(timezone.utc)
    rows = [
        ("new", now - timedelta(days=2), "legacy_et_v1", "2001-01-01T00:00:00+00:00"),
        ("old", now - timedelta(days=80), "dom_absolute_et_v1", now.isoformat()),
        ("unknown", None, "unknown_dst_fold", now.isoformat()),
    ]
    with store.connect(path) as conn:
        conn.execute("INSERT INTO sa_articles(article_id,url,title,body_markdown) VALUES ('a','https://seekingalpha.com/article/1-test','Title',?)", ("Article text. " * 500,))
        for cid, event, source, identity in rows:
            conn.execute("INSERT INTO sa_article_comments(article_id,comment_id,commenter,comment_text,comment_date,comment_event_at,comment_event_source) VALUES ('a',?,'Reader','NVDA earnings',?,?,?)",
                         (cid, identity, event.isoformat(timespec="microseconds") if event else None, source))
            rid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute("INSERT INTO sa_comment_signals(comment_row_id,article_id,comment_id,high_value_score,keyword_buckets,rule_set_version,extracted_at) VALUES (?,'a',?,5,'{}',?,?)", (rid, cid, RULE_SET_VERSION, now.isoformat()))
            conn.execute("INSERT INTO sa_signal_ticker_mentions VALUES (?,'NVDA')", (rid,))
    return path, {cid: event.isoformat(timespec="microseconds") if event else None for cid, event, _, _ in rows}


def forbid_identity_clock(monkeypatch):
    original = sqlite3.connect
    def connect(*args, **kwargs):
        conn = original(*args, **kwargs)
        def authorize(action, table, column, database, source):
            if action == sqlite3.SQLITE_READ and table == "sa_article_comments" and column == "comment_date":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        conn.set_authorizer(authorize)
        return conn
    monkeypatch.setattr(sqlite3, "connect", connect)


@pytest.mark.parametrize("reader", ["article", "backend", "high_value", "focus", "digest"])
def test_all_readers_ignore_identity_clock_and_preserve_source(retained, monkeypatch, reader):
    path, events = retained
    forbid_identity_clock(monkeypatch)
    if reader == "article":
        result = read_article(path, "a", comment_limit=3)
        assert result["status"] == "ok", result
        rows = result["comments"]
    elif reader == "backend":
        backend = object.__new__(SACaptureBackend)
        backend._sa_db = path
        rows = backend.get_sa_article_with_comments("a")["comments"]
    elif reader == "high_value":
        rows, _ = _query_high_value_comments_local(path, window_days=14, min_score=0, rule_set_version=RULE_SET_VERSION, ticker=None, limit=10)
    elif reader == "focus":
        result = _focus_local(path, window_days=14, min_score=0, rule_set_version=RULE_SET_VERSION, limit=10)
        assert result["comment_count"] == 1
        rows = result["top_tickers"][0]["samples"]
    else:
        raw, _ = _query_comments_local(path, "NVDA", 14, 0, 10, RULE_SET_VERSION)
        rows = [_normalize_comment_row(row) for row in raw]
    if reader in {"article", "backend"}:
        assert [row["comment_id"] for row in rows] == ["old", "new", "unknown"]
        assert rows[-1]["comment_date"] is None
        assert rows[-1]["comment_time_reason"] == "dst_fold"
    else:
        assert [row["comment_id"] for row in rows] == ["new"]
    for row in rows:
        assert row["comment_date"] == events[row["comment_id"]]
        assert row["comment_time_source"]
        assert "legacy_comment_date" not in row


@pytest.mark.parametrize("days, expected", [(14, {"new"}), (90, {"new", "old"})])
def test_estimated_events_participate_in_windows_without_quality_exclusion(retained, days, expected):
    path, _ = retained
    rows, _ = _query_high_value_comments_local(path, window_days=days, min_score=0, rule_set_version=RULE_SET_VERSION, ticker=None, limit=10)
    assert {row["comment_id"] for row in rows} == expected


@pytest.mark.parametrize("field,value,changed", [
    ("comment_event_raw", "Oct 11, 2026, 4:00 PM", False),
    ("comment_event_observed_at", "2026-10-14T00:00:00Z", False),
    ("comment_event_browser_timezone", "UTC", False),
    ("comment_event_at", "2026-10-10T00:00:00.000000+00:00", True),
    ("comment_event_source", "dom_absolute_et_v1", True),
])
def test_snapshot_tracks_semantics_not_time_observation(retained, field, value, changed):
    path, _ = retained
    first = read_article(path, "a", comment_limit=1)
    assert first["status"] == "ok", first
    with store.connect(path) as conn:
        conn.execute(f"UPDATE sa_article_comments SET {field}=? WHERE comment_id='new'", (value,))
    page = read_article(path, "a", comment_limit=1, comment_offset=1, snapshot_id=first["snapshot_id"])
    assert (page.get("error_code") == "sa_article_snapshot_changed") is changed
    if not changed:
        assert page["status"] == "ok", page
        assert page["snapshot_id"] == first["snapshot_id"]


def test_new_only_readers_do_not_silently_launch_over_unconverted_history(retained, monkeypatch):
    path, _ = retained
    with store.connect(path) as conn:
        conn.execute("UPDATE sa_article_comments SET comment_event_source=NULL,comment_event_at=NULL")
    result = read_article(path, "a")
    assert result["error_code"] == "sa_comment_time_conversion_required", result
    with pytest.raises(Exception, match="sa_comment_time_conversion_required"):
        _query_high_value_comments_local(path, window_days=90, min_score=0, rule_set_version=RULE_SET_VERSION, ticker=None, limit=10)
    from types import SimpleNamespace
    from src.tools import sa_tools
    monkeypatch.setattr(sa_tools, "_is_sa_enabled", lambda: True)
    result = sa_tools.get_sa_comment_focus(SimpleNamespace(_backend=SimpleNamespace(_sa_db=path)))
    assert result["error_code"] == "sa_comment_time_conversion_required"


def test_default_body_page_and_envelope_are_preserved(retained):
    import json
    path, _ = retained
    result = read_article(path, "a")
    assert result["status"] == "ok", result
    assert len(result["body_markdown"]) == 2000
    assert len(json.dumps(result, ensure_ascii=False)) <= 8000


@pytest.mark.parametrize("article_present", [False, True])
def test_evidence_packet_keeps_unconverted_comment_error(retained, monkeypatch, article_present):
    from types import SimpleNamespace
    from tests.test_evidence_packet import _FakeDAL, _FUNDAMENTALS, _CONSENSUS
    from src.evidence_packet import gather_evidence
    from src.tools import sa_digest_tools as digest
    path, _ = retained
    with store.connect(path) as conn:
        conn.execute("UPDATE sa_article_comments SET comment_event_source=NULL,comment_event_at=NULL")
    monkeypatch.setattr(digest, "_is_sa_enabled", lambda: True)
    monkeypatch.setattr(digest, "_query_articles", lambda *args: [{"title": "Retained article"}] if article_present else [])
    monkeypatch.setattr(digest, "_query_news", lambda *args: [])
    monkeypatch.setattr("src.tools.analysis_tools.get_fundamentals_analysis", lambda *args, **kwargs: _FUNDAMENTALS)
    monkeypatch.setattr("src.tools.analyst_tools.get_analyst_consensus", lambda *args: _CONSENSUS)
    dal = _FakeDAL([], [])
    dal._backend = SimpleNamespace(_sa_db=path)
    packet = gather_evidence(dal, "NVDA", sa_enabled=True, now_iso=datetime.now(timezone.utc).isoformat())
    coverage = next(item.data for item in packet.items if item.source == "coverage")
    assert "sa_comment_time_conversion_required" in coverage["errors"].get("sa", "")
    assert ("sa" in coverage["present"]) is article_present
    if article_present:
        item = next(item for item in packet.items if item.source == "sa_digest")
        assert item.data["recent_articles"]
        assert "sa_comment_time_conversion_required" in str(item.data["data_quality"]["errors"])


@pytest.mark.parametrize("limit", [3, 5])
def test_digest_ties_are_ordered_before_article_and_kind_caps(retained, limit):
    path, _ = retained
    instant = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(timespec="microseconds")
    with store.connect(path) as conn:
        conn.execute("DELETE FROM sa_article_comments")
        conn.execute("INSERT INTO sa_articles(article_id,url,title) VALUES ('b','https://seekingalpha.com/article/2','Title')")
        for article in ("a", "b"):
            for number in range(1, 6):
                cid = article + str(number)
                conn.execute("INSERT INTO sa_article_comments(article_id,comment_id,commenter,comment_text,comment_event_at,comment_event_source) VALUES (?,?,'Reader','NVDA',?,'legacy_et_v1')", (article, cid, instant))
                rid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
                conn.execute("INSERT INTO sa_comment_signals(comment_row_id,article_id,comment_id,high_value_score,rule_set_version,extracted_at) VALUES (?,?,?,5,?,?)", (rid, article, cid, RULE_SET_VERSION, instant))
                conn.execute("INSERT INTO sa_signal_ticker_mentions VALUES (?,'NVDA')", (rid,))
    rows, _ = _query_comments_local(path, "NVDA", 14, 0, limit, RULE_SET_VERSION)
    assert [row["comment_id"] for row in rows] == ["b5", "b4", "b3", "a5", "a4"][:limit]


@pytest.mark.parametrize("reader", ["high_value", "focus", "digest"])
def test_window_boundary_keeps_event_microseconds(retained, monkeypatch, reader):
    from src.tools import sa_tools, sa_digest_tools
    path, _ = retained
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 10, 13, 12, 0, 0, 500000, tzinfo=timezone.utc)
    monkeypatch.setattr(sa_tools, "datetime", Frozen)
    monkeypatch.setattr(sa_digest_tools, "datetime", Frozen)
    cutoff = Frozen.now() - timedelta(days=14)
    with store.connect(path) as conn:
        for cid, micros in (("new", -1), ("old", 0), ("unknown", 1)):
            conn.execute("UPDATE sa_article_comments SET comment_event_at=?,comment_event_source='legacy_et_v1' WHERE comment_id=?", ((cutoff + timedelta(microseconds=micros)).isoformat(timespec="microseconds"), cid))
    if reader == "high_value":
        rows, _ = _query_high_value_comments_local(path, window_days=14, min_score=0, rule_set_version=RULE_SET_VERSION, ticker=None, limit=10)
    elif reader == "focus":
        focus = _focus_local(path, window_days=14, min_score=0, rule_set_version=RULE_SET_VERSION, limit=10)
        assert focus["comment_count"] == 2
        rows = focus["top_tickers"][0]["samples"]
    else:
        rows, _ = _query_comments_local(path, "NVDA", 14, 0, 10, RULE_SET_VERSION)
    assert {row["comment_id"] for row in rows} == {"old", "unknown"}
