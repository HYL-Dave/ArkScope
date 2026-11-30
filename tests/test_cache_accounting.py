"""Offline cache accounting with real SDK usage objects and observed counters."""

from types import SimpleNamespace

from agents.usage import Usage as AgentsUsage
from anthropic.types import Usage as AnthropicUsage
from openai.types.responses.response_usage import InputTokensDetails
import pytest

from src.agents.shared.context_manager import ContextManager
from src.agents.shared.token_tracker import TokenTracker
from src.auth_drivers.chatgpt_oauth_driver import _accumulate_token_usage


def _openai_result(*usages):
    return SimpleNamespace(raw_responses=[
        SimpleNamespace(usage=usage, model="test-model") for usage in usages
    ])


def test_real_agents_usage_preserves_cache_partitions_without_double_counting():
    tracker = TokenTracker()
    tracker.record_openai_result(_openai_result(
        AgentsUsage(
            requests=1, input_tokens=12000, output_tokens=50, total_tokens=12050,
            input_tokens_details=InputTokensDetails(
                cached_tokens=4000, cache_write_tokens=7000,
            ),
        ),
        AgentsUsage(
            requests=1, input_tokens=9000, output_tokens=25, total_tokens=9025,
            input_tokens_details=InputTokensDetails(
                cached_tokens=8000, cache_write_tokens=0,
            ),
        ),
    ))

    assert [(t.cache_read_tokens, t.cache_creation_tokens) for t in tracker.turns] == [
        (4000, 7000), (8000, 0),
    ]
    assert tracker.summary() == {
        "total_input_tokens": 21000, "total_output_tokens": 75,
        "total_tokens": 21075, "turn_count": 2, "last_input_tokens": 9000,
        "cache_read_tokens": 12000, "cache_creation_tokens": 7000,
        "compaction_count": 0,
    }


def test_tracker_prefers_responses_details_even_when_reported_zero():
    tracker = TokenTracker()
    turn, = tracker.record_openai_result(_openai_result(SimpleNamespace(
        input_tokens=12000, output_tokens=50,
        input_tokens_details=InputTokensDetails(cached_tokens=0, cache_write_tokens=0),
        prompt_tokens_details=SimpleNamespace(cached_tokens=4000, cache_write_tokens=7000),
    )))
    assert (turn.cache_read_tokens, turn.cache_creation_tokens) == (0, 0)
    assert turn.input_tokens == 12000


@pytest.mark.parametrize("details", [None, SimpleNamespace()])
def test_tracker_unreported_cache_counters_remain_unknown(details):
    tracker = TokenTracker()
    turn, = tracker.record_openai_result(_openai_result(SimpleNamespace(
        input_tokens=12000, output_tokens=50, input_tokens_details=details,
    )))
    assert turn.cache_read_tokens is None
    assert turn.cache_creation_tokens is None
    assert "cache_read_tokens" not in tracker.summary()
    assert "cache_creation_tokens" not in tracker.summary()


def test_tracker_legacy_details_do_not_invent_cache_writes():
    tracker = TokenTracker()
    turn, = tracker.record_openai_result(_openai_result(SimpleNamespace(
        input_tokens=12000, output_tokens=50, input_tokens_details=None,
        prompt_tokens_details=SimpleNamespace(cached_tokens=4000),
    )))
    assert turn.cache_read_tokens == 4000
    assert turn.cache_creation_tokens is None
    assert tracker.summary()["cache_read_tokens"] == 4000
    assert "cache_creation_tokens" not in tracker.summary()


def test_tracker_does_not_present_partial_cache_sum_as_complete():
    tracker = TokenTracker()
    tracker.record_openai_result(_openai_result(
        SimpleNamespace(
            input_tokens=12000, output_tokens=50,
            input_tokens_details=SimpleNamespace(cached_tokens=4000, cache_write_tokens=7000),
        ),
        SimpleNamespace(
            input_tokens=9000, output_tokens=25,
            input_tokens_details=SimpleNamespace(cached_tokens=8000),
        ),
    ))
    assert tracker.summary()["cache_read_tokens"] == 12000
    assert "cache_creation_tokens" not in tracker.summary()
    assert tracker.turns[0].cache_creation_tokens == 7000
    assert tracker.turns[1].cache_creation_tokens is None


