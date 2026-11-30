"""Usage accounting, recovery and replay protection for synthetic batches."""

import asyncio
import json

import pytest

from src.sa.article_review_evidence import ReviewScope
from tests.test_sa_article_review_batches import batch_case, preview, start, private_config
from tests.test_sa_article_review_executor import api, setup, claude_case
from tests.test_sa_article_review_store import AT


def test_missing_claude_price_basis_is_rejected_before_start(batch_case, tmp_path):
    case = claude_case(batch_case, tmp_path)
    before = list(case[0].iterdump())
    with pytest.raises(ValueError, match="review_price_basis_required"):
        start(case, preview(case))
    assert list(case[0].iterdump()) == before


def test_reader_exposes_manual_recovery_without_hiding_retained_progress(batch_case):
    from src.sa.article_review_reader import read_review
    executor, _, bid = setup(batch_case)
    asyncio.run(executor.run(bid))
    api()._change(batch_case[1], bid, AT, lambda state, conn: state.update(
        recovery=dict(status="manual_intervention", reason="review_process_identity_uncertain")))
    report = read_review(batch_case[1].db_path, batch_id=bid, assets=batch_case[1].assets)
    assert report["execution"]["recovery"] == dict(status="manual_intervention", reason="review_process_identity_uncertain")
    assert report["usage"]["input_tokens"] == 80


def test_failed_stock_peer_closes_its_group_as_exception_not_permanent_interruption(batch_case):
    scope = ReviewScope(mode="articles", article_ids=("a000", "a001"), targets=batch_case[3].targets)
    executor, fake, bid = setup(batch_case, scope=scope)
    original = fake.run
    async def reject_first(**kwargs):
        request = kwargs["request"]
        fake.failure = "malformed" if (request["stage"] == "dossier" and
            json.loads(request["content"][0]["text"])["article"]["article_id"] == "a000") else None
        return await original(**kwargs)
    fake.run = reject_first
    final = asyncio.run(executor.run(bid))
    assert final["state"] == "completed_with_exceptions" and not final["receipts"]
    assert "review_conflict_group_incomplete" in final["errors"].values()
    assert sorted(step["state"] for key, step in final["steps"].items() if key.startswith("comparison:")) == ["dependency_pending", "failed"]
    assert all(step["failure_domain"] == "dependency" for key, step in final["steps"].items() if key.startswith("comparison:"))
    assert not batch_case[0].execute("SELECT 1 FROM sa_article_link_provenance").fetchall()


def test_lost_response_reservation_survives_explicit_retry_and_successful_settlement(batch_case):
    executor, fake, bid = setup(batch_case, failure="lost")
    assert asyncio.run(executor.run(bid))["state"] == "interrupted"
    with pytest.raises(ValueError, match="review_uncertain_dispatch_acknowledgement_required"):
        executor.resume(bid, request_id="no-duplicate-spend")
    assert len(fake.calls) == 1
    executor.resume(bid, request_id="ack-lost", acknowledge_uncertain_dispatch=True)
    fake.failure = None
    final = asyncio.run(executor.run(bid))
    assert final["state"] == "completed" and len(fake.calls) == 5
    assert final["usage"]["reserved_input_tokens"] == 1_050_000
    assert final["usage"]["reserved_output_tokens"] == 65536
    assert final["usage"]["input_tokens"] == 80 and final["usage"]["output_tokens"] == 40


@pytest.mark.parametrize("step_state", ["dispatching", "interrupted"])
def test_finish_refuses_orphaned_paid_steps_even_when_comparisons_applied(batch_case, monkeypatch, step_state):
    executor, _, bid = setup(batch_case)
    apply = executor._apply_ready
    def pending_step(*args, **kwargs):
        apply(*args, **kwargs)
        api()._change(batch_case[1], bid, AT, lambda state, conn: state["steps"].update(
            {"dossier:orphaned-attempt": {"state": step_state}}))
    monkeypatch.setattr(executor, "_apply_ready", pending_step)
    state = asyncio.run(executor.run(bid))
    assert state["state"] == "interrupted"
    assert state["errors"]["execution"] == "review_execution_incomplete"


def test_reservation_replay_cannot_dispatch_or_double_account(batch_case, monkeypatch):
    executor, fake, bid = setup(batch_case)
    async def replayed(bid_arg, root, key, **kwargs):
        # Race the same child request into the ledger after preparation, before
        # its attempted claim. The real dispatch guard must reject this replay.
        child = kwargs["batch"]["batch_id"]
        from src.sa.article_review_budget import token_reservation
        reservation = token_reservation(batch_case[2], max_output_tokens=65536)
        def used(state, conn):
            state["token_reservations"][child] = dict(reservation=reservation.model_dump(mode="json"),
                input_tokens=0, output_tokens=0, accounted=True)
        api()._change(batch_case[1], bid, AT, used)
        return await dispatch(bid_arg, root, key, **kwargs)
    dispatch = executor._dispatch
    monkeypatch.setattr(executor, "_dispatch", replayed)
    state = asyncio.run(executor.run(bid))
    assert "review_token_reservation_replay" in state["errors"].values()
    assert not fake.calls and state["usage"]["calls"] == 0


@pytest.mark.parametrize("dimension", ["input_tokens", "output_tokens", "reserved_input_tokens", "reserved_output_tokens"])
def test_inconsistent_token_ledger_totals_refuse_resume_without_rewriting(batch_case, dimension):
    executor, fake, bid = setup(batch_case, failure="lost")
    asyncio.run(executor.run(bid))
    api()._change(batch_case[1], bid, AT, lambda state, conn: state["usage"].update(
        {dimension: state["usage"][dimension] + 1}))
    before = api().execution_state(batch_case[1], bid)
    with pytest.raises(ValueError, match="review_token_ledger_invalid"):
        executor.resume(bid, request_id="bad-ledger", acknowledge_uncertain_dispatch=True)
    assert api().execution_state(batch_case[1], bid) == before
    assert len(fake.calls) == 1
