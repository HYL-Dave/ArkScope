"""Round 5B behavioral guards using only synthetic accounts and fake clients."""

import asyncio
import json
import os
from pathlib import Path
import stat

import pytest

from tests.test_sa_article_review_trial_entry import (
    build_stage, execute, fake_openai, runner, setup_trial, validate_stage,
)


def independent_stages(rows):
    first = rows[0]["stages"][0]
    rows[0]["stages"] = [{**first, "id": stage_id} for stage_id in ("A", "B")]


def run_independent_stage(run, stage_id, transport):
    return asyncio.run(run.run_stage("P1", stage_id, inputs={"stage": "dossier"},
        build=build_stage, validate=validate_stage, transport=transport))


def validate_without_pixels(inputs, dependencies, result):
    from tools.dev.sa_review_trial.contracts import StageEvidence
    return StageEvidence(value=result.raw_value)


@pytest.mark.parametrize("dimension,reserved", [("input_tokens", 1_050_000), ("output_tokens", 8192)])
def test_unknown_usage_charges_whole_reservation_before_independent_stage(tmp_path, dimension, reserved):
    def bounded(rows):
        independent_stages(rows)
        rows[0][dimension] = reserved

    _, _, auth, ledger, contexts, _ = setup_trial(tmp_path, bounded, phase="real")

    async def fail_after_send():
        raise ConnectionError("synthetic provider failure with unknown usage")

    first, first_client = fake_openai(action=fail_after_send)
    second, second_client = fake_openai()
    with runner(ledger, contexts) as run:
        assert run_independent_stage(run, "A", first) is None
        attempt = ledger.read()["grants"][auth.id]["attempts"]["P1/A"]
        assert attempt["status"] == "failed"
        assert attempt["failure"]["kind"] == "network"
        assert attempt[dimension] is None
        assert attempt["reservation"][dimension] == reserved
        with pytest.raises(ValueError, match="^trial_budget_paused$"):
            run_independent_stage(run, "B", second)
        grant = ledger.read()["grants"][auth.id]
        assert grant["status"] == "paused"
        assert grant["paused"] == dict(row_id="P1", dimension=dimension, charged=reserved, limit=reserved)
        assert grant["attempts"] == {"P1/A": attempt}
        assert len(first_client.calls) == 1
        assert not second_client.calls
    assert ledger.read()["grants"][auth.id]["status"] == "paused"


def test_absent_pixel_evidence_cannot_produce_private_receipt(tmp_path):
    from tools.dev.sa_review_trial.contracts import callable_digest

    def no_pixels(rows):
        for stage in rows[0]["stages"]:
            stage["validator_sha256"] = callable_digest(validate_without_pixels)

    mod, _, auth, ledger, contexts, _ = setup_trial(tmp_path, no_pixels)
    clients = []
    with runner(ledger, contexts) as run:
        for stage_id, stage in (("A", "dossier"), ("B", "comparison")):
            transport, client = fake_openai(stage=stage)
            clients.append(client)
            evidence = asyncio.run(run.run_stage("P1", stage_id, inputs={"stage": stage},
                build=build_stage, validate=validate_without_pixels, transport=transport))
            assert evidence is not None and evidence.pixel_probe_sha256 is None
    before = ledger.read()
    grant = before["grants"][auth.id]
    assert grant["status"] == "closed"
    assert {key: value["status"] for key, value in grant["attempts"].items()} == {
        "P1/A": "validated", "P1/B": "validated"}
    assert all(len(client.calls) == 1 for client in clients)
    with pytest.raises(ValueError, match="^trial_evidence_not_ready$"):
        mod.private_capability_receipt(ledger, auth.id, "P1")
    assert ledger.read() == before
    assert contexts["P1"]["admission_records"][0]["status"] == "fixture_passed"


@pytest.mark.parametrize("kind", ["foreign", "subclass", "test_only"])
def test_unreviewed_transport_is_rejected_before_send(tmp_path, kind):
    from src.auth_drivers.article_review_openai_api import OpenAIReviewTransport

    _, _, auth, ledger, contexts, _ = setup_trial(tmp_path)
    reviewed, client = fake_openai()

    class ForeignTransport:
        async def run(self, **kwargs):
            return await reviewed.run(**kwargs)

    class DerivedTransport(OpenAIReviewTransport):
        pass

    transport = {
        "foreign": ForeignTransport(),
        "subclass": DerivedTransport(client=client),
        "test_only": OpenAIReviewTransport(client=client, test_only=True),
    }[kind]
    with runner(ledger, contexts) as run:
        before = ledger.read()
        with pytest.raises(ValueError, match="^trial_reviewed_transport_required$"):
            execute(run, transport=transport)
        assert ledger.read() == before
        assert not client.calls and not client.options
        assert before["grants"][auth.id]["attempts"] == {}
        assert execute(run, transport=reviewed) is not None
        assert len(client.calls) == 1


