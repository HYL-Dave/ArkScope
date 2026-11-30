"""Task 23 uses only disposable databases, synthetic secrets and frozen evidence."""

import asyncio
from contextlib import closing, contextmanager
import hashlib
import importlib
import json
import os
from pathlib import Path
import sqlite3
import stat

import pytest

from src.sa.article_review_assets import ReviewAssets
from src.sa.article_review_reader import read_review, read_review_evidence
from src.sa.article_review_store import ReviewStore, _bytes, _identity
from tests.test_sa_article_review_batches import batch_case, policy, private_config
from tests.test_sa_article_review_executor import setup
from tests.test_sa_article_review_store import AT, PROFILE, SOURCE, INSTANCE


def api():
    assert importlib.util.find_spec("src.sa.article_review_backup"), "missing asset-aware checkpoint owner"
    return importlib.import_module("src.sa.article_review_backup")


@pytest.fixture
def synthetic_profile(tmp_path):
    path = tmp_path / "synthetic-profile.db"
    profile = sqlite3.connect(path, isolation_level=None)
    profile.execute("PRAGMA journal_mode=WAL")
    profile.execute("PRAGMA wal_autocheckpoint=0")
    profile.execute("CREATE TABLE credentials(alias TEXT PRIMARY KEY, secret TEXT)")
    profile.execute("INSERT INTO credentials VALUES ('fixture','SYNTHETIC-NOT-A-CREDENTIAL')")
    profile.execute("PRAGMA user_version=7")
    try:
        yield profile, path
    finally:
        profile.close()


@pytest.fixture
def checkpoint_case(batch_case, tmp_path, synthetic_profile):
    executor, fake, bid = setup(batch_case, selected_policy=policy(mode="suggest_only"))
    final = asyncio.run(executor.run(bid))
    assert final["state"] == "completed"
    profile, path = synthetic_profile
    return dict(case=batch_case, store=batch_case[1], executor=executor, fake=fake,
                bid=bid, profile=profile, profile_path=path, tmp=tmp_path)


def backup(case, **changes):
    module = api()
    destination = changes.pop("destination", case["tmp"] / "checkpoint")
    values = dict(operation="create_review_checkpoint", approved=True, actor="fixture-operator",
        **case["store"].identity.model_dump(), capture_db_path=str(case["store"].db_path),
        profile_db_path=str(case["profile_path"]), destination=str(destination))
    values.update(changes)
    return module.create_review_checkpoint(store=case["store"], profile_db_path=case["profile_path"],
        destination=destination, now=AT, authorization=module.BackupAuthorization(**values))


def restore(case, checkpoint, **changes):
    module = api()
    authorization_changes = changes.pop("authorization_changes", {})
    destinations = dict(destination_db=case["tmp"] / "restored" / "capture.db",
        destination_profile_db=case["tmp"] / "restored" / "profile.db",
        destination_asset_base=case["tmp"] / "restored" / "assets")
    destinations.update(changes)
    values = dict(operation="restore_review_checkpoint", approved=True,
        actor="fixture-restorer", **case["store"].identity.model_dump(),
        manifest_path=str(checkpoint.manifest_path), expected_manifest_sha256=checkpoint.manifest_sha256,
        **{key: str(value) for key, value in destinations.items()})
    values.update(authorization_changes)
    authorization = module.RestoreAuthorization(**values)
    return module.restore_review_checkpoint(manifest_path=checkpoint.manifest_path,
        expected_profile_id=PROFILE, authorization=authorization, **destinations)


def test_wal_safe_checkpoint_restores_review_evidence_and_receipts(checkpoint_case):
    case = checkpoint_case
    source = read_review(case["store"].db_path, batch_id=case["bid"], assets=case["store"].assets)
    assert source["status"] == "ok"
    checkpoint = backup(case)
    assert checkpoint.status == "sealed"
    raw = checkpoint.manifest_path.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == checkpoint.manifest_sha256
    assert b"SYNTHETIC-NOT-A-CREDENTIAL" not in raw
    manifest = json.loads(raw)
    assert set(manifest["databases"]) == {"capture", "profile"}
    for db in manifest["databases"].values():
        path = checkpoint.manifest_path.parent / db["relative_path"]
        assert hashlib.sha256(path.read_bytes()).hexdigest() == db["sha256"]
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    copied = restore(case, checkpoint)
    assert copied["identity"]["target_instance_id"] != INSTANCE
    assert copied["identity"]["profile_id"] == PROFILE
    with closing(sqlite3.connect(copied["profile_db_path"])) as conn:
        assert conn.execute("SELECT secret FROM credentials").fetchone()[0] == "SYNTHETIC-NOT-A-CREDENTIAL"
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 7
    assets = ReviewAssets(Path(copied["asset_root"]), PROFILE)
    target = read_review(Path(copied["db_path"]), batch_id=case["bid"], assets=assets)
    assert target["status"] == "ok", target
    assert target["rows"] == source["rows"] and target["usage"] == source["usage"]
    decision = source["rows"][0]["evidence_ref"]["decision_id"]
    before = read_review_evidence(case["store"].db_path, decision_id=decision, assets=case["store"].assets)
    after = read_review_evidence(Path(copied["db_path"]), decision_id=decision, assets=assets)
    assert after == before
    assert len(case["fake"].calls) == 4
    for root in (checkpoint.manifest_path.parent, case["tmp"] / "restored"):
        for path in (root, *root.rglob("*")):
            assert not path.is_symlink()
            assert stat.S_IMODE(path.stat().st_mode) == (0o700 if path.is_dir() else 0o600)


