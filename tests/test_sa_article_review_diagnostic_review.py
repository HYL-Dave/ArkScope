"""Review regressions using synthetic values and installed offline SDK parsers."""

import asyncio
from copy import deepcopy
import json
import socket

import pytest
from pydantic import BaseModel, ConfigDict, ValidationError

from src.sa import article_review_diagnostics as diagnostics
from src.sa.article_review_failures import ReviewFailure, classify_failure
from src.sa.article_review_route import ReviewUnavailable
from tests.test_sa_article_review_chatgpt_sse import Bytes, call, closed, delta, terminal, wire
from tests.test_sa_article_review_claude_diagnostics import frames, read
from tests.test_sa_article_review_dossiers import assets
from tests.test_sa_article_review_decisions import source, packet_for, result, check


@pytest.mark.parametrize("cause,kind", [(None, "transport"),
    (ConnectionError("PRIVATE-CAUSE-CANARY"), "network"),
    (socket.gaierror(-2, "PRIVATE-CAUSE-CANARY"), "dns")])
def test_generic_attached_failure_retains_diagnostics_when_reclassified(cause, kind):
    summary = diagnostics.DiagnosticSummary(usage=dict(input_tokens=123, output_tokens=45),
        usage_status="reported", observed_models=("synthetic-model",))
    error = ReviewUnavailable("review_transport_failed", failure=ReviewFailure(kind="transport",
        cleanup_failed=True, cleanup_steps=("child",), diagnostics=summary,
        stream_notes=[dict(type="response.metadata", count=1)]))
    error.__cause__ = cause
    failure = classify_failure(error)
    assert failure.kind == kind
    assert failure.diagnostics == summary
    assert failure.cleanup_failed is True and failure.cleanup_steps == ("child",)
    assert failure.stream_notes == error.failure.stream_notes
    assert "CANARY" not in failure.model_dump_json()


@pytest.mark.parametrize("key", ["PRIVATE_OUTPUT_CANARY", "text"])
def test_extra_forbidden_key_is_not_a_public_location(key):
    class Claim(BaseModel):
        model_config = ConfigDict(extra="forbid")
        id: str

    class Answer(BaseModel):
        claims: list[Claim]

    with diagnostics.diagnostic_scope() as capture:
        with pytest.raises(ValidationError) as caught:
            Answer.model_validate({"claims": [{"id": "c1", key: "PRIVATE-VALUE-CANARY"}]})
        capture.observe_error(caught.value)
        assert capture.summary().issues[0].loc == "claims.0.[key]"
        assert "CANARY" not in capture.summary().model_dump_json()


@pytest.mark.parametrize("key", ["PRIVATE_OUTPUT_CANARY", "text"])
def test_json_schema_dynamic_property_is_not_a_trusted_field(key):
    from jsonschema import Draft202012Validator
    schema = {"type": "object", "properties": {"claims": {"type": "array", "items": {
        "type": "object", "additionalProperties": {"type": "integer"}}}}}
    error = next(Draft202012Validator(schema).iter_errors({"claims": [{key: "PRIVATE-VALUE-CANARY"}]}))
    with diagnostics.diagnostic_scope() as capture:
        capture.observe_error(error)
        assert capture.summary().issues[0].loc == "claims.0.[key]"


@pytest.mark.parametrize("key", ["PRIVATE_OUTPUT_CANARY", "text"])
def test_sdk_metadata_dictionary_key_is_private_in_both_public_projections(wire, key):
    end = terminal()
    end["response"]["metadata"] = {key: {"private": "PRIVATE-VALUE-CANARY"}}
    wire.replies.append(Bytes([end]))
    with diagnostics.diagnostic_scope() as capture:
        with pytest.raises(ReviewUnavailable) as caught:
            asyncio.run(call(wire))
    failure = caught.value.failure
    assert failure.detail == "sdk_response_validation"
    assert failure.validation_errors
    assert any(item.loc.endswith("metadata.[key]") for item in failure.validation_errors)
    assert any(item.loc.endswith("metadata.[key]") for item in capture.summary().issues)
    assert "CANARY" not in failure.model_dump_json() + capture.summary().model_dump_json()
    closed(wire)


