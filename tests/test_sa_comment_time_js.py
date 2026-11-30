"""Offline JS event evidence, independent of legacy comment identity."""

from datetime import datetime
from html import escape
import json
import os
from pathlib import Path
import subprocess

import pytest

from tests.sa_scope_fixtures import accepted_article_scope
from tests.test_sa_comment_backfill_backend import backend, scan, seed


ROOT = Path(__file__).resolve().parents[1]
EXTENSION = ROOT / "extensions" / "sa_alpha_picks"
VECTORS = json.loads((ROOT / "tests/fixtures/sa_comment_time_vectors.json").read_text())
TIME_KEYS = {
    "comment_event_at", "comment_event_source", "comment_event_raw",
    "comment_event_observed_at", "comment_event_browser_timezone",
}
ZONES = ["Asia/Taipei", "UTC", "America/New_York"]


def evidence(**changes):
    return VECTORS["defaults"] | changes


def node(script, payload=None, *, timezone="UTC"):
    run = subprocess.run(
        ["node", "-e", script, json.dumps(payload)], cwd=ROOT,
        env={**os.environ, "TZ": timezone}, capture_output=True, text=True,
        timeout=30, check=False,
    )
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


NORMALIZE_RUNNER = r"""
const fs = require('node:fs');
const file = './extensions/sa_alpha_picks/comment_time.js';
const api = fs.existsSync(file) ? require(file) : null;
process.stdout.write(JSON.stringify(JSON.parse(process.argv[1]).map(
  value => api ? api.normalizeCommentTime(value) : null)));
"""


def assert_vector(result, vector):
    wire = evidence(**vector["evidence"])
    assert result is not None, "comment_time.js must expose normalizeCommentTime"
    assert set(result) == TIME_KEYS
    assert result["comment_event_at"] == vector["event_at"], vector["id"]
    assert result["comment_event_source"] == vector["source"], vector["id"]
    assert result["comment_event_raw"] == wire["raw"]
    assert result["comment_event_browser_timezone"] == wire["browser_timezone"]
    assert datetime.fromisoformat(result["comment_event_observed_at"]) == datetime.fromisoformat(
        wire["observed_at"].replace("Z", "+00:00")
    )


@pytest.mark.parametrize("timezone", ZONES)
@pytest.mark.parametrize("vector", VECTORS["cases"], ids=lambda case: case["id"])
def test_node_normalizes_shared_vectors_without_host_timezone(vector, timezone):
    result = node(NORMALIZE_RUNNER, [evidence(**vector["evidence"])], timezone=timezone)[0]
    assert_vector(result, vector)


@pytest.mark.parametrize("mutation,reason", [
    ({"version": True}, "unknown_invalid"),
    ({"version": 2}, "unknown_invalid"),
    ({"kind": "native_createdOn"}, "unknown_invalid"),
    ({"raw": "x" * 161}, "unknown_invalid"),
    ({"raw": 1}, "unknown_invalid"),
    ({"event_at": "2026-01-01T00:00:00Z"}, "unknown_invalid"),
    ({"source": "native_created_on_v1"}, "unknown_invalid"),
    ({"validated": True}, "unknown_invalid"),
    ({"observed_at": "2026-10-13T00:30:00"}, "unknown_observation"),
    ({"observed_at": "2026-02-30T00:30:00Z"}, "unknown_observation"),
    ({"observed_at": "2026-08-25T09:38:00-04:60"}, "unknown_observation"),
    ({"observed_at": "2026-08-25T09:38:00-0460"}, "unknown_observation"),
    ({"observed_at": "x" * 65}, "unknown_observation"),
    ({"observed_at": None}, "unknown_observation"),
    ({"browser_timezone": "Invalid/Zone"}, "unknown_anchor"),
    ({"browser_timezone": "+08:00"}, "unknown_anchor"),
    ({"browser_timezone": "x" * 65}, "unknown_invalid"),
    ({"browser_timezone": None}, "unknown_anchor"),
])
def test_wire_rejects_claims_and_invalid_relative_anchors(mutation, reason):
    wire = evidence(raw="Yesterday, 9:00 AM") | mutation
    result = node(NORMALIZE_RUNNER, [wire])[0]
    assert result is not None, "comment time sidecar is missing"
    assert set(result) == TIME_KEYS
    assert result["comment_event_at"] is None
    assert result["comment_event_source"] == reason
    if "raw" in mutation:
        assert result["comment_event_raw"] is None
    if "observed_at" in mutation:
        assert result["comment_event_observed_at"] is None
    if "browser_timezone" in mutation:
        assert result["comment_event_browser_timezone"] is None


