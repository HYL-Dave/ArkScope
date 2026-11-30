"""Activation-fenced, strong-evidence-only maintenance on natural pairs."""

import json
import sqlite3

import pytest

from src import sa_capture_store as store
from src.sa import holding_period_articles as articles
from src.sa.holding_period_reader import read_holding_period
from src.sa.holding_period_store import load_projection
from src.sa_article_reconciliation_store import reconcile_events, accept_link
from tests.sa_period_article_fixtures import RATIONALE, article, create_case
from tests.test_sa_holding_period_articles import apply
from tests.test_sa_portfolio_pair_capture import captured, admit


@pytest.fixture
def inventory(tmp_path):
    conn, projection = create_case(tmp_path / "sa.db")
    yield conn, projection
    conn.close()


def maintain(conn):
    from src.sa.holding_link_maintenance import maintain_period_links
    return maintain_period_links(conn, at="2054-10-16T12:00:00+00:00")


def read(conn, projection, symbol="QXAT", **kwargs):
    path = conn.execute("PRAGMA database_list").fetchone()[2]
    pid = next(p["period_id"] for p in projection.periods.values() if p["security_key"] == symbol)
    return read_holding_period(path, pid, **kwargs)


def test_no_marker_means_no_automatic_writes_in_old_or_new_path(inventory):
    conn, projection = inventory
    article(conn, "9900", "QXAT", "2051-01-01", title="Stock Buy: QXAT")
    conn.commit()
    before = list(conn.iterdump())
    result = reconcile_events(conn, lineage_ids=None, article_ids=None, max_events=100, enrichment_limit=4)
    assert result["auto_linked"] == 0
    assert list(conn.iterdump()) == before
    assert maintain(conn)["status"] == "not_enabled"
    assert list(conn.iterdump()) == before
    status = read(conn, projection)["link_maintenance"]
    assert status["status"] == "not_enabled" and status["last_maintained_at"] is None
    assert status["pending_review_count"] is None


@pytest.mark.parametrize("enabled", [False, True])
def test_legacy_auto_accept_cannot_bypass_the_period_owner(inventory, enabled):
    conn, projection = inventory
    if enabled:
        apply(conn, projection)
    with pytest.raises(ValueError):
        accept_link(conn, lineage_id=80, role="exit", event_anchor_date="2054-06-30",
                    article_id="9500130", link_source="auto", evidence_codes=[])


@pytest.mark.parametrize("symbol,day,role", [("QXAT", "2051-01-01", "entry"),
    ("QXAV", "2054-06-30", "exit"), ("QXAG", "2053-10-31", "update")])
def test_incremental_event_links_use_admitted_role_and_preserve_entry_projection(inventory, symbol, day, role):
    conn, projection = inventory
    conn.execute("DELETE FROM sa_pick_article_links WHERE article_id IN ('9500130','9500118')")
    conn.execute("DELETE FROM sa_articles WHERE article_id IN ('9500130','9500118')")
    conn.commit()
    apply(conn, projection)
    article(conn, "9900", symbol, day)
    conn.commit()
    assert maintain(conn)["inserted"] == 1
    row = conn.execute("SELECT * FROM sa_pick_article_links WHERE article_id='9900'").fetchone()
    assert row["role"] == role
    picks = conn.execute("SELECT canonical_article_id,detail_report FROM sa_alpha_picks WHERE lineage_id=?", (row["lineage_id"],)).fetchall()
    if role == "entry":
        assert picks and all(tuple(p) == ("9900", RATIONALE) for p in picks)
    else:
        assert all(p["canonical_article_id"] is None for p in picks)
    before = list(conn.iterdump())
    assert maintain(conn)["inserted"] == 0
    assert list(conn.iterdump()) == before


