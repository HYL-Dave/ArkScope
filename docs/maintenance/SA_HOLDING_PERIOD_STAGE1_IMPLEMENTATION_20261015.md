# SA Holding-Period Stage 1 Candidate

> Portfolio case identifiers are fictional. Historical counts and operational timestamps are unchanged. Do not use example identifiers to select live records.

Scope: approved plan `06915ec9`, review corrections and the user-approved
trim/activation changes after `584a4949`.
Worktree: `<worktree>`.
Branch: `feat/sa-holding-period-stage1-20261015`.
Production base remains `9dcb59a629135ac36f5cf73faa80b41b731d6b02`;
this receipt is not a deployment or live-data acceptance claim.

## Current Review And Preparation

Opus accepted `f9a8ebcf` runtime and operator blocks after independent private-copy
comparison and rehearsal. The only requested follow-up is three operator guard
tests plus this receipt/runbook update. Runtime and every executable runbook
block remain unchanged; review of the added tests is still required before a
separately authorized maintenance window.

### October 17 Independent Acceptance

Reviewer-supplied results, not fresh formal-data access or browser execution in
this follow-up. Opus's private production-data copy was observed at
`2026-10-17T06:27:49Z` and deleted after verification:

- 457 related tests passed. The frozen decision hash also passed independently
  on b0e8dd7d. All 1,115 private-copy decisions on b0e8dd7d/f9a8ebcf were
  byte-identical; no focus or evidence-rule change was introduced by caching.
- Final-candidate Firefox gap closed: five files, **32/32 passed**, including
  all 12 locally blocked Snap cases. Supplied log SHA-256:
  `8db56c6ff5bec4d5131ceb4aa1cb755e71d418e9622618c312a0f0f9c2232d91`.
  This is independent reviewer evidence; the local failures remain recorded.
- Real-copy plan median **6.90 -> 3.84 seconds**, about 1.8x; Opus's Markdown
  parse count 798 -> 424. Do not substitute the synthetic 3.17x ratio for this.
- Incremental maintenance about **4.2 seconds** (prepare 4.17s, write near 0s),
  reducing extra collector-lock occupancy from about 7.6s. This is below the
  other collector writers' 5s timeout, but leaves little margin and grows with
  article count. It is not a guarantee against future lock contention.
- Batch owner **15.2 -> 8.2 seconds**, `applied=211 / corrected=9 / conflicts=1`,
  pending review 49. New strong-evidence articles attach automatically.
- The refreshed 9/62/140/1 inventory matches the October 17 03:49Z private
  manifest row by row. Its source hash changed after intervening collection;
  keep that manifest for prereview, but regenerate and approve fresh evidence
  after stopping collection in Window B. No old hash becomes a current approval.
- Exact runbook launcher on the real copy: `migrate-rehearse` 7.1s, preserving
  old rows at v12; `preview` 6.6s; `rehearse` 23s with 211/9/1, protected tables
  unchanged and integrity/FK checks passing; `verify` 2.6s. Fresh preview/replay
  writes zero and does not reset `enabled_at`. Estimated live-wrapper writer
  lock is about 16s while App is stopped; this is not online incremental timing.

### Guard-Test Follow-up

At that checkpoint only the now-retired period deployment tests and narrative
documentation changed. Private synthetic evidence:
`<maintenance-root>/sa-period-stage1-review6-20261017-1944/`.

The original ten tests pass. Removing each of the three guards in memory also
left all ten passing, independently reproducing the review gaps. Added tests:

1. Insert a comment after the v11 backup; migration must reject before changing
   schema. The live version stays 11, its logical contents and backup stay intact.
2. Use a valid approved backup but a manifest from a different backup that
   matches live. Reject without writing, independently of the live/source fence.
3. After successful apply, change old user link 117 and call only the standalone
   verifier on a new read-only connection. It must detect the old-row mismatch;
   do not call apply again and accidentally test its source fence instead.

Expanded file: **13 passed**. All **3/3 targeted mutations caught**, each with
exactly one intended failure and twelve passes: schema unexpectedly 12, absent
backup/manifest rejection, absent old-row rejection. No syntax/setup failure
counts as a kill. Mutations only replace the in-memory test operator; the
tracked document/runtime are never mutated. Reports `before-mutations.json`
and `after-mutations.json`; latter SHA-256:
`5d040bb639531b569542e20287768850ac6390ea3b2be3919d8f2e4f9153937a`.
The redundant live-manifest recheck remains unchanged, without an extra test.
Only affected tests are rerun as requested; no new full-suite total is claimed.
Final restored run: **13 passed in 2.19 seconds**, `final-restored.xml`.
All seven executable fences remain byte-identical to f9a8ebcf; block syntax,
all-tracked hygiene and range diff checks pass. No full-suite/browser/production
run was started in this follow-up.

### Prior b0e8dd7d Acceptance