@pytest.mark.parametrize("raw", ["2026-08-25T09:38:04Z", "Aug 25, 2026, 9:38 AM"])
@pytest.mark.parametrize("zone", [None, "Invalid/Zone"])
def test_browser_anchor_is_not_required_for_offset_or_absolute(raw, zone):
    result = node(NORMALIZE_RUNNER, [evidence(raw=raw, browser_timezone=zone)])[0]
    assert result is not None, "comment time sidecar is missing"
    assert result["comment_event_at"] is not None
    assert result["comment_event_browser_timezone"] is None


@pytest.mark.parametrize("wire,reason", [(None, "unknown_missing"), ([], "unknown_invalid"),
                                         ("today", "unknown_invalid"), ({}, "unknown_invalid")])
def test_non_envelopes_fail_closed(wire, reason):
    result = node(NORMALIZE_RUNNER, [wire])[0]
    assert result is not None, "comment time sidecar is missing"
    assert result == {key: reason if key == "comment_event_source" else None for key in TIME_KEYS}


def test_commonjs_and_browser_exports_do_not_throw_on_hostile_evidence():
    result = node(r"""
      const fs = require('node:fs'), vm = require('node:vm');
      const path = './extensions/sa_alpha_picks/comment_time.js';
      if (!fs.existsSync(path)) { process.stdout.write('null'); } else {
        const api = require(path), context = vm.createContext({});
        vm.runInContext(fs.readFileSync(path, 'utf8'), context);
        const invalid = [undefined, Symbol(), 1n, new Date(),
          new Proxy({}, {ownKeys(){throw new Error('ownKeys');}}),
          {get version(){throw new Error('getter');}}];
        process.stdout.write(JSON.stringify({same: api === globalThis.SACommentTime,
          browser: typeof context.SACommentTime.normalizeCommentTime,
          results: invalid.map(value => api.normalizeCommentTime(value))}));
      }
    """)
    assert result is not None, "comment time sidecar is missing"
    assert result["same"] is True
    assert result["browser"] == "function"
    for item in result["results"]:
        assert set(item) == TIME_KEYS
        assert item["comment_event_at"] is None
        assert item["comment_event_source"] in {"unknown_missing", "unknown_invalid"}


@pytest.mark.parametrize("timezone", ZONES)
@pytest.mark.parametrize("browser_name", ["chromium", "firefox"])
def test_real_browser_normalizer_uses_same_vectors(browser_name, timezone):
    from playwright.sync_api import sync_playwright

    assert (EXTENSION / "comment_time.js").is_file(), "comment time sidecar is missing"
    with sync_playwright() as pw:
        browser = getattr(pw, browser_name).launch(headless=True)
        try:
            page = browser.new_page(timezone_id=timezone)
            page.route("**/*", lambda route: route.abort())
            page.set_content("<html><body></body></html>")
            page.add_script_tag(path=str(EXTENSION / "comment_time.js"))
            results = page.evaluate(
                "values => values.map(value => SACommentTime.normalizeCommentTime(value))",
                [evidence(**vector["evidence"]) for vector in VECTORS["cases"]],
            )
            for result, vector in zip(results, VECTORS["cases"], strict=True):
                assert_vector(result, vector)
        finally:
            browser.close()


