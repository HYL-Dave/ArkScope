"""Independent semantic cache keys and apply fences; no IO or write authority.

Stage A is article-only: context is not an accepted generation parameter.
Stage B's closed envelope is {packet: FrozenReviewInput.model_dump(), unit_id}.
Dossier hashes align with the scoped articles sorted by article_id, not with
candidate ranking. Candidate ranking is independently retained in the fence.

Event unit IDs are EventKey.event_id. Other IDs name explicit selections, using
article_units for per-target comparisons and unit_id_for otherwise.
Image versions describe observed bytes, never URL freshness.
Missing versions mean unread pixels; a fingerprint does not authorize applying.
"""

from __future__ import annotations

import hashlib
import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter

from src.sa.article_review_evidence import ArticleInput, FrozenReviewInput, OpaqueKey, ResearchTarget


Digest = Annotated[str, StringConstraints(strict=True, pattern=r"^[0-9a-f]{64}$")]
Label = Annotated[str, StringConstraints(strict=True, min_length=1, max_length=160,
                                       pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:/-]*$")]
_KEY_ADAPTER = TypeAdapter(OpaqueKey)
_DIGEST_ADAPTER = TypeAdapter(Digest)


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False)


class _Parameters(_Closed):
    max_output_tokens: Annotated[int, Field(gt=0)]
    max_budget_usd: Annotated[float, Field(gt=0)] | None = None
    effort: Literal["none", "minimal", "low", "medium", "high", "xhigh", "max"] | None = None
    temperature: Annotated[float, Field(ge=0, le=2)] | None = None
    top_p: Annotated[float, Field(ge=0, le=1)] | None = None
    seed: int | None = None
    stop: tuple[str, ...] | None = None
    presence_penalty: Annotated[float, Field(ge=-2, le=2)] | None = None
    frequency_penalty: Annotated[float, Field(ge=-2, le=2)] | None = None


class _Generation(_Closed):
    provider: Label
    model: Label
    auth_mode: Literal["api_key", "oauth", "none"]
    # An owner's opaque reference ID, never credential material or a path.
    credential_reference: OpaqueKey | None
    adapter_version: Label
    sdk_package: Label | None = None
    sdk_version: Label | None = None
    prompt_version: Label
    schema_version: Label
    validator_version: Label
    parameters: _Parameters


class _ImageVersion(_Closed):
    ref_id: OpaqueKey
    blob_sha256: Digest
    decoded_pixel_sha256: Digest
    decoder_version: Label


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def _hash(domain, value):
    return hashlib.sha256(_json([domain, value]).encode("utf-8")).hexdigest()


def _fields(data, names):
    return {name: data[name] for name in names.split() if name in data}


def _generation(value):
    record = _Generation.model_validate(value)
    if (record.auth_mode == "none") != (record.credential_reference is None):
        raise ValueError("auth mode requires a matching credential reference")
    if (record.sdk_package is None) != (record.sdk_version is None):
        raise ValueError("SDK provenance requires both package and version")
    # Omitted parameters and explicit null are distinct sent requests.
    return record.model_dump(exclude_unset=True)


def reuse_generation(value):
    """Keep every execution contract except the incidental SDK release."""
    generation = _generation(value)
    generation.pop("sdk_version", None)
    return generation


def _images(values, articles):
    if not isinstance(values, tuple):
        raise ValueError("image_versions must be a tuple")
    refs = {ref.id for article in articles for ref in article.images}
    result = {}
    for value in values:
        version = _ImageVersion.model_validate(value).model_dump()
        ref = version["ref_id"]
        if ref not in refs or ref in result:
            raise ValueError("unknown or duplicate image reference")
        result[ref] = version
    return [result[key] for key in sorted(result)]


