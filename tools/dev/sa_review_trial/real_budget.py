"""Unsigned byte measurements and advisory token scenarios, never admission."""

import base64
from copy import deepcopy
from fractions import Fraction
import hashlib
import io
import json
from pathlib import Path
import re

from PIL import Image

from src.sa import article_review_decisions as comparison
from src.sa import article_review_dossiers as dossier
from src.sa.article_review_assets import ReviewAssets
from src.sa.article_review_batches import comparison_units
from src.sa.article_review_comparison_delivery import General, Transaction, MAX_WIRE_BYTES
from src.sa.article_review_delivery import project_content
from src.sa.article_review_evidence import ResearchTarget
from src.sa.article_review_fingerprints import _project
from src.sa.article_review_gaps import MAX_GAP_ASSESSMENTS
from src.sa.article_review_route import ADAPTER_VERSIONS, AUTH_VERSION, CHANNELS, ReviewLimits
from src.sa.article_review_wire_schema import provider_schema, schema_identity

from .contracts import MATRIX, value_digest
from .draft import OUTPUT_CAP, completion_budget, planning_budget, runtime_metadata
from .real_inputs import PreparedRealInput, inventory


_FORMAT = "sa-real-measurement-v1"
_ZERO_HASH = "0" * 64
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_LIMIT_FIELDS = frozenset({"max_context_bytes", "max_images", "max_image_bytes",
    "max_pixels_per_image", "max_output_bytes", "max_output_tokens"})
_B_BOUNDS = dict(max_decisions=100, max_keypoints=8,
    max_evidence_refs=comparison.MAX_PARENT_EVIDENCE,
    max_serialized_bytes=comparison.MAX_RESULT_BYTES,
    max_cited_pixel_bytes=comparison.MAX_CITED_PIXEL_BYTES)


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")


def _unsigned():
    return dict(issuable=False, approval_reference=None, authorization_id=None, ledger_instance_id=None)


def _image_coverage(prepared):
    retained = sum(len(p.images) for p in prepared.images)
    available = sum(image.failure_code is None for p in prepared.images for image in p.images)
    status = ("no_references" if not retained else "none_available" if not available
              else "all_available" if available == retained else "partial")
    return dict(retained_refs=retained, available_refs=available,
                unavailable_refs=retained - available, status=status)


def _generation(model, effort, adapter, versions, *, stage):
    module = dossier if stage == "dossier" else comparison
    (provider, auth_mode), (_, package) = next(
        (key, value) for key, value in CHANNELS.items() if value[0] == adapter)
    version = versions["packages"][package]
    if type(version) is not str or not version:
        raise ValueError("trial_real_measurement_runtime_unknown")
    _, usd = planning_budget(model, adapter)
    parameters = dict(max_output_tokens=OUTPUT_CAP, effort=effort)
    if usd is not None:
        parameters["max_budget_usd"] = usd
    # Fixed-width placeholder only. No route, receipt, credential, or grant exists.
    return dict(provider=provider, model=model, auth_mode="api_key" if auth_mode == "api_key" else "oauth",
        credential_reference=_ZERO_HASH,
        adapter_version=f"sa-review-generation-v1:{adapter}:{ADAPTER_VERSIONS[adapter]}:"
            f"{package}:{version}:{AUTH_VERSION}:wire:{schema_identity(adapter, stage=stage)}",
        prompt_version=module.PROMPT_VERSION, schema_version=module.SCHEMA_VERSION,
        validator_version=module.VALIDATOR_VERSION, parameters=parameters)


