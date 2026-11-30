"""Type-specific Stage B delivery, without packet access or acceptance authority.

All entrypoints take the ORIGINAL build_comparison_request content[0] JSON.
Only project() produces model-facing host_index data; returned maps are never
accepted. Decode validates the canonical shape and bounds, but callers must still
run validate_comparison with the original packet and source-validated dossiers.
Missing assessments survive decoding for private replay and rejection by that
validator; invalid or extra references still fail at delivery. The host records
the supplied claim inventory separately; it never declares the model read it.
Claim uses bind clm- references to explicitly selected cite- references. Parent
evidence starts with additional_evidence and appends only unseen selected refs.
Wire bindings have a separate byte budget; canonical results and citation
expansion retain the original canonical budget.

As in the compact prototype, relations are grouped stock-first and gaps
target-first. Ordering within each group and all judgments is retained;
cross-group list order (and thus a serialized result digest) is not preserved.
JSON parsing, including duplicate object-key rejection, belongs to the caller.
"""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from functools import lru_cache
import json
from types import MappingProxyType
from typing import Annotated, Literal

from jsonschema import Draft202012Validator, ValidationError as SchemaError
from pydantic import Field, StringConstraints, create_model

from src.llm_payload_limits import MAX_MODEL_PAYLOAD_BYTES
from src.sa import article_review_decisions as canonical
from src.sa.article_review_dossiers import (
    Citation, DossierClaim, DossierCoverage, DossierResult, EvidenceMode, PROVIDER_PAGE_NOTICE, Text,
    MAX_CLAIM_EVIDENCE,
)
from src.sa.article_review_delivery_errors import DeliveryError, boundary
from src.sa.article_review_evidence import EventInput, OpaqueKey, ResearchTarget, Role
from src.sa.article_review_fingerprints import Digest
from src.sa.article_review_gaps import MAX_GAP_ASSESSMENTS


MAX_WIRE_BYTES = MAX_MODEL_PAYLOAD_BYTES
REJECTED_STOCK_ROLES_DESCRIPTION = (
    "Only text that denies this stock role for this article and target. "
    "A sell/removal affirmation is a normal relation, not a rejected role; "
    "negative sentiment alone is not a denial."
)
_Closed = canonical._Closed
Ref = Annotated[str, StringConstraints(strict=True, pattern=r"^cite-[1-9][0-9]*$")]
ClaimRef = Annotated[str, StringConstraints(strict=True, pattern=r"^clm-[1-9][0-9]*$")]
TargetRef = Annotated[str, StringConstraints(strict=True, pattern=r"^tgt-[1-9][0-9]*$")]
GapRef = Annotated[str, StringConstraints(strict=True, pattern=r"^gap-[1-9][0-9]*$")]
Refs = Annotated[tuple[Ref, ...], Field(min_length=1, max_length=MAX_CLAIM_EVIDENCE)]
AdditionalEvidence = Annotated[tuple[Ref, ...], Field(max_length=canonical.MAX_PARENT_EVIDENCE)]


class ClaimUse(_Closed):
    claim_ref: ClaimRef
    evidence: Refs


Claims = Annotated[tuple[ClaimUse, ...], Field(max_length=64)]
RequiredClaims = Annotated[tuple[ClaimUse, ...], Field(min_length=1, max_length=64)]


class Counterclaim(_Closed):
    claim_ref: ClaimRef
    disposition: Literal["qualifying", "irrelevant", "identity_conflict", "role_conflict", "relationship_conflict"]
    reason: Text
    evidence: Refs


class ContextRelation(_Closed):
    article_id: OpaqueKey
    target_ref: TargetRef
    relationship: Literal["background", "incidental", "unrelated"]
    reason: Text
    keypoints: Annotated[tuple[Text, ...], Field(max_length=8)]
    subject_claims: RequiredClaims
    contradiction_claims: Claims
    counterclaim_assessments: Annotated[tuple[Counterclaim, ...], Field(max_length=64)]
    additional_evidence: AdditionalEvidence


class StockRelation(ContextRelation):
    relationship: canonical.Relationship
    role: Role | None
    subtype: canonical.ActionSubtype | None
    role_claims: Claims


