"""
Tests for Seeking Alpha Alpha Picks integration (Phase 11c).

Unit tests mock Playwright and DAL. Integration tests require:
    pip install playwright && playwright install chromium
"""

from __future__ import annotations

import inspect
import json
import os
import sys
import tempfile
from types import SimpleNamespace
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch, PropertyMock

import pytest

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from src.tools.sa_tools import (
    get_sa_alpha_picks,
    get_sa_pick_detail,
    refresh_sa_alpha_picks,
    get_sa_market_news,
    _is_sa_enabled,
)
from src.tools.data_access import DataAccessLayer, _sanitize_sa_comments_count
from src.tools.backends.local_capabilities import LocalDataCapabilities
from src.tools.backends.sa_capture_backend import (
    SACaptureBackend,
    _plan_comment_duplicate_cleanup,
    _prepare_comments_for_upsert,
)
from src.tools.registry import create_default_registry
from tests.sa_scope_fixtures import accepted_article_scope


# ============================================================
# Config guard
# ============================================================

class TestSAConfig:
    def test_disabled_returns_message(self):
        """When SA is disabled, tools return informational message."""
        with patch("src.tools.sa_tools._is_sa_enabled", return_value=False):
            result = get_sa_alpha_picks(MagicMock())
            assert "message" in result
            assert "not enabled" in result["message"].lower()

    def test_enabled_with_config(self):
        """Config guard reads sa_enabled from AgentConfig."""
        with patch("src.tools.sa_tools._is_sa_enabled", return_value=True), \
             patch("src.tools.sa_tools._get_client") as mock_client:
            mock_instance = MagicMock()
            mock_instance.get_portfolio.return_value = {
                "current": [], "closed": [],
                "freshness": {"current": {"ok": True}, "closed": {"ok": True}},
                "is_partial": False,
            }
            mock_client.return_value = mock_instance
            result = get_sa_alpha_picks(MagicMock())
            assert "message" not in result


# ============================================================
# Client extension-backed behavior
# ============================================================

class TestClientNoSession:
    def test_client_works_without_session_file(self):
        """Client no longer requires session_file parameter."""
        from data_sources.sa_alpha_picks_client import SAAlphaPicksClient
        client = SAAlphaPicksClient(dal=MagicMock())
        # Should not raise
        assert client._dal is not None

    def test_refresh_returns_hint(self):
        """refresh_portfolio returns refresh_hint for extension."""
        from data_sources.sa_alpha_picks_client import SAAlphaPicksClient
        dal = MagicMock()
        dal.get_sa_refresh_meta.return_value = {}
        dal.get_sa_portfolio.return_value = []
        client = SAAlphaPicksClient(dal=dal)
        result = client.refresh_portfolio()
        assert "refresh_hint" in result
        assert "extension" in result["refresh_hint"].lower()

    def test_stale_warning_when_cache_old(self):
        """get_portfolio returns stale_warning when cache exceeds TTL."""
        from data_sources.sa_alpha_picks_client import SAAlphaPicksClient
        dal = MagicMock()
        old_time = (datetime.now(timezone.utc) - timedelta(hours=48)).isoformat()
        dal.get_sa_refresh_meta.return_value = {
            "current": {"ok": True, "last_success_at": old_time},
            "closed": {"ok": True, "last_success_at": old_time},
        }
        dal.get_sa_portfolio.return_value = []
        client = SAAlphaPicksClient(dal=dal, cache_hours=24)
        result = client.get_portfolio()
        assert "stale_warning" in result
        assert "48h" in result["stale_warning"]

    def test_no_stale_warning_when_fresh(self):
        """get_portfolio has no stale_warning when cache is fresh."""
        from data_sources.sa_alpha_picks_client import SAAlphaPicksClient
        dal = MagicMock()
        fresh_time = datetime.now(timezone.utc).isoformat()
        dal.get_sa_refresh_meta.return_value = {
            "current": {"ok": True, "last_success_at": fresh_time},
            "closed": {"ok": True, "last_success_at": fresh_time},
        }
        dal.get_sa_portfolio.return_value = []
        client = SAAlphaPicksClient(dal=dal, cache_hours=24)
        result = client.get_portfolio()
        assert "stale_warning" not in result


# ============================================================
# Native host message handling
# ============================================================

class TestNativeHost:
    def test_handle_refresh_calls_dal(self):
        """Native host handle_message calls DAL.apply_sa_refresh."""
        sys.path.insert(0, str(project_root))
        from src.sa_native_host import handle_message

        with patch("src.tools.data_access.DataAccessLayer") as MockDAL:
            mock_dal = MagicMock()
            mock_dal.apply_sa_refresh.return_value = 3
            MockDAL.return_value = mock_dal

            picks = [
                {"symbol": "ACME", "company": "Acme Corp"},
                {"symbol": "BETA", "company": "Beta Inc"},
                {"symbol": "GAMA", "company": "Gamma Sys"},
            ]
            result = handle_message({
                "action": "refresh",
                "scope": "current",
                "picks": picks,
                "batch_ts": "2025-03-15T10:00:00Z",
            })

            assert result["status"] == "ok"
            assert result["count"] == 3
            mock_dal.apply_sa_refresh.assert_called_once()
            # Verify portfolio_status was injected
            call_picks = mock_dal.apply_sa_refresh.call_args[1].get("picks") or mock_dal.apply_sa_refresh.call_args[0][1]
            for p in call_picks:
                assert p["portfolio_status"] == "current"
                assert p["is_stale"] is False

    def test_handle_failure_records_meta(self):
        """Native host records failure via DAL."""
        from src.sa_native_host import handle_message

        with patch("src.tools.data_access.DataAccessLayer") as MockDAL:
            mock_dal = MagicMock()
            MockDAL.return_value = mock_dal

            result = handle_message({
                "action": "refresh_failure",
                "scope": "closed",
                "error": "paywall detected",
                "batch_ts": "2025-03-15T10:00:00Z",
            })

            assert result["status"] == "ok"
            assert result["recorded_failure"] is True
            mock_dal.record_sa_refresh_failure.assert_called_once()

    def test_handle_ping(self):
        """Native host responds to ping."""
        from src.sa_native_host import handle_message

        with patch("src.tools.data_access.DataAccessLayer"):
            result = handle_message({"action": "ping"})
            assert result["status"] == "ok"
            assert result["project_root"] == str(project_root)

    def test_batch_ts_z_suffix_parsed(self):
        """JS Date.toISOString() Z suffix is parsed correctly."""
        from src.sa_native_host import handle_message

        with patch("src.tools.data_access.DataAccessLayer") as MockDAL:
            mock_dal = MagicMock()
            mock_dal.apply_sa_refresh.return_value = 0
            MockDAL.return_value = mock_dal

            # Should not raise ValueError on Z suffix
            result = handle_message({
                "action": "refresh",
                "scope": "current",
                "picks": [],
                "batch_ts": "2025-03-15T10:00:00.000Z",
            })
            assert result["status"] == "ok"

    def test_detail_url_in_raw_data_survives_dal(self):
        """Extension pick with raw_data.detail_url is passed through to DAL."""
        from src.sa_native_host import handle_message

        with patch("src.tools.data_access.DataAccessLayer") as MockDAL:
            mock_dal = MagicMock()
            mock_dal.apply_sa_refresh.return_value = 1
            MockDAL.return_value = mock_dal

            # Simulates scrape.js output shape: detail_url in both top-level and raw_data
            picks = [{
                "symbol": "ACME",
                "company": "Acme Corp",
                "detail_url": "https://seekingalpha.com/alpha-picks/acme-123",
                "raw_data": {
                    "cells": ["Acme Corp", "ACME"],
                    "detail_url": "https://seekingalpha.com/alpha-picks/acme-123",
                },
            }]
            handle_message({
                "action": "refresh",
                "scope": "current",
                "picks": picks,
                "batch_ts": "2025-03-15T10:00:00Z",
            })

            # Verify the pick passed to DAL has raw_data.detail_url intact
            call_picks = mock_dal.apply_sa_refresh.call_args[1].get("picks") or mock_dal.apply_sa_refresh.call_args[0][1]
            assert call_picks[0]["raw_data"]["detail_url"] == "https://seekingalpha.com/alpha-picks/acme-123"

    def test_closed_refresh_rejects_current_page_payload(self):
        """Native host refuses to persist current-shaped rows as closed picks."""
        from src.sa_native_host import handle_message

        with patch("src.tools.data_access.DataAccessLayer") as MockDAL:
            mock_dal = MagicMock()
            MockDAL.return_value = mock_dal

            result = handle_message({
                "action": "refresh",
                "scope": "closed",
                "batch_ts": "2054-05-17T12:00:00Z",
                "picks": [{
                    "symbol": "QXAS",
                    "picked_date": "2054-05-15",
                    "return_pct": 1.73,
                    "holding_pct": 0.40,
                    "raw_data": {
                        "cells": ["QXAS", "05/15/2054", "1.73%", "Information Technology", "STRONG BUY", "0.40%"],
                        "detail_url": "https://seekingalpha.com/symbol/qxas#source=first_level_url%3Aalpha-picks%7Csection_asset%3Acurrent",
                    },
                }],
            })

            assert result["status"] == "error"
            assert "scope mismatch" in result["error"]
            assert "QXAS:current" in result["error"]
            mock_dal.apply_sa_refresh.assert_not_called()
            mock_dal.record_sa_refresh_failure.assert_called_once()

    def test_current_refresh_rejects_closed_page_payload(self):
        """Native host refuses to persist closed-shaped rows as current picks."""
        from src.sa_native_host import handle_message

        with patch("src.tools.data_access.DataAccessLayer") as MockDAL:
            mock_dal = MagicMock()
            MockDAL.return_value = mock_dal

            result = handle_message({
                "action": "refresh",
                "scope": "current",
                "batch_ts": "2026-05-17T12:00:00Z",
                "picks": [{
                    "symbol": "ACME",
                    "picked_date": "2026-05-01",
                    "closed_date": "2026-05-15",
                    "return_pct": 5.25,
                    "raw_data": {
                        "cells": ["ACME", "05/01/2026", "05/15/2026", "5.25%", "Technology", "BUY"],
                    },
                }],
            })

            assert result["status"] == "error"
            assert "scope mismatch" in result["error"]
            assert "ACME:closed" in result["error"]
            mock_dal.apply_sa_refresh.assert_not_called()
            mock_dal.record_sa_refresh_failure.assert_called_once()

    def test_closed_refresh_accepts_closed_page_payload(self):
        """Closed-shaped rows still persist through the normal refresh path."""
        from src.sa_native_host import handle_message

        with patch("src.tools.data_access.DataAccessLayer") as MockDAL:
            mock_dal = MagicMock()
            mock_dal.apply_sa_refresh.return_value = 1
            MockDAL.return_value = mock_dal

            result = handle_message({
                "action": "refresh",
                "scope": "closed",
                "batch_ts": "2026-05-17T12:00:00Z",
                "picks": [{
                    "symbol": "ACME",
                    "picked_date": "2026-05-01",
                    "closed_date": "2026-05-15",
                    "return_pct": 5.25,
                    "raw_data": {
                        "cells": ["ACME", "05/01/2026", "05/15/2026", "5.25%", "Technology", "BUY"],
                    },
                }],
            })

            assert result["status"] == "ok"
            assert result["count"] == 1
            mock_dal.apply_sa_refresh.assert_called_once()
            call_picks = mock_dal.apply_sa_refresh.call_args[1].get("picks")
            assert call_picks[0]["closed_date"] == "2026-05-15"

    def test_refresh_scope_accepts_live_leading_company_cell_shapes(self):
        from src.sa_native_host import handle_message

        payloads = (
            (
                "current",
                {
                    "symbol": "ACME",
                    "picked_date": "2026-07-15",
                    "return_pct": 3.12,
                    "holding_pct": 0.38,
                    "raw_data": {
                        "cells": [
                            "",
                            "ACME",
                            "07/15/2026",
                            "3.12%",
                            "Health Care",
                            "STRONG BUY",
                            "0.38%",
                            "Open",
                        ]
                    },
                },
            ),
            (
                "closed",
                {
                    "symbol": "EXIT",
                    "picked_date": "2024-10-15",
                    "closed_date": "2026-07-17",
                    "return_pct": 356.94,
                    "raw_data": {
                        "cells": [
                            "",
                            "EXIT",
                            "10/15/2024",
                            "07/17/2026",
                            "356.94%",
                            "Industrials",
                            "HOLD",
                            "Open",
                        ]
                    },
                },
            ),
        )

        with patch("src.tools.data_access.DataAccessLayer") as MockDAL:
            mock_dal = MagicMock()
            mock_dal.apply_sa_refresh.return_value = 1
            MockDAL.return_value = mock_dal

            results = [
                handle_message(
                    {
                        "action": "refresh",
                        "scope": scope,
                        "batch_ts": "2026-07-18T18:00:00Z",
                        "picks": [pick],
                    }
                )
                for scope, pick in payloads
            ]

        assert [result["status"] for result in results] == ["ok", "ok"]
        assert mock_dal.apply_sa_refresh.call_count == 2


