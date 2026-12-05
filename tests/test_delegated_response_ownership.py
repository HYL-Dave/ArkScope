"""Native parent/child streams with local price reads and offline SDK transports."""

import asyncio
from contextvars import ContextVar
import json
import threading
from types import SimpleNamespace

import httpx
import httpx2
import pytest

from src.agents.anthropic_agent.agent import _build_anthropic_tools_list
from src.agents.openai_agent.tools import create_openai_tools
from src.auth_drivers.runtime_binding import capture_runtime_auth
from tests.test_research_output_events import anthropic_frames
from tests.support.tool_output import unwrap
from tests.test_task_runtime_binding import add_key, isolated, response_json


PARENTS = {"anthropic": "claude-opus-5-5", "openai": "gpt-6-luna"}
CHILDREN = {"anthropic": "claude-fable-5-2", "openai": "gpt-6-astra"}
CALLS = [("get_ticker_prices", {"ticker": "QXFIX", "days": days}) for days in (2, 3, 5)]


@pytest.fixture
def delegated_trace(isolated, monkeypatch):
    from anthropic import Anthropic, AsyncAnthropic
    from openai import AsyncOpenAI
    from src.agents import config
    from src.agents.anthropic_agent import agent as ant
    from src.agents.openai_agent import agent as oai
    from src.research_run_manager import execute_research_run

    def price(_dal, ticker, interval="15min", days=30):
        return {"ticker": ticker, "interval": interval, "days": days}

    monkeypatch.setattr("src.tools.price_tools.get_ticker_prices", price)
    monkeypatch.setattr(ant, "_build_anthropic_tools_list", _build_anthropic_tools_list)
    monkeypatch.setattr("src.agents.openai_agent.tools.create_openai_tools", create_openai_tools)
    clients = []

    def make(parent, child, *, ending="success"):
        settings = config.AgentConfig(web_openai_search=False, web_playwright=False,
            subagent_models={"deep_researcher": CHILDREN[child]},
            subagent_max_turns={"deep_researcher": 3})
        for module in (config, ant, oai):
            monkeypatch.setattr(module, "get_agent_config", lambda: settings)
        for provider in ("openai", "anthropic"):
            add_key(isolated.credentials, provider, "fixture-trace-" + provider)
        binding = capture_runtime_auth(parent)
        state = SimpleNamespace(child_results=[], delegate_results=[], requests=[],
            ending=ending, lookups=CALLS,
            child_followup=None, child_close=None, child_response_close=None,
            child_status=200, retry_limit=0, clients=clients, binding=binding)

        task_marker = ContextVar("fixture_child_marker", default="all")

        def plan(local, payload):
            local.step += 1
            state.requests.append(payload)
            is_parent = payload["model"] == PARENTS[parent]
            local.child = not is_parent
            if local.step == 1:
                if is_parent:
                    return [("delegate_to_subagent", dict(subagent="deep_researcher",
                        task=f"Read synthetic market prices: {task_marker.get()}.", context_json=""))], None
                return state.lookups, None
            if "messages" in payload:
                results = [block["content"] for message in payload["messages"]
                           if isinstance(message["content"], list) for block in message["content"]
                           if block["type"] == "tool_result"]
            else:
                results = [item["output"] for item in payload["input"]
                           if item.get("type") == "function_call_output"]
            (state.delegate_results if is_parent else state.child_results).extend(results)
            if state.ending == "failure":
                raise RuntimeError("fixture followup failed after admitted tools")
            if state.ending == "cancel" and not is_parent:
                raise asyncio.CancelledError
            return [], "Parent complete." if is_parent else "Child complete."

        def anthropic_client(asynchronous=False, **kwargs):
            local = SimpleNamespace(step=0)

            class Body(httpx2.AsyncByteStream):
                def __init__(self, frames):
                    self.frames = frames

                async def __aiter__(self):
                    if b"\n\n" in self.frames:
                        first, rest = self.frames.split(b"\n\n", 1)
                        yield first + b"\n\n"
                    else:
                        yield self.frames[:1]
                        rest = self.frames[1:]
                    if local.child and local.step > 1 and state.child_followup is not None:
                        await state.child_followup()
                    yield rest

                async def aclose(self):
                    if local.child and local.step > 1 and state.child_response_close is not None:
                        await state.child_response_close()

            def reply(request):
                payload = json.loads(request.content)
                calls, answer = plan(local, payload)
                blocks = ([{"type": "tool_use", "id": f"same-{i}", "name": name, "input": args}
                           for i, (name, args) in enumerate(calls)] if calls else
                          [{"type": "text", "text": answer}])
                frames = anthropic_frames(payload["model"], blocks, stop="tool_use" if calls else "end_turn")
                status = state.child_status if local.child and local.step > 1 else 200
                if status != 200:
                    frames = json.dumps({"type": "error", "error": {
                        "type": "rate_limit_error", "message": "Fixture provider rejection."}})
                return httpx2.Response(status, headers={"content-type": "text/event-stream", "retry-after-ms": "1"},
                    **({"stream": Body(frames.encode())} if asynchronous else {"text": frames}))

            class Transport(httpx2.MockTransport):
                async def aclose(self):
                    if getattr(local, "child", False) and state.child_close is not None:
                        await state.child_close()
                    await super().aclose()

            cls, http_cls = (AsyncAnthropic, httpx2.AsyncClient) if asynchronous else (Anthropic, httpx2.Client)
            client = cls(**kwargs, max_retries=state.retry_limit, http_client=http_cls(transport=Transport(reply)))
            clients.append(client)
            return client

        def openai_client(**kwargs):
            local = SimpleNamespace(step=0)

            async def reply(request):
                payload = json.loads(request.content)
                calls, answer = plan(local, payload)
                response = response_json(payload["model"])
                response["id"] = f"response_{local.step}"
                if calls:
                    response["output"] = [{"type": "function_call", "name": "tool_" + name,
                        "call_id": f"same-{i}", "id": f"fc_{i}", "status": "completed",
                        "arguments": json.dumps(args)} for i, (name, args) in enumerate(calls)]
                else:
                    response["output"][0]["content"][0]["text"] = answer
                    if local.child and state.child_followup is not None:
                        await state.child_followup()
                return httpx.Response(200, json=response)

            class Transport(httpx.MockTransport):
                async def aclose(self):
                    if getattr(local, "child", False) and state.child_close is not None:
                        await state.child_close()
                    await super().aclose()

            client = AsyncOpenAI(**kwargs, max_retries=0,
                http_client=httpx.AsyncClient(transport=Transport(reply)))
            clients.append(client)
            return client

        monkeypatch.setattr("anthropic.Anthropic", anthropic_client)
        monkeypatch.setattr("anthropic.AsyncAnthropic", lambda **kw: anthropic_client(True, **kw))
        monkeypatch.setattr("openai.AsyncOpenAI", openai_client)

        async def execute(run_id="trace-run", marker="all"):
            isolated.threads.ensure_thread(id=run_id, title=marker)
            isolated.runs.create_run_with_user_message(id=run_id, thread_id=run_id,
                question=marker, ticker=None, provider=parent, model=PARENTS[parent], effort="low",
                auth_mode=binding.auth_mode, credential_id=binding.credential_id,
                thread_store=isolated.threads, new_thread_title=None,
                user_content=marker, user_tickers=[])
            token = task_marker.set(marker)
            try:
                await execute_research_run(run_id=run_id, run_store=isolated.runs,
                    thread_store=isolated.threads, dal=object(), history=[], auth_binding=binding)
            finally:
                task_marker.reset(token)

        state.execute = execute
        state.stream = lambda: (ant if parent == "anthropic" else oai).run_query_stream(
            "all", model=PARENTS[parent], dal=object(),
            **({"effort": "low"} if parent == "anthropic" else {"reasoning_effort": "low"}))
        return state

    yield make
    for client in clients:
        if asyncio.iscoroutinefunction(client.close):
            asyncio.run(client.close())
        else:
            client.close()


