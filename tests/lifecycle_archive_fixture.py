"""Replay fixed synthetic receipts, never an old Git version, provider or model."""

import json
from pathlib import Path
import sqlite3

from src.lifecycle_investigation.schema import TABLES, INDEXES, TRIGGERS, schema_digest
from src.lifecycle_investigation.store import InvestigationStore
from src.ticker_identity_transition import TransitionOptions
from tests.test_security_lifecycle_terminal_workflow import setup_workflow

_FIXTURES = Path(__file__).parent / "fixtures" / "lifecycle_archive"


def seed_completed_manual_run(conn, case_id, *, at):
    with conn:
        conn.execute(
            "INSERT INTO security_lifecycle_investigation_runs "
            "(run_id,case_id,trigger,adapter,status,query_plan_json,query_count,"
            "result_count,fetch_count,usage_json,started_at,finished_at,created_at) "
            "VALUES (?,?,'attended_user','manual','succeeded','[]',0,0,0,'{}',?,?,?)",
            ("fixture-run", case_id, at, at, at),
        )
    return "fixture-run"


def seed_empty_journal(conn, *, at):
    for sql in (*TABLES.values(), *INDEXES.values(), *TRIGGERS.values()):
        conn.execute(sql)
    conn.execute("INSERT INTO lifecycle_investigation_installation VALUES(1,2,?,?)", (schema_digest(), at))


def archived_decision(tmp_path, variant="openai_key"):
    rows = json.loads((_FIXTURES / "openai_key.json").read_text())
    if variant != "openai_key":
        overrides = json.loads((_FIXTURES / f"{variant}.json").read_text())
        for table, delta in overrides.items():
            if "rows" in delta:
                rows[table] = delta["rows"]
            else:
                for row, col, value in delta["cells"]:
                    rows[table][row][col] = value
    c = setup_workflow(tmp_path, assess=False, event_available=False)
    # Recreate only the disposable profile. Insert the recorded rows before
    # installing immutable triggers; verify the finished foreign-key graph.
    with sqlite3.connect(c["profile"]) as dest, sqlite3.connect(":memory:") as seed:
        definitions = dest.execute("SELECT type,name,sql FROM sqlite_schema WHERE sql IS NOT NULL "
                                   "AND name NOT LIKE 'sqlite_%' ORDER BY rowid").fetchall()
        for kind, name, sql in definitions:
            if kind == "table":
                seed.execute(sql)
                if name not in rows:
                    rows[name] = dest.execute(f'SELECT * FROM "{name}"').fetchall()
        for sql in TABLES.values():
            seed.execute(sql)
        for name, items in rows.items():
            if items:
                params = ",".join("?" for _ in items[0])
                seed.executemany(f'INSERT INTO "{name}" VALUES ({params})', items)
        for sql in [s for k, _, s in definitions if k != "table"] + list(INDEXES.values()) + list(TRIGGERS.values()):
            seed.execute(sql)
        assert not seed.execute("PRAGMA foreign_key_check").fetchall()
        seed.commit()
        seed.backup(dest)
        run, = dest.execute("SELECT run_id FROM lifecycle_investigation_jobs").fetchone()
        tid, raw = dest.execute("SELECT transition_id,approved_preview_json FROM ticker_identity_transitions").fetchone()
    packet = json.loads(raw)["review_confirmation"]["packet"]
    c["now"][0] = "2026-09-08T01:00:00Z"
    return dict(c, run_id=run, investigation=InvestigationStore(c["profile"]), transition_id=tid,
                packet=packet, options=TransitionOptions(**packet["options"]), case_id=packet["case_id"])
