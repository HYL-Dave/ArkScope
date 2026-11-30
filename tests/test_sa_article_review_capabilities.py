"""Product-owned capability commands, using private synthetic stores only."""

import asyncio
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import importlib
import json
import multiprocessing
import os
import pickle
import threading
from types import SimpleNamespace

import pytest

from src.sa import article_review_route as routing
from src.sa.article_review_assets import ReviewAssets, resolve_review_root
from src.sa.article_review_transport import ModelResult
from src.sa.article_review_transport_journal import read_private_attempts
from tests.test_sa_article_review_route import CHANNELS, TASK, context, private_config
from tests.test_sa_article_review_claude import Tokens
from tests.test_sa_article_review_dossiers import raw_result
from tests.test_sa_article_review_decisions import result as comparison_result


NOW = datetime(2026, 11, 15, tzinfo=timezone.utc)


def api():
    return importlib.import_module("src.sa.article_review_capabilities")


class Governor:
    supports_transport_retries = False

    def __init__(self):
        self.active = self.entries = 0

    def lease(self, **kwargs):
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def leased():
            self.active += 1
            self.entries += 1
            try:
                yield dict(effective_capacity=1)
            finally:
                self.active -= 1
        return leased()

    def succeeded(self):
        return dict(capacity=1)


class Peer:
    def __init__(self, fault=None):
        self.calls = []
        self.fault = fault
        self.entered = self.release = None

    def bind(self, owner, preview):
        from src.sa.article_review_probe import SyntheticProbe

        record = owner._load_preview(preview["preview_id"], "desktop")
        self.probe = SyntheticProbe.restore(json.loads(owner.assets.read_blob(record["probe_sha256"])))
        self.assets, self.owner = owner.assets, owner

    def answer(self, route, request):
        from src.sa.article_review_probe import validate_probe_result

        if request["stage"] == "dossier":
            raw = raw_result(request, self.probe.article, self.probe.images)
            raw["named_subjects"] = [dict(id="s1", name="Zevora")]
            claim = raw["claims"][0]
            claim["text"] = f"Zevora shipped {self.probe.expected_value:,} units."
            claim["evidence"] = [e for e in claim["evidence"] if e["kind"] == "image"]
            if self.fault == "wrong_value":
                claim["text"] = f"Zevora shipped {self.probe.expected_value + 1:,} units."
            elif self.fault == "missing_value":
                claim["text"] = "Zevora shipped units."
            elif self.fault == "negated":
                claim["text"] = f"Zevora did not ship {self.probe.expected_value:,} units."
            elif self.fault == "contradiction":
                raw["claims"].append(dict(claim, id="c2", text="Zevora shipped 9 units."))
            elif self.fault == "no_image":
                claim["evidence"] = raw_result(request, self.probe.article, self.probe.images)["claims"][0]["evidence"][:1]
            elif self.fault == "detached_number":
                claim["text"] = f"Zevora shipped units. Another company reported {self.probe.expected_value:,}."
            elif self.fault == "chinese":
                claim["text"] = f"Zevora \u51fa\u8ca8 {self.probe.expected_value:,} \u55ae\u4f4d\u3002"
            elif self.fault == "chinese_compact":
                claim["text"] = f"Zevora\u51fa\u8ca8{self.probe.expected_value}\u55ae\u4f4d\u3002"
            elif self.fault == "chinese_negated":
                claim["text"] = f"Zevora \u672a\u51fa\u8ca8 {self.probe.expected_value:,} \u55ae\u4f4d\u3002"
            elif self.fault == "schema_a":
                raw["coverage"]["paragraph_ids"] = ["not-in-source"]
        else:
            raw = comparison_result(self.probe.packet, (self.dossier,))
            raw["relations"][0]["relationship"] = "background"
            if self.fault == "schema_b":
                raw["relations"][0]["subject_claim_ids"] = ["not-in-source"]
        result = ModelResult(schema_version=1, raw_json=json.dumps(raw),
            visible_output=json.dumps(raw),
            usage=dict(input_tokens=100, output_tokens=40, image_tokens=None, cost_usd=None),
            provider_request_id="synthetic", refusal=False, status="completed", provenance=route.provenance)
        if request["stage"] == "dossier":
            try:
                self.dossier = validate_probe_result(self.probe, route, result, stage="dossier")
            except ValueError:
                pass
        return result

    async def run(self, *, route, request):
        assert self.governor.active == 1
        route._dispatch_admission.check(route, request)
        controls = routing.review_transport_controls(route, request=request,
            supported_parameters=frozenset({"effort"}))
        from src.sa.article_review_budget import effective_output_cap
        assert controls == dict(model=route.provenance.model, effort=route.provenance.effort,
                                max_output_tokens=effective_output_cap(route))
        self.calls.append((route, deepcopy(request)))
        if self.entered is not None:
            self.entered.set()
            await self.release.wait()
        if self.fault == "transport":
            raise RuntimeError("raw-provider-output-must-stay-private")
        if self.fault == "cancel":
            raise asyncio.CancelledError()
        if self.fault == "timeout":
            raise TimeoutError()
        if self.fault in {"refused", "incomplete"}:
            return ModelResult(schema_version=1, raw_json=None,
                usage=dict(input_tokens=None, output_tokens=None, image_tokens=None, cost_usd=None),
                provider_request_id=None, refusal=self.fault == "refused", status=self.fault,
                provenance=route.provenance)
        return self.answer(route, request)


