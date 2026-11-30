"""Failure evidence uses synthetic credentials and an in-memory HTTP boundary."""

import asyncio
import base64
import importlib
import json
import socket
import ssl
from types import SimpleNamespace

import httpx
import httpx2
import pytest
from anthropic import AsyncAnthropic
from openai import AsyncOpenAI

from src.sa.article_review_route import ReviewUnavailable
from src.sa.article_review_transport import run_review_transport
from tests.test_sa_article_review_route import CHANNELS, ceiling, context, private_config, request
from tests.test_sa_article_review_batches import batch_case


def failures():
    name = "src.sa.article_review_failures"
    assert importlib.util.find_spec(name), "missing safe failure diagnostics"
    return importlib.import_module(name)


def test_unavailable_preserves_public_text_and_args():
    failure = failures().ReviewFailure(kind="http", http_status=400)
    error = ReviewUnavailable("review_transport_failed", failure=failure)
    assert str(error) == "review_transport_failed"
    assert error.args == ("review_transport_failed",)
    assert error.failure == failure
    assert ReviewUnavailable("review_pairing_changed").failure.kind == "local_admission"
    assert ReviewUnavailable("review_result_invalid").failure.kind == "response_structure"
    assert ReviewUnavailable("review_cleanup_failed").failure.kind == "cleanup"


@pytest.mark.parametrize("value", ["private message", "x" * 97, "unsafe\nvalue", "https://private.invalid",
    "sk-synthetic-secret", "Bearer_token", "eyJhbGciOiJIUzI1NiJ9.secret.signature", {}, [], 401, True,
    "Authorization", "data:image/png;base64,private", "\u4e2d", "private@account"])
def test_provider_fields_drop_dangerous_values(value):
    f = failures().provider_failure(dict(type=value, code=value, param=value, message="never retain"))
    assert f.model_dump(exclude_none=True) == {"kind": "provider", "detail": "other"}


def test_provider_fields_use_existing_secret_scanner_without_store_reads():
    from src.agents.shared.output_boundary import OutputGuard, output_scope
    mod = failures()
    secret = "synthetic-key"
    encoded = base64.b64encode(secret.encode()).decode().rstrip("=")
    with output_scope(secret):
        f = mod.provider_failure(dict(type=secret, code=encoded, param="text.format.schema"))
    assert f.model_dump(exclude_none=True) == dict(kind="provider", provider_param="text.format.schema")
    OutputGuard((secret,)).check(f.model_dump(mode="json"))
    assert mod.provider_failure(dict(code=secret), secrets=(secret,)).provider_code is None


@pytest.mark.parametrize("exc,kind", [(socket.gaierror(-2, "private hostname"), "dns"),
    (ssl.SSLError("private TLS detail"), "tls"), (httpx.ConnectError("private URL"), "network"),
    (httpx.ReadTimeout("private timeout"), "timeout"), (TimeoutError("private"), "timeout"),
    (RuntimeError("private"), "transport")])
def test_classification_is_typed_not_message_based(exc, kind):
    outer = RuntimeError("never inspect this")
    outer.__cause__ = exc
    assert failures().classify_failure(outer).model_dump(exclude_none=True) == {"kind": kind}


