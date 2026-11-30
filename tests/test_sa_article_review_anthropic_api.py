"""Offline Anthropic boundary tests with real SDK serialization and synthetic data."""

import asyncio
import base64
from copy import deepcopy
from dataclasses import replace
import importlib
from importlib.metadata import version
import io
import json
import socket
from types import SimpleNamespace

from anthropic import APITimeoutError, AsyncAnthropic, omit
from anthropic.resources.messages import AsyncMessages
from anthropic.types import Message
from PIL import Image
import pytest

from src.sa import article_review_route as routing
from src.sa.article_review_delivery import wire_output_limit
from src.sa.article_review_wire_schema import provider_schema
from src.sa.article_review_transport import run_review_transport
from tests.sa_review_delivery_fixtures import canonical_result, delivery_content, delivery_result
from tests.test_sa_article_review_route import (
    CHANNELS, ceiling, context, private_config, request as synthetic_request,
)
from tests.test_sa_article_review_dossiers import (
    assets, make_article, prepare, raw_result, request as dossier_request, snapshot, validate,
)
from tests.test_sa_article_review_decisions import build, packet_for, result as comparison_result


def api():
    assert importlib.util.find_spec("src.auth_drivers.article_review_anthropic_api"), "missing Task11 adapter"
    return importlib.import_module("src.auth_drivers.article_review_anthropic_api")


def response(raw, model="claude-sonnet-5-5", *, request=None):
    if request is not None:
        raw = delivery_result(raw, request)
    return Message.model_validate(dict(
        id="msg_fixture", type="message", role="assistant", model=model,
        stop_reason="tool_use", stop_sequence=None,
        content=[dict(type="tool_use", id="tool_fixture", name="emit_article_review", input=raw)],
        usage=dict(input_tokens=123, output_tokens=45,
                   cache_creation_input_tokens=0, cache_read_input_tokens=0)))


class FakeClient:
    """A constructor/POST sink only; AsyncMessages.create remains installed code."""

    def __init__(self, reply):
        self.reply = reply
        self.options, self.calls = [], []
        self.closed = 0
        self.action = self.close_action = None
        self.messages = AsyncMessages(self)

    def __call__(self, **options):
        self.options.append(options)
        return self

    async def forbidden(self, *args, **kwargs):
        pytest.fail("unexpected SDK operation")

    get = patch = put = delete = get_api_list = forbidden

    async def post(self, path, **kwargs):
        self.calls.append((path, kwargs))
        return await self.action() if self.action else self.reply

    async def close(self):
        self.closed += 1
        if self.close_action:
            await self.close_action()


def case(tmp_path, stage="dossier", model="claude-sonnet-5-5", effort="high"):
    ctx = context(tmp_path, CHANNELS[1])
    ctx["route_store"].set("sa_article_classification", "anthropic", model, effort)
    ctx["admission_records"][0]["pairing"].update(model=model, effort=effort)
    route = routing.resolve_review_route(**ctx)
    req = synthetic_request(stage, route=route)
    return route, req, canonical_result(req)


def admitted(route, req):
    return routing.admit_review_payload(route, request=req, ceiling=ceiling(route, req))


def invoke(route, req, fake):
    return asyncio.run(api().AnthropicReviewTransport(client=fake, test_only=True).run(
        route=route, request=admitted(route, req)))


@pytest.fixture
def collection_offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("collection tests must not construct a real client or use the network")

    monkeypatch.setattr(AsyncAnthropic, "__init__", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)


def collection_response(raw, req, total, delivery="tool"):
    reply = response(raw, request=req)
    answer = reply.content[0].model_dump(exclude_none=True)
    if delivery == "text_json":
        answer = dict(type="text", text=json.dumps(answer["input"]))
        reply.stop_reason = "end_turn"
    reasoning = [dict(type="thinking", thinking="reason", signature="sig") if i % 2 == 0
                 else dict(type="redacted_thinking", data="redacted") for i in range(total - 1)]
    return Message.model_validate({**reply.model_dump(), "content": reasoning + [answer]})


