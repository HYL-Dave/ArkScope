"""Payload-only compact B delivery against real frozen, grouped requests."""

from copy import deepcopy
from dataclasses import FrozenInstanceError
import importlib
import json

import pytest

from src.sa import article_review_decisions as canonical
from src.sa import article_review_evidence as evidence
from src.sa.article_body_capture import encode_capture
from src.sa.article_review_batches import comparison_units
from src.sa.article_review_dossiers import PROVIDER_PAGE_NOTICE
from src.sa.article_review_wire_schema import transform_schema
from tests.sa_article_review_fixtures import create_review_case, read_snapshot
from tests.test_sa_article_review_decisions import relation, result
from tests.test_sa_article_review_dossiers import assets, prepare, raw_result, request, validate
from tests.test_sa_article_review_evidence import freeze, scope_for
from tests.test_sa_article_review_partial_evidence import add_accounting


def codec():
    name = "src.sa.article_review_comparison_delivery"
    assert importlib.util.find_spec(name), "runtime compact B delivery is missing"
    return importlib.import_module(name)


def normalized(raw):
    return canonical.ComparisonResult.model_validate_json(json.dumps(raw)).model_dump(mode="json")


def semantic(raw):
    """The type split reorders only relation and gap groups, not their contents."""
    value = deepcopy(raw)
    for key in ("relations", "gap_assessments"):
        value[key].sort(key=lambda row: json.dumps(row, sort_keys=True))
    return value


@pytest.fixture
def cases(tmp_path, assets):
    sequence = 0

    def make(*, event=False, gaps=True, images=False, counterclaims=True,
             outcome="relation", markets=1, body=None, candidates=None,
             context_level="market", target_period=True, repeat_source_citation=False,
             source_gap=False, gap_description="p0: one numeric label is unreadable"):
        nonlocal sequence
        sequence += 1
        path = tmp_path / f"sources-{sequence}.db"
        count = (2 if event else 1) if candidates is None else candidates
        writer, projection = create_review_case(path, candidate_count=count)
        text = body or "QXAT revenue and valuation support the thesis.\n\nDemand may weaken."
        if images:
            text += "\n\n![Margin chart](https://static.seekingalpha.com/chart.png)"
        capture = dict(schema_version=1, extractor_version=2,
            links=dict(observed=0, retained=0), images=dict(observed=int(images), retained=int(images)),
            unsupported_embeds=int(source_gap))
        writer.execute("UPDATE sa_articles SET body_markdown=?,body_capture_json=?",
                       (text, encode_capture(text, capture)))
        writer.commit()
        writer.close()
        pid = next(iter(projection.periods))
        targets = (evidence.ResearchTarget(level="stock", target_key="QXAT", identity_id="QXAT",
                                          period_id=pid if target_period else None),
                   *(evidence.ResearchTarget(level=context_level, target_key=f"{context_level}-{i}") for i in range(markets)))
        scope = scope_for(evidence, projection, targets=targets, **({} if event else dict(
            mode="articles", event_keys=(), article_ids=("a000",))))
        with read_snapshot(path) as conn:
            packet = freeze(evidence, conn, scope)
        uid, = comparison_units(packet)
        dossiers = []
        for article in packet.articles:
            prepared = prepare(article, assets)
            draft = raw_result(request(article, prepared, assets), article, prepared)
            if gaps:
                draft["coverage"]["gaps"] = [gap_description]
            if counterclaims:
                for cid, kind in (("c2", "counterevidence"), ("c3", "event_language")):
                    draft["claims"].append(dict(id=cid, kind=kind, subject_ids=[],
                        text="The scope of this evidence is limited.", evidence=deepcopy(draft["claims"][0]["evidence"])))
            if repeat_source_citation:
                draft["claims"][0]["evidence"].append(deepcopy(draft["claims"][0]["evidence"][0]))
            dossiers.append(validate(draft, article, prepared))
        dossiers = tuple(dossiers)
        built = canonical.build_comparison_request(packet, unit_id=uid, dossiers=dossiers, assets=assets)
        payload = json.loads(built["content"][0]["text"])
        if not dossiers:
            raw = dict(schema_version=5, input_claim_inventory=[], relations=[], negative_stock_decisions=[],
                abstentions=[], event_choice=dict(event_id=uid, selected_article_id=None, alternatives=[]),
                gap_assessments=[])
        else:
            raw = result(packet, dossiers)
            raw["abstentions"] = []
            for d in dossiers:
                raw["relations"].extend(relation(d, target, kind="background") for target in targets[1:])
            if outcome == "negative":
                row = raw["relations"].pop(0)
                if not event:
                    row.update(role="entry", subtype="entry", role_claim_ids=["c1"])
                raw["negative_stock_decisions"] = [
                    {key: val for key, val in row.items() if key in canonical.NegativeStockDecision.model_fields}]
                if event:
                    raw["event_choice"]["selected_article_id"] = None
                    raw["event_choice"]["alternatives"][0]["assessment"] = "not_supported"
            elif outcome == "abstention":
                row = raw["relations"].pop(1 if event else 0)
                raw["abstentions"] = [dict(article_id=row["article_id"], target=row["target"],
                    reason_code="key_evidence_missing", reason="The missing label could change this conclusion.",
                    missing_evidence="The unreadable numeric label.", evidence=[])]
            elif outcome == "context":
                raw["relations"][0] = relation(dossiers[0], targets[0], kind="incidental")
                if event:
                    raw["event_choice"]["selected_article_id"] = None
                    for alternative in raw["event_choice"]["alternatives"]:
                        alternative["assessment"] = "not_supported"
            elif outcome == "single":
                raw["relations"] = raw["relations"][:1]
            rows = raw["relations"] + raw["negative_stock_decisions"]
            if event:
                rows += raw["event_choice"]["alternatives"]
            for row in rows:
                if repeat_source_citation:
                    row["evidence"] = [c for i, c in enumerate(row["evidence"]) if c not in row["evidence"][:i]]
                if counterclaims:
                    row["counterclaim_assessments"] = [dict(claim_id="c2", disposition="qualifying",
                        reason="The limitation qualifies, but does not contradict, this conclusion.",
                        evidence=deepcopy(row["evidence"]))]
            add_accounting(raw, dossiers)
        canonical.validate_comparison(raw, packet=packet, unit_id=uid, dossiers=dossiers)
        return payload, normalized(raw), packet, uid, dossiers, built

    return make


