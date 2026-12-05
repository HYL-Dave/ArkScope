"""The current investigation must not retain an abandoned executable journal."""

from pathlib import Path
from contextlib import contextmanager
import json
import sqlite3
import time

import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("name", ["store", "review", "projection"])
def test_abandoned_case_journal_module_is_absent(name):
    assert not (ROOT / f"src/lifecycle_web_{name}.py").exists()


def test_current_review_has_its_own_module():
    assert (ROOT / "src/lifecycle_investigation/review.py").is_file()


@pytest.mark.parametrize("name", ["phase_usage", "validate_usage_report", "project_usage_report", "USAGE_COVERAGE"])
def test_obsolete_two_phase_usage_report_is_absent(name):
    from src.auth_drivers import structured_model_usage

    assert not hasattr(structured_model_usage, name)


@pytest.mark.parametrize("mutation", [None, "request_count", "headers", "credential_url"])
def test_current_reopened_source_diagnostics_use_the_report_validator(tmp_path, mutation):
    from src.lifecycle_journal_codec import canonical_json, digest_json
    from tests.lifecycle_archive_fixture import archived_decision

    c = archived_decision(tmp_path)
    payload = {"url": "https://issuer.example/notice", "http_requests": 1, "observations": [
        {"request_index": 1, "status": 403, "framing": None, "content_encoding": None,
         "declared_body_bytes": None, "received_body_bytes": 0, "decoded_body_bytes": 0,
         "result_code": "source_unavailable"}]}
    if mutation == "request_count":
        payload["http_requests"] = True
    elif mutation == "headers":
        payload["observations"][0]["headers"] = {"Authorization": "fixture-secret"}
    elif mutation == "credential_url":
        payload["url"] = "https://user:fixture-secret@issuer.example/notice"
    with sqlite3.connect(c["profile"]) as conn:
        ordinal = conn.execute("SELECT MAX(ordinal)+1 FROM lifecycle_investigation_steps WHERE run_id=?", (c["run_id"],)).fetchone()[0]
        conn.execute("INSERT INTO lifecycle_investigation_steps VALUES(?,?,?,?,?,?)",
            (c["run_id"], ordinal, "source_read", canonical_json(payload), digest_json(payload), c["now"][0]))
    if mutation is None:
        row = c["investigation"].read(c["run_id"], include_sources=False)
        assert row["steps"][-1]["payload"] == payload
    else:
        with pytest.raises(ValueError, match="^investigation_integrity$"):
            c["investigation"].read(c["run_id"], include_sources=False)
