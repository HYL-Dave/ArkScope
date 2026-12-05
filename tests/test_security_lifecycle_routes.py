from __future__ import annotations

import hashlib
import inspect
import json
import sqlite3
from datetime import datetime, timezone

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from tests.api_helpers import iter_app_routes


_AT = "2026-08-20T00:00:00Z"
_SOURCE_REF = "listing:EA"


def _listing_locator(**overrides):
    locator = {
        "locator_kind": "listing_directory_snapshot",
        "adapter": "massive_reference",
        "authority": "massive",
        "directory": None,
        "candidate_ticker": "EA",
        "expected_active_state": True,
        "listing_status": "active",
        "market": "stocks",
        "primary_exchange": "XNAS",
        "security_type": "CS",
        "issuer_cik": "0000000001",
        "composite_figi": None,
        "delisted_utc": None,
        "source_as_of": "2026-08-28",
        "provider_last_updated_utc": None,
        "snapshot_complete": True,
        "source_document_sha256": "b" * 64,
        "adapter_version": "listing-authority-v1",
    }
    locator.update(overrides)
    return locator


def _insert_automation_evidence(
    context,
    *,
    evidence_id,
    source_family,
    kind,
    adapter,
    excerpt,
    source_url=None,
    source_document_sha256=None,
    source_locator=None,
):
    run_id = str(context["profile_conn"].execute(
        "SELECT run_id FROM security_lifecycle_automation_runs LIMIT 1"
    ).fetchone()[0])
    context["profile_conn"].execute(
        "INSERT INTO security_lifecycle_evidence "
        "(evidence_id,case_id,run_id,automation_run_id,source_family,kind,"
        "source_url,title,publisher,domain,source_published_at,retrieved_at,"
        "adapter,excerpt,content_sha256,source_document_sha256,"
        "source_locator_json,evidence_dedupe_key,mime_type,document_status,"
        "created_at) VALUES (?,?,NULL,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,NULL,?)",
        (
            evidence_id,
            context["case_id"],
            run_id,
            source_family,
            kind,
            source_url,
            f"{source_family} fixture",
            f"{source_family} fixture",
            "example.com",
            "2026-08-28",
            _AT,
            adapter,
            excerpt,
            hashlib.sha256(excerpt.encode()).hexdigest(),
            source_document_sha256,
            json.dumps(source_locator or {}, separators=(",", ":"), sort_keys=True),
            f"route-projection:{evidence_id}",
            "application/json",
            _AT,
        ),
    )


def _build_context(
    tmp_path,
    *,
    with_observation=True,
    materialize_profile_case=True,
):
    from src.security_lifecycle import SecurityLifecycleStore
    from src.security_lifecycle_provider_store import ProviderCheckStore
    from src.security_lifecycle_investigation import (
        SecurityLifecycleInvestigationStore,
        case_id_for,
        observation_fingerprint,
    )
    from src.tools.security_lifecycle_tools import SecurityLifecycleReadService
    from src.profile_state import ProfileStateStore

    market_path = tmp_path / "market_data.db"
    profile_path = tmp_path / "profile_state.db"
    market_conn = sqlite3.connect(market_path)
    market_store = SecurityLifecycleStore(market_conn)
    market_conn.close()

    profile_conn = sqlite3.connect(profile_path, check_same_thread=False)
    profile_store = SecurityLifecycleInvestigationStore(
        profile_conn,
        id_factory=lambda prefix, ordinal: f"{prefix}_{ordinal:04d}",
    )
    observation = None
    if with_observation:
        checks = ProviderCheckStore(profile_path)
        checks.record(ticker="EA", at="2026-08-04T00:00:00Z", evidence=(), diagnostics={})
        observation = checks.latest()["EA"]["observation"]
    if materialize_profile_case:
        case_id = profile_store.ensure_case(
            source="listing_authority",
            source_ref=_SOURCE_REF,
            ticker="EA",
            at=_AT,
        )
    else:
        case_id = case_id_for("listing_authority", _SOURCE_REF, "EA")
    fingerprint = observation_fingerprint(observation) if observation else ""
    service = SecurityLifecycleReadService(
        market_db_path=str(market_path),
        profile_db_path=str(profile_path),
        source_loader=lambda: {"EA": ("manual_lists",)},
    )
    settings_store = ProfileStateStore(profile_path)
    return {
        "market_path": market_path,
        "profile_path": profile_path,
        "profile_conn": profile_conn,
        "store": profile_store,
        "settings_store": settings_store,
        "service": service,
        "case_id": case_id,
        "fingerprint": fingerprint,
    }


