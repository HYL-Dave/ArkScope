"""Profile-private article review bytes; no acquisition, retention or DB authority.

Resolution and construction validate without creating anything. Paths must be
absolute and profile-scoped; relative overrides are rejected, never CWD-bound.
Existing private directories/files must already be owned by this user and have
0700/0600 modes. Shared ancestors are inspected but never chmodded.

ReviewAssets holds no file descriptors between calls and needs no close(). Each
operation pins and revalidates every directory component. An instance binds to
the first observed profile directory inode; replacing that directory requires a
new instance. Instances/processes coordinate publication with directory flock.
Writes are immutable and idempotent only for identical bytes; reads verify SHA256.
Successful write retries recover publication and ancestor directory-entry fsync
barriers without replacing existing bytes or inodes.
put_blob_before adds cancellable publication, using fresh interpreters when
threads are present and the reviewed fork worker for single-threaded callers.
An uncertain isolated publication permanently invalidates that owner, including
its synchronous APIs; explicit fresh ownership is an out-of-batch decision.

ReviewAssetError (ValueError) carries a stable non-sensitive code. Missing reads
raise FileNotFoundError. No errors include private payloads, paths or Git output.
Requires Linux/POSIX no-follow opens, flock and /proc/self/fd for pinned Git
checks. It is not a defense against a malicious same-UID process that can also
rewrite code, Git metadata or the caller's trusted DB.
"""

from __future__ import annotations

from contextlib import contextmanager
import errno
import fcntl
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import threading
import time
import uuid

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator


_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", re.ASCII)
_DIGEST = re.compile(r"[0-9a-f]{64}", re.ASCII)
BATCH_JSON_NAMES = frozenset({"manifest.json", "authorization.json", "results.json"})


class ReviewAssetError(ValueError):
    """Stable review_* codes, safe to report without exception-chain details.

    Invalid arguments: id_invalid, digest_invalid, path_invalid, blob_invalid,
    batch_name_invalid, json_invalid, profile_mismatch. Integrity/privacy:
    path_unsafe, profile_replaced, immutable_conflict, integrity_failed,
    git_destination_unsafe. Infrastructure: git_validation_failed, io_failed,
    secure_io_unavailable, publication_deadline, publication_uncertain,
    publication_binding_invalid, owner_unusable. Every suffix above has the
    literal ``review_`` prefix.
    """


