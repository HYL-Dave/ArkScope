# IBKR News: Bounded Requests And Provider Diagnostics

Status: user/Opus approved `0ff398cb` for Slice A implementation, 2026-10-04.
Base: `f8ee8ca9`. Slice B remains a separate implementation/review batch.
Stage 1 investigation is complete; Slice A was deployed at `ecc5a1c9`.
The 2026-10-05 coverage/diagnostics correction below is an isolated candidate,
awaiting Opus whole-branch review; that correction is not deployed.
Slice B is not implemented.
Approval of this document is not approval to migrate production data or restart
the App/Gateway. No push, route change, subscription change or schedule change.

## Intent And Verified Evidence

Keep subscribed news usable without discarding slow responses, hanging jobs or
mistaking silence for a subscription problem. Let the operator choose feeds and
see which requests actually completed. Reuse the normalized writer, body-retry
store, shared Gateway lock, scheduler state and job receipts.

Private Stage 1 reports remain outside Git. The summary is
`news-stage-one-findings-20261004.json`; the locally date-checked matrix is
`provider-probe-matrix-20261004T100146Z.json`. No real headline/body fixtures or
account credentials belong in this design or its regression tests.

| Observation | Design consequence |
| --- | --- |
| 8 providers x 10 targets: 80 completed requests; 67 took over 4 seconds. Median 10.994s, nearest-rank p95 13.822s, maximum 22.562s. | The installed `ib_insync 0.9.86` historical-news 4-second inner wait discards valid slow responses. Changing `IB.RequestTimeout` alone is insufficient. |
| 39 recent-reference body tests returned nonempty content; maximum 0.395s. | Start with a finite 10-second body wait; this sample does not prove every article is full text or accessible. |
| 15 completed-empty pairs, including all 10 DJNL ticker queries; no explicit denial or timeout in this matrix. | Completed-empty, timeout and explicit denial are distinct. Do not disable a feed automatically. |
| Sunday Broad Tape observations: DJNL and BRFG, 120s each, no events or request-specific errors. | Live delivery, permissions and a title-less article path are not established. Defer streaming/body-only implementation. |
| All 606 headline rows had A/L prefixes; 68 also had K/C. No observed A value matched the queried contract. | Parse source fields without claiming A is a contract ID. Keep `K:n/a` distinct from zero. |
| Formal job 33429 was audited as succeeded while 121/183 ticker metadata rows reported request timeout. | Worker, scheduler, audit and UI outcomes must agree about unfinished work. |