@pytest.mark.parametrize("provider,index", [("openai", 0), ("anthropic", 1)])
@pytest.mark.parametrize("fault", [400, 401, 404, 429, 500, "network", "timeout", "dns", "tls", "malicious", "secret"])
def test_real_sdk_http_errors_survive_adapter_and_shared_boundary(tmp_path, provider, index, fault):
    from src.sa.article_review_route import resolve_review_route
    mod = failures()
    route = resolve_review_route(**context(tmp_path, CHANNELS[index]))
    req = request(route=route)
    calls, clients = [], []

    def handler(http_request):
        calls.append(http_request.url.path)
        if fault == "timeout":
            raise httpx.ReadTimeout("private timeout", request=http_request)
        if fault in {"network", "dns", "tls"}:
            error = httpx.ConnectError("private network detail", request=http_request)
            if fault == "dns":
                raise error from socket.gaierror(-2, "private hostname")
            if fault == "tls":
                raise error from ssl.SSLError("private TLS detail")
            raise error
        error = dict(type="invalid_request_error", code="invalid_json_schema", param="text.format.schema",
                     message="private response and synthetic-key", headers={"Authorization": "private"})
        if fault == "malicious":
            error.update(type="unsafe\nvalue", code="x" * 97, param={"private": "private"})
        elif fault == "secret":
            error.update(type="synthetic-key", code=base64.b64encode(b"synthetic-key").decode().rstrip("="),
                         param="sk-synthetic-secret")
        return httpx.Response(fault if type(fault) is int else 400, json={"type": "error", "error": error},
            headers={"x-request-id": "private request id"})

    def factory(**options):
        cls = AsyncOpenAI if provider == "openai" else AsyncAnthropic
        mock = httpx.MockTransport(handler)
        class AnthropicHTTPFixture(httpx2.AsyncBaseTransport):
            async def handle_async_request(self, native):
                converted = httpx.Request(native.method, str(native.url), content=await native.aread())
                try:
                    reply = await mock.handle_async_request(converted)
                except httpx.TimeoutException as exc:
                    raise httpx2.ReadTimeout("synthetic", request=native) from exc
                except httpx.NetworkError as exc:
                    raise httpx2.ConnectError("synthetic", request=native) from exc
                return httpx2.Response(reply.status_code, headers=dict(reply.headers), content=reply.content)
        http = (httpx.AsyncClient(transport=mock, trust_env=False) if provider == "openai" else
                httpx2.AsyncClient(transport=AnthropicHTTPFixture(), trust_env=False))
        client = cls(**options, http_client=http)
        clients.append(client)
        # Explicit HTTP fixture wrapper keeps real SDK serialization/status mapping,
        # while fixture admission can never construct a network-backed client.
        return SimpleNamespace(close=client.close, **{
            "responses" if provider == "openai" else "messages":
                client.responses if provider == "openai" else client.messages})

    if provider == "openai":
        from src.auth_drivers.article_review_openai_api import OpenAIReviewTransport
        transport = OpenAIReviewTransport(client=factory, test_only=True)
    else:
        from src.auth_drivers.article_review_anthropic_api import AnthropicReviewTransport
        transport = AnthropicReviewTransport(client=factory, test_only=True)
    with pytest.raises(ReviewUnavailable) as caught:
        asyncio.run(run_review_transport(route=route, request=req, ceiling=ceiling(route, req),
                                        transport=transport, test_only=True))
    assert str(caught.value) == "review_transport_failed"  # Existing outer public contract.
    assert caught.value.__context__ is None and caught.value.__cause__ is None
    f = caught.value.failure
    assert f.diagnostics.capture_status == "not_received"
    assert f.diagnostics.request_bytes > 0
    assert f.cleanup_confirmed is True
    if type(fault) is int:
        expected = dict(kind="http", http_status=fault, detail="other",
            provider_type="invalid_request_error", provider_code="invalid_json_schema", provider_param="text.format.schema")
        if fault == 429:
            expected["rate_rejection"] = {"reason": "rate_limited"}
        assert f.model_dump(exclude_none=True, exclude={"diagnostics", "cleanup_confirmed"}) == expected
    elif fault in {"malicious", "secret"}:
        assert f.model_dump(exclude_none=True, exclude={"diagnostics", "cleanup_confirmed"}) == dict(kind="http", http_status=400, detail="other")
    else:
        assert f.model_dump(exclude_none=True, exclude={"diagnostics", "cleanup_confirmed"}) == {"kind": fault}
    assert isinstance(f, mod.ReviewFailure)
    assert len(calls) == len(clients) == 1 and clients[0].is_closed()
    assert "private" not in f.model_dump_json() and "synthetic-key" not in f.model_dump_json()


