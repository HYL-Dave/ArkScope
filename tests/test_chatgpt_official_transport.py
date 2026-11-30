"""Public OAuth wire contract, with the real SDK and an offline HTTP transport."""

import asyncio
from dataclasses import replace
import json
from types import SimpleNamespace

import httpx
import pytest
from openai import AsyncOpenAI

from src.agents.shared.events import EventType
from src.auth_drivers import chatgpt_oauth_driver as driver_module
from src.auth_drivers import subscription_structured_output as structured
from src.auth_drivers.chatgpt_registration import PLAN_SCOPE, PROTOCOL
from src.auth_drivers.token_store import StoredTokenRecord
from tests.test_chatgpt_oauth_driver import _Registry, _req


def record(token='official-test-token', scopes=None):
    return StoredTokenRecord(access_token=token, refresh_token='test-refresh',
        metadata={'protocol': PROTOCOL, 'client_id': 'oaiapp_test', 'subject': 'test',
                  'scopes': [PLAN_SCOPE] if scopes is None else scopes})


class Store:
    def __init__(self, value):
        self.value = value

    def load(self, **kwargs):
        return self.value


def completed(output=None):
    return {'type': 'response.completed', 'response': {'output': output or [], 'status': 'completed'}}


def text_done(text='OK'):
    return completed([{'type': 'message', 'role': 'assistant',
                       'content': [{'type': 'output_text', 'text': text}]}])


def function(namespace='arkscope', name='get_price_change', arguments='{}'):
    return {'type': 'function_call', 'namespace': namespace, 'name': name,
            'call_id': 'call-1', 'id': 'fc-1', 'arguments': arguments, 'status': 'completed'}


@pytest.fixture
def wire(monkeypatch):
    from src.agents.config import AgentConfig

    monkeypatch.setattr('src.agents.config.get_agent_config', lambda: AgentConfig())
    requests, replies, clients = [], [], []
    store = Store(record())
    def handle(request):
        requests.append(request)
        assert request.url.host == 'api.openai.com'
        assert request.headers['Authorization'] == 'Bearer ' + store.value.access_token
        reply = replies.pop(0)
        if isinstance(reply, httpx.Response):
            return reply
        return httpx.Response(200, headers={'content-type': 'text/event-stream'},
            text=''.join('data: ' + json.dumps(event) + '\n\n' for event in reply) + 'data: [DONE]\n\n')

    def build(**kwargs):
        client = AsyncOpenAI(**kwargs,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)))
        clients.append(client)
        return client

    monkeypatch.setattr('openai.AsyncOpenAI', build)
    monkeypatch.setattr(driver_module, '_refresh_login', lambda **_: store.value)
    monkeypatch.setattr(structured, '_refresh_chatgpt_token', lambda **_: store.value)
    monkeypatch.setattr(driver_module, '_execution_client', lambda *_: pytest.fail('legacy client used'))
    monkeypatch.setattr(driver_module, '_subscription_catalog_adapter', lambda: pytest.fail('Codex catalog used'))
    return SimpleNamespace(requests=requests, replies=replies, clients=clients, store=store)


def driver(wire, tools=False):
    return driver_module.OpenAIChatGPTOAuthDriver(credential=SimpleNamespace(id=1),
        token_store=wire.store, registry=_Registry() if tools else None, timeout_s=5)


async def collect(drv):
    return [event async for event in drv.stream_llm(_req())]


def test_text_uses_public_stream_and_preserves_effort(wire):
    wire.replies.append([text_done()])
    response = asyncio.run(driver(wire).call_llm(_req()))
    assert response.text == 'OK'
    request = wire.requests[0]
    assert request.url.path == '/v1/responses'
    body = json.loads(request.content)
    assert body['stream'] is True and body['store'] is False
    assert body['reasoning'] == {'effort': 'low'}
    assert isinstance(body['input'], list)
    assert not {'max_output_tokens', 'temperature', 'previous_response_id', 'metadata'} & body.keys()
    assert all(client.is_closed() for client in wire.clients)


