"""Provider-independent delegated tool results, cancellation and client ownership."""
import asyncio
import json

import httpx
import pytest

from src.agents.openai_agent.tools import create_openai_tools
from src.agents.shared.output_boundary import current_output_guard, output_scope
from src.auth_drivers.runtime_binding import activate_runtime_auth, current_runtime_auth
from tests.research_delegation_fixtures import CHILD_MODEL, DELEGATE, KEY, delegated
from tests.support.tool_output import unwrap
from tests.test_research_output_events import terminal
from tests.test_task_runtime_binding import add_key, isolated, response_json


@pytest.mark.parametrize("entry", ["parent", "sync-dispatch", "sync-tool", "openai-tool"])
def test_delegated_stored_tool_result_reaches_child_under_its_original_binding(delegated, monkeypatch, entry):
    from src.agents.anthropic_agent.tools import execute_tool
    from src.agents.shared.subagent import dispatch_subagent
    from agents.tool_context import ToolContext

    d = delegated
    d.name, d.arguments = "get_ticker_prices", {"ticker": "QXFIX"}
    row = {"synthetic": True, "values": [1, 2, 3]}
    calls = []
    def local(_dal, *args, **kw):
        calls.append((args, kw))
        return row
    monkeypatch.setattr("src.tools.price_tools.get_ticker_prices", local)
    async def sdk():
        tool = next(t for t in create_openai_tools(None) if t.name == "tool_delegate_to_subagent")
        args = json.dumps(DELEGATE)
        ctx = ToolContext(context=None, tool_name=tool.name, tool_call_id="delegate", tool_arguments=args)
        return unwrap(await tool.on_invoke_tool(ctx, args))
    with output_scope() as guard, activate_runtime_auth(d.binding):
        if entry == "parent":
            assert terminal(asyncio.run(d.parent()))["answer"] == "Parent complete."
            result = unwrap(d.parent_results[0]["content"])
        elif entry == "sync-dispatch":
            result = dispatch_subagent("deep_researcher", DELEGATE["task"], dal=object())
        elif entry == "sync-tool":
            result = unwrap(execute_tool("delegate_to_subagent", DELEGATE, object()))
        else:
            result = asyncio.run(sdk())
        assert len(calls) == 1
        assert [unwrap(item["content"]) for item in d.child_results] == [row]
        assert (result["provider"], result["model"], result["answer"], result["error"], result["tools_used"]) == (
            "anthropic", CHILD_MODEL, "Child complete.", None, [d.name])
        assert current_runtime_auth("anthropic") is d.binding and current_output_guard() is guard
        assert all(token == "Bearer " + KEY and binding is d.binding and scope is guard
                   for _, token, binding, scope in d.requests)
        child = [payload for payload, *_ in d.requests if payload["model"] == CHILD_MODEL]
        assert len(child) == 2
        for p in child:
            names = {t["name"] for t in p["tools"]}
            assert d.name in names and not ({"delegate_to_subagent", "web_browse"} & names)
        assert d.clients[-1].is_closed() and d.closed == [(d.binding, guard)]
    assert current_runtime_auth("anthropic") is None and current_output_guard() is None


@pytest.mark.parametrize("ending", ["success", "cancel-close", "cancel-close-error", "cancel-model-close-error"])
def test_parent_awaits_configured_openai_child_and_owns_client_close(
        delegated, isolated, monkeypatch, ending):
    from openai import AsyncOpenAI

    d = delegated
    cancel_close = ending != "success"
    model, key = "gpt-6-astra", "fixture-openai-child-key"
    d.settings.subagent_models["deep_researcher"] = model
    add_key(isolated.credentials, "openai", key)
    requests, clients, closing_scopes = [], [], []

    async def run():
        entered, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()
        model_entered = asyncio.Event()

        async def reply(request):
            requests.append(request)
            model_entered.set()
            if ending == "cancel-model-close-error":
                await asyncio.Event().wait()
            return httpx.Response(200, json=response_json(model))

        class Transport(httpx.MockTransport):
            async def aclose(self):
                closing_scopes.append((current_runtime_auth("openai"), current_output_guard()))
                entered.set()
                await release.wait()
                await super().aclose()
                finished.set()
                if ending.endswith("-error"):
                    raise OSError("fixture client-close failure")

        def construct(**kwargs):
            client = AsyncOpenAI(**kwargs, http_client=httpx.AsyncClient(transport=Transport(reply)))
            clients.append(client)
            add_key(isolated.credentials, "openai", "fixture-openai-replacement-key")
            return client

        monkeypatch.setattr("openai.AsyncOpenAI", construct)

        async def parent():
            with activate_runtime_auth(d.binding):
                return await d.parent()

        if not cancel_close:
            release.set()
        with output_scope() as guard:
            task = asyncio.create_task(parent())
            try:
                if ending == "cancel-model-close-error":
                    await asyncio.wait_for(model_entered.wait(), 3)
                    task.cancel()
                assert await asyncio.wait_for(entered.wait(), 3), "OpenAI child did not reach owned close"
                if cancel_close:
                    for _ in range(2):
                        if ending != "cancel-model-close-error":
                            task.cancel()
                        await asyncio.sleep(0)
                        assert not task.done(), "parent released protection before child client close joined"
                        assert not finished.is_set()
                        assert not d.parent_results
                    release.set()
                    with pytest.raises(asyncio.CancelledError):
                        await task
                    assert not d.parent_results
                else:
                    assert terminal(await task)["answer"] == "Parent complete."
                    result = unwrap(d.parent_results[0]["content"])
                    assert (result["answer"], result["model"], result["provider"], result["error"]) == (
                        "OK", model, "openai", None)
                assert finished.is_set() and clients[0].is_closed()
                assert len(closing_scopes) == 1
                child_binding, child_guard = closing_scopes[0]
                assert child_binding.provider == "openai" and child_guard is guard
                assert current_runtime_auth("anthropic") is None
                assert current_output_guard() is guard
            finally:
                release.set()
                if not task.done():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                for client in clients:
                    await client.close()

    asyncio.run(run())
    assert len(requests) == 1
    payload = json.loads(requests[0].content)
    assert requests[0].headers["authorization"] == "Bearer " + key
    assert payload["model"] == model and payload["reasoning"]["effort"] == "xhigh"
    assert "tool_get_ticker_prices" in {tool["name"] for tool in payload["tools"]}
    assert all(parent_key == f"Bearer {KEY}" for _, parent_key, *_ in d.requests)