# ============================================================
# SA Alpha Picks storage contract
# ============================================================

class TestSAAlphaPicksStorageContract:
    def test_local_schema_preserves_dual_tab_membership_and_closed_date(self):
        """Schema models SA's source quirk: same pick may be current and closed."""
        from src.sa_capture_store import _SCHEMA

        assert "closed_date         TEXT" in _SCHEMA
        assert "idx_sa_picks_current_unique" in _SCHEMA
        assert "WHERE portfolio_status = 'current'" in _SCHEMA
        assert "idx_sa_picks_closed_unique" in _SCHEMA
        assert "closed_date)" in _SCHEMA
        assert "WHERE portfolio_status = 'closed'" in _SCHEMA



class TestToolStalePassThrough:
    def test_stale_warning_passed_to_tool_response(self):
        """get_sa_alpha_picks passes through stale_warning from client."""
        with patch("src.tools.sa_tools._is_sa_enabled", return_value=True), \
             patch("src.tools.sa_tools._get_client") as mock_client:
            mock_instance = MagicMock()
            mock_instance.get_portfolio.return_value = {
                "current": [], "closed": [],
                "freshness": {"current": {"ok": True}, "closed": {"ok": True}},
                "is_partial": False,
                "stale_warning": "Data is 48h old. Click SA extension.",
            }
            mock_client.return_value = mock_instance
            result = get_sa_alpha_picks(MagicMock())
            assert "stale_warning" in result
            assert "48h" in result["stale_warning"]


# ============================================================
# Detail key resolution
# ============================================================

class TestDetailKeyResolution:
    def test_single_pick_returns_detail(self):
        """Single current pick is returned directly."""
        dal = MagicMock()
        dal.get_sa_pick_detail.return_value = {
            "symbol": "NVDA", "picked_date": "2025-01-15",
            "portfolio_status": "current", "company": "NVIDIA",
        }
        with patch("src.tools.sa_tools._is_sa_enabled", return_value=True), \
             patch("src.tools.sa_tools._get_client") as mock_client:
            mock_instance = MagicMock()
            mock_instance.get_pick_detail.return_value = dal.get_sa_pick_detail.return_value
            mock_client.return_value = mock_instance
            result = get_sa_pick_detail(dal, symbol="NVDA")
            assert result["symbol"] == "NVDA"

    def test_closed_only_returns_hint(self):
        """Symbol only in closed returns hint with picked_date."""
        dal = MagicMock()
        dal.get_sa_portfolio.return_value = [
            {"symbol": "QXCB", "picked_date": "2024-11-20", "portfolio_status": "closed"},
        ]
        with patch("src.tools.sa_tools._is_sa_enabled", return_value=True), \
             patch("src.tools.sa_tools._get_client") as mock_client:
            mock_instance = MagicMock()
            mock_instance.get_pick_detail.return_value = None
            mock_client.return_value = mock_instance
            result = get_sa_pick_detail(dal, symbol="QXCB")
            assert result.get("hint") is not None
            assert "closed" in result["hint"].lower()


# ============================================================
# Stale reconciliation
# ============================================================

class TestStaleReconciliation:
    def test_refresh_marks_missing_as_stale(self):
        """Reconciliation marks old picks not in new set as stale."""
        from src.tools.data_access import DataAccessLayer
        dal = DataAccessLayer.__new__(DataAccessLayer)
        dal._backend = MagicMock()

        old_picks = [
            {"symbol": "NVDA", "picked_date": "2025-01-15", "is_stale": False},
            {"symbol": "QXCB", "picked_date": "2024-11-20", "is_stale": False},
        ]
        new_picks = [
            {"symbol": "NVDA", "picked_date": "2025-01-15"},
        ]

        result = dal._reconcile_sa_file_stale(old_picks, new_picks)
        symbols = {(r["symbol"], r["is_stale"]) for r in result}
        assert ("NVDA", False) in symbols
        assert ("QXCB", True) in symbols

    def test_stale_restored_on_reappear(self):
        """Previously stale pick becomes non-stale when it reappears."""
        from src.tools.data_access import DataAccessLayer
        dal = DataAccessLayer.__new__(DataAccessLayer)
        dal._backend = MagicMock()

        old_picks = [
            {"symbol": "NVDA", "picked_date": "2025-01-15", "is_stale": True},
        ]
        new_picks = [
            {"symbol": "NVDA", "picked_date": "2025-01-15"},
        ]

        result = dal._reconcile_sa_file_stale(old_picks, new_picks)
        assert len(result) == 1
        assert result[0]["symbol"] == "NVDA"
        assert result[0]["is_stale"] is False


# ============================================================
# DAL dual backend
# ============================================================

class TestDALDualBackend:
    def test_file_backend_uses_json(self):
        """File backend reads from JSON files."""
        from src.tools.data_access import DataAccessLayer
        with tempfile.TemporaryDirectory() as tmpdir:
            cache_dir = Path(tmpdir) / "data" / "cache" / "seeking_alpha"
            cache_dir.mkdir(parents=True)

            # Write test data
            with open(cache_dir / "portfolio_current.json", "w") as f:
                json.dump([
                    {"symbol": "ACME", "picked_date": "2025-01-15",
                     "portfolio_status": "current", "is_stale": False},
                ], f)

            dal = DataAccessLayer.__new__(DataAccessLayer)
            dal._backend = MagicMock()
            dal._SA_CACHE_DIR = cache_dir

            result = dal._load_sa_file_cache("current")
            assert len(result) == 1
            assert result[0]["symbol"] == "ACME"

    def test_file_stale_in_same_file(self):
        """Stale rows stay in portfolio_current.json with is_stale=True."""
        from src.tools.data_access import DataAccessLayer
        with tempfile.TemporaryDirectory() as tmpdir:
            cache_dir = Path(tmpdir) / "data" / "cache" / "seeking_alpha"
            cache_dir.mkdir(parents=True)

            with open(cache_dir / "portfolio_current.json", "w") as f:
                json.dump([
                    {"symbol": "ACME", "picked_date": "2025-01-15",
                     "portfolio_status": "current", "is_stale": False},
                    {"symbol": "GONE", "picked_date": "2024-06-01",
                     "portfolio_status": "current", "is_stale": True},
                ], f)

            dal = DataAccessLayer.__new__(DataAccessLayer)
            dal._backend = MagicMock()
            dal._SA_CACHE_DIR = cache_dir

            # Default: exclude stale
            result = dal._load_sa_file_cache("current", include_stale=False)
            assert len(result) == 1
            assert result[0]["symbol"] == "ACME"

            # Include stale
            result = dal._load_sa_file_cache("current", include_stale=True)
            assert len(result) == 2

    def test_refresh_meta_records_failure(self):
        """Failure meta preserves last_success_at."""
        from src.tools.data_access import DataAccessLayer
        with tempfile.TemporaryDirectory() as tmpdir:
            cache_dir = Path(tmpdir) / "data" / "cache" / "seeking_alpha"
            cache_dir.mkdir(parents=True)

            # Write initial success meta
            with open(cache_dir / "meta.json", "w") as f:
                json.dump({
                    "current": {
                        "last_attempt_at": "2025-01-10T00:00:00+00:00",
                        "last_success_at": "2025-01-10T00:00:00+00:00",
                        "snapshot_ts": "2025-01-10T00:00:00+00:00",
                        "row_count": 40,
                        "ok": True,
                        "last_error": None,
                    }
                }, f)

            dal = DataAccessLayer.__new__(DataAccessLayer)
            dal._backend = MagicMock()
            dal._SA_CACHE_DIR = cache_dir

            # Record failure
            now = datetime.now(tz=timezone.utc)
            dal._save_sa_file_meta(
                scope="current", attempt_ts=now,
                snapshot_ts=None, row_count=None,
                ok=False, error="paywall detected",
            )

            # Verify: last_success_at preserved, ok=False
            with open(cache_dir / "meta.json") as f:
                meta = json.load(f)
            assert meta["current"]["ok"] is False
            assert meta["current"]["last_error"] == "paywall detected"
            assert meta["current"]["last_success_at"] == "2025-01-10T00:00:00+00:00"
            assert meta["current"]["row_count"] == 40

    def test_is_partial_false_when_both_ok(self):
        """is_partial is False when both scopes report ok=True."""
        meta = {
            "current": {"ok": True, "last_success_at": "2025-01-10T00:00:00+00:00"},
            "closed": {"ok": True, "last_success_at": "2025-01-10T00:00:00+00:00"},
        }
        is_partial = not (
            meta.get("current", {}).get("ok", False)
            and meta.get("closed", {}).get("ok", False)
        )
        assert is_partial is False

    def test_is_partial_true_when_one_fails(self):
        """is_partial is True when one scope fails."""
        meta = {
            "current": {"ok": True},
            "closed": {"ok": False, "last_error": "paywall"},
        }
        is_partial = not (
            meta.get("current", {}).get("ok", False)
            and meta.get("closed", {}).get("ok", False)
        )
        assert is_partial is True


# ============================================================
# Ticker sync retirement
# ============================================================

