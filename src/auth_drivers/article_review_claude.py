"""Offline Claude pixel candidate; both production execution gates remain closed.

Per-request tokens and a run USD-equivalent stopping threshold are distinct.
Neither the threshold nor retained-byte checks prove a hard whole-run cost cap.
"""

from __future__ import annotations

from src.sa.article_review_wire_schema import provider_schema

import asyncio
import base64
from dataclasses import asdict, dataclass, is_dataclass, replace
from datetime import datetime, timezone
import math
import os
import shutil
import tempfile
from typing import Callable

from anyio.abc import Process
from pydantic import ValidationError
from claude_agent_sdk import (
    AssistantMessage, ClaudeAgentOptions, ResultMessage, ServerToolUseBlock,
    SystemMessage, TextBlock, ThinkingBlock, ToolResultBlock, ToolUseBlock, UserMessage,
    RateLimitEvent, StreamEvent, ConversationResetMessage, HookEventMessage,
)
from claude_agent_sdk._internal.transport.subprocess_cli import SubprocessCLITransport
from claude_agent_sdk._internal.client import InternalClient
from claude_agent_sdk.types import (TaskStartedMessage, TaskProgressMessage, TaskNotificationMessage,
                                   TaskUpdatedMessage, MirrorErrorMessage)

from src.sa.article_review_route import (
    ADAPTER_VERSIONS, TASK, ReviewParameters, ReviewRoute, ReviewUnavailable, ReviewUsage, _json, require_review_sdk,
    review_transport_controls, review_wire_payload,
)
from src.sa.article_review_failures import (
    RateLimitObservation, ReviewFailure, StreamNoteCollector, classify_failure, safe_failure,
)
from src.sa.article_review_transport import MAX_REVIEW_OUTPUT_BYTES, ModelResult, _selected_secrets
from src.model_capabilities import capability_for
from src.llm_payload_limits import MAX_MODEL_PAYLOAD_BYTES
from . import claude_agent_sdk_runtime as runtime
from .claude_agent_sdk_runtime import review_request_output_cap
from . import subscription_structured_output as facade
from .structured_model_result import WebModelError, require_response_model, validate_output
from .structured_model_usage import claude_usage_observation, validate_usage_observation


# The public query() wrapper does not explicitly close its inner iterator on
# early exit in SDK 0.2.181 either. Own process_query so its inner cleanup runs.
async def _claude_query(**kwargs):
    stream = InternalClient().process_query(**kwargs)
    transport = kwargs.get("transport")
    try:
        async for message in stream:
            if isinstance(transport, _OwnedSubprocessTransport):
                message = transport.restore_continuation(message)
            yield message
    finally:
        await stream.aclose()


_OUTPUT_CONTINUATION_TEXT = (
    "Output token limit hit. Resume directly \u2014 no apology, no recap of what you were doing. "
    "Pick up mid-thought if that is where the cut happened. Break remaining work into smaller pieces."
)


@dataclass
class _OutputContinuationMessage(UserMessage):
    session_id: str | None = None


class _OwnedSubprocessTransport:
    """Keep the process handle after the SDK clears its transport during failure."""

    def __init__(self, transport):
        self._transport = transport
        self._process = getattr(transport, "_process", None)
        self._pid = facade._transport_child_pid(transport)
        self._continuations = {}

    def __getattr__(self, name):
        return getattr(self._transport, name)

    async def connect(self):
        try:
            await self._transport.connect()
            from src.sa.article_review_transport_archive import install_cli_capture
            install_cli_capture(self._transport)
        finally:
            self._process = getattr(self._transport, "_process", None)
            self._pid = facade._transport_child_pid(self._transport)

    async def read_messages(self):
        async for packet in self._transport.read_messages():
            from src.sa.article_review_transport_archive import observe_payload_async
            await observe_payload_async("cli", packet)
            # SDK 0.2.181 still drops isSynthetic and user session_id. Preserve only
            # this pinned CLI notice's provenance; never rewrite raw evidence.
            if (type(packet) is dict and packet.get("type") == "user"
                    and packet.get("isSynthetic") is True
                    and packet.get("parent_tool_use_id") is None and packet.get("origin") is None
                    and type(packet.get("uuid")) is str and packet["uuid"]
                    and type(packet.get("session_id")) is str and packet["session_id"]):
                body = packet.get("message")
                if (type(body) is dict and body.get("role") == "user" and body.get("origin") is None
                        and body.get("content") in (
                            _OUTPUT_CONTINUATION_TEXT,
                            [dict(type="text", text=_OUTPUT_CONTINUATION_TEXT)])):
                    self._continuations[packet["uuid"]] = packet["session_id"]
            yield packet

    def restore_continuation(self, message):
        if isinstance(message, UserMessage):
            session = self._continuations.pop(message.uuid, None)
            content = message.content
            text = (content if type(content) is str else content[0].text
                    if type(content) is list and len(content) == 1 and isinstance(content[0], TextBlock)
                    else None)
            if (session is not None and text == _OUTPUT_CONTINUATION_TEXT
                    and message.origin is None and message.parent_tool_use_id is None):
                return _OutputContinuationMessage(content=content, uuid=message.uuid,
                    tool_use_result=message.tool_use_result, session_id=session)
        return message


