"""Synthetic-only Responses boundary tests; the installed serializer stays real."""

import asyncio
import base64
from copy import deepcopy
import importlib
from importlib.metadata import version
import io
import json
from types import SimpleNamespace

from PIL import Image
import pytest
from openai import APITimeoutError, AsyncOpenAI, omit
from openai.resources.responses import AsyncResponses
from openai.types.responses import Response
from openai.types.responses.response_reasoning_item import ResponseReasoningItem

from src.sa import article_review_route as routing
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
    assert importlib.util.find_spec("src.auth_drivers.article_review_openai_api"), "missing Task10 adapter"
    return importlib.import_module("src.auth_drivers.article_review_openai_api")


def response(raw, *, request=None):
    if request is not None:
        raw = delivery_result(raw, request)
    return Response.model_construct(
        id="resp_fixture", object="response", created_at=1.0, model="gpt-6-luna",
        status="completed", error=None, incomplete_details=None,
        output=[dict(type="message", id="msg_fixture", role="assistant", status="completed",
                     content=[dict(type="output_text", text=json.dumps(raw), annotations=[])])],
        usage=dict(input_tokens=123, output_tokens=45, total_tokens=168,
                   input_tokens_details=dict(cached_tokens=0, cache_write_tokens=0),
                   output_tokens_details=dict(reasoning_tokens=9)),
        parallel_tool_calls=False, tool_choice="none", tools=[],
    )


class FakeClient:
    """Client factory and fake HTTP boundary, not a replacement payload builder."""

    def __init__(self, reply):
        self.reply = reply
        self.options = []
        self.calls = []
        self.closed = 0
        self.action = None
        self.close_action = None
        self.responses = AsyncResponses(self)

    def __call__(self, **options):
        self.options.append(options)
        return self

    async def forbidden(self, *args, **kwargs):
        pytest.fail("unexpected SDK operation or fallback")

    get = patch = put = delete = get_api_list = forbidden

    async def post(self, path, **kwargs):
        self.calls.append((path, kwargs))
        if self.action:
            return await self.action()
        return self.reply

    async def close(self):
        self.closed += 1
        if self.close_action:
            await self.close_action()


def admitted(route, req):
    return routing.admit_review_payload(route, request=req, ceiling=ceiling(route, req))


def invoke(route, req, fake, *, test_only=True):
    return asyncio.run(api().OpenAIReviewTransport(client=fake, test_only=test_only).run(
        route=route, request=admitted(route, req)))


def small_case(tmp_path, stage="dossier"):
    route = routing.resolve_review_route(**context(tmp_path))
    req = synthetic_request(stage, route=route)
    return route, req, canonical_result(req)


