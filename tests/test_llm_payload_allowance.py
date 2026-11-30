"""Project-wide payload allowance and independent reasoning regression tests."""

import asyncio
from copy import deepcopy
import json
import time

from openai.types.responses import Response
import pytest

from src.auth_drivers.article_review_openai_api import _validate_response_structure
from src.sa import article_review_diagnostics as diagnostics
from src.sa import article_review_dossiers as dossier
from src.sa import article_review_decisions as comparison
from src.sa import article_review_comparison_delivery as delivery
from src.sa import article_review_transport as transport
from src.tools import result_policy
from src.agents.shared.output_boundary import OutputGuard
from src.sa import article_review_store as store
from src.sa import article_review_schema as schema
from src.sa.article_review_route import ReviewUnavailable
from tests import test_sa_article_review_anthropic_api as anthropic
from tests import test_sa_article_review_claude as claude_fixtures
from src.auth_drivers import article_review_claude as claude
from claude_agent_sdk import ThinkingBlock
from src.sa.article_review_failures import StreamNoteCollector
from tests.sa_review_delivery_fixtures import transport_payload
from tests.test_sa_article_review_chatgpt_sse import Bytes, call, closed, terminal, wire
from tests.test_sa_article_review_dossiers import assets, validate
from tests.test_sa_article_review_dossier_delivery import example


PAYLOAD_BYTES = 100 * 1024 * 1024


def long_reasoning_response(size=2 * 1024 * 1024):
    value = terminal()["response"]
    value["output"].insert(0, dict(type="reasoning", id="reasoning",
        status="completed", summary=[], encrypted_content="x" * size))
    return value


@pytest.mark.parametrize("module,name", [
    (result_policy, "MAX_OUTPUT_BYTES"),
    (dossier, "MAX_DOSSIER_BYTES"),
    (comparison, "MAX_RESULT_BYTES"),
    (delivery, "MAX_WIRE_BYTES"),
    (transport, "MAX_REVIEW_OUTPUT_BYTES"),
])
def test_project_model_payload_allowance_is_100_mib(module, name):
    assert getattr(module, name) == PAYLOAD_BYTES


def test_diagnostics_can_retain_a_full_allowed_answer():
    assert diagnostics.MAX_CAPTURE_BYTES >= 6 * PAYLOAD_BYTES + 2


def test_output_guard_does_not_reintroduce_the_old_32_mib_cap():
    OutputGuard().check("x" * (33 * 1048576))


def test_journal_and_host_input_do_not_reintroduce_smaller_bounds():
    assert schema.RESULT_RECORD_BYTES >= PAYLOAD_BYTES + 1048576
    assert schema.RECEIPT_RECORD_BYTES >= PAYLOAD_BYTES + 1048576
    assert store.HOST_RECORD_BYTES >= PAYLOAD_BYTES
    value = {"payload": "x" * (2 * 1048576)}
    assert store._load(store._bytes(value)) == value


def test_validated_dossier_record_exact_100_mib_and_next_byte(assets):
    article, images, _, raw = example(assets, n=0)
    accepted = validate(raw, article, images)
    value = accepted.model_dump(mode="python")
    quote = value["claims"][0]["evidence"][0]
    quote["quote"] += "x" * (PAYLOAD_BYTES - len(accepted.model_dump_json().encode()))
    restored = dossier.ArticleDossier.model_validate(value)
    assert len(restored.model_dump_json().encode()) == PAYLOAD_BYTES
    # This checks the record capacity, not source-semantic acceptance of the added quote.
    quote["quote"] += "x"
    with pytest.raises(ValueError, match="dossier_size_limit"):
        dossier.ArticleDossier.model_validate(value)


def test_diagnostics_roundtrip_above_the_old_32_mib_cap():
    answer = '{"payload":"' + "x" * (33 * 1048576) + '"}'
    capture = diagnostics.DiagnosticCapture()
    capture.observe_output("response_text", answer)
    record = json.loads(json.dumps(capture.private_record()))
    assert record["snapshots"][0]["value"] == answer
    assert record["snapshots"][0]["status"] == "complete"


def test_compact_array_does_not_have_a_hidden_two_megabyte_limit():
    value = [0] * 1_000_000
    encoded = result_policy.admit_tool_result(value, policy=result_policy.PUBLIC_JSON)
    assert json.loads(encoded) == value


def test_anthropic_reasoning_is_not_charged_to_small_answer_limit(tmp_path):
    route, request, raw = anthropic.case(tmp_path)
    reply = anthropic.response(raw, request=request)
    reply = type(reply).model_validate({**reply.model_dump(), "content": [
        dict(type="thinking", thinking="x" * (2 * 1048576), signature="signature"),
        reply.content[0].model_dump()]})
    controls = {"model": route.provenance.model, "max_output_tokens": 128000}
    request = anthropic.admitted(route, request)
    actual = anthropic.api()._parse_response(reply, route=route, stage="dossier",
        limit=1048576, wire=anthropic.routing.review_wire_payload(
            route, request=request, test_only=True), controls=controls)
    assert actual.raw_value == raw


def test_openai_reasoning_is_not_charged_to_small_answer_limit():
    response = Response.model_validate(long_reasoning_response())
    status, text, _ = _validate_response_structure(response, model=response.model,
        max_output_tokens=128000, max_output_bytes=1024)
    assert status == "completed"
    assert json.loads(text) == {"value": "ok"}


def test_openai_reasoning_exact_100_mib_and_next_byte():
    response = Response.model_validate(long_reasoning_response(size=0))
    reasoning = response.output[0]
    reasoning.encrypted_content = "x" * PAYLOAD_BYTES
    status, text, _ = _validate_response_structure(response, model=response.model,
        max_output_tokens=128000, max_output_bytes=1024)
    assert status == "completed" and json.loads(text) == {"value": "ok"}
    reasoning.encrypted_content += "x"
    with pytest.raises(ReviewUnavailable) as error:
        _validate_response_structure(response, model=response.model,
            max_output_tokens=128000, max_output_bytes=1024)
    assert error.value.failure.detail == "output_bytes"


def test_claude_reasoning_is_not_charged_to_small_answer_limit():
    messages = claude_fixtures.reply({"value": "ok"})
    messages[1].content.insert(0, ThinkingBlock(thinking="x" * (2 * 1048576), signature="sig"))

    async def stream():
        for message in messages:
            yield message

    result = asyncio.run(claude._read_result_messages(stream(), wire={"response_schema": {
        "type": "object", "properties": {"value": {"type": "string"}},
        "required": ["value"], "additionalProperties": False}},
        controls={"model": "claude-sonnet-5-5", "max_output_tokens": 128000,
                  "effort": "high", "max_budget_usd": None},
        limit=1024, deadline=time.monotonic() + 30,
        stop_requested=lambda: False, notes=StreamNoteCollector()))
    assert result["value"] == {"value": "ok"}


@pytest.mark.parametrize("done_items", [False, True])
def test_chatgpt_reasoning_is_not_charged_to_small_answer_limit(wire, done_items):
    response = long_reasoning_response()
    items = deepcopy(response["output"])
    events = [dict(type="response.output_item.done", item=item, output_index=i,
                   sequence_number=i) for i, item in enumerate(items)] if done_items else []
    if done_items:
        response["output"] = []
    events.append(dict(type="response.completed", sequence_number=len(events), response=response))
    wire.replies.append(Bytes(events))
    result = asyncio.run(call(wire, output_bytes=1024, timeout=30))
    assert result["status"] == "completed"
    assert result["value"] == {"value": "ok"}
    closed(wire)
