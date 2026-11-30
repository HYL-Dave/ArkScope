"""
OpenAI Agents SDK agent implementation.

Uses the registered model selected in the App with configurable reasoning effort for tool calling.
Provides run_query() and run_query_stream().
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from dataclasses import dataclass, field
from typing import Any, AsyncGenerator, Dict, List, Optional, Set

from src.auth_drivers.runtime_binding import register_output_api_key, sanitize_runtime_error

from ..config import get_agent_config, ReasoningEffort
from ..shared.events import AgentEvent, EventType
from ..shared.output_boundary import OutputBoundaryError, output_scope
from ..shared.output_events import check_output_value, protect_event_stream, protect_output_text
from ..shared.prompts import SYSTEM_PROMPT
from ..shared.replay import (
    ReplayCapture,
    _SERVER_TOOL_KINDS_BY_PROVIDER,
    _canonical_tool_name,
    is_capture_enabled,
)
from ..shared.server_tools import openai_server_tools
from ..shared.scratchpad import Scratchpad
from ..shared.token_tracker import TokenTracker

logger = logging.getLogger(__name__)

# ── Responses transport ─────────────────────────────────────────
# Scope: ONLY the OpenAI Agents SDK Responses transport global. This does not
# affect frontend SSE, Anthropic streaming, market-data websockets, or native
# host capture. The Agents SDK defaults to HTTP. ArkScope previously forced
# websocket for speed, but desktop Research runs have seen websocket close-frame
# failures. Keep websocket available as an explicit opt-in for selected long /
# tool-heavy runs, while defaulting to HTTP for correctness and easier live
# verification.
def _openai_responses_transport_from_env() -> str:
    raw = os.environ.get("ARKSCOPE_OPENAI_RESPONSES_TRANSPORT", "http").strip().lower()
    return "websocket" if raw == "websocket" else "http"


def _configure_openai_responses_transport(*, set_transport=None) -> None:
    try:
        if set_transport is None:
            from agents import set_default_openai_responses_transport as set_transport
        transport = _openai_responses_transport_from_env()
        set_transport(transport)
        logger.info("OpenAI Responses API transport: %s", transport)
    except (ImportError, Exception) as _transport_err:
        logger.debug("OpenAI Responses transport configuration skipped: %s", _transport_err)


def _disable_sdk_trace_export() -> None:
    try:
        from agents import set_trace_processors, set_tracing_disabled
    except ModuleNotFoundError as exc:
        if exc.name == "agents":
            return
        raise
    # Disabling sensitive fields alone still allows the SDK to upload event metadata.
    set_tracing_disabled(True)
    set_trace_processors([])


_disable_sdk_trace_export()
_configure_openai_responses_transport()

# ── Model output limits ────────────────────────────────────────
# max_output_tokens 包含 reasoning tokens + visible output（跟 Anthropic max_tokens 相同概念）
# 不設此值時 API 預設未文件化，可能僅 2K-4K，對高 reasoning effort 不夠。
# 值為 registry 事實（src/model_capabilities.py）— P2.7 convergence。
from src.model_capabilities import all_models as _all_capabilities
from src.model_capabilities import capability_for as _capability_for
from src.model_capabilities import model_execution_admission_detail

_OPENAI_MODEL_MAX_OUTPUT = {
    c.id: c.max_output
    for c in _all_capabilities("openai")
    if c.max_output is not None
}
_OPENAI_DEFAULT_MAX_OUTPUT = 128000


def _get_openai_max_output(model: str) -> int:
    """Return the model's maximum output token limit."""
    cap = _capability_for(model)
    if cap is not None and cap.provider == "openai":
        if cap.max_output is None:
            raise ValueError({"code": "model_output_limit_unknown", "field": "model"})
        return cap.max_output
    return _OPENAI_DEFAULT_MAX_OUTPUT


