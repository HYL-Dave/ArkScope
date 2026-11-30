"""Explicit real-trial inputs; no source discovery, issuance, or model calls."""

from dataclasses import dataclass
from datetime import datetime, timedelta
import hashlib
import os
import sqlite3
import time

from pydantic import TypeAdapter, model_validator

from src.sa.article_review_batches import comparison_units
from src.sa.article_review_evidence import (
    FrozenReviewInput, OpaqueKey, ReviewRecord, ReviewScope, freeze_review_input,
)
from src.sa.article_review_fingerprints import _project
from src.sa.article_review_images import (
    ImagePreparation, MAX_ARTICLE_BYTES, prepare_article_images,
)

from .contracts import value_digest


MAX_IMAGES_PER_ARTICLE = 20


class CaseSelection(ReviewRecord):
    id: OpaqueKey
    scope: ReviewScope


class RealCase(ReviewRecord):
    id: OpaqueKey
    packet: FrozenReviewInput


@dataclass(frozen=True)
class RealReadApproval:
    reference: str
    source_path: str
    selection_sha256: str
    expires_at: datetime
    purpose: str = "real_source_read"


@dataclass(frozen=True)
class RealImageApproval:
    reference: str
    inventory_sha256: str
    assets_root: str
    batch_id: str
    expires_at: datetime
    max_bytes: int
    purpose: str = "real_image_fetch"


def _absolute_path(value):
    if (type(value) is not str or "\0" in value or not os.path.isabs(value)
            or os.path.normpath(value) != value):
        raise ValueError("trial_real_absolute_path_required")
    return value


def _approval_validity(reference, expires_at, now):
    if type(reference) is not str or not reference.strip() or len(reference) > 128:
        raise ValueError("trial_real_approval_reference_required")
    for value in (expires_at, now):
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("trial_real_aware_time_required")
    if now >= expires_at:
        raise ValueError("trial_real_approval_expired")


def _admission_now(approval, now, started):
    current = now + timedelta(seconds=time.monotonic() - started)
    _approval_validity(approval.reference, approval.expires_at, current)
    return current


def selection_digest(selections, *, profile_id, source_store_id):
    TypeAdapter(OpaqueKey).validate_python(profile_id)
    TypeAdapter(OpaqueKey).validate_python(source_store_id)
    if (type(selections) is not tuple or not selections
            or any(type(value) is not CaseSelection for value in selections)):
        raise ValueError("trial_real_selections_required")
    checked = tuple(CaseSelection.model_validate(value.model_dump()) for value in selections)
    if len({value.id for value in checked}) != len(checked):
        raise ValueError("trial_real_duplicate_case")
    return value_digest(dict(profile_id=profile_id, source_store_id=source_store_id,
                             selections=[value.model_dump(mode="json") for value in checked]))


def freeze_cases(conn, *, selections, profile_id, source_store_id, approval, now):
    started = time.monotonic()
    if type(approval) is not RealReadApproval or approval.purpose != "real_source_read":
        raise ValueError("trial_real_read_approval_required")
    _approval_validity(approval.reference, approval.expires_at, now)
    source_path = _absolute_path(approval.source_path)
    if approval.selection_sha256 != selection_digest(
            selections, profile_id=profile_id, source_store_id=source_store_id):
        raise ValueError("trial_real_read_scope_changed")
    if not isinstance(conn, sqlite3.Connection) or not conn.in_transaction:
        raise ValueError("trial_real_read_transaction_required")
    if conn.execute("PRAGMA query_only").fetchone()[0] != 1:
        raise ValueError("trial_real_query_only_required")
    main = [row[2] for row in conn.execute("PRAGMA database_list") if row[1] == "main"]
    if main != [source_path]:
        raise ValueError("trial_real_source_path_changed")
    frozen = []
    for value in selections:
        _admission_now(approval, now, started)
        frozen.append(RealCase(id=value.id, packet=freeze_review_input(
            conn, scope=value.scope, profile_id=profile_id, source_store_id=source_store_id)))
    frozen = tuple(frozen)
    inventory(frozen)
    return frozen


