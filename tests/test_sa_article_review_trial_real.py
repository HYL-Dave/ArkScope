"""Prepared real-phase orchestration with fabricated sources and SDK HTTP peers."""

import asyncio
from copy import deepcopy
import importlib
import json
from types import SimpleNamespace

import httpx
from openai import AsyncOpenAI
import pytest

from src.auth_drivers.article_review_openai_api import OpenAIReviewTransport
from src.sa import article_review_route as routing
from src.sa.article_review_delivery import encode_result
from src.sa.article_review_dossiers import ArticleDossier
from src.sa.article_review_evidence import ArticleInput, ResearchTarget
from src.sa.article_review_images import ImagePreparation
from tests.test_sa_article_review_decisions import packet_for
from tests.test_sa_article_review_dossiers import assets, make_article, prepare, raw_result, snapshot
from tests.test_sa_article_review_openai_api import response
from tests.test_sa_article_review_route import context, private_config
from tools.dev.sa_review_trial import contracts, controller, stages
from tools.dev.sa_review_trial.ledger import TrialLedger


SOURCE_MARKER = "PRIVATE-SOURCE-MUST-NOT-ENTER-REPORT"
MODEL_MARKER = "PRIVATE-MODEL-PROSE-MUST-NOT-ENTER-REPORT"
ERROR_MARKER = "PRIVATE-ERROR-MUST-NOT-ENTER-REPORT"


def api():
    name = "tools.dev.sa_review_trial.real"
    assert importlib.util.find_spec(name), "missing prepared real-trial runtime API"
    module = importlib.import_module(name)
    for name in ("prepare_inputs", "stage_plans", "run_real", "real_report"):
        assert callable(getattr(module, name, None)), "missing real-trial API: " + name
    return module


def prepared_input(assets, *, layout="shared", count=2, partial=False):
    name = "tools.dev.sa_review_trial.real_inputs"
    assert importlib.util.find_spec(name), "missing Task 1 prepared-input contract"
    inputs = importlib.import_module(name)
    articles, images = [], []
    for index in range(count):
        article = make_article(1 if partial and index == 0 else 0,
            body=f"Acme revenue rose in source {index}.\n\n{SOURCE_MARKER}")
        article = article.model_copy(update={"article_id": f"a{index + 1}",
            "images": tuple(ref.model_copy(update={"id": f"a{index + 1}-{ref.id}"})
                            for ref in article.images)})
        articles.append(article)
        images.append(prepare(article, assets, missing=(0,) if partial and index == 0 else ()))
    market = ResearchTarget(level="market", target_key="US")
    if layout == "shared":
        assert count == 2
        cases = (inputs.RealCase(id="case-01", packet=packet_for(tuple(articles), targets=(market,))),
                 inputs.RealCase(id="case-02", packet=packet_for((articles[1],), event=False,
                                                               targets=(market,))))
    elif layout == "stock":
        targets = (ResearchTarget(level="stock", target_key="ACME", identity_id="ACME", period_id="period1"),
                   ResearchTarget(level="stock", target_key="BETA", identity_id="BETA"))
        packet = packet_for(tuple(articles), event=False, targets=targets)
        packet = packet.model_copy(update={"scope": packet.scope.model_copy(update={
            "article_ids": tuple(article.article_id for article in articles)})})
        cases = (inputs.RealCase(id="case-01", packet=packet),)
    else:
        assert layout == "independent"
        cases = tuple(inputs.RealCase(id=f"case-{index + 1:02}",
            packet=packet_for((article,), event=False, targets=(market,)))
            for index, article in enumerate(articles))
    return inputs.PreparedRealInput(cases=cases, images=tuple(images),
        assets_root=str(assets.root), profile_id=assets.profile_id)


