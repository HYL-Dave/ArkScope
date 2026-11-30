"""5J: real Anthropic HTTP, stage-local delivery and unchanged answer validation."""

import asyncio
from copy import deepcopy
import json
from types import SimpleNamespace

from anthropic import AsyncAnthropic
import httpx2
import pytest

from src.auth_drivers.article_review_anthropic_api import AnthropicReviewTransport
from src.sa import article_review_route as routing
from src.sa import article_review_wire_schema as schemas
from src.sa.article_review_transport import ModelResult
from src.sa.article_review_delivery import encode_result, project_content
from tests.test_sa_article_review_anthropic_api import response
from tests.test_sa_article_review_chatgpt_sse import wire
from tests.test_sa_article_review_dossiers import assets
from tests.test_sa_article_review_route import private_config
from tests.test_sa_article_review_wire_http import _route, _stage_case


def peer(payload):
    state = SimpleNamespace(requests=[], clients=[])

    def handle(request):
        assert request.url.host == "api.anthropic.com" and request.url.path == "/v1/messages"
        state.requests.append(request)
        return httpx2.Response(200, json=payload)

    def factory(**options):
        assert options["max_retries"] == 0 and options["_strict_response_validation"] is True
        client = AsyncAnthropic(**options, http_client=httpx2.AsyncClient(
            transport=httpx2.MockTransport(handle), trust_env=False))
        state.clients.append(client)
        return client

    return AnthropicReviewTransport(client=factory), state


def text_reply(raw, text=None):
    value = response(raw).model_dump(mode="json")
    value.update(stop_reason="end_turn", content=[dict(type="text", text=json.dumps(raw) if text is None else text)])
    return value


def closed_once(state, *, strict=False):
    assert len(state.requests) == len(state.clients) == 1
    assert state.clients[0].is_closed()
    body = json.loads(state.requests[0].content)
    assert body["tool_choice"] == dict(type="auto", disable_parallel_tool_use=True)
    assert body["tools"][0].get("strict") is (True if strict else None)
    return body


@pytest.mark.parametrize("stage", ["dossier", "comparison"])
def test_stage_specific_strict_and_delivery_on_real_http(tmp_path, assets, wire, stage):
    route = _route(tmp_path, "anthropic_api", wire)
    request, raw = _stage_case(route, stage, assets)
    transport, state = peer(response(encode_result(raw, request)).model_dump(mode="json"))
    result = asyncio.run(transport.run(route=route, request=request))
    body = closed_once(state, strict=stage == "dossier")
    assert body["tools"][0]["input_schema"] == schemas.provider_schema(
        project_content(stage, request["content"])[1], adapter="anthropic_api", stage=stage)
    assert result.raw_value == raw and result.status == "completed"
    assert getattr(result, "delivery", None) == ("tool" if stage == "comparison" else None)


@pytest.mark.parametrize("envelope", ["bare", "json_fence", "plain_fence", "crlf_fence", "split_blocks"])
def test_comparison_accepts_complete_text_object_without_repair(tmp_path, assets, wire, envelope):
    route = _route(tmp_path, "anthropic_api", wire)
    request, raw = _stage_case(route, "comparison", assets)
    text = json.dumps(encode_result(raw, request))
    if envelope == "json_fence":
        text = "```json\n" + text + "\n```"
    elif envelope == "plain_fence":
        text = "```\n" + text + "\n```"
    elif envelope == "crlf_fence":
        text = "```json\r\n" + text + "\r\n```"
    payload = text_reply(raw, " \t\n" + text + "\r\n ")
    if envelope == "split_blocks":
        payload["content"] = [dict(type="text", text=text[:20]), dict(type="text", text=text[20:])]
    transport, state = peer(payload)
    result = asyncio.run(transport.run(route=route, request=request))
    closed_once(state)
    assert result.status == "completed" and result.raw_value == raw
    assert result.delivery == "text_json"
    assert result.usage.input_tokens == 123 and result.usage.output_tokens == 45


