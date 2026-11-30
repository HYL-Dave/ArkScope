"""Real parser diagnostics expose bounded locations, never input or error prose."""

import asyncio
import json
from dataclasses import dataclass

import httpx
import pytest
from openai import APIResponseValidationError
from pydantic import ValidationError

from src.agents.shared.output_boundary import output_scope
from src.sa.article_review_failures import classify_failure, failure_dict, safe_failure
from src.sa.article_review_route import ReviewUnavailable
from tests.test_sa_article_review_chatgpt_sse import Bytes, call, closed, delta, terminal, wire
from tests.test_sa_article_review_claude_diagnostics import frames, read


@pytest.mark.parametrize("extra", [False, True])
def test_real_sdk_missing_logprobs_reports_location_only(wire, extra):
    event = delta("PRIVATE-INPUT-CANARY")
    event.pop("logprobs")
    if extra:
        event["extra_unknown"] = "PRIVATE-EXTRA-CANARY"
    wire.replies.append(Bytes([event, terminal()]))
    with pytest.raises(ReviewUnavailable) as caught:
        asyncio.run(call(wire))
    failure = failure_dict(caught.value.failure)
    assert failure["detail"] == "sdk_response_validation"
    errors = failure.get("validation_errors")
    assert errors and len(errors) <= 8
    assert any(e["loc"].endswith("logprobs") and e["type"] == "missing" for e in errors), errors
    assert all(set(e) == {"loc", "type"} for e in errors)
    assert "CANARY" not in json.dumps(failure) + repr(caught.value)
    closed(wire)


def test_sdk_unknown_extra_field_policy_is_not_changed(wire):
    event = delta("synthetic delta")
    event["extra_unknown"] = {"opaque": "PRIVATE-CANARY"}
    wire.replies.append(Bytes([event, terminal()]))
    assert asyncio.run(call(wire))["status"] == "completed"
    closed(wire)


def sdk_error(locations):
    cause = ValidationError.from_exception_data("SyntheticModel", [
        dict(type="int_parsing", loc=loc, input="PRIVATE-INPUT-CANARY") for loc in locations])
    error = APIResponseValidationError(httpx.Response(200,
        request=httpx.Request("POST", "https://synthetic.invalid")), body=None)
    error.__cause__ = cause
    return error


def test_validation_locations_are_bounded_and_non_identifier_keys_are_redacted():
    failure = classify_failure(sdk_error([("response", "output", 0, "content", 2, "text"),
        ("mapping", "private@example.invalid"), ("mapping", "x" * 1000),
        ("many", *(["part"] * 200)), *[("items", i) for i in range(20)]]))
    errors = failure_dict(failure).get("validation_errors")
    assert errors and len(errors) == 8
    assert errors[0] == {"loc": "response.output.0.content.2.text", "type": "int_parsing"}
    assert errors[1]["loc"] == errors[2]["loc"] == "[key].[key]"
    assert all(len(e["loc"]) <= 512 and len(e["type"]) <= 96 for e in errors)
    assert "PRIVATE" not in repr(failure) and "@" not in failure.model_dump_json()


def test_validation_diagnostics_honor_both_known_and_current_secrets():
    error = sdk_error([("output", "KnownSecretValue")])
    safe = classify_failure(error, secrets=("KnownSecretValue",))
    assert safe.detail == "sdk_response_validation"
    assert "KnownSecretValue" not in safe.model_dump_json()
    with output_scope("KnownSecretValue"):
        safe = classify_failure(error)
        assert safe.detail == "sdk_response_validation"
        assert "KnownSecretValue" not in safe.model_dump_json()
    original = classify_failure(error)
    assert original.validation_errors
    rechecked = safe_failure(original, secrets=("KnownSecretValue",))
    assert rechecked is None or "KnownSecretValue" not in rechecked.model_dump_json()


def test_unknown_sse_kind_masks_untrusted_branch_and_field_names():
    error = sdk_error([("VariantA", "field"), ("VariantB", "field")])
    error.body = {"type": "unknown_provider_kind", "private": "PRIVATE-CANARY"}
    assert failure_dict(classify_failure(error))["validation_errors"] == [
        {"loc": "[key].[key]", "type": "int_parsing"}, {"loc": "[key].[key]", "type": "int_parsing"}]


def test_unreviewed_auth_field_names_are_not_public_review_locations():
    errors = failure_dict(classify_failure(sdk_error([("access_token",), ("secret",)])))["validation_errors"]
    assert [e["loc"] for e in errors] == ["[key]", "[key]"]


def test_stored_validation_metadata_is_bounded_and_closed():
    from src.sa.article_review_failures import ReviewFailure
    base = dict(kind="response_structure", detail="sdk_response_validation")
    for errors in ([dict(loc="a", type="missing")] * 9, [dict(loc="x" * 513, type="missing")],
                   [dict(loc="a", type="missing", input="PRIVATE-CANARY")], [dict(loc="unsafe/email@", type="missing")]):
        assert failure_dict({**base, "validation_errors": errors}) is None
    assert ReviewFailure.model_validate({**base, "validation_errors": [dict(loc="", type="missing")]}).validation_errors


