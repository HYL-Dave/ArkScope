# SA Holding Periods: Tasks 1-2 Checkpoint

> Portfolio case identifiers are fictional. Historical counts and operational timestamps are unchanged. Do not use example identifiers to select live records.

Status: Tasks 1-2 review corrections and late approved-rename convergence
verified offline. User authorized proceeding through Tasks 3-6 after this gate;
stop for Opus at Task 6. This is not merge, migration or deployment approval.

## Scope

- Approved plan: `06915ec9`.
- Runtime base: `9dcb59a629135ac36f5cf73faa80b41b731d6b02`; intervening plan
  commits contain documentation only.
- Isolated branch: `feat/sa-holding-period-stage1-20261015`.
- Task 1 commit: `d7f6ff47`, paired evidence and pure dated-period reducer.
- Task 2: additive capture-owner v12 migration, scope proofs and collector
  admission; no article-role, reader, scheduler or settings implementation.
- Initial Task 2 candidate: `3025f800`. Opus rejected whole-pair domain failure;
  the correction separates global capture gates from per-security uncertainty.

Production master, stores, settings, browser, archives, backups and Gateway are
untouched. No model/provider calls, network, push, merge, deployment or cleanup.
All tests use `tests/offline_runner.py`, sequentially, on synthetic stores.

## Contract

`scrape.js` returns `{picks, observation}`. Observation contains `scope`, URL,
page time, visible data rows, parsed rows and skipped rows. Header/structural
rows are not data; malformed data rows count before either former skip point.
Current weights are not renormalized. Closed rows remain positive evidence, not
a claim that every historical row was visited.

Native refresh validates the active Alpha Picks task before issuing an optional
scope proof. The proof is saved in `sa_refresh_meta.portfolio_observation_json`
in the same transaction as raw rows. It contains persisted-row SHA-256,
recomputed weight sum/minimum, precise server/page times, admission basis,
task/ledger/generation and expected semantic revision. No token is persisted.
Missing/invalid proof clears any previous proof without discarding otherwise
usable raw capture. A legacy refresh cannot leave an old proof attached to new
rows. Existing meta reads gain this nullable internal field.

After both scope saves, the existing task sends `admit_portfolio_pair` once.
The coordinator keeps its write lock while checking owner, active token,
generation, task, ledger and recovery state, then reading profile identity and
committing the capture-store projection. Scope snapshots, row hashes and
identity authority are rechecked. Lock order is coordinator, profile read,
capture write. A second profile read checks authority before applying.
This is not an atomic transaction across the two stores: if capture commit
succeeds but acknowledgement fails, an identical active-task retry is a no-op.
The admission result is retained in extension `lastRefresh`, including an
unavailable result or per-security `uncertainties`. It does not turn a successful raw capture into a failed
period write or add a new UI/scheduler path.

## Owner Migration

v11 to v12 adds four empty tables: `sa_portfolio_period_state`,
`sa_holding_periods`, `sa_holding_period_members`, `sa_holding_events`; one
nullable proof column on refresh metadata; and an active-update unique index
on lineage/article/normalized event anchor. Duplicate existing active updates
stop migration for review, without deleting links.

One immutable baseline and semantic deltas reconstruct membership. Unchanged
captures advance only observation metadata, not event count or semantic
revision. Migration alone neither reconstructs periods nor rewrites existing
rows, identities, links, comments or event times.

Global weight/count/date/freshness/owner/source/identity-race failures still
reject the pair. Once admitted, unresolved identity or boundary freezes only
the affected security. Conflicting old/new identities quarantine both sides;
neither a guessed binding nor a colliding economic-tranche key can join them.
Terminal-delisting Closed rows retain their own security and `terminal=true`,
even when tracking was removed; Current terminal rows stay uncertain.

`HoldingProjection.uncertainties` and each admission result list lineage IDs,
known security key (otherwise null), state and reason code. Missing exit proof
is `exit_unresolved`: retain prior holdings without advancing `last_current_at`.
Later compatible Closed evidence resolves it, even if the Closed page lags a
day. Repeated same-day trim cannot prove a full exit. Uncertainty changes revise
the projection but emit no holding transactions; repeated identical uncertainty
does neither. Baseline plus event deltas still replays economic membership.
No new schema version or table is needed for these existing v12 JSON payloads.

Approved identity links also resolve prior holdings. A unique same-security,
same-picked-date match retains its economic tranche key and period ID, updates
the security key and extends lineage references. It emits `identity_reference`,
not entry, and clears the resolved uncertainty. The approved canonical tranche
reference is retained for subsequent observations. Different dates, ambiguous
many-to-one matches and closed-to-Current revival remain isolated. Failed
reduction restores the original security as well as its prior dates and state.
Terminal Current exclusion is enforced in the pure reducer, not duplicated in
the store's identity projection.