class _PublicationBinding(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    schema_version: int = Field(ge=1, le=1)
    root: str
    profile_id: str
    device: int = Field(ge=0)
    inode: int = Field(gt=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    proof: str = Field(pattern=r"^[0-9a-f]{64}$")


def _publication_remaining(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ReviewAssetError("review_publication_deadline")
    return remaining


def _publication_worker(operation, deadline):
    """Bound filesystem/Git work as well as flock/fsync; return small JSON only."""
    if signal.getsignal(signal.SIGCHLD) != signal.SIG_DFL:
        raise ReviewAssetError("review_secure_io_unavailable")
    _publication_remaining(deadline)
    reader, writer = os.pipe()
    pid, ownership_lost = None, False
    try:
        pid = os.fork()
        if pid == 0:
            try:
                os.close(reader)
                os.setpgid(0, 0)
                import resource
                resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
                payload = _json_bytes(operation())
                if len(payload) > 4096 or os.write(writer, payload) != len(payload):
                    os._exit(1)
                os._exit(0)
            except BaseException:
                os._exit(1)
        os.close(writer)
        writer = None
        os.set_blocking(reader, False)
        try:
            os.setpgid(pid, pid)
        except (ProcessLookupError, PermissionError):
            pass
        while True:
            try:
                status = os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            except ChildProcessError:
                ownership_lost = True
                raise ReviewAssetError("review_publication_uncertain") from None
            if status is not None:
                if status.si_code != os.CLD_EXITED or status.si_status != 0:
                    raise ReviewAssetError("review_publication_uncertain")
                break
            time.sleep(min(0.01, _publication_remaining(deadline)))
        _publication_remaining(deadline)
        return _json_read(os.read(reader, 4097))
    finally:
        if pid not in (None, 0) and not ownership_lost:
            # Retain the direct child (even a zombie) until group cleanup, so
            # its numeric PID/PGID cannot be recycled before these signals.
            try:
                os.killpg(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.waitpid(pid, 0)
        os.close(reader)
        if writer is not None:
            os.close(writer)


def _key(value: str) -> str:
    if not isinstance(value, str) or _ID.fullmatch(value) is None:
        raise ReviewAssetError("review_id_invalid")
    return value


def _digest(value: str) -> str:
    if not isinstance(value, str) or _DIGEST.fullmatch(value) is None:
        raise ReviewAssetError("review_digest_invalid")
    return value


class _BatchPointer(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    version: int = Field(ge=1, le=1)
    sha256: str

    @field_validator("sha256")
    @classmethod
    def validate_digest(cls, value: str) -> str:
        return _digest(value)


def _path(value: Path) -> Path:
    path = Path(value)
    if (not path.is_absolute() or path.anchor != "/" or ".." in path.parts
            or any("\\" in part or any(ord(c) < 32 for c in part) for part in path.parts)):
        raise ReviewAssetError("review_path_invalid")
    return path


def _private(info: os.stat_result, *, directory: bool) -> None:
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if (not kind(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != (0o700 if directory else 0o600)
            or (not directory and info.st_nlink != 1)):
        raise ReviewAssetError("review_path_unsafe")


def _identity(info: os.stat_result) -> tuple[int, int]:
    return info.st_dev, info.st_ino


def _json_bytes(value: dict) -> bytes:
    def validate(item):
        if type(item) is dict:
            for key, child in item.items():
                if type(key) is not str:
                    raise ReviewAssetError("review_json_invalid")
                validate(child)
        elif type(item) is list:
            for child in item:
                validate(child)
        elif item is not None and type(item) not in {str, int, float, bool}:
            raise ReviewAssetError("review_json_invalid")

    try:
        if type(value) is not dict:
            raise ValueError
        validate(value)
        return json.dumps(value, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (ValueError, TypeError, RecursionError, UnicodeError):
        raise ReviewAssetError("review_json_invalid") from None


def _json_read(data: bytes) -> dict:
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError
            result[key] = value
        return result

    def constant(_):
        raise ValueError

    try:
        value = json.loads(data.decode("utf-8"), object_pairs_hook=pairs, parse_constant=constant)
        _json_bytes(value)
        return value
    except (ValueError, TypeError, RecursionError, UnicodeError):
        raise ReviewAssetError("review_json_invalid") from None


def _batch_name(batch_id: str, name: str) -> tuple[str, str]:
    batch = _key(batch_id)
    if not isinstance(name, str) or name not in BATCH_JSON_NAMES:
        raise ReviewAssetError("review_batch_name_invalid")
    return batch, name


@contextmanager
def _io_errors():
    try:
        yield
    except FileNotFoundError:
        raise FileNotFoundError("review_asset_missing") from None
    except OSError as exc:
        code = "review_path_unsafe" if exc.errno in {errno.ELOOP, errno.ENOTDIR} else "review_io_failed"
        raise ReviewAssetError(code) from None


class _Directories:
    """Operation-local descriptor chain, including shared absolute ancestors."""

    def __init__(self, path: Path, private_base: Path):
        self.path = path
        self.base = private_base
        self.entries: list[tuple[Path, int]] = []

    def open(self, *, create: bool = False, missing_ok: bool = False,
             existing_through: Path | None = None):
        if os.name != "posix" or not hasattr(os, "O_NOFOLLOW"):
            raise ReviewAssetError("review_secure_io_unavailable")
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
        self.entries.append((Path("/"), os.open("/", flags)))
        for part in self.path.parts[1:]:
            parent, fd = self.entries[-1]
            path = parent / part
            if create and (existing_through is None or
                           (path != existing_through and path.is_relative_to(existing_through))):
                self.assert_current()
                try:
                    os.mkdir(part, mode=0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            try:
                child = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                if missing_ok:
                    break
                raise
            self.entries.append((path, child))
            if path.is_relative_to(self.base):
                _private(os.fstat(child), directory=True)
            if create:
                # Existing entries, even above a bound root, may be leftovers
                # from a mkdir whose parent fsync failed in a previous owner.
                self.assert_current()
                os.fsync(fd)
        self.assert_current()
        return self

    def assert_current(self):
        for (parent, parent_fd), (path, fd) in zip(self.entries, self.entries[1:]):
            current = os.stat(path.name, dir_fd=parent_fd, follow_symlinks=False)
            opened = os.fstat(fd)
            if not stat.S_ISDIR(current.st_mode) or _identity(current) != _identity(opened):
                raise ReviewAssetError("review_path_unsafe")
            if path.is_relative_to(self.base):
                _private(opened, directory=True)

    def close(self):
        for _, fd in reversed(self.entries):
            os.close(fd)
        self.entries.clear()


@contextmanager
def _directories(path: Path, base: Path, **kwargs):
    chain = _Directories(path, base)
    with _io_errors():
        try:
            yield chain.open(**kwargs)
        finally:
            chain.close()


def _git(chain: _Directories, *targets: Path) -> None:
    # No inherited repository/index/pathspec routing or user/global Git config.
    env = {"PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}
    for directory, fd in chain.entries:
        try:
            os.stat(".git", dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            continue
        if directory.is_relative_to(chain.base):
            raise ReviewAssetError("review_git_destination_unsafe")

        def run(*args):
            try:
                return subprocess.run(
                    ["git", "-C", f"/proc/self/fd/{fd}", *args],
                    env=env, pass_fds=(fd,), capture_output=True, timeout=15,
                )
            except (OSError, subprocess.TimeoutExpired):
                raise ReviewAssetError("review_git_validation_failed") from None

        relative_base = chain.base.relative_to(directory).as_posix()
        tracked = run("--literal-pathspecs", "ls-files", "--cached", "--full-name", "-z", "--", relative_base)
        if tracked.returncode != 0:
            raise ReviewAssetError("review_git_validation_failed")
        if tracked.stdout:
            raise ReviewAssetError("review_git_destination_unsafe")
        for target in (chain.base, *targets):
            relative = target.relative_to(directory).as_posix()
            if chain.path.is_relative_to(target):
                relative += "/"
            result = run("check-ignore", "--no-index", "--quiet", "--", relative)
            if result.returncode == 1:
                raise ReviewAssetError("review_git_destination_unsafe")
            if result.returncode != 0:
                raise ReviewAssetError("review_git_validation_failed")
    chain.assert_current()


def _validate_root(root: Path) -> tuple[int, int] | None:
    with _directories(root, root.parent, missing_ok=True) as chain:
        _git(chain, root)
        path, fd = chain.entries[-1]
        return _identity(os.fstat(fd)) if path == root else None


def resolve_review_root(*, profile_id: str, project_root: Path | None = None,
                        override: Path | None = None) -> Path:
    """Validate, never mkdir; explicit override > environment > installed project.

    override and ARKSCOPE_ARTICLE_REVIEW_DIR name the base BEFORE profile_id.
    project_root defaults to the installed module's project, not the process CWD.
    An explicitly empty environment override is invalid, not a default fallback.
    """
    profile = _key(profile_id)
    project = _path(project_root if project_root is not None else Path(__file__).parents[2])
    selected = override if override is not None else os.environ.get("ARKSCOPE_ARTICLE_REVIEW_DIR")
    base = _path(selected) if selected is not None else project / "data/article-review"
    root = base / profile
    _validate_root(root)
    return root


class ReviewAssets:
    """One validated profile namespace; all disk writes happen in put/write calls.

    root is the resolver's profile-appended result, not the override base. Blob
    keys are lowercase 64-character SHA256 hex. A digest is NOT authorization:
    Task 6 must check caller/profile ownership and retained references separately.
    """

    def __init__(self, root: Path, profile_id: str):
        self._root = _path(root)
        self._profile_id = _key(profile_id)
        if self._root.name != self._profile_id:
            raise ReviewAssetError("review_profile_mismatch")
        self._bound = _validate_root(self._root)
        self._mutex = threading.RLock()
        self._publication_secret = os.urandom(32)
        self._publication_invalid = False

    @property
    def root(self) -> Path:
        return self._root

    @property
    def profile_id(self) -> str:
        return self._profile_id

    def assert_usable(self) -> None:
        """Fail closed after an uncertain isolated publication, without any IO."""
        if self._publication_invalid:
            raise ReviewAssetError("review_owner_unusable")

    def invalidate_publication(self) -> None:
        """Permanently retire this owner; no retry/rebind/reset is provided."""
        self._publication_invalid = True

    def publication_owner(self) -> ReviewAssets:
        """New run-local publisher, bound to this owner's existing root identity."""
        with self._directory((), create=False):
            owner = ReviewAssets(self.root, self.profile_id)
            if owner._bound != self._bound:
                raise ReviewAssetError("review_profile_replaced")
            return owner

    def _publication_binding(self, digest):
        self.assert_usable()
        current = _validate_root(self.root)
        if current is None or current != self._bound:
            raise ReviewAssetError("review_profile_replaced")
        payload = dict(schema_version=1, root=str(self.root), profile_id=self.profile_id,
                       device=current[0], inode=current[1], sha256=_digest(digest))
        return dict(payload, proof=hmac.new(self._publication_secret, _json_bytes(payload),
                                            hashlib.sha256).hexdigest())

    def _accept_publication_binding(self, value, digest, *, deadline):
        self.assert_usable()
        try:
            receipt = _PublicationBinding.model_validate(value)
        except ValidationError:
            raise ReviewAssetError("review_publication_binding_invalid") from None
        payload = receipt.model_dump(exclude={"proof"})
        proof = hmac.new(self._publication_secret, _json_bytes(payload), hashlib.sha256).hexdigest()
        binding = (receipt.device, receipt.inode)
        if (not hmac.compare_digest(receipt.proof, proof) or receipt.root != str(self.root)
                or receipt.profile_id != self.profile_id or receipt.sha256 != digest
                or (self._bound is not None and self._bound != binding)):
            raise ReviewAssetError("review_publication_binding_invalid")
        # Validation itself can block on filesystem/Git IO, so shares the deadline.
        if threading.active_count() != 1:
            from .article_review_publication import verify_binding_before
            checked = verify_binding_before(self, binding, deadline=deadline)
        else:
            checked = _publication_worker(lambda: {"valid": _validate_root(self.root) == binding}, deadline)
        if checked != {"valid": True}:
            raise ReviewAssetError("review_profile_replaced")
        _publication_remaining(deadline)
        self._bound = binding

    def put_blob_before(self, data: bytes, *, deadline: float) -> str:
        """Publish under an absolute monotonic deadline, including binding handoff.

        Linux callers only. Single-threaded children inherit this owner's
        binding; threaded callers transfer it to a fresh interpreter by typed
        IPC. The authenticated receipt binds the same root/profile/inode.
        Any uncertain outcome permanently disables this owner, even if bytes
        became visible. Explicit fresh ownership belongs outside the batch.
        """
        self.assert_usable()
        if not isinstance(data, bytes):
            raise ReviewAssetError("review_blob_invalid")
        if (sys.platform != "linux" or type(deadline) not in (int, float)
                or not math.isfinite(deadline)):
            raise ReviewAssetError("review_secure_io_unavailable")
        try:
            digest = hashlib.sha256(data).hexdigest()
            if threading.active_count() != 1:
                from .article_review_publication import publication_receipt_before
                receipt = publication_receipt_before(self, data, deadline=deadline)
            else:
                receipt = _publication_worker(lambda: self._publication_binding(self.put_blob(data)), deadline)
            self._accept_publication_binding(receipt, digest, deadline=deadline)
            return digest
        except BaseException:
            self.invalidate_publication()
            raise

    @contextmanager
    def _directory(self, parts: tuple[str, ...], *, create: bool):
        path = self.root.joinpath(*parts)
        with self._mutex:
            self.assert_usable()
            # Check Git before creating even the first directory.
            with _directories(path, self.root.parent, missing_ok=True) as check:
                _git(check, self.root, path)
                if self._bound is not None:
                    current = next((os.fstat(fd) for name, fd in check.entries if name == self.root), None)
                    if current is None or _identity(current) != self._bound:
                        raise ReviewAssetError("review_profile_replaced")
            with _directories(path, self.root.parent, create=create,
                              existing_through=self.root if self._bound is not None else None) as chain:
                root_fd = next(fd for name, fd in chain.entries if name == self.root)
                binding = _identity(os.fstat(root_fd))
                if self._bound is not None and binding != self._bound:
                    raise ReviewAssetError("review_profile_replaced")
                self._bound = binding
                directory = chain.entries[-1][1]
                fcntl.flock(directory, fcntl.LOCK_EX)
                try:
                    chain.assert_current()
                    _git(chain, self.root, path)
                    yield chain, directory
                    chain.assert_current()
                finally:
                    fcntl.flock(directory, fcntl.LOCK_UN)

    @staticmethod
    def _read(directory: int, name: str) -> bytes:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                     dir_fd=directory)
        try:
            before = os.fstat(fd)
            _private(before, directory=False)
            with os.fdopen(fd, "rb", closefd=False) as stream:
                data = stream.read()
            after = os.fstat(fd)
            current = os.stat(name, dir_fd=directory, follow_symlinks=False)
            _private(after, directory=False)
            if (_identity(current) != _identity(after) or not stat.S_ISREG(current.st_mode)
                    or before.st_mtime_ns != after.st_mtime_ns or before.st_ctime_ns != after.st_ctime_ns
                    or len(data) != after.st_size):
                raise ReviewAssetError("review_integrity_failed")
            return data
        finally:
            os.close(fd)

    def _publish(self, chain: _Directories, directory: int, name: str, data: bytes) -> None:
        destination = chain.path / name
        _git(chain, self.root, destination)
        try:
            existing = self._read(directory, name)
        except FileNotFoundError:
            pass
        else:
            if existing != data:
                raise ReviewAssetError("review_immutable_conflict")
            # Visibility does not prove the original publication fsync succeeded.
            os.fsync(directory)
            return
        temporary = ".tmp-" + uuid.uuid4().hex
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                     0o600, dir_fd=directory)
        try:
            _private(os.fstat(fd), directory=False)
            with os.fdopen(fd, "wb", closefd=False) as stream:
                stream.write(data)
                stream.flush()
                os.fsync(fd)
            chain.assert_current()
            _git(chain, self.root, destination)
            staged = os.stat(temporary, dir_fd=directory, follow_symlinks=False)
            _private(staged, directory=False)
            _private(os.fstat(fd), directory=False)
            if _identity(staged) != _identity(os.fstat(fd)):
                raise ReviewAssetError("review_path_unsafe")
            # link is atomic and never replaces. The directory lock hides the
            # transient second link from cooperating readers/writers. A crash
            # leaving two links fails closed on the next read, never self-repairs.
            try:
                os.link(temporary, name, src_dir_fd=directory, dst_dir_fd=directory,
                        follow_symlinks=False)
            except FileExistsError:
                if self._read(directory, name) != data:
                    raise ReviewAssetError("review_immutable_conflict")
        finally:
            os.close(fd)
            os.unlink(temporary, dir_fd=directory)
            os.fsync(directory)
        chain.assert_current()
        if self._read(directory, name) != data:
            raise ReviewAssetError("review_integrity_failed")

    def put_blob(self, data: bytes) -> str:
        """Publish complete bytes once, returning SHA256; identical retries reuse."""
        self.assert_usable()
        if not isinstance(data, bytes):
            raise ReviewAssetError("review_blob_invalid")
        digest = hashlib.sha256(data).hexdigest()
        with self._directory(("blobs", "sha256"), create=True) as (chain, directory):
            self._publish(chain, directory, digest, data)
        return digest

    def read_blob(self, digest: str) -> bytes:
        """Read only this profile's immutable bytes and verify the supplied digest."""
        self.assert_usable()
        name = _digest(digest)
        with self._directory(("blobs", "sha256"), create=False) as (chain, directory):
            _git(chain, self.root, chain.path / name)
            data = self._read(directory, name)
            if hashlib.sha256(data).hexdigest() != name:
                raise ReviewAssetError("review_integrity_failed")
            return data

    def unlink_blob(self, digest: str) -> bool:
        """Remove one owner-claimed blob, never a directory or unknown orphan.

        The lifecycle owner must durably tombstone the object before calling.
        This method provides filesystem safety, not reference/expiry authority.
        An absent leaf returns False only after syncing its trusted directory.
        """
        self.assert_usable()
        name = _digest(digest)
        with self._directory(("blobs", "sha256"), create=False) as (chain, directory):
            _git(chain, self.root, chain.path / name)
            try:
                before = os.stat(name, dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError:
                # Absence may follow an unlink whose directory fsync failed.
                os.fsync(directory)
                chain.assert_current()
                return False
            _private(before, directory=False)
            data = self._read(directory, name)
            if hashlib.sha256(data).hexdigest() != name:
                raise ReviewAssetError("review_integrity_failed")
            chain.assert_current()
            _git(chain, self.root, chain.path / name)
            current = os.stat(name, dir_fd=directory, follow_symlinks=False)
            _private(current, directory=False)
            if _identity(before) != _identity(current):
                raise ReviewAssetError("review_path_unsafe")
            os.unlink(name, dir_fd=directory)
            os.fsync(directory)
            return True

    def write_batch_json(self, batch_id: str, name: str, value: dict) -> str:
        """Freeze a JSON object and return its canonical UTF-8 SHA256 blob digest.

        Only manifest.json, authorization.json and results.json are accepted.
        Batch IDs use the same opaque grammar as profile IDs. Values must be
        genuine JSON objects with string keys, finite numbers, lists and scalar
        JSON values; no coercion, duplicate keys, NaN or truncation is allowed.

        The named file is a closed v1 {version, sha256} pointer to a local blob.
        Identical retries reuse it; a changed value raises immutable_conflict.
        Blob publication precedes the pointer: failure can leave an unreferenced
        blob, never a pointer to an unfinished blob. Task 6 owns references and
        Task 22 owns cleanup; this owner never deletes retained evidence.
        """
        self.assert_usable()
        batch, filename = _batch_name(batch_id, name)
        data = _json_bytes(value)
        digest = self.put_blob(data)
        pointer = _json_bytes(_BatchPointer(version=1, sha256=digest).model_dump())
        with self._directory(("batches", batch), create=True) as (chain, directory):
            self._publish(chain, directory, filename, pointer)
        return digest

    def read_batch_json(self, batch_id: str, name: str) -> dict:
        """Validate the closed pointer and hash-check its profile-local JSON blob.

        Returns a fresh dict without creating paths or extending retention.
        Callers must bind the returned digest/content to trusted journal records;
        a self-consistent replacement by the filesystem owner is not authority.
        """
        self.assert_usable()
        batch, filename = _batch_name(batch_id, name)
        with self._directory(("batches", batch), create=False) as (chain, directory):
            _git(chain, self.root, chain.path / filename)
            try:
                pointer = _BatchPointer.model_validate(_json_read(self._read(directory, filename)))
            except ValidationError:
                raise ReviewAssetError("review_json_invalid") from None
            digest = pointer.sha256
        return _json_read(self.read_blob(digest))
