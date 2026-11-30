"""New output limits through installed SDKs and explicitly synthetic peers."""

import asyncio
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import anyio
from anthropic import AsyncAnthropic
from claude_agent_sdk._internal.transport.subprocess_cli import SubprocessCLITransport
import httpx
import httpx2
from openai import AsyncOpenAI
from pydantic import ValidationError
import pytest

from src.auth_drivers import article_review_claude as claude
from src.auth_drivers import subscription_structured_output as facade
from src.auth_drivers.article_review_anthropic_api import AnthropicReviewTransport
from src.auth_drivers.article_review_chatgpt import ChatGPTReviewTransport
from src.auth_drivers.article_review_openai_api import OpenAIReviewTransport
from src.auth_drivers.article_review_openai_api import _validate_response_structure
from src.sa import article_review_route as routing
from src.sa import article_review_decisions as comparison
from src.sa.article_review_dossiers import DossierResult, validate_dossier
from src.sa.article_review_transport import ModelResult
from tests.sa_review_delivery_fixtures import delivery_result
from tests.test_sa_article_review_anthropic_api import response as anthropic_response
from tests.test_sa_article_review_chatgpt_sse import (
    Bytes, FIELDS, FORBIDDEN, call as siwc_call, closed, terminal, wire,
)
from tests.test_sa_article_review_claude import Tokens as ClaudeTokens
from tests.test_sa_article_review_comparison_delivery import cases
from tests.test_sa_article_review_dossiers import assets, make_article, prepare, raw_result, request as dossier_request
from tests.test_sa_article_review_openai_api import response as openai_response
from tests.test_sa_article_review_route import CHANNELS, ceiling, context, private_config
from tests.test_sa_article_review_wire_http import _stage_case


TOKENS = 128000
LIMIT = 1048576
PAYLOAD_LIMIT = 100 * LIMIT
OLD_VERSIONS = {"openai_api": "5", "anthropic_api": "6", "chatgpt": "7", "claude": "7"}


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sized_value(size, character="x"):
    overhead = len(encoded({"value": ""}).encode())
    unit = len(encoded({"value": character}).encode()) - overhead
    count, tail = divmod(size - overhead, unit)
    value = {"value": character * count + "x" * tail}
    assert len(encoded(value).encode()) == size
    return value


def route_context(tmp_path, adapter, wire):
    ctx = context(tmp_path, next(channel for channel in CHANNELS if channel[2] == adapter))
    receipt = ctx["admission_records"][0]
    receipt["status"] = "live_passed"  # Fabricated test evidence, never product admission.
    receipt["pairing"]["adapter_version"] = routing.ADAPTER_VERSIONS[adapter]
    receipt["limits"].update(max_output_tokens=TOKENS, max_output_bytes=PAYLOAD_LIMIT)
    if adapter in {"chatgpt", "claude"}:
        ctx["token_store"] = wire.tokens if adapter == "chatgpt" else ClaudeTokens()
        pair = receipt["pairing"]
        pair["auth_revision"] = routing._oauth_revision(
            pair["credential_id"], pair["auth_mode"], ctx["token_store"].record)
    if adapter == "claude":
        receipt["limits"]["max_budget_usd"] = 10.0
    return ctx


def stage_case(route, stage, assets):
    request, raw = _stage_case(route, stage, assets)
    budget = {"max_budget_usd": 10.0} if route.provenance.adapter == "claude" else {}
    request["generation"] = routing.review_generation(route, stage=stage, max_output_tokens=TOKENS, **budget)
    request = routing.admit_review_payload(route, request=request, ceiling={**ceiling(route, request), **budget})
    return request, raw


@pytest.mark.parametrize("adapter", tuple(OLD_VERSIONS))
def test_old_adapter_receipt_is_not_promoted_by_larger_limits(tmp_path, wire, adapter):
    ctx = route_context(tmp_path, adapter, wire)
    ctx["admission_records"][0]["pairing"]["adapter_version"] = OLD_VERSIONS[adapter]
    with pytest.raises(routing.ReviewUnavailable, match="^review_admission_required$"):
        routing.resolve_review_route(**ctx)


