"""P2: one malformed diagnostic row must not erase a job's telemetry."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.news_normalized.ibkr_diagnostics import (
    sanitize_news_progress,
    sanitize_news_requests,
)


@pytest.fixture
def scope():
    # Historical tracked symbols plus fixed fixtures, never the operator universe.
    path = Path(__file__).resolve().parents[1] / "docs/history/artifacts/fnspid_tickers_89.json"
    tracked = json.loads(path.read_text())
    additional = """
        ABBV ABT ACN AIG ALL AMT APD AXP BA BAC BAX BDX BLK BMY BSX C CAT CB
        CI CL CME CNC COF COP CRM CVS CVX DE DHR DIS DOW DUK EMR EOG EQIX ETN
        EW F FDX FIS GE GM GS HAL HCA HD HON HUM IBM ICE JCI JNJ JPM K KEY
        KIM KO KR LIN LLY LMT LOW MA MCD MCK MDT MET MMM MO MOS MPC MRK NEE
        NEM NKE NOC NOW NUE O OKE OMC ORCL OXY PFE PG PGR PLD PM PNC PRU PSA
        PSX RTX SCHW SHW SLB SO SPG SPGI SYK T TGT TMO TRV TSN UNH UNP UPS
        USB V VLO VZ WFC WM WMT XOM ZBH ZTS
    """.split()
    tickers = tuple(dict.fromkeys(("AAPL", "BRK B", "MSFT", *tracked, *additional)))[:183]
    assert len(tickers) == 183
    return tickers


def report(scope):
    return {
        "version": 1, "stage": "complete", "coverage": "unverified",
        "counts_complete": True, "attempts": len(scope),
        "outcomes": {"completed": len(scope)},
        "committed_counts": {"articles_inserted": 7},
        "requested_providers": ["BRFG", "DJ-N"],
        "tickers": [{"ticker": ticker, "attempts": 1, "headline_seconds": 1.25}
                    for ticker in scope],
        "providers": [{"provider": "BRFG", "completed": 1}],
        "combined_requests": [{"providers": ["BRFG", "DJ-N"], "completed": 1}],
        "failures": [],
    }


def failure(ticker="BRK B"):
    return {"ticker": ticker, "stage": "headlines",
            "reason": "ibkr_news_request_timeout", "providers": ["BRFG"]}


def test_183_ticker_scope_preserves_berkshire_and_totals(scope):
    out = sanitize_news_requests(report(scope), allowed_tickers=scope)
    assert out is not None
    assert len(out["tickers"]) == 183
    assert out["tickers"][1]["ticker"] == "BRK B"
    assert out["attempts"] == out["outcomes"]["completed"] == 183
    assert out["committed_counts"] == {"articles_inserted": 7}
    assert len(json.dumps(out).encode()) < 32 * 1024


def test_page_counters_preserve_network_rows_and_filtering_evidence():
    value = report(("AAPL",))
    counts = {"requested_results": 300, "returned_rows": 250,
              "before_cursor_count": 10, "older_rows_skipped": 15,
              "duplicate_rows_skipped": 5}
    value["tickers"][0].update(counts)
    value["outcomes"].update(counts)
    out = sanitize_news_requests(value, allowed_tickers=("AAPL",))
    for key, expected in counts.items():
        assert out["tickers"][0].get(key) == expected
        assert out["outcomes"].get(key) == expected


@pytest.mark.parametrize("scope_kwargs", [{}, {"allowed_tickers": None}, {"allowed_tickers": ()}])
def test_no_scope_never_trusts_payload_tickers_and_preserves_totals(scope_kwargs):
    tickers = ("AAPL", "BRK B", "SECRET_OUT_OF_SCOPE", "fund/unit")
    value = report(tickers)
    value["allowed_tickers"] = tickers
    value["failures"] = [failure(ticker) for ticker in tickers]
    out = sanitize_news_requests(value, **scope_kwargs)
    assert out is not None
    assert out["tickers"] == []
    assert out["failures"] == []
    assert out["omitted_ticker_count"] == 4
    assert out["omitted_failure_count"] == 4
    assert out["attempts"] == out["outcomes"]["completed"] == 4
    assert out["committed_counts"] == {"articles_inserted": 7}
    assert out["providers"] == [{"provider": "BRFG", "completed": 1}]
    for ticker in tickers:
        assert ticker not in json.dumps(out)
    assert sanitize_news_requests(out, **scope_kwargs) == out


def test_trusted_scope_accepts_printable_symbols_without_a_fixed_format():
    scope = ("BRK B", "fund/unit", "INDEX: SPX")
    out = sanitize_news_requests(report(scope), allowed_tickers=scope)
    assert out is not None
    assert [row["ticker"] for row in out["tickers"]] == list(scope)
    assert out["omitted_ticker_count"] == 0


def test_malformed_rows_are_isolated_redacted_and_counted_idempotently(scope):
    value = report(scope)
    value["allowed_tickers"] = ["SECRET_OUT_OF_SCOPE"]
    value["tickers"] += [None, {}, {"ticker": "SECRET_OUT_OF_SCOPE"},
                         {"ticker": "AAPL", "attempts": "sk-private"},
                         {"ticker": "BRK B", "coverage": []}]
    value["tickers"][0]["title"] = "licensed headline"
    value["providers"] += [None, {"provider": "https://secret"}]
    value["combined_requests"] += [{"providers": ["BRFG", "BRFG"]}]
    value["failures"] = [failure(), None, failure("SECRET_OUT_OF_SCOPE"),
                         failure() | {"reason": "sk-secret"},
                         failure() | {"stage": []}]
    out = sanitize_news_requests(value, allowed_tickers=scope)
    assert out is not None
    assert len(out["tickers"]) == 183
    assert len(out["providers"]) == len(out["combined_requests"]) == len(out["failures"]) == 1
    assert out["omitted_ticker_count"] == 5
    assert out["omitted_provider_count"] == 2
    assert out["omitted_combined_request_count"] == 1
    assert out["omitted_failure_count"] == 4
    assert out["committed_counts"] == {"articles_inserted": 7}
    assert out["counts_complete"] is True
    for secret in ("SECRET_OUT_OF_SCOPE", "sk-private", "licensed headline", "https://secret", "sk-secret"):
        assert secret not in json.dumps(out)
    for _ in range(3):
        assert sanitize_news_requests(out, allowed_tickers=scope) == out


def test_failure_limit_counts_invalid_and_truncated_rows_once():
    value = report(("BRK B",))
    value["failures"] = [None] + [failure() for _ in range(30)]
    value["omitted_failure_count"] = 3
    out = sanitize_news_requests(value, allowed_tickers=("BRK B",))
    assert out is not None
    assert len(out["failures"]) == 25
    assert out["omitted_failure_count"] == 9
    assert sanitize_news_requests(out, allowed_tickers=("BRK B",)) == out


@pytest.mark.parametrize("rows,counter", [
    ("tickers", "omitted_ticker_count"),
    ("providers", "omitted_provider_count"),
    ("combined_requests", "omitted_combined_request_count"),
    ("failures", "omitted_failure_count"),
])
def test_omission_counters_saturate_without_losing_good_report(rows, counter):
    value = report(("AAPL",))
    value[rows].append(None)
    value[counter] = 10**9
    out = sanitize_news_requests(value, allowed_tickers=("AAPL",))
    assert out is not None
    assert out[counter] == 10**9
    assert out["committed_counts"] == {"articles_inserted": 7}
    assert sanitize_news_requests(out, allowed_tickers=("AAPL",)) == out


@pytest.mark.parametrize("boundary", ["worker", "parent"])
def test_unscoped_untrusted_boundaries_do_not_use_payload_authority(boundary):
    from src.news_normalized.ibkr_cli import sanitize_worker_result
    from src.service.data_scheduler import _parse_sanitized_worker_stdout

    payload = {"status": "succeeded", "allowed_tickers": ["SECRET_OUT_OF_SCOPE"],
               "news_requests": report(("SECRET_OUT_OF_SCOPE",))}
    out = (sanitize_worker_result(payload) if boundary == "worker"
           else _parse_sanitized_worker_stdout(json.dumps(payload)))
    assert out["news_requests"]["tickers"] == []
    assert out["news_requests"]["omitted_ticker_count"] == 1
    assert "SECRET_OUT_OF_SCOPE" not in json.dumps(out)


@pytest.mark.parametrize("key,value", [
    ("stage", []), ("counts_complete", 1), ("attempts", True),
    ("outcomes", {"completed": -1}), ("tickers", {}),
    ("tickers", [{}] * 5001), ("providers", [{}] * 65),
    ("failures", [{}] * 5001), ("requested_providers", ["sk-secret"]),
    ("omitted_ticker_count", -1), ("omitted_failure_count", 10**9 + 1),
])
def test_invalid_envelopes_still_fail_closed(key, value):
    assert sanitize_news_requests(report(("AAPL",)) | {key: value}, allowed_tickers=("AAPL",)) is None


def test_trusted_scope_does_not_remove_identifier_bounds():
    scope = ("AAPL", "A" * 25, "BRK\nB")
    out = sanitize_news_requests(report(scope), allowed_tickers=scope)
    assert out is not None
    assert [row["ticker"] for row in out["tickers"]] == ["AAPL"]
    assert out["omitted_ticker_count"] == 2


def test_progress_accepts_trusted_berkshire_with_one_shot_scope():
    value = {"version": 1, "stage": "headlines", "ticker": "BRK B",
             "requested_providers": ["BRFG"], "committed_counts": {"articles_inserted": 7}}
    out = sanitize_news_progress(value, allowed_tickers=iter(("AAPL", "BRK B")))
    assert out is not None
    assert out["ticker"] == "BRK B"
    assert out["providers"] == ["BRFG"]
    assert out["committed_counts"] == {"articles_inserted": 7}
    assert sanitize_news_progress(value, allowed_tickers=("AAPL",)) is None


def test_worker_main_serializes_using_command_scope(monkeypatch, capsys, scope):
    from src.news_normalized import ibkr_cli

    value = report(scope)
    value["tickers"].append({"ticker": "SECRET_OUT_OF_SCOPE"})
    monkeypatch.setattr(ibkr_cli, "_apply_provider_config", lambda: None)
    monkeypatch.setattr(ibkr_cli, "_run_worker", lambda *a, **kw: {
        "status": "succeeded", "articles_inserted": 7, "news_requests": value,
        "allowed_tickers": ["SECRET_OUT_OF_SCOPE"],
    })
    assert ibkr_cli.main(["--tickers", ",".join(scope)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert len(out.get("news_requests", {}).get("tickers", [])) == 183
    assert out["news_requests"]["tickers"][1]["ticker"] == "BRK B"
    assert "SECRET_OUT_OF_SCOPE" not in json.dumps(out)


def test_parent_and_stored_job_preserve_report_with_trusted_scope(monkeypatch, tmp_path, scope):
    from src.service import data_scheduler, news_worker_supervisor
    from src.service.job_runs_store import JobRunsLocalStore, read_latest_ibkr_news_diagnostics
    from src import active_universe

    value = report(scope)
    value["tickers"].append({"ticker": "SECRET_OUT_OF_SCOPE"})
    # Only replace process creation; parsing, persistence and read-side sanitization are real.
    monkeypatch.setattr(news_worker_supervisor, "supervise_news", lambda *a, **kw: {
        "stdout": json.dumps({"status": "succeeded", "articles_inserted": 7,
                              "news_requests": value, "allowed_tickers": ["SECRET_OUT_OF_SCOPE"]}),
        "returncode": 0, "timed_out": False, "protocol_error": False,
        "progress": None, "cleanup_complete": True,
    })
    step = data_scheduler._run_sanitized_json_subprocess(["worker", "--tickers", ",".join(scope)])
    assert step["returncode"] == 0
    assert step["payload"]["status"] == "succeeded"
    assert len(step["payload"]["news_requests"]["tickers"]) == 183
    assert step["payload"]["news_requests"]["omitted_ticker_count"] == 1
    path = tmp_path / "jobs.db"
    store = JobRunsLocalStore(path)
    run_id = store.create_run("collect.ibkr_news", payload={"allowed_tickers": ["SECRET_OUT_OF_SCOPE"]})
    assert store.finish_run(run_id, status="succeeded", result={"collect": step["payload"]})

    def snapshot(**kwargs):
        assert kwargs["profile_db"] == path
        return SimpleNamespace(tickers=scope)

    monkeypatch.setattr(active_universe, "build_active_universe_snapshot", snapshot)
    before = path.read_bytes()
    out = read_latest_ibkr_news_diagnostics(path)
    assert out == step["payload"]["news_requests"]
    assert path.read_bytes() == before


def test_job_reader_does_not_trust_payload_allowlist(monkeypatch, tmp_path):
    from src import active_universe
    from src.service.job_runs_store import JobRunsLocalStore, read_latest_ibkr_news_diagnostics

    path = tmp_path / "jobs.db"
    store = JobRunsLocalStore(path)
    run_id = store.create_run("collect.ibkr_news", payload={"tickers": ["SECRET_OUT_OF_SCOPE"]})
    value = report(("AAPL", "BRK B", "SECRET_OUT_OF_SCOPE"))
    value["allowed_tickers"] = ["SECRET_OUT_OF_SCOPE"]
    assert store.finish_run(run_id, status="succeeded", result={"collect": {"news_requests": value}})
    monkeypatch.setattr(active_universe, "build_active_universe_snapshot",
                        lambda **kw: SimpleNamespace(tickers=("AAPL", "BRK B")))
    out = read_latest_ibkr_news_diagnostics(path)
    assert out is not None
    assert [row["ticker"] for row in out["tickers"]] == ["AAPL", "BRK B"]
    assert out["omitted_ticker_count"] == 1
    assert "SECRET_OUT_OF_SCOPE" not in json.dumps(out)


def test_unavailable_job_scope_keeps_totals_but_omits_ticker_rows(tmp_path):
    from src.service.job_runs_store import JobRunsLocalStore, read_latest_ibkr_news_diagnostics

    # Real read-only resolver sees missing universe tables in this isolated DB.
    path = tmp_path / "jobs.db"
    store = JobRunsLocalStore(path)
    run_id = store.create_run("collect.ibkr_news")
    assert store.finish_run(run_id, status="succeeded", result={
        "news_requests": report(("AAPL", "BRK B")),
    })
    before = path.read_bytes()
    out = read_latest_ibkr_news_diagnostics(path)
    assert out["tickers"] == []
    assert out["omitted_ticker_count"] == 2
    assert out["committed_counts"] == {"articles_inserted": 7}
    assert out["providers"] == [{"provider": "BRFG", "completed": 1}]
    assert path.read_bytes() == before


def test_supervisor_preserves_berkshire_progress_and_result(tmp_path):
    from src.service.news_worker_supervisor import supervise_news

    progress = {"version": 1, "stage": "headlines", "ticker": "BRK B",
                "committed_counts": {"articles_inserted": 7}}
    final = {"status": "succeeded", "news_requests": report(("BRK B",))}
    code = (f"print({'IBKR_NEWS_PROGRESS ' + json.dumps(progress)!r}, flush=True); "
            f"print({json.dumps(final)!r}, flush=True)")
    out = supervise_news([sys.executable, "-u", "-c", code], cwd=tmp_path,
                         timeout_seconds=3, allowed_tickers=("BRK B",))
    assert out["protocol_error"] is False
    assert out["cleanup_complete"] is True
    assert out["progress"]["ticker"] == "BRK B"
    assert json.loads(out["stdout"]) == final