def test_anthropic_full_input_counts_cache_partitions_once():
    tracker = TokenTracker()
    turn = tracker.record_anthropic(SimpleNamespace(
        model="test-model",
        usage=AnthropicUsage(
            input_tokens=1000, output_tokens=50,
            cache_creation_input_tokens=4000, cache_read_input_tokens=7000,
            cache_creation={"ephemeral_5m_input_tokens": 3000, "ephemeral_1h_input_tokens": 1000},
            server_tool_use={"web_search_requests": 2, "web_fetch_requests": 0},
        ),
    ))
    assert turn.input_tokens == 12000
    assert turn.total_tokens == 12050
    assert (turn.cache_creation_tokens, turn.cache_read_tokens) == (4000, 7000)
    assert tracker.summary() == {
        "total_input_tokens": 12000, "total_output_tokens": 50,
        "total_tokens": 12050, "turn_count": 1, "last_input_tokens": 12000,
        "cache_creation_tokens": 4000, "cache_read_tokens": 7000, "web_search_requests": 2,
        "compaction_count": 0,
    }


def test_anthropic_cache_input_reaches_context_compaction_check():
    tracker = TokenTracker()
    tracker.record("anthropic", "claude-opus-5-5", 1000, 50)
    tracker.record_anthropic(SimpleNamespace(
        model="claude-opus-5-5",
        usage=AnthropicUsage(
            input_tokens=1000, output_tokens=50,
            cache_creation_input_tokens=100000, cache_read_input_tokens=300000,
        ),
    ))
    context = ContextManager(model="claude-opus-5-5", threshold_ratio=0.4, keep_recent_turns=1)
    assert tracker.last_input_tokens == 401000
    assert context.should_compact(tracker) is True


@pytest.mark.parametrize("count", [None, 0])
def test_anthropic_cache_unknown_is_distinct_from_reported_zero(count):
    tracker = TokenTracker()
    turn = tracker.record_anthropic(SimpleNamespace(
        model="test-model",
        usage=AnthropicUsage(
            input_tokens=1000, output_tokens=50,
            cache_creation_input_tokens=count, cache_read_input_tokens=count,
        ),
    ))
    assert turn.cache_creation_tokens == count
    assert turn.cache_read_tokens == count
    assert turn.input_tokens == 1000


@pytest.mark.parametrize("details_type", [dict, InputTokensDetails])
def test_chatgpt_accumulates_responses_cache_writes_once(details_type):
    total = {}
    first = {
        "input_tokens": 12000, "output_tokens": 50, "total_tokens": 12050,
        "input_tokens_details": details_type(cached_tokens=4000, cache_write_tokens=7000),
        "cache_creation_input_tokens": 7000,
    }
    _accumulate_token_usage(total, first)
    _accumulate_token_usage(total, {
        "input_tokens": 9000, "output_tokens": 25, "total_tokens": 9025,
        "input_tokens_details": details_type(cached_tokens=8000, cache_write_tokens=500),
    })
    assert total == {
        "input_tokens": 21000, "output_tokens": 75, "total_tokens": 21075,
        "cache_read_tokens": 12000, "cache_creation_tokens": 7500,
    }
    assert first["input_tokens"] == 12000
    assert first["input_tokens_details"] == details_type(cached_tokens=4000, cache_write_tokens=7000)


def test_chatgpt_responses_cache_zero_does_not_fall_back_to_legacy_counts():
    total = {}
    _accumulate_token_usage(total, {
        "input_tokens": 12000, "output_tokens": 50,
        "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0},
        "prompt_tokens_details": {"cached_tokens": 4000},
        "cached_tokens": 4000, "cache_creation_input_tokens": 7000,
    })
    assert total["cache_read_tokens"] == 0
    assert total["cache_creation_tokens"] == 0
    assert total["total_tokens"] == 12050


@pytest.mark.parametrize("details", [None, {}, {"cached_tokens": None, "cache_write_tokens": None}])
def test_chatgpt_missing_cache_counts_are_not_fabricated_zero(details):
    total = {}
    _accumulate_token_usage(total, {
        "input_tokens": 12000, "output_tokens": 50, "input_tokens_details": details,
    })
    assert total == {"input_tokens": 12000, "output_tokens": 50, "total_tokens": 12050}


@pytest.mark.parametrize("count", [0, 7000])
def test_chatgpt_retains_legacy_creation_when_responses_write_is_unreported(count):
    total = {}
    _accumulate_token_usage(total, {
        "input_tokens": 12000, "output_tokens": 50,
        "input_tokens_details": {"cached_tokens": 4000},
        "cache_creation_input_tokens": count,
    })
    assert total["cache_creation_tokens"] == count
    assert total["cache_read_tokens"] == 4000
    assert total["input_tokens"] == 12000