def _client(context, monkeypatch):
    from src.api import dependencies
    from src.api.routes import security_lifecycle as routes

    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[dependencies.get_security_lifecycle_read_service] = (
        lambda: context["service"]
    )
    app.dependency_overrides[dependencies.get_profile_store] = (
        lambda: context["settings_store"]
    )
    monkeypatch.setattr(routes, "_utc_now", lambda: _AT)
    return TestClient(app)


def _stored_evidence(context):
    return context["store"].add_evidence(
        case_id=context["case_id"], run_id=None, kind="manual_text", adapter="manual",
        excerpt="Official issuer evidence.", source_url=None, title=None, publisher=None,
        domain=None, source_published_at=None, retrieved_at=None, mime_type="text/plain",
        document_status=None, at=_AT, source_family="manual",
    )


def _create_automation_draft(context):
    from src.security_lifecycle_decision_policy import AUTOMATION_POLICY_VERSION
    from src.security_lifecycle_fact_kernel import (
        AutomationEvidence,
        AutomationFact,
        SecurityLifecycleFactKernel,
    )
    from src.security_lifecycle_investigation import create_automation_assessment

    kernel = SecurityLifecycleFactKernel(context["store"])
    claim = kernel.reserve_run(
        case_id=context["case_id"],
        observation_fingerprint_sha256=context["fingerprint"],
        policy_version=AUTOMATION_POLICY_VERSION,
        mode="historical",
        execution_revision="trusted-lifecycle-execution-r1",
        execution_owner_id="test-routes-owner",
        query_context={"case_id": context["case_id"], "ticker": "EA"},
        diagnostics={"sec_attempts": 0},
        at=_AT,
    )
    excerpt = "The tracked security may continue under ticker EA2."
    evidence = AutomationEvidence(
        evidence_id="sec-evidence",
        source_family="regulator",
        adapter="sec_edgar",
        kind="regulator_excerpt",
        source_url="https://www.sec.gov/Archives/example/ea-8k.htm",
        title="EA filing",
        publisher="SEC EDGAR",
        domain="sec.gov",
        source_published_at="2026-08-20",
        retrieved_at=_AT,
        excerpt=excerpt,
        content_sha256=hashlib.sha256(excerpt.encode()).hexdigest(),
        source_document_sha256="d" * 64,
        source_locator={"accession": _SOURCE_REF},
        evidence_dedupe_key="sec:route",
    )
    start = excerpt.encode().index(b"EA2")
    fact = AutomationFact(
        evidence_id=evidence.evidence_id,
        fact_type="successor_ticker",
        normalized_value="EA2",
        source_span_start=start,
        source_span_end=start + 3,
        cited_text_sha256=hashlib.sha256(b"EA2").hexdigest(),
        extractor_rule_id="sec.symbol_change",
        extractor_rule_version="1",
    )
    kernel.complete_run(
        run_id=claim.run_id,
        evidence=(evidence,),
        facts=(fact,),
        blockers=(),
        decision_tier="review_suggested",
        action_readiness="action_blocked",
        retry_at=None,
        diagnostics={"sec_attempts": 1},
        at=_AT,
    )
    return create_automation_assessment(
        store=context["store"],
        run_id=claim.run_id,
        decision={
            "decision_tier": "review_suggested",
            "action_readiness": "action_blocked",
            "relevance": "direct_tracked_security",
            "confidence": "medium",
            "outcomes": ("symbol_changed",),
            "conclusion": "The tracked security may continue under ticker EA2.",
            "impact_summary": "Review the cited identity evidence.",
            "successor_ticker": "EA2",
            "destination_venue": "NASDAQ",
            "effective_date": "2026-08-25",
            "counterparty_name": None,
            "counterparty_ticker": None,
            "counterparty_cik": None,
            "consideration_currency": None,
            "cash_per_security_decimal": None,
            "exchange_ratio_decimal": None,
            "rule_id": "lifecycle.simple_symbol_continuation",
            "rule_version": "1",
            "decision_issues": ("preview:successor_hidden",),
            "transition_requested": False,
        },
        observation_fingerprint_sha256=context["fingerprint"],
        at=_AT,
    )


def _insert_automation_blocker(context, detail):
    run_id = str(
        context["profile_conn"]
        .execute(
            "SELECT run_id FROM security_lifecycle_automation_runs "
            "ORDER BY created_at DESC,rowid DESC LIMIT 1"
        )
        .fetchone()[0]
    )
    context["profile_conn"].execute(
        "INSERT INTO security_lifecycle_automation_run_blockers "
        "(automation_run_id,blocker_code,retryable,context_json,created_at) "
        "VALUES (?,?,?,?,?)",
        (
            run_id,
            "market_confirmation_missing",
            1,
            json.dumps(detail, separators=(",", ":"), sort_keys=True),
            _AT,
        ),
    )
    context["profile_conn"].commit()
    return run_id


