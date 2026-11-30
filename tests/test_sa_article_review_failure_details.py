"""Round 5F diagnostics retain fixed codes, never provider prose."""

import asyncio
import json
import traceback
from types import SimpleNamespace

import httpx
import pytest
from openai import AsyncOpenAI
from pydantic import ValidationError

from src.agents.shared.output_boundary import OutputGuard, output_scope
from src.sa.article_review_failures import ReviewFailure, failure_dict, provider_failure
from src.sa.article_review_route import ReviewUnavailable, resolve_review_route
from src.sa.article_review_transport import run_review_transport
from tests.test_sa_article_review_route import CHANNELS, ceiling, context, request


@pytest.mark.parametrize("message,detail", [
    ("Too many union types in schema: maximum 16", "schema_limit_union"),
    ("Schema has too many optional parameters; limit is 24", "schema_limit_optional"),
    ("Compiled grammar is too complex", "schema_too_complex"),
    ("Unsupported schema keyword: oneOf", "schema_unsupported"),
    ("Invalid regex in schema", "schema_regex"),
    ("The pattern is not supported by this schema", "schema_regex"),
    ("Unsupported regular expression syntax", "schema_regex"),
    ("Unclassified provider error", "other"),
])
def test_provider_message_is_only_a_fixed_detail(message, detail):
    canary = "PRIVATE-CANARY-not-for-persistence"
    failure = provider_failure({"type": "invalid_request_error", "message": message + " " + canary},
                               http_status=400)
    assert failure.detail == detail
    assert canary not in failure.model_dump_json() + repr(failure)
    assert "message" not in failure.model_dump()
    OutputGuard((canary,)).check(failure.model_dump(mode="json"))


def test_detail_and_cleanup_steps_are_fixed_and_output_guarded():
    failure = ReviewFailure(kind="response_structure", detail="message_count",
                            cleanup_failed=True, cleanup_steps=("stream", "child"))
    assert failure_dict(failure)["cleanup_steps"] == ["stream", "child"]
    error = ReviewUnavailable("review_result_invalid", detail="message_count")
    assert error.args == ("review_result_invalid",) and error.failure.detail == "message_count"
    for field, value in (("detail", "provider-private-text"), ("cleanup_steps", ("private-path",))):
        with pytest.raises(ValidationError):
            ReviewFailure.model_validate({"kind": "cleanup", field: value})
    with output_scope("message_count"):
        assert failure_dict(failure) is None


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_sdk_parser_rejection_has_fixed_detail_without_retaining_body(provider):
    import importlib
    import httpx2
    from src.sa.article_review_failures import classify_failure
    canary = "PRIVATE-CANARY-SDK-VALIDATION"
    response = httpx2.Response(200, request=httpx2.Request("POST", "https://synthetic.invalid"))
    error = importlib.import_module(provider).APIResponseValidationError(response,
        body={"private": canary}, message=canary)
    failure = classify_failure(error)
    assert failure.kind == "response_structure" and failure.detail == "sdk_response_validation"
    assert canary not in failure.model_dump_json() + repr(failure)


@pytest.mark.parametrize("message,detail", [
    ("Unsupported schema keyword oneOf", "schema_unsupported"),
    ("Invalid schema pattern (?:...) regex", "schema_regex"),
    ("Compiled grammar is too large", "schema_too_complex"),
    ("Too large for grammar compilation", "schema_too_complex"),
])
def test_real_http_message_not_retained_in_public_exception_chain(tmp_path, caplog, capsys, message, detail):
    from src.auth_drivers.article_review_openai_api import OpenAIReviewTransport
    route = resolve_review_route(**context(tmp_path, CHANNELS[0]))
    req = request(route=route)
    canary, clients, calls = "PRIVATE-CANARY-raw-provider-message", [], []

    def handle(http_request):
        calls.append(http_request)
        return httpx.Response(400, json={"error": {"type": "invalid_request_error",
            "code": "invalid_json_schema", "message": message + " " + canary}})

    def factory(**options):
        client = AsyncOpenAI(**options, http_client=httpx.AsyncClient(
            transport=httpx.MockTransport(handle), trust_env=False))
        clients.append(client)
        return SimpleNamespace(responses=client.responses, close=client.close)

    with pytest.raises(ReviewUnavailable) as caught:
        asyncio.run(run_review_transport(route=route, request=req, ceiling=ceiling(route, req),
            transport=OpenAIReviewTransport(client=factory, test_only=True), test_only=True))
    error = caught.value
    assert error.failure.detail == detail
    assert error.__context__ is None and error.__cause__ is None
    assert canary not in repr(error) + str(error) + json.dumps(failure_dict(error.failure))
    assert canary not in "".join(traceback.format_exception(error)) + caplog.text
    captured = capsys.readouterr()
    assert canary not in captured.out + captured.err
    assert len(calls) == 1 and clients[0].is_closed()


@pytest.mark.parametrize("fault,detail", [
    ("status", "response_status"), ("error", "response_terminal_conflict"),
    ("usage", "usage_over_limit"), ("empty", "message_count"),
    ("annotations", "message_annotations"), ("model", "model_mismatch"),
])
def test_responses_checkpoints_are_distinguishable(tmp_path, fault, detail):
    from tests.test_sa_article_review_openai_api import small_case, response
    from src.auth_drivers.article_review_openai_api import _validate_response_structure
    route, _, raw = small_case(tmp_path)
    value = response(raw)
    if fault == "status":
        value.status = "queued"
    elif fault == "error":
        value.error = SimpleNamespace(code="server_error")
    elif fault == "usage":
        value.usage.output_tokens = 10001
    elif fault == "empty":
        value.output = []
    elif fault == "annotations":
        value.output[0].content[0].annotations = [{}]
    elif fault == "model":
        value.model = "unexpected-model"
    with pytest.raises(ReviewUnavailable) as caught:
        _validate_response_structure(value, model=route.provenance.model,
                                     max_output_tokens=10000, max_output_bytes=131072)
    assert caught.value.failure.detail == detail
