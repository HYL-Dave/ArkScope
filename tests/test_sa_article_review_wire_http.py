"""Full review schemas through installed SDK HTTP serializers, never live APIs."""

import asyncio
import base64
from copy import deepcopy
import importlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from anthropic import AsyncAnthropic
import httpx
import httpx2
from jsonschema import Draft202012Validator
from openai import AsyncOpenAI
import pytest

from src.auth_drivers.article_review_anthropic_api import AnthropicReviewTransport
from src.auth_drivers.article_review_chatgpt import ChatGPTReviewTransport
from src.auth_drivers.article_review_claude import ClaudeReviewTransport
from src.auth_drivers.article_review_openai_api import OpenAIReviewTransport
from src.auth_drivers import subscription_structured_output as facade
from src.auth_drivers import article_review_claude as claude_adapter
from src.sa import article_review_route as routing
from src.sa.article_review_decisions import ComparisonResult
from src.sa.article_review_dossiers import DossierResult
from src.sa.article_review_wire_schema import provider_schema
from tests.sa_review_delivery_fixtures import delivery_content, delivery_result
from tests.test_sa_article_review_anthropic_api import response as anthropic_response
from tests.test_sa_article_review_chatgpt import synthetic_only
from tests.test_sa_article_review_chatgpt_sse import (
    Bytes, FIELDS, FORBIDDEN, closed, delta, terminal, wire,
)
from tests.test_sa_article_review_claude import (
    Fake, Tokens as ClaudeTokens, no_real_execution, prepared_only, reply,
)
from tests.test_sa_article_review_decisions import build, packet_for, result as comparison_result
from tests.test_sa_article_review_dossiers import (
    assets, make_article, prepare, raw_result, request as dossier_request, snapshot, validate,
)
from tests.test_sa_article_review_openai_api import response as openai_response
from tests.test_sa_article_review_route import CHANNELS, ceiling, context, digest, private_config, unverified_sdk_successor


HTTP_ADAPTERS = ("openai_api", "anthropic_api", "chatgpt")


def _route(tmp_path, adapter, wire, model=None):
    ctx = context(tmp_path, next(channel for channel in CHANNELS if channel[2] == adapter))
    receipt = ctx["admission_records"][0]
    if model is not None:
        ctx["route_store"].set(routing.TASK, receipt["pairing"]["provider"], model, "high")
        receipt["pairing"]["model"] = model
    # A real SDK client must not bypass the production fixture-only gate.
    receipt["status"] = "live_passed"
    if adapter in ("chatgpt", "claude"):
        tokens = wire.tokens if adapter == "chatgpt" else ClaudeTokens()
        ctx["token_store"] = tokens
        record = tokens.record
        receipt["pairing"]["auth_revision"] = digest([
            "local:1", receipt["pairing"]["auth_mode"],
            {key: value for key, value in record.metadata.items() if key != "id_token"},
            record.plan_type,
        ])
    if adapter == "claude":
        receipt["limits"]["max_budget_usd"] = 20.0
    route = routing.resolve_review_route(**ctx)
    assert route.live_admitted
    return route


def _stage_case(route, stage, assets):
    articles, dossiers, requests, raws = [], [], [], []
    budget = {"max_budget_usd": 10.0} if route.provenance.adapter == "claude" else {}
    for index in range(1 if stage == "dossier" else 2):
        article = make_article(2 if stage == "dossier" else 1)
        article = article.model_copy(update={
            "article_id": f"a{index}",
            "images": tuple(image.model_copy(update={"id": f"a{index}{image.id}"})
                            for image in article.images),
        })
        images = prepare(article, assets)
        generation = routing.review_generation(route, stage="dossier", max_output_tokens=8192, **budget)
        request = dossier_request(article, images, assets, generation)
        raw = raw_result(request, article, images)
        articles.append(article)
        dossiers.append(validate(raw, article, images, generation))
        requests.append(request)
        raws.append(raw)
    if stage == "dossier":
        request, raw, model = requests[0], raws[0], DossierResult
    else:
        packet = packet_for(tuple(articles))
        request = build(packet, tuple(dossiers), assets)
        request["generation"] = routing.review_generation(
            route, stage=stage, max_output_tokens=8192, **budget)
        raw, model = comparison_result(packet, tuple(dossiers)), ComparisonResult
    # Materialize declared defaults for OpenAI's explicit-property dialect.
    raw = model.model_validate_json(json.dumps(raw)).model_dump(mode="json")
    assert request["response_schema"] == model.model_json_schema()
    Draft202012Validator(request["response_schema"]).validate(raw)
    approved = ceiling(route, request)
    approved.update(budget)
    admitted = routing.admit_review_payload(route, request=request, ceiling=approved)
    return admitted, raw