@pytest.fixture
def actual_app_route_rows():
    from src.api.app import create_app

    return {
        (method, route.path)
        for route in iter_app_routes(create_app())
        for method in sorted(route.methods or ())
        if method not in {"HEAD", "OPTIONS"}
    }


@pytest.mark.parametrize(
    "method,path",
    (
        ("GET", "/security-lifecycle/cases"),
        ("GET", "/security-lifecycle/cases/{case_id}"),
        ("GET", "/security-lifecycle/investigations/{run_id}"),
        ("GET", "/security-lifecycle/investigations/runs/{run_id}"),
        ("POST", "/security-lifecycle/cases/{case_id}/assessments"),
        ("POST", "/security-lifecycle/assessments/{assessment_id}/accept"),
        ("POST", "/security-lifecycle/cases/{case_id}/acknowledgements"),
        ("POST", "/security-lifecycle/acknowledgements/{acknowledgement_id}/reopen"),
        ("POST", "/security-lifecycle/action-proposals/{proposal_id}/dismiss"),
        pytest.param("GET", "/security-lifecycle/cases/{case_id}/audit", id="case-audit"),
        pytest.param("GET", "/security-lifecycle/reviews/{review_id}", id="current-review-detail"),
        pytest.param("POST", "/security-lifecycle/evidence/{evidence_id}/translations", id="evidence-translation"),
        pytest.param("POST", "/security-lifecycle/cases/{case_id}/automation/run", id="case-automation"),
        pytest.param("GET", "/security-lifecycle/automation", id="retired-schedule"),
        pytest.param("GET", "/security-lifecycle/candidates", id="retired-filing-candidates"),
        pytest.param("PUT", "/security-lifecycle/automation", id="retired-schedule-config"),
        pytest.param("POST", "/security-lifecycle/automation/run", id="retired-scan"),
        pytest.param("POST", "/security-lifecycle/cases/{case_id}/evidence", id="retired-manual-evidence"),
        pytest.param("GET", "/security-lifecycle/review-confirmations/{transition_id}", id="review-confirmation"),
    ),
)
def test_actual_app_excludes_unused_lifecycle_http_entry(actual_app_route_rows, method, path):
    assert (method, path) not in actual_app_route_rows