def configured(tmp_path, prepared, *, models=("gpt-6-luna",), input_tokens=100_000_000,
               output_tokens=100_000_000, max_concurrency=1):
    module = api()
    ctx = context(tmp_path)
    rows, routes, inputs = [], {}, {}
    for index, model in enumerate(models):
        row_id = f"P{index + 1}"
        receipt = deepcopy(ctx["admission_records"][0])
        receipt["pairing"].update(model=model, effort="medium")
        ctx["route_store"].set(routing.TASK, "openai", model, "medium")
        route = routing.resolve_review_route(**{**ctx, "admission_records": (receipt,)})
        bound = module.prepare_inputs(route, prepared=prepared, max_output_tokens=8192)
        inputs[row_id], routes[row_id] = bound, route
        rows.append(dict(id=row_id, receipt=receipt, input_tokens=input_tokens,
            output_tokens=output_tokens, max_concurrency=max_concurrency,
            stages=[stage.model_dump(mode="json") for stage in module.stage_plans(bound)]))
    ledger = TrialLedger.create(tmp_path / "real-ledger")
    authorization = contracts.TrialAuthorization.model_validate_json(json.dumps(dict(
        id="fabricated-real-grant", ledger_instance_id=ledger.read()["instance_id"], phase="real",
        approval_reference="fabricated-real-approval", frozen_code=contracts.code_identity().model_dump(),
        issued_at=1.0, expires_at=1000.0, rows=rows,
        row_approval_references={row["id"]: "fabricated-row-approval-" + row["id"] for row in rows})))
    approval = contracts.TrialApproval(authorization_sha256=contracts.value_digest(
        authorization.model_dump(mode="json")), approval_reference=authorization.approval_reference, phase="real")
    controller.issue(ledger, authorization=authorization, approval=approval, now=2.0)
    runner = controller.TrialRunner(ledger, authorization.id,
        credential_store=ctx["credential_store"], token_store=ctx["token_store"], clock=lambda: 3.0)
    return SimpleNamespace(module=module, prepared=prepared, ctx=ctx, routes=routes, inputs=inputs,
        auth=authorization, ledger=ledger, runner=runner, notes={})


def comparison_answer(request):
    payload = json.loads(request["content"][0]["text"])
    event = payload["context"].get("event")
    dossiers, targets = payload["dossiers"], payload["context"]["targets"]
    abstentions = [dict(article_id=dossier["article_id"], target=target,
        reason_code="key_evidence_missing", reason=MODEL_MARKER,
        missing_evidence="Independent corroborating context.", evidence=[])
        for dossier in dossiers for target in targets
        if event is None or target["level"] != "stock"]
    choice = None if event is None else dict(event_id=event["event_id"], selected_article_id=None,
        alternatives=[dict(article_id=dossier["article_id"], assessment="insufficient",
            reason=MODEL_MARKER, counterclaim_assessments=[], evidence=dossier["claims"][0]["evidence"])
            for dossier in dossiers])
    selectors = [(item["article_id"], item["target"]["target_key"], None) for item in abstentions]
    if choice is not None:
        selectors += [(item["article_id"], None, choice["event_id"]) for item in choice["alternatives"]]
    return dict(schema_version=5,
        input_claim_inventory=[dict(article_id=dossier["article_id"], claim_ids=[c["id"] for c in dossier["claims"]],
            status="provided", source="host_input")
                  for dossier in dossiers], relations=[], negative_stock_decisions=[], abstentions=abstentions,
        event_choice=choice, gap_assessments=[dict(article_id=aid, target_key=target, event_id=eid,
            gap_id=gap["gap_id"], impact="unresolved", reason=MODEL_MARKER)
            for aid, target, eid in selectors for gap in payload["dossier_gaps"]
            if gap["article_id"] == aid and gap["assessment_required"]])


