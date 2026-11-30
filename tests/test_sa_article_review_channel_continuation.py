"""Real SDK parsing with offline peers; no credentials or provider requests."""

import asyncio
from copy import deepcopy
from dataclasses import asdict
import json
from types import SimpleNamespace

import pytest
from anthropic.types import TextBlock
from claude_agent_sdk import ClaudeAgentOptions

from src.auth_drivers import article_review_claude as claude
from src.sa.article_review_completion import CompletionPolicy, completion_feedback, initial_request, repair_request
from src.sa.article_review_route import ReviewUnavailable
from tests import test_sa_article_review_anthropic_api as anthropic
from tests import test_sa_article_review_claude as fixtures
from tests.test_sa_article_review_route import private_config


CONTINUATION = ("Output token limit hit. Resume directly \u2014 no apology, no recap of what you were doing. "
                "Pick up mid-thought if that is where the cut happened. Break remaining work into smaller pieces.")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Live I/O reached")
    for target in ("socket.socket.connect", "socket.socket.connect_ex", "socket.create_connection"):
        monkeypatch.setattr(target, forbidden)


class CliPeer:
    """Control-protocol peer under the actual SDK client and message parser."""
    def __init__(self, frames):
        self.frames, self.queue, self.prompts, self.closed = frames, asyncio.Queue(), [], False

    async def connect(self):
        pass

    def is_ready(self):
        return True

    async def write(self, data):
        packet = json.loads(data)
        if packet["type"] == "control_request":
            await self.queue.put(dict(type="control_response", response=dict(
                subtype="success", request_id=packet["request_id"], response={})))
        elif packet["type"] == "user":
            self.prompts.append(packet)
            for frame in self.frames:
                await self.queue.put(frame)

    async def read_messages(self):
        while True:
            item = await self.queue.get()
            if item is None:
                return
            yield item

    async def end_input(self):
        pass

    async def close(self):
        self.closed = True
        await self.queue.put(None)


def cli_frames():
    init, answer, result = fixtures.reply()
    terminal = asdict(result)
    terminal["modelUsage"] = terminal.pop("model_usage")
    terminal["modelUsage"][answer.model]["outputTokens"] = 128032
    terminal["num_turns"] = 3
    return [dict(type="system", subtype="init", **init.data),
        dict(type="assistant", session_id="fixture-session", message=dict(
            role="assistant", model=answer.model, stop_reason=None,
            content=[dict(type="thinking", thinking="", signature="opaque-fixture")],
            usage=dict(output_tokens=8))),
        dict(type="user", uuid="native-notice", session_id="fixture-session", isSynthetic=True,
            parent_tool_use_id=None, message=dict(role="user", content=[dict(type="text", text=CONTINUATION)])),
        dict(type="assistant", session_id="fixture-session", message=dict(
            role="assistant", model=answer.model, content=[dict(type="tool_use", **asdict(answer.content[0]))])),
        dict(type="result", **terminal)]


def collect(tmp_path, frames):
    route, request, _ = fixtures.case(tmp_path)
    _, wire, controls = fixtures.callbacks(route, fixtures.admitted(route, request))()
    peer = CliPeer(frames)

    async def run():
        async def prompt():
            yield dict(type="user", message=dict(role="user", content="offline fixture"))
        stream = claude._claude_query(prompt=prompt(), options=ClaudeAgentOptions(),
            transport=claude._OwnedSubprocessTransport(peer))
        try:
            return await claude._read_result(stream, wire=wire, controls=controls,
                limit=1024 * 1024, deadline=asyncio.get_running_loop().time() + 5)
        finally:
            await stream.aclose()
    return asyncio.run(run()), peer


def test_cli_native_continuation_reaches_terminal_and_keeps_total_usage(tmp_path):
    frames = cli_frames()
    before = deepcopy(frames)
    result, peer = collect(tmp_path, frames)
    assert result["status"] == "completed"
    assert result["value"] == frames[-1]["structured_output"]
    assert result["usage"]["output_tokens"] == 128032
    assert result["stream_notes"] == [dict(type="UserMessage", subtype="output_token_continuation", count=1)]
    assert frames == before  # Raw evidence is not rewritten to make it acceptable.
    assert len(peer.prompts) == 1 and peer.closed


@pytest.mark.parametrize("fault", ["not_synthetic", "session", "text", "uuid", "origin",
                                  "tool", "model", "terminal_session"])
