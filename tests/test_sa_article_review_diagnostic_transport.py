"""Invalid answers remain inspectable through installed SDKs, without live calls."""

import asyncio
import json

import pytest

from src.sa import article_review_route as routing
from src.sa.article_review_diagnostics import diagnostic_scope
from src.auth_drivers.article_review_claude import ClaudeReviewTransport
from src.auth_drivers import article_review_claude as claude_adapter
from src.auth_drivers import subscription_structured_output as facade
from tests.sa_review_delivery_fixtures import delivery_result
from tests.test_sa_article_review_dossiers import assets
from tests.test_sa_article_review_route import private_config
from tests.test_sa_article_review_chatgpt import synthetic_only
from tests.test_sa_article_review_chatgpt_sse import wire
from tests.test_sa_article_review_claude import Fake, reply, prepared_only, no_real_execution
from tests.test_sa_article_review_wire_http import _route, _stage_case, _http_transport
from tests.test_sa_article_review_chatgpt_sse import Bytes, delta, terminal, call, closed


@pytest.mark.parametrize("adapter", ("openai_api", "anthropic_api", "chatgpt", "claude"))
@pytest.mark.parametrize("fault", ("quote", "schema"))
def test_invalid_answer_retains_raw_delivery_usage_and_location(
    tmp_path, assets, wire, monkeypatch, prepared_only, adapter, fault,
):
    route = _route(tmp_path, adapter, wire)
    request, raw = _stage_case(route, "dossier", assets)
    value = delivery_result(raw, request)
    canary = "DIAGNOSTIC_ANSWER_CANARY_NOT_SOURCE_TEXT"
    if fault == "quote":
        value["claims"][0]["evidence"][0]["quote"] = canary
    else:
        value["named_subjects"][0]["name"] = [canary]
    if adapter == "claude":
        fake = Fake(reply(value))
        async def reap(pid, **kwargs):
            return None
        monkeypatch.setattr(claude_adapter, "_claude_query", fake.query)
        monkeypatch.setattr(facade, "_reap_owned_child", reap)
        transport = ClaudeReviewTransport(transport=fake, test_only=True)
    else:
        transport, state = _http_transport(adapter, value, wire)
    with diagnostic_scope(requested_model=route.provenance.model) as captured:
        with pytest.raises(routing.ReviewUnavailable) as caught:
            asyncio.run(transport.run(route=route, request=request))
    summary = captured.summary()
    assert summary.usage.input_tokens == 123
    assert summary.usage.output_tokens == 45
    assert summary.observed_models == (route.provenance.model,)
    assert canary in json.dumps(captured.private_record())
    assert canary not in summary.model_dump_json()
    assert canary not in repr(caught.value)
    assert caught.value.__context__ is None
    assert summary.issues
    if fault == "schema":
        assert any(issue.loc == "named_subjects.0.name" for issue in summary.issues)
    if adapter == "claude":
        assert fake.closed == fake.stream_closed == 1
    else:
        assert len(state.requests) == 1
    assert caught.value.failure.diagnostics.usage.output_tokens == 45


def test_claude_mismatched_init_records_name_without_accepting_it(
    tmp_path, assets, wire, monkeypatch, prepared_only,
):
    route = _route(tmp_path, "claude", wire)
    request, raw = _stage_case(route, "dossier", assets)
    messages = reply(delivery_result(raw, request))
    messages[0].data["model"] = "different-model-20261031"
    fake = Fake(messages)
    async def reap(pid, **kwargs):
        return None
    monkeypatch.setattr(claude_adapter, "_claude_query", fake.query)
    monkeypatch.setattr(facade, "_reap_owned_child", reap)
    transport = ClaudeReviewTransport(transport=fake, test_only=True)
    with diagnostic_scope(requested_model=route.provenance.model) as captured:
        with pytest.raises(routing.ReviewUnavailable) as caught:
            asyncio.run(transport.run(route=route, request=request))
    assert caught.value.failure.detail == "claude_model_mismatch"
    assert captured.summary().observed_models == ("different-model-20261031",)
    assert captured.summary().usage_status == "not_reported"
    assert fake.closed == fake.stream_closed == 1


def test_sdk_rejects_known_event_but_keeps_answer_fragment_and_location(wire):
    event = delta("PRIVATE-DIAGNOSTIC-SSE-CANARY")
    event.pop("logprobs")
    wire.replies.append(Bytes([event, terminal()]))
    with diagnostic_scope(requested_model="gpt-6-luna") as captured:
        with pytest.raises(routing.ReviewUnavailable) as caught:
            asyncio.run(call(wire))
    assert caught.value.failure.detail == "sdk_response_validation"
    assert "PRIVATE-DIAGNOSTIC-SSE-CANARY" in json.dumps(captured.private_record())
    assert "CANARY" not in caught.value.failure.model_dump_json()
    assert any(issue.loc.endswith("logprobs") for issue in captured.summary().issues)
    closed(wire)


