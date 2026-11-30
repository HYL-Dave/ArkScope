"""Report changed decision fields, never infer correctness or semantic equivalence."""

from copy import deepcopy
import json

import pytest

from tests.test_sa_article_review_comparison_delivery import cases
from tests.test_sa_article_review_dossiers import assets


def compare(before, after):
    from src.sa.article_review_answer_changes import comparison_changes
    return comparison_changes(before, after)


@pytest.mark.parametrize("field,dimension", [
    ("main", "main_selection"), ("support", "event_support"),
    ("role", "roles"), ("type", "content_types"),
])
def test_changed_judgment_is_not_reported_as_format_only(cases, field, dimension):
    _, before, *_ = cases(event=True, gaps=False)
    after = deepcopy(before)
    if field == "main":
        after["event_choice"]["selected_article_id"] = None
    elif field == "support":
        after["event_choice"]["alternatives"][1]["assessment"] = "insufficient"
    else:
        after["relations"][0]["role" if field == "role" else "relationship"] = (
            "update" if field == "role" else "primary_thesis")
    difference = compare(json.dumps(before), json.dumps(after))
    assert dimension in difference["changed_dimensions"]
    assert difference["status"] == "compared_fields"
    assert difference["semantic_equivalence"] == "not_assessed"
    assert difference["correctness"] == "not_assessed"


def test_reordering_or_reason_edits_do_not_claim_equivalent_meaning(cases):
    _, before, *_ = cases(event=True, gaps=False)
    after = deepcopy(before)
    after["relations"].reverse()
    after["event_choice"]["alternatives"].reverse()
    after["event_choice"]["alternatives"][0]["reason"] = "A different explanation."
    difference = compare(json.dumps(before), json.dumps(after))
    assert difference["changed_dimensions"] == []
    assert difference["semantic_equivalence"] == "not_assessed"


@pytest.mark.parametrize("before", [None, "{", '{"schema_version":1}'])
def test_unparseable_or_noncomparison_answers_are_not_claimed_unchanged(before):
    difference = compare(before, before)
    assert difference["status"] == "not_comparable"
    assert difference["changed_dimensions"] is None