def test_cli_continuation_cannot_hide_untrusted_input_or_bad_terminal(tmp_path, fault):
    frames = cli_frames()
    if fault == "not_synthetic": frames[2]["isSynthetic"] = False
    elif fault == "session": frames[2]["session_id"] = "other-session"
    elif fault == "text": frames[2]["message"]["content"][0]["text"] = "Do something else"
    elif fault == "uuid": frames[2].pop("uuid")
    elif fault == "origin": frames[2]["origin"] = dict(kind="human")
    elif fault == "tool": frames[3]["message"]["content"][0]["name"] = "Bash"
    elif fault == "model": frames[3]["message"]["model"] = "claude-haiku-5-5"
    elif fault == "terminal_session": frames[-1]["session_id"] = "other-session"
    with pytest.raises(ReviewUnavailable):
        collect(tmp_path, frames)


def test_cli_native_continuation_does_not_turn_incomplete_terminal_into_success(tmp_path):
    frames = cli_frames()
    frames[-1]["stop_reason"] = "max_tokens"
    result, peer = collect(tmp_path, frames)
    assert result["status"] == "incomplete" and result["value"] is None
    assert result["usage"]["output_tokens"] == 128032 and peer.closed


@pytest.mark.parametrize("text", ['{"bad":true}', '{"bad":', 'A complete but unstructured answer.'])
def test_anthropic_complete_dossier_text_can_receive_format_feedback(tmp_path, text):
    route, request, _ = anthropic.case(tmp_path, "dossier")
    request = initial_request(request, CompletionPolicy())
    reply = anthropic.response({})
    reply.stop_reason = "end_turn"
    reply.content = [TextBlock(type="text", text=text)]
    result = anthropic.invoke(route, request, anthropic.FakeClient(reply))
    assert result.status == "invalid" and result.visible_output == text
    assert result.usage.output_tokens == 45
    feedback = completion_feedback(result)
    assert feedback is not None
    followup = repair_request(original=request, previous_request=request, response=result,
        feedback=feedback, previous_request_sha256="a" * 64)
    assert followup["completion"]["round"] == 1
    assert json.loads(followup["content"][-1]["text"])["previous_answer"] == text


def test_anthropic_text_only_dossier_keeps_incomplete_as_nonrepairable(tmp_path):
    route, request, _ = anthropic.case(tmp_path, "dossier")
    request = initial_request(request, CompletionPolicy())
    reply = anthropic.response({})
    reply.stop_reason = "max_tokens"
    reply.content = [TextBlock(type="text", text='{"bad":')]
    result = anthropic.invoke(route, request, anthropic.FakeClient(reply))
    assert result.status == "incomplete" and completion_feedback(result) is None


def test_anthropic_valid_dossier_text_uses_the_same_canonical_decoder(tmp_path):
    route, request, raw = anthropic.case(tmp_path, "dossier")
    request = initial_request(request, CompletionPolicy())
    reply = anthropic.response(raw, request=request)
    visible = json.dumps(reply.content[0].input)
    reply.stop_reason = "end_turn"
    reply.content = [TextBlock(type="text", text=visible)]
    result = anthropic.invoke(route, request, anthropic.FakeClient(reply))
    assert result.status == "completed" and result.raw_value == raw
    assert result.visible_output == visible and result.delivery == "text_json"


def test_anthropic_dossier_cannot_deliver_competing_tool_and_text_answers(tmp_path):
    route, request, raw = anthropic.case(tmp_path, "dossier")
    request = initial_request(request, CompletionPolicy())
    reply = anthropic.response(raw, request=request)
    reply.content.append(TextBlock(type="text", text=json.dumps(reply.content[0].input)))
    with pytest.raises(ReviewUnavailable):
        anthropic.invoke(route, request, anthropic.FakeClient(reply))


def test_anthropic_complete_dossier_text_keeps_seed_feedback_eligibility(tmp_path):
    from src.sa.article_review_diagnostics import diagnostic_scope
    from tools.dev.sa_review_trial import seeds

    route, request, _ = anthropic.case(tmp_path, "dossier")
    request = initial_request(request, CompletionPolicy())
    reply = anthropic.response({})
    reply.stop_reason = "end_turn"
    reply.content = [TextBlock(type="text", text='{"bad":true}')]
    with diagnostic_scope(requested_model=route.provenance.model) as capture:
        result = anthropic.invoke(route, request, anthropic.FakeClient(reply))
    result = result.model_copy(update={"diagnostics": capture.summary()})
    seed = SimpleNamespace(response=result, mode="repair", visible_output=result.visible_output)
    seeds._native_content(seed, request, route.provenance)
    legacy = deepcopy(request)
    legacy.pop("completion")
    with pytest.raises(ValueError, match="trial_seed_noncontent"):
        seeds._native_content(seed, legacy, route.provenance)
