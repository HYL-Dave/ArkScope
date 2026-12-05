"""Offline candidate evidence, NOT admission of hard-token enforcement or live use."""

import asyncio
import base64
from dataclasses import replace
import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from claude_agent_sdk import (
    AssistantMessage, ResultMessage, StreamEvent, SystemMessage, TextBlock, ToolResultBlock, ToolUseBlock, UserMessage,
)
from claude_agent_sdk._internal.query import Query
from claude_agent_sdk._internal.transport.subprocess_cli import SubprocessCLITransport

from src.auth_drivers import claude_agent_sdk_runtime as runtime
from src.auth_drivers import subscription_structured_output as facade
from src.auth_drivers.token_store import StoredTokenRecord
from src.sa import article_review_route as routing
from tests.sa_review_delivery_fixtures import (
    canonical_result, delivery_content, delivery_result, transport_payload,
)
from tests.test_sa_article_review_route import CHANNELS, TASK, ceiling, context, private_config, request
from tests.test_sa_article_review_dossiers import (
    assets, make_article, prepare, raw_result, request as dossier_request, snapshot, validate,
)
from tests.test_sa_article_review_decisions import build, packet_for, result as comparison_result


def api():
    assert importlib.util.find_spec("src.auth_drivers.article_review_claude"), "missing Task13 adapter"
    return importlib.import_module("src.auth_drivers.article_review_claude")


class Tokens:
    def __init__(self):
        self.record = StoredTokenRecord(access_token="synthetic-claude-token",
            expires_at="2099-01-01T00:00:00Z", plan_type="pro",
            metadata={"account_id": "synthetic-account"})

    def load(self, **kw):
        assert kw == dict(provider="anthropic", auth_mode="claude_code_oauth", credential_id="local:1")
        return self.record


def case(tmp_path, stage="dossier", live=False, model="claude-sonnet-5-5", budget=10.0):
    ctx = context(tmp_path, CHANNELS[3])
    ctx["route_store"].set(TASK, "anthropic", model, "high")
    ctx["admission_records"][0]["pairing"]["model"] = model
    ctx["admission_records"][0]["limits"]["max_budget_usd"] = 20.0
    tokens = Tokens()
    ctx["token_store"] = tokens
    if live:
        # Synthetic receipt solely to reach the normal control gate, not live evidence.
        ctx["admission_records"][0]["status"] = "live_passed"
    route = routing.resolve_review_route(**ctx)
    req = request(stage, route=route)
    req["generation"] = routing.review_generation(route, stage=stage, max_output_tokens=8192,
                                                  max_budget_usd=budget)
    return route, req, tokens


def admitted(route, req):
    return routing.admit_review_payload(route, request=req, ceiling={**ceiling(route, req),
        "max_budget_usd": req["generation"]["parameters"].get("max_budget_usd")})


def callbacks(route, req):
    def admission():
        return (route, transport_payload(route, req),
            routing.review_transport_controls(route, request=req, test_only=True,
                supported_parameters=frozenset({"effort", "max_output_tokens", "max_budget_usd"})))
    return admission


def facade_kwargs(route, req, fake):
    callback = callbacks(route, req)
    _, wire, controls = callback()
    return dict(task=TASK, binding=route.binding, model=controls["model"], system=wire["system"],
        content=tuple(wire["content"]), schema=wire["response_schema"], effort=controls["effort"],
        max_output_tokens=controls["max_output_tokens"], max_output_bytes=req["bounds"]["max_serialized_bytes"],
        max_budget_usd=controls.get("max_budget_usd"),
        # Only dedicated timeout tests use a short deadline (explicit override).
        timeout_s=10, admission=callback, transport=fake, test_only=True)


@pytest.fixture(autouse=True)
def no_real_execution(monkeypatch):
    def forbidden(*a, **kw):
        pytest.fail("real runtime, string transport, ambient credentials or provider query reached")
    monkeypatch.setattr(facade, "get_token_store", forbidden)
    monkeypatch.setattr(facade, "_claude_transport", forbidden)
    monkeypatch.setattr(facade, "_claude_query", forbidden)
    monkeypatch.setattr(api(), "_claude_query", forbidden)
    monkeypatch.setattr(facade, "require_reviewed_claude_agent_runtime", forbidden)


@pytest.mark.parametrize("stage", ["dossier", "comparison"])
@pytest.mark.parametrize("test_only", [False, True])
def test_normal_dispatch_rejects_unsupported_hard_tokens_before_provider(tmp_path, stage, test_only):
    mod = api()
    route, req, _ = case(tmp_path, stage, live=not test_only)
    calls = []
    def factory(**kw):
        calls.append(kw)
        raise AssertionError("must not construct provider transport")
    with pytest.raises(routing.ReviewUnavailable, match="^review_controls_unsupported$"):
        asyncio.run(mod.ClaudeReviewTransport(transport=factory, test_only=test_only).run(
            route=route, request=admitted(route, req)))
    assert calls == []


def test_direct_facade_also_rejects_unsupported_controls(tmp_path):
    api()
    route, req, _ = case(tmp_path)
    with pytest.raises(routing.ReviewUnavailable, match="^review_controls_unsupported$"):
        asyncio.run(facade.run_subscription_multimodal_output_async(
            **facade_kwargs(route, admitted(route, req), lambda **kw: pytest.fail("dispatch"))))


@pytest.mark.parametrize("stage", ["dossier", "comparison"])
@pytest.mark.parametrize("test_only", [False, True])
def test_direct_runtime_stays_closed_before_preflight_with_env_cap(tmp_path, monkeypatch, stage, test_only):
    mod = api()
    route, req, tokens = case(tmp_path, stage)
    _, wire, controls = callbacks(route, admitted(route, req))()
    monkeypatch.setenv("CLAUDE_CODE_MAX_OUTPUT_TOKENS", "8192")
    monkeypatch.setattr(tokens, "load", lambda **kw: pytest.fail("credential load before closed control gate"))
    with pytest.raises(routing.ReviewUnavailable, match="^review_controls_unsupported$"):
        asyncio.run(mod._multimodal_output(binding=route.binding, timeout_s=1,
            max_output_bytes=req["bounds"]["max_serialized_bytes"], admission=lambda: (wire, controls),
            transport=lambda **kw: pytest.fail("dispatch"), test_only=test_only))


@pytest.mark.parametrize("fault", ["store", "revision"])
def test_facade_actual_binding_before_controls_or_credentials(tmp_path, fault):
    api()
    route, req, tokens = case(tmp_path)
    kw = facade_kwargs(route, admitted(route, req), lambda **kw: pytest.fail("dispatch"))
    if fault == "store":
        kw["binding"] = replace(route.binding, token_store=Tokens())
        assert kw["binding"] == route.binding
    else:
        tokens.record = replace(tokens.record, metadata={"account_id": "different-account"})
    with pytest.raises(routing.ReviewUnavailable, match="^review_pairing_changed$"):
        asyncio.run(facade.run_subscription_multimodal_output_async(**kw))


async def serialized(prompt):
    class Sink:
        def __init__(self):
            self.lines, self.ended = [], 0
        async def write(self, line):
            self.lines.append(json.loads(line))
        async def end_input(self):
            self.ended += 1
    sink = Sink()
    query = Query(sink, is_streaming_mode=True, verbatim_prompts=True)
    # Only the remote run completion wait is replaced; SDK stream_input writes JSON.
    query.wait_for_result_and_end_input = sink.end_input
    await query.stream_input(prompt)
    assert sink.ended == 1
    return sink.lines


