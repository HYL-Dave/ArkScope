"""Append-only Research requests through the installed SDK and fake HTTP."""

import asyncio
import json

import anthropic
import httpx2
import pytest

from src.agents.config import AgentConfig
from tests.test_task_runtime_binding import isolated


def frames(model, blocks, stop):
    events = [{"type": "message_start", "message": {
        "id": "msg_history", "type": "message", "role": "assistant", "model": model,
        "content": [], "stop_reason": None, "stop_sequence": None,
        "usage": {"input_tokens": 800001, "output_tokens": 0},
    }}]
    for index, block in enumerate(blocks):
        events += [{"type": "content_block_start", "index": index, "content_block": block},
                   {"type": "content_block_stop", "index": index}]
    events += [{"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None},
                "usage": {"output_tokens": 5}}, {"type": "message_stop"}]
    return "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events)


@pytest.mark.parametrize("model", ["claude-opus-5-5", "claude-fable-5-2", "claude-sonnet-5-5"])
@pytest.mark.parametrize("server", [False, True])
@pytest.mark.parametrize('ratio', [.7, .00001])
def test_history_protection_covers_legacy_threshold_path(isolated, monkeypatch, model, server, ratio, caplog):
    from src.agents.anthropic_agent import agent, tools
    from src.auth_drivers import live_resolver

    config = AgentConfig(server_compaction=server, context_threshold_ratio=ratio,
                         compaction_enabled=False,
                         web_playwright=False, web_openai_search=False, max_tool_calls=5)
    monkeypatch.setattr(agent, "get_agent_config", lambda: config)
    # Exercise the unverified model offline, not its production admission gate.
    monkeypatch.setattr(agent, "model_auth_admission_detail", lambda *args: None)
    monkeypatch.setattr(agent, "_build_anthropic_tools_list", lambda config: [{
        "name": "synthetic_read", "description": "Read synthetic data",
        "input_schema": {"type": "object", "properties": {}},
    }])
    sent = []

    def reply(request):
        body = json.loads(request.content)
        sent.append(body)
        number = len(sent)
        blocks = ([{"type": "thinking", "thinking": "", "signature": f"sig-{number}"},
                   {"type": "tool_use", "id": f"call-{number}", "name": "synthetic_read", "input": {}}]
                  if number < 4 else [{"type": "text", "text": "Completed."}])
        return httpx2.Response(200, headers={"content-type": "text/event-stream"},
            text=frames(model, blocks, "tool_use" if number < 4 else "end_turn"))

    async def read(*args):
        return "original tool result " * 100

    monkeypatch.setattr(tools, "execute_tool_async", read)
    monkeypatch.setattr('src.agents.shared.context_manager.ContextManager.compact_messages',
                        lambda *args: pytest.fail('immutable history must not be rewritten'))
    with anthropic.Anthropic(api_key="synthetic-history",
            http_client=httpx2.Client(transport=httpx2.MockTransport(reply))) as client:
        monkeypatch.setattr(live_resolver, "live_anthropic_client", lambda: client)

        async def run():
            return [event async for event in agent.run_query_stream(
                "Synthetic question", model=model, dal=object(), effort="high")]

        events = asyncio.run(run())
    if server:
        assert len(sent) == 4 and events[-1].type.value == "done"
        from src.model_capabilities import capability_for
        expected = max(50000, int(capability_for(model).context_limit * ratio))
        for body in sent:
            assert body["context_management"]["edits"] == [{
                "type": "compact_20260112", "trigger": {"type": "input_tokens", "value": expected}}]
        if ratio == .00001:
            assert 'requested=' in caplog.text and 'effective=50000' in caplog.text
        assert sent[3]["messages"][:len(sent[2]["messages"])] == sent[2]["messages"]
    else:
        assert len(sent) == 3
        assert events[-1].type.value == "error"
        assert events[-1].data["code"] == "research_history_limit_reached"
        assert events[-1].data["token_usage"]["turn_count"] == 3
        assert events[-1].data["tools_used"] == ["synthetic_read"]
        assert "llm_preferences.server_compaction" in events[-1].data["error"]
    assert len([event for event in events if event.type.value == "tool_end"]) == 3
    for previous, current in zip(sent, sent[1:]):
        assert current["messages"][:len(previous["messages"])] == previous["messages"]
        assert (current["system"], current["tools"], current["output_config"], current.get("thinking")) == (
            previous["system"], previous["tools"], previous["output_config"], previous.get("thinking"))
        if model == "claude-sonnet-5-5":
            assert current["thinking"] == {"type": "between_tools"}
        else:
            assert "thinking" not in current
        assert current["messages"][-2]["content"][0]["thinking"] == ""
        assert current["messages"][-1]["content"][0]["content"] == "original tool result " * 100


