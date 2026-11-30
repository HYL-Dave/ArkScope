from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError

import pytest
from fastapi import HTTPException

from src.api.routes import query as q
from src.api.routes import research as r
from src.auth_drivers.live_resolver import LiveAuthResolution
from src.agents.shared.events import AgentEvent, EventType
from src.research_runs import ResearchRunStore
from src.research_threads import ResearchThreadStore
from src.auth_drivers.runtime_binding import RuntimeAuthBinding
from src.research_run_manager import execute_research_run as _execute_with_auth


async def _execute_test_run(**kwargs):
    """Supply synthetic auth to the executor's injected-stream contract tests."""
    run = kwargs["run_store"].get_run(kwargs["run_id"])
    kwargs["auth_binding"] = RuntimeAuthBinding(
        run.provider, "db_api_key", run.auth_mode or "api_key", run.credential_id,
        _api_key="test-executor-key",
    )
    return await _execute_with_auth(**kwargs)


@pytest.fixture()
def stores(tmp_path, monkeypatch):
    monkeypatch.setenv("ARKSCOPE_MARKET_DB", str(tmp_path / "market_data.db"))
    db = tmp_path / "profile_state.db"
    return ResearchRunStore(db), ResearchThreadStore(db)


def _seed_run(
    run_store,
    thread_store,
    *,
    thread_id,
    run_id,
    provider="openai",
    model="gpt-6-luna",
    effort="low",
):
    thread_store.ensure_thread(id=thread_id, title=f"Question {thread_id}")
    run = run_store.create_run(
        id=run_id,
        thread_id=thread_id,
        question=f"question {thread_id}",
        ticker=None,
        provider=provider,
        model=model,
        effort=effort,
        auth_mode="api_key",
        credential_id="local:test",
    )
    thread_store.append_message(
        thread_id=thread_id,
        run_id=run_id,
        role="user",
        content=f"question {thread_id}",
    )
    return run


def _pause_terminal_message(monkeypatch, thread_store, *, error_code):
    paused = threading.Event()
    release = threading.Event()
    original = thread_store._append_message_on_connection

    def pausing_append(conn, **kwargs):
        if kwargs.get("error_code") == error_code:
            paused.set()
            assert release.wait(timeout=5), "terminal message pause was not released"
        return original(conn, **kwargs)

    monkeypatch.setattr(thread_store, "_append_message_on_connection", pausing_append)
    return paused, release


def test_run_store_create_events_and_active_summary(stores):
    run_store, thread_store = stores
    thread_store.ensure_thread(id="t1", title="q", provider="openai", model="gpt-6-luna")

    run = run_store.create_run(
        id="r1", thread_id="t1", question="q", ticker=None,
        provider="openai", model="gpt-6-luna", effort="low",
        auth_mode="api_key", credential_id="local:3",
    )
    assert run.status == "queued"
    assert run_store.latest_active_for_thread("t1").id == "r1"
    assert list(run_store.get_runs(["r1", "missing", "r1"])) == ["r1"]
    with pytest.raises(ValueError, match="cannot exceed"):
        run_store.get_runs([f"run-{index}" for index in range(201)])

    e1 = run_store.append_event("r1", "thinking", {"turn": 1})
    e2 = run_store.append_event("r1", "done", {"answer": "ok"})
    assert (e1.seq, e2.seq) == (1, 2)
    assert [e.seq for e in run_store.list_events("r1", after=1)] == [2]

    run_store.mark_terminal("r1", "succeeded", token_usage={"total_tokens": 3})
    assert run_store.get_run("r1").status == "succeeded"
    assert run_store.latest_active_for_thread("t1") is None


def test_reconcile_interrupted_marks_orphaned_runs_terminal(stores):
    run_store, thread_store = stores
    thread_store.ensure_thread(id="t1", title="q")
    run_store.create_run(
        id="r1", thread_id="t1", question="q", ticker=None,
        provider="anthropic", model="claude-sonnet-5-5", effort=None,
        auth_mode="claude_code_oauth", credential_id="local:7",
    )

    changed = run_store.reconcile_interrupted(thread_store=thread_store)

    assert changed == ["r1"]
    got = run_store.get_run("r1")
    assert got.status == "interrupted"
    assert "interrupted" in (got.error or "")
    msgs = thread_store.list_messages("t1")
    assert msgs[-1].is_error is True
    assert "interrupted" in msgs[-1].content

    thread_store.ensure_thread(id="t2", title="q")
    run_store.create_run(
        id="r2",
        thread_id="t2",
        question="q",
        ticker=None,
        provider="openai",
        model="gpt-6-luna",
        effort="low",
        auth_mode="api_key",
        credential_id=None,
    )
    trace = {
        "profile_active": True,
        "assistant_stance": "complementary",
        "skill_mode": "off",
        "suggested_skills": [],
        "applied_skills": [],
        "context_snapshot": "exact context",
    }
    run_store.mark_running_with_personalization("r2", trace)

    assert run_store.reconcile_interrupted() == ["r2"]
    assert run_store.list_events("r2")[-1].data["personalization"] == trace

    malformed_traces = {
        "malformed-json": '{"profile_active":',
        "non-dict-json": '["profile_active", true]',
    }
    for run_id in malformed_traces:
        thread_store.ensure_thread(id=run_id, title="q")
        run_store.create_run(
            id=run_id,
            thread_id=run_id,
            question="q",
            ticker=None,
            provider="openai",
            model="gpt-6-luna",
            effort="low",
            auth_mode="api_key",
            credential_id=None,
        )
    with sqlite3.connect(run_store.db_path) as conn:
        conn.executemany(
            "UPDATE research_runs SET personalization_json = ? WHERE id = ?",
            [(value, run_id) for run_id, value in malformed_traces.items()],
        )
        raw_before = dict(
            conn.execute(
                "SELECT id, CAST(personalization_json AS BLOB) "
                "FROM research_runs WHERE id IN (?, ?)",
                tuple(malformed_traces),
            ).fetchall()
        )

    for run_id in malformed_traces:
        assert run_store.get_run(run_id).personalization is None
    assert set(run_store.reconcile_interrupted(thread_store=thread_store)) == set(
        malformed_traces
    )
    for run_id in malformed_traces:
        assert run_store.get_run(run_id).status == "interrupted"
        assert "personalization" not in run_store.list_events(run_id)[-1].data
    with sqlite3.connect(run_store.db_path) as conn:
        raw_after = dict(
            conn.execute(
                "SELECT id, CAST(personalization_json AS BLOB) "
                "FROM research_runs WHERE id IN (?, ?)",
                tuple(malformed_traces),
            ).fetchall()
        )
    assert raw_after == raw_before == {
        run_id: value.encode() for run_id, value in malformed_traces.items()
    }


def test_execute_run_records_events_and_persists_assistant(stores):
    execute_research_run = _execute_test_run

    run_store, thread_store = stores
    thread_store.ensure_thread(id="t1", title="q")
    thread_store.append_message(thread_id="t1", role="user", content="q")
    run_store.create_run(
        id="r1", thread_id="t1", question="q", ticker=None,
        provider="anthropic", model="claude-sonnet-5-5", effort="high",
        auth_mode="api_key", credential_id="local:2",
    )

    async def stream_factory(**kwargs):
        yield AgentEvent(EventType.tool_start, {"tool": "get_sa_feed", "input": {"ticker": "AAPL"}})
        yield AgentEvent(EventType.tool_end, {"tool": "get_sa_feed", "summary": "2 articles", "chars": 20})
        yield AgentEvent(EventType.done, {
            "answer": "answer", "provider": "anthropic", "model": "claude-sonnet-5-5",
            "tools_used": ["get_sa_feed"], "token_usage": {"total_tokens": 9},
        })

    asyncio.run(execute_research_run(
        run_id="r1", run_store=run_store, thread_store=thread_store,
        dal=object(), history=[], stream_factory=stream_factory,
    ))

    assert run_store.get_run("r1").status == "succeeded"
    assert [e.type for e in run_store.list_events("r1")] == ["tool_start", "tool_end", "done"]
    msgs = thread_store.list_messages("t1")
    assert [m.role for m in msgs] == ["user", "assistant"]
    assert msgs[-1].content == "answer"
    assert msgs[-1].effort == "high"
    assert msgs[-1].tool_calls == [{"name": "get_sa_feed", "input": {"ticker": "AAPL"}, "result_preview": "2 articles"}]


def test_execute_run_error_event_persists_error_assistant(stores):
    execute_research_run = _execute_test_run

    run_store, thread_store = stores
    thread_store.ensure_thread(id="t1", title="q")
    thread_store.append_message(thread_id="t1", role="user", content="q")
    run_store.create_run(
        id="r1", thread_id="t1", question="q", ticker=None,
        provider="openai", model="gpt-6-luna", effort="low",
        auth_mode="chatgpt_oauth", credential_id="local:9",
    )

    async def stream_factory(**kwargs):
        yield AgentEvent(EventType.error, {"error": "backend timeout", "provider": "openai", "model": "gpt-6-luna"})

    asyncio.run(execute_research_run(
        run_id="r1", run_store=run_store, thread_store=thread_store,
        dal=object(), history=[], stream_factory=stream_factory,
    ))

    assert run_store.get_run("r1").status == "failed"
    msgs = thread_store.list_messages("t1")
    assert msgs[-1].is_error is True
    assert msgs[-1].content == "backend timeout"
    assert msgs[-1].effort == "low"


@pytest.mark.parametrize("terminal", ["done", "error"])
@pytest.mark.parametrize("fault_at", ["message", "event", "status"])
def test_terminal_write_failure_never_publishes_a_partial_completion(
    stores, monkeypatch, terminal, fault_at,
):
    run_store, thread_store = stores
    _seed_run(run_store, thread_store, thread_id="atomic", run_id="atomic-run")
    owner, method = {
        "message": (thread_store, "_append_message_on_connection"),
        "event": (run_store, "_append_event_on_connection"),
        "status": (run_store, "_mark_terminal_on_connection"),
    }[fault_at]
    original = getattr(owner, method)
    injections = []

    def fail_after_write(*args, **kwargs):
        result = original(*args, **kwargs)
        if fault_at != "event" or args[2] in ("done", "error"):
            injections.append(fault_at)
            raise sqlite3.OperationalError("injected terminal write failure")
        return result

    monkeypatch.setattr(owner, method, fail_after_write)
    dispatches = []

    async def stream_factory(**kwargs):
        dispatches.append(kwargs)
        yield AgentEvent(EventType.tool_end, {"tool": "get_sa_feed", "call_id": "completed", "summary": "2 articles"})
        data = {"provider": "openai", "model": "gpt-6-luna", "token_usage": {"total_tokens": 7}}
        data.update({"answer": "Saved answer"} if terminal == "done" else {
            "error": "model declined", "code": "model_refusal",
        })
        yield AgentEvent(EventType(terminal), data)

    with pytest.raises(RuntimeError, match="run_persistence_failed"):
        asyncio.run(_execute_test_run(
            run_id="atomic-run", run_store=run_store, thread_store=thread_store,
            dal=object(), history=[], stream_factory=stream_factory,
        ))

    assert injections
    assert len(dispatches) == 1
    assert run_store.get_run("atomic-run").status == "running"
    assert [message.role for message in thread_store.list_messages("atomic")] == ["user"]
    assert [event.type for event in run_store.list_events("atomic-run")] == ["tool_end"]
    with pytest.raises(HTTPException) as failure:
        r.list_research_run_events("atomic-run", after=0, run_store=run_store)
    assert failure.value.status_code == 503
    assert failure.value.detail["code"] == "run_persistence_failed"
    assert "injected" not in str(failure.value.detail)

    # A fresh process cannot recover output that never committed. It must not
    # silently claim success or dispatch the provider again.
    reopened = ResearchRunStore(run_store.db_path)
    reopened_threads = ResearchThreadStore(thread_store.db_path)
    assert reopened.reconcile_interrupted(thread_store=reopened_threads) == ["atomic-run"]
    assert reopened.reconcile_interrupted(thread_store=reopened_threads) == []
    assert reopened.get_run("atomic-run").status == "interrupted"
    assert [event.type for event in reopened.list_events("atomic-run")] == ["tool_end", "error"]
    assert len(reopened_threads.list_messages("atomic")) == 2
    assert reopened_threads.list_messages("atomic")[-1].tool_calls[0]["call_id"] == "completed"
    assert len(dispatches) == 1


