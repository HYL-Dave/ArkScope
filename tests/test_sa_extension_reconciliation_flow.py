from __future__ import annotations

import base64
import json
import subprocess
from pathlib import Path

import pytest

from tests.sa_acquisition_helpers import ADMITTED_TASK, AUTHORITY


ROOT = Path(__file__).resolve().parents[1]
BACKGROUND = ROOT / "extensions" / "sa_alpha_picks" / "background.js"


_NODE_RUNNER = r"""
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const source = fs.readFileSync(process.argv[1], "utf8");
const body = Buffer.from(process.argv[2], "base64").toString("utf8");
const listener = { addListener() {} };
const context = {
  URL,
  DOMException,
  Date,
  performance: require('node:perf_hooks').performance,
  Math,
  Promise,
  Set,
  TextEncoder, crypto: require('node:crypto').webcrypto,
  console: { info() {}, warn() {}, error() {}, log() {} },
  setTimeout,
  clearTimeout,
  chrome: {
    runtime: {
      onMessage: listener,
      onInstalled: listener,
      onStartup: listener,
      sendMessage() { return Promise.resolve(); },
      sendNativeMessage(_host, _message, callback) {
        if (callback) callback({ status: "ok", persisted: true });
      },
      lastError: null,
    },
    alarms: { onAlarm: listener, async getAll(cb) { if (cb) cb([]); return []; }, async clear() {} },
    tabs: {},
    scripting: {},
    storage: {
      local: {
        async get() { return {}; },
        async set() {},
      },
    },
  },
};
vm.createContext(context);
context.importScripts = function (...names) {
  for (const name of names) {
    const dependency = path.join(path.dirname(process.argv[1]), name);
    vm.runInContext(fs.readFileSync(dependency, "utf8"), context, { filename: dependency });
  }
};
vm.runInContext(source, context);
// Let cold-start finish before the individual probe replaces storage and native APIs.
vm.runInContext("ensureAutoSyncAlarms()", context)
  .then(() => vm.runInContext("(async function () {" + body + "})()", context))
  .then((value) => process.stdout.write(JSON.stringify(value)))
  .catch((error) => { console.error(error); process.exit(1); });
"""


