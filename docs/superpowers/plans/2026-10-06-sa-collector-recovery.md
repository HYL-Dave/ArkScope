# SA Collector Recovery Implementation Plan

> Portfolio case identifiers are fictional. Historical counts and operational timestamps are unchanged. Do not use example identifiers to select live records.

> **For agentic workers:** Use superpowers:executing-plans for the implementation and superpowers:verification-before-completion before handoff.

**Goal:** Prevent a rejected comment-repair result from blocking every SA operation, while retaining ownership whenever browser cleanup or persistence cannot be proved.

**Architecture:** Keep the existing native collector, task/token authority, atomic comment store and protocol. Normalize timestamp comparisons to milliseconds, reconcile uncertain persistence against the task-bound record, and expose durable recovery-required state through the existing App status and health views. No new database tables or automatic operator recovery.

**Tech Stack:** Python/SQLite, Firefox extension JavaScript, React/TypeScript.

**Spec:** User-approved incident requirements in the 2026-10-06 conversation; existing [background repair design](../specs/2026-10-03-sa-comment-background-repair-design.md).

## Constraints

- Base `d53019f5`; independent branch; Opus review before merge/deployment.
- No push, direct production database edits, settings changes, error clearing, restart or extension reload by the implementer. Collection triggers require separate approval; only the incident-news recovery below has subsequently been approved, after routine recovery checks.
- User disables automatic repair (interval 0) and explicitly recovers stopped capture. Confirm recovery using read-only receipts.
- A transport-shaped error response is not a native rejection. A generic failure after a possible commit is not proof that nothing was stored.
- Keep login, challenge, rate-limit, stale-token, target-revision and tab-cleanup protections.
- Use the shared Python environment with offline test isolation. Test suites run sequentially, not concurrently in one tree.
- Layer 2 and IBKR Slice B remain on hold. The approved gap recovery does not authorize enabling comment repair or changing its schedule.

## Review Focus

- Real native microseconds passing through production JS evidence assembly, for both save and failure paths.
- Lost reply after a committed complete/partial/failed result: read back, do not overwrite it or claim unknown forever.
- Readback before a delayed write: failure closure must atomically fence a late write; a read alone is not sufficient proof.
- Explicit rejection with confirmed tab closure versus cleanup failure; only the latter still needs operator recovery.
- Recovery visibility after extension restart and in another App view; no token or browser identity in public status.

## Task 1: Native identity and attempt reconciliation

Files: `src/sa/comment_repair.py`, `src/sa_native_host.py`, comment repair native/extension tests.

- [x] Add a failing Python -> actual JS `captureCommentRepair` -> Python test using `.225359`, covering save, partial and record-failure.
- [x] Retain authenticated task/token/target checks; compare any retained start-time check at millisecond precision, not exact microseconds.
- [x] Add a task-bound readback action returning a validated durable attempt. Preserve already-saved complete/partial/failed evidence. Atomically close an unresolved running attempt when recording failure so a late save cannot replace it.
- [x] Test stale authority/target rejection, real persisted counts, lost replies, unreadable stores, and late-save fencing.

## Task 2: Safe extension finalization and durable recovery signal

Files: `extensions/sa_alpha_picks/background.js`, `acquisition_client.js`, `extension_run_protocol.js`, `src/sa/company_collector.py`, `src/sa/extension_run_protocol.py`, acquisition/comment tests.

- [x] Add failing tests for explicit save/failure rejection, unknown transport with readback, unknown readback, and unconfirmed cleanup.
- [x] Known rejection records the actual error and finishes the task after cleanup, even if failure recording is also explicitly rejected. Never attach unpersisted evidence to a finish request.
- [x] Unknown persistence reads back before attempting atomic failure closure. Still-unknown storage or tab cleanup retains ownership and records recovery-required state.
- [x] Add authenticated `require_recovery`, stored inside the active task payload, not a schema migration. Existing read-only public status returns `recovery_required`, `recovery_since`, `recovery_reason` without authority secrets.
- [x] Emit `collector_recovery_required` for stopped work, including deferred subsequent jobs; ordinary active work remains ordinary waiting.
- [x] Audit body/financial/shared retention paths and fix any equivalent explicit-rejection confusion without weakening navigation ambiguity protection.

## Task 3: App visibility and incident evidence

Files: SA extension health service, existing App acquisition notice/health display/API types/translations and focused tests.

- [x] Existing `/sa/acquisition-status` and `/sa/extension-health` project recovery-required and start time; keep `/healthz` a cheap liveness probe.
- [x] App notice, Settings and SA diagnostics show stopped/recovery-required distinctly from temporary waiting or active capture, with local start time.
- [x] Read-only incident snapshots stay outside Git. Quantify observable gaps and document quick/deep/manual coverage limitations; do not invent a missing-article count from absent local data. Post-recovery acceptance receipts remain tracked below.

## Verification / Handoff