Opus approved `b0e8dd7d` (433 related tests, 10 behavioral mutants caught;
two surviving guards independently classified as redundant). Its October 17
private-copy batch wrote 211 links/evidence updates, including 9 corrections,
retained one user conflict, then inserted zero on the first incremental pass.
Pending review dropped to 49. The refreshed private manifest's rows/before-images
match October 16; 44 rows add `title_symbol` evidence. Current manifest file
hashes are in the deployment draft, verified without opening a database here.

### Plan-Local Optimization And Operator Rehearsal

Optimization commit `f2214350` makes only transient article-analysis reuse:
one whole-body Markdown parse per article per plan, cached rationale and
near-entry text, role-specific substantive results. Public uncached helpers
retain their behavior. No cross-plan cache, new schema, evidence rule, source
hash or transaction-boundary change. Opus's subsequent acceptance is above.

Private evidence:
`<maintenance-root>/sa-period-stage1-review5-20261017-1944/`.

- RED: whole-body parse test observed 3 calls instead of 1; 72 baseline tests
  passed. The pre-change decision SHA was captured from b0e8dd7d and is stable.
- Restored precommit gate: **303 passed in 24.11 seconds** (9 files), including
  helper equivalence, changed-content/new-plan, role separation, writer fences,
  bounded readers, operator rehearsal and hygiene. This is not a full suite.
- **6/6 new cache mutations caught**, and **20/20 previous behavioral guards
  caught again**, all restored. New mutation report SHA:
  `4ab6073fec84f13d627e14b73a648b098f2c4aae8f9a927d970237b54a399fa2`;
  previous-guard rerun SHA:
  `44fc8ffc8500ca25b164168899a4a7f882f667615aea08f5f7541cfec8922e40`.
- Synthetic comparison against immutable b0e8dd7d: 423 articles, **790,860
  decision bytes identical**, SHA
  `94f710a045bdc5c0b92f43c1b956fdfa5ec460c72cc83ddedb5ca97528255b64`.
  Three samples each: median **8.633833 -> 2.724151 seconds** (3.17x).
  Whole-body tokenizations for 415 synthetic long articles: 2,075 -> 415;
  all parser calls including quality/paragraph helpers: 26,993 -> 10,383.
  No claim that paragraph helpers never parse or that real collector latency
  improved by this ratio. Opus's later real-copy measurements are above.
- Exact runbook owner block exercised on synthetic disposable copies:
  additive v11->v12 migration, fresh manifest, complete before/after verification,
  approved batch and activation, rollback on activation/unexpected protected
  write, wrong approval/backup/drift/decision/manifest rejection, zero-write fresh
  replay, and preview/rehearse/verify launcher actions. Ten tests in the restored
  gate; no production paths or actual user approvals exercised.
- Operator compatibility failure (Python 3.10 has no `hashlib.file_digest`)
  was caught and fixed with streaming SHA. The first benchmark instrumentation
  missed a parser instance spy; that measurement was rejected and rerun with
  explicit instance/class instrumentation. Failed receipts remain retained.
- Six shell/Python/JavaScript blocks syntax-check; SQL acceptance queries were
  not executed. WAL backup export, real App stopping/restart, Firefox reload and
  natural pair validation still require the authorized maintenance windows.

### Final Frozen Regression

Frozen runtime, tests and executable operator blocks:
`586eaf56f061087e1127b7f4db087bfb3c6df0ee` (includes optimization `f2214350`).
All stages ran sequentially; the tree stayed clean and HEAD unchanged throughout.
The f9a8ebcf receipt commit changed narrative only. The current guard-test
follow-up adds the three tests reported above without changing runtime or fenced
operator code. Historical totals below are not added to these results.

| Gate | Actual result |
| --- | --- |
| Non-browser backend, 563 files in nine disjoint chunks | 16,801 passed, 11 skipped, 2 existing offline CLI guard failures; 1,794.22 seconds |
| All 24 local-browser files | 508 passed, 12 Snap geckodriver startup failures/errors, 0 skipped; 427.87 seconds |
| Combined backend inventory, 587 files / 17,334 cases | 17,309 passed, 11 skipped, 14 failures/errors classified below |
| Frontend | 2,358/2,358 passed; 143.57 seconds |
| Typecheck / i18n literal checks / frontend build | All passed |
| Private Firefox bundle / all-tracked hygiene | Both passed |

Backend tests used `tests/offline_runner.py`; the browser and frontend stages
ran in fresh loopback-only network namespaces with no external routes. Only
temporary fixture browser profiles and local pages were used. The whole driver
returned nonzero because it preserves failures, not because tests were skipped
or their expected status rewritten. There were no new functional failures.

The two CLI failures stop at `PermissionError: offline verification rejected
provider CLI` in `test_codex_app_server_runtime.py`:
- `test_installed_codex_accepts_closed_config_and_isolated_initialize_without_auth`
- `test_installed_codex_schema_accepts_consumed_requests_and_synthetic_responses`