def _seed_legacy_completion(run_store, thread_store, *, terminal="done"):
    _seed_run(run_store, thread_store, thread_id="legacy", run_id="legacy-run")
    trace = {"profile_active": False, "assistant_stance": "off", "context_snapshot": "exact prompt"}
    run_store.mark_running_with_personalization("legacy-run", trace)
    tool_end = {"tool": "get_sa_feed", "call_id": "call-1", "input": {"ticker": "AAPL"}, "summary": "2 articles"}
    run_store.append_event("legacy-run", "tool_end", tool_end)
    data = {"provider": "openai", "model": "gpt-6-luna", "token_usage": {"total_tokens": 9}, "personalization": trace}
    if terminal == "done":
        data.update(answer="Saved answer", tools_used=["get_sa_feed"])
    else:
        data.update(error="model declined", code="model_refusal")
    event = run_store.append_event("legacy-run", terminal, data)
    message = thread_store.append_message(
        thread_id="legacy", run_id="legacy-run", role="assistant",
        content=data.get("answer", data.get("error")), provider=data["provider"], model=data["model"],
        effort="low", tools_used=data.get("tools_used"), token_usage=data["token_usage"],
        tool_calls=q.accumulate_tool_calls([("tool_end", tool_end)]),
        personalization=trace, is_error=terminal == "error", error_code=data.get("code"),
    )
    return event, message


@pytest.mark.parametrize("terminal,status", [("done", "succeeded"), ("error", "failed")])
@pytest.mark.parametrize("explicit_thread_store", [False, True])
def test_restart_finishes_exact_legacy_completion_without_duplicate_reply(stores, terminal, status, explicit_thread_store):
    run_store, thread_store = stores
    event, message = _seed_legacy_completion(run_store, thread_store, terminal=terminal)
    before_events = run_store.list_events("legacy-run")
    before_messages = thread_store.list_messages("legacy")
    run_store = ResearchRunStore(run_store.db_path)
    thread_store = ResearchThreadStore(thread_store.db_path)

    args = {"thread_store": thread_store} if explicit_thread_store else {}
    assert run_store.reconcile_interrupted(**args) == ["legacy-run"]
    assert run_store.reconcile_interrupted(**args) == []
    run = run_store.get_run("legacy-run")
    assert run.status == status
    assert run.token_usage == message.token_usage
    assert run.error_code == message.error_code
    assert run.completed_at == event.created_at
    assert run_store.list_events("legacy-run") == before_events
    assert thread_store.list_messages("legacy") == before_messages


@pytest.mark.parametrize("mismatch", [
    "missing_message", "missing_event", "foreign_thread", "answer", "provider", "model",
    "effort", "usage", "tools", "personalization", "duplicate_message", "later_event",
    "usage_number_type", "trace_number_type", "duplicate_terminal", "missing_receipt",
])
def test_restart_does_not_invent_completion_from_unverified_legacy_evidence(stores, mismatch):
    run_store, thread_store = stores
    event, message = _seed_legacy_completion(run_store, thread_store)
    thread_store.ensure_thread(id="foreign", title="Unrelated thread")
    with sqlite3.connect(run_store.db_path) as conn:
        if mismatch == "missing_message":
            conn.execute("DELETE FROM research_messages WHERE id = ?", (message.id,))
        elif mismatch == "missing_event":
            conn.execute("DELETE FROM research_run_events WHERE run_id = ? AND seq = ?", (event.run_id, event.seq))
        elif mismatch in {"foreign_thread", "answer", "provider", "model", "effort", "usage", "tools", "personalization", "usage_number_type", "trace_number_type"}:
            column, value = {
                "foreign_thread": ("thread_id", "foreign"), "answer": ("content", "different answer"),
                "provider": ("provider", "anthropic"), "model": ("model", "different-model"),
                "effort": ("effort", "high"), "usage": ("token_usage_json", '{"total_tokens":10}'),
                "tools": ("tool_calls_json", "[]"), "personalization": ("personalization_json", "{}"),
                "usage_number_type": ("token_usage_json", '{"total_tokens":9.0}'),
                "trace_number_type": ("personalization_json", json.dumps({**message.personalization, "profile_active": 0})),
            }[mismatch]
            conn.execute(f"UPDATE research_messages SET {column} = ? WHERE id = ?", (value, message.id))
        elif mismatch == "missing_receipt":
            conn.execute("UPDATE research_run_events SET data_json = ? WHERE run_id = ? AND seq = ?", (
                json.dumps({key: value for key, value in event.data.items() if key != "model"}), event.run_id, event.seq,
            ))
    if mismatch == "duplicate_message":
        thread_store.append_message(thread_id="legacy", run_id="legacy-run", role="assistant", content="second answer")
    elif mismatch == "later_event":
        run_store.append_event("legacy-run", "tool_start", {"tool": "unexpected"})
    elif mismatch == "duplicate_terminal":
        run_store.append_event("legacy-run", "done", event.data)
    before = thread_store.list_messages("legacy") + thread_store.list_messages("foreign")
    assistants = [message for message in before if message.role == "assistant"]

    assert run_store.reconcile_interrupted(thread_store=thread_store) == ["legacy-run"]
    assert run_store.reconcile_interrupted(thread_store=thread_store) == []
    assert (run_store.get_run("legacy-run").status, run_store.get_run("legacy-run").error_code) == (
        "interrupted", "run_completion_unverified",
    )
    after = thread_store.list_messages("legacy") + thread_store.list_messages("foreign")
    if assistants:
        assert after == before  # Do not rewrite a surviving answer or append a contradictory reply.
    else:
        assert len(after) == len(before) + 1
        assert after[-1].is_error and after[-1].error_code == "run_completion_unverified"
    assert run_store.list_events("legacy-run")[-1].data["code"] == "run_completion_unverified"


@pytest.mark.parametrize("terminal", ["done", "error"])
@pytest.mark.parametrize("crash_at", ["message", "event", "status", "before_commit", "after_commit"])
def test_restart_at_each_terminal_write_boundary_is_all_or_nothing(stores, monkeypatch, terminal, crash_at):
    run_store, thread_store = stores
    _seed_run(run_store, thread_store, thread_id="crash", run_id="crash-run")
    class ProcessStopped(BaseException):
        pass

    if crash_at in {"message", "event", "status"}:
        owner, method = {
            "message": (thread_store, "_append_message_on_connection"),
            "event": (run_store, "_append_event_on_connection"),
            "status": (run_store, "_mark_terminal_on_connection"),
        }[crash_at]
        original = getattr(owner, method)
        def crash_after_write(*args, **kwargs):
            original(*args, **kwargs)
            raise ProcessStopped()
        monkeypatch.setattr(owner, method, crash_after_write)
    else:
        class InterruptedCommit(sqlite3.Connection):
            def commit(self):
                row = self.execute("SELECT status FROM research_runs WHERE id = 'crash-run'").fetchone()
                if row is not None and row[0] in {"succeeded", "failed"}:
                    if crash_at == "after_commit":
                        super().commit()
                    raise ProcessStopped()
                return super().commit()
        def connect():
            conn = sqlite3.connect(run_store.db_path, factory=InterruptedCommit)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            return conn
        monkeypatch.setattr(run_store, "_connect", connect)

    dispatches = []
    async def stream_factory(**kwargs):
        dispatches.append(kwargs)
        yield AgentEvent(EventType(terminal), {
            "provider": "openai", "model": "gpt-6-luna",
            **({"answer": "Exact answer"} if terminal == "done" else {"error": "model declined", "code": "model_refusal"}),
        })

    with pytest.raises(ProcessStopped):
        asyncio.run(_execute_test_run(
            run_id="crash-run", run_store=run_store, thread_store=thread_store,
            dal=object(), history=[], stream_factory=stream_factory,
        ))
    reopened, threads = ResearchRunStore(run_store.db_path), ResearchThreadStore(thread_store.db_path)
    committed = crash_at == "after_commit"
    expected_status = ("succeeded" if terminal == "done" else "failed") if committed else "running"
    assert reopened.get_run("crash-run").status == expected_status
    assert [message.role for message in threads.list_messages("crash")] == (["user", "assistant"] if committed else ["user"])
    assert [event.type for event in reopened.list_events("crash-run")] == ([terminal] if committed else [])
    assert reopened.reconcile_interrupted(thread_store=threads) == ([] if committed else ["crash-run"])
    assert reopened.reconcile_interrupted(thread_store=threads) == []
    assert len(threads.list_messages("crash")) == 2
    assert len(dispatches) == 1


@pytest.mark.parametrize("terminal", ["done", "error"])
def test_next_turn_cannot_pass_terminal_commit_without_its_history(stores, monkeypatch, terminal):
    run_store, thread_store = stores
    _seed_run(run_store, thread_store, thread_id="race", run_id="race-run")
    contender, contender_threads = ResearchRunStore(run_store.db_path), ResearchThreadStore(thread_store.db_path)
    paused, release, entering = threading.Event(), threading.Event(), threading.Event()
    original = run_store._append_event_on_connection
    def pause(conn, run_id, kind, data, **kwargs):
        result = original(conn, run_id, kind, data, **kwargs)
        if kind in {"done", "error"}:
            paused.set()
            assert release.wait(5)
        return result
    monkeypatch.setattr(run_store, "_append_event_on_connection", pause)
    async def stream_factory(**kwargs):
        yield AgentEvent(EventType(terminal), {
            "provider": "openai", "model": "gpt-6-luna",
            **({"answer": "Committed answer"} if terminal == "done" else {"error": "model declined", "code": "model_refusal"}),
        })
    def complete():
        asyncio.run(_execute_test_run(
            run_id="race-run", run_store=run_store, thread_store=thread_store,
            dal=object(), history=[], stream_factory=stream_factory,
        ))
    def admit():
        entering.set()
        return contender.create_run_with_user_message(
            thread_store=contender_threads, new_thread_title=None, id="next", thread_id="race",
            question="next question", user_content="next question", user_tickers=None, ticker=None,
            provider="openai", model="gpt-6-luna", effort="low", auth_mode="api_key", credential_id="local:test",
        )
    with ThreadPoolExecutor(max_workers=2) as pool:
        writer = pool.submit(complete)
        try:
            assert paused.wait(5)
            snapshot = r.list_research_run_events("race-run", after=0, run_store=contender)
            assert snapshot["run"]["status"] == "running"
            assert snapshot["events"] == []
            assert len(contender_threads.list_messages("race")) == 1
            reader = pool.submit(admit)
            assert entering.wait(5)
            with pytest.raises(FutureTimeoutError):
                reader.result(timeout=0.05)
        finally:
            release.set()
        writer.result(timeout=5)
        new_run, history = reader.result(timeout=5)
    assert new_run.status == "queued"
    expected = [{"role": "user", "content": "question race"}]
    if terminal == "done":
        expected.append({"role": "assistant", "content": "Committed answer"})
    assert history == expected


def test_worker_late_events_and_done_cannot_overwrite_cancellation(stores):
    run_store, thread_store = stores
    _seed_run(run_store, thread_store, thread_id="late", run_id="late-run")
    async def stream_factory(**kwargs):
        await r.cancel_research_run_route("late-run", run_store=run_store, thread_store=thread_store)
        yield AgentEvent(EventType.tool_end, {"tool": "late_tool", "summary": "must not be published"})
        yield AgentEvent(EventType.done, {"answer": "late answer"})
    asyncio.run(_execute_test_run(
        run_id="late-run", run_store=run_store, thread_store=thread_store,
        dal=object(), history=[], stream_factory=stream_factory,
    ))
    assert run_store.get_run("late-run").status == "cancelled"
    assert [event.type for event in run_store.list_events("late-run")] == ["error"]
    assert len(thread_store.list_messages("late")) == 2
    assert thread_store.list_messages("late")[-1].is_error


