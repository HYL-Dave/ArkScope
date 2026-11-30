"""No-yield attempts cool down without hiding pending work or changing ownership."""

import json
from datetime import datetime, timedelta, timezone

import pytest

from src import sa_capture_store as store
from src.sa import comment_repair
from src.sa.article_acquisition_settings import ArticleAcquisitionSettings
from src.sa_native_host import handle_message
from tests.sa_scope_fixtures import accepted_article_scope
from tests.test_sa_comment_repair_native import case, evidence
from tests.test_sa_comment_backfill_backend import backend, comment, recent_policy, seed
from tests.test_sa_comment_repair_store import request
from tests.test_sa_company_collector import control, call, FIREFOX


def attempt(case, *, position=250000, comments=None, terminal=False, change_target=False, stop=None):
    backend, obj, clock = case
    target = handle_message({"action": "get_comment_repair_state", "manual": True})["target"]
    permit = call(obj, "begin_task", request_id=f"repair-{clock[0]}",
                  task_operation="alpha_picks_comment_repair", mode="manual", trigger="manual",
                  intent_revision=0, build="test", protocol_version=2, comment_target=target)
    assert permit["status"] == "ok", permit
    auth = {"client": FIREFOX, "token": permit["token"], "generation": permit["generation"]}
    claimed = handle_message({"action": "claim_comment_repair", **auth, **target})
    assert claimed["status"] == "ok", claimed
    if change_target:
        request(backend, target["article_id"], target["provider_comments_count"] + 1)
    value = evidence(obj, target, terminal=terminal)
    if stop is not None:
        value["stop_reason"] = stop
    value["progress"] = {"max_scroll_y": position}
    result = handle_message({"action": "save_comment_repair", **auth, **target,
        "comments": [comment("first")] if comments is None else comments,
        "comment_scan_policy": recent_policy(scope="history", window_days=None, cutoff_at=None),
        "comment_scan_stop_reason": value["stop_reason"],
        "comment_scan_stable_bottom_rounds": 5 if terminal else 0, "comment_repair": value})
    assert result["status"] == "ok", result
    clock[0] += 3
    finished = call(obj, "finish", token=auth["token"], result={
        "status": "ok" if result["comment_repair"]["traversal_terminal"] else "partial",
        "comment_repair": result["comment_repair"]})
    assert finished["status"] == "ok", finished
    assert call(obj, "status")["active"] is None
    return result["comment_repair"]


def status(case, *, now=None, manual=False):
    backend, _, clock = case
    with store.connect(backend._sa_db, read_only=True) as conn:
        return comment_repair.repair_status(conn, settings=ArticleAcquisitionSettings(),
            context={"status": "ok"}, now=now or datetime.fromtimestamp(clock[0] + 901, timezone.utc),
            manual=manual)


def cool(case):
    for _ in range(4):
        saved = attempt(case)
    return saved


def test_repeated_no_yield_is_persisted_and_keeps_pending(case):
    saved = cool(case)
    result = status(case)
    assert result["pending_articles"] == 1
    assert result["cooling_articles"] == 1
    assert result["target"] is None
    assert result["cooling"][0]["consecutive_no_yield"] == 3
    until = datetime.fromisoformat(saved["finished_at"].replace("Z", "+00:00")) + timedelta(seconds=7200)
    assert datetime.fromisoformat(result["next_eligible_at"].replace("Z", "+00:00")) == until
    assert datetime.fromisoformat(saved["next_eligible_at"].replace("Z", "+00:00")) == until
    assert result["latest"]["state"] == "partial"
    assert status(case, now=until)["target"]["article_id"] == "9500136"


def test_repeated_no_progress_uses_the_same_persisted_backoff(case):
    for _ in range(4):
        saved = attempt(case, stop="no_progress")
    assert saved["stop_reason"] == "no_progress"
    assert saved["traversal_terminal"] is False
    result = status(case)
    assert result["pending_articles"] == result["cooling_articles"] == 1
    assert result["target"] is None


def test_manual_skips_cooldown_but_does_not_clear_it(case):
    cool(case)
    assert status(case, manual=True)["target"]["article_id"] == "9500136"
    assert status(case)["cooling_articles"] == 1


