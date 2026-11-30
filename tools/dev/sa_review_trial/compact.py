"""Offline candidate wire contracts; no production adapter selects these yet.

The host index is derived from the same projected unit as canonical validation.
Numbers replace repeated objects, never judgments. Input inventory is host-owned.
"""

from copy import deepcopy
import json
from typing import Annotated, Literal

from jsonschema import Draft202012Validator, ValidationError as SchemaError
from pydantic import Field, StringConstraints, ValidationError as ModelError, create_model

from src.sa import article_review_decisions as canonical
from src.sa.article_review_dossiers import Text
from src.sa.article_review_evidence import OpaqueKey, Role
from src.sa.article_review_gaps import dossier_gap_index


PROTOTYPE_VERSION = "2"
_Closed = canonical._Closed
Ref = Annotated[str, StringConstraints(strict=True, pattern=r"^c[0-9]+$")]
TargetRef = Annotated[str, StringConstraints(strict=True, pattern=r"^t[0-9]+$")]
GapRef = Annotated[str, StringConstraints(strict=True, pattern=r"^g[0-9]+$")]
Refs = Annotated[tuple[Ref, ...], Field(min_length=1, max_length=16)]
IDs = canonical.ClaimIDs


class Counterclaim(_Closed):
    claim_id: OpaqueKey
    disposition: Literal["qualifying", "irrelevant", "identity_conflict", "role_conflict", "relationship_conflict"]
    reason: Text
    evidence: Refs


class ContextRelation(_Closed):
    article_id: OpaqueKey
    target_ref: TargetRef
    relationship: Literal["background", "incidental", "unrelated"]
    reason: Text
    keypoints: Annotated[tuple[Text, ...], Field(max_length=8)]
    subject_claim_ids: Annotated[tuple[OpaqueKey, ...], Field(min_length=1, max_length=64)]
    contradiction_claim_ids: IDs
    counterclaim_assessments: Annotated[tuple[Counterclaim, ...], Field(max_length=64)]
    evidence: Refs


class StockRelation(ContextRelation):
    relationship: canonical.Relationship
    role: Role | None
    subtype: canonical.ActionSubtype | None
    role_claim_ids: IDs


class Negative(_Closed):
    article_id: OpaqueKey
    target_ref: TargetRef
    role: Role
    subtype: canonical.ActionSubtype
    reason: Text
    subject_claim_ids: Annotated[tuple[OpaqueKey, ...], Field(min_length=1, max_length=64)]
    role_claim_ids: Annotated[tuple[OpaqueKey, ...], Field(min_length=1, max_length=64)]
    contradiction_claim_ids: IDs
    counterclaim_assessments: Annotated[tuple[Counterclaim, ...], Field(max_length=64)]
    evidence: Refs


class Abstention(_Closed):
    article_id: OpaqueKey
    target_ref: TargetRef
    reason_code: Literal["subject_ambiguous", "key_evidence_missing", "conflicting_evidence", "other"]
    reason: Text
    missing_evidence: Text
    evidence: Annotated[tuple[Ref, ...], Field(max_length=16)]


class Alternative(_Closed):
    article_id: OpaqueKey
    assessment: Literal["supported", "not_supported", "contradictory", "insufficient"]
    reason: Text
    counterclaim_assessments: Annotated[tuple[Counterclaim, ...], Field(max_length=64)]
    evidence: Refs


class EventChoice(_Closed):
    selected_article_id: OpaqueKey | None
    alternatives: Annotated[tuple[Alternative, ...], Field(max_length=20)]


class EventGap(_Closed):
    gap_ref: GapRef
    impact: Literal["non_material", "material", "unresolved"]
    reason: Text


class TargetGap(EventGap):
    target_ref: TargetRef


class MixedGap(EventGap):
    target_ref: TargetRef | None


