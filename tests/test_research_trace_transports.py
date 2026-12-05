"""Provider-neutral event pairing, queued completions and stream cancellation."""
import asyncio
import json
from types import SimpleNamespace

import httpx
import httpx2
import pytest

from src.agents.shared.events import EventType
from src.agents.shared.output_boundary import OutputBoundaryError
from tests.test_research_output_events import anthropic_frames, collect, terminal
from tests.test_research_runs import _seed_run, stores
from tests.test_task_runtime_binding import isolated, response_json


CHANNELS = ("openai", "anthropic", "chatgpt", "claude")
SECRET = "trace-private-fixture-value"
RAW = '{"fixture":"verified"}'


@pytest.fixture
def trace_stores(stores):
    runs, threads = stores
    _seed_run(runs, threads, thread_id="trace-thread", run_id="trace-run")
    return runs, threads


@pytest.fixture
def producer(monkeypatch, isolated):
    from src.agents import config
    from src.agents.anthropic_agent import agent as ant
    from src.agents.openai_agent import agent as oai
    from src.auth_drivers import live_resolver

    settings = config.AgentConfig(web_openai_search=False, web_playwright=False)
    monkeypatch.setattr(ant, "get_agent_config", lambda: settings)
    monkeypatch.setattr(oai, "get_agent_config", lambda: settings)
    clients = []

    def make(channel, name, results, *, is_error=False, text_blocks=True):
        state = SimpleNamespace(requests=[], closed=False, pause=None)
        calls = [{"type": "function_call", "name": name, "call_id": f"call_{i}",
                  "arguments": json.dumps({"index": i})} for i in range(len(results))]

        async def invoke(context, arguments):
            return results[json.loads(arguments)["index"]]

        if channel == "openai":
            from agents import FunctionTool
            from openai import AsyncOpenAI

            tool = FunctionTool(name="tool_" + name, description="Offline evidence",
                params_json_schema={"type": "object", "properties": {"index": {"type": "integer"}},
                                    "required": ["index"], "additionalProperties": False},
                on_invoke_tool=invoke)
            monkeypatch.setattr("src.agents.openai_agent.tools.create_openai_tools", lambda dal: [tool])

            async def reply(request):
                payload = json.loads(request.content)
                state.requests.append(payload)
                response = response_json(payload["model"])
                response["id"] = f"response_{len(state.requests)}"
                if len(state.requests) == 1:
                    response["output"] = [{**call, "name": tool.name, "id": f"fc_{i}",
                                           "status": "completed"} for i, call in enumerate(calls)]
                elif state.pause is not None:
                    state.entered.set()
                    try:
                        await state.pause.wait()
                    finally:
                        state.closed = True
                return httpx.Response(200, json=response)

            client = AsyncOpenAI(api_key=SECRET, max_retries=0,
                http_client=httpx.AsyncClient(transport=httpx.MockTransport(reply)))
            clients.append(client)
            monkeypatch.setattr(live_resolver, "live_openai_async_client", lambda: client)
            state.stream = lambda: oai.run_query_stream("Read evidence", model="gpt-6-luna",
                                                       reasoning_effort="low", dal=object())
        elif channel == "anthropic":
            from anthropic import Anthropic

            async def execute(tool_name, args, dal):
                return results[args["index"]]

            monkeypatch.setattr("src.agents.anthropic_agent.tools.execute_tool_async", execute)

            def reply(request):
                payload = json.loads(request.content)
                state.requests.append(payload)
                first = len(state.requests) == 1
                blocks = [{"type": "tool_use", "id": call["call_id"], "name": name,
                           "input": json.loads(call["arguments"])} for call in calls] if first else [
                               {"type": "text", "text": "OK"}]
                return httpx2.Response(200, headers={"content-type": "text/event-stream"},
                    text=anthropic_frames(payload["model"], blocks, stop="tool_use" if first else "end_turn"))

            client = Anthropic(api_key=SECRET, max_retries=0,
                http_client=httpx2.Client(transport=httpx2.MockTransport(reply)))
            clients.append(client)
            monkeypatch.setattr(live_resolver, "live_anthropic_client", lambda: client)
            state.stream = lambda: ant.run_query_stream("Read evidence", model="claude-fable-5-2",
                                                       effort="low", dal=object())
        elif channel == "chatgpt":
            from src.auth_drivers import chatgpt_oauth_driver as mod
            from tests.test_chatgpt_oauth_driver import _driver, _ExecClient, _req

            client = _ExecClient([
                [{"type": "response.completed", "response": {"output": calls}}],
                [{"type": "response.completed", "response": response_json("gpt-6-luna")}],
            ])
            monkeypatch.setattr(mod, "_execution_client", lambda token: client)
            driver = _driver(token=SECRET)

            async def execute(*, name, args, token):
                return not is_error, results[args["index"]]

            monkeypatch.setattr(driver, "_invoke_tool", execute)
            state.stream = lambda: driver.stream_llm(_req())
        else:
            from claude_agent_sdk import AssistantMessage, ToolUseBlock, ToolResultBlock, UserMessage
            from tests.test_claude_code_sdk_driver import _install_fake_query, _make_driver, _REQ, _result_msg

            messages = [AssistantMessage(model="m", content=[ToolUseBlock(
                id=call["call_id"], name="mcp__ark__" + name,
                input=json.loads(call["arguments"])) for call in calls])]
            # Reverse completions so name-only association cannot pass.
            messages += [UserMessage(content=[ToolResultBlock(tool_use_id=f"call_{i}",
                content=[{"type": "text", "text": results[i]}] if text_blocks else results[i],
                is_error=is_error)])
                for i in reversed(range(len(results)))]
            messages.append(_result_msg(result="OK"))
            _install_fake_query(monkeypatch, messages, {})
            driver = _make_driver(token=SECRET)
            state.stream = lambda: driver.stream_llm(_REQ)
        return state

    yield make
    for client in clients:
        if asyncio.iscoroutinefunction(client.close):
            asyncio.run(client.close())
        else:
            client.close()


