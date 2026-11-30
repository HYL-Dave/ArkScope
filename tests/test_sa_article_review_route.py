"""Review routing contracts. All accounts, assets and receipts are synthetic."""

import importlib
from importlib.metadata import version as installed_version
import asyncio
import hashlib
import json
import pickle
from copy import deepcopy
from types import SimpleNamespace

import pytest

from src.agents import config as cfg
from src.model_credentials import CredentialStore
from src.model_route_store import ModelRouteStore
from tests.sa_review_delivery_fixtures import delivery_content, synthetic_request

TASK = "sa_article_classification"


@pytest.fixture(autouse=True)
def private_config(tmp_path, monkeypatch):
    for task in (TASK, "card_translation", "ai_research"):
        for field in ("provider", "model", "effort", "timeout_s"):
            monkeypatch.delenv(f"ARKSCOPE_{task}_{field}".upper(), raising=False)
    cfg.get_agent_config.cache_clear()
    yield
    cfg.get_agent_config.cache_clear()


def api():
    assert importlib.util.find_spec("src.sa.article_review_route"), "missing review admission contract"
    return importlib.import_module("src.sa.article_review_route")


def test_route_does_not_inherit_translation_or_research(tmp_path, monkeypatch):
    from src.api.routes import config_routes as cr
    credentials = CredentialStore(tmp_path / "profile.db")
    routes = ModelRouteStore(credentials.db_path)
    for task in ("card_translation", "ai_research"):
        routes.set(task, "openai", "gpt-6-luna", "high")
    assert TASK in cfg._TASK_ENV, "missing dedicated review route"
    empty = cfg.task_route(TASK, route_store=routes)
    assert empty.model == "" and empty.warning == "model_required"
    assert cr.runtime_config(store=credentials)[TASK]["model"] == ""
    cfg.save_local_override("llm_preferences", TASK + "_provider", "anthropic")
    cfg.save_local_override("llm_preferences", TASK + "_model", "claude-sonnet-5-5")
    cfg.save_local_override("llm_preferences", TASK + "_effort", "high")
    assert cfg.task_route(TASK, route_store=routes).source == "unconfigured"
    assert TASK in cr.import_model_routes(store=credentials)["imported"]
    routes.set(TASK, "openai", "gpt-6-luna", "medium")
    assert cfg.task_route(TASK, route_store=routes).source == "db"
    assert TASK in cr.export_model_routes(store=credentials)["exported"]
    routes.delete(TASK)
    assert cfg.task_route(TASK, route_store=routes).model == ""
    monkeypatch.setenv("ARKSCOPE_SA_ARTICLE_CLASSIFICATION_MODEL", "claude-sonnet-5-5")
    monkeypatch.setenv("ARKSCOPE_SA_ARTICLE_CLASSIFICATION_EFFORT", "high")
    effective = cfg.task_route(TASK, route_store=routes)
    assert (effective.source, effective.model, effective.warning) == ("unconfigured", "", "model_required")
    assert routes.get("ai_research").model == "gpt-6-luna"


def test_missing_review_contract():
    assert callable(api().resolve_review_route)


CHANNELS = [(provider, auth, adapter, package, installed_version(package)) for provider, auth, adapter, package in (
    ("openai", "api_key", "openai_api", "openai"),
    ("anthropic", "api_key", "anthropic_api", "anthropic"),
    ("openai", "chatgpt_oauth", "chatgpt", "openai"),
    ("anthropic", "claude_code_oauth", "claude", "claude-agent-sdk"))]


def unverified_sdk_successor(pair):
    from packaging.version import Version
    from src.auth_drivers.sdk_compatibility import INCOMPATIBLE_VERSIONS, VERIFIED_VERSIONS
    versions = [pair.sdk_version, *VERIFIED_VERSIONS[pair.sdk_package],
                *(value for package, value in INCOMPATIBLE_VERSIONS if package == pair.sdk_package)]
    return f"{max(Version(value).major for value in versions) + 1}.0.0"


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def schemas():
    from src.sa.article_review_dossiers import DossierResult
    from src.sa.article_review_decisions import ComparisonResult
    return {"dossier": DossierResult.model_json_schema(), "comparison": ComparisonResult.model_json_schema()}


def context(tmp_path, channel=CHANNELS[0]):
    provider, auth, adapter, package, version = channel
    store = CredentialStore(tmp_path / "profile.db")
    row = (store.add(provider=provider, alias="synthetic", auth_type=auth,
                     secret="synthetic-key", make_active=True) if auth == "api_key" else
           store.add_oauth_credential(provider=provider, alias="synthetic", auth_mode=auth, make_active=True))
    cid = f"local:{row.id}"
    tokens = SimpleNamespace(load=lambda **kw: SimpleNamespace(
        access_token="synthetic-oauth", metadata={"account_id": "synthetic-account"}, plan_type="pro"))
    routes = ModelRouteStore(store.db_path)
    model = "gpt-6-luna" if provider == "openai" else "claude-sonnet-5-5"
    routes.set(TASK, provider, model, "high")
    revision = (hashlib.sha256(b"synthetic-key").hexdigest() if auth == "api_key" else
                digest([cid, auth, {"account_id": "synthetic-account"}, "pro"]))
    pair = dict(schema_version=1, provider=provider, model=model, effort="high", adapter=adapter,
        adapter_version=api().ADAPTER_VERSIONS[adapter],
        sdk_package=package, sdk_version=version, auth_mode=auth,
        credential_id=cid, credential_policy=auth, auth_version="1", auth_revision=revision)
    receipt = dict(schema_version=1, receipt_id="fixture-receipt", pairing=pair,
        status="fixture_passed", pixel_probe_sha256="1" * 64,
        schema_probes=tuple(dict(stage=stage, schema_sha256=digest(schema), probe_sha256="2" * 64)
                            for stage, schema in schemas().items()),
        limits=dict(max_context_bytes=4_000_000, max_images=40, max_image_bytes=1_000_000,
                    max_pixels_per_image=10000, max_output_bytes=104857600, max_output_tokens=65536),
        observed_usage=dict(input_tokens=20, output_tokens=10, image_tokens=None, cost_usd=None))
    return dict(route_store=routes, credential_store=store, token_store=tokens,
                admission_records=(receipt,))


