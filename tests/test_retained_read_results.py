"""Whole retained pages use payload bytes separately from escaped envelopes."""

import json

import pytest

from src.llm_payload_limits import MAX_MODEL_PAYLOAD_BYTES, MODEL_JSON_STRING_BYTES
from src.tools import retained_read_results as retained


def page():
    return dict(status="ok", snapshot_id="a" * 64,
        rows=[dict(text="\u5e02\u5834\U0001f4c8" * 1000 + '\\"\n' * 100)],
        pagination=dict(offset=0, limit=1, total=1, next_offset=None))


def wrapped(name, value):
    return f'<tool_output tool="{name}">\n{retained.canonical_json(value)}\n</tool_output>'


def test_shared_payload_and_escaped_envelope_allowances():
    from src.sa import article_review_reader, holding_period_reader
    assert retained.MAX_OUTPUT_BYTES == MAX_MODEL_PAYLOAD_BYTES
    assert retained.MAX_ENVELOPE_BYTES == MODEL_JSON_STRING_BYTES + 1024
    assert article_review_reader._LIMIT == MAX_MODEL_PAYLOAD_BYTES
    assert holding_period_reader._LIMIT == MAX_MODEL_PAYLOAD_BYTES


@pytest.mark.parametrize("name", sorted(retained.RETAINED_READ_TOOLS))
@pytest.mark.parametrize("wrap", [False, True])
def test_single_large_unicode_row_survives_page_and_reducer(name, wrap):
    value = page()
    assert len(retained.canonical_json(value).encode()) > 8000
    assert retained.bounded_result(name, value) is value
    payload = wrapped(name, value) if wrap else retained.canonical_json(value)
    reduced, metadata = retained.retained_read_reducer(name)(payload, budget=len(payload.encode()))
    assert reduced == payload and metadata == {}
    envelope = dict(content=[dict(type="text", text=payload)], isError=False)
    assert len(json.dumps(envelope, ensure_ascii=True).encode()) <= retained.MAX_ENVELOPE_BYTES


def test_exact_payload_boundary_does_not_charge_wrapper_bytes(monkeypatch):
    name, value = "get_sa_article_research", page()
    size = len(retained.canonical_json(value).encode())
    monkeypatch.setattr(retained, "MAX_OUTPUT_BYTES", size)
    payload = wrapped(name, value)
    assert retained.bounded_result(name, value) is value
    assert retained.retained_read_reducer(name)(payload, budget=len(payload.encode())) == (payload, {})
    monkeypatch.setattr(retained, "MAX_OUTPUT_BYTES", size - 1)
    failure = retained.bounded_result(name, value)
    assert failure["error_code"] == "sa_article_research_page_too_large"
    assert failure["snapshot_id"] == value["snapshot_id"] and "rows" not in failure


def test_exact_ascii_envelope_limit_retains_whole_page_failure(monkeypatch):
    name, value = "get_sa_article_research", page()
    envelope = dict(content=[dict(type="text", text=wrapped(name, value))], isError=False)
    size = len(json.dumps(envelope, ensure_ascii=True).encode())
    monkeypatch.setattr(retained, "MAX_ENVELOPE_BYTES", size)
    assert retained.bounded_result(name, value) is value
    monkeypatch.setattr(retained, "MAX_ENVELOPE_BYTES", size - 1)
    failure = retained.bounded_result(name, value)
    assert failure["error_code"] == "sa_article_research_page_too_large"
    assert failure["snapshot_id"] == value["snapshot_id"] and "rows" not in failure


def test_explicit_small_reducer_budget_counts_utf8_and_preserves_recovery():
    name, value = "get_sa_article_research", page()
    payload = wrapped(name, value)
    assert len(payload) < len(payload.encode())
    reduced, metadata = retained.retained_read_reducer(name)(payload, budget=len(payload))
    assert len(reduced.encode()) <= len(payload)
    failure = json.loads(reduced.split("\n", 1)[1].rsplit("\n", 1)[0])
    assert metadata == {"failure": "sa_article_research_page_too_large"}
    assert failure["snapshot_id"] == value["snapshot_id"] and "rows" not in failure
    assert failure["required_action"] == "retry_same_snapshot_with_smaller_page"
    with pytest.raises(retained.RetainedReadFailure, match="result_budget_too_small"):
        retained.retained_read_reducer(name)(payload, budget=1)
