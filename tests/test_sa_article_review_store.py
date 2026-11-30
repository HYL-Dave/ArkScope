"""Task 6 persistence contracts against explicitly installed/bound disposable v13."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime
import hashlib
import importlib.util
import json
import sqlite3
from threading import Barrier

import pytest

from src import sa_capture_store
from src.sa.article_review_assets import ReviewAssets
from src.sa.article_review_schema import bind_review_identity
from tests.sa_article_review_fixtures import create_review_case, deploy_v13
from tests.sa_period_article_fixtures import link
from tests.test_sa_article_review_schema import approval, seed_decision


PROFILE = "10000000-0000-4000-8000-000000000001"
SOURCE = "20000000-0000-4000-8000-000000000002"
INSTANCE = "30000000-0000-4000-8000-000000000003"
AT = datetime.fromisoformat("2026-10-19T00:00:00+00:00")
IDENTITY = dict(profile_id=PROFILE, source_store_id=SOURCE, target_instance_id=INSTANCE)
USAGE = dict(schema_version=1, input_tokens=20, output_tokens=10)
PROVENANCE = dict(schema_version=1, provider="fixture", model="fixture-model",
                  prompt_version="p1", output_schema_version="s1", validator_version="v1",
                  adapter_version="a1")


def api():
    assert importlib.util.find_spec("src.sa.article_review_store"), "missing Task6 persistence contract"
    from src.sa import article_review_store
    return article_review_store


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode()


def digest(value):
    return hashlib.sha256(encoded(value)).hexdigest()


@pytest.fixture
def case(tmp_path):
    path = tmp_path / "review.db"
    conn, _ = create_review_case(path)
    deploy_v13(conn)
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        bind_review_identity(conn, profile_id=PROFILE, source_store_id=SOURCE, approval=approval())
    assets = ReviewAssets(tmp_path / "assets" / PROFILE, PROFILE)
    try:
        yield path, conn, assets
    finally:
        conn.close()


def obj(assets, data, kind):
    return dict(schema_version=1, digest=assets.put_blob(data), kind=kind)


def inputs(assets, *, unit_id="unit-1"):
    body = obj(assets, b"Complete retained body with background and incidental evidence.", "body")
    image = obj(assets, b"frozen-fixture-image", "image")
    frozen = obj(assets, encoded({"body": body["digest"], "image": image["digest"]}), "input")
    return dict(schema_version=1, **IDENTITY, units=[dict(schema_version=1, unit_id=unit_id,
        stage="comparison", input=frozen, dependencies=[body, image])])


def auth(manifest, **changes):
    return dict(schema_version=1, **IDENTITY, operation="start_review", actor="operator",
                approved_at=AT.isoformat(), manifest_sha256=digest(manifest), approved=True, **changes)


def start(case, *, request="request-1", manifest=None):
    path, conn, assets = case
    store = api().ReviewStore(path, assets)
    manifest = manifest or inputs(assets)
    batch = store.create_batch(request_id=request, manifest=manifest, authorization=auth(manifest))
    return store, batch, manifest


def result(case, store, batch, manifest, *, outcome="context-only", claim=True):
    assets = case[2]
    unit = manifest["units"][0]
    dispatch = store.claim_dispatch(batch["batch_id"], unit["unit_id"], expected_state="queued") if claim else "other-dispatch"
    payload = obj(assets, encoded({"decisions": [{"tier": "background", "reason": "retained context"},
                                                {"tier": "incidental", "reason": "retained mention"}]}), "output")
    record = dict(schema_version=1, **IDENTITY, batch_id=batch["batch_id"], unit_id=unit["unit_id"],
                  dispatch_id=dispatch, input_sha256=unit["input"]["digest"], output_sha256=payload["digest"],
                  dependencies=[unit["input"], *unit["dependencies"]], provenance=PROVENANCE, outcome=outcome)
    return dispatch, assets.put_blob(encoded(record)), record


def refs(conn, owner_type, owner_id):
    return {r[0] for r in conn.execute("SELECT digest FROM sa_article_review_refs WHERE owner_type=? AND owner_id=?",
                                     (owner_type, owner_id))}


def test_start_replay_and_dispatch_claim_are_unique(case):
    store, batch, manifest = start(case)
    assert store.create_batch(request_id="request-1", manifest=manifest, authorization=auth(manifest)) == batch
    changed = dict(manifest, units=[dict(manifest["units"][0], unit_id="different")])
    with pytest.raises(ValueError, match="replay"):
        store.create_batch(request_id="request-1", manifest=changed, authorization=auth(changed))
    barrier = Barrier(2)
    def claim(_):
        other = api().ReviewStore(case[0], case[2])
        barrier.wait()
        return other.claim_dispatch(batch["batch_id"], "unit-1", expected_state="queued")
    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = list(pool.map(claim, range(2)))
    assert sum(v is not None for v in claims) == 1
    assert case[1].execute("SELECT count(*) FROM sa_article_review_units WHERE dispatch_id IS NOT NULL").fetchone()[0] == 1


def test_result_pins_precede_visibility(case, monkeypatch):
    store, batch, manifest = start(case)
    dispatch, sha, record = result(case, store, batch, manifest)
    required = {sha, record["output_sha256"], *(r["digest"] for r in record["dependencies"])}
    original = store.pin
    seen = []
    def pin(conn, **kwargs):
        assert conn.in_transaction
        assert case[1].execute("SELECT result_sha256 FROM sa_article_review_units").fetchone()[0] is None
        original(conn, **kwargs)
        seen.append(True)
    monkeypatch.setattr(store, "pin", pin)
    store.record_result(dispatch, result_digest=sha, usage=USAGE, state="validated")
    owner = api().unit_owner_id(batch["batch_id"], "unit-1")
    assert required <= refs(case[1], "unit", owner)
    assert seen
    assert store.get_result(dispatch) == record
    assert case[1].execute("SELECT count(*) FROM sa_article_background_relations").fetchone()[0] == 0
    assert case[1].execute("SELECT count(*) FROM sa_pick_article_links").fetchone()[0] == 0
    assert case[1].execute("SELECT count(*) FROM sa_article_review_decisions").fetchone()[0] == 0


def test_crash_after_dispatch_is_interrupted_not_queued(case):
    store, batch, _ = start(case)
    dispatch = store.claim_dispatch(batch["batch_id"], "unit-1", expected_state="queued")
    reopened = api().ReviewStore(case[0], case[2])
    assert reopened.get_unit(batch["batch_id"], "unit-1")["state"] == "running"
    with pytest.raises(ValueError, match="quiesc"):
        reopened.recover_interrupted(batch["batch_id"], executor_quiesced=False)
    assert reopened.recover_interrupted(batch["batch_id"], executor_quiesced=True) == 1
    row = reopened.get_unit(batch["batch_id"], "unit-1")
    assert (row["state"], row["dispatch_id"]) == ("interrupted", dispatch)
    assert reopened.claim_dispatch(batch["batch_id"], "unit-1", expected_state="queued") is None
    assert reopened.recover_interrupted(batch["batch_id"], executor_quiesced=True) == 0


def test_link_authority_preserves_llm_origin_and_human_protection(case):
    conn = case[1]
    lid = link(conn, 70, "a000", "update", None)
    conn.commit()
    read = api().read_link_authority
    authority = read(conn, link_id=lid)
    assert (authority.effective_source, authority.model_owned, authority.human_protected) == ("auto", False, False)
    conn.execute("UPDATE sa_pick_article_links SET link_source='user' WHERE link_id=?", (lid,))
    assert read(conn, link_id=lid).human_protected is True
    conn.execute("UPDATE sa_pick_article_links SET link_source='auto' WHERE link_id=?", (lid,))
    seed_decision(conn)
    seed_decision(conn, "human-1", "human")
    conn.execute("INSERT INTO sa_article_link_provenance VALUES (?,'model-1',NULL)", (lid,))
    authority = read(conn, link_id=lid)
    assert (authority.stored_source, authority.effective_source, authority.model_owned, authority.human_protected) == ("auto", "llm", True, False)
    conn.execute("UPDATE sa_article_link_provenance SET human_decision_id='human-1'")
    authority = read(conn, link_id=lid)
    assert authority.effective_source == "llm" and authority.human_protected
    conn.execute("UPDATE sa_article_review_decisions SET output_sha256=? WHERE decision_id='model-1'", ("f" * 64,))
    with pytest.raises(ValueError, match="provenance"):
        read(conn, link_id=lid)
    assert conn.in_transaction


@pytest.mark.parametrize("problem", ["v12", "unbound", "wrong-profile", "corrupt-binding"])
def test_constructor_requires_installed_bound_identity_without_writes(tmp_path, problem):
    conn, _ = create_review_case(tmp_path / "review.db")
    if problem != "v12":
        deploy_v13(conn)
    if problem in {"wrong-profile", "corrupt-binding"}:
        with conn:
            conn.execute("BEGIN")
            bind_review_identity(conn, profile_id=PROFILE, source_store_id=SOURCE, approval=approval())
            if problem == "corrupt-binding":
                conn.execute("UPDATE sa_article_review_identity SET target_instance_id=?", (SOURCE,))
    profile = SOURCE if problem == "wrong-profile" else PROFILE
    assets = ReviewAssets(tmp_path / "assets" / profile, profile)
    before = list(conn.iterdump())
    with pytest.raises(ValueError):
        api().ReviewStore(tmp_path / "review.db", assets)
    assert list(conn.iterdump()) == before
    assert not assets.root.exists()
    conn.close()


@pytest.mark.parametrize("field", ["profile_id", "source_store_id", "target_instance_id"])
def test_manifest_and_authorization_identity_must_match(case, field):
    store = api().ReviewStore(case[0], case[2])
    manifest = inputs(case[2])
    wrong = dict(manifest, **{field: "40000000-0000-4000-8000-000000000004"})
    with pytest.raises(ValueError):
        store.create_batch(request_id="wrong", manifest=wrong, authorization=auth(wrong))
    authorization = auth(manifest)
    authorization[field] = "40000000-0000-4000-8000-000000000004"
    with pytest.raises(ValueError):
        store.create_batch(request_id="wrong", manifest=manifest, authorization=authorization)
    assert case[1].execute("SELECT count(*) FROM sa_article_review_batches").fetchone()[0] == 0


@pytest.mark.parametrize("damage", ["extra", "version-bool", "path-id", "duplicate-unit", "nan", "denied"])
def test_closed_inputs_reject_invalid_authority(case, damage):
    store = api().ReviewStore(case[0], case[2])
    manifest = inputs(case[2])
    authorization = auth(manifest)
    if damage == "extra":
        authorization["write_anything"] = True
    elif damage == "version-bool":
        manifest["schema_version"] = True
    elif damage == "path-id":
        manifest["units"][0]["unit_id"] = "../escape"
    elif damage == "duplicate-unit":
        manifest["units"].append(manifest["units"][0])
    elif damage == "nan":
        authorization["approved"] = float("nan")
    else:
        authorization["approved"] = False
    with pytest.raises(ValueError):
        store.create_batch(request_id="bad", manifest=manifest, authorization=authorization)


def test_pin_release_are_caller_atomic_and_batch_scoped(case, monkeypatch):
    store, batch, manifest = start(case)
    _, second, _ = start(case, request="request-2", manifest=manifest)
    one = api().unit_owner_id(batch["batch_id"], "unit-1")
    two = api().unit_owner_id(second["batch_id"], "unit-1")
    store.prepare_unit_owner(batch["batch_id"], "unit-1")
    store.prepare_unit_owner(second["batch_id"], "unit-1")
    assert one != two and len(one) <= 64 and len(two) <= 64
    item = obj(case[2], b"caller-pinned", "body")
    store.prepare_objects((item,))
    conn = case[1]
    def forbidden(*args, **kwargs):
        pytest.fail("asset IO inside caller writer transaction")
    monkeypatch.setattr(case[2], "read_blob", forbidden)
    monkeypatch.setattr(case[2], "put_blob", forbidden)
    conn.execute("BEGIN IMMEDIATE")
    store.pin(conn, owner_type="unit", owner_id=one, digests=(item["digest"],))
    assert item["digest"] in refs(conn, "unit", one)
    conn.rollback()
    assert item["digest"] not in refs(conn, "unit", one)
    assert conn.execute("SELECT 1 FROM sa_article_review_objects WHERE digest=?", (item["digest"],)).fetchone() is None
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        store.pin(conn, owner_type="unit", owner_id=one, digests=(item["digest"],))
        store.pin(conn, owner_type="unit", owner_id=two, digests=(item["digest"],))
    conn.execute("BEGIN IMMEDIATE")
    store.release(conn, owner_type="unit", owner_id=one, now=AT)
    conn.rollback()
    assert item["digest"] in refs(conn, "unit", one)
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        store.release(conn, owner_type="unit", owner_id=one, now=AT)
    assert not refs(conn, "unit", one)
    assert item["digest"] in refs(conn, "unit", two)
    assert conn.execute("SELECT expires_at FROM sa_article_review_objects WHERE digest=?", (item["digest"],)).fetchone()[0] is None


def test_pin_rejects_unprepared_unknown_owner_and_wrong_connection(case, tmp_path):
    store, batch, _ = start(case)
    item = obj(case[2], b"unprepared", "body")
    conn = case[1]
    with pytest.raises(ValueError):
        store.pin(conn, owner_type="batch", owner_id=batch["batch_id"], digests=(item["digest"],))
    conn.execute("BEGIN IMMEDIATE")
    for kind, owner in [("batch", batch["batch_id"]), ("arbitrary", "x"), ("unit", "unit-1"), ("batch", "absent")]:
        with pytest.raises(ValueError):
            store.pin(conn, owner_type=kind, owner_id=owner, digests=(item["digest"],))
    conn.rollback()
    wrong = sqlite3.connect(tmp_path / "wrong.db")
    wrong.execute("PRAGMA foreign_keys=ON")
    wrong.execute("BEGIN")
    with pytest.raises(ValueError):
        store.pin(wrong, owner_type="batch", owner_id=batch["batch_id"], digests=())
    wrong.close()


def test_filesystem_preparation_does_not_hold_writer_lock(case, monkeypatch):
    assets = case[2]
    original = assets.read_blob
    calls = []
    def read(sha):
        other = sqlite3.connect(case[0], timeout=0)
        try:
            other.execute("BEGIN IMMEDIATE")
            calls.append(sha)
            other.rollback()
        finally:
            other.close()
        return original(sha)
    monkeypatch.setattr(assets, "read_blob", read)
    store, batch, manifest = start(case)
    dispatch, sha, _ = result(case, store, batch, manifest)
    store.record_result(dispatch, result_digest=sha, usage=USAGE, state="validated")
    assert calls


@pytest.mark.parametrize("damage", ["missing-dependency", "wrong-dispatch", "wrong-input", "unlisted-dependency"])
def test_result_closure_must_match_frozen_unit(case, damage):
    store, batch, manifest = start(case)
    dispatch, sha, record = result(case, store, batch, manifest)
    if damage == "missing-dependency":
        record["dependencies"].pop()
    elif damage == "wrong-dispatch":
        record["dispatch_id"] = "other-dispatch"
    elif damage == "wrong-input":
        record["input_sha256"] = "a" * 64
    else:
        record["dependencies"].append(obj(case[2], b"unapproved evidence", "body"))
    sha = case[2].put_blob(encoded(record))
    with pytest.raises(ValueError):
        store.record_result(dispatch, result_digest=sha, usage=USAGE, state="validated")
    assert store.get_unit(batch["batch_id"], "unit-1")["result_sha256"] is None


def test_result_pin_failure_rolls_back_visibility_and_metadata(case, monkeypatch):
    store, batch, manifest = start(case)
    dispatch, sha, _ = result(case, store, batch, manifest)
    original = store.pin
    def fail(conn, **kwargs):
        original(conn, **kwargs)
        raise RuntimeError("injected after pins")
    monkeypatch.setattr(store, "pin", fail)
    with pytest.raises(RuntimeError):
        store.record_result(dispatch, result_digest=sha, usage=USAGE, state="validated")
    assert store.get_unit(batch["batch_id"], "unit-1")["result_sha256"] is None
    assert case[1].execute("SELECT 1 FROM sa_article_review_objects WHERE digest=?", (sha,)).fetchone() is None


def test_cancel_stops_new_dispatch_not_inflight_result(case):
    store, batch, manifest = start(case)
    dispatch, sha, _ = result(case, store, batch, manifest)
    store.request_cancellation(batch["batch_id"])
    assert store.get_unit(batch["batch_id"], "unit-1")["cancellation_requested"] is True
    store.record_result(dispatch, result_digest=sha, usage=USAGE, state="validated")
    store.record_result(dispatch, result_digest=sha, usage=USAGE, state="validated")
    _, queued, _ = start(case, request="request-2", manifest=manifest)
    store.request_cancellation(queued["batch_id"])
    assert store.claim_dispatch(queued["batch_id"], "unit-1", expected_state="queued") is None
    assert store.get_unit(queued["batch_id"], "unit-1")["state"] == "queued"


def test_dossier_reuse_checks_entire_closure_and_does_not_renew(case):
    store, _, manifest = start(case)
    unit = manifest["units"][0]
    output = obj(case[2], b'{"dossier":"complete retained result"}', "output")
    dossier = dict(schema_version=1, **IDENTITY, article_id="a000", source_version_sha256="b" * 64,
                   output_sha256=output["digest"], dependencies=[unit["input"], *unit["dependencies"]],
                   provenance=PROVENANCE, usage=USAGE)
    key = "d" * 64
    pins = tuple(r["digest"] for r in dossier["dependencies"])
    store.save_dossier(key, dossier, pins=pins, now=AT)
    assert store.get_dossier(key) == dossier
    required = {digest(dossier), output["digest"], *pins}
    assert required <= refs(case[1], "dossier", key)
    assert case[1].execute("SELECT last_authorized_use FROM sa_article_review_dossiers").fetchone()[0] == AT.isoformat()
    damaged = case[2].root / "blobs" / "sha256" / pins[-1]
    damaged.write_bytes(b"corrupted fixture")
    assert store.get_dossier(key) is None
    assert damaged.exists()


def test_committed_receipt_lookup_is_read_only(case):
    store, batch, _ = start(case)
    conn = case[1]
    conn.execute("INSERT INTO sa_article_review_receipts VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("receipt-1", PROFILE, SOURCE, batch["manifest_sha256"], batch["batch_id"], "unit-1",
         "{}", "{}", "{}", "{}", "{}", "{}", AT.isoformat()))
    conn.commit()
    before = list(conn.iterdump())
    found = store.get_receipt(batch["batch_id"], "unit-1")
    assert found["receipt_id"] == "receipt-1"
    assert list(conn.iterdump()) == before


@pytest.mark.parametrize("damage", ["unit-pin", "batch-pin", "receipt"])
def test_dispatch_requires_retained_inputs_and_no_committed_receipt(case, damage):
    store, batch, _ = start(case)
    conn = case[1]
    if damage == "receipt":
        conn.execute("INSERT INTO sa_article_review_receipts VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("receipt-1", PROFILE, SOURCE, batch["manifest_sha256"], batch["batch_id"], "unit-1",
             "{}", "{}", "{}", "{}", "{}", "{}", AT.isoformat()))
    else:
        conn.execute("DELETE FROM sa_article_review_refs WHERE owner_type=?", (damage.split("-")[0],))
    conn.commit()
    if damage == "receipt":
        assert store.claim_dispatch(batch["batch_id"], "unit-1", expected_state="queued") is None
    else:
        with pytest.raises(ValueError, match="reference"):
            store.claim_dispatch(batch["batch_id"], "unit-1", expected_state="queued")
    assert store.get_unit(batch["batch_id"], "unit-1")["dispatch_id"] is None


@pytest.mark.parametrize("damage", ["result-bytes", "dependency-bytes", "result-pin", "metadata"])
def test_result_reads_fail_closed_on_damaged_closure(case, damage):
    store, batch, manifest = start(case)
    dispatch, sha, record = result(case, store, batch, manifest)
    store.record_result(dispatch, result_digest=sha, usage=USAGE, state="validated")
    if damage in {"result-bytes", "dependency-bytes"}:
        target = sha if damage == "result-bytes" else record["dependencies"][-1]["digest"]
        (case[2].root / "blobs" / "sha256" / target).write_bytes(b"corrupt fixture")
    elif damage == "result-pin":
        case[1].execute("DELETE FROM sa_article_review_refs WHERE digest=?", (sha,))
        case[1].commit()
    else:
        case[1].execute("UPDATE sa_article_review_objects SET size=size+1 WHERE digest=?", (sha,))
        case[1].commit()
    with pytest.raises(ValueError):
        store.get_result(dispatch)


@pytest.mark.parametrize("damage", ["missing-model", "wrong-origin", "revoked-model", "wrong-human", "bad-json"])
def test_corrupt_provenance_never_becomes_auto(case, damage):
    conn = case[1]
    lid = link(conn, 70, "a000", "update", None)
    seed_decision(conn)
    seed_decision(conn, "human-1", "human")
    conn.execute("INSERT INTO sa_article_link_provenance VALUES (?,'model-1','human-1')", (lid,))
    conn.commit()
    if damage == "missing-model":
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("DELETE FROM sa_article_review_decisions WHERE decision_id='model-1'")
    elif damage == "wrong-origin":
        conn.execute("UPDATE sa_article_review_decisions SET origin='human' WHERE decision_id='model-1'")
    elif damage == "revoked-model":
        conn.execute("UPDATE sa_article_review_decisions SET revoked_at=? WHERE decision_id='model-1'", (AT.isoformat(),))
    elif damage == "wrong-human":
        conn.execute("UPDATE sa_article_link_provenance SET human_decision_id='model-1'")
    else:
        raw = '{"x":1,"x":2}'
        conn.execute("UPDATE sa_article_review_decisions SET output_json=?,output_sha256=? WHERE decision_id='model-1'",
                     (raw, hashlib.sha256(raw.encode()).hexdigest()))
    conn.commit()
    before = list(conn.iterdump())
    with pytest.raises(ValueError, match="provenance"):
        api().read_link_authority(conn, link_id=lid)
    assert list(conn.iterdump()) == before and not conn.in_transaction


def test_publication_failure_leaves_no_visible_batch(case, monkeypatch):
    store = api().ReviewStore(case[0], case[2])
    manifest = inputs(case[2])
    original = case[2].write_batch_json
    def fail(batch_id, name, value):
        original(batch_id, name, value)
        raise RuntimeError("injected after publication")
    monkeypatch.setattr(case[2], "write_batch_json", fail)
    with pytest.raises(RuntimeError):
        store.create_batch(request_id="request-1", manifest=manifest, authorization=auth(manifest))
    assert case[1].execute("SELECT count(*) FROM sa_article_review_batches").fetchone()[0] == 0
    assert case[1].execute("SELECT count(*) FROM sa_article_review_refs").fetchone()[0] == 0
    assert list((case[2].root / "blobs" / "sha256").iterdir())


def test_invalidated_assets_are_not_recreated(case):
    store, batch, _ = start(case)
    case[2].invalidate_publication()
    for operation in (lambda: store.get_unit(batch["batch_id"], "unit-1"),
                      lambda: store.claim_dispatch(batch["batch_id"], "unit-1", expected_state="queued"),
                      lambda: store.get_dossier("a" * 64),
                      lambda: api().ReviewStore(case[0], case[2])):
        with pytest.raises(ValueError, match="owner_unusable"):
            operation()
    assert case[1].execute("SELECT dispatch_id FROM sa_article_review_units").fetchone()[0] is None


@pytest.mark.parametrize("field", ["profile_id", "source_store_id", "target_instance_id"])
def test_rebound_database_rejected_on_every_operation(case, field):
    store, batch, _ = start(case)
    with case[1]:
        case[1].execute(f"UPDATE sa_article_review_identity SET {field}=?", ("40000000-0000-4000-8000-000000000004",))
    with pytest.raises(ValueError):
        store.get_unit(batch["batch_id"], "unit-1")
    with pytest.raises(ValueError):
        store.request_cancellation(batch["batch_id"])


@pytest.mark.parametrize("state", ["validated", "needs-evidence", "conflict", "failed", "interrupted"])
def test_completion_states_and_outcomes_remain_distinct(case, state):
    store, batch, manifest = start(case)
    dispatch, sha, _ = result(case, store, batch, manifest, outcome="ambiguous")
    store.record_result(dispatch, result_digest=sha, usage=USAGE, state=state)
    row = store.get_unit(batch["batch_id"], "unit-1")
    assert row["state"] == state and row["outcome"]["outcome"] == "ambiguous"
    assert row["outcome"]["usage"] == USAGE
    assert row["dispatch_id"] == dispatch and row["cancellation_requested"] is False


@pytest.mark.parametrize("usage", [dict(USAGE, input_tokens=True), dict(USAGE, output_tokens=-1),
                                   dict(USAGE, output_tokens=float("nan")), dict(USAGE, provider_cost=5)])
def test_usage_is_closed_and_never_coerced(case, usage):
    store, batch, manifest = start(case)
    dispatch, sha, _ = result(case, store, batch, manifest)
    with pytest.raises(ValueError):
        store.record_result(dispatch, result_digest=sha, usage=usage, state="validated")
    assert store.get_result(dispatch) is None


def test_completed_result_and_dispatch_cannot_be_replaced(case):
    store, batch, manifest = start(case)
    dispatch, sha, record = result(case, store, batch, manifest)
    store.record_result(dispatch, result_digest=sha, usage=USAGE, state="validated")
    replacement = case[2].put_blob(encoded(dict(record, outcome="protected-conflict")))
    for replacement_sha, usage in [(replacement, USAGE), (sha, dict(USAGE, input_tokens=21))]:
        with pytest.raises(ValueError, match="replay"):
            store.record_result(dispatch, result_digest=replacement_sha, usage=usage, state="validated")
    assert store.recover_interrupted(batch["batch_id"], executor_quiesced=True) == 0
    assert store.get_result(dispatch) == record
    with case[1]:
        case[1].execute("UPDATE sa_article_review_units SET state='queued'")
    assert store.claim_dispatch(batch["batch_id"], "unit-1", expected_state="queued") is None
    assert store.get_unit(batch["batch_id"], "unit-1")["dispatch_id"] == dispatch


def test_release_only_last_reference_sets_eligibility_without_deleting(case):
    store, batch, manifest = start(case)
    sha = manifest["units"][0]["dependencies"][0]["digest"]
    conn = case[1]
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        store.release(conn, owner_type="unit", owner_id=api().unit_owner_id(batch["batch_id"], "unit-1"), now=AT)
    assert conn.execute("SELECT expires_at FROM sa_article_review_objects WHERE digest=?", (sha,)).fetchone()[0] is None
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        store.release(conn, owner_type="batch", owner_id=batch["batch_id"], now=AT)
    assert conn.execute("SELECT expires_at FROM sa_article_review_objects WHERE digest=?", (sha,)).fetchone()[0] == "2026-11-18T00:00:00+00:00"
    assert case[2].read_blob(sha).startswith(b"Complete retained body")


@pytest.mark.parametrize("damage", ["incomplete-pins", "missing-blob", "publication-rollback", "cache-collision"])
def test_dossier_publication_is_atomic_and_immutable(case, monkeypatch, damage):
    store, _, manifest = start(case)
    unit = manifest["units"][0]
    output = obj(case[2], b'{"dossier":"frozen"}', "output")
    dossier = dict(schema_version=1, **IDENTITY, article_id="a000", source_version_sha256="b" * 64,
                   output_sha256=output["digest"], dependencies=[unit["input"], *unit["dependencies"]],
                   provenance=PROVENANCE, usage=USAGE)
    pins = tuple(r["digest"] for r in dossier["dependencies"])
    key = "d" * 64
    if damage == "incomplete-pins":
        pins = pins[:1]
    elif damage == "missing-blob":
        dossier["output_sha256"] = "e" * 64
    elif damage == "publication-rollback":
        original = store.pin
        def fail(conn, **kwargs):
            original(conn, **kwargs)
            raise ValueError("injected pin failure")
        monkeypatch.setattr(store, "pin", fail)
    else:
        store.save_dossier(key, dossier, pins=pins, now=AT)
        dossier = dict(dossier, source_version_sha256="c" * 64)
    with pytest.raises((ValueError, FileNotFoundError)):
        store.save_dossier(key, dossier, pins=pins, now=AT)
    if damage == "cache-collision":
        assert store.get_dossier(key)["source_version_sha256"] == "b" * 64
    else:
        assert store.get_dossier(key) is None
        assert not refs(case[1], "dossier", key)


@pytest.mark.parametrize("history_size", [0, 1000])
def test_owner_writer_work_is_history_independent(case, monkeypatch, history_size):
    module = api()
    conn = case[1]
    # Structural journal history only; no historical inputs are read or dispatched.
    conn.execute("INSERT INTO sa_article_review_batches "
                 "(batch_id,request_id,authorization_json,manifest_sha256,state,created_at) "
                 "VALUES ('0-history','history','{}',?,'completed',?)", ("a" * 64, AT.isoformat()))
    conn.executemany("INSERT INTO sa_article_review_units "
                     "(batch_id,unit_id,input_sha256,stage,state) VALUES ('0-history',?,?,'comparison','queued')",
                     ((f"history-{i}", "b" * 64) for i in range(history_size)))
    conn.commit()
    store = module.ReviewStore(case[0], case[2])
    original_connection = store._connection
    original_hash = module.unit_owner_id
    writing = False
    calls = 0

    @contextmanager
    def connection(*, write=False, initial=False):
        nonlocal writing
        with original_connection(write=write, initial=initial) as db:
            writing = write
            try:
                yield db
            finally:
                writing = False

    def counted_hash(*args):
        nonlocal calls
        if writing:
            calls += 1
        return original_hash(*args)

    monkeypatch.setattr(store, "_connection", connection)
    monkeypatch.setattr(module, "unit_owner_id", counted_hash)
    manifest = inputs(case[2])
    manifest["units"].append(dict(manifest["units"][0], unit_id="unit-2"))
    batch = store.create_batch(request_id="new-batch", manifest=manifest, authorization=auth(manifest))
    assert calls <= 8, f"create_batch hashed {calls} owners under writer lock for history={history_size}"
    owner = store.prepare_unit_owner(batch["batch_id"], "unit-1")
    assert owner == original_hash(batch["batch_id"], "unit-1")
    sha = manifest["units"][0]["input"]["digest"]
    calls = 0
    with store._connection(write=True) as db:
        store.pin(db, owner_type="unit", owner_id=owner, digests=(sha,))
        store.release(db, owner_type="unit", owner_id=owner, now=AT)
    assert calls <= 2, f"pin/release hashed {calls} historical owners under writer lock"


def test_unit_owner_hint_is_not_authority_and_preserves_caller_transaction(case):
    store, batch, _ = start(case)
    reopened = api().ReviewStore(case[0], case[2])
    owner = api().unit_owner_id(batch["batch_id"], "unit-1")
    conn = case[1]
    conn.execute("BEGIN IMMEDIATE")
    with pytest.raises(ValueError, match="not_prepared"):
        reopened.pin(conn, owner_type="unit", owner_id=owner, digests=())
    with pytest.raises(ValueError, match="not_prepared"):
        reopened.release(conn, owner_type="unit", owner_id=owner, now=AT)
    assert conn.in_transaction
    conn.rollback()
    assert reopened.prepare_unit_owner(batch["batch_id"], "unit-1") == owner
    absent = reopened.prepare_unit_owner(batch["batch_id"], "absent")
    conn.execute("BEGIN IMMEDIATE")
    reopened.pin(conn, owner_type="unit", owner_id=owner, digests=())
    with pytest.raises(ValueError, match="owner_missing"):
        reopened.pin(conn, owner_type="unit", owner_id=absent, digests=())
    assert conn.in_transaction
    conn.execute("DELETE FROM sa_article_review_refs WHERE owner_type='unit' AND owner_id=?", (owner,))
    conn.execute("DELETE FROM sa_article_review_units WHERE batch_id=? AND unit_id='unit-1'", (batch["batch_id"],))
    with pytest.raises(ValueError, match="owner_missing"):
        reopened.release(conn, owner_type="unit", owner_id=owner, now=AT)
    assert conn.in_transaction
    conn.rollback()
    assert store.get_unit(batch["batch_id"], "unit-1")["state"] == "queued"


def test_unit_owner_hint_is_bounded_and_eviction_never_scans(case, monkeypatch):
    module = api()
    store, batch, _ = start(case)
    reopened = module.ReviewStore(case[0], case[2])
    monkeypatch.setattr(module, "_MAX_UNIT_OWNERS", 2, raising=False)
    owner = reopened.prepare_unit_owner(batch["batch_id"], "unit-1")
    reopened.prepare_unit_owner("other-batch", "other-1")
    reopened.prepare_unit_owner("other-batch", "other-2")
    conn = case[1]
    conn.execute("BEGIN IMMEDIATE")
    with pytest.raises(ValueError, match="not_prepared"):
        reopened.pin(conn, owner_type="unit", owner_id=owner, digests=())
    assert conn.in_transaction
    conn.rollback()
    reopened.prepare_unit_owner(batch["batch_id"], "unit-1")
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        reopened.pin(conn, owner_type="unit", owner_id=owner, digests=())


def test_unit_owner_hint_rejects_collisions_and_invalid_ids(case, monkeypatch):
    module = api()
    store = module.ReviewStore(case[0], case[2])
    for batch, unit in [("../bad", "unit"), ("batch", "../bad"), ("", "unit")]:
        with pytest.raises(ValueError):
            store.prepare_unit_owner(batch, unit)
    expected = hashlib.sha256(encoded(["sa-review-unit-owner-v1", "batch", "unit"])).hexdigest()
    assert store.prepare_unit_owner("batch", "unit") == expected
    assert store.prepare_unit_owner("batch", "unit") == expected
    monkeypatch.setattr(module, "unit_owner_id", lambda *_: expected)
    with pytest.raises(ValueError, match="collision"):
        store.prepare_unit_owner("different-batch", "unit")


def test_internal_unit_owner_preparation_precedes_writer_transactions(case, monkeypatch):
    store = api().ReviewStore(case[0], case[2])
    prepare = getattr(store, "prepare_unit_owner", None)
    assert prepare is not None, "missing bounded owner preparation contract"
    calls = []
    def before_writer(batch_id, unit_id):
        other = sqlite3.connect(case[0], timeout=0)
        try:
            other.execute("BEGIN IMMEDIATE")
            other.rollback()
        finally:
            other.close()
        calls.append((batch_id, unit_id))
        return prepare(batch_id, unit_id)
    monkeypatch.setattr(store, "prepare_unit_owner", before_writer)
    manifest = inputs(case[2])
    batch = store.create_batch(request_id="request-1", manifest=manifest, authorization=auth(manifest))
    assert (batch["batch_id"], "unit-1") in calls
    calls.clear()
    dispatch, sha, _ = result(case, store, batch, manifest)
    calls.clear()
    store.record_result(dispatch, result_digest=sha, usage=USAGE, state="validated")
    assert calls == [(batch["batch_id"], "unit-1")]


@pytest.mark.parametrize("shared", [False, True])
@pytest.mark.parametrize("rollback", [False, True])
def test_release_invalidates_only_relevant_local_preparations(case, shared, rollback):
    store, batch, _ = start(case)
    owner = store.prepare_unit_owner(batch["batch_id"], "unit-1")
    item = obj(case[2], b"released evidence", "body")
    unrelated = obj(case[2], b"independent prepared evidence", "body")
    store.prepare_objects((item, unrelated))
    conn = case[1]
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        store.pin(conn, owner_type="batch", owner_id=batch["batch_id"], digests=(item["digest"],))
        if shared:
            store.pin(conn, owner_type="unit", owner_id=owner, digests=(item["digest"],))
    conn.execute("BEGIN IMMEDIATE")
    store.release(conn, owner_type="batch", owner_id=batch["batch_id"], now=AT)
    with pytest.raises(ValueError, match="not_prepared"):
        store.pin(conn, owner_type="batch", owner_id=batch["batch_id"], digests=(item["digest"],))
    assert conn.in_transaction
    store.pin(conn, owner_type="unit", owner_id=owner, digests=(unrelated["digest"],))
    if rollback:
        conn.rollback()
    else:
        conn.commit()
    assert (item["digest"] in refs(conn, "batch", batch["batch_id"])) == rollback
    if shared:
        assert item["digest"] in refs(conn, "unit", owner)
    conn.execute("BEGIN IMMEDIATE")
    with pytest.raises(ValueError, match="not_prepared"):
        store.pin(conn, owner_type="batch", owner_id=batch["batch_id"], digests=(item["digest"],))
    conn.rollback()
    store.prepare_objects((item,))
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        store.pin(conn, owner_type="batch", owner_id=batch["batch_id"], digests=(item["digest"],))
    assert item["digest"] in refs(conn, "batch", batch["batch_id"])


@pytest.mark.parametrize("state", ["missing", "expired", "sealed"])
def test_pin_fences_other_instance_object_state_without_repair(case, monkeypatch, state):
    store, batch, _ = start(case)
    item = obj(case[2], b"bytes remain present; fixture changes journal state only", "body")
    store.prepare_objects((item,))
    conn = case[1]
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        store.pin(conn, owner_type="batch", owner_id=batch["batch_id"], digests=(item["digest"],))
    other = api().ReviewStore(case[0], case[2])
    with other._connection(write=True) as db:
        other.release(db, owner_type="batch", owner_id=batch["batch_id"], now=AT)
        db.execute("UPDATE sa_article_review_objects SET state=? WHERE digest=?", (state, item["digest"]))
    before = tuple(conn.execute("SELECT state,expires_at FROM sa_article_review_objects WHERE digest=?", (item["digest"],)).fetchone())

    def no_io(*args, **kwargs):
        pytest.fail("pin attempted filesystem repair under caller writer lock")

    with monkeypatch.context() as patch:
        patch.setattr(case[2], "read_blob", no_io)
        patch.setattr(case[2], "put_blob", no_io)
        conn.execute("BEGIN IMMEDIATE")
        if state == "sealed":
            store.pin(conn, owner_type="batch", owner_id=batch["batch_id"], digests=(item["digest"],))
        else:
            with pytest.raises(ValueError, match="object_state"):
                store.pin(conn, owner_type="batch", owner_id=batch["batch_id"], digests=(item["digest"],))
        assert conn.in_transaction
        conn.commit()
    after = tuple(conn.execute("SELECT state,expires_at FROM sa_article_review_objects WHERE digest=?", (item["digest"],)).fetchone())
    if state == "sealed":
        assert after == ("sealed", None)
        assert item["digest"] in refs(conn, "batch", batch["batch_id"])
    else:
        assert after == before
        assert item["digest"] not in refs(conn, "batch", batch["batch_id"])
        # Re-reading existing bytes is not permission to revive a tombstoned row.
        store.prepare_objects((item,))
        conn.execute("BEGIN IMMEDIATE")
        with pytest.raises(ValueError, match="object_state"):
            store.pin(conn, owner_type="batch", owner_id=batch["batch_id"], digests=(item["digest"],))
        conn.rollback()


def test_pin_state_fence_validates_whole_set_before_any_writes(case):
    store, batch, _ = start(case)
    stale = obj(case[2], b"expired preparation", "body")
    fresh = obj(case[2], b"fresh unregistered preparation", "body")
    store.prepare_objects((stale, fresh))
    conn = case[1]
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        store.pin(conn, owner_type="batch", owner_id=batch["batch_id"], digests=(stale["digest"],))
        conn.execute("UPDATE sa_article_review_objects SET state='expired' WHERE digest=?", (stale["digest"],))
    before = list(conn.iterdump())
    conn.execute("BEGIN IMMEDIATE")
    with pytest.raises(ValueError, match="object_state"):
        store.pin(conn, owner_type="batch", owner_id=batch["batch_id"], digests=(fresh["digest"], stale["digest"]))
    assert conn.in_transaction
    conn.commit()
    assert list(conn.iterdump()) == before
