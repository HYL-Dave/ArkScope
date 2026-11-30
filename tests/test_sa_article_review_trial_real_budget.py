"""Unsigned measurements and budget scenarios over fabricated retained evidence."""

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import importlib
import io
import json
import socket
import sqlite3
import subprocess
import sys

from PIL import Image
import pytest

from src.sa.article_review_assets import ReviewAssets, resolve_review_root
from src.sa.article_review_delivery import project_content
from src.sa.article_review_dossiers import MAX_DOSSIER_BYTES, build_dossier_request
from src.sa.article_review_images import ImagePreparation, PreparedImage
from src.sa.article_review_route import ReviewLimits
from tests.test_sa_article_review_decisions import packet_for
from tests.test_sa_article_review_dossiers import GENERATION, make_article, raw_result, validate
from tools.dev.sa_review_trial.contracts import MATRIX, value_digest
from tools.dev.sa_review_trial.real_inputs import PreparedRealInput, RealCase


MODULE = "tools.dev.sa_review_trial.real_budget"
MARKER = "PRIVATE-SOURCE-MUST-NOT-ENTER-MEASUREMENT-REPORT"


def api():
    assert importlib.util.find_spec(MODULE), "missing real-trial budget measurement helper"
    return importlib.import_module(MODULE)


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode()


def sample(tmp_path, *, articles=1, images=1, body=MARKER, color=80):
    assets = ReviewAssets(resolve_review_root(profile_id="fixture", override=tmp_path / "assets"), "fixture")
    pixels = bytes((20, color, 120, 255)) * 6
    with Image.frombytes("RGBA", (3, 2), pixels) as raster:
        buffer = io.BytesIO()
        raster.save(buffer, format="PNG")
    png = buffer.getvalue()
    blob_hash, pixel_hash = assets.put_blob(png), assets.put_blob(pixels)
    sources, preparations = [], []
    for index in range(articles):
        article = make_article(images, body=body)
        aid = f"a{index + 1}"
        article = article.model_copy(update={"article_id": aid,
            "images": tuple(ref.model_copy(update={"id": aid + ref.id}) for ref in article.images)})
        records = tuple(PreparedImage(ref_id=ref.id, source_url=ref.url, final_url=ref.url,
            observed_at=datetime(2026, 10, 30, tzinfo=timezone.utc), blob_sha256=blob_hash,
            decoded_pixel_sha256=pixel_hash, decoder_version="pillow-11.3.0-rgba-v2",
            media_type="image/png", width=3, height=2, compressed_bytes=len(png)) for ref in article.images)
        preparations.append(ImagePreparation(article_id=article.article_id, batch_id="fixture-batch",
            input_sha256=hashlib.sha256(article.model_dump_json().encode()).hexdigest(), images=records,
            body_coverage=article.body_coverage, reference_coverage=article.reference_coverage,
            gaps=(), complete=False))
        sources.append(article)
    packet = packet_for(tuple(sources), event=articles > 1)
    prepared = PreparedRealInput(cases=(RealCase(id="fixture-case", packet=packet),),
        images=tuple(preparations), assets_root=str(assets.root), profile_id="fixture")
    return prepared, assets, png


def measure(module, prepared):
    return module.measure_prepared(prepared, expected_counts=dict(
        cases=1, articles=len(prepared.images), units=1))


def all_unavailable(prepared):
    images = tuple(p.model_copy(update={"complete": False, "gaps": ("image_unavailable",),
        "images": tuple(image.model_copy(update={"failure_code": "image_unavailable"})
                        for image in p.images)}) for p in prepared.images)
    return prepared.model_copy(update={"images": images})


def matching(rows, adapter="openai_api", model="gpt-6-luna"):
    return next(row for row in rows if (row["adapter"], row["model"]) == (adapter, model))


def covering_limits(measurement):
    return {name: max(row["required_limits"][name] for row in measurement["rows"])
            for name in measurement["rows"][0]["required_limits"]}


