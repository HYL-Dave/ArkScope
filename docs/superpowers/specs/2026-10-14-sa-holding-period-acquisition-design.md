# SA Holding Periods and Incremental Acquisition

> Portfolio case identifiers are fictional. Historical counts and operational timestamps are unchanged. Do not use example identifiers to select live records.

Status: design approved at `c9a950fa`, Stage 1 plan approved at `06915ec9`.
Stage 1 code `596e6a87` passed Opus review; final regression and the deployment
draft are recorded in the isolated worktree, with installed-Firefox verification
and operator gaps still open, without a live cutover;
see the [implementation receipt](../../maintenance/SA_HOLDING_PERIOD_STAGE1_IMPLEMENTATION_20261015.md).
Current nonfocus inactivity cadence remains a user decision. Later stages and
deployment are not authorized. Each stage below needs
its own reviewed implementation plan and candidate. Production is
`9dcb59a629135ac36f5cf73faa80b41b731d6b02`, capture schema v11.

[Stage 1 implementation plan](../plans/2026-10-15-sa-holding-period-stage1.md):
paired holding periods, article roles and bounded read contracts.

## Purpose and Decisions

Keep the investment thesis and useful recent discussion available at a bounded
collection cost. Follow an Alpha Picks holding period, not an article's age or
the presence of the same ticker somewhere in Current. Research focus, comment
monitoring, and eventual retention are separate decisions.

The user has agreed to these requirements:

- Continue monitoring while Current, with lower frequency as the holding ages.
  After a complete exit, taper monitoring over subsequent months. A genuine
  re-entry starts a new holding period and a new primary discussion focus;
  the previous period leaves daily monitoring.
- A newer substantial analysis may replace the research focus. It must not
  automatically remove an older, still-active discussion in the same period.
- For the 283 archived articles, restore only **Current-period focus articles
  plus recently active articles in that same period**, collecting the recent
  30 days and future comments. Unknown activity permits a bounded inspection,
  not a full historical refill. This is an agreed scope, not permission to
  unarchive production records now.
- Prefer passive native JSON, with a bounded DOM fallback. Do not replay private
  endpoints or add requests beyond ordinary page navigation and UI interaction.
- Put scheduling, budgets and deferred-work visibility in the backend. Keep
  news, portfolio lists, article discovery, comment checks and deep work distinct.
- Design local comment-feature automation before raw-content deletion. Old
  material need not be kept forever, but this batch performs no deletion.
- Preserve the cold backup and all paused cleanup artifacts. Do not change
  production data/settings, restart anything, push, or operate the Gateway.

Current baseline: the user set `comment_max_article_age_days=0` at
2026-10-14 21:03:33 Asia/Taipei. Archive restrictions still apply. The old
60-day exclusion is not the target policy and is not re-enabled here.

One product choice remains open: weekly checks for nonfocus Current articles
after 30 days of confirmed inactivity. The proposal keeps focus at stage cadence;
new IDs still trigger content retrieval, including folded replies. Weekly checks
can delay discovery by about seven days before queue delay. The user's earlier
answer requested clarification, not approval of that delay. Section "Frequency
Rules" marks this proposal pending; absent agreement, keep stage/role cadence.

## Evidence and Alternatives

The [read-only evidence report](../../maintenance/SA_HOLDING_PERIOD_EVIDENCE_20261014.md)
contains the counting windows, source paths, limitations and reproduction queries.
Key findings:

- Current and Closed rows coexist for the same QXAG and QXAT tranches. Their
  article evidence describes partial sales with shares still held, not proof
  of complete exit followed by re-entry.
- The existing writer commits Current and Closed separately. A successful
  refresh marker is not yet an admitted complete, paired portfolio snapshot.
- Active article links contain entry and exit, but zero update links. QXAT's
  September 8 partial-sale article is incorrectly represented as exit links.
- Native indexes matched 1,120/1,120 and 129/129 displayed counts across days.
  Content-to-ID binding and a real new-comment incremental run remain gates.
- On October 14 through 23:17 Taipei, 30 completed repair receipts used
  153.57 collector-minutes for 43 reported new rows. Five large articles used
  92.67 minutes for one new row. These are acquisition receipts, not whole-job
  duration or a completed full-day age-zero experiment.

Two implementation routes are viable:

| Route | Benefit | Limitation |
| --- | --- | --- |
| DOM bounded-count checks first | No new permissions; quick reduction in repeated expansion | Cannot locate an old thread's new reply or detect offsetting deletion/addition from a total alone |
| Native index plus content JSON, with the same DOM fallback | Locate missing IDs and their roots before expensive expansion; exact source timestamps | Firefox response interception, source-shape dependency, strict binding and pass-through validation required |

Recommend the second route, with an early Firefox feasibility gate informed by
the existing Chrome evidence. Do not restart the manual Chrome investigation.
The DOM foundation remains useful if native capture is disabled or rejected, but its
coverage promise is weaker. Raising full-scan limits or changing backoff again
does not address repeated reading of unchanged content.

## Holding Period Contract

### Identity and Evidence

An Alpha Picks holding period is continuous portfolio exposure to one resolved
security, possibly containing several selection tranches. It is not the user's
broker position, a ticker string, an article, or a single `sa_pick_lineages` row.
Preserve existing lineage IDs as tranche identities and existing article/comment
IDs as reference identities. Reuse the existing security-binding authority;
never merge unrelated securities because their symbols look alike.

The proposed owner-managed model records:

| Record | Required meaning |
| --- | --- |
| Portfolio admission state | One admitted baseline/current projection, pair generation/times and completeness evidence; not an append-only full snapshot every two hours |
| Holding period | Stable ID, security binding, member tranches, entry/full-exit evidence, known state and uncertainty reasons |
| Holding event | Entry, addition, trim, full exit or re-entry; changed tranche membership/state, effective date/time precision, first-observed time, evidence and correction revision |
| Article association | Period/tranche, entry/update/exit role, update subtype, evidence, accepted/candidate state and supersession |
| Focus projection | Deterministic latest substantive article among accepted same-period associations; existing manual associations take precedence, with no separate approval workflow |

Article publication and event effective time are not interchangeable. A
date-only event stays date-only; observing it later does not establish when it
was public. Revisions preserve what was known at each observation for research.

### Paired Admission and Change Events

Validate the normalized Current/Closed pair before replacing admitted state.
Require both observations from the same acquisition generation, successful
persistence, valid identities and no duplicate/conflicting economic-tranche
rows. Current admission uses the existing source weights, in percentage points:
`abs(sum(holding_pct) - 100) <= 0.1`, all values finite/non-null/nonnegative,
and zero skipped/unparsed data rows. Scheduled rows at 0.00% are valid. Minimum
weight is a reported diagnostic, not an admission threshold. Use decimal arithmetic;
do not renormalize weights or count a duplicate twice to reach 100. Report
visible data rows, parsed rows and skipped rows before either scraper path
filters invalid rows. Headers are not data. Empty Current fails this contract.
The observed row count of 54 is not a fixed admission requirement.

This is `current_weight_v1`, an empirically supported admission rule, not a
mathematical completeness certificate. Existing samples reject every simulated
single-row omission; unseen tiny holdings or compensating errors can still
pass. For example, omitting 0.05% leaves 99.95% and all observed weights may
exceed 0.2%. Expose the admission basis/weight summary and retain exit evidence
checks; do not label a successful sum as proven traversal. A total/end marker
is not a Stage 1 prerequisite. A genuine future all-cash/empty portfolio needs
a separately reviewed source contract, not an exception that treats blank as exit.

Closed observation needs valid scope, timestamps and parsed rows, but not a
page-wide total or terminal traversal proof. Each retained valid Closed row is
positive sale evidence; an absent Closed row never retracts a sale, supplies
an exit date or changes a previous period. Keep admitted Closed evidence even
if a later bounded page does not repeat it. Malformed/skipped visible rows make
the pair unavailable. Identity or holding-boundary uncertainty is isolated by
security after the pair's capture evidence passes admission.