def _checked_cases(cases):
    if type(cases) is not tuple or not cases or any(type(case) is not RealCase for case in cases):
        raise ValueError("trial_real_cases_required")
    checked = tuple(RealCase.model_validate(case.model_dump()) for case in cases)
    if len({case.id for case in checked}) != len(checked):
        raise ValueError("trial_real_duplicate_case")
    source = (checked[0].packet.profile_id, checked[0].packet.source_store_id)
    articles, units = {}, 0
    for case in checked:
        packet = case.packet
        if (packet.profile_id, packet.source_store_id) != source:
            raise ValueError("trial_real_source_mismatch")
        if len({article.article_id for article in packet.articles}) != len(packet.articles):
            raise ValueError("trial_real_duplicate_article")
        for article in packet.articles:
            previous = articles.get(article.article_id)
            if previous is not None and previous.model_dump_json() != article.model_dump_json():
                raise ValueError("trial_real_shared_article_changed")
            articles[article.article_id] = article
        selected = comparison_units(packet)
        if not selected or len(set(selected)) != len(selected):
            raise ValueError("trial_real_units_invalid")
        for unit_id in selected:
            _project(packet, unit_id)
        units += len(selected)
    return checked, articles, units


def inventory(cases):
    checked, articles, units = _checked_cases(cases)
    return dict(cases=len(checked), articles=len(articles), units=units,
        sha256=value_digest([case.model_dump(mode="json") for case in checked]),
        profile_id=checked[0].packet.profile_id, source_store_id=checked[0].packet.source_store_id,
        max_images_per_article=max((len(article.images) for article in articles.values()), default=0))


class PreparedRealInput(ReviewRecord):
    cases: tuple[RealCase, ...]
    images: tuple[ImagePreparation, ...]
    assets_root: str
    profile_id: OpaqueKey

    @model_validator(mode="after")
    def exact_preparation(self):
        checked, articles, _ = _checked_cases(self.cases)
        _absolute_path(self.assets_root)
        if self.profile_id != checked[0].packet.profile_id:
            raise ValueError("trial_real_asset_profile_mismatch")
        preparations = tuple(ImagePreparation.model_validate(image.model_dump()) for image in self.images)
        by_id = {image.article_id: image for image in preparations}
        if len(by_id) != len(preparations) or set(by_id) != set(articles):
            raise ValueError("trial_real_preparation_inventory_mismatch")
        for article_id, article in articles.items():
            if len(article.images) > MAX_IMAGES_PER_ARTICLE:
                raise ValueError("trial_real_image_count_limit")
            prepared = by_id[article_id]
            if (prepared.input_sha256 != hashlib.sha256(article.model_dump_json().encode()).hexdigest()
                    or prepared.body_coverage != article.body_coverage
                    or prepared.reference_coverage != article.reference_coverage
                    or tuple((image.ref_id, image.source_url) for image in prepared.images)
                       != tuple((ref.id, ref.url) for ref in article.images)):
                raise ValueError("trial_real_preparation_source_mismatch")
        return self


def prepare_images(cases, *, assets, approval, transport, decoder, now):
    started = time.monotonic()
    if type(approval) is not RealImageApproval or approval.purpose != "real_image_fetch":
        raise ValueError("trial_real_image_approval_required")
    _approval_validity(approval.reference, approval.expires_at, now)
    destination = _absolute_path(approval.assets_root)
    TypeAdapter(OpaqueKey).validate_python(approval.batch_id)
    if type(approval.max_bytes) is not int or not 0 < approval.max_bytes <= MAX_ARTICLE_BYTES:
        raise ValueError("trial_real_image_byte_limit_required")
    counted = inventory(cases)
    if approval.inventory_sha256 != counted["sha256"]:
        raise ValueError("trial_real_image_scope_changed")
    if str(assets.root) != destination or assets.profile_id != counted["profile_id"]:
        raise ValueError("trial_real_image_destination_changed")
    if counted["max_images_per_article"] > MAX_IMAGES_PER_ARTICLE:
        raise ValueError("trial_real_image_count_limit")
    checked, articles, _ = _checked_cases(cases)
    preparations = []
    for article_id in sorted(articles):
        article = articles[article_id]
        authorization = dict(schema_version=1, profile_id=assets.profile_id, batch_id=approval.batch_id,
            article_id=article_id, input_sha256=hashlib.sha256(article.model_dump_json().encode()).hexdigest(),
            operation="fresh", expires_at=approval.expires_at, max_bytes=approval.max_bytes)
        admitted_at = _admission_now(approval, now, started)
        preparations.append(prepare_article_images(article, authorization=authorization, assets=assets,
                                                   transport=transport, decoder=decoder, now=admitted_at))
    return PreparedRealInput(cases=checked, images=tuple(preparations),
                             assets_root=str(assets.root), profile_id=assets.profile_id)
