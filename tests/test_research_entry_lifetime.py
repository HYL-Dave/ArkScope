"""Research completion and request ownership with a local tool and synthetic streams."""
import asyncio
import json

import pytest

from src import research_run_manager as manager
from src.agents.shared.events import AgentEvent, EventType
from src.api.routes import query
from src.auth_drivers.runtime_binding import RuntimeAuthBinding
from tests.test_research_runs import _seed_run, stores


@pytest.fixture
def research_case(stores):
    runs, threads = stores
    run = _seed_run(runs, threads, thread_id="fixture-thread", run_id="fixture-run")
    binding = RuntimeAuthBinding(run.provider, "db_api_key", run.auth_mode, run.credential_id,
                                 _api_key="synthetic-offline-key")
    return runs, threads, run, binding


def _events(ending):
    async def stream(**kwargs):
        yield AgentEvent(EventType.tool_end, {"tool": "calculate", "input": {"formula": "2+2"}, "summary": "4"})
        if ending == "cancel":
            raise asyncio.CancelledError
        if ending == "failure":
            yield AgentEvent(EventType.error, {"error": "Synthetic stream unavailable"})
        else:
            yield AgentEvent(EventType.done, {"answer": "The result is four.", "provider": "openai", "model": "gpt-6-luna"})
    return stream


def _assert_call(message):
    assert message.tool_calls == [{"name": "calculate", "input": {"formula": "2+2"}, "result_preview": "4"}]


@pytest.mark.parametrize("ending,status", [("success", "succeeded"), ("failure", "failed"), ("cancel", "cancelled")])
def test_general_terminal_persists_tool_and_replays_terminal(research_case, ending, status):
    runs, threads, run, binding = research_case
    task = manager.execute_research_run(run_id=run.id, run_store=runs, thread_store=threads,
        dal=object(), history=[], auth_binding=binding, stream_factory=_events(ending))
    if ending == "cancel":
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(task)
    else:
        asyncio.run(task)
    assert runs.get_run(run.id).status == status
    assert runs.list_events(run.id)[-1].type == ("done" if ending == "success" else "error")
    saved = threads.list_messages(run.thread_id)
    assert len(saved) == 2 and saved[-1].run_id == run.id
    assert saved[-1].is_error is (ending != "success")
    _assert_call(saved[-1])
    assert not runs.has_persistence_failure(run.id)


@pytest.mark.parametrize("entry", ["direct", "scheduled", "sse-2.3", "sse-2.4"])
def test_general_research_entries_finish_and_release_ownership(research_case, monkeypatch, entry):
    runs, threads, run, binding = research_case
    monkeypatch.setattr(query, "require_active_runtime_auth", lambda _: binding)
    monkeypatch.setattr(query, "_resolve_query_task_route", lambda *_: (run.model, run.effort))
    monkeypatch.setattr(query, "_require_live_model_auth", lambda *_: None)
    monkeypatch.setattr(query, "_require_client_compaction_compatibility", lambda *_: None)
    monkeypatch.setattr(query, "_resolve_personalization", lambda _: ("", {}))
    sent, dispatches = [], []

    def stream(**kwargs):
        dispatches.append(True)
        return _events("success")(**kwargs)

    monkeypatch.setattr(query, "_research_provider_stream", stream)

    async def send(message):
        sent.append(message)

    async def receive():
        await asyncio.Future()

    async def go():
        args = dict(run_id=run.id, run_store=runs, thread_store=threads, dal=object(), history=[], auth_binding=binding)
        if entry.startswith("sse-"):
            response = await query.query_agent_stream(query.QueryRequest(question="fixture question", provider=run.provider,
                thread_id=run.thread_id), dal=object(), store=threads)
            await response({"type": "http", "asgi": {"spec_version": entry.removeprefix("sse-")}}, receive, send)
        elif entry == "scheduled":
            await manager.schedule_research_run(**args)
        else:
            await manager.execute_research_run(**args, stream_factory=stream)
        await asyncio.sleep(0)
        assert run.id not in manager._TASKS

    asyncio.run(go())
    assert dispatches == [True]
    messages = threads.list_messages(run.thread_id)
    saved = messages[-1]
    assert not saved.is_error and saved.error_code is None and saved.content == "The result is four."
    _assert_call(saved)
    state = runs.get_run(run.id)
    if entry.startswith("sse-"):
        assert sent[0]["status"] == 200
        assert b"text/event-stream" in dict(sent[0]["headers"])[b"content-type"]
        assert sent[-1] == {"type": "http.response.body", "body": b"", "more_body": False}
        body = b"".join(m.get("body", b"") for m in sent).decode()
        assert [json.loads(f.removeprefix("data: "))["type"] for f in body.strip().split("\n\n")] == ["tool_end", "done"]
        assert state.status == "queued" and len(messages) == 3
    else:
        assert state.status == "succeeded" and state.started_at and state.completed_at
        assert len(messages) == 2 and saved.run_id == run.id
        assert [e.type for e in runs.list_events(run.id)] == ["tool_end", "done"]
    assert not runs.has_persistence_failure(run.id)
