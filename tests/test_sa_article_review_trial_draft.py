"""Unsigned planning must never resolve accounts, sign grants or send requests."""

import importlib
import json

import pytest


def draft():
    name = "tools.dev.sa_review_trial.draft"
    assert importlib.util.find_spec(name), "missing unsigned draft preparation"
    return importlib.import_module(name)


def test_draft_has_twelve_rows_separate_math_and_no_issuance(tmp_path, monkeypatch):
    from tools.dev.sa_review_trial import controller
    from src.sa.article_review_route import ADAPTER_VERSIONS
    def forbidden(*args, **kwargs):
        pytest.fail("draft accessed accounts or issued authority")
    monkeypatch.setattr(controller, "issue", forbidden)
    monkeypatch.setattr(controller, "resolve_pair", forbidden)
    accounts = {a: {"id": i, "alias": "private-alias"} for i, a in
                enumerate(("openai_api", "chatgpt", "anthropic_api", "claude"), 101)}
    value = draft().make_draft(accounts=accounts, assets_root=tmp_path / "assets",
        created_at="2026-10-24T00:00:00+00:00", expires_at="2026-10-26T00:00:00+00:00")
    assert value["status"] == "unsigned_draft" and value["issuable"] is False
    assert len(value["rows"]) == 12 and not (tmp_path / "state.json").exists()
    assert value["authorization_id"] is None and value["approval_reference"] is None
    for row in value["rows"]:
        assert row["account"] == accounts[row["pairing"]["adapter"]]
        assert row["pairing"]["auth_revision"] is None
        assert row["pairing"]["registration_revision"] is None
        assert row["pairing"]["adapter_version"] == ADAPTER_VERSIONS[row["pairing"]["adapter"]]
        assert row["auth_metadata"]["status"] == "unconfirmed"
        assert row["max_output_tokens"] == {"A": 128000, "B": 128000}
        budget = row["budget"]
        assert budget["estimated_input_tokens"] == 139264
        assert budget["estimated_output_tokens"] == 256000
        if row["pairing"]["adapter"] == "claude":
            assert (budget["input_tokens"], budget["output_tokens"]) == (1278528, 640000)
            assert row["max_budget_usd"] is None
            assert budget["reservation"]["assurance"] == "APPROXIMATE"
        else:
            want_input = 1328528 if row["pairing"]["provider"] == "openai" else 1278528
            assert (budget["input_tokens"], budget["output_tokens"]) == (want_input, 640000)
            assert row["max_budget_usd"] is None
        assert row["request_sha256"] == {"A": None, "B": None}
        assert row["input_sha256"] == {"A": None, "B": None}
        assert row["generation_sha256"] == {"A": None, "B": None}
        assert row["input_template_sha256"]["A"] != row["input_template_sha256"]["B"]
    summary = draft().summary(value)
    assert "private-alias" not in summary and "auth_revision" not in summary
    assert "unsigned" in summary and "unconfirmed" in summary


@pytest.mark.parametrize("model", ["claude-haiku-5-5", "claude-sonnet-5-5"])
def test_claude_draft_has_no_sdk_cost_cap_and_discloses_approximate_reservation(model):
    budget, sdk_budget = draft().planning_budget(model, "claude")
    assert sdk_budget is None
    assert budget["reservation"] == dict(input_tokens=1000000, output_tokens=128000,
        assurance="APPROXIMATE",
        method="registry_context_limit_plus_requested_output_claude_no_sdk_run_ceiling")
    assert "no whole SDK-run ceiling" in budget["reservation_source"]
    assert budget["usd_estimate"] is None


@pytest.mark.parametrize("model", ["gpt-6-luna", "gpt-6.1-sol"])
def test_chatgpt_draft_budget_discloses_siwc_approximation_with_128000_control(model):
    budget, sdk_budget = draft().planning_budget(model, "chatgpt")
    assert sdk_budget is None
    assert (budget["input_tokens"], budget["output_tokens"]) == (1328528, 640000)
    assert budget["reservation"] == dict(input_tokens=1050000, output_tokens=128000,
        assurance="APPROXIMATE", method="registry_context_limit_plus_requested_output_siwc_no_server_output_cap")
    assert "SIWC" in budget["reservation_source"]
    assert "no server output token cap" in budget["reservation_source"]
    assert "SIWC does not accept max_output_tokens; streaming byte-limit abort plus post-response token check" in budget["reservation_source"]
    assert budget["usd_estimate"] is None and budget["usd_estimate_status"] == "unknown"


