"""Mounted, offline popup contracts for durable one-article comment repair."""

import json
from pathlib import Path

import pytest

from tests.test_sa_acquisition_popup import run, state
from tests.test_sa_body_repair_popup_layout import INIT


def repair(**changes):
    return {"status": "ok", "pending_articles": 3,
            "target": {"article_id": "9500136", "url": "https://seekingalpha.com/alpha-picks/articles/9500136",
                       "target_revision": 2, "provider_comments_count": 250},
            "latest": None, "next_eligible_at": None,
            "settings": {"comment_repair_interval_seconds": 900, "comment_repair_budget_seconds": 300},
            "running": False, "waiting": None, **changes}


def attempt(outcome="partial", terminal=False):
    return {"task_id": "private-task-id", "target": repair()["target"], "state": outcome,
            "started_at": "2026-10-03T00:01:00Z", "comment_repair": {
                "article_id": "9500136", "elapsed_ms": 12345, "traversal_terminal": terminal,
                "loaded_comments": 201, "net_new_comments": 7, "stop_reason": "timeout", "stage": "comments",
                "next_eligible_at": "2026-10-03T00:16:00Z"}}


def idle(**changes):
    value = state(**changes)
    value["queue"]["pending"] = {"routine": 0, "background": 0}
    return value


def mounted(scenario="snapshot", **fixture):
    return run(scenario, companyRefresh=idle(), **fixture)


def test_durable_backlog_and_latest_partial_receipt_are_compact_and_not_completion():
    result = mounted(commentRepair=repair(latest=attempt()))
    receipt = result["commentRepair"]
    assert receipt["role"] == "status"
    assert len(receipt["lines"]) == 3
    assert "3 pending" in receipt["text"]
    for text in ("9500136", "partial", "2026-10-03 00:01Z", "12 s", "201 loaded", "7 new", "Terminal: no"):
        assert text in receipt["text"]
    assert "private-task-id" not in receipt["text"]
    assert receipt["disabled"] is False
    assert receipt["buttonText"] == "Repair Next"
    assert not any(message["action"] == "repair_next_comments" for message in result["sent"])


@pytest.mark.parametrize("outcome,terminal", [("complete", True), ("partial", False), ("failed", False), ("held", None), ("running", None)])
def test_latest_attempt_terminal_evidence_is_explicit(outcome, terminal):
    receipt = mounted(commentRepair=repair(latest=attempt(outcome, terminal)))["commentRepair"]
    assert outcome in receipt["text"]
    assert "Terminal: " + ("yes" if terminal is True else "no" if terminal is False else "unverified") in receipt["text"]
    assert len(receipt["lines"]) <= 3


def test_one_manual_command_rereads_durable_state_with_manual_eligibility():
    result = mounted("click_comment_repair", commentRepair=repair(),
                     nextCommentRepair=repair(pending_articles=0, target=None, latest=attempt("complete", True)))
    messages = [message for message in result["sent"] if message["action"] in ("get_comment_repair_state", "repair_next_comments")]
    assert messages == [{"action": "get_comment_repair_state", "manual": True},
                        {"action": "repair_next_comments"}, {"action": "get_comment_repair_state", "manual": True}]
    assert "0 pending" in result["commentRepair"]["text"]
    assert "Terminal: yes" in result["commentRepair"]["text"]
    assert result["commentRepair"]["disabled"] is True


@pytest.mark.parametrize("change", [{"target": None}, {"running": True}, {"status": "error"},
    {"waiting": {"status": "deferred", "reason_code": "site_paused", "next_eligible_at": None}},
    {"waiting": {"allowed": False, "reason": "waiting_for_priority_work", "next_eligible_at": None}}])
def test_no_target_running_or_admission_hold_prevents_manual_command(change):
    result = mounted("click_comment_repair", commentRepair=repair(**change))
    assert result["commentRepair"]["disabled"] is True
    assert not any(message["action"] == "repair_next_comments" for message in result["sent"])


@pytest.mark.parametrize("hold", ["other_owner", "active", "login_required", "human_verification_required", "rate_limited", "alpha_picks", "upgrade_hold", "recovery", "routine"])
def test_repair_preserves_shared_collector_and_access_guards(hold):
    control = idle()
    if hold == "other_owner":
        control["collector"]["is_owner"] = False
    elif hold == "active":
        control = idle(active=True)
    elif hold in ("login_required", "human_verification_required"):
        control["collector"]["paused_reason"] = hold
    elif hold == "rate_limited":
        control["collector"]["rate_limited"] = True
    elif hold == "alpha_picks":
        control["collector"]["capability_pauses"] = {"alpha_picks": True}
    elif hold == "upgrade_hold":
        control["upgrade_hold"] = True
    elif hold == "recovery":
        control = idle(recovery=True)
    else:
        control["queue"]["pending"]["routine"] = 1
    result = run("click_comment_repair", companyRefresh=control, commentRepair=repair())
    assert result["commentRepair"]["disabled"] is True
    assert not any(message["action"] == "repair_next_comments" for message in result["sent"])


def test_pending_manual_attempt_cannot_be_clicked_twice():
    result = mounted("click_comment_repair_twice", commentRepair=repair(), commentRepairKeepRunning=True)
    assert result["commentRepair"]["disabled"] is True
    assert len([message for message in result["sent"] if message["action"] == "repair_next_comments"]) == 1


