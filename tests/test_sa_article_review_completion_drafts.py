"""Unsigned completion plans preserve pair identities and charge every new call."""

from copy import deepcopy

import pytest

from src.sa.article_review_completion import CompletionPolicy
from tests.test_sa_article_review_trial_real_draft import arguments
from tools.dev.sa_review_trial import draft, real_draft


EXPECTED_ROWS = {
    "P1": ("claude-haiku-5-5", "anthropic_api"),
    "P2": ("claude-haiku-5-5", "claude"),
    "P3": ("claude-sonnet-5-5", "anthropic_api"),
    "P4": ("claude-sonnet-5-5", "claude"),
    "P5": ("gpt-6-luna", "chatgpt"),
    "P6": ("gpt-6-luna", "openai_api"),
    "P7": ("gpt-6.1-sol", "chatgpt"),
    "P8": ("gpt-6.1-sol", "openai_api"),
    "P9": ("claude-opus-5-5", "anthropic_api"),
    "P10": ("claude-opus-5-5", "claude"),
    "P11": ("gpt-6.1-terra", "openai_api"),
    "P12": ("gpt-6.1-terra", "chatgpt"),
}


def _assert_rows(value):
    assert {row["id"]: (row["pairing"]["model"], row["pairing"]["adapter"])
            for row in value["rows"]} == EXPECTED_ROWS


def test_new_models_do_not_renumber_existing_real_rows(tmp_path):
    _assert_rows(real_draft.make_real_draft(**arguments(tmp_path)))


def test_synthetic_completion_plan_has_explicit_three_call_budget(tmp_path):
    args = arguments(tmp_path)
    value = draft.make_draft(accounts=args["accounts"], assets_root=tmp_path / "synthetic",
        created_at=args["created_at"], expires_at=args["expires_at"],
        completion=CompletionPolicy(max_repairs=2))
    _assert_rows(value)
    assert value["planned_calls_per_row"] == 2
    assert value["maximum_calls_per_row"] == 6
    assert value["maximum_calls_total"] == 72
    for row in value["rows"]:
        assert row["completion"] == {"version": "1", "max_repairs": 2}
        budget = row["budget"]
        for dimension in ("input_tokens", "output_tokens"):
            assert budget[dimension] == 6 * budget["reservation"][dimension]
        assert row["max_budget_usd"] is None
    assert value["issuable"] is False


@pytest.mark.parametrize("repairs", [0, 1, 2])
def test_real_completion_plan_counts_physical_dispatches_without_changing_sources(tmp_path, repairs):
    args = arguments(tmp_path)
    old = real_draft.make_real_draft(**args)
    value = real_draft.make_real_draft(**args, completion=CompletionPolicy(max_repairs=repairs))
    assert value["input_templates"] == old["input_templates"]
    assert value["planned_calls_per_row"] == 2
    assert value["maximum_calls_per_row"] == 2 * (1 + repairs)
    assert value["maximum_calls_total"] == 24 * (1 + repairs)
    for row in value["rows"]:
        assert row["completion"]["max_repairs"] == repairs
        for dimension in ("input_tokens", "output_tokens"):
            assert row["budget"][dimension] == 2 * (1 + repairs) * row["budget"]["reservation"][dimension]
        assert row["approval_reference"] is None
    text = real_draft.summary(value)
    assert "maximum" in text.lower() and "first" in text.lower()


@pytest.mark.parametrize("phase", ["synthetic", "real"])
def test_second_claude_account_is_explicit_only_for_opus_without_mutating_defaults(tmp_path, phase):
    args = arguments(tmp_path)
    accounts = deepcopy(args["accounts"])
    overrides = {"P10": {"id": 220, "alias": "private-second-account"}}
    if phase == "real":
        value = real_draft.make_real_draft(**args, row_accounts=overrides)
    else:
        value = draft.make_draft(accounts=args["accounts"], assets_root=tmp_path / "synthetic",
            created_at=args["created_at"], expires_at=args["expires_at"], row_accounts=overrides)
    rows = {row["id"]: row for row in value["rows"]}
    assert rows["P10"]["account"] == overrides["P10"]
    assert rows["P2"]["account"] == rows["P4"]["account"] == accounts["claude"]
    assert args["accounts"] == accounts
    summary = real_draft.summary(value) if phase == "real" else draft.summary(value)
    assert "private-second-account" not in summary


@pytest.mark.parametrize("overrides", [{"P13": {"id": 220, "alias": "x"}},
    {"P10": {"id": 220, "alias": "x", "secret": "forbidden"}},
    {"P10": {"id": True, "alias": "x"}}])
def test_real_account_override_never_admits_unknown_rows_or_extra_fields(tmp_path, overrides):
    with pytest.raises(ValueError, match="trial_draft_accounts_invalid"):
        real_draft.make_real_draft(**arguments(tmp_path), row_accounts=overrides)


def test_new_unsigned_deadline_does_not_extend_an_existing_draft(tmp_path):
    args = arguments(tmp_path)
    previous = real_draft.make_real_draft(**args)
    retained = deepcopy(previous)
    args["expires_at"] = "2026-11-04T13:00:00+00:00"
    current = real_draft.make_real_draft(**args)
    assert previous == retained
    assert current["proposed_expires_at"] == args["expires_at"]
    assert current["approval_reference"] is None and current["issuable"] is False
    args["expires_at"] = "2026-11-04T13:00:01+00:00"
    with pytest.raises(ValueError, match="trial_draft_expiry_invalid"):
        real_draft.make_real_draft(**args)


def test_explicit_new_four_group_derives_only_one_child_without_matrix_authority(tmp_path):
    import json
    from tests.test_sa_article_review_trial_entry import setup_trial
    from tools.dev.sa_review_trial.contracts import TrialAuthorization
    from tools.dev.sa_review_trial.parallel import make_group, derive_row, RowBinding

    _, _, original, _, _, _ = setup_trial(tmp_path, phase="real")
    raw = original.model_dump(mode="json")
    selected, seen = [], set()
    for row in raw["rows"]:
        pair = row["receipt"]["pairing"]
        adapter = pair["adapter"]
        if adapter in seen:
            continue
        seen.add(adapter)
        row["id"] = {"anthropic_api": "P9", "claude": "P10",
                     "openai_api": "P11", "chatgpt": "P12"}[adapter]
        pair["model"] = "gpt-6.1-terra" if pair["provider"] == "openai" else "claude-opus-5-5"
        row["receipt"]["limits"]["max_budget_usd"] = None
        row["claude_price_basis"] = None
        selected.append(row)
    raw.update(phase="synthetic", rows=selected, row_approval_references={},
        synthetic_pairings=[[r["receipt"]["pairing"][key] for key in ("model", "effort", "adapter")]
                            for r in selected])
    template = TrialAuthorization.model_validate_json(json.dumps(raw))
    group = make_group(template, bindings=tuple(RowBinding(row_id=row.id,
        authorization_id="grant-" + row.id, ledger_instance_id="ledger-" + row.id) for row in template.rows))
    child = derive_row(group, "P10")
    assert len(child.rows) == 1 and child.rows[0].id == "P10"
    assert child.group_sha256 == group.sha256
    assert "synthetic_pairings" not in child.model_dump()
    with pytest.raises(ValueError, match="trial_parallel_row_invalid"):
        derive_row(group, "P1")
