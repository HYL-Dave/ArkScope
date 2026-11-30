"""Quote-only Stage A delivery; identity and coordinates belong to the host."""

from copy import deepcopy
import hashlib
import json
from typing import Annotated, Literal

from jsonschema import Draft202012Validator, ValidationError as SchemaError
from pydantic import Field, StringConstraints, ValidationError as ModelError

from src.sa import article_review_dossiers as canonical
from src.sa import article_review_diagnostics as diagnostics
from src.sa.article_review_delivery_errors import DeliveryError, boundary, validation_location
from src.sa.article_review_delivery_quote import ApproximateQuoteMatcher, find_quote_spans, normalize_quote


ParagraphRef = Annotated[str, StringConstraints(strict=True, pattern=r"^p[1-9][0-9]*$")]
ImageRef = Annotated[str, StringConstraints(strict=True, pattern=r"^i[1-9][0-9]*$")]
_boundary = boundary(DeliveryError, invalid_code="delivery_schema_invalid", schema_code="delivery_schema_invalid")


class ParagraphQuote(canonical._Closed):
    kind: Literal["paragraph"]
    paragraph_id: ParagraphRef
    quote: Annotated[str, StringConstraints(strict=True, min_length=1)]


class ImageReference(canonical._Closed):
    kind: Literal["image"]
    ref_id: ImageRef


Citation = Annotated[ParagraphQuote | ImageReference, Field(discriminator="kind")]


class Claim(canonical.DossierClaim):
    evidence: Annotated[tuple[Citation, ...], Field(min_length=1, max_length=16)]


class Coverage(canonical.ResultCoverage):
    paragraph_ids: tuple[ParagraphRef, ...]
    image_ref_ids: tuple[ImageRef, ...]


class DossierDelivery(canonical._Closed):
    kinds: Annotated[tuple[canonical.ArticleKind, ...], Field(min_length=1, max_length=7)]
    named_subjects: Annotated[tuple[canonical.NamedSubject, ...], Field(max_length=32)]
    claims: Annotated[tuple[Claim, ...], Field(max_length=64)]
    coverage: Coverage


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


