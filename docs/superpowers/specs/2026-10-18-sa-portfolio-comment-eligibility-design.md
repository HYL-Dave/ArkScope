# AP Portfolio Article Comment Eligibility

> Portfolio case identifiers are fictional. Historical counts and operational timestamps are unchanged. Do not use example identifiers to select live records.

Status: revised October 19, 2026 after review of `6dd5adef`, against production
code `0d7abbc3` / schema v12. The user settled both scope questions: include
unlinked `recap`, `commentary` and `webinar` AP articles, and admit both first
scans and updates only on publication days 0-30 in New York. Day 31 ends this
class's tracking. The user authorized implementation after the first-scan
priority correction below, with per-task RED/GREEN/mutations and final Opus
review. Production mutation, settings changes and forced scans still require
separate authorization.

## Outcome And Evidence

An AP portfolio article can get a bounded recent-comment scan without pretending
to belong to a holding. Existing stock-related eligibility, body acquisition,
archive/age protections and recovery authority remain intact. The operator
does not create artificial links or manually request each routine first scan.

Opus reports three retained examples: 9500147 (October 16), 9500145 (October 9),
9500144 (October 2). Opus's October 18 read-only verification found all three have
type `recap`, no archive marker or stock symbol, provider counts 38/103/64,
zero stored comments and no `comment_scan_policy`. The deployment preview must
recheck these plus all first-scan evidence below. Opus also reports all 424
articles have the default `comment_recovery_state="repaired"`, and 398 have
null `comment_scan_attempted_at`, including previously captured articles.
These are attributed findings, not production queries by this revision;
this work inspected repository code only.

Verified source behavior:
- `scrape_articles_list.js::detectArticleType` maps `market recap` and
  `portfolio review` to `article_type="recap"`. Webinar/transcript takes
  precedence; generic untickered titles become `commentary`. There is no
  separate `review` type from this producer.
- `article_body_recovery._read_inventory` does not currently project
  `article_type`. `article_acquisition_scope` consequently only grants comments
  through accepted current/former membership, not portfolio article identity.
- `DataAccessLayer.save_sa_articles_meta` sends nonterminal/unknown-count quick
  work to `request_comment_repairs`, including omitted navigation work. Other
  selection paths also depend on body availability or positive counts.
- `captureArticle` distinguishes traversal mode from `comment_scan_scope`.
  A `backfill` traversal flag is not a recent-window contract.
- `_capture_comment_scan` can create a history-repair request after a partial
  quick scan. `comment_repair.save` explicitly requires `scope="history"`.
  Fixing eligibility alone therefore does not deliver a recent-only first scan.
- The article inventory already includes actual `stored_comments_count`,
  `comments_fetched_at`, `provider_comments_count_at_last_scan` and policy JSON.
  Policy is stored even for an unusable attempt; `comments_fetched_at` advances
  only for usable content or a supported zero-comment observation. Neither a
  policy object's presence nor the recovery default proves scan completion.

## Narrow Admission

Add a comments-only alternative after existing authority, retention, identity
conflict and terminal/removed checks. It requires a retained AP article with
`article_type` in exactly `{recap, commentary, webinar}`, a validated SA article
URL matching its ID, and no authoritative provider identity or
accepted/canonical holding association.
Use the existing URL validator; do not match host suffixes or trust a forged
extension-side type. Missing metadata fails closed for this alternative only.

The scope context exposes the needed type/URL and identity-association evidence.
Extend `decide_article_acquisition` with additive fields:
`comment_acquisition_kind="portfolio_article"` and
`required_comment_scan_scope="recent"`, plus `comment_admission_until` (the
aware UTC instant at New York midnight starting publication day 31), otherwise
null. An expired portfolio decision retains its kind/deadline and exclusion
reason, not permission to scan.
Keep `effective_membership="unknown"` for an unlinked article; neither a fake
Current state nor a new link is needed. Existing membership-qualified articles
keep their existing policy even if their title contains Recap/Review.
Keep the producer's webinar/transcript-before-recap precedence; all three
types are positive cases, not a new title classifier or a fabricated `review`
type. A provider ticker or accepted/canonical holding association takes the
article out of this exception, even when its type remains `commentary`.

This exception does not bypass a blocked or unavailable context, a conflicting
security identity, explicit removal, terminal security, archive marker or
configured age exclusion. It changes neither body eligibility nor the user's
`comment_max_article_age_days=0` setting. No schema migration is expected:
`article_type`, scan policy, timestamps and recovery state already exist.

## Two Separate Windows

