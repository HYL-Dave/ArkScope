"""Current-head and recovery costs on synthetic real owners, never providers."""

import json

import pytest

from src.sa import article_review_execution_state as state_store
from src.sa.article_review_executor import _change, execution_state
from src.sa.article_review_retention import _executions
from tests.test_sa_article_review_executor import setup, batch_case, private_config
from tests.test_sa_article_review_store import AT


def test_changes_keep_one_head_and_small_linear_deltas(batch_case):
    _, _, bid = setup(batch_case)
    store = batch_case[1]
    def seed(value, conn):
        value["steps"] = {"dossier:" + str(i): dict(state="queued", title="synthetic " * 20) for i in range(200)}
    _change(store, bid, AT, seed)
    for index in range(200):
        _change(store, bid, AT, lambda value, conn: value["steps"]["dossier:" + str(index)].update(state="validated"))
    with store._connection() as conn:
        assert conn.execute("SELECT count(*) FROM sa_article_review_checkpoints WHERE checkpoint_id LIKE 'exec-%'").fetchone()[0] == 1
        size, count = conn.execute("SELECT sum(length(delta_json)),count(*) FROM sa_article_review_execution_deltas").fetchone()
        head = conn.execute("SELECT length(state_json) FROM sa_article_review_checkpoints WHERE checkpoint_id LIKE 'exec-%'").fetchone()[0]
        assert count == 201 and size < head * 3
        assert list(_executions(conn)) == [bid]
        assert state_store.recovery_batches(conn) == []


def test_small_audit_deltas_reconstruct_the_exact_current_head(batch_case):
    _, _, bid = setup(batch_case)
    store = batch_case[1]
    _change(store, bid, AT, lambda value, conn: value["steps"].update({"synthetic": {"state": "queued"}}))
    _change(store, bid, AT, lambda value, conn: value["steps"]["synthetic"].update(state="validated"))
    _change(store, bid, AT, lambda value, conn: value["steps"].pop("synthetic"))
    value, previous = {}, "0" * 64
    with store._connection() as conn:
        for row in conn.execute("SELECT * FROM sa_article_review_execution_deltas WHERE batch_id=? ORDER BY revision", (bid,)):
            assert row["before_sha256"] == state_store.digest(state_store.encoded(value))
            assert row["previous_sha256"] == previous
            for operation, path, *tail in json.loads(row["delta_json"]):
                if not path:
                    assert operation == "set"
                    value = tail[0]
                    continue
                parent = value
                for key in path[:-1]:
                    parent = parent[key]
                if operation == "remove":
                    del parent[path[-1]]
                elif operation == "append":
                    parent[path[-1]].extend(tail[0])
                else:
                    assert operation == "set"
                    parent[path[-1]] = tail[0]
            assert row["after_sha256"] == state_store.digest(state_store.encoded(value))
            previous = state_store.digest(state_store.encoded([bid, row["revision"], previous,
                row["before_sha256"], row["after_sha256"], row["delta_json"], row["created_at"]]))
            assert row["chain_sha256"] == previous
        head = conn.execute("SELECT state_json FROM sa_article_review_checkpoints WHERE checkpoint_id LIKE 'exec-%'").fetchone()[0]
        assert state_store.encoded(value).decode() == head


def test_checkpoint_reprepares_manifest_after_cache_eviction(batch_case):
    _, _, bid = setup(batch_case)
    store = batch_case[1]
    _change(store, bid, AT, lambda state, conn: state["errors"].update(before="synthetic"))
    assert execution_state(store, bid) is not None
    with store._metadata_lock:
        store._prepared.clear()
    result = _change(store, bid, AT, lambda state, conn: state["errors"].update(test="synthetic"))
    assert result["errors"] == {"before": "synthetic", "test": "synthetic"}
    assert execution_state(store, bid) == result


def test_state_capacity_is_admitted_before_dispatch():
    assert state_store.state_forecast(200, 600) < state_store.STATE_BYTES
    with pytest.raises(ValueError, match="review_execution_state_capacity"):
        state_store.state_forecast(300, 900)
    with pytest.raises(ValueError, match="review_execution_state_capacity"):
        state_store.state_forecast(2, 1_000_000)


def test_large_manual_retry_authorization_is_refused_before_batch_creation(batch_case):
    from tests.test_sa_article_review_batches import preview, start, policy
    pre = preview(batch_case)
    before = list(batch_case[0].iterdump())
    with pytest.raises(ValueError, match="review_execution_state_capacity"):
        start(batch_case, pre, selected_policy=policy(max_calls=1_000_000))
    assert list(batch_case[0].iterdump()) == before


def test_append_only_audit_lists_store_only_the_new_tail():
    before = {"receipt_refs": [{"receipt_id": str(i)} for i in range(100)]}
    after = {"receipt_refs": [*before["receipt_refs"], {"receipt_id": "new"}]}
    assert state_store._delta(before, after) == [["append", ["receipt_refs"], [{"receipt_id": "new"}]]]


def test_stale_generation_cannot_publish_or_write_owner_records(batch_case):
    _, _, bid = setup(batch_case)
    store = batch_case[1]
    _change(store, bid, AT, lambda value, conn: value.update(running=True, run_token="new", generation=2))
    before = list(batch_case[0].iterdump())
    with state_store.run_owner(store.db_path, bid, "old"):
        with pytest.raises(ValueError, match="review_execution_generation_changed"):
            _change(store, bid, AT, lambda value, conn: value.update(state="completed"))
        with pytest.raises(ValueError, match="review_execution_generation_changed"):
            with store._connection(write=True):
                pytest.fail("stale generation admitted")
    assert list(batch_case[0].iterdump()) == before


def test_many_operator_commands_remain_idempotent_without_growing_head(batch_case):
    _, _, bid = setup(batch_case)
    store = batch_case[1]
    for index in range(100):
        _change(store, bid, AT, lambda value, conn: value["requests"].update({f"command-{index}": ["resume", False]}))
    assert len(execution_state(store, bid)["requests"]) == state_store.RECENT_COMMANDS
    with store._connection() as conn:
        assert state_store.command_payload(conn, bid, "command-0") == ["resume", False]
        assert conn.execute("SELECT count(*) FROM sa_article_review_execution_commands").fetchone()[0] == 100
        rows = conn.execute("SELECT delta_json FROM sa_article_review_execution_deltas ORDER BY revision").fetchall()
        assert all(isinstance(json.loads(row[0]), list) for row in rows)
