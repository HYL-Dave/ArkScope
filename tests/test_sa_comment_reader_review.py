"""Read-side review regressions on synthetic retained stores only."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from src import sa_capture_store as store
from src.sa.article_reader import read_article
from src.sa.comment_retention import assert_event_cutover_ready
from src.tools import sa_tools, sa_digest_tools
from tests.test_sa_comment_time_readers import retained, forbid_identity_clock


def test_cutover_probe_does_not_scan_converted_history(retained):
    path, _ = retained
    with store.connect(path) as conn:
        conn.executemany(
            "INSERT INTO sa_article_comments(article_id,comment_id,comment_text,"
            "comment_event_at,comment_event_source) VALUES ('a',?,'text',"
            "'2026-10-01T00:00:00.000000+00:00','legacy_et_v1')",
            [(str(i),) for i in range(5000)],
        )
        conn.commit()
        conn.execute("PRAGMA query_only=ON")
        statements = []
        conn.set_trace_callback(statements.append)
        # A full scan exceeds this VM budget regardless of machine load.
        conn.set_progress_handler(lambda: 1, 2500)
        assert_event_cutover_ready(conn)
        conn.set_progress_handler(None, 0)
        conn.set_trace_callback(None)
        queries = [s for s in statements if s.lstrip().upper().startswith("SELECT")]
        assert len(queries) == 1
        plan = conn.execute("EXPLAIN QUERY PLAN " + queries[0]).fetchall()
        assert any("SEARCH" in row[3] and "idx_sa_comments_event" in row[3] for row in plan)
        assert not conn.in_transaction


@pytest.mark.parametrize("archive,published,age,reason", [
    ("cold", "2026-10-01", 0, "sa_article_comments_archived"),
    (None, "2001-01-01", 60, "sa_article_comments_age_excluded"),
    (None, None, 60, "sa_article_comments_age_unknown"),
    (None, "2099-01-01", 60, "sa_article_comments_age_future"),
    (None, "2001-01-01", 0, None),
])
def test_article_coverage_explains_policy_exclusions(retained, monkeypatch, archive, published, age, reason):
    from src.sa.article_acquisition_settings import ArticleAcquisitionSettings
    path, _ = retained
    monkeypatch.setattr("src.sa.article_acquisition_settings.load_article_settings",
                        lambda *args: ArticleAcquisitionSettings(comment_max_article_age_days=age))
    with store.connect(path) as conn:
        conn.execute("UPDATE sa_articles SET comment_archive_id=?,published_date=?,comments_count=50",
                     (archive, published))
        if archive:
            conn.execute("DELETE FROM sa_article_comments")
    forbid_identity_clock(monkeypatch)
    result = read_article(path, "a")
    assert result["status"] == "ok", result
    coverage = result["coverage"]["comments"]
    assert coverage["status"] == "partial" and coverage["complete"] is None
    assert "provider_count_exceeds_stored" in coverage["gap_reasons"]
    assert coverage["acquisition_exclusion"] == reason
    assert not any(r.startswith("sa_article_comments_") for r in coverage["gap_reasons"])


@pytest.mark.parametrize("archive,age,reason", [
    (None, 0, None),
    (None, 60, "sa_article_comments_age_excluded"),
    ("cold", 60, "sa_article_comments_archived"),
])
@pytest.mark.parametrize("keep_comments,provider_count,fetched,status,gaps", [
    (True, 3, True, "captured", []),
    (False, 0, True, "observed_empty", []),
    (True, 50, True, "partial", ["provider_count_exceeds_stored"]),
    (False, 50, True, "partial", ["provider_count_exceeds_stored"]),
    (False, 0, False, "not_captured", ["comment_scan_time_unknown"]),
    (False, None, True, "unknown", []),
])
def test_policy_exclusion_does_not_change_observed_coverage(
    retained, archive, age, reason, keep_comments, provider_count, fetched, status, gaps,
):
    from src.sa.article_acquisition_settings import ArticleAcquisitionSettings
    path, _ = retained
    with store.connect(path) as conn:
        conn.execute("UPDATE sa_articles SET comment_archive_id=?,published_date='2001-01-01',"
                     "comment_recovery_state='repaired',comments_count=?,"
                     "provider_comments_count_at_last_scan=?,comments_fetched_at=?",
                     (archive, provider_count, provider_count, "2026-10-14T00:00:00Z" if fetched else None))
        if not keep_comments:
            conn.execute("DELETE FROM sa_article_comments")
    result = read_article(path, "a", comment_settings=ArticleAcquisitionSettings(comment_max_article_age_days=age))
    assert result["status"] == "ok", result
    coverage = result["coverage"]["comments"]
    assert coverage["status"] == status
    assert coverage["gap_reasons"] == gaps
    assert coverage["acquisition_exclusion"] == reason
    assert coverage["complete"] is None


@pytest.mark.parametrize("reader,ticker,expected", [
    ("high_value", None, 5), ("high_value", "NVDA", 3), ("focus", None, 5),
    ("digest", "NVDA", 4), ("digest", "MSFT", 1),
])
@pytest.mark.parametrize("min_score", [0, 10])
def test_window_unknown_count_is_scoped_uncapped_and_not_silently_lost(
    retained, monkeypatch, reader, ticker, expected, min_score,
):
    path, _ = retained
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 10, 14, 12, tzinfo=timezone.utc)
    monkeypatch.setattr(sa_tools, "datetime", Frozen)
    monkeypatch.setattr(sa_digest_tools, "datetime", Frozen)
    monkeypatch.setattr(sa_tools, "_is_sa_enabled", lambda: True)
    monkeypatch.setattr(sa_digest_tools, "_is_sa_enabled", lambda: True)
    now = Frozen.now()
    with store.connect(path) as conn:
        conn.execute("UPDATE sa_article_comments SET fetched_at=?", (now.isoformat(),))
        cases = [
            ("at_start", now - timedelta(days=14), "NVDA", "NVDA"),
            ("candidate_only", now - timedelta(days=2), None, "NVDA"),
            ("other_ticker", now - timedelta(days=1), "MSFT", None),
            ("with_offset", "2026-09-30T08:00:00-04:00", "NVDA", None),
            ("too_old", now - timedelta(days=14, seconds=1), "NVDA", None),
            ("future", now + timedelta(seconds=1), "NVDA", None),
            ("no_first_seen", None, "NVDA", None),
        ]
        for cid, fetched, universe, candidate in cases:
            conn.execute("INSERT INTO sa_article_comments(article_id,comment_id,comment_text,"
                         "fetched_at,comment_event_source) VALUES ('a',?,'NVDA',?,'unknown_shape')",
                         (cid, fetched.isoformat() if isinstance(fetched, datetime) else fetched))
            rid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute("INSERT INTO sa_comment_signals(comment_row_id,article_id,comment_id,"
                         "high_value_score,rule_set_version,extracted_at) VALUES (?,'a',?,0,'old',?)",
                         (rid, cid, now.isoformat()))
            for kind, symbol in (("ticker", universe), ("candidate", candidate)):
                if symbol:
                    conn.execute(f"INSERT INTO sa_signal_{kind}_mentions VALUES (?,?)", (rid, symbol))
    forbid_identity_clock(monkeypatch)
    dal = SimpleNamespace(_backend=SimpleNamespace(_sa_db=path))
    if reader == "high_value":
        result = sa_tools.list_high_value_comments(dal, window_days=14, ticker=ticker, min_score=min_score, limit=1)
    elif reader == "focus":
        result = sa_tools.get_sa_comment_focus(dal, window_days=14, min_score=min_score, limit=1)
    else:
        result = sa_digest_tools.get_sa_digest(dal, ticker, days=14, min_comment_score=min_score, max_comments=1)
    assert not result.get("error"), result
    quality = result.get("data_quality", {})
    assert not quality.get("errors"), result
    assert quality.get("unknown_event_time_in_fetched_window") == expected, result


@pytest.mark.parametrize("reader", ["high_value", "focus", "digest"])
def test_window_unknown_count_explicitly_reports_zero(retained, monkeypatch, reader):
    path, _ = retained
    monkeypatch.setattr(sa_tools, "_is_sa_enabled", lambda: True)
    monkeypatch.setattr(sa_digest_tools, "_is_sa_enabled", lambda: True)
    dal = SimpleNamespace(_backend=SimpleNamespace(_sa_db=path))
    if reader == "high_value":
        result = sa_tools.list_high_value_comments(dal)
    elif reader == "focus":
        result = sa_tools.get_sa_comment_focus(dal)
    else:
        result = sa_digest_tools.get_sa_digest(dal, "NVDA")
    assert result.get("data_quality", {}).get("unknown_event_time_in_fetched_window") == 0, result


def test_digest_query_failure_reports_unknown_count_as_null(retained, monkeypatch):
    path, _ = retained
    monkeypatch.setattr(sa_digest_tools, "_is_sa_enabled", lambda: True)
    with store.connect(path) as conn:
        conn.execute("DROP TABLE sa_comment_signals")
    result = sa_digest_tools.get_sa_digest(SimpleNamespace(_backend=SimpleNamespace(_sa_db=path)), "NVDA")
    quality = result["data_quality"]
    assert any(error.startswith("comments: query failed (") and "sa_comment_signals" in error
               for error in quality["errors"])
    assert quality["unknown_event_time_in_fetched_window"] is None


def test_article_policy_uses_supplied_profile_and_invalidates_changed_coverage(retained, monkeypatch, tmp_path):
    from src.sa.article_acquisition_settings import ARTICLE_SETTINGS_KEY
    from src.profile_state import ProfileStateStore
    path, _ = retained
    base = tmp_path / "specific-profile"
    records = ProfileStateStore(base / "data" / "profile_state.db")
    records.set_setting(ARTICLE_SETTINGS_KEY, '{"comment_max_article_age_days":0}')
    dal = SimpleNamespace(_base=base, _backend=SimpleNamespace(_sa_db=path))
    monkeypatch.delenv("ARKSCOPE_PROFILE_DB", raising=False)
    monkeypatch.setattr(sa_tools, "_is_sa_enabled", lambda: True)
    with store.connect(path) as conn:
        conn.execute("UPDATE sa_articles SET published_date='2001-01-01'")
    first = sa_tools.get_sa_article_detail(dal, "a", comment_limit=1)
    assert first["status"] == "ok", first
    assert first["coverage"]["comments"]["acquisition_exclusion"] is None
    records.set_setting(ARTICLE_SETTINGS_KEY, '{"comment_max_article_age_days":60}')
    second = sa_tools.get_sa_article_detail(dal, "a", comment_limit=1, comment_offset=1, snapshot_id=first["snapshot_id"])
    assert second.get("error_code") == "sa_article_snapshot_changed", second


def test_digest_unknown_count_uses_its_declared_window_end(retained, monkeypatch):
    path, _ = retained
    class MovingClock(datetime):
        calls = 0
        @classmethod
        def now(cls, tz=None):
            value = cls(2026, 10, 14, 12, cls.calls, tzinfo=timezone.utc)
            cls.calls += 1
            return value
    monkeypatch.setattr(sa_digest_tools, "datetime", MovingClock)
    monkeypatch.setattr(sa_digest_tools, "_is_sa_enabled", lambda: True)
    with store.connect(path) as conn:
        conn.execute("UPDATE sa_article_comments SET fetched_at='2026-10-14T12:00:30Z' WHERE comment_id='unknown'")
    result = sa_digest_tools.get_sa_digest(SimpleNamespace(_backend=SimpleNamespace(_sa_db=path)), "NVDA")
    assert result["window"]["end"] == "2026-10-14T12:00:00+00:00"
    assert result["data_quality"]["unknown_event_time_in_fetched_window"] == 0