@pytest.mark.parametrize("adapter,model,budget,accepted", [
    ("claude", "claude-haiku-5-5", .2, True),
    ("claude", "claude-haiku-5-5", .1, True),
    ("claude", "claude-haiku-5-5", .3, True),
    ("claude", "claude-haiku-5-5", None, True),
    ("claude", "claude-sonnet-5-5", 1.0, True),
    ("claude", "claude-sonnet-5-5", .5, True),
    ("claude", "claude-sonnet-5-5", 1.1, True),
    ("claude", "claude-sonnet-5-5", None, True),
    ("openai_api", "gpt-6-luna", .2, False),
    ("chatgpt", "gpt-6-luna", .2, False),
    ("anthropic_api", "claude-haiku-5-5", .2, False),
    ("anthropic_api", "claude-sonnet-5-5", 1.0, False),
])
def test_optional_claude_budget_and_no_other_adapter_budget(tmp_path, adapter, model, budget, accepted):
    _, c, auth, ledger, _, _ = setup_trial(tmp_path)
    before = ledger.read()
    raw = auth.model_dump(mode="json")
    row = next(row for row in raw["rows"] if
        (row["receipt"]["pairing"]["adapter"], row["receipt"]["pairing"]["model"]) == (adapter, model))
    row["receipt"]["limits"]["max_budget_usd"] = budget
    if accepted:
        restored = c.TrialAuthorization.model_validate_json(json.dumps(raw))
        assert next(item for item in restored.rows if item.id == row["id"]).receipt.limits.max_budget_usd == budget
    else:
        reason = "trial_sdk_budget_required" if adapter == "claude" else "trial_sdk_budget_not_applicable"
        with pytest.raises(ValueError, match=reason):
            c.TrialAuthorization.model_validate_json(json.dumps(raw))
    assert ledger.read() == before


@pytest.mark.parametrize("budget", [None, .2, 1.0])
def test_claude_price_basis_required_only_for_explicit_budget(tmp_path, budget):
    _, c, auth, _, _, _ = setup_trial(tmp_path)
    row = next(row for row in auth.model_dump(mode="json")["rows"]
               if row["receipt"]["pairing"]["adapter"] == "claude")
    row["receipt"]["limits"]["max_budget_usd"] = budget
    row["claude_price_basis"] = None
    if budget is None:
        restored = c.PairPlan.model_validate_json(json.dumps(row))
        assert restored.claude_price_basis is None
        assert restored.input_tokens == restored.output_tokens == 10_000_000
    else:
        with pytest.raises(ValueError, match="trial_sdk_budget_required"):
            c.PairPlan.model_validate_json(json.dumps(row))


@pytest.mark.parametrize("budget", [None, .2])
@pytest.mark.parametrize("changes", [{"provider": "openai"}, {"model": "claude-sonnet-5-5"}])
def test_claude_pair_plan_validates_optional_price_identity(tmp_path, budget, changes):
    _, c, auth, _, _, _ = setup_trial(tmp_path)
    row = next(row for row in auth.model_dump(mode="json")["rows"]
               if row["receipt"]["pairing"]["adapter"] == "claude")
    row["receipt"]["limits"]["max_budget_usd"] = budget
    row["claude_price_basis"].update(changes)
    with pytest.raises(ValueError, match="price_model_mismatch"):
        c.PairPlan.model_validate_json(json.dumps(row))


@pytest.mark.parametrize("budget", [0, -1, True, "1", float("inf"), float("nan")])
def test_claude_pair_plan_rejects_invalid_explicit_budget(tmp_path, budget):
    _, c, auth, _, _, _ = setup_trial(tmp_path)
    row = next(row for row in auth.model_dump(mode="json")["rows"]
               if row["receipt"]["pairing"]["adapter"] == "claude")
    row["receipt"]["limits"]["max_budget_usd"] = budget
    with pytest.raises(ValueError, match="max_budget_usd"):
        c.PairPlan.model_validate_json(json.dumps(row))