_SUBTYPE_DETAILS = {
    "error_during_execution": "claude_subtype_execution_error",
    "error_max_turns": "claude_subtype_max_turns",
    "error_max_structured_output_retries": "claude_subtype_structured_output_retries",
    "error_max_budget_usd": "claude_subtype_budget_error",
}
_TERMINAL_DETAILS = {
    "max_turns": "claude_terminal_max_turns",
    "aborted_streaming": "claude_terminal_aborted_streaming",
    "aborted_tools": "claude_terminal_aborted_tools",
    "budget_exhausted": "claude_terminal_budget_exhausted",
    "structured_output_retry_exhausted": "claude_terminal_structured_output_retry_exhausted",
    "blocking_limit": "claude_terminal_blocking_limit",
    "rapid_refill_breaker": "claude_terminal_rapid_refill_breaker",
    "prompt_too_long": "claude_terminal_prompt_too_long",
    "image_error": "claude_terminal_image_error",
    "model_error": "claude_terminal_model_error",
    "api_error": "claude_terminal_api_error",
    "malformed_tool_use_exhausted": "claude_terminal_malformed_tool_use_exhausted",
    "stop_hook_prevented": "claude_terminal_stop_hook_prevented",
    "hook_stopped": "claude_terminal_hook_stopped",
    "tool_deferred": "claude_terminal_tool_deferred",
    "background_requested": "claude_terminal_background_requested",
    "tool_deferred_unavailable": "claude_terminal_tool_deferred_unavailable",
    "turn_setup_failed": "claude_terminal_turn_setup_failed",
}
_STOP_DETAILS = {"stop_sequence": "claude_stop_sequence", "pause_turn": "claude_stop_pause_turn",
                 "tool_deferred": "claude_stop_tool_deferred"}
_REAP_TIMEOUT_S = 5.0
_MESSAGE_NAMES = {cls: cls.__name__ for cls in (SystemMessage, AssistantMessage, UserMessage,
    ResultMessage, StreamEvent, RateLimitEvent, ConversationResetMessage, HookEventMessage,
    TaskStartedMessage, TaskProgressMessage, TaskNotificationMessage, TaskUpdatedMessage, MirrorErrorMessage)}


def _fixed_detail(value, known, fallback):
    return known.get(value, fallback) if type(value) is str else fallback


def _protocol_message_limit(limit):
    # Structured value + JSON-string duplicate + raw reasoning escaped up to 6x
    # + independently bounded ancillary content. This bounds encoded JSONL.
    return 7 * limit + 7 * MAX_MODEL_PAYLOAD_BYTES + 4096


def _prepare_call(*, wire, controls, token, config_dir, runtime, max_output_bytes=MAX_REVIEW_OUTPUT_BYTES,
                  max_turns=None):
    """Pure typed-message/options preparation; does not admit or start execution."""
    if max_turns is not None and (type(max_turns) is not int or max_turns <= 0):
        raise ReviewUnavailable("review_controls_unsupported")
    try:
        parameters = ReviewParameters.model_validate({k: v for k, v in controls.items() if k != "model"})
        output_cap = review_request_output_cap(controls["model"], parameters.max_output_tokens)
    except (ValueError, KeyError):
        raise ReviewUnavailable("review_controls_unsupported") from None
    blocks = []
    for block in wire["content"]:
        if block["type"] == "text":
            blocks.append(dict(type="text", text=block["text"]))
        elif (block["type"] == "image" and block["media_type"] == "image/png"
                and type(block["data"]) is bytes):
            blocks.append(dict(type="image", source=dict(type="base64", media_type="image/png",
                data=base64.b64encode(block["data"]).decode("ascii"))))
        else:
            raise ReviewUnavailable("review_transport_failed")

    async def prompt():
        yield {"type": "user", "message": {"role": "user", "content": blocks},
               "parent_tool_use_id": None}

    options = ClaudeAgentOptions(model=controls["model"], effort=controls["effort"],
        system_prompt=wire["system"], output_format={"type": "json_schema",
            "schema": provider_schema(wire["response_schema"], adapter="claude")},
        tools=[], allowed_tools=[], disallowed_tools=list(facade.REVIEWED_DISALLOWED_TOOLS),
        mcp_servers={}, setting_sources=[], strict_mcp_config=True, permission_mode="dontAsk",
        verbatim_prompts=True, fallback_model=None, max_budget_usd=parameters.max_budget_usd, max_turns=max_turns,
        max_buffer_size=_protocol_message_limit(max_output_bytes),
        cli_path=str(runtime.cli_path), cwd=config_dir, stderr=facade.discard_claude_sdk_stderr,
        env=facade.build_claude_child_environment(token=token, config_dir=config_dir))
    options.env.update(CLAUDE_CODE_MAX_RETRIES="0", DISABLE_AUTO_COMPACT="1",
                       CLAUDE_CODE_MAX_OUTPUT_TOKENS=str(output_cap))
    return prompt(), options


