# SA Comment Structure Pilot

> Portfolio case identifiers are fictional. Historical counts and operational timestamps are unchanged. Do not use example identifiers to select live records.

Status: Opus approved `7893ebc7`, deployed October 11 with capture-store v9.
The first natural partial 9500129 scan retained all 1,020 rows, verified 995 DOM
memberships, and released the collector without false completion/absence marks.
Small pilot passed, large pilot partial; no full backfill was enabled. The
pre-deployment serial regression was 3,605 passed, 0 failed. The evidence below
describes the earlier private pilot, not a complete production rebuild.

## Contract

- The parser reads the actual root row and reply container. `root_comment_id`
  refers to the root itself or the root of the containing reply group. Unknown
  shapes, duplicate identities and skipped rows cannot claim complete structure.
- Mention-inferred addressees use `addressed_comment_id` and
  `addressed_relation_source`; legacy `parent_comment_id` is retained, explicitly
  not DOM ancestry. Both native and writer identity reconciliation remap the new
  references, preserving retained comment IDs.
  An exact retained ID wins over a duplicate signature. Ambiguous retained
  matching or many-to-one normalization cannot certify any affected root or its
  dependent references, even during a partial scan.
- Store-owner schema v9 adds observation provenance and completion/absence
  fields. Only terminal history coverage, complete row grouping and the current
  target revision can stamp `structure_rebuilt_at` or mark old rows unobserved.
  No comment is deleted. Partial reappearance clears an absence marker; unknown
  observations do not erase previously verified root membership.
  Quick-capture observations are recorded before that same transaction requests
  a newer repair revision; genuinely stale incoming revisions remain rejected.
- Read-only v8 stores remain readable as unknown structure. Semantic structural
  changes invalidate paginated reader snapshots. Research reads expose only
  roots, root sources, inferred addressees/sources, and an absence boolean (null
  on pre-v9 stores); per-scan IDs, times and structure versions stay in the store.
  Article-level structural receipt fields are also excluded. Repeated absence
  observations remain `true` rather than exposing a new scan ID on every scan.
  Refreshed acquisition timestamps do not invalidate unchanged evidence; a
  missing/present transition, changed coverage, text, votes or relationships does.
  A history scan's reference time is not semantic; a recent window's cutoff is.
  Displayed capture times still report the current receipt. The grouping pass runs at final
  extraction, not on each scroll round.
- The retained research reader's default body page is 2,400 characters (shared
  by all tool exporters), reserving space for two comments and semantic coverage
  inside the existing 8,000-character native insertion budget.
  Removing receipt fields alone does not permit a universal return to 3,500:
  the populated long-comment/reference/coverage fixture with real-length IDs
  measures 8,954 characters at 3,500, versus 7,854 at 2,400 through both native
  serializers. Arbitrarily larger metadata or
  explicit pages still use the existing typed oversize response, never JSON cuts.
  Explicit page controls, complete continuation and the unpaged UI reader remain
  unchanged. The global budget is not increased and evidence is not truncated.
- No new timing settings, stopping rules, schedules or incremental collection
  behavior are enabled in this slice.

## Live Method

The operator enabled remote debugging on their already authenticated Chrome.
The separate automation browser was blocked and was not used further. No cookie
copy, hidden requests or private endpoint replay was used. Two existing article
tabs are observed through an isolated CDP world, using the unchanged production
`scrollToComments` and `scanPage` functions, 600-second budget and 60-second
no-progress safety net. This is not an installed Firefox extension trial.

Private captures and isolated replay stores are under
`<maintenance-root>/sa-dom-structure-pilot-20261011` (captures contain
comment text and are not committed). Formal data is read with `mode=ro`,
`query_only` and a snapshot transaction. Only the two target articles and their
comment/signal rows are copied into new private stores. Replay uses the actual
native normalizer and backend writer; no formal collector or native host runs.
Consequently the elapsed times below are **pilot elapsed time**, not measured
formal collector occupancy or a Firefox efficiency improvement.

