"""Bounded lifetime and checkpoint channel for one price worker process."""

import json
import os
import select
import signal
import subprocess
import tempfile
import time

from src.price_progress import PREFIX, sanitize_progress

_OUTPUT_LIMIT = 65_536
_DIAGNOSTIC_LIMIT = 2_097_152
_POLL_SECONDS = 0.2
_TERM_GRACE_SECONDS = 0.5
_REAP_SECONDS = 1.0


def _signal_worker(process, signum):
    try:
        if os.name == "posix":
            os.killpg(process.pid, signum)
        elif signum == signal.SIGTERM:
            process.terminate()
        else:
            process.kill()
    except ProcessLookupError:
        pass


def _stop_worker(process):
    _signal_worker(process, signal.SIGTERM)
    try:
        process.wait(timeout=_TERM_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        pass
    # The process may exit while a descendant still holds its pipe/connection.
    _signal_worker(process, getattr(signal, "SIGKILL", signal.SIGTERM))
    try:
        process.communicate(timeout=_REAP_SECONDS)
    except subprocess.TimeoutExpired:
        if process.stdout is not None:
            process.stdout.close()
        process.wait(timeout=_REAP_SECONDS)


def _checkpoints(stream):
    end = os.fstat(stream.fileno()).st_size
    # pread leaves the child's shared stderr file offset untouched.
    data = os.pread(stream.fileno(), _OUTPUT_LIMIT, max(0, end - _OUTPUT_LIMIT)).decode("utf-8", errors="replace")
    for line in data.splitlines():
        if not line.startswith(PREFIX) or len(line) > 1024:
            continue
        try:
            value = sanitize_progress(json.loads(line[len(PREFIX):]))
        except (ValueError, TypeError):
            value = None
        if value is not None:
            yield value


def supervise_prices(argv, *, cwd, timeout_seconds, on_progress=None):
    deadline = time.monotonic() + timeout_seconds
    progress = None
    # A private, unlinked file prevents raw provider stderr or inherited stderr
    # pipes from becoming public evidence or blocking EOF at child exit.
    with tempfile.TemporaryFile() as diagnostic_stream:
        process = subprocess.Popen(argv, cwd=cwd, stdout=subprocess.PIPE,
                                   stderr=diagnostic_stream, start_new_session=(os.name == "posix"))
        stopped = False
        output = bytearray()
        stdout_closed = False
        try:
            while True:
                remaining = deadline - time.monotonic()
                timed_out = remaining <= 0
                protocol_error = False
                ready = False
                if not timed_out:
                    if stdout_closed:
                        time.sleep(min(_POLL_SECONDS, remaining))
                    else:
                        readable, _, _ = select.select([process.stdout], [], [], min(_POLL_SECONDS, remaining))
                        ready = bool(readable)
                        if ready:
                            chunk = os.read(process.stdout.fileno(), min(4096, _OUTPUT_LIMIT + 1 - len(output)))
                            output.extend(chunk)
                            stdout_closed = not chunk
                checkpoint = next(reversed(list(_checkpoints(diagnostic_stream))), None)
                if checkpoint is not None and checkpoint != progress:
                    progress = checkpoint
                    if on_progress is not None:
                        on_progress(dict(progress))
                exited = process.poll() is not None
                protocol_error = (
                    len(output) > _OUTPUT_LIMIT
                    or os.fstat(diagnostic_stream.fileno()).st_size > _DIAGNOSTIC_LIMIT
                    or (exited and not stdout_closed and not ready)
                )
                if timed_out or protocol_error:
                    _stop_worker(process)
                    stopped = True
                    return {"returncode":process.returncode or 1, "stdout":"",
                            "timed_out":timed_out, "protocol_error":protocol_error, "progress":progress}
                if exited and stdout_closed:
                    return {"returncode":process.returncode, "stdout":output.decode("utf-8", errors="replace"),
                            "timed_out":False, "protocol_error":False, "progress":progress}
        finally:
            if not stopped:
                _stop_worker(process)
            if process.stdout is not None:
                process.stdout.close()
