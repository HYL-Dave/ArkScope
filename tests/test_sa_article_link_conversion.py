"""Conversion planning only, using synthetic admitted periods and retained links."""

import hashlib
import json
import sqlite3
import subprocess
import sys

import pytest

from src.sa.article_link_conversion import plan_link_conversion
from tests.sa_article_review_fixtures import create_review_case
from tests.sa_holding_period_fixtures import pick
from tests.sa_period_article_fixtures import article, link


@pytest.fixture
def census(tmp_path):
    path = tmp_path / "synthetic-links.db"
    holdings = tuple(pick(70 + i, "SYN", f"2026-10-{i + 1:02}", weight="3.2") for i in range(10))
    holdings += tuple(pick(100 + i, f"SYN{i:03}", "2026-10-01",
        status="closed" if i < 62 else "current", closed="2026-10-12" if i < 62 else None,
        weight=None if i < 62 else "4") for i in range(79))
    conn, projection = create_review_case(path, holding_rows=holdings, symbol="SYN")
    for i in range(227):
        aid = f"synthetic-{i:03}"
        article(conn, aid, "SYN", "2026-10-12", title="Synthetic analysis")
        lid, role, anchor, source = 70, "update", "2026-10-12", "auto"
        if i < 55:
            codes = ["period_article_rule_v1", "update_thesis_update", "substantive_true"]
        elif i < 64:
            lid = 71 + i - 55
            role, anchor = "entry", f"2026-10-{lid - 69:02}"
            codes = ["accepted_period_link", "update_addition"]
        elif i < 154:
            role, anchor, codes = "entry", "2026-10-01", ["entry_exact"]
            lid = (100 + i - 64 if i < 74 else 100 + i - 74 if i < 84 else
                   70 if i == 84 else 110 + i - 85)
        elif i < 214:
            lid, role, codes = 100 + i - 154, "exit", ["exit_exact"]
        else:
            codes = ["update_trim"]
        if i in (224, 225):
            lid, role, source, codes = 160 + i - 224, "exit", "user", ["human_review"]
        elif i == 226:
            source = "user"
        key = link(conn, lid, aid, role, anchor, source=source)
        conn.execute("UPDATE sa_pick_article_links SET evidence_codes=? WHERE link_id=?", (json.dumps(codes), key))
        # Retire the historical entry before its replacement reaches the unique
        # active-entry constraint. These are explicit histories, not extra slots.
        if 64 <= i < 74:
            conn.execute("UPDATE sa_pick_article_links SET revoked_at=? WHERE link_id=?", ("2026-10-13T00:00:00Z", key))
        if 74 <= i < 84:
            conn.execute("UPDATE sa_pick_article_links SET supersedes_link_id=? WHERE link_id=?", (key - 10, key))
    conn.commit()
    try:
        yield conn, path, projection
    finally:
        conn.close()


def snapshot(conn):
    return list(conn.iterdump()), conn.total_changes, conn.execute("PRAGMA user_version").fetchone()[0]


def test_full_census_is_read_only_and_preserves_all_original_values(census):
    conn, _, _ = census
    before = snapshot(conn)
    plan = plan_link_conversion(conn)
    assert snapshot(conn) == before
    assert not conn.in_transaction
    assert plan == plan_link_conversion(conn)
    assert plan["writes_performed"] is False and plan["ready_for_conversion"]
    assert plan["counts"] == dict(total_links=227, thesis_to_analysis=55, addition_to_update=9,
                                 manual_review=3, converted_not_reviewed=64, review_required=67, blocked_links=0)
    assert dict(conn.execute("SELECT role,count(*) FROM sa_pick_article_links GROUP BY role")) == {
        "entry": 99, "exit": 62, "update": 66}
    assert conn.execute("SELECT count(*) FROM sa_pick_article_links WHERE revoked_at IS NOT NULL").fetchone()[0] == 10
    assert conn.execute("SELECT count(*) FROM sa_pick_article_links WHERE supersedes_link_id IS NOT NULL").fetchone()[0] == 10
    original = {row["link_id"]: dict(row) for row in conn.execute("SELECT * FROM sa_pick_article_links")}
    for row in plan["rows"]:
        assert row["before"] == original[row["link_id"]]
        assert row["content_reviewed"] is False
        for field in ("link_id", "lineage_id", "article_id", "link_source", "linked_at", "revoked_at", "supersedes_link_id"):
            assert row["after"][field] == row["before"][field]
        if row["conversion"] == "thesis_to_analysis":
            assert row["after"]["role"] is None
            assert row["after"]["event_anchor_date"] is None
            assert row["after"]["relationship_kind"] == "analysis"
            assert "update_thesis_update" not in json.loads(row["after"]["evidence_codes"])
        elif row["conversion"] == "addition_to_update":
            assert row["after"]["role"] == "update"
            assert row["after"]["event_anchor_date"] == row["binding"]["tranche_picked_date"]
            assert "update_addition" in json.loads(row["after"]["evidence_codes"])
        if row["before"]["link_source"] == "user":
            assert row["review_reasons"] == ["manual_content_not_verified"]
            assert row["conversion"] is None