def test_poll_reads_status_and_events_from_the_same_database_snapshot(stores, monkeypatch):
    run_store, thread_store = stores
    _seed_run(run_store, thread_store, thread_id="snapshot", run_id="snapshot-run")
    run_store.mark_running_with_personalization("snapshot-run", {})
    reader = ResearchRunStore(run_store.db_path)
    paused, release = threading.Event(), threading.Event()
    original_connect = reader._connect

    def connect():
        conn = original_connect()
        def before_events(sql):
            if sql.startswith("SELECT * FROM research_run_events"):
                paused.set()
                assert release.wait(5)
        conn.set_trace_callback(before_events)
        return conn
    monkeypatch.setattr(reader, "_connect", connect)
    with ThreadPoolExecutor(max_workers=1) as pool:
        polling = pool.submit(r.list_research_run_events, "snapshot-run", after=0, run_store=reader)
        try:
            assert paused.wait(5)
            run_store.terminalize_success_with_message(
                thread_store=thread_store, run_id="snapshot-run",
                done_data={"answer": "Atomic answer", "provider": "openai", "model": "gpt-6-luna"},
            )
        finally:
            release.set()
        snapshot = polling.result(timeout=5)
    assert snapshot["run"]["status"] == "running"
    assert snapshot["events"] == []
    current = r.list_research_run_events("snapshot-run", after=0, run_store=reader)
    assert current["run"]["status"] == "succeeded"
    assert [event["type"] for event in current["events"]] == ["done"]


def test_local_failure_observation_is_profile_scoped_and_clears_after_cancellation(stores, tmp_path):
    run_store, thread_store = stores
    _seed_run(run_store, thread_store, thread_id="scope", run_id="same-id")
    other_runs, other_threads = ResearchRunStore(tmp_path / "other.db"), ResearchThreadStore(tmp_path / "other.db")
    _seed_run(other_runs, other_threads, thread_id="scope", run_id="same-id")
    run_store.note_persistence_failure("same-id")
    with pytest.raises(HTTPException) as caught:
        r.get_research_run("same-id", run_store=run_store)
    assert caught.value.detail["code"] == "run_persistence_failed"
    assert r.get_research_run("same-id", run_store=other_runs)["run"]["status"] == "queued"
    asyncio.run(r.cancel_research_run_route("same-id", run_store=run_store, thread_store=thread_store))
    assert not run_store.has_persistence_failure("same-id")
    assert r.get_research_run("same-id", run_store=run_store)["run"]["status"] == "cancelled"
    assert other_runs.get_run("same-id").status == "queued"


def test_terminalization_is_idempotent_and_late_callbacks_cannot_recreate_a_deleted_thread(stores):
    from src.research_threads import ResearchThreadActiveError

    run_store, thread_store = stores
    _seed_run(run_store, thread_store, thread_id="owned", run_id="owned-run")
    with pytest.raises(ResearchThreadActiveError):
        thread_store.delete_thread("owned")
    run_store.mark_running_with_personalization("owned-run", {})
    kwargs = {"thread_store": thread_store, "run_id": "owned-run", "done_data": {
        "answer": "Original result", "provider": "openai", "model": "reported-model-revision",
        "tools_used": [], "token_usage": {"input_tokens": 19, "output_tokens": 3},
    }}
    run_store.terminalize_success_with_message(**kwargs)
    before = thread_store.list_messages("owned")
    run_store.terminalize_success_with_message(**{**kwargs, "done_data": {"answer": "late replacement"}})
    run_store.terminalize_error_with_message(
        thread_store=thread_store, run_id="owned-run", status="cancelled", error="late cancel", error_code="run_cancelled",
    )
    assert thread_store.list_messages("owned") == before
    assert before[-1].model == "reported-model-revision"
    assert before[-1].token_usage == kwargs["done_data"]["token_usage"]
    assert run_store.get_run("owned-run").model == "gpt-6-luna"
    assert [event.type for event in run_store.list_events("owned-run")] == ["done"]
    assert thread_store.delete_thread("owned")
    assert run_store.terminalize_success_with_message(**kwargs) is None
    assert run_store.append_running_event("owned-run", "tool_end", {"tool": "late"}) is None
    assert thread_store.get_thread("owned") is None
    assert thread_store.list_messages("owned") == []
    assert run_store.list_events("owned-run") == []


def test_success_retry_only_retries_local_storage_not_model_execution(stores, monkeypatch):
    run_store, thread_store = stores
    _seed_run(run_store, thread_store, thread_id="retry", run_id="retry-run")
    run_store.mark_running_with_personalization("retry-run", {})
    data = {"answer": "Retained output", "provider": "openai", "model": "reported-model", "token_usage": {"total_tokens": 5}}
    original = thread_store._append_message_on_connection
    def fail_once(*args, **kwargs):
        monkeypatch.setattr(thread_store, "_append_message_on_connection", original)
        raise sqlite3.OperationalError("injected local write failure")
    monkeypatch.setattr(thread_store, "_append_message_on_connection", fail_once)
    with pytest.raises(sqlite3.OperationalError):
        run_store.terminalize_success_with_message(thread_store=thread_store, run_id="retry-run", done_data=data)
    assert run_store.get_run("retry-run").status == "running"
    assert run_store.list_events("retry-run") == []
    run_store.terminalize_success_with_message(thread_store=thread_store, run_id="retry-run", done_data=data)
    assert run_store.get_run("retry-run").status == "succeeded"
    assert thread_store.list_messages("retry")[-1].content == "Retained output"
    assert len(thread_store.list_messages("retry")) == 2


@pytest.mark.parametrize("terminal", ["done", "error"])
def test_recovery_rollback_and_retry_preserve_legacy_output(stores, monkeypatch, terminal):
    run_store, thread_store = stores
    _seed_legacy_completion(run_store, thread_store, terminal=terminal)
    before_messages = thread_store.list_messages("legacy")
    before_events = run_store.list_events("legacy-run")
    original = run_store._mark_terminal_on_connection
    def fail_after_write(*args, **kwargs):
        original(*args, **kwargs)
        raise sqlite3.OperationalError("injected recovery failure")
    with monkeypatch.context() as patcher:
        patcher.setattr(run_store, "_mark_terminal_on_connection", fail_after_write)
        with pytest.raises(sqlite3.OperationalError):
            run_store.reconcile_interrupted(thread_store=thread_store)
    assert run_store.get_run("legacy-run").status == "running"
    assert thread_store.list_messages("legacy") == before_messages
    assert run_store.list_events("legacy-run") == before_events
    assert run_store.reconcile_interrupted(thread_store=thread_store) == ["legacy-run"]
    assert run_store.reconcile_interrupted(thread_store=thread_store) == []
    assert thread_store.list_messages("legacy") == before_messages
    assert run_store.list_events("legacy-run") == before_events


def test_already_terminal_historical_rows_are_not_repaired_without_a_separate_audit(stores):
    run_store, thread_store = stores
    _seed_run(run_store, thread_store, thread_id="historical", run_id="historical-run")
    run_store.append_event("historical-run", "done", {"answer": "legacy event without a message"})
    run_store.mark_terminal("historical-run", "succeeded")
    before = (run_store.get_run("historical-run"), run_store.list_events("historical-run"), thread_store.list_messages("historical"))
    assert run_store.reconcile_interrupted(thread_store=thread_store) == []
    assert before == (run_store.get_run("historical-run"), run_store.list_events("historical-run"), thread_store.list_messages("historical"))


def test_concurrent_thread_completions_do_not_exchange_answers_or_receipts(stores):
    run_store, thread_store = stores
    barrier = threading.Barrier(2)
    for name in ("first", "second"):
        _seed_run(run_store, thread_store, thread_id=name, run_id=name + "-run")
    workers = [(ResearchRunStore(run_store.db_path), ResearchThreadStore(thread_store.db_path)) for _ in range(2)]
    def finish(name, stores):
        runs, threads = stores
        async def stream_factory(**kwargs):
            barrier.wait(5)
            yield AgentEvent(EventType.tool_end, {"tool": "get_sa_feed", "call_id": name, "summary": name})
            yield AgentEvent(EventType.done, {
                "answer": name + " answer", "provider": "openai", "model": name + " reported model",
                "token_usage": {"total_tokens": len(name)},
            })
        asyncio.run(_execute_test_run(
            run_id=name + "-run", run_store=runs, thread_store=threads,
            dal=object(), history=[], stream_factory=stream_factory,
        ))
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(finish, name, worker) for name, worker in zip(("first", "second"), workers)]
        for future in futures:
            future.result(timeout=10)
    for name in ("first", "second"):
        message = thread_store.list_messages(name)[-1]
        assert message.content == name + " answer"
        assert message.model == name + " reported model"
        assert message.token_usage == {"total_tokens": len(name)}
        assert message.tool_calls[0]["call_id"] == name
        assert run_store.get_run(name + "-run").status == "succeeded"


def test_repeated_cancel_joins_cleanup_before_publishing_exactly_one_terminal(stores):
    run_store, thread_store = stores
    _seed_run(run_store, thread_store, thread_id="cancel", run_id="cancel-run")

    async def scenario():
        advancing, closing, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        closes = []
        class Stream:
            sent_tool = False
            def __aiter__(self):
                return self
            async def __anext__(self):
                if not self.sent_tool:
                    self.sent_tool = True
                    return AgentEvent(EventType.tool_end, {"tool": "get_sa_feed", "call_id": "finished", "summary": "retained"})
                advancing.set()
                await asyncio.Event().wait()
            async def aclose(self):
                closes.append("close")
                closing.set()
                await release.wait()

        task = asyncio.create_task(_execute_test_run(
            run_id="cancel-run", run_store=run_store, thread_store=thread_store,
            dal=object(), history=[], stream_factory=lambda **kwargs: Stream(),
        ))
        try:
            await asyncio.wait_for(advancing.wait(), 5)
            task.cancel()
            await asyncio.wait_for(closing.wait(), 5)
            for _ in range(3):
                task.cancel()
                await asyncio.sleep(0)
            assert not task.done()
            assert run_store.get_run("cancel-run").status == "running"
            assert [event.type for event in run_store.list_events("cancel-run")] == ["tool_end"]
        finally:
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 5)
        assert closes == ["close"]
    asyncio.run(scenario())
    assert run_store.get_run("cancel-run").status == "cancelled"
    assert [event.type for event in run_store.list_events("cancel-run")] == ["tool_end", "error"]
    assert len(thread_store.list_messages("cancel")) == 2
    assert thread_store.list_messages("cancel")[-1].tool_calls[0]["call_id"] == "finished"


@pytest.mark.parametrize("code", ["run_persistence_failed", "run_completion_unverified"])
def test_provider_error_cannot_claim_a_local_completion_failure(stores, code):
    run_store, thread_store = stores
    _seed_run(run_store, thread_store, thread_id="provider", run_id="provider-run")
    async def stream_factory(**kwargs):
        yield AgentEvent(EventType.error, {"error": "provider failure", "code": code})
    asyncio.run(_execute_test_run(
        run_id="provider-run", run_store=run_store, thread_store=thread_store,
        dal=object(), history=[], stream_factory=stream_factory,
    ))
    assert run_store.get_run("provider-run").error_code == "provider_call_failed"
    assert not run_store.has_persistence_failure("provider-run")
    assert r.get_research_run("provider-run", run_store=run_store)["run"]["status"] == "failed"


@pytest.mark.usefixtures("active_research_logins")
def test_create_run_route_persists_user_and_schedules_with_prior_history(stores, monkeypatch):
    run_store, thread_store = stores
    thread_store.ensure_thread(id="t1", title="prev")
    thread_store.append_message(thread_id="t1", role="user", content="prev q")
    thread_store.append_message(thread_id="t1", role="assistant", content="prev a")
    scheduled = {}

    def fake_schedule_research_run(**kwargs):
        scheduled.update(kwargs)

    monkeypatch.setattr(r, "schedule_research_run", fake_schedule_research_run)
    monkeypatch.setattr(r, "resolve_research_route", lambda provider: ("gpt-6-luna", "low"))
    monkeypatch.setattr(
        r,
        "resolve_live_auth",
        lambda provider: LiveAuthResolution(provider, "db_api_key", "local:3"),
    )

    req = r.ResearchRunCreate(
        thread_id="t1", question="follow up", ticker="AAPL",
        provider="openai", model=None, effort=None,
    )
    res = asyncio.run(r.create_research_run(
        req, dal=object(), thread_store=thread_store, run_store=run_store,
    ))

    run = res["run"]
    assert run["thread_id"] == "t1"
    assert run["status"] == "queued"
    assert run["model"] == "gpt-6-luna"
    assert run["effort"] == "low"
    assert run["auth_mode"] == "api_key"
    assert run["credential_id"] == "local:3"
    assert scheduled["run_id"] == run["id"]
    assert scheduled["history"] == [
        {"role": "user", "content": "prev q"},
        {"role": "assistant", "content": "prev a"},
    ]
    assert [m.content for m in thread_store.list_messages("t1")] == ["prev q", "prev a", "follow up"]