@pytest.mark.parametrize("fault,detail", [
    ("both", "anthropic_delivery_conflict"),
    ("both_after", "anthropic_delivery_conflict"),
    ("both_embedded", "anthropic_delivery_conflict"),
    ("both_fenced", "anthropic_delivery_conflict"),
    ("multiple", "anthropic_text_json_multiple"),
    ("multiple_blocks", "anthropic_text_json_multiple"),
    ("prose_prefix", "anthropic_text_json_surrounding_text"),
    ("prose_suffix", "anthropic_text_json_surrounding_text"),
    ("truncated", "anthropic_text_json_invalid"),
    ("syntax", "anthropic_text_json_invalid"),
    ("duplicate", "anthropic_text_json_duplicate_key"),
    ("nested_duplicate", "anthropic_text_json_duplicate_key"),
    ("nan", "anthropic_text_json_nonfinite"),
    ("infinity", "anthropic_text_json_nonfinite"),
    ("overflow", "anthropic_text_json_nonfinite"),
    ("prose", "anthropic_text_json_prose"),
    ("empty", "anthropic_text_json_missing"),
    ("array", "anthropic_text_json_object"),
    ("scalar", "anthropic_text_json_object"),
    ("fence_language", "anthropic_text_json_fence"),
    ("fence_unclosed", "anthropic_text_json_fence"),
    ("two_fences", "anthropic_text_json_multiple"),
    ("other_tool", "anthropic_unexpected_tool"),
    ("two_tools", "anthropic_tool_shape"),
])
def test_comparison_delivery_rejections_have_fixed_details_and_no_retry(
    tmp_path, assets, wire, fault, detail,
):
    route = _route(tmp_path, "anthropic_api", wire)
    request, raw = _stage_case(route, "comparison", assets)
    encoded = encode_result(raw, request)
    text = json.dumps(encoded)
    variants = {
        "multiple": text + "\n{}", "prose_prefix": "Here is the answer:\n" + text,
        "prose_suffix": text + "\nThis is the answer.", "truncated": text[:-1],
        "syntax": '{"schema_version":2,}', "duplicate": '{"schema_version":1,"schema_version":2}',
        "nested_duplicate": '{"x":{"k":1,"k":2}}', "nan": '{"x":NaN}',
        "infinity": '{"x":Infinity}', "overflow": '{"x":1e999}',
        "prose": "There is not enough evidence.", "empty": " \n\t", "array": "[]", "scalar": "null",
        "fence_language": "```python\n" + text + "\n```", "fence_unclosed": "```json\n" + text,
        "two_fences": "```json\n" + text + "\n```\n```json\n{}\n```",
    }
    payload = text_reply(raw, variants.get(fault, text))
    if fault == "multiple_blocks":
        payload["content"].append(dict(type="text", text="\n{}"))
    elif fault.startswith("both") or fault in {"other_tool", "two_tools"}:
        payload = response(encoded).model_dump(mode="json")
        if fault == "other_tool":
            payload["content"][0]["name"] = "other_result"
        elif fault == "two_tools":
            payload["content"].append({**payload["content"][0], "id": "second_tool"})
        else:
            visible = "Comment " + text if fault == "both_embedded" else (
                "```json\n" + text + "\n```" if fault == "both_fenced" else text)
            block = dict(type="text", text=visible)
            payload["content"].insert(1 if fault == "both_after" else 0, block)
    transport, state = peer(payload)
    with pytest.raises(routing.ReviewUnavailable) as caught:
        asyncio.run(transport.run(route=route, request=request))
    closed_once(state)
    assert str(caught.value) == "review_result_invalid"
    assert caught.value.failure.detail == detail
    assert caught.value.failure.cleanup_failed is None


