"""Formal A validity, pixel evidence and B validity are independent outcomes."""

import asyncio
from copy import deepcopy
import json

import pytest

from src.auth_drivers.article_review_openai_api import OpenAIReviewTransport
from tests.sa_review_delivery_fixtures import delivery_result
from tests.test_sa_article_review_openai_api import FakeClient, response
from tests.test_sa_article_review_trial_entry import runner
from tests.test_sa_article_review_trial_probe import answer, configured_probe, probe


def comparison_raw(inputs, dossier):
    from src.sa.article_review_dossiers import ArticleDossier
    from tests.test_sa_article_review_partial_evidence import add_accounting
    raw = dict(schema_version=5,
        input_claim_inventory=[dict(article_id=dossier["article_id"], claim_ids=[c["id"] for c in dossier["claims"]],
            status="provided", source="host_input")],
        relations=[], negative_stock_decisions=[], event_choice=None,
        abstentions=[dict(article_id=dossier["article_id"], target=inputs["packet"]["scope"]["targets"][0],
            reason_code="other", reason="Synthetic comparison has no independent corroboration.",
            missing_evidence="Independent corroborating context.", evidence=[])])
    return add_accounting(raw, (ArticleDossier.model_validate_json(json.dumps(dossier)),), impact="unresolved")


def transport(raw, route, *, mutate_wire=None):
    client = FakeClient(None)
    adapter = OpenAIReviewTransport(client=client)
    real_run = adapter.run
    model = route.provenance.model

    async def run(*, route, request):
        wire = delivery_result(raw, request)
        if mutate_wire is not None:
            mutate_wire(wire)
        client.reply = response(wire)
        client.reply.model = model
        return await real_run(route=route, request=request)

    adapter.run = run
    return adapter, client


def resolved_dossiers(payload, originals):
    citations = {row["ref"]: row for row in payload["host_index"]["citations"]}
    claims = {f"clm-{index}": (dossier["article_id"], claim["id"])
        for index, (dossier, claim) in enumerate(
            ((dossier, claim) for dossier in originals for claim in dossier["claims"]), 1)}
    dossiers = deepcopy(payload["dossiers"])
    for dossier in dossiers:
        for claim in dossier["claims"]:
            article_id, claim_id = claims[claim.pop("claim_ref")]
            assert article_id == dossier["article_id"]
            claim["id"] = claim_id
            refs = [citations[ref] for ref in claim["evidence"]]
            assert all(ref["article_id"] == dossier["article_id"] for ref in refs)
            claim["evidence"] = [ref["citation"] for ref in refs]
    return dossiers


def execute(run, stage, inputs, adapter):
    return asyncio.run(run.run_stage("P1", stage, inputs=inputs[stage], build=probe().build_request,
        validate=probe().validate_result, transport=adapter))


def selected_report(mod, auth, ledger):
    attempts = ledger.read()["grants"][auth.id]["attempts"]
    return next(row for row in mod.matrix_report(auth, attempts) if row["row_id"] == "P1")


def outcome_core(outcome):
    from tools.dev.sa_review_trial.diagnostics import diagnostic_fields
    value = deepcopy(outcome)
    projected = diagnostic_fields(value)
    for key, item in projected.items():
        assert value.pop(key) == item
    if value.get("failure") is not None:
        value["failure"] = failure_core(value["failure"])
    return value


def failure_core(failure):
    from src.sa.article_review_failures import failure_dict
    assert failure_dict(failure) == failure
    return {key: value for key, value in failure.items() if key != "diagnostics"}