@pytest.mark.parametrize("parent", PARENTS)
@pytest.mark.parametrize("close_error", [False, True])
@pytest.mark.parametrize("status,cancel_at", [
    (200, "reading"), (200, "response-close"),
    (429, "response-close"), (500, "response-close"),
    (400, "reading"), (400, "response-close"),
])
def test_anthropic_model_cancel_joins_response_and_client_without_dispatching_again(
        parent, close_error, status, cancel_at, delegated_trace, isolated):

    state = delegated_trace(parent, "anthropic")
    state.child_status = status
    state.retry_limit = 2 if status != 200 else 0

    async def exercise():
        reading, response_closing, client_closing = (asyncio.Event() for _ in range(3))
        release_response, release_client = asyncio.Event(), asyncio.Event()
        order = []

        async def read():
            reading.set()
            if cancel_at == "reading":
                await asyncio.Event().wait()

        async def close_response():
            response_closing.set()
            await release_response.wait()
            order.append("response")
            if close_error:
                raise OSError("fixture response close failed")

        async def close_client():
            client_closing.set()
            await release_client.wait()
            order.append("client")
            if close_error:
                raise OSError("fixture client close failed")

        state.child_followup, state.child_response_close, state.child_close = read, close_response, close_client
        task = asyncio.create_task(state.execute())
        try:
            if cancel_at == "response-close":
                await asyncio.wait_for(response_closing.wait(), 5)
            else:
                await asyncio.wait_for(reading.wait(), 5)
            assert len(state.child_results) == 3
            task.cancel()
            await asyncio.wait_for(response_closing.wait(), 5)
            for _ in range(3):
                task.cancel()
                await asyncio.sleep(0.01)
            assert not task.done(), "run released before response finalizer joined"
            assert not client_closing.is_set(), "client closed before response finalizer joined"
            release_response.set()
            await asyncio.wait_for(client_closing.wait(), 5)
            for _ in range(3):
                task.cancel()
                await asyncio.sleep(0.01)
            assert not task.done(), "run released before client finalizer joined"
            assert isolated.runs.get_run("trace-run").status == "running"
            release_client.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert order == ["response", "client"]
            assert len(state.requests) == 3, "cancelled child or parent dispatched another model request"
            assert len(state.child_results) == 3
        finally:
            release_response.set()
            release_client.set()
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            state.child_followup = state.child_response_close = state.child_close = None

    asyncio.run(exercise())
    assert isolated.runs.get_run("trace-run").status == "cancelled"
    assert [unwrap(row)["days"] for row in state.child_results] == [2, 3, 5]
    assert all(c.is_closed() for c in state.clients[1:])