def _article(article):
    result = _fields(article.model_dump(),
        "schema_version article_id url body body_sha256 title article_type ticker list_ticker "
        "detail_ticker author publication_value publication_precision paragraphs images body_coverage")
    coverage = article.reference_coverage
    observation = json.loads(coverage.observation_json)
    result["reference_coverage"] = _fields(coverage.model_dump(),
        "schema_version complete gaps status image_storage")
    result["reference_coverage"]["observation"] = _fields(observation,
        "status reason_code basis extractor_version image_storage unsupported_embeds")
    for name in ("links", "images"):
        if name in observation:
            result["reference_coverage"]["observation"][name] = _fields(observation[name], "observed retained")
    return result


def dossier_key(article: ArticleInput, *, image_versions: tuple[dict, ...], generation: dict) -> str:
    """Hash complete retained article semantics, observed images and sent route."""
    article = ArticleInput.model_validate(article.model_dump())
    return _hash("sa-review-dossier-v2", dict(article=_article(article),
        image_versions=_images(image_versions, (article,)), generation=reuse_generation(generation)))


def unit_id_for(kind: str, key: str) -> str:
    """Canonical ID for a selected article, stock_link or background_relation."""
    if kind not in {"article", "stock_link", "background_relation"}:
        raise ValueError("event IDs come from EventKey.event_id; unknown unit kind")
    _KEY_ADAPTER.validate_python(key)
    return hashlib.sha256(_json(["sa-review-unit-v1", kind, key]).encode("utf-8")).hexdigest()


def article_units(scope):
    """Separate independent stock targets; the article dossier stays shared."""
    if sum(t.level == "stock" for t in scope.targets) > 1:
        return tuple((_hash("sa-review-article-target-unit-v1", [aid, target.model_dump(mode="json")]),
                      aid, (target,)) for target in scope.targets for aid in scope.article_ids)
    return tuple((unit_id_for("article", aid), aid, scope.targets) for aid in scope.article_ids)


# Lossless source rows are NOT fingerprint inputs. These are semantic allowlists.
_ROW_FIELDS = {
    "sa_holding_periods": "period_id security_key state entry_date exit_date precision source tranche_ids boundary_reasons",
    "sa_holding_period_members": "lineage_ids security_key picked_date closed_dates current terminal identity_tranche_key",
    "sa_portfolio_period_state": "lineage_ids security_key state reason_code",
    "sa_pick_article_links": "link_id lineage_id article_id role event_anchor_date link_source evidence_codes supersedes_link_id revoked_at relationship_kind period_id",
    "sa_article_link_provenance": "link_id model_decision_id human_decision_id",
    "sa_pick_article_decisions": "decision_id lineage_id article_id role event_anchor_date decision reason_code",
    "sa_article_background_relations": "relation_id article_id level target_key identity_id period_id tier reason keypoints "
        "paragraph_refs image_version_refs model_decision_id source_version_sha256 human_decision_id supersedes_relation_id revoked_at",
    "sa_article_review_suppressions": "suppression_id scope article_id level target_key identity_id period_id kind role subtype "
        "event_id source_version_sha256 blocks_stock_promotion actor decision_id released_at",
    "sa_article_focus_overrides": "override_id period_id slot article_id explicit_none actor revision released_at",
    "sa_article_review_decisions": "decision_id unit_id decision_key schema_version origin output_json output_sha256 logical_action_sha256 "
        "human_accepted_at supersedes_decision_id revoked_at",
}


def _row(row):
    if row.table not in _ROW_FIELDS:
        raise ValueError("unsupported semantic row table")
    data = _fields(row.data, _ROW_FIELDS[row.table])
    for field in ("revoked_at", "released_at", "human_accepted_at"):
        if field in data:
            data[field] = data[field] is not None
    for field in ("evidence_codes", "output_json"):
        if field in data and isinstance(data[field], str):
            data[field] = json.loads(data[field])
    return dict(table=row.table, key=row.key, data=data)


def _rows(rows):
    return sorted((_row(row) for row in rows), key=lambda row: (row["table"], row["key"], _json(row["data"])))


