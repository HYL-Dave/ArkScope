"""
Anthropic SDK agent implementation.

Provides run_query() and run_query_stream() for natural language queries
against the tools layer. Uses the standard tool_use flow with message loop.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any, AsyncGenerator, Dict, List, Optional

from ..config import get_agent_config
from ..shared.compressor import (
    AnthropicSummaryCaller,
    CompressorConfig,
)
from ..shared.context_manager import ContextManager, build_anchor_from_messages
from ..shared.events import AgentEvent, EventType
from ..shared.output_boundary import current_output_guard
from ..shared.output_events import check_output_value, protect_event_stream, protect_output_text
from ..shared.prompts import SYSTEM_PROMPT
from ..shared.replay import ReplayCapture, is_capture_enabled
from ..shared.server_tools import anthropic_server_tools
from ..shared.scratchpad import Scratchpad
from ..shared.subagent import _EXTENDED_CONTEXT_BETA, _use_extended_context_beta
from ..shared.token_tracker import TokenTracker

from src.anthropic_refusal import AnthropicRefusalError, is_refusal
from src.auth_drivers.runtime_binding import register_output_api_key
from src.model_capabilities import (
    all_models,
    capability_for,
    model_auth_admission_detail,
    model_execution_admission_detail,
)

# ── Server-side compaction beta (Phase 7a) ─────────────────────
# The beta header is a wire constant; WHICH models support compaction is a
# registry fact (src/model_capabilities.py) — P2.7 convergence.
_COMPACTION_BETA = "compact-2026-01-12"
_COMPACTION_MODELS = frozenset(
    c.id for c in all_models("anthropic") if c.supports_compaction
)


def _supports_compaction(model: str) -> bool:
    """Check if the model supports server-side compaction."""
    capability = capability_for(model)
    return bool(
        capability is not None
        and capability.provider == "anthropic"
        and capability.supports_compaction
    )

logger = logging.getLogger(__name__)


# ── Prompt caching helpers ─────────────────────────────────────
# Anthropic prompt caching: cache_control on system + tools reduces
# input token costs by 90% on cache hits (0.1x base price).
# Cache prefix order: tools → system → messages.

def _prepare_cached_system(system_prompt: str) -> list:
    """Convert system prompt string to array format with cache_control.

    Anthropic requires system to be an array (not string) to support
    cache_control. The entire system prompt becomes one cached block.
    """
    return [{
        "type": "text",
        "text": system_prompt,
        "cache_control": {"type": "ephemeral"},
    }]


def _prepare_cached_tools(tools: list) -> list:
    """Add cache_control to the last tool definition for prefix caching.

    All tools up to and including the last one are cached as a single
    prefix block. Shallow-copies to avoid mutating the source list.
    """
    if not tools:
        return tools
    cached = [t.copy() if isinstance(t, dict) else t for t in tools]
    if isinstance(cached[-1], dict):
        cached[-1]["cache_control"] = {"type": "ephemeral"}
    return cached

# ── Claude Web Search server tool (Phase 10) ────────────────────

_CLAUDE_WEB_SEARCH_TOOL = {
    "type": "web_search_20260209",
    "name": "web_search",
}


def _build_anthropic_tools_list(config) -> list:
    """Build the tools list to send to the Anthropic API.

    LOAD-BEARING: this is the SINGLE wiring point for hosted server
    tools on the Anthropic side. ``run_query_stream`` (and any future
    Anthropic entry point) MUST call this helper to assemble its tools
    array — never re-implement the loop. Bypassing this function (e.g.
    Phase C unified runner appending ``_CLAUDE_WEB_SEARCH_TOOL``
    directly) makes the replay validator's
    ``_currently_wired_server_tools`` lie about what's wired. The
    sentinel-based safeguard test in ``tests/test_replay.py`` catches
    that drift.
    """
    from .tools import get_anthropic_tools  # local: keeps module load light
    tools = get_anthropic_tools()
    for _kind, tool_def in anthropic_server_tools(config):
        tools.append(tool_def)
    return tools

# ── Model capability detection ──────────────────────────────────
# Derived views over the registry: kept as module globals because tests and
# callers reference them by name; the FACTS live in src/model_capabilities.py.

_ADAPTIVE_THINKING_MODELS = frozenset(
    c.id for c in all_models("anthropic") if c.thinking_mode.startswith("adaptive")
)
_EFFORT_MODELS = frozenset(
    c.id for c in all_models("anthropic") if c.effort_options
)

# 各模型最大 output tokens（API 硬限制）— registry-derived
_MODEL_MAX_OUTPUT = {
    c.id: c.max_output
    for c in all_models("anthropic")
    if c.max_output is not None
}


def _get_model_max_output(model: str) -> int:
    """Return the model's maximum output token limit."""
    cap = capability_for(model)
    if cap is not None and cap.provider == "anthropic":
        if cap.max_output is None:
            raise ValueError({"code": "model_output_limit_unknown", "field": "model"})
        return cap.max_output
    return 64000  # safe fallback (unknown / non-anthropic ids)


