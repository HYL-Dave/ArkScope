"""D2 deployment boundaries, using disposable databases only."""

import asyncio
from contextlib import closing
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from src import sa_capture_store as store


CODE = "sa_capture_schema_deployment_required"
ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("concurrent_version", [0, 12])
def test_empty_initializer_rechecks_competing_commit_inside_writer_transaction(tmp_path, concurrent_version):
    path = tmp_path / "initialization-race.db"
    competing = []

    class RacingConnection(sqlite3.Connection):
        def execute(self, sql, parameters=()):
            if sql == "BEGIN IMMEDIATE" and not competing:
                # The outer admission read saw an empty version-0 database.
                # Commit through another real connection before taking its lock.
                with closing(sqlite3.connect(path)) as other:
                    other.execute("CREATE TABLE unrelated(value TEXT NOT NULL)")
                    other.execute("INSERT INTO unrelated VALUES('concurrent retained row')")
                    other.execute(f"PRAGMA user_version={concurrent_version}")
                    other.commit()
                    competing.append((path.read_bytes(), list(other.iterdump())))
            return super().execute(sql, parameters)

    with closing(sqlite3.connect(path, factory=RacingConnection)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 0
        assert conn.execute("SELECT name FROM sqlite_master").fetchall() == []
        with pytest.raises(store.SchemaDeploymentRequired) as caught:
            store.ensure_schema(conn)
        assert caught.value.code == CODE and caught.value.retryable is False
        assert len(competing) == 1
        assert not conn.in_transaction
        assert list(conn.iterdump()) == competing[0][1]
        assert conn.execute("PRAGMA user_version").fetchone()[0] == concurrent_version
        assert conn.execute("SELECT * FROM unrelated").fetchall() == [("concurrent retained row",)]
    assert path.read_bytes() == competing[0][0]


@pytest.fixture
def v12(tmp_path):
    from src.sa.holding_period_store import install

    path = tmp_path / "capture.db"
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript(store._SCHEMA)
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("BEGIN")
        install(conn)
        conn.execute("INSERT INTO schema_migrations VALUES(12,'synthetic')")
        conn.execute("INSERT INTO sa_articles(article_id,url,title) VALUES('retained','https://example.invalid','Retained')")
        conn.execute("PRAGMA user_version=12")
        conn.commit()
    return path


@pytest.fixture(params=[12, 13])
def hot_capture(v12, request):
    from tests.sa_article_review_fixtures import deploy_v13

    with closing(sqlite3.connect(v12)) as conn:
        if request.param == 13:
            deploy_v13(conn)
        conn.execute("PRAGMA journal_mode=DELETE")
        conn.executemany("INSERT INTO sa_article_comments(article_id,comment_id,comment_text) VALUES('retained',?,?)",
                         ((str(index), "x" * 2048) for index in range(2000)))
        conn.commit()
    # Force dirty-page spill, then exit without SQLite rollback/close. This
    # child uses only stdlib and disposable fixture data, never application code.
    subprocess.run([sys.executable, "-I", "-c", """
import os, sqlite3, sys
conn = sqlite3.connect(sys.argv[1])
conn.execute('PRAGMA cache_size=5')
conn.execute('BEGIN IMMEDIATE')
conn.execute('UPDATE sa_article_comments SET comment_text=?', ('z' * 2048,))
os._exit(0)
""", str(v12)], check=True, timeout=20)
    journal = Path(str(v12) + "-journal")
    assert journal.stat().st_size > 4096
    assert journal.read_bytes()[:8] != bytes(8)
    return v12, journal


def test_hot_journal_refusal_preserves_database_and_journal(hot_capture):
    path, journal = hot_capture
    before = path.read_bytes(), journal.read_bytes()
    with pytest.raises(store.SchemaDeploymentRequired) as caught:
        with closing(store.connect(str(path))):
            pytest.fail("uninspectable database admitted a writer")
    # Check preservation first: a post-recovery gate is too late even if typed.
    assert (path.read_bytes(), journal.read_bytes() if journal.exists() else None) == before
    assert caught.value.code == CODE and caught.value.retryable is False
    assert "inspection" in str(caught.value) and "recovery" in str(caught.value)
    assert isinstance(caught.value.__cause__, sqlite3.Error)
    assert not Path(str(path) + "-wal").exists()
    assert not Path(str(path) + "-shm").exists()


def test_hot_journal_read_only_access_never_recovers(hot_capture):
    path, journal = hot_capture
    before = path.read_bytes(), journal.read_bytes()
    with closing(store.connect(str(path), read_only=True)) as conn:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("SELECT title FROM sa_articles").fetchall()
    assert (path.read_bytes(), journal.read_bytes()) == before


def test_native_host_fails_closed_when_schema_cannot_be_inspected(hot_capture, monkeypatch):
    from src import sa_native_host

    path, journal = hot_capture
    monkeypatch.setenv("ARKSCOPE_SA_DB", str(path))
    before = path.read_bytes(), journal.read_bytes()
    result = sa_native_host.handle_message({"action": "save_articles_meta", "articles": []})
    assert result["status"] == "error" and result["error_code"] == CODE
    assert result["retryable"] is False
    assert result["message"] == (
        "SA capture schema could not be inspected safely; stop captures and obtain authorized inspection/recovery.")
    assert str(path) not in result["message"]
    assert (path.read_bytes(), journal.read_bytes()) == before


def test_native_host_readonly_open_failure_is_safe_and_never_opens_writer(v12, monkeypatch):
    from src import sa_native_host

    monkeypatch.setenv("ARKSCOPE_SA_DB", str(v12))
    before, opened = v12.read_bytes(), []

    def failed_open(path, **kwargs):
        opened.append((path, kwargs))
        raise sqlite3.OperationalError("private fixture detail: " + str(v12))

    monkeypatch.setattr(store.sqlite3, "connect", failed_open)
    result = sa_native_host.handle_message({"action": "save_articles_meta", "articles": []})
    assert result == {
        "status": "error", "error_code": CODE, "retryable": False,
        "message": "SA capture schema could not be inspected safely; stop captures and obtain authorized inspection/recovery.",
    }
    assert opened == [(v12.resolve().as_uri() + "?mode=ro", {"uri": True, "timeout": 10.0})]
    assert v12.read_bytes() == before
    # The projection belongs to native preflight, not the ordinary readonly API.
    with pytest.raises(sqlite3.OperationalError, match="private fixture detail"):
        store.connect(str(v12), read_only=True)
    assert opened[1:] == opened[:1]


def test_app_lifespan_survives_uninspectable_capture(hot_capture, tmp_path, monkeypatch):
    from src.api.app import create_app, lifespan
    from src.tools.data_access import DataAccessLayer

    path, journal = hot_capture
    monkeypatch.setenv("ARKSCOPE_SA_DB", str(path))
    monkeypatch.setenv("ARKSCOPE_PROFILE_DB", str(tmp_path / "profile.db"))
    monkeypatch.setenv("ARKSCOPE_MARKET_DB", str(tmp_path / "market.db"))
    monkeypatch.setenv("ARKSCOPE_DISABLE_SCHEDULER", "1")
    before = path.read_bytes(), journal.read_bytes()

    async def start():
        async with lifespan(create_app()):
            dal = DataAccessLayer(base_path=tmp_path)
            with pytest.raises(store.SchemaDeploymentRequired):
                dal._backend._sa_conn()

    asyncio.run(start())
    assert (path.read_bytes(), journal.read_bytes()) == before


@pytest.mark.parametrize("failure", ["malformed", "cannot-open"])
def test_uninspectable_preflight_never_opens_writer(v12, monkeypatch, failure):
    if failure == "malformed":
        v12.write_bytes(b"synthetic non-SQLite bytes")
    before, opened = v12.read_bytes(), []
    original = sqlite3.connect

    def track(path, **kwargs):
        opened.append((path, kwargs))
        if failure == "cannot-open":
            raise sqlite3.OperationalError("synthetic unavailable read-only open")
        return original(path, **kwargs)

    monkeypatch.setattr(store.sqlite3, "connect", track)
    with pytest.raises(store.SchemaDeploymentRequired, match="inspection.*recovery") as caught:
        store.connect(str(v12))
    assert caught.value.retryable is False
    assert opened == [(v12.resolve().as_uri() + "?mode=ro", {"uri": True, "timeout": 30.0})]
    assert v12.read_bytes() == before


def test_historical_preflight_never_opens_writer(v12, monkeypatch):
    before, opened = v12.read_bytes(), []
    original = sqlite3.connect

    def track(path, **kwargs):
        opened.append((path, kwargs))
        return original(path, **kwargs)

    monkeypatch.setattr(store.sqlite3, "connect", track)
    with pytest.raises(store.SchemaDeploymentRequired) as caught:
        store.connect(str(v12))
    assert not isinstance(caught.value, store.SchemaInspectionRequired)
    assert opened == [(v12.resolve().as_uri() + "?mode=ro", {"uri": True, "timeout": 30.0})]
    assert v12.read_bytes() == before


def test_healthy_v13_delete_mode_restores_normal_writer_pragmas(tmp_path):
    path = tmp_path / "healthy-delete.db"
    with closing(store.connect(str(path))) as conn:
        assert conn.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete"
    with closing(store.connect(str(path))) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 30000
        assert not conn.in_transaction
        conn.execute("INSERT INTO sa_articles(article_id,url,title) VALUES('normal','https://example.invalid','Normal')")
        conn.commit()
    with closing(store.connect(str(path), read_only=True)) as conn:
        assert conn.execute("SELECT title FROM sa_articles").fetchone()[0] == "Normal"


def test_healthy_v13_wal_preflight_sees_committed_rows_without_checkpoint(tmp_path):
    path = tmp_path / "healthy.db"
    with closing(store.connect(str(path))) as writer:
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("INSERT INTO sa_articles(article_id,url,title) VALUES('wal','https://example.invalid','WAL visible')")
        writer.commit()
        wal = Path(str(path) + "-wal")
        before = path.read_bytes(), wal.read_bytes()
        with closing(store.connect(str(path))) as reader:
            assert reader.execute("SELECT title FROM sa_articles WHERE article_id='wal'").fetchone()[0] == "WAL visible"
            assert reader.execute("PRAGMA foreign_keys").fetchone()[0] == 1
            assert reader.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
            assert not reader.in_transaction
        assert (path.read_bytes(), wal.read_bytes()) == before


def test_preflight_reads_version_from_live_wal(v12):
    from tests.sa_article_review_fixtures import deploy_v14

    with closing(sqlite3.connect(v12)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("BEGIN")
        assert writer.execute("PRAGMA user_version").fetchone()[0] == 12
        historical = v12.read_bytes()
        # Keep the v12 reader snapshot so the authorized transition cannot be
        # checkpointed into the main file when the deployment writer closes.
        with closing(sqlite3.connect(v12)) as deployment:
            deploy_v14(deployment)
        wal = Path(str(v12) + "-wal")
        assert wal.stat().st_size > 0
        assert v12.read_bytes() == historical
        assert writer.execute("PRAGMA user_version").fetchone()[0] == 12
        before = v12.read_bytes(), wal.read_bytes()
        with closing(store.connect(str(v12))) as conn:
            assert conn.execute("PRAGMA user_version").fetchone()[0] == 14
        assert (v12.read_bytes(), wal.read_bytes()) == before


@pytest.mark.parametrize("version", [12, 13])
def test_read_only_uri_quotes_literal_filename(v12, version):
    from tests.sa_article_review_fixtures import deploy_v13

    if version == 13:
        with closing(sqlite3.connect(v12)) as conn:
            deploy_v13(conn)
    path = v12.with_name("capture ?#%.db")
    v12.rename(path)
    before = path.read_bytes()
    with closing(store.connect(str(path), read_only=True)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == version
        assert conn.execute("SELECT title FROM sa_articles").fetchone()[0] == "Retained"
    assert path.read_bytes() == before


def test_missing_read_only_store_stays_in_memory(tmp_path):
    path = tmp_path / "missing.db"
    with closing(store.connect(str(path), read_only=True)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 14
        assert not conn.execute("SELECT 1 FROM sa_articles").fetchall()
    assert not path.exists()


@pytest.mark.parametrize("entry", ["connect", "ensure"])
@pytest.mark.parametrize("version", range(1, 13))
def test_v12_write_refusal_is_typed_and_precedes_mutating_pragmas(v12, entry, version):
    with closing(sqlite3.connect(v12)) as conn:
        conn.execute(f"PRAGMA user_version={version}")
    before = v12.read_bytes()
    with closing(sqlite3.connect(v12)) as conn:
        trace = []
        conn.set_trace_callback(trace.append)
        with pytest.raises(RuntimeError, match=CODE) as caught:
            if entry == "connect":
                with closing(store.connect(str(v12))):
                    pytest.fail("ordinary write connect admitted v12")
            else:
                store.ensure_schema(conn)
        assert caught.value.code == CODE
        assert conn.execute("PRAGMA user_version").fetchone()[0] == version
        assert not any("journal_mode =" in sql.lower() for sql in trace)
    assert v12.read_bytes() == before
    assert not Path(str(v12) + "-wal").exists()
    assert not Path(str(v12) + "-shm").exists()


def test_v12_retained_read_does_not_migrate_or_write(v12):
    before = v12.read_bytes()
    with closing(store.connect(str(v12), read_only=True)) as conn:
        assert conn.execute("SELECT title FROM sa_articles").fetchone()[0] == "Retained"
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("DELETE FROM sa_articles")
    assert v12.read_bytes() == before


def test_v12_wal_visible_data_and_files_survive_refusal(v12):
    with closing(sqlite3.connect(v12)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("UPDATE sa_articles SET title='WAL retained'")
        writer.commit()
        wal = Path(str(v12) + "-wal")
        before = v12.read_bytes(), wal.read_bytes()
        with closing(store.connect(str(v12), read_only=True)) as reader:
            assert reader.execute("SELECT title FROM sa_articles").fetchone()[0] == "WAL retained"
        with pytest.raises(store.SchemaDeploymentRequired):
            store.connect(str(v12))
        assert (v12.read_bytes(), wal.read_bytes()) == before


@pytest.mark.parametrize("existing", [False, True])
def test_only_genuinely_empty_stores_initialize_v14(tmp_path, existing):
    path = tmp_path / "empty.db"
    if existing:
        sqlite3.connect(path).close()
    with closing(store.connect(str(path))) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 14
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert [r[0] for r in conn.execute("SELECT version FROM schema_migrations ORDER BY version")] == [11, 12, 13, 14]
        from src.sa.article_review_schema import validate_review_schema
        validate_review_schema(conn, installed=True)


def test_nonempty_unversioned_store_is_not_a_fresh_install(tmp_path):
    path = tmp_path / "unversioned.db"
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("CREATE TABLE retained(value)")
        conn.execute("INSERT INTO retained VALUES('keep')")
        conn.commit()
    before = path.read_bytes()
    with pytest.raises(RuntimeError, match=CODE):
        store.connect(str(path))
    assert path.read_bytes() == before


def test_empty_admission_uses_one_snapshot_during_concurrent_initialization(tmp_path):
    from types import SimpleNamespace

    path = tmp_path / "concurrent-empty.db"
    initialized = []

    class Interleaved(sqlite3.Connection):
        def execute(self, sql, *args, **kwargs):
            result = super().execute(sql, *args, **kwargs)
            if sql == "PRAGMA user_version" and not initialized:
                def fetchone():
                    row = result.fetchone()
                    assert row == (0,)
                    initialized.append(True)
                    with closing(store.connect(str(path))):
                        pass
                    return row
                return SimpleNamespace(fetchone=fetchone)
            return result

    with closing(sqlite3.connect(path, factory=Interleaved)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        store.require_deployed(conn)
        assert initialized == [True]
        assert not conn.in_transaction
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 14


def test_deployment_authorization_binds_operation_paths_manifest_and_operator(v12):
    from src.sa.capture_deployment import DeploymentAuthorization, require_authorization

    before = v12.read_bytes()
    cold = v12.with_name("synthetic-backup.db")
    target = dict(operation="migrate", source=v12, backup=cold, manifest_sha256="a" * 64)
    valid = DeploymentAuthorization(**{**target, "source": str(v12), "backup": str(cold)},
                                    actor="offline-test", approval_reference="synthetic-window")
    for invalid in (None, True, {"approved": True}, replace(valid, operation="downgrade"),
                    replace(valid, source=str(cold)), replace(valid, backup=str(v12)),
                    replace(valid, manifest_sha256="b" * 64), replace(valid, actor=""),
                    replace(valid, approval_reference="")):
        with pytest.raises(ValueError, match="authorization"):
            require_authorization(invalid, **target)
    require_authorization(valid, **target)
    # A valid maintenance grant is not an ordinary capture writer permission.
    with pytest.raises(store.SchemaDeploymentRequired):
        store.connect(str(v12))
    assert v12.read_bytes() == before and not cold.exists()


@pytest.mark.parametrize("action", ["save_articles_meta", "save_market_news", "refresh", "get_comment_repair_state"])
def test_native_host_reports_nonretryable_deployment_gate(v12, monkeypatch, action):
    from src import sa_native_host

    monkeypatch.setenv("ARKSCOPE_SA_DB", str(v12))
    before = v12.read_bytes()
    result = sa_native_host.handle_message({"action": action, "scope": "current", "articles": [], "items": [], "picks": []})
    assert result["status"] == "error"
    assert result["error_code"] == CODE
    assert result["retryable"] is False
    assert "deployment" in result["message"].lower()
    assert v12.read_bytes() == before


def test_app_lifespan_and_dal_survive_v12_without_upgrading(v12, tmp_path, monkeypatch):
    from src.api.app import create_app, lifespan
    from src.tools.data_access import DataAccessLayer

    monkeypatch.setenv("ARKSCOPE_SA_DB", str(v12))
    monkeypatch.setenv("ARKSCOPE_PROFILE_DB", str(tmp_path / "profile.db"))
    monkeypatch.setenv("ARKSCOPE_MARKET_DB", str(tmp_path / "market.db"))
    monkeypatch.setenv("ARKSCOPE_DISABLE_SCHEDULER", "1")
    before = v12.read_bytes()

    async def start():
        async with lifespan(create_app()):
            dal = DataAccessLayer(base_path=tmp_path)
            with closing(dal._backend._sa_read()) as conn:
                assert conn.execute("PRAGMA user_version").fetchone()[0] == 12
            with pytest.raises(RuntimeError, match=CODE):
                dal._backend._sa_conn()

    asyncio.run(start())
    assert v12.read_bytes() == before


def test_extension_maps_deployment_to_nonretryable_persistence_failure():
    # Execute the production mapper, not a test reimplementation. Node is run
    # inside the controller's loopback-only namespace by the D2 test launcher.
    script = """const fs = require('fs'), vm = require('vm');
const source = fs.readFileSync(process.argv[1], 'utf8');
const begin = source.indexOf('function extensionNativeFailure(');
const end = source.indexOf('function recordNativeExtensionFailure(', begin);
const context = {};
vm.createContext(context); vm.runInContext(source.slice(begin, end), context);
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), context);
const response = {status:'error',error_code:'sa_capture_schema_deployment_required',retryable:false};
let sends = 0;
context.NATIVE_HOST = 'synthetic';
context.chrome = {runtime:{lastError:null,sendNativeMessage:(_host,_msg,done)=>{sends++;done(response);}}};
context.setTimeout = ()=>{throw Error('deployment error scheduled retry');};
const sendBegin = source.indexOf('function sendNativeMessage2(');
const sendEnd = source.indexOf('// --- Persistence ---', sendBegin);
vm.runInContext(source.slice(sendBegin,sendEnd),context);
context.sendNativeMessage2({action:'save_articles_meta'}).then(reply=>{
if (sends !== 1 || reply.retryable !== false) throw Error('unexpected native retry');
const mapped = context.extensionNativeFailure(reply);
const collector = context.SAExtensionDiagnostics.createCollector({now:()=>new Date('2026-10-22T00:00:00Z')});
if (!collector.record({...mapped, target_kind:'phase', attempt_count:1})) throw Error('diagnostic rejected');
console.log(JSON.stringify(collector.freeze()));
});
"""
    result = subprocess.run(["node", "-e", script, str(ROOT / "extensions/sa_alpha_picks/background.js"),
                             str(ROOT / "extensions/sa_alpha_picks/extension_diagnostics.js")],
                            check=True, capture_output=True, text=True)
    envelope = json.loads(result.stdout)
    assert len(envelope["entries"]) == 1
    entry = envelope["entries"][0]
    assert (entry["stage"], entry["reason_code"], entry["retryable"]) == ("local_persistence", CODE, False)
    from src.sa.extension_diagnostics import project_extension_diagnostics

    projected = project_extension_diagnostics(envelope, started_at="2026-10-21T00:00:00Z",
                                              finished_at="2026-10-23T00:00:00Z")
    assert projected["status"] == "recorded"