def test_app_mounts_the_exact_lifecycle_route_surface_and_retires_old_review_routes(actual_app_route_rows):
    rows = actual_app_route_rows
    expected = {
        ("GET", "/market-data/price-repair/operations"),
        ("GET", "/market-data/price-repair/{repair_id}"),
        ("POST", "/market-data/price-repair/{repair_id}/resume"),
        ("GET", "/security-lifecycle/case-counts"),
        ("GET", "/security-lifecycle/reviews"),
        ("GET", "/security-lifecycle/cases/{case_id}/transition-preview"),
        ("POST", "/security-lifecycle/cases/{case_id}/approve-transition"),
        ("GET", "/security-lifecycle/cases/{case_id}/review"),
        ("POST", "/security-lifecycle/cases/{case_id}/confirm-review"),
        ("POST", "/security-lifecycle/transitions/{transition_id}/cancel"),
        ("POST", "/security-lifecycle/transitions/{transition_id}/retry"),
        ("POST", "/security-lifecycle/transitions/{transition_id}/reverse"),
        ("GET", "/security-lifecycle/transition-activity"),
        (
            "POST",
            "/security-lifecycle/transition-activity/{activity_id}/acknowledge",
        ),
    }
    assert expected <= rows
    assert len(rows) == 251
    assert ("GET", "/sa/article-review/batches/{batch_id}/articles/{article_id}") in rows
    assert ("GET", "/sa/market-news/{news_id}/capture") in rows
    assert ("POST", "/sa/article-review/reader/versions") in rows
    assert ("GET", "/sa/research-targets") in rows
    assert ("POST", "/sa/article-review/batches/{batch_id}/stop") in rows
    assert ("GET", "/sa/article-review/batches/{batch_id}/completion/{unit_id}/{round}") in rows
    assert ("POST", "/sa/article-review/batches/{batch_id}/completion/{unit_id}/{round}/translation") in rows
    assert not any(path.endswith(("/budget-additions", "/finalize-budget", "/finalize-preview")) for _, path in rows)
    assert ("GET", "/sa/holding-periods/{period_id}") in rows
    assert {row for row in rows if row[1] == "/config/credentials/{credential_id}/oauth/sign-out"} == {
        ("POST", "/config/credentials/{credential_id}/oauth/sign-out"),
    }
    assert {row for row in rows if row[1] == "/sa/comment-repair-status"} == {
        ("GET", "/sa/comment-repair-status"),
    }
    assert {row for row in rows if row[1].startswith("/fundamentals/")} == {
        ("GET", "/fundamentals/coverage"),
        ("GET", "/fundamentals/{ticker}"),
        ("POST", "/fundamentals/{ticker}/refresh"),
    }
    assert {
        ("GET", "/sa/acquisition-status"),
        ("GET", "/sa/article-acquisition-settings"),
        ("PUT", "/sa/article-acquisition-settings"),
        ("GET", "/sa/financial-acquisition-settings"),
        ("PUT", "/sa/financial-acquisition-settings"),
        ("GET", "/sa/body-recovery-status"),
        ("GET", "/providers/data-catalog"),
        ("GET", "/sec-research/issuer/resolve"),
        ("POST", "/sec-research/issuer/refresh"),
        ("GET", "/providers/data-routes"),
        ("PUT", "/providers/data-routes/{dataset}"),
        ("PUT", "/providers/request-budgets/financial_datasets"),
        ("PUT", "/providers/financial-read-settings"),
    } <= rows
    assert ("PUT", "/news/settings") not in rows
    assert {row for row in rows if row[1].startswith("/news/")} == {
        ("GET", "/news/status"), ("PUT", "/news/settings/normalized-writes"),
        ("GET", "/news/settings/ibkr"), ("PUT", "/news/settings/ibkr"),
        ("GET", "/news/feed"), ("GET", "/news/captures/{capture_id}"), ("GET", "/news/{ticker}"), ("GET", "/news/search/keyword"),
    }
    assert ("GET", "/sec/{ticker}") not in rows
    assert {row for row in rows if row[1].startswith("/sec-research/")} == {
        ("GET", "/sec-research/issuer/resolve"),
        ("POST", "/sec-research/issuer/refresh"),
        ("GET", "/sec-research/citation"),
        ("GET", "/sec-research/schedule-status"),
        ("GET", "/sec-research/{cik}"),
        ("POST", "/sec-research/{cik}/refresh"),
        ("GET", "/sec-research/config"),
        ("PUT", "/sec-research/config"),
        ("GET", "/sec-research/{cik}/filings"),
        ("GET", "/sec-research/{cik}/filing-forms"),
        ("GET", "/sec-research/{cik}/facts"),
    }
    assert {row for row in rows if row[1].startswith("/security-lifecycle/investigations/")} == {
        ("GET", "/security-lifecycle/investigations/targets"),
        ("GET", "/security-lifecycle/investigations/targets/{ticker}/providers"),
        ("POST", "/security-lifecycle/investigations/targets/{ticker}/providers/check"),
        ("POST", "/security-lifecycle/investigations/targets/{ticker}/providers/prepare"),
        ("GET", "/security-lifecycle/investigations/actions"),
        ("GET", "/security-lifecycle/investigations/targets/{ticker}/latest"),
    }
    assert not {row for row in rows if "/web-" in row[1]}
    assert (
        "POST",
        "/security-lifecycle/cases/{case_id}/investigations",
    ) not in rows
    assert {
        ("GET", "/market-data/security-lifecycle"),
        ("PUT", "/market-data/security-lifecycle/events/{event_id}"),
        ("PUT", "/market-data/security-lifecycle/relationships/{relationship_id}"),
    }.isdisjoint(rows)


def test_operator_detail_reaches_local_audit_and_ai_tool_identically(
    tmp_path,
    monkeypatch,
):
    from src.tools import security_lifecycle_tools

    context = _build_context(tmp_path)
    try:
        _create_automation_draft(context)
        _insert_automation_blocker(
            context,
            {
                "code": "candidate_budget_exceeded",
                "candidate_count": 9,
                "query_limit": 8,
                "provider_contacted": False,
            },
        )
        local_case = context["service"].get_case_audit(context["case_id"])

        monkeypatch.setattr(
            security_lifecycle_tools,
            "SecurityLifecycleReadService",
            lambda **_kwargs: context["service"],
        )
        ai_case = security_lifecycle_tools.get_security_lifecycle_case(
            context["case_id"]
        )["case"]

        expected = {
            "blocker_code": "market_confirmation_missing",
            "retryable": True,
            "operator_detail": {
                "code": "candidate_budget_exceeded",
                "candidate_count": 9,
                "query_limit": 8,
                "provider_contacted": False,
            },
        }
        assert local_case["automation_runs"][0]["blockers"] == [expected]
        assert ai_case["automation_runs"][0]["blockers"] == [expected]
    finally:
        context["profile_conn"].close()