@pytest.mark.parametrize("stage,count", [("dossier", 18), ("comparison", 27)])
def test_openai_payload_has_all_image_bytes_and_strict_schema(tmp_path, assets, stage, count):
    mod = api()
    route = routing.resolve_review_route(**context(tmp_path))
    assert route.provenance.sdk_version == version("openai")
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
    transport = mod.OpenAIReviewTransport(client=fake, test_only=True)
    output = asyncio.run(run_review_transport(route=route, request=req, ceiling=ceiling(route, req),
                        transport=transport, test_only=True))
    assert output.raw_value == raw and output.status == "completed" and not output.refusal
    assert output.provenance == route.provenance and output.provider_request_id == "resp_fixture"
    assert output.usage.model_dump() == dict(input_tokens=123, output_tokens=45, image_tokens=None, cost_usd=None)
    assert len(fake.calls) == len(fake.options) == fake.closed == 1
    path, call = fake.calls[0]
    assert path == "/responses" and call["cast_to"] is Response and call["stream"] is False
    body = {k: v for k, v in call["body"].items() if v is not omit}
    assert set(body) == {"model", "instructions", "input", "text", "reasoning", "max_output_tokens",
                        "stream", "store", "background", "tools", "tool_choice", "parallel_tool_calls", "truncation"}
    assert body["model"] == "gpt-6-luna"
    assert body["reasoning"] == {"effort": "high"} and body["max_output_tokens"] == 8192
    assert body["instructions"] == req["system"]
    projected, schema = delivery_content(req)
    assert body["text"] == {"format": dict(type="json_schema", name=schema["title"],
                                           strict=True, schema=provider_schema(schema, adapter="openai_api"))}
    assert body["tools"] == [] and body["tool_choice"] == "none"
    assert body["parallel_tool_calls"] is body["store"] is body["background"] is body["stream"] is False
    assert body["truncation"] == "disabled"
    assert len(body["input"]) == 1 and body["input"][0]["role"] == "user"
    content = body["input"][0]["content"]
    assert len(content) == len(projected)
    assert sum(b["type"] == "input_image" for b in content) == count
    for original, sent in zip(projected, content):
        if original["type"] == "text":
            assert sent == dict(type="input_text", text=original["text"])
        else:
            assert set(sent) == {"type", "detail", "image_url"}
            assert sent["type"] == "input_image" and sent["detail"] == "original"
            assert sent["image_url"].startswith("data:image/png;base64,")
            pixels = base64.b64decode(sent["image_url"].split(",", 1)[1], validate=True)
            assert pixels == original["data"]
            with Image.open(io.BytesIO(pixels)) as image:
                assert image.format == "PNG" and image.mode == "RGBA"
    assert "ORIGINAL TAIL" in content[0]["text"]
    assert req["generation"]["credential_reference"] not in json.dumps(body)
    assert snapshot(assets.root) == before
    if stage == "comparison":
        for group in ("event_stock_relations", "rejected_stock_roles", "alternatives"):
            name = schema["properties"][group]["items"]["$ref"].rsplit("/", 1)[-1]
            assert "counterclaim_assessments" in body["text"]["format"]["schema"]["$defs"][name]["required"]


def test_client_options_pin_selected_api_key_destination_timeout_and_retries(tmp_path, monkeypatch):
    route, req, raw = small_case(tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "other-synthetic-key")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://not-a-provider.invalid")
    monkeypatch.setenv("OPENAI_CUSTOM_HEADERS", "authorization: Bearer other-synthetic-key\nx-api-key: other")
    fake = FakeClient(response(raw, request=req))
    invoke(route, req, fake)
    options = fake.options[0]
    assert options["api_key"] == "synthetic-key" and options["base_url"] == "https://api.openai.com/v1"
    assert options["default_headers"]["Authorization"] == "Bearer synthetic-key"
    assert options["default_headers"]["X-Api-Key"] is omit
    assert options["default_headers"]["x-api-key"] is omit
    assert options["max_retries"] == 0 and options["timeout"] == route.timeout_s
    assert options["_strict_response_validation"] is True
    assert all(options[key] == "" for key in ("organization", "project", "admin_api_key", "webhook_secret"))
    assert options["provider"] is options["workload_identity"] is None
    assert fake.calls[0][1]["options"]["timeout"] == route.timeout_s


@pytest.mark.parametrize("fault", ["no_fake", "real_factory", "normal_fixture", "request_flag", "wrong_channel",
                                    "wire_changed", "tokens_changed", "unsupported", "sdk_changed"])
def test_unadmitted_calls_never_construct_client(tmp_path, fault, monkeypatch):
    mod = api()
    route, req, raw = small_case(tmp_path)
    if fault == "wrong_channel":
        route = routing.resolve_review_route(**context(tmp_path, CHANNELS[2]))
        req = synthetic_request(route=route)
    bound = admitted(route, req)
    fake = FakeClient(response(raw, request=req))
    kwargs = dict(client=fake, test_only=True)
    if fault == "no_fake": kwargs.pop("client")
    elif fault == "real_factory": kwargs["client"] = AsyncOpenAI
    elif fault in ("normal_fixture", "request_flag"):
        kwargs["test_only"] = False
        if fault == "request_flag": bound["test_only"] = True
    elif fault == "wire_changed": bound["content"][0]["text"] += "changed"
    elif fault == "tokens_changed": bound["generation"]["parameters"]["max_output_tokens"] -= 1
    elif fault == "unsupported": monkeypatch.setattr(mod, "SUPPORTED_PARAMETERS", frozenset({"effort"}))
    elif fault == "sdk_changed": monkeypatch.setattr(routing, "version", lambda _: "different-version")
    with pytest.raises(routing.ReviewUnavailable):
        asyncio.run(mod.OpenAIReviewTransport(**kwargs).run(route=route, request=bound))
    assert fake.calls == fake.options == [] and fake.closed == 0