def setup(tmp_path, *, fault=None, channel=3, effort="high", model=None):
    mod = api()
    ctx = context(tmp_path, CHANNELS[channel])
    model = model or ("claude-fable-5-2" if channel == 3 else "gpt-6-luna")
    provider = "anthropic" if channel == 3 else "openai"
    ctx["route_store"].set(TASK, provider, model, effort)
    ctx["admission_records"][0]["pairing"].update(model=model, effort=effort)
    if channel == 3:
        ctx["token_store"] = Tokens()
    pair = routing.resolve_review_route(**ctx).provenance
    assets = ReviewAssets(resolve_review_root(profile_id="synthetic", override=tmp_path / "capabilities"), "synthetic")
    peer, governor = Peer(fault), Governor()
    peer.governor = governor
    clock = SimpleNamespace(now=NOW)
    def loader():
        records = owner.records(pair)
        return routing.resolve_review_route(**{**ctx, "admission_records": records})
    def govern(preview_id, route):
        assert len(preview_id) == 64 and route.provenance == pair
        return governor
    owner = mod.CapabilityOwner(assets=assets, route_loader=loader, transport=peer,
        governor_factory=govern, clock=lambda: clock.now)
    return SimpleNamespace(owner=owner, peer=peer, pair=pair, ctx=ctx, clock=clock,
        governor=governor, loader=loader, govern=govern)


def preview(case, request_id="preview-1"):
    value = case.owner.preview(actor="desktop", request_id=request_id)
    case.peer.bind(case.owner, value)
    return value


async def finish(case, value, request_id="start-1"):
    started = await case.owner.start(actor="desktop", request_id=request_id, preview_id=value["preview_id"])
    await case.owner.close()
    return started, case.owner.status(value["preview_id"], actor="desktop")


def test_batch_consent_is_for_one_exact_request_and_expires_without_probe_evidence(tmp_path):
    from tests.test_sa_article_review_route import request, ceiling
    from src.sa.article_review_product_transport import batch_request_scope

    case = setup(tmp_path, model="claude-opus-5-5")
    route = case.loader()
    first = request("dossier", route=route)
    other = request("comparison", route=route)
    def admitted(value):
        return routing.admit_review_payload(route, request=value, ceiling=ceiling(route, value))
    first, other = admitted(first), admitted(other)
    with batch_request_scope(route, first) as unconfirmed:
        with pytest.raises(routing.ReviewUnavailable, match="^review_live_admission_required$"):
            routing.review_wire_payload(unconfirmed, request=first)
    with batch_request_scope(route, first, allow_unchecked_model=True) as approved:
        assert routing.review_wire_payload(approved, request=first)["stage"] == "dossier"
        with pytest.raises(routing.ReviewUnavailable, match="^review_live_admission_required$"):
            routing.review_wire_payload(approved, request=other)
        with pytest.raises(routing.ReviewUnavailable, match="^review_live_admission_required$"):
            routing.review_wire_payload(route, request=first)
    with pytest.raises(routing.ReviewUnavailable, match="^review_live_admission_required$"):
        routing.review_wire_payload(approved, request=first)
    assert case.owner.current_status()["status"] == "not_checked"
    assert not case.peer.calls


def test_fixture_preview_status_never_dispatch_and_do_not_leak_authority(tmp_path):
    case = setup(tmp_path)
    assert not case.owner.assets.root.exists()
    records = case.owner.records(case.pair)
    assert len(records) == 1 and records[0]["status"] == "probe_available"
    assert records[0]["pairing"]["sdk_version"] == case.pair.sdk_version
    assert not case.owner.assets.root.exists()
    value = preview(case)
    assert value["initial_calls"] == 2 and value["max_calls"] == 6
    assert value["requires_unknown_cost_confirmation"] is True
    assert value["cost_usd"] is None
    assert "max_output_tokens" not in value and "max_input_tokens" not in value
    assert value["status"] == "preview" and value["model"] == "claude-fable-5-2"
    assert case.owner.preview(actor="desktop", request_id="preview-1") == value
    assert case.owner.status(value["preview_id"], actor="desktop") == value
    serialized = json.dumps(value)
    assert all(secret not in serialized for secret in (
        "synthetic-claude-token", "local:1", "pairing", "receipt_id", str(tmp_path), "raw_json"))
    assert not case.peer.calls and not case.governor.entries
    with pytest.raises(routing.ReviewUnavailable, match="review_live_admission_required"):
        route = case.loader()
        from src.sa.article_review_probe import build_probe_request
        request = build_probe_request(case.peer.probe, route, assets=case.owner.assets, stage="dossier")
        routing.review_wire_payload(route, request=request)


