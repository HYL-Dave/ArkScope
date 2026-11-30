"""Real coordinator, capture store and identity authority on synthetic databases."""

from dataclasses import replace
from datetime import timedelta
import json
import sqlite3
from types import SimpleNamespace

import pytest

from src import sa_capture_store as store
from src.sa.company_collector import CompanyCollector
from src.sa.holding_period_store import load_projection
from src.sa_tracking_memberships import SaTrackingMembershipStore, read_sa_tracking_observations
from src.tools.backends.sa_capture_backend import SACaptureBackend
from tests.sa_holding_period_fixtures import AT
from tests.test_sa_acquisition_authority import FIREFOX, CHROME, UNCAPPED, activate, call


@pytest.mark.parametrize("holding_pct", [None, "bad", float("inf")])
def test_unusable_weight_does_not_rollback_ordinary_capture(tmp_path, holding_pct):
    backend = SACaptureBackend(sa_db=str(tmp_path / "sa.db"), market_db=str(tmp_path / "market.db"))
    observation = {"scope":"current", "url":"https://seekingalpha.com/alpha-picks/picks/current",
                   "observed_at":AT.isoformat(), "visible_data_rows":1, "parsed_count":1,
                   "skipped_count":0, "pair_id":"task", "ledger_id":"ledger", "generation":1}
    assert backend.apply_sa_refresh("current", [{"symbol":"QXAT", "picked_date":"2051-01-01",
        "holding_pct":holding_pct}], AT, AT, portfolio_observation=observation) == 1
    assert len(backend.query_sa_picks()) == 1
    assert backend.get_sa_refresh_meta()["current"]["portfolio_observation_json"] is None


@pytest.fixture
def captured(tmp_path):
    path, profile = tmp_path / "sa.db", tmp_path / "profile.db"
    clock = [AT.timestamp()]
    collector = CompanyCollector(tmp_path / "control.db", clock=lambda: clock[0],
                                 sa_db=path, profile_db=profile)
    selected = activate(collector, UNCAPPED)
    permit = call(collector, "begin_task", generation=1, request_id="pair-one",
                  task_operation="alpha_picks_sync", mode="quick", trigger="alarm",
                  intent_revision=0, build="test", protocol_version=2)
    assert permit["status"] == "ok"
    auth = {"generation": 1, "ledger_id": selected["ledger_id"],
            "task_id": permit["task_id"], "token": permit["token"]}
    backend = SACaptureBackend(sa_db=str(path), market_db=str(tmp_path / "market.db"))
    for scope, picks in (("current", [{"symbol":"QXAT", "picked_date":"2051-01-01", "holding_pct":100}]),
                         ("closed", [{"symbol":"QXAK", "picked_date":"2052-05-01", "closed_date":"2053-08-25"}])):
        observation = {"scope":scope, "url":"https://seekingalpha.com/alpha-picks/picks/" + ("current" if scope=="current" else "removed"),
                       "observed_at":AT.isoformat(), "visible_data_rows":len(picks),
                       "parsed_count":len(picks), "skipped_count":0,
                       "pair_id":auth["task_id"], "ledger_id":auth["ledger_id"], "generation":1}
        backend.apply_sa_refresh(scope, picks, AT, AT, portfolio_observation=observation)
    with sqlite3.connect(profile) as conn:
        SaTrackingMembershipStore.install(conn)
        conn.execute("BEGIN")
        SaTrackingMembershipStore.reconcile_in_transaction(conn, read_sa_tracking_observations(path),
            at=AT.isoformat(), bootstrap_actor="attended_user")
        conn.commit()
    proofs = {scope:json.loads(meta["portfolio_observation_json"]) for scope,meta in backend.get_sa_refresh_meta().items()}
    return collector, backend, auth, proofs, path, profile, clock


