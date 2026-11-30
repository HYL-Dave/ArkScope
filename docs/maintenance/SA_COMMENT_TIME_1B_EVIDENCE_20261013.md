# SA Comment Time: 1b Evidence

> Portfolio case identifiers are fictional. Historical counts and operational timestamps are unchanged. Do not use example identifiers to select live records.

Status: read-only evidence and implementation-plan candidate for Opus. No
product code, migration, historical repair, provider request or settings change
was performed for this report. Production remains `80844773`, schema v10.

## Evidence Boundary

Snapshot: October 13, 2026, 07:25:50-07:25:51 Asia/Taipei. One SQLite
`mode=ro`, `query_only` transaction over `sa_capture.db`; 50,578 retained
comment rows in 375 articles. `fetched_at` is **first insertion**, not the
observation time of the currently stored date label. The writer does not update
it on conflict. The table has no original time label, attribute, browser zone,
or time-specific observation. A later structural observation is not a substitute.

Private evidence directory:
`<maintenance-root>/sa-comment-time-1b-evidence-20261013/`.
`audit.py` produces counts, time-only pairs and fingerprints, not comment prose
or authors; `audit-20261012T232551Z.json` is this snapshot. It has no apply mode
and is not a historical row-repair preview. `probe.cjs` runs the unchanged
deployed scraper on synthetic HTML locally, not against SA.

## Source Shapes

The stored shape is 50,578/50,578 offset ISO strings ending in `+00:00`, all
with zero seconds/fraction. This **does not establish** that SA supplied UTC,
nor that every original input was a minute-only label. Normalization has
destroyed the distinctions requested for a full-table shape census.

| Source shape supported by current code | Current interpretation | Retained evidence count |
| --- | --- | --- |
| `time[datetime]` with `Z` or numeric offset | `Date.parse`, convert to browser-local clock, serialize without offset; native then labels it UTC | Original-attribute count unavailable |
| `time[datetime]` without offset | Browser-local `Date.parse`, serialize local clock; native labels it UTC | Count unavailable |
| Date-only `datetime` | JS date-only parsing followed by local serialization; may change the calendar date | Count unavailable; not evidence of an event at midnight |
| English absolute text, e.g. `Aug 25, 2026, 9:38 AM` | Browser-local parsing of the displayed wall clock; native labels it UTC | 23/23 **selected retained DOM samples**, not 23/50,578 representative rows |
| ISO or numeric M/D/Y header text | `Date.parse`, then the same local serialization | Count unavailable |
| `Today` / `Yesterday`, with optional comma and AM/PM | Browser's current calendar day, `setDate(-1)` for Yesterday, displayed clock applied | Branch exists; original-label count and SA calendar semantics unavailable |

Extraction priority is the first usable header `time[datetime]`, then its text,
then matching header spans/links/divs. Elements inside or containing comment
body prose are excluded. The retained DOM inspector selected early rows and
new structural shapes: 11 date samples from 50 inspected rows in 9500126,
12 from 60 in 9500129. It did not census every date attribute, so these text
samples do not prove there were no offset attributes. Zero retained relative
samples is not a measured zero occurrence rate.

## Offset Loss: Reproduced

The local probe exercised 12 shapes under Taipei, UTC and New York: 36 vectors,
six explicit self-checks. For the same synthetic attribute
`2026-08-25T09:38:04-04:00`:

| Browser zone | Current scraper `comment_date` | Native stored interpretation |
| --- | --- | --- |
| Asia/Taipei | `2026-08-25T21:38:04` | `2026-08-25T21:38:04+00:00` |
| UTC | `2026-08-25T13:38:04` | `2026-08-25T13:38:04+00:00` |
| America/New_York | `2026-08-25T09:38:04` | `2026-08-25T09:38:04+00:00` |

The correct instant is `2026-08-25T13:38:04Z`. The code defect is proven;
its live incidence is not. It is a different path from absolute Eastern text
being four hours early. Do not apply one correction to both based only on the
stored `+00:00` suffix. The original identity path must remain unchanged while
the event-time path preserves the attribute's offset and seconds.

## Relative-Day Evidence