@pytest.mark.parametrize("channel", CHANNELS)
def test_all_transports_pair_calls_with_original_inputs_and_bounded_previews(channel, producer):
    results = [json.dumps({"value": f"row-{i}", "body": "text " * 1200}) for i in range(2)]
    events = asyncio.run(collect(producer(channel, "get_news_brief", results).stream()))
    assert terminal(events)["answer"] == "OK"
    starts = {e.data["call_id"]: e.data for e in events if e.type == EventType.tool_start}
    ends = [e.data for e in events if e.type == EventType.tool_end]
    assert len(starts) == len(ends) == len({e["call_id"] for e in ends}) == 2
    for end in ends:
        index = end["input"]["index"]
        assert end["call_id"].endswith(f"call_{index}") and end["input"] == starts[end["call_id"]]["input"]
        assert f"row-{index}" in end["summary"] and len(end["summary"]) < len(results[index])


@pytest.mark.parametrize("channel,text_blocks", [("chatgpt", False), ("claude", False), ("claude", True)])
def test_error_marked_result_stays_an_error(channel, text_blocks, producer):
    events = asyncio.run(collect(producer(channel, "get_news_brief", [RAW], is_error=True, text_blocks=text_blocks).stream()))
    terminal(events)
    assert [e.data["is_error"] for e in events if e.type == EventType.tool_end] == [True]


@pytest.mark.parametrize("channel", CHANNELS)
def test_full_tool_result_is_checked_before_its_preview(channel, producer):
    state = producer(channel, "get_news_brief", [json.dumps({"padding": "text " * 1200, "tail": SECRET})])
    async def drive():
        events = []
        try:
            async for event in state.stream():
                events.append(event)
        except OutputBoundaryError as error:
            assert error.code == "known_secret"
        assert not any(e.type == EventType.tool_end for e in events)
        assert SECRET not in json.dumps([e.data for e in events])
    asyncio.run(drive())


@pytest.mark.parametrize("stop", ["cancel", "close"])
def test_real_openai_sdk_completion_precedes_cancelled_followup(stop, producer):
    state = producer("openai", "get_news_brief", [RAW])

    async def drive():
        state.pause, state.entered = asyncio.Event(), asyncio.Event()
        stream = state.stream()
        try:
            async def completed():
                async for event in stream:
                    if event.type == EventType.tool_end:
                        return event.data
                pytest.fail("missing live completion")
            end = await asyncio.wait_for(completed(), 2)
            assert end["summary"] == RAW
            await asyncio.wait_for(state.entered.wait(), 2)
            if stop == "cancel":
                pending = asyncio.create_task(stream.__anext__())
                await asyncio.sleep(0)
                pending.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await pending
            else:
                await stream.aclose()
            assert state.closed, "SDK followup was not awaited through HTTP cancellation"
            with pytest.raises(StopAsyncIteration):
                await stream.__anext__()
        finally:
            await stream.aclose()

    asyncio.run(drive())


