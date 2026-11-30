"""Structural judgment changes, not grading or an assertion of equal meaning."""

import json

from src.sa.article_review_decisions import ComparisonResult, MAX_RESULT_BYTES


def _key(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"))


def _snapshot(raw):
    if type(raw) is not str or len(raw.encode("utf-8")) > MAX_RESULT_BYTES:
        raise ValueError("comparison_not_comparable")
    value = ComparisonResult.model_validate_json(raw).model_dump(mode="json")
    choice = value["event_choice"]
    relations = value["relations"]
    return dict(
        main_selection=None if choice is None else (choice["event_id"], choice["selected_article_id"]),
        event_support=frozenset((a["article_id"], a["assessment"]) for a in choice["alternatives"]) if choice else frozenset(),
        roles=frozenset((r["article_id"], _key(r["target"]), r["role"], r["subtype"], r["event_id"])
                        for r in relations),
        content_types=frozenset((r["article_id"], _key(r["target"]), r["relationship"]) for r in relations),
        negative_roles=frozenset(_key({k: v for k, v in r.items()
            if k in {"article_id", "target", "role", "subtype", "event_id"}})
            for r in value["negative_stock_decisions"]),
        abstentions=frozenset((r["article_id"], _key(r["target"]), r["reason_code"]) for r in value["abstentions"]),
    )


def comparison_changes(before, after):
    """Compare parseable canonical fields; never repair, grade or discard text."""
    result = dict(status="not_comparable", changed_dimensions=None,
                  semantic_equivalence="not_assessed", correctness="not_assessed")
    try:
        left, right = _snapshot(before), _snapshot(after)
    except (ValueError, TypeError, RecursionError):
        return result
    result.update(status="compared_fields",
                  changed_dimensions=[name for name in left if left[name] != right[name]])
    return result
