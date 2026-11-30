# SA Comment Time 1b Implementation

Status: implemented on the review branch; not deployed. Formal master
remains `80844773`. No production rows, settings, schedules or Gateway state
were changed by this work.

Review range: `c38d4d8f..feat/sa-comment-event-time-20261013`, five task commits.
The first four commits are `091502ba`, `7d9c4e90`, `a519f460`, `7e1c7bcf`;
the fifth, `45fc5771`, contains integration fixtures and this handoff. Opus
approved that candidate with pre-merge corrections. The
[October 14 increment](SA_COMMENT_TIME_1B_REVIEW_20261014.md) records those
corrections and fresh regression results separately from this baseline.

## Scope

- Keep exact identity-date inputs, local row IDs, comment IDs and relationships.
  Add five event-evidence fields through owner schema v11. Parse explicit
  offsets directly, absolute Eastern wall clocks through IANA rules and
  Today/Yesterday with the provisional browser-calendar/Eastern-clock rule.
- Reject unsupported, future and DST gap/fold evidence with a bounded null
  reason. Native recomputes raw evidence; wire packets cannot claim verified
  native timestamps. Stronger evidence upgrades estimates without changing IDs.
- Archive marker and configurable 60-day article-age cap gate planning,
  handoff, claims, manual repair, body enrichment, saves and structure writes.
  Zero disables age only, never archival. Exclusion is not completeness.
- Explicit owner maintenance requires the exact approved manifest and verified
  cold backup. Recheck under a write transaction; stale input aborts the batch.
  No startup conversion, automatic deletion, repair journal or selective
  restore tool exists.
- Readers and the 30-day control policy use event evidence only. Public
  `comment_date` now projects the event column, accompanied by source/reason;
  the legacy identity string is not exposed. Unconverted retained stores fail
  with `sa_comment_time_conversion_required`, preventing a silent loss of
  window results during a mistaken cutover.

## Copied-Database Rehearsal

Private artifacts are under
`<maintenance-root>/sa-comment-time-1b-implementation-20261013/`.
`copied_proof.py` opened formal SA storage with `mode=ro`, made a WAL-safe
SQLite backup, and applied only to `copied-production-20261013T015019Z/rehearsal.db`.
The original v10 cold backup and content-free manifest remain private.

| Check | Result |
| --- | --- |
| Comments before / after | 50,588 / 21,335 |
| Archived articles / removed comments | 283 / 29,253 |
| Removed signals / ticker mentions / candidate mentions | 29,253 / 15,090 / 16,699 |
| Retained converted instants / ambiguous DST folds | 21,334 / 1 |
| Remaining comments in archived articles | 0 |
| Retained identity and reference hashes | Equal before/after |
| Article/body/pick-reference preservation | Equal before/after |
| Market news | Unchanged |
| Integrity / FK violations | `ok` / 0 |
| Same manifest applied again | No-op, zero writes |
| Copy-only owner apply / full cutover guard | 14.032 s / 127.580 ms |

Cold backup SHA-256:
`3553195ac00c4670761b9d93e9584880bb635701d5ae1f0093b3e9d712ed765b`.

Manifest SHA-256:
`c7519b8502e2b12af554baa244325a772df2002ef0326f8dcb45b15b9453aef8`.

Independent retained ID/date/parent/root/addressee tuple hash, before and after:
`31c1a6c2859a20622659aa2c9bad4d88ea1ff5e419173e6623386106a11640a8`.

Full retained reference/dependency hash:
`eceb09f29d2c62db1d74008636aed0b2e3c8d87d49e43fdd5d04168eb93aa47b`.

These are rehearsal receipts, not permission or a reusable live maintenance
manifest. Fresh final removal/conversion previews and a new cold backup are
required at the approved maintenance window.

## Verification

Focused results so far: Task1 parser/store/browser 228 passed; Task2 settings
and acquisition 376 passed, expanded protocol/native/outbox 280 passed,
final exclusion flow regressions 124 passed; Task3 maintenance 109 passed plus
73 related; Task4 readers 178 passed; repository/suite hygiene 150 passed.
These sets overlap and must not be summed as a unique test total.

Final focused reader/policy/channel suite: 193 passed. An earlier full run was
interrupted to address review findings and is not counted as passing.

### Complete Backend Regression

All 569 backend test files ran through `tests/offline_runner.py`, in nine serial
segments using fresh private work directories and one exclusive test lock.
The initial full run completed all segments, including failures:

| Segment | Passed | Failed | Skipped |
| --- | ---: | ---: | ---: |
| SA 1 | 2,224 | 12 | 0 |
| SA 2 | 1,825 | 10 | 0 |
| Other 1 | 1,951 | 2 | 0 |
| Other 2 | 1,307 | 0 | 10 |
| Other 3 | 1,659 | 0 | 0 |
| Other 4 | 1,437 | 0 | 1 |
| Other 5 | 3,506 | 0 | 0 |
| Other 6 | 2,248 | 0 | 0 |
| Other 7 | 625 | 0 | 0 |
| Initial total | 16,782 | 24 | 11 |

There were no collection/setup errors. Full manifests, XML and logs are under
`full-backend-final/`; `summary.json` deliberately preserves those initial
failures instead of rewriting them as passes.

The first complete SA segments found 22 fixture-contract failures across five
files. Updated the schema assertion to v11, explicitly disabled the age limit
in historical backend identity/retry fixtures, seeded event evidence in two
synthetic cleanup fixtures, asserted the pre-v11 conversion barrier, moved the
digest mock to the current connection boundary and included `comment_time.js`
in loader expectations. Both the real schema/cutover checks and the old
structure projection assertions remain exercised. All five files then passed:
95 tests (`final-sa-fixtures-v2.xml`). No runtime changes were required.
After the supplemental direct-backend test, parser/store/real-browser tests
passed again: 229 (`final-time-restored-v2.xml`). Final offline collection
confirmed 16,818 cases. Combining unchanged full segments with the corrected
reruns gives **16,805 passed, 11 skipped and 2 known failures**, including
4,072 passing SA cases. This is the reconciled case set, not a second full run.

