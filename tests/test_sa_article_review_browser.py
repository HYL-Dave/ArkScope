"""Isolated real UI with retained synthetic API responses; no live App or store."""

from io import BytesIO
import json
import logging
import os
from pathlib import Path
import socket
import subprocess
import time
from urllib.parse import parse_qs, urlparse
import urllib.request
from unittest.mock import Mock

from PIL import Image, ImageDraw
import pytest


def _launch_headless_chromium(browser_type):
    from playwright.sync_api import Error

    try:
        return browser_type.launch(headless=True)
    except Error as error:
        if "signal=SIGSEGV" not in str(error) and "Received signal 11 " not in str(error):
            raise
        logging.getLogger(__name__).warning("Headless Chromium crashed at launch; retrying once.")
    return browser_type.launch(headless=True)


@pytest.mark.parametrize("signature", ["signal=SIGSEGV", "Received signal 11 SEGV_MAPERR"])
def test_retry_crashed_chromium_start_once(signature):
    from playwright.sync_api import Error

    browser_type = Mock()
    browser = object()
    browser_type.launch.side_effect = [Error(signature), browser]
    assert _launch_headless_chromium(browser_type) is browser
    assert [call.kwargs for call in browser_type.launch.call_args_list] == [{"headless": True}] * 2
    last = Error(signature)
    browser_type.launch.side_effect = [Error(signature), last, browser]
    with pytest.raises(Error) as caught:
        _launch_headless_chromium(browser_type)
    assert caught.value is last
    assert browser_type.launch.call_count == 4


def test_no_retry_for_configuration_or_postlaunch_failure():
    from playwright.sync_api import Error

    browser_type = Mock()
    missing = Error("Executable doesn't exist")
    browser_type.launch.side_effect = missing
    with pytest.raises(Error) as caught:
        _launch_headless_chromium(browser_type)
    assert caught.value is missing
    browser_type.launch.assert_called_once()
    browser_type.launch.side_effect = None
    browser_type.launch.return_value.new_page.side_effect = AssertionError("page assertion")
    with pytest.raises(AssertionError, match="page assertion"):
        _launch_headless_chromium(browser_type).new_page()
    assert browser_type.launch.call_count == 2

ROOT = Path(__file__).resolve().parents[1]
TARGET = dict(level="stock", target_key="QXAT", identity_id="canonical", period_id="period")
LONG_REASON = "Retained analysis explains the supplied evidence without truncation. " * 40 + "END-OF-LONG-ANSWER"
HTML = """<!doctype html><html><head><meta charset="utf-8"></head><body>
<main id="root" style="max-width:1200px;margin:12px auto;padding:12px;min-width:0"></main>
<script type="module">
import RefreshRuntime from '/@react-refresh';
RefreshRuntime.injectIntoGlobalHook(window);window.$RefreshReg$=()=>{};window.$RefreshSig$=()=>type=>type;
window.__vite_plugin_react_preamble_installed__=true;
window.arkscope={apiBase:location.origin,apiToken:'synthetic-browser-grant'};
const {default:React}=await import('/node_modules/.vite/deps/react.js');
const {default:{createRoot}}=await import('/node_modules/.vite/deps/react-dom_client.js');
const {default:i18n}=await import('/node_modules/.vite/deps/i18next.js');
const {initializeI18n}=await import('/src/i18n/resources.ts');
const {installUiTokens}=await import('/src/ui/tokens.ts');
await import('/src/styles.css');await import('/src/ui/primitives.css');
initializeI18n(i18n,'zh-Hant');installUiTokens(document.documentElement);
const root=createRoot(document.getElementById('root'));
if(new URL(location.href).searchParams.get('surface')==='batch') {
 const {SAArticleReview}=await import('/src/SAArticleReview.tsx');
 root.render(React.createElement(SAArticleReview,{onClose:()=>root.unmount()}));
} else if(new URL(location.href).searchParams.get('surface')==='completion') {
 await import('/src/SAArticleReview.css');
 const {SAReviewCompletion}=await import('/src/SAReviewCompletion.tsx');
 root.render(React.createElement(SAReviewCompletion,{batchId:'batch',unitId:'unit',canTranslate:true,onClose:()=>root.unmount()}));
} else {
 const {SAArticleResearchSections}=await import('/src/SAArticleResearchSections.tsx');
 window.renderResearchFixture=target=>root.render(React.createElement(SAArticleResearchSections,{target}));
 window.renderResearchFixture({level:'stock',target_key:'QXAT',identity_id:'canonical',period_id:'period'});
}
</script></body></html>"""


@pytest.fixture(scope="module")
def review_origin(tmp_path_factory):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    log = tmp_path_factory.mktemp("review-ui-vite") / "vite.log"
    with log.open("w") as output:
        process = subprocess.Popen(["node", str(ROOT / "node_modules/vite/bin/vite.js"), "--host", "127.0.0.1",
            "--port", str(port), "--strictPort"], cwd=ROOT / "apps/arkscope-web", stdout=output, stderr=subprocess.STDOUT)
        try:
            for _ in range(150):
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