def _run_background(body: str, *, real_scope=False):
    # Extraction/retry tests declare a current article; scope-boundary tests
    # opt into the production native eligibility call and explicit replies.
    scope = "" if real_scope else "articleCommentEligibility=articleBodyEligibility=async()=>({status:'ok',allowed:true,effective_membership:'current'});\n"
    encoded = base64.b64encode((ADMITTED_TASK + AUTHORITY + scope + body).encode("utf-8")).decode("ascii")
    completed = subprocess.run(
        ["node", "-e", _NODE_RUNNER, str(BACKGROUND), encoded],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


_DETAIL_FLOW_SETUP = r"""
var calls = [];
sendProgress = function () {};
sleep = async function () {};
chrome.tabs.update = async function () {};
waitForTabLoad = async function () {};
waitForArticlesReady = async function () { return { ok: true }; };
scrollToLoadAll = async function () {};
injectArticlesListScraper = async function () {
  return [{ article_id: "a1", url: "https://seekingalpha.com/alpha-picks/articles/1-a" }];
};
waitForArticleReady = async function () { return { ok: true }; };
settleArticleBeforeScroll = async function () {};
beginArticleCapture = async function () { return {assert:async()=>{},close:async()=>{}}; };
injectDetailScraper = async function () {
  return {
    title: "Provider title",
    body_markdown: "Provider body",
    detail_ticker: "QXAE",
    detail_ticker_observed_at: "2054-07-18T12:00:00Z",
  };
};
scrollToComments = async function () {
  return {
    stop_reason: "stable_bottom", stable_bottom_rounds: 2,
    comments_loaded: 0, rounds: 2, elapsed_ms: 10,
  };
};
injectCommentsScraper = async function () { return { comments: [] }; };
"""


def test_reconciliation_enrichment_limits_are_quick_4_full_12_backfill_20():
    result = _run_background(
        "return { limits: RECONCILIATION_ENRICHMENT_LIMITS, "
        "fallback: mergeArticleFetchWork([], [{article_id: 'a1'}], 'unknown').length };"
    )
    assert result == {
        "limits": {"quick": 4, "full": 12, "backfill": 20},
        "fallback": 1,
    }


def test_manual_background_accepts_update_without_rewriting_event_identity():
    value = _run_background("""
        return normalizeManualFetchItem({symbol:'ACME',role:'update',event_anchor_date:'2054-01-01',
          url:'https://seekingalpha.com/alpha-picks/articles/12345-analysis'});
    """)
    assert value is not None and value['role'] == 'update'
    assert value['symbol'] == 'ACME' and value['event_anchor_date'] == '2054-01-01'


def test_normal_cache_work_and_reconciliation_enrichment_dedupe_by_article_id():
    result = _run_background(
        r"""
        var normal = [{ article_id: "a1" }, { article_id: "a2" }];
        var extra = [
          { article_id: "a2" }, { article_id: "a3" }, { article_id: "a4" },
          { article_id: "a5" }, { article_id: "a6" }, { article_id: "a7" },
        ];
        return mergeArticleFetchWork(normal, extra, "quick").map(function (item) {
          return item.article_id;
        });
        """
    )
    assert result == ["a1", "a2", "a3", "a4", "a5", "a6"]


def test_detail_save_forwards_only_scraped_detail_ticker_observation():
    result = _run_background(
        _DETAIL_FLOW_SETUP
        + r"""
        sendNativeMessage2 = async function (message) {
          calls.push(message);
          if (message.action === "save_articles_meta") {
            return {
              status: "ok", saved: 1,
              need_content: [{
                article_id: "a1",
                url: "https://seekingalpha.com/alpha-picks/articles/1-a",
                provider_comments_count: 265,
              }],
              need_comments: [], unresolved_symbols: [],
              reconciliation: { status: "ok", enrichment: [] },
            };
          }
          if (message.action === "save_article_content") {
            return { ok: true, reconciliation: { status: "ok" } };
          }
          return { status: "ok", unresolved_symbols: [], review_queue: { total: 0, events: [] } };
        };
        await doDetailFetch(1, [], "quick");
        return calls.filter(function (item) { return item.action === "save_article_content"; })[0];
        """
    )
    assert result["detail_ticker"] == "QXAE"
    assert result["detail_ticker_observed_at"] == "2054-07-18T12:00:00Z"
    assert result["provider_comments_count"] == 265
    assert result["comment_scan_mode"] == "quick"
    assert result["comment_scan_stop_reason"] == "stable_bottom"
    assert result["comment_scan_stable_bottom_rounds"] == 2
    assert "symbol" not in result
    assert "ticker" not in result


def test_end_of_refresh_audit_reads_queue_and_never_requests_legacy_auto_write():
    result = _run_background(
        _DETAIL_FLOW_SETUP
        + r"""
        sendNativeMessage2 = async function (message) {
          calls.push(message);
          if (message.action === "save_articles_meta") {
            return {
              status: "ok", saved: 1, need_content: [], need_comments: [],
              unresolved_symbols: [], reconciliation: { status: "ok", enrichment: [] },
            };
          }
          if (message.action === "audit_unresolved") {
            return {
              status: "ok", unresolved_symbols: ["QXAE"],
              review_queue: { total: 1, events: [{ symbol: "QXAE" }] },
            };
          }
          return { status: "ok" };
        };
        var summary = await doDetailFetch(1, [], "quick");
        return { calls: calls, summary: summary };
        """
    )
    audit = [item for item in result["calls"] if item["action"] == "audit_unresolved"]
    assert audit == [{"action": "audit_unresolved"}]
    payload = json.dumps(result["calls"]).lower()
    for forbidden in ("force", "sync", "closest", "fulltext"):
        assert forbidden not in payload
    assert result["summary"]["review_required"] == 1


def test_manual_fetch_requires_symbol_role_anchor_and_canonical_article_url():
    result = _run_background(
        r"""
        var opened = 0;
        var calls = [];
        cleanupCollectorTabs = async function () {};
        chrome.tabs.create = async function () { opened += 1; return { id: 1 }; };
        sendNativeMessage2 = async function (message) { calls.push(message); return { status: "ok" }; };
        var summary = await doManualFetch([
          { symbol: "QXAE", url: "https://seekingalpha.com/alpha-picks/articles/9500133-x" },
          { symbol: "QXAE", role: "entry", event_anchor_date: "Today", url: "https://example.com/9500133" },
        ]);
        return { opened: opened, calls: calls, summary: summary };
        """
    )
    assert result["opened"] == 0
    assert result["calls"] == []
    assert result["summary"]["failed"] == 2


def test_manual_fetch_never_copies_user_symbol_into_provider_or_content_evidence():
    result = _run_background(
        r"""
        var calls = [];
        var confirmationMode = false;
        sendProgress = function () {};
        cleanupCollectorTabs = async function () {};
        registerCollectorTab = async function () {};
        unregisterCollectorTab = async function () {};
        chrome.tabs.remove = async function () {};
        chrome.tabs.create = async function (value) { return { id: 1, value: value }; };
        chrome.tabs.update = async function () {};
        waitForTabLoad = async function () {};
        waitForArticleReady = async function () { return { ok: true }; };
        settleArticleBeforeScroll = async function () {};
        beginArticleCapture = async function () { return {assert:async()=>{},close:async()=>{}}; };
        injectDetailScraper = async function () {
          return {
            title: "Provider title", publish_date: "Jul 15, 2054",
            body_markdown: "Provider body", detail_ticker: "QXAE",
            detail_ticker_observed_at: "2054-07-18T12:00:00Z",
          };
        };
        scrollToComments = async function () { return {}; };
        injectCommentsScraper = async function () { return { comments: [] }; };
        sendNativeMessage2 = async function (message) {
          calls.push(message);
          if (message.action === "resolve_reconciliation_event") {
            return { status: "ok", lineage_id: 7 };
          }
          if (message.action === "save_articles_meta") return { status: "ok" };
          if (message.action === "save_article_content") return { ok: true };
          if (message.action === "accept_reconciliation_link") {
            if (confirmationMode) {
              return {
                status: "confirmation_required",
                warnings: ["date_mismatch"],
                candidate: { article_id: "9500133", published_date: "2054-07-12" },
              };
            }
            return { status: "ok" };
          }
          return { status: "error" };
        };
        var item = {
          symbol: "ZZZZ", role: "entry", event_anchor_date: "2054-07-15",
          url: "https://seekingalpha.com/alpha-picks/articles/9500133-stock-buy",
          replace_link_id: null,
        };
        var summary = await doManualFetch([item]);
        confirmationMode = true;
        var warningSummary = await doManualFetch([item]);
        return { calls: calls, summary: summary, warningSummary: warningSummary };
        """
    )
    meta = next(item for item in result["calls"] if item["action"] == "save_articles_meta")
    body = next(item for item in result["calls"] if item["action"] == "save_article_content")
    accept = next(
        item for item in result["calls"] if item["action"] == "accept_reconciliation_link"
    )
    article = meta["articles"][0]
    assert "ticker" not in article
    assert "list_ticker" not in article
    assert "ZZZZ" not in json.dumps(article)
    assert body["detail_ticker"] == "QXAE"
    assert "ZZZZ" not in body["body_markdown"]
    assert accept["lineage_id"] == 7
    assert accept["role"] == "entry"
    assert result["summary"]["fetched"] == 1
    assert result["warningSummary"]["confirmation_required"] == [{
        "symbol": "ZZZZ",
        "role": "entry",
        "event_anchor_date": "2054-07-15",
        "url": (
            "https://seekingalpha.com/alpha-picks/articles/"
            "9500133-stock-buy"
        ),
        "article_id": "9500133",
        "lineage_id": 7,
        "replace_link_id": None,
        "warnings": ["date_mismatch"],
        "candidate": {"article_id": "9500133", "published_date": "2054-07-12"},
    }]


def test_capture_success_survives_nested_reconciliation_failure():
    result = _run_background(
        _DETAIL_FLOW_SETUP
        + r"""
        sendNativeMessage2 = async function (message) {
          if (message.action === "save_articles_meta") {
            return {
              status: "ok", saved: 1,
              need_content: [{
                article_id: "a1", url: "https://seekingalpha.com/alpha-picks/articles/1-a",
                provider_comments_count: 0,
              }],
              need_comments: [], unresolved_symbols: [],
              reconciliation: { status: "ok", enrichment: [] },
            };
          }
          if (message.action === "save_article_content") {
            return {
              ok: true, comment_scan_usable: true,
              reconciliation: { status: "failed", error_code: "reconciliation_failed" },
            };
          }
          return { status: "ok", unresolved_symbols: [], review_queue: { total: 0, events: [] } };
        };
        return await doDetailFetch(1, [], "quick");
        """
    )
    assert result["fetched"] == 1
    assert result["failed"] == 0
    assert result["reconciliation_failed"] == 1


def _combined_capture_result(entry: str, save_result: dict, *, provider_count=70):
    return _run_background(
        _DETAIL_FLOW_SETUP
        + "var entry = " + json.dumps(entry) + ";"
        + "var saveResult = " + json.dumps(save_result) + ";"
        + "var providerCount = " + json.dumps(provider_count) + ";"
        + r"""
        var articleId = "9500133";
        var articleUrl = "https://seekingalpha.com/alpha-picks/articles/9500133-fixture";
        var comments = saveResult.prepared_comments > 0 ? [{
          comment_id: "c1", commenter: "Reader", comment_text: "Retained comment",
          comment_date: "2054-07-18T12:00:00Z", parent_comment_id: null, upvotes: 0,
        }] : [];
        injectCommentsScraper = async function () { return { comments: comments }; };
        cleanupCollectorTabs = async function () {};
        registerCollectorTab = async function () {};
        unregisterCollectorTab = async function () {};
        chrome.tabs.remove = async function () {};
        chrome.tabs.create = async function () { return { id: 1 }; };
        sendNativeMessage2 = async function (message) {
          calls.push(message);
          if (message.action === "save_articles_meta") return {
            status: "ok", saved: 1, auto_upgrade: false,
            need_content: [{article_id: articleId, url: articleUrl,
                            provider_comments_count: providerCount}],
            need_comments: [], unresolved_symbols: [],
            reconciliation: {status: "ok", enrichment: []},
          };
          if (message.action === "save_article_content") return saveResult;
          if (message.action === "accept_reconciliation_link") return {status: "ok"};
          if (message.action === "audit_unresolved") return {
            status: "ok", unresolved_symbols: [], review_queue: {total: 0, events: []},
          };
          throw new Error("Unexpected native action: " + message.action);
        };
        var submissions = [];
        extensionTelemetryController = {
          async flush() { return []; },
          async submit(event) {
            submissions.push(event);
            return {delivery: "persisted", run_id: submissions.length};
          },
        };
        var job = await enqueueSaSyncJob({
          operation: entry === "manual" ? "alpha_picks_manual_fetch" : "alpha_picks_sync",
          mode: entry,
        }, async function (diagnostics) {
          if (entry === "manual") return await doManualFetch([{
            symbol: "QXAE", role: "entry", event_anchor_date: "2054-07-15",
            lineage_id: 7, url: articleUrl,
          }], diagnostics);
          return {
            current: {status: "ok"}, closed: {status: "ok"},
            details: await doDetailFetch(1, [], entry, diagnostics),
          };
        });
        return {summary: entry === "manual" ? job : job.details,
                diagnostics: submissions[0].extension_diagnostics,
                protocol: job.extension_run, submissions: submissions, calls: calls};
        """
    )


@pytest.mark.parametrize("entry", ["quick", "full", "backfill", "manual"])
@pytest.mark.parametrize(
    "scan_fields",
    [
        pytest.param({"comment_scan_usable": False}, id="unusable"),
        pytest.param({}, id="missing-usability"),
        pytest.param({"comment_scan_usable": None}, id="null-usability"),
        pytest.param({"comment_scan_usable": "true"}, id="non-boolean-usability"),
    ],
)
def test_combined_capture_reports_failed_comment_scan_without_losing_body(
    entry, scan_fields,
):
    result = _combined_capture_result(entry, {
        "status": "ok", "ok": True, "article_id": "9500133",
        "prepared_comments": 0, "net_new_comments": 0, "stored_comments_total": 62,
        "reconciliation": {"status": "ok"}, **scan_fields,
    })

    assert result["summary"]["fetched"] == 1
    assert result["summary"]["failed"] == 1
    expected_outcome = "failed" if entry == "manual" else "degraded"
    assert result["protocol"]["derived_outcome"] == expected_outcome
    assert result["protocol"]["db_status"] == "failed"
    assert result["protocol"]["healthy_anchor_eligible"] is False
    submission, = result["submissions"]
    assert submission["result"] == result["protocol"]
    assert result["protocol"]["phases"]["reconciliation"]["state"] == "complete"
    phase = "manual_fetch" if entry == "manual" else "article_details"
    assert result["protocol"]["phases"][phase]["state"] == "failed"
    diagnostic, = result["diagnostics"]["entries"]
    assert {key: value for key, value in diagnostic.items() if key != "occurred_at"} == {
        "stage": "content_parse", "reason_code": "comment_scan_failed",
        "target_kind": "article_comments", "target_ref": "9500133",
        "retryable": True, "attempt_count": 1,
    }
    assert result["diagnostics"]["omitted_count"] == 0
    assert len([call for call in result["calls"] if call["action"] == "save_article_content"]) == 1
    if entry == "manual":
        assert result["summary"]["accepted"] == 1
        assert len([call for call in result["calls"] if call["action"] == "accept_reconciliation_link"]) == 1
    else:
        assert result["summary"]["net_new_comments"] == 0
        assert result["summary"]["comments_refreshed"] == 0


@pytest.mark.parametrize("entry", ["quick", "full", "backfill", "manual"])
def test_combined_capture_accepts_usable_comments_with_no_net_new_rows(entry):
    result = _combined_capture_result(entry, {
        "status": "ok", "ok": True, "article_id": "9500133",
        "prepared_comments": 1, "net_new_comments": 0, "stored_comments_total": 1,
        "comment_scan_usable": True, "reconciliation": {"status": "ok"},
    })

    assert result["summary"]["fetched"] == 1
    assert result["summary"]["failed"] == 0
    assert result["protocol"]["derived_outcome"] == "complete"
    assert result["protocol"]["db_status"] == "succeeded"
    assert result["diagnostics"]["entries"] == []
    if entry == "manual":
        assert result["summary"]["accepted"] == 1
    else:
        assert result["summary"]["net_new_comments"] == 0


@pytest.mark.parametrize("entry", ["quick", "full", "backfill"])
def test_combined_capture_accepts_authoritative_zero_provider_comments(entry):
    result = _combined_capture_result(entry, {
        "status": "ok", "ok": True, "article_id": "9500133",
        "prepared_comments": 0, "net_new_comments": 0, "stored_comments_total": 0,
        "comment_scan_usable": True, "reconciliation": {"status": "ok"},
    }, provider_count=0)

    assert result["summary"]["fetched"] == 1
    assert result["summary"]["failed"] == 0
    assert result["protocol"]["derived_outcome"] == "complete"
    assert result["diagnostics"]["entries"] == []
    save, = [call for call in result["calls"] if call["action"] == "save_article_content"]
    assert save["provider_comments_count"] == 0
    assert save["comments"] == []


@pytest.mark.parametrize("entry", ["quick", "full", "backfill", "manual"])
def test_combined_capture_storage_failure_does_not_add_a_comment_scan_failure(entry):
    result = _combined_capture_result(entry, {
        "status": "error", "error_code": "database_busy", "retryable": True,
    })

    assert result["summary"]["fetched"] == 0
    assert result["summary"]["failed"] == 1
    diagnostic, = result["diagnostics"]["entries"]
    assert diagnostic["stage"] == "local_persistence"
    assert diagnostic["reason_code"] == "database_busy"
    assert diagnostic["target_kind"] == "article_detail"
    assert not any(call["action"] == "accept_reconciliation_link" for call in result["calls"])


def test_comment_refresh_settles_after_ready_before_scrolling():
    result = _run_background(
        r"""
        var events = [];
        sendProgress = function () {};
        sleep = async function () {};
        chrome.tabs.update = async function () {};
        waitForTabLoad = async function () {};
        waitForArticlesReady = async function () { return { ok: true }; };
        scrollToLoadAll = async function () {};
        injectArticlesListScraper = async function () {
          return [{ article_id: "a1", url: "https://seekingalpha.com/alpha-picks/articles/1-a" }];
        };
        waitForArticleReady = async function () {
          events.push("ready");
          return { ok: true };
        };
        settleArticleBeforeScroll = async function () { events.push("settled"); };
        beginArticleCapture = async function () { return {assert:async()=>{},close:async()=>{}}; };
        scrollToComments = async function () { events.push("scrolled"); return {}; };
        injectCommentsScraper = async function () { return { comments: [] }; };
        sendNativeMessage2 = async function (message) {
          if (message.action === "save_articles_meta") {
            return {
              status: "ok", saved: 1, need_content: [],
              need_comments: [{ article_id: "a1", url: "https://seekingalpha.com/alpha-picks/articles/1-a" }],
              unresolved_symbols: [], reconciliation: { status: "ok", enrichment: [] },
            };
          }
          if (message.action === "save_comments_only") return {
            status: "ok", comment_scan_usable: true,
          };
          return { status: "ok", unresolved_symbols: [], review_queue: { total: 0, events: [] } };
        };
        await doDetailFetch(1, [], "quick");
        return events;
        """
    )

    assert result == ["ready", "settled", "scrolled"]


def test_comment_refresh_counts_only_usable_checkpointed_scan():
    result = _run_background(
        _DETAIL_FLOW_SETUP
        + r"""
        scrollToComments = async function () {
          return {
            stop_reason: "stable_bottom", stable_bottom_rounds: 5,
            comments_loaded: 0, rounds: 5, elapsed_ms: 10,
          };
        };
        sendNativeMessage2 = async function (message) {
          calls.push(message);
          if (message.action === "save_articles_meta") return {
            status: "ok", saved: 1, need_content: [],
            need_comments: [{
              article_id: "a1", url: "https://seekingalpha.com/alpha-picks/articles/1-a",
              provider_comments_count: 12,
            }],
            unresolved_symbols: [], reconciliation: {status: "ok", enrichment: []},
          };
          if (message.action === "save_comments_only") return {
            status: "ok", comment_scan_usable: false, net_new_comments: 0,
          };
          return {status: "ok", unresolved_symbols: [], review_queue: {total: 0, events: []}};
        };
        var summary = await doDetailFetch(1, [], "quick");
        return {calls: calls, summary: summary};
        """
    )
    save = next(
        item for item in result["calls"] if item["action"] == "save_comments_only"
    )
    assert save["provider_comments_count"] == 12
    assert save["comment_scan_mode"] == "quick"
    assert save["comment_scan_stop_reason"] == "stable_bottom"
    assert save["comment_scan_stable_bottom_rounds"] == 5
    assert result["summary"]["comments_refreshed"] == 0
    assert result["summary"]["failed"] == 1


def test_comment_scroll_reports_stable_bottom_evidence():
    result = _run_background(
        r"""
        sleep = async function () {};
        chrome.scripting.executeScript = async function () {
          return [{result: {
            comments: 12, atBottom: true, clicked: false, loading: false,
          }}];
        };
        var stable = await scrollToComments(1, {
          mode: "backfill", articleId: "a1",
        });

        chrome.scripting.executeScript = async function () {
          return [{result: {
            comments: 12, atBottom: true, clicked: false, loading: true,
          }}];
        };
        var loading = await scrollToComments(1, {
          mode: "backfill", articleId: "a2",
        });

        var counts = [1, 1, 2, 2, 2, 2, 2, 2];
        var index = 0;
        chrome.scripting.executeScript = async function () {
          var count = counts[Math.min(index, counts.length - 1)];
          index += 1;
          return [{result: {
            comments: count, atBottom: true, clicked: false, loading: false,
          }}];
        };
        var growth = await scrollToComments(1, {
          mode: "backfill", articleId: "a3",
        });
        return {stable: stable, loading: loading, growth: growth};
        """
    )
    assert result["stable"]["stop_reason"] == "stable_bottom"
    assert result["stable"]["stable_bottom_rounds"] == 5
    assert result["stable"]["comments_loaded"] == 12
    assert result["loading"]["stop_reason"] in {"max_scrolls", "timeout"}
    assert result["loading"]["stable_bottom_rounds"] < 5
    assert result["growth"]["stop_reason"] == "stable_bottom"
    assert result["growth"]["stable_bottom_rounds"] == 5
    assert result["growth"]["rounds"] == 8


def test_article_settle_resets_to_top_and_waits_two_and_a_half_seconds():
    assert "async function settleArticleBeforeScroll" in BACKGROUND.read_text(
        encoding="utf-8"
    )
    result = _run_background(
        r"""
        var calls = [];
        chrome.scripting.executeScript = async function (request) {
          calls.push({
            kind: "script",
            tab_id: request.target.tabId,
            source: String(request.func),
          });
        };
        sleep = async function (milliseconds) {
          calls.push({ kind: "sleep", milliseconds: milliseconds });
        };
        await settleArticleBeforeScroll(17);
        return calls;
        """
    )

    assert result[0]["kind"] == "script"
    assert result[0]["tab_id"] == 17
    assert "scrollTo(0, 0)" in result[0]["source"]
    assert result[1] == {"kind": "sleep", "milliseconds": 2500}