@pytest.mark.parametrize("event", [False, True])
@pytest.mark.parametrize("gaps", [False, True])
@pytest.mark.parametrize("outcome", ["relation", "negative", "abstention", "context"])
def test_real_grouped_requests_round_trip_every_outcome(cases, event, gaps, outcome):
    payload, raw, packet, uid, dossiers, _ = cases(event=event, gaps=gaps, outcome=outcome, images=True)
    api = codec()
    before = deepcopy((payload, raw))
    encoded = api.encode(raw, payload)
    model = api.response_model(payload)
    assert model is (api.Transaction if event else api.General)
    model.model_validate_json(json.dumps(encoded))
    decoded = api.decode(encoded, payload)
    assert semantic(decoded) == semantic(raw)
    assert (payload, raw) == before
    assert "coverage" not in encoded and "input_claim_inventory" not in encoded
    assert decoded["input_claim_inventory"] == canonical.provided_claim_inventory(dossiers)
    assert "event_id" not in json.dumps(encoded)
    assert "source_version_sha256" not in json.dumps(encoded)
    checked = canonical.validate_comparison(decoded, packet=packet, unit_id=uid, dossiers=dossiers)
    assert not checked.missing_targets


@pytest.mark.parametrize("event", [False, True])
def test_projection_is_lossless_detached_and_host_index_is_immutable(cases, event):
    payload, _, _, _, _, built = cases(event=event, images=True)
    api = codec()
    before = deepcopy(payload)
    projected = api.project(payload)
    index = api.Index(payload)
    assert projected["host_index"] == index.table()
    citations = {row["ref"]: row for row in projected["host_index"]["citations"]}
    restored = deepcopy(projected)
    del restored["host_index"]
    for dossier in restored["dossiers"]:
        for claim in dossier["claims"]:
            claim["id"] = index.resolve_claim(dossier["article_id"], claim.pop("claim_ref"))
            assert all(isinstance(ref, str) for ref in claim["evidence"])
            assert all(citations[ref]["article_id"] == dossier["article_id"] for ref in claim["evidence"])
            claim["evidence"] = [citations[ref]["citation"] for ref in claim["evidence"]]
    assert restored == payload == before
    assert len(citations) == len(payload["dossiers"]) * 2
    assert any(row["citation"]["kind"] == "image" for row in citations.values())
    assert any(block["type"] == "image" for block in built["content"])
    with pytest.raises((FrozenInstanceError, AttributeError, TypeError)):
        index.article_ids = ("forged",)
    table = index.table()
    table["citations"][0]["citation"]["quote"] = "changed"
    payload["dossiers"][0]["claims"][0]["evidence"][0]["quote"] = "changed"
    projected["context"]["targets"].clear()
    assert index.table() != table
    assert api.project(before)["host_index"] == index.table()


