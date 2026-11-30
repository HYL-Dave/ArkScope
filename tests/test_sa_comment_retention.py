"""Explicit maintenance on synthetic SQLite only; no production-copy proof."""
from contextlib import closing
from copy import deepcopy
import hashlib
import importlib
import importlib.util
import json
import sqlite3

import pytest

from src import sa_capture_store as store
from src.sa.comment_time import EVENT_FIELDS, SOURCES, UNKNOWN_REASONS
from tests.sa_schema_fixtures import migrate_legacy_to_v12
from tests.sa_article_review_fixtures import deploy_v13


TABLES = (
    "sa_articles", "sa_article_comments", "sa_comment_signals",
    "sa_signal_ticker_mentions", "sa_signal_candidate_mentions",
    "sa_pick_lineages", "sa_alpha_picks", "sa_pick_article_links",
    "sa_pick_article_decisions",
)
ARCHIVE = ["archive-a", "archive-b"]
BATCH = "synthetic-20261013"
PRIVATE = "synthetic-private-prose-not-for-the-manifest"


def maintenance():
    assert importlib.util.find_spec("src.sa.comment_retention") is not None, "maintenance module missing"
    return importlib.import_module("src.sa.comment_retention")


def snapshot(conn):
    return {table: [dict(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY 1, 2")]
            for table in TABLES}


def event(conn, row_id):
    row = conn.execute("SELECT * FROM sa_article_comments WHERE id=?", (row_id,)).fetchone()
    return {field: row[field] for field in EVENT_FIELDS}


def plan_for(conn, **kwargs):
    return maintenance().build_plan(conn, archive_article_ids=kwargs.pop("archive_article_ids", ARCHIVE),
                                    archive_id=kwargs.pop("archive_id", BATCH), **kwargs)


def backup(conn, path):
    with closing(sqlite3.connect(path)) as target:
        conn.backup(target)
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


def apply(conn, plan, cold, **kwargs):
    options = dict(approved_manifest_sha256=maintenance().digest(plan),
                   cold_backup=cold[0], cold_backup_sha256=cold[1])
    options.update(kwargs)
    return store.apply_comment_time_retention(conn, plan, **options)


@pytest.fixture
def db(tmp_path):
    # This one-time maintenance is authorized for v11, not the latest schema.
    with closing(sqlite3.connect(tmp_path / "synthetic.db")) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(store._SCHEMA)
        conn.execute("PRAGMA user_version=11")
        conn.execute("INSERT INTO schema_migrations VALUES (11,'2026-10-13T20:00:00Z')")
        for article_id in (*ARCHIVE, "keep", "empty"):
            conn.execute(
                "INSERT INTO sa_articles(article_id,url,title,author,body_markdown,raw_data,"
                "comments_count,comment_backfill_pending,comment_recovery_state,"
                "structure_scan_id,structure_rebuilt_at,structure_version) "
                "VALUES (?,?,?,?,?,?,99,1,'pending','old-scan','2026-01-01T00:00:00Z',1)",
                (article_id, "https://synthetic.invalid/" + article_id, PRIVATE,
                 PRIVATE, PRIVATE, json.dumps({"private": PRIVATE})),
            )
        rows = [
            (11, "archive-a", "archive-root", None, "2026-01-01T09:30:00Z"),
            (12, "archive-a", "archive-reply", "archive-root", "2026-01-02T09:30:00Z"),
            (21, "archive-b", "imported-archive", None, "2026-01-01T09:30:00Z"),
            (31, "keep", "imported-root", None, "2026-08-25T09:38:04Z"),
            (32, "keep", "imported-fold", "imported-root", "2025-11-02T01:30:00Z"),
            (33, "keep", "imported-gap", "imported-root", "2026-03-08T02:30:00Z"),
            (34, "keep", "imported-future", None, "2026-10-14T09:00:00Z"),
            (35, "keep", "native", None, "2026-08-25T09:38:04Z"),
            (36, "keep", "explicit-unknown", None, "2026-08-25T09:38:04Z"),
            (37, "keep", "missing-winter", None, "2026-01-01T09:30:00+00:00"),
        ]
        for row_id, article_id, comment_id, parent, date in rows:
            conn.execute(
                "INSERT INTO sa_article_comments(id,article_id,comment_id,parent_comment_id,"
                "root_comment_id,addressed_comment_id,commenter,comment_text,comment_date,fetched_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (row_id, article_id, comment_id, parent, parent or comment_id, parent,
                 PRIVATE, PRIVATE, date, "2026-10-13T20:00:00+00:00"),
            )
            conn.execute(
                "INSERT INTO sa_comment_signals(comment_row_id,article_id,comment_id,"
                "keyword_buckets,rule_set_version,extracted_at) VALUES (?,?,?,?,?,?)",
                (row_id, article_id, comment_id, json.dumps({"private": PRIVATE}),
                 "synthetic-v1", "2026-10-13T20:00:00Z"),
            )
            conn.executemany("INSERT INTO sa_signal_ticker_mentions VALUES (?,?)",
                             [(row_id, "AAA"), (row_id, "BBB")])
            conn.execute("INSERT INTO sa_signal_candidate_mentions VALUES (?,'CCC')", (row_id,))
        conn.execute(
            "UPDATE sa_article_comments SET comment_event_at='2026-08-25T13:38:04.123456+00:00',"
            "comment_event_source='native_created_on_v1',comment_event_raw='2026-08-25T13:38:04.123456Z',"
            "comment_event_observed_at='2026-10-13T20:00:00.000000+00:00' WHERE id=35"
        )
        conn.execute("UPDATE sa_article_comments SET comment_event_source='unknown_conflict',"
                     "comment_event_raw=? WHERE id=36", (PRIVATE,))
        conn.execute("UPDATE sa_article_comments SET comment_event_source='unknown_missing' WHERE id=37")
        conn.execute("INSERT INTO sa_pick_lineages VALUES (1,'AAA','2026-01-01','2026-01-01T00:00:00Z')")
        conn.execute("INSERT INTO sa_alpha_picks(id,lineage_id,symbol,company,picked_date) "
                     "VALUES (1,1,'AAA',?,'2026-01-01')", (PRIVATE,))
        for article_id in ("archive-a", "keep"):
            conn.execute("INSERT INTO sa_pick_article_links(lineage_id,article_id,role,link_source,linked_at) "
                         "VALUES (1,?,'update','user','2026-01-01T00:00:00Z')", (article_id,))
        conn.commit()
        yield conn


@pytest.fixture
def cold(db, tmp_path):
    return backup(db, tmp_path / "cold ?# backup.db")


def test_plan_is_deterministic_content_free_and_read_only(db):
    before, changes = snapshot(db), db.total_changes
    db.execute("PRAGMA query_only=ON")
    plan = plan_for(db)
    assert plan == plan_for(db, archive_article_ids=list(reversed(ARCHIVE)))
    assert not db.in_transaction
    assert db.total_changes == changes and snapshot(db) == before
    assert plan["archive_article_ids"] == ARCHIVE
    assert [(row["article_id"], row["counts"]["comments"]) for row in plan["articles"]] == [
        ("archive-a", 2), ("archive-b", 1)]
    assert plan["removed"] == dict(comments=3, signals=3, ticker_mentions=6, candidate_mentions=3)
    assert PRIVATE not in json.dumps(plan)
    assert "https://synthetic.invalid" not in json.dumps(plan)
    assert plan["before"]["managed_sha256"] != plan["expected_after"]["managed_sha256"]
    for field in ("retained_identity_sha256", "retained_reference_sha256", "article_preservation_sha256"):
        assert plan["before"][field] == plan["expected_after"][field]
    canonical = json.dumps(plan, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    assert maintenance().digest(plan) == hashlib.sha256(canonical.encode("ascii")).hexdigest()


def test_plan_uses_existing_read_transaction_without_closing_it(db):
    db.execute("BEGIN")
    assert plan_for(db)["removed"]["comments"] == 3
    assert db.in_transaction
    db.rollback()


def test_conversion_proposals_preserve_identity_and_do_not_invent_evidence(db):
    rows = {row["id"]: row for row in plan_for(db)["conversions"]}
    assert set(rows) == {31, 32, 33, 34, 37}
    expected = {31: ("2026-08-25T13:38:04.000000+00:00", "legacy_et_v1"),
                32: (None, "unknown_dst_fold"), 33: (None, "unknown_dst_gap"),
                34: (None, "unknown_future"), 37: ("2026-01-01T14:30:00.000000+00:00", "legacy_et_v1")}
    for row_id, (instant, source) in expected.items():
        proposal = rows[row_id]["proposed"]
        assert proposal == dict(zip(EVENT_FIELDS, (instant, source, None, None, None)))
        assert len(rows[row_id]["before_sha256"]) == 64
    assert rows[31]["comment_id"] == "imported-root"


@pytest.mark.parametrize("batch", ["", "a" * 129, "has space", "../path", "\u00e9", None, 1])
def test_invalid_batch_ids_are_rejected(db, batch):
    with pytest.raises(ValueError, match="archive_id"):
        plan_for(db, archive_id=batch)
    assert not db.in_transaction


@pytest.mark.parametrize("ids", [["missing"], ["archive-a", "archive-a"], "archive-a", [None]])
def test_missing_or_invalid_target_ids_are_rejected_without_expanding_scope(db, ids):
    with pytest.raises(ValueError, match="article"):
        plan_for(db, archive_article_ids=ids)


def test_already_archived_target_and_reused_batch_are_rejected(db):
    db.execute("UPDATE sa_articles SET comment_archive_id=? WHERE article_id='empty'", (BATCH,))
    db.commit()
    with pytest.raises(ValueError, match="archive_id"):
        plan_for(db)
    with pytest.raises(ValueError, match="archived"):
        plan_for(db, archive_id="different", archive_article_ids=["empty"])


@pytest.mark.parametrize("field,value", [("approved_manifest_sha256", None),
                                       ("approved_manifest_sha256", "0" * 64),
                                       ("cold_backup_sha256", None),
                                       ("cold_backup_sha256", "0" * 64),
                                       ("cold_backup", None)])
def test_missing_approval_or_invalid_backup_digest_never_writes(db, cold, field, value):
    plan, before, changes = plan_for(db), snapshot(db), db.total_changes
    with pytest.raises(ValueError):
        apply(db, plan, cold, **{field: value})
    assert snapshot(db) == before and db.total_changes == changes
    assert not db.in_transaction


def test_omitted_approval_is_not_an_implicit_yes(db, cold):
    plan, before = plan_for(db), snapshot(db)
    with pytest.raises(TypeError):
        store.apply_comment_time_retention(db, plan, cold_backup=cold[0], cold_backup_sha256=cold[1])
    assert snapshot(db) == before


MUTATIONS = [
    "UPDATE sa_article_comments SET comment_text='changed' WHERE id=31",
    "UPDATE sa_article_comments SET comment_text='changed' WHERE id=11",
    "INSERT INTO sa_article_comments(article_id,comment_id,comment_text) VALUES ('keep','new','new')",
    "INSERT INTO sa_article_comments(article_id,comment_id,comment_text) VALUES ('archive-a','new','new')",
    "INSERT INTO sa_articles(article_id,url,title) VALUES ('new','url','new')",
    "UPDATE sa_articles SET body_markdown='changed' WHERE article_id='keep'",
    "UPDATE sa_articles SET body_markdown='changed' WHERE article_id='archive-a'",
    "UPDATE sa_articles SET structure_scan_id='changed' WHERE article_id='archive-a'",
    "UPDATE sa_article_comments SET parent_comment_id='changed' WHERE id=32",
    "UPDATE sa_article_comments SET root_comment_id='changed' WHERE id=32",
    "UPDATE sa_article_comments SET addressed_comment_id='changed' WHERE id=32",
    "UPDATE sa_comment_signals SET high_value_score=9 WHERE comment_row_id=31",
    "UPDATE sa_comment_signals SET high_value_score=9 WHERE comment_row_id=11",
    "INSERT INTO sa_signal_ticker_mentions VALUES (31,'NEW')",
    "DELETE FROM sa_signal_candidate_mentions WHERE comment_row_id=11",
    "UPDATE sa_pick_article_links SET linked_at='changed' WHERE article_id='keep'",
]


@pytest.mark.parametrize("sql", MUTATIONS)
def test_stale_comments_articles_relations_and_dependencies_abort_before_writes(db, cold, sql):
    plan = plan_for(db)
    db.execute(sql)
    db.commit()
    before, changes = snapshot(db), db.total_changes
    with pytest.raises(ValueError, match="stale"):
        apply(db, plan, cold)
    assert snapshot(db) == before and db.total_changes == changes
    assert not db.in_transaction


@pytest.mark.parametrize("mutation", ["proposal", "identity", "after_hash", "counts", "cohort"])
def test_rehashed_tampered_manifest_is_not_trusted(db, cold, mutation):
    plan = deepcopy(plan_for(db))
    if mutation == "proposal":
        plan["conversions"][0]["proposed"]["comment_event_at"] = "2000-01-01T00:00:00.000000+00:00"
    elif mutation == "identity":
        plan["conversions"][0]["id"] = 35
    elif mutation == "after_hash":
        plan["expected_after"]["managed_sha256"] = "0" * 64
    elif mutation == "counts":
        plan["removed"]["comments"] = 0
    else:
        plan["archive_article_ids"].append("keep")
    before, changes = snapshot(db), db.total_changes
    with pytest.raises(ValueError):
        apply(db, plan, cold)
    assert snapshot(db) == before and db.total_changes == changes


def test_apply_exact_cascades_preserves_articles_identities_references_and_strong_evidence(db, cold):
    plan, before = plan_for(db), snapshot(db)
    result = apply(db, plan, cold)
    after = snapshot(db)
    assert result["applied"] is True
    assert {key: result[key] for key in ("removed_comments", "removed_signals", "removed_ticker_mentions",
                                        "removed_candidate_mentions", "converted_comments")} == dict(
        removed_comments=3, removed_signals=3, removed_ticker_mentions=6,
        removed_candidate_mentions=3, converted_comments=5)
    assert [row["id"] for row in after["sa_article_comments"]] == list(range(31, 38))
    assert [row["comment_row_id"] for row in after["sa_comment_signals"]] == list(range(31, 38))
    assert len(after["sa_signal_ticker_mentions"]) == 14
    assert len(after["sa_signal_candidate_mentions"]) == 7
    for old, new in zip(before["sa_articles"], after["sa_articles"]):
        assert new == old | {"comment_archive_id": BATCH if old["article_id"] in ARCHIVE else None}
    for old, new in zip(before["sa_article_comments"][3:], after["sa_article_comments"]):
        assert {k: v for k, v in old.items() if k not in EVENT_FIELDS} == {
            k: v for k, v in new.items() if k not in EVENT_FIELDS}
    for table in TABLES[5:]:
        assert before[table] == after[table]
    for row_id in (35, 36):
        old = next(row for row in before["sa_article_comments"] if row["id"] == row_id)
        assert event(db, row_id) == {field: old[field] for field in EVENT_FIELDS}
    assert event(db, 31)["comment_event_at"] == "2026-08-25T13:38:04.000000+00:00"
    assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert not db.execute("PRAGMA foreign_key_check").fetchall()
    assert not db.in_transaction
    maintenance().assert_event_cutover_ready(db)


def test_identical_repeat_is_noop_but_postapply_change_is_rejected(db, cold):
    plan = plan_for(db)
    apply(db, plan, cold)
    before, changes = snapshot(db), db.total_changes
    repeated = apply(db, plan, cold)
    assert repeated["applied"] is False and repeated["removed_comments"] == repeated["converted_comments"] == 0
    assert snapshot(db) == before and db.total_changes == changes
    db.execute("UPDATE sa_article_comments SET upvotes=100 WHERE id=31")
    db.commit()
    with pytest.raises(ValueError, match="stale"):
        apply(db, plan, cold)


def test_apply_validates_generated_event_shapes_before_commit(db, cold, monkeypatch):
    from dataclasses import replace
    owner = maintenance()
    original = owner.legacy_comment_time
    def malformed_conversion(*args):
        result = original(*args)
        return replace(result, comment_event_at="not-an-instant") if result.comment_event_at else result
    # A converter regression can reproduce the approved hashes but still be invalid.
    monkeypatch.setattr(owner, "legacy_comment_time", malformed_conversion)
    plan, before = plan_for(db), snapshot(db)
    with pytest.raises(ValueError, match="^sa_comment_time_conversion_required$"):
        apply(db, plan, cold)
    assert snapshot(db) == before and not db.in_transaction


def test_conversion_only_does_not_choose_an_archive_cohort(db, cold):
    plan = plan_for(db, archive_article_ids=[])
    result = apply(db, plan, cold)
    assert result["removed_comments"] == 0 and result["converted_comments"] == 8
    assert db.execute("SELECT count(*) FROM sa_article_comments").fetchone()[0] == 10
    assert db.execute("SELECT count(*) FROM sa_articles WHERE comment_archive_id IS NOT NULL").fetchone()[0] == 0


def test_backup_verification_is_readonly_content_free_and_retains_deleted_dependencies(db, cold):
    plan = plan_for(db)
    original = cold[0].read_bytes()
    verified = maintenance().verify_cold_backup(cold[0], plan)
    assert verified["sha256"] == cold[1] and verified["removed_comments"] == 3
    assert verified["removed_signals"] == 3 and verified["removed_ticker_mentions"] == 6
    assert PRIVATE not in json.dumps(verified)
    apply(db, plan, cold)
    assert cold[0].read_bytes() == original
    with closing(sqlite3.connect(cold[0].as_uri() + "?mode=ro", uri=True)) as conn:
        assert conn.execute("SELECT count(*) FROM sa_article_comments WHERE id IN (11,12,21)").fetchone()[0] == 3
        assert conn.execute("SELECT count(*) FROM sa_signal_candidate_mentions WHERE comment_row_id IN (11,12,21)").fetchone()[0] == 3
    assert maintenance().verify_cold_backup(cold[0], plan) == verified


def test_backup_verification_does_not_create_sqlite_sidecars(db, cold):
    sidecars = [cold[0].with_name(cold[0].name + suffix) for suffix in ("-wal", "-shm", "-journal")]
    assert not any(path.exists() for path in sidecars)
    maintenance().verify_cold_backup(cold[0], plan_for(db))
    assert not any(path.exists() for path in sidecars)


def test_backup_with_uncheckpointed_wal_is_not_a_cold_file(db, cold):
    plan = plan_for(db)
    with closing(sqlite3.connect(cold[0])) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("UPDATE sa_articles SET title='pending WAL' WHERE article_id='keep'")
        writer.commit()
        with pytest.raises(ValueError, match="backup_not_cold"):
            maintenance().verify_cold_backup(cold[0], plan)


@pytest.mark.parametrize("sql", MUTATIONS)
def test_backup_content_must_match_even_when_its_new_file_hash_is_approved(db, cold, sql):
    plan = plan_for(db)
    with closing(sqlite3.connect(cold[0])) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(sql)
        conn.commit()
    altered = (cold[0], hashlib.sha256(cold[0].read_bytes()).hexdigest())
    before, changes = snapshot(db), db.total_changes
    with pytest.raises(ValueError):
        apply(db, plan, altered)
    assert snapshot(db) == before and db.total_changes == changes


def test_backup_rejects_missing_corrupt_fk_invalid_or_live_target(db, cold, tmp_path):
    plan = plan_for(db)
    missing = tmp_path / "missing.db"
    with pytest.raises(ValueError):
        maintenance().verify_cold_backup(missing, plan)
    assert not missing.exists()
    corrupt = tmp_path / "corrupt.db"
    corrupt.write_bytes(b"not a SQLite database")
    with pytest.raises(ValueError):
        maintenance().verify_cold_backup(corrupt, plan)
    with closing(sqlite3.connect(cold[0])) as conn:
        conn.execute("INSERT INTO sa_signal_ticker_mentions VALUES (999,'BAD')")
        conn.commit()
    with pytest.raises(ValueError):
        maintenance().verify_cold_backup(cold[0], plan)
    db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    live = tmp_path / "synthetic.db"
    with pytest.raises(ValueError):
        apply(db, plan, (live, hashlib.sha256(live.read_bytes()).hexdigest()))


def downgrade(conn):
    conn.execute("DROP INDEX idx_sa_comments_event")
    for field in EVENT_FIELDS:
        conn.execute("ALTER TABLE sa_article_comments DROP COLUMN " + field)
    conn.execute("ALTER TABLE sa_articles DROP COLUMN comment_archive_id")
    conn.execute("DELETE FROM schema_migrations WHERE version=11")
    conn.execute("PRAGMA user_version=10")
    conn.commit()


def test_pre_migration_v10_cold_backup_matches_additive_v11(db, tmp_path):
    downgrade(db)
    cold = backup(db, tmp_path / "v10.db")
    old_plan = plan_for(db)
    store._migrate_v10_to_v11(db)
    plan = plan_for(db)
    assert plan == old_plan
    assert maintenance().verify_cold_backup(cold[0], plan)["sha256"] == cold[1]
    assert apply(db, plan, cold)["applied"] is True
    with closing(sqlite3.connect(cold[0])) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 10


def test_apply_requires_v11_and_owns_transaction_and_fk_discipline(db, cold):
    plan = plan_for(db)
    db.execute("BEGIN")
    with pytest.raises(ValueError, match="transaction"):
        apply(db, plan, cold)
    assert db.in_transaction
    db.rollback()
    db.execute("PRAGMA foreign_keys=OFF")
    with pytest.raises(ValueError, match="foreign_keys"):
        apply(db, plan, cold)
    db.execute("PRAGMA foreign_keys=ON")
    downgrade(db)
    with pytest.raises(ValueError, match="v11"):
        apply(db, plan, cold)
    assert db.execute("PRAGMA user_version").fetchone()[0] == 10


def test_latest_schema_does_not_expand_one_time_maintenance_authority(db, cold):
    plan = plan_for(db)
    migrate_legacy_to_v12(db)
    deploy_v13(db)
    before, changes = snapshot(db), db.total_changes
    with pytest.raises(ValueError, match="schema_unsupported"):
        plan_for(db)
    with pytest.raises(ValueError, match="v11_required"):
        apply(db, plan, cold)
    assert db.total_changes == changes and snapshot(db) == before


def test_recheck_happens_after_begin_immediate(db, cold, tmp_path):
    plan = plan_for(db)
    changed = []
    def race(statement):
        if statement.upper() == "BEGIN IMMEDIATE":
            with closing(sqlite3.connect(tmp_path / "synthetic.db")) as writer:
                writer.execute("UPDATE sa_articles SET body_markdown='raced' WHERE article_id='keep'")
                writer.commit()
            changed.append(True)
    db.set_trace_callback(race)
    with pytest.raises(ValueError, match="stale"):
        apply(db, plan, cold)
    db.set_trace_callback(None)
    assert changed == [True]
    assert db.execute("SELECT count(*) FROM sa_article_comments").fetchone()[0] == 10
    assert event(db, 31)["comment_event_source"] is None


@pytest.mark.parametrize("at", ["BEGIN IMMEDIATE", "UPDATE sa_article_comments SET"])
def test_cold_backup_changed_while_acquiring_lock_or_writing_aborts(db, cold, at):
    plan, before = plan_for(db), snapshot(db)
    changed = []
    def race(statement):
        if statement.startswith(at) and not changed:
            with closing(sqlite3.connect(cold[0])) as writer:
                writer.execute("UPDATE sa_articles SET body_markdown='backup raced' WHERE article_id='keep'")
                writer.commit()
            changed.append(True)
    db.set_trace_callback(race)
    with pytest.raises(ValueError, match="backup"):
        apply(db, plan, cold)
    db.set_trace_callback(None)
    assert changed == [True] and snapshot(db) == before and not db.in_transaction


def test_v11_backup_with_missing_event_columns_is_not_treated_as_v10(db, cold):
    plan = plan_for(db)
    with closing(sqlite3.connect(cold[0])) as conn:
        conn.execute("ALTER TABLE sa_article_comments DROP COLUMN comment_event_browser_timezone")
        conn.commit()
    with pytest.raises(ValueError):
        maintenance().verify_cold_backup(cold[0], plan)


@pytest.mark.parametrize("trigger", [
    "CREATE TRIGGER fail_delete AFTER DELETE ON sa_article_comments BEGIN SELECT RAISE(ABORT,'synthetic abort'); END",
    "CREATE TRIGGER change_identity AFTER UPDATE OF comment_event_at ON sa_article_comments "
    "BEGIN UPDATE sa_article_comments SET comment_id='changed-' || id WHERE id=new.id; END",
    "CREATE TRIGGER change_body AFTER DELETE ON sa_article_comments "
    "BEGIN UPDATE sa_articles SET body_markdown='trigger changed' WHERE article_id='keep'; END",
    "CREATE TRIGGER change_link AFTER DELETE ON sa_article_comments "
    "BEGIN UPDATE sa_pick_article_links SET linked_at='trigger changed'; END",
])
def test_errors_or_postcheck_failures_roll_back_all_mutations(db, cold, trigger):
    plan, before = plan_for(db), snapshot(db)
    db.execute(trigger)
    with pytest.raises((ValueError, sqlite3.DatabaseError)):
        apply(db, plan, cold)
    assert snapshot(db) == before and not db.in_transaction


@pytest.mark.parametrize("version", [10, 11])
@pytest.mark.parametrize("state", ["legacy", "empty", "converted"])
def test_cutover_barrier_never_reads_legacy_dates(db, version, state):
    if state == "empty":
        db.execute("DELETE FROM sa_article_comments")
    elif state == "converted":
        db.execute("UPDATE sa_article_comments SET comment_event_source='unknown_invalid',comment_event_at=NULL")
    db.commit()
    if version == 10:
        downgrade(db)
    def authorizer(action, table, column, *args):
        if action == sqlite3.SQLITE_READ and table == "sa_article_comments" and column == "comment_date":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK
    db.set_authorizer(authorizer)
    if state == "empty" or (version == 11 and state == "converted"):
        maintenance().assert_event_cutover_ready(db)
    else:
        with pytest.raises(ValueError, match="^sa_comment_time_conversion_required$"):
            maintenance().assert_event_cutover_ready(db)
    db.set_authorizer(None)
    assert not db.in_transaction


@pytest.mark.parametrize("source,instant", [("nonsense", None),
    ("legacy_et_v1", None), ("legacy_et_v1", "bad"), ("legacy_et_v1", "2026-01-01T00:00:00"),
    ("legacy_et_v1", "2026-01-01T00:00:00Z"), ("legacy_et_v1", "2026-01-01T00:00:00+00:00"),
    ("legacy_et_v1", "2026-01-01T00:00:00.000+00:00"), ("legacy_et_v1", "2026-01-01T00:00:00.000000-04:00"),
    ("unknown_missing", "2026-01-01T00:00:00.000000+00:00"), (None, "2026-01-01T00:00:00Z")])
def test_maintenance_rejects_invalid_source_event_shape(db, source, instant):
    db.execute("UPDATE sa_article_comments SET comment_event_source='unknown_missing',comment_event_at=NULL")
    db.execute("UPDATE sa_article_comments SET comment_event_source=?,comment_event_at=? WHERE id=31", (source, instant))
    db.commit()
    with pytest.raises(ValueError, match="^sa_comment_time_conversion_required$"):
        plan_for(db)


@pytest.mark.parametrize("source", sorted(set(SOURCES) | UNKNOWN_REASONS))
def test_cutover_barrier_allows_recognized_sources_and_explicit_null_reasons(db, source):
    instant = "2026-01-01T00:00:00.000000+00:00" if source in SOURCES else None
    db.execute("UPDATE sa_article_comments SET comment_event_source=?,comment_event_at=?", (source, instant))
    db.commit()
    before, changes = snapshot(db), db.total_changes
    maintenance().assert_event_cutover_ready(db)
    assert snapshot(db) == before and db.total_changes == changes and not db.in_transaction


def test_old_schema_cutover_barrier_is_readable_only_when_empty(db):
    downgrade(db)
    with pytest.raises(ValueError, match="^sa_comment_time_conversion_required$"):
        maintenance().assert_event_cutover_ready(db)
    db.execute("DELETE FROM sa_article_comments")
    db.commit()
    maintenance().assert_event_cutover_ready(db)
    assert db.execute("PRAGMA user_version").fetchone()[0] == 10


def test_connect_and_ensure_schema_do_not_apply_maintenance(db, tmp_path):
    migrate_legacy_to_v12(db)
    deploy_v13(db)
    before = snapshot(db)
    with pytest.raises(store.SchemaDeploymentRequired):
        store.ensure_schema(db)
    with closing(store.connect(str(tmp_path / "synthetic.db"), read_only=True)) as reopened:
        assert snapshot(reopened) == before
    assert snapshot(db) == before
