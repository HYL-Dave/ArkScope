# ArkScope Project Priorities

> Portfolio case identifiers are fictional. Historical counts and operational timestamps are unchanged. Do not use example identifiers to select live records.

Current sequence updated December 4, 2026. This is the work queue,
not a deployment receipt or a chronological journal. ArkScope is a local-first financial research
workbench. A completed test, a merged change and live provider acceptance are
different claims.

## Product Direction (Tentative, 2026-10-01)

ArkScope is a research workbench, unattended data pipeline and external MCP
interface. Keep the useful in-App AI research capability and its selectable-model
engine; prioritize its correctness and data access, not unrelated expansion.
Do not build a token-monitoring product or an in-App research notebook. External
clients can keep research notes through MCP more flexibly; this does not authorize
deleting research history or required cost/admission/audit records.

External interaction means ad hoc conversation: ask for research, schedule it,
change or cancel the task, use ArkScope data, receive results and request changes
to App workflows such as unattended operation. A webhook delivering predefined
alerts alone does not meet this requirement. Prefer ChatGPT first; evaluate
Hermes/OpenClaw as replaceable adapters for Discord conversation, scheduling and
other models. Build a new in-App interaction layer only if those routes prove
insufficient. They are different research environments, not equivalent models.

## Current Sequence

The combined D/SA work was accepted in the isolated App and merged into local
master. The two post-merge fixes (no ambient model credentials and SEC citation
compatibility) are in `d3197e2f`; trace export, the cards' missing-login response,
and the unused live client helper were addressed in `4679a4ec`.

