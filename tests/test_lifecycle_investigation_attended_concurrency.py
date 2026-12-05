"""Current source validation must preserve writer availability and approval binding."""

from contextlib import contextmanager
import sqlite3

import pytest

from src.lifecycle_investigation import adoption, review, store as journal
from src.lifecycle_journal_codec import canonical_json, digest_json
from tests.lifecycle_archive_fixture import archived_decision
from tests.test_ticker_identity_history import damage_saved_rows


def observe_source_work(monkeypatch, callback, *, phase="decode"):
    if phase == "decode":
        original = journal._decoded
        def decode(raw, digest):
            value = original(raw, digest)
            if isinstance(value, dict) and "text" in value and "text_sha256" in value:
                callback()
            return value
        monkeypatch.setattr(journal, "_decoded", decode)
    else:
        original = adoption.validate_finding
        def validate(*args, **kwargs):
            callback()
            return original(*args, **kwargs)
        monkeypatch.setattr(adoption, "validate_finding", validate)


@pytest.mark.parametrize("phase", ["decode", "finding"])
@pytest.mark.parametrize("command", ["execute", "generic_prepare", "generic_confirm"])
@pytest.mark.parametrize("journal_mode", ["DELETE", "WAL"])
def test_current_source_validation_leaves_profile_writers_available(tmp_path, monkeypatch, command, phase, journal_mode):
    c = archived_decision(tmp_path, "scheduled")
    with sqlite3.connect(c["profile"]) as conn:
        assert conn.execute(f"PRAGMA journal_mode={journal_mode}").fetchone()[0] == journal_mode.lower()
        conn.execute("CREATE TABLE test_writer_progress (value INTEGER)")
        conn.execute("INSERT INTO test_writer_progress VALUES (0)")
    packet = c["packet"]
    with sqlite3.connect(c["profile"]) as conn:
        preview = conn.execute("SELECT approved_preview_sha256 FROM ticker_identity_transitions").fetchone()[0]
    observations = []
    def other_writer():
        with sqlite3.connect(c["profile"], timeout=0) as other:
            other.execute("UPDATE test_writer_progress SET value=value+1")
        observations.append("committed")
    observe_source_work(monkeypatch, other_writer, phase=phase)
    if command == "execute":
        c["now"][0] = "2026-09-09T15:00:00Z"
        assert c["service"].execute_transition(c["transition_id"], preview_sha256=preview,
            before_write=lambda: None)["status"] == "applied"
    elif command == "generic_prepare":
        current = c["service"].prepare_review(packet["case_id"], assessment_id=packet["assessment_id"], options=c["options"])
        assert current["packet_sha256"] == packet["packet_sha256"]
    else:
        current = c["service"].confirm_review(packet["case_id"], assessment_id=packet["assessment_id"],
            packet_sha256=packet["packet_sha256"], action=packet["action"], options=c["options"], before_write=lambda: None)
        assert current["status"] == "scheduled"
    assert observations == ["committed"]
    with sqlite3.connect(c["profile"]) as conn:
        assert conn.execute("SELECT value FROM test_writer_progress").fetchone()[0] == 1
    assert "LIVE" in c["sources"]()


@pytest.mark.parametrize("change", ["source_added", "cancellation_after_trigger_bypass", "result_rewritten", "schema_generation", "model_request_added", "call_added"])
def test_current_validated_read_rechecks_its_binding_inside_the_transaction(tmp_path, change):
    c = archived_decision(tmp_path, "scheduled")
    read = adoption.validated_read(c["profile"], c["run_id"])
    with sqlite3.connect(c["profile"]) as conn:
        if change == "source_added":
            material = next(iter(c["investigation"].read(c["run_id"])["sources"].values()))
            conn.execute("INSERT INTO lifecycle_investigation_sources VALUES (?,?,?,?)",
                (c["run_id"], "source-2", canonical_json(material), digest_json(material)))
        elif change == "cancellation_after_trigger_bypass":
            damage_saved_rows(conn, "lifecycle_investigation_jobs",
                "UPDATE lifecycle_investigation_jobs SET cancel_requested_at=?", (c["now"][0],))
        elif change == "model_request_added":
            ordinal = conn.execute("SELECT MAX(ordinal)+1 FROM lifecycle_investigation_steps").fetchone()[0]
            material = {"call_id": "unbound", "phase": "analysis", "supplied_passages": []}
            conn.execute("INSERT INTO lifecycle_investigation_steps VALUES (?,?,?,?,?,?)",
                (c["run_id"], ordinal, "model_request", canonical_json(material), digest_json(material), c["now"][0]))
        elif change == "call_added":
            conn.execute("INSERT INTO lifecycle_investigation_calls (run_id,call_id) VALUES (?,?)", (c["run_id"], "unbound"))
        elif change == "result_rewritten":
            damage_saved_rows(conn, "lifecycle_investigation_results", "UPDATE lifecycle_investigation_results SET payload_sha256=?", ("0" * 64,))
        else:
            conn.execute("CREATE TABLE unrelated_schema_change (value TEXT)")
    with c["investigation"].connection() as conn:
        with pytest.raises(ValueError, match="^investigation_integrity$"):
            adoption.read_on_connection(conn, c["run_id"], validated=read)
        assert conn.in_transaction
    assert "OLD" in c["sources"]()


@pytest.mark.parametrize("when", ["during_validation", "after_validation"])
def test_current_source_rewrite_with_unchanged_digest_invalidates_verified_read(tmp_path, monkeypatch, when):
    c = archived_decision(tmp_path, "scheduled")
    changed = []
    def rewrite():
        with sqlite3.connect(c["profile"]) as conn:
            damage_saved_rows(conn, "lifecycle_investigation_sources",
                "UPDATE lifecycle_investigation_sources SET payload_json='{}'")
        changed.append(True)
    if when == "during_validation":
        observe_source_work(monkeypatch, rewrite, phase="finding")
        with pytest.raises(ValueError, match="^investigation_integrity$"):
            adoption.validated_read(c["profile"], c["run_id"])
    else:
        read = adoption.validated_read(c["profile"], c["run_id"])
        rewrite()
        with c["investigation"].connection() as conn:
            with pytest.raises(ValueError, match="^investigation_integrity$"):
                adoption.read_on_connection(conn, c["run_id"], validated=read)
    assert changed == [True] and "OLD" in c["sources"]()


@pytest.mark.parametrize("wrong", ["profile", "run", "transaction", "unvalidated_dict"])
def test_current_verified_material_cannot_cross_profile_run_or_transaction(tmp_path, wrong):
    c = archived_decision(tmp_path, "scheduled")
    read = adoption.validated_read(c["profile"], c["run_id"])
    path = c["profile"]
    if wrong == "profile":
        path = tmp_path / "copied-profile.db"
        with sqlite3.connect(c["profile"]) as source, sqlite3.connect(path) as target:
            source.backup(target)
            target.execute(f"PRAGMA schema_version={read.binding[-1]}")
    with sqlite3.connect(path) as conn:
        conn.row_factory = sqlite3.Row
        if wrong != "transaction":
            conn.execute("BEGIN IMMEDIATE")
        if wrong == "profile":
            assert adoption.binding_on_connection(conn, c["run_id"]) == read.binding
        with pytest.raises(ValueError, match="^investigation_integrity$"):
            adoption.read_on_connection(conn, "li_other" if wrong == "run" else c["run_id"],
                validated=read.material if wrong == "unvalidated_dict" else read)
        assert conn.in_transaction is (wrong != "transaction")
