# Settings Health Maintenance, 2026-10-09

Base: `0676423f`. Candidate branch: `fix/settings-health-20261009`.
Review before merge. Do not restart the formal App or reload the extension for
this review; ongoing SA repair acceptance remains independent.

## Scope and Findings

- Provider configuration was withheld until the slower health request completed.
  Resolve each read into its own UI state, retaining the existing read cache.
- Failed SA health reads left the initial screen loading forever. Add local read
  failure, manual retry and a retained-observation warning. Do not interpret a
  failed health read as a capture failure, or report a capture as healthy by guess.
- The client aborted after 8 seconds although the native probe allows 15 seconds.
  Allow 20 seconds for this read, still bounded. No extra periodic native probes.
- Latest job/SA summaries previously fetched and parsed entire histories. Seek by
  job name using the existing index and stop at the relevant receipt. Preserve
  manual IBKR-busy exclusion, scheduler receipts and the last healthy SA anchor.
- Final read-only comparison: 34,668 history rows / 30 job names;
  latest receipt contents identical; 510.0 ms old vs 12.5 ms new; approximately
  49.30 MB payload/result text vs 0.117 MB returned. This is a query measurement,
  not a claim that all startup latency is eliminated. The remaining health
  aggregations still take time; independent rendering avoids gating configuration.
  Each summary pins a read transaction; only IDs enter the timestamp-tie sorter,
  and full receipts are retrieved by primary key. Concurrent-writer and query-plan
  regressions failed before these guards and passed afterward.
- SEC / Financial Datasets have no local acquisition evidence. A configured key
  is not evidence of a completed acquisition. Keep the honest empty state.
- The SA financial value 3 is a circuit-breaker threshold, not a missing-report
  count. Rename the heading and label; do not change its value or behavior.
  Snapshot inspection found 183 stored tickers with all six statement/view scopes
  (1,098 total, including the BRK B / BRK.B alias). Stored coverage is not freshness
  or metric comparability. The existing coverage view remains authoritative.
- Add the official ChatGPT usage link, OAuth-only, without token access or a paid
  request. Official sign-in migration is a separate reviewed design in
  `docs/design/CHATGPT_OFFICIAL_SIGN_IN_MIGRATION.md`.

## Approved Cleanup, Separate From Code Deployment

The operator explicitly approved these two bounded cleanups:

1. Removed 332 files in the old backups directory, all before 2026-09-30,
   releasing 14,160,666,624 allocated bytes. October rollback backups, worktrees
   and Git history were retained. A path/stat manifest and receipt are private.
2. Removed exactly 78 old, bodyless IBKR FLY articles and their 101 legacy rows,
   keys, ticker links, title observations, empty bodies, migration/projection maps
   and search documents. Preserved all 7,321 FLY articles with bodies, sync cursors,
   normalization runs, research and job history. Checked research/card/note/
   lifecycle references and report files before deletion. The recoverable export
   passed an insert/delete/restore test with foreign-key and FTS integrity checks.
   Post-delete bodyless FLY count: 0; foreign-key violations: 0.

No subscription, provider selection or retry policy changed. The old job receipt
still reports its original backlog of 78; the next natural IBKR news run supplies
a new backlog snapshot. Do not edit old receipts to make that warning disappear.

## Memory Investigation

RAM-backed `/dev/shm` contained about 131 GiB, mostly old September test/review
trees. Named ArkScope/lifecycle directories account for about 126.4 GiB.
Accessible-process proportional memory: App plus backend about 0.93 GiB, Chrome
about 30.6 GiB, PyCharm about 11.4 GiB. This is not a 200 GiB App heap leak.
Available system memory was about 300 GiB and memory-pressure averages were zero.
RAM cleanup is a separately requested approval, not part of the disk-backup
deletion. Never delete browser shared-memory files, active temporary directories,
or all of `/dev/shm`. This batch's test artifacts use a disk-backed directory.

## Verification and Handoff

- Regression tests failed against the original full-history reads, blocked
  configuration rendering, missing SA error states and missing usage link.
- Backend: 296 passed across job runs, provider health, scheduler and SA health,
  using `tests/offline_runner.py` with formal data/network blocked.
- Frontend: 121 passed across provider/configuration, financial settings, SA
  health request budget and locale inventory; TypeScript check passed.
- Browser: 10 passed, including actual components at desktop/mobile widths,
  initial failure, retry success, retained failure, usage link and financial
  settings. Screenshots inspected. APIs intercepted; no formal App connection.
- Full repository suites were not rerun in this small batch. Opus review and an
  agreed backend/frontend cutover are still required. No extension or database
  schema change, no Gateway action, no push.

## Deferred Startup Work

Operator feedback after the approved rollout: Settings no longer feels stuck,
but overall App launch takes longer. This is tolerable, not a blocker or a request
to change startup behavior in this batch. The cause of cold-start latency has
not been established by the warm health-API measurements.

- [ ] Measure first-install/upgrade preparation separately from ordinary launch:
  desktop shell, backend import/readiness, local stores and first-screen data.
- [ ] Reuse versioned, bounded local caches for genuinely repeatable preparation;
  keep compilation in build/package steps where practical, not every launch.
  Do not move all optional work onto every cold start or grow RAM caches without
  limits. Extra hardware is not the default remedy without measurements.
- [ ] Show the actual startup stage and elapsed time during one-time preparation.
  Use a percentage only where total work is known; otherwise use a stage indicator
  with explicit timeout/error handling, not simulated progress.
- [ ] Make the main UI usable once its minimum dependencies are ready; load
  optional features and diagnostics afterward. Initialization must not trigger
  provider charges, model inference or collection just to warm a cache.

Deferred until the current ChatGPT sign-in migration and SA acceptance work;
requires its own measured proposal before implementation.