@pytest.mark.parametrize("replay_delta", [1, 3_000_000])
def test_repeated_top_up_id_is_rejected_while_paused_again_without_state_change(tmp_path, replay_delta):
    def insufficient(rows):
        rows[0]["input_tokens"] = 1

    mod, c, auth, ledger, contexts, _ = setup_trial(tmp_path, insufficient)
    transport, client = fake_openai()
    addition = dict(row_id="P1", request_id="guard-top-up", approval_reference="synthetic-top-up",
        input_tokens=1, output_tokens=0)

    def approve(value):
        return c.TrialApproval(
            authorization_sha256=c.value_digest([ledger.read()["grants"][auth.id]["sha256"], value]),
            approval_reference=value["approval_reference"], phase="synthetic")

    for pause_number in range(2):
        with pytest.raises(ValueError, match="^trial_budget_paused$"):
            with runner(ledger, contexts) as run:
                execute(run, transport=transport)
        assert ledger.read()["grants"][auth.id]["status"] == "paused"
        if pause_number == 0:
            mod.top_up(ledger, auth.id, **addition, approval=approve(addition))
    before = ledger.read()
    before_bytes = (ledger.root / "state.json").read_bytes()
    assert before["grants"][auth.id]["additions"] == [addition]
    assert before["grants"][auth.id]["attempts"] == {}
    assert not client.calls
    replay = {**addition, "input_tokens": replay_delta}
    with pytest.raises(ValueError, match="^trial_budget_addition_invalid$"):
        mod.top_up(ledger, auth.id, **replay, approval=approve(replay))
    assert (ledger.root / "state.json").read_bytes() == before_bytes
    assert ledger.read() == before
    fresh = {**addition, "request_id": "guard-fresh-top-up", "input_tokens": 3_000_000}
    mod.top_up(ledger, auth.id, **fresh, approval=approve(fresh))
    with runner(ledger, contexts) as run:
        assert execute(run, transport=transport) is not None
    assert len(client.calls) == 1
    assert ledger.read()["grants"][auth.id]["additions"] == [addition, fresh]


@pytest.mark.parametrize("name", [".", "state.lock", "session.lock", "state.json"])
@pytest.mark.parametrize("defect", ["group_readable", "world_writable", "foreign_owner"])
def test_private_state_permissions_and_owner_are_required(tmp_path, monkeypatch, name, defect):
    _, _, _, ledger, contexts, _ = setup_trial(tmp_path)
    target = ledger.root if name == "." else ledger.root / name
    original_mode = stat.S_IMODE(target.lstat().st_mode)
    before = (ledger.root / "state.json").read_bytes()
    original_lstat = Path.lstat

    def foreign_owner(path, *args, **kwargs):
        info = original_lstat(path, *args, **kwargs)
        if path == target:
            fields = list(info)
            fields[4] = info.st_uid + 1
            return os.stat_result(fields)
        return info

    try:
        with monkeypatch.context() as patch:
            if defect == "foreign_owner":
                # Only ownership metadata is simulated; no chown privileges are needed.
                patch.setattr(Path, "lstat", foreign_owner)
            else:
                target.chmod(original_mode | (0o040 if defect == "group_readable" else 0o002))
            with pytest.raises(ValueError, match="^trial_private_state_required$"):
                type(ledger).open(ledger.root)
            with pytest.raises(ValueError, match="^trial_private_state_required$"):
                with runner(ledger, contexts):
                    pytest.fail("insecure private state acquired a session")
            assert (ledger.root / "state.json").read_bytes() == before
    finally:
        target.chmod(original_mode)
    assert type(ledger).open(ledger.root).read() == json.loads(before)


def test_swallowed_cancellation_closes_inside_context_and_blocks_independent_stage(tmp_path):
    _, _, auth, ledger, contexts, _ = setup_trial(tmp_path, independent_stages, phase="real")

    async def cancel_after_send():
        raise asyncio.CancelledError()

    cancelled, first_client = fake_openai(action=cancel_after_send)
    second, second_client = fake_openai()
    with runner(ledger, contexts) as run:
        with pytest.raises(asyncio.CancelledError):
            run_independent_stage(run, "A", cancelled)
        # This assertion runs before __exit__ can hide a missing immediate close.
        before = ledger.read()
        grant = before["grants"][auth.id]
        assert grant["status"] == "closed" and grant["reason"] == "interrupted"
        attempt = grant["attempts"]["P1/A"]
        assert attempt["status"] == "interrupted"
        assert attempt["input_tokens"] is None and attempt["output_tokens"] is None
        assert attempt["evidence"] is None
        with pytest.raises(ValueError, match="^trial_closed$"):
            run_independent_stage(run, "B", second)
        assert ledger.read() == before
        assert set(grant["attempts"]) == {"P1/A"}
        assert len(first_client.calls) == 1
        assert not second_client.calls
    assert ledger.read() == before
