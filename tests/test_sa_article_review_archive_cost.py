"""Retention cost on real stores; fake inference, not a payload-admission test."""

import asyncio
import io
import json
import random
import time
import warnings

from PIL import Image

from src.sa import article_review_executor as owner
from src.sa.article_review_batches import load_batch_input
from src.sa.article_review_transport_archive import _CURRENT
from tests.test_sa_article_review_executor import setup, batch_case, private_config
from tests.test_sa_article_review_completion_executor import one_article_scope


def _exercise(case, monkeypatch, *, fragments, image_bytes=0):
    executor, _, bid = setup(case, scope=one_article_scope(), kind='background')
    root = load_batch_input(executor.store, bid)
    route = executor.store._batch_routes[bid]
    key = 'dossier:a000'

    def seed(state, conn):
        for index in range(130):
            state['steps'][f'dossier:retained-{index}'] = dict(state='failed', attempt=1,
                batch_id=f'retained-{index}', unit_id=f'retained-{index}',
                request_sha256='a' * 64, completion_rounds=[dict(round=0, batch_id=f'old-{index}',
                    output_sha256='b' * 64, feedback_sha256='c' * 64)])
        state['steps'][key] = dict(state='dispatching', batch_id=bid,
            unit_id='retention-fixture', request_sha256='d' * 64)
    owner._change(executor.store, bid, executor.clock(), seed)
    content = [dict(type='text', text='Synthetic archive performance request.')]
    image_size = 0
    if image_bytes:
        # A real, deterministic, uncompressed PNG of approximately 5 MiB.
        buffer = io.BytesIO()
        Image.frombytes('RGB', (1366, 1280), random.Random(7).randbytes(1366 * 1280 * 3)).save(
            buffer, format='PNG', compress_level=0)
        image = buffer.getvalue()
        assert 5 * 1024**2 <= len(image) < 6 * 1024**2
        content.append(dict(type='image', media_type='image/png', data=image))
        image_size = len(image)
    request = dict(stage='dossier', content=content, completion={'round': 0})
    streaming, checkpoint_during_stream = False, []
    original_change = owner._change
    def track(*args, **kwargs):
        if streaming:
            checkpoint_during_stream.append(1)
        return original_change(*args, **kwargs)
    monkeypatch.setattr(owner, '_change', track)
    async def fake(**kwargs):
        nonlocal streaming
        capture = _CURRENT.get()
        capture.http_available = True
        streaming = True
        try:
            for index in range(fragments):
                capture.raw('http', f'fragment-{index:04d}: synthetic response payload\n'.encode())
            capture.end_source('http')
        finally:
            streaming = False
        return {'fixture': 'completed'}
    monkeypatch.setattr(owner, 'run_review_transport', fake)
    def count():
        with executor.store._connection() as conn:
            return conn.execute('SELECT COUNT(*) FROM sa_article_review_checkpoints '
                'WHERE checkpoint_id LIKE ?', ('exec-' + bid + '-%',)).fetchone()[0]
    before = count()
    started = time.monotonic()
    for _ in range(2):
        asyncio.run(executor._transport_attempts(bid, root, key, route, request, {}))
    elapsed = time.monotonic() - started
    state = owner.execution_state(executor.store, bid)
    result = dict(checkpoints=count() - before, stream_checkpoints=len(checkpoint_during_stream),
        elapsed_seconds=elapsed, fragments_per_attempt=fragments, attempts=2, retained_stages=130,
        image_bytes=image_size, returned=state['steps'][key]['transport']['answer_responses'])
    print('ARCHIVE_COST ' + json.dumps(result, sort_keys=True))
    return result


def test_small_stream_has_constant_checkpoint_count(batch_case, monkeypatch):
    result = _exercise(batch_case, monkeypatch, fragments=17)
    assert result['stream_checkpoints'] == 0
    assert result['checkpoints'] <= 8
    assert result['returned'] == 2


def test_image_request_thousand_fragments_and_large_batch_are_bounded(batch_case, monkeypatch, record_property):
    result = _exercise(batch_case, monkeypatch, fragments=1000, image_bytes=5 * 1024**2)
    record_property('archive_cost', json.dumps(result, sort_keys=True))
    assert result['stream_checkpoints'] == 0
    assert result['checkpoints'] <= 8
    assert result['returned'] == 2
    if result['elapsed_seconds'] >= 15.0:
        warnings.warn(f"Archive performance observation: {result['elapsed_seconds']:.3f}s reached the 15s reference; "
                      "functional and persistence checks passed.", RuntimeWarning)