@pytest.mark.parametrize("size", [131073, PAYLOAD_LIMIT])
@pytest.mark.parametrize("character", ["x", "\u754c"])
def test_model_result_retains_new_utf8_byte_boundary(tmp_path, wire, size, character):
    route = routing.resolve_review_route(**route_context(tmp_path, "openai_api", wire))
    raw = encoded(sized_value(size, character))
    result = ModelResult(schema_version=1, raw_json=raw, usage=routing.ReviewUsage(
        input_tokens=1, output_tokens=TOKENS, image_tokens=None, cost_usd=None),
        provider_request_id=None, refusal=False, status="completed", provenance=route.provenance)
    assert result.raw_json == raw
    assert len(result.raw_json.encode()) == size


@pytest.mark.parametrize("character", ["x", "\u754c"])
def test_model_result_rejects_one_byte_over_without_truncation(tmp_path, wire, character):
    route = routing.resolve_review_route(**route_context(tmp_path, "openai_api", wire))
    raw = encoded(sized_value(PAYLOAD_LIMIT + 1, character))
    with pytest.raises((routing.ReviewUnavailable, ValidationError)):
        ModelResult(schema_version=1, raw_json=raw, usage=routing.ReviewUsage(
            input_tokens=1, output_tokens=1, image_tokens=None, cost_usd=None),
            provider_request_id=None, refusal=False, status="completed", provenance=route.provenance)


def http_peer(adapter, value, route, wire, *, tokens=TOKENS, delivery="tool"):
    if adapter == "chatgpt":
        event = terminal(model=route.provenance.model, tokens=tokens)
        event["response"]["output"][0]["content"][0]["text"] = encoded(value)
        wire.replies.append(Bytes([event]))
        return ChatGPTReviewTransport(transport=wire.factory), wire
    state = SimpleNamespace(requests=[], clients=[])
    http = httpx2 if adapter == "anthropic_api" else httpx
    payload = (anthropic_response(value, route.provenance.model) if adapter == "anthropic_api"
               else openai_response(value)).model_dump(mode="json")
    payload["model"] = route.provenance.model
    payload["usage"]["output_tokens"] = tokens
    if adapter == "anthropic_api" and delivery == "text_json":
        payload.update(stop_reason="end_turn", content=[dict(type="text", text=encoded(value))])
    if adapter == "openai_api":
        payload["usage"]["total_tokens"] = 123 + tokens
        payload["output"][0]["content"][0]["text"] = encoded(value)
    state.response = payload

    def handle(request):
        assert request.method == "POST"
        assert request.url.host == ("api.anthropic.com" if adapter == "anthropic_api" else "api.openai.com")
        state.requests.append(request)
        return http.Response(200, json=payload)

    def factory(**options):
        assert options["max_retries"] == 0 and options["_strict_response_validation"] is True
        client = (AsyncAnthropic if adapter == "anthropic_api" else AsyncOpenAI)(
            **options, http_client=http.AsyncClient(transport=http.MockTransport(handle), trust_env=False))
        state.clients.append(client)
        return client

    transport = (AnthropicReviewTransport if adapter == "anthropic_api" else OpenAIReviewTransport)(client=factory)
    return transport, state