@pytest.mark.parametrize("evidence", ["provider", "title_and_body"])
def test_strong_analysis_links_without_action_and_moves_only_latest_analysis(inventory, evidence):
    conn, projection = inventory
    apply(conn, projection)
    before = read(conn, projection)
    article(conn, "9900", "QXAT" if evidence == "provider" else None, "2054-10-16",
            title="Latest analysis" if evidence == "provider" else "QXAT: Latest analysis",
            body=RATIONALE+(" [QXAT](https://seekingalpha.com/symbol/QXAT)" if evidence == "title_and_body" else ""))
    conn.commit()
    result = maintain(conn)
    assert result["status"] == "ok" and result["inserted"] == 1
    rows = conn.execute("SELECT * FROM sa_pick_article_links WHERE article_id='9900'").fetchall()
    assert len(rows) == 1
    assert rows[0]["role"] is rows[0]["event_anchor_date"] is None
    assert rows[0]["relationship_kind"] == "analysis"
    after = read(conn, projection)
    assert after["period"]["focus_article_id"] == before["period"]["focus_article_id"]
    assert after["period"]["focus_articles"]["latest_analysis"] == "9900"
    assert after["snapshot_id"] != before["snapshot_id"]
    assert after["link_maintenance"]["status"] == "enabled"
    assert after["link_maintenance"]["last_maintained_at"] == "2054-10-16T12:00:00+00:00"
    saved = list(conn.iterdump())
    assert maintain(conn)["inserted"] == 0
    assert list(conn.iterdump()) == saved
    assert read(conn, projection) == after


@pytest.mark.parametrize("title", ["Market overview", "Another company exits", "Another company earnings"])
def test_body_only_misfocus_shapes_remain_pending(inventory, title):
    conn, projection = inventory
    apply(conn, projection)
    previous = read(conn, projection)["period"]["focus_article_id"]
    article(conn, "9900", None, "2054-10-16", title=title,
            body=RATIONALE+" Example: [QXAT](https://seekingalpha.com/symbol/QXAT).")
    conn.commit()
    assert maintain(conn)["inserted"] == 0
    assert not conn.execute("SELECT 1 FROM sa_pick_article_links WHERE article_id='9900'").fetchone()
    result = read(conn, projection)
    assert result["period"]["focus_article_id"] == previous
    assert result["link_maintenance"]["pending_review_count"] == 1
    assert result["link_maintenance"]["pending_by_reason"] == {"weak_evidence":1}
    assert result["link_maintenance"]["samples"] == [{"article_id":"9900", "reason":"weak_evidence"}]


def test_title_only_does_not_advance_focus_or_auto_link(inventory):
    conn, projection = inventory
    apply(conn, projection)
    previous = read(conn, projection)["period"]["focus_article_id"]
    article(conn, "9900", None, "2054-10-16", title="QXAT market overview")
    conn.commit()
    decisions = [d for d in articles.plan_period_article_links(conn, projection) if d.article_id == "9900"]
    assert decisions and all(d.outcome == "candidate" for d in decisions)
    assert maintain(conn)["inserted"] == 0
    assert not conn.execute("SELECT 1 FROM sa_pick_article_links WHERE article_id='9900'").fetchone()
    assert read(conn, projection)["period"]["focus_article_id"] == previous
    assert read(conn, projection)["link_maintenance"]["pending_by_reason"] == {"weak_evidence":1}


def test_common_word_in_market_commentary_never_becomes_security_focus(tmp_path):
    from src.sa.holding_period_store import apply_period_transition
    from tests.sa_holding_period_fixtures import pick
    from tests.test_sa_holding_period_store import seed_lineages
    from tests.test_sa_holding_periods import transition

    with store.connect(str(tmp_path / "all.db")) as conn:
        rows = (pick(1, "ANY", "2051-01-01", weight="100"),)
        seed_lineages(conn, rows)
        conn.commit()
        initial = transition(rows)
        conn.execute("BEGIN IMMEDIATE")
        apply_period_transition(conn, initial, expected_revision=0)
        conn.commit()
        article(conn, "9900", "ANY", "2051-01-01", title="Stock Buy: ANY")
        conn.commit()
        apply(conn, initial.projection)
        # Title, identifier and body are synthetic.
        article(conn, "9500122", None, "2054-10-16", title="Surveying Any Sector Again")
        conn.commit()
        assert maintain(conn)["inserted"] == 0
        assert read(conn, initial.projection, "ANY")["period"]["focus_article_id"] == "9900"
        assert not conn.execute("SELECT 1 FROM sa_pick_article_links WHERE article_id='9500122'").fetchone()