The diagnostic below groups **first fetches since 2026-09-01T00:00:00Z** by
Taipei clock. Minutes are first fetch minus stored date. The hypothesis column
reinterprets the same stored clock as New York with `zoneinfo`; it is not
permission to repair those rows.

| First-fetch group | Rows | Stored lag minimum / median (min) | NY hypothesis minimum / median (min) | Hypothesis lag 0-90 min |
| --- | ---: | ---: | ---: | ---: |
| Taipei 00:00-11:59 | 3,698 | 240.733 / 51,179.633 | 0.733 / 50,939.633 | 877 |
| Taipei 12:00-23:59 | 1,361 | 241.133 / 2,197.233 | 1.133 / 1,957.233 | 433 |
| Combined | 5,059 | 240.733 / 17,730.650 | 0.733 / 17,490.650 | 1,310 |

Neither group has a stored lag below four hours. Both have near-immediate
examples after the Eastern reinterpretation, but the large medians are dominated
by old comments first obtained during backfill. Selecting by the **stored date**
since September instead gives 2,740 rows, with morning/afternoon medians
345.400/346.583 minutes (105.400/106.583 under the hypothesis). These are
different denominators; neither identifies which rows originally said Today
or Yesterday. A delay distribution cannot distinguish a real old comment,
calendar-day error and a late backfill without the original label/observation.

Retained content/index evidence uniquely matches 25 comments in 9500129 by
author and complete normalized text, without using date as a matching key.
All 25 rule-derived Eastern minutes equal their explicit-offset `createdOn`
minutes. For example, local ID `c21367a7294d189f3024` has identity date
`2026-08-25T09:38:00+00:00`; native ID `103370175` has
`2026-08-25T09:38:04.000-04:00`. All 25 concern June-August dates; their original
input-kind provenance was not retained. None proves the relative-label rule or
the March import.

**Decision for review:** the calendar remains directly unverified, but the
revised plan adopts browser-calendar/Eastern-clock provisionally at the
operator/Opus's requested reversible tradeoff. Preserve raw label, observation
and browser zone; require at least 30 uniquely paired relative/absolute
witnesses, including Taipei morning. These statistics do not prove that rule.
No new live observation is requested or scheduled by this report.

The March first-fetch cohort is 34,402 rows (minimum lag 1,723.017 minutes).
It remains separately unverified. Two retained clocks are ambiguous folds:
`9500108/010e4d02b095ead38b0d` at 2024-11-03 01:24 and
`9500114/13aa497ff762ca4baa79` at 2025-11-02 01:27. Both possible instants
precede first fetch; that guard cannot choose one. Gaps/folds stay unknown
unless explicit-offset evidence disambiguates them.

## Identity Inputs And Proof Baseline

1. Scraper: author string + `:` + the **existing** serialized date (or empty)
   + `:` + normalized body `substring(0,100)`. JS hashes UTF-16 code units with
   its signed 32-bit rolling hash, takes `Math.abs`, base36, prefixes `syn_`.
   No article ID at this stage. The author's 200-character output truncation
   happens after this hash. Body whitespace normalization remains unchanged.
2. Native: dedupe uses normalized lowercase author/full text and compatible
   dates; canonical date preserves aware instants in UTC, assigns UTC to naive
   input, and preserves invalid strings. Missing or `syn_` IDs become the
   first 20 hex characters of SHA-256 over UTF-8
   `article_id:commenter:canonical_date:comment_text[:100]`; without a date,
   `article_id:commenter:comment_text[:100]`. Existing non-synthetic IDs survive.
3. Store: exact IDs or uniquely compatible retained author/text/date signatures
   select the existing ID. Parent/root/addressee references are remapped. The
   corrected event time must not enter either compatibility pass or hash.

Only 20,105 retained IDs reproduce today's native formula from today's row
fields; 30,473 do not. This audit does not diagnose why, and these are **not**
rows to rename or deduplicate. The proof must compare retained identities,
not regenerate a supposedly correct primary key for every row.

Ordered fingerprint of `(id, article_id, comment_id, comment_date,
parent_comment_id, root_comment_id, addressed_comment_id)` over all 50,578 rows:
`b4a44ae2711a64fee9a2227bb1f693e8a1e8b57c461dd6e5374af05e3737ab74`.
Related tables: 39,488 comment signals, 21,201 ticker mentions, 25,135 candidate
mentions; their full ordered hashes are in the private audit. Migration/replay
proofs will run on an isolated copy and compare these fields and dependent
tables, including foreign keys. This report does not perform a migration.

