"""IBKR schedule controls against intercepted API fixtures, never a sidecar."""

import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import time
import urllib.request

import pytest


ROOT = Path(__file__).resolve().parents[1]
HARNESS = """
import React from 'react';
import {createRoot} from 'react-dom/client';
import i18n from 'i18next';
import {getProvidersHealth} from './src/api';
import {initializeI18n} from './src/i18n/resources';
import {installUiTokens} from './src/ui/tokens';
import {DataScheduleControlsProvider, DataScheduleTable, useSharedDataScheduleControls} from './src/settings/dataScheduleControls';
import {createSettingsReadCache} from './src/settings/settingsReadCache';
import './src/styles.css';
import './src/ui/primitives.css';
import './src/settings/settings.css';
initializeI18n(i18n,new URL(location.href).searchParams.get('locale'));
installUiTokens(document.documentElement);
function Table() {
  const controller=useSharedDataScheduleControls();
  React.useEffect(()=>{getProvidersHealth().then(({jobs})=>controller.replaceJobFacts(jobs));},[]);
  window.__reloadSchedule=controller.reloadSchedule;
  return <DataScheduleTable controller={controller} scope="non_macro"/>;
}
createRoot(document.getElementById('root')).render(
  <DataScheduleControlsProvider settingsReadCache={createSettingsReadCache()}><Table/></DataScheduleControlsProvider>
);
"""


@pytest.fixture(scope="module")
def watchdog_origin(tmp_path_factory):
    # Follow the existing isolated Settings HMR harness: copied sources and cache.
    project = tmp_path_factory.mktemp("watchdog-settings-vite")
    web = ROOT / "apps/arkscope-web"
    shutil.copytree(web / "src", project / "src")
    for name in ("package.json", "tsconfig.json", "vite.config.ts"):
        shutil.copy2(web / name, project / name)
    modules = Path(os.environ.get("ARKSCOPE_TEST_NODE_MODULES", ROOT / "node_modules"))
    (project / "node_modules").symlink_to(modules, target_is_directory=True)
    (project / "offline.config.mjs").write_text(
        'import config from "./vite.config.ts";\n'
        'export default {...config, cacheDir:"./.vite"};\n'
    )
    (project / "watchdog.jsx").write_text(HARNESS)
    (project / "index.html").write_text(
        '<!doctype html><html><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1"></head><body>'
        '<main id="root" style="max-width:1080px;margin:24px auto;padding:16px;min-width:0"></main>'
        '<script type="module" src="/watchdog.jsx"></script></body></html>'
    )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    log = project / "vite.log"
    with log.open("w") as output:
        process = subprocess.Popen(
            ["node", str(modules / "vite/bin/vite.js"), "--config", "offline.config.mjs",
             "--host", "127.0.0.1", "--port", str(port), "--strictPort"],
            cwd=project, stdout=output, stderr=subprocess.STDOUT,
        )
        try:
            for _ in range(100):
                try:
                    with urllib.request.urlopen(origin, timeout=1):
                        break
                except OSError:
                    assert process.poll() is None, log.read_text()
                    time.sleep(0.1)
            else:
                pytest.fail(log.read_text())
            yield origin
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)


def schedule_fixture():
    def source(id, **overrides):
        return {
            "label": id, "description": "fixture", "ibkr": id.startswith("ibkr_"),
            "provider_fetch": True, "source_mode": "direct_local", "write_target": "market_data.db",
            "source_badges": [], "enabled": True, "interval_minutes": 60, "default_interval_minutes": 60,
            "running": False, "progress": None, "last_attempt_at": "2026-10-03T01:00:00Z",
            "last_result": None, "job_name": f"collect.{id}",
            "durable_state": {"last_status": "succeeded", "last_error": None, "continuation": None,
                              "last_attempt": "2026-10-03T01:00:00Z", "updated_at": "2026-10-03T01:01:00Z"},
            **overrides,
        }
    return {"sources": {
        "ibkr_prices": source("ibkr_prices", running=True,
            progress={"done": 9, "total": 183, "current": "AMAT", "stage": "history"},
            durable_state={"last_status": "running", "last_error": None, "continuation": None,
                "last_attempt": "2026-10-03T01:00:00Z", "updated_at": "2026-10-03T01:00:00Z",
                "running_for_seconds": 907, "running_stale": True}),
        "ibkr_news": source("ibkr_news", last_result={"source": "ibkr_news", "status": "skipped",
            "reason_code": "ibkr_gateway_busy", "reason": "PRIVATE_PROVIDER_LOG",
            "blocked_by": {"job_name": "collect.ibkr_prices", "source": "ibkr_prices", "pid": 123,
                "started_at": "2026-10-03T01:00:00Z", "acquired_at": "2026-10-03T01:00:01Z", "run_id": 456}}),
        "polygon_news": source("polygon_news"),
    }}