class TestTickerSync:
    def test_current_refresh_never_calls_or_writes_tickers_core(self):
        import src.sa_native_host as host

        events = []

        class FakeDal:
            def apply_sa_refresh(self, **kwargs):
                events.append(("capture", kwargs))
                return 1

            def reconcile_sa_articles(self, **kwargs):
                events.append(("reconcile", kwargs))
                return {"status": "ok", "enrichment": []}

            def record_sa_refresh_failure(self, *args, **kwargs):
                raise AssertionError("refresh must not record a failure")

        real_open = open
        write_attempts = []

        def fail_writes(path, mode="r", *args, **kwargs):
            if any(flag in mode for flag in ("w", "a", "x", "+")):
                write_attempts.append((os.fspath(path), mode))
                raise AssertionError("refresh attempted a filesystem write")
            return real_open(path, mode, *args, **kwargs)

        with patch("builtins.open", side_effect=fail_writes), patch(
            "os.replace", side_effect=AssertionError("refresh attempted os.replace")
        ) as replace:
            result = host._handle_refresh(
                FakeDal(),
                "current",
                [{"symbol": "QXAE", "picked_date": "2054-07-15"}],
                datetime(2054, 7, 19, tzinfo=timezone.utc),
            )

        assert [event[0] for event in events] == ["capture", "reconcile"]
        assert result["status"] == "ok"
        assert result["count"] == 1
        assert result["reconciliation"]["status"] == "ok"
        assert write_attempts == []
        replace.assert_not_called()

    def test_refresh_portfolio_signature_has_no_sync_tickers_escape_hatch(self):
        from data_sources.sa_alpha_picks_client import SAAlphaPicksClient

        signature = inspect.signature(SAAlphaPicksClient.refresh_portfolio)
        refresh_source = inspect.getsource(SAAlphaPicksClient.refresh_portfolio)
        class_source = inspect.getsource(SAAlphaPicksClient)

        assert "sync_tickers" not in signature.parameters
        assert "sync_tickers" not in refresh_source
        assert not hasattr(SAAlphaPicksClient, "sync_tickers_to_collection")
        assert "sync_tickers_to_collection" not in class_source


# ============================================================
# Tool functions
# ============================================================

class TestToolFunctions:
    def test_get_picks_disabled(self):
        """Disabled SA returns message, not error."""
        with patch("src.tools.sa_tools._is_sa_enabled", return_value=False):
            result = get_sa_alpha_picks(MagicMock())
            assert "message" in result

    def test_refresh_disabled(self):
        """Disabled SA refresh returns message."""
        with patch("src.tools.sa_tools._is_sa_enabled", return_value=False):
            result = refresh_sa_alpha_picks(MagicMock())
            assert "message" in result

    def test_get_market_news_disabled(self):
        """Disabled SA market-news returns message."""
        with patch("src.tools.sa_tools._is_sa_enabled", return_value=False):
            result = get_sa_market_news(MagicMock())
            assert "message" in result

    def test_get_market_news_enabled(self):
        """Market-news tool reads from DAL when SA is enabled."""
        dal = MagicMock()
        dal.get_sa_market_news.return_value = [
            {"news_id": "123", "title": "Fed update", "tickers": ["SPY"]},
        ]
        with patch("src.tools.sa_tools._is_sa_enabled", return_value=True):
            result = get_sa_market_news(dal, ticker="spy", keyword="Fed", limit=5)

        assert result["count"] == 1
        assert result["items"][0]["news_id"] == "123"
        dal.get_sa_market_news.assert_called_once_with(
            ticker="spy", keyword="Fed", limit=5
        )

    def test_filter_by_sector(self):
        """Sector filter works on returned picks."""
        with patch("src.tools.sa_tools._is_sa_enabled", return_value=True), \
             patch("src.tools.sa_tools._get_client") as mock_client:
            mock_instance = MagicMock()
            mock_instance.get_portfolio.return_value = {
                "current": [
                    {"symbol": "ACME", "sector": "Technology"},
                    {"symbol": "BETA", "sector": "Healthcare"},
                ],
                "closed": [],
                "freshness": {"current": {"ok": True}, "closed": {"ok": True}},
                "is_partial": False,
            }
            mock_client.return_value = mock_instance

            result = get_sa_alpha_picks(MagicMock(), sector="Tech")
            assert len(result["current"]) == 1
            assert result["current"][0]["symbol"] == "ACME"


# ============================================================
# Bridge integration
# ============================================================

class TestBridgeIntegration:
    def test_sa_tool_names_in_registry(self):
        """SA tool names should exist in registry."""
        registry = create_default_registry()
        names = registry.list_names()
        assert "get_sa_alpha_picks" in names
        assert "get_sa_pick_detail" in names
        assert "refresh_sa_alpha_picks" in names
        assert "get_sa_article_review" in names
        assert "get_sa_article_review_evidence" in names
        assert "get_sa_article_research" in names
        assert "get_sa_market_news" in names
        assert "list_high_value_comments" in names

    @pytest.mark.parametrize("channel", ["openai", "anthropic", "chatgpt", "claude"])
    def test_research_reads_selected_market_news_by_exact_id(self, channel, tmp_path, monkeypatch):
        import asyncio
        from contextlib import closing
        from tests.test_freshness_tool_channels import invoke
        from tests.test_sa_feed import _dal, _seed
        from tests.test_sec_research_tool_adapters import unwrap

        db = tmp_path / "sa.db"
        _seed(db)
        dal, _ = _dal(db)
        monkeypatch.setattr("src.tools.sa_tools._is_sa_enabled", lambda: True)
        with closing(asyncio.new_event_loop()) as loop:
            result = unwrap(loop.run_until_complete(invoke(channel, "get_sa_feed", {"news_id": "N1"}, dal)))
            blank = unwrap(loop.run_until_complete(invoke(channel, "get_sa_feed", {"news_id":"", "ticker":"NVDA"}, dal)))
            first = unwrap(loop.run_until_complete(invoke(channel, "get_sa_feed", {"news_id":"N1", "snapshot_id":""}, dal)))
        assert result["news_id"] == "N1" and result["text"].endswith("Detail body.")
        assert blank["total"] == 2 and first["text"] == result["text"]
        assert result["next_offset"] is None
        dal.get_sa_market_news.assert_not_called()


# ============================================================
# Phase 11c-v2: Detail report persistence contract
# ============================================================

class TestSaveDetailContract:
    def test_db_success_returns_true(self):
        """save_sa_pick_detail returns True when DB update succeeds."""
        from src.tools.data_access import DataAccessLayer
        dal = DataAccessLayer.__new__(DataAccessLayer)
        dal._backend = MagicMock(spec=LocalDataCapabilities)
        dal._backend.update_sa_pick_detail.return_value = True
        dal._SA_CACHE_DIR = Path(tempfile.mkdtemp()) / "sa"

        result = dal.save_sa_pick_detail("NVDA", "2025-11-15", "# Report\nContent")
        assert result is True
        dal._backend.update_sa_pick_detail.assert_called_once()

    def test_db_failure_returns_false(self):
        """save_sa_pick_detail returns False when DB row not found (not masked by file save)."""
        from src.tools.data_access import DataAccessLayer
        dal = DataAccessLayer.__new__(DataAccessLayer)
        dal._backend = MagicMock(spec=LocalDataCapabilities)
        dal._backend.update_sa_pick_detail.return_value = False  # No row found
        dal._SA_CACHE_DIR = Path(tempfile.mkdtemp()) / "sa"

        result = dal.save_sa_pick_detail("NVDA", "2025-11-15", "# Report")
        assert result is False  # DB failure takes precedence over file success

    def test_db_exception_returns_false(self):
        """save_sa_pick_detail returns False when DB throws exception."""
        from src.tools.data_access import DataAccessLayer
        dal = DataAccessLayer.__new__(DataAccessLayer)
        dal._backend = MagicMock(spec=LocalDataCapabilities)
        dal._backend.update_sa_pick_detail.side_effect = RuntimeError("conn lost")
        dal._SA_CACHE_DIR = Path(tempfile.mkdtemp()) / "sa"

        result = dal.save_sa_pick_detail("NVDA", "2025-11-15", "# Report")
        assert result is False


class TestGetDetailFileMerge:
    def test_file_detail_merged_with_portfolio_row(self):
        """get_sa_pick_detail file-only + picked_date merges portfolio metadata."""
        from src.tools.data_access import DataAccessLayer

        dal = DataAccessLayer.__new__(DataAccessLayer)
        dal._backend = MagicMock()
        dal._backend.get_sa_pick_detail.return_value = None
        dal._SA_CACHE_DIR = Path(tempfile.mkdtemp()) / "sa"

        # Mock file loaders
        dal._load_sa_file_detail = MagicMock(return_value={
            "detail_report": "# Analysis\nContent here",
            "detail_fetched_at": "2025-03-10T10:00:00+00:00",
        })
        dal._load_sa_file_cache = MagicMock(side_effect=lambda status, **kw: [
            {"symbol": "NVDA", "picked_date": "2025-11-15",
             "return_pct": 42.3, "sector": "Technology",
             "sa_rating": "STRONG BUY", "portfolio_status": "current"},
        ] if status == "current" else [])

        result = dal.get_sa_pick_detail("NVDA", "2025-11-15")
        assert result is not None
        assert result.get("detail_report") == "# Analysis\nContent here"
        assert result.get("return_pct") == 42.3
        assert result.get("sector") == "Technology"
        assert result.get("sa_rating") == "STRONG BUY"

    def test_file_detail_only_when_no_portfolio_row(self):
        """get_sa_pick_detail returns detail-only when portfolio row missing."""
        from src.tools.data_access import DataAccessLayer

        dal = DataAccessLayer.__new__(DataAccessLayer)
        dal._backend = MagicMock()
        dal._backend.get_sa_pick_detail.return_value = None
        dal._SA_CACHE_DIR = Path(tempfile.mkdtemp()) / "sa"

        dal._load_sa_file_detail = MagicMock(return_value={
            "detail_report": "# Report",
        })
        dal._load_sa_file_cache = MagicMock(return_value=[])

        result = dal.get_sa_pick_detail("NVDA", "2025-11-15")
        assert result is not None
        assert result.get("detail_report") is None
        assert result["body_quality"]["reason_code"] == "sa_article_body_metadata_only"