@pytest.mark.parametrize("block", [
    {"type": "thinking", "thinking": "", "signature": "old-signature"},
    {"type": "redacted_thinking", "data": "old-opaque-block"},
])
def test_cross_run_signed_history_without_request_provenance_rejected_before_client(isolated, monkeypatch, block):
    from src.agents.anthropic_agent import agent
    from src.auth_drivers import live_resolver

    monkeypatch.setattr(agent, "get_agent_config", lambda: AgentConfig(server_compaction=False))
    monkeypatch.setattr(live_resolver, "live_anthropic_client",
                        lambda: pytest.fail("unbound signed history reached client construction"))

    async def run():
        return [event async for event in agent.run_query_stream("Continue", model="claude-opus-5-5",
            dal=object(), history=[{"role": "assistant", "content": [block]}])]

    with pytest.raises(ValueError, match="research_history_provenance_required"):
        asyncio.run(run())


@pytest.mark.parametrize('stop,blocks', [
    ('pause_turn', [{'type':'thinking','thinking':'','signature':'synthetic'}]),
    ('compaction', [{'type':'compaction','content':None}]),
    ('compaction', [{'type':'compaction','content':'Synthetic server summary'}]),
    ('refusal', [{'type':'text','text':'Declined.'}]),
    ('max_tokens', [{'type':'text','text':'Partial answer'}]),
])
def test_native_terminal_and_pause_shapes_do_not_lose_history_or_claim_completion(
        isolated, monkeypatch, stop, blocks):
    from src.agents.anthropic_agent import agent
    from src.auth_drivers import live_resolver
    model = 'claude-fable-5-2'
    sent = []
    monkeypatch.setattr(agent, 'get_agent_config', lambda: AgentConfig(server_compaction=True))
    monkeypatch.setattr(agent, 'model_auth_admission_detail', lambda *args: None)
    monkeypatch.setattr(agent, '_build_anthropic_tools_list', lambda config: [])

    def reply(request):
        sent.append(json.loads(request.content))
        first = len(sent) == 1
        return httpx2.Response(200, headers={'content-type':'text/event-stream'},
            text=frames(model, blocks if first else [{'type':'text','text':'Done'}],
                        stop if first else 'end_turn'))

    with anthropic.Anthropic(api_key='synthetic', max_retries=0,
            http_client=httpx2.Client(transport=httpx2.MockTransport(reply))) as client:
        monkeypatch.setattr(live_resolver, 'live_anthropic_client', lambda: client)
        async def run():
            return [e async for e in agent.run_query_stream('Continue', model=model, dal=object(),
                history=[{'role':'user','content':'Old question'}, {'role':'assistant','content':'Old answer'}])]
        events = asyncio.run(run())
    if stop in ('pause_turn','compaction'):
        assert len(sent) == 2
        assert sent[1]['messages'][:-1] == sent[0]['messages']
        assert sent[1]['messages'][-1]['content'] == blocks
        assert sent[1]['system'] == sent[0]['system']
        assert events[-1].type.value == 'done' and events[-1].data['answer'] == 'Done'
    else:
        assert len(sent) == 1
        assert not any(e.type.value == 'done' for e in events)
        assert events[-1].type.value == 'error'
        assert events[-1].data['code'] == ('model_refusal' if stop == 'refusal' else 'model_output_limit_reached')
        if stop == 'max_tokens':
            assert events[-1].data['token_usage']['turn_count'] == 1
            # Error termination discards the secret-matcher's streaming tail;
            # the complete admitted partial is retained on the error event.
            assert events[-1].data['detail'] == 'Partial answer'
