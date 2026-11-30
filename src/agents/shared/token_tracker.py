"""
Token usage tracker for agent sessions.

Tracks per-turn and cumulative token usage across OpenAI and Anthropic API calls.
This is Phase 1 of the agent evolution roadmap — prerequisite for context management.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class TurnUsage:
    """Token usage for a single API call."""

    turn: int
    provider: str  # "openai" or "anthropic"
    model: str
    input_tokens: int
    output_tokens: int
    cache_creation_tokens: Optional[int] = 0
    cache_read_tokens: Optional[int] = 0
    web_search_requests: int = 0
    timestamp: float = field(default_factory=time.time)
    context_input_tokens: Optional[int] = None
    compaction_count: int = 0

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


class TokenTracker:
    """
    Cumulative token usage tracker for an agent session.

    Usage:
        tracker = TokenTracker()

        # Anthropic — record after each messages.create() call
        response = client.messages.create(...)
        tracker.record_anthropic(response, model="claude-opus-5-5")

        # OpenAI — record after Runner.run() completes
        result = await Runner.run(agent, ...)
        tracker.record_openai_result(result, model="gpt-6-astra")

        # Inspect
        print(tracker.total_input_tokens)
        print(tracker.summary())
    """

    def __init__(self) -> None:
        self._turns: List[TurnUsage] = []

    # ── Recording ──────────────────────────────────────────────

    def record(
        self,
        provider: str,
        model: str,
        input_tokens: int,
        output_tokens: int,
        cache_creation_tokens: Optional[int] = 0,
        cache_read_tokens: Optional[int] = 0,
        web_search_requests: int = 0,
        context_input_tokens: Optional[int] = None,
        compaction_count: int = 0,
    ) -> TurnUsage:
        """Record token usage for one API call."""
        usage = TurnUsage(
            turn=len(self._turns) + 1,
            provider=provider,
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_creation_tokens=cache_creation_tokens,
            cache_read_tokens=cache_read_tokens,
            web_search_requests=web_search_requests,
            context_input_tokens=context_input_tokens,
            compaction_count=compaction_count,
        )
        self._turns.append(usage)
        return usage

    def record_anthropic(self, response: Any, model: str = "") -> Optional[TurnUsage]:
        """
        Record usage from an Anthropic messages.create() response.

        The response object has .usage with .input_tokens, .output_tokens,
        cache fields, and server_tool_use for web search tracking.
        """
        usage = getattr(response, "usage", None)
        if usage is None:
            return None
        # Extract web search usage from server_tool_use
        server_use = getattr(usage, "server_tool_use", None)
        web_requests = getattr(server_use, "web_search_requests", 0) if server_use else 0
        # Top-level usage includes message iterations, but excludes compaction.
        compactions = [
            item for item in (getattr(usage, "iterations", None) or ())
            if getattr(item, "type", None) == "compaction"
        ]

        def billable(field: str, *, preserve_unknown: bool = False) -> Optional[int]:
            values = [getattr(item, field, None) for item in (usage, *compactions)]
            if preserve_unknown and any(value is None for value in values):
                return None
            return sum(value or 0 for value in values)

        # App input totals include cache reads/writes; current context excludes compaction.
        input_fields = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")

        return self.record(
            provider="anthropic",
            model=model or getattr(response, "model", "unknown"),
            input_tokens=sum(billable(field) for field in input_fields),
            output_tokens=billable("output_tokens"),
            cache_creation_tokens=billable("cache_creation_input_tokens", preserve_unknown=True),
            cache_read_tokens=billable("cache_read_input_tokens", preserve_unknown=True),
            web_search_requests=web_requests or 0,
            context_input_tokens=sum(getattr(usage, field, 0) or 0 for field in input_fields),
            compaction_count=len(compactions),
        )

    def record_openai_result(self, result: Any, model: str = "") -> List[TurnUsage]:
        """
        Record usage from an OpenAI Agents SDK RunResult.

        Extracts usage from result.raw_responses, each of which may have .usage.
        """
        recorded = []
        raw_responses = getattr(result, "raw_responses", None)
        if not raw_responses:
            return recorded

        for resp in raw_responses:
            usage = getattr(resp, "usage", None)
            if usage is None:
                continue
            # Agents SDK uses Responses details; input already includes cache tokens.
            details = getattr(usage, "input_tokens_details", None)
            if details is None:
                details = getattr(usage, "prompt_tokens_details", None)
            turn = self.record(
                provider="openai",
                model=model or getattr(resp, "model", "unknown"),
                input_tokens=getattr(usage, "input_tokens", 0)
                or getattr(usage, "prompt_tokens", 0),
                output_tokens=getattr(usage, "output_tokens", 0)
                or getattr(usage, "completion_tokens", 0),
                cache_creation_tokens=getattr(details, "cache_write_tokens", None),
                cache_read_tokens=getattr(details, "cached_tokens", None),
            )
            recorded.append(turn)
        return recorded

    # ── Aggregated properties ──────────────────────────────────

    @property
    def total_input_tokens(self) -> int:
        return sum(t.input_tokens for t in self._turns)

    @property
    def total_output_tokens(self) -> int:
        return sum(t.output_tokens for t in self._turns)

    @property
    def total_tokens(self) -> int:
        return self.total_input_tokens + self.total_output_tokens

    @property
    def turn_count(self) -> int:
        return len(self._turns)

    @property
    def turns(self) -> List[TurnUsage]:
        return list(self._turns)

    @property
    def last_input_tokens(self) -> int:
        """Input tokens of the most recent turn (indicates current context size)."""
        if not self._turns:
            return 0
        last = self._turns[-1]
        return last.input_tokens if last.context_input_tokens is None else last.context_input_tokens

    # ── Summary ────────────────────────────────────────────────

    def summary(self) -> Dict[str, Any]:
        """Return a summary dict suitable for inclusion in agent response."""
        s = {
            "total_input_tokens": self.total_input_tokens,
            "total_output_tokens": self.total_output_tokens,
            "total_tokens": self.total_tokens,
            "turn_count": self.turn_count,
            "last_input_tokens": self.last_input_tokens,
            "compaction_count": sum(t.compaction_count for t in self._turns),
        }
        # Do not turn an unreported counter into zero or a partial aggregate.
        cache_counts = {
            "cache_creation_tokens": [t.cache_creation_tokens for t in self._turns],
            "cache_read_tokens": [t.cache_read_tokens for t in self._turns],
        }
        if any(count for counts in cache_counts.values() for count in counts):
            for key, counts in cache_counts.items():
                if all(count is not None for count in counts):
                    s[key] = sum(counts)
        # Include web search stats only when present
        ws = sum(t.web_search_requests for t in self._turns)
        if ws:
            s["web_search_requests"] = ws
        return s

    def __repr__(self) -> str:
        return (
            f"TokenTracker(turns={self.turn_count}, "
            f"total={self.total_tokens:,})"
        )