def test_incremental_gate_rejects_title_only_even_if_plan_is_accepted(inventory):
    from dataclasses import replace
    from src.sa.holding_link_maintenance import _classify

    conn, projection = inventory
    article(conn, "9900", None, "2054-10-16", title="QXAT market overview")
    conn.commit()
    decisions = [replace(d, outcome="accepted") for d in articles.plan_period_article_links(conn, projection)
                 if d.article_id == "9900"]
    insertions, pending = _classify(conn, decisions)
    assert not insertions and pending[decisions[0].period_id]["pending_by_reason"] == {"weak_evidence":1}


def test_multi_security_mentions_are_not_pending_review(inventory):
    conn, projection = inventory
    apply(conn, projection)
    for i in range(5):
        article(conn, str(9900+i), None, "2054-10-16", title="Quarterly market overview",
                body=RATIONALE+" "+" ".join(f"[{s}](https://seekingalpha.com/symbol/{s})"
                                           for s in ["QXAT", "QXAG", "QXAF"]))
    article(conn, "9910", None, "2054-10-16", title="Company analysis",
            body=RATIONALE+" [QXAT](https://seekingalpha.com/symbol/QXAT)")
    conn.commit()
    assert maintain(conn)["inserted"] == 0
    for symbol in ["QXAT", "QXAG", "QXAF"]:
        pending = read(conn, projection, symbol)["link_maintenance"]
        assert pending["pending_review_count"] == (1 if symbol == "QXAT" else 0)
        assert all(s["article_id"] == "9910" for s in pending["samples"])


def test_new_decision_cannot_replace_another_role_at_same_anchor(inventory):
    conn, projection = inventory
    apply(conn, projection)
    # The old auto link targets a different article: d.link_id is None.
    article(conn, "9900", "QXAF", "2053-12-17")
    conn.execute("UPDATE sa_pick_article_links SET role='exit',evidence_codes='[]' WHERE article_id='9500120' AND revoked_at IS NULL")
    conn.commit()
    d = next(d for d in articles.plan_period_article_links(conn, projection) if d.article_id == "9900")
    assert d.link_id is None and d.role == "update" and d.outcome == "accepted"
    before = [tuple(r) for r in conn.execute("SELECT * FROM sa_pick_article_links ORDER BY link_id")]
    assert maintain(conn)["inserted"] == 0
    assert [tuple(r) for r in conn.execute("SELECT * FROM sa_pick_article_links ORDER BY link_id")] == before
    pending = read(conn, projection, "QXAF")["link_maintenance"]
    assert pending["pending_by_reason"] == {"role_change":2}


@pytest.mark.parametrize("aid,day", [("9500119", "2051-01-02"), ("9500112", "2051-01-04")])
def test_late_entry_shapes_keep_entry_role_and_canonical_projection(inventory, aid, day):
    conn, projection = inventory
    apply(conn, projection)
    article(conn, aid, "QXAT", day, title="Stock Buy: QXAT", body=RATIONALE)
    conn.commit()
    d = next(d for d in articles.plan_period_article_links(conn, projection)
             if d.article_id == aid and d.lineage_id == 70)
    assert (d.role, d.event_anchor_date, d.outcome) == ("entry", "2051-01-01", "accepted")
    assert "date_near" in d.evidence_codes and "role_entry_strong" in d.evidence_codes
    assert maintain(conn)["inserted"] == 1
    row = conn.execute("SELECT role,event_anchor_date FROM sa_pick_article_links WHERE article_id=?", (aid,)).fetchone()
    assert tuple(row) == ("entry", "2051-01-01")
    assert conn.execute("SELECT canonical_article_id FROM sa_alpha_picks WHERE lineage_id=70").fetchone()[0] == aid