@pytest.mark.parametrize("event", [False, True])
def test_model_schema_is_closed_type_specific_and_preserves_wire_constraints(cases, event):
    payload, *_ = cases(event=event)
    api = codec()
    schema = api.response_model(payload).model_json_schema()
    assert schema["additionalProperties"] is False
    assert "Mixed" not in schema["title"]
    assert not {"host_index", "schema_version", "event_id"} & schema["properties"].keys()
    if not event:
        assert "article_id" not in json.dumps(schema)
        assert not {"alternatives", "selected_article_id", "event_gap_assessments"} & schema["properties"].keys()
    context = schema["$defs"]["ContextRelation" if event else "SingleContextRelation"]["properties"]
    assert not {"role", "subtype", "role_claims", "event_id"} & context.keys()
    wire = transform_schema(schema, family="openai_strict")
    assert wire["additionalProperties"] is False


def test_type_grouping_preserves_every_row_and_within_group_order(cases):
    payload, raw, *_ = cases(event=True, markets=2)
    raw["relations"].reverse()
    raw["gap_assessments"].reverse()
    raw["event_choice"]["alternatives"].reverse()
    api = codec()
    decoded = api.decode(api.encode(raw, payload), payload)
    assert semantic(decoded) == semantic(raw)
    assert decoded["input_claim_inventory"] == raw["input_claim_inventory"]
    assert decoded["event_choice"] == raw["event_choice"]
    assert decoded["relations"] == ([r for r in raw["relations"] if r["target"]["level"] == "stock"]
        + [r for r in raw["relations"] if r["target"]["level"] != "stock"])


def test_event_with_no_candidates_uses_transaction_and_preserves_empty_coverage(cases):
    payload, raw, *_ = cases(event=True, candidates=0)
    api = codec()
    assert api.response_model(payload) is api.Transaction
    assert api.decode(api.encode(raw, payload), payload) == raw


@pytest.mark.parametrize("field,value", [
    ("additional_evidence", ["cite-999999"]), ("additional_evidence", ["cite-1", "cite-1"]),
    ("additional_evidence", ["cite-01"]), ("additional_evidence", ["cite-1\n"]), ("additional_evidence", [0]),
    ("subject_claims", []), ("target_ref", "tgt-999999"), ("target_ref", "tgt-01"),
    ("article_id", "private-source-value"), ("event_id", "f" * 64),
    ("reason", ["private-source-value"]), ("reason", float("nan")),
    ("subject_claims", [{"claim_ref": "clm-1", "evidence": ["cite-1"]}] * 2),
    ("role_claims", [{"claim_ref": "unknown-private-claim", "evidence": ["cite-1"]}]),
])
def test_bad_rows_fail_with_fixed_bounded_errors(cases, field, value):
    payload, raw, *_ = cases()
    api = codec()
    encoded = api.encode(raw, payload)
    encoded["stock_relations"][0][field] = value
    with pytest.raises(ValueError, match=r"^compact_[a-z_]+$") as caught:
        api.decode(encoded, payload)
    assert len(str(caught.value)) < 80
    assert "private" not in str(caught.value)
    assert caught.value.__context__ is None and caught.value.__cause__ is None


