# SA Comment Incremental Collection And Low-frequency Deep Scans

> Portfolio case identifiers are fictional. Historical counts and operational timestamps are unchanged. Do not use example identifiers to select live records.

November 27 backlog note: use the [October 12 two-stage design](2026-10-12-sa-comment-native-incremental-design.md)
for the later proposal. Bounded DOM collection is the shared first stage;
the Firefox-only response index is a separate, deferred option. Retaining
the design does not enable either stage, new permissions, or a backfill.

Status: design direction approved by Opus on October 11. Authorized next slice:
DOM thread-structure capture and a 1-2 article pilot. Full backfill and enabling
incremental collection await pilot results and further review.
Base: `a23147c5`. No capture behavior, settings, production records or schedules
change in this batch. The [reliability closeout](../../maintenance/SA_REPAIR_RELIABILITY_CLOSEOUT_20261011.md)
is accepted independently of this efficiency proposal.

## Goal And Alternatives

Keep recent discussion useful without traversing thousands of old replies on
every attempt. Bound routine work and the aggregate deep-scan admission budget;
keep old coverage gaps visible instead of renaming them complete.

Recommended sequence: **DOM structure capture, bounded structural backfill,
then root-window incremental collection plus low-frequency deep scan**. Only
an article with a successful terminal structural scan enters incremental mode.
This changes the coverage promise deliberately.
Raising the single-page timeout, another backoff tweak, or stopping at the first
known comment ID does not solve the problem safely. A later passive-JSON route
may reduce cost and improve identities; it requires separate evidence/review.

## Actual Sorting Evidence

The operator opened requested article 9500129 in logged-in Firefox. October 11
04:53-04:56 screenshots show the selected `Newest` control and 1,120 total
comments. Rendered dates are browser-local observations, not UTC timestamps:

- A top-level August 24 comment has indented August 25 replies.
- A later consecutive top-level sample is August 10, August 9, August 7.
- Expanded replies include August 20 08:43 followed by August 20 09:06.
- The operator reports the unexpanded view's latest visible date was August 25;
  expansion reveals August 30. The final screenshot shows that August 30 reply
  above the next top-level August 10 comment.

The operator confirms that the August 25 rows below the August 24 root are its
replies. The observed structure is newest-first roots with grouped replies;
expanding `See More Replies` reveals later replies without moving their root.
The boundary therefore applies to **root dates**, not all comment dates. A known
or old root can contain an unseen newer reply. Capture must identify the actual
root/reply containers and the selected sort state; an unidentified row cannot
be treated as a root merely because its stored parent is null.
The screenshots are private operator evidence, not committed image assets.

Two code/data limitations must be resolved before enabling an early boundary:

1. `scrape_comments.js` derives synthetic IDs from author/date/text and
   `resolveReplyParents()` infers parents from leading mentions. The retained
   example below confirms a missing reply link. That relationship is **not
   authority for a DOM root boundary**. Add a narrow,
   fixture-backed root/reply-group observer using actual container structure;
   ambiguous grouping must not produce coverage. Preserve historical IDs and
   text; observed root membership is updated in place after re-reading the page.
2. Snapshot counts include three pending articles with stored provider count 0,
   plus 9500129 at 999 although the operator now sees 1,120. These may be stale
   or differently sourced; 999 is not proven to be a cap and 0 is not proven
   empty. Counts need same-article, same-source, timestamped observations and
   exact/unknown quality before arithmetic is meaningful.

Stored data since September 10 at the 04:51 snapshot: 1,665 dated comments,
1,298 inferred replies, 22 joined replies more than seven days after their
inferred parent. This is consistent with Opus's earlier 1,658/1,290/22 snapshot.
It is a retained-sample statistic, not a missed-reply rate or future guarantee;
the inferred parents and incomplete historical captures limit its interpretation.

### Retained Thread Audit

A read-only October 11 05:28 Taipei snapshot of article 9500129 contains 1,015
comments, 783 with a parent link. All linked IDs resolve within the article and
there are no cycles. Neither property proves that the link names the correct
parent. There are 33 leading-mention comments without a parent; this is a
candidate count, not 33 independently verified missing relationships.

The operator's screenshots identify these stored examples:

| Visible row | Retained comment ID | Stored relationship |
| --- | --- | --- |
| August 24 09:50 root | `73a2c069a8b9d7f837f4` | No parent, consistent with the screenshot |
| August 25 09:28 reply | `ceca79ff1da1800c8b63` | Links to that August 24 root |
| August 25 09:38 reply | `c21367a7294d189f3024` | Content retained, parent missing despite being in that thread |
| August 30 17:57 expanded reply | `34af5d5e7adb665e1bab` | Content and a mention-derived chain retained; exact DOM ancestry unverified |

The parser reads a flat row list, matches leading mentions to earlier commenter
names, and records no observed thread-root identity. Native ID normalization
remaps those links; the writer preserves existing non-null parents. The reader
returns flat, date-ordered rows with `parent_in_store`, which checks existence,
not correctness. Missing parents must remain unknown, not be described as
verified root comments. Preserving text is not the same as preserving the tree.

Implement the structural observer before scoped traversal and distinguish the
observed thread root from any addressed/mentioned commenter. Do not infer a
direct reply edge from a mention alone. There is no reliable offline rebuild:
the necessary DOM grouping/position was never retained. Re-reading is required;
this design does not authorize executing that backfill. The private audit script
and filtered results are under
`<maintenance-root>/sa-provider-design-20261011/sa_parent_audit.py`
and `sa-parent-audit.json`. No comment prose is included in the result.

## Structural Rebuild And Pilot

The October 11 pilot gate applies to both 9500126 and 9500129. Its report must
verify DOM membership for every captured reply, including `c21367a7294d189f3024`
under `73a2c069a8b9d7f837f4`, without using mentions as group evidence. Retain
mention-derived addressees in a separate field. Sample leading-`@` rows shown as
roots against their DOM containers: only actual roots may remain classified
as roots; unresolved membership remains unknown. Test partial and terminal
scans against retained old rows, proving no deletion, terminal-only
`structure_rebuilt_at`, and terminal-only absence marking. Report each article's
elapsed time, expansion count and whole collector occupancy. All gates must
pass before proposing full backfill; a useful partial capture is not pilot
completion. Schema rollout and writes to formal records still need their
explicit deployment approval, through the store owner rather than direct SQL.

1. Validate 1-2 articles before scheduling a backfill: 9500126 as a smaller
   folded-reply fixture and 9500129 for the August 24 root / August 25 09:38
   reply, including the expanded August 30 reply. Obtain sanitized DOM group
   structure, stable comment identities, and the exact reply-count observation
   if one exists. Screenshots establish grouping, not an automatable selector
   or a per-thread count API. No JSON replay or hidden requests are authorized.
2. Capture each row's actual root group. A verified root refers to itself;
   unknown membership stays null, never silently becomes a root. Remap root
   IDs alongside existing ID normalization, with same-article reference checks.
   Mention-derived addressees are separate evidence, never structural parents.
3. Update by existing `(article_id, comment_id)` through the store owner. Keep
   old IDs, contents, citations and inferred-parent history. Do not delete then
   reinsert the article. New root observations may supersede unknown/inferred
   grouping, with their capture attempt/version recorded.
4. Only a terminal full scan with valid grouping for every seen row commits
   `structure_rebuilt_at` and the structural scan ID, atomically with comments
   and count baselines. Partial/time-limited scans may save observations but do
   not unlock incremental mode. A newer target revision cannot be cleared by
   an older completed attempt.
5. After a complete scan, retained rows absent from that scan receive an
   observation marker `not_seen_in_complete_scan`, not a deletion marker. A
   partial scan never marks unseen rows absent. Reappearance clears the marker.
6. Backfill is low priority, shares the deep-scan daily admission budget and
   routine-task precedence, and rotates fairly between due articles. Retry
   eligibility follows the deep interval even after timeout. Unrebuilt articles
   retain a visible structural debt; they must not trigger repeated full scans
   every 15 minutes or claim incremental coverage.
7. The five large threads may still fail to reach terminal under the existing
   cap. Do not raise it or promise rebuild completion. Their bounded attempts
   remain pending; use pilot timing/DOM or separately approved passive JSON
   evidence to design a faster traversal before claiming efficiency acceptance.

An operator-approved per-article reset would require a successful complete scan
first and atomic replacement in one transaction. It is not the chosen default
and is not authorized here. A large thread without complete scan retains its
old records.

## Daily Incremental Contract