def test_local_audit_and_ai_share_one_exact_closed_automation_run_projection(
    tmp_path,
    monkeypatch,
):
    from src.security_lifecycle_decision_policy import AUTOMATION_POLICY_VERSION
    from src.tools import security_lifecycle_tools

    context = _build_context(tmp_path)
    try:
        _create_automation_draft(context)
        run_id = _insert_automation_blocker(
            context,
            {
                "code": "future_operator_detail",
                "candidate_count": 999,
                "query_limit": 1,
                "provider_contacted": True,
                "internal_candidate_hash": "raw-context-sentinel",
                "internal_case_id": context["case_id"],
                "arbitrary_unknown_key": {"secret": "must-not-escape"},
            },
        )
        failure = {
            "attempt_count": 1,
            "code": "finalization_failed",
            "failed_at": "2026-08-25T12:00:00Z",
            "retry_not_before": "2026-08-25T12:15:00Z",
        }
        context["profile_conn"].execute(
            "UPDATE security_lifecycle_automation_runs SET run_key=?,"
            "query_context_json=?,diagnostics_json=? WHERE run_id=?",
            (
                "private-run-key-sentinel",
                json.dumps(
                    {
                        "terminal_finalization_failure": failure,
                        "query_context_sentinel": "private-query-context-sentinel",
                        "execution_owner_id": "private-owner-sentinel",
                        "internal_hash": "private-hash-sentinel",
                        "internal_id": "private-id-sentinel",
                    },
                    separators=(",", ":"),
                    sort_keys=True,
                ),
                json.dumps(
                    {"private-diagnostics-sentinel": 1},
                    separators=(",", ":"),
                    sort_keys=True,
                ),
                run_id,
            ),
        )
        context["profile_conn"].commit()

        real_get_case = context["service"].get_case

        def get_case_with_future_field(case_id, *, include_archived=False):
            case = real_get_case(case_id, include_archived=include_archived)
            case["automation_runs"][0]["future_run_field"] = (
                "private-run-future-sentinel"
            )
            return case

        monkeypatch.setattr(context["service"], "get_case", get_case_with_future_field)
        local_case = context["service"].get_case_audit(context["case_id"])

        monkeypatch.setattr(
            security_lifecycle_tools,
            "SecurityLifecycleReadService",
            lambda **_kwargs: context["service"],
        )
        ai_case = security_lifecycle_tools.get_security_lifecycle_case(
            context["case_id"]
        )["case"]

        expected_run = {
            "run_id": run_id,
            "case_id": context["case_id"],
            "mode": "historical",
            "status": "succeeded",
            "policy_version": AUTOMATION_POLICY_VERSION,
            "decision_tier": "review_suggested",
            "action_readiness": "action_blocked",
            "failure_code": None,
            "blockers": [
                {
                    "blocker_code": "market_confirmation_missing",
                    "retryable": True,
                }
            ],
            "retry_at": None,
            "started_at": _AT,
            "finished_at": _AT,
            "created_at": _AT,
            "updated_at": _AT,
            "terminal_finalization_failure": failure,
        }
        assert [
            local_case["automation_runs"][0],
            ai_case["automation_runs"][0],
        ] == [expected_run, expected_run]

        for payload in (local_case, ai_case):
            encoded = json.dumps(payload, sort_keys=True)
            for sentinel in (
                "private-run-key-sentinel",
                "private-query-context-sentinel",
                "private-diagnostics-sentinel",
                "private-owner-sentinel",
                "private-hash-sentinel",
                "private-id-sentinel",
                "private-run-future-sentinel",
                "raw-context-sentinel",
                "must-not-escape",
            ):
                assert sentinel not in encoded
            assert "context_json" not in encoded
    finally:
        context["profile_conn"].close()


