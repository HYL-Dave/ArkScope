# SA Holding Period and Acquisition Evidence

> Portfolio case identifiers are fictional. Historical counts and operational timestamps are unchanged. Do not use example identifiers to select live records.

Read-only design input, October 14, 2026. Runtime baseline is
`9dcb59a629135ac36f5cf73faa80b41b731d6b02`, schema v11. This report supports the
[holding-period acquisition design](../superpowers/specs/2026-10-14-sa-holding-period-acquisition-design.md),
not a production change. October 15 review additions use source files, retained
private evidence, selected existing backups and bounded production reads below, without a
new live browser run. SQLite reads used URI `mode=ro`, `PRAGMA query_only=ON`
and explicit read transactions. No browser operation, application API call, capture job or
model call was performed for this report.

## Scope and Policy Baseline

The user changed `data_sources.sa_article_acquisition.settings` at
2026-10-14T13:03:33Z: `comment_max_article_age_days=0`. Existing archive restrictions
still exclude 283 articles. The present acquisition projection admits 41 article
targets; it contains ticker-based expansion and is not yet the accepted
holding-period model. Keep these concepts separate from broker holdings.

The 422 retained articles include 91 accepted entry-linked articles and 54
exit-linked articles (59 exit links); active update links are zero. The 91-entry
set includes two webinar articles and is not a validated event-study dataset.
The previously reported 22 archived ticker-linked candidates are not a confirmed
current-period recovery set.

## Period and Association Evidence

The latest rows examined shared a 2026-10-14 13:35Z portfolio observation.
Representative evidence:

| Security and tranche | Current evidence | Closed evidence | Interpretation supported by article/list evidence |
| --- | --- | --- | --- |
| QXAG, selected 2051-10-16 | Current row remains | 2053-10-31 sale | Partial sale, not full exit |
| QXAG, selected 2052-11-15 | Another Current row | No full-exit proof | Simultaneously held additional tranche |
| QXAT, selected 2051-05-15 | Current row remains | 2054-03-11 and 2054-09-08 sales | Partial sales while exposure continues |
| QXAT, selected 2052-10-01 | Current row remains | 2054-03-11 and 2054-09-08 sales | Second simultaneously held tranche |

Article 9500118 describes trimming QXAG's combined position to 10%, retaining
exposure. Article 9500138 describes QXAT partial sales and retained gains after
the two selections. These are local article-body observations, not an assumption
that every Current/Closed combination means the same event.

QXAT article 9500138 is linked as exit to lineages 70 and 71. QXAG 9500118,
QXAV Exit 9500130 and QXAQ Removal 9500106 have no accepted associations in the
examined set. A role correction must distinguish trim/update from complete exit;
the latest percentage weight by itself cannot identify a transaction.

Code boundaries:

- `src/tools/backends/sa_capture_backend.py::apply_sa_refresh`: atomic per-tab
  mark-stale/upsert/meta; not a paired Current/Closed snapshot transaction.
- `src/sa/article_body_recovery.py::_cohorts`: Current takes priority within a
  lineage, but this is not a security-level continuous holding-period model.
- `src/sa/article_acquisition_scope.py::_context`: expands article membership
  when the same security has another Current lineage; this can revive an older
  period's article.
- `src/sa/article_associations.py::pick_articles`: reader roles need a real
  update projection, not just the schema's ability to store that role.
- `src/sa_capture_store.py`: owns pick identities, links, comments and schema;
  existing latest-state tables do not provide a complete historical snapshot log.

Reproduce the core portfolio/link counts without selecting raw portfolio payloads:

```sql
SELECT lineage_id, symbol, picked_date, closed_date, portfolio_status,
       is_stale, last_seen_snapshot
FROM sa_alpha_picks
WHERE symbol IN ('QXAG', 'QXAT')
ORDER BY symbol, picked_date, portfolio_status, closed_date;

SELECT role, COUNT(*) AS links, COUNT(DISTINCT article_id) AS articles
FROM sa_pick_article_links WHERE revoked_at IS NULL GROUP BY role;

SELECT article_id, lineage_id, role, event_anchor_date
FROM sa_pick_article_links
WHERE revoked_at IS NULL
  AND article_id IN ('9500118', '9500138', '9500130', '9500106')
ORDER BY article_id, lineage_id;
```