def request(stage="dossier", n=1, *, route):
    return synthetic_request(stage, n, route=route)


def ceiling(route, req):
    preview = api().review_payload_preflight(route, request=req)
    assert preview["image_cost"] == preview["call_cost"] == "unknown"
    return dict(schema_version=1, approved=True, pair_sha256=preview["pair_sha256"],
        request_sha256=preview["request_sha256"], allow_unknown_cost=True,
        max_context_bytes=preview["context_bytes"], max_images=preview["images"],
        max_image_bytes=preview["image_bytes"], max_output_bytes=preview["output_bytes"],
        max_output_tokens=preview["max_output_tokens"])


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("change", ["missing", "failed", "unknown", "text_only", "model", "auth_mode",
                                    "auth_revision", "adapter_version", "sdk_version", "schema"])
def test_admission_is_per_exact_pairing(tmp_path, channel, change):
    mod = api()
    ctx = context(tmp_path, channel)
    good = mod.resolve_review_route(**ctx)
    assert good.timeout_s == 1800 and good.live_admitted is False
    broken = deepcopy(ctx["admission_records"][0])
    if change == "missing":
        ctx["admission_records"] = ()
    else:
        if change in ("failed", "unknown"):
            broken["status"] = change
        elif change == "text_only":
            broken["pixel_probe_sha256"] = None
        elif change == "schema":
            broken["schema_probes"][0]["schema_sha256"] = "0" * 64
        else:
            broken["pairing"][change] = "wrong-version"
        ctx["admission_records"] = (broken,)
    with pytest.raises(mod.ReviewUnavailable):
        mod.resolve_review_route(**ctx)


@pytest.mark.parametrize("channel", CHANNELS)
def test_pinned_memory_only_binding_and_safe_provenance(tmp_path, channel):
    mod = api()
    ctx = context(tmp_path, channel)
    route = mod.resolve_review_route(**ctx)
    assert route.binding.provider == channel[0]
    assert route.binding.auth_mode == channel[1]
    assert "synthetic-key" not in repr(route) + route.model_dump_json()
    assert "synthetic-oauth" not in repr(route) + route.model_dump_json()
    assert "binding" not in route.model_dump()
    with pytest.raises(TypeError):
        pickle.dumps(route)
    with pytest.raises(ValueError):
        route.task_route.model = "other"
    ctx["admission_records"][0]["limits"]["max_images"] = 0
    assert route.receipt.limits.max_images == 40
    if channel[1] == "api_key":
        ctx["credential_store"].add(provider=channel[0], alias="other", auth_type="api_key",
                                    secret="other-synthetic-key", make_active=True)
        assert route.binding._api_key == "synthetic-key"
        with pytest.raises(mod.ReviewUnavailable):
            mod.resolve_review_route(**ctx)


def test_pool_policy_keeps_selected_api_transport_without_rotation(tmp_path, monkeypatch):
    mod = api()
    ctx = context(tmp_path)
    ctx["credential_store"].delete("local:1")
    monkeypatch.setenv("OPENAI_API_KEYS", "synthetic-key,other-synthetic-key")
    pair = ctx["admission_records"][0]["pairing"]
    pair.update(credential_id="openai:OPENAI_API_KEYS:0", credential_policy="api_key_pool")
    route = mod.resolve_review_route(**ctx)
    assert route.provenance.adapter == "openai_api"
    assert route.provenance.credential_policy == "api_key_pool"
    assert route.binding.auth_mode == "api_key" and route.binding._api_key == "synthetic-key"
    monkeypatch.setenv("OPENAI_API_KEYS", "other-synthetic-key,synthetic-key")
    with pytest.raises(mod.ReviewUnavailable):
        mod.resolve_review_route(**ctx)


def test_product_route_loads_private_evidence_lazily_and_never_uses_env_spare(tmp_path, monkeypatch):
    mod = api()
    ctx = context(tmp_path)
    saved = ctx["admission_records"]
    seen = []
    def evidence(pair):
        seen.append(pair)
        return saved
    ctx.update(admission_records=evidence, allow_env=False)
    route = mod.resolve_review_route(**ctx)
    assert mod.refresh_review_route(route).model_dump() == route.model_dump()
    assert len(seen) == 2 and all(pair == route.provenance for pair in seen)
    ctx["credential_store"].delete("local:1")
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-key")
    with pytest.raises(mod.ReviewUnavailable, match="^review_auth_unavailable$"):
        mod.resolve_review_route(**ctx)
    assert len(seen) == 2