@pytest.mark.parametrize("text", [
    "Zevora shipped {V} units; no time period is stated in the chart.",
    "Zevora's units shipped were {V} (period not specified).",
    "As of 2026-11-15, Zevora reported {V} units shipped.",
    "Zevora shipped {V} units in 2026.",
    "Zevora \u51fa\u8ca8 {V} \u55ae\u4f4d\uff0c\u5716\u4e2d\u672a\u6a19\u793a\u671f\u9593\u3002",
    "Zevora shipped {V} units; the figure could be cumulative.",
])
def test_pixel_rubric_accepts_exact_number_with_context(tmp_path, text):
    from src.sa.article_review_probe import build_probe_request, _require_pixels
    case = setup(tmp_path)
    preview(case)
    route = case.loader()
    request = build_probe_request(case.peer.probe, route, assets=case.owner.assets, stage="dossier")
    case.peer.answer(route, request)
    dossier = case.peer.dossier
    for number in (str(case.peer.probe.expected_value), f"{case.peer.probe.expected_value:,}"):
        claim = dossier.claims[0].model_copy(update={"text": text.format(V=number), "subject_ids": ()})
        subject = dossier.named_subjects[0].model_copy(update={"name": "Zevora Inc."})
        extra = claim.model_copy(update={"id": "extra", "text": "The period is not stated."})
        _require_pixels(case.peer.probe, dossier.model_copy(update={
            "claims": (claim, extra), "named_subjects": (subject,)}))


@pytest.mark.parametrize("template", ["{V}0", "1{V}", "{V}.5", "No number was read."])
def test_pixel_rubric_rejects_missing_or_partial_number(tmp_path, template):
    from src.sa.article_review_probe import build_probe_request, _require_pixels
    case = setup(tmp_path)
    preview(case)
    route = case.loader()
    request = build_probe_request(case.peer.probe, route, assets=case.owner.assets, stage="dossier")
    case.peer.answer(route, request)
    claim = case.peer.dossier.claims[0].model_copy(update={"text": template.format(V=case.peer.probe.expected_value)})
    with pytest.raises(routing.ReviewUnavailable, match="review_probe_pixels_failed"):
        _require_pixels(case.peer.probe, case.peer.dossier.model_copy(update={"claims": (claim,)}))


@pytest.mark.parametrize("fault,stage,calls", [("schema_a", "dossier", 3), ("schema_b", "comparison", 4)])
def test_capability_uses_ordinary_completion_policy_and_reports_failed_attempt(tmp_path, fault, stage, calls):
    case = setup(tmp_path, fault=fault)
    value = preview(case)
    _, status = asyncio.run(finish(case, value))
    assert len(case.peer.calls) == calls
    assert status["initial_calls"] == 2 and status["max_calls"] == 6
    assert status["failure_stage"] == stage and status["failure_attempt"] == 3
    assert status["reason_code"] == "review_probe_schema_failed"


@pytest.mark.parametrize("channel,effort,model", [(3, "low", "claude-sonnet-5-5"),
    (3, "max", "claude-haiku-5-5"), (2, "low", None), (2, "xhigh", None),
    (2, "high", "gpt-6.2-astra"), (2, "low", "gpt-6.2-sol")])
def test_supported_subscription_efforts_can_complete_checks(tmp_path, channel, effort, model):
    case = setup(tmp_path, channel=channel, effort=effort, model=model)
    assert case.owner.current_status()["status"] == "not_checked"
    value = preview(case)
    _, status = asyncio.run(finish(case, value))
    assert status["status"] == "passed", status
    selected = case.owner.current_status()
    assert selected["status"] == "passed" and selected["effort"] == effort
    assert selected["sdk_version"] == case.pair.sdk_version
    assert selected["checked_at"] == NOW.isoformat()
    assert case.loader().live_admitted


