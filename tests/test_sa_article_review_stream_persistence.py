"""Stream observations survive final local gates, without becoming answer data."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from src.sa.article_review_failures import StreamNote, failure_dict
from src.sa.article_review_route import ReviewUnavailable, ReviewUsage, resolve_review_route
from src.sa.article_review_transport import ModelResult, run_review_transport
from tests.test_sa_article_review_route import CHANNELS, ceiling, context, request


def test_shared_final_byte_guard_retains_safe_notes(tmp_path):
    route = resolve_review_route(**context(tmp_path, CHANNELS[0]))
    req = request(route=route)
    async def send(**kwargs):
        result = ModelResult(schema_version=1, raw_json="{}",
            usage=ReviewUsage(input_tokens=None, output_tokens=None, image_tokens=None, cost_usd=None),
            provider_request_id=None, refusal=False, status="completed",
            provenance=route.provenance, stream_notes=(StreamNote(type="notice", count=2),))
        # An unchecked copy must still hit the shared final guard, not construction.
        return result.model_copy(update={"raw_json": json.dumps(
            {"x": "x" * req["bounds"]["max_serialized_bytes"]})})
    with pytest.raises(ReviewUnavailable) as caught:
        asyncio.run(run_review_transport(route=route, request=req, ceiling=ceiling(route, req),
            transport=SimpleNamespace(run=send), test_only=True))
    failure = failure_dict(caught.value.failure)
    assert failure["detail"] == "transport_bytes"
    assert failure["stream_notes"] == [dict(type="notice", count=2)]


def test_trial_formal_validation_failure_retains_notes(tmp_path, monkeypatch):
    from tests.test_sa_article_review_trial_probe_flow import configured, selected, fake_boundary, execute, runner
    from tools.dev.sa_review_trial import controller
    auth, ledger, contexts, prepared = configured(tmp_path)
    row = selected(auth, "openai_api")
    inputs = prepared[row.id]
    fake_boundary(monkeypatch, ledger, auth, row, inputs, a_outcome="validation")
    transport = controller._transport("openai_api")
    original = transport.run
    async def send(self, **kwargs):
        result = await original(self, **kwargs)
        return result.model_copy(update={"stream_notes": (StreamNote(type="notice", count=2),)})
    monkeypatch.setattr(transport, "run", send)
    with runner(ledger, contexts, row=row.id) as run:
        assert execute(run, row, "A", inputs) is None
    attempt = ledger.read()["grants"][auth.id]["attempts"][row.id + "/A"]
    assert attempt["status"] == "failed"
    assert attempt["failure"]["stream_notes"] == [dict(type="notice", count=2)]
