"""Old automatic approvals are records, not permission to change tracking."""

import sqlite3

import pytest

from tests.test_ticker_identity_routes import _build_context, _client


@pytest.mark.parametrize("execute_on", ["2026-08-25", "2026-08-26"])
def test_old_approval_is_labelled_and_cancellable_but_never_directly_executable(tmp_path, monkeypatch, execute_on):
    from src.api.routes import lifecycle_investigation
    from src.security_lifecycle_decision_policy import AUTOMATION_POLICY_VERSION

    context = _build_context(tmp_path)
    permissions = []
    client = _client(context, monkeypatch, permissions)
    client.app.include_router(lifecycle_investigation.router)
    root = "/security-lifecycle"
    case = f"{root}/cases/{context['case_id']}"
    preview = client.get(f"{case}/transition-preview", params={"execute_on": execute_on}).json()
    payload = {"execute_on": execute_on, "preview_sha256": preview["preview_sha256"]}
    created = client.post(f"{case}/approve-transition", json=payload)
    assert created.status_code == 200
    transition_id = created.json()["transition_id"]
    with sqlite3.connect(context["profile_path"]) as conn:
        conn.execute("UPDATE ticker_identity_transitions SET approval_authority='automation_policy', "
                     "automation_policy_version=?,rule_id='synthetic-policy',rule_version='1' WHERE transition_id=?",
                     (AUTOMATION_POLICY_VERSION, transition_id))
    permissions.clear()
    response = client.get(f"{root}/investigations/actions")
    assert response.status_code == 200
    row, = response.json()["actions"]
    assert row["state"] == "legacy_reapproval"
    retry = client.post(f"{root}/transitions/{transition_id}/retry", json={"preview_sha256": preview["preview_sha256"]})
    assert retry.status_code == 409
    assert retry.json()["detail"]["code"] == "fresh_provider_review_required"
    assert permissions == []
    reassigned = client.post(f"{case}/approve-transition", json=payload)
    assert reassigned.status_code in (409, 422)
    assert reassigned.json()["detail"]["code"] == "fresh_provider_review_required"
    with sqlite3.connect(context["profile_path"]) as conn:
        assert conn.execute("SELECT status,approval_authority FROM ticker_identity_transitions WHERE transition_id=?",
                            (transition_id,)).fetchone() == ("approved", "automation_policy")
        assert conn.execute("SELECT count(*) FROM ticker_identity_transition_attempts").fetchone() == (0,)
    assert client.post(f"{root}/transitions/{transition_id}/cancel").status_code == 200
    assert client.get(f"{root}/investigations/actions").json()["actions"] == []


def test_no_new_web_investigation_or_runtime_settings_routes():
    from src.api.app import create_app
    from tests.api_helpers import iter_app_routes

    prefix = "/security-lifecycle/investigations"
    actual = {(method, r.path.removeprefix(prefix)) for r in iter_app_routes(create_app())
              if r.path.startswith(prefix) for method in r.methods}
    assert actual == {("GET", "/targets"), ("GET", "/actions"), ("GET", "/targets/{ticker}/providers"),
                      ("POST", "/targets/{ticker}/providers/check"), ("POST", "/targets/{ticker}/providers/prepare"),
                      ("GET", "/targets/{ticker}/latest"), ("GET", "/runs/{run_id}"), ("GET", "/{run_id}")}


