"""
POST /query endpoint for Agent-based natural language queries.

Supports both OpenAI Agents SDK and Anthropic SDK.
"""

from __future__ import annotations

import logging
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse

from src.api.personalization import resolve_personalization as _resolve_personalization
from src.agents.shared.output_boundary import OutputBoundaryError, OutputGuard, activate_output_guard, current_output_guard
from src.agents.shared.output_events import protect_events
from src.anthropic_refusal import safe_refusal_details
from src.auth_drivers.runtime_binding import (
    activate_runtime_auth, current_runtime_auth, sanitize_runtime_error,
)
from src.model_capabilities import (
    client_compaction_admission_detail,
    model_auth_admission_detail,
)
from src.model_routing import task_route_admission_detail
from src.research_tool_trace import accumulate_tool_calls
from pydantic import BaseModel

from ..dependencies import get_dal, get_thread_store, require_active_runtime_auth

logger = logging.getLogger(__name__)
router = APIRouter(tags=["query"])

TITLE_MAX = 60  # thread title = first question, truncated (matches the client reducer)


class QueryRequest(BaseModel):
    """Request body for POST /query."""
    question: str
    provider: str = "openai"  # "openai" | "anthropic"
    model: Optional[str] = None  # Override default model
    effort: Optional[str] = None  # reasoning effort when model is explicit (AI 研究 picker)
    # C-2b persistence (optional): the AI 研究 surface sends a client-owned thread
    # id + an optional ticker context. The agent is prompted with the composed
    # question; the RAW question is what gets persisted (criterion #2).
    thread_id: Optional[str] = None
    ticker: Optional[str] = None
    retry_last_failed: bool = False
    # Track A: per-run Assistant Stance override (validated against STANCES;
    # invalid values are a 400, never a silent fallback — trace must stay honest).
    assistant_stance: Optional[str] = None


def _compose_agent_question(question: str, ticker: Optional[str]) -> str:
    """Server-side prompt framing — the agent sees the ticker context; the store
    keeps the raw question (so history is clean, not prefixed)."""
    t = (ticker or "").strip().upper()
    return f"針對 {t}：{question}" if t else question



def _anthropic_subscription_stream(*, credential_id, question, model, effort, dal, history, personalization_context: str = ""):
    """7B-6: drive AI 研究 on the Claude SUBSCRIPTION via the in-process Agent-SDK
    driver, returning an ``AsyncIterator[AgentEvent]`` (the SAME vocabulary
    ``run_query_stream`` yields, so the downstream SSE / reducer / thread-persistence
    consume it unchanged).

    Used only when the ACTIVE anthropic credential is ``claude_code_oauth`` — the
    api-key anthropic and openai paths never reach here. We build the SDK driver
    for (anthropic, claude_code_oauth): the credential row from CredentialStore,
    a fully-registered ToolRegistry (the in-process read-only tool bridge), the
    OAuth token store, and the same DAL the route already holds. The request folds
    the FULL conversation ([*history, this turn's user message]) — ``_compose_input``
    in the driver role-labels multi-turn — and reuses the anthropic agent's research
    system prompt so subscription Research behaves like API-key Research.

    Imports are LOCAL (lazy) to avoid import cycles, mirroring the existing branch.
    ``effort`` maps to the Agent-SDK/Claude Code ``--effort`` option when set.
    """
    from src.agents.shared.prompts import build_system_prompt
    from src.auth_drivers.factory import build_driver
    from src.auth_drivers.protocol import LLMRequest
    from src.auth_drivers.token_store import get_token_store
    from src.model_credentials import CredentialStore
    from src.research_runtime_config import resolve_research_runtime
    from src.tools.registry import ToolRegistry

    runtime = resolve_research_runtime()
    binding = current_runtime_auth("anthropic")
    cred = binding.credential() if binding is not None else CredentialStore().get(credential_id)
    registry = ToolRegistry()
    registry.register_all()
    driver = build_driver(
        provider="anthropic",
        auth_mode="claude_code_oauth",
        credential=cred,
        token_store=binding.token_store if binding is not None else get_token_store(),
        registry=registry,
        dal=dal,
        max_turns=runtime.max_tool_calls,
        timeout_s=runtime.session_timeout_s,
        per_tool_timeout_s=runtime.per_tool_timeout_s,
    )
    # SYSTEM PROMPT (v1): the SAME constant builder the anthropic agent uses
    # (src/agents/anthropic_agent/agent.py builds build_system_prompt(freshness)).
    # We pass no freshness summary — matching the agent's freshness-off default —
    # so subscription Research uses the identical research instructions as API-key.
    instructions = build_system_prompt(personalization_context=personalization_context)
    # Multi-turn parity: when prior turns seed the conversation, the API-key
    # anthropic loop appends a [多輪脈絡] staleness guard to the system prompt
    # (src/agents/anthropic_agent/agent.py:235-240) telling the model to treat the
    # history as intent-context only and re-fetch time-sensitive facts via tools.
    # Mirror it VERBATIM so subscription Research gives the model identical
    # guidance (the history itself is folded into input_messages below).
    if history:
        instructions = (
            instructions
            + "\n\n[多輪脈絡] 以下對話歷史僅供理解使用者意圖與指代；價格、新聞、SA、"
            "基本面等時效性事實一律以工具即時查詢為準，歷史內容可能已過期。"
        )
    req = LLMRequest(
        model=model,
        instructions=instructions,
        input_messages=[*history, {"role": "user", "content": question}],
        reasoning_effort=effort,
    )
    return driver.stream_llm(req)


