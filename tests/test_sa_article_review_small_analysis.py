"""Analytical content is recorded independently of transaction authority."""

from copy import deepcopy

import pytest

from src.sa import article_review_comparison_delivery as delivery
from src.sa import article_review_decisions as decisions
from src.sa import article_review_reader as reader
from tests.test_sa_article_review_comparison_delivery import cases
from tests.test_sa_article_review_dossiers import assets
from tests.test_sa_article_review_decisions import source, packet_for, result, check
from tests.test_sa_article_relationship_owner import current_case as case, journal, apply, active, api


def analysis_only(raw):
    for row in raw["relations"]:
        if row["target"]["level"] == "stock":
            row.update(relationship="primary_thesis", event_id=None, role=None,
                       subtype=None, role_claim_ids=[])


@pytest.mark.parametrize("event", [False, True])
def test_role_null_analysis_survives_delivery_without_event_authority(cases, event):
    payload, raw, packet, uid, dossiers, _ = cases(event=event, gaps=False)
    analysis_only(raw)
    wire = delivery.encode(raw, payload)
    decoded = delivery.decode(wire, payload)
    validated = decisions.validate_comparison(decoded, packet=packet, unit_id=uid, dossiers=dossiers)
    analysis = next(r for r in validated.relations if r.relation.target.level == "stock")
    assert analysis.relation.relationship == "primary_thesis"
    assert analysis.relation.role is analysis.relation.subtype is analysis.relation.event_id is None
    assert analysis.eligibility.action == "stock_link"
    assert analysis.eligibility.outcome == "auto_eligible"
    assert validated.event_outcome == ("exception" if event else "not_applicable")


@pytest.mark.parametrize("fault", ["claims", "subtype", "event"])
def test_null_role_cannot_hide_partial_action_fields(cases, fault):
    _, raw, packet, uid, dossiers, _ = cases(event=True, gaps=False)
    analysis_only(raw)
    row = raw["relations"][0]
    if fault == "claims":
        row["role_claim_ids"] = row["subject_claim_ids"]
    elif fault == "subtype":
        row["subtype"] = "entry"
    else:
        row["event_id"] = uid
    with pytest.raises(decisions.ComparisonError) as caught:
        decisions.validate_comparison(raw, packet=packet, unit_id=uid, dossiers=dossiers)
    assert caught.value.reason_code == "comparison_stock_support_required"


def test_analysis_only_is_saved_and_readable_as_a_null_role_link(case):
    conn, store, _ = case
    links_before = active(conn)
    args = journal(case, kind="primary_thesis", event=False, mutate_result=analysis_only)
    receipt = apply(case, **args)
    assert receipt.status == "applied"
    assert len(active(conn)) == len(links_before) + 1
    assert active(conn)[0]["role"] is None
    assert conn.execute("SELECT COUNT(*) FROM sa_article_background_relations").fetchone()[0] == 0
    did, = receipt.decision_ids
    row = conn.execute("SELECT * FROM sa_article_review_decisions WHERE decision_id=?", (did,)).fetchone()
    output = api()._decision_output(conn, did)
    summary = reader._summary(did, dict(row), output)
    assert summary["relations"][0]["relationship"] == "primary_thesis"
    assert summary["relations"][0]["role"] is None
    assert summary["relations"][0]["eligibility"]["action"] == "stock_link"


def test_analysis_and_update_both_keep_full_exit_direction(assets):
    article, dossier, _ = source(assets)
    packet = packet_for((article,), role="exit", state="closed", entry="2026-10-01")
    raw = result(packet, (dossier,))
    raw["relations"][0]["relationship"] = "primary_thesis"
    updated = deepcopy(raw["relations"][0])
    updated["relationship"] = "substantive_update"
    raw["relations"].append(updated)
    validated = check(raw, packet, (dossier,))
    assert validated.event_outcome == "resolved"
    assert all(r.relation.role == "exit" and r.relation.subtype == "full_exit" for r in validated.relations)
    assert all(r.eligibility.action == "stock_link" for r in validated.relations)


def test_supporting_replay_keeps_entry_role_without_becoming_main(assets):
    article, selected, _ = source(assets, title="Original rationale")
    other, replay, _ = source(assets, "a2", title="Discussion replay")
    packet = packet_for((article, other))
    raw = result(packet, (selected, replay))
    raw["event_choice"]["alternatives"][1]["assessment"] = "supported"
    rel = deepcopy(raw["relations"][0])
    rel.update(article_id=replay.article_id, relationship="primary_thesis",
               evidence=[c.model_dump(mode="json") for c in replay.claims[0].evidence])
    raw["relations"].append(rel)
    validated = check(raw, packet, (selected, replay))
    assert validated.event_choice.selected_article_id == selected.article_id
    assert validated.relations[1].relation.role == "entry"
    assert validated.relations[1].eligibility.action == "none"
    assert validated.relations[1].eligibility.reasons == ("no_supported_main_selection",)
