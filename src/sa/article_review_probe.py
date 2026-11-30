"""Synthetic, source-bound A+B capability evidence. No article writer or fetcher.

The randomized rubric is private host input, not part of either system prompt.
Stage A must independently read its fact from pixels before B can be built.
"""

from dataclasses import dataclass
from datetime import datetime
import hashlib
import io
import json
import re
import secrets

from PIL import Image, ImageDraw, ImageFont

from src.sa.article_review_decode import RasterDecoder
from src.sa.article_review_decisions import build_comparison_request, validate_comparison
from src.sa.article_review_dossiers import build_dossier_request, validate_dossier
from src.sa.article_review_evidence import (
    ArticleInput, BodyCoverage, FrozenReviewInput, ImageRef, ParagraphRef,
    ReferenceCoverage, ResearchTarget, ReviewScope,
)
from src.sa.article_review_fingerprints import unit_id_for
from src.sa.article_review_images import ImagePreparation, PreparedImage
from src.sa.article_review_route import ReviewUnavailable, review_generation
from src.sa.article_review_budget import effective_output_cap
from src.sa.article_review_completion import CompletionPolicy, initial_request

PROBE_VERSION = 1
PIXELS = 512 * 256


def bitmap(value: int) -> bytes:
    small = Image.new("RGB", (160, 80), "white")
    ImageDraw.Draw(small).multiline_text((10, 10),
        f"Zevora\nUnits shipped\n{value:,}", fill="black", font=ImageFont.load_default(), spacing=8)
    output = io.BytesIO()
    small.resize((512, 256), Image.Resampling.NEAREST).convert("RGBA").save(output, format="PNG")
    return output.getvalue()


@dataclass(frozen=True)
class SyntheticProbe:
    article: ArticleInput
    images: ImagePreparation
    packet: FrozenReviewInput
    expected_value: int

    def dump(self):
        return dict(version=PROBE_VERSION, article=self.article.model_dump(mode="json"),
            images=self.images.model_dump(mode="json"), packet=self.packet.model_dump(mode="json"),
            expected_value=self.expected_value)

    @classmethod
    def restore(cls, value):
        if (set(value) != {"version", "article", "images", "packet", "expected_value"}
                or value["version"] != PROBE_VERSION or type(value["expected_value"]) is not int
                or not 10000 <= value["expected_value"] <= 89999):
            raise ReviewUnavailable("review_probe_changed")
        return cls(ArticleInput.model_validate_json(json.dumps(value["article"])),
            ImagePreparation.model_validate_json(json.dumps(value["images"])),
            FrozenReviewInput.model_validate_json(json.dumps(value["packet"])), value["expected_value"])


def prepare_probe(*, assets, now: datetime, preview_id: str) -> SyntheticProbe:
    value = 10000 + secrets.randbelow(80000)
    data = bitmap(value)
    decoded = RasterDecoder().decode(data, max_pixels=PIXELS)
    body = "The accompanying chart reports a synthetic company's operating metric. Company and measurement details are in the chart."
    url = "https://example.invalid/capability-chart.png"
    observation = dict(status="observed_references_retained", basis="selected_article_dom",
        extractor_version=2, image_storage="remote_references_only", unsupported_embeds=0,
        images=dict(observed=1, retained=1), links=dict(observed=0, retained=0))
    article = ArticleInput(article_id="capability-article", url="https://example.invalid/capability",
        body=body, body_sha256=hashlib.sha256(body.encode()).hexdigest(), title="Synthetic operating chart",
        article_type=None, ticker=None, list_ticker=None, detail_ticker=None, author=None,
        publication_value="2026-11-15", publication_precision="date",
        paragraphs=(ParagraphRef(id="p0", start=0, end=len(body), text=body),),
        images=(ImageRef(id="r0", url=url, caption="Operating chart", paragraph_ids=("p0",)),),
        body_coverage=BodyCoverage(status="available", reason_code=None, assessment_version=1,
            completeness="not_verified"),
        reference_coverage=ReferenceCoverage(complete=False, gaps=("image_pixels_not_read",),
            status="observed_references_retained", image_storage="remote_references_only",
            observation_json=json.dumps(observation)), comment_gaps=("comments_not_included",))
    images = ImagePreparation(article_id=article.article_id, batch_id=preview_id,
        input_sha256=hashlib.sha256(article.model_dump_json().encode()).hexdigest(),
        images=(PreparedImage(ref_id="r0", source_url=url, final_url=url, observed_at=now,
            blob_sha256=assets.put_blob(data), decoded_pixel_sha256=assets.put_blob(decoded.pixels),
            decoder_version=decoded.decoder_version, media_type=decoded.media_type,
            width=decoded.width, height=decoded.height, compressed_bytes=len(data)),),
        body_coverage=article.body_coverage, reference_coverage=article.reference_coverage, gaps=(), complete=True)
    packet = FrozenReviewInput(profile_id=assets.profile_id, source_store_id="synthetic-no-store",
        source_schema_version=13, owner_state="installed",
        scope=ReviewScope(mode="articles", article_ids=(article.article_id,),
            targets=(ResearchTarget(level="market", target_key="industrial-activity"),)),
        identities=(), periods=(), events=(), articles=(article,), stock_links=(),
        background_relations=(), rejections=(), suppressions=(), overrides=(),
        owner_decisions=(), selected_before_images=())
    return SyntheticProbe(article, images, packet, value)


def build_probe_request(probe, route, *, assets, stage, dossier=None):
    generation = review_generation(route, stage=stage, max_output_tokens=effective_output_cap(route))
    if stage == "dossier" and dossier is None:
        return initial_request(build_dossier_request(probe.article, probe.images, assets=assets,
            generation=generation), CompletionPolicy())
    if stage != "comparison" or dossier is None:
        raise ReviewUnavailable("review_probe_stage_invalid")
    request = build_comparison_request(probe.packet,
        unit_id=unit_id_for("article", probe.article.article_id), dossiers=(dossier,), assets=assets)
    request["generation"] = generation
    return initial_request(request, CompletionPolicy())


def _require_pixels(probe, dossier):
    # Inspect the complete integer, not surrounding interpretation. The private
    # dossier retains citations, subjects, caveats and all other claim text.
    expected = "|".join(re.escape(value) for value in (
        str(probe.expected_value), f"{probe.expected_value:,}"))
    number = re.compile(r"(?<![A-Za-z0-9_.,+\-])(?:" + expected + r")(?![A-Za-z0-9_]|[,.][0-9])")
    if not any(number.search(claim.text) for claim in dossier.claims):
        raise ReviewUnavailable("review_probe_pixels_failed")


def validate_probe_result(probe, route, result, *, stage, dossier=None):
    if result.status != "completed" or result.raw_value is None or result.provenance != route.provenance:
        raise ReviewUnavailable("review_probe_result_incomplete")
    if stage == "dossier" and dossier is None:
        value = validate_dossier(result.raw_value, article=probe.article, images=probe.images,
            generation=review_generation(route, stage=stage, max_output_tokens=effective_output_cap(route)))
        _require_pixels(probe, value)
        return value
    if stage != "comparison" or dossier is None:
        raise ReviewUnavailable("review_probe_stage_invalid")
    return validate_comparison(result.raw_value, packet=probe.packet,
        unit_id=unit_id_for("article", probe.article.article_id), dossiers=(dossier,))