@pytest.mark.usefixtures("collection_offline")
@pytest.mark.parametrize("stage,delivery", [
    ("dossier", "tool"), ("comparison", "tool"), ("comparison", "text_json"),
])
@pytest.mark.parametrize("total", [64, 65, 71, 500, 4096])
def test_content_collection_preserves_last_answer(tmp_path, stage, delivery, total):
    route, req, raw = case(tmp_path, stage)
    reply = collection_response(raw, req, total, delivery)
    fake = FakeClient(reply)
    result = invoke(route, req, fake)
    assert len(reply.content) == total
    assert result.status == "completed" and result.raw_value == raw
    assert result.provenance == route.provenance and result.provider_request_id == "msg_fixture"
    assert result.usage.input_tokens == 123 and result.usage.output_tokens == 45
    assert result.delivery == (delivery if stage == "comparison" else None)
    assert len(fake.calls) == len(fake.options) == fake.closed == 1


@pytest.mark.usefixtures("collection_offline")
@pytest.mark.parametrize("stage,delivery", [
    ("dossier", "tool"), ("comparison", "tool"), ("comparison", "text_json"),
])
def test_content_collection_over_4096_rejected(tmp_path, stage, delivery):
    route, req, raw = case(tmp_path, stage)
    fake = FakeClient(collection_response(raw, req, 4097, delivery))
    with pytest.raises(routing.ReviewUnavailable) as caught:
        invoke(route, req, fake)
    assert caught.value.failure.detail == "anthropic_content_shape"
    assert len(fake.calls) == fake.closed == 1


@pytest.mark.usefixtures("collection_offline")
@pytest.mark.parametrize("stage", ["dossier", "comparison"])
@pytest.mark.parametrize("fault,detail", [
    ("block", "anthropic_item_type"), ("status", "anthropic_stop_reason"),
    ("tool", "anthropic_tool_shape"), ("duplicate", "anthropic_tool_shape"),
    ("missing", "anthropic_tool_missing"), ("thinking_order", "anthropic_thinking_order"),
    ("text_order", "anthropic_text_order"), ("model", "model_mismatch"),
    ("usage", "usage_over_limit"), ("reasoning_bytes", "output_bytes"),
    ("answer_bytes", "output_bytes"), ("metadata_bytes", "output_bytes"),
    ("container_shape", "anthropic_content_shape"),
])
def test_content_collection_retains_validation_past_64(tmp_path, stage, fault, detail):
    route, req, raw = case(tmp_path, stage)
    reply = collection_response(raw, req, 71)
    limit = wire_output_limit(stage, req["bounds"]["max_serialized_bytes"])
    if fault == "block": reply.content[64].type = "unknown"
    elif fault == "status": reply.stop_reason = "unknown"
    elif fault == "tool":
        reply.content[-1].name = "unauthorized"
        if stage == "comparison": detail = "anthropic_unexpected_tool"
    elif fault == "duplicate": reply.content.insert(-1, deepcopy(reply.content[-1]))
    elif fault == "missing": reply.content.pop()
    elif fault == "thinking_order": reply.content.append(deepcopy(reply.content[64]))
    elif fault == "text_order":
        reply.content += Message.model_validate({**reply.model_dump(),
            "content": [dict(type="text", text="trailing")]}).content
    elif fault == "model": reply.model = "claude-opus-5-5"
    elif fault == "usage": reply.usage.output_tokens = req["generation"]["parameters"]["max_output_tokens"] + 1
    elif fault == "reasoning_bytes": reply.content[64].thinking = "x" * (limit + 1)
    elif fault == "answer_bytes": reply.content[-1].input["extra"] = "x" * (limit + 1)
    elif fault == "metadata_bytes": reply.content[-1].id = "x" * 4097
    elif fault == "container_shape": reply.content = tuple(reply.content)
    fake = FakeClient(reply)
    with pytest.raises(routing.ReviewUnavailable) as caught:
        invoke(route, req, fake)
    assert caught.value.failure.detail == detail
    assert len(fake.calls) == fake.closed == 1


