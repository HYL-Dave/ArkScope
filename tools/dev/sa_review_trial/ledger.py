"""Explicit private storage with durable replacement and non-reentrant locks."""

from contextlib import contextmanager
import fcntl
import json
import math
import os
from pathlib import Path
import stat
import tempfile
from uuid import uuid4


class TrialLedger:
    def __init__(self, root):
        self.root = Path(root).absolute()

    @classmethod
    def create(cls, root):
        root = Path(root).absolute()
        root.mkdir(mode=0o700, parents=False, exist_ok=False)
        for name in ("state.lock", "session.lock"):
            fd = os.open(root / name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
        value = cls(root)
        value._write({"format": 1, "instance_id": uuid4().hex, "grants": {}})
        return value

    @classmethod
    def open(cls, root):
        value = cls(root)
        value.read()
        return value

    def _check(self):
        for path in (self.root, *(self.root / n for n in ("state.lock", "session.lock", "state.json"))):
            info = path.lstat()
            expected = stat.S_ISDIR if path == self.root else stat.S_ISREG
            if (not expected(info.st_mode) or info.st_uid != os.getuid() or
                    stat.S_IMODE(info.st_mode) & 0o077):
                raise ValueError("trial_private_state_required")

    @contextmanager
    def edit(self):
        self._check()
        fd = os.open(self.root / "state.lock", os.O_RDWR | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            with (self.root / "state.json").open() as stream:
                state = json.load(stream)
            if state.get("format") != 1 or not isinstance(state.get("grants"), dict):
                raise ValueError("trial_state_invalid")
            yield state
            self._write(state)
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def _write(self, state):
        fd, name = tempfile.mkstemp(prefix=".state-", dir=self.root)
        try:
            with os.fdopen(fd, "w") as stream:
                json.dump(state, stream, sort_keys=True, separators=(",", ":"), allow_nan=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, self.root / "state.json")
            directory = os.open(self.root, os.O_DIRECTORY | os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            if os.path.exists(name):
                os.unlink(name)

    def read(self):
        with self.edit() as state:
            return json.loads(json.dumps(state))

    def refresh_save_started(self, authorization_id, key, *, at):
        if type(at) not in (int, float) or not math.isfinite(at) or at < 0:
            raise ValueError("trial_refresh_time_invalid")
        with self.edit() as state:
            grant = state["grants"][authorization_id]
            attempt = grant["attempts"][key]
            if (grant["status"] not in {"running", "paused"} or attempt["status"] != "running"
                    or attempt.get("token_refresh") is not None):
                raise ValueError("trial_refresh_not_authorized")
            # Intent is durable BEFORE entering a separate store transaction.
            attempt["token_refresh"] = dict(status="save_started", attempted_at=at, saved_at=None)

    def refresh_save_finished(self, authorization_id, key, *, at, saved):
        if type(at) not in (int, float) or not math.isfinite(at) or at < 0 or type(saved) is not bool:
            raise ValueError("trial_refresh_time_invalid")
        with self.edit() as state:
            event = state["grants"][authorization_id]["attempts"][key]["token_refresh"]
            if event["status"] != "save_started":
                raise ValueError("trial_refresh_state_invalid")
            event.update(status="saved" if saved else "save_uncertain", saved_at=at if saved else None)

    def acquire_session(self):
        self._check()
        fd = os.open(self.root / "session.lock", os.O_RDWR | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            raise ValueError("trial_concurrent_execution") from None
        return fd

    @staticmethod
    def release_session(fd):
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