def _http_transport(adapter, raw, wire, *, model=None, refusal=False):
    if adapter == "chatgpt":
        event = terminal()
        event["response"] = openai_response(raw).model_dump(mode="json")
        wire.replies.append(Bytes([delta("not the authoritative result"), event]))
        return ChatGPTReviewTransport(transport=wire.factory), wire

    state = SimpleNamespace(requests=[], clients=[])
    anthropic = adapter == "anthropic_api"
    # The pinned Anthropic SDK uses httpx2; OpenAI still uses httpx.
    http = httpx2 if anthropic else httpx
    expected_host = "api.anthropic.com" if anthropic else "api.openai.com"
    expected_path = "/v1/messages" if anthropic else "/v1/responses"
    response = anthropic_response(raw, **({"model": model} if model else {})) if anthropic else openai_response(raw)
    if refusal:
        response.stop_reason = "refusal"
        response.content = []

    def handle(request):
        assert request.method == "POST"
        assert request.url.host == expected_host and request.url.path == expected_path
        state.requests.append(request)
        return http.Response(200, json=response.model_dump(mode="json"))

    def factory(**options):
        http_client = http.AsyncClient(transport=http.MockTransport(handle), trust_env=False)
        client = (AsyncAnthropic if anthropic else AsyncOpenAI)(**options, http_client=http_client)
        state.clients.append(client)
        return client

    transport = (AnthropicReviewTransport if anthropic else OpenAIReviewTransport)(client=factory)
    return transport, state


def _expected_body(adapter, route, request):
    content = []
    anthropic = adapter == "anthropic_api"
    projected, delivery_schema = delivery_content(request)
    for block in projected:
        if block["type"] == "text":
            content.append(dict(type="text" if anthropic else "input_text", text=block["text"]))
        else:
            encoded = base64.b64encode(block["data"]).decode("ascii")
            content.append(dict(type="image", source=dict(type="base64", media_type="image/png", data=encoded))
                if anthropic else dict(type="input_image", detail="original",
                    image_url="data:image/png;base64," + encoded))
    schema = provider_schema(delivery_schema, adapter=adapter)
    if anthropic:
        return dict(model=route.provenance.model, system=request["system"],
            messages=[dict(role="user", content=content)], stream=False, max_tokens=8192,
            output_config=dict(effort="high"), tool_choice=dict(type="auto", disable_parallel_tool_use=True),
            tools=[dict(name="emit_article_review", description="Return the structured article review result.",
                        **({"strict": True} if request["stage"] == "dossier" else {}), input_schema=schema)])
    body = dict(model=route.provenance.model, instructions=request["system"],
        input=[dict(role="user", content=content)], reasoning=dict(effort="high"),
        text=dict(format=dict(type="json_schema", name=delivery_schema["title"],
                              strict=True, schema=schema)),
        tools=[], tool_choice="none", parallel_tool_calls=False, store=False, stream=adapter == "chatgpt")
    if adapter == "openai_api":
        body.update(max_output_tokens=8192, background=False, truncation="disabled")
    return body


def _assert_http_body(adapter, route, request, state):
    assert len(state.requests) == len(state.clients) == 1
    captured = state.requests[0]
    assert captured.method == "POST"
    assert captured.url.path == ("/v1/messages" if adapter == "anthropic_api" else "/v1/responses")
    body = json.loads(captured.content)
    expected = _expected_body(adapter, route, request)
    if adapter == "anthropic_api":
        actual_schema = body["tools"][0].pop("input_schema")
        expected_schema = expected["tools"][0].pop("input_schema")
    else:
        actual_schema = body["text"]["format"].pop("schema")
        expected_schema = expected["text"]["format"].pop("schema")
    assert actual_schema == expected_schema
    assert actual_schema != request["response_schema"]
    # Exact comparison protects all non-schema fields, image bytes, and order.
    assert body == expected
    if adapter == "chatgpt":
        assert set(body) == FIELDS and not FORBIDDEN.intersection(body)
        closed(state)
    else:
        assert all(client.is_closed() for client in state.clients)
    assert request["generation"]["credential_reference"] not in captured.content.decode()


