"""Private, append-only attempt evidence, independent of batch checkpoints.

Each frame is synced before parsing can continue. Only attempt boundaries pin
small descriptors in the batch; closed journals also pin immutable segments.
An open descriptor survives a crash and never proves that dispatch is retryable.
"""

import fcntl
from contextlib import ExitStack
import hashlib
import json
import os
import re
import struct
import uuid

from src.llm_payload_limits import MAX_MODEL_PAYLOAD_BYTES
from src.sa.article_review_assets import _Directories, _identity, _json_bytes, _private

_MAGIC = b"ARKSCOPE-TRANSPORT-2\n"
_HEADER = struct.Struct(">II")
_META_LIMIT = 65536
_SEGMENT_BYTES = 4 * 1024**2
# Separate framing allowance; capture's request/response limits do not change.
_JOURNAL_BYTES = 4 * MAX_MODEL_PAYLOAD_BYTES


def _parts(journal_id):
    if type(journal_id) is not str or not re.fullmatch(r"[0-9a-f]{32}", journal_id):
        raise ValueError("review_transport_journal_invalid")
    return ("transport-journals", journal_id)


def _prefix(identity, previous):
    return _MAGIC + hashlib.sha256(_json_bytes(dict(identity=identity, previous=previous))).digest()


def _write_all(fd, data):
    view = memoryview(data)
    while view:
        count = os.write(fd, view)
        if count <= 0:
            raise OSError("review_transport_journal_write_failed")
        view = view[count:]


class AttemptJournal:
    def __init__(self, assets, identity, previous):
        self.assets, self.identity, self.previous = assets, dict(identity), previous
        self.journal_id = uuid.uuid4().hex
        self.chain = None
        self.fd = None
        self.failed = False
        self.frames = 0
        initial = _prefix(self.identity, previous)
        self.size = len(initial)
        self.head = hashlib.sha256(initial).digest()
        parts = _parts(self.journal_id)
        try:
            # Validate Git/privacy once at admission, not once per stream block.
            with assets._directory(parts, create=True) as (_, directory):
                self.chain = _Directories(assets.root.joinpath(*parts), assets.root.parent)
                self.chain.open()
                self.directory = self.chain.entries[-1][1]
                if _identity(os.fstat(directory)) != _identity(os.fstat(self.directory)):
                    raise ValueError("review_transport_journal_replaced")
                self.fd = os.open("events.bin", os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_EXCL
                    | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, 0o600, dir_fd=self.directory)
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                _write_all(self.fd, initial)
                os.fsync(self.fd)
                os.fsync(self.directory)
                self._check()
        except BaseException:
            self.close()
            raise

    def _check(self):
        self.assets.assert_usable()
        if self.failed or self.fd is None:
            raise ValueError("review_transport_journal_unavailable")
        self.chain.assert_current()
        info = os.fstat(self.fd)
        _private(info, directory=False)
        linked = os.stat("events.bin", dir_fd=self.directory, follow_symlinks=False)
        if _identity(info) != _identity(linked) or info.st_size != self.size:
            raise ValueError("review_transport_journal_replaced")

    def append(self, event, data, observed_at):
        try:
            self._check()
            body = data if data is not None else b""
            meta = _json_bytes(dict(sequence=self.frames, event=event,
                observed_at=observed_at, has_body=data is not None))
            if len(meta) > _META_LIMIT or len(body) > MAX_MODEL_PAYLOAD_BYTES:
                raise ValueError("review_transport_journal_limit")
            header = _HEADER.pack(len(meta), len(body))
            digest = hashlib.sha256(self.head + header + meta + body).digest()
            frame = header + meta + body + digest
            if self.size + len(frame) > _JOURNAL_BYTES:
                raise ValueError("review_transport_journal_limit")
            _write_all(self.fd, frame)
            os.fsync(self.fd)
            self.size += len(frame)
            self._check()
            self.head = digest
            self.frames += 1
        except BaseException:
            self.failed = True
            raise

    def descriptor(self, *, segments=None):
        self._check()
        return dict(schema_version=2, kind="private_transport_journal", **self.identity,
            previous=self.previous, journal_id=self.journal_id,
            status="open" if segments is None else "sealed", bytes=self.size,
            frames=self.frames, head_sha256=self.head.hex(), segments=segments)

    def seal_segments(self):
        self._check()
        refs = []
        for offset in range(0, self.size, _SEGMENT_BYTES):
            data = os.pread(self.fd, min(_SEGMENT_BYTES, self.size - offset), offset)
            if len(data) != min(_SEGMENT_BYTES, self.size - offset):
                raise ValueError("review_transport_journal_incomplete")
            refs.append(dict(digest=self.assets.put_blob(data), kind="output"))
        self._check()
        return refs

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
        if self.chain is not None:
            self.chain.close()
            self.chain = None


