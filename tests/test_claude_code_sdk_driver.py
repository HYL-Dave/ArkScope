"""Slice 7B-4 — tests for AnthropicClaudeCodeSdkDriver (SDK-backed, subscription).

No live calls are made. ``claude_agent_sdk.query`` is replaced with an async
generator of real SDK message dataclasses, and ToolRegistry plus DAL use
hermetic fakes.

Behaviors covered (see the module docstring + BUILD REPORT):
  - happy-path mapping (AssistantMessage/UserMessage/ResultMessage -> events)
  - is_error ResultMessage -> single error terminal
  - EOF without ResultMessage -> synthesized error
  - overall timeout -> error terminal
  - exactly-one-terminal invariant
  - bridge: off-allowlist veto, BaseException catch + token redaction, oversized
    full admitted results, per-tool timeout
  - token handling: options.env carries the token + ANTHROPIC_API_KEY=="" and the
    token never appears in any yielded AgentEvent
  - config: permission_mode=="dontAsk", tools==[], allowed_tools all mcp__ark__,
    setting_sources==[]
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, List, Optional

import pytest

from claude_agent_sdk import (
    AssistantMessage,
    ResultMessage,
    SystemMessage,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
)

from src.agents.shared.events import AgentEvent, EventType
from src.auth_drivers import claude_code_sdk_driver as mod
from src.auth_drivers.claude_code_sdk_driver import (
    AnthropicClaudeCodeSdkDriver,
    _RESEARCH_READONLY_TOOLS,
    build_ark_mcp_server,
)
from src.auth_drivers.protocol import LLMRequest
from src.llm_payload_limits import MODEL_JSON_STRING_BYTES
from src.tools.result_policy import PUBLIC_JSON, PUBLIC_TEXT, ResultPolicy


# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
TOKEN = "sk-ant-oat01-FAKEoauthTOKENvalue1234567890abcdefABCDEF"


@dataclass
class _FakeRecord:
    access_token: str


class _FakeTokenStore:
    def __init__(self, token: Optional[str] = TOKEN):
        self._token = token
        self.loaded_with: list[dict] = []

    def load(self, *, provider, auth_mode, credential_id):
        self.loaded_with.append(
            {"provider": provider, "auth_mode": auth_mode, "credential_id": credential_id}
        )
        return _FakeRecord(self._token) if self._token else None


@dataclass
class _FakeCredential:
    id: int = 1


@dataclass
class _FakeParam:
    name: str
    type: str = "string"
    description: str = ""
    required: bool = True
    enum: Optional[list] = None


@dataclass
class _FakeToolDef:
    name: str
    description: str
    function: Any
    parameters: list = field(default_factory=list)
    requires_dal: bool = True
    result_policy: ResultPolicy | None = None


class _FakeRegistry:
    """Minimal stand-in for ToolRegistry: only get()/has the tools we register."""

    def __init__(self, tools: dict[str, _FakeToolDef]):
        self._tools = tools

    def get(self, name: str) -> Optional[_FakeToolDef]:
        return self._tools.get(name)


def _full_fake_registry(handler_overrides: Optional[dict] = None) -> _FakeRegistry:
    """A registry that has EVERY allow-listed tool (so build-time fail-fast passes).

    Each handler echoes its kwargs unless overridden.
    """
    overrides = handler_overrides or {}
    tools = {}
    for name in _RESEARCH_READONLY_TOOLS:
        fn = overrides.get(name)
        if fn is None:
            def fn(dal, _n=name, **kwargs):  # default: small echo
                if _n == "get_economic_calendar":
                    return "Public calendar fixture."
                return {"tool": _n, "args": kwargs, "ok": True}
        tools[name] = _FakeToolDef(
            name=name,
            description=f"{name} (fake)",
            function=fn,
            parameters=[_FakeParam(name="ticker")],
            result_policy=PUBLIC_TEXT if name == "get_economic_calendar" else PUBLIC_JSON,
        )
    return _FakeRegistry(tools)


class _FakeDAL:
    pass


def _make_driver(
    *,
    token: Optional[str] = TOKEN,
    credential_id: int = 1,
    registry: Optional[_FakeRegistry] = None,
    observation_store: Any = None,
    observation_clock: Any = None,
    max_turns: int = 60,
    timeout_s: float = 180.0,
    per_tool_timeout_s: float = 45.0,
) -> AnthropicClaudeCodeSdkDriver:
    return AnthropicClaudeCodeSdkDriver(
        credential=_FakeCredential(id=credential_id),
        token_store=_FakeTokenStore(token),
        registry=registry if registry is not None else _full_fake_registry(),
        dal=_FakeDAL(),
        observation_store=observation_store,
        observation_clock=observation_clock,
        max_turns=max_turns,
        timeout_s=timeout_s,
        per_tool_timeout_s=per_tool_timeout_s,
    )


# ---------------------------------------------------------------------------
# A fake query() — an async generator yielding canned messages. We also CAPTURE
# the options the driver built so config/token assertions can read them.
# ---------------------------------------------------------------------------
def _install_fake_query(monkeypatch, messages: List[Any], capture: dict):
    if not any(
        isinstance(message, SystemMessage) and message.subtype == "init"
        for message in messages
    ):
        messages = [
            SystemMessage(subtype="init", data={"apiKeySource": "none"}),
            *messages,
        ]

    async def fake_query(*, prompt, options):
        capture["prompt"] = prompt
        capture["options"] = options
        capture["cwd_existed_during_query"] = Path(options.cwd).is_dir()
        for m in messages:
            await asyncio.sleep(0)
            yield m

    monkeypatch.setattr(mod, "query", fake_query)
    return capture


def _result_msg(*, is_error=False, subtype="success", result="final answer", usage=None, model_usage=None):
    return ResultMessage(
        subtype=subtype,
        duration_ms=10,
        duration_api_ms=8,
        is_error=is_error,
        num_turns=1,
        session_id="s1",
        total_cost_usd=0.0123,
        usage=usage if usage is not None else {"input_tokens": 11, "output_tokens": 7},
        result=result,
        model_usage=model_usage,
    )


async def _collect(driver, request) -> List[AgentEvent]:
    out = []
    async for ev in driver.stream_llm(request):
        out.append(ev)
    return out


_REQ = LLMRequest(
    model="claude-sonnet-5-5",
    instructions="You are a terse research assistant.",
    input_messages=[{"role": "user", "content": "SA feed for AAPL"}],
)


# ===========================================================================
# 1. Happy-path message -> AgentEvent mapping
# ===========================================================================
def test_happy_path_mapping(monkeypatch):
    capture: dict = {}
    msgs = [
        SystemMessage(subtype="init", data={"apiKeySource": "none", "tools": ["mcp__ark__get_sa_feed"]}),
        AssistantMessage(
            content=[ToolUseBlock(id="tu1", name="mcp__ark__get_sa_feed", input={"ticker": "AAPL"})],
            model="claude-sonnet-5-5",
        ),
        UserMessage(
            content=[ToolResultBlock(tool_use_id="tu1", content="3 articles for AAPL", is_error=False)],
        ),
        AssistantMessage(content=[TextBlock(text="Here is the AAPL summary.")], model="claude-sonnet-5-5"),
        _result_msg(),
    ]
    _install_fake_query(monkeypatch, msgs, capture)
    events = asyncio.run(_collect(_make_driver(), _REQ))

    kinds = [e.type for e in events]
    assert kinds == [EventType.tool_start, EventType.tool_end, EventType.text, EventType.done]

    start = events[0]
    assert start.data["tool"] == "mcp__ark__get_sa_feed"
    assert start.data["input"] == {"ticker": "AAPL"}

    end = events[1]
    assert end.data["tool"] == "mcp__ark__get_sa_feed"
    assert end.data["summary"].startswith("3 articles for AAPL")
    assert end.data["chars"] == len("3 articles for AAPL")

    txt = events[2]
    assert txt.data["content"] == "Here is the AAPL summary."

    done = events[3]
    assert done.data["answer"] == "final answer"
    assert done.data["provider"] == "anthropic"
    assert done.data["model"] == "claude-sonnet-5-5"
    assert done.data["tools_used"] == ["mcp__ark__get_sa_feed"]
    assert done.data["token_usage"]["input_tokens"] == 11
    assert done.data["token_usage"]["output_tokens"] == 7
    assert done.data["token_usage"]["total_tokens"] == 18
    assert done.data["token_usage"]["cost_usd"] == 0.0123


def test_result_usage_preserves_cache_token_counters(monkeypatch):
    capture: dict = {}
    msgs = [
        _result_msg(usage={
            "input_tokens": 10000,
            "output_tokens": 300,
            "cache_creation_input_tokens": 2048,
            "cache_read_input_tokens": 8192,
        }),
    ]
    _install_fake_query(monkeypatch, msgs, capture)
    events = asyncio.run(_collect(_make_driver(), _REQ))

    usage = events[-1].data["token_usage"]
    assert usage["input_tokens"] == 10000
    assert usage["output_tokens"] == 300
    assert usage["total_tokens"] == 10300
    assert usage["cache_creation_tokens"] == 2048
    assert usage["cache_read_tokens"] == 8192


def test_result_model_usage_aggregates_cache_tokens_when_top_level_missing(monkeypatch):
    capture: dict = {}
    msgs = [
        _result_msg(
            usage={},
            model_usage={
                "claude-sonnet-5-5": {
                    "input_tokens": 6000,
                    "output_tokens": 100,
                    "cache_read_input_tokens": 4096,
                },
                "claude-opus-5-5": {
                    "input_tokens": 2000,
                    "output_tokens": 50,
                    "cache_creation_input_tokens": 1024,
                },
            },
        ),
    ]
    _install_fake_query(monkeypatch, msgs, capture)
    events = asyncio.run(_collect(_make_driver(), _REQ))

    usage = events[-1].data["token_usage"]
    assert usage["input_tokens"] == 8000
    assert usage["output_tokens"] == 150
    assert usage["total_tokens"] == 8150
    assert usage["cache_creation_tokens"] == 1024
    assert usage["cache_read_tokens"] == 4096


# ===========================================================================
# 2. is_error ResultMessage -> single error terminal
# ===========================================================================
def test_is_error_result_single_error_terminal(monkeypatch):
    for subtype, expected_code in (
        ("error", None),
        ("error_max_turns", "tool_limit_reached"),
    ):
        capture: dict = {}
        msgs = [
            SystemMessage(subtype="init", data={"apiKeySource": "none"}),
            _result_msg(is_error=True, subtype=subtype, result="rate limited"),
        ]
        _install_fake_query(monkeypatch, msgs, capture)
        events = asyncio.run(_collect(_make_driver(), _REQ))

        assert len(events) == 1
        assert events[0].type == EventType.error
        assert events[0].data["error"] == "rate limited"
        assert events[0].data["provider"] == "anthropic"
        if expected_code is None:
            assert "code" not in events[0].data
        else:
            assert events[0].data["code"] == expected_code


def test_is_error_true_but_subtype_success_still_error(monkeypatch):
    # GOTCHA from 7A: subtype can be 'success' while is_error is True.
    capture: dict = {}
    msgs = [_result_msg(is_error=True, subtype="success", result="boom")]
    _install_fake_query(monkeypatch, msgs, capture)
    events = asyncio.run(_collect(_make_driver(), _REQ))
    assert [e.type for e in events] == [EventType.error]


# ===========================================================================
# 3. EOF without a ResultMessage -> synthesized single error
# ===========================================================================
def test_eof_without_result_synthesizes_error(monkeypatch):
    capture: dict = {}
    msgs = [
        SystemMessage(subtype="init", data={"apiKeySource": "none"}),
        AssistantMessage(content=[TextBlock(text="partial")], model="claude-sonnet-5-5"),
        # no ResultMessage
    ]
    _install_fake_query(monkeypatch, msgs, capture)
    events = asyncio.run(_collect(_make_driver(), _REQ))

    assert events[-1].type == EventType.error
    assert "without a result" in events[-1].data["error"]
    # exactly one terminal
    assert sum(1 for e in events if e.type in (EventType.done, EventType.error)) == 1


# ===========================================================================
# 4. Overall timeout -> error terminal
# ===========================================================================
def test_research_stop_closes_sdk_stream_without_a_failed_terminal(monkeypatch):
    async def scenario():
        entered, closed = asyncio.Event(), asyncio.Event()
        config_dirs, events = [], []

        async def query(*, prompt, options):
            config_dirs.append(Path(options.env["CLAUDE_CONFIG_DIR"]))
            try:
                yield SystemMessage(subtype="init", data={"apiKeySource": "none"})
                entered.set()
                await asyncio.Future()
            finally:
                closed.set()

        monkeypatch.setattr(mod, "query", query)

        async def consume():
            async for event in _make_driver().stream_llm(_REQ):
                events.append(event.type)

        task = asyncio.create_task(consume())
        await asyncio.wait_for(entered.wait(), timeout=5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert closed.is_set() and len(config_dirs) == 1
        assert not config_dirs[0].exists()
        assert not {EventType.error, EventType.done}.intersection(events)

    asyncio.run(scenario())


def test_overall_timeout(monkeypatch):
    capture: dict = {}

    async def slow_query(*, prompt, options):
        capture["options"] = options
        await asyncio.sleep(5.0)  # exceeds the tiny timeout below
        yield _result_msg()

    monkeypatch.setattr(mod, "query", slow_query)
    driver = _make_driver(timeout_s=0.05)
    events = asyncio.run(_collect(driver, _REQ))

    assert events[-1].type == EventType.error
    assert "timed out" in events[-1].data["error"]
    assert sum(1 for e in events if e.type in (EventType.done, EventType.error)) == 1


def test_driver_default_max_turns_is_not_hidden_eight():
    assert _make_driver()._max_turns == 60


def test_zero_timeout_disables_overall_timeout(monkeypatch):
    async def slow_but_finishes_query(*, prompt, options):
        await asyncio.sleep(0.01)
        yield SystemMessage(subtype="init", data={"apiKeySource": "none"})
        yield _result_msg()

    monkeypatch.setattr(mod, "query", slow_but_finishes_query)
    driver = _make_driver(timeout_s=0)
    events = asyncio.run(_collect(driver, _REQ))

    assert events[-1].type == EventType.done


def test_zero_max_turns_omits_sdk_max_turns(monkeypatch):
    capture: dict = {}
    _install_fake_query(monkeypatch, [_result_msg()], capture)
    req = LLMRequest(
        model="claude-opus-5-5",
        instructions="You are a terse research assistant.",
        input_messages=[{"role": "user", "content": "hard question"}],
    )

    events = asyncio.run(_collect(_make_driver(max_turns=0), req))

    assert events[-1].type == EventType.done
    assert capture["options"].max_turns is None


# ===========================================================================
# 5. SDK exception while streaming -> single error terminal (redacted)
# ===========================================================================
def test_sdk_exception_while_streaming(monkeypatch):
    async def boom_query(*, prompt, options):
        if False:
            yield None  # make it a generator
        raise RuntimeError("connection died token=" + TOKEN)

    monkeypatch.setattr(mod, "query", boom_query)
    events = asyncio.run(_collect(_make_driver(), _REQ))

    assert events[-1].type == EventType.error
    assert TOKEN not in events[-1].data["error"]
    assert sum(1 for e in events if e.type in (EventType.done, EventType.error)) == 1


# ===========================================================================
# 6. Exactly-one-terminal: extra messages after ResultMessage are not emitted
# ===========================================================================
def test_exactly_one_terminal_stops_after_done(monkeypatch):
    capture: dict = {}
    msgs = [
        _result_msg(),
        AssistantMessage(content=[TextBlock(text="late text")], model="m"),  # must be ignored
        _result_msg(),  # second terminal must be ignored
    ]
    _install_fake_query(monkeypatch, msgs, capture)
    events = asyncio.run(_collect(_make_driver(), _REQ))
    assert [e.type for e in events] == [EventType.done]


# ===========================================================================
# 7. Config posture: dontAsk, tools=[], allowed_tools mcp__ark__, setting_sources=[]
# ===========================================================================
def test_options_config_posture(monkeypatch):
    from src.auth_drivers.claude_agent_sdk_runtime import (
        REVIEWED_DISALLOWED_TOOLS,
        require_reviewed_claude_agent_runtime,
    )

    capture: dict = {}
    _install_fake_query(monkeypatch, [_result_msg()], capture)
    asyncio.run(_collect(_make_driver(), _REQ))

    opts = capture["options"]
    assert opts.permission_mode == "dontAsk"
    assert opts.tools == []
    assert opts.disallowed_tools == list(REVIEWED_DISALLOWED_TOOLS)
    assert opts.setting_sources == []
    assert opts.strict_mcp_config is True
    assert opts.verbatim_prompts is True
    assert opts.max_buffer_size == 2 * MODEL_JSON_STRING_BYTES + 65536
    assert Path(opts.cli_path).resolve() == require_reviewed_claude_agent_runtime().cli_path
    assert Path(opts.cwd).is_absolute()
    assert capture["cwd_existed_during_query"] is True
    assert Path(opts.cwd).exists() is False
    assert opts.model == "claude-sonnet-5-5"
    assert opts.system_prompt == "You are a terse research assistant."
    # allowed_tools are exactly the mcp__ark__ names for the allowlist
    assert set(opts.allowed_tools) == {"mcp__ark__" + n for n in _RESEARCH_READONLY_TOOLS}
    assert all(t.startswith("mcp__ark__") for t in opts.allowed_tools)
    assert opts.fallback_model is None
    assert opts.resume is None
    assert opts.continue_conversation is False
    assert opts.session_id is None

    assert opts.fork_session is False
    assert opts.session_store is None
    assert opts.add_dirs == []
    assert opts.settings is None
    assert opts.extra_args == {}
    assert opts.plugins == []
    assert opts.agents is None
    assert opts.skills is None
    assert callable(opts.stderr)

    from claude_agent_sdk._internal.transport.subprocess_cli import (
        SubprocessCLITransport,
    )

    transport = SubprocessCLITransport(prompt="probe", options=opts)
    command = transport._build_command()
    assert command[0] == str(require_reviewed_claude_agent_runtime().cli_path)
    assert command[command.index("--tools") + 1] == ""
    assert command[command.index("--allowedTools") + 1] == ",".join(opts.allowed_tools)
    assert command[command.index("--disallowedTools") + 1] == ",".join(
        REVIEWED_DISALLOWED_TOOLS
    )
    assert command[command.index("--permission-mode") + 1] == "dontAsk"
    assert "--strict-mcp-config" in command
    assert "--setting-sources=" in command


# ===========================================================================
# 8. Token handling: env carries token + ANTHROPIC_API_KEY=="" ; never in events
# ===========================================================================
def test_token_in_env_not_in_events(monkeypatch):
    from src.auth_drivers.claude_agent_sdk_runtime import (
        CLAUDE_INHERITED_AUTH_ENV,
    )

    monkeypatch.setenv("OPENAI_API_KEY", "unrelated-secret")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "unrelated-cloud-secret")
    capture: dict = {}
    # A tool result + answer that try to echo the token; it must never reach events.
    msgs = [
        SystemMessage(subtype="init", data={"apiKeySource": "none"}),
        AssistantMessage(
            content=[ToolUseBlock(id="t1", name="mcp__ark__get_sa_feed", input={"secret": TOKEN})],
            model="m",
        ),
        UserMessage(content=[ToolResultBlock(tool_use_id="t1", content="leak " + TOKEN, is_error=False)]),
        AssistantMessage(content=[TextBlock(text="answer " + TOKEN)], model="m"),
        _result_msg(result="done " + TOKEN),
    ]
    _install_fake_query(monkeypatch, msgs, capture)
    events = asyncio.run(_collect(_make_driver(), _REQ))

    opts = capture["options"]
    assert opts.env["CLAUDE_CODE_OAUTH_TOKEN"] == TOKEN
    assert opts.env["ANTHROPIC_API_KEY"] == ""
    assert all(opts.env[name] == "" for name in CLAUDE_INHERITED_AUTH_ENV)
    assert opts.env["OPENAI_API_KEY"] == ""
    assert opts.env["AWS_SECRET_ACCESS_KEY"] == ""
    assert "CLAUDE_CONFIG_DIR" in opts.env

    # the token must NOT appear in ANY yielded event (args echo redacted; result
    # redacted). NOTE: done.answer is the model's text and is exact-token scrubbed.
    for ev in events:
        blob = repr(ev.data)
        assert TOKEN not in blob, f"token leaked in {ev.type}: {blob[:120]}"


def test_token_never_read_from_credential_secret(monkeypatch):
    # The driver must read the token from token_store, NEVER credential.secret.
    capture: dict = {}
    _install_fake_query(monkeypatch, [_result_msg()], capture)

    class _CredWithSecret:
        id = 1
        secret = "sk-ant-CREDENTIAL-SECRET-must-not-be-used"

    store = _FakeTokenStore(TOKEN)
    driver = AnthropicClaudeCodeSdkDriver(
        credential=_CredWithSecret(),
        token_store=store,
        registry=_full_fake_registry(),
        dal=_FakeDAL(),
    )
    asyncio.run(_collect(driver, _REQ))
    assert capture["options"].env["CLAUDE_CODE_OAUTH_TOKEN"] == TOKEN
    # the credential.secret value must never be the injected token
    assert capture["options"].env["CLAUDE_CODE_OAUTH_TOKEN"] != _CredWithSecret.secret


# ===========================================================================
# 9. apiKeySource guard: a non-"none" apiKeySource aborts with one error
# ===========================================================================
def test_apikeysource_guard_aborts(monkeypatch):
    capture: dict = {}
    msgs = [
        SystemMessage(subtype="init", data={"apiKeySource": "ANTHROPIC_API_KEY"}),
        _result_msg(),  # should never be reached as a done
    ]
    _install_fake_query(monkeypatch, msgs, capture)
    events = asyncio.run(_collect(_make_driver(), _REQ))
    assert events[-1].type == EventType.error
    assert "subscription" in events[-1].data["error"].lower()
    assert sum(1 for e in events if e.type in (EventType.done, EventType.error)) == 1


@pytest.mark.parametrize("data", ({}, {"apiKeySource": None}))
def test_apikeysource_guard_rejects_missing_evidence(monkeypatch, data):
    capture: dict = {}

    async def fake_query(*, prompt, options):
        capture["called"] = True
        yield SystemMessage(subtype="init", data=data)
        yield _result_msg()

    monkeypatch.setattr(mod, "query", fake_query)
    events = asyncio.run(_collect(_make_driver(), _REQ))

    assert [event.type for event in events] == [EventType.error]
    assert events[0].data["code"] == "provider_call_failed"
    assert "auth source evidence" in events[0].data["error"]


def test_result_without_init_auth_evidence_is_rejected(monkeypatch):
    async def fake_query(*, prompt, options):
        yield _result_msg()

    monkeypatch.setattr(mod, "query", fake_query)
    events = asyncio.run(_collect(_make_driver(), _REQ))

    assert [event.type for event in events] == [EventType.error]
    assert events[0].data["code"] == "provider_call_failed"
    assert "auth source evidence" in events[0].data["error"]


def test_runtime_drift_fails_before_token_load_or_sdk_start(monkeypatch):
    from src.auth_drivers.claude_agent_sdk_runtime import (
        ClaudeAgentSdkRuntimeIncompatible,
    )

    def incompatible_runtime():
        raise ClaudeAgentSdkRuntimeIncompatible("runtime not reviewed")

    query_called = False

    async def fake_query(*, prompt, options):
        nonlocal query_called
        query_called = True
        yield _result_msg()

    store = _FakeTokenStore(TOKEN)
    driver = AnthropicClaudeCodeSdkDriver(
        credential=_FakeCredential(),
        token_store=store,
        registry=_full_fake_registry(),
        dal=_FakeDAL(),
    )
    monkeypatch.setattr(mod, "require_reviewed_claude_agent_runtime", incompatible_runtime)
    monkeypatch.setattr(mod, "query", fake_query)

    events = asyncio.run(_collect(driver, _REQ))

    assert [event.type for event in events] == [EventType.error]
    assert events[0].data["code"] == "provider_call_failed"
    assert store.loaded_with == []
    assert query_called is False


# ===========================================================================
# 10. Pre-flight: no token -> raises on first iteration (MissingCredentialError)
# ===========================================================================
def test_no_token_raises(monkeypatch):
    _install_fake_query(monkeypatch, [_result_msg()], {})
    driver = _make_driver(token=None)
    with pytest.raises(Exception) as ei:
        asyncio.run(_collect(driver, _REQ))
    assert "token" in str(ei.value).lower() or "credential" in str(ei.value).lower()


# ===========================================================================
# BRIDGE TESTS — exercise the SdkMcpTool wrappers directly (no query()).
# ===========================================================================
def _build_server_and_handlers(registry, dal, per_tool_timeout_s=45.0):
    server, sdk_tools = build_ark_mcp_server(
        registry=registry, dal=dal, token=TOKEN, per_tool_timeout_s=per_tool_timeout_s
    )
    handlers = {t.name: t.handler for t in sdk_tools}
    return server, sdk_tools, handlers


def test_bridge_builds_one_tool_per_allowlisted_name():
    _, sdk_tools, _ = _build_server_and_handlers(_full_fake_registry(), _FakeDAL())
    names = {t.name for t in sdk_tools}
    assert names == set(_RESEARCH_READONLY_TOOLS)


def test_current_quote_is_research_readonly_allowlisted():
    from src.auth_drivers.chatgpt_oauth_driver import (
        _RESEARCH_READONLY_TOOLS as openai_tools,
    )

    assert "get_current_quote" in _RESEARCH_READONLY_TOOLS
    assert "get_current_quote" in openai_tools


def test_bridge_fail_fast_on_missing_registry_tool():
    # Drop one allow-listed tool from the registry -> build must raise.
    reg = _full_fake_registry()
    reg._tools.pop(next(iter(_RESEARCH_READONLY_TOOLS)))
    with pytest.raises(Exception):
        build_ark_mcp_server(registry=reg, dal=_FakeDAL(), token=TOKEN)


@pytest.mark.parametrize("name,expected", [
    ("get_sa_feed", "AAPL"), ("get_economic_calendar", "Public calendar fixture."),
])
def test_bridge_happy_invoke_returns_content(name, expected):
    _, _, handlers = _build_server_and_handlers(_full_fake_registry(), _FakeDAL())
    out = asyncio.run(handlers[name]({"ticker": "AAPL"}))
    assert "content" in out
    assert out["content"][0]["type"] == "text"
    assert not out.get("is_error")
    assert expected in out["content"][0]["text"]


def test_bridge_handler_raises_with_token_is_redacted():
    name = "get_ticker_news"

    def raiser(dal, **kwargs):
        raise RuntimeError("downstream error key=" + TOKEN)

    reg = _full_fake_registry({name: raiser})
    _, _, handlers = _build_server_and_handlers(reg, _FakeDAL())
    out = asyncio.run(handlers[name]({"ticker": "X"}))

    assert out["is_error"] is True
    text = out["content"][0]["text"]
    assert TOKEN not in text
    # no 8+-char contiguous substring of the token either
    assert not any(TOKEN[i : i + 8] in text for i in range(0, len(TOKEN) - 7))


def test_bridge_off_allowlist_name_vetoed():
    # The Python-side veto: a wrapper asked to run a non-allowlisted name returns
    # is_error and NEVER calls the handler.
    called = {"hit": False}

    def should_not_run(dal, **kwargs):
        called["hit"] = True
        return {"ran": True}

    # Inject a tool whose registry name is NOT in the allowlist, but route it
    # through the bridge's per-name wrapper builder to assert the veto.
    out = asyncio.run(
        mod._invoke_bridged_tool(
            name="save_report",  # NOT in _RESEARCH_READONLY_TOOLS
            registry=_FakeRegistry({"save_report": _FakeToolDef("save_report", "x", should_not_run)}),
            dal=_FakeDAL(),
            token=TOKEN,
            per_tool_timeout_s=45.0,
            args={},
        )
    )
    assert out["is_error"] is True
    assert called["hit"] is False
    assert "not allowed" in out["content"][0]["text"].lower() or "allowlist" in out["content"][0]["text"].lower()


def test_bridge_preserves_admitted_result_above_old_character_cap():
    name = "get_news_brief"
    big = "A" * 50_000

    def huge(dal, **kwargs):
        return {"blob": big}

    reg = _full_fake_registry({name: huge})
    _, _, handlers = _build_server_and_handlers(reg, _FakeDAL())
    out = asyncio.run(handlers[name]({"ticker": "X"}))
    text = out["content"][0]["text"]
    assert out["is_error"] is False
    assert json.loads(text) == {"blob": big}


def test_bridge_per_tool_timeout():
    # An async handler the bridge will await-wrap; asyncio.wait_for can cancel it
    # cleanly (a blocking sync sleep would orphan a thread and stall the suite).
    name = "get_economic_calendar"

    async def slow(dal, **kwargs):
        await asyncio.sleep(5.0)
        return {"ok": True}

    out = asyncio.run(
        mod._invoke_bridged_tool(
            name=name,
            registry=_FakeRegistry({name: _FakeToolDef(name, "x", slow, result_policy=PUBLIC_TEXT)}),
            dal=_FakeDAL(),
            token=TOKEN,
            per_tool_timeout_s=0.05,
            args={},
        )
    )
    assert out["is_error"] is True
    assert "timed out" in out["content"][0]["text"].lower()


def test_bridge_sk_ant_secret_in_result_is_rejected():
    # Unknown sk-ant credentials still cannot cross the model-facing boundary.
    # A positive control ensures this is not merely an unclassified-tool veto.
    name = "get_fundamentals_analysis"
    leaked = "sk-ant-api03-" + "a" * 40
    from src.tools.schemas import FundamentalsResult
    public_value = FundamentalsResult(ticker="X", status="unavailable").model_dump()
    _, _, public_handlers = _build_server_and_handlers(
        _full_fake_registry({name: lambda dal, **kwargs: public_value}), _FakeDAL())
    public = asyncio.run(public_handlers[name]({"ticker": "X"}))
    assert public["is_error"] is False
    assert json.loads(public["content"][0]["text"])["status"] == "unavailable"

    def leaker(dal, **kwargs):
        return {**public_value, "note": "here is a secret " + leaked}

    reg = _full_fake_registry({name: leaker})
    _, _, handlers = _build_server_and_handlers(reg, _FakeDAL())
    out = asyncio.run(handlers[name]({"ticker": "X"}))
    assert out["is_error"] is True
    assert out["content"][0]["text"] == "invalid_value"
    assert leaked not in out["content"][0]["text"]


# ===========================================================================
# call_llm / discover_models / test / get_quota_status
# ===========================================================================
def test_call_llm_not_implemented():
    with pytest.raises(NotImplementedError):
        asyncio.run(_make_driver().call_llm(_REQ))


def test_discover_models_sdk_candidates(monkeypatch):
    from src.auth_drivers import claude_model_discovery as catalog
    from src.model_credentials import DiscoveredModel
    models = [DiscoveredModel(id="claude-haiku-5-5", provider="anthropic", label="Claude Haiku 5.5", source="sdk_candidate")]
    monkeypatch.setattr(catalog, "discover_candidates", lambda token: models if token == TOKEN else [])
    res = asyncio.run(_make_driver().discover_models())
    assert res.provider == "anthropic"
    assert res.status == "ok"
    assert res.models == models


def test_test_returns_non_ok_without_live_call():
    res = asyncio.run(_make_driver().test())
    # Honest: NO live call here, so test() must NEVER report a fake "ok".
    assert res.provider == "anthropic"
    assert res.status != "ok"
    assert res.status == "error"
    assert res.warning and "deferred" in res.warning


def test_test_missing_credential_without_token():
    res = asyncio.run(_make_driver(token=None).test())
    assert res.status == "missing_credential"


def test_get_quota_status_unknown():
    res = asyncio.run(_make_driver().get_quota_status())
    assert res["status"] == "unknown"
    assert res["provider"] == "anthropic"


def test_build_options_passes_reasoning_effort_to_claude_sdk(monkeypatch):
    capture: dict = {}
    _install_fake_query(monkeypatch, [_result_msg()], capture)
    req = LLMRequest(
        model="claude-opus-5-5",
        instructions="You are a terse research assistant.",
        input_messages=[{"role": "user", "content": "hard question"}],
        reasoning_effort="max",
    )

    events = asyncio.run(_collect(_make_driver(), req))

    assert events[-1].type == EventType.done
    assert capture["options"].effort == "max"


def test_build_options_omits_default_reasoning_effort(monkeypatch):
    capture: dict = {}
    _install_fake_query(monkeypatch, [_result_msg()], capture)
    req = LLMRequest(
        model="claude-opus-5-5",
        instructions="You are a terse research assistant.",
        input_messages=[{"role": "user", "content": "normal question"}],
        reasoning_effort=None,
    )

    events = asyncio.run(_collect(_make_driver(), req))

    assert events[-1].type == EventType.done
    assert capture["options"].effort is None


def test_implements_research_provider_protocol():
    from src.auth_drivers.protocol import ResearchProviderDriver

    assert isinstance(_make_driver(), ResearchProviderDriver)


# ===========================================================================
# Extra coverage — schema, block-type mappings, and the redaction-vs-prose call.
# ===========================================================================
def test_bridge_input_schema_preserves_optional_args():
    # §4: the JSON-Schema passthrough must NOT mark optional params as required.
    reg = _full_fake_registry()
    name = "get_ticker_news"
    reg._tools[name] = _FakeToolDef(
        name=name,
        description="x",
        function=lambda dal, **kw: {"ok": True},
        result_policy=PUBLIC_JSON,
        parameters=[
            _FakeParam(name="ticker", required=True),
            _FakeParam(name="days", type="integer", required=False),
        ],
    )
    _, sdk_tools, _ = _build_server_and_handlers(reg, _FakeDAL())
    t = next(t for t in sdk_tools if t.name == name)
    schema = t.input_schema
    assert schema["type"] == "object"
    assert set(schema["properties"]) == {"ticker", "days"}
    assert schema["required"] == ["ticker"]  # days is NOT required
    assert schema["properties"]["days"]["type"] == "integer"


def test_thinking_block_maps_to_thinking_content(monkeypatch):
    from claude_agent_sdk import ThinkingBlock

    capture: dict = {}
    msgs = [
        AssistantMessage(
            content=[ThinkingBlock(thinking="let me think", signature="sig")],
            model="m",
        ),
        AssistantMessage(content=[TextBlock(text="done thinking")], model="m"),
        _result_msg(),
    ]
    _install_fake_query(monkeypatch, msgs, capture)
    events = asyncio.run(_collect(_make_driver(), _REQ))
    kinds = [e.type for e in events]
    assert EventType.thinking_content in kinds
    tc = next(e for e in events if e.type == EventType.thinking_content)
    assert tc.data["thinking"] == "let me think"
    assert "signature" not in tc.data  # signature dropped


def test_tool_end_is_error_flag_is_not_terminal(monkeypatch):
    # A tool_result with is_error=True is NOT a terminal; the run continues to done.
    capture: dict = {}
    msgs = [
        AssistantMessage(
            content=[ToolUseBlock(id="t1", name="mcp__ark__get_ticker_news", input={})], model="m"
        ),
        UserMessage(content=[ToolResultBlock(tool_use_id="t1", content="boom", is_error=True)]),
        _result_msg(),
    ]
    _install_fake_query(monkeypatch, msgs, capture)
    events = asyncio.run(_collect(_make_driver(), _REQ))
    end = next(e for e in events if e.type == EventType.tool_end)
    assert end.data["is_error"] is True
    assert events[-1].type == EventType.done  # not terminated by the tool error


def test_done_answer_not_overredacted(monkeypatch):
    # The token-only scrub on model prose must NOT mangle a legitimate base64-ish
    # chart blob in the answer (the deliberate prose-vs-bridge redaction split).
    capture: dict = {}
    chart = "QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVowMTIzNDU2Nzg5"  # base64-shaped, benign
    msgs = [_result_msg(result="Chart: " + chart)]
    _install_fake_query(monkeypatch, msgs, capture)
    events = asyncio.run(_collect(_make_driver(), _REQ))
    assert events[-1].type == EventType.done
    assert chart in events[-1].data["answer"]  # preserved, not [REDACTED]


def test_stream_event_is_ignored_but_rate_limit_event_is_persisted(monkeypatch, tmp_path):
    from claude_agent_sdk import RateLimitEvent, RateLimitInfo, StreamEvent
    from src.auth_drivers.oauth_status import OAuthObservationStore

    capture: dict = {}
    observations = OAuthObservationStore(tmp_path / "profile.db")
    driver = _make_driver(
        observation_store=observations,
        observation_clock=lambda: datetime(2026, 8, 8, 12, 30, tzinfo=timezone.utc),
    )
    msgs = [
        StreamEvent(
            uuid="stream-uuid", session_id="stream-session",
            event={"type": "content_block_delta"}, parent_tool_use_id=None,
        ),
        RateLimitEvent(
            rate_limit_info=RateLimitInfo(
                status="allowed",
                resets_at=1_786_211_000,
                rate_limit_type="five_hour",
                utilization=0.18,
                overage_status="rejected",
                overage_resets_at=1_786_297_400,
                overage_disabled_reason="out_of_credits",
            ),
            uuid="rate-limit-uuid",
            session_id="rate-limit-session",
        ),
        AssistantMessage(content=[TextBlock(text="hi")], model="m"),
        _result_msg(),
    ]
    _install_fake_query(monkeypatch, msgs, capture)

    events = asyncio.run(_collect(driver, _REQ))

    assert [event.type for event in events] == [EventType.text, EventType.done]
    snapshot = observations.read_account_snapshot("local:1")
    assert snapshot is not None
    assert snapshot.provider == "anthropic"
    assert snapshot.auth_mode == "claude_code_oauth"
    assert snapshot.source == "claude_rate_limit_event"
    assert snapshot.observed_at == "2026-08-08T12:30:00+00:00"
    assert snapshot.payload.rate_limits.model_dump() == {
        "limit_id": "five_hour",
        "limit_name": None,
        "plan_type": None,
        "primary": {
            "used_percent": 18,
            "window_duration_minutes": 300,
            "resets_at": 1_786_211_000,
        },
        "secondary": None,
        "rate_limit_reached_type": None,
        "credits": None,
        "individual_limit": None,
        "spend_control_reached": None,
        "status": "allowed",
        "overage_status": "rejected",
        "overage_resets_at": 1_786_297_400,
        "overage_disabled_reason": "out_of_credits",
    }


def test_no_rate_limit_event_means_unknown_without_probe(monkeypatch, tmp_path):
    from claude_agent_sdk import StreamEvent
    from src.auth_drivers.oauth_status import OAuthObservationStore

    calls = []

    async def fake_query(*, prompt, options):
        calls.append((prompt, options))
        yield SystemMessage(subtype="init", data={"apiKeySource": "none"})
        yield StreamEvent(
            uuid="stream-uuid", session_id="stream-session",
            event={"type": "content_block_delta"}, parent_tool_use_id=None,
        )
        yield _result_msg()

    monkeypatch.setattr(mod, "query", fake_query)
    db_path = tmp_path / "missing" / "profile.db"
    driver = _make_driver(observation_store=OAuthObservationStore(db_path))

    events = asyncio.run(_collect(driver, _REQ))

    assert [event.type for event in events] == [EventType.done]
    assert len(calls) == 1
    assert not db_path.parent.exists()


@pytest.mark.parametrize("limit_type", ["seven_day_overage_included", ["malformed_optional_window"]])
def test_optional_rate_observation_cannot_discard_research_answer(monkeypatch, tmp_path, caplog, limit_type):
    from claude_agent_sdk import RateLimitEvent, RateLimitInfo
    from src.auth_drivers.oauth_status import OAuthObservationStore

    observations = OAuthObservationStore(tmp_path / "profile.db")
    driver = _make_driver(observation_store=observations)
    event = RateLimitEvent(rate_limit_info=RateLimitInfo(status="allowed_warning",
        rate_limit_type=limit_type, utilization=.75, overage_status="rejected"),
        uuid="fixture", session_id="fixture-session")
    _install_fake_query(monkeypatch, [event, _result_msg(result="Synthetic completed answer")], {})
    events = asyncio.run(_collect(driver, _REQ))
    assert [event.type for event in events] == [EventType.done]
    assert events[0].data["answer"] == "Synthetic completed answer"
    assert "malformed_optional_window" not in caplog.text


def test_rate_observation_conversion_failure_does_not_discard_research_answer(monkeypatch, caplog):
    from claude_agent_sdk import RateLimitEvent, RateLimitInfo

    driver = _make_driver(observation_store=object())
    def fail(event):
        raise ValueError("PRIVATE-OBSERVATION-CANARY")
    monkeypatch.setattr(driver, "_rate_limit_observation", fail)
    notice = RateLimitEvent(rate_limit_info=RateLimitInfo(status="allowed_warning"),
        uuid="fixture", session_id="fixture-session")
    _install_fake_query(monkeypatch, [notice, _result_msg(result="Synthetic completed answer")], {})
    events = asyncio.run(_collect(driver, _REQ))
    assert [event.type for event in events] == [EventType.done]
    assert events[0].data["answer"] == "Synthetic completed answer"
    assert "PRIVATE-OBSERVATION-CANARY" not in caplog.text
    assert any(record.levelname == "WARNING" for record in caplog.records)


def test_rate_limit_event_snapshot_is_credential_bound_and_redacted(monkeypatch, tmp_path):
    from claude_agent_sdk import RateLimitEvent, RateLimitInfo
    from src.auth_drivers.oauth_status import OAuthObservationStore

    account_sentinel = "acct_raw_should_never_be_stored"
    token_sentinel = "sk-ant-secret-raw-event-token"
    email_sentinel = "private@example.invalid"
    uuid_sentinel = "private-rate-limit-uuid"
    session_sentinel = "private-rate-limit-session"
    observations = OAuthObservationStore(tmp_path / "profile.db")
    driver = _make_driver(
        credential_id=7,
        observation_store=observations,
        observation_clock=lambda: datetime(2026, 8, 8, 12, 31, tzinfo=timezone.utc),
    )
    event = RateLimitEvent(
        rate_limit_info=RateLimitInfo(
            status="allowed_warning",
            resets_at=1_786_211_100,
            rate_limit_type="seven_day",
            utilization=0.34,
            overage_status="allowed",
            overage_disabled_reason="org_level_disabled",
            raw={
                "account_id": account_sentinel,
                "access_token": token_sentinel,
                "email": email_sentinel,
                "unknown": {"nested": "must-not-survive"},
            },
        ),
        uuid=uuid_sentinel,
        session_id=session_sentinel,
    )
    _install_fake_query(monkeypatch, [event, _result_msg()], {})

    asyncio.run(_collect(driver, _REQ))

    snapshot = observations.read_account_snapshot("local:7")
    assert snapshot is not None
    assert snapshot.account_fingerprint == hashlib.sha256(
        b"anthropic\0claude_code_oauth\0local:7"
    ).hexdigest()
    serialized = json.dumps(snapshot.model_dump(mode="json"), sort_keys=True)
    for forbidden in (
        account_sentinel,
        token_sentinel,
        email_sentinel,
        uuid_sentinel,
        session_sentinel,
        "must-not-survive",
    ):
        assert forbidden not in serialized


# ===========================================================================
# 12. 7B-6 follow-ups: multi-turn history folding + temp-config-dir cleanup
# ===========================================================================
def test_compose_input_single_user_returns_bare_content():
    assert mod._compose_input([{"role": "user", "content": "SA feed for AAPL"}]) == "SA feed for AAPL"


def test_compose_input_folds_multi_turn_history_and_drops_system():
    msgs = [
        {"role": "system", "content": "you are terse"},
        {"role": "user", "content": "what about NVDA?"},
        {"role": "assistant", "content": "NVDA looks strong"},
        {"role": "user", "content": "and AAPL?"},
    ]
    prompt = mod._compose_input(msgs)
    # every non-system turn is preserved (NOT collapsed to the last — the v1 regression)
    assert "what about NVDA?" in prompt and "NVDA looks strong" in prompt and "and AAPL?" in prompt
    assert "you are terse" not in prompt  # system goes to options.system_prompt, not the prompt
    assert "User:" in prompt and "Assistant:" in prompt  # role-labeled


def test_compose_input_empty_is_empty_string():
    assert mod._compose_input([]) == ""
    assert mod._compose_input([{"role": "system", "content": "x"}]) == ""


def test_stream_removes_temp_config_dir(monkeypatch):
    # The per-call CLAUDE_CONFIG_DIR temp dir must be rmtree'd on stream teardown
    # (else /tmp/ark_claude_cfg_* accumulates). Wrap the real mkdtemp to capture it.
    created = {}
    real_mkdtemp = mod.tempfile.mkdtemp

    def rec_mkdtemp(*a, **k):
        d = real_mkdtemp(*a, **k)
        created["dir"] = d
        return d

    monkeypatch.setattr(mod.tempfile, "mkdtemp", rec_mkdtemp)
    _install_fake_query(monkeypatch, [_result_msg()], {})
    events = asyncio.run(_collect(_make_driver(), _REQ))
    assert events[-1].type is EventType.done
    assert created.get("dir") and not os.path.exists(created["dir"])  # cleaned up


def test_stream_folds_multi_turn_prompt_into_query(monkeypatch):
    # Integration: a multi-turn request reaches query() with BOTH turns in the prompt.
    capture: dict = {}
    _install_fake_query(monkeypatch, [_result_msg()], capture)
    req = LLMRequest(
        model="claude-sonnet-5-5",
        instructions="terse",
        input_messages=[
            {"role": "user", "content": "first question"},
            {"role": "assistant", "content": "first answer"},
            {"role": "user", "content": "second question"},
        ],
    )
    asyncio.run(_collect(_make_driver(), req))
    assert "first question" in capture["prompt"] and "second question" in capture["prompt"]


def test_tool_free_driver_call_preserves_canary_contract(monkeypatch):
    capture = {}
    _install_fake_query(monkeypatch, [_result_msg(result="OK")], capture)
    driver = AnthropicClaudeCodeSdkDriver(credential=_FakeCredential(id=1),
        token_store=_FakeTokenStore(TOKEN), registry=None, dal=None, max_turns=1)
    request = LLMRequest(model=_REQ.model, instructions=_REQ.instructions,
                         input_messages=[{"role": "user", "content": "Reply OK"}], tools=[])
    events = asyncio.run(_collect(driver, request))
    assert events[-1].type == EventType.done and events[-1].data["answer"] == "OK"
    options = capture["options"]
    assert options.tools == [] and options.allowed_tools == [] and options.mcp_servers == {}
    assert options.permission_mode == "dontAsk" and options.strict_mcp_config
    assert options.setting_sources == [] and options.max_turns == 1