def test_threads_route_includes_active_run_summary(stores):
    run_store, thread_store = stores
    thread_store.ensure_thread(id="t1", title="q")
    run_store.create_run(
        id="r1", thread_id="t1", question="q", ticker=None,
        provider="anthropic", model="claude-sonnet-5-5", effort=None,
        auth_mode="claude_code_oauth", credential_id="local:7",
    )

    res = r.list_research_threads(limit=50, store=thread_store, run_store=run_store)

    assert res["threads"][0]["active_run"]["id"] == "r1"
    assert res["threads"][0]["active_run"]["status"] == "queued"


def test_run_events_route_replays_after_seq(stores):
    run_store, thread_store = stores
    thread_store.ensure_thread(id="t1", title="q")
    run_store.create_run(
        id="r1", thread_id="t1", question="q", ticker=None,
        provider="openai", model="gpt-6-luna", effort="low",
        auth_mode="api_key", credential_id="local:3",
    )
    run_store.append_event("r1", "text", {"content": "a"})
    run_store.append_event(
        "r1",
        "done",
        {
            "answer": "ok",
            "personalization": {
                "profile_active": True,
                "assistant_stance": "complementary",
                "skill_mode": "off",
                "suggested_skills": [],
                "applied_skills": [],
                "context_snapshot": "closed context",
                "freeform_notes": "private note",
                "credential_id": "nested-secret",
            },
        },
    )

    res = r.list_research_run_events("r1", after=1, run_store=run_store)

    assert res["run"]["id"] == "r1"
    assert [(e["seq"], e["type"]) for e in res["events"]] == [(2, "done")]
    assert res["events"][0]["data"] == {
        "answer": "ok",
        "personalization": {
            "profile_active": True,
            "assistant_stance": "complementary",
            "skill_mode": "off",
            "suggested_skills": [],
            "applied_skills": [],
            "context_snapshot": "closed context",
        },
    }
    assert "private note" not in str(res["events"])
    assert "nested-secret" not in str(res["events"])


def test_run_events_route_reports_more_events_before_terminal_page(stores):
    run_store, thread_store = stores
    thread_store.ensure_thread(id="t1", title="q")
    run_store.create_run(
        id="r1", thread_id="t1", question="q", ticker=None,
        provider="openai", model="gpt-6-astra", effort="xhigh",
        auth_mode="api_key", credential_id="local:3",
    )
    for i in range(500):
        run_store.append_event("r1", "text", {"content": str(i)})
    run_store.append_event("r1", "done", {"answer": "ok"})
    run_store.mark_terminal("r1", "succeeded")

    first = r.list_research_run_events("r1", after=0, run_store=run_store)
    second = r.list_research_run_events("r1", after=500, run_store=run_store)

    assert first["run"]["status"] == "succeeded"
    assert len(first["events"]) == 500
    assert first["events"][-1]["seq"] == 500
    assert first["has_more"] is True
    assert [(e["seq"], e["type"]) for e in second["events"]] == [(501, "done")]
    assert second["has_more"] is False


def test_http_stop_waits_for_provider_cleanup_and_returns_durable_cancellation(stores, monkeypatch):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from src import research_run_manager as manager

    run_store, thread_store = stores
    _seed_run(run_store, thread_store, thread_id="stop-thread", run_id="stop-run")
    app = FastAPI()
    app.include_router(r.router)
    app.dependency_overrides[r.get_run_store] = lambda: run_store
    app.dependency_overrides[r.get_thread_store] = lambda: thread_store

    async def exercise():
        started, draining, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        owner = threading.get_ident()
        callers = []

        async def provider(**_kwargs):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                draining.set()
                await release.wait()
            yield AgentEvent(EventType.done, {"answer": "should not be published"})

        class ObservedTask(asyncio.Task):
            def cancel(self, *args, **kwargs):
                callers.append(threading.get_ident())
                # Record a cross-thread attempt without corrupting the test loop.
                if callers[-1] != owner:
                    self.get_loop().call_soon_threadsafe(super().cancel)
                    return True
                return super().cancel(*args, **kwargs)

        worker = ObservedTask(_execute_test_run(
            run_id="stop-run", run_store=run_store, thread_store=thread_store,
            dal=object(), history=[], stream_factory=provider,
        ))
        monkeypatch.setitem(manager._TASKS, "stop-run", worker)
        try:
            await asyncio.wait_for(started.wait(), 5)
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                endpoint = "/research/runs/stop-run"
                stop = asyncio.create_task(client.post(endpoint + "/cancel"))
                try:
                    await asyncio.wait_for(draining.wait(), 5)
                    running = (await client.get(endpoint)).json()["run"]
                    assert running["status"] == "running"
                    assert callers == [owner]
                    assert not stop.done()
                finally:
                    release.set()
                    response = await asyncio.wait_for(stop, 5)
                assert response.status_code == 200
                assert response.json()["run"]["status"] == "cancelled"
                assert (await client.post(endpoint + "/cancel")).json()["run"]["status"] == "cancelled"
        finally:
            release.set()
            if not worker.done() and not draining.is_set():
                worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

    asyncio.run(exercise())
    assert run_store.get_run("stop-run").error_code == "run_cancelled"
    assert [m.error_code for m in thread_store.list_messages("stop-thread") if m.is_error] == ["run_cancelled"]


def test_disconnected_and_repeated_stop_do_not_interrupt_worker_cleanup(monkeypatch):
    from src import research_run_manager as manager

    async def exercise():
        started, closing, release, cleaned = (asyncio.Event() for _ in range(4))

        async def worker():
            try:
                started.set()
                await asyncio.Event().wait()
            finally:
                closing.set()
                await release.wait()
                cleaned.set()

        task = asyncio.create_task(worker())
        monkeypatch.setitem(manager._TASKS, "stop-twice", task)
        await asyncio.wait_for(started.wait(), 5)
        first = asyncio.create_task(manager.cancel_research_run("stop-twice"))
        try:
            await asyncio.wait_for(closing.wait(), 5)
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            second = asyncio.create_task(manager.cancel_research_run("stop-twice"))
            await asyncio.sleep(0)
            release.set()
            assert await asyncio.wait_for(second, 5)
            assert cleaned.is_set()
        finally:
            release.set()
            if not closing.is_set():
                task.cancel()
            await asyncio.gather(first, task, return_exceptions=True)

    asyncio.run(exercise())


def test_cancel_run_route_terminalizes_when_no_in_memory_task(stores):
    run_store, thread_store = stores
    thread_store.ensure_thread(id="t1", title="q")
    run_store.create_run(
        id="r1", thread_id="t1", question="q", ticker=None,
        provider="openai", model="gpt-6-luna", effort="low",
        auth_mode="api_key", credential_id="local:3",
    )
    res = asyncio.run(r.cancel_research_run_route(
        "r1", run_store=run_store, thread_store=thread_store
    ))

    assert res["run"]["status"] == "cancelled"
    assert run_store.get_run("r1").status == "cancelled"
    assert run_store.list_events("r1")[-1].type == "error"


# ─── P2.8 Slice 3: semantic selection + typed terminal outcomes ─────────────


def test_latest_successful_selection_preserves_null_legacy_effort(stores):
    run_store, thread_store = stores
    _seed_run(
        run_store,
        thread_store,
        thread_id="selection",
        run_id="success",
        provider="anthropic",
        model="claude-sonnet-5-5",
        effort=None,
    )
    run_store.mark_terminal("success", "succeeded")
    run_store.create_run(
        id="failed",
        thread_id="selection",
        question="failed",
        ticker=None,
        provider="openai",
        model="gpt-6-luna",
        effort="high",
        auth_mode="api_key",
        credential_id=None,
    )
    run_store.mark_terminal("failed", "failed", error="failed")
    run_store.create_run(
        id="active",
        thread_id="selection",
        question="active",
        ticker=None,
        provider="openai",
        model="gpt-6.1-sol",
        effort="xhigh",
        auth_mode="api_key",
        credential_id=None,
    )

    selection = run_store.latest_successful_for_thread("selection")

    assert selection is not None
    assert (selection.provider, selection.model, selection.effort) == (
        "anthropic",
        "claude-sonnet-5-5",
        None,
    )


def test_latest_successful_selection_orders_by_completion_then_id(stores):
    run_store, thread_store = stores
    thread_store.ensure_thread(id="selection-order", title="selection")
    for run_id, model in (("a-run", "gpt-6-luna"), ("z-run", "gpt-6.1-sol")):
        run_store.create_run(
            id=run_id,
            thread_id="selection-order",
            question=run_id,
            ticker=None,
            provider="openai",
            model=model,
            effort="high",
            auth_mode="api_key",
            credential_id=None,
        )
        run_store.mark_terminal(run_id, "succeeded")
    with sqlite3.connect(run_store.db_path) as conn:
        conn.execute(
            "UPDATE research_runs SET completed_at = ? WHERE id IN (?, ?)",
            ("2026-07-18T06:00:00+00:00", "a-run", "z-run"),
        )

    selection = run_store.latest_successful_for_thread("selection-order")

    assert selection is not None
    assert selection.model == "gpt-6.1-sol"


@pytest.mark.parametrize("effort", ["default", "none"])
def test_create_research_run_rejects_ambiguous_effort_before_persistence(
    stores, monkeypatch, effort
):
    run_store, thread_store = stores
    persisted = []
    scheduled = []

    def should_not_persist(**kwargs):
        persisted.append(kwargs)
        raise AssertionError("ambiguous effort must not be persisted")

    monkeypatch.setattr(run_store, "create_run_with_user_message", should_not_persist)
    monkeypatch.setattr(r, "schedule_research_run", lambda **kwargs: scheduled.append(kwargs))

    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            r.create_research_run(
                r.ResearchRunCreate(
                    question="ambiguous effort", provider="openai",
                    model="gpt-6-luna", effort=effort,
                ),
                dal=object(), thread_store=thread_store, run_store=run_store,
            )
        )

    assert exc.value.status_code == 422
    assert persisted == []
    assert scheduled == []


@pytest.mark.parametrize(
    ("provider", "model", "effort"),
    [
        ("openai", "gpt-6-luna", "xhigh"),
        ("anthropic", "claude-opus-5-5", "xhigh"),
    ],
)
@pytest.mark.usefixtures("active_research_logins")
def test_implicit_current_research_route_persists_explicit_effort(
    stores, monkeypatch, provider, model, effort
):
    run_store, thread_store = stores
    scheduled = []
    monkeypatch.setattr(r, "resolve_research_route", lambda selected: (model, effort))
    monkeypatch.setattr(r, "schedule_research_run", lambda **kwargs: scheduled.append(kwargs))
    monkeypatch.setattr(r, "_resolve_auth_metadata", lambda selected: ("api_key", "local:test"))

    response = asyncio.run(
        r.create_research_run(
            r.ResearchRunCreate(question="implicit current", provider=provider),
            dal=object(), thread_store=thread_store, run_store=run_store,
        )
    )

    assert (response["run"]["model"], response["run"]["effort"]) == (model, effort)
    assert run_store.get_run(response["run"]["id"]).effort == effort
    assert len(scheduled) == 1


