"""Frozen pixel probe around the unchanged production stage contracts."""

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re

from src.sa.article_review_decode import RasterDecoder
from src.sa.article_review_evidence import (
    ArticleInput, BodyCoverage, FrozenReviewInput, ImageRef, ParagraphRef,
    ReferenceCoverage, ResearchTarget, ReviewScope,
)
from src.sa.article_review_fingerprints import unit_id_for
from src.sa.article_review_images import ImagePreparation, PreparedImage
from src.sa.article_review_route import review_generation

from .contracts import PixelAssessment, ProbePins, StagePlan, callable_digest, value_digest
from . import stages

IMAGE = Path(__file__).parent / "fixtures/pixel-chart.png"
RUBRIC = Path(__file__).parent / "fixtures/pixel-rubric.json"


def fixture_pins():
    data = IMAGE.read_bytes()
    rubric = RUBRIC.read_bytes()
    pixels = RasterDecoder().decode(data, max_pixels=512 * 512)
    return ProbePins(rubric_version=json.loads(rubric)["version"], image_sha256=hashlib.sha256(data).hexdigest(),
        pixel_sha256=pixels.decoded_pixel_sha256,
        rubric_sha256=hashlib.sha256(rubric).hexdigest())


def _check_probe(inputs):
    try:
        pins = fixture_pins()
        if inputs.get("probe") != pins.model_dump(mode="json"):
            raise ValueError("changed")
    except (OSError, ValueError):
        raise ValueError("trial_probe_changed") from None
    return pins


def check_stage(stage, *, inputs, build, validate):
    pins = _check_probe(inputs)
    if stage.probe != pins or build is not build_request or validate is not validate_result:
        raise ValueError("trial_probe_changed")


def prepare_templates(*, assets, event_coverage=False):
    """Create only local synthetic evidence; no store, fetch, grant or dispatch."""
    data = IMAGE.read_bytes()
    decoded = RasterDecoder().decode(data, max_pixels=512 * 512)
    pins = fixture_pins()
    body = "The accompanying chart reports a synthetic company's operating metric. All company and measurement details are in the chart."
    url = "https://example.invalid/pixel-chart.png"
    article = ArticleInput(article_id="synthetic-article", url="https://example.invalid/article",
        body=body, body_sha256=hashlib.sha256(body.encode()).hexdigest(), title="Synthetic operating chart",
        article_type=None, ticker=None, list_ticker=None, detail_ticker=None, author=None,
        publication_value="2026-10-24", publication_precision="date",
        paragraphs=(ParagraphRef(id="p0", start=0, end=len(body), text=body),),
        images=(ImageRef(id="r0", url=url, caption="Operating chart", paragraph_ids=("p0",)),),
        body_coverage=BodyCoverage(status="available", reason_code=None, assessment_version=1, completeness="not_verified"),
        reference_coverage=ReferenceCoverage(complete=False, gaps=("image_pixels_not_read",),
            status="observed_references_retained", image_storage="remote_references_only",
            observation_json=json.dumps(dict(status="observed_references_retained", basis="selected_article_dom",
                extractor_version=2, image_storage="remote_references_only", unsupported_embeds=0,
                images=dict(observed=1, retained=1), links=dict(observed=0, retained=0)))),
        comment_gaps=("comments_not_included",))
    images = ImagePreparation(article_id=article.article_id, batch_id="synthetic-batch",
        input_sha256=hashlib.sha256(article.model_dump_json().encode()).hexdigest(),
        images=(PreparedImage(ref_id="r0", source_url=url, final_url=url,
            observed_at=datetime(2026, 10, 24, tzinfo=timezone.utc), blob_sha256=assets.put_blob(data),
            decoded_pixel_sha256=assets.put_blob(decoded.pixels), decoder_version=decoded.decoder_version,
            media_type=decoded.media_type, width=decoded.width, height=decoded.height, compressed_bytes=len(data)),),
        body_coverage=article.body_coverage, reference_coverage=article.reference_coverage, gaps=(), complete=True)
    packet = FrozenReviewInput(profile_id=assets.profile_id, source_store_id="synthetic-no-store",
        source_schema_version=13, owner_state="installed", scope=ReviewScope(mode="articles",
            article_ids=(article.article_id,), targets=(ResearchTarget(level="market", target_key="industrial-activity"),)),
        identities=(), periods=(), events=(), articles=(article,), stock_links=(), background_relations=(),
        rejections=(), suppressions=(), overrides=(), owner_decisions=(), selected_before_images=())
    common = dict(assets_root=str(assets.root), profile_id=assets.profile_id, probe=pins.model_dump(mode="json"))
    templates = dict(A=dict(**common, stage="dossier", article=article.model_dump(mode="json"),
                       images=images.model_dump(mode="json")),
                B=dict(**common, stage="comparison", packet=packet.model_dump(mode="json"),
                       unit_id=unit_id_for("article", article.article_id)))
    if event_coverage:
        from .synthetic_events import extend
        return extend(templates)
    return templates