@pytest.mark.parametrize("stage,count", [("dossier", 18), ("comparison", 27)])
def test_claude_subscription_transports_pixels_and_schema_prepared_only(tmp_path, assets, stage, count):
    mod = api()
    route, _, tokens = case(tmp_path, stage)
    articles, dossiers, requests, raws = [], [], [], []
    for i in range(1 if stage == "dossier" else 3):
        article = make_article(count if stage == "dossier" else 9,
            body="FULL ORIGINAL " + "x" * 72500 + " ORIGINAL TAIL")
        article = article.model_copy(update={"article_id": f"a{i}",
            "images": tuple(ref.model_copy(update={"id": f"a{i}{ref.id}"}) for ref in article.images)})
        images = prepare(article, assets)
        generation = routing.review_generation(route, stage="dossier", max_output_tokens=8192, max_budget_usd=10.0)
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
        req["generation"] = routing.review_generation(route, stage=stage, max_output_tokens=8192, max_budget_usd=10.0)
        raw = comparison_result(packet, tuple(dossiers))
        raw["abstentions"] = []
    before = snapshot(assets.root)
    req = admitted(route, req)
    _, wire, controls = callbacks(route, req)()
    prompt, options = mod._prepare_call(wire=wire, controls=controls, token=tokens.record.access_token,
        config_dir=str(tmp_path), runtime=SimpleNamespace(cli_path=Path("/synthetic/claude")))
    assert not isinstance(prompt, str)
    lines = asyncio.run(serialized(prompt))
    assert len(lines) == 1 and lines[0]["type"] == "user"
    blocks = lines[0]["message"]["content"]
    projected, schema = delivery_content(req)
    assert len(blocks) == len(projected)
    assert sum(b["type"] == "image" for b in blocks) == count
    for original, block in zip(projected, blocks):
        if original["type"] == "text":
            assert block == {"type": "text", "text": original["text"]}
        else:
            assert block["source"]["type"] == "base64"
            assert block["source"]["media_type"] == "image/png"
            assert base64.b64decode(block["source"]["data"], validate=True) == original["data"]
    assert "ORIGINAL TAIL" in blocks[0]["text"]
    assert req["generation"]["credential_reference"] not in json.dumps(lines)
    command = SubprocessCLITransport(prompt=prompt, options=options)._build_command()
    assert command[command.index("--effort") + 1] == "high"
    assert command[command.index("--model") + 1] == route.provenance.model
    from src.sa.article_review_wire_schema import provider_schema
    assert json.loads(command[command.index("--json-schema") + 1]) == provider_schema(schema, adapter="claude")
    assert options.system_prompt == req["system"]
    assert options.tools == options.allowed_tools == options.setting_sources == []
    assert set(options.disallowed_tools) >= set(runtime.REVIEWED_DISALLOWED_TOOLS)
    assert options.strict_mcp_config and options.mcp_servers == {} and options.permission_mode == "dontAsk"
    assert options.fallback_model is options.resume is None and not options.continue_conversation
    assert options.max_turns is None and options.max_thinking_tokens is None
    assert options.max_budget_usd == 10.0
    assert command[command.index("--max-budget-usd") + 1] == "10.0"
    assert options.env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] == "8192"
    assert options.env["CLAUDE_CODE_OAUTH_TOKEN"] == tokens.record.access_token
    assert all(options.env[k] == "" for k in runtime.CLAUDE_INHERITED_AUTH_ENV)
    assert not any("max-output" in arg for arg in command)
    if stage == "comparison":
        for group in ("event_stock_relations", "rejected_stock_roles", "alternatives"):
            name = schema["properties"][group]["items"]["$ref"].rsplit("/", 1)[-1]
            assert "counterclaim_assessments" in options.output_format["schema"]["$defs"][name]["required"]
    from src.auth_drivers.structured_model_result import validate_output
    delivered = delivery_result(raw, req)
    assert validate_output(delivered, options.output_format["schema"]) == delivered
    assert snapshot(assets.root) == before


def reply(raw=None, model="claude-sonnet-5-5", *, request=None):
    if request is not None:
        raw = delivery_result(raw, request)
    raw = raw if raw is not None else dict(
        kinds=["mixed"], named_subjects=[], claims=[], coverage=dict(paragraph_ids=[], image_ref_ids=[], gaps=[]))
    return [SystemMessage(subtype="init", data=dict(apiKeySource="none", model=model,
        session_id="fixture-session", tools=["StructuredOutput"], mcp_servers=[])),
        AssistantMessage(content=[ToolUseBlock(id="s1", name="StructuredOutput", input=raw)], model=model),
        ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False,
            num_turns=2, session_id="fixture-session", terminal_reason="completed", stop_reason="end_turn",
            structured_output=raw, total_cost_usd=7.5,
            model_usage={model: dict(inputTokens=123, outputTokens=45, cacheReadInputTokens=0,
                cacheCreationInputTokens=0, webSearchRequests=0, costUSD=7.5, contextWindow=100000,
                maxOutputTokens=8192)})]


@pytest.fixture
def prepared_only(monkeypatch):
    """TEST-LOCAL hypothetical gate removal. Never executable-support evidence."""
    mod = api()
    monkeypatch.setattr(runtime, "REVIEW_SUPPORTED_PARAMETERS",
                        frozenset({"effort", "max_output_tokens", "max_budget_usd"}))
    monkeypatch.setattr(runtime, "require_review_controls", lambda controls: None)
    monkeypatch.setattr(facade, "require_reviewed_claude_agent_runtime",
        lambda: SimpleNamespace(cli_path=Path("/synthetic/claude")))
    return mod


class Fake:
    def __init__(self, messages=None, delay=0):
        self.messages = reply() if messages is None else messages
        self.delay, self.calls, self.closed, self.stream_closed = delay, [], 0, 0
        self._process = SimpleNamespace(pid=987654)
    def __call__(self, **kw):
        self.calls.append(kw)
        return self
    async def close(self):
        self.closed += 1
    async def query(self, **kw):
        assert kw["transport"] is self and kw["prompt"] is self.calls[0]["prompt"]
        try:
            await asyncio.sleep(self.delay)
            for message in self.messages:
                yield message
        finally:
            self.stream_closed += 1


def run_prepared(monkeypatch, route, req, fake, **overrides):
    monkeypatch.setattr(api(), "_claude_query", fake.query)
    kw = facade_kwargs(route, admitted(route, req), fake)
    kw.update(overrides)
    return asyncio.run(facade.run_subscription_multimodal_output_async(**kw))


def auxiliary_reply():
    messages = reply()
    messages[-1].model_usage["claude-haiku-5-5"] = dict(
        inputTokens=17, outputTokens=11, cacheReadInputTokens=3,
        cacheCreationInputTokens=5, provider="firstParty", webSearchRequests=0,
        canonicalModel="claude-haiku-5-5", costUSD=.25)
    messages[-1].total_cost_usd = 7.75
    return messages


@pytest.mark.parametrize("cost,status", [(7.75, "completed"), (10.0, "incomplete")])
def test_auxiliary_usage_is_counted_without_changing_answer_model(
    tmp_path, monkeypatch, prepared_only, cost, status
):
    from src.sa.article_review_diagnostics import diagnostic_scope

    route, req, _ = case(tmp_path)
    messages = auxiliary_reply()
    messages[-1].total_cost_usd = cost
    fake = Fake(messages)
    monkeypatch.setattr(api(), "_claude_query", fake.query)
    with diagnostic_scope(requested_model=route.provenance.model) as capture:
        result = asyncio.run(prepared_only.ClaudeReviewTransport(transport=fake, test_only=True).run(
            route=route, request=admitted(route, req)))
    assert result.status == status
    assert (result.raw_json is not None) == (status == "completed")
    assert result.provenance.model == "claude-sonnet-5-5"
    assert result.usage.model_dump() == dict(
        input_tokens=140, output_tokens=56, image_tokens=None, cost_usd=cost)
    assert capture.summary().observed_models == ("claude-sonnet-5-5", "claude-haiku-5-5")
    assert len(fake.calls) == fake.closed == fake.stream_closed == 1