def test_namespaced_tool_turn_preserves_reasoning_and_full_history(wire):
    reasoning = {'type': 'reasoning', 'id': 'reason-1', 'summary': [], 'encrypted_content': 'opaque-test'}
    output = [reasoning, function()]
    wire.replies.extend([[completed(output)], [text_done()]])
    result = asyncio.run(driver(wire, tools=True).call_llm(_req()))
    assert result.text == 'OK'
    first, second = [json.loads(req.content) for req in wire.requests]
    assert first['tools'][0]['type'] == 'namespace'
    assert first['tools'][0]['name'] == 'arkscope'
    assert second['input'][1:3] == output
    assert second['input'][3]['type'] == 'function_call_output'
    assert second['input'][3]['call_id'] == 'call-1'
    assert 'previous_response_id' not in second


def research_stream(wire, monkeypatch, config, model='gpt-6-luna'):
    from src.api.routes import query

    monkeypatch.setattr('src.agents.config.get_agent_config', lambda: config)
    monkeypatch.setattr(query, 'current_runtime_auth', lambda _: SimpleNamespace(
        credential=lambda: SimpleNamespace(id=1), token_store=wire.store))
    monkeypatch.setattr('src.tools.registry.ToolRegistry.register_all', lambda _: None)
    monkeypatch.setattr('src.auth_drivers.factory.build_driver', lambda **_: driver(wire, tools=True))
    monkeypatch.setattr('src.agents.openai_agent.agent._build_effective_prompt', lambda *_, **__: 'Synthetic')
    return query._openai_subscription_stream(
        credential_id='local:test', question='hi', model=model, effort='low', dal=object(), history=[])


@pytest.mark.parametrize('ratio,threshold', [(0.7, 190400), (0.0001, 1000)])
def test_subscription_compaction_survives_tool_round(wire, monkeypatch, ratio, threshold):
    from src.agents.config import AgentConfig

    config = AgentConfig(context_threshold_ratio=ratio)
    compact = {'type': 'compaction', 'id': 'cmp-test', 'encrypted_content': 'opaque-compact'}
    thinking = {'type': 'reasoning', 'id': 'rs-test', 'summary': [], 'encrypted_content': 'opaque-reason'}
    output = [compact, thinking, function()]
    wire.replies.extend([[completed(output)], [text_done()]])
    async def run():
        return [event async for event in research_stream(wire, monkeypatch, config)]
    assert asyncio.run(run())[-1].data['answer'] == 'OK'
    first, second = [json.loads(req.content) for req in wire.requests]
    for body in (first, second):
        assert body['context_management'] == [{'type': 'compaction', 'compact_threshold': threshold}]
        assert body['include'] == ['reasoning.encrypted_content']
        assert body['store'] is False and body['stream'] is True
        assert 'previous_response_id' not in body
    assert second['input'][1:4] == output
    assert second['input'][4]['type'] == 'function_call_output'
    assert json.loads(second['input'][4]['output'])['ok'] is True


@pytest.mark.parametrize('model,enabled,error', [
    ('gpt-6-luna', False, False),
    ('gpt-6-astra', None, False),
    ('gpt-6-astra', True, True),
])
def test_subscription_compaction_setting_respects_channel_verification(wire, monkeypatch, model, enabled, error):
    from src.agents.config import AgentConfig
    from src.research_errors import ResearchContextError

    config = AgentConfig(**({} if enabled is None else {'server_compaction': enabled}))
    wire.replies.append([text_done()])
    async def run():
        return [event async for event in research_stream(wire, monkeypatch, config, model)]
    if error:
        with pytest.raises(ResearchContextError) as caught:
            asyncio.run(run())
        assert caught.value.code == 'research_compaction_unavailable'
        assert not wire.requests
    else:
        events = asyncio.run(run())
        assert events[-1].type == EventType.done
        assert 'context_management' not in json.loads(wire.requests[0].content)