1. Existing routine sync persists metadata/count observations and coalesces work
   into the existing shared background collector. It does not inline another
   large scan. Each article has separate incremental eligibility and deep-history
   debt; an incomplete historical target must not force hourly full traversal.
2. Require terminal structural rebuild, then an explicitly observed `Newest`
   state. Resolve root containers and their
   date values with an explicit source/browser timezone. Unknown dates,
   ambiguous grouping, unexpected pinned/order exceptions or a sort not applied
   mean partial/unverified, not a successful age boundary.
3. Walk roots in descending date order. For a new root, expand eligible replies.
   For a known in-window root, compare an exact per-thread reply count against
   its last completed observation: increases expand it; decreases or unavailable/
   incomparable counts require a bounded expansion or reconciliation debt.
   Equal exact counts may skip expansion, but only mean count reconciliation,
   never proof that no edit, deletion-plus-insertion or newer reply exists.
   If the page supplies no trustworthy per-thread counts, disable this
   optimization and expand all in-window roots within the attempt budget.
   Deduplicate using existing store identity.
   Do not stop replies at their first old/known row; the observed reply order can
   put newer replies later in a collapsed group.
4. Stop after crossing the root-age boundary and examining a bounded overlap of
   older roots. Proposed overlap: five roots, with at least three consecutive
   known, dated roots in consistent order. These are root anchors, not arbitrary
   reply IDs. Read the older root rows without expanding their replies. An
   unknown/unseen boundary anchor invalidates overlap verification; preserve
   partial evidence and queue a low-priority reconciliation, not unbounded scan.
5. If there are no recent roots, the first old roots plus verified overlap can
   finish the root-window check quickly. On an entirely new/unanchored article,
   do not invent overlap success. A genuinely terminal small thread can provide
   initial coverage; otherwise retain initial-coverage debt for deep scan.
6. A very active recent root can still contain hundreds of replies. Respect the
   daily-attempt budget, store verified partial comments and queue deep debt.
   Do not claim that the date window guarantees cheap scans or full coverage.

Time-window success requires verified root ordering/boundary and all controls
inside scope resolved. It means **roots posted within N days and their replies
as observed at time T**, not every reply posted in N days anywhere in the article.
Top-level order checks cannot mathematically prove unseen server ordering; label
the observation basis and invalidate it when contrary evidence appears.

## Reconciliation And Deep-scan Eligibility

- Maintain a count observation baseline tied to the last accepted scan, not a
  moving delta of unrelated hourly list observations. Sum newly stored IDs since
  that baseline only where their identity/source is comparable. Old retained
  comments newly discovered today are not necessarily newly published comments.
- A positive provider delta not explained by capture queues deep reconciliation.
  Negative deltas, unavailable counts, count provenance changes and inconsistent
  synthetic identities are unknown/mismatch, not negative new comments. Do not
  compare a rounded `1.1K` display to an exact integer as equal evidence.
- Equal deltas are only **count reconciliation passed**. Deletion plus insertion,
  edits, hidden/moderated replies and synthetic-ID changes defeat a completeness
  inference. A discrepancy must not be silently reset by replacing its baseline.
- Deep scan is due on mismatch or periodic age, including articles whose count
  has not changed. Default proposal: weekly per article; monthly can be selected
  later with the explicitly longer possible delay for old-thread replies.
- Mismatch jobs coalesce; repeated observations of the same discrepancy cannot
  create a fresh attempt every 15 minutes. New revision immediately makes a
  bounded incremental check eligible, but **does not bypass the global deep
  budget or the separate per-article deep minimum interval**.
- Preserve existing deep scan cap/backoff as secondary safeguards. Admission is
  `max(deep_interval_due, existing_cooldown)` and a global daily budget check,
  not another adjustment of the best-count algorithm. Minimum interval applies
  after partial/failure too; timeout must not become another 15-minute full scan.
- Each attempt handles one article, with fair rotation and routine-job priority.
  Admission waits, restrictions and uncertain cleanup retain current semantics.
  Completion of one target revision cannot clear newer work.
- Manual Repair Next is explicitly a deep scan and displays the pending coverage
  debt. Its intentional bypass of time window/per-article cooling remains; any
  proposed daily-budget bypass needs an explicit confirmation. It never bypasses
  site restrictions, ownership, scope or save/readback verification.

## Proposed Settings And Boundaries

These values are proposals, not writes to the operator's settings:

| Control | Proposed default | Semantics |
| --- | ---: | --- |
| Incremental root window | 14 days | Range 1-90; positive, no implicit all-history mode |
| Incremental per-article minimum gap | 3600s | Range 900-86400; coalesce alarms; a new revision can request a check without multiplying collector jobs |
| Boundary overlap roots | 5 | Range 3-20; older root rows only, not full reply expansion |
| Deep per-article interval | 604800s | Range 86400-2592000; 0 disables automatic deep scans, pending debt remains |
| Automatic deep daily admission budget | 1200s | Range 600-7200; 0 disables automatic deep scans |

Reuse the existing recent-scan budget for incremental work (default 60s), and
the existing deep-attempt, global spacing and time-window settings. Current saved
deep values are 900s spacing, 600s cap, all-day window; do not silently change
them. Reject/flag an automatic deep budget unable to admit even one configured
attempt; do not silently raise the budget or shorten that attempt.
An unlimited single-attempt setting cannot fit an automatic budget and remains
manual-only; zero must never accidentally disable this admission protection.

Track actual whole-attempt occupancy and reserve one whole attempt before
admission. Stop admitting when the daily budget is exhausted, using the same
explicit collector/browser timezone as the time window. Deduct cross-midnight
overlap from each date's admission ledger; retain the start-date receipt metric
separately for the historical comparison. Clock/day changes must not reset budget
twice. Timeouts are cooperative; cleanup/in-flight script overruns are recorded,
not hidden or followed by unsafe early collector release. Thus the configured
budget bounds **admission**, not a guaranteed wall-clock total.

## Storage And Read Contract

Reuse SA store ownership and existing durable article work; do not create a
parallel scheduler or hold a live tab across released collector ownership.
Necessary state must go through the normal versioned store migration, with
full-copy/idempotence tests and no manual production SQL. Schema changes and
rollout need explicit approval after design review. The current owner is
`sa_capture_store.py`, schema v8; use its next version (v9 if no intervening
migration), coordinating with the separate news-date precision migration.

Proposed owner fields: nullable `root_comment_id`, `root_relation_source`
(`dom`/`unknown`), capture/parser version and attempt ID; separate nullable
`addressed_comment_id` with `mention_inferred` provenance; last-seen complete
scan ID and the absence marker. Article state retains structural version,
`structure_rebuilt_at`, complete scan ID and baseline count quality/time. Root
observations retain exact/unknown reply count and its last completed check.
Finalize names/constraints in the owner migration review, not ad hoc JSON or SQL.
Group membership proves a root, not which sibling was addressed. Preserve
existing `parent_comment_id` as legacy inferred data, not as authority for new
grouping; current COALESCE upsert cannot repair a wrong non-null parent. All
article readers, API/MCP tools and App grouping must prefer verified root
membership and label unknown/inferred separately. No row becomes an observed
root just because its legacy parent is null.

Keep independently: incremental-window status/cutoff/check time/root-boundary
evidence; reconciliation status and count baselines; deep due time and **last
terminal deep-check time**; newer target revision; attempt mode/outcome/timing.
Do not rebase the last terminal time after a failed deep attempt. Existing
pending history remains pending; no purge or automatic conversion to complete.

The App, Settings, popup, API and research readers must all distinguish:

- Root-window verified, partial or unknown, with the actual N and check time.
- Old-root reply coverage: last terminal check time or never verified; due/cooling
  time and reason separately visible.
- Count reconciliation matched/mismatched/unknown, never equivalent to complete.
- True full traversal only when the existing terminal scan criteria are met.

A successful scoped scan must use new scoped evidence, not counterfeit
`traversal_terminal=true`. Update strict JS/Python validators and all candidate,
projection, save/readback and outbox paths together. Include real JS-to-native
round trips; no timestamp identity equality regressions. Keep metrics bounded
and numeric, and retain progress/source precision rather than storing whole pages.

## Cost Estimate, Not A Benchmark

Read-only October 11 inventory: 422 articles, 375 with 50,540 retained comments;
306 have fewer than 200, 59 have 200-599, five have 600-999 and five have at least
1,000. These are retained counts, not guarantees of page size or completeness.
For an initial-pass scenario only, assume 60-120s for each small article,
180-360s for each medium article, and one capped 600s attempt for each of the ten
large articles. That is **9.72-17.77 collector hours**, or about **30-54 days** at
20 admitted minutes/day, excluding overhead/overruns and 47 articles without
retained comments. Timeouts make total successful-rebuild time unknown.
The pilot must replace these assumptions before bulk backfill; prioritize
currently relevant articles and rotate the five repeated-timeout articles,
not an eager whole-library rescan. Routine priority can lengthen calendar time.