def test_checkpoint_retains_crashed_raw_prefix_without_claiming_completion(checkpoint_case):
    from src.sa.article_review_executor import _change, execution_state
    from src.sa.article_review_transport_journal import AttemptJournal, read_private_attempts
    case = checkpoint_case
    executor, store, bid = case['executor'], case['store'], case['bid']
    state = execution_state(store, bid)
    key, step = next((k, s) for k, s in state['steps'].items() if k.startswith('dossier:'))
    identity = {field: step[field] for field in ('batch_id', 'unit_id', 'request_sha256')}
    journal = AttemptJournal(store.assets, {**identity, 'round': 0}, step['transport_archive'])
    journal.append({'kind': 'attempt_start'}, None, 'synthetic')
    start = store.assets.put_blob(_bytes(journal.descriptor()))
    store.prepare_objects((dict(digest=start, kind='output'),))
    def interrupted(value, conn):
        from src.sa.article_review_execution_state import queue_cleanup
        value.update(state='interrupted', running=False)
        value['steps'][key].update(state='interrupted', transport_archive=start)
        store.pin(conn, owner_type='batch', owner_id=step['batch_id'], digests=(start,))
        queue_cleanup(conn, batch_id=bid, stage_key=key, descriptor=journal.descriptor(), head=start, now=AT.isoformat())
    _change(store, bid, executor.clock(), interrupted)
    journal.append({'kind': 'raw_chunk'}, b'bytes preceding synthetic crash', 'synthetic')
    journal.close()
    checkpoint = backup(case)
    state = execution_state(store, bid)
    head = state['steps'][key]['transport_archive']
    assert head != start and state['steps'][key]['state'] == 'interrupted'
    descriptor = json.loads(store.assets.read_blob(head))
    assert descriptor['status'] == 'sealed_unfinished'
    copied = restore(case, checkpoint)
    assets = ReviewAssets(Path(copied['asset_root']), PROFILE)
    rows = list(read_private_attempts(assets, head))
    assert rows[-2]['data'] == b'bytes preceding synthetic crash'
    assert rows[-1]['event']['kind'] == 'archive_unfinished'
    assert len(case['fake'].calls) == 4
    assert not (assets.root / 'transport-journals').exists()


def test_historical_read_locator_never_grants_old_instance_write_authority(checkpoint_case):
    case = checkpoint_case
    checkpoint = backup(case)
    copied = restore(case, checkpoint)
    store = ReviewStore(Path(copied["db_path"]), ReviewAssets(Path(copied["asset_root"]), PROFILE))
    with pytest.raises(ValueError, match="identity_mismatch"):
        store._match(case["store"].identity)
    with store._connection() as conn:
        batch = conn.execute("SELECT * FROM sa_article_review_batches WHERE batch_id=?", (case["bid"],)).fetchone()
        uid = conn.execute("SELECT unit_id FROM sa_article_review_units WHERE batch_id=? LIMIT 1", (case["bid"],)).fetchone()[0]
    with pytest.raises(ValueError, match="identity_mismatch"):
        store.claim_dispatch(case["bid"], uid, expected_state="queued")
    with pytest.raises(ValueError, match="identity_mismatch"):
        store._manifest(batch)


@pytest.mark.parametrize("change", ["missing", "corrupt", "relative_path"])
def test_missing_corrupt_or_cross_profile_asset_fails_checkpoint(checkpoint_case, change):
    case = checkpoint_case
    with case["store"]._connection() as conn:
        row = conn.execute(
            "SELECT o.digest,o.relative_path FROM sa_article_review_objects o "
            "JOIN sa_article_review_batches b ON b.manifest_sha256=o.digest WHERE b.batch_id=?",
            (case["bid"],)).fetchone()
        assert row is not None
        assert row["digest"] in api()._closure(conn)["required_digests"]
    path = case["store"].assets.root / row["relative_path"]
    if change == "missing":
        path.unlink()
    elif change == "corrupt":
        path.write_bytes(b"damaged fixture evidence")
    else:
        with case["store"]._connection(write=True) as conn:
            conn.execute("UPDATE sa_article_review_objects SET relative_path=? WHERE digest=?", ("other-profile/outside", row["digest"]))
    with pytest.raises(ValueError):
        backup(case)
    assert not (case["tmp"] / "checkpoint" / "manifest.json").exists()


def test_missing_cache_only_dossier_is_explicitly_omitted(checkpoint_case):
    case = checkpoint_case
    store = case["store"]
    before = read_review(store.db_path, batch_id=case["bid"], assets=store.assets)
    assert before["status"] == "ok"
    with store._connection() as conn:
        row = conn.execute(
            "SELECT o.digest,o.relative_path,d.cache_key FROM sa_article_review_objects o "
            "JOIN sa_article_review_dossiers d ON d.output_sha256=o.digest "
            "WHERE NOT EXISTS (SELECT 1 FROM sa_article_review_refs r "
            "WHERE r.digest=o.digest AND r.owner_type<>'dossier') ORDER BY o.digest LIMIT 1").fetchone()
        assert row is not None
        closure = api()._closure(conn)
        assert row["digest"] in closure["omittable_digests"]
        assert row["digest"] not in closure["required_digests"]
    (store.assets.root / row["relative_path"]).unlink()
    checkpoint = backup(case)
    seal = json.loads(checkpoint.manifest_path.read_bytes())
    bundle = ReviewAssets(checkpoint.manifest_path.parent / "assets" / PROFILE, PROFILE)
    core = json.loads(bundle.read_blob(seal["core_sha256"]))
    assert row["digest"] in core["omitted_digests"]
    assert row["digest"] not in {obj["digest"] for obj in core["objects"]}
    copied = restore(case, checkpoint)
    restored = ReviewStore(Path(copied["db_path"]), ReviewAssets(Path(copied["asset_root"]), PROFILE))
    assert restored.get_dossier(row["cache_key"]) is None
    after = read_review(restored.db_path, batch_id=case["bid"], assets=restored.assets)
    assert after["status"] == "ok"
    assert after["rows"] == before["rows"] and after["usage"] == before["usage"]