def test_case_detail_separates_source_evidence_assessment_acknowledgement_and_proposal(tmp_path, monkeypatch):
    context = _build_context(tmp_path)
    try:
        automation_assessment_id = _create_automation_draft(context)
        evidence_id = _stored_evidence(context)
        evidence = dict(
            context["profile_conn"].execute(
                "SELECT * FROM security_lifecycle_evidence WHERE evidence_id=?",
                (evidence_id,),
            ).fetchone()
        )
        context["profile_conn"].execute(
            "INSERT INTO security_lifecycle_evidence_translations "
            "(evidence_id,evidence_content_sha256,locale,translated_text,provider,"
            "model,harness,translated_at) VALUES (?,?,?,?,?,?,?,?)",
            (
                evidence_id,
                evidence["content_sha256"],
                "zh-Hant",
                "官方發行人證據。",
                "anthropic",
                "claude-sonnet-5-5",
                "claude_subscription_structured_output",
                _AT,
            ),
        )
        context["profile_conn"].commit()
        store = context["store"]
        case_id = context["case_id"]
        fingerprint = context["fingerprint"]
        assessment_id = store.create_assessment(
            case_id=case_id, author="human", at=_AT, observation_fingerprint_sha256=fingerprint,
            relevance="direct_tracked_security", confidence="high", conclusion="Synthetic conclusion.",
            impact_summary="Synthetic impact.", outcomes=["acquisition_stock"], successor_ticker="EA2",
            citations=[{"reference_kind": "observation", "cited_content_sha256": fingerprint},
                       {"reference_kind": "evidence", "evidence_id": evidence_id}],
        )
        store.accept_assessment(assessment_id, observation_fingerprint_sha256=fingerprint,
                                acceptance_authority="human", at=_AT)
        store.generate_action_proposals(case_id=case_id, observation_fingerprint_sha256=fingerprint,
                                        sources_by_ticker=context["service"].sources_by_ticker(), at=_AT)
        case = context["service"].get_case(case_id)
        audit = context["service"].get_case_audit(context["case_id"])
        assert case["observation"]["filing_form"] == "LISTING_STATUS"
        assert case["active_sources"] == ["manual_lists"]
        assert audit["observation_fingerprint_sha256"] == context["fingerprint"]
        assert len(audit["evidence"]) == 2
        assert {row["source_family"] for row in audit["evidence"]} == {
            "manual",
            "regulator",
        }
        translated = next(
            row for row in audit["evidence"] if row["evidence_id"] == evidence_id
        )
        assert translated["excerpt"] == "Official issuer evidence."
        assert translated["translations"] == [
            {
                "evidence_id": evidence_id,
                "evidence_content_sha256": evidence["content_sha256"],
                "locale": "zh-Hant",
                "translated_text": "官方發行人證據。",
                "provider": "anthropic",
                "model": "claude-sonnet-5-5",
                "harness": "claude_subscription_structured_output",
                "translated_at": _AT,
            }
        ]
        assert case["current_assessment"]["assessment_id"] == assessment_id
        assert audit["acknowledgement_history"] == []
        assert case["proposals"]
        assert len(audit["automation_runs"]) == 1
        assert audit["automation_runs"][0]["status"] == "succeeded"
        assert audit["automation_runs"][0]["decision_tier"] == "review_suggested"
        assert audit["automation_runs"][0]["action_readiness"] == "action_blocked"
        assert audit["automation_runs"][0]["blockers"] == []
        assert len(audit["automation_facts"]) == 1
        assert audit["automation_facts"][0]["fact_type"] == "successor_ticker"
        assert audit["automation_facts"][0]["normalized_value"] == "EA2"
        assert audit["automation_facts"][0]["source_family"] == "regulator"
        assert automation_assessment_id in {
            row["assessment_id"] for row in audit["assessment_history"]
        }
    finally:
        context["profile_conn"].close()


def test_active_case_readers_share_closed_projection_and_compact_listing_dto(
    tmp_path,
    monkeypatch,
):
    context = _build_context(tmp_path)
    try:
        _create_automation_draft(context)
        for values in (
            {
                "evidence_id": "evidence-listing",
                "source_family": "listing_authority",
                "kind": "listing_directory_snapshot",
                "adapter": "massive_reference",
                "excerpt": '{"listing_status":"active","secret":"canonical-only"}',
                "source_url": "https://api.massive.com/v3/reference/tickers",
                "source_document_sha256": "b" * 64,
                "source_locator": _listing_locator(),
            },
            {
                "evidence_id": "evidence-ibkr",
                "source_family": "market_infrastructure",
                "kind": "market_infrastructure_snapshot",
                "adapter": "ibkr_contract",
                "excerpt": "IBKR exact contract snapshot.",
            },
            {
                "evidence_id": "evidence-publisher",
                "source_family": "publisher",
                "kind": "publisher_excerpt",
                "adapter": "internal_news",
                "excerpt": "Legacy publisher reporting.",
            },
            {
                "evidence_id": "evidence-general-web",
                "source_family": "general_web",
                "kind": "hosted_search_citation",
                "adapter": "hosted_search",
                "excerpt": "Inactive general web result.",
            },
        ):
            _insert_automation_evidence(context, **values)
        context["profile_conn"].commit()
        _stored_evidence(context)

        detail = context["service"].get_case_audit(context["case_id"])
        assert {row["source_family"] for row in detail["evidence"]} == {
            "regulator",
            "listing_authority",
            "market_infrastructure",
            "manual",
        }
        listing = next(
            row
            for row in detail["evidence"]
            if row["source_family"] == "listing_authority"
        )
        assert listing == {
            "evidence_id": "evidence-listing",
            "source_family": "listing_authority",
            "kind": "listing_directory_snapshot",
            "source_url": "https://api.massive.com/v3/reference/tickers",
            "created_at": _AT,
            "listing": {
                "authority": "massive",
                "directory": None,
                "candidate_ticker": "EA",
                "listing_status": "active",
                "market": "stocks",
                "primary_exchange": "XNAS",
                "source_as_of": "2026-08-28",
                "provider_last_updated_utc": None,
            },
        }
        assert "canonical-only" not in json.dumps(detail)
        assert next(
            row for row in detail["evidence"] if row["source_family"] == "regulator"
        )["excerpt"] == "The tracked security may continue under ticker EA2."
        assert next(
            row for row in detail["evidence"] if row["source_family"] == "manual"
        )["excerpt"] == "Official issuer evidence."

        listed = context["service"].list_cases()["cases"][0]
        assert listed["evidence_count"] == 4
        assert set(listed["source_family_status"]) <= {
            "regulator",
            "listing_authority",
            "market_infrastructure",
            "manual",
        }
        raw_families = [
            row["source_family"]
            for row in context["store"].list_evidence(context["case_id"])
        ]
        assert raw_families.count("publisher") == 1
        assert raw_families.count("general_web") == 1
    finally:
        context["profile_conn"].close()