class SDKPeer:
    """Only the external HTTP peer is replaced; real adapters own serialization."""

    def __init__(self, inputs, *, mutate_wire=None, model_gap=False, unknown_usage=False,
                 empty_claims=False):
        self.inputs = inputs
        self.mutate_wire = mutate_wire
        self.model_gap = model_gap
        self.unknown_usage = unknown_usage
        self.empty_claims = empty_claims
        self.selected, self.requests, self.clients = [], [], []
        self.canonical_requests, self.raw_answers = {}, {}

    def transport_for(self, row_id, stage_id):
        key = row_id + "/" + stage_id
        self.selected.append(key)
        pending = {}

        def handle(request):
            assert request.method == "POST"
            assert request.url.host == "api.openai.com" and request.url.path == "/v1/responses"
            body = json.loads(request.content)
            assert body["tools"] == [] and body["store"] is False
            assert body["max_output_tokens"] == 8192 and body["reasoning"]["effort"] == "medium"
            self.requests.append((key, body))
            return httpx.Response(200, json=pending["response"])

        def factory(**options):
            assert options["max_retries"] == 0
            client = AsyncOpenAI(**options, http_client=httpx.AsyncClient(
                transport=httpx.MockTransport(handle), trust_env=False))
            self.clients.append(client)
            return client

        adapter = OpenAIReviewTransport(client=factory)
        actual_run = adapter.run

        async def run(*, route, request):
            self.canonical_requests[key] = deepcopy(request)
            inputs = self.inputs[row_id][stage_id]
            if request["stage"] == "dossier":
                article = ArticleInput.model_validate_json(json.dumps(inputs["article"]))
                images = ImagePreparation.model_validate_json(json.dumps(inputs["images"]))
                raw = raw_result(request, article, images)
                raw["claims"][0]["text"] = MODEL_MARKER
                if self.model_gap:
                    raw["coverage"]["gaps"] = ["p0: last phrase unreadable"]
                if self.empty_claims:
                    raw["claims"] = []
                wire = encode_result(raw, request)
            elif self.empty_claims and json.loads(request["content"][0]["text"])["context"].get("event"):
                # No valid event answer exists for this input. Send an explicitly
                # incomplete wire answer and let the canonical validator reject it.
                wire = dict(selected_article_id=None, alternatives=[],
                    event_stock_relations=[], rejected_stock_roles=[], other_relations=[],
                    other_abstentions=[], target_gap_assessments=[], event_gap_assessments=[])
                raw = None
            else:
                raw = comparison_answer(request)
                wire = encode_result(raw, request)
            self.raw_answers[key] = deepcopy(raw)
            if self.mutate_wire is not None:
                self.mutate_wire(key, wire)
            reply = response(wire).model_dump(mode="json")
            reply["model"] = route.provenance.model
            if self.unknown_usage:
                reply["usage"] = None
            pending["response"] = reply
            return await actual_run(route=route, request=request)

        adapter.run = run
        return adapter


def attempts(case):
    return case.ledger.read()["grants"][case.auth.id]["attempts"]


def run(case, peer, **kwargs):
    return asyncio.run(case.module.run_real(case.runner, case.inputs,
        run_notes=case.notes, transport_for=peer.transport_for, **kwargs))


def report_row(case, notes, row_id="P1"):
    report = case.module.real_report(case.auth, attempts(case), case.inputs, notes)
    assert len(report) == 12
    return next(row for row in report if row["row_id"] == row_id)


def test_plans_share_article_a_but_keep_case_unit_b_dependencies(tmp_path, assets):
    api()
    prepared = prepared_input(assets)
    case = configured(tmp_path, prepared)
    inputs = case.inputs["P1"]
    plans = case.module.stage_plans(inputs)
    assert [(p.id, p.stage, p.dependencies) for p in plans] == [
        ("A0001", "dossier", ()), ("A0002", "dossier", ()),
        ("B0001", "comparison", ("A0001", "A0002")),
        ("B0002", "comparison", ("A0002",))]
    assert [inputs[sid]["article"]["article_id"] for sid in ("A0001", "A0002")] == ["a1", "a2"]
    assert [inputs[sid]["case_id"] for sid in ("B0001", "B0002")] == ["case-01", "case-02"]
    assert inputs["B0001"]["unit_id"] == prepared.cases[0].packet.events[0].event_id
    assert all(p.builder_sha256 == contracts.callable_digest(stages.build_request) for p in plans)
    assert all(p.validator_sha256 == contracts.callable_digest(stages.validate_result) for p in plans)
    assert all(p.input_sha256 == contracts.value_digest(inputs[p.id]) for p in plans)
    reordered = prepared.model_copy(update={"cases": prepared.cases[::-1], "images": prepared.images[::-1]})
    assert case.module.prepare_inputs(case.routes["P1"], prepared=reordered, max_output_tokens=8192) == inputs


def test_two_articles_two_stock_targets_plan_two_a_four_b(tmp_path, assets):
    api()
    case = configured(tmp_path, prepared_input(assets, layout="stock"))
    plans = case.module.stage_plans(case.inputs["P1"])
    assert [p.id for p in plans] == ["A0001", "A0002", "B0001", "B0002", "B0003", "B0004"]
    assert [p.dependencies for p in plans[2:]] == [("A0001",), ("A0002",), ("A0001",), ("A0002",)]
    assert len({case.inputs["P1"][p.id]["unit_id"] for p in plans[2:]}) == 4