@pytest.mark.parametrize("diagnostics", [dict(kind="http", http_status=429, provider_code="rate_limit_exceeded", detail="other"),
    dict(kind="response_structure", detail="sdk_response_validation",
         validation_errors=[dict(loc="ResponseTextDeltaEvent.logprobs", type="missing")]),
    dict(kind="provider", detail="claude_rate_limited", sdk_message_type="RateLimitEvent",
         rate_limit_status="rejected", rate_limit_type="five_hour"),
    dict(kind="response_structure", detail="sdk_response_validation",
         stream_notes=[dict(type="response.future_notice", count=2)])])
def test_formal_executor_persists_failure_and_reader_projects_dossier_details(batch_case, diagnostics):
    from tests.test_sa_article_review_executor import setup
    from src.sa.article_review_reader import read_review
    failure = failures().ReviewFailure.model_validate(diagnostics)
    executor, fake, bid = setup(batch_case)
    async def failed(**kwargs):
        raise ReviewUnavailable("review_transport_failed", failure=failure)
    fake.run = failed
    state = asyncio.run(executor.run(bid))
    step = state["steps"]["dossier:a000"]
    assert step["failure"]["diagnostics"]["capture_status"] == "not_received"
    assert {k: v for k, v in step["failure"].items() if k != "diagnostics"} == failure.model_dump(mode="json", exclude_none=True)
    assert state["errors"]["dossier:a000"] == "review_uncertain_dispatch"
    assert state["state"] == "interrupted" and not state["running"]
    assert state["usage"]["unknown_calls"] == 1 and state["usage"]["reserved_output_tokens"] > 0
    page = read_review(batch_case[1].db_path, batch_id=bid, view="articles", assets=batch_case[1].assets)
    assert page["status"] == "ok", page
    assert page["rows"][0]["failure"] == step["failure"]


@pytest.mark.parametrize("diagnostics", [dict(kind="http", http_status=400, provider_code="invalid_json_schema", detail="schema_unsupported"),
    dict(kind="response_structure", detail="sdk_response_validation",
         validation_errors=[dict(loc="ResponseTextDeltaEvent.logprobs", type="missing")]),
    dict(kind="response_structure", detail="claude_system_sequence", sdk_message_type="SystemMessage", system_subtype="new_notice"),
    dict(kind="cleanup", cleanup_failed=True, cleanup_steps=["reap"],
         stream_notes=[dict(type="SystemMessage", subtype="thinking_tokens", count=2)])])
def test_trial_attempt_and_matrix_details_preserve_classification(tmp_path, diagnostics):
    from tests.test_sa_article_review_trial_entry import setup_trial, runner, fake_openai, execute
    mod, _, auth, ledger, contexts, _ = setup_trial(tmp_path)
    failure = failures().ReviewFailure.model_validate(diagnostics)
    async def failed():
        raise ReviewUnavailable("review_transport_failed", failure=failure)
    transport, client = fake_openai(action=failed)
    with runner(ledger, contexts) as run:
        assert execute(run, transport=transport) is None
    attempts = ledger.read()["grants"][auth.id]["attempts"]
    attempt = attempts["P1/A"]
    assert attempt["failure"]["diagnostics"]["capture_status"] == "not_received"
    expected = failure.model_dump(mode="json", exclude_none=True)
    if not failure.cleanup_failed:
        expected['cleanup_confirmed'] = True
    assert {k: v for k, v in attempt["failure"].items() if k != "diagnostics"} == expected
    assert attempt["reason"] == "trial_transport_failed"
    assert attempt["input_tokens"] is None and attempt["reservation"]["input_tokens"] > 0
    row = next(r for r in mod.matrix_report(auth, attempts) if r["row_id"] == "P1")
    assert row["a_validation"]["failure"] == attempt["failure"]
    assert row["stage_details"]["A"]["failure"] == attempt["failure"]
    assert row["stage_details"]["B"]["failure"] is None
    assert len(client.calls) == 1