def intercept_schedule(page, origin, schedule, calls, unexpected, jobs=None):
    page.add_init_script("window.arkscope={apiBase:location.origin+'/__watchdog_api'};")
    def route(request):
        url = request.request.url
        if url.startswith(origin + "/__watchdog_api/"):
            method = request.request.method
            path = url.removeprefix(origin + "/__watchdog_api")
            calls.append({"method": method, "path": path, "body": request.request.post_data_json})
            if path == "/schedule" and method == "GET":
                request.fulfill(json=schedule)
            elif path == "/providers/health" and method == "GET":
                request.fulfill(json={"generated_at": "2026-10-03T02:02:00Z", "providers": [],
                    "jobs": jobs if jobs is not None else {"collect.ibkr_news": {"status": "deferred"}},
                    "local_market": {"db_exists": False, "sync": {}}, "notes": []})
            elif path == "/schedule/ibkr_prices" and method == "PUT":
                schedule["sources"]["ibkr_prices"].update(request.request.post_data_json)
                schedule["sources"]["ibkr_prices"]["durable_state"]["running_stale"] = False
                request.fulfill(json={"source": "ibkr_prices", "enabled": True, "interval_minutes": 60,
                                      "job_timeout_seconds": schedule["sources"]["ibkr_prices"]["job_timeout_seconds"]})
            else:
                unexpected.append(method + " " + path)
                request.fulfill(status=503, json={"detail": "Offline watchdog fixture"})
        elif url.startswith(origin + "/"):
            request.continue_()
        else:
            unexpected.append(url)
            request.abort()
    page.route("**/*", route)


@pytest.mark.parametrize("locale", ["en", "zh-Hant"])
@pytest.mark.parametrize("width", [1440, 940, 720, 390])
def test_watchdog_deadline_save_and_status(watchdog_origin, locale, width, tmp_path):
    from playwright.sync_api import expect, sync_playwright

    schedule = schedule_fixture()
    calls, errors, unexpected = [], [], []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": width, "height": 900}, timezone_id="Asia/Taipei")
            page.on("pageerror", lambda error: errors.append(str(error)))
            intercept_schedule(page, watchdog_origin, schedule, calls, unexpected)
            page.goto(watchdog_origin + "?locale=" + locale)
            row = page.locator('[data-source-id="ibkr_prices"]')
            deadline = row.get_by_role("spinbutton", name="Total deadline" if locale == "en" else "總執行期限", exact=False)
            expect(deadline).to_have_value("1800", timeout=15000)
            expect(deadline).to_have_attribute("min", "1")
            expect(deadline).to_have_attribute("max", "86400")
            expect(page.locator('[data-source-id="ibkr_news"] input[type="number"]')).to_have_count(1)
            expect(row).to_contain_text("Elapsed: 15m 7s" if locale == "en" else "已執行：15 分 7 秒")
            expect(row.locator('[data-state="stale"]')).to_be_visible()
            expect(row).to_contain_text("Stage: Historical prices" if locale == "en" else "階段：歷史價格")
            expect(row.get_by_role("progressbar")).to_have_attribute("aria-valuenow", "9")
            blocked = page.locator('[data-source-id="ibkr_news"]')
            expect(blocked).to_contain_text("collect.ibkr_prices")
            expect(blocked).to_contain_text("Lock acquired:" if locale == "en" else "取得鎖定：")
            expect(blocked).to_contain_text("Started:" if locale == "en" else "開始時間：")
            expect(blocked).to_contain_text("Asia/Taipei")
            expect(blocked).to_contain_text("Last run succeeded" if locale == "en" else "上次成功")
            expect(blocked).not_to_contain_text("deferred")
            expect(page.locator("body")).not_to_contain_text("PRIVATE_PROVIDER_LOG")

            deadline.scroll_into_view_if_needed()
            for value in ("0", "1.5", "86401", ""):
                deadline.fill(value)
                save = row.get_by_role("button", name="Apply deadline" if locale == "en" else "套用執行期限", exact=False)
                expect(save).to_be_disabled()
                deadline.press("Enter")
                assert all(call["method"] == "GET" for call in calls)
            deadline.fill("3600")
            expect(save).to_be_enabled()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert row.locator("td").nth(2).evaluate("""cell=>[...cell.querySelectorAll('input,button,label')].every(n=>{
                const r=n.getBoundingClientRect(), p=cell.getBoundingClientRect();
                return r.left>=p.left && r.right<=p.right && n.scrollWidth<=n.clientWidth+1;
            })""")
            page.screenshot(path=str(tmp_path / f"deadline-{locale}-{width}.png"), full_page=True)
            if width == 720:
                deadline.press("Enter")
            else:
                save.click()
            expect(row.locator('[data-state="stale"]')).to_have_count(0)
            expect(deadline).to_have_value("3600")
            assert [call for call in calls if call["method"] != "GET"] == [
                {"method": "PUT", "path": "/schedule/ibkr_prices", "body": {"job_timeout_seconds": 3600}},
            ]
            expect(row.get_by_role("checkbox")).to_be_checked()
            expect(row.get_by_role("button", name="Run now" if locale == "en" else "立即執行", exact=False)).to_be_disabled()
            expect(row.locator('input[placeholder="60"]')).to_have_value("")
            status = row.locator(".ds-last-run-cell")
            status.scroll_into_view_if_needed()
            page.screenshot(path=str(tmp_path / f"status-{locale}-{width}.png"), full_page=True)
            assert errors == unexpected == []
        finally:
            (tmp_path / "network.json").write_text(json.dumps({"calls": calls, "errors": errors, "unexpected": unexpected}, indent=2))
            browser.close()


