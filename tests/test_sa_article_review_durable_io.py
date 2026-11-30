"""Persistence-before-parse and cancellation drain without residual workers."""

import asyncio
from contextvars import ContextVar
import threading
import os
from pathlib import Path
import time

import pytest

from src.sa.article_review_io import durable, image_section
from src.sa.article_review_transport_archive import AttemptCapture, ArchiveError
from tests.test_sa_article_review_executor import setup, batch_case, private_config
from tests.test_sa_article_review_completion_executor import one_article_scope
from tests.test_sa_article_review_images import article, authorization, NOW, assets


def _fresh_image_fixture(monkeypatch, tmp_path):
    from src.sa import article_review_image_worker as worker
    from tests.test_sa_article_review_decode import raster
    marker = tmp_path / "image-child"
    script = tmp_path / "synthetic-image-worker.py"
    script.write_text(
        "import sys, time, os\nfrom pathlib import Path\n"
        f"sys.path.insert(0, {str(Path(worker.__file__).absolute().parents[2])!r})\n"
        "from src.sa import article_review_image_worker as w\n"
        "from src.sa.article_review_images import ImageResponse\n"
        "def fetch(self, url, allowed_hosts, deadline, max_bytes):\n"
        f"    Path({str(marker)!r}).write_text(str(os.getpid()))\n"
        "    time.sleep(2)\n"
        f"    return ImageResponse(data={raster()!r}, media_type='image/png', final_url=url)\n"
        "w.PublicImageTransport._fetch = fetch\nw._worker()\n"
    )
    original = worker.subprocess.Popen
    processes = []
    def start(command, **kwargs):
        if command[2] == str(Path(worker.__file__).absolute()):
            assert kwargs["env"] == {"LANG": "C", "LC_ALL": "C"}
            assert kwargs["start_new_session"] and kwargs["close_fds"]
            command = command[:2] + [str(script)]
            process = original(command, **kwargs)
            processes.append(process)
            return process
        return original(command, **kwargs)
    monkeypatch.setattr(worker.subprocess, "Popen", start)
    return worker, marker, processes


@pytest.mark.parametrize("cancel", [False, True])
def test_fresh_image_process_leaves_streams_responsive_and_reaps_descendants(
        assets, monkeypatch, tmp_path, cancel):
    worker, marker, processes = _fresh_image_fixture(monkeypatch, tmp_path)
    assets.put_blob(b"retained")
    publisher = assets.publication_owner()
    a = article()
    async def exercise():
        task = asyncio.create_task(worker.prepare_article_images_async(
            a, authorization=authorization(a), assets=publisher, now=NOW))
        limit = time.monotonic() + 10
        while not marker.exists() and not task.done() and time.monotonic() < limit:
            await asyncio.sleep(.01)
        assert marker.exists()
        before = time.monotonic()
        assert await durable(lambda: "saved") == "saved"
        assert time.monotonic() - before < 1
        assert not task.done()
        child = int(marker.read_text())
        if cancel:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            with pytest.raises(ValueError, match="review_owner_unusable"):
                publisher.assert_usable()
        else:
            result = await task
            assert result.complete
            assert assets.read_blob(result.images[0].decoded_pixel_sha256) == bytes((19, 83, 167, 255)) * 48
        assert len(processes) == 1 and processes[0].returncode is not None
        with pytest.raises(ChildProcessError):
            os.waitpid(processes[0].pid, os.WNOHANG)
        # An orphaned zombie may await init's reap, but cannot keep running.
        state = Path(f"/proc/{child}/stat")
        assert not state.exists() or state.read_text().split(")", 1)[1].split()[0] == "Z"
        assert assets.read_blob(assets.put_blob(b"other batch")) == b"other batch"
    asyncio.run(exercise())


def test_fresh_image_publication_failure_keeps_original_reason_and_other_owner(assets, monkeypatch, tmp_path):
    worker, _, processes = _fresh_image_fixture(monkeypatch, tmp_path)
    from src.sa.article_review_assets import ReviewAssetError
    assets.put_blob(b"retained")
    publisher = assets.publication_owner()
    def fail(*args, **kwargs):
        raise ReviewAssetError("review_profile_replaced")
    monkeypatch.setattr(publisher, "put_blob_before", fail)
    async def exercise():
        a = article()
        with pytest.raises(ReviewAssetError, match="^review_profile_replaced$"):
            await worker.prepare_article_images_async(a, authorization=authorization(a), assets=publisher, now=NOW)
        with pytest.raises(ReviewAssetError, match="review_owner_unusable"):
            publisher.assert_usable()
        assets.assert_usable()
        assert processes[0].returncode is not None
    asyncio.run(exercise())