def _require_model(observed, selected):
    from src.sa.article_review_diagnostics import current_diagnostics

    capture = current_diagnostics()
    if capture is not None:
        capture.observe_model(observed)
    invalid = False
    try:
        require_response_model({"model": observed}, selected)
    except WebModelError:
        invalid = True
    if invalid:
        raise ReviewUnavailable("review_result_invalid", detail="claude_model_mismatch")
    cap = capability_for(selected)
    # Registry prefix recognition is not approval of an unselected snapshot.
    allowed = {selected}
    if selected in (cap.id, *cap.aliases):
        allowed.update((cap.id, *cap.aliases))
    if observed not in allowed:
        raise ReviewUnavailable("review_result_invalid", detail="claude_model_mismatch")


def _review_usage_observation(message, selected):
    aggregate = message.model_usage
    if type(aggregate) is not dict or not aggregate:
        raise WebModelError("model_usage_invalid")
    observations = {}
    for model, row in aggregate.items():
        if model != selected:
            cap = capability_for(model) if type(model) is str else None
            # Prefix recognition alone does not register an auxiliary model.
            if cap is None or cap.provider != "anthropic" or model not in (cap.id, *cap.aliases):
                raise ReviewUnavailable("review_result_invalid", detail="claude_model_mismatch")
        # Validate each ledger row against its own identity, not answer authority.
        observation = claude_usage_observation(replace(message, model_usage={model: row}), model)
        if row.get("provider") not in (None, "firstParty"):
            raise ReviewUnavailable("review_result_invalid", detail="claude_usage_provider")
        if row.get("webSearchRequests") not in (None, 0):
            raise ReviewUnavailable("review_result_invalid", detail="claude_usage_web_search")
        if row.get("canonicalModel") not in (None, model):
            raise ReviewUnavailable("review_result_invalid", detail="claude_model_mismatch")
        observations[model] = observation
    if selected not in aggregate:
        raise WebModelError("model_usage_invalid")
    values = {}
    for field in observations[selected]["values"]:
        counts = [observation["values"][field] for observation in observations.values()]
        values[field] = None if any(count is None for count in counts) else sum(counts)
    return validate_usage_observation(dict(basis="claude_model_usage", values=values,
        main_loop=observations[selected]["main_loop"]))


async def _await_owned(awaitable, timeout_s, stop_requested=None):
    """Bound a cooperative SDK await without moving its cancel scopes to a new task."""
    task = asyncio.current_task()
    expired = False

    def expire():
        nonlocal expired
        if stop_requested is not None:
            if stop_requested.is_set():
                return
            stop_requested.set()
        expired = True
        task.cancel()

    alarm = asyncio.get_running_loop().call_later(max(0, timeout_s), expire)
    try:
        result = await awaitable
        if not expired:
            return result
    except (asyncio.CancelledError, StopAsyncIteration):
        if not expired:
            raise
    finally:
        alarm.cancel()
    raise asyncio.TimeoutError


async def _close_owned(value):
    if value is None:
        return True
    close = getattr(value, "aclose", None) or getattr(value, "close", None)
    if close is None:
        return False
    try:
        await _await_owned(close(), facade._CLAUDE_SHUTDOWN_TIMEOUT_S)
        return True
    except (Exception, asyncio.CancelledError):
        return False


async def _reap_owned(process, pid):
    try:
        # A timed-out close may not have reached SDK terminate/kill escalation.
        if process is not None and getattr(process, "returncode", None) is None:
            kill = getattr(process, "kill", None)
            if kill is not None:
                try:
                    kill()
                except ProcessLookupError:
                    pass
        await _await_owned(facade._reap_owned_child(pid), _REAP_TIMEOUT_S)
        if pid is not None:
            # The shared best-effort reaper suppresses OSError/deadline expiry;
            # neither is proof of successful cleanup for a review request.
            try:
                return os.waitpid(pid, os.WNOHANG)[0] == pid
            except ChildProcessError:
                pass
        return True
    except (Exception, asyncio.CancelledError):
        return False


async def _cleanup_owned(*, stream, child, directory):
    try:
        pid = child._pid if isinstance(child, _OwnedSubprocessTransport) else facade._transport_child_pid(child)
        process = getattr(child, "_process", None)
        stream_closed = await _close_owned(stream)
        child_closed = await _close_owned(child)
        # SDK close discards its Process without closing a buffered stdout pipe.
        if isinstance(process, Process):
            process_closed = await _close_owned(process)
            child_closed = child_closed and process_closed
        reaped = await _reap_owned(process, pid)
        return tuple(step for step, ok in (("stream", stream_closed), ("child", child_closed),
                                          ("reap", reaped)) if not ok)
    finally:
        if directory is not None:
            shutil.rmtree(directory, ignore_errors=True)


