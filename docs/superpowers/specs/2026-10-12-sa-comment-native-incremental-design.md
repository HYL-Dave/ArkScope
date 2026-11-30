# SA Comments: Bounded DOM Incremental And Passive Native Index

> Portfolio case identifiers are fictional. Historical counts and operational timestamps are unchanged. Do not use example identifiers to select live records.

Status: proposed for Opus review, October 12, 2026. The operator selected A
built on B, in two separately reviewed/shipped stages. This document does not
authorize implementation, new installed permissions, production migrations,
backfill or deployment. It replaces the incremental algorithm in the October
11 design; the deployed v9 structural/ownership safeguards remain unchanged.

## Goal And Evidence

Make regular updates efficient and accurate without repeatedly expanding an
entire old discussion. Preserve historical gaps, references and all retained
comments. Initial backfill is separate, low-priority work, not a daily task.
Do not raise the single-article limit, retune best-count backoff, or treat
counts/known roots as proof that every reply has been captured.

### Passive Measurements

The operator authorized one ordinary reload per article, no expansion, direct
API calls or replay, and counts-only output. October 12 16:59 Taipei results:

| Article | Index / displayed | Roots | Replies | Replies >= 7 days after their root | Threads containing those replies |
| --- | ---: | ---: | ---: | ---: | ---: |
| 9500129 | 1,120 / 1,120 | 225 | 895 | 49 / 895 = 5.47% | 7 |
| 9500126 | 129 / 129 | 37 | 92 | 0 / 92 = 0% | 0 |

Method: `createdOn(reply) - createdOn(topParentId root) >= 604800 seconds`,
using explicit-offset source timestamps. Denominator is all replies in that
article's observed index, not all comments or recently published replies.
Both indexes had zero invalid dates, negative ages, duplicates, missing parents
or invalid roots; no reply was exactly seven days later. This historical
sample must not be compared directly with the earlier 1.3% recent-store figure.
It cannot predict the daily frequency of old-thread updates.

Earlier two-load checks, more than 24 hours apart, retained all 1,120 and 129
IDs and identical relationship fingerprints. Editing stability remains untested.
Only 31 DOM rows were uniquely matched to JSON in the previous large sample;
3 ambiguous and 17 unmatched rows were not verified. Native IDs were not found
in the inspected DOM. These limits prohibit using a guessed DOM match as ID
authority or claiming every existing row has a native identity.

### Existing Gap Distribution

At 16:56 Taipei the read-only formal v9 store held 1,020 rows for 9500129,
without `native_id`. Of the October 11 private pilot's 1,096 DOM-verified rows,
1,000 local IDs were present and **96 were absent, across 21 root groups**:
20 root rows and 76 replies. Missing rows per group, descending:
`34, 9, 9, 6, 5, 4, 4, 4, 4, 3, 2, 2, 2, 1, 1, 1, 1, 1, 1, 1, 1`.
None of these 96 matched a retained normalized author/full-text signature with
a compatible date. This strengthens the candidate finding, not native identity.

The exact distribution of the apparent `1120 - 1020 = 100` gap is **unknown**.
Twenty retained rows were outside the partial pilot; another 24 site rows were
not captured by that pilot. We cannot establish which of those overlap the
current index. Do not call the 96 candidates all missing native IDs, infer
deletion, or guess the roots of the remaining difference. No new content or
native IDs were saved during these observations. Stage 2's binding pilot must
resolve the true set difference before claiming complete reconciliation.

Receipts and disposable probes are outside the repo in
`<maintenance-root>/sa-native-index-validation-20261011`:
`*-reply-age-counts.json`, `9500129-pilot-gap-counts.json`, and both articles'
baseline/follow-up files. The earlier connection timeout dispatched zero
reloads; the user authorized the successful retry. Only counts/field names and
the earlier keyed fingerprints are retained, not new raw response bodies.

Decision: Stage 1 need not wait for native binding to reduce repeated scans.
Stage 2 follows promptly rather than being deferred indefinitely: the large
sample has meaningful old-root replies, and targeted historical repair is not
possible from article-total arithmetic. Neither stage promises a measured
speedup until its collector receipts exist.

## Shared Boundaries And Data Flow

Reuse the acquisition queue, collector reservation/token, target revision,
owned-tab cleanup, native save/readback and telemetry outbox. No second
scheduler, persistent live tab, new HTTP client or private endpoint replay.
The scope remains articles admitted by the existing article-acquisition policy.
Routine market news/Alpha Picks jobs retain priority; coalesce article work.

