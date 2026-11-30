"""Private capture runs before decoding and must never affect repair input."""

import asyncio
import json
from types import SimpleNamespace

import httpx2
import pytest

from src.sa.article_review_transport_archive import (
    AttemptCapture, ArchiveError, capture_scope, install_http_capture, observe_payload,
)


def capture(**kwargs):
    records = []
    recorder = AttemptCapture(lambda event, data: records.append((event, data)), **kwargs)
    return recorder, records


def test_split_credentials_malformed_bytes_and_bounded_prefix():
    recorder, records = capture(secrets=('selected-secret',), max_bytes=60)
    recorder.raw('http', b'{bad "value": "selected-')
    recorder.raw('http', b'secret", "rest": ' + b'x' * 150)
    recorder.end_source('http')
    recorder.finish('failed')
    saved = b''.join(data or b'' for _, data in records)
    assert b'selected-' not in saved and b'secret' not in saved
    assert saved.startswith(b'{bad')
    assert len(saved) <= 60
    assert records[-1][0]['truncated'] is True
    assert records[-1][0]['observed_bytes'] > 60


def test_sdk_payload_redacts_credentials_and_does_not_change_value():
    value = {'access_token': 'unregistered', 'reason': 'selected-secret', 'answer': [1, 2]}
    recorder, records = capture(secrets=('selected-secret',))
    with capture_scope(recorder):
        observe_payload('sdk', value)
    recorder.finish('completed')
    body = b''.join(data or b'' for _, data in records)
    assert b'unregistered' not in body and b'selected-secret' not in body
    assert json.loads(body)['answer'] == [1, 2]
    assert value['access_token'] == 'unregistered'


@pytest.mark.parametrize('tail,expected', [(b'original short answer', b'original short answer'),
    (b'original selected-', b'original [REDACTED]')])
def test_broken_stream_keeps_safe_tail_but_not_credential_prefix(tail, expected):
    recorder, records = capture(secrets=('selected-secret',))
    recorder.raw('http', tail)
    recorder.finish('interrupted')
    assert b''.join(data or b'' for _, data in records) == expected
    assert records[-1][0]['sources']['http']['complete'] is False


def test_write_failure_is_sticky_and_never_success():
    def broken(event, data):
        raise OSError('must not escape')
    recorder = AttemptCapture(broken)
    with pytest.raises(ArchiveError, match='^review_transport_archive_failed$'):
        recorder.raw('http', b'hello')
    with pytest.raises(ArchiveError, match='^review_transport_archive_failed$'):
        recorder.finish('completed')


def test_http_stream_captures_partial_bytes_before_error():
    async def run():
        class Stream(httpx2.AsyncByteStream):
            async def __aiter__(self):
                yield b'{"delta":"selected-'
                yield b'secret"}'
                raise httpx2.ReadError('network')

        recorder, records = capture(secrets=('selected-secret',))
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(
                lambda request: httpx2.Response(200, stream=Stream()))) as client:
            with capture_scope(recorder):
                assert install_http_capture(SimpleNamespace(_client=client))
                with pytest.raises(httpx2.ReadError):
                    await client.get('https://example.invalid')
            recorder.finish('interrupted')
        assert recorder.http_available
        saved = b''.join(data or b'' for _, data in records)
        assert b'selected' not in saved and b'secret' not in saved
        assert records[-1][0]['status'] == 'interrupted'
        assert records[-1][0]['sources']['http']['complete'] is False
        assert saved.startswith(b'{')
    asyncio.run(run())


def test_http_invalid_json_retained_and_headers_allowlisted():
    async def run():
        recorder, records = capture(secrets=('selected-secret',))
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(lambda request:
                httpx2.Response(429, headers={'retry-after': '3', 'set-cookie': 'sensitive',
                    'authorization': 'Bearer selected-secret'}, content=b'{not-json'))) as client:
            with capture_scope(recorder):
                install_http_capture(SimpleNamespace(_client=client))
                response = await client.get('https://example.invalid')
                assert response.content == b'{not-json'
            recorder.finish('failed')
        assert b''.join(data or b'' for _, data in records) == b'{not-json'
        encoded = json.dumps([event for event, _ in records])
        assert 'sensitive' not in encoded and 'authorization' not in encoded
        assert 'retry-after' in encoded
    asyncio.run(run())