def research_row(section, newer, *, second=False):
    newer_section = "recent_background" if newer == "background" else "stock_analysis"
    date = "2026-10-20" if section == newer_section else "2026-01-02"
    title = "近期產業分析與訂單、毛利率及市場預期的交叉檢視" * 2
    return dict(relation_id=section + ("-next" if second else "-first"), article_id="article",
        title=title + ("後續頁" if second else ""), article_type="recap" if section != "stock_analysis" else "stock_buy",
        article_kinds=["analysis"], published_at=date, precision="date", target=TARGET,
        relationship="substantive_update" if section == "stock_analysis" else "incidental" if section == "incidental" else "background",
        scope="period", reason=LONG_REASON if section == "stock_analysis" and newer == "stock" else
            "本篇的市場與產業觀察是個股原始論點的重要補充，不改變持股事件。",
        keypoints=["圖表顯示訂單數據與收入的時間差，需要與原始分析一併核對。"],
        source="llm", human_protected=False, source_version_sha256="b" * 64,
        evidence_ref=dict(tool="get_sa_article_review_evidence", decision_id="decision"),
        source_ref=dict(tool="get_sa_article_detail", article_id="article"),
        **(dict(link_id=1, role="update", is_focus=True) if section == "stock_analysis" else {}))


@pytest.mark.parametrize("width,height", [(1440, 900), (390, 844)])
@pytest.mark.parametrize("newer", ["background", "stock"])
def test_peer_research_and_original_pixels(review_origin, width, height, newer, tmp_path):
    from playwright.sync_api import expect, sync_playwright
    calls, errors = [], []
    with Image.new("RGB", (240, 120), "white") as image, BytesIO() as output:
        draw = ImageDraw.Draw(image)
        draw.line([(20, 100), (70, 75), (130, 80), (220, 20)], fill="#126b46", width=4)
        draw.text((20, 8), "Synthetic: 10 / 20 / 40", fill="black")
        image.save(output, format="PNG")
        png = output.getvalue()

    def route(request):
        parsed = urlparse(request.request.url)
        assert request.request.url.startswith(review_origin), "external request from stored view"
        query = parse_qs(parsed.query)
        if parsed.path == "/__review_fixture":
            request.fulfill(content_type="text/html", body=HTML)
        elif parsed.path.endswith("/research"):
            assert request.request.method == "GET"
            calls.append((parsed.path, query))
            section = query["section"][0]
            offset = int(query.get("offset", ["0"])[0])
            target = TARGET
            result = research_row(section, newer, second=bool(offset))
            rows = [result]
            if parsed.path == "/sa/research":
                assert query["level"] == ["market"] and query["target_key"] == ["US"]
                assert not offset and not query.get("snapshot_id") and not query.get("q")
                target = dict(level="market", target_key="US")
                result.update(target=target, scope="market", title="Market scope: retained context")
                if section == "stock_analysis":
                    rows = []
            if offset:
                assert query["snapshot_id"] == [section + "-snapshot"]
            focus = dict(focus_contract_version=2, focus_periods=[dict(period_id="period",
                state="closed" if newer == "stock" else "current",
                focus_basis="exit_main" if newer == "stock" else "entry_main", articles=dict(
                    entry_main=None,
                    latest_analysis=dict(article_id="latest", title="Latest retained analysis " * 12 + "TITLE-END"),
                    exit_main=dict(article_id="exit", title="Exit explanation")))]) if (
                        section == "stock_analysis" and target == TARGET) else {}
            request.fulfill(json=dict(status="ok", section=section, target=target, snapshot_id=section + "-snapshot",
                rows=rows, **focus,
                pagination=dict(offset=offset, limit=5, total=6, next_offset=5 if not offset else None)))
        elif parsed.path.endswith("/evidence"):
            assert request.request.method == "GET"
            calls.append((parsed.path, query))
            offset = int(query.get("offset", ["0"])[0])
            if offset:
                assert query["snapshot_id"] == ["evidence-snapshot"]
            rows = [dict(kind="image", article_id="article", image_id="image", decoded_pixel_sha256="a" * 64,
                         width=240, height=120, pixel_format="RGBA")] if offset else [
                dict(kind="paragraph", article_id="article", paragraph_id="p1", text="保存的原文段落，與圖表數字一併核對。",
                     text_pagination=dict(offset=0, limit=1000, total=24, next_offset=None))]
            request.fulfill(json=dict(status="ok", snapshot_id="evidence-snapshot", rows=rows,
                pagination=dict(offset=offset, limit=1, total=2, next_offset=1 if not offset else None)))
        elif "/assets/" in parsed.path:
            assert request.request.method == "GET" and query["decision_id"] == ["decision"]
            assert request.request.headers.get("x-arkscope-token") == "synthetic-browser-grant"
            calls.append((parsed.path, query))
            request.fulfill(content_type="image/png", body=png)
        elif parsed.path.startswith("/sa/"):
            pytest.fail("unexpected API access: " + parsed.path)
        else:
            request.continue_()

    with sync_playwright() as pw:
        browser = _launch_headless_chromium(pw.chromium)
        try:
            page = browser.new_page(viewport=dict(width=width, height=height))
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route("**/*", route)
            page.goto(review_origin + "/__review_fixture", wait_until="networkidle")
            primary = page.locator('[data-research-section]:not([data-research-section="incidental"])')
            expect(primary).to_have_count(2)
            expected = "recent_background" if newer == "background" else "stock_analysis"
            expect(primary.first).to_have_attribute("data-research-section", expected)
            expect(primary.locator("time")).to_have_count(2)
            slots = page.locator(".sa-research-focus-fields")
            expect(slots.locator("dt")).to_have_count(3 if newer == "stock" else 2)
            expect(slots.locator("dd").first).not_to_contain_text("Latest retained")
            expect(slots.locator("dd").nth(1)).to_contain_text("Latest retained analysis")
            if newer == "stock":
                expect(slots.locator("dd").nth(2)).to_have_text("Exit explanationexit")
            styles = primary.locator("h3").evaluate_all("nodes => nodes.map(node => { const s=getComputedStyle(node); return [s.fontSize,s.fontWeight,s.color,s.opacity]; })")
            assert styles[0] == styles[1]
            if newer == "stock":
                assert LONG_REASON in primary.first.text_content()
            assert not any(query.get("section") == ["incidental"] for _, query in calls)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            if width > 700:
                for heading in primary.locator("h3").all():
                    box = heading.bounding_box()
                    assert box and 0 <= box["y"] < height
                for date in primary.locator("time").all():
                    assert date.bounding_box()["y"] < height
            else:
                expect(page.locator(".sa-research-section-nav")).to_be_visible()
                page.locator(".sa-research-section-nav button").last.click()
                assert all(primary.nth(index).is_visible() for index in range(2))
            output_dir = Path(os.environ.get("ARKSCOPE_UI_EVIDENCE_DIR", str(tmp_path)))
            output_dir.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(output_dir / f"research-{newer}-{width}.png"), full_page=True)
            primary.first.locator(".sa-research-pagination button").nth(1).click()
            expect(primary.first.locator("h4")).to_contain_text("後續頁")
            page.locator(".sa-research-incidental > button").click()
            incidental = page.locator('[data-research-section="incidental"]')
            incidental.locator('input[type="search"]').fill("圖表")
            incidental.locator('button[type="submit"]').click()
            expect(incidental.locator("h4")).to_be_visible()
            assert any(query.get("q") == ["圖表"] and query.get("section") == ["incidental"] for _, query in calls)
            primary.first.locator(".sa-research-actions button").first.click()
            evidence = page.locator(".sa-review-evidence")
            expect(evidence.locator("blockquote")).to_contain_text("保存的原文段落")
            expect(evidence.locator('button[aria-label="下一頁"]')).to_have_count(0)
            raster = evidence.locator("img")
            expect(raster).to_be_visible()
            assert raster.evaluate("image => image.naturalWidth === 240 && image.naturalHeight === 120")
            assert raster.get_attribute("src").startswith("blob:")
            page.screenshot(path=str(output_dir / f"evidence-{newer}-{width}.png"), full_page=True)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.evaluate("window.renderResearchFixture({level:'market',target_key:'US'})")
            expect(page.locator('[data-research-section="recent_background"] h4')).to_have_text("Market scope: retained context")
            expect(page.locator('[data-research-section="stock_analysis"] h4')).to_have_count(0)
            expect(page.locator(".sa-research-focus-fields")).to_have_count(0)
            expect(page.locator(".sa-review-evidence")).to_have_count(0)
            expect(page.locator(".sa-research-incidental > button")).to_have_attribute("aria-expanded", "false")
            assert not any(path == "/sa/research" and query["section"] == ["incidental"] for path, query in calls)
            expect(page.locator(".sa-research")).not_to_contain_text("QXAT")
            assert not errors
        finally:
            browser.close()