@pytest.mark.usefixtures("collection_offline")
@pytest.mark.parametrize("reason,status", [("refusal", "refused"), ("max_tokens", "incomplete")])
def test_content_collection_does_not_promote_nonfinal_status(tmp_path, reason, status):
    route, req, raw = case(tmp_path)
    reply = collection_response(raw, req, 501)
    reply.content.pop()
    reply.stop_reason = reason
    fake = FakeClient(reply)
    result = invoke(route, req, fake)
    assert result.status == status and result.raw_json is None
    assert result.refusal == (reason == "refusal")
    assert len(fake.calls) == fake.closed == 1


@pytest.mark.parametrize("stage,count", [("dossier", 18), ("comparison", 27)])
def test_anthropic_payload_has_all_image_bytes_and_closed_result(tmp_path, assets, stage, count):
    mod = api()
    route, _, _ = case(tmp_path)
    assert route.provenance.sdk_version == version("anthropic")
    articles, dossiers, requests, raws = [], [], [], []
    for i in range(1 if stage == "dossier" else 3):
        article = make_article(count if stage == "dossier" else 9,
                               body="FULL ORIGINAL " + "x" * 72500 + " ORIGINAL TAIL")
        article = article.model_copy(update={"article_id": f"a{i}",
            "images": tuple(ref.model_copy(update={"id": f"a{i}{ref.id}"}) for ref in article.images)})
        images = prepare(article, assets)
        generation = routing.review_generation(route, stage="dossier", max_output_tokens=8192)
        req = dossier_request(article, images, assets, generation)
        raw = raw_result(req, article, images)
        raw["claims"][0]["evidence"][0].update(end=13, quote="FULL ORIGINAL")
        refs = raw["claims"][0]["evidence"][:1] + [
            dict(kind="image", source_version_sha256=req["source_version_sha256"], **im)
            for im in images.image_versions]
        raw["claims"] = [{**raw["claims"][0], "id": f"c{j // 16 + 1}", "evidence": refs[j:j + 16]}
                         for j in range(0, len(refs), 16)]
        articles.append(article)
        dossiers.append(validate(raw, article, images, generation))
        requests.append(req)
        raws.append(raw)
    if stage == "dossier":
        req, raw = requests[0], raws[0]
    else:
        packet = packet_for(tuple(articles))
        req = build(packet, tuple(dossiers), assets)
        req["generation"] = routing.review_generation(route, stage="comparison", max_output_tokens=8192)
        raw = comparison_result(packet, tuple(dossiers))
        raw["abstentions"] = []
    before = snapshot(assets.root)
    fake = FakeClient(response(raw, request=req))
    result = asyncio.run(run_review_transport(route=route, request=req, ceiling=ceiling(route, req),
        transport=mod.AnthropicReviewTransport(client=fake, test_only=True), test_only=True))
    assert result.raw_value == raw and result.status == "completed" and not result.refusal
    assert result.provenance == route.provenance and result.provider_request_id == "msg_fixture"
    assert result.usage.model_dump() == dict(input_tokens=123, output_tokens=45, image_tokens=None, cost_usd=None)
    assert len(fake.calls) == len(fake.options) == fake.closed == 1
    path, call = fake.calls[0]
    assert path == "/v1/messages" and call["cast_to"] is Message and call["stream"] is False
    body = {k: v for k, v in call["body"].items() if v is not omit}
    assert set(body) == {"model", "system", "messages", "tools", "tool_choice", "max_tokens", "output_config", "stream"}
    assert body["model"] == route.provenance.model and body["max_tokens"] == 8192
    assert body["output_config"] == {"effort": "high"} and body["stream"] is False
    assert body["system"] == req["system"]
    assert body["tool_choice"] == dict(type="auto", disable_parallel_tool_use=True)
    assert len(body["tools"]) == 1
    tool = body["tools"][0]
    assert set(tool) == {"name", "description", "input_schema"} | ({"strict"} if stage == "dossier" else set())
    assert tool["name"] == "emit_article_review" and tool.get("strict") is (True if stage == "dossier" else None)
    projected, schema = delivery_content(req)
    assert tool["input_schema"] == provider_schema(schema, adapter="anthropic_api")
    assert len(body["messages"]) == 1 and body["messages"][0]["role"] == "user"
    content = body["messages"][0]["content"]
    assert len(content) == len(projected)
    assert sum(b["type"] == "image" for b in content) == count
    for original, sent in zip(projected, content):
        if original["type"] == "text":
            assert sent == dict(type="text", text=original["text"])
        else:
            assert set(sent) == {"type", "source"} and sent["type"] == "image"
            source = sent["source"]
            assert set(source) == {"type", "media_type", "data"}
            assert source["type"] == "base64" and source["media_type"] == "image/png"
            pixels = base64.b64decode(source["data"], validate=True)
            assert pixels == original["data"]
            with Image.open(io.BytesIO(pixels)) as image:
                assert image.format == "PNG" and image.mode == "RGBA"
    assert "ORIGINAL TAIL" in content[0]["text"]
    assert req["generation"]["credential_reference"] not in json.dumps(body)
    assert snapshot(assets.root) == before
    if stage == "comparison":
        for group in ("event_stock_relations", "rejected_stock_roles", "alternatives"):
            name = schema["properties"][group]["items"]["$ref"].rsplit("/", 1)[-1]
            assert "counterclaim_assessments" in tool["input_schema"]["$defs"][name]["required"]


