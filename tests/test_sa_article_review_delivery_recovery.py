"""Deterministic delivery recovery never changes the substantive answer."""

from copy import deepcopy
import json

from jsonschema import Draft202012Validator
import pytest

from src.sa import article_review_comparison_delivery as compact
from src.sa import article_review_decisions as canonical
from src.sa import article_review_diagnostics as diagnostics
from tests.test_sa_article_review_comparison_delivery import cases, semantic
from tests.test_sa_article_review_dossiers import assets


def corrections(capture):
    return capture.summary().model_dump(mode="json").get("corrections", [])


@pytest.mark.parametrize("event", [False, True])
def test_stock_context_in_other_group_recovers_without_changing_answer(cases, event):
    payload, raw, packet, uid, dossiers, _ = cases(event=event, outcome="context", gaps=False)
    value = compact.encode(raw, payload)
    stock = "event_stock_relations" if event else "stock_relations"
    row = value[stock].pop(0)
    for field in ("role", "subtype", "role_claims"):
        del row[field]
    value["other_relations"].append(row)
    before = deepcopy(value)
    with diagnostics.diagnostic_scope() as capture:
        decoded = compact.decode(value, payload)
        assert corrections(capture) == [dict(kind="stock_relation_relocated",
            loc=f"other_relations.{len(value['other_relations']) - 1}")]
    assert semantic(decoded) == semantic(raw)
    assert value == before
    canonical.validate_comparison(decoded, packet=packet, unit_id=uid, dossiers=dossiers)


def test_nonstock_context_is_never_relocated(cases):
    payload, raw, *_ = cases(outcome="context")
    value = compact.encode(raw, payload)
    with diagnostics.diagnostic_scope() as capture:
        assert compact.decode(value, payload) == compact.decode(deepcopy(value), payload)
        assert corrections(capture) == []


def test_invalid_relocation_keeps_original_failure_and_records_no_success(cases):
    payload, raw, *_ = cases(outcome="context", gaps=False)
    value = compact.encode(raw, payload)
    row = deepcopy(value["stock_relations"][0])
    for field in ("role", "subtype", "role_claims"):
        del row[field]
    value["other_relations"].append(row)
    with diagnostics.diagnostic_scope() as capture:
        with pytest.raises(ValueError, match="^compact_target_kind$"):
            compact.decode(value, payload)
        assert corrections(capture) == []


def test_relocated_canonical_schema_error_preserves_original_code(cases, monkeypatch):
    from jsonschema import ValidationError

    payload, raw, *_ = cases(outcome="context", gaps=False)
    value = compact.encode(raw, payload)
    row = value["stock_relations"].pop(0)
    for field in ("role", "subtype", "role_claims"):
        del row[field]
    value["other_relations"].append(row)
    original = compact._checked

    def fail_canonical(model, data, **kwargs):
        if model is canonical.ComparisonResult:
            raise ValidationError("fixture canonical shape rejected")
        return original(model, data, **kwargs)

    monkeypatch.setattr(compact, "_checked", fail_canonical)
    with diagnostics.diagnostic_scope() as capture:
        with pytest.raises(ValueError, match="^compact_target_kind$"):
            compact.decode(value, payload)
        assert corrections(capture) == []


def test_recovered_shape_still_requires_the_unchanged_semantic_validator(cases):
    payload, raw, packet, uid, dossiers, _ = cases(event=True, gaps=False, outcome="context")
    value = compact.encode(raw, payload)
    row = deepcopy(value["event_stock_relations"][0])
    for field in ("role", "subtype", "role_claims"):
        del row[field]
    row["relationship"] = "background"
    value["other_relations"].append(row)
    with diagnostics.diagnostic_scope() as capture:
        decoded = compact.decode(value, payload)
        assert corrections(capture)[0]["kind"] == "stock_relation_relocated"
        with pytest.raises(canonical.ComparisonError, match="^comparison_result_invalid$"):
            canonical.validate_comparison(decoded, packet=packet, unit_id=uid, dossiers=dossiers)
        assert any(issue.reason_code == "comparison_duplicate" for issue in capture.summary().issues)


def test_duplicate_event_stock_abstention_removed_only_when_alternative_answers(cases):
    payload, raw, packet, uid, dossiers, _ = cases(event=True, gaps=False)
    value = compact.encode(raw, payload)
    index = compact.Index(payload)
    stock = next(ref for ref, target in index.targets.items() if target.level == "stock")
    value["other_abstentions"].append(dict(article_id=dossiers[0].article_id, target_ref=stock,
        reason_code="key_evidence_missing", reason="The entry timing is not established.",
        missing_evidence="An explicit entry statement.", additional_evidence=[]))
    before = deepcopy(value)
    with diagnostics.diagnostic_scope() as capture:
        decoded = compact.decode(value, payload)
        assert corrections(capture) == [dict(kind="event_abstention_deduplicated", loc="other_abstentions.0")]
    assert semantic(decoded) == semantic(raw)
    assert value == before
    canonical.validate_comparison(decoded, packet=packet, unit_id=uid, dossiers=dossiers)
    value["alternatives"] = value["alternatives"][1:]
    with pytest.raises(ValueError, match="compact_target_kind"):
        compact.decode(value, payload)