class Mixed(_Closed):
    relations: Annotated[tuple[StockRelation, ...], Field(max_length=100)]
    negative_stock_decisions: Annotated[tuple[Negative, ...], Field(max_length=100)]
    abstentions: Annotated[tuple[Abstention, ...], Field(max_length=100)]
    event_choice: Annotated[tuple[EventChoice, ...], Field(max_length=1)]
    gap_assessments: Annotated[tuple[MixedGap, ...], Field(max_length=1024)]


def _single_article(model):
    # Preserve field constraints; only the unit's constant article ID disappears.
    return create_model("Single" + model.__name__, __base__=_Closed,
        **{name: (field.annotation, deepcopy(field)) for name, field in model.model_fields.items()
           if name != "article_id"})


SingleStock = _single_article(StockRelation)
SingleContext = _single_article(ContextRelation)
SingleNegative = _single_article(Negative)
SingleAbstention = _single_article(Abstention)


class General(_Closed):
    stock_relations: Annotated[tuple[SingleStock, ...], Field(max_length=100)]
    negative_stock_decisions: Annotated[tuple[SingleNegative, ...], Field(max_length=100)]
    other_relations: Annotated[tuple[SingleContext, ...], Field(max_length=100)]
    abstentions: Annotated[tuple[SingleAbstention, ...], Field(max_length=100)]
    target_gap_assessments: Annotated[tuple[TargetGap, ...], Field(max_length=1024)]


class Transaction(_Closed):
    selected_article_id: OpaqueKey | None
    alternatives: Annotated[tuple[Alternative, ...], Field(max_length=20)]
    event_stock_relations: Annotated[tuple[StockRelation, ...], Field(max_length=100)]
    event_stock_negatives: Annotated[tuple[Negative, ...], Field(max_length=100)]
    other_relations: Annotated[tuple[ContextRelation, ...], Field(max_length=100)]
    other_abstentions: Annotated[tuple[Abstention, ...], Field(max_length=100)]
    target_gap_assessments: Annotated[tuple[TargetGap, ...], Field(max_length=1024)]
    event_gap_assessments: Annotated[tuple[EventGap, ...], Field(max_length=1024)]