def _reported_cost(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        return None
    return float(value)


async def _read_result(stream, *, wire, controls, limit, deadline, stop_requested=None, notes=None):
    notes = notes if notes is not None else StreamNoteCollector()
    try:
        result = await _read_result_messages(stream, wire=wire, controls=controls, limit=limit,
            deadline=deadline, stop_requested=stop_requested, notes=notes)
    except ReviewUnavailable as exc:
        error = ReviewUnavailable(str(exc), failure=notes.attach(exc.failure))
    else:
        if notes.snapshot():
            result["stream_notes"] = notes.snapshot()
        return result
    raise error from None


async def _read_result_messages(stream, *, wire, controls, limit, deadline, stop_requested, notes):
    from src.sa.article_review_diagnostics import current_diagnostics, observe_claude_result

    capture = current_diagnostics()
    initialized, session, observed = False, None, None
    assistant_seen = False
    retained = ancillary_retained = reasoning_bytes = 0
    structured_ids, pending_results = set(), set()
    last_structured = None
    rate_limit = None
    iterator = stream.__aiter__()
    while True:
        ended = False
        try:
            remaining = facade._remaining(deadline)
            message = await _await_owned(iterator.__anext__(), remaining, stop_requested)
        except StopAsyncIteration:
            ended = True
        if ended:
            raise ReviewUnavailable("review_result_invalid", detail="claude_stream_end")
        from src.sa.article_review_transport_archive import observe_payload_async
        await observe_payload_async("sdk", message)
        if not is_dataclass(message):
            raise ReviewUnavailable("review_result_invalid", failure=ReviewFailure(
                kind="response_structure", detail="claude_message_type", sdk_message_type="unknown"))
        if capture is not None:
            capture.mark_phase("provider_response")
            if isinstance(message, AssistantMessage):
                capture.observe_model(message.model)
                for index, block in enumerate(capture.collection(message.content, owner=message, slot="content")):
                    if isinstance(block, ToolUseBlock):
                        capture.observe_output("tool_input", block.input, owner=message, slot=index)
                    elif isinstance(block, TextBlock):
                        capture.observe_output("response_text", block.text, owner=message, slot=index)
            elif isinstance(message, ResultMessage):
                observe_claude_result(message)
        retained_message = asdict(message)
        if isinstance(message, ResultMessage):
            # A NaN ledger is a CLI budget stop, not permission to lose token usage.
            retained_message["total_cost_usd"] = _reported_cost(message.total_cost_usd)
            rows = retained_message.get("model_usage")
            if isinstance(rows, dict):
                for row in rows.values():
                    if isinstance(row, dict) and "costUSD" in row:
                        row["costUSD"] = _reported_cost(row["costUSD"])
        invalid = False
        try:
            size = len(_json(retained_message))
        except (TypeError, ValueError, OverflowError):
            invalid = True
        if invalid:
            raise ReviewUnavailable("review_result_invalid", detail="claude_message_encoding")
        payload_bytes = 0
        message_reasoning_bytes = encoded_reasoning = 0
        candidates = []
        if isinstance(message, AssistantMessage):
            candidates = [block.input for block in message.content
                if isinstance(block, ToolUseBlock) and block.name == "StructuredOutput"]
            for block in message.content:
                if isinstance(block, ThinkingBlock):
                    if type(block.thinking) is not str:
                        raise ReviewUnavailable("review_result_invalid", detail="claude_assistant_block")
                    message_reasoning_bytes += len(block.thinking.encode("utf-8"))
                    encoded_reasoning += len(_json(block.thinking)) - 2
        elif isinstance(message, ResultMessage):
            if message.structured_output is not None:
                candidates.append(message.structured_output)
            if isinstance(message.result, str):
                if len(message.result.encode("utf-8")) > limit:
                    raise ReviewUnavailable("review_result_limit", detail="claude_result_text_bytes")
                payload_bytes += len(_json(message.result))
        for candidate in candidates:
            candidate_bytes = len(_json(candidate))
            if candidate_bytes > limit:
                raise ReviewUnavailable("review_result_limit", detail="claude_output_bytes")
            payload_bytes += candidate_bytes
        # Only known answer/reasoning fields receive escaping headroom. Quotes,
        # signatures, prose and notices remain in the original ancillary budget.
        ancillary = size - payload_bytes - encoded_reasoning
        ancillary_retained += ancillary
        retained += size
        reasoning_bytes += message_reasoning_bytes
        if (message_reasoning_bytes > MAX_MODEL_PAYLOAD_BYTES
                or ancillary > MAX_MODEL_PAYLOAD_BYTES + 4096 or size > _protocol_message_limit(limit)):
            raise ReviewUnavailable("review_result_limit", detail="claude_message_bytes")
        if (reasoning_bytes > MAX_MODEL_PAYLOAD_BYTES
                or ancillary_retained > 2 * MAX_MODEL_PAYLOAD_BYTES + 8192
                or retained > 8 * limit + 8 * MAX_MODEL_PAYLOAD_BYTES + 8192):
            raise ReviewUnavailable("review_result_limit", detail="claude_stream_bytes")
        if isinstance(message, SystemMessage):
            if initialized and message.subtype != "init":
                _check_notice_session(message, session)
                notes.add(_MESSAGE_NAMES.get(type(message), "unknown"), message.subtype)
                continue
            if message.subtype != "init" or initialized:
                raise ReviewUnavailable("review_result_invalid", failure=ReviewFailure(
                    kind="response_structure", detail="claude_system_sequence",
                    sdk_message_type=_MESSAGE_NAMES.get(type(message), "unknown"), system_subtype=message.subtype))
            data = message.data
            runtime.require_subscription_auth_source(data)
            _require_model(data.get("model"), controls["model"])
            if type(data.get("tools")) is not list or any(tool != "StructuredOutput" for tool in data["tools"]):
                raise ReviewUnavailable("review_result_invalid", detail="claude_init_tools")
            if data.get("mcp_servers") != []:
                raise ReviewUnavailable("review_result_invalid", detail="claude_init_mcp")
            if type(data.get("session_id")) is not str or not data["session_id"]:
                raise ReviewUnavailable("review_result_invalid", detail="claude_init_session")
            initialized, session, observed = True, data["session_id"], data["model"]
            continue
        if not initialized:
            raise ReviewUnavailable("review_result_invalid", detail="claude_before_init")
        if isinstance(message, ConversationResetMessage):
            raise ReviewUnavailable("review_result_invalid", detail="claude_conversation_reset")
        if isinstance(message, RateLimitEvent):
            if message.session_id != session:
                raise ReviewUnavailable("review_result_invalid", detail="claude_rate_limit_session")
            invalid = False
            try:
                observation = RateLimitObservation(status=message.rate_limit_info.status,
                    rate_limit_type=message.rate_limit_info.rate_limit_type)
            except ValidationError:
                invalid = True
            if invalid:
                raise ReviewUnavailable("review_result_invalid", detail="claude_rate_limit_invalid")
            rate_limit = observation.model_dump()
            if observation.status == "rejected":
                raise ReviewUnavailable("review_transport_failed", failure=ReviewFailure(
                    kind="provider", detail="claude_rate_limited", sdk_message_type="RateLimitEvent",
                    rate_limit_status=observation.status, rate_limit_type=observation.rate_limit_type))
            continue
        if isinstance(message, AssistantMessage):
            _require_model(message.model, controls["model"])
            if message.parent_tool_use_id is not None:
                raise ReviewUnavailable("review_result_invalid", detail="claude_assistant_parent")
            if message.error is not None:
                raise ReviewUnavailable("review_result_invalid", detail="claude_assistant_error")
            for block in message.content:
                if isinstance(block, ToolUseBlock) and block.name == "StructuredOutput":
                    if (type(block.id) is not str or not block.id or block.id in structured_ids
                            or type(block.input) is not dict):
                        raise ReviewUnavailable("review_result_invalid", detail="claude_structured_tool")
                    structured_ids.add(block.id)
                    pending_results.add(block.id)
                    last_structured = block.input
                elif isinstance(block, (ToolUseBlock, ServerToolUseBlock)):
                    raise ReviewUnavailable("review_result_invalid", detail="claude_unexpected_tool")
                elif not isinstance(block, (TextBlock, ThinkingBlock)):
                    raise ReviewUnavailable("review_result_invalid", detail="claude_assistant_block")
            assistant_seen = True
            continue
        if isinstance(message, UserMessage):
            if message.parent_tool_use_id is not None or message.origin is not None:
                raise ReviewUnavailable("review_result_invalid", detail="claude_user_origin")
            if isinstance(message, _OutputContinuationMessage):
                if message.session_id != session or not assistant_seen or pending_results:
                    raise ReviewUnavailable("review_result_invalid", detail="claude_user_origin")
                notes.add("UserMessage", "output_token_continuation")
                continue
            content = message.content
            if type(content) is not list or len(content) != 1:
                raise ReviewUnavailable("review_result_invalid", detail="claude_user_content")
            block = message.content[0]
            if (not isinstance(block, ToolResultBlock) or type(block.tool_use_id) is not str
                    or block.tool_use_id not in pending_results
                    or block.is_error not in (None, False, True)):
                raise ReviewUnavailable("review_result_invalid", detail="claude_tool_result")
            pending_results.remove(block.tool_use_id)
            continue
        if not isinstance(message, ResultMessage):
            _check_notice_session(message, session)
            notes.add(_MESSAGE_NAMES.get(type(message), "unknown"), getattr(message, "subtype", None))
            continue
        if message.session_id != session:
            raise ReviewUnavailable("review_result_invalid", detail="claude_result_session")
        if message.permission_denials:
            raise ReviewUnavailable("review_result_invalid", detail="claude_result_permission_denials")
        if message.deferred_tool_use:
            raise ReviewUnavailable("review_result_invalid", detail="claude_result_deferred_tool")
        if message.origin is not None:
            raise ReviewUnavailable("review_result_invalid", detail="claude_result_origin")
        if message.api_error_status is not None:
            if type(message.api_error_status) is int and 100 <= message.api_error_status <= 599:
                raise ReviewUnavailable("review_transport_failed", failure=ReviewFailure(
                    kind="http", http_status=message.api_error_status, detail="claude_api_error"))
            raise ReviewUnavailable("review_result_invalid", detail="claude_result_api_status")
        if type(message.num_turns) is not int or message.num_turns <= 0:
            raise ReviewUnavailable("review_result_invalid", detail="claude_result_turns")
        invalid = False
        try:
            observation = _review_usage_observation(message, controls["model"])
        except WebModelError:
            invalid = True
        if invalid:
            raise ReviewUnavailable("review_result_invalid", detail="claude_usage_shape")
        usage = ReviewUsage(input_tokens=observation["values"]["input_tokens"],
            output_tokens=observation["values"]["output_tokens"], image_tokens=None,
            cost_usd=_reported_cost(message.total_cost_usd))
        budget_stop = (message.subtype == "error_max_budget_usd" and message.is_error
                       and message.terminal_reason == "budget_exhausted")
        content_stop = (bool(wire.get("completion"))
                        and message.subtype == "error_max_structured_output_retries"
                        and message.is_error is True
                        and message.terminal_reason == "structured_output_retry_exhausted")
        if not budget_stop and not content_stop:
            if message.subtype != "success":
                raise ReviewUnavailable("review_result_invalid", detail=_fixed_detail(
                    message.subtype, _SUBTYPE_DETAILS, "claude_result_subtype"))
            if message.is_error:
                raise ReviewUnavailable("review_result_invalid", detail="claude_result_error")
            if message.errors:
                raise ReviewUnavailable("review_result_invalid", detail="claude_result_errors")
            if message.terminal_reason != "completed":
                raise ReviewUnavailable("review_result_invalid", detail=_fixed_detail(
                    message.terminal_reason, _TERMINAL_DETAILS, "claude_result_terminal_reason"))
        status = "completed"
        budget = controls.get("max_budget_usd")
        if budget_stop or (budget is not None and usage.cost_usd is not None and usage.cost_usd >= budget):
            status = "incomplete"
        elif usage.cost_usd is None:
            status = "failed"
        elif message.stop_reason == "refusal":
            status = "refused"
        elif message.stop_reason in ("max_tokens", "model_context_window_exceeded"):
            status = "incomplete"
        elif message.stop_reason not in ("end_turn", "tool_use"):
            raise ReviewUnavailable("review_result_invalid", detail=_fixed_detail(
                message.stop_reason, _STOP_DETAILS, "claude_result_stop_reason"))
        if message.result is not None:
            if type(message.result) is not str:
                raise ReviewUnavailable("review_result_invalid", detail="claude_result_text")
            if len(message.result.encode("utf-8")) > limit:
                raise ReviewUnavailable("review_result_limit", detail="claude_result_text_bytes")
        value = None
        if status == "completed" and content_stop:
            if (last_structured is None or (message.structured_output is not None
                    and _json(message.structured_output) != _json(last_structured))):
                raise ReviewUnavailable("review_result_invalid", detail="claude_structured_tool")
            value = last_structured
            status = "invalid"
        if status == "completed" and wire.get("completion"):
            if (last_structured is None or type(message.structured_output) is not dict
                    or _json(message.structured_output) != _json(last_structured)):
                raise ReviewUnavailable("review_result_invalid", detail="claude_structured_tool")
            value = message.structured_output
            if len(_json(value)) > limit:
                raise ReviewUnavailable("review_result_limit", detail="claude_output_bytes")
        elif status == "completed":
            invalid = False
            try:
                value = validate_output(message.structured_output, wire["response_schema"])
            except WebModelError:
                invalid = True
            if invalid:
                raise ReviewUnavailable("review_result_invalid", detail="claude_output_schema")
            if len(_json(value)) > limit:
                raise ReviewUnavailable("review_result_limit", detail="claude_output_bytes")
        return dict(value=value, observed_model=observed, status=status, refusal=status == "refused",
            provider_request_id=None, usage=usage.model_dump(), rate_limit=rate_limit,
            **({"content_failure": "claude_terminal_structured_output_retry_exhausted"}
               if status == "invalid" else {}))


def _check_notice_session(message, session):
    data = getattr(message, "data", None)
    if ((isinstance(data, dict) and "session_id" in data and data["session_id"] != session)
            or getattr(message, "session_id", None) not in (None, session)):
        raise ReviewUnavailable("review_result_invalid", detail="claude_notice_session")


async def _multimodal_output(*, binding, timeout_s, max_output_bytes, admission, transport, test_only,
                            control_admission=None):
    cleanup_started = asyncio.Event()
    stop_requested = asyncio.Event()
    cleanup_receipt = {}
    owner = asyncio.create_task(_run_owned(binding=binding, timeout_s=timeout_s,
        max_output_bytes=max_output_bytes, admission=admission, transport=transport, test_only=test_only,
        control_admission=control_admission, cleanup_started=cleanup_started, stop_requested=stop_requested,
        cleanup_receipt=cleanup_receipt))
    cancelled = False
    while not owner.done():
        try:
            await asyncio.shield(owner)
        except asyncio.CancelledError:
            if not stop_requested.is_set() and not cleanup_started.is_set():
                stop_requested.set()
                owner.cancel()
            cancelled = True
        except Exception:
            break
    if cancelled:
        if not owner.cancelled():
            owner.exception()
        error = asyncio.CancelledError()
        error.failure = cleanup_receipt.get("failure")
        raise error
    return owner.result()


async def _run_owned(*, binding, timeout_s, max_output_bytes, admission, transport, test_only,
                     control_admission, cleanup_started, stop_requested, cleanup_receipt):
    """Reviewed protocol behind default-deny, typed in-process control admission."""
    wire, controls = admission()
    control_args = {"admission": control_admission} if control_admission is not None else {}
    runtime.require_review_controls(controls, **control_args)
    if test_only and (transport is None or transport is SubprocessCLITransport):
        raise ReviewUnavailable("review_fake_client_required")
    deadline = asyncio.get_running_loop().time() + timeout_s
    directory = child = stream = None
    cancelled = False
    pending_failure = None
    failure_code = None
    secrets = ()
    notes = StreamNoteCollector()
    try:
        verified = facade.require_reviewed_claude_agent_runtime()
        def load():
            admission()
            record = binding.token_store.load(provider=binding.provider, auth_mode=binding.auth_mode,
                credential_id=binding.credential_id)
            admission(record=record)
            return record
        record = await facade._run_sync_preflight(load, deadline=deadline, label="Claude credential")
        secrets = (getattr(record, "access_token", None), getattr(record, "refresh_token", None),
                   (getattr(record, "metadata", None) or {}).get("id_token"))
        from src.sa.article_review_diagnostics import current_diagnostics
        from src.sa.article_review_transport_archive import add_capture_secrets

        add_capture_secrets(secrets)
        if current_diagnostics() is not None:
            current_diagnostics().add_secrets(secrets)
        notes.secrets = secrets
        expiry = getattr(record, "expires_at", None)
        if expiry:
            parsed = datetime.fromisoformat(expiry.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            if datetime.now(timezone.utc) >= parsed:
                raise ReviewUnavailable("review_transport_failed")
        wire, controls = admission(record=record)
        directory = tempfile.mkdtemp(prefix="ark_claude_review_")
        prompt, options = _prepare_call(wire=wire, controls=controls, token=record.access_token,
            config_dir=directory, runtime=verified, max_output_bytes=max_output_bytes,
            max_turns=control_admission.max_provider_turns if control_admission is not None else None)
        child = (transport or SubprocessCLITransport)(prompt=prompt, options=options)
        if test_only and isinstance(child, SubprocessCLITransport):
            raise ReviewUnavailable("review_fake_client_required")
        if isinstance(child, SubprocessCLITransport):
            child = _OwnedSubprocessTransport(child)
        admission()
        admission(record=record)
        runtime.require_review_controls(controls, **control_args)
        stream = _claude_query(prompt=prompt, options=options, transport=child)
        result = await _read_result(stream, wire=wire, controls=controls, limit=max_output_bytes,
                                    deadline=deadline, stop_requested=stop_requested, notes=notes)
        admission()
        admission(record=record)
        secrets = [getattr(record, name, None) for name in ("access_token", "refresh_token")]
        secrets.append((getattr(record, "metadata", None) or {}).get("id_token"))
        if len(_json(result)) > max_output_bytes + 4096:
            raise ReviewUnavailable("review_result_limit", detail="claude_envelope_bytes")
        if any(secret and secret in _json(result).decode("utf-8") for secret in secrets):
            raise ReviewUnavailable("review_result_invalid", detail="claude_envelope_secret")
    except asyncio.CancelledError:
        cancelled = True
    except asyncio.TimeoutError as exc:
        pending_failure = classify_failure(exc, secrets=secrets)
        failure_code = "review_timeout"
    except facade.SubscriptionStructuredOutputError as exc:
        pending_failure = classify_failure(exc, secrets=secrets)
        failure_code = "review_timeout"
    except ReviewUnavailable as exc:
        pending_failure = classify_failure(exc, secrets=secrets)
        allowed = {"review_sdk_incompatible", "review_controls_unsupported", "review_pairing_changed", "review_live_admission_required",
            "review_fake_client_required", "review_timeout", "review_result_invalid", "review_result_limit",
            "review_cleanup_failed"}
        failure_code = str(exc) if str(exc) in allowed else "review_transport_failed"
    except Exception as exc:
        pending_failure = classify_failure(exc, secrets=secrets)
        failure_code = "review_transport_failed"
    cleanup_started.set()
    steps = await _cleanup_owned(stream=stream, child=child, directory=directory)
    # Task cancellation can discard exception attributes while shield joins it.
    cleanup_receipt["failure"] = (
        ReviewFailure(kind="cleanup", cleanup_failed=True, cleanup_steps=steps)
        if steps else pending_failure
        if pending_failure is not None and pending_failure.cleanup_failed
        else ReviewFailure(kind="transport", cleanup_confirmed=True))
    if cancelled:
        error = asyncio.CancelledError()
        error.failure = cleanup_receipt["failure"]
        raise error
    if steps:
        pending_failure = (pending_failure or ReviewFailure(kind="cleanup")).model_copy(
            update={"cleanup_failed": True, "cleanup_confirmed": None, "cleanup_steps": steps})
        failure_code = "review_cleanup_failed"
    elif pending_failure is not None and not pending_failure.cleanup_failed:
        pending_failure = pending_failure.model_copy(update={"cleanup_confirmed": True})
    # Raising outside the handlers avoids retaining raw SDK/provider exceptions
    # in __context__; `from None` alone only hides, rather than removes, them.
    if failure_code is not None:
        raise ReviewUnavailable(failure_code, failure=notes.attach(pending_failure))
    return result


class ClaudeReviewTransport:
    def __init__(self, *, transport: Callable | None = None, test_only: bool = False):
        if test_only and (transport is None or transport is SubprocessCLITransport):
            raise ReviewUnavailable("review_fake_client_required")
        self._transport, self._test_only = transport, test_only

    async def run(self, *, route: ReviewRoute, request: dict) -> ModelResult:
        secrets = ()
        envelope = None
        phase = "local_admission"
        try:
            pair = route.provenance
            require_review_sdk(pair)
            if (pair.adapter, pair.adapter_version, pair.provider, pair.auth_mode, pair.sdk_package
                    ) != ("claude", ADAPTER_VERSIONS["claude"], "anthropic", "claude_code_oauth", "claude-agent-sdk"):
                raise ReviewUnavailable("review_pairing_changed")

            def admission():
                wire = review_wire_payload(route, request=request, test_only=self._test_only)
                controls = review_transport_controls(route, request=request, test_only=self._test_only,
                    supported_parameters=runtime.REVIEW_SUPPORTED_PARAMETERS)
                return route, wire, controls

            _, wire, controls = admission()

            def transport_admission():
                admitted_route, admitted_wire, admitted_controls = admission()
                retained = {key: admitted_wire[key] for key in ("system", "content", "response_schema")}
                if "completion" in admitted_wire:
                    retained["completion"] = admitted_wire["completion"]
                return admitted_route, retained, admitted_controls

            secrets = _selected_secrets(route)
            phase = "transport"
            from src.sa.article_review_delivery import wire_output_limit
            limit = wire_output_limit(request["stage"], request["bounds"]["max_serialized_bytes"])
            envelope = await facade.run_subscription_multimodal_output_async(task=TASK, binding=route.binding,
                model=controls["model"], system=wire["system"], content=tuple(wire["content"]),
                schema=wire["response_schema"], effort=controls["effort"], timeout_s=route.timeout_s,
                max_output_tokens=controls["max_output_tokens"], max_output_bytes=limit,
                max_budget_usd=controls.get("max_budget_usd"),
                admission=transport_admission, transport=self._transport, test_only=self._test_only,
                **({"completion": wire["completion"]} if "completion" in wire else {}))
            phase = "response_structure"
            _require_model(envelope["observed_model"], controls["model"])
            raw = None
            if envelope["value"] is not None and not wire.get("completion"):
                from src.sa.article_review_delivery import decode_result

                raw = decode_result(envelope["value"], wire=wire, stage=request["stage"], limit=limit)
            if wire.get("completion") and envelope["status"] == "invalid":
                result = ModelResult(schema_version=1, raw_json=None, provenance=pair,
                    usage=ReviewUsage.model_validate(envelope["usage"]), status="invalid", refusal=False,
                    visible_output=_json(envelope["value"]).decode("utf-8"),
                    failure=ReviewFailure(kind="response_validation", detail=envelope["content_failure"]),
                    provider_request_id=envelope["provider_request_id"], rate_limit=envelope.get("rate_limit"),
                    stream_notes=envelope.get("stream_notes"))
            elif wire.get("completion") and envelope["status"] == "completed":
                from src.sa.article_review_completion import terminal_delivery
                from src.sa.article_review_delivery import decode_result

                result = terminal_delivery(wire=wire, stage=request["stage"], limit=limit,
                    visible=_json(envelope["value"]).decode("utf-8"),
                    decode=lambda: decode_result(envelope["value"], wire=wire, stage=request["stage"], limit=limit),
                    provenance=pair, usage=ReviewUsage.model_validate(envelope["usage"]),
                    provider_request_id=envelope["provider_request_id"], rate_limit=envelope.get("rate_limit"),
                    stream_notes=envelope.get("stream_notes"))
            else:
                result = ModelResult(schema_version=1, raw_json=raw, provenance=pair,
                    usage=ReviewUsage.model_validate(envelope["usage"]), status=envelope["status"],
                    refusal=envelope["refusal"], provider_request_id=envelope["provider_request_id"],
                    rate_limit=envelope.get("rate_limit"), stream_notes=envelope.get("stream_notes"))
            if any(secret in result.model_dump_json() for secret in (*secrets, *_selected_secrets(route))):
                raise ReviewUnavailable("review_result_invalid", detail="claude_final_secret")
            return result
        except asyncio.CancelledError:
            raise
        except WebModelError:
            failure_code = "review_result_invalid"
            failure = ReviewFailure(kind="response_validation", detail="claude_final_schema")
        except ValidationError:
            failure_code = "review_result_invalid"
            failure = ReviewFailure(kind="response_validation", detail="claude_final_model")
        except ReviewUnavailable as exc:
            allowed = {"review_sdk_incompatible", "review_controls_unsupported", "review_pairing_changed", "review_live_admission_required",
                "review_fake_client_required", "review_timeout", "review_result_invalid", "review_result_limit",
                "review_cleanup_failed"}
            failure_code = str(exc) if str(exc) in allowed else "review_transport_failed"
            failure = classify_failure(exc, phase=phase, secrets=secrets)
        except Exception as exc:
            failure_code = "review_transport_failed"
            failure = classify_failure(exc, phase=phase, secrets=secrets)
        if type(envelope) is dict and envelope.get("stream_notes"):
            failure = safe_failure({**failure.model_dump(exclude_none=True),
                "stream_notes": envelope["stream_notes"]}, secrets=secrets) or failure
        raise ReviewUnavailable(failure_code, failure=failure)
