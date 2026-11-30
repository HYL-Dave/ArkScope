"""Twelve real private journals, including seal/readback/cleanup, fake inference."""

import asyncio
import io
import json
import random
import time
from contextlib import contextmanager

from PIL import Image
import pytest

from src.sa import article_review_executor as owner
from src.sa.article_review_batches import load_batch_input
from src.sa.article_review_transport_archive import _CURRENT
from tests.test_sa_article_review_executor import setup, batch_case, private_config, policy
from tests.test_sa_article_review_completion_executor import one_article_scope


def test_transport_boundaries_keep_checkpoint_and_admission_io_off_loop(batch_case, monkeypatch):
    from src.sa.article_review_admission import AccountAdmission

    executor, _, bid = setup(batch_case, scope=one_article_scope(), kind="background")
    root = load_batch_input(executor.store, bid)
    route = executor.store._batch_routes[bid]
    key = "dossier:boundary-probe"
    owner._change(executor.store, bid, executor.clock(), lambda s, c: s["steps"].update({
        key: dict(state="dispatching", batch_id=bid, unit_id=key, request_sha256="d" * 64)}))
    on_loop = []

    def observe(name):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        on_loop.append(name)

    def wrap(function, name):
        def checked(*args, **kwargs):
            observe(name)
            return function(*args, **kwargs)
        return checked

    lock = AccountAdmission._locked

    @contextmanager
    def locked(self, *args, **kwargs):
        observe("account_mutex_io")
        with lock(self, *args, **kwargs) as directory:
            yield directory

    monkeypatch.setattr(AccountAdmission, "_locked", locked)
    monkeypatch.setattr(owner, "_change", wrap(owner._change, "checkpoint_io"))
    monkeypatch.setattr(owner, "execution_state", wrap(owner.execution_state, "state_read_io"))
    monkeypatch.setattr(executor, "_check", wrap(executor._check, "source_check_io"))

    async def fake(**kwargs):
        capture = _CURRENT.get()
        capture.http_available = True
        await capture.araw("http", b'{"synthetic":"complete"}')
        await capture.aend_source("http")
        return {"fixture": "complete"}

    monkeypatch.setattr(owner, "run_review_transport", fake)
    result = asyncio.run(executor._transport_attempts(bid, root, key, route,
        dict(stage="dossier", content=[dict(type="text", text="Synthetic boundary probe.")]), {}))
    assert result == {"fixture": "complete"}
    assert not on_loop, on_loop


