# SA Source Time Correction And Time Quality Management

> Portfolio case identifiers are fictional. Historical counts and operational timestamps are unchanged. Do not use example identifiers to select live records.

Status: direction and phased execution approved by operator and Opus, October
12, 2026; amended October 13 after 1a (`3cedbc43`, v10) deployment exposed a
mixed browser-calendar/Eastern-clock contract. The relative-day follow-up
`80844773` is deployed; cross-midnight acceptance remains pending and schedules
stay enabled. The [1b evidence and implementation plan](../plans/2026-10-13-sa-comment-time-1b.md)
is submitted for review, not implementation. Production repair, permissions,
settings and deployment each remain separately authorized. The October 13 1b
revision proposes five event fields, approved one-time conversion and optional
cold archival/age limits. Phases 1b and native capture remain design-only.

## Goal And Scope

Stop interpreting provider wall clocks using the browser's timezone or UTC by
default. Make the interpretation inspectable and consistently enforced at
capture, storage and reads, so recent-window research and collection decisions
use the same time. Preserve content, identifiers, relations and research history.
The operator specifically wants independent management of time correctness,
not scattered conversion utilities without an owner.

The [independent incident audit](../../maintenance/SA_TIMEZONE_AUDIT_20261012.md)
confirms market-news clocks/date-only labels are Eastern in the live witnesses,
and 25 retained comment times are four hours early. Browser recent-policy time
and native stored time also disagree. Existing 492-row and 269-body campaigns
stay paused; time repair is now ahead of efficiency work and harness migration.

Three alternatives:

| Approach | Tradeoff |
| --- | --- |
| Parser constants only | Smallest diff, but no historical provenance, safe identity transition or reader trust management; insufficient. |
| Source-field contracts plus a small shared evidence/validation core, first adapter SA | Recommended. Fix ingestion and quality boundaries first, then approved historical repair and a read-only management surface. Reuse current owners and timezone libraries. |
| Replace every App/provider date helper now | Much larger blast radius; mixes business dates, exchange sessions and internal clocks. Not needed to correct SA and not authorized. |

Do not delay the SA ingestion fix for the eventual management UI. Do not
silently switch other providers to Eastern time, change system/browser TZ,
increase collection limits or enable JSON interception as part of this fix.

## Ownership And Time Types

Add a small shared time-contract/evidence module and an SA-specific policy
adapter. Exact filenames are an implementation-plan decision; no new scheduler,
database owner or parallel data pipeline. Reuse `news_publication`, SA store
ownership, existing read projections and `timeDisplay` where appropriate.

The contract registry is reviewed code, not an editable global timezone setting.
Each entry has provider + field + capture surface, semantic kind, admitted
zone/offset authority, accepted grammar, relative-time anchor rule, policy
version, evidence reference and invalid/unknown handling. Unknown contracts
cannot guess a zone. Registry changes require source fixtures and review.

| Kind | Rule |
| --- | --- |
| Event instant | Store canonical aware UTC; retain the offset/zone evidence and source resolution. |
| Source wall clock | Resolve using the field's admitted IANA clock zone and separately proven calendar anchor. Never inherit browser/server TZ for the clock; a browser-relative calendar requires explicit source evidence. |
| Calendar or business date | Preserve `YYYY-MM-DD`. DST-aware day bounds are query aids, never fabricated publication at midnight. |
| Observation/processing time | Record separately in UTC; neither is a substitute for event publication. |
| Elapsed duration | Keep existing monotonic-clock timing. Do not route `scan_metrics` through a civil-time parser. |

Native normalization is the storage authority. The extension needs equivalent
source-aware normalization before recovery/cutoff decisions; both runtimes use
one reviewed set of fixture vectors and compare canonical results in real
JS-to-native tests. Python uses `zoneinfo`; JS uses IANA-aware platform tooling,
not handwritten DST tables or fixed offsets. Missing/contradictory timezone
data fails to unknown. Record normalizer and runtime timezone-data version
where available; do not pretend JS exposes a tzdata version when it does not.