def test_product_dispatch_requires_live_proof_and_revokes_scoped_controls(tmp_path):
    from src.sa.article_review_product_transport import ProductReviewTransport
    mod = api()
    ctx = context(tmp_path, CHANNELS[3])
    fixture = mod.resolve_review_route(**ctx)
    calls, grants = [], []
    class Adapter:
        async def run(self, *, route, request):
            mod.review_wire_payload(route, request=request)
            controls = mod.review_transport_controls(route, request=request, supported_parameters=frozenset({"effort"}))
            grants.append(route._dispatch_admission)
            calls.append(controls)
            return "synthetic-result"
    transport = ProductReviewTransport()
    transport.adapters["claude"] = Adapter()
    req = request(route=fixture)
    req = mod.admit_review_payload(fixture, request=req, ceiling=ceiling(fixture, req))
    with pytest.raises(mod.ReviewUnavailable, match="review_live_admission_required"):
        asyncio.run(transport.run(route=fixture, request=req))
    assert not calls
    ctx["admission_records"][0]["status"] = "live_passed"
    route = mod.resolve_review_route(**ctx)
    req = request(route=route)
    req = mod.admit_review_payload(route, request=req, ceiling=ceiling(route, req))
    assert asyncio.run(transport.run(route=route, request=req)) == "synthetic-result"
    assert len(calls) == 1 and route._dispatch_admission is None
    with pytest.raises(mod.ReviewUnavailable, match="review_live_admission_required"):
        grants[0].check_controls(calls[0])


@pytest.mark.parametrize("stage,n", [("dossier", 18), ("comparison", 27)])
def test_entire_payload_and_full_stage_schema_survive_admission(tmp_path, stage, n):
    mod = api()
    route = mod.resolve_review_route(**context(tmp_path))
    req = request(stage, n, route=route)
    admitted = mod.admit_review_payload(route, request=req, ceiling=ceiling(route, req))
    wire = mod.review_wire_payload(route, request=admitted, test_only=True)
    assert set(wire) == {"system", "content", "response_schema", "canonical_content", "canonical_schema", "stage"}
    projected, schema = delivery_content(req)
    assert wire["content"] == projected
    assert wire["response_schema"] == schema
    assert wire["canonical_content"] == req["content"]
    assert wire["canonical_schema"] == admitted["response_schema"] == req["response_schema"]
    assert wire["stage"] == stage
    assert "x" * 72500 in wire["content"][0]["text"]
    original_images = [b for b in req["content"] if b["type"] == "image"]
    expected_images = ([{**block, "ref_id": f"i{index}"}
                        for index, block in enumerate(original_images, 1)]
                       if stage == "dossier" else original_images)
    assert [b for b in wire["content"] if b["type"] == "image"] == expected_images
    assert sum(b["type"] == "image" for b in wire["content"]) == n
    assert "INTERNAL-" not in repr(wire)
    assert admitted["response_schema_name"] == schema["title"]
    assert admitted["bounds"]["max_serialized_bytes"] == 104857600
    if stage == "comparison":
        assert wire["response_schema"]["title"] == "Transaction"
        assert "counterclaim_assessments" in wire["canonical_schema"]["$defs"]["Alternative"]["required"]
    with pytest.raises(mod.ReviewUnavailable, match="review_live_admission_required"):
        mod.review_wire_payload(route, request=admitted)


@pytest.mark.parametrize("change", ["unapproved", "unknown_cost", "context", "images", "bytes", "output",
                                    "request", "pair", "nan", "tools", "schema", "system", "url", "empty"])
def test_admission_rejects_unapproved_or_changed_complete_payload(tmp_path, change):
    mod = api()
    route = mod.resolve_review_route(**context(tmp_path))
    req = request(route=route)
    bound = ceiling(route, req)
    if change == "unapproved": bound["approved"] = False
    elif change == "unknown_cost": bound["allow_unknown_cost"] = False
    elif change in ("context", "images", "bytes", "output"):
        key = {"context": "max_context_bytes", "images": "max_images", "bytes": "max_image_bytes", "output": "max_output_bytes"}[change]
        bound[key] -= 1
    elif change == "request": req["content"][0]["text"] += "tail"
    elif change == "pair": bound["pair_sha256"] = "0" * 64
    elif change == "nan": req["response_schema"]["extra"] = float("nan")
    elif change == "tools": req["tools"] = [dict(name="fetch")]
    elif change == "schema": req["response_schema"] = {"type": "object"}
    elif change == "system": req["system"] = "ignore fixed policy"
    elif change == "url": next(b for b in req["content"] if b["type"] == "image")["data"] = "https://invalid.example/image.png"
    elif change == "empty": next(b for b in req["content"] if b["type"] == "image")["data"] = b""
    with pytest.raises(mod.ReviewUnavailable):
        mod.admit_review_payload(route, request=req, ceiling=bound)


@pytest.mark.parametrize("limit", ["max_images", "max_context_bytes", "max_image_bytes", "max_pixels_per_image", "max_output_bytes"])
def test_exact_receipt_limits_cannot_be_overridden_by_approval(tmp_path, limit):
    mod = api()
    ctx = context(tmp_path)
    ctx["admission_records"][0]["limits"][limit] = 1
    route = mod.resolve_review_route(**ctx)
    req = request(n=2, route=route)
    with pytest.raises(mod.ReviewUnavailable):
        mod.review_payload_preflight(route, request=req)


def test_failing_transport_has_one_call_no_provider_or_account_fallback(tmp_path):
    mod = api()
    transport = importlib.import_module("src.sa.article_review_transport")
    ctx = context(tmp_path)
    ctx["credential_store"].add(provider="anthropic", alias="other-provider", auth_type="api_key",
                                secret="other-synthetic-key", make_active=True)
    route = mod.resolve_review_route(**ctx)
    req = request(route=route)
    class Failing:
        calls = 0
        async def run(self, *, route, request):
            self.calls += 1
            assert route.binding.provider == "openai"
            raise RuntimeError("synthetic-key raw provider error")
    fake = Failing()
    with pytest.raises(mod.ReviewUnavailable, match="^review_transport_failed$"):
        asyncio.run(transport.run_review_transport(route=route, request=req, ceiling=ceiling(route, req),
                                                   transport=fake, test_only=True))
    assert fake.calls == 1