def test_unregistered_oauth_model_research_is_rejected_before_persistence_or_schedule(
    stores, monkeypatch
):
    run_store, thread_store = stores
    scheduled = []
    monkeypatch.setattr(
        r, "_resolve_auth_metadata", lambda _provider: ("claude_code_oauth", "local:51")
    )
    monkeypatch.setattr(
        r, "schedule_research_run", lambda **kwargs: scheduled.append(kwargs)
    )

    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            r.create_research_run(
                r.ResearchRunCreate(
                    question="new research",
                    provider="anthropic",
                    model="claude-fixture-unlisted-1",
                    effort="low",
                ),
                dal=object(),
                thread_store=thread_store,
                run_store=run_store,
            )
        )

    assert exc.value.status_code == 422
    assert exc.value.detail == {"code": "model_not_in_registry", "field": "model"}
    assert thread_store.list_threads() == []
    assert scheduled == []


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.usefixtures("active_research_logins")
def test_fable_5_2_client_compaction_admission_precedes_research_persistence(
    stores, monkeypatch, enabled
):
    from types import SimpleNamespace

    run_store, thread_store = stores
    scheduled = []
    monkeypatch.setattr(
        r, "_resolve_auth_metadata", lambda _provider: ("api_key", "local:51")
    )
    monkeypatch.setattr(
        "src.agents.config.get_agent_config",
        lambda: SimpleNamespace(compaction_enabled=enabled),
    )
    monkeypatch.setattr(
        r, "schedule_research_run", lambda **kwargs: scheduled.append(kwargs)
    )
    request = r.ResearchRunCreate(
        question="compaction boundary",
        provider="anthropic",
        model="claude-fable-5-2",
        effort="low",
    )

    if enabled:
        with pytest.raises(HTTPException) as exc:
            asyncio.run(
                r.create_research_run(
                    request,
                    dal=object(),
                    thread_store=thread_store,
                    run_store=run_store,
                )
            )
        assert exc.value.status_code == 422
        assert exc.value.detail["code"] == "model_client_compaction_incompatible"
        assert "Disable client-side compaction" in exc.value.detail["message"]
        assert thread_store.list_threads() == []
        assert scheduled == []
    else:
        response = asyncio.run(
            r.create_research_run(
                request,
                dal=object(),
                thread_store=thread_store,
                run_store=run_store,
            )
        )
        assert response["run"]["model"] == "claude-fable-5-2"
        assert len(scheduled) == 1


@pytest.mark.parametrize("legacy_effort", ["default", "none"])
def test_legacy_research_route_remains_readable_but_cannot_start_new_run(
    stores, monkeypatch, legacy_effort
):
    run_store, thread_store = stores
    thread_store.ensure_thread(id="legacy-thread", title="legacy")
    run_store.create_run(
        id="legacy", thread_id="legacy-thread", question="legacy", ticker=None,
        provider="openai", model="gpt-6-luna", effort=legacy_effort,
        auth_mode="api_key", credential_id=None,
    )
    assert run_store.get_run("legacy").effort == legacy_effort
    monkeypatch.setattr(r, "resolve_research_route", lambda provider: ("gpt-6-luna", legacy_effort))
    monkeypatch.setattr(r, "schedule_research_run", lambda **kwargs: (_ for _ in ()).throw(AssertionError("must not schedule")))

    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            r.create_research_run(
                r.ResearchRunCreate(question="new", provider="openai"),
                dal=object(), thread_store=thread_store, run_store=run_store,
            )
        )

    assert exc.value.status_code == 422
    assert run_store.get_run("legacy").effort == legacy_effort


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
@pytest.mark.parametrize("selected", ["", "gpt-fixture-unlisted-23-20260919"])
def test_unset_research_selection_rejects_before_cross_provider_auth(
    stores, monkeypatch, provider, selected
):
    from src.agents import config as config_module
    from src.model_route_store import ModelRouteStore

    run_store, thread_store = stores
    routes = ModelRouteStore(run_store.db_path)
    routes.set("ai_research", "openai", selected, "default")
    monkeypatch.setattr(config_module, "_default_route_store", lambda: routes)
    monkeypatch.setattr(r, "require_active_runtime_auth", lambda *_: pytest.fail("must not capture auth"))
    monkeypatch.setattr(r, "schedule_research_run", lambda **_: pytest.fail("must not schedule"))

    with pytest.raises(HTTPException) as exc:
        asyncio.run(r.create_research_run(
            r.ResearchRunCreate(thread_id="unset-route", question="q", provider=provider),
            dal=object(), thread_store=thread_store, run_store=run_store,
        ))
    assert exc.value.status_code == 422
    assert exc.value.detail == {"code": "model_not_in_registry" if selected else "model_required", "field": "model"}
    assert thread_store.get_thread("unset-route") is None


def test_retired_fable_5_run_remains_readable_with_exact_effort(stores):
    run_store, thread_store = stores
    thread_store.ensure_thread(id="fable-history", title="historical Fable run")
    run_store.create_run(
        id="fable-history-run",
        thread_id="fable-history",
        question="historical question",
        ticker=None,
        provider="anthropic",
        model="claude-fixture-unlisted-2",
        effort="max",
        auth_mode="api_key",
        credential_id="local:historical",
    )

    stored = run_store.get_run("fable-history-run")

    assert stored is not None
    assert (stored.provider, stored.model, stored.effort) == (
        "anthropic",
        "claude-fixture-unlisted-2",
        "max",
    )


@pytest.mark.usefixtures("active_research_logins")
def test_real_legacy_route_resolution_rejects_until_the_stored_route_is_corrected(
    stores, monkeypatch
):
    from src.agents import config as config_module
    from src.agents.config import AgentConfig
    from src.model_route_store import ModelRouteStore

    run_store, thread_store = stores
    route_store = ModelRouteStore(run_store.db_path)
    for env_name in (
        "ARKSCOPE_AI_RESEARCH_PROVIDER",
        "ARKSCOPE_AI_RESEARCH_MODEL",
        "ARKSCOPE_AI_RESEARCH_EFFORT",
    ):
        monkeypatch.delenv(env_name, raising=False)
    monkeypatch.setattr(config_module, "_default_route_store", lambda: route_store)
    monkeypatch.setattr(config_module, "get_agent_config", lambda: AgentConfig())

    persisted = []
    scheduled = []
    original_create = run_store.create_run_with_user_message

    def record_create(**kwargs):
        persisted.append(kwargs)
        return original_create(**kwargs)

    monkeypatch.setattr(run_store, "create_run_with_user_message", record_create)
    monkeypatch.setattr(r, "schedule_research_run", lambda **kwargs: scheduled.append(kwargs))
    monkeypatch.setattr(r, "_resolve_auth_metadata", lambda provider: ("api_key", "local:test"))
    request = r.ResearchRunCreate(question="real resolver", provider="openai")

    route_store.set("ai_research", "openai", "gpt-fixture-unlisted-20", "default")
    with pytest.raises(HTTPException) as retired:
        asyncio.run(r.create_research_run(
            request, dal=object(), thread_store=thread_store, run_store=run_store,
        ))
    assert retired.value.detail == {"code": "model_not_in_registry", "field": "model"}
    assert route_store.get("ai_research").model == "gpt-fixture-unlisted-20"

    route_store.set("ai_research", "openai", "gpt-6-luna", "default")
    with pytest.raises(HTTPException) as incomplete:
        asyncio.run(r.create_research_run(
            request, dal=object(), thread_store=thread_store, run_store=run_store,
        ))
    assert incomplete.value.detail == {"code": "effort_required", "field": "effort"}
    assert persisted == []
    assert scheduled == []

    route_store.set("ai_research", "openai", "gpt-6-luna", "xhigh")
    response = asyncio.run(r.create_research_run(
        request, dal=object(), thread_store=thread_store, run_store=run_store,
    ))

    assert (response["run"]["model"], response["run"]["effort"]) == (
        "gpt-6-luna", "xhigh",
    )
    assert len(persisted) == 1
    assert len(scheduled) == 1


@pytest.mark.usefixtures("active_research_logins")
def test_openai_explicit_effort_persists_and_reaches_wire(stores, monkeypatch):
    run_store, thread_store = stores
    scheduled = {}
    monkeypatch.setattr(r, "schedule_research_run", lambda **kwargs: scheduled.update(kwargs))
    monkeypatch.setattr(r, "_resolve_auth_metadata", lambda provider: ("api_key", "local:test"))

    response = asyncio.run(
        r.create_research_run(
            r.ResearchRunCreate(
                question="explicit effort",
                provider="openai",
                model="gpt-6-luna",
                effort="high",
            ),
            dal=object(),
            thread_store=thread_store,
            run_store=run_store,
        )
    )
    run = run_store.get_run(response["run"]["id"])
    assert run is not None and run.effort == "high"

    captured = {}
    sentinel = object()

    def fake_openai_stream(**kwargs):
        captured.update(kwargs)
        return sentinel

    monkeypatch.setattr(
        "src.auth_drivers.live_resolver.resolve_live_auth",
        lambda provider: LiveAuthResolution(provider, "db_api_key", "local:test"),
    )
    monkeypatch.setattr("src.agents.openai_agent.agent.run_query_stream", fake_openai_stream)
    result = q._research_provider_stream(
        provider="openai",
        question="q",
        model=run.model,
        effort=run.effort,
        dal=object(),
        history=[],
    )

    assert result is sentinel
    assert captured["reasoning_effort"] == "high"

    subscription_captured = {}
    subscription_sentinel = object()

    def fake_openai_subscription_stream(**kwargs):
        subscription_captured.update(kwargs)
        return subscription_sentinel

    monkeypatch.setattr(q, "_openai_subscription_stream", fake_openai_subscription_stream)
    monkeypatch.setattr(
        "src.auth_drivers.live_resolver.resolve_live_auth",
        lambda provider: LiveAuthResolution(
            provider, "oauth_driver_unwired", "local:subscription"
        ),
    )
    subscription_result = q._research_provider_stream(
        provider="openai",
        question="q",
        model=run.model,
        effort=run.effort,
        dal=object(),
        history=[],
    )

    assert subscription_result is subscription_sentinel
    assert subscription_captured["effort"] == "high"


@pytest.mark.usefixtures("active_research_logins")
def test_anthropic_explicit_effort_persists_and_reaches_wire(stores, monkeypatch):
    run_store, thread_store = stores
    monkeypatch.setattr(r, "schedule_research_run", lambda **kwargs: None)
    monkeypatch.setattr(r, "_resolve_auth_metadata", lambda provider: ("api_key", "local:test"))

    response = asyncio.run(
        r.create_research_run(
            r.ResearchRunCreate(
                question="explicit effort",
                provider="anthropic",
                model="claude-opus-5-5",
                effort="high",
            ),
            dal=object(),
            thread_store=thread_store,
            run_store=run_store,
        )
    )
    run = run_store.get_run(response["run"]["id"])
    assert run is not None and run.effort == "high"

    captured = {}
    sentinel = object()

    def fake_anthropic_stream(**kwargs):
        captured.update(kwargs)
        return sentinel

    monkeypatch.setattr(
        "src.auth_drivers.live_resolver.resolve_live_auth",
        lambda provider: LiveAuthResolution(provider, "db_api_key", "local:test"),
    )
    monkeypatch.setattr(
        "src.agents.anthropic_agent.agent.run_query_stream", fake_anthropic_stream
    )
    result = q._research_provider_stream(
        provider="anthropic",
        question="q",
        model=run.model,
        effort=run.effort,
        dal=object(),
        history=[],
    )

    assert result is sentinel
    assert captured["effort"] == "high"

    subscription_captured = {}
    subscription_sentinel = object()

    def fake_anthropic_subscription_stream(**kwargs):
        subscription_captured.update(kwargs)
        return subscription_sentinel

    monkeypatch.setattr(
        q,
        "_anthropic_subscription_stream",
        fake_anthropic_subscription_stream,
    )
    monkeypatch.setattr(
        "src.auth_drivers.live_resolver.resolve_live_auth",
        lambda provider: LiveAuthResolution(
            provider, "oauth_driver_unwired", "local:subscription"
        ),
    )
    subscription_result = q._research_provider_stream(
        provider="anthropic",
        question="q",
        model=run.model,
        effort=run.effort,
        dal=object(),
        history=[],
    )

    assert subscription_result is subscription_sentinel
    assert subscription_captured["effort"] == "high"


def test_shared_research_dispatch_rejects_unregistered_oauth_model_before_driver(
    monkeypatch,
):
    calls = []
    monkeypatch.setattr(
        "src.auth_drivers.live_resolver.resolve_live_auth",
        lambda provider: LiveAuthResolution(
            provider, "oauth_driver_unwired", "local:subscription"
        ),
    )
    monkeypatch.setattr(
        q,
        "_anthropic_subscription_stream",
        lambda **kwargs: calls.append(kwargs) or object(),
    )

    with pytest.raises(ValueError) as exc:
        q._research_provider_stream(
            provider="anthropic",
            question="q",
            model="claude-fixture-unlisted-1",
            effort="low",
            dal=object(),
            history=[],
        )

    assert exc.value.args[0] == {"code": "model_not_in_registry", "field": "model"}
    assert calls == []


