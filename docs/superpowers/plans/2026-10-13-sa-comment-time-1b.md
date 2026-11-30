# SA Comment Time 1b And Bounded Retention Plan

> Portfolio case identifiers are fictional. Historical counts and operational timestamps are unchanged. Do not use example identifiers to select live records.

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Separate comment event time from identity, convert approved retained history once, and stop repeated DOM scans on explicitly archived/aged articles.

**Architecture:** Preserve legacy identity. Add five event-evidence columns and one article archive marker through the existing store owner. Readers use one event column after approved conversion, without legacy fallback, quality tiers, coverage machinery or three-state windows. A shared acquisition gate prevents automatic capture from undoing archival.

**Tech Stack:** Existing Firefox JS/Intl, Python datetime/zoneinfo, SQLite owner, Settings/API components and serial offline-runner tests. No package or permission changes.

**Spec:** [Source-time contract](../specs/2026-10-12-sa-time-semantics-design.md); [shape/identity evidence](../../maintenance/SA_COMMENT_TIME_1B_EVIDENCE_20261013.md); [revised previews](../../maintenance/SA_COMMENT_RETENTION_PREVIEW_20261013.md).

Status: **implementation approved after c38d4d8f review**. Operator selected
all 283 articles and configurable default 60 days. Deletion, conversion and
live activation still require fresh final previews, cold backup and separate
maintenance approval. Work on the isolated implementation branch; no push.

## Evidence And Decisions

October 13 08:13 Taipei: 283 articles / 29,253 comments have **no new local rows
since April 1 UTC**, not "never rescanned after March". Of these, 59 articles
(9,109 rows) have April-July `comments_fetched_at`. Only 224 / 20,144 have no
later scan recorded. The operator selected the combined 283-article scope.

The complementary 92 articles / 21,332 comments include **5,149 March-import
rows**. Their proposed conversion remains an Eastern-clock estimate, not newly
proven native time. The preview yields 21,331 instants and one ambiguous fold.
The 25 unique native witnesses still agree at the minute; none is a March or
known-relative-label witness. Removing the archive does not remove all evidence
uncertainty. Preserve source provenance without a quality subsystem.

Adopt **browser calendar + Eastern clock provisionally** for Today/Yesterday,
as requested, retaining evidence to reverse that rule. Timely morning inserts
cannot distinguish relative from absolute original labels; the 3,592-sample
argument is indirect. Require 30 unique relative-to-absolute pairs including
Taipei morning; no pairs is not acceptance. No new browser observation now.

## Boundaries

- No production writes, deletion, migration, setting change, forced acquisition, Gateway operation, push, login or inference in this implementation batch.
- Preserve retained row IDs, `comment_id`, exact legacy `comment_date`, root/parent/addressee references and research records. No ID regeneration or dedup cleanup.
- Archive only separately approved comments and their three dependent tables. Keep articles, bodies, pick links, provider counts and historical research output.
- Age/archive exclusions are collection policy, not completeness. Old-article new replies may be intentionally missed until a later approved JSON strategy.
- Native-ID interception, news historical writes, the 492-row/269-body campaigns, Time Quality UI and a generic time framework remain outside this implementation.
- Reserve v11 for 1b; native increment work rebases to later versions. No repair-journal table or per-row repair-log subsystem.

## Event Contract

Freeze `extractCommentDate`, its offset/relative branches and serialization,
both Python identity canonicalizers and their hash/date-matching inputs.
New evidence extraction is separate and header-scoped. Preserve legacy seconds
and browser behavior for identity even while event parsing stops dropping an
explicit offset. Corrected event time never feeds identity.

Optional wire `comment_time`: `version=1`,
`kind=dom_datetime|header_text|unavailable`, `raw` (<=160 characters),
`observed_at` (aware ISO, <=64), `browser_timezone` (IANA/null, <=64).
Native recomputes, never trusts supplied UTC/source/validation flags. Old
packets cannot erase an event or recertify a legacy date. Invalid time evidence
retains content with a bounded reason, not a protocol-wide failure.

| Input | Event rule |
| --- | --- |
| Explicit-offset datetime/ISO header | Preserve instant, seconds and fraction directly; no browser-local round trip. |
| Full absolute month/day/year/clock | Unique Eastern wall instant, IANA rules. |
| Today/Yesterday | Observation's browser calendar date minus zero/one calendar day, then Eastern clock; provisional. |
| Approved legacy timestamp | Read its original UTC-labelled clock as Eastern; first insertion is only an upper bound. |
| Missing/unsupported/date-only/invalid/gap/fold/future | Null with reason; no fabricated midnight, clamping, alternate day or arbitrary fold. |

