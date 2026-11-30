"""The retention boundary survives every acquisition entry and stale receipts."""
from datetime import datetime, timedelta, timezone
import json

import pytest

from src.sa.article_acquisition_settings import ArticleAcquisitionSettings, ARTICLE_SETTINGS_KEY
from src.sa.article_acquisition_scope import comment_acquisition_exclusion, decide_article_acquisition
from src.profile_state import ProfileStateStore
from tests.test_sa_comment_acquisition_scope import scope_capture
from tests.test_sa_article_acquisition_scope import scope_case


NOW = datetime(2026, 10, 13, 2, tzinfo=timezone.utc)  # New York October 12.


@pytest.fixture(autouse=True)
def retention_clock(monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)
    monkeypatch.setattr("src.sa.article_acquisition_scope.datetime", Clock)
    class PublicationClock(Clock):
        @classmethod
        def now(cls, tz=None):
            return super().now(tz) - timedelta(days=2)
    # Keep fixture metadata inside the fixed source calendar, including refreshes.
    monkeypatch.setattr("tests.test_sa_comment_acquisition_scope.datetime", PublicationClock)


@pytest.mark.parametrize("age,reason", [(59, None), (60, None), (61, "sa_article_comments_age_excluded")])
def test_age_uses_source_calendar_and_includes_limit_day(age, reason):
    date = (datetime(2026, 10, 12).date() - timedelta(days=age)).isoformat()
    assert comment_acquisition_exclusion({"published_date": date}, ArticleAcquisitionSettings(), now=NOW) == reason


@pytest.mark.parametrize("date,reason", [(None, "sa_article_comments_age_unknown"), ("2026-13-01", "sa_article_comments_age_unknown"),
                                          ("2026-10-13", "sa_article_comments_age_future")])
def test_age_unproven_does_not_authorize_scan(date, reason):
    assert comment_acquisition_exclusion({"published_date": date}, ArticleAcquisitionSettings(), now=NOW) == reason


def test_unlimited_age_is_not_unarchive():
    settings = ArticleAcquisitionSettings(comment_max_article_age_days=0)
    assert comment_acquisition_exclusion({"published_date": None}, settings, now=NOW) is None
    assert comment_acquisition_exclusion({"published_date": "2020-01-01", "comment_archive_id": "approved-batch"}, settings, now=NOW) == "sa_article_comments_archived"


@pytest.mark.parametrize("value", [-1, 3651, True, 1.1, "60", None])
def test_setting_rejects_invalid_limits(value):
    with pytest.raises(ValueError):
        ArticleAcquisitionSettings(comment_max_article_age_days=value)


def test_archive_blocks_scope_without_blocking_body():
    context = {"status": "ok", "articles": {"a": {"effective_membership": "current", "comment_archive_id": "archive",
                                                   "published_date": "2026-10-12"}}}
    assert decide_article_acquisition("a", operation="body", settings=ArticleAcquisitionSettings(), context=context)["allowed"]
    assert decide_article_acquisition("a", operation="comments", settings=ArticleAcquisitionSettings(), context=context)["reason_code"] == "sa_article_comments_archived"


def exclude(case, reason):
    # These tests exercise actual store/context decisions, not a mocked allow-all.
    if reason == "archive":
        case.conn.execute("UPDATE sa_articles SET comment_archive_id='approved-batch' WHERE article_id='1001'")
    else:
        case.conn.execute("UPDATE sa_articles SET published_date='2020-01-01' WHERE article_id='1001'")
    case.conn.commit()


@pytest.mark.parametrize("reason", ["age", "archive"])
@pytest.mark.parametrize("mode,path", [(mode, path) for mode in ("quick", "full", "backfill")
                                      for path in ("count", "pending", "first_detail", "enrichment", "ttl")])
def test_exclusions_block_routine_full_backfill_and_body_comment_enrichment(scope_capture, reason, mode, path):
    case = scope_capture
    case.setup("current", path)
    exclude(case, reason)
    # Refreshed metadata is two days old in the same fixed source calendar.
    if reason == "age":
        ProfileStateStore(case.profile).set_setting(ARTICLE_SETTINGS_KEY, json.dumps({"comment_max_article_age_days": 1}))
    result = case.select_comments(mode, path)
    groups = result["need_comments"] + result["need_content"] + result["reconciliation"].get("enrichment", [])
    assert not [item for item in groups if item.get("comments_allowed", True)]
    for item in groups:
        assert item["comment_scope_reason"] == "sa_article_comments_" + ("archived" if reason == "archive" else "age_excluded")
    assert result["comment_scope"]["excluded_count"] == 1
    if path == "first_detail":
        assert result["need_content"], "the article body remains eligible"