def test_preparation_does_not_resolve_credentials_fetch_or_issue(tmp_path, assets, monkeypatch):
    api()
    case = configured(tmp_path, prepared_input(assets))
    before = snapshot(assets.root)

    def forbidden(*args, **kwargs):
        pytest.fail("prepared planner crossed its no-acquisition/no-issuance boundary")

    monkeypatch.setattr(controller, "resolve_pair", forbidden)
    monkeypatch.setattr(controller, "issue", forbidden)
    monkeypatch.setattr(routing, "resolve_review_route", forbidden)
    monkeypatch.setattr(routing, "bind_review_credential", forbidden)
    monkeypatch.setattr("src.sa.article_review_images.prepare_article_images", forbidden)
    monkeypatch.setattr(type(assets), "read_blob", forbidden)
    again = case.module.prepare_inputs(case.routes["P1"], prepared=case.prepared, max_output_tokens=8192)
    assert again == case.inputs["P1"]
    assert snapshot(assets.root) == before


def test_real_sdk_pipeline_keeps_exact_row_dependencies_and_canonical_results(tmp_path, assets):
    api()
    case = configured(tmp_path, prepared_input(assets), models=("gpt-6-luna", "gpt-6.1-sol"))
    peer = SDKPeer(case.inputs)
    with case.runner:
        notes = run(case, peer)
    assert notes is case.notes
    expected = [row + "/" + stage for row in ("P1", "P2") for stage in ("A0001", "A0002", "B0001", "B0002")]
    assert [key for key, _ in peer.requests] == expected
    retained = attempts(case)
    assert list(retained) == sorted(expected)
    assert all(item["status"] == "validated" for item in retained.values())
    for row in ("P1", "P2"):
        for sid, article_ids in (("B0001", ["a1", "a2"]), ("B0002", ["a2"])):
            request = peer.canonical_requests[row + "/" + sid]
            payload = json.loads(request["content"][0]["text"])
            assert [d["article_id"] for d in payload["dossiers"]] == article_ids
            assert payload["dossiers"] == [{k: v for k, v in retained[row + "/" + aid]["evidence"]["value"].items()
                                            if k != "provenance"}
                                           for aid in (("A0001", "A0002") if sid == "B0001" else ("A0002",))]
            assert json.loads(retained[row + "/" + sid]["result"]["raw_json"]) == peer.raw_answers[row + "/" + sid]
            http_body = dict(peer.requests)[row + "/" + sid]
            projected = json.loads(http_body["input"][0]["content"][0]["text"])
            assert "host_index" in projected and "articles" not in projected["context"]
            assert all(isinstance(ref, str) for d in projected["dossiers"] for c in d["claims"] for ref in c["evidence"])
        assert report_row(case, notes, row)["status"] == "validated"
    assert all(client.is_closed() for client in peer.clients)
    with pytest.raises(ValueError, match="trial_evidence_not_ready"):
        controller.private_capability_receipt(case.ledger, case.auth.id, "P1")


def test_partial_a_reaches_b_with_all_original_gaps_and_assessments(tmp_path, assets):
    api()
    case = configured(tmp_path, prepared_input(assets, partial=True))
    peer = SDKPeer(case.inputs, model_gap=True)
    with case.runner:
        notes = run(case, peer)
    saved = attempts(case)
    dossier = saved["P1/A0001"]["evidence"]["value"]
    assert dossier["evidence_mode"] == "text_only_suggestion"
    assert ArticleDossier.model_validate_json(json.dumps(dossier)).complete_cache_key is None
    assert saved["P1/A0002"]["evidence"]["value"]["evidence_mode"] == "incomplete_evidence"
    assert not dossier["coverage"]["retained_complete"]
    assert any(g.startswith("model:") for g in dossier["coverage"]["gaps"])
    assert len(peer.requests) == 4
    b = saved["P1/B0001"]
    assert b["status"] == "validated"
    assert b["gap_accounting"]["status"] == "validated" and b["gap_accounting"]["assessable_gaps"] > 0
    assert b["gap_accounting"]["assessments_received"] == len(b["evidence"]["value"]["gap_assessments"])
    details = report_row(case, notes)["stage_details"]
    assert details["A0001"]["evidence_mode"] == "text_only_suggestion"
    assert details["A0001"]["retained_complete"] is False
    assert details["A0001"]["model_gap_count"] == 1
    assert details["B0001"]["gap_accounting"] == b["gap_accounting"]


