"""Real WAL writers exercise the read-plan / short-write boundary offline."""

import json
import sqlite3
from dataclasses import replace
from time import perf_counter

import pytest

from src import sa_capture_store as store
from src.sa import holding_period_articles as articles
from src.sa.holding_link_maintenance import maintain_period_links
from src.sa.holding_period_store import load_projection
from tests.sa_period_article_fixtures import article
from tests.test_sa_period_link_maintenance import inventory, read
from tests.test_sa_holding_period_articles import apply
from tests.test_sa_portfolio_pair_capture import captured, admit
from tests.test_sa_article_relationship_owner import current_case as case


def maintain(conn):
    return maintain_period_links(conn, at="2054-10-17T12:00:00+00:00")


def competing_writer(conn):
    path = conn.execute("PRAGMA database_list").fetchone()[2]
    other = sqlite3.connect(path, timeout=0.05)
    other.execute("BEGIN IMMEDIATE")
    return other


def test_natural_pair_plans_once_without_holding_writer_lock(captured, monkeypatch):
    path = captured[4]
    with store.connect(str(path)) as conn:
        conn.execute("INSERT INTO sa_holding_link_maintenance(id,enabled_at) VALUES(1,'2054-10-15T14:00:00+00:00')")
        article(conn, "9900", "QXAT", "2051-01-01")
        conn.commit()
    original = articles.plan_period_article_links
    calls = []

    def probe(conn, projection):
        calls.append(True)
        other = competing_writer(conn)
        other.rollback()
        other.close()
        assert conn.in_transaction and conn.execute("PRAGMA query_only").fetchone()[0] == 1
        return original(conn, projection)

    monkeypatch.setattr(articles, "plan_period_article_links", probe)
    result = admit(captured)["portfolio_admission"]
    assert result["status"] == "admitted"
    assert result["link_maintenance"] == {"status":"ok", "inserted":1}
    assert len(calls) == 1
    with store.connect(str(path), read_only=True) as conn:
        assert conn.execute("SELECT article_id FROM sa_pick_article_links").fetchone()[0] == "9900"


@pytest.mark.parametrize("change", ["article", "rejection", "membership"])
def test_changed_evidence_skips_writes_records_reason_and_retries(inventory, monkeypatch, change):
    conn, projection = inventory
    apply(conn, projection)
    article(conn, "9900", "QXAT", "2054-09-08")
    conn.commit()
    before_links = [tuple(r) for r in conn.execute("SELECT * FROM sa_pick_article_links ORDER BY link_id")]
    last_good = read(conn, projection)["link_maintenance"]["last_maintained_at"]
    original = articles.plan_period_article_links

    def change_after_plan(reader, projected):
        decisions = original(reader, projected)
        other = competing_writer(reader)
        if change == "article":
            other.execute("UPDATE sa_articles SET title='Newly observed analysis' WHERE article_id='9900'")
        elif change == "rejection":
            other.execute("INSERT INTO sa_pick_article_decisions(lineage_id,article_id,role,event_anchor_date,decision,reason_code,decided_at) VALUES(70,'9900','entry','2054-10-16','rejected','user_rejected','2054-10-17')")
        else:
            row = other.execute("SELECT projection_json FROM sa_portfolio_period_state").fetchone()
            data = json.loads(row[0])
            data["uncertainties"] = [{"lineage_ids":[70,71], "reason_code":"sa_holding_exit_evidence_missing"}]
            other.execute("UPDATE sa_portfolio_period_state SET projection_json=?", (json.dumps(data),))
        other.commit()
        other.close()
        # The read transaction must still see its original snapshot.
        assert articles.article_evidence_sha256(reader, load_projection(reader)) == source
        return decisions

    source = articles.article_evidence_sha256(conn, projection)
    monkeypatch.setattr(articles, "plan_period_article_links", change_after_plan)
    result = maintain(conn)
    assert result == {"status":"deferred", "inserted":0, "reason_code":"sa_holding_link_source_changed"}
    assert [tuple(r) for r in conn.execute("SELECT * FROM sa_pick_article_links ORDER BY link_id")] == before_links
    status = read(conn, projection)["link_maintenance"]
    assert status["status"] == "deferred"
    assert status["error_code"] == "sa_holding_link_source_changed" and status["last_maintained_at"] == last_good
    assert not conn.in_transaction and conn.execute("PRAGMA query_only").fetchone()[0] == 0
    monkeypatch.setattr(articles, "plan_period_article_links", original)
    retry = maintain(conn)
    assert retry["status"] == "ok" and retry["inserted"] == {"article":2, "rejection":1, "membership":0}[change]
    assert read(conn, projection)["link_maintenance"]["error_code"] is None


