"""Official registration view in real browsers; no App or OAuth connection."""
import json

import pytest

from tests.test_sa_article_settings_browser import HTML, settings_origin, goto_settings_fixture


@pytest.mark.parametrize('locale,width', [('en', 1440), ('zh-Hant', 390)])
def test_official_accounts_fit_and_keep_legacy_usage_separate(settings_origin, locale, width, tmp_path):
    from playwright.sync_api import expect, sync_playwright

    row = dict(id='local:17', provider='openai', auth_type='chatgpt_oauth', label='ChatGPT',
        active=True, available=True, editable=True, can_discover_models=True, can_test_models=False,
        notes='', lifecycle_state='ready', oauth_protocol='siwc_v1', plan_usage_enabled=True,
        oauth_signed_in=True, verified_email='long.account.registration.fixture@example.test',
        registration_label='ArkScope #17')
    rows = [row, dict(row, id='local:18', active=False, available=False,
                     registration_label='ArkScope #18', plan_usage_enabled=False)]
    html = HTML[:HTML.index('const {SAArticleAcquisitionSection}')] + """
const {CredentialList}=await import('/src/settings/ProviderSection.tsx');
const noop=()=>{};
createRoot(document.getElementById('root')).render(React.createElement('div',{className:'settings-workspace'},
 React.createElement(CredentialList,{credentials:ROWS,renames:{},metadataDrafts:{},discoverLoadingId:null,
 onRenameDraft:noop,onMetadataDraft:noop,onSaveCredentialDetails:noop,onSetActive:noop,onDelete:noop,
 onDiscover:noop,onRelogin:noop,onSignOut:noop})));
</script></body></html>""".replace('ROWS', json.dumps(rows))
    errors, unexpected = [], []

    def intercept(route):
        url = route.request.url
        if url.startswith(settings_origin + '/__official_fixture'):
            route.fulfill(content_type='text/html', body=html)
        elif url.startswith(settings_origin + '/') and '/config/' not in url:
            route.continue_()
        else:
            unexpected.append(url)
            route.abort()

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={'width': width, 'height': 1000})
            page.route('**/*', intercept)
            page.on('pageerror', lambda error: errors.append(str(error)))
            goto_settings_fixture(page, settings_origin + '/__official_fixture?locale=' + locale)
            expect(page.get_by_text('ArkScope #17', exact=True)).to_be_visible()
            expect(page.get_by_text('ArkScope #18', exact=True)).to_be_visible()
            expect(page.get_by_role('link', name='Manage usage' if locale == 'en' else '管理用量', exact=True)).to_have_count(2)
            expect(page.locator('.credential-status-pill').nth(1)).to_have_text(
                'Plan permission not granted' if locale == 'en' else '尚未授予方案使用權限')
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            assert page.locator('.credential-row').evaluate_all('''rows=>rows.every(row=>
              [...row.querySelectorAll('button,input,span')].every(n=>{
                const r=n.getBoundingClientRect();return r.left>=0 && r.right<=innerWidth
                  && n.scrollWidth<=n.clientWidth+1;
              }))''')
            page.screenshot(path=str(tmp_path / f'official-accounts-{locale}-{width}.png'), full_page=True)
            assert errors == unexpected == []
        finally:
            browser.close()
