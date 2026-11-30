"""Slice 7B-4 — AnthropicClaudeCodeSdkDriver: run Research on a Claude
subscription via the in-process Claude **Agent SDK** (`claude_agent_sdk.query`),
mapping its message stream to the existing `AgentEvent` vocabulary.

This supersedes the experimental 7A `claude -p --bare` driver
(`claude_code_oauth_driver.py`), which cannot read `CLAUDE_CODE_OAUTH_TOKEN`.
Design of record: docs/design/SLICE_7B3_SDK_DRIVER_DESIGN.md (all section refs
below are to it). The 7A driver's *concepts* carry over verbatim — the sync
``stream_llm`` returning ``self._stream`` (the async generator); the ``_err``
terminal-event shape; the exact-token ``_redact`` scrub; ``_DEFAULT_TIMEOUT_S``;
``discover_models`` uses bounded SDK initialization; the research transport
is swapped for ``query()`` + SDK-message mapping + an in-process MCP bridge.

ISOLATION + POSTURE (validated by the live spike 2026-06-19 — §7 Option 2):
``permission_mode="dontAsk"`` + ``tools=[]`` + ``allowed_tools=[mcp__ark__*]`` +
``setting_sources=[]`` + a fresh empty ``CLAUDE_CONFIG_DIR`` + the OAuth token and
``ANTHROPIC_API_KEY=""`` injected via ``options.env`` (NEVER os.environ). No
``bypassPermissions``, no hook. The tool surface is the in-process
``create_sdk_mcp_server`` bridge over a hardcoded read-only allowlist.

This module is the DRIVER + the ToolRegistry→SDK-tool bridge ONLY. It is NOT
wired onto the live Research path here (no factory repoint / Research-path
change — that is 7B-5/7B-6).

SECURITY (load-bearing, §4/§5/§6):
- The token lives ONLY in the token-store; it is read at call time and placed in
  ``options.env``, NEVER in argv, NEVER in ``llm_credentials.secret``, NEVER
  logged, and NEVER in any yielded ``AgentEvent``.
- Every bridge handler is wrapped in ``try/except BaseException`` that NEVER
  re-raises (an escaping exception would be echoed verbatim into model context by
  the SDK at ``query.py:716-721``).
- A Python-side in-process veto (allowlist check co-located with execution) is the
  ONE control independent of the bundled CLI.
- Successful results require trusted output-policy admission BEFORE reduction.
  Errors retain diagnostic redaction; invalid results are rejected, not rewritten.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
from contextvars import copy_context
import hashlib
import json
import logging
import math
import re
import shutil
import tempfile
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Callable, Optional

from src.agents.shared.compressor.reducers import get_reducer  # default = truncate_with_marker
from src.agents.shared.events import AgentEvent, EventType
from src.auth_drivers.api_key_drivers import MissingCredentialError
from src.auth_drivers.claude_agent_sdk_runtime import (
    CLAUDE_MODEL_BUFFER_CHARS,
    ClaudeAgentSdkRuntimeIncompatible,
    ClaudeSubscriptionAuthSourceUnverified,
    REVIEWED_DISALLOWED_TOOLS,
    build_claude_child_environment,
    discard_claude_sdk_stderr,
    require_reviewed_claude_agent_runtime,
    require_subscription_auth_source,
)
from src.auth_drivers.oauth_status import (
    OAuthAccountObservation,
    OAuthAccountPayload,
    OAuthObservationStore,
    OAuthRateLimitSnapshot,
    OAuthRateLimitWindow,
    OAuthUsageSummary,
)
from src.agents.shared.output_boundary import OutputBoundaryError
from src.auth_drivers.protocol import LLMRequest
from src.model_credentials import ModelDiscoveryResult, ModelTestResult, _seed_models

# query is imported at module level so tests can monkeypatch
# ``claude_code_sdk_driver.query`` with a fake async generator (NO live calls).
from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    RateLimitEvent,
    ResultMessage,
    ServerToolResultBlock,
    ServerToolUseBlock,
    SystemMessage,
    TextBlock,
    ThinkingBlock,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
    create_sdk_mcp_server,
    query,
    tool,
)

logger = logging.getLogger(__name__)

# --- constants (from §4; 7A values reused where noted) ----------------------
_DEFAULT_TIMEOUT_S = 900.0      # session/stream wall-clock; 0 disables (§6 channel f)
_PER_TOOL_TIMEOUT_S = 45.0      # NEW — bounds one in-process tool call (§4)
_SUMMARY_CAP = 200              # reuse 7A — event/history preview (§4)
_DEFAULT_MAX_TURNS = 60         # mirrors AgentConfig.max_tool_calls; no hidden 8-turn cap

_RATE_LIMIT_STATUSES = frozenset({"allowed", "allowed_warning", "rejected"})
_RATE_LIMIT_WINDOWS = {
    "five_hour": 5 * 60,
    "seven_day": 7 * 24 * 60,
    "seven_day_opus": 7 * 24 * 60,
    "seven_day_sonnet": 7 * 24 * 60,
    "overage": None,
}
_STABLE_REASON_RE = re.compile(r"^[a-z0-9_]{1,64}$")

_MCP_SERVER_NAME = "ark"
_MCP_PREFIX = "mcp__ark__"

# §3 Tier-1 allowlist. Hardcoded frozenset — NOT derived
# from the registry `category` field (which is free-text, not a safety boundary).
_RESEARCH_READONLY_TOOLS: frozenset[str] = frozenset(
    {
        "get_sa_feed",
        "get_sa_digest",
        "get_sa_alpha_picks",
        "get_sa_company_data",
        "get_sa_article_detail",
        "get_sa_holding_period",
        "get_sa_article_review",
        "get_sa_article_review_evidence",
        "get_sa_article_research",
        "get_sa_comment_focus",
        "get_portfolio_holdings",
        "compare_financial_sources",
        "calculate_compound_growth",
        "calculate_dcf",
        "calculate_implied_valuation",
        "calculate_peer_statistics",
        "calculate_weighted_scenarios",
        "get_ticker_news",
        "get_news_brief",
        "search_news_advanced",
        "get_ticker_prices",
        "get_current_quote",
        "get_price_change",
        "get_ticker_data_coverage",
        "get_fundamentals_analysis",
        "list_sec_filings",
        "get_sec_financial_facts",
        "read_sec_filing",
        "get_economic_calendar",
        "get_security_lifecycle_review",
        "list_security_lifecycle_reviews",
    }
)


# ===========================================================================
# Diagnostics retain exact-secret projection followed by the bounded heuristic.
# ===========================================================================
def _redact_bridge(text: Any, token: Optional[str]) -> str:
    """Diagnostic-only exact-secret projection plus lossy shape redaction.

    Never use this helper for successful tool data or research prose.
    """
    from src.auth_drivers.runtime_binding import sanitize_runtime_error

    return sanitize_runtime_error(text, api_key=token)


def _int_token(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _usage_get(usage: Any, key: str) -> Any:
    if isinstance(usage, dict):
        return usage.get(key)
    return getattr(usage, key, None)


def _aggregate_model_usage(model_usage: Any) -> dict[str, int]:
    totals = {
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_creation_tokens": 0,
        "cache_read_tokens": 0,
    }
    if not isinstance(model_usage, dict):
        return totals
    for usage in model_usage.values():
        totals["input_tokens"] += _int_token(_usage_get(usage, "input_tokens"))
        totals["output_tokens"] += _int_token(_usage_get(usage, "output_tokens"))
        totals["cache_creation_tokens"] += _int_token(_usage_get(usage, "cache_creation_input_tokens"))
        totals["cache_read_tokens"] += _int_token(_usage_get(usage, "cache_read_input_tokens"))
    return totals


def _result_token_usage(msg: ResultMessage) -> dict[str, Any]:
    usage = msg.usage or {}
    model_totals = _aggregate_model_usage(getattr(msg, "model_usage", None))
    in_tokens = _int_token(_usage_get(usage, "input_tokens")) or model_totals["input_tokens"]
    out_tokens = _int_token(_usage_get(usage, "output_tokens")) or model_totals["output_tokens"]
    cache_create = _int_token(_usage_get(usage, "cache_creation_input_tokens")) or model_totals["cache_creation_tokens"]
    cache_read = _int_token(_usage_get(usage, "cache_read_input_tokens")) or model_totals["cache_read_tokens"]
    token_usage: dict[str, Any] = {
        "input_tokens": in_tokens,
        "output_tokens": out_tokens,
        "total_tokens": in_tokens + out_tokens,
    }
    if isinstance(msg.total_cost_usd, (int, float)):
        token_usage["cost_usd"] = msg.total_cost_usd
    if cache_create:
        token_usage["cache_creation_tokens"] = cache_create
    if cache_read:
        token_usage["cache_read_tokens"] = cache_read
    return token_usage


# ===========================================================================
# ToolRegistry → SDK-tool BRIDGE (§4)
# ===========================================================================
async def _invoke_bridged_tool(
    *,
    name: str,
    registry: Any,
    dal: Any,
    token: Optional[str],
    per_tool_timeout_s: float,
    args: Optional[dict],
) -> dict:
    """Run ONE allow-listed ArkScope tool and return an SDK tool-result dict.

    The CRITICAL §4 invariant: this function is *structurally incapable* of
    letting an exception escape — everything is inside ``try/except
    BaseException``. On any failure (off-allowlist veto, timeout, handler raise)
    it returns ``{"content": [...], "is_error": True}`` with REDACTED text.

    Ordering of guarantees:
      1. Python-side veto: name must be in the allowlist (CLI-independent gate).
      2. ``asyncio.wait_for(per_tool_timeout_s)`` bounds a hung tool.
      3. Trusted result policy validates and checks the complete value, then
         reducers retain domain validation and explicit per-tool budgets.
    """
    args = args or {}
    try:
        # (1) Python-side in-process veto — fail-closed, CLI-independent (§4).
        if name not in _RESEARCH_READONLY_TOOLS:
            return {
                "content": [{"type": "text", "text": "invalid_value: tool is not allowed (allowlist veto)"}],
                "is_error": True,
            }

        tool_def = registry.get(name) if registry is not None else None
        if tool_def is None:
            return {
                "content": [{"type": "text", "text": "invalid_value: tool is not registered"}],
                "is_error": True,
            }

        from src.agents.shared.output_events import check_output_value
        from src.tools.result_policy import tool_output_guard

        args = check_output_value(args, guard=tool_output_guard(token))
        fn = tool_def.function
        requires_dal = getattr(tool_def, "requires_dal", True)
        from src.sec_research.tool_results import SEC_TOOL_NAMES, active_budget

        async def _run() -> Any:
            if name in SEC_TOOL_NAMES:
                from src.sec_research.tool_execution import invoke_sec_tool
                return await invoke_sec_tool(name, args, timeout_s=per_tool_timeout_s)
            # Async handlers: await directly (wait_for cancels the coroutine cleanly).
            if asyncio.iscoroutinefunction(fn):
                return await (fn(dal, **args) if requires_dal else fn(**args))
            # Sync ArkScope handlers (``function(dal, **kwargs)``) run OFF the loop so
            # wait_for can interrupt the *await*. Use a DEDICATED single-thread pool,
            # NOT asyncio.to_thread: to_thread uses the loop's DEFAULT executor, and
            # asyncio.run() blocks on shutdown_default_executor(wait=True) at teardown
            # — a flaky hang (worse if a wait_for timeout orphans the worker thread,
            # which Python cannot kill). A dedicated pool shut down wait=False +
            # cancel_futures=True leaves the default executor untouched and never
            # blocks the loop/run on an orphaned call.
            call = (lambda: fn(dal, **args)) if requires_dal else (lambda: fn(**args))
            if name == "get_fundamentals_analysis":
                from src.fundamentals.execution import invoke_financial_tool
                return await invoke_financial_tool(call)
            loop = asyncio.get_running_loop()
            pool = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="ark-bridge")
            try:
                return await loop.run_in_executor(pool, copy_context().run, call)
            finally:
                pool.shutdown(wait=False, cancel_futures=True)

        # (2) per-tool wall-clock.
        try:
            # SEC owns deadline, stop and worker join; preserve its typed result.
            raw = (await _run() if name in SEC_TOOL_NAMES else
                   await asyncio.wait_for(_run(), timeout=per_tool_timeout_s))
        except asyncio.TimeoutError:
            return {
                "content": [{"type": "text", "text": f"tool '{name}' timed out after {per_tool_timeout_s}s"}],
                "is_error": True,
            }

        # Byte admission owns the transport cap; reducers still validate envelopes.
        from src.tools.result_policy import admit_tool_result, tool_output_guard

        as_str = admit_tool_result(
            raw, policy=getattr(tool_def, "result_policy", None), guard=tool_output_guard(token),
        )
        # Reducers use characters or UTF-8 bytes; passthrough must fit either.
        budget = len(as_str.encode("utf-8"))
        if name == "get_fundamentals_analysis":
            from src.fundamentals.tool_results import apply_financial_result_budget
            return {"content": [{"type": "text", "text": apply_financial_result_budget(as_str, dal)}],
                    "is_error": False}
        if name in SEC_TOOL_NAMES:
            from src.agents.shared.security import wrap_tool_result
            as_str = wrap_tool_result(as_str, name)
            budget = active_budget()
        reducer = get_reducer(name)
        sized, _meta = reducer(as_str, budget=budget)
        return {"content": [{"type": "text", "text": sized}], "is_error": False}
    except BaseException as exc:  # noqa: BLE001 — §4 CRITICAL: NEVER let it escape.
        from src.tools.result_policy import sanitize_tool_error

        return {
            "content": [{"type": "text", "text": sanitize_tool_error(exc, token=token)}],
            "is_error": True,
        }


def _ark_input_schema(tool_def: Any) -> dict:
    """Build a JSON-Schema dict from ArkScope ToolParameters.

    Preferred passthrough form (§4): ``{"type":"object","properties":{...},
    "required":[...]}`` — preserves OPTIONAL args (the dict-of-types form marks
    every key required).
    """
    properties: dict = {}
    required: list[str] = []
    _JSON_TYPES = {
        "string": "string",
        "integer": "integer",
        "number": "number",
        "boolean": "boolean",
        "array": "array",
        "object": "object",
    }
    for p in getattr(tool_def, "parameters", None) or []:
        prop: dict = {"type": _JSON_TYPES.get(getattr(p, "type", "string"), "string")}
        if getattr(p, "description", None):
            prop["description"] = p.description
        if getattr(p, "enum", None):
            prop["enum"] = p.enum
        if getattr(p, "items", None) is not None:
            prop["items"] = p.items
        properties[p.name] = prop
        if getattr(p, "required", True):
            required.append(p.name)
    schema: dict = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required
    return schema


def build_ark_mcp_server(
    *,
    registry: Any,
    dal: Any,
    token: Optional[str],
    per_tool_timeout_s: float = _PER_TOOL_TIMEOUT_S,
):
    """Build the in-process ``ark`` MCP server over the read-only allowlist.

    Returns ``(server_config, sdk_tools)``. FAIL-FAST: asserts at build time that
    EVERY name in the allowlist exists in the registry (catches registry drift).
    """
    # Build-time fail-fast on registry drift (§3).
    missing = sorted(n for n in _RESEARCH_READONLY_TOOLS if (registry is None or registry.get(n) is None))
    if missing:
        raise RuntimeError(
            f"ToolRegistry is missing allow-listed Research tools: {missing} "
            "(allowlist/registry drift — fix the allowlist or registry)"
        )

    sdk_tools = []
    for name in sorted(_RESEARCH_READONLY_TOOLS):
        tool_def = registry.get(name)
        description = getattr(tool_def, "description", name) or name
        schema = _ark_input_schema(tool_def)

        def _make_handler(_name: str):
            async def _handler(args: dict) -> dict:
                return await _invoke_bridged_tool(
                    name=_name,
                    registry=registry,
                    dal=dal,
                    token=token,
                    per_tool_timeout_s=per_tool_timeout_s,
                    args=args,
                )

            return _handler

        sdk_tool = tool(name, description, schema)(_make_handler(name))
        sdk_tools.append(sdk_tool)

    server = create_sdk_mcp_server(name=_MCP_SERVER_NAME, tools=sdk_tools)
    return server, sdk_tools


# ===========================================================================
# Terminal/error event helpers (§6 — mirror 7A so the reducer reads identical keys)
# ===========================================================================
def _err(request: LLMRequest, message: str, *, code: Optional[str] = None) -> AgentEvent:
    data = {"error": message, "provider": "anthropic", "model": request.model}
    if code is not None:
        data["code"] = code
    return AgentEvent(EventType.error, data)


def _bounded_utilization(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    normalized = float(value)
    if not math.isfinite(normalized) or not 0 <= normalized <= 1:
        return None
    return normalized


def _unix_timestamp(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


# ===========================================================================
# The driver
# ===========================================================================
class AnthropicClaudeCodeSdkDriver:
    """ResearchProviderDriver for (anthropic, claude_code_oauth) via the Agent SDK."""

    provider = "anthropic"
    auth_mode = "claude_code_oauth"

    def __init__(
        self,
        *,
        credential: Any = None,
        token_store: Any = None,
        registry: Any = None,
        dal: Any = None,
        observation_store: OAuthObservationStore | None = None,
        observation_clock: Callable[[], datetime] | None = None,
        max_turns: int = _DEFAULT_MAX_TURNS,
        timeout_s: float = _DEFAULT_TIMEOUT_S,
        per_tool_timeout_s: float = _PER_TOOL_TIMEOUT_S,
    ):
        self.credential = credential
        self._token_store = token_store
        self._registry = registry
        self._dal = dal
        self._observation_store = observation_store
        self._observation_clock = observation_clock or (lambda: datetime.now(timezone.utc))
        self._max_turns = max_turns
        self._timeout_s = timeout_s
        self._per_tool_timeout_s = per_tool_timeout_s
        self._credential_id = (
            f"local:{credential.id}"
            if credential is not None and getattr(credential, "id", None) is not None
            else None
        )

    # --- auth state ------------------------------------------------------
    @property
    def is_authenticated(self) -> bool:
        return self._load_token() is not None

    async def authenticate(self) -> None:  # token is pasted via the import route
        return None

    async def refresh_if_needed(self) -> None:  # setup-token is a long-lived paste
        return None

    async def get_quota_status(self) -> dict[str, Any]:
        # Honest UNKNOWN — there is no real subscription-remaining probe (§ R-COST).
        return {"provider": self.provider, "auth_mode": self.auth_mode, "status": "unknown"}

    async def logout(self) -> None:  # token lives in the token-store; logout is instance-local
        return None

    async def call_llm(self, request: LLMRequest):
        raise NotImplementedError(
            "AnthropicClaudeCodeSdkDriver is stream-only; use stream_llm"
        )

    def _load_token(self) -> Optional[str]:
        # The token comes from the token-store ONLY — NEVER credential.secret (§5).
        if self._token_store is None or not self._credential_id:
            return None
        rec = self._token_store.load(
            provider="anthropic", auth_mode="claude_code_oauth", credential_id=self._credential_id,
        )
        return rec.access_token if rec and getattr(rec, "access_token", None) else None

    # --- the Research stream --------------------------------------------
    def stream_llm(self, request: LLMRequest) -> AsyncIterator[AgentEvent]:
        # sync def returning an async generator (per the AuthDriver contract —
        # do NOT await this; ``async for`` over it).
        from src.agents.shared.output_events import protect_events

        return protect_events(self._stream(request))

    def _build_options(
        self,
        request: LLMRequest,
        token: str,
        server: Any,
        config_dir: str,
        *,
        cli_path: str,
    ) -> ClaudeAgentOptions:
        # §1/§2/§5/§7. The token + empty API key + isolated config dir go via
        # options.env (NEVER os.environ). dontAsk + tools=[] + allowed_tools +
        # setting_sources=[] is the validated locked posture.
        allowed = [_MCP_PREFIX + n for n in sorted(_RESEARCH_READONLY_TOOLS)] if server is not None else []
        max_turns = self._max_turns if self._max_turns > 0 else None
        return ClaudeAgentOptions(
            model=request.model,
            effort=request.reasoning_effort,
            system_prompt=request.instructions,
            mcp_servers={_MCP_SERVER_NAME: server} if server is not None else {},
            allowed_tools=allowed,
            tools=[],                       # disable ALL built-ins (--tools "")
            disallowed_tools=list(REVIEWED_DISALLOWED_TOOLS),
            setting_sources=[],             # no user/project/local .claude
            strict_mcp_config=True,         # ignore any auto-loaded MCP config
            verbatim_prompts=True,          # prose is data, not CLI file/command syntax
            permission_mode="dontAsk",      # deny anything not pre-approved
            stderr=discard_claude_sdk_stderr,
            max_buffer_size=CLAUDE_MODEL_BUFFER_CHARS,
            cli_path=cli_path,               # reviewed bundled binary; never PATH
            cwd=config_dir,                  # neutral, per-call directory
            max_turns=max_turns,
            env=build_claude_child_environment(
                token=token,
                config_dir=config_dir,
            ),
        )

    async def _stream(self, request: LLMRequest) -> AsyncIterator[AgentEvent]:
        from src.model_capabilities import model_execution_admission_detail

        detail = model_execution_admission_detail(request.model, auth_mode="claude_code_oauth")
        if detail is not None:
            yield _err(request, "The selected model cannot execute this request.", code=detail["code"])
            return
        # Pre-flight failures may raise on first iteration (the only sanctioned
        # exceptions, mirroring 7A). Once query() begins, every failure becomes a
        # single in-band terminal `error`.
        try:
            runtime = require_reviewed_claude_agent_runtime()
        except ClaudeAgentSdkRuntimeIncompatible as exc:
            yield _err(request, str(exc), code="provider_call_failed")
            return

        token = self._load_token()
        if not token:
            raise MissingCredentialError(
                "no Claude setup-token stored for this credential -- import it in Settings"
            )

        from src.agents.shared.output_boundary import remember_output_secret

        remember_output_secret(token)

        server = None
        if self._registry is not None:
            server, _sdk_tools = build_ark_mcp_server(
                registry=self._registry, dal=self._dal, token=token,
                per_tool_timeout_s=self._per_tool_timeout_s,
            )
        config_dir = tempfile.mkdtemp(prefix="ark_claude_cfg_")
        options = self._build_options(
            request,
            token,
            server,
            config_dir,
            cli_path=str(runtime.cli_path),
        )
        logger.info(
            "claude agent-sdk (subscription) model=%s max_turns=%s timeout_s=%s",
            request.model, self._max_turns, self._timeout_s,
        )

        prompt = _compose_input(request.input_messages)
        tool_names: dict[str, str] = {}  # tool_use_id -> name, to label tool_end
        tool_inputs: dict[str, dict] = {}
        terminal = False
        subscription_auth_verified = False
        loop = asyncio.get_event_loop()
        deadline = None if self._timeout_s <= 0 else loop.time() + self._timeout_s

        agen = query(prompt=prompt, options=options)
        try:
            while True:
                try:
                    if deadline is None:
                        msg = await agen.__anext__()
                    else:
                        remaining = deadline - loop.time()
                        if remaining <= 0:
                            yield _err(request, f"claude agent-sdk timed out after {self._timeout_s}s")
                            terminal = True
                            return
                        msg = await asyncio.wait_for(agen.__anext__(), timeout=remaining)
                except StopAsyncIteration:
                    break  # EOF
                except asyncio.TimeoutError:
                    yield _err(request, f"claude agent-sdk timed out after {self._timeout_s}s")
                    terminal = True
                    return
                except asyncio.CancelledError:
                    raise
                except BaseException as exc:  # noqa: BLE001 — SDK exception while streaming (§6c)
                    yield _err(request, _redact_bridge(str(exc), token)[:500])
                    terminal = True
                    return

                if isinstance(msg, SystemMessage) and msg.subtype == "init":
                    try:
                        require_subscription_auth_source(msg.data)
                    except ClaudeSubscriptionAuthSourceUnverified as exc:
                        yield _err(request, str(exc), code="provider_call_failed")
                        terminal = True
                        return
                    subscription_auth_verified = True
                elif isinstance(msg, (AssistantMessage, UserMessage, ResultMessage)):
                    if not subscription_auth_verified:
                        yield _err(
                            request,
                            "Claude subscription auth source evidence is missing or "
                            "malformed; refusing to continue the model call.",
                            code="provider_call_failed",
                        )
                        terminal = True
                        return

                for ev in self._map(msg, request, token, tool_names, tool_inputs):
                    if ev.type in (EventType.done, EventType.error):
                        terminal = True
                    yield ev
                    if terminal:
                        return

            # EOF without a terminal -> synthesize ONE error (never a silent done).
            if not terminal:
                message = (
                    "claude agent-sdk stream ended without a result"
                    if subscription_auth_verified
                    else "Claude subscription auth source evidence is missing or "
                    "malformed; refusing to continue the model call."
                )
                yield _err(request, message, code="provider_call_failed")
        except OutputBoundaryError as exc:
            yield _err(request, exc.code, code="provider_call_failed")
        finally:
            # cancel / GeneratorExit / any exit -> tear down the SDK session FIRST
            # (the subprocess uses CLAUDE_CONFIG_DIR), then remove the per-call temp
            # config dir so /tmp/ark_claude_cfg_* does not accumulate over long
            # AI-研究 use. Both best-effort; teardown must never raise out.
            aclose = getattr(agen, "aclose", None)
            if aclose is not None:
                try:
                    await aclose()
                except BaseException:  # noqa: BLE001 — teardown must never raise out
                    pass
            shutil.rmtree(config_dir, ignore_errors=True)

    # --- SDK message -> AgentEvent (§6) ---------------------------------
    def _map(
        self, msg: Any, request: LLMRequest, token: Optional[str], tool_names: dict[str, str],
        tool_inputs: Optional[dict[str, dict]] = None,
    ) -> list[AgentEvent]:
        """Map one SDK message to zero-or-more AgentEvents. Any unmapped type is
        IGNORED (non-terminal) per the §6 by-policy catch-all."""
        out: list[AgentEvent] = []

        if isinstance(msg, AssistantMessage):
            for block in msg.content or []:
                if isinstance(block, TextBlock):
                    txt = block.text or ""
                    if txt:
                        out.append(AgentEvent(EventType.text, {"content": txt}))
                elif isinstance(block, ThinkingBlock):
                    out.append(
                        AgentEvent(EventType.thinking_content, {"thinking": block.thinking})
                    )
                elif isinstance(block, (ToolUseBlock, ServerToolUseBlock)):
                    from src.agents.shared.output_events import check_output_value
                    from src.tools.result_policy import tool_output_guard

                    check_output_value(
                        {"tool": block.name, "input": block.input, "call_id": block.id},
                        guard=tool_output_guard(token),
                    )
                    name = block.name or "tool"
                    if getattr(block, "id", None):
                        tool_names[block.id] = name
                        if tool_inputs is not None:
                            tool_inputs[block.id] = check_output_value(block.input or {}, guard=tool_output_guard(token))
                    out.append(
                        AgentEvent(
                            EventType.tool_start,
                            {"tool": name, "input": block.input or {},
                             **({"call_id": block.id} if block.id else {})},
                        )
                    )
                elif isinstance(block, ServerToolResultBlock):
                    out.append(self._tool_end_event(block.tool_use_id, block.content, None, token, tool_names, tool_inputs))
            return out

        if isinstance(msg, UserMessage):
            content = msg.content
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, ToolResultBlock):
                        out.append(
                            self._tool_end_event(
                                block.tool_use_id, block.content, block.is_error, token, tool_names, tool_inputs
                            )
                        )
            return out

        if isinstance(msg, ResultMessage):
            # The SOLE terminal. Guard BOTH is_error AND subtype=="error".
            if msg.is_error or msg.subtype in ("error", "error_max_turns"):
                err_text = (
                    msg.result
                    or (str(msg.errors) if getattr(msg, "errors", None) else None)
                    or "claude agent reported an error"
                )
                return [
                    _err(
                        request,
                        _redact_bridge(err_text, token),
                        code=(
                            "tool_limit_reached"
                            if msg.subtype == "error_max_turns"
                            else None
                        ),
                    )
                ]
            return [
                AgentEvent(
                    EventType.done,
                    {
                        "answer": msg.result or "",
                        "tools_used": sorted(set(tool_names.values())),
                        "provider": "anthropic",
                        "model": request.model,
                        "token_usage": _result_token_usage(msg),
                    },
                )
            ]

        if isinstance(msg, SystemMessage):
            # The stream loop owns the auth-evidence state; other system frames
            # remain non-terminal protocol noise.
            return out

        if isinstance(msg, RateLimitEvent):
            self._persist_rate_limit_event(msg)
            return out

        # StreamEvent / Task*/Mirror*/Hook* / anything else -> IGNORE.
        return out

    def _persist_rate_limit_event(self, event: RateLimitEvent) -> None:
        if self._observation_store is None or self._credential_id is None:
            return
        try:
            observation = self._rate_limit_observation(event)
            if observation is None:
                return
            self._observation_store.record_account_snapshot(
                credential_id=self._credential_id,
                provider=self.provider,
                auth_mode=self.auth_mode,
                observation=observation,
            )
        except Exception:  # noqa: BLE001 - telemetry must not fail the model request
            logger.warning("Claude rate-limit observation could not be persisted")

    def _rate_limit_observation(
        self, event: RateLimitEvent
    ) -> OAuthAccountObservation | None:
        info = event.rate_limit_info
        status = getattr(info, "status", None)
        if status not in _RATE_LIMIT_STATUSES:
            return None

        limit_type = getattr(info, "rate_limit_type", None)
        if limit_type not in _RATE_LIMIT_WINDOWS:
            limit_type = None
        utilization = _bounded_utilization(getattr(info, "utilization", None))
        resets_at = _unix_timestamp(getattr(info, "resets_at", None))
        window_minutes = _RATE_LIMIT_WINDOWS.get(limit_type)
        primary = None
        if any(value is not None for value in (utilization, resets_at, window_minutes)):
            primary = OAuthRateLimitWindow(
                used_percent=None if utilization is None else utilization * 100,
                window_duration_minutes=window_minutes,
                resets_at=resets_at,
            )

        overage_status = getattr(info, "overage_status", None)
        if overage_status not in _RATE_LIMIT_STATUSES:
            overage_status = None
        overage_reason = getattr(info, "overage_disabled_reason", None)
        if not isinstance(overage_reason, str) or not _STABLE_REASON_RE.fullmatch(overage_reason):
            overage_reason = None

        observed_at = self._observation_clock()
        if not isinstance(observed_at, datetime) or observed_at.tzinfo is None:
            return None
        fingerprint = hashlib.sha256(
            f"{self.provider}\0{self.auth_mode}\0{self._credential_id}".encode("utf-8")
        ).hexdigest()
        return OAuthAccountObservation(
            account_fingerprint=fingerprint,
            source="claude_rate_limit_event",
            observed_at=observed_at.astimezone(timezone.utc).isoformat(timespec="seconds"),
            payload=OAuthAccountPayload(
                rate_limits=OAuthRateLimitSnapshot(
                    limit_id=limit_type,
                    primary=primary,
                    status=status,
                    overage_status=overage_status,
                    overage_resets_at=_unix_timestamp(
                        getattr(info, "overage_resets_at", None)
                    ),
                    overage_disabled_reason=overage_reason,
                ),
                usage_summary=OAuthUsageSummary(),
            ),
        )

    def _tool_end_event(
        self,
        tool_use_id: Optional[str],
        content: Any,
        is_error: Optional[bool],
        token: Optional[str],
        tool_names: dict[str, str],
        tool_inputs: Optional[dict[str, dict]] = None,
    ) -> AgentEvent:
        name = tool_names.get(tool_use_id, "tool")
        from src.agents.shared.output_events import check_output_value
        from src.tools.result_policy import tool_output_guard

        guard = tool_output_guard(token)
        from src.sec_research.citations import citation_event_fields

        check_output_value({"tool": name, "call_id": tool_use_id}, guard=guard)
        if is_error:
            as_str = _redact_bridge(content, token)
            admitted = check_output_value(as_str, guard=guard)
            citation_fields = citation_event_fields(name, {
                "content": [{"type": "text", "text": admitted}], "is_error": True,
            })
        else:
            admitted = check_output_value(content, guard=guard)
            citation_fields = citation_event_fields(name, admitted)
            as_str = admitted if isinstance(admitted, str) else json.dumps(admitted, ensure_ascii=False)
        preview = as_str[:_SUMMARY_CAP]
        data = {"tool": name, "summary": preview, "chars": len(as_str), **citation_fields}
        if tool_use_id:
            data["call_id"] = tool_use_id
        if tool_inputs is not None and tool_use_id in tool_inputs:
            data["input"] = tool_inputs[tool_use_id]
        if is_error is not None:
            data["is_error"] = bool(is_error)
        return AgentEvent(EventType.tool_end, data)

    # --- ResearchProviderDriver surface ---------------------------------
    async def discover_models(self) -> ModelDiscoveryResult:
        from src.auth_drivers.claude_model_discovery import ClaudeCatalogError, discover_candidates

        token = self._load_token()
        if not token:
            return ModelDiscoveryResult(provider="anthropic", credential_id=self._credential_id,
                status="missing_credential", models=[], error_code="missing_credential")
        try:
            models = await asyncio.to_thread(discover_candidates, token)
        except ClaudeCatalogError as exc:
            return ModelDiscoveryResult(provider="anthropic", credential_id=self._credential_id,
                status="unsupported" if exc.code == "discovery_unavailable" else "error",
                models=[], error_code=exc.code, error=exc.code)
        except Exception:
            return ModelDiscoveryResult(provider="anthropic", credential_id=self._credential_id,
                status="error", models=[], error_code="provider_call_failed", error="provider_call_failed")
        return ModelDiscoveryResult(
            provider="anthropic",
            credential_id=self._credential_id,
            status="ok",
            models=models,
        )

    async def test(self) -> ModelTestResult:
        # Honest: NO live call here (the live smoke is §9, run by the orchestrator).
        # NEVER report a fake "ok". ModelTestResult.status is only
        # ok|missing_credential|error, so: missing_credential if no token, else a
        # deferred "error" whose warning says verify is not run in-process.
        models = _seed_models("anthropic")
        model_id = models[0].id if models else ""
        if not self._load_token():
            return ModelTestResult(
                provider="anthropic",
                credential_id=self._credential_id,
                model=model_id,
                effort="",
                status="missing_credential",
                error="no Claude setup-token stored for this credential",
            )
        return ModelTestResult(
            provider="anthropic",
            credential_id=self._credential_id,
            model=model_id,
            effort="",
            status="error",
            warning="subscription verify is deferred to the live smoke (not run in-process)",
        )


def _compose_input(input_messages: list[dict]) -> str:
    """Fold the conversation into a single prompt string for query().

    The SDK session is ISOLATED (no resume/session_store — §1), so multi-turn
    history must ride INSIDE the prompt rather than via session continuation.
    System messages are NOT folded here (they go to options.system_prompt). A lone
    user turn returns its bare content (clean single-turn); a multi-turn
    conversation is role-labeled so the model sees the prior exchange. The
    7B-6 /query/stream consumer passes input_messages=[*history, current-user]; this
    must NOT silently collapse to the last message (that was the v1 regression)."""
    turns = [m for m in (input_messages or []) if m.get("role") != "system" and m.get("content")]
    if not turns:
        return ""
    if len(turns) == 1 and turns[0].get("role") == "user":
        return str(turns[0]["content"])
    labels = {"user": "User", "assistant": "Assistant"}
    return "\n\n".join(f"{labels.get(m.get('role'), str(m.get('role')))}: {m['content']}" for m in turns)