class Index:
    @boundary(DeliveryError, invalid_code="delivery_context_invalid", schema_code="delivery_context_invalid")
    def __init__(self, content):
        try:
            payload = json.loads(content[0]["text"])
            source = payload["article"]
            self.article_id = source["article_id"]
            self.version = payload["source_version_sha256"]
            body = source["body"]
            self._body = body
            self._approximate_quotes = ApproximateQuoteMatcher()
            if hashlib.sha256(body.encode()).hexdigest() != source["body_sha256"]:
                raise ValueError
            self.paragraphs = {}
            for paragraph in source["paragraphs"]:
                start, end = paragraph["start"], paragraph["end"]
                if (paragraph["id"] in self.paragraphs or type(start) is not int or type(end) is not int
                        or not 0 <= start < end <= len(body) or body[start:end] != paragraph["text"]):
                    raise ValueError
                self.paragraphs[paragraph["id"]] = deepcopy(paragraph)
            self.images = {}
            self.paragraph_refs = {key: f"p{i}" for i, key in enumerate(self.paragraphs, 1)}
            self.image_refs = {ref["id"]: f"i{i}" for i, ref in enumerate(source["images"], 1)}
            if len(self.image_refs) != len(source["images"]):
                raise ValueError
            refs = set(self.image_refs)
            self.original_paragraphs = {ref: key for key, ref in self.paragraph_refs.items()}
            self.original_images = {ref: key for key, ref in self.image_refs.items()}
            supplied = {block["ref_id"] for block in content if block["type"] == "image"}
            for block in content[1:]:
                if block["type"] != "text":
                    continue
                metadata = json.loads(block["text"])
                if metadata["status"] != "available":
                    continue
                version = canonical.ImageVersion.model_validate(metadata["image_version"]).model_dump(mode="json")
                ref = version["ref_id"]
                if (ref in self.images or ref not in refs or ref not in supplied
                        or ref != metadata["image_reference"]["id"]):
                    raise ValueError
                self.images[ref] = version
            if supplied != set(self.images):
                raise ValueError
        except (KeyError, IndexError, TypeError, ValueError):
            raise DeliveryError("delivery_context_invalid") from None

    def original(self, ref, *, image=False, location=()):
        mapping = self.original_images if image else self.original_paragraphs
        original = mapping.get(ref)
        if original is None or image and original not in self.images:
            raise DeliveryError("delivery_reference_invalid", diagnostic_location=location,
                                diagnostic_reference_kind="image" if image else "paragraph")
        return original

    def citation(self, value, location=()):
        if value["kind"] == "image":
            original = self.original(value["ref_id"], image=True, location=(*location, "ref_id"))
            return dict(kind="image", source_version_sha256=self.version,
                        **deepcopy(self.images[original]))
        original = self.original(value["paragraph_id"], location=(*location, "paragraph_id"))
        paragraph = self.paragraphs[original]
        quote = value["quote"]
        offset = paragraph["text"].find(quote)
        if offset < 0:
            paragraph, quote, offset = self.recover_quote(paragraph, quote, location)
        # Search from the next codepoint, including overlapping occurrences.
        elif paragraph["text"].find(quote, offset + 1) >= 0:
            raise DeliveryError("delivery_quote_ambiguous", diagnostic_location=(*location, "quote"),
                                diagnostic_reference_kind="paragraph")
        start = paragraph["start"] + offset
        return dict(kind="paragraph", source_version_sha256=self.version,
                    paragraph_id=paragraph["id"], quote=quote, start=start, end=start + len(quote))

    def recover_quote(self, paragraph, quote, location):
        normalized = normalize_quote(quote)
        matches = []
        if normalized:
            matches = [(paragraph, span) for span in find_quote_spans(paragraph["text"], normalized)]
            # Quotation sentence casing is not a new word. Preserve source text
            # and offsets; do not case-fold acronyms or alter the rest of a quote.
            if (not matches and len(normalized) >= 2
                    and normalized[:2].isascii() and normalized[0].isalpha()
                    and normalized[1].islower()):
                variant = normalized[0].swapcase() + normalized[1:]
                variants = find_quote_spans(paragraph["text"], variant)
                if len(variants) > 1:
                    raise DeliveryError("delivery_quote_ambiguous", diagnostic_location=(*location, "quote"),
                                        diagnostic_reference_kind="paragraph")
                if len(variants) == 1 and variants[0] is not None:
                    start, end = variants[0]
                    diagnostics.observe_correction("citation_approximate", location)
                    return paragraph, paragraph["text"][start:end], start
            if not matches and len(normalized) >= 20:
                for other in self.paragraphs.values():
                    if other["id"] == paragraph["id"]:
                        continue
                    matches.extend((other, span) for span in find_quote_spans(other["text"], normalized))
                    if len(matches) > 1:
                        break
        if not matches and normalized:
            return self.recover_approximate_quote(paragraph, normalized, location)
        if len(matches) != 1 or matches[0][1] is None:
            code = "delivery_quote_ambiguous" if len(matches) > 1 else "delivery_quote_missing"
            raise DeliveryError(code, diagnostic_location=(*location, "quote"),
                                diagnostic_reference_kind="paragraph")
        matched, (start, end) = matches[0]
        kind = "citation_normalized" if matched["id"] == paragraph["id"] else "citation_retargeted"
        diagnostics.observe_correction(kind, location)
        return matched, matched["text"][start:end], start

    def recover_approximate_quote(self, paragraph, normalized, location):
        text, base, breaks = paragraph["text"], paragraph["start"], []
        eligible = [paragraph]
        if len(normalized) >= 20:
            # The full body includes unindexed text, but no candidate may stitch
            # paragraphs. Overlaps or too many ranges make uniqueness unprovable.
            if len(self.paragraphs) > 256:
                eligible = []
            else:
                eligible = sorted(self.paragraphs.values(), key=lambda p: p["start"])
                if any(a["end"] > b["start"] for a, b in zip(eligible, eligible[1:])):
                    eligible = []
            breaks = [edge for p in eligible for edge in (p["start"], p["end"])]
            text, base = self._body, 0
        spans = self._approximate_quotes.find_spans(text, normalized, breaks=breaks) if eligible else [None]
        if len(spans) == 1 and spans[0] is not None:
            start, end = (base + offset for offset in spans[0])
            targets = [p for p in eligible if p["start"] <= start < end <= p["end"]]
            if len(targets) == 1:
                matched = targets[0]
                offset = start - matched["start"]
                diagnostics.observe_correction("citation_approximate", location)
                return matched, matched["text"][offset:end - matched["start"]], offset
        code = "delivery_quote_ambiguous" if len(spans) > 1 else "delivery_quote_missing"
        raise DeliveryError(code, diagnostic_location=(*location, "quote"),
                            diagnostic_reference_kind="paragraph")