def test_unknown_non_dataclass_is_still_bounded_diagnostic():
    with pytest.raises(ReviewUnavailable) as caught:
        read([*frames()[:1], object()])
    assert failure_dict(caught.value.failure) == dict(kind="response_structure", detail="claude_message_type",
                                                    sdk_message_type="unknown")


@pytest.mark.parametrize("subtype,expected", [("new_notice", "new_notice"),
    ("unsafe/name", None), ("private@example.invalid", None), ("x" * 97, None)])
def test_unknown_system_subtype_is_noted_with_safe_name(subtype, expected):
    from claude_agent_sdk import SystemMessage
    items = frames()
    items.insert(1, SystemMessage(subtype=subtype, data={"message": "PRIVATE-CANARY"}))
    result = read(items)
    assert result["stream_notes"] == [dict(type="SystemMessage", subtype=expected or "unknown", count=1)]
    assert "PRIVATE-CANARY" not in json.dumps(result)


@pytest.mark.parametrize("known", [False, True])
def test_informational_dataclass_uses_fixed_sdk_name(known):
    from claude_agent_sdk import StreamEvent
    @dataclass
    class PrivateProviderName:
        content: str = "PRIVATE-CANARY"
    item = StreamEvent(uuid="fixture", session_id="fixture-session", event={}) if known else PrivateProviderName()
    items = frames()
    items.insert(1, item)
    result = read(items)
    assert result["stream_notes"] == [dict(type="StreamEvent" if known else "unknown", count=1)]
    assert "PrivateProviderName" not in json.dumps(result)


@pytest.mark.parametrize("status,kind", [
    ("allowed", None), ("allowed", "five_hour"), ("allowed_warning", "seven_day"),
    ("allowed_warning", "seven_day_overage_included"), ("allowed", "future_window"),
    ("rejected", "five_hour"), ("rejected", "future_window"),
])
def test_real_parser_rate_limit_only_accepts_reviewed_status_and_session(status, kind):
    from claude_agent_sdk._internal.message_parser import parse_message
    event = parse_message(dict(type="rate_limit_event", uuid="fixture", session_id="fixture-session",
        rate_limit_info={"status": status, "rateLimitType": kind, "resetsAt": 1,
                         "overageStatus": "rejected", "overageDisabledReason": "PRIVATE-CANARY"}))
    items = frames()
    items.insert(-1, event)
    if status == "rejected":
        with pytest.raises(ReviewUnavailable) as caught:
            read(items)
        detail = failure_dict(caught.value.failure)
        assert detail["detail"] == "claude_rate_limited"
        assert detail["rate_limit_status"] == status and detail.get("rate_limit_type") == kind
    else:
        result = read(items)
        assert result["status"] == "completed"
        detail = result["rate_limit"]
        assert detail == {"status": status, "rate_limit_type": kind}
    assert "PRIVATE-CANARY" not in json.dumps(detail)


@pytest.mark.parametrize("fault", ["session", "before_init", "status"])
def test_rate_limit_does_not_relax_other_guards(fault):
    from claude_agent_sdk import RateLimitEvent, RateLimitInfo
    event = RateLimitEvent(rate_limit_info=RateLimitInfo(status="allowed", rate_limit_type="five_hour"),
                          uuid="fixture", session_id="fixture-session")
    items = frames()
    if fault == "session": event.session_id = "wrong-session"
    if fault == "status": event.rate_limit_info.status = "unknown"
    items.insert(0 if fault == "before_init" else 1, event)
    with pytest.raises(ReviewUnavailable):
        read(items)


@pytest.mark.parametrize("kind", ["private@example.invalid", "x" * 97, {"private": "CANARY"}])
def test_optional_rate_window_does_not_discard_a_completed_answer_or_leak_metadata(kind):
    from claude_agent_sdk import RateLimitEvent, RateLimitInfo
    items = frames()
    items.insert(-1, RateLimitEvent(rate_limit_info=RateLimitInfo(
        status="allowed_warning", rate_limit_type=kind), uuid="fixture", session_id="fixture-session"))
    result = read(items)
    assert result["status"] == "completed" and result["value"] == {"ok": True}
    assert result["rate_limit"] == {"status": "allowed_warning", "rate_limit_type": None}
    assert "CANARY" not in json.dumps(result) and "private@" not in json.dumps(result)


def test_rate_window_metadata_respects_selected_secret_redaction():
    from src.sa.article_review_failures import RateLimitObservation, ReviewFailure
    with output_scope("selected_window"):
        observation = RateLimitObservation(status="allowed_warning", rate_limit_type="selected_window")
    assert observation.rate_limit_type is None
    failure = ReviewFailure(kind="provider", detail="claude_rate_limited",
        rate_limit_status="rejected", rate_limit_type="selected_window")
    checked = safe_failure(failure, secrets=("selected_window",))
    assert checked is not None and checked.rate_limit_status == "rejected"
    assert checked.rate_limit_type is None and "selected_window" not in checked.model_dump_json()


def test_5h_claude_adapter_identity_invalidates_old_pairing(tmp_path):
    from src.sa.article_review_route import resolve_review_route
    from tests.test_sa_article_review_route import CHANNELS, context
    ctx = context(tmp_path, CHANNELS[3])
    ctx["admission_records"][0]["pairing"]["adapter_version"] = "3"
    with pytest.raises(ReviewUnavailable, match="review_admission_required"):
        resolve_review_route(**ctx)