@pytest.mark.parametrize('auth_mode', ['api_key', 'claude_code_oauth'])
def test_fable52_research_records_and_dispatches_selected_channel(stores, monkeypatch, auth_mode):
    from src.auth_drivers.runtime_binding import activate_runtime_auth

    model = 'claude-fable-5-2'
    source = 'db_api_key' if auth_mode == 'api_key' else 'oauth_driver_unwired'
    binding = RuntimeAuthBinding('anthropic', source, auth_mode, 'local:test', _api_key='synthetic')
    monkeypatch.setattr(r, 'require_active_runtime_auth', lambda _: binding)
    scheduled, dispatched = [], []
    monkeypatch.setattr(r, 'schedule_research_run', lambda **kw: scheduled.append(kw))
    async def answer(**kw):
        dispatched.append(kw)
        yield AgentEvent(EventType.done, {'answer': 'OK'})
    target = ('src.agents.anthropic_agent.agent.run_query_stream'
              if auth_mode == 'api_key' else 'src.api.routes.query._anthropic_subscription_stream')
    monkeypatch.setattr(target, answer)
    run_store, thread_store = stores
    request = r.ResearchRunCreate(question='Synthetic', provider='anthropic', model=model, effort='high')
    with activate_runtime_auth(binding):
        created = asyncio.run(r.create_research_run(request, dal=object(), thread_store=thread_store, run_store=run_store))
        saved = run_store.get_run(created['run']['id'])
        assert saved.auth_mode == auth_mode and saved.model == model
        assert len(scheduled) == 1
        assert q._resolve_query_task_route(q.QueryRequest(
            question='Synthetic', provider='anthropic', model=model, effort='high'), 'anthropic') == (model, 'high')
        async def run():
            return [event async for event in q._research_provider_stream(
                provider='anthropic', question='Synthetic', model=model, effort='high', dal=object(), history=[])]
        events = asyncio.run(run())
    assert events[-1].data['answer'] == 'OK'
    assert len(dispatched) == 1 and dispatched[0]['effort'] == 'high'


def test_explicit_error_code_survives_event_run_and_linked_message(stores):
    execute_research_run = _execute_test_run

    run_store, thread_store = stores
    _seed_run(run_store, thread_store, thread_id="explicit", run_id="explicit-run")

    async def stream_factory(**kwargs):
        yield AgentEvent(
            EventType.error,
            {"error": "model declined", "code": "model_refusal"},
        )

    asyncio.run(
        execute_research_run(
            run_id="explicit-run",
            run_store=run_store,
            thread_store=thread_store,
            dal=object(),
            history=[],
            stream_factory=stream_factory,
        )
    )

    run = run_store.get_run("explicit-run")
    terminal = run_store.list_events("explicit-run")[-1]
    message = thread_store.list_messages("explicit")[-1]
    assert run is not None and run.error_code == "model_refusal"
    assert terminal.data["code"] == "model_refusal"
    assert (message.run_id, message.error_code) == ("explicit-run", "model_refusal")


def test_unknown_exception_is_typed_redacted_and_bounded(stores):
    execute_research_run = _execute_test_run

    run_store, thread_store = stores
    _seed_run(run_store, thread_store, thread_id="unknown", run_id="unknown-run")
    secret = "AbCdEf1234567890"
    raw = f"provider exploded access_token={secret} " + ("detail " * 120)

    async def stream_factory(**kwargs):
        raise RuntimeError(raw)
        yield  # pragma: no cover - async-generator shape

    asyncio.run(
        execute_research_run(
            run_id="unknown-run",
            run_store=run_store,
            thread_store=thread_store,
            dal=object(),
            history=[],
            stream_factory=stream_factory,
        )
    )

    run = run_store.get_run("unknown-run")
    terminal = run_store.list_events("unknown-run")[-1]
    message = thread_store.list_messages("unknown")[-1]
    assert run is not None and run.error_code == "provider_call_failed"
    assert secret not in (run.error or "") and "[REDACTED]" in (run.error or "")
    assert len(run.error or "") <= 500
    assert terminal.data == {
        "error": run.error,
        "code": "provider_call_failed",
        "personalization": {
            "profile_active": False,
            "assistant_stance": "off",
            "skill_mode": "off",
            "suggested_skills": [],
            "applied_skills": [],
            "context_snapshot": "",
        },
    }
    assert message.content == run.error
    assert message.error_code == "provider_call_failed"


def test_timeout_causes_and_owned_event_shapes_are_model_timeout(stores):
    execute_research_run = _execute_test_run

    run_store, thread_store = stores
    cases = [
        ("api-openai", "APITimeoutError: request deadline exceeded", "model_timeout"),
        ("api-anthropic", "TimeoutError: request deadline exceeded", "model_timeout"),
        ("chatgpt", "ChatGPT OAuth driver timed out after 45s", "model_timeout"),
        ("claude-sdk", "claude agent-sdk timed out after 45s", "model_timeout"),
        ("claude-cli", "claude -p timed out after 45s", "model_timeout"),
        (
            "api-openai-near-miss",
            "wrapped APITimeoutError: request deadline exceeded",
            "provider_call_failed",
        ),
        (
            "api-anthropic-near-miss",
            "wrapped TimeoutError: request deadline exceeded",
            "provider_call_failed",
        ),
        (
            "chatgpt-near-miss",
            "ChatGPT OAuth driver timed out after 45s trailing",
            "provider_call_failed",
        ),
        (
            "claude-sdk-near-miss",
            "claude agent-sdk timed out after 45s trailing",
            "provider_call_failed",
        ),
        (
            "claude-cli-near-miss",
            "claude -p timed out after 45s trailing",
            "provider_call_failed",
        ),
    ]
    for suffix, detail, expected_code in cases:
        thread_id = f"timeout-{suffix}"
        run_id = f"run-{suffix}"
        _seed_run(run_store, thread_store, thread_id=thread_id, run_id=run_id)

        async def event_stream(_detail=detail, **kwargs):
            yield AgentEvent(EventType.error, {"error": _detail})

        asyncio.run(
            execute_research_run(
                run_id=run_id,
                run_store=run_store,
                thread_store=thread_store,
                dal=object(),
                history=[],
                stream_factory=event_stream,
            )
        )
        assert run_store.get_run(run_id).error_code == expected_code

    _seed_run(run_store, thread_store, thread_id="timeout-cause", run_id="run-cause")

    async def caused_timeout(**kwargs):
        try:
            raise asyncio.TimeoutError("provider deadline")
        except asyncio.TimeoutError as cause:
            raise RuntimeError("outer provider failure") from cause
        yield  # pragma: no cover - async-generator shape

    asyncio.run(
        execute_research_run(
            run_id="run-cause",
            run_store=run_store,
            thread_store=thread_store,
            dal=object(),
            history=[],
            stream_factory=caused_timeout,
        )
    )
    assert run_store.get_run("run-cause").error_code == "model_timeout"

    provider_timeout_cases = [
        ("openai", "openai._exceptions", "model_timeout"),
        ("anthropic", "anthropic._exceptions", "model_timeout"),
        ("unrelated", "unrelated._exceptions", "provider_call_failed"),
    ]
    for suffix, module, expected_code in provider_timeout_cases:
        timeout_type = type(
            "APITimeoutError",
            (Exception,),
            {"__module__": module},
        )
        thread_id = f"timeout-cause-{suffix}"
        run_id = f"run-cause-{suffix}"
        _seed_run(run_store, thread_store, thread_id=thread_id, run_id=run_id)

        async def caused_provider_timeout(_timeout_type=timeout_type, **kwargs):
            try:
                raise _timeout_type("provider deadline")
            except Exception as cause:
                raise RuntimeError("outer provider failure") from cause
            yield  # pragma: no cover - async-generator shape

        asyncio.run(
            execute_research_run(
                run_id=run_id,
                run_store=run_store,
                thread_store=thread_store,
                dal=object(),
                history=[],
                stream_factory=caused_provider_timeout,
            )
        )
        assert run_store.get_run(run_id).error_code == expected_code


def test_max_turn_shapes_are_typed_without_fuzzy_near_misses(stores):
    execute_research_run = _execute_test_run
    from src.research_threads import MAX_TOOL_CALLS_SENTINEL

    run_store, thread_store = stores
    cases = [
        (
            "anthropic",
            EventType.done,
            {"answer": MAX_TOOL_CALLS_SENTINEL, "token_usage": {"total_tokens": 17}},
            "tool_limit_reached",
        ),
        (
            "openai",
            EventType.error,
            {"error": "MaxTurnsExceeded: maximum turns (8) exceeded", "token_usage": {"total_tokens": 18}},
            "tool_limit_reached",
        ),
        (
            "chatgpt",
            EventType.error,
            {"error": "Reached maximum number of turns (8)", "token_usage": {"total_tokens": 19}},
            "tool_limit_reached",
        ),
        (
            "anthropic-near-miss",
            EventType.done,
            {
                "answer": f"{MAX_TOOL_CALLS_SENTINEL} trailing",
                "token_usage": {"total_tokens": 20},
            },
            None,
        ),
        (
            "openai-near-miss",
            EventType.error,
            {
                "error": "wrapped MaxTurnsExceeded: maximum turns (8) exceeded",
                "token_usage": {"total_tokens": 21},
            },
            "provider_call_failed",
        ),
        (
            "tool-timeout-near-miss",
            EventType.error,
            {"error": "tool 'x' timed out after 8s", "token_usage": {"total_tokens": 22}},
            "provider_call_failed",
        ),
        (
            "chatgpt-near-miss",
            EventType.error,
            {"error": "Reached maximum number of turns (8) trailing", "token_usage": {"total_tokens": 23}},
            "provider_call_failed",
        ),
    ]
    for suffix, terminal_type, terminal_data, expected_code in cases:
        thread_id = f"limit-{suffix}"
        run_id = f"limit-run-{suffix}"
        _seed_run(run_store, thread_store, thread_id=thread_id, run_id=run_id)

        async def stream_factory(
            _terminal_type=terminal_type,
            _terminal_data=terminal_data,
            **kwargs,
        ):
            yield AgentEvent(
                EventType.tool_start,
                {"tool": "get_news", "input": {"ticker": "MU"}},
            )
            yield AgentEvent(
                EventType.tool_end,
                {"tool": "get_news", "summary": "partial", "chars": 7},
            )
            yield AgentEvent(_terminal_type, dict(_terminal_data))

        asyncio.run(
            execute_research_run(
                run_id=run_id,
                run_store=run_store,
                thread_store=thread_store,
                dal=object(),
                history=[],
                stream_factory=stream_factory,
            )
        )

        run = run_store.get_run(run_id)
        terminal = run_store.list_events(run_id)[-1]
        message = thread_store.list_messages(thread_id)[-1]
        if expected_code is None:
            assert run.status == "succeeded"
            assert run.error_code is None
            assert terminal.type == "done"
            assert terminal.data["answer"] == terminal_data["answer"]
            assert "code" not in terminal.data
            assert message.is_error is False
            assert (message.run_id, message.error_code) == (run_id, None)
            assert message.content == terminal_data["answer"]
            assert message.tool_calls == [
                {
                    "name": "get_news",
                    "input": {"ticker": "MU"},
                    "result_preview": "partial",
                }
            ]
            assert message.token_usage == terminal_data["token_usage"]
            assert run.token_usage == terminal_data["token_usage"]
            continue
        assert run.status == "failed"
        assert run.error_code == expected_code
        assert terminal.type == "error"
        assert terminal.data["code"] == expected_code
        assert message.is_error is True
        assert (message.run_id, message.error_code) == (run_id, expected_code)
        assert message.tool_calls == [
            {"name": "get_news", "input": {"ticker": "MU"}, "result_preview": "partial"}
        ]
        assert message.token_usage == terminal_data["token_usage"]
        assert run.token_usage == terminal_data["token_usage"]


