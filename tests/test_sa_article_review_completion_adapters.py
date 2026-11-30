"""Real SDK model/stream shapes; synthetic client boundaries only."""

import asyncio
import json

import pytest

from src.sa.article_review_completion import CompletionPolicy, initial_request
from tests.test_sa_article_review_route import private_config
from tests import test_sa_article_review_anthropic_api as anthropic
from tests import test_sa_article_review_chatgpt as chatgpt
from tests import test_sa_article_review_claude as claude
from tests.test_sa_article_review_claude import prepared_only
from tests.test_sa_article_review_chatgpt import synthetic_only


@pytest.mark.parametrize("stage", ["dossier", "comparison"])
def test_anthropic_complete_tool_answer_retains_invalid_content(tmp_path, stage):
    route, req, _ = anthropic.case(tmp_path, stage)
    req = initial_request(req, CompletionPolicy())
    fake = anthropic.FakeClient(anthropic.response({"bad": "synthetic"}))
    result = anthropic.invoke(route, req, fake)
    assert result.status == "invalid"
    assert json.loads(result.visible_output) == {"bad": "synthetic"}
    assert result.usage.input_tokens == 123 and result.usage.output_tokens == 45
    assert fake.closed == len(fake.calls) == 1


@pytest.mark.parametrize("text", ['{"bad":', '{"bad":true}'])
def test_chatgpt_completed_stream_retains_invalid_answer(tmp_path, synthetic_only, text):
    route, req, _, fake, _ = chatgpt.case(tmp_path)
    req = initial_request(req, CompletionPolicy())
    fake.reply.output[0].content[0].text = text
    result = chatgpt.invoke(route, req, fake)
    assert result.status == "invalid" and result.visible_output == text
    assert result.usage.input_tokens == 123
    assert fake.closed == len(fake.calls) == 1 and fake.stream_closed


def test_claude_checked_terminal_retains_invalid_structured_answer(tmp_path, monkeypatch, prepared_only):
    route, req, _ = claude.case(tmp_path)
    req = initial_request(req, CompletionPolicy())
    fake = claude.Fake(claude.reply({"bad": "synthetic"}))
    monkeypatch.setattr(claude.api(), "_claude_query", fake.query)
    result = asyncio.run(claude.api().ClaudeReviewTransport(transport=fake, test_only=True).run(
        route=route, request=claude.admitted(route, req)))
    assert result.status == "invalid"
    assert json.loads(result.visible_output) == {"bad": "synthetic"}
    assert result.usage.input_tokens == 123 and result.usage.cost_usd == 7.5
    assert fake.closed == len(fake.calls) == 1


def exhausted_messages():
    messages = claude.reply({"bad": "synthetic"})
    result = messages[-1]
    result.subtype = "error_max_structured_output_retries"
    result.is_error = True
    result.terminal_reason = "structured_output_retry_exhausted"
    result.structured_output = None
    return messages


def invoke_claude(tmp_path, monkeypatch, messages, *, enabled=True):
    route, req, _ = claude.case(tmp_path)
    if enabled:
        req = initial_request(req, CompletionPolicy())
    fake = claude.Fake(messages)
    monkeypatch.setattr(claude.api(), "_claude_query", fake.query)
    return asyncio.run(claude.api().ClaudeReviewTransport(transport=fake, test_only=True).run(
        route=route, request=claude.admitted(route, req)))


def test_claude_exhausted_schema_keeps_checked_tool_answer(tmp_path, monkeypatch, prepared_only):
    result = invoke_claude(tmp_path, monkeypatch, exhausted_messages())
    assert result.status == "invalid"
    assert result.failure.detail == "claude_terminal_structured_output_retry_exhausted"
    assert json.loads(result.visible_output) == {"bad": "synthetic"}
    assert result.usage.input_tokens == 123 and result.usage.cost_usd == 7.5


@pytest.mark.parametrize("defect", ["no_tool", "model", "api_error", "conflicting_output", "wrong_terminal"])
def test_claude_exhausted_does_not_hide_protocol_failures(tmp_path, monkeypatch, prepared_only, defect):
    from src.sa.article_review_route import ReviewUnavailable

    messages = exhausted_messages()
    if defect == "no_tool":
        messages.pop(1)
    elif defect == "model":
        messages[1].model = "claude-haiku-5-5"
    elif defect == "api_error":
        messages[-1].api_error_status = 429
    elif defect == "conflicting_output":
        messages[-1].structured_output = {"other": "value"}
    else:
        messages[-1].terminal_reason = "max_turns"
    with pytest.raises(ReviewUnavailable):
        invoke_claude(tmp_path, monkeypatch, messages)


def test_claude_exhausted_with_output_truncation_is_not_repairable(tmp_path, monkeypatch, prepared_only):
    from src.sa.article_review_completion import completion_feedback

    messages = exhausted_messages()
    messages[-1].stop_reason = "max_tokens"
    result = invoke_claude(tmp_path, monkeypatch, messages)
    assert result.status == "incomplete" and completion_feedback(result) is None


def test_claude_exhausted_legacy_remains_fail_closed(tmp_path, monkeypatch, prepared_only):
    from src.sa.article_review_route import ReviewUnavailable

    with pytest.raises(ReviewUnavailable):
        invoke_claude(tmp_path, monkeypatch, exhausted_messages(), enabled=False)