def forbidden(*args, **kwargs):
    pytest.fail("measurement crossed an acquisition, authentication, execution, or write boundary")


def test_claude_measurement_accepts_omitted_cost_cap_and_preserves_explicit_cost_envelope():
    from src.sa.article_review_dossier_delivery import DossierDelivery
    module = api()
    wire = dict(system="fixture", content=[dict(type="text", text="fixture")],
                response_schema=DossierDelivery.model_json_schema())
    controls = dict(model="claude-haiku-5-5", effort="high", max_output_tokens=128000)
    uncapped = module._compile(wire, controls, "claude", stage="dossier")
    assert uncapped == module._compile(wire, {**controls, "max_budget_usd": None},
                                      "claude", stage="dossier")
    explicit = module._compile(wire, {**controls, "max_budget_usd": .2}, "claude", stage="dossier")
    assert uncapped["compiled_body_bytes"] is None
    assert uncapped["compiled_body_status"] == "sdk_internal_body_unknown"
    assert uncapped["sdk_envelope_bytes"] == explicit["sdk_envelope_bytes"] + 1
    assert controls == dict(model="claude-haiku-5-5", effort="high", max_output_tokens=128000)


def test_measurement_is_unsigned_content_free_and_source_bound(tmp_path):
    module = api()
    prepared, assets, _ = sample(tmp_path)
    before = {path.name: path.read_bytes() for path in assets.root.rglob("*") if path.is_file()}
    result = measure(module, prepared)
    assert result["inventory"] == dict(cases=1, articles=1, units=1)
    assert result["status"] == "unsigned_measurement" and result["issuable"] is False
    assert all(result[key] is None for key in ("approval_reference", "authorization_id", "ledger_instance_id"))
    assert result["prepared_input_sha256"] == value_digest(prepared.model_dump(mode="json"))
    assert {(row["model"], row["effort"], row["adapter"]) for row in result["rows"]} == MATRIX
    assert all(row["capability_receipt_sha256"] is None for row in result["rows"])
    text = encoded(result).decode()
    for private in (MARKER, "seekingalpha.com", str(assets.root), "fixture-case"):
        assert private not in text
    assert {path.name: path.read_bytes() for path in assets.root.rglob("*") if path.is_file()} == before
    assert measure(module, prepared) == result


