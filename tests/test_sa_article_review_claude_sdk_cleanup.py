"""Real pinned SDK + synthetic subprocess only; no admission or live evidence."""

import asyncio
import os
from pathlib import Path
import signal
import sys
from types import SimpleNamespace

import anyio
import pytest
from claude_agent_sdk._internal.query import Query
from claude_agent_sdk._internal.transport.subprocess_cli import SubprocessCLITransport

from src.auth_drivers import article_review_claude as claude
from src.auth_drivers import subscription_structured_output as facade
from src.sa.article_review_route import ReviewUnavailable


PEER = Path(__file__).parent / "fixtures" / "claude_review_cli.py"
WIRE = {"content": [{"type": "text", "text": "synthetic fixture"}], "system": "fixture",
        "response_schema": {"type": "object", "properties": {"ok": {"type": "boolean"}},
                            "required": ["ok"], "additionalProperties": False}}
CONTROLS = dict(model="claude-sonnet-5-5", effort="high", max_output_tokens=8192, max_budget_usd=10.0)


@pytest.fixture
def sdk_peer(tmp_path, monkeypatch):
    # This factory is the only execution authority in these tests. The reviewed
    # runtime probe and every implicit credential lookup are forbidden.
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(claude, "MAX_MODEL_PAYLOAD_BYTES", 8192)
    monkeypatch.setenv("CLAUDE_AGENT_SDK_SKIP_VERSION_CHECK", "1")
    monkeypatch.setattr(claude.runtime, "require_review_controls", lambda *a, **kw: None)
    monkeypatch.setattr(facade, "require_reviewed_claude_agent_runtime",
                        lambda: SimpleNamespace(cli_path=Path("/never/execute/claude")))
    monkeypatch.setattr(facade, "get_token_store", lambda *a, **kw: pytest.fail("ambient store"))
    real_open = anyio.open_process
    launches, children, events, errors, query_tasks, start_tasks = [], [], [], [], set(), []

    async def guarded_open(command, **kwargs):
        assert command[:2] == [sys.executable, str(PEER)]
        assert command[2] in {"success", "early_abort", "wait", "rate_allowed", "rate_warning",
                              "rate_rejected", "unknown_system", "unknown_message", "informational", "late_rate_warning"}
        launches.append(command)
        return await real_open(command, **kwargs)

    monkeypatch.setattr(anyio, "open_process", guarded_open)
    original_close = Query.close
    original_start = Query.start

    async def query_start(self):
        start_tasks.append(asyncio.current_task())
        await original_start(self)

    async def query_close(self):
        events.append("query_close_start")
        query_tasks.add(asyncio.current_task())
        try:
            await original_close(self)
        except BaseException as exc:
            errors.append(("query", type(exc).__name__, str(exc)))
            raise
        finally:
            events.append("query_close_end")

    monkeypatch.setattr(Query, "close", query_close)
    monkeypatch.setattr(Query, "start", query_start)

    def factory(mode):
        class Peer(SubprocessCLITransport):
            def _build_command(self):
                return [sys.executable, str(PEER), mode, *super()._build_command()[1:]]

            def _check_claude_version(self, message):
                return super()._check_claude_version(message)

            async def connect(self):
                await super().connect()
                self.owned_process = self._process

            async def close(self):
                events.append("child_close_start")
                # Choose a repeatable ordering for the baseline's close race.
                if asyncio.current_task() not in query_tasks:
                    await asyncio.sleep(.01)
                try:
                    await super().close()
                except BaseException as exc:
                    errors.append(("child", type(exc).__name__, str(exc)))
                    raise
                finally:
                    events.append("child_close_end")

        def create(**kwargs):
            child = Peer(**kwargs)
            children.append(child)
            return child
        return create

    record = SimpleNamespace(access_token="synthetic-claude-token", refresh_token=None,
                             metadata={}, expires_at=None)
    binding = SimpleNamespace(provider="anthropic", auth_mode="claude_code_oauth", credential_id="fixture",
                              token_store=SimpleNamespace(load=lambda **kw: record))

    async def run(mode, timeout=2):
        return await claude._multimodal_output(binding=binding, timeout_s=timeout,
            max_output_bytes=8192, admission=lambda **kw: (WIRE, CONTROLS),
            transport=factory(mode), test_only=False)

    return SimpleNamespace(run=run, events=events, errors=errors, children=children, launches=launches,
                           start_tasks=start_tasks, close_tasks=query_tasks)