def test_new_revision_resets_cooldown_immediately_without_erasing_attempt(case):
    saved = cool(case)
    backend, _, clock = case
    revision = request(backend, "9500136", 638)
    result = status(case, now=datetime.fromtimestamp(clock[0], timezone.utc))
    assert result["target"]["target_revision"] == revision
    assert result["cooling_articles"] == 0
    assert result["latest"]["comment_repair"] == saved


def test_new_revision_first_no_yield_save_restarts_baseline_and_streak(case):
    for _ in range(4):
        attempt(case, comments=[comment("first"), comment("second")])
    old = status(case)
    assert old["cooling_articles"] == 1
    assert old["latest"]["backoff"]["consecutive_no_yield"] == 3
    assert old["latest"]["backoff"]["best_loaded_comments"] == 2
    assert old["latest"]["backoff"]["best_scroll_y"] == 250000

    backend, _, _ = case
    revision = request(backend, "9500136", 638)
    saved = attempt(case, position=100000)
    assert saved["net_new_comments"] == 0
    assert saved["loaded_comments"] == 1
    assert saved["stop_reason"] == "timeout"
    result = status(case)
    assert result["pending_articles"] == 1
    assert result["cooling_articles"] == 0
    assert result["target"]["target_revision"] == revision
    assert result["latest"]["backoff"] == {
        "target_revision": revision, "best_loaded_comments": 1,
        "best_scroll_y": 100000, "consecutive_no_yield": 0, "cooldown_until": None,
    }

    attempt(case, position=100000)
    following = status(case)
    assert following["cooling_articles"] == 0
    assert following["latest"]["backoff"]["consecutive_no_yield"] == 1


@pytest.mark.parametrize("improvement", ["id", "position", "count"])
def test_new_id_or_best_frontier_resets_no_yield(case, improvement):
    cool(case)
    # A new ID with the same count must reset, as must deeper traversal with 0 inserts.
    saved = attempt(case, position=250001 if improvement == "position" else 250000,
                    comments=[comment("second")] if improvement == "id" else
                    [comment("first"), comment("second")] if improvement == "count" else None)
    assert saved["net_new_comments"] == (0 if improvement == "position" else 1)
    assert status(case)["cooling_articles"] == 0
    assert status(case)["target"]["article_id"] == "9500136"


def test_cooling_target_does_not_block_another_article(case):
    cool(case)
    backend, _, _ = case
    seed(backend, "9500143", count=188)
    request(backend, "9500143", 188)
    result = status(case)
    assert result["pending_articles"] == 2
    assert result["cooling_articles"] == 1
    assert result["target"]["article_id"] == "9500143"


def test_old_inflight_result_cannot_cool_a_new_target_revision(case):
    for _ in range(3):
        attempt(case)
    attempt(case, change_target=True)
    backend, _, clock = case
    result = status(case, now=datetime.fromtimestamp(clock[0], timezone.utc))
    assert result["cooling_articles"] == 0
    assert result["target"]["target_revision"] == 2


def test_backoff_grows_to_cap_and_completion_removes_only_pending(case):
    cool(case)
    for expected in (21600, 64800, 86400, 86400):
        saved = attempt(case)
        finish = datetime.fromisoformat(saved["finished_at"].replace("Z", "+00:00"))
        due = datetime.fromisoformat(saved["next_eligible_at"].replace("Z", "+00:00"))
        assert (due - finish).total_seconds() == expected
    saved = attempt(case, terminal=True)
    assert saved["traversal_terminal"] is True
    assert status(case)["pending_articles"] == 0
    assert status(case)["cooling_articles"] == 0


def test_status_read_does_not_modify_source_database(case, monkeypatch):
    cool(case)
    backend, _, clock = case
    class Clock(datetime):
        @classmethod
        def now(qxag, tz=None):
            return datetime.fromtimestamp(clock[0] + 901, timezone.utc)
    monkeypatch.setattr(comment_repair, "datetime", Clock)
    with store.connect(backend._sa_db, read_only=True) as conn:
        before = list(conn.iterdump())
    result = comment_repair.public_repair_status()
    assert result["cooling_articles"] == 1
    assert set(result["cooling"][0]) == {"article_id", "cooldown_until", "consecutive_no_yield"}
    with store.connect(backend._sa_db, read_only=True) as conn:
        assert list(conn.iterdump()) == before