def test_pinned_auth_options_and_no_ambient_account(tmp_path, monkeypatch):
    import httpx2

    route, req, raw = case(tmp_path)
    route = route.model_copy(update={"receipt": route.receipt.model_copy(update={"status": "live_passed"})})
    monkeypatch.setenv("ANTHROPIC_API_KEY", "other-synthetic-key")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "other-synthetic-bearer")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://invalid.example")
    monkeypatch.setenv("ANTHROPIC_CUSTOM_HEADERS", "authorization: Bearer other\nx-api-key: other\nx-app-ambient: untrusted")
    calls, clients = [], []

    def handle(sent):
        calls.append(sent)
        return httpx2.Response(200, json=response(raw, request=req).model_dump(mode="json"))

    def factory(**options):
        assert options["max_retries"] == 0 and options["timeout"] == route.timeout_s
        assert options["_strict_response_validation"] is True
        assert options["credentials"] is None
        assert options["config"] is None
        assert options["profile"] is None
        client = AsyncAnthropic(**options, http_client=httpx2.AsyncClient(
            transport=httpx2.MockTransport(handle), trust_env=False))
        clients.append(client)
        return client

    result = asyncio.run(api().AnthropicReviewTransport(client=factory).run(
        route=route, request=admitted(route, req)))
    assert result.status == "completed" and result.raw_value == raw
    assert len(calls) == len(clients) == 1 and clients[0].is_closed()
    sent = calls[0]
    assert str(sent.url) == "https://api.anthropic.com/v1/messages"
    assert sent.headers.get_list("authorization") == ["Bearer synthetic-key"]
    assert "x-api-key" not in sent.headers
    assert "x-app-ambient" not in sent.headers
    assert "other-synthetic" not in str(sent.headers)


@pytest.mark.parametrize("fault", ["no_fake", "real_factory", "normal_fixture", "request_flag", "wrong_channel",
                                    "wire_changed", "tokens_changed", "unsupported", "sdk_changed", "schema_changed"])
def test_unadmitted_calls_never_construct_client(tmp_path, fault, monkeypatch):
    mod = api()
    route, req, raw = case(tmp_path)
    if fault == "wrong_channel":
        route = routing.resolve_review_route(**context(tmp_path / "other", CHANNELS[0]))
        req = synthetic_request(route=route)
    bound = admitted(route, req)
    fake = FakeClient(response(raw, request=req))
    kwargs = dict(client=fake, test_only=True)
    if fault == "no_fake": kwargs.pop("client")
    elif fault == "real_factory": kwargs["client"] = AsyncAnthropic
    elif fault in ("normal_fixture", "request_flag"):
        kwargs["test_only"] = False
        if fault == "request_flag": bound["test_only"] = True
    elif fault == "wire_changed": bound["content"][0]["text"] += "changed"
    elif fault == "tokens_changed": bound["generation"]["parameters"]["max_output_tokens"] -= 1
    elif fault == "unsupported": monkeypatch.setattr(mod, "SUPPORTED_PARAMETERS", frozenset({"effort"}))
    elif fault == "sdk_changed": monkeypatch.setattr(routing, "version", lambda _: "different-version")
    elif fault == "schema_changed": bound["response_schema"]["additionalProperties"] = True
    with pytest.raises(routing.ReviewUnavailable):
        asyncio.run(mod.AnthropicReviewTransport(**kwargs).run(route=route, request=bound))
    assert fake.calls == fake.options == [] and fake.closed == 0


