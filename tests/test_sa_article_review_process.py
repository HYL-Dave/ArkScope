"""A recorded process cannot survive a boot, even when its PID is reused."""

import pytest

from src.sa import article_review_process as process


def test_previous_boot_is_dead_before_signalling_reused_pid(monkeypatch):
    state = dict(pid=1234, process_identity=dict(pid=1234, boot_id="previous-boot",
                 start_ticks="123", instance_nonce="previous-instance"))
    monkeypatch.setattr(process.Path, "read_text", lambda path: "current-boot")
    calls = []
    def denied(pid, signal):
        calls.append((pid, signal))
        raise PermissionError("pid now belongs to another user")
    monkeypatch.setattr(process.os, "kill", denied)
    assert process.process_status(state) == "dead"
    assert calls == []


@pytest.mark.parametrize("boot", ["same-boot", ""])
def test_same_or_unknown_boot_does_not_authorize_recovery(monkeypatch, boot):
    state = dict(pid=1234, process_identity=dict(pid=1234, boot_id="same-boot",
                 start_ticks="123", instance_nonce="instance"))
    monkeypatch.setattr(process.Path, "read_text", lambda path: boot)
    def denied(*args):
        raise PermissionError()
    monkeypatch.setattr(process.os, "kill", denied)
    assert process.process_status(state) == "uncertain"


@pytest.mark.parametrize("error", [FileNotFoundError, PermissionError, OSError])
def test_unreadable_boot_id_never_authorizes_dead_process_recovery(monkeypatch, error):
    state = dict(pid=1234, process_identity=dict(pid=1234, boot_id="recorded-boot",
                 start_ticks="123", instance_nonce="recorded-instance"))
    original_read = process.Path.read_text

    def unreadable(path, *args, **kwargs):
        if str(path) == "/proc/sys/kernel/random/boot_id":
            raise error("synthetic boot probe failure")
        return original_read(path, *args, **kwargs)

    def forbidden_signal(*args):
        pytest.fail("unknown boot must not probe a potentially reused PID")

    monkeypatch.setattr(process.Path, "read_text", unreadable)
    monkeypatch.setattr(process.os, "kill", forbidden_signal)
    assert process.process_status(state) == "uncertain"