@pytest.mark.parametrize("adapter", ["openai_api", "anthropic_api", "chatgpt"])
@pytest.mark.parametrize("stage", ["dossier", "comparison"])
def test_real_sdk_a_b_keep_128000_controls_and_strict_delivery(tmp_path, assets, wire, adapter, stage):
    route = routing.resolve_review_route(**route_context(tmp_path, adapter, wire))
    request, raw = stage_case(route, stage, assets)
    before = deepcopy(request)
    transport, state = http_peer(adapter, delivery_result(raw, request), route, wire)
    result = asyncio.run(transport.run(route=route, request=request))
    assert result.raw_value == raw and result.usage.output_tokens == TOKENS
    assert request == before and request["bounds"]["max_serialized_bytes"] == PAYLOAD_LIMIT
    assert len(state.requests) == len(state.clients) == 1
    body = json.loads(state.requests[0].content)
    if adapter == "anthropic_api":
        assert body["max_tokens"] == TOKENS
        assert body["tool_choice"] == {"type": "auto", "disable_parallel_tool_use": True}
        assert body["tools"][0].get("strict") is (True if stage == "dossier" else None)
    else:
        assert body["tools"] == [] and body["tool_choice"] == "none"
        assert body["text"]["format"]["strict"] is True
        if adapter == "openai_api":
            assert body["max_output_tokens"] == TOKENS
        else:
            assert set(body) == FIELDS and not FORBIDDEN.intersection(body)
            closed(state)
    assert all(client.is_closed() for client in state.clients)


@pytest.mark.parametrize("adapter", ["openai_api", "anthropic_api", "chatgpt"])
def test_real_sdk_rejects_usage_above_128000_without_retry(tmp_path, assets, wire, adapter):
    route = routing.resolve_review_route(**route_context(tmp_path, adapter, wire))
    request, raw = stage_case(route, "dossier", assets)
    transport, state = http_peer(adapter, delivery_result(raw, request), route, wire, tokens=TOKENS + 1)
    with pytest.raises(routing.ReviewUnavailable, match="^review_result_limit$"):
        asyncio.run(transport.run(route=route, request=request))
    assert len(state.requests) == 1 and all(client.is_closed() for client in state.clients)


def large_stage_case(route, stage, assets, cases, *, near=False):
    generation = routing.review_generation(route, stage=stage, max_output_tokens=TOKENS)
    if stage == "dossier":
        article = make_article(0, body="Acme retained text " + "x" * (940000 if near else 6000))
        images = prepare(article, assets)
        request = dossier_request(article, images, assets, generation)
        raw = raw_result(request, article, images)
        first = raw["claims"][0]
        raw["claims"] = [dict(deepcopy(first), id=f"c{index}") for index in range(1 if near else 64)]
        raw = DossierResult.model_validate_json(encoded(raw)).model_dump(mode="json")
        validate_dossier(raw, article=article, images=images, generation=generation)
    else:
        _, raw, packet, uid, dossiers, request = cases(gaps=False, counterclaims=False,
            markets=35 if near else 30, body="Acme retained text " + "x" * 6000)
        for relation in raw["relations"]:
            relation["reason"] = "r" * 1000
            relation["keypoints"] = [("\\\"" * 500 if near else "k" * 1000) for _ in range(8)]
        comparison.validate_comparison(raw, packet=packet, unit_id=uid, dossiers=dossiers)
        request["generation"] = generation
    request = routing.admit_review_payload(route, request=request, ceiling=ceiling(route, request))
    value = delivery_result(raw, request)
    assert 131072 < len(encoded(value).encode()) < LIMIT
    assert 131072 < len(encoded(raw).encode()) < LIMIT
    return request, raw, value


@pytest.mark.parametrize("adapter", ["openai_api", "anthropic_api", "chatgpt"])
@pytest.mark.parametrize("stage", ["dossier", "comparison"])
def test_real_sdk_retains_valid_a_b_above_old_wire_and_canonical_limits(
    tmp_path, assets, cases, wire, adapter, stage,
):
    route = routing.resolve_review_route(**route_context(tmp_path, adapter, wire))
    request, raw, value = large_stage_case(route, stage, assets, cases)
    transport, state = http_peer(adapter, value, route, wire)
    result = asyncio.run(transport.run(route=route, request=request))
    assert result.raw_value == raw and result.usage.output_tokens == TOKENS
    assert len(state.requests) == 1 and all(client.is_closed() for client in state.clients)


