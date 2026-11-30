# SA Comment Time 1b Final Review Follow-Up

Review base: `f262450b`. Same isolated branch; no merge, push, rollout,
production writes, signal extraction, configuration changes or Gateway work.

## Changes

- Article coverage exposes nullable `acquisition_exclusion` separately from
  `status` and `gap_reasons`. Their algorithm is identical to `45fc5771`;
  deliberate collection policy cannot turn a captured/empty article partial.
  The semantic exclusion remains part of the snapshot fingerprint.
- A real `get_sa_digest` call against a synthetic SQLite store with a missing
  signals table checks the query-failure branch: an explicit error and
  `unknown_event_time_in_fetched_window: null`, never a manufactured zero.
  No prepared digest or substituted comment-query result is used.
- The optional final-apply test injects a malformed converter output. Planning,
  approval hashes and the post-write snapshot agree, so only full shape
  validation rejects it. The real owner apply rolls back the transaction and
  preserves every row. No maintenance production code needed changing.
- The new coverage field exposed a native-envelope limit in two existing
  tests (8,027 characters). Shortened only the explanatory completeness-basis
  string to `exhaustion_not_proven`; body pages remain 2,400 characters, the
  limit remains 8,000 and the eight default-envelope cases max at 7,991.

## Verification

Serial `tests/offline_runner.py` only, private work directories and one test
lock. Coverage RED: 24 failed / 125 passed for the expected old behavior.
Related readers/evidence/maintenance: 350 passed after the envelope correction;
after mutation restoration, the final related regression plus both hygiene
suites passed **740 tests**, no failures/skips, in 54.90s. These suites overlap;
16 existing JUnit `record_property` warnings remain. No full backend or frontend
rerun. Formal master remains `80844773`.

| Individually restored mutation | Failing tests |
| --- | ---: |
| Put policy exclusion back into gap reasons | 16 |
| Return zero on real digest comment-query failure | 1 |
| Replace final full-shape validation with lightweight cutover check | 1 |
| Remove semantic exclusion from snapshot fingerprint | 1 |
| Hide exclusion by always returning null | 16 |

All five caught, no setup errors; restored runtime hashes match receipts.
Independent static review found no blockers.

Existing private rehearsal copy, **not a new production maintenance run**:
139 retained + 283 archived articles, 422/422 match the `45fc5771` status and
gap-reason algorithm. Relative to `f262450b`, 48 retained rows return from
partial to captured, 45 to observed_empty. Final retained states: 55 captured,
45 observed_empty, 39 partial. All archived rows remain partial because of
actual capture gaps. Database SHA-256 unchanged:
`b6153b9585872e41021d871c3e3848473d9afcc985157c5f83e4fc217e4dec67`.

## Signal Extraction: Report Only

The manual-only wiring is intentional at the Stage-1/C-1 boundary, not a 1b
regression. [C-1 scope](../design/SA_EVIDENCE_FEED_C1_SPEC.md) explicitly deferred
scheduling. The extractor and job exist, but no later ingestion/scheduler
connection is present. Thus a deferred automation item now leaves downstream
comment evidence stale; it is not evidence that recent comments lack value.

Read-only production snapshot at **2026-10-14 02:03:12 Asia/Taipei**:

| Check | Result |
| --- | ---: |
| Retained comments | 50,601 |
| Current v1.2 signals | 39,488 |
| No signal / pending current rule version | 11,113 / 11,113 |
| 14-day comments / with current signal | 597 / 0 |
| 90-day comments / with current signal | 7,145 / 0 |
| Historical extraction jobs | 5: 3 API, 2 manual_test, all succeeded |

Latest job: 2026-06-13 17:14:31 UTC (Taipei June 14 01:14), ID 6739.
Latest scored comment's identity clock is June 13 09:47. Window counts above
use production's v10 `comment_date`, not accepted event time; its few-hour
Eastern correction cannot move June comments into the current 90-day window.
This confirms empty **comment** results for focus/high-value/digest, not an
empty article/news digest. Both read-only connections report zero changes;
no content, credentials or raw job payloads were retained.

Code path: `src/service/jobs.py` registers/dispatches the explicit job;
`src/sa/comment_signal_backfill.py` processes pending rows through
`sa_capture_store.upsert_comment_signal`, atomically writing score and mention
junctions. `sa_native_host` -> DAL -> backend comment-save paths do not call it.
`src/service/data_scheduler.py` does not schedule it. Focus explicitly reports
`run_extract_sa_comment_signals_explicitly`; reads must remain read-only.

Smallest proposed automatic connection, **not implemented or enabled**:

1. After a persisted Alpha Picks sync/repair receipt, coalesce one app-owned
   background extraction request. Do not run extraction inside the capture
   transaction, native-host callback or receipt response. Include partial runs
   that saved comments; requiring overall success would miss those rows.
2. Reuse the existing job/owner, pending-row query and bounded batches. Add
   single-flight admission shared with manual execution; the current job's
   process-local running status is not a lock. Yield while capture is busy,
   report extraction failure independently, and retry pending rows on a later
   wakeup/startup. Pending rows are already durable, so a new persistent queue
   or a provider/network/LLM call is not required for this scope.
3. Preserve `sa_enabled`; do not alter collector/IBKR schedules. Existing
   backlog catch-up is separately approved and bounded, preferably after 1b
   retention so archived comments are not processed just to be deleted.

The current pending predicate only checks missing/current-version signals.
Text or upvote changes on an already-scored row are not invalidated. A minimal
new-comment connector does not fix that; keeping edited scores fresh additionally
requires invalidating only changed extraction inputs at the owner write boundary
and testing retries. This belongs to the separate automation scope.

Private artifact root:
`<maintenance-root>/sa-comment-time-1b-implementation-20261013/`.
Inspectable probes: `review2_signal_probe_20261014.py`,
`review2_coverage_probe_20261014.py`; aggregate results:
`review2-signals-20261014.json`, `review2-coverage-20261014.json`.
Tests: `review2-red-20261014.xml`, `review2-green-20261014.xml` (two envelope
failures), `review2-green-v2-20261014.xml`, and
`review2-mutations-20261014/results.json`; final restored regression:
`review2-final-20261014.xml`.

Opus review and explicit maintenance authorization still precede new previews,
cold backup, conversion, archive deletion, reload or enabling the age limit.