@pytest.mark.parametrize("day,title,symbol", [
    ("2051-01-05", "Stock Buy: QXAT", "QXAT"),
    ("2051-01-02", "QXAT business outlook", "QXAT"),
    ("2051-01-02", "Stock Buy: QXAT", None),
    ("2050-12-31", "Stock Buy: QXAT", "QXAT"),
])
def test_near_entry_requires_date_phrase_and_explicit_provider(inventory, day, title, symbol):
    conn, projection = inventory
    article(conn, "9900", symbol, day, title=title,
            body=RATIONALE+" [QXAT](https://seekingalpha.com/symbol/QXAT)")
    conn.commit()
    decisions = [d for d in articles.plan_period_article_links(conn, projection) if d.article_id == "9900"]
    assert all(d.role != "entry" for d in decisions)


def test_role_changes_user_conflicts_and_evidence_updates_never_auto_write(inventory):
    conn, projection = inventory
    apply(conn, projection)
    conn.execute("UPDATE sa_pick_article_links SET role='exit',evidence_codes='[]' WHERE article_id='9500134' AND revoked_at IS NULL")
    conn.execute("UPDATE sa_pick_article_links SET evidence_codes='[]' WHERE article_id='9500118' AND revoked_at IS NULL")
    article(conn, "9900", "QXAB", "2054-01-20")
    conn.commit()
    before = [tuple(r) for r in conn.execute("SELECT * FROM sa_pick_article_links ORDER BY link_id")]
    assert maintain(conn)["inserted"] == 0
    assert [tuple(r) for r in conn.execute("SELECT * FROM sa_pick_article_links ORDER BY link_id")] == before
    qxab = read(conn, projection, "QXAB")["link_maintenance"]["pending_by_reason"]
    assert qxab["role_change"] == 1 and qxab["user_conflict"] == 2
    assert read(conn, projection, "QXAG")["link_maintenance"]["pending_by_reason"] == {"evidence_only":1}


def test_user_rejection_blocks_even_new_strong_evidence(inventory):
    conn, projection = inventory
    apply(conn, projection)
    article(conn, "9900", "QXAB", "2054-10-16")
    conn.execute("INSERT INTO sa_pick_article_decisions(lineage_id,article_id,role,event_anchor_date,decision,reason_code,decided_at) VALUES(2,'9900','entry','2054-10-16','rejected','user_rejected','2054-10-16')")
    conn.commit()
    assert maintain(conn)["inserted"] == 0
    assert not conn.execute("SELECT 1 FROM sa_pick_article_links WHERE article_id='9900'").fetchone()
    assert read(conn, projection, "QXAB")["link_maintenance"]["pending_by_reason"]["user_rejected"] == 1


def test_activation_is_atomic_with_approved_batch_and_replay_is_noop(inventory):
    conn, projection = inventory
    conn.execute("CREATE TRIGGER fail_activation BEFORE INSERT ON sa_holding_link_maintenance BEGIN SELECT RAISE(ABORT,'activation failed'); END")
    conn.commit()
    before = list(conn.iterdump())
    with pytest.raises(sqlite3.IntegrityError, match="activation failed"):
        apply(conn, projection)
    conn.rollback()
    assert list(conn.iterdump()) == before
    conn.execute("DROP TRIGGER fail_activation")
    conn.commit()
    apply(conn, projection)
    assert conn.execute("SELECT enabled_at FROM sa_holding_link_maintenance WHERE id=1").fetchone()[0]
    before = list(conn.iterdump())
    assert apply(conn, projection)["applied"] == 0
    assert list(conn.iterdump()) == before


def test_bounded_pending_samples_and_timestamps_do_not_break_paging(inventory):
    conn, projection = inventory
    apply(conn, projection)
    for i in range(50):
        article(conn, str(9900+i), None, "2054-10-16", title="Other company analysis",
                body=RATIONALE+" [QXAT](https://seekingalpha.com/symbol/QXAT)")
    conn.commit()
    maintain(conn)
    result = read(conn, projection, view="articles", limit=20)
    assert result["status"] == "ok"
    assert result["link_maintenance"]["pending_review_count"] == 50
    assert len(result["link_maintenance"]["samples"]) <= 3
    assert len(json.dumps(result, ensure_ascii=False).encode()) <= 8000
    conn.execute("UPDATE sa_holding_link_maintenance SET last_maintained_at='2054-10-17T12:00:00+00:00'")
    conn.commit()
    newer = read(conn, projection, view="articles", limit=20, snapshot_id=result["snapshot_id"])
    assert newer["status"] == "ok" and newer["snapshot_id"] == result["snapshot_id"]