Every browser failure stops at `Service /snap/bin/geckodriver unexpectedly
exited. Status code was: 1`, before the affected Firefox scenario runs:
`test_sa_acquisition_browser.py` (1), `test_sa_alpha_readiness_browser.py` (5),
`test_sa_body_repair_browser.py` (2), `test_sa_comment_acceptance.py` (1),
`test_sa_midfill_upgrade_browser.py` (3). These are the same installed-Firefox
environment gap as before. Opus subsequently closed this final-candidate gap
with 32/32 on five files, as recorded above; its earlier 584a4949 result is
separate historical evidence. Do not rewrite local failures as local passes,
relax the network restriction or substitute the user's logged-in browser.

Receipts are in the private evidence directory above: `full/` contains the
inventory, nine backend XML/log pairs, 24 browser XML/log pairs, network proofs,
frontend JSON/log and step results. `verification-summary.json` SHA-256:
`fc58df1baa1d0646fab3a7418466b71a25e4203ff2d4940b790f6b000dfbaeeb`.
The three sequential stages took 2,397.31 seconds (about 40 minutes), excluding
earlier mutations, benchmark and preparation. No live acceptance was attempted.
After narrative-only receipt edits, all seven runbook fences compare byte-for-byte
with 586eaf56. The cache/operator tests passed again: 24/24 in 2.75 seconds
(`final-metadata-gate.xml`, a subset rerun, not additional coverage). Block syntax,
all-tracked hygiene and `git diff --check` also pass.

### Earlier Stage 1 Review

Opus approved runtime/test commit
`596e6a8753d927f63af2a57b349577e96e755cdf`. Its supplied private-copy results:
100 periods, 49 Current, 47 Current focuses, no uncertainties; Scheduled QXAR
0% and rename convergence pass; 792 related tests and 7/7 mutants caught.
QXAH and QXAN lack entry analysis. These are reviewer-supplied observations,
not a new production query by this worktree.

The supplied full preview identifies ten body-only focuses, with three misfocus
cases reported by Opus: QXAG `9500128` instead of trim analysis `9500118`, QXAL
`9500106` (another security's exit), and QXAU `9500113` (another security's
earnings). Stage 1 does not use focus for acquisition. Before Stage 3 uses it
for scheduling/recovery, provide an explicit user update-rejection or focus
override path and test these three cases. No blanket body-only rejection or new
company-name heuristic is authorized by this limitation.

The [current priority map](../design/PROJECT_PRIORITY_MAP.md) records the accepted
outcome of the two windows. The one-time deployment draft is retired; do not
repeat it. Ongoing incremental maintenance is owned by
`src/sa/holding_link_maintenance.py`; `tests/test_sa_period_link_write_fence.py`
covers the current write boundary.

## Trim And Activation Candidate

- User-only acceptance supports admitted update/trim events, same-lineage/anchor
  replacement of obsolete exit links, `update_trim` evidence and no-write replay.
  Native accept and popup support it; popup labels Trim and disables Reject.
  Arbitrary update rejection/focus override is still a Stage 3 prerequisite.
- One strong-evidence incremental owner handles automatic entry/exit/update
  inserts. The user explicitly included old entry/exit reconciliation in this
  fence: it now returns candidates/enrichment without writing; manual accept
  rejects auto source for all roles. Manual user choices are not gated by B.
- The batch owner creates `sa_holding_link_maintenance` activation state inside
  its approved transaction. The v12 table is empty at migration. Before B,
  even strong new articles cannot produce automatic writes.
- Each newly admitted pair, including unchanged membership, commits admission
  before maintenance. Replay is a no-op. A query-only snapshot computes one
  full plan; a short writer transaction checks activation and the full source
  evidence hash before insertions. Drift is explicitly deferred until the next
  natural pair; no full plan is computed under the write lock.
- Strong evidence is a single exact provider ticker, or an SA body-symbol link
  plus title symbol; title alone never establishes an update. Existing
  period/date/substantive gates remain. Body-only, role/evidence changes and
  user conflicts/rejections stay pending. Multi-security related mentions are
  excluded from actionable review counts. Late 1-3-day entries reuse the old
  evaluator's explicit provider and entry phrases, retaining the entry anchor.
  Inserted rows have `period_incremental_v1`. Entry inserts retain the existing
  canonical/body projection behavior through the shared owner helper.
- Failure rolls back all incremental link/projection changes, retains pair
  admission and records a bounded reason. Reader/API exposes status, last
  changed link/review-state maintenance time and pending distinct-article counts by reason,
  with at most three sample IDs. No-change plans perform zero writes; observation
  times do not invalidate semantic snapshots. The 8,000-byte cap remains.
- No live browser/formal DB/external calls, setting changes, merge/deploy/push,
  Gateway operations or cleanup. The current frozen full-suite result is above;
  the historical full-suite receipt below describes 596e6a87.

### October 17 Review Corrections