Explicit offset disambiguates a fold. Event <= observation <= native receipt;
equality is valid. Delayed outbox records do not expire simply for age. JS/native
share vectors; no fixed offsets/host defaults. Missing browser zone blocks only
relative anchors. Preserve up to six fractional digits without rounding.

### Five Columns

Add nullable columns on `sa_article_comments`:

```text
comment_event_at                 canonical UTC, fixed six fractional digits
comment_event_source             bounded source/rule or unknown-reason code
comment_event_raw                original selected label/attribute, not prose
comment_event_observed_at        actual page observation; NULL for old rows
comment_event_browser_timezone   actual observation zone; NULL for old rows
```

Sources: `dom_offset_v1`, `dom_absolute_et_v1`,
`dom_relative_browser_et_v1`, `legacy_et_v1`; reserve internal
`native_created_on_v1`, not accepted from this extension batch.
Null reasons: `unknown_missing`, `unknown_invalid`, `unknown_shape`,
`unknown_anchor`, `unknown_dst_gap`, `unknown_dst_fold`, `unknown_future`,
`unknown_observation`, `unknown_conflict`, `unknown_binding`. Encoding the reason
in source avoids a quality/precision column. Source/raw retain displayed
resolution; do not describe minute estimates as native exact seconds.
Historical raw/observation/browser fields stay NULL; do not invent labels or
observations from legacy ISO/first-insert fields.

Precedence: trusted uniquely bound native > explicit DOM offset > absolute DOM
wall > provisional relative DOM > legacy estimate > ordinary unknown/missing.
Compatible finer evidence upgrades; unknown cannot downgrade. A proven
same-authority disagreement yields null/conflict and needs stronger/reviewed
evidence. No unbounded witness history. Freeze identity throughout upgrades.

## Retention And Reacquisition

**Current code cannot guarantee deletion stays deleted.** Count changes,
first-capture checks, full/backfill TTL, body enrichment, repair handoff and
manual repair can reacquire comments. Zero pending for the 283 candidates is
not a durable guarantee.

Add nullable `sa_articles.comment_archive_id`, a bounded batch ID, not a private
path. The owner sets it transactionally with authorized deletion. Archive
denies comment capture/rebuild despite tracking/count/revision/setting changes
and Repair Next. Body/list refresh remains available. Never mark structure
rebuilt/complete because comments were removed. Status distinguishes archived,
age-excluded and runnable; do not report archive as success or endless cooldown.

Approved candidate Setting: `comment_max_article_age_days`, integer 0..3650, default 60;
0 means unlimited age, **not** unarchive. Apply to all automatic DOM comment
traversal/rebuild, including body enrichment, not only repair scheduling.
Repair Next bypasses cooldown only, not archive/age. Unarchive is a future
explicit approved operation, not a hidden manual override.

Age is source-calendar day difference from article `published_date` to current
New York day; through day 60 is eligible. With the limit enabled, unknown/future
publication date holds comment work with a reason, not guessed age from a
comment. Test the calendar boundary; do not claim article dates are exact instants. Stored
comments remain readable. Existing interval, 600-second budget and all-day
window do not change. A new default changes behavior even without a settings-row
write: require user approval to activate it.

Place the shared decision in `article_acquisition_scope`, using owner inventory.
Recheck planning, claim and save, including stale pre-archive packets, quick
handoff and structure recording. Reads do not mutate scope. Prove all paths
blocked on disposable stores before offering deletion.

Historical counterfactual, same acquisition-receipt/Taipei-start-day definition
as 10.91h baseline: October 10 10.27h -> 18.02min; October 11 5.36h -> 10.46min;
October 12 2.14h -> 14.47min. This subtracts aged attempts from the same workload,
not a forecast of all collector work. All five current large pending articles
exceed 60 days; since October 9 they used 28.01h for eight reported new rows.
The rule would also skip small old article 9500126 (five receipts, 5.34min,
18 new rows), so the coverage tradeoff is not limited to expensive failures.

## Maintenance And Cutover

Previews carry IDs, dependencies, before/proposed values and hashes; no apply
mode. Refresh both previews from then-current data before any live write. The
selected archival cohort is all 283; do not broaden it automatically. A future
scope change requires refreshed complementary conversion approval.

