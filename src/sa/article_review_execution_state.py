"""One current execution head, small audit deltas and indexed recovery work.

Only the explicitly deployed v14 owner uses these tables. Retained v13 states
remain readable. Audit rows describe transitions, not repeated batch snapshots.
"""

from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import json


STATE_BYTES = 16 * 1024 * 1024
RECENT_COMMANDS = 32
CALL_STATE_BYTES = 4096
STAGE_STATE_BYTES = 64 * 1024
BASE_STATE_BYTES = 128 * 1024
_OWNER = ContextVar("sa_review_run_owner", default=None)
TABLES = {
    "sa_article_review_execution_heads": """CREATE TABLE sa_article_review_execution_heads (
        batch_id TEXT PRIMARY KEY REFERENCES sa_article_review_batches(batch_id) ON DELETE RESTRICT,
        checkpoint_id TEXT NOT NULL UNIQUE REFERENCES sa_article_review_checkpoints(checkpoint_id) ON DELETE RESTRICT,
        revision INTEGER NOT NULL, generation INTEGER NOT NULL, run_token TEXT,
        running INTEGER NOT NULL CHECK(running IN (0,1)), state TEXT NOT NULL,
        state_sha256 TEXT NOT NULL, chain_sha256 TEXT NOT NULL, updated_at TEXT NOT NULL)""",
    "sa_article_review_execution_deltas": """CREATE TABLE sa_article_review_execution_deltas (
        batch_id TEXT NOT NULL REFERENCES sa_article_review_batches(batch_id) ON DELETE RESTRICT,
        revision INTEGER NOT NULL, before_sha256 TEXT NOT NULL, after_sha256 TEXT NOT NULL,
        delta_json TEXT NOT NULL CHECK(json_valid(delta_json)), previous_sha256 TEXT NOT NULL,
        chain_sha256 TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY(batch_id,revision))""",
    "sa_article_review_execution_commands": """CREATE TABLE sa_article_review_execution_commands (
        batch_id TEXT NOT NULL REFERENCES sa_article_review_batches(batch_id) ON DELETE RESTRICT,
        request_id TEXT NOT NULL, payload_json TEXT NOT NULL CHECK(json_valid(payload_json)),
        created_at TEXT NOT NULL, PRIMARY KEY(batch_id,request_id))""",
    "sa_article_review_execution_children": """CREATE TABLE sa_article_review_execution_children (
        batch_id TEXT NOT NULL REFERENCES sa_article_review_batches(batch_id) ON DELETE RESTRICT,
        child_id TEXT NOT NULL UNIQUE REFERENCES sa_article_review_batches(batch_id) ON DELETE RESTRICT,
        stage_key TEXT NOT NULL, PRIMARY KEY(batch_id,child_id))""",
    "sa_article_review_transport_cleanup": """CREATE TABLE sa_article_review_transport_cleanup (
        journal_id TEXT PRIMARY KEY, batch_id TEXT NOT NULL REFERENCES sa_article_review_batches(batch_id) ON DELETE RESTRICT,
        stage_key TEXT NOT NULL, head_sha256 TEXT NOT NULL, status TEXT NOT NULL,
        warning_code TEXT, updated_at TEXT NOT NULL)""",
}
INDEXES = {
    "idx_sa_review_execution_running": "CREATE INDEX idx_sa_review_execution_running ON sa_article_review_execution_heads(running,batch_id)",
    "idx_sa_review_cleanup_batch": "CREATE INDEX idx_sa_review_cleanup_batch ON sa_article_review_transport_cleanup(batch_id,journal_id)",
}
DDL = {**TABLES, **INDEXES}
# The SQLite backup seals all history bytes. Closure/retention authority needs
# current heads, child ownership and unfinished cleanup, not replayed audit rows.
INVENTORY_TABLES = ("sa_article_review_execution_heads", "sa_article_review_execution_children",
                    "sa_article_review_transport_cleanup")


def installed(conn):
    return conn.execute("PRAGMA user_version").fetchone()[0] == 14


def install(conn):
    if not conn.in_transaction:
        raise ValueError("review_execution_transaction_required")
    for sql in TABLES.values():
        conn.execute(sql)
    for sql in INDEXES.values():
        conn.execute(sql)


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(value):
    return hashlib.sha256(value).hexdigest()