@pytest.mark.usefixtures("active_research_logins")
def test_cancel_fallback_atomically_persists_typed_terminal_before_next_run(
    stores, monkeypatch
):
    run_store, thread_store = stores
    _seed_run(run_store, thread_store, thread_id="cancel-race", run_id="cancel-old")
    second_run_store = ResearchRunStore(run_store.db_path)
    second_thread_store = ResearchThreadStore(thread_store.db_path)
    paused, release = _pause_terminal_message(
        monkeypatch, thread_store, error_code="run_cancelled"
    )
    scheduled = {}
    monkeypatch.setattr(r, "_resolve_auth_metadata", lambda provider: ("api_key", None))
    monkeypatch.setattr(r, "schedule_research_run", lambda **kwargs: scheduled.update(kwargs))
    request = r.ResearchRunCreate(
        thread_id="cancel-race",
        question="new question",
        provider="openai",
        model="gpt-6-luna",
        effort="low",
    )

    with ThreadPoolExecutor(max_workers=2) as executor:
        cancel_future = executor.submit(
            asyncio.run, r.cancel_research_run_route(
                "cancel-old", run_store=run_store, thread_store=thread_store,
            ),
        )
        assert paused.wait(timeout=2)
        create_future = executor.submit(
            lambda: asyncio.run(
                r.create_research_run(
                    request,
                    dal=object(),
                    thread_store=second_thread_store,
                    run_store=second_run_store,
                )
            )
        )
        try:
            with pytest.raises(FutureTimeoutError):
                create_future.result(timeout=0.1)
        finally:
            release.set()
        cancelled = cancel_future.result(timeout=5)
        created = create_future.result(timeout=5)

    assert cancelled["run"]["error_code"] == "run_cancelled"
    assert created["run"]["status"] == "queued"
    assert scheduled["history"] == [
        {"role": "user", "content": "question cancel-race"},
    ]
    messages = second_thread_store.list_messages("cancel-race")
    assert [message.content for message in messages] == [
        "question cancel-race",
        "research run cancelled",
        "new question",
    ]
    assert (messages[1].run_id, messages[1].error_code) == (
        "cancel-old",
        "run_cancelled",
    )


@pytest.mark.usefixtures("active_research_logins")
def test_restart_reconciliation_atomically_persists_typed_terminal_before_next_run(
    stores, monkeypatch
):
    run_store, thread_store = stores
    _seed_run(run_store, thread_store, thread_id="restart-race", run_id="restart-old")
    second_run_store = ResearchRunStore(run_store.db_path)
    second_thread_store = ResearchThreadStore(thread_store.db_path)
    paused, release = _pause_terminal_message(
        monkeypatch, thread_store, error_code="run_interrupted"
    )
    scheduled = {}
    monkeypatch.setattr(r, "_resolve_auth_metadata", lambda provider: ("api_key", None))
    monkeypatch.setattr(r, "schedule_research_run", lambda **kwargs: scheduled.update(kwargs))
    request = r.ResearchRunCreate(
        thread_id="restart-race",
        question="new question",
        provider="openai",
        model="gpt-6-luna",
        effort="low",
    )

    with ThreadPoolExecutor(max_workers=2) as executor:
        reconcile_future = executor.submit(
            run_store.reconcile_interrupted,
            thread_store=thread_store,
        )
        assert paused.wait(timeout=2)
        create_future = executor.submit(
            lambda: asyncio.run(
                r.create_research_run(
                    request,
                    dal=object(),
                    thread_store=second_thread_store,
                    run_store=second_run_store,
                )
            )
        )
        try:
            with pytest.raises(FutureTimeoutError):
                create_future.result(timeout=0.1)
        finally:
            release.set()
        changed = reconcile_future.result(timeout=5)
        created = create_future.result(timeout=5)

    assert changed == ["restart-old"]
    assert created["run"]["status"] == "queued"
    assert scheduled["history"] == [
        {"role": "user", "content": "question restart-race"},
    ]
    messages = second_thread_store.list_messages("restart-race")
    assert [message.content for message in messages] == [
        "question restart-race",
        "research run interrupted by sidecar restart",
        "new question",
    ]
    assert (messages[1].run_id, messages[1].error_code) == (
        "restart-old",
        "run_interrupted",
    )


# ─── Track A: personalization on server-owned runs ───────────────────────────


def _tracka_profile(tmp_path, monkeypatch, *, enabled):
    from src.investor_profile import InvestorProfileStore

    pstore = InvestorProfileStore(tmp_path / "investor_profile.db")
    if enabled:
        pstore.save({"enabled": True, "risk_appetite": 9, "risk_capacity": 3,
                     "default_stance": "complementary"})
    monkeypatch.setattr("src.api.dependencies.get_investor_profile_store", lambda: pstore)
    return pstore


def test_research_run_persists_prompt_assembly_trace_and_exact_context_before_stream(
    stores, tmp_path, monkeypatch
):
    from src.api import personalization as personalization_api
    from src.investor_profile import build_personalization_context, personalization_trace
    from src import research_run_manager as run_manager

    run_store, thread_store = stores
    original_execute_research_run = _execute_test_run
    profile_store = _tracka_profile(tmp_path, monkeypatch, enabled=True)
    profile_store.save(
        {
            "preferred_edge": ["valuation", "earnings revisions"],
            "behavioral_flags": ["FOMO"],
        }
    )
    thread_store.ensure_thread(id="snapshot-active", title="q")
    thread_store.append_message(
        thread_id="snapshot-active", role="user", content="q"
    )
    run_store.create_run(
        id="snapshot-active-run",
        thread_id="snapshot-active",
        question="q",
        ticker=None,
        provider="anthropic",
        model="m",
        effort="high",
        auth_mode="api_key",
        credential_id="local:private",
        assistant_stance="strict_risk_control",
    )
    profile = profile_store.get()
    expected_context = build_personalization_context(
        profile, override="strict_risk_control"
    )
    expected_trace = {
        **personalization_trace(profile, override="strict_risk_control"),
        "context_snapshot": expected_context,
    }

    cancel_thread_id = "snapshot-cancel"
    cancel_run_id = "snapshot-cancel-run"
    thread_store.ensure_thread(id=cancel_thread_id, title="q")
    run_store.create_run(
        id=cancel_run_id,
        thread_id=cancel_thread_id,
        question="q",
        ticker=None,
        provider="anthropic",
        model="m",
        effort="high",
        auth_mode="api_key",
        credential_id="local:private",
        assistant_stance="strict_risk_control",
    )
    thread_store.append_message(
        thread_id=cancel_thread_id,
        run_id=cancel_run_id,
        role="user",
        content="q",
    )
    cancel_provider_calls = []

    async def exercise_task_registry():
        provider_started = asyncio.Event()
        provider_release = asyncio.Event()
        closing, close_release = asyncio.Event(), asyncio.Event()
        newer_release = asyncio.Event()
        tasks = []

        async def cancellable_stream(**kwargs):
            running = run_store.get_run(cancel_run_id)
            cancel_provider_calls.append(
                {
                    "status": running.status,
                    "personalization": running.personalization,
                    "kwargs": kwargs,
                }
            )
            provider_started.set()
            try:
                await provider_release.wait()
            finally:
                closing.set()
                await close_release.wait()
            yield AgentEvent(
                EventType.done,
                {
                    "answer": "must not survive cancellation",
                    "provider": "anthropic",
                    "model": "m",
                    "tools_used": [],
                    "token_usage": {},
                },
            )

        async def scheduled_execute(**kwargs):
            await original_execute_research_run(
                **kwargs,
                stream_factory=cancellable_stream,
            )

        try:
            with monkeypatch.context() as registry_patch:
                registry_patch.setattr(
                    run_manager, "execute_research_run", scheduled_execute
                )
                first_task = run_manager.schedule_research_run(
                    run_id=cancel_run_id,
                    run_store=run_store,
                    thread_store=thread_store,
                    dal=object(),
                    history=[],
                )
                duplicate_task = run_manager.schedule_research_run(
                    run_id=cancel_run_id,
                    run_store=run_store,
                    thread_store=thread_store,
                    dal=object(),
                    history=[],
                )
                tasks.extend((first_task, duplicate_task))
                same_active_task = first_task is duplicate_task

                await asyncio.wait_for(provider_started.wait(), timeout=2)
                if not same_active_task:
                    await duplicate_task
                    await asyncio.sleep(0)

                stopping = asyncio.create_task(r.cancel_research_run_route(
                    cancel_run_id,
                    run_store=run_store,
                    thread_store=thread_store,
                ))
                tasks.append(stopping)
                await asyncio.wait_for(closing.wait(), timeout=5)

                newer_task = asyncio.create_task(newer_release.wait())
                tasks.append(newer_task)
                run_manager._TASKS[cancel_run_id] = newer_task
                close_release.set()
                provider_release.set()
                assert (await stopping)["run"]["status"] == "cancelled"
                unique_scheduled_tasks = list(dict.fromkeys((first_task, duplicate_task)))
                task_outcomes = await asyncio.gather(
                    *unique_scheduled_tasks,
                    return_exceptions=True,
                )
                await asyncio.sleep(0)
                newer_task_preserved = (
                    run_manager._TASKS.get(cancel_run_id) is newer_task
                )

                newer_release.set()
                await newer_task
                if run_manager._TASKS.get(cancel_run_id) is newer_task:
                    run_manager._TASKS.pop(cancel_run_id)

                stale_run_id = "snapshot-stale-task"
                stale_task = asyncio.create_task(asyncio.sleep(0))
                tasks.append(stale_task)
                await stale_task
                run_manager._TASKS[stale_run_id] = stale_task
                stale_reported_cancellable = await run_manager.cancel_research_run(
                    stale_run_id
                )
                stale_task_removed = stale_run_id not in run_manager._TASKS
        finally:
            close_release.set()
            provider_release.set()
            newer_release.set()
            for task in set(tasks):
                if not task.done():
                    task.cancel()
            if tasks:
                await asyncio.gather(*set(tasks), return_exceptions=True)
            for registry_run_id in (cancel_run_id, "snapshot-stale-task"):
                registered = run_manager._TASKS.get(registry_run_id)
                if registered in tasks:
                    run_manager._TASKS.pop(registry_run_id, None)

        return {
            "same_active_task": same_active_task,
            "task_outcomes": task_outcomes,
            "newer_task_preserved": newer_task_preserved,
            "stale_reported_cancellable": stale_reported_cancellable,
            "stale_task_removed": stale_task_removed,
        }

    registry_result = asyncio.run(exercise_task_registry())
    original_resolve = personalization_api.resolve_personalization
    resolution_statuses = []

    def observing_resolve(assistant_stance):
        resolution_statuses.append(run_store.get_run("snapshot-active-run").status)
        return original_resolve(assistant_stance)

    monkeypatch.setattr(
        personalization_api, "resolve_personalization", observing_resolve
    )
    original_claim = run_store.mark_running_with_personalization
    before_claim = threading.Barrier(2)
    after_claim = threading.Barrier(2)
    claim_results = []
    claim_lock = threading.Lock()

    def coordinated_claim(run_id, personalization):
        before_claim.wait(timeout=5)
        claimed = original_claim(run_id, personalization)
        with claim_lock:
            claim_results.append(claimed)
        after_claim.wait(timeout=5)
        return claimed

    monkeypatch.setattr(
        run_store, "mark_running_with_personalization", coordinated_claim
    )
    provider_calls = []
    provider_lock = threading.Lock()

    async def stream_factory(**kwargs):
        running = run_store.get_run("snapshot-active-run")
        with provider_lock:
            provider_calls.append(
                {
                    "status": running.status,
                    "started_at": running.started_at,
                    "personalization": getattr(running, "personalization", None),
                    "kwargs": kwargs,
                }
            )
        await asyncio.sleep(0.05)
        profile_store.save({"enabled": False})
        yield AgentEvent(
            EventType.done,
            {
                "answer": "a",
                "provider": "anthropic",
                "model": "m",
                "tools_used": [],
                "token_usage": {},
            },
        )

    def execute_worker():
        asyncio.run(
            original_execute_research_run(
                run_id="snapshot-active-run",
                run_store=run_store,
                thread_store=thread_store,
                dal=object(),
                history=[],
                stream_factory=stream_factory,
            )
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(execute_worker) for _ in range(2)]
        for future in futures:
            future.result(timeout=5)

    run_store.mark_terminal(
        "snapshot-active-run",
        "failed",
        error="late worker must not overwrite terminal state",
        error_code="provider_call_failed",
    )

    assert resolution_statuses == ["queued", "queued"]
    assert claim_results.count(True) == 1
    assert claim_results.count(False) == 1
    assert len(provider_calls) == 1
    provider_call = provider_calls[0]
    assert provider_call["status"] == "running"
    assert provider_call["started_at"] is not None
    assert provider_call["personalization"] == expected_trace
    assert provider_call["kwargs"]["personalization_context"] == expected_context
    persisted = run_store.get_run("snapshot-active-run")
    assert persisted.status == "succeeded"
    assert persisted.error is None
    assert persisted.personalization == expected_trace
    done = [
        event
        for event in run_store.list_events("snapshot-active-run")
        if event.type == "done"
    ][-1]
    assert done.data["personalization"] == expected_trace
    assert [event.type for event in run_store.list_events("snapshot-active-run")] == [
        "done"
    ]
    messages = thread_store.list_messages("snapshot-active")
    assert [message.role for message in messages] == ["user", "assistant"]
    assert messages[-1].personalization == expected_trace
    assert r.get_research_run(
        "snapshot-active-run", run_store=run_store
    )["run"]["personalization"] == expected_trace
    assert set(expected_trace) == {
        "profile_active",
        "assistant_stance",
        "skill_mode",
        "suggested_skills",
        "applied_skills",
        "context_snapshot",
    }
    assert registry_result["same_active_task"] is True
    assert len(registry_result["task_outcomes"]) == 1
    assert isinstance(registry_result["task_outcomes"][0], asyncio.CancelledError)
    assert registry_result["newer_task_preserved"] is True
    assert registry_result["stale_reported_cancellable"] is False
    assert registry_result["stale_task_removed"] is True
    assert len(cancel_provider_calls) == 1
    cancel_provider_call = cancel_provider_calls[0]
    assert cancel_provider_call["status"] == "running"
    assert cancel_provider_call["personalization"] == expected_trace
    assert cancel_provider_call["kwargs"]["personalization_context"] == expected_context
    cancelled_run = run_store.get_run(cancel_run_id)
    assert (cancelled_run.status, cancelled_run.error_code) == (
        "cancelled",
        "run_cancelled",
    )
    cancel_events = run_store.list_events(cancel_run_id)
    assert [
        (event.type, event.data.get("code"), event.data.get("personalization"))
        for event in cancel_events
    ] == [("error", "run_cancelled", expected_trace)]
    cancel_messages = thread_store.list_messages(cancel_thread_id)
    assert [
        (message.role, message.is_error, message.error_code, message.content)
        for message in cancel_messages
    ] == [
        ("user", False, None, "q"),
        ("assistant", True, "run_cancelled", "research run cancelled"),
    ]
    assert cancel_messages[-1].personalization == expected_trace