@pytest.mark.parametrize("fault", ["wrong_value", "missing", "negated", "wrong_subject", "conflicting"])
def test_pixel_failure_executes_b_keeps_evidence_and_issues_formal_receipt(tmp_path, fault):
    route, inputs, (mod, _, auth, ledger, contexts, _) = configured_probe(tmp_path)
    raw = json.loads(answer(route, inputs["A"]).raw_json)
    if fault == "missing":
        raw["claims"][0]["text"] = "The chart describes shipments."
    elif fault == "conflicting":
        other = deepcopy(raw["claims"][0])
        other.update(id="c2", text="Tavren shipped 82,730 units.")
        raw["claims"].append(other)
    else:
        raw["claims"][0]["text"] = {
            "wrong_value": "Tavren shipped 82,730 units.",
            "negated": "Tavren did not ship 82,731 units.",
            "wrong_subject": "Otherco shipped 82,731 units.",
        }[fault]
    a_transport, a_client = transport(raw, route)
    with runner(ledger, contexts) as run:
        a = execute(run, "A", inputs, a_transport)
        assert a is not None and a.pixel_probe_sha256 == probe().fixture_pins().pixel_sha256
        assert a.pixel_assessment.status == "failed"
        b_transport, b_client = transport(comparison_raw(inputs["B"], a.value), route)
        b = execute(run, "B", inputs, b_transport)
        assert b is not None
        path, options = b_client.calls[0]
        assert path == "/responses"
        content = options["body"]["input"][0]["content"]
        texts = "\n".join(c["text"] for c in content if c["type"] == "input_text")
        payload = json.loads(content[0]["text"])
        assert resolved_dossiers(payload, [a.value]) == [{k: v for k, v in a.value.items() if k != "provenance"}]
        for claim in raw["claims"]:
            assert claim["text"] in texts
        assert "pixel_assessment" not in texts and "metric_roots" not in texts
        if fault == "wrong_value":
            assert "82,731" not in texts
    assert len(a_client.calls) == len(b_client.calls) == 1
    reloaded = type(ledger).open(ledger.root)
    attempts = reloaded.read()["grants"][auth.id]["attempts"]
    assert attempts["P1/A"]["status"] == attempts["P1/B"]["status"] == "validated"
    assert attempts["P1/A"]["reason"] is None
    assert json.loads(attempts["P1/A"]["result"]["raw_json"]) == raw
    saved = attempts["P1/A"]["evidence"]
    assert saved["pixel_input"]["dossier"] == a.value
    assert saved["pixel_input"]["rubric"]["version"] == 5
    assert saved["pixel_assessment"] == a.pixel_assessment.model_dump(mode="json")
    report = selected_report(mod, auth, reloaded)
    assert outcome_core(report["a_validation"]) == {"status": "validated", "reason_code": None, "failure": None}
    assert report["pixel_assessment"] == saved["pixel_assessment"]
    assert outcome_core(report["b_result"]) == {"status": "validated", "reason_code": None, "failure": None}
    before = reloaded.read()
    assert mod.private_capability_receipt(reloaded, auth.id, "P1").status == "live_passed"
    assert reloaded.read() == before


@pytest.mark.parametrize("fault", ["blob", "pixels", "coverage"])
def test_a_formal_failure_blocks_b_before_pixel_scoring(tmp_path, monkeypatch, fault):
    route, inputs, (mod, _, auth, ledger, contexts, _) = configured_probe(tmp_path)
    raw = json.loads(answer(route, inputs["A"]).raw_json)
    mutate_wire = None
    if fault == "coverage":
        def mutate_wire(wire):
            wire["coverage"]["paragraph_ids"] = ["p99999"]
    else:
        def mutate_wire(wire):
            field = "blob_sha256" if fault == "blob" else "decoded_pixel_sha256"
            wire["claims"][0]["evidence"][0][field] = "0" * 64
    def forbidden(*args):
        pytest.fail("pixel scoring ran before formal source validation")
    monkeypatch.setattr(probe(), "_assess_pixels", forbidden)
    a_transport, a_client = transport(raw, route, mutate_wire=mutate_wire)
    b_transport, b_client = transport({}, route)
    with runner(ledger, contexts) as run:
        assert execute(run, "A", inputs, a_transport) is None
        with pytest.raises(ValueError, match="trial_dependency_unavailable"):
            execute(run, "B", inputs, b_transport)
    assert len(a_client.calls) == 1 and not b_client.calls
    state = ledger.read()["grants"][auth.id]["attempts"]
    assert state["P1/A"]["status"] == "failed" and state["P1/A"]["evidence"] is None
    assert state["P1/A"]["result"] is None
    reason = "trial_transport_failed"
    failure = {"kind": "response_validation", "cleanup_confirmed": True, "detail":
        "delivery_reference_invalid" if fault == "coverage" else "delivery_schema_invalid"}
    if fault != "coverage":
        failure.update(validation_errors=[dict(loc="claims.0.evidence.0", type="schema")],
            repair_issues=[dict(kind="schema", location="claims.0.evidence.0", rule="schema")])
    assert failure_core(state["P1/A"]["failure"]) == failure
    assert "P1/B" not in state
    report = selected_report(mod, auth, ledger)
    assert outcome_core(report["a_validation"]) == {"status": "failed", "reason_code": reason, "failure": failure}
    assert report["pixel_assessment"] == {"status": "not_evaluated", "reason_code": reason}
    assert report["b_result"] == {"status": "not_run", "reason_code": None, "failure": None}
    with pytest.raises(ValueError, match="trial_evidence_not_ready"):
        mod.private_capability_receipt(ledger, auth.id, "P1")


