"""Settings health failures and usage links against intercepted, offline APIs."""
import json

import pytest

from tests.test_sa_article_settings_browser import HTML, settings_origin, goto_settings_fixture


@pytest.mark.parametrize("locale,width", [("en", 1440), ("zh-Hant", 390)])
def test_sa_health_failed_read_retry_and_retained_result_fit(settings_origin, locale, width, tmp_path):
    from playwright.sync_api import expect, sync_playwright

    html = HTML.replace("window.arkscope={apiBase:location.origin}",
                        "window.arkscope={apiBase:location.origin+'/__maintenance_api'}")
    html = html[:html.index("const {SAArticleAcquisitionSection}")] + """
const {DataSourcesSection}=await import('/src/settings/DataSourcesSection.tsx');
const {DataScheduleControlsProvider}=await import('/src/settings/dataScheduleControls.tsx');
const {createSettingsReadCache}=await import('/src/settings/settingsReadCache.ts');
const cache=createSettingsReadCache();
createRoot(document.getElementById('root')).render(React.createElement(DataScheduleControlsProvider,
  {settingsReadCache:cache},React.createElement(DataSourcesSection,{settingsReadCache:cache})));
</script></body></html>"""
    attempts, errors, mutations, external = [], [], [], []

    def route(request):
        url = request.request.url
        if url.startswith(settings_origin + "/__health_maintenance"):
            request.fulfill(content_type="text/html", body=html)
        elif url.startswith(settings_origin + "/__maintenance_api/"):
            if request.request.method != "GET":
                mutations.append(url)
            if url.endswith("/sa/extension-health"):
                attempts.append(url)
                if len(attempts) == 2:
                    request.fulfill(json={"chain_state": "available", "generated_at": "2026-10-09T05:00:00Z", "segments": []})
                else:
                    request.fulfill(status=503, json={"detail": "PRIVATE_FIXTURE_ERROR"})
            else:
                request.fulfill(status=503, json={"detail": "Offline fixture"})
        elif url.startswith(settings_origin + "/"):
            request.continue_()
        else:
            external.append(url)
            request.abort()

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": width, "height": 900})
            page.route("**/*", route)
            page.on("pageerror", lambda error: errors.append(str(error)))
            goto_settings_fixture(page, settings_origin + "/__health_maintenance?locale=" + locale)
            section = page.locator('[data-settings-location="sa_extension_health"]')
            expect(section.get_by_test_id("sa-health-read-error")).to_be_visible()
            expect(section.get_by_test_id("sa-health-loading")).to_have_count(0)
            expect(section).not_to_contain_text("PRIVATE_FIXTURE_ERROR")
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            section.screenshot(path=str(tmp_path / f"health-failed-{locale}-{width}.png"))
            recheck = section.get_by_role("button", name="Recheck" if locale == "en" else "重新檢查", exact=True)
            recheck.click()
            expect(section.get_by_test_id("sa-health-scroll")).to_be_visible()
            expect(section.get_by_test_id("sa-health-read-error")).to_have_count(0)
            recheck.click()
            expect(section.get_by_test_id("sa-health-read-error")).to_be_visible()
            expect(section.get_by_test_id("sa-health-scroll")).to_be_visible()
            section.screenshot(path=str(tmp_path / f"health-retained-{locale}-{width}.png"))
            assert len(attempts) == 3
            assert errors == mutations == external == []
        finally:
            browser.close()


@pytest.mark.parametrize("locale,width", [("en", 1440), ("zh-Hant", 390)])
def test_chatgpt_manage_usage_link_fits_without_reading_credentials(settings_origin, locale, width, tmp_path):
    from playwright.sync_api import expect, sync_playwright

    credential = {"id": "local:fixture", "provider": "openai", "auth_type": "chatgpt_oauth",
                  "label": "ChatGPT", "active": True, "available": True, "editable": False,
                  "can_discover_models": False, "can_test_models": False, "notes": "", "lifecycle_state": "ready"}
    html = HTML[:HTML.index("const {SAArticleAcquisitionSection}")] + """
const {CredentialList}=await import('/src/settings/ProviderSection.tsx');
createRoot(document.getElementById('root')).render(React.createElement(CredentialList,
 {credentials:[CREDENTIAL],renames:{},metadataDrafts:{},discoverLoadingId:null}));
</script></body></html>""".replace("CREDENTIAL", json.dumps(credential))
    errors, external = [], []

    def route(request):
        url = request.request.url
        if url.startswith(settings_origin + "/__usage_maintenance"):
            request.fulfill(content_type="text/html", body=html)
        elif url.startswith(settings_origin + "/"):
            request.continue_()
        else:
            external.append(url)
            request.abort()

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": width, "height": 900})
            page.route("**/*", route)
            page.on("pageerror", lambda error: errors.append(str(error)))
            goto_settings_fixture(page, settings_origin + "/__usage_maintenance?locale=" + locale)
            link = page.get_by_role("link", name="Manage usage" if locale == "en" else "管理用量", exact=True)
            expect(link).to_have_attribute("href", "https://chatgpt.com/settings/usage")
            expect(link).to_have_attribute("rel", "noopener noreferrer")
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            assert link.evaluate("n=>n.scrollWidth<=n.clientWidth+1")
            page.screenshot(path=str(tmp_path / f"usage-{locale}-{width}.png"))
            assert errors == external == []
        finally:
            browser.close()
