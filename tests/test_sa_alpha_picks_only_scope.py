"""An explicit source selection affects discussion acquisition, not stored evidence."""

import json

import pytest

from src.profile_state import ProfileStateStore
from src.sa.article_acquisition_settings import ARTICLE_SETTINGS_KEY, load_article_settings
from src.sa_native_host import _handle_save_article_content
from tests.test_sa_alpha_picks_list_comments import list_request, observation, plan, save_list_receipt, save_recent, seed, status
from tests.test_sa_article_acquisition_scope import scope_case
from tests.test_sa_article_body_recovery import NARRATIVE
from tests.test_sa_comment_acquisition_scope import scope_capture
from tests.test_sa_comment_backfill_backend import recent_policy
from tests.test_sa_comment_repair_native import evidence
from tests.test_sa_company_collector import control, call, FIREFOX


def select(case, scope="alpha_picks_only", days=30):
    settings = load_article_settings().model_dump()
    settings.update(comment_scope=scope, comment_max_article_age_days=days,
                    comment_repair_interval_seconds=28800, comment_repair_budget_seconds=600)
    ProfileStateStore(case.profile).set_setting(ARTICLE_SETTINGS_KEY, json.dumps(settings))


def eligible(aid, operation="comments"):
    return list_request({"action": "get_article_acquisition_eligibility", "operation": operation, "article_id": aid})


@pytest.mark.parametrize("mode", ["quick", "full", "backfill"])
def test_only_verified_alpha_picks_can_schedule_comments_even_with_no_ticker(scope_capture, mode):
    case = scope_capture
    case.setup("current", "pending")  # Held, but a generic article URL.
    assert eligible("1001")["allowed"]
    select(case)
    ap = seed(case, "97001", kind="recap", checkpoint=12)
    ordinary = seed(case, "97002", kind="recap", url="https://seekingalpha.com/article/97002-report")
    mismatch = seed(case, "97003", url="https://seekingalpha.com/alpha-picks/articles/97002-report")
    # The test is about comment selection, not waiting for missing article text.
    case.conn.execute("UPDATE sa_articles SET body_markdown=? WHERE article_id!='1001'", (NARRATIVE,))
    case.conn.commit()
    reply = plan(case, [observation(row, 13) for row in (ap, ordinary, mismatch)], mode)
    item, = reply["need_comments"]
    assert item["article_id"] == ap["article_id"] and item["comment_acquisition_kind"] == "alpha_picks_list"
    for aid in ("1001", ordinary["article_id"], mismatch["article_id"]):
        decision = eligible(aid)
        assert (decision["allowed"], decision["reason_code"]) == (False, "sa_article_comments_source_excluded")
    assert eligible("1001", "body")["allowed"]
    assert status()["target"] is None and status(manual=True)["target"] is None
    save_recent(case, item, complete=False)
    assert plan(case, [observation(ap, 13, 2)], mode)["need_comments"] == []
    assert status()["target"]["article_id"] == ap["article_id"]
    assert status()["settings"]["comment_repair_interval_seconds"] == 28800


@pytest.mark.parametrize("writer", ["native", "detail", "direct"])
def test_changing_scope_does_not_accept_a_stale_non_ap_save_or_erase_history(scope_capture, writer):
    case = scope_capture
    case.setup("current")
    assert eligible("1001")["allowed"]
    select(case)
    before = case.history()
    msg = {"article_id": "1001", "comments": [{"comment_id": "new", "comment_text": "Synthetic incoming reply"}]}
    if writer == "detail":
        result = _handle_save_article_content(case.dal, {**msg, "body_markdown": NARRATIVE})
        assert result["body_saved"]
    elif writer == "native":
        result = save_list_receipt(case.dal, msg)
    else:
        result = case.dal._backend.update_article_comments("1001", msg["comments"])
    assert result["comments_scope_skipped"] and result["comment_scope_reason"] == "sa_article_comments_source_excluded"
    assert case.history() == before
    select(case, "current")
    assert eligible("1001")["allowed"]


@pytest.mark.parametrize("age,days,reason", [(30, 30, None), (31, 30, "sa_article_comments_age_excluded"),
                                             (61, 60, "sa_article_comments_age_excluded"),
                                             (8, 7, "sa_article_comments_age_excluded"), (-1, 30, "sa_article_comments_age_future")])
def test_publication_window_and_archive_are_still_authoritative(scope_capture, age, days, reason):
    case = scope_capture
    select(case, days=days)
    row = seed(case, age=age, kind="webinar")
    decision = eligible(row["article_id"])
    assert (decision["allowed"], decision["reason_code"]) == (reason is None, reason)
    case.conn.execute("UPDATE sa_articles SET comment_archive_id='synthetic-archive'")
    case.conn.commit()
    assert eligible(row["article_id"])["reason_code"] == "sa_article_comments_archived"