def _chunks(assets, descriptor):
    if descriptor["status"] in {"sealed", "sealed_unfinished"}:
        total = 0
        for ref in descriptor["segments"]:
            if ref["kind"] != "output":
                raise ValueError("review_transport_journal_invalid")
            chunk = assets.read_blob(ref["digest"])
            total += len(chunk)
            if total > _JOURNAL_BYTES:
                raise ValueError("review_transport_journal_limit")
            yield chunk
    elif descriptor["status"] == "open":
        with assets._directory(_parts(descriptor["journal_id"]), create=False) as (_, directory):
            fd = os.open("events.bin", os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK,
                         dir_fd=directory)
            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                info = os.fstat(fd)
                _private(info, directory=False)
                if info.st_size > _JOURNAL_BYTES:
                    raise ValueError("review_transport_journal_limit")
                for offset in range(0, info.st_size, _SEGMENT_BYTES):
                    yield os.pread(fd, min(_SEGMENT_BYTES, info.st_size - offset), offset)
                after = os.fstat(fd)
                linked = os.stat("events.bin", dir_fd=directory, follow_symlinks=False)
                _private(after, directory=False)
                if (_identity(after) != _identity(linked) or info.st_size != after.st_size
                        or info.st_mtime_ns != after.st_mtime_ns or info.st_ctime_ns != after.st_ctime_ns):
                    raise ValueError("review_transport_journal_replaced")
            finally:
                os.close(fd)
    else:
        raise ValueError("review_transport_journal_invalid")


def _frames(assets, descriptor):
    identity = {key: descriptor[key] for key in ("batch_id", "unit_id", "request_sha256", "round")}
    initial = _prefix(identity, descriptor["previous"])
    head, count, size = hashlib.sha256(initial).digest(), 0, len(initial)
    buffer, prefix_seen, anchor_seen = bytearray(), False, False
    for chunk in _chunks(assets, descriptor):
        buffer.extend(chunk)
        if not prefix_seen:
            if len(buffer) < len(initial):
                continue
            if buffer[:len(initial)] != initial:
                raise ValueError("review_transport_journal_integrity")
            del buffer[:len(initial)]
            prefix_seen = True
        while len(buffer) >= _HEADER.size:
            meta_size, body_size = _HEADER.unpack(buffer[:_HEADER.size])
            if meta_size > _META_LIMIT or body_size > MAX_MODEL_PAYLOAD_BYTES:
                raise ValueError("review_transport_journal_limit")
            total = _HEADER.size + meta_size + body_size + 32
            if len(buffer) < total:
                break
            content = bytes(buffer[:total - 32])
            digest = bytes(buffer[total - 32:total])
            if hashlib.sha256(head + content).digest() != digest:
                raise ValueError("review_transport_journal_integrity")
            meta = json.loads(content[_HEADER.size:_HEADER.size + meta_size])
            if meta["sequence"] != count or type(meta["has_body"]) is not bool:
                raise ValueError("review_transport_journal_integrity")
            head, count, size = digest, count + 1, size + total
            if count == descriptor["frames"]:
                if size != descriptor["bytes"] or head.hex() != descriptor["head_sha256"]:
                    raise ValueError("review_transport_journal_integrity")
                anchor_seen = True
            record = dict(identity, event=meta["event"], observed_at=meta["observed_at"])
            if meta["has_body"]:
                record["data"] = content[_HEADER.size + meta_size:]
            del buffer[:total]
            yield record
    if not prefix_seen or not anchor_seen:
        raise ValueError("review_transport_journal_integrity")
    if descriptor["status"] == "sealed":
        if buffer or size != descriptor["bytes"] or count != descriptor["frames"]:
            raise ValueError("review_transport_journal_integrity")
    else:
        if descriptor["status"] == "sealed_unfinished" and size + len(buffer) != descriptor["retained_bytes"]:
            raise ValueError("review_transport_journal_integrity")
        yield dict(identity, event=dict(kind="archive_unfinished", partial_tail_bytes=len(buffer)))


def freeze_unfinished(assets, descriptor):
    """Caller proves the owner quiescent; do not infer a terminal provider result."""
    if descriptor['kind'] != 'private_transport_journal' or descriptor['status'] != 'open':
        raise ValueError('review_transport_journal_invalid')
    # Validate the pinned start, every complete frame, and any incomplete tail.
    for _ in _frames(assets, descriptor):
        pass
    refs, size = [], 0
    for chunk in _chunks(assets, descriptor):
        size += len(chunk)
        refs.append(dict(digest=assets.put_blob(chunk), kind='output'))
    return dict(descriptor, status='sealed_unfinished', segments=refs, retained_bytes=size)


