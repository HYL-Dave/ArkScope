"""Model documentation labels in the real component, with local-only fixtures."""
import json

import pytest

from tests.test_sa_article_settings_browser import HTML, settings_origin


@pytest.mark.parametrize("locale", ["en", "zh-Hant"])
@pytest.mark.parametrize("width", [1440, 390])
def test_model_documentation_links_fit_and_name_the_model(settings_origin, locale, width, tmp_path):
    from playwright.sync_api import expect, sync_playwright

    models = [
        {"id": "gpt-6-luna", "provider": "openai", "label": "GPT-6 Luna", "source_url": "https://developers.openai.com/api/docs/models/gpt-6-luna"},
        {"id": "gpt-6.1-sol", "provider": "openai", "label": "GPT-6.1 Sol", "source_url": "https://developers.openai.com/api/docs/models/gpt-6.1-sol"},
        {"id": "claude-haiku-5-5", "provider": "anthropic", "label": "Claude Haiku 5.5", "source_url": "https://platform.claude.com/docs/en/about-claude/models/overview"},
        {"id": "claude-sonnet-5-5", "provider": "anthropic", "label": "Claude Sonnet 5.5", "source_url": "https://platform.claude.com/docs/en/about-claude/models/overview"},
    ]
    catalog = {"providers": ["anthropic", "openai"], "models": models, "credentials": {}}
    html = HTML[:HTML.index("const {SAArticleAcquisitionSection}")].replace(
        '<main id="root"', '<main class="settings-workspace" id="root"') + """
const {ProviderSection}=await import('/src/settings/ProviderSection.tsx');
const {createSettingsReadCache}=await import('/src/settings/settingsReadCache.ts');
createRoot(document.getElementById('root')).render(React.createElement(ProviderSection,{
  catalog:CATALOG,runtime:null,discovery:{},settingsReadCache:createSettingsReadCache(),
  onRefresh:async()=>{},onDiscover:async()=>{}
}));</script></body></html>""".replace("CATALOG", json.dumps(catalog))
    errors, unexpected = [], []

    def route(request):
        url = request.request.url
        if not url.startswith(settings_origin + "/"):
            unexpected.append(url)
            request.abort()
        elif "/__provider_docs" in url:
            request.fulfill(status=200, content_type="text/html", body=html)
        else:
            request.continue_()

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": width, "height": 1000})
        page.route("**/*", route)
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(settings_origin + "/__provider_docs?locale=" + locale)
        expect(page.locator(".provider-links a")).to_have_count(len(models), timeout=15000)
        for model in models:
            link = page.locator(".provider-links").get_by_role("link", name=model["label"], exact=True)
            expect(link).to_have_attribute("href", model["source_url"])
            expect(link).to_have_attribute("target", "_blank")
        page.screenshot(path=str(tmp_path / f"provider-docs-{locale}-{width}.png"), full_page=True)
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth"), page.evaluate("""[...document.querySelectorAll('*')]
          .filter(n=>n.getBoundingClientRect().right>innerWidth+1).slice(0,12)
          .map(n=>({tag:n.tagName,cls:n.className,width:n.getBoundingClientRect().width}))""")
        assert page.locator(".provider-links").evaluate_all("""nodes=>nodes.every(parent=>{
          const p=parent.getBoundingClientRect();
          return [...parent.querySelectorAll('a')].every(a=>[...a.getClientRects()].every(
            r=>r.left>=p.left-1&&r.right<=p.right+1&&r.top>=p.top-1&&r.bottom<=p.bottom+1));
        })""")
        assert errors == unexpected == []
        browser.close()