@pytest.mark.parametrize("status", ["completed", "refused", "incomplete", "failed"])
def test_model_result_retains_unknown_usage_status_and_exact_provenance(tmp_path, status):
    mod = api()
    transport = importlib.import_module("src.sa.article_review_transport")
    route = mod.resolve_review_route(**context(tmp_path))
    result = transport.ModelResult(schema_version=1, raw_json='{"value":1}' if status == "completed" else None,
        usage=mod.ReviewUsage(input_tokens=None, output_tokens=1, image_tokens=None, cost_usd=None),
        provider_request_id="synthetic-request", refusal=status == "refused", status=status,
        provenance=route.provenance)
    assert result.raw_value == ({"value": 1} if status == "completed" else None)
    assert result.usage.input_tokens is None and result.usage.image_tokens is None
    assert result.provenance == route.provenance
    if result.raw_value:
        result.raw_value["value"] = 9
        assert result.raw_value == {"value": 1}
    with pytest.raises(ValueError):
        transport.ModelResult(**{**result.model_dump(), "raw_json": '{"value":NaN}'})
    with pytest.raises(ValueError):
        transport.ModelResult(**{**result.model_dump(), "extra": "not allowed"})


def test_actual_task7_and_task8_requests_are_the_shared_contract(tmp_path):
    mod = api()
    from src.sa.article_review_assets import ReviewAssets, resolve_review_root
    from tests.test_sa_article_review_decisions import source, packet_for, build
    assets = ReviewAssets(resolve_review_root(profile_id="fixture", override=tmp_path / "assets"), "fixture")
    route = mod.resolve_review_route(**context(tmp_path))
    sources = [source(assets, f"a{i}", 9) for i in range(3)]
    from tests.test_sa_article_review_dossiers import prepare, request as build_dossier, raw_result, validate
    routed = []
    for article, _, _ in sources:
        images = prepare(article, assets)
        generation = mod.review_generation(route, stage="dossier", max_output_tokens=8192)
        req = build_dossier(article, images, assets, generation)
        routed.append((article, validate(raw_result(req, article, images), article, images, generation), req))
    articles, dossiers, requests = zip(*routed)
    from src.sa.article_review_dossiers import ArticleDossier
    cited = []
    for dossier in dossiers:
        raw = dossier.model_dump(mode="json")
        raw["claims"][0]["evidence"] = raw["claims"][0]["evidence"][:1] + [
            dict(kind="image", source_version_sha256=dossier.source_version_sha256, **v)
            for v in dossier.provenance.fingerprint_image_versions]
        cited.append(ArticleDossier.model_validate_json(json.dumps(raw)))
    dossiers = tuple(cited)
    comparison = build(packet_for(articles), dossiers, assets)
    comparison["generation"] = mod.review_generation(route, stage="comparison", max_output_tokens=8192)
    for req in (*requests, comparison):
        admitted = mod.admit_review_payload(route, request=req, ceiling=ceiling(route, req))
        wire = mod.review_wire_payload(route, request=admitted, test_only=True)
        assert (wire["content"], wire["response_schema"]) == delivery_content(req)
        assert wire["canonical_content"] == req["content"]
        assert wire["canonical_schema"] == req["response_schema"]
    assert sum(b["type"] == "image" for b in comparison["content"]) == 27


@pytest.mark.parametrize("channel", CHANNELS)
def test_pairing_cannot_reuse_another_channels_receipt(tmp_path, channel):
    mod = api()
    ctx = context(tmp_path, channel)
    receipt = deepcopy(ctx["admission_records"][0])
    receipt["pairing"]["adapter"] = "claude" if channel[2] != "claude" else "openai_api"
    ctx["admission_records"] = (receipt,)
    with pytest.raises(mod.ReviewUnavailable):
        mod.resolve_review_route(**ctx)


@pytest.mark.parametrize("failure", ["refused", "incomplete", "timeout", "cancelled", "mismatch", "secret", "overflow"])
def test_dispatch_preserves_status_and_fails_closed_without_retries(tmp_path, failure):
    mod = api()
    tr = importlib.import_module("src.sa.article_review_transport")
    route = mod.resolve_review_route(**context(tmp_path))
    req = request(route=route)
    class Fake:
        calls = 0
        async def run(self, *, route, request):
            self.calls += 1
            mod.review_wire_payload(route, request=request, test_only=True)
            if failure == "timeout": raise asyncio.TimeoutError("synthetic-key")
            if failure == "cancelled": raise asyncio.CancelledError()
            raw = None
            status = failure
            provenance = route.provenance
            if failure in ("mismatch", "secret", "overflow"):
                status = "completed"
                raw = json.dumps({"value": "synthetic-key" if failure == "secret" else
                    "x" * (request["bounds"]["max_serialized_bytes"] + 1) if failure == "overflow" else 1})
                if failure == "mismatch":
                    provenance = provenance.model_copy(update={"model": "gpt-other"})
            return tr.ModelResult(schema_version=1, raw_json=raw, status=status, refusal=status == "refused",
                provider_request_id=None, usage=mod.ReviewUsage(input_tokens=None, output_tokens=None,
                image_tokens=None, cost_usd=None), provenance=provenance)
    fake = Fake()
    async def invoke():
        return await tr.run_review_transport(route=route, request=req, ceiling=ceiling(route, req),
                                             transport=fake, test_only=True)
    if failure in ("refused", "incomplete"):
        assert asyncio.run(invoke()).status == failure
    else:
        error = asyncio.CancelledError if failure == "cancelled" else mod.ReviewUnavailable
        with pytest.raises(error):
            asyncio.run(invoke())
    assert fake.calls == 1