## Stage 1 Review Verification, October 15

Independent read-only checks around `2026-10-14T23:50:53Z` through `23:54Z`
(October 15 07:50-07:54 Taipei). No browser, new capture, backup, migration or
settings write. Each SQLite connection used URI `mode=ro`, `query_only=ON`
and an explicit read transaction. The profile check selected only identity
links/bindings, not credentials or unrelated settings.

### Current Weights and Their Limit

Five retained deployment backups plus the live observation below were checked.
These are **not** claimed to be the exact six daily snapshots used by Opus:
the October 10 snapshot was not independently located/reproduced in this batch.

| Current observation UTC | Rows | Sum (%) | Minimum (%) | Single-row omissions passing the proposed sum gate |
| --- | ---: | ---: | ---: | ---: |
| 2026-10-09 07:31:18 | 54 | 100.00 | 0.25 | 0 |
| 2026-10-11 07:14:18 | 54 | 100.02 | 0.25 | 0 |
| 2026-10-12 09:57:09 | 54 | 100.02 | 0.25 | 0 |
| 2026-10-12 22:10:01 | 54 | 99.99 | 0.25 | 0 |
| 2026-10-14 01:38:31 | 54 | 99.99 | 0.25 | 0 |
| 2026-10-14 23:35:13 (live) | 54 | 99.99 | 0.23 | 0 |

The five unchanged source files, relative to `<maintenance-root>/`:

- `settings-health-20261009/cutover-acd2e502/backup-20261009T080305Z/data/sa_capture.db`
- `sa-dom-structure-rollout-20261011/backup/sa_capture.db`
- `ibkr-sa-publication-rollout-20261012/backup/sa_capture.db`
- `sa-relative-day-rollout-20261013/backup-20261012T222840725337Z/sa_capture.db`
- `sa-comment-time-1b-cutover-20261014T013443Z/cold/sa_capture.db`

Selected fields only: lineage ID, symbol, picked date, holding_pct and
last_seen_snapshot, for `portfolio_status='current' AND is_stale=0`. Sum with
`Decimal(str(holding_pct))`, not rounded binary floating point. Live weights
have no nulls. In each archived sample, test `abs(total - each_weight - 100)
<= Decimal('0.1')`; none passes. The live minimum 0.23 and total 99.99 also
exclude every single observed-row omission from that sum range.

The code stores the page percentage directly: `scrape.js::parsePct` removes
commas and parses the percent number; it does not renormalize displayed rows.
The source supports using the sum as an empirical admission check, with minimum
weight only diagnostic, avoiding a new total/end-marker dependency. It does
**not** prove unseen rows cannot be
smaller than those already observed. Verified synthetic counterexample:

```text
True portfolio: 49 rows * 2% + 1.95% + 0.05% = 100.00%
Scraped portfolio omits the 0.05% row:
  sum = 99.95%, observed minimum = 1.95%
  abs(sum - 100) <= 0.1 and observed minimum > 0.2 both pass.
```

This is an arithmetic limitation, not evidence that current SA data actually
contain that omission. Call the policy `current_weight_v1`, retain compatible
Closed evidence for exits, and report rather than conceal its operating limit.
An all-cash portfolio or changed weight format requires policy review; do not
widen the sum tolerance automatically. Small/zero holdings are permitted within
that sum rule, including the Scheduled evidence below.

Skipped rows need two fixes in the later implementation plan: the main loop's
`symbolIndex < 0` continue, and the role-row fallback in `collectCandidateRows`,
which filters by `findSymbolIndex` before the main loop sees those rows.
Count candidate data rows before both losses; distinguish headers from data
without requiring a successful ticker parse.

### Historical Date Union

The live table has 122 rows, 119 non-stale rows, 98 non-stale symbols and 107
non-stale lineages. Group each lineage's dated records, treating any Current
row as an open interval, otherwise taking its maximum Closed date. Union
overlapping intervals by symbol for this inventory check; no undocumented alias
is introduced. All date strings parsed as ISO calendar dates, with zero missing
or reversed endpoints in the non-stale inventory.

