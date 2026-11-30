"""Directed tests for the two previously surviving 5L guard mutations."""

import asyncio
from copy import deepcopy

import pytest

from src.sa.article_review_gaps import dossier_gap_index
from src.sa import article_review_reader as reader
from tests.test_sa_article_review_decisions import assets, source
from tests.test_sa_article_review_executor import batch_case, setup
from tests.test_sa_article_review_partial_workflow import partial_transport


def test_incomplete_with_only_fixed_notice_is_rejected_at_gap_input(assets):
    _, dossier, _ = source(assets, n=0)
    assert len(dossier.coverage.gaps) == 1
    altered = dossier.model_copy(update={"coverage": dossier.coverage.model_copy(update={
        "retained_complete": False}), "evidence_mode": "incomplete_evidence", "complete_cache_key": None})
    with pytest.raises(ValueError, match="comparison_gap_provenance"):
        dossier_gap_index((altered,))


def test_reader_rejects_assessment_pointing_outside_its_gap_index(batch_case, monkeypatch):
    executor, fake, bid = setup(batch_case)
    partial_transport(fake, monkeypatch)
    assert asyncio.run(executor.run(bid))["state"] == "completed"
    conn, store = batch_case[:2]
    did = conn.execute("SELECT decision_id FROM sa_article_review_decisions").fetchone()[0]
    original = reader._Evidence.decision

    def substitute(self, decision_id):
        row, output, refs = original(self, decision_id)
        output = deepcopy(output)
        output["validated_decision"]["gap_assessments"][0]["gap_id"] = "f" * 64
        return row, output, refs

    monkeypatch.setattr(reader._Evidence, "decision", substitute)
    with store._connection() as reading_conn:
        with pytest.raises(ValueError, match="evidence_unavailable"):
            reader._Evidence(reading_conn, assets=store.assets).evidence(did)