@pytest.mark.parametrize("loc,error_type,expected", [
    ("claims.0.PRIVATE_OUTPUT_CANARY", "extra_forbidden", "claims.0.[key]"),
    ("claims.0.text", "extra_forbidden", "claims.0.[key]"),
    ("response.metadata.text", "string_type", "response.metadata.[key]"),
    ("response.metadata.PRIVATE_OUTPUT_CANARY", "string_type", "response.metadata.[key]"),
])
def test_stored_failure_locations_are_sanitized_too(loc, error_type, expected):
    failure = ReviewFailure(kind="response_structure", validation_errors=[dict(loc=loc, type=error_type)])
    assert failure.validation_errors[0].loc == expected
    with diagnostics.diagnostic_scope() as capture:
        capture.observe_locations(failure.validation_errors, reason_code="sdk_response_validation")
        assert capture.summary().issues[0].loc == expected
    assert "CANARY" not in failure.model_dump_json()


@pytest.mark.parametrize("bad", ["input_tokens", "output_tokens", "image_tokens", "cost_usd", "reasoning_tokens"])
def test_invalid_usage_dimension_does_not_discard_other_reported_dimensions(bad):
    values = dict(input_tokens=123, output_tokens=45, image_tokens=3, cost_usd=0.25, reasoning_tokens=7)
    values[bad] = True
    with diagnostics.diagnostic_scope() as capture:
        capture.observe_usage(**values)
        summary = capture.summary()
    assert summary.usage_status == "invalid"
    observed = {**summary.usage.model_dump(), "reasoning_tokens": summary.reasoning_tokens}
    assert observed == {name: None if name == bad else value for name, value in values.items()}


def test_later_partial_usage_does_not_erase_independent_known_dimensions_or_invalid_marker():
    with diagnostics.diagnostic_scope() as capture:
        capture.observe_usage(input_tokens=123, output_tokens=45, cost_usd=0.25, reasoning_tokens=-1)
        diagnostics.observe_envelope({"usage": {"input_tokens": 123}})
        summary = capture.summary()
    assert summary.usage_status == "invalid"
    assert summary.usage.model_dump() == dict(input_tokens=123, output_tokens=45, image_tokens=None, cost_usd=0.25)


def test_claude_terminal_model_mismatch_retains_independent_usage_and_visible_output():
    messages = frames()
    messages[-1].model_usage = {"different-model": dict(inputTokens=123, outputTokens=45)}
    messages[-1].structured_output = {"value": "PRIVATE-CLAUDE-CANARY"}
    with diagnostics.diagnostic_scope() as capture:
        with pytest.raises(ReviewUnavailable) as caught:
            read(messages)
    assert caught.value.failure.detail == "claude_model_mismatch"
    assert capture.summary().usage.input_tokens == 123
    assert capture.summary().usage.output_tokens == 45
    assert capture.summary().usage.cost_usd == 0.1
    assert "different-model" in capture.summary().observed_models
    assert "PRIVATE-CLAUDE-CANARY" in json.dumps(capture.private_record())
    assert "CANARY" not in capture.summary().model_dump_json()


def test_real_claude_parse_error_keeps_only_whitelisted_visible_result_and_usage():
    from claude_agent_sdk._errors import MessageParseError
    from claude_agent_sdk._internal.message_parser import parse_message

    raw = dict(type="result", subtype="success", duration_api_ms=1, is_error=False,
        num_turns=1, session_id="PRIVATE-SESSION-CANARY", stop_reason="end_turn",
        structured_output={"value": "PRIVATE-VISIBLE-CANARY"}, result="PRIVATE-TEXT-CANARY",
        modelUsage={"fixture-model": dict(inputTokens=123, outputTokens=45)}, total_cost_usd=0.25,
        thinking="HIDDEN-REASONING-CANARY", authorization="PRIVATE-AUTH-CANARY",
        errors=["PRIVATE-ERROR-PROSE-CANARY"])
    with diagnostics.diagnostic_scope() as capture:
        with pytest.raises(MessageParseError) as caught:
            parse_message(raw)
        failure = classify_failure(caught.value)
    assert failure.kind == "response_structure"
    assert failure.detail == "sdk_response_validation"
    assert capture.summary().usage.input_tokens == 123
    assert capture.summary().usage.output_tokens == 45
    assert capture.summary().usage.cost_usd == 0.25
    private = json.dumps(capture.private_record())
    assert "PRIVATE-VISIBLE-CANARY" in private and "PRIVATE-TEXT-CANARY" in private
    for hidden in ("HIDDEN-REASONING", "PRIVATE-AUTH", "PRIVATE-SESSION", "PRIVATE-ERROR-PROSE"):
        assert hidden not in private
    assert "CANARY" not in failure.model_dump_json()