Starting candidate: `e197c8166a40c2f9f6a9f07319947f8f6d1637d5`.
Opus supplied 415 passing related tests and a private-copy full B/popup
simulation (212 applied, 9 corrections, 1 conflict; first increment zero).
QXAB candidate 9500121, superseding 117, replay and integrity/FK checks passed
there. Those are reviewer evidence, not a formal-store connection in this run.

All five requested items are addressed, including the optional late-entry
regression. The redundant user-trim reason check is retained as requested.
The title-only negative tests are restored; ANY 9500122 is exercised with the
reported title shape and synthetic prose. IDs 9500119/9500112 use synthetic
late 1/3-day entry shapes, not a claim of replaying their private bodies.

Evidence directory:
`<maintenance-root>/sa-period-stage1-review4-20261017-1944/`.

- Classification RED: 9 failures; restored GREEN 87/87.
- Writer/fence RED: 6 failures; expanded GREEN 153/153. Competing real WAL
  writers run during the query-only plan. Article, rejection and membership
  changes defer stale plans; activation removal blocks writes; planning/insert
  failures do not undo admission. Outer writer transactions are refused.
- Final affected regression: **1,292 passed, 34 files, 125.35 seconds**, no
  failures/skips; `regression.xml`, `regression.log`, `regression-selection.json`.
  Includes migrations, actual coordinator, native/popup flow, API/agent
  contracts, bounded readers, synthetic WAL rehearsal and repository hygiene.
- **20/20 mutations caught and restored**, preceded by a clean baseline.
  Includes title-only acceptance, weak incremental evidence, mention noise,
  same-anchor different-role collision, near-entry conditions, activation,
  snapshot/source fence, late writer lock release, a second locked plan,
  diagnostic deferral, canonical entry projection, replay/no-change and
  postinsert pending stability. Report SHA-256:
  `c932e504dc7277b22bf8e1e6444407534e8c4709d48efad1659f0674b57338db`.
- Final synthetic sizing: 450 articles, 50 periods/100 tranches, 900 insertions;
  single read plan 0.150069s, writer 0.100821s, whole owner 0.262674s. Replay
  performs zero writes; integrity/FK checks pass. These short synthetic bodies
  cannot establish production-size latency. The separate collector task/ledger
  fence remains held; Opus should measure total owner time as well as the
  capture writer on its next private-copy run.
- No frontend/extension runtime changes. Full backend, frontend and live
  browser suites were not rerun this round; the requested affected regression
  and mutants above are the current evidence, not the older full-suite totals.
- Final owner/admission/hygiene gate: **236 passed in 23.11 seconds**,
  `final-gate.xml` (a subset rerun, not added to the 1,292 total). Four runbook
  Bash/JavaScript/Python blocks pass syntax-only checks; SQL was not executed.
  All-tracked hygiene and `git diff --check` pass.

Stop for Opus: independently check final decisions/focus, refresh the complete
write manifest, remeasure private-copy planning/writer/owner time, and review
the final diff. Do not reuse 9+62+140 or 212 as approval of a new manifest.
No merge/deployment/production write/setting change/push/Gateway/cleanup.

### Previous e197c816 Verification

Evidence directory:
`<maintenance-root>/sa-period-stage1-review3-20261016-1944/`.

- RED: trim 7 failures; maintenance 14 failures, including actual legacy entry
  auto-write before activation; canonical entry projection 1 failure.
- Restored affected regression: **1,274 passed**, 33 files, 120.93 seconds,
  `review3-final.xml`. Includes owner migration, pair coordinator, synthetic
  WAL rehearsal, queue/native/popup, period/API/agent contracts and hygiene.
- Mutations: **19/19 caught and restored**, with an independently passing
  39-test baseline in `mutations-final/baseline.log`. Coverage: activation,
  strong evidence, role changes, user conflicts/rejection, evidence-only writes,
  partial rollback, replay/no-change pair invocation, admission isolation,
  atomic activation, sample bound, timestamp fingerprint exclusion, canonical
  entry projection, legacy auto bypass, cross-lineage/anchor replacement,
  trim evidence and same-article role replacement.
- Final mutation report SHA-256:
  `e0e9669bc6f31b3c944686ca210e63583bc6f8174fe0dea7acfcb4a5e644856a`.
- Frontend: **2,358/2,358 passed**, no skips, 143.34 seconds. Typecheck, i18n,
  production build, private Firefox bundle and all-tracked hygiene all exit 0.
  Sequential loopback-only namespace; no installed extension reload or App
  restart. `frontend-build-results.json` and `frontend-tests.json` retain counts.
- Deployment draft: four Bash/Python/JavaScript blocks syntax-checked only;
  its SQL block was not executed. Exact live operator-block rehearsal remains
  a separately authorized gate.
- Earlier broad run: 1,272 passed/2 failed. That candidate changed the title-only
  expectation and corrected a new duplicate-key fixture. The October 17 review
  found title-only acceptance unsafe; this revision restores the negative test.
  Initial trim-related mutation
  failures were contaminated by that fixture; only `mutations-final` is proof.
  All earlier receipts are retained. No production code was relaxed to make
  that fixture pass.