@pytest.mark.parametrize('invalid', [False, True])
def test_non_research_requests_ignore_research_compaction_settings(wire, monkeypatch, invalid):
    from src.agents.config import AgentConfig

    monkeypatch.setattr('src.agents.config.get_agent_config', lambda: AgentConfig(
        server_compaction=True, context_configuration_error='invalid ratio' if invalid else None))
    wire.replies.append([text_done()])
    response = asyncio.run(driver(wire).call_llm(_req(model='gpt-6-astra', tools=[])))
    assert response.text == 'OK'
    assert 'context_management' not in json.loads(wire.requests[0].content)


@pytest.mark.parametrize('kind', ['web_search', 'file_search', 'code_interpreter'])
def test_official_tools_rejects_non_function_even_among_valid_functions(kind):
    from src.auth_drivers.chatgpt_official_transport import OfficialTransportError, official_tools

    tools = [{'type': 'function', 'name': 'local_reader',
              'parameters': {'type': 'object', 'properties': {}, 'additionalProperties': False}},
             {'type': kind}]
    before = json.dumps(tools, sort_keys=True)
    with pytest.raises(OfficialTransportError) as caught:
        official_tools(tools)
    assert caught.value.code == 'unsupported_tool'
    assert json.dumps(tools, sort_keys=True) == before


@pytest.mark.parametrize('namespace', [None, 'other'])
def test_wrong_tool_namespace_never_executes(wire, namespace):
    wire.replies.append([completed([function(namespace)])])
    events = asyncio.run(collect(driver(wire, tools=True)))
    assert events[-1].type == EventType.error
    assert not any(e.type in (EventType.tool_start, EventType.done) for e in events)
    assert len(wire.requests) == 1


@pytest.mark.parametrize('terminal', [None, 'response.failed', 'response.incomplete', 'error'])
def test_uncommitted_tool_or_text_never_becomes_success(wire, terminal):
    events = [{'type': 'response.output_text.delta', 'delta': 'draft'},
              {'type': 'response.output_item.done', 'item': function()}]
    if terminal:
        events.append({'type': terminal, 'response': {'error': {'code': 'test_failure'}}})
    wire.replies.append(events)
    result = asyncio.run(collect(driver(wire, tools=True)))
    assert result[-1].type == EventType.error
    assert not any(e.type in (EventType.tool_start, EventType.done) for e in result)


@pytest.mark.parametrize('when', ['before', 'during'])
@pytest.mark.parametrize('code', [
    'subscription_sharing_usage_limit_exceeded',
    'subscription_sharing_usage_unavailable',
])
def test_usage_codes_stay_distinct_without_billing_fallback(wire, when, code):
    if when == 'before':
        wire.replies.append(httpx.Response(429 if 'exceeded' in code else 503,
            json={'error': {'code': code, 'message': 'test-message'}}))
    else:
        wire.replies.append([{'type': 'response.failed', 'response': {'error': {'code': code}}}])
    result = asyncio.run(collect(driver(wire)))
    assert result[-1].data['code'] == code
    assert len(wire.requests) == 1
    assert wire.store.value.access_token == 'official-test-token'


def test_identity_only_does_not_send_inference(wire):
    wire.store.value = record(scopes=[])
    result = asyncio.run(collect(driver(wire)))
    assert result[-1].type == EventType.error
    assert result[-1].data['code'] == 'plan_permission_required'
    assert wire.requests == []


def test_models_use_account_visible_catalog_not_codex_or_seed(wire):
    wire.replies.append(httpx.Response(200, json={'models': [
        {'slug': 'gpt-6.1-sol', 'display_name': 'Sol', 'visibility': 'list'},
        {'slug': 'hidden-test', 'display_name': 'Hidden', 'visibility': 'hidden'},
        {'slug': 'gpt-6-luna', 'display_name': 'Mini', 'visibility': 'list'},
    ]}))
    result = asyncio.run(driver(wire).discover_models())
    assert result.status == 'ok'
    assert [m.id for m in result.models] == ['gpt-6.1-sol', 'gpt-6-luna']
    assert result.models[0].label == 'Sol'
    assert wire.requests[0].url.path == '/v1/models'


