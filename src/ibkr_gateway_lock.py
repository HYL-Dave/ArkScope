"""Shared IBKR Gateway admission lock across the whole app.

Every IBKR consumer serializes on the same mutex: the scheduler's ``run_source``
(IBKR sources), the standalone direct price backfill
(``market_data_direct.backfill_prices_direct``), and the future intraday-behavior operation. The
Gateway supports multiple client IDs. ArkScope deliberately serializes consumers to keep
shared historical-request pacing and local writer admission predictable, across both threads
and processes. Separating those policies requires a separate review.

Two layers, both required:
- ``IBKR_THREAD_LOCK`` (in-process ``threading.Lock``) — one IBKR op per sidecar process.
- ``IBKR_FILE_LOCK`` (``flock`` on ``data/locks/ibkr_gateway.lock``) — one IBKR op across
  processes (the sidecar vs the daily_update CLI), since a threading.Lock can't see across them.

``ibkr_gateway_lock()`` is the context manager for standalone callers; the scheduler uses the two
singletons directly to keep its distinct skip-reason telemetry. The two paths share the SAME
objects, so they're mutually exclusive. NOTE: these locks are NOT re-entrant — a caller already
holding the gateway lock (e.g. the scheduler running a direct-backfill adapter) must NOT acquire
it again; pass that through explicitly rather than nesting.
"""

from __future__ import annotations

import logging
import json
import os
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parents[1]

# Default acquire timeout: one slow IBKR job must not wedge the others forever (matches the
# scheduler's historical _IBKR_LOCK_TIMEOUT_S).
DEFAULT_GATEWAY_TIMEOUT_S = 1800


def _safe_owner(value):
    if not isinstance(value, dict):
        return None
    source = value.get("source")
    source = source if isinstance(source, str) and source in {"ibkr_prices", "ibkr_news"} else None
    job = value.get("job_name")
    job = job if source is not None and job == f"collect.{source}" else None
    result = {"source": source, "job_name": job}
    for key in ("pid", "run_id"):
        item = value.get(key)
        result[key] = item if type(item) is int and item > 0 else None
    for key in ("started_at", "acquired_at"):
        item = value.get(key)
        try:
            parsed = datetime.fromisoformat(item.replace("Z", "+00:00")) if isinstance(item, str) and len(item) <= 64 else None
        except ValueError:
            parsed = None
        result[key] = parsed.isoformat() if parsed is not None and parsed.tzinfo is not None else None
    return result


def lock_dir() -> Path:
    """Lock-file directory (env-overridable so tests never collide with a live sidecar's
    locks). Identical resolution to the former data_scheduler._lock_dir + market_write_lock,
    so the SAME ``ibkr_gateway.lock`` / ``local_refresh.lock`` files are used everywhere."""
    return Path(os.environ.get("ARKSCOPE_LOCK_DIR") or (_REPO_ROOT / "data" / "locks"))


class FileLock:
    """flock(2) twin of a threading.Lock: serializes one PROCESS against another (a
    threading.Lock cannot see across processes). The kernel releases flock when the fd closes
    OR the process dies, so a crashed run never wedges the lock.

    Each instance is only ever acquired while its threading twin is held, so the instance
    itself needs no thread-safety. Non-POSIX (no fcntl) degrades to in-process-only locking
    with a one-time warning.
    """

    _warned = False

    def __init__(self, name: str):
        self._name = name
        self._fh = None

    def acquire(self, timeout: float = 0.0, poll: float = 5.0) -> bool:
        """timeout 0 → single non-blocking try; >0 → poll until the deadline."""
        try:
            import fcntl
        except ImportError:  # non-POSIX
            if not FileLock._warned:
                logger.warning("fcntl unavailable — cross-process locks degraded "
                               "to in-process only")
                FileLock._warned = True
            return True
        path = lock_dir() / f"{self._name}.lock"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fh = open(path, "a+")
        except OSError as e:
            # A broken lock dir must not brick collection: degrade, don't skip.
            logger.warning(f"file lock {path.name} unavailable ({e}); "
                           "cross-process exclusion degraded for this run")
            return True
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                self._fh = fh
                self.set_owner({})
                return True
            except OSError:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    fh.close()
                    return False
                time.sleep(min(poll, max(0.1, remaining)))

    def set_owner(self, owner: dict) -> None:
        if self._fh is None:
            return
        value = _safe_owner({**owner, "pid": os.getpid(),
                             "acquired_at": datetime.now(timezone.utc).isoformat()})
        try:
            self._fh.seek(0)
            self._fh.truncate()
            self._fh.write(json.dumps(value, sort_keys=True))
            self._fh.flush()
        except OSError:
            logger.debug("lock owner metadata unavailable for %s", self._name)

    def read_owner(self):
        try:
            import fcntl
            with open(lock_dir() / f"{self._name}.lock", "r") as fh:
                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raw = fh.read(2048)
                    return _safe_owner(json.loads(raw)) if len(raw) < 2048 else None
                else:
                    # Metadata left by an exited process is not an active owner.
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except (OSError, ImportError, ValueError):
            pass
        return None

    def release(self) -> None:
        if self._fh is None:
            return
        try:
            import fcntl

            self._fh.seek(0)
            self._fh.truncate()
            self._fh.flush()
            fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        except Exception:  # noqa: BLE001 — close below still drops the lock
            pass
        try:
            self._fh.close()
        finally:
            self._fh = None


# The ONE Gateway mutex (in-process + cross-process), shared by every IBKR consumer.
IBKR_THREAD_LOCK = threading.Lock()        # one Gateway op at a time within this process
IBKR_FILE_LOCK = FileLock("ibkr_gateway")  # one Gateway session across processes


@contextmanager
def ibkr_gateway_lock(timeout: float = DEFAULT_GATEWAY_TIMEOUT_S):
    """Hold the shared IBKR Gateway lock (thread + cross-process) for the duration. Raises
    ``TimeoutError`` if either layer can't be acquired within ``timeout`` (caller decides
    whether that's fatal or a skip). NOT re-entrant — do not call while already holding it."""
    if not IBKR_THREAD_LOCK.acquire(timeout=timeout):
        raise TimeoutError("IBKR gateway busy (in-process lock timeout)")
    file_held = False
    try:
        if not IBKR_FILE_LOCK.acquire(timeout=timeout):
            raise TimeoutError("IBKR gateway busy in another process (file lock timeout)")
        file_held = True
        yield
    finally:
        if file_held:
            IBKR_FILE_LOCK.release()
        IBKR_THREAD_LOCK.release()
