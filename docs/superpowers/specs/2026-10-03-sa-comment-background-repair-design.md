# Alpha Picks Routine Sync And Background Comment Repair

> Portfolio case identifiers are fictional. Historical counts and operational timestamps are unchanged. Do not use example identifiers to select live records.

October 11 status: the later `b7bd7540` through `0676423f` reliability fixes are
[accepted](../../maintenance/SA_REPAIR_RELIABILITY_CLOSEOUT_20261011.md); efficiency
is not. The [incremental/deep-scan proposal](2026-10-11-sa-comment-incremental-design.md)
is the next design-review item. The approved original contract below remains
historical context, not a new instruction to repeat its deployment gate.

Status: approved by user/Opus on 2026-10-03. Base: `b8ab00cc`.
This authorizes no runtime change, production migration, network probe or cutover.
The approved financial mapping design follows this batch, not another parser rollout.

## Intent And Evidence

Hourly picks/article metadata should finish without repeatedly traversing large
comment threads. Retain every unfinished request, scan one article independently,
and disclose collection delay separately from actual comment coverage.

Post-3335f923 jobs 33295/33303/33314 took 460.560/295.192/362.549 seconds,
stored 8/7/3 net-new comments and left 3/3/4 scans nonterminal. A fourth job,
33316, took 193.318 seconds, stored no new comments and left two old threads
nonterminal. This is not only a recent-publication problem. News succeeded but
waited 435.264 and 246.417 seconds behind the first two runs.

Existing [selection](../../../src/tools/data_access.py) admits recent probes when
counts change or prior work becomes due. [Capture](../../../extensions/sa_alpha_picks/background.js)
combines body and comments and retains the collector for the entire routine run.
The [queue](../../../extensions/sa_alpha_picks/acquisition_queue.js) prioritizes
waiting routine jobs but cannot preempt an already running background job.
The 60-second scan setting is not a whole-job/navigation deadline.

## Selected Approach

Reuse source storage, article-scope authority, job receipts and the existing
browser alarm/collector. Add a one-article background operation, not a second
collector, scheduler service or general queue engine. Keep full/raw reads local.

Alternatives: simply increasing routine scan budgets retains the news delay;
parking a live DOM across released collector reservations adds tab-ownership and
recovery complexity. Passive JSON discovery is a separate investigation, not a
dependency or an implemented acquisition shortcut in this batch.

## Routine Work And Durable Handoff

- Persist observed counts for all scanned list articles, not just the four selected
  detail pages. Count changes may request work but never prove comment identity,
  completeness or an edit-free thread. Keep the existing explicit full/manual modes.
- Classify for background if a prior scan was nonterminal, a provider count meets
  the configured large-thread threshold, or size/initial coverage is unknown.
  Article age and stored-count >= provider-count are not completion shortcuts.
- Keep small terminal threads eligible for a bounded recent probe. A small probe
  that times out saves verified partial comments and hands off subsequent work.
  New replies below old/known parents must remain reachable; do not stop at them.
- Decouple body-only capture from comment traversal, including enrichment/first
  article paths. Do not turn an omitted scan into an empty completed comment scan.
  Missing bodies and body/reconciliation failures retain their own honest outcome.
- Persist handoff in the existing SA store before excluding a comment from routine
  work. Reuse pending/recovery/attempt fields; retain a per-article target revision
  for newer count requests so completing an older attempt cannot erase newer work.
  Add only necessary columns through the normal store owner if existing fields
  cannot represent that revision; no standalone comment-job database or queue table.
- Main sync is complete only when its required picks/metadata/body/reconciliation
  work has completed or already has an explicitly accepted independent owner.
  Comment-only handoffs appear in `comment_backlog`, not routine `deferred`.
  A failed/unconfirmed handoff, unfinished non-comment work or site restriction
  still prevents false completion. Backlog keeps comment coverage unverified and
  must not promote a healthy acquisition anchor.

## One-Article Worker

Use `alpha_picks_comment_repair` in the background lane in both JS and native.
Select one due allowed article from DB-backed pending work; recheck the existing
Current/Former identity policy, exclusions, Settings and collector ownership before
admission. Repeated alarms coalesce. No body fetch or article-list sweep is needed.

Choose never-attempted/least-recently-attempted eligible work deterministically;
rotate partial/failing articles behind other due targets instead of blocking the
queue on one thread. Persist each attempt and retry eligibility. Browser reload
can reconstruct due work from the SA store, not only browser-local memory.

Scan `history` with the configured deadline, preserving existing document/navigation
guards, guarded controls, parent relationships and comment-ID upserts. Remove
the fixed scroll-count ceiling from this new timed profile, not its safety checks;
otherwise a longer time budget can still stop at the old 140-round ceiling.
Save verified partial results before cleanup. Only a terminal traversal with
no unresolved controls can complete that attempt; count agreement alone cannot.
Keep newer target revisions pending. Provider-wide identity completeness stays
separate from successful traversal of one displayed snapshot.
An explicit recent-window capture cannot clear an existing history target, even
when it returns the matching revision; terminal history capture can clear it.