def test_pair_runs_incremental_even_when_membership_unchanged_but_not_on_replay(captured):
    from tests.test_sa_acquisition_authority import call
    from tests.sa_holding_period_fixtures import AT
    from datetime import timedelta
    assert admit(captured)["portfolio_admission"]["status"] == "admitted"
    collector, backend, auth, _, path, _, clock = captured
    with store.connect(str(path)) as conn:
        apply(conn, load_projection(conn))
        article(conn, "9900", "QXAT", "2051-01-01")
        conn.commit()
    assert admit(captured)["portfolio_admission"]["replayed"]
    with store.connect(str(path), read_only=True) as conn:
        assert not conn.execute("SELECT 1 FROM sa_pick_article_links WHERE article_id='9900'").fetchone()
    call(collector, "finish_task", token=auth["token"], generation=1, cleanup_confirmed=True, result={"status":"ok"})
    now = AT + timedelta(hours=1)
    clock[0] = now.timestamp()
    task = call(collector, "begin_task", generation=1, request_id="next-pair", task_operation="alpha_picks_sync",
                mode="quick", trigger="alarm", intent_revision=0, build="test", protocol_version=2)
    assert task["status"] == "ok", task
    for scope, picks in (("current", [{"symbol":"QXAT", "picked_date":"2051-01-01", "holding_pct":100}]),
                         ("closed", [{"symbol":"QXAK", "picked_date":"2052-05-01", "closed_date":"2053-08-25"}])):
        observation = dict(scope=scope, url="https://seekingalpha.com/alpha-picks/picks/"+("current" if scope=="current" else "removed"),
            observed_at=now.isoformat(), visible_data_rows=1, parsed_count=1, skipped_count=0,
            pair_id=task["task_id"], ledger_id=auth["ledger_id"], generation=1)
        backend.apply_sa_refresh(scope, picks, now, now, portfolio_observation=observation)
    proofs = {s:json.loads(m["portfolio_observation_json"]) for s,m in backend.get_sa_refresh_meta().items()}
    result = admit(captured, **proofs, task_id=task["task_id"], token=task["token"], expected_revision=1)["portfolio_admission"]
    assert result["status"] == "admitted" and result["semantic_revision"] == 1
    assert result["link_maintenance"]["inserted"] == 1
    with store.connect(str(path), read_only=True) as conn:
        assert conn.execute("SELECT article_id FROM sa_pick_article_links").fetchone()[0] == "9900"


def test_incremental_failure_rolls_back_only_links_not_pair_admission(captured, monkeypatch):
    # Seed activation without admitting this incoming pair, as if an earlier
    # projection had already been approved. Exercise the real coordinator below.
    with store.connect(str(captured[4])) as conn:
        conn.execute("INSERT INTO sa_holding_link_maintenance(id,enabled_at) VALUES(1,'2054-10-15T14:00:00+00:00')")
        article(conn, "9900", "QXAT", "2051-01-01")
        conn.commit()
    original = store.connect
    def denied_connection(*args, **kwargs):
        connection = original(*args, **kwargs)
        if not kwargs.get("read_only"):
            connection.set_authorizer(lambda op, name, *_: sqlite3.SQLITE_DENY
                if op == sqlite3.SQLITE_INSERT and name == "sa_pick_article_links" else sqlite3.SQLITE_OK)
        return connection
    monkeypatch.setattr(store, "connect", denied_connection)
    result = admit(captured)["portfolio_admission"]
    assert result["status"] == "admitted"
    assert result["link_maintenance"]["status"] == "error"
    with store.connect(str(captured[4]), read_only=True) as conn:
        projection = load_projection(conn)
        assert len(projection.periods) == 2
        assert not conn.execute("SELECT 1 FROM sa_pick_article_links").fetchone()
        outcome = read(conn, projection)["link_maintenance"]
        assert outcome["status"] == "error" and outcome["last_maintained_at"] is None
        assert "fixture secret" not in json.dumps(outcome)