def test_stored_detail_rejects_nonliteral_prose():
    assert failures().failure_dict({"kind": "http", "detail": "PRIVATE-response-message"}) is None


@pytest.mark.parametrize("provider", ["openai", "anthropic", "chatgpt"])
def test_primary_failure_keeps_http_diagnostic_when_cleanup_also_fails(tmp_path, provider):
    import openai
    import anthropic
    if provider == "openai":
        from tests.test_sa_article_review_openai_api import small_case, FakeClient, response, invoke
        route, req, raw = small_case(tmp_path)
        client = FakeClient(response(raw))
    elif provider == "anthropic":
        from tests.test_sa_article_review_anthropic_api import case, FakeClient, response, invoke
        route, req, raw = case(tmp_path)
        client = FakeClient(response(raw))
    else:
        from tests.test_sa_article_review_chatgpt import case, invoke
        route, req, _, client, _ = case(tmp_path)
    sdk = anthropic if provider == "anthropic" else openai
    reply = httpx.Response(429, request=httpx.Request("POST", "https://synthetic.invalid"))
    async def failed():
        raise sdk.RateLimitError("private", response=reply, body={"code": "rate_limit_exceeded"})
    async def close_failed():
        raise RuntimeError("private cleanup")
    client.action, client.close_action = failed, close_failed
    with pytest.raises(ReviewUnavailable, match="^review_transport_failed$") as caught:
        invoke(route, req, client)
    assert caught.value.failure.kind == "http" and caught.value.failure.http_status == 429
    assert caught.value.failure.cleanup_failed is True
    assert client.closed == 1


def test_shared_boundary_can_classify_secret_lookup_failure_before_assignment(tmp_path, monkeypatch):
    from src.sa.article_review_route import resolve_review_route
    import src.sa.article_review_transport as transport
    route = resolve_review_route(**context(tmp_path))
    req = request(route=route)
    def failed(_):
        raise ReviewUnavailable("review_auth_unavailable")
    monkeypatch.setattr(transport, "_selected_secrets", failed)
    with pytest.raises(ReviewUnavailable, match="^review_transport_failed$") as caught:
        asyncio.run(run_review_transport(route=route, request=req, ceiling=ceiling(route, req),
                                        transport=SimpleNamespace(), test_only=True))
    assert caught.value.failure.kind == "local_admission"


def test_formal_semantic_validation_has_validation_diagnostic(batch_case):
    from tests.test_sa_article_review_executor import setup
    executor, _, bid = setup(batch_case, failure="malformed")
    state = asyncio.run(executor.run(bid))
    assert state["errors"]["dossier:a000"] == "review_dossier_not_validated"
    assert state["steps"]["dossier:a000"]["failure"]["kind"] == "response_validation"


def test_unavailable_does_not_assume_unknown_legacy_codes_are_local_admission():
    error = ReviewUnavailable("provider message must never become evidence")
    assert error.failure.kind == "transport"


def test_sse_provider_error_keeps_only_identifier_fields():
    from src.auth_drivers.chatgpt_official_transport import _consume_review_stream
    async def events():
        yield SimpleNamespace(type="error", code="invalid_json_schema", param="text.format.schema", message="private")
    with pytest.raises(ReviewUnavailable, match="^review_transport_failed$") as caught:
        asyncio.run(_consume_review_stream(events(), model="synthetic", max_output_tokens=100,
            max_output_bytes=1000, max_terminal_bytes=2000, secrets=()))
    assert caught.value.failure.model_dump(exclude_none=True) == dict(kind="provider", provider_type="error",
        provider_code="invalid_json_schema", provider_param="text.format.schema", detail="other")


def test_safe_failure_rejects_extra_fields_and_invalid_statuses():
    mod = failures()
    for value in ({"kind": "http", "http_status": True}, {"kind": "http", "http_status": 600},
                  {"kind": "http", "message": "private"}, {"kind": "private"}):
        assert mod.failure_dict(value) is None
    forged = mod.ReviewFailure(kind="http").model_copy(update={"http_status": "private"})
    assert mod.failure_dict(forged) is None