def remove_pinned_spool(store, head):
    """Remove only a verified duplicate of an already committed batch archive."""
    from src.sa.article_review_store import ObjectRef
    descriptor = json.loads(store.assets.read_blob(head))
    if (descriptor.get('kind') != 'private_transport_journal'
            or descriptor.get('status') not in {'sealed', 'sealed_unfinished'}):
        raise ValueError('review_transport_journal_not_sealed')
    with ExitStack() as stack:
        try:
            _, directory = stack.enter_context(store.assets._directory(_parts(descriptor['journal_id']), create=False))
        except FileNotFoundError:
            return False
        try:
            fd = os.open('events.bin', os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK,
                         dir_fd=directory)
        except FileNotFoundError:
            os.fsync(directory)
            return False
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            before = os.fstat(fd)
            _private(before, directory=False)
            # Read back every immutable segment and frame, including a crash tail.
            for _ in _frames(store.assets, descriptor):
                pass
            offset = 0
            for chunk in _chunks(store.assets, descriptor):
                if os.pread(fd, len(chunk), offset) != chunk:
                    raise ValueError('review_transport_journal_replaced')
                offset += len(chunk)
            refs = (ObjectRef(digest=head, kind='output'),
                    *(ObjectRef(**ref) for ref in descriptor['segments']))
            with store._connection(write=True) as conn:
                store._require_readonly_refs(conn, 'batch', descriptor['batch_id'],
                    {ref.digest: ref for ref in refs})
                after = os.fstat(fd)
                linked = os.stat('events.bin', dir_fd=directory, follow_symlinks=False)
                _private(after, directory=False)
                if (_identity(after) != _identity(linked) or offset != after.st_size
                        or (before.st_size, before.st_mtime_ns, before.st_ctime_ns) !=
                           (after.st_size, after.st_mtime_ns, after.st_ctime_ns)):
                    raise ValueError('review_transport_journal_replaced')
                os.unlink('events.bin', dir_fd=directory)
                os.fsync(directory)
            return True
        finally:
            os.close(fd)


def remove_empty_journal_directory(store, head):
    """Retire only the private, empty UUID directory of a pinned sealed archive."""
    from src.sa.article_review_store import ObjectRef
    descriptor = json.loads(store.assets.read_blob(head))
    if (descriptor.get("kind") != "private_transport_journal"
            or descriptor.get("status") not in {"sealed", "sealed_unfinished"}):
        raise ValueError("review_transport_journal_not_sealed")
    refs = (ObjectRef(digest=head, kind="output"),
            *(ObjectRef(**ref) for ref in descriptor["segments"]))
    with store._connection() as conn:
        store._require_readonly_refs(conn, "batch", descriptor["batch_id"], {r.digest: r for r in refs})
    parts = _parts(descriptor["journal_id"])
    with store.assets._directory(parts[:-1], create=False) as (_, parent):
        try:
            with store.assets._directory(parts, create=False) as (_, directory):
                before = os.fstat(directory)
                linked = os.stat(parts[-1], dir_fd=parent, follow_symlinks=False)
                _private(before, directory=True)
                if _identity(before) != _identity(linked) or os.listdir(directory):
                    raise ValueError("review_transport_journal_replaced")
                os.rmdir(parts[-1], dir_fd=parent)
                os.fsync(parent)
        except FileNotFoundError:
            return False
    return True


def read_latest_attempt(assets, head):
    descriptor = json.loads(assets.read_blob(head))
    if descriptor.get("kind") != "private_transport_journal":
        raise ValueError("review_transport_journal_invalid")
    yield from _frames(assets, descriptor)


def read_private_attempts(assets, head):
    """Private audit reader, never used in progress or model feedback."""
    records, seen = [], set()
    while head:
        if head in seen:
            raise ValueError("review_transport_journal_cycle")
        seen.add(head)
        value = json.loads(assets.read_blob(head))
        if value.get("kind") not in {"private_transport_event", "private_transport_journal"}:
            raise ValueError("review_transport_journal_invalid")
        records.append(value)
        head = value["previous"]
    for record in reversed(records):
        if record["kind"] == "private_transport_event":
            if record["body"]:
                record["data"] = assets.read_blob(record["body"]["digest"])
            yield record
        else:
            yield from _frames(assets, record)