@pytest.mark.parametrize("b_valid", [False, True])
def test_pixel_pass_requires_b_formal_success_for_private_receipt(tmp_path, b_valid):
    route, inputs, (mod, _, auth, ledger, contexts, _) = configured_probe(tmp_path)
    a_raw = json.loads(answer(route, inputs["A"]).raw_json)
    a_raw["coverage"]["gaps"] = ["Supplementary caption details are unreadable."]
    a_transport, a_client = transport(a_raw, route)
    with runner(ledger, contexts) as run:
        a = execute(run, "A", inputs, a_transport)
        assert a.pixel_assessment.status == "passed"
        raw = comparison_raw(inputs["B"], a.value)
        assert raw["gap_assessments"]
        mutate_wire = None if b_valid else lambda wire: wire.update(target_gap_assessments=[])
        b_transport, b_client = transport(raw, route, mutate_wire=mutate_wire)
        b = execute(run, "B", inputs, b_transport)
        assert (b is not None) == b_valid
    assert len(a_client.calls) == len(b_client.calls) == 1
    report = selected_report(mod, auth, ledger)
    assert report["pixel_assessment"] == {"status": "passed", "reason_code": "pixel_supported"}
    assert report["b_result"]["status"] == ("validated" if b_valid else "failed")
    if b_valid:
        receipt = mod.private_capability_receipt(ledger, auth.id, "P1")
        assert receipt.pixel_probe_sha256 == probe().fixture_pins().pixel_sha256
    else:
        assert outcome_core(report["b_result"]) == {"status": "failed", "reason_code": "trial_result_invalid",
            "failure": {"kind": "response_validation"}}
        attempts = type(ledger).open(ledger.root).read()["grants"][auth.id]["attempts"]
        assert attempts["P1/B"]["result"] is not None
        expected = deepcopy(raw)
        expected["gap_assessments"] = []
        assert json.loads(attempts["P1/B"]["result"]["raw_json"]) == expected
        assert attempts["P1/B"]["evidence"] is None
        assert report["b_gap_accounting"]["status"] == "invalid"
        assert report["b_gap_accounting"]["assessments_received"] == len(expected["gap_assessments"])
        with pytest.raises(ValueError, match="trial_evidence_not_ready"):
            mod.private_capability_receipt(ledger, auth.id, "P1")


def test_unattempted_synthetic_matrix_keeps_all_three_not_run_states(tmp_path):
    _, _, (mod, _, auth, ledger, _, _) = configured_probe(tmp_path)
    for row in mod.matrix_report(auth, {}):
        assert row["a_validation"] == row["b_result"] == {"status": "not_run", "reason_code": None, "failure": None}
        assert row["pixel_assessment"] == {"status": "not_run", "reason_code": None}


def test_failed_a_with_retained_dossier_still_cannot_dispatch_b(tmp_path):
    route, inputs, (_, _, auth, ledger, contexts, _) = configured_probe(tmp_path)
    a_transport, _ = transport(json.loads(answer(route, inputs["A"]).raw_json), route)
    with runner(ledger, contexts) as run:
        a = execute(run, "A", inputs, a_transport)
        with ledger.edit() as state:
            attempt = state["grants"][auth.id]["attempts"]["P1/A"]
            attempt.update(status="failed", reason="trial_result_invalid",
                failure=dict(kind="response_validation", detail="delivery_schema_invalid"))
        b_transport, b_client = transport(comparison_raw(inputs["B"], a.value), route)
        before = ledger.read()
        with pytest.raises(ValueError, match="trial_dependency_unavailable"):
            execute(run, "B", inputs, b_transport)
        assert not b_client.calls
        assert ledger.read() == before


def test_wrong_pixel_source_hash_still_blocks_receipt(tmp_path):
    route, inputs, (mod, _, auth, ledger, contexts, _) = configured_probe(tmp_path)
    raw = json.loads(answer(route, inputs["A"]).raw_json)
    raw["claims"][0]["text"] = "Tavren shipped 82,730 units."
    with runner(ledger, contexts) as run:
        a = execute(run, "A", inputs, transport(raw, route)[0])
        execute(run, "B", inputs, transport(comparison_raw(inputs["B"], a.value), route)[0])
    with ledger.edit() as state:
        evidence = state["grants"][auth.id]["attempts"]["P1/A"]["evidence"]
        assert evidence["pixel_assessment"]["status"] == "failed"
        evidence["pixel_probe_sha256"] = "f" * 64
    with pytest.raises(ValueError, match="trial_evidence_not_ready"):
        mod.private_capability_receipt(ledger, auth.id, "P1")