Proposed admission limits are at most five minutes between the pair's page
observations and freshness within two configured portfolio intervals (four
hours at the default). Validate these bounds in the paired-capture pilot.
`is_stale=0` or `sa_refresh_meta.ok=1` alone is insufficient. A failed weight,
row, freshness, ownership or source-fingerprint gate rejects the whole proposed
period update. Preserve its last admitted state, without closing holdings,
unarchiving content or stopping monitoring. Existing
per-tab raw capture is distinct and is not retroactively deleted or reworked.
Retry through natural list work, not a busy loop. Stage 1 changes no interval;
the present hourly sync supplies retries. Stage 3 schedules an unavailable
pair's retry at one hour, subject to enable state, backoff and collector ownership.

After those global gates, isolate unresolved identity and holding boundaries.
Terminal-delisting Closed history is admitted under its own security, annotated
terminal; it neither revives tracking nor merges into an acquirer. Other
unresolved lineages do not join an unverified security. Preserve prior state for
the affected security and report its lineage IDs and reason in `uncertainties`.
If the disputed identity names old and new securities, quarantine both sides;
unrelated securities can still advance. A missing compatible Closed sale leaves
`exit_unresolved` without advancing `last_current_at`. Later compatible sale
evidence resolves it; a repeated same-day trim alone does not. An uncertainty
change updates the projection revision but is not a transaction event. Each
sync result includes the unresolved list, including identical active-task replay.

Do not retain an immutable full list on every two-hour check. Bootstrap one
accepted membership baseline and keep the latest admitted projection. Record
only membership/transaction changes as events, with the changed tranche data,
first-observed time and pair evidence fingerprint. A no-change check advances
freshness metadata but adds no holding event; weight-only changes add no event.
Commit the projection and event diff together through the owner, idempotently.
Keep the baseline and event revisions sufficient to replay membership from that
point forward. Event type/time alone cannot do this. Neither this log nor the
mutable latest rows can recover pre-baseline unknown history or past weights;
that limitation belongs in any later point-in-time research admission.

| Evidence | Result |
| --- | --- |
| First confirmed Current tranche without a prior confirmed period | Entry, with any historical boundary uncertainty retained |
| New tranche while another tranche is demonstrably still held | Addition within that period |
| New Closed sale observation while any tranche remains Current | Trim; do not set full-exit date |
| Admitted fresh Current has no remaining tranche, with compatible Closed evidence for that exposure | Full exit; no date inferred from absence alone |
| New selection after a confirmed full exit | New period/re-entry, never revival of the old period |
| Percentage weight changes alone | No transaction event; prices can change portfolio weights |
| Missing Current rows in a rejected/stale pair | Keep the previous period; do not infer full exit |

At full exit, record the actual evidence-supported exit date and the base
monitoring interval then in force. Do not mistake a transient new-article
boost for the indefinitely retained post-exit base. Addition does not rewrite
the original entry date or reset every old article to a new holding.

Bootstrap through a read-only classification preview, using non-stale list
dates after identity resolution. For each economic tranche, the interval starts
at picked_date; it stays open if any Current row remains, otherwise it ends
at the latest retained Closed sale date. Union overlapping intervals of the
same security into periods; a strictly later selection after a supported exit
starts a new period. A same-day touch cannot prove intraday exit/re-entry and
retains one period with a date-grain boundary note.

The date-based inventory reproduces 98 symbols / 107 non-stale lineages / 99 periods:
48 Current periods and 51 Closed periods, with 50 symbols entirely Closed and
QXAK having an old and a new period. Label this source
`portfolio_dates_reconstructed`, precision date, observed at reconstruction.
These dates support monitoring but do not prove when the information first
became public. Do not fabricate historical first-observed timestamps.
This count does not certify every profile identity binding; preview lists any
authority gaps separately before these proposals enter the admitted projection.
Only missing/invalid dates, interval contradictions or unresolved identity
block that affected history; do not mark all historical exits unknown merely
because no original full snapshot survives.

For live transitions, a prior trim earlier than a later confirmed Current
observation cannot supply a full-exit date. Require compatible positive closure
evidence or retain an unresolved boundary; never backdate an exit into a known
holding interval. Retained stale Current dates are useful contradiction checks,
not proof of present exposure. Closed absence never shortens historical periods.

QXAO lineage 49 and QXAM 42 describe the same dated holding in the review evidence.
Preserve both local IDs/references and deduplicate the economic tranche only
with admitted rename evidence. The current profile has no applied QXAO->QXAM
identity link: report that authority gap in the preview, not an invented link.
Tests cover an approved binding collapsing them without exit/re-entry, and a
missing/conflicting binding producing an alias proposal rather than a new event.

### Articles and Focus

The focus is the newest substantial, security-specific analysis in
the period: entry, addition or a substantive trim/thesis update. A short
transaction notice is not automatically substantive. Recaps, webinars and
general portfolio commentary do not replace it just because they are newer.
They can still have their own bounded comment monitoring.

Use an explicit portfolio article link, provider security link, accepted
tranche relation, corroborating event/date and substantive classification as
evidence. An exact title ticker can support an association when the same
period/date and event or substantive-content gates also pass.
Do not infer full exit from an article's wording without portfolio evidence.
Keep existing manual associations authoritative over automated association/role
proposals. Select focus automatically from accepted associations: greatest
source publication value, then a stable article-ID tie-break. A date-only tie
is a deterministic display/monitoring choice, not proof of intraday publication
order. Retain that precision in the output. Stage 1 does not add a focus candidate
queue or selection-history workflow. Before Stage 3 uses focus for scheduling
or recovery, provide a reviewed user correction path to reject an update
association or override focus. Existing entry/exit decisions cannot do this.
Body-only articles linking at least three distinct admitted securities remain
related/mention candidates and cannot become focus. Count securities, not
tranches or aliases; nonportfolio index links do not count. A matching provider
ticker, title ticker, accepted event link or existing manual link exempts this
guard. Apply
the same guard to stored focus reads; an automatic thesis-update link does not
provide an exemption. Entry/addition analysis with retained content passes the
substantive gate without update keyword families; excluded types still fail.