@pytest.mark.parametrize("delivery", ["tool", "text_json"])
@pytest.mark.parametrize("fault", ["missing", "pattern", "extra", "host_version", "empty"])
def test_both_deliveries_still_use_canonical_and_pydantic(tmp_path, assets, wire, delivery, fault):
    route = _route(tmp_path, "anthropic_api", wire)
    request, raw = _stage_case(route, "comparison", assets)
    raw = encode_result(raw, request)
    if fault == "missing":
        del raw["event_stock_relations"]
    elif fault == "pattern":
        raw["event_stock_relations"][0]["target_ref"] = "invalid/key"
    elif fault == "extra":
        raw["unexpected"] = True
    elif fault == "host_version":
        raw["schema_version"] = 3.0  # A host-owned constant is not a model output field.
    else:
        raw["event_stock_relations"][0]["reason"] = ""
    payload = response(raw).model_dump(mode="json") if delivery == "tool" else text_reply(raw)
    transport, state = peer(payload)
    with pytest.raises(routing.ReviewUnavailable) as caught:
        asyncio.run(transport.run(route=route, request=request))
    closed_once(state)
    assert str(caught.value) == "review_result_invalid"
    assert caught.value.failure.detail == "delivery_schema_invalid"


def test_dossier_still_rejects_text_only_result(tmp_path, assets, wire):
    route = _route(tmp_path, "anthropic_api", wire)
    request, raw = _stage_case(route, "dossier", assets)
    transport, state = peer(text_reply(encode_result(raw, request)))
    with pytest.raises(routing.ReviewUnavailable) as caught:
        asyncio.run(transport.run(route=route, request=request))
    closed_once(state, strict=True)
    assert caught.value.failure.detail == "anthropic_stop_reason"


def test_tool_prelude_remains_allowed_without_competing_json(tmp_path, assets, wire):
    route = _route(tmp_path, "anthropic_api", wire)
    request, raw = _stage_case(route, "comparison", assets)
    payload = response(encode_result(raw, request)).model_dump(mode="json")
    payload["content"].insert(0, dict(type="text", text="Here is the structured review."))
    transport, state = peer(payload)
    result = asyncio.run(transport.run(route=route, request=request))
    closed_once(state)
    assert result.raw_value == raw and result.delivery == "tool"


@pytest.mark.parametrize("visible", ["null", "42", '"quoted JSON value"', "NaN", "{", "["])
def test_tool_cannot_hide_a_second_scalar_json_delivery(tmp_path, assets, wire, visible):
    route = _route(tmp_path, "anthropic_api", wire)
    request, raw = _stage_case(route, "comparison", assets)
    payload = response(encode_result(raw, request)).model_dump(mode="json")
    payload["content"].insert(0, dict(type="text", text=visible))
    transport, state = peer(payload)
    with pytest.raises(routing.ReviewUnavailable) as caught:
        asyncio.run(transport.run(route=route, request=request))
    closed_once(state)
    assert caught.value.failure.detail == "anthropic_delivery_conflict"


@pytest.mark.parametrize("reason,status", [("max_tokens", "incomplete"), ("refusal", "refused")])
def test_text_fallback_does_not_override_non_success_stop(tmp_path, assets, wire, reason, status):
    route = _route(tmp_path, "anthropic_api", wire)
    request, raw = _stage_case(route, "comparison", assets)
    payload = text_reply(encode_result(raw, request))
    payload["stop_reason"] = reason
    transport, state = peer(payload)
    result = asyncio.run(transport.run(route=route, request=request))
    closed_once(state)
    assert result.status == status and result.raw_json is None and result.delivery is None


def test_comparison_policy_changes_generation_and_request_not_other_channels(tmp_path, assets, wire, monkeypatch):
    route = _route(tmp_path, "anthropic_api", wire)
    request, _ = _stage_case(route, "comparison", assets)
    before = routing.review_payload_preflight(route, request=request)
    assert "comparison_non_strict_tool_or_text_json:4" in request["generation"]["adapter_version"]
    assert schemas.WIRE_SCHEMA_VERSION == "8"
    old_pair = route.provenance.model_copy(update={"adapter_version": "3"})
    with pytest.raises(routing.ReviewUnavailable):
        routing.review_generation(route.model_copy(update={"provenance": old_pair}),
                                  stage="comparison", max_output_tokens=8192)
    old_generation = deepcopy(request)
    old_generation["generation"]["adapter_version"] = request["generation"]["adapter_version"].split(
        ":comparison_non_strict_tool_or_text_json:")[0]
    with pytest.raises(routing.ReviewUnavailable, match="review_generation_mismatch"):
        routing.review_payload_preflight(route, request=old_generation)
    identities = {adapter: schemas.schema_identity(adapter) for adapter in schemas.FAMILIES}
    monkeypatch.setattr(schemas, "COMPARISON_DELIVERY_VERSION", "changed")
    with pytest.raises(routing.ReviewUnavailable, match="review_generation_mismatch"):
        routing.review_payload_preflight(route, request=request)
    changed = deepcopy(request)
    changed["generation"] = routing.review_generation(route, stage="comparison", max_output_tokens=8192)
    after = routing.review_payload_preflight(route, request=changed)
    assert after["request_sha256"] != before["request_sha256"]
    assert identities == {adapter: schemas.schema_identity(adapter) for adapter in schemas.FAMILIES}