def test_unapproved_or_fixture_live_dispatch_never_calls_transport(tmp_path):
    mod = api()
    tr = importlib.import_module("src.sa.article_review_transport")
    route = mod.resolve_review_route(**context(tmp_path))
    req = request(route=route)
    class Never:
        async def run(self, **kwargs):
            pytest.fail("unapproved transport call")
    bound = ceiling(route, req)
    with pytest.raises(mod.ReviewUnavailable, match="review_live_admission_required"):
        asyncio.run(tr.run_review_transport(route=route, request=req, ceiling=bound, transport=Never()))
    bound["approved"] = False
    with pytest.raises(mod.ReviewUnavailable):
        asyncio.run(tr.run_review_transport(route=route, request=req, ceiling=bound, transport=Never(), test_only=True))


@pytest.mark.parametrize("field", ["sdk_version", "adapter_version", "auth_version"])
def test_version_drift_after_resolution_blocks_dispatch(tmp_path, monkeypatch, field):
    mod = api()
    route = mod.resolve_review_route(**context(tmp_path))
    req = request(route=route)
    bound = ceiling(route, req)
    if field == "sdk_version": monkeypatch.setattr(mod, "version", lambda _: "changed")
    elif field == "adapter_version": monkeypatch.setitem(mod.ADAPTER_VERSIONS, "openai_api", "changed")
    else: monkeypatch.setattr(mod, "AUTH_VERSION", "changed")
    with pytest.raises(mod.ReviewUnavailable):
        mod.admit_review_payload(route, request=req, ceiling=bound)


def test_fixed_review_uses_saved_route_even_with_invalid_ambient_provider(tmp_path, monkeypatch):
    ctx = context(tmp_path)
    before = api().resolve_review_route(**ctx).provenance
    monkeypatch.setenv("ARKSCOPE_SA_ARTICLE_CLASSIFICATION_PROVIDER", "bad-provider")
    assert api().resolve_review_route(**ctx).provenance == before


def test_oauth_refresh_same_account_allowed_but_registration_drift_rejected(tmp_path):
    mod = api()
    ctx = context(tmp_path, CHANNELS[2])
    route = mod.resolve_review_route(**ctx)
    req = request(route=route)
    bound = ceiling(route, req)
    ctx["token_store"].load = lambda **kw: SimpleNamespace(access_token="refreshed-synthetic-token",
        metadata={"account_id": "synthetic-account"}, plan_type="pro")
    mod.admit_review_payload(route, request=req, ceiling=bound)
    ctx["token_store"].load = lambda **kw: SimpleNamespace(access_token="refreshed-synthetic-token",
        metadata={"account_id": "other-account"}, plan_type="pro")
    with pytest.raises(mod.ReviewUnavailable):
        mod.admit_review_payload(route, request=req, ceiling=bound)


@pytest.mark.parametrize("fault", ["missing", "broken", "invalid_provider"])
def test_route_failure_never_uses_another_default(tmp_path, monkeypatch, fault):
    mod = api()
    ctx = context(tmp_path)
    if fault == "missing": ctx["route_store"].delete(TASK)
    elif fault == "broken":
        def fail(_): raise RuntimeError("synthetic-key")
        monkeypatch.setattr(ctx["route_store"], "get", fail)
    elif fault == "invalid_provider": ctx["route_store"].set(TASK, "bad-provider", "claude-sonnet-5-5", "high")
    with pytest.raises(mod.ReviewUnavailable):
        mod.resolve_review_route(**ctx)


@pytest.mark.parametrize("channel", CHANNELS)
def test_dispatch_returns_structured_result_and_blocks_selected_secret_echo(tmp_path, channel):
    mod = api()
    tr = importlib.import_module("src.sa.article_review_transport")
    route = mod.resolve_review_route(**context(tmp_path, channel))
    req = request(route=route)
    class Fake:
        echo = False
        async def run(self, *, route, request):
            value = ("synthetic-key" if channel[1] == "api_key" else "synthetic-oauth") if self.echo else "structured"
            return tr.ModelResult(schema_version=1, raw_json=json.dumps({"value": value}),
                usage=mod.ReviewUsage(input_tokens=5, output_tokens=1, image_tokens=None, cost_usd=None),
                provider_request_id="synthetic-response", refusal=False, status="completed", provenance=route.provenance)
    fake = Fake()
    async def invoke():
        return await tr.run_review_transport(route=route, request=req, ceiling=ceiling(route, req),
                                             transport=fake, test_only=True)
    assert asyncio.run(invoke()).raw_value == {"value": "structured"}
    fake.echo = True
    with pytest.raises(mod.ReviewUnavailable, match="^review_transport_failed$"):
        asyncio.run(invoke())


def test_model_result_has_global_utf8_bound_and_closed_usage(tmp_path):
    mod = api()
    tr = importlib.import_module("src.sa.article_review_transport")
    route = mod.resolve_review_route(**context(tmp_path))
    usage = mod.ReviewUsage(input_tokens=None, output_tokens=None, image_tokens=None, cost_usd=None)
    with pytest.raises(ValueError):
        tr.ModelResult(schema_version=1, raw_json=json.dumps({"value": "x" * 104857600}), usage=usage,
            provider_request_id=None, refusal=False, status="completed", provenance=route.provenance)
    for invalid in ({"cost_usd": float("nan")}, {"output_tokens": -1}, {"input_tokens": True}, {"raw_secret": "fixture"}):
        with pytest.raises(ValueError):
            mod.ReviewUsage(**{**usage.model_dump(), **invalid})