def test_draft_summary_discloses_siwc_version_and_pending_generation_without_accounts():
    budget, sdk_budget = draft().planning_budget("gpt-6-luna", "chatgpt")
    value = dict(frozen_code={"revision": "0" * 40}, proposed_expires_at="2026-10-26T00:00:00+00:00",
        rows=[dict(pairing=dict(model="gpt-6-luna", effort="medium", adapter="chatgpt", adapter_version="5"),
                   budget=budget, max_budget_usd=sdk_budget)], blockers=[])
    rendered = draft().summary(value)
    assert "chatgpt | 5 |" in rendered
    assert "ChatGPT SIWC reservations are APPROXIMATE" in rendered
    assert "no server output token cap" in rendered
    assert "SIWC does not accept max_output_tokens; streaming byte-limit abort plus post-response token check" in rendered
    assert "input/generation/request hashes are unconfirmed" in rendered
    assert "unsigned; not issuable" in rendered
    assert "128,000-output-token control" in rendered
    assert "output 256,000" in rendered
    assert "8,192" not in rendered and "16,384" not in rendered
    assert "2 * 128000 requested tokens" in budget["estimate_source"]


def test_draft_rejects_secret_fields_and_nonexact_account_map(tmp_path):
    valid = {a: {"id": i, "alias": "private"} for i, a in
             enumerate(("openai_api", "chatgpt", "anthropic_api", "claude"), 101)}
    for accounts in ({}, {**valid, "extra": {}}, {**valid, "chatgpt": {"id": 101, "alias": "private", "token": "must-not-read"}}):
        with pytest.raises(ValueError, match="trial_draft_accounts_invalid"):
            draft().make_draft(accounts=accounts, assets_root=tmp_path / "assets",
                created_at="2026-10-24T00:00:00+00:00", expires_at="2026-10-26T00:00:00+00:00")


def test_metadata_failure_is_unconfirmed_not_exception_text(monkeypatch):
    from src.auth_drivers import claude_agent_sdk_runtime
    def fail():
        raise RuntimeError("private diagnostic must not escape")
    monkeypatch.setattr(claude_agent_sdk_runtime, "_cli_metadata_version", fail)
    value = draft().runtime_metadata()
    assert value["claude_cli_metadata_version"] is None
    assert "private diagnostic" not in json.dumps(value)


def test_environment_preflight_records_presence_not_values(monkeypatch):
    monkeypatch.setenv("ARKSCOPE_SA_ARTICLE_CLASSIFICATION_MODEL", "private-config-value")
    from tools.dev.sa_review_trial.controller import environment_preflight
    value = environment_preflight()
    assert value == {"task_overrides_unset": False,
                     "present_override_names": ["ARKSCOPE_SA_ARTICLE_CLASSIFICATION_MODEL"]}
    assert "private-config-value" not in json.dumps(value)


def test_v2_draft_pins_probe_and_accepts_reviewed_conservative_price_basis(tmp_path):
    accounts = {a: {"id": i, "alias": "private-alias"} for i, a in
                enumerate(("openai_api", "chatgpt", "anthropic_api", "claude"), 101)}
    value = draft().make_draft(accounts=accounts, assets_root=tmp_path / "assets",
        created_at="2026-10-24T00:00:00+00:00", expires_at="2026-10-26T00:00:00+00:00")
    for row in value["rows"]:
        assert row["probe"]["rubric_version"] == 5
        assert row["probe"]["image_sha256"] == "9204a9a79215fb64bd92821598d6c87acf1d400136c5062f467c59aff4b8fbba"
        assert row["probe"]["pixel_sha256"] == "c03064ebbacff6364b1f894111299b87ac8af881f16ec7a433b73d4ffef195b3"
        assert row["probe"]["rubric_sha256"] == "70794265f1cbecaa976ebdfdb8a879fd1b0369c9104db3dc5f3b021833b1b58f"
        assert row["pairing"]["auth_revision"] is None and row["pairing"]["registration_revision"] is None
        assert row["request_sha256"] == {"A": None, "B": None}
        if row["pairing"]["adapter"] == "claude":
            assert row["budget"]["price_basis_status"] == "accepted_conservative_planning_basis"
            assert row["budget"]["reservation"]["assurance"] == "APPROXIMATE"
    assert not any("Review price minima" in b for b in value["blockers"])