def test_backoff_settings_have_bounded_defaults_and_validate_order():
    from pydantic import ValidationError
    defaults = ArticleAcquisitionSettings().model_dump()
    assert defaults["comment_repair_backoff_after"] == 3
    assert defaults["comment_repair_backoff_seconds"] == 7200
    assert defaults["comment_repair_backoff_max_seconds"] == 86400
    for values in ({"comment_repair_backoff_after": 0}, {"comment_repair_backoff_seconds": 0},
                   {"comment_repair_backoff_max_seconds": 604801},
                   {"comment_repair_backoff_seconds": 7200, "comment_repair_backoff_max_seconds": 3600}):
        with pytest.raises(ValidationError):
            ArticleAcquisitionSettings(**values)


def test_reading_more_existing_ids_counts_as_progress_without_new_inserts(case):
    backend, _, _ = case
    backend.update_article_comments("9500136", [comment("first"), comment("second")],
        provider_comments_count=637, comment_scan_mode="backfill", comment_scan_stop_reason="timeout")
    cool(case)
    saved = attempt(case, comments=[comment("first"), comment("second")])
    assert saved["net_new_comments"] == 0
    assert status(case)["cooling_articles"] == 0


def test_backoff_status_api_never_displays_unreadable_state_as_empty(case, monkeypatch):
    import sqlite3
    from fastapi import HTTPException
    from src.api.routes.seeking_alpha import comment_repair_status
    def unreadable(*args, **kwargs):
        raise sqlite3.OperationalError("private path must not be displayed")
    monkeypatch.setattr(comment_repair.store, "connect", unreadable)
    with pytest.raises(HTTPException) as error:
        comment_repair_status()
    assert error.value.status_code == 503
    assert error.value.detail == {"code": "sa_comment_repair_status_unavailable"}


def test_a_different_failure_breaks_the_consecutive_timeout_sequence():
    from src.sa.comment_repair_backoff import next_backoff
    from tests.test_sa_comment_repair_protocol import evidence as receipt
    old = {"target_revision": 1, "best_loaded_comments": 1000, "best_scroll_y": 250000,
           "consecutive_no_yield": 3, "cooldown_until": "2026-10-03T02:00:00Z"}
    result = next_backoff(old, receipt(loaded_comments=1000, net_new_comments=0,
        progress={"max_scroll_y": 250000}, traversal_terminal=False, stop_reason="controls_unresolved"), {})
    assert result["consecutive_no_yield"] == 0
    assert result["cooldown_until"] is None


def test_receipt_without_frontier_cannot_extend_a_no_yield_sequence():
    from src.sa.comment_repair_backoff import next_backoff
    from tests.test_sa_comment_repair_protocol import evidence as receipt
    old = {"target_revision": 1, "best_loaded_comments": 1000, "best_scroll_y": 250000,
           "consecutive_no_yield": 3, "cooldown_until": "2026-10-03T02:00:00Z"}
    result = next_backoff(old, receipt(traversal_terminal=False, stop_reason="timeout"), {})
    assert result["consecutive_no_yield"] == 0
    assert result["cooldown_until"] is None
    assert result["best_loaded_comments"] == 1000


def test_next_eligible_respects_a_longer_regular_interval(case):
    cool(case)
    backend, _, clock = case
    with store.connect(backend._sa_db, read_only=True) as conn:
        result = comment_repair.repair_status(conn,
            settings=ArticleAcquisitionSettings(comment_repair_interval_seconds=20000),
            context={"status": "ok"}, now=datetime.fromtimestamp(clock[0], timezone.utc))
    started = datetime.fromisoformat(result["latest"]["started_at"].replace("Z", "+00:00"))
    assert datetime.fromisoformat(result["next_eligible_at"]) == started + timedelta(seconds=20000)


def test_failure_without_saved_scan_breaks_no_yield_sequence(case):
    from tests.test_sa_comment_repair_native import admit
    cool(case)
    backend, obj, _ = case
    target, auth = admit(case)
    assert handle_message({"action": "claim_comment_repair", **auth, **target})["status"] == "ok"
    result = handle_message({"action": "record_comment_repair_failure", **auth, **target,
                            "comment_repair": evidence(obj, target)})
    assert result["status"] == "ok", result
    with store.connect(backend._sa_db, read_only=True) as conn:
        record = json.loads(conn.execute("SELECT comment_repair_result FROM sa_articles").fetchone()[0])
    assert record["backoff"]["consecutive_no_yield"] == 0
    assert record["backoff"]["cooldown_until"] is None