Finish/read back the save, close owned tabs and release the collector after each
article. Unknown save/cleanup remains uncertain under existing recovery rules;
no automatic lease expiry, reservation theft, ledger clearing or pretend cancellation.
This first batch retries a reopened page; it does not promise position-resume
across page destruction or silently skip previously loaded parent/reply controls.

## Settings And Scheduling

Extend the existing profile-owned article Settings and UI. Proposed defaults:

| Control | Default | Meaning |
| --- | ---: | --- |
| Large-thread count | 200 | At/above this observed count hands off; zero disables only the count criterion. Prior incomplete/unknown work still hands off. |
| Routine total budget | 120 seconds | From collector admission, stop admitting optional detail/scans when the remaining budget is insufficient. Zero removes this deadline. |
| Background repair interval | 900 seconds | Minimum gap between article attempts; zero disables automatic repair, not pending work or manual repair. |
| Single repair budget | 300 seconds | Entire admitted attempt, including navigation/readiness; extraction receives only the remaining time. Zero removes this deadline. |
| Automatic repair window | 00:00-06:00 | Selected browser's local time, displayed with its effective timezone; support midnight wrap. Equal start/end means all day. |

Automatic repair follows existing Alpha Picks auto-sync intent and additionally
honors these settings; turning off auto-sync does not silently leave a new automatic
worker active. A manual Repair Next command bypasses only the automatic time window
and interval, never scope/exclusion, site restrictions, shared pacing or admission.

Before enqueue/admission, prioritize waiting routine work and avoid starting a
bounded repair that cannot fit before the next effective enabled news/picks due
time. Derive news due time from its actual interval, not the one-minute heartbeat.
If no slot fits, report `waiting_for_routine_window` and the next check; never
change existing schedules or silently shrink the operator's scan budget. An
unbounded repair has no provable automatic slot and requires manual admission.
Bounded manual repair retains the same future-routine slot check. Unbounded
manual repair cannot promise to fit a slot or avoid delaying later routine work.
Do not use the queue's current `eligible=false` cancellation result to represent
this wait. Revalidate at admission and preserve its explicit waiting reason.
Site/admission holds are not failed article attempts. Small routine probes retain
shared pacing; retry of durable nonterminal history work belongs to the worker's
per-article interval. The implementation plan records removal of the obsolete
inline retry control, read-only stored-settings checks and focused regression
evidence. Revised-candidate review and cutover remain separate.

Deadlines are cooperative: save/cleanup and a currently executing browser/native
call may overrun. Check before each expensive scan/click/render batch and each
new navigation; record requested budget and actual stage times. Do not race an
unfinished browser call with a timeout and falsely release its reservation.
Running background work is not preemptible: a later manual/routine request can
still wait for this one bounded article. This design reduces and measures that
delay; it does not promise zero news wait or a hard wall-clock bound.

## Receipts, Investigation And Acceptance

Extend JS/Python operation/result validation together. Record per-article target
revision, scope/mode, requested/actual timing, loaded/new counts, stop reason,
`traversal_terminal`, stage, sanitized error type and next eligibility in existing
job/scan projections. Interrupted/upstream-failed/timeout are not user cancellation.
Show the latest one-article result and pending count without another long expanded
list. Preserve safe diagnostics and existing retention; no full HTML/credentials.

Test durable handoff before routine completion; body-only and enrichment paths;
new replies below old parents; threshold/unknown-size handling; fair retry order;
partial save and newer-revision retention; restart/duplicate alarms; off-peak and
midnight boundaries; effective-news-due admission; deadline/round limits;
single-collector exclusion and uncertain cleanup. Keep API/SDK packages unchanged.

After independent review and an agreed single cutover, observe six real hourly
runs with job duration, deferred/failed reasons, backlog and news queue waits.
Main sync must no longer defer solely for large comment handoff; actual non-comment
failures remain visible. At least one of 9500136/9500140/9500143 must produce a
stored terminal history traversal. Offloading alone does not pass that criterion.
If the bounded worker still cannot finish, report timing/progress and review the
next mechanism; do not claim repeated reopen/retry is an effective checkpoint.

Separately, observe requests already made by the operator's signed-in Firefox
article page: endpoint category, batch shape, reply nesting, timing and apparent
coverage. Do not replay requests, add fetch/XHR, extract cookies/tokens, install a
request hook, grant interception permissions or bypass access protection. This
environment's available Chrome DevTools tools do not establish access to that Firefox
session; operator-side evidence is required if no existing passive trace is available.
Partial batches and DOM-only knowledge cannot prove complete JSON coverage or safe
provider quotas. Report measured findings/unknowns for a separate adoption decision.

No push, direct production edits, failure/review cleanup, forced universe refresh,
App restart or add-on reload. Implementation follows written design/plan approval;
deployment and live operator tests remain separately agreed.