@pytest.mark.parametrize("width,height", [(1440, 900), (390, 844)])
@pytest.mark.parametrize("adapter", ["openai_api", "chatgpt", "claude"])
def test_batch_preflight_start_layout_and_no_row_approval(review_origin, width, height, adapter, tmp_path):
    from playwright.sync_api import expect, sync_playwright
    from src.sa.article_review_rate_limit import retry_policy
    calls, errors = [], []
    pagination = dict(offset=0, limit=5, total=1, next_offset=None)
    event = dict(event_id="event", symbol="QXAT", company="完整原始分析與近期多標的背景內容", target=TARGET,
                 event_key=dict(lineage_id=70, period_id="period", role="entry", event_anchor_date="2026-10-15"))
    preflight = dict(status="ok", preflight_id="frozen", actor="operator", created_at="2026-10-21", expires_at="2099-10-21",
        transport_retry=retry_policy(adapter=adapter),
        article_calls=3, comparison_calls=1, total_calls=4, image_count=9, reusable_dossiers=0,
        reusable_comparisons=0, transfer_article_ids=["article-1", "article-2", "article-3"], missing_bodies=[],
        missing_images=["article-1"], scope=dict(mode="events"), before_images=[], claude_price_basis=None,
        usage=dict(input_bytes=5000, image_bytes=None, input_tokens=4_000_000, output_tokens=32000,
                   token_assurance="CONSERVATIVE", call_cost="unknown"), target="copy",
        route=dict(model="synthetic-model", provider="anthropic" if adapter == "claude" else "openai",
                   effort="medium", adapter=adapter,
                   auth_mode={"openai_api": "api_key", "chatgpt": "chatgpt_oauth", "claude": "claude_code_oauth"}[adapter],
                   status="fixture_passed", timeout_s=120, limits=dict(max_output_tokens=8000, max_context_bytes=32_000_000)))

    def route(request):
        parsed = urlparse(request.request.url)
        assert request.request.url.startswith(review_origin), "external request from batch UI"
        path, query = parsed.path, parse_qs(parsed.query)
        if path == "/__review_fixture":
            request.fulfill(content_type="text/html", body=HTML)
        elif path.startswith("/sa/article-review/"):
            method = request.request.method
            body = request.request.post_data_json if method == "POST" else None
            calls.append((method, path, body))
            if path.endswith("/runtime"):
                request.fulfill(json=dict(state="ready", reason_code=None, channels=[], can_write=True, can_spend=True))
            elif path.endswith("/capabilities"):
                request.fulfill(json=dict(actor="operator", can_write=True, can_spend=True, target="copy"))
            elif path.endswith("/selection"):
                request.fulfill(json=dict(status="ok", rows=[dict(target=TARGET)] if query["mode"] == ["targets"] else [event],
                    pagination=pagination, snapshot_id="selection"))
            elif path.endswith("/preflight"):
                assert method == "POST"
                request.fulfill(json=preflight)
            elif path.endswith("/batches") and method == "POST":
                assert body["policy"]["mode"] == "auto_eligible"
                assert body["policy"]["limits_mode"] == "per_request"
                assert not {"max_time_s", "max_input_tokens", "max_output_tokens"} & body["policy"].keys()
                assert body["policy"]["transport_retry_enabled"] is False
                assert body["policy"]["api_concurrency"] == (4 if adapter == "openai_api" else 1)
                assert "max_cost_usd" not in body["policy"]
                assert "allow_unknown_cost" not in body["policy"]
                request.fulfill(json=dict(batch_id="batch", state="ready"))
            elif path.endswith("/batches"):
                request.fulfill(json=dict(status="ok", rows=[dict(batch_id="history", state="completed")], pagination=pagination))
            elif path.endswith("/batches/batch"):
                request.fulfill(json=dict(status="ok", rows=[dict(unit_id="unit", article_ids=["article-1"], state="applied")],
                    execution=dict(state="completed", running=False,
                                   progress=dict(readings_saved=3, readings_total=3, completed=1, total=1)),
                    usage=dict(input_tokens=350, output_tokens=25), pagination=pagination))
            elif path.endswith("/batches/history"):
                request.fulfill(json=dict(status="ok", pagination=pagination,
                    execution=dict(state="completed", running=False, timing=dict(
                        started_at="2026-11-17T08:00:00Z", updated_at="2026-11-18T10:03:09Z", elapsed_seconds=93789)),
                    rows=[dict(unit_id=str(i), title=("Long retained title " * 35) + str(i), state="applied",
                               completion_ref=dict(unit_id=str(i), round_count=1, stop="validated"),
                               evidence_ref=dict(decision_id=str(i))) for i in range(5)]))
            elif "/completion/" in path:
                request.fulfill(json=dict(status="ok", text="Retained final answer", answer_status="validated",
                    completion=dict(unit_id="4", round_count=1, stop="validated"), model="synthetic-model"))
            elif path.endswith("/evidence"):
                request.fulfill(json=dict(status="ok", rows=[dict(kind="paragraph", text="Stored paragraph",
                    article_id="a1", paragraph_id="p1")], pagination=pagination))
            else:
                pytest.fail("unexpected review command: " + path)
        else:
            request.continue_()

    with sync_playwright() as pw:
        browser = _launch_headless_chromium(pw.chromium)
        try:
            page = browser.new_page(viewport=dict(width=width, height=height))
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route("**/*", route)
            page.goto(review_origin + "/__review_fixture?surface=batch", wait_until="networkidle")
            expect(page.get_by_role("dialog")).to_be_visible()
            assert not any(method == "POST" for method, _, _ in calls)
            page.locator("input[data-review-selection]").check()
            page.get_by_role("button", name="預覽批次", exact=True).click()
            expect(page.get_by_label("整批輸入 token 上限", exact=True)).to_have_count(0)
            expect(page.get_by_label("整批輸出 token 上限", exact=True)).to_have_count(0)
            expect(page.get_by_role("button", name="開始批次", exact=True)).to_be_enabled()
            toggle = page.get_by_label("自動重送傳輸請求", exact=True)
            concurrency = page.get_by_label("同時請求數", exact=True)
            expect(concurrency).to_have_value("4" if adapter == "openai_api" else "1")
            if adapter == "openai_api":
                expect(toggle).to_be_enabled()
                expect(concurrency).to_be_enabled()
            else:
                expect(toggle).to_be_disabled()
                expect(concurrency).to_be_disabled()
                expect(page.get_by_text("只適用 API 通道", exact=True)).to_be_visible()
                expect(page.get_by_text("速率拒絕：重送次數／總等待", exact=True)).to_have_count(0)
                expect(page.get_by_text("過載拒絕：重送次數／總等待", exact=True)).to_have_count(0)
            expect(page.locator(".sa-review-summary").first).to_contain_text("未知")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            bounds = page.locator(".sa-review-budget input").evaluate_all("nodes => nodes.map(n => { const r=n.getBoundingClientRect(); const p=n.parentElement.getBoundingClientRect(); return r.left >= p.left && r.right <= p.right + 1; })")
            assert bounds and all(bounds)
            output_dir = Path(os.environ.get("ARKSCOPE_UI_EVIDENCE_DIR", str(tmp_path)))
            output_dir.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(output_dir / f"batch-preview-{adapter}-{width}.png"), full_page=True)
            page.get_by_role("button", name="開始批次", exact=True).click()
            confirmation = page.get_by_role("dialog", name="確認執行批次")
            if adapter == "openai_api":
                expect(confirmation).to_contain_text("關閉")
                expect(confirmation).to_contain_text("1800")
            else:
                expect(confirmation).not_to_contain_text("重送次數／總等待")
            assert confirmation.evaluate("node => { const r=node.getBoundingClientRect(); return r.left >= 0 && r.right <= innerWidth && r.top >= 0 && r.bottom <= innerHeight && node.scrollWidth <= node.clientWidth + 1; }")
            assert not any(method == "POST" and path.endswith("/batches") for method, path, _ in calls)
            page.screenshot(path=str(output_dir / f"batch-start-confirm-{adapter}-{width}.png"), full_page=True)
            page.get_by_role("button", name="確認並開始", exact=True).click()
            expect(page.locator(".sa-review-results")).to_contain_text("已套用")
            assert sum(method == "POST" and path.endswith("/batches") for method, path, _ in calls) == 1
            assert not any("/relationships/" in path for _, path, _ in calls)
            expect(page.get_by_role("progressbar", name="已保存閱讀")).to_be_visible()
            expect(page.get_by_role("progressbar", name="已完成判斷")).to_have_attribute("value", "1")
            expect(page.get_by_text("輸入 token", exact=True)).not_to_be_visible()
            page.get_by_text("用量與執行明細", exact=True).click()
            expect(page.get_by_text("350", exact=True)).to_be_visible()
            page.get_by_role("button", name="已保存批次", exact=True).click()
            opened = page.get_by_role("button", name="開啟批次", exact=True)
            opened.click()
            heading = page.locator(".sa-review-progress h3")
            expect(heading).to_be_focused()
            assert heading.evaluate("n => { const r=n.getBoundingClientRect(); return r.top >= 0 && r.bottom < innerHeight; }")
            expect(page.get_by_text("26:03:09", exact=True)).to_be_visible()
            readonly_calls = len(calls)
            for label, expected in (("各輪回應", "Retained final answer"), ("依據", "Stored paragraph")):
                trigger = page.get_by_role("button", name=label, exact=True).last
                trigger.click()
                dialog = page.get_by_role("dialog", name=label, exact=True)
                expect(dialog).to_contain_text(expected)
                assert dialog.evaluate("n => {const r=n.getBoundingClientRect();return r.top>=0 && r.bottom<=innerHeight+1 && n.scrollTop===0;}")
                page.screenshot(path=str(output_dir / f"detail-{label}-{adapter}-{width}.png"))
                page.keyboard.press("Escape")
                expect(dialog).to_have_count(0)
                expect(trigger).to_be_focused()
            page.get_by_role("button", name="已保存批次", exact=True).click()
            expect(opened).to_be_focused()
            assert all(method == "GET" for method, _, _ in calls[readonly_calls:])
            assert not errors
        finally:
            browser.close()


