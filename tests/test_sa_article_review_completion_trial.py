"""Append-only physical attempts behind one logical trial stage."""

import asyncio

import pytest

from tests.test_sa_article_review_trial_entry import (
    setup_trial, runner, execute, fake_openai, private_config,
)


def bounded(rows):
    rows[0]["completion"] = {"version": "1", "max_repairs": 2}


def test_trial_repairs_once_and_accounts_both_calls(tmp_path):
    from tools.dev.sa_review_trial.controller import _charge
    _, _, auth, ledger, contexts, _ = setup_trial(tmp_path, bounded)
    transport, client = fake_openai()
    good = client.reply
    async def deliver():
        if len(client.calls) == 1:
            bad = good.model_copy(deep=True)
            bad.output[0].content[0].text = '{"broken":'
            return bad
        return good
    client.action = deliver
    with runner(ledger, contexts) as run:
        assert execute(run, transport=transport) is not None
        with pytest.raises(ValueError, match="trial_attempt_consumed"):
            execute(run, transport=transport)
    grant = ledger.read()["grants"][auth.id]
    last = grant["attempts"]["P1/A"]
    assert last["status"] == "validated" and len(last["rounds"]) == 1
    assert last["rounds"][0]["status"] == "failed"
    assert last["rounds"][0]["result"]["visible_output"] == '{"broken":'
    assert last["completion"]["round"] == 1
    assert _charge(grant, "P1", "input_tokens") == 246
    assert _charge(grant, "P1", "output_tokens") == 90
    assert len(client.calls) == client.closed == 2
    assert [a["ordinal"] for a in [*last["rounds"], last]] == [1, 2]
    assert [a["completion_ordinal"] for a in [*last["rounds"], last]] == [1, 2]


def test_trial_exhaustion_records_all_three_answers_without_reissue(tmp_path):
    _, _, auth, ledger, contexts, _ = setup_trial(tmp_path, bounded)
    transport, client = fake_openai()
    client.reply.output[0].content[0].text = '{"broken":'
    with runner(ledger, contexts) as run:
        assert execute(run, transport=transport) is None
    last = ledger.read()["grants"][auth.id]["attempts"]["P1/A"]
    assert len(last["rounds"]) == 2 and len(client.calls) == 3
    assert last["completion_stop"] == "exhausted"
    assert len({a["request_sha256"] for a in [*last["rounds"], last]}) == 3
    assert [a["ordinal"] for a in [*last["rounds"], last]] == [1, 2, 3]


def test_reports_include_elapsed_and_refresh_from_every_round(tmp_path):
    from tools.dev.sa_review_trial.real import _telemetry
    _, _, auth, ledger, contexts, _ = setup_trial(tmp_path, bounded)
    transport, client = fake_openai()
    good = client.reply
    async def deliver():
        if len(client.calls) == 1:
            bad = good.model_copy(deep=True)
            bad.output[0].content[0].text = '{"broken":'
            return bad
        return good
    client.action = deliver
    with runner(ledger, contexts) as run:
        assert execute(run, transport=transport) is not None
    last = ledger.read()["grants"][auth.id]["attempts"]["P1/A"]
    last["seconds"] = 7.0
    last["rounds"][0]["seconds"] = 3.0
    last["rounds"][0]["token_refresh"] = dict(status="saved", attempted_at=2.0, saved_at=3.0)
    details = _telemetry(last)
    assert details["seconds"] == 10.0
    assert details["token_refreshed"] is True and details["token_refreshed_at"] == 3.0
    from tools.dev.sa_review_trial.rounds import round_summary
    summary = round_summary(last)
    assert summary["first_answer_status"] == "failed"
    assert summary["final_answer_status"] == "validated"
    assert summary["repairs_performed"] == 1


@pytest.mark.parametrize("field", ["previous_answer_sha256", "feedback_sha256"])
def test_round_reader_rejects_answer_or_feedback_chain_change(tmp_path, field):
    from tools.dev.sa_review_trial.rounds import physical_attempts
    _, _, auth, ledger, contexts, _ = setup_trial(tmp_path, bounded)
    transport, client = fake_openai()
    client.reply.output[0].content[0].text = '{"broken":'
    with runner(ledger, contexts) as run:
        assert execute(run, transport=transport) is None
    last = ledger.read()["grants"][auth.id]["attempts"]["P1/A"]
    last["completion"][field] = "f" * 64
    with pytest.raises(ValueError, match="trial_completion_history_invalid"):
        physical_attempts(last)


def test_trial_unknown_dispatch_is_not_a_content_completion(tmp_path):
    _, _, auth, ledger, contexts, _ = setup_trial(tmp_path, bounded)
    async def lost():
        raise ConnectionError("synthetic incomplete dispatch")
    transport, client = fake_openai(action=lost)
    with runner(ledger, contexts) as run:
        assert execute(run, transport=transport) is None
    last = ledger.read()["grants"][auth.id]["attempts"]["P1/A"]
    assert len(client.calls) == 1 and not last.get("rounds")
    assert last["input_tokens"] is None and last["completion_stop"] == "non_content"


def test_trial_budget_pause_does_not_reset_or_double_charge_first_round(tmp_path):
    from tools.dev.sa_review_trial.controller import _charge
    def limited(rows):
        bounded(rows)
        rows[0]["input_tokens"] = 1_050_000
    _, _, auth, ledger, contexts, _ = setup_trial(tmp_path, limited)
    transport, client = fake_openai()
    client.reply.output[0].content[0].text = '{"broken":'
    with runner(ledger, contexts) as run:
        with pytest.raises(ValueError, match="trial_budget_paused"):
            execute(run, transport=transport)
    grant = ledger.read()["grants"][auth.id]
    last = grant["attempts"]["P1/A"]
    assert grant["status"] == "paused"
    assert _charge(grant, "P1", "input_tokens") == 123
    assert len(client.calls) == 1 and not last["rounds"]


def test_trial_topup_continues_pending_repair_once(tmp_path):
    def limited(rows):
        bounded(rows)
        rows[0]["input_tokens"] = 1_050_000
    mod, contracts, auth, ledger, contexts, _ = setup_trial(tmp_path, limited)
    transport, client = fake_openai()
    good = client.reply.model_copy(deep=True)
    client.reply.output[0].content[0].text = '{"broken":'
    with pytest.raises(ValueError, match="trial_budget_paused"):
        with runner(ledger, contexts) as run:
            execute(run, transport=transport)
    grant = ledger.read()["grants"][auth.id]
    addition = dict(row_id="P1", request_id="repair-quota", approval_reference="repair-topup",
                    input_tokens=246, output_tokens=0)
    approval = contracts.TrialApproval(authorization_sha256=contracts.value_digest([grant["sha256"], addition]),
        approval_reference=addition["approval_reference"], phase="synthetic")
    mod.top_up(ledger, auth.id, **addition, approval=approval)
    client.reply = good
    with runner(ledger, contexts) as run:
        run.preflight_budget("P1", "A")
        assert execute(run, transport=transport) is not None
    last = ledger.read()["grants"][auth.id]["attempts"]["P1/A"]
    assert len(client.calls) == 2 and last["completion"]["round"] == 1
    assert last["status"] == "validated" and len(last["rounds"]) == 1
