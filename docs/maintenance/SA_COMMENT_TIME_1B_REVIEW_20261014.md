# SA Comment Time 1b Review Increment

Review base: `45fc5771`. Branch: `feat/sa-comment-event-time-20261013`.
Not merged or deployed. Formal master remains `80844773`; no production
database, setting, schedule, credential or Gateway state was changed.

## Corrections

1. Read-time cutover check is one indexed existence query for rows where
   `comment_event_at IS NULL AND comment_event_source IS NULL`, with `LIMIT 1`.
   Explicit unknown reasons are converted rows, not unfinished migration.
   Nonempty pre-v11 stores still fail closed. Full per-row source/canonical
   timestamp validation remains in maintenance planning and final apply checks,
   not every research read. The malformed-shape tests now exercise that owner.
2. Article `coverage.comments.acquisition_exclusion` includes the actual
   `comment_acquisition_exclusion` reason: archived, age excluded, unknown age
   or future article date. Read the caller's profile settings without creating
   a profile database; zero disables only the age limit. Null means no exclusion.
   Policy does not change status or `gap_reasons`; capture evidence determines
   both. Only the semantic exclusion reason enters the snapshot hash, not the
   private archive batch ID. The [follow-up review](SA_COMMENT_TIME_1B_REVIEW_FOLLOWUP_20261014.md)
   records the final field separation and its regression evidence.
3. High-value, focus and digest reads expose
   `data_quality.unknown_event_time_in_fetched_window`. It counts event-null
   comments whose first `fetched_at` is within the closed requested window.
   It is independent of score, extraction-rule version and result/rank caps.
   Focus and unfiltered high-value use all comments; filtered high-value uses
   ticker mentions; digest uses ticker or candidate mentions with `EXISTS`,
   so overlapping mentions count once. Parse fetched offsets in SQLite; never
   use identity `comment_date`. Digest uses its declared window end for this
   query, not a later clock read. Zero means a successful empty count; a
   failed query does not manufacture zero. This is not a publication-recency
   or completeness claim.
   EvidencePacket preserves this count and its window in coverage metadata,
   even with no usable SA content, and forwards the count on existing SA items.
   Zero and unavailable/null remain distinct; metadata alone never marks SA
   content available.
4. Completed Alpha Picks sync with only policy exclusions now remains eligible
   as a health anchor. JS and Python derive the same value; exclusions still
   appear in the durable receipt. Body failure, deferred work, genuine quick
   backlog, wholly skipped work and the repair worker remain ineligible.
   All non-comment sync phases must be complete: exclusions cannot excuse
   skipped current-picks, closed-picks or reconciliation work. Payload
   validation and derived outcomes are unchanged by that eligibility guard.

The health concern was real: the former `exclusions is None` / `!exclusions`
condition disqualified successful body-only Alpha Picks work, and
`structured_extension_summary_by_name` only selects eligible complete rows.
The regression covers quick/full/backfill body-only collection, JS outbox
replay, Python validation, durable job storage and health-summary selection.
The paused 269-item campaign is market-news body work, not Alpha Picks;
market-news receipts do not accept `comment_exclusions`. It is unaffected and
remains paused, but the analogous Alpha Picks enrichment path is now covered.

## Read-Only Copy Check

Used the existing private rehearsal database, not a new live snapshot:
`copied-production-20261013T015019Z/rehearsal.db` under the implementation
artifact directory below. No owner apply, deletion or conversion was rerun.

| Check | Result |
| --- | --- |
| Retained comments | 21,335 |
| Old guard, 30 samples, median / maximum | 136.8325 / 154.7567 ms |
| New guard, 30 samples, median / maximum | 0.0301 / 0.0683 ms |
| Query plan | SEARCH using `idx_sa_comments_event (comment_event_at=?)` |
| Archived articles with explicit archive reason | 283 / 283 |
| Archive coverage / remaining comments | all partial / zero |
| Integrity check | `ok` |
| Database bytes before / after | identical |