Result: **99 periods, 48 Current and 51 Closed; 50 symbols wholly Closed**.
This date-only reconstruction does not certify all profile identity bindings.
Only QXAK has two periods:

| Symbol / lineage | Picked date | Last Closed date / interval end |
| --- | --- | --- |
| QXAK / 38 | 2052-05-01 | 2053-08-25 |
| QXAK / 39 | 2054-02-17 | Open |

QXBA's stale Current last-seen instant converts to Eastern 2054-08-18, equal
to its last Closed date. QXAV similarly matches 2054-06-02. These are calendar-day
corroborations, not proof of the precise intraday exit time. Neither has a
later known Current day contradicting the reconstructed exit.

Minimal input query for the union (then parse dates and merge intervals):

```sql
SELECT lineage_id, symbol, picked_date,
       MAX(portfolio_status = 'current') AS has_current,
       MAX(CASE WHEN portfolio_status = 'closed' THEN closed_date END) AS last_sale
FROM sa_alpha_picks
WHERE is_stale = 0
GROUP BY lineage_id, symbol, picked_date;
```

For `has_current`, use an open end; otherwise use `last_sale`. Sort by picked
date, extend the current interval while the next start is no later than its end,
and open a new period only across a strict gap. Live transitions additionally
check already admitted Current evidence and retain previously observed Closed
sales even if a later bounded Closed page omits them. Reconstructed source/date
precision must not be confused with knowledge available at those historical dates.

### Exit Links and Rename Authority

There are 59 active exit links. The following seven have a non-stale Current
row for the same lineage; all seven were independently reproduced:

| Link | Lineage / symbol | Article | Event date | Source | Proposed handling |
| ---: | --- | --- | --- | --- | --- |
| 4 | 70 / QXAT | 9500123 | 2054-03-11 | auto | update/trim preview |
| 5 | 71 / QXAT | 9500123 | 2054-03-11 | auto | update/trim preview |
| 122 | 70 / QXAT | 9500138 | 2054-09-08 | auto | update/trim preview |
| 123 | 71 / QXAT | 9500138 | 2054-09-08 | auto | update/trim preview |
| 125 | 2 / QXAB | 9500134 | 2054-07-17 | auto | update/trim preview |
| 126 | 16 / QXAF | 9500120 | 2053-12-17 | auto | update/trim preview |
| 117 | 2 / QXAB | 9500121 | 2054-01-20 | user | Preserve and show conflict; operator decides |

The SQL filter is `revoked_at IS NULL AND role='exit'` with `EXISTS` on
`sa_alpha_picks` matching lineage, `is_stale=0`, `portfolio_status='current'`.
It compares the same tranche, not merely the same ticker in another period.

Opus's October 16 review of `2f57ae20` additionally identified three historical
trims in periods that are now closed: QXAW `9500111` (2053-02-18), QXAV `9500117`
(2053-10-29), QXAX `9500103` (2052-03-19). The full correction preview therefore
contains **nine automatic links plus one manual conflict**, not just the
Current-lineage subset above. This follow-up is reviewer-supplied evidence;
the offline correction task does not reopen formal databases.

The same review supplies QXAR's October 15 Current cells:
`["QXAR","10/15/2054","Scheduled","Energy","STRONG BUY","0.00%",""]`.
A minimum-weight threshold rejects this normal selection-day row. The rule
retains total 100 +/- 0.1, finite/non-null/nonnegative weights and zero skipped
rows; there is no minimum holding size. The synthetic real-scraper fixture uses
these cells, without copying retained article bodies or production databases.

QXAO lineage 49 is stale; QXAM lineage 42 is non-stale. Both have picked date
2052-12-16 and Closed date 2054-02-02. Neither has an active article link.
The current `profile_state.db` has **zero** `ticker_identity_links` rows for
QXAO/QXAM (including reversed rows); only QXAM 42 has a current tracking binding.
Thus the claimed economic rename case is a valid test/review requirement, but
the existing profile authority does not already provide its applied mapping.
Do not silently hardcode it. The plan tests admitted rename evidence and missing
authority separately; preview proposes the alias while preserving all row IDs.
Excluding stale QXAO already avoids double-counting the 99-period inventory.

### Checks and Time Cutoff