@pytest.mark.parametrize("generation, accepted", [(1, True), (100001, True), (0, False), (-1, False)])
def test_scope_proof_generation_is_positive_not_a_row_count(captured, generation, accepted):
    observation = {"scope":"current", "url":"https://seekingalpha.com/alpha-picks/picks/current",
                   "observed_at":AT.isoformat(), "visible_data_rows":1, "parsed_count":1,
                   "skipped_count":0, "pair_id":"task", "ledger_id":"ledger", "generation":generation}
    backend = captured[1]
    backend.apply_sa_refresh("current", [{"symbol":"QXAT", "picked_date":"2051-01-01", "holding_pct":100}],
                             AT, AT, portfolio_observation=observation)
    encoded = backend.get_sa_refresh_meta()["current"]["portfolio_observation_json"]
    assert (encoded is not None) is accepted
    if accepted:
        assert json.loads(encoded)["generation"] == generation


def admit(captured, **changes):
    collector, _, auth, proofs, *_ = captured
    fields = {**auth, "current":proofs["current"], "closed":proofs["closed"], "expected_revision":0}
    fields.update(changes)
    return call(collector, "admit_portfolio_pair", **fields)


def test_pair_admission_and_lost_ack_replay_are_idempotent(captured):
    result = admit(captured)
    assert result["status"] == "ok", result
    assert result["portfolio_admission"]["status"] == "admitted"
    with store.connect(str(captured[4]), read_only=True) as conn:
        initial = load_projection(conn)
        assert len(initial.periods) == 2
    replay = admit(captured)
    assert replay["portfolio_admission"]["replayed"] is True
    with store.connect(str(captured[4]), read_only=True) as conn:
        assert load_projection(conn) == initial
        assert conn.execute("SELECT count(*) FROM sa_holding_events").fetchone()[0] == 0
    assert captured[2]["token"] not in json.dumps(result["portfolio_admission"])


def test_scheduled_zero_weight_real_cells_capture_admits_one_new_entry(captured):
    from tests.test_sa_extension_alpha_picks import _run_scraper, FIXTURES
    assert admit(captured)["portfolio_admission"]["status"] == "admitted"
    collector, backend, auth, _, path, profile, _ = captured
    assert call(collector, "finish_task", token=auth["token"], generation=1,
                cleanup_confirmed=True, result={"status":"ok"})["status"] == "ok"
    permit = call(collector, "begin_task", generation=1, request_id="pair-scheduled",
                  task_operation="alpha_picks_sync", mode="quick", trigger="alarm",
                  intent_revision=0, build="test", protocol_version=2)
    assert permit["status"] == "ok", permit
    auth = {**auth, "task_id":permit["task_id"], "token":permit["token"]}
    page = _run_scraper(FIXTURES / "scheduled_current.html",
                        "https://seekingalpha.com/alpha-picks/picks/current")
    scheduled = next(p for p in page["picks"] if p["symbol"] == "QXAR")
    assert scheduled["raw_data"]["cells"] == ["QXAR", "10/15/2054", "Scheduled", "Energy", "STRONG BUY", "0.00%", ""]
    assert scheduled["holding_pct"] == 0 and scheduled["return_pct"] is None
    observation = {**page["observation"], "observed_at":AT.isoformat(),
                   "pair_id":auth["task_id"], "ledger_id":auth["ledger_id"], "generation":1}
    backend.apply_sa_refresh("current", page["picks"], AT, AT, portfolio_observation=observation)
    closed_observation = {**observation, "scope":"closed",
        "url":"https://seekingalpha.com/alpha-picks/picks/removed", "visible_data_rows":1, "parsed_count":1}
    backend.apply_sa_refresh("closed", [{"symbol":"QXAK", "picked_date":"2052-05-01", "closed_date":"2053-08-25"}],
                             AT, AT, portfolio_observation=closed_observation)
    with sqlite3.connect(profile) as conn:
        conn.execute("BEGIN")
        SaTrackingMembershipStore.reconcile_in_transaction(conn, read_sa_tracking_observations(path),
            at=AT.isoformat(), bootstrap_actor="attended_user")
        conn.commit()
    proofs = {scope:json.loads(meta["portfolio_observation_json"]) for scope, meta in backend.get_sa_refresh_meta().items()}
    result = admit(captured, **auth, **proofs, expected_revision=1)["portfolio_admission"]
    assert result["status"] == "admitted", result
    with store.connect(str(path), read_only=True) as conn:
        projection = load_projection(conn)
        assert len(projection.periods) == 3
        assert [(p["entry_date"], p["state"]) for p in projection.periods.values() if p["security_key"] == "QXAR"] == [("2054-10-15", "current")]
        assert [r[0] for r in conn.execute("SELECT kind FROM sa_holding_events")] == ["entry"]
    assert admit(captured, **auth, **proofs, expected_revision=1)["portfolio_admission"]["replayed"]
    assert auth["token"] not in json.dumps(result)