@pytest.mark.parametrize("quota", ["union", "optional"])
@pytest.mark.parametrize("first", ["strict", "non_strict"])
def test_only_non_strict_comparison_skips_strict_quotas_without_cache_bypass(quota, first):
    from tests.test_sa_article_review_schema_complexity import closed
    leaf = {"anyOf": [{"type": "string"}, {"type": "integer"}]} if quota == "union" else {"type": "string"}
    schema = closed({f"x{i}": deepcopy(leaf) for i in range(17 if quota == "union" else 25)},
                    required=[] if quota == "optional" else None)
    pairs = [("anthropic_api", "dossier"), ("claude", "comparison"), ("anthropic_api", "comparison")]
    if first == "non_strict":
        pairs.reverse()
    for adapter, stage in pairs:
        if (adapter, stage) == ("anthropic_api", "comparison"):
            result = schemas.provider_schema(schema, adapter=adapter, stage=stage)
            assert schemas.schema_complexity(result)["expanded"][
                "unions" if quota == "union" else "optional_properties"] == (17 if quota == "union" else 25)
        else:
            with pytest.raises(routing.ReviewUnavailable, match="review_controls_unsupported"):
                schemas.provider_schema(schema, adapter=adapter, stage=stage)


def test_non_strict_keeps_reference_and_dialect_guards():
    from tests.test_sa_article_review_schema_complexity import closed
    for schema in (closed({"x": {"$ref": "#/$defs/missing"}}),
                   closed({"x": {"type": "string", "unknown_keyword": True}})):
        with pytest.raises(routing.ReviewUnavailable, match="review_controls_unsupported"):
            schemas.provider_schema(schema, adapter="anthropic_api", stage="comparison")


@pytest.mark.parametrize("delivery", ["tool", "text_json"])
def test_ledger_and_matrix_keep_typed_delivery(tmp_path, monkeypatch, delivery):
    from tests.test_sa_article_review_trial_probe_flow import configured, selected, fake_boundary, execute, runner
    from tools.dev.sa_review_trial import controller
    auth, ledger, contexts, prepared = configured(tmp_path)
    row = selected(auth, "anthropic_api")
    inputs = prepared[row.id]
    fake_boundary(monkeypatch, ledger, auth, row, inputs)
    transport = controller._transport("anthropic_api")
    original = transport.run

    async def send(self, **kwargs):
        result = await original(self, **kwargs)
        return ModelResult.model_validate({**result.model_dump(), "delivery": delivery})

    monkeypatch.setattr(transport, "run", send)
    with runner(ledger, contexts, row=row.id) as run:
        assert execute(run, row, "B", inputs) is not None
    attempts = ledger.read()["grants"][auth.id]["attempts"]
    assert attempts[row.id + "/B"]["result"]["delivery"] == delivery
    report = next(r for r in controller.matrix_report(auth, attempts) if r["row_id"] == row.id)
    assert report["b_result"]["delivery"] == delivery
    assert report["stage_details"]["B"]["delivery"] == delivery
    attempts[row.id + "/B"]["result"]["delivery"] = "PRIVATE-CANARY"
    assert "PRIVATE-CANARY" not in json.dumps(controller.matrix_report(auth, attempts))
