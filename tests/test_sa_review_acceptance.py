"""User-operated acceptance tools on disposable data, never the daily profile."""

from contextlib import closing
import importlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile

import pytest

from tests.test_sa_article_link_conversion import census


def tool():
    return importlib.import_module("tools.dev.sa_review_acceptance.launch")


@pytest.fixture(scope="module", autouse=True)
def acceptance_source():
    """Exercise the real launcher from a working checkout with a synthetic local profile."""
    mod = tool()
    original = mod.ROOT
    # Nested acceptance sandboxes replace /tmp. The test project and its sessions
    # must remain visible there just like an ordinary checkout outside /tmp.
    with tempfile.TemporaryDirectory(prefix="sa-review-source-", dir="/var/tmp") as directory:
        project = Path(directory) / "project"
        project.mkdir()
        paths = subprocess.check_output(["git", "ls-files", "-z", "--", "src", "apps",
            "extensions/sa_alpha_picks", "tools/dev/sa_review_acceptance", "tests",
            "data_sources", "resources", "package.json", "config/event_types.yaml",
            "config/macro_calendar_series.yaml", "config/sectors.yaml", "config/user_profile.defaults.yaml"], cwd=original)
        for raw in filter(None, paths.split(b"\0")):
            path = Path(os.fsdecode(raw))
            destination = project / path
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(original / path, destination)
        subprocess.run(["git", "init", "-q", "--template=", str(project)], check=True)
        subprocess.run(["git", "add", "--", "config", "apps", "extensions"], cwd=project, check=True)
        shutil.copyfile(original / "tests/fixtures/profiles/synthetic.yaml", project / "config/user_profile.yaml")
        (project / "config/user_profile.local.yaml").write_text("only_in_operator: true\n")
        (project / "node_modules").symlink_to(original / "node_modules", target_is_directory=True)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(mod, "ROOT", project)
            patch.setattr(mod, "HERE", project / "tools/dev/sa_review_acceptance")
            yield


def session(tmp_path, monkeypatch):
    mod = tool()
    # Use a distinct private session for each call, outside the rebound /tmp.
    monkeypatch.setattr(mod, "SESSIONS", mod.ROOT.parent / "sessions")
    target = mod.make_session()
    assert (target / "config/user_profile.yaml").read_text().strip() == "{}"
    assert not (target / "config/user_profile.local.yaml").exists()
    assert mod.environment(target)["ARKSCOPE_PROFILE_DIR"] == str(target / "config")
    return target


