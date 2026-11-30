# Focus And Concurrency Implementation

Base: `58269282133ce19b96355cb243423a6a794c23d0`, branch
`trial/sa-b14-small-20261109`, isolated worktree 7432.
Reviewer: 複核者（Fable 5.2）.

This is the second batch, not a deployment approval. Its two functional parts
must be delivered together with separately attributable diffs, tests and eventual
commits. The user authorized only the already reviewed V4 commit; second-batch
work remains uncommitted pending review. No model calls, scoring/gold access,
production database access, branch deletion or evidence deletion.

## Completed Prerequisites

- [x] Verify all 2,087 V4 files before staging, in the staged index and in the
  actual committed blobs; immediate post-commit worktree clean, master unchanged.
- [x] After that commit, register EIR-011 as open without changing its test or
  the V4 commit; preserve the reviewer's original red log and XML separately.
- [x] Amend the focus V2 design with the approved empty-review-table census and
  deterministic explicit multi-tranche period binding.
- [x] Add a read-only conversion planner and CLI, with no default database or
  write option. Test a synthetic 227-link census, 55 old analyses, 9 additions,
  and the 3 manual links; preserve all before-images and mark content unreviewed.

## A: Focus And Conversion

- [x] Integrate the one new nullable-role relationship contract with explicit
  period bindings and a conversion ledger. Do not change historical DDL in place
  or call ordinary read/connect paths to migrate a populated store.
- [x] Apply an exact, fingerprint-fenced conversion plan atomically on synthetic
  data, preserving IDs, timestamps, sources, human protections and old values;
  enforce new constraints and test all-or-nothing failure and replay.
- [x] Connect rule maintenance and model review to the same relationship write
  owner for analysis and actions; preserve explicit negative/manual protections.
- [x] Implement entry main, latest analysis, exit main; slot-scoped overrides;
  closed/active single-focus compatibility without analysis fallback.
- [x] Complete native/read API/tools/frontend paths, per-row before/after review,
  explicit confirmation and history, plus desktop/mobile synthetic acceptance.
- [x] Run the complete SA suite, frontend/build, mutations, migration census and
  drift tests on the complete A implementation; retain a separate A source/diff.

The read-only CLI still has no apply operation. The explicit conversion owner
now validates target constraints, cross-row uniqueness and foreign keys in an
all-or-nothing transaction, exercised only on synthetic data. A read/write/API
and historical-contract regression run passed 437 tests (2 skipped). Final
combined-source verification has run: full SA 11,394 passed, 36 skipped, one
setup error (EIR-014); shared regression 1,418 passed, frontend 2,499 passed,
browser/state focused 22 passed, build passed, 85 qualified mutations detected.
This is not an all-green result; independent review/risk disposition is outstanding.
Real-copy rehearsal and production conversion each need separate user approval.

## B: Concurrency And State Scale

- [x] Replace append-full-state-per-change storage with bounded current-state
  ownership and retained small audit records. Prove linear retained checkpoint
  bytes and fail preflight on a worst-case oversized batch.
- [x] Make recovery/backup consume indexed current execution state, not parse all
  historical checkpoint rows. V2: skip already verified cleanup histories,
  retain failed-cleanup work, and retire safe empty UUID directories.
- [x] Implement bounded DAG dispatch: API default 4, range 1..12; subscription
  account inference lease 1 across batches/processes. Preserve shared-A cache
  identity and A-before-dependent-B; dispatch ready B without waiting for all A.
- [x] Keep reservations/settlement atomic; drain on stop, distinguish cancel and
  unknown outcomes, fence stale owners by generation/lease, and support resume.
- [x] Account-wide 529 admission pause and staggered restart, with the approved
  per-request wait table/count/total unchanged. Do not retry uncertain outcomes.
- [x] Integrate policy preview, confirmation and accurate partial/live progress.
- [x] Measure full 100-article repaired batches (bytes, late change, scan, backup)
  and 12 streams (including fsync, sealing, full readback/cleanup verification).
- [x] Run complete combined-source SA/frontend/build, fake flows and mutations;
  retain red evidence and a separate B diff relative to A.