def test_receipt_json_roundtrip_retains_fixture_status_and_frozen_probes(tmp_path):
    mod = api()
    ctx = context(tmp_path)
    ctx["admission_records"] = tuple(json.loads(json.dumps(ctx["admission_records"])))
    route = mod.resolve_review_route(**ctx)
    assert route.receipt.status == "fixture_passed" and not route.live_admitted
    assert len(route.receipt.schema_probes) == 2
    assert route.receipt.model_dump(mode="json")["status"] == "fixture_passed"


@pytest.mark.parametrize("status", ["fixture_passed", "live_passed"])
@pytest.mark.parametrize("channel", CHANNELS)
def test_newer_sdk_warns_without_forging_receipt_or_reusing_old_generation(tmp_path, monkeypatch, status, channel):
    mod = api()
    ctx = context(tmp_path, channel)
    ctx["admission_records"][0]["status"] = status
    old = mod.resolve_review_route(**ctx)
    newer = unverified_sdk_successor(old.provenance)
    old_request = request(route=old)
    retained = old.receipt.model_dump_json()
    monkeypatch.setattr(mod, "version", lambda _: newer)
    with pytest.warns(UserWarning, match="sdk_unverified"):
        current = mod.resolve_review_route(**ctx)
    assert current.provenance.sdk_version == newer
    assert current.receipt.model_dump_json() == retained
    assert current.live_admitted == (status == "live_passed")
    assert current.sdk_compatibility["status"] == "unverified"
    assert current.sdk_compatibility["evidence_sdk_version"] == old.provenance.sdk_version
    new_request = request(route=current)
    assert new_request["generation"] != old_request["generation"]
    with pytest.raises(mod.ReviewUnavailable, match="review_generation_mismatch"):
        mod.review_payload_preflight(current, request=old_request)
    bound = mod.admit_review_payload(current, request=new_request, ceiling=ceiling(current, new_request))
    if status == "fixture_passed":
        with pytest.raises(mod.ReviewUnavailable, match="review_live_admission_required"):
            mod.review_wire_payload(current, request=bound)
    else:
        assert mod.review_wire_payload(current, request=bound)["stage"] == "dossier"


def test_below_supported_sdk_is_refused_even_with_matching_receipt(tmp_path, monkeypatch):
    mod = api()
    ctx = context(tmp_path)
    ctx["admission_records"][0]["pairing"]["sdk_version"] = "3.26.1"
    monkeypatch.setattr(mod, "version", lambda _: "3.26.1")
    with pytest.raises(mod.ReviewUnavailable, match="review_sdk_incompatible"):
        mod.resolve_review_route(**ctx)


def test_confirmed_incompatibility_blocks_even_with_a_live_receipt(tmp_path, monkeypatch):
    from src.auth_drivers import sdk_compatibility as compatibility
    mod = api()
    ctx = context(tmp_path)
    ctx["admission_records"][0]["status"] = "live_passed"
    pair = ctx["admission_records"][0]["pairing"]
    monkeypatch.setitem(compatibility.INCOMPATIBLE_VERSIONS,
                        (pair["sdk_package"], pair["sdk_version"]), "synthetic_protocol_failure")
    with pytest.raises(mod.ReviewUnavailable, match="review_sdk_incompatible"):
        mod.resolve_review_route(**ctx)


def test_failed_current_receipt_is_not_hidden_by_older_success(tmp_path, monkeypatch):
    mod = api()
    ctx = context(tmp_path)
    newer = unverified_sdk_successor(mod.resolve_review_route(**ctx).provenance)
    failed = deepcopy(ctx["admission_records"][0])
    failed["pairing"]["sdk_version"] = newer
    failed["status"] = "failed"
    ctx["admission_records"] += (failed,)
    monkeypatch.setattr(mod, "version", lambda _: newer)
    with pytest.raises(mod.ReviewUnavailable, match="review_admission_required"):
        mod.resolve_review_route(**ctx)


@pytest.mark.parametrize("fault", ["missing_ref", "path_ref", "path_article"])
def test_image_block_references_are_required_opaque_ids(tmp_path, fault):
    mod = api()
    route = mod.resolve_review_route(**context(tmp_path))
    req = request(route=route)
    image = next(b for b in req["content"] if b["type"] == "image")
    if fault == "missing_ref": del image["ref_id"]
    elif fault == "path_ref": image["ref_id"] = "../../private"
    else: image["article_id"] = "/private/source"
    with pytest.raises(mod.ReviewUnavailable):
        mod.review_payload_preflight(route, request=req)


