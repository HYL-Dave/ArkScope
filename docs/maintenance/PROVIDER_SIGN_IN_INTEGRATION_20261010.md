# Provider SDK and Official Sign In Integration

Status: integration backend/frontend regression complete, with the exceptions
below. Not deployed. Opus must confirm the integration before the operator
agrees to a coordinated maintenance window. Production remains `acd2e502`.

## Integration Difference

Branch: `integrate/provider-sign-in-20261010`. Tested runtime/test tree:
`bfcfca2301ce2baa449372a5f6e6f3e6c991774e`.

- Base `c89c6906` already includes SDK admission `a69d35ac`.
- Merged official sign-in `8d09304a` as `2f5c7eeb`, without text conflicts.
  Checked the three automatic merges: `requirements.txt` retains all new SDK
  pins and adds PyJWT; `src/model_capabilities.py` retains model retirement and
  official usage-error classification; `tests/test_model_task_test.py` retains
  Luna fixtures and the official error cases. Neither route-count assertion
  needed manual resolution. Both retain 242 and the exact sign-out route.
- Merged startup backlog `286da97b` as `3c42b7b5`, without conflicts. Its original
  document content is retained.
- Integration found two official probe success fixtures advertising retired
  mini while the shared probe default is Luna. Commit `bfcfca23` changes only
  `tests/test_chatgpt_official_transport.py`: six insertions, two deletions.
  Both success catalogs use Luna and assert the actual request model. Discovery
  and historical identifiers remain unchanged. Red: two failures. Green:
  official transport plus Haiku admission, 92 passed.
- Fresh independent integration review identified those fixtures and no other
  integration-specific issue. Frontend/official-auth implementation remains identical
  to the approved sign-in input; SDK/model runtimes retain their approved input.
  No additional SA, extension, Gateway, selector or tracing behavior changed.

## Regression Evidence

Complete backend used the shared Python environment and `tests/offline_runner.py`
with formal DB access and external networking denied, real browser gates enabled.
All 542 Python test files appear exactly once in an immutable manifest of 30
sequential groups. No test suites ran concurrently.

| Group | Passed | Failed | Skipped |
| --- | ---: | ---: | ---: |
| Before SA, 305 files | 7,605 | 2 | 11 |
| SA, 110 files | 3,156 | 2 | 0 |
| After SA, 127 files | 5,051 | 0 | 0 |
| Total | 15,812 | 4 | 11 |

There were zero collection/setup errors. This is **not** an all-green backend
result. The failures are:

1. `test_installed_codex_accepts_closed_config_and_isolated_initialize_without_auth`
   and `test_installed_codex_schema_accepts_consumed_requests_and_synthetic_responses`:
   the offline runner rejects provider CLI launch with `PermissionError`.
   Protection was not bypassed; these two gates were not rerun live.
2. `test_installed_browsers_share_durable_acquisition`: Chromium did not start
   the extension service worker within 30 seconds.
3. `test_mounted_gap_save_rejection_and_retry_preserve_schedule_and_first_fill`:
   one empty AAPL record appeared during the timer-driven fixture. This matches
   the previously reported timer-race shape; it is not a new product fix.

Both SA failures passed together in a separate isolated rerun, 2/2 in 60.30s.
The affected tests, fixture, extension and SA source compare equal to production.
The original failures remain in the full-suite totals. No screenshot failure
occurred in this complete run. Official account layouts at English 1440px and
Traditional Chinese 390px were checked with synthetic accounts, not real login.

Two earlier large launchers received SIGTERM without complete JUnit receipts;
another was deliberately interrupted before the fixture correction. None is
included in the counts. The SIGTERM sender is unknown. All 30 final smaller
groups completed normally; this does not establish or fix the interruption cause.

Frontend: all 137 files and 2,318 tests passed in 239.62s; typecheck exited 0
in 27.65s; production build exited 0 in 34.33s. The existing large-bundle advisory
remains. One Vitest worker, file parallelism disabled; no repository test
configuration or deadlines changed. Repository hygiene `--all-tracked` and
`--history-ref HEAD` both exited 0; staged whitespace check also exited 0.

The first frontend run had 990 passes and 1,328 failures. Its copied dependency
tree retained `node_modules/node_modules` as an absolute link to the production
dependency tree. ESM react-i18next loaded one React while local react-dom loaded
another; 1,325 failures were null hook dispatchers. A minimal server-rendered
useTranslation probe reproduced the failure. Removing only that copied nested
link made the same probe pass, followed by the complete green frontend run
above. The original dependency tree was untouched; no install, version change,
application change or test relaxation was needed. The failed run is retained.

Private evidence root, not committed or uploaded:
`<maintenance-root>/provider-sign-in-integration-20261010`.
Use `segmented-verification/manifest.json`, each group's `results.xml` and
`summary.json`, `sa-failure-rerun/results.xml`, `probe-fixture-red/results.xml`,
`probe-fixture-green/results.xml`, `frontend-verification/` (initial failure)
and `frontend-verification-isolated/` (final green test/typecheck/build).

## Deployment Boundary

All 28 requirement pins match installed distributions; nothing was installed or
downgraded. No push, production merge, DB/token/settings write, real login,
provider inference, extension reload or Gateway action occurred in this batch.

After Opus confirmation, obtain the operator's maintenance time. Wait for IBKR
and SA tasks to finish, preserve the enabled extension, back up approved state,
stop the old App/backend, fast-forward master, rebuild and ask the operator to
reopen. Merge and restart belong to the same maintenance window. Do not leave
an old parent launching subprocesses from a newly merged tree.

Live Claude execution, legacy ChatGPT account/model reads, attended official
login, capability probes and official-grant quota experiments each retain their
consent boundaries. Offline success proves no live entitlement. No numeric
official quota or Web-search entitlement is inferred from catalog visibility.

## Separate Model Selector Follow Up

The operator confirmed **UI-only** model preferences on October 10: shorten
menus to selected models, without a new execution allowlist. Preserve existing
routes and historical records; a configured route remains visible even if it is
not in the preferred display set. Existing capability, retirement and credential
admission rules continue unchanged. Implement in a separate reviewed small batch.
Agents SDK tracing policy is also unchanged and remains a separate decision.

SA full-day acceptance is independent; see `SA_REPAIR_INTERIM_20261010.md`.