Full backend was not rerun for that revision; its scope was the requested affected
regression plus mutations. No private-copy classification or real SA claim is
made from these synthetic fixtures. The fresh full preview remains Opus's gate.

## Final Frozen-Code Verification

October 16, on runtime/test commit `596e6a87`, sequential execution. Private
receipts and logs:
`<maintenance-root>/sa-period-stage1-predeploy-20261016-596e6a87/`.

| Gate | Actual result |
| --- | --- |
| Backend, eight disjoint nonbrowser chunks / 558 files | 16,715 passed, 11 skipped, 2 known offline CLI guard failures; 1,792.26 seconds |
| All 24 initially deferred browser-capable files | 508 passed, 12 Snap geckodriver startup failures/errors, 0 skipped; 428.14 seconds |
| Combined backend inventory / 582 files | 17,223 passed, 11 skipped, 14 unsuccessful out of 17,248 cases |
| Frontend full suite | 2,358/2,358 passed, no skips; 143.12 seconds |
| Frontend typecheck, i18n literal scan, production build | All exit 0 |
| Firefox extension build into private evidence directory | Exit 0; not installed/reloaded |
| Repository hygiene | All-tracked check passes; staged/doc syntax checks recorded with this documentation commit |

`full-backend-inventory.json`, `full-backend-results.json`,
`browser-suite-results.json`, `backend-final-summary.json`, `frontend-tests.json`
and `frontend-build-results.json` retain the actual selections and outcomes.
No failed result was changed into a skip or removed from the totals. The smoke
case is repeated in its full file and is **not** counted twice.

The two backend failures are unchanged installed-Codex tests in
`test_codex_app_server_runtime.py`, rejected by the offline provider guard:
`test_installed_codex_accepts_closed_config_and_isolated_initialize_without_auth`
and `test_installed_codex_schema_accepts_consumed_requests_and_synthetic_responses`.
That guard was not relaxed.

The user explicitly authorized local isolated browsers. Every browser-file run
used a new loopback-only network namespace, disposable profiles, fixture pages
or mocked API responses, and the offline runner's private state/formal-DB guard.
The initial smoke stopped before launch because the private XDG cache lacked
Playwright executables. Pointing `PLAYWRIGHT_BROWSERS_PATH` at the existing
installed binaries produced a passing smoke; both records remain. No download,
live browser connection, logged-in profile, SA request or production App call
was used. The frontend/build sequence also ran in a loopback-only namespace.

All 12 browser failures stopped before feature assertions with
`Service /snap/bin/geckodriver unexpectedly exited. Status code was: 1`:

| File | Affected cases |
| --- | ---: |
| `test_sa_acquisition_browser.py` | 1 |
| `test_sa_alpha_readiness_browser.py` | 5 Firefox cases |
| `test_sa_body_repair_browser.py` | 2 Firefox cases |
| `test_sa_comment_acceptance.py` | 1 installed Firefox case |
| `test_sa_midfill_upgrade_browser.py` | 3 Firefox cases |

The installed Snap launcher independently reports
`cannot fstatat() in canonical tools directory: Permission denied` in this
namespace. Its direct packaged geckodriver requires `GLIBC_2.39`, unavailable in
the host runtime. Do not relax isolation to hide that prerequisite. These
installed-extension cases were independently rerun by Opus on a clean 584a4949
archive outside the Snap-incompatible namespace: 5 files, 32/32 passed including
all 12 blocked cases. Supplied log SHA-256:
`2fe8074fdbaa25068fba282a9fc196c0682c3f03402015b3703e60f3a2501d81`.
This is reviewer evidence; the local failed results remain in their receipts.
Playwright's Chromium
and Firefox five-timezone source-clock tests both passed, as did the Chromium
extension cases that ran. Synthetic success is not real SA acceptance.

The two original manifest hashes and three later full-preview/focus file hashes
match. The deployment draft includes their private paths and checksums. All
exported shared decisions agree row by row: 9 corrections, 62 new links, 140
same-role target evidence sets and manual conflict 117. The full preview and
focus export agree on all 100 periods, 92 focuses, 49 Current and 47 Current
focuses; body-only count is ten. This is artifact verification, not another
formal-store query or independent article-content classification.

The later preview's source hash is `f7c9d8a6779a32ab611f70166d8636465428ad3b1e276de92173bb46c36dcaaf`.
The source hash covers entire article rows, so a comment scan can invalidate it
without changing decisions. The latest export omits stored before-images; their
unchanged values and Opus's reported 09:36 article update cannot be rechecked
from these files. Stop collection before the final preview; approve the actual
decision diff, then retain the owner's exact hash and full-tuple apply guards.
Hash-scope changes are deferred. Private artifact-only receipt:
`<maintenance-root>/sa-period-stage1-preview-review-20261016-1944/artifact-review.json`.
The current follow-up does not relabel that frozen runtime's full regression.