def test_model_error_never_becomes_bundled_entitlement(wire):
    wire.replies.append(httpx.Response(503, json={'detail': 'unavailable'}))
    result = asyncio.run(driver(wire).discover_models())
    assert result.status == 'error'
    assert result.models == []


def structured_call(wire):
    return structured.run_subscription_structured_output(provider='openai', auth_mode='chatgpt_oauth',
        credential_id='local:1', model='gpt-6-luna', system='Return a result.', user='Test.',
        output_name='emit_check', output_description='Result',
        schema={'type': 'object', 'properties': {'ok': {'type': 'boolean'}}, 'required': ['ok'],
                'additionalProperties': False}, effort='high', token_store=wire.store, timeout_s=5)


def test_structured_result_uses_namespace_and_completion(wire):
    wire.replies.append([completed([function(name='emit_check', arguments='{"ok":true}')])])
    assert structured_call(wire) == {'ok': True}
    body = json.loads(wire.requests[0].content)
    assert body['tools'][0]['name'] == 'arkscope'
    assert body['reasoning'] == {'effort': 'high'}


@pytest.mark.parametrize('terminal', [None, 'response.incomplete'])
def test_structured_result_requires_terminal_even_after_complete_arguments(wire, terminal):
    events = [{'type': 'response.output_item.done', 'item': function(name='emit_check', arguments='{"ok":true}')}]
    if terminal:
        events.append({'type': terminal})
    wire.replies.append(events)
    with pytest.raises(structured.SubscriptionStructuredOutputError):
        structured_call(wire)


def test_structured_result_is_validated_against_schema(wire):
    wire.replies.append([completed([function(name='emit_check', arguments='{"ok":"not a boolean"}')])])
    with pytest.raises(structured.SubscriptionStructuredOutputError):
        structured_call(wire)


@pytest.mark.parametrize('code,retryable', [
    ('subscription_sharing_usage_limit_exceeded', False),
    ('subscription_sharing_usage_unavailable', True),
])
def test_structured_usage_failure_survives_to_callers(wire, code, retryable):
    from src.content_translation_failures import classify_content_translation_failure
    wire.replies.append([{'type': 'response.failed', 'response': {'error': {'code': code}}}])
    with pytest.raises(structured.SubscriptionStructuredOutputError) as error:
        structured_call(wire)
    assert error.value.code == code
    failure = classify_content_translation_failure(error.value)
    assert failure.retryable == retryable
    assert (failure.code == 'translation_quota_exhausted') == (not retryable)


def test_signout_between_tool_turns_stops_new_inference(wire, monkeypatch):
    wire.replies.append([completed([function()])])
    drv = driver(wire, tools=True)
    async def signout(**kwargs):
        wire.store.value = replace(wire.store.value, access_token='')
        return True, '{}'
    monkeypatch.setattr(drv, '_invoke_tool', signout)
    events = asyncio.run(collect(drv))
    assert events[-1].type == EventType.error
    assert events[-1].data['code'] == 'credential_changed'
    assert len(wire.requests) == 1


def test_official_grant_cannot_enter_legacy_harness():
    from src.auth_drivers.lifecycle_web_models import resolve_web_credential, WebModelError
    from tests.test_lifecycle_web_models import _selection, RecordStore
    row = SimpleNamespace(id=7, provider='openai', auth_type='chatgpt_oauth', secret=None)
    with pytest.raises(WebModelError, match='web_auth_unsupported'):
        resolve_web_credential(_selection('openai', 'chatgpt_oauth'),
                               store=RecordStore(row), token_store=Store(record()))