@pytest.mark.parametrize("repeat_cancel", [False, True])
def test_queued_openai_completions_survive_executor_cancellation(
    repeat_cancel, producer, trace_stores, monkeypatch,
):
    from agents import Runner
    from agents.tool_context import ToolContext
    from src.auth_drivers.runtime_binding import RuntimeAuthBinding
    from src.research_run_manager import execute_research_run
    from src.research_runs import ResearchRunStore
    from src.research_threads import ResearchThreadStore

    runs, threads = trace_stores
    raw = RAW
    state = producer("openai", "get_news_brief", [raw])
    monkeypatch.setattr("src.api.personalization.resolve_personalization", lambda _: ("", {
        "profile_active": False, "assistant_stance": "off", "skill_mode": "off",
        "suggested_skills": [], "applied_skills": [], "context_snapshot": ""}))

    async def run(agent, *, hooks, **kwargs):
        try:
            for index in range(2):
                context = ToolContext(context=None, tool_name="tool_get_news_brief",
                    tool_call_id=f"queued-{index}", tool_arguments=json.dumps({"index": index}))
                await hooks.on_tool_start(context, agent, agent.tools[0])
                await hooks.on_tool_end(context, agent, agent.tools[0], raw)
            # No await between publication and cancel: the consumer cannot drain.
            assert not any(event.type == "tool_end" for event in runs.list_events("trace-run"))
            state.executor.cancel()
            await asyncio.Event().wait()
        finally:
            if repeat_cancel:
                for _ in range(2):
                    state.executor.cancel()
                    await asyncio.sleep(0)
            # Cleanup must neither publish a new result nor admit its secret.
            await hooks.on_tool_end(context, agent, agent.tools[0], SECRET)
            state.closed = True

    monkeypatch.setattr(Runner, "run", run)

    async def execute():
        state.executor = asyncio.create_task(execute_research_run(
            run_id="trace-run", run_store=runs, thread_store=threads, dal=object(), history=[],
            stream_factory=lambda **kwargs: state.stream(),
            auth_binding=RuntimeAuthBinding("openai", "db_api_key", "api_key", "local:test",
                                           _api_key=SECRET)))
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(state.executor, 2)
        assert state.closed

    asyncio.run(execute())
    runs = ResearchRunStore(runs.db_path)
    ends = [event.data for event in runs.list_events("trace-run") if event.type == "tool_end"]
    assert [end["call_id"] for end in ends] == ["openai:0:queued-0", "openai:0:queued-1"]
    assert [end["summary"] for end in ends] == [RAW] * 2
    assert [end["input"] for end in ends] == [{"index": 0}, {"index": 1}]
    assert runs.get_run("trace-run").status == "cancelled"
    message = ResearchThreadStore(threads.db_path).list_messages("trace-thread")[-1]
    assert message.error_code == "run_cancelled"
    assert [call["call_id"] for call in message.tool_calls] == [end["call_id"] for end in ends]
    assert [call["result_preview"] for call in message.tool_calls] == [RAW] * 2


def test_repeated_close_cancellation_awaits_same_openai_worker(producer, monkeypatch):
    from agents import Runner
    from agents.tool_context import ToolContext

    raw = RAW
    state = producer("openai", "get_news_brief", [raw])
    workers = []

    async def run(agent, **kwargs):
        workers.append(asyncio.current_task())
        context = ToolContext(context=None, tool_name="tool_get_news_brief",
                              tool_call_id="before-close", tool_arguments='{"index":0}')
        try:
            await kwargs["hooks"].on_tool_end(context, agent, agent.tools[0], raw)
            await asyncio.Event().wait()
        finally:
            state.entered.set()
            await state.release.wait()
            # Publication is disabled before cleanup, including invalid late output.
            await kwargs["hooks"].on_tool_end(context, agent, agent.tools[0], SECRET)
            state.closed = True

    monkeypatch.setattr(Runner, "run", run)

    async def drive():
        state.entered, state.release = asyncio.Event(), asyncio.Event()
        stream = state.stream()
        closing = None
        try:
            assert (await stream.__anext__()).type == EventType.thinking
            end = await asyncio.wait_for(stream.__anext__(), 2)
            assert end.data["summary"] == RAW
            closing = asyncio.create_task(stream.aclose())
            await asyncio.wait_for(state.entered.wait(), 2)
            for _ in range(2):
                closing.cancel()
                await asyncio.sleep(0)
                assert not closing.done()
                assert not workers[0].done()
            state.release.set()
            with pytest.raises(asyncio.CancelledError):
                await closing
            assert state.closed and len(workers) == 1 and workers[0].done()
            with pytest.raises(StopAsyncIteration):
                await stream.__anext__()
        finally:
            state.release.set()
            if closing is not None:
                await asyncio.gather(closing, return_exceptions=True)
            await stream.aclose()

    asyncio.run(drive())


