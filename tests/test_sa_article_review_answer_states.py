"""Closed per-target answers, including honest abstention and detectable omission."""

from copy import deepcopy

import pytest

from src.sa.article_review_evidence import ResearchTarget
from tests.test_sa_article_review_decisions import api, check, packet_for, result, source
from tests.test_sa_article_review_dossiers import assets


def abstention(article_id, target, **changes):
    return dict(article_id=article_id, target=target.model_dump(mode="json"),
        reason_code="subject_ambiguous", reason="The source does not identify which company the figure describes.",
        missing_evidence="An original caption identifying the company.", evidence=[], **changes)


def unanswered(assets, *, targets=None):
    article, dossier, _ = source(assets)
    packet = packet_for((article,), event=False, targets=targets)
    raw = result(packet, (dossier,))
    raw["relations"] = []
    return article, dossier, packet, raw


def test_missing_answer_is_retained_as_a_specific_pair_not_a_negative(assets):
    article, dossier, packet, raw = unanswered(assets)
    value = check(raw, packet, (dossier,)).model_dump(mode="json")
    assert value.get("missing_targets") == [dict(article_id=article.article_id,
        target=packet.scope.targets[0].model_dump(mode="json"))]
    assert value["relations"] == value["negative_stock_decisions"] == []
    assert value.get("abstentions") == []
    assert value["event_outcome"] == "not_applicable"


@pytest.mark.parametrize("reason", ["subject_ambiguous", "key_evidence_missing", "conflicting_evidence", "other"])
@pytest.mark.parametrize("cited", [False, True])
def test_explicit_abstention_is_valid_with_optional_verified_originals(assets, reason, cited):
    article, dossier, packet, raw = unanswered(assets)
    item = abstention(article.article_id, packet.scope.targets[0])
    item["reason_code"] = reason
    if cited:
        item["evidence"] = [e.model_dump(mode="json") for e in dossier.claims[0].evidence]
    raw["abstentions"] = [item]
    value = check(raw, packet, (dossier,)).model_dump(mode="json")
    assert value.get("abstentions") == [item]
    assert value.get("missing_targets") == []
    assert value["relations"] == value["negative_stock_decisions"] == []


@pytest.mark.parametrize("fault", ["wrong_article", "wrong_target", "bad_quote", "bad_version", "duplicate",
    "unknown_reason", "no_reason", "no_missing_evidence", "event_id", "role", "subtype", "action"])
def test_abstention_has_closed_scope_citations_and_no_write_authority(assets, fault):
    article, dossier, packet, raw = unanswered(assets)
    item = abstention(article.article_id, packet.scope.targets[0])
    item["evidence"] = [e.model_dump(mode="json") for e in dossier.claims[0].evidence]
    if fault == "wrong_article": item["article_id"] = "not-asked"
    elif fault == "wrong_target": item["target"]["target_key"] = "not-asked"
    elif fault == "bad_quote": item["evidence"][0]["quote"] = "not the retained source"
    elif fault == "bad_version": item["evidence"][0]["source_version_sha256"] = "0" * 64
    elif fault == "unknown_reason": item["reason_code"] = "low_relevance"
    elif fault == "no_reason": item["reason"] = ""
    elif fault == "no_missing_evidence": del item["missing_evidence"]
    elif fault in {"event_id", "role", "subtype", "action"}: item[fault] = None
    raw["abstentions"] = [item, deepcopy(item)] if fault == "duplicate" else [item]
    with pytest.raises(api().ComparisonError):
        check(raw, packet, (dossier,))


@pytest.mark.parametrize("negative", [False, True])
def test_an_answer_and_abstention_for_the_same_pair_are_invalid(assets, negative):
    article, dossier, _ = source(assets)
    packet = packet_for((article,), event=False)
    raw = result(packet, (dossier,))
    if negative:
        raw["negative_stock_decisions"] = [{k: v for k, v in raw["relations"][0].items()
            if k not in {"relationship", "keypoints"}}]
        raw["relations"] = []
    raw["abstentions"] = [abstention(article.article_id, packet.scope.targets[0])]
    with pytest.raises(api().ComparisonError):
        check(raw, packet, (dossier,))


@pytest.mark.parametrize("explicit", [False, True])
def test_one_unanswered_target_does_not_discard_another_targets_valid_answer(assets, explicit):
    article, dossier, _ = source(assets)
    stock = ResearchTarget(level="stock", target_key="ACME", identity_id="ACME", period_id="period1")
    market = ResearchTarget(level="market", target_key="US")
    packet = packet_for((article,), event=False, targets=(stock, market))
    raw = result(packet, (dossier,))
    if explicit:
        raw["abstentions"] = [abstention(article.article_id, market)]
    value = check(raw, packet, (dossier,))
    assert len(value.relations) == 1 and value.relations[0].relation.target == stock
    assert value.relations[0].eligibility.outcome == "auto_eligible"
    assert value.relations[0].relation.role is None
    dumped = value.model_dump(mode="json")
    assert dumped.get("missing_targets") == ([] if explicit else [dict(article_id=article.article_id,
        target=market.model_dump(mode="json"))])
    assert len(dumped.get("abstentions", [])) == int(explicit)


