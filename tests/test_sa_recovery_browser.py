"""Recovery notice in real offline desktop/mobile viewports."""

import pytest

from tests.test_sa_article_settings_browser import HTML, settings_origin


@pytest.mark.parametrize('locale,width', [('en',1440), ('zh-Hant',1440), ('en',390), ('zh-Hant',390)])
def test_recovery_notice_is_visible_and_opens_settings(settings_origin, locale, width, tmp_path):
    from playwright.sync_api import expect, sync_playwright

    html = HTML.replace('SAArticleAcquisitionSection', 'SAAcquisitionNotice').replace(
        '/src/settings/SAAcquisitionNotice.tsx', '/src/shell/SAAcquisitionNotice.tsx').replace(
        "await import('/src/styles.css');", "await import('/src/styles.css');await import('/src/shell/shell.css');").replace(
        'React.createElement(SAAcquisitionNotice)',
        'React.createElement(SAAcquisitionNotice,{onNavigate:value=>{window.navigation=value;}})')
    state = {'status':'ok', 'configured':True, 'recovery_required':True,
             'recovery_since':'2026-10-06T14:00:00Z',
             'unfinished_task':{'operation':'alpha_picks_comment_repair','started_at':'2026-10-04T16:08:29.225359Z','navigation_attempt_count':1}}
    errors, calls = [], []

    def route(request):
        url = request.request.url
        assert url.startswith(settings_origin), 'unexpected external request'
        if '/__recovery_notice' in url:
            request.fulfill(content_type='text/html',body=html)
        elif url.endswith('/sa/acquisition-status'):
            calls.append(request.request.method)
            request.fulfill(json=state)
        else:
            request.continue_()

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport={'width':width,'height':900},timezone_id='Asia/Taipei')
        page.route('**/*',route)
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.goto(settings_origin+'/__recovery_notice?locale='+locale)
        notice = page.locator('.sa-acquisition-notice')
        expect(notice).to_contain_text('Recovery required' if locale=='en' else '復原')
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
        assert notice.evaluate('n=>n.scrollWidth<=n.clientWidth+1')
        page.screenshot(path=str(tmp_path/f'recovery-{locale}-{width}.png'),full_page=True)
        if width < 500:
            assert notice.locator('.ui-inline-alert-detail').evaluate('n=>n.clientWidth') >= notice.evaluate('n=>n.clientWidth') * .75
            assert notice.evaluate('n=>n.clientHeight') < 280
        notice.get_by_role('button').click()
        assert page.evaluate('window.navigation') == {'kind':'settings_section','section':'data_sources'}
        assert calls == ['GET']
        assert errors == []
        browser.close()