class Negative(_Closed):
    article_id: OpaqueKey
    target_ref: TargetRef
    role: Role
    subtype: canonical.ActionSubtype
    reason: Text
    subject_claims: RequiredClaims
    role_claims: RequiredClaims
    contradiction_claims: Claims
    counterclaim_assessments: Annotated[tuple[Counterclaim, ...], Field(max_length=64)]
    additional_evidence: AdditionalEvidence


class Abstention(_Closed):
    article_id: OpaqueKey
    target_ref: TargetRef
    reason_code: Literal["subject_ambiguous", "key_evidence_missing", "conflicting_evidence", "other"]
    reason: Text
    missing_evidence: Text
    additional_evidence: AdditionalEvidence


class Alternative(_Closed):
    article_id: OpaqueKey
    assessment: Literal["supported", "not_supported", "contradictory", "insufficient"]
    reason: Text
    counterclaim_assessments: Annotated[tuple[Counterclaim, ...], Field(max_length=64)]
    additional_evidence: AdditionalEvidence


class EventGap(_Closed):
    gap_ref: GapRef
    impact: Literal["non_material", "material", "unresolved"]
    reason: Text


class TargetGap(EventGap):
    target_ref: TargetRef


def _single_article(model):
    return create_model("Single" + model.__name__, __base__=_Closed,
        **{name: (field.annotation, deepcopy(field)) for name, field in model.model_fields.items()
           if name != "article_id"})


SingleStock = _single_article(StockRelation)
SingleContext = _single_article(ContextRelation)
SingleNegative = _single_article(Negative)
SingleAbstention = _single_article(Abstention)


class General(_Closed):
    stock_relations: Annotated[tuple[SingleStock, ...], Field(max_length=100)]
    rejected_stock_roles: Annotated[tuple[SingleNegative, ...],
        Field(max_length=100, description=REJECTED_STOCK_ROLES_DESCRIPTION)]
    other_relations: Annotated[tuple[SingleContext, ...], Field(max_length=100)]
    abstentions: Annotated[tuple[SingleAbstention, ...], Field(max_length=100)]
    target_gap_assessments: Annotated[tuple[TargetGap, ...], Field(max_length=MAX_GAP_ASSESSMENTS)]


class Transaction(_Closed):
    selected_article_id: OpaqueKey | None
    alternatives: Annotated[tuple[Alternative, ...], Field(max_length=20)]
    event_stock_relations: Annotated[tuple[StockRelation, ...], Field(max_length=100)]
    rejected_stock_roles: Annotated[tuple[Negative, ...],
        Field(max_length=100, description=REJECTED_STOCK_ROLES_DESCRIPTION)]
    other_relations: Annotated[tuple[ContextRelation, ...], Field(max_length=100)]
    other_abstentions: Annotated[tuple[Abstention, ...], Field(max_length=100)]
    target_gap_assessments: Annotated[tuple[TargetGap, ...], Field(max_length=MAX_GAP_ASSESSMENTS)]
    event_gap_assessments: Annotated[tuple[EventGap, ...], Field(max_length=MAX_GAP_ASSESSMENTS)]


class CompactDeliveryError(DeliveryError):
    """A fixed delivery error code, never a source or validation message."""