@pytest.mark.parametrize("position", ["init", "structured", "text", "later"])
def test_auxiliary_model_cannot_author_init_or_any_assistant(
    tmp_path, monkeypatch, prepared_only, position
):
    route, req, _ = case(tmp_path)
    messages = auxiliary_reply()
    if position == "init":
        messages[0].data["model"] = "claude-haiku-5-5"
    elif position == "structured":
        messages[1].model = "claude-haiku-5-5"
    else:
        messages.insert(1 if position == "text" else 2,
            AssistantMessage(model="claude-haiku-5-5", content=[TextBlock(text="auxiliary")]))
    with pytest.raises(routing.ReviewUnavailable) as caught:
        run_prepared(monkeypatch, route, req, Fake(messages))
    assert caught.value.failure.detail == "claude_model_mismatch"


@pytest.fixture
def registered_sonnet_alias(monkeypatch):
    from src import model_capabilities

    alias = "claude-sonnet-reviewed-alias"
    cap = replace(model_capabilities.capability_for("claude-sonnet-5-5"), aliases=(alias,))
    monkeypatch.setitem(model_capabilities._BY_EXACT, cap.id, cap)
    monkeypatch.setitem(model_capabilities._BY_EXACT, alias, cap)
    return alias


@pytest.mark.parametrize("position", ["init", "structured", "text", "later"])
def test_registered_alias_can_author_init_and_assistants(
    tmp_path, monkeypatch, prepared_only, registered_sonnet_alias, position
):
    route, req, _ = case(tmp_path)
    messages = auxiliary_reply()
    alias = registered_sonnet_alias
    if position == "init":
        messages[0].data["model"] = alias
    elif position == "structured":
        messages[1].model = alias
    else:
        messages.insert(1 if position == "text" else 2,
            AssistantMessage(model=alias, content=[TextBlock(text="selected model alias")]))
    fake = Fake(messages)
    monkeypatch.setattr(api(), "_claude_query", fake.query)
    result = asyncio.run(prepared_only.ClaudeReviewTransport(transport=fake, test_only=True).run(
        route=route, request=admitted(route, req)))
    assert result.status == "completed" and result.raw_json is not None
    assert result.provenance.model == "claude-sonnet-5-5"
    assert result.usage.input_tokens == 140 and result.usage.output_tokens == 56


def test_selected_formal_alias_accepts_canonical_model(registered_sonnet_alias):
    api()._require_model("claude-sonnet-5-5", registered_sonnet_alias)


def test_answer_identity_still_rejects_prefix_only_snapshot():
    with pytest.raises(routing.ReviewUnavailable) as caught:
        api()._require_model("claude-sonnet-5-5-20990101", "claude-sonnet-5-5")
    assert caught.value.failure.detail == "claude_model_mismatch"


@pytest.mark.parametrize("model", ["unknown-model", "gpt-6-luna", "claude-haiku-5-5-20990101",
                                  " CLAUDE-HAIKU-5-5 "])
def test_auxiliary_usage_requires_registered_anthropic_key(tmp_path, monkeypatch, prepared_only, model):
    route, req, _ = case(tmp_path)
    messages = auxiliary_reply()
    row = messages[-1].model_usage.pop("claude-haiku-5-5")
    messages[-1].model_usage[model] = {**row, "canonicalModel": model}
    with pytest.raises(routing.ReviewUnavailable) as caught:
        run_prepared(monkeypatch, route, req, Fake(messages))
    assert caught.value.failure.detail == "claude_model_mismatch"


@pytest.mark.parametrize("ledger", [None, {}, "auxiliary_only"])
def test_auxiliary_usage_requires_requested_model(tmp_path, monkeypatch, prepared_only, ledger):
    route, req, _ = case(tmp_path)
    messages = auxiliary_reply()
    if ledger == "auxiliary_only":
        messages[-1].model_usage.pop(route.provenance.model)
    else:
        messages[-1].model_usage = ledger
    with pytest.raises(routing.ReviewUnavailable) as caught:
        run_prepared(monkeypatch, route, req, Fake(messages))
    assert caught.value.failure.detail == "claude_usage_shape"


@pytest.mark.parametrize("count,input_tokens,output_tokens", [(8, 242, 122), (9, 259, 133)])
def test_auxiliary_usage_counts_all_models_with_bounded_diagnostics(
    tmp_path, monkeypatch, prepared_only, count, input_tokens, output_tokens
):
    from src.sa.article_review_diagnostics import diagnostic_scope

    route, req, _ = case(tmp_path)
    messages = auxiliary_reply()
    row = messages[-1].model_usage["claude-haiku-5-5"]
    from dataclasses import replace
    from src import model_capabilities as registry

    for index in range(count - 2):
        model = f"claude-aux-fixture-{index}"
        monkeypatch.setitem(registry._BY_EXACT, model, replace(registry.capability_for("claude-opus-5-5"), id=model))
        messages[-1].model_usage[model] = {**row, "canonicalModel": model}
    with diagnostic_scope(requested_model=route.provenance.model) as capture:
        result = run_prepared(monkeypatch, route, req, Fake(messages))
        assert result["status"] == "completed"
        assert result["usage"]["input_tokens"] == input_tokens
        assert result["usage"]["output_tokens"] == output_tokens
        assert capture.summary().observed_models == tuple(messages[-1].model_usage)[:8]


@pytest.mark.parametrize("field,value,detail", [
    ("provider", "bedrock", "claude_usage_provider"),
    ("provider", "", "claude_usage_provider"),
    ("webSearchRequests", 1, "claude_usage_web_search"),
    ("canonicalModel", "claude-sonnet-5-5", "claude_model_mismatch"),
    ("canonicalModel", "", "claude_model_mismatch"),
])
def test_auxiliary_usage_guards(tmp_path, monkeypatch, prepared_only, field, value, detail):
    route, req, _ = case(tmp_path)
    messages = auxiliary_reply()
    row = messages[-1].model_usage["claude-haiku-5-5"]
    if value == "missing":
        row.pop(field)
    else:
        row[field] = value
    with pytest.raises(routing.ReviewUnavailable) as caught:
        run_prepared(monkeypatch, route, req, Fake(messages))
    assert caught.value.failure.detail == detail


@pytest.mark.parametrize("model", ["claude-sonnet-5-5", "claude-haiku-5-5"])
@pytest.mark.parametrize("field", ["provider", "webSearchRequests", "canonicalModel"])
@pytest.mark.parametrize("value", [None, "missing"])
def test_model_usage_optional_fields_have_same_tolerances(
    tmp_path, monkeypatch, prepared_only, model, field, value
):
    route, req, _ = case(tmp_path)
    messages = auxiliary_reply()
    row = messages[-1].model_usage[model]
    if value == "missing":
        row.pop(field, None)
    else:
        row[field] = value
    result = run_prepared(monkeypatch, route, req, Fake(messages))
    assert result["status"] == "completed"
    assert result["usage"] == dict(input_tokens=140, output_tokens=56, image_tokens=None, cost_usd=7.75)


