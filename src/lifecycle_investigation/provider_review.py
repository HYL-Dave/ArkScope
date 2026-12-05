"""Keep deterministic listing decisions usable without launching an LLM."""

from dataclasses import asdict
from uuid import uuid4

from src.lifecycle_investigation.target import Target
from src.security_lifecycle_decision_policy import AUTOMATION_POLICY_VERSION, decision_context, persisted_terminal_decision
from src.security_lifecycle_fact_kernel import SecurityLifecycleFactKernel
from src.security_lifecycle_investigation import SecurityLifecycleInvestigationStore, create_automation_assessment, observation_fingerprint
from src.security_lifecycle_provider_authority import PROVIDER_OBSERVATION_SOURCE, classify_provider_listing, evaluate_provider_decision
from src.security_lifecycle_provider_snapshot import instant
from src.security_lifecycle_provider_store import ProviderCheckStore
from src.security_lifecycle_review import now
from src.ticker_identity_transition import build_automation_transition_preflight


def _decision(service, ticker, conn):
    Target(ticker=ticker, as_of=now(service)[:10])
    check = ProviderCheckStore.latest_for_connection(conn, ticker)
    if check is None:
        return None, None
    at = now(service)
    material, codes = ProviderCheckStore.current_material(conn, check, at=at)
    decision = classify_provider_listing(ticker=ticker, evidence=material,
        today=instant(at).date(), provider_codes=codes)
    action = ("symbol_continuation" if decision.state == "continuation" else
        "terminal_delisting" if decision.state == "terminal" else None)
    return {**asdict(decision), "action": action, "check_sha256": check["digest"]}, check


def provider_decision(service, ticker, *, conn=None):
    if conn is not None:
        return _decision(service, ticker, conn)[0]
    with service._profile_connection(write=False) as conn:
        value, _ = _decision(service, ticker, conn)
    return value


def _assess_snapshot(conn, check, *, sources, at):
    observation = check["observation"]
    if observation["source"] != PROVIDER_OBSERVATION_SOURCE:
        raise ValueError("provider_review_ineligible")
    evidence, facts, codes = ProviderCheckStore.review_material(conn, check, at=at)
    store = SecurityLifecycleInvestigationStore(conn)
    kernel = SecurityLifecycleFactKernel(store)
    identity = {key: observation[key] for key in ("source", "source_ref", "ticker")}
    case_id = store.ensure_case(**identity, at=at)
    fingerprint = observation_fingerprint(observation)
    case = dict(identity, case_id=case_id, observation=observation, source_presence="present",
                observation_fingerprint_sha256=fingerprint)
    state = store.project_case_state(case_id, observation_fingerprint_sha256=fingerprint)
    current = state["current_assessment"]
    if current is not None and current["author"] != "automation":
        return case_id, current["assessment_id"]
    owner = "provider-review-" + uuid4().hex
    claim = kernel.reserve_run(case_id=case_id, observation_fingerprint_sha256=fingerprint,
        policy_version=AUTOMATION_POLICY_VERSION, mode="live", execution_revision="provider-review-r1",
        execution_owner_id=owner, query_context={**identity, "case_id": case_id, "check_sha256": check["digest"]},
        diagnostics={}, at=at)
    if not claim.should_execute:
        matching = [item for item in state["assessment_history"]
                    if item["automation_run_id"] == claim.run_id and not item["stale"]]
        if claim.status in {"failed", "blocked"}:
            raise ValueError("provider_recheck_required")
        if claim.status != "succeeded" or not matching:
            raise ValueError("provider_review_unavailable")
        return case_id, matching[0]["assessment_id"]

    run_id = claim.run_id
    assessment_id = None
    try:
        if claim.status == "succeeded":
            decision, provenance = persisted_terminal_decision(store.get_automation_run(run_id))
        else:
            def preview(request):
                return build_automation_transition_preflight(conn, case=case, request=request, sources=sources, at=at)

            decision = evaluate_provider_decision(case=case, evidence=evidence, current_date=instant(at).date(),
                active_sources=sources, transition_preview=preview, provider_codes=codes)
            completed = kernel.complete_run(run_id=run_id, evidence=evidence, facts=facts, blockers=(),
                decision_tier=decision.decision_tier, action_readiness=decision.action_readiness, retry_at=None,
                diagnostics=check["diagnostics"], at=at, terminal_decision=decision_context(decision),
                refreshed_source_families=("listing_authority",))
            if completed.status != "succeeded":
                raise ValueError("provider_review_ineligible")
            provenance = completed.decision_provenance_sha256
        assessment_id = create_automation_assessment(store=store, run_id=run_id, decision=decision,
            observation_fingerprint_sha256=fingerprint, at=at)
        # Accept the evidence assessment, not a tracking change. Only the separate
        # attended confirmation command can authorize that change.
        if decision.decision_tier == "verified_automatic":
            assessment = store.get_assessment(assessment_id)
            if assessment["status"] == "draft":
                store.accept_assessment(assessment_id, observation_fingerprint_sha256=fingerprint,
                                        acceptance_authority="automation_policy", at=at)
            elif assessment["status"] != "accepted" or assessment["acceptance_authority"] not in {"automation_policy", "human"}:
                raise ValueError("provider_review_ineligible")
            proposals = store.generate_action_proposals(case_id=case_id, observation_fingerprint_sha256=fingerprint,
                                                        sources_by_ticker={check["ticker"]: sources}, at=at)
            if proposals["block_reason"] is not None:
                raise ValueError("provider_review_ineligible")
        kernel.complete_terminal_finalization(run_id=run_id, decision_provenance_sha256=provenance)
        return case_id, assessment_id
    except Exception:
        # Only completed assessments have a finalization backoff record. Saved evidence alone is retryable.
        if assessment_id is not None:
            kernel.record_terminal_finalization_failure(run_id=run_id, code="finalization_failed", at=at)
        raise
    finally:
        kernel.reconcile_running_runs(execution_owner_id=owner, at=at)


def prepare_provider_review(service, ticker, *, check_sha256, options, before_write):
    before_write()
    sources = service._read_service.sources_by_ticker()
    if sources is None:
        raise ValueError("tracking_state_unavailable")
    if not sources.get(ticker):
        raise ValueError("target_not_tracked")
    with service._profile_connection(write=False) as conn:
        decision, check = _decision(service, ticker, conn)
    if decision is None or decision["check_sha256"] != check_sha256:
        raise ValueError("provider_snapshot_changed")
    if decision["action"] is None:
        raise ValueError("provider_review_ineligible")
    before_write()
    with service._profile_connection(write=True) as conn:
        latest = ProviderCheckStore.latest_for_connection(conn, ticker)
        if latest is None or latest["digest"] != check_sha256:
            raise ValueError("provider_snapshot_changed")
        active = service._read_service.sources_by_ticker()
        if active is None or not active.get(ticker):
            raise ValueError("target_not_tracked" if active is not None else "tracking_state_unavailable")
        case_id, assessment_id = _assess_snapshot(conn, latest, sources=tuple(sorted(set(active[ticker]))), at=now(service))
    before_write()
    with service._profile_connection(write=False) as conn:
        current, _ = _decision(service, ticker, conn)
        if current is None or current["check_sha256"] != check_sha256:
            raise ValueError("provider_snapshot_changed")
    return service.prepare_review(case_id, assessment_id=assessment_id, options=options)
