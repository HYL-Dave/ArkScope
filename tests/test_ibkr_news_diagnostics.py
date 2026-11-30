from __future__ import annotations

import json
import sqlite3

import pytest


def sanitize(value, **kwargs):
    from src.news_normalized.ibkr_diagnostics import sanitize_news_requests

    return sanitize_news_requests(value, **kwargs)


def report():
    return {
        "version": 1, "stage": "headlines", "elapsed_seconds": 12.2,
        "observed_at": "2026-10-04T10:00:00Z", "gateway_lock_seconds": None,
        "discovered_providers": ["BRFG", "DJ-N"],
        "selected_providers": ["BRFG", "DJ-N"], "requested_providers": ["BRFG", "DJ-N"],
        "attempts": 1, "outcomes": {"completed": 1, "empty": 0, "timeout": 0},
        "coverage": "unverified", "committed_counts": {"articles_inserted": 2},
        "counts_complete": False, "deferred": {"tickers": 1, "bodies": 3},
        "tickers": [{"ticker": "AAPL", "headline_seconds": 11, "attempts": 1}],
        "providers": [], "combined_requests": [{"providers": ["BRFG", "DJ-N"], "completed": 1}],
        "failures": [], "omitted_failure_count": 0,
    }


def test_diagnostics_drop_planted_secrets():
    value = report()
    value["raw_exception"] = "sk-do-not-persist"
    value["tickers"][0]["title"] = "private headline"
    value["committed_counts"]["account"] = "U12345"
    value["combined_requests"][0]["body"] = "private body"
    out = sanitize(value, allowed_tickers=("AAPL",))
    assert out is not None
    encoded = json.dumps(out)
    for secret in ("sk-do-not-persist", "private headline", "U12345", "private body"):
        assert secret not in encoded
    assert out["counts_complete"] is False
    assert out["gateway_lock_seconds"] is None
    assert out["providers"] == []  # Combined completion isn't two measured feed outcomes.


@pytest.mark.parametrize("key,value", [
    ("version", 2), ("stage", "sk-secret"), ("elapsed_seconds", float("nan")),
    ("attempts", True), ("coverage", "sk-secret"), ("counts_complete", "yes"),
    ("discovered_providers", ["https://secret"]),
])
def test_invalid_diagnostics_are_rejected(key, value):
    sample = report()
    sample[key] = value
    assert sanitize(sample, allowed_tickers=("AAPL",)) is None


def test_scope_and_failure_example_limit():
    value = report()
    failure = {"ticker": "AAPL", "providers": ["BRFG"], "stage": "headlines", "reason": "ibkr_news_request_timeout", "ibkr_code": None, "elapsed_seconds": 30, "attempts": 1}
    value["failures"] = [dict(failure) for _ in range(30)]
    out = sanitize(value, allowed_tickers=("AAPL",))
    assert len(out["failures"]) == 25
    assert out["omitted_failure_count"] == 5
    value["tickers"][0]["ticker"] = "MSFT"
    out = sanitize(value, allowed_tickers=("AAPL",))
    assert out["tickers"] == []
    assert out["omitted_ticker_count"] == 1
    assert len(out["failures"]) == 25


def test_snapshot_reader_is_read_only(tmp_path):
    from src.service.job_runs_store import read_latest_ibkr_news_diagnostics

    path = tmp_path / "absent.db"
    assert read_latest_ibkr_news_diagnostics(path) is None
    assert not path.exists()
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE job_runs (id INTEGER PRIMARY KEY, job_name TEXT, result TEXT)")
        conn.execute("INSERT INTO job_runs VALUES (1, 'collect.ibkr_news', ?)", (json.dumps({"collect": {"news_requests": report()}}),))
        conn.execute("INSERT INTO job_runs VALUES (2, 'collect.ibkr_news', ?)", (json.dumps({"status": "skipped", "reason_code": "ibkr_gateway_busy"}),))
    before = path.read_bytes()
    out = read_latest_ibkr_news_diagnostics(path)
    assert out["discovered_providers"] == ["BRFG", "DJ-N"]
    assert path.read_bytes() == before


def test_ordinary_diagnostic_size_target():
    value = report()
    value["tickers"] = [{"ticker": f"T{i}", "headline_seconds": 11.123, "body_seconds": .2, "attempts": 1} for i in range(183)]
    out = sanitize(value, allowed_tickers=tuple(f"T{i}" for i in range(183)))
    assert len(json.dumps(out, separators=(",", ":")).encode()) <= 32 * 1024
