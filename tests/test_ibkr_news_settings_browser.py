"""IBKR news Settings against an intercepted API, never a live sidecar."""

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
import {initializeI18n} from './src/i18n/resources';
import {installUiTokens} from './src/ui/tokens';
import {IBKRNewsSettingsSection} from './src/settings/IBKRNewsSettingsSection';
import {DataScheduleControlsProvider, DataScheduleTable, useSharedDataScheduleControls} from './src/settings/dataScheduleControls';
import {createSettingsReadCache} from './src/settings/settingsReadCache';
import './src/styles.css';
import './src/ui/primitives.css';
import './src/settings/settings.css';
initializeI18n(i18n,new URL(location.href).searchParams.get('locale'));
installUiTokens(document.documentElement);
const cache=createSettingsReadCache();
function Table(){return <DataScheduleTable controller={useSharedDataScheduleControls()} scope="non_macro"/>;}
createRoot(document.getElementById('root')).render(<>
  <IBKRNewsSettingsSection settingsReadCache={cache}/>
  <DataScheduleControlsProvider settingsReadCache={cache}><Table/></DataScheduleControlsProvider>
</>);
"""


@pytest.fixture(scope="module")
def news_settings_origin(tmp_path_factory):
    project = tmp_path_factory.mktemp("ibkr-news-settings-vite")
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
    (project / "news.jsx").write_text(HARNESS)
    (project / "index.html").write_text(
        '<!doctype html><html><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1"></head><body>'
        '<main id="root" style="max-width:1080px;margin:24px auto;padding:16px;min-width:0"></main>'
        '<script type="module" src="/news.jsx"></script></body></html>'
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


def settings_fixture():
    return {
        "settings": {"headline_initial_results": 50, "headline_timeout_seconds": 30, "body_timeout_seconds": 10,
            "request_retry_count": 1, "retry_delay_seconds": 2,
            "request_spacing_seconds": 0.5, "job_timeout_seconds": 3600,
            "provider_codes": ["DJ-N", "DJNL"]},
        "provider_snapshot": {
            "version": 1, "stage": "complete", "coverage": "incomplete",
            "counts_complete": False, "observed_at": "2026-10-04T01:00:00Z",
            "elapsed_seconds": 123, "gateway_lock_seconds": None, "attempts": 2,
            "discovered_providers": ["DJ-N", "FLY"], "selected_providers": ["DJ-N", "DJNL"],
            "requested_providers": ["DJ-N"], "outcomes": {},
            "committed_counts": {"articles_inserted": 3, "bodies_fetched": 2}, "deferred": {},
            "tickers": [{"ticker": "AAPL", "headline_seconds": 11, "qualification_seconds": 0.1,
                "body_seconds": 0.2, "pacing_seconds": 0.5}],
            "providers": [{"provider": "DJNL", "not_requested": 1}],
            "combined_requests": [{"providers": ["DJ-N", "FLY"], "completed": 1,
                "samples": 1, "median_seconds": 11, "p95_seconds": 11, "max_seconds": 11}],
            "failures": [{"stage": "headlines", "reason": "ibkr_news_request_timeout",
                "ticker": "AAPL", "providers": ["DJ-N"], "elapsed_seconds": 30,
                "attempts": 1, "ibkr_code": None}], "omitted_failure_count": 0,
        },
    }


@pytest.mark.parametrize("locale", ["en", "zh-Hant"])
@pytest.mark.parametrize("width,height", [(1440, 900), (390, 844)])
def test_news_settings_and_diagnostics_fit_offline(news_settings_origin, locale, width, height, tmp_path):
    from playwright.sync_api import expect, sync_playwright

    view = settings_fixture()
    result = {
        "source": "ibkr_news", "status": "partial", "ticker_count": 183,
        "collect": {"tickers_scanned": 101, "headline_incomplete_tickers": 1,
            "continuation": {"deferred_ticker_count": 83},
            "news_requests": {**view["provider_snapshot"], "counts_complete": True,
                "deferred": {"tickers": 83}}},
    }
    calls, errors, unexpected = [], [], []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": width, "height": height}, timezone_id="Asia/Taipei")
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.add_init_script("window.arkscope={apiBase:location.origin+'/__news_fixture'};")

            def route(request):
                url = request.request.url
                if url.startswith(news_settings_origin + "/__news_fixture/"):
                    method = request.request.method
                    path = url.removeprefix(news_settings_origin + "/__news_fixture")
                    calls.append({"method": method, "path": path, "body": request.request.post_data_json})
                    if path == "/news/settings/ibkr":
                        if method == "PUT":
                            view["settings"] = request.request.post_data_json
                        request.fulfill(json=view)
                    elif path == "/schedule" and method == "GET":
                        request.fulfill(json={"sources": {"ibkr_news": {
                            "label": "ibkr_news", "description": "", "ibkr": True,
                            "provider_fetch": True, "source_mode": "direct_local", "write_target": "market_data.db",
                            "source_badges": [], "enabled": True, "interval_minutes": 120,
                            "default_interval_minutes": 120, "running": False, "progress": None,
                            "last_attempt_at": "2026-10-04T01:00:00Z", "job_name": "collect.ibkr_news",
                            "durable_state": {"last_status": "partial", "last_error": "ibkr_news_partial",
                                "continuation": None, "last_attempt": "2026-10-04T01:00:00Z", "updated_at": "2026-10-04T01:02:03Z",
                                "last_result": result},
                            "last_result": result,
                        }}})
                    else:
                        unexpected.append(method + " " + path)
                        request.fulfill(status=503, json={"detail": "Offline fixture"})
                elif url.startswith(news_settings_origin + "/"):
                    request.continue_()
                else:
                    unexpected.append(url)
                    request.abort()

            page.route("**/*", route)
            page.goto(news_settings_origin + "?locale=" + locale)
            section = page.locator(".ibkr-news-settings")
            expect(section.locator('input[type="number"]')).to_have_count(7, timeout=15000)
            batch = section.get_by_role("spinbutton", name="Initial headline batch size (1-300)" if locale == "en" else "初始標題批次大小（1-300）", exact=True)
            expect(batch).to_have_value("50")
            expect(section.locator('[name="headline_timeout_seconds"]')).to_have_value("30")
            expect(section.locator('[data-provider="DJNL"]')).to_be_checked()
            badge = page.locator('.ds-last-run-summary .ui-status-badge')
            expect(badge).to_have_text(
                "Partially completed (attempted but incomplete: 1; not requested: 82)" if locale == "en"
                else "部分完成（已嘗試但不完整：1；未請求：82）"
            )
            assert badge.evaluate("""el => {
                const r = el.getBoundingClientRect(), p = el.closest('td').getBoundingClientRect();
                return r.left >= p.left && r.right <= p.right && el.scrollWidth <= el.clientWidth + 1;
            }""")
            job_details = page.locator('[data-ibkr-news-job-diagnostics]')
            expect(job_details).not_to_have_attribute("open", "")
            job_details.locator(":scope > summary").click()
            expect(job_details.locator('[data-ibkr-news-diagnostics]')).to_be_visible()
            labels = ("Attempted but incomplete tickers", "Not requested tickers") if locale == "en" else ("已嘗試但不完整標的", "未請求標的")
            for label, value in zip(labels, ("1", "82")):
                expect(job_details.get_by_text(label, exact=True).locator("xpath=following-sibling::dd[1]")).to_have_text(value)
            assert job_details.locator('dd').first.evaluate("el => el.getBoundingClientRect().width >= 100")
            assert job_details.locator('dt').filter(has_text="Deferred tickers" if locale == "en" else "待續標的").count() == 0
            screenshot_dir = Path(os.environ.get("ARKSCOPE_UI_SCREENSHOT_DIR", tmp_path))
            screenshot_dir.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(screenshot_dir / f"news-job-{locale}-{width}.png"), full_page=True)
            job_details.locator(":scope > summary").click()
            expect(section).to_contain_text("Not currently available" if locale == "en" else "目前不可用")
            expect(section).to_contain_text("Unmeasured" if locale == "en" else "未量測")
            expect(section.locator("details").first).not_to_have_attribute("open", "")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert section.locator("fieldset").first.evaluate("""box=>[...box.querySelectorAll('label,input')].every(n=>{
                const r=n.getBoundingClientRect(),p=box.getBoundingClientRect();
                return r.left>=p.left-1&&r.right<=p.right+1&&n.scrollWidth<=n.clientWidth+1;
            })""")
            screenshot_dir = Path(os.environ.get("ARKSCOPE_UI_SCREENSHOT_DIR", tmp_path))
            screenshot_dir.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(screenshot_dir / f"news-{locale}-{width}.png"), full_page=True)
            section.locator("details").first.locator("summary").first.click()
            expect(section).to_contain_text("DJ-N + FLY")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.screenshot(path=str(screenshot_dir / f"news-expanded-{locale}-{width}.png"), full_page=True)
            section.locator('[name="headline_timeout_seconds"]').fill("40")
            apply = section.get_by_role("button", name="Apply IBKR news settings" if locale == "en" else "套用 IBKR 新聞設定", exact=True)
            for invalid in ("0", "301", "1.5", ""):
                batch.fill(invalid)
                expect(apply).to_be_disabled()
            batch.fill("125")
            expect(apply).to_be_enabled()
            apply.click()
            expect(apply).to_be_disabled()
            writes = [call for call in calls if call["method"] == "PUT"]
            assert len(writes) == 1
            assert writes[0]["body"]["headline_timeout_seconds"] == 40
            assert writes[0]["body"]["headline_initial_results"] == 125
            assert writes[0]["body"]["provider_codes"] == ["DJ-N", "DJNL"]
            page.reload()
            expect(batch).to_have_value("125")
            assert errors == unexpected == []
        finally:
            (tmp_path / "network.json").write_text(json.dumps({"calls": calls, "errors": errors, "unexpected": unexpected}, indent=2))
            browser.close()
