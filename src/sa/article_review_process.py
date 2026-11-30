"""Local Linux process identity probes; uncertainty never grants recovery."""

import os
from pathlib import Path


def _stamp(pid):
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except FileNotFoundError:
        raise ProcessLookupError() from None
    # comm is parenthesized and may itself contain spaces or parentheses.
    start = stat.rsplit(")", 1)[1].split()[19]
    if not boot or not start.isdecimal():
        raise ValueError("review_process_identity_uncertain")
    return boot, start


def process_identity(instance_nonce):
    pid = os.getpid()
    try:
        boot, start = _stamp(pid)
    except (OSError, ValueError, IndexError):
        raise ValueError("review_process_identity_uncertain") from None
    return dict(pid=pid, start_ticks=start, boot_id=boot, instance_nonce=instance_nonce)


def process_status(state):
    """Return dead, live or uncertain. Only dead authorizes journal recovery."""
    pid = state.get("pid")
    if type(pid) is not int or not 0 < pid <= 2**31 - 1:
        return "uncertain"
    identity = state.get("process_identity")
    valid_identity = (isinstance(identity, dict) and identity.get("pid") == pid
        and all(isinstance(identity.get(k), str) and identity[k]
                for k in ("start_ticks", "boot_id", "instance_nonce")))
    if valid_identity:
        try:
            boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        except OSError:
            return "uncertain"
        if not boot:
            return "uncertain"
        if identity["boot_id"] != boot:
            return "dead"
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return "dead"
    except OSError:
        return "uncertain"
    if not valid_identity:
        return "uncertain"
    try:
        boot, start = _stamp(pid)
    except ProcessLookupError:
        return "dead"
    except (OSError, ValueError, IndexError):
        return "uncertain"
    return "live" if (identity["boot_id"], identity["start_ticks"]) == (boot, start) else "dead"
