"""App-bound inline compaction through the real target SDK and fake HTTP."""

import asyncio
from dataclasses import replace
import json
from types import SimpleNamespace

import httpx
import pytest
from openai import AsyncOpenAI
from agents import Agent, ModelSettings, Runner, RunConfig, function_tool
from agents.models.openai_responses import OpenAIResponsesModel

from src.agents.config import AgentConfig
from src.agents.openai_agent import agent as app
from tests.test_task_runtime_binding import isolated, add_key, response_json


@pytest.fixture
def reviewed_compaction(monkeypatch):
    from src import model_capabilities
    original = model_capabilities.capability_for
    def lookup(model):
        cap = original(model)
        return replace(cap, supports_compaction=True) if cap and cap.provider == 'openai' else cap
    monkeypatch.setattr(model_capabilities, 'capability_for', lookup)
    monkeypatch.setattr('src.agents.config.capability_for', lookup)
    monkeypatch.setattr(app, '_capability_for', lookup)


def configure(agent, config):
    operation = getattr(app, '_configure_inline_compaction', None)
    assert callable(operation), 'App must configure native request compaction instead of a deferred session'
    return operation(agent, config)


@pytest.mark.parametrize('enabled,ratio', [(True, .6), (True, .9), (False, .6)])
def test_app_native_runner_keeps_authority_history_usage_and_config(enabled, ratio, reviewed_compaction):
    calls = []
    threshold = int(1_050_000 * ratio)

    def reply(request):
        body = json.loads(request.content)
        calls.append((request, body))
        assert request.url.path == '/v1/responses'
        if enabled:
            assert body['context_management'] == [{'type':'compaction', 'compact_threshold':threshold}]
            assert body.get('store') is not False
        else:
            assert 'context_management' not in body
        number = len(calls)
        output = ([{'type':'function_call', 'id':'fc_inline', 'call_id':'call_inline',
                    'name':'synthetic_read', 'arguments':'{}', 'status':'completed'}]
                  if number == 1 else [{'type':'message', 'id':'msg_done', 'role':'assistant',
                    'status':'completed', 'content':[{'type':'output_text','text':'Done','annotations':[]}]}])
        if number == 1 and enabled:
            output.insert(0, {'type':'compaction','id':'cmp_inline','encrypted_content':'synthetic-opaque'})
        if number == 1:
            output.insert(0, {'type':'reasoning', 'id':'rs_inline', 'summary':[]})
        return httpx.Response(200, json={'id':f'resp_{number}', 'object':'response', 'created_at':1,
            'model':'gpt-6.1-sol', 'status':'completed', 'output':output,
            'usage':{'input_tokens':100, 'output_tokens':5, 'total_tokens':105,
                     'input_tokens_details':{'cached_tokens':0}, 'output_tokens_details':{'reasoning_tokens':0}}})

    @function_tool
    def synthetic_read() -> str:
        return 'Exact tool result'

    async def run():
        async with AsyncOpenAI(api_key='selected-synthetic', max_retries=0,
                http_client=httpx.AsyncClient(transport=httpx.MockTransport(reply))) as client:
            agent = Agent(name='Synthetic', tools=[synthetic_read],
                model=OpenAIResponsesModel(model='gpt-6.1-sol', openai_client=client),
                model_settings=ModelSettings(max_tokens=42))
            assert configure(agent, AgentConfig(server_compaction=enabled,
                                                context_threshold_ratio=ratio)) is enabled
            assert agent.model._client is client and agent.model_settings.max_tokens == 42
            result = await Runner.run(agent, 'Question', auto_previous_response_id=True,
                                      run_config=RunConfig(tracing_disabled=True))
            assert result.final_output == 'Done'
            assert result.context_wrapper.usage.input_tokens == 200
            assert len(result.raw_responses) == 2
            assert any(item.type == 'compaction_item' for item in result.new_items) is enabled

    asyncio.run(run())
    assert len(calls) == 2
    for request, body in calls:
        assert request.headers.get_list('authorization') == ['Bearer selected-synthetic']
        assert body['model'] == 'gpt-6.1-sol'
        assert body.get('include', []) == []
    assert 'previous_response_id' not in calls[0][1]
    assert calls[1][1]['previous_response_id'] == 'resp_1'
    final = calls[1][1]['input']
    assert not any(item.get('type') in ('compaction', 'reasoning', 'function_call') for item in final)
    assert any(item.get('type') == 'function_call_output' and item['output'] == 'Exact tool result'
               for item in final)


def test_missing_selected_client_fails_instead_of_using_sdk_default():
    with pytest.raises(ValueError, match='research_compaction_unavailable'):
        configure(SimpleNamespace(model='gpt-6.1-sol'), AgentConfig(server_compaction=True))