@pytest.mark.parametrize("interrupted", [False, True])
def test_siwc_refusal_visible_output_is_captured_without_accepting_answer(wire, interrupted):
    text = "PRIVATE-REFUSAL-CANARY"
    end = terminal()
    message = end["response"]["output"][-1]
    message["content"] = [dict(type="refusal", refusal=text)]
    wire.replies.append(Bytes([delta(text, refusal=True)] if interrupted else [end]))
    with diagnostics.diagnostic_scope() as capture:
        if interrupted:
            with pytest.raises(ReviewUnavailable) as caught:
                asyncio.run(call(wire))
            assert caught.value.failure.detail == "siwc_terminal_missing"
        else:
            envelope = asyncio.run(call(wire))
            assert envelope["status"] == "refused" and envelope["value"] is None
    assert text in json.dumps(capture.private_record())
    assert "CANARY" not in capture.summary().model_dump_json()
    closed(wire)


def test_identical_distinct_anthropic_blocks_preserve_rejected_multiplicity():
    from anthropic.types import TextBlock
    from src.auth_drivers.article_review_anthropic_api import _parse_response
    from types import SimpleNamespace
    from tests.test_sa_article_review_anthropic_api import response

    text = '{"value":"PRIVATE-BLOCK-CANARY"}'
    message = response({"value": "unused"})
    message = message.model_copy(update={"stop_reason": "end_turn", "content": [
        TextBlock(type="text", text=text), TextBlock(type="text", text=text)]})
    with diagnostics.diagnostic_scope() as capture:
        diagnostics.observe_anthropic_response(message)
        with pytest.raises(ReviewUnavailable) as caught:
            _parse_response(message, route=SimpleNamespace(provenance=None), stage="comparison", wire={}, limit=1048576,
                controls=dict(model=message.model, max_output_tokens=8192))
        diagnostics.observe_anthropic_response(message)
    assert caught.value.failure.detail == "anthropic_text_json_multiple"
    rows = capture.private_record()["snapshots"]
    assert [row["value"] for row in rows] == [text, text]
    assert capture.summary().capture_status == "complete"


@pytest.mark.parametrize("container", ["openai_output", "openai_content", "anthropic_content"])
def test_collection_tail_is_captured_beyond_old_prefix_limit(container):
    hidden = {"type": "thinking", "thinking": "HIDDEN-REASONING-CANARY"}
    text = {"type": "output_text", "text": "PRIVATE-LAST-BLOCK-CANARY"}
    with diagnostics.diagnostic_scope() as capture:
        if container == "openai_output":
            diagnostics.observe_openai_response({"output": [deepcopy(hidden) for _ in range(64)] + [
                {"type": "message", "content": [text]}]})
        elif container == "openai_content":
            diagnostics.observe_openai_item({"type": "message", "content": [
                deepcopy(hidden) for _ in range(64)] + [text]})
        else:
            diagnostics.observe_anthropic_response({"content": [deepcopy(hidden) for _ in range(64)] + [
                {"type": "text", "text": text["text"]}]})
    assert capture.summary().capture_status == "complete"
    assert capture.summary().dropped_snapshots == 0
    assert capture.private_record()["snapshots"][-1]["value"] == text["text"]
    assert "HIDDEN-REASONING" not in json.dumps(capture.private_record())


@pytest.mark.parametrize("container,detail", [("openai_output", "output_shape"),
    ("openai_content", "message_shape"), ("anthropic_content", "anthropic_content_shape")])
