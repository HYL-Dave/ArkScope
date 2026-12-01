"""Firefox re-enable without restarting, opening any extension page or sending a wake message."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import shutil
import tempfile
import threading

import pytest

from tests.test_sa_extension_packaging import EXT_DIR, _load_builder


@pytest.mark.skipif(os.environ.get("ARKSCOPE_BROWSER_ACCEPTANCE") != "1", reason="isolated Firefox gate")
def test_firefox_reenable_saves_both_due_lists_without_popup(tmp_path):
    from selenium import webdriver
    from selenium.webdriver.firefox.options import Options
    from selenium.webdriver.firefox.service import Service

    expected = {
        "save_articles_meta": ("alpha_picks_sync", [{"article_id": "fixture-article"}]),
        "save_market_news": ("market_news_sync", [{"news_id": "fixture-news"}]),
    }
    saved, ready = [], threading.Event()

    class Host(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            action = message["action"]
            if action not in expected:
                self.send_error(400)
                return
            (tmp_path / action).write_text(json.dumps(message))
            saved.append(action)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"status":"ok","saved":1}')
            if set(saved) == set(expected):
                ready.set()

    with HTTPServer(("127.0.0.1", 0), Host) as server, tempfile.TemporaryDirectory(
        dir=Path.home() / "snap/firefox/common", prefix="arkscope-alarms-"
    ) as profiles:
        addon = Path(profiles) / "addon"
        _load_builder().build_firefox(EXT_DIR, addon)
        manifest = json.loads((addon / "manifest.json").read_text())
        manifest["browser_specific_settings"]["gecko"]["id"] = "alarm-lifecycle@fixture.invalid"
        manifest["host_permissions"] = ["http://127.0.0.1/*"]
        manifest["permissions"].remove("nativeMessaging")
        manifest["background"]["scripts"] += ["fixture_url.js", "fixture.js"]
        (addon / "manifest.json").write_text(json.dumps(manifest))
        (addon / "fixture_url.js").write_text(f"const FIXTURE_HOST='http://127.0.0.1:{server.server_port}/';")
        shutil.copyfile(Path(__file__).parent / "js/sa_alarm_lifecycle_fixture.js", addon / "fixture.js")
        (addon / "setup.html").write_text("<!doctype html><title>Fixture setup</title>")
        options = Options()
        options.binary_location = "/snap/firefox/current/usr/lib/firefox/firefox"
        options.add_argument("-headless")
        options.set_preference("network.proxy.type", 1)
        for scheme in ("http", "ssl"):
            options.set_preference("network.proxy." + scheme, "127.0.0.1")
            options.set_preference("network.proxy." + scheme + "_port", 9)
        options.set_preference("network.proxy.no_proxies_on", "127.0.0.1,localhost")
        service = Service(executable_path="/snap/bin/geckodriver",
                          service_args=["--profile-root", profiles, "--allow-system-access"])
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            with webdriver.Firefox(options=options, service=service) as driver:
                addon_id = driver.install_addon(str(addon), temporary=True)
                driver.set_context("chrome")
                uuid = driver.execute_script(
                    'return JSON.parse(Services.prefs.getStringPref("extensions.webextensions.uuids"))[arguments[0]]',
                    addon_id)
                driver.set_context("content")
                driver.get(f"moz-extension://{uuid}/setup.html")
                initial = driver.execute_async_script("""
                    const done=arguments[0];
                    (async()=>{
                      await browser.storage.local.set({saBodyV2Upgrade:{version:1,held:false},
                        alphaPicksAutoSyncEnabled:true, marketNewsAutoSyncEnabled:true,
                        alphaPicksAutoSyncIntervalMinutes:60, marketNewsAutoSyncIntervalMinutes:60});
                      for(const n of ['alpha-picks-auto-sync','market-news-auto-sync'])
                        await browser.alarms.create(n,{delayInMinutes:60,periodInMinutes:60});
                      return {boot:(await browser.storage.local.get('fixtureBoot')).fixtureBoot,
                        alarms:(await browser.alarms.getAll()).filter(a=>a.name.endsWith('-auto-sync')).length};
                    })().then(done,e=>done(String(e)));""")
                assert initial["boot"] and initial["alarms"] == 2
                assert not saved
                driver.get("about:blank")
                driver.set_context("chrome")
                assert driver.execute_async_script("""
                    const [id, done]=arguments;
                    (async()=>{
                      const {AddonManager}=ChromeUtils.importESModule('resource://gre/modules/AddonManager.sys.mjs');
                      const addon=await AddonManager.getAddonByID(id);
                      await addon.disable();
                      if(addon.isActive) return false;
                      await addon.enable();
                      return addon.isActive;
                    })().then(done,e=>done(String(e)));""", addon_id) is True
                # Wait outside Firefox. No popup, message, manual run or injected alarm can wake it.
                assert ready.wait(20), f"no automatic receipt for {sorted(set(expected) - set(saved))}"
                assert sorted(saved) == sorted(expected)
                for action, (operation, rows) in expected.items():
                    message = json.loads((tmp_path / action).read_text())
                    assert message["boot"] != initial["boot"]
                    assert message["routine"] == {"operation": operation, "trigger": "alarm"}
                    assert message["rows"] == rows
        finally:
            server.shutdown()
            worker.join()
