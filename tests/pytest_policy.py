"""Explicit, reversible test layers. Paths are relative to tests/, never globs."""

from __future__ import annotations

from pathlib import Path

import pytest


TEST_ROOT = Path(__file__).resolve().parent
REASONS = {
    "trial": "tools/dev trial harness or prototype combination",
    "browser": "real-browser acceptance or layout combination",
    "scale": "scale/pressure workload with repeated durable I/O",
    "workflow": "full scripted review scenario/channel matrix",
}

# Whole-file entries are reserved for single-purpose suites. Mixed modules below
# use function entries so new product regressions remain in the default layer.
EXTENDED_FILES = {
    "test_sa_article_review_completion_drafts.py": "trial",
    "test_sa_article_review_completion_seed_compatibility.py": "trial",
    "test_sa_article_review_completion_seed_diagnostics.py": "trial",
    "test_sa_article_review_completion_seed_modes.py": "trial",
    "test_sa_article_review_completion_seed_route_guard.py": "trial",
    "test_sa_article_review_completion_seeds.py": "trial",
    "test_sa_article_review_completion_trial.py": "trial",
    "test_sa_article_review_diagnostic_storage.py": "trial",
    "test_sa_article_review_event_draft.py": "trial",
    "test_sa_article_review_partial_chain.py": "trial",
    "test_sa_article_review_partial_diagnostics.py": "trial",
    "test_sa_article_review_partial_trial.py": "trial",
    "test_sa_article_review_synthetic_events.py": "trial",
    "test_sa_article_review_trial_account_release.py": "trial",
    "test_sa_article_review_trial_accounts.py": "trial",
    "test_sa_article_review_trial_diagnostics.py": "trial",
    "test_sa_article_review_trial_draft.py": "trial",
    "test_sa_article_review_trial_evidence_reuse.py": "trial",
    "test_sa_article_review_trial_failure_policy.py": "trial",
    "test_sa_article_review_trial_first_answers.py": "trial",
    "test_sa_article_review_trial_guards.py": "trial",
    "test_sa_article_review_trial_minimal_probe.py": "trial",
    "test_sa_article_review_trial_parallel.py": "trial",
    "test_sa_article_review_trial_parity.py": "trial",
    "test_sa_article_review_trial_pixel_flow.py": "trial",
    "test_sa_article_review_trial_pixel_v2.py": "trial",
    "test_sa_article_review_trial_pixel_v3.py": "trial",
    "test_sa_article_review_trial_pixel_v5.py": "trial",
    "test_sa_article_review_trial_probe.py": "trial",
    "test_sa_article_review_trial_probe_flow.py": "trial",
    "test_sa_article_review_trial_real.py": "trial",
    "test_sa_article_review_trial_real_budget.py": "trial",
    "test_sa_article_review_trial_real_draft.py": "trial",
    "test_sa_article_review_trial_real_image_cap.py": "trial",
    "test_sa_article_review_trial_real_inputs.py": "trial",
    "test_sa_article_review_trial_real_selected.py": "trial",
    "test_sa_article_review_trial_real_source_plans.py": "trial",
    "test_sa_article_review_trial_refresh.py": "trial",
    "test_sa_article_review_trial_scheduling.py": "trial",
    "test_sa_article_review_trial_stages.py": "trial",
    "test_sa_article_review_trial_uncapped_budget.py": "trial",

    "test_chatgpt_official_settings_browser.py": "browser",
    "test_ibkr_news_settings_browser.py": "browser",
    "test_ibkr_watchdog_settings_browser.py": "browser",
    "test_provider_documentation_browser.py": "browser",
    "test_sa_acquisition_browser.py": "browser",
    "test_sa_alpha_readiness_browser.py": "browser",
    "test_sa_article_review_browser.py": "browser",
    "test_sa_article_settings_browser.py": "browser",
    "test_sa_body_repair_browser.py": "browser",
    "test_sa_body_repair_popup_layout.py": "browser",
    "test_sa_financial_settings_browser.py": "browser",
    "test_sa_midfill_upgrade_browser.py": "browser",
    "test_sa_news_publication_browser.py": "browser",
    "test_sa_news_source_timezone_browser.py": "browser",
    "test_sa_recovery_browser.py": "browser",
    "test_settings_health_maintenance_browser.py": "browser",
    "test_settings_hmr_browser.py": "browser",

    # 100 articles, 200 stages, 600 synthetic calls, recovery scans and backup.
    "test_sa_article_review_full_batch_scale.py": "scale",
}