def test_both_stages_repair_twice_with_durable_requests_and_six_calls(tmp_path):
    from src.sa.article_review_completion import check_request
    case = setup(tmp_path)
    value = preview(case)
    original = case.peer.run
    async def run(*, route, request):
        key = f"{request['stage']}-{request['completion']['round']}"
        retained = case.owner._read_record(f"attempt-{value['preview_id']}-{key}")
        saved = json.loads(case.owner.assets.read_blob(retained["request_blob"]))
        assert saved["completion"] == request["completion"]
        assert check_request(request).round == request["completion"]["round"]
        case.peer.fault = ("schema_a" if request["stage"] == "dossier" else "schema_b") if request["completion"]["round"] < 2 else None
        return await original(route=route, request=request)
    case.owner.transport = SimpleNamespace(run=run)
    _, status = asyncio.run(finish(case, value))
    assert status["status"] == "passed", status
    assert len(case.peer.calls) == status["dispatched_calls"] == 6
    assert status["usage"]["input_tokens"] == 600
    assert [(r["stage"], r["completion"]["round"]) for _, r in case.peer.calls] == [
        (stage, n) for stage in ("dossier", "comparison") for n in range(3)]
    assert case.owner.records(case.pair)[0]["status"] == "live_passed"


@pytest.mark.parametrize("change", [dict(adapter="chatgpt", provider="openai"),
    dict(adapter_version="12"), dict(sdk_version="0.2.180"), dict(effort="not-an-effort")])
def test_unsupported_pair_has_no_probe_declaration(tmp_path, change):
    case = setup(tmp_path)
    assert case.owner.records(case.pair.model_copy(update=change)) == ()


@pytest.mark.parametrize("channel", [0, 1])
def test_closed_combination_explains_unavailability_without_offering_a_probe(tmp_path, channel):
    case = setup(tmp_path)
    ctx = context(tmp_path / "closed", CHANNELS[channel])
    case.owner.route_loader = lambda: routing.resolve_review_route(
        **{**ctx, "admission_records": case.owner.records, "allow_env": False})
    assert case.owner.current_status() == dict(status="unavailable", reason_code="review_combination_not_open")
    with pytest.raises(routing.ReviewUnavailable, match="^review_combination_not_open$"):
        preview(case)
    assert not case.peer.calls


def test_subscription_model_without_reviewed_cli_output_limit_explains_why(tmp_path, monkeypatch):
    from src.auth_drivers.claude_agent_sdk_runtime import _REVIEW_CLI_OUTPUT_CAPS
    case = setup(tmp_path)
    monkeypatch.delitem(_REVIEW_CLI_OUTPUT_CAPS, "claude-sonnet-5-5")
    case.ctx["route_store"].set(TASK, "anthropic", "claude-sonnet-5-5", "high")
    case.owner.route_loader = lambda: routing.resolve_review_route(
        **{**case.ctx, "admission_records": case.owner.records, "allow_env": False})
    assert case.owner.current_status()["reason_code"] == "review_subscription_output_limit_unknown"
    with pytest.raises(routing.ReviewUnavailable, match="review_subscription_output_limit_unknown"):
        preview(case)
    assert not case.peer.calls


def test_ordinary_payload_limits_are_not_the_small_probe_allowance(tmp_path):
    import hashlib
    import io
    from PIL import Image
    from src.sa.article_review_probe import build_probe_request

    case = setup(tmp_path)
    preview(case)
    route = case.loader()
    generation = routing.review_generation(route, stage="dossier", max_output_tokens=128000)
    assert generation["parameters"]["max_output_tokens"] == 128000
    request = build_probe_request(case.peer.probe, route, assets=case.owner.assets, stage="dossier")
    request.pop("completion")
    payload = json.loads(request["content"][0]["text"])
    source = payload["article"]
    source["body"] += "x" * 5_000_000
    source["body_sha256"] = hashlib.sha256(source["body"].encode()).hexdigest()
    request["content"][0]["text"] = json.dumps(payload)
    pixels = bytes(i % 251 for i in range(600 * 600 * 4))
    output = io.BytesIO()
    Image.frombytes("RGBA", (600, 600), pixels).save(output, format="PNG", compress_level=0)
    next(block for block in request["content"] if block["type"] == "image")["data"] = output.getvalue()
    measured = routing.review_payload_preflight(route, request=request)
    assert measured["context_bytes"] > 5_000_000
    assert measured["image_bytes"] > 1_000_000
    # The ordinary byte ceiling still rejects an oversized complete request.
    smaller = route.model_copy(update={"receipt": route.receipt.model_copy(update={
        "limits": route.receipt.limits.model_copy(update={"max_context_bytes": measured["context_bytes"] - 1})})})
    with pytest.raises(routing.ReviewUnavailable, match="review_payload_limit"):
        routing.review_payload_preflight(smaller, request=request)