def test_claude_cleanup_preserves_underlying_typed_failure_and_cancellation(monkeypatch):
    import openai
    from src.auth_drivers import article_review_claude as adapter
    reply = httpx.Response(400, request=httpx.Request("POST", "https://synthetic.invalid"))
    error = openai.BadRequestError("private", response=reply, body={"code": "invalid_json_schema"})
    def reject_runtime():
        raise error
    async def cleanup(**kwargs):
        return ("child",)
    monkeypatch.setattr(adapter.runtime, "require_review_controls", lambda controls: None)
    monkeypatch.setattr(adapter.facade, "require_reviewed_claude_agent_runtime", reject_runtime)
    monkeypatch.setattr(adapter, "_cleanup_owned", cleanup)
    def run():
        return asyncio.run(adapter._multimodal_output(binding=SimpleNamespace(), timeout_s=1,
            max_output_bytes=1000, admission=lambda: ({}, {}), transport=lambda: None, test_only=True))
    with pytest.raises(ReviewUnavailable, match="^review_cleanup_failed$") as caught:
        run()
    assert caught.value.failure.model_dump(exclude_none=True) == dict(kind="http", http_status=400,
        provider_code="invalid_json_schema", cleanup_failed=True, cleanup_steps=("child",))
    error = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        run()


def test_formal_local_admission_failure_is_visible_in_execution_reader(batch_case, monkeypatch):
    from tests.test_sa_article_review_executor import setup
    from src.sa.article_review_reader import read_review
    executor, fake, bid = setup(batch_case)
    original = executor._check
    def denied(*args, **kwargs):
        raise ReviewUnavailable("review_controls_unsupported")
    monkeypatch.setattr(executor, "_check", denied)
    state = asyncio.run(executor.run(bid))
    assert state["state"] == "deferred" and not fake.calls
    assert state["failure"] == {"kind": "local_admission"}
    page = read_review(batch_case[1].db_path, batch_id=bid, assets=batch_case[1].assets)
    assert page["execution"]["failure"] == state["failure"]
    monkeypatch.setattr(executor, "_check", original)
    ready = executor.resume(bid, request_id="resume-admission")
    assert ready.get("failure") is None
    completed = asyncio.run(executor.run(bid))
    assert completed["state"] == "completed" and completed.get("failure") is None


def test_successful_apply_recovery_clears_current_failure_without_redispatch(batch_case, monkeypatch):
    from tests.test_sa_article_review_executor import setup
    from src.sa import article_relationship_owner as owner
    from src.sa.article_review_reader import read_review
    executor, fake, bid = setup(batch_case)
    original = owner._prepare_review

    def cancel_before_write(*args, **kwargs):
        prepared = original(*args, **kwargs)
        executor.cancel(bid, request_id="cancel-before-owner-write")
        return prepared

    monkeypatch.setattr(owner, "_prepare_review", cancel_before_write)
    stopped = asyncio.run(executor.run(bid))
    assert stopped["state"] == "cancelled" and len(fake.calls) == 4
    keys = [key for key in stopped["steps"] if key.startswith("comparison:")]
    assert keys and all(stopped["steps"][key].get("failure") for key in keys)
    monkeypatch.setattr(owner, "_prepare_review", original)
    executor.resume(bid, request_id="resume-owner-write")
    completed = asyncio.run(executor.run(bid))
    assert completed["state"] == "completed" and len(fake.calls) == 4
    assert all(completed["steps"][key]["state"] == "applied" for key in keys)
    assert all(completed["steps"][key].get("failure") is None for key in keys)
    page = read_review(batch_case[1].db_path, batch_id=bid, assets=batch_case[1].assets)
    assert page["rows"] and all(row["failure"] is None for row in page["rows"])
