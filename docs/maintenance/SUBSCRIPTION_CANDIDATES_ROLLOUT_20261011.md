# Subscription Candidate Rollout

> Portfolio case identifiers are fictional. Historical counts and operational timestamps are unchanged. Do not use example identifiers to select live records.

Status: `0ad42ab3` deployed and initialize-only catalog acceptance passed on
October 11, 2026. This does not establish model inference entitlement, official
ChatGPT harness acceptance, or subsequent scheduled collection success.

## Cutover

Opus approved `4f682ab4` plus the two-test follow-up `0ad42ab3`; the operator
closed the App and then reopened it during the agreed maintenance window.

- Confirmed old backend/parent exited, SA collector idle with no unfinished
  tasks, IBKR lock free, and a clean formal worktree at `a23147c5`.
- Backed up `profile_state.db` using the SQLite backup API from a read-only
  transaction; integrity check passed. The backup includes discovery cache,
  settings, routes and credential metadata. Four token-store records and the
  previous frontend bundle were backed up privately outside the repo.
- Fast-forwarded master to `0ad42ab3` at 10:28:46 Taipei. TypeScript and Vite
  build passed; both hygiene modes exited 0. The existing chunk-size warning
  remains. No package installation, extension reload or Gateway action.
- Related backend/browser regression through `tests/offline_runner.py`:
  **965 passed in 46.89s**. This is the same expanded related selection from
  [the review](SUBSCRIPTION_CANDIDATES_REVIEW_20261011.md), not a whole-backend
  rerun. Formal database access and external provider calls were blocked.

## Live Acceptance

The new backend started at 10:33:46 Taipei. Health returned HTTP 200; settings,
routes, credential metadata, all discovery tables and schedule controls matched
the pre-cutover baseline before the explicit discovery request.

One normal Claude subscription model-discovery request completed in **2.266s**.
It only initialized the admitted SDK, without a prompt, inference, login, token
refresh, API key, active-credential change or route mutation. It returned four
IDs and persisted them with `cache_state=sdk_candidate`:

- `claude-sonnet-5-5`
- `claude-fable-5-1`
- `claude-opus-5-5`
- `claude-haiku-5-5`

The live task-catalog response admits Haiku 5.5 in all four task selectors,
with SDK-candidate status, unknown account visibility and adaptive thinking on
by default. The reviewed frontend renders that status as unverified. Fable's
separate subscription-admission guard remains closed. Pure policy checks
confirm Haiku still requires account discovery for API-key modes; no paid call
or credential switch was needed for those checks.

After initialization, settings, routes, credential metadata, lifecycle epochs,
token store and all OpenAI discovery rows still matched the backup. The owned
catalog child was gone and the SA collector was idle, without a pause reason.
The candidate-cache update was made by the ordinary API/store owner, not SQL.

## Remaining Work

- Routine SA/IBKR jobs had not run again at the observation checkpoint; both
  IBKR schedules remain enabled. Observe natural execution, not forced work.
- SA DOM structure capture and the 9500126/9500129 pilot remain next. This
  release contains no structural migration, full backfill or changed scanning.
- Official SIWC harness admission is separate. The operator authorized at most
  30 live inference sessions total across models, including failures/cancels;
  **zero have run under that authorization**. Offline admission comes first.

Private backup and sanitized evidence:
`<maintenance-root>/subscription-candidates-20261011/cutover-0ad42ab3/`.
No credential values or captured article/comment text are copied into this repo.