def test_auxiliary_usage_accepts_registered_anthropic_alias(tmp_path, monkeypatch, prepared_only):
    from src import model_capabilities

    alias = "claude-haiku-reviewed-alias"
    cap = replace(model_capabilities.capability_for("claude-haiku-5-5"), aliases=(alias,))
    monkeypatch.setitem(model_capabilities._BY_EXACT, cap.id, cap)
    monkeypatch.setitem(model_capabilities._BY_EXACT, alias, cap)
    route, req, _ = case(tmp_path)
    messages = auxiliary_reply()
    row = messages[-1].model_usage.pop("claude-haiku-5-5")
    messages[-1].model_usage[alias] = {**row, "canonicalModel": alias}
    result = run_prepared(monkeypatch, route, req, Fake(messages))
    assert result["status"] == "completed"
    assert result["usage"]["input_tokens"] == 140 and result["usage"]["output_tokens"] == 56


@pytest.mark.parametrize("auxiliary_first", [False, True])
@pytest.mark.parametrize("main_loop", [None, dict(input_tokens=101, output_tokens=29,
    cache_creation_input_tokens=7, cache_read_input_tokens=13, web_search_requests=0)])
def test_auxiliary_ledger_order_preserves_main_loop_and_aggregate(auxiliary_first, main_loop):
    message = auxiliary_reply()[-1]
    message.usage = main_loop
    if auxiliary_first:
        primary = message.model_usage.pop("claude-sonnet-5-5")
        message.model_usage["claude-sonnet-5-5"] = primary
    observation = api()._review_usage_observation(message, "claude-sonnet-5-5")
    assert observation == dict(basis="claude_model_usage", main_loop=main_loop,
        values=dict(input_tokens=140, output_tokens=56, cache_creation_input_tokens=5,
                    cache_read_input_tokens=3, web_search_requests=0))


@pytest.mark.parametrize("field", ["inputTokens", "outputTokens", "cacheReadInputTokens",
                                   "cacheCreationInputTokens", "webSearchRequests"])
@pytest.mark.parametrize("value", [-1, True, 1.5, "1", 2**53])
def test_auxiliary_usage_rejects_invalid_counters(tmp_path, monkeypatch, prepared_only, field, value):
    route, req, _ = case(tmp_path)
    messages = auxiliary_reply()
    messages[-1].model_usage["claude-haiku-5-5"][field] = value
    with pytest.raises(routing.ReviewUnavailable) as caught:
        run_prepared(monkeypatch, route, req, Fake(messages))
    assert caught.value.failure.detail == "claude_usage_shape"


@pytest.mark.parametrize("field", ["inputTokens", "outputTokens", "cacheReadInputTokens",
                                   "cacheCreationInputTokens"])
def test_auxiliary_usage_rejects_counter_sum_overflow(tmp_path, monkeypatch, prepared_only, field):
    route, req, _ = case(tmp_path)
    messages = auxiliary_reply()
    messages[-1].model_usage[route.provenance.model][field] = 2**53 - 1
    with pytest.raises(routing.ReviewUnavailable) as caught:
        run_prepared(monkeypatch, route, req, Fake(messages))
    assert caught.value.failure.detail == "claude_usage_shape"


def test_prepared_envelope_usage_cleanup_and_one_dispatch(tmp_path, monkeypatch, prepared_only):
    route, req, _ = case(tmp_path)
    fake, reaped = Fake(), []
    async def reap(pid, **kw):
        reaped.append(pid)
    monkeypatch.setattr(facade, "_reap_owned_child", reap)
    result = run_prepared(monkeypatch, route, req, fake)
    assert result["value"] == fake.messages[-1].structured_output
    assert result["observed_model"] == route.provenance.model and result["status"] == "completed"
    assert result["usage"] == dict(input_tokens=123, output_tokens=45, image_tokens=None, cost_usd=7.5)
    assert len(fake.calls) == fake.closed == fake.stream_closed == 1
    assert reaped == [987654] and not Path(fake.calls[0]["options"].cwd).exists()


@pytest.mark.parametrize("signal", ["max_tokens", "model_context_window_exceeded", "continuation_user"])
def test_prepared_notices_defer_to_result_but_injected_user_stays_rejected(tmp_path, monkeypatch, prepared_only, signal):
    route, req, _ = case(tmp_path)
    if signal in {"max_tokens", "model_context_window_exceeded"}:
        frame = StreamEvent(uuid="limit", session_id="fixture-session", event=dict(
            type="message_delta", delta=dict(stop_reason=signal, stop_sequence=None),
            usage=dict(output_tokens=8192)))
    elif signal == "assistant_limit_error":
        frame = AssistantMessage(content=[TextBlock(text="output limit reached")],
            model=route.provenance.model, error="max_output_tokens")
    elif signal == "continuation_user":
        frame = UserMessage(content="Continue from where you left off.")
    else:
        frame = SystemMessage(subtype="status", data=dict(status="requesting", session_id="fixture-session"))
    messages = reply()
    messages.insert(1, frame)
    fake, reaped = Fake(messages), []
    async def reap(pid, **kw):
        reaped.append(pid)
    monkeypatch.setattr(facade, "_reap_owned_child", reap)
    if signal == "continuation_user":
        with pytest.raises(routing.ReviewUnavailable, match="^review_result_invalid$"):
            run_prepared(monkeypatch, route, req, fake)
    else:
        result = run_prepared(monkeypatch, route, req, fake)
        assert result["status"] == "completed"
        assert result["stream_notes"] == [dict(type="StreamEvent", count=1)]
    assert len(fake.calls) == fake.closed == fake.stream_closed == 1
    assert reaped == [987654] and not Path(fake.calls[0]["options"].cwd).exists()


@pytest.mark.parametrize("reported_cap", [2048, 8192, 65536])
@pytest.mark.parametrize("aggregate", [8192, 8193, 32768])
def test_prepared_run_usage_is_not_a_per_request_limit_or_model_metadata(
    tmp_path, monkeypatch, prepared_only, reported_cap, aggregate
):
    """Continuation may consume more than one request cap within the run budget."""
    route, req, _ = case(tmp_path)
    fake = Fake()
    row = fake.messages[-1].model_usage[route.provenance.model]
    row.update(outputTokens=aggregate, maxOutputTokens=reported_cap)
    envelope = run_prepared(monkeypatch, route, req, fake)
    assert envelope["status"] == "completed"
    assert envelope["usage"]["output_tokens"] == aggregate
    assert len(fake.calls) == fake.closed == fake.stream_closed == 1


@pytest.mark.parametrize("fault", ["auth", "missing_init", "init_model", "assistant_model", "usage_model",
    "missing_model", "snapshot", "tools", "mcp", "read", "schema", "turns", "session", "terminal",
    "tokens", "bytes", "secret", "nan", "provider_error"])
def test_prepared_rejects_bad_evidence_without_repair(tmp_path, monkeypatch, prepared_only, fault):
    route, req, tokens = case(tmp_path)
    messages = reply()
    init, assistant, result = messages
    if fault == "auth": init.data["apiKeySource"] = "api_key"
    elif fault == "missing_init": messages.pop(0)
    elif fault == "init_model": init.data["model"] = "claude-opus-5-5"
    elif fault == "assistant_model": assistant.model = "claude-opus-5-5"
    elif fault == "usage_model": result.model_usage = {"claude-opus-5-5": {}}
    elif fault == "missing_model": init.data.pop("model")
    elif fault == "snapshot": init.data["model"] += "-20990101"
    elif fault == "tools": init.data["tools"].append("Read")
    elif fault == "mcp": init.data["mcp_servers"] = [{}]
    elif fault == "read": assistant.content = [ToolUseBlock(id="bad", name="Read", input={"path": "/secret"})]
    elif fault == "schema": result.structured_output = {"plausible": True}
    elif fault == "turns": result.num_turns = 0
    elif fault == "session": result.session_id = "another-session"
    elif fault == "terminal": result.terminal_reason = None
    elif fault == "tokens": result.model_usage[route.provenance.model]["outputTokens"] = -1
    elif fault == "bytes": result.result = "x" * (req["bounds"]["max_serialized_bytes"] + 1)
    elif fault == "secret": result.structured_output["coverage"]["gaps"] = [tokens.record.access_token]
    elif fault == "nan": result.model_usage[route.provenance.model]["outputTokens"] = float("nan")
    elif fault == "provider_error": result.is_error = True
    fake = Fake(messages)
    with pytest.raises(routing.ReviewUnavailable) as error:
        run_prepared(monkeypatch, route, req, fake)
    assert str(error.value) in {"review_result_invalid", "review_result_limit", "review_transport_failed"}
    assert tokens.record.access_token not in str(error.value)
    assert len(fake.calls) == fake.closed == 1