@pytest.mark.parametrize("stage,delivery", [
    ("dossier", "tool"), ("comparison", "tool"), ("comparison", "text_json"),
])
def test_anthropic_real_http_separates_protocol_escaping_from_answer_bytes(
    tmp_path, assets, cases, wire, stage, delivery,
):
    route = routing.resolve_review_route(**route_context(tmp_path, "anthropic_api", wire))
    request, raw, value = large_stage_case(route, stage, assets, cases, near=True)
    assert len(encoded(raw).encode()) > 750000
    transport, state = http_peer("anthropic_api", value, route, wire, delivery=delivery)
    if delivery == "text_json":
        assert len(encoded(state.response["content"]).encode()) > LIMIT
    result = asyncio.run(transport.run(route=route, request=request))
    assert result.raw_value == raw
    assert result.delivery == (delivery if stage == "comparison" else None)
    assert len(state.requests) == 1 and all(client.is_closed() for client in state.clients)


@pytest.mark.parametrize("over", [False, True])
def test_responses_reasoning_does_not_consume_or_enlarge_answer_budget(over):
    response = openai_response(sized_value(LIMIT + int(over)))
    payload = response.model_dump(mode="json")
    payload["output"][0]["content"][0]["text"] = encoded(sized_value(LIMIT + int(over)))
    payload["output"].insert(0, dict(type="reasoning", id="reasoning_fixture", summary=[],
        encrypted_content="bounded ancillary reasoning"))
    response = type(response).model_validate(payload)
    assert response.output[0].type == "reasoning"
    if over:
        with pytest.raises(routing.ReviewUnavailable, match="^review_result_limit$"):
            _validate_response_structure(response, model=response.model,
                max_output_tokens=TOKENS, max_output_bytes=LIMIT)
    else:
        status, text, _ = _validate_response_structure(response, model=response.model,
            max_output_tokens=TOKENS, max_output_bytes=LIMIT)
        assert status == "completed" and len(text.encode()) == LIMIT


@pytest.mark.parametrize("kind", ["text", "thinking", "redacted_thinking", "tool_metadata"])
def test_anthropic_protocol_headroom_cannot_hide_oversized_ancillary_content(
    tmp_path, assets, wire, monkeypatch, kind,
):
    # Exercise the unchanged rejection path with a small independent reasoning cap.
    from src.auth_drivers import article_review_anthropic_api as api
    monkeypatch.setattr(api, "MAX_MODEL_PAYLOAD_BYTES", LIMIT)
    route = routing.resolve_review_route(**route_context(tmp_path, "anthropic_api", wire))
    request, raw = stage_case(route, "dossier", assets)
    transport, state = http_peer("anthropic_api", delivery_result(raw, request), route, wire)
    content = state.response["content"]
    if kind == "tool_metadata":
        content[0]["id"] = "x" * 4097
    elif kind == "text":
        content.insert(0, dict(type=kind, text="x" * LIMIT))
    elif kind == "thinking":
        content.insert(0, dict(type=kind, thinking="x" * (LIMIT + 1), signature="fixture"))
    else:
        content.insert(0, dict(type=kind, data="x" * (LIMIT + 1)))
    with pytest.raises(routing.ReviewUnavailable, match="^review_result_limit$") as caught:
        asyncio.run(transport.run(route=route, request=request))
    assert caught.value.failure.detail == "output_bytes"
    assert len(state.requests) == 1 and all(client.is_closed() for client in state.clients)


@pytest.mark.parametrize("adapter", ["openai_api", "anthropic_api"])
def test_real_http_reader_rejects_over_limit_before_schema_validation(tmp_path, assets, wire, adapter):
    route = routing.resolve_review_route(**route_context(tmp_path, adapter, wire))
    request, _ = stage_case(route, "dossier", assets)
    transport, state = http_peer(adapter, sized_value(PAYLOAD_LIMIT + 1), route, wire)
    with pytest.raises(routing.ReviewUnavailable, match="^review_result_limit$") as caught:
        asyncio.run(transport.run(route=route, request=request))
    assert caught.value.failure.detail == "output_bytes"
    assert len(state.requests) == 1 and all(client.is_closed() for client in state.clients)