def test_event_insufficient_remains_the_event_answer_not_a_missing_target(assets):
    article, dossier, _ = source(assets)
    packet = packet_for((article,))
    raw = result(packet, (dossier,))
    raw["relations"] = []
    raw["event_choice"]["selected_article_id"] = None
    raw["event_choice"]["alternatives"][0]["assessment"] = "insufficient"
    value = check(raw, packet, (dossier,)).model_dump(mode="json")
    assert value["event_outcome"] == "exception"
    assert value.get("missing_targets") == value.get("abstentions") == []
    raw["abstentions"] = [abstention(article.article_id, packet.scope.targets[0])]
    with pytest.raises(api().ComparisonError):
        check(raw, packet, (dossier,))


def test_unrelated_judgment_is_not_a_pure_unresolved_answer(assets):
    from tests.test_sa_article_review_decisions import relation

    article, dossier, _ = source(assets)
    stock = ResearchTarget(level="stock", target_key="ACME", identity_id="ACME", period_id="period1")
    market = ResearchTarget(level="market", target_key="US")
    packet = packet_for((article,), event=False, targets=(stock, market))
    raw = result(packet, (dossier,))
    raw["relations"] = [relation(dossier, stock, kind="unrelated")]
    decision = check(raw, packet, (dossier,))
    assert decision.missing_targets and decision.relations[0].eligibility.action == "none"
    assert not api().has_only_undecided_targets(decision)


@pytest.mark.parametrize("explicit", [False, True])
def test_overlapping_group_cannot_apply_an_answer_over_an_unresolved_pair(assets, explicit):
    from src.sa.article_relationship_owner import _check_review_group_consistency

    article, dossier, packet, raw = unanswered(assets)
    if explicit:
        raw["abstentions"] = [abstention(article.article_id, packet.scope.targets[0])]
    unresolved = check(raw, packet, (dossier,))
    answered = check(result(packet, (dossier,)), packet, (dossier,))
    with pytest.raises(ValueError, match="relationship_group_conflicting_decisions"):
        _check_review_group_consistency((unresolved, answered))


def test_mixed_abstention_and_missing_answer_remain_separate_in_reader(assets):
    from src.sa.article_review_reader import _decision_status

    market = ResearchTarget(level="market", target_key="US")
    sector = ResearchTarget(level="sector", target_key="Semiconductors")
    article, dossier, packet, raw = unanswered(assets, targets=(market, sector))
    item = abstention(article.article_id, market)
    raw["abstentions"] = [item]
    decision = check(raw, packet, (dossier,))
    shown = _decision_status(decision.model_dump(mode="json"))
    assert shown["decision_status"] == "not_answered"
    assert shown["undecided_targets"] == [dict(article_id=article.article_id,
        target=market.model_dump(mode="json"), decision_status="unable_to_judge",
        reason_code=item["reason_code"], reason=item["reason"], missing_evidence=item["missing_evidence"]),
        dict(article_id=article.article_id, target=sector.model_dump(mode="json"),
             decision_status="not_answered", reason_code=None, reason=None, missing_evidence=None)]


PROMPT_RULES = (
    "Each supplied ResearchTarget is a question to answer, not a presumption of relevance.",
    "Classify incidental only with evidence of a passing mention. Use unrelated when the subjects and scope are sufficiently clear to conclude that the article provides no relevant connection to the target.",
    "For missing key evidence, ambiguous subjects or conflicting evidence, use an explicit abstention or the appropriate event alternative instead of guessing.",
    "Low relevance is not low confidence.",
    "Answer every asked article-target pair.",
    "Do not substitute subjects: another company's facts are not this company's facts.",
    "An evidenced customer, supplier or competitor connection may support background, but does not transfer the original subject's facts.",
    "Context can unambiguously identify a subject not named in one sentence.",
    "Explain indirect connections and their limits; do not require literal naming when original context establishes identity.",
    "Primary_thesis and substantive_update require source claims tied to this target.",
)


@pytest.mark.parametrize("rule", PROMPT_RULES)
def test_comparison_prompt_explicitly_carries_each_approved_answer_rule(rule):
    assert rule in " ".join(api().SYSTEM_PROMPT.split())