def _key(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("compact_duplicate_key")
        value[key] = item
    return value


def _constant(value):
    raise ValueError("compact_nonfinite")


class Index:
    def __init__(self, *, packet, unit_id, dossiers):
        _, _, _, ordered, event, targets, _ = canonical._context(packet, unit_id, dossiers)
        self.event = event
        self.article_ids = tuple(d.article_id for d in ordered)
        self.targets = {f"t{i}": t.model_dump(mode="json") for i, t in enumerate(targets)}
        self.gaps = {f"g{i}": deepcopy(g) for i, g in enumerate(dossier_gap_index(ordered))}
        self.citations = {}
        seen = set()
        for dossier in ordered:
            for claim in dossier.claims:
                for citation in claim.evidence:
                    value = citation.model_dump(mode="json")
                    key = (dossier.article_id, _key(value))
                    if key not in seen:
                        seen.add(key)
                        self.citations[f"c{len(self.citations)}"] = (dossier.article_id, value)

    def table(self):
        return dict(targets=[dict(ref=ref, target=deepcopy(value)) for ref, value in self.targets.items()],
            citations=[dict(ref=ref, article_id=aid, citation=deepcopy(value))
                for ref, (aid, value) in self.citations.items()],
            gaps=[dict(ref=ref, **deepcopy(value)) for ref, value in self.gaps.items()])

    def citation_refs(self, article_id, values):
        reverse = {(aid, _key(value)): ref for ref, (aid, value) in self.citations.items()}
        return [reverse[(article_id, _key(value))] for value in values]

    def resolve_citations(self, article_id, refs):
        if len(set(refs)) != len(refs):
            raise ValueError("compact_duplicate_reference")
        result = []
        for ref in refs:
            aid, value = self.citations[ref]
            if aid != article_id:
                raise ValueError("compact_cross_article_reference")
            result.append(deepcopy(value))
        return result

    def evidence(self, row, *, encode):
        value = deepcopy(row)
        aid = value["article_id"]
        convert = self.citation_refs if encode else self.resolve_citations
        value["evidence"] = convert(aid, value["evidence"])
        for cc in value.get("counterclaim_assessments", []):
            cc["evidence"] = convert(aid, cc["evidence"])
        return value

    def encode_row(self, row, *, single=False):
        value = self.evidence(row, encode=True)
        value.pop("event_id", None)
        if "target" in value:
            target = value.pop("target")
            value["target_ref"] = next(ref for ref, item in self.targets.items() if item == target)
        if single:
            value.pop("article_id")
        return value

    def decode_row(self, row, group):
        value = self.evidence(row, encode=False)
        if group == "alternative":
            return value
        target = deepcopy(self.targets[value.pop("target_ref")])
        if group == "other" and target["level"] == "stock":
            raise ValueError("compact_target_kind")
        if group in {"stock", "negative"} and target["level"] != "stock":
            raise ValueError("compact_target_kind")
        if group == "other_abstention" and target["level"] == "stock":
            raise ValueError("compact_target_kind")
        value["target"] = target
        if group in {"abstention", "other_abstention"}:
            return value
        if group == "other":
            value.update(role=None, subtype=None, role_claim_ids=[])
        contextual = value.get("relationship") in {"background", "incidental", "unrelated"}
        value["event_id"] = self.event.event_id if self.event and not contextual else None
        return value

    def encode_gap(self, row, *, mixed=False):
        value = deepcopy(row)
        value.pop("article_id")
        gap_id = value.pop("gap_id")
        value["gap_ref"] = next(ref for ref, g in self.gaps.items() if g["gap_id"] == gap_id)
        target = value.pop("target_key", None)
        value.pop("event_id", None)
        if target is not None:
            value["target_ref"] = next(ref for ref, t in self.targets.items() if t["target_key"] == target)
        elif mixed:
            value["target_ref"] = None
        return value

    def decode_gap(self, row):
        value = deepcopy(row)
        gap = self.gaps[value.pop("gap_ref")]
        if not gap["assessment_required"]:
            raise ValueError("compact_gap_scope")
        ref = value.pop("target_ref", None)
        if ref is None and self.event is None:
            raise ValueError("compact_unselected_event")
        value.update(article_id=gap["article_id"], gap_id=gap["gap_id"],
                     target_key=self.targets[ref]["target_key"] if ref is not None else None,
                     event_id=self.event.event_id if ref is None else None)
        return value


def _model(index, kind):
    if kind == "mixed":
        return Mixed
    if kind == "by_type":
        if index.event is None and len(index.article_ids) != 1:
            raise ValueError("compact_single_article_required")
        return Transaction if index.event else General
    raise ValueError("compact_unknown_format")


def encode(raw, *, packet, unit_id, dossiers, kind="by_type"):
    canonical.validate_comparison(raw, packet=packet, unit_id=unit_id, dossiers=dossiers)
    raw = canonical.ComparisonResult.model_validate_json(_key(raw)).model_dump(mode="json")
    index = Index(packet=packet, unit_id=unit_id, dossiers=dossiers)
    value = {}
    if kind == "mixed":
        value.update({key: [index.encode_row(row) for row in raw[key]]
                      for key in ("relations", "negative_stock_decisions", "abstentions")})
        value["event_choice"] = [] if raw["event_choice"] is None else [dict(
            selected_article_id=raw["event_choice"]["selected_article_id"],
            alternatives=[index.encode_row(row) for row in raw["event_choice"]["alternatives"]])]
        value["gap_assessments"] = [index.encode_gap(row, mixed=True) for row in raw["gap_assessments"]]
    else:
        is_event = index.event is not None
        stock_key = "event_stock_relations" if is_event else "stock_relations"
        neg_key = "event_stock_negatives" if is_event else "negative_stock_decisions"
        abs_key = "other_abstentions" if is_event else "abstentions"
        value.update({stock_key: [], "other_relations": [], neg_key: [], abs_key: [],
                      "target_gap_assessments": []})
        for row in raw["relations"]:
            item = index.encode_row(row, single=not is_event)
            if row["target"]["level"] == "stock":
                value[stock_key].append(item)
            else:
                for key in ("role", "subtype", "role_claim_ids"):
                    item.pop(key)
                value["other_relations"].append(item)
        value[neg_key] = [index.encode_row(row, single=not is_event) for row in raw["negative_stock_decisions"]]
        value[abs_key] = [index.encode_row(row, single=not is_event) for row in raw["abstentions"]]
        if is_event:
            choice = raw["event_choice"]
            value.update(selected_article_id=choice["selected_article_id"],
                alternatives=[index.encode_row(row) for row in choice["alternatives"]], event_gap_assessments=[])
        for row in raw["gap_assessments"]:
            value["event_gap_assessments" if row["event_id"] else "target_gap_assessments"].append(
                index.encode_gap(row))
    _model(index, kind).model_validate_json(_key(value))
    return value


def decode(payload, *, packet, unit_id, dossiers, kind="by_type"):
    """Resolve references then apply the unmodified canonical acceptance checks."""
    try:
        index = Index(packet=packet, unit_id=unit_id, dossiers=dossiers)
        model = _model(index, kind)
        value = json.loads(payload if isinstance(payload, str) else _key(payload),
                           object_pairs_hook=_object, parse_constant=_constant)
        Draft202012Validator(model.model_json_schema()).validate(value)
        model.model_validate_json(_key(value))
        raw = dict(schema_version=int(canonical.SCHEMA_VERSION), input_claim_inventory=canonical.provided_claim_inventory(dossiers), relations=[],
                   negative_stock_decisions=[], abstentions=[], event_choice=None, gap_assessments=[])
        if kind == "mixed":
            groups = (("relations", "relations", "mixed"),
                ("negative_stock_decisions", "negative_stock_decisions", "negative"),
                ("abstentions", "abstentions", "abstention"))
            choice = value["event_choice"][0] if value["event_choice"] else None
            gaps = value["gap_assessments"]
        else:
            event = index.event is not None
            groups = (("event_stock_relations" if event else "stock_relations", "relations", "stock"),
                ("other_relations", "relations", "other"),
                ("event_stock_negatives" if event else "negative_stock_decisions", "negative_stock_decisions", "negative"),
                ("other_abstentions" if event else "abstentions", "abstentions", "other_abstention" if event else "abstention"))
            choice = value if event else None
            gaps = value["target_gap_assessments"] + value.get("event_gap_assessments", [])
            if not event:
                article_id = index.article_ids[0]
                for source, _, _ in groups:
                    value[source] = [dict(row, article_id=article_id) for row in value[source]]
        for source, dest, group in groups:
            raw[dest].extend(index.decode_row(row, group) for row in value[source])
        if choice is not None:
            if index.event is None:
                raise ValueError("compact_unselected_event")
            raw["event_choice"] = dict(event_id=index.event.event_id,
                selected_article_id=choice["selected_article_id"],
                alternatives=[index.decode_row(row, "alternative") for row in choice["alternatives"]])
        raw["gap_assessments"] = [index.decode_gap(row) for row in gaps]
        Draft202012Validator(canonical.ComparisonResult.model_json_schema()).validate(raw)
        canonical.ComparisonResult.model_validate_json(_key(raw))
        canonical.validate_comparison(raw, packet=packet, unit_id=unit_id, dossiers=dossiers)
        return raw
    except (SchemaError, ModelError):
        raise ValueError("compact_schema_invalid") from None
    except (KeyError, IndexError, StopIteration, TypeError):
        raise ValueError("compact_reference_invalid") from None
