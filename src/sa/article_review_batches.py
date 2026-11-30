"""Local preflight and immutable, explicit Start. No provider or image acquisition.

The retained root input authorizes derived stage journals, not model writes.
Credentials stay in an explicit memory-only route binding. Reopening a batch
requires rebinding the same route; there is no default-profile discovery.
"""

from datetime import datetime, timedelta
import hashlib
import json
from typing import Annotated, Literal

from pydantic import Field, PrivateAttr

from src.sa.article_review_evidence import FrozenReviewInput, ReviewScope, RowSnapshot, freeze_review_input
from src.sa.article_review_fingerprints import Digest, decision_fingerprint, dossier_key, unit_id_for, reuse_generation, _project
from src.sa.article_review_route import ReviewRecord, ReviewRoute, refresh_review_route, review_generation
from src.sa.article_review_store import (
    BatchManifest, BatchAuthorization, HOST_RECORD_BYTES, ObjectRef, UnitInput,
    _bytes, _identity, _load, _sha, _time,
)
from src.sa.article_review_budget import PriceEstimate, ClaudePriceBasis, check_price_model, effective_output_cap, token_reservation
from src.sa.article_review_completion import CompletionPolicy


Positive = Annotated[int, Field(gt=0)]
IMAGE_CEILING = 512 * 1024 * 1024
PREFLIGHT_TTL = timedelta(minutes=15)