## Current Evidence

| Article | Capture | Elapsed | Expansion/control clicks | Parsed | Unknown |
| --- | --- | ---: | ---: | ---: | ---: |
| 9500126 | terminal, five quiet bottom rounds | 37.299s | 31 | 129 | 0 |
| 9500129 | timeout, no quiet bottom confirmation | 610.224s | 298 | 1,096 | 0 |

9500126's displayed count is 129. Private replay preserves all 129 retained row
IDs and signals, with 0 new, 0 changed and 0 absent comments; the structural
completion timestamp is written only to the private store. No leading-mention
DOM roots occurred in this sample.

The 9500129 sample confirms `c21367a7294d189f3024` (August 25 09:38)
belongs to DOM root `73a2c069a8b9d7f837f4` (August 24 09:50), independently of
the missing legacy parent. The expanded August 30 17:57 reply
`34af5d5e7adb665e1bab` belongs to root `c4573d0b9d2676da0025`; its separately
inferred addressee is `5f7b6e9d33c4f4352995`. Dates are the existing canonical
identity representation of SA browser-local display, not a new UTC claim.

9500129 yielded 220 DOM roots and 876 replies, including 12 actual roots whose
text starts with a mention. All captured rows have known membership, but that
does not prove the unvisited tail. The page displayed 1,120 comments. Isolated
replay starts with 1,015 retained comments: 995 overlap, 101 are newly found, and
20 retained comments were not seen in this partial attempt. All retained IDs,
text and signals remain; the resulting private store contains 1,116 comments.
No row is marked absent and `structure_rebuilt_at` remains NULL. None of the
101 newly found comments was written to the formal store.

The configured scan budget stayed 600s. Observed scan elapsed was 609.436s,
including an already-running round crossing the deadline; final extraction
brought the complete pilot to 610.224s. This slice does not change that behavior.
The last complete observation was not at the bottom and still had loading and
three expansion clicks. A separate passive progress connection timed out; the
main capture nevertheless returned its own timeout receipt and private export.

## Timing Evidence

`measured_rounds == rounds == 115`, so the stage totals are comparable:

| Measurement | Milliseconds |
| --- | ---: |
| Round-trip total | 426,781 |
| Read comments | 9,481 |
| Classify controls | 14,469 |
| Click controls | 1,967 |
| Loading checks | 540 |
| Traversal | 43,007 |
| Unmeasured within round-trip total | 357,317 (83.72%) |
| Outside round trips | 182,655 |

The outside-round duration is consistent with the existing roughly 1.6s waits.
The 357s remainder is **unmeasured**, not established transport overhead. The
separate [approved diagnostic](SA_COMMENT_DISPATCH_TIMING_20261011.md) measures
dispatch -> page entry -> return without changing traversal. Do not infer a Firefox improvement from
this Chrome/CDP trial or start full backfill to compensate for the partial scan.

The measured stages sum to 69.464s, about 0.604s per round; the complete round
trips average 3.711s per round. Those are different measurements, not 3.7s of
total work for the entire article.

## Reply-count Evidence And Next Efficiency Gate

An additional passive read of the existing 9500129 Chrome tab found 1,096 rows
and two remaining reply footers. Both controls display plain `See More Replies`
without a number; neither has a count in its aria label, title or the sampled
count attributes. The buttons expose only `class`, `data-test-id` and `type`.
The private bounded report is `9500129-reply-counts-1791693136794.json` in the
evidence directory. No scroll, expansion, navigation, network request or store
write was initiated by this probe. This is a two-button observation, not proof
that SA never exposes counts in another state or a network response.

### Authorized Passive Response Observation

The operator separately authorized at most two normal reply-button clicks on
the existing 9500129 tab. The first attachment timed out before connecting.
After the operator accepted Chrome's debugging prompt, the next attachment
confirmed one expansion from 1,096 rendered rows, with three rows in that reply
group. A subsequent CDP operation timed out before a usable response summary was
retained. A possible second dispatch cannot be ruled out; the original allowance
was treated as exhausted, not automatically retried.