def prepare_inputs(route, *, assets, max_output_tokens, event_coverage=False):
    inputs = prepare_templates(assets=assets, event_coverage=event_coverage)
    def generation(stage):
        return review_generation(route, stage=stage, max_output_tokens=max_output_tokens,
                                 max_budget_usd=route.receipt.limits.max_budget_usd)
    for value in inputs.values():
        value["generation"] = generation(value["stage"])
    return inputs


def stage_plans(inputs):
    return tuple(StagePlan(id=sid, stage=inputs[sid]["stage"], input_sha256=value_digest(inputs[sid]),
        builder_sha256=callable_digest(build_request), validator_sha256=callable_digest(validate_result),
        dependencies=() if sid == "A" else ("A",),
        max_output_tokens=inputs[sid]["generation"]["parameters"]["max_output_tokens"],
        probe=_check_probe(inputs[sid])) for sid in ("A", "B"))


def build_request(route, inputs, dependencies):
    _check_probe(inputs)
    return stages.build_request(route, inputs, dependencies)


def _assess_pixels(value, pins, rubric):
    subjects = {s["id"] for s in value["named_subjects"] if s["name"].casefold() == rubric["subject"].casefold()}
    subject = re.compile(r"\b" + re.escape(rubric["subject"]) + r"\b", re.I)
    metric = re.compile(r"\b(?:" + "|".join(map(re.escape, rubric["metric_roots"])) + ")", re.I)
    negation = re.compile(r"\b(?:" + "|".join(map(re.escape, rubric["negation_words"]))
        + r")\b|\b\w*n['\u2019]t\b", re.I)
    # Consume complete numeric tokens, including signs and comma/decimal
    # continuations, so none can be reinterpreted as a smaller positive value.
    numbers = re.compile(r"(?<![\w.,+-])[+-]?[0-9]+(?:[,.][0-9]+)*(?!\w|[,.][0-9])")
    expected = {str(rubric["value"]), f'{rubric["value"]:,}'}
    # Keep numeric punctuation intact; semicolons delimit independent clauses.
    sentence_breaks = re.compile(r"[;\uFF1B!?]|\.(?![0-9])")

    def failed(reason):
        return PixelAssessment(status="failed", reason_code=reason)

    assertions = [c for c in value["claims"] if c["kind"] == "assertion"]
    if not assertions:
        return failed("pixel_no_assertion")
    candidates = [c for c in assertions if len(c["subject_ids"]) == 1
                  and set(c["subject_ids"]) <= subjects and subject.search(c["text"])]
    if not candidates:
        return failed("pixel_subject_mismatch")
    candidates = [c for c in candidates if metric.search(c["text"])]
    if not candidates:
        return failed("pixel_metric_missing")
    candidates = [c for c in candidates if not any(
        any(n in expected for n in numbers.findall(sentence))
        and negation.search(sentence) for sentence in sentence_breaks.split(c["text"]))]
    if not candidates:
        return failed("pixel_negated")
    candidates = [c for c in candidates if any(n in expected for n in numbers.findall(c["text"]))]
    if not candidates:
        return failed("pixel_value_mismatch")
    candidates = [c for c in candidates if any(e["kind"] == "image"
        and e["blob_sha256"] == pins.image_sha256 and e["decoded_pixel_sha256"] == pins.pixel_sha256
        for e in c["evidence"])]
    if not candidates:
        return failed("pixel_image_citation_missing")
    for claim in assertions:
        if (any(c["id"] != claim["id"] for c in candidates)
                and (set(claim["subject_ids"]) & subjects or subject.search(claim["text"]))
                and metric.search(claim["text"])
                and any(n not in expected for n in numbers.findall(claim["text"]))):
            return failed("pixel_conflicting_value")
    return PixelAssessment(status="passed", reason_code="pixel_supported")


def validate_result(inputs, dependencies, result):
    # Formal validity is independent of this narrow pixel check. Its complete
    # input is private evidence, never exposed to either request builder.
    evidence = stages.validate_result(inputs, dependencies, result)
    if inputs.get("event_coverage") is True and inputs["stage"] == "comparison":
        from .synthetic_events import require_both_outcomes
        require_both_outcomes(inputs, evidence.value)
    pins = _check_probe(inputs)
    if inputs["stage"] == "dossier":
        rubric_bytes = RUBRIC.read_bytes()
        if hashlib.sha256(rubric_bytes).hexdigest() != pins.rubric_sha256:
            raise ValueError("trial_probe_changed")
        rubric = json.loads(rubric_bytes)
        assessment = _assess_pixels(evidence.value, pins, rubric)
        return evidence.model_copy(update={
            "pixel_probe_sha256": pins.pixel_sha256,
            "pixel_assessment": assessment,
            "pixel_input": dict(dossier=evidence.value, probe=pins.model_dump(mode="json"), rubric=rubric)})
    return evidence