@pytest.mark.parametrize("adapter", HTTP_ADAPTERS)
@pytest.mark.parametrize("stage", ("dossier", "comparison"))
def test_full_schemas_use_provider_dialect_on_real_sdk_http(tmp_path, assets, wire, adapter, stage):
    route = _route(tmp_path, adapter, wire)
    request, raw = _stage_case(route, stage, assets)
    before, files = deepcopy(request), snapshot(assets.root)
    transport, state = _http_transport(adapter, delivery_result(raw, request), wire)
    result = asyncio.run(transport.run(route=route, request=request))
    assert result.status == "completed" and result.raw_value == raw and not result.refusal
    assert result.provenance == route.provenance
    assert result.usage.input_tokens == 123 and result.usage.output_tokens == 45
    _assert_http_body(adapter, route, request, state)
    assert request == before and snapshot(assets.root) == files


@pytest.mark.parametrize("adapter", HTTP_ADAPTERS)
def test_newer_sdk_dispatch_uses_actual_identity_and_keeps_wire_contract(
    tmp_path, assets, wire, monkeypatch, adapter,
):
    old = _route(tmp_path, adapter, wire)
    newer = unverified_sdk_successor(old.provenance)
    original_receipt = old.receipt.model_dump_json()
    monkeypatch.setattr(routing, "version", lambda _: newer)
    with pytest.warns(UserWarning, match="sdk_unverified"):
        route = routing.resolve_review_route(**old._resolution)
    request, raw = _stage_case(route, "dossier", assets)
    transport, state = _http_transport(adapter, delivery_result(raw, request), wire)
    result = asyncio.run(transport.run(route=route, request=request))
    assert result.status == "completed" and result.raw_value == raw
    assert result.provenance.sdk_version == newer and route.live_admitted
    assert route.sdk_compatibility["status"] == "unverified"
    assert route.sdk_compatibility["evidence_sdk_version"] == old.provenance.sdk_version
    assert route.receipt.model_dump_json() == original_receipt
    _assert_http_body(adapter, route, request, state)


@pytest.mark.parametrize("stage,refusal", [("dossier", False), ("comparison", False), ("dossier", True)])
def test_fable_52_api_wire_and_refusal(tmp_path, assets, wire, stage, refusal):
    model = "claude-fable-5-2"
    route = _route(tmp_path, "anthropic_api", wire, model)
    request, raw = _stage_case(route, stage, assets)
    transport, state = _http_transport("anthropic_api", delivery_result(raw, request), wire,
                                       model=model, refusal=refusal)
    result = asyncio.run(transport.run(route=route, request=request))
    assert result.status == ("refused" if refusal else "completed")
    assert result.raw_value == (None if refusal else raw)
    assert result.refusal is refusal
    _assert_http_body("anthropic_api", route, request, state)


@pytest.mark.parametrize("adapter", ["openai_api", "chatgpt"])
def test_fable_52_is_not_routed_to_an_openai_channel(tmp_path, wire, adapter):
    with pytest.raises(routing.ReviewUnavailable, match="review_route_unavailable"):
        _route(tmp_path, adapter, wire, "claude-fable-5-2")


@pytest.mark.parametrize("adapter", [*HTTP_ADAPTERS, "claude"])
def test_confirmed_sdk_failure_is_reported_before_dispatch(tmp_path, assets, wire, monkeypatch, adapter):
    from src.auth_drivers.sdk_compatibility import INCOMPATIBLE_VERSIONS

    route = _route(tmp_path, adapter, wire)
    request, _ = _stage_case(route, "dossier", assets)
    monkeypatch.setitem(INCOMPATIBLE_VERSIONS,
        (route.provenance.sdk_package, route.provenance.sdk_version), "synthetic_protocol_failure")
    def forbidden(**kwargs):
        pytest.fail("a rejected SDK must not construct a provider transport")
    transports = {
        "openai_api": OpenAIReviewTransport(client=forbidden, test_only=True),
        "anthropic_api": AnthropicReviewTransport(client=forbidden, test_only=True),
        "chatgpt": ChatGPTReviewTransport(transport=forbidden, test_only=True),
        "claude": ClaudeReviewTransport(transport=forbidden, test_only=True),
    }
    with pytest.raises(routing.ReviewUnavailable, match="^review_sdk_incompatible$"):
        asyncio.run(transports[adapter].run(route=route, request=request))


@pytest.mark.parametrize("adapter", HTTP_ADAPTERS)
@pytest.mark.parametrize("stage", ("dossier", "comparison"))
@pytest.mark.parametrize("fault", ("canonical_shape", "host_field"))
def test_http_rejects_canonical_old_wire_and_injected_host_fields(tmp_path, assets, wire, adapter, stage, fault):
    route = _route(tmp_path, adapter, wire)
    request, raw = _stage_case(route, stage, assets)
    value = deepcopy(raw) if fault == "canonical_shape" else delivery_result(raw, request)
    if fault == "host_field":
        field = "source_version_sha256" if stage == "dossier" else "event_id"
        value[field] = "f" * 64
    _, schema = delivery_content(request)
    assert any(error.validator == "additionalProperties"
               for error in Draft202012Validator(schema).iter_errors(value))
    transport, state = _http_transport(adapter, value, wire)
    with pytest.raises(routing.ReviewUnavailable, match="^review_result_invalid$"):
        asyncio.run(transport.run(route=route, request=request))
    _assert_http_body(adapter, route, request, state)


