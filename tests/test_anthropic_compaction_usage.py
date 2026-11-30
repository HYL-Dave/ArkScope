"""Native SDK compaction billing and persisted Research totals, without live calls."""
import asyncio
import json

import anthropic
from anthropic.types.beta import BetaMessage
import httpx2
import pytest

from src.agents.config import AgentConfig
from src.agents.shared.context_manager import ContextManager
from src.agents.shared.token_tracker import TokenTracker
from tests.test_research_runs import stores, _seed_run, _execute_test_run
from tests.test_task_runtime_binding import isolated

MODEL = 'claude-haiku-5-5'


def usage(kind='message', *, input_tokens=100, output_tokens=20, creation=7, read=5):
    return {'type':kind, 'input_tokens':input_tokens, 'output_tokens':output_tokens,
            'cache_creation_input_tokens':creation, 'cache_read_input_tokens':read}


def native_message(iterations=...):
    tokens = usage()
    tokens.pop('type')
    if iterations is not ...:
        tokens['iterations'] = iterations
    return BetaMessage.model_validate({'id':'msg_synthetic','type':'message','role':'assistant',
        'model':MODEL,'content':[{'type':'text','text':'Complete'}],
        'stop_reason':'end_turn','stop_sequence':None,'usage':tokens})


@pytest.mark.parametrize('iterations', [..., None, [], [usage()]])
def test_no_compaction_keeps_existing_numbers(iterations):
    tracker = TokenTracker()
    turn = tracker.record_anthropic(native_message(iterations))
    assert (turn.input_tokens, turn.output_tokens, turn.cache_creation_tokens, turn.cache_read_tokens) == (112,20,7,5)
    assert tracker.last_input_tokens == 112
    assert tracker.summary()['compaction_count'] == 0


def test_compaction_is_billed_once_without_changing_context_or_turns():
    tracker = TokenTracker()
    response = native_message([
        usage('compaction',input_tokens=1000,output_tokens=200,creation=11,read=13),
        usage(),
        usage('compaction',input_tokens=2000,output_tokens=300,creation=17,read=19),
    ])
    turn = tracker.record_anthropic(response)
    assert (turn.input_tokens, turn.output_tokens, turn.cache_creation_tokens, turn.cache_read_tokens) == (3172,520,35,37)
    assert tracker.total_tokens == 3692 and tracker.turn_count == 1
    assert tracker.last_input_tokens == 112
    manager = ContextManager(model=MODEL, threshold_ratio=.001)
    assert not manager.should_compact(tracker)
    assert tracker.summary()['compaction_count'] == 2
    tracker.record_anthropic(native_message())
    assert tracker.total_input_tokens == 3284 and tracker.total_output_tokens == 540
    assert tracker.summary()['cache_creation_tokens'] == 42
    assert tracker.summary()['cache_read_tokens'] == 42
    assert tracker.summary()['compaction_count'] == 2 and tracker.turn_count == 2
    assert tracker.last_input_tokens == 112


def test_zero_token_compaction_is_still_counted():
    tracker = TokenTracker()
    tracker.record_anthropic(native_message([usage('compaction',input_tokens=0,output_tokens=0,creation=0,read=0)]))
    assert tracker.total_tokens == 132
    assert tracker.summary()['compaction_count'] == 1


def wire_frames(number):
    compact = usage('compaction',input_tokens=100000*number,output_tokens=100*number,creation=3*number,read=4*number)
    top = usage(input_tokens=10*number,output_tokens=2*number,creation=11,read=7)
    top.pop('type')
    events = [{'type':'message_start','message':{
        'id':f'msg_synthetic_{number}','type':'message','role':'assistant','model':MODEL,
        'content':[],'stop_reason':None,'stop_sequence':None,'usage':{**top,'output_tokens':0}}}]
    block = {'type':'compaction','content':'Synthetic summary'} if number == 1 else {'type':'text','text':'Complete'}
    events += [{'type':'content_block_start','index':0,'content_block':block},
               {'type':'content_block_stop','index':0},
               {'type':'message_delta','delta':{'stop_reason':'pause_turn' if number==1 else 'end_turn','stop_sequence':None},
                'usage':{**top,'iterations':[{'type':'message',**top},compact]}},
               {'type':'message_stop'}]
    return ''.join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events)


def test_native_fake_stream_totals_survive_execution_store_readback(isolated, stores, monkeypatch):
    from src.agents.anthropic_agent import agent
    from src.auth_drivers import live_resolver
    from src.research_runs import ResearchRunStore
    from src.research_threads import ResearchThreadStore
    run_store, thread_store = stores
    _seed_run(run_store,thread_store,thread_id='usage-thread',run_id='usage-run',provider='anthropic',model=MODEL,effort='low')
    config = AgentConfig(server_compaction=True,web_playwright=False,web_openai_search=False)
    monkeypatch.setattr(agent,'get_agent_config',lambda:config)
    monkeypatch.setattr(agent,'_build_anthropic_tools_list',lambda cfg:[])
    sent = []
    def reply(request):
        sent.append(json.loads(request.content))
        return httpx2.Response(200,headers={'content-type':'text/event-stream'},text=wire_frames(len(sent)))
    with anthropic.Anthropic(api_key='synthetic-usage',max_retries=0,
            http_client=httpx2.Client(transport=httpx2.MockTransport(reply))) as client:
        monkeypatch.setattr(live_resolver,'live_anthropic_client',lambda:client)
        def stream(**kwargs):
            return agent.run_query_stream(kwargs['question'],model=MODEL,dal=object(),effort='low')
        asyncio.run(_execute_test_run(run_id='usage-run',run_store=run_store,
            thread_store=thread_store,dal=object(),history=[],stream_factory=stream))
    assert len(sent) == 2
    reopened = ResearchRunStore(run_store.db_path)
    run = reopened.get_run('usage-run')
    assert run.status == 'succeeded'
    expected = {'total_input_tokens':300087,'total_output_tokens':306,'total_tokens':300393,
                'turn_count':2,'last_input_tokens':38,'cache_creation_tokens':31,
                'cache_read_tokens':26,'compaction_count':2}
    assert run.token_usage == expected
    assert reopened.list_events('usage-run')[-1].data['token_usage'] == expected
    messages = ResearchThreadStore(thread_store.db_path).list_messages('usage-thread')
    assert messages[-1].token_usage == expected