def test_failed_a_skips_only_dependent_b_without_attempt_or_charge(tmp_path, assets):
    api()
    case = configured(tmp_path, prepared_input(assets))

    def invalid_first(key, wire):
        if key == "P1/A0001":
            wire["host_field"] = "not-model-owned"

    peer = SDKPeer(case.inputs, mutate_wire=invalid_first)
    with case.runner:
        notes = run(case, peer)
    assert [key for key, _ in peer.requests] == ["P1/A0001", "P1/A0002", "P1/B0002"]
    assert peer.selected == ["P1/A0001", "P1/A0002", "P1/B0002"]
    saved = attempts(case)
    assert saved["P1/A0001"]["status"] == "failed"
    assert saved["P1/B0002"]["status"] == "validated" and "P1/B0001" not in saved
    assert notes["P1/B0001"]["reason_code"] == "trial_dependency_unavailable"
    grant = case.ledger.read()["grants"][case.auth.id]
    assert saved["P1/A0001"]["input_tokens"] == 123
    assert controller._charge(grant, "P1", "input_tokens") == 369
    details = report_row(case, notes)["stage_details"]
    assert details["B0001"]["status"] == "not_run"
    assert details["B0001"]["reason_code"] == "trial_dependency_unavailable"


def test_content_failures_leave_fourth_article_and_next_row_available(tmp_path, assets):
    api()
    case = configured(tmp_path, prepared_input(assets, layout="independent", count=4),
                      models=("gpt-6-luna", "gpt-6.1-sol"))

    def reject_first_row(key, wire):
        if key.startswith("P1/"):
            wire["host_field"] = "not-model-owned"

    peer = SDKPeer(case.inputs, mutate_wire=reject_first_row)
    hooks = []
    with case.runner:
        notes = run(case, peer, before_stage=lambda row, sid: hooks.append(row + "/" + sid))
    assert hooks[:4] == ["P1/A0001", "P1/A0002", "P1/A0003", "P1/A0004"]
    assert not any(key.startswith("P1/") for key in hooks[4:])
    assert [key for key, _ in peer.requests] == hooks
    assert len(hooks) == 12 and all(attempts(case)[key]["status"] == "validated" for key in hooks[4:])
    assert notes["P1/B0004"]["reason_code"] == "trial_dependency_unavailable"
    assert attempts(case)["P1/A0004"]["status"] == "failed"


def test_invalid_b_retains_canonical_raw_without_retry(tmp_path, assets):
    api()
    case = configured(tmp_path, prepared_input(assets, partial=True))

    def remove_required(key, wire):
        if key == "P1/B0001":
            wire["event_gap_assessments"] = []

    peer = SDKPeer(case.inputs, mutate_wire=remove_required)
    with case.runner:
        notes = run(case, peer)
    saved = attempts(case)
    assert len(peer.requests) == 4 and saved["P1/B0002"]["status"] == "validated"
    invalid = saved["P1/B0001"]
    assert invalid["status"] == "failed" and invalid["evidence"] is None
    assert invalid["result"] is not None and json.loads(invalid["result"]["raw_json"])["schema_version"] == 5
    assert invalid["gap_accounting"]["status"] == "invalid"
    assert report_row(case, notes)["stage_details"]["B0001"]["gap_accounting"]["status"] == "invalid"


def test_no_claim_readable_article_fails_before_dependent_event_without_completion_policy(tmp_path, assets):
    api()
    case = configured(tmp_path, prepared_input(assets))
    peer = SDKPeer(case.inputs, empty_claims=True)
    with case.runner:
        notes = run(case, peer)
    saved = attempts(case)
    assert saved["P1/A0001"]["status"] == saved["P1/A0002"]["status"] == "failed"
    assert json.loads(saved["P1/A0001"]["result"]["raw_json"])["claims"] == []
    assert set(saved) == {"P1/A0001", "P1/A0002"}
    assert all(notes["P1/" + sid]["reason_code"] == "trial_dependency_unavailable" for sid in ("B0001", "B0002"))
    assert len(peer.requests) == 2
    assert report_row(case, notes)["status"] != "validated"


