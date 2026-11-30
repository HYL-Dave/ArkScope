"""Offline owner migration contracts; all databases are disposable true v12 inputs."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import importlib.util
import json
import sqlite3
import sys

import pytest

from src import sa_capture_store as store
from tests.sa_article_review_fixtures import create_review_case, deploy_v13, deploy_v14
from tests.sa_schema_fixtures import connect_deployed, migrate_legacy_to_v12
from tests.sa_period_article_fixtures import article, link


PROFILE = "10000000-0000-4000-8000-000000000001"
SOURCE = "20000000-0000-4000-8000-000000000002"
INSTANCE = "30000000-0000-4000-8000-000000000003"
SHA = "a" * 64
AT = "2026-10-19T00:00:00+00:00"
TABLES = {
    "sa_article_review_identity", "sa_article_review_batches", "sa_article_review_units",
    "sa_article_review_dossiers", "sa_article_review_decisions", "sa_article_link_provenance",
    "sa_article_background_relations", "sa_article_review_suppressions", "sa_article_focus_overrides",
    "sa_article_review_receipts", "sa_article_review_objects", "sa_article_review_refs",
    "sa_article_review_checkpoints",
}


def schema_api():
    assert importlib.util.find_spec("src.sa.article_review_schema"), "missing v13 owner schema"
    from src.sa import article_review_schema
    return article_review_schema


def approval(**changes):
    return {"schema_version": 1, "operation": "bind_review_identity", "profile_id": PROFILE,
            "source_store_id": SOURCE, "target_instance_id": INSTANCE,
            "source_schema_version": 12, "manifest_sha256": SHA, "checkpoint_id": "checkpoint-1",
            "actor": "reviewed-operator", "approved_at": AT,
            "migration_approved": True, "binding_approved": True, **changes}


def rows(conn, sql):
    return [tuple(r) for r in conn.execute(sql)]


def gates(conn):
    assert rows(conn, "PRAGMA integrity_check") == [("ok",)]
    assert rows(conn, "PRAGMA foreign_key_check") == []


def snapshot(conn):
    objects = rows(conn, "SELECT type,name,tbl_name,rootpage,sql FROM sqlite_master ORDER BY name")
    data = {r[1]: rows(conn, f'SELECT * FROM "{r[1]}" ORDER BY 1')
            for r in objects if r[0] == "table" and r[1] != "schema_migrations"}
    return objects, data


def upgraded(tmp_path):
    conn, projection = create_review_case(tmp_path / "review.db")
    deploy_v13(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 13
    return conn, projection


def seed_decision(conn, decision="model-1", origin="model"):
    conn.execute("INSERT OR IGNORE INTO sa_article_review_batches "
                 "(batch_id,request_id,authorization_json,manifest_sha256,state,created_at) "
                 "VALUES ('batch-1','request-1','{}',?,'prepared',?)", (SHA, AT))
    conn.execute("INSERT OR IGNORE INTO sa_article_review_units "
                 "(batch_id,unit_id,input_sha256,stage,state) VALUES ('batch-1','unit-1',?,'comparison','queued')", (SHA,))
    conn.execute("INSERT INTO sa_article_review_decisions "
                 "(decision_id,batch_id,unit_id,decision_key,schema_version,origin,output_json,"
                 "output_sha256,logical_action_sha256,created_at) VALUES (?,'batch-1','unit-1',?,1,?,'{}',?,?,?)",
                 (decision, decision, origin, hashlib.sha256(b"{}").hexdigest(), SHA, AT))


def insert_unit(conn, state):
    conn.execute("INSERT INTO sa_article_review_batches "
                 "(batch_id,request_id,authorization_json,manifest_sha256,state,created_at) "
                 "VALUES ('batch-1','request-1','{}',?,'prepared',?)", (SHA, AT))
    conn.execute("INSERT INTO sa_article_review_units "
                 "(batch_id,unit_id,input_sha256,stage,state,dispatch_id,outcome_json) "
                 "VALUES ('batch-1','unit-1',?,'comparison',?,'dispatch-1',?)",
                 (SHA, state, '{"reason":"retained-outcome"}'))


@pytest.mark.parametrize("state", ["queued", "preparing", "running", "validated", "applied", "reused",
                                   "needs-evidence", "conflict", "failed", "interrupted"])
def test_exact_approved_unit_states_survive_reopen(tmp_path, state):
    conn, _ = upgraded(tmp_path)
    insert_unit(conn, state)
    conn.commit()
    conn.close()
    with connect_deployed(str(tmp_path / "review.db")) as reopened:
        assert rows(reopened, "SELECT state,dispatch_id,outcome_json FROM sa_article_review_units") == [
            (state, "dispatch-1", '{"reason":"retained-outcome"}')]


@pytest.mark.parametrize("state", ["prepared", "dispatched", "deferred", "cancelled", "unknown"])
def test_lossy_or_unknown_unit_states_are_rejected(tmp_path, state):
    conn, _ = upgraded(tmp_path)
    with pytest.raises(sqlite3.IntegrityError):
        insert_unit(conn, state)
    conn.rollback()
    conn.close()


def test_cancellation_request_is_durable_without_losing_running_dispatch_or_outcome(tmp_path):
    conn, _ = upgraded(tmp_path)
    columns = {r[1] for r in conn.execute("PRAGMA table_info(sa_article_review_units)")}
    assert "cancellation_requested" in columns
    insert_unit(conn, "running")
    before = rows(conn, "SELECT state,dispatch_id,outcome_json FROM sa_article_review_units")
    assert rows(conn, "SELECT cancellation_requested FROM sa_article_review_units") == [(0,)]
    conn.execute("UPDATE sa_article_review_units SET cancellation_requested=1")
    conn.commit()
    conn.close()
    with connect_deployed(str(tmp_path / "review.db")) as reopened:
        assert rows(reopened, "SELECT state,dispatch_id,outcome_json FROM sa_article_review_units") == before
        assert rows(reopened, "SELECT cancellation_requested FROM sa_article_review_units") == [(1,)]


@pytest.mark.parametrize("invalid", [None, -1, 2, 0.5, "true"])
def test_cancellation_request_is_a_nonnullable_boolean(tmp_path, invalid):
    conn, _ = upgraded(tmp_path)
    assert "cancellation_requested" in {r[1] for r in conn.execute("PRAGMA table_info(sa_article_review_units)")}
    insert_unit(conn, "validated")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE sa_article_review_units SET cancellation_requested=?", (invalid,))
    conn.rollback()
    conn.close()


def background(conn, **changes):
    values = {"relation_id": "relation-1", "article_id": "a000", "level": "stock", "target_key": "QXAT",
              "identity_id": "QXAT", "period_id": None, "tier": "background", "reason": "Retained context",
              "keypoints": '["Margins"]', "paragraph_refs": '["p1"]', "image_version_refs": "[]",
              "model_decision_id": "model-1", "source_version_sha256": SHA, "created_at": AT, **changes}
    conn.execute("INSERT INTO sa_article_background_relations (" + ",".join(values) + ") VALUES (" +
                 ",".join("?" for _ in values) + ")", tuple(values.values()))


def renamed_retirement_case(tmp_path):
    from dataclasses import replace
    from datetime import datetime
    from src.sa.holding_period_store import apply_period_transition
    from src.sa.holding_periods import plan_period_transition
    from tests.sa_holding_period_fixtures import identity, pair, pick

    conn, projection = upgraded(tmp_path)
    conn.execute("BEGIN IMMEDIATE")
    schema_api().bind_review_identity(conn, profile_id=PROFILE, source_store_id=SOURCE, approval=approval())
    seed_decision(conn)
    pid = next(iter(projection.periods))
    background(conn, period_id=pid)
    conn.execute("INSERT INTO sa_article_review_suppressions "
        "(suppression_id,scope,article_id,level,target_key,identity_id,period_id,kind,role,subtype,"
        "source_version_sha256,blocks_stock_promotion,actor,decision_id) "
        "VALUES ('sup-1','relationship','a000','stock','QXAT','QXAT',?,'stock','update','thesis_update',?,1,'human','model-1')",
        (pid, SHA))
    conn.commit()
    values = (pick(70, "QXAT", "2026-10-15", security="NEW"),)
    at = datetime.fromisoformat(AT)
    transition = plan_period_transition(projection, pair(values, pair_id="rename", now=at), values,
        replace(identity(values), security_references={"QXAT": "NEW"}), now=at)
    assert transition.status == "admitted"
    conn.execute("BEGIN IMMEDIATE")
    apply_period_transition(conn, transition, expected_revision=projection.semantic_revision)
    conn.commit()
    assert conn.execute("SELECT security_key FROM sa_holding_periods WHERE period_id=?", (pid,)).fetchone()[0] == "NEW"
    return conn, pid


@pytest.mark.parametrize("table,terminal", [("sa_article_background_relations", "revoked_at"),
                                           ("sa_article_review_suppressions", "released_at")])
def test_stale_identity_allows_only_terminal_retirement_with_all_history_unchanged(tmp_path, table, terminal):
    conn, _ = renamed_retirement_case(tmp_path)
    try:
        before = dict(conn.execute(f"SELECT * FROM {table}").fetchone())
        conn.execute(f"UPDATE {table} SET {terminal}=?", (AT,))
        after = dict(conn.execute(f"SELECT * FROM {table}").fetchone())
        assert after == dict(before, **{terminal: AT})
        assert after["identity_id"] == after["target_key"] == "QXAT"
        with pytest.raises(sqlite3.IntegrityError, match="period_identity_mismatch"):
            conn.execute(f"UPDATE {table} SET {terminal}=NULL")
        assert dict(conn.execute(f"SELECT * FROM {table}").fetchone()) == after
        gates(conn)
    finally:
        conn.close()


def test_retirement_guard_covers_every_historical_column(tmp_path):
    conn, _ = upgraded(tmp_path)
    api = schema_api()
    try:
        for table, (terminal, columns) in api._RETIREMENT_COLUMNS.items():
            actual = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
            assert set(columns) == actual - {terminal}
            sql = api._DDL[table + "_period_update"]
            assert all(f"NEW.{column} IS OLD.{column}" in sql for column in columns)
        normalized = {name: " ".join(sql.split()) for name, sql in api._DDL.items()}
        payload = json.dumps(normalized, sort_keys=True, separators=(",", ":")).encode()
        print("v13 normalized owner DDL sha256=" + hashlib.sha256(payload).hexdigest())
    finally:
        conn.close()


@pytest.mark.parametrize("table,terminal,change", [
    ("sa_article_background_relations", "revoked_at", "identity_id='NEW',target_key='NEW'"),
    ("sa_article_background_relations", "revoked_at", "period_id=NULL"),
    ("sa_article_background_relations", "revoked_at", "reason='rewritten body'"),
    ("sa_article_background_relations", "revoked_at", "keypoints='[\"rewritten\"]'"),
    ("sa_article_background_relations", "revoked_at", "paragraph_refs='[\"other\"]'"),
    ("sa_article_background_relations", "revoked_at", "source_version_sha256='" + "b" * 64 + "'"),
    ("sa_article_review_suppressions", "released_at", "identity_id='NEW',target_key='NEW'"),
    ("sa_article_review_suppressions", "released_at", "period_id=NULL"),
    ("sa_article_review_suppressions", "released_at", "actor='another-human'"),
    ("sa_article_review_suppressions", "released_at", "blocks_stock_promotion=0"),
    ("sa_article_review_suppressions", "released_at", "source_version_sha256='" + "b" * 64 + "'"),
])
def test_stale_retirement_cannot_rebind_or_rewrite_evidence(tmp_path, table, terminal, change):
    conn, _ = renamed_retirement_case(tmp_path)
    try:
        before = snapshot(conn)
        with pytest.raises(sqlite3.IntegrityError, match="period_identity_mismatch"):
            conn.execute(f"UPDATE {table} SET {terminal}=?,{change}", (AT,))
        assert snapshot(conn) == before
    finally:
        conn.close()


def test_v12_upgrade_preserves_links_and_history(tmp_path):
    conn, _ = create_review_case(tmp_path / "history.db", symbol="QXAB")
    link(conn, 70, "a000", "exit", "2026-10-15", source="user", link_id=117)
    conn.execute("UPDATE sa_pick_article_links SET revoked_at=? WHERE link_id=117", (AT,))
    link(conn, 70, "a000", "update", None, link_id=223)
    conn.execute("UPDATE sa_pick_article_links SET supersedes_link_id=117 WHERE link_id=223")
    conn.execute("INSERT INTO sa_pick_article_decisions VALUES (9,70,'a000','exit','2026-10-15','rejected','human',?)", (AT,))
    conn.execute("INSERT INTO sa_article_comments(article_id,comment_id,comment_text) VALUES ('a000','comment-1','retained words')")
    conn.commit()
    gates(conn)
    before, contents = snapshot(conn)
    trace = []
    conn.set_trace_callback(trace.append)
    mutations = []
    def record(action, arg1, arg2, *_):
        if action in {sqlite3.SQLITE_ALTER_TABLE, sqlite3.SQLITE_DROP_TABLE, sqlite3.SQLITE_UPDATE,
                      sqlite3.SQLITE_DELETE, sqlite3.SQLITE_INSERT, sqlite3.SQLITE_CREATE_TABLE}:
            mutations.append((action, arg1, arg2))
        return sqlite3.SQLITE_OK
    conn.set_authorizer(record)
    deploy_v13(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 13
    after, _ = snapshot(conn)
    assert set(before).issubset(set(after))  # includes root pages, CHECKs, triggers and indexes
    for table, expected in contents.items():
        assert rows(conn, f'SELECT * FROM "{table}" ORDER BY 1') == expected
    assert not any("sa_pick_article_links" in (arg1, arg2) for _, arg1, arg2 in mutations)
    assert sum(sql == "PRAGMA integrity_check" for sql in trace) == 2
    assert sum(sql == "PRAGMA foreign_key_check" for sql in trace) == 2
    assert rows(conn, "SELECT * FROM sa_article_review_identity") == []
    gates(conn)
    installed = snapshot(conn)
    schema_api().validate_review_schema(conn, installed=True)
    assert snapshot(conn) == installed
    conn.close()


def test_background_schema_is_not_holding_membership(tmp_path):
    conn, projection = upgraded(tmp_path)
    seed_decision(conn)
    pid = next(iter(projection.periods))
    protected = {t: rows(conn, f"SELECT * FROM {t}") for t in
                 ("sa_pick_article_links", "sa_holding_period_members", "sa_holding_events")}
    background(conn, period_id=pid)
    for change in ({"tier": "incidental", "period_id": pid}, {"identity_id": None}, {"identity_id": "OTHER", "period_id": pid},
                   {"level": "sector", "identity_id": "QXAT"}, {"level": "market", "identity_id": None, "period_id": pid},
                   {"tier": "unrelated"}, {"period_id": "missing"}, {"target_key": "../bad"}):
        with pytest.raises(sqlite3.IntegrityError):
            background(conn, relation_id="invalid", **change)
    with pytest.raises(sqlite3.IntegrityError):
        link(conn, 70, "a000", "context", "2026-10-15")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO sa_article_link_provenance VALUES (999,'model-1',NULL)")
    lid = link(conn, 70, "a000", "update", None)
    for decision in (None, "missing"):
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO sa_article_link_provenance VALUES (?,?,NULL)", (lid, decision))
    conn.execute("INSERT INTO sa_article_link_provenance VALUES (?,'model-1',NULL)", (lid,))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM sa_pick_article_links WHERE link_id=?", (lid,))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM sa_article_review_decisions WHERE decision_id='model-1'")
    conn.execute("UPDATE sa_article_background_relations SET revoked_at=?", (AT,))
    background(conn, relation_id="relation-2", tier="incidental", period_id=pid, supersedes_relation_id="relation-1")
    assert rows(conn, "SELECT role,link_source FROM sa_pick_article_links") == [("update", "auto")]
    for t, expected in protected.items():
        if t != "sa_pick_article_links":
            assert rows(conn, f"SELECT * FROM {t}") == expected
    gates(conn)
    conn.close()


def test_copy_first_identity_can_be_explicitly_bound_without_production_prewrite(tmp_path):
    conn, _ = upgraded(tmp_path)
    api = schema_api()
    assert rows(conn, "SELECT * FROM sa_article_review_identity") == []
    with pytest.raises(ValueError, match="transaction"):
        api.bind_review_identity(conn, profile_id=PROFILE, source_store_id=SOURCE, approval=approval())
    conn.execute("BEGIN IMMEDIATE")
    api.bind_review_identity(conn, profile_id=PROFILE, source_store_id=SOURCE, approval=approval())
    conn.commit()
    before = rows(conn, "SELECT * FROM sa_article_review_identity")
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        api.bind_review_identity(conn, profile_id=PROFILE, source_store_id=SOURCE, approval=approval())
    assert rows(conn, "SELECT * FROM sa_article_review_identity") == before
    conn.execute("BEGIN IMMEDIATE")
    with pytest.raises(ValueError, match="bound"):
        api.bind_review_identity(conn, profile_id=PROFILE, source_store_id=INSTANCE,
                                 approval=approval(source_store_id=INSTANCE))
    conn.rollback()
    from src.sa.article_review_evidence import ReviewScope, _owner_rows
    assert _owner_rows(conn, ReviewScope(mode="articles", article_ids=("a000",)), PROFILE, SOURCE)[1] == "installed"
    conn.close()


@pytest.mark.parametrize("change", [{"binding_approved": False}, {"migration_approved": False},
    {"source_store_id": INSTANCE}, {"profile_id": INSTANCE}, {"extra": "secret"}, {"schema_version": 2},
    {"manifest_sha256": "bad"}, {"checkpoint_id": "../bad"}, {"actor": "../bad"},
    {"target_instance_id": "not-a-uuid"}, {"approved_at": "yesterday"}, {"binding_approved": 1},
    {"schema_version": True}, {"profile_id": "00000000-0000-0000-0000-000000000000"}])
def test_identity_binding_rejects_unreviewed_or_mismatched_approval(tmp_path, change):
    conn, _ = upgraded(tmp_path)
    conn.execute("BEGIN IMMEDIATE")
    with pytest.raises(ValueError):
        schema_api().bind_review_identity(conn, profile_id=PROFILE, source_store_id=SOURCE, approval=approval(**change))
    assert rows(conn, "SELECT * FROM sa_article_review_identity") == []
    conn.rollback()
    conn.close()


def test_installer_requires_transaction_and_foreign_keys(tmp_path):
    conn, _ = create_review_case(tmp_path / "v12.db")
    api = schema_api()
    with pytest.raises(ValueError, match="transaction"):
        api.install_review_schema(conn)
    conn.execute("PRAGMA foreign_keys=OFF")
    conn.execute("BEGIN")
    with pytest.raises(ValueError, match="foreign_keys"):
        api.install_review_schema(conn)
    conn.rollback()
    conn.close()


@pytest.mark.parametrize("fault", ["installer", "version_stamp"])
def test_current_conversion_rolls_back_all_ddl_and_migration_history(tmp_path, monkeypatch, fault):
    conn, _ = create_review_case(tmp_path / "rollback.db")
    before = snapshot(conn)
    history = rows(conn, "SELECT * FROM schema_migrations")
    if fault == "installer":
        api = schema_api()
        original = api.install_review_schema

        def fail(db, **kwargs):
            original(db, **kwargs)
            raise RuntimeError("injected after review DDL")

        monkeypatch.setattr(api, "install_review_schema", fail)
    else:
        def deny(action, arg1, arg2, *_):
            if action == sqlite3.SQLITE_PRAGMA and arg1 == "user_version" and arg2 == "14":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        conn.set_authorizer(deny)
    expected = (RuntimeError, "injected after review DDL") if fault == "installer" else (
        sqlite3.DatabaseError, "not authorized")
    with pytest.raises(expected[0], match=expected[1]):
        deploy_v14(conn)
    conn.set_authorizer(lambda *_: sqlite3.SQLITE_OK)
    assert not conn.in_transaction
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 12
    assert rows(conn, "SELECT * FROM schema_migrations") == history
    assert snapshot(conn) == before
    gates(conn)
    conn.close()


@pytest.mark.parametrize("version", [0, 12, 13, 14])
def test_unknown_or_partial_owner_schema_fails_closed(tmp_path, version):
    conn, _ = create_review_case(tmp_path / "partial.db")
    conn.execute("CREATE TABLE sa_article_review_identity(profile_id TEXT)")
    conn.execute(f"PRAGMA user_version={version}")
    conn.commit()
    before = snapshot(conn)
    with pytest.raises((ValueError, RuntimeError), match="schema|owner"):
        store.ensure_schema(conn)
    assert snapshot(conn) == before
    assert conn.execute("PRAGMA user_version").fetchone()[0] == version
    conn.close()


@pytest.mark.parametrize("damage", ["missing_index", "extra_table", "missing_table"])
def test_current_fastpath_rejects_damaged_installed_schema(tmp_path, damage):
    conn, _ = upgraded(tmp_path)
    deploy_v14(conn)
    if damage == "missing_index":
        conn.execute("DROP INDEX idx_sa_article_background_active")
    elif damage == "extra_table":
        conn.execute("CREATE TABLE sa_article_review_unknown(value)")
    else:
        conn.execute("DROP TABLE sa_article_review_receipts")
    conn.commit()
    before = snapshot(conn)
    with pytest.raises(ValueError, match="schema"):
        store.ensure_schema(conn)
    assert snapshot(conn) == before
    conn.close()


def test_direct_v11_migration_stays_exactly_v12(tmp_path):
    conn = sqlite3.connect(tmp_path / "v11.db")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(store._SCHEMA)
    conn.execute("PRAGMA user_version=11")
    store._migrate_v11_to_v12(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 12
    assert rows(conn, "SELECT version FROM schema_migrations") == [(12,)]
    assert not TABLES.intersection(r[0] for r in conn.execute("SELECT name FROM sqlite_master"))
    gates(conn)
    ddl = rows(conn, "SELECT name,sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY name")
    print("historical-v12-ddl-sha256", hashlib.sha256(json.dumps(ddl, separators=(",", ":")).encode()).hexdigest(),
          "v11-base-ddl-sha256", hashlib.sha256(store._SCHEMA.encode()).hexdigest())
    conn.close()


@pytest.mark.parametrize("version", [12, 13, 14])
@pytest.mark.parametrize("old", range(2, 12))
def test_all_historical_migration_fastpaths_preserve_installed_version(tmp_path, version, old):
    conn, _ = create_review_case(tmp_path / "historical.db")
    if version >= 13:
        deploy_v13(conn)
    if version == 14:
        deploy_v14(conn)
    before = snapshot(conn)
    getattr(store, f"_migrate_v{old}_to_v{old+1}")(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == version
    assert snapshot(conn) == before
    conn.close()


def test_concurrent_v12_write_opens_refuse_then_authorized_deployment_reopens(tmp_path):
    path = tmp_path / "concurrent.db"
    conn, _ = create_review_case(path)
    conn.close()
    def upgrade(_):
        with pytest.raises(store.SchemaDeploymentRequired):
            store.connect(str(path))
        return 12
    with ThreadPoolExecutor(max_workers=3) as pool:
        assert list(pool.map(upgrade, range(3))) == [12, 12, 12]
    conn = sqlite3.connect(path)
    deploy_v14(conn)
    conn.close()
    def reopen(_):
        with store.connect(str(path)) as db:
            gates(db)
            return db.execute("PRAGMA user_version").fetchone()[0]
    with ThreadPoolExecutor(max_workers=3) as pool:
        assert list(pool.map(reopen, range(3))) == [14, 14, 14]


@pytest.mark.parametrize("entry", ["version", "readonly"])
def test_schema_admission_forced_commit_between_version_and_ddl_reads(tmp_path, monkeypatch, entry):
    path = tmp_path / "interleaved.db"
    conn, _ = create_review_case(path)
    if entry == "readonly":
        conn.close()
        conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    api = schema_api()
    validate = api.validate_review_schema
    committed = False

    def interleave(current, *, installed):
        nonlocal committed
        if current is conn and not committed:
            # _capture_schema_version has read 12; commit 13 before its DDL query.
            assert installed is False
            committed = True
            other = connect_deployed(str(path))
            assert other.execute("PRAGMA user_version").fetchone()[0] == 13
            gates(other)
            other.close()
        return validate(current, installed=installed)

    monkeypatch.setattr(api, "validate_review_schema", interleave)
    try:
        assert store._capture_schema_version(conn) == 12
        assert committed
        assert not conn.in_transaction
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 13
        gates(conn)
    finally:
        conn.close()


@pytest.mark.parametrize("damaged", [False, True])
def test_schema_admission_never_finishes_caller_transaction(tmp_path, damaged):
    conn, _ = create_review_case(tmp_path / "transaction-owner.db")
    conn.execute("BEGIN IMMEDIATE")
    schema_api().install_review_schema(conn)
    conn.execute("PRAGMA user_version=13")
    conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    article(conn, "uncommitted", "QXAT", "2026-10-19")
    if damaged:
        conn.execute("CREATE TABLE sa_article_review_unknown(value)")
        with pytest.raises(ValueError, match="schema"):
            store._capture_schema_version(conn)
    else:
        assert store._capture_schema_version(conn) == 13
    assert conn.in_transaction
    assert rows(conn, "SELECT article_id FROM sa_articles WHERE article_id='uncommitted'") == [("uncommitted",)]
    conn.rollback()
    assert rows(conn, "SELECT article_id FROM sa_articles WHERE article_id='uncommitted'") == []
    assert store._capture_schema_version(conn) == 13
    assert not conn.in_transaction
    conn.close()


def test_schema_admission_closes_only_its_failed_snapshot(tmp_path):
    conn, _ = create_review_case(tmp_path / "partial-admission.db")
    conn.execute("CREATE TABLE sa_article_review_unknown(value)")
    conn.commit()
    before = snapshot(conn)
    with pytest.raises(ValueError, match="schema"):
        store._capture_schema_version(conn)
    assert not conn.in_transaction
    assert snapshot(conn) == before
    conn.close()


def test_stale_version_zero_creator_cannot_overwrite_new_head(tmp_path):
    path = tmp_path / "creator.db"
    class Interleaved(sqlite3.Connection):
        def executescript(self, script):
            result = super().executescript(script)
            with sqlite3.connect(path) as other:
                migrate_legacy_to_v12(other)
                deploy_v13(other)
            with connect_deployed(str(path)) as other:
                assert other.execute("PRAGMA user_version").fetchone()[0] == 13
            return result
    conn = sqlite3.connect(path, factory=Interleaved)
    conn.execute("PRAGMA foreign_keys=ON")
    store._ensure_schema_through_v10(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 13
    assert rows(conn, "SELECT version FROM schema_migrations ORDER BY version") == [(11,), (12,), (13,)]
    gates(conn)
    conn.close()


def test_copy_binding_leaves_historical_source_unmodified(tmp_path):
    source, _ = create_review_case(tmp_path / "source-v12.db")
    before = snapshot(source)
    copy = sqlite3.connect(tmp_path / "private-copy.db")
    source.backup(copy)
    copy.close()
    copy = connect_deployed(str(tmp_path / "private-copy.db"))
    with copy:
        copy.execute("BEGIN IMMEDIATE")
        schema_api().bind_review_identity(copy, profile_id=PROFILE, source_store_id=SOURCE, approval=approval())
    assert source.execute("PRAGMA user_version").fetchone()[0] == 12
    assert snapshot(source) == before
    assert rows(copy, "SELECT profile_id,source_store_id,target_instance_id FROM sa_article_review_identity") == [(PROFILE, SOURCE, INSTANCE)]
    copy.close()
    source.close()


def test_v12_foreign_key_damage_prevents_installation(tmp_path):
    from src.sa.article_link_conversion import plan_link_conversion

    conn, _ = create_review_case(tmp_path / "damaged.db")
    conn.execute("PRAGMA foreign_keys=OFF")
    conn.execute("INSERT INTO sa_article_comments(article_id,comment_id,comment_text) VALUES ('missing','x','bad')")
    conn.commit()
    before = snapshot(conn)
    violations = plan_link_conversion(conn)["blockers"]
    assert [(v["reason"], v["table"]) for v in violations] == [
        ("source_foreign_key_violation", "sa_article_comments")]
    with pytest.raises(ValueError, match="link_conversion_blocked"):
        deploy_v14(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 12
    assert snapshot(conn) == before
    conn.close()


def test_durable_schema_constraints_and_fixed_runtime_evidence(tmp_path):
    conn, _ = upgraded(tmp_path)
    assert TABLES.issubset(r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'"))
    seed_decision(conn)
    for output in ('[]', '{"x":NaN}', '{"x":Infinity}',
                   json.dumps({"x": "a" * schema_api().RESULT_RECORD_BYTES})):
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE sa_article_review_decisions SET output_json=?", (output,))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE sa_article_review_decisions SET decision_id='../bad'")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE sa_article_review_decisions SET output_sha256='invalid'")
    conn.execute("UPDATE sa_article_review_units SET dispatch_id='dispatch-1'")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO sa_article_review_units(batch_id,unit_id,input_sha256,stage,state,dispatch_id) "
                     "VALUES ('batch-1','unit-2',?,'comparison','running','dispatch-1')", (SHA,))
    schema_api().bind_review_identity(conn, profile_id=PROFILE, source_store_id=SOURCE, approval=approval())
    receipt = ("INSERT INTO sa_article_review_receipts(receipt_id,profile_id,source_store_id,manifest_sha256,"
               "batch_id,unit_id,stock_link_ids_json,background_relation_ids_json,before_json,after_json,focus_json,approval_json,created_at) "
               "VALUES (?,?,?,?,'batch-1','unit-1',?,?,?,?,?,?,?)")
    args = (PROFILE, SOURCE, SHA, '{"stock-1":117}', '{"context-1":"relation-1"}', '{}', '{}', '{}', json.dumps(approval()), AT)
    conn.execute(receipt, ("receipt-1", *args))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(receipt, ("receipt-2", *args))
    conn.execute("INSERT INTO sa_article_review_objects VALUES (?,?,'body',10,'retained',NULL)", (SHA, "blobs/sha256/" + SHA))
    conn.execute("INSERT INTO sa_article_review_refs VALUES ('decision','model-1',?)", (SHA,))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM sa_article_review_objects")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE sa_article_review_objects SET relative_path='../outside'")
    conn.commit()
    gates(conn)
    ddl = rows(conn, "SELECT name,sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY name")
    print("runtime", sys.version.split()[0], "sqlite", sqlite3.sqlite_version,
          "v13-ddl-sha256", hashlib.sha256(json.dumps(ddl, separators=(",", ":")).encode()).hexdigest())
    conn.close()


@pytest.mark.parametrize("scope,kind", [("article", "primary_thesis"), ("relationship", "stock")])
def test_real_schema_retains_frozen_reader_suppression_contract(tmp_path, scope, kind):
    from src.sa.article_review_evidence import ReviewScope, _owner_rows
    conn, projection = upgraded(tmp_path)
    seed_decision(conn)
    seed_decision(conn, "human-1", "human")
    schema_api().bind_review_identity(conn, profile_id=PROFILE, source_store_id=SOURCE, approval=approval())
    pid = next(iter(projection.periods))
    conn.execute("INSERT INTO sa_article_review_suppressions "
                 "(suppression_id,scope,article_id,level,target_key,identity_id,period_id,kind,role,"
                 "source_version_sha256,blocks_stock_promotion,actor,decision_id) "
                 "VALUES ('sup-1',?,'a000','stock','QXAT','QXAT',?,?,'entry',?,1,'human','human-1')",
                 (scope, pid, kind, SHA))
    conn.execute("INSERT INTO sa_article_focus_overrides VALUES (?,NULL,1,'human',3,NULL)", (pid,))
    background(conn, period_id=pid)
    lid = link(conn, 70, "a000", "update", None)
    conn.execute("INSERT INTO sa_article_link_provenance VALUES (?,'model-1','human-1')", (lid,))
    conn.commit()
    read_scope = ReviewScope(mode="articles", article_ids=("a000",))
    _, status, owner = _owner_rows(conn, read_scope, PROFILE, SOURCE)
    assert status == "installed"
    assert all(owner[table] for table in owner)
    suppression = owner["sa_article_review_suppressions"][0]
    assert (suppression["scope"], suppression["kind"]) == (scope, kind)
    assert owner["sa_article_focus_overrides"][0]["revision"] == 3
    assert owner["sa_article_link_provenance"][0]["human_decision_id"] == "human-1"
    gates(conn)
    conn.close()