def _supports_adaptive_thinking(model: str) -> bool:
    """Adaptive-thinking-capable models per the registry (any adaptive mode)."""
    capability = capability_for(model)
    return bool(
        capability is not None
        and capability.provider == "anthropic"
        and capability.thinking_mode.startswith("adaptive")
    )


def _supports_effort(model: str) -> bool:
    """output_config.effort support per the registry."""
    capability = capability_for(model)
    return bool(
        capability is not None
        and capability.provider == "anthropic"
        and capability.effort_options
    )


def _build_thinking_param(
    model: str, thinking_enabled: bool, config, *, effort: Optional[str] = None,
) -> tuple:
    """Return (thinking_param, effective_max_tokens) based on model and config.

    設計決策 (Phase 8)：
    - max_tokens 和 budget_tokens 全自動推導，不需手動配置
    - effective_max_tokens = 模型最大 output
    - budget_tokens = effective_max_tokens - config.max_tokens
      (留 config.max_tokens 給 response，其餘全給 thinking，效果最好)
    - Adaptive 模式 不需要 budget_tokens，Claude 自動調配

    Args:
        model: Model ID string
        thinking_enabled: Whether thinking is enabled (runtime or config)
        config: AgentConfig instance

    Returns:
        (thinking_dict_or_None, effective_max_tokens)
    """
    cap = capability_for(model)
    mode = (
        cap.thinking_mode
        if cap is not None and cap.provider == "anthropic"
        else "manual_budget"  # unknown claude-* ids keep the legacy budget path
    )

    if mode == "adaptive_always_on":
        # Fable-class: thinking runs server-side regardless of the toggle —
        # never send disabled/budget; omit the param (unset = on per docs) and
        # leave headroom for thinking + response.
        return None, _get_model_max_output(model)

    if not thinking_enabled:
        if mode == "adaptive_default_on":
            effective_effort = (
                effort if effort is not None else getattr(config, "anthropic_effort", None)
            )
            if cap.id == "claude-sonnet-5-5":
                if effective_effort in ("xhigh", "max"):
                    raise ValueError("Sonnet 5.5 between_tools requires low, medium, or high effort")
                return {"type": "between_tools"}, config.max_tokens
            if cap.id == "claude-haiku-5-5" and effective_effort in ("xhigh", "max"):
                raise ValueError("Haiku 5.5 requires adaptive thinking for xhigh or max effort")
            # Sonnet-5-class: omitting the param means ON — the user's "off"
            # intent needs the explicit documented disable shape.
            return {"type": "disabled"}, config.max_tokens
        return None, config.max_tokens

    # Thinking 開啟 → 用模型最大 output 作為 max_tokens
    effective_max_tokens = _get_model_max_output(model)

    if mode in ("adaptive_opt_in", "adaptive_default_on"):
        # Claude 自動判斷思考深度，不需 budget
        return {"type": "adaptive"}, effective_max_tokens

    # manual_budget: 留 config.max_tokens 給 response，其餘全給 thinking
    budget = effective_max_tokens - config.max_tokens
    # 確保 budget 合理（至少 1024，且 < effective_max_tokens）
    budget = max(budget, 1024)
    budget = min(budget, effective_max_tokens - 1)
    return {
        "type": "enabled",
        "budget_tokens": budget,
    }, effective_max_tokens