@pytest.mark.parametrize("mode", ["success", "early_abort", "wait"])
def test_archive_taps_real_sdk_child_stdout_and_preserves_cleanup(sdk_peer, mode):
    from src.sa.article_review_transport_archive import capture_scope
    from tests.test_sa_article_review_transport_archive import capture

    recorder, records = capture()
    with capture_scope(recorder):
        if mode == "success":
            result = asyncio.run(sdk_peer.run(mode))
            assert result["value"] == {"ok": True}
        else:
            with pytest.raises(ReviewUnavailable):
                asyncio.run(sdk_peer.run(mode, timeout=.2 if mode == "wait" else 2))
    recorder.finish("completed" if mode == "success" else "interrupted")
    assert "cli_stdout" in recorder.sources
    assert "cli" not in recorder.sources and "sdk" not in recorder.sources
    assert b'"type"' in b"".join(data or b"" for _, data in records)
    assert not sdk_peer.errors and len(sdk_peer.children) == 1
    assert sdk_peer.children[0].owned_process.returncode is not None


def test_late_rate_warning_keeps_real_sdk_answer_usage_archive_and_cleanup(sdk_peer):
    from src.sa.article_review_transport_archive import capture_scope
    from tests.test_sa_article_review_transport_archive import capture

    recorder, records = capture()
    with capture_scope(recorder):
        result = asyncio.run(sdk_peer.run("late_rate_warning"))
    recorder.finish("completed")
    assert result["status"] == "completed" and result["value"] == {"ok": True}
    assert result["rate_limit"] == {"status": "allowed_warning", "rate_limit_type": "seven_day_overage_included"}
    assert result["usage"]["input_tokens"] == 1 and result["usage"]["output_tokens"] == 2
    assert result["usage"]["cost_usd"] == .1
    saved = b"".join(data or b"" for event, data in records if event.get("source") == "cli_stdout")
    assert b'"seven_day_overage_included"' in saved and b'"terminal_reason": "completed"' in saved
    assert records[-1][0]["status"] == "completed"
    assert len(sdk_peer.launches) == 1 and not sdk_peer.errors
    child = sdk_peer.children[0].owned_process
    assert child.returncode is not None
    with pytest.raises(ChildProcessError):
        os.waitpid(child.pid, os.WNOHANG)


@pytest.mark.parametrize("mode,detail", [("rate_allowed", None), ("rate_warning", None),
    ("rate_rejected", "claude_rate_limited"), ("unknown_system", None),
    ("unknown_message", None)])
def test_real_sdk_cli_rate_events_and_unknown_message_diagnostics(sdk_peer, mode, detail):
    from src.sa.article_review_failures import failure_dict
    if detail:
        with pytest.raises(ReviewUnavailable) as caught:
            asyncio.run(sdk_peer.run(mode))
        failure = failure_dict(caught.value.failure)
        assert failure["detail"] == detail
        assert failure["sdk_message_type"] == {
            "rate_rejected": "RateLimitEvent", "unknown_system": "SystemMessage",
            "unknown_message": "StreamEvent"}[mode]
        if mode == "rate_rejected":
            assert failure["rate_limit_status"] == "rejected" and failure["rate_limit_type"] == "five_hour"
        elif mode == "unknown_system":
            assert failure["system_subtype"] == "new_sdk_notice"
        assert "PRIVATE-CANARY" not in str(caught.value) + repr(failure)
    else:
        result = asyncio.run(sdk_peer.run(mode))
        assert result["value"] == {"ok": True}
        if mode.startswith("rate_"):
            assert result["rate_limit"] == dict(status="allowed" if mode == "rate_allowed" else "allowed_warning",
                                               rate_limit_type="five_hour")
        else:
            assert result["stream_notes"][0]["type"] == (
                "SystemMessage" if mode == "unknown_system" else "StreamEvent")
    assert len(sdk_peer.children) == 1 and not sdk_peer.errors
    process = sdk_peer.children[0].owned_process
    assert process.returncode is not None
    with pytest.raises(ChildProcessError):
        os.waitpid(process.pid, os.WNOHANG)