def _violating_moved_constraint(request, raw, adapter):
    invalid = delivery_result(raw, request)
    _, schema = delivery_content(request)
    if request["stage"] == "dossier":
        invalid["named_subjects"][0]["name"] = ""
        path = ["named_subjects", 0, "name"]
    else:
        invalid["event_stock_relations"][0]["reason"] = ""
        path = ["event_stock_relations", 0, "reason"]
    errors = list(Draft202012Validator(schema).iter_errors(invalid))
    assert len(errors) == 1 and errors[0].validator == "minLength"
    assert list(errors[0].absolute_path) == path
    Draft202012Validator(provider_schema(schema, adapter=adapter)).validate(invalid)
    return invalid


@pytest.mark.parametrize("adapter", HTTP_ADAPTERS)
@pytest.mark.parametrize("stage", ("dossier", "comparison"))
def test_http_outputs_still_obey_original_moved_constraint(tmp_path, assets, wire, adapter, stage):
    route = _route(tmp_path, adapter, wire)
    request, raw = _stage_case(route, stage, assets)
    before = deepcopy(request)
    invalid = _violating_moved_constraint(request, raw, adapter)
    transport, state = _http_transport(adapter, invalid, wire)
    with pytest.raises(routing.ReviewUnavailable) as caught:
        asyncio.run(transport.run(route=route, request=request))
    _assert_http_body(adapter, route, request, state)
    assert request == before
    assert str(caught.value) == "review_result_invalid"


def _local_validation_spies(monkeypatch, adapter):
    delivery = importlib.import_module("src.sa.article_review_delivery")
    spy = Mock(wraps=delivery.Draft202012Validator)
    monkeypatch.setattr(delivery, "Draft202012Validator", spy)
    return spy


@pytest.mark.parametrize("adapter", ["anthropic_api", "claude"])
@pytest.mark.parametrize("stage", ["dossier", "comparison"])
def test_patterns_removed_from_wire_are_still_enforced_locally(
    tmp_path, assets, wire, monkeypatch, prepared_only, adapter, stage,
):
    route = _route(tmp_path, adapter, wire)
    request, raw = _stage_case(route, stage, assets)
    value = delivery_result(raw, request)
    _, schema = delivery_content(request)
    if stage == "dossier":
        value["claims"][0]["evidence"][0]["paragraph_id"] = "invalid/key"
    else:
        value["event_stock_relations"][0]["target_ref"] = "invalid/key"
    projected = provider_schema(schema, adapter=adapter)
    assert Draft202012Validator(projected).is_valid(value)
    assert not Draft202012Validator(schema).is_valid(value)
    if adapter == "claude":
        fake = Fake(reply(value))
        async def reap(pid, **kwargs):
            return None
        monkeypatch.setattr(claude_adapter, "_claude_query", fake.query)
        monkeypatch.setattr(facade, "_reap_owned_child", reap)
        transport = ClaudeReviewTransport(transport=fake, test_only=True)
    else:
        transport, state = _http_transport(adapter, value, wire)
    with pytest.raises(routing.ReviewUnavailable, match="^review_result_invalid$"):
        asyncio.run(transport.run(route=route, request=request))
    if adapter == "anthropic_api":
        _assert_http_body(adapter, route, request, state)
    else:
        assert fake.closed == fake.stream_closed == 1


def _assert_local_validation_schemas(spy, original, converted, canonical=None):
    assert original != converted
    expected = [original] if canonical is None else [original, canonical]
    actual = [call.args[0] for call in spy.call_args_list]
    assert actual == expected
    assert all(schema != converted for schema in actual)