@pytest.mark.parametrize("location", ["stock", "alternative", "counterclaim"])
def test_event_citations_are_article_scoped(cases, location):
    payload, raw, *_ = cases(event=True)
    api = codec()
    encoded = api.encode(raw, payload)
    foreign = encoded["alternatives"][1]["additional_evidence"]
    row = encoded["event_stock_relations"][0] if location != "alternative" else encoded["alternatives"][0]
    if location == "counterclaim":
        row = row["counterclaim_assessments"][0]
    row["evidence" if location == "counterclaim" else "additional_evidence"] = foreign
    with pytest.raises(ValueError, match="^compact_cross_article_reference$"):
        api.decode(encoded, payload)


@pytest.mark.parametrize("fault", ["stock_to_other", "other_to_stock", "negative_to_other", "event_stock_abstention"])
def test_target_kind_cannot_be_smuggled_between_groups(cases, fault):
    payload, raw, *_ = cases(event=True, outcome="negative" if fault == "negative_to_other" else "abstention")
    api = codec()
    encoded = api.encode(raw, payload)
    refs = {row["target"]["level"]: row["ref"] for row in api.project(payload)["host_index"]["targets"]}
    if fault == "stock_to_other":
        encoded["event_stock_relations"][0]["target_ref"] = refs["market"]
    elif fault == "other_to_stock":
        encoded["other_relations"][0]["target_ref"] = refs["stock"]
    elif fault == "negative_to_other":
        encoded["rejected_stock_roles"][0]["target_ref"] = refs["market"]
    else:
        encoded["other_abstentions"][0]["target_ref"] = refs["stock"]
    with pytest.raises(ValueError, match="^compact_target_kind$"):
        api.decode(encoded, payload)


@pytest.mark.parametrize("fault", ["unknown", "notice", "duplicate", "unanswered_target",
    "wrong_article", "target_in_event", "event_in_target", "unassessed_alternative"])
def test_gap_refs_must_match_an_actual_article_target_or_event_outcome(cases, fault):
    payload, raw, *_ = cases(event=True, markets=2)
    api = codec()
    encoded = api.encode(raw, payload)
    table = api.project(payload)["host_index"]
    target_row = encoded["target_gap_assessments"][0]
    if fault == "unknown":
        target_row["gap_ref"] = "gap-999999"
    elif fault == "notice":
        target_row["gap_ref"] = next(g["ref"] for g in table["gaps"] if not g["assessment_required"])
    elif fault == "duplicate":
        encoded["target_gap_assessments"].append(deepcopy(target_row))
    elif fault == "unanswered_target":
        encoded["event_stock_relations"] = []
    elif fault == "wrong_article":
        stock = encoded["event_stock_relations"][0]["target_ref"]
        row = next(g for g in encoded["target_gap_assessments"] if g["target_ref"] == stock)
        row["gap_ref"] = next(g["ref"] for g in table["gaps"]
            if g["article_id"] == payload["dossiers"][1]["article_id"] and g["assessment_required"])
    elif fault == "target_in_event":
        encoded["event_gap_assessments"][0]["target_ref"] = target_row["target_ref"]
    elif fault == "event_in_target":
        del target_row["target_ref"]
    else:
        encoded["alternatives"].pop()
    with pytest.raises(ValueError, match=r"^compact_[a-z_]+$"):
        api.decode(encoded, payload)


@pytest.mark.parametrize("group", ["event_stock_relations", "other_relations", "alternatives"])
def test_duplicate_decisions_and_alternatives_are_rejected(cases, group):
    payload, raw, *_ = cases(event=True)
    api = codec()
    encoded = api.encode(raw, payload)
    encoded[group].append(deepcopy(encoded[group][0]))
    with pytest.raises(ValueError, match=r"^compact_[a-z_]+$"):
        api.decode(encoded, payload)


@pytest.mark.parametrize("fault", ["unknown_claim", "duplicate_claim",
    "unknown_alternative", "selected_article", "duplicate_counterclaim", "unknown_counterclaim"])