def _openai_subscription_stream(*, credential_id, question, model, effort, dal, history, personalization_context: str = ""):
    """S3: drive AI 研究 on the ChatGPT subscription backend via the raw
    chatgpt_oauth driver.

    This is deliberately NOT ``openai_agent.run_query_stream``: that path uses the
    OpenAI Agents SDK and sends API-key-only features (notably max_output_tokens /
    previous_response_id). The driver below owns the ChatGPT-backend-compatible
    Responses loop: stream=True, store=False, no max_output_tokens.
    """
    from src.agents.openai_agent.agent import _build_effective_prompt
    from src.auth_drivers.factory import build_driver
    from src.auth_drivers.protocol import LLMRequest
    from src.auth_drivers.token_store import get_token_store
    from src.model_credentials import CredentialStore
    from src.research_runtime_config import resolve_research_runtime
    from src.tools.registry import ToolRegistry

    from src.agents.config import get_agent_config
    config = get_agent_config()
    runtime = resolve_research_runtime()
    binding = current_runtime_auth("openai")
    cred = binding.credential() if binding is not None else CredentialStore().get(credential_id)
    registry = ToolRegistry()
    registry.register_all()
    driver = build_driver(
        provider="openai",
        auth_mode="chatgpt_oauth",
        credential=cred,
        token_store=binding.token_store if binding is not None else get_token_store(),
        registry=registry,
        dal=dal,
        max_turns=runtime.max_tool_calls,
        timeout_s=runtime.session_timeout_s,
        per_tool_timeout_s=runtime.per_tool_timeout_s,
    )
    instructions = _build_effective_prompt(dal, config, personalization_context=personalization_context)
    if history:
        instructions = (
            instructions
            + "\n\n[多輪脈絡] 以下對話歷史僅供理解使用者意圖與指代；價格、新聞、SA、"
            "基本面等時效性事實一律以工具即時查詢為準，歷史內容可能已過期。"
        )
    req = LLMRequest(
        model=model,
        instructions=instructions,
        input_messages=[*history, {"role": "user", "content": question}],
        reasoning_effort=effort,
        compaction_threshold=config.provider_compaction_threshold(model, auth_mode="chatgpt_oauth"),
    )
    return driver.stream_llm(req)