The two unresolved failures are exactly
`test_installed_codex_accepts_closed_config_and_isolated_initialize_without_auth`
and `test_installed_codex_schema_accepts_consumed_requests_and_synthetic_responses`
in `test_codex_app_server_runtime.py`: both hit
`PermissionError: offline verification rejected provider CLI`. No bypass was
added. Eleven skips require live services: one SEC test, nine IBKR scanner
tests and one IBKR option-chain test. No screenshot/timer failure occurred in
this complete run. Existing SDK-deprecation and pytest JUnit-property warnings
remain visible in the logs.

After staging the final report, both hygiene suites passed: 150 tests
(`final-hygiene.xml`). The runtime diff from `7e1c7bcf` is empty; final changes
are test compatibility/coverage and documentation only.

The final independent integration review found no new blocking code issues in
the reader/maintenance/acquisition interfaces. It did not run concurrent tests
or grant deployment approval; the verification receipts above remain authoritative.

### Controlled Mutations

All 19 distinct mutations were caught by assertion failures after the fixture
strengthening below, with no collection errors.
Each source file was restored byte-for-byte; tracked runtime diff was empty
before starting the final complete regression. The two supplemental mutations
used the same exclusive test lock between full-suite segments. Private XML/logs
are under `mutations/` and `mutations-supplement-v2/`, with exact replacement
sites in `run_mutations.py` and `run_mutation_supplement.py`.

| Deliberate fault | Failing tests |
| --- | ---: |
| Eastern clock changed to Taipei | 15 |
| Relative anchor changed to Eastern date | 4 |
| Relative anchor changed to UTC date | 2 |
| Wire dictionary trusted as native event evidence | 1 |
| Arbitrary DST fold selected | 4 |
| Future events admitted | 4 |
| Unknown evidence replaces stronger time | 4 |
| Event time written into identity date | 3 |
| Archive marker ignored | 22 |
| Article-age cap ignored | 21 |
| Writer retention recheck removed | 4 |
| Readers use legacy date again | 10 |
| Python rejects the new policy basis | 8 |
| JS rejects the new policy basis | 20 |
| Maintenance approval digest ignored | 2 |
| Reader conversion barrier omitted | 3 |
| Observation timestamp enters snapshot | 1 |
| Evidence packet drops conversion error | 2 |
| Digest cap tie-breakers removed | 2 |

The native-spoof supplement initially survived because its test entered through
native normalization, which already discarded the forged internal field.
Parameterizing that case for both native and direct-backend entry exposed the
removed downstream type guard. The repeated mutation then failed the direct
case; the unmodified implementation rejects both. This added one test case and
changed no runtime code. The original survivor receipt remains in
`mutations-supplement/` for review, not counted as a successful mutation run.

### Same-Input 30-Day Control Comparison

The unchanged scraper, DOM, browser timezone and reference clock were run with
the frozen old policy and the event policy. Comment IDs, legacy date inputs and
parent links were identical. These are offline fixtures, not live time savings.

| Main boundary fixture | Old | New |
| --- | ---: | ---: |
| Accepted controls | 12 | 12 |
| Older-priority controls after parent protection | 9 | 4 |
| Actually deferred historical text controls | 8 | 3 |
| Clicked controls | 4 | 9 |
| Old parent rows retained as selected context | 0 | 1 |

The fold/explicit-offset/winter fixture deferred 3 -> 1 controls; the history
fixture deferred 0 -> 0 and clicked all 12 in both versions. Unknown time is
not proof of age. Correcting the clock can increase boundary expansions;
the article-age policy is the separate source of the occupancy reduction.
The real JS -> native -> disposable SQLite round trip preserves the new basis,
counts, event evidence and parent relationship. Focused JS/policy: 66 passed.

Full frontend: 137 files / 2,357 tests passed, no skips or failures; typecheck
and production build passed. Existing React act warnings and Vite's large-chunk
warning remain, unsuppressed. Build output stays in the isolated worktree.

## Remaining Acceptance

- No real relative-to-absolute comment pairs were created during this batch.
  Require at least 30 unique pairs including Taipei morning after rollout.
  The relative rule remains provisional; a missing sample is not acceptance.
- Retained historical estimates later reobserved with absolute dates must
  match at minute precision. Report pair count, mismatch count and the March
  import subset separately, using private snapshots rather than new journal
  tables. Native `createdOn` evidence has higher authority when later admitted.
- No claim that editing preserves native IDs; JSON integration remains separate.
- Historical receipt filtering predicts roughly 10-33 repair minutes/day
  for the examined complete days after the 60-day cap. This is a counterfactual,
  not a measured post-deployment result; actual daily occupancy must decrease.
- The 22 archived articles linked to current holdings (5,701 comments at the
  reviewed snapshot) are priority candidates for separately approved native-JSON
  reacquisition. Current archive gates intentionally prohibit DOM repopulation.
- 1a continues natural-schedule acceptance. The 28 displaced card-time rows,
  historical news conversion and 269-body campaign remain untouched/paused.

## Deployment Gate

Opus review and a separately approved maintenance window are still required.
Stop acquisition before the fresh preview/backup; upgrade via store owner,
apply the separately approved exact manifest, verify cutover readiness and
hashes, then reload the extension and restart the backend/frontend together.
Do not start new-only readers over an unconverted retained store. Preserve all
unrelated settings; explicitly review the new 60-day default before activation.
No push, automatic rollback or whole-database restoration is authorized.