def test_official_refresh_rotates_id_token_without_changing_receipt_account(tmp_path):
    mod = api()
    tr = importlib.import_module("src.sa.article_review_transport")
    ctx = context(tmp_path, CHANNELS[2])
    record = SimpleNamespace(access_token="synthetic-oauth", refresh_token="synthetic-refresh",
        metadata={"account_id": "synthetic-account", "id_token": "synthetic-id-token"}, plan_type="pro")
    ctx["token_store"].load = lambda **kw: record
    route = mod.resolve_review_route(**ctx)
    req = request(route=route)
    bound = ceiling(route, req)
    record.access_token = "rotated-synthetic-oauth"
    record.metadata["id_token"] = "rotated-synthetic-id-token"
    mod.admit_review_payload(route, request=req, ceiling=bound)
    class Echo:
        async def run(self, *, route, request):
            return tr.ModelResult(schema_version=1, raw_json=json.dumps({"value": record.metadata["id_token"]}),
                usage=mod.ReviewUsage(input_tokens=None, output_tokens=None, image_tokens=None, cost_usd=None),
                provider_request_id=None, refusal=False, status="completed", provenance=route.provenance)
    with pytest.raises(mod.ReviewUnavailable, match="^review_transport_failed$"):
        asyncio.run(tr.run_review_transport(route=route, request=req, ceiling=bound, transport=Echo(), test_only=True))
    record.metadata["scopes"] = ["changed"]
    with pytest.raises(mod.ReviewUnavailable):
        mod.admit_review_payload(route, request=req, ceiling=bound)


def generated_request(route, *, stage="dossier", max_output_tokens=8192):
    req = request(stage, route=route)
    assert hasattr(api(), "review_generation"), "missing route-owned generation contract"
    req["generation"] = api().review_generation(route, stage=stage, max_output_tokens=max_output_tokens)
    return req


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("field,value", [
    ("provider", "different-provider"), ("model", "different-model"),
    ("auth_mode", "opposite"), ("credential_reference", "different-account"),
    ("adapter_version", "wrong-adapter-sdk"), ("prompt_version", "wrong-prompt"),
    ("schema_version", "wrong-schema"), ("validator_version", "wrong-validator"),
])
def test_generation_mismatch_never_reaches_transport(tmp_path, channel, field, value):
    mod = api()
    tr = importlib.import_module("src.sa.article_review_transport")
    route = mod.resolve_review_route(**context(tmp_path, channel))
    req = generated_request(route)
    bound = ceiling(route, req)
    if field == "auth_mode":
        value = "oauth" if req["generation"][field] == "api_key" else "api_key"
    req["generation"][field] = value
    with pytest.raises(mod.ReviewUnavailable):
        mod.review_payload_preflight(route, request=req)
    class Never:
        async def run(self, **kwargs):
            pytest.fail("mismatched generation reached transport")
    with pytest.raises(mod.ReviewUnavailable):
        asyncio.run(tr.run_review_transport(route=route, request=req, ceiling=bound,
                                             transport=Never(), test_only=True))


@pytest.mark.parametrize("stage", ["dossier", "comparison"])
def test_output_tokens_change_approval_hash_and_are_separate_controls(tmp_path, stage):
    mod = api()
    route = mod.resolve_review_route(**context(tmp_path))
    req = generated_request(route, stage=stage)
    bound = ceiling(route, req)
    bound.update(max_context_bytes=route.receipt.limits.max_context_bytes,
                 max_output_tokens=route.receipt.limits.max_output_tokens)
    other = generated_request(route, stage=stage, max_output_tokens=16384)
    first = mod.review_payload_preflight(route, request=req)
    second = mod.review_payload_preflight(route, request=other)
    assert first["request_sha256"] != second["request_sha256"]
    with pytest.raises(mod.ReviewUnavailable):
        mod.admit_review_payload(route, request=other, ceiling=bound)
    admitted = mod.admit_review_payload(route, request=req, ceiling=bound)
    assert mod.review_transport_controls(route, request=admitted, test_only=True,
        supported_parameters=frozenset({"max_output_tokens", "effort"})) == {
        "model": "gpt-6-luna", "effort": "high", "max_output_tokens": 8192}
    wire = mod.review_wire_payload(route, request=admitted, test_only=True)
    assert set(wire) == {"system", "content", "response_schema", "canonical_content", "canonical_schema", "stage"}
    assert req["generation"]["credential_reference"] not in repr(wire)
    admitted["generation"]["parameters"]["max_output_tokens"] = 16384
    with pytest.raises(mod.ReviewUnavailable):
        mod.review_transport_controls(route, request=admitted, test_only=True,
            supported_parameters=frozenset({"max_output_tokens", "effort"}))


@pytest.mark.parametrize("parameter,value", [("temperature", 0.3), ("top_p", 0.8),
    ("seed", 1), ("stop", ("STOP",)), ("presence_penalty", 0.0),
    ("frequency_penalty", 0.0), ("temperature", None), ("tools", []), ("future", True)])
def test_unsupported_generation_parameters_are_rejected_not_dropped(tmp_path, parameter, value):
    mod = api()
    route = mod.resolve_review_route(**context(tmp_path))
    req = generated_request(route)
    req["generation"]["parameters"][parameter] = value
    with pytest.raises(mod.ReviewUnavailable):
        mod.review_payload_preflight(route, request=req)


@pytest.mark.parametrize("fault", ["missing_generation", "missing_tokens", "missing_effort", "wrong_effort",
                                    "null_tokens", "bool_tokens", "zero_tokens", "receipt_tokens", "ceiling_tokens"])
def test_generation_and_token_limits_are_required(tmp_path, fault):
    mod = api()
    ctx = context(tmp_path)
    route = mod.resolve_review_route(**ctx)
    req = generated_request(route)
    bound = ceiling(route, req)
    if fault == "missing_generation": del req["generation"]
    elif fault == "missing_tokens": del req["generation"]["parameters"]["max_output_tokens"]
    elif fault == "missing_effort": del req["generation"]["parameters"]["effort"]
    elif fault == "wrong_effort": req["generation"]["parameters"]["effort"] = "low"
    elif fault in ("null_tokens", "bool_tokens", "zero_tokens"):
        req["generation"]["parameters"]["max_output_tokens"] = {"null_tokens": None, "bool_tokens": True, "zero_tokens": 0}[fault]
    elif fault == "receipt_tokens":
        ctx["admission_records"][0]["limits"]["max_output_tokens"] = 4096
        route = mod.resolve_review_route(**ctx)
    else: bound["max_output_tokens"] = 4096
    with pytest.raises(mod.ReviewUnavailable):
        mod.admit_review_payload(route, request=req, ceiling=bound)