def test_research_run_context_snapshot_distinguishes_legacy_null_from_disabled_empty(
    tmp_path, monkeypatch
):
    execute_research_run = _execute_test_run

    db = tmp_path / "legacy_research.db"
    with sqlite3.connect(db) as conn:
        conn.executescript(
            """
            CREATE TABLE research_threads (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                ticker TEXT,
                provider TEXT,
                model TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                archived_at TEXT
            );
            CREATE TABLE research_runs (
                id TEXT PRIMARY KEY,
                thread_id TEXT NOT NULL REFERENCES research_threads(id) ON DELETE CASCADE,
                status TEXT NOT NULL,
                question TEXT NOT NULL,
                ticker TEXT,
                provider TEXT NOT NULL,
                model TEXT NOT NULL,
                effort TEXT,
                assistant_stance TEXT,
                auth_mode TEXT,
                credential_id TEXT,
                started_at TEXT,
                completed_at TEXT,
                error TEXT,
                error_code TEXT,
                token_usage_json TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            INSERT INTO research_threads
                (id, title, created_at, updated_at)
            VALUES
                ('legacy-thread', 'Legacy', '2026-07-01T00:00:00+00:00',
                 '2026-07-01T00:00:00+00:00');
            INSERT INTO research_runs
                (id, thread_id, status, question, provider, model,
                 started_at, completed_at, created_at, updated_at)
            VALUES
                ('legacy-run', 'legacy-thread', 'succeeded', 'old q', 'openai', 'old-model',
                 '2026-07-01T00:01:00+00:00', '2026-07-01T00:02:00+00:00',
                 '2026-07-01T00:00:00+00:00', '2026-07-01T00:02:00+00:00');
            """
        )

    run_store = ResearchRunStore(db)
    thread_store = ResearchThreadStore(db)
    legacy = run_store.get_run("legacy-run")
    assert legacy is not None
    assert legacy.personalization is None

    thread_store.ensure_thread(id="queued-thread", title="Queued")
    queued = run_store.create_run(
        id="queued-run",
        thread_id="queued-thread",
        question="queued",
        ticker=None,
        provider="anthropic",
        model="m",
        effort=None,
        auth_mode="api_key",
        credential_id=None,
    )
    assert queued.personalization is None
    assert r.get_research_run("queued-run", run_store=run_store)["run"][
        "personalization"
    ] is None

    _tracka_profile(tmp_path, monkeypatch, enabled=False)
    expected_off = {
        "profile_active": False,
        "assistant_stance": "off",
        "skill_mode": "off",
        "suggested_skills": [],
        "applied_skills": [],
        "context_snapshot": "",
    }

    async def execute_off(thread_id, run_id):
        thread_store.ensure_thread(id=thread_id, title=thread_id)
        thread_store.append_message(thread_id=thread_id, role="user", content="q")
        run_store.create_run(
            id=run_id,
            thread_id=thread_id,
            question="q",
            ticker=None,
            provider="anthropic",
            model="m",
            effort=None,
            auth_mode="api_key",
            credential_id=None,
        )
        observed = []

        async def strict_factory(*, provider, question, model, effort, dal, history):
            observed.append(run_store.get_run(run_id).personalization)
            yield AgentEvent(
                EventType.done,
                {
                    "answer": "a",
                    "provider": provider,
                    "model": model,
                    "tools_used": [],
                    "token_usage": {},
                },
            )

        await execute_research_run(
            run_id=run_id,
            run_store=run_store,
            thread_store=thread_store,
            dal=object(),
            history=[],
            stream_factory=strict_factory,
        )
        return observed

    disabled_observed = asyncio.run(execute_off("disabled-thread", "disabled-run"))
    assert disabled_observed == [expected_off]
    assert run_store.get_run("disabled-run").personalization == expected_off
    assert run_store.list_events("disabled-run")[-1].data["personalization"] == expected_off
    assert thread_store.list_messages("disabled-thread")[-1].personalization == expected_off

    monkeypatch.setattr(
        "src.api.personalization.resolve_personalization",
        lambda _stance: (_ for _ in ()).throw(RuntimeError("profile unavailable")),
    )
    fallback_observed = asyncio.run(execute_off("fallback-thread", "fallback-run"))
    assert fallback_observed == [expected_off]
    assert run_store.get_run("fallback-run").personalization == expected_off
    assert run_store.list_events("fallback-run")[-1].data["personalization"] == expected_off
    assert thread_store.list_messages("fallback-thread")[-1].personalization == expected_off
    assert run_store.get_run("legacy-run").personalization is None
    assert run_store.get_run("queued-run").personalization is None

    with sqlite3.connect(db) as conn:
        rows = dict(
            conn.execute(
                "SELECT id, personalization_json FROM research_runs "
                "WHERE id IN ('legacy-run', 'queued-run', 'disabled-run', 'fallback-run')"
            ).fetchall()
        )
    assert rows["legacy-run"] is None
    assert rows["queued-run"] is None
    assert rows["disabled-run"] is not None
    assert rows["fallback-run"] is not None


@pytest.mark.usefixtures("active_research_logins")
def test_create_run_stores_stance_and_rejects_invalid(stores, tmp_path, monkeypatch):
    import asyncio

    from fastapi import HTTPException

    run_store, thread_store = stores
    _tracka_profile(tmp_path, monkeypatch, enabled=True)
    monkeypatch.setattr(r, "schedule_research_run", lambda **k: None)
    monkeypatch.setattr(r, "resolve_research_route", lambda provider: ("gpt-6-luna", "low"))
    monkeypatch.setattr(r, "_resolve_auth_metadata", lambda provider: ("api_key", None))

    body = r.ResearchRunCreate(
        question="q", provider="openai", assistant_stance="strict_risk_control"
    )
    out = asyncio.run(
        r.create_research_run(body, dal=object(), thread_store=thread_store, run_store=run_store)
    )
    assert out["run"]["assistant_stance"] == "strict_risk_control"
    assert run_store.get_run(out["run"]["id"]).assistant_stance == "strict_risk_control"

    bad = r.ResearchRunCreate(question="q", provider="openai", assistant_stance="yolo")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            r.create_research_run(bad, dal=object(), thread_store=thread_store, run_store=run_store)
        )
    assert exc.value.status_code == 400
    assert exc.value.detail == {"code": "invalid_assistant_stance", "field": "assistant_stance"}


def test_execute_run_injects_context_and_persists_trace(stores, tmp_path, monkeypatch):
    import asyncio

    execute_research_run = _execute_test_run

    run_store, thread_store = stores
    _tracka_profile(tmp_path, monkeypatch, enabled=True)
    thread_store.ensure_thread(id="t1", title="q")
    thread_store.append_message(thread_id="t1", role="user", content="q")
    run_store.create_run(
        id="rp", thread_id="t1", question="q", ticker=None,
        provider="anthropic", model="m", effort=None,
        auth_mode="api_key", credential_id=None,
        assistant_stance="strict_risk_control",
    )
    captured = {}

    async def stream_factory(**kwargs):
        captured.update(kwargs)
        yield AgentEvent(EventType.done, {
            "answer": "a", "provider": "anthropic", "model": "m",
            "tools_used": [], "token_usage": {},
        })

    asyncio.run(execute_research_run(
        run_id="rp", run_store=run_store, thread_store=thread_store,
        dal=object(), history=[], stream_factory=stream_factory,
    ))
    ctx = captured.get("personalization_context", "")
    assert "[Assistant Stance]" in ctx and "strict_risk_control" in ctx
    done = [e for e in run_store.list_events("rp") if e.type == "done"][-1]
    assert done.data["personalization"]["assistant_stance"] == "strict_risk_control"
    last = thread_store.list_messages("t1")[-1]
    assert last.personalization["assistant_stance"] == "strict_risk_control"
    assert last.personalization["profile_active"] is True


def test_execute_run_off_omits_personalization_kwarg(stores, tmp_path, monkeypatch):
    import asyncio

    execute_research_run = _execute_test_run

    run_store, thread_store = stores
    _tracka_profile(tmp_path, monkeypatch, enabled=False)
    thread_store.ensure_thread(id="t1", title="q")
    thread_store.append_message(thread_id="t1", role="user", content="q")
    run_store.create_run(
        id="ro", thread_id="t1", question="q", ticker=None,
        provider="anthropic", model="m", effort=None,
        auth_mode="api_key", credential_id=None,
    )

    async def strict_factory(*, provider, question, model, effort, dal, history):
        # NO **kwargs: an unexpected personalization kwarg = TypeError.
        yield AgentEvent(EventType.done, {
            "answer": "a", "provider": provider, "model": model,
            "tools_used": [], "token_usage": {},
        })

    asyncio.run(execute_research_run(
        run_id="ro", run_store=run_store, thread_store=thread_store,
        dal=object(), history=[], stream_factory=strict_factory,
    ))
    assert run_store.get_run("ro").status == "succeeded"
    last = thread_store.list_messages("t1")[-1]
    assert last.personalization is None or last.personalization["profile_active"] is False


def test_cancelled_run_persists_personalization_trace(stores, tmp_path, monkeypatch):
    import asyncio

    execute_research_run = _execute_test_run

    run_store, thread_store = stores
    _tracka_profile(tmp_path, monkeypatch, enabled=True)
    thread_store.ensure_thread(id="t1", title="q")
    thread_store.append_message(thread_id="t1", role="user", content="q")
    run_store.create_run(
        id="rc", thread_id="t1", question="q", ticker=None,
        provider="anthropic", model="m", effort=None,
        auth_mode="api_key", credential_id=None,
        assistant_stance="complementary",
    )

    async def cancelling_factory(**kwargs):
        raise asyncio.CancelledError()
        yield  # pragma: no cover — makes this an async generator

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(execute_research_run(
            run_id="rc", run_store=run_store, thread_store=thread_store,
            dal=object(), history=[], stream_factory=cancelling_factory,
        ))
    last = thread_store.list_messages("t1")[-1]
    assert last.is_error is True
    assert last.personalization["assistant_stance"] == "complementary"
    assert last.personalization["profile_active"] is True
    persisted = run_store.get_run("rc").personalization
    assert persisted["context_snapshot"]
    assert last.personalization == persisted
    assert run_store.list_events("rc")[-1].data["personalization"] == persisted
