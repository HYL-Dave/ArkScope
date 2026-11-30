"""Pinned real SDK serializers and fake HTTP/CLI only, with App capture active."""

import asyncio
import gzip
import json

import httpx2
import pytest
from anthropic import AsyncAnthropic
from openai import AsyncOpenAI

from src.auth_drivers.article_review_anthropic_api import AnthropicReviewTransport
from src.auth_drivers.article_review_openai_api import OpenAIReviewTransport
from src.sa.article_review_attempt_runner import run_attempts, empty_counts
from src.sa.article_review_governor import AccountGovernor
from src.sa.article_review_route import ReviewUnavailable
from src.sa.article_review_transport_archive import capture_scope, install_http_capture
from tests.test_sa_article_review_transport_archive import capture
from tests.test_sa_article_review_rate_recovery import Clock
from tests.test_sa_article_review_wire_http import (
    _route, _stage_case, _http_transport, assets, wire, private_config, delivery_result,
)


@pytest.mark.parametrize('adapter', ['openai_api', 'anthropic_api', 'chatgpt'])
@pytest.mark.parametrize('invalid', [False, True])
def test_http_body_is_retained_before_answer_validation(tmp_path, assets, wire, adapter, invalid):
    route = _route(tmp_path, adapter, wire)
    request, raw = _stage_case(route, 'dossier', assets)
    body = {'broken': 'private response body'} if invalid else delivery_result(raw, request)
    transport, state = _http_transport(adapter, body, wire)
    recorder, records = capture(secrets=('synthetic-key', 'synthetic-access', 'synthetic-refresh'))
    with capture_scope(recorder):
        if invalid:
            with pytest.raises(ReviewUnavailable):
                asyncio.run(transport.run(route=route, request=request))
        else:
            response = asyncio.run(transport.run(route=route, request=request))
            assert response.raw_value == raw
    recorder.finish('failed' if invalid else 'completed')
    assert recorder.http_available
    saved = b''.join(data or b'' for _, data in records)
    assert b'private response body' in saved if invalid else len(saved) > 100
    assert 'sdk' not in recorder.sources
    assert all(client.is_closed() for client in state.clients)


@pytest.mark.parametrize('adapter', ['openai_api', 'anthropic_api'])
@pytest.mark.parametrize('status,error_type,wait,end_status', [
    (429, 'rate_limit_error', 4, 'rate_limited'), (529, 'overloaded_error', 5, 'overloaded')])
def test_real_sdk_429_retries_after_header_and_captures_both_attempts(
        tmp_path, assets, wire, adapter, status, error_type, wait, end_status):
    from tests.test_sa_article_review_openai_api import response as openai_response
    from tests.test_sa_article_review_anthropic_api import response as anthropic_response
    route = _route(tmp_path, adapter, wire)
    request, raw = _stage_case(route, 'dossier', assets)
    reply = (openai_response if adapter == 'openai_api' else anthropic_response)(delivery_result(raw, request))
    calls, clients, events = [], [], []

    def factory(**options):
        def handle(req):
            calls.append(req.content)
            if len(calls) == 1:
                return httpx2.Response(status, headers={'retry-after': '4'}, json={'error': {
                    'type': error_type, 'message': 'synthetic-key must not be retained'}})
            return httpx2.Response(200, json=reply.model_dump(mode='json'))
        cls = AsyncOpenAI if adapter == 'openai_api' else AsyncAnthropic
        client = cls(**options, http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handle)))
        clients.append(client)
        return client

    transport = (OpenAIReviewTransport if adapter == 'openai_api' else AnthropicReviewTransport)(client=factory)
    clock, counts = Clock(), empty_counts()
    result = asyncio.run(run_attempts(retry_enabled=True, invoke=lambda: transport.run(route=route, request=request),
        request=request, secrets=('synthetic-key',), counts=counts, save_counts=lambda value: None,
        emit=lambda event, data: events.append((event, data)), check=lambda: None,
        governor=AccountGovernor(tmp_path / 'account', 4, clock=clock, sleep=clock.sleep)))
    assert result.raw_value == raw
    assert len(calls) == 2 and calls[0] == calls[1]
    assert sum(clock.waits) == wait and counts['retries'] == 1 and counts['answer_responses'] == 1
    assert [event['status'] for event, _ in events if event['kind'] == 'attempt_end'] == [end_status, 'completed']
    assert b'synthetic-key' not in b''.join(data or b'' for _, data in events)
    assert all(client.is_closed() for client in clients)