def test_partial_incremental_failure_rolls_back_entries_and_recovers(inventory, monkeypatch):
    from src.sa import article_link_writer
    conn, projection = inventory
    apply(conn, projection)
    article(conn, "9900", "QXAT", "2051-01-01")
    article(conn, "9901", "QXAT", "2054-09-08")
    conn.commit()
    original = article_link_writer.insert_stock_link
    inserted = []
    def insert_with_denied_second(connection, **kwargs):
        denied = kwargs["article_id"] == "9901"
        if denied:
            connection.set_authorizer(lambda op, name, *_: sqlite3.SQLITE_DENY
                if op == sqlite3.SQLITE_INSERT and name == "sa_pick_article_links" else sqlite3.SQLITE_OK)
        try:
            value = original(connection, **kwargs)
            inserted.append(kwargs["article_id"])
            return value
        finally:
            if denied:
                connection.set_authorizer(lambda *_: sqlite3.SQLITE_OK)
    monkeypatch.setattr(article_link_writer, "insert_stock_link", insert_with_denied_second)
    before_links = [tuple(r) for r in conn.execute("SELECT * FROM sa_pick_article_links ORDER BY link_id")]
    before_picks = [tuple(r) for r in conn.execute("SELECT * FROM sa_alpha_picks ORDER BY id")]
    last_good = read(conn, projection)["link_maintenance"]["last_maintained_at"]
    assert maintain(conn)["status"] == "error"
    assert inserted == ["9900"]
    assert [tuple(r) for r in conn.execute("SELECT * FROM sa_pick_article_links ORDER BY link_id")] == before_links
    assert [tuple(r) for r in conn.execute("SELECT * FROM sa_alpha_picks ORDER BY id")] == before_picks
    assert read(conn, projection)["link_maintenance"]["last_maintained_at"] == last_good
    monkeypatch.setattr(article_link_writer, "insert_stock_link", original)
    assert maintain(conn)["inserted"] == 3
    assert read(conn, projection)["link_maintenance"]["status"] == "enabled"
    assert read(conn, projection)["link_maintenance"]["error_code"] is None


def test_invalid_pair_cannot_run_link_maintenance(captured):
    assert admit(captured)["portfolio_admission"]["status"] == "admitted"
    with store.connect(str(captured[4])) as conn:
        apply(conn, load_projection(conn))
        article(conn, "9900", "QXAT", "2054-10-15")
        conn.commit()
        before = list(conn.iterdump())
    result = admit(captured, current={})["portfolio_admission"]
    assert result["status"] == "unavailable"
    with store.connect(str(captured[4]), read_only=True) as conn:
        assert list(conn.iterdump()) == before


@pytest.mark.parametrize("title,provider,detail,body,kind", [
    ("Other security", "QXAT", "QXAB", RATIONALE, "analysis"),
    ("QXAT preview", None, None, "Guess the selection.", "analysis"),
    ("QXAT earnings webinar", "QXAT", None, RATIONALE, "webinar"),
    ("QXATX analysis", None, None, RATIONALE, "analysis"),
])
def test_strong_signal_does_not_bypass_conflicts_types_or_exact_symbol(inventory, title, provider, detail, body, kind):
    conn, projection = inventory
    apply(conn, projection)
    article(conn, "9900", provider, "2054-10-16", title=title, detail=detail, body=body, article_type=kind)
    conn.commit()
    assert maintain(conn)["inserted"] == 0
    assert not conn.execute("SELECT 1 FROM sa_pick_article_links WHERE article_id='9900'").fetchone()


def test_unchanged_plan_at_later_time_has_no_writes_or_paging_change(inventory):
    from src.sa.holding_link_maintenance import maintain_period_links
    conn, projection = inventory
    apply(conn, projection)
    before = list(conn.iterdump())
    reader = read(conn, projection)
    changes = conn.total_changes
    assert maintain_period_links(conn, at="2054-10-20T12:00:00+00:00")["inserted"] == 0
    assert conn.total_changes == changes
    assert list(conn.iterdump()) == before
    assert read(conn, projection) == reader
