"""Publication precision on the actual News view, with intercepted local data."""

from urllib.parse import parse_qs, urlsplit

import pytest

from tests.test_sa_article_settings_browser import HTML, settings_origin


@pytest.mark.parametrize("locale", ["en", "zh-Hant"])
@pytest.mark.parametrize("width", [1440, 390])
def test_news_publication_precision_fits_and_keeps_dates(settings_origin, locale, width, tmp_path):
    from playwright.sync_api import expect, sync_playwright
    html = HTML[:HTML.index("const {SAArticleAcquisitionSection}")] + """
const {NewsView}=await import('/src/News.tsx');
createRoot(document.getElementById('root')).render(React.createElement(NewsView,{
  developerMode:false,onOpenTicker:()=>{},onNavigateTarget:()=>{}
}));</script></body></html>"""
    html = html.replace('<meta charset="utf-8">', '<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">')
    base = {"type":"market_news", "title":"Market evidence with a publication date", "tickers":["NOW"],
            "url":None,"has_body":False,"snippet":None,"comments_count":0,"published_source":"card_date",
            "association":None,"published_at":None}
    items = [{**base,"id":"1","published_date":"2026-10-05","published_precision":"date"},
             {**base,"id":"2","published_precision":"unknown"}]
    errors, unexpected = [], []

    def route(request):
        url = request.request.url
        parts = urlsplit(url)
        path, query = parts.path, parse_qs(parts.query)
        if not url.startswith(settings_origin + "/"):
            unexpected.append(url)
            request.abort()
        elif path == "/__publication":
            request.fulfill(status=200, content_type="text/html", body=html)
        elif path == "/news/feed":
            request.fulfill(json={"items":[],"total":0,"sources":{},"content_counts":{"headline_only":0,"unknown":0,"full_text":0}})
        elif path == "/sa/market-news/1/capture":
            request.fulfill(json={"news_id":"1","title":items[0]["title"],"url":"/news/fixture","summary":"Captured summary","body_markdown":"Saved local body."})
        elif path == "/sa/feed" and query.get("archive") == ["true"]:
            row = {**base,"id":"9001","type":"article","tickers":["MU"],"title":"MU: saved article (fixture)",
                   "published_date":"2021-03-15","url":"/article/9001-fixture"}
            request.fulfill(json={"available":True,"items":[row],"total":1,"by_type":{"article":1},"by_day":{"2021-03-15":1}})
        elif path == "/sa/feed":
            request.fulfill(json={"available":True,"items":items,"total":2,"by_type":{"market_news":2},
                                  "by_day":{"2026-10-05":1},"query_mode":"all","empty_reason":None})
        else:
            request.continue_()

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width":width,"height":900})
            page.route("**/*", route)
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(settings_origin + "/__publication?locale=" + locale)
            page.locator('select').filter(has=page.locator('option[value="sa"]')).select_option("sa")
            expect(page.locator(".news-time").first).to_have_text("2026-10-05")
            expect(page.locator(".news-time").nth(1)).to_have_text("Date unknown" if locale == "en" else "日期不詳")
            assert page.locator(".news-time").evaluate_all("nodes=>nodes.every(n=>n.getBoundingClientRect().height<=40)")
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            assert page.locator(".news-row").evaluate_all("""nodes=>nodes.every(row=>{
              const p=row.getBoundingClientRect();return [...row.children].every(n=>{
                const r=n.getBoundingClientRect();return r.left>=p.left-1&&r.right<=p.right+1;});})""")
            page.screenshot(path=str(tmp_path / f"publication-{locale}-{width}.png"), full_page=True)
            first = page.locator(".news-item").first
            first.locator(".sa-news-star").click()
            expect(first.locator(".sa-news-star")).to_have_attribute("aria-pressed", "true")
            expect(first.locator('input[type="checkbox"]')).not_to_be_checked()
            first.locator('input[type="checkbox"]').check()
            first.locator(".sa-reader-title").click()
            dialog = page.get_by_role("dialog")
            expect(dialog).to_contain_text("Saved local body.")
            expect(dialog.get_by_role("link")).to_have_attribute("href", "https://seekingalpha.com/news/fixture")
            dialog.get_by_role("button", name="Close" if locale == "en" else "關閉", exact=True).click()
            page.locator(".news-ticker").fill("MU")
            page.locator(".news-ticker").press("Enter")
            page.locator("select").filter(has=page.locator('option[value="3650"]')).select_option("0")
            article = page.locator(".news-item").first
            expect(article.locator(".sa-reader-title")).to_have_text("MU: saved article (fixture)")
            article.locator('input[type="checkbox"]').check()
            selection = page.locator(".sa-news-selection")
            selection.locator("summary").click()
            expect(selection.locator("li")).to_have_count(2)
            expect(selection).to_contain_text(items[0]["title"])
            expect(article.get_by_role("link")).to_have_attribute("href","https://seekingalpha.com/article/9001-fixture")
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            page.screenshot(path=str(tmp_path / f"selection-{locale}-{width}.png"), full_page=True)
            article.locator(".sa-news-star").click()
            page.locator(".news-views button").nth(1).click()
            search = page.get_by_role("searchbox")
            search.fill("MU")
            expect(page.locator(".news-item")).to_have_count(1)
            expect(page.locator(".news-item")).to_contain_text("MU: saved article")
            expect(page.locator(".news-item input")).to_be_checked()
            page.locator(".news-views button").first.click()
            page.locator(".news-views button").nth(1).click()
            expect(search).to_have_value("MU")
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            page.screenshot(path=str(tmp_path / f"bookmarks-{locale}-{width}.png"), full_page=True)
            assert errors == unexpected == []
        finally:
            browser.close()