The approved admission window is article publication age, inclusive **0-30
calendar days** in `America/New_York`, with valid nonfuture publication dates.
Apply it to every first scan, retry and subsequent refresh, not just initial
enrollment. `age_days = NY_date(now) - published_date`; admission ends at New
York midnight starting day 31. Use timezone/calendar arithmetic, not 31 * 24
hours. Unknown/future dates are excluded with a reason. Preserve any stricter
configured article-age limit. This class-specific gate is not a global retention
rule, does not delete comments, changes no stock policy, and does not change
`comment_max_article_age_days=0` (which remains unlimited for its existing use).

Revalidate at planning, claim/preflight and writer boundaries. Bind the server
authorization to this deadline and cap a running scan at the earlier of the
existing time budget/job deadline and eligibility expiry. A queued or late save
on day 31 is settled as excluded (`sa_portfolio_article_window_expired`), with
zero new comment writes, no retry/history handoff and collector ownership
released. This is an expected policy exclusion, not a protocol failure or a
collector-recovery requirement. Body-only work follows its separate policy. Drop derived recent
pending work from this class's runnable backlog, and expose expired/partial
coverage rather than an eternal incomplete task or a false completed history.
Keep the last scan evidence and all existing comments. Do not clear unrelated
pre-existing history recovery flags/revisions just to settle recent work.

Every admitted scan uses the existing rolling **30-day comment-event window**:
`reference_at - 30 * 86400 seconds`, not 30 New York calendar days. Unknown
comment times are not evidence of old age. An old root does not establish the
age of hidden replies. Already materialized older comments/context can be saved;
this is a traversal-priority policy, not deletion/filtering of retained rows.
Receipts retain `coverage="unverified"`. A bounded DOM scan does not prove that
all replies posted within the window were discovered or that history is complete.

## First-Scan Evidence

"Never scanned" is a scheduling shorthand for **no retained scan evidence**,
not a claim that an old browser navigation never happened. Derive it from the
same inventory snapshot used for planning, with actual stored-comment counts.
This reporting/preview predicate requires all of the following:
- `stored_comments_count == 0` from the comment table, not provider count.
- `comments_fetched_at IS NULL`.
- No retained policy receipt: `comment_scan_policy IS NULL`. A valid recent
  policy proves an attempt exists; a valid legacy history policy also prevents
  labeling that article unobserved, without authorizing future history work.
- `provider_comments_count_at_last_scan IS NULL`; zero is positive evidence of
  a prior empty observation and must not be treated as missing.

`comment_recovery_state` and null/non-null `comment_scan_attempted_at` do not
decide this reporting predicate. Attempt time controls retry ordering below.
Existing comments or a valid fetched timestamp are scan evidence even with
`repaired`, a null attempt time and no policy. Such rows use the ordinary bounded
recent-refresh path if eligible, never the reserved first-success slot. Missing
count projections, malformed non-null policy/timestamps or conflicting fields
are uncertain evidence, not silently normalized to an unobserved article.
Report them and permit only a bounded eligible refresh, without inventing a
successful scan or a history request.

Separately, **first usable scan pending** drives the reserved slot: require
actual stored-comment count zero, `comments_fetched_at IS NULL` and
`provider_comments_count_at_last_scan IS NULL`. Policy presence does not remove
this priority: a failed/unusable recent attempt still qualifies. Recent scans
do not advance that provider checkpoint, so a successful zero-comment scan is
recognized by its usable receipt/fetched timestamp, not a required checkpoint.
Do not use the recovery default as completion evidence.

Order eligible first-success work with never-attempted articles first (both
attempt time and policy absent), then retries by oldest valid attempt timestamp,
with publication date/article ID as stable tie-breakers. A retained policy with
no usable attempt timestamp is an attempted-but-time-unknown retry, ordered
after dated retries, not a new never-attempted article. Record that uncertainty;
the next real attempt supplies its timestamp. Once a failure records a new
attempt, other older retries move ahead. This is still at most one reserved
navigation per run, bounded by existing budgets and day-31 expiry.

A valid recent policy alone does not satisfy first-scan acceptance: the writer's
persisted result must be usable (`comment_scan_usable=true`), with observed
content or a supported zero count. Failure/timeout with no usable observation
is a bounded retry, not completion; a usable partial observation is a first
scan with partial coverage, not history completion. Invalid evidence and retries
do not generate a new durable queue or schema. Once day 31 arrives, all of
these recent-only work candidates expire through the admission gate above.

## Routine Dispatch And Retry

Select from retained qualifying inventory, not solely this run's list rows.
First scans must work with zero/unknown provider counts, no stored comments and
no captured body. For portfolio-first-scan work, use a comments-only item rather
than making body recovery a prerequisite. Keep any missing-body work pending
under its original policy; one navigation must not be counted twice.

