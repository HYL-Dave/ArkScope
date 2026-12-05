from types import SimpleNamespace

import pytest

from src.auth_drivers.structured_model_result import WebModelError


MODEL_COUNTS = {
    "inputTokens": 29706, "outputTokens": 3228,
    "cacheCreationInputTokens": 3976, "cacheReadInputTokens": 3354,
    "webSearchRequests": 2,
}


def test_sonnet_live_counter_shape_replays_through_actual_sdk_parser_without_dispatch():
    from claude_agent_sdk._internal.message_parser import parse_message
    from src.auth_drivers.structured_model_usage import claude_usage_observation

    # Historical provenance is parsed, not admitted as a new execution.
    recorded = "claude-sonnet-5-5"
    message = parse_message({
        "type": "result", "subtype": "success", "duration_ms": 1, "duration_api_ms": 1,
        "is_error": False, "num_turns": 4, "session_id": "historical-counter-shape",
        "usage": {"input_tokens": 4, "output_tokens": 1036},
        "modelUsage": {"claude-sonnet-5-5": {**MODEL_COUNTS, "costUSD": 0.123}},
    })
    assert set(message.model_usage) == {recorded}
    observation = claude_usage_observation(message, recorded)
    assert observation["basis"] == "claude_model_usage"
    assert observation["values"]["input_tokens"] == 29706
    assert observation["values"]["output_tokens"] == 3228
    assert observation["main_loop"]["input_tokens"] == 4
    assert observation["values"]["cache_creation_input_tokens"] == 3976
    assert observation["values"]["cache_read_input_tokens"] == 3354
    assert observation["values"]["web_search_requests"] == 2
    assert "costUSD" not in str(observation)


def test_model_rows_sum_only_equal_scopes_and_missing_row_is_not_zero():
    from src.auth_drivers.structured_model_usage import claude_usage_observation

    message = SimpleNamespace(usage={"input_tokens": 999, "output_tokens": 888}, model_usage={
        "claude-opus-5-5": {"inputTokens": 10, "outputTokens": 20},
        "CLAUDE-OPUS-5-5": {"inputTokens": 5},
    })
    result = claude_usage_observation(message, "claude-opus-5-5")
    assert result["values"]["input_tokens"] == 15 and result["values"]["output_tokens"] is None
    message.model_usage["CLAUDE-OPUS-5-5"]["inputTokens"] = 2**53 - 1
    with pytest.raises(WebModelError, match="^model_usage_invalid$"):
        claude_usage_observation(message, "claude-opus-5-5")


@pytest.mark.parametrize("main_loop", [False, [], 0, {"input_tokens": "4"}, {"output_tokens": -1}])
def test_present_malformed_main_loop_is_not_silently_dropped(main_loop):
    from src.auth_drivers.structured_model_usage import claude_usage_observation

    with pytest.raises(WebModelError, match="^model_usage_invalid$"):
        claude_usage_observation(SimpleNamespace(usage=main_loop, model_usage={"claude-opus-5-5": MODEL_COUNTS}), "claude-opus-5-5")
