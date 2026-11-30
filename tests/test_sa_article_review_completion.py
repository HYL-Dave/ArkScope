"""Bounded, source-preserving content completion; no provider dispatch."""

from copy import deepcopy
import json

import pytest

from tests.test_sa_article_review_route import context, private_config, request, ceiling
from tests.test_sa_article_review_openai_api import FakeClient, response, small_case, invoke


def completion():
    from src.sa import article_review_completion
    return article_review_completion


def test_completion_default_two_but_legacy_is_explicitly_unchanged(tmp_path):
    from src.sa.article_review_route import resolve_review_route, review_payload_preflight

    route = resolve_review_route(**context(tmp_path))
    original = request(route=route)
    before = deepcopy(original)
    mod = completion()
    assert mod.CompletionPolicy().max_repairs == 2
    initial = mod.initial_request(original, mod.CompletionPolicy())
    assert original == before and initial["content"] == original["content"]
    assert initial["system"] == original["system"]
    assert review_payload_preflight(route, request=initial)["request_sha256"] != (
        review_payload_preflight(route, request=original)["request_sha256"])


@pytest.mark.parametrize("text", ['{"broken":', '{"bad":1,"bad":2}', '{"bad":NaN}', '[]'])
def test_complete_invalid_answer_is_typed_and_preserves_usage(tmp_path, text):
    route, req, raw = small_case(tmp_path)
    req = completion().initial_request(req, completion().CompletionPolicy())
    reply = response(raw, request=req)
    reply.output[0].content[0].text = text
    fake = FakeClient(reply)
    result = invoke(route, req, fake)
    assert result.status == "invalid"
    assert result.raw_json is None and result.visible_output == text
    assert result.usage.input_tokens == 123 and result.usage.output_tokens == 45
    assert result.failure.kind == "response_validation"
    assert len(fake.calls) == fake.closed == 1


def test_repair_retains_all_source_and_previous_answer_without_semantic_advice(tmp_path):
    route, req, raw = small_case(tmp_path)
    mod = completion()
    initial = mod.initial_request(req, mod.CompletionPolicy())
    reply = response(raw, request=initial)
    reply.output[0].content[0].text = '{"bad":'
    terminal = invoke(route, initial, FakeClient(reply))
    feedback = mod.completion_feedback(terminal)
    next_request = mod.repair_request(initial, previous_request=initial,
        previous_request_sha256="a" * 64, response=terminal, feedback=feedback)
    assert next_request["content"][:-1] == initial["content"]
    assert next_request["response_schema"] == initial["response_schema"]
    assert next_request["generation"] == initial["generation"]
    packet = json.loads(next_request["content"][-1]["text"])
    assert packet["previous_answer"] == terminal.visible_output
    assert packet["feedback"]["code"] == "json_invalid"
    assert next_request["completion"]["round"] == 1
    last = mod.repair_request(initial, previous_request=next_request,
        previous_request_sha256="b" * 64, response=terminal, feedback=feedback)
    assert len(last["content"]) == len(next_request["content"])
    assert last["completion"]["round"] == 2
    with pytest.raises(ValueError, match="completion_exhausted"):
        mod.repair_request(initial, previous_request=last,
            previous_request_sha256="c" * 64, response=terminal, feedback=feedback)


@pytest.mark.parametrize("detail", ["model_mismatch", "output_bytes", "usage_invalid",
    "unexpected_item_type", "transport_secret", "anthropic_unexpected_tool"])
def test_untrusted_or_truncated_outcome_is_never_repairable(detail):
    from src.sa.article_review_failures import ReviewFailure
    assert not completion().repairable_failure(ReviewFailure(kind="response_validation", detail=detail))


@pytest.mark.parametrize("fields", [dict(kind="http", http_status=401),
    dict(kind="network"), dict(kind="response_structure", http_status=429),
    dict(kind="response_structure", rate_limit_status="rejected")])
def test_decoder_does_not_reclassify_transport_failure_as_content(tmp_path, fields):
    from src.sa.article_review_failures import ReviewFailure
    from src.sa.article_review_route import ReviewUnavailable
    route, req, _ = small_case(tmp_path)
    failure = ReviewFailure(detail="json_invalid", **fields)
    def decode():
        raise ReviewUnavailable("review_result_invalid", failure=failure)
    with pytest.raises(ReviewUnavailable) as caught:
        completion().terminal_delivery(wire={"completion": True}, stage="dossier", limit=100,
            visible="bad JSON", decode=decode, usage=dict(input_tokens=1, output_tokens=1,
            image_tokens=None, cost_usd=None), provider_request_id=None, provenance=route.provenance)
    assert caught.value.failure == failure


def test_valid_result_and_abstention_are_never_repaired(tmp_path):
    route, req, raw = small_case(tmp_path)
    req = completion().initial_request(req, completion().CompletionPolicy())
    result = invoke(route, req, FakeClient(response(raw, request=req)))
    assert result.status == "completed"
    assert completion().completion_feedback(result) is None


