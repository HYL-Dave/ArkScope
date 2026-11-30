"""Structural regression tests for the SA Alpha Picks extension flow."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BACKGROUND = ROOT / "extensions" / "sa_alpha_picks" / "background.js"
SCRAPER = ROOT / "extensions" / "sa_alpha_picks" / "scrape.js"
RUNNER = ROOT / "tests" / "js" / "run_sa_extension_fixture.mjs"
PROTOCOL_RUNNER = ROOT / "tests" / "js" / "run_sa_extension_protocol_fixture.mjs"
PROTOCOL_FIXTURE = ROOT / "tests" / "fixtures" / "sa_extension" / "run_outcomes.json"
PROTOCOL = ROOT / "extensions" / "sa_alpha_picks" / "extension_run_protocol.js"
FIXTURES = ROOT / "tests" / "fixtures" / "sa_alpha_picks"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _run_scraper(fixture: Path, url: str, *, check: bool = True):
    env = os.environ.copy()
    env["ARKSCOPE_FIXTURE_URL"] = url
    completed = subprocess.run(
        ["node", str(RUNNER), str(fixture), str(SCRAPER)],
        cwd=ROOT,
        env=env,
        check=check,
        capture_output=True,
        text=True,
    )
    return json.loads(completed.stdout) if check else completed


def _run_background_protocol():
    completed = subprocess.run(
        ["node", str(PROTOCOL_RUNNER), str(PROTOCOL_FIXTURE), str(PROTOCOL), str(BACKGROUND)],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(completed.stdout)


def test_portfolio_observation_counts_unparsed_table_and_role_rows(tmp_path):
    for role in (False, True):
        cell = 'div role="gridcell"' if role else "td"
        close = "div" if role else "td"
        def row(values):
            cells = "".join(f"<{cell}>{v}</{close}>" for v in values)
            return '<div role="row">'+cells+'</div>' if role else '<tr>'+cells+'</tr>'
        content = row(["", "QXAT", "01/01/2051", "2%", "Industry", "BUY", "100%"])
        content += row(["", "not a ticker", "bad date", "", "", "", ""])
        html = ('<div role="row"><div role="columnheader">Symbol</div></div>'+content
                if role else '<table><thead><tr><th>Symbol</th></tr></thead><tbody>'+content+'</tbody></table>')
        fixture = tmp_path / ("roles.html" if role else "table.html")
        fixture.write_text(html)
        result = _run_scraper(fixture, "https://seekingalpha.com/alpha-picks/picks/current")
        assert len(result["picks"]) == 1
        assert result["observation"]["visible_data_rows"] == 2
        assert result["observation"]["parsed_count"] == 1
        assert result["observation"]["skipped_count"] == 1
        assert result["observation"]["scope"] == "current"
        assert result["observation"]["observed_at"].endswith("Z")


def test_background_loads_required_runtime_dependencies_before_registering_jobs():
    result = _run_background_protocol()
    manifest = json.loads(
        (ROOT / "extensions" / "sa_alpha_picks" / "manifest.firefox.json").read_text(
            encoding="utf-8"
        )
    )

    assert result["imports"] == [
        "extension_run_protocol.js",
        "extension_diagnostics.js",
        "extension_telemetry.js",
        "company_refresh.js",
        "acquisition_queue.js",
        "acquisition_client.js",
        "article_body_recovery.js",
        "comment_time.js",
        "comment_capture.js",
        "comment_repair.js",
    ]
    assert result["dependencies_before_message_registration"] is True
    assert manifest["background"]["scripts"] == [
        "compat_firefox.js",
        "extension_run_protocol.js",
        "extension_diagnostics.js",
        "extension_telemetry.js",
        "company_refresh.js",
        "acquisition_queue.js",
        "acquisition_client.js",
        "article_body_recovery.js",
        "comment_time.js",
        "comment_capture.js",
        "comment_repair.js",
        "background.js",
    ]


def test_alpha_adapter_carries_nested_detail_and_reconciliation_failures_into_phases():
    result = _run_background_protocol()["alpha"][0]["result"]

    assert result["derived_outcome"] == "degraded"
    assert result["phases"]["article_details"] == {
        "state": "failed",
        "reason_code": "article_detail_failed",
    }
    assert result["phases"]["reconciliation"] == {
        "state": "failed",
        "reason_code": "reconciliation_failed",
    }


def test_market_adapter_preserves_exact_failed_ids_and_stable_reason_codes():
    market_results = _run_background_protocol()["market"]
    result = market_results[0]["result"]

    assert result["derived_outcome"] == "degraded"
    assert [item["news_id"] for item in result["item_outcomes"]] == [
        "opaque-bg-1",
        "opaque-bg-2",
    ]
    assert [item["reason_code"] for item in result["item_outcomes"]] == [
        "access_restricted",
        "detail_timeout",
    ]
    assert market_results[1]["result"]["derived_outcome"] == "failed"
    assert market_results[1]["result"]["phases"]["list_navigation"] == {
        "state": "failed",
        "reason_code": "protocol_invalid",
    }


def test_alpha_picks_flow_waits_for_dom_readiness_not_tab_complete():
    text = _read(BACKGROUND)
    assert "waitForAlphaPicksTableReady" in text
    assert "ALPHA_PICKS_PAGE_TIMEOUT_MS" in text
    assert "waitForTabLoad(tabId, 30000, expectedPathFromUrl(SA_CURRENT_URL))" not in text
    assert "waitForTabLoad(tabId, 30000, expectedPathFromUrl(SA_CLOSED_URL))" not in text


def test_alpha_picks_timeout_reports_actionable_page_diagnostics():
    text = _read(BACKGROUND)
    for marker in (
        "selectorCounts",
        "documentReadyState",
        "bodySnippet",
        "formatAlphaPicksReadinessTimeout",
    ):
        assert marker in text


def test_alpha_picks_scraper_supports_non_table_row_fallback():
    text = _read(SCRAPER)
    assert "collectCandidateRows" in text
    assert "role=\"row\"" in text
    assert "role=\"gridcell\"" in text
    background = _read(BACKGROUND)
    compact = " ".join(background.split())
    assert 'files: ["article_identity.js", "list_comments.js", "scrape_articles_list.js"]' in compact
    assert 'files: ["list_comments.js", "scrape_market_news.js"]' in compact
    assert 'files: ["article_identity.js", "scrape_detail.js"]' in compact


def test_alpha_picks_scraper_parses_live_company_column_shape():
    current = _run_scraper(
        FIXTURES / "current_portfolio_company_column.html",
        "https://seekingalpha.com/alpha-picks/picks/current",
    )
    current = current["picks"]
    removed = _run_scraper(
        FIXTURES / "removed_portfolio_company_column.html",
        "https://seekingalpha.com/alpha-picks/picks/removed",
    )
    removed = removed["picks"]

    assert current == [
        {
            "company": "",
            "symbol": "ACME",
            "picked_date": "2054-07-15",
            "return_pct": 3.12,
            "sector": "Health Care",
            "sa_rating": "STRONG BUY",
            "holding_pct": 0.38,
            "detail_url": "https://seekingalpha.com/alpha-picks/acme-analysis",
            "raw_data": {
                "cells": [
                    "",
                    "ACME",
                    "07/15/2054",
                    "3.12%",
                    "Health Care",
                    "STRONG BUY",
                    "0.38%",
                    "Open",
                ],
                "detail_url": "https://seekingalpha.com/alpha-picks/acme-analysis",
            },
        }
    ]
    assert removed == [
        {
            "company": "",
            "symbol": "EXIT",
            "picked_date": "2052-10-15",
            "closed_date": "2054-07-17",
            "return_pct": 356.94,
            "sector": "Industrials",
            "sa_rating": "HOLD",
            "holding_pct": None,
            "detail_url": "https://seekingalpha.com/alpha-picks/exit-analysis",
            "raw_data": {
                "cells": [
                    "",
                    "EXIT",
                    "10/15/2052",
                    "07/17/2054",
                    "356.94%",
                    "Industrials",
                    "HOLD",
                    "Open",
                ],
                "detail_url": "https://seekingalpha.com/alpha-picks/exit-analysis",
            },
        },
        {
            "company": "",
            "symbol": "QXAX",
            "picked_date": "2050-11-15",
            "closed_date": "2052-10-30",
            "return_pct": 301.41,
            "sector": "Information Technology",
            "sa_rating": "HOLD",
            "holding_pct": None,
            "detail_url": "https://seekingalpha.com/alpha-picks/qxax-exit-analysis",
            "raw_data": {
                "cells": [
                    "",
                    "QXAX*",
                    "11/15/2050",
                    "10/30/2052",
                    "301.41%",
                    "Information Technology",
                    "HOLD",
                    "Open",
                ],
                "detail_url": "https://seekingalpha.com/alpha-picks/qxax-exit-analysis",
            },
        },
    ]


def test_alpha_picks_scraper_fails_closed_when_visible_rows_parse_to_zero(tmp_path):
    fixture = tmp_path / "unparseable-portfolio.html"
    fixture.write_text(
        """<table><tbody><tr>
        <td></td><td>not a ticker</td><td>not a date</td>
        <td>n/a</td><td>Unknown</td><td>n/a</td>
        </tr></tbody></table>""",
        encoding="utf-8",
    )

    completed = _run_scraper(
        fixture,
        "https://seekingalpha.com/alpha-picks/picks/current",
        check=False,
    )

    assert completed.returncode != 0
    assert "rows were present but none could be parsed" in completed.stderr