## Reader Impact

`comment_capture.js` currently classifies the naive browser-local date for its
30-day policy; native stores a different UTC interpretation. Python's strict
`comment_scope.validate_policy` accepts only
`displayed_date_browser_local_if_unzoned`. Both producer and validator must
move together while accepting old queued receipts as legacy evidence.

`article_reader`, backend/DAL detail reads, high-value comment queries and the
digest/focus readers currently expose/order/filter `comment_date`. The evidence
packet reduces it to a bare `date`. OpenAI, Anthropic, ChatGPT and Claude MCP
routes share these tool results; changing only the SQL writer is insufficient.
The plan names those consumers and requires no temporal fallback to legacy
values. The revised plan converts approved retained rows before activating
new-only readers; it does not hide all legacy history or add coverage counters.

## 1a Natural Acceptance Checkpoint

At 07:31 Taipei: 35368 and 35370 succeeded; 35369 failed at `list_navigation`
with `list_navigation_failed`, before scraping/storage, and the next scheduled
run recovered. This is not a date-parse failure and is not counted as success.
Collector idle, no recovery/unfinished acquisition; receipt error counts
`protocol_invalid`, `invalid_extension_event`, `collector_recovery_required`
are zero. No manual run or retry was issued.

Current retained post-reload relative-card/detail pairs: **53/53 same minute**,
zero rolling-title hints or mismatches. Cards are reconstructed from their raw
label/observation/browser zone using the deployed rule and compared to protected
detail publication times. These are distinct news IDs, not 53
independent synchronization runs or a midnight-crossing proof. Five first-fetch
timestamp rows have median stored publication lag 14.783 minutes, no future
instants. There is still only one distinct card-only row observed after reload,
4652101; it is an old row naturally corrected, not a new card-only first fetch.

At 07:30: schema v10, 47,017 news rows, 86 detail_time rows; the original 81
detail rows' ID/time hash is unchanged, as are eight profile table baselines,
backend schedule configuration and backend process. Browser-local schedule
settings were not independently re-read this session.

The other 28 original wrong-day card rows remain unchanged and have no
post-reload card observation. Reserve these IDs for the later preview, not
deletion or immediate correction:

```text
4651979 4651985 4652072 4652073 4652080 4652081 4652082
4652087 4652088 4652089 4652090 4652091 4652092 4652093
4652097 4652099 4652100 4652102 4652107 4652109 4652110
4652112 4652114 4652115 4652116 4652117 4652118 4652119
```

Still pending natural evidence: both midnight boundaries, genuinely new
card-only rows during Taipei morning, absolute-date pairs if observed, and the
November 1 DST recheck. `publication_reason` is not durably retained, so no
reason-distribution claim can be made from its absence. Obsolete 1a plan/handoff
deletion and priority-map closeout wait for acceptance. The operator's later
request authorizes the two [comment retention/conversion previews](SA_COMMENT_RETENTION_PREVIEW_20261013.md),
not writes. News repair, 492-row/269-body work and native-incremental edits stay paused.

Next review artifact: [1b implementation plan](../superpowers/plans/2026-10-13-sa-comment-time-1b.md).

## Verification Of This Delivery

- Offline runner, serial: repository/suite hygiene **150 passed**; unchanged
  structure ambiguity/read baseline **28 passed**. XML is retained privately.
- Local unchanged-scraper probe: 36 synthetic vectors, six explicit checks.
  Separate evidence arithmetic/count checks pass, including summer/winter,
  gap/fold and cohort partition checks. Neither script calls a provider.
- This is a documentation-only candidate. No 1b implementation, migration,
  regression fix, mutation result or full-backend pass is claimed.
- Snapshot JSON SHA-256:
  `892980eca7f65b9cd893150f7fc5a06c7f4f1d697280583a64141e4e45a297d9`.
- Synthetic probe output SHA-256:
  `6b49607bdb452c5182cbe05630ba309daa654896f0c966a67ea29a4aabf046d4`.