@pytest.mark.parametrize("change", ["row_missing", "row_extra", "stage_missing", "input_changed"])
def test_real_plan_mismatch_is_rejected_before_any_http(tmp_path, assets, change):
    api()
    case = configured(tmp_path, prepared_input(assets))
    bad = deepcopy(case.inputs)
    if change == "row_missing":
        bad.clear()
    elif change == "row_extra":
        bad["not-approved"] = deepcopy(bad["P1"])
    elif change == "stage_missing":
        del bad["P1"]["B0002"]
    else:
        bad["P1"]["A0002"]["article"]["title"] = "changed after approval"
    peer = SDKPeer(bad)
    with case.runner:
        with pytest.raises(ValueError):
            asyncio.run(case.module.run_real(case.runner, bad, run_notes=case.notes,
                                            transport_for=peer.transport_for))
    assert not peer.requests and not attempts(case)


def test_real_scheduler_rejects_synthetic_grant_before_hooks(tmp_path):
    module = api()
    from tests.test_sa_article_review_trial_entry import runner, setup_trial

    _, _, _, ledger, contexts, _ = setup_trial(tmp_path)
    hooks = []
    with runner(ledger, contexts) as active:
        with pytest.raises(ValueError, match="trial_real_phase_required"):
            asyncio.run(module.run_real(active, {}, run_notes={}, before_stage=lambda *args: hooks.append(args)))
    assert hooks == []


def test_real_authorization_cannot_omit_selected_row_approval_reference(tmp_path, assets):
    api()
    case = configured(tmp_path, prepared_input(assets))
    raw = case.auth.model_dump(mode="json")
    raw["row_approval_references"] = {}
    with pytest.raises(ValueError, match="trial_row_approval_required"):
        contracts.TrialAuthorization.model_validate_json(json.dumps(raw))


def test_repeated_schedule_cannot_retry_consumed_stages(tmp_path, assets):
    api()
    case = configured(tmp_path, prepared_input(assets, layout="independent", count=1))
    peer = SDKPeer(case.inputs)
    with case.runner:
        run(case, peer)
        before = deepcopy(attempts(case))
        with pytest.raises(ValueError, match="trial_attempt_consumed"):
            run(case, peer)
        assert attempts(case) == before
    assert len(peer.requests) == 2


@pytest.mark.parametrize("dimension", ["input_tokens", "output_tokens"])
def test_unknown_usage_keeps_reservation_and_budget_pause_is_not_swallowed(tmp_path, assets, dimension):
    api()
    from src.sa.article_review_budget import token_reservation

    case = configured(tmp_path, prepared_input(assets, layout="independent", count=1))
    reservation = token_reservation(case.routes["P1"], max_output_tokens=8192)
    # This is a distinct, correctly approved grant, not an in-place budget edit.
    raw = case.auth.model_dump(mode="json")
    raw["id"] = "bounded-real-grant"
    raw["rows"][0][dimension] = getattr(reservation, dimension)
    bounded = contracts.TrialAuthorization.model_validate_json(json.dumps(raw))
    controller.issue(case.ledger, authorization=bounded, approval=contracts.TrialApproval(
        contracts.value_digest(bounded.model_dump(mode="json")), bounded.approval_reference, "real"), now=2.0)
    case.auth = bounded
    case.runner = controller.TrialRunner(case.ledger, bounded.id,
        credential_store=case.ctx["credential_store"], token_store=case.ctx["token_store"], clock=lambda: 3.0)
    peer = SDKPeer(case.inputs, unknown_usage=True)
    hooks = []
    with case.runner:
        with pytest.raises(ValueError, match="^trial_budget_paused$"):
            run(case, peer, before_stage=lambda row, sid: hooks.append(row + "/" + sid))
    saved = attempts(case)
    assert list(saved) == ["P1/A0001"] and saved["P1/A0001"][dimension] is None
    grant = case.ledger.read()["grants"][bounded.id]
    assert grant["status"] == "paused" and grant["paused"]["dimension"] == dimension
    assert controller._charge(grant, "P1", dimension) == getattr(reservation, dimension)
    assert len(peer.requests) == 1
    assert hooks == ["P1/A0001"]
    assert peer.selected == ["P1/A0001"]