def test_official_probe_uses_public_catalog_then_schema_tool(wire, monkeypatch):
    from src.auth_drivers import chatgpt_official_probe as probe
    monkeypatch.setattr(probe, 'refresh_if_needed', lambda **_: wire.store.value)
    wire.replies.extend([httpx.Response(200, json={'models': [
        {'slug': 'gpt-6-luna', 'display_name': 'Luna', 'visibility': 'list'}]}),
        [completed([function(name='emit_check', arguments='{"ok":true}')])]])
    result = probe.run_official_probe(credential_id='local:1', token_store=wire.store)
    assert result['passed'] is True
    assert len(wire.requests) == 2
    assert json.loads(wire.requests[1].content)['model'] == 'gpt-6-luna'
    assert 'official-test-token' not in json.dumps(result)


def test_official_probe_does_not_substitute_another_model(wire, monkeypatch):
    from src.auth_drivers import chatgpt_official_probe as probe
    monkeypatch.setattr(probe, 'refresh_if_needed', lambda **_: wire.store.value)
    wire.replies.append(httpx.Response(200, json={'models': [
        {'slug': 'unrequested', 'display_name': 'Other', 'visibility': 'list'}]}))
    result = probe.run_official_probe(credential_id='local:1', token_store=wire.store)
    assert result['passed'] is False
    assert len(wire.requests) == 1


def test_web_probe_is_explicit_and_requires_search_evidence(wire, monkeypatch):
    from src.auth_drivers import chatgpt_official_probe as probe
    monkeypatch.setattr(probe, 'refresh_if_needed', lambda **_: wire.store.value)
    wire.replies.extend([httpx.Response(200, json={'models': [
        {'slug': 'gpt-6-luna', 'display_name': 'Luna', 'visibility': 'list'}]}),
        [completed([function(name='emit_check', arguments='{"ok":true}')])],
        [completed([{'type': 'web_search_call', 'id': 'search-1', 'status': 'completed',
                     'action': {'type': 'search', 'query': 'OpenAI website'}}])]])
    result = probe.run_official_probe(credential_id='local:1', token_store=wire.store, include_web_search=True)
    assert result['passed'] is True
    assert len(result['probes']) == 2
    assert [json.loads(request.content)['model'] for request in wire.requests[1:]] == [
        'gpt-6-luna', 'gpt-6-luna',
    ]
    assert json.loads(wire.requests[-1].content)['tools'] == [{'type': 'web_search'}]


def test_discovery_refresh_failure_never_returns_seed_for_official(wire, monkeypatch):
    from src.auth_drivers.chatgpt_oauth_login import ChatGPTOAuthLoginError
    def fail(**kwargs):
        raise ChatGPTOAuthLoginError('temporary', error_code='transport_error')
    monkeypatch.setattr(driver_module, '_refresh_login', fail)
    result = asyncio.run(driver(wire).discover_models())
    assert result.models == []
    assert result.status == 'error'


def test_identity_only_structured_has_permission_reason_without_request(wire):
    wire.store.value = record(scopes=[])
    with pytest.raises(structured.SubscriptionStructuredOutputError) as error:
        structured_call(wire)
    assert error.value.code == 'plan_permission_required'
    assert wire.requests == []


def test_discovery_lost_token_after_refresh_does_not_leak_seed(wire, monkeypatch):
    monkeypatch.setattr(driver_module, '_refresh_login', lambda **_: None)
    result = asyncio.run(driver(wire).discover_models())
    assert result.models == []


def test_blocking_caller_rejects_event_stream_without_done(wire, monkeypatch):
    drv = driver(wire)
    async def empty(_):
        if False:
            yield
    monkeypatch.setattr(drv, 'stream_llm', empty)
    with pytest.raises(RuntimeError, match='completed'):
        asyncio.run(drv.call_llm(_req()))


def test_unregistered_probe_does_not_refresh_or_fetch_models(monkeypatch):
    from src.auth_drivers import chatgpt_official_probe as probe

    monkeypatch.setattr(probe, "refresh_if_needed", lambda **_: pytest.fail("unregistered model contacted account"))
    result = probe.run_official_probe(credential_id="local:1", token_store=object(), model="gpt-fixture-unlisted")
    assert result["passed"] is False
    assert result["probes"][0]["error"] == "model_not_in_registry"