def test_openai_end_hook_retains_input_without_start_and_ignores_raw_duplicate(producer, monkeypatch):
    from agents import Runner
    from agents.tool_context import ToolContext

    state = producer("openai", "get_news_brief", [RAW])
    async def run(agent, **kwargs):
        context = ToolContext(context=None, tool_name="tool_get_news_brief",
                              tool_call_id="raw", tool_arguments='{"index":1}')
        await kwargs["hooks"].on_tool_end(context, agent, agent.tools[0], RAW)
        await kwargs["hooks"].on_tool_end(context, agent, agent.tools[0], RAW)
        return SimpleNamespace(final_output="OK", raw_responses=[SimpleNamespace(output=[
            SimpleNamespace(type="function_call", name="tool_get_news_brief",
                            call_id="raw", arguments='{"index":1}'),
            SimpleNamespace(type="function_call_output", call_id="raw", output=RAW),
        ])])
    monkeypatch.setattr(Runner, "run", run)
    events = asyncio.run(collect(state.stream()))
    terminal(events)
    ends = [event.data for event in events if event.type == EventType.tool_end]
    assert len(ends) == 1
    assert ends[0]["input"] == {"index": 1}
    assert ends[0]["summary"] == RAW
    assert isinstance(ends[0]["call_id"], str)


@pytest.mark.parametrize("stop", ["cancel", "close", "error", "retry"])
def test_completed_openai_tool_survives_later_cancel(stop, producer, monkeypatch):
    from agents import Runner
    from agents.lifecycle import RunHooksBase
    from agents.tool_context import ToolContext

    raw = RAW
    state = producer("openai", "get_news_brief", [raw])
    workers, hooks_seen, finished = [], [], []

    async def run(agent, **kwargs):
        workers.append(asyncio.current_task())
        hooks = kwargs.get("hooks")
        # Old producer never installs hooks: stay pending to expose the timing failure.
        if hooks is None:
            await asyncio.Event().wait()
        assert isinstance(hooks, RunHooksBase)
        hooks_seen.append(hooks)
        context = ToolContext(context=None, tool_name="tool_get_news_brief",
                              tool_call_id="reused", tool_arguments='{"index":0}')
        try:
            await hooks.on_tool_start(context, agent, agent.tools[0])
            await hooks.on_tool_end(context, agent, agent.tools[0], raw)
            if stop in {"error", "retry"}:
                raise RuntimeError("No tool output found" if stop == "retry" else "offline later failure")
            await asyncio.Event().wait()
        finally:
            # A cancelled worker may attempt to publish during asynchronous cleanup.
            if stop in {"cancel", "close"}:
                await asyncio.sleep(0)
                await hooks.on_tool_end(context, agent, agent.tools[0], raw)
            finished.append(asyncio.current_task())

    monkeypatch.setattr(Runner, "run", run)

    async def drive():
        stream = state.stream()
        events = []
        try:
            async def until_end():
                async for event in stream:
                    events.append(event)
                    if event.type == EventType.tool_end:
                        return
            await asyncio.wait_for(until_end(), timeout=2)
            assert any(event.type == EventType.tool_end for event in events)
            if stop in {"cancel", "close"}:
                assert not workers[0].done()
            if stop == "cancel":
                pending = asyncio.create_task(stream.__anext__())
                await asyncio.sleep(0)
                pending.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await pending
            elif stop in {"error", "retry"}:
                events.extend(await collect(stream))
            else:
                await stream.aclose()
            assert all(worker.done() for worker in workers)
            assert finished == workers
            assert [event.data["summary"] for event in events if event.type == EventType.tool_end] == [RAW] * (2 if stop == "retry" else 1)
            ends = [event.data for event in events if event.type == EventType.tool_end]
            assert len({end["call_id"] for end in ends}) == len(ends)
            assert len(workers) == (2 if stop == "retry" else 1)
            if stop in {"error", "retry"}:
                assert events[-1].type == EventType.error
            with pytest.raises(StopAsyncIteration):
                await stream.__anext__()
        finally:
            await stream.aclose()

    asyncio.run(drive())