def test_public_failure_rejects_private_payload_keys():
    from src.sa.article_review_failures import failure_dict

    assert failure_dict(dict(kind="response_validation", diagnostics={
        "raw_output": "PRIVATE-CANARY"})) is None


def test_shared_transport_adds_public_diagnostics_on_success(tmp_path, assets, wire):
    from src.sa.article_review_transport import run_review_transport
    from tests.test_sa_article_review_route import ceiling

    route = _route(tmp_path, "openai_api", wire)
    request, raw = _stage_case(route, "dossier", assets)
    transport, state = _http_transport("openai_api", delivery_result(raw, request), wire)
    response = asyncio.run(run_review_transport(route=route, request=request,
        ceiling=ceiling(route, request), transport=transport))
    assert response.diagnostics.observed_models == (route.provenance.model,)
    assert response.diagnostics.usage.output_tokens == 45
    assert response.diagnostics.request_bytes > 0
    assert response.diagnostics.image_count == 2
    assert len(state.requests) == 1


@pytest.mark.parametrize("adapter,field", [("openai_api", "object"), ("anthropic_api", "role")])
def test_sdk_body_validation_failure_preserves_answer_and_usage(tmp_path, assets, wire, monkeypatch, adapter, field):
    from tests import test_sa_article_review_wire_http as helpers

    route = _route(tmp_path, adapter, wire)
    request, raw = _stage_case(route, "dossier", assets)
    value = delivery_result(raw, request)
    value["claims"][0]["text"] = "PRIVATE-SDK-BODY-CANARY"
    name = "anthropic_response" if adapter == "anthropic_api" else "openai_response"
    original = getattr(helpers, name)
    monkeypatch.setattr(helpers, name, lambda v: original(v).model_copy(update={field: None}))
    transport, state = _http_transport(adapter, value, wire)
    with diagnostic_scope(requested_model=route.provenance.model) as capture:
        with pytest.raises(routing.ReviewUnavailable) as caught:
            asyncio.run(transport.run(route=route, request=request))
    assert caught.value.failure.detail == "sdk_response_validation"
    assert capture.summary().usage.output_tokens == 45
    assert "PRIVATE-SDK-BODY-CANARY" in json.dumps(capture.private_record())
    assert "CANARY" not in caught.value.failure.model_dump_json()
    assert len(state.requests) == 1


def test_real_claude_parser_failure_before_yield_retains_visible_output_usage_and_cleanup(
    tmp_path, assets, wire, monkeypatch, prepared_only,
):
    from claude_agent_sdk._internal.message_parser import parse_message

    route = _route(tmp_path, "claude", wire)
    request, raw = _stage_case(route, "dossier", assets)
    value = delivery_result(raw, request)
    value["claims"][0]["text"] = "PRIVATE-PARSER-ANSWER-CANARY"
    malformed = dict(type="result", subtype="success", structured_output=value,
        modelUsage={route.provenance.model: dict(inputTokens=123, outputTokens=45)},
        total_cost_usd=0.25, thinking="HIDDEN-PARSER-CANARY", authorization="AUTH-PARSER-CANARY")

    class ParserFake(Fake):
        async def query(self, **kwargs):
            assert kwargs["transport"] is self
            try:
                yield self.messages[0]
                yield parse_message(malformed)
            finally:
                self.stream_closed += 1

    fake = ParserFake(reply(value))
    async def reap(pid, **kwargs):
        return None
    monkeypatch.setattr(claude_adapter, "_claude_query", fake.query)
    monkeypatch.setattr(facade, "_reap_owned_child", reap)
    with diagnostic_scope() as capture:
        with pytest.raises(routing.ReviewUnavailable) as caught:
            asyncio.run(ClaudeReviewTransport(transport=fake, test_only=True).run(route=route, request=request))
    assert caught.value.failure.detail == "sdk_response_validation"
    assert caught.value.failure.diagnostics.usage.input_tokens == 123
    assert caught.value.failure.diagnostics.usage.output_tokens == 45
    assert caught.value.failure.diagnostics.usage.cost_usd == 0.25
    assert len(fake.calls) == fake.closed == fake.stream_closed == 1
    private = json.dumps(capture.private_record())
    assert "PRIVATE-PARSER-ANSWER-CANARY" in private
    assert "HIDDEN-PARSER-CANARY" not in private and "AUTH-PARSER-CANARY" not in private
    assert "CANARY" not in caught.value.failure.model_dump_json()
    assert caught.value.__context__ is caught.value.__cause__ is None