Timezone libraries already implement the conversion rules; the new ownership
is over **which rule applies, what proves it, and whether it was followed**.
[Python ZoneInfo](https://docs.python.org/3/library/zoneinfo.html) handles IANA
transitions/folds. [JavaScript Date.parse](https://developer.mozilla.org/en-US/docs/Web/JavaScript/Reference/Global_Objects/Date/parse)
does not make an offset-free datetime source-aware.

## SA Interpretation Contracts

1. News dedicated card clocks: `America/New_York`. Today/Yesterday use the
   observation's browser-local calendar day; subtract a calendar day, not 24
   elapsed hours, then resolve the displayed clock in New York. The 22 paired
   post-midnight witnesses establish this mixed rule for Taipei, not a global
   guarantee for unobserved browser zones. Western-zone synthetic tests must
   preserve future rejection without guessing a different day. Absolute and
   date-only labels keep the Eastern calendar; date-only remains date-only.
   Infer the nearest nonfuture year before weekday checking;
   a mismatch is unknown, not permission to search older years until one fits.
2. Comment absolute text dates: Eastern wall time, including the minute-level
   resolution actually displayed. Preserve offset-bearing `time[datetime]`
   directly instead of converting to browser-local and stripping its offset.
   The revised 1b proposes browser-calendar/Eastern-clock relative labels as a
   provisional reversible rule, not as a directly proven source contract.
   Save raw label/observation/browser zone and require 30 unique relative-to-
   absolute pairs including Taipei morning. Other unsupported/unknown evidence
   cannot certify that a control is outside the recent window.
3. News detail: admit identity-scoped `article:published_time` and
   NewsArticle `datePublished`, in addition to the existing scoped `<time>`.
   Require matching canonical news identity; exclude recommendations/comments,
   `dateModified`, ambiguous multiple articles and unrelated JSON-LD objects.
   Contradictory publication witnesses are a conflict, not first-match-wins.
   Rolling-news card update time versus original detail publication is a
   different semantic comparison, not a conflicting detail witness; preserve
   detail precedence and exclude those pairs from minute-agreement acceptance.
4. Explicit offsets establish an instant even without an IANA zone. Preserve
   the raw offset separately; do not infer an IANA region solely from `-04:00`.
   An SA surface with an admitted Eastern display policy may also record that
   policy. Browser zone is never authority for the source clock; it supplies
   the separately verified relative-card calendar and is retained as evidence.
5. Native JSON `createdOn` keeps its explicit offset, when that separately
   reviewed capture path is enabled. It does not need the browser timezone.
   The present diagnostic permission does not authorize installed interception.
6. Alpha Picks article publication is a source calendar date: normalize an
   exact metadata instant into the admitted article display calendar before
   extracting the date; independently validate that display policy before
   changing historical rows. Pick/close labels remain business calendar dates.

For all event clocks: reject invalid dates, unsupported evidence, missing
relative anchors, DST gaps and ambiguous folds without an offset. The normalized
instant must not be later than its observation; never clamp it to now or roll
it to yesterday to pass the guard. Validate Today against the field's admitted
calendar anchor (browser-local for news cards), not an implicit host day. If
source and trusted observation clocks conflict, preserve the
raw time evidence with a bounded reason and leave the effective time unknown.
Genuine Now remains observation-relative, not a clock needing an hourly shift.

The `timestamp` versus `date` precision enum need not be renamed. Add explicit
resolution for minute/second evidence rather than presenting a minute label
as a verified exact second. Quality/trust is independent of precision.

## Evidence And Safe Identity Transition

Retain bounded time-only evidence. For 1b this is five fields: UTC event, source/
rule (including a bounded null reason), raw label/attribute, actual observation,
browser zone. No quality-tier, coverage or three-state-window subsystem. Source
provenance distinguishes estimates from direct evidence without certifying an
old ISO string merely because it has `+00:00`. Raw token/rule preserve resolution.

Phase 1a uses the existing v10 news fields and needs no schema change. Phase 1b
uses owner v11 for the five event fields and an article archive marker, no
repair-log table. Migration preserves old timestamps/rows and leaves new fields
NULL. Separately approved conversion/archival completes while readers are
stopped, before activating new-only readers. Rebase Stage 1/2 reservations in
`40a240bc`; two branches must not claim v11.

For comments, identity and event time become separate concerns:

- Retain the existing numeric row ID and `comment_id`, including old native-side
  IDs that differ from the scraper's `syn_` value. Preserve all root, parent,
  addressee, signal, citation and analysis references. No generic dedup cleanup.
- Freeze the existing identity-date input verbatim, including seconds and the
  current offset/relative-label branches. Do not round it to a minute or feed
  the corrected instant into its hash or date-compatibility matcher. Store the
  corrected event instant separately. Ordinary absolute wall-clock captures
  therefore need no alias mechanism.
- Event evidence has explicit source and resolution. Precedence is uniquely
  bound native `createdOn` (aware, seconds) > admitted Eastern wall-clock rule
  (displayed resolution, usually minutes) > unknown. Native binding upgrades
  event evidence automatically in the same owner operation; it does not need
  another historical repair pass. Unknown cannot erase a valid instant.
- `(article_id, native_id)` resolves to the retained local `comment_id`, never
  replaces it. Exact retained/native identity or uniquely proven legacy
  identity updates the separate event time through the owner. No generic
  tolerance-based identity matching or replacement of every COALESCE.
- If old-relative-day provenance, edited text, duplicates or missing evidence
  makes identity uncertain, retain explicit binding debt and bounded evidence;
  do not create a duplicate or guess the row. A first genuinely new row uses
  a stable identity representation independent of normalized UTC event time.
- Test capture before and after correction, then repeat the same capture:
  identical row IDs/counts and relations, correct time once, no extra insertion,
  no snapshot churn from observation/version metadata alone.

For genuinely ambiguous relative-label/context changes only, a bounded legacy
witness or proven alias may be needed. The owner verifies it, not an arbitrary
client timestamp. Unprovable aliases remain binding debt. Operational aliases
stay out of research payloads and semantic hashes. Offset-bearing datetime
evidence is retained directly for event time while the identity input is not
rewritten. Cross-day native-ID stability is verified, but stability after edits
is still unverified: same ID with a changed content hash is an edit; simultaneous
disappearance/addition with highly similar content is a review signal, not an
automatic identity merge.

Validated detail evidence outranks a valid card clock/date; greater precision
does not protect **known invalid** evidence. Separate invalidation from ordinary
unknown observations, so an arbitrary unknown card cannot erase a good detail
time and the current merge rule cannot keep a demonstrated bad time forever.
Return quality and effective event time consistently to consumers; retain old
values as audit evidence, not as silently trusted fallback instants.

## Reader And Management Contract

The incident audit lists SA consumers. They must use the same effective time,
with source provenance. Comment-specific behavior follows the simplified 1b
plan; news retains its existing date/timestamp/unknown precision contract.

- Valid instants use UTC comparisons; date-only rows use source-day interval
  overlap. Unknown/suspect time cannot establish membership or completeness.
  Keep an unfiltered inspection path; do not substitute first-fetch time.
  Approved converted comment estimates participate normally in sorting/windows;
  do not temporarily exclude all retained history. No comment coverage counters.
- News health separates collection freshness from publication-time quality.
  Density/cadence uses only admitted event times. Mark derived old-policy
  density stale until rebuilt; do not change saved user intervals/settings.
- Comment recent policy and research windows use the same normalized evidence;
  unknown time does not prove old age. Preserve current traversal limits and
  explicit partial coverage rather than expand everything indefinitely.
- App/API/MCP carry news precision and comment source/null reason. Never expose
  UTC-labelled legacy comment identity dates. Use explicit display zones;
  calendar facets share the declared date-label zone, not UTC string slicing.
- Genuine time corrections can change semantic paging snapshots once. Changing
  observation timestamps, scan IDs or validation-run metadata alone cannot.
  Immutable old research/journal records remain historical, not rewritten.

The independent **Time Quality** management feature is a read-only Settings/
data-quality section first: source/field, policy version, declared source zone,
last verification, valid/date-only/unknown/suspect counts, reason distribution,
and inspectable before/after repair previews. Offer bounded filtering and
preview actions, not a free-form "shift all timestamps" control. Saving an
App display timezone must not reinterpret stored data.

Reuse existing health/query infrastructure. Cache bounded aggregate results
with an explicit observation time; loading Settings must not rescan every
history table synchronously. No automatic provider requests, paid calls or
repair writes when opening this page. A repair action remains separately
authorized, owner-managed and audited; the first UI batch need not expose it.
Other providers initially appear as inventoried/unverified contracts, not
automatically migrated code. Prioritize them using evidence, not global search
and replacement of every timezone helper.

## Historical Repair Plan

Generate a new read-only preview with exact IDs, current/proposed values,
precision/quality, evidence and ambiguity reasons, parser policy version,
row/evidence hashes and dependent projection impact. The old preview's skip
rule and browser-zone preference must not be reused. A source-contract change
does not prove every historical observation used that contract.

Relative news labels require a proven same-capture observation and browser
calendar zone, or fetch/update establishing that same browser-local day. The
original verified browser/Taipei relative date base was correct; reinterpret
that calendar date plus the retained wall clock in New York. Do not perform a
fixed shift or use the source calendar to reconstruct Today/Yesterday. Review the raw
dedicated label for conflicts with `published_text`; neither first-fetch nor
last-update time is automatically the card's clock. The 4,770 unproven anchors
remain unresolved absent new evidence. Absolute yearless dates also need a
proven observation year/day. Exact identity-bound detail/native instants are
preferred; do not repair a timezone by shifting an already parsed value.

For comments, generate rule candidates by interpreting the retained wall clock
in `America/New_York` using zoneinfo, not by adding a fixed offset. Check every
candidate against first `fetched_at`, but passing that check is not proof of
the source interpretation. Independently reproduced: 50,557 rows yield zero
future candidates; 16,155 first fetched in April-October have original monthly
minimum lags near four hours. The 34,402 March-import rows have no direct native
sample. The proposal removes 29,253 only with approval, but keeps 5,149 March
rows as disclosed estimates; the evidence gap does not disappear. The new
preview separates candidates with and without later scan records.

Gaps and folds are unknown without explicit-offset evidence. In particular,
`9500108/010e4d02b095ead38b0d` (2024-11-03 01:24) and
`9500114/13aa497ff762ca4baa79` (2025-11-02 01:27) each have two valid Eastern
instants, both earlier than first capture. Do not let zoneinfo's default fold
choose between them. Keep the old identity inputs unchanged.

Before any rule-based writes, compare rule candidates against the 25 uniquely
bound diagnostic samples, at their displayed resolution, and report the match
rate and denominator. Expand this set after the Stage 2 pilot, and report the
March-import cohort separately. Offset/relative branches not established by
these witnesses remain unresolved. Prefer exact native-createdOn evidence
whenever binding is proven; retained identities never change. Optional cold
archival is a separate explicit decision, not part of time normalization.

After explicit approval of the preview: take WAL-safe backups, then apply
bounded owner transactions with stale-row/plan checks, idempotent batch IDs
and before/after audit values. Concurrently changed rows are skipped for a new
preview, not overwritten. Migration, preview and apply are distinct commands.
Verify row/reference invariants and approved before/after values, then invalidate
or rebuild affected density, health and query projections. Old job receipts and
approved recovery manifests stay immutable; create replacement proposals rather
than silently expanding their targets. No automatic LLM reruns or body fetches.

Recompute the missing-body campaign from corrected interval membership and
actual body absence; separately report attempts/time and obtain approval.
Rollback is a reviewed row-level inverse plan with current-row guards, not
restoration of the whole database. Retain the latest pre-repair backup.

## Incremental Design Dependencies

`40a240bc` needs a separate amended review, not a silent implementation:

1. Remove publication-time credit allocation to count-observation intervals.
   Stage 1 compares exact same-source counts around the page attempt and
   distinct newly retained IDs. Stable counts and matching additions can
   establish only `count_reconciled`, never native completeness. Use the latest
   count observation and explicit unresolved/deep debt, not per-time-window
   credit ledgers. Equal counts skip daily traversal without clearing older
   debt; 100 -> 103 with one found -> 103 must retain the unresolved work.
2. Never use old comment dates as proof a row is new/old for that ledger.
   Root-window early stops need normalized source evidence; uncertainty leaves
   partial coverage. Existing historical/structural debt remains separate.
3. Native-to-DOM matching compares aware instants at the DOM's minute resolution
   or converts `createdOn` into the admitted display zone. Same author/minute
   alone is insufficient; retain unique full identity and DOM membership gates.
4. Preserve new-row condition (a): aware `createdOn` later than the article's
   prior successful content-capture fence may create a local row after native
   ID deduplication. Freeze that fence before the current attempt. Define it
   as the prior committed usable content capture, not the current attempt,
   article publication, or the last terminal history scan. Current
   `comments_fetched_at` can advance on usable partial captures; rows can also
   be written by an unusable attempt before that field advances. The amended
   owner design must account for those rows/replays before applying (a), not
   assume an old fence proves every unseen native ID is new.
5. Condition (b) compares `createdOn` converted to Eastern wall-clock minute
   with the retained wall clock. Only same-author/same-minute legacy rows with
   different text enter the ambiguity staging gate; unique compatible full
   content may bind, and proven genuinely new rows must not wait for all old
   rows to bind. Ambiguous or contradictory bindings are never guessed.
   Retain bounded staging limits and deduplication. These are separate amended
   design requirements for Opus review, not Stage 2 implementation approval.

## Delivery And Acceptance

Separately reviewed batches:

1. **1a news stop-write fix:** Eastern card-clock and absolute-calendar parsing,
   browser-relative Today/Yesterday calendar in the reviewed follow-up, future/gap/
   fold rejection, identity-scoped detail witnesses with conflict detection.
   Keep existing v10 shapes, source precedence and queued-event compatibility.
   No schema, comments, historical rewrite or management UI changes. See the
   [1a verification and subsequent correction](../../maintenance/SA_NEWS_SOURCE_TIME_1A_20261012.md).
2. **1b comments and readers:** separate immutable identity from five-field
   event evidence, approved one-time retained conversion before new-only
   readers, optional cold archival plus durable reacquisition guard/age limit.
   See the revised 1b plan; no quality/coverage subsystem. Unknown cannot prove
   old age. Deletion and policy activation require explicit approval.
3. News historical preview and approved conversion, including derived-data
   invalidation. No per-row repair-log table; keep private approval/backup
   manifests. Only independently supportable dates may become date-only.
4. Time Quality management surface, backed by the same contracts and previews;
   gradual additional-provider inventory. No second normalization authority.

Required tests across 1a/1b, scoped to each candidate:

- Real-shaped dedicated date-only, Today, Yesterday, genuine Now, title now,
  ticker NOW, offset metadata and comments. Absolute labels and offset metadata
  are invariant across browser zones. Relative-label expectations depend on
  the browser calendar, with the same Eastern clock conversion; use the 22
  real paired witnesses and explicitly synthetic western-zone safety cases.
- Summer/winter, Eastern/Taipei midnight, December/January, weekday mismatch,
  future minute, DST gap/fold, aware-offset fold, and 23/25-hour date windows.
- Metadata from the wrong article, dateModified, comments/recommendations and
  conflicting publication values cannot become detail evidence.
- Correct source precision/quality survives real JS -> native save -> query ->
  API/MCP/read projection. The strict JS/Python `date_basis` and evidence shapes
  update together; old queued receipts remain readable but not recertified.
- A valid detail cannot be overwritten by a newer card; known invalid evidence
  can be invalidated without allowing an arbitrary unknown to erase good time.
- Retained identity/reference/count invariants, ambiguous matches, cutoff safety,
  stale plans, idempotent replay and no unapproved deletion. Explicit archival
  requires exact cascade counts, verified cold-backup contents/hashes and
  every-path reacquisition-blocking tests. No selective restore tool; required
  historical content is reacquired through the future admitted native JSON path.
- Mutations restoring browser-zone conversion, naive-as-UTC, fixed offsets,
  date-dependent regenerated IDs, non-null-wins bad time, or one-sided protocol
  changes must fail. Use the offline runner; serialize full SA/shared-reader
  regressions and run frontend checks when its consumers change.

Deployment needs a coordinated idle maintenance window, backups, owner migration,
backend/native and extension versions, plus an outbox compatibility check. Do
not hot-edit production or interrupt a collector. Afterward verify source/card/
detail agreement, unchanged identities, zero invalid protocol events, normal
collector release, and time-quality visibility. Current schedules, Gateway,
login/harnesses and monotonic timing stay unchanged. Natural three-stage timing
observations can continue while this design is reviewed.
