# SA Comment Retention And Time Conversion Preview

> Portfolio case identifiers are fictional. Historical counts and operational timestamps are unchanged. Do not use example identifiers to select live records.

Status: reviewed snapshot supporting the approved 283-article / 60-day plan,
**not authorization to delete, convert, change settings or deploy**.
Production `80844773`, schema v10.
The [revised 1b plan](../superpowers/plans/2026-10-13-sa-comment-time-1b.md)
replaces the unverified-history exclusion with an approved conversion before
new-only readers. See the [implementation and copied-data rehearsal](SA_COMMENT_TIME_1B_IMPLEMENTATION_20261013.md)
for the isolated candidate; refresh these previews before live maintenance.

## Snapshot And Method

October 13, 2026, 08:13:34 Taipei: 50,585 comments / 375 articles. Short SQLite
`mode=ro`, `query_only`, explicit read transactions; no application store startup,
migration, network, browser action, provider call or scheduler mutation. SA,
profile and collector stores have separate snapshots, not a cross-store atomic
transaction. Counts are reproducible from the private preview script.

Private directory:
`<maintenance-root>/sa-comment-retention-preview-20261013/`.
Authoritative snapshot: `snapshot-20261013T001334Z/`; the earlier snapshot is a
draft with job-duration diagnostics, not the collector baseline comparison.
Artifacts contain IDs, timestamps, counts and hashes, not comment prose,
authors, cookie/token/header data. `preview.py` has no apply mode.

## Preview 1: Proposed Removal

Boundary: April 1, 2026 00:00 UTC. The proposed 283 are selected by maximum
**comment first insertion** before that boundary. That is not last scan time.
`comments_fetched_at` records usable article-level comment captures; current
writer updates it independently of newly inserted IDs (`_capture_comment_scan`).

| Cohort | Articles | Comments | Signals | Ticker mentions | Candidate mentions |
| --- | ---: | ---: | ---: | ---: | ---: |
| No new IDs and no later scan recorded | 224 | 20,144 | 20,144 | 10,889 | 11,057 |
| No new IDs, but April-July scan recorded | 59 | 9,109 | 9,109 | 4,201 | 5,642 |
| Combined proposed archive | 283 | 29,253 | 29,253 | 15,090 | 16,699 |
| Complement: new IDs since April | 92 | 21,332 | 10,235 | 6,111 | 8,436 |

Examples of the distinction: 9500108 last inserted March 28, last comment scan
April 1; 9500116 last inserted March 29, last scan July 20. Neither can be
described as "never rescanned after March". Selecting only the first cohort
would retain **151 articles / 30,441 comments**, needing a refreshed conversion
preview. The operator selected all 283 articles; the implementation does not
automatically broaden that exact list.

Full article list: `snapshot-20261013T001334Z/removal-articles.csv` (283 rows).
Each row lists URL, publication date, both insertion/scan anchors, comment and
dependency counts, body presence, current pending state and precondition hashes.
All 283 articles currently have bodies, all are proposed to remain; none is
currently repair-pending. Preserve article/body/pick/link/provider-count data.

FK inventory confirms only these database cascades from comments:
`sa_comment_signals.comment_row_id`, then `sa_signal_ticker_mentions` and
`sa_signal_candidate_mentions`. Counted separately, never by a join that
multiplies mentions. Historical research/citation text is not a FK cascade;
do not delete or rewrite it. Archived local comment citations may no longer
resolve to live rows: retain archive location and identifiers in the private
manifest, and disclose that limitation instead of promising seamless reads.

### No-Reacquisition Is A Prerequisite

It is **not true in current code**. `data_access` routine planning independently
hands off repair, reacts to counts/first captures and schedules full/backfill
TTL work. `comment_repair.request_comment_repair` has no age/archive guard;
body enrichment and stale save packets also need a guard. Zero pending today
does not prove safe deletion tomorrow.

The plan adds one durable article archive marker and checks it through the
shared scope decision at planning/claim/save/structure recording. Test quick,
full, backfill, body enrichment, Repair Next, tracking changes, count revisions
and old outbox packets. Keep provider counts, incomplete history and bodies;
never mark deleted comments as fully covered. All these tests must pass on
disposable data before deletion can be authorized.

### Cold Backup Verification

No production deletion has been performed. Before an approved live write,
take a fresh owner-compatible SQLite online backup into a private repo-external
directory (0700/0600), then integrity/foreign-key checks, file SHA-256 and
per-table identity/reference/body hashes. Record path/hash in the approved
manifest; do not label the preview CSV hash as a backup hash. The existing
pre-1a backup is not a substitute for this fresh deletion-time backup.

Keep the cold archive beyond normal single-rollout-backup rotation. Verify it
opens, contains every selected comment/dependency and matches the approved
manifest hashes. Do not build a selective restore tool or restore tests;
needed history will be reacquired through the separately admitted native JSON
path. No automatic whole-DB rollback or overwriting newer bodies. Row deletion
may leave DB file free pages; no immediate disk-shrink claim or production VACUUM.

## Preview 2: Retained Time Conversion

`snapshot-20261013T001334Z/conversion-comments.csv` contains **21,332 rows**:
numeric ID, article/comment ID, unchanged legacy identity date, proposed UTC,
source/reason, first-insert upper bound and current-row fingerprint. Old dates
appear only in this explicit before/after preview, not future reader payloads.

- **21,331 unique valid wall instants**: 18,160 summer (+4h), 3,171 winter (+5h).
  These are IANA-derived offsets, not instructions for fixed shifting.
- **One ambiguous fold**, no future/gap candidates in this retained subset:
  `9500114 / 13aa497ff762ca4baa79`, row 75915,
  `2025-11-02 01:27`; event stays null / `unknown_dst_fold`.