The review Python executable reports SQLite 3.37.2, WAL mode, source ID ending
`...d5dalt1`; its vendor backport status was not inspected. Add integrity_check
and foreign_key_check before/after copy migration/application/replay. A failure
must stop, not trigger automatic REINDEX or repair. No full formal-store integrity
scan or copy mutation was performed in this documentation-only turn.

The official [SQLite WAL documentation](https://www.sqlite.org/wal.html) and
[3.51.3 release](https://www.sqlite.org/releaselog/3_51_3.html) identify the rare
concurrent-write/checkpoint WAL-reset corruption issue and upstream fix. This
does not establish that a local index is corrupt or identify the cause of any
previous incident; integrity checks are not an engine fix. Engine/version
qualification remains separate, with no automatic upgrade in this plan.

A fresh news bucket query gives October 13 Eastern 304 rows (06-09 hours:
27/26/33/35; 19-23: 1/2/0/0/0) and October 14 Eastern 275 rows so far (06-09:
20/22/26/34; 19:00 hour currently 2). At this observation cutoff Eastern time
is October 14 19:50-19:54: its 20-23 hours have not happened. Therefore only
October 13 is a completed Eastern calendar day, not two completed days.
The older 484-row observation below remains a correctly dated earlier sample.
No absent future bucket is admitted as zero news for Auto training.

## Collector Occupancy

Window: 2026-10-13T16:00:00Z through 2026-10-14T15:17:18.304665Z,
equivalent to October 14 00:00 through 23:17 Taipei. Count completed acquisition
receipts whose payload start lies inside that half-open window. Sum
`receipt.acquisition_duration_ms`, not queue wait or entire job-run duration.
Cross-midnight attempts finishing inside this sample but starting before it: 0.
An unfinished attempt is not represented by a completed receipt.

| Operation | Receipts | Collector minutes | Median seconds | Maximum seconds |
| --- | ---: | ---: | ---: | ---: |
| Market news | 87 | 56.91 | 36.09 | 143.67 |
| Alpha Picks sync | 22 | 19.77 | 54.12 | 64.89 |
| Comment repair | 30 | 153.57 | 125.71 | 634.37 |
| Total | 139 | 230.24 | Not applicable | Not applicable |

Totals are rounded after summing raw milliseconds; rounded category values
can differ from the rounded total by 0.01 minute.

Opus reported 88 news jobs/56 minutes. Different observation cutoffs and
job-versus-acquisition units need not have identical counts. The reproducible
receipt definition above is the basis for this design's cost model.

| Repair article | Attempts | Collector minutes | Receipt-reported net-new rows |
| --- | ---: | ---: | ---: |
| 9500125 | 1 | 10.20 | 0 |
| 9500127 | 1 | 10.46 | 0 |
| 9500129 | 1 | 10.37 | 0 |
| 9500131 | 1 | 10.57 | 0 |
| 9500132 | 5 | 51.07 | 1 |
| 9500135 | 2 | 18.32 | 5 |
| 9500140 | 3 | 10.37 | 4 |
| 9500143 | 16 | 32.22 | 33 |

The first five articles used 92.67 minutes in aggregate (sum raw milliseconds
before rounding), with one reported new row. All repairs reported 43 new rows.
These are newly stored rows, not proof that every one was newly published.

After the 21:03 age-zero setting change, five completed repairs used 33.59
minutes, two Alpha Picks syncs 1.77 minutes, and nine news acquisitions 10.33
minutes. This short mixed-policy sample cannot estimate a stable daily increase
or reduction. Use a later full-day natural baseline for that comparison.

Read-only reproduction on `sa_company_refresh.db` (bind the window above):

```sql
SELECT json_extract(payload, '$.operation') AS operation,
       json_extract(payload, '$.started_at') AS started_at,
       finished_at,
       json_extract(receipt, '$.acquisition_duration_ms') AS duration_ms,
       json_extract(payload, '$.result.comment_repair.article_id') AS article_id,
       json_extract(payload, '$.result.comment_repair.net_new_comments') AS new_rows
FROM acquisition_tasks
WHERE receipt IS NOT NULL AND finished_at >= :window_start_epoch;
```

Parse offset timestamps as instants before grouping. Include only starts in the
half-open window; list pre-window starts separately. Keep payload token/client
fields out of the output. For a later rerun, also fence `finished_at` to the
recorded observation cutoff so attempts completed afterward do not enter the
original sample.

## Article and News Cadence Evidence

Existing private read-only result:
`<maintenance-root>/sa-cadence-analysis-20261014/evidence-20261014T124704Z.json`,
produced at 20:47 Taipei, before the age-zero setting change. Its query definitions
are recorded in that file; `analyze.py` in the same directory is the original
analysis. Do not rerun it against its existing output name or overwrite evidence.

- Retained inventory: 422 articles, 2022-04-30 through 2026-10-09, maximum two
  articles per date. This is local inventory, not proof of complete SA history.
- Last 90 complete Eastern calendar days: 24 articles on 21 days.
- Last 180 complete Eastern calendar days: 53 articles on 47 days.
- Seventeen 2026 Stock Buy title samples fit the publisher's trading-day rule
  per Opus's calendar check. Other entry-linked article types include webinars;
  a weekday-only rule has holiday exceptions and cannot substitute for NYSE days.
- The 489 corrected detail-time news samples had observed rolling peaks of
  16 in 15 minutes and 44 in 60 minutes. They are observed lower bounds from a
  short retained sample, not safe list-capacity or peak-arrival guarantees.

The present 41 admitted article targets yield an illustrative 129 daily checks
using the latest directly linked tranche's entry-date band as a sizing proxy:
39 older articles at three/day and two at six/day.
This is neither the final focus/period inventory nor the actual number of pages
visited by today's combined two-minute sync. Roles, archive recovery, Closed
periods and boosts must be included in the future shadow-schedule preview.

## News Auto Follow-up Evidence

Independent bounded read at `2026-10-14T16:17:41Z` (October 15 00:17 Taipei),
from the production `sa_capture.db` using a read-only transaction. Filter to
`published_source='detail_time'`, `published_precision='timestamp'`, then convert
offset-bearing timestamps to America/New_York and include publication dates
October 13-14. No titles, bodies, raw responses or credentials were read.

The result reproduces Opus's 484 rows: 304 on October 13 and 180 on October 14.
The latter Eastern day is only observed through roughly midday; latest
`fetched_at` in this sample is `2026-10-14T16:05:17+00:00`.

| Eastern clock-hour bucket | Rows across the sample | Existing weekday Auto interval |
| --- | ---: | ---: |
| 06 | 47 | 60 min |
| 07 | 48 | 60 min |
| 08 | 59 | 60 min |
| 09 | 69 | 60 min |
| 10 | 36 | 60 min |
| 16 | 32 | 15 min |
| 19 | 1 | 5 min |
| 20 | 2 | 5 min |
| 21-23 | 0 observed in each bucket | 5 min |

These are **combined counts by clock hour**, not per-day hourly rates. The
47-69 range corresponds to `[06:00, 10:00)`, not the entire 10:00 hour as well.
Unequal observation coverage means dividing all buckets by two would also be
wrong. Zero observed rows do not prove full source coverage or zero publication.
The two-day sample supports rejecting the old profile, not training a new one.

Reproduction selects a bounded UTC superset, validates timezone-bearing values
and groups them in Python with `ZoneInfo('America/New_York')`:

```sql
SELECT published_at, fetched_at, published_observed_at
FROM sa_market_news
WHERE published_source = 'detail_time' AND published_precision = 'timestamp'
  AND published_at >= '2026-10-13T00:00:00'
  AND published_at < '2026-10-15T23:59:59';
```

For an exact later replay, use an immutable copy at the observation cutoff;
live rows can subsequently be added or upgraded. This turn did not create or
change a backup, export full rows or rerun historical corrections.

`git log -S MARKET_NEWS_AUTO_SYNC_WINDOWS_ET` traces the active window table to
`3df781adcb6d98e839acc9bc8ef8da615acb51d6`, April 23, "density-driven market news
auto-sync". That commit's analysis selected `COALESCE(published_at,fetched_at)`
and converted it to Eastern buckets without today's publication-source quality
filter. The already verified [source-time audit](SA_TIMEZONE_AUDIT_20261012.md)
establishes the old browser/Eastern timestamp error. Together these support the
contaminated-profile diagnosis; they do not justify rotating a replacement by
12 hours through DST or treating every original training bucket as reproduced.

Opus reports the installed extension is using fixed 15 minutes, not Auto. This
turn did not reconnect to the browser to independently export its preferences;
no interval or setting was changed. Fixed mode does not use the Auto windows.

The illustrative replacement's 81 starts/day is `6*60/10 + 9*60/60 + 9*60/15`,
compared with `24*60/15 = 96`. It ignores retries, continuations, adaptive changes
and 23/25-hour days. Actual collector savings remain unmeasured. The new design
requires at least four weeks of reliable timestamps **and coverage evidence**,
with incomplete hours/outages excluded from zero-rate training evidence.

## Native Index Evidence and Limits

Reviewed private evidence remains at
`<maintenance-root>/sa-native-index-validation-20261011`.
The separate `40a240bc` design at worktree `80d7` records the October 12 passive
counts; this design does not change or deploy that branch.

| Article | Index/displayed | Roots/replies | Replies at least seven days after root |
| --- | --- | --- | --- |
| 9500129 | 1,120 / 1,120 | 225 / 895 | 49 / 895, across seven roots |
| 9500126 | 129 / 129 | 37 / 92 | 0 / 92 |

Two loads at least a day apart had identical ID and relation fingerprints and
zero invalid/duplicate/dangling entries. Native IDs were not found in the sampled
DOM; content-to-DOM matching had 31 unique matches, three ambiguous and 17
unmatched. A previous partial full DOM pilot captured 1,096/1,120 and used about
610 seconds/298 expansions. It is a cost comparator, not native-incremental
acceptance or proof that all local/native mappings are known.

The user confirmed that new replies stay under older roots and may be hidden
behind See More Replies. The index can locate a new reply's root only if its
whole shape/completeness is admitted. A known root or unchanged total cannot
establish absence of new replies. Editing stability of native IDs is still
unverified. No new live observation was made in this design batch.

Distinct successful probe timings, excluding duplicate attempt/result copies:

| Article | October 11 baseline | October 12 follow-up | October 12 reply-age probe |
| --- | ---: | ---: | ---: |
| 9500129 | 3,570 ms | 5,528 ms | 4,526 ms |
| 9500126 | 3,532 ms | 3,519 ms | 3,518 ms |

These are the `elapsed_ms` values in `<article>-baseline.json`,
`<article>-follow-up.json` and `<article>-reply-age-counts.json` in the directory
above. The first two expose `index.item_count` and
`index_count_matches_display`; the last exposes `statistics.index_items` and
`index_matches_display`. Only print these summaries, not the private ID
fingerprint sets. The large article matched 1,120 entries in each successful
capture, so Opus's approximate 3.6-second example is supported.

The retained `reply-age-counts.cjs` starts its timer on Chrome debugging-socket
open, attaches to an existing page, reloads it, waits/polls for the response,
then waits 1.5 seconds before reading the displayed total. It stops before
detach/cleanup. These are not pure network timings, Firefox `filterResponseData`
measurements or full collector acquisition receipts; connection-approval waiting,
native persistence and the full ownership lifecycle are not measured together.
Use them as evidence for feasibility, not a certified 3.6-second scheduling cost.

## Review Contract Inventory

Source verification for the October 15 design revision:

- `src/sa/article_acquisition_settings.py` defines exactly 18 backend fields
  under `data_sources.sa_article_acquisition.settings`; its model rejects extras.
  The design migration table names each field, including zero semantics and
  user-selected values that must not revert to defaults.
- `extensions/sa_alpha_picks/background.js` owns separate enabled/interval/revision
  keys for Alpha Picks and news. AP allows 15/30/60 minutes; news allows 5/15/60
  or Auto with a five-minute heartbeat and fixed Eastern-time windows. These
  are live local schedulers, not merely popup display options. AP enable also
  gates automatic repair; repair interval zero disables automatic repair.
- `comment_repair.js`, `article_body_recovery.js`, `company_refresh.js` and
  `popup.js` distinguish acquisition intent from pending recovery, financial
  refresh, telemetry and presentation state. The design retains those out-of-scope
  owners rather than deleting their state as if it were an unused interval.
- Both extension manifests currently use MV3 and permissions `alarms`, `scripting`,
  `nativeMessaging`, `tabs`, `storage`, with only the SA host. Firefox response
  observation is not installed by this design. [MDN's filter contract](https://developer.mozilla.org/en-US/docs/Mozilla/Add-ons/WebExtensions/API/webRequest/filterResponseData)
  requires webRequest, blocking and MV3 response-filter permissions; its stream
  must be forwarded and closed/disconnected. [MDN's MAIN world contract](https://developer.mozilla.org/en-US/docs/Mozilla/Add-ons/WebExtensions/API/scripting/ExecutionWorld)
  explains page visibility/interference, so a page hook is not an isolated or
  risk-free alternative. The recommendation remains conditional on Firefox tests.
- `src/sa/extension_run_protocol.py` currently permits a healthy anchor only
  for complete `alpha_picks_sync`/`market_news_sync` with required noncomment
  phases complete and no backlog. Expected comment exclusions no longer veto
  that eligibility. `src/service/job_runs_store.py`, `sa_extension_health.py`
  and `sa_market_news_health.py` consume these signals. Splitting operations
  therefore requires a deliberate per-kind contract, not renaming jobs alone.
- `src/tools/sa_tools.py` and `src/sa/article_associations.py` are read-contract
  owners; `src/auth_drivers/claude_code_sdk_driver.py::build_ark_mcp_server`
  bridges registered reads to in-process MCP. A separately exposed external MCP
  server is still a priority-map proposal, not a verified deployed interface.
- `tests/test_retained_research_reads.py::test_default_long_comment_page_fits_native_insertion_budget`
  uses real OpenAI/Anthropic invocation adapters, checks exclusion variants,
  preserves the 2,000-character default body and requires 256 characters of
  default-envelope headroom. Extend this coverage to new period/update data and
  the SDK MCP wrapper; do not replace it with a DAL-only length assertion.

This inventory is source inspection, not a new runtime or regression-test pass.

## Feature and Research Readiness

`src/sa/comment_signal_backfill.py::run_backfill` already implements local-rule
extraction, with `CommentSignalExtractor`, batched owner writes and no required
model call. The service job is explicit; comment ingestion does not enqueue it.
Pending work is currently keyed by missing rule-version output, not a durable
content-hash dirty queue. New-row/content-edit automation therefore needs owner
enqueue and replay tests, not merely calling the extractor inside each save.
The first-stage proposal does not add vote/universe invalidation versions:
likes use periodic batch rescoring; rule/association corrections use scoped
local recomputation, preserving existing rule-version provenance.

Read-only price sampling from `data/market_data.db`:

| Ticker | Bars | Interval | First bar | Last bar |
| --- | ---: | --- | --- | --- |
| QXAG | 17,717 | 15min | 2024-01-02 14:30Z | 2026-10-13 19:45Z |
| QXAT | 17,717 | 15min | 2024-01-02 14:30Z | 2026-10-13 19:45Z |
| SPY | 17,574 | 15min | 2024-01-02 14:30Z | 2026-10-13 19:45Z |
| QQQ | 17,574 | 15min | 2024-01-02 14:30Z | 2026-10-13 19:45Z |

`prices` contains ticker, datetime, interval, OHLC and volume, without adjustment
or observation provenance in that table. Other qualified observation stores
must be checked before concluding no such data exist elsewhere. The IBKR source
has an adjusted-history method, but its existence does not certify these rows.
Existing earnings readers already distinguish uncertified daily-close/adjustment
coverage. Consequently, 2023 entry events and total-return comparisons are not
ready merely because a price tool exists.

```sql
SELECT ticker, interval, COUNT(*) AS bars,
       MIN(datetime) AS first_bar, MAX(datetime) AS last_bar
FROM prices WHERE ticker IN ('QXAG', 'QXAT', 'SPY', 'QQQ')
GROUP BY ticker, interval ORDER BY ticker, interval;

PRAGMA table_info(prices);
```

No raw article/comment text, authors, credentials or portfolio weights are
included in this report. No production writes, cleanup or feature extraction
were performed.