The deployment draft is deliberately not an executable authorization: review
the current trim/activation candidate, prepare/rehearse exact owner operator
blocks and refresh the private inventory before a maintenance window.

Reproduce sequentially from the isolated worktree using the retained ignored
drivers (never run two suites against the same `pytest-temp` directory):

```bash
umask 077
export ARKSCOPE_FORMAL_DATA="${ARKSCOPE_REPO_ROOT:?set ARKSCOPE_REPO_ROOT}"/data
export ARKSCOPE_VERIFICATION_WORK
ARKSCOPE_VERIFICATION_WORK="$(mktemp -d "${ARKSCOPE_MAINTENANCE_ROOT:?set ARKSCOPE_MAINTENANCE_ROOT}"/sa-period-stage1-rerun-XXXXXXXX)" || exit 1
export PLAYWRIGHT_BROWSERS_PATH="$HOME"/.cache/ms-playwright
export ARKSCOPE_HOST_NETNS="$(readlink /proc/self/ns/net)"
export PY="$HOME"/.virtualenvs/llm_app/bin/python
"$PY" -B .superpowers/sdd/2026-10-15-sa-holding-period-stage1/full_backend.py
unshare --user --map-current-user --keep-caps --net "$PY" -B \
  .superpowers/sdd/2026-10-15-sa-holding-period-stage1/browser_backend.py
unshare --user --map-current-user --keep-caps --net "$PY" -B \
  .superpowers/sdd/2026-10-15-sa-holding-period-stage1/frontend_verification.py
```

The commands use a new private directory rather than overwriting these receipts.
The browser driver needs that directory's backend inventory. Inspect each exit
status before starting the next command; the two known guard failures currently
make the backend command exit 1, and the Snap failures do so for the browser run.

## Commits and Behavior

| Commit | Scope |
|---|---|
| `5961782282fd3ae8c184ab25c90433415326c926` | Approved rename convergence and missing guard tests |
| `9479a77a66f7e80fed78f221a313a3f5e9749410` | Period article roles, six auto trim corrections, manual conflict and deterministic focus |
| `5afca896d1a19a6c1a6df9aba3cf977ef5bd573a` | Bounded, snapshot-stable period/article readers |
| `37a822e4` | DAL/API, both agent tool adapters, both subscription allowlists, shared subagents and News labels |
| Receipt commit (Task 6) | Read-only inventory, synthetic WAL-safe rehearsal, final reader guards and regression evidence |

An approved identity link re-resolves existing holdings as well as new rows.
Unambiguous same-security/same-entry-date references retain the original
period ID and economic tranche ID, merge lineage references and emit
`identity_reference`, not entry. Unapproved, date-conflicting or many-to-one
references remain uncertain without blocking unrelated securities. The terminal
Current guard lives in the reducer, not duplicated in the store.

Article roles use admitted periods, provider symbols/actual Markdown symbol
links, dated events and narrative evidence. Exact title symbols corroborate
those sources; title-only proposals remain candidates, never accepted updates.
The full reviewed inventory has nine automatic trim proposals: QXAT's four,
QXAB, QXAF, and historical QXAW `9500111`, QXAV `9500117`, QXAX `9500103`.
The last three are reviewer-supplied production facts with synthetic regression
cases here, not a new local formal-store query. Manual QXAB link 117 stays
unchanged and reports conflict. No ticker rename is
invented for QXAO/QXAM. Notices, recaps, webinars, headings and disclosures cannot
replace a supported focus. Transaction-opening paragraphs do not count as
independent update narrative evidence. Entry/addition analysis with retained
body qualifies without update keyword families, after excluded-type checks.
Body-only links to three or more distinct admitted securities are candidate
mentions, not updates/focus. Matching provider/title evidence, accepted event
links and manual links are exempt from this guard. Both planner and stored-focus reader enforce it.
Automatic thesis links are not independent evidence. Actual retained focus
classification remains Opus's private-copy review gate.

Current admission accepts Scheduled 0.00% rows and small holdings. It retains
sum 100 +/- 0.1, finite/non-null/nonnegative weights, zero skipped rows and all
source/identity/freshness fences. Minimum weight remains diagnostic only.

Reads publish stored associations, not unapplied proposals. Out-of-period manual
links remain visible but are excluded from focus. Offset timestamps sort by
instant. Unknown newest candidates appear in the preview even when an older
valid focus exists. New accepted links can affect existing acquisition
eligibility and must be included in the preview. This stage does not change
the acquisition policy, archive flags, comment age settings, scheduling or
collector budgets.

## Read Contract