Flow: routine same-source count observation -> store-owned work plan -> one
collector-owned bounded attempt -> DOM or native-index/content observations ->
strict JS/native validation -> owner transaction -> durable receipt/readback ->
close owned tabs and release collector. Explicit rejection ends/releases after
the existing failure protocol; uncertainty uses existing readback/recovery,
never speculative completion or the old timestamp-identity comparison.

Persist daily observation/debt separately from historical/structure completion.
The old requirement that an article first finish a terminal structural rebuild
is removed **for bounded incremental attempts only**: otherwise the five large
articles can never benefit. Each root acted on still needs verified current
DOM grouping. Unknown groups stay partial; no scoped attempt can stamp
`structure_rebuilt_at`, full traversal or unseen-in-complete-scan markers.
The existing terminal + all-valid-DOM + current-revision gates remain intact.

## Stage 1: DOM Count-bounded Incremental

No network-response permissions or native-ID fields in this stage.

1. Read the article's exact integer count and source identity. Compare with
   the last accepted observation from the **same source**, not retained row
   count. List and detail counts are separate sources; rounded/stale/missing
   counts are unknown. An initial observation establishes a baseline, not
   historical completeness, and admits at most bounded exploration.
2. Equal exact count: skip this article's incremental traversal. A count check
   may still require opening its page if the routine list has no comparable
   count. Existing content/structure/deep debt and periodic edit checks remain.
   A due deep job is independent; it is not suppressed by this optimization.
3. Positive delta N: confirm `Newest` and actual root containers, then inspect
   top-level rows newest-first without expanding reply groups. Persist new
   rows and reconcile their existing local IDs. If N eligible new rows explain
   this observation's delta under the fences below, stop with
   `count_reconciled`, never full coverage.
4. Otherwise revisit the most recent roots and expand their replies oldest to
   newest until the remaining delta is explained, the proposed 14-day root
   window/5-root overlap is crossed, or the existing recent-scan budget ends.
   Crossing the window is partial when a delta remains. Do not stop a reply
   group on its first known row; its later folded rows can be new.
5. Old retained gaps found incidentally are saved, but rows demonstrably older
   than the count baseline do not explain a new-comment delta. Ambiguous dates,
   changed synthetic identities, unknown grouping, pinned/order exceptions,
   or more additions than N leave reconciliation unknown/mismatched. Negative
   deltas also queue reconciliation; never infer negative new comments.
6. Not found, not comparable, budget exhausted or inconsistent: keep partial
   evidence and coalesce low-frequency deep debt. Do not retry a full scan in
   the same attempt or reclassify a partially saved result as complete.

### Count Ledger And Races

The owner retains source, observed count/time, observation sequence and
outstanding reconciliation debt. Advancing `last_observed_count` does not clear
debt. Example: 100 -> 103, only one addition found -> two unresolved; another
103 can skip daily traversal but must retain that debt. A later 105 creates a
new +2 observation, not a new +5 or an erasure of the older unresolved work.
Count equality means only a count check, since deletion plus addition can net
zero. Count and content saves use an idempotent attempt/observation key, so
outbox replay cannot count additions twice. An older attempt cannot supersede
a newer observation or clear its target revision.

Each delta belongs to an observation interval `(previous, current]`, not to
whatever appeared during the subsequent traversal. Credit only a first-seen
local ID whose trustworthy publication-time interval falls wholly inside that
interval and has not already been credited. Capture observation start/end and
timestamp precision/clock uncertainty; boundary overlap, an unbounded clock
difference, stale count evidence or an unknown date makes assignment unknown.
Rows created after the upper observation fence are saved but cannot settle
that earlier delta. Retain their first-seen evidence so a later count can use
them without requiring another insertion or double-crediting them. A row
eligible for multiple outstanding intervals stays unassigned, not allocated
to whichever debt is oldest. Count reconciliation is still not set completeness.

Source changes start a separate baseline. A list count cannot erase detail
debt. A new revision makes bounded incremental work eligible, not an immediate
deep scan. New/never-reconciled articles retain initial-content debt even after
an equal-count skip. No runtime comparison uses `SA total - local row count`.

## Shared Low-frequency Deep Work