def test_js_and_native_agree_on_all_five_fields():
    from src.sa.comment_time import normalize_comment_time

    wires = [evidence(**vector["evidence"]) for vector in VECTORS["cases"]]
    assert node(NORMALIZE_RUNNER, wires) == [normalize_comment_time(wire).fields() for wire in wires]


OBSERVED = "2026-10-13T00:30:00.000Z"
OFFSET_RAW = "2026-08-25T09:38:04.123456-04:00"
HEADERS = [f'<time datetime="{OFFSET_RAW}">Label</time>',
           "<span>Aug 25, 2026, 9:38 AM</span>", "<span>Yesterday, 12:22 PM</span>"]
LEGACY = {
    "Asia/Taipei": [("2026-08-25T21:38:04", "syn_o7a0tp"),
                    ("2026-08-25T09:38:00", "syn_x6n1ir"),
                    ("2026-10-12T12:22:00", "syn_g0sekp")],
    "UTC": [("2026-08-25T13:38:04", "syn_o39fcg"),
            ("2026-08-25T09:38:00", "syn_x6n1ir"),
            ("2026-10-12T12:22:00", "syn_g0sekp")],
    "America/New_York": [("2026-08-25T09:38:04", "syn_qj6kqx"),
                         ("2026-08-25T09:38:00", "syn_x6n1ir"),
                         ("2026-10-11T12:22:00", "syn_lrk5cm")],
}


def comment_row(header, *, name="Reader", text="Fixture comment text.", reply=False, footer=""):
    classes = "border-t-share-separator-thin" + (" pl-52" if reply else "")
    return (f'<div class="{classes}"><a href="/user/{escape(name)}">{escape(name)}</a>'
            f'{header}<div class="break-words">{text}</div>{footer}</div>')


DOM_SCRAPER = r"""
const {JSDOM} = require('jsdom'), fs = require('node:fs');
const input = JSON.parse(process.argv[1]);
const dom = new JSDOM(input.html, {runScripts:'outside-only'}), w = dom.window;
Object.defineProperty(w.HTMLElement.prototype, 'innerText', {get(){return this.textContent;}});
w.eval(`const RealDate=Date; globalThis.clockReads=0; globalThis.Date=class extends RealDate {
  constructor(...args){super(...(args.length ? args : [RealDate.parse(${JSON.stringify(input.observed)})
    + (${Boolean(input.tick)} ? clockReads++ : 0)]));}
};`);
if (input.noZone) w.Intl.DateTimeFormat = function(){throw new Error('zone unavailable');};
w.eval(fs.readFileSync('extensions/sa_alpha_picks/comment_time.js','utf8'));
const result = w.eval(fs.readFileSync('extensions/sa_alpha_picks/scrape_comments.js','utf8'));
process.stdout.write(JSON.stringify(input.tick ? {first:result.comments,
  second:w.__arkReadComments({includeDomIndex:true}).comments,clockReads:w.clockReads} : result.comments));
dom.window.close();
"""


def scrape(html, *, timezone="UTC", no_zone=False):
    return node(DOM_SCRAPER, {"html": html, "observed": OBSERVED, "noZone": no_zone}, timezone=timezone)


@pytest.mark.parametrize("timezone", ZONES)
def test_scraper_preserves_frozen_legacy_dates_ids_and_raw_evidence(timezone):
    comments = scrape("".join(comment_row(header) for header in HEADERS), timezone=timezone)
    assert [(row["comment_date"], row["comment_id"]) for row in comments] == LEGACY[timezone]
    for row, raw, kind in zip(comments, [OFFSET_RAW, "Aug 25, 2026, 9:38 AM", "Yesterday, 12:22 PM"],
                              ["dom_datetime", "header_text", "header_text"], strict=True):
        assert row.get("comment_time") == evidence(raw=raw, kind=kind, observed_at=OBSERVED,
                                                   browser_timezone=timezone)