def test_http_compression_cannot_bypass_credential_redaction():
    from types import SimpleNamespace
    async def run():
        payload = b'{"answer":"retained", "private":"selected-secret"}'
        compressed = gzip.compress(payload)
        class Stream(httpx2.AsyncByteStream):
            async def __aiter__(self):
                for start in range(0, len(compressed), 7):
                    yield compressed[start:start + 7]
        recorder, records = capture(secrets=('selected-secret',))
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(lambda req:
                httpx2.Response(200, headers={'content-encoding': 'gzip'}, stream=Stream()))) as client:
            with capture_scope(recorder):
                install_http_capture(SimpleNamespace(_client=client))
                response = await client.get('https://example.invalid')
                assert response.content == payload
            recorder.finish('completed')
        saved = b''.join(data or b'' for _, data in records)
        assert b'selected-secret' not in saved
        assert json.loads(saved)['answer'] == 'retained'
    asyncio.run(run())


def test_cli_packets_captured_before_sdk_normalization():
    from src.auth_drivers.article_review_claude import _OwnedSubprocessTransport
    class CLI:
        async def read_messages(self):
            yield {'type': 'unparseable', 'answer': 'original', 'access_token': 'private'}
            raise ValueError('cli stopped')
    recorder, records = capture()
    async def run():
        with capture_scope(recorder), pytest.raises(ValueError, match='cli stopped'):
            async for _ in _OwnedSubprocessTransport(CLI()).read_messages():
                pass
        recorder.finish('failed')
    asyncio.run(run())
    saved = b''.join(data or b'' for _, data in records)
    assert json.loads(saved)['answer'] == 'original'
    assert b'private' not in saved and recorder.cli_available
    assert recorder.http_available is False


def test_subscription_rejection_is_not_an_api_transport_retry():
    from src.sa.article_review_failures import ReviewFailure
    calls, counts, events = [], empty_counts(), []
    async def refused():
        calls.append('subscription')
        raise ReviewUnavailable('review_transport_failed', failure=ReviewFailure(
            kind='provider', detail='claude_rate_limited', cleanup_confirmed=True,
            rate_limit_status='rejected', rate_limit_type='five_hour'))
    with pytest.raises(ReviewUnavailable, match='^review_transport_failed$'):
        asyncio.run(run_attempts(invoke=refused, request={}, secrets=(), counts=counts,
            emit=lambda event, data: events.append((event, data)), save_counts=lambda value: None,
            check=lambda: None))
    assert len(calls) == 1 and counts['retries'] == counts['wait_seconds'] == 0
    assert counts['answer_responses'] == 0
    assert events[-1][0]['status'] == 'failed'


@pytest.mark.parametrize('payload,exception,count', [
    (b'{"type":"notice","answer":"selected-secret"}\n', None, 1),
    (b'{not-json "selected-secret"}\n', 'CLIJSONDecodeError', None),
    (b'{"note":"selected-secret"}\xff\n', 'UnicodeDecodeError', None),
    (b'{"note":"selected-secret","incomplete":', None, 0),
])
def test_cli_original_bytes_survive_utf8_and_json_parsing(payload, exception, count):
    from types import SimpleNamespace
    import anyio
    from anyio.streams.text import TextReceiveStream
    from claude_agent_sdk import ClaudeAgentOptions
    from claude_agent_sdk._internal.transport.subprocess_cli import SubprocessCLITransport
    from src.auth_drivers.article_review_claude import _OwnedSubprocessTransport

    chunks = iter(payload[index:index + 9] for index in range(0, len(payload), 9))
    class Bytes:
        async def receive(self):
            data = next(chunks, None)
            if data is None:
                raise anyio.EndOfStream()
            return data
        async def aclose(self):
            pass
    async def exited():
        return 0
    child = SubprocessCLITransport(prompt='fixture', options=ClaudeAgentOptions(cli_path='/never/execute'))
    async def connected():
        child._process = SimpleNamespace(pid=None, wait=exited)
        child._stdout_stream = TextReceiveStream(Bytes())
    child.connect = connected
    recorder, records = capture(secrets=('selected-secret',))
    async def run():
        with capture_scope(recorder):
            owned = _OwnedSubprocessTransport(child)
            await owned.connect()
            packets, error = [], None
            try:
                async for packet in owned.read_messages():
                    packets.append(packet)
            except Exception as exc:
                error = type(exc).__name__
            assert error == exception
            if count is not None:
                assert len(packets) == count
        recorder.finish('completed' if count == 1 else 'failed')
    asyncio.run(run())
    saved = b''.join(data or b'' for _, data in records)
    assert b'selected-secret' not in saved
    assert b'[REDACTED]' in saved and saved.startswith(b'{')
    assert 'cli_stdout' in recorder.sources and 'cli' not in recorder.sources