def _research_provider_stream(*, provider: str, question: str, model: str, effort: Optional[str], dal, history, personalization_context: str = ""):
    """Return the provider AgentEvent stream for AI 研究.

    This is the single dispatch point shared by the legacy page-owned
    ``/query/stream`` endpoint and the server-owned run manager. It deliberately
    preserves the existing credential/runtime branches; callers own persistence
    and event framing.
    """
    provider = provider.lower()
    if provider not in ("openai", "anthropic"):
        raise ValueError(f"Unknown provider: {provider}")
    normalized_effort = effort.strip() if isinstance(effort, str) else ""
    detail = task_route_admission_detail(
        provider,
        model,
        normalized_effort,
        task="ai_research",
    )
    if detail is not None:
        raise ValueError(detail)
    wire_effort = normalized_effort
    from src.research_runtime_config import resolve_research_runtime
    runtime = resolve_research_runtime()
    if provider == "anthropic":
        from src.agents.config import get_agent_config

        compaction_detail = client_compaction_admission_detail(
            model, get_agent_config().compaction_enabled
        )
        if compaction_detail is not None:
            raise ValueError(compaction_detail)
    from src.auth_drivers.live_resolver import resolve_live_auth
    # Track A: pass the personalization block ONLY when non-empty, so legacy
    # strict-signature fakes/drivers see an unchanged call shape when the
    # profile is off (off = byte-identical workbench behavior).
    _pctx = {"personalization_context": personalization_context} if personalization_context else {}

    if provider == "openai":
        _auth = resolve_live_auth("openai")
        _auth_mode = "chatgpt_oauth" if _auth.source == "oauth_driver_unwired" else "api_key"
        _auth_detail = model_auth_admission_detail(model, _auth_mode)
        if _auth_detail is not None:
            raise ValueError(_auth_detail)
        if _auth.source == "oauth_driver_unwired":
            return _openai_subscription_stream(
                credential_id=_auth.credential_id, question=question,
                model=model, effort=wire_effort, dal=dal, history=history, **_pctx,
            )
        from src.agents.openai_agent.agent import run_query_stream
        return run_query_stream(
            question=question, model=model, dal=dal,
            reasoning_effort=wire_effort, history=history,
            max_tool_calls=runtime.max_tool_calls, **_pctx,
        )

    if provider == "anthropic":
        _auth = resolve_live_auth("anthropic")
        _auth_mode = "claude_code_oauth" if _auth.source == "oauth_driver_unwired" else "api_key"
        _auth_detail = model_auth_admission_detail(model, _auth_mode)
        if _auth_detail is not None:
            raise ValueError(_auth_detail)
        if _auth.source == "oauth_driver_unwired":
            return _anthropic_subscription_stream(
                credential_id=_auth.credential_id, question=question,
                model=model, effort=wire_effort, dal=dal, history=history, **_pctx,
            )
        from src.agents.anthropic_agent.agent import run_query_stream
        return run_query_stream(
            question=question, model=model, dal=dal,
            effort=wire_effort, history=history,
            max_tool_calls=runtime.max_tool_calls, **_pctx,
        )

    raise ValueError(f"Unknown provider: {provider}")


def _persist_user_turn(store, *, thread_id, question, ticker, provider, model, title) -> None:
    """Best-effort: a persistence failure must never break the SSE answer (#4)."""
    try:
        store.ensure_thread(id=thread_id, title=title, ticker=(ticker or None), provider=provider, model=model)
        store.append_message(thread_id=thread_id, role="user", content=question, tickers=[ticker] if ticker else None)
    except Exception as e:  # noqa: BLE001 — best-effort by design
        logger.warning("research persist (user turn) failed, continuing: %s", e)


def _persist_assistant_turn(
    store,
    *,
    thread_id,
    done_data,
    collected,
    elapsed,
    effort=None,
    personalization=None,
    run_id=None,
    error_code=None,
) -> None:
    """Best-effort assistant persistence on a `done` terminal (#3 tool_calls from
    the trace, #4 safe). accumulate_tool_calls runs INSIDE the guard (SF1)."""
    try:
        store.append_message(
            thread_id=thread_id, role="assistant",
            run_id=run_id,
            content=done_data.get("answer", "") or "",
            provider=done_data.get("provider"), model=done_data.get("model"),
            effort=effort,
            tools_used=done_data.get("tools_used"), tool_calls=accumulate_tool_calls(collected),
            token_usage=done_data.get("token_usage"), elapsed_seconds=elapsed,
            error_code=error_code,
            personalization=personalization,
        )
    except Exception as e:  # noqa: BLE001 — best-effort by design
        logger.warning("research persist (assistant turn) failed, continuing: %s", e)