def test_readonly_connection_and_caller_snapshot_remain_readonly(census):
    _, path, _ = census
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        assert plan_link_conversion(conn)["ready_for_conversion"]
        assert conn.in_transaction and conn.total_changes == 0
        assert conn.execute("PRAGMA query_only").fetchone()[0] == 1
    finally:
        conn.close()


def test_explicit_tranche_binding_never_uses_smallest_lineage_for_addition(census):
    conn, _, _ = census
    plan = plan_link_conversion(conn)
    rows = [row for row in plan["rows"] if row["conversion"] == "addition_to_update"]
    assert {row["binding"]["lineage_id"] for row in rows} == set(range(71, 80))
    assert len({row["binding"]["period_id"] for row in rows}) == 1
    assert all(row["binding"]["source"] == "admitted_lineage_tranche_period" for row in rows)


@pytest.mark.parametrize("mutation,reason", [
    ("DELETE FROM sa_holding_period_members WHERE lineage_id=70", "period_binding_missing"),
    ("UPDATE sa_holding_period_members SET binding_json='{}' WHERE lineage_id=70", "period_binding_mismatch"),
    ("UPDATE sa_holding_period_members SET economic_tranche_id='missing' WHERE lineage_id=70", "period_binding_mismatch"),
    ("UPDATE sa_holding_periods SET state='uncertain'", "period_binding_mismatch"),
])
def test_inconsistent_binding_blocks_instead_of_guessing(census, mutation, reason):
    conn, _, _ = census
    conn.execute(mutation)
    conn.commit()
    before = snapshot(conn)
    plan = plan_link_conversion(conn)
    assert snapshot(conn) == before
    assert not plan["ready_for_conversion"]
    assert any(b["reason"] == reason for b in plan["blockers"])
    assert all(row["after"] == row["before"] for row in plan["rows"] if row["conflicts"])


def test_unrelated_period_cannot_satisfy_an_existing_binding(census):
    conn, _, projection = census
    pid = conn.execute("SELECT period_id FROM sa_holding_period_members WHERE lineage_id=70").fetchone()[0]
    row = dict(conn.execute("SELECT * FROM sa_holding_periods WHERE period_id=?", (pid,)).fetchone())
    conn.execute("INSERT INTO sa_holding_periods VALUES(?,?,?,?,?,?)", (
        "unrelated-period", row["security_key"], row["state"], row["entry_date"], row["exit_date"], row["payload_json"]))
    conn.execute("UPDATE sa_holding_period_members SET period_id='unrelated-period' WHERE lineage_id=70")
    conn.commit()
    plan = plan_link_conversion(conn)
    assert not plan["ready_for_conversion"]
    assert plan["rows"][0]["conflicts"] == ["period_binding_mismatch"]


def test_admitted_uncertainty_blocks_conversion(census):
    conn, _, _ = census
    state = json.loads(conn.execute("SELECT projection_json FROM sa_portfolio_period_state").fetchone()[0])
    state["uncertainties"] = [dict(lineage_ids=[70], reason="synthetic_uncertainty")]
    conn.execute("UPDATE sa_portfolio_period_state SET projection_json=?", (json.dumps(state),))
    conn.commit()
    assert plan_link_conversion(conn)["rows"][0]["conflicts"] == ["period_binding_uncertain"]


@pytest.mark.parametrize("codes,reason", [
    (["update_addition", "update_thesis_update"], "conflicting_action_markers"),
    (["update_trim", "update_thesis_update"], "conflicting_action_markers"),
])
def test_conflicting_action_markers_are_not_silently_repaired(census, codes, reason):
    conn, _, _ = census
    conn.execute("UPDATE sa_pick_article_links SET evidence_codes=? WHERE link_id=1", (json.dumps(codes),))
    conn.commit()
    row = plan_link_conversion(conn)["rows"][0]
    assert row["conflicts"] == [reason]
    assert row["after"] == row["before"]


def test_addition_marker_must_match_retained_period_facts(census):
    conn, _, _ = census
    conn.execute("UPDATE sa_pick_article_links SET event_anchor_date='2026-10-01' WHERE link_id=56")
    conn.commit()
    assert plan_link_conversion(conn)["rows"][55]["conflicts"] == ["addition_binding_mismatch"]


