"""Integrated independent probes through real admission, ledger and validators."""

import asyncio
from copy import deepcopy
import json

import pytest

from src.sa.article_review_assets import ReviewAssets, resolve_review_root
from src.sa.article_review_failures import ReviewFailure
from src.sa.article_review_route import ReviewUnavailable, _oauth_revision
from tests.test_sa_article_review_route import private_config
from tests.test_sa_article_review_trial_entry import setup_trial, runner
from tests.test_sa_article_review_trial_probe import answer
from tests.test_sa_article_review_trial_pixel_flow import comparison_raw
from tools.dev.sa_review_trial import contracts, controller, probe
from tools.dev.sa_review_trial.ledger import TrialLedger
from tools.dev.sa_review_trial.synthetic import fixture_pins


ADAPTERS = ("openai_api", "anthropic_api", "chatgpt", "claude")


def configured(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    _, _, previous, _, contexts, _ = setup_trial(source)
    raw = previous.model_dump(mode="json")
    raw["phase"] = "probe"
    raw["rows"] = [r for r in raw["rows"] if (
        r["receipt"]["pairing"]["model"], r["receipt"]["pairing"]["effort"],
        r["receipt"]["pairing"]["adapter"]) in contracts.PROBE_MATRIX]
    assets = ReviewAssets(resolve_review_root(profile_id="synthetic", override=tmp_path / "assets"), "synthetic")
    prepared = {}
    for row in raw["rows"]:
        pair = row["receipt"]["pairing"]
        if pair["adapter"] == "chatgpt":
            from tests.test_sa_article_review_chatgpt import Tokens
            tokens = Tokens()
            contexts[row["id"]]["token_store"] = tokens
            pair["auth_revision"] = _oauth_revision(pair["credential_id"], pair["auth_mode"], tokens.record)
        row["receipt"]["limits"]["max_pixels_per_image"] = 512 * 512
        route = controller.resolve_pair(contracts.PairPlan.model_validate_json(json.dumps(row)),
            credential_store=contexts[row["id"]]["credential_store"],
            token_store=contexts[row["id"]]["token_store"])
        inputs = probe.prepare_inputs(route, assets=assets, max_output_tokens=8192)
        row["stages"] = [s.model_dump(mode="json") for s in probe.stage_plans(inputs)]
        prepared[row["id"]] = inputs
    ledger = TrialLedger.create(tmp_path / "ledger")
    raw.update(ledger_instance_id=ledger.read()["instance_id"], frozen_code=contracts.code_identity().model_dump())
    authorization = contracts.restore_authorization(raw)
    approval = contracts.TrialApproval(authorization_sha256=contracts.value_digest(raw),
        approval_reference=authorization.approval_reference, phase="probe")
    controller.issue(ledger, authorization=authorization, approval=approval, now=2.0)
    return authorization, ledger, contexts, prepared


def fake_boundary(monkeypatch, ledger, auth, row, inputs, *, a_outcome="success"):
    calls = []

    async def run(self, *, route, request):
        sid = "A" if request["stage"] == "dossier" else "B"
        attempt = ledger.read()["grants"][auth.id]["attempts"][row.id + "/" + sid]
        assert attempt["status"] == "running" and attempt["reservation"]["output_tokens"] > 0
        assert route.provenance == row.receipt.pairing
        route._dispatch_admission.check(route, request)
        calls.append((sid, deepcopy(request)))
        if row.receipt.pairing.adapter == "chatgpt" and a_outcome != "refresh_failed":
            from src.auth_drivers.chatgpt_official_transport import require_current_registration
            record = route.binding.token_store.load(provider="openai", auth_mode="chatgpt_oauth",
                                                   credential_id=route.provenance.credential_id)
            require_current_registration(record, route.binding.token_store, route.provenance.credential_id)
        if sid == "A" and a_outcome == "transport":
            raise ReviewUnavailable("review_transport_failed", failure=ReviewFailure(kind="network"))
        if sid == "A" and a_outcome == "refresh_failed":
            raise ReviewUnavailable("review_transport_failed", failure=ReviewFailure(kind="http", http_status=400))
        if sid == "A" and a_outcome == "cancel":
            raise asyncio.CancelledError()
        response = answer(route, inputs["A"])
        raw = response.raw_value
        if sid == "B":
            fixed = inputs["B"]["fixed_dossier"]["value"]
            raw = comparison_raw(inputs["B"], fixed)
            sent = json.loads(request["content"][0]["text"])
            assert sent["dossiers"] == [{k: v for k, v in fixed.items() if k != "provenance"}]
            assert "fixed_synthetic_dossier" not in json.dumps(sent)
        elif a_outcome == "validation":
            raw["coverage"]["paragraph_ids"] = ["not-a-source-paragraph"]
        elif a_outcome == "pixels":
            raw["claims"][0]["text"] = "Tavren shipped 82,730 units."
        return response.model_copy(update={"raw_json": json.dumps(raw), "usage": response.usage.model_copy(update={
            "input_tokens": 10, "output_tokens": 5})})

    monkeypatch.setattr(controller._transport(row.receipt.pairing.adapter), "run", run)
    return calls


def execute(run, row, sid, inputs):
    return asyncio.run(run.run_stage(row.id, sid, inputs=inputs[sid],
        build=probe.build_request, validate=probe.validate_result))


def selected(auth, adapter):
    return next(r for r in auth.rows if r.receipt.pairing.adapter == adapter)


def assert_report(auth, ledger, row, inputs):
    attempts = ledger.read()["grants"][auth.id]["attempts"]
    report = controller.matrix_report(auth, attempts)
    assert len(report) == 4
    assert {(r["model"], r["effort"], r["adapter"]) for r in report} == contracts.PROBE_MATRIX
    assert all(r["live_capability_eligible"] is False for r in report)
    actual = next(r for r in report if r["row_id"] == row.id)
    assert actual["input_modes"] == {"A": "synthetic_pixels", "B": "fixed_synthetic_dossier"}
    assert actual["b_result"]["status"] == "validated"
    assert actual["stage_details"]["B"] == actual["b_result"]
    generation = inputs["B"]["fixed_dossier"]["value"]["provenance"]["generation_json"]
    assert json.loads(generation)["provider"] == "fixture"
    before = ledger.read()
    with pytest.raises(ValueError, match="trial_evidence_not_ready"):
        controller.private_capability_receipt(ledger, auth.id, row.id)
    assert ledger.read() == before
    return actual, attempts


@pytest.mark.parametrize("adapter", ADAPTERS)
@pytest.mark.parametrize("outcome", ["transport", "validation", "pixels"])
def test_probe_b_survives_a_failure_for_each_channel(tmp_path, monkeypatch, adapter, outcome):
    auth, ledger, contexts, prepared = configured(tmp_path)
    row = selected(auth, adapter)
    inputs = prepared[row.id]
    calls = fake_boundary(monkeypatch, ledger, auth, row, inputs, a_outcome=outcome)
    with runner(ledger, contexts, row=row.id) as run:
        a = execute(run, row, "A", inputs)
        assert (a is not None) == (outcome == "pixels")
        assert execute(run, row, "B", inputs) is not None
        with pytest.raises(ValueError, match="trial_attempt_consumed"):
            execute(run, row, "B", inputs)
    assert [sid for sid, _ in calls] == ["A", "B"]
    report, attempts = assert_report(auth, ledger, row, inputs)
    first = attempts[row.id + "/A"]
    if outcome == "transport":
        assert first["failure"]["kind"] == "network"
        assert first["input_tokens"] is None and first["reservation"]["input_tokens"] > 0
    elif outcome == "validation":
        assert first["failure"]["kind"] == "response_validation"
        assert first["failure"]["diagnostics"]["issues"][0]["reason_code"] == "dossier_unknown_coverage"
        assert first["input_tokens"] == 10
    else:
        assert report["a_validation"]["status"] == "validated"
        assert report["pixel_assessment"]["status"] == "failed"
        assert first["evidence"]["pixel_probe_sha256"] == fixture_pins().pixel_sha256


@pytest.mark.parametrize("adapter", ADAPTERS)
def test_probe_b_can_run_before_a_and_never_issues_receipt(tmp_path, monkeypatch, adapter):
    auth, ledger, contexts, prepared = configured(tmp_path)
    row = selected(auth, adapter)
    inputs = prepared[row.id]
    calls = fake_boundary(monkeypatch, ledger, auth, row, inputs)
    checked = []
    check = probe.check_stage
    def observe(stage, **kwargs):
        checked.append(stage.id)
        return check(stage, **kwargs)
    monkeypatch.setattr(probe, "check_stage", observe)
    with runner(ledger, contexts, row=row.id) as run:
        assert execute(run, row, "B", inputs) is not None
        assert row.id + "/A" not in ledger.read()["grants"][auth.id]["attempts"]
        assert execute(run, row, "A", inputs).pixel_assessment.status == "passed"
    assert [sid for sid, _ in calls] == checked == ["B", "A"]
    report, _ = assert_report(auth, ledger, row, inputs)
    assert report["status"] == "validated" and report["pixel_assessment"]["status"] == "passed"


@pytest.mark.parametrize("adapter", ADAPTERS)
def test_probe_cancellation_still_closes_and_retains_pending_usage(tmp_path, monkeypatch, adapter):
    auth, ledger, contexts, prepared = configured(tmp_path)
    row = selected(auth, adapter)
    inputs = prepared[row.id]
    calls = fake_boundary(monkeypatch, ledger, auth, row, inputs, a_outcome="cancel")
    with runner(ledger, contexts, row=row.id) as run:
        with pytest.raises(asyncio.CancelledError):
            execute(run, row, "A", inputs)
        with pytest.raises(ValueError, match="trial_closed"):
            execute(run, row, "B", inputs)
    grant = ledger.read()["grants"][auth.id]
    assert grant["status"] == "closed" and grant["reason"] == "interrupted"
    assert grant["attempts"][row.id + "/A"]["input_tokens"] is None
    assert grant["attempts"][row.id + "/A"]["reservation"]["input_tokens"] > 0
    assert [sid for sid, _ in calls] == ["A"]


def test_probe_official_refresh_failure_still_blocks_further_dispatch(tmp_path, monkeypatch):
    auth, ledger, contexts, prepared = configured(tmp_path)
    row = selected(auth, "chatgpt")
    inputs = prepared[row.id]
    calls = fake_boundary(monkeypatch, ledger, auth, row, inputs, a_outcome="refresh_failed")
    with runner(ledger, contexts, row=row.id) as run:
        assert execute(run, row, "A", inputs) is None
        with pytest.raises(ValueError, match="trial_closed"):
            execute(run, row, "B", inputs)
    assert ledger.read()["grants"][auth.id]["reason"] == "official_refresh_failed"
    assert [sid for sid, _ in calls] == ["A"]


def test_probe_empty_report_is_four_rows_without_changing_old_matrix(tmp_path):
    auth, ledger, _, _ = configured(tmp_path)
    report = controller.matrix_report(auth, {})
    assert len(report) == 4
    for row in report:
        assert row["stages"] == {"A": "not_run", "B": "not_run"}
        assert row["a_validation"] == row["b_result"] == dict(status="not_run", reason_code=None, failure=None)
        assert row["pixel_assessment"] == dict(status="not_run", reason_code=None)
        assert row["input_modes"]["B"] == "fixed_synthetic_dossier"
        assert row["live_capability_eligible"] is False
    previous = ledger.read()["grants"][auth.id]["authorization"]
    # The original synthetic authorization remains independently valid.
    source_auth = json.loads((tmp_path / "source/private/state.json").read_text())["grants"][auth.id]["authorization"]
    original = contracts.restore_authorization(source_auth)
    assert original.phase == "synthetic" and previous["phase"] == "probe"
    assert len(controller.matrix_report(original, {})) == 12