- Historical source is `legacy_et_v1`. Raw label, page observation and browser
  timezone stay NULL because absent evidence cannot be reconstructed from first
  insertion. First insertion is only the upper-bound guard.
- The retained set includes **5,149 March-import rows** without direct native
  validation. Approval must explicitly accept the conversion as an estimate.
- Rechecked previous 25 unique bindings: **25/25 minute agreement** with native
  `createdOn`; zero March/known-relative samples. No wider claim.

Retained identity/relationship fingerprint, seven fields specified in summary:
`38a428381f6d480ca94760a32b52bc20ffcf5b6a7fabf322b838f47c26ff4cb0`.
The proposal changes none of them. This is **not** a completed migration proof:
implementation must replay captures and apply on a private copied DB, compare
actual retained IDs/counts/relationships, then test rollback. Never regenerate
retained IDs from today's hash formula.

Read-only conversion does not establish event semantics for every row. Keep
source provenance, explicit DST/future exceptions and the direct native upgrade
path, without the larger quality/coverage machinery rejected in this revision.

## Article Age And Collector Cost

Current five pending articles are 9500125, 9500127, 9500129, 9500131, 9500132:
103-180 source calendar days old. Proposed 60-day limit would exclude all five
from DOM repair, but retain their existing rows/incomplete status. They are
**not** in the 283-article deletion cohort; deletion and the efficiency limit
solve different problems.

Use completed `acquisition_tasks.receipt.acquisition_duration_ms`, wholly
attributed to Taipei start day, including admission waits. This is the same
definition as the 10.91h baseline; do not substitute `job_runs.duration_ms`.
No crossing-midnight or unfinished/missing-duration attempts in this interval.

| Taipei day | Attempts | Receipt ms | Hours | Remaining if age >60 attempts removed |
| --- | ---: | ---: | ---: | ---: |
| 10/9 | 78 | 39,871,184 | 11.08 | 32.71 min |
| 10/10 | 67 | 36,961,024 | 10.27 | 18.02 min |
| 10/11 | 37 | 19,298,745 | 5.36 | 10.46 min |
| 10/12 | 19 | 7,713,962 | 2.14 | 14.47 min |
| 10/13 through 08:13 only | 8 | 2,406,868 | 0.67 | 9.10 min |

Five large articles since 10/9: **28.01 hours / eight reported new rows**.
9500143: 1.09h / 77 new rows. Age exclusion would also skip 9500126:
5.34min / 18 new rows. Do not frame the limit as cost-free or infer no old
article can have useful new replies. Estimated retained daily repair load in
the observed complete days is about 10-33 minutes, **not** a forecast or cap:
future workload/available time changes, and routine collector work is excluded.
Full per-attempt counterfactual is in `collector-cost-counterfactual.csv`.

### 30-Day Policy Sensitivity

Frozen 50,585 retained rows at 08:13:34, identical reference/cutoff:

| Model of previous input | Old -> recent | Old -> unknown | Remaining old |
| --- | ---: | ---: | ---: |
| Stored identity timestamp treated as UTC | 5 | 2 | 49,038 |
| Display clock treated as Taipei-naive, like scraper text path | 13 | 2 | 49,038 |

This is a row-level sensitivity calculation, **not observed deferred controls**.
Original shape, control placement and parent-context selection were not retained.
Actual old/new control counts on the same frozen DOM fixtures are mandatory
before implementation approval/rollout. Unknown time is never proof of old age;
do not inflate time budget to compensate.

## Other Evidence And Limits

- The 269 paused missing-body IDs all still lack bodies. 231 were first retained
  in October, and 253 have no stored publication instant. Fetch date is not
  publication date: cannot justify blanket abandonment as uniformly old.
  Keep paused; the small ID/date inventory is in `paused-news-body-candidates.csv`.
- No old news conversion was run. Later date-only fallback requires proof of
  the date itself; otherwise unknown remains unknown. Do not reuse the obsolete
  preview parser for a timezone conversion.
- Natural three-stage timing: four large article IDs have one measured attempt
  each, 9500143 has eight. The two-large-articles-times-three criterion is still
  unmet. No additional capture was started to obtain samples.
- 1a boundary acceptance remains pending; no scheduler change, premature
  closeout or deletion of its plan/handoff.

## Verification And Handoff

Private preview checks through the offline runner: **18 passed**, covering
summer/winter, seconds, gap/fold/future/equality, insertion-vs-scan cohorts,
read-only enforcement, CSV/hash/partition/reference-count conservation and the
native-pair comparison. See `preview-tests.xml`; this is not product testing.
Serial repository gates: hygiene **150 passed** (8.68s), unchanged structure
ambiguity/reader baseline **28 passed** (3.12s). Private `hygiene.xml` and
`identity-readers.xml` retain results. Product source/frontend/extension files
are unchanged. No new product mutation, full-backend or frontend result claimed.

SHA-256:

```text
summary.json             d86f92cea5e464fdb5e43720a0d5c4393dd3c87df3d774dfd41751d9dbcb654a
removal-articles.csv     65dedccab34f0b3219a44df92920c5ed0c32fb560631e523b88ae06887826af7
conversion-comments.csv  292977c2e66454e0a71d325a1e666cbf35b784709d0db7cbcf9ec8de1cc798b0
preview.py               5defadf675ffe630ff4c3980c074b434a077bbfea1067c48f5e4bd1ccfe744cf
```

Selected scope: all 283 articles and a configurable 60-day default. Actual
deletion/conversion/default activation still needs a fresh preview/backup and
operator-approved maintenance. The historical counts above are snapshot
evidence, not a substitute for that final preview.