@pytest.mark.parametrize("effort", ["low", "medium", "high", "xhigh", "max"])
def test_exact_effort_reaches_installed_sdk_without_substitution(tmp_path, effort):
    ctx = context(tmp_path)
    ctx["route_store"].set("sa_article_classification", "openai", "gpt-6-luna", effort)
    ctx["admission_records"][0]["pairing"]["effort"] = effort
    route = routing.resolve_review_route(**ctx)
    req = synthetic_request(route=route)
    raw = canonical_result(req)
    fake = FakeClient(response(raw, request=req))
    invoke(route, req, fake)
    assert fake.calls[0][1]["body"]["reasoning"] == {"effort": effort}


@pytest.mark.parametrize("stage", ["dossier", "comparison"])
@pytest.mark.parametrize("fault", ["invalid_json", "duplicate_json", "nan", "array", "extra", "missing",
                                    "wrong_stage", "host_version_field", "schema_type", "utf8_overflow", "secret_echo"])
def test_invalid_structured_output_is_not_repaired(tmp_path, stage, fault):
    route, req, raw = small_case(tmp_path, stage)
    raw = delivery_result(raw, req)
    if fault == "extra": raw["unapproved_action"] = "write"
    elif fault == "missing": del raw["coverage" if stage == "dossier" else "stock_relations"]
    elif fault == "wrong_stage": raw = {"schema_version": 1, "article_id": "other"}
    elif fault == "host_version_field": raw["schema_version"] = True
    elif fault == "schema_type": raw["coverage" if stage == "dossier" else "stock_relations"] = "wrong"
    elif fault == "secret_echo":
        if stage == "dossier": raw["named_subjects"] = [{"id": "s1", "name": "synthetic-key"}]
        else: raw["coverage"] = ["synthetic-key"]
    reply = response(raw)
    text = json.dumps(raw)
    if fault == "invalid_json": text = "```json\n" + text + "\n```"
    elif fault == "duplicate_json":
        key = "coverage" if stage == "dossier" else "stock_relations"
        text = '{"' + key + '":[],' + text[1:]
    elif fault == "nan": text = text[:-1] + ',"nan":NaN}'
    elif fault == "array": text = "[]"
    elif fault == "utf8_overflow": text = " " + "\u4e2d" * (req["bounds"]["max_serialized_bytes"] // 3 + 1)
    reply.output[0].content[0].text = text
    fake = FakeClient(reply)
    with pytest.raises(routing.ReviewUnavailable) as caught:
        invoke(route, req, fake)
    assert str(caught.value).startswith("review_") and len(str(caught.value)) < 80
    assert len(fake.calls) == fake.closed == 1


@pytest.mark.parametrize("fault", ["tool", "tool_with_incomplete", "empty", "two_messages", "two_texts",
    "text_and_refusal", "message_incomplete", "wrong_role", "unknown_block", "queued", "error_completed",
    "incomplete_details_completed", "reasoning_incomplete", "non_response", "id_secret"])
def test_nonfinal_or_ambiguous_response_never_succeeds(tmp_path, fault):
    route, req, raw = small_case(tmp_path)
    reply = response(raw, request=req)
    if fault.startswith("tool"):
        reply.output.append(SimpleNamespace(type="function_call", name="write", arguments="{}"))
        if fault == "tool_with_incomplete": reply.status = "incomplete"
    elif fault == "empty": reply.output = []
    elif fault == "two_messages": reply.output.append(deepcopy(reply.output[0]))
    elif fault == "two_texts": reply.output[0].content.append(deepcopy(reply.output[0].content[0]))
    elif fault == "text_and_refusal": reply.output[0].content.append(SimpleNamespace(type="refusal", refusal="private"))
    elif fault == "message_incomplete": reply.output[0].status = "incomplete"
    elif fault == "wrong_role": reply.output[0].role = "user"
    elif fault == "unknown_block": reply.output[0].content[0].type = "tool"
    elif fault == "queued": reply.status = "queued"
    elif fault == "error_completed": reply.error = SimpleNamespace(code="server_error", message="private")
    elif fault == "incomplete_details_completed": reply.incomplete_details = SimpleNamespace(reason="max_output_tokens")
    elif fault == "reasoning_incomplete": reply.output.insert(0, SimpleNamespace(type="reasoning", status="incomplete"))
    elif fault == "non_response": reply = SimpleNamespace(output_text=json.dumps(raw))
    elif fault == "id_secret": reply.id = "synthetic-key"
    fake = FakeClient(reply)
    with pytest.raises(routing.ReviewUnavailable):
        invoke(route, req, fake)
    assert len(fake.calls) == fake.closed == 1


@pytest.mark.parametrize("fault", ["phase", "annotation", "late_reasoning", "object", "request_id"])
def test_shared_structure_preserves_api_rejections(tmp_path, fault):
    route, req, raw = small_case(tmp_path)
    reply = response(raw, request=req)
    if fault == "phase":
        reply.output[0].phase = "analysis"
    elif fault == "annotation":
        reply.output[0].content[0].annotations = [{"type": "url_citation", "url": "https://invalid.example"}]
    elif fault == "late_reasoning":
        reply.output.append(ResponseReasoningItem(id="r1", type="reasoning", summary=[], status="completed"))
    elif fault == "object":
        reply.object = "not_response"
    else:
        reply.id = "unsafe\nrequest"
    fake = FakeClient(reply)
    with pytest.raises(routing.ReviewUnavailable):
        invoke(route, req, fake)
    assert len(fake.calls) == fake.closed == 1


@pytest.mark.parametrize("kind,status", [("refusal", "refused"), ("incomplete", "incomplete"), ("failed", "failed")])
def test_openai_refusal_timeout_no_retry(tmp_path, kind, status):
    route, req, raw = small_case(tmp_path)
    reply = response(raw, request=req)
    if kind == "refusal":
        reply.output[0].content = [SimpleNamespace(type="refusal", refusal="private-provider-refusal")]
    else:
        reply.status = kind
        reply.output = []
        if kind == "incomplete": reply.incomplete_details = SimpleNamespace(reason="max_output_tokens")
        else: reply.error = SimpleNamespace(code="server_error", message="private-provider-error")
    fake = FakeClient(reply)
    output = invoke(route, req, fake)
    assert output.status == status and output.raw_json is None and output.raw_value is None
    assert output.refusal is (kind == "refusal")
    assert "private-provider" not in output.model_dump_json()
    assert len(fake.calls) == fake.closed == 1


@pytest.mark.parametrize("usage", [None, {}, {"input_tokens": None}, {"input_tokens": 0, "output_tokens": 0}])
def test_unknown_usage_is_not_invented(tmp_path, usage):
    route, req, raw = small_case(tmp_path)
    reply = response(raw, request=req)
    reply.usage = SimpleNamespace(**usage) if usage is not None else None
    fake = FakeClient(reply)
    output = invoke(route, req, fake)
    expected = usage or {}
    assert output.usage.model_dump() == dict(input_tokens=expected.get("input_tokens"),
        output_tokens=expected.get("output_tokens"), image_tokens=None, cost_usd=None)


@pytest.mark.parametrize("value", [-1, True, "10", 1.5, float("nan"), 8193])
def test_invalid_or_over_limit_token_usage_fails_closed(tmp_path, value):
    route, req, raw = small_case(tmp_path)
    reply = response(raw, request=req)
    reply.usage.output_tokens = value
    with pytest.raises(routing.ReviewUnavailable):
        invoke(route, req, FakeClient(reply))


@pytest.mark.parametrize("kind", ["timeout", "exception", "close_exception", "close_hang", "cancel"])
def test_failures_and_cancellation_are_redacted_bounded_and_closed(tmp_path, monkeypatch, kind, caplog):
    mod = api()
    route, req, raw = small_case(tmp_path)
    route = route.model_copy(update={"timeout_s": 0.03})
    monkeypatch.setattr(mod, "CLEANUP_TIMEOUT_S", 0.03)
    fake = FakeClient(response(raw, request=req))
    secret = "synthetic-key private-body data:image/png;base64,PRIVATE"
    async def fail():
        raise RuntimeError(secret)
    async def hang():
        await asyncio.Event().wait()
    if kind in ("timeout", "cancel"): fake.action = hang
    elif kind == "exception": fake.action = fail
    elif kind == "close_exception": fake.close_action = fail
    elif kind == "close_hang": fake.close_action = hang
    async def run():
        call = asyncio.create_task(mod.OpenAIReviewTransport(client=fake, test_only=True).run(
            route=route, request=admitted(route, req)))
        if kind == "cancel":
            while not fake.calls:
                await asyncio.sleep(0)
            call.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(call, 0.5)
        else:
            with pytest.raises(routing.ReviewUnavailable) as caught:
                await asyncio.wait_for(call, 0.5)
            assert str(caught.value) == {"timeout": "review_timeout", "exception": "review_transport_failed",
                "close_exception": "review_cleanup_failed", "close_hang": "review_cleanup_failed"}[kind]
            assert secret not in str(caught.value)
        await asyncio.sleep(0)
        assert not [task for task in asyncio.all_tasks() if task is not asyncio.current_task() and not task.done()]
    asyncio.run(run())
    assert len(fake.calls) == fake.closed == 1
    assert "PRIVATE" not in caplog.text and "synthetic-key" not in caplog.text


def test_sdk_timeout_is_redacted_and_not_retried(tmp_path):
    route, req, raw = small_case(tmp_path)
    fake = FakeClient(response(raw, request=req))
    async def fail():
        raise APITimeoutError(request=SimpleNamespace())
    fake.action = fail
    with pytest.raises(routing.ReviewUnavailable, match="^review_timeout$"):
        invoke(route, req, fake)
    assert len(fake.calls) == fake.closed == 1


@pytest.mark.parametrize("field", ["stage", "bounds"])
def test_response_validation_uses_admitted_snapshot_not_mutable_envelope(tmp_path, field, monkeypatch):
    from src.sa import article_review_dossiers
    monkeypatch.setattr(article_review_dossiers, "MAX_DOSSIER_BYTES", 1048576)
    route, req, raw = small_case(tmp_path)
    bound = admitted(route, req)
    raw = delivery_result(raw, req)
    if field == "bounds":
        raw["coverage"]["gaps"] = ["x" * 1000] * 1100
    else:
        raw = dict(stock_relations=[], rejected_stock_roles=[], other_relations=[],
                   abstentions=[], target_gap_assessments=[])
    fake = FakeClient(response(raw))
    async def change_during_call():
        if field == "bounds": bound["bounds"]["max_serialized_bytes"] *= 2
        else: bound["stage"] = "comparison"
        return fake.reply
    fake.action = change_during_call
    with pytest.raises(routing.ReviewUnavailable):
        asyncio.run(api().OpenAIReviewTransport(client=fake, test_only=True).run(route=route, request=bound))
    assert len(fake.calls) == fake.closed == 1


@pytest.mark.parametrize("field", ["input", "bounds", "stage"])
def test_external_request_changes_do_not_invalidate_valid_admitted_response(tmp_path, field):
    route, req, raw = small_case(tmp_path)
    bound = admitted(route, req)
    fake = FakeClient(response(raw, request=req))
    async def change_during_call():
        if field == "bounds": bound["bounds"]["max_serialized_bytes"] = 1
        elif field == "stage": bound["stage"] = "comparison"
        else: bound["content"][0]["text"] = "unapproved"
        return fake.reply
    fake.action = change_during_call
    output = asyncio.run(api().OpenAIReviewTransport(client=fake, test_only=True).run(route=route, request=bound))
    assert output.raw_value == raw
    assert fake.calls[0][1]["body"]["input"][0]["content"][0]["text"] == delivery_content(req)[0][0]["text"]


@pytest.mark.parametrize("overflow", [False, True])
def test_reasoning_is_allowed_bounded_and_never_exposed(tmp_path, monkeypatch, overflow):
    monkeypatch.setattr(api(), "MAX_MODEL_PAYLOAD_BYTES", 4096)
    route, req, raw = small_case(tmp_path)
    reply = response(raw, request=req)
    reply.output.insert(0, ResponseReasoningItem(id="rs_fixture", type="reasoning", summary=[],
        status=None, encrypted_content="PRIVATE" if not overflow else "x" * 4097))
    fake = FakeClient(reply)
    if overflow:
        with pytest.raises(routing.ReviewUnavailable, match="review_result_limit"):
            invoke(route, req, fake)
    else:
        output = invoke(route, req, fake)
        assert output.raw_value == raw and "PRIVATE" not in output.model_dump_json()


def test_default_client_is_never_created_for_fixture_admission(tmp_path, monkeypatch):
    mod = api()
    route, req, _ = small_case(tmp_path)
    def forbidden(**options):
        pytest.fail("real client factory reached under fixture admission")
    monkeypatch.setattr(mod, "AsyncOpenAI", forbidden)
    with pytest.raises(routing.ReviewUnavailable, match="^review_live_admission_required$"):
        asyncio.run(mod.OpenAIReviewTransport().run(route=route, request=admitted(route, req)))


@pytest.mark.parametrize("where", ["dispatch", "close"])
def test_cancellation_resistant_operation_has_bounded_cleanup(tmp_path, monkeypatch, where):
    mod = api()
    route, req, raw = small_case(tmp_path)
    route = route.model_copy(update={"timeout_s": 0.02})
    monkeypatch.setattr(mod, "CLEANUP_TIMEOUT_S", 0.02)
    fake = FakeClient(response(raw, request=req))
    async def run():
        release = asyncio.Event()
        resisted = asyncio.Event()
        async def resistant():
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                resisted.set()
                await release.wait()
        if where == "dispatch": fake.action = resistant
        else: fake.close_action = resistant
        try:
            with pytest.raises(routing.ReviewUnavailable, match="review_timeout|review_cleanup_failed"):
                await asyncio.wait_for(mod.OpenAIReviewTransport(client=fake, test_only=True).run(
                    route=route, request=admitted(route, req)), 0.5)
            await asyncio.wait_for(resisted.wait(), 0.1)
            assert fake.closed == 1 and len(fake.calls) == 1
        finally:
            release.set()
            await asyncio.sleep(0)
            await asyncio.sleep(0)
        assert not [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]
    asyncio.run(run())


def model_case(tmp_path, stage, selected, observed, status="completed"):
    ctx = context(tmp_path)
    ctx["route_store"].set("sa_article_classification", "openai", selected, "high")
    ctx["admission_records"][0]["pairing"]["model"] = selected
    route = routing.resolve_review_route(**ctx)
    req = synthetic_request(stage, route=route)
    raw = canonical_result(req)
    payload = response(raw, request=req).model_dump()
    payload["model"] = observed
    if status == "refused":
        payload["output"][0]["content"] = [{"type": "refusal", "refusal": "PRIVATE refusal"}]
    elif status != "completed":
        payload.update(status=status, output=[])
        if status == "incomplete": payload["incomplete_details"] = {"reason": "max_output_tokens"}
        else: payload["error"] = {"code": "server_error", "message": "PRIVATE error"}
    return route, req, raw, FakeClient(Response.model_validate(payload))


def invoke_model_case(route, req, fake, entry):
    transport = api().OpenAIReviewTransport(client=fake, test_only=True)
    if entry == "dispatcher":
        return asyncio.run(run_review_transport(route=route, request=req, ceiling=ceiling(route, req),
            transport=transport, test_only=True))
    return asyncio.run(transport.run(route=route, request=admitted(route, req)))


@pytest.mark.parametrize("stage", ["dossier", "comparison"])
@pytest.mark.parametrize("entry", ["adapter", "dispatcher"])
@pytest.mark.parametrize("selected,observed,allowed", [
    ("gpt-6-luna", "gpt-6.1-terra", False),
    ("gpt-6-luna", "gpt-6-luna-unreviewed", False),
    ("gpt-6-luna-2026-09-08", "gpt-6-luna-2026-09-09", False),
    ("gpt-6-luna-2026-09-08", "gpt-6-luna", False),
    ("gpt-6.1-sol", "gpt-6-luna", False),
    ("gpt-6-luna", "gpt-6-luna-2026-02-30", False),
    ("gpt-7-custom", "gpt-7-custom-2026-09-08", False),
    ("gpt-6-luna", "synthetic-key PRIVATE-MODEL data:image/png;base64,PRIVATE", False),
    ("gpt-6-luna", "gpt-6-luna", True),
    ("gpt-6-luna-2026-09-08", "gpt-6-luna-2026-09-08", True),
    ("gpt-6-luna", "gpt-6-luna-2026-09-08", True),
    ("gpt-6.1-sol", "gpt-6.1-sol", True),
    ("gpt-6.1-sol", "gpt-6.1-sol-2026-09-08", True),
    ("gpt-7-custom", "gpt-7-custom", True),
])
def test_observed_model_policy_precedes_provenance(tmp_path, stage, entry, selected, observed, allowed, caplog):
    if selected not in {"gpt-6-luna", "gpt-6.1-sol"}:
        # Persisted receipt identity is readable; an unregistered ID cannot start a request.
        from src.openai_response_validation import require_response_model
        if allowed:
            require_response_model(SimpleNamespace(model=observed), selected)
        else:
            with pytest.raises(RuntimeError):
                require_response_model(SimpleNamespace(model=observed), selected)
        with pytest.raises(routing.ReviewUnavailable, match="review_route_unavailable"):
            model_case(tmp_path, stage, selected, observed)
        return
    route, req, raw, fake = model_case(tmp_path, stage, selected, observed)
    if allowed:
        output = invoke_model_case(route, req, fake, entry)
        assert output.status == "completed" and output.raw_value == raw
        assert output.provenance == route.provenance and output.provenance.model == selected
    else:
        with pytest.raises(routing.ReviewUnavailable, match="^review_transport_failed$") as caught:
            invoke_model_case(route, req, fake, entry)
        assert caught.value.__cause__ is None and caught.value.__suppress_context__
        assert "PRIVATE" not in str(caught.value) + caplog.text
        assert "synthetic-key" not in str(caught.value) + caplog.text
    assert len(fake.calls) == len(fake.options) == fake.closed == 1
    assert fake.calls[0][1]["body"]["model"] == selected


@pytest.mark.parametrize("stage", ["dossier", "comparison"])
@pytest.mark.parametrize("entry", ["adapter", "dispatcher"])
@pytest.mark.parametrize("status", ["refused", "incomplete", "failed"])
@pytest.mark.parametrize("observed,allowed", [("gpt-6.1-terra", False), ("gpt-6-luna", True)])
def test_observed_model_guard_also_covers_noncompleted_results(tmp_path, stage, entry, status, observed, allowed):
    route, req, _, fake = model_case(tmp_path, stage, "gpt-6-luna", observed, status)
    if allowed:
        output = invoke_model_case(route, req, fake, entry)
        assert output.status == status and output.raw_value is None
        assert output.refusal is (status == "refused") and output.provenance == route.provenance
        assert "PRIVATE" not in output.model_dump_json()
    else:
        with pytest.raises(routing.ReviewUnavailable, match="^review_transport_failed$"):
            invoke_model_case(route, req, fake, entry)
    assert len(fake.calls) == len(fake.options) == fake.closed == 1
    assert fake.calls[0][1]["body"]["model"] == "gpt-6-luna"