@pytest.mark.parametrize("locale", ["en", "zh-Hant"])
@pytest.mark.parametrize("width", [1440, 390])
def test_watchdog_persisted_skip_after_restart_yields_to_newer_activity(watchdog_origin, locale, width, tmp_path):
    from playwright.sync_api import expect, sync_playwright

    schedule = schedule_fixture()
    jobs = {}
    for index, source in enumerate(("ibkr_prices", "ibkr_news")):
        state = schedule["sources"][source]
        state.update(running=False, progress=None, last_result=None)
        previous_status = "succeeded" if source == "ibkr_prices" else "partial"
        state["durable_state"] = {"last_status": previous_status, "last_error": None,
            "continuation": None if previous_status == "succeeded" else {"deferred": ["AMAT"]},
            "last_attempt": "2026-10-03T01:00:00Z", "updated_at": "2026-10-03T01:01:00Z",
            "last_result": {"source": source, "status": previous_status}}
        owner = "ibkr_news" if source == "ibkr_prices" else "ibkr_prices"
        jobs[state["job_name"]] = {"id": 789 + index, "job_name": state["job_name"], "status": "deferred",
            "trigger_source": "scheduler", "payload": {"source": source}, "message": "ibkr_gateway_busy", "error": None,
            "started_at": "2026-10-03T02:01:00Z", "finished_at": "2026-10-03T02:01:01Z", "duration_ms": 1000,
            "created_at": "2026-10-03T02:01:00Z", "updated_at": "2026-10-03T02:01:01Z",
            "result": {"source": source, "status": "skipped", "reason_code": "ibkr_gateway_busy",
                "reason": "PRIVATE_PROVIDER_LOG", "blocked_by": {"job_name": "collect." + owner,
                    "source": owner, "pid": 123, "run_id": 456, "started_at": "2026-10-03T01:00:00Z",
                    "acquired_at": "2026-10-03T01:00:01Z"}}}
    calls, errors, unexpected = [], [], []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": width, "height": 900}, timezone_id="Asia/Taipei")
            page.on("pageerror", lambda error: errors.append(str(error)))
            intercept_schedule(page, watchdog_origin, schedule, calls, unexpected, jobs)
            page.goto(watchdog_origin + "?locale=" + locale)
            for source in ("ibkr_prices", "ibkr_news"):
                status = page.locator(f'[data-source-id="{source}"] .ds-last-run-cell')
                expect(status.locator('[data-state="blocked"]')).to_be_visible(timeout=15000)
                expect(status).to_contain_text("New trigger skipped" if locale == "en" else "新觸發已略過")
                expect(status).to_contain_text("collect.ibkr_news" if source == "ibkr_prices" else "collect.ibkr_prices")
                expect(status).to_contain_text("Lock acquired:" if locale == "en" else "取得鎖定：")
                expect(status).to_contain_text("Started:" if locale == "en" else "開始時間：")
                expect(status).to_contain_text("Asia/Taipei")
                expect(status).not_to_contain_text("deferred")
            prices = page.locator('[data-source-id="ibkr_prices"]')
            news = page.locator('[data-source-id="ibkr_news"]')
            expect(prices.locator('[data-state="ready"]')).to_be_visible()
            expect(news.locator('[data-state="partial"]')).to_be_visible()
            expect(news.get_by_role("button", name="Continue" if locale == "en" else "補抓", exact=False)).to_be_enabled()
            expect(page.locator("body")).not_to_contain_text("PRIVATE_PROVIDER_LOG")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            news.locator(".ds-last-run-cell").scroll_into_view_if_needed()
            page.screenshot(path=str(tmp_path / f"restart-{locale}-{width}.png"), full_page=True)

            schedule["sources"]["ibkr_prices"].update(running=True, progress={"done": 1, "total": 10, "current": "AMAT"})
            schedule["sources"]["ibkr_prices"]["durable_state"].update(
                last_status="running", last_attempt="2026-10-03T03:00:00Z", updated_at="2026-10-03T03:00:00Z")
            schedule["sources"]["ibkr_news"]["durable_state"].update(last_status="succeeded", continuation=None,
                last_result={"source": "ibkr_news", "status": "succeeded"},
                last_attempt="2026-10-03T03:00:00Z", updated_at="2026-10-03T03:01:00Z")
            page.evaluate("window.__reloadSchedule()")
            expect(prices.locator('[data-state="running"]')).to_be_visible()
            expect(news.locator('[data-state="ready"]')).to_be_visible()
            expect(page.locator('[data-state="blocked"]')).to_have_count(0)
            for row in (prices, news):
                expect(row.locator(".ds-last-run-cell")).not_to_contain_text("Gateway")
                expect(row.locator(".ds-last-run-cell")).not_to_contain_text("deferred")
            page.screenshot(path=str(tmp_path / f"newer-activity-{locale}-{width}.png"), full_page=True)
            assert all(call["method"] == "GET" for call in calls)
            assert errors == unexpected == []
        finally:
            (tmp_path / "network.json").write_text(json.dumps({"calls": calls, "errors": errors, "unexpected": unexpected}, indent=2))
            browser.close()


