"""Resolve compact answer references against the input of that exact attempt."""

import hashlib
import json
import re

from src.sa.article_reader_images import article_images, prepared_versions, raster
from src.sa.article_review_comparison_delivery import answer_reference_index
from src.sa.article_review_decisions import _context
from src.sa.article_review_dossiers import ArticleDossier
from src.sa.article_review_evidence import ArticleInput, FrozenReviewInput
from src.sa.article_review_images import ImagePreparation
from src.sa.article_review_reader import _need
from src.sa.article_review_reader_origin import frozen_stamp


def _item(items, predicate):
    item = next((v for v in items if predicate(v)), None)
    _need(item is not None, "evidence_unavailable")
    return item


def answer_source(evidence, refs, frozen, unit, ref, *, article_body=False, with_origins=False, image_ref=None):
    _need(ref is None or isinstance(ref, str) and re.fullmatch(r"(?:cite-|clm-|p|i)[1-9][0-9]{0,6}", ref), "parameters_invalid")
    paragraph_id = image_id = descriptor = citation = claim = None
    related = ()
    if frozen["operation"] == "apply_relationships":
        _need(frozen["unit_id"] == unit.unit_id and unit.stage == "comparison", "evidence_unavailable")
        packet = FrozenReviewInput.model_validate_json(json.dumps(frozen["packet"]))
        dossiers = []
        for digest in frozen["dossier_digests"]:
            _need(refs.get(digest, {}).get("kind") == "dossier", "evidence_unavailable")
            dossiers.append(ArticleDossier.model_validate_json(evidence.blob(refs, digest)))
        _, _, articles, ordered, *_ = _context(packet, unit.unit_id, tuple(dossiers))
        citations, _, _, claims, _, links = answer_reference_index(ordered)
        if ref is None:
            ids = [*citations, *claims]
            return (ids, [frozen_stamp(a) for a in articles]) if with_origins else ids
        if ref in claims:
            aid, claim = claims[ref]
            related = links[ref]
        else:
            _need(ref in citations, "evidence_unavailable")
            aid, citation = citations[ref]
            if citation.kind == "paragraph":
                paragraph_id = citation.paragraph_id
            else:
                image_id = citation.ref_id
                dossier = _item(ordered, lambda d: d.article_id == aid)
                descriptor = _item(dossier.provenance.image_versions, lambda v: v.ref_id == image_id)
        article = _item(articles, lambda a: a.article_id == aid)
    else:
        _need(frozen["operation"] == "read_article" and unit.stage == "dossier", "evidence_unavailable")
        article = ArticleInput.model_validate_json(json.dumps(frozen["article"]))
        _need(hashlib.sha256(("dossier:" + article.article_id).encode()).hexdigest() == unit.unit_id
              and hashlib.sha256(article.body.encode()).hexdigest() == article.body_sha256, "evidence_unavailable")
        if ref is None:
            prepared = ImagePreparation.model_validate_json(json.dumps(frozen["images"]))
            _need(prepared.article_id == article.article_id, "evidence_unavailable")
            saved = {v.ref_id for v in prepared.images if v.failure_code is None}
            ids = [*(f"p{i}" for i in range(1, len(article.paragraphs)+1)),
                   *(f"i{i}" for i,v in enumerate(article.images,1) if v.id in saved)]
            return (ids, [frozen_stamp(article)]) if with_origins else ids
        _need(ref.startswith(("i", "p")), "evidence_unavailable")
        index = int(ref[1:]) - 1
        array = article.images if ref.startswith("i") else article.paragraphs
        _need(0 <= index < len(array), "evidence_unavailable")
        if ref.startswith("p"):
            paragraph_id = array[index].id
        else:
            image_id = array[index].id
            prepared = ImagePreparation.model_validate_json(json.dumps(frozen["images"]))
            _need(prepared.article_id == article.article_id, "evidence_unavailable")
            descriptor = _item(prepared.images, lambda v: v.ref_id == image_id and v.failure_code is None)
    result = dict(ref=ref, article_id=article.article_id, title=article.title, url=article.url,
                  published_at=frozen_stamp(article)["published"])
    if article_body:
        _need(hashlib.sha256(article.body.encode()).hexdigest() == article.body_sha256, "evidence_unavailable")
        try:
            versions = (prepared_versions(frozen, article) if unit.stage == "dossier" else
                        _item(ordered, lambda d: d.article_id == article.article_id).provenance.image_versions)
            images = article_images(evidence, refs, article, versions, image_ref)
        except (ValueError, TypeError, KeyError, OSError):
            if image_ref is not None:
                raise
            images = []
        if image_ref is not None:
            return images
        return dict(article_id=article.article_id, title=article.title, url=article.url,
                    published_date=result["published_at"], body_sha256=article.body_sha256,
                    body_markdown=article.body, images=images)
    if claim is not None:
        return dict(result, kind="claim", text=claim.text, related=related)
    if paragraph_id:
        p = _item(article.paragraphs, lambda p: p.id == paragraph_id)
        _need(article.body[p.start:p.end] == p.text, "evidence_unavailable")
        start, end = (citation.start - p.start, citation.end - p.start) if citation else (0, len(p.text))
        _need(0 <= start < end <= len(p.text) and (not citation or p.text[start:end] == citation.quote), "evidence_unavailable")
        return dict(result, kind="paragraph", before=p.text[:start], quote=p.text[start:end], after=p.text[end:])
    image = _item(article.images, lambda i: i.id == image_id)
    return dict(result, kind="image", text=image.caption, **raster(evidence, refs, descriptor))