class TestDataAccessMarketNews:
    @staticmethod
    def _recovery_dal(tmp_path, monkeypatch):
        dal = DataAccessLayer.__new__(DataAccessLayer)
        dal._backend = SACaptureBackend(
            sa_db=str(tmp_path / "sa_capture.db"),
            market_db=str(tmp_path / "market_data.db"),
        )
        return dal

    @staticmethod
    def _insert_recovery_news(dal, news_id, published_at, *, body=None):
        dal._backend.upsert_sa_market_news(
            [
                {
                    "news_id": news_id,
                    "url": f"https://seekingalpha.com/news/{news_id}",
                    "title": f"Licensed title {news_id}",
                    "published_at": published_at,
                    "published_text": None,
                    "tickers": [],
                    "category": None,
                    "summary": "Licensed summary",
                    "comments_count": 0,
                    "raw_data": {"private": "source"},
                }
            ]
        )
        if body is not None:
            assert dal.save_sa_market_news_detail(news_id, body) is True

    def test_save_sa_market_news_normalizes_items(self):
        """Market-news persistence normalizes IDs, tickers, and comment counts."""
        dal = DataAccessLayer.__new__(DataAccessLayer)
        dal._backend = MagicMock(spec=LocalDataCapabilities)
        dal._backend.upsert_sa_market_news.return_value = 1
        dal._backend.query_sa_market_news_need_detail.return_value = [
            {"news_id": "1234567-fed-update", "url": "https://seekingalpha.com/news/1234567-fed-update"}
        ]

        result = dal.save_sa_market_news([
            {
                "url": "https://seekingalpha.com/news/1234567-fed-update",
                "title": "Fed update",
                "tickers": ["spy", "SPY", " qqq "],
                "comments_count": "7",
            }
        ])

        assert result == {
            "status": "ok",
            "saved": 1,
            "need_detail": [
                {"news_id": "1234567-fed-update", "url": "https://seekingalpha.com/news/1234567-fed-update"}
            ],
            "need_detail_current": [
                {"news_id": "1234567-fed-update", "url": "https://seekingalpha.com/news/1234567-fed-update"}
            ],
            "need_detail_backfill": [],
        }
        persisted = dal._backend.upsert_sa_market_news.call_args.args[0]
        assert persisted[0]["news_id"] == "1234567-fed-update"
        assert persisted[0]["tickers"] == ["SPY", "QQQ"]
        assert persisted[0]["comments_count"] == 7
        dal._backend.query_sa_market_news_need_detail.assert_called_once()

    def test_save_sa_market_news_includes_backfill_candidates(self):
        """Market-news save can append backlog detail candidates without duplicates."""
        dal = DataAccessLayer.__new__(DataAccessLayer)
        dal._backend = MagicMock(spec=LocalDataCapabilities)
        dal._backend.upsert_sa_market_news.return_value = 2
        dal._backend.query_sa_market_news_need_detail.side_effect = [
            [{"news_id": "123", "url": "https://seekingalpha.com/news/123"}],
            [
                {"news_id": "123", "url": "https://seekingalpha.com/news/123"},
                {"news_id": "456", "url": "https://seekingalpha.com/news/456"},
            ],
        ]

        result = dal.save_sa_market_news(
            [
                {"news_id": "123", "url": "https://seekingalpha.com/news/123", "title": "Fed update"},
                {"news_id": "789", "url": "https://seekingalpha.com/news/789", "title": "Oil update"},
            ],
            detail_backfill_limit=5,
        )

        assert result == {
            "status": "ok",
            "saved": 2,
            "need_detail": [
                {"news_id": "123", "url": "https://seekingalpha.com/news/123"},
                {"news_id": "456", "url": "https://seekingalpha.com/news/456"},
            ],
            "need_detail_current": [
                {"news_id": "123", "url": "https://seekingalpha.com/news/123"},
            ],
            "need_detail_backfill": [
                {"news_id": "123", "url": "https://seekingalpha.com/news/123"},
                {"news_id": "456", "url": "https://seekingalpha.com/news/456"},
            ],
        }
        assert dal._backend.query_sa_market_news_need_detail.call_count == 2
        current_call = dal._backend.query_sa_market_news_need_detail.call_args_list[0]
        backlog_call = dal._backend.query_sa_market_news_need_detail.call_args_list[1]
        assert current_call.args[0] == ["123", "789"]
        assert backlog_call.kwargs["news_ids"] is None
        assert backlog_call.kwargs["exclude_news_ids"] == ["123", "789"]
        assert backlog_call.kwargs["limit"] == 5
        assert backlog_call.kwargs["published_within_hours"] == 24

    def test_save_sa_market_news_respects_current_limit(self):
        """Market-news save forwards a separate current-detail quota."""
        dal = DataAccessLayer.__new__(DataAccessLayer)
        dal._backend = MagicMock(spec=LocalDataCapabilities)
        dal._backend.upsert_sa_market_news.return_value = 2
        dal._backend.query_sa_market_news_need_detail.side_effect = [
            [{"news_id": "123", "url": "https://seekingalpha.com/news/123"}],
            [{"news_id": "456", "url": "https://seekingalpha.com/news/456"}],
        ]

        result = dal.save_sa_market_news(
            [
                {"news_id": "123", "url": "https://seekingalpha.com/news/123", "title": "Fed update"},
                {"news_id": "789", "url": "https://seekingalpha.com/news/789", "title": "Oil update"},
            ],
            detail_current_limit=12,
            detail_backfill_limit=6,
        )

        assert result["need_detail_current"] == [
            {"news_id": "123", "url": "https://seekingalpha.com/news/123"},
        ]
        assert result["need_detail_backfill"] == [
            {"news_id": "456", "url": "https://seekingalpha.com/news/456"},
        ]
        current_call = dal._backend.query_sa_market_news_need_detail.call_args_list[0]
        backlog_call = dal._backend.query_sa_market_news_need_detail.call_args_list[1]
        assert current_call.kwargs["limit"] == 12
        assert backlog_call.kwargs["limit"] == 6
        assert backlog_call.kwargs["published_within_hours"] == 24

    def test_get_sa_market_news_queries_backend(self):
        """Market-news read path delegates to DB backend."""
        dal = DataAccessLayer.__new__(DataAccessLayer)
        dal._backend = MagicMock(spec=LocalDataCapabilities)
        dal._backend.query_sa_market_news.return_value = [{"news_id": "123"}]

        result = dal.get_sa_market_news(ticker="NVDA", keyword="earnings", limit=3)

        assert result == [{"news_id": "123"}]
        dal._backend.query_sa_market_news.assert_called_once_with(
            ticker="NVDA", keyword="earnings", limit=3
        )

    def test_get_sa_market_news_recent_ids_queries_backend(self):
        """Recent market-news id lookup delegates to DB backend."""
        dal = DataAccessLayer.__new__(DataAccessLayer)
        dal._backend = MagicMock(spec=LocalDataCapabilities)
        dal._backend.query_sa_market_news_recent_ids.return_value = ["123", "124"]

        result = dal.get_sa_market_news_recent_ids(limit=150)

        assert result == ["123", "124"]
        dal._backend.query_sa_market_news_recent_ids.assert_called_once_with(limit=150)

    def test_save_sa_market_news_detail_updates_backend(self):
        """Market-news detail body persistence delegates to DB backend."""
        dal = DataAccessLayer.__new__(DataAccessLayer)
        dal._backend = MagicMock(spec=LocalDataCapabilities)
        dal._backend.save_sa_market_news_detail.return_value = True

        result = dal.save_sa_market_news_detail("123", "# Headline\n\nBody")

        assert result is True
        dal._backend.save_sa_market_news_detail.assert_called_once_with(
            "123", "# Headline\n\nBody"
        )

    def test_recovery_rows_by_exact_ids_ignore_age_and_return_publication_bounds_without_content(
        self, tmp_path, monkeypatch
    ):
        dal = self._recovery_dal(tmp_path, monkeypatch)
        dal._backend.upsert_sa_market_news([{
            "news_id": "very-old", "url": "https://seekingalpha.com/news/very-old",
            "title": "Fixture title", "published_precision": "date", "published_source": "card_date",
            "published_date": "2000-04-10", "published_timezone": "UTC",
            "published_observed_at": "2000-04-12T12:00:00Z",
        }])
        self._insert_recovery_news(
            dal, "recent", "2026-07-25T00:00:00+00:00", body="# Saved"
        )

        rows = dal.get_sa_market_news_recovery_rows(
            ["recent", "very-old", "not-present"]
        )

        assert rows == [{
            "news_id": "recent",
            "pathname": "/news/recent",
            "published_at": "2026-07-25T00:00:00+00:00",
            "published_window_start": None,
            "published_window_end": None,
            "body_present": True,
        }, {
            "news_id": "very-old",
            "pathname": "/news/very-old",
            "published_at": None,
            "published_window_start": "2000-04-10T00:00:00+00:00",
            "published_window_end": "2000-04-11T00:00:00+00:00",
            "body_present": False,
        }]

    def test_market_news_body_presence_readback_is_exact_for_frozen_ids(
        self, tmp_path, monkeypatch
    ):
        dal = self._recovery_dal(tmp_path, monkeypatch)
        self._insert_recovery_news(
            dal, "empty", "2026-07-25T00:00:00+00:00"
        )
        self._insert_recovery_news(
            dal, "saved", "2026-07-25T01:00:00+00:00", body="# Body"
        )

        result = dal.get_sa_market_news_body_presence(
            ["missing", "saved", "empty"]
        )

        assert result == {"empty": False, "saved": True}

    def test_market_news_missing_detail_interval_uses_inclusive_canonical_bounds(
        self, tmp_path, monkeypatch
    ):
        dal = self._recovery_dal(tmp_path, monkeypatch)
        for news_id, published_at in (
            ("before", "2026-07-24T23:59:59+00:00"),
            ("start", "2026-07-25T00:00:00+00:00"),
            ("middle", "2026-07-25T06:00:00+00:00"),
            ("end", "2026-07-25T12:00:00+00:00"),
            ("after", "2026-07-25T12:00:01+00:00"),
        ):
            self._insert_recovery_news(dal, news_id, published_at)
        self._insert_recovery_news(
            dal, "already-saved", "2026-07-25T06:30:00+00:00", body="# Body"
        )

        rows = dal.get_sa_market_news_missing_detail_interval(
            "2026-07-25T00:00:00+00:00",
            "2026-07-25T12:00:00+00:00",
        )

        assert [row["news_id"] for row in rows] == ["end", "middle", "start"]

    def test_recovery_queries_and_job_history_never_expose_titles_bodies_full_urls_or_target_paths(
        self, tmp_path, monkeypatch
    ):
        from src.api.routes.jobs import project_job_run_for_public_history

        dal = self._recovery_dal(tmp_path, monkeypatch)
        self._insert_recovery_news(
            dal,
            "opaque-id",
            "2026-07-25T00:00:00+00:00",
            body="# Licensed body",
        )
        rows = dal.get_sa_market_news_recovery_rows(["opaque-id"])
        projected = project_job_run_for_public_history(
            {
                "id": 7,
                "job_name": "sa_market_news_repair",
                "status": "running",
                "trigger_source": "extension",
                "payload": {
                    "manifest_hash": "a" * 64,
                    "manifest": {
                        "kind": "recorded_failures",
                        "targets": [
                            {
                                **rows[0],
                                "title": "Licensed title",
                                "body": "Licensed body",
                                "url": "https://seekingalpha.com/news/opaque-id?secret=1",
                            }
                        ],
                    },
                },
                "result": {"lifecycle_state": "running", "counts": {}},
                "message": None,
                "error": None,
                "started_at": "2026-07-25T00:00:00+00:00",
                "finished_at": None,
                "duration_ms": None,
                "created_at": "2026-07-25T00:00:00+00:00",
                "updated_at": "2026-07-25T00:00:00+00:00",
            }
        )
        encoded = json.dumps({"rows": rows, "projected": projected})

        assert "Licensed title" not in encoded
        assert "Licensed body" not in encoded
        assert "https://" not in encoded
        assert "/news/opaque-id" not in json.dumps(projected)
        assert projected["payload"] == {
            "kind": "recorded_failures",
            "manifest_hash_prefix": "aaaaaaaaaaaa",
            "target_count": 1,
        }

    def test_market_news_recovery_queries_fail_closed_when_local_db_is_unavailable(
        self, tmp_path, monkeypatch
    ):
        dal = DataAccessLayer.__new__(DataAccessLayer)
        dal._backend = SACaptureBackend(
            sa_db=str(tmp_path / "missing" / "sa_capture.db"),
            market_db=str(tmp_path / "market_data.db"),
        )

        with pytest.raises(RuntimeError, match="sa_market_news_recovery_unavailable"):
            dal.get_sa_market_news_recovery_rows(["n1"])
        with pytest.raises(RuntimeError, match="sa_market_news_recovery_unavailable"):
            dal.get_sa_market_news_body_presence(["n1"])
        with pytest.raises(RuntimeError, match="sa_market_news_recovery_unavailable"):
            dal.get_sa_market_news_missing_detail_interval(
                "2026-07-24T00:00:00+00:00",
                "2026-07-25T00:00:00+00:00",
            )