def _configure_inline_compaction(agent, config):
    """Keep native compaction on the selected request and its bound client."""
    config.require_valid_research_context()
    if not config.server_compaction:
        return False
    try:
        from dataclasses import replace
        from agents.models.openai_responses import OpenAIResponsesModel

        model = agent.model
        if not isinstance(model, OpenAIResponsesModel) or model._client is None:
            raise ValueError("selected client missing")
        threshold = config.provider_compaction_threshold(model.model)
        if threshold is None:
            return False
        cap = _capability_for(model.model)
        if cap is None or cap.provider != "openai":
            raise ValueError("context limit unknown")
        agent.model_settings = replace(agent.model_settings,
            context_management=[{"type": "compaction", "compact_threshold": threshold}])
    except Exception:
        from src.research_errors import ResearchContextError
        raise ResearchContextError("research_compaction_unavailable",
            "Enabled provider compaction could not bind to the selected model and client.") from None
    return True


@dataclass
class ToolExtraction:
    """Result of extracting tool info from Runner.run() result."""
    tools_used: List[str] = field(default_factory=list)
    tool_calls_detail: List[Dict[str, Any]] = field(default_factory=list)
    tickers: Set[str] = field(default_factory=set)


def _extract_tool_info(
    result,
    pad: Scratchpad,
    tracker: TokenTracker,
    model_name: str,
    capture: Optional[ReplayCapture] = None,
) -> ToolExtraction:
    """Extract tool calls, results, tickers from Runner result.

    Shared by all 3 run functions to avoid logic drift.
    Uses call_id mapping to correctly associate results with calls.

    When ``capture`` is supplied, each (call, result) pair is also
    forwarded to ``ReplayCapture.record_tool_call`` with canonical
    tool names + the bridge name on ``provider_tool_name``. Capture
    failures are logged but do not interrupt extraction.
    """
    ext = ToolExtraction()
    if not hasattr(result, "raw_responses"):
        return ext

    tracker.record_openai_result(result, model=model_name)

    # Build call_id → detail index mapping for correct result association
    call_id_map: Dict[str, int] = {}
    unmatched_results = 0
    # P0.1 full-v1: parallel structure tracking the (canonical name,
    # raw bridge name, args dict) per detail index, so the result-side
    # branch can call ``capture.record_tool_call`` once it has the
    # output_str. Avoids walking raw_responses twice.
    capture_pending: List[Optional[Dict[str, Any]]] = []

    for response in result.raw_responses:
        if not hasattr(response, "output"):
            continue
        for item in response.output:
            item_type = getattr(item, "type", None)

            if item_type == "function_call" or (
                item_type is None and hasattr(item, "name") and hasattr(item, "arguments")
            ):
                # Tool call item
                call_id = getattr(item, "call_id", None) or getattr(item, "id", None)
                args = getattr(item, "arguments", {})
                check_output_value({"tool": item.name, "call_id": call_id, "input": args})

                # Parse arguments
                if isinstance(args, str):
                    try:
                        args_dict = json.loads(args)
                    except (ValueError, TypeError):
                        args_dict = {"raw": args}
                else:
                    args_dict = args or {}

                check_output_value(args_dict)
                ext.tools_used.append(item.name)
                pad.log_tool_call(item.name, args_dict)

                # Extract tickers from params
                for k in ("ticker", "tickers"):
                    v = args_dict.get(k)
                    if isinstance(v, str) and v:
                        ext.tickers.add(v.upper())
                    elif isinstance(v, list):
                        ext.tickers.update(t.upper() for t in v if isinstance(t, str))

                detail: Dict[str, Any] = {"name": item.name, "params": args_dict}
                ext.tool_calls_detail.append(detail)
                if call_id:
                    call_id_map[call_id] = len(ext.tool_calls_detail) - 1
                # Track for capture so the result-side branch can record
                # the (call, result) pair with canonical name.
                if capture is not None:
                    raw_name = item.name
                    canonical = _canonical_tool_name(raw_name)
                    capture_pending.append({
                        "raw_name": raw_name,
                        "canonical": canonical,
                        "args": args_dict,
                    })
                else:
                    capture_pending.append(None)

            elif item_type == "function_call_output" or (
                item_type is None and hasattr(item, "output")
            ):
                # Tool result item — match by call_id, fallback to positional
                output = check_output_value(item.output)
                output_str = output if isinstance(output, str) else json.dumps(output, ensure_ascii=False)
                result_call_id = getattr(item, "call_id", None)
                check_output_value(result_call_id)
                target_idx = call_id_map.get(result_call_id) if result_call_id else None
                if target_idx is not None:
                    target_detail = ext.tool_calls_detail[target_idx]
                elif ext.tool_calls_detail:
                    target_detail = ext.tool_calls_detail[-1]
                    target_idx = len(ext.tool_calls_detail) - 1
                    unmatched_results += 1
                else:
                    unmatched_results += 1
                    continue
                target_detail["result_preview"] = output_str[:200]
                pad.log_tool_result(
                    target_detail["name"],
                    result_data=output_str[:5000],
                    tool_input=target_detail.get("params"),
                )
                # P0.1 full-v1: forward to capture if armed and we have
                # a matching pending entry.
                if (
                    capture is not None
                    and target_idx is not None
                    and target_idx < len(capture_pending)
                    and capture_pending[target_idx] is not None
                ):
                    pending = capture_pending[target_idx]
                    try:
                        capture.record_tool_call(
                            pending["canonical"],
                            pending["args"],
                            output_str,
                            provider_tool_name=(
                                pending["raw_name"]
                                if pending["raw_name"] != pending["canonical"]
                                else None
                            ),
                        )
                    except Exception as exc:
                        logger.warning(
                            "Replay capture record_tool_call failed: %s", sanitize_runtime_error(exc),
                        )

    if unmatched_results:
        logger.debug(
            "_extract_tool_info: %d tool results could not be matched by call_id",
            unmatched_results,
        )
    return ext