@pytest.mark.parametrize("width,height", [(1440, 900), (390, 844)])
def test_parallel_progress_and_drain_control_fit(review_origin, width, height, tmp_path):
    from playwright.sync_api import expect, sync_playwright
    state, calls, errors = "ready", [], []
    pagination = dict(offset=0, limit=5, total=1, next_offset=None)
    def route(request):
        nonlocal state
        parsed = urlparse(request.request.url)
        assert request.request.url.startswith(review_origin)
        path = parsed.path
        if path == "/__review_fixture":
            request.fulfill(content_type="text/html", body=HTML)
        elif path.endswith("/runtime"):
            request.fulfill(json=dict(state="ready", reason_code=None, channels=[], can_write=True, can_spend=True))
        elif path.endswith("/capabilities"):
            request.fulfill(json=dict(actor="operator", can_write=True, can_spend=True, target="copy"))
        elif path.endswith("/selection"):
            request.fulfill(json=dict(status="ok", rows=[], pagination=pagination, snapshot_id="selection"))
        elif path.endswith("/batches"):
            request.fulfill(json=dict(status="ok", rows=[dict(batch_id="batch", state=state)], pagination=pagination))
        elif path.endswith("/batches/batch"):
            request.fulfill(json=dict(status="ok", rows=[], pagination=pagination,
                execution=dict(state=state, running=state == "ready", scheduler=dict(capacity=4,
                    in_flight=2 if state == "ready" else 0, queued_articles=8, queued_comparisons=10,
                    observed_account_capacity=2, waiting_for_budget=2 if state == "ready" else 0),
                    admission_blocks=[] if state == "ready" else ["review_model_access_rejected"],
                    progress=dict(readings_saved=4, readings_total=12, completed=3, total=14,
                    dependency_pending=1, transport_pending=1)),
                transport=dict(queue_seconds=17, inference_seconds=41, wait_seconds=5)))
        elif path.endswith("/stop"):
            assert request.request.method == "POST"
            assert set(request.request.post_data_json) == {"request_id"}
            calls.append(path)
            state = "stopped"
            request.fulfill(json=dict(batch_id="batch", state=state))
        elif path.startswith("/sa/"):
            pytest.fail("unexpected progress operation: " + path)
        else:
            request.continue_()
    with sync_playwright() as pw:
        browser = _launch_headless_chromium(pw.chromium)
        try:
            page = browser.new_page(viewport=dict(width=width, height=height))
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route("**/*", route)
            page.goto(review_origin + "/__review_fixture?surface=batch", wait_until="networkidle")
            page.get_by_role("button", name="開啟批次", exact=True).click()
            progress = page.locator(".sa-review-progress")
            expect(progress.locator("h3")).to_have_text("執行中")
            expect(progress.get_by_role("progressbar", name="已完成判斷")).to_have_attribute("value", "3")
            expect(progress.get_by_role("progressbar", name="已保存閱讀")).to_have_attribute("max", "12")
            expect(progress.get_by_text("最近觀察的帳號名額", exact=True)).not_to_be_visible()
            output = Path(os.environ.get("ARKSCOPE_UI_EVIDENCE_DIR", str(tmp_path)))
            output.mkdir(parents=True, exist_ok=True)
            expect(progress.locator("h3")).to_be_focused()
            expect(progress.get_by_role("progressbar", name="已完成判斷")).to_be_in_viewport()
            page.screenshot(path=str(output / f"parallel-overview-{width}.png"), full_page=True)
            progress.get_by_text("用量與執行明細", exact=True).click()
            expect(progress).to_contain_text("最近觀察的帳號名額")
            waiting = progress.get_by_text("等待預留資源的階段數", exact=True).locator("..")
            expect(waiting.locator("dd")).to_have_text("2")
            expect(progress).to_contain_text("等待中的請求不消耗 token")
            for metric in progress.locator("dl div").all():
                assert metric.evaluate("node => node.scrollWidth <= node.clientWidth + 1")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            progress.scroll_into_view_if_needed()
            page.screenshot(path=str(output / f"parallel-progress-{width}.png"), full_page=True)
            page.get_by_role("button", name="完成目前請求後停止", exact=True).click()
            expect(progress.locator("h3")).to_have_text("已停止，結果已保留")
            expect(progress).to_contain_text("可明確開始新批次或繼續批次以重試")
            expect(page.get_by_role("button", name="繼續批次", exact=True)).to_be_enabled()
            assert calls == ["/sa/article-review/batches/batch/stop"] and not errors
            page.screenshot(path=str(output / f"parallel-stopped-{width}.png"), full_page=True)
        finally:
            browser.close()