# ============================================================
# Phase 11c-v2: Native host detail actions
# ============================================================

class TestNativeHostDetailCache:
    def test_null_detail_needs_fetch(self):
        """Picks without detail_report are returned in need_detail."""
        from src.sa_native_host import _handle_check_detail_cache

        dal = MagicMock()
        dal.get_sa_pick_detail.return_value = {"symbol": "NVDA", "detail_report": None}

        articles = [{"ticker": "NVDA", "url": "https://sa.com/article/nvda"}]
        result = _handle_check_detail_cache(dal, [
            {"symbol": "NVDA", "picked_date": "2025-11-15"},
        ], articles)
        assert result["status"] == "ok"
        assert len(result["need_detail"]) == 1
        assert result["need_detail"][0]["article_url"] == "https://sa.com/article/nvda"

    def test_fresh_detail_skipped(self):
        """Picks with fresh detail_report are skipped."""
        from src.sa_native_host import _handle_check_detail_cache

        dal = MagicMock()
        fresh = datetime.now(timezone.utc).isoformat()
        dal.get_sa_pick_detail.return_value = {
            "symbol": "NVDA", "detail_report": "# Report", "detail_fetched_at": fresh,
        }

        articles = [{"ticker": "NVDA", "url": "https://sa.com/article/nvda"}]
        result = _handle_check_detail_cache(dal, [
            {"symbol": "NVDA", "picked_date": "2025-11-15"},
        ], articles)
        assert result["status"] == "ok"
        assert len(result["need_detail"]) == 0

    def test_expired_detail_needs_refetch(self):
        """Picks with expired detail are returned in need_detail."""
        from src.sa_native_host import _handle_check_detail_cache

        dal = MagicMock()
        old = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
        dal.get_sa_pick_detail.return_value = {
            "symbol": "NVDA", "detail_report": "# Old report", "detail_fetched_at": old,
        }

        articles = [{"ticker": "NVDA", "url": "https://sa.com/article/nvda"}]
        result = _handle_check_detail_cache(dal, [
            {"symbol": "NVDA", "picked_date": "2025-11-15"},
        ], articles)
        assert result["status"] == "ok"
        assert len(result["need_detail"]) == 1

    def test_no_article_for_pick_skipped(self):
        """Pick without matching article is skipped (not failed)."""
        from src.sa_native_host import _handle_check_detail_cache

        dal = MagicMock()
        dal.get_sa_pick_detail.return_value = {"symbol": "XYZ", "detail_report": None}

        articles = [{"ticker": "NVDA", "url": "https://sa.com/article/nvda"}]
        result = _handle_check_detail_cache(dal, [
            {"symbol": "XYZ", "picked_date": "2025-11-15"},
        ], articles)
        assert result["status"] == "ok"
        assert len(result["need_detail"]) == 0  # No matching article


class TestNativeHostSaveDetail:
    def test_save_success(self):
        """save_detail calls DAL and returns ok."""
        from src.sa_native_host import _handle_save_detail

        dal = MagicMock()
        dal.save_sa_pick_detail.return_value = True

        result = _handle_save_detail(dal, {
            "symbol": "NVDA", "picked_date": "2025-11-15",
            "detail_report": "# Report\nContent",
        })
        assert result["status"] == "ok"
        dal.save_sa_pick_detail.assert_called_once_with("NVDA", "2025-11-15", "# Report\nContent")

    def test_save_failure_returns_error(self):
        """save_detail returns error when DAL reports failure."""
        from src.sa_native_host import _handle_save_detail

        dal = MagicMock()
        dal.save_sa_pick_detail.return_value = False

        result = _handle_save_detail(dal, {
            "symbol": "NVDA", "picked_date": "2025-11-15",
            "detail_report": "# Report",
        })
        assert result["status"] == "error"
        assert "not found" in result["error"].lower()


# ============================================================
# Phase 11c-v2: Detail staleness warning
# ============================================================

class TestDetailStaleness:
    def test_stale_detail_has_warning(self):
        """Client adds detail_stale_warning when detail is older than cache_days."""
        from data_sources.sa_alpha_picks_client import SAAlphaPicksClient

        dal = MagicMock()
        old = (datetime.now(timezone.utc) - timedelta(days=14)).isoformat()
        dal.get_sa_pick_detail.return_value = {
            "symbol": "NVDA", "detail_report": "# Report",
            "detail_fetched_at": old,
        }

        client = SAAlphaPicksClient(dal=dal, detail_cache_days=7)
        result = client.get_pick_detail("NVDA")
        assert "detail_stale_warning" in result
        assert "14d" in result["detail_stale_warning"]

    def test_fresh_detail_no_warning(self):
        """Client does not add warning for fresh detail."""
        from data_sources.sa_alpha_picks_client import SAAlphaPicksClient

        dal = MagicMock()
        fresh = datetime.now(timezone.utc).isoformat()
        dal.get_sa_pick_detail.return_value = {
            "symbol": "NVDA", "detail_report": "# Report",
            "detail_fetched_at": fresh,
        }

        client = SAAlphaPicksClient(dal=dal, detail_cache_days=7)
        result = client.get_pick_detail("NVDA")
        assert "detail_stale_warning" not in result


class TestDetailStalePassThrough:
    def test_tool_passes_through_stale_warning(self):
        """sa_tools.get_sa_pick_detail passes through detail_stale_warning."""
        with patch("src.tools.sa_tools._is_sa_enabled", return_value=True), \
             patch("src.tools.sa_tools._get_client") as mock_client:
            mock_instance = MagicMock()
            mock_instance.get_pick_detail.return_value = {
                "symbol": "NVDA",
                "detail_report": "# Report",
                "detail_stale_warning": "Detail report is 14d old (limit: 7d).",
            }
            mock_client.return_value = mock_instance

            result = get_sa_pick_detail(MagicMock(), "NVDA")
            assert "detail_stale_warning" in result
            assert "14d" in result["detail_stale_warning"]


# ============================================================
# Phase 11c-v3: Articles + Comments
# ============================================================

class TestArticleTools:
    def test_get_sa_articles_disabled(self):
        """Disabled SA returns message for get_sa_articles."""
        from src.tools.sa_tools import get_sa_articles
        with patch("src.tools.sa_tools._is_sa_enabled", return_value=False):
            result = get_sa_articles(MagicMock())
            assert "message" in result

    def test_get_sa_articles_returns_list(self):
        """get_sa_articles returns article list."""
        from src.tools.sa_tools import get_sa_articles
        dal = MagicMock()
        dal.get_sa_articles.return_value = [
            {"article_id": "123", "title": "Test Article", "ticker": "NVDA"},
        ]
        with patch("src.tools.sa_tools._is_sa_enabled", return_value=True):
            result = get_sa_articles(dal, ticker="NVDA")
            assert result["count"] == 1
            assert result["articles"][0]["ticker"] == "NVDA"

    def test_get_sa_article_detail_returns_content(self, tmp_path):
        """The tool delegates to the bounded reader, not the UI's full reader."""
        from src.tools.sa_tools import get_sa_article_detail
        dal = MagicMock()
        dal._backend._sa_db = str(tmp_path / "sa.db")
        page = {
            "status": "ok",
            "article_id": "123",
            "body_markdown": "# Test\nContent",
            "comments": [{"comment_id": "c1", "comment_text": "Great!"}],
        }
        with patch("src.tools.sa_tools._is_sa_enabled", return_value=True), patch(
            "src.sa.article_reader.read_article", return_value=page
        ) as reader:
            result = get_sa_article_detail(dal, "123")
            assert result["body_markdown"] == "# Test\nContent"
            assert len(result["comments"]) == 1
            assert reader.call_args.kwargs["body_limit"] == 2000
            dal.get_sa_article_detail.assert_not_called()

    def test_get_sa_article_detail_not_found(self, tmp_path):
        """get_sa_article_detail returns error for missing article."""
        from src.tools.sa_tools import get_sa_article_detail
        dal = MagicMock()
        dal._backend._sa_db = str(tmp_path / "absent.db")
        with patch("src.tools.sa_tools._is_sa_enabled", return_value=True):
            result = get_sa_article_detail(dal, "999")
            assert result["error_code"] == "sa_article_capture_missing"