def test_prepared_timeout_cleanup(tmp_path, monkeypatch, prepared_only):
    route, req, _ = case(tmp_path)
    fake = Fake(delay=1)
    with pytest.raises(routing.ReviewUnavailable, match="^review_timeout$"):
        run_prepared(monkeypatch, route, req, fake, timeout_s=.5)
    assert len(fake.calls) == fake.closed == fake.stream_closed == 1


@pytest.mark.parametrize("fault", ["store", "revision", "wire", "controls"])
def test_prepared_final_admission_after_factory(tmp_path, monkeypatch, prepared_only, fault):
    route, req, tokens = case(tmp_path)
    req = admitted(route, req)
    fake = Fake()
    kw = facade_kwargs(route, req, fake)
    def factory(**options):
        if fault == "store": object.__setattr__(route.binding, "token_store", Tokens())
        elif fault == "revision": tokens.record = replace(tokens.record, metadata={"account_id": "other"})
        elif fault == "wire": req["content"][0]["text"] = "changed"
        else: req["generation"]["parameters"]["max_output_tokens"] = 8000
        return fake(**options)
    kw["transport"] = factory
    monkeypatch.setattr(api(), "_claude_query", fake.query)
    with pytest.raises(routing.ReviewUnavailable):
        asyncio.run(facade.run_subscription_multimodal_output_async(**kw))
    assert fake.closed == 1 and fake.stream_closed == 0


@pytest.mark.parametrize("stage,model", [("dossier", "claude-sonnet-5-5"),
    ("comparison", "claude-sonnet-5-5"), ("dossier", "claude-fable-5-2"), ("comparison", "claude-fable-5-2")])
def test_prepared_adapter_stamps_only_valid_model_result(tmp_path, monkeypatch, prepared_only, stage, model):
    route, req, _ = case(tmp_path, stage, model=model)
    raw = canonical_result(req)
    fake = Fake(reply(raw, model=model, request=req))
    monkeypatch.setattr(api(), "_claude_query", fake.query)
    result = asyncio.run(prepared_only.ClaudeReviewTransport(transport=fake, test_only=True).run(
        route=route, request=admitted(route, req)))
    assert result.raw_value == raw
    assert result.provenance == route.provenance and result.status == "completed"
    assert len(fake.calls) == fake.closed == 1
    options = fake.calls[0]["options"]
    assert options.model == model and options.effort == "high"
    assert options.env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] == "8192"


@pytest.mark.parametrize("stop,status,model", [("refusal", "refused", "claude-sonnet-5-5"),
    ("max_tokens", "incomplete", "claude-sonnet-5-5"), ("refusal", "refused", "claude-fable-5-2")])
def test_prepared_non_success_never_returns_value(tmp_path, monkeypatch, prepared_only, stop, status, model):
    route, req, _ = case(tmp_path, model=model)
    messages = reply(model=model)
    messages[-1].stop_reason = stop
    envelope = run_prepared(monkeypatch, route, req, Fake(messages))
    assert envelope["status"] == status and envelope["value"] is None
    assert envelope["refusal"] == (status == "refused")


def test_prepared_unknown_usage_is_not_zero_or_pricing(tmp_path, monkeypatch, prepared_only):
    route, req, _ = case(tmp_path)
    messages = reply()
    messages[-1].model_usage = {route.provenance.model: {}}
    messages[-1].usage = {"input_tokens": 123, "output_tokens": 45}
    envelope = run_prepared(monkeypatch, route, req, Fake(messages))
    assert envelope["usage"] == dict(input_tokens=None, output_tokens=None, image_tokens=None, cost_usd=7.5)


@pytest.mark.parametrize("when", ["factory", "response"])
def test_prepared_allows_same_account_token_rotation(tmp_path, monkeypatch, prepared_only, when):
    route, req, tokens = case(tmp_path)
    fake = Fake()
    def rotate():
        tokens.record = replace(tokens.record, access_token="synthetic-rotated",
            metadata={**tokens.record.metadata, "id_token": "synthetic-id-rotated"})
    def factory(**options):
        rotate()
        return fake(**options)
    original = fake.query
    async def query(**kwargs):
        async for msg in original(**kwargs):
            if isinstance(msg, ResultMessage): rotate()
            yield msg
    monkeypatch.setattr(api(), "_claude_query", query if when == "response" else fake.query)
    kw = facade_kwargs(route, admitted(route, req), factory if when == "factory" else fake)
    assert asyncio.run(facade.run_subscription_multimodal_output_async(**kw))["status"] == "completed"
    assert fake.calls[0]["options"].env["CLAUDE_CODE_OAUTH_TOKEN"] == "synthetic-claude-token"


def test_archive_redacts_the_credentials_actually_consumed_after_rotation(tmp_path, monkeypatch, prepared_only):
    from src.sa.article_review_transport_archive import capture_scope
    from tests.test_sa_article_review_transport_archive import capture

    route, req, tokens = case(tmp_path)
    old = tokens.record.access_token
    tokens.record = replace(tokens.record, access_token="synthetic-rotated-access",
        refresh_token="synthetic-rotated-refresh", metadata={**tokens.record.metadata,
            "id_token": "synthetic-rotated-id"})
    messages = reply()
    messages.insert(1, SystemMessage(subtype="notice", data={"prose":
        "synthetic-rotated-access synthetic-rotated-refresh synthetic-rotated-id"}))
    recorder, records = capture(secrets=(old,))
    fake = Fake(messages)
    with capture_scope(recorder):
        result = run_prepared(monkeypatch, route, req, fake)
    recorder.finish("completed")
    assert result["status"] == "completed"
    saved = b"".join(data or b"" for _, data in records)
    assert b"synthetic-rotated" not in saved and b"[REDACTED]" in saved
    assert fake.calls[0]["options"].env["CLAUDE_CODE_OAUTH_TOKEN"] == "synthetic-rotated-access"


def test_prepared_runtime_incompatible_precedes_token_work(tmp_path, monkeypatch, prepared_only):
    route, req, _ = case(tmp_path)
    fake = Fake()
    def incompatible():
        raise runtime.ClaudeAgentSdkRuntimeIncompatible("synthetic-secret")
    monkeypatch.setattr(facade, "require_reviewed_claude_agent_runtime", incompatible)
    with pytest.raises(routing.ReviewUnavailable, match="^review_transport_failed$"):
        run_prepared(monkeypatch, route, req, fake)
    assert fake.calls == []


@pytest.mark.parametrize("fault", ["raise", "stall"])
def test_prepared_cleanup_failure_cannot_be_success(tmp_path, monkeypatch, prepared_only, fault):
    route, req, _ = case(tmp_path)
    fake = Fake()
    async def bad_close():
        fake.closed += 1
        if fault == "raise": raise RuntimeError("synthetic-secret")
        await asyncio.sleep(10)
    fake.close = bad_close
    monkeypatch.setattr(facade, "_CLAUDE_SHUTDOWN_TIMEOUT_S", .01)
    with pytest.raises(routing.ReviewUnavailable, match="^review_cleanup_failed$"):
        run_prepared(monkeypatch, route, req, fake)
    assert fake.closed == fake.stream_closed == 1