@pytest.mark.parametrize("size", [131073, LIMIT, LIMIT + 1])
def test_siwc_actual_sse_reader_keeps_independent_byte_bound(wire, size):
    value = sized_value(size)
    event = terminal(tokens=TOKENS)
    event["response"]["output"][0]["content"][0]["text"] = encoded(value)
    wire.replies.append(Bytes([event]))
    if size > LIMIT:
        with pytest.raises(routing.ReviewUnavailable, match="^review_result_limit$"):
            asyncio.run(siwc_call(wire, output_tokens=TOKENS, output_bytes=LIMIT))
    else:
        result = asyncio.run(siwc_call(wire, output_tokens=TOKENS, output_bytes=LIMIT))
        assert result["value"] == value and result["usage"]["output_tokens"] == TOKENS
    body = json.loads(wire.requests[0].content)
    assert set(body) == FIELDS and not FORBIDDEN.intersection(body)
    closed(wire)


CLI_PEER = r'''
import json
import os
from pathlib import Path
import sys

payload_path, capture_path, mode = sys.argv[1:4]
assert "--version" not in sys.argv
model = sys.argv[sys.argv.index("--model") + 1]
value = json.loads(Path(payload_path).read_text())
Path(capture_path).write_text(json.dumps(dict(argv=sys.argv[4:], env={key: os.environ.get(key)
    for key in ("CLAUDE_CODE_MAX_OUTPUT_TOKENS", "CLAUDE_CODE_MAX_RETRIES", "DISABLE_AUTO_COMPACT")})))

def emit(value):
    print(json.dumps(value, ensure_ascii=False, separators=(",", ":")), flush=True)

session = "output-limit-fixture"
for line in sys.stdin:
    request = json.loads(line)
    if request["type"] == "control_request":
        assert request["request"]["subtype"] == "initialize"
        emit(dict(type="control_response", response=dict(subtype="success",
            request_id=request["request_id"], response={})))
        continue
    assert request["type"] == "user"
    emit(dict(type="system", subtype="init", apiKeySource="none", model=model,
        tools=["StructuredOutput"], mcp_servers=[], session_id=session))
    if mode == "terminal_error":
        if value.get("assistant_error"):
            emit(dict(type="assistant", message=dict(model=model, content=[]),
                error=value["assistant_error"], parent_tool_use_id=None))
        emit(dict(type="result", subtype=value["subtype"], is_error=True, duration_ms=1,
            duration_api_ms=1, num_turns=2, session_id=session, api_error_status=value.get("http_status"),
            errors=["PRIVATE CLI detail"], result="PRIVATE CLI detail"))
        continue
    if mode in {"thinking_over", "pipe_backpressure"}:
        emit(dict(type="assistant", message=dict(model=model, content=[dict(type="thinking",
            thinking="x" * (1048576 + 4097), signature="fixture")]), parent_tool_use_id=None))
        if mode == "pipe_backpressure":
            sys.stdout.write("x" * (8 * 1048576))
            sys.stdout.flush()
    elif mode == "text_stream_over":
        for _ in range(3):
            emit(dict(type="assistant", message=dict(model=model,
                content=[dict(type="text", text="x" * 1048576)]), parent_tool_use_id=None))
    if mode == "assistant_limit":
        emit(dict(type="assistant", message=dict(model=model, content=[dict(type="text", text="limit")]),
            error="max_output_tokens", parent_tool_use_id=None))
    elif mode == "continuation":
        text = ("Output token limit hit. Resume directly \u2014 no apology, no recap of what you were doing. "
                "Pick up mid-thought if that is where the cut happened. Break remaining work into smaller pieces.")
        emit(dict(type="user", message=dict(role="user", content=text), parent_tool_use_id=None))
    emit(dict(type="assistant", message=dict(model=model, content=[dict(
        type="tool_use", id="s1", name="StructuredOutput", input=value)]), parent_tool_use_id=None))
    emit(dict(type="result", subtype="success", duration_ms=1, duration_api_ms=1,
        is_error=False, num_turns=1, session_id=session, stop_reason="tool_use", terminal_reason="completed",
        total_cost_usd=.001, permission_denials=[], structured_output=value,
        result=json.dumps(value, ensure_ascii=False, separators=(",", ":")),
        modelUsage={model: dict(inputTokens=1, outputTokens=128000, webSearchRequests=0)}))
'''