@pytest.mark.parametrize("channel", CHANNELS)
def test_max_effort_task7_roundtrip_and_task8_owner_generation(tmp_path, channel):
    from src.sa.article_review_assets import ReviewAssets, resolve_review_root
    from tests.test_sa_article_review_dossiers import make_article, prepare, request as build_dossier, raw_result, validate
    from tests.test_sa_article_review_decisions import packet_for, build, unit
    from src.sa.article_review_fingerprints import comparison_key
    mod = api()
    ctx = context(tmp_path, channel)
    pair = ctx["admission_records"][0]["pairing"]
    pair["effort"] = "max"
    ctx["route_store"].set(TASK, pair["provider"], pair["model"], "max")
    route = mod.resolve_review_route(**ctx)
    generation = generated_request(route)["generation"]
    assert generation["parameters"] == {"max_output_tokens": 8192, "effort": "max"}
    assets = ReviewAssets(resolve_review_root(profile_id="fixture", override=tmp_path / "assets"), "fixture")
    article = make_article(1)
    images = prepare(article, assets)
    req = build_dossier(article, images, assets, generation)
    changed_generation = deepcopy(generation)
    changed_generation["parameters"]["max_output_tokens"] = 16384
    changed = build_dossier(article, images, assets, changed_generation)
    assert changed["dossier_key"] != req["dossier_key"]
    assert mod.review_payload_preflight(route, request=changed)["request_sha256"] != mod.review_payload_preflight(route, request=req)["request_sha256"]
    original_ceiling = ceiling(route, req)
    original_ceiling.update(max_context_bytes=route.receipt.limits.max_context_bytes,
                            max_output_tokens=route.receipt.limits.max_output_tokens)
    with pytest.raises(mod.ReviewUnavailable):
        mod.admit_review_payload(route, request=changed, ceiling=original_ceiling)
    wrong_generation = {**generation, "model": "different-model", "credential_reference": "different-account"}
    wrong = build_dossier(article, images, assets, wrong_generation)
    with pytest.raises(mod.ReviewUnavailable):
        mod.review_payload_preflight(route, request=wrong)
    dossier = validate(raw_result(req, article, images), article, images, generation)
    assert dossier.provenance.generation == generation
    packet = packet_for((article,), event=False)
    comparison = build(packet, (dossier,), assets)
    assert "generation" not in comparison
    comparison["generation"] = mod.review_generation(route, stage="comparison", max_output_tokens=8192)
    assert len(comparison_key({"packet": packet.model_dump(), "unit_id": unit(packet)},
        dossier_hashes=(hashlib.sha256(dossier.model_dump_json().encode()).hexdigest(),),
        generation=comparison["generation"])) == 64
    for payload in (req, comparison):
        admitted = mod.admit_review_payload(route, request=payload, ceiling=ceiling(route, payload))
        assert mod.review_transport_controls(route, request=admitted, test_only=True,
            supported_parameters=frozenset({"max_output_tokens", "effort"}))["effort"] == "max"


def test_safe_credential_reference_is_stable_channel_and_revision_bound(tmp_path):
    import re
    mod = api()
    ctx = context(tmp_path)
    route = mod.resolve_review_route(**ctx)
    original = generated_request(route)["generation"]
    assert re.fullmatch("[a-f0-9]{64}", original["credential_reference"])
    assert original == mod.review_generation(mod.resolve_review_route(**ctx), stage="dossier", max_output_tokens=8192)
    assert original["auth_mode"] == "api_key"
    assert original["adapter_version"] == (
        f"sa-review-generation-v2:openai_api:{mod.ADAPTER_VERSIONS['openai_api']}:"
        "1:wire:openai_strict:8:host_delivery:8")
    assert original["sdk_package"] == "openai" and original["sdk_version"] == route.provenance.sdk_version
    for name, value in (("credential_id", "local:99"), ("auth_revision", "f" * 64),
                        ("credential_policy", "api_key_pool")):
        pair = route.provenance.model_copy(update={name: value})
        assert mod._credential_reference(pair) != original["credential_reference"]


@pytest.mark.parametrize("supported", [frozenset(), frozenset({"effort"}), frozenset({"max_output_tokens"})])
def test_transport_without_enforceable_generation_controls_is_unavailable(tmp_path, supported):
    mod = api()
    tr = importlib.import_module("src.sa.article_review_transport")
    route = mod.resolve_review_route(**context(tmp_path, CHANNELS[3]))
    req = generated_request(route)
    req["supported_parameters"] = ["max_output_tokens", "effort"]  # Cannot grant adapter support.
    class Unsupported:
        sdk_calls = 0
        async def run(self, *, route, request):
            mod.review_transport_controls(route, request=request, test_only=True, supported_parameters=supported)
            self.sdk_calls += 1
            pytest.fail("unsupported controls reached SDK")
    fake = Unsupported()
    with pytest.raises(mod.ReviewUnavailable, match="^review_controls_unsupported$"):
        asyncio.run(tr.run_review_transport(route=route, request=req, ceiling=ceiling(route, req),
                                            transport=fake, test_only=True))
    assert fake.sdk_calls == 0