def test_init_prepares_fresh_checkout_and_explains_missing_dependencies(tmp_path, monkeypatch):
    mod = tool()
    original = mod.ROOT
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    # A small tracked checkout, with none of the ignored runtime directories.
    for name in ("config", "apps/arkscope-web", "extensions/sa_alpha_picks"):
        paths = subprocess.check_output(["git", "ls-files", "-z", "--", name], cwd=original).decode().split("\0")
        for path in filter(None, paths):
            destination = checkout / path
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(original / path, destination)
    shutil.copyfile(Path(__file__).parent / "fixtures/profiles/synthetic.yaml", checkout / "config/user_profile.yaml")
    subprocess.run(["git", "init", "-q", str(checkout)], check=True)
    subprocess.run(["git", "add", "."], cwd=checkout, check=True)
    monkeypatch.setattr(mod, "ROOT", checkout)
    monkeypatch.setattr(mod, "SESSIONS", tmp_path / "sessions")
    with pytest.raises(ValueError, match="acceptance_dependencies_missing.*node_modules"):
        mod.make_session()
    assert not mod.SESSIONS.exists()
    (checkout / "node_modules").symlink_to(original / "node_modules", target_is_directory=True)
    target = mod.make_session()
    result = subprocess.run(mod.sandbox(target, app=True, offline=True) +
        ["/usr/bin/test", "-d", str(checkout / "apps/arkscope-web/dist")],
        capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    assert (checkout / "data").is_dir()
    assert not tuple((checkout / "data").iterdir())
    assert not tuple((checkout / "apps/arkscope-web/dist").iterdir())


def sources(tmp_path):
    source = tmp_path / "source"
    for name in tool().DATABASES.values():
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("CREATE TABLE sample(value INTEGER)")
            conn.execute("INSERT INTO sample VALUES(1)")
            conn.commit()
        assert not path.with_name(path.name + "-wal").exists()
    collector = source / tool().COLLECTOR
    with closing(sqlite3.connect(collector)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE company_collector(id INTEGER PRIMARY KEY,payload TEXT)")
        conn.execute("INSERT INTO company_collector VALUES(1,?)", (json.dumps({"ledger_id": "a" * 32}),))
        conn.commit()
    collector.with_suffix(".db.identity").write_text("a" * 32 + "\n")
    return source


def sandbox_snapshot(mod, target, source):
    env = mod.environment(target, synthetic=True)
    env["SA_ACCEPTANCE_PROCESS_KIND"] = "snapshot"
    result = subprocess.run(mod.sandbox(target, offline=True, snapshot_source=source) +
        [sys.executable, "-B", str(mod.HERE / "entry.py"), "--snapshot", str(target), str(source)],
        cwd=mod.ROOT, env=env, capture_output=True, text=True, timeout=40)
    assert result.returncode == 0, result.stderr
    return json.loads((target / "snapshot.json").read_text())


def test_snapshot_wal_without_sidecars_and_collector_identity(tmp_path, monkeypatch):
    mod, target = tool(), session(tmp_path, monkeypatch)
    source = sources(tmp_path)
    report = sandbox_snapshot(mod, target, source)
    assert len(report) == 6 and all(row["quick_check"] for row in report)
    assert (target / "data" / (mod.COLLECTOR + ".identity")).read_text() == "a" * 32 + "\n"
    for name in mod.DATABASES.values():
        with closing(sqlite3.connect(target / "data" / name)) as conn:
            assert conn.execute("SELECT value FROM sample").fetchone() == (1,)
    assert all((target / "data" / row["database"]).stat().st_mode & 0o077 == 0 for row in report)
    with pytest.raises(ValueError, match="exists"):
        mod.backup_databases(target, source)


def test_single_step_backup_with_concurrent_wal_writer(tmp_path, monkeypatch):
    mod, target = tool(), session(tmp_path, monkeypatch)
    source = sources(tmp_path)
    path = source / "market_data.db"
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("CREATE TABLE payload(value BLOB)")
        conn.execute("INSERT INTO payload VALUES(zeroblob(8000000))")
        conn.commit()
    ready, stop = tmp_path / "writer-ready", tmp_path / "writer-stop"
    script = """
import sqlite3, sys, time
from pathlib import Path
with sqlite3.connect(sys.argv[1]) as conn:
    Path(sys.argv[2]).touch()
    while not Path(sys.argv[3]).exists():
        conn.execute('UPDATE sample SET value=value+1')
        conn.commit()
        time.sleep(0.01)
"""
    import time
    with subprocess.Popen([sys.executable, "-c", script, str(path), str(ready), str(stop)]) as writer:
        try:
            deadline = time.monotonic() + 15
            while not ready.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert ready.exists()
            report = sandbox_snapshot(mod, target, source)
            assert all(row["backup_steps"] == [sqlite3.SQLITE_DONE] for row in report)
            with closing(sqlite3.connect(target / "data/market_data.db")) as conn:
                assert conn.execute("PRAGMA quick_check").fetchone() == ("ok",)
        finally:
            stop.touch()
            writer.wait(timeout=10)


def test_snapshot_rejects_mismatched_collector_marker(tmp_path, monkeypatch):
    mod, target = tool(), session(tmp_path, monkeypatch)
    source = sources(tmp_path)
    (source / (mod.COLLECTOR + ".identity")).write_text("b" * 32 + "\n")
    with pytest.raises(ValueError, match="collector_identity"):
        mod.backup_databases(target, source)
    assert not (target / "snapshot.json").exists()


def test_approved_copy_conversion_preserves_links_and_never_rebinds(census, tmp_path, monkeypatch):
    mod, target = tool(), session(tmp_path, monkeypatch)
    _, original, _ = census
    copied = target / "data/sa_capture.db"
    mod.backup_one(original, copied)
    plan = mod.conversion_plan(target)
    assert plan["counts"]["total_links"] == 227
    with pytest.raises(ValueError, match="approval"):
        mod.apply_plan(target, approved_hash="0" * 64)
    with closing(sqlite3.connect(copied)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 12
    result = mod.apply_plan(target, approved_hash=plan["plan_sha256"])
    assert result["status"] == "converted"
    with closing(sqlite3.connect(copied)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 14
        assert conn.execute("SELECT count(*) FROM sa_pick_article_links").fetchone()[0] == 227
        identity = conn.execute("SELECT * FROM sa_article_review_identity").fetchall()
    assert mod.apply_plan(target, approved_hash=plan["plan_sha256"])["status"] == "reused"
    with closing(sqlite3.connect(copied)) as conn:
        assert conn.execute("SELECT * FROM sa_article_review_identity").fetchall() == identity
    with closing(sqlite3.connect(target / "backups/sa_capture.before-conversion.db")) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 12
    with closing(sqlite3.connect(original)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 12
    with pytest.raises(ValueError, match="session"):
        mod.apply_plan(tmp_path, approved_hash=plan["plan_sha256"])
    with closing(sqlite3.connect(copied)) as conn:
        conn.execute("UPDATE sa_article_review_identity SET target_instance_id=?", ("00000000-0000-0000-0000-000000000001",))
        conn.commit()
    with pytest.raises(ValueError, match="identity"):
        mod.apply_plan(target, approved_hash=plan["plan_sha256"])


def test_session_sandbox_and_separate_native_registration(tmp_path, monkeypatch):
    mod, target = tool(), session(tmp_path, monkeypatch)
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-must-not-inherit")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "synthetic-must-not-inherit")
    env = mod.environment(target)
    assert not any(key in env for key in ("OPENAI_API_KEY", "ANTHROPIC_AUTH_TOKEN"))
    assert env["ARKSCOPE_DISABLE_SCHEDULER"] == "1"
    assert all(Path(env[key]).is_relative_to(target) for key in (*mod.DATABASES, "ARKSCOPE_LOCK_DIR"))
    argv = mod.sandbox(target, app=True, offline=True)
    assert argv[:4] == ["bwrap", "--ro-bind", "/", "/"] and "--unshare-net" in argv
    host = mod.register_native(target, extension_id="a" * 32)
    assert host != "com.mindfulrl.sa_alpha_picks"
    assert host in (target / "extension/background.js").read_text()
    manifest = json.loads((target / "browser-profile/NativeMessagingHosts" / (host + ".json")).read_text())
    assert manifest["allowed_origins"] == ["chrome-extension://" + "a" * 32 + "/"]
    assert Path(manifest["path"]).is_relative_to(target)
    escaped = target / "data/escape.db"
    escaped.symlink_to(tmp_path / "outside.db")
    with pytest.raises(ValueError, match="path"):
        mod.inside(target, escaped)


def test_electron_saves_route_checks_capability_and_runs_batch(tmp_path, monkeypatch):
    import shlex
    if not os.environ.get("DISPLAY"):
        pytest.skip("Real Electron request-boundary check requires a desktop display")
    mod, target = tool(), session(tmp_path, monkeypatch)
    build = subprocess.run(["node", str(mod.ROOT / "node_modules/vite/bin/vite.js"), "build", "--outDir", str(target / "web")],
        cwd=mod.ROOT / "apps/arkscope-web", capture_output=True, text=True, timeout=120)
    assert build.returncode == 0, build.stderr
    # Exercise the production main/preload and real API owners; replace only
    # provider I/O and input data. No test supplies an Origin header.
    (target / "sidecar.sh").write_text("#!/bin/sh\nexec " + shlex.join([
        sys.executable, "-B", str(mod.ROOT / "tests/sa_review_desktop_fixture.py")]) + "\n")
    log = target / "logs/desktop-flow.log"
    with log.open("wb") as output:
        result = subprocess.run(mod.sandbox(target, app=True, offline=True, display=True) + [
            str(mod.ROOT / "node_modules/electron/dist/electron"), "--no-sandbox",
            str(mod.ROOT / "tests/sa_review_desktop_fixture.cjs")], cwd=mod.ROOT,
            env=mod.environment(target, synthetic=True), stdout=output, stderr=output, timeout=150)
    assert result.returncode == 0, log.read_text()[-4000:]
    report = json.loads((target / "desktop-flow.json").read_text())
    assert report["completed"], report
    assert (report["preview_status"], report["wrong_token_status"], report["foreign_window_status"]) == (200, 401, 403)
    with sqlite3.connect(target / "data/batch.db") as conn:
        assert conn.execute("SELECT COUNT(*) FROM sa_article_link_provenance").fetchone()[0] == 1


def test_acceptance_guards_block_credentials_and_broker_before_access(tmp_path, monkeypatch):
    mod, target = tool(), session(tmp_path, monkeypatch)
    script = """
import asyncio
from src.auth_drivers.runtime_binding import api_key_client_options
from src.auth_drivers import token_store
from ib_insync.client import Client

for call, expected in (
    (lambda: api_key_client_options('openai'), 'acceptance_openai_api_key_disabled'),
    (lambda: token_store._kr_get('synthetic'), 'acceptance_synthetic_token_access_forbidden'),
    (lambda: asyncio.run(Client.connectAsync(None)), 'acceptance_ibkr_disabled'),
):
    try:
        call()
    except RuntimeError as error:
        assert str(error) == expected
    else:
        raise AssertionError(expected)
"""
    result = subprocess.run(mod.sandbox(target, app=True, offline=True) + [sys.executable, "-B", "-c", script],
        cwd=mod.ROOT, env=mod.environment(target, synthetic=True), capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


def test_private_browser_reaches_its_registered_native_host(tmp_path, monkeypatch):
    import shlex
    from playwright.sync_api import sync_playwright
    mod, target = tool(), session(tmp_path, monkeypatch)
    host_script = target / "native.sh"
    host_script.write_text(f"#!{sys.executable}\n" + """
import json, struct, sys
size = sys.stdin.buffer.read(4)
if len(size) == 4:
    sys.stdin.buffer.read(struct.unpack('=I', size)[0])
    value = json.dumps({'isolated': True}).encode()
    sys.stdout.buffer.write(struct.pack('=I', len(value)) + value)
    sys.stdout.buffer.flush()
""")
    with sync_playwright() as pw:
        browser_entry = target / "browser.sh"
        browser_entry.write_text("#!/bin/sh\nexec " + shlex.join(mod.sandbox(target, app=True) +
            [pw.chromium.executable_path]) + ' "$@"\n')
        browser_entry.chmod(0o700)
        browser = pw.chromium.launch_persistent_context(str(target / "browser-profile"),
            channel="chromium", executable_path=str(browser_entry), headless=True,
            env=mod.environment(target, synthetic=True),
            args=["--disable-extensions-except=" + str(target / "extension"),
                  "--load-extension=" + str(target / "extension")])
        try:
            worker = next(iter(browser.service_workers), None) or browser.wait_for_event("serviceworker")
            extension_id = worker.url.split("/")[2]
            host = mod.register_native(target, extension_id=extension_id)
            reply = worker.evaluate("""host => new Promise(resolve => {
              chrome.runtime.sendNativeMessage(host, {synthetic: true}, reply => {
                resolve({error: chrome.runtime.lastError?.message ?? null, reply: reply ?? null});
              });
            })""", host)
            assert reply == {"error": None, "reply": {"isolated": True}}, reply
        finally:
            browser.close()
