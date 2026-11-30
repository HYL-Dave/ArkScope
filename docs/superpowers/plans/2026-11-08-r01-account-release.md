# R01 Account Release Implementation Plan

> Execute inline with systematic debugging and TDD. No model calls or automatic reviewer dispatch.

**Goal:** Keep transient mutex contention from incorrectly orphaning a completed account lease.
**Architecture:** Give release its own injectable 120-second wait; make the shared lock try once after its deadline; retain acquisition expiry and fail-closed orphan detection. Keep all other R01 behavior intact.
**Tech Stack:** Python asyncio, POSIX flock, existing private trial runner and fake SDK transports.
**Spec:** User's approved Opus handoff for AccountGate, 2026-11-08.

## Constraints and Rulings

- Modify native worktree 2a98 only; preserve the prior R01 package and evidence in its sealed archive.
- No models, gold/grading reads, live execution, real gate changes, deadline extension, master changes or push.
- Commit authorization is conditional on Opus reviewing the new lock fix. Do not commit before that review; no further commit-authorization question is needed once it passes.
- Keep per-account API concurrency 4; concurrency 10 is fake stress evidence only.
- Ruling: A final lock attempt must not admit an expired new lease. Check the acquisition deadline after obtaining the mutex, before reading or changing slot state. No scheduling priority, fairness, capacity or polling interval changes.
- Ruling: Use a keyword-only `timeout_s=120.0` on `_release`; tests inject a short timeout via a partial of the real method. No account state schema or constructor changes.
- Specified offline suites are the verification boundary; do not run unrestricted test discovery that might touch live services/private data.

## Tasks

- [x] 1. Preserve baseline and create `api10-r01-lockfix-20261108` from the verified previous archive. Write real-fd tests for a 6.5-second mutex hold, injected timeout and orphan quarantine, event-loop delay, and expired acquire. Observe failures before editing production.
- [x] 2. Implement the small AccountGate change. Run new and existing account tests. Mutate the release default back to 5 and remove the final attempt separately; require the corresponding tests to fail. Do not change real source to run mutants.
- [x] 3. Re-run core contracts, all 867 native integrations, 396 private units, six fake end-to-end cases and nine smokes. Preserve distinct basetemp paths. Add one ten-setting happy case at fake capacity 10, retaining full raw records and hashes.
- [x] 4. Generate a fresh native content pin, source inputs, new-label dry-run, timing estimate and verified sealing inputs. Verify old package and real gate hashes. Prepare source delta, red/green/mutation logs and full results for Opus. Final seal completion is recorded by `sealed-review/MANIFEST.json`, not by rewriting this plan after it has been archived.
- [ ] 5. After Opus approves this revision, commit all R01 native changes in 2a98, no Co-Authored-By, master changes or push; then produce the committed release pin and launch command. Never execute it automatically.

## Verification Progress

- Baseline preserved: 6,893 original files and 507 prior sealed native entries verified before editing; old packages and real gate untouched.
- Account tests: RED 4 failed / 9 passed, GREEN 13 passed. Five-second mutant: 1 expected failure / 12 passed. No-final-attempt mutant: 2 expected failures / 11 passed. All real-fd tests and existing capacity/orphan/cancellation tests are retained.
- The explicit expired-acquire guard preserves the old admission deadline; only mutex release receives the longer allowance.
- Fresh verification: 457 core, 867 native integration, 396 private units, 13 account, 5 timing, 6 fake full-flow, 1 extra capacity-10 happy path, and 9 smokes passed. The native integration run has 10 pytest JUnit compatibility warnings, no failures or skips.
- All six retained fake records and the stress record passed a second assertion check. Stress fixture account peaks were 8 and 10; both ended idle and unquarantined. This is evidence, not a guarantee.
- New dry-run `lock01`: all 10 settings passed; live concurrency remains 4 per API account; deadline remains 2026-11-09T13:00:00Z. All 6,893 protected files and the 476-file native pin verified before sealing.
- `sealed-review/MANIFEST.json` is created only after all required checks and archive-member hashes pass. Its absence means sealing is incomplete; its presence records completion of the final sealing step without modifying the archived plan.
