from dataclasses import replace
import json
from pathlib import Path
import sys
import threading
import time

import pytest

from tests.test_subscription_account_usage import _token_record, _wait_for_process_exit, _write_codex_fixture


@pytest.fixture
def anyio_backend():
    return "asyncio"


def test_codex_poll_checks_stop_while_peer_is_silent_and_reaps_process(tmp_path):
    from src.auth_drivers.codex_app_server_runtime import run_authenticated_codex_operation

    executable, _, pid_path = _write_codex_fixture(tmp_path, hang_method="model/list")
    entered = None

    class StopRequested(Exception):
        pass

    def poll():
        if entered is not None and time.monotonic() - entered > 0.1:
            raise StopRequested

    def operation(session, context):
        nonlocal entered
        entered = time.monotonic()
        return session.request(4, "model/list", {})

    started = time.monotonic()
    with pytest.raises(StopRequested):
        run_authenticated_codex_operation(
            record=_token_record(), client_name="web-runtime-test", timeout_seconds=5, executable=executable,
            poll_check=poll, allowed_notifications=frozenset(), operation=operation,
        )
    assert time.monotonic() - started < 3
    _wait_for_process_exit(int(pid_path.read_text()))


def test_codex_poll_checks_stop_while_peer_does_not_read_stdin(tmp_path):
    from src.auth_drivers.codex_app_server_runtime import run_authenticated_codex_operation, terminate_process_group

    executable, _, pid_path = _write_codex_fixture(tmp_path, hang_method="model/list")
    entered, cleanup = threading.Event(), threading.Event()
    processes = []
    started_at = None

    class StopRequested(Exception):
        pass

    def operation(session, context):
        nonlocal started_at
        processes.append(session.process)
        session._write({"id": 4, "method": "model/list", "params": {}})
        started_at = time.monotonic()
        entered.set()
        return session.request(5, "turn/start", {"text": "x" * 2_000_000})

    def poll():
        if started_at is not None and time.monotonic() - started_at > 0.1:
            raise StopRequested

    # A regression must fail, not leave the test process waiting on a full pipe.
    def watchdog():
        if entered.wait(3) and not cleanup.wait(2):
            for process in processes:
                terminate_process_group(process)

    guard = threading.Thread(target=watchdog)
    guard.start()
    try:
        with pytest.raises(StopRequested):
            run_authenticated_codex_operation(
                record=_token_record(), client_name="web-runtime-test", timeout_seconds=5, executable=executable,
                poll_check=poll, max_request_bytes=3_000_000,
                allowed_notifications=frozenset(), operation=operation,
            )
    finally:
        cleanup.set()
        entered.set()
        guard.join(4)
    _wait_for_process_exit(int(pid_path.read_text()))
