"""Synthetic transport for native parent and child research tests."""

import asyncio
import json
from types import SimpleNamespace

import httpx2
import pytest

from src.agents.anthropic_agent.agent import _build_anthropic_tools_list
from src.agents.openai_agent.tools import create_openai_tools
from src.agents.shared.output_boundary import current_output_guard
from src.auth_drivers.runtime_binding import capture_runtime_auth, current_runtime_auth
from tests.test_research_output_events import anthropic_frames, collect
from tests.test_task_runtime_binding import add_key, isolated


PARENT_MODEL = "claude-opus-5-5"
CHILD_MODEL = "claude-fable-5-2"
KEY = "fixture-delegated-selected-key"
DELEGATE = dict(subagent="deep_researcher", task="Read stored research data.", context_json="")


@pytest.fixture
def delegated(isolated, monkeypatch):
    from anthropic import Anthropic, AsyncAnthropic
    from src.agents import config
    from src.agents.anthropic_agent import agent

    settings = config.AgentConfig(web_openai_search=False, web_playwright=False,
        subagent_models={"deep_researcher": CHILD_MODEL}, subagent_max_turns={"deep_researcher": 3})
    monkeypatch.setattr(config, "get_agent_config", lambda: settings)
    monkeypatch.setattr(agent, "get_agent_config", lambda: settings)
    monkeypatch.setattr(agent, "_build_anthropic_tools_list", _build_anthropic_tools_list)
    monkeypatch.setattr("src.agents.openai_agent.tools.create_openai_tools", create_openai_tools)
    add_key(isolated.credentials, "anthropic", KEY)
    binding = capture_runtime_auth("anthropic")
    add_key(isolated.credentials, "anthropic", "fixture-delegated-replacement-key")
    state = SimpleNamespace(binding=binding, requests=[], child_results=[], parent_results=[],
        clients=[], closed=[], name=None, arguments=None, settings=settings, close_error=False)

    def reply(request):
        payload = json.loads(request.content)
        assert "x-api-key" not in request.headers
        state.requests.append((payload, request.headers["authorization"],
                               current_runtime_auth("anthropic"), current_output_guard()))
        results = [block for message in payload["messages"]
                   if isinstance(message["content"], list)
                   for block in message["content"] if block["type"] == "tool_result"]
        parent = payload["model"] == PARENT_MODEL
        if results:
            (state.parent_results if parent else state.child_results).extend(results)
            blocks = [{"type": "text", "text": "Parent complete." if parent else "Child complete."}]
            stop = "end_turn"
        else:
            blocks = [{"type": "tool_use", "id": "delegate" if parent else "child-tool",
                       "name": "delegate_to_subagent" if parent else state.name,
                       "input": DELEGATE if parent else state.arguments}]
            stop = "tool_use"
        return httpx2.Response(200, headers={"content-type": "text/event-stream"},
            text=anthropic_frames(payload["model"], blocks, stop=stop))

    class Transport(httpx2.MockTransport):
        def close(self):
            state.closed.append((current_runtime_auth("anthropic"), current_output_guard()))
            super().close()
            if state.close_error:
                raise OSError("fixture client-close failure")

        async def aclose(self):
            state.closed.append((current_runtime_auth("anthropic"), current_output_guard()))
            await super().aclose()
            if state.close_error:
                raise OSError("fixture client-close failure")

    def construct(cls, http_cls, **kwargs):
        client = cls(**kwargs, http_client=http_cls(transport=Transport(reply)))
        state.clients.append(client)
        return client

    monkeypatch.setattr("anthropic.Anthropic", lambda **kw: construct(Anthropic, httpx2.Client, **kw))
    monkeypatch.setattr("anthropic.AsyncAnthropic", lambda **kw: construct(AsyncAnthropic, httpx2.AsyncClient, **kw))

    async def parent():
        return await collect(agent.run_query_stream("Read stored research data.",
            model=PARENT_MODEL, effort="low", dal=object()))

    state.parent = parent
    yield state
    state.close_error = False
    for client in state.clients:
        if asyncio.iscoroutinefunction(client.close):
            asyncio.run(client.close())
        else:
            client.close()