@protect_event_stream
async def run_query_stream(
    question: str,
    model: Optional[str] = None,
    dal: Optional[Any] = None,
    effort: Optional[str] = None,
    thinking: Optional[bool] = None,
    history: list | None = None,
    max_tool_calls: Optional[int] = None,
    personalization_context: str = "",
) -> AsyncGenerator[AgentEvent, None]:
    """
    Run a natural language query, yielding events as the agent progresses.

    Yields AgentEvent instances for each step: thinking, text, tool_start,
    tool_end, and finally done. Consumers can use these for live progress
    display or SSE streaming.

    Args:
        question: The user's question
        model: Override model (default from AgentConfig)
        dal: DataAccessLayer instance (auto-created if None)
        effort: Override Anthropic effort level for models that support it
        thinking: Override thinking toggle (None = use config)
        max_tool_calls: Override max turns for AI Research (default from AgentConfig)

    Yields:
        AgentEvent for each step of the agent loop
    """
    try:
        from anthropic import Anthropic
    except ImportError:
        raise ImportError(
            "Anthropic SDK not installed. Run: pip install anthropic"
        )

    from .tools import execute_tool_async

    # Get or create DAL
    if dal is None:
        from src.tools.data_access import DataAccessLayer
        dal = DataAccessLayer()

    # Get config
    config = get_agent_config()
    config.require_valid_research_context()
    model_name = model or config.anthropic_model
    compaction_threshold = config.provider_compaction_threshold(model_name)

    execution_detail = model_execution_admission_detail(model_name, auth_mode="api_key")
    if execution_detail is not None:
        raise ValueError(execution_detail)

    auth_detail = model_auth_admission_detail(model_name, "api_key")
    if auth_detail is not None:
        raise ValueError(auth_detail)

    from src.model_capabilities import client_compaction_admission_detail

    compaction_detail = client_compaction_admission_detail(
        model_name, config.compaction_enabled
    )
    if compaction_detail is not None:
        raise ValueError(compaction_detail)

    capability = capability_for(model_name)
    append_only = capability is not None and not capability.supports_client_compaction
    # Historical signed blocks need the original model, prompt and tool binding.
    # The public history input carries no such provenance; never silently strip it.
    if append_only:
        for message in history or []:
            content = message.get("content")
            if isinstance(content, list) and any(
                (block.get("type") if isinstance(block, dict) else getattr(block, "type", None))
                in {"thinking", "redacted_thinking"} for block in content
            ):
                from src.research_errors import ResearchContextError
                raise ResearchContextError("research_history_provenance_required",
                    "Signed history requires its original request binding; start a new conversation.")

    # This entry point only accepts the active API-key credential.
    from src.auth_drivers.live_resolver import live_anthropic_client
    client = live_anthropic_client()
    register_output_api_key(client)

    # Build tool list including any hosted server tools (single wiring
    # point — see ``_build_anthropic_tools_list`` docstring).
    tools = _build_anthropic_tools_list(config)

    # Apply prompt caching: cache_control on tools (last) + system prompt
    tools = _prepare_cached_tools(tools)
    # Build effective prompt: always includes RL status; freshness only when flag is on
    from ..shared.prompts import build_system_prompt
    freshness_summary = ""
    if config.freshness_in_prompt:
        freshness_summary = _get_freshness_summary(dal) or ""
    effective_prompt = build_system_prompt(freshness_summary, personalization_context=personalization_context)
    # Multi-turn (C-2c): prior thread turns seed the conversation. They are
    # context only — note that time-sensitive facts must still be re-fetched.
    _hist = [{"role": h["role"], "content": h["content"]} for h in (history or [])]
    if _hist:
        effective_prompt = (
            effective_prompt
            + "\n\n[多輪脈絡] 以下對話歷史僅供理解使用者意圖與指代；價格、新聞、SA、"
            "基本面等時效性事實一律以工具即時查詢為準，歷史內容可能已過期。"
        )
    cached_system = _prepare_cached_system(effective_prompt)

    messages: List[dict] = [*_hist, {"role": "user", "content": question}]
    tools_used: List[str] = []
    tracker = TokenTracker()
    pad = Scratchpad(query=question, provider="anthropic", model=model_name)
    thinking_output = current_output_guard().stream()

    def save_thinking(text: str) -> None:
        if text:
            pad.log_thinking(preview=text[:500], full_length=len(text))

    capture: Optional[ReplayCapture] = None
    if is_capture_enabled():
        try:
            capture = ReplayCapture(
                provider="anthropic",
                model=model_name,
                entrypoint="api",
            )
            capture.set_initial(
                question=question,
                system_prompt=effective_prompt,
                tools_available=[t.get("name", "") for t in tools if t.get("name")],
            )
        except Exception as exc:
            logger.warning("Replay capture init failed: %s", exc)
            capture = None
    compaction_cfg: Optional[CompressorConfig] = None
    summary_caller = None
    anchor_data_provider = None
    if config.compaction_enabled:
        compaction_cfg = CompressorConfig(
            enabled=True,
            layer_0_budget_chars=config.compaction_layer_0_budget_chars,
            layer_2_threshold_chars=config.compaction_layer_2_threshold_chars,
            layer_3_threshold_chars=config.compaction_layer_3_threshold_chars,
            layer_5_enabled=config.compaction_layer_5_enabled,
            layer_5_threshold_chars=config.compaction_layer_5_threshold_chars,
            keep_recent_turns=config.context_keep_recent_turns,
        )
        # L5 caller + L6 anchor provider only when explicitly opted in.
        # Closure over `messages` captures the current binding at call
        # time so the anchor reflects the live history.
        if config.compaction_layer_5_enabled:
            summary_caller = AnthropicSummaryCaller(
                model=config.compaction_layer_5_model_anthropic,
            )
            anchor_data_provider = lambda: build_anchor_from_messages(messages)
    ctx = ContextManager(
        model=model_name,
        threshold_ratio=config.context_threshold_ratio,
        keep_recent_turns=config.context_keep_recent_turns,
        preview_chars=config.context_preview_chars,
        session_id=pad.session_id,
        overflow_dir=Path(config.compaction_overflow_dir),
        compaction_config=compaction_cfg,
        scratchpad="",  # P1.4: L2 no-op until semantic summary builder lands
        summary_caller=summary_caller,
        anchor_data_provider=anchor_data_provider,
    )

    # Build optional API params (effort + thinking)
    api_kwargs: Dict[str, Any] = {}

    effective_effort = effort if effort is not None else config.anthropic_effort
    if effective_effort and (_supports_effort(model_name) or capability_for(model_name) is None):
        api_kwargs["output_config"] = {"effort": effective_effort}

    thinking_on = thinking if thinking is not None else config.anthropic_thinking
    thinking_param, effective_max_tokens = _build_thinking_param(
        model_name, thinking_on, config, effort=effective_effort or "default",
    )
    if thinking_param:
        api_kwargs["thinking"] = thinking_param

    logger.info(
        f"Running Anthropic agent query: {question[:50]}... "
        f"effort={effective_effort} thinking={thinking_on}"
    )

    # 1M context: GA for 4.6 (no header). Legacy models still need beta header.
    use_beta = _use_extended_context_beta(model_name, config.extended_context)

    # Server-side compaction for verified models
    use_compaction = compaction_threshold is not None
    if use_compaction:
        use_beta = True  # compaction requires beta endpoint
        logger.info("Using server-side compaction (L2)")

    # Tool use loop — wrapped in try/except for fault tolerance (Item G)
    _current_turn = 0
    effective_max_turns = max_tool_calls if max_tool_calls is not None else config.max_tool_calls
    try:
        for turn in range(effective_max_turns):
            if append_only and not use_compaction and ctx.should_compact(tracker):
                detail = (
                    "Research reached the context threshold without supported provider compaction. "
                    "Completed results are retained. Enable llm_preferences.server_compaction "
                    "in the active profile's user_profile.local.yaml for a model that supports it, or start a new task. "
                    "The threshold is context_management.threshold_ratio; history was not rewritten."
                )
                pad.log_error(error_type="research_history_limit_reached", message=detail,
                              token_usage=tracker.summary(), tools_used=list(set(tools_used)))
                pad.close()
                yield AgentEvent(EventType.error, {
                    "code": "research_history_limit_reached", "error": detail,
                    "provider": "anthropic", "model": model_name,
                    "token_usage": tracker.summary(), "tools_used": list(set(tools_used)),
                })
                return
            _current_turn = turn + 1
            yield AgentEvent(EventType.thinking, {"turn": _current_turn, "model": model_name})

            stream_kwargs = dict(
                model=model_name,
                max_tokens=effective_max_tokens,
                system=cached_system,
                tools=tools,
                messages=messages,
                **api_kwargs,
            )

            # Add compaction context_management param
            if use_compaction:
                stream_kwargs["context_management"] = {
                    "edits": [{"type": "compact_20260112",
                               "trigger": {"type": "input_tokens", "value": compaction_threshold}}]
                }

            if use_beta:
                # Build betas list (context beta for legacy models, compaction for supported)
                betas = []
                if _use_extended_context_beta(model_name, config.extended_context):
                    betas.append(_EXTENDED_CONTEXT_BETA)
                if use_compaction:
                    betas.append(_COMPACTION_BETA)
                stream_ctx = client.beta.messages.stream(
                    betas=betas,
                    **stream_kwargs,
                )
            else:
                stream_ctx = client.messages.stream(**stream_kwargs)

            with stream_ctx as stream:
                response = stream.get_final_message()

            tracker.record_anthropic(response, model=model_name)
            logger.debug(
                f"Turn {_current_turn}: stop_reason={response.stop_reason} "
                f"tokens={tracker.last_input_tokens}+{tracker.turns[-1].output_tokens}"
            )

            # Emit thinking content events (extended thinking blocks)
            for block in response.content:
                if block.type == "thinking":
                    save_thinking(thinking_output.feed(block.thinking))
                    yield AgentEvent(EventType.thinking_content, {
                        "thinking": block.thinking,
                    })

            # Handle pause_turn (Claude web search server tool mid-turn pause)
            if response.stop_reason == "pause_turn":
                messages.append({"role": "assistant", "content": response.content})
                logger.debug("pause_turn: Claude web search in progress, continuing...")
                pad.log_pause_turn()
                continue

            # Handle compaction (server-side context compaction, Phase 7a)
            if response.stop_reason == "compaction":
                messages.append({"role": "assistant", "content": response.content})
                logger.info("Server compaction triggered — context summarized, continuing...")
                pad.log_compaction(source="server")
                continue

            # HTTP-200 classifier refusal (Fable-class models; P2.7 Task 5B).
            # Branch on stop_reason only — stop_details may be null on a real
            # refusal. Surfaced as a typed error event: never a successful empty
            # done, never a hidden fallback to another model.
            if is_refusal(response):
                refusal = AnthropicRefusalError(
                    model_name, getattr(response, "stop_details", None),
                    api_key=getattr(client, "api_key", None),
                )
                logger.warning("model refusal: %s", refusal)
                pad.close()
                yield AgentEvent(EventType.error, {
                    "code": "model_refusal",
                    "error": str(refusal),
                    "stop_details": refusal.stop_details,
                    "provider": "anthropic",
                    "model": model_name,
                })
                return

            if response.stop_reason == "max_tokens":
                partial = protect_output_text("".join(
                    block.text for block in response.content if hasattr(block, "text")))
                if partial:
                    yield AgentEvent(EventType.text, {"content": partial})
                save_thinking(thinking_output.finish())
                detail = "The model exhausted its output token allowance. Partial results were retained."
                pad.log_error(error_type="model_output_limit_reached", message=detail,
                              token_usage=tracker.summary(), tools_used=list(set(tools_used)))
                yield AgentEvent(EventType.error, {
                    "code": "model_output_limit_reached", "error": detail,
                    "detail": partial,
                    "provider": "anthropic", "model": model_name,
                    "token_usage": tracker.summary(), "tools_used": list(set(tools_used)),
                })
                return

            # Check if we're done
            if response.stop_reason != "tool_use":
                # Extract final text response
                final_text = ""
                for block in response.content:
                    if hasattr(block, "text"):
                        final_text += block.text
                final_text = protect_output_text(final_text)
                save_thinking(thinking_output.finish())
                pad.log_final_answer(
                    final_text,
                    token_usage=tracker.summary(),
                    tools_used=list(set(tools_used)),
                )
                pad.close()
                if capture is not None:
                    try:
                        capture.record_final(final_text, tracker.summary())
                        capture.save()
                    except Exception as exc:
                        logger.warning("Replay capture save failed: %s", exc)
                yield AgentEvent(EventType.done, {
                    "answer": final_text,
                    "tools_used": list(set(tools_used)),
                    "provider": "anthropic",
                    "model": model_name,
                    "token_usage": tracker.summary(),
                })
                return

            # Process tool calls
            tool_use_blocks = [
                block for block in response.content
                if block.type == "tool_use"
            ]

            if not tool_use_blocks:
                break

            # Emit intermediate text (model thinking before tool calls)
            for block in response.content:
                if hasattr(block, "text") and block.text:
                    yield AgentEvent(EventType.text, {"content": block.text})

            # Execute tools and collect results
            tool_results = []
            for tool_use in tool_use_blocks:
                tool_name = tool_use.name
                tool_input = tool_use.input
                tool_id = tool_use.id
                check_output_value({"tool": tool_name, "input": tool_input, "call_id": tool_id})

                logger.info(f"Executing tool: {tool_name}")
                tools_used.append(tool_name)

                yield AgentEvent(EventType.tool_start, {
                    "tool": tool_name,
                    "input": tool_input,
                    "call_id": tool_id,
                })

                # Execute the tool
                if tool_name == "delegate_to_subagent":
                    from ..shared.subagent import observe_subagent_sec

                    child_events = []
                    try:
                        async with observe_subagent_sec(child_events.append):
                            result = await execute_tool_async(tool_name, tool_input, dal)
                    except (Exception, asyncio.CancelledError):
                        # Retain admitted completions before the terminal. Never
                        # yield on GeneratorExit from an explicit stream close.
                        for event in child_events:
                            yield event
                        raise
                    else:
                        for event in child_events:
                            yield event
                else:
                    result = await execute_tool_async(tool_name, tool_input, dal)
                result = check_output_value(result)
                from src.sec_research.citations import citation_event_fields

                citation_fields = citation_event_fields(tool_name, result)
                # P1.4 Layer 0: budget + overflow disk persist + observability
                # metadata. compression dict carries raw/compressed digests +
                # bytes + overflow_record_id so audit pipelines can reconcile
                # post-compression. metadata is identical across pad / capture
                # — single source of truth (commit 4 reconciliation contract).
                result, compression = ctx.compress_tool_result(
                    tool_name, tool_input, result,
                    # The financial adapter already enforced the profile cap.
                    **({"budget_chars": 0} if tool_name == "get_fundamentals_analysis" else {}),
                )
                result_str = result if isinstance(result, str) else str(result)
                pad.log_tool_result(
                    tool_name,
                    result_data=result_str,
                    tool_input=tool_input,
                    compression=compression,
                )

                if capture is not None:
                    try:
                        capture.record_tool_call(
                            tool_name, tool_input, result, compression=compression,
                        )
                    except Exception as exc:
                        logger.warning("Replay capture record_tool_call failed: %s", exc)

                yield AgentEvent(EventType.tool_end, {
                    "tool": tool_name,
                    "call_id": tool_id,
                    "input": tool_input,
                    "summary": result_str[:200],
                    "chars": len(result_str),
                    **citation_fields,
                })

                tool_results.append({
                    "type": "tool_result",
                    "tool_use_id": tool_id,
                    "content": result,
                })

            # Add assistant response and tool results to messages
            messages.append({"role": "assistant", "content": response.content})
            messages.append({"role": "user", "content": tool_results})

            # P1.4: when compaction_enabled, compress every turn (compressor's
            # own char thresholds gate L1/L2/L3). Otherwise fall back to the
            # legacy token-threshold gate.
            if not append_only and not use_compaction and config.compaction_enabled:
                messages, compact_stats = ctx.compact_messages(messages)
                if compact_stats.get("compacted", 0) > 0 or compact_stats.get("events"):
                    logger.info(f"Context compacted: {compact_stats}")
            elif not append_only and not use_compaction and ctx.should_compact(tracker):
                messages, compact_stats = ctx.compact_messages(messages)
                logger.info(f"Context compacted: {compact_stats}")

        # Max turns reached
        logger.warning(f"Max tool calls ({effective_max_turns}) reached")
        save_thinking(thinking_output.finish())
        pad.log_max_turns(token_usage=tracker.summary(), tools_used=list(set(tools_used)))
        pad.close()
        if capture is not None:
            try:
                capture.add_note("max_tool_calls reached without final answer")
                capture.record_final("", tracker.summary())
                capture.save()
            except Exception as exc:
                logger.warning("Replay capture save failed: %s", exc)
        yield AgentEvent(EventType.done, {
            "answer": "Maximum tool calls reached. Please try a simpler query.",
            "tools_used": list(set(tools_used)),
            "provider": "anthropic",
            "model": model_name,
            "token_usage": tracker.summary(),
        })

    except Exception as exc:
        # Fault tolerance: log error to scratchpad so failures are traceable
        from src.auth_drivers.runtime_binding import sanitize_runtime_error

        detail = sanitize_runtime_error(exc, api_key=getattr(client, "api_key", None))
        logger.error(
            "Anthropic agent error on turn %d: %s: %s",
            _current_turn, type(exc).__name__, detail,
        )
        pad.log_error(
            error_type=type(exc).__name__,
            message=detail,
            turn=_current_turn,
            tools_used=list(set(tools_used)),
            token_usage=tracker.summary(),
        )
        pad.close()
        yield AgentEvent(EventType.error, {
            "error": f"{type(exc).__name__}: {detail}"[:500],
            "turn": _current_turn,
            "tools_used": list(set(tools_used)),
            "scratchpad": str(pad.filepath) if pad.filepath else None,
        })
        return
    finally:
        thinking_output.abort()
        pad.close()