def test_completion_policy_and_round_chain_fail_closed(tmp_path):
    from src.sa.article_review_route import review_payload_preflight, ReviewUnavailable
    route, req, _ = small_case(tmp_path)
    mod = completion()
    for value in (-1, True, 3):
        with pytest.raises(ValueError):
            mod.CompletionPolicy(max_repairs=value)
    forged = mod.initial_request(req, mod.CompletionPolicy())
    forged["completion"]["round"] = 1
    with pytest.raises(ReviewUnavailable):
        review_payload_preflight(route, request=forged)


def test_feedback_requires_typed_semantic_metadata(tmp_path):
    from src.sa.article_review_dossiers import DossierError
    route, req, raw = small_case(tmp_path)
    req = completion().initial_request(req, completion().CompletionPolicy())
    result = invoke(route, req, FakeClient(response(raw, request=req)))
    error = DossierError("dossier_result_invalid", reason_code="dossier_claims_empty",
                         locations=(("claims",),))
    feedback = completion().completion_feedback(result, error)
    assert feedback.code == "dossier_claims_empty" and feedback.locations == ("claims",)
    forged = ValueError("dossier_claims_empty")
    forged.reason_code, forged.locations = error.reason_code, error.locations
    assert completion().completion_feedback(result, forged) is None
    unsafe = DossierError("dossier_input_invalid", reason_code="dossier_source_version")
    assert completion().completion_feedback(result, unsafe) is None


def test_new_http_start_defaults_completion_but_old_policy_remains_legacy():
    from src.api.routes.sa_article_review import StartRequest
    from tests.test_sa_article_review_batches import policy
    old = policy().model_dump(mode="json")
    old.pop("completion")
    start = StartRequest.model_validate(dict(request_id="start", preflight_id="preflight", policy=old))
    assert start.policy.completion == completion().CompletionPolicy()
    assert policy().completion is None
    disabled = StartRequest.model_validate(dict(request_id="start", preflight_id="preflight",
        policy={**old, "completion": {"version": "1", "max_repairs": 0}}))
    assert disabled.policy.completion.max_repairs == 0


def test_visible_answer_retention_preserves_existing_b_wire_limit(tmp_path):
    from src.sa.article_review_transport import ModelResult
    from src.sa.article_review_comparison_delivery import MAX_WIRE_BYTES
    from src.sa.article_review_failures import ReviewFailure
    route, req, _ = small_case(tmp_path, "comparison")
    first = completion().initial_request(req, completion().CompletionPolicy())
    values = dict(schema_version=1, raw_json=None, status="invalid", refusal=False,
        provenance=route.provenance, provider_request_id=None,
        usage=dict(input_tokens=None, output_tokens=None, image_tokens=None, cost_usd=None),
        failure=ReviewFailure(kind="response_validation", detail="delivery_schema_invalid"))
    visible = "x" * (1048576 + 1)
    result = ModelResult(**values, visible_output=visible)
    repaired = completion().repair_request(first, previous_request=first, previous_request_sha256="a" * 64,
        response=result, feedback=completion().completion_feedback(result))
    assert json.loads(repaired["content"][-1]["text"])["previous_answer"] == visible
    with pytest.raises(ValueError):
        ModelResult(**values, visible_output="x" * (MAX_WIRE_BYTES + 1))


@pytest.mark.parametrize("field", ["raw_json", "visible_output"])
@pytest.mark.parametrize("encoding", ["ascii", "utf8", "not-string"])
def test_restored_answer_caps_are_checked_before_model_decoding(monkeypatch, field, encoding):
    from src.sa.article_review_transport import MAX_REVIEW_OUTPUT_BYTES, ModelResult

    limit = MAX_REVIEW_OUTPUT_BYTES if field == "raw_json" else completion().MAX_WIRE_BYTES
    body = ("x" * (limit + 1) if encoding == "ascii" else
            "\u00e9" * (limit // 2 + 1) if encoding == "utf8" else {"not": "text"})

    def forbidden(*args, **kwargs):
        pytest.fail("oversized or non-string answer reached model decoding")

    monkeypatch.setattr(ModelResult, "model_validate_json", forbidden)
    with pytest.raises(ValueError, match="completion_answer_unavailable"):
        completion().restore_response({field: body})


@pytest.mark.parametrize("padding", ["x", "\x00"])
def test_restored_metadata_cannot_borrow_answer_headroom(monkeypatch, padding):
    from src.sa.article_review_completion import RESPONSE_METADATA_BYTES
    from src.sa.article_review_transport import ModelResult

    count = RESPONSE_METADATA_BYTES + 1 if padding == "x" else RESPONSE_METADATA_BYTES // 6 + 1

    def forbidden(*args, **kwargs):
        pytest.fail("oversized metadata reached model decoding")

    monkeypatch.setattr(ModelResult, "model_validate_json", forbidden)
    with pytest.raises(ValueError, match="review_record_too_large"):
        completion().restore_response({"raw_json": None, "visible_output": None, "untrusted": padding * count})