def test_async_image_acquisition_does_not_hold_the_archive_gate(batch_case):
    from src.sa import article_review_executor as owner
    from src.sa.article_review_batches import load_batch_input
    from src.sa.article_review_evidence import FrozenReviewInput

    executor, _, bid = setup(batch_case, scope=one_article_scope(), kind="background")
    root = load_batch_input(executor.store, bid)
    packet = FrozenReviewInput.model_validate(root["preflight"]["packet"])
    original = executor.image_preparer

    async def exercise():
        entered, release, saved = asyncio.Event(), asyncio.Event(), asyncio.Event()
        async def slow(*args, **kwargs):
            entered.set()
            await release.wait()
            return await original(*args, **kwargs)
        executor.image_preparer = slow
        token = owner._image_publisher.set(executor.assets.publication_owner())
        preparing = asyncio.create_task(executor._prepare_images(
            bid, packet.articles[0], owner.read_batch_policy(root)))
        write = None
        try:
            await asyncio.wait_for(entered.wait(), 5)
            async def archive():
                await durable(lambda: None)
                saved.set()
            write = asyncio.create_task(archive())
            done, _ = await asyncio.wait({write}, timeout=2)
            assert write in done and saved.is_set(), "image acquisition blocked durable stream writes"
            assert not preparing.done()
        finally:
            release.set()
            await preparing
            if write is not None:
                await write
            owner._image_publisher.reset(token)
    asyncio.run(exercise())


def test_durable_write_off_loop_keeps_context_and_precedes_parser():
    identity = ContextVar("test_journal_owner", default=None)
    saved, owner_thread = [], threading.get_ident()
    started, release = threading.Event(), threading.Event()
    def emit(event, data):
        assert threading.get_ident() != owner_thread
        assert identity.get() == "generation"
        started.set()
        assert release.wait(5)
        saved.append((event, data))
    async def exercise():
        token = identity.set("generation")
        capture = AttemptCapture(emit)
        try:
            task = asyncio.create_task(capture.araw("http", b"visible\n" * 10))
            while not started.is_set() and not task.done():
                await asyncio.sleep(.001)
            assert started.is_set()
            assert not task.done() and not saved
            release.set()
            await task
            await capture.aend_source("http")
            assert b"".join(data for _, data in saved) == b"visible\n" * 10
            async with image_section():
                assert not any(t.name == "sa-review-durable-io" for t in threading.enumerate())
        finally:
            release.set()
            identity.reset(token)
    asyncio.run(exercise())


def test_cancellation_drains_current_write_before_releasing_image_gate():
    started, finish = threading.Event(), threading.Event()
    saved = []
    def write():
        started.set()
        assert finish.wait(5)
        saved.append("durable")
    async def exercise():
        task = asyncio.create_task(durable(write))
        while not started.is_set():
            await asyncio.sleep(.001)
        task.cancel()
        await asyncio.sleep(.01)
        assert not task.done()
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        async with image_section():
            assert saved == ["durable"]
            assert not any(t.name == "sa-review-durable-io" for t in threading.enumerate())
    asyncio.run(exercise())


def test_archive_error_still_fails_closed_and_does_not_leak_worker():
    def broken(*args):
        raise OSError("synthetic private details")
    async def exercise():
        capture = AttemptCapture(broken)
        with pytest.raises(ArchiveError, match="^review_transport_archive_failed$"):
            await capture.aemit(dict(kind="attempt_start"))
        with pytest.raises(ArchiveError):
            await capture.araw("http", b"not accepted")
        async with image_section():
            assert not any(t.name == "sa-review-durable-io" for t in threading.enumerate())
    asyncio.run(exercise())


def test_worker_cancellation_is_propagated_after_join():
    def cancelled():
        raise asyncio.CancelledError()
    async def exercise():
        with pytest.raises(asyncio.CancelledError):
            await durable(cancelled)
        async with image_section():
            assert not any(t.name == "sa-review-durable-io" for t in threading.enumerate())
    asyncio.run(exercise())