def test_model_owned_evidence_and_assessments_are_never_silently_repaired(cases, fault):
    payload, raw, *_ = cases(event=True)
    api = codec()
    encoded = api.encode(raw, payload)
    if fault == "unknown_claim":
        encoded["event_stock_relations"][0]["subject_claims"][0]["claim_ref"] = "unknown-private-claim"
    elif fault == "duplicate_claim":
        encoded["event_stock_relations"][0]["subject_claims"] *= 2
    elif fault == "unknown_alternative":
        encoded["alternatives"][0]["article_id"] = "unknown-private-article"
    elif fault == "selected_article":
        encoded["selected_article_id"] = "unknown-private-article"
    elif fault == "duplicate_counterclaim":
        encoded["alternatives"][0]["counterclaim_assessments"] *= 2
    else:
        encoded["alternatives"][0]["counterclaim_assessments"][0]["claim_ref"] = "unknown-private-claim"
    with pytest.raises(ValueError, match=r"^compact_[a-z_]+$"):
        api.decode(encoded, payload)


@pytest.mark.parametrize("fault", ["host_index", "canonical_field", "wrong_type_model"])
def test_answer_cannot_override_host_maps_or_select_a_different_model(cases, fault):
    payload, raw, *_ = cases()
    api = codec()
    encoded = api.encode(raw, payload)
    if fault == "host_index":
        encoded["host_index"] = {"citations": [{"ref": "c0", "citation": {"quote": "private-forgery"}}]}
    elif fault == "canonical_field":
        encoded["schema_version"] = 3
    else:
        event_payload, event_raw, *_ = cases(event=True)
        encoded = api.encode(event_raw, event_payload)
    with pytest.raises(ValueError, match="^compact_schema_invalid$"):
        api.decode(encoded, payload)


@pytest.mark.parametrize("fault", ["missing_context", "kind", "general_with_event", "event_without_event",
    "duplicate_target", "duplicate_dossier", "duplicate_gap", "gap_article", "projected_input"])
def test_only_original_builder_payload_can_define_an_index(cases, fault):
    payload, *_ = cases()
    api = codec()
    if fault == "missing_context":
        del payload["context"]
    elif fault == "kind":
        payload["context"]["kind"] = "mixed"
    elif fault == "general_with_event":
        payload["context"]["event"] = {"event_id": "f" * 64}
    elif fault == "event_without_event":
        payload["context"]["kind"] = "event"
    elif fault == "duplicate_target":
        payload["context"]["targets"].append(deepcopy(payload["context"]["targets"][0]))
    elif fault == "duplicate_dossier":
        payload["dossiers"].append(deepcopy(payload["dossiers"][0]))
    elif fault == "duplicate_gap":
        payload["dossier_gaps"].append(deepcopy(payload["dossier_gaps"][0]))
    elif fault == "gap_article":
        payload["dossier_gaps"][0]["article_id"] = "unknown-private-article"
    else:
        payload = api.project(payload)
    for function in (api.response_model, api.project, api.Index):
        with pytest.raises(ValueError, match=r"^compact_[a-z_]+$"):
            function(payload)


@pytest.mark.parametrize("field", ["role", "subtype", "role_claim_ids", "event_id"])
def test_encode_rejects_fields_that_would_otherwise_disappear(cases, field):
    payload, raw, *_ = cases()
    other = next(row for row in raw["relations"] if row["target"]["level"] != "stock")
    other[field] = {"role": "entry", "subtype": "entry", "role_claim_ids": ["c1"], "event_id": "f" * 64}[field]
    with pytest.raises(ValueError, match=r"^compact_[a-z_]+$"):
        codec().encode(raw, payload)


@pytest.mark.parametrize("event", [False, True])
def test_encode_checks_event_binding_before_eliding_it(cases, event):
    payload, raw, *_ = cases(event=event)
    raw["relations"][0]["event_id"] = None if event else "f" * 64
    with pytest.raises(ValueError, match=r"^compact_[a-z_]+$"):
        codec().encode(raw, payload)


@pytest.mark.parametrize("target_period", [False, True])
def test_general_exception_only_stock_role_is_not_coerced(cases, target_period):
    payload, raw, packet, uid, dossiers, _ = cases(target_period=target_period)
    raw["relations"][0].update(role="update", subtype="addition", role_claim_ids=["c1"])
    assert canonical.validate_comparison(raw, packet=packet, unit_id=uid, dossiers=dossiers).relations[0].eligibility.outcome == "exception"
    api = codec()
    assert semantic(api.decode(api.encode(raw, payload), payload)) == semantic(raw)