def test_prepared_cancellation_closes_and_reaps(tmp_path, monkeypatch, prepared_only):
    route, req, _ = case(tmp_path)
    fake, reaped = Fake(), []
    async def scenario():
        started = asyncio.Event()
        async def query(**kw):
            try:
                started.set()
                await asyncio.sleep(10)
                yield None
            finally:
                fake.stream_closed += 1
        async def reap(pid, **kw): reaped.append(pid)
        monkeypatch.setattr(api(), "_claude_query", query)
        monkeypatch.setattr(facade, "_reap_owned_child", reap)
        task = asyncio.create_task(facade.run_subscription_multimodal_output_async(
            **facade_kwargs(route, admitted(route, req), fake)))
        await asyncio.wait_for(started.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError): await task
    asyncio.run(scenario())
    assert fake.closed == fake.stream_closed == 1 and reaped == [987654]


@pytest.mark.parametrize("phase,outcome", [
    ("stream", "complete"), ("child", "complete"), ("reap", "complete"),
    ("stream", "deadline"), ("child", "deadline"), ("reap", "deadline"),
    ("stream", "error"), ("child", "error"),
])
def test_prepared_first_cancellation_during_cleanup_is_observed(
        tmp_path, monkeypatch, prepared_only, phase, outcome):
    route, req, _ = case(tmp_path)
    fake = Fake()
    events, interrupted, unobserved = [], [], []
    original_reap = facade._reap_owned_child

    async def scenario():
        baseline = asyncio.all_tasks()
        entered, release = asyncio.Event(), asyncio.Event()
        asyncio.get_running_loop().set_exception_handler(lambda loop, context: unobserved.append(context))

        async def close(name):
            events.append(name + "_start")
            try:
                if phase == name:
                    entered.set()
                    await release.wait()
                    if outcome == "error":
                        raise RuntimeError("synthetic-cleanup-error")
            except asyncio.CancelledError:
                interrupted.append(name)
                raise
            finally:
                events.append(name + "_end")

        class Stream:
            def __init__(self):
                self.messages = iter(fake.messages)
            def __aiter__(self):
                return self
            async def __anext__(self):
                return next(self.messages)
            async def aclose(self):
                await close("stream")

        def waitpid(pid, flags):
            assert pid == 987654 and flags == facade.os.WNOHANG
            if phase == "reap" and not release.is_set():
                entered.set()
                return 0, 0
            return pid, 0

        async def reap(pid):
            events.append("reap_start")
            try:
                # Real owned-PID polling and deadline, only waitpid is synthetic.
                await original_reap(pid, timeout_s=.1)
            except asyncio.CancelledError:
                interrupted.append("reap")
                raise
            finally:
                events.append("reap_end")

        monkeypatch.setattr(fake, "close", lambda: close("child"))
        monkeypatch.setattr(api(), "_claude_query", lambda **kw: Stream())
        monkeypatch.setattr(facade, "_reap_owned_child", reap)
        monkeypatch.setattr(facade.os, "waitpid", waitpid)
        monkeypatch.setattr(facade, "_CLAUDE_SHUTDOWN_TIMEOUT_S", .1)
        task = asyncio.create_task(facade.run_subscription_multimodal_output_async(
            **facade_kwargs(route, admitted(route, req), fake)))
        await asyncio.wait_for(entered.wait(), 2)
        directory = Path(fake.calls[0]["options"].cwd)
        assert directory.is_dir()
        task.cancel()
        # Let cancellation reach the owner, while the selected phase remains held.
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        returned_early = task.done()
        if outcome != "deadline":
            release.set()
        done, _ = await asyncio.wait({task}, timeout=1)
        assert done, "cleanup must retain its deadlines after caller cancellation"
        with pytest.raises(asyncio.CancelledError):
            task.result()
        await asyncio.sleep(0)
        expected = ["stream_start", "stream_end", "child_start", "child_end", "reap_start", "reap_end"]
        assert sorted(events) == sorted(expected)
        assert events.index("stream_start") < events.index("child_start") < events.index("reap_start")
        if outcome != "deadline":
            assert events == expected
        assert not directory.exists()
        assert not returned_early, "caller returned while owned cleanup was still pending"
        assert interrupted == ([phase] if outcome == "deadline" and phase != "reap" else [])
        assert not (asyncio.all_tasks() - baseline), "shielded cleanup must be joined, not abandoned"
        assert not unobserved

    asyncio.run(scenario())


@pytest.mark.parametrize("fault", ["loaded_record", "response_revision", "old_callback"])
def test_prepared_actual_consumed_record_and_callback_contract(tmp_path, monkeypatch, prepared_only, fault):
    route, req, tokens = case(tmp_path)
    fake = Fake()
    kw = facade_kwargs(route, admitted(route, req), fake)
    callback = kw["admission"]
    triple = callback()
    kw["admission"] = lambda: triple
    if fault == "old_callback":
        kw["admission"] = lambda: triple[1:]
    elif fault == "loaded_record":
        # Admission reads the real record; the runtime's consumed record differs.
        def preflight(call, **kwargs):
            async def result():
                return replace(tokens.record, metadata={"account_id": "other"})
            return result()
        monkeypatch.setattr(facade, "_run_sync_preflight", preflight)
    else:
        original = fake.query
        async def query(**kwargs):
            async for msg in original(**kwargs):
                if isinstance(msg, ResultMessage):
                    tokens.record = replace(tokens.record, metadata={"account_id": "other"})
                yield msg
        monkeypatch.setattr(api(), "_claude_query", query)
    with pytest.raises(routing.ReviewUnavailable):
        asyncio.run(facade.run_subscription_multimodal_output_async(**kw))
    assert len(fake.calls) == (fault == "response_revision")


@pytest.mark.parametrize("observed,selected", [
    ("claude-sonnet-5-5", "claude-sonnet-5-5"),
    ("claude-haiku-5-5", "claude-haiku-5-5"),
])
def test_prepared_exact_model(observed, selected):
    api()._require_model(observed, selected)


def test_prepared_rejects_inconsistent_canonical_model_usage(tmp_path, monkeypatch, prepared_only):
    route, req, _ = case(tmp_path)
    fake = Fake()
    fake.messages[-1].model_usage[route.provenance.model]["canonicalModel"] = "claude-opus-5-5"
    with pytest.raises(routing.ReviewUnavailable):
        run_prepared(monkeypatch, route, req, fake)


def test_prepared_does_not_enable_cli_retry_or_compaction(tmp_path):
    mod = api()
    route, req, tokens = case(tmp_path)
    _, wire, controls = callbacks(route, admitted(route, req))()
    _, options = mod._prepare_call(wire=wire, controls=controls, token=tokens.record.access_token,
        config_dir=str(tmp_path), runtime=SimpleNamespace(cli_path=Path("/synthetic/claude")))
    assert options.env.get("CLAUDE_CODE_MAX_RETRIES") == "0"
    assert options.env.get("DISABLE_AUTO_COMPACT") == "1"