@pytest.mark.parametrize("dimension", ["input_tokens", "output_tokens"])
def test_initial_budget_shortfall_pauses_before_hook_or_transport_factory(tmp_path, assets, dimension):
    api()
    case = configured(tmp_path, prepared_input(assets, layout="independent", count=1), **{dimension: 1})
    peer = SDKPeer(case.inputs)
    hooks = []
    with case.runner:
        with pytest.raises(ValueError, match="^trial_budget_paused$"):
            run(case, peer, before_stage=lambda row, sid: hooks.append(row + "/" + sid))
    grant = case.ledger.read()["grants"][case.auth.id]
    assert grant["status"] == "paused"
    assert grant["paused"] == dict(row_id="P1", dimension=dimension, charged=0, limit=1)
    assert grant["attempts"] == {} and case.notes == {}
    assert hooks == [] and peer.selected == [] and peer.requests == []
    assert controller._charge(grant, "P1", dimension) == 0


def test_run_notes_are_required_before_any_scheduling(tmp_path, assets):
    api()
    case = configured(tmp_path, prepared_input(assets, layout="independent", count=1))
    peer = SDKPeer(case.inputs)
    hooks = []
    with case.runner:
        with pytest.raises(TypeError):
            asyncio.run(case.module.run_real(case.runner, case.inputs,
                before_stage=lambda row, sid: hooks.append(row + "/" + sid), transport_for=peer.transport_for))
    assert not hooks and not peer.selected and not peer.requests and not attempts(case)


@pytest.mark.parametrize("kind", ["none", "list", "tuple", "subclass", "nonempty"])
def test_run_notes_require_exact_initially_empty_mutable_dict(tmp_path, assets, kind):
    api()
    case = configured(tmp_path, prepared_input(assets, layout="independent", count=1))

    class NotesSubclass(dict):
        pass

    case.notes = {"none": None, "list": [], "tuple": (), "subclass": NotesSubclass(),
                  "nonempty": {"P1/B0001": {"status": "not_run", "reason_code": "trial_dependency_unavailable"}}}[kind]
    original = deepcopy(case.notes)
    peer = SDKPeer(case.inputs)
    hooks = []
    with case.runner:
        with pytest.raises(ValueError, match="^trial_real_run_notes_invalid$"):
            run(case, peer, before_stage=lambda row, sid: hooks.append(row + "/" + sid))
    assert case.notes == original
    assert not hooks and not peer.selected and not peer.requests and not attempts(case)


def test_dependency_skip_notes_survive_later_guard_with_original_exception(tmp_path, assets):
    api()
    from tools.dev.sa_review_trial.refresh import TrialGuardViolation

    case = configured(tmp_path, prepared_input(assets))

    def invalid_first(key, wire):
        if key == "P1/A0001":
            wire["host_field"] = "not-model-owned"

    hooks, original = [], []

    def before_stage(row, sid):
        hooks.append(row + "/" + sid)
        if sid == "B0002":
            try:
                case.runner.block_settings_write()
            except TrialGuardViolation as error:
                original.append(error)
                raise

    peer = SDKPeer(case.inputs, mutate_wire=invalid_first)
    with pytest.raises(TrialGuardViolation) as caught:
        with case.runner:
            run(case, peer, before_stage=before_stage)
    assert original == [caught.value]
    assert case.notes == {"P1/B0001": {"status": "not_run", "reason_code": "trial_dependency_unavailable"}}
    assert hooks == ["P1/A0001", "P1/A0002", "P1/B0002"]
    assert peer.selected == ["P1/A0001", "P1/A0002"]
    saved = attempts(case)
    assert set(saved) == {"P1/A0001", "P1/A0002"}
    assert saved["P1/A0001"]["status"] == "failed" and saved["P1/A0002"]["status"] == "validated"
    detail = report_row(case, case.notes)["stage_details"]["B0001"]
    assert detail["status"] == "not_run" and detail["reason_code"] == "trial_dependency_unavailable"
    assert detail["usage"]["charged"] == dict(input_tokens=0, output_tokens=0)
    assert case.ledger.read()["grants"][case.auth.id]["status"] == "closed"