@pytest.mark.parametrize("slow_images", [False, True], ids=["journal-only", "slow-images"])
def test_twelve_streams_include_sealing_and_verified_cleanup(batch_case, monkeypatch, tmp_path, record_property, slow_images):
    executor, _, bid = setup(batch_case, scope=one_article_scope(), kind="background",
                             selected_policy=policy(api_concurrency=12))
    root = load_batch_input(executor.store, bid)
    route = executor.store._batch_routes[bid]
    keys = ["dossier:parallel-" + str(index) for index in range(12)]
    def seed(state, conn):
        for index in range(130):
            state["steps"]["dossier:retained-" + str(index)] = dict(state="validated",
                output_sha256="a" * 64, batch_id=bid, unit_id="retained-" + str(index))
        for key in keys:
            state["steps"][key] = dict(state="dispatching", batch_id=bid, unit_id=key,
                                      request_sha256="d" * 64)
    owner._change(executor.store, bid, executor.clock(), seed)
    buffer = io.BytesIO()
    Image.frombytes("RGB", (1366, 1280), random.Random(7).randbytes(1366 * 1280 * 3)).save(
        buffer, format="PNG", compress_level=0)
    image = buffer.getvalue()
    assert 5 * 1024**2 <= len(image) < 6 * 1024**2
    request = dict(stage="dossier", completion={"round": 0}, content=[
        dict(type="text", text="Synthetic retention benchmark."),
        dict(type="image", media_type="image/png", data=image)])
    ready = asyncio.Event()
    arrivals, stalls = [], []
    async def fake(**kwargs):
        capture = _CURRENT.get()
        capture.http_available = True
        previous = time.perf_counter()
        for index in range(1000):
            fragment = ("synthetic stream fragment %04d\n" % index).encode()
            await capture.araw("http", fragment)
            current = time.perf_counter()
            stalls.append(current - previous)
            previous = current
            if index == 0:
                arrivals.append(1)
                if len(arrivals) == 12:
                    ready.set()
        await capture.aend_source("http")
        return {"fixture": "complete"}
    monkeypatch.setattr(owner, "run_review_transport", fake)
    async def exercise():
        publisher_token = owner._image_publisher.set(executor.assets.publication_owner())
        lags, done = [], asyncio.Event()
        async def acquire_slow_images():
            await ready.wait()
            from src.sa.article_review_evidence import FrozenReviewInput
            packet = FrozenReviewInput.model_validate(root["preflight"]["packet"])
            from tests.test_sa_article_review_durable_io import _fresh_image_fixture
            from tests.test_sa_article_review_images import article
            worker, _, _ = _fresh_image_fixture(monkeypatch, tmp_path)
            executor.image_preparer = worker.prepare_article_images_async
            synthetic = article().model_copy(update={"article_id": packet.articles[0].article_id})
            for _ in range(12):
                await executor._prepare_images(bid, synthetic, owner.read_batch_policy(root))
                await asyncio.sleep(.01)
        async def heartbeat():
            previous = time.perf_counter()
            while not done.is_set():
                await asyncio.sleep(.01)
                current = time.perf_counter()
                lags.append(max(0.0, current - previous - .01))
                previous = current
        heart = asyncio.create_task(heartbeat())
        began = time.perf_counter()
        try:
            works = [executor._transport_attempts(bid, root, key, route, request, {}) for key in keys]
            if slow_images:
                works.append(acquire_slow_images())
            await asyncio.wait_for(asyncio.gather(*works), 180 if slow_images else 120)
        finally:
            done.set()
            await heart
            owner._image_publisher.reset(publisher_token)
        return time.perf_counter() - began, sorted(lags)
    elapsed, lags = asyncio.run(exercise())
    state = owner.execution_state(executor.store, bid)
    with executor.store._connection() as conn:
        checkpoints = conn.execute("SELECT count(*) FROM sa_article_review_checkpoints WHERE checkpoint_id LIKE 'exec-%'").fetchone()[0]
        deltas = conn.execute("SELECT count(*) FROM sa_article_review_execution_deltas").fetchone()[0]
        queued = conn.execute("SELECT count(*) FROM sa_article_review_transport_cleanup").fetchone()[0]
    metrics = dict(concurrency=12, stages=142, image_bytes=len(image), fragments_per_attempt=1000,
        image_acquisition_included=slow_images, synthetic_fetch_seconds=2 if slow_images else 0,
        synthetic_fetches=12 if slow_images else 0, longest_stream_stall_s=max(stalls),
        elapsed_seconds=elapsed, heartbeat_max_lag_s=max(lags), heartbeat_p95_lag_s=lags[int(.95 * (len(lags) - 1))],
        checkpoints=checkpoints, audit_transitions=deltas, pending_cleanup=queued,
        returned=sum(state["steps"][key]["transport"]["answer_responses"] for key in keys))
    print("PARALLEL_JOURNALS " + json.dumps(metrics, sort_keys=True))
    record_property("parallel_journals_slow_images" if slow_images else "parallel_journals", json.dumps(metrics, sort_keys=True))
    assert metrics["returned"] == 12 and queued == 0
    assert checkpoints == 1 and deltas <= 1 + 6 * 12 + (3 * 12 if slow_images else 0)
    assert not list(executor.assets.root.glob("transport-journals/*/events.bin"))
    assert not list(executor.assets.root.glob("transport-journals/*"))
    if slow_images:
        assert metrics["heartbeat_max_lag_s"] < 1.8
        assert metrics["longest_stream_stall_s"] < 1.8
        assert elapsed < 180
    else:
        assert metrics["heartbeat_max_lag_s"] < 2.0
        assert elapsed < 120