@pytest.mark.parametrize("mode,expected", [("success", None), ("early_abort", "review_result_limit"),
                                          ("wait", "review_timeout")])
def test_real_sdk_closes_before_return_and_reaps(sdk_peer, mode, expected):
    async def scenario():
        baseline = asyncio.all_tasks()
        failure = None
        try:
            result = await sdk_peer.run(mode, timeout=.2 if mode == "wait" else 2)
        except ReviewUnavailable as exc:
            failure = exc
        print("sdk-peer", mode, "outcome", str(failure), "events", sdk_peer.events,
              "close_errors", sdk_peer.errors)
        # No settle sleep: SDK inner generator and child must be closed at return.
        assert sdk_peer.events.count("query_close_end") == 1, (sdk_peer.events, sdk_peer.errors)
        assert not sdk_peer.errors, sdk_peer.errors
        assert len(sdk_peer.launches) == len(sdk_peer.children) == 1
        child = sdk_peer.children[0]
        assert child.owned_process.returncode == (-signal.SIGTERM if mode == "wait" else 0)
        assert sdk_peer.close_tasks == set(sdk_peer.start_tasks)
        with pytest.raises(ChildProcessError):
            os.waitpid(child.owned_process.pid, os.WNOHANG)
        assert not Path(child._options.cwd).exists()
        await asyncio.sleep(0)
        assert not (asyncio.all_tasks() - baseline)
        if expected:
            assert str(failure) == expected, (str(failure), sdk_peer.errors)
            assert failure.failure.cleanup_failed is None
        else:
            assert failure is None and result["value"] == {"ok": True}

    asyncio.run(scenario())


def test_real_sdk_cancellation_is_joined_and_child_reaped(sdk_peer):
    async def scenario():
        baseline = asyncio.all_tasks()
        task = asyncio.create_task(sdk_peer.run("wait"))
        while not sdk_peer.start_tasks:
            await asyncio.sleep(.001)
        task.cancel()
        await asyncio.sleep(.01)
        task.cancel()
        done, _ = await asyncio.wait({task}, timeout=7)
        assert done, "cancellation must finish bounded cleanup"
        with pytest.raises(asyncio.CancelledError):
            task.result()
        assert sdk_peer.events.count("query_close_end") == 1
        assert not sdk_peer.errors
        process = sdk_peer.children[0].owned_process
        assert process.returncode is not None
        with pytest.raises(ChildProcessError):
            os.waitpid(process.pid, os.WNOHANG)
        await asyncio.sleep(0)
        assert not (asyncio.all_tasks() - baseline)
    asyncio.run(scenario())


@pytest.mark.parametrize("outer", [False, True])
def test_closed_sdk_timeout_keeps_positive_cleanup_proof(sdk_peer, outer):
    from src.sa.article_review_failures import classify_failure

    async def scenario():
        try:
            if outer:
                await asyncio.wait_for(sdk_peer.run("wait", timeout=10), timeout=.2)
            else:
                await sdk_peer.run("wait", timeout=.2)
        except (ReviewUnavailable, asyncio.TimeoutError) as exc:
            failure = classify_failure(exc)
            assert failure.kind == "timeout"
            assert failure.cleanup_confirmed is True
            assert not failure.cleanup_failed
        else:
            pytest.fail("timeout missing")
        assert len(sdk_peer.launches) == 1
        process = sdk_peer.children[0].owned_process
        assert process.returncode is not None
        with pytest.raises(ChildProcessError):
            os.waitpid(process.pid, os.WNOHANG)

    asyncio.run(scenario())


