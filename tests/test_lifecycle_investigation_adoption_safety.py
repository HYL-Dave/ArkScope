from dataclasses import replace
import sqlite3

import pytest

from src.ticker_identity_transition import TickerIdentityTransitionStore
from tests.lifecycle_archive_fixture import archived_decision


def test_future_current_action_is_scheduled_and_rechecked_before_applying(tmp_path):
    c = archived_decision(tmp_path, "scheduled")
    packet = c["packet"]
    assert "OLD" in c["sources"]()
    c["now"][0] = "2026-09-09T15:00:00Z"
    with sqlite3.connect(c["profile"]) as conn:
        digest = conn.execute("SELECT approved_preview_sha256 FROM ticker_identity_transitions WHERE transition_id=?", (c["transition_id"],)).fetchone()[0]
    applied = c["service"].execute_transition(c["transition_id"], preview_sha256=digest, before_write=lambda: None)
    assert applied["status"] == "applied" and "OLD" not in c["sources"]()


@pytest.mark.parametrize("mutation", ["strip_confirmation", "edit_finding"])
def test_central_writer_rejects_forged_current_authority_even_with_recomputed_preview_digest(tmp_path, mutation):
    from src.ticker_identity_transition import profile_snapshot_sha256
    c = archived_decision(tmp_path, "scheduled")
    packet = c["packet"]
    c["now"][0] = "2026-09-09T15:00:00Z"
    with sqlite3.connect(c["profile"]) as conn:
        store = TickerIdentityTransitionStore(conn, clock=lambda: c["now"][0])
        transition = store.get(c["transition_id"])
        preview = transition["approved_preview"]
        if mutation == "strip_confirmation":
            preview.pop("review_confirmation")
        elif mutation == "edit_finding":
            conn.execute("UPDATE security_lifecycle_assessments SET effective_date='2026-08-01' WHERE assessment_id=?", (transition["assessment_id"],))
        preview["preview_sha256"] = profile_snapshot_sha256(preview)
        blockers = store._provider_guard(preview, at=c["now"][0])
        assert "web_acceptance_required" in blockers or "web_acceptance_invalid" in blockers
    assert "OLD" in c["sources"]()


def test_an_archived_packet_cannot_turn_a_policy_receipt_into_human_authority(tmp_path):
    from src.ticker_identity_service import TickerIdentityConflict

    c = archived_decision(tmp_path, "scheduled")
    with sqlite3.connect(c["profile"]) as conn:
        conn.execute(
            "UPDATE ticker_identity_transitions SET approval_authority='automation_policy',"
            "automation_policy_version='synthetic',rule_id='synthetic',rule_version='v1' WHERE transition_id=?",
            (c["transition_id"],),
        )
        digest = conn.execute("SELECT approved_preview_sha256 FROM ticker_identity_transitions WHERE transition_id=?",
                              (c["transition_id"],)).fetchone()[0]
        before = tuple(conn.iterdump())
    with pytest.raises(TickerIdentityConflict, match="^fresh_provider_review_required$"):
        c["service"].execute_transition(c["transition_id"], preview_sha256=digest,
                                        before_write=lambda: pytest.fail("policy receipt reached writer"))
    with sqlite3.connect(c["profile"]) as conn:
        assert tuple(conn.iterdump()) == before
    assert "OLD" in c["sources"]()


def test_stale_provider_state_after_current_approval_blocks_the_real_due_writer(tmp_path):
    from src.security_lifecycle_listing_evidence import _evidence
    from tests.test_security_lifecycle_provider_authority import record
    c = archived_decision(tmp_path, "scheduled")
    packet = c["packet"]
    with sqlite3.connect(c["profile"]) as conn:
        digest = conn.execute("SELECT approved_preview_sha256 FROM ticker_identity_transitions WHERE transition_id=?", (c["transition_id"],)).fetchone()[0]
    c["now"][0] = "2026-09-09T15:00:00Z"
    c["checks"].record(ticker="OLD", at=c["now"][0], evidence=[_evidence(replace(record("massive_reference", "active", market="otc"), retrieved_at=c["now"][0]))], diagnostics={})
    result = c["service"].execute_transition(c["transition_id"], preview_sha256=digest, before_write=lambda: None)
    assert result["status"] == "blocked" and "OLD" in c["sources"]()


def test_current_applied_receipt_can_reverse_without_erasing_investigation_or_reenrolling_on_sa_refresh(tmp_path):
    c = archived_decision(tmp_path)
    c["tracking"].reconcile(({**c["observed"], "observed_at": "2026-09-08T01:01:00Z"},), at="2026-09-08T01:01:00Z")
    assert "OLD" not in c["sources"]()
    reversed_result = c["service"].reverse_transition(c["transition_id"], before_write=lambda: None)
    assert reversed_result["status"] == "reversed"
    assert "OLD" in c["sources"]() and c["investigation"].read(c["run_id"])["status"] == "succeeded"


def test_current_due_writer_rejects_evidence_added_after_attended_adoption(tmp_path):
    from src.security_lifecycle_investigation import SecurityLifecycleInvestigationStore
    c = archived_decision(tmp_path, "scheduled")
    packet = c["packet"]
    with sqlite3.connect(c["profile"]) as conn:
        digest = conn.execute("SELECT approved_preview_sha256 FROM ticker_identity_transitions WHERE transition_id=?", (c["transition_id"],)).fetchone()[0]
        SecurityLifecycleInvestigationStore(conn).add_evidence(case_id=packet["case_id"], run_id=None,
            kind="manual_text", adapter="manual", excerpt="New contradictory evidence", source_url=None,
            title=None, publisher=None, domain=None, source_published_at=None, retrieved_at=None,
            mime_type=None, document_status=None, at=c["now"][0])
    c["now"][0] = "2026-09-09T15:00:00Z"
    outcome = c["service"].execute_transition(c["transition_id"], preview_sha256=digest, before_write=lambda: None)
    assert outcome["status"] == "blocked"
    assert "OLD" in c["sources"]()
