"""Failure observations are independent of acceptance and public exceptions."""

import asyncio
import importlib
import importlib.util
import json
import pickle

from jsonschema import Draft202012Validator
import pytest

from src.agents.shared.output_boundary import OutputBoundaryError, output_scope


def diagnostics():
    name = "src.sa.article_review_diagnostics"
    assert importlib.util.find_spec(name) is not None, "diagnostic capture is missing"
    return importlib.import_module(name)


def test_invalid_answer_keeps_private_output_and_reported_usage():
    module = diagnostics()
    answer = '{"claim":"private-output-canary","wrong":true}'
    with module.diagnostic_scope(requested_model="fixture-model", request_sha256="a" * 64) as capture:
        capture.observe_output("response_text", answer)
        capture.observe_usage(input_tokens=21, output_tokens=8, reasoning_tokens=3)
        capture.observe_model("fixture-model-20261101")
        capture.observe_finish("completed")
        try:
            Draft202012Validator({"type": "object", "required": ["claims"]}).validate(json.loads(answer))
        except Exception as error:
            capture.observe_error(error, phase="wire_validation")
        public = capture.summary().model_dump(mode="json")
        private = capture.private_record()
        assert public["usage"]["input_tokens"] == 21
        assert public["usage"]["output_tokens"] == 8
        assert public["reasoning_tokens"] == 3
        assert public["observed_models"] == ["fixture-model-20261101"]
        assert public["finish_reason"] == "completed"
        assert public["issues"][0]["type"] == "required"
        assert "private-output-canary" not in json.dumps(public)
        assert private["snapshots"][0]["value"] == answer
        assert private["snapshots"][0]["status"] == "complete"
        assert private["request_sha256"] == "a" * 64
        assert "private-output-canary" not in repr(capture)


@pytest.mark.parametrize("transform", [lambda value: value, lambda value: json.dumps(value)[1:-1]])
def test_secret_response_is_wholly_redacted(transform):
    module = diagnostics()
    secret = 'private-canary-"credential-6173'
    with module.diagnostic_scope(secrets=(secret,)) as capture:
        capture.observe_output("response_text", "prefix " + transform(secret) + " suffix")
        private = capture.private_record()
        assert private["snapshots"][0]["status"] == "redacted"
        assert private["snapshots"][0]["value"] == "[REDACTED]"
        assert "credential-6173" not in json.dumps(private)
        assert "credential-6173" not in capture.summary().model_dump_json()


def test_split_stream_secret_and_late_registration_are_redacted():
    module = diagnostics()
    secret = "stream-private-canary-2397"
    with module.diagnostic_scope() as capture:
        capture.append_text(secret[:12])
        capture.append_text(secret[12:])
        capture.add_secrets((secret,))
        private = capture.private_record()
        assert private["snapshots"][0]["status"] == "redacted"
        assert "canary-2397" not in json.dumps(private)


def test_ambient_guard_also_applies_to_private_capture():
    module = diagnostics()
    with output_scope("ambient-private-canary"):
        with module.diagnostic_scope() as capture:
            capture.observe_output("tool_input", {"value": "ambient-private-canary"})
            assert capture.private_record()["snapshots"][0]["status"] == "redacted"


def test_oversized_capture_is_explicit_and_never_silently_complete():
    module = diagnostics()
    with module.diagnostic_scope(max_capture_bytes=128) as capture:
        capture.observe_output("response_text", "x" * 129)
        private = capture.private_record()
        item = private["snapshots"][0]
        assert item["status"] == "truncated"
        assert item["value"] is None
        assert item["observed_bytes"] > 128
        assert capture.summary().capture_status == "truncated"


def test_no_response_is_not_zero_usage_or_empty_success():
    module = diagnostics()
    with module.diagnostic_scope() as capture:
        summary = capture.summary()
        assert summary.capture_status == "not_received"
        assert summary.usage.input_tokens is None
        assert summary.usage.output_tokens is None
        assert capture.private_record()["snapshots"] == []


def test_repeated_observation_does_not_displace_original_answer():
    module = diagnostics()
    class Observation:
        pass
    observation = Observation()
    with module.diagnostic_scope(max_capture_bytes=256) as capture:
        for _ in range(20):
            capture.observe_output("response_text", "x" * 100, owner=observation, slot=0)
        assert capture.summary().capture_status == "complete"
        assert len(capture.private_record()["snapshots"]) == 1