@pytest.mark.parametrize("parent", PARENTS)
@pytest.mark.parametrize("status,attempts", [(400, 1), (429, 3), (500, 3)])
def test_anthropic_child_response_ownership_preserves_sdk_retry_policy(
        parent, status, attempts, delegated_trace, isolated):
    state = delegated_trace(parent, "anthropic")
    state.child_status, state.retry_limit = status, 2
    asyncio.run(state.execute())
    child_requests = [request for request in state.requests if request["model"] == CHILDREN["anthropic"]]
    assert len(child_requests) == 1 + attempts  # First successful tool turn, then the error attempts.
    assert len(state.child_results) == 3 * attempts
    result = unwrap(state.delegate_results[0])
    assert result["answer"] == "" and result["error"]
    assert isolated.runs.get_run("trace-run").status == "succeeded"
    assert [unwrap(row)["days"] for row in state.child_results] == [2, 3, 5] * attempts


@pytest.mark.parametrize("child", CHILDREN)
@pytest.mark.parametrize("close_error", [False, True])
def test_cancel_joins_financial_worker_before_client_and_parent(delegated_trace, isolated, monkeypatch, child, close_error):
    from src.agents.shared.output_boundary import current_output_guard, output_scope
    from src.auth_drivers.runtime_binding import current_runtime_auth
    from src.fundamentals.execution import check_financial_work

    state = delegated_trace("anthropic", child)
    state.lookups = [("get_fundamentals_analysis", {"ticker": "QXFIX", "freshness": "stored"})]
    entered, stopping, release, finished = (threading.Event() for _ in range(4))
    scopes, closed = [], []

    def financial(*args, **kwargs):
        scopes.append((current_runtime_auth(child), current_output_guard()))
        entered.set()
        try:
            while not release.wait(0.01):
                check_financial_work()
        finally:
            stopping.set()
            assert release.wait(5)
            scopes.append((current_runtime_auth(child), current_output_guard()))
            finished.set()

    async def close():
        closed.append(finished.is_set())
        if close_error:
            raise OSError("synthetic close failure")

    state.child_close = close
    monkeypatch.setattr("src.tools.analysis_tools.get_fundamentals_analysis", financial)

    async def exercise():
        with output_scope() as guard:
            task = asyncio.create_task(state.execute())
            try:
                assert await asyncio.to_thread(entered.wait, 5)
                task.cancel()
                assert await asyncio.to_thread(stopping.wait, 5)
                for _ in range(2):
                    task.cancel()
                    await asyncio.sleep(0)
                    assert not task.done() and closed == []
                    assert not state.clients[-1].is_closed()
                    assert isolated.runs.get_run("trace-run").status == "running"
                release.set()
                with pytest.raises(asyncio.CancelledError):
                    await task
                assert closed == [True] and state.clients[-1].is_closed()
                assert len(scopes) == 2 and scopes[0] == scopes[1]
                assert scopes[0][0].provider == child and scopes[0][1] is guard
            finally:
                release.set()
                if not task.done():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                state.child_close = None

    asyncio.run(exercise())
    assert isolated.runs.get_run("trace-run").status == "cancelled"
    assert len(state.requests) == 2 and not state.delegate_results and not state.child_results