## 2026-10-09 Bounded-Retry Amendment

Approved scope: per-article backoff, persisted numeric stage timing, then a
no-progress safety stop, as three separately reviewable commits. This does not
increase the single-article budget or change saved settings, schedules or data.
Old threads remain pending; age, zero inserts and reaching a visual page bottom
are not proof of complete history or coverage of the latest month.

### Retry Eligibility

Persist revision-scoped best loaded count, best scroll frontier and consecutive
no-yield attempts alongside the existing source-store repair result. A saved
`timeout` or `no_progress` attempt qualifies only with zero new stored IDs and
no improvement in either historical best. The first observed attempt establishes
the baseline; unavailable frontier evidence or a different failure breaks the
consecutive sequence. Store-derived insert/count results override caller counts.
Scroll position is a conservative retry heuristic, never coverage evidence;
changed layout may reset cooling, so effectiveness still needs live measurement.

| Setting | Default | Allowed |
| --- | ---: | --- |
| `comment_repair_backoff_after` | 3 | 1-100 consecutive no-yield attempts |
| `comment_repair_backoff_seconds` | 7200 | 1-604800 seconds |
| `comment_repair_backoff_max_seconds` | 86400 | Initial delay through 604800 seconds |
| `comment_repair_no_progress_seconds` | 60 | 0 disables; otherwise 30-3600 seconds |

After the threshold, delay grows by three per further no-yield attempt, capped
at the configured maximum (defaults: 2h, 6h, 18h, 24h). Progress resets the streak.
A changed target revision ignores the prior cooling/attempt interval immediately,
without erasing the previous receipt; existing global pacing, window and routine
priority still apply. Stale in-flight results cannot cool a newer revision.
Manual Repair Next bypasses cooling as well as the ordinary interval/window,
not site, scope or collector protections. Other eligible articles keep rotating.
The readonly status API and Settings show pending count, cooling count and
per-article cooling time; errors remain unavailable, not a misleading zero count.
No new table or migration is needed, and historical records are not rewritten.

### Timing And Early Stop

`scan_metrics` is an optional fixed-key numeric aggregate in repair evidence,
validated on both JS and Python sides and retained through save, readback,
outbox replay and job history. It totals reading comments, classifying controls,
clicking, loading checks and traversal using the browser's monotonic clock.
Counters distinguish measured rounds, bottom observations, stable-bottom progress,
loading/unresolved/render-wait rounds, clicks and traversal steps. The aggregate
stays under 1 KiB and contains no text, labels, URLs or per-comment identifiers.
Missing metrics mean unobserved, not zero cost. Phase totals do not include native
transport, background settle sleeps or the final extraction; whole-attempt timing
remains separate. A failed save retains measured timing when the scan returned.

`round_ms_total` sums each completed `executeScript` round trip, measured with
the monotonic clock and truncated to integer milliseconds per round. It includes
rounds without page stage measurements; `max_round_ms` uses the same boundary.
It excludes inter-round settle sleeps, navigation, native calls and final extraction.
Totals saturate at the largest safe JS integer. When metrics are present, both
protocol validators require this field; absent metrics remain unobserved.

Subtracting the five page-stage totals from `round_ms_total` estimates residual
time, not purely time outside the page script: it also includes uninstrumented
page work, scheduling and serialization. Check `measured_rounds == rounds` before
attributing stage shares; missing stage measurements are unknown cost, not zero.
Small residual differences can reflect integer-millisecond rounding. Live timing
evidence is required before assigning the large-thread slowdown to any stage.

The monotonic early-stop clock resets on new observed IDs, materialized text expansion,
larger loaded count or a new maximum scroll position, not merely on clicking.
ID/text-length bookkeeping is document-local and discarded with the capture guard.
Scroll comparisons use the same integer precision as the persisted frontier;
stationary fractional pixels do not count as advancement. System clock corrections
cannot alter the idle duration; existing whole-attempt budget behavior is unchanged.
The effective idle window exceeds the normal bottom-confirmation duration; the
entire confirmation interval and its exit observation are excluded. Only repair
uses this safety net. `no_progress` saves partial data, keeps pending work and
releases the collector through the existing confirmed-save/cleanup flow. JS and
Python both accept it; it can never be terminal completion. A scan continuously
advancing toward the existing deadline is still a timeout, not a stall.

Before deployment: offline tests, real JS-to-native save/failure round trips,
mutation checks, desktop/mobile checks and independent review. After separately
agreed deployment: compare daily collector occupancy, ensure cooling items remain
pending and other articles/routine work proceed, then inspect persisted stage
metrics. The private read-only prechange baseline for attempts started on
2026-10-08 Asia/Taipei is 87 completed attempts / 39,262,960 ms (about 10h54m);
this is acquisition receipt duration, not telemetry delivery/job duration.
If DOM traversal remains intrinsically slow, propose operator-side passive JSON
observation separately; this amendment adds no network interception or request.
