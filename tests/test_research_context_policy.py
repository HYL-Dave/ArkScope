"""Context errors survive the actual run owner, linked stores and public events."""

import asyncio

import pytest

from src.agents.shared.events import AgentEvent, EventType
from tests.test_research_runs import stores, _seed_run, _execute_test_run


@pytest.mark.parametrize('code', ['research_history_limit_reached',
    'research_history_provenance_required', 'research_compaction_unavailable',
    'model_output_limit_reached', 'research_context_configuration_invalid'])
def test_context_error_is_durable_and_keeps_completed_results(stores, code):
    run_store, thread_store = stores
    _seed_run(run_store, thread_store, thread_id='context-thread', run_id='context-run')

    async def events(**kwargs):
        yield AgentEvent(EventType.tool_start, {'tool':'synthetic_read','input':{},'call_id':'one'})
        yield AgentEvent(EventType.tool_end, {'tool':'synthetic_read','input':{},'call_id':'one',
                                             'summary':'Completed data', 'chars':14})
        yield AgentEvent(EventType.error, {'code':code,'error':'Controlled context stop',
                                          'token_usage':{'input_tokens':13,'output_tokens':5,'total_tokens':18}})

    asyncio.run(_execute_test_run(run_id='context-run', run_store=run_store,
        thread_store=thread_store, dal=object(), history=[], stream_factory=events))
    run = run_store.get_run('context-run')
    assert run.status == 'failed' and run.error_code == code
    messages = thread_store.list_messages('context-thread')
    assert messages[-1].error_code == code
    assert messages[-1].tool_calls[0]['name'] == 'synthetic_read'
    assert messages[-1].token_usage['total_tokens'] == 18


@pytest.mark.parametrize('code', ['research_history_provenance_required', 'research_compaction_unavailable'])
def test_only_owned_typed_errors_are_classified_from_exceptions(code):
    from src.research_errors import ResearchContextError, classify_research_failure
    assert classify_research_failure(ResearchContextError(code, 'Controlled detail')).code == code
    assert classify_research_failure(RuntimeError(code + ': provider prose')).code == 'provider_call_failed'


@pytest.mark.parametrize('code', ['model_output_limit_reached', 'provider_call_failed'])
def test_output_limit_partial_is_durable_but_generic_error_detail_is_not(stores, code):
    run_store, thread_store = stores
    _seed_run(run_store, thread_store, thread_id='partial-thread', run_id='partial-run')
    prefix = 'Admitted partial text. ' * 120

    async def events(**kwargs):
        yield AgentEvent(EventType.error, {'code':code, 'error':'Controlled output stop',
            'detail':prefix + 'test-executor-key',
            'token_usage':{'total_input_tokens':10, 'total_output_tokens':5, 'total_tokens':15}})

    asyncio.run(_execute_test_run(run_id='partial-run', run_store=run_store,
        thread_store=thread_store, dal=object(), history=[], stream_factory=events))
    from src.research_runs import ResearchRunStore
    reopened = ResearchRunStore(run_store.db_path)
    assert reopened.get_run('partial-run').error_code == code
    terminal = reopened.list_events('partial-run')[-1]
    assert terminal.type == 'error'
    if code == 'model_output_limit_reached':
        assert terminal.data.get('detail') == prefix + '[REDACTED]'
    else:
        assert 'detail' not in terminal.data
    assert 'test-executor-key' not in str(terminal.data)
    assert thread_store.list_messages('partial-thread')[-1].token_usage['total_tokens'] == 15