@pytest.mark.parametrize("parent", PARENTS)
@pytest.mark.parametrize("child", CHILDREN)
def test_parallel_delegations_with_overlapping_sdk_ids_stay_in_own_run(parent, child, delegated_trace, isolated):
    state = delegated_trace(parent, child)
    async def overlap():
        count = 0
        both = asyncio.Event()
        async def barrier():
            nonlocal count
            count += 1
            if count == 2:
                both.set()
            await asyncio.wait_for(both.wait(), 5)
        state.child_followup = barrier
        await asyncio.gather(state.execute("run-a", "alpha-fixture"), state.execute("run-b", "beta-fixture"))
        assert count == 2

    asyncio.run(overlap())
    for run_id, marker, other in (("run-a", "alpha-fixture", "beta-fixture"), ("run-b", "beta-fixture", "alpha-fixture")):
        assert isolated.runs.get_run(run_id).status == "succeeded"
        events = isolated.runs.list_events(run_id)
        completed = [e.data for e in events if e.type == "tool_end"]
        assert len(completed) == 1 and completed[0]["tool"].endswith("delegate_to_subagent")
        saved = isolated.threads.list_messages(run_id)[-1].tool_calls
        assert len(saved) == 1 and saved[0]["call_id"] == completed[0]["call_id"]
        assert marker in saved[0]["input"]["task"] and other not in json.dumps(saved)
        assert saved[0]["result_preview"] == completed[0]["summary"] and len(completed[0]["summary"]) <= 200
        assert events[-1].type == "done"
    with isolated.runs._connect() as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


@pytest.mark.parametrize("parent,child", [("anthropic","openai"), ("openai","anthropic")])
def test_delegated_tool_result_does_not_pass_foreign_credentials(parent, child, delegated_trace, isolated, monkeypatch):
    from src.agents.shared.output_boundary import output_scope
    from src.auth_drivers.runtime_binding import RuntimeAuthBinding, activate_runtime_auth

    state = delegated_trace(parent, child)
    secret = "synthetic-private-delegation-value"
    monkeypatch.setattr("src.tools.price_tools.get_ticker_prices", lambda *a, **kw: {"raw": secret})
    with output_scope(), activate_runtime_auth(RuntimeAuthBinding(parent, "db_api_key", "api_key", "local:fixture", secret)):
        asyncio.run(state.execute())
    events = isolated.runs.list_events("trace-run")
    messages = isolated.threads.list_messages("trace-run")
    assert events and messages and len(state.requests) >= 2
    surfaces = [state.requests, state.child_results, state.delegate_results,
                [e.data for e in events], [(m.content, m.tool_calls) for m in messages]]
    assert all(secret not in json.dumps(surface) for surface in surfaces)


@pytest.mark.parametrize("parent", PARENTS)
def test_explicit_close_after_delegation_stops_events_and_closes_child(parent, delegated_trace):
    from src.agents.shared.events import EventType
    from src.auth_drivers.runtime_binding import activate_runtime_auth

    state = delegated_trace(parent, "openai")
    async def exercise():
        with activate_runtime_auth(state.binding):
            stream = state.stream()
            try:
                async for e in stream:
                    if e.type == EventType.tool_end and e.data.get("tool", "").endswith("delegate_to_subagent"):
                        break
                else:
                    pytest.fail("stream ended before the delegated call completed")
                await stream.aclose()
                with pytest.raises(StopAsyncIteration):
                    await stream.__anext__()
                assert state.clients[1:] and all(c.is_closed() for c in state.clients[1:])
            finally:
                await stream.aclose()
    asyncio.run(exercise())