@pytest.mark.parametrize("effort", ["low", "medium", "high", "xhigh", "max"])
def test_exact_effort_maps_to_sdk(tmp_path, effort):
    route, req, raw = case(tmp_path, effort=effort)
    fake = FakeClient(response(raw, request=req))
    invoke(route, req, fake)
    assert fake.calls[0][1]["body"]["output_config"] == {"effort": effort}


@pytest.mark.parametrize("fault", ["unknown_model", "unsupported_effort", "model_token_limit"])
def test_model_capability_rejects_unenforceable_controls(tmp_path, fault, monkeypatch):
    mod = api()
    if fault == "unknown_model":
        with pytest.raises(routing.ReviewUnavailable, match="review_route_unavailable"):
            case(tmp_path, model="fixture-unregistered")
        return
    model = "claude-sonnet-5-5"
    route, req, raw = case(tmp_path, model=model)
    if fault == "unsupported_effort":
        from src.model_capabilities import capability_for
        cap = replace(capability_for(model), effort_options=("low",))
        monkeypatch.setattr(mod, "capability_for", lambda _: cap)
    if fault == "model_token_limit":
        limits = route.receipt.limits.model_copy(update={"max_output_tokens": 200000})
        route = route.model_copy(update={"receipt": route.receipt.model_copy(update={"limits": limits})})
        req["generation"] = routing.review_generation(route, stage="dossier", max_output_tokens=128001)
    fake = FakeClient(response(raw, model, request=req))
    with pytest.raises(routing.ReviewUnavailable, match="review_controls_unsupported"):
        invoke(route, req, fake)
    assert fake.calls == fake.options == []


@pytest.mark.parametrize("stage", ["dossier", "comparison"])
@pytest.mark.parametrize("fault", ["extra", "nested_extra", "missing", "wrong_stage", "host_version_field", "array",
                                    "string_json", "nan", "utf8_overflow", "secret_echo"])