@pytest.mark.parametrize("fault", ["identity", "expiry", "audit", "assembly"])
def test_current_guards_and_assembly_errors_stop_without_next_call(tmp_path, assets, monkeypatch, fault):
    api()
    case = configured(tmp_path, prepared_input(assets, layout="independent", count=2))
    peer = SDKPeer(case.inputs)
    expected = {"identity": "trial_code_changed", "expiry": "trial_authorization_expired",
                "audit": "settings_write_forbidden", "assembly": "fabricated_assembly_failure"}[fault]

    def before_stage(row, sid):
        if sid != "A0002":
            return
        if fault == "identity":
            monkeypatch.setattr(controller, "code_identity", lambda: contracts.FrozenCode(
                revision="0" * 40, tree_sha256="0" * 64))
        elif fault == "expiry":
            case.runner.clock = lambda: 1000.0
        elif fault == "audit":
            case.runner.block_settings_write()
        else:
            def broken_builder(*args, **kwargs):
                raise ValueError("fabricated_assembly_failure")
            monkeypatch.setattr(stages, "build_dossier_request", broken_builder)

    from tools.dev.sa_review_trial.refresh import TrialGuardViolation

    with pytest.raises((ValueError, TrialGuardViolation), match=expected):
        with case.runner:
            run(case, peer, before_stage=before_stage)
    assert [key for key, _ in peer.requests] == ["P1/A0001"]
    assert list(attempts(case)) == ["P1/A0001"]
    assert case.ledger.read()["grants"][case.auth.id]["status"] == "closed"


def test_report_is_twelve_rows_safe_and_preserves_unknown_actual_vs_charge(tmp_path, assets):
    api()
    case = configured(tmp_path, prepared_input(assets, partial=True))
    peer = SDKPeer(case.inputs, model_gap=True, unknown_usage=True)
    with case.runner:
        notes = run(case, peer)
    saved = attempts(case)
    saved["P1/A0001"]["untrusted_error"] = ERROR_MARKER
    saved["P1/A0001"]["result"]["rate_limit"] = dict(status="allowed_warning", rate_limit_type="seven_day")
    saved["P1/A0001"]["token_refresh"] = dict(status="saved", attempted_at=3.0, saved_at=4.0)
    before = deepcopy(saved)
    report = case.module.real_report(case.auth, saved, case.inputs, notes)
    assert saved == before
    assert len(report) == 12
    assert {(row["model"], row["effort"], row["adapter"]) for row in report} == contracts.MATRIX
    row = next(row for row in report if row["row_id"] == "P1")
    assert row["usage"]["actual"]["input_tokens"] is None
    assert row["usage"]["actual"]["output_tokens"] is None
    assert row["usage"]["actual"]["cost_usd"] is None
    assert row["usage"]["charged"]["input_tokens"] == sum(a["reservation"]["input_tokens"] for a in saved.values())
    assert row["usage"]["charged"]["output_tokens"] == sum(a["reservation"]["output_tokens"] for a in saved.values())
    assert row["stage_details"]["A0001"]["article_id"] == "a1"
    a_detail = row["stage_details"]["A0001"]
    assert a_detail["seconds"] == saved["P1/A0001"]["seconds"]
    assert a_detail["rate_limit"] == dict(status="allowed_warning", rate_limit_type="seven_day")
    assert a_detail["token_refreshed"] and a_detail["token_refreshed_at"] == 4.0
    assert a_detail["token_refresh_attempted_at"] == 3.0 and not a_detail["token_refresh_uncertain"]
    assert row["token_refreshed"] and row["token_refreshed_at"] == 4.0
    assert row["stage_details"]["B0001"]["case_id"] == "case-01"
    assert row["stage_details"]["B0001"]["unit_id"] == case.inputs["P1"]["B0001"]["unit_id"]
    assert all(item["status"] == "not_run" and not item["approved"] for item in report if item["row_id"] is None)
    text = json.dumps(report)
    assert all(marker not in text for marker in (SOURCE_MARKER, MODEL_MARKER, ERROR_MARKER,
        "synthetic-key", "credential_reference", "auth_revision", "raw_json"))
    assert MODEL_MARKER in json.dumps(saved)


@pytest.mark.parametrize("attempt", [
    {"seconds": float("nan")}, {"seconds": True}, {"seconds": -1},
    {"result": {"rate_limit": {"status": "PRIVATE-NOT-A-RATE-CODE"}}},
    {"token_refresh": {"status": "unknown", "attempted_at": 3.0, "saved_at": None}},
    {"token_refresh": {"status": "saved", "attempted_at": 3.0, "saved_at": None}},
    {"token_refresh": {"status": "saved", "attempted_at": 3.0, "saved_at": float("inf")}},
])
def test_report_rejects_unbounded_telemetry(attempt):
    with pytest.raises(ValueError):
        api()._telemetry(attempt)