def test_unknown_model_context_cannot_inherit_a_threshold():
    async def run():
        async with AsyncOpenAI(api_key='synthetic') as client:
            agent = Agent(name='Synthetic', model=OpenAIResponsesModel(model='future-unknown', openai_client=client))
            with pytest.raises(ValueError, match='research_compaction_unavailable'):
                configure(agent, AgentConfig(server_compaction=True))
    asyncio.run(run())


@pytest.mark.parametrize('entrypoint', ['query', 'stream'])
@pytest.mark.parametrize('enabled,ratio', [(True, .6), (True, .9), (False, .6)])
def test_app_entrypoints_use_bound_inline_compaction(isolated, monkeypatch, entrypoint, enabled, ratio, reviewed_compaction):
    calls, clients = [], []
    model = 'gpt-6.1-sol'
    settings = AgentConfig(server_compaction=enabled, context_threshold_ratio=ratio,
                           web_openai_search=False, web_playwright=False)
    monkeypatch.setattr(app, 'get_agent_config', lambda: settings)
    add_key(isolated.credentials, 'openai', 'selected-synthetic')

    @function_tool
    def synthetic_read() -> str:
        return 'Exact tool result'

    monkeypatch.setattr('src.agents.openai_agent.tools.create_openai_tools',
                        lambda dal: [synthetic_read])

    def reply(request):
        body = json.loads(request.content)
        calls.append((request, body))
        first = len(calls) == 1
        response = response_json(model)
        response['id'] = f'resp_entry_{len(calls)}'
        if first:
            response['output'] = [{'type':'reasoning', 'id':'rs_entry', 'summary':[]},
                                  {'type':'function_call','id':'fc_entry','call_id':'call_entry',
                                   'name':'synthetic_read','arguments':'{}','status':'completed'}]
            if enabled:
                response['output'].insert(0, {'type':'compaction','id':'cmp_entry',
                                              'encrypted_content':'synthetic-opaque'})
        return httpx.Response(200, json=response)

    def factory(**kwargs):
        client = AsyncOpenAI(**kwargs, max_retries=0,
                            http_client=httpx.AsyncClient(transport=httpx.MockTransport(reply)))
        clients.append(client)
        return client

    monkeypatch.setattr('openai.AsyncOpenAI', factory)

    async def run():
        try:
            if entrypoint == 'query':
                result = await app.run_query('Question', model=model, dal=object(), reasoning_effort='high')
            else:
                events = [event async for event in app.run_query_stream(
                    'Question', model=model, dal=object(), reasoning_effort='high')]
                assert events[-1].type.value == 'done'
                result = events[-1].data
                assert any(event.type.value == 'tool_end' for event in events)
            assert result['answer'] == 'OK'
            assert result['token_usage']['total_input_tokens'] == 4
            assert result['tools_used'] == ['synthetic_read']
        finally:
            for client in clients:
                await client.close()

    asyncio.run(run())
    assert len(clients) == 1 and len(calls) == 2
    for request, body in calls:
        assert request.headers.get_list('authorization') == ['Bearer selected-synthetic']
        assert body['model'] == model
        if enabled:
            assert body['context_management'] == [{'type':'compaction',
                'compact_threshold':int(1_050_000 * ratio)}]
            assert body.get('store') is not False
        else:
            assert 'context_management' not in body
    final = calls[1][1]['input']
    assert any(item.get('type') == 'function_call_output' and item['output'] == 'Exact tool result'
               for item in final)
    assert calls[1][1]['previous_response_id'] == 'resp_entry_1'
    assert calls[1][1].get('include', []) == []
    assert not any(item.get('type') in ('reasoning', 'compaction', 'function_call') for item in final)


@pytest.mark.parametrize('model', ['gpt-6-luna', 'future-unknown'])
@pytest.mark.parametrize('setting', [None, False, True])
def test_registry_gate_distinguishes_default_and_explicit_settings(model, setting):
    async def run():
        async with AsyncOpenAI(api_key='synthetic') as client:
            agent = Agent(name='Synthetic', model=OpenAIResponsesModel(model=model, openai_client=client))
            config = AgentConfig() if setting is None else AgentConfig(server_compaction=setting)
            if setting is True:
                with pytest.raises(ValueError, match='research_compaction_unavailable'):
                    configure(agent, config)
            else:
                assert configure(agent, config) is False
                assert agent.model_settings.context_management is None
    asyncio.run(run())


def test_inline_threshold_clamped_without_changing_store(reviewed_compaction, caplog):
    async def run():
        async with AsyncOpenAI(api_key='synthetic') as client:
            agent = Agent(name='Synthetic', model=OpenAIResponsesModel(model='gpt-6-luna', openai_client=client),
                          model_settings=ModelSettings(store=True))
            assert configure(agent, AgentConfig(context_threshold_ratio=.00001))
            assert agent.model_settings.context_management == [{'type':'compaction','compact_threshold':1000}]
            assert agent.model_settings.store is True
    asyncio.run(run())
    assert 'requested=' in caplog.text and 'effective=1000' in caplog.text
