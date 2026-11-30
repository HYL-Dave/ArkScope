"""Attempt-local, private capture before SDK/answer validation.

The owner supplies a durable, private sink. HTTP entity/CLI stdout bytes are
retained except credential redaction; SDK fallback observations are decoded JSON.
Capture truncation never changes model acceptance. A failed audit write does.
"""

import base64
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, is_dataclass
import hashlib
import json

import anyio
from anyio.streams.text import TextReceiveStream
import httpx
import httpx2

from src.agents.shared.output_boundary import OutputGuard
from src.llm_payload_limits import MAX_MODEL_PAYLOAD_BYTES
from src.sa.article_review_io import durable

_CURRENT = ContextVar('review_transport_archive', default=None)
_CREDENTIAL_FIELDS = frozenset({'authorization', 'proxy-authorization', 'cookie', 'set-cookie',
    'access_token', 'refresh_token', 'id_token', 'api_key', 'apikey', 'client_secret', 'password'})
_HEADERS = frozenset({'content-type', 'content-length', 'retry-after', 'retry-after-ms', 'request-id', 'x-request-id'})


class ArchiveError(ValueError):
    def __init__(self):
        super().__init__('review_transport_archive_failed')


def _json_value(value):
    if hasattr(value, 'model_dump'):
        value = value.model_dump(mode='json')
    elif is_dataclass(value) and not isinstance(value, type):
        value = asdict(value)
    if type(value) is dict:
        return {key: '[redacted]' if key.lower() in _CREDENTIAL_FIELDS else _json_value(item)
                for key, item in value.items() if type(key) is str}
    if type(value) in (list, tuple):
        return [_json_value(item) for item in value]
    if type(value) is bytes:
        return {'encoding': 'base64', 'data': base64.b64encode(value).decode('ascii')}
    if value is None or type(value) in (str, bool, int, float):
        return value
    return {'unserializable': True}


class AttemptCapture:
    def __init__(self, emit, *, secrets=(), max_bytes=MAX_MODEL_PAYLOAD_BYTES):
        self.emit = emit
        self.guard = OutputGuard()
        self.max_bytes = max_bytes
        self.observed = self.saved = 0
        self.saved_request = self.saved_response = 0
        self.truncated = self.failed = self.http_available = self.cli_available = False
        self.sources = {}
        self.add_secrets(secrets)

    def add_secrets(self, secrets):
        for secret in secrets:
            if secret:
                self.guard.add_secret(secret)
                # Byte-preserving Latin-1 view also protects UTF-8 credentials.
                self.guard.add_secret(secret.encode('utf-8').decode('latin-1'))

    async def aemit(self, event, data=None):
        await durable(self._emit, event, data)

    async def araw(self, source, data):
        await durable(self.raw, source, data)

    async def aend_source(self, source):
        await durable(self.end_source, source)

    async def afinish(self, status):
        await durable(self.finish, status)

    def _emit(self, event, data=None):
        if self.failed:
            raise ArchiveError()
        try:
            self.emit(event, data)
        except Exception:
            self.failed = True
            raise ArchiveError() from None

    def _save(self, source, text):
        data = text.encode('latin-1')
        # Request and response each have their own retention allowance.
        counter = 'saved_request' if source == 'request' else 'saved_response'
        room = max(0, self.max_bytes - getattr(self, counter))
        if len(data) > room:
            self.truncated = True
        data = data[:room]
        if data:
            self._emit(dict(kind='raw_chunk', source=source, offset=self.saved), data)
            self.saved += len(data)
            setattr(self, counter, getattr(self, counter) + len(data))

    def raw(self, source, data):
        if self.failed:
            raise ArchiveError()
        if source not in {'http', 'cli_stdout', 'cli', 'sdk', 'request', 'sdk_error', 'result'} or type(data) is not bytes:
            raise ValueError('review_archive_source_invalid')
        state = self.sources.setdefault(source, dict(stream=self.guard.stream(), sha=hashlib.sha256(),
            observed=0, complete=False, closed=False))
        state['sha'].update(data)
        state['observed'] += len(data)
        self.observed += len(data)
        # Never accumulate an unbounded SDK/HTTP body in the capture itself.
        for offset in range(0, len(data), 65536):
            self._save(source, state['stream'].feed(data[offset:offset + 65536].decode('latin-1')))

    def end_source(self, source):
        state = self.sources.get(source)
        if state is not None:
            self._save(source, state['stream'].finish())
            state.update(complete=True, closed=True)

    def payload(self, source, value):
        data = json.dumps(_json_value(value), ensure_ascii=True, allow_nan=False,
                          separators=(',', ':')).encode('ascii') + b'\n'
        self.raw(source, data)
        # A decoded object has a known end; future observations use a new stream.
        state = self.sources[source]
        self._save(source, state['stream'].finish())
        state.update(stream=self.guard.stream(), complete=True)

    def finish(self, status):
        for source, state in self.sources.items():
            if not state['closed']:
                # Retain safe bytes, masking even a truncated credential prefix.
                self._save(source, state['stream'].finish(redact_incomplete_prefixes=True))
        self._emit(dict(kind='attempt_end', status=status, raw_http_available=self.http_available,
            observed_bytes=self.observed, saved_bytes=self.saved, truncated=self.truncated,
            sources={name: dict(observed_bytes=value['observed'], sha256=value['sha'].hexdigest(),
                               complete=value['complete']) for name, value in self.sources.items()}))