def _project(packet, unit_id):
    """Select a unit before projecting fields; batch neighbors cannot drift it."""
    _DIGEST_ADAPTER.validate_python(unit_id)
    scope = packet.scope
    selected = []
    for event in packet.events:
        if event.key in scope.event_keys and event.event_id == unit_id:
            if event.event_id != event.key.event_id:
                raise ValueError("noncanonical event ID")
            selected.append(("event", event))
    unit_targets = None
    for uid, aid, targets in article_units(scope):
        if uid == unit_id:
            selected.extend(("article", a) for a in packet.articles if a.article_id == aid)
            unit_targets = targets
    for kind, keys, records, id_field in (
        ("stock_link", scope.link_ids, packet.stock_links, "link_id"),
        ("background_relation", scope.background_relation_ids, packet.background_relations, "key"),
    ):
        for key in keys:
            if unit_id_for(kind, key) == unit_id:
                selected.extend((kind, row) for row in records if getattr(row, id_field) == key)
    if len(selected) != 1:
        raise ValueError("unit must resolve to exactly one explicit selection")
    kind, root = selected[0]
    event = root if kind == "event" else None
    aids, pids = set(), set()
    targets = list(unit_targets if unit_targets is not None else scope.targets)
    split_article = kind == "article" and unit_id != unit_id_for("article", root.article_id)
    if kind in {"event", "stock_link"}:
        pid = event.key.period_id if event else root.period_id
        own = next((p for p in packet.periods if p.period_id == pid), None)
        targets = [t for t in targets if t.level != "stock" or own is not None
                   and t.identity_id == own.identity_id and t.period_id in (None, own.period_id)]
        if own is not None and not any(t.level == "stock" for t in targets):
            targets.append(ResearchTarget(level="stock", target_key=own.identity_id,
                identity_id=own.identity_id, period_id=own.period_id))
    elif kind == "background_relation":
        own = ResearchTarget(**{key: root.data[key] for key in
                               ("level", "target_key", "identity_id", "period_id")})
        targets = [own] if root.data.get("revoked_at") is None else []

    def scoped_period(pid):
        return not split_article or any(p.period_id == pid and any(t.level == "stock"
            and t.identity_id == p.identity_id and t.period_id in (None, pid) for t in targets)
            for p in packet.periods)
    if event:
        aids.update(event.candidate_article_ids)
        pids.add(event.key.period_id)
    elif kind == "article":
        aids.add(root.article_id)
        pids.update(link.period_id for link in packet.stock_links
                    if link.article_id in aids and link.period_id and scoped_period(link.period_id))
        for relation in packet.background_relations:
            data = relation.data
            if str(data.get("article_id")) in aids and data.get("identity_id") and data.get("revoked_at") is None:
                pids.update(p.period_id for p in packet.periods if scoped_period(p.period_id) and p.identity_id == data["identity_id"]
                            and (data.get("period_id") is None or p.period_id == data["period_id"]))
    elif kind == "stock_link":
        aids.add(root.article_id)
        if root.period_id:
            pids.add(root.period_id)
    else:
        data = root.data
        aids.add(str(data["article_id"]))
        if data.get("period_id") and data.get("revoked_at") is None:
            pids.add(data["period_id"])
    for target in targets:
        if target.period_id:
            pids.add(target.period_id)
        elif target.identity_id:
            pids.update(p.period_id for p in packet.periods if p.identity_id == target.identity_id)
    if (kind == "background_relation" and root.data.get("identity_id") and not root.data.get("period_id")
            and root.data.get("revoked_at") is None):
        pids.update(p.period_id for p in packet.periods if p.identity_id == root.data["identity_id"])
    periods = [p for p in packet.periods if p.period_id in pids]
    if pids != {p.period_id for p in periods}:
        raise ValueError("missing scoped period")
    lids = {lid for p in periods for t in p.tranches for lid in t.data.get("lineage_ids", ())}
    if kind == "stock_link":
        lids.add(root.lineage_id)
    identities = {p.identity_id for p in periods}
    target_pairs = {(t.level, t.target_key) for t in targets}
    target_pairs.update(("stock", identity) for identity in identities)
    if kind == "background_relation":
        target_pairs.add((root.data.get("level"), root.data.get("target_key")))

    event_roles = {event.key.role} if event else set()
    event_ids = {event.event_id} if event else set()
    if event:
        from src.sa.portfolio_action_roles import portfolio_action, action_aliases
        own = next(p for p in periods if p.period_id == event.key.period_id)
        for tranche in own.tranches:
            if event.key.lineage_id not in tranche.data.get("lineage_ids", ()):
                continue
            action = portfolio_action(own.facts.data, tranche.data, event.key.event_anchor_date, role=event.key.role)
            if action:
                event_roles = action_aliases(*action)
                event_ids.update(event.key.model_copy(update={"role": role}).event_id for role in event_roles)

    def contextual(row):
        data = row.data
        if data.get("article_id") is not None and str(data["article_id"]) not in aids:
            return False
        # Inactive evidence still fences audit changes, without admitting its
        # former identity/period as current authority or new stock membership.
        inactive = data.get("revoked_at") is not None or data.get("released_at") is not None
        if inactive and (kind == "article" and not split_article or row is root):
            return True
        historical_period = inactive and data.get("period_id") in pids
        if data.get("period_id") is not None and data["period_id"] not in pids:
            return False
        if data.get("identity_id") is not None and data["identity_id"] not in identities and not historical_period:
            return False
        if data.get("event_id") is not None and data["event_id"] not in event_ids:
            return False
        # Article classification must see existing relations even before targets
        # are supplied, but an event never imports a different target's authority.
        if (kind != "article" or split_article) and data.get("target_key") is not None and (
                data.get("level"), data["target_key"]) not in target_pairs:
            return row is root or historical_period
        return bool(data.get("article_id") is not None or data.get("period_id") in pids
                    or data.get("identity_id") in identities
                    or (data.get("level"), data.get("target_key")) in target_pairs
                    or data.get("scope") in {"global", "profile"})

    links = [link for link in packet.stock_links if link.period_id in pids
             or link.lineage_id in lids or (kind == "article" and link.article_id in aids
                                           and scoped_period(link.period_id))]
    backgrounds = [row for row in packet.background_relations if contextual(row)]
    suppressions = [row for row in packet.suppressions if contextual(row)]
    overrides = [row for row in packet.overrides if row.data.get("period_id") in pids]
    rejections = []
    for row in packet.rejections:
        data = row.data
        if event:
            relevant = (data.get("lineage_id"), data.get("event_anchor_date")) == (
                event.key.lineage_id, event.key.event_anchor_date) and data.get("role") in event_roles
        else:
            relevant = data.get("lineage_id") in lids and str(data.get("article_id")) in aids
        if relevant:
            rejections.append(row)
    authority = [*backgrounds, *suppressions, *overrides, *(link.provenance for link in links if link.provenance)]
    decision_ids = {str(row.data[field]) for row in authority
        for field in ("model_decision_id", "human_decision_id", "decision_id") if row.data.get(field)}
    decisions = [row for row in packet.owner_decisions if row.key in decision_ids]
    if decision_ids != {row.key for row in decisions}:
        raise ValueError("missing scoped owner decision")
    articles = sorted((a for a in packet.articles if a.article_id in aids), key=lambda a: a.article_id)
    if aids != {a.article_id for a in articles}:
        raise ValueError("missing scoped article")
    before = [row for row in packet.selected_before_images if str(row.data.get("article_id")) in aids
        and (kind == "event" or row.table == "sa_pick_article_links" and any(link.link_id == row.key for link in links)
             or row.table == "sa_article_background_relations" and any(row.key == bg.key for bg in backgrounds))]
    result = dict(profile_id=packet.profile_id, source_store_id=packet.source_store_id,
        source_schema_version=packet.source_schema_version, owner_state=packet.owner_state,
        unit_id=unit_id, kind=kind, targets=sorted((t.model_dump() for t in targets), key=_json),
        articles=[_article(a) for a in articles],
        periods=[dict(period_id=p.period_id, identity_id=p.identity_id, facts=_row(p.facts),
            tranches=_rows(p.tranches), uncertainties=_rows(p.uncertainties)) for p in sorted(periods, key=lambda p: p.period_id)],
        identities=sorted((dict(identity_id=i.identity_id, lineage_ids=sorted(set(i.lineage_ids) & lids),
            lineage_symbols=[dict(lineage_id=b.lineage_id, symbol=b.symbol)
                for b in i.lineage_symbols if b.lineage_id in lids])
            for i in packet.identities if i.identity_id in identities), key=_json),
        stock_links=[dict(link_id=link.link_id, article_id=link.article_id, lineage_id=link.lineage_id,
            period_id=link.period_id, role=link.role, source=link.source, human_protected=link.human_protected,
            before_image=_row(link.before_image), provenance=_row(link.provenance) if link.provenance else None)
            for link in sorted(links, key=lambda link: link.link_id)],
        background_relations=_rows(backgrounds), suppressions=_rows(suppressions), overrides=_rows(overrides),
        rejections=_rows(rejections), owner_decisions=_rows(decisions), selected_before_images=_rows(before))
    if event:
        result["event"] = event.model_dump(exclude={"canonical_article_ids"})
        result["candidate_query"] = dict(version="sa-review-candidates-v1", lineage_id=event.key.lineage_id,
            anchor=event.key.event_anchor_date, window_days=3, canonical_fallback=True, article_ids=None,
            canonical_article_ids=event.canonical_article_ids,
            limit=scope.candidate_limit, order="publication-desc-article-id-desc-null-last")
    return result, articles