def test_decode_checks_expanded_utf8_bytes_before_return(cases, monkeypatch):
    monkeypatch.setattr(canonical, "MAX_RESULT_BYTES", 1048576)
    payload, raw, *_ = cases(gaps=False, counterclaims=False, markets=40,
                             body="\u754c" * 9000, outcome="single")
    # Each dossier fits 1 MiB; repeating its citation in decisions does not.
    api = codec()
    one = deepcopy(raw)
    one["relations"] = one["relations"][:1]
    encoded = api.encode(one, payload)
    base = deepcopy(encoded["stock_relations"][0])
    for key in ("role", "subtype", "role_claims"):
        del base[key]
    base["relationship"] = "background"
    encoded["other_relations"] = [dict(base, target_ref=row["ref"]) for row in api.project(payload)["host_index"]["targets"]
        if row["target"]["level"] == "market"]
    assert len(json.dumps(encoded).encode()) < 1048576
    with pytest.raises(ValueError, match="^compact_result_bound$"):
        api.decode(encoded, payload)


def test_total_decision_limit_is_shared_across_compact_groups(cases):
    payload, raw, *_ = cases(gaps=False, counterclaims=False, markets=99)
    api = codec()
    encoded = api.encode(raw, payload)
    assert len(api.decode(encoded, payload)["relations"]) == 100
    row = encoded["stock_relations"][0]
    row = dict(row, role="entry", subtype="entry", role_claims=row["subject_claims"])
    encoded["rejected_stock_roles"] = [dict(
        (key, value) for key, value in row.items() if key not in {"relationship", "keypoints"})]
    with pytest.raises(ValueError, match="^compact_decision_bound$"):
        api.decode(encoded, payload)


@pytest.mark.parametrize("value", [None, [], "{}", {"coverage": float("inf")},
    {"private": "x" * (6 * 1024 * 1024)}])
def test_non_object_nonfinite_and_oversized_answers_are_bounded(cases, value, monkeypatch):
    monkeypatch.setattr(codec(), "MAX_WIRE_BYTES", 6 * 1048576)
    payload, *_ = cases()
    with pytest.raises(ValueError, match=r"^compact_[a-z_]+$") as caught:
        codec().decode(value, payload)
    assert len(str(caught.value)) < 80
    if isinstance(value, dict) and "private" in value:
        assert str(caught.value) == "compact_result_bound"


@pytest.mark.parametrize("event", [False, True])
@pytest.mark.parametrize("level", ["sector", "portfolio"])
def test_all_nonstock_target_levels_remain_expressible(cases, event, level):
    payload, raw, *_ = cases(event=event, context_level=level)
    api = codec()
    assert semantic(api.decode(api.encode(raw, payload), payload)) == semantic(raw)


def test_exact_canonical_byte_limit_is_admitted_and_one_extra_byte_is_rejected(cases, monkeypatch):
    monkeypatch.setattr(canonical, "MAX_RESULT_BYTES", 1048576)
    payload, raw, packet, uid, dossiers, _ = cases(gaps=False, counterclaims=False, markets=99,
                                                  body="A" * 9000)

    def size(value):
        return len(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode())

    remaining = 1048576 - size(raw)
    assert remaining > 0
    for row in raw["relations"]:
        count = min(1000 - len(row["reason"]), remaining)
        row["reason"] += "x" * count
        remaining -= count
    assert remaining == 0 and size(raw) == 1048576
    canonical.validate_comparison(raw, packet=packet, unit_id=uid, dossiers=dossiers)
    api = codec()
    encoded = api.encode(raw, payload)
    assert api.decode(encoded, payload) == raw
    raw["relations"][0]["keypoints"][0] += "x"
    with pytest.raises(ValueError, match="^compact_result_bound$"):
        api.encode(raw, payload)
    encoded["stock_relations"][0]["keypoints"][0] += "x"
    with pytest.raises(ValueError, match="^compact_result_bound$"):
        api.decode(encoded, payload)