@pytest.mark.parametrize("outcome", ["completed", "content_failed"])
@pytest.mark.parametrize("width,height", [(1440, 900), (390, 844)])
def test_locally_blocked_completed_batch_can_resume_without_empty_retry_notice(review_origin, width, height, outcome, tmp_path):
    from playwright.sync_api import expect, sync_playwright
    state, calls, errors = "completed_with_exceptions", [], []
    resumed = False
    pagination = dict(offset=0, limit=5, total=1, next_offset=None)
    def route(request):
        nonlocal state, resumed
        path = urlparse(request.request.url).path
        assert request.request.url.startswith(review_origin)
        if path == "/__review_fixture":
            request.fulfill(content_type="text/html", body=HTML)
        elif path.endswith("/runtime"):
            request.fulfill(json=dict(state="ready", reason_code=None, channels=[], can_write=True, can_spend=True))
        elif path.endswith("/capabilities"):
            request.fulfill(json=dict(actor="operator", can_write=True, can_spend=True, target="copy"))
        elif path.endswith("/selection"):
            request.fulfill(json=dict(status="ok", rows=[], pagination=pagination, snapshot_id="selection"))
        elif path.endswith("/batches"):
            request.fulfill(json=dict(status="ok", rows=[dict(batch_id="batch", state=state)], pagination=pagination))
        elif path.endswith("/batches/batch"):
            rows = [dict(article_id="article-1", title="Retried article", dossier_state="failed",
                         reason_code="review_dossier_not_validated")] if resumed and outcome == "content_failed" else []
            request.fulfill(json=dict(status="ok", rows=rows, pagination=pagination, usage=dict(calls=int(resumed)),
                execution=dict(state=state, running=False,
                    admission_blocks=[] if resumed else ["review_model_access_rejected"],
                    admission_retry=dict(action="start", at="2026-11-12T00:00:00Z", reason_codes=[]))))
        elif path.endswith("/resume"):
            assert request.request.method == "POST"
            body = request.request.post_data_json
            assert body["acknowledge_uncertain_dispatch"] is False and body["request_id"]
            calls.append(path)
            resumed = True
            state = "completed" if outcome == "completed" else "completed_with_exceptions"
            request.fulfill(json=dict(batch_id="batch", state=state))
        elif path.startswith("/sa/"):
            pytest.fail("unexpected blocked-batch operation: " + path)
        else:
            request.continue_()
    with sync_playwright() as pw:
        browser = _launch_headless_chromium(pw.chromium)
        try:
            page = browser.new_page(viewport=dict(width=width, height=height))
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route("**/*", route)
            page.goto(review_origin + "/__review_fixture?surface=batch", wait_until="networkidle")
            page.get_by_role("button", name="開啟批次", exact=True).click()
            progress = page.locator(".sa-review-progress")
            expect(progress).to_contain_text("可明確開始新批次或繼續批次以重試")
            expect(progress).not_to_contain_text("最近一次明確授權的入場重試")
            resume = page.get_by_role("button", name="繼續批次", exact=True)
            expect(resume).to_be_enabled()
            assert not calls
            resume.scroll_into_view_if_needed()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            output = Path(os.environ.get("ARKSCOPE_UI_EVIDENCE_DIR", str(tmp_path)))
            output.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(output / f"blocked-completed-resume-{width}-{outcome}.png"), full_page=True)
            resume.click()
            expect(resume).to_have_count(0)
            expect(progress).not_to_contain_text("可明確開始新批次或繼續批次以重試")
            expect(progress.locator('[role="alert"]')).to_have_count(0)
            if outcome == "content_failed":
                expect(progress.locator(".sa-review-results")).to_contain_text("review_dossier_not_validated")
                page.screenshot(path=str(output / f"retry-content-failure-{width}.png"), full_page=True)
            assert calls == ["/sa/article-review/batches/batch/resume"] and not errors
        finally:
            browser.close()