The operator then explicitly approved at most one additional expansion, with a
two-minute outer limit. The private observer was corrected to persist bounded,
filtered summaries at every stage and on failure, and to distinguish dispatched
from confirmed clicks. This additional attempt finished normally with exactly
one confirmed click, starting from 1,098 rendered rows and three in that group.
One normal page response was observed:

| Field | Observed shape/value |
| --- | --- |
| HTTP status | 200 |
| `data` | 13 comment objects |
| `data[].id` | string, present in all 13; values not retained |
| `data[].attributes.parentId` | number, present in all 13; values not retained |
| `meta.page.size` | 13 |
| `meta.page.total` | 1,120 |
| `links.next` | null |

The filtered report is `9500129-passive-replies-1791694730362.json`, outside the
repo. No raw response, author, text, cookie, token or request URL was retained;
no endpoint was replayed or called directly. A field whitelist bounded the
inspection, so absence from this summary is not proof that an arbitrary
differently named field never exists.

`parentId` is an available relationship signal, but its meaning (thread root
versus immediate parent) has not been cross-checked against DOM membership.
The 1,120 total matches the whole article's displayed count, not a proven count
for this reply group. A null next link describes this observed response's
pagination, not full-article completeness. Thirteen returned objects are not
thirteen proven new comments, and no new comments were stored by this observer.
No independent per-thread change counter was established. No further clicks or
whole-article scan were performed after the separately approved attempt.

Thread membership can now identify new roots and associate observed replies,
but cannot identify every changed old thread without an independent change
signal. Do not enable the per-thread count optimization on this evidence.
The existing design's fallback is bounded expansion of in-window roots plus
low-frequency deep reconciliation; an old root's new folded replies remain
explicitly outside the daily root-window guarantee. Article-total count changes
can queue reconciliation, but cannot locate a changed root or prove completeness.
Rendered reply-row counts are lower bounds, not total reply counts.

The next measurement-only batch should separate background dispatch, page entry,
page exit and background receipt using monotonic clocks with explicit clock-origin
validation. Missing/incomparable clocks must leave the measurement unknown, not
produce negative or fabricated delays. Keep an unchanged 600s cap and traversal;
compare only equally measured rounds. Even measured pre-entry delay identifies
where time passes, not by itself whether page rendering is the cause.
The small passive response observation above does not authorize automatic JSON
capture or private endpoint requests. Any further response-based collector needs
a separately reviewed contract and pilot; do not infer selective expansion from
an article-level total or an unverified parent field.
Deleting retained comments would not reduce page expansion/rendering costs and
is not needed to rebuild structure in place.

## Verification And Remaining Gates

### Opus Increment

The G3 regression exercises both normalization boundaries, a non-DOM root and
a non-DOM reply, and `mention_inferred`/`unknown`/missing sources. Allowing
`mention_inferred` in the production DOM-source guard causes four normal test
failures in 0.69s under a 30s outer deadline, not a hang; the guard is restored.

New read tests cover all excluded receipt fields, semantic membership/source/
addressee/absence changes, real unchanged rescans through the store, history vs
recent-window reference times, and acquisition-time missingness vs refreshing.
Both bounded and unpaged readers omit structural scan receipts; raw store
provenance is preserved. The native-envelope test uses 20-character IDs and
real OpenAI/Anthropic tool adapters/serializers, not a guessed JSON encoding.
Default pages measure 6,763-7,854 characters; explicit 3,500-character pages
measure 7,863-8,954, with oversized cases returning intact typed failures and
the same continuation snapshot. No global budget was increased.

