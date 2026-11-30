"""Exercise native browser Date/Intl with intercepted synthetic SA pages."""

import json

import pytest

from tests.test_sa_news_publication_capture import EXTENSION, SOURCE_CLOCK_CASES, card
from tests.test_sa_news_detail_time import URL, article, news_page


@pytest.mark.parametrize("timezone", ["Asia/Taipei", "UTC", "America/New_York", "America/Los_Angeles", "Pacific/Honolulu"])
@pytest.mark.parametrize("browser_name", ["chromium", "firefox"])
def test_real_browser_relative_calendar_and_source_clock_contract(timezone, browser_name):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = getattr(pw, browser_name).launch(headless=True)
        context = browser.new_context(timezone_id=timezone)
        requests = []
        try:
            for zone, label, observed, expected in SOURCE_CLOCK_CASES:
                if zone != timezone:
                    continue
                page = context.new_page()
                page.route("**/*", lambda route: route.fulfill(status=200, content_type="text/html", body=card(label))
                           if route.request.url == URL else (requests.append(route.request.url), route.abort())[-1])
                page.add_init_script("const RealDate=Date;globalThis.Date=class extends RealDate{constructor(...a){super(...(a.length?a:["
                                     + json.dumps(observed) + "]));}static now(){return new RealDate("
                                     + json.dumps(observed) + ").getTime();}};")
                page.goto(URL, wait_until="domcontentloaded")
                page.evaluate((EXTENSION / "list_comments.js").read_text())
                result = page.evaluate((EXTENSION / "scrape_market_news.js").read_text())
                assert result[0]["published_at"] == expected, (timezone, label, observed)
                assert result[0]["published_timezone"] == "America/New_York"
                assert result[0]["raw_data"]["publication_browser_timezone"] == timezone
                page.close()
            page = context.new_page()
            page.add_init_script("const RealDate=Date;globalThis.Date=class extends RealDate{constructor(...a){super(...(a.length?a:['2026-10-06T21:31:00Z']));}};")
            page.route("**/*", lambda route: route.fulfill(status=200, content_type="text/html", body=news_page(
                meta="2026-10-04T12:10:25-04:00", structured=article()))
                if route.request.url == URL else route.abort())
            page.goto(URL, wait_until="domcontentloaded")
            page.evaluate((EXTENSION / "article_identity.js").read_text())
            result = page.evaluate((EXTENSION / "scrape_detail.js").read_text())
            assert result["publication"]["published_at"] == "2026-10-04T16:10:25.000Z"
            assert result["publication"]["published_timezone"] == "America/New_York"
            assert requests == []
        finally:
            context.close()
            browser.close()