The 606 rows are not unique-article counts; each query was capped at 10. The
probe does not establish exhaustive seven-day coverage. The first matrix using
documented hyphenated dates returned older rows; both compact and hyphenated
date experiments showed range anomalies. Naive returned times were assumed UTC
for that diagnostic, not independently verified as Gateway timezone. The
2026-10-04 review retains the deployed UTC interpretation: 10/10 sampled times
were naive; 11 same-title cross-source pairs had 10 zero-hour differences and one
minus-one-hour difference. Keep those sample limits explicit; see
[timestamp policy](../../data/IBKR_PACING_AND_ERROR_SEMANTICS.md#124-historical-news-timestamp-policy-2026-10-04-review-correction).

## Scope And Selected Approach

Two independently reviewable implementation slices; deliver A first:

- **A: bounded news requests, retries, manual feed selection and diagnostics.**
  No new database table/column, streaming service or general queue engine.
- **B: end-to-end provider metadata and query-observation provenance.** A small
  source-storage extension, subject to separate production migration approval.
  Do not implement a parser that computes fields and then drops them downstream.

Use the existing library's low-level client/wrapper for historical news, with
an ArkScope-owned request wait. Do not globally monkeypatch the installed SDK.
Changing libraries alone is not a solution: the reviewed `ib_async` code also
contains the same inner 4-second wait. Other fixed waits found in the installed
library have no current App call sites; record that inventory, do not expand A.

Keep one combined-provider headline request per ticker as the normal path.
Always querying all eight feeds independently would multiply the 183-ticker
scan to 1,464 requests before retries/bodies. Split only unresolved combined
queries or saturated coverage, within the same budget. Never label a combined
timeout as eight individually measured provider failures.

Implementation boundaries: `data_sources/ibkr_source.py` owns request completion;
`src/news_normalized/ibkr_runtime.py`, `ibkr_adapter.py` and `ibkr_cli.py` own
feed selection, budgets and worker output. `src/service/data_scheduler.py`
owns admission/supervision/audit; `src/api/routes/news.py` and the existing web
news Settings/job surfaces own controls/readback. Changes to shared writer/store
contracts must preserve Massive/Finnhub behavior. B additionally touches the
normalized models/schema/readers. Existing credential resolution is unchanged.

## Runtime And Lock Scope

At 183 tickers x 11 seconds, sequential headline waits alone would take about
2,013 seconds (34 minutes), or 28% of a two-hour schedule interval. This is a
planning scenario, not a measured production-round duration: Stage 1 used
single-feed requests and a 10-headline cap; production normally combines feeds,
uses different result limits and starts from its coverage cursor. Pacing,
qualification, bodies, retries and fallback can add time. An ordinary successful
cursor-based round may be faster than the investigation, but existing incomplete
coverage means the next request is not necessarily just a two-hour window.

The blocking policy is the application-owned
[Gateway admission lock](../../../src/ibkr_gateway_lock.py), held across the
whole news operation. Price collection is deferred while news owns it, then
retried through the existing admission policy. This is not a SQLite write lock.
The [normalized writer](../../../src/news_normalized/writer.py) fetches network
data outside its short write sections; a separate
[market writer lock](../../../src/market_data_direct.py) protects local commits.
Splitting database files or changing the engine would not remove either
application lock. Keep those policies unchanged in A.

After deployment record actual per-ticker durations (headline wait separately
from qualification, bodies, pacing and retries), whole-job duration, Gateway-lock
occupancy and the time a due price job waits before admission. Use measured due
and start times when available; otherwise report unknown, not a reconstructed
delay from the number of deferred receipts. If normal rounds frequently exceed
30 minutes, separately evaluate bounded batches that release admission between
batches, or modest request concurrency after verifying news-specific pacing.
Neither concurrency nor a new scheduling policy is part of this implementation.

Operator direction on October 4: finish the already-planned work and its
acceptance before a separate Gateway-admission redesign. That later review must
distinguish immediate quote/account/portfolio reads from background historical
price and news acquisition, including client ownership, pacing and fair
admission. Runtime measurements are evidence for that review, not permission to
move it ahead of the agreed sequence or change the lock in the current slices.

A database-engine migration is not approved by this design. The reviewed Turso
engine supports local embedded use and MVCC, but its compatibility document
does not support SQLite FTS5 or mixed SQLite/Turso multi-process access. The
current news schema uses FTS5, and cross-process WAL coordination is listed as
experimental by Turso. A later engine assessment must use an isolated database
copy and verify search, transactions, backup and all process owners; it is not
a prerequisite or a substitute for the news-request repair.

## Slice A: Settings And Request Lifetime

Store one validated JSON object under `news.ibkr.collection_settings` in the
existing profile DB. GET/PUT `/news/settings/ibkr`, declared before the dynamic
ticker route, use current profile-write permissions. Reads use defaults without
writing them. No new `.env` variables or environment overrides. Snapshot settings
once per job; UI changes apply on the next job, not midway through a request.

| Field | Default | Accepted value / zero meaning |
| --- | ---: | --- |
| `headline_initial_results` | 50 | Integer 1..300; zero is invalid. Expand once to 300 only when the initial page leaves a coverage gap (2026-10-05 correction). |
| `headline_timeout_seconds` | 30 | Integer 1..3600; zero is invalid. Above the measured 22.562s maximum, not a guarantee of future latency. |
| `body_timeout_seconds` | 10 | Integer 1..3600; zero is invalid. Separate from headline wait. |
| `request_retry_count` | 1 | Integer 0..10 additional attempts; zero means no immediate retry. Applies to retryable headline/body requests. |
| `retry_delay_seconds` | 2 | Number 0..3600; zero adds no backoff, but shared pacing still applies. |
| `request_spacing_seconds` | 0.5 | Number 0.5..3600; retain the current conservative floor and SDK throttle. This is not a claimed IBKR-mandated news minimum. |
| `job_timeout_seconds` | 3600 | Integer 1..86400; zero is invalid. Preserve the existing one-hour guard; 183 x the measured median alone is about 34 minutes. |
| `provider_codes` | `null` | `null` follows discovered API feeds; a unique explicit list selects feeds; `[]` selects none. No hidden auto-disabling. |

Reject booleans as numeric values, nonfinite numbers and unknown fields; an
invalid stored object fails visibly before acquisition rather than silently
weakening bounds. General pacing/connection policy remains shared; changing
news spacing must not mutate price-source defaults. Preserve existing schedule
enablement/intervals and the 14-day initial request target.

Currently there is no per-feed Settings selector. Add checkboxes plus the
explicit follow-discovered option, using the last worker's validated provider
snapshot, not a Gateway connection on Settings GET. Keep selected-but-currently
unavailable feeds visible; preserve their selection without requesting them.
All feeds deselected produces `ibkr_news_no_providers_selected`, with no body
fetch or coverage advancement. It does not clear pending bodies or change the
news schedule: return skipped, audit deferred with that reason, and do not mark
collection successful. Turning a feed off is not evidence of lost entitlement.

For every actual historical-news attempt:

1. Allocate a fresh request ID and a local future/result container; send via
   `client.reqHistoricalNews`, bypassing the SDK's high-level 4-second wait.
2. Accept rows/end/errors only for that active request. Record `hasMore` from
   its matching end callback. Distinguish successful empty completion from
   missing completion, partial rows, request denial and transport failure.
3. Wait for the lesser of the configured wait and remaining job budget.
   Discovery, contract qualification, connection, pacing, retries and bodies
   are also bounded by the job deadline; do not leave an unbounded prerequisite.
   Do not send if the remaining budget is exhausted. Run headline/body futures
   with their explicit finite waits, not a sync `_run` path that silently caps
   them at the unrelated `IB.RequestTimeout`. Do not set a global unlimited wait.
4. On timeout retain already received valid rows, mark coverage incomplete,
   cancel the local future and remove request state. There is no installed
   `cancelHistoricalNews`; never send `cancelHistoricalData` for a news ID.
5. Late rows/end/errors cannot populate a later attempt or recreate abandoned
   `_results` containers. Keep a guarded historical-news callback dispatcher
   on this owned connection until cleanup; reject inactive IDs before calling
   the original append handler. Restore callbacks/error policy on close.

Only the owned worker connection is closed. Other client IDs, the Gateway
process, subscriptions and the operator's login are not restarted or altered.
SDK-private wrapper integration stays small, pinned and covered by real-SDK
offline tests, including callback restoration and late-frame cleanup.

Retry only typed timeout/transient transport failure, at most the configured
additional attempts, with a new ID and remaining budget. Do not retry successful
empty completion, explicit denial, malformed input or permanent body-unavailable
evidence immediately. After a lost connection, reconnect only the owned client
and recheck discovered feeds within the same retry/deadline limits. Merge
partial/successful rows by provider article ID; a retry clears its initial failure
only if it independently proves the requested coverage. It cannot erase other
feeds' known gaps just by returning some headlines.

Record physical wire attempts separately from the existing persisted logical
body-attempt count. Reuse body `next_retry_at` and existing retry limits after
immediate retries are exhausted; do not multiply durable retries indefinitely.
Keep API-discovered feeds separate from manually selected feeds in 10172
reconciliation. Filter body work by selection without relabeling deselected
backlog as unavailable/unsubscribed, or clearing its next retry date.

## Slice A: Coverage, Budget And Honest Results

**2026-10-05 correction:** the approved coverage/diagnostics repair supersedes
the fixed 300-row and lower-bound rejection assumptions below. See
[the operational contract](../../data/IBKR_PACING_AND_ERROR_SEMANTICS.md#125-older-tails-adaptive-result-limits-and-duplicate-writes-2026-10-05).
Start with `headline_initial_results=50` (Settings: integer 1..300), expand once
to 300 only on a coverage gap, retain old tails for verification then filter them
before writing. Equal-time distinct IDs remain eligible. Truncated coverage also
requires newest-to-oldest response order; a lone old row in a shuffled combined
page is insufficient. Future-time tolerance is five seconds. Exact repeated IBKR
headlines avoid metadata/search rewrites; changed facts and new ticker relations
still merge. Telemetry uses caller-owned ticker scope and item-level omission
counts. No schema or production-state migration is part of this repair.

Preserve partial headlines and body progress already committed by the writer.
Request completion is not the same as coverage of an interval or every feed.
Keep `hasMore`, missing-end and existing cursor barriers, and expose returned
date bounds, malformed/out-of-window counts and the wire date mode. Do not
rewrite date formats, invent publication time as now, or introduce a new
end-time pagination algorithm based on the inconsistent Stage 1 experiment. Interpret
parseable naive IBKR historical-news times as UTC, convert zoned times to UTC,
and persist `published_at` with `Z`, consistent with deployed data. Missing
timezone alone is not `ibkr_news_range_unverified`; malformed or materially future
timestamps still are. Older tail rows are not errors. Unverified pages do not
advance the completeness cursor or last-success. This IBKR-only policy does not change REST-provider rules or
claim universal timezone provenance from the limited review samples.

On a combined timeout, unknown end, denial or window saturation, spend at most
one single-provider diagnostic pass for that ticker; each selected feed is
considered once and its retries are bounded. Record unsent work as not requested
due to budget, not empty or timed out. Do not repeatedly split/retry the same
combined query. Feed-level results clear a combined coverage gap only when all
selected feeds prove the required coverage, not merely return some articles.

Operator-approved reserve correction (plan review): before optional fallback or
immediate retry work, reserve one headline attempt per remaining ticker plus
cleanup time. First fresh body attempts instead belong to normal per-ticker work,
bounded by their configured body timeout, whole deadline and 5-second cleanup
reserve. The maximum headline wait must not block all early bodies simply because
183 maximum waits exceed the job limit. Drain selected existing pending-body work
after headlines using remaining time. Slow bodies may still produce honest
partial results; this is not a throughput promise. Completed partial
data stays stored and incomplete scope remains visible for the next ordinary
scan. Do not create a manual-only scheduler hold from a count-only continuation:
the current sanitized IBKR worker cannot reconstruct a continuation from counts.
Reuse DB body backlog and unchanged coverage cursors; do not claim exact resume.

The parent owns the whole deadline, including startup. The child receives its
remaining budget and stops admitting work with a 5-second cleanup reserve.
Extend the existing bounded subprocess supervision pattern for IBKR news, with
a news-specific validated progress parser. Do not change unrelated subprocess
timeouts. Progress gives stage, current ticker/provider set, requests attempted
and acknowledged committed counts; fetched rows are not committed counts.
Hard expiry terminates/reaps only the owned worker/process group, closes its
connection, releases the shared lock and records `ibkr_news_job_timeout`.
Termination/reaping has an additional fixed bound of at most 3 seconds, not an
unlimited cleanup wait. Unknown final counts remain unknown, never inferred as
zero or success.

Report `succeeded` only when both fresh/retry legs meet their declared scope;
otherwise report `partial` for useful committed data with unfinished work, or
`failed` for no completed required work/fatal job timeout. Body status remains
independent from headline coverage. Existing `job_runs` and `provider_sync_runs`
do not admit a `partial` enum: follow the current price-audit convention, store
an incomplete run as `failed` with `ibkr_news_partial`, and preserve structured
`partial` in scheduler/result state. No audit schema migration in A. Do not
finish an incomplete provider run as succeeded or update its last-success marker.

## Slice A: Diagnostics Contract And App

Add a validated `news_requests` object to worker results, parent parsing and
existing job `result_json`; do not add a diagnostic database. It contains:

- Overall phase/timing, selected/discovered/requested feeds, physical attempt
  counts, completed/empty/timeout/denial/failure/unrequested counts, coverage
  state, acknowledged committed counts and deferred scope counts.
- One timing summary per admitted ticker in the validated job scope, including
  time spent waiting for headlines versus other work; no per-article timing
  payload. Keep whole-job and Gateway-lock durations distinct.
- Per-feed aggregates for single-feed requests and actually returned rows/body
  responses. A separate combined-request entry preserves its provider set;
  returned rows alone never prove that other feeds completed empty.
- Median/p95/max of completed responses only, explicitly including sample
  counts. Timeouts remain censored counts, not 30-second successful latencies.
- At most 25 ticker/provider failure examples with stage, enum reason, numeric
  IBKR code, elapsed time and attempt count. Mark omitted counts explicitly.

Ordinary 183-ticker diagnostics should serialize within 32 KiB: keep per-ticker
timings compact and aggregate repeated combined-provider sets. The 512 KiB parser
ceiling is a defensive bound, not a normal record-size target.

Allowlist names, fields, states and bounded provider/ticker identifiers on both
sides; reject malformed progress/results. No raw exception messages, titles,
bodies, article IDs, credentials, account IDs or metadata values in diagnostics.
Keep body permission, article-unavailable and provider-list evidence distinct.
Never infer unsubscribe from a slow/empty query, 10172 alone or a quiet stream.

Extend the existing news Settings/status and job detail surfaces, not a new
dashboard. Show total runtime/stage and a collapsible feed table with completed,
empty, timeout, explicit-denial, retry counts and elapsed summaries. Keep
combined/unmeasured feed outcomes visible as such. A partial run shows both
saved data and remaining work, not a green all-complete badge. No automatic feed
deactivation or automatic change to the two-hour news schedule.

## Slice B: Source Metadata, Not Invented Semantics

After A, add only `news_articles.provider_metadata_json` (nullable TEXT) through
the existing schema owner, with an idempotent, transaction-safe migration on a
private copy first. New/reobserved articles receive bounded, validated source
metadata: provider, observed time, prefix parse status, raw A/L/K/C field values
and finite numeric K/C representations with validity flags. Retain unknown keys
as bounded source evidence; never expose that object through diagnostics.
Legacy rows remain NULL; no sentiment backfill, relabeling or data purge.

Thread the object through `NewsArticle.raw_data`, `IBKRHeadline`,
`ArticleCandidate`, store upsert/readback and research reads. Parse keyed field
boundaries, not `split(':')` followed by matching strings that still include a
colon. Malformed/missing prefix must preserve the original title; a recognized
prefix is stripped only after a successful parse. Preserve comma-separated A/L
as raw source values, rather than assuming one language/contract per article.

Numeric K/C, `n/a`, absent, invalid and genuine zero remain distinct. The reviewed
documentation does not establish these historical-prefix semantics, so do not
write a numeric K into the generic/LLM `sentiment_score` yet. Keep provider raw
scores source-qualified and semantically unverified; verified score projection
requires authoritative meaning/scale evidence. This deliberately does not
promise non-NULL trusted sentiment immediately after the timeout repair.

Use the existing `observed_via` relation kind for newly recorded query evidence;
do not invent a `queried` synonym or a new relation CHECK value. Extend candidate
observation plumbing and preserve stronger existing relations. Existing
`related` rows are unspecified historical associations, not proof of provider
assertions. The current `(article_id,ticker)` key stores one relation kind, not
multiple roles; do not promise a multi-role graph. A-to-ticker conversion,
`provider_associated` and body-based `mentioned` remain unimplemented because
the source association is not verified.

## Deferred Work And Verification

Broad Tape and title-less items need a positive, recent real sample before
another design. A quiet Sunday is neither access nor denial proof. SQLite
`canonical_title NOT NULL` already permits an empty string; do not add a nullable
title migration on the false premise that it does not. If such a sample arrives,
separate source title from derived display title and keep global items searchable
without fabricating ticker links. No stream switches/service in A or B, no
automatic membership changes, no LLM classification and no `ib_async` migration.

Required regression evidence, using only a fake Gateway/synthetic data:

| Case | Required assertion |
| --- | --- |
| Real SDK callback at 6-13s | Default headline wait accepts it; mutate back to the 4s wrapper and the test fails. Keep one real-time 6s test; use controlled clocks for larger matrices. |
| Silent/partial request, late rows/end | Finite timeout; partial rows retained without cursor advance; late IDs ignored, no recreated result containers. An outer process/thread deadline makes removed-timeout mutations fail promptly instead of hanging. |
| Retry, denial, empty, no feeds | Fresh IDs and bounded attempts; empty is not failure, denial is not retried; selection does not rewrite entitlement/backlog. |
| Combined request with mixed feed results | Attribution stays honest; capped fallback, dedupe and cursor barriers; one feed cannot starve later ticker headline attempts. |
| Slow discovery/qualification/body, blocked child | Whole deadline bounds prerequisites and cleanup; lock released; next news/price job admitted; committed versus unknown counts correct. |
| Publication/range handling | Naive IBKR time follows deployed UTC policy and `Z` storage; malformed/out-of-window data remains unverified with no cursor advancement; initial request target unchanged. |
| Partial writer outcome | Worker, scheduler, audit, news status and UI agree; saved data survives; no count-only resume hold. |
| Settings / sanitization | Defaults without writes, permissions, next-job snapshot, numeric bounds/zero behavior; hostile payload cannot expose planted secrets or raw news. |
| Metadata B | Valid/absent/malformed/n/a/zero prefixes, full stored-tool readback; A never creates ticker links; migration twice on a copied DB preserves all rows/keys/FTS. |

Run focused SDK/worker/settings/lock tests and frontend tests/typecheck, then the
full backend suite in the actual shared environment, with operator `.env`
isolation and outer time bounds. Both repository hygiene checks must pass.
No private old-SDK install and no live Gateway access from the suite. Review A
before merge/deployment; review B independently before its schema rollout.

For A rollout, agree on a backend restart, retain a WAL-safe private backup and
verify no active owned IBKR job is interrupted. No Gateway or Firefox restart.
Observe three ordinary news runs and at least one following price run: compare
completed-request timeout counts, required-scope status, runtime, feed attribution
and lock/deferred behavior, including per-ticker timing and measured price
admission delay. A longer wait can increase runtime; require the
whole-job bound, not the old artificially short timing. Do not force a full
historical backfill, clear failures or alter cadence to manufacture acceptance.

## Primary References

- [Historical news request parameters](https://www.interactivebrokers.com/docs/tws-api/doc/news/historical-news-headlines/requesting-historical-news): a provider set, request result cap and mutually exclusive date-bound behavior; installed-Gateway range acceptance remains a separate measurement.
- [Live news callback fields](https://www.interactivebrokers.com/docs/tws-api/doc/news/live-news-headlines/receive-live-news-headlines): identifies headline/extra-data transport, not the observed A/L/K/C prefix semantics.
- [ib_async historical-news implementation](https://ib-api-reloaded.github.io/ib_async/_modules/ib_async/ib.html#IB.reqHistoricalNewsAsync): the reviewed implementation still waits four seconds internally.
- [Local pacing evidence boundaries](../../data/IBKR_PACING_AND_ERROR_SEMANTICS.md): distinguish repository safeguards from source-mandated rules; do not transfer small-bar pacing claims to news.
- [Turso features and experimental boundaries](https://github.com/tursodatabase/turso#features-and-roadmap): local engine/MVCC support; experimental multi-process WAL coordination.
- [Turso SQLite compatibility](https://github.com/tursodatabase/turso/blob/main/COMPAT.md): SQLite FTS5 and mixed SQLite/Turso multi-process access are not supported; engine replacement requires a separate compatibility assessment.