@pytest.mark.parametrize("change", [
    {"generation":2}, {"token":"wrong"}, {"task_id":"wrong"}, {"ledger_id":"wrong"},
    {"client":CHROME}, {"expected_revision":1},
])
def test_owner_generation_task_and_revision_fences(captured, change):
    result = admit(captured, **change)
    assert result["status"] != "ok" or result["portfolio_admission"]["status"] == "unavailable"
    with store.connect(str(captured[4]), read_only=True) as conn:
        assert load_projection(conn) is None


@pytest.mark.parametrize("sql", [
    "UPDATE sa_alpha_picks SET holding_pct=99 WHERE portfolio_status='current'",
    "UPDATE sa_refresh_meta SET snapshot_ts='2054-10-15T15:00:01+00:00' WHERE scope='current'",
    "UPDATE sa_refresh_meta SET ok=0 WHERE scope='closed'",
    "UPDATE sa_alpha_picks SET closed_date='2053-08-26' WHERE portfolio_status='closed'",
])
def test_changed_persisted_source_rejected(captured, sql):
    with sqlite3.connect(captured[4]) as conn:
        conn.execute(sql)
    result = admit(captured)
    assert result["portfolio_admission"]["status"] == "unavailable", result
    with store.connect(str(captured[4]), read_only=True) as conn:
        assert load_projection(conn) is None


def test_forged_proof_and_skipped_rows_cannot_admit(captured):
    bad = {**captured[3]["current"], "skipped_count":0, "rows_sha256":"0"*64}
    assert admit(captured, current=bad)["portfolio_admission"]["status"] == "unavailable"
    with sqlite3.connect(captured[4]) as conn:
        proof = {**captured[3]["current"], "skipped_count":1, "visible_data_rows":2}
        conn.execute("UPDATE sa_refresh_meta SET portfolio_observation_json=? WHERE scope='current'", (json.dumps(proof),))
    assert admit(captured, current=proof)["portfolio_admission"]["status"] == "unavailable"


def test_identity_authority_race_aborts_before_capture_commit(captured, monkeypatch):
    import src.sa.holding_period_store as periods
    original = periods.read_identity_view
    calls = []
    def changed(conn, rows):
        view = original(conn, rows)
        calls.append(view)
        return view if len(calls)==1 else replace(view, fingerprint="changed-during-admission")
    monkeypatch.setattr(periods, "read_identity_view", changed)
    result = admit(captured)
    assert result["portfolio_admission"]["status"] == "unavailable", result
    assert len(calls) >= 2
    with store.connect(str(captured[4]), read_only=True) as conn:
        assert load_projection(conn) is None


def test_profile_removal_cannot_be_replaced_by_ticker_guess(captured):
    with sqlite3.connect(captured[5]) as conn:
        conn.execute("UPDATE sa_tracking_memberships SET reason='related_security' WHERE ticker='QXAT'")
    result = admit(captured)["portfolio_admission"]
    assert result["status"] == "admitted"
    assert result["uncertainties"][0]["reason_code"] == "sa_holding_identity_unresolved"
    with store.connect(str(captured[4]), read_only=True) as conn:
        assert {p["security_key"] for p in load_projection(conn).periods.values()} == {"QXAK"}