@pytest.mark.parametrize("fault", [None, "unknown", "duplicate", "human", "parent"])
def test_prepared_structured_output_terminal_protocol(tmp_path, monkeypatch, prepared_only, fault):
    route, req, _ = case(tmp_path)
    messages = reply()
    frame = UserMessage(content=[ToolResultBlock(tool_use_id="s1", content="structured output recorded")])
    if fault == "unknown": frame.content[0].tool_use_id = "other"
    elif fault == "error": frame.content[0].is_error = True
    elif fault == "human": frame.content = "new prompt"
    elif fault == "parent": frame.parent_tool_use_id = "another-agent"
    messages.insert(2, frame)
    if fault == "duplicate": messages.insert(3, frame)
    fake = Fake(messages)
    if fault:
        with pytest.raises(routing.ReviewUnavailable):
            run_prepared(monkeypatch, route, req, fake)
    else:
        assert run_prepared(monkeypatch, route, req, fake)["status"] == "completed"
    assert len(fake.calls) == fake.closed == 1


def test_supported_declaration_cannot_admit_required_hard_tokens(tmp_path):
    api()
    route, req, _ = case(tmp_path)
    with pytest.raises(routing.ReviewUnavailable, match="^review_controls_unsupported$"):
        routing.review_transport_controls(route, request=admitted(route, req), test_only=True,
            supported_parameters=runtime.REVIEW_SUPPORTED_PARAMETERS)


@pytest.mark.parametrize("model", ["claude-sonnet-5-5", "claude-opus-5-5", "claude-opus-5-5", "claude-haiku-5-5"])
@pytest.mark.parametrize("configured,effective", [(2048, "2048"), (128000, "128000"), (200000, "128000")])
@pytest.mark.parametrize("budget", [None, 10.0])
def test_prepared_effective_request_cap_and_run_budget_are_distinct(
    tmp_path, monkeypatch, model, configured, effective, budget
):
    mod = api()
    route, req, tokens = case(tmp_path)
    _, wire, controls = callbacks(route, admitted(route, req))()
    controls.update(model=model, max_output_tokens=configured, max_budget_usd=budget)
    monkeypatch.setenv("CLAUDE_CODE_MAX_OUTPUT_TOKENS", "999999")
    prompt, options = mod._prepare_call(wire=wire, controls=controls, token=tokens.record.access_token,
        config_dir=str(tmp_path), runtime=SimpleNamespace(cli_path=Path("/synthetic/claude")))
    command = SubprocessCLITransport(prompt=prompt, options=options)._build_command()
    assert options.env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] == effective
    assert options.max_budget_usd == budget
    if budget is None:
        assert "--max-budget-usd" not in command
    else:
        assert command[command.index("--max-budget-usd") + 1] == "10.0"
    assert not options.include_partial_messages
    assert options.max_turns is None and options.fallback_model is None


@pytest.mark.parametrize("field,bad", [
    ("max_budget_usd", 0), ("max_budget_usd", True),
    ("max_budget_usd", "10"), ("max_budget_usd", float("nan")), ("max_budget_usd", float("inf")),
    ("max_output_tokens", True), ("max_output_tokens", 0), ("max_output_tokens", 1.5),
    ("model", "claude-sonnet-5-5-20990101"), ("model", "sonnet"),
])
def test_prepared_control_mapping_rejects_unreviewed_values(tmp_path, field, bad):
    route, req, tokens = case(tmp_path)
    _, wire, controls = callbacks(route, admitted(route, req))()
    controls[field] = bad
    with pytest.raises(routing.ReviewUnavailable, match="^review_controls_unsupported$"):
        api()._prepare_call(wire=wire, controls=controls, token=tokens.record.access_token,
            config_dir=str(tmp_path), runtime=SimpleNamespace(cli_path=Path("/synthetic/claude")))


@pytest.mark.parametrize("signal", ["assistant_limit", "requesting", "continuation", "continuation_blocks"])
def test_prepared_output_limit_cannot_continue_but_status_notice_is_informational(tmp_path, monkeypatch, prepared_only, signal):
    route, req, _ = case(tmp_path)
    continuation = ("Output token limit hit. Resume directly \u2014 no apology, no recap of what you were doing. "
                    "Pick up mid-thought if that is where the cut happened. Break remaining work into smaller pieces.")
    frames = {
        "assistant_limit": AssistantMessage(content=[TextBlock(text="output limit reached")],
            model=route.provenance.model, error="max_output_tokens"),
        "requesting": SystemMessage(subtype="status", data=dict(status="requesting", session_id="fixture-session")),
        "continuation": UserMessage(content=continuation),
        "continuation_blocks": UserMessage(content=[TextBlock(text=continuation)]),
    }
    messages = reply()
    messages.insert(1, frames[signal])
    messages[-1].num_turns = 5
    messages[-1].model_usage[route.provenance.model]["outputTokens"] = 32768
    fake = Fake(messages)
    if signal == "requesting":
        envelope = run_prepared(monkeypatch, route, req, fake)
        assert envelope["status"] == "completed" and envelope["value"] == messages[-1].structured_output
        assert envelope["usage"]["output_tokens"] == 32768
    else:
        with pytest.raises(routing.ReviewUnavailable, match="^review_result_invalid$"):
            run_prepared(monkeypatch, route, req, fake)
    assert len(fake.calls) == fake.closed == fake.stream_closed == 1


def test_prepared_partial_structured_attempt_is_not_the_final_result(tmp_path, monkeypatch, prepared_only):
    route, req, _ = case(tmp_path)
    messages = reply()
    messages[1:1] = [
        AssistantMessage(content=[ToolUseBlock(id="partial", name="StructuredOutput", input={})],
                         model=route.provenance.model),
        UserMessage(content=[ToolResultBlock(tool_use_id="partial", content="invalid schema", is_error=True)]),
    ]
    fake = Fake(messages)
    envelope = run_prepared(monkeypatch, route, req, fake)
    assert envelope["status"] == "completed" and envelope["value"] == messages[-1].structured_output
    assert len(fake.calls) == 1


@pytest.mark.parametrize("cost", [9.999, 10.0, 10.001])
@pytest.mark.parametrize("budget", [None, 10.0])
def test_prepared_budget_threshold_discards_even_a_valid_success_at_equality(
    tmp_path, monkeypatch, prepared_only, cost, budget
):
    route, req, _ = case(tmp_path, budget=budget)
    fake = Fake()
    fake.messages[-1].total_cost_usd = cost
    envelope = run_prepared(monkeypatch, route, req, fake)
    completed = budget is None or cost < 10
    assert envelope["status"] == ("completed" if completed else "incomplete")
    assert (envelope["value"] is not None) == completed
    assert envelope["usage"] == dict(input_tokens=123, output_tokens=45, image_tokens=None, cost_usd=cost)


@pytest.mark.parametrize("cost", [10.0, 12.0, None, float("nan")])
@pytest.mark.parametrize("budget", [None, 10.0])
def test_prepared_budget_terminal_retains_usage_and_never_accepts_value(
    tmp_path, monkeypatch, prepared_only, cost, budget
):
    route, req, _ = case(tmp_path, budget=budget)
    messages = reply()
    messages[-1].subtype = "error_max_budget_usd"
    messages[-1].is_error = True
    messages[-1].terminal_reason = "budget_exhausted"
    messages[-1].errors = ["PRIVATE-CLI-BUDGET-CANARY"]
    messages[-1].total_cost_usd = cost
    messages[-1].model_usage[route.provenance.model]["costUSD"] = cost
    fake = Fake(messages)
    monkeypatch.setattr(api(), "_claude_query", fake.query)
    result = asyncio.run(prepared_only.ClaudeReviewTransport(transport=fake, test_only=True).run(
        route=route, request=admitted(route, req)))
    assert result.status == "incomplete" and result.raw_json is None and not result.refusal
    assert result.usage.input_tokens == 123 and result.usage.output_tokens == 45
    assert result.usage.cost_usd == (cost if cost in (10.0, 12.0) else None)
    assert "PRIVATE-CLI-BUDGET-CANARY" not in result.model_dump_json()
    assert len(fake.calls) == fake.closed == fake.stream_closed == 1