@pytest.mark.parametrize("fault", ["missing_counterclaim", "material_gap"])
def test_delivery_never_repairs_judgments_or_replaces_canonical_semantic_validation(cases, fault):
    payload, raw, packet, uid, dossiers, _ = cases()
    api = codec()
    encoded = api.encode(raw, payload)
    if fault == "missing_counterclaim":
        encoded["stock_relations"][0]["counterclaim_assessments"] = []
    else:
        encoded["target_gap_assessments"][0].update(impact="material", reason="A missing premise is decisive.")
    decoded = api.decode(encoded, payload)
    if fault == "missing_counterclaim":
        assert decoded["relations"][0]["counterclaim_assessments"] == []
    else:
        assert decoded["gap_assessments"][0]["impact"] == "material"
        assert decoded["gap_assessments"][0]["reason"] == "A missing premise is decisive."
    with pytest.raises(canonical.ComparisonError):
        canonical.validate_comparison(decoded, packet=packet, unit_id=uid, dossiers=dossiers)


def test_counterclaims_and_multiple_stock_roles_survive(cases):
    payload, raw, packet, uid, dossiers, _ = cases()
    contextual = deepcopy(raw["relations"][0])
    contextual.update(relationship="background", event_id=None, role=None, subtype=None, role_claim_ids=[])
    raw["relations"].append(contextual)
    other_role = deepcopy(raw["relations"][0])
    other_role.update(role="update", subtype="addition", role_claim_ids=["c1"])
    raw["relations"].append(other_role)
    canonical.validate_comparison(raw, packet=packet, unit_id=uid, dossiers=dossiers)
    api = codec()
    assert semantic(api.decode(api.encode(raw, payload), payload)) == semantic(raw)


@pytest.mark.parametrize("event", [False, True])
def test_repeated_source_citations_preserve_source_claims_but_not_duplicate_answers(cases, event):
    payload, raw, *_ = cases(event=event, images=True, repeat_source_citation=True)
    api = codec()
    projected = api.project(payload)
    assert len(projected["host_index"]["citations"]) == 2 * len(payload["dossiers"])
    table = {r["ref"]: r["citation"] for r in projected["host_index"]["citations"]}
    for original, projected_dossier in zip(payload["dossiers"], projected["dossiers"]):
        claim = projected_dossier["claims"][0]
        assert claim["evidence"][0] == claim["evidence"][-1]
        assert [table[ref] for ref in claim["evidence"]] == original["claims"][0]["evidence"]
    encoded = api.encode(raw, payload)
    assert semantic(api.decode(encoded, payload)) == semantic(raw)
    encoded["event_stock_relations" if event else "stock_relations"][0]["additional_evidence"] *= 2
    with pytest.raises(ValueError, match="^compact_duplicate_reference$"):
        api.decode(encoded, payload)
    raw["relations"][0]["evidence"] *= 2
    with pytest.raises(ValueError, match="^compact_duplicate_reference$"):
        api.encode(raw, payload)


def test_gap_origins_and_notice_like_model_gaps_are_retained_not_exempted(cases):
    payload, raw, packet, uid, dossiers, _ = cases(source_gap=True, gap_description=PROVIDER_PAGE_NOTICE)
    api = codec()
    projected = api.project(payload)
    assert projected["dossier_gaps"] == payload["dossier_gaps"]
    gaps = projected["host_index"]["gaps"]
    required = [gap for gap in gaps if gap["assessment_required"]]
    assert {gap["origin"] for gap in required} == {"system", "model"}
    assert any(gap["description"] == "model:" + PROVIDER_PAGE_NOTICE for gap in required)
    exempt = [gap for gap in gaps if not gap["assessment_required"]]
    assert len(exempt) == 1 and exempt[0]["validator_notice"]
    assert exempt[0]["description"] == PROVIDER_PAGE_NOTICE
    encoded = api.encode(raw, payload)
    assert semantic(api.decode(encoded, payload)) == semantic(raw)
    encoded["target_gap_assessments"] = [g for g in encoded["target_gap_assessments"]
        if g["gap_ref"] != required[0]["ref"]]
    decoded = api.decode(encoded, payload)
    assert all(g["gap_id"] != required[0]["gap_id"] for g in decoded["gap_assessments"])
    with pytest.raises(canonical.ComparisonError):
        canonical.validate_comparison(decoded, packet=packet, unit_id=uid, dossiers=dossiers)


