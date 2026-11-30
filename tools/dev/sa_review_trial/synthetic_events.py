"""Opt-in 5M single-candidate fixture; not competitive event acceptance."""

from copy import deepcopy
import hashlib
import json

from src.sa.article_review_batches import comparison_units
from src.sa.article_review_evidence import (
    Coverage, EventInput, EventKey, FrozenReviewInput, IdentityInput, ImageRef,
    LineageSymbol, PeriodInput, ReferenceCoverage, ReviewScope, RowSnapshot,
)
from src.sa.article_review_fingerprints import _project
from src.sa.article_review_images import PreparedImage

from . import stages


def extend(templates):
    templates = deepcopy(templates)
    article, images = stages._reading(templates["A"])
    missing = ImageRef(id="r1", url="https://example.invalid/unavailable-chart.png",
        caption="Additional operating chart", paragraph_ids=("p0",))
    observation = json.loads(article.reference_coverage.observation_json)
    observation["images"] = dict(observed=2, retained=2)
    coverage = ReferenceCoverage.model_validate({**article.reference_coverage.model_dump(),
                                                "observation_json": json.dumps(observation)})
    article = article.model_copy(update={"images": (*article.images, missing), "reference_coverage": coverage})
    images = images.model_copy(update={"input_sha256": hashlib.sha256(article.model_dump_json().encode()).hexdigest(),
        "reference_coverage": coverage, "complete": False, "gaps": ("image_unavailable:r1",),
        "images": (*images.images, PreparedImage(ref_id=missing.id, source_url=missing.url,
            observed_at=images.images[0].observed_at, failure_code="image_unavailable"))})
    packet = FrozenReviewInput.model_validate_json(json.dumps(templates["B"]["packet"]))
    key = EventKey(lineage_id=1, period_id="synthetic-period", role="entry", event_anchor_date="2026-10-24")
    identity = "SYNTHETIC"
    def row(table, key, **data):
        return RowSnapshot(table=table, key=key, data_json=json.dumps(data))
    period = PeriodInput(period_id=key.period_id, identity_id=identity,
        facts=row("sa_holding_periods", key.period_id, security_key=identity, period_id=key.period_id,
            state="current", entry_date=key.event_anchor_date, exit_date=None, precision="date",
            source="synthetic", tranche_ids=["synthetic-tranche"], boundary_reasons=[]),
        tranches=(row("sa_holding_period_members", "synthetic-tranche", lineage_ids=[key.lineage_id],
            security_key=identity, picked_date=key.event_anchor_date, closed_dates=[], current=True,
            terminal=False, identity_tranche_key="synthetic-tranche"),), uncertainties=())
    event = EventInput(event_id=key.event_id, key=key, symbol=identity, company="Synthetic Holdings",
        reason_code=None, canonical_article_ids=(), candidate_article_ids=(article.article_id,),
        candidate_count=1, coverage=Coverage(complete=True))
    packet = packet.model_copy(update={"articles": (article,), "events": (event,), "periods": (period,),
        "identities": (IdentityInput(identity_id=identity, lineage_ids=(key.lineage_id,), symbols=(identity,),
            lineage_symbols=(LineageSymbol(lineage_id=key.lineage_id, symbol=identity),)),),
        "scope": ReviewScope(mode="events", event_keys=(key,), targets=packet.scope.targets)})
    packet = FrozenReviewInput.model_validate_json(packet.model_dump_json())
    units = comparison_units(packet)
    if units != (event.event_id,):
        raise ValueError("trial_event_fixture_shape")
    projection, selected = _project(packet, units[0])
    if len(selected) != 1 or {t["level"] for t in projection["targets"]} != {"stock", "market"}:
        raise ValueError("trial_event_fixture_shape")
    templates["A"].update(article=article.model_dump(mode="json"), images=images.model_dump(mode="json"))
    templates["B"].update(packet=packet.model_dump(mode="json"), unit_id=units[0], event_coverage=True,
        event_coverage_limitation="single_candidate_not_competitive_selection")
    return templates


class SyntheticOutcomeError(ValueError):
    def __init__(self):
        super().__init__("trial_target_and_event_required")


def require_both_outcomes(inputs, decision):
    packet = FrozenReviewInput.model_validate_json(json.dumps(inputs["packet"]))
    projection, articles = _project(packet, inputs["unit_id"])
    required = {(a.article_id, t["target_key"]) for a in articles for t in projection["targets"]
                if t["level"] != "stock"}
    if not required:
        raise ValueError("trial_event_fixture_shape")
    answered = {(r["relation"]["article_id"], r["relation"]["target"]["target_key"])
                for r in decision["relations"]}
    answered.update((r["article_id"], r["target"]["target_key"]) for r in decision["abstentions"])
    choice = decision["event_choice"]
    if (not required <= answered or decision["missing_targets"] or not choice
            or choice["event_id"] != inputs["unit_id"]
            or {a["article_id"] for a in choice["alternatives"]} != {a.article_id for a in articles}):
        raise SyntheticOutcomeError()