@pytest.mark.usefixtures("accepted_article_scope")
class TestDataAccessArticleMeta:
    def _make_dal(self):
        dal = DataAccessLayer.__new__(DataAccessLayer)
        dal._backend = MagicMock(spec=LocalDataCapabilities)
        dal._backend.article_acquisition_context.return_value = {"status":"ok"}
        dal._backend.request_comment_repairs.side_effect = lambda targets: {aid: 1 for aid in targets}
        dal._backend.sanitize_corrupted_sa_comments_counts = MagicMock(return_value=0)
        dal._compute_unresolved_symbols = MagicMock(return_value=[])
        return dal

    def test_sanitize_sa_comments_count_strips_published_year_prefix(self):
        assert _sanitize_sa_comments_count(202653, "2026-03-28") == 53
        assert _sanitize_sa_comments_count(2024101, "2024-07-15") == 101
        assert _sanitize_sa_comments_count(53, "2026-03-28") == 53

    def test_save_sa_articles_meta_sanitizes_incoming_comments_count(self):
        dal = self._make_dal()
        dal._backend.upsert_sa_articles_meta = MagicMock(return_value=1)
        dal._backend.query_sa_articles = MagicMock(side_effect=[[
            {"article_id": "existing", "url": "https://example.com/existing", "has_content": True}
        ], []])

        dal.save_sa_articles_meta([
            {
                "article_id": "bad-count",
                "url": "https://example.com/bad-count",
                "published_date": "2026-03-28",
                "comments_count": 202653,
            }
        ], mode="quick")

        persisted = dal._backend.upsert_sa_articles_meta.call_args.args[0]
        assert persisted[0]["comments_count"] == 53

    def test_quick_mode_refreshes_comments_when_remote_count_increases(self):
        dal = self._make_dal()
        dal._backend.upsert_sa_articles_meta = MagicMock(return_value=1)
        dal._backend.query_sa_articles = MagicMock(return_value=[
            {
                "article_id": "123",
                "url": "https://example.com/123",
                "has_content": True,
                "comments_count": 12,
                "comments_count_observed_at": "2026-07-19T00:00:00+00:00",
                "provider_comments_count_at_last_scan": 11,
                "comment_scan_stop_reason": "stable_bottom",
                "stored_comments_count": 7,
                "comments_fetched_at": "2026-03-20T00:00:00+00:00",
            },
            {
                "article_id": "999",
                "url": "https://example.com/999",
                "has_content": True,
                "comments_count": 30,
                "stored_comments_count": 0,
                "comments_fetched_at": None,
            },
        ])

        result = dal.save_sa_articles_meta([
            {
                "article_id": "123",
                "url": "https://example.com/123",
                "comments_count": 12,
                "comments_count_observed_at": "2026-07-19T00:00:00+00:00",
            },
        ], mode="quick")

        assert result["need_content"] == []
        assert result["need_comments"] == [
            {
                "article_id": "123",
                "url": "https://example.com/123",
                "provider_comments_count": 12,
                "comment_target_revision": 0,
            },
        ]
        assert result["status"] == "ok"
        assert "comment_backlog" not in result
        dal._backend.request_comment_repairs.assert_not_called()

    def test_quick_comment_work_uses_observation_checkpoint_not_inventory_gap(self):
        cases = [
            # provider, checkpoint, inventory, observed, state, parked, terminal, recent, background
            (983, 983, 592, True, "repaired", None, True, False, False),
            (984, 983, 592, True, "repaired", None, True, False, True),
            (982, 983, 592, True, "repaired", None, True, False, True),
            (0, None, 0, True, "repaired", None, True, False, False),
            (983, 982, 592, False, "repaired", None, True, False, True),
            (984, 983, 592, True, "pending", "2026-07-19T00:00:00Z", False, False, True),
            (12, 11, 7, True, "repaired", None, True, True, False),
            (10, 11, 7, True, "repaired", None, True, True, False),
            (12, 12, 7, True, "repaired", None, True, False, False),
            (12, 12, 0, True, "repaired", None, True, False, False),
            (12, 11, 7, True, "repaired", None, False, False, True),
            (12, 11, 7, True, "pending", None, False, False, True),
            (200, 199, 199, True, "repaired", None, True, False, True),
        ]
        for provider, checkpoint, inventory, observed, state, parked, terminal, recent, background in cases:
            dal = self._make_dal()
            dal._backend.upsert_sa_articles_meta = MagicMock(return_value=1)
            dal._backend.reconcile_sa_articles = MagicMock(
                return_value={"status": "ok", "enrichment": []}
            )
            dal._backend.query_sa_articles = MagicMock(return_value=[{
                "article_id": "a1", "url": "https://example.com/a1",
                "has_content": True, "comments_count": provider,
                "comments_count_observed_at": (
                    "2026-07-19T00:00:00+00:00" if observed else None
                ),
                "provider_comments_count_at_last_scan": checkpoint,
                "stored_comments_count": inventory,
                "comments_fetched_at": "2026-07-18T00:00:00+00:00",
                "comment_recovery_state": state,
                "comment_recovery_parked_at": parked,
                "comment_scan_stop_reason": "stable_bottom" if terminal else "timeout",
            }])
            incoming = {
                "article_id": "a1", "url": "https://example.com/a1",
                "comments_count": provider,
                "comments_count_observed_at": (
                    "2026-07-19T00:00:00+00:00" if observed else None
                ),
            }
            result = dal.save_sa_articles_meta([incoming], mode="quick")
            expected = ([{
                "article_id": "a1", "url": "https://example.com/a1",
                "provider_comments_count": provider,
                "comment_target_revision": 0,
            }] if recent else [])
            if background:
                dal._backend.request_comment_repairs.assert_called_once_with({"a1": provider if observed else None})
                assert result["comment_backlog"] == {"pending_articles": 1, "recovery_mode": "backfill"}
            else:
                dal._backend.request_comment_repairs.assert_not_called()
                assert "comment_backlog" not in result
            assert result["status"] == "ok"
            assert result["need_comments"] == expected

    def test_full_and_backfill_prioritize_recovery_state_with_park_boundary(self):
        old = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
        recent = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        rows = [
            {
                "article_id": "pending", "url": "https://example.com/pending",
                "has_content": True, "comments_count": 20,
                "comments_count_observed_at": recent,
                "provider_comments_count_at_last_scan": 20,
                "stored_comments_count": 12, "published_date": "2026-07-18",
                "comments_fetched_at": recent,
                "comment_recovery_state": "pending",
                "comment_recovery_parked_at": None,
            },
            {
                "article_id": "parked", "url": "https://example.com/parked",
                "has_content": True, "comments_count": 30,
                "comments_count_observed_at": recent,
                "provider_comments_count_at_last_scan": 30,
                "stored_comments_count": 12, "published_date": "2026-07-17",
                "comments_fetched_at": recent,
                "comment_recovery_state": "pending",
                "comment_recovery_parked_at": recent,
            },
            {
                "article_id": "fresh-gap", "url": "https://example.com/fresh",
                "has_content": True, "comments_count": 983,
                "comments_count_observed_at": recent,
                "provider_comments_count_at_last_scan": 983,
                "stored_comments_count": 592, "published_date": "2026-07-19",
                "comments_fetched_at": recent,
                "comment_recovery_state": "repaired",
                "comment_recovery_parked_at": None,
            },
            {
                "article_id": "stale-new", "url": "https://example.com/new",
                "has_content": True, "comments_count": 40,
                "comments_count_observed_at": old,
                "provider_comments_count_at_last_scan": 40,
                "stored_comments_count": 20, "published_date": "2026-07-18",
                "comments_fetched_at": old,
                "comment_recovery_state": "repaired",
                "comment_recovery_parked_at": None,
            },
            {
                "article_id": "terminal", "url": "https://example.com/terminal",
                "has_content": True, "comments_count": 50,
                "comments_count_observed_at": old,
                "provider_comments_count_at_last_scan": 50,
                "stored_comments_count": 20, "published_date": "2026-07-16",
                "comments_fetched_at": old,
                "comment_recovery_state": "unreachable_terminal",
                "comment_recovery_parked_at": None,
            },
        ]
        expected = {
            "full": ["pending", "stale-new"],
            "backfill": ["pending", "parked", "stale-new"],
        }
        for mode, expected_ids in expected.items():
            dal = self._make_dal()
            dal._backend.upsert_sa_articles_meta = MagicMock(return_value=1)
            dal._backend.query_sa_articles = MagicMock(return_value=rows)
            dal._backend.reconcile_sa_articles = MagicMock(
                return_value={"status": "ok", "enrichment": []}
            )
            with patch(
                "src.agents.config.get_agent_config",
                return_value=SimpleNamespace(
                    sa_comments_cache_days=7,
                    sa_comments_backfill_per_full_scan=2,
                    sa_comments_backfill_per_backfill_scan=3,
                ),
            ):
                result = dal.save_sa_articles_meta([{
                    "article_id": "fresh-gap", "url": "https://example.com/fresh",
                    "comments_count": 983,
                    "comments_count_observed_at": recent,
                }], mode=mode)
            assert [item["article_id"] for item in result["need_comments"]] == expected_ids
            assert "fresh-gap" not in expected_ids
            assert "terminal" not in expected_ids
            assert all(item["comment_target_revision"] == 0 for item in result["need_comments"])
            dal._backend.request_comment_repairs.assert_not_called()

    def test_quick_mode_ignores_year_prefixed_gap_artifact(self):
        dal = self._make_dal()
        dal._backend.upsert_sa_articles_meta = MagicMock(return_value=1)
        dal._backend.query_sa_articles = MagicMock(return_value=[
            {
                "article_id": "123",
                "url": "https://example.com/123",
                "has_content": True,
                "comments_count": 202653,
                "stored_comments_count": 53,
                "published_date": "2026-03-28",
                "comments_fetched_at": "2026-03-28T00:00:00+00:00",
                "comment_scan_stop_reason": "stable_bottom",
            },
        ])

        result = dal.save_sa_articles_meta([
            {"article_id": "123", "url": "https://example.com/123"},
        ], mode="quick")

        assert result["need_comments"] == []
        assert result["status"] == "ok"
        dal._backend.request_comment_repairs.assert_called_once_with({"123": None})
        assert result["comment_backlog"] == {"pending_articles": 1, "recovery_mode": "backfill"}

    def test_quick_mode_skips_comment_refresh_for_articles_not_in_scan(self):
        dal = self._make_dal()
        dal._backend.upsert_sa_articles_meta = MagicMock(return_value=1)
        dal._backend.query_sa_articles = MagicMock(return_value=[
            {
                "article_id": "123",
                "url": "https://example.com/123",
                "has_content": True,
                "comments_count": 7,
                "stored_comments_count": 7,
                "comments_fetched_at": "2026-03-20T00:00:00+00:00",
                "comment_scan_stop_reason": "stable_bottom",
            },
            {
                "article_id": "999",
                "url": "https://example.com/999",
                "has_content": True,
                "comments_count": 30,
                "stored_comments_count": 0,
                "comments_fetched_at": None,
            },
            {
                "article_id": "body-current",
                "url": "https://example.com/body-current",
                "has_content": False,
            },
            {
                "article_id": "body-historical",
                "url": "https://example.com/body-historical",
                "has_content": False,
            },
        ])

        result = dal.save_sa_articles_meta([
            {"article_id": "123", "url": "https://example.com/123"},
            {
                "article_id": "body-current",
                "url": "https://example.com/body-current",
            },
        ], mode="quick")

        assert result["need_comments"] == []
        assert result["need_content"] == [
            {
                "article_id": "body-current",
                "url": "https://example.com/body-current",
                "comment_scan_mode": "backfill",
                "comment_target_revision": 1,
                "comments_allowed": False,
            }
        ]
        assert result["status"] == "ok"
        dal._backend.request_comment_repairs.assert_called_once_with({"123": None, "body-current": None})
        assert result["comment_backlog"] == {"pending_articles": 2, "recovery_mode": "backfill"}

    def test_full_mode_adds_top_gap_backfill_articles(self):
        dal = self._make_dal()
        dal._backend.upsert_sa_articles_meta = MagicMock(return_value=1)
        old = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
        recent = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        dal._backend.query_sa_articles = MagicMock(return_value=[
            {
                "article_id": "need-content",
                "url": "https://example.com/need-content",
                "has_content": False,
                "comments_count": 3,
                "stored_comments_count": 0,
                "published_date": "2026-03-28",
                "comments_fetched_at": None,
            },
            {
                "article_id": "ttl-refresh",
                "url": "https://example.com/ttl-refresh",
                "has_content": True,
                "comments_count": 5,
                "stored_comments_count": 5,
                "published_date": "2026-03-01",
                "comments_fetched_at": old,
            },
            {
                "article_id": "gap-newer-big",
                "url": "https://example.com/gap-newer-big",
                "has_content": True,
                "comments_count": 80,
                "stored_comments_count": 30,
                "published_date": "2026-03-28",
                "comments_fetched_at": recent,
                "comment_recovery_state": "pending",
                "comment_recovery_parked_at": None,
            },
            {
                "article_id": "gap-older-big",
                "url": "https://example.com/gap-older-big",
                "has_content": True,
                "comments_count": 70,
                "stored_comments_count": 20,
                "published_date": "2026-03-20",
                "comments_fetched_at": recent,
                "comment_recovery_state": "pending",
                "comment_recovery_parked_at": None,
            },
            {
                "article_id": "gap-small",
                "url": "https://example.com/gap-small",
                "has_content": True,
                "comments_count": 20,
                "stored_comments_count": 12,
                "published_date": "2026-03-27",
                "comments_fetched_at": recent,
                "comment_recovery_state": "pending",
                "comment_recovery_parked_at": recent,
            },
            {
                "article_id": "fresh-no-gap",
                "url": "https://example.com/fresh-no-gap",
                "has_content": True,
                "comments_count": 9,
                "stored_comments_count": 9,
                "published_date": "2026-03-26",
                "comments_fetched_at": recent,
            },
        ])

        with patch(
            "src.agents.config.get_agent_config",
            return_value=SimpleNamespace(
                sa_comments_cache_days=7,
                sa_comments_backfill_per_full_scan=3,
            ),
        ):
            result = dal.save_sa_articles_meta([
                {
                    "article_id": "need-content",
                    "url": "https://example.com/need-content",
                },
            ], mode="full")

        assert result["need_content"] == [
            {"article_id": "need-content", "url": "https://example.com/need-content", "comment_scan_mode": "backfill", "comment_target_revision": 0},
        ]
        assert result["need_comments"] == [
            {"article_id": "gap-newer-big", "url": "https://example.com/gap-newer-big", "comment_scan_mode": "backfill", "comment_target_revision": 0},
            {"article_id": "gap-older-big", "url": "https://example.com/gap-older-big", "comment_scan_mode": "backfill", "comment_target_revision": 0},
            {"article_id": "ttl-refresh", "url": "https://example.com/ttl-refresh", "comment_target_revision": 0},
        ]
        dal._backend.request_comment_repairs.assert_not_called()


    def test_full_mode_treats_missing_comments_timestamp_as_stale(self):
        dal = self._make_dal()
        dal._backend.upsert_sa_articles_meta = MagicMock(return_value=1)
        dal._backend.query_sa_articles = MagicMock(return_value=[
            {
                "article_id": "never-fetched",
                "url": "https://example.com/never-fetched",
                "has_content": True,
                "comments_count": 3,
                "stored_comments_count": 0,
                "published_date": "2026-03-25",
                "comments_fetched_at": None,
            },
        ])

        with patch(
            "src.agents.config.get_agent_config",
            return_value=SimpleNamespace(
                sa_comments_cache_days=7,
                sa_comments_backfill_per_full_scan=1,
            ),
        ):
            result = dal.save_sa_articles_meta([
                {"article_id": "123", "url": "https://example.com/123"},
            ], mode="full")

        assert result["need_comments"] == [
            {"article_id": "never-fetched", "url": "https://example.com/never-fetched", "comment_scan_mode": "backfill", "comment_target_revision": 0},
        ]
        dal._backend.request_comment_repairs.assert_not_called()


    def test_backfill_skips_stale_zero_comment_articles(self):
        dal = self._make_dal()
        dal._backend.upsert_sa_articles_meta = MagicMock(return_value=1)
        old = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
        recent = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        dal._backend.query_sa_articles = MagicMock(return_value=[
            {
                "article_id": "stale-zero",
                "url": "https://example.com/stale-zero",
                "has_content": True,
                "comments_count": 0,
                "stored_comments_count": 0,
                "published_date": "2026-03-01",
                "comments_fetched_at": old,
            },
            {
                "article_id": "gap-positive",
                "url": "https://example.com/gap-positive",
                "has_content": True,
                "comments_count": 40,
                "stored_comments_count": 10,
                "published_date": "2026-03-28",
                "comments_fetched_at": recent,
                "comment_recovery_state": "pending",
                "comment_recovery_parked_at": None,
            },
        ])

        with patch(
            "src.agents.config.get_agent_config",
            return_value=SimpleNamespace(
                sa_comments_cache_days=7,
                sa_comments_backfill_per_full_scan=1,
                sa_comments_backfill_per_backfill_scan=5,
            ),
        ):
            result = dal.save_sa_articles_meta([
                {"article_id": "123", "url": "https://example.com/123"},
            ], mode="backfill")

        assert result["need_comments"] == [
            {"article_id": "gap-positive", "url": "https://example.com/gap-positive", "comment_scan_mode": "backfill", "comment_target_revision": 0},
        ]
        dal._backend.request_comment_repairs.assert_not_called()

    def test_backfill_mode_uses_deeper_backfill_limit(self):
        dal = self._make_dal()
        dal._backend.upsert_sa_articles_meta = MagicMock(return_value=1)
        recent = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        dal._backend.query_sa_articles = MagicMock(return_value=[
            {
                "article_id": "gap-a",
                "url": "https://example.com/gap-a",
                "has_content": True,
                "comments_count": 90,
                "stored_comments_count": 10,
                "published_date": "2026-03-28",
                "comments_fetched_at": recent,
                "comment_recovery_state": "pending",
                "comment_recovery_parked_at": None,
            },
            {
                "article_id": "gap-b",
                "url": "https://example.com/gap-b",
                "has_content": True,
                "comments_count": 80,
                "stored_comments_count": 10,
                "published_date": "2026-03-27",
                "comments_fetched_at": recent,
                "comment_recovery_state": "pending",
                "comment_recovery_parked_at": None,
            },
            {
                "article_id": "gap-c",
                "url": "https://example.com/gap-c",
                "has_content": True,
                "comments_count": 70,
                "stored_comments_count": 10,
                "published_date": "2026-03-26",
                "comments_fetched_at": recent,
                "comment_recovery_state": "pending",
                "comment_recovery_parked_at": None,
            },
        ])

        with patch(
            "src.agents.config.get_agent_config",
            return_value=SimpleNamespace(
                sa_comments_cache_days=7,
                sa_comments_backfill_per_full_scan=1,
                sa_comments_backfill_per_backfill_scan=3,
            ),
        ):
            result = dal.save_sa_articles_meta([
                {"article_id": "123", "url": "https://example.com/123"},
            ], mode="backfill")

        assert result["need_comments"] == [
            {"article_id": "gap-a", "url": "https://example.com/gap-a", "comment_scan_mode": "backfill", "comment_target_revision": 0},
            {"article_id": "gap-b", "url": "https://example.com/gap-b", "comment_scan_mode": "backfill", "comment_target_revision": 0},
            {"article_id": "gap-c", "url": "https://example.com/gap-c", "comment_scan_mode": "backfill", "comment_target_revision": 0},
        ]
        dal._backend.request_comment_repairs.assert_not_called()