def test_case_readers_omit_one_malformed_listing_without_losing_the_case_or_other_evidence(
    tmp_path,
    monkeypatch,
):
    context = _build_context(tmp_path)
    try:
        _create_automation_draft(context)
        _insert_automation_evidence(
            context,
            evidence_id="evidence-listing",
            source_family="listing_authority",
            kind="listing_directory_snapshot",
            adapter="massive_reference",
            excerpt='{"listing_status":"active","secret":"canonical-only"}',
            source_url="https://api.massive.com/v3/reference/tickers",
            source_document_sha256="b" * 64,
            source_locator=_listing_locator(authority="arbitrary_provider"),
        )
        _insert_automation_evidence(
            context,
            evidence_id="evidence-ibkr",
            source_family="market_infrastructure",
            kind="market_infrastructure_snapshot",
            adapter="ibkr_contract",
            excerpt="IBKR exact contract snapshot.",
        )
        context["profile_conn"].commit()
        _stored_evidence(context)

        detail = context["service"].get_case_audit(context["case_id"])
        assert {row["source_family"] for row in detail["evidence"]} == {
            "regulator",
            "market_infrastructure",
            "manual",
        }
        assert "canonical-only" not in json.dumps(detail)
        assert context["service"].list_cases()["cases"][0][
            "evidence_count"
        ] == 3
        raw = context["service"].get_case(context["case_id"])
        assert raw["evidence_count"] == 4
        assert any(
            row["source_family"] == "listing_authority"
            and "canonical-only" in row["excerpt"]
            for row in raw["evidence"]
        )
    finally:
        context["profile_conn"].close()


def test_settings_counts_compose_both_stores_without_returning_cases_or_writing(tmp_path, monkeypatch):
    context = _build_context(tmp_path)
    try:
        client = _client(context, monkeypatch)
        before = (
            hashlib.sha256(context["market_path"].read_bytes()).hexdigest(),
            hashlib.sha256(context["profile_path"].read_bytes()).hexdigest(),
        )
        response = client.get("/security-lifecycle/case-counts")
        assert response.status_code == 200
        assert response.json() == {"count": 1, "data_integrity": {"source_missing_count": 0}}
        after = (
            hashlib.sha256(context["market_path"].read_bytes()).hexdigest(),
            hashlib.sha256(context["profile_path"].read_bytes()).hexdigest(),
        )
        assert after == before

        from src.security_lifecycle import (
            LifecycleObservation,
            ObservationKind,
            SecurityLifecycleStore,
        )

        market = sqlite3.connect(context["market_path"])
        market_store = SecurityLifecycleStore(market)
        for index in range(1000):
            market_store.upsert_observation(
                LifecycleObservation(
                    ticker=f"Z{index:04d}",
                    cik=f"{index:010d}",
                    issuer_name=f"Newer issuer {index}",
                    filing_date="2026-08-05",
                    source="bulk_fixture",
                    source_ref=f"bulk-{index:04d}",
                    filing_form="8-K",
                    filing_items=("3.01",),
                    evidence_url=f"https://example.com/filing/{index}",
                    description="Newer listing observation.",
                    observed_at=_AT,
                    kinds=(ObservationKind("listing_status_review", None),),
                )
            )
        market.close()
        counts = client.get("/security-lifecycle/case-counts").json()
        assert counts == {"count": 1001, "data_integrity": {"source_missing_count": 0}}
        original = context["service"].get_case(context["case_id"])
        assert original["source_presence"] == "present"
        assert original["observation"]["source_ref"] == _SOURCE_REF
    finally:
        context["profile_conn"].close()