@pytest.mark.parametrize("reason", ["age", "archive"])
@pytest.mark.parametrize("body", [False, True])
def test_delayed_native_and_direct_store_packets_cannot_repopulate_or_rebuild(scope_capture, reason, body):
    from src.sa_native_host import _handle_save_article_content, _handle_save_comments_only
    from tests.test_sa_article_body_recovery import NARRATIVE
    case = scope_capture
    case.setup("current", "pending")
    exclude(case, reason)
    before = case.history()
    comment = {"comment_id": "late", "commenter": "A", "comment_text": "Stale queued capture"}
    kwargs = dict(comment_scan_mode="backfill", comment_scan_stop_reason="stable_bottom", comment_scan_stable_bottom_rounds=5)
    message = {"article_id": "1001", "comments": [comment], "body_markdown": NARRATIVE, **kwargs}
    handler = _handle_save_article_content if body else _handle_save_comments_only
    handler(case.dal, message)
    if body:
        case.dal._backend.save_article_with_comments("1001", NARRATIVE, [comment], **kwargs)
    else:
        case.dal._backend.update_article_comments("1001", [comment], **kwargs)
    assert case.history() == before
    assert case.conn.execute("SELECT structure_rebuilt_at FROM sa_articles").fetchone()[0] is None


@pytest.mark.parametrize("reason", ["age", "archive"])
def test_repair_status_manual_and_handoff_remain_excluded(scope_capture, reason):
    from src.sa import comment_repair
    from src.sa.article_acquisition_scope import read_article_scope_context
    from src.sa.company_data import CompanyDataFailure
    case = scope_capture
    case.setup("current", "pending")
    exclude(case, reason)
    ctx = read_article_scope_context(sa_db=case.capture, profile_db=case.profile)
    for manual in (False, True):
        status = comment_repair.repair_status(case.conn, settings=ArticleAcquisitionSettings(), context=ctx,
                                             now=datetime.now(timezone.utc), manual=manual)
        assert status["target"] is None
        assert status["pending_articles"] == 0
        assert status["archived_articles" if reason == "archive" else "age_excluded_articles"] == 1
    case.conn.commit()
    reply = comment_repair.handle({"action": "handoff_comment_repairs", "article_ids": ["1001"]})
    assert reply["write_outcome"] == "rejected"
    row = case.conn.execute("SELECT * FROM sa_articles").fetchone()
    target = {"article_id": "1001", "url": row["url"], "target_revision": row["comment_repair_target_revision"],
              "provider_comments_count": row["comment_repair_target_count"]}
    with pytest.raises(CompanyDataFailure):
        comment_repair.validate_target(target)


@pytest.mark.parametrize("reason", ["age", "archive"])
def test_owner_handoff_and_structure_record_recheck_inside_transaction(scope_capture, reason):
    from src.sa.comment_repair import request_comment_repair
    from src.sa.comment_structure import record_thread_scan
    from src.sa.company_data import CompanyDataFailure
    case = scope_capture
    case.setup("current", "pending")
    exclude(case, reason)
    before = case.history()
    with pytest.raises(CompanyDataFailure):
        request_comment_repair(case.conn, "1001", 500)
    case.conn.execute("BEGIN IMMEDIATE")
    record_thread_scan(case.conn, "1001", [{"comment_id": "old", "structure_version": 1,
        "root_comment_id": "old", "root_relation_source": "dom", "structure_snapshot_complete": True,
        "addressed_relation_source": "unknown"}], now="2026-10-13T00:00:00Z", terminal=True,
        history=True, expected_revision=0)
    case.conn.commit()
    assert case.history() == before
    assert tuple(case.conn.execute("SELECT structure_rebuilt_at, structure_scan_id FROM sa_articles").fetchone()) == (None, None)


@pytest.mark.parametrize("reason", ["age", "archive"])
def test_claim_rechecks_retention_after_context_read(scope_capture, monkeypatch, reason):
    from src.sa import comment_repair
    from src.sa.company_data import CompanyDataFailure
    case = scope_capture
    case.setup("current", "pending")
    row = case.conn.execute("SELECT * FROM sa_articles").fetchone()
    target = {"article_id": "1001", "url": row["url"], "target_revision": row["comment_repair_target_revision"],
              "provider_comments_count": row["comment_repair_target_count"]}
    active = {"task_id": "task", "comment_target": target, "started_at": "2026-10-13T00:00:00Z"}
    monkeypatch.setattr(comment_repair, "_active", lambda message: active)
    original = comment_repair.validate_target
    mutated = []
    def change_after_validation(value, **kwargs):
        result = original(value, **kwargs)
        exclude(case, reason)
        mutated.append(True)
        return result
    monkeypatch.setattr(comment_repair, "validate_target", change_after_validation)
    with pytest.raises(CompanyDataFailure):
        comment_repair.claim({})
    assert mutated == [True]
    assert case.conn.execute("SELECT comment_repair_attempted_at FROM sa_articles").fetchone()[0] is None