Deep work is due for unresolved count/index debt or a periodic content audit,
including unchanged articles. Proposed default: weekly per article with an
aggregate 1,200-second daily admission budget. Keep current single-attempt cap,
backoff, spacing and allowed window; the design does not modify saved values.
Admission is subject to both the deep minimum interval and existing cooldown,
including after timeout/failure. New count revisions cannot bypass these or
the daily ledger. Rotation prevents one large article from starving others.

Reserve a whole configured attempt before admission; account actual collector
hold time including navigation/save/cleanup. Unknown prior occupancy after an
interruption conservatively retains its reservation until readback resolves it.
Midnight accounting follows the existing explicit repair timezone, with actual
overlap split across dates and start-date totals also retained for historical
comparison. Daily admission is bounded, not a promise that cooperative script
overrun is zero. Do not release a collector while its tab still captures.

Manual Repair Next remains an explicit deep attempt with the existing manual
cooldown/window bypass; it records manual occupancy separately and cannot
bypass ownership, site restrictions or receipt validation. It is not silently
triggered by the new scheduler. No full-library backfill is part of rollout.

## Stage 2: Passive Index And Content JSON (Firefox Only)

### Permission And Scope

Add Firefox MV3 `webRequest`, `webRequestBlocking` and
`webRequestFilterResponse` using the existing `https://seekingalpha.com/*`
host access. Do not add hosts, cookies, debugger, request-header or service
worker-script permissions. Chrome lacks `filterResponseData`; its build keeps
Stage 1 only and has no new permissions or interception shim. Capability
detection and separate manifests must enforce this, not a browser-name guess.

Observe only the active collector's own approved article tab, top frame,
document/navigation generation and attempt. Create/register a blank owned tab
and arm observation **before** navigating to its approved article URL; current
create-with-URL then register ordering can miss the initial index. For reused
owned tabs, bind the next navigation generation before the ordinary navigation.
Never attach to arbitrary user-opened SA tabs or replay a request missed at
startup. Missed/cached/unavailable responses mean fallback, not forced reload.

Endpoint allowlist: the site's versioned `/api/vN/researches/{article_id}/`
`comment_maps` and `comments` paths only, constrained to the admitted article
and GET responses initiated by that article document. Query values are used
only for in-memory scope checking when needed, not persisted or modified.
Do not inspect cookies, request headers, authorization, unrelated bodies,
frames or third-party traffic. A redirect, owner loss, tab close, navigation
change, cancellation or setting-off event disconnects filters and clears
ephemeral observations; no stale data crosses to the next article/attempt.

### Stream Safety And Bounds

- In each `ondata`, immediately write the original chunk unchanged, before
  copying, parsing, hashing, messaging or awaiting anything. No `suspend`,
  transformed output, concatenation-before-forwarding or network retry.
- Buffer only a bounded duplicate: proposed 8 MiB per response, 16 MiB aggregate
  retained byte copies per attempt, at most four active filters, 20,000 index
  rows, 128 KiB decoded text per comment. Limits are safety bounds, not larger
  capture budgets. Exceeding a bound abandons observation and disconnects;
  the page response continues without a held buffer. No truncated index use.
- On copy/parser/validation/observer failure, promptly disconnect and drop
  copies. On normal completion, close the forwarded stream before processing
  its duplicate outside the data callback; then release each buffer. Bound
  parsed row/string counts as well as byte copies. No raw response persistence,
  console body logging or telemetry containing content/author/URL/IDs.
- Browser/network stream failure is recorded as unavailable, not as proof of
  successful passthrough. Cleanup is idempotent across stop/error/cancel. Test
  injected observer failures against the page's complete byte result. Firefox
  controls fatal network failures; do not promise recovery of an already
  failed network stream or literally zero observer CPU overhead.