@pytest.mark.parametrize("width,height", [(1440, 900), (390, 844)])
def test_capability_confirmation_is_bounded_and_explicit(review_origin, width, height, tmp_path):
    from playwright.sync_api import expect, sync_playwright
    calls, errors = [], []
    probe = dict(preview_id="a" * 64, status="preview", model="claude-fable-5-2", adapter="claude",
        effort="high", initial_calls=2, max_calls=6,
        provider_request_count="unknown", cost_usd=None, reason_code=None, dispatched_calls=0,
        calls_completed=0, completed_stages=0, requires_unknown_cost_confirmation=True,
        expires_at="2099-01-01T00:00:00Z",
        usage=dict(input_tokens=None, output_tokens=None, cost_usd=None))

    def route(request):
        path = urlparse(request.request.url).path
        assert request.request.url.startswith(review_origin)
        if path == "/__review_fixture":
            request.fulfill(content_type="text/html", body=HTML)
        elif path.endswith("/runtime"):
            request.fulfill(json=dict(state="ready", reason_code=None, can_write=True, can_spend=True,
                channels=[dict(adapter="claude", status="capability_check_available")]))
        elif path.endswith("/capabilities"):
            request.fulfill(json=dict(actor="desktop", can_write=True, can_spend=True,
                target="copy", requires_live_admission=True))
        elif path.endswith("/selection") or path.endswith("/batches"):
            assert request.request.method == "GET"
            request.fulfill(json=dict(status="ok", rows=[], snapshot_id="empty",
                pagination=dict(offset=0, limit=5, total=0, next_offset=None)))
        elif path.endswith("/capability-checks/preview"):
            assert request.request.method == "POST"
            calls.append("preview")
            request.fulfill(json=probe)
        elif path.endswith("/capability-checks"):
            assert request.request.method == "POST"
            assert request.request.post_data_json["preview_id"] == probe["preview_id"]
            calls.append("start")
            response = {**probe, "status": "passed", "dispatched_calls": 2,
                "completed_stages": 2, "calls_completed": 2,
                "usage": dict(input_tokens=200, output_tokens=80, cost_usd=.02)}
            if calls.count("start") == 2:
                response.update(status="unknown", reason_code="review_probe_transport_failed",
                    completed_stages=1, calls_completed=1, failure_stage="comparison", failure_attempt=1,
                    failure=dict(kind="response_structure", detail="claude_rate_limit_invalid", cleanup_confirmed=True))
            request.fulfill(json=response)
        elif path.startswith("/sa/"):
            pytest.fail("unexpected capability operation: " + path)
        else:
            request.continue_()

    with sync_playwright() as pw:
        browser = _launch_headless_chromium(pw.chromium)
        try:
            page = browser.new_page(viewport=dict(width=width, height=height))
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route("**/*", route)
            page.goto(review_origin + "/__review_fixture?surface=batch", wait_until="networkidle")
            assert not calls
            page.get_by_role("button", name="預覽能力檢查", exact=True).click()
            page.get_by_role("button", name="執行能力檢查", exact=True).click()
            confirmation = page.get_by_role("dialog", name="確認能力檢查", exact=True)
            expect(confirmation).to_be_visible()
            expect(confirmation).to_contain_text("claude-fable-5-2")
            expect(confirmation).to_contain_text("Claude 訂閱")
            expect(confirmation).to_contain_text("最少呼叫次數2")
            expect(confirmation).to_contain_text("最多呼叫次數6")
            expect(confirmation).not_to_contain_text("token")
            assert calls == ["preview"]
            assert confirmation.evaluate("node => { const r=node.getBoundingClientRect(); return r.left >= 0 && r.right <= innerWidth && r.top >= 0 && r.bottom <= innerHeight && node.scrollWidth <= node.clientWidth + 1; }")
            page.screenshot(path=str(tmp_path / f"capability-confirm-{width}.png"), full_page=True)
            confirmation.get_by_role("button", name="確認使用額度", exact=True).click()
            expect(page.locator(".sa-review-runtime")).to_contain_text("能力檢查已通過")
            expect(page.locator(".sa-review-runtime")).to_contain_text("0.02")
            assert calls == ["preview", "start"] and not errors
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.get_by_role("button", name="預覽能力檢查", exact=True).click()
            page.get_by_role("button", name="執行能力檢查", exact=True).click()
            page.get_by_role("dialog", name="確認能力檢查", exact=True).get_by_role(
                "button", name="確認使用額度", exact=True).click()
            panel = page.locator(".sa-review-runtime")
            expect(panel).to_contain_text("claude_rate_limit_invalid")
            expect(panel).to_contain_text("無法辨識供應商的額度通知")
            expect(panel).to_contain_text("請求結果不明")
            expect(panel).to_contain_text("輸入 token: 200")
            notice = panel.locator(".sa-review-notice")
            notice.scroll_into_view_if_needed()
            assert notice.evaluate("node => node.scrollWidth <= node.clientWidth + 1")
            page.screenshot(path=str(tmp_path / f"capability-failure-{width}.png"), full_page=True)
            assert calls == ["preview", "start", "preview", "start"] and not errors
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        finally:
            browser.close()


