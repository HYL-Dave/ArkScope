"""Cross-process account slots, fair batch tickets and shared overload cooldown.

The stable slot files and a locked ticket prove liveness, not timestamps. A
selected batch limit never creates a separate account pool. No credentials or
provider bodies are written to this private admission directory.
"""

import asyncio
from contextlib import asynccontextmanager
import fcntl
import json
import logging
import os
import re
import time
from uuid import uuid4

from src.sa.article_review_governor import (
    AccountGovernor, GovernorRateWaitExhausted, _finite,
)
from src.sa.article_review_io import durable


class GovernorOverloadWaitExhausted(RuntimeError):
    code = "governor_overload_wait_exhausted"

    def __init__(self):
        super().__init__(self.code)


class GovernorAdmissionBlocked(ValueError):
    pass


class AccountAdmission(AccountGovernor):
    shared_overload = True

    def __init__(self, root, capacity, *, batch_key, model, subscription=False,
                 clock=time.time, sleep=asyncio.sleep):
        if type(capacity) is not int or not 1 <= capacity <= 12:
            raise ValueError("governor_capacity_invalid")
        if not re.fullmatch(r"[0-9a-f]{64}", batch_key):
            raise ValueError("governor_batch_invalid")
        self.requested_capacity = 1 if subscription else capacity
        self.batch_key, self.model = batch_key, model
        self.supports_transport_retries = not subscription
        super().__init__(root, 1 if subscription else 12, clock, sleep)
        with self._locked() as directory:
            if self._metadata(directory, missing_ok=True) is None:
                self._write_metadata(directory, dict(version=1, ticket=0, last_batch=None,
                    overload_until=0.0, stagger_until=0.0, next_send=0.0,
                    account_blocked=False, blocked_models=[]))

    def _metadata(self, directory, *, missing_ok=False):
        fd = self._file(directory, "admission.json", missing_ok=missing_ok)
        if fd is None:
            return None
        with os.fdopen(fd, "r") as stream:
            if os.fstat(stream.fileno()).st_size > 16384:
                raise ValueError("governor_state_invalid")
            data = json.load(stream)
        if (type(data) is not dict or set(data) != {"version", "ticket", "last_batch", "overload_until",
                "stagger_until", "next_send", "account_blocked", "blocked_models"}
                or data["version"] != 1 or type(data["ticket"]) is not int or data["ticket"] < 0
                or data["last_batch"] is not None and not re.fullmatch(r"[0-9a-f]{64}", data["last_batch"])
                or any(not _finite(data[k]) for k in ("overload_until", "stagger_until", "next_send"))
                or type(data["account_blocked"]) is not bool or type(data["blocked_models"]) is not list
                or len(data["blocked_models"]) > 64 or any(type(m) is not str or len(m) > 128 for m in data["blocked_models"])):
            raise ValueError("governor_state_invalid")
        return data

    def _write_metadata(self, directory, data):
        fd = self._file(directory, "admission.tmp", create=True)
        with os.fdopen(fd, "w") as stream:
            stream.truncate(0)
            json.dump(data, stream, sort_keys=True, separators=(",", ":"), allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace("admission.tmp", "admission.json", src_dir_fd=directory, dst_dir_fd=directory)
        os.fsync(directory)

    @staticmethod
    def _ticket_write(fd, data):
        value = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
        os.ftruncate(fd, 0)
        offset = 0
        while offset < len(value):
            count = os.pwrite(fd, value[offset:], offset)
            if not count:
                raise OSError("governor_ticket_write_failed")
            offset += count
        os.fsync(fd)

    def _participants(self, directory):
        rows = []
        for name in sorted(os.listdir(directory)):
            if not re.fullmatch(r"wait-[0-9a-f]{32}\.json", name):
                continue
            fd = self._file(directory, name)
            try:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    size = os.fstat(fd).st_size
                    if not 0 < size <= 1024:
                        raise ValueError("governor_ticket_invalid")
                    row = json.loads(os.pread(fd, size, 0))
                    if (set(row) != {"ticket", "batch", "capacity", "state"}
                            or type(row["ticket"]) is not int or row["ticket"] < 1
                            or not re.fullmatch(r"[0-9a-f]{64}", row["batch"])
                            or type(row["capacity"]) is not int or not 1 <= row["capacity"] <= self._capacity
                            or row["state"] not in {"waiting", "active"}):
                        raise ValueError("governor_ticket_invalid")
                    rows.append((name, row))
                else:
                    # A kernel-unlocked, private ticket cannot own inference.
                    os.unlink(name, dir_fd=directory)
            finally:
                os.close(fd)
        return rows

    @staticmethod
    def _turn(rows, last_batch):
        waiting = sorted(((row["ticket"], name, row["batch"]) for name, row in rows if row["state"] == "waiting"))
        if not waiting:
            return None
        other = [row for row in waiting if row[2] != last_batch]
        return (other or waiting)[0][1]

    def _limit(self, state, rows):
        selected = min([self.requested_capacity, *(row["capacity"] for _, row in rows)])
        return max(1, selected * state["capacity"] // self._capacity)

    @asynccontextmanager
    async def lease(self, stop=None, deadline=None, *, on_rate_wait=None, max_rate_wait_s=None,
                    on_overload_wait=None, max_overload_wait_s=None):
        if deadline is not None and not _finite(deadline):
            raise ValueError("governor_deadline_invalid")
        limits = {"rate": max_rate_wait_s, "overload": max_overload_wait_s}
        callbacks = {"rate": on_rate_wait, "overload": on_overload_wait}
        if any(value is not None and (not _finite(value) or value < 0) for value in limits.values()):
            raise ValueError("governor_wait_invalid")
        waited, slot, ticket_fd = {"rate": 0.0, "overload": 0.0}, None, None
        name = "wait-" + uuid4().hex + ".json"
        started = await durable(self._check_wait, stop, deadline)
        row, capacity = None, None

        def enter():
            nonlocal ticket_fd, row
            with self._locked() as directory:
                meta = self._metadata(directory)
                meta["ticket"] += 1
                row = dict(ticket=meta["ticket"], batch=self.batch_key, capacity=self.requested_capacity, state="waiting")
                ticket_fd = self._file(directory, name, create=True)
                fcntl.flock(ticket_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self._ticket_write(ticket_fd, row)
                self._write_metadata(directory, meta)

        try:
            # Assign acquired fds inside the worker: cancellation must still let
            # finally release a slot acquired before the await returns.
            await durable(enter)
            while slot is None:
                now = await durable(self._check_wait, stop, deadline)
                delay, category, until, budget_until = self._POLL_SECONDS, None, None, None
                def probe():
                    nonlocal now, delay, category, until, capacity, slot
                    with self._locked(blocking=False) as directory:
                        if directory is not None:
                            state, meta = self._read_state(directory), self._metadata(directory)
                            if meta["account_blocked"]:
                                raise GovernorAdmissionBlocked("review_account_auth_rejected")
                            if self.model in meta["blocked_models"]:
                                raise GovernorAdmissionBlocked("review_model_access_rejected")
                            rows = self._participants(directory)
                            now = self._check_wait(stop, deadline)
                            cooldowns = [(state["next_allowed_at"], "rate"), (meta["overload_until"], "overload")]
                            until, category = max(cooldowns)
                            if now < until:
                                delay = min(self._COOLDOWN_POLL_SECONDS, until - now)
                            else:
                                category = None
                                capacity = self._limit(state, rows)
                                if self._turn(rows, meta["last_batch"]) == name and now >= meta["next_send"]:
                                    active, candidate = self._probe_slots(directory)
                                    try:
                                        self._check_wait(stop, deadline)
                                        if active < capacity:
                                            row["state"] = "active"
                                            self._ticket_write(ticket_fd, row)
                                            meta["last_batch"] = self.batch_key
                                            # A shared recovery gate prevents a same-second retry wave.
                                            meta["next_send"] = now + (1.0 if now < meta["stagger_until"] else 0.0)
                                            self._write_metadata(directory, meta)
                                            slot, candidate = candidate, None
                                    finally:
                                        if candidate is not None:
                                            os.close(candidate)
                await durable(probe)
                if slot is not None:
                    break
                if category is not None and limits[category] is not None:
                    budget_until = now + max(0.0, limits[category] - waited[category])
                    if budget_until <= now:
                        raise (GovernorRateWaitExhausted() if category == "rate" else GovernorOverloadWaitExhausted())
                    delay = min(delay, budget_until - now)
                if deadline is not None:
                    delay = min(delay, max(0.0, deadline - now))
                try:
                    await self._sleep(delay)
                finally:
                    if category is not None:
                        ended = min(self._clock(), until)
                        elapsed = max(0.0, ended - now)
                        waited[category] += elapsed
                        if budget_until is not None and ended >= budget_until:
                            waited[category] = max(waited[category], limits[category])
                        if elapsed and callbacks[category] is not None:
                            callbacks[category](elapsed)
                if budget_until is not None and ended > budget_until:
                    await durable(self._check_wait, stop, deadline)
                    raise (GovernorRateWaitExhausted() if category == "rate" else GovernorOverloadWaitExhausted())
            await durable(self._check_wait, stop, deadline)
            yield dict(effective_capacity=capacity,
                queue_seconds=max(0.0, self._clock() - started - sum(waited.values())))
        finally:
            if slot is not None:
                os.close(slot)
            if ticket_fd is not None:
                def remove_ticket():
                    with self._locked() as directory:
                        linked = os.stat(name, dir_fd=directory, follow_symlinks=False)
                        own = os.fstat(ticket_fd)
                        if (own.st_dev, own.st_ino) != (linked.st_dev, linked.st_ino):
                            raise ValueError("governor_ticket_replaced")
                        os.unlink(name, dir_fd=directory)
                try:
                    await durable(remove_ticket)
                except Exception:
                    logging.getLogger(__name__).warning("review_admission_ticket_cleanup_deferred")
                finally:
                    os.close(ticket_fd)

    def overloaded(self, seconds):
        if not _finite(seconds) or seconds < 0:
            raise ValueError("governor_retry_after_invalid")
        with self._locked() as directory:
            meta = self._metadata(directory)
            meta["overload_until"] = max(meta["overload_until"], self._clock() + seconds)
            meta["next_send"] = max(meta["next_send"], meta["overload_until"])
            meta["stagger_until"] = max(meta["stagger_until"], meta["overload_until"] + 60.0)
            self._write_metadata(directory, meta)

    def block_failure(self, failure):
        if failure is None or not self.supports_transport_retries:
            return
        account = failure.kind == "http" and failure.http_status == 401
        model = failure.provider_code in {"model_not_found", "model_not_available", "model_access_denied", "unsupported_model"}
        if not (account or model):
            return
        with self._locked() as directory:
            meta = self._metadata(directory)
            meta["account_blocked"] |= account
            if model and self.model not in meta["blocked_models"]:
                if len(meta["blocked_models"]) >= 64:
                    raise ValueError("governor_state_invalid")
                meta["blocked_models"].append(self.model)
            self._write_metadata(directory, meta)
        return "review_account_auth_rejected" if account else "review_model_access_rejected"

    def authorize_retry(self, record):
        """An explicit owner command, durably audited before removing a block.

        The recorder must reject a replay. A failed audit never clears a block;
        a failed metadata write needs a new explicit command, not an auto retry.
        Other models, live slots, cooldowns and retry allowances are unchanged.
        """
        if not self.supports_transport_retries:
            return
        with self._locked() as directory:
            meta = self._metadata(directory)
            reasons = []
            if meta["account_blocked"]:
                reasons.append("review_account_auth_rejected")
            if self.model in meta["blocked_models"]:
                reasons.append("review_model_access_rejected")
            if not record(tuple(reasons)):
                return
            if reasons:
                meta["account_blocked"] = False
                meta["blocked_models"] = [model for model in meta["blocked_models"] if model != self.model]
                self._write_metadata(directory, meta)

    def rate_limited(self, retry_after_seconds):
        adjustment = super().rate_limited(retry_after_seconds)
        adjustment["capacity"] = self.snapshot()["capacity"]
        adjustment["previous_capacity"] = max(1, self.requested_capacity * adjustment["previous_capacity"] // self._capacity)
        return adjustment

    def succeeded(self):
        adjustment = super().succeeded()
        adjustment["capacity"] = self.snapshot()["capacity"]
        return adjustment

    def snapshot(self):
        with self._locked() as directory:
            state, meta = self._read_state(directory), self._metadata(directory)
            rows = self._participants(directory)
            active, candidate = self._probe_slots(directory)
            if candidate is not None:
                os.close(candidate)
            return dict(capacity=self._limit(state, rows), max_concurrency=self.requested_capacity,
                active=active, next_allowed_at=max(state["next_allowed_at"], meta["overload_until"]),
                cooldown_remaining=max(0.0, state["next_allowed_at"] - self._clock()),
                overload_remaining=max(0.0, meta["overload_until"] - self._clock()))