@pytest.mark.parametrize("header,text,footer,kind,raw", [
    ("", '<time datetime="2026-08-25T09:38:04Z">Aug 25, 2026, 9:38 AM</time>', "", "unavailable", ""),
    ("", "Aug 25, 2026, 9:38 AM is quoted prose.", "", "unavailable", ""),
    ("", "Fixture comment text.", HEADERS[0], "unavailable", ""),
    ("", "Fixture comment text.", HEADERS[1], "unavailable", ""),
    ('<span> Aug 25, 2026, 9:38 AM </span>', "Fixture comment text.", "", "header_text", " Aug 25, 2026, 9:38 AM "),
    ('<time datetime="">Aug 25, 2026, 9:38 AM</time>', "Fixture comment text.", "", "header_text", "Aug 25, 2026, 9:38 AM"),
    ('<span>Aug 25, 2026</span>', "Fixture comment text.", "", "header_text", "Aug 25, 2026"),
    ('<time>3 hours ago</time>', "Fixture comment text.", "", "header_text", "3 hours ago"),
    ('<time datetime="not a timestamp">Aug 25, 2026, 9:38 AM</time>', "Fixture comment text.", "", "dom_datetime", "not a timestamp"),
    (f'<time datetime="{"x" * 161}">Label</time>', "Fixture comment text.", "", "unavailable", ""),
])
def test_scraper_only_emits_bounded_header_evidence(header, text, footer, kind, raw):
    row = scrape(comment_row(header, text=text, footer=footer))[0]
    assert row.get("comment_time") == evidence(raw=raw, kind=kind, observed_at=OBSERVED, browser_timezone="UTC")


def test_scraper_does_not_borrow_nested_reply_header():
    html = comment_row("", footer=comment_row(HEADERS[0], name="Reply", reply=True))
    root, reply = scrape(html)
    assert root.get("comment_time", {}).get("kind") == "unavailable"
    assert reply.get("comment_time", {}).get("raw") == OFFSET_RAW


def test_scraper_keeps_real_observation_when_browser_zone_is_unavailable():
    row = scrape(comment_row(HEADERS[0]), no_zone=True)[0]
    assert row.get("comment_time") == evidence(raw=OFFSET_RAW, kind="dom_datetime",
                                               observed_at=OBSERVED, browser_timezone=None)


def test_scraper_samples_one_real_observation_per_read_not_per_comment():
    result = node(DOM_SCRAPER, {"html": comment_row(HEADERS[0]) * 3, "observed": OBSERVED, "tick": True})
    assert result["clockReads"] == 2
    assert {row["comment_time"]["observed_at"] for row in result["first"]} == {OBSERVED}
    assert {row["comment_time"]["observed_at"] for row in result["second"]} == {"2026-10-13T00:30:00.001Z"}


@pytest.mark.parametrize("runtime", ["chrome-worker", "firefox-background"])
def test_background_contexts_expose_preview_without_changing_policy(runtime):
    from tests.test_sa_extension_reconciliation_flow import _run_background

    if runtime == "chrome-worker":
        result = _run_background("return typeof SACommentTime === 'undefined' ? null : "
                                 "SACommentTime.normalizeCommentTime(" + json.dumps(evidence()) + ");")
    else:
        result = node("""
          const fs = require('node:fs'), vm = require('node:vm');
          const directory = './extensions/sa_alpha_picks/';
          const scripts = JSON.parse(fs.readFileSync(directory+'manifest.firefox.json')).background.scripts;
          const context = vm.createContext({});
          for (const file of scripts) {
            if (file === 'background.js') break;
            vm.runInContext(fs.readFileSync(directory+file,'utf8'), context);
          }
          process.stdout.write(JSON.stringify(context.SACommentTime ?
            context.SACommentTime.normalizeCommentTime(JSON.parse(process.argv[1])) : null));
        """, evidence())
    assert_vector(result, VECTORS["cases"][0])