class BatchPolicy(ReviewRecord):
    mode: Literal["auto_eligible", "suggest_only"]
    correction_enabled: bool
    selected_link_ids: tuple[Positive, ...]
    selected_background_relation_ids: tuple[str, ...]
    before_images: tuple[RowSnapshot, ...]
    max_calls: Annotated[int, Field(ge=0)]
    max_input_bytes: Positive
    limits_mode: Literal["per_request"] = "per_request"
    max_image_bytes: Annotated[int, Field(gt=0, le=IMAGE_CEILING)] = IMAGE_CEILING
    price_estimate: PriceEstimate = Field(default_factory=PriceEstimate)
    claude_price_basis: ClaudePriceBasis | None = None
    completion: CompletionPolicy | None = None
    allow_unchecked_model: bool = False
    transport_retry_enabled: bool = False
    api_concurrency: Annotated[int, Field(ge=1, le=12)] = 4
    target: Literal["copy", "approved_production"]
    actor: Annotated[str, Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$")]


class Estimate(ReviewRecord):
    call_cost: Literal["unknown"] = "unknown"
    input_bytes: int
    image_bytes: int | None
    input_tokens: int | None
    output_tokens: int | None
    token_assurance: Literal["CONSERVATIVE", "APPROXIMATE"] | None
    price_estimate: PriceEstimate = Field(default_factory=PriceEstimate)


class ReviewPreflight(ReviewRecord):
    packet: FrozenReviewInput
    packet_sha256: Digest
    route: dict
    generations: dict[str, dict]
    unit_fingerprints: tuple[tuple[str, str], ...]
    created_at: str
    expires_at: str
    article_calls: int
    comparison_calls: int
    total_calls: int
    image_count: int
    reusable_dossiers: int
    reusable_comparisons: int
    transfer_article_ids: tuple[str, ...]
    missing_bodies: tuple[str, ...]
    missing_images: tuple[str, ...]
    usage: Estimate
    boundary_snapshot: dict
    execution_state_bound_bytes: int = 0
    _route: ReviewRoute = PrivateAttr()
    _seal: str = PrivateAttr()


def comparison_units(packet):
    from src.sa.article_review_fingerprints import article_units
    if any(set(event.candidate_article_ids) & set(packet.scope.article_ids)
           for event in packet.events if event.key in packet.scope.event_keys):
        raise ValueError("review_overlapping_selection")
    # A selected before-image inside an explicit event/article is correction
    # authority for that comparison, not a second conflicting model decision.
    covered_links = {link.link_id for link in packet.stock_links
        if link.article_id in packet.scope.article_ids or any(
            key.lineage_id == link.lineage_id and key.period_id == link.period_id
            and key.event_anchor_date == link.before_image.data.get("event_anchor_date")
            for key in packet.scope.event_keys)}
    covered_background = {row.key for row in packet.background_relations
                          if str(row.data.get("article_id")) in packet.scope.article_ids}
    units = tuple([event.key.event_id for event in packet.events if event.key in packet.scope.event_keys] +
        [uid for uid, _, _ in article_units(packet.scope)] +
        [unit_id_for(kind, key) for kind, keys in (
            ("stock_link", tuple(k for k in packet.scope.link_ids if k not in covered_links)),
            ("background_relation", tuple(k for k in packet.scope.background_relation_ids if k not in covered_background)))
         for key in keys])
    if len(units) > packet.scope.max_decision_units:
        raise ValueError("sa_review_decision_unit_bound")
    return units


def boundary_snapshot(conn, article_ids):
    """Capture acquisition source facts, not settings or a default profile DB."""
    from src.sa.article_acquisition_scope import read_comment_scope_source
    from src.sa.holding_period_store import load_projection
    projection = load_projection(conn)
    periods = {key: {name: value.get(name) for name in (
        "security_key", "state", "entry_date", "exit_date", "tranche_ids", "boundary_reasons")}
        for key, value in projection.periods.items()}
    tranches = {key: {name: value.get(name) for name in (
        "security_key", "lineage_ids", "picked_date", "closed_dates", "current", "terminal")}
        for key, value in projection.tranches.items()}
    events = [tuple(row) for row in conn.execute("SELECT * FROM sa_holding_events ORDER BY source_key")]
    return dict(holdings_sha256=_sha(_bytes([periods, tranches, projection.uncertainties])), events_sha256=_sha(_bytes(events)),
        comment_scope_sources={aid: read_comment_scope_source(conn, aid) for aid in sorted(article_ids)})


def _signature(preflight):
    # Comment counters/observation clocks are intentionally not authorization input.
    value = preflight.model_dump(mode="json", exclude={"packet"})
    return _sha(_bytes(value, max_bytes=HOST_RECORD_BYTES))


def _route_generation(route, stage):
    return review_generation(route, stage=stage, max_output_tokens=effective_output_cap(route),
                             max_budget_usd=route.receipt.limits.max_budget_usd if route.provenance.adapter == "claude" else None)


def cached_dossier(store, article, generation):
    from src.sa.article_review_dossiers import ArticleDossier

    with store._connection() as conn:
        keys = [row[0] for row in conn.execute(
            "SELECT cache_key FROM sa_article_review_dossiers WHERE article_id=? ORDER BY cache_key", (article.article_id,))]
    for key in keys:
        record = store.get_dossier(key)
        if record is None:
            continue
        try:
            retained = json.loads(store.assets.read_blob(record["output_sha256"]))
            dossier = ArticleDossier.model_validate_json(_bytes(retained["dossier"]))
            expected = dossier_key(article, image_versions=dossier.provenance.fingerprint_image_versions,
                                   generation=generation)
            if (dossier.complete_cache_key == expected == key
                    and reuse_generation(dossier.provenance.generation) == reuse_generation(generation)):
                return record, dossier
        except (ValueError, FileNotFoundError):
            continue
    return None


def preflight_review(*, conn, scope: ReviewScope, route: ReviewRoute, store, now: datetime) -> ReviewPreflight:
    from src.sa.article_review_execution_state import state_forecast
    from src.sa.article_review_reuse import cached_comparison
    _time(now)
    route = refresh_review_route(route)
    main = next(row[2] for row in conn.execute("PRAGMA database_list") if row[1] == "main")
    if not conn.in_transaction or main != str(store.db_path) or _identity(conn) != store.identity:
        raise ValueError("review_connection_mismatch")
    packet = freeze_review_input(conn, scope=scope, profile_id=store.identity.profile_id,
                                 source_store_id=store.identity.source_store_id)
    units = comparison_units(packet)
    if not units:
        raise ValueError("review_empty_batch")
    fingerprints = tuple((uid, decision_fingerprint(packet, unit_id=uid, image_versions=())) for uid in units)
    generations = {stage: _route_generation(route, stage) for stage in ("dossier", "comparison")}
    reusable = {a.article_id: hit[1] for a in packet.articles
                if (hit := cached_dossier(store, a, generations["dossier"]))}
    cold = tuple(a for a in packet.articles if a.article_id not in reusable)
    reused_comparisons = 0
    for uid in units:
        _, articles = _project(packet, uid)
        if all(article.article_id in reusable for article in articles) and cached_comparison(
                store, packet=packet, unit_id=uid, dossiers=tuple(reusable[a.article_id] for a in articles),
                generation=generations["comparison"]):
            reused_comparisons += 1
    reservation = None if route.provenance.adapter == "claude" else token_reservation(
        route, max_output_tokens=effective_output_cap(route))
    comparison_calls = len(units) - reused_comparisons
    calls = len(cold) + comparison_calls
    # Frozen source objects remain bounded, before allocating anything on disk.
    _bytes(packet.model_dump(mode="json"), max_bytes=HOST_RECORD_BYTES)
    pre = ReviewPreflight(packet=packet, packet_sha256=_sha(_bytes(fingerprints)),
        route=route.model_dump(mode="json"), generations=generations, unit_fingerprints=fingerprints,
        created_at=_time(now), expires_at=_time(now + PREFLIGHT_TTL),
        article_calls=len(cold), comparison_calls=comparison_calls, total_calls=calls,
        image_count=sum(len(a.images) for a in cold), reusable_dossiers=len(reusable),
        reusable_comparisons=reused_comparisons, transfer_article_ids=tuple(a.article_id for a in cold),
        missing_bodies=tuple(a.article_id for a in packet.articles if a.body_coverage.status != "available"),
        missing_images=tuple(a.article_id for a in cold if a.images),
        usage=Estimate(input_bytes=len(_bytes(packet.model_dump(mode="json"), max_bytes=HOST_RECORD_BYTES)),
            image_bytes=None if any(a.images for a in cold) else 0,
            input_tokens=calls * reservation.input_tokens if reservation else None,
            output_tokens=calls * reservation.output_tokens if reservation else None,
            token_assurance=reservation.assurance if reservation else None),
        boundary_snapshot=boundary_snapshot(conn, (a.article_id for a in packet.articles)),
        execution_state_bound_bytes=state_forecast(len(packet.articles) + len(units)))
    pre._route, pre._seal = route, _sha(_bytes(pre.model_dump(mode="json"), max_bytes=HOST_RECORD_BYTES))
    return pre


def bind_batch_route(store, batch_id, route):
    root = load_batch_input(store, batch_id)
    current = refresh_review_route(route)
    if (root["policy"].get("allow_unchecked_model") is True
            and root["preflight"]["route"]["receipt"]["status"] == "probe_available"):
        from src.sa.article_review_capabilities import bind_declared_subscription

        current = bind_declared_subscription(current)
    require_batch_route(root, current)
    if not hasattr(store, "_batch_routes"):
        store._batch_routes = {}
    store._batch_routes[batch_id] = current


def require_batch_route(root, current):
    from src.sa.article_review_route import ReviewPairing, _receipt_matches
    frozen = root["preflight"]
    previous = frozen["route"]
    actual = current.model_dump(mode="json")
    if (not _receipt_matches(ReviewPairing.model_validate(previous["provenance"]), current.provenance)
            or {k: v for k, v in previous.items() if k != "provenance"} !=
               {k: v for k, v in actual.items() if k != "provenance"}
            or set(frozen.get("generations", {})) != {"dossier", "comparison"}
            or any(reuse_generation(frozen["generations"][stage]) != reuse_generation(_route_generation(current, stage))
                   for stage in ("dossier", "comparison"))):
        raise ValueError("review_pairing_changed")


def load_batch_input(store, batch_id):
    with store._connection() as conn:
        batch = conn.execute("SELECT * FROM sa_article_review_batches WHERE batch_id=?", (batch_id,)).fetchone()
    if batch is None:
        raise ValueError("review_batch_missing")
    manifest = store._manifest(batch)
    inputs = {unit.input.digest for unit in manifest.units}
    if len(inputs) != 1:
        raise ValueError("review_root_manifest_invalid")
    root = _load(store.assets.read_blob(next(iter(inputs))), max_bytes=HOST_RECORD_BYTES)
    if set(root) != {"operation", "preflight", "policy"} or root["operation"] != "review_batch":
        raise ValueError("review_root_manifest_invalid")
    return root


def read_batch_policy(root):
    value = dict(root["policy"])
    if value.get("limits_mode") != "per_request":
        raise ValueError("review_batch_policy_retired")
    value.setdefault("api_concurrency", 1)
    return BatchPolicy.model_validate_json(_bytes(value, max_bytes=HOST_RECORD_BYTES))


def start_review(*, store, preflight: ReviewPreflight, request_id: str, policy: BatchPolicy, now: datetime) -> dict:
    from src.sa.article_review_rate_limit import require_retry_channel
    _time(now)
    policy = BatchPolicy.model_validate_json(policy.model_dump_json())
    if _sha(_bytes(preflight.model_dump(mode="json"), max_bytes=HOST_RECORD_BYTES)) != preflight._seal:
        raise ValueError("review_preflight_modified")
    require_retry_channel(policy.transport_retry_enabled, preflight._route.provenance.adapter)
    from src.sa.article_review_execution_state import state_forecast
    state_forecast(len(preflight.packet.articles) + len(preflight.unit_fingerprints), policy.max_calls)
    frozen = {"operation": "review_batch", "preflight": preflight.model_dump(mode="json"),
              "policy": policy.model_dump(mode="json")}
    with store._connection() as conn:
        previous = conn.execute("SELECT * FROM sa_article_review_batches WHERE request_id=?", (request_id,)).fetchone()
    if previous is not None:
        prior = load_batch_input(store, previous["batch_id"])
        # Absence in old authorizations means off, never implicit retry consent.
        prior["policy"].setdefault("transport_retry_enabled", False)
        prior["policy"].setdefault("allow_unchecked_model", False)
        prior["policy"].setdefault("api_concurrency", 1)
        if prior != frozen:
            raise ValueError("review_request_replay_conflict")
        bind_batch_route(store, previous["batch_id"], preflight._route)
        return store._batch(previous)
    if not datetime.fromisoformat(preflight.created_at) <= now < datetime.fromisoformat(preflight.expires_at):
        raise ValueError("review_preflight_expired")
    if policy.target != "copy":
        raise ValueError("review_production_approval_required")
    with store._connection() as conn:
        current = preflight_review(conn=conn, scope=preflight.packet.scope, route=preflight._route,
                                  store=store, now=datetime.fromisoformat(preflight.created_at))
    if _signature(current) != _signature(preflight):
        raise ValueError("review_preflight_stale")
    check_price_model(policy.price_estimate, preflight._route)
    check_price_model(policy.claude_price_basis, preflight._route)
    # Validate the provider bound even when there is no aggregate token allowance.
    token_reservation(preflight._route,
        max_output_tokens=effective_output_cap(preflight._route),
        claude_price_basis=policy.claude_price_basis)
    if policy.max_calls < preflight.total_calls or policy.max_input_bytes < preflight.usage.input_bytes:
        raise ValueError("review_batch_budget_insufficient")
    wanted = tuple(int(x) for x in preflight.packet.scope.link_ids)
    backgrounds = preflight.packet.scope.background_relation_ids
    if (policy.selected_link_ids != wanted or policy.selected_background_relation_ids != backgrounds
            or policy.before_images != preflight.packet.selected_before_images
            or (wanted or backgrounds) and not policy.correction_enabled):
        raise ValueError("review_correction_scope_mismatch")
    ref = ObjectRef(digest=store.assets.put_blob(_bytes(frozen, max_bytes=HOST_RECORD_BYTES)), kind="input")
    # Root planning units and derived model attempts never share a dispatch ID.
    units = tuple(UnitInput(unit_id=hashlib.sha256(("dossier:" + a.article_id).encode()).hexdigest(),
                           stage="dossier", input=ref, dependencies=()) for a in preflight.packet.articles)
    units += tuple(UnitInput(unit_id=uid, stage="comparison", input=ref, dependencies=())
                   for uid, _ in preflight.unit_fingerprints)
    identity = store.identity.model_dump()
    manifest = BatchManifest(**identity, units=units).model_dump(mode="json")
    authorization = BatchAuthorization(**identity, operation="start_review", actor=policy.actor,
        approved_at=preflight.created_at, manifest_sha256=_sha(_bytes(manifest)), approved=True).model_dump(mode="json")
    batch = store.create_batch(request_id=request_id, manifest=manifest, authorization=authorization)
    bind_batch_route(store, batch["batch_id"], preflight._route)
    return batch
