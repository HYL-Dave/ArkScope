"""The same real adapter boundaries receive byte-identical synthetic requests."""

import asyncio
import base64
import importlib
import json

import pytest

from src.sa import article_review_route as routing
from src.sa.article_review_transport import run_review_transport
from tests.sa_review_delivery_fixtures import canonical_result, delivery_result
from tests.test_sa_article_review_route import ceiling, private_config
from tests.test_sa_article_review_trial_entry import (
    build_stage, execute, fake_openai, runner, setup_trial,
)


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        default=lambda b: {"bytes_base64": base64.b64encode(b).decode("ascii")}).encode()


@pytest.mark.parametrize("row_index", (0, 2, 4, 6), ids=("openai", "anthropic", "chatgpt", "claude"))
def test_four_channel_trial_and_product_request_bytes_match(tmp_path, monkeypatch, row_index):
    _, _, auth, ledger, contexts, _ = setup_trial(tmp_path)
    row = auth.rows[row_index]
    pair = row.receipt.pairing
    ctx = contexts[row.id]
    ctx["route_store"].set(routing.TASK, pair.provider, pair.model, pair.effort)
    # This is a synthetic product receipt for fake-client parity, never a grant
    # loaded by the real application or an assertion of provider capability.
    ctx["admission_records"] = (row.receipt.model_copy(update={"status": "live_passed"}).model_dump(mode="json"),)
    normal = routing.resolve_review_route(**ctx)
    req = build_stage(normal, {"stage": "dossier"}, {})
    captures = {"normal": [], "trial": []}
    current = ["normal"]
    module = importlib.import_module("src.auth_drivers.article_review_" + {
        "openai_api": "openai_api", "anthropic_api": "anthropic_api", "chatgpt": "chatgpt", "claude": "claude",
    }[pair.adapter])
    original_wire, original_controls = module.review_wire_payload, module.review_transport_controls

    def wire(route, **kwargs):
        value = original_wire(route, **kwargs)
        captures[current[0]].append(("wire", encoded(value)))
        captures[current[0]].append(("request_sha256", routing.review_payload_preflight(
            route, request=kwargs["request"])["request_sha256"].encode()))
        return value

    def controls(route, **kwargs):
        value = original_controls(route, **kwargs)
        captures[current[0]].append(("controls", encoded(value)))
        return value

    monkeypatch.setattr(module, "review_wire_payload", wire)
    monkeypatch.setattr(module, "review_transport_controls", controls)
    raw = canonical_result(req)
    if pair.adapter == "openai_api":
        def transport():
            return fake_openai(pair.model)[0]
    elif pair.adapter == "anthropic_api":
        from tests.test_sa_article_review_anthropic_api import FakeClient, response
        def transport():
            return module.AnthropicReviewTransport(client=FakeClient(response(raw, pair.model, request=req)))
    else:
        from src.auth_drivers import subscription_structured_output as facade
        async def fake_subscription(**kwargs):
            route, actual_wire, actual_controls = kwargs["admission"]()
            assert actual_wire["system"] == kwargs["system"]
            assert actual_controls["model"] == kwargs["model"]
            return dict(value=delivery_result(raw, req), observed_model=pair.model, status="completed", refusal=False,
                provider_request_id="synthetic-subscription-request",
                usage=dict(input_tokens=123, output_tokens=45, image_tokens=None,
                           cost_usd=.001 if pair.adapter == "claude" else None))
        if pair.adapter == "chatgpt":
            monkeypatch.setattr(module, "run_subscription_multimodal_output_async", fake_subscription)
        else:
            # Prepared-only product mapping, as in the pre-existing Claude
            # parity fixtures. This is not evidence of product live admission.
            monkeypatch.setattr(module.runtime, "REVIEW_SUPPORTED_PARAMETERS",
                                frozenset({"effort", "max_output_tokens", "max_budget_usd"}))
            monkeypatch.setattr(facade, "run_subscription_multimodal_output_async", fake_subscription)
        def transport():
            return (module.ChatGPTReviewTransport() if pair.adapter == "chatgpt" else module.ClaudeReviewTransport())

    bound = {**ceiling(normal, req), "max_budget_usd": row.receipt.limits.max_budget_usd}
    result = asyncio.run(run_review_transport(route=normal, request=req, ceiling=bound, transport=transport()))
    assert result.raw_value == raw
    current[0] = "trial"
    with runner(ledger, contexts, row=row.id) as run:
        evidence = execute(run, transport=transport(), row=row.id)
        assert evidence is not None and evidence.value == raw
    assert captures["normal"] and captures["normal"] == captures["trial"]
    assert {kind for kind, _ in captures["trial"]} == {"wire", "controls", "request_sha256"}
    persisted = (ledger.root / "state.json").read_text()
    assert "synthetic-key" not in persisted and "synthetic-oauth" not in persisted


def test_claude_trial_uses_typed_control_admission_without_opening_product_gate(tmp_path, monkeypatch):
    from src.auth_drivers import article_review_claude as module, claude_agent_sdk_runtime as runtime
    from tests.test_sa_article_review_claude import Tokens, Fake, reply
    _, _, auth, ledger, contexts, _ = setup_trial(tmp_path)
    row = auth.rows[6]
    ctx = contexts[row.id]
    ctx["token_store"] = Tokens()
    from types import SimpleNamespace
    from pathlib import Path
    monkeypatch.setattr(module.facade, "require_reviewed_claude_agent_runtime",
                        lambda: SimpleNamespace(cli_path=Path("/synthetic/claude")))
    messages = reply(model=row.receipt.pairing.model)
    messages[-1].total_cost_usd = .001
    fake = Fake(messages)
    monkeypatch.setattr(module, "_claude_query", fake.query)
    async def reap(*args, **kwargs):
        pass
    monkeypatch.setattr(module.facade, "_reap_owned_child", reap)
    with runner(ledger, contexts, row=row.id) as run:
        evidence = execute(run, transport=module.ClaudeReviewTransport(transport=fake), row=row.id)
        assert evidence is not None
    assert len(fake.calls) == 1
    assert fake.calls[0]["options"].max_budget_usd == .2
    assert fake.calls[0]["options"].env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] == "8192"
    with pytest.raises(routing.ReviewUnavailable, match="review_controls_unsupported"):
        runtime.require_review_controls(dict(model=row.receipt.pairing.model, effort="high",
                                            max_output_tokens=8192, max_budget_usd=.2))