def test_activation_removed_during_plan_is_not_bypassed(inventory, monkeypatch):
    conn, projection = inventory
    apply(conn, projection)
    article(conn, "9900", "QXAT", "2054-10-16")
    conn.commit()
    original = articles.plan_period_article_links

    def disable(reader, projected):
        decisions = original(reader, projected)
        other = competing_writer(reader)
        other.execute("DELETE FROM sa_holding_link_maintenance")
        other.commit()
        other.close()
        return decisions

    monkeypatch.setattr(articles, "plan_period_article_links", disable)
    assert maintain(conn) == {"status":"not_enabled", "inserted":0}
    assert not conn.execute("SELECT 1 FROM sa_pick_article_links WHERE article_id='9900'").fetchone()


def test_planning_error_isolated_from_admission(captured, monkeypatch):
    with store.connect(str(captured[4])) as conn:
        conn.execute("INSERT INTO sa_holding_link_maintenance(id,enabled_at) VALUES(1,'2054-10-15T14:00:00+00:00')")
        conn.commit()

    def fail(*_):
        raise RuntimeError("private fixture failure")

    monkeypatch.setattr(articles, "plan_period_article_links", fail)
    result = admit(captured)["portfolio_admission"]
    assert result["status"] == "admitted" and result["link_maintenance"]["status"] == "error"
    with store.connect(str(captured[4]), read_only=True) as conn:
        assert load_projection(conn) is not None
        assert conn.execute("SELECT error_code FROM sa_holding_link_maintenance").fetchone()[0] == "sa_holding_link_incremental_failed"
    assert "private fixture failure" not in json.dumps(result)


def test_incremental_owner_refuses_outer_writer_transaction(inventory):
    conn, projection = inventory
    apply(conn, projection)
    conn.execute("BEGIN IMMEDIATE")
    with pytest.raises(ValueError, match="sa_holding_incremental_requires_autocommit"):
        maintain(conn)
    assert conn.in_transaction
    conn.rollback()