@pytest.mark.parametrize("fault", ["origin", "description", "assessment_required", "validator_notice"])
def test_input_gap_origin_description_and_notice_flags_must_match_source(cases, fault):
    payload, *_ = cases(source_gap=True, gap_description=PROVIDER_PAGE_NOTICE)
    gap = next(g for g in payload["dossier_gaps"] if g["origin"] == "model")
    gap[fault] = {"origin": "system", "description": "private-forged-description",
                  "assessment_required": False, "validator_notice": True}[fault]
    with pytest.raises(ValueError, match="^compact_gap_scope$"):
        codec().project(payload)


@pytest.mark.parametrize("event", [False, True])
@pytest.mark.parametrize("missing", ["target_gap", "all_target_gaps"])
def test_decode_preserves_missing_known_gaps_for_canonical_rejection(cases, event, missing):
    payload, raw, packet, uid, dossiers, _ = cases(event=event)
    api = codec()
    encoded = api.encode(raw, payload)
    expected = deepcopy(raw)
    if missing == "target_gap":
        removed = encoded["target_gap_assessments"].pop()
        table = api.project(payload)["host_index"]
        gap = next(g for g in table["gaps"] if g["ref"] == removed["gap_ref"])
        target = next(t["target"] for t in table["targets"] if t["ref"] == removed["target_ref"])
        expected["gap_assessments"] = [g for g in expected["gap_assessments"]
            if (g["gap_id"], g["target_key"]) != (gap["gap_id"], target["target_key"])]
    else:
        encoded["target_gap_assessments"] = []
        expected["gap_assessments"] = [g for g in expected["gap_assessments"] if g["event_id"]]
    decoded = api.decode(encoded, payload)
    assert semantic(decoded) == semantic(expected)
    with pytest.raises(canonical.ComparisonError):
        canonical.validate_comparison(decoded, packet=packet, unit_id=uid, dossiers=dossiers)
    with pytest.raises(ValueError, match=r"^compact_[a-z_]+$"):
        api.encode(decoded, payload)


@pytest.mark.parametrize("missing", ["event_gap",
    "all_event_gaps", "selected_alternative", "rival_alternative", "all_alternatives"])
def test_transaction_omissions_are_retained_without_inventing_assessments_or_selection(cases, missing):
    payload, raw, packet, uid, dossiers, _ = cases(event=True)
    api = codec()
    encoded = api.encode(raw, payload)
    expected = deepcopy(raw)
    if missing == "event_gap":
        removed = encoded["event_gap_assessments"].pop()
        gap = next(g for g in api.project(payload)["host_index"]["gaps"] if g["ref"] == removed["gap_ref"])
        expected["gap_assessments"] = [g for g in expected["gap_assessments"]
            if not (g["event_id"] and g["gap_id"] == gap["gap_id"])]
    elif missing == "all_event_gaps":
        encoded["event_gap_assessments"] = []
        expected["gap_assessments"] = [g for g in expected["gap_assessments"] if g["target_key"]]
    else:
        if missing == "all_alternatives":
            removed_articles = {a["article_id"] for a in encoded["alternatives"]}
            encoded["alternatives"] = []
            expected["event_choice"]["alternatives"] = []
        else:
            offset = 0 if missing == "selected_alternative" else 1
            removed_articles = {encoded["alternatives"].pop(offset)["article_id"]}
            expected["event_choice"]["alternatives"].pop(offset)
        removed_gaps = {g["ref"] for g in api.project(payload)["host_index"]["gaps"]
                        if g["article_id"] in removed_articles}
        encoded["event_gap_assessments"] = [g for g in encoded["event_gap_assessments"]
                                             if g["gap_ref"] not in removed_gaps]
        expected["gap_assessments"] = [g for g in expected["gap_assessments"]
            if not (g["event_id"] and g["article_id"] in removed_articles)]
    decoded = api.decode(encoded, payload)
    assert semantic(decoded) == semantic(expected)
    assert decoded["event_choice"]["selected_article_id"] == raw["event_choice"]["selected_article_id"]
    with pytest.raises(canonical.ComparisonError):
        canonical.validate_comparison(decoded, packet=packet, unit_id=uid, dossiers=dossiers)
    with pytest.raises(ValueError, match=r"^compact_[a-z_]+$"):
        api.encode(decoded, payload)
