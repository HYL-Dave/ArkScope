"""Profile-local, per-account adaptive dispatch admission (POSIX flock).

AccountGovernor(root, capacity, clock=time.time, sleep=asyncio.sleep) uses a
current-user-owned 0700 account directory, creating missing directories and
parents with mode 0700 without changing existing permissions. Capacity is an integer
ceiling in 1..12; all instances sharing a directory must use the same ceiling.
Reopening preserves adaptation. Only 0600 regular files are used within root.

    async with governor.lease(stop=lambda: stopped, deadline=epoch_seconds) as info:
        # info == {'effective_capacity': capacity_at_dispatch}
        ...

stop is an optional synchronous predicate. deadline is an absolute timestamp
in clock's domain. They are checked only before yielding, raising GovernorStopped
or GovernorDeadlineExceeded with fixed .code/str values. In-flight bodies are
never cancelled by this module; normal body exceptions/cancellation release the
slot. Kernel locks also release slots when their owning process exits.

lease also accepts keyword-only on_rate_wait=None and max_rate_wait_s=None.
on_rate_wait(actual_wait_s) is synchronous and receives positive increments of
observed cooldown sleep time, including partial sleeps interrupted by cancellation.
It runs without a slot or mutex held. Ordinary slot/mutex queue time, callback
time, time after the observed cooldown expires, and inference time are excluded.
max_rate_wait_s is a finite nonnegative allowance for this lease's cooldown waits;
None is unlimited. Sleeps are capped to the allowance; needing more raises
GovernorRateWaitExhausted (code 'governor_rate_wait_exhausted') before dispatch.
Using the allowance exactly is permitted if no further cooldown wait is needed.
Scheduler oversleep during cooldown is reported in full and rejects dispatch if
it exceeds the allowance. Callers accumulate callback increments across attempts
and pass the remaining question budget into each lease.

rate_limited(seconds) and succeeded() synchronously return capacity,
previous_capacity, and next_allowed_at. snapshot() returns capacity,
max_concurrency, active, next_allowed_at, and cooldown_remaining. These reports
contain no paths, account identifiers, or slot owners. Short synchronous state
operations use a mutex; the async admission queue uses nonblocking flock and
cooperative sleeps, without worker threads. Slot/mutex queues poll every 0.05s;
cooldown waits poll at most every 1s, clipped to cooldown, allowance, and deadline.
Soft stops during cooldown are checked after each sleep. Retry counts and total wait budgets
(including the caller's six retries / 900 seconds) belong to the calling layer.
"""

import asyncio
from contextlib import asynccontextmanager, contextmanager
import fcntl
import json
import math
import os
from pathlib import Path
import stat
import time


class GovernorStopped(RuntimeError):
    """The stop predicate became true before dispatch."""

    code = 'governor_stopped'

    def __init__(self):
        super().__init__(self.code)


class GovernorDeadlineExceeded(RuntimeError):
    """The dispatch deadline was reached before dispatch."""

    code = 'governor_deadline_exceeded'

    def __init__(self):
        super().__init__(self.code)


class GovernorRateWaitExhausted(RuntimeError):
    """The remaining cooldown-wait allowance cannot admit this dispatch."""

    code = 'governor_rate_wait_exhausted'

    def __init__(self):
        super().__init__(self.code)


def _finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def _mkdir_private(path):
    try:
        path.mkdir(mode=0o700)
    except FileNotFoundError:
        _mkdir_private(path.parent)
        path.mkdir(mode=0o700, exist_ok=True)
    except FileExistsError:
        pass