def test_stale_receipt_cannot_be_relabelled_but_new_market_check_and_human_confirmation_work(tmp_path):
    from dataclasses import replace
    from src.lifecycle_investigation.provider_review import prepare_provider_review, provider_decision
    from src.security_lifecycle_listing_evidence import _evidence
    from src.ticker_identity_transition import TransitionOptions
    from tests.test_security_lifecycle_provider_authority import terminal_records
    from tests.test_security_lifecycle_terminal_workflow import setup_workflow

    c = setup_workflow(tmp_path, assess=False, event_available=False)
    service = c["service"]
    options = TransitionOptions(execute_on="2026-09-10")

    def prepare():
        digest = provider_decision(service, "OLD")["check_sha256"]
        return prepare_provider_review(service, "OLD", check_sha256=digest, options=options, before_write=lambda: None)

    def confirm(packet):
        return service.confirm_review(packet["case_id"], assessment_id=packet["assessment_id"],
            packet_sha256=packet["packet_sha256"], action=packet["action"], options=options, before_write=lambda: None)

    old = prepare()
    tid = confirm(old)["transition_id"]
    with sqlite3.connect(c["profile"]) as conn:
        conn.execute("UPDATE ticker_identity_transitions SET approval_authority='automation_policy', "
                     "automation_policy_version='historic',rule_id='fixture',rule_version='1' WHERE transition_id=?", (tid,))
    with pytest.raises(ValueError, match="fresh_provider_review_required"):
        confirm(old)
    c["now"][0] = "2026-09-06T01:01:00Z"
    rows = tuple(_evidence(replace(row, retrieved_at=c["now"][0])) for row in terminal_records())
    c["checks"].record(ticker="OLD", at=c["now"][0], evidence=rows, diagnostics={}, blockers=("massive_not_found",))
    new = prepare()
    assert new["provider_check_sha256"] != old["provider_check_sha256"] and new["ready"]
    new_id = confirm(new)["transition_id"]
    assert new_id != tid
    with sqlite3.connect(c["profile"]) as conn:
        assert dict(conn.execute("SELECT transition_id,approval_authority FROM ticker_identity_transitions")) == {
            tid: "automation_policy", new_id: "attended_user"}


@pytest.mark.parametrize("reversible", [False, True])
def test_filing_history_uses_real_reverse_readiness_without_offering_another_check(reversible):
    from types import SimpleNamespace
    from src.security_lifecycle_current import _action

    transition = dict(review_id="archived", transition_id="synthetic", status="applied", approved_preview={},
                      case_id="case", assessment_id="assessment", approved_preview_sha256="a"*64,
                      execute_on="2026-09-01", kind="terminal_delisting")
    store = SimpleNamespace(get=lambda key: transition,
        reverse_readiness=lambda key: dict(reversible=reversible, expected_state_sha256="same",
            observed_state_sha256="same" if reversible else "changed", block_reasons=[] if reversible else ["reverse_state_changed"]))
    result = _action(dict(bucket="history", review_id="archived", historical=True, case_ids=["case"]),
                     [dict(case_id="case", source="sec_edgar")], [transition], store, today="2026-09-08")
    assert result["kind"] == "none" and result["can_reverse"] is reversible


@pytest.mark.parametrize("failure", ["evaluate_provider_decision", "create_automation_assessment", "complete_terminal_finalization"])
def test_provider_preview_failure_has_a_recoverable_next_step(tmp_path, monkeypatch, failure):
    from dataclasses import replace
    from src.lifecycle_investigation import provider_review
    from src.security_lifecycle_listing_evidence import _evidence
    from tests.test_security_lifecycle_provider_authority import terminal_records
    from tests.test_security_lifecycle_terminal_workflow import prepare_snapshot, setup_workflow

    context = setup_workflow(tmp_path, assess=False, event_available=False)
    requires_new_check = failure == "evaluate_provider_decision"
    owner = provider_review.SecurityLifecycleFactKernel if failure == "complete_terminal_finalization" else provider_review
    with monkeypatch.context() as patch:
        def fail(*args, **kwargs):
            raise RuntimeError("synthetic evaluation failure")
        patch.setattr(owner, failure, fail)
        with pytest.raises(RuntimeError, match="synthetic evaluation failure"):
            prepare_snapshot(context)
    if requires_new_check:
        with pytest.raises(ValueError, match="provider_recheck_required"):
            prepare_snapshot(context)
    # Wait out finalization backoff without making another observation.
    context["now"][0] = "2026-09-05T01:20:00Z"
    if requires_new_check:
        records = tuple(_evidence(replace(row, retrieved_at=context["now"][0])) for row in terminal_records())
        context["checks"].record(ticker="OLD", at=context["now"][0], evidence=records,
                                 diagnostics={}, blockers=("massive_not_found",))
    assert prepare_snapshot(context)["ready"]
    with sqlite3.connect(context["profile"]) as conn:
        assert conn.execute("SELECT count(*) FROM ticker_identity_transitions").fetchone() == (0,)