def _persist_error_turn(
    store,
    *,
    thread_id,
    content,
    collected,
    provider,
    model,
    elapsed,
    effort=None,
    personalization=None,
    run_id=None,
    error_code=None,
    token_usage=None,
) -> None:
    """Best-effort persistence of a NON-`done` terminal (agent error / stream
    exception) as an is_error assistant turn — so reload doesn't show a dangling
    user question with no reply (MUST-FIX 2). Partial trace preserved."""
    try:
        store.append_message(
            thread_id=thread_id, role="assistant", content=content or "(error)",
            run_id=run_id,
            provider=provider, model=model, effort=effort, tool_calls=accumulate_tool_calls(collected),
            token_usage=token_usage,
            elapsed_seconds=elapsed, is_error=True, error_code=error_code,
            personalization=personalization,
        )
    except Exception as e:  # noqa: BLE001 — best-effort by design
        logger.warning("research persist (error turn) failed, continuing: %s", e)


class QueryResponse(BaseModel):
    """Response from POST /query."""
    answer: str
    tools_used: List[str]
    provider: str
    model: str


def _resolve_query_task_route(
    request: QueryRequest,
    provider: str,
) -> tuple[str, str]:
    if provider not in ("openai", "anthropic"):
        raise HTTPException(
            status_code=400,
            detail=f"Unknown provider: {provider}. Use 'openai' or 'anthropic'.",
        )

    model, effort = request.model, request.effort
    if model is None:
        from src.agents.config import resolve_research_route

        model, effort = resolve_research_route(provider)
    model = model.strip() if isinstance(model, str) else ""
    effort = effort.strip() if isinstance(effort, str) else ""
    if not model:
        raise HTTPException(
            status_code=422,
            detail={"code": "model_required", "field": "model"},
        )
    detail = task_route_admission_detail(
        provider,
        model,
        effort,
        task="ai_research",
    )
    if detail is not None:
        raise HTTPException(status_code=422, detail=detail)
    return model, effort


def _require_live_model_auth(provider: str, model: str) -> None:
    from src.auth_drivers.live_resolver import resolve_live_auth

    resolution = resolve_live_auth(provider)
    if resolution.source == "oauth_driver_unwired":
        auth_mode = (
            "chatgpt_oauth" if provider == "openai" else "claude_code_oauth"
        )
    else:
        auth_mode = "api_key"
    detail = model_auth_admission_detail(model, auth_mode)
    if detail is not None:
        raise HTTPException(status_code=422, detail=detail)


def _require_client_compaction_compatibility(provider: str, model: str) -> None:
    if provider != "anthropic":
        return
    from src.agents.config import get_agent_config

    detail = client_compaction_admission_detail(
        model, get_agent_config().compaction_enabled
    )
    if detail is not None:
        raise HTTPException(status_code=422, detail=detail)


@router.post("/query", response_model=QueryResponse)
async def query_agent(
    request: QueryRequest,
    dal=Depends(get_dal),
) -> QueryResponse:
    """
    Execute a natural language query using an AI agent.

    The agent has access to all ArkScope tools (news, prices, options,
    signals, fundamentals) and will call them as needed to answer your question.

    Args:
        request: QueryRequest with question, provider, and optional model override

    Returns:
        QueryResponse with answer, tools_used, provider, and model

    Examples:
        - "What's the sentiment for NVDA this week?"
        - "How has the AI_CHIPS sector performed?"
        - "Give me AMD's IV analysis"
        - "Generate a morning brief"
    """
    provider = request.provider.lower()
    model, effort = _resolve_query_task_route(request, provider)
    with activate_runtime_auth(require_active_runtime_auth(provider)):
        return await _run_bound_query(request, dal, provider, model, effort)


