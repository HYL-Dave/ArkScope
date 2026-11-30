"""Finite lifetime and allowlisted checkpoints for an owned news worker."""

import json
import os
import select
import signal
import subprocess
import tempfile
import time

from src.news_normalized.ibkr_diagnostics import MAX_NEWS_REPORT_BYTES, NEWS_PROGRESS_PREFIX, sanitize_news_progress


def _signal(process, signum):
    try:
        if os.name == "posix":
            os.killpg(process.pid, signum)
        elif signum == signal.SIGTERM:
            process.terminate()
        else:
            process.kill()
    except ProcessLookupError:
        pass


def _stop(process):
    _signal(process, signal.SIGTERM)
    try:
        process.wait(timeout=.5)
    except subprocess.TimeoutExpired:
        pass
    _signal(process, getattr(signal, "SIGKILL", signal.SIGTERM))
    try:
        process.wait(timeout=1)
        return True
    except subprocess.TimeoutExpired:
        return False


def supervise_news(argv, *, cwd, timeout_seconds, allowed_tickers, on_progress=None):
    deadline = time.monotonic() + timeout_seconds
    argv = list(argv)
    if "src.news_normalized.ibkr_cli" in argv:
        argv.extend(["--news-budget-seconds", str(max(.001, deadline - time.monotonic())), "--news-progress"])
    progress = None
    final = bytearray()
    pending = bytearray()
    timed_out = protocol_error = False
    with tempfile.TemporaryFile() as stderr:
        process = subprocess.Popen(argv, cwd=cwd, stdout=subprocess.PIPE, stderr=stderr,
                                   start_new_session=(os.name == "posix"))
        try:
            closed = False
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    timed_out = True
                    break
                if os.fstat(stderr.fileno()).st_size > 2_097_152:
                    protocol_error = True
                    break
                ready = False
                if not closed:
                    readable, _, _ = select.select([process.stdout], [], [], min(.1, remaining))
                    if readable:
                        ready = True
                        chunk = os.read(process.stdout.fileno(), 8192)
                        closed = not chunk
                        pending.extend(chunk)
                        while b"\n" in pending:
                            raw, _, rest = pending.partition(b"\n")
                            pending = bytearray(rest)
                            line = raw.decode("utf-8", errors="replace")
                            if line.startswith(NEWS_PROGRESS_PREFIX):
                                try:
                                    value = sanitize_news_progress(json.loads(line[len(NEWS_PROGRESS_PREFIX):]), allowed_tickers=allowed_tickers) if len(raw) <= 4096 else None
                                except (ValueError, TypeError):
                                    value = None
                                if value is None or (progress and any(value["committed_counts"].get(key, 0) < count for key, count in progress["committed_counts"].items())):
                                    protocol_error = True
                                    break
                                progress = value
                                if on_progress:
                                    on_progress(dict(value))
                            else:
                                final.extend(raw + b"\n")
                        if len(final) + len(pending) > MAX_NEWS_REPORT_BYTES or (pending.startswith(NEWS_PROGRESS_PREFIX.encode()) and len(pending) > 4096):
                            protocol_error = True
                else:
                    time.sleep(min(.05, remaining))
                if protocol_error:
                    break
                if process.poll() is not None:
                    if closed:
                        final.extend(pending)
                        break
                    if not ready:
                        protocol_error = True  # An inherited pipe must not keep this worker alive.
                        break
        finally:
            cleanup_complete = _stop(process)
            process.stdout.close()
    return {"returncode": process.returncode if process.returncode is not None else 1,
            "stdout": "" if timed_out or protocol_error else final.decode("utf-8", errors="replace"),
            "timed_out": timed_out, "protocol_error": protocol_error,
            "progress": progress, "cleanup_complete": cleanup_complete}
