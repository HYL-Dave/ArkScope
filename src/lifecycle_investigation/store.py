"""Read and verify immutable historical investigation receipts."""

from contextlib import contextmanager
from pathlib import Path
import re
import sqlite3
import json

from src.auth_drivers.structured_model_result import WebModelError
from src.auth_drivers.structured_model_usage import token_totals, validate_usage_observation
from src.lifecycle_investigation.schema import verify_journal
from src.lifecycle_journal_codec import digest_json
from src.lifecycle_public_sources import canonical_source_url, validate_source_read_report


def _id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,180}", value):
        raise ValueError("investigation_integrity")
    return value


def _decoded(raw, digest):
    try:
        value = json.loads(raw)
        if digest_json(value) != digest:
            raise ValueError()
        return value
    except (ValueError, TypeError):
        raise ValueError("investigation_integrity") from None


def _validate_observations(row):
    """A valid digest alone does not bind reported usage to completed calls."""
    try:
        calls = {call["call_id"]: call for call in row["calls"]}
        usages = {}
        for step in row["steps"]:
            payload = step["payload"]
            if step["kind"] == "model_result":
                identity = payload["call_id"]
                if (identity in usages or identity not in calls or calls[identity]["terminal"] != "completed"
                        or payload["remote_id"] != calls[identity]["remote_id"]):
                    raise ValueError()
                usages[identity] = token_totals(payload["usage"])
                if payload["usage_observation"] is not None:
                    observation = validate_usage_observation(payload["usage_observation"])
                    if any(observation["values"][key] != value for key, value in usages[identity].items()):
                        raise ValueError()
            elif step["kind"] == "source_read":
                if (set(payload) != {"url", "http_requests", "observations"}
                        or canonical_source_url(payload["url"]) != payload["url"]):
                    raise ValueError()
                validate_source_read_report({"requests": payload["http_requests"], "observations": payload["observations"]},
                    max_requests=row["binding"]["runtime"]["http_requests"])
        result = row["result"]
        if result is None:
            return
        stats = result["stats"]
        if type(stats["model_submissions"]) is not int or stats["model_submissions"] != len(calls):
            raise ValueError()
        totals = token_totals({key: stats[key] for key in ("input_tokens", "output_tokens")})
        for key, total in totals.items():
            values = [usage[key] for usage in usages.values()]
            expected = sum(values) if len(values) == len(calls) and all(value is not None for value in values) else None
            if total != expected:
                raise ValueError()
        if type(result["gaps"]) is not list:
            raise ValueError()
        for gap in result["gaps"]:
            if (type(gap) is not dict or set(gap) != {"url", "reason", "corpus"}
                    or type(gap["reason"]) is not str or re.fullmatch(r"[a-z_]{1,100}", gap["reason"]) is None
                    or gap["corpus"] not in (None, "news", "sa_market_news")
                    or (gap["url"] is not None and canonical_source_url(gap["url"]) != gap["url"])):
                raise ValueError()
    except (KeyError, TypeError, ValueError, WebModelError):
        raise ValueError("investigation_integrity") from None


class InvestigationStore:
    def __init__(self, path):
        self.path = Path(path).resolve()

    @contextmanager
    def connection(self):
        conn = None
        try:
            conn = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=10)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys=ON")
            verify_journal(conn)
            conn.execute("BEGIN")
            yield conn
        except sqlite3.Error:
            raise ValueError("investigation_recording_unavailable") from None
        finally:
            if conn is not None:
                conn.close()

    @staticmethod
    def row(conn, run_id):
        row = conn.execute("SELECT * FROM lifecycle_investigation_jobs WHERE run_id=?", (_id(run_id),)).fetchone()
        if row is None:
            raise KeyError(run_id)
        binding = _decoded(row["header_json"], row["header_sha256"])
        if binding.get("version") != 2 or binding["target"]["ticker"] != row["ticker"]:
            raise ValueError("investigation_integrity")
        return dict(row), binding

    @classmethod
    def capture_on_connection(cls, conn, run_id, *, include_sources=True):
        row, binding = cls.row(conn, run_id)
        return {
            "row": row, "binding": binding,
            "steps": conn.execute("SELECT * FROM lifecycle_investigation_steps WHERE run_id=? ORDER BY ordinal", (run_id,)).fetchall(),
            "saved": conn.execute("SELECT * FROM lifecycle_investigation_results WHERE run_id=?", (run_id,)).fetchone(),
            "sources": conn.execute("SELECT * FROM lifecycle_investigation_sources WHERE run_id=? ORDER BY rowid", (run_id,)).fetchall() if include_sources else [],
            "adopted": conn.execute("SELECT 1 FROM lifecycle_investigation_acceptances WHERE run_id=?", (run_id,)).fetchone() is not None,
            "calls": [dict(item) for item in conn.execute("SELECT call_id,remote_id,terminal FROM lifecycle_investigation_calls WHERE run_id=? ORDER BY rowid", (run_id,))],
        }

    @staticmethod
    def decode_capture(capture):
        steps = [{"ordinal": item["ordinal"], "kind": item["kind"], "at": item["created_at"],
                  "payload": _decoded(item["payload_json"], item["payload_sha256"])}
            for item in capture["steps"]]
        saved = capture["saved"]
        sources = {item["source_id"]: _decoded(item["payload_json"], item["payload_sha256"])
            for item in capture["sources"]}
        row = {**capture["row"], "binding": capture["binding"], "steps": steps, "sources": sources, "adopted": capture["adopted"],
            "calls": capture["calls"],
            "result": None if saved is None else _decoded(saved["payload_json"], saved["payload_sha256"]),
            "result_sha256": None if saved is None else saved["payload_sha256"]}
        _validate_observations(row)
        return row

    @classmethod
    def read_on_connection(cls, conn, run_id, *, include_sources=True):
        return cls.decode_capture(cls.capture_on_connection(conn, run_id, include_sources=include_sources))

    def read(self, run_id, *, include_sources=True):
        with self.connection() as conn:
            capture = self.capture_on_connection(conn, run_id, include_sources=include_sources)
        # Owned reads release their snapshot before decoding large source bodies.
        return self.decode_capture(capture)

    def latest(self, ticker):
        with self.connection() as conn:
            row = conn.execute("SELECT run_id FROM lifecycle_investigation_jobs WHERE ticker=? ORDER BY rowid DESC LIMIT 1", (ticker,)).fetchone()
        return None if row is None else self.read(row[0], include_sources=False)
