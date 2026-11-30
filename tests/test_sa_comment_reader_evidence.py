"""Unknown event times remain visible after research packet projection."""

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from src.evidence_packet import gather_evidence
from src import sa_capture_store as store
from tests.test_evidence_packet import _FakeDAL, _FUNDAMENTALS, _CONSENSUS
from tests.test_sa_comment_time_readers import retained


@pytest.mark.parametrize("count", [0, 3, None])
@pytest.mark.parametrize("article_present", [False, True])
def test_packet_keeps_unknown_time_warning_without_claiming_content(monkeypatch, count, article_present):
    window = {"start": "2026-09-30T00:00:00+00:00", "end": "2026-10-14T00:00:00+00:00", "days": 14}
    errors = ["comments: query failed (sa_comment_time_conversion_required)"] if count is None else []
    digest = {
        "ticker": "NVDA", "window": window,
        "recent_articles": [{"title": "Retained article"}] if article_present else [],
        "high_discussion_news": [],
        "high_value_comments": {"ticker_mentions": [], "candidate_mentions": []},
        "data_quality": {"unknown_event_time_in_fetched_window": count, "errors": errors,
                         "missing": [], "rows": {"articles": int(article_present), "news": 0,
                                                   "comments_ticker": 0, "comments_candidate": 0}},
        "source_notes": [],
    }
    monkeypatch.setattr("src.tools.sa_digest_tools.get_sa_digest", lambda *args: digest)
    monkeypatch.setattr("src.tools.analysis_tools.get_fundamentals_analysis", lambda *args, **kwargs: _FUNDAMENTALS)
    monkeypatch.setattr("src.tools.analyst_tools.get_analyst_consensus", lambda *args: _CONSENSUS)
    packet = gather_evidence(_FakeDAL([], []), "NVDA", sa_enabled=True,
                             now_iso=datetime.now(timezone.utc).isoformat())
    coverage = next(item.data for item in packet.items if item.source == "coverage")
    assert coverage.get("data_quality", {}).get("sa") == {
        "unknown_event_time_in_fetched_window": count, "window": window,
    }
    assert ("sa" in coverage["present"]) is article_present
    assert ("sa" in coverage["missing"]) is not article_present
    assert ("sa" in coverage["errors"]) is (count is None)
    items = [item.data for item in packet.items if item.source == "sa_digest"]
    assert bool(items) is article_present
    if article_present:
        quality = items[0]["data_quality"]
        assert "unknown_event_time_in_fetched_window" in quality
        assert quality["unknown_event_time_in_fetched_window"] == count
        assert quality.get("errors", []) == errors


def test_unknown_only_research_packet_keeps_real_reader_count(retained, monkeypatch):
    path, _ = retained
    with store.connect(path) as conn:
        conn.execute("DELETE FROM sa_article_comments WHERE comment_id!='unknown'")
        conn.execute("UPDATE sa_article_comments SET fetched_at=?", (datetime.now(timezone.utc).isoformat(),))
    monkeypatch.setattr("src.tools.sa_digest_tools._is_sa_enabled", lambda: True)
    monkeypatch.setattr("src.tools.analysis_tools.get_fundamentals_analysis", lambda *args, **kwargs: _FUNDAMENTALS)
    monkeypatch.setattr("src.tools.analyst_tools.get_analyst_consensus", lambda *args: _CONSENSUS)
    dal = _FakeDAL([], [])
    dal._backend = SimpleNamespace(_sa_db=path)
    packet = gather_evidence(dal, "NVDA", sa_enabled=True, now_iso=datetime.now(timezone.utc).isoformat())
    coverage = next(item.data for item in packet.items if item.source == "coverage")
    assert coverage.get("data_quality", {}).get("sa", {}).get("unknown_event_time_in_fetched_window") == 1
    assert "sa" in coverage["missing"] and "sa" not in coverage["present"]
    assert not any(item.source == "sa_digest" for item in packet.items)