Use existing routine jobs, the four-navigation quick cap, configured per-article
recent seconds and the overall job deadline. Add no alarm or second scheduler.
Reserve at most one available quick navigation for eligible portfolio work
still awaiting its first usable scan, ordered as above, within the existing
cap. The no-evidence classification is for reporting, not this reservation.
Remaining slots retain current ordering. A
parked/recovery-held article cannot consume that slot merely by being old.
Do not extend time limits to guarantee selection; disclose omitted work and
retry through natural runs.

For this class, explicitly emit `comment_scan_scope="recent"`; the fresh native
decision requires it even if a stale work item or global full/backfill mode says
otherwise. Use quick/recent traversal and its configured bound, not the default
history profile of a full/backfill job. Returning metadata and policy diagnostics
is not permission to change any stored Settings value.

After a first receipt, changed/unknown count or partial recent work remains
eligible for bounded routine refresh only through publication day 30. Apply the
same age gate even if the article was previously scanned successfully.
An unchanged count is only an observation, not proof of no edits/deletions/hidden
replies. Do not mark an unsuccessful
attempt as a completed first scan. Omitted/failed/partial work remains visible
and discoverable while eligible, without creating a new history target or
resetting recovery. At expiry it is reported as excluded, not pending; the
original partial receipt is preserved.

## Saving And Repair Isolation

Both native save handlers, including comments embedded in a body-save message,
must recheck the current authority and required policy for this class. The
owner revalidates relevant article metadata/retention and the day-31 deadline
inside its short writer transaction and rejects a changed authorization context.
A client cannot omit or forge `comment_acquisition_kind` to bypass the rule. Body-only persistence
remains independent when comments are excluded.

Keep the existing transactional age/archive fence. Persist new comments and a
valid recent-policy receipt, but do not create `request_comment_repair` from
partial quick results for this class. Preserve existing target revisions,
pending history flags, parked state, miss counters and structural completeness;
never clear them just to make this scan appear complete. Recent progress may
update its own scan evidence without certifying history or marking unseen rows.

The history-repair planner and target validation must skip an article whose only
admission is `portfolio_article/recent`. Do not reinterpret existing recovery
targets as recent work or let a forged history packet through the native writer.
Pre-existing incompatible recovery requires explicit resolution, not an
automatic reset. This rule also covers routine omission/enrichment handoffs.

If a commentary article later acquires an accepted/canonical stock association
or provider identity, recompute its scope from fresh authority. An in-flight
portfolio authorization becomes stale; it cannot write using stock privileges.
The next planned task uses the stock policy and a fresh authorization. The old
recent receipt remains historical evidence, not a sticky recent-only flag, a
history completion marker or a pending history request. Preserve any pre-existing
stock history target independently; do not discard it or duplicate it during
transition. A stock article is not subject to this class's day-31 expiry.

## Validation And Rollout

The completed execution plan is retired; this design and the
[deployment procedure](../../maintenance/SA_PORTFOLIO_COMMENT_DEPLOYMENT.md)
remain the contract. Regression coverage uses synthetic capture/profile stores
and actual scope logic, not an allow-all scope fixture. Cover all three types,
real-shaped legacy scan evidence, routine
plan, day-30/31 updates and in-flight expiry, extension execution, native save,
association transition, repair isolation and unchanged stock paths end to end.
No LLM or new JSON permission is involved. Portfolio work cannot change links,
holding periods or focus.

Acceptance is a persisted, bounded `recent` first-scan receipt for an unlinked
qualifying article, with new rows or a supported empty observation, released
collector and no history target/recovery-state loss. Merely appearing eligible
or in a queue is not acceptance. Record loaded/stored/new counts, unknown/recent/
older/context counts, elapsed time, partial reason and omitted backlog.

After review, deployment needs its own idle maintenance approval and extension
reload/backend restart if the implementation changes those paths. Preview the
selected recent inventory, actual stored counts, fetched times, parsed policies,
first-scan evidence class, exclusions, deadlines, limits and settings before
deployment. Recheck all three reported examples; no scan is inferred merely
from recovery defaults or a missing attempt timestamp.
The original October 30 first-scan target is historical, not a new task. The
[accepted rollout record](../../design/PROJECT_PRIORITY_MAP.md#current-sequence)
records usable natural scans for all five acceptance articles after the October
19 deployment, including 9500144 before its deadline. Preserve those receipts;
do not rescan to recreate acceptance or extend an expired window. For future
changes, escalate blocked scans instead of widening scope, disabling safety or
promising recovered comments that were never observed.

No production scans, settings writes, archive removal, historical refill,
automatic deletion, merge, push or Gateway action is authorized by this retained
design alone; future operations still require their own approval.