- `get_sa_holding_period(period_id, view, offset, limit, snapshot_id)` exposes
  paged timeline/articles/tranche references. Default limit 5, maximum 20.
  Its reader enforces an 8,000-byte cap (also within 8,000 characters), returning
  `page_too_large` with the period/snapshot retained for smaller-page retries.
  Other retained readers retain the shared global byte limit and outer adapter
  limits. A real 20-row long-title call, not a fabricated response, tests this.
- HTTP: `GET /sa/holding-periods/{period_id}` uses the same stored-only reader.
- Article reads add `association_offset`/`association_limit` (default 1), full
  collection fingerprinting and continuation. No association ID is discarded.
- Updates remain distinct from related articles; trim/addition/thesis evidence
  is visible. Pick descriptors reference the period tool instead of embedding
  an unbounded timeline. Default article body remains 2,000 characters.
- Snapshots include semantic membership, uncertainty, links, roles and focus,
  not no-change observation timestamps. Date evidence never invents intraday
  order or historical first-observed times.
- The tested longest default article envelope is 7,653/8,000 characters,
  including the period reference and longest acquisition exclusion: 347
  characters of headroom, without reducing the 2,000-character body page.
- `tests/fixtures/sa_holding_period_contract.json` is an exported external MCP
  contract fixture, not proof of an external transport deployment.

## Read-Only Preview

```bash
python -B -m src.sa.holding_period_preview \
  --sa-db /explicit/private/capture-copy.db \
  --profile-db /explicit/private/profile-copy.db \
  --observed-at 2026-10-15T15:00:00+00:00
```

All arguments are required. There is no apply option, default production path,
implicit schema upgrade or acquisition. Both connections use URI `mode=ro`,
`query_only` and read transactions. Integrity/FK failures stop the preview.
v11 inputs reconstruct supported historical date intervals without fabricating
a paired observation, task lease or first-observed time. Missing row proofs
are reported separately; historical reconstruction is not live admission.

The preview lists every retained article once, proposed roles/focus, legacy
versus period-scoped eligibility, unknowns, all nine auto corrections and the
manual conflict, missing focus
and newest-substantive-unknown cases. Stale ticker/same-date candidates are
explicitly not identity authority. Archived Current focus, recently active and
unknown-activity articles are separate buckets; missing activity is not proof
of inactivity. This output is not an approved recovery manifest.

## Offline Evidence

Private logs and XML receipts:
`<maintenance-root>/sa-period-stage1-offline-20261015-1944`.
Tests ran sequentially through `tests/offline_runner.py`, with production DB
access and external networking blocked. No browser or provider process was
used to collect new evidence. Existing provider CLI guard failures are not
silently bypassed.

### Current Review Correction

All current-review fixtures are synthetic except the reviewer-supplied QXAR
cells/identifiers. No formal data was read or copied. Initial RED records:
`review2-weight-owner-red.log` rejects Scheduled with `sa_portfolio_weight_invalid`;
`review2-focus-red.log` has eight behavioral failures covering multi-security
focus, entry/addition qualification and a real 12,006-character long page.
The owner test finishes the first task and starts a new one for the new
observation; task replay guards are unchanged. A shared-reader regression caught
an import-time default limit; the optional per-reader cap now also respects the
runtime global cap. Intermediate failures remain in private logs.

- Weight capture/owner gate: 80 passed (`review2-weight-green.log`).
- Focus, entry, historical trims and shared-read gate: 325 passed
  (`review2-focus-bound-green.log`).
- Mutations: **16/16 caught and restored**, with behavioral failures rather
  than syntax/import errors (`review2-mutations.json`). Reintroducing the minimum
  gate: 2 failures; removing the multi-security guard: 4; ignoring role in the
  reader cache: 1; removing the output bound: 1. The separate cases also cover
  zero rejection, sum gate, three-security boundary, tranche overcount, stored
  auto-update exemption, mention role/acceptance, reader focus, entry keywords,
  excluded types, unavailable body and global-limit-only fallback.
- Restored regression: **1,230 passed in 113.96s**, 31 files
  (`review2-regression.log`, `.xml`, `review2-regression-selection.json`). This
  covers reducer/rename/owner/migration, preview/replay, actual channel reads,
  shared retained readers, Node scraper fixtures and hygiene. It is not a full
  backend or frontend rerun. No browser, formal-store or model call occurred.
- Final focused/hygiene check: **270 passed in 19.74s** (`review2-final.log`),
  after retaining the original token non-disclosure assertion and checking an
  existing trim link against an actual synthetic sale date.

Reproduce only this review gate, sequentially, with the environment below:

```bash
"$PY" -B .superpowers/sdd/2026-10-15-sa-holding-period-stage1/review2_mutations.py
"$PY" -B .superpowers/sdd/2026-10-15-sa-holding-period-stage1/review2_regression.py
```

Opus's private-copy review is complete as recorded above. Production focus
counts are not independently remeasured by these synthetic tests.

### Preceding Candidate Verification

The following records belong to `2f57ae20` and its preceding tasks. They are
not a claim that the entire backend/frontend was rerun for this correction.

