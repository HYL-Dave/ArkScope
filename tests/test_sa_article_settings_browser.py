"""Real Settings component with intercepted local API fixtures; no formal App."""

import json
from pathlib import Path
import socket
import subprocess
import time
import urllib.request

import pytest

ROOT = Path(__file__).resolve().parents[1]
DEFAULTS = {"max_articles_per_job": 0, "body_lookback_days": 0, "body_scope": "all_retained", "comment_scope": "current",
            "body_max_failures_per_item": 3, "body_retry_delay_seconds": 60,
            "comment_max_article_age_days": 60,
            "comment_recent_scan_seconds": 60,
            "comment_large_thread_count": 200, "quick_sync_budget_seconds": 120,
            "comment_repair_interval_seconds": 900, "comment_repair_budget_seconds": 300,
            "comment_repair_backoff_after": 3, "comment_repair_backoff_seconds": 7200,
    "comment_repair_no_progress_seconds": 60,
            "comment_repair_backoff_max_seconds": 86400,
            "comment_repair_window_start": "00:00", "comment_repair_window_end": "06:00"}
HTML = """<!doctype html><html><head><meta charset="utf-8"></head><body>
<main id="root" style="max-width:1080px;margin:24px auto;padding:16px;min-width:0"></main>
<script type="module">
import RefreshRuntime from '/@react-refresh';
RefreshRuntime.injectIntoGlobalHook(window);window.$RefreshReg$=()=>{};window.$RefreshSig$=()=>type=>type;
window.__vite_plugin_react_preamble_installed__=true;
window.arkscope={apiBase:location.origin};
const {default:React}=await import('/node_modules/.vite/deps/react.js');
const {default:{createRoot}}=await import('/node_modules/.vite/deps/react-dom_client.js');
const {default:i18n}=await import('/node_modules/.vite/deps/i18next.js');
const {initializeI18n}=await import('/src/i18n/resources.ts');
const {installUiTokens}=await import('/src/ui/tokens.ts');
await import('/src/styles.css');await import('/src/ui/primitives.css');await import('/src/settings/settings.css');
initializeI18n(i18n,new URL(location.href).searchParams.get('locale'));installUiTokens(document.documentElement);
const {SAArticleAcquisitionSection}=await import('/src/settings/SAArticleAcquisitionSection.tsx');
createRoot(document.getElementById('root')).render(React.createElement(SAArticleAcquisitionSection));
</script></body></html>"""


@pytest.fixture(scope="module")
def settings_origin(tmp_path_factory):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    log = tmp_path_factory.mktemp("sa-settings-vite") / "vite.log"
    with log.open("w") as output:
        process = subprocess.Popen(["node", str(ROOT / "node_modules/vite/bin/vite.js"), "--host", "127.0.0.1",
                                    "--port", str(port), "--strictPort"], cwd=ROOT / "apps/arkscope-web", stdout=output, stderr=subprocess.STDOUT)
        try:
            for _ in range(100):
                try:
                    with urllib.request.urlopen(origin, timeout=1):
                        break
                except OSError:
                    assert process.poll() is None, log.read_text()
                    time.sleep(.1)
            else:
                pytest.fail(log.read_text())
            yield origin
        finally:
            process.terminate()
            process.wait(timeout=10)


def goto_settings_fixture(page, url):
    """Complete cold module loading and the first React mount before UI assertions."""
    page.goto(url)
    page.locator("#root > *").first.wait_for(state="visible")