class TestNativeHostArticles:
    def test_save_market_news(self):
        """save_market_news calls DAL and returns result."""
        from src.sa_native_host import _handle_save_market_news
        dal = MagicMock()
        dal.save_sa_market_news.return_value = {"status": "ok", "saved": 2}
        result = _handle_save_market_news(dal, {
            "items": [
                {"news_id": "123", "title": "Fed update"},
                {"news_id": "124", "title": "Oil update"},
            ],
        })
        assert result["saved"] == 2
        dal.save_sa_market_news.assert_called_once()
        assert dal.save_sa_market_news.call_args.kwargs["detail_current_limit"] is None
        assert dal.save_sa_market_news.call_args.kwargs["detail_backfill_limit"] == 0

    def test_save_market_news_passes_detail_limits(self):
        """save_market_news forwards current/backfill detail quotas."""
        from src.sa_native_host import _handle_save_market_news
        dal = MagicMock()
        dal.save_sa_market_news.return_value = {"status": "ok", "saved": 1}
        result = _handle_save_market_news(dal, {
            "items": [{"news_id": "123", "title": "Fed update"}],
            "detail_current_limit": 12,
            "detail_backfill_limit": 12,
        })
        assert result["saved"] == 1
        dal.save_sa_market_news.assert_called_once_with(
            [{"news_id": "123", "title": "Fed update"}],
            detail_current_limit=12,
            detail_backfill_limit=12,
        )

    def test_save_market_news_detail(self):
        """save_market_news_detail calls DAL and returns result."""
        from src.sa_native_host import _handle_save_market_news_detail
        dal = MagicMock()
        dal.save_sa_market_news_detail.return_value = True
        result = _handle_save_market_news_detail(dal, {
            "news_id": "123",
            "body_markdown": "# Headline\n\nBody",
        })
        assert result["status"] == "ok"
        assert result["ok"] is True
        dal.save_sa_market_news_detail.assert_called_once_with(
            "123", "# Headline\n\nBody"
        )

    def test_get_market_news_recent_ids(self):
        """get_market_news_recent_ids returns recent ids from DAL."""
        from src.sa_native_host import _handle_get_market_news_recent_ids
        dal = MagicMock()
        dal.get_sa_market_news_recent_ids.return_value = ["123", "124"]

        result = _handle_get_market_news_recent_ids(dal, {"limit": 150})

        assert result == {"status": "ok", "news_ids": ["123", "124"]}
        dal.get_sa_market_news_recent_ids.assert_called_once_with(limit=150)

    def test_save_articles_meta(self):
        """save_articles_meta calls DAL and returns result."""
        from src.sa_native_host import _handle_save_articles_meta
        dal = MagicMock()
        dal.save_sa_articles_meta.return_value = {
            "status": "ok", "saved": 5, "need_content": [],
            "need_comments": [], "unresolved_symbols": [], "auto_upgrade": False,
        }
        result = _handle_save_articles_meta(dal, {
            "mode": "quick",
            "articles": [{"article_id": "123", "title": "Test"}],
        })
        assert result["saved"] == 5

    def test_save_article_content(self, monkeypatch):
        """save_article_content forwards provider-owned detail evidence."""
        from src.sa_native_host import _handle_save_article_content
        monkeypatch.setattr("src.sa_native_host._article_scope_decision", lambda msg: {"status":"ok", "allowed":True})
        dal = MagicMock()
        dal.save_sa_article_with_comments.return_value = {
            "ok": True,
            "reconciliation": {"status": "ok", "enrichment": []},
        }
        result = _handle_save_article_content(dal, {
            "article_id": "123",
            "body_markdown": "# Content",
            "detail_ticker": "NVDA",
            "detail_ticker_observed_at": "2026-07-18T12:00:00Z",
            "provider_comments_count": 18,
            "comment_scan_mode": "full",
            "comment_scan_stop_reason": "stable_bottom",
            "comment_scan_stable_bottom_rounds": 4,
            "comments": [],
        })
        assert result["status"] == "ok"
        dal.save_sa_article_with_comments.assert_called_once_with(
            "123",
            "# Content",
            [],
            body_capture=None,
            detail_ticker="NVDA",
            detail_ticker_observed_at="2026-07-18T12:00:00Z",
            provider_comments_count=18,
            comment_scan_mode="full",
            comment_scan_stop_reason="stable_bottom",
            comment_scan_stable_bottom_rounds=4,
            comment_scan_policy=None,
        )

    def test_audit_unresolved(self):
        """audit_unresolved calls DAL and returns result."""
        from src.sa_native_host import _handle_audit_unresolved
        dal = MagicMock()
        dal.query_sa_article_review_queue.return_value = {
            "events": [{"symbol": "QXAH"}],
            "total": 1,
        }
        result = _handle_audit_unresolved(dal)
        assert result["status"] == "ok"
        assert "QXAH" in result["unresolved_symbols"]
        assert result["resolved_by_fulltext"] == 0
        dal.query_sa_article_review_queue.assert_called_once_with(limit=200)