def test_background_injection_and_both_package_closures_include_sidecar(tmp_path):
    from tests.test_sa_extension_packaging import _load_builder
    from tests.test_sa_extension_reconciliation_flow import _run_background

    result = _run_background("""
      let request;
      chrome.scripting.executeScript = async options => {
        request = options;
        return [{result:{comments:[{comment_id:'fixture'}]}}];
      };
      const extracted = await injectCommentsScraper(19);
      return {request,extracted};
    """)
    assert result["extracted"] == {"comments": [{"comment_id": "fixture"}]}
    assert result["request"]["target"] == {"tabId": 19}
    files = result["request"]["files"]
    assert "comment_time.js" in files
    assert files.index("comment_time.js") < files.index("scrape_comments.js")
    builder = _load_builder()
    for manifest in ("manifest.json", "manifest.firefox.json"):
        graph = builder.discover_dependency_graph(EXTENSION, manifest_name=manifest)
        assert "comment_time.js" in graph.files
    output = tmp_path / "firefox"
    builder.build_firefox(EXTENSION, output)
    assert (output / "comment_time.js").read_bytes() == (EXTENSION / "comment_time.js").read_bytes()
    result = node("""
      const fs = require('node:fs'), vm = require('node:vm'), path = require('node:path');
      const input = JSON.parse(process.argv[1]), context = vm.createContext({});
      for (const file of input.files.filter(file => file !== 'scrape_comments.js')) {
        vm.runInContext(fs.readFileSync(path.join(input.output, file), 'utf8'), context);
      }
      process.stdout.write(JSON.stringify(context.SACommentTime.normalizeCommentTime(input.evidence)));
    """, {"files": files, "output": str(output), "evidence": evidence()})
    assert_vector(result, VECTORS["cases"][0])


@pytest.mark.parametrize("timezone", ZONES)
@pytest.mark.parametrize("browser_name", ["chromium", "firefox"])
def test_browser_to_native_store_replay_preserves_legacy_identity(backend, browser_name, timezone):
    from playwright.sync_api import sync_playwright
    from src import sa_capture_store as store
    from src.sa.comment_time import normalize_comment_time
    from src.sa_native_host import _normalize_comment_ids

    with sync_playwright() as pw:
        browser = getattr(pw, browser_name).launch(headless=True)
        try:
            page = browser.new_page(timezone_id=timezone)
            page.route("**/*", lambda route: route.abort())
            page.set_content("".join(comment_row(header) for header in HEADERS))
            page.evaluate("""observed => {
              const RealDate=Date;
              globalThis.Date=class extends RealDate {
                constructor(...args){super(...(args.length ? args : [observed]));}
              };
            }""", OBSERVED)
            page.add_script_tag(path=str(EXTENSION / "comment_time.js"))
            comments = page.evaluate((EXTENSION / "scrape_comments.js").read_text())['comments']
            assert [(row["comment_date"], row["comment_id"]) for row in comments] == LEGACY[timezone]
            assert all("comment_time" in row for row in comments)
            preview = page.evaluate("rows => rows.map(row => SACommentTime.normalizeCommentTime(row.comment_time))", comments)
            assert preview == [normalize_comment_time(row["comment_time"]).fields() for row in comments]
        finally:
            browser.close()

    seed(backend, count=3)
    old = [{key: value for key, value in row.items() if key != "comment_time"} for row in comments]
    scan(backend, comments=_normalize_comment_ids("a", old), count=3)

    def stored():
        with store.connect(backend._sa_db, read_only=True) as conn:
            return [dict(row) for row in conn.execute("SELECT * FROM sa_article_comments ORDER BY id")]

    before = stored()
    for _ in range(2):
        scan(backend, comments=_normalize_comment_ids("a", comments), count=3)
    after = stored()
    assert len(after) == len(before) == 3
    for prior, saved, expected in zip(before, after, preview, strict=True):
        assert tuple(saved[key] for key in ("id", "comment_id", "comment_date", "parent_comment_id")) == tuple(
            prior[key] for key in ("id", "comment_id", "comment_date", "parent_comment_id"))
        assert {key: saved[key] for key in TIME_KEYS} == expected
    scan(backend, comments=_normalize_comment_ids("a", old), count=3)
    assert [{key: row[key] for key in TIME_KEYS} for row in stored()] == preview