@pytest.mark.parametrize("locale", ["en", "zh-Hant"])
@pytest.mark.parametrize("width", [1440, 940, 720, 390])
def test_article_settings_layout_and_save(settings_origin, locale, width, tmp_path):
    from playwright.sync_api import expect, sync_playwright
    view = {"values": {**DEFAULTS, "body_lookback_days": 30, "comment_max_article_age_days": 30,
                       "comment_repair_interval_seconds": 28800, "comment_repair_budget_seconds": 600,
                       "comment_repair_window_end": "00:00"}, "defaults": DEFAULTS, "setting_source": "profile", "error_code": None}
    calls, errors = [], []
    def route(request):
        url = request.request.url
        if not url.startswith(settings_origin):
            pytest.fail("unexpected network access: " + url)
        if "/__article_settings" in url:
            request.fulfill(status=200, content_type="text/html", body=HTML)
        elif url.endswith("/sa/article-acquisition-settings"):
            calls.append(request.request.method)
            if request.request.method == "PUT":
                view.update(values=request.request.post_data_json, setting_source="profile")
            request.fulfill(json=view)
        elif url.endswith("/sa/body-recovery-status"):
            request.fulfill(json={"status": "ok", "state": "waiting", "counts": {"selected": 128, "saved": 18, "skipped": 1, "failed": 0, "pending": 109},
                                 "reason_code": "sa_company_pacing", "next_eligible_at": "2026-09-29T02:00:00+00:00"})
        elif url.endswith("/sa/comment-repair-status"):
            request.fulfill(json={"status": "ok", "pending_articles": 6, "cooling_articles": 1,
                "archived_articles": 7, "age_excluded_articles": 11,
                "cooling": [{"article_id": "synthetic-thread", "cooldown_until": "2026-10-09T02:00:00Z", "consecutive_no_yield": 3}],
                "cooling_omitted": 0, "next_eligible_at": None})
        else:
            request.continue_()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": width, "height": 1000}, timezone_id="Asia/Taipei")
        page.route("**/*", route)
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(settings_origin + "/__article_settings?locale=" + locale)
        try:
            page.locator(".sa-article-fields input").first.wait_for(timeout=15000)
        except Exception:
            pytest.fail(json.dumps({"errors": errors, "body": page.locator("body").inner_text()}))
        assert calls == ["GET"]
        expect(page.locator("#sa-comment-repair-timezone")).to_contain_text("Asia/Taipei")
        expect(page.locator(".sa-comment-repair-status")).to_contain_text("6 pending, including 1 paused" if locale == "en" else "6 篇待補，其中 1 篇暫緩")
        expect(page.locator(".sa-comment-repair-status")).to_contain_text("Archived and excluded: 7" if locale == "en" else "已封存，不再補抓：7 篇")
        expect(page.locator(".sa-comment-repair-status")).to_contain_text("Excluded by publication date: 11" if locale == "en" else "因發表日期不符而排除：11 篇")
        expect(page.locator(".sa-comment-repair-status")).to_contain_text("Pending; paused until" if locale == "en" else "待補，暫緩至")
        age = page.get_by_role("spinbutton", name="Track comments for how many days after publication? (0 = no limit)" if locale == "en" else "文章發表後，最多追蹤留言幾天？（0 不限）", exact=True)
        expect(age).to_have_value("30")
        expect(page.locator("#sa-comment-interval-note")).to_contain_text("8 hours" if locale == "en" else "8 小時")
        expect(page.locator("#sa-comment-budget-note")).to_contain_text("10 minutes" if locale == "en" else "10 分鐘")
        expect(page.locator("#sa-comment-age-note")).to_contain_text("day 31" if locale == "en" else "第 31 天")
        page.screenshot(path=str(tmp_path / f"article-trial-{locale}-{width}.png"), full_page=True)
        expect(age).to_have_attribute("min", "0")
        expect(age).to_have_attribute("max", "3650")
        age.fill("0")
        labels = ["Treat a thread as large at this many comments (0 = off)", "Time limit for the whole quick sync (seconds; 0 = no limit)",
                  "Minimum time between automatic backfills (seconds; 0 = off)", "Time limit per comment backfill (seconds; 0 = manual only)"] if locale == "en" else [
                  "多少則留言算大型討論串（0 停用）", "整輪快速同步的時間上限（秒；0 不限）", "兩次自動補抓至少相隔多久（秒；0 關閉）", "補抓一篇留言最多花多久（秒；0 僅限手動）"]
        for label in labels:
            page.get_by_role("spinbutton", name=label, exact=True).fill("0")
        page.get_by_label("Daily start time for automatic backfills" if locale == "en" else "每天允許自動補抓的開始時間", exact=True).fill("22:30")
        page.get_by_label("Daily end time for automatic backfills" if locale == "en" else "每天允許自動補抓的結束時間", exact=True).fill("05:45")
        page.locator(".sa-article-fields input").first.fill("128")
        page.get_by_role("spinbutton", name="Stop after this many failed attempts per article (0 = no limit)" if locale == "en" else "同一篇正文失敗幾次後停止（0 不限）", exact=True).fill("0")
        page.get_by_role("spinbutton", name="Wait before retrying the article text (seconds)" if locale == "en" else "正文抓取失敗後，等多久再試（秒）", exact=True).fill("37")
        page.get_by_role("spinbutton", name="Time limit per article for scanning recent comments (seconds; 0 = no limit)" if locale == "en" else "每篇文章快掃最新留言的時間上限（秒；0 不限）", exact=True).fill("37")
        expect(page.get_by_role("spinbutton", name="Recent comments retry delay (seconds; 0 = no delay)" if locale == "en" else "最近留言重試間隔（秒；0 為不額外延後）", exact=True)).to_have_count(0)
        page.get_by_role("button", name="Save article settings" if locale == "en" else "儲存文章設定", exact=True).click()
        page.wait_for_function("document.querySelector('.sa-article-settings button:nth-child(2)').disabled")
        assert view["values"]["max_articles_per_job"] == 128
        assert view["values"]["body_max_failures_per_item"] == 0
        assert view["values"]["body_retry_delay_seconds"] == 37
        assert view["values"]["comment_max_article_age_days"] == 0
        assert view["values"]["comment_recent_scan_seconds"] == 37
        assert "comment_recent_retry_seconds" not in view["values"]
        for key in ("comment_large_thread_count", "quick_sync_budget_seconds", "comment_repair_interval_seconds", "comment_repair_budget_seconds"):
            assert view["values"][key] == 0
        assert view["values"]["comment_repair_window_start"] == "22:30"
        assert view["values"]["comment_repair_window_end"] == "05:45"
        assert page.locator("progress").evaluate("n=>n.max") == 128
        assert page.locator(".sa-article-settings").evaluate("root=>[...root.querySelectorAll('input,select')].every(n=>n.getBoundingClientRect().height>=32)")
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        assert page.locator(".sa-comment-repair-status").evaluate("root=>[...root.querySelectorAll('li,span,code')].every(n=>n.scrollWidth<=n.clientWidth+1)")
        assert page.locator(".sa-article-settings").evaluate("""root=>[...root.querySelectorAll('label,input,select,button')].every(n=>{
          const r=n.getBoundingClientRect();return r.left>=0&&r.right<=innerWidth&&n.scrollWidth<=n.clientWidth+1;})""")
        page.screenshot(path=str(tmp_path / f"article-settings-{locale}-{width}.png"), full_page=True)
        assert errors == []
        browser.close()