def _compile(wire, controls, adapter, *, stage):
    if adapter == "openai_api":
        from src.auth_drivers.article_review_openai_api import _payload
        body = _payload(wire, controls, 1)
    elif adapter == "anthropic_api":
        from src.auth_drivers.article_review_anthropic_api import _payload
        body = _payload(wire, controls, 1, stage=stage)
    elif adapter == "chatgpt":
        from src.auth_drivers.chatgpt_official_transport import _review_payload
        body = _review_payload(wire, controls)
    else:
        # Only the exposed message/schema envelope is measurable without a CLI.
        blocks = [dict(type="text", text=b["text"]) if b["type"] == "text" else
            dict(type="image", source=dict(type="base64", media_type="image/png",
                data=base64.b64encode(b["data"]).decode("ascii"))) for b in wire["content"]]
        envelope = dict(message=dict(type="user", message=dict(role="user", content=blocks),
            parent_tool_use_id=None), model=controls["model"], effort=controls["effort"],
            system_prompt=wire["system"], output_format=dict(type="json_schema",
                schema=provider_schema(wire["response_schema"], adapter="claude")),
            max_budget_usd=controls.get("max_budget_usd"))
        return dict(compiled_body_bytes=None, compiled_body_status="sdk_internal_body_unknown",
                    sdk_envelope_bytes=len(_json(envelope)))
    body.pop("timeout", None)
    return dict(compiled_body_bytes=len(_json(body)), compiled_body_status="canonical_json_body",
                sdk_envelope_bytes=None)


def _context_size(*, stage, system, content, schema, generation, bounds, adapter, base64_bytes):
    canonical = dossier.DossierResult if stage == "dossier" else comparison.ComparisonResult
    projected = [{**{k: v for k, v in b.items() if k != "data"},
                  "data_sha256": hashlib.sha256(b["data"]).hexdigest()}
                 if b["type"] == "image" else b for b in content]
    measured = dict(system=system, content=projected,
        response_schema=provider_schema(schema, adapter=adapter, stage=stage),
        original_schema_sha256=value_digest(canonical.model_json_schema()),
        canonical_content_sha256=_ZERO_HASH, stage=stage, bounds=bounds, generation=generation)
    return len(_json(measured)) + base64_bytes


