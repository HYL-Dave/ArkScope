"""Read images pinned to this article edition. No network or live feed lookups."""

import base64
import hashlib
import io
import json

from PIL import Image

from src.sa.article_review_dossiers import ArticleDossier
from src.sa.article_review_images import ImagePreparation
from src.sa.article_review_reader import _need, _state_checkpoint
from src.sa.article_review_store import BatchManifest, DossierRecord


def batch_images(evidence, batch_id, article):
    state, _ = _state_checkpoint(evidence.conn, batch_id)
    step = state["steps"].get("dossier:" + article.article_id, {})
    if step.get("state") == "reused":
        from src.sa.article_review_fingerprints import dossier_key
        key = step["cache_key"]
        row = evidence.conn.execute("SELECT output_sha256 FROM sa_article_review_dossiers WHERE cache_key=? AND article_id=?",
                                    (key, article.article_id)).fetchone()
        _need(row is not None, "evidence_unavailable")
        refs = evidence.refs("dossier", key)
        record = DossierRecord.model_validate_json(evidence.blob(refs, row[0]))
        evidence.check_identity(record, digest=row[0], owner_type="dossier", owner_id=key)
        _need(record.article_id == article.article_id and record.output_sha256 == step["output_sha256"], "evidence_unavailable")
        dossier = ArticleDossier.model_validate_json(json.dumps(json.loads(evidence.blob(refs, record.output_sha256))["dossier"]))
        _need(dossier.article_id == article.article_id and key == dossier.dossier_key == dossier_key(article,
              image_versions=dossier.provenance.fingerprint_image_versions, generation=dossier.provenance.generation),
              "evidence_unavailable")
        return refs, dossier.provenance.image_versions
    child = step.get("batch_id")
    if not child:
        return {}, ()
    refs = evidence.refs("batch", child)
    row = evidence.conn.execute("SELECT manifest_sha256 FROM sa_article_review_batches WHERE batch_id=?", (child,)).fetchone()
    _need(row is not None, "evidence_unavailable")
    manifest = BatchManifest.model_validate_json(evidence.blob(refs, row[0]))
    evidence.check_identity(manifest, digest=row[0], owner_type="batch", owner_id=child)
    uid = hashlib.sha256(("dossier:" + article.article_id).encode()).hexdigest()
    unit = next((u for u in manifest.units if u.stage == "dossier" and u.unit_id == uid), None)
    _need(unit is not None, "evidence_unavailable")
    frozen = json.loads(evidence.blob(refs, unit.input.digest))
    _need(frozen["operation"] == "read_article" and frozen["parent_batch_id"] == batch_id
          and frozen["article"] == article.model_dump(mode="json"), "evidence_unavailable")
    return refs, prepared_versions(frozen, article)


def prepared_versions(frozen, article):
    prepared = ImagePreparation.model_validate_json(json.dumps(frozen["images"]))
    _need(prepared.article_id == article.article_id, "evidence_unavailable")
    return tuple(v for v in prepared.images if v.failure_code is None)


def raster(evidence, refs, descriptor):
    digest, w, h = descriptor.decoded_pixel_sha256, descriptor.width, descriptor.height
    _need(refs.get(digest, {}).get("kind") == "image" and w and h and 0 < w * h <= 40_000_000, "evidence_unavailable")
    pixels = evidence.blob(refs, digest)
    _need(len(pixels) == w * h * 4, "evidence_unavailable")
    with Image.frombytes("RGBA", (w, h), pixels) as img, io.BytesIO() as out:
        img.thumbnail((1400, 1400))
        img.save(out, format="PNG")
        return dict(width=w, height=h, png=base64.b64encode(out.getvalue()).decode("ascii"))


def article_images(evidence, refs, article, versions, image_ref):
    saved = {v.ref_id:v for v in versions if refs.get(v.decoded_pixel_sha256, {}).get("kind") == "image"}
    images = []
    for n, i in enumerate(article.images):
        v = saved.get(i.id)
        if v and getattr(v, "source_url", i.url) == i.url:
            # A retry can retain different pixels for the same source URL and body.
            handle = hashlib.sha256(f"{i.id}:{v.decoded_pixel_sha256}:{v.width}:{v.height}".encode()).hexdigest()
            images.append(({"index": n, "ref": handle, "url": i.url, "width": v.width, "height": v.height}, v))
    if image_ref is None:
        return [row for row, _ in images]
    descriptor = next((v for row, v in images if row["ref"] == image_ref), None)
    _need(descriptor is not None, "evidence_unavailable")
    return raster(evidence, refs, descriptor)