The new DAG replaces the former whole-batch A barrier, and one current checkpoint
plus small audit deltas replaces full snapshots per change. Indexed unfinished
cleanup replaces repeated history walks. Stable account pools separate requested
capacity from adaptive capacity. The final combined-source run includes both
performance workloads and the setup error above. All red evidence is retained;
isolated or instrumented passes do not replace or waive the complete run's error.

## Final Review Boundaries

- [ ] Obtain reviewer acceptance of the separate A/B handoff on the same final source.
- [x] Verify V4 and all prior packages/evidence are unchanged; master untouched.
- [ ] Reviewer approval and further commit notice before new commits.
- [ ] Actual App acceptance later uses the App executor and write path: API bulk,
  a few recent subscription/manual examples, plus same-article paired samples.

EIR-010, EIR-011, EIR-012, EIR-013 and EIR-014 remain open. Passing a later run does not establish their
cause or fix. Internal API streaming and MCP integration remain separate future
work. Cleanup of branches, temporary projects and memory follows completed
integration and acceptance, not this implementation batch.

## Sealed-02 Review Corrections

The reviewer accepted the major functionality but did not approve submission.
The next handoff must retain separate A/B differences from sealed-02 and rerun
all final-source verification. Do not commit before renewed review and notice.

- [x] Implement explicitly audited admission retry, preserving replay protection,
  other-model blocks and automatic-retry policy.
- [x] Drain sibling requests after an unexpected worker exception; preserve real
  cancellation semantics.
- [x] Explain unchanged capacity, bound retained dossier-lock directories and
  show token-budget waiters at a reasonable polling interval.
- [x] Return complete focus titles and add ordinary-entry/revoked/supersedes
  shapes to the synthetic conversion census.
- [x] Add measurement-only slow-image coverage and document the absent apply
  entry point, coordinated deployment/conversion and authorization boundaries.
- [x] Complete ten consecutive full synthetic batches with crash diagnostics;
  stop on a crash and retain the scene. EIR-012 remains open in either case.
- [x] Complete final SA with sync latency observations, shared regression,
  frontend, build, browser and qualified old/new mutations; preserve every red.
- [ ] Verify source/evidence preservation and absence of secrets in Git-bound
  files, then deliver the new review archive without committing.

Final code/test fingerprint is
`850b1bccb1e006c1428b6d00fc19219c1b2c33df737be274bbab61c12a47bbc2`.
The corrected full SA run passed 11,410 tests with 36 installation-gated skips;
shared regression passed 1,783, frontend passed 2,502, browser/state checks passed
22 and the build passed. All 85 previous and 18 new mutants were detected by
failing tests, without collection/setup errors. Counts overlap and are not added
as distinct coverage. Ten consecutive fresh diagnostic full-batch repetitions
passed without an observed crash, 692.48-751.84 seconds each. Each completed
100 articles, 200 stages and 600 fake calls. No existing EIR is closed by these
results; EIR-012 remains a pre-deployment condition.

## V2 Sealed-01 Final Review Corrections

- [x] Reproduce the two exact route inventory regressions and add the stop
  method/path/handler explicitly, with the exact 264-route count.
- [x] Hide empty admission-retry projections without discarding any durable
  command; test replay of an unblocked command after a later provider refusal.
- [x] Expose explicit resume for admission-blocked completed-with-exceptions
  batches, retaining permission/recovery guards and executor state semantics.
- [x] Explain lowering the call allowance when capacity admits zero stages;
  preserve the existing batch, payload, timeout and image-acquisition limits.
- [x] Correct the 856.34-second attribution to Codex's sealed-02 measurement;
  document EIR-015's future reversal of the known-stall assertions.
- [ ] Verify the final entire tests tree, frontend, build, browser and all old
  and new mutations; retain installed-CLI and timing failures unchanged.
- [ ] Deliver separate A/B differences and reconstruction proofs, secret scan
  and source/evidence identities for renewed Fable 5.2 review, without commit.

Do not repeat the ten full workloads. Their reviewed v2 source identity stays
attached to the inherited evidence, not to this new source. The GDB fatal hook
has not been tested with a deliberate crash. The A-only intermediate state was
not separately tested; only the final A+B tree is verified. Any later approved
A/B commits must be consecutive, with no deployment of the intermediate tree.
EIR-010 through EIR-015 remain open and EIR-012 is still a deployment condition.
