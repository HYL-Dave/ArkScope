# Portfolio Article Comment Implementation Receipt

> Portfolio case identifiers are fictional. Historical counts and operational timestamps are unchanged. Do not use example identifiers to select live records.

Status: isolated implementation; no merge, deployment, production reads/writes,
external browser/model/image requests or setting changes. Cleanup stays paused.
Approved product base: `0d7abbc3`; corrected plan: `20b20810`.

## Task 1: Shared Eligibility

- RED: 23 new behavioral failures, 35 passes in scope tests. Initial combined
  run also caught a legacy-schema fixture's index dependency; fixed only that
  fixture before the behavioral RED run.
- GREEN: 146 passes across acquisition scope, extension identity/card shapes
  and body recovery. New worktree reused local jsdom; no dependency changes.
- Six in-memory mutations killed: bypass archive (2 failures), bypass identity
  conflict (3), recap-only types (5), unsupported types admitted (2), day-31
  expiry removed (4), authoritative stock association ignored (4).
- No mutation edits were written to product files. Tests cover first/repeat
  scans across New York DST midnight, stricter global age, unavailable authority,
  provider identity, accepted/canonical stock links and legacy missing type.
- This commit only establishes scope; routine/capture/history enforcement is
  not complete and must not be deployed independently.

## Task 2: Routine Selection

- RED: 21 portfolio selection/priority/isolation failures. Additional malformed
  evidence checks: 4 failures and 1 pass before uncertainty reporting was added.
- GREEN: 166 passes across acquisition scope integration, backfill backend and
  background routine tests.
- Eight mutations killed: fresh-list-only (26), body prerequisite (26), positive
  provider count prerequisite (26), recovery-default priority (10), zero
  checkpoint treated as absent (2), failed policy loses priority (7), reversed
  retry ordering (3), omitted recent work handed to history (3).
- One first-success slot within four quick navigations; never-attempted first,
  oldest retries next, missing retry time last. Success with zero rows leaves
  priority. Uncertain evidence is counted, not normalized into an empty scan.
- Body/enrichment overlap is deferred visibly rather than preventing first
  comment observation. Retained portfolio work is rediscovered without durable
  history flags; existing stock behavior and history revisions are unchanged.

## Task 3: Capture, Write And History Boundaries

- RED: 27 new capture/owner failures before implementation. Additional RED
  cases exposed direct history-structure promotion, two false-completion
  receipts, three tracking/title/unavailable-authority races, a parked-slot
  priority defect and three failures before usable capture. Two initial edge
  fixtures used the wrong time-evidence kind/navigation counter; those were
  corrected separately, not counted as product defects.
- Native constructs write authority from a fresh decision; browser evidence is
  only a precondition, never a supplied authorization. The owner checks relevant
  title/date/type/URL/provider/link evidence and reconstructs this article's
  tracking boundary inside the writer transaction without loading article bodies.
  Comment-count/observation churn does not invalidate that authority.
- Quick/full/backfill parents all use bounded recent traversal for this class.
  Day-31 expiry drops late results and releases page/collector ownership through
  a normal exclusion receipt. Body persistence remains independent.
- Partial recent work neither creates history debt nor changes old repair
  revisions, parked/miss state or complete-history structure. Planner, manual
  repair, claim, handoff, writer and direct structure recording enforce this.
- Quick partial/budget exhaustion is visible, not false completion or history
  backlog. Navigation/readiness/capture failures persist an unusable recent
  receipt with unknown provider count: no fabricated successful zero. Natural
  retries rotate while first-success eligibility remains. No second failure
  write follows a native-save failure or cancellation.
- Independent static review found tracking reauthorization, parked-slot and
  interrupted-navigation receipt defects. Each reproduced in isolated tests
  before correction. Reporting still
  counts parked first-success debt, but it cannot consume the reserved slot.

### Task 3 Mutations

All mutations operate on in-memory module/Node source, never product files.

| Removed or broken guard | Failing tests |
| --- | ---: |
| Writer precondition gate | 7 |
| Browser proof equality | 2 |
| Owner recent-only policy | 1 |
| Preserve historical pending flag | 5 |
| Direct structure history barrier | 1 |
| Repair planner recent exclusion | 1 |
| Manual/repair target recent exclusion | 1 |
| Exact day-31 cutoff | 1 |
| JS forced quick/recent mode | 4 |
| JS expiry after traversal | 1 |
| JS proof transport | 1 |
| Quick partial progress visibility | 1 |
| No portfolio history handoff | 1 |
| Fresh tracking-boundary comparison | 1 |
| Title in source fingerprint | 1 |
| Parked reservation exclusion | 1 |
| Failed-navigation attempt persistence | 3 |
| Claim transaction recent exclusion | 1 |
| Cancellation check before failed-attempt write | 1 |

The title mutation initially survived because the changed title also removed its
candidate identity; the independent tracking guard caught that change. A revised
same-identity title fixture isolates the source guard and kills the mutation.
One initial mutation selector matched no code and was corrected before rerun;
an injector error is not a killed mutation.

## Final Verification

- Combined affected regression: **1,152 passed in 145.46 seconds** (27 files,
  including hygiene and three isolated Chromium popup viewports). An earlier
  run had 741 passes and three missing-browser-cache launch failures; pointing
  Playwright at the existing local installation resolved them, with no download.
- The final one-line cancellation guard and its RED regression were added after
  that combined run. Its three affected capture/background/reconciliation files
  then passed **96 tests in 6.42 seconds**.
- All **19 Task 3 mutations** were rerun against the final product source, one
  at a time. Every mutation caused an assertion failure. Unmutated restoration:
  **59 passed in 5.01 seconds**. Task 1/2 results remain recorded separately.