def test_unavailable_read_is_not_zero_backlog_or_a_success():
    result = mounted(commentRepair={"status": "error", "error_code": "private-error"})
    assert "unavailable" in result["commentRepair"]["text"].lower()
    assert "0 pending" not in result["commentRepair"]["text"]
    assert "private-error" not in result["commentRepair"]["text"]


def test_receipt_uses_text_not_html_and_bounds_untrusted_fields():
    latest = attempt()
    reason = "<img src=x onerror=alert(1)>\n" + "x" * 1000
    result = mounted(commentRepair=repair(latest=latest, waiting={"reason_code": reason}))
    assert "<img" in result["commentRepair"]["text"]
    assert "<img" not in result["commentRepair"]["html"]
    assert len(result["commentRepair"]["lines"]) <= 3
    assert len(result["commentRepair"]["text"]) < 500


def test_runtime_wakeup_rereads_latest_persisted_receipt():
    result = mounted("comment_repair_runtime_wakeup", commentRepair=repair(),
                     nextCommentRepair=repair(pending_articles=2, latest=attempt()))
    assert "2 pending" in result["commentRepair"]["text"]
    assert "partial" in result["commentRepair"]["text"]


@pytest.mark.parametrize("reason", ["automatic_disabled", "outside_repair_window", "not_due", "manual_required", "waiting_for_routine_window"])
def test_automatic_schedule_wait_does_not_disable_an_eligible_manual_target(reason):
    result = mounted("click_comment_repair", commentRepair=repair(waiting={"reason": reason}))
    assert any(message["action"] == "repair_next_comments" for message in result["sent"])


@pytest.mark.parametrize("reply", [{"status": "error", "error_code": "private-error"},
                                   {"status": "deferred", "reason": "site_paused"}])
def test_manual_failure_or_hold_rereads_status_without_inventing_completion(reply):
    result = mounted("click_comment_repair", commentRepair=repair(), commentRepairResult=reply)
    assert "3 pending" in result["commentRepair"]["text"]
    assert "No recorded attempt" in result["commentRepair"]["text"]
    notice = "Request failed" if reply["status"] == "error" else "Not started"
    assert notice in result["commentRepair"]["text"]
    assert "private-error" not in result["commentRepair"]["text"]
    assert len([message for message in result["sent"] if message["action"] == "get_comment_repair_state"]) == 2


def test_missing_comment_repair_elements_skip_initialization_for_old_harnesses():
    result = mounted(commentRepair=repair(), removeCommentRepair=True)
    assert not any(message["action"] in ("get_comment_repair_state", "repair_next_comments") for message in result["sent"])


@pytest.mark.parametrize("width", [320, 360, 390])
def test_compact_comment_receipt_layout_and_manual_command_offline(width, tmp_path):
    from playwright.sync_api import expect, sync_playwright

    bootstrap = INIT + "\n" + """
    globalThis.repairFixture = %s;
    const previousSend = chrome.runtime.sendMessage;
    chrome.runtime.sendMessage = (message, callback) => {
      let value;
      if (message.action === 'get_comment_repair_state') value = repairFixture;
      else if (message.action === 'get_company_refresh') value = %s;
      else if (message.action === 'repair_next_comments') {
        repairFixture = {...repairFixture,pending_articles:0,target:null};
        value = {status:'ok'};
      } else return previousSend(message, callback);
      sent.push(message);
      if (callback) queueMicrotask(() => callback(value));
      return Promise.resolve(value);
    };
    """ % (json.dumps(repair(latest=attempt())), json.dumps(idle()))
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            context = browser.new_context(viewport={"width": width, "height": 900})
            context.route("http**/*", lambda route: route.abort())
            context.add_init_script(bootstrap)
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto((Path(__file__).resolve().parents[1] / "extensions/sa_alpha_picks/popup.html").as_uri())
            button = page.get_by_role("button", name="Repair Next", exact=True)
            expect(button).to_be_enabled()
            section = page.locator('[aria-labelledby="commentRepairHeading"]')
            expect(section).to_contain_text("3 pending")
            expect(section).to_contain_text("Terminal: no")
            assert section.locator("li,ol,details").count() == 0
            assert page.locator("#commentRepairStatus").evaluate("n=>n.textContent.split('\\n').length") <= 3
            assert page.locator("#commentRepairStatus").evaluate("""node => {
              const style=getComputedStyle(node);
              return node.clientHeight<=3*parseFloat(style.lineHeight)+parseFloat(style.paddingTop)+parseFloat(style.paddingBottom)+1;
            }"""), "receipt must fit within three visible lines"
            section.scroll_into_view_if_needed()
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            assert section.evaluate("""root => [...root.querySelectorAll('h3,div,button')].every(node => {
              const rect=node.getBoundingClientRect();
              return rect.left>=0 && rect.right<=innerWidth && node.scrollWidth<=node.clientWidth+1;
            })""")
            assert page.locator("#commentRepairStatus").evaluate("n=>n.getBoundingClientRect().bottom<=document.querySelector('#commentRepairNextBtn').getBoundingClientRect().top")
            section.screenshot(path=str(tmp_path / f"comment-repair-popup-{width}.png"))
            button.click()
            expect(section).to_contain_text("0 pending")
            expect(button).to_be_disabled()
            assert page.evaluate("sent.filter(message=>message.action==='repair_next_comments').length") == 1
            assert errors == []
        finally:
            browser.close()