def test_equal_values_without_shared_observation_identity_remain_distinct():
    module = diagnostics()
    with module.diagnostic_scope(max_capture_bytes=256) as capture:
        capture.observe_output("response_text", "x" * 100)
        capture.observe_output("response_text", "x" * 100)
        assert len(capture.private_record()["snapshots"]) == 2
        assert capture.summary().capture_status == "complete"


def test_envelope_does_not_erase_reported_reasoning_usage():
    module = diagnostics()
    with module.diagnostic_scope() as capture:
        capture.observe_usage(input_tokens=123, output_tokens=45, reasoning_tokens=12)
        module.observe_envelope({"usage": {"input_tokens": 123, "output_tokens": 45}})
        assert capture.summary().reasoning_tokens == 12


def test_diagnostic_locations_do_not_retain_messages_values_or_arbitrary_keys():
    module = diagnostics()
    raw = {"answer-not-a-location@example.invalid": "wrong-value-canary"}
    schema = {"type": "object", "additionalProperties": {"type": "integer"}}
    with module.diagnostic_scope() as capture:
        try:
            Draft202012Validator(schema).validate(raw)
        except Exception as error:
            capture.observe_error(error, phase="canonical_validation")
        item = capture.summary().issues[0]
        assert item.loc == "[key]"
        assert item.type == "type"
        assert "wrong-value-canary" not in capture.summary().model_dump_json()
        assert "example.invalid" not in capture.summary().model_dump_json()


def test_capture_is_task_local_and_restores_outer_scope():
    module = diagnostics()

    async def run_one(value):
        with module.diagnostic_scope() as capture:
            capture.observe_output("response_text", value)
            await asyncio.sleep(0)
            assert module.current_diagnostics() is capture
            return capture.private_record()["snapshots"][0]["value"]

    async def run_both():
        return await asyncio.gather(run_one("first"), run_one("second"))

    with module.diagnostic_scope() as outer:
        assert asyncio.run(run_both()) == ["first", "second"]
        assert module.current_diagnostics() is outer
    assert module.current_diagnostics() is None


def test_subscription_preflight_thread_keeps_dispatch_context():
    from src.auth_drivers.subscription_structured_output import _run_sync_preflight
    module = diagnostics()
    async def invoke():
        with module.diagnostic_scope() as capture:
            observed = await _run_sync_preflight(module.current_diagnostics,
                deadline=asyncio.get_running_loop().time() + 5, label="synthetic")
            assert observed is capture
    asyncio.run(invoke())


def test_collector_cannot_be_pickled_with_private_output():
    module = diagnostics()
    with module.diagnostic_scope() as capture:
        capture.observe_output("response_text", "not-for-public-serialization")
        with pytest.raises(OutputBoundaryError):
            pickle.dumps(capture)


def test_invalid_usage_stays_unknown_and_is_classified():
    module = diagnostics()
    with module.diagnostic_scope() as capture:
        capture.observe_usage(input_tokens=-1, output_tokens=True)
        summary = capture.summary()
        assert summary.usage.input_tokens is None
        assert summary.usage.output_tokens is None
        assert summary.usage_status == "invalid"


def test_issue_list_is_bounded_and_records_no_exception_prose():
    module = diagnostics()
    with module.diagnostic_scope() as capture:
        for _ in range(20):
            capture.observe_error(ValueError("private-prose-canary"), phase="semantic_validation")
        assert len(capture.summary().issues) == 8
        assert "private-prose-canary" not in capture.summary().model_dump_json()


def test_phase_change_preserves_current_failure_location():
    module = diagnostics()
    with module.diagnostic_scope() as capture:
        capture.set_location("relations", 2, "subject_claim_ids", 0)
        capture.observe_error(ValueError("delivery_reference_invalid"), phase="expansion")
        assert capture.summary().issues[0].loc == "relations.2.subject_claim_ids.0"


def test_stream_and_snapshots_share_one_serialized_capture_budget():
    module = diagnostics()
    with module.diagnostic_scope(max_capture_bytes=128) as capture:
        capture.observe_output("tool_input", {"value": "x" * 80})
        capture.append_text("\0" * 30)
        private = capture.private_record()
        assert private["snapshots"][1]["status"] == "truncated"
        assert private["snapshots"][1]["value"] is None


def test_private_capture_rejects_late_secret_in_encoded_form():
    import base64

    module = diagnostics()
    secret = "encoded-private-canary-5498"
    with module.diagnostic_scope() as capture:
        capture.observe_output("response_text", base64.b64encode(secret.encode()).decode())
        capture.add_secrets((secret,))
        assert capture.private_record()["snapshots"][0]["status"] == "redacted"
