"""Offline popup commands and durable progress at real popup widths."""

from pathlib import Path
import pytest

ROOT = Path(__file__).resolve().parents[1]
INIT = r"""
(() => {
  const listeners = [], data = {alphaPicksAutoSyncEnabled:true, marketNewsAutoSyncEnabled:true};
  globalThis.sent = [];
  globalThis.fixtureReply = {status:'ok',protocol_version:2,state:'not_started'};
  const targets = Array.from({length:8}, (_,i) => ({article_id:String(1000+i),
    title:i === 0 ? 'LongTitleWithoutSpaces'.repeat(7) : 'Article '+(i+1)+' with a retained title'}));
  globalThis.fixturePreview = {status:'ok',protocol_version:2,manifest_id:'offline',
    as_of:'2026-09-28',counts:{targets:129,held:4,excluded:3},settings:{max_articles_per_job:0},targets};
  globalThis.job = (state, more={}) => ({status:'ok',protocol_version:2,job_id:'offline-job',revision:1,state,
    counts:{selected:129,saved:1,failed:0,skipped:0,pending:128},items:targets.map(t=>({...t,state:'pending'})),...more});
  function reply(message) {
    if (message.action === 'get_article_body_recovery_state') return fixtureReply;
    if (message.action === 'get_article_body_recovery_items') return {...fixtureReply,
      items:fixtureReply.all_items.slice(message.cursor ? 5 : 0,message.cursor ? 10 : 5),
      next_cursor:message.cursor ? null : 'page-two'};
    if (message.action === 'preview_article_body_recovery') return fixturePreview;
    if (message.action === 'start_article_body_recovery') return fixtureReply=job('waiting',{
      reason_code:'site_pacing',next_eligible_at:new Date(Date.now()+60000).toISOString()});
    if (message.action === 'cancel_article_body_recovery') return fixtureReply=job('cancelling',{cancel_pending:true});
    if (message.action === 'resume_article_body_recovery') return fixtureReply=job('pending');
    if (message.action === 'get_company_refresh') return {status:'ok',running:false,scopes:[],
      config:{enabled:false,target_mode:'watchlist',tickers:[],statements:['income_statement'],views:['annual'],interval_days:7},
      collector:{status:'ok',generation:0,owner:null,policy:null}};
    if (message.action === 'preview_company_refresh' || message.action === 'get_extension_action_limits') return {status:'error'};
    if (message.action === 'market_news_recovery_preview') return {status:'no_work',can_start:false,target_count:0};
    return {status:'ok',events:[],total:0};
  }
  globalThis.chrome = {
    runtime:{lastError:null,onMessage:{addListener() {}},sendMessage(message,callback) {
      sent.push(message); const value = reply(message);
      if (callback) queueMicrotask(() => callback(value)); return Promise.resolve(value);
    }},
    storage:{local:{get(keys,callback) {
      const value = Object.fromEntries((Array.isArray(keys) ? keys : [keys]).map(k => [k,data[k]]));
      if (callback) queueMicrotask(() => callback(value)); return Promise.resolve(value);
    },async set(values) {
      const changed = Object.fromEntries(Object.entries(values).map(([k,v]) => [k,{newValue:v}]));
      Object.assign(data,values); listeners.forEach(fn => fn(changed,'local'));
    }},onChanged:{addListener(fn) {listeners.push(fn);}}},
  };
  globalThis.showJob = async (state,more={}) => {
    fixtureReply=job(state,more);
    await chrome.storage.local.set({saArticleBodyRecoveryV2:{job_id:'offline-job'}});
  };
})();
"""


