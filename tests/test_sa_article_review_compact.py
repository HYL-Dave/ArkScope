"""Offline codec prototypes do not replace the canonical acceptance contract."""

from copy import deepcopy
import importlib
import json

import pytest

from src.sa import article_review_decisions as canonical
from src.sa.article_review_evidence import ResearchTarget
from tests.test_sa_article_review_decisions import assets, source, packet_for, result, check, relation, unit
from tests.test_sa_article_review_partial_evidence import partial, add_accounting, abstain


def codec():
    assert importlib.util.find_spec("tools.dev.sa_review_trial.compact"), "missing compact codec"
    return importlib.import_module("tools.dev.sa_review_trial.compact")


def case(assets, event=False, gap=False, outcome="relation"):
    a, d = partial(assets) if gap else source(assets, n=0)[:2]
    packet = packet_for((a,), event=event)
    raw = result(packet, (d,))
    if outcome == "negative":
        if not event:
            raw["relations"][0].update(role="entry", subtype="entry", role_claim_ids=["c1"])
        raw["negative_stock_decisions"] = [{k: v for k, v in raw["relations"].pop().items()
            if k in canonical.NegativeStockDecision.model_fields}]
        if event:
            raw["event_choice"]["selected_article_id"] = None
            raw["event_choice"]["alternatives"][0]["assessment"] = "not_supported"
    elif outcome == "abstention":
        abstain(raw, packet, d)
    elif outcome == "multiple":
        raw["relations"].append(relation(d, packet.scope.targets[0], kind="background"))
    elif outcome == "counterclaim":
        counter = d.claims[0].model_copy(update={"id": "c2", "kind": "counterevidence"})
        d = d.model_copy(update={"claims": (*d.claims, counter)})
        raw["input_claim_inventory"][0]["claim_ids"].append("c2")
        cc = dict(claim_id="c2", disposition="qualifying", reason="The risk does not negate the evidence.",
                  evidence=raw["relations"][0]["evidence"])
        raw["relations"][0]["counterclaim_assessments"] = [cc]
        if event:
            raw["event_choice"]["alternatives"][0]["counterclaim_assessments"] = [deepcopy(cc)]
    add_accounting(raw, (d,), "unresolved" if outcome == "abstention" else "non_material")
    check(raw, packet, (d,))
    return packet, (d,), canonical.ComparisonResult.model_validate_json(json.dumps(raw)).model_dump(mode="json")


@pytest.mark.parametrize("kind", ["mixed", "by_type"])
@pytest.mark.parametrize("event,outcome", [(False, "relation"), (False, "negative"),
    (False, "abstention"), (False, "multiple"), (False, "counterclaim"), (True, "relation"),
    (True, "negative"), (True, "multiple"), (True, "counterclaim")])
@pytest.mark.parametrize("gap", [False, True])
def test_legal_answers_round_trip(assets, kind, event, outcome, gap):
    packet, dossiers, raw = case(assets, event, gap, outcome)
    api = codec()
    kwargs = dict(packet=packet, unit_id=unit(packet), dossiers=dossiers, kind=kind)
    encoded = api.encode(raw, **kwargs)
    decoded = api.decode(encoded, **kwargs)
    assert decoded == raw
    assert check(decoded, packet, dossiers).model_dump() == check(raw, packet, dossiers).model_dump()
    assert "coverage" not in encoded and "input_claim_inventory" not in encoded
    assert "event_id" not in json.dumps(encoded)


@pytest.mark.parametrize("fault", ["reference_range", "reference_duplicate", "foreign_article",
    "target_range", "gap_range", "gap_duplicate", "host_inventory_injected", "unknown_field"])
def test_bad_compact_answer_cannot_bypass_original_validation(assets, fault):
    packet, dossiers, raw = case(assets, gap=True)
    api = codec()
    kwargs = dict(packet=packet, unit_id=unit(packet), dossiers=dossiers, kind="by_type")
    value = api.encode(raw, **kwargs)
    row = value["stock_relations"][0]
    if fault == "reference_range":
        row["evidence"] = ["c999999"]
    elif fault == "reference_duplicate":
        row["evidence"] *= 2
    elif fault == "foreign_article":
        row["article_id"] = "not-in-this-unit"
    elif fault == "target_range":
        row["target_ref"] = "t999999"
    elif fault == "gap_range":
        value["target_gap_assessments"][0]["gap_ref"] = "g999999"
    elif fault == "gap_duplicate":
        value["target_gap_assessments"] *= 2
    elif fault == "host_inventory_injected":
        value["input_claim_inventory"] = []
    else:
        value["event_id"] = "f" * 64
    with pytest.raises(ValueError):
        api.decode(value, **kwargs)