Database SHA-256 before and after:
`b6153b9585872e41021d871c3e3848473d9afcc985157c5f83e4fc217e4dec67`.
An unknown-heavy store still needs to inspect its event-null index range;
this is not a claim of constant cost for arbitrary null-heavy data.

## Verification

All tests use `tests/offline_runner.py`, fresh private work directories and
one exclusive test lock. No test suites run concurrently.

- Initial regression: 25 expected failures after fixture correction, then
  47 passed. The first draft had unrelated FK/admission fixture failures;
  those are retained in the red-run log, not counted as regression evidence.
- Related readers/maintenance/protocol/job tests: 456 passed. After adding the
  digest declared-window guard: focused readers/digest 41 passed.
- Complete SA plus retained readers, evidence, job runs and hygiene: **4,430
  passed**, no failures/skips, in 20m30s. Sixteen existing JUnit
  `record_property` compatibility warnings remain visible.
- Independent review found the EvidencePacket projection loss; a subsequent
  health-edge check confirmed incomplete non-comment phases also needed a
  guard. Seven packet cases and three health cases failed first, then the
  final reader/maintenance/protocol/job/evidence/card regression passed
  **625 tests** with the same 16 warnings. The 4,430 run preceded these two
  supplements; these are overlapping suites, not an additive unique total.
- After all seventeen mutations were restored, the final related regression
  plus both hygiene suites passed **775 tests**, no failures/skips, in 49.57s,
  with the same 16 JUnit warnings. Restored runtime hashes match the mutation
  receipts. This run also overlaps the earlier suites.
- No frontend source, schema, parser behavior or settings defaults changed in
  this increment. Frontend tests/build and the complete non-SA backend have
  not been rerun; the prior candidate's results are not counted as new runs.

All seventeen faults were injected individually, caught and restored
byte-for-byte. No mutation run had a setup error:

| Fault | Failing tests |
| --- | ---: |
| Restore full-table read validation | 1 |
| Omit conversion barrier | 1 |
| Omit maintenance shape validation | 10 |
| Omit coverage exclusion reason | 4 |
| Count known event times as unknown | 8 |
| Use last observation instead of first capture | 10 |
| Omit digest candidate-only mentions | 2 |
| Python rejects excluded healthy sync | 2 |
| JS rejects excluded healthy sync | 7 |
| Ignore supplied profile in article reader | 1 |
| Recompute digest window end | 1 |
| Drop EvidencePacket coverage count | 7 |
| Drop count from existing SA evidence item | 3 |
| Treat time-quality metadata as usable SA content | 4 |
| Drop zero or unavailable/null packet count | 4 |
| Python accepts incomplete non-comment health phases | 3 |
| JS accepts incomplete non-comment health phases | 3 |

Independent static review of the final corrections found no remaining issues.

Private artifacts:
`<maintenance-root>/sa-comment-time-1b-implementation-20261013/`:
`review-probe-20261014.json`, `review-related-20261014.xml`,
`review-window-green-20261014.xml`, `review-mutations-20261014/results.json`,
`review-supplement-mutations-20261014/results.json`,
`review-supplement-green-20261014.xml`, `review-final-20261014.xml` and
`review-sa-all-20261014.log` / `.xml`.

## Deployment Boundary

The [deployment plan](../superpowers/plans/2026-10-13-sa-comment-time-1b.md)
now includes the first-natural-scan source counts, missing/shape counts,
Eastern wall-minute mismatch check and morning/afternoon future/conflict
counts, all scoped after reload. Only 23 real absolute-date samples currently
support DOM placement; relative labels and header position are not accepted
on the strength of synthetic fixtures.

Any required zero-count check failing blocks trust in window reads until
extraction is corrected. The existing 30 relative/absolute pairs, historical
estimate reobservation and occupancy checks remain. No forced live scans.

One-time maintenance helpers/tests, legacy-policy comparison fixtures, old
date-basis acceptance and 1b plan/evidence documents are scheduled for direct
deletion in a separate commit **after acceptance**, not now. Preserve the
ongoing reader barrier when retiring the maintenance module. Opus must review
this increment before the operator separately approves a maintenance window,
fresh previews, new cold backup and any production writes.