@contextmanager
def capture_scope(capture):
    token = _CURRENT.set(capture)
    try:
        yield capture
    finally:
        _CURRENT.reset(token)


def observe_payload(source, value):
    capture = _CURRENT.get()
    if capture is None:
        return
    if source == 'sdk' and (capture.http_available or capture.cli_available):
        return
    if source == 'result' and any(name in capture.sources for name in ('http', 'cli_stdout', 'cli', 'sdk')):
        return
    if source == 'cli':
        if 'cli_stdout' in capture.sources:
            return
        capture.cli_available = True
    capture.payload(source, value)


async def observe_payload_async(source, value):
    capture = _CURRENT.get()
    if capture is None:
        return
    if source == 'sdk' and (capture.http_available or capture.cli_available):
        return
    if source == 'result' and any(name in capture.sources for name in ('http', 'cli_stdout', 'cli', 'sdk')):
        return
    if source == 'cli' and 'cli_stdout' in capture.sources:
        return
    await durable(observe_payload, source, value)


def observe_exception(exc):
    capture = _CURRENT.get()
    if capture is None or capture.http_available or 'sdk_error' in capture.sources:
        return
    # Typed SDK bodies, never repr(exception), traceback locals or request headers.
    body = getattr(exc, 'body', None)
    if body is not None:
        capture.payload('sdk_error', body)


def add_capture_secrets(secrets):
    capture = _CURRENT.get()
    if capture is not None:
        capture.add_secrets(secrets)


def install_cli_capture(transport):
    capture = _CURRENT.get()
    stream = getattr(transport, '_stdout_stream', None)
    if capture is None or not isinstance(stream, TextReceiveStream):
        return False
    original = stream.transport_stream

    class CapturedReceive:
        def __getattr__(self, name):
            return getattr(original, name)

        async def receive(self, *args, **kwargs):
            try:
                data = await original.receive(*args, **kwargs)
            except anyio.EndOfStream:
                await capture.aend_source('cli_stdout')
                raise
            await capture.araw('cli_stdout', data)
            return data

        async def aclose(self):
            await original.aclose()

    # This is the pinned SDK's owned stream, before UTF-8 and NDJSON decoding.
    stream.transport_stream = CapturedReceive()
    capture.cli_available = True
    return True


def install_http_capture(client):
    capture = _CURRENT.get()
    http = getattr(client, '_client', None)
    if capture is None or not isinstance(http, (httpx.AsyncClient, httpx2.AsyncClient)):
        return False

    async def response_hook(response):
        capture.http_available = True
        await capture.aemit(dict(kind='http_response', http_status=response.status_code,
            body_encoding='decoded_entity_bytes',
            headers={key: capture.guard.prose(value) for key, value in response.headers.items() if key in _HEADERS}))
        if response.is_stream_consumed:
            await capture.araw('http', response.content)
            await capture.aend_source('http')
        else:
            # Capture after HTTP decompression, before text/JSON/SSE decoding.
            # Storing compressed bytes would bypass credential redaction.
            original = response.aiter_bytes
            async def captured_bytes(chunk_size=None):
                async for data in original(chunk_size):
                    await capture.araw('http', data)
                    yield data
                await capture.aend_source('http')
            response.aiter_bytes = captured_bytes

    # The adapter owns this client. Never install global SDK hooks.
    http.event_hooks['response'].append(response_hook)
    return True