def test_legacy_refresh_invalidates_previous_scope_proof_without_changing_raw_behavior(captured):
    backend = captured[1]
    assert backend.apply_sa_refresh("current", [{"symbol":"QXAT", "picked_date":"2051-01-01", "holding_pct":100}], AT, AT) == 1
    assert backend.get_sa_refresh_meta()["current"]["portfolio_observation_json"] is None
    assert admit(captured)["portfolio_admission"]["status"] == "unavailable"


def test_commit_succeeds_but_coordinator_ack_write_fails_then_replays(captured):
    with sqlite3.connect(captured[0].path) as conn:
        conn.execute("CREATE TRIGGER lose_ack BEFORE UPDATE ON company_collector "
                     "BEGIN SELECT RAISE(ABORT,'lost_ack'); END")
    failed = admit(captured)
    assert failed["status"] == "error"
    with store.connect(str(captured[4]), read_only=True) as conn:
        committed = load_projection(conn)
        assert committed is not None
    with sqlite3.connect(captured[0].path) as conn:
        conn.execute("DROP TRIGGER lose_ack")
    assert admit(captured)["portfolio_admission"]["replayed"] is True
    with store.connect(str(captured[4]), read_only=True) as conn:
        assert load_projection(conn) == committed
        assert conn.execute("SELECT count(*) FROM sa_holding_events").fetchone()[0] == 0


def test_coordinator_write_lock_is_held_during_admission(captured, monkeypatch):
    import src.sa.holding_period_store as periods
    original = periods.read_identity_view
    attempted = []
    def check_lock(conn, rows):
        with sqlite3.connect(captured[0].path, timeout=0) as contender:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                contender.execute("BEGIN IMMEDIATE")
            attempted.append(True)
        return original(conn, rows)
    monkeypatch.setattr(periods, "read_identity_view", check_lock)
    assert admit(captured)["portfolio_admission"]["status"] == "admitted"
    assert attempted == [True, True]


@pytest.mark.parametrize("alter", ["recovery", "operation", "owner"])
def test_active_task_state_is_revalidated_under_owner_lock(captured, alter):
    with sqlite3.connect(captured[0].path) as conn:
        state = json.loads(conn.execute("SELECT payload FROM company_collector").fetchone()[0])
        if alter == "recovery":
            state["active"]["recovery_since"] = AT.isoformat()
        elif alter == "operation":
            state["active"]["operation"] = "market_news_sync"
        else:
            state["owner"] = CHROME
        conn.execute("UPDATE company_collector SET payload=?", (json.dumps(state),))
        conn.execute("UPDATE acquisition_tasks SET payload=?", (json.dumps(state["active"]),))
    assert admit(captured)["status"] == "error"
    with store.connect(str(captured[4]), read_only=True) as conn:
        assert load_projection(conn) is None


def test_source_row_snapshot_is_part_of_fence(captured):
    with sqlite3.connect(captured[4]) as conn:
        conn.execute("UPDATE sa_alpha_picks SET last_seen_snapshot='2054-10-14T15:00:00+00:00' WHERE portfolio_status='closed'")
    assert admit(captured)["portfolio_admission"]["status"] == "unavailable"


@pytest.mark.parametrize("weight, total, minimum", [(99, "100", "100"), (100, "99", "99")])
def test_claimed_complete_and_weight_cannot_override_persisted_rows(captured, weight, total, minimum):
    from src.sa.holding_period_store import scope_rows
    from src.sa.portfolio_observation import rows_digest
    with store.connect(str(captured[4])) as conn:
        conn.execute("UPDATE sa_alpha_picks SET holding_pct=? WHERE portfolio_status='current'", (weight,))
        proof = {**captured[3]["current"], "rows_sha256":rows_digest(scope_rows(conn, "current")),
                 "weight_sum":total, "minimum_weight":minimum}
        conn.execute("UPDATE sa_refresh_meta SET portfolio_observation_json=? WHERE scope='current'", (json.dumps(proof),))
    result = admit(captured, current=proof, complete=True)
    assert result["portfolio_admission"]["status"] == "unavailable"