def test_other_stock_abstention_not_silently_discarded(cases):
    payload, raw, *_ = cases(event=True, gaps=False)
    value = compact.encode(raw, payload)
    payload["context"]["targets"].append(dict(level="stock", target_key="DIFFERENT",
        identity_id="DIFFERENT", period_id=None))
    value["other_abstentions"].append(dict(article_id="a000", target_ref="tgt-3",
        reason_code="key_evidence_missing", reason="No reliable evidence.",
        missing_evidence="The entity identity.", additional_evidence=[]))
    with pytest.raises(ValueError, match="compact_target_kind"):
        compact.decode(value, payload)


@pytest.mark.parametrize("bad", ["cross_article", "unknown", "duplicate"])
@pytest.mark.parametrize("bad_first", [False, True])
def test_removed_event_abstention_still_checks_every_reference(cases, bad, bad_first):
    payload, raw, *_ = cases(event=True, gaps=False)
    value = compact.encode(raw, payload)
    first, second = value["alternatives"][:2]
    row = dict(article_id=first["article_id"], target_ref=value["event_stock_relations"][0]["target_ref"],
        reason_code="key_evidence_missing", reason="Not enough detail.",
        missing_evidence="The event timing.", additional_evidence=[])
    invalid = deepcopy(row)
    ref = first["additional_evidence"][0]
    invalid["additional_evidence"] = (second["additional_evidence"] if bad == "cross_article" else
        ["cite-999999"] if bad == "unknown" else [ref, ref])
    value["other_abstentions"] = [invalid, row] if bad_first else [row, invalid]
    with diagnostics.diagnostic_scope() as capture:
        with pytest.raises(ValueError):
            compact.decode(value, payload)
        assert corrections(capture) == []


@pytest.mark.parametrize("assessment", ["insufficient", "not_supported"])
def test_unresolved_alternative_allows_empty_evidence_without_provider_schema_change(cases, assessment):
    payload, raw, packet, uid, dossiers, _ = cases(event=True, gaps=False, counterclaims=False)
    value = compact.encode(raw, payload)
    value["alternatives"][0].update(assessment=assessment, additional_evidence=[])
    value["selected_article_id"] = None
    schema = compact.Transaction.model_json_schema()
    Draft202012Validator(schema).validate(value)
    decoded = compact.decode(value, payload)
    assert decoded["event_choice"]["alternatives"][0]["evidence"] == []
    Draft202012Validator(canonical.ComparisonResult.model_json_schema()).validate(decoded)
    canonical.validate_comparison(decoded, packet=packet, unit_id=uid, dossiers=dossiers)


@pytest.mark.parametrize("assessment", ["supported", "contradictory"])
def test_substantive_alternative_still_requires_evidence_in_all_acceptance_paths(cases, assessment):
    payload, raw, packet, uid, dossiers, _ = cases(event=True, gaps=False, counterclaims=False)
    value = compact.encode(raw, payload)
    value["alternatives"][0].update(assessment=assessment, additional_evidence=[])
    with pytest.raises(ValueError, match="compact_schema_invalid"):
        compact.decode(value, payload)
    alternative = raw["event_choice"]["alternatives"][0]
    alternative.update(assessment=assessment, evidence=[])
    with pytest.raises(ValueError):
        canonical.ComparisonResult.model_validate_json(json.dumps(raw))
    # Schema covers shape; the complete canonical contract also runs Pydantic.
    Draft202012Validator(canonical.ComparisonResult.model_json_schema()).validate(raw)
    with pytest.raises(ValueError):
        canonical.validate_comparison(raw, packet=packet, unit_id=uid, dossiers=dossiers)


def test_correction_metadata_persists_without_answer_content_and_is_task_local():
    assert hasattr(diagnostics, "observe_correction")
    with diagnostics.diagnostic_scope() as outer:
        diagnostics.observe_correction("citation_normalized", ("claims", 0, "evidence", 0))
        with diagnostics.diagnostic_scope() as inner:
            assert corrections(inner) == []
        expected = [dict(kind="citation_normalized", loc="claims.0.evidence.0")]
        assert corrections(outer) == expected
        assert outer.private_record()["summary"]["corrections"] == expected
    with diagnostics.diagnostic_scope() as capture:
        with pytest.raises(ValueError):
            diagnostics.observe_correction("free-form-answer-text", ("claims", 0))
        assert corrections(capture) == []


def test_correction_locations_cannot_leak_untrusted_keys():
    assert hasattr(diagnostics, "observe_correction")
    with diagnostics.diagnostic_scope() as capture:
        diagnostics.observe_correction("citation_retargeted", ("claims", "private-secret-canary", "quote"))
        assert "private-secret-canary" not in capture.summary().model_dump_json()
        assert corrections(capture)[0]["loc"] == "claims.[key].quote"