@pytest.mark.parametrize("change", [dict(approved=False), dict(actor=""), dict(profile_id=SOURCE),
    dict(source_store_id=PROFILE), dict(target_instance_id=SOURCE), dict(operation="other"),
    dict(profile_db_path="/not/authorized/profile.db"), dict(capture_db_path="/not/authorized/capture.db")])
def test_checkpoint_requires_exact_typed_private_backup_authorization(checkpoint_case, change):
    with pytest.raises(ValueError):
        backup(checkpoint_case, **change)
    assert not (checkpoint_case["tmp"] / "checkpoint").exists()


@pytest.mark.parametrize("which", ["capture", "profile"])
def test_checkpoint_refuses_concurrent_writer_without_waiting_forever(checkpoint_case, which):
    case = checkpoint_case
    path = case["store"].db_path if which == "capture" else case["profile_path"]
    with closing(sqlite3.connect(path, isolation_level=None)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        try:
            with pytest.raises((ValueError, sqlite3.OperationalError)):
                backup(case)
        finally:
            writer.rollback()
    assert not (case["tmp"] / "checkpoint" / "manifest.json").exists()


def test_checkpoint_rejects_symlink_destination_without_touching_target(checkpoint_case):
    case = checkpoint_case
    target = case["tmp"] / "outside"
    target.mkdir()
    destination = case["tmp"] / "checkpoint"
    destination.symlink_to(target, target_is_directory=True)
    with pytest.raises(ValueError):
        backup(case, destination=destination)
    assert list(target.iterdir()) == []


def test_restore_rejects_tampered_manifest_before_creating_destinations(checkpoint_case):
    case = checkpoint_case
    checkpoint = backup(case)
    data = json.loads(checkpoint.manifest_path.read_bytes())
    data["databases"]["profile"]["relative_path"] = "../synthetic-profile.db"
    checkpoint.manifest_path.write_bytes(_bytes(data))
    with pytest.raises(ValueError):
        restore(case, checkpoint)
    assert not (case["tmp"] / "restored").exists()


def test_failed_unsealed_checkpoint_retains_committed_protection(checkpoint_case, monkeypatch):
    case = checkpoint_case
    module = api()
    def fail(*args, **kwargs):
        raise OSError("fixture copy failure")
    monkeypatch.setattr(module, "backup_connection", fail)
    with pytest.raises((OSError, ValueError)):
        backup(case)
    with case["store"]._connection() as conn:
        rows = conn.execute("SELECT checkpoint_id,state_json FROM sa_article_review_checkpoints WHERE checkpoint_id LIKE 'backup-%'").fetchall()
        assert len(rows) == 1 and json.loads(rows[0]["state_json"])["status"] == "prepared"
        assert conn.execute("SELECT count(*) FROM sa_article_review_refs WHERE owner_type='checkpoint' AND owner_id=?",
                            (rows[0]["checkpoint_id"],)).fetchone()[0] > 1
    assert not (case["tmp"] / "checkpoint" / "manifest.json").exists()


def test_unreferenced_cached_dossier_is_explicitly_omitted_not_read_authorized(checkpoint_case):
    from tests.test_sa_article_review_store import obj, PROVENANCE, USAGE
    case = checkpoint_case
    store = case["store"]
    body = obj(store.assets, b"synthetic cache-only unused body", "body")
    output = obj(store.assets, b"synthetic cache-only unused output", "output")
    cache_key = hashlib.sha256(b"unreferenced-cache").hexdigest()
    dossier = dict(**store.identity.model_dump(), article_id="a000",
        source_version_sha256="b" * 64, output_sha256=output["digest"], dependencies=[body],
        provenance=PROVENANCE, usage=USAGE)
    store.save_dossier(cache_key, dossier, pins=(body["digest"],), now=AT)
    checkpoint = backup(case)
    seal = json.loads(checkpoint.manifest_path.read_bytes())
    bundle = ReviewAssets(checkpoint.manifest_path.parent / "assets" / PROFILE, PROFILE)
    core = json.loads(bundle.read_blob(seal["core_sha256"]))
    assert body["digest"] in core["omitted_digests"]
    assert body["digest"] not in {o["digest"] for o in core["objects"]}
    copied = restore(case, checkpoint)
    restored = ReviewStore(Path(copied["db_path"]), ReviewAssets(Path(copied["asset_root"]), PROFILE))
    assert restored.get_dossier(cache_key) is None
    with pytest.raises(FileNotFoundError):
        restored.assets.read_blob(body["digest"])
    with restored._connection() as conn:
        assert conn.execute("SELECT 1 FROM sa_article_review_dossiers WHERE cache_key=?", (cache_key,)).fetchone() is None
    assert read_review(restored.db_path, batch_id=case["bid"], assets=restored.assets)["status"] == "ok"


def test_two_hop_restore_authenticates_original_artifacts_without_old_writes(checkpoint_case):
    case = checkpoint_case
    original = read_review(case["store"].db_path, batch_id=case["bid"], assets=case["store"].assets)
    first = restore(case, backup(case))
    first_store = ReviewStore(Path(first["db_path"]), ReviewAssets(Path(first["asset_root"]), PROFILE))
    moved_case = {**case, "store": first_store, "profile_path": Path(first["profile_db_path"])}
    checkpoint = backup(moved_case, destination=case["tmp"] / "second-checkpoint")
    second = restore(moved_case, checkpoint, destination_db=case["tmp"] / "second" / "capture.db",
        destination_profile_db=case["tmp"] / "second" / "profile.db",
        destination_asset_base=case["tmp"] / "second" / "assets")
    store = ReviewStore(Path(second["db_path"]), ReviewAssets(Path(second["asset_root"]), PROFILE))
    assert len({INSTANCE, first_store.identity.target_instance_id, store.identity.target_instance_id}) == 3
    actual = read_review(store.db_path, batch_id=case["bid"], assets=store.assets)
    assert actual["status"] == "ok", actual
    assert actual["rows"] == original["rows"]
    decision_id = original["rows"][0]["evidence_ref"]["decision_id"]
    assert read_review_evidence(store.db_path, decision_id=decision_id, assets=store.assets) == read_review_evidence(
        case["store"].db_path, decision_id=decision_id, assets=case["store"].assets)
    with store._connection() as conn:
        batch = conn.execute("SELECT * FROM sa_article_review_batches WHERE batch_id=?", (case["bid"],)).fetchone()
        uid = conn.execute("SELECT unit_id FROM sa_article_review_units WHERE batch_id=? LIMIT 1", (case["bid"],)).fetchone()[0]
    for old in (case["store"].identity, first_store.identity):
        with pytest.raises(ValueError, match="identity_mismatch"):
            store._match(old)
    with pytest.raises(ValueError, match="identity_mismatch"):
        store._manifest(batch)
    with pytest.raises(ValueError, match="identity_mismatch"):
        store.claim_dispatch(case["bid"], uid, expected_state="queued")


def test_checkpoint_hashes_valid_cumulative_history_larger_than_one_megabyte(checkpoint_case):
    case = checkpoint_case
    with case["store"]._connection(write=True) as conn:
        for index in range(8):
            conn.execute("INSERT INTO sa_article_review_checkpoints "
                "(checkpoint_id,profile_id,source_store_id,manifest_sha256,state_json,sealed_at) VALUES (?,?,?,?,?,?)",
                (f"synthetic-history-{index}", PROFILE, SOURCE, "b" * 64,
                 _bytes(dict(kind="fixture_history_v1", note="x" * 150000, index=index)).decode(), AT.isoformat()))
        assert conn.execute("SELECT sum(length(state_json)) FROM sa_article_review_checkpoints").fetchone()[0] > 1048576
    checkpoint = backup(case)
    copied = restore(case, checkpoint)
    with closing(sqlite3.connect(copied["db_path"])) as conn:
        assert conn.execute("SELECT count(*) FROM sa_article_review_checkpoints WHERE checkpoint_id LIKE 'synthetic-history-%'").fetchone()[0] == 8
    assert read_review(Path(copied["db_path"]), batch_id=case["bid"],
        assets=ReviewAssets(Path(copied["asset_root"]), PROFILE))["status"] == "ok"


@pytest.mark.parametrize("level,key", [("stock", None), ("portfolio", "alpha_picks"), ("market", "US")])
def test_restore_preserves_background_queries_and_stock_only_authority(
        batch_case, synthetic_profile, tmp_path, monkeypatch, level, key):
    from src.sa.article_review_evidence import ResearchTarget
    from src.sa.article_review_reader import read_article_research
    from src.sa.article_acquisition_scope import read_comment_scope_source
    from tests.test_sa_article_review_readers import make_research_case
    target = None if level == "stock" else ResearchTarget(level=level, target_key=key)
    kinds = None if level == "stock" else dict(a000="unrelated", a001="background", a002="incidental")
    conn, store, target, bid, fake = make_research_case(batch_case, monkeypatch, target=target, kinds=kinds)
    case = dict(store=store, profile_path=synthetic_profile[1], tmp=tmp_path)
    before = {s: read_article_research(store.db_path, target=target, section=s, q="Revenue evidence", assets=store.assets)
              for s in ("stock_analysis", "recent_background", "incidental")}
    scopes = {aid: read_comment_scope_source(conn, aid) for aid in ("a001", "a002")}
    assert [r["article_id"] for r in before["recent_background"]["rows"]] == ["a001"]
    assert [r["article_id"] for r in before["incidental"]["rows"]] == ["a002"]
    assert [r["article_id"] for r in before["stock_analysis"]["rows"]] == (["a000"] if level == "stock" else [])
    calls = len(fake.calls)
    def forbidden(*args, **kwargs):
        pytest.fail("checkpoint/restore attempted inference or image acquisition")
    monkeypatch.setattr("src.sa.article_review_transport.run_review_transport", forbidden)
    monkeypatch.setattr("src.sa.article_review_images.prepare_article_images", forbidden)
    copied = restore(case, backup(case))
    assets = ReviewAssets(Path(copied["asset_root"]), PROFILE)
    with closing(sqlite3.connect(copied["db_path"])) as restored:
        restored.row_factory = sqlite3.Row
        assert {aid: read_comment_scope_source(restored, aid) for aid in scopes} == scopes
        links = restored.execute("SELECT article_id,link_source FROM sa_pick_article_links WHERE revoked_at IS NULL").fetchall()
        assert [tuple(r) for r in links] == ([("a000", "auto")] if level == "stock" else [])
        assert restored.execute("SELECT count(*) FROM sa_article_link_provenance").fetchone()[0] == (1 if level == "stock" else 0)
        assert {r[0] for r in restored.execute("SELECT level FROM sa_article_background_relations")} == {level}
    for section, expected in before.items():
        actual = read_article_research(Path(copied["db_path"]), target=target, section=section,
                                      q="Revenue evidence", assets=assets)
        assert actual["status"] == "ok"
        assert {k: v for k, v in actual.items() if k not in {"snapshot_id", "source_ref"}} == {
            k: v for k, v in expected.items() if k not in {"snapshot_id", "source_ref"}}
        assert actual["snapshot_id"] != expected["snapshot_id"]
        assert actual["source_ref"]["snapshot_id"] == actual["snapshot_id"]
        for row in expected["rows"]:
            did = row["evidence_ref"]["decision_id"]
            evidence = read_review_evidence(Path(copied["db_path"]), decision_id=did, assets=assets)
            assert evidence["status"] == "ok" and evidence["rows"]
    assert read_review(Path(copied["db_path"]), batch_id=bid, assets=assets)["status"] == "ok"
    assert len(fake.calls) == calls


def test_restore_preserves_human_corrections_suppression_and_frozen_evidence(
        batch_case, synthetic_profile, tmp_path, monkeypatch):
    from tests.test_sa_article_review_readers import make_research_case
    from tests.test_sa_article_relationship_owner import human
    conn, store, target, _, _ = make_research_case(batch_case, monkeypatch)
    stock = conn.execute("SELECT p.link_id,p.model_decision_id FROM sa_article_link_provenance p").fetchone()
    human((conn, store, target), "accept_proposal", stock=(stock[0],), decision_ids=(stock[1],))
    background = conn.execute("SELECT relation_id,model_decision_id FROM sa_article_background_relations WHERE article_id='a001'").fetchone()
    human((conn, store, target), "reject_relationship", article_id="a001", background=(background[0],), decision_ids=(background[1],))
    tables = ("sa_article_review_decisions", "sa_article_review_suppressions", "sa_article_link_provenance",
              "sa_article_background_relations", "sa_article_review_receipts", "sa_article_focus_overrides")
    before = {t: [dict(r) for r in conn.execute(f"SELECT * FROM {t}")] for t in tables}
    assert any(r["origin"] == "human" for r in before["sa_article_review_decisions"])
    assert any(r["article_id"] == "a001" and r["released_at"] is None for r in before["sa_article_review_suppressions"])
    assert before["sa_article_link_provenance"][0]["human_decision_id"]
    case = dict(store=store, profile_path=synthetic_profile[1], tmp=tmp_path)
    copied = restore(case, backup(case))
    assets = ReviewAssets(Path(copied["asset_root"]), PROFILE)
    with closing(sqlite3.connect(copied["db_path"])) as restored:
        restored.row_factory = sqlite3.Row
        assert {t: [dict(r) for r in restored.execute(f"SELECT * FROM {t}")] for t in tables} == before
    for row in before["sa_article_review_decisions"]:
        prior = read_review_evidence(store.db_path, decision_id=row["decision_id"], assets=store.assets)
        assert prior["status"] == "ok", prior
        assert read_review_evidence(Path(copied["db_path"]), decision_id=row["decision_id"], assets=assets) == prior


@pytest.mark.parametrize("damage", ["wrong_destination", "locator_bytes", "ancestor_bytes", "uncovered_owner", "old_id_only"])
def test_two_hop_locator_rejects_unsealed_or_uncovered_authority(checkpoint_case, damage):
    case = checkpoint_case
    first = restore(case, backup(case))
    first_store = ReviewStore(Path(first["db_path"]), ReviewAssets(Path(first["asset_root"]), PROFILE))
    moved_case = {**case, "store": first_store, "profile_path": Path(first["profile_db_path"])}
    second = restore(moved_case, backup(moved_case, destination=case["tmp"] / "second-checkpoint"),
        destination_db=case["tmp"] / "second" / "capture.db", destination_profile_db=case["tmp"] / "second" / "profile.db",
        destination_asset_base=case["tmp"] / "second" / "assets")
    path, assets = Path(second["db_path"]), ReviewAssets(Path(second["asset_root"]), PROFILE)
    assert read_review(path, batch_id=case["bid"], assets=assets)["status"] == "ok"
    with closing(sqlite3.connect(path)) as conn:
        if damage == "wrong_destination":
            other = path.parent / "unapproved.db"
            with closing(sqlite3.connect(other)) as copied:
                conn.backup(copied)
            path = other
        elif damage in {"locator_bytes", "ancestor_bytes"}:
            cid = second["checkpoint_id"] if damage == "locator_bytes" else first["checkpoint_id"]
            sha = conn.execute("SELECT manifest_sha256 FROM sa_article_review_checkpoints WHERE checkpoint_id=?", (cid,)).fetchone()[0]
            (assets.root / "blobs" / "sha256" / sha).write_bytes(b"tampered sealed locator")
        elif damage == "uncovered_owner":
            conn.execute("UPDATE sa_article_review_batches SET request_id='uncovered-replacement' WHERE batch_id=?", (case["bid"],))
        else:
            conn.execute("DELETE FROM sa_article_review_refs WHERE owner_type='checkpoint' AND owner_id=?", (first["checkpoint_id"],))
        conn.commit()
    assert read_review(path, batch_id=case["bid"], assets=assets)["status"] == "unavailable"


@pytest.mark.parametrize("uncertain", [False, True])
def test_checkpoint_refuses_inflight_executor_without_seal(checkpoint_case, uncertain):
    from src.sa.article_review_executor import _change
    from src.sa.article_review_process import process_identity
    case = checkpoint_case
    def running(state, conn):
        state.update(running=True, pid=os.getpid(), process_identity=None if uncertain else process_identity("backup-test"))
    _change(case["store"], case["bid"], AT, running)
    with pytest.raises(ValueError, match="review_maintenance_executor_active"):
        backup(case)
    assert not (case["tmp"] / "checkpoint" / "manifest.json").exists()


def test_source_path_replacement_during_asset_copy_never_publishes_seal(checkpoint_case, monkeypatch):
    case = checkpoint_case
    put = ReviewAssets.put_blob
    replaced = False
    def swap(self, data):
        nonlocal replaced
        if not replaced and self.root.is_relative_to(case["tmp"] / "checkpoint"):
            replaced = True
            original = case["profile_path"].read_bytes()
            case["profile_path"].rename(case["tmp"] / "original-profile.db")
            case["profile_path"].write_bytes(original)
        return put(self, data)
    monkeypatch.setattr(ReviewAssets, "put_blob", swap)
    with pytest.raises(ValueError, match="path_replaced"):
        backup(case)
    assert replaced
    assert not (case["tmp"] / "checkpoint" / "manifest.json").exists()


def test_checkpoint_pins_survive_cleanup_race(checkpoint_case, monkeypatch):
    from datetime import timedelta
    from src.sa import article_review_retention as retention
    case = checkpoint_case
    store = case["store"]
    future = AT + timedelta(days=60)
    with store._connection() as conn:
        preview = retention.preview_review_expiry(conn, now=future)
    authorization = dict(**store.identity.model_dump(), operation="expire_review_assets", actor="fixture-operator",
                         approved=True, approved_at=future.isoformat(), plan_sha256=preview.digest)
    barrier, entrances = retention.maintenance_barrier, 0
    @contextmanager
    def cleanup_between_phases(owner):
        nonlocal entrances
        entrances += 1
        if entrances == 2:
            monkeypatch.setattr(retention, "maintenance_barrier", barrier)
            retention.apply_review_expiry(store, plan=preview, now=future, authorization=authorization)
        with barrier(owner) as conn:
            yield conn
    monkeypatch.setattr(retention, "maintenance_barrier", cleanup_between_phases)
    try:
        checkpoint = backup(case)
    except ValueError as exc:
        assert str(exc) == "review_checkpoint_changed"
        assert not (case["tmp"] / "checkpoint" / "manifest.json").exists()
    else:
        assert checkpoint.status == "sealed"
        copied = restore(case, checkpoint)
        assert read_review(Path(copied["db_path"]), batch_id=case["bid"],
            assets=ReviewAssets(Path(copied["asset_root"]), PROFILE))["status"] == "ok"
    assert entrances == 2
    with store._connection() as conn:
        pinned = conn.execute("SELECT o.digest,o.state FROM sa_article_review_refs r JOIN sa_article_review_objects o USING(digest) "
            "WHERE r.owner_type='checkpoint' AND r.owner_id LIKE 'backup-%'").fetchall()
        assert len(pinned) > 1
        for sha, state in pinned:
            assert state in {"retained", "sealed"} and store.assets.read_blob(sha)


def test_fresh_authorized_review_after_restore_can_replace_old_instance_cache(checkpoint_case):
    from src.sa.article_review_executor import ReviewExecutor
    from tests.test_sa_article_review_batches import preview, start
    from tests.test_sa_article_review_executor import FakeTransport
    from tests.test_sa_article_review_dossiers import prepare
    case = checkpoint_case
    copied = restore(case, backup(case))
    store = ReviewStore(Path(copied["db_path"]), ReviewAssets(Path(copied["asset_root"]), PROFILE))
    with closing(sqlite3.connect(store.db_path)) as conn:
        fresh_case = (conn, store, *case["case"][2:])
        pre = preview(fresh_case)
        batch = start(fresh_case, pre, request_id="fresh-instance-review", selected_policy=policy(mode="suggest_only"))
        fake = FakeTransport(fresh_case, pre.packet)
        async def images(article, *, authorization, assets, now):
            value = prepare(article, assets).model_copy(update={"batch_id": authorization["batch_id"]})
            fake.images[article.article_id] = value
            return value
        executor = ReviewExecutor(store, assets=store.assets, image_preparer=images, transport=fake,
                                  clock=lambda: AT, test_only=True)
        report = asyncio.run(executor.run(batch["batch_id"]))
        assert report["state"] == "completed" and not report["errors"], report
        assert fake.calls == ["dossier"] * 3 + ["comparison"]
    assert read_review(store.db_path, batch_id=case["bid"], assets=store.assets)["status"] == "ok"


def test_restore_cache_index_delta_preserves_source_and_covered_history(checkpoint_case):
    case = checkpoint_case
    tables = ("sa_article_review_batches", "sa_article_review_units", "sa_article_review_decisions",
              "sa_article_review_receipts", "sa_article_link_provenance", "sa_article_background_relations",
              "sa_article_review_suppressions", "sa_article_focus_overrides")
    with case["store"]._connection() as conn:
        before = {t: [dict(r) for r in conn.execute(f"SELECT * FROM {t}")] for t in tables}
        cache = [dict(r) for r in conn.execute("SELECT * FROM sa_article_review_dossiers")]
        refs = [dict(r) for r in conn.execute("SELECT * FROM sa_article_review_refs WHERE owner_type!='dossier'")]
    assert cache
    checkpoint = backup(case)
    copied = restore(case, checkpoint)
    target = ReviewStore(Path(copied["db_path"]), ReviewAssets(Path(copied["asset_root"]), PROFILE))
    with target._connection() as conn:
        assert {t: [dict(r) for r in conn.execute(f"SELECT * FROM {t}")] for t in tables} == before
        assert conn.execute("SELECT count(*) FROM sa_article_review_dossiers").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM sa_article_review_refs WHERE owner_type='dossier'").fetchone()[0] == 0
        retained = [dict(r) for r in conn.execute("SELECT * FROM sa_article_review_refs")]
        assert all(r in retained for r in refs)
        required = conn.execute("SELECT o.digest,o.size FROM sa_article_review_refs r JOIN sa_article_review_objects o USING(digest) "
            "WHERE r.owner_type='checkpoint' AND r.owner_id LIKE 'backup-%'").fetchall()
        assert required
        for digest, size in required:
            assert len(target.assets.read_blob(digest)) == size
    with case["store"]._connection() as conn:
        assert [dict(r) for r in conn.execute("SELECT * FROM sa_article_review_dossiers")] == cache
        assert {t: [dict(r) for r in conn.execute(f"SELECT * FROM {t}")] for t in tables} == before


@pytest.mark.parametrize("damage", ["profile_database", "capture_database", "asset", "asset_symlink", "missing_profile"])
def test_restore_rejects_missing_or_corrupt_bundle_before_creating_destinations(checkpoint_case, damage):
    case = checkpoint_case
    checkpoint = backup(case)
    bundle = checkpoint.manifest_path.parent
    if damage == "missing_profile":
        (bundle / "profile.sqlite3").unlink()
    elif damage.endswith("database"):
        path = bundle / ("profile.sqlite3" if damage.startswith("profile") else "capture.sqlite3")
        with closing(sqlite3.connect(path)) as conn:
            conn.execute("PRAGMA user_version=123")
            conn.commit()
    else:
        seal = json.loads(checkpoint.manifest_path.read_bytes())
        assets = ReviewAssets(bundle / "assets" / PROFILE, PROFILE)
        core = json.loads(assets.read_blob(seal["core_sha256"]))
        path = assets.root / core["objects"][0]["relative_path"]
        if damage == "asset_symlink":
            outside = case["tmp"] / "foreign-asset"
            outside.write_bytes(path.read_bytes())
            outside.chmod(0o600)
            path.unlink()
            path.symlink_to(outside)
        else:
            path.write_bytes(b"corrupt synthetic blob")
    with pytest.raises((ValueError, OSError)):
        restore(case, checkpoint)
    assert not (case["tmp"] / "restored").exists()


def test_restore_requires_exact_hash_identity_actor_and_destination_authorization(checkpoint_case):
    case = checkpoint_case
    checkpoint = backup(case)
    for change in (dict(approved=False), dict(actor=""), dict(profile_id=SOURCE), dict(source_store_id=PROFILE),
                   dict(target_instance_id=SOURCE), dict(expected_manifest_sha256="f" * 64), dict(operation="other"),
                   dict(manifest_path="/unapproved/manifest.json"), dict(destination_db="/unapproved/capture.db"),
                   dict(destination_profile_db="/unapproved/profile.db"), dict(destination_asset_base="/unapproved/assets")):
        with pytest.raises(ValueError):
            restore(case, checkpoint, authorization_changes=change)
        assert not (case["tmp"] / "restored").exists()


def test_checkpoint_and_restore_never_overwrite_existing_destinations(checkpoint_case):
    case = checkpoint_case
    checkpoint = backup(case)
    raw = checkpoint.manifest_path.read_bytes()
    with pytest.raises(ValueError, match="destination_exists"):
        backup(case)
    assert checkpoint.manifest_path.read_bytes() == raw
    copied = restore(case, checkpoint)
    hashes = {name: hashlib.sha256(Path(copied[name]).read_bytes()).hexdigest() for name in ("db_path", "profile_db_path")}
    with pytest.raises(ValueError, match="destination_exists"):
        restore(case, checkpoint)
    assert {name: hashlib.sha256(Path(copied[name]).read_bytes()).hexdigest() for name in hashes} == hashes


def test_restore_rejects_symlink_parent_and_overlapping_destinations(checkpoint_case):
    case = checkpoint_case
    checkpoint = backup(case)
    outside = case["tmp"] / "outside"
    outside.mkdir(mode=0o700)
    (case["tmp"] / "restored").symlink_to(outside, target_is_directory=True)
    with pytest.raises((ValueError, OSError)):
        restore(case, checkpoint)
    assert list(outside.iterdir()) == []
    with pytest.raises(ValueError, match="paths_overlap"):
        restore(case, checkpoint, destination_db=outside / "same.db", destination_profile_db=outside / "same.db")


def test_damaged_ancestry_cannot_be_recheckpointed_as_an_original_instance(checkpoint_case):
    case = checkpoint_case
    first = restore(case, backup(case))
    store = ReviewStore(Path(first["db_path"]), ReviewAssets(Path(first["asset_root"]), PROFILE))
    with store._connection(write=True) as conn:
        conn.execute("UPDATE sa_article_review_checkpoints SET state_json=? WHERE checkpoint_id=?",
                     (_bytes(dict(kind="unrecognized", status="unverified")).decode(), first["checkpoint_id"]))
    moved = {**case, "store": store, "profile_path": Path(first["profile_db_path"])}
    with pytest.raises(ValueError):
        backup(moved, destination=case["tmp"] / "damaged-ancestry")
    assert not (case["tmp"] / "damaged-ancestry" / "manifest.json").exists()


def test_source_binding_change_between_preparation_and_pin_fails_closed(checkpoint_case, monkeypatch):
    case = checkpoint_case
    prepare = case["store"].prepare_objects
    def changed(objects):
        prepare(objects)
        with case["store"]._connection(write=True) as conn:
            approval = json.loads(conn.execute("SELECT approval_json FROM sa_article_review_identity").fetchone()[0])
            approval["actor"] = "different-approved-actor"
            conn.execute("UPDATE sa_article_review_identity SET approval_json=?", (_bytes(approval).decode(),))
    monkeypatch.setattr(case["store"], "prepare_objects", changed)
    with pytest.raises(ValueError, match="checkpoint_changed"):
        backup(case)
    assert not (case["tmp"] / "checkpoint" / "manifest.json").exists()


def test_checkpoint_object_pages_keep_complete_restorable_closure(checkpoint_case, monkeypatch):
    case = checkpoint_case
    monkeypatch.setattr(api(), "_PIN_PAGE_SIZE", 8)
    original, sizes = case["store"].prepare_objects, []
    def prepared(objects):
        sizes.append(len(objects))
        original(objects)
    monkeypatch.setattr(case["store"], "prepare_objects", prepared)
    sealed = backup(case)
    assert len(sizes) > 1 and max(sizes) == 8
    raw = json.loads(sealed.manifest_path.read_bytes())
    core = json.loads(case["store"].assets.read_blob(raw["core_sha256"]))
    assert sum(sizes) == len(core["objects"]) + 1
    with case["store"]._connection() as conn:
        assert conn.execute("SELECT count(*) FROM sa_article_review_refs WHERE owner_type='checkpoint' AND owner_id=?",
                            (core["checkpoint_id"],)).fetchone()[0] == sum(sizes)
    copied = restore(case, sealed)
    assert read_review(Path(copied["db_path"]), batch_id=case["bid"],
                       assets=ReviewAssets(Path(copied["asset_root"]), PROFILE))["status"] == "ok"


def test_backup_metadata_uses_current_heads_but_sqlite_copy_keeps_all_history(checkpoint_case, monkeypatch):
    from src.sa import article_review_retention as retention
    case = checkpoint_case
    history = ("sa_article_review_execution_deltas", "sa_article_review_execution_commands")
    with case["store"]._connection() as conn:
        counts = {table: conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in history}
    assert counts[history[0]] > 10
    original = retention._rows
    def scoped(conn, sql, parameters=()):
        assert not any(table in sql for table in history), "metadata scan replayed execution history"
        return original(conn, sql, parameters)
    monkeypatch.setattr(retention, "_rows", scoped)
    sealed = backup(case)
    with closing(sqlite3.connect(sealed.manifest_path.parent / "capture.sqlite3")) as conn:
        assert {table: conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in history} == counts
    restored = restore(case, sealed)
    assert restored["identity"]["target_instance_id"] != INSTANCE


@pytest.mark.parametrize("fault", ["missing", "drift"])
def test_later_checkpoint_page_failure_never_seals_partial_backup(checkpoint_case, monkeypatch, fault):
    case = checkpoint_case
    monkeypatch.setattr(api(), "_PIN_PAGE_SIZE", 8)
    original, sizes = case["store"].prepare_objects, []
    def prepared(objects):
        sizes.append(len(objects))
        if len(sizes) == 2 and fault == "missing":
            raise FileNotFoundError("synthetic missing later-page asset")
        original(objects)
        if len(sizes) == 2 and fault == "drift":
            with case["store"]._connection(write=True) as conn:
                approval = json.loads(conn.execute("SELECT approval_json FROM sa_article_review_identity").fetchone()[0])
                approval["actor"] = "different-approved-actor"
                conn.execute("UPDATE sa_article_review_identity SET approval_json=?", (_bytes(approval).decode(),))
    monkeypatch.setattr(case["store"], "prepare_objects", prepared)
    reason = "review_checkpoint_asset_missing" if fault == "missing" else "review_checkpoint_changed"
    with pytest.raises(ValueError, match=reason):
        backup(case)
    assert len(sizes) >= 2
    assert not (case["tmp"] / "checkpoint" / "manifest.json").exists()
    with case["store"]._connection() as conn:
        assert conn.execute("SELECT count(*) FROM sa_article_review_refs WHERE owner_type='checkpoint' AND owner_id LIKE 'backup-%'").fetchone()[0] >= 8