def comparison_key(unit: dict, *, dossier_hashes: tuple[str, ...], generation: dict) -> str:
    """Bind scoped current context and one ordered dossier digest per article."""
    if not isinstance(unit, dict) or set(unit) != {"packet", "unit_id"}:
        raise ValueError("comparison unit requires only packet and unit_id")
    packet = FrozenReviewInput.model_validate(unit["packet"])
    projection, articles = _project(packet, unit["unit_id"])
    if not isinstance(dossier_hashes, tuple) or len(dossier_hashes) != len(articles):
        raise ValueError("one dossier hash required per scoped article in article_id order")
    hashes = [_DIGEST_ADAPTER.validate_python(value) for value in dossier_hashes]
    return _hash("sa-review-comparison-v2", dict(unit=projection,
        dossiers=list(zip((a.article_id for a in articles), hashes)), generation=reuse_generation(generation)))


def decision_fingerprint(packet: FrozenReviewInput, *, unit_id: str, image_versions: tuple[dict, ...]) -> str:
    """Freshly re-freeze inside the apply transaction before calling this fence."""
    return decision_fingerprints(packet, unit_ids=(unit_id,), image_versions=image_versions)[unit_id]


def decision_fingerprints(packet: FrozenReviewInput, *, unit_ids: tuple[str, ...], image_versions: tuple[dict, ...]) -> dict:
    """Validate one snapshot once; every selected unit keeps the same fence."""
    if type(unit_ids) is not tuple or len(set(unit_ids)) != len(unit_ids):
        raise ValueError("fingerprint units must be a unique tuple")
    packet = FrozenReviewInput.model_validate(packet.model_dump())
    images = _images(image_versions, packet.articles)
    result = {}
    for unit_id in unit_ids:
        projection, articles = _project(packet, unit_id)
        refs = {ref.id for article in articles for ref in article.images}
        result[unit_id] = _hash("sa-review-apply-v1", dict(unit=projection,
            image_versions=[image for image in images if image["ref_id"] in refs]))
    return result
