"""Synthetic registration, real builders and installed Responses serialization."""

import asyncio
import base64
from dataclasses import replace
import importlib
from importlib.metadata import version
import json
from types import SimpleNamespace

import pytest
from openai import AsyncOpenAI, omit
from openai.types.responses import Response, ResponseOutputRefusal
from openai.types.responses.response_reasoning_item import ResponseReasoningItem

from src.auth_drivers import subscription_structured_output as facade
from src.auth_drivers import chatgpt_official_transport as official
from src.auth_drivers import chatgpt_oauth_login as login
from src.auth_drivers import chatgpt_sign_in as signin
from src.auth_drivers.chatgpt_registration import PLAN_SCOPE, RESOURCE
from src.auth_drivers.token_store import StoredTokenRecord
from src.sa import article_review_route as routing
from src.sa.article_review_wire_schema import provider_schema
from src.sa.article_review_transport import run_review_transport
from tests.sa_review_delivery_fixtures import (
    canonical_result, delivery_content, delivery_result, transport_payload,
)
from tests.test_sa_article_review_route import (
    CHANNELS, TASK, ceiling, context, digest, private_config, request,
)
from tests.test_sa_article_review_openai_api import FakeClient as APIFakeClient, response
from tests.test_sa_article_review_dossiers import (
    assets, make_article, prepare, raw_result, request as dossier_request, snapshot, validate,
)
from tests.test_sa_article_review_decisions import build, packet_for, result as comparison_result


def api():
    assert callable(getattr(facade, "run_subscription_multimodal_output_async", None)), "missing multimodal facade"
    assert importlib.util.find_spec("src.auth_drivers.article_review_chatgpt"), "missing Task12 adapter"
    return importlib.import_module("src.auth_drivers.article_review_chatgpt")


class FakeClient(APIFakeClient):
    """Keep the existing admission fixtures while modeling a terminal stream."""

    async def post(self, path, **kwargs):
        reply = await super().post(path, **kwargs)
        self.stream_closed = False
        owner = self
        class Stream:
            async def __aiter__(self):
                yield SimpleNamespace(type="response." + reply.status, response=reply)

            async def close(self):
                owner.stream_closed = True
        return Stream()


class Tokens:
    def __init__(self):
        self.record = StoredTokenRecord(access_token="synthetic-access", refresh_token="synthetic-refresh",
            expires_at="2099-01-01T00:00:00Z", plan_type="pro", metadata=dict(
                protocol="siwc_v1", client_id="synthetic-client", subject="synthetic-subject",
                issuer="https://auth.openai.com", host_id="synthetic-host", scopes=[PLAN_SCOPE],
                id_token="synthetic-id-token"))
        self.ids = []

    def load(self, *, provider, auth_mode, credential_id):
        assert (provider, auth_mode, credential_id) == ("openai", "chatgpt_oauth", "local:1")
        self.ids.append(credential_id)
        return self.record

    def save(self, *, record, **kwargs):
        self.load(**kwargs)
        self.record = record