class TestCommentNormalization:
    def test_normalize_comment_ids_merges_null_and_dated_duplicate(self):
        from src.sa_native_host import _normalize_comment_ids

        comments = [
            {
                "comment_id": "syn_null",
                "commenter": "Fixture Cedar",
                "comment_text": "Same thesis.",
                "comment_date": None,
                "upvotes": 1,
                "parent_comment_id": None,
            },
            {
                "comment_id": "syn_dated",
                "commenter": "Fixture Cedar",
                "comment_text": "Same thesis.",
                "comment_date": "2026-03-29T01:23:00Z",
                "upvotes": 4,
                "parent_comment_id": None,
            },
        ]

        normalized = _normalize_comment_ids("9500124", comments)

        assert len(normalized) == 1
        assert normalized[0]["comment_date"] == "2026-03-29T01:23:00+00:00"
        assert normalized[0]["upvotes"] == 4

    def test_normalize_comment_ids_preserves_distinct_dated_duplicates(self):
        from src.sa_native_host import _normalize_comment_ids

        comments = [
            {
                "comment_id": "syn_a",
                "commenter": "Fixture Elm",
                "comment_text": "Still bearish.",
                "comment_date": "2026-03-29T01:23:00Z",
                "upvotes": 1,
                "parent_comment_id": None,
            },
            {
                "comment_id": "syn_b",
                "commenter": "Fixture Elm",
                "comment_text": "Still bearish.",
                "comment_date": "2026-03-30T01:23:00Z",
                "upvotes": 2,
                "parent_comment_id": None,
            },
        ]

        normalized = _normalize_comment_ids("9500115", comments)

        assert len(normalized) == 2
        assert {c["comment_date"] for c in normalized} == {
            "2026-03-29T01:23:00+00:00",
            "2026-03-30T01:23:00+00:00",
        }

    def test_normalize_comment_ids_merges_naive_and_utc_same_wall_clock(self):
        from src.sa_native_host import _normalize_comment_ids

        comments = [
            {
                "comment_id": "syn_local",
                "commenter": "Fixture Linden",
                "comment_text": "Still tracking this.",
                "comment_date": "2026-03-29T01:23:00",
                "upvotes": 1,
                "parent_comment_id": None,
            },
            {
                "comment_id": "syn_utc",
                "commenter": "Fixture Linden",
                "comment_text": "Still tracking this.",
                "comment_date": "2026-03-29T01:23:00Z",
                "upvotes": 3,
                "parent_comment_id": None,
            },
        ]

        normalized = _normalize_comment_ids("9500109", comments)

        assert len(normalized) == 1
        assert normalized[0]["comment_date"] == "2026-03-29T01:23:00+00:00"
        assert normalized[0]["upvotes"] == 3

    def test_normalize_comment_ids_remaps_parent_after_merge(self):
        from src.sa_native_host import _normalize_comment_ids

        comments = [
            {
                "comment_id": "syn_parent_null",
                "commenter": "Fixture Maple",
                "comment_text": "Base case.",
                "comment_date": None,
                "upvotes": 0,
                "parent_comment_id": None,
            },
            {
                "comment_id": "syn_parent_dated",
                "commenter": "Fixture Maple",
                "comment_text": "Base case.",
                "comment_date": "2026-03-29T01:23:00Z",
                "upvotes": 1,
                "parent_comment_id": None,
            },
            {
                "comment_id": "syn_child",
                "commenter": "Simon Dadouche",
                "comment_text": "@Fixture Maple agreed.",
                "comment_date": "2026-03-29T01:30:00Z",
                "upvotes": 0,
                "parent_comment_id": "syn_parent_null",
            },
        ]

        normalized = _normalize_comment_ids("9500109", comments)
        parent = next(c for c in normalized if c["commenter"] == "Fixture Maple")
        child = next(c for c in normalized if c["commenter"] == "Simon Dadouche")

        assert len(normalized) == 2
        assert child["parent_comment_id"] == parent["comment_id"]


class TestCommentUpsertPrep:
    def test_prepare_comments_for_upsert_merges_into_existing_dated_comment(self):
        existing = [
            {
                "comment_id": "canon_1",
                "parent_comment_id": None,
                "commenter": "Fixture Cedar",
                "comment_text": "Same thesis.",
                "upvotes": 2,
                "comment_date": datetime(2026, 3, 29, 1, 23, tzinfo=timezone.utc),
            }
        ]
        incoming = [
            {
                "comment_id": "syn_1",
                "parent_comment_id": None,
                "commenter": "Fixture Cedar",
                "comment_text": "Same thesis.",
                "upvotes": 5,
                "comment_date": None,
            }
        ]

        prepared = _prepare_comments_for_upsert(existing, incoming)

        assert len(prepared) == 1
        assert prepared[0]["comment_id"] == "canon_1"
        assert prepared[0]["comment_date"] == "2026-03-29T01:23:00+00:00"
        assert prepared[0]["upvotes"] == 5

    def test_prepare_comments_for_upsert_keeps_distinct_real_duplicates(self):
        existing = [
            {
                "comment_id": "canon_1",
                "parent_comment_id": None,
                "commenter": "Fixture Elm",
                "comment_text": "Still bearish.",
                "upvotes": 1,
                "comment_date": datetime(2026, 3, 29, 1, 23, tzinfo=timezone.utc),
            }
        ]
        incoming = [
            {
                "comment_id": "syn_2",
                "parent_comment_id": None,
                "commenter": "Fixture Elm",
                "comment_text": "Still bearish.",
                "upvotes": 3,
                "comment_date": "2026-03-30T01:23:00Z",
            }
        ]

        prepared = _prepare_comments_for_upsert(existing, incoming)

        assert len(prepared) == 1
        assert prepared[0]["comment_id"] == "syn_2"
        assert prepared[0]["comment_date"] == "2026-03-30T01:23:00+00:00"

    def test_prepare_comments_for_upsert_matches_existing_utc_row_with_naive_incoming(self):
        existing = [
            {
                "comment_id": "canon_1",
                "parent_comment_id": None,
                "commenter": "Fixture Willow",
                "comment_text": "@revinax done!",
                "upvotes": 0,
                "comment_date": datetime(2023, 10, 25, 18, 52, tzinfo=timezone.utc),
            }
        ]
        incoming = [
            {
                "comment_id": "syn_1",
                "parent_comment_id": None,
                "commenter": "Fixture Willow",
                "comment_text": "@revinax done!",
                "upvotes": 0,
                "comment_date": "2023-10-25T18:52:00",
            }
        ]

        prepared = _prepare_comments_for_upsert(existing, incoming)

        assert len(prepared) == 1
        assert prepared[0]["comment_id"] == "canon_1"
        assert prepared[0]["comment_date"] == "2023-10-25T18:52:00+00:00"

    def test_prepare_comments_for_upsert_remaps_child_to_existing_parent(self):
        existing = [
            {
                "comment_id": "canon_parent",
                "parent_comment_id": None,
                "commenter": "Fixture Maple",
                "comment_text": "Base case.",
                "upvotes": 1,
                "comment_date": datetime(2026, 3, 29, 1, 23, tzinfo=timezone.utc),
            }
        ]
        incoming = [
            {
                "comment_id": "syn_parent",
                "parent_comment_id": None,
                "commenter": "Fixture Maple",
                "comment_text": "Base case.",
                "upvotes": 1,
                "comment_date": None,
            },
            {
                "comment_id": "syn_child",
                "parent_comment_id": "syn_parent",
                "commenter": "Simon Dadouche",
                "comment_text": "@Fixture Maple agreed.",
                "upvotes": 0,
                "comment_date": "2026-03-29T01:30:00Z",
            },
        ]

        prepared = _prepare_comments_for_upsert(existing, incoming)
        child = next(c for c in prepared if c["commenter"] == "Simon Dadouche")

        assert child["parent_comment_id"] == "canon_parent"


class TestCommentDuplicateCleanupPlan:
    def test_plan_comment_duplicate_cleanup_collapses_same_date_duplicates(self):
        rows = [
            {
                "id": 1,
                "comment_id": "canon_old",
                "parent_comment_id": None,
                "comment_date": datetime(2023, 10, 31, 16, 2, tzinfo=timezone.utc),
            },
            {
                "id": 2,
                "comment_id": "canon_new",
                "parent_comment_id": None,
                "comment_date": datetime(2023, 10, 31, 16, 2, tzinfo=timezone.utc),
            },
        ]

        plan = _plan_comment_duplicate_cleanup(rows)

        assert plan["delete_ids"] == [2]
        assert plan["parent_rewrites"] == [("canon_new", "canon_old")]

    def test_plan_comment_duplicate_cleanup_prefers_dated_over_null(self):
        rows = [
            {
                "id": 1,
                "comment_id": "null_id",
                "parent_comment_id": None,
                "comment_date": None,
            },
            {
                "id": 2,
                "comment_id": "dated_id",
                "parent_comment_id": None,
                "comment_date": datetime(2026, 3, 29, 1, 23, tzinfo=timezone.utc),
            },
        ]

        plan = _plan_comment_duplicate_cleanup(rows)

        assert plan["delete_ids"] == [1]
        assert plan["parent_rewrites"] == [("null_id", "dated_id")]

    def test_plan_comment_duplicate_cleanup_collapses_shifted_pairs(self):
        rows = [
            {
                "id": 1,
                "comment_id": "older_id",
                "parent_comment_id": None,
                "comment_date": datetime(2023, 10, 31, 8, 2, tzinfo=timezone.utc),
            },
            {
                "id": 2,
                "comment_id": "newer_id",
                "parent_comment_id": None,
                "comment_date": datetime(2023, 10, 31, 16, 2, tzinfo=timezone.utc),
            },
        ]

        plan = _plan_comment_duplicate_cleanup(rows)

        assert plan["delete_ids"] == [1]
        assert plan["parent_rewrites"] == [("older_id", "newer_id")]


class TestRegistryV3:
    def test_new_tool_names_in_registry(self):
        """New SA article tool names should exist in registry."""
        registry = create_default_registry()
        names = registry.list_names()
        assert "get_sa_articles" in names
        assert "get_sa_article_detail" in names
        assert "get_sa_market_news" in names