@pytest.mark.parametrize("width", [320, 390])
def test_body_repair_popup_offline_layout(width, tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as instance:
        browser = instance.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": width, "height": 900})
        context.route("http**/*", lambda route: route.abort())
        context.add_init_script(INIT)
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto((ROOT / "extensions/sa_alpha_picks/popup.html").as_uri())
        page.wait_for_function("document.querySelector('#bodyRecoveryStartBtn').disabled === false", timeout=3000)
        assert "Start repair" == page.locator("#bodyRecoveryStartBtn").inner_text()
        assert "129 selected" in page.locator("#bodyRecoveryPreview").inner_text()
        assert "4 held" in page.locator("#bodyRecoveryPreview").inner_text()
        assert page.evaluate("sent.filter(x=>x.action==='start_article_body_recovery').length") == 0
        for state in ("preview", "waiting", "paused", "pending", "cancelling", "partial", "complete"):
            if state == "waiting":
                page.locator("#bodyRecoveryStartBtn").click()
                assert "Waiting" in page.locator("#bodyRecoveryTiming").inner_text()
                assert page.locator("#bodyRecoveryProgress").evaluate("n=>n.max") == 129
                assert page.locator("#bodyRecoveryProgress").evaluate("n=>n.value") == 1
                assert page.locator("#bodyRecoveryStartBtn").is_disabled()
            elif state == "paused":
                page.evaluate("showJob('paused',{reason_code:'login_required'})")
                page.wait_for_function("!document.querySelector('#bodyRecoveryResumeBtn').hidden")
                assert "login" in page.locator("#bodyRecoveryTiming").inner_text().lower()
            elif state == "pending":
                page.locator("#bodyRecoveryResumeBtn").click()
                page.wait_for_function("document.querySelector('#bodyRecoveryResult').textContent.includes('pending')")
                assert page.evaluate("sent.some(x=>x.action==='resume_article_body_recovery'&&x.job_id==='offline-job')")
            elif state == "cancelling":
                page.locator("#bodyRecoveryCancelBtn").click()
                assert "Cancellation pending" in page.locator("#bodyRecoveryTiming").inner_text()
                assert page.evaluate("sent.some(x=>x.action==='cancel_article_body_recovery'&&x.job_id==='offline-job')")
                assert page.locator("#bodyRecoveryStartBtn").is_disabled()
            elif state in ("partial", "complete"):
                page.evaluate("state=>showJob(state,{counts:{selected:129,saved:state==='complete'?129:128,failed:state==='partial'?1:0,skipped:0,pending:0}})", state)
                page.wait_for_function("state=>document.querySelector('#bodyRecoveryResult').textContent.includes(state)", arg=state)
                assert page.locator("#bodyRecoveryStartBtn").is_disabled(), "fresh preview required"
                assert page.locator("#bodyRecoveryTiming").is_hidden()
            page.evaluate("() => new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")
            issues = page.evaluate(r"""() => {
              const root=document.querySelector('section[aria-labelledby="bodyRecoveryHeading"]'), failures=[];
              if (document.documentElement.scrollWidth>innerWidth) failures.push('horizontal overflow');
              const visible=[...root.querySelectorAll('button,li,p,div,ol')].filter(n=>n.getClientRects().length);
              for (const node of visible) {
                if(node.scrollWidth>node.clientWidth+1) failures.push('clipped: '+node.id);
                const r=node.getBoundingClientRect(); if(r.left<0||r.right>innerWidth) failures.push('outside: '+node.id);
              }
              const buttons=visible.filter(n=>n.tagName==='BUTTON').map(n=>n.getBoundingClientRect());
              for(let i=0;i<buttons.length;i++) for(let j=i+1;j<buttons.length;j++) {
                const a=buttons[i],b=buttons[j];if(a.left<b.right&&b.left<a.right&&a.top<b.bottom&&b.top<a.bottom) failures.push('overlap');
              }
              if(root.getBoundingClientRect().bottom>root.nextElementSibling.getBoundingClientRect().top) failures.push('section overlap');
              return failures;
            }""")
            assert issues == []
            page.locator('[aria-labelledby="bodyRecoveryHeading"]').screenshot(path=str(tmp_path / f"popup-{width}-{state}.png"))
        assert page.locator("#alphaPicksAutoSyncToggle").is_checked()
        assert page.locator("#marketNewsAutoSyncToggle").is_checked()
        assert errors == []
        page.evaluate("""() => {
          const items=job('partial').items.map((item,i)=>({...item,state:i===7?'failed':'saved',reason_code:i===7?'detail_save_failed':null}));
          return showJob('partial',{items:items.slice(0,5),all_items:items,next_cursor:'page-two',
            counts:{selected:8,saved:7,failed:1,skipped:0,pending:0},current_item:items[7]});
        }""")
        page.locator('#bodyRecoveryNextBtn').click(timeout=3000)
        page.locator('#bodyRecoveryResultsDisclosure > summary').click()
        assert 'Article 8 with a retained title: failed | detail_save_failed' in page.locator('#bodyRecoveryResults').inner_text()
        assert page.locator('#bodyRecoveryNextBtn').is_disabled()
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        page.locator('[aria-labelledby="bodyRecoveryHeading"]').screenshot(path=str(tmp_path / f"popup-{width}-later-failure.png"))
        page.locator('#bodyRecoveryPreviousBtn').click()
        assert 'Article 2 with a retained title' in page.locator('#bodyRecoveryResults').inner_text()
        assert page.locator('#bodyRecoveryPreviousBtn').is_disabled()
        assert page.evaluate("sent.some(x=>x.action==='get_article_body_recovery_items'&&x.cursor==='page-two')")
        page.evaluate("""() => {fixtureReply={status:'ok',state:'not_started',legacy_history:{status:'partial'}};
          return chrome.storage.local.set({saArticleBodyRecoveryV2:{}}); }""")
        page.wait_for_function("document.querySelector('#bodyRecoveryResult').textContent.includes('Legacy history')")
        page.evaluate("""() => {fixtureReply={status:'error',error_code:'sa_body_upgrade_required'};
          return chrome.storage.local.set({saArticleBodyRecoveryV2:{}}); }""")
        page.wait_for_function("document.querySelector('#bodyRecoveryResult').textContent.includes('sa_body_upgrade_required')")
        assert page.locator("#bodyRecoveryStartBtn").is_disabled()
        context.close()
        browser.close()


@pytest.mark.parametrize("width", [320, 800])
def test_body_popup_shows_allowlisted_error_types_without_raw_messages(width, tmp_path):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as instance:
        browser = instance.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": width, "height": 900})
        page.route("http**/*", lambda route: route.abort())
        page.add_init_script(INIT)
        page.goto((ROOT / "extensions/sa_alpha_picks/popup.html").as_uri())
        page.wait_for_function("!document.querySelector('#bodyRecoveryStartBtn').disabled")
        page.evaluate("""() => showJob('partial',{items:[
          {article_id:'1000',title:'Article one',state:'pending',reason_code:'unknown_failure',error_type:'TypeError',error:'PRIVATE_MESSAGE'},
          {article_id:'1001',title:'Article two',state:'pending',reason_code:'unknown_failure',error_type:'NetworkError'},
          {article_id:'1002',title:'Article three',state:'pending',reason_code:'unknown_failure',error_type:'TypeError api_key=sk-PRIVATE_NAME'}
        ]})""")
        page.wait_for_function("document.querySelector('#bodyRecoveryResults').textContent.includes('Article one')")
        text = page.locator('#bodyRecoveryResults').text_content()
        assert 'Article one: pending | unknown_failure | TypeError' in text
        assert 'Article two: pending | unknown_failure | NetworkError' in text
        assert 'PRIVATE_' not in text
        page.locator('#bodyRecoveryResultsDisclosure > summary').click()
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        page.locator('[aria-labelledby="bodyRecoveryHeading"]').screenshot(path=str(tmp_path / f'error-types-{width}.png'))
        browser.close()


@pytest.mark.parametrize("width", [320, 390, 800])
def test_collapsed_body_lists_preserve_counts_keyboard_state_polling_and_pages(width, tmp_path):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as instance:
        browser = instance.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": width, "height": 1000})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("http**/*", lambda route: route.abort())
        page.add_init_script(INIT)
        page.goto((ROOT / "extensions/sa_alpha_picks/popup.html").as_uri())
        page.wait_for_function("!document.querySelector('#bodyRecoveryStartBtn').disabled")
        targets = page.locator('#bodyRecoveryTargetsDisclosure')
        assert targets.count() == 1
        assert not targets.evaluate('n=>n.open')
        targets.locator('summary').focus()
        page.keyboard.press('Enter')
        assert targets.evaluate('n=>n.open')
        page.locator('#bodyRecoveryPreviewBtn').click()
        page.wait_for_function("document.querySelector('#bodyRecoveryPreview').textContent.includes('129 selected')")
        assert targets.evaluate('n=>n.open')
        page.evaluate("""() => {
          fixturePreview={...fixturePreview,targets:[],counts:{targets:0,held:0,excluded:419,excluded_reasons:{body_available:419}}};
          const items=Array.from({length:25},(_,i)=>({article_id:String(i+1000),title:'LongTitleWithoutSpaces'.repeat(8),state:'saved'}));
          return showJob('complete',{items,all_items:items,next_cursor:'page-two',counts:{selected:402,saved:402,failed:0,skipped:0,pending:0}});
        }""")
        page.wait_for_function("document.querySelector('#bodyRecoveryResult').textContent.includes('402 saved')")
        page.locator('#bodyRecoveryPreviewBtn').click()
        page.wait_for_function("document.querySelector('#bodyRecoveryPreview').textContent.includes('419 excluded')")
        assert '419 bodies already available' in page.locator('#bodyRecoveryExclusions').inner_text()
        assert '419 failed' not in page.locator('[aria-labelledby="bodyRecoveryHeading"]').inner_text()
        assert page.locator('#bodyRecoveryStartBtn').is_disabled()
        result = page.locator('#bodyRecoveryResultsDisclosure')
        assert not result.evaluate('n=>n.open')
        assert page.locator('#bodyRecoveryResults').is_hidden()
        assert '402 selected, 402 saved' in page.locator('#bodyRecoveryResult').inner_text()
        assert page.locator('#bodyRecoveryProgress').evaluate('n=>n.value') == 402
        root = page.locator('[aria-labelledby="bodyRecoveryHeading"]')
        assert root.bounding_box()['height'] < 460
        root.screenshot(path=str(tmp_path / f'body-disclosure-{width}-collapsed.png'))
        result.locator('summary').focus()
        page.keyboard.press('Enter')
        assert result.evaluate('n=>n.open')
        page.evaluate("() => showJob('waiting',{...fixtureReply, state:'waiting'})")
        page.wait_for_function("document.querySelector('#bodyRecoveryTiming').textContent.includes('Waiting')")
        assert result.evaluate('n=>n.open')
        page.locator('#bodyRecoveryNextBtn').click()
        assert result.evaluate('n=>n.open')
        assert page.locator('#bodyRecoveryPageNumber').inner_text() == 'Page 2'
        before = page.evaluate("sent.filter(x=>x.action==='get_article_body_recovery_state').length")
        page.wait_for_function("n=>sent.filter(x=>x.action==='get_article_body_recovery_state').length>n", arg=before, timeout=5000)
        assert result.evaluate('n=>n.open')
        assert page.locator('#bodyRecoveryPageNumber').inner_text() == 'Page 2'
        page.locator('#bodyRecoveryPreviousBtn').click()
        assert result.evaluate('n=>n.open')
        result.locator('summary').focus()
        page.keyboard.press('Space')
        assert not result.evaluate('n=>n.open')
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        result.locator('summary').click()
        root.screenshot(path=str(tmp_path / f'body-disclosure-{width}-expanded.png'))
        assert errors == []
        browser.close()
