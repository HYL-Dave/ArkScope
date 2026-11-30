"""Typed fresh-interpreter publication for owners in threaded Linux processes.

Only publish-bytes and verify-root commands cross private bounded pipes. Asset
filesystem checks and the owner MAC protocol stay in article_review_assets.
There is no callable, module name, or executable supplied by an IPC command.
"""

from __future__ import annotations

import math
import os
from pathlib import Path
import selectors
import signal
import struct
import subprocess
import sys
import time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


_HEADER_LIMIT = 8192
_REPLY_LIMIT = 4096
_BYTES_LIMIT = 160_000_000  # The admitted 40-million-pixel RGBA raster.


class _Identity(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    device: int = Field(ge=0)
    inode: int = Field(gt=0)


class _Command(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False)
    schema_version: int = Field(ge=1, le=1)
    operation: Literal["publish", "verify"]
    root: str = Field(max_length=4096, repr=False)
    profile_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$", repr=False)
    expected: _Identity | None
    secret: str = Field(pattern=r"^[0-9a-f]{64}$", repr=False)
    size: int = Field(ge=0, le=_BYTES_LIMIT)
    deadline: float = Field(gt=0)


class _Verification(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    valid: bool


def _assets():
    from src.sa import article_review_assets
    return article_review_assets


def _remaining(deadline):
    return _assets()._publication_remaining(deadline)


def publication_receipt_before(owner, data: bytes, *, deadline: float) -> dict:
    """Publish bytes using this owner's explicit binding/key; do not adopt it yet."""
    owner.assert_usable()
    if not isinstance(data, bytes) or len(data) > _BYTES_LIMIT:
        raise _assets().ReviewAssetError("review_blob_invalid")
    return _request_before(owner, "publish", owner._bound, data, deadline)


def verify_binding_before(owner, binding: tuple[int, int], *, deadline: float) -> dict:
    """Recheck root identity with the same absolute publication deadline."""
    return _request_before(owner, "verify", binding, b"", deadline)


def _request_before(owner, operation, binding, data, deadline):
    assets = _assets()
    owner.assert_usable()
    try:
        if (sys.platform != "linux" or signal.getsignal(signal.SIGCHLD) != signal.SIG_DFL
                or type(deadline) not in (int, float) or not math.isfinite(deadline)):
            raise assets.ReviewAssetError("review_secure_io_unavailable")
        _remaining(deadline)
        command = _Command(schema_version=1, operation=operation, root=str(owner.root),
                           profile_id=owner.profile_id,
                           expected=None if binding is None else dict(device=binding[0], inode=binding[1]),
                           secret=owner._publication_secret.hex(), size=len(data), deadline=deadline)
        header = assets._json_bytes(command.model_dump())
        if len(header) > _HEADER_LIMIT:
            raise assets.ReviewAssetError("review_publication_uncertain")
        value = _exchange(struct.pack("!I", len(header)) + header, data, deadline)
        if operation == "publish":
            result = assets._PublicationBinding.model_validate(value).model_dump()
        else:
            result = _Verification.model_validate(value).model_dump()
            if not result["valid"]:
                raise assets.ReviewAssetError("review_profile_replaced")
        _remaining(deadline)
        owner.assert_usable()
        return result
    except BaseException as exc:
        owner.invalidate_publication()
        if isinstance(exc, assets.ReviewAssetError):
            raise
        if isinstance(exc, Exception):
            raise assets.ReviewAssetError("review_publication_uncertain") from None
        raise


def _observe(pid):
    return os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)


def _cleanup(process, ownership_lost):
    if ownership_lost:
        # Prevent Popen's destructor from issuing a second wait on a lost PID.
        process.returncode = 0
        return
    try:
        _observe(process.pid)
    except ChildProcessError:
        process.returncode = 0
        raise _assets().ReviewAssetError("review_publication_uncertain") from None
    # WNOWAIT keeps even an exited child as the reservation for its PID/PGID.
    # No poll/communicate/wait or Popen context manager may run before this.
    try:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    finally:
        try:
            try:
                os.kill(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        finally:
            try:
                _, status = os.waitpid(process.pid, 0)
                process.returncode = os.waitstatus_to_exitcode(status)
            except ChildProcessError:
                process.returncode = 0
                raise _assets().ReviewAssetError("review_publication_uncertain") from None


def _exchange(header, data, deadline):
    assets = _assets()
    _remaining(deadline)
    process = subprocess.Popen(
        [sys.executable, "-I", str(Path(__file__).absolute()), "--worker"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        bufsize=0, env={"LANG": "C", "LC_ALL": "C"}, close_fds=True,
        start_new_session=True, cwd="/",
    )
    ownership_lost = False
    reply = bytearray()
    try:
        with selectors.DefaultSelector() as selector:
            os.set_blocking(process.stdin.fileno(), False)
            os.set_blocking(process.stdout.fileno(), False)
            selector.register(process.stdin, selectors.EVENT_WRITE)
            selector.register(process.stdout, selectors.EVENT_READ)
            frames = (memoryview(header), memoryview(data))
            frame, offset = 0, 0
            while True:
                remaining = _remaining(deadline)
                try:
                    status = _observe(process.pid)
                except ChildProcessError:
                    ownership_lost = True
                    raise assets.ReviewAssetError("review_publication_uncertain") from None
                if status is not None:
                    if status.si_code != os.CLD_EXITED or status.si_status != 0 or frame != len(frames):
                        raise assets.ReviewAssetError("review_publication_uncertain")
                    break
                for key, _ in selector.select(min(0.01, remaining)):
                    if key.fileobj is process.stdout:
                        chunk = os.read(key.fd, _REPLY_LIMIT + 1 - len(reply))
                        reply.extend(chunk)
                        if len(reply) > _REPLY_LIMIT:
                            raise assets.ReviewAssetError("review_publication_uncertain")
                        if not chunk:
                            selector.unregister(key.fileobj)
                    else:
                        try:
                            offset += os.write(key.fd, frames[frame][offset:offset + 65536])
                        except BlockingIOError:
                            continue
                        while frame < len(frames) and offset == len(frames[frame]):
                            frame, offset = frame + 1, 0
                        if frame == len(frames):
                            selector.unregister(key.fileobj)
                            process.stdin.close()
    finally:
        try:
            _cleanup(process, ownership_lost)
        finally:
            process.stdin.close()
            # Only after cleanup may EOF be trusted; helpers can inherit stdout.
            try:
                if not ownership_lost:
                    while len(reply) <= _REPLY_LIMIT:
                        chunk = os.read(process.stdout.fileno(), _REPLY_LIMIT + 1 - len(reply))
                        if not chunk:
                            break
                        reply.extend(chunk)
            except BlockingIOError:
                pass
            finally:
                process.stdout.close()
    _remaining(deadline)
    if len(reply) > _REPLY_LIMIT:
        raise assets.ReviewAssetError("review_publication_uncertain")
    return assets._json_read(bytes(reply))


def _read_exact(stream, size):
    data = stream.read(size)
    if len(data) != size:
        raise ValueError
    return data


def _worker():
    import resource

    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    assets = _assets()
    stream = sys.stdin.buffer
    size, = struct.unpack("!I", _read_exact(stream, 4))
    if not 0 < size <= _HEADER_LIMIT:
        raise ValueError
    command = _Command.model_validate(assets._json_read(_read_exact(stream, size)))
    if command.operation == "verify" and (command.size != 0 or command.expected is None):
        raise ValueError
    _remaining(command.deadline)
    data = _read_exact(stream, command.size)
    if stream.read(1):
        raise ValueError
    _remaining(command.deadline)
    expected = None if command.expected is None else (command.expected.device, command.expected.inode)
    owner = assets.ReviewAssets(Path(command.root), command.profile_id)
    if expected is not None and owner._bound != expected:
        raise assets.ReviewAssetError("review_profile_replaced")
    if command.operation == "publish":
        owner._publication_secret = bytes.fromhex(command.secret)
        result = owner._publication_binding(owner.put_blob(data))
    else:
        result = {"valid": owner._bound == expected}
    _remaining(command.deadline)
    reply = assets._json_bytes(result)
    if len(reply) > _REPLY_LIMIT:
        raise ValueError
    sys.stdout.buffer.write(reply)
    sys.stdout.buffer.flush()


if __name__ == "__main__":
    if sys.argv[1:] != ["--worker"]:
        raise SystemExit(2)
    # Only the trusted installed source root, never CWD or an IPC import path.
    sys.path.insert(0, str(Path(__file__).absolute().parents[2]))
    try:
        _worker()
    except BaseException:
        raise SystemExit(1) from None