These safeguards are essential because Firefox's filter controls the response,
not a read-only mirror. Permissions and stream lifecycle follow
[Mozilla filterResponseData](https://developer.mozilla.org/en-US/docs/Mozilla/Add-ons/WebExtensions/API/webRequest/filterResponseData)
and [StreamFilter](https://developer.mozilla.org/en-US/docs/Mozilla/Add-ons/WebExtensions/API/webRequest/StreamFilter).

### Validation And Binding

Treat every site response as untrusted data. Whitelist normalized fields and
bound rows, strings and nesting. The index requires unique decimal native IDs,
valid explicit-offset `createdOn`, typed `parentId`/`topParentId`/`pinned`, all
same-index parent/root references, roots actually top-level and no cycles.
Require a single fully received index with a trustworthy matching page total;
partial/paginated/contradictory indexes cannot claim alignment or absence.
Unknown shapes/types, duplicate conflicts, count mismatch or resource limits
produce `index_unavailable` with a bounded reason and automatically use Stage 1
within the **remaining** daily-attempt budget. Never restart its timeout.

Native ID and text are bound by a validated page-loaded **content JSON object
that contains both**. Do not attach index IDs by array position, visible order,
same timestamp, mention or total count. Keep native parent/root values separate
from DOM root and mention-inferred addressee. Preserve the provider's parent
field without claiming it is the addressed commenter or a verified direct
conversational reply; `topParentId` denotes the source thread root.

To act on DOM controls, map a JSON root to its currently mounted DOM row only
with a unique compatible full-text/author/date match and verified root group
in the current document. Recheck the anchor before each click/remount. A text
match alone in a partial candidate set is insufficient. If any required
identity evidence is unavailable or conflicting, leave the DOM/native mapping
unconfirmed and preserve debt. No ambiguous match receives `native_id`.

### Incremental Algorithm

1. Compare a valid index snapshot with confirmed stored native identities and
   normalized content already held pending legacy reconciliation. Track
   missing content separately from unresolved local-ID binding; don't fetch
   the same quarantined content repeatedly just because binding is uncertain.
2. Group missing native IDs by `topParentId`. Scan new root rows and traverse
   toward target root anchors without expanding unrelated groups. Expand only
   mapped target threads, consuming the content JSON generated by those normal
   UI actions. No direct request construction, request replay or hidden fetch.
3. Known IDs with unchanged semantic content hashes do not rewrite content or
   invalidate research snapshots merely because they were reobserved. Real
   vote/relationship changes keep their separate existing reader semantics.
   Same confirmed ID with changed hash updates
   in place, including shorter edited text; old longer-text-wins merge is not
   valid for a confirmed native edit. Keep authorship/date conflicts unconfirmed.
4. Stop when all target content is saved/verified or budget expires. Missing
   anchors, unbound IDs and late content remain partial with a resumable target
   set, fairly rotated next time. An index that did not change still has work
   when initial content is missing; equality must not hide backfill debt.
5. After a valid complete index, retained native IDs absent from it receive
   `not_in_latest_index`, never deletion. Reappearance clears that marker.
   Partial/malformed indexes cannot set absence; no DOM-complete absence flag
   is forged. Non-native legacy rows remain unconfirmed, not absent.
6. A newer index/revision or conflicting content arriving mid-attempt prevents
   old-snapshot finalization from certifying current alignment. Record the
   snapshot actually checked; enqueue the newer work. Never refresh the page
   just to manufacture a stable fence. Native coverage is an observation as of
   that snapshot, not a guarantee about future changes.

Edits are only discovered when content is observed again or a low-frequency
content audit reaches it; `createdOn` is not an edit marker. The index does not
detect edits to unchanged IDs. An apparent disappearance/addition with highly
similar content is a review candidate, not permission to merge IDs or delete.
No document or UI may claim that SA preserves IDs through editing yet.

## Owner Storage And Reader Contract

All schema changes go through `src/sa_capture_store.py`, with additive migration,
row/reference preservation and read-only older-store compatibility tests.
The market-news candidate owns v10. Reserve the next reviewed version for
Stage 1 (v11 if unchanged), then Stage 2 (v12 if unchanged); never reuse v10.
Stage 1 implementation/rollout is based on the separately approved publication
candidate and its owner migration. If v10 has not cleared that gate, do not
ship dependent migrations; rebase/review explicitly if the sequence changes.

Stage 1 adds owner-managed per-article/source count observations, outstanding
reconciliation/deep state, idempotent attempt receipts and the daily admission
ledger. Keep distinct: last observed count, count-reconciliation result,
historical/structure debt, last attempted/last complete audit, and next due time.
Do not overload existing `comment_repair_result` as the only durable state.

Stage 2 adds nullable native ID, native parent/root IDs, content hash/version,
identity-binding status/source and index-presence evidence. Retain existing
local `comment_id` and numeric row PK, citations, signal references, DOM
`root_comment_id`/source, and addressed-comment fields. Enforce a partial unique
index on `(article_id, native_id)` where native ID is confirmed/non-null.
Native references may exist before the corresponding local row; validate them
against the index, not against an invented local FK. Do not mark JSON-derived
roots as `root_relation_source='dom'`.

The owner also needs normalized index membership plus a **bounded pending
content/binding area** for content whose native ID is known but whose legacy
local row is not uniquely identified. This holds whitelisted comment fields,
not raw HTTP responses, and avoids creating a duplicate legacy comment or
discarding content. Cap pending content at 8 MiB encoded per article and
64 MiB globally, in addition to 20,000 IDs and individual text limits; persist
byte accounting in the owner transaction. At capacity, stop admitting new
pending content with explicit debt, without evicting unresolved records or
holding the page/collector. Spill neither raw buffers nor unbounded diagnostics
to disk. Clean up reconciled staging, not retained history. Pending data survives
restart and does not count as confirmed local-row binding or publish duplicate analysis.
Read pending content in the same bounded chunks as native transfer; never load
an article's entire pending area or the global 64 MiB into one response/worker.

Reconciliation order: existing confirmed native binding; otherwise unique
deterministic legacy author/date/text identity compatible with the content JSON;
otherwise unconfirmed pending binding. Ambiguous or conflicting candidates
are never selected by first-match. For the first implementation, allocate a new
local PK for an unbound native ID only when the article has **zero unconfirmed
legacy rows** (including an article with no previous data), all existing native
bindings are unique, and the validated content object agrees with the current
index. Check this predicate inside the owner transaction. First-seen native ID,
absence of an exact text match, a new timestamp or a changed hash is not proof
that it is a different legacy comment. Otherwise retain normalized content and
binding debt in the pending area. This conservative gate may delay publishing
new native content for a partially bound article; report it, do not bypass it.
Relaxing the predicate needs separate evidence and review.
An edited legacy comment without a native binding may remain unconfirmed;
do not guess from similarity. No bulk delete, PK rewrite or clearing/reimport.

`content_hash` covers versioned normalized semantic text (including link targets),
author identity and source publication time, excluding likes, capture time,
scan IDs and volatile page formatting. Preserve text/link semantics during
normalization; do not execute source HTML. Changes to relationships are tracked
separately. Observation-only timestamps never enter research snapshot hashes.

Native transfer is bounded and idempotent: <=128 records and <=256 KiB encoded
per chunk (split on either bound); an individually oversized record stays
partial. Index chunks stage under article/attempt/generation/sequence; finalize
only after validated total count/fingerprint, complete chunk acknowledgement
and current target-revision CAS. Truncated or missing chunks cannot promote
coverage. Commit comments/bindings/count/debt and receipt atomically at their
owner boundary; readback distinguishes committed/rejected/unknown. Typed
JS/Python protocol versions, save, failure, projection, replay and App readers
must change together with real JS-to-native round-trip tests.

### Honest Status

App article/comments view, Settings health/repair summary, extension popup,
job history, API/MCP and research readers distinguish:

| State | Meaning |
| --- | --- |
| Count unchanged / count reconciled | Stage 1 observation only; never all-content completeness |
| Index unavailable | Stage 2 could not validate the snapshot; Stage 1 fallback and reason shown |
| Partial / native identity unconfirmed | Missing content, ambiguous binding, budget or scope debt persists |
| Index aligned at T | Every validated index ID at T has confirmed bound content; not a claim all edits are fresh |
| Last complete content check T / never | Independent freshness of content/edit audit, only advanced by a complete verified sweep |
| Deep due / cooling until T | Historical work remains pending, not completed |

Advance the complete-content check only when every ID in the same validated
index snapshot has fresh content observed in that audit and a confirmed local
binding, with all chunks committed and no newer known revision. Merely finding
previously stored content for every ID can establish alignment, not a fresh
edit audit. A changed index or missing content keeps the audit incomplete.

Keep DOM terminal/structure evidence separate from index alignment. An index
may align without a terminal DOM traversal; that cannot stamp a DOM rebuild.
Conversely, a terminal DOM pass does not establish native identity by itself.
The index/receipt tables are internal; public research fields contain semantic
identity/relationships/presence and concise coverage, not raw staging or scan
timestamps in fingerprints. All content remains untrusted research material.

## Settings And Installation

Proposed new settings (design defaults only, no saved-value changes now):

| Setting | Default / bounds | Stage |
| --- | --- | --- |
| Recent root window | 14 days / 1-90 | 1 |
| Older root overlap | 5 roots / 3-20, no reply expansion outside window | 1 |
| Deep minimum interval | 604800 s / 86400-2592000; 0 disables automatic deep work | 1 |
| Automatic deep daily admission | 1200 s / 600-7200; 0 disables; must fit configured deep attempt | 1 |
| Passive JSON observation | false until explicitly enabled | 2, Firefox only |

Reuse existing recent-scan limit (default 60 s), repair cap, spacing, window
and backoff values. Preserve operator settings when adding defaults. If a
saved zero/unlimited attempt cannot fit a bounded automatic admission, leave
automatic admission unavailable with a reason; manual mode keeps its explicit
intent. Do not silently raise a budget or reinterpret an old unlimited value.

Turning JSON off disconnects current observers, drops uncommitted JSON work
and executes exactly the Stage 1 path within remaining budget. Previously
stored native identities/content are retained but not consulted to silently
enable Stage 2 targeting. Missing permission/unsupported browser does the same.
Turning off does not revoke permissions at browser level automatically.

Stage 2 update instructions must accompany its candidate/build:

1. Wait for collector idle; disable the Firefox extension and close only its
   acquisition tabs. Coordinate App shutdown, WAL-safe backups and the reviewed
   owner migration/frontend/native/extension rollout. Do not touch Gateway.
2. For a temporary add-on, use `about:debugging#/runtime/this-firefox` -> Reload,
   or load the newly built Firefox `manifest.json` if the temporary add-on was
   removed. For a packaged add-on, accept the update's new permissions before
   re-enabling. Firefox may describe web-traffic/site-data access broadly;
   exact localized wording depends on the installation channel. The actual
   new manifest entries are the three permissions above, with SA-only host
   scope; there is no request to read browsing data from all sites.
3. Verify the popup reports passive observation available but off; enable its
   Settings toggle deliberately after approval of the two-article pilot. Declining
   the update/toggle keeps the separately shipped Stage 1 version usable.
4. Test no new permissions in Chrome and automatic fallback when unavailable.
   Document the installed-build permission check, not just the source manifest.

Rollback requires agreement and inspection of new settings, owner version and
unsent outbox/chunks. Old strict validators cannot be assumed to accept them.
Switching the Stage 2 toggle off is the supported behavioral fallback, not a
database downgrade or automatic restoration of a whole backup.

## Cost Scenarios And Acceptance

Reference: the Chrome large pilot consumed 610.224 s and 298 expansion/control
clicks, ending partial. It is not a Firefox collector benchmark. The fresh
count-only probes took 4.526 s and 3.518 s after connection, excluding debugging
handshake and without content/collector work. Do not compare these directly
as a production speedup. The older live baseline is 87 attempts / 10.91 h/day.

Daily model: Q * page/count/save/cleanup + changed-article targeted work + actual
deep/audit occupancy + cooperative overruns. This includes unchanged articles'
page checks where a comparable count is not available from routine metadata.

Illustration, not measured forecast: keep Q=87, assume 20 changed articles/day
and 10-30 s overhead per article. Stage 1 assumes another 18-46 s per changed
article (roughly 3-8 of the prior measured 5.756 s round+wait). Stage 2 assumes
6-18 s for accessible target groups (1-3 rounds), an unverified best-case
locality assumption. With a full 20-minute deep allowance:

| Planning scenario | Daily occupancy before overruns |
| --- | ---: |
| Stage 1 | 40.5-78.8 min |
| Stage 2, target groups accessible in 1-3 rounds | 36.5-69.5 min |

These estimates fail when counts are often unknown, targets are far below the
viewport, folds require many clicks, initialization dominates, or many articles
change. At 87 capped 60-second incremental scans plus 30 s overhead each and
20 min deep admission, the scenario is 150.5 min before overruns. The proposed
caps bound scheduled work; they do not ensure it finishes. The 21 candidate
gap threads do not imply 21 clicks: the largest holds 34 candidate missing
rows, root traversal still costs time, and the unseen tail is unknown.

The large sample's historical 5.47% late-root replies prioritizes native
targeting for accuracy, not a specific daily savings claim. Replace all
assumptions with the two-article pilot and a subsequent normal-day receipt
comparison using the same whole-collector definition as the baseline.

For 9500129 specifically, the observed unchanged total predicts zero daily
incremental expansions once a comparable count baseline exists; it does not
cancel its historical debt or due audit. Native targeting of that debt cannot
yet be costed precisely: the 96 candidate rows occupy 21 groups, but the true
native missing set and clicks per target group are not known. Neither 21 clicks
nor a proportional `21 / 225` share of 610 s is justified. Retain a bounded
60-second incremental attempt and low-frequency capped deep attempts; report
actual expansion counts after binding rather than inventing a repair ETA.

## Verification And Rollout Gates

Stage 1 tests: exact/rounded/missing/source-changed counts; initial baseline;
equal count with historical debt; 100->103 partial->103->105 ledger; new roots
versus old-root replies; arrivals after the count fence without clearing older
debt; delayed credit of an already-saved row; ambiguous/overlapping observation
and clock bounds; newest roots/oldest-first folded replies; pinned/unknown
structure; count-decrease and deletion+addition; partial save/replay/stale
revision; no full-coverage stamp at count stop; unchanged article still eligible
for a due deep edit audit; daily admission, midnight, fair rotation, cooldown,
routine priority and unchanged ownership recovery.

Stage 2 fixtures use the observed index/content response shape with synthetic
values: new root, old-root reply, same-ID text shortening/edit, disappearing and
reappearing IDs, duplicate/orphan/cyclic index, malformed types, conflicting
content, foreign article/tab/document, cross-navigation late response, ambiguous
legacy/DOM identity, unknown author/date, same visible text in different roots,
resource caps, cached/missing response, permissions off, cancellation, chunk
loss/replay and stale-finalization. Include pending per-article/global capacity,
bounded reads, zero-unconfirmed-legacy admission and incomplete fresh-content
audits despite aligned IDs. No raw live content enters fixtures.

Required mutations: defer/remove immediate passthrough; accept malformed index;
bind an ambiguous DOM row. Each must make the targeted test fail. Also mutate
equal-count clearing history debt, old result advancing current index coverage,
timestamp-only rescan changing research fingerprint, edit using longer-text-wins,
and partial index marking rows absent. Test observer failures/overflow with
multiple chunks and verify the page receives identical bytes without waiting
for parsing. Run a real Firefox local-server filter gate as well as fake stream
tests, then complete SA/protocol/readers/Settings regression sequentially with
`tests/offline_runner.py`, frontend/typecheck/build and both hygiene modes.

Pilot articles: 9500126 and 9500129. No full-library backfill. After each stage's
independent review/deployment approval, record navigation/scan/save/cleanup and
whole collector duration, expansions, queue waits, source counts, found/saved
IDs, unknown bindings, index fallback, coverage/debt and collector release.
At least one real newly published native ID must arrive naturally between
Stage 2 observations, with content saved and root correctly bound. If no new
comment appears, wait; do not post test comments or call an API to manufacture
acceptance. Include a folded/old-root reply sample if naturally available;
otherwise explicitly retain that live-test gap despite fixture coverage.

Report both articles against their prior 37.299 s / 31-click and 610.224 s /
298-click pilots, noting Chrome/Firefox and initial-backfill/incremental
differences. No new protocol failures, lost outbox receipts, recovery incidents,
missed normal syncs, deleted history or rewritten citations are acceptable.
Index alignment and real new-comment capture are acceptance items distinct
from reduced occupation. Full-day metrics include deep work, not just fast
incremental successes.

## Delivery Sequence

1. Opus reviews this design and evidence limits, including unmeasured true
   native gap distribution and proposed settings/migrations. Then write the
   implementation plan; no product behavior changes in this document batch.
2. Stage 1 in its own branch/commits: owner ledger/admission + bounded DOM flow
   + honest reader/Settings/receipt contract + tests. Review and ship independently.
3. Stage 2 separately: passive Firefox transport + native binding/storage +
   targeting/fallback + permission guide/tests. Review before the approval-gated pilot;
   do not smuggle permissions or new wire payloads into Stage 1.
4. Full backfill requires separate approval after pilot evidence. No deletion
   or historical reset is needed. Official harness and later work remain
   separately prioritized.

The publication candidate `8303c12b` and test increment `4de519c1` are an
independent batch; `24950785` has Opus full-backend approval but still awaits
operator maintenance time. A possible combined publication/v10 rollout needs
its own final review and approval. This design does not move master, activate
a setting, update Firefox or migrate a database.