def test_two_schema_and_grounded_pixel_success_persists_private_receipt_and_attempts(tmp_path):
    case = setup(tmp_path)
    value = preview(case)
    started, status = asyncio.run(finish(case, value))
    assert started["status"] == "running" and status["status"] == "passed"
    assert [r["stage"] for _, r in case.peer.calls] == ["dossier", "comparison"]
    assert status["completed_stages"] == 2 and status["dispatched_calls"] == 2
    assert case.governor.entries == 2
    first = case.peer.calls[0][1]
    content = " ".join(b["text"] for b in first["content"] if b["type"] == "text")
    assert str(case.peer.probe.expected_value) not in content
    assert f"{case.peer.probe.expected_value:,}" not in content
    assert "Zevora" not in content
    assert first["tools"] == [] and first["completion"]["round"] == 0
    assert first["completion"]["max_repairs"] == 2
    receipt, = case.owner.records(case.pair)
    assert receipt["status"] == "live_passed"
    assert receipt["pairing"] == case.pair.model_dump(mode="json")
    assert {p["stage"] for p in receipt["schema_probes"]} == {"dossier", "comparison"}
    assert receipt["observed_usage"]["input_tokens"] == 200
    assert receipt["observed_usage"]["cost_usd"] is None
    terminal = case.owner._read_record("terminal-" + value["preview_id"])
    for head in terminal["attempt_heads"]:
        rows = list(read_private_attempts(case.owner.assets, head))
        assert any(r["event"]["kind"] == "raw_chunk" for r in rows)
        assert any(r["event"]["kind"] == "attempt_end" for r in rows)
    public = json.dumps(status)
    assert "Zevora" not in public and "raw_json" not in public
    for route, request in case.peer.calls:
        with pytest.raises(routing.ReviewUnavailable):
            route._dispatch_admission.check(route, request)
        with pytest.raises(TypeError):
            pickle.dumps(route._dispatch_admission)


@pytest.mark.parametrize("fault", ["wrong_value", "missing_value", "transport", "cancel"])
def test_failure_never_creates_live_receipt_or_resends(tmp_path, fault):
    case = setup(tmp_path, fault=fault)
    value = preview(case)
    _, status = asyncio.run(finish(case, value))
    assert status["status"] in {"failed", "unknown"}
    assert len(case.peer.calls) == 1
    assert case.owner.records(case.pair)[0]["status"] == "probe_available"
    assert "raw-provider" not in json.dumps(status)
    assert status["reason_code"]


def test_restart_and_concurrent_start_do_not_repeat_spend(tmp_path):
    case = setup(tmp_path)
    value = preview(case)

    async def run():
        case.peer.entered, case.peer.release = asyncio.Event(), asyncio.Event()
        first = await case.owner.start(actor="desktop", request_id="start-1", preview_id=value["preview_id"])
        assert first["status"] == "running"
        await asyncio.wait_for(case.peer.entered.wait(), 5)
        other = api().CapabilityOwner(assets=ReviewAssets(case.owner.assets.root, "synthetic"),
            route_loader=case.loader, transport=case.peer, governor_factory=case.govern, clock=lambda: NOW)
        assert other.status(value["preview_id"], actor="desktop")["status"] == "unknown"
        replay = await other.start(actor="desktop", request_id="start-1", preview_id=value["preview_id"])
        assert replay["status"] == "unknown"
        await other.start(actor="desktop", request_id="different-command", preview_id=value["preview_id"])
        assert len(case.peer.calls) == 1
        case.peer.release.set()
        await case.owner.close()
        await other.close()
        assert other.records(case.pair)[0]["status"] == "live_passed"
    asyncio.run(run())
    assert len(case.peer.calls) == 2


def test_owner_isolation_expiration_and_changed_credential_fail_before_dispatch(tmp_path):
    case = setup(tmp_path)
    value = preview(case)
    with pytest.raises(routing.ReviewUnavailable, match="review_probe_not_found"):
        case.owner.status(value["preview_id"], actor="other")
    with pytest.raises(routing.ReviewUnavailable):
        asyncio.run(case.owner.start(actor="other", request_id="start-1", preview_id=value["preview_id"]))
    case.clock.now += timedelta(days=1)
    with pytest.raises(routing.ReviewUnavailable, match="review_probe_expired"):
        asyncio.run(case.owner.start(actor="desktop", request_id="start-1", preview_id=value["preview_id"]))
    case.clock.now = NOW
    case.ctx["token_store"].record = replace(case.ctx["token_store"].record, metadata={"account_id": "other"})
    with pytest.raises(routing.ReviewUnavailable):
        asyncio.run(case.owner.start(actor="desktop", request_id="start-2", preview_id=value["preview_id"]))
    assert not case.peer.calls


