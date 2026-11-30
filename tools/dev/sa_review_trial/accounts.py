"""Private cross-process capacity with durable, fail-closed account leases."""

import asyncio
from contextlib import asynccontextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import time
from uuid import uuid4


def _private(fd, *, directory=False):
    info = os.fstat(fd)
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if (not expected(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) & 0o077 or not directory and info.st_nlink != 1):
        raise ValueError("trial_private_state_required")


def _plan(limits):
    if (type(limits) is not dict or not 1 <= len(limits) <= 8 or any(
            type(key) is not str or not re.fullmatch(r"[0-9a-f]{64}", key)
            or type(value) is not int or not 1 <= value <= 4 for key, value in limits.items())):
        raise ValueError("trial_account_plan_changed")
    return dict(limits)


class _Lease:
    def __init__(self):
        self.confirmed = False

    def complete(self):
        self.confirmed = True


class AccountGate:
    def __init__(self, root, limits):
        self.root, self.limits = Path(root).absolute(), _plan(limits)

    @classmethod
    def create(cls, root, limits):
        value = cls(root, limits)
        value.root.mkdir(mode=0o700, parents=False, exist_ok=False)
        directory = value._root()
        try:
            for key, capacity in value.limits.items():
                for name in (key + ".lock", *(key + f".{index}.lock" for index in range(capacity))):
                    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                                 0o600, dir_fd=directory)
                    os.close(fd)
                value._write(directory, key, dict(format=1, capacity=capacity, quarantined=False,
                    slots=[dict(state="idle", owner=None) for _ in range(capacity)], events=[]))
        finally:
            os.close(directory)
        return value

    @classmethod
    def open(cls, root, limits):
        value = cls(root, limits)
        for key in value.limits:
            value.inspect(key)
        return value

    def _root(self):
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            _private(fd, directory=True)
        except BaseException:
            os.close(fd)
            raise
        return fd

    @staticmethod
    def _open(directory, name):
        fd = os.open(name, os.O_RDWR | os.O_NOFOLLOW, dir_fd=directory)
        try:
            _private(fd)
        except BaseException:
            os.close(fd)
            raise
        return fd

    def _read(self, directory, key):
        if key not in self.limits:
            raise ValueError("trial_account_plan_changed")
        fd = self._open(directory, key + ".json")
        with os.fdopen(fd, "rb") as stream:
            data = stream.read(1048577)
        if len(data) > 1048576:
            raise ValueError("trial_account_state_invalid")
        try:
            state = json.loads(data)
        except (ValueError, UnicodeError):
            raise ValueError("trial_account_state_invalid") from None
        if type(state) is not dict or state.get("capacity") != self.limits[key]:
            raise ValueError("trial_account_plan_changed")
        if (set(state) != {"format", "capacity", "quarantined", "slots", "events"}
                or type(state["capacity"]) is not int or state["format"] != 1
                or type(state["quarantined"]) is not bool or type(state["slots"]) is not list
                or len(state["slots"]) != state["capacity"] or type(state["events"]) is not list
                or len(state["events"]) > 2048):
            raise ValueError("trial_account_state_invalid")
        for slot in state["slots"]:
            if (type(slot) is not dict or set(slot) != {"state", "owner"}
                    or slot["state"] not in {"idle", "active"}
                    or slot["state"] == "idle" and slot["owner"] is not None
                    or slot["state"] == "active" and (type(slot["owner"]) is not str
                        or not re.fullmatch(r"[0-9a-f]{64}", slot["owner"]))):
                raise ValueError("trial_account_state_invalid")
        return state

    @staticmethod
    def _write(directory, key, state):
        if len(state["events"]) > 2048:
            raise ValueError("trial_account_state_invalid")
        data = json.dumps(state, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        name = ".account-" + uuid4().hex
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, key + ".json", src_dir_fd=directory, dst_dir_fd=directory)
        os.fsync(directory)

    def inspect(self, key):
        directory = self._root()
        try:
            return self._read(directory, key)
        finally:
            os.close(directory)

    @staticmethod
    async def _lock(fd, deadline):
        while time.monotonic() < deadline:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except BlockingIOError:
                await asyncio.sleep(.01)
        # The loop may resume late even though the mutex has already been freed.
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("trial_account_wait_expired") from None

    async def _acquire(self, directory, key, owner, deadline):
        mutex = self._open(directory, key + ".lock")
        try:
            while True:
                await self._lock(mutex, deadline)
                try:
                    if time.monotonic() >= deadline:
                        raise ValueError("trial_account_wait_expired")
                    state = self._read(directory, key)
                    if state["quarantined"]:
                        raise ValueError("trial_account_quarantined")
                    for index, slot in enumerate(state["slots"]):
                        fd = self._open(directory, key + f".{index}.lock")
                        keep = False
                        try:
                            try:
                                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                            except BlockingIOError:
                                continue
                            if slot["state"] == "active":
                                state["quarantined"] = True
                                state["events"].append(dict(event="orphan", owner=slot["owner"]))
                                self._write(directory, key, state)
                                raise ValueError("trial_account_quarantined")
                            # Confirm every old lease before admitting any new work.
                            for other_index, other in enumerate(state["slots"]):
                                if other["state"] != "active":
                                    continue
                                other_fd = self._open(directory, key + f".{other_index}.lock")
                                try:
                                    try:
                                        fcntl.flock(other_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                                    except BlockingIOError:
                                        continue
                                    state["quarantined"] = True
                                    state["events"].append(dict(event="orphan", owner=other["owner"]))
                                    self._write(directory, key, state)
                                    raise ValueError("trial_account_quarantined")
                                finally:
                                    os.close(other_fd)
                            state["slots"][index] = dict(state="active", owner=owner)
                            state["events"].append(dict(event="acquired", owner=owner))
                            self._write(directory, key, state)
                            keep = True
                            return fd, index
                        finally:
                            if not keep:
                                os.close(fd)
                finally:
                    fcntl.flock(mutex, fcntl.LOCK_UN)
                await asyncio.sleep(.01)
        finally:
            os.close(mutex)

    async def _release(self, directory, key, index, owner, confirmed, *, timeout_s=120.0):
        mutex = self._open(directory, key + ".lock")
        try:
            await self._lock(mutex, time.monotonic() + timeout_s)
            state = self._read(directory, key)
            if state["slots"][index] != dict(state="active", owner=owner):
                raise ValueError("trial_account_state_invalid")
            state["quarantined"] |= not confirmed
            state["slots"][index] = dict(state="idle", owner=None)
            state["events"].append(dict(event="released" if confirmed else "uncertain", owner=owner))
            self._write(directory, key, state)
        finally:
            os.close(mutex)

    @asynccontextmanager
    async def lease(self, key, stage_owner, *, deadline):
        if key not in self.limits or type(stage_owner) is not str or not stage_owner or len(stage_owner) > 1024:
            raise ValueError("trial_account_plan_changed")
        directory, fd = self._root(), None
        owner = hashlib.sha256((stage_owner + ":" + uuid4().hex).encode()).hexdigest()
        try:
            fd, index = await self._acquire(directory, key, owner, deadline)
            lease = _Lease()
            try:
                yield lease
            except BaseException:
                lease.confirmed = False
                raise
            finally:
                # Failure here leaves the durable active marker for orphan detection.
                await self._release(directory, key, index, owner, lease.confirmed)
        finally:
            if fd is not None:
                os.close(fd)
            os.close(directory)