class AccountGovernor:
    _POLL_SECONDS = 0.05
    _COOLDOWN_POLL_SECONDS = 1.0
    _WINDOW_SECONDS = 60.0
    _STATE_FIELDS = {'version', 'max_concurrency', 'capacity', 'next_allowed_at',
                     'last_rate_limited_at', 'last_adjusted_at', 'rejections'}

    def __init__(self, root: Path, capacity: int, clock=time.time, sleep=asyncio.sleep):
        if type(capacity) is not int or not 1 <= capacity <= 12:
            raise ValueError('governor_capacity_invalid')
        self._root = Path(root)
        self._capacity = capacity
        self._clock = clock
        self._sleep = sleep
        try:
            _mkdir_private(self._root)
        except OSError:
            raise ValueError('governor_root_invalid') from None
        with self._locked(initialize=True) as directory:
            state = self._read_state(directory, missing_ok=True)
            for index in range(capacity):
                os.close(self._file(directory, f'slot-{index}.lock', create=state is None))
            if state is None:
                self._write_state(directory, dict(version=1, max_concurrency=capacity,
                    capacity=capacity, next_allowed_at=0.0, last_rate_limited_at=None,
                    last_adjusted_at=self._clock(), rejections=[]))

    @contextmanager
    def _directory(self):
        try:
            fd = os.open(self._root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError:
            raise ValueError('governor_root_invalid') from None
        try:
            metadata = os.fstat(fd)
            if metadata.st_uid != os.getuid() or stat.S_IMODE(metadata.st_mode) != 0o700:
                raise ValueError('governor_root_invalid')
            yield fd
        finally:
            os.close(fd)

    @staticmethod
    def _file(directory, name, *, create=False, missing_ok=False):
        flags = os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
        if create:
            flags |= os.O_CREAT
        try:
            fd = os.open(name, flags, 0o600, dir_fd=directory)
        except FileNotFoundError:
            if missing_ok:
                return None
            raise ValueError('governor_file_invalid') from None
        except OSError:
            raise ValueError('governor_file_invalid') from None
        try:
            metadata = os.fstat(fd)
            if (not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1
                    or metadata.st_uid != os.getuid()
                    or stat.S_IMODE(metadata.st_mode) != 0o600):
                raise ValueError('governor_file_invalid')
            return fd
        except BaseException:
            os.close(fd)
            raise

    @contextmanager
    def _locked(self, *, blocking=True, initialize=False):
        with self._directory() as directory:
            mutex = self._file(directory, 'governor.lock', create=initialize)
            try:
                try:
                    fcntl.flock(mutex, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
                except BlockingIOError:
                    yield None
                else:
                    yield directory
            finally:
                os.close(mutex)

    def _read_state(self, directory, *, missing_ok=False):
        fd = self._file(directory, 'state.json', missing_ok=missing_ok)
        if fd is None:
            return None
        try:
            with os.fdopen(fd, 'r', encoding='utf-8') as stream:
                state = json.load(stream)
        except (ValueError, UnicodeError):
            raise ValueError('governor_state_invalid') from None
        if (type(state) is not dict or set(state) != self._STATE_FIELDS
                or type(state['version']) is not int or state['version'] != 1
                or type(state['max_concurrency']) is not int
                or not 1 <= state['max_concurrency'] <= 12
                or type(state['capacity']) is not int
                or not 1 <= state['capacity'] <= state['max_concurrency']
                or not _finite(state['next_allowed_at'])
                or not _finite(state['last_adjusted_at'])
                or (state['last_rate_limited_at'] is not None
                    and not _finite(state['last_rate_limited_at']))
                or type(state['rejections']) is not list or len(state['rejections']) > 1
                or not all(_finite(at) for at in state['rejections'])):
            raise ValueError('governor_state_invalid')
        if state['max_concurrency'] != self._capacity:
            raise ValueError('governor_capacity_mismatch')
        return state

    def _write_state(self, directory, state):
        # A separate stable mutex serializes atomic replacements of the JSON file.
        fd = self._file(directory, 'state.tmp', create=True)
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            stream.truncate(0)
            json.dump(state, stream, sort_keys=True, separators=(',', ':'), allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace('state.tmp', 'state.json', src_dir_fd=directory, dst_dir_fd=directory)
        os.fsync(directory)

    def _probe_slots(self, directory):
        """Return live count and one locked free slot, under the state mutex."""
        active, candidate = 0, None
        try:
            for index in range(self._capacity):
                fd = self._file(directory, f'slot-{index}.lock')
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    if candidate is None:
                        candidate, fd = fd, None
                except BlockingIOError:
                    active += 1
                finally:
                    if fd is not None:
                        os.close(fd)
            return active, candidate
        except BaseException:
            if candidate is not None:
                os.close(candidate)
            raise

    def _check_wait(self, stop, deadline):
        if stop is not None and stop():
            raise GovernorStopped()
        now = self._clock()
        if deadline is not None and now >= deadline:
            raise GovernorDeadlineExceeded()
        return now

    @asynccontextmanager
    async def lease(self, stop=None, deadline=None, *, on_rate_wait=None, max_rate_wait_s=None):
        """Wait cooperatively, then hold a kernel slot until the body exits."""
        if deadline is not None and not _finite(deadline):
            raise ValueError('governor_deadline_invalid')
        if max_rate_wait_s is not None and (not _finite(max_rate_wait_s) or max_rate_wait_s < 0):
            raise ValueError('governor_rate_wait_invalid')
        slot = None
        rate_waited = 0.0
        try:
            while slot is None:
                self._check_wait(stop, deadline)
                delay = self._POLL_SECONDS
                rate_until = None
                with self._locked(blocking=False) as directory:
                    if directory is not None:
                        state = self._read_state(directory)
                        now = self._check_wait(stop, deadline)
                        if now >= state['next_allowed_at']:
                            active, candidate = self._probe_slots(directory)
                            try:
                                now = self._check_wait(stop, deadline)
                                # Count every slot, including those above a reduced limit.
                                if active < state['capacity'] and now >= state['next_allowed_at']:
                                    slot, candidate = candidate, None
                                    effective_capacity = state['capacity']
                            finally:
                                if candidate is not None:
                                    os.close(candidate)
                        else:
                            rate_until = state['next_allowed_at']
                if slot is None:
                    now = self._check_wait(stop, deadline)
                    budget_until = None
                    if rate_until is not None:
                        if now >= rate_until:
                            continue
                        delay = min(self._COOLDOWN_POLL_SECONDS, rate_until - now)
                        if max_rate_wait_s is not None:
                            budget_until = now + max(0.0, max_rate_wait_s - rate_waited)
                            if budget_until <= now:
                                raise GovernorRateWaitExhausted()
                            delay = min(delay, budget_until - now)
                    if deadline is not None:
                        delay = min(delay, deadline - now)
                    try:
                        await self._sleep(delay)
                    finally:
                        if rate_until is not None:
                            ended = min(self._clock(), rate_until)
                            elapsed = max(0.0, ended - now)
                            rate_waited += elapsed
                            if budget_until is not None and ended >= budget_until:
                                # Wall-clock rounding must not create another tiny sleep.
                                rate_waited = max(rate_waited, max_rate_wait_s)
                            if elapsed > 0 and on_rate_wait is not None:
                                on_rate_wait(elapsed)
                    if budget_until is not None and ended > budget_until:
                        self._check_wait(stop, deadline)
                        raise GovernorRateWaitExhausted()
            yield {'effective_capacity': effective_capacity}
        finally:
            if slot is not None:
                os.close(slot)

    @staticmethod
    def _adjustment(state, previous):
        return dict(capacity=state['capacity'], previous_capacity=previous,
                    next_allowed_at=state['next_allowed_at'])

    def rate_limited(self, retry_after_seconds: float) -> dict:
        """Extend cooldown and halve capacity on two 429s within 60 seconds."""
        if not _finite(retry_after_seconds) or retry_after_seconds < 0:
            raise ValueError('governor_retry_after_invalid')
        with self._locked() as directory:
            state = self._read_state(directory)
            now = self._clock()
            next_allowed = now + retry_after_seconds
            if not _finite(next_allowed):
                raise ValueError('governor_retry_after_invalid')
            previous = state['capacity']
            state['next_allowed_at'] = max(state['next_allowed_at'], next_allowed)
            recent = [at for at in state['rejections'] if now - self._WINDOW_SECONDS <= at <= now]
            recent.append(now)
            if len(recent) >= 2:
                state['capacity'] = max(1, previous // 2)
                state['last_adjusted_at'] = now
                recent.clear()
            state['rejections'] = recent
            state['last_rate_limited_at'] = now
            self._write_state(directory, state)
            return self._adjustment(state, previous)

    async def wait_for_retry(self, seconds, *, stop=None, deadline=None, on_wait=None):
        """An explicit overload backoff, without occupying an inference slot."""
        from src.sa.article_review_io import durable

        if not _finite(seconds) or seconds < 0:
            raise ValueError('governor_retry_after_invalid')
        started = await durable(self._check_wait, stop, deadline)
        until = started + seconds
        while (now := await durable(self._check_wait, stop, deadline)) < until:
            delay = min(self._COOLDOWN_POLL_SECONDS, until - now)
            if deadline is not None:
                delay = min(delay, deadline - now)
            try:
                await self._sleep(delay)
            finally:
                if on_wait is not None:
                    on_wait(max(0.0, self._clock() - now))
        await durable(self._check_wait, stop, deadline)

    def succeeded(self) -> dict:
        """Recover at most one slot after both 60-second quiet/adjustment windows."""
        with self._locked() as directory:
            state = self._read_state(directory)
            now = self._clock()
            previous = state['capacity']
            last_rejection = state['last_rate_limited_at']
            if (previous < self._capacity
                    and (last_rejection is None or now - last_rejection >= self._WINDOW_SECONDS)
                    and now - state['last_adjusted_at'] >= self._WINDOW_SECONDS):
                state['capacity'] += 1
                state['last_adjusted_at'] = now
                self._write_state(directory, state)
            return self._adjustment(state, previous)

    def snapshot(self) -> dict:
        """Read aggregate state; live activity is never a persisted counter."""
        with self._locked() as directory:
            state = self._read_state(directory)
            active, candidate = self._probe_slots(directory)
            if candidate is not None:
                os.close(candidate)
            return dict(capacity=state['capacity'], max_concurrency=self._capacity,
                active=active, next_allowed_at=state['next_allowed_at'],
                cooldown_remaining=max(0.0, state['next_allowed_at'] - self._clock()))