def test_oversized_collections_still_fail_provider_acceptance(container, detail):
    from openai.types.responses import Response
    from anthropic.types import TextBlock
    from src.auth_drivers.article_review_openai_api import _validate_response_structure
    from src.auth_drivers.article_review_anthropic_api import _parse_response
    from tests.test_sa_article_review_anthropic_api import response

    if container == "anthropic_content":
        value = response({"value": "unused"}).model_copy(update={"stop_reason": "end_turn",
            "content": [TextBlock(type="text", text='{"value":"synthetic"}') for _ in range(4097)]})
        invoke = lambda: _parse_response(value, route=None, stage="comparison", wire=None, limit=1048576,
            controls=dict(model=value.model, max_output_tokens=8192))
    else:
        raw = terminal()["response"]
        if container == "openai_output":
            raw["output"] = [deepcopy(raw["output"][-1]) for _ in range(4097)]
        else:
            raw["output"][-1]["content"] *= 65
        value = Response.model_validate(raw)
        invoke = lambda: _validate_response_structure(value, model=value.model,
            max_output_tokens=8192, max_output_bytes=1048576)
    with diagnostics.diagnostic_scope() as capture:
        with pytest.raises(ReviewUnavailable) as caught:
            invoke()
    assert caught.value.failure.detail == detail
    assert capture.summary().capture_status == "truncated"
    assert capture.summary().dropped_snapshots > 0


@pytest.mark.parametrize("fault,code,location", [
    ("decisions", "comparison_decision_bound", ""),
    ("missing_coverage", "comparison_input_inventory_invalid", "input_claim_inventory"),
    ("duplicate_coverage", "comparison_input_inventory_invalid", "input_claim_inventory"),
])
def test_comparison_aggregate_failure_location_is_not_stale_gap_location(assets, fault, code, location):
    article, dossier, _ = source(assets, n=1)
    packet = packet_for((article,), event=False)
    raw = result(packet, (dossier,))
    if fault == "decisions":
        raw["relations"] = [deepcopy(raw["relations"][0]) for _ in range(100)]
        raw["abstentions"] = [dict(article_id=article.article_id, target=raw["relations"][0]["target"],
            evidence=raw["relations"][0]["evidence"], reason="synthetic bound",
            reason_code="other", missing_evidence="synthetic missing evidence")]
    elif fault == "missing_coverage":
        raw["input_claim_inventory"] = []
    else:
        raw["input_claim_inventory"] *= 2
    with diagnostics.diagnostic_scope() as capture:
        with pytest.raises(ValueError, match="comparison_result_invalid"):
            check(raw, packet, (dossier,))
    assert any(issue.reason_code == code and issue.loc == location for issue in capture.summary().issues)


def test_private_capture_budget_covers_wire_duplicates_canonical_and_stream(tmp_path, record_property):
    from tools.dev.sa_review_trial.diagnostics import persist_diagnostics
    from tools.dev.sa_review_trial.ledger import TrialLedger

    limit = 32 * 1048576
    assert diagnostics.MAX_CAPTURE_BYTES == 6 * 100 * 1048576 + 2
    wire = {"value": "x" * (6 * 1048576 - len('{"value":""}'))}
    canonical = {"value": "x" * (1048576 - len('{"value":""}'))}
    with diagnostics.diagnostic_scope() as capture:
        for kind in ("tool_input", "structured_output", "delivery_value", "response_text"):
            capture.observe_output(kind, wire)
        capture.observe_output("canonical_result", canonical)
        capture.append_text("x" * (6 * 1048576 - 2))
        rows = capture.private_record()["snapshots"]
        retained = sum(len(diagnostics._json(row["value"]).encode()) for row in rows)
        record_property("capture_retained_bytes", retained)
        assert retained == 31 * 1048576
        assert capture.summary().capture_status == "complete"
        ledger = TrialLedger.create(tmp_path / "ledger")
        artifact = persist_diagnostics(ledger, "grant", "P1/B", capture)
        record_property("private_artifact_bytes", artifact["bytes"])
        assert artifact["bytes"] == (ledger.root / artifact["path"]).stat().st_size
        assert retained < artifact["bytes"] <= limit + 65536
        assert artifact["capture_status"] == "complete"
    for size, status in ((limit, "complete"), (limit + 1, "truncated")):
        with diagnostics.diagnostic_scope(max_capture_bytes=limit) as capture:
            capture.observe_output("response_text", "x" * (size - 2))
            assert capture.summary().capture_status == status
            assert capture.private_record()["summary"]["capture_status"] == status
    with pytest.raises(ValueError, match="diagnostic_controls_invalid"):
        diagnostics.DiagnosticCapture(max_capture_bytes=diagnostics.MAX_CAPTURE_BYTES + 1)