| Gate | Result |
|---|---|
| Rename review | 390 passed; 21/21 behavioral mutants caught |
| Task 3 restored | 373 passed; 8/8 mutants caught |
| Task 4 standalone restored | 437 passed; 6/6 mutants caught |
| Task 5 restored | 922 passed; 3/3 mutants caught |
| Frontend | 2,358/2,358; typecheck, i18n literal scan and build passed |
| Task 6 restored preview/readers/channels | 313 passed |
| Task 6 WAL and HTTP regression | 24 passed |
| Task 6 final restored gate | 634 passed in 66.41s; 14 focused files including rename, owner, readers, adapters and hygiene |
| Task 6 final mutations | 10/10 source mutants caught; 1/1 rehearsal-copy mutant caught |
| Backend initial disjoint run | 16,688 passed, 11 skipped, 3 failed; 557 files in 8 chunks |
| Backend final affected-chunk rerun | 2,278/2,278; combined final result 16,689 passed, 11 skipped, 2 known CLI failures |

The backend inventory is `full-backend-inventory.json`: 581 root test files,
557 selected exactly once and 24 browser-capable files excluded by the explicit
no-browser instruction. `full-backend-results.json` retains the initial result.
Two failures are the known installed-Codex CLI tests rejected by the offline
guard, both in `test_codex_app_server_runtime.py` (`isolated_initialize_without_auth`
and `consumed_requests_and_synthetic_responses`). The third was an old direct
HTTP test double accepting no association-page arguments; it now asserts the
new defaults and still verifies the 404 mapping. Its focused rerun passed.
`full-backend-08-rerun.json`/XML record the complete affected 67-file chunk rerun;
the other seven chunks were not counted a second time or overwritten.
No installed CLI exception or browser authorization was added to get green.

The synthetic rehearsal's `task6-final-restored.xml` contains before/after/replay
integrity and FK results, SQLite version/source ID/journal mode, every protected
table hash and the profile dump hash. It exercises v11 -> owner v12, admitted
synthetic pairs, six auto-link corrections and no-op replay. Articles, bodies,
comments, news, archive flags, user links/decisions and profile settings are
unchanged. The source has a committed comment still in WAL while backup runs;
the copy retains it. Replacing SQLite backup with a plain main-file copy fails
that assertion. This is a rehearsal-helper mutation, not a runtime-source mutant.
Synthetic inventory reconstruction gives 99 periods (48 Current,
51 Closed, QXAK in two periods); these are fixture results, not a new formal-data
measurement. Runtime checks detect corruption, not prove engine defect absence.

Task 4 had an execution mistake: two suites shared a temporary directory.
The duplicate was stopped; the interrupted/interfered runs are retained but not
acceptance evidence. The later standalone 437-pass result is the accepted run.
Intermediate fixture/count failures and final clean reruns remain in private logs.

Reproducible commands (from this worktree, sequentially):

```bash
export ARKSCOPE_FORMAL_DATA="${ARKSCOPE_REPO_ROOT:?set ARKSCOPE_REPO_ROOT}"/data
export ARKSCOPE_VERIFICATION_WORK="${ARKSCOPE_MAINTENANCE_ROOT:?set ARKSCOPE_MAINTENANCE_ROOT}"/sa-period-stage1-offline-20261015-1944
export PY="$HOME"/.virtualenvs/llm_app/bin/python
"$PY" -B .superpowers/sdd/2026-10-15-sa-holding-period-stage1/full_backend.py
"$PY" -B .superpowers/sdd/2026-10-15-sa-holding-period-stage1/rerun_chunk8.py
"$PY" -B .superpowers/sdd/2026-10-15-sa-holding-period-stage1/task6_mutations.py
```

The ignored scripts and per-mutant logs are retained. `task6-mutations.json`
records all final behavioral failures; no syntax/import failure is counted.

## Remaining Gates

1. Opus reviews the three added guard tests and their mutations. Runtime,
   optimization, private-copy decision/timing comparison, exact operator-block
   rehearsal and final-candidate Firefox have already passed independent review.
   The supplied body-only-focus appendix is complete for its snapshot; refresh it
   after stopping collection in the window. Real App/API/Firefox rollout steps
   still require the separately authorized maintenance window.
2. Fresh-copy rehearsal in the separately authorized window: full automatic
   and manual action preview, protected-table hashes and integrity/FK checks
   before and after. The supplied October 17 manifest is only a snapshot.
3. Separately authorized maintenance window and exact live preview approval
   before migration, any role correction, merge, build/reload or restart.
4. Natural paired Current/Closed observations must satisfy row/weight gates and
   positive sale evidence. Report uncertainty, do not loosen admission.
5. No archive recovery, native JSON permissions/pilot, scheduler redesign,
   feature extraction, Auto training or cleanup is authorized by this candidate.

Cold backups, 1b maintenance tools/documents/tests and private evidence are
preserved. No push, Gateway action, formal DB/setting change or forced scan.