def _a_metrics(request, generation, adapter, source_hash):
    content, schema = project_content("dossier", request["content"])
    image_blocks = [b for b in content if b["type"] == "image"]
    pixels = []
    for block in image_blocks:
        with Image.open(io.BytesIO(block["data"])) as raster:
            if raster.format != "PNG" or raster.mode != "RGBA":
                raise ValueError("trial_real_measurement_invalid")
            pixels.append(raster.width * raster.height)
            raster.verify()
    image_bytes = sum(len(b["data"]) for b in image_blocks)
    base64_bytes = sum(4 * ((len(b["data"]) + 2) // 3) for b in image_blocks)
    wire = dict(system=request["system"], content=content, response_schema=schema)
    controls = dict(model=generation["model"], **generation["parameters"])
    return dict(status="measured_unsigned_A", source_sha256=source_hash, request_sha256=None,
        images=len(image_blocks), image_bytes=image_bytes, base64_bytes=base64_bytes,
        max_pixels_per_image=max(pixels, default=0), total_pixels=sum(pixels),
        text_schema_bytes=len(_json(dict(system=wire["system"],
            content=[b for b in content if b["type"] == "text"],
            response_schema=provider_schema(schema, adapter=adapter, stage="dossier")))),
        context_bytes=_context_size(stage="dossier", system=wire["system"], content=content,
            schema=schema, generation=generation, bounds=request["bounds"], adapter=adapter,
            base64_bytes=base64_bytes), **_compile(wire, controls, adapter, stage="dossier"))


def _b_source_bound(packet, unit_id, preparations):
    context, articles = _project(packet, unit_id)
    context = {k: v for k, v in context.items() if k != "articles"}
    targets = [ResearchTarget.model_validate(t) for t in context["targets"]]
    if context["kind"] == "event":
        event = next(e for e in packet.events if e.event_id == unit_id)
        period = next(p for p in packet.periods if p.period_id == event.key.period_id)
        implicit = ResearchTarget(level="stock", target_key=period.identity_id,
                                  identity_id=period.identity_id, period_id=period.period_id)
        if implicit not in targets:
            targets.append(implicit)
    context["targets"] = [t.model_dump(mode="json") for t in targets]
    canonical_bytes = len(articles) * dossier.MAX_DOSSIER_BYTES
    source_bytes = sum(len(_json(dict(article_id=a.article_id,
        source_version_sha256=_ZERO_HASH, paragraph=p.model_dump(mode="json")))) + 1
        for a in articles for p in a.paragraphs)

    # Bound valid canonical copies, not an invented dossier. Citations consume
    # canonical bytes and at most 64*16 wrappers/article. Gap descriptions occur
    # twice in the B payload/index; legal assessment cardinality tightens rows.
    claims = len(articles) * 64
    citations = claims * 16
    citation_wrappers = sum(64 * 16 * (1 + len(_json(dict(ref=f"cite-{citations}",
        article_id=a.article_id, citation=None)))) for a in articles)
    claim_index = sum(64 * (1 + len(_json(dict(ref=f"clm-{claims}",
        article_id=a.article_id, evidence=[f"cite-{citations}"] * 16)))) for a in articles)
    selectors = len(targets) + (context["kind"] == "event")
    gap_rows = canonical_bytes // 3
    if selectors:
        gap_rows = min(gap_rows, MAX_GAP_ASSESSMENTS // selectors + len(articles))
    gap_wrapper = max(len(_json(dict(ref=f"gap-{gap_rows}", article_id=a.article_id,
        dossier_sha256=_ZERO_HASH, gap_index=dossier.MAX_DOSSIER_BYTES, gap_id=_ZERO_HASH,
        origin="system", description="", validator_notice=False, assessment_required=False))) + 1
        for a in articles)
    target_bytes = sum(len(_json(dict(ref=f"tgt-{i}", target=t))) + 1
                       for i, t in enumerate(context["targets"], 1))
    host_bytes = (canonical_bytes + citation_wrappers + claim_index
                  + 2 * (canonical_bytes + gap_rows * gap_wrapper) + target_bytes)
    skeleton = dict(context=context, dossiers=[], dossier_gaps=[], original_passages=[],
                    host_index=dict(targets=[], claims=[], citations=[], gaps=[]))
    payload_bound = len(_json(skeleton)) + canonical_bytes + len(articles) + source_bytes + host_bytes
    content = [dict(type="text", text="")]
    for article in articles:
        by_ref = {r.id: r for r in article.images}
        for image in preparations[article.article_id].images:
            if image.failure_code is not None:
                continue
            version = {k: getattr(image, k) for k in (
                "ref_id", "blob_sha256", "decoded_pixel_sha256", "decoder_version")}
            citation = dict(kind="image", source_version_sha256=_ZERO_HASH, **version)
            descriptor = dict(**version, width=image.width, height=image.height, pixel_format="RGBA")
            content.append(dict(type="text", text=_json(dict(article_id=article.article_id,
                citation=citation, image_reference=by_ref[image.ref_id].model_dump(mode="json"),
                raster=descriptor)).decode()))
            content.append(dict(type="image", article_id=article.article_id, ref_id=image.ref_id,
                                media_type="image/png", data=b""))
    schema = (Transaction if context["kind"] == "event" else General).model_json_schema()
    return articles, content, schema, dict(canonical_dossier_bytes_bound=canonical_bytes,
        source_passages_bytes_bound=source_bytes, host_expansion_bytes_bound=host_bytes,
        host_claim_index_bytes_bound=claim_index,
        inner_payload_bytes_bound=payload_bound, target_count=len(targets))


def measure_prepared(prepared, *, expected_counts):
    """Read only caller-prepared assets; return no content, paths, or authority."""
    try:
        return _measure(prepared, expected_counts)
    except (ValueError, TypeError, KeyError, AttributeError, OSError, StopIteration) as exc:
        code = str(exc) if str(exc) in {"trial_real_inventory_changed", "trial_real_measurement_runtime_unknown"} else "trial_real_measurement_invalid"
        raise ValueError(code) from None


def _measure(prepared, expected_counts):
    if type(prepared) is not PreparedRealInput:
        raise ValueError("trial_real_measurement_invalid")
    prepared = PreparedRealInput.model_validate_json(prepared.model_dump_json())
    counted = inventory(prepared.cases)
    counts = {name: counted[name] for name in ("cases", "articles", "units")}
    if (type(expected_counts) is not dict or set(expected_counts) != set(counts)
            or any(type(n) is not int or n <= 0 for n in expected_counts.values())
            or expected_counts != counts or counts["articles"] + counts["units"] > 200):
        raise ValueError("trial_real_inventory_changed")
    assets = ReviewAssets(Path(prepared.assets_root), prepared.profile_id)
    versions = runtime_metadata()
    rows, generations = [], {}
    for model, effort, adapter in sorted(MATRIX):
        row = dict(model=model, effort=effort, adapter=adapter, capability_receipt_sha256=None, A=[], B=[])
        rows.append(row)
        generations[(model, effort, adapter)] = {stage: _generation(model, effort, adapter, versions, stage=stage)
            for stage in ("dossier", "comparison")}
    articles = {a.article_id: a for case in prepared.cases for a in case.packet.articles}
    preparations = {p.article_id: p for p in prepared.images}
    a_ids = {aid: f"A{i:04}" for i, aid in enumerate(sorted(articles), 1)}
    for aid in sorted(articles):
        first_generation = next(iter(generations.values()))["dossier"]
        request = dossier.build_dossier_request(articles[aid], preparations[aid], assets=assets,
                                                generation=first_generation)
        for row in rows:
            generation = generations[(row["model"], row["effort"], row["adapter"])]["dossier"]
            row["A"].append(dict(stage_id=a_ids[aid], **_a_metrics(
                request, generation, row["adapter"], preparations[aid].input_sha256)))
    for case in sorted(prepared.cases, key=lambda c: c.id):
        for unit_id in comparison_units(case.packet):
            selected, content, schema, components = _b_source_bound(case.packet, unit_id, preparations)
            dependencies = [a_ids[a.article_id] for a in selected]
            for row in rows:
                source = {item["stage_id"]: item for item in row["A"]}
                metrics = [source[sid] for sid in dependencies]
                base64_bytes = sum(item["base64_bytes"] for item in metrics)
                generation = generations[(row["model"], row["effort"], row["adapter"])]["comparison"]
                controls = dict(model=row["model"], **generation["parameters"])
                compiled = _compile(dict(system=comparison.SYSTEM_PROMPT, content=content,
                    response_schema=schema), controls, row["adapter"], stage="comparison")
                # A serialized JSON text field can at most double its UTF-8
                # bytes through quote/backslash escaping in the outer envelope.
                added_bytes = 2 * components["inner_payload_bytes_bound"] + base64_bytes
                context_bytes = _context_size(stage="comparison", system=comparison.SYSTEM_PROMPT,
                    content=content, schema=schema, generation=generation, bounds=_B_BOUNDS,
                    adapter=row["adapter"], base64_bytes=0) + added_bytes
                row["B"].append(dict(stage_id=f"B{len(row['B']) + 1:04}", dependencies=dependencies,
                    dependency_count=len(dependencies), status="conservative_bound_before_A", request_sha256=None,
                    **components, context_bytes_bound=context_bytes,
                    compiled_body_bytes_bound=None if compiled["compiled_body_bytes"] is None else
                        compiled["compiled_body_bytes"] + added_bytes,
                    sdk_envelope_bytes_bound=None if compiled["sdk_envelope_bytes"] is None else
                        compiled["sdk_envelope_bytes"] + added_bytes,
                    images_bound=sum(item["images"] for item in metrics),
                    image_bytes_bound=sum(item["image_bytes"] for item in metrics), base64_bytes_bound=base64_bytes,
                    max_pixels_per_image=max((item["max_pixels_per_image"] for item in metrics), default=0)))
    for row in rows:
        context = [max(item["context_bytes"], item["compiled_body_bytes"] or item["sdk_envelope_bytes"])
                   for item in row["A"]]
        context += [max(item["context_bytes_bound"], item["compiled_body_bytes_bound"] or item["sdk_envelope_bytes_bound"])
                    for item in row["B"]]
        row["required_limits"] = dict(max_context_bytes=max(context),
            max_images=max([x["images"] for x in row["A"]] + [x["images_bound"] for x in row["B"]]),
            max_image_bytes=max([1] + [x["image_bytes"] for x in row["A"]] + [x["image_bytes_bound"] for x in row["B"]]),
            max_pixels_per_image=max([1] + [x["max_pixels_per_image"] for x in row["A"]]),
            max_output_bytes=MAX_WIRE_BYTES, max_output_tokens=OUTPUT_CAP)
        budget, _ = planning_budget(row["model"], row["adapter"])
        row.update(provider_context_tokens=budget["context_limit"], provider_context_fit="unknown",
            conservative_byte_proxy_exceeds_model_context=row["required_limits"]["max_context_bytes"]
                + row["required_limits"]["max_images"] * 4096 > budget["context_limit"])
    result = dict(format=_FORMAT, status="unsigned_measurement", **_unsigned(), inventory=counts,
        prepared_input_sha256=value_digest(prepared.model_dump(mode="json")), rows=rows,
        image_coverage=_image_coverage(prepared),
        canonical_output_bytes=dict(A=dossier.MAX_DOSSIER_BYTES, B=comparison.MAX_RESULT_BYTES),
        generation_status="placeholder_not_admitted", byte_units="UTF-8 serialized payload; PNG/base64 are not token usage",
        context_fit_note="Byte bounds and the provisional image allowance do not establish model token-context fit",
        b_limit_note="Valid canonical A maxima plus all dependent source passages and potentially cited images; not a measured B")
    result["measurement_sha256"] = value_digest(result)
    return result


def plan_budgets(measurement, *, ceilings, synthetic_limits=None, completion=None):
    """Apply explicit ceilings unchanged; this is not expected or billed usage."""
    try:
        if (type(measurement) is not dict or measurement["format"] != _FORMAT
                or measurement["measurement_sha256"] != value_digest(
                    {k: v for k, v in measurement.items() if k != "measurement_sha256"})
                or type(ceilings) is not dict or set(ceilings) != _LIMIT_FIELDS):
            raise ValueError
        limits = ReviewLimits(**ceilings)
        if limits.max_output_tokens != OUTPUT_CAP or limits.max_output_bytes != MAX_WIRE_BYTES:
            raise ValueError
        if {(r["model"], r["effort"], r["adapter"]) for r in measurement["rows"]} != MATRIX:
            raise ValueError
        real_required = {key: max(row["required_limits"][key] for row in measurement["rows"])
                         for key in sorted(_LIMIT_FIELDS)}
        if synthetic_limits is not None:
            if type(synthetic_limits) is not dict or set(synthetic_limits) != _LIMIT_FIELDS:
                raise ValueError
            ReviewLimits(**synthetic_limits)
        required_global = {key: max(value, synthetic_limits[key]) if synthetic_limits is not None else value
                           for key, value in real_required.items()}
        if any(ceilings[key] < value for key, value in required_global.items()):
            raise ValueError
        coverage = deepcopy(measurement["image_coverage"])
    except (ValueError, TypeError, KeyError):
        raise ValueError("trial_real_measurement_limit") from None
    calls = measurement["inventory"]["articles"] + measurement["inventory"]["units"]
    rows = []
    maximum = calls
    for row in measurement["rows"]:
        budget, usd = planning_budget(row["model"], row["adapter"])
        budget.update(estimated_input_tokens=calls * (limits.max_context_bytes + limits.max_images * 4096),
            estimated_output_tokens=calls * OUTPUT_CAP,
            estimate_source="Conservative ledger ceiling: all calls at explicit serialized-byte ceiling plus provisional 4096/image; NOT expected tokens or billing")
        for dimension in ("input_tokens", "output_tokens"):
            estimate, reserve = budget["estimated_" + dimension], budget["reservation"][dimension]
            budget[dimension] = 2 * estimate + reserve
            budget[dimension.split("_")[0] + "_calculation"] = f"{estimate} * 2 + {reserve}"
        maximum = completion_budget(budget, completion=completion, calls=calls)
        rows.append(dict(model=row["model"], effort=row["effort"], adapter=row["adapter"], budget=budget,
            max_budget_usd=usd, limits={**ceilings, "max_budget_usd": usd},
            approval_reference=None, capability_receipt_sha256=None))
    return dict(status="unsigned_conservative_ledger_ceiling", **_unsigned(), ceilings=dict(ceilings), rows=rows,
        global_ceilings=dict(ceilings), real_required_limits=real_required,
        synthetic_required_limits=None if synthetic_limits is None else dict(synthetic_limits),
        required_global_limits=required_global, image_coverage=coverage,
        global_scope="real_only_synthetic_unmeasured" if synthetic_limits is None else "real_and_declared_synthetic",
        measurement_sha256=measurement["measurement_sha256"], prepared_input_sha256=measurement["prepared_input_sha256"],
        planned_calls_per_row=calls, planned_calls_total=calls * len(rows),
        maximum_calls_per_row=maximum, maximum_calls_total=maximum * len(rows),
        expected_usage="separate_scenario_only")


def _pair(row):
    pair = tuple(row[key] for key in ("model", "effort", "adapter"))
    if pair not in MATRIX:
        raise ValueError
    return pair


def _hash(value):
    if type(value) is not str or not _DIGEST.fullmatch(value):
        raise ValueError


def probe_scenarios(*, probe_rows, scales, report_sha256):
    """Caller-bound source ratios, never a tokenization model or spending grant."""
    try:
        _hash(report_sha256)
        if type(probe_rows) is not list or type(scales) is not list:
            raise ValueError
        probes, factors = {}, {}
        for rows, destination, is_scale in ((probe_rows, probes, False), (scales, factors, True)):
            for row in rows:
                if type(row) is not dict or set(row) != {"model", "effort", "adapter", "A", "B"}:
                    raise ValueError
                pair = _pair(row)
                if pair in destination:
                    raise ValueError
                for stage in ("A", "B"):
                    names = {"input", "output"} if is_scale else {"input_tokens", "output_tokens"}
                    if type(row[stage]) is not dict or set(row[stage]) != names:
                        raise ValueError
                    for value in row[stage].values():
                        if not is_scale:
                            if value is not None and (type(value) is not int or value < 0):
                                raise ValueError
                        else:
                            if type(value) is not dict or set(value) != {"numerator", "denominator", "source_sha256"}:
                                raise ValueError
                            if (type(value["numerator"]) is not int or value["numerator"] < 0
                                    or type(value["denominator"]) is not int or value["denominator"] <= 0):
                                raise ValueError
                            _hash(value["source_sha256"])
                destination[pair] = row
    except (ValueError, TypeError, KeyError):
        raise ValueError("trial_real_probe_basis_invalid") from None
    rows = []
    for pair in sorted(MATRIX):
        probe, scale = probes.get(pair), factors.get(pair)
        row = dict(zip(("model", "effort", "adapter"), pair))
        row.update(status="no_matching_probe" if probe is None else "source_factors_unknown" if scale is None else "source_scaled_scenario",
            expected_input_tokens=None, expected_output_tokens=None, expected_cost_usd=None,
            remaining_quota=None, sdk_continuations="unknown", scales=deepcopy(scale))
        if probe is not None and scale is not None:
            for dimension in ("input", "output"):
                values = [probe[stage][dimension + "_tokens"] for stage in ("A", "B")]
                if any(value is None for value in values):
                    continue
                total = sum((Fraction(value * scale[stage][dimension]["numerator"],
                    scale[stage][dimension]["denominator"]) for stage, value in zip(("A", "B"), values)), Fraction())
                row["expected_" + dimension + "_tokens"] = -(-total.numerator // total.denominator)
        rows.append(row)
    return dict(status="advisory_source_scaled_scenarios", **_unsigned(), probe_report_sha256=report_sha256, rows=rows,
        scale_contract="A factors: non-base64 text/schema and image features; B factors: projected dependencies/source/obligations; source hashes required",
        limitations=["One probe A and fixed-fixture B per observed pairing; other models remain unknown",
            "Source ratios are explicit caller assumptions, not measured real usage or tokenizer guarantees",
            "Base64 payload bytes are not input-token counts; output tokens include provider-reported reasoning",
            "SDK continuations, remaining quota and total cash cost remain unknown"])
