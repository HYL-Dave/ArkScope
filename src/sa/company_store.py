"""Bounded, content-addressed company observations in the existing SA store."""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3

from src import sa_capture_store
from src.sa.company_data import CompanyDataFailure, canonical_json, digest, normalize_capture, provider_symbol, require
from src.sa.company_table_diagnostics import period_qualification, structural_changes


DEFAULT_BUDGET_BYTES = 256 * 1024**2
BUDGET_ENV = "ARKSCOPE_SA_COMPANY_BUDGET_BYTES"


def _budget_bytes():
    raw = os.environ.get(BUDGET_ENV, str(DEFAULT_BUDGET_BYTES))
    require(raw.isascii() and raw.isdigit() and 0 < int(raw) < 2**63, "sa_company_budget_invalid")
    return int(raw)


def _stored_body(row):
    body = json.loads(row["body_json"])
    require(digest(body) == row["observation_id"], "sa_company_observation_invalid")
    require((body["ticker"], body["statement"], body["view"], body["currency"])
            == (row["ticker"], row["statement"], row["period_view"], row["currency"]),
            "sa_company_observation_invalid")
    return body


def _diagnostics(body, baseline, *, basis, ambiguous=False):
    status = "ordering_ambiguous" if ambiguous else "available" if baseline is not None else "none"
    known = _stored_body(baseline) if baseline is not None and not ambiguous else None
    return {"previous_observation_id": baseline["observation_id"] if known is not None else None,
            "structural_changes": structural_changes(known, body, basis=basis, baseline_status=status),
            "period_qualification": period_qualification(body)}


def save_capture(payload, *, db_path=None):
    observation = normalize_capture(payload)
    budget = _budget_bytes()
    body = observation["body"]
    encoded = canonical_json(body)
    size = len(encoded.encode("utf-8"))
    now = datetime.now(timezone.utc).isoformat()
    try:
        with closing(sa_capture_store.connect(db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            baselines = conn.execute(
                "SELECT * FROM sa_company_observations WHERE ticker=? AND statement=? "
                "AND period_view=? AND currency=? ORDER BY last_captured_at DESC, observation_id LIMIT 2",
                (body["ticker"], body["statement"], body["view"], body["currency"]),
            ).fetchall()
            baseline = baselines[0] if baselines else None
            financial = body.get("dataset", "financials") == "financials"
            diagnostics = {}
            if financial:
                diagnostics = _diagnostics(body, baseline, basis="capture_baseline",
                                           ambiguous=len(baselines) > 1 and
                                           baselines[0]["last_captured_at"] == baselines[1]["last_captured_at"])
            if baseline is not None:
                known = _stored_body(baseline)
                # Research-table admission is outside the financial source-table batch.
                require(financial or known["layout_id"] != body["layout_id"]
                        or known["structure_sha256"] == body["structure_sha256"], "sa_company_structure_changed")
            previous = conn.execute("SELECT observation_id FROM sa_company_observations WHERE observation_id=?",
                                    (observation["observation_id"],)).fetchone()
            if previous is None:
                used = conn.execute("SELECT COALESCE(SUM(byte_count), 0) FROM sa_company_observations").fetchone()[0]
                require(used + size <= budget, "sa_company_budget_exceeded")
                conn.execute(
                    "INSERT INTO sa_company_observations VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (observation["observation_id"], body["ticker"], body["statement"], body["view"], body["currency"],
                     observation["captured_at"], observation["captured_at"], now, encoded, size),
                )
            else:
                conn.execute(
                    "UPDATE sa_company_observations SET last_captured_at=MAX(last_captured_at, ?) "
                    "WHERE observation_id=?", (observation["captured_at"], observation["observation_id"]),
                )
            conn.commit()
    except (OSError, sqlite3.Error) as exc:
        raise CompanyDataFailure("sa_company_store_unavailable") from exc
    except (KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, CompanyDataFailure):
            raise
        raise CompanyDataFailure("sa_company_observation_invalid") from exc
    return {"status": "ok", "observation_id": observation["observation_id"], "ticker": body["ticker"],
            "dataset": body.get("dataset", "financials"),
            "statement": body["statement"], "view": body["view"], "currency": body["currency"],
            "deduplicated": previous is not None, "coverage": body["coverage"],
            "structure_sha256": body["structure_sha256"], "budget_bytes": budget, **diagnostics}


def read_capture(ticker, statement, view, currency, *, observation_id=None, db_path=None):
    """Never migrate, create a DB, update last-seen state or contact a provider."""
    ticker = provider_symbol(ticker)
    path = Path(db_path or sa_capture_store.resolve_sa_db_path()).expanduser().resolve()
    try:
        if not path.exists():
            return None
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON")
            conn.execute("BEGIN")
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sa_company_observations'").fetchone():
                return None
            ticker_clause = "ticker=?"
            parameters = [ticker]
            if observation_id is not None and ticker == "BRK.B":
                ticker_clause = "ticker IN (?,?)"
                parameters.append("BRK-B")
            sql = f"SELECT * FROM sa_company_observations WHERE {ticker_clause} AND statement=? AND period_view=? AND currency=?"
            parameters.extend([statement, view, currency])
            if observation_id is not None:
                sql += " AND observation_id=?"
                parameters.append(observation_id)
            row = conn.execute(sql + " ORDER BY last_captured_at DESC, observation_id LIMIT 1", parameters).fetchone()
            if row is None:
                return None
            body = _stored_body(row)
            require((body["ticker"], body["statement"], body["view"], body["currency"])
                    == (row["ticker"], statement, view, currency), "sa_company_observation_invalid")
            diagnostics = {}
            if body.get("dataset", "financials") == "financials":
                scope = (row["ticker"], statement, view, currency)
                peers = conn.execute(
                    "SELECT 1 FROM sa_company_observations WHERE ticker=? AND statement=? AND period_view=? "
                    "AND currency=? AND last_captured_at=? AND observation_id<>? LIMIT 1",
                    (*scope, row["last_captured_at"], row["observation_id"]),
                ).fetchone()
                older = conn.execute(
                    "SELECT * FROM sa_company_observations WHERE ticker=? AND statement=? AND period_view=? "
                    "AND currency=? AND last_captured_at<? ORDER BY last_captured_at DESC, observation_id LIMIT 2",
                    (*scope, row["last_captured_at"]),
                ).fetchall()
                ambiguous = bool(peers) or (len(older) > 1 and
                                            older[0]["last_captured_at"] == older[1]["last_captured_at"])
                diagnostics = _diagnostics(body, older[0] if older else None,
                                           basis="adjacent_retained_snapshots", ambiguous=ambiguous)
            return {"observation_id": row["observation_id"], "first_captured_at": row["captured_at"],
                    "last_captured_at": row["last_captured_at"], "received_at": row["received_at"],
                    **body, **diagnostics}
    except (OSError, sqlite3.Error) as exc:
        raise CompanyDataFailure("sa_company_store_unavailable") from exc
    except (KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, CompanyDataFailure):
            raise
        raise CompanyDataFailure("sa_company_observation_invalid") from exc