Fresh independent review caught missing comment timestamp presence in the
snapshot and insufficient native-budget fixture fidelity. Both are corrected;
the former had two RED cases before the fix. Passive-probe privacy testing also
caught arbitrary attribute-name leakage; only whitelisted names are now output.
The full run was intentionally interrupted after 715 passes to apply review
corrections, not counted as a completed regression. The final focused suite passed
284 tests in 26.57s. The final serial all-SA/shared-reader suite passed 3,605 tests
in 919.31s, with real browser acceptance enabled, no skips and no failures. It
used `tests/offline_runner.py`, all `tests/test_sa*.py` and the same five shared
reader/output-policy/lifecycle/service/agent files as the original candidate.
Frontend app code is unchanged; frontend tests/build were not rerun for this
read-contract increment. Private logs retain the earlier failures and aborted
run, not just the final `review-all-sa-final.log`.
Both repository hygiene modes, the passive DOM probe's JavaScript syntax check
and staged/unstaged diff checks passed after the increment. The final focused,
serial, mutation and RED logs plus native-envelope XML are also retained in the
private evidence directory.
The response observer's synthetic privacy self-test also passed; it verifies
that raw IDs, prose, authors, linked tokens and included user attributes do not
reach the filtered summary. This does not substitute for live semantic mapping.

### Original Candidate

Related regression initially: 230 passed. Fresh independent read-only review
found three edge cases (ambiguous retained IDs, many-to-one normalization and
self-advanced quick-scan revisions); five reproductions failed before the fixes
and then passed. The revised focused suite passed 76 tests; migration rollback
and related schema/native/company/body regressions passed 198 tests.

The first full run was interrupted after 1,008 passed and two old-v6 fixture
failures (the synthetic old stores retained v9 columns). Fixtures were corrected,
including remaining v1/v3 shapes, without weakening migration preconditions.
The next complete run ended with 3,552 passed and two reader-budget failures:
new structural metadata pushed default long-comment pages above the existing
8,000-character native envelope. Expanded tests also populate scan provenance;
the largest fixture measured 9,654 characters before the default-body-page fix,
7,654 after. The revised relevant suite passed 454 tests. The final serial
all-SA/shared-reader run passed all 3,556 tests in 909.48s, with real browser
acceptance enabled and no skips or failures. It used `tests/offline_runner.py`,
all `tests/test_sa*.py` plus retained-research, output-policy, lifecycle-tool,
service-API and agent regressions. Both repository hygiene modes, JavaScript
syntax checks and `git diff --check` passed. Private logs retain the interrupted
and failed runs alongside the final `all-sa-ready.log` in the evidence directory.
Seven structural mutations were caught: inferred mention used as root
(2 failures), missing native remap (1), missing writer remap (1), timeout stamped
complete (1), recent scope stamped history complete (1), stale revision replacing
a root (1), skipped DOM rows accepted (1). Each used a 30-second outer limit and
failed normally in under 2 seconds, without hanging. All were restored.
An eighth mutation restores the old 3,500-character default body page: all four
budget cases fail in 1.05s with the same 30-second outer limit; restored before
the final run. No failure is counted as a pass. Frontend app code is unchanged;
the app build/frontend suite is not rerun for this extension/native slice.
Both live exports were replayed into fresh private stores after the review fixes;
counts and preservation results above remain unchanged.

Opus reviews the complete candidate and live limitations before any deployment.
Full pilot acceptance is not met: 9500129 is not terminal. Full backfill and
incremental activation are not authorized by this report.
Actual Firefox collector occupancy/release remains a coordinated rollout gate;
the real extension-wire/native round-trip test uses an isolated collector.

This is a schema migration: the old v8 writer cannot simply restart against v9.
Any rollout requires the normal private WAL-safe backup and coordinated backend
restart plus extension reload. Any rollback requires a separately reviewed,
operator-approved plan; do not silently restore production databases.

Deferred reader gate: before implementing incremental freshness consumers, expose
or otherwise obtain the current repair revision and compare it with
`structure_target_revision`; a last rebuild timestamp alone is not current
coverage. Empty captures conservatively remain unverified in this slice.