- [x] Baseline: 36 focused native/extension/status tests passed on `d53019f5`.
- [x] New regression tests fail before fixes and pass after; mutate exact timestamp equality and rejection handling to prove the guards.
- [x] Full backend (segmented), frontend, extension/browser and type checks; record exact failures/skips, no hidden baseline flakes.
- [x] Prepare the candidate on `fix/sa-collector-recovery-20261006`, with diff, evidence, remaining live recovery observations and coordinated deployment instructions. Do not merge; Opus review is pending.
- [ ] Post-deployment acceptance remains pending: one repair window, six hourly rounds, collector released after each attempt, and at least one full traversal of 9500136/9500140/9500143.

## Implementation Evidence

- Native RED: three actual Python/JS round trips rejected at the timestamp check;
  four additional readback/outcome tests failed before the new contract. GREEN:
  all 24 native repair tests passed in the shared environment.
- Extension RED: eight settlement scenarios failed before outcome reconciliation.
- Recovery/cleanup RED: five failures reproduced absent native recovery metadata,
  generic protocol reasons, retained ownership after confirmed tab disappearance,
  and removal of a registry entry despite failed cleanup.
- App/health RED: three backend and twelve frontend failures; GREEN: 26 backend
  and 159 frontend tests. Ticker detail additionally reproduced a false
  `Collector configured` label; all 18 tests passed after recovery precedence.
- Decision: an explicit validation rejection is distinct from a generic storage
  error, which can occur after commit. Only the former proves this write did not
  happen; readback and atomic attempt closure handle unknown outcomes.
- Decision: recovery markers may be asserted using the same browser's durable
  request/ledger/generation identity after runtime loss. This only marks the
  matching active task, never releases it, and never uses elapsed time as proof.
- Independent whole-branch review reproduced six regressions: financial route
  rejection before admission, both startup hooks, stale popup reconciliation,
  real protocol-to-health projection, and comment-repair preflight classification.
  All six passed after fixes. Read-only collector errors retain their existing
  response contract; only admission validation supplies definite rejection proof.
- A stale reconciliation must still match the current request/ledger/generation
  and have no running task before marking recovery. Startup/reload reconciles
  even when the popup is closed and schedules are disabled.
- Five older manual-capture fixtures bypassed tab cleanup; they now fake the
  browser removal, retaining production cleanup and finalization logic.
- A full SA run initially had 3,030 passes and one real-browser recovery failure;
  its isolated rerun passed. The original response code was not captured, so its
  precise cause is not claimed. Assertions now retain the response for diagnosis.
- Independently reproduced a queued recovery request being rejected as a clock
  regression after another writer committed. Read the clock after acquiring the
  write transaction; actual clock regression still fails. The failing deterministic
  test passed after the fix; 69 focused authority/browser tests passed together.
- A second asynchronous regression proved that writing a recovery marker back
  into browser storage could replace a newer admission. Recovery metadata now
  lives only on the authenticated native task; the local pending identity is not
  rewritten by marking recovery. All 21 focused review/settlement tests passed.
- Desktop/mobile browser checks cover both languages and the real shell CSS.
  The two narrow-layout tests failed before wrapping the recovery notice and all
  four passed afterward; screenshots were visually checked at 390 and 1440 pixels.
- Private mutation probes: exact microsecond equality produces three assertion
  failures; treating explicit rejection as unknown produces two assertion failures.
  Both exit within one second of pytest execution, not by the 60-second outer cap.
- Final SA segment: 3,033 passed, including native, extension, real-browser and
  responsive App recovery checks. The first non-SA segment has 5,081 passes and
  10 skips; its two failures were the offline launcher's blanket provider-CLI
  prohibition blocking existing no-auth Codex initialization/schema tests.
  Both passed under a private, narrowly scoped launcher that checks the bundled
  executable, exact command, empty private authentication/config directories and
  closed environment. No provider login or inference was performed, and neither
  product code nor test assertions were changed for this rerun.
- The second non-SA segment passed 7,377 tests with one skip. Full test collection
  was compared by node ID against the three segment XML reports plus the two
  no-auth reruns: exactly 15,504 collected/executed, 15,493 passes, 11 skips, no
  missing or extra tests and no unresolved failures.
- Final frontend run: 135 files, 2,276 tests passed. Type checking caught an
  invalid diagnostic status in a new test fixture (`not_recorded`); corrected it
  to the existing `absent` status, without widening the API type. Both typecheck
  and the full frontend suite passed afterward. Production frontend build and
  the private Firefox artifact build passed. Vite retained its large-chunk
  advisory; no unrelated bundling changes were made.
- Repository hygiene (`--all-tracked` and `--history-ref HEAD`) and whitespace
  checks passed. Test XML/JSON, mutation evidence and the private Firefox build
  are retained outside Git under the operator's maintenance directory. The
  production checkout remains at `d53019f5`; no deployment or push was performed.

## Other Retention Paths

- Body/financial content rejection already becomes ordinary failure followed by
  cleanup. No equivalent comment-save latch was found there.