@boundary(DeliveryError, invalid_code="delivery_context_invalid", schema_code="delivery_context_invalid")
def project(content):
    """Detach and remap source references without changing text, pixels or provenance."""
    index = Index(content)
    result = deepcopy(content)
    payload = json.loads(result[0]["text"])

    def image_reference(ref):
        ref["id"] = index.image_refs[ref["id"]]
        ref["paragraph_ids"] = [index.paragraph_refs[key] for key in ref["paragraph_ids"]]

    for paragraph in payload["article"]["paragraphs"]:
        paragraph["id"] = index.paragraph_refs[paragraph["id"]]
    for ref in payload["article"]["images"]:
        image_reference(ref)
    # These structured host gap codes embed a source reference, unlike article text.
    payload["gaps"] = [
        "image_unavailable:" + index.image_refs[gap.removeprefix("image_unavailable:")]
        if gap.startswith("image_unavailable:") and gap.removeprefix("image_unavailable:") in index.image_refs
        else gap for gap in payload["gaps"]]
    result[0]["text"] = _json(payload)
    for block in result[1:]:
        if block["type"] == "image":
            block["ref_id"] = index.image_refs[block["ref_id"]]
        elif block["type"] == "text":
            metadata = json.loads(block["text"])
            image_reference(metadata["image_reference"])
            if metadata["image_version"] is not None:
                version = metadata["image_version"]
                version["ref_id"] = index.image_refs[version["ref_id"]]
            block["text"] = _json(metadata)
    return result


@_boundary
def decode(value, content):
    """Reconstruct only deterministic fields; never repair model-owned values."""
    index = Index(content)
    try:
        encoded = _json(value)
        if len(encoded.encode()) > canonical.MAX_DOSSIER_BYTES:
            raise DeliveryError("delivery_wire_limit")
        Draft202012Validator(DossierDelivery.model_json_schema()).validate(value)
        DossierDelivery.model_validate_json(encoded)
    except (SchemaError, ModelError) as exc:
        raise DeliveryError("delivery_schema_invalid", diagnostic_location=validation_location(exc)) from None
    result = deepcopy(value)
    for i, claim in enumerate(result["claims"]):
        claim["evidence"] = [index.citation(citation, ("claims", i, "evidence", j))
                             for j, citation in enumerate(claim["evidence"])]
    for field in ("paragraph_ids", "image_ref_ids"):
        result["coverage"][field] = [index.original(ref, image=field == "image_ref_ids",
            location=("coverage", field, i)) for i, ref in enumerate(result["coverage"][field])]
    result.update(schema_version=int(canonical.SCHEMA_VERSION), article_id=index.article_id,
                  source_version_sha256=index.version)
    encoded = _json(result)
    if len(encoded.encode()) > canonical.MAX_DOSSIER_BYTES:
        raise DeliveryError("delivery_expanded_limit")
    try:
        Draft202012Validator(canonical.DossierResult.model_json_schema()).validate(result)
        canonical.DossierResult.model_validate_json(encoded)
    except (SchemaError, ModelError) as exc:
        raise DeliveryError("delivery_canonical_invalid", diagnostic_location=validation_location(exc)) from None
    return result


@_boundary
def encode(value, content):
    """Inverse for offline fixtures; reject any lossy or ambiguous source match."""
    canonical.DossierResult.model_validate_json(_json(value))
    index = Index(content)
    result = {key: deepcopy(value[key]) for key in ("kinds", "named_subjects", "claims", "coverage")}
    for claim in result["claims"]:
        claim["evidence"] = [
            dict(kind="paragraph", paragraph_id=index.paragraph_refs[citation["paragraph_id"]], quote=citation["quote"])
            if citation["kind"] == "paragraph" else
            dict(kind="image", ref_id=index.image_refs[citation["ref_id"]])
            for citation in claim["evidence"]
        ]
    result["coverage"]["paragraph_ids"] = [index.paragraph_refs[key] for key in result["coverage"]["paragraph_ids"]]
    result["coverage"]["image_ref_ids"] = [index.image_refs[key] for key in result["coverage"]["image_ref_ids"]]
    if decode(result, content) != value:
        raise DeliveryError("delivery_canonical_invalid")
    return result