@pytest.mark.parametrize("width,height", [(1440, 900), (390, 844)])
def test_saved_feedback_and_complete_answer_without_text_paging(review_origin, width, height, tmp_path):
    from playwright.sync_api import expect, sync_playwright
    errors, calls = [], []
    fixes = ["gap_non_material_with_judgment_specific_reason", "assessment_insufficient_or_contradictory"]
    issue = dict(kind="gap_judgment", location="event_gap_assessments",
        rule="gap_impact_conflicts_with_judgment", gap_ref="gap-1", impact="material",
        judgments=["supported"], allowed_fixes=fixes)

    def route(request):
        parsed = urlparse(request.request.url)
        assert request.request.url.startswith(review_origin)
        if parsed.path == "/__review_fixture":
            request.fulfill(content_type="text/html", body=HTML)
        elif parsed.path.endswith("/reader/versions"):
            assert request.request.method == "POST"
            body = request.request.post_data_json
            assert body["kind"] == "translation"
            assert body["document"] == dict(kind="citation", batch="batch", unit="unit", round=1,
                                             ref="cite-3", snapshot_id="round-1")
            action = body["action"]
            route_info = dict(provider="anthropic", auth_mode="claude_code_oauth", model="translation-model", effort="high")
            version = dict(id="version", created_at="2026-11-20", parts=1, route=route_info, text="已保存的合成引文")
            if action=="list":
                request.fulfill(json={"versions":[]})
            elif action=="preview":
                calls.append("preview")
                request.fulfill(json=dict(ticket="one-confirmation", parts=1, confirmed_before=False, route=route_info))
            elif action=="confirm":
                assert body["ticket"] == "one-confirmation" and calls[-1] == "preview"
                calls.append("confirmed")
                request.fulfill(json=version)
            else:
                assert action=="read" and body["version"]=="version"
                request.fulfill(json=version)
        elif "/completion/" in parsed.path:
            assert request.request.method == "GET"
            query = parse_qs(parsed.query)
            if "source_ref" in query:
                assert query["source_ref"] == ["cite-3"] and query["snapshot_id"] == ["round-1"]
                request.fulfill(json=dict(status="ok",source=dict(ref="cite-3",kind="paragraph",article_id="article",title="Frozen article",
                    url="https://example.org/retained",before="Before: ",quote="Verified quotation",after=". After.")))
                return
            round_number = int(parsed.path.rsplit("/", 1)[1])
            assert query.get("full") == ["true"]
            calls.append(round_number)
            text = LONG_REASON if round_number == 0 else json.dumps(dict(reason="Retained corrected answer.", evidence=["cite-3"]))
            request.fulfill(json=dict(status="ok", snapshot_id=f"round-{round_number}", reference_ids=["cite-3"] if round_number else [],
                round=round_number, completion=dict(unit_id="unit", round_count=2, stop="validated"),
                model="synthetic-model", answer_status="failed" if round_number == 0 else "validated",
                response_status="completed", body_status="retained", text=text, text_pagination=None,
                feedback=dict(code="comparison_gap_material", locations=["gap_assessments"], issues=[issue])
                    if round_number == 0 else None))
        elif parsed.path.startswith("/sa/"):
            pytest.fail("unexpected completion access: " + parsed.path)
        else:
            request.continue_()

    with sync_playwright() as pw:
        browser = _launch_headless_chromium(pw.chromium)
        try:
            page = browser.new_page(viewport=dict(width=width, height=height))
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route("**/*", route)
            page.goto(review_origin + "/__review_fixture?surface=completion", wait_until="networkidle")
            page.get_by_text("補答回饋明細", exact=True).click()
            details = page.locator("details pre")
            expect(details).to_contain_text(issue["location"])
            expect(page.locator("details")).to_contain_text("缺口影響與判斷互相矛盾")
            expect(page.locator("details")).to_contain_text("將缺口標為非重大，並說明為何不影響此判斷")
            expect(page.locator("details")).to_contain_text("將評估改為資料不足或證據矛盾")
            for fix in fixes:
                expect(details).to_contain_text(fix)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            output_dir = Path(os.environ.get("ARKSCOPE_UI_EVIDENCE_DIR", str(tmp_path)))
            output_dir.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(output_dir / f"completion-feedback-{width}.png"), full_page=True)
            expect(page.locator(".sa-answer-prose")).to_have_text(LONG_REASON)
            expect(page.get_by_role("button", name="下一段文字", exact=True)).to_have_count(0)
            page.get_by_role("button", name="下一輪回應", exact=True).click()
            expect(page.get_by_text("Retained corrected answer.", exact=True)).to_be_visible()
            expect(page.locator("details")).to_have_count(0)
            assert calls == [0, 1]
            page.get_by_role("button",name="cite-3",exact=True).click()
            source = page.get_by_role("dialog",name="已保存的引用來源")
            expect(source.locator("mark")).to_have_text("Verified quotation")
            expect(source.locator("a")).to_have_attribute("href","https://example.org/retained")
            assert source.evaluate("(el) => el.scrollWidth <= el.clientWidth + 1")
            page.screenshot(path=str(output_dir / f"retained-reference-{width}.png"))
            source.get_by_role("button",name="翻譯",exact=True).click()
            source.get_by_role("button",name="翻譯全文",exact=True).click()
            translation = page.get_by_role("dialog",name="確認送出模型請求")
            expect(translation).to_contain_text("translation-model")
            assert calls == [0,1,"preview"]
            translation.get_by_role("button",name="確認送出模型請求").click()
            expect(source).to_contain_text("已保存的合成引文")
            expect(source.locator("blockquote")).to_have_text("Before: Verified quotation. After.")
            expect(translation).not_to_be_visible()
            versions = source.get_by_role("combobox")
            expect(versions.locator("option:checked")).to_contain_text("推理強度: high")
            assert versions.evaluate("""el => {
                const r = el.getBoundingClientRect(), bar = el.closest('.sa-review-toolbar').getBoundingClientRect();
                return r.left >= bar.left - 1 && r.right <= Math.min(innerWidth, bar.right) + 1;
            }""")
            source.get_by_role("button", name="刪除此版本").click()
            deletion = page.get_by_role("dialog", name="刪除此版本")
            deletion.get_by_role("button", name="取消").click()
            expect(deletion).not_to_be_visible()
            expect(source).to_contain_text("已保存的合成引文")
            assert calls == [0,1,"preview","confirmed"]
            assert not errors
        finally:
            browser.close()