Daily SA capture resumed on v14. Production review identity was **not** bound;
capture recovery is not acceptance of production review, translation, or
summarization. Do not restore the v12 backup over new captures. Before proposing
a separate binding window, address [EIR-012](ENGINEERING_ISSUE_REGISTER.md#eir-012---python-worker-exited-during-the-synthetic-full-batch-probe)
and [EIR-019](ENGINEERING_ISSUE_REGISTER.md#eir-019---uncertain-image-publication-disables-the-shared-review-service).
See the [operator guide](../../SA_COLLECTION_GUIDE.zh-Hant.md#正式審查身分) for what a binding may authorize.
Offline work on incremental capture and scheduling can proceed independently;
do not enable focus-driven scheduling or change daily settings as part of it.

**Collection and operator controls.** Restoring enabled alarms on background
startup and selecting an earlier market-news interval are on `master`. Both
sources have since saved on schedule; the selected gap was repaired. The
reader now shows saved translation and summary effort in source; seeing it in
an installed App requires a frontend rebuild and restart. An App alarm for
missing captures and a simpler extension popup are still outstanding.

| Outstanding work | What counts as done |
| --- | --- |
| Alert on silent collection | Show which enabled source missed three scheduled intervals without a successful save. Do not count deliberate pauses or disabled schedules. A browser ping is not a save. |
| Simplify the extension popup | Keep collector ownership, sync status and repair/resume accessible. Put article-link decisions in the App; verify it can perform each action with the right authority before removing the extension controls. |
| Verify research tools against their actual data | Recheck the 28 historically failing financial scopes on current code; distinguish incomplete loads, parser failures and unsupported views. Verify stored statements, articles and comments through the tools with the right dates, units and sources. A provider error must not look like zero results or silently trigger a paid fallback. Remove the two unavailable valuation and ranking tools rather than advertising them as research capabilities. |
| Reader and review | Keep the production identity gates above. Verify resume and manual main-article selection during an appropriate batch, without paying to repeat accepted cases. Track the [intermittent CLI exit assertion](ENGINEERING_ISSUE_REGISTER.md#eir-022---reader-test-sometimes-finishes-before-the-cli-exit-is-observed) separately from live failures. |
| Discussion discovery | Finish the [comment trial](../maintenance/SA_LIST_COMMENT_TRIAL.md) measurements. The next two deliverables are distinct: count, observation time and 24-hour change for news and articles; and newly discussed symbols outside current holdings, with distinct member counts and links to the threads. A comment count is not a member count. |

**Repository upkeep can run in parallel.** The [Firefox guide](../../extensions/sa_alpha_picks/FIREFOX.md)
documents how to install and rebuild from the shared sources after cloning.
Retire finished plans in `docs/superpowers/` and elsewhere only
after moving any outstanding acceptance conditions and checking inbound links.
For `src/`, check CLI, native-host, scheduled and dynamically registered entry
points as well as imports before moving a module or declaring it unused.

**Approved retirement sequence (scope, not completion):**

| Batch | Remove | Protect |
| --- | --- | --- |
| A | Two tools that only returned unavailable, their unused source settings, an empty package and an unused helper; move the offline census oracle beside its runner. | The working financial reader and explicit-input peer calculations. |
| B | Scheduled/background lifecycle scanning, SEC evidence collection (including fallback), manual evidence uploads and investigation installation tools. | Operator-initiated market checks, approval, stopping/restoring tracking and execution of human-authorized actions. Keep old SEC cases as read-only history, without pending work or future recheck dates. |
| C | The dedicated model-driven web investigator and its dispatch endpoints. | Stored evidence and ordinary research. An unapplied automatic approval can be cancelled, but requires a new market check and an explicit human confirmation to change tracking. Unsupported or conflicting market evidence remains unresolved. |
| D | AI declarations outside the subscription allowlists, including the Form 4 insider-trades tool. Do not merge its abandoned repair. | App callers, evidence packets and stored results. Show the exact tool names to the operator before merging. |
| E | The built-in SEC acquisition/reading surface, schedules and maintenance commands (option B). | Old conversations still open and replay. Do not display or reopen structured SEC citations; do not erase saved records or captures. |

Each candidate builds on the previous tree. Do not delete or migrate existing
data as part of code retirement. Move other source directories only afterward.

**Planned research views (not delivered by tool registration):**

- **Option chains:** defer this work until the operator has an additional
  market-data subscription. An IBKR adapter or an AI subscription is not the
  missing feed. No purchase or live entitlement test is part of this cleanup.
- **Earnings reactions:** start from analysis of the reported results, such as
  earnings commentary on Seeking Alpha when available. Keep the source, date
  and reporting period with each interpretation. Separate what the company
  reported from how a source interpreted it. A price move, if shown, is a
  separate observation, not a substitute for the analysis. Do not build this
  workflow around raw SEC filings or fetch them as a fallback.
- **Portfolio analysis:** combining quantitative methods with research
  intelligence is a direction, not a specification. The questions, inputs and
  metrics are still open; existing portfolio calculations do not define them.

These product goals remain open regardless of whether unverified AI entry
points are withdrawn. This note does not authorize merging the tool removals.

**After correctness:** comparable financials across sources; separate reading
and judgment model/effort choices; portable, versioned personal preferences;
then a recoverable service usable without the desktop via a LAN browser or a
read-only MCP client. Do not require IB Gateway to share the service machine.
Keep original research evidence until the research repairs are accepted.

## Historical Sequence (November 13)

**Immediate closeout order, user ruling November 13.** Remove redundant local
branch names and confirmed obsolete execution plans first, preserving unique
work, dirty worktrees and private evidence. No interim branch push: the user
will push after the accepted work is merged. Treat SA readiness and its required
Fable 5.2 support as one delivery goal, with separately reviewable code changes:

1. Complete shared SDK/runtime adaptation D on its isolated source, including
   current Anthropic construction and Research history protection. The installed
   package upgrade alone is not App acceptance; Fable 5.2 channel tests are still
   pending. Keep Fable 5.1 usable until the replacement's required channels pass.
2. Fix SA image-publication failure isolation (EIR-019), then integrate and verify
   SA/Fable 5.2 adapter changes E. Preserve EIR-012's pre-deployment condition and
   the known image-acquisition limitation EIR-015; no green run closes them alone.
3. Validate the combined source on the target SDK environment, then perform the
   separately authorized model/channel checks, real-copy conversion rehearsal
   and App acceptance. Review and merge before the user's manual push, not before
   those gates. No production DB or deployment authority follows from this order.

SA A/B/C are committed through `f803637c`; this is a reviewed candidate, not a
deployed or fully accepted release. Cross-provider continuation and oversized
input summarization remain backlog; automatic long-context compaction defaults
on with a configurable threshold are requirements, not already implemented
settings. Preserve explicitly saved user choices and capability failures.

**Two parallel lanes, independently reviewed and delivered.** On October 18 the
user selected LLM-assisted Article Link Review alongside native incremental
capture/scheduling, not completion of one before starting the other. Share
schema-version allocation, capture-store owners and read/write contracts; keep
feature worktrees, acceptance and deployment batches separate. Stagger full
regression runs. Focus-driven scheduling cannot activate until the association
correction/suppression/override path is ready. No settings change, live probe or
deployment is authorized merely by this priority decision.

**Lane A: deliver the original LLM-assisted Article Link Review.** The user
reaffirmed that routine article matching must not require reading and confirming
every candidate manually. The
[revised classification design](../superpowers/specs/2026-09-27-sa-article-workbench-and-classification-design.md)
passed Opus review at `f6b0e478`; Opus also approved the October 19
background/membership refinements and aligned plan at `53d193b0`, subject to
the structural SQL guard and attribution amendments now recorded. The user
authorized offline implementation after Recap deployment, not model/image calls
or production changes. The
[implementation plan](../superpowers/plans/2026-10-19-sa-article-link-review.md)
has mandatory Opus checkpoints after Tasks 5-6, 9-13 and 14-15. Recap
`76c3b9e3` was merged into master and its maintenance window ended on October 19
at 00:36 UTC; all five articles later obtained usable natural recent scans,
with the noon cutoff observed. Opus has closed Recap acceptance and waived the
raw extension selection/outbox supplement; preserve its evidence and backups.
LLM Tasks1-6 passed Opus review and are committed locally as `b1692659` in the
isolated worktree from that merged base. Final27-file verification:1148passed.
Offline Tasks7-13 and the EXIF/ICC follow-up are locally complete through
`25acf983`, with per-task commits and final integration corrections. The final
45-file union passed2654 tests. Opus accepted that checkpoint and authorized
offline Tasks14-15 after the specified legacy-test, Settings and runtime-control
corrections.
Opus accepted the Tasks14-15 code and later accepted the corrected v13
upgrade/empty-table downgrade blocks on a private copy at `15267c64`. That check
did not certify subsequent changes. The October22 Tasks19-21 review required
process-identity recovery, stable read snapshots, strict replay/actor guards,
overlap-safe partial groups and the user's revised token-budget workflow. Those
corrections were integrated. The [current sequence](#current-sequence) distinguishes
capture acceptance from the remaining review prerequisites.

Batch quotas are user-entered input/output token allowances, not automatically
inflated worst-case totals. Each next call reserves the effective model/harness
bound. Insufficient quota pauses without failing untouched units; append-only
same-batch additions resume progress, while explicit End finalizes complete
conflict groups only. Actual/unknown usage and reservations remain distinct.
Dollar amounts are dated estimates, not an API spending cap. Claude's internal
run budget gives only an approximate whole-run token bound; runtime gates stay
closed pending separately authorized live qualification, not a fabricated hard
aggregate-token promise. No account route has been removed from release scope.

Tasks22-24 are implemented offline, including fresh-generation reuse, independent
promotion expiry, checkpoint/restore and scripted end-to-end contracts. The final
frozen integration gate is still pending; this is not first-release acceptance.
The new threaded image-publication boundary preserves the isolated worker,
deadline, process cleanup and authenticated root checks. Synthetic workflows
exercise all four adapters; Claude's explicitly prepared-only fake path does
not admit its normal runtime. All four real image/schema probes need separate
authorization. After Task24, Opus owns account/model inventory and the proposed
four-model quality comparison; no account read, price lookup, image fetch or
model call is authorized here.

The user chose to finish Tasks16-24 before any merge. Rebase to then-current
master and run full backend/frontend A/B at the final checkpoint, retaining
baseline failures and every new failure for arbitration. Then obtain Opus's
final-DDL private-copy rehearsal and user approval of the deployment/binding
window. Old code cannot write v13 after a code-only revert.
For the current image handling limits, see [Images and Isolation](SA_APP_COMPOSITION_E2_20261115.md#images-and-isolation).

v13 is reserved/rechecked but remains offline-only, not deployed. Read each
article's complete retained text and images separately, cache a source-bound
dossier, then compare dossiers and original citations for event/relationship
selection. The 20-image ceiling is per article, not per candidate group.
User-started batches automatically apply eligible results; opted-in system-link
corrections are included, while user links/rejections/overrides stay protected.
A manual editor or suggestion list with mandatory per-row approval is not
completion. Subscription and API-key transports are both first-release scope;
each offered adapter/auth route needs actual pixel/structured-output acceptance,
not fallback to another account. Approved public-image hosts are exactly
`static.seekingalpha.com`, `media.gettyimages.com` and
`lh7-rt.googleusercontent.com`, never their wildcard families. No cookies,
tokens, signed URLs or authenticated image acquisition; validate every redirect
and connection address. All four account routes remain first-release scope:
OpenAI API key, ChatGPT subscription, Anthropic API key and Claude subscription.

Separate collection backlog, reported by Opus on October19: large individual-stock
threads9500131/9500132/9500129/9500127/9500125 repeatedly consume the600-second
repair limit with approximately zero net-new comments;9500146 is repaired hourly.
Investigate in the incremental-collection lane, not this LLM/Recap change. No
settings, repair triggers or data changes are authorized by recording this item.

Keep all research relationships queryable in three first-release HTTP/tool/MCP/
App sections: stock analysis (thesis/substantive updates/events), recent background
analysis (recap/review/sector/market with dates, reasons, key points and original
text/image evidence), and incidental mentions (searchable/expandable, default
collapsed, outside primary lists). Stock/background are peer expanded areas,
with no fixed value ordering, always-last or gray background rule. Article type
is independent of relationship; a Recap can support a substantive stock update.
The owner autoapplies eligible background/incidental relations to a separate
table, with protected human corrections and source-version suppression. They
NEVER grant holding/recovery membership, body/comment acquisition, Recap stock
association/writer authority, focus, holding events or pending event counts.
Tickerless portfolio/market relevance stays queryable without fake all-holdings
links. Existing holding CHECKs remain: DB `auto` plus mandatory model sidecar is
public `llm`, and every legacy auto writer must respect that ownership. Preserve
final UTF-8 <=8,000-byte pages; scope the known reducer character-count fix to
shared retained-read contracts. Opus inspected indirect installed Pillow 11.3.0;
the user authorizes pinning that exact version without download, with real local
decode tests. Task 15 uses a whole-src SQL inventory gate: each link mutation
must be owner-controlled or correctly sidecar-guarded. New unguarded modules
and removed/uncorrelated guards must fail mutations. No runtime trigger/lease
is claimed; legacy-writer behavioral tests and joint deployment remain required.

Pilot on a disposable copy, with Opus auditing every write. Event- or
focus-changing writes require zero observed errors; background/incidental errors
need enumerated sealed exceptions and cannot influence events/focus, membership
or acquisition. After user approval,
production applies the same sealed, audited results with no new model call or
image request. Relevant drift defers affected units. LLM fingerprints exclude
comment/observation churn; deterministic maintenance must consume and fence the
new suppression/background adjudication/model-ownership/focus state as authority,
never background membership. Private assets/results use
`data/article-review/<profile-id>/` by default with an explicit environment
override, reference-aware retention and database-plus-assets backup/restore,
including background/incidental/non-stock targets and human suppression evidence.
Git ignore does not itself provide privacy or backup coverage. A live pilot
needs separate authorization.

**Lane B: native incremental capture and backend scheduling.** Continue its own
design/plan reviews and Firefox feasibility gate without waiting for Lane A.
This lane owns native IDs/content binding, bounded capture, collector budgets
and Settings/popup cadence migration. It does not add model calls to collectors.
Scheduler design/tests can proceed concurrently; only focus-dependent
activation waits for accepted correction controls and read contracts.

**Accepted correction: portfolio-article comments.** The
[small design](../superpowers/specs/2026-10-18-sa-portfolio-comment-eligibility-design.md)
and [deployment procedure](../maintenance/SA_PORTFOLIO_COMMENT_DEPLOYMENT.md)
retain the contract for deployed `76c3b9e3`; the obsolete execution plan is
removed. Portfolio-level AP
articles must not need an artificial holding link to qualify for comments.
The user settled both scope questions: unlinked `recap`, `commentary` and
`webinar` articles qualify only on publication days 0-30 in New York, for first
scans and refreshes alike. Day 31 stops this class's work without historical
refill or a perpetual recent backlog; retained comments are not deleted.
Preserve archive, configured age, ownership and budget guards. Every scan uses
the separate rolling 30-day comment-event window; partial evidence stays partial.
First-success reservation uses actual stored-comment counts and usable fetched
evidence, not the default `repaired` state or mere policy presence. Never-attempted
articles precede failed attempts; retries rotate by oldest attempt time. The
no-scan-evidence label is only a reporting category. Reported examples
are 9500147/9500145/9500144, with 9500144 dated October 2. Complete its first
successful bounded scan by October 30, before earliest comments leave the window
around November 1. A delayed review/deployment or
failed scan is reported, not concealed by changing the cutoff or unarchiving.
This correction does not wait for LLM inference or native-ID rollout.
Opus reviewed runtime `584892bf`; follow-up candidate `76c3b9e3` adds direct-DAL
day-31 expiry coverage for both save paths and a deployment draft, with no runtime
changes. The requested guard-removal mutation fails both expired cases, and the
27-file affected regression has 1,157 passes. The reviewed package was deployed
as `76c3b9e3` on October 19 at 00:31 UTC; loaded extension hashes and immediate
health/settings checks passed by 00:36 UTC. The user accepted 9500141's pre-noon
eligibility; no rule changed. Opus subsequently confirmed usable natural scans
for all five articles and closed acceptance: the first three were captured in
run 36501 and the remaining two in run 36510. The 9500144 deadline is satisfied;
9500141 stopped admission at expiry while retaining its 61 comments. The
reservation remains fair across eligible articles, not hard-coded to 9500144. This
class-specific admission limit changes neither Current scope nor the user's
`comment_max_article_age_days=0`; a later accepted holding link uses stock rules.

Broader cross-article/recent-comment synthesis follows this delivery; the
three-section stored research readers are already first-release scope.
Recap/Review and cross-company commentary remain valuable context with their
own recent discussions; they need not become a company's entry, exit or focus.
The completed eligibility correction is independent; background links do not
escape its portfolio_article/recent-only day-31 cutoff. No unarchiving,
cadence change, model call or image download is authorized by the design.
Reuse existing model/auth/runtime systems and add verified image transport
rather than treating a URL as read pixels.

**Holding-period Stage 1 is deployed and accepted.** Windows A/B deployed
`0d7abbc3a9cdd83ef1ac6fee37d7ea5b325d0e44` and schema v12. The approved
Window B batch applied nine role corrections, 62 new links and 140 evidence
updates, then enabled deterministic incremental maintenance. On October 18 the
user corrected QXAB 117 through the popup: user link 223 is update/trim and
supersedes 117; QXAB remains Current. Read-only follow-up verified the correction
and the next natural pair updated the pending count from 49 to 48.
The completed operator runbook is retired. Historical receipts and private cold
backups are unchanged; they are not instructions for a new deployment. Stage 1
completion does not complete LLM review or the full incremental/scheduling redesign.

Natural unchanged pairs have succeeded without creating duplicate events or
links. The first real eligible new-article automatic insertion remains a
passive acceptance sample, not a blocker requiring the operator to stay at the
computer or a reason to postpone the next design. Do not force a scan for it.
The deployed link owner handles only deterministic strong evidence; model
review must not be claimed already implemented by that path.

The [holding-period staged design](../superpowers/specs/2026-10-14-sa-holding-period-acquisition-design.md)
retains paired admission, positive Closed evidence, source-qualified identities
and no full exit from mere Current disappearance. Weight/row validation is an
empirical admission gate, not proof that no tiny holding was omitted.
Known body-only wrong focuses remain QXAG/9500128, QXAL/9500106 and QXAU/9500113;
QXAH/QXAN lack entry analysis. Correctable update relationships and a manual
focus override remain prerequisites before Stage 3 uses focus for scheduling.
The LLM review design covers opted-in system-link corrections and human
protection, but those controls are not yet deployed.

Opus measured about 4.2s extra collector occupancy per link-maintenance plan,
versus other writers' 5s timeout; the capture writer itself is short. This is
a known scaling margin, not authorization to redesign locks in this batch.
Keep inference and image acquisition outside both collector and writer locks.

Separate research focus from active discussion venues. Archive recovery remains
Current-period focus plus recent-active same-period articles, recent 30 days
and future comments only; unknown activity gets a bounded check, not a full
historical refill. Current focus remains at stage cadence in the proposed
scheduler; the possible seven-day delay for 30-day-inactive nonfocus articles
is still awaiting user agreement. Detected new replies require content retrieval
even when the root is already known.

The user-selected `comment_max_article_age_days=0` remains the live baseline.
The 283 comment-archive restrictions are independent; bodies remain retained.
Do not restore the 60-day default, unarchive or delete anything from this design
approval. Preserve the
[1b maintenance runbook](../maintenance/SA_COMMENT_TIME_1B_DEPLOYMENT.md),
one-time tools/tests and private cold evidence. Cleanup remains paused.

Source-time acceptance continues passively. The
[October 12 audit](../maintenance/SA_TIMEZONE_AUDIT_20261012.md) and
[relative-day correction](../maintenance/SA_NEWS_RELATIVE_DAY_20261013.md)
remain the evidence for news parsing: Today/Yesterday use the browser calendar,
the clock uses Eastern time. Deployment is not full midnight/DST acceptance.
Continue natural comment time-source and converted-versus-observed comparisons;
do not force scans for samples. News historical repair previews and the 269-body
campaign remain paused. The read-only Time Quality surface remains a later
follow-up after source contracts and historical repair decisions, not part of
this scheduling batch. The [1b implementation evidence](../maintenance/SA_COMMENT_TIME_1B_IMPLEMENTATION_20261013.md)
and [review follow-up](../maintenance/SA_COMMENT_TIME_1B_REVIEW_FOLLOWUP_20261014.md)
remain available for the approved maintenance history.

Native-ID cross-day verification is complete for 9500129/9500126 (1,120/129 IDs,
no additions/disappearances, stable relation fingerprints); edit stability and
complete legacy/native binding are still unverified. The operator selected
passive JSON built on a DOM fallback, in two reviewed stages. The separate
`40a240bc` proposal needs its pending staging/count-ledger amendments plus the
new timezone contract; remove publication-time count credit. It is not deployed.
Natural three-stage timing acceptance remains separate (two large threads,
three attempts each); its current quota is not re-audited in this design batch.
IBKR's budget-deferral fix is deployed; two natural 183/183 runs passed and
that acceptance is closed. Do not force scans to fill the timing quota.

Near-term lanes: LLM review and native-incremental/scheduling advance in
parallel, with the bounded Recap eligibility correction reviewed independently.
Within the acquisition lane, native feasibility/bounded capture precede the
dependent scheduler rollout, local feature automation, scoped recovery and
retention. Recent-context research extends the review foundation separately.
Each stage needs separate review and an implementation plan. Periods use paired
admission, date-sourced bootstrap and change events, not full snapshots every
two hours; focus is a deterministic projection. Native feasibility first tests
the actual Firefox collector after separate approval, using existing Chrome evidence for fixtures
only. No new manual Chrome session is requested. Research event studies are
separate dataset-admission work, not a claim that existing event dates and IBKR
bars already support valid backtests.
News Auto is a separate follow-up after Stage 3, not a prerequisite for comment
features or scoped recovery. The existing profile used timezone-contaminated
news times; keep the user's fixed 15-minute mode. Its replacement requires at
least four weeks of reliable time and acquisition coverage, bounded 5-60-minute
adaptation and visible training evidence. Discovery frontiers and gap recovery,
not Auto, handle missing news. The 484-row October 13-14 comparison is a partial
two-day sample of combined clock-hour counts, not an hourly rate/training set.
The existing harness/test-stability queue remains separate. Reliability closeout
remains valid; preserve the accepted ownership/recovery protections.

SA collector **reliability is accepted**, efficiency is not. The `b7bd7540`
through `0676423f` recovery/repair line is closed on
[full-day receipts](../maintenance/SA_REPAIR_RELIABILITY_CLOSEOUT_20261011.md):
October 10 routine jobs 117/117 succeeded, all attempts released ownership,
zero recovery-required incidents. Occupancy fell only 5.86%, to 10.27h from
10.91h; repeated full scans are not an accepted efficient acquisition strategy.
Do not keep tuning best-count backoff. October 11 remains a full-day baseline
to record, not a reason to postpone reliability closeout.

The structural slice of the
[daily incremental / low-frequency deep-scan design](../superpowers/specs/2026-10-11-sa-comment-incremental-design.md)
is deployed; the current capture-store version is v12. The
[two-article pilot](../maintenance/SA_COMMENT_STRUCTURE_PILOT_20261011.md)
preserves retained IDs and separates DOM roots from inferred addressees:
9500126 completed at 129/129; 9500129 timed out at 1,096/1,120, so full pilot
acceptance is not met. Opus accepted the rollout: the first natural partial
9500129 scan retained all 1,020 existing comments, verified 995 DOM memberships,
correctly linked the August 25 reply to its August 24 root, and did not mark
completion or unseen rows. The collector released and routine work remains
normal. No full backfill or incremental capture is enabled. A passive check found no
reply count on the two remaining expansion buttons. The separately authorized
one-click response observation found `parentId`, 13 objects, an article-sized
total of 1,120 and a null next link, not a verified per-thread change counter.
Selective expansion by per-thread count is not yet supported. The subsequent
passive `comment_maps` samples matched displayed counts (1,120 and 129), and
the cross-day checks are now complete as noted above. New installed JSON
permissions and capture still require the separate reviewed design/rollout.
The proposed bounded incremental path must not claim a terminal structural
rebuild; terminal completion rules for full-history evidence remain unchanged.
The proposed backfill shares a daily deep-scan budget;
a timed-out article must stay pending rather than restart every 15 minutes.
Other follow-up batches remain separate from the holding-period design:

1. [Dispatch/page-entry/return timing](../maintenance/SA_COMMENT_DISPATCH_TIMING_20261011.md)
   is deployed; collect the natural-schedule sample without traversal changes.
2. Market-news A/B and the later timezone corrections are deployed.
   Historical repairs remain paused previews, not writes.
3. Official ChatGPT authorization into the Codex harness, offline implementation
   first; attended live acceptance requires separate operator agreement.
4. Isolated flaky-test fixes: screenshots, mounted-gap timer ordering, frontend
   scan timeouts, and narrowly admitted offline provider CLI fixtures.

Cleanup remains explicitly paused, including one-time 1b tools, tests, deployment
documents, cold backups and private evidence/receipts. Layer 2
and IBKR Slice B do not resume merely because reliability is closed; retain the
revised priority until this higher-priority SA work is handled.

The Claude SDK candidate catalog and Haiku admission correction are deployed at
`0ad42ab3`. [Restart and initialize-only acceptance](../maintenance/SUBSCRIPTION_CANDIDATES_ROLLOUT_20261011.md)
passed: four candidates cached, Haiku selectable with unverified access, API-key
discovery still required. SDK candidates are not verified entitlements. Official ChatGPT model discovery,
remaining allowance and Codex harness migration are distinct acceptance items;
preserve legacy credentials and both harnesses until their consumers are verified.
The model allowlist is a separately approved picker-only preference, not an
execution-policy change. No automatic login, inference or token migration.

IBKR news `d53019f5` acceptance is closed per independent review: eleven successful
rounds, no current ticker errors, and October 6 price collection also succeeded.
Observe lock collisions only when they occur naturally.

Each batch uses an isolated branch and independent review before merge. The
operator pushes. Production database changes need explicit approval; do not
restart the App, reload the extension or interrupt collection without agreement.

| Order | Work | Acceptance / Boundary |
| --- | --- | --- |
| 1A (parallel) | Original LLM-assisted Article Link Review | Opus accepted Tasks1-13. Requested prerequisites and offline Tasks14-15 are locally complete through runtime `54431bea`; final full A/B has no new failure IDs. Stop for Opus review before Task16. Claude total-output enforcement and all four live admission probes remain open. No merge before Tasks14-15 acceptance and reviewed v13 deployment/downgrade, including the authorized real-copy proof. Remaining delivery: batch execution, public three-section readers/UI, copy-first audit/network-free promotion and retention/backup closure. Protected stock/background ownership and contextual acquisition boundaries have offline coverage, not live acceptance. No live model/image calls or production review writes authorized. |
| 1B (parallel) | SA native incremental capture and scheduling | Independent review/delivery, not blocked on all of 1A. Coordinate schema/owner/contracts. Focus correction gates focus-driven scheduling only. Continue new-link sample passively; no unarchiving/settings changes now; age zero remains the baseline. |
| 1C (small correction) | Unlinked portfolio-article comments | Reviewed76c3b9e3 deployed October19; Opus closed natural acceptance: all five articles received usable recent scans and9500144 met its first-scan deadline. 9500141 stopped admission at the New York cutoff with comments retained. No portfolio history promotion; individual-stock repair backlog is separate. Preserve maintenance evidence/backups. Recap/commentary/webinar eligibility remains publication days0-30, not a global deletion rule. No forced scan or schedule change. |
| 2 | Passive source-time acceptance and later historical previews | 1a/1b are deployed; continue natural midnight/DST and comment-time checks. Keep old news repair and the 269-body campaign paused. No production correction or cleanup without a new approved preview and maintenance window. |
| 3 | Financial failed scopes, including BAC | Cover all 28 observed failures below, not just BAC. Use real DOM/header fixtures, strict source/period validation and regression comparisons. Distinguish retryable load failures, parser quarantine and genuinely inapplicable views. Prove authorized retries survive a drained first-fill queue without re-enabling disabled schedules. One failed scope must not halt unrelated scopes. |
| 4 | AI research tools and retained-data access | Reproduce the reported tool failures and verify newly collected SA company data, financials, article bodies and comments through actual research tool calls. Tool registration alone is not acceptance. Preserve source, units, period, freshness and partial-result semantics. |
| 5 | SEC research / legacy lifecycle retirement | First retain independent Massive reference, Massive ticker events, EODHD and Nasdaq checks. Prove source-qualified rename/delisting behavior and permanent ARCH/LTHM/TA exclusions before removing old callers, tools, routes and schedules. Keep symbol_catalog and effective membership outcomes; no unapproved database deletion. |
| 6 | Settings / profile DB authority | Make config/.env unnecessary. Inventory provider/App key and configuration readers and precedence; migrate safely to Settings-managed profile DB authority, including removal of unused DISCORD_* entries. Prove App and collection work with no config/.env. Do not delete credentials first or conflate OS/process environment with App configuration. |
| 7 | Persistent local service | Keep data and authorized jobs available without the GUI; verify ownership, start/stop/recovery and collection continuity. A durable remote unattended interface depends on this service. |
| 8 | External MCP, local then remote | One ArkScope-owned capability contract, initially read-only. Complete the separate security design and synthetic feasibility checks below before exposing real data or write actions. |
| 9 | Data retention | Apply measured, source-aware retention with citation/history/removal-intent preservation, approved previews and backups. This includes the still-pending, narrowly scoped Spark cleanup below. |

Documentation cleanup is paused, not an implied follow-up after acceptance.
Do not delete old plans, one-time tools/tests, worktrees, backups or historical
evidence while recovery and retention decisions are pending.
The user allows later content-based assessment of noise/obsolete material, not
a blanket purge now. Inventory ownership and retained value before proposing
cleanup; leave the three `data_sources/*.md` git-crypt worktree changes unstaged.

The collector read-snapshot correction is merged at `6bffaee8`. Operation-level
historical failures are not the same as enforced financial-scope backoff, global
restrictions or capability pauses. Do not clear production ledgers merely to
make a status display look healthy. Durable rollback-journal concurrency coverage
remains a lower-priority test follow-up.

All six BAC/QQQ/SPY cash-flow scopes have live stored-tool readback. The October 3
large-thread timeout observations led to background repair and the subsequently
accepted reliability fixes, not complete-history acceptance for all articles.
Five large threads still have history debt. Original LLM-assisted review and
native incremental/deep efficiency proceed in parallel; scheduling's focus
dependency is narrower than waiting for all LLM work. Layer 2/3 and SEC/legacy
retirement retain their separate scopes; they do not gate either design lane.
Newest sorting groups newer replies under older roots; an already-stored parent
is not a safe completion boundary. A bounded root-window promise must remain
separate from all recently posted replies and complete historical coverage.

### Financial Failure Scope

Read-only observation on October 1, 2026 at 14:59 UTC: 1,070 stored financial
scopes across 183 tickers, last capture September 30 at 18:22 UTC, with 28
financial failure keys across 11 tickers. The first sweep ended; this is not
1,098 successful scopes. No collector-wide or financial capability pause was set.

| Failure | Scopes | Targets / Views |
| --- | --- | --- |
| `view_unsupported` | 20 | Six companies: annual income, balance and cash flow; one further company: annual balance and cash flow only. |
| Layout unrecognized | 2 | One bank's annual and quarterly cash flow. Use bank-page fixtures; do not relax generic-company checks. |
| Layout unrecognized, applicability review | 4 | Two funds' annual and quarterly cash flow. Establish instrument type and source support before classifying as not applicable; no blanket success for missing fund data. |
| DOM not ready | 2 | Two annual income views. Diagnose loading and recoverable retry behavior. |

For the seven `view_unsupported` companies, inspect actual Annual controls,
units and column headers alongside their successful quarterly views. The
calendar-year uniqueness check in `src/sa/company_data.py` is a candidate cause;
52/53-week or fiscal-transition explanations are hypotheses until real headers
confirm them. A screenshot of an affected annual view with headers/units, then bank cash flow
with headers/units/row labels, is useful; do not include cookies or credentials.

An elapsed `retry_after` is not a queued retry. The extension removes attempted
one-shot scopes; parser failures also set `review_required`, and scheduling can
be disabled. Inspect those states, prove bounded retry of transient failures,
and define reviewed re-admission after parser repair. Do not silently bypass
quarantine, clear production failures or enable a schedule in this document batch.

## External Access Direction

Use one ArkScope MCP capability surface for local Codex app/CLI and Claude
Desktop/Code, then remote clients. Client-specific transports must not fork the
domain logic. Initially expose selected read-only research tools, not shell,
arbitrary filesystem, settings or credential access. Later mutation tools need
separate authorization and explicit confirmation, including narrowly scoped
standing authorization for any unattended writes. Audit calls, redact secrets
and treat articles/comments/tool results as untrusted content, not instructions.

Keep the full App, provider credentials, authenticated browser sessions and
privileged access local. Not hosting the stack in a dots cloud computer is a
security choice, not a claim that installing Firefox or IB Gateway is impossible.
Consider dots only as a future client after its exact access is verified. An
outbound tunnel avoids public inbound service exposure; it does not eliminate
remote tool access or keep returned research data away from the cloud provider.
Tunnel credentials and callback signing secrets still require protected storage.

Official/project documentation checked October 1, 2026; these are candidate
capabilities, **not ArkScope integration or account acceptance**:

| Route | Grounding / Remaining Gate |
| --- | --- |
| ChatGPT first | [Secure MCP Tunnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels) provides outbound access to private MCP servers. Platform tunnel roles and ChatGPT workspace access are separate; an existing API key alone is not proof of access. Test the operator's actual account. |
| Conversational scheduling | [Scheduled tasks](https://learn.chatgpt.com/docs/automations) documents connected tools/plugins and conversational task changes. Test the custom ArkScope tool, unattended execution and return destination, not just a manual tool call. |
| Data-arrival events, after read tools | [MCP Events](https://developers.openai.com/plugins/build/mcp-events) documents MCP 2.0 subscriptions with verified webhook callbacks and persistent subscriptions. This is not ordinary streaming or a free consequence of a tunnel; test protocol/client compatibility, signatures, retries, deduplication and unsubscribe/revocation. |
| Hermes / OpenClaw | The projects document [Hermes MCP](https://hermes-agent.nousresearch.com/docs/user-guide/features/mcp/), [Hermes scheduling/delivery](https://hermes-agent.nousresearch.com/docs/user-guide/features/cron/), [OpenClaw MCP](https://docs.openclaw.ai/tools/mcp) and [OpenClaw automations](https://docs.openclaw.ai/automation/cron-jobs). Verify Discord conversation, schedule changes, model selection and result delivery with restricted tools; this is not a security endorsement. |
| Claude web, later | [Claude.ai MCP tunnels](https://claude.com/docs/connectors/mcp-tunnels/overview) are an Enterprise-only research preview by request. Claude.ai and Console/API organizations own separate tunnels; a Console-created tunnel cannot serve Claude web connectors. Personal-plan tunnel access remains deferred; any public HTTPS alternative needs reviewed authentication/authorization, not just a tunnel URL. |
| dots / webcodex references | [dots](https://learn.chatgpt.com/docs/dots) documents supported plugins and cloud/local computers, not acceptance of our custom MCP. Borrow scoped credentials and access boundaries from [webcodex auth](https://github.com/yyjeqhc/webcodex/blob/main/docs/AUTH_MODEL.md) and [security guidance](https://github.com/yyjeqhc/webcodex/blob/main/SECURITY.md), not its broad code/file/command tools. |

After SA reliability, a separately authorized feasibility probe may use one
synthetic read-only MCP tool, without production data/provider keys. Test local
clients, ChatGPT tunnel + manual call + schedule + event lifecycle, and a
Hermes/OpenClaw Discord task end to end. Record unavailable account features
honestly; test dots only if available. The probe does not supersede the durable
service prerequisite or authorize exposing production. Google Drive / Sites
may be result destinations, not substitutes for task creation and control.

## Retained Follow-ups

- IBKR primary-first/end-of-round optional acquisition remains deferred. The
  accepted optional-reserve correction does not implement a two-phase frontier
  or new scheduling policy; design and review those separately. Removing its
  completed execution plan does not remove this obligation.
- [IBKR Gateway admission redesign](../superpowers/specs/2026-10-04-ibkr-news-reliability-design.md#runtime-and-lock-scope):
  operator direction on October 4: finish the already-planned work and its
  acceptance first, then review the lock policy in a separate batch. Prioritize
  immediate quotes and account/portfolio reads over background historical-price
  and news acquisition; review client ownership, pacing and fair admission without
  conflating Gateway locks with database write locks. Keep the current policy in
  the news-reliability slices; this entry does not change schedules or providers.
- Test credential isolation: prevent suite collection and route tests from
  loading the operator's `config/.env` or selecting real provider keys. Use
  synthetic credentials and isolated paths; do not change production credential
  resolution to make tests pass. Suite-wide `.env` isolation is merged at
  `3335f923`; retain its regression coverage while Settings authority remains
  a separate product change.
- Inventory private untracked project files and the previously identified 23 old
  worktrees individually. Preserve unknown/unreadable states and unmerged work;
  do not treat this queue as deletion approval.
- Settings authority combines the old Discord-key cleanup and credential-source
  tasks. Inventory `.env` and environment fallbacks, DB values and auth stores;
  preserve usable credentials through a protected, explicitly approved migration.
  Remove only unused retired keys. Future Discord adapters remain possible.
- Document Intelligence / PDF input is deferred, not declared useless or retired.
  Re-evaluate after MCP: external tools may read PDFs, while attachments to in-App
  research may still help. Current captured/API/URL data and tool reliability come first.
- [Company research workflow](../superpowers/plans/2026-09-21-company-research-workflow.md):
  complete retained-data research, source-qualified derived values, legacy ratio
  tools, holdings and analyst/insider failure semantics, and end-to-end acceptance.
- [Financial source and retirement design](../superpowers/specs/2026-09-27-sa-fd-financial-data-and-sec-retirement-design.md):
  local reads do not acquire paid data; updates select their source explicitly;
  missing SA data must not silently trigger FD spending. Verify units before adding
  conversions, and retain user-adjustable limits in Settings.
- **Rename and delisting decisions (December 3):** retire SEC filing-based detection,
  including fallback. A filing can announce a change without establishing that it
  took effect in the market. Use listing and ticker-event sources; if evidence is missing or
  conflicts, leave the case unresolved rather than guessing or fetching filings.
  Preserve tracking outcomes, symbol history and the independent reference evidence
  (security type, issuer identity and dates) used by financial readers. Retirement
  is not complete just because the routine scheduler selects only listing cases.
- **Reading filings is separate.** Prefer earnings summaries and financial tables
  from Seeking Alpha or other providers. Old conversations still open and replay,
  but the App neither displays nor opens their structured SEC citations. Stored
  records and captures are unchanged. Users can consult original filings outside
  the App. Removing the independent Form 4 tool does not change market-based
  identity decisions.
- [SA mapping and calculation eligibility](../superpowers/specs/2026-10-03-sa-financial-mapping-eligibility-design.md):
  Layers 2/3 design approved after review of b8ab00cc; implement after comment
  reliability. Not a completed product/live calculation-eligibility feature.
  Reuse source tables and common readers, preserve raw provenance, distinguish
  supplementary fund data from absence, and qualify each calculation without
  guessed types, dates or zero provenance. Audit the existing 13 inputs plus common
  debt/equity/shares/capex/FCF candidates using retained samples in the first batch.
  Source-absence infrastructure is deferred until a real loaded-page sample exists;
  no unused table/API/Settings or queue suppression is built in advance.
- [Comment background repair](../superpowers/specs/2026-10-03-sa-comment-background-repair-design.md):
  design approved at `18aec948`; deployed with `f8ee8ca9`, followed by the
  `b7bd7540` through `0676423f` reliability fixes. Reliability acceptance is now
  closed; efficiency is explicitly not accepted. See the October 11 closeout
  and incremental proposal above rather than repeating the old six-cycle gate.
  Reuse durable article state and the shared collector;
  routine count observations hand off large/incomplete work, one article per
  background attempt. No claim of resumable DOM position or preemptible active
  capture. Passive Firefox request investigation is separate from implementation.
- [SA model-assisted review](../superpowers/specs/2026-09-27-sa-article-workbench-and-classification-design.md):
  promoted to the immediate design above; the old deferral behind financial
  mapping is no longer the work order. The task is still unimplemented.
  One batch authorization must support eligible model application, not mandatory
  row-by-row approval. Use complete retained evidence, explicit image coverage,
  Settings-owned routing, protected human decisions and a shared fenced owner.
  No holding history changes, hidden inference or collector-alarm dispatch.
- [Service lifetime, external tools and retention](../superpowers/specs/2026-09-22-retention-service-and-external-tools-design.md):
  keep local data available without requiring the GUI, deliver external read/analysis
  access, then address measured news-search and retention needs. This is not
  permission to purge cited evidence or publish private data.
- [Research continuity](../superpowers/plans/2026-09-20-research-continuity-repair.md):
  durable completion is implemented; native session reuse and later continuity
  slices still need their own implementation and acceptance.
- Spark-only persisted-state cleanup remains **not executed**. The retention/operations
  follow-up is limited to exact Spark version rows and the previously scoped
  run 13 / `zh-Hant` embedded result, only after full same-run/language canonical-hash
  matching. Preserve unknown provenance, generic card translation and subscription
  usage. Require explicit production-write approval, a verified private non-overwritable
  backup and an intervening-writer guard. The exact prior decision remains in the
  pre-cleanup priority journal cited below; program retirement did not complete this work.
- [Calendar-aware refresh](../superpowers/plans/2026-09-21-calendar-refresh-evidence.md)
  and [earnings observation](../superpowers/plans/2026-09-20-earnings-observation-followup.md):
  repaired calendars do not prove statement readiness, announcement-time correctness
  or a working scheduled earnings-reaction monitor.
- [Desktop distribution](../superpowers/plans/2026-09-03-desktop-distribution-foundation.md)
  and [packaged analysis sandbox](../superpowers/specs/2026-09-03-packaged-cross-platform-python-sandbox-design.md):
  still gated. Source-tree execution and environment filtering are not an OS sandbox.
- Other bounded defects, runtime compatibility and acceptance gaps remain in the
  [engineering issue register](ENGINEERING_ISSUE_REGISTER.md). Retain the separate
  Codex-harness versus direct-API evaluation, optional compaction compatibility,
  auth/task-route acceptance, IBKR import-order coverage and App blank-screen diagnosis.

## Standing Constraints

These user rulings are not reopened in every batch (August 17 / September 10,
with external-interaction clarification on October 1):

1. Inventory private untracked files before deletion; scope only this project's
   files and named temporary trees, never an arbitrary `/tmp` sweep. Do not keep
   purposeless residue, but unknown ownership or unreadable state is not proof of it.
2. External interaction channels are replaceable. Discord's old implementation
   retired because it was inadequate, not because external access was rejected.
   Preserve conversational task/schedule control, research results and authorized
   App-workflow changes as requirements; no core path depends on a channel.
3. Stable tool / API / MCP contracts are the capability core. Agent frameworks
   are replaceable adapters: assess whether they attach to these contracts,
   not whether ArkScope should be rewritten around them.
4. Notifications, bots and unattended workflows require new design. Lessons
   from history are usable; retired implementations are not restored by default.
5. Claude setup-token is limited to operator-local self-use, not distributable
   login or another user's subscription credentials. Publication requires separate
   review; [runtime admission](CLAUDE_AGENT_SDK_RUNTIME_ADMISSION.md) remains authoritative.
6. Pre-release abandoned code, tools, routes, schedules, settings and obsolete
   schemas are removed with their callers, not kept as compatibility/no-op shells.
   Extract shared consumers first. Preserve prices, news, SA captures, credentials,
   research/action history and membership-removal intent through controlled,
   backed-up actual-store changes, never an implicit wipe. Do not invent legacy
   migration chains; domain retired states and external host contracts are not
   abandoned code merely because of their names.

- Avoid arbitrary product limits; necessary operator limits belong in App Settings.
  This does not weaken validation, authorization, protocol bounds or provider restrictions.
- [Data acquisition policy](../../DATA_ACQUISITION_AND_UPDATES.md) owns source
  selection, cost controls and refresh semantics. Existing subscriptions and schedules
  are not changed by this priority list.
- Source-tree execution and credential filtering do not establish OS containment.
- Unified Runner Phase C remains paused until workbench v1 ships, two weeks of stable
  operation and one verified cross-machine migration. Paid options/IV expansion
  requires a written hypothesis, out-of-sample plan, kill criteria and cost/value case.

| Subscription Candidate | Decision |
| --- | --- |
| Massive Premium | Evaluation only; no new purchase or acquisition authorization. |

## Historical Decisions

The previous journal remains in Git history at
`6bffaee8:docs/design/PROJECT_PRIORITY_MAP.md`. Consult the
[documentation index](../maintenance/PLANS_AND_SPECS.md) for retained authorities
and removed-document recovery, and the [history maintenance runbook](../maintenance/HISTORY_REWRITE.md)
for old/new commit mapping. Historical priorities do not override this queue.