@pytest.mark.parametrize("cost", [None, float("nan"), float("inf"), -1.0, True, "7.5"])
@pytest.mark.parametrize("budget", [None, 10.0])
def test_prepared_unknown_or_invalid_cost_cannot_accept_success(
    tmp_path, monkeypatch, prepared_only, cost, budget
):
    route, req, _ = case(tmp_path, budget=budget)
    fake = Fake()
    fake.messages[-1].total_cost_usd = cost
    envelope = run_prepared(monkeypatch, route, req, fake)
    assert envelope["status"] == "failed" and envelope["value"] is None
    assert envelope["usage"] == dict(input_tokens=123, output_tokens=45, image_tokens=None, cost_usd=None)


def test_prepared_budget_is_revalidated_across_facade_and_dispatch(tmp_path, monkeypatch, prepared_only):
    route, req, _ = case(tmp_path)
    fake = Fake()
    kw = facade_kwargs(route, admitted(route, req), fake)
    kw["max_budget_usd"] = 11.0
    with pytest.raises(routing.ReviewUnavailable, match="^review_pairing_changed$"):
        asyncio.run(facade.run_subscription_multimodal_output_async(**kw))
    assert not fake.calls


@pytest.mark.parametrize("exhausted", [False, True])
def test_prepared_haiku_exact_pair_completes_or_preserves_budget_usage(tmp_path, monkeypatch, prepared_only, exhausted):
    route, req, _ = case(tmp_path, model="claude-haiku-5-5")
    messages = reply(model="claude-haiku-5-5")
    if exhausted:
        messages[-1].subtype = "error_max_budget_usd"
        messages[-1].terminal_reason = "budget_exhausted"
        messages[-1].is_error = True
        messages[-1].total_cost_usd = 10.0
    fake = Fake(messages)
    monkeypatch.setattr(api(), "_claude_query", fake.query)
    result = asyncio.run(prepared_only.ClaudeReviewTransport(transport=fake, test_only=True).run(
        route=route, request=admitted(route, req)))
    assert result.provenance.model == "claude-haiku-5-5"
    assert result.status == ("incomplete" if exhausted else "completed")
    assert (result.raw_json is None) == exhausted
    assert result.usage.output_tokens == 45
    assert result.usage.cost_usd == (10.0 if exhausted else 7.5)
    assert fake.calls[0]["options"].env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] == "8192"
    assert len(fake.calls) == fake.closed == 1


def test_prepared_stream_byte_abort_has_no_terminal_ledger(tmp_path, monkeypatch, prepared_only):
    route, req, _ = case(tmp_path)
    monkeypatch.setattr(api(), "MAX_MODEL_PAYLOAD_BYTES", 1048576)
    fake, delivered = Fake(), []
    async def query(**kw):
        try:
            for frame in [reply()[0]] + [AssistantMessage(model=route.provenance.model,
                    content=[TextBlock(text="x" * 1048576)])] * 3 + [reply()[-1]]:
                delivered.append(frame)
                yield frame
        finally:
            fake.stream_closed += 1
    monkeypatch.setattr(api(), "_claude_query", query)
    with pytest.raises(routing.ReviewUnavailable, match="^review_result_limit$"):
        asyncio.run(facade.run_subscription_multimodal_output_async(
            **facade_kwargs(route, admitted(route, req), fake)))
    assert not any(isinstance(frame, ResultMessage) for frame in delivered)
    assert fake.closed == fake.stream_closed == 1


def test_prepared_budget_stop_does_not_invent_missing_usage(tmp_path, monkeypatch, prepared_only):
    route, req, _ = case(tmp_path)
    fake = Fake()
    fake.messages[-1].subtype = "error_max_budget_usd"
    fake.messages[-1].terminal_reason = "budget_exhausted"
    fake.messages[-1].is_error = True
    fake.messages[-1].total_cost_usd = None
    fake.messages[-1].model_usage = None
    with pytest.raises(routing.ReviewUnavailable) as caught:
        run_prepared(monkeypatch, route, req, fake)
    assert caught.value.failure.detail == "claude_usage_shape"


@pytest.mark.parametrize("step", [None, "stream", "child", "reap"])
def test_prepared_http_diagnostic_survives_cleanup_and_adapter(tmp_path, monkeypatch, prepared_only, step):
    route, req, _ = case(tmp_path)
    fake = Fake()
    fake.messages[-1].api_error_status = 429
    fake.messages[-1].is_error = True
    fake.messages[-1].result = "provider-private-message"

    async def broken():
        raise RuntimeError("provider-private-cleanup")

    class Stream:
        def __init__(self): self.items = iter(fake.messages)
        def __aiter__(self): return self
        async def __anext__(self): return next(self.items)
        async def aclose(self):
            fake.stream_closed += 1
            if step == "stream": await broken()

    def query(**kw):
        if step == "child": fake.close = broken
        return Stream()

    monkeypatch.setattr(prepared_only, "_claude_query", query)
    if step == "reap": monkeypatch.setattr(facade, "_reap_owned_child", lambda pid: broken())
    with pytest.raises(routing.ReviewUnavailable) as caught:
        asyncio.run(prepared_only.ClaudeReviewTransport(transport=fake, test_only=True).run(
            route=route, request=admitted(route, req)))
    exc = caught.value
    assert str(exc) == ("review_cleanup_failed" if step else "review_transport_failed")
    assert exc.failure.kind == "http" and exc.failure.http_status == 429
    assert exc.failure.detail == "claude_api_error"
    assert exc.failure.cleanup_steps == ((step,) if step else None)
    assert exc.failure.cleanup_failed == (True if step else None)
    assert exc.__cause__ is exc.__context__ is None
    assert "provider-private" not in exc.failure.model_dump_json()
    assert len(fake.calls) == fake.stream_closed == 1


def test_prepared_provider_exception_context_is_not_retained(tmp_path, monkeypatch, prepared_only):
    route, req, _ = case(tmp_path)
    fake = Fake()

    async def query(**kw):
        raise TimeoutError("provider-private-message")
        yield

    monkeypatch.setattr(prepared_only, "_claude_query", query)
    with pytest.raises(routing.ReviewUnavailable) as caught:
        asyncio.run(prepared_only.ClaudeReviewTransport(transport=fake, test_only=True).run(
            route=route, request=admitted(route, req)))
    assert caught.value.failure.kind == "timeout"
    assert caught.value.__cause__ is caught.value.__context__ is None
    assert fake.closed == 1


@pytest.mark.parametrize("field,value,detail", [
    ("value", {"bad": "provider-private"}, "delivery_schema_invalid"),
    ("usage", {"input_tokens": -1}, "claude_final_model"),
])
def test_prepared_final_validation_has_fixed_detail(tmp_path, monkeypatch, prepared_only, field, value, detail):
    route, req, _ = case(tmp_path)
    envelope = dict(value=reply()[-1].structured_output, observed_model=route.provenance.model,
                    usage=dict(input_tokens=1, output_tokens=2, image_tokens=None, cost_usd=.1),
                    status="completed", refusal=False, provider_request_id=None)
    envelope[field] = value
    async def result(**kwargs): return envelope
    monkeypatch.setattr(facade, "run_subscription_multimodal_output_async", result)
    with pytest.raises(routing.ReviewUnavailable) as caught:
        asyncio.run(prepared_only.ClaudeReviewTransport(transport=Fake(), test_only=True).run(
            route=route, request=admitted(route, req)))
    assert caught.value.failure.detail == detail
    assert caught.value.__context__ is caught.value.__cause__ is None