Known Stage 1 limitation, confirmed by Opus's October 16 private-copy review:
single-security body links can still misclassify general commentary or another
security's analysis. The supplied complete preview has ten body-only focuses;
Opus identifies three wrong cases: QXAG `9500128` instead of trim analysis
`9500118`, QXAL `9500106` (another security's exit), and QXAU `9500113`
(another security's earnings). Do not add an unvalidated company-name heuristic
or reject every body-only association. Focus is read-only in Stage 1, never an
acquisition switch. The review preview must separately list body-only focuses.
The correction path above and these three acceptance cases are mandatory before
Stage 3: corrected focus/rejected association must survive unchanged sync,
without affecting legitimate associations to other periods. Only QXAG has an
agreed alternative here; do not invent replacements for QXAL/QXAU.

Automatic maintenance is opt-in after the approved initial link batch, with the
activation marker committed by that owner in the same transaction. This also
gates all former entry/exit auto matching: legacy reconciliation becomes
candidate/enrichment only. Every newly admitted natural pair, including
unchanged membership but excluding packet replay, invokes one insert-only owner
after admission commits. Compute the full plan once in a query-only snapshot,
then recheck activation and the full article evidence hash in a short writer
transaction. Evidence drift defers this round with a visible reason, no link
writes, and retry at the next natural pair; never replan under the write lock.
Accepted new links require an exact single provider ticker, or an SA body-symbol
link together with a title symbol. Title alone only corroborates and cannot
establish an update. Body-only, user conflict/rejection, role changes and
evidence-only updates remain pending; related multi-security mentions do not
count as pending review. Failure never rolls back the admitted pair.
Late 1-3-day entry articles reuse the old evaluator's explicit provider and
entry-phrase gates within the period, retaining the tranche's entry anchor.
The period reader/API discloses activation/deferred status, last changed-state maintenance
time, pending distinct-article counts by reason and at most three sample IDs.
Observation times do not change semantic page snapshots; the 8,000-byte limit
continues to apply. No-change plans do not write or advance maintenance time.

User review may accept admitted update/trim events and replace the same
lineage/anchor's obsolete exit link in one idempotent transaction. Popup shows
Trim, replacement confirmation and disabled Reject with an explanation; native
reject remains entry/exit-only. Arbitrary update rejection/focus override remains
a Stage 3 prerequisite, not part of this limited trim correction.

Add real update associations and read them as updates, not generic "related".
The initial preview must cover the seven active exit links whose lineage remains
Current: QXAT 70/71 at March 11 (9500123) and September 8 (9500138), QXAB 2 at
July 17 (9500134) and January 20 (9500121), and QXAF 16 at December 17 (9500120).
Also include historical trims QXAW `9500111` (2053-02-18), QXAV `9500117`
(2053-10-29) and QXAX `9500103` (2052-03-19), whose periods are now closed:
nine auto links total can be proposed as update/trim. QXAB's January user link
stays unchanged with a visible conflict for the operator's decision. Also cover QXAG
October 31, QXAV Exit, QXAQ Removal and QXAO/QXAM alias handling.
One article can describe multiple tranches in the same period;
deduplicate its collection. A multi-security article may have multiple justified
associations; use the shortest admitted cadence but collect it once.
List every period with no focus, and every period whose newest accepted article
has `substantive=unknown`, with its article ID and reason. An older fallback
focus must not hide an unresolved newer analysis from the review preview.

Research reads show a period timeline: original thesis, additions, substantive
updates/trims and complete exit, with focus distinguished from supporting
articles. Changing focus does not rewrite historical research citations. Remove
the ticker-only expansion in `article_acquisition_scope._context`; a newer
Current period cannot make an old period Current.

### Public Read Contract

Stage 1 changes tool output semantics, not just internal associations:
`pick_articles`, `get_sa_articles`, `get_sa_article_detail` and related portfolio
reads must distinguish entry/update/exit, holding period and focus. Use one
canonical read projection for registered agent tools and MCP, rather than a
different timeline interpretation per harness. The existing Claude SDK `ark`
bridge is in-process MCP; the separate external MCP surface is still planned.
Specify and test its payload contract here, without claiming an external server
is already deployed or adding that transport to Stage 1.

Return a bounded period summary and paginated timeline, not the whole history
inside every article/comment page. Include event precision and first-observed
time, distinguish trim from full exit, and never duplicate an update under
generic related articles. Retain existing stable IDs, paging/typed-error
behavior and citation references; saved research results are not rewritten.
Update schemas, tool descriptions and adapter fixtures together. Explicitly
document the update-role correction for consumers; do not retain an obsolete
parallel output format indefinitely.

Semantic period/role/focus changes invalidate a snapshot; a no-change list
check, scan timestamp or evidence receipt does not. A continuation crossing a
real semantic revision must reject the stale snapshot rather than mix pages.
Keep the current 2,000-character default article body. Default serialized tool
envelopes, including MCP content wrappers, must stay at most 8,000 characters
with at least 256 characters of reserve in worst-case fixtures. Paginate new
timeline fields to achieve this, not another ad hoc shortening of prose. Test
long labels, multiple updates, exclusions and unknown time/period cases through
actual registered adapters and the SDK MCP bridge; the future external adapter
must satisfy the same fixtures before it is admitted. An explicit oversized
page retains the existing bounded typed failure, never silent truncation.

## Incremental Collection Contract

### Lightweight Means Index First

There are three different costs: open/check the page, identify changed IDs, and
expand content. A native-index check avoids **unchanged** expansion, not the
retrieval of a known new reply. It is not a claim that page opening is free.

Example: stored index `{A, B}` becomes `{A, B, C}`, where C's `topParentId` is A.
Even when A and B are old and visible, schedule A's reply expansion until C's
content is obtained. If the attempt runs out of budget, report one known missing
content ID and continue later. Do not report the article as checked-complete.
If the complete valid index is unchanged, additions need no expansion, but
edits may still exist and await the separate content recheck.

### Native Observation and Binding

Compare the mechanisms before approving any permission change:

| Mechanism | Permissions/environment | Important risk and coverage limit |
| --- | --- | --- |
| Firefox `filterResponseData` | Add `webRequest`, `webRequestBlocking`, `webRequestFilterResponse` to the existing Firefox MV3 manifest; keep the SA-only host scope | Runs on the response path; a faulty filter can stall or corrupt page data, so immediate forwarding, disconnect and byte-preservation tests are release gates |
| Observe the page's own fetch/XHR in MAIN world | Existing SA host plus scripting can inject the observer without new network permissions | Replaces/wraps page functions; the page can detect, alter or bypass the hook. Late injection, cached functions, other worlds/workers and response buffering can miss data or change behavior |

An isolated-world hook does not intercept the page's own fetch functions.
MAIN-world observation must forward original calls/results unchanged, bound and
cancel copied-body reading without consuming the original, and treat its page
message bridge as untrusted data, never commands. It must not inspect headers
or credentials. Avoiding an extra permission is not proof of lower overall
risk. These are mechanism constraints, not a tested Firefox implementation.
See [MDN ExecutionWorld](https://developer.mozilla.org/en-US/docs/Mozilla/Add-ons/WebExtensions/API/scripting/ExecutionWorld)
and [filterResponseData](https://developer.mozilla.org/en-US/docs/Mozilla/Add-ons/WebExtensions/API/webRequest/filterResponseData).

Recommend the response filter for this dedicated Firefox collector: it gives
tab/request correlation without modifying page request functions, and forwarding
failure modes can be tested directly. This is conditional on permission approval
and the Firefox gate below, not permission to install now. Do not silently
substitute a page hook if the filter is unavailable; use the admitted DOM fallback
and submit a changed observer design separately.

Only attach to collector-owned, currently leased SA article tabs and the
reviewed comment-map/comment-content endpoint shapes. Check tab, article,
generation and request method. Observe normal page responses only; no direct
fetch, replay, credential/header inspection, external export or raw-response
persistence. Index memory contains only needed identity, relation and creation
fields; content responses are reduced to admitted comment fields through the
normal local store path.

Use Firefox `filterResponseData` with original chunks written immediately,
before buffering or parsing. Parse after forwarding, never wait for the parser
to release page bytes. Proposed copy bounds: 8 MiB per response, 16 MiB per
attempt, four concurrent filters, and 20,000 index entries. Crossing any bound
abandons observation, disconnects that filter and records index unavailability.
Exceptions, cancellation and navigation changes disconnect; normal completion
closes the filter. Never suspend the stream. Test exact byte preservation and
cleanup for every branch. This API controls the response stream; it is not a
zero-risk or zero-overhead mirror. See [MDN filterResponseData](https://developer.mozilla.org/en-US/docs/Mozilla/Add-ons/WebExtensions/API/webRequest/filterResponseData)
and [StreamFilter](https://developer.mozilla.org/en-US/docs/Mozilla/Add-ons/WebExtensions/API/webRequest/StreamFilter).

The separate Firefox MV3 release declares `webRequest`, `webRequestBlocking` and
`webRequestFilterResponse`,
with only the existing SA host permission. No all-URLs or service-worker-script
permission is needed. The permission is technically host-scoped; owned-tab and
endpoint narrowing is additionally enforced in code. Settings off detaches
listeners/filters and uses DOM fallback. Chrome native-response capture is out
of scope. A release checklist must show the exact permission prompt, extension
build/hash and enable/reload procedure before the operator accepts the update.

Stage 2 begins with a separately authorized Firefox collector feasibility test,
not another Chrome probe. On the two reviewed articles, bound initial checks to
three attempts each, without expansion or extra endpoint requests. Verify the
actual installed Firefox version, owned-tab scoping, index completeness, normal
page operation and filter cleanup. Record full lease-to-release occupancy plus
navigation-to-index, validation/save and cleanup components; report cold/warm
attempts, failures and fallback counts separately. Do not claim a percentile
from six samples. Failure of this gate blocks native activation, not DOM use.
Only then proceed to the approved content-binding/new-reply pilot. The historical
3.57-second Chrome probe is not a Firefox end-to-end latency guarantee.

Strict validation covers article identity, complete response shape, pagination,
integer/string ID normalization without numeric precision loss, unique IDs,
valid offset timestamps, existing roots/parents, absence of cycles, and the
same-observation article total where available. Pinned ordering is not creation
ordering. A partial, cached-unproven or inconsistent index cannot prove absence.
Do not assume one response is complete merely because prior samples were.

Bind native IDs to text through content JSON containing both. DOM matching is
secondary and must be uniquely corroborated; ambiguous or unmatched rows remain
unconfirmed. Store `native_id` uniquely within the article, native root/parent
separately from DOM root and mention-inferred addressee, and `content_hash`
excluding observation time and likes. Do not equate an unverified `parentId`
meaning with the direct addressed person. Confirm native relationship semantics
against content/DOM fixtures before projecting that edge as verified.

Preserve local `comment_id`, row IDs, references and frozen legacy date inputs.
Apply exact `createdOn` as the higher-authority event time when binding succeeds.
First deduplicate by native ID and existing unique content/identity evidence.
A new ID with `createdOn` after the article's last admitted successful **comment
capture observation** may create a local row. This baseline is not the last
article/list fetch, task finish time, failed attempt or metadata-only count
check. Advance it only with an accepted current-revision comment capture and
its explicit coverage; an absent baseline does not satisfy this test.

For older IDs, compare native time converted to Eastern wall-clock minute with
legacy identity evidence, author and content. A unique confirmed match binds in
place; no same-author/minute candidate may be overwritten on similarity alone.
The ambiguous same-author/minute/different-text case is staged. A genuinely
new, nonambiguous row can be admitted within the authorized capture scope even
when it predates the baseline. An already confirmed native binding has priority
over re-running legacy matching. Exact detailed staging rules receive their
own fixture-backed review; do not copy the old UTC comparison.

Same native ID with changed content hash updates that row and invalidates its
derived features. A disappearing ID only gains "not in latest complete index";
it is not deleted. A similar disappearing/appearing pair is a suspected identity
change, not an automatic merge. ID stability after an edit remains unverified.

### Targeting and Completion

Diff each valid complete index against confirmed native bindings. Group missing
in-scope IDs by native root. Navigate/scroll through the page normally, identify
that root with verified binding, then expand only required groups. Replies can
be oldest-first, so reaching their newest reply can still require many clicks;
native targeting reduces the number of groups, not necessarily clicks within
one very large group. Never use a known parent, known reply prefix, or the first
old root as proof that newer replies are absent.

Scoped recovery admits replies created in the last 30 days even when their root
is years old. Retain the required ancestor identity/grouping; older ancestor
content, if necessary, is an explicitly labeled structural exception, not an
authorization to refill the entire thread. Old missing IDs outside that scope
do not generate daily repair debt. Save in-scope content from normal responses;
discard unneeded old content rather than silently expanding the restore scope.

Keep distinct progress fields for index observed/aligned within scope, known
content still missing, last complete content recheck, and historical coverage.
Only all index IDs with admitted content can mean unqualified "index aligned";
a 30-day scope must say "recent scope aligned". A partial incremental attempt
never sets `structure_rebuilt_at`, full-history completion or absence-in-complete-
content-scan flags. Existing current-revision and terminal/full-DOM gates remain.

Proposed routine attempt bounds: up to 60 seconds including navigation/index;
a changed-content continuation may use up to 120 seconds within its separate
daily allowance. These are pilot candidates, not settings changes. Yield between
bounded page actions and persisted batches. Preserve unresolved target IDs and
resume fairly; never restart a ten-minute full scan just because count differs.

### DOM Fallback

Compare exact counts from the same source on successive page observations, not
SA total minus retained rows. Equal count can skip routine expansion while
retaining prior unresolved work and periodic recheck debt. Positive delta N:
inspect newest root comments, then bounded recent root groups until observed
new local rows explain N or the attempt limit is reached. A known root cannot
end reply traversal; negative counts, more/fewer new rows than expected and
uncertain identity remain partial.

Use a small observation ledger: previous/current source counts and observation
IDs, current-revision outcome, remaining unresolved work. Save content and the
receipt atomically/idempotently through the owner. Do not allocate additions by
comment-time intervals. A later unchanged count cannot clear an earlier unresolved
delta. Historical missing rows can explain a count difference accidentally, and
delete-plus-add can net zero; even a matched count is only **count reconciled**,
not exact discovery or recent completeness. Fallback adds no full-scan retry to
the same attempt and does not reset the elapsed budget.

An unavailable index or archived lack of observations is not proof of 30 days
of inactivity. Native additions with content still pending are activity, not
silence. Index-only edits are not discoverable: content rechecks remain necessary.

## Frequency Rules

Defaults below are review proposals based on the user's requested holding-stage
taper. They are not active settings. Age uses America/New_York calendar dates;
execution intervals use UTC instants/elapsed seconds. Explicit manual-only,
archive, security-removal and permission restrictions precede all boosts.

| Holding stage | Base comment check interval |
| --- | --- |
| Current, days 0-7 from period entry | 1 hour |
| Current, days 8-30 | 4 hours |
| Current, day 31 onward | 8 hours, without an article-age cutoff |
| Fully Closed, days 0-30 | Base interval frozen at exit |
| Fully Closed, days 31-90 | 1 day |
| Fully Closed, days 91-180 | 3 days |
| Fully Closed, day 181 onward | Manual only |
| Old period after confirmed re-entry | No daily monitoring; historical access retained |
| Unassociated article, publication days 0-7 | 6 hours |
| Unassociated article, publication days 8-30 | 1 day |
| Unassociated article, day 31 onward | Manual only |

Apply these modifiers in order:

1. Focus uses base. Other articles in the same admitted period use three times
   base, except articles with a confirmed new comment within seven days use base.
2. An eligible new article's first three calendar days have an interval no
   longer than two hours. This also accommodates a new addition/trim article
   without resetting the holding period. A historical newly downloaded article
   does not qualify as newly published. Uncertain publication time cannot
   restart this boost repeatedly.
3. Proposed Current inactivity rule, **pending user confirmation**: focus keeps
   its stage cadence regardless of inactivity. Only nonfocus articles with
   reliable observations covering 30 days without additions move to weekly
   checks. Establish an initial admitted index baseline first; an observation
   gap exceeding two scheduled intervals, fallback-only count evidence or
   pending new-ID content cannot qualify as confirmed inactivity. Finding a new
   ID ends the weekly state, restores base cadence via the seven-day activity
   rule, and retrieves its content even if hidden under an old root. Weekly is
   a detection-delay tradeoff, not permission to ignore See More Replies. If the
   user does not accept it, keep modifiers 1-2 without inactivity demotion.
4. Coalesce multiple roles/associations to one article job at the shortest
   applicable interval. Known missing content gets a visible continuation, not
   a silent delay until the next periodic index check. Apply daily budgets and
   source backoff after choosing the desired cadence; show when they prevent it.

No rule in this table deletes comments or articles. Later raw-retention choices
may stop keeping old text while preserving derived evidence and citations, with
explicit previews and saved-article/period exceptions.

## Portfolio and Article Discovery

Refresh paired Current/Closed lists every two hours. Changes enqueue related
article discovery/association work rather than a full comment scan. Even when
counts are unchanged, metadata and evidence must be refreshed; weight-only
movement is not a trade.

Check the article list daily, traversing until a verified overlap with the
previous admitted discovery frontier, with pagination/identity checks and retry
debt. A daily timer alone does not guarantee completeness. Partial traversal or
missing overlap stays pending; do not advance a completion watermark over a gap.

Add an optional release-day boost using a supported exchange calendar: first
NYSE trading day of the month and the first trading day on/after the 15th.
This is consistent with the [publisher's schedule](https://help.seekingalpha.com/when-are-the-picks-added-to-the-alpha-picks-portfolio)
and the 17 local 2026 Stock Buy samples. Weekday-only calculations miss holidays.
Use the [NYSE calendar](https://www.nyse.com/trade/hours-calendars) contract,
not a guessed weekend shift. Proposed boost: every 30 minutes from 09:00 to
17:00 Eastern on those days, bounded and coalesced with daily/list-triggered work.
It reduces expected delay; it cannot exclude unscheduled updates or establish an
exact publication hour. Do not stop after one article if another could appear.

The local inventory has at most two articles on a date, but is not proven to be
the publisher's complete history. Validate all retained acquisition evidence,
not only the subset titled Stock Buy, and report missing-history limitations.

## Backend Scheduling and News

Reuse the existing acquisition owner, token/generation fences, native receipt
and telemetry outbox. Extend that one service; do not add an independent browser
scheduler or a second collector. The extension polls for due work once per
minute while enabled. Backend unavailability stops new automatic work and is
visible; it must not fall back to duplicate local alarms.

Separate job kinds: market news, portfolio pair, article discovery, comment
index/count check, changed-content continuation, and low-priority deep work.
Priority is news, portfolio/article discovery, comment work, then deep work.
Use oldest-due fairness within a class, reserved allocations for lower classes,
and coalescing per article/scope. A release boost cannot starve normal comments.
While comment work is eligible and has daily allowance, reserve a bounded turn
after at most 30 minutes of eligible queue wait, at the next safe checkpoint;
continuous higher-priority arrivals cannot reset that wait. Within comment work,
an article's known missing-content continuation precedes its redundant next
index check. Report a missed protected turn as scheduler debt, not inactivity.

Each lease includes policy revision, due reason, scope, remaining allowance,
deadline and resumable checkpoint. Complete the current bounded page action and
durable save before yielding; never interrupt a store transaction or swallow a
filtered response. Reserve cleanup time and retain the existing recovery rules.
A crash does not free a lease or erase used budget based on guesswork. Old
generation packets cannot clear newer pending work.

Budget actual collector occupancy using monotonic receipts, including navigation,
failed attempts and bounded retries; queue wait is separate. Charge the entire
attempt to its start day in the budget timezone (default Asia/Taipei), including
cross-midnight work. Do not split it or reset its remaining allowance at midnight.
A later continuation is a new admitted attempt. Clock changes cannot refund usage.
Admission reserves enough allowance for the next bounded action and cleanup.
This caps admitted work, with at most the already admitted action/cleanup
overrun; it is not a promise of instantaneous hard cancellation.

The default news interval stays at 15 minutes; preserve an existing explicit
numeric interval during migration. Use stable news IDs and a stored discovery
frontier,
not rolling article publication times. No overlap with prior IDs must trigger
bounded continuation toward the previous frontier. Also guard pinned/reordered
items and pagination gaps when some overlap exists. A single shared ID cannot
prove the missing interval complete. When time/budget runs out, retain a visible
gap and resume; never label it complete. Uncertain dates do not decide overlap.
News Auto is a separate follow-up after Stage 3, as specified below.

News and routine work can preempt deep work only at safe checkpoints. If a
global/category allowance prevents urgent work, show its age, reason and next
eligibility; do not hide deferred news to preserve a green health indicator.
Policy exclusions remain separate from data coverage and health failures.

### Health After the Split

Replace the combined `alpha_picks_sync` health anchor with per-kind accepted
success anchors, not a shared latest-success clock. Keep collector ownership,
native-host availability and telemetry delivery health separate from source
freshness, backlog and content coverage. Historical v1/v2 receipt eligibility
and hashes remain unchanged; do not reinterpret old events as successes for
jobs that did not yet exist. At switch-over, each new kind starts unobserved
until its own qualifying result. An existing monolithic receipt may seed a
baseline only if its persisted phase evidence proves that kind's success.

Below are proposed Stage 3 alert thresholds, to verify against shadow schedules,
not active settings. `I` is that target's effective interval; age is measured
from its last qualifying observation. No prior anchor means age since initial
due time. Work becomes visibly due as soon as scheduled, even before an alert.

| Kind | Advances its own healthy-success anchor | Warning / critical stale or backlog threshold |
| --- | --- | --- |
| News discovery | Admitted list traversal reaches the prior frontier or proven terminal; zero new IDs is valid success | Success age >2I / >4I (30 / 60 min at 15 min); unresolved discovery gaps of the same age escalate separately |
| Current/Closed lists | Both pages pass paired admission, including no-change observations | >2I / >3I (4 / 6 h); a stale/incomplete pair cannot infer an exit regardless of alert state |
| Article discovery | Traversal reaches the admitted overlap/frontier or proven terminal, including no new articles | >2I / >3I (48 / 72 h daily); during release boost, an unserved due boost warns after 60 min and is critical after 120 min |
| Comment check, per article | Valid complete index or successful bounded DOM count observation with its weaker coverage label | >2I / >3I for overdue eligible targets; never combine all articles behind one successful article's anchor |
| Known changed content / discovered body debt | All admitted in-scope target IDs saved or individually resolved with verified source-unavailable evidence | Oldest unresolved eligible target >1 h warns / >24 h is critical; a count-only or partial scan cannot clear this debt |
| Deep/recheck work | Completed scoped target or persisted traversal checkpoint; not a routine sync anchor | Pending eligible work without a serviced checkpoint for 3 / 7 eligible daily budget windows warns / is critical |

Outside a permitted window, not-yet-due periodic work, explicit manual-only
scope, archive exclusion and disabled switches are policy states, not failures.
Budget/cooldown/priority delays remain visible with reason and next eligibility;
they do not advance success anchors or hide an overdue SLA. An expected delay
is not an immediate failure, but persistent starvation still escalates at the
table's limits. Source failures and collector recovery faults remain explicit
independent errors even before freshness ages out. Rollout records when monitoring
was enabled so paused time is not invented as a missed eligible budget window.

Policy comment exclusions must not invalidate successful list/article discovery
or change historical coverage. This preserves the intent of the 1b health fix.
News discovery can be healthy while body debt is overdue; display both. News
density/feed-lull checks and source publication quality retain separate indicators
from collector freshness. Overall status is a breakdown with worst eligible
state, never green solely because an unrelated class succeeded. Implement this
contract together in `extension_run_protocol`, job-run/read-model owners and
`sa_extension_health`/`sa_market_news_health`, with matching Settings/popup views.

### News Auto Redesign (Separate, After Stage 3)

Do not select the existing Auto mode. `MARKET_NEWS_AUTO_SYNC_WINDOWS_ET` came
from the April 23 density-driven change `3df781ad`, using the historical news
timestamps affected by the browser/Eastern interpretation error. Its schedule
is displaced by about 12 hours for the inspected daylight-time data; it is not
a rule that can be repaired by rotating every future schedule a fixed 12 hours.
The operator's fixed 15-minute mode is unaffected by this Auto scheduling bug.

The [evidence report](../../maintenance/SA_HOLDING_PERIOD_EVIDENCE_20261014.md)
records both the earlier 484-row combined sample and an October 15 morning
recheck. October 13 Eastern has 26-35 rows/hour at hours 06-09 and 0-2 at 19-23;
October 14 has 20-34 at 06-09. Old Auto assigns 60 minutes to that busy morning
and 5 minutes to the quiet evening. At the recheck, October 14 Eastern is still
in its 19:00 hour: 20-23 cannot be counted as zero-density observations yet.
This is evidence against the old rule, not a trained replacement or two complete
Eastern days.

The future Auto plan must meet these requirements:

- Completeness belongs to admitted discovery frontiers, overlap checks and
  durable unresolved-gap continuation. Auto only adjusts discovery latency/cost;
  it cannot certify that source history is complete or guarantee recovery if SA
  no longer exposes a missed item. Never clear a gap because Auto slows down.
- Fit a base Eastern-time profile from at least four weeks of reliable source
  publication times and known acquisition coverage. Exclude uncompleted hours,
  unverified/future/conflicting times and undetected collection outages from
  zero-news evidence. Do not substitute fetched time or use later historical
  catch-up rows as newly arriving publications. Count each news ID once; report
  original-publication versus rolling-update behavior separately.
- Group NYSE closed days with weekends for the initial base schedule, using
  the exchange calendar and timezone database. This is a starting policy, not
  proof that non-US/holiday news is quiet. Actual volume/gaps may shorten it.
  Recompute periodically from admitted data; Settings shows the window, sample
  counts, coverage exclusions, timezone/calendar, rule version and fit time.
  Insufficient or degraded evidence uses the explicitly chosen fixed interval.
- Use a discrete 5-60-minute ladder, proposed `[5, 10, 15, 30, 60]`. Substantial
  genuinely new arrivals or a required frontier continuation shorten the next
  interval one step. Two consecutive successful, gap-free, zero-new observations
  may lengthen it one step. Failure, partial results, budget deferral and backfill
  are not zero-new successes. Define the substantial-volume threshold and
  anti-oscillation behavior in that separate plan; do not invent them here.
- Gap recovery retains its own due work and budgets. Never wait for the next
  Auto timer to service known debt, bypass source backoff, borrow budgets or
  ignore the protected comment turn. Use the effective scheduled interval for
  news-health deadlines, without moving an existing overdue deadline forward
  each time Auto changes its estimate.
- The suggested 06-11/16-17 at 10 minutes, 19-04 at 60 and the remaining hours
  at 15 imply 81 starts on an ordinary 24-hour weekday, versus 96 at fixed 15.
  This is arithmetic, not accepted intervals or measured occupancy savings;
  adaptive steps, continuation, retries, holidays and DST days change it.
  Replay held-out covered days, then shadow the backend schedule before any
  separately approved activation. Report detection delay, gaps and actual cost,
  not merely fewer starts.

Implement none of this in Stage 1. Stage 3 still removes legacy Auto with the
explicit migration rules below; this new Auto needs its own reviewed plan after
the unified scheduler and gap handling exist. It does not block comment features
or selective recovery when the four-week sample is not ready.

## Settings and Popup

Settings is authoritative for all intervals and daily budgets. Expose the fixed
holding-stage rows with interval menus, article discovery/release boost, news
interval, deep-work window/budget, and passive-JSON switch. Show per-class actual
time, allowance, next work and deferred counts/reasons. Estimated daily time is
a range with sample coverage, not a promise. A period/article view distinguishes
focus, current monitoring reason and historical coverage.

Popup retains enable switches, explicit manual commands, next work and queue
state. Remove duplicate Alpha Picks/news interval controls. Rename repair to
comment backfill, distinguish daily missing content from historical debt, and
show today's allowance. Opening Settings/popup does not trigger a capture.

At the separately approved scheduler rollout, migrate old cadence settings once
through their owners. Preserve enabled/disabled state, the chosen news interval,
deep window/backoff/caps and manual exclusions. Replace `comment_scope` and
`comment_max_article_age_days` with period policy, without interpreting zero as
permission to scan every archived article. Retire extension-local repeating
alarms only after the backend/extension protocol handshake; refuse an incompatible
pair rather than running both schedules. Show the old-to-new setting preview
before activation. No hidden fallback to defaults after a failed migration.

### Backend Field Migration (All 18 Current Fields)

The source owner is `src/sa/article_acquisition_settings.py`, profile key
`data_sources.sa_article_acquisition.settings`. These are Stage 3 dispositions;
Stage 2 may still consume the existing fields until the coordinated switch.
Rename means copy the saved value through an owner migration and remove the old
live key, validators, UI, protocol consumers and docs. Keep no indefinite alias.

| Current field | Disposition | Target meaning / migration rule |
| --- | --- | --- |
| `max_articles_per_job` | Keep | Article-selection batch cap; zero still means no selection-count cap, not unlimited elapsed time |
| `body_scope` | Keep | Existing body scope, separate from comment period policy |
| `body_lookback_days` | Keep | Existing body lookback; preserve zero semantics |
| `comment_scope` | Delete | Replace current/tracked ticker expansion with admitted holding-period/role eligibility |
| `comment_max_article_age_days` | Delete | No article-age comment cutoff; preview explicitly shows saved zero replaced by period policy, not by 60 days |
| `body_max_failures_per_item` | Keep | Existing per-item body retry cap |
| `body_retry_delay_seconds` | Keep | Existing body retry delay |
| `comment_recent_scan_seconds` | Rename | `comment_check_budget_seconds`: whole index/count attempt, including DOM fallback; any change of effective scope/value is shown in preview |
| `comment_large_thread_count` | Delete | No total-count threshold for routine whole-thread expansion; changed-content targeting and time budgets apply to small and large threads alike |
| `quick_sync_budget_seconds` | Rename | `routine_attempt_budget_seconds`: per list/discovery/body slice rather than a combined AP sync; preserve value and preview changed job granularity |
| `comment_repair_interval_seconds` | Rename | `deep_interval_seconds`: minimum delay between automatic deep admissions; zero preserves automatic-deep disabled state, not manual-only for all comment checks |
| `comment_repair_budget_seconds` | Rename | `deep_attempt_budget_seconds`: attempt cap, distinct from the new daily budget; preserve the user's 600 seconds if still configured |
| `comment_repair_no_progress_seconds` | Rename | `deep_no_progress_seconds`: traversal-stall cap; preserve zero meaning and validation |
| `comment_repair_window_start` | Rename | `deep_window_start`: preserve the saved wall-clock value and its existing timezone interpretation |
| `comment_repair_window_end` | Rename | `deep_window_end`: preserve equal-endpoints/all-day behavior |
| `comment_repair_backoff_after` | Rename | `deep_backoff_after`: preserve threshold for unreconciled, no-progress work |
| `comment_repair_backoff_seconds` | Rename | `deep_backoff_seconds`: preserve initial cooldown |
| `comment_repair_backoff_max_seconds` | Rename | `deep_backoff_max_seconds`: preserve maximum cooldown |

New controls have real backend consumers: the stage interval table, portfolio
and article intervals/enables, release boost, news interval/enable, passive-JSON
enable, comment/deep enables and per-kind daily budgets. Stage boundaries stay
fixed. No general-purpose focus approval or per-like/universe version settings.
For duration fields where zero previously allowed unlimited work, the preview
must show a finite automatic attempt cap selected before activation; do not
silently turn zero into zero work or unlimited automatic work. Manual commands
retain explicit scope and safety bounds. This is a migration decision, not a
request to change the user's current zero age setting.

### Extension-Local Setting and State Migration

Inventory comes from `background.js`, `popup.js`, `comment_repair.js` and the
body/financial recovery owners. Runtime state is not an obsolete preference.

| Existing key / mechanism | Disposition at scheduler switch |
| --- | --- |
| `alphaPicksAutoSyncEnabled` | Move to backend portfolio/discovery/comment automatic enables; preserve off. Automatic deep additionally remains off if old repair interval was zero |
| `alphaPicksAutoSyncIntervalMinutes` (15/30/60) | Delete; a combined interval has no one-to-one split mapping. Show old interval beside new stage/list/discovery defaults and require activation approval |
| `alphaPicksAutoSyncRevision` | Use to fence the one-time export, then remove; backend policy revision becomes authoritative |
| `marketNewsAutoSyncEnabled` | Move to backend news enable, preserving off |
| `marketNewsAutoSyncIntervalMinutes` (5/15/60 or `auto`) | Move numeric value unchanged to backend news interval. For `auto`, require an explicit fixed interval choice in preview or abort migration; do not silently choose 15 minutes |
| `marketNewsAutoSyncRevision` | Fence export, then remove in favor of backend policy revision |
| `marketNewsAutoSyncLastStartedAt` | Remove the old Auto-admission clock; seed no success from a start time. Use accepted receipts/leases for new due state |
| `MARKET_NEWS_AUTO_SYNC_WINDOWS_ET` and popup Auto resolver | Delete with legacy Auto; a new Auto design remains separate, with no hidden heuristic fallback |
| `alpha-picks-auto-sync`, `market-news-auto-sync` alarms | Delete old alarm creation/dispatch paths after migration handshake; one backend polling alarm drives new work |
| Existing minute comment-repair alarm | Replace with the same shared poller, not another competing scheduler |
| `companyFinancialRefresh` and `company-financial-refresh` alarm | Keep unchanged and outside this acquisition-cadence migration; preserve enabled, target mode/tickers, statements/views, per-view intervals and financial gap |
| `sa-acquisition-cooldown` alarm | Keep admission/recovery function; it is not an independent content cadence |
| `saAcquisitionRestriction`, `saAcquisitionPending`, `saAcquisitionStatus`, `saAcquisitionLedger`, `saAcquisitionRuntime`, `saCollectorTabs`, `companyCollectorIdentity` | Keep ownership, pending work, recovery and identity state; do not clear to make migration pass |
| `saBodyV2Upgrade`, `saArticleBodyRecovery`, `saArticleBodyRecoveryV2`, body/news recovery state and continuation alarms | Keep resumable manifests and owner guards; distinguish explicit recovery from daily scheduling. Migration does not start the paused 269-body campaign |
| `arkscope.sa.telemetryOutbox.v1`, `arkscope.sa.telemetryOutboxState.v1`, `arkscope.sa.lastRun.v1` | Keep delivery/history state and idempotence; never discard pending receipts |
| `lastRefresh`, `lastMarketNewsRefresh`, `lastCompanyCapture`, `manualDraft` | Keep presentation/manual-draft state; never treat a presentation timestamp as the authoritative health anchor |

Export the preference values and revisions while acquisition is stopped; preview
all transformations, then commit the backend policy atomically through its owner.
Require the compatible extension's acknowledgement before retiring old keys and
alarms. An acknowledgement failure leaves automatic acquisition stopped for
operator resolution, not two active schedulers. Popup switches become backend
commands with revision checks; disconnected local stop remains a safety action,
not a second frequency authority. Extension-wide disable always prevents polling.
The migration tests enumerate the old keys and every remaining reader/writer,
including alarm recreation on startup. Removal is more than hiding controls.

## Comment Features and Retention

Connect successful comment saves to a durable local dirty-work record in the
same owner transaction. Process it outside the collector using the existing
`CommentSignalExtractor` and signal-store functions. Do not block ingestion on
extraction or run a model/external service. Automatically enqueue newly stored
comments and content-hash changes only; retry unfinished dirty work idempotently
by comment identity and input content hash. Keep the extractor's existing rule
version as result provenance, not a new universal invalidation framework.
Likes-dependent scores use a periodic local batch; a changed vote count is not a
text edit. A rule or association correction uses an explicit scoped local batch,
not per-vote or security-universe version machinery in this first stage.

Store per-security/day counts, heuristic sentiment/topic features and high-value
references with source coverage, event-time basis and computation/availability
times. Recompute affected aggregates after an edit or corrected association;
do not increment counters twice on receipt replay. Multi-security attribution
must be explicit. Missing sentiment is not a neutral score and incomplete
capture is not zero discussion. Historical features computed today were not
available at the historical event time. These are versioned local heuristics,
not validated market-wide sentiment or a trading signal.

Long-lived compact features are useful, but do not replace all raw evidence:
deleted text cannot support new extractors or be reconstructed from an aggregate.
Decide raw retention and citation behavior in a later review, with saved-period,
saved-article and research-dependency exceptions. Then preview eligible deletions
and obtain approval. No automatic deletion or blanket permanent-retention promise
is added here. Cold backups remain untouched until that decision.

## Selective Archive Recovery

After period/focus classification and incremental capture are accepted, generate
a fresh preview for all 283 archived articles. Classify Current focus, Current
same-period recent activity, unknown activity, other periods and unassociated.
Do not present the earlier 22 ticker-linked articles as a verified recovery set;
the period-based result can differ.

For unknown activity in a confirmed Current period, admit a bounded index/count
inspection without opening general historical capture. A complete native index
can identify recent replies under old roots. Without it, bounded DOM results may
remain unknown; stop on the cap and show that limitation instead of concluding
inactive or expanding the whole article. A focus from accepted associations is
eligible even before an activity sample exists.

Operator approval activates a scoped recovery enrollment through the owner.
Keep archival history and record the new recent-only scope; do not erase the
archive decision to bypass guards. All paths must honor the same enrollment:
routine, full/manual, body recovery, comment backfill and replayed old packets.
Save only the authorized recent content and needed structural ancestors.
Archives outside the selected scope stay archived. Do not repeatedly queue the
historical count gap. Provide per-article progress, captured recent IDs, unknown
activity and budget deferrals. Cold backup remains the rollback evidence, not
an automatic database restore mechanism.

## Collector Cost and Admission Targets

The observed 230.24 minutes on October 14 through 23:17 Taipei are a **partial
day with a policy change at 21:03**, not a stable age-zero baseline. The five
post-change repair attempts used 33.59 minutes; they do not establish an extra
hour per day. Collect comparable full natural days before claiming a reduction.

An illustrative 129-check day is derived from the currently eligible 41
articles using their latest linked tranche's entry-date band: 39 at three
checks/day and two at six checks/day. This is a sizing proxy, not the final
period-classified inventory; roles, Closed periods, restored articles and
boosts will change it. Existing combined jobs do not actually visit all 41
every hour, so 984 full visits/day is not a valid baseline.

Use `T = news + lists/discovery + checks + changed-content + deep + retries`:

| Component | Illustrative ordinary day | Basis |
| --- | ---: | --- |
| News | 60 min | Rounded current observed workload; peaks remain variable |
| Portfolio/discovery | 25 min | Planning allowance for split lists and discovery |
| 129 index/count checks | 32.25-64.5 min | Assumed 15-30 seconds each; not measured native pilot performance |
| Changed-content retrieval | 20 min | Explicit planning assumption, additional to checks |
| Deep work | 30 min | Proposed daily admission allowance |
| Total before retries | 167.25-199.5 min | About 2.8-3.3 hours, not a guaranteed 2.5-hour result |

The historical Chrome probes are faster than the 15-30-second planning range:
three distinct 9500129 captures reported 3.570, 5.528 and 4.526 seconds, each
with 1,120 index entries. The smaller article reported 3.518-3.532 seconds.
Those are probe navigation/collection timings, not Firefox collector receipts.
At 3.6 seconds, 129 checks would cost 7.74 minutes and the illustrative total
would fall to 142.74 minutes before retries, but that is an optimistic scenario,
not an accepted operating target. Stage 2 must replace these assumptions with
measured full Firefox occupancy, separately pricing changed-content retrieval.

If 22 additional eligible articles each need three checks/day, the extra 66
checks alone add 16.5-33 minutes at those assumptions. Do not promise the same
total after recovery without recalculating its preview.

Conservative stress case: news 90 + lists 30 + checks 129 (60 seconds each) +
changed content 40 + deep 30 = 319 minutes before extra retries. Proposed rollout
budget for discussion is 240 collector-minutes/day, partitioned as news 90,
portfolio/discovery 30, comment checks/content 90, deep 30; used retries count
inside these allocations. Work above admission limits is visibly deferred, not
silently discarded. First version has no inter-class lending: unused allocations
remain unused. The 90-minute comment allocation is protected from news/deep
consumption, with oldest-due admission at safe checkpoints so priority cannot
starve it. Cross-midnight attempts stay charged to their start day. This budget
is not activated by approving
the design; its value and resulting delay preview need rollout agreement.

Acceptance compares at least seven comparable natural days against the age-zero
baseline, reporting complete days and cross-midnight work separately. Report
page-check and changed-content timings independently, bytes filtered, expansions,
known missing IDs, capture failures, added/edited rows and deferred time. A time
reduction caused by leaving due work undone is not an efficiency pass. Do not
require six additional forced full scans solely to finish the old timing quota;
use natural samples and disclose any remaining measurement gap.

## Stages and Review Gates

| Stage | Deliverable | Gate before next dependent change |
| --- | --- | --- |
| 1. Periods and article roles | Paired admission, one baseline plus change events, read-only classification, deterministic focus/update projection and paged read contract | QXAG/QXAT/re-entry and replay fixtures; association diff reviewed; agent/SDK MCP envelopes <=8,000 with default reserve; no automatic archival or scheduler switch |
| 2. Native incremental collection | First Firefox collector feasibility/latency, then native/content binding, bounded DOM fallback and scoped continuation | Permission and pass-through gates before installed pilot; approved two-article content pilot including a real new comment/reply; comparison against 610 sec / 298 expansions |
| 3. Backend scheduling and UI | Independent jobs/health anchors, stage cadence, fixed per-class budgets, exhaustive Settings/popup migration | User update-rejection or focus-override path before focus drives scheduling/recovery; shadow due-work/cost/health preview; 18-field and local-key migration tests, no duplicate alarms; user agrees to pending cadence, budgets, any Auto replacement and maintenance window |
| 4. Local feature automation | Content-hash dirty queue, local extraction/aggregates, periodic likes batch, separately approved backlog pass | Save/replay/edit/crash tests; no model/network calls; source coverage and availability times exposed |
| 5. Scoped archive recovery | Current focus plus recent-active preview, bounded unknown inspection, recent-30-day enrollment | Per-article scope and budget approval; no full historical refill or archive bypass |
| 6. Retention | Feature/citation requirements, saved exceptions, raw-data deletion preview | Separate explicit approval; no automatic delete at prior stages |

Stage 2 uses existing passive evidence for fixtures; its first live gate is the
actual Firefox collector, not a repeated Chrome session. It need not wait for
every historical association to be resolved. Native pilot targets must have
unambiguous identity and an explicit limited scope. Its full activation must
not bypass Stage 3 budget admission. Keep each stage as a separately reviewable
candidate; no implementation starts from this document alone.

Schema changes go through `sa_capture_store` and the existing profile/acquisition
owners. Allocate sequential migration versions when each reviewed plan is cut
from its actual base; do not let period, native-ID and feature proposals all
claim v12 independently. Use additive transitions until readers/protocols are
admitted, then remove obsolete settings only in the approved scheduler switch.

Each rollout requires collector idle/no recovery, stopped automatic acquisition,
fresh WAL-safe backups and read-only baselines, owner migration/verification,
the reviewed commit/builds, extension permission/reload confirmation where
applicable, and the agreed App restart. Preserve Gateway and other providers.
Compare retained IDs, associations and settings to the preview. Do not auto-
restore an entire database on failure; stop and report before an owner-managed
rollback. No maintenance window is requested or executed by this design batch.

## Tests and Acceptance

All tests below are requirements, not results of this documentation change.

- Periods: decimal weight gate boundaries and skipped rows in both DOM paths;
  Closed absence does not remove evidence; simultaneous Current/Closed, multiple tranches, trim then full exit,
  true exit/re-entry, same-symbol different security, stale/partial/mixed-generation
  pairs, empty DOM, price-driven weight change and uncertain historical gaps;
  QXAK's two reconstructed periods, 50 wholly Closed symbols, QXAO/QXAM admitted
  alias versus missing authority, no backdating exit to an earlier trim;
  baseline plus event replay matches admitted membership, no-change checks add
  no events, crash/replay cannot commit an event without its state change.
- Articles: QXAT trim not full exit, missing QXAV/QXAQ associations, real update
  projection, accepted manual links, deterministic same-date focus and honest
  date precision, exact-title evidence with period/content gates, new focus with
  continuing old-thread discussion, and one capture for multiple associations.
- Index/content: new root, new folded reply under an old root, already-known
  roots, pinned rows, edit, disappearance, changing index during capture,
  offsetting add/delete, partial/wrong-article responses and unconfirmed binding.
- Stream filter: original byte sequence unchanged, immediate forwarding before
  parser completion, chunk splits/encoding, oversized copy, malformed JSON,
  disconnect/cancel/navigation/error, Settings off, unrelated tab/endpoint and
  bounded memory/concurrency. No response is delayed for parsing or swallowed.
- Identity/time: native/local ID preservation, unique same-article binding,
  ambiguous match refusal, native seconds superseding Eastern estimates,
  DST fold/gap, future/invalid time, and immutable legacy identity input.
- Scope: old root with in-window reply, minimal ancestor exception, no historical
  refill from archive/count debt, no recent-scope full-completion stamp, all
  ingestion/manual/replay entry points and unchanged reference IDs.
- Scheduling: safe-point preemption, starvation prevention, lease/crash recovery,
  one policy authority, disabled switches, no-backend behavior, coalescing,
  late receipts, start-day midnight/DST accounting, no budget lending, slow pages
  and visible news gaps. Pending weekly rule: focus never demotes; only reliable
  nonfocus inactivity qualifies; any addition restores base and folded retrieval.
- Health: success of one class/article cannot refresh another, no-change success,
  incomplete pairs, partial content, source faults, policy exclusions, disabled
  windows, budget starvation and every warning/critical boundary; preserve old
  v1/v2 receipt hashes/eligibility and separate publication/density health.
- Settings: all 18 backend fields and local settings/state dispositions, numeric
  news interval/off-state preservation, Auto without explicit replacement refuses
  migration, old duration-zero needs a finite automatic cap, stale export revision,
  partial handshake, startup alarm recreation and preserved recovery/outbox data.
- Features: extraction after committed save, rollback, receipt replay, edited
  content, likes changed without dirty enqueue followed by batch rescoring,
  explicit rule/association batch, exact aggregate replacement, unknown
  sentiment and retrospective computation without point-in-time leakage.
- Readers/UI: period timeline and update labels, focus versus monitoring reason,
  excluded versus missing coverage, bounded agent/MCP envelopes with >=256-character
  default reserve, paged long timelines, typed oversized failures, no-change
  snapshot stability, semantic change rejection, budget/deferred states,
  migration preview and disabled/unknown native mode.

Required mutations include: close on any Closed row; close on a partial list;
reopen an old period by ticker; treat weight change as a trim; stop on a known
root; use an invalid index; bind an ambiguous DOM row; delay forwarding until
parse; clear debt on equal count; treat scoped coverage as complete; let a stale
receipt clear work; skip dirty enqueue after save; double count replay; and
admit archived full-history writes through body/manual paths. Each must fail a
focused test before candidate acceptance.

Also mutate independent health anchors into one shared clock; charge a midnight
attempt to both days; silently map Auto to 15; append events for unchanged lists;
embed an unbounded timeline; and clear disabled intent at migration. Their focused
tests must fail. External-transport acceptance remains that later adapter's gate,
not a claim made from an internal DAL test alone.

Live acceptance uses natural schedules wherever possible. The native pilot
needs a genuine addition, including a folded old-root reply when available;
a synthetic fixture cannot substitute for that last production-source gate.
If no real addition occurs, report the gate pending rather than generate one
or perform unapproved scans. Report partial outcomes and first-sample source
time/structure mismatches explicitly. Full-suite scope follows the blast radius
of each code stage, not this documentation-only change.

## Research Follow-up

Design Alpha Picks event studies separately: entry/addition/trim/exit and 1/5/20/60-session relative returns.
Require point-in-time data admission and deterministic analysis tools before a research pipeline/harness uses the results.
Price coverage and adjustment limitations remain in the evidence report; no study implementation belongs in this acquisition design.

## Review Decisions

Review this staged design before requesting implementation plans. In particular:

1. Confirm paired admission, change-event replay and deterministic focus versus
   discussion contracts, including the public read projection.
2. Confirm native-first targeting with honest bounded DOM fallback and the
   recent-only recovery scope already selected by the user.
3. Resolve the pending nonfocus-only weekly inactivity rule; focus keeps stage
   cadence. It is still a detection-delay decision, not omission of new replies.
4. Treat cadence tables and the 240-minute stress budget as rollout proposals,
   recalculated from classified inventory and measured pilot costs.

Cleanup, old news repair previews and the 269-body campaign remain paused.
Nothing here changes production settings or authorizes data deletion, backfill,
feature extraction, inference, new browser permissions or deployment.
