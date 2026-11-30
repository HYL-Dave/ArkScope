"""A changing discussion must not displace in-scope article content."""

import json

import pytest

from src.profile_state import ProfileStateStore
from src.sa.article_acquisition_settings import ARTICLE_SETTINGS_KEY
from src.sa_native_host import _handle_save_article_content, _handle_save_comments_only, handle_message
from tests.test_sa_alpha_picks_list_comments import capture, observation, plan, save_recent, seed
from tests.test_sa_article_acquisition_scope import scope_case
from tests.test_sa_article_body_quality import PROSE
from tests.test_sa_article_body_recovery import pick
from tests.test_sa_comment_acquisition_scope import scope_capture
from tests.test_sa_comment_backfill_backend import recent_policy


def settings(case, *, age=30):
    ProfileStateStore(case.profile).set_setting(ARTICLE_SETTINGS_KEY, json.dumps({
        "body_scope": "all_retained", "comment_scope": "current",
        "comment_max_article_age_days": age, "comment_repair_interval_seconds": 28800,
        "comment_repair_budget_seconds": 600,
    }))


@pytest.mark.parametrize("mode", ["quick", "full", "backfill"])
def test_rising_count_preserves_body_and_enrichment_then_latest_comments(capture, mode):
    settings(capture)
    row = seed(capture, age=0)
    row["title"] = "A new position"
    aid = row["article_id"]
    # A matching entry date and a nonspecific title produce a real enrichment request.
    pick(capture.conn, 1, symbol="ZZSYN", picked=row["published_date"])
    capture.conn.commit()
    for count in (5, 9, 14):
        reply = plan(capture, [observation(row, count, count)], mode)
        body, = reply["need_content"]
        enrichment, = reply["reconciliation"]["enrichment"]
        assert body["article_id"] == enrichment["article_id"] == aid
        assert body["comments_allowed"] is enrichment["comments_allowed"] is False
        assert not reply["need_comments"] and not reply.get("comment_backlog")
        if mode == "quick":
            assert reply["quick_workload"]["selected_article_ids"] == [aid]
            assert reply["required_body_pending"] == 0
    saved = _handle_save_article_content(capture.dal, dict(article_id=aid, body_markdown=PROSE,
                                           comments_scope_skipped=True, comments=[]))
    assert saved["body_saved"] and saved["comments_scope_skipped"]
    for count in (None, 20):
        reply = plan(capture, [] if count is None else [observation(row, count, count)], mode)
        assert not reply["need_content"] and not reply["reconciliation"]["enrichment"]
        item, = reply["need_comments"]
        assert item["provider_comments_count"] == (14 if count is None else 20)
    save_recent(capture, item)
    assert not plan(capture, [observation(row, 20, 25)], mode)["need_comments"]


def test_hot_comment_only_articles_cannot_take_all_quick_slots_from_body(capture):
    settings(capture)
    hot = [seed(capture, str(93100+i), age=0) for i in range(5)]
    body = seed(capture, "93200", age=1)
    capture.conn.execute("UPDATE sa_articles SET body_markdown=?,detail_fetched_at=? WHERE article_id<>?",
                         (PROSE, body["published_date"], body["article_id"]))
    capture.conn.commit()
    for n in (5, 9, 14, 20):
        reply = plan(capture, [observation(r, n, n) for r in [*hot, body]])
        assert body["article_id"] in {r["article_id"] for r in reply["need_content"]}
        assert len(reply["quick_workload"]["selected_article_ids"]) == 4
        assert len(reply["need_comments"]) == 3 and not reply.get("comment_backlog")


@pytest.mark.parametrize("cap", [0, 60])
def test_zero_or_wider_age_setting_does_not_extend_the_list_window(capture, cap):
    settings(capture, age=cap)
    last = seed(capture, "93300", age=30)
    older = seed(capture, "93301", age=31)
    for row, expected in ((last, True), (older, False)):
        reply = handle_message({"action":"get_article_acquisition_eligibility", "article_id":row["article_id"],
                                "operation":"comments", "list_comment_refresh_version":1})
        assert reply["status"] == "ok"
        assert (reply.get("comment_acquisition_kind") == "alpha_picks_list") is expected
        assert reply["allowed"] is expected  # No holding: fallback does not allow this analysis.
    capture.conn.execute("UPDATE sa_articles SET body_markdown=?", (PROSE,))
    capture.conn.commit()
    assert [r["article_id"] for r in plan(capture, [observation(r, 4) for r in (last, older)])["need_comments"]] == [last["article_id"]]


def test_stale_extension_cannot_acknowledge_a_list_job_or_create_a_deep_attempt(capture):
    row = seed(capture)
    item, = plan(capture, [observation(row, 8)])["need_comments"]
    request = {"action":"get_article_acquisition_eligibility", "operation":"comments", "article_id":row["article_id"]}
    known = handle_message({**request, "list_comment_refresh_version":1})
    def snapshot():
        return tuple(capture.conn.iterdump())
    before = snapshot()
    # Old code can echo the host's proof, mode, count and revision verbatim.
    message = dict(article_id=row["article_id"], provider_comments_count=8, comment_scope_proof=known["comment_scope_proof"],
                   comment_target_revision=item["comment_target_revision"], comment_scan_mode="quick",
                   comment_scan_policy=recent_policy(), comment_scan_stop_reason="timeout",
                   comments=[{"comment_id":"stale", "comment_text":"Synthetic reply"}])
    for version in ({}, {"list_comment_refresh_version": True}, {"list_comment_refresh_version": 2}):
        decision = handle_message({**request, **version})
        assert not decision["allowed"] and "comment_scope_proof" not in decision
        legacy = _handle_save_comments_only(capture.dal, {**message, **version})
        assert legacy["comments_scope_skipped"] and legacy["net_new_comments"] == 0
        assert snapshot() == before
    assert plan(capture, [])["need_comments"] == [item]
    save_recent(capture, item, complete=False)
    state = {"action":"get_comment_repair_state"}
    before = snapshot()
    assert handle_message(state)["target"] is None and handle_message({**state, "manual":True})["target"] is None
    assert handle_message({**state, "list_comment_refresh_version":1})["target"]["article_id"] == row["article_id"]
    assert snapshot() == before


def test_extension_versions_only_comment_protocol_messages():
    from tests.test_sa_extension_reconciliation_flow import _run_background
    actions = ["get_article_acquisition_eligibility", "save_comments_only", "save_article_content",
               "get_comment_repair_state", "handoff_comment_repairs", "claim_comment_repair",
               "save_comment_repair", "record_comment_repair_failure", "settle_comment_repair_exclusion",
               "get_comment_repair_attempt", "save_articles_meta", "save_market_news"]
    result = _run_background("const actions=" + json.dumps(actions) + ";" + """
      const sent = [];
      chrome.runtime.sendNativeMessage = (_host, msg, reply) => { sent.push(msg); reply({status:'ok'}); };
      for (const action of actions) await sendNativeMessage2({action});
      return sent;
    """, real_scope=True)
    assert result == [dict(action=a, list_comment_refresh_version=1) for a in actions[:-2]] + [
        {"action": a} for a in actions[-2:]]