def test_old_integer_event_and_relationship_routes_are_absent():
    from src.api.app import create_app

    paths = {route.path for route in iter_app_routes(create_app())}
    assert "/market-data/security-lifecycle" not in paths
    assert "/market-data/security-lifecycle/events/{event_id}" not in paths
    assert "/market-data/security-lifecycle/relationships/{relationship_id}" not in paths


def test_route_failure_is_typed_and_never_falls_back_to_one_store(tmp_path, monkeypatch):
    from src.api import dependencies
    from src.api.routes import security_lifecycle as routes
    from src.security_lifecycle_investigation import LifecycleStoreUnavailable

    class BrokenService:
        def list_cases(self, **_filters):
            raise LifecycleStoreUnavailable("profile")

    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[dependencies.get_security_lifecycle_read_service] = (
        BrokenService
    )
    response = TestClient(app).get("/security-lifecycle/case-counts")
    assert response.status_code == 503
    assert response.json()["detail"] == {
        "code": "security_lifecycle_profile_store_unavailable",
        "store": "profile",
    }

    from src.security_lifecycle_schema import create_market_schema

    market_path = tmp_path / "market.db"
    market = sqlite3.connect(market_path)
    create_market_schema(market)
    market.close()
    missing_profile = tmp_path / "missing-profile.db"
    monkeypatch.setenv("ARKSCOPE_MARKET_DB", str(market_path))
    monkeypatch.setenv("ARKSCOPE_PROFILE_DB", str(missing_profile))
    real_app = FastAPI()
    real_app.include_router(routes.router)
    unavailable = TestClient(real_app).get("/security-lifecycle/case-counts")
    assert unavailable.status_code == 503
    assert unavailable.json()["detail"]["code"] == (
        "security_lifecycle_profile_store_unavailable"
    )
    assert not missing_profile.exists()

    manual_root = tmp_path / "manual-store-outage"
    manual_root.mkdir()
    context = _build_context(manual_root)
    try:
        context["market_path"].unlink()
        manual = _client(context, monkeypatch).get("/security-lifecycle/case-counts")
        assert manual.status_code == 503
        assert manual.json()["detail"] == {
            "code": "security_lifecycle_market_store_unavailable",
            "store": "market",
        }
    finally:
        context["profile_conn"].close()


def test_settings_counts_report_invalid_stored_data_without_disclosing_it(tmp_path, monkeypatch):
    context = _build_context(tmp_path)
    try:
        def bad_shape(*, limit):
            raise ValueError("synthetic private detail")

        monkeypatch.setattr(context["service"], "list_cases", bad_shape)
        response = _client(context, monkeypatch).get("/security-lifecycle/case-counts")
        assert response.status_code == 422
        assert response.json() == {"detail": {"code": "lifecycle_case_counts_invalid"}}
    finally:
        context["profile_conn"].close()


@pytest.mark.parametrize("bad", [None, {}, {"count": False, "data_integrity": {"source_missing_count": 0}},
                                  {"count": 4, "data_integrity": {"source_missing_count": -1}}])
def test_settings_counts_never_return_malformed_or_invented_totals(tmp_path, monkeypatch, bad):
    context = _build_context(tmp_path)
    try:
        monkeypatch.setattr(context["service"], "list_cases", lambda *, limit: bad)
        response = _client(context, monkeypatch).get("/security-lifecycle/case-counts")
        assert response.status_code == 422
        assert response.json() == {"detail": {"code": "lifecycle_case_counts_invalid"}}
    finally:
        context["profile_conn"].close()


def test_source_missing_case_detail_remains_queryable(tmp_path, monkeypatch):
    context = _build_context(tmp_path, with_observation=False)
    try:
        service = context["service"]
        case = service.get_case(context["case_id"])
        assert case["source_presence"] == "source_missing"
        assert case["observation"] is None
        counts = _client(context, monkeypatch).get("/security-lifecycle/case-counts")
        assert counts.status_code == 200
        assert counts.json() == {"count": 0, "data_integrity": {"source_missing_count": 1}}
        missing = service.list_cases(source_presence="source_missing")
        assert [row["case_id"] for row in missing["cases"]] == [context["case_id"]]
    finally:
        context["profile_conn"].close()
