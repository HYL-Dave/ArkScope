"""Async image acquisition in a fresh interpreter, with parent-owned publication.

The child has no asset paths or credentials. It asks the parent to publish bytes
under the existing per-image deadline. Download/decode children inherit its
process group; publication retains the separately bounded asset owner's cleanup.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
from pathlib import Path
import signal
import struct
import subprocess
import sys
import time

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).absolute().parents[2]))

from src.sa.article_review_assets import ReviewAssetError, _json_bytes, _json_read
from src.sa.article_review_decode import RasterDecoder, MAX_PIXELS
from src.sa.article_review_evidence import ArticleInput
from src.sa.article_review_images import (
    IMAGE_SECONDS, ImagePreparation, PublicImageTransport, _Authorization,
    prepare_article_images,
)
from src.sa.article_review_io import durable
from src.sa.article_review_publication import _cleanup, _observe
from src.llm_payload_limits import MAX_MODEL_PAYLOAD_BYTES


class _Command(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    article: ArticleInput
    authorization: _Authorization
    now: AwareDatetime


class _Publish(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)
    size: int = Field(ge=0, le=MAX_PIXELS * 4)
    deadline: float = Field(gt=0)


def _remaining(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ReviewAssetError("review_publication_deadline")
    return remaining


def _frame(value):
    data = _json_bytes(value)
    if len(data) > MAX_MODEL_PAYLOAD_BYTES:
        raise ReviewAssetError("review_publication_uncertain")
    return struct.pack("!I", len(data)) + data


async def _write(stream, data, deadline):
    view = memoryview(data)
    while view:
        _remaining(deadline)
        try:
            count = os.write(stream.fileno(), view[:65536])
            view = view[count:]
        except BlockingIOError:
            await asyncio.sleep(.01)


async def _read(stream, size, deadline):
    chunks, remaining = [], size
    while remaining:
        _remaining(deadline)
        try:
            chunk = os.read(stream.fileno(), min(65536, remaining))
        except BlockingIOError:
            await asyncio.sleep(.01)
            continue
        if not chunk:
            raise ReviewAssetError("review_publication_uncertain")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


async def _read_frame(stream, deadline):
    size, = struct.unpack("!I", await _read(stream, 4, deadline))
    if not 0 < size <= MAX_MODEL_PAYLOAD_BYTES:
        raise ReviewAssetError("review_publication_uncertain")
    return _json_read(await _read(stream, size, deadline))


async def _finish(process, lost):
    if not lost:
        try:
            if _observe(process.pid) is None:
                # Let the worker's finally blocks reap download/decode children.
                os.kill(process.pid, signal.SIGTERM)
                limit = time.monotonic() + 5
                while _observe(process.pid) is None and time.monotonic() < limit:
                    await asyncio.sleep(.01)
        except ChildProcessError:
            lost = True
    _cleanup(process, lost)
    if lost:
        raise ReviewAssetError("review_publication_uncertain")


def image_job_seconds(image_count):
    return 5 + max(1, min(20, image_count)) * IMAGE_SECONDS


async def prepare_article_images_async(article, *, authorization, assets, now):
    """No network or fork in the API process; cancellation drains publication."""
    assets.assert_usable()
    command = _Command(article=article, authorization=authorization, now=now)
    auth = command.authorization
    digest = hashlib.sha256(article.model_dump_json().encode()).hexdigest()
    if (auth.profile_id != assets.profile_id or auth.article_id != article.article_id
            or auth.input_sha256 != digest or now >= auth.expires_at):
        raise ValueError("image_authorization_unavailable")
    if sys.platform != "linux" or signal.getsignal(signal.SIGCHLD) != signal.SIG_DFL:
        raise ReviewAssetError("review_secure_io_unavailable")
    deadline = time.monotonic() + min(
        (auth.expires_at - now).total_seconds(), image_job_seconds(len(article.images)))
    request = _frame(command.model_dump(mode="json"))
    process = None
    lost = False
    try:
        process = subprocess.Popen(
            [sys.executable, "-I", str(Path(__file__).absolute()), "--worker"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            bufsize=0, env={"LANG": "C", "LC_ALL": "C"}, close_fds=True,
            start_new_session=True, cwd="/",
        )
        os.set_blocking(process.stdin.fileno(), False)
        os.set_blocking(process.stdout.fileno(), False)
        await _write(process.stdin, request, deadline)
        publications = 0
        while True:
            reply = await _read_frame(process.stdout, deadline)
            if set(reply) == {"publish"}:
                publication = _Publish.model_validate(reply["publish"])
                publications += 1
                if publications > 40 or publication.deadline > time.monotonic() + IMAGE_SECONDS:
                    raise ReviewAssetError("review_publication_uncertain")
                limit = min(deadline, publication.deadline)
                data = await _read(process.stdout, publication.size, limit)
                saved = await durable(assets.put_blob_before, data, deadline=limit)
                await _write(process.stdin, _frame({"sha256": saved}), limit)
            elif set(reply) == {"result"}:
                result = ImagePreparation.model_validate_json(_json_bytes(reply["result"]))
                if (result.article_id != article.article_id or result.batch_id != auth.batch_id
                        or result.input_sha256 != digest
                        or [r.ref_id for r in result.images] != [r.id for r in article.images]
                        or result.body_coverage != article.body_coverage
                        or result.reference_coverage != article.reference_coverage):
                    raise ReviewAssetError("review_publication_binding_invalid")
                process.stdin.close()
                while True:
                    _remaining(deadline)
                    try:
                        status = _observe(process.pid)
                    except ChildProcessError:
                        lost = True
                        raise ReviewAssetError("review_publication_uncertain") from None
                    if status is not None:
                        if status.si_code != os.CLD_EXITED or status.si_status != 0:
                            raise ReviewAssetError("review_publication_uncertain")
                        break
                    await asyncio.sleep(.01)
                assets.assert_usable()
                return result
            else:
                raise ReviewAssetError("review_publication_uncertain")
    except BaseException as exc:
        assets.invalidate_publication()
        if isinstance(exc, (ReviewAssetError, asyncio.CancelledError)):
            raise
        if isinstance(exc, Exception):
            raise ReviewAssetError("review_publication_uncertain") from None
        raise
    finally:
        if process is not None:
            try:
                finishing = asyncio.create_task(_finish(process, lost))
                cancelled = False
                while True:
                    try:
                        await asyncio.shield(finishing)
                        break
                    except asyncio.CancelledError:
                        cancelled = True
                if cancelled:
                    raise asyncio.CancelledError()
            except BaseException:
                assets.invalidate_publication()
                raise
            finally:
                process.stdin.close()
                process.stdout.close()


def _sync_read(size):
    data = sys.stdin.buffer.read(size)
    if len(data) != size:
        raise ValueError("incomplete image command")
    return data


def _sync_frame():
    size, = struct.unpack("!I", _sync_read(4))
    if not 0 < size <= MAX_MODEL_PAYLOAD_BYTES:
        raise ValueError("invalid image command")
    return _sync_read(size)


class _Publisher:
    def __init__(self, profile_id):
        self.profile_id = profile_id

    def assert_usable(self):
        pass

    def put_blob_before(self, data, *, deadline):
        _remaining(deadline)
        command = _Publish(size=len(data), deadline=deadline)
        sys.stdout.buffer.write(_frame({"publish": command.model_dump()}))
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
        reply = _json_read(_sync_frame())
        digest = hashlib.sha256(data).hexdigest()
        if reply != {"sha256": digest}:
            raise ReviewAssetError("review_publication_binding_invalid")
        _remaining(deadline)
        return digest


def _worker():
    import resource
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    def stop(signum, frame):
        raise KeyboardInterrupt()
    signal.signal(signal.SIGTERM, stop)
    command = _Command.model_validate_json(_sync_frame())
    result = prepare_article_images(
        command.article, authorization=command.authorization.model_dump(),
        assets=_Publisher(command.authorization.profile_id), transport=PublicImageTransport(),
        decoder=RasterDecoder(), now=command.now,
    )
    sys.stdout.buffer.write(_frame({"result": result.model_dump(mode="json")}))
    sys.stdout.buffer.flush()


if __name__ == "__main__":
    if sys.argv[1:] != ["--worker"]:
        raise SystemExit(2)
    _worker()