@pytest.fixture
def cli_peer(tmp_path, monkeypatch):
    """Real SDK lifecycle; only the executable and explicit fixture admission differ."""
    script = tmp_path / "output_cli_peer.py"
    script.write_text(CLI_PEER)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CLAUDE_AGENT_SDK_SKIP_VERSION_CHECK", "1")
    monkeypatch.setenv("CLAUDE_CODE_MAX_OUTPUT_TOKENS", "7")
    monkeypatch.setattr(facade, "require_reviewed_claude_agent_runtime",
                        lambda: SimpleNamespace(cli_path=Path("/never/execute/claude")))
    monkeypatch.setattr(facade, "get_token_store", lambda *a, **kw: pytest.fail("ambient credentials"))
    # This is offline transport evidence, not permission to open the product gate.
    monkeypatch.setattr(claude.runtime, "require_review_controls", lambda *a, **kw: None)
    monkeypatch.setattr(claude.runtime, "REVIEW_SUPPORTED_PARAMETERS",
                        frozenset({"effort", "max_output_tokens", "max_budget_usd"}))
    state = SimpleNamespace(children=[], launches=[], captures=[])
    real_open = anyio.open_process

    async def guarded_open(command, **kwargs):
        assert command[:2] == [sys.executable, str(script)]
        state.launches.append(command)
        return await real_open(command, **kwargs)

    monkeypatch.setattr(anyio, "open_process", guarded_open)

    def factory(value, mode="success"):
        index = len(state.captures)
        payload, capture = tmp_path / f"payload-{index}.json", tmp_path / f"capture-{index}.json"
        payload.write_text(encoded(value))
        state.captures.append(capture)

        class Peer(SubprocessCLITransport):
            def _build_command(self):
                return [sys.executable, str(script), str(payload), str(capture), mode,
                        *super()._build_command()[1:]]

            def _check_claude_version(self, message):
                return super()._check_claude_version(message)

            async def connect(self):
                await super().connect()
                self.owned_process = self._process

        def create(**kwargs):
            child = Peer(**kwargs)
            state.children.append(child)
            return child
        return create

    state.factory = factory
    return state


def assert_cli_closed(peer):
    assert len(peer.launches) == len(peer.children) == 1
    child = peer.children[0]
    assert child.owned_process.returncode is not None
    for fd in (0, 1, 2):
        pipe = child.owned_process._transport.get_pipe_transport(fd)
        assert pipe is None or pipe.is_closing(), f"owned subprocess pipe {fd} remains open"
    with pytest.raises(ChildProcessError):
        os.waitpid(child.owned_process.pid, os.WNOHANG)
    assert not Path(child._options.cwd).exists()
    captured = json.loads(peer.captures[0].read_text())
    assert captured["env"] == dict(CLAUDE_CODE_MAX_OUTPUT_TOKENS=str(TOKENS),
        CLAUDE_CODE_MAX_RETRIES="0", DISABLE_AUTO_COMPACT="1")
    argv = captured["argv"]
    assert argv[argv.index("--permission-mode") + 1] == "dontAsk"
    assert argv[argv.index("--tools") + 1] == ""
    assert "--strict-mcp-config" in argv
    assert not {"--resume", "--continue", "--fallback-model"}.intersection(argv)