def test_sdk_only_upgrade_keeps_actual_evidence_version(tmp_path):
    case = setup(tmp_path)
    value = preview(case)
    asyncio.run(finish(case, value))
    current = case.pair.model_copy(update={"sdk_version": "99.0.0"})
    receipt, = case.owner.records(current)
    assert receipt["status"] == "live_passed"
    assert receipt["pairing"]["sdk_version"] == case.pair.sdk_version
    changed = current.model_copy(update={"auth_revision": "f" * 64})
    assert case.owner.records(changed)[0]["status"] == "probe_available"
    isolated = api().CapabilityOwner(
        assets=ReviewAssets(resolve_review_root(profile_id="other", override=tmp_path / "separate"), "other"),
        route_loader=case.loader, transport=case.peer, governor_factory=case.govern, clock=lambda: NOW)
    assert isolated.records(case.pair)[0]["status"] == "probe_available"
    route = case.loader().model_copy(update={"provenance": current})
    assert route.live_admitted


def test_capture_failure_fails_closed(tmp_path, monkeypatch):
    case = setup(tmp_path)
    value = preview(case)
    from src.sa.article_review_transport_journal import AttemptJournal
    def fail(*args, **kwargs):
        raise OSError("private-volume-full")
    monkeypatch.setattr(AttemptJournal, "append", fail)
    _, status = asyncio.run(finish(case, value))
    assert not case.peer.calls
    assert status["status"] != "live_passed"
    assert case.owner.records(case.pair)[0]["status"] == "probe_available"


def test_enumeration_rejects_unsafe_private_store(tmp_path):
    case = setup(tmp_path)
    preview(case)
    os.chmod(case.owner.assets.root, 0o755)
    with pytest.raises(ValueError):
        case.owner.records(case.pair)


@pytest.mark.parametrize("fault", ["chinese", "chinese_compact", "chinese_negated", "negated",
                                  "contradiction", "no_image", "detached_number"])
def test_only_missing_pixel_number_fails_the_content_check(tmp_path, fault):
    case = setup(tmp_path, fault=fault)
    value = preview(case)
    _, status = asyncio.run(finish(case, value))
    assert status["status"] == "passed", status
    assert case.owner.records(case.pair)[0]["status"] == "live_passed"
    assert len(case.peer.calls) == 2


def test_distinct_processes_cannot_claim_the_same_command(tmp_path):
    case = setup(tmp_path)
    value = preview(case)
    mp = multiprocessing.get_context("fork")
    ready, start = mp.Queue(), mp.Event()

    def contender():
        owner = api().CapabilityOwner(assets=ReviewAssets(case.owner.assets.root, "synthetic"),
            route_loader=case.loader, transport=case.peer, governor_factory=case.govern, clock=lambda: NOW)
        start.wait(10)
        ready.put(owner._claim("desktop", "shared-command", value["preview_id"]))

    children = [mp.Process(target=contender) for _ in range(2)]
    try:
        for child in children:
            child.start()
        start.set()
        assert sorted(ready.get(timeout=15) for _ in children) == [False, True]
        for child in children:
            child.join(15)
            assert child.exitcode == 0
    finally:
        for child in children:
            if child.is_alive():
                child.terminate()
            child.join()
        ready.close()
        ready.join_thread()
    assert case.owner.status(value["preview_id"], "desktop")["status"] == "unknown"
    async def replay():
        status = await case.owner.start(actor="desktop", request_id="shared-command", preview_id=value["preview_id"])
        assert status["status"] == "unknown"
        await case.owner.close()
    asyncio.run(replay())
    assert not case.peer.calls


def test_request_and_controls_cannot_escape_active_probe_admission(tmp_path):
    case = setup(tmp_path)
    value = preview(case)
    original = case.peer.run
    rejections = []

    async def intercept(*, route, request):
        admission = route._dispatch_admission
        changed = deepcopy(request)
        changed["content"][0]["text"] += " unrelated-work"
        with pytest.raises(routing.ReviewUnavailable):
            admission.check(route, changed)
        with pytest.raises(routing.ReviewUnavailable):
            admission.check(route.model_copy(), request)
        with pytest.raises(routing.ReviewUnavailable):
            admission.check_controls(dict(model="claude-fable-5-2", effort="high", max_output_tokens=16384))
        rejections.append(request["stage"])
        return await original(route=route, request=request)
    case.owner.transport = SimpleNamespace(run=intercept)
    _, status = asyncio.run(finish(case, value))
    assert status["status"] == "passed" and rejections == ["dossier", "comparison"]