A narrow explicit owner operation, separate from migration, verifies approved
manifest and current row/article hashes. It writes only new time fields;
unchanged repeat application is a no-op. Changed/new rows need refreshed
approval, not silent application of stale decisions. Migration only adds NULL
columns/index/archive marker; startup never converts/deletes history.

Deployment after review and separate approval:

1. Quiesce SA/App during maintenance; leave Gateway unchanged.
2. Fresh private WAL-safe SQLite backup, integrity/foreign-key checks, file
   SHA-256, counts and identity/reference hashes. Never plain-copy a live DB
   without WAL. Keep the cold archive beyond ordinary rollout-backup rotation.
3. Fast-forward approved code; owner v11, approved conversion and chosen archive
   while readers/collector are stopped. Commits are separately reviewable but
   activated together.
4. Every retained row must have event or explicit null reason; verify retained
   IDs/relations and article/body hashes unchanged. Stale previews stop cutover;
   do not launch new-only readers over unconverted retained history.
5. Build frontend/extension, reopen/reload together, verify settings unchanged
   except approved new limit, receipts and collector release.

Do not implement a selective restore tool or restore tests. Verify the cold
backup opens, contains every archived row/dependency and matches manifest
hashes. Needed historical content will be reacquired through the separately
admitted native JSON path. No automatic whole-DB rollback; preserve private
before/after conversion evidence without a repair-log table. Deleting rows is
not immediate physical file shrink; no production VACUUM is authorized here.

## Readers And 30-Day Policy

Read payload `comment_date` aliases **only `comment_event_at`**. Legacy DB date
is private to identity/conversion. Carry compact `comment_time_source` plus
derived null reason through API, research/evidence and MCP. No raw UTC-labelled
identity string, legacy fallback or quality tiers.
Approved estimates participate normally in ordering/windows. Unknowns remain
visible in unfiltered detail; windows cannot prove their membership.
Window readers report `data_quality.unknown_event_time_in_fetched_window`:
event-null comments first captured within the requested window, before score,
rule-version or result caps. Focus and unfiltered high-value reads count all
comments; ticker-filtered high-value reads use ticker mentions, digest uses
ticker or candidate mentions without double-counting. This is a missing-time
warning, not a claim that those comments were published within the window.
Digest count and output use the same declared window end. Query failure does
not report a successful zero count. Research EvidencePacket retains count and
window in coverage metadata, even with no usable SA content, without marking
metadata as content availability.

The conversion barrier is a single indexed existence query for event/source
both null; full row-format checks stay in owner maintenance and capture writes.
Nonempty pre-v11 and unconverted stores still fail closed. Article coverage
reports the shared archive/age exclusion code separately in
`coverage.comments.acquisition_exclusion` (null when allowed), using the current
profile setting. Exclusions change neither coverage status nor `gap_reasons`;
both still describe retained capture evidence. Snapshot fingerprints track the
semantic exclusion reason, not the private archive batch identifier.

Policy-only exclusions do not disqualify a completed Alpha Picks sync as a
health anchor. JS and Python derive this identically. Failed/deferred/skipped
runs, independent repair work and genuine quick-sync backlog remain ineligible.
Current-picks, closed-picks and reconciliation phases must all be complete;
only the comment phase may be policy-skipped for a healthy sync.

Use one SQL projection, event then stable ID for ordering. Reader tests install
a SQLite authorizer denying underlying `sa_article_comments.comment_date`;
mutate each query family back to the old field. Identity paths are explicit
exceptions, not a file-wide exemption for backend readers. A CTE/output alias
named `comment_date` is allowed only when sourced from the event column.

30-day policy uses new events; unknown never proves old age. Keep parent context,
30 days, budgets and bottom confirmation. Compare old/new policy on identical
frozen DOM fixtures/reference time, counting older-priority controls including
parent context. Current DB sensitivity is **not measured control deferral**:
Taipei-naive old-input model changes 13 rows old -> recent and two old -> unknown.
Original shapes/control layout were not retained; actual control delta remains
an implementation gate. No guessing seconds saved from row counts.

Snapshot hashes include event/source/reason, not raw/observation/browser fields.
Correction changes a cursor once, rescan does not. Default body pages use 2,000
characters, reserving metadata headroom inside the 8,000-character tool
envelope, including the longest exclusion reason. Explicit larger pages and
full-body pagination remain available. No comment Time Quality UI/harness changes.

## Implementation Tasks After Approval

### Task 1: Evidence, v11 And Identity