The five current timeout articles have 1,102/1,249/1,015/1,337/1,398 stored
comments. Only 0/3/0/3/18 respectively have dates in the last 14 days, regardless
of inferred parent. This makes repeated full traversal disproportionate, but
does not prove there are no unseen recent replies.

October 10 measured mean round trip is 4.156s plus the current 1.6s settle wait.
After an article is structurally rebuilt, an illustrative 3-8 rounds plus 15s of page/save/cleanup
overhead gives approximately 32-61s per incremental attempt. At 24 checks/day:
**1.08-2.03 hours/day**, plus at most 20 minutes/day of admitted automatic deep
budget, plus actual cooperative overruns. If weekly deep debt is evenly spread,
five 600s attempts/week average 7.1 minutes/day instead. The 15s allowance and
round count are assumptions; current small-page timings are needed to validate
them. This is a scenario for the five problem articles, not a forecast for the
entire universe or a hard daily limit.

Review real per-article/global occupation, queue waits, scope success and old
reply lag after rollout. Performance success cannot mean merely suppressing
timeouts or hiding debt. Do not compare per-round estimates to whole-collector
baseline as though navigation/save/cleanup were zero.

## Better Transport Investigation

Observe only requests already issued by the signed-in Firefox page when the
operator selects Newest, loads comments or expands replies. Keep a sanitized
endpoint shape, root/reply ID and parent-field schema, ordering/pagination shape,
counts and timing; no auth headers, cookies, HAR or raw prose.

Check whether it supplies stable IDs, parent IDs, reply counts, latest-reply
timestamps, separate root/reply paging and full nested coverage. A reliable
latest-reply marker could let us revisit old roots selectively, improving on
date-only windows. Batched JSON could also avoid repeated layout/text reads.
Neither capability is established by the screenshots or existing timing.
Confirm the transport's sort parameter, thread-root identity and reply paging
against the operator-observed root/reply structure before using it for capture.

Do not replay requests, add fetches, intercept traffic, change extension
permissions or bypass login/protection in this design batch. Even a passive
response reader needs a separate compatibility/privacy design and review.
If no reliable JSON path exists, keep the bounded DOM design; if even roots
cannot be identified reliably, do not ship age-based early stopping.

## Required Tests And Acceptance

- New reply under known recent root; new reply under old root; replies ordered
  oldest-first inside newest-first roots; real See More Replies fixtures.
- A reply without a mention, a mentioned display name that differs from its
  username, and the same author appearing in different roots. Mention inference
  must not establish structural parentage or turn an unknown row into a root.
- Correct root boundary versus reply row, unknown date, out-of-order root,
  pinned item and sort switch during loading. Ambiguity never verifies coverage.
- Window boundary/overlap, no recent roots, no known anchors, root group still
  folded, huge recent root, duplicate/edited synthetic IDs and partial saves.
- Exact/rounded/stale/zero/negative count observations; count equality with a
  hidden old-root reply must never claim all-reply completeness.
- Daily budget across midnight/reload, coalescing, revision reset versus deep
  cadence, fair selection, manual intent and unchanged collector protections.
- Strict protocol round trips, stale-result races and migration preservation.
  Rebuild tests: partial scan cannot unlock incremental; terminal scan commits
  structure/counts atomically; wrong historical inferred parent does not win
  over DOM root; missing old rows remain retained and partial scans do not mark
  them absent; reply without @ gets the correct root; per-thread count unknown
  does not bypass expansion; unrebuilt timeout cannot bypass the daily budget.
  Mutations: first-known-ID stop; scoped success promoted to terminal; revision
  bypasses global budget; candidate inferred parent accepted as DOM root.
- Live: routine sync remains healthy; actual occupation decreases substantially
  against 10.91h; sampled within-window roots/replies match manual observation;
  old-thread new replies are found by a due deep scan or remain explicitly
  overdue/partial. Observe both hot recent and old large articles.

Only after Opus approves this design: write the implementation plan, then an
isolated implementation batch and separate deployment/acceptance. Official
ChatGPT attended inference and market-news date parsing A/B follow in the queue.