_boundary = boundary(CompactDeliveryError, invalid_code="compact_input_invalid", schema_code="compact_schema_invalid")


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _bounded_json(value, *, limit):
    if type(value) is not dict:
        raise CompactDeliveryError("compact_schema_invalid")
    size, chunks = 0, []
    encoder = json.JSONEncoder(ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    for chunk in encoder.iterencode(value):
        size += len(chunk.encode("utf-8"))
        if size > limit:
            raise CompactDeliveryError("compact_result_bound")
        chunks.append(chunk)
    return "".join(chunks)


@lru_cache(maxsize=3)
def _schema(model):
    return Draft202012Validator(model.model_json_schema())


def _checked(model, value, *, limit):
    encoded = _bounded_json(value, limit=limit)
    _schema(model).validate(value)
    return model.model_validate_json(encoded).model_dump(mode="json")


def _unique(values, location=(), kind=None):
    values = tuple(values)
    if len(set(values)) != len(values):
        raise CompactDeliveryError("compact_duplicate_reference", diagnostic_location=location,
                                   diagnostic_reference_kind=kind)


def _lookup(mapping, key, location=(), kind=None):
    if key not in mapping:
        raise CompactDeliveryError("compact_reference_invalid", diagnostic_location=location,
                                   diagnostic_reference_kind=kind)
    return mapping[key]


class _Dossier(DossierResult):
    """The builder's canonical dossier projection, without provenance."""

    dossier_key: Digest
    coverage: DossierCoverage
    evidence_mode: EvidenceMode


_Event = create_model("_Event", __base__=_Closed,
    **{name: (field.annotation, deepcopy(field)) for name, field in EventInput.model_fields.items()
       if name != "canonical_article_ids"})


class _Gap(_Closed):
    article_id: OpaqueKey
    dossier_sha256: Digest
    gap_index: Annotated[int, Field(ge=0)]
    gap_id: Digest
    origin: Literal["model", "system"]
    description: Text
    validator_notice: bool
    assessment_required: bool


def answer_reference_index(dossiers):
    """Number the frozen inputs in precisely the order presented to the model."""
    citations, reverse, sizes = {}, {}, {}
    claims, claim_refs, claim_citations = {}, {}, {}
    for dossier in dossiers:
        for claim in dossier.claims:
            claim_ref = f"clm-{len(claims) + 1}"
            claims[claim_ref] = (dossier.article_id, claim)
            claim_refs[dossier.article_id, claim.id] = claim_ref
            refs = []
            for citation in claim.evidence:
                if citation.source_version_sha256 != dossier.source_version_sha256:
                    raise CompactDeliveryError("compact_payload_invalid")
                encoded = _json(citation.model_dump(mode="json"))
                key = (dossier.article_id, encoded)
                if key not in reverse:
                    ref = f"cite-{len(citations) + 1}"
                    reverse[key] = ref
                    citations[ref] = (dossier.article_id, citation)
                    sizes[ref] = len(encoded.encode("utf-8"))
                refs.append(reverse[key])
            claim_citations[claim_ref] = tuple(dict.fromkeys(refs))
    return citations, reverse, sizes, claims, claim_refs, claim_citations


@dataclass(frozen=True, init=False)
class Index:
    """Detached immutable references, derived only from the original host payload."""

    article_ids: tuple[str, ...]
    event_id: str | None
    targets: Mapping[str, ResearchTarget]
    citations: Mapping[str, tuple[str, Citation]]
    claims: Mapping[str, tuple[str, DossierClaim]]
    gaps: Mapping[str, _Gap]
    dossiers: Mapping[str, _Dossier]
    _target_refs: Mapping[str, str]
    _citation_refs: Mapping[tuple[str, str], str]
    _citation_bytes: Mapping[str, int]
    _claim_refs: Mapping[tuple[str, str], str]
    _claim_citations: Mapping[str, tuple[str, ...]]
    _gap_refs: Mapping[str, str]

    @_boundary
    def __init__(self, payload: dict):
        if type(payload) is not dict or set(payload) != {
                "context", "dossiers", "dossier_gaps", "original_passages"}:
            raise CompactDeliveryError("compact_payload_invalid")
        context = payload["context"]
        if type(context) is not dict or context.get("kind") not in {
                "event", "article", "stock_link", "background_relation"}:
            raise CompactDeliveryError("compact_payload_invalid")
        if any(type(payload[key]) is not list for key in ("dossiers", "dossier_gaps", "original_passages")):
            raise CompactDeliveryError("compact_payload_invalid")
        dossiers = tuple(_Dossier.model_validate_json(_json(d)) for d in payload["dossiers"])
        aids = tuple(d.article_id for d in dossiers)
        _unique(aids)
        if len(aids) > 100:
            raise CompactDeliveryError("compact_payload_invalid")
        event_id = None
        if context["kind"] == "event":
            event = _Event.model_validate_json(_json(context["event"]))
            _unique(event.candidate_article_ids)
            if (event.event_id != event.key.event_id or context["unit_id"] != event.event_id
                    or set(event.candidate_article_ids) != set(aids)
                    or event.candidate_count != len(aids) or len(aids) > 20
                    or not event.coverage.complete or event.coverage.gaps):
                raise CompactDeliveryError("compact_payload_invalid")
            event_id = event.event_id
        elif "event" in context or len(aids) != 1:
            raise CompactDeliveryError("compact_single_article_required")
        if type(context["targets"]) is not list:
            raise CompactDeliveryError("compact_payload_invalid")
        targets = {f"tgt-{i}": ResearchTarget.model_validate_json(_json(t))
                   for i, t in enumerate(context["targets"], 1)}
        _unique(t.target_key for t in targets.values())
        citations, reverse, sizes, claims, claim_refs, claim_citations = answer_reference_index(dossiers)
        by_id = {d.article_id: d for d in dossiers}
        gaps = {f"gap-{i}": _Gap.model_validate_json(_json(g)) for i, g in enumerate(payload["dossier_gaps"], 1)}
        _unique(g.gap_id for g in gaps.values())
        _unique((g.article_id, g.gap_index) for g in gaps.values())
        expected = {(d.article_id, i) for d in dossiers for i in range(len(d.coverage.gaps))}
        if {(g.article_id, g.gap_index) for g in gaps.values()} != expected:
            raise CompactDeliveryError("compact_gap_scope")
        for gap in gaps.values():
            coverage = by_id[gap.article_id].coverage
            notice = gap.gap_index == len(coverage.gaps) - 1
            if (coverage.gaps[gap.gap_index] != gap.description or gap.validator_notice != notice
                    or notice and gap.description != PROVIDER_PAGE_NOTICE
                    or gap.origin != ("model" if gap.description.startswith("model:") else "system")
                    or gap.assessment_required != (not coverage.retained_complete and not notice)):
                raise CompactDeliveryError("compact_gap_scope")
        for name, value in dict(article_ids=aids, event_id=event_id, targets=targets,
                citations=citations, claims=claims, gaps=gaps, dossiers=by_id,
                _target_refs={_json(t.model_dump(mode="json")): ref for ref, t in targets.items()},
                _citation_refs=reverse, _citation_bytes=sizes,
                _claim_refs=claim_refs, _claim_citations=claim_citations,
                _gap_refs={g.gap_id: ref for ref, g in gaps.items()}).items():
            object.__setattr__(self, name, MappingProxyType(value) if isinstance(value, dict) else value)

    def table(self) -> dict:
        return dict(targets=[dict(ref=ref, target=t.model_dump(mode="json")) for ref, t in self.targets.items()],
            claims=[dict(ref=ref, article_id=aid, evidence=list(self._claim_citations[ref]))
                    for ref, (aid, _) in self.claims.items()],
            citations=[dict(ref=ref, article_id=aid, citation=c.model_dump(mode="json"))
                       for ref, (aid, c) in self.citations.items()],
            gaps=[dict(ref=ref, **g.model_dump(mode="json")) for ref, g in self.gaps.items()])

    def _source_citation_refs(self, article_id, values):
        # Canonical source claims allow repetitions; retain them in projection.
        return [_lookup(self._citation_refs, (article_id, _json(value))) for value in values]

    def citation_refs(self, article_id, values):
        refs = self._source_citation_refs(article_id, values)
        _unique(refs)
        return refs

    def resolve_claim(self, article_id, ref, location=(), *, counterclaim=False):
        aid, claim = _lookup(self.claims, ref, location, "claim")
        if aid != article_id:
            raise CompactDeliveryError("compact_cross_article_reference", diagnostic_location=location,
                                       diagnostic_reference_kind="claim")
        if counterclaim and claim.kind != "counterevidence":
            raise CompactDeliveryError("compact_reference_invalid", diagnostic_location=location,
                                       diagnostic_reference_kind="claim")
        return claim.id

    def check_claim_evidence(self, article_id, ref, refs, location=(), *, counterclaim=False):
        cid = self.resolve_claim(article_id, ref, (*location, "claim_ref"), counterclaim=counterclaim)
        self.check_citations(article_id, refs, (*location, "evidence"))
        for i, citation in enumerate(refs):
            if citation not in self._claim_citations[ref]:
                raise CompactDeliveryError("compact_reference_invalid",
                    diagnostic_location=(*location, "evidence", i), diagnostic_reference_kind="citation")
        if not refs:
            raise CompactDeliveryError("compact_reference_invalid", diagnostic_location=(*location, "evidence"),
                                       diagnostic_reference_kind="citation")
        return cid

    def check_citations(self, article_id, refs, location=()):
        _lookup(self.dossiers, article_id)
        _unique(refs, location, "citation")
        for i, ref in enumerate(refs):
            aid, _ = _lookup(self.citations, ref, (*location, i), "citation")
            if aid != article_id:
                raise CompactDeliveryError("compact_cross_article_reference", diagnostic_location=(*location, i),
                                           diagnostic_reference_kind="citation")

    def resolve_citations(self, article_id, refs, budget, location=()):
        self.check_citations(article_id, refs, location)
        result = []
        for ref in refs:
            _, citation = self.citations[ref]
            budget.add(self._citation_bytes[ref])
            result.append(citation.model_dump(mode="json"))
        return result


class _ExpansionBudget:
    """Check a lower bound before copying arbitrarily repeated source citations."""

    def __init__(self):
        self.size = 0

    def add(self, size):
        self.size += size
        if self.size > canonical.MAX_RESULT_BYTES:
            raise CompactDeliveryError("compact_result_bound")


def _model(index):
    return Transaction if index.event_id is not None else General


@_boundary
def response_model(payload: dict) -> type[General] | type[Transaction]:
    """Choose from the real projected context, never from an answer."""
    return _model(Index(payload))


@_boundary
def project(payload: dict) -> dict:
    """Project host claim/citation refs while retaining all semantics and sources."""
    index = Index(payload)
    value = deepcopy(payload)
    for dossier in value["dossiers"]:
        for claim in dossier["claims"]:
            claim["claim_ref"] = index._claim_refs[dossier["article_id"], claim.pop("id")]
            claim["evidence"] = index._source_citation_refs(dossier["article_id"], claim["evidence"])
    value["host_index"] = index.table()
    return value


def _groups(index):
    event = index.event_id is not None
    return (("event_stock_relations" if event else "stock_relations", "relations", "stock"),
        ("other_relations", "relations", "other"),
        ("rejected_stock_roles", "negative_stock_decisions", "negative"),
        ("other_abstentions" if event else "abstentions", "abstentions", "other_abstention" if event else "abstention"))


def _decision_bound(count):
    if count > 100:
        raise CompactDeliveryError("compact_decision_bound")


_CLAIM_FIELDS = (("subject_claims", "subject_claim_ids"), ("role_claims", "role_claim_ids"),
                 ("contradiction_claims", "contradiction_claim_ids"))


def _decode_row(row, index, group, budget, location):
    value = deepcopy(row)
    if index.event_id is None:
        value["article_id"] = index.article_ids[0]
    aid = value["article_id"]
    refs = value.pop("additional_evidence")
    index.check_citations(aid, refs, (*location, "additional_evidence"))

    def include(selected):
        refs.extend(ref for ref in selected if ref not in refs)
        if len(refs) > canonical.MAX_PARENT_EVIDENCE:
            raise CompactDeliveryError("compact_schema_invalid", diagnostic_location=location,
                                       diagnostic_reference_kind="citation")

    for field, original in _CLAIM_FIELDS:
        if field not in value:
            continue
        uses = value.pop(field)
        _unique((use["claim_ref"] for use in uses), (*location, field), "claim")
        ids = []
        for i, use in enumerate(uses):
            ids.append(index.check_claim_evidence(aid, use["claim_ref"], use["evidence"], (*location, field, i)))
            include(use["evidence"])
        value[original] = ids
    assessments = value.get("counterclaim_assessments", [])
    _unique((cc["claim_ref"] for cc in assessments), (*location, "counterclaim_assessments"), "claim")
    for i, cc in enumerate(assessments):
        cc_location = (*location, "counterclaim_assessments", i)
        cc["claim_id"] = index.check_claim_evidence(aid, cc.pop("claim_ref"), cc["evidence"],
                                                   cc_location, counterclaim=True)
        include(cc["evidence"])
        cc["evidence"] = index.resolve_citations(aid, cc["evidence"], budget, (*cc_location, "evidence"))
    if group == "alternative" and value["assessment"] in {"supported", "contradictory"} and not refs:
        raise CompactDeliveryError("compact_schema_invalid", diagnostic_location=(*location, "additional_evidence"),
                                   diagnostic_reference_kind="citation")
    value["evidence"] = index.resolve_citations(aid, refs, budget, location)
    if group == "alternative":
        return value
    target = _lookup(index.targets, value.pop("target_ref"), (*location, "target_ref"), "target")
    if ((group in {"stock", "negative"} and target.level != "stock")
            or (group in {"other", "other_abstention"} and target.level == "stock")):
        raise CompactDeliveryError("compact_target_kind", diagnostic_location=(*location, "target_ref"),
                                   diagnostic_reference_kind="target")
    value["target"] = target.model_dump(mode="json")
    if group in {"abstention", "other_abstention"}:
        return value
    if group == "other":
        value.update(role=None, subtype=None, role_claim_ids=[])
    contextual = value.get("relationship") in {"background", "incidental", "unrelated"}
    analysis_only = (value.get("relationship") in {"primary_thesis", "substantive_update"}
                     and value["role"] is None and value["subtype"] is None and not value["role_claim_ids"])
    value["event_id"] = None if contextual or analysis_only else index.event_id
    return value


def _decode_gap(row, index, location):
    gap = _lookup(index.gaps, row["gap_ref"], (*location, "gap_ref"), "gap")
    if not gap.assessment_required:
        raise CompactDeliveryError("compact_gap_scope", diagnostic_location=(*location, "gap_ref"),
                                   diagnostic_reference_kind="gap")
    target = _lookup(index.targets, row["target_ref"], (*location, "target_ref"), "target") if "target_ref" in row else None
    if target is None and index.event_id is None:
        raise CompactDeliveryError("compact_gap_scope")
    return dict(article_id=gap.article_id, gap_id=gap.gap_id,
        target_key=target.target_key if target else None, event_id=None if target else index.event_id,
        impact=row["impact"], reason=row["reason"])


def _bindings(raw, index, *, require_complete=True):
    """Keep reference integrity; encoding also requires complete accounting."""
    _decision_bound(sum(len(raw[key]) for key in ("relations", "negative_stock_decisions", "abstentions")))
    article_ids = set(index.article_ids)
    expected_inventory = canonical.provided_claim_inventory(tuple(index.dossiers[aid] for aid in index.article_ids))
    if raw["input_claim_inventory"] != expected_inventory:
        raise CompactDeliveryError("compact_input_inventory_invalid")
    choice = raw["event_choice"]
    if (choice is None) != (index.event_id is None):
        raise CompactDeliveryError("compact_event_scope")
    alternatives = choice["alternatives"] if choice else []
    if choice:
        if choice["event_id"] != index.event_id:
            raise CompactDeliveryError("compact_event_scope")
        _unique(a["article_id"] for a in alternatives)
        alternative_ids = {a["article_id"] for a in alternatives}
        if (not alternative_ids <= article_ids or require_complete and alternative_ids != article_ids
                or choice["selected_article_id"] is not None and choice["selected_article_id"] not in index.dossiers):
            raise CompactDeliveryError("compact_reference_invalid")
    states = {(a["article_id"], None, index.event_id) for a in alternatives}
    for group in ("relations", "negative_stock_decisions", "abstentions", "alternatives"):
        rows = alternatives if group == "alternatives" else raw[group]
        keys = []
        for row in rows:
            aid = row["article_id"]
            dossier = _lookup(index.dossiers, aid)
            claims = {c.id: c for c in dossier.claims}
            parent_refs = index.citation_refs(aid, row["evidence"])
            for field in ("subject_claim_ids", "role_claim_ids", "contradiction_claim_ids"):
                _unique(row.get(field, ()))
                if not set(row.get(field, ())) <= claims.keys():
                    raise CompactDeliveryError("compact_reference_invalid")
                for cid in row.get(field, ()):
                    ref = index._claim_refs[aid, cid]
                    if not set(parent_refs).intersection(index._claim_citations[ref]):
                        raise CompactDeliveryError("compact_reference_invalid")
            assessments = row.get("counterclaim_assessments", [])
            _unique(cc["claim_id"] for cc in assessments)
            for cc in assessments:
                claim = _lookup(claims, cc["claim_id"])
                if claim.kind != "counterevidence":
                    raise CompactDeliveryError("compact_reference_invalid")
                refs = index.citation_refs(aid, cc["evidence"])
                index.check_claim_evidence(aid, index._claim_refs[aid, cc["claim_id"]], refs, counterclaim=True)
                if not set(refs) <= set(parent_refs):
                    raise CompactDeliveryError("compact_reference_invalid")
            if group == "alternatives":
                continue
            target_ref = _lookup(index._target_refs, _json(row["target"]))
            stock = index.targets[target_ref].level == "stock"
            states.add((aid, row["target"]["target_key"], None))
            if group == "abstentions":
                if index.event_id is not None and stock:
                    raise CompactDeliveryError("compact_target_kind")
                keys.append((aid, target_ref))
                continue
            contextual = row.get("relationship") in {"background", "incidental", "unrelated"}
            analysis_only = (row.get("relationship") in {"primary_thesis", "substantive_update"}
                             and row["role"] is None and row["subtype"] is None and not row["role_claim_ids"])
            if contextual or analysis_only:
                if any(row[field] is not None for field in ("event_id", "role", "subtype")) or row["role_claim_ids"]:
                    raise CompactDeliveryError("compact_context_fields")
                if analysis_only and not stock:
                    raise CompactDeliveryError("compact_target_kind")
            elif not stock:
                raise CompactDeliveryError("compact_target_kind")
            elif row["event_id"] != index.event_id:
                raise CompactDeliveryError("compact_event_scope")
            keys.append((aid, target_ref, row.get("relationship"), row["event_id"], row["role"], row["subtype"]))
        _unique(keys)
    expected = {(*state, gap.gap_id) for state in states for gap in index.gaps.values()
                if gap.article_id == state[0] and gap.assessment_required}
    actual = [(g["article_id"], g["target_key"], g["event_id"], g["gap_id"]) for g in raw["gap_assessments"]]
    _unique(actual)
    actual = set(actual)
    if not actual <= expected or require_complete and actual != expected:
        raise CompactDeliveryError("compact_gap_scope")


def _decode_checked(value, index):
    groups = _groups(index)
    _decision_bound(sum(len(value[source]) for source, _, _ in groups))
    gap_rows = value["target_gap_assessments"] + value.get("event_gap_assessments", [])
    if len(gap_rows) > MAX_GAP_ASSESSMENTS:
        raise CompactDeliveryError("compact_result_bound")
    raw = dict(schema_version=int(canonical.SCHEMA_VERSION),
               input_claim_inventory=canonical.provided_claim_inventory(
                   tuple(index.dossiers[aid] for aid in index.article_ids)),
               relations=[], negative_stock_decisions=[],
               abstentions=[], event_choice=None, gap_assessments=[])
    budget = _ExpansionBudget()
    for source, destination, group in groups:
        raw[destination].extend(_decode_row(row, index, group, budget, (source, i))
                                for i, row in enumerate(value[source]))
    if index.event_id is not None:
        raw["event_choice"] = dict(event_id=index.event_id, selected_article_id=value["selected_article_id"],
            alternatives=[_decode_row(row, index, "alternative", budget, ("alternatives", i))
                          for i, row in enumerate(value["alternatives"])])
    raw["gap_assessments"] = [_decode_gap(row, index, (field, i))
        for field in ("target_gap_assessments", "event_gap_assessments")
        for i, row in enumerate(value.get(field, []))]
    raw = _checked(canonical.ComparisonResult, raw, limit=canonical.MAX_RESULT_BYTES)
    _bindings(raw, index, require_complete=False)
    return raw


def _relocate(value, index, payload):
    """Reclassify only host-known stock rows; do not invent supporting evidence."""
    value = deepcopy(value)
    changes = []
    stock_field = "event_stock_relations" if index.event_id else "stock_relations"
    kept = []
    for i, row in enumerate(value["other_relations"]):
        target = index.targets.get(row["target_ref"])
        if target is not None and target.level == "stock":
            value[stock_field].append({**row, "role": None, "subtype": None, "role_claims": []})
            changes.append(("stock_relation_relocated", ("other_relations", i)))
        else:
            kept.append(row)
    value["other_relations"] = kept
    if index.event_id is not None:
        context = payload["context"]
        pid = context["event"]["key"]["period_id"]
        periods = [p for p in context["periods"] if p["period_id"] == pid]
        answered = {row["article_id"] for row in value["alternatives"]}
        kept = []
        for i, row in enumerate(value["other_abstentions"]):
            target = index.targets.get(row["target_ref"])
            if (len(periods) == 1 and target is not None and target.level == "stock"
                    and target.identity_id == periods[0]["identity_id"]
                    and target.period_id in (None, pid) and row["article_id"] in answered):
                index.check_citations(row["article_id"], row["additional_evidence"],
                                      ("other_abstentions", i, "additional_evidence"))
                changes.append(("event_abstention_deduplicated", ("other_abstentions", i)))
            else:
                kept.append(row)
        value["other_abstentions"] = kept
    return value, changes


@_boundary
def decode(value: dict, payload: dict) -> dict:
    """Exact decode first, then bounded deterministic delivery recovery."""
    from src.sa.article_review_diagnostics import observe_correction

    index = Index(payload)
    value = _checked(_model(index), value, limit=MAX_WIRE_BYTES)
    changes = []
    try:
        raw = _decode_checked(value, index)
    except CompactDeliveryError as original:
        if str(original) != "compact_target_kind":
            raise
        try:
            relocated, changes = _relocate(value, index, payload)
            if not changes:
                raise original
            raw = _decode_checked(_checked(_model(index), relocated, limit=MAX_WIRE_BYTES), index)
        except (SchemaError, ValueError, TypeError, KeyError, IndexError):
            raise original from None
    for kind, location in changes:
        observe_correction(kind, location)
    if raw["event_choice"] is not None:
        for i, row in enumerate(raw["event_choice"]["alternatives"]):
            if not row["evidence"]:
                observe_correction("alternative_evidence_optional", ("alternatives", i, "additional_evidence"))
    return raw


def _encode_row(row, index):
    value = deepcopy(row)
    aid = value["article_id"]
    refs = index.citation_refs(aid, value.pop("evidence"))
    value["additional_evidence"] = refs
    for field, original in _CLAIM_FIELDS:
        if original not in value:
            continue
        value[field] = []
        for cid in value.pop(original):
            ref = _lookup(index._claim_refs, (aid, cid))
            # The inverse uses only citations explicitly present in the canonical parent.
            selected = [citation for citation in refs if citation in index._claim_citations[ref]]
            index.check_claim_evidence(aid, ref, selected)
            value[field].append(dict(claim_ref=ref, evidence=selected))
    for cc in value.get("counterclaim_assessments", []):
        cc["claim_ref"] = _lookup(index._claim_refs, (aid, cc.pop("claim_id")))
        cc["evidence"] = index.citation_refs(aid, cc["evidence"])
    value.pop("event_id", None)
    if "target" in value:
        value["target_ref"] = _lookup(index._target_refs, _json(value.pop("target")))
    if index.event_id is None:
        del value["article_id"]
    return value


@_boundary
def encode(value: dict, payload: dict) -> dict:
    """Encode canonical JSON for fixtures; reject any field that would be lost."""
    index = Index(payload)
    raw = _checked(canonical.ComparisonResult, value, limit=canonical.MAX_RESULT_BYTES)
    _bindings(raw, index)
    event = index.event_id is not None
    stock, _, negative, abstention = (source for source, _, _ in _groups(index))
    value = dict(other_relations=[], target_gap_assessments=[])
    value.update({stock: [], negative: [], abstention: []})
    for row in raw["relations"]:
        item = _encode_row(row, index)
        if row["target"]["level"] == "stock":
            value[stock].append(item)
        else:
            for key in ("role", "subtype", "role_claims"):
                del item[key]
            value["other_relations"].append(item)
    value[negative] = [_encode_row(row, index) for row in raw["negative_stock_decisions"]]
    value[abstention] = [_encode_row(row, index) for row in raw["abstentions"]]
    if event:
        choice = raw["event_choice"]
        value.update(selected_article_id=choice["selected_article_id"], event_gap_assessments=[],
                     alternatives=[_encode_row(row, index) for row in choice["alternatives"]])
    target_refs = {t.target_key: ref for ref, t in index.targets.items()}
    for row in raw["gap_assessments"]:
        item = dict(gap_ref=_lookup(index._gap_refs, row["gap_id"]), impact=row["impact"], reason=row["reason"])
        if row["target_key"] is not None:
            item["target_ref"] = _lookup(target_refs, row["target_key"])
        value["event_gap_assessments" if row["event_id"] is not None else "target_gap_assessments"].append(item)
    return _checked(_model(index), value, limit=MAX_WIRE_BYTES)