**Files:** new `src/sa/comment_time.py`, `extensions/sa_alpha_picks/comment_time.js`;
`scrape_comments.js`, `background.js`, `src/sa_native_host.py`,
`src/sa_capture_store.py`, `src/tools/backends/sa_capture_backend.py`.

- [x] RED: `test_sa_comment_time.py` / `test_sa_comment_time_store.py`: offset/absolute/provisional-relative in Taipei/UTC/New York, DST, future/equality, missing anchors, identity replay including retained nonformula IDs.
- [x] Implement five-field contract, additive v11/event index/archive marker, source precedence, old packets and unique mapping through both identity passes. No generic parser rewrite.
- [x] GREEN: real JS -> native owner -> read; repeated seconds/offset/relative captures preserve IDs/counts/root/parent/addressee/signals. Copied-DB proof compares all legacy/reference hashes, not regenerated formulas.
- [x] Separate capture/storage commit `091502ba`; do not deploy alone.

### Task 2: Gate And Setting

**Files:** `article_acquisition_scope.py`, `article_body_recovery.py` inventory,
`article_acquisition_settings.py`, `comment_repair.py`, `src/tools/data_access.py`,
native/save paths, existing frontend acquisition Settings/status and API types.

- [x] RED: archived/aged targets cannot plan/handoff/claim/save/rebuild; stale packets/count changes/tracking/Repair Next/unlimited setting cannot bypass archive. Body still refreshes.
- [x] Implement shared predicate, excluded/archived status and validated setting across Python/JS/frontend. No hidden settings migration or budget/cooldown changes.
- [x] GREEN: quick/full/backfill/body/repair/manual paths; ages 59/60/61, unknown/future date; pending remains incomplete. Each removed gate must fail its path test.
- [x] Separate commit `7d9c4e90`; no rollout yet.

### Task 3: Owner Maintenance On Disposable Copies

**Files:** narrow owner maintenance module/tests; private manifests, no production
data in Git. Do not add apply to this read-only preview helper.

- [x] RED: unapproved/stale manifest, concurrent change, repeat apply, exact cascade counts, cold-backup content/hash verification, article/body/research preservation.
- [x] Implement explicit owner conversion/archive with authorization and preconditions; private backup manifest, no generic repair journal or selective restore.
- [x] GREEN: frozen full copied DB, approved conversions/deletions, retained identity/reference equality, archive gating, verified backup and integrity checks. No production writes.
- [x] Separate commit `a519f460` with actual applied copied-DB proof; current preview hashes alone are not that proof.

### Task 4: Readers And Recent Policy

**Files:** `comment_capture.js`, `src/sa/comment_scope.py`, `src/sa/article_reader.py`,
backend detail, `src/tools/sa_tools.py`, `src/tools/sa_digest_tools.py`,
`src/evidence_packet.py`, tool descriptions and delegated API/MCP tests.

- [x] RED: authorizer blocks old-date readers; converted estimates remain in 14/90-day windows; ordering, null detail, all-channel source, cursor stability and payload bound.
- [x] Implement new-column projection/date basis; strict JS/Python validators updated together, accept historical policy shapes without certifying new time.
- [x] GREEN: same-input 30-day controls, new reply under old parent, unknown/future, bottom/timer safety. Record actual before/after control counts.
- [x] Separate reader/policy commit `7e1c7bcf`; deployment requires conversion barrier.

### Task 5: Integration And Review

- [x] Serial offline runner: focused, all SA, retained-reader/tool-adapter, full backend segments and two hygiene suites. Reconciled current cases: 16,805 passed, 11 live-service skips, 2 known provider-CLI offline-guard failures; initial failures and corrected reruns preserved in the handoff. Frontend 2,357 passed, typecheck/build passed; final hygiene 150 passed.
- [x] Mutations: browser clock zone; relative anchor becomes Eastern/UTC; arbitrary fold/future; event fed to identity; unknown downgrade/native spoof; archive and writer bypass; reader filter/order returns to legacy; one-sided policy validator; ignored maintenance precondition; skipped conversion barrier; observation in snapshot. Nineteen distinct faults caught; the native-spoof case required a direct-backend test in addition to native entry.
- [x] Restore mutations, rerun gates, prepare candidate/copied-data proof for Opus in [the implementation handoff](../../maintenance/SA_COMMENT_TIME_1B_IMPLEMENTATION_20261013.md). No push or deployment without review and user approval.

Each segment uses a fresh private work directory:

```bash
env ARKSCOPE_VERIFICATION_WORK="${ARKSCOPE_MAINTENANCE_ROOT:?set ARKSCOPE_MAINTENANCE_ROOT}"/sa-comment-time-1b-tests/task-N ARKSCOPE_FORMAL_DATA="${ARKSCOPE_REPO_ROOT:?set ARKSCOPE_REPO_ROOT}"/data "$HOME"/.virtualenvs/llm_app/bin/python tests/offline_runner.py <test-files> -q
```

## Acceptance And Deferred Work

- Before reload, record its UTC boundary and retain a private time-evidence snapshot. The first **natural** scans must report only rows with `comment_event_observed_at` later than that boundary. Report the denominator and counts by `comment_event_source`; no qualifying rows is pending, not a pass.
- For that cohort, report nonempty identity `comment_date` with `unknown_missing` or `unknown_shape` (expected zero). Compare the identity clock's displayed minute, without rewriting its frozen input, with `comment_event_at` converted to `America/New_York`; report different-minute counts (expected zero), separately from null-event counts.
- Report `unknown_future` and `unknown_conflict` counts split by **observation time** in Taipei morning (00:00-11:59) and afternoon (12:00-23:59). Any missing/shape/mismatch/future/conflict count above zero blocks reliance on window readers until extraction is fixed and evidence rechecked; do not rewrite history automatically. DST gap/fold nulls remain deliberate and are reported separately.
- Synthetic browser fixtures do not establish live label placement. Only 23 absolute-date samples from October 11 currently support real DOM placement; relative labels and the stricter standalone-header-before-body requirement still need natural-scan evidence.
- At least 30 uniquely bound relative -> absolute pairs including Taipei morning, minute agreement. Capture bounded private read-only time-evidence snapshots while labels are relative, then compare later absolute observations; the five columns do not retain an observation history. No guessed identities; missed/unavailable pairs stay unaccepted. Mismatch withdraws the provisional rule and prompts a reviewed corrective preview, not automatic rewriting.
- Retained converted comments reobserved with an absolute label must match at the displayed minute; compare bounded private before/after evidence snapshots, report matched/mismatched counts and the March-import subset separately. No samples is not validation of the 5,149 estimates.
- Daily repair receipt occupancy must fall and not exceed matched complete-day baseline. Report routine SA work too, so moved work is not claimed as savings. Exclusions/missed old replies remain explicit. No forced repair for acceptance.
- Archive remains excluded across count increases/restart. Article/body/research history survives, no false completion, no protocol/recovery errors, collector released.
- 1a continues natural boundary sampling; do not delete its plan/handoff before acceptance. Three-stage timing remains incomplete: four large articles have one measured attempt each, not two articles with three each.
- Later news conversion replaces the paused preview tool, with a private before/after manifest instead of a repair-log subsystem. Date-only is allowed only when the calendar date is independently supportable; otherwise retain unknown, not a fabricated date.
- The 269 body candidates are not uniformly proven old: 231 first retained in October, 253 without publication instant. Keep paused; consider abandonment by dated/value-reviewed subset, not blanket deletion/fetch.
- Follow-up after native JSON admission: prioritize the 22 archived articles linked to current holdings (5,701 comments in Opus's snapshot), revalidate the current linkage before scheduling. This is not authority to acquire them now.

## Cleanup After Acceptance

Submit a separate reviewed deletion commit only after rollout acceptance:

- Delete one-time `comment_retention` apply/preview/backup-verification code and its maintenance-only tests. Preserve the ongoing indexed reader conversion barrier in the read-side owner before removing the maintenance module; do not silently remove that safety check.
- Delete `tests/js/sa_comment_legacy_policy.js` and old/new policy comparison tests, retaining current-policy regression coverage.
- Remove acceptance of the old `displayed_date_browser_local_if_unzoned` date basis from both validators and update contract tests together; confirm queued receipts are drained before retiring the compatibility branch.
- Delete the 1b plan/evidence documents, including this plan, rather than leaving obsolete instructions or replacement notices. Retain the compact deployment/acceptance receipt and cold backup outside the one-time tooling.

None of these deletions is part of the pre-merge correction. The fresh final
previews, exact operator approval and new verified cold backup are still needed
before any production maintenance.

## Approval Boundary

Implement the approved five tasks, one commit per task. Opus reviews the full
candidate and copied-data proof before deployment. The 283 scope/60-day default
are selected, but production deletion/conversion/activation still require the
operator's fresh preview and maintenance approval. No selective restore tool.