class ExecutionStateCapacityError(ValueError):
    def __init__(self, stages, max_calls=None):
        super().__init__("review_execution_state_capacity")
        available = STATE_BYTES - BASE_STATE_BYTES
        maximum = (available // (STAGE_STATE_BYTES + 3 * CALL_STATE_BYTES) if max_calls is None
                   else max(0, (available - max_calls * CALL_STATE_BYTES) // STAGE_STATE_BYTES))
        self.capacity = dict(stages=stages, maximum_stages=maximum, limit_bytes=STATE_BYTES)


def state_forecast(stages, max_calls=None):
    # Includes three content rounds, 16 transport retries, bounded diagnostics,
    # receipt references and reservations. Article/answer bodies are blob refs.
    calls = stages * 3 if max_calls is None else max_calls
    if type(stages) is not int or stages < 0 or type(calls) is not int or calls < 0:
        raise ValueError("review_execution_state_capacity")
    result = BASE_STATE_BYTES + stages * STAGE_STATE_BYTES + calls * CALL_STATE_BYTES
    if result > STATE_BYTES:
        raise ExecutionStateCapacityError(stages, max_calls)
    return result


@contextmanager
def run_owner(db_path, batch_id, run_token):
    token = _OWNER.set((str(db_path), batch_id, run_token))
    try:
        yield
    finally:
        _OWNER.reset(token)


def check_owner(conn, db_path):
    owner = _OWNER.get()
    if owner is None or owner[0] != str(db_path):
        return
    if not installed(conn):
        raise ValueError("review_execution_schema_required")
    row = conn.execute("SELECT run_token,running FROM sa_article_review_execution_heads WHERE batch_id=?",
                       (owner[1],)).fetchone()
    if row is None or (row[0], row[1]) != (owner[2], 1):
        raise ValueError("review_execution_generation_changed")


def uncertain_dispatches(state):
    """Current stages to reconcile or acknowledge on resume, not historical unknown calls."""
    return [step for step in state["steps"].values() if step["state"] in {"dispatching", "interrupted"}]


def latest(conn, batch_id):
    if installed(conn):
        row = conn.execute("SELECT c.state_json,c.sealed_at FROM sa_article_review_execution_heads h "
            "JOIN sa_article_review_checkpoints c ON c.checkpoint_id=h.checkpoint_id WHERE h.batch_id=?",
            (batch_id,)).fetchone()
        if row is not None:
            return row
    return conn.execute("SELECT state_json,sealed_at FROM sa_article_review_checkpoints WHERE checkpoint_id LIKE ? "
                        "ORDER BY checkpoint_id DESC LIMIT 1", ("exec-" + batch_id + "-%",)).fetchone()


def current_rows(conn):
    if installed(conn):
        return conn.execute("SELECT c.checkpoint_id,c.state_json,c.sealed_at FROM sa_article_review_execution_heads h "
            "JOIN sa_article_review_checkpoints c ON c.checkpoint_id=h.checkpoint_id ORDER BY h.batch_id")
    # SQL selects the last legacy revision before any JSON is decoded.
    return conn.execute("SELECT c.checkpoint_id,c.state_json,c.sealed_at FROM sa_article_review_checkpoints c "
        "JOIN (SELECT MAX(checkpoint_id) AS id FROM sa_article_review_checkpoints WHERE checkpoint_id LIKE 'exec-%' "
        "GROUP BY substr(checkpoint_id,6,length(checkpoint_id)-14)) h ON h.id=c.checkpoint_id")


def recovery_batches(conn):
    if installed(conn):
        return [r[0] for r in conn.execute("SELECT batch_id FROM sa_article_review_execution_heads WHERE running=1 "
            "UNION SELECT batch_id FROM sa_article_review_transport_cleanup ORDER BY batch_id")]
    return [r[0][5:-9] for r in current_rows(conn)]


def command_payload(conn, batch_id, request_id, state=None):
    if installed(conn):
        row = conn.execute("SELECT payload_json FROM sa_article_review_execution_commands WHERE batch_id=? AND request_id=?",
                           (batch_id, request_id)).fetchone()
        if row is not None:
            return json.loads(row[0])
    return (state or {}).get("requests", {}).get(request_id)


def _delta(before, after, path=()):
    if type(before) is list and type(after) is list and len(after) >= len(before) and after[:len(before)] == before:
        return [["append", list(path), after[len(before):]]] if len(after) > len(before) else []
    if type(before) is dict and type(after) is dict:
        result = []
        for key in sorted(before.keys() | after.keys()):
            if key not in after:
                result.append(["remove", [*path, key]])
            elif key not in before:
                result.append(["set", [*path, key], after[key]])
            elif before[key] != after[key]:
                result.extend(_delta(before[key], after[key], (*path, key)))
        return result
    return [["set", list(path), after]] if before != after else []


def compact(conn, batch_id, state, before, now):
    for rid, payload in state["requests"].items():
        previous = command_payload(conn, batch_id, rid)
        if previous is not None and previous != payload:
            raise ValueError("review_request_replay_conflict")
        conn.execute("INSERT OR IGNORE INTO sa_article_review_execution_commands VALUES(?,?,?,?)",
                     (batch_id, rid, encoded(payload).decode(), now))
    state["requests"] = dict(list(state["requests"].items())[-RECENT_COMMANDS:])
    for key, step in state["steps"].items():
        previous = before.get("steps", {}).get(key, {})
        old_children = {previous.get("batch_id"), *previous.get("attempts", ())}
        for child in (step.get("batch_id"), *step.get("attempts", ())):
            if child and child not in old_children:
                conn.execute("INSERT OR IGNORE INTO sa_article_review_execution_children "
                    "SELECT ?,batch_id,? FROM sa_article_review_batches WHERE batch_id=?", (batch_id, key, child))
    keep = {step.get("batch_id") for step in state["steps"].values()}
    discarded = {bid for bid, entry in state.get("token_reservations", {}).items()
                 if bid not in keep and entry.get("transport_rejected") and entry.get("batch_charge_refunded")}
    for bid in discarded:
        del state["token_reservations"][bid]
    for step in state["steps"].values():
        if "attempts" in step:
            step["attempts"] = [bid for bid in step["attempts"] if bid not in discarded]


def write(conn, store, batch_id, manifest, state, stored_state, before_json, now, *, reuse_manifest=False):
    data = encoded(stored_state)
    if len(data) > STATE_BYTES:
        raise ValueError("review_record_too_large")
    before = json.loads(before_json) if before_json else {}
    prior = conn.execute("SELECT chain_sha256 FROM sa_article_review_execution_heads WHERE batch_id=?", (batch_id,)).fetchone()
    cid = "exec-" + batch_id + "-99999999"
    if reuse_manifest:
        retained = conn.execute("SELECT 1 FROM sa_article_review_refs r "
            "JOIN sa_article_review_objects o ON o.digest=r.digest "
            "WHERE r.owner_type='checkpoint' AND r.owner_id=? AND r.digest=? "
            "AND o.kind='manifest' AND o.state IN ('retained','sealed')", (cid, manifest)).fetchone()
        if prior is None or retained is None:
            raise ValueError("review_checkpoint_manifest_unavailable")
    previous = prior[0] if prior else "0" * 64
    delta = encoded(_delta(before, stored_state)).decode()
    old_hash, new_hash = digest(encoded(before)), digest(data)
    chain = digest(encoded([batch_id, state["revision"], previous, old_hash, new_hash, delta, now]))
    conn.execute("INSERT INTO sa_article_review_execution_deltas VALUES(?,?,?,?,?,?,?,?)",
        (batch_id, state["revision"], old_hash, new_hash, delta, previous, chain, now))
    conn.execute("INSERT INTO sa_article_review_checkpoints VALUES(?,?,?,?,?,?) ON CONFLICT(checkpoint_id) "
        "DO UPDATE SET state_json=excluded.state_json,sealed_at=excluded.sealed_at", (
            cid, store.identity.profile_id, store.identity.source_store_id, manifest, data.decode(), now))
    # Pin while this transaction still owns the previous running generation.
    # A finishing transition closes that generation below, atomically with its pins.
    if not reuse_manifest:
        store.pin(conn, owner_type="checkpoint", owner_id=cid, digests=(manifest,))
    conn.execute("INSERT INTO sa_article_review_execution_heads VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(batch_id) "
        "DO UPDATE SET revision=excluded.revision,generation=excluded.generation,run_token=excluded.run_token,"
        "running=excluded.running,state=excluded.state,state_sha256=excluded.state_sha256,"
        "chain_sha256=excluded.chain_sha256,updated_at=excluded.updated_at", (
            batch_id, cid, state["revision"], state.get("generation", 0), state.get("run_token"),
            int(state["running"]), state["state"], new_hash, chain, now))


def queue_cleanup(conn, *, batch_id, stage_key, descriptor, head, now):
    if installed(conn):
        conn.execute("INSERT INTO sa_article_review_transport_cleanup VALUES(?,?,?,?,?,NULL,?) "
            "ON CONFLICT(journal_id) DO UPDATE SET head_sha256=excluded.head_sha256,status=excluded.status,"
            "updated_at=excluded.updated_at", (descriptor["journal_id"], batch_id, stage_key, head, descriptor["status"], now))