@pytest.mark.parametrize("days,age", [(60, 60), (0, 90)])
def test_source_only_uses_selected_age_for_the_entire_list_and_repair_path(scope_capture, control, monkeypatch, days, age):
    case = scope_capture
    obj, _ = control
    monkeypatch.setattr("src.sa.company_collector.CompanyCollector", lambda *args, **kw: obj)
    select(case, days=days)
    row = seed(case, kind="recap", age=age)
    case.conn.execute("UPDATE sa_articles SET body_markdown=?", (NARRATIVE,))
    case.conn.commit()
    item, = plan(case, [observation(row, 5)])["need_comments"]
    decision = eligible(row["article_id"])
    assert decision["allowed"] and decision["comment_acquisition_kind"] == "alpha_picks_list"
    assert decision["comment_scope_proof"]["comment_admission_until"] == decision["comment_admission_until"]
    save_recent(case, item, complete=False)
    target = status()["target"]
    assert target is not None
    call(obj, "select")
    permit = call(obj, "begin_task", request_id="synthetic-depth", task_operation="alpha_picks_comment_repair",
                  mode="scheduled", trigger="alarm", intent_revision=0, build="test", protocol_version=2, comment_target=target)
    assert permit["status"] == "ok", permit
    auth = {"client": FIREFOX, "token": permit["token"], "generation": permit["generation"]}
    assert list_request({"action": "claim_comment_repair", **auth, **target})["status"] == "ok"
    done = list_request({"action": "save_comment_repair", **auth, **target, "comment_repair": evidence(obj, target),
                         "comment_scan_policy": recent_policy(scope="history", window_days=None, cutoff_at=None),
                         "comments": [], "comment_scan_stop_reason": "timeout"})
    assert done["status"] == "ok" and not done.get("comments_scope_skipped"), done
    attempt = list_request({"action": "get_comment_repair_attempt", **auth, **target})
    assert attempt["attempt_state"] == "partial" and attempt["comment_repair"] == done["comment_repair"]
    assert plan(case, [observation(row, 5, 2)])["need_comments"] == []
    assert status()["target"] is None


@pytest.mark.parametrize("value,days,reason", [(None, 0, "sa_article_comments_age_unknown"), ("invalid", 60, "sa_article_comments_age_unknown"),
                                              ("2999-01-01", 0, "sa_article_comments_age_future")])
def test_no_legacy_fallback_without_a_valid_publication_date(scope_capture, value, days, reason):
    case = scope_capture
    select(case, days=days)
    row = seed(case, kind="commentary")
    case.conn.execute("UPDATE sa_articles SET published_date=?", (value,))
    case.conn.commit()
    result = eligible(row["article_id"])
    assert not result["allowed"] and result["reason_code"] == reason


@pytest.mark.parametrize("action", ["settle_comment_repair_exclusion", "save_comment_repair"])
def test_switch_to_source_only_while_deep_scan_runs_closes_as_excluded(scope_capture, control, monkeypatch, action):
    case = scope_capture
    obj, _ = control
    monkeypatch.setattr("src.sa.company_collector.CompanyCollector", lambda *args, **kw: obj)
    case.setup("current", "pending")
    case.select_comments()
    call(obj, "select")
    target = status(manual=True)["target"]
    permit = call(obj, "begin_task", request_id="synthetic-repair", task_operation="alpha_picks_comment_repair",
                  mode="manual", trigger="manual", intent_revision=0, build="test", protocol_version=2, comment_target=target)
    assert permit["status"] == "ok"
    auth = {"client": FIREFOX, "token": permit["token"], "generation": permit["generation"]}
    assert list_request({"action": "claim_comment_repair", **auth, **target})["status"] == "ok"
    select(case)
    before = case.history()
    result = list_request({"action": action, **auth, **target, "comment_repair": evidence(obj, target, terminal=True),
                           "comment_scan_policy": recent_policy(scope="history", window_days=None, cutoff_at=None),
                           "comments": [{"comment_id": "late", "comment_text": "Synthetic reply"}]})
    assert result["status"] == "ok" and result["attempt_state"] == "excluded", result
    assert result["comment_scope_reason"] == "sa_article_comments_source_excluded"
    assert not result["comment_repair"]["traversal_terminal"] and result["comment_repair"]["net_new_comments"] == 0
    assert case.history() == before and status()["target"] is None