@pytest.fixture(autouse=True)
def synthetic_only(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("ambient auth, legacy backend or real client used")
    monkeypatch.setattr(facade, "get_token_store", forbidden)
    monkeypatch.setattr(facade, "_openai_client", forbidden)
    monkeypatch.setattr(official, "official_client", forbidden)
    monkeypatch.setattr(login, "_refresh_token_grant", forbidden)
    observations = SimpleNamespace(record_refresh_attempt=lambda **kw: None,
        record_refresh_success=lambda **kw: None)
    monkeypatch.setattr(login, "_runtime_observation_store", lambda: observations)


def case(tmp_path, stage="dossier", *, model="gpt-6-luna", effort="high"):
    ctx = context(tmp_path, CHANNELS[2])
    tokens = Tokens()
    ctx["token_store"] = tokens
    pair = ctx["admission_records"][0]["pairing"]
    pair.update(model=model, effort=effort, auth_revision=digest([
        "local:1", "chatgpt_oauth", {k: v for k, v in tokens.record.metadata.items() if k != "id_token"}, "pro"]))
    ctx["route_store"].set(TASK, "openai", model, effort)
    route = routing.resolve_review_route(**ctx)
    req = request(stage, route=route)
    raw = canonical_result(req)
    reply = response(raw, request=req)
    reply.model = model
    return route, req, raw, FakeClient(reply), tokens


def admitted(route, req):
    return routing.admit_review_payload(route, request=req, ceiling=ceiling(route, req))


def invoke(route, req, fake, *, test_only=True):
    return asyncio.run(api().ChatGPTReviewTransport(transport=fake, test_only=test_only).run(
        route=route, request=admitted(route, req)))


@pytest.mark.parametrize("stage,count", [("dossier", 18), ("comparison", 27)])
def test_chatgpt_subscription_transports_pixels_not_url_prose(tmp_path, assets, stage, count):
    mod = api()
    route, _, _, _, tokens = case(tmp_path, stage)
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
        req["generation"] = routing.review_generation(route, stage=stage, max_output_tokens=8192)
        raw = comparison_result(packet, tuple(dossiers))
        raw["abstentions"] = []
    before = snapshot(assets.root)
    fake = FakeClient(response(raw, request=req))
    result = asyncio.run(run_review_transport(route=route, request=req, ceiling=ceiling(route, req),
        transport=mod.ChatGPTReviewTransport(transport=fake, test_only=True), test_only=True))
    assert result.raw_value == raw and result.status == "completed"
    assert result.provenance == route.provenance and result.provider_request_id == "resp_fixture"
    assert result.usage.model_dump() == dict(input_tokens=123, output_tokens=45, image_tokens=None, cost_usd=None)
    assert len(fake.calls) == len(fake.options) == fake.closed == 1
    path, call = fake.calls[0]
    assert path == "/responses" and call["cast_to"] is Response and call["stream"] is True
    body = {k: v for k, v in call["body"].items() if v is not omit}
    assert body["model"] == route.provenance.model
    assert body["reasoning"] == {"effort": "high"} and "max_output_tokens" not in body
    assert body["instructions"] == req["system"]
    projected, schema = delivery_content(req)
    assert body["text"] == {"format": dict(type="json_schema", name=schema["title"],
        strict=True, schema=provider_schema(schema, adapter="chatgpt"))}
    assert body["tools"] == [] and body["tool_choice"] == "none"
    assert body["parallel_tool_calls"] is body["store"] is False and body["stream"] is True
    assert "truncation" not in body and "background" not in body
    assert fake.stream_closed
    content = body["input"][0]["content"]
    assert len(content) == len(projected)
    assert sum(b["type"] == "input_image" for b in content) == count
    for original, sent in zip(projected, content):
        if original["type"] == "text":
            assert sent == dict(type="input_text", text=original["text"])
        else:
            assert sent["type"] == "input_image" and sent["detail"] == "original"
            assert sent["image_url"].startswith("data:image/png;base64,")
            assert base64.b64decode(sent["image_url"].split(",", 1)[1], validate=True) == original["data"]
    assert "ORIGINAL TAIL" in content[0]["text"]
    assert req["generation"]["credential_reference"] not in json.dumps(body)
    assert fake.options[0]["api_key"] == tokens.record.access_token
    assert fake.options[0]["base_url"] == RESOURCE and fake.options[0]["max_retries"] == 0
    assert snapshot(assets.root) == before
    if stage == "comparison":
        for group in ("event_stock_relations", "rejected_stock_roles", "alternatives"):
            name = schema["properties"][group]["items"]["$ref"].rsplit("/", 1)[-1]
            assert "counterclaim_assessments" in body["text"]["format"]["schema"]["$defs"][name]["required"]


@pytest.mark.parametrize("fault", ["legacy", "permission", "unknown", "fixture", "generation", "tokens", "approval"])
def test_no_dispatch_for_unadmitted_or_unofficial_requests(tmp_path, fault, monkeypatch):
    mod = api()
    route, req, _, fake, tokens = case(tmp_path)
    req = admitted(route, req)
    if fault == "legacy":
        tokens.record = replace(tokens.record, metadata={})
    elif fault == "permission":
        tokens.record = replace(tokens.record, metadata={**tokens.record.metadata, "scopes": []})
    elif fault == "unknown":
        route = route.model_copy(update={"receipt": route.receipt.model_copy(update={"status": "unknown"})})
    elif fault == "generation":
        req["generation"]["model"] = "other-model"
    elif fault == "tokens":
        req["generation"]["parameters"]["max_output_tokens"] -= 1
    elif fault == "approval":
        req.pop("_review_ceiling")
    monkeypatch.setenv("OPENAI_API_KEY", "forbidden-environment-key")
    with pytest.raises(routing.ReviewUnavailable):
        asyncio.run(mod.ChatGPTReviewTransport(transport=fake, test_only=fault != "fixture").run(route=route, request=req))
    assert not fake.calls and not fake.options


@pytest.mark.parametrize("field", ["subject", "generation", "tokens", "approval", "content"])
@pytest.mark.parametrize("when", ["refresh", "factory"])
def test_rechecks_admission_immediately_before_dispatch(tmp_path, monkeypatch, field, when):
    mod = api()
    route, req, _, fake, tokens = case(tmp_path)
    req = admitted(route, req)
    def change():
        if field == "subject":
            tokens.record = replace(tokens.record, metadata={**tokens.record.metadata, "subject": "other-subject"})
        elif field == "generation":
            req["generation"]["credential_reference"] = "a" * 64
        elif field == "tokens":
            req["generation"]["parameters"]["max_output_tokens"] -= 1
        elif field == "approval":
            req["_review_ceiling"]["approved"] = False
        else:
            req["content"][0]["text"] = "flattened"
    if when == "refresh":
        def refresh(**kwargs):
            change()
            return tokens.record
        monkeypatch.setattr(signin, "refresh_official_locked", refresh)
        factory = fake
    else:
        def factory(**options):
            change()
            return fake(**options)
    with pytest.raises(routing.ReviewUnavailable):
        asyncio.run(mod.ChatGPTReviewTransport(transport=factory, test_only=True).run(route=route, request=req))
    assert not fake.calls
    assert fake.closed == (when == "factory")


def test_locked_refresh_rotates_only_same_registered_account(tmp_path, monkeypatch):
    api()
    route, req, raw, fake, tokens = case(tmp_path)
    tokens.record = replace(tokens.record, expires_at="2000-01-01T00:00:00Z")
    calls = []
    class OAuth:
        def refresh(self, record, *, now):
            assert login._lock_for("local:1").locked()
            calls.append(record.metadata["subject"])
            return replace(record, access_token="synthetic-renewed", refresh_token="synthetic-renewed-refresh",
                metadata={**record.metadata, "id_token": "synthetic-renewed-id"}, expires_at="2099-01-01T00:00:00Z")
    monkeypatch.setattr(signin, "OfficialOAuthClient", OAuth)
    result = invoke(route, req, fake)
    assert result.raw_value == raw and calls == ["synthetic-subject"]
    assert fake.options[0]["api_key"] == "synthetic-renewed"
    assert set(tokens.ids) == {"local:1"}


@pytest.mark.parametrize("stage", ["dossier", "comparison"])
@pytest.mark.parametrize("status", ["completed", "refused", "incomplete", "failed"])
@pytest.mark.parametrize("observed,allowed", [("gpt-6-luna", True), ("gpt-6-luna-2026-10-01", True),
    ("gpt-other", False), ("gpt-6-luna-unreviewed", False), (None, False), ("", False)])
def test_observed_model_before_selected_provenance(tmp_path, stage, status, observed, allowed):
    api()
    route, req, raw, fake, _ = case(tmp_path, stage)
    fake.reply.model = observed
    if status == "refused":
        fake.reply.output[0].content = [ResponseOutputRefusal(type="refusal", refusal="PRIVATE refusal")]
    elif status != "completed":
        fake.reply.status = status
        fake.reply.output = []
    if allowed:
        result = invoke(route, req, fake)
        assert result.status == status and result.provenance == route.provenance
        assert result.raw_value == (raw if status == "completed" else None)
        assert "PRIVATE" not in result.model_dump_json()
    else:
        with pytest.raises(routing.ReviewUnavailable):
            invoke(route, req, fake)
    assert len(fake.calls) == fake.closed == 1


@pytest.mark.parametrize("fault", ["schema", "duplicate", "nan", "overflow", "tool", "request_id", "usage", "secret", "error"])
def test_invalid_response_is_bounded_and_not_success(tmp_path, fault):
    api()
    route, req, _, fake, _ = case(tmp_path)
    block = fake.reply.output[0].content[0]
    if fault == "schema": block.text = '{}'
    elif fault == "duplicate": block.text = '{"schema_version":1,"schema_version":1}'
    elif fault == "nan": block.text = '{"value":NaN}'
    elif fault == "overflow": block.text = ' ' * (req["bounds"]["max_serialized_bytes"] + 1)
    elif fault == "tool": fake.reply.output = [SimpleNamespace(type="function_call")]
    elif fault == "request_id": fake.reply.id = "PRIVATE\nrequest"
    elif fault == "usage": fake.reply.usage.output_tokens = 8193
    elif fault == "secret": block.text = block.text.replace('"mixed"', '"synthetic-access"')
    else: fake.reply.error = {"message": "PRIVATE"}
    with pytest.raises(routing.ReviewUnavailable) as caught:
        invoke(route, req, fake)
    assert "PRIVATE" not in str(caught.value) and "synthetic" not in str(caught.value)
    assert len(fake.calls) == fake.closed == 1


@pytest.mark.parametrize("effort", ["low", "medium", "high", "xhigh", "max"])
def test_exact_controls_and_unknown_usage(tmp_path, effort):
    api()
    route, req, _, fake, _ = case(tmp_path, effort=effort)
    fake.reply.usage = None
    result = invoke(route, req, fake)
    assert fake.calls[0][1]["body"]["reasoning"] == {"effort": effort}
    assert result.usage.model_dump() == dict(input_tokens=None, output_tokens=None, image_tokens=None, cost_usd=None)


@pytest.mark.parametrize("kind", ["exception", "timeout", "cancel", "close"])
def test_failure_timeout_cancellation_cleanup_no_fallback(tmp_path, kind, caplog):
    mod = api()
    route, req, _, fake, _ = case(tmp_path)
    route = route.model_copy(update={"timeout_s": 0.25})
    async def fail():
        raise RuntimeError("synthetic-access PRIVATE")
    async def hang():
        await asyncio.sleep(30)
    if kind == "close": fake.close_action = fail
    else: fake.action = fail if kind == "exception" else hang
    async def run():
        task = asyncio.create_task(mod.ChatGPTReviewTransport(transport=fake, test_only=True).run(
            route=route, request=admitted(route, req)))
        if kind == "cancel":
            while not fake.calls and not task.done():
                await asyncio.sleep(0.001)
            if not fake.calls:
                await task
            task.cancel()
        with pytest.raises(asyncio.CancelledError if kind == "cancel" else routing.ReviewUnavailable):
            await task
    asyncio.run(run())
    assert len(fake.calls) == fake.closed == 1
    assert "PRIVATE" not in caplog.text


@pytest.mark.parametrize("factory", [None, AsyncOpenAI])
def test_fake_injection_cannot_authorize_real_client(factory):
    with pytest.raises(routing.ReviewUnavailable):
        api().ChatGPTReviewTransport(transport=factory, test_only=True)


def test_refresh_deadline_is_timeout_before_any_client(tmp_path, monkeypatch):
    import time
    api()
    route, req, _, fake, tokens = case(tmp_path)
    route = route.model_copy(update={"timeout_s": 0.02})
    def slow_refresh(**kwargs):
        time.sleep(0.1)
        return tokens.record
    monkeypatch.setattr(signin, "refresh_official_locked", slow_refresh)
    try:
        with pytest.raises(routing.ReviewUnavailable, match="^review_timeout$"):
            invoke(route, req, fake)
        assert not fake.options and not fake.calls
    finally:
        time.sleep(0.12)  # Let the bounded, client-free preflight worker finish.


@pytest.mark.parametrize("selected,observed,allowed", [
    ("gpt-6.1-sol", "gpt-6.1-sol", True),
    ("gpt-6.1-sol", "gpt-6.1-sol-2026-10-01", True),
    ("gpt-6.1-sol", "gpt-6-luna", False),
    ("gpt-6-luna-2026-10-01", "gpt-6-luna-2026-10-01", True),
    ("gpt-6-luna-2026-10-01", "gpt-6-luna-2026-10-02", False),
    ("gpt-6-luna-2026-10-01", "gpt-6-luna", False),
    ("gpt-6-luna", "gpt-6-luna-2026-02-30", False),
])
def test_alias_and_explicit_snapshot_identity(tmp_path, selected, observed, allowed):
    api()
    if selected not in {"gpt-6-luna", "gpt-6.1-sol"}:
        from src.openai_response_validation import require_response_model
        if allowed:
            require_response_model(SimpleNamespace(model=observed), selected)
        else:
            with pytest.raises(RuntimeError):
                require_response_model(SimpleNamespace(model=observed), selected)
        with pytest.raises(routing.ReviewUnavailable, match="review_route_unavailable"):
            case(tmp_path, model=selected)
        return
    route, req, raw, fake, _ = case(tmp_path, model=selected)
    fake.reply.model = observed
    if allowed:
        result = invoke(route, req, fake)
        assert result.raw_value == raw and result.provenance.model == selected
    else:
        with pytest.raises(routing.ReviewUnavailable):
            invoke(route, req, fake)
    assert len(fake.calls) == fake.closed == 1


@pytest.mark.parametrize("supported", [frozenset(), frozenset({"effort"}), frozenset({"max_output_tokens"})])
def test_unsupported_controls_reject_before_client(tmp_path, monkeypatch, supported):
    mod = api()
    route, req, _, fake, _ = case(tmp_path)
    monkeypatch.setattr(mod, "SUPPORTED_PARAMETERS", supported)
    with pytest.raises(routing.ReviewUnavailable, match="^review_controls_unsupported$"):
        invoke(route, req, fake)
    assert not fake.options and not fake.calls


def test_factory_returning_real_sdk_client_rejects_without_dispatch(tmp_path):
    mod = api()
    route, req, _, _, _ = case(tmp_path)
    real = object.__new__(AsyncOpenAI)  # No constructor, HTTP client or credentials.
    closed = []
    async def close():
        closed.append(True)
    real.close = close
    with pytest.raises(routing.ReviewUnavailable, match="^review_fake_client_required$"):
        asyncio.run(mod.ChatGPTReviewTransport(transport=lambda **kw: real, test_only=True).run(
            route=route, request=admitted(route, req)))
    assert closed == [True]


@pytest.mark.parametrize("secret", ["synthetic-access", "synthetic-refresh", "synthetic-id-token"])
def test_schema_valid_secret_echo_rejects(tmp_path, secret):
    api()
    route, req, raw, fake, _ = case(tmp_path)
    raw["coverage"]["gaps"] = [secret]
    fake.reply = response(raw, request=req)
    with pytest.raises(routing.ReviewUnavailable):
        invoke(route, req, fake)
    assert len(fake.calls) == fake.closed == 1


def test_official_client_options_ignore_ambient_billing(tmp_path, monkeypatch):
    api()
    route, req, _, fake, _ = case(tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "forbidden-key")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://forbidden.invalid")
    monkeypatch.setenv("OPENAI_ORG_ID", "forbidden-org")
    monkeypatch.setenv("OPENAI_PROJECT_ID", "forbidden-project")
    monkeypatch.setenv("OPENAI_CUSTOM_HEADERS", "Authorization: Bearer forbidden-key\nx-api-key: forbidden-key")
    invoke(route, req, fake)
    options = fake.options[0]
    assert options["api_key"] == "synthetic-access" and options["base_url"] == RESOURCE
    assert options["organization"] == options["project"] == options["admin_api_key"] == options["webhook_secret"] == ""
    assert options["provider"] is options["workload_identity"] is None
    assert options["max_retries"] == 0 and options["_strict_response_validation"] is True
    assert options["default_headers"]["Authorization"] == "Bearer synthetic-access"
    assert options["default_headers"]["x-api-key"] is omit


@pytest.mark.parametrize("field", ["model", "effort", "max_output_tokens", "content", "schema", "binding"])
def test_facade_semantics_cannot_disagree_with_admission(tmp_path, field):
    api()
    route, req, _, fake, _ = case(tmp_path)
    req = admitted(route, req)
    def admission():
        return (route, transport_payload(route, req),
            routing.review_transport_controls(route, request=req, test_only=True,
                supported_parameters=frozenset({"effort", "max_output_tokens"})))
    _, wire, controls = admission()
    kwargs = dict(task=TASK, binding=route.binding, **controls, system=wire["system"],
        content=tuple(wire["content"]), schema=wire["response_schema"], timeout_s=route.timeout_s,
        max_output_bytes=65536, admission=admission, transport=fake, test_only=True)
    changes = dict(model="other", effort="low", max_output_tokens=1,
        content=({"type": "text", "text": "flattened"},), schema={},
        binding=replace(route.binding, token_store=None))
    kwargs[field] = changes[field]
    with pytest.raises(routing.ReviewUnavailable):
        asyncio.run(facade.run_subscription_multimodal_output_async(**kwargs))
    assert not fake.options and not fake.calls


def test_facade_bounds_serialized_envelope_including_usage(tmp_path):
    api()
    route, req, _, fake, _ = case(tmp_path)
    req = admitted(route, req)
    fake.reply.usage.input_tokens = 10 ** 4200
    def admission():
        return (route, transport_payload(route, req),
            routing.review_transport_controls(route, request=req, test_only=True,
                supported_parameters=frozenset({"effort", "max_output_tokens"})))
    _, wire, controls = admission()
    with pytest.raises(routing.ReviewUnavailable, match="^review_result_limit$"):
        asyncio.run(facade.run_subscription_multimodal_output_async(task=TASK, binding=route.binding,
            **controls, system=wire["system"], content=tuple(wire["content"]), schema=wire["response_schema"],
            timeout_s=route.timeout_s, max_output_bytes=384, admission=admission, transport=fake, test_only=True))
    assert len(fake.calls) == fake.closed == 1


def facade_call(route, req, fake, execution_binding):
    req = admitted(route, req)
    def admission():
        return (route, transport_payload(route, req),
            routing.review_transport_controls(route, request=req, test_only=True,
                supported_parameters=frozenset({"effort", "max_output_tokens"})))
    _, wire, controls = admission()
    return facade.run_subscription_multimodal_output_async(task=TASK, binding=execution_binding,
        **controls, system=wire["system"], content=tuple(wire["content"]), schema=wire["response_schema"],
        timeout_s=route.timeout_s, max_output_bytes=req["bounds"]["max_serialized_bytes"],
        admission=admission, transport=fake, test_only=True)


@pytest.mark.parametrize("same_registration", [False, True])
def test_facade_execution_binding_rejects_other_store_before_refresh(tmp_path, monkeypatch, same_registration):
    api()
    route, req, _, fake, tokens = case(tmp_path)
    other = Tokens()
    if not same_registration:
        other.record = replace(other.record, access_token="synthetic-other-access",
            metadata={**other.record.metadata, "subject": "synthetic-other-subject"})
    execution = replace(route.binding, token_store=other)
    assert execution == route.binding  # Dataclass equality deliberately ignores the store.
    refreshes = []
    original = official.refresh_review_registration
    def refresh(*args, **kwargs):
        refreshes.append(True)
        return original(*args, **kwargs)
    monkeypatch.setattr(official, "refresh_review_registration", refresh)
    with pytest.raises(routing.ReviewUnavailable):
        asyncio.run(facade_call(route, req, fake, execution))
    assert not refreshes and not fake.options and not fake.calls
    assert tokens.record.metadata["subject"] == "synthetic-subject"


@pytest.mark.parametrize("when", ["locked_refresh", "refresh", "factory"])
@pytest.mark.parametrize("same_registration", [False, True])
def test_facade_execution_binding_change_never_dispatches(tmp_path, monkeypatch, when, same_registration):
    from contextlib import contextmanager
    api()
    route, req, _, fake, tokens = case(tmp_path)
    execution = replace(route.binding)
    other = Tokens()
    if not same_registration:
        other.record = replace(other.record, access_token="synthetic-other-access",
            metadata={**other.record.metadata, "subject": "synthetic-other-subject"})
    refreshes = []
    original = signin.refresh_official_locked
    def refresh(**kwargs):
        refreshes.append(True)
        if when == "refresh":
            object.__setattr__(execution, "token_store", other)
            return other.record
        return original(**kwargs)
    monkeypatch.setattr(signin, "refresh_official_locked", refresh)
    if when == "locked_refresh":
        lock = login.oauth_credential_lock
        @contextmanager
        def change_under_lock(*args, **kwargs):
            with lock(*args, **kwargs):
                object.__setattr__(execution, "token_store", other)
                yield
        monkeypatch.setattr(login, "oauth_credential_lock", change_under_lock)
    def factory(**options):
        if when == "factory":
            object.__setattr__(execution, "token_store", other)
        return fake(**options)
    with pytest.raises(routing.ReviewUnavailable):
        asyncio.run(facade_call(route, req, factory, execution))
    assert not fake.calls
    assert fake.closed == (when == "factory")
    if when == "locked_refresh":
        assert not refreshes
    assert tokens.record.metadata["subject"] == "synthetic-subject"


def test_facade_execution_binding_copy_allows_same_store_rotation(tmp_path, monkeypatch):
    api()
    route, req, raw, fake, tokens = case(tmp_path)
    execution = replace(route.binding)
    def refresh(**kwargs):
        assert login._lock_for("local:1").locked()
        tokens.record = replace(tokens.record, access_token="synthetic-renewed",
            metadata={**tokens.record.metadata, "id_token": "synthetic-renewed-id"})
        return tokens.record
    monkeypatch.setattr(signin, "refresh_official_locked", refresh)
    envelope = asyncio.run(facade_call(route, req, fake, execution))
    assert envelope["value"] == delivery_result(raw, req)
    assert fake.options[0]["api_key"] == "synthetic-renewed"
    assert len(fake.calls) == fake.closed == 1


def test_facade_execution_binding_checks_locked_record_revision_before_refresh(tmp_path, monkeypatch):
    api()
    route, req, _, fake, tokens = case(tmp_path)
    other_record = replace(tokens.record, access_token="synthetic-other-access",
        metadata={**tokens.record.metadata, "subject": "synthetic-other-subject"})
    original_load = tokens.load
    def load(**kwargs):
        original_load(**kwargs)
        return other_record if login._lock_for("local:1").locked() else tokens.record
    monkeypatch.setattr(tokens, "load", load)
    refreshes = []
    original = signin.refresh_official_locked
    def refresh(**kwargs):
        refreshes.append(True)
        return original(**kwargs)
    monkeypatch.setattr(signin, "refresh_official_locked", refresh)
    with pytest.raises(routing.ReviewUnavailable):
        asyncio.run(facade_call(route, req, fake, route.binding))
    assert not refreshes and not fake.options and not fake.calls


def test_facade_execution_binding_checks_actual_revision_not_just_store(tmp_path, monkeypatch):
    api()
    route, req, _, fake, tokens = case(tmp_path)
    req = admitted(route, req)
    approved_record = tokens.record
    def admission():
        execution_record = tokens.record
        tokens.record = approved_record
        try:
            return (route, transport_payload(route, req),
                routing.review_transport_controls(route, request=req, test_only=True,
                    supported_parameters=frozenset({"effort", "max_output_tokens"})))
        finally:
            tokens.record = execution_record
    _, wire, controls = admission()
    tokens.record = replace(approved_record, access_token="synthetic-other-access",
        metadata={**approved_record.metadata, "subject": "synthetic-other-subject"})
    refreshes = []
    original = official.refresh_review_registration
    def refresh(*args, **kwargs):
        refreshes.append(True)
        return original(*args, **kwargs)
    monkeypatch.setattr(official, "refresh_review_registration", refresh)
    with pytest.raises(routing.ReviewUnavailable):
        asyncio.run(facade.run_subscription_multimodal_output_async(task=TASK, binding=route.binding,
            **controls, system=wire["system"], content=tuple(wire["content"]), schema=wire["response_schema"],
            timeout_s=route.timeout_s, max_output_bytes=65536, admission=admission, transport=fake, test_only=True))
    assert not refreshes and not fake.options and not fake.calls


@pytest.mark.parametrize("fault", ["phase", "annotation", "late_reasoning", "object", "request_id"])
def test_shared_structure_preserves_subscription_rejections(tmp_path, fault):
    api()
    route, req, _, fake, _ = case(tmp_path)
    reply = fake.reply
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
    with pytest.raises(routing.ReviewUnavailable):
        invoke(route, req, fake)
    assert len(fake.calls) == fake.closed == 1