def _replay_tools_available_openai(all_tools: list) -> List[str]:
    """Convert the OpenAI tool list (function-tool wrappers + WebSearchTool
    etc.) into canonical replay names.

    - ``WebSearchTool()`` → ``"server:web_search"`` (per ``_SERVER_TOOL_KINDS_BY_PROVIDER``).
    - ``@function_tool``-decorated wrappers → canonical registry name
      via ``_canonical_tool_name``.
    - Anything we cannot classify is silently skipped (capture is best-effort).
    """
    server_map = _SERVER_TOOL_KINDS_BY_PROVIDER.get("openai", {})
    out: List[str] = []
    for t in all_tools:
        cls_name = type(t).__name__
        if cls_name in server_map:
            out.append(server_map[cls_name])
            continue
        raw_name = getattr(t, "name", None)
        if isinstance(raw_name, str) and raw_name:
            out.append(_canonical_tool_name(raw_name))
    return out


def _install_capture(
    *,
    question: str,
    system_prompt: str,
    all_tools: list,
    model_name: str,
    entrypoint: str,
) -> Optional[ReplayCapture]:
    """Build + arm a ``ReplayCapture`` for the OpenAI path. Returns
    ``None`` when the env flag is off or any wiring step raises (the
    agent path stays alive — capture is best-effort).
    """
    if not is_capture_enabled():
        return None
    try:
        capture = ReplayCapture(
            provider="openai",
            model=model_name,
            entrypoint=entrypoint,
        )
        capture.set_initial(
            question=question,
            system_prompt=system_prompt,
            tools_available=_replay_tools_available_openai(all_tools),
        )
        return capture
    except Exception as exc:
        logger.warning("Replay capture init failed: %s", exc)
        return None


def _build_openai_all_tools(base_tools: list, config) -> list:
    """Return the full tool list to give to ``agents.Agent``, including
    every hosted server tool that ``config`` enables.

    LOAD-BEARING: this is the SINGLE wiring point for OpenAI hosted
    server tools. ``_build_agent`` MUST call this helper — never
    re-implement the loop. Bypassing it (e.g. Phase C unified runner
    appending ``WebSearchTool()`` directly) makes the replay validator's
    ``_currently_wired_server_tools`` lie about what's wired. The
    sentinel-based safeguard test in ``tests/test_replay_openai.py``
    catches that drift.
    """
    all_tools = list(base_tools)
    for _kind, tool_obj in openai_server_tools(config):
        all_tools.append(tool_obj)
    return all_tools


