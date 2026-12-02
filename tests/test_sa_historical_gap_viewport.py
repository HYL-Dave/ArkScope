"""Exercise the recovery scroll loop in a fresh Firefox against a synthetic local list."""
from pathlib import Path

import pytest

BACKGROUND = Path(__file__).resolve().parents[1] / "extensions/sa_alpha_picks/background.js"


@pytest.mark.parametrize("height", [900, 440])
def test_firefox_historical_scroll_coverage_tracks_viewport_height(height):
    from playwright.sync_api import sync_playwright

    js = BACKGROUND.read_text()
    recovery = js[js.index("function publicationDayEnd("):js.index("// --- Main refresh flow ---")]
    with sync_playwright() as pw:
        browser = pw.firefox.launch()
        try:
            page = browser.new_page(viewport={"width": 600, "height": height}, offline=True)
            page.set_content("<style>*{margin:0;scroll-behavior:auto}article{height:60px}</style><main></main>")
            page.evaluate("""() => {
              for (let i=0; i<650; i++) {
                const row = document.createElement('article');
                row.dataset.index = i;
                document.querySelector('main').appendChild(row);
              }
            }""")
            page.add_script_tag(content="""
              const MARKET_NEWS_INCIDENT_MAX_LIST_SCROLL_ROUNDS=60, MARKET_NEWS_INCIDENT_MAX_LIST_ELAPSED_MS=600000;
              const MARKET_NEWS_INCIDENT_STABLE_ROUNDS=5, MARKET_NEWS_PROFILES={backfill:{}};
              const SA_MARKET_NEWS_URL='about:blank', managedSaTabs={update:async()=>{}};
              const waitForMarketNewsPageLoad=async()=>{}, waitForMarketNewsReady=async()=>({ok:true}), inspectSaAccess=async()=>{};
              const chrome={scripting:{executeScript:async({func})=>[{result:func()}]}};
              const sleep=()=>new Promise(resolve=>requestAnimationFrame(resolve)), randomBetween=()=>0;
              let rounds=0;
              function injectMarketNewsScraper() {
                rounds++;
                return Array.from(document.querySelectorAll('article')).filter(row=>{
                  const rect=row.getBoundingClientRect();
                  return rect.bottom>0 && rect.top<innerHeight;
                }).map(row=>{
                  const i=+row.dataset.index;
                  return {news_id:String(i),published_date:i<540?'2040-04-12':i<550?'2040-04-10':'2040-04-09',
                    published_precision:'date',published_timezone:'America/New_York'};
                });
              }
              async function sendNativeMessage2({items}) {
                return {status:'ok',saved:items.length,inserted_news_ids:items.map(i=>i.news_id)};
              }
            """ + recovery)
            result = page.evaluate("""async()=> {
              const found=await discoverMarketNewsIncident(1,{interval:{
                start_at:'2040-04-10T12:00:00Z',end_at:'2040-04-11T12:00:00Z'},
                bounds:{depth_days:2,max_list_scroll_rounds:90,max_list_elapsed_ms:750000}});
              return [rounds, found.discovery.stop_reason, found.new_news_ids];
            }""")
        finally:
            browser.close()
    rounds, reason, ids = result
    assert 30 < rounds <= 60 if height == 900 else 60 < rounds <= 90
    assert reason == "window_start_reached"
    assert ids == [str(n) for n in range(540, 550)]