@pytest.mark.parametrize("change", ["schema", "prompt", "adapter"])
def test_contract_changes_require_new_check_but_do_not_disable_checks(tmp_path, monkeypatch, change):
    case = setup(tmp_path)
    value = preview(case)
    asyncio.run(finish(case, value))
    original = api()._stage
    def stage(name):
        prompt, schema, limit = original(name)
        return (prompt + " revised" if change == "prompt" else prompt,
                {**schema, "description": "changed-schema"} if change == "schema" else schema, limit)
    if change == "adapter":
        monkeypatch.setitem(routing.ADAPTER_VERSIONS, "claude", "14")
        pair = case.pair.model_copy(update={"adapter_version": "14"})
    else:
        monkeypatch.setattr(api(), "_stage", stage)
        pair = case.pair
    receipt, = case.owner.records(pair)
    assert receipt["status"] == "probe_available"


def test_start_request_cannot_be_rebound_to_another_preview(tmp_path):
    case = setup(tmp_path)
    first = preview(case)
    second = case.owner.preview("desktop", "preview-2")
    async def run():
        await case.owner.start("desktop", "start-once", first["preview_id"])
        with pytest.raises(routing.ReviewUnavailable, match="review_probe_command_conflict"):
            await case.owner.start("desktop", "start-once", second["preview_id"])
        await case.owner.close()
    asyncio.run(run())
    assert len(case.peer.calls) == 2


def test_active_credential_changed_after_preview_does_not_dispatch(tmp_path):
    case = setup(tmp_path)
    value = preview(case)
    current = case.loader()
    case.owner.route_loader = lambda: current
    case.ctx["token_store"].record = replace(case.ctx["token_store"].record, metadata={"account_id": "different"})
    with pytest.raises(routing.ReviewUnavailable, match="review_pairing_changed"):
        asyncio.run(case.owner.start("desktop", "start-once", value["preview_id"]))
    assert not case.peer.calls


def test_close_drains_an_inflight_command_claim_without_late_dispatch(tmp_path, monkeypatch):
    case = setup(tmp_path)
    value = preview(case)
    original = case.owner._claim
    release = threading.Event()

    async def run():
        entered = asyncio.Event()
        loop = asyncio.get_running_loop()
        def claim(*args):
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(10)
            return original(*args)
        monkeypatch.setattr(case.owner, "_claim", claim)
        start = asyncio.create_task(case.owner.start("desktop", "claim-at-close", value["preview_id"]))
        await asyncio.wait_for(entered.wait(), 5)
        close = asyncio.create_task(case.owner.close())
        try:
            await asyncio.sleep(0)
            assert not close.done()
        finally:
            release.set()
            await start
            await close
        assert not case.peer.calls
        assert case.owner.status(value["preview_id"], "desktop")["status"] == "unknown"
    asyncio.run(run())


@pytest.mark.parametrize("fault,status,reason", [
    ("refused", "failed", "review_probe_refused"),
    ("incomplete", "failed", "review_probe_incomplete"),
    ("timeout", "unknown", "review_probe_timeout"),
    ("cancel", "unknown", "review_probe_interrupted"),
    ("wrong_value", "failed", "review_probe_pixels_failed"),
    ("schema_a", "failed", "review_probe_schema_failed"),
])
def test_known_failures_keep_safe_categories(tmp_path, fault, status, reason):
    case = setup(tmp_path, fault=fault)
    value = preview(case)
    _, terminal = asyncio.run(finish(case, value))
    assert terminal["status"] == status and terminal["reason_code"] == reason
    assert len(case.peer.calls) == (3 if fault == "schema_a" else 1)


@pytest.mark.parametrize("failure", [
    dict(kind="response_structure", detail="claude_rate_limit_invalid", cleanup_confirmed=True),
    dict(kind="http", http_status=401, cleanup_confirmed=True),
])
def test_probe_retains_safe_failure_cause_and_completed_usage_across_owner_restart(tmp_path, failure):
    from src.sa.article_review_failures import ReviewFailure

    case = setup(tmp_path)
    value = preview(case)
    original = case.peer.run

    async def run(*, route, request):
        result = await original(route=route, request=request)
        if request["stage"] == "comparison":
            raise routing.ReviewUnavailable("review_transport_failed", failure=ReviewFailure(
                **failure, provider_code="private_provider_identifier")) from RuntimeError("PRIVATE-REPLY-CANARY")
        return result

    case.owner.transport = SimpleNamespace(run=run)
    _, terminal = asyncio.run(finish(case, value))
    assert terminal["failure"] == failure
    assert terminal["status"] == "unknown" and terminal["reason_code"] == "review_probe_transport_failed"
    assert terminal["failure_stage"] == "comparison" and terminal["failure_attempt"] == 1
    assert terminal["usage"] == dict(input_tokens=100, output_tokens=40, cost_usd=None)
    other = api().CapabilityOwner(assets=case.owner.assets, route_loader=case.loader,
        transport=case.peer, governor_factory=case.govern, clock=lambda: NOW)
    restored = other.status(value["preview_id"], actor="desktop")
    assert restored == terminal
    assert "PRIVATE-REPLY-CANARY" not in json.dumps(restored)
    assert "private_provider_identifier" not in json.dumps(restored)
    assert len(case.peer.calls) == 2 and other.records(case.pair)[0]["status"] == "probe_available"