def test_sized_incremental_plan_records_lock_time_and_noop_replay(tmp_path, monkeypatch, record_property):
    from src.sa.holding_period_store import apply_period_transition
    from tests.sa_holding_period_fixtures import pick
    from tests.test_sa_holding_period_store import seed_lineages
    from tests.test_sa_holding_periods import transition

    with store.connect(str(tmp_path / "sized.db")) as conn:
        rows = tuple(pick(i+1, f"S{i//2:03}", "2051-01-01" if i % 2 else "2052-01-01", weight="1")
                     for i in range(100))
        rows += tuple(replace(row, portfolio_status="closed", closed_date="2054-10-16", holding_pct=None)
                      for row in rows)
        seed_lineages(conn, rows)
        conn.commit()
        from datetime import datetime, timezone
        initial = transition(rows, now=datetime(2054, 10, 17, tzinfo=timezone.utc))
        assert initial.status == "admitted", initial
        conn.execute("BEGIN IMMEDIATE")
        apply_period_transition(conn, initial, expected_revision=0)
        conn.commit()
        apply(conn, initial.projection)
        for i in range(450):
            article(conn, str(990000+i), f"S{i%50:03}", "2054-10-16")
        conn.commit()
        original = articles.plan_period_article_links
        plans, trace = [], []

        def measured(reader, projection):
            start = perf_counter()
            result = original(reader, projection)
            plans.append(perf_counter()-start)
            return result

        monkeypatch.setattr(articles, "plan_period_article_links", measured)
        conn.set_trace_callback(lambda sql: trace.append((sql, perf_counter()))
                                if sql in {"BEGIN IMMEDIATE", "COMMIT"} else None)
        start = perf_counter()
        assert maintain(conn) == {"status":"ok", "inserted":900}
        elapsed = perf_counter()-start
        assert len(plans) == 1 and [sql for sql, _ in trace] == ["BEGIN IMMEDIATE", "COMMIT"]
        record_property("synthetic_articles", 450)
        record_property("synthetic_periods", 50)
        record_property("plan_seconds", round(plans[0], 6))
        record_property("writer_seconds", round(trace[1][1]-trace[0][1], 6))
        record_property("owner_seconds", round(elapsed, 6))
        changes = conn.total_changes
        assert maintain(conn)["inserted"] == 0
        assert conn.total_changes == changes
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize("change", ["suppression", "background", "model_provenance", "human_acceptance", "focus", "invalid_identity"])
def test_new_owner_state_changed_after_prepare_defers(case, monkeypatch, change):
    from src.sa import holding_link_maintenance as maintenance
    from tests.test_sa_article_relationship_owner import apply as owner_apply, journal, human
    from tests.test_sa_article_review_maintenance import body
    from src.sa.article_review_store import _bytes, _sha

    conn, _, target = case
    # A separate recorded trim keeps this write-fence test independent of the
    # entry link's human protections; ordinary analysis has no action role.
    from tests.sa_article_review_fixtures import add_trim_observations
    add_trim_observations(conn, lineage_id=70, dates=("2054-10-16",))
    body(conn)
    receipt = owner_apply(case, **journal(case))
    body(conn, aid="9900", ticker="QXAT", text="Revenue and valuation support the investment thesis. " * 12)
    conn.execute("INSERT INTO sa_holding_link_maintenance(id,enabled_at) VALUES(1,'2054-10-15T14:00:00+00:00')")
    conn.commit()
    if change == "background":
        owner_apply(case, **journal(case, article_id="9900", kind="background"))
    elif change == "suppression":
        human(case, "reject_relationship", article_id="9900")
        with conn:
            conn.execute("UPDATE sa_article_review_suppressions SET released_at='released'")
    elif change == "human_acceptance":
        human(case, "accept_proposal", stock=(receipt.stock_link_ids[0].link_id,), decision_ids=receipt.decision_ids)
    elif change == "focus":
        human(case, "set_focus", article_id=None)
    original = maintenance._prepare
    before = [tuple(r) for r in conn.execute("SELECT * FROM sa_pick_article_links ORDER BY link_id")]

    def race(reader):
        prepared = original(reader)
        assert prepared[-1], "fixture must have a real insertion to fence"
        if change == "suppression":
            with conn:
                conn.execute("UPDATE sa_article_review_suppressions SET released_at=NULL")
        elif change == "background":
            with conn:
                conn.execute("UPDATE sa_article_background_relations SET reason='Changed contextual relevance'")
        elif change == "human_acceptance":
            with conn:
                conn.execute("UPDATE sa_article_link_provenance SET human_decision_id=NULL")
        elif change == "focus":
            with conn:
                conn.execute("UPDATE sa_article_focus_overrides SET article_id='a000',explicit_none=0,revision=revision+1")
        elif change == "invalid_identity":
            with conn:
                conn.execute("UPDATE sa_article_review_identity SET target_instance_id='unapproved'")
        else:
            row = conn.execute("SELECT decision_id,output_json FROM sa_article_review_decisions WHERE origin='model'").fetchone()
            output = json.loads(row[1])
            output["provenance"]["model"] = "another-reviewed-model"
            data = _bytes(output)
            with conn:
                conn.execute("UPDATE sa_article_review_decisions SET output_json=?,output_sha256=? WHERE decision_id=?",
                             (data.decode(), _sha(data), row[0]))
        return prepared

    monkeypatch.setattr(maintenance, "_prepare", race)
    result = maintain(conn)
    assert result == {"status":"deferred", "inserted":0, "reason_code":"sa_holding_link_source_changed"}
    assert [tuple(r) for r in conn.execute("SELECT * FROM sa_pick_article_links ORDER BY link_id")] == before