def test_result_requires_exact_closed_schema_without_repair(tmp_path, stage, fault):
    route, req, raw = case(tmp_path, stage)
    reply = response(raw, request=req)
    value = reply.content[0].input
    if fault == "extra": value["action"] = "write"
    elif fault == "nested_extra":
        if stage == "dossier": value["coverage"]["action"] = "write"
        else: value["abstentions"] = [dict(target_ref="t0", reason_code="other", reason="Unclear.",
            missing_evidence="Missing source detail.", evidence=[], action="write")]
    elif fault == "missing": del value["coverage" if stage == "dossier" else "stock_relations"]
    elif fault == "wrong_stage": value = {"schema_version": 1, "article_id": "a1"}
    elif fault == "host_version_field": value["schema_version"] = True
    elif fault == "array": value = []
    elif fault == "string_json": value = json.dumps(value)
    elif fault == "nan": value["schema_version"] = float("nan")
    elif fault == "utf8_overflow": value["extra"] = "\u4e2d" * (req["bounds"]["max_serialized_bytes"] // 3 + 1)
    elif fault == "secret_echo":
        if stage == "dossier": value["named_subjects"] = [{"id": "s1", "name": "synthetic-key"}]
        else: value["coverage"] = ["synthetic-key"]
    reply.content[0].input = value
    fake = FakeClient(reply)
    with pytest.raises(routing.ReviewUnavailable) as caught:
        invoke(route, req, fake)
    assert str(caught.value).startswith("review_") and len(str(caught.value)) < 80
    assert "synthetic-key" not in str(caught.value)
    assert len(fake.calls) == fake.closed == 1


@pytest.mark.parametrize("fault", ["foreign_tool", "server_tool", "two_results", "missing_result", "end_turn",
    "missing_stop", "wrong_role", "non_message", "tool_caller", "id_secret", "tool_refusal", "trailing_text",
    "container", "stop_details", "stop_sequence", "citations", "content_overflow", "too_many_blocks"])
def test_nonfinal_ambiguous_or_unauthorized_response_rejected(tmp_path, fault):
    route, req, raw = case(tmp_path)
    reply = response(raw, request=req)
    if fault == "foreign_tool": reply.content[0].name = "write"
    elif fault == "server_tool": reply.content[0].type = "server_tool_use"
    elif fault == "two_results": reply.content.append(deepcopy(reply.content[0]))
    elif fault == "missing_result": reply.content = []
    elif fault == "end_turn": reply.stop_reason = "end_turn"
    elif fault == "missing_stop": reply.stop_reason = None
    elif fault == "wrong_role": reply.role = "user"
    elif fault == "non_message": reply = SimpleNamespace(content=reply.content)
    elif fault == "tool_caller": reply.content[0].caller = SimpleNamespace(type="code_execution_20260521")
    elif fault == "id_secret": reply.id = "synthetic-key"
    elif fault == "tool_refusal": reply.stop_reason = "refusal"
    elif fault == "trailing_text": reply.content += Message.model_validate({**reply.model_dump(), "content": [dict(type="text", text="more")]}).content
    elif fault == "container": reply.container = SimpleNamespace(id="remote")
    elif fault == "stop_details": reply.stop_details = SimpleNamespace(type="refusal", reason="private")
    elif fault == "stop_sequence": reply.stop_sequence = "unexpected"
    elif fault == "citations":
        text = Message.model_validate({**reply.model_dump(), "content": [dict(type="text", text="note")]}).content[0]
        text.citations = [SimpleNamespace(type="web_search_result_location")]
        reply.content.insert(0, text)
    elif fault == "content_overflow":
        reply.content = Message.model_validate({**reply.model_dump(), "content": [dict(type="thinking",
            thinking="x" * (req["bounds"]["max_serialized_bytes"] + 1), signature="sig")]}).content + reply.content
    elif fault == "too_many_blocks":
        reply.content = Message.model_validate({**reply.model_dump(), "content": [dict(type="text", text="")]}).content * 4096 + reply.content
    fake = FakeClient(reply)
    with pytest.raises(routing.ReviewUnavailable):
        invoke(route, req, fake)
    assert len(fake.calls) == fake.closed == 1


@pytest.mark.parametrize("reason,status", [("refusal", "refused"), ("max_tokens", "incomplete"),
    ("model_context_window_exceeded", "incomplete"), ("pause_turn", "incomplete"), ("stop_sequence", "incomplete")])
def test_anthropic_refusal_timeout_no_retry(tmp_path, reason, status):
    route, req, raw = case(tmp_path)
    reply = response(raw, request=req)
    reply.stop_reason, reply.content, reply.usage = reason, [], None
    fake = FakeClient(reply)
    result = invoke(route, req, fake)
    assert result.status == status and result.raw_json is None and result.refusal == (status == "refused")
    assert all(v is None for v in result.usage.model_dump().values())
    assert len(fake.calls) == fake.closed == 1


@pytest.mark.parametrize("stage", ["dossier", "comparison"])
@pytest.mark.parametrize("reason", ["tool_use", "refusal", "max_tokens"])
@pytest.mark.parametrize("observed", [None, "", "claude-opus-5-5", "claude-sonnet-5-5-unreviewed",
                                      "claude-sonnet-5-5-20261020", "synthetic-key"])
def test_observed_model_must_match_before_any_provenance(tmp_path, stage, reason, observed):
    route, req, raw = case(tmp_path, stage)
    reply = response(raw, request=req)
    reply.model, reply.stop_reason = observed, reason
    if reason != "tool_use": reply.content = []
    fake = FakeClient(reply)
    with pytest.raises(routing.ReviewUnavailable) as caught:
        asyncio.run(run_review_transport(route=route, request=req, ceiling=ceiling(route, req),
            transport=api().AnthropicReviewTransport(client=fake, test_only=True), test_only=True))
    assert str(caught.value) == "review_transport_failed"
    assert len(fake.calls) == fake.closed == 1


def test_pinned_unregistered_snapshot_is_not_a_new_route(tmp_path):
    with pytest.raises(routing.ReviewUnavailable, match="review_route_unavailable"):
        case(tmp_path, model="claude-sonnet-5-5-20261019")


@pytest.mark.parametrize("field,value", [("input_tokens", -1), ("input_tokens", True),
    ("output_tokens", "45"), ("output_tokens", 8193), ("cache_read_input_tokens", -1)])
def test_usage_is_strict_and_output_token_bound_is_independent(tmp_path, field, value):
    route, req, raw = case(tmp_path)
    reply = response(raw, request=req)
    setattr(reply.usage, field, value)
    fake = FakeClient(reply)
    with pytest.raises(routing.ReviewUnavailable): invoke(route, req, fake)
    assert len(fake.calls) == fake.closed == 1


@pytest.mark.parametrize("cached,expected", [(5, 135), (None, None)])
def test_usage_includes_cache_or_stays_unknown(tmp_path, cached, expected):
    route, req, raw = case(tmp_path)
    reply = response(raw, request=req)
    reply.usage.cache_read_input_tokens, reply.usage.cache_creation_input_tokens = cached, 7
    result = invoke(route, req, FakeClient(reply))
    assert result.usage.input_tokens == expected and result.usage.output_tokens == 45
    assert result.usage.cost_usd is result.usage.image_tokens is None


@pytest.mark.parametrize("kind", ["timeout", "sdk_timeout", "provider_error", "cancel", "close_error", "close_timeout"])
def test_bounded_lifecycle_and_redaction(tmp_path, monkeypatch, kind):
    mod = api()
    monkeypatch.setattr(mod, "CLEANUP_TIMEOUT_S", 0.02)
    route, req, raw = case(tmp_path)
    route = route.model_copy(update={"timeout_s": 0.03})
    fake = FakeClient(response(raw, request=req))
    cancelled = []

    async def action():
        if kind == "sdk_timeout": raise APITimeoutError(request=SimpleNamespace())
        if kind == "provider_error": raise RuntimeError("synthetic-key private-provider-error")
        if kind == "cancel": raise asyncio.CancelledError()
        try:
            await asyncio.sleep(20)
        finally:
            cancelled.append(True)

    async def close_action():
        if kind == "close_error": raise RuntimeError("synthetic-key private-close-error")
        await asyncio.sleep(20)

    if kind.startswith("close"): fake.close_action = close_action
    else: fake.action = action
    error = asyncio.CancelledError if kind == "cancel" else routing.ReviewUnavailable
    with pytest.raises(error) as caught: invoke(route, req, fake)
    if kind != "cancel":
        expected = ("review_timeout" if "timeout" in kind and not kind.startswith("close") else
                    "review_cleanup_failed" if kind.startswith("close") else "review_transport_failed")
        assert str(caught.value) == expected
    assert len(fake.calls) == fake.closed == 1
    if kind == "timeout": assert cancelled == [True]


def test_admitted_stage_and_bound_are_snapshotted_before_await(tmp_path):
    route, req, raw = case(tmp_path)
    fake = FakeClient(response(raw, request=req))
    bound = admitted(route, req)

    async def action():
        bound["stage"] = "comparison"
        bound["bounds"]["max_serialized_bytes"] = 1
        return fake.reply

    fake.action = action
    result = asyncio.run(api().AnthropicReviewTransport(client=fake, test_only=True).run(route=route, request=bound))
    assert result.raw_value == raw


@pytest.mark.parametrize("kind", ["tool_input", "text", "thinking", "redacted_thinking"])
def test_malformed_blocks_never_warn_or_succeed(tmp_path, kind, recwarn):
    route, req, raw = case(tmp_path)
    reply = response(raw, request=req)
    if kind == "tool_input":
        reply.content[0].input = "synthetic-key private-response"
    else:
        block = {"text": dict(type="text", text="note"),
                 "thinking": dict(type="thinking", thinking="note", signature="sig"),
                 "redacted_thinking": dict(type="redacted_thinking", data="opaque")}[kind]
        prefix = Message.model_validate({**reply.model_dump(), "content": [block]}).content[0]
        setattr(prefix, "data" if kind == "redacted_thinking" else kind, {"private": "synthetic-key"})
        reply.content.insert(0, prefix)
    with pytest.raises(routing.ReviewUnavailable):
        invoke(route, req, FakeClient(reply))
    from src.auth_drivers.sdk_compatibility import SdkUnverifiedWarning
    assert all(w.category is SdkUnverifiedWarning and str(w.message).startswith("sdk_unverified: anthropic ") for w in recwarn)


@pytest.mark.parametrize("kind", ["text", "thinking", "redacted_thinking"])
def test_bounded_auxiliary_content_is_not_returned(tmp_path, kind):
    route, req, raw = case(tmp_path)
    payload = response(raw, request=req).model_dump()
    block = {"text": dict(type="text", text="PRIVATE commentary"),
             "thinking": dict(type="thinking", thinking="PRIVATE", signature="signature"),
             "redacted_thinking": dict(type="redacted_thinking", data="PRIVATE")}[kind]
    payload["content"].insert(0, block)
    result = invoke(route, req, FakeClient(Message.model_validate(payload)))
    assert result.raw_value == raw and "PRIVATE" not in result.model_dump_json()


@pytest.mark.parametrize("where", ["dispatch", "close", "external_cancel"])
def test_cancellation_and_resistant_cleanup_are_bounded(tmp_path, monkeypatch, where):
    mod = api()
    monkeypatch.setattr(mod, "CLEANUP_TIMEOUT_S", 0.02)
    route, req, raw = case(tmp_path)
    route = route.model_copy(update={"timeout_s": 0.03})
    fake = FakeClient(response(raw, request=req))

    async def run():
        release, started, cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def resistant():
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                await release.wait()

        if where == "close": fake.close_action = resistant
        else: fake.action = resistant
        task = asyncio.create_task(mod.AnthropicReviewTransport(client=fake, test_only=True).run(
            route=route, request=admitted(route, req)))
        try:
            await asyncio.wait_for(started.wait(), 0.2)
            if where == "external_cancel":
                task.cancel()
                with pytest.raises(asyncio.CancelledError): await asyncio.wait_for(task, 0.5)
            else:
                with pytest.raises(routing.ReviewUnavailable, match="review_timeout|review_cleanup_failed"):
                    await asyncio.wait_for(task, 0.5)
            await asyncio.wait_for(cancelled.wait(), 0.2)
            assert len(fake.calls) == fake.closed == 1
        finally:
            release.set()
            await asyncio.sleep(0)
            await asyncio.sleep(0)
        assert not [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]

    asyncio.run(run())


@pytest.mark.parametrize("fault", ["foreign_partial", "two_partial", "toolset", "web_usage", "bad_stop"])
def test_noncompleted_results_do_not_hide_tool_authority(tmp_path, fault):
    route, req, raw = case(tmp_path)
    reply = response(raw, request=req)
    reply.stop_reason = "max_tokens"
    if fault == "foreign_partial": reply.content[0].name = "fetch"
    elif fault == "two_partial": reply.content.append(deepcopy(reply.content[0]))
    elif fault == "toolset": reply.content[0].toolset_name = "research"
    elif fault == "web_usage": reply.usage.server_tool_use = SimpleNamespace(web_fetch_requests=1, web_search_requests=0)
    elif fault == "bad_stop": reply.stop_reason = "invented"
    fake = FakeClient(reply)
    with pytest.raises(routing.ReviewUnavailable): invoke(route, req, fake)
    assert len(fake.calls) == fake.closed == 1


def test_partial_result_never_becomes_success(tmp_path):
    route, req, raw = case(tmp_path)
    reply = response(raw, request=req)
    reply.stop_reason, reply.content[0].input = "max_tokens", {"schema_version": 1}
    result = invoke(route, req, FakeClient(reply))
    assert result.status == "incomplete" and result.raw_json is None


def test_default_factory_not_reached_under_fixture_admission(tmp_path, monkeypatch):
    mod = api()
    route, req, _ = case(tmp_path)

    def forbidden(**options):
        pytest.fail("real factory reached")

    monkeypatch.setattr(mod, "AsyncAnthropic", forbidden)
    with pytest.raises(routing.ReviewUnavailable, match="^review_live_admission_required$"):
        asyncio.run(mod.AnthropicReviewTransport().run(route=route, request=admitted(route, req)))