@pytest.mark.parametrize("stage", ["dossier", "comparison"])
def test_claude_real_sdk_a_b_forward_cap_and_decode_canonical(tmp_path, assets, wire, cli_peer, stage):
    route = routing.resolve_review_route(**route_context(tmp_path, "claude", wire))
    request, raw = stage_case(route, stage, assets)
    transport = claude.ClaudeReviewTransport(transport=cli_peer.factory(delivery_result(raw, request)))
    result = asyncio.run(transport.run(route=route, request=request))
    assert result.raw_value == raw and result.usage.output_tokens == TOKENS
    assert request["bounds"]["max_serialized_bytes"] == PAYLOAD_LIMIT
    assert_cli_closed(cli_peer)


def run_cli_value(peer, value, *, mode="success"):
    token = SimpleNamespace(access_token="synthetic-claude-token", refresh_token=None,
                            metadata={}, expires_at=None)
    binding = SimpleNamespace(provider="anthropic", auth_mode="claude_code_oauth", credential_id="fixture",
                              token_store=SimpleNamespace(load=lambda **kw: token))
    wire_value = dict(content=[dict(type="text", text="synthetic input")], system="fixture",
        response_schema=dict(type="object", properties=dict(value=dict(type="string")),
            required=["value"], additionalProperties=False))
    controls = dict(model="claude-sonnet-5-5", effort="high", max_output_tokens=TOKENS, max_budget_usd=10.0)
    return asyncio.run(claude._multimodal_output(binding=binding, timeout_s=10,
        max_output_bytes=LIMIT, admission=lambda **kw: (wire_value, controls),
        transport=peer.factory(value, mode), test_only=False))


@pytest.mark.parametrize("size", [600000, LIMIT])
@pytest.mark.parametrize("character", ["x", "\u754c", "\\\""])
def test_claude_real_sdk_allows_bounded_duplicate_envelopes(cli_peer, size, character):
    value = sized_value(size, character)
    result = run_cli_value(cli_peer, value)
    assert result["value"] == value
    assert_cli_closed(cli_peer)


def test_claude_reader_headroom_does_not_enlarge_value_limit(cli_peer):
    with pytest.raises(routing.ReviewUnavailable, match="^review_result_limit$"):
        run_cli_value(cli_peer, sized_value(LIMIT + 1))
    assert_cli_closed(cli_peer)


@pytest.mark.parametrize("mode,detail", [
    ("thinking_over", "claude_message_bytes"), ("text_stream_over", "claude_stream_bytes"),
])
def test_claude_protocol_headroom_preserves_ancillary_limits(cli_peer, monkeypatch, mode, detail):
    monkeypatch.setattr(claude, "MAX_MODEL_PAYLOAD_BYTES", LIMIT)
    with pytest.raises(routing.ReviewUnavailable, match="^review_result_limit$") as caught:
        run_cli_value(cli_peer, {"value": "small"}, mode=mode)
    assert caught.value.failure.detail == detail
    assert_cli_closed(cli_peer)


def test_claude_rejected_large_message_closes_backpressured_stdout(cli_peer, monkeypatch):
    monkeypatch.setattr(claude, "MAX_MODEL_PAYLOAD_BYTES", LIMIT)
    with pytest.raises(routing.ReviewUnavailable, match="^review_result_limit$") as caught:
        run_cli_value(cli_peer, {"value": "small"}, mode="pipe_backpressure")
    assert caught.value.failure.detail == "claude_message_bytes"
    assert_cli_closed(cli_peer)


@pytest.mark.parametrize("mode", ["assistant_limit", "continuation"])
def test_claude_output_limit_cannot_auto_continue_to_success(cli_peer, mode):
    with pytest.raises(routing.ReviewUnavailable, match="^review_result_invalid$"):
        run_cli_value(cli_peer, {"value": "a later response is not a continuation permit"}, mode=mode)
    assert_cli_closed(cli_peer)