@pytest.mark.parametrize("locale", ["en", "zh-Hant"])
@pytest.mark.parametrize("width", [1440, 390])
def test_extension_health_backlog_and_selected_progress(settings_origin, locale, width, tmp_path):
    from playwright.sync_api import expect, sync_playwright

    segment = {"key": "telemetry_last", "state": "warn", "code": "comment_backlog_pending",
               "outcome": "complete", "job_name": "sa_alpha_picks_refresh", "occurred_at": "2026-10-01T15:35:00Z",
               "comment_backlog": {"pending_articles": 2, "recovery_mode": "backfill"},
               "detail": "PLANTED_RAW_BACKLOG_MESSAGE"}
    health = {"chain_state": "degraded", "generated_at": "2026-10-01T15:36:00Z", "segments": [segment]}
    errors, unexpected, mutations, reads = [], [], [], []

    def route(request):
        url = request.request.url
        if url.startswith(settings_origin + "/__health_fixture_api/"):
            if request.request.method != "GET":
                mutations.append(request.request.method)
            if url.endswith("/sa/extension-health"):
                reads.append(url)
                request.fulfill(json=health)
            elif url.endswith("/profile/settings/ui-locale"):
                request.fulfill(json={"locale": locale, "source": "stored"})
            elif url.endswith("/sa/acquisition-status"):
                request.fulfill(json={"status": "ok", "paused_reason": None, "rate_limited": False,
                                      "capability_pauses": {}, "unfinished_task": None})
            else:
                request.fulfill(status=503, json={"detail": "Offline health fixture"})
        elif url.startswith(settings_origin + "/"):
            request.continue_()
        else:
            unexpected.append(url)
            request.abort()

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": width, "height": 1000})
            page.route("**/*", route)
            page.add_init_script("""
                window.arkscope={apiBase:location.origin+'/__health_fixture_api'};
                localStorage.setItem('arkscope.ui.locale.v1', %s);
                localStorage.setItem('arkscope.settings.activeGroup.v1','data_sync');
            """ % json.dumps(locale))
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(settings_origin, wait_until="networkidle")
            if width == 390:
                page.get_by_role("button", name="Open navigation" if locale == "en" else "開啟導覽", exact=True).click()
            page.get_by_role("button", name="Settings" if locale == "en" else "設定", exact=True).click()
            table = page.get_by_test_id("sa-health-scroll")
            row = table.locator("tbody tr").filter(has_text="Alpha Picks")
            expect(row).to_contain_text("Main sync complete" if locale == "en" else "主要同步完成")
            expect(row).to_contain_text("2 articles with comment repair pending" if locale == "en" else "2 篇文章留言待修復")
            expect(row).to_contain_text("Total comment coverage unverified" if locale == "en" else "全部留言涵蓋範圍尚未確認")
            assert row.locator(".ui-status-badge").get_attribute("data-state") == "partial"
            assert "PLANTED_RAW_BACKLOG_MESSAGE" not in table.inner_text()
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            table.evaluate("node=>node.scrollLeft=node.scrollWidth")
            table.screenshot(path=str(tmp_path / f"health-backlog-{locale}-{width}.png"))

            segment.update(code="capture_deferred", outcome="deferred",
                           comment_progress={"pending_articles": 1, "net_new_comments": 38, "stop_reasons": ["timeout"]})
            recheck = table.locator("..").get_by_role("button", name="Recheck" if locale == "en" else "重新檢查", exact=True)
            recheck.evaluate("node=>node.scrollIntoView({block:'center'})")
            page.evaluate("() => new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))")
            assert recheck.evaluate("""node=>{
                const r=node.getBoundingClientRect(), hit=document.elementFromPoint(r.left+r.width/2,r.top+r.height/2);
                const overlays=[...document.querySelectorAll('.shell-topbar,[role="tablist"],.sa-acquisition-notice')]
                    .filter(other=>other.getClientRects().length).map(other=>other.getBoundingClientRect());
                return r.top>=0&&r.bottom<=innerHeight&&r.left>=0&&r.right<=innerWidth&&node.contains(hit)
                    &&overlays.every(other=>r.left>=other.right||r.right<=other.left||r.top>=other.bottom||r.bottom<=other.top);
            }"""), "Recheck must be framed inside the viewport without sticky UI overlap"
            page.screenshot(path=str(tmp_path / f"health-recheck-{locale}-{width}.png"))
            recheck.click()
            expect(row).to_contain_text("38 net new comments stored" if locale == "en" else "已儲存 38 則新留言")
            expect(row).to_contain_text("1 article pending" if locale == "en" else "1 篇文章待續抓")
            expect(row).to_contain_text("2 articles with comment repair pending" if locale == "en" else "2 篇文章留言待修復")
            expect(row).not_to_contain_text("Main sync complete" if locale == "en" else "主要同步完成")
            assert row.locator(".ui-status-badge").get_attribute("data-state") == "partial"
            segment.update(state="fail", code="comment_backlog_pending", outcome="complete")
            recheck.click()
            expect(row.locator(".ui-status-badge")).to_have_attribute("data-state", "failed")
            expect(row).not_to_contain_text("Main sync complete" if locale == "en" else "主要同步完成")
            expect(row).to_contain_text("2 articles with comment repair pending" if locale == "en" else "2 篇文章留言待修復")
            assert len(reads) >= 3
            assert errors == unexpected == mutations == []
        finally:
            browser.close()