def test_native_refresh_and_admission_keep_precise_times_and_server_identity(captured, monkeypatch):
    import src.sa_native_host as native
    from tests.test_sa_extension_alpha_picks import _run_scraper, FIXTURES
    from src.sa.portfolio_observation import instant

    backend = captured[1]
    # Reuse the real JS runner; only its clock is replaced by explicit fixture evidence.
    page = _run_scraper(FIXTURES / "paired_current.html",
                        "https://seekingalpha.com/alpha-picks/picks/current")
    observation = {**page["observation"],
        "observed_at":(AT+timedelta(milliseconds=250)).isoformat(),
        "pair_id":"forged", "generation":99, "ledger_id":"forged"}
    monkeypatch.setattr("src.sa.company_collector.CompanyCollector", lambda:captured[0])
    monkeypatch.setattr(native, "datetime", SimpleNamespace(now=lambda **_:AT+timedelta(milliseconds=750)))
    dal = SimpleNamespace(apply_sa_refresh=backend.apply_sa_refresh,
        get_sa_refresh_meta=backend.get_sa_refresh_meta, reconcile_sa_articles=lambda **_: {"status":"ok"})
    before_profile = captured[5].read_bytes()
    result = native._handle_refresh(dal, "current", page["picks"], AT,
        observation, {**captured[2], "client":FIREFOX})
    assert result["status"] == "ok"
    proof = result["portfolio_observation"]
    assert proof["pair_id"] == captured[2]["task_id"]
    assert proof["generation"] == 1
    assert instant(proof["observed_at"]).microsecond == 250000
    assert instant(proof["snapshot_ts"]).microsecond == 750000
    assert captured[2]["token"] not in json.dumps(result)
    captured[6][0] = AT.timestamp()+1
    response = native.handle_message({"action":"sa_acquisition_control", "operation":"admit_portfolio_pair",
        **captured[2], "client":FIREFOX, "current":proof, "closed":captured[3]["closed"], "expected_revision":0})
    assert response["portfolio_admission"]["status"] == "admitted", response
    assert captured[5].read_bytes() == before_profile


def test_wrong_native_context_cannot_mint_proof_or_poison_raw_refresh(captured, monkeypatch):
    import src.sa_native_host as native
    monkeypatch.setattr("src.sa.company_collector.CompanyCollector", lambda:captured[0])
    dal = SimpleNamespace(apply_sa_refresh=captured[1].apply_sa_refresh,
        get_sa_refresh_meta=captured[1].get_sa_refresh_meta, reconcile_sa_articles=lambda **_: {"status":"ok"})
    result = native._handle_refresh(dal, "current",
        [{"symbol":"QXAT", "picked_date":"2051-01-01", "holding_pct":100}], AT,
        {"scope":"current"}, {**captured[2], "token":"wrong", "client":FIREFOX})
    assert result["status"] == "ok" and result["count"] == 1
    assert result["portfolio_observation"] is None
    assert dal.get_sa_refresh_meta()["current"]["portfolio_observation_json"] is None


def test_native_rejects_wrong_task_with_otherwise_valid_owner_context(captured, monkeypatch):
    import src.sa_native_host as native
    monkeypatch.setattr("src.sa.company_collector.CompanyCollector", lambda:captured[0])
    observation = {"scope":"current", "url":"https://seekingalpha.com/alpha-picks/picks/current",
                   "observed_at":AT.isoformat(), "visible_data_rows":1, "parsed_count":1, "skipped_count":0}
    dal = SimpleNamespace(apply_sa_refresh=captured[1].apply_sa_refresh,
        get_sa_refresh_meta=captured[1].get_sa_refresh_meta, reconcile_sa_articles=lambda **_: {"status":"ok"})
    result = native._handle_refresh(dal, "current",
        [{"symbol":"QXAT", "picked_date":"2051-01-01", "holding_pct":100}], AT,
        observation, {**captured[2], "task_id":"old-task", "client":FIREFOX})
    assert result["status"] == "ok" and result["count"] == 1
    assert result["portfolio_observation"] is None
    assert dal.get_sa_refresh_meta()["current"]["portfolio_observation_json"] is None