def test_terminal_write_failure_keeps_sealed_attempt_references(tmp_path, monkeypatch):
    case = setup(tmp_path)
    value = preview(case)
    original = case.owner._write_record
    def write(name, data):
        if name.startswith("terminal-"):
            raise OSError("synthetic-terminal-failure")
        return original(name, data)
    monkeypatch.setattr(case.owner, "_write_record", write)
    _, status = asyncio.run(finish(case, value))
    assert status["status"] == "unknown"
    assert case.owner.records(case.pair)[0]["status"] == "probe_available"
    for stage in ("dossier", "comparison"):
        archive = case.owner._read_record("archive-" + value["preview_id"] + "-" + stage + "-0")
        assert archive is not None
        rows = list(read_private_attempts(case.owner.assets, archive["head"]))
        assert any(row["event"]["kind"] == "attempt_end" for row in rows)


def test_consumed_command_without_acceptance_never_replays(tmp_path, monkeypatch):
    case = setup(tmp_path)
    value = preview(case)
    original = case.owner._write_locked
    def write(chain, directory, name, data):
        if name.startswith("accepted-"):
            raise OSError("synthetic-acceptance-publication-failure")
        return original(chain, directory, name, data)
    monkeypatch.setattr(case.owner, "_write_locked", write)
    with pytest.raises(ValueError):
        asyncio.run(case.owner.start(actor="desktop", request_id="consume-once", preview_id=value["preview_id"]))
    monkeypatch.setattr(case.owner, "_write_locked", original)
    assert case.owner.status(value["preview_id"], "desktop")["status"] == "unknown"
    async def replay():
        for command in ("consume-once", "different-command"):
            status = await case.owner.start(actor="desktop", request_id=command, preview_id=value["preview_id"])
            assert status["status"] == "unknown"
        await case.owner.close()
    asyncio.run(replay())
    assert not case.peer.calls


def test_probe_uses_product_dispatcher_real_claude_schema_parser_and_controls(tmp_path, monkeypatch):
    from pathlib import Path
    from claude_agent_sdk import RateLimitEvent, RateLimitInfo, ResultMessage
    from src.auth_drivers import article_review_claude as driver
    from src.auth_drivers import subscription_structured_output as facade
    from src.sa.article_review_product_transport import ProductReviewTransport
    from tests.test_sa_article_review_claude import Fake, reply

    case = setup(tmp_path)
    value = preview(case)
    seen = []
    monkeypatch.setattr(facade, "require_reviewed_claude_agent_runtime",
                        lambda: SimpleNamespace(cli_path=Path("/synthetic/claude")))

    class Adapter:
        async def run(self, *, route, request):
            original = route._dispatch_admission
            raw = case.peer.answer(route, request).raw_value
            messages = []
            for message in reply(raw, model=route.provenance.model, request=request):
                if isinstance(message, ResultMessage):
                    messages.append(RateLimitEvent(rate_limit_info=RateLimitInfo(status="allowed_warning",
                        rate_limit_type="seven_day_overage_included", overage_status="rejected"),
                        uuid="synthetic", session_id=message.session_id))
                messages.append(message)
            fake = Fake(messages)
            fake._process = None
            monkeypatch.setattr(driver, "_claude_query", fake.query)
            result = await driver.ClaudeReviewTransport(transport=fake, test_only=True).run(
                route=route, request=request)
            seen.append((route._dispatch_admission is original, fake, request))
            return result

    dispatcher = ProductReviewTransport()
    dispatcher.adapters["claude"] = Adapter()
    case.owner.transport = dispatcher
    _, status = asyncio.run(finish(case, value))
    assert status["status"] == "passed", status
    assert len(seen) == 2
    for same_admission, fake, request in seen:
        assert same_admission and fake.closed == 1 and fake.stream_closed == 1
        assert len(fake.calls) == 1
        options = fake.calls[0]["options"]
        assert options.max_turns is None
        assert options.max_budget_usd is None
        assert options.env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] == "128000"
        assert options.env["CLAUDE_CODE_MAX_RETRIES"] == "0"
        assert options.tools == [] and options.mcp_servers == {} and options.fallback_model is None
        assert request["stage"] in {"dossier", "comparison"}
    assert case.owner.records(case.pair)[0]["status"] == "live_passed"