def test_citation_numbers_are_article_scoped_even_when_both_articles_are_in_event(assets):
    a, d, _ = source(assets, "a1", n=0)
    b, e, _ = source(assets, "a2", n=0)
    packet = packet_for((a, b))
    raw = result(packet, (d, e))
    api = codec()
    kwargs = dict(packet=packet, unit_id=unit(packet), dossiers=(d, e), kind="by_type")
    value = api.encode(raw, **kwargs)
    value["event_stock_relations"][0]["evidence"] = value["alternatives"][1]["evidence"]
    with pytest.raises(ValueError):
        api.decode(value, **kwargs)


def test_nonstock_rows_have_no_stock_or_event_fields(assets):
    a, d, _ = source(assets, n=0)
    target = ResearchTarget(level="market", target_key="market-overview")
    packet = packet_for((a,), event=False, targets=(target,))
    raw = result(packet, (d,))
    raw["relations"] = [relation(d, target, kind="background")]
    api = codec()
    kwargs = dict(packet=packet, unit_id=unit(packet), dossiers=(d,), kind="by_type")
    value = api.encode(raw, **kwargs)
    assert not value["stock_relations"]
    assert not {"role", "subtype", "role_claim_ids", "event_id"} & value["other_relations"][0].keys()
    assert api.decode(value, **kwargs)["relations"] == raw["relations"]


def test_compact_schema_is_not_an_authority_to_relax_result_size(assets, monkeypatch):
    packet, dossiers, raw = case(assets)
    api = codec()
    kwargs = dict(packet=packet, unit_id=unit(packet), dossiers=dossiers, kind="by_type")
    value = api.encode(raw, **kwargs)
    monkeypatch.setattr(canonical, "MAX_RESULT_BYTES", 1)
    with pytest.raises(ValueError):
        api.decode(value, **kwargs)


def test_grouping_may_reorder_but_preserves_every_legal_relation(assets):
    a, d, _ = source(assets, n=0)
    stock = ResearchTarget(level="stock", target_key="ACME", identity_id="ACME", period_id="period1")
    market = ResearchTarget(level="market", target_key="market-overview")
    packet = packet_for((a,), event=False, targets=(stock, market))
    raw = result(packet, (d,))
    raw["relations"].insert(0, relation(d, market, kind="incidental"))
    api = codec()
    kwargs = dict(packet=packet, unit_id=unit(packet), dossiers=(d,), kind="by_type")
    decoded = api.decode(api.encode(raw, **kwargs), **kwargs)
    assert sorted(decoded["relations"], key=lambda r: r["target"]["target_key"]) == sorted(
        raw["relations"], key=lambda r: r["target"]["target_key"])
    assert not check(decoded, packet, (d,)).missing_targets


@pytest.mark.parametrize("period", [None, "period1"])
def test_general_format_does_not_remove_exception_only_stock_roles(assets, period):
    a, d, _ = source(assets, n=0)
    target = ResearchTarget(level="stock", target_key="ACME", identity_id="ACME", period_id=period)
    packet = packet_for((a,), event=False, targets=(target,))
    raw = result(packet, (d,))
    raw["relations"][0].update(role="update", subtype="addition", role_claim_ids=["c1"])
    checked = check(raw, packet, (d,))
    assert checked.relations[0].eligibility.outcome == "exception"
    api = codec()
    kwargs = dict(packet=packet, unit_id=unit(packet), dossiers=(d,), kind="by_type")
    decoded = api.decode(api.encode(raw, **kwargs), **kwargs)
    assert decoded["relations"] == raw["relations"]


def test_decoded_result_retains_total_one_hundred_decision_limit(assets):
    a, d, _ = source(assets, n=0)
    targets = (ResearchTarget(level="stock", target_key="ACME", identity_id="ACME", period_id="period1"),
               *(ResearchTarget(level="market", target_key=f"market-{i}") for i in range(99)))
    packet = packet_for((a,), event=False, targets=targets)
    raw = result(packet, (d,))
    raw["relations"].extend(relation(d, target, kind="background") for target in targets[1:])
    api = codec()
    kwargs = dict(packet=packet, unit_id=unit(packet), dossiers=(d,), kind="by_type")
    value = api.encode(raw, **kwargs)
    negative = {k: v for k, v in value["stock_relations"][0].items()
                if k in api.Negative.model_fields}
    negative.update(role="entry", subtype="entry", role_claim_ids=["c1"])
    value["negative_stock_decisions"] = [negative]
    with pytest.raises(ValueError, match="comparison_result_invalid"):
        api.decode(value, **kwargs)
