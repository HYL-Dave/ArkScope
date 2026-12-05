from __future__ import annotations

import sqlite3

import pytest

from src.security_lifecycle_schema import create_market_schema, create_profile_schema
from tests.test_security_lifecycle_provider_authority import NOW as AT, events, terminal_records
from src.security_lifecycle_listing_evidence import _evidence


def test_always_active_provider_check_has_no_case_observation(tmp_path):
    from src.security_lifecycle_provider_store import ProviderCheckStore
    from tests.test_security_lifecycle_provider_authority import record

    profile, _ = _paths(tmp_path)
    store = ProviderCheckStore(profile)
    store.record(ticker="OLD", at=AT, evidence=(_evidence(record("massive_reference", "active")),), diagnostics={})
    assert store.latest()["OLD"]["state"] == "active"
    assert store.observations() == []


def test_recovered_provider_check_retains_latest_active_observation(tmp_path):
    from src.security_lifecycle_provider_store import ProviderCheckStore
    from tests.test_security_lifecycle_provider_authority import record

    profile, _ = _paths(tmp_path)
    store = ProviderCheckStore(profile)
    store.record(ticker="OLD", at=AT, evidence=(), diagnostics={})
    store.record(ticker="OLD", at="2026-09-05T01:01:00Z", evidence=(_evidence(record("massive_reference", "active")),), diagnostics={})
    latest = store.latest()["OLD"]
    assert latest["state"] == "active"
    assert store.observations() == [latest["observation"]]


def _paths(tmp_path):
    profile, market = tmp_path / "profile.db", tmp_path / "market.db"
    with sqlite3.connect(profile) as conn:
        create_profile_schema(conn)
    with sqlite3.connect(market) as conn:
        create_market_schema(conn)
    return profile, market


def test_provider_snapshot_creates_a_case_without_any_sec_observation(tmp_path):
    from src.security_lifecycle_provider_store import ProviderCheckStore
    from src.security_lifecycle_investigation import compose_security_lifecycle

    profile, market = _paths(tmp_path)
    store = ProviderCheckStore(profile)
    material = tuple(_evidence(row) for row in terminal_records()) + (events(),)
    receipt = store.record(ticker="OLD", at=AT, evidence=material, diagnostics={"massive_requests": 4})
    cases = compose_security_lifecycle(str(market), str(profile))["cases"]
    assert len(cases) == 1
    assert cases[0]["source"] == "listing_authority"
    assert cases[0]["sec_admission"] is None
    assert cases[0]["observation"]["kinds"] == [{"event_type": "listing_status_review", "effective_date": "2025-01-15"}]
    assert store.record(ticker="OLD", at=AT, evidence=material, diagnostics={"massive_requests": 4}) == receipt
    assert len(store.latest()) == 1
    before = profile.read_bytes()
    compose_security_lifecycle(str(market), str(profile))
    assert profile.read_bytes() == before


def test_corrupt_or_forged_provider_snapshot_cannot_authorize_a_run(tmp_path):
    from src.security_lifecycle_provider_store import ProviderCheckStore
    profile, _ = _paths(tmp_path)
    store = ProviderCheckStore(profile)
    store.record(ticker="OLD", at=AT, evidence=(), diagnostics={})
    with sqlite3.connect(profile) as conn:
        with pytest.raises(sqlite3.IntegrityError, match="provider_checks_append_only"):
            conn.execute("UPDATE security_lifecycle_provider_checks SET state='terminal'")
        with pytest.raises(sqlite3.IntegrityError, match="provider_checks_append_only"):
            conn.execute("DELETE FROM security_lifecycle_provider_checks")
        conn.execute("DROP TRIGGER security_lifecycle_provider_checks_no_update")
        conn.execute("UPDATE security_lifecycle_provider_checks SET state='terminal'")
    with pytest.raises(ValueError, match="provider_snapshot_digest"):
        store.latest()