def test_matching_task_id_does_not_admit_observations_before_task_start(captured):
    with sqlite3.connect(captured[4]) as conn:
        proof = {**captured[3]["current"], "observed_at":(AT-timedelta(seconds=1)).isoformat()}
        conn.execute("UPDATE sa_refresh_meta SET portfolio_observation_json=? WHERE scope='current'", (json.dumps(proof),))
    result = admit(captured, current=proof)["portfolio_admission"]
    assert result == {"status":"unavailable", "reason_codes":["sa_portfolio_pair_stale"]}
    with store.connect(str(captured[4]), read_only=True) as conn:
        assert load_projection(conn) is None


def test_duplicate_captured_rows_cannot_claim_the_persisted_row_count(captured):
    observation = {"scope":"current", "url":"https://seekingalpha.com/alpha-picks/picks/current",
                   "observed_at":AT.isoformat(), "visible_data_rows":2, "parsed_count":2,
                   "skipped_count":0, "pair_id":captured[2]["task_id"],
                   "ledger_id":captured[2]["ledger_id"], "generation":1}
    row = {"symbol":"QXAT", "picked_date":"2051-01-01", "holding_pct":100}
    captured[1].apply_sa_refresh("current", [row, dict(row)], AT, AT, portfolio_observation=observation)
    proof = json.loads(captured[1].get_sa_refresh_meta()["current"]["portfolio_observation_json"])
    result = admit(captured, current=proof)["portfolio_admission"]
    assert result == {"status":"unavailable", "reason_codes":["sa_portfolio_rows_skipped"]}


@pytest.mark.parametrize("acquirer_link", [False, True])
def test_terminal_closed_history_admitted_without_reviving_tracking(captured, acquirer_link):
    with sqlite3.connect(captured[5]) as conn:
        conn.execute("UPDATE sa_tracking_memberships SET reason='terminal_delisting', removed_at=?, "
                     "current_tracking=0 WHERE ticker='QXAK'", (AT.isoformat(),))
        if acquirer_link:
            conn.execute("CREATE TABLE ticker_identity_links (source_ticker TEXT, successor_ticker TEXT, reversed_at TEXT)")
            conn.execute("INSERT INTO ticker_identity_links VALUES ('QXAK','QXAT',NULL)")
    before_profile = captured[5].read_bytes()
    result = admit(captured)["portfolio_admission"]
    assert result["status"] == "admitted", result
    assert result["uncertainties"] == []
    with store.connect(str(captured[4]), read_only=True) as conn:
        projected = load_projection(conn)
        closed = next(p for p in projected.periods.values() if p["security_key"] == "QXAK")
        assert closed["state"] == "closed" and closed["exit_date"] == "2053-08-25"
        assert projected.tranches[closed["tranche_ids"][0]]["terminal"] is True
    assert admit(captured)["portfolio_admission"]["replayed"] is True
    assert captured[5].read_bytes() == before_profile


def test_terminal_current_is_quarantined_not_silently_accepted(captured):
    with sqlite3.connect(captured[5]) as conn:
        conn.execute("UPDATE sa_tracking_memberships SET reason='terminal_delisting' WHERE ticker='QXAT'")
    result = admit(captured)["portfolio_admission"]
    assert result["status"] == "admitted", result
    assert result["uncertainties"]
    with store.connect(str(captured[4]), read_only=True) as conn:
        assert {p["security_key"] for p in load_projection(conn).periods.values()} == {"QXAK"}