async def _run_bound_query(request, dal, provider, model, effort):
    _require_live_model_auth(provider, model)
    _require_client_compaction_compatibility(provider, model)
    personalization_context, _ptrace = _resolve_personalization(request.assistant_stance)
    _pctx = {"personalization_context": personalization_context} if personalization_context else {}

    if provider == "openai":
        try:
            from src.agents.openai_agent import run_query
            result = await run_query(
                question=request.question,
                model=model,
                dal=dal,
                reasoning_effort=effort,
                **_pctx,
            )
        except ImportError as e:
            raise HTTPException(
                status_code=503,
                detail=f"OpenAI Agents SDK not available: {e}"
            )
        except Exception as e:
            logger.error(f"OpenAI agent error: {e}")
            raise HTTPException(status_code=500, detail=str(e))

    elif provider == "anthropic":
        try:
            from src.agents.anthropic_agent import run_query
            result = run_query(
                question=request.question,
                model=model,
                dal=dal,
                effort=effort,
                **_pctx,
            )
        except ImportError as e:
            raise HTTPException(
                status_code=503,
                detail=f"Anthropic SDK not available: {e}"
            )
        except Exception as e:
            logger.error(f"Anthropic agent error: {e}")
            raise HTTPException(status_code=500, detail=str(e))

    return QueryResponse(**result)