@pytest.mark.parametrize("locale", ["en", "zh-Hant"])
def test_watchdog_unknown_blocker_and_safe_indeterminate_progress(watchdog_origin, locale, tmp_path):
    from playwright.sync_api import expect, sync_playwright

    schedule = schedule_fixture()
    schedule["sources"]["ibkr_news"]["last_result"]["blocked_by"] = {
        "job_name": None, "source": None, "pid": None, "run_id": None, "started_at": None, "acquired_at": None,
    }
    schedule["sources"]["ibkr_prices"]["progress"] = {
        "done": 0, "total": 0, "current": "PRIVATE_PROVIDER_LOG", "stage": "qualification",
    }
    calls, errors, unexpected = [], [], []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 390, "height": 900})
            page.on("pageerror", lambda error: errors.append(str(error)))
            intercept_schedule(page, watchdog_origin, schedule, calls, unexpected)
            page.goto(watchdog_origin + "?locale=" + locale)
            blocked = page.locator('[data-source-id="ibkr_news"]')
            expect(blocked).to_contain_text("Unknown owner" if locale == "en" else "擁有者未知", timeout=15000)
            expect(blocked).not_to_contain_text("collect.ibkr_prices")
            row = page.locator('[data-source-id="ibkr_prices"]')
            expect(row).to_contain_text("Contract qualification" if locale == "en" else "合約確認")
            expect(row.get_by_role("progressbar")).to_have_count(0)
            expect(row).not_to_contain_text("0%")
            expect(page.locator("body")).not_to_contain_text("PRIVATE")
            blocked.locator(".ds-last-run-cell").scroll_into_view_if_needed()
            page.screenshot(path=str(tmp_path / f"unknown-owner-{locale}.png"), full_page=True)
            assert all(call["method"] == "GET" for call in calls)
            assert errors == unexpected == []
        finally:
            (tmp_path / "network.json").write_text(json.dumps({"calls": calls, "errors": errors, "unexpected": unexpected}, indent=2))
            browser.close()