@pytest.mark.parametrize("stage,field,limit", [
    ("dossier", "named_subjects", 32), ("comparison", "event_stock_relations", 100),
])
def test_anthropic_http_rejects_arrays_exceeding_moved_max_items(
    tmp_path, assets, wire, monkeypatch, stage, field, limit,
):
    route = _route(tmp_path, "anthropic_api", wire)
    request, raw = _stage_case(route, stage, assets)
    before = deepcopy(request)
    _, original = delivery_content(request)
    converted = provider_schema(original, adapter="anthropic_api")
    assert original["properties"][field]["maxItems"] == limit
    assert "maxItems" not in converted["properties"][field]
    invalid = delivery_result(raw, request)
    invalid[field] = [
        dict(id=f"s{index}", name="Synthetic subject") if stage == "dossier" else
        deepcopy(invalid[field][0])
        for index in range(limit + 1)
    ]
    errors = list(Draft202012Validator(original).iter_errors(invalid))
    assert len(errors) == 1 and errors[0].validator == "maxItems"
    assert list(errors[0].absolute_path) == [field]
    Draft202012Validator(converted).validate(invalid)
    assert len(json.dumps(invalid).encode()) < request["bounds"]["max_serialized_bytes"]
    spies = _local_validation_spies(monkeypatch, "anthropic_api")
    transport, state = _http_transport("anthropic_api", invalid, wire)
    with pytest.raises(routing.ReviewUnavailable) as caught:
        asyncio.run(transport.run(route=route, request=request))
    _assert_http_body("anthropic_api", route, request, state)
    _assert_local_validation_schemas(spies, original, converted)
    assert request == before
    assert str(caught.value) == "review_result_invalid"
    assert caught.value.failure.kind == "response_validation"


@pytest.mark.parametrize("adapter", (*HTTP_ADAPTERS, "claude"))
@pytest.mark.parametrize("stage", ("dossier", "comparison"))
def test_local_validators_check_delivery_then_expanded_canonical_schema(
    tmp_path, assets, wire, monkeypatch, prepared_only, adapter, stage,
):
    route = _route(tmp_path, adapter, wire)
    request, raw = _stage_case(route, stage, assets)
    canonical = deepcopy(request["response_schema"])
    _, original = delivery_content(request)
    converted = provider_schema(original, adapter=adapter)
    value = delivery_result(raw, request)
    # Install after fixture construction so calls can only be response validators.
    spies = _local_validation_spies(monkeypatch, adapter)
    if adapter == "claude":
        fake, reaped = Fake(reply(value)), []

        async def reap(pid, **kwargs):
            reaped.append(pid)

        monkeypatch.setattr(claude_adapter, "_claude_query", fake.query)
        monkeypatch.setattr(facade, "_reap_owned_child", reap)
        transport = ClaudeReviewTransport(transport=fake, test_only=True)
    else:
        transport, state = _http_transport(adapter, value, wire)
    result = asyncio.run(transport.run(route=route, request=request))
    assert result.status == "completed" and result.raw_value == raw
    _assert_local_validation_schemas(spies, original, converted, canonical)
    assert request["response_schema"] == canonical
    if adapter == "claude":
        assert len(fake.calls) == fake.closed == fake.stream_closed == 1
        assert reaped == [987654] and not Path(fake.calls[0]["options"].cwd).exists()
    else:
        _assert_http_body(adapter, route, request, state)


@pytest.mark.parametrize("stage", ("dossier", "comparison"))
@pytest.mark.parametrize("invalid_output", (False, True))
def test_claude_fake_sdk_preserves_wire_and_local_contract(
    tmp_path, assets, wire, monkeypatch, prepared_only, stage, invalid_output,
):
    """Hypothetical control-gate removal, not evidence of live CLI support."""
    route = _route(tmp_path, "claude", wire)
    request, raw = _stage_case(route, stage, assets)
    before = deepcopy(request)
    value = (_violating_moved_constraint(request, raw, "claude") if invalid_output
             else delivery_result(raw, request))
    fake, reaped = Fake(reply(value)), []

    async def reap(pid, **kwargs):
        reaped.append(pid)

    monkeypatch.setattr(claude_adapter, "_claude_query", fake.query)
    monkeypatch.setattr(facade, "_reap_owned_child", reap)
    transport = ClaudeReviewTransport(transport=fake, test_only=True)
    if invalid_output:
        with pytest.raises(routing.ReviewUnavailable) as caught:
            asyncio.run(transport.run(route=route, request=request))
    else:
        result = asyncio.run(transport.run(route=route, request=request))
        assert result.status == "completed" and result.raw_value == raw
    assert len(fake.calls) == fake.closed == fake.stream_closed == 1
    options = fake.calls[0]["options"]
    assert options.output_format == dict(type="json_schema",
        schema=provider_schema(delivery_content(request)[1], adapter="claude"))
    assert options.system_prompt == request["system"] and options.tools == options.allowed_tools == []
    assert options.model == route.provenance.model and options.effort == "high"
    assert options.max_budget_usd == 10.0
    assert reaped == [987654] and not Path(options.cwd).exists()
    assert request == before
    if invalid_output:
        assert str(caught.value) == "review_result_invalid"