def test_owned_cleanup_does_not_erase_inner_cleanup_failure(sdk_peer, monkeypatch):
    from src.sa.article_review_failures import ReviewFailure, failure_dict
    original = claude._read_result

    async def fail_after_answer(*args, **kwargs):
        await original(*args, **kwargs)
        raise ReviewUnavailable("review_cleanup_failed", failure=ReviewFailure(
            kind="cleanup", cleanup_failed=True, cleanup_steps=["stream"]))

    monkeypatch.setattr(claude, "_read_result", fail_after_answer)
    with pytest.raises(ReviewUnavailable) as caught:
        asyncio.run(sdk_peer.run("success"))
    failure = failure_dict(caught.value.failure)
    assert failure is not None
    assert failure["cleanup_failed"] is True
    assert failure.get("cleanup_confirmed") is None


def test_same_task_cancel_scope_survives_early_abort(sdk_peer, monkeypatch):
    started, closed = [], []

    async def scoped_query(**kwargs):
        from claude_agent_sdk import SystemMessage, AssistantMessage, TextBlock

        with anyio.CancelScope():
            started.append(asyncio.current_task())
            try:
                yield SystemMessage(subtype="init", data=dict(apiKeySource="none", model=CONTROLS["model"],
                    tools=[], mcp_servers=[], session_id="fixture-session"))
                yield AssistantMessage(model=CONTROLS["model"], content=[TextBlock(text="x" * 24000)])
            finally:
                closed.append(asyncio.current_task())

    monkeypatch.setattr(claude, "_claude_query", scoped_query)
    monkeypatch.setattr(facade, "_claude_query", scoped_query)
    with pytest.raises(ReviewUnavailable, match="^review_result_limit$"):
        asyncio.run(sdk_peer.run("early_abort"))
    assert started == closed and len(started) == 1
    assert not sdk_peer.launches


def test_real_sdk_close_deadline_kills_and_reaps_owned_child(sdk_peer, monkeypatch):
    monkeypatch.setattr(facade, "_CLAUDE_SHUTDOWN_TIMEOUT_S", .01)

    async def scenario():
        baseline = asyncio.all_tasks()
        started = asyncio.get_running_loop().time()
        with pytest.raises(ReviewUnavailable, match="^review_cleanup_failed$") as caught:
            await sdk_peer.run("early_abort")
        assert asyncio.get_running_loop().time() - started < 1
        assert caught.value.failure.cleanup_steps == ("stream", "child")
        assert caught.value.failure.detail == "claude_message_bytes"
        assert caught.value.__context__ is caught.value.__cause__ is None
        process = sdk_peer.children[0].owned_process
        assert process.returncode == -signal.SIGKILL
        with pytest.raises(ChildProcessError):
            os.waitpid(process.pid, os.WNOHANG)
        assert not Path(sdk_peer.children[0]._options.cwd).exists()
        await asyncio.sleep(0)
        assert not (asyncio.all_tasks() - baseline)
    asyncio.run(scenario())


def test_post_reap_running_child_is_cleanup_failure(sdk_peer, monkeypatch):
    # Only the adapter's final OS observation is replaced; real SDK/child cleanup
    # and the subprocess watcher's waitpid still run against the owned fixture.
    monkeypatch.setattr(claude, "os", SimpleNamespace(waitpid=lambda pid, flags: (0, 0), WNOHANG=os.WNOHANG))

    async def scenario():
        with pytest.raises(ReviewUnavailable, match="^review_cleanup_failed$") as caught:
            await sdk_peer.run("success")
        assert caught.value.failure.kind == "cleanup"
        assert caught.value.failure.cleanup_failed is True
        assert caught.value.failure.cleanup_steps == ("reap",)
        assert not sdk_peer.errors
        assert sdk_peer.events.count("query_close_end") == 1
        process = sdk_peer.children[0].owned_process
        assert process.returncode == 0
        with pytest.raises(ChildProcessError):
            os.waitpid(process.pid, os.WNOHANG)

    asyncio.run(scenario())