@pytest.mark.parametrize("adapter", ["openai_api", "anthropic_api", "chatgpt", "claude"])
def test_a_measures_transmitted_png_totals_pixels_and_compiled_body(tmp_path, adapter):
    module = api()
    prepared, assets, png = sample(tmp_path, images=2)
    result = measure(module, prepared)
    model = "gpt-6-luna" if adapter in {"openai_api", "chatgpt"} else "claude-haiku-5-5"
    row = matching(result["rows"], adapter, model)
    item = row["A"][0]
    assert item["status"] == "measured_unsigned_A"
    assert item["images"] == 2 and item["image_bytes"] == 2 * len(png)
    assert item["max_pixels_per_image"] == 6
    assert item["base64_bytes"] == 2 * (4 * ((len(png) + 2) // 3))
    assert item["source_sha256"] == prepared.images[0].input_sha256
    assert item["request_sha256"] is None
    assert item["text_schema_bytes"] > len(MARKER)
    assert item["context_bytes"] > item["base64_bytes"]
    assert row["required_limits"]["max_output_tokens"] == 128000
    assert row["required_limits"]["max_output_bytes"] == 104857600
    assert result["canonical_output_bytes"] == dict(A=104857600, B=104857600)

    request = build_dossier_request(prepared.cases[0].packet.articles[0], prepared.images[0],
                                    assets=assets, generation=GENERATION)
    content, schema = project_content("dossier", request["content"])
    wire = dict(system=request["system"], content=content, response_schema=schema)
    controls = dict(model=model, effort=row["effort"], max_output_tokens=128000)
    if adapter == "claude":
        assert item["compiled_body_bytes"] is None
        assert item["compiled_body_status"] == "sdk_internal_body_unknown"
        assert item["sdk_envelope_bytes"] > item["base64_bytes"]
    else:
        if adapter == "openai_api":
            from src.auth_drivers.article_review_openai_api import _payload
            body = _payload(wire, controls, 1)
        elif adapter == "anthropic_api":
            from src.auth_drivers.article_review_anthropic_api import _payload
            body = _payload(wire, controls, 1, stage="dossier")
        else:
            from src.auth_drivers.chatgpt_official_transport import _review_payload
            body = _review_payload(wire, controls)
        body.pop("timeout", None)
        assert item["compiled_body_bytes"] == len(encoded(body))
        assert item["compiled_body_status"] == "canonical_json_body"


def test_anthropic_comparison_context_passes_stage_to_schema(monkeypatch):
    module = api()
    calls = []
    original = module.provider_schema

    def observe(schema, **kwargs):
        calls.append(dict(kwargs))
        return original(schema, **kwargs)

    monkeypatch.setattr(module, "provider_schema", observe)
    module._context_size(
        stage="comparison",
        system="fixture",
        content=[],
        schema=module.General.model_json_schema(),
        generation={},
        bounds={},
        adapter="anthropic_api",
        base64_bytes=0,
    )

    assert calls == [{"adapter": "anthropic_api", "stage": "comparison"}]


def test_b_bounds_all_dependent_articles_without_building_a_fake_b(tmp_path, monkeypatch):
    module = api()
    prepared, _, png = sample(tmp_path, articles=2, images=12)
    from src.sa import article_review_decisions
    from tools.dev.sa_review_trial import stages
    monkeypatch.setattr(article_review_decisions, "build_comparison_request", forbidden)
    monkeypatch.setattr(stages, "build_comparison_request", forbidden)
    result = measure(module, prepared)
    for row in result["rows"]:
        assert [item["images"] for item in row["A"]] == [12, 12]
        bound = row["B"][0]
        assert bound["status"] == "conservative_bound_before_A"
        assert bound["dependencies"] == ["A0001", "A0002"]
        assert bound["request_sha256"] is None
        assert bound["canonical_dossier_bytes_bound"] == 2 * MAX_DOSSIER_BYTES
        assert bound["source_passages_bytes_bound"] >= 2 * len(MARKER)
        assert bound["host_expansion_bytes_bound"] > 0
        assert bound["context_bytes_bound"] >= sum(bound[key] for key in (
            "canonical_dossier_bytes_bound", "source_passages_bytes_bound", "host_expansion_bytes_bound"))
        assert bound["images_bound"] == 24
        assert bound["image_bytes_bound"] == 24 * len(png)
        assert row["required_limits"]["max_images"] == 24
        ReviewLimits(**row["required_limits"])


def test_b_bound_dominates_a_real_builder_fixture_without_claiming_its_identity(tmp_path):
    module = api()
    prepared, assets, _ = sample(tmp_path, articles=2, images=2)
    from src.sa.article_review_decisions import build_comparison_request
    from src.auth_drivers.article_review_openai_api import _payload
    dossiers = []
    for article, images in zip(prepared.cases[0].packet.articles, prepared.images):
        request = build_dossier_request(article, images, assets=assets, generation=GENERATION)
        dossiers.append(validate(raw_result(request, article, images), article, images))
    packet = prepared.cases[0].packet
    request = build_comparison_request(packet, unit_id=packet.events[0].event_id,
                                       dossiers=tuple(dossiers), assets=assets)
    content, schema = project_content("comparison", request["content"])
    body = _payload(dict(system=request["system"], content=content, response_schema=schema),
                    dict(model="gpt-6-luna", effort="medium", max_output_tokens=128000), 1)
    body.pop("timeout")
    bound = matching(measure(module, prepared)["rows"])["B"][0]
    assert bound["compiled_body_bytes_bound"] >= len(encoded(body))
    assert bound["request_sha256"] is None


@pytest.mark.parametrize("articles", [1, 2])
def test_b_bound_includes_claim_index_and_current_reference_widths(tmp_path, monkeypatch, articles):
    module = api()
    prepared, _, _ = sample(tmp_path, articles=articles)
    serialized_refs = []
    original = module._json

    def record(value):
        if isinstance(value, dict) and "ref" in value:
            serialized_refs.append(value["ref"])
        return original(value)

    monkeypatch.setattr(module, "_json", record)
    bound = matching(measure(module, prepared)["rows"])["B"][0]
    max_claims, max_citations = articles * 64, articles * 64 * 16
    expected = sum(64 * (1 + len(encoded(dict(ref=f"clm-{max_claims}",
        article_id=article.article_id, evidence=[f"cite-{max_citations}"] * 16))))
        for article in prepared.cases[0].packet.articles)
    assert "host_claim_index_bytes_bound" in bound
    assert bound["host_claim_index_bytes_bound"] == expected
    assert bound["host_expansion_bytes_bound"] >= bound["canonical_dossier_bytes_bound"] + expected
    assert serialized_refs and all(ref.startswith(("clm-", "cite-", "tgt-", "gap-"))
                                   for ref in serialized_refs)


@pytest.mark.parametrize("repairs", [0, 1, 2])
def test_real_budget_completion_reserves_each_new_dispatch(tmp_path, repairs):
    from src.sa.article_review_completion import CompletionPolicy

    module = api()
    prepared, _, _ = sample(tmp_path, articles=2)
    measurement = measure(module, prepared)
    before = deepcopy(measurement)
    value = module.plan_budgets(measurement, ceilings=covering_limits(measurement),
                                completion=CompletionPolicy(max_repairs=repairs))
    assert value["planned_calls_per_row"] == 3
    assert value["maximum_calls_per_row"] == 3 * (1 + repairs)
    assert value["maximum_calls_total"] == 36 * (1 + repairs)
    for row in value["rows"]:
        for dimension in ("input_tokens", "output_tokens"):
            assert row["budget"][dimension] == 3 * (1 + repairs) * row["budget"]["reservation"][dimension]
        assert row["max_budget_usd"] is None and row["approval_reference"] is None
    assert measurement == before and value["issuable"] is False


@pytest.mark.parametrize("change", ["source", "pixels"])
def test_measurement_hash_changes_with_source_or_pixel_bytes(tmp_path, change):
    module = api()
    first, _, _ = sample(tmp_path)
    before = measure(module, first)
    after_input, _, _ = sample(tmp_path, body=MARKER + " changed" if change == "source" else MARKER,
                               color=81 if change == "pixels" else 80)
    after = measure(module, after_input)
    assert before["prepared_input_sha256"] != after["prepared_input_sha256"]
    if change == "source":
        assert before["rows"][0]["A"][0]["source_sha256"] != after["rows"][0]["A"][0]["source_sha256"]


def test_measurement_rejects_declared_inventory_mismatch(tmp_path):
    module = api()
    prepared, _, _ = sample(tmp_path)
    with pytest.raises(ValueError, match="trial_real_inventory_changed"):
        module.measure_prepared(prepared, expected_counts=dict(cases=20, articles=43, units=37))


def test_zero_available_images_remain_explicit_without_reading_or_retrying_blobs(tmp_path, monkeypatch):
    module = api()
    prepared, _, _ = sample(tmp_path, images=2)
    prepared = all_unavailable(prepared)
    monkeypatch.setattr(ReviewAssets, "read_blob", forbidden)
    result = measure(module, prepared)
    assert result["image_coverage"] == dict(retained_refs=2, available_refs=0,
                                           unavailable_refs=2, status="none_available")
    for row in result["rows"]:
        assert row["A"][0]["images"] == row["A"][0]["image_bytes"] == 0
        assert row["B"][0]["images_bound"] == row["B"][0]["image_bytes_bound"] == 0
        assert row["required_limits"]["max_images"] == 0


@pytest.mark.parametrize("cover_synthetic", [False, True])
def test_global_receipt_ceilings_cover_explicit_synthetic_without_changing_real_coverage(tmp_path, cover_synthetic):
    module = api()
    prepared, _, _ = sample(tmp_path, images=2)
    measurement = measure(module, all_unavailable(prepared))
    real_limits = covering_limits(measurement)
    synthetic_limits = dict(max_context_bytes=1000, max_images=1, max_image_bytes=128,
        max_pixels_per_image=16, max_output_bytes=6291456, max_output_tokens=128000)
    ceilings = {key: max(value, synthetic_limits[key]) if cover_synthetic else value
                for key, value in real_limits.items()}
    before = deepcopy(ceilings)
    if not cover_synthetic:
        with pytest.raises(ValueError, match="trial_real_measurement_limit"):
            module.plan_budgets(measurement, ceilings=ceilings, synthetic_limits=synthetic_limits)
        assert ceilings == before
        return
    result = module.plan_budgets(measurement, ceilings=ceilings, synthetic_limits=synthetic_limits)
    assert ceilings == before and result["global_ceilings"] == before
    assert result["real_required_limits"] == real_limits
    assert result["synthetic_required_limits"] == synthetic_limits
    assert result["required_global_limits"] == ceilings
    assert result["image_coverage"]["available_refs"] == 0
    assert all(row["limits"]["max_images"] == 1 for row in result["rows"])
    assert result["issuable"] is False and result["approval_reference"] is None


def test_import_and_measurement_need_no_db_auth_network_cli_or_asset_write(tmp_path, monkeypatch):
    api()
    prepared, _, _ = sample(tmp_path)
    from src import model_credentials
    from src.auth_drivers import token_store
    from src.sa import article_review_evidence, article_review_images, article_review_route
    from tools.dev.sa_review_trial import controller, real_inputs
    for owner, name in ((sqlite3, "connect"), (socket.socket, "connect"),
            (socket, "create_connection"), (subprocess, "Popen"),
            (model_credentials.CredentialStore, "__init__"), (token_store, "get_token_store"),
            (controller, "issue"), (controller, "resolve_pair"),
            (article_review_route, "review_generation"), (article_review_route, "review_payload_preflight"),
            (article_review_evidence, "freeze_review_input"), (article_review_images, "prepare_article_images"),
            (real_inputs, "freeze_review_input"), (real_inputs, "prepare_article_images"),
            (ReviewAssets, "put_blob"), (ReviewAssets, "put_blob_before")):
        monkeypatch.setattr(owner, name, forbidden)
    monkeypatch.delitem(sys.modules, MODULE)
    result = measure(importlib.import_module(MODULE), prepared)
    assert result["issuable"] is False


def test_budget_uses_explicit_ceilings_and_one_reservation_per_dimension(tmp_path):
    module = api()
    from tools.dev.sa_review_trial.draft import planning_budget
    prepared, _, _ = sample(tmp_path, articles=2, images=12)
    measurement = measure(module, prepared)
    ceilings = covering_limits(measurement)
    before = deepcopy(ceilings)
    result = module.plan_budgets(measurement, ceilings=ceilings)
    assert ceilings == before
    assert result["planned_calls_per_row"] == 3 and result["planned_calls_total"] == 36
    assert result["issuable"] is False and result["approval_reference"] is None
    assert result["ceilings"] == ceilings
    for row in result["rows"]:
        prior, usd = planning_budget(row["model"], row["adapter"])
        budget = row["budget"]
        assert budget["estimated_input_tokens"] == 3 * (
            ceilings["max_context_bytes"] + ceilings["max_images"] * 4096)
        assert budget["estimated_output_tokens"] == 3 * 128000
        assert budget["reservation"] == prior["reservation"]
        for dimension in ("input_tokens", "output_tokens"):
            assert budget[dimension] == 2 * budget["estimated_" + dimension] + budget["reservation"][dimension]
        assert budget["usd_estimate"] is None and row["max_budget_usd"] == usd


@pytest.mark.parametrize("field", ["max_context_bytes", "max_images", "max_image_bytes",
                                   "max_pixels_per_image", "max_output_bytes", "max_output_tokens"])
def test_budget_never_enlarges_insufficient_limits(tmp_path, field):
    module = api()
    prepared, _, _ = sample(tmp_path, articles=2, images=12)
    measurement = measure(module, prepared)
    ceilings = covering_limits(measurement)
    ceilings[field] -= 1
    before = deepcopy(ceilings)
    with pytest.raises(ValueError, match="trial_real_measurement_limit"):
        module.plan_budgets(measurement, ceilings=ceilings)
    assert ceilings == before


def test_budget_rejects_output_cap_enlargement(tmp_path):
    module = api()
    prepared, _, _ = sample(tmp_path)
    measurement = measure(module, prepared)
    ceilings = covering_limits(measurement)
    ceilings["max_output_tokens"] = 128001
    with pytest.raises(ValueError, match="trial_real_measurement_limit"):
        module.plan_budgets(measurement, ceilings=ceilings)


def scenario_args():
    pair = dict(model="gpt-6-luna", effort="medium", adapter="openai_api")
    def ratio(n):
        return dict(numerator=n, denominator=1, source_sha256="b" * 64)
    return dict(report_sha256="a" * 64,
        probe_rows=[dict(**pair, A=dict(input_tokens=1929, output_tokens=704),
                        B=dict(input_tokens=5141, output_tokens=833))],
        scales=[dict(**pair, A=dict(input=ratio(43), output=ratio(43)),
                     B=dict(input=ratio(37), output=ratio(37)))])


def test_probe_scenario_is_labelled_arithmetic_not_a_grant_price_or_other_model_measurement():
    module = api()
    args = scenario_args()
    original = deepcopy(args)
    result = module.probe_scenarios(**args)
    assert args == original and result["probe_report_sha256"] == "a" * 64
    row = matching(result["rows"])
    assert row["status"] == "source_scaled_scenario"
    assert row["expected_input_tokens"] == 273164
    assert row["expected_output_tokens"] == 61093
    assert row["expected_cost_usd"] is None and row["remaining_quota"] is None
    assert row["sdk_continuations"] == "unknown"
    other = matching(result["rows"], model="gpt-6.1-sol")
    assert other["status"] == "no_matching_probe"
    assert other["expected_input_tokens"] is None and other["expected_output_tokens"] is None
    assert result["issuable"] is False and result["approval_reference"] is None


def test_probe_unknown_usage_is_not_zero_and_fractional_scenarios_round_up():
    module = api()
    args = scenario_args()
    args["probe_rows"][0]["A"]["input_tokens"] = None
    for stage in ("A", "B"):
        args["scales"][0][stage]["output"].update(numerator=1, denominator=2)
    row = matching(module.probe_scenarios(**args)["rows"])
    assert row["expected_input_tokens"] is None
    assert row["expected_output_tokens"] == 769


@pytest.mark.parametrize("fault", ["negative_usage", "boolean_usage", "zero_denominator",
                                   "negative_ratio", "unbound_ratio", "extra_prose"])
def test_probe_scenario_rejects_invalid_or_unbound_metadata(fault):
    module = api()
    args = scenario_args()
    if fault in {"negative_usage", "boolean_usage"}:
        args["probe_rows"][0]["A"]["input_tokens"] = -1 if fault == "negative_usage" else True
    elif fault == "zero_denominator":
        args["scales"][0]["A"]["input"]["denominator"] = 0
    elif fault == "negative_ratio":
        args["scales"][0]["A"]["input"]["numerator"] = -1
    elif fault == "unbound_ratio":
        args["scales"][0]["A"]["input"].pop("source_sha256")
    else:
        args["probe_rows"][0]["model_response"] = MARKER
    with pytest.raises(ValueError, match="trial_real_probe_basis_invalid"):
        module.probe_scenarios(**args)