def test_legacy_addition_without_marker_is_identified_only_by_binding(census):
    conn, _, _ = census
    conn.execute("UPDATE sa_pick_article_links SET evidence_codes='[]' WHERE link_id=56")
    conn.commit()
    row = plan_link_conversion(conn)["rows"][55]
    assert row["conversion"] == "addition_to_update" and not row["conflicts"]


def test_manual_legacy_representation_is_not_automatically_rewritten(census):
    conn, _, _ = census
    conn.execute("UPDATE sa_pick_article_links SET link_source='user' WHERE link_id IN (1,56)")
    conn.commit()
    rows = plan_link_conversion(conn)["rows"]
    assert rows[0]["conflicts"] == ["manual_legacy_thesis_requires_explicit_decision"]
    assert rows[55]["conflicts"] == ["manual_legacy_addition_requires_explicit_decision"]


@pytest.mark.parametrize("table", ["sa_article_review_receipts", "sa_article_focus_overrides",
                                  "sa_article_review_decisions", "sa_article_link_provenance"])
def test_unexpected_existing_review_authority_requires_separate_plan(census, table):
    conn, _, _ = census
    conn.execute(f"CREATE TABLE {table}(synthetic_id TEXT PRIMARY KEY)")
    conn.execute(f"INSERT INTO {table} VALUES('unexpected-history')")
    conn.commit()
    plan = plan_link_conversion(conn)
    assert not plan["ready_for_conversion"]
    assert plan["blockers"] == [dict(link_id=None, reason="existing_review_authority_requires_separate_plan", table=table)]


def test_source_fingerprint_covers_history_and_binding_inputs(census):
    conn, _, _ = census
    original = plan_link_conversion(conn)
    conn.execute("UPDATE sa_pick_article_links SET linked_at='2026-10-13T00:00:00Z' WHERE link_id=100")
    conn.commit()
    changed = plan_link_conversion(conn)
    assert changed["source_sha256"] != original["source_sha256"]
    assert changed["plan_sha256"] != original["plan_sha256"]
    value = dict(changed)
    expected = value.pop("plan_sha256")
    encoded = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    assert hashlib.sha256(encoded).hexdigest() == expected


def test_command_has_no_default_database_or_write_option(census):
    conn, path, _ = census
    before = snapshot(conn)
    command = [sys.executable, "-B", "-m", "tools.dev.plan_sa_article_link_conversion"]
    result = subprocess.run([*command, str(path)], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == plan_link_conversion(conn)
    assert snapshot(conn) == before
    missing = subprocess.run(command, capture_output=True, text=True, timeout=30)
    assert missing.returncode == 2
    unknown = subprocess.run([*command, str(path), "--apply"], capture_output=True, text=True, timeout=30)
    assert unknown.returncode == 2


def test_command_returns_blocked_plan_without_modifying_input(census):
    conn, path, _ = census
    conn.execute("DELETE FROM sa_holding_period_members WHERE lineage_id=70")
    conn.commit()
    before = snapshot(conn)
    result = subprocess.run([sys.executable, "-B", "-m", "tools.dev.plan_sa_article_link_conversion", str(path)],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 2, result.stderr
    assert not json.loads(result.stdout)["ready_for_conversion"]
    assert snapshot(conn) == before


def test_failure_preserves_caller_transaction(tmp_path):
    conn = sqlite3.connect(tmp_path / "missing-schema.db")
    try:
        conn.execute("BEGIN")
        with pytest.raises(ValueError, match="^link_conversion_period_schema_required$"):
            plan_link_conversion(conn)
        assert conn.in_transaction and conn.total_changes == 0
    finally:
        conn.close()


@pytest.mark.parametrize("scenario,reason", [
    ("unchanged_action_without_period", "period_binding_missing"),
    ("unclassified_update", "legacy_update_subtype_unclassified"),
])
def test_every_proposed_row_requires_representation_authority(census, scenario, reason):
    conn, _, _ = census
    if scenario == "unchanged_action_without_period":
        conn.execute("UPDATE sa_pick_article_links SET role='update',evidence_codes='[\"update_trim\"]' WHERE link_id=56")
        conn.execute("DELETE FROM sa_holding_period_members WHERE lineage_id=71")
    else:
        conn.execute("UPDATE sa_pick_article_links SET evidence_codes='[]' WHERE link_id=1")
    conn.commit()
    before = snapshot(conn)
    plan = plan_link_conversion(conn)
    assert snapshot(conn) == before
    assert not plan["ready_for_conversion"]
    assert any(blocker["reason"] == reason for blocker in plan["blockers"])
    assert all(row["after"] == row["before"] for row in plan["rows"] if row["conflicts"])