def _build_agent(
    model_name: str,
    tools: list,
    reasoning_effort: ReasoningEffort = "high",
    max_tokens: int = 16384,
    system_prompt: Optional[str] = None,
):
    """Build an Agent with ModelSettings including reasoning config.

    設計決策（與 Anthropic thinking 模式一致）：
    - reasoning_effort != "none" → max_tokens = 模型 max output (128K)
      reasoning tokens 從 max_output_tokens 扣，需要足夠空間
    - reasoning_effort == "none" → max_tokens = config.max_tokens (16384)
      不消耗 reasoning tokens，只需 visible output 空間
    """
    from agents import Agent, ModelSettings, OpenAIResponsesModel
    from openai.types.shared import Reasoning

    detail = model_execution_admission_detail(model_name)
    if detail is not None:
        raise ValueError(detail)
    from src.auth_drivers.live_resolver import live_openai_async_client
    client = live_openai_async_client()
    register_output_api_key(client)

    # Build full tool list including any hosted server tools (single
    # wiring point — see ``_build_openai_all_tools`` docstring).
    config = get_agent_config()
    all_tools = _build_openai_all_tools(tools, config)

    # 自動決定 effective_max_tokens
    if reasoning_effort == "none":
        effective_max_tokens = max_tokens
    else:
        effective_max_tokens = _get_openai_max_output(model_name)

    return Agent(
        name="ArkScope Assistant",
        instructions=system_prompt or SYSTEM_PROMPT,
        model=OpenAIResponsesModel(model=model_name, openai_client=client),
        tools=all_tools,
        model_settings=ModelSettings(
            reasoning=Reasoning(effort=reasoning_effort),
            max_tokens=effective_max_tokens,
        ),
    )


def _agent_error_detail(agent, error) -> str:
    # The model owns the selected client even when there is no Research context.
    client = getattr(agent.model, "_client", None)
    return sanitize_runtime_error(error, api_key=getattr(client, "api_key", None))


async def run_query(
    question: str,
    model: Optional[str] = None,
    dal: Optional[Any] = None,
    reasoning_effort: Optional[ReasoningEffort] = None,
    max_tool_calls: Optional[int] = None,
    personalization_context: str = "",
) -> Dict[str, Any]:
    with output_scope(inherit=True):
        return await _run_query(
            question, model=model, dal=dal, reasoning_effort=reasoning_effort,
            max_tool_calls=max_tool_calls, personalization_context=personalization_context,
        )