@router.post("/query/stream")
async def query_agent_stream(
    request: QueryRequest,
    dal=Depends(get_dal),
    store=Depends(get_thread_store),
):
    """
    Execute a query with Server-Sent Events for live progress.

    Returns a stream of SSE events as the agent processes the query.
    Each event has ``data: {"type": "...", "data": {...}}`` format.

    Event types:
        - thinking: API call started
        - text: Intermediate text from model
        - tool_start: Tool execution begins
        - tool_end: Tool execution finished
        - error: Error occurred
        - done: Final answer with full result
    """
    provider = request.provider.lower()
    res_model, res_effort = _resolve_query_task_route(request, provider)
    auth_binding = require_active_runtime_auth(provider)
    with activate_runtime_auth(auth_binding):
        _require_live_model_auth(provider, res_model)
    _require_client_compaction_compatibility(provider, res_model)
    # Track A: validate the stance override + resolve profile context BEFORE the
    # stream starts, so an invalid value is a clean 400 (not a mid-stream error).
    personalization_context, personalization = _resolve_personalization(request.assistant_stance)
    # #2: the agent sees the ticker-framed question; the store keeps the raw one.
    agent_question = _compose_agent_question(request.question, request.ticker)
    # C-2b persistence gated on a valid client-owned thread id (#5). Invalid →
    # just don't persist (never error the stream — #4).
    from src.research_threads import build_thread_history, valid_thread_id
    persist = valid_thread_id(request.thread_id)

    async def event_generator():
        from src.sec_research.capture_lock import ResearchPublication

        with ResearchPublication() as publication:
            events = protected_event_generator()
            try:
                while True:
                    with publication.activate():
                        try:
                            event = await anext(events)
                        except StopAsyncIteration:
                            break
                    yield event
            finally:
                with publication.activate():
                    await events.aclose()

    async def protected_event_generator():
        import time as _time
        from src.sec_research.capture_lock import citation_publication

        # Multi-turn (C-2c): prior thread turns seed the agent. Fetch BEFORE
        # persisting this turn's user message so it isn't duplicated. full_thread
        # policy, no silent truncation (AI_RESEARCH_CONTEXT_MEMORY_PLAN.md §4).
        history = (
            build_thread_history(
                store,
                request.thread_id,
                exclude_last_failed_pair=request.retry_last_failed,
            )
            if persist
            else []
        )
        if persist:
            _persist_user_turn(
                store, thread_id=request.thread_id, question=request.question,
                ticker=request.ticker, provider=provider, model=res_model,
                title=request.question[:TITLE_MAX],
            )
        collected: list[tuple[str, dict]] = []  # (#3) tool_start/tool_end trace
        done_data: Optional[dict] = None
        error_content: Optional[str] = None  # set on a non-done terminal (MUST-FIX 2)
        error_code: Optional[str] = None
        guard = current_output_guard() or OutputGuard()
        stream = None
        t0 = _time.monotonic()
        try:
            with activate_runtime_auth(auth_binding):
                with activate_output_guard(guard):
                    guard.add_secret(auth_binding._api_key)
                    stream = _research_provider_stream(
                        provider=provider,
                        question=agent_question,
                        model=res_model,
                        effort=res_effort,
                        dal=dal,
                        history=history,
                        personalization_context=personalization_context,
                    )
                    stream = protect_events(stream, guard=guard)

                async for event in stream:
                    # The outer publication owner retains any new reference
                    # before it can escape via SSE, including transient runs.
                    with citation_publication(event=event.data):
                        pass
                    etype = getattr(event.type, "value", event.type)
                    if etype == "error":
                        event.data = {
                            key: sanitize_runtime_error(value, binding=auth_binding)
                            if key in ("error", "message", "detail") else value
                            for key, value in event.data.items()
                        }
                        if "stop_details" in event.data:
                            event.data["stop_details"] = safe_refusal_details(
                                event.data["stop_details"], binding=auth_binding,
                            )
                    if etype == "done":
                        # SSE and persistence carry the same injected trace.
                        event.data["personalization"] = dict(personalization)
                    if persist:
                        if etype in ("tool_start", "tool_end"):
                            collected.append((etype, event.data))
                        elif etype == "done":
                            done_data = event.data
                        elif etype == "error":
                            error_content = event.data.get("error") or event.data.get("message")
                    yield event.to_sse()
        except Exception as e:
            from src.agents.shared.events import AgentEvent, EventType
            with activate_output_guard(guard):
                error_content = sanitize_runtime_error(e, binding=auth_binding)
            logger.error("Stream error: %s", error_content)
            if isinstance(e, OutputBoundaryError):
                error_code = "provider_call_failed"
                yield AgentEvent(EventType.error, {"error": error_content, "code": error_code}).to_sse()
            else:
                yield AgentEvent(EventType.error, {"message": error_content}).to_sse()
        finally:
            if stream is not None:
                await stream.aclose()
            # Persist the terminal turn. done → assistant; a non-done terminal
            # (agent error / stream exception) → an is_error turn so reload never
            # shows a dangling user question (MUST-FIX 2). Both best-effort (#4).
            # A pure client disconnect (no done, no error) leaves only the user
            # turn — see spec §6b (only resolved turns survive reload).
            if persist:
                elapsed = round(_time.monotonic() - t0, 3)
                if done_data is not None:
                    _persist_assistant_turn(store, thread_id=request.thread_id, done_data=done_data, collected=collected, elapsed=elapsed, effort=res_effort, personalization=personalization)
                elif error_content is not None:
                    _persist_error_turn(store, thread_id=request.thread_id, content=error_content, collected=collected, provider=provider, model=res_model, effort=res_effort, elapsed=elapsed, personalization=personalization, error_code=error_code)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/query/providers")
async def list_providers() -> dict:
    """
    List available agent providers and their status.

    Returns:
        Dict with provider names and availability status
    """
    providers = {}

    # Check OpenAI
    try:
        import agents
        providers["openai"] = {
            "available": True,
            "sdk_version": getattr(agents, "__version__", "unknown"),
        }
    except ImportError:
        providers["openai"] = {
            "available": False,
            "install": "pip install openai-agents",
        }

    # Check Anthropic
    try:
        import anthropic
        providers["anthropic"] = {
            "available": True,
            "sdk_version": getattr(anthropic, "__version__", "unknown"),
        }
    except ImportError:
        providers["anthropic"] = {
            "available": False,
            "install": "pip install anthropic",
        }

    return {"providers": providers}