- Shared admission: preserve the pending identity for a lost native reply;
  otherwise a committed admission cannot be reconciled after restart.
- Navigation: only a native pre-navigation rejection with explicit
  `navigation_started: false` can finish normally. Replayed navigation, authority
  mismatch and missing replies still retain ownership.
- Financial cleanup: an exact matching missing-tab response removes ownership;
  another tab's error or a generic browser failure does not.
- Cleanup registry: retain entries whose tab removal could not be confirmed.
- Receipt validation after capture still needs recovery when uncertain. A failed
  `finish_task` response is not proof that content was never stored.

## Gap Assessment (Read-only, October 6)

- The last healthy news receipt before the incident finished October 4 at
  16:03:43 UTC; Alpha Picks finished at 16:07:54 UTC. At October 6 14:57 UTC,
  the original comment-repair task was still active and automatic repair still
  had its default 900-second interval. Recovery had not been confirmed.
- The user saved the automatic repair interval as 0, verified read-only at
  October 6 15:21 UTC. Explicit collector recovery and subsequent successful
  receipts were still pending at that checkpoint.
- At 15:32 UTC the original collector reservation was released; automatic repair
  remained disabled. The first recovered routine news run, job 34125, completed
  at 15:38:58 UTC in 185.346 seconds and released the collector. This is operational
  recovery evidence, not proof that the historical news gap was filled.
- A second routine news run, job 34127, completed October 6 at 16:04:26 UTC in
  206.796 seconds. At 16:05 UTC the collector was idle and automatic repair was
  still 0. The two-news recovery check is satisfied; the Alpha Picks recovery
  receipt is still pending, so the approved historical recovery has not started.
- Routine news catch-up is bounded to 24 hours. An outage longer than 46 hours
  therefore cannot be declared covered merely because a new quick run succeeds.
- The existing read-only incident preview was frozen privately before a new
  routine success could advance the anchor. It covers October 4 16:03:43 through
  October 6 15:09:46 UTC. It reports `discovery_only`, zero already-known missing
  bodies, and an **unknown** missing-metadata count, not zero missing articles.
- After operator approval, use that existing incident-recovery workflow, with
  its retained immutable preview: up to 168 hours, 60 list scrolls / 600 seconds,
  then at most 80 detail attempts per pass. Require `reached_interval_start`
  and inspect any unresolved interval before claiming the gap is filled. No
  recovery is triggered automatically by the implementation.
- The user subsequently approved this retained interval after routine recovery
  is verified. Existing workflow/API writes are authorized for that bounded job;
  direct database edits, settings changes and `Repair Next` remain prohibited.
  Firefox must execute the recovery through its existing collector queue, not a
  separate scraper. Merely creating a repair record is not successful execution.
- Routine recovery checks subsequently passed: news jobs 34125/34127/34128
  succeeded, followed by Alpha Picks job 34129 on October 6 at 16:32:01 UTC
  (67.809 seconds). Collector ownership was released afterward, with automatic
  comment repair still disabled. The approved fixed-interval job 34130 was then
  created through the existing App API. The operator was asked to click the
  existing Firefox `Resume recovery` button; creation is not proof of execution.
- Routine receipts confirm all five news phases, but do not contain an explicit
  per-run covered interval. Retain this limitation when checking the newer tail.
  The existing scraper interprets timezone-free page labels using browser-local
  time; the source label's timezone has not been independently established in
  this incident. Do not silently correct timestamps, widen the approved interval
  or equate a successful receipt with proven absolute-time completeness.
- Alpha Picks quick sync refreshes the current/closed lists and the currently
  visible recent article metadata; it cannot prove historical list coverage or
  complete reply traversal. Compare the oldest discovered article with the
  incident start, then propose existing Full/Backfill or specific article capture
  only if needed. Large comments remain the durable background backlog, not a
  failed routine sync. No exact missed-item count can be inferred locally.

## Follow-up UX

The user could not infer the distinction between the two recovery actions.
`Recover stopped capture` releases ownership of a task the operator has confirmed
stopped; it does not catch up data. `Recover missed news` performs bounded discovery
and article recovery for an explicit interval. Keep the distinction and the last
successful receipt visible in a later focused popup cleanup; no popup rename or
new recovery mechanism is included in this emergency patch.

## Deployment Boundary

After Opus and operator approval, arrange a single coordinated cutover. Wait for
active collection to end, back up the profile/capture/collector databases using
read-only WAL-safe backups and preserve extension storage outside the repository.
The operator disables the extension and closes acquisition tabs and the App.
Only after old processes exit may the candidate be fast-forwarded, built and
restarted; the operator reloads the existing extension without removing it.
Do not leave an old backend spawning native/worker code from the new checkout.

No schema migration is introduced here. Recovery metadata is part of the
existing active-task payload. Keep automatic comment repair at 0 until health,
protocol and idle ownership are verified; the operator restores 900 only for the
agreed live repair acceptance. Rollback, state restoration, forced retries and
manual state clearing are never automatic responses to an acceptance failure.