async def _run_query(
    question: str,
    model: Optional[str] = None,
    dal: Optional[Any] = None,
    reasoning_effort: Optional[ReasoningEffort] = None,
    max_tool_calls: Optional[int] = None,
    personalization_context: str = "",
) -> Dict[str, Any]:
    """
    Run a natural language query using OpenAI Agents SDK.

    Args:
        question: The user's question
        model: Override model (default from AgentConfig)
        dal: DataAccessLayer instance (auto-created if None)
        reasoning_effort: Override reasoning effort (default from AgentConfig)
        max_tool_calls: Override max tool calls (default from AgentConfig)

    Returns:
        Dict with:
            answer: str - The agent's response
            tools_used: List[str] - Names of tools called
            provider: str - "openai"
            model: str - Model used
    """
    try:
        from agents import RunConfig, Runner
    except ImportError:
        raise ImportError(
            "OpenAI Agents SDK not installed. Run: pip install openai-agents"
        )

    from .tools import create_openai_tools

    # Get or create DAL
    if dal is None:
        from src.tools.data_access import DataAccessLayer
        dal = DataAccessLayer()

    # Get config
    config = get_agent_config()
    config.require_valid_research_context()
    model_name = model or config.openai_model
    effort = reasoning_effort or config.reasoning_effort

    # Create tools bound to DAL
    tools = create_openai_tools(dal)

    # Build effective prompt: always includes RL status; freshness only when flag is on
    effective_prompt = _build_effective_prompt(dal, config, personalization_context=personalization_context)

    # Create agent with reasoning settings
    agent = _build_agent(
        model_name, tools, reasoning_effort=effort,
        max_tokens=config.max_tokens, system_prompt=effective_prompt,
    )

    # Run query
    logger.info(
        f"Running OpenAI agent: model={model_name} reasoning={effort} "
        f"question={question[:50]}..."
    )

    pad = Scratchpad(query=question, provider="openai", model=model_name)
    tracker = TokenTracker()
    tools_used: List[str] = []

    # P0.1 full-v1: replay capture (gated by ARKSCOPE_REPLAY_CAPTURE).
    capture = _install_capture(
        question=question,
        system_prompt=effective_prompt,
        all_tools=getattr(agent, "tools", tools),
        model_name=model_name,
        entrypoint="api",
    )

    effective_max_turns = max_tool_calls or config.max_tool_calls
    runner_kwargs = dict(
        input=question,
        max_turns=effective_max_turns,
        auto_previous_response_id=True,
        run_config=RunConfig(trace_include_sensitive_data=False),
    )
    # Outer try ensures ANY exception (runner or post-processing) logs to scratchpad
    try:
        compaction = _configure_inline_compaction(agent, config)
        logger.debug(
            "Runner.run starting: model=%s effort=%s max_turns=%d compaction=%s",
            model_name, effort, effective_max_turns, bool(compaction),
        )

        # Retry on transient SDK errors (e.g. "No tool output found" race condition)
        _max_retries = 2
        for _attempt in range(_max_retries):
            try:
                result = await Runner.run(agent, **runner_kwargs)
                break
            except Exception as e:
                is_retryable = "No tool output found" in str(e)
                err_str = _agent_error_detail(agent, e)
                if is_retryable and _attempt < _max_retries - 1:
                    logger.warning(
                        "Retryable SDK error (attempt %d/%d): %s",
                        _attempt + 1, _max_retries, err_str[:200],
                    )
                    reason = "no_tool_output" if is_retryable else "unknown"
                    pad.log_retry(
                        attempt=_attempt + 1, error_message=err_str[:200],
                        retryable=True, reason_code=reason,
                    )
                    continue
                raise  # let outer try handle logging

        raw_count = len(result.raw_responses) if hasattr(result, "raw_responses") else 0
        logger.debug(
            "Runner.run completed: %d raw_responses, final_output=%d chars",
            raw_count, len(str(result.final_output)) if result.final_output else 0,
        )

        # Extract tools used, tool details, tickers, and token usage from result
        ext = _extract_tool_info(result, pad, tracker, model_name, capture=capture)
        tools_used = ext.tools_used

        answer = protect_output_text(result.final_output if result.final_output is not None else "")
        logger.debug("Extraction done: %d unique tools, tokens=%s", len(set(tools_used)), tracker.summary())
        pad.log_final_answer(answer, token_usage=tracker.summary(), tools_used=list(set(tools_used)))
        pad.close()

        # P0.1 full-v1: finalise replay capture (best-effort; never raises).
        if capture is not None:
            try:
                capture.record_final(answer, tracker.summary())
                capture.save()
            except Exception as exc:
                logger.warning("Replay capture save failed: %s", exc)

        logger.info(f"OpenAI agent done: {tracker}")

        return {
            "answer": answer,
            "tools_used": list(set(tools_used)),
            "provider": "openai",
            "model": model_name,
            "token_usage": tracker.summary(),
            "tickers": sorted(ext.tickers) if ext.tickers else [],
            "tool_calls_detail": ext.tool_calls_detail if ext.tool_calls_detail else [],
        }

    except Exception as exc:
        detail = _agent_error_detail(agent, exc)
        pad.log_error(
            error_type=type(exc).__name__,
            message=detail,
            tools_used=list(set(tools_used)) if tools_used else None,
            token_usage=tracker.summary() if tracker.turn_count > 0 else None,
        )
        pad.close()
        from src.research_errors import ResearchContextError
        if isinstance(exc, ResearchContextError):
            raise
        raise RuntimeError(f"{type(exc).__name__}: {detail}"[:500]) from None
    finally:
        pad.close()