- The 27-file run used `tests/offline_runner.py` with private `/tmp` databases,
  `ARKSCOPE_FORMAL_DATA` pointing at the forbidden production data root and
  `PLAYWRIGHT_BROWSERS_PATH=~/.cache/ms-playwright`. Browser cases load
  local fixtures and abort HTTP(S); no installed user browser profile is used.
- This is affected regression, not a claim of a new complete backend/frontend
  release run. No schema/Settings/frontend product change was made.

Combined selection (pass these paths to `tests/offline_runner.py -q`):

```text
tests/test_sa_portfolio_comment_capture.py
tests/test_sa_comment_background_routine.py
tests/test_sa_comment_structure_store.py
tests/test_sa_comment_structure_ambiguity.py
tests/test_sa_comment_thread_structure.py
tests/test_sa_comment_exclusion_receipts.py
tests/test_sa_extension_run_protocol.py
tests/test_sa_comment_protocol_reliability.py
tests/test_sa_extension_reconciliation_flow.py
tests/test_sa_comment_repair_protocol.py
tests/test_sa_comment_repair_settlement.py
tests/test_sa_comment_refresh_extension.py
tests/test_sa_comment_acquisition_scope.py
tests/test_sa_comment_backfill_backend.py
tests/test_sa_comment_age_archive.py
tests/test_sa_comment_repair_native.py
tests/test_sa_comment_repair_store.py
tests/test_sa_article_acquisition_scope.py
tests/test_sa_article_body_recovery.py
tests/test_sa_extension_article_identity.py
tests/test_sa_comment_repair_scheduler.py
tests/test_sa_comment_repair_backoff.py
tests/test_sa_comment_repair_extension.py
tests/test_sa_comment_repair_popup.py
tests/test_sa_body_repair_extension.py
tests/test_repository_hygiene.py
tests/test_suite_hygiene.py
```

## Release Boundary

- Final candidate requires Opus review; no rollout or natural-scan acceptance is
  claimed. No schema, Settings, permissions, LLM transport or scheduling change.
- Source facts for 9500147/9500145/9500144 remain Opus's supplied observations,
  not a new production read. Recheck in an authorized deployment preview;
  9500144 needs a first successful natural scan by October 30.
- Real SA navigation/layout, collector occupancy and natural first-scan receipts
  still require deployment approval and observation. Offline/local fixtures do
  not establish those results. Existing cold evidence/maintenance tools and the
  three pre-existing git-crypt data-source changes remain untouched.

## October 19 Review Follow-Up

- Opus accepted runtime `584892bf`: its independent 27-file run reported
  **1,153 passed**. Its deleted private-copy comparison reported 54 changed
  portfolio decisions (5 eligible, 49 expired), zero stock/body changes and
  writer authority agreement. These are supplied review results, not a new
  production read in this follow-up.
- Added four direct-DAL cases: comments-only and body-plus-comments at New
  York day 30 23:59:59 and day 31 00:00:00. Obtain real server authorization on
  day 30, change only the frozen clock, bypass native save handlers and call
  the real owner through each DAL method. Late writes return
  `sa_portfolio_article_window_expired`, zero new comments and no fetched,
  attempted, policy, checkpoint, repair or rebuilt-structure evidence. Body
  retention remains independent; both day-30 positive controls are usable.
- RED mutation: remove only the writer's `window is not None and not
  window["allowed"]` rejection in memory. **2 failed, 2 passed, 38 deselected**;
  both late paths incorrectly became usable. Restored/unmodified source:
  **42 passed in 4.51 seconds**. No product file was mutated. An initial test
  clock patched the backend module instead of `sa_capture_store.now_ts`, causing
  two positive-control timestamp failures; that fixture wiring was corrected
  before the recorded RED/GREEN, not counted as a product defect.
- Final 27-file affected regression on this test addition:
  **1,157 passed in 147.87 seconds**. Same offline runner, forbidden production
  root and local Chromium fixture configuration as above. No full-backend or
  frontend release rerun is claimed for this test/document-only follow-up.
- [Deployment draft](maintenance/SA_PORTFOLIO_COMMENT_DEPLOYMENT.md) prepared,
  not executed. Its exact backup helper passed two synthetic rehearsals:
  committed WAL content survives in the backup, logical rows/schema and private
  permissions match, repeat backup cannot overwrite, and an FK violation stops
  before creating a destination. With SQLite backup and hygiene regressions:
  **164 passed in 9.43 seconds**. No real backup or live API/process check ran.
  Final staged follow-up check, including all 42 capture tests, backup rehearsals
  and hygiene: **206 passed in 13.88 seconds**.
- Firefox build succeeded into `/tmp/arkscope-portfolio-release-20261019/firefox`,
  not the production build directory. Runtime remains byte-identical to
  `584892bf`. Loaded Firefox hashes and real navigation remain deployment gates.

| Prepared artifact | SHA-256 |
| --- | --- |
| Generated `background.js` | `4515f4ac177886d01f21ccd86a18418ca3b99ef0938a10848b3719933ab8af2a` |
| Generated `extension_run_protocol.js` | `a18e66eb0d813ff783534cc1cd8f620fdcb48c21222da62b6ed7a0669c716e61` |
| Source `src/sa_native_host.py` | `823e6caeaee34cc05ce56a49395200948b04f0fb8ac9bebc3ecf0ccb5b5e546e` |

The package explicitly distinguishes actual reservation order from the target
deadline: 9500144 is not a hard-coded first slot. Earlier never-attempted rows
can precede it. Record natural reservation/rotation and require first successful
capture by October 30; do not modify settings or fabricate an immediate target
reservation. Re-evaluate the five IDs at deployment time, including 9500141's
October 19 and 9500142's October 26 New York midnight expiries. Any live
operation, merge, restart or rollback requires a separately approved window.