def run_query(
    question: str,
    model: Optional[str] = None,
    dal: Optional[Any] = None,
    effort: Optional[str] = None,
    thinking: Optional[bool] = None,
    personalization_context: str = "",
) -> Dict[str, Any]:
    """
    Run a natural language query using Anthropic SDK with tool use.

    Backward-compatible wrapper around run_query_stream() that collects
    all events and returns the final result dict.

    Args:
        question: The user's question
        model: Override model (default from AgentConfig)
        dal: DataAccessLayer instance (auto-created if None)
        effort: Override Anthropic effort level for models that support it
        thinking: Override thinking toggle (None = use config)

    Returns:
        Dict with:
            answer: str - The agent's response
            tools_used: List[str] - Names of tools called
            provider: str - "anthropic"
            model: str - Model used
            token_usage: dict - Token usage summary
    """
    async def _collect() -> Dict[str, Any]:
        result: Dict[str, Any] = {}
        async for event in run_query_stream(
            question, model, dal, effort=effort, thinking=thinking,
            personalization_context=personalization_context,
        ):
            if event.type == EventType.done:
                result = event.data
            elif event.type == EventType.error:
                # Re-raise so callers (API, CLI) see the error
                err_msg = event.data.get("error", "Unknown agent error")
                raise RuntimeError(err_msg)
        return result

    return asyncio.run(_collect())


# ── Freshness helper ─────────────────────────────────────────

def _get_freshness_summary(dal) -> str:
    """Get freshness summary string from singleton registry."""
    try:
        from src.tools.freshness import get_registry
        fr = get_registry(local_capability=dal._backend)
        fr.scan()
        return fr.format_summary()
    except Exception as e:
        logger.debug("Freshness scan failed: %s", e)
    return ""