EXTENDED_FUNCTIONS = {
    "test_sa_article_link_conversion.py": {
        "test_command_has_no_default_database_or_write_option": "trial",
        "test_command_returns_blocked_plan_without_modifying_input": "trial",
    },
    "test_sa_article_review_anthropic_delivery.py": {
        "test_ledger_and_matrix_keep_typed_delivery": "trial",
    },
    "test_sa_article_review_channel_continuation.py": {
        "test_anthropic_complete_dossier_text_keeps_seed_feedback_eligibility": "trial",
    },
    "test_sa_article_review_compact.py": {
        # Retain canonical validation, size, scope and role guards by default.
        "test_legal_answers_round_trip": "trial",
        "test_grouping_may_reorder_but_preserves_every_legal_relation": "trial",
    },
    "test_sa_article_review_completion_models.py": {
        "test_trial_matrix_is_twelve_exact_pairs": "trial",
        "test_explicit_new_four_synthetic_scope_is_exact": "trial",
    },
    "test_sa_article_review_diagnostic_review.py": {
        "test_private_capture_budget_covers_wire_duplicates_canonical_and_stream": "trial",
    },
    "test_sa_article_review_semantics.py": {
        "test_fixed_probe_fixture_tracks_reading_version_without_changing_schema": "trial",
    },
    "test_sa_article_review_stream_persistence.py": {
        "test_trial_formal_validation_failure_retains_notes": "trial",
    },
    "test_sa_article_review_trial_entry.py": {
        # Default-deny, resolver selection and consumed-permission guards stay default.
        "test_closed_grant_is_permanent_even_with_unused_calls": "trial",
        "test_attempt_is_persistent_and_cannot_be_reissued": "trial",
        "test_failed_stage_keeps_reservation_and_blocks_stage_b": "trial",
        "test_synthetic_success_does_not_release_real_phase": "trial",
        "test_scope_hashes_checked_before_dispatch": "trial",
        "test_restart_after_crash_closes_instead_of_resetting_attempt": "trial",
        "test_concurrent_session_is_rejected": "trial",
        "test_expiry_is_terminal": "trial",
        "test_grant_cannot_be_loaded_into_new_ledger": "trial",
        "test_issuance_requires_typed_phase_and_dialogue_reference": "trial",
        "test_all_eight_exact_pairings_ignore_task_overrides_and_active_account": "trial",
        "test_unapproved_model_effort_channel_never_get_a_grant": "trial",
        "test_account_revision_is_rechecked_before_sdk_dispatch": "trial",
        "test_code_change_closes_grant_before_transport": "trial",
        "test_budget_pause_preserves_grant_and_requires_audited_top_up": "trial",
        "test_cancellation_keeps_attempt_and_unknown_usage": "trial",
        "test_response_over_reservation_interrupts_without_evidence": "trial",
        "test_concurrent_close_cannot_be_overwritten_during_entry": "trial",
        "test_concurrent_close_cannot_be_overwritten_by_budget_pause": "trial",
        "test_validation_uses_same_frozen_inputs_as_builder": "trial",
        "test_same_runner_cannot_dispatch_concurrently_during_preflight": "trial",
        "test_three_consecutive_transport_failures_stop_only_that_row_before_fourth_call": "trial",
    },
    "test_sa_article_review_unbounded_text.py": {
        "test_new_versions_and_prompt_request_bounds_remove_old_limits": "trial",
    },

    "test_sa_article_body_references.py": {
        "test_real_browser_preserves_selected_image_without_extra_requests_or_dom_changes": "browser",
    },
    "test_sa_comment_acceptance.py": {
        "test_installed_firefox_acceptance_panel_and_driver": "browser",
    },
    "test_sa_comment_capture.py": {
        "test_profile_mention_and_folded_replies_use_real_scroll_completion": "browser",
        "test_real_browsers_preserve_expansion_and_detect_document_replacement": "browser",
    },
    "test_sa_comment_dispatch_timing.py": {
        "test_real_browser_context_origins_fit_the_measured_round_trip": "browser",
    },
    "test_sa_comment_recency.py": {
        "test_loaded_reply_height_does_not_consume_viewport_per_settle_budget": "browser",
        "test_materialized_reply_traversal_preserves_intermediate_intersection_observers": "browser",
    },
    "test_sa_comment_repair_popup.py": {
        "test_compact_comment_receipt_layout_and_manual_command_offline": "browser",
    },
    "test_sa_comment_time_js.py": {
        "test_real_browser_normalizer_uses_same_vectors": "browser",
        "test_browser_to_native_store_replay_preserves_legacy_identity": "browser",
    },

    "test_sa_article_review_archive_cost.py": {
        "test_image_request_thousand_fragments_and_large_batch_are_bounded": "scale",
    },
    "test_sa_article_review_execution_scale.py": {
        "test_changes_keep_one_head_and_small_linear_deltas": "scale",
        "test_many_operator_commands_remain_idempotent_without_growing_head": "scale",
    },
    "test_sa_article_review_parallel_journals.py": {
        "test_twelve_streams_include_sealing_and_verified_cleanup": "scale",
    },
    "test_sa_review_acceptance.py": {
        "test_electron_saves_route_checks_capability_and_runs_batch": "browser",
        "test_private_browser_reaches_its_registered_native_host": "browser",
    },
    "test_sa_article_review_workflow.py": {
        # All other owner, incident, restore and authority regressions stay default.
        "test_full_review_contract_across_normal_fake_pairings": "workflow",
        "test_claude_prepared_only_scripted_workflow_not_runtime_admission": "workflow",
    },
}


def extended_category(relative_path: str, function_name: str) -> str | None:
    return EXTENDED_FUNCTIONS.get(relative_path, {}).get(function_name) or EXTENDED_FILES.get(relative_path)


def pytest_addoption(parser):
    parser.getgroup("arkscope").addoption(
        "--run-extended", action="store_true", default=False,
        help="Run extended offline tests too; existing consent and prerequisite gates still apply.",
    )


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "extended(reason): maintained optional-by-default layer; required before master merge",
    )


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config, items):
    # Run before pytest's -m selection; never deselect or mutate parameter sets.
    run_extended = config.getoption("--run-extended")
    for item in items:
        try:
            relative_path = item.path.resolve().relative_to(TEST_ROOT).as_posix()
        except ValueError:
            category = None
        else:
            # originalname preserves the function identity even for parameter IDs
            # containing brackets. Module imports/fixtures do not classify a test.
            category = extended_category(relative_path, getattr(item, "originalname", None) or item.name)
        if category is not None:
            item.add_marker(pytest.mark.extended(reason=REASONS[category]))
        marker = item.get_closest_marker("extended")
        if marker is not None and not run_extended:
            reason = marker.kwargs.get("reason", "explicitly marked extended test")
            item.add_marker(pytest.mark.skip(reason=f"extended: {reason}; run with --run-extended"))