def _compose_stream_input(history: list, question: str):
    """OpenAI Runner input (C-2c multi-turn): a message-list (prior history + this
    turn) when there is context, else the bare question string — keeping
    single-turn behaviour byte-identical. The Agents SDK accepts both forms."""
    return [*history, {"role": "user", "content": question}] if history else question


@protect_event_stream
async def run_query_stream(
    question: str,
    model: Optional[str] = None,
    dal: Optional[Any] = None,
    reasoning_effort: Optional[ReasoningEffort] = None,
    history: list | None = None,
    max_tool_calls: Optional[int] = None,
    personalization_context: str = "",
) -> AsyncGenerator[AgentEvent, None]:
    """
    Run a query yielding events for progress tracking.

    SDK lifecycle hooks publish tool completions while the owned runner is
    active. Raw-response extraction is diagnostic, not an event authority.

    Args:
        question: The user's question
        model: Override model (default from AgentConfig)
        dal: DataAccessLayer instance (auto-created if None)
        reasoning_effort: Override reasoning effort (default from AgentConfig)
        max_tool_calls: Override max turns for AI Research (default from AgentConfig)

    Yields:
        AgentEvent for thinking, tool_start, tool_end, and done
    """
    try:
        from agents import RunConfig, RunHooks, Runner
    except ImportError:
        raise ImportError(
            "OpenAI Agents SDK not installed. Run: pip install openai-agents"
        )

    from .tools import create_openai_tools

    # Get or create DAL
    if dal is None:
        from src.tools.data_access import DataAccessLayer
        dal = DataAccessLayer()

    # Get config
    config = get_agent_config()
    config.require_valid_research_context()
    model_name = model or config.openai_model
    effort = reasoning_effort or config.reasoning_effort

    # Create tools bound to DAL
    tools = create_openai_tools(dal)

    # Build effective prompt: always includes RL status; freshness only when flag is on
    effective_prompt = _build_effective_prompt(dal, config, personalization_context=personalization_context)

    # Multi-turn (C-2c): prior thread turns are context only — note staleness.
    _hist = [{"role": h["role"], "content": h["content"]} for h in (history or [])]
    if _hist:
        effective_prompt = (
            effective_prompt
            + "\n\n[多輪脈絡] 以下對話歷史僅供理解使用者意圖與指代；價格、新聞、SA、"
            "基本面等時效性事實一律以工具即時查詢為準，歷史內容可能已過期。"
        )

    # Create agent with reasoning settings
    agent = _build_agent(
        model_name, tools, reasoning_effort=effort,
        max_tokens=config.max_tokens, system_prompt=effective_prompt,
    )

    logger.info(
        f"Running OpenAI agent (stream): model={model_name} reasoning={effort} "
        f"question={question[:50]}..."
    )

    yield AgentEvent(EventType.thinking, {"turn": 1, "model": model_name})

    pad = Scratchpad(query=question, provider="openai", model=model_name)
    tracker = TokenTracker()
    tools_used: List[str] = []

    # P0.1 full-v1: replay capture (gated by ARKSCOPE_REPLAY_CAPTURE).
    capture = _install_capture(
        question=question,
        system_prompt=effective_prompt,
        all_tools=getattr(agent, "tools", tools),
        model_name=model_name,
        entrypoint="api",
    )

    effective_max_turns = max_tool_calls if max_tool_calls is not None else config.max_tool_calls
    runner_kwargs = dict(
        input=_compose_stream_input(_hist, question),
        max_turns=effective_max_turns,
        auto_previous_response_id=True,
        run_config=RunConfig(trace_include_sensitive_data=False),
    )
    class ToolEvents(RunHooks):
        def __init__(self, attempt):
            self.attempt = attempt
            self.active = True
            self.queue = asyncio.Queue()
            self.ready = asyncio.Event()
            self.observed = set()

        def metadata(self, context, tool):
            raw = check_output_value({
                "tool": getattr(context, "tool_name", tool.name),
                "call_id": getattr(context, "tool_call_id", None),
                "input": getattr(context, "tool_arguments", "{}"),
            })
            try:
                args = json.loads(raw["input"]) if isinstance(raw["input"], str) else raw["input"]
            except (ValueError, TypeError):
                raise OutputBoundaryError("invalid_value") from None
            if type(args) is not dict:
                raise OutputBoundaryError("invalid_value")
            data = {"tool": raw["tool"], "input": check_output_value(args)}
            if raw["call_id"] is not None:
                data["call_id"] = f"openai:{self.attempt}:{raw['call_id']}"
            return raw["call_id"], data

        def publish(self, kind, data):
            self.queue.put_nowait(AgentEvent(kind, check_output_value(data)))
            self.ready.set()

        async def on_tool_start(self, context, agent, tool):
            if not self.active:
                return
            _, data = self.metadata(context, tool)
            self.publish(EventType.tool_start, data)

        async def on_tool_end(self, context, agent, tool, result):
            if not self.active:
                return
            from src.sec_research.citations import citation_event_fields

            call_id, data = self.metadata(context, tool)
            result = check_output_value(result)
            if call_id is not None and call_id in self.observed:
                return
            fields = citation_event_fields(data["tool"], result)
            text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
            self.publish(EventType.tool_end, {**data, "summary": text[:200], "chars": len(text), **fields})
            self.observed.add(call_id)

    # Outer try ensures ANY exception (runner or post-processing) logs to scratchpad
    try:
        compaction = _configure_inline_compaction(agent, config)
        logger.debug(
            "Runner.run starting (stream): model=%s effort=%s max_turns=%d compaction=%s",
            model_name, effort, effective_max_turns, bool(compaction),
        )

        # Retry on transient SDK errors
        _max_retries = 2
        result = None
        for _attempt in range(_max_retries):
            try:
                hooks = ToolEvents(_attempt)
                async def run_with_child_events():
                    from ..shared.subagent import observe_subagent_sec

                    async with observe_subagent_sec(
                        lambda event: hooks.publish(event.type, event.data),
                        enabled=lambda: hooks.active,
                    ):
                        return await Runner.run(agent, hooks=hooks, **runner_kwargs)

                worker = asyncio.create_task(run_with_child_events())
                worker.add_done_callback(lambda done, ready=hooks.ready: ready.set())
                try:
                    while True:
                        await hooks.ready.wait()
                        hooks.ready.clear()
                        # Drain committed completions even if the runner failed in
                        # the same loop turn. The terminal must never overtake them.
                        while not hooks.queue.empty():
                            event = hooks.queue.get_nowait()
                            if event.type == EventType.tool_end:
                                tools_used.append(event.data["tool"])
                            yield event
                        if worker.done():
                            result = worker.result()
                            break
                except asyncio.CancelledError:
                    # A completion may already be admitted when cancellation
                    # interrupts ready.wait(). Deliver that finite queue before
                    # the executor persists its cancelled terminal, not late output.
                    hooks.active = False
                    while not hooks.queue.empty():
                        event = hooks.queue.get_nowait()
                        if event.type == EventType.tool_end:
                            tools_used.append(event.data["tool"])
                        yield event
                    raise
                finally:
                    hooks.active = False
                    if not worker.done():
                        worker.cancel()
                    # Own this exact worker through repeated cancellation and
                    # asynchronous SDK cleanup, never detach it on aclose.
                    while not worker.done():
                        try:
                            await asyncio.shield(worker)
                        except asyncio.CancelledError:
                            continue
                        except BaseException:
                            break
                    if not worker.cancelled():
                        worker.exception()
                break
            except Exception as e:
                is_retryable = "No tool output found" in str(e)
                err_str = _agent_error_detail(agent, e)
                if is_retryable and _attempt < _max_retries - 1:
                    logger.warning(
                        "Retryable SDK error (attempt %d/%d): %s",
                        _attempt + 1, _max_retries, err_str[:200],
                    )
                    reason = "no_tool_output" if is_retryable else "unknown"
                    pad.log_retry(
                        attempt=_attempt + 1, error_message=err_str[:200],
                        retryable=True, reason_code=reason,
                    )
                    continue
                raise  # let outer try handle logging

        raw_count = len(result.raw_responses) if hasattr(result, "raw_responses") else 0
        logger.debug(
            "Runner.run completed (stream): %d raw_responses, final_output=%d chars",
            raw_count, len(str(result.final_output)) if result.final_output else 0,
        )

        # Extract tools used and token usage from result
        ext = _extract_tool_info(result, pad, tracker, model_name, capture=capture)
        tools_used.extend(ext.tools_used)

        answer = protect_output_text(result.final_output if result.final_output is not None else "")
        logger.debug("Extraction done: %d unique tools, tokens=%s", len(set(tools_used)), tracker.summary())
        pad.log_final_answer(answer, token_usage=tracker.summary(), tools_used=list(set(tools_used)))
        pad.close()

        # P0.1 full-v1: finalise replay capture (best-effort; never raises).
        if capture is not None:
            try:
                capture.record_final(answer, tracker.summary())
                capture.save()
            except Exception as exc:
                logger.warning("Replay capture save failed: %s", exc)

        logger.info(f"OpenAI agent done (stream): {tracker}")

        yield AgentEvent(EventType.done, {
            "answer": answer,
            "tools_used": list(set(tools_used)),
            "provider": "openai",
            "model": model_name,
            "token_usage": tracker.summary(),
        })

    except Exception as exc:
        detail = _agent_error_detail(agent, exc)
        pad.log_error(
            error_type=type(exc).__name__,
            message=detail,
            tools_used=list(set(tools_used)) if tools_used else None,
            token_usage=tracker.summary() if tracker.turn_count > 0 else None,
        )
        pad.close()
        from src.research_errors import ResearchContextError
        yield AgentEvent(EventType.error, {
            "error": f"{type(exc).__name__}: {detail}"[:500],
            "scratchpad": str(pad.filepath) if pad.filepath else None,
            **({"code": exc.code} if isinstance(exc, ResearchContextError) else {}),
        })
    finally:
        pad.close()


# ── Freshness prompt helper ──────────────────────────────────

def _get_freshness_prompt(dal, personalization_context: str = "") -> Optional[str]:
    """Build a system prompt with the current local freshness summary."""
    try:
        from src.tools.freshness import get_registry
        from ..shared.prompts import build_system_prompt
        fr = get_registry(local_capability=dal._backend)
        fr.scan()
        summary = fr.format_summary()
        if summary:
            return build_system_prompt(summary, personalization_context=personalization_context)
    except Exception as e:
        logger.debug("Freshness prompt build failed: %s", e)
    return None


def _build_effective_prompt(dal, config, personalization_context: str = "") -> str:
    """Build system prompt with dynamic sections (always includes RL status).

    Freshness is only included when config.freshness_in_prompt is True.
    RL status section is always included regardless of any flag. The optional
    personalization block threads through BOTH paths (Track A).
    """
    from ..shared.prompts import build_system_prompt
    freshness_summary = ""
    if config.freshness_in_prompt:
        prompt = _get_freshness_prompt(dal, personalization_context=personalization_context)
        if prompt:
            return prompt  # Already includes RL status via build_system_prompt
        # Freshness unavailable but flag on — still build with RL status
    return build_system_prompt(freshness_summary, personalization_context=personalization_context)