def test_directory_publication_is_atomic_and_timestamps_are_canonical(tmp_path):
    from src.security_lifecycle_provider_store import ProviderCheckStore
    profile, _ = _paths(tmp_path)
    store = ProviderCheckStore(profile)
    with pytest.raises(ValueError, match="provider_snapshot_ticker"):
        store.record_many([
            {"ticker": "OLD", "at": AT, "evidence": (), "diagnostics": {}},
            {"ticker": "BAD*", "at": AT, "evidence": (), "diagnostics": {}},
        ])
    assert store.latest() == {}
    receipt = store.record(ticker="OLD", at="2026-09-05T09:00:00+08:00", evidence=(), diagnostics={})
    assert store.record(ticker="OLD", at=AT, evidence=(), diagnostics={}) == receipt
    assert store.latest()["OLD"]["at"] == AT


def test_invalid_provider_payload_is_not_silently_ignored_as_if_published(tmp_path):
    from src.security_lifecycle_provider_store import ProviderCheckStore
    profile, _ = _paths(tmp_path)
    store = ProviderCheckStore(profile)
    with pytest.raises(sqlite3.IntegrityError):
        store.record(ticker="OLD", at=AT, evidence=tuple(_evidence(row) for row in terminal_records()) * 100, diagnostics={})
    assert store.latest() == {}


def test_provider_errors_cannot_be_described_as_a_confirmed_terminal(tmp_path):
    from src.security_lifecycle_provider_store import ProviderCheckStore
    profile, _ = _paths(tmp_path)
    store = ProviderCheckStore(profile)
    store.record(ticker="OLD", at=AT, evidence=tuple(_evidence(row) for row in terminal_records()) + (events(),),
                 diagnostics={}, blockers=("massive_rate_limited",))
    result = store.latest()["OLD"]
    assert result["state"] == "unresolved"
    assert "needs confirmation" in result["observation"]["description"]


def test_provider_review_material_uses_recorded_listing_evidence_without_network(tmp_path, monkeypatch):
    import socket

    from src.security_lifecycle_provider_store import ProviderCheckStore
    profile, _ = _paths(tmp_path)
    monkeypatch.setattr(socket.socket, "connect", lambda *_: pytest.fail("review attempted a network read"))
    evidence = tuple(_evidence(row) for row in terminal_records()) + (events(),)
    store = ProviderCheckStore(profile)
    store.record(ticker="OLD", at=AT, evidence=evidence, diagnostics={})
    with sqlite3.connect(profile) as conn:
        check = store.latest_for_connection(conn, "OLD")
        material, facts, codes = store.review_material(conn, check, at=AT)
    assert {item["evidence_id"] for item in material} == {item.evidence_id for item in evidence}
    assert {item["source_family"] for item in material} == {"listing_authority"}
    assert {fact.fact_type for fact in facts} == {"source_ticker"}
    assert {fact.normalized_value for fact in facts} == {"OLD"}
    assert not codes


def test_manual_preview_persists_structured_evidence_without_approving_a_transition(tmp_path):
    from src.lifecycle_investigation.provider_review import provider_decision, prepare_provider_review
    from src.ticker_identity_transition import TransitionOptions
    from tests.test_security_lifecycle_terminal_workflow import setup_workflow

    ctx = setup_workflow(tmp_path, assess=False)
    decision = provider_decision(ctx["service"], "OLD")
    packet = prepare_provider_review(ctx["service"], "OLD", check_sha256=decision["check_sha256"],
        options=TransitionOptions(execute_on=None), before_write=lambda: None)
    assert packet["ready"] and packet["action"] == "terminal_delisting"
    with sqlite3.connect(ctx["profile"]) as conn:
        assert conn.execute("SELECT count(*) FROM security_lifecycle_evidence WHERE adapter='eodhd_symbol_directory'").fetchone() == (1,)
        assert conn.execute("SELECT count(*) FROM ticker_identity_transitions").fetchone() == (0,)