## Qualifications

- Weight admission is not source-completeness proof. The unseen 0.05% holding
  counterexample is tested. Full exit still requires compatible Closed evidence.
- An already-observed trim cannot supply a later full exit even on the same
  calendar day. Same-day source aggregation may therefore leave a boundary
  unresolved; it must not manufacture an exit.
- A newly seen later sale on an already-closed tranche conflicts with its
  admitted boundary and is isolated, not silently written over the prior exit.
  An earlier newly seen sale is historical reconstruction, not a new live trim.
- The 98-security/107-tranche/99-period fixture is synthetic. No claim is made
  that production identity authority will admit all 99 periods immediately.
  Missing, removed non-terminal, related or conflicting authority stays uncertain
  per security. This is not production bootstrap verification.
- QXAO/QXAM is not hardcoded; alias deduplication needs existing identity evidence.
- Source and server proof times retain fractions of a second; comparison with
  existing raw snapshot columns uses their canonical second, without rounding
  page evidence or relaxing future-time checks.
- v12 does not authorize the retained v10/v11 one-time deletion/conversion
  tools. Those tools and their cold-backup tests remain in place.

## Verification Record

Late-rename review (`2d59b18d`): `rename-red.log` has 4 intended failures;
`rename-core.log` has 123 passes. Expanded mutations in
`rename-final-mutations.log` / `.json`: **21/21** caught and restored, including
all three newly reported guards, approved-reference convergence, no fake entry,
two distinct dated tranches, many-to-one ambiguity and reference persistence.
An initial date-selection mutant survived a one-tranche fixture; the added
two-tranche approved-rename case catches it. The synthetic store test verifies
stable IDs, one event, member replay and integrity/foreign-key checks. No formal
data were opened for this verification.
Restored regression and hygiene: **390 passed**, 25.26 seconds
(`rename-restored-final.log`).

The initial-candidate record below is retained as test evidence, not acceptance
of its whole-pair domain behavior. Review corrections have their own logs:

- `review-red.log`: 7 intended failures, 75 passes. Terminal Closed, unlinked
  rename, missing exit plus unrelated entry and same-day trim reproduced without
  a formal-store connection.
- `review-partition-red.log`: 2 intended failures, 74 passes. Conflicting tranche
  keys across security partitions must not overwrite or falsely join holdings.
- `review-core-green.log`: 140 passes after fixes, including the synthetic
  107-tranche fixture with QXAD/QXAP/QXAY terminal reasons, 99 periods (48/51),
  QXAK two periods, QXAT one period/two tranches and zero second-sync events.
- Five additional guards each have targeted behavioral tests: closed-to-Current
  revival, future Closed date with otherwise matching proof, parsed/persisted row
  mismatch after real deduplication, native task ID with otherwise valid owner,
  and observation before task start with a matching task ID.
- Keep the task-start check: matching task identity does not prove that page
  evidence was acquired after it began. The two conditions protect different
  facts; no guard was removed as redundant.
- `review-current-time-red.log`: one intended failure across New York midnight.
  `last_current_at` now comes from the Current page rather than the later Closed
  observation. `review-core-final.log`: 141 passes including this case.
- Review mutations: all **42/42** caught and restored (previous Task 1 10,
  Task 2 19, review-specific 13). Logs: `review-final-task1-mutations.log`,
  `review-task2-mutations.log`, `review-final-mutations.log`. Machine-readable
  new results: `review-final-mutations.json`.
- Restored broad regression: **3,958 passed**, 738.65 seconds, zero failures
  (`review-regression.log`); selection is
  `review-regression-selection.json` (125 files, 18 browser-capable exclusions).
- Final staged core and repository hygiene: **291 passed**, 17.12 seconds
  (`review-staged-final.log`), after all mutation files were restored.

### Review Mutation Results

| Mutation | Failing tests |
| --- | ---: |
| Revive an already-Closed tranche | 1 |
| Accept future Closed date | 1 |
| Ignore parsed/persisted row mismatch | 3 |
| Ignore native context task ID | 1 |
| Accept observation before active task start | 1 |
| Turn a per-security domain error into pair rejection | 9 |
| Exclude all terminal Closed history | 3 |
| Fold terminal security into linked acquirer | 1 |
| Advance Current time while exit remains unresolved | 2 |
| Drop unresolved diagnostics | 11 |
| Treat changed diagnostics as identical active-task replay | 1 |
| Allow one economic-tranche key across securities | 2 |
| Use later Closed-page time as last Current observation | 1 |

