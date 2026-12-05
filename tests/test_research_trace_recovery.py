"""Research trace identity and atomic recovery, independent of any data provider."""
import asyncio
from copy import deepcopy
import json

import pytest

from src.api.routes.research import cancel_research_run_route
from src.research_runs import ResearchRunStore
from src.research_threads import ResearchThreadStore
from src.research_tool_trace import accumulate_tool_calls
from tests.test_research_runs import _seed_run, stores


def call(identifier, value):
    return {"tool": "calculate", "call_id": identifier, "input": {"value": value}}


def row(identifier, value, result):
    return {"name": "calculate", "call_id": identifier, "input": {"value": value}, "result_preview": result}


def test_interleaved_repeated_and_anonymous_calls_keep_their_own_results():
    first, second = call("a", 1), call("b", 2)
    legacy = {"tool": "calculate", "input": {"value": 3}}
    events = [
        ("tool_start", first), ("tool_start", first), ("tool_start", legacy),
        ("tool_start", second), ("tool_end", {**second, "summary": "second"}),
        ("tool_end", {**call("c", 4), "summary": "end only"}),
        ("tool_end", {"tool": "calculate", "summary": "anonymous"}),
        ("tool_end", {**first, "summary": "first"}), ("tool_end", {**first, "summary": "wrong"}),
    ]
    original = deepcopy(events)
    rows = accumulate_tool_calls(events)
    assert rows == [
        row("a", 1, "first"), {"name": "calculate", "input": {"value": 3}, "result_preview": "anonymous"},
        row("b", 2, "second"), row("c", 4, "end only"),
    ]
    rows[0]["input"]["value"] = None
    assert events == original


@pytest.mark.parametrize("transport,expected", [
    ("mcp__ark__tool_calculate", "calculate"), ("tool_calculate", "calculate"),
    ("mcp__foreign__calculate", "mcp__foreign__calculate"), ("tool_tool_calculate", "tool_calculate"),
    ("prefix_tool_calculate", "prefix_tool_calculate"),
])
def test_only_owned_tool_prefixes_are_normalized(transport, expected):
    assert accumulate_tool_calls([("tool_end", {"tool": transport})])[0]["name"] == expected


@pytest.mark.parametrize("stop,code", [("restart", "run_interrupted"), ("no-task-cancel", "run_cancelled")])
def test_recovery_rebuilds_beyond_first_page_once(stores, stop, code):
    runs, threads = stores
    run = _seed_run(runs, threads, thread_id="thread", run_id="run")
    expected = []
    for i in range(301):
        data = call(str(i), i)
        runs.append_event(run.id, "tool_start", data)
        runs.append_event(run.id, "tool_end", {**data, "summary": str(i)})
        expected.append(row(str(i), i, str(i)))
    assert len(runs.list_events(run.id)) == 500
    runs, threads = ResearchRunStore(runs.db_path), ResearchThreadStore(threads.db_path)
    if stop == "restart":
        assert runs.reconcile_interrupted(thread_store=threads) == [run.id]
        assert runs.reconcile_interrupted(thread_store=threads) == []
    else:
        for _ in range(2):
            asyncio.run(cancel_research_run_route(run.id, run_store=runs, thread_store=threads))
    messages = threads.list_messages(run.thread_id)
    assert len(messages) == 2
    assert (messages[-1].error_code, messages[-1].tool_calls) == (code, expected)
    assert len(runs.list_events(run.id, after=500)) == 103


def test_partial_caller_trace_cannot_replace_a_durable_completion(stores):
    runs, threads = stores
    run = _seed_run(runs, threads, thread_id="thread", run_id="run")
    runs.append_event(run.id, "tool_end", {**call("saved", 2), "summary": "original"})
    runs.append_event(run.id, "tool_start", {"tool": "calculate", "call_id": "pending"})
    extra = {"name": "calculate", "input": {"value": 2}, "result_preview": "anonymous"}
    partial = [row("saved", 4, "wrong"), extra, row("pending", 8, "supplied")]
    runs.terminalize_error_with_message(thread_store=threads, run_id=run.id, status="cancelled",
        error="cancel", error_code="run_cancelled", tool_calls=partial)
    assert threads.list_messages(run.thread_id)[-1].tool_calls == [row("saved", 2, "original"), partial[2], extra]


def test_uncommitted_completion_and_terminal_message_rollback_together(stores):
    runs, threads = stores
    run = _seed_run(runs, threads, thread_id="thread", run_id="run")
    with runs._connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        runs._append_event_on_connection(connection, run.id, "tool_end", {**call("pending", 3), "summary": "three"})
        runs._terminalize_error_on_connection(connection, thread_store=threads, run_id=run.id,
            status="interrupted", error="restart", error_code="run_interrupted", expected_statuses=("queued",))
        saved = connection.execute("SELECT tool_calls_json FROM research_messages WHERE role='assistant'").fetchone()
        assert json.loads(saved[0]) == [row("pending", 3, "three")]
        assert runs.get_run(run.id).status == "queued" and len(threads.list_messages(run.thread_id)) == 1
        connection.rollback()
    assert runs.get_run(run.id).status == "queued"
    assert runs.list_events(run.id) == [] and len(threads.list_messages(run.thread_id)) == 1
