"""Owner metadata is safe evidence only while the temporary flock is held."""

import json
import os
from datetime import datetime

import pytest

from src.ibkr_gateway_lock import FileLock


pytestmark = pytest.mark.skipif(os.name != "posix", reason="owner authority requires flock")
OWNER = {"source": "ibkr_prices", "job_name": "collect.ibkr_prices", "run_id": 33312,
         "started_at": "2026-10-03T03:51:58Z"}
PUBLIC_KEYS = {"source", "job_name", "run_id", "pid", "started_at", "acquired_at"}


@pytest.fixture
def owner_path(tmp_path, monkeypatch):
    monkeypatch.setenv("ARKSCOPE_LOCK_DIR", str(tmp_path))
    return tmp_path / "owner.lock"


def test_active_owner_is_allowlisted_and_observed_without_releasing_lock(owner_path):
    holder, reader, contender = FileLock("owner"), FileLock("owner"), FileLock("owner")
    assert holder.acquire()
    try:
        holder.set_owner({**OWNER, "pid": -42, "acquired_at": "private-time", "token": "PLANTED_SECRET",
                          "traceback": "PLANTED_SECRET", "host": "private-gateway"})
        observed = reader.read_owner()
        assert set(observed) == PUBLIC_KEYS
        assert observed["source"] == OWNER["source"]
        assert observed["job_name"] == OWNER["job_name"]
        assert observed["run_id"] == OWNER["run_id"]
        assert observed["pid"] == os.getpid()
        assert observed["started_at"] == "2026-10-03T03:51:58+00:00"
        assert datetime.fromisoformat(observed["acquired_at"]).tzinfo is not None
        assert "PLANTED_SECRET" not in json.dumps(observed)
        assert "private-gateway" not in owner_path.read_text()
        assert contender.acquire(timeout=0) is False
        assert reader.read_owner() == observed
    finally:
        holder.release()
        contender.release()
    assert reader.read_owner() is None
    assert owner_path.read_text() == ""


@pytest.mark.parametrize("bad_source", ["PLANTED_SECRET", None, [], {"token": "PLANTED_SECRET"}])
def test_active_owner_malformed_source_cannot_crash_or_expose_metadata(owner_path, bad_source):
    import fcntl

    with owner_path.open("w+") as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        held.write(json.dumps({**OWNER, "source": bad_source, "job_name": "PLANTED_SECRET"}))
        held.flush()
        observed = FileLock("owner").read_owner()
        assert observed is None or (set(observed) == PUBLIC_KEYS and observed["source"] is None
                                    and observed["job_name"] is None)
        assert "PLANTED_SECRET" not in json.dumps(observed)


@pytest.mark.parametrize("changes", [
    {"job_name": "collect.ibkr_news"}, {"pid": True, "run_id": False},
    {"pid": 0, "run_id": -1}, {"pid": "123", "run_id": 1.5},
    {"started_at": "2026-10-03T03:51:58", "acquired_at": "PLANTED_SECRET"},
    {"started_at": "x" * 100, "acquired_at": "2026-99-99T00:00:00Z"},
])
def test_active_owner_validates_each_public_field_without_echoing_raw_values(owner_path, changes):
    import fcntl

    raw = {**OWNER, "pid": os.getpid(), "acquired_at": "2026-10-03T04:00:00Z", **changes}
    with owner_path.open("w+") as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        held.write(json.dumps(raw))
        held.flush()
        observed = FileLock("owner").read_owner()
        assert set(observed) == PUBLIC_KEYS
        for field in changes:
            assert observed[field] is None
        assert observed["source"] == "ibkr_prices"
        assert "PLANTED_SECRET" not in json.dumps(observed)


@pytest.mark.parametrize("raw", ["{PLANTED_SECRET", "null", "[]", "x" * 2048, "x" * 4096])
def test_malformed_or_oversized_active_owner_is_unavailable(owner_path, raw):
    import fcntl

    with owner_path.open("w+") as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        held.write(raw)
        held.flush()
        assert FileLock("owner").read_owner() is None


def test_stale_owner_is_ignored_even_if_pid_is_alive_and_cleared_on_acquire(owner_path):
    with owner_path.open("w") as stream:
        json.dump({**OWNER, "pid": os.getpid(), "acquired_at": "2026-10-03T04:00:00Z"}, stream)
    holder, reader = FileLock("owner"), FileLock("owner")
    assert reader.read_owner() is None
    assert holder.acquire(timeout=0)
    try:
        observed = reader.read_owner()
        assert observed["source"] is None
        assert observed["job_name"] is None
        assert observed["run_id"] is None
        assert observed["started_at"] is None
        assert observed["pid"] == os.getpid()
        assert "33312" not in owner_path.read_text()
    finally:
        holder.release()
    assert owner_path.read_text() == ""
    assert reader.read_owner() is None


def test_reading_missing_owner_does_not_create_lock_file(owner_path):
    assert FileLock("owner").read_owner() is None
    assert not owner_path.exists()


def test_set_owner_without_holding_lock_cannot_replace_another_owner(owner_path):
    holder, stranger = FileLock("owner"), FileLock("owner")
    assert holder.acquire()
    try:
        holder.set_owner(OWNER)
        before = stranger.read_owner()
        stranger.set_owner({"source": "ibkr_news", "job_name": "collect.ibkr_news", "run_id": 99})
        assert stranger.read_owner() == before
    finally:
        holder.release()