Private logs and mutation runners are listed here rather than committed as
generated artifacts:

- Logs: `<maintenance-root>/sa-period-stage1-offline-20261015-1944`.
- Runners/ledger: `<worktree>/.superpowers/sdd/2026-10-15-sa-holding-period-stage1/`.
- Intended RED: missing new contract/owner modules, missing scraper envelope and
  skipped-row counts, invalid weights rolling back raw capture, same-day trim
  falsely establishing an exit. Fixture/import mistakes are not counted as
  behavioral RED evidence.
- Task 1 initial restored run: 148 passed, including 55 new pure tests.
- Focused combined run before final self-review: 347 passed.
- Initial mutation verification: Task 1 10/10 and Task 2 15/15 caught/restored.
- Initial broad regression: 3,852 passed / 78 failed, confined to three old
  schema test files. The retention fixture now explicitly uses its authorized
  v11 schema; migration tests expect v12. No maintenance gate was relaxed.
- Self-review RED: six intended failures; restored GREEN: 219 passed
  (`task2-review-red.log`, `task2-review-green.log`).
- Final mutations: 29/29 caught and restored (`task1-final-mutations.log`,
  `task2-final-mutations.log`). Individual final logs have the `final-` prefix.
- Final restored regression: **3,938 passed**, 725.65 seconds, zero failures
  (`task2-regression-final.log`). This selects 124 SA/store/hygiene test files;
  18 browser-capable files are excluded to honor the offline/no-browser boundary.
  Exact file selection is in `regression-selection.json`; command:

  ```bash
  env ARKSCOPE_FORMAL_DATA="${ARKSCOPE_REPO_ROOT:?set ARKSCOPE_REPO_ROOT}"/data \
      ARKSCOPE_VERIFICATION_WORK="${ARKSCOPE_MAINTENANCE_ROOT:?set ARKSCOPE_MAINTENANCE_ROOT}"/sa-period-stage1-offline-20261015-1944 \
      "$HOME"/.virtualenvs/llm_app/bin/python -B \
      .superpowers/sdd/2026-10-15-sa-holding-period-stage1/regression.py
  ```

Owner tests compare every seeded legacy column before/after v11 migration,
fresh/upgraded schema, integrity and foreign keys. They also compare all four
new owner tables on injected mid-write failure, baseline/event replay,
stale revision, altered source rows, identity races and coordinator lock
ownership. An injected coordinator UPDATE failure verifies lost acknowledgement
after a real capture commit. The JS/native/store round trip uses the real DOM
scraper in JSDOM, not a real browser or source request.

Not run: the whole repository backend suite, real browsers, production-copy
rehearsal, first natural pair admission or provider services. Those are not
claimed as verified. No production data was opened for this checkpoint.

Do not start Tasks 3-6 until this checkpoint is accepted. In particular, article
roles/focus, new reader/MCP contracts, inventory preview, scheduling, archive
activation and acquisition policy changes are not part of these two tasks.

## Initial Candidate Mutation Results

Failures below are intended mutant failures, not final regression failures.
Each runner restored changed files in `finally`; all tests ran sequentially
through the offline runner. The persisted-hash mutant removes both independent
row-hash checks to verify that the stored row evidence is actually exercised.

| Task 1 mutant | Failing tests |
| --- | ---: |
| Trim becomes exit | 1 |
| Late old trim can backdate full exit | 1 |
| Emit weight-change event | 9 |
| Reject exact 300-second skew | 1 |
| Remove weight gate | 1 |
| Remove skipped-row gate | 2 |
| Merge QXAK periods | 2 |
| Ignore admitted alias | 3 |
| Discard missing Closed history | 3 |
| Group by ticker instead of security | 1 |

| Task 2 mutant | Failing tests |
| --- | ---: |
| Remove weight gate | 1 |
| Remove skipped-row gate | 3 |
| Remove owner check | 1 |
| Remove generation check | 1 |
| Remove active token check | 1 |
| Ignore persisted row hashes | 2 |
| Ignore expected revision | 1 |
| Ignore identity race | 2 |
| Omit savepoint rollback | 1 |
| Drop active-update uniqueness | 1 |
| Disable idempotent replay | 4 |
| Reuse same-day trim as full exit | 1 |
| Filter role rows before counting | 1 |
| Send envelope instead of pick array | 2 |
| Skip final pair admission | 1 |
| Omit persisted admission result | 2 |
| Rewrite closed-tranche boundary | 1 |
| Report old historical sale as new trim | 1 |
| Cap generation like a row count | 1 |
