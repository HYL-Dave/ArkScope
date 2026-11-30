"""The final synthetic draft explicitly freezes target-plus-event coverage."""

import pytest

from tools.dev.sa_review_trial import draft
from tools.dev.sa_review_trial.contracts import value_digest


def make(tmp_path, **kwargs):
    accounts = {adapter: dict(id=index, alias="fixture") for index, adapter in enumerate(
        ("openai_api", "chatgpt", "anthropic_api", "claude"), 1)}
    return draft.make_draft(accounts=accounts, assets_root=tmp_path / "assets",
        created_at="2026-10-30T00:00:00+00:00", expires_at="2026-10-31T15:49:31+00:00", **kwargs)


def test_event_fixture_is_bound_to_every_synthetic_row_without_changing_the_budget(tmp_path):
    value = make(tmp_path, phase="synthetic", event_coverage=True)
    inputs = value["input_templates"]
    assert inputs["B"]["event_coverage"] is True
    assert len(inputs["A"]["article"]["images"]) == 2
    assert inputs["A"]["images"]["images"][1]["failure_code"] == "image_unavailable"
    assert value["approval_reference"] is None and value["issuable"] is False
    assert len(inputs["B"]["packet"]["events"]) == 1
    assert inputs["B"]["packet"]["events"][0]["candidate_count"] == 1
    assert inputs["B"]["event_coverage_limitation"] == "single_candidate_not_competitive_selection"
    for row in value["rows"]:
        assert row["input_template_sha256"] == {sid: value_digest(item) for sid, item in inputs.items()}
        assert row["budget"] == draft.planning_budget(row["pairing"]["model"], row["pairing"]["adapter"])[0]


def test_probe_cannot_silently_acquire_the_event_template(tmp_path):
    with pytest.raises(ValueError, match="^trial_draft_event_phase_invalid$"):
        make(tmp_path, phase="probe", event_coverage=True)
