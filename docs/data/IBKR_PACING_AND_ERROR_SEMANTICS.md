# IBKR Prices And News: Pacing And Error Semantics

> **Status:** REVIEW DRAFT - RESEARCH REFERENCE, NOT A DESIGN AUTHORITY
> **Rewritten:** 2026-07-31
> **News addendum:** 2026-10-04, Slice A review candidate, not deployed.
> **Primary scope:** ArkScope's scheduled US-equity
> `reqHistoricalData(..., barSizeSetting="15 mins")` price path.
> **Secondary scope:** Bounded news requests in section 12; other request
> families appear only in the boundary table in section 7.
> **Supersedes:** The uncommitted 2026-07-28 broad pacing draft. That draft
> incorrectly treated the small-bar 60-requests-per-10-minutes rules as the
> central constraint for ArkScope's 15-minute collector.

## 0. Reading Rules

This file separates four evidence classes:

| Label | Meaning |
|---|---|
| **DOCUMENTED** | Stated by current IBKR documentation or, when explicitly marked, its deprecated TWS API documentation. |
| **OBSERVED-IN-REPO** | Directly established by current ArkScope source or tests. |
| **OBSERVED-LOCAL-LIBRARY** | Directly established from the installed `ib_insync` 0.9.86 source. |
| **UNKNOWN** | The reviewed evidence does not establish the claim. |

Do not upgrade a label when citing this file. In particular, a deprecated-only
statement is not current authority, and an in-repo safeguard is not evidence
that IBKR imposes the same rule.

## 1. Executive Answer

1. **DOCUMENTED:** IBKR's current documentation places the familiar
   identical-request, six-request, and 60-request rules under
   **"Pacing Violations for Small Bars (30 secs or less)"**. ArkScope requests
   15-minute bars. The published scope therefore does not support applying
   those small-bar rules to this collector.
2. **DOCUMENTED, deprecated-only:** The deprecated historical-limitations page
   states that historical-data limits for bar sizes of one minute and greater
   were lifted. The same note warns that large or frequent requests can still
   be slowed, throttled, or disconnected. The current page preserves the
   small-bar heading but omits the lifted-limit sentence.
3. **DOCUMENTED:** General TWS API message-rate pacing still exists. Current
   documentation describes it per client connection and derives the
   requests-per-second value from the user's market-data lines. TWS/Gateway may
   either reject excess messages or pace them internally, depending on its
   setting.
4. **OBSERVED-IN-REPO:** ArkScope also imposes its own conservative
   half-second request delay and a shared cross-process IBKR operation lock.
   Those are repository policies, not proof that 15-minute requests consume a
   60-per-10-minute bucket.
5. **OBSERVED-LOCAL-LIBRARY:** The installed `ib_insync` defaults
   `RaiseRequestErrors=False`. A request error such as code 162 can therefore
   complete the synchronous request with an empty result instead of raising.
6. **OBSERVED-IN-REPO:** ArkScope's price adapter catches per-chunk exceptions,
   logs them, and continues. Its caller cannot distinguish a request failure
   from a genuine empty result and may then try Massive.
7. **OBSERVED-IN-REPO:** The shipped price-truth reconciliation prevents that
   ambiguity from becoming a false success. It reports the local fact
   `price_day_unresolved_after_fetch` when a zero-bar target remains empty.
   It still cannot identify the upstream cause.

The product problem established by this evidence is **loss of error
semantics**, not a proven breach of the small-bar 60/10 rule.

## 2. Correction Of The 2026-07-28 Draft

The previous draft extracted the three small-bar rules but failed to bind them
to their containing section. That changed a scoped rule into an apparently
general rule.

### 2.1 What the official pages actually establish

The current IBKR page is titled
[Pacing Violations for Small Bars (30 secs or less)](https://www.interactivebrokers.com/docs/tws-api/doc/market-data-historical/historical-data-limitations/pacing-violations-for-small-bars-30-secs-or-less).
Within that scope it lists:

- no identical historical request within 15 seconds;
- fewer than six requests for the same contract, exchange, and tick type in
  two seconds; and
- no more than 60 requests in ten minutes.

The [deprecated historical-limitations page](https://interactivebrokers.github.io/tws-api/historical_limitations.html)
contains the same heading and rules, then explicitly says that limits for bar
sizes of one minute and greater had been lifted. It also retains a soft-load
warning for large or frequent requests.

### 2.2 Claims retired by this rewrite

| Prior claim or framing | Disposition |
|---|---|
| The 60/10 rule is the core pacing question for ArkScope prices. | **RETRACTED.** The collector uses 15-minute bars. |
| Determining whether 60/10 is per account, session, or `clientId` is necessary before changing this collector. | **RETRACTED AS A PRODUCT DEPENDENCY.** That scope question may matter to small-bar consumers, but it does not control this path. |
| Market-data-line sharing proves how historical 60/10 is scoped. | **RETRACTED.** It is an analogy across different limits. |
| Multiple `clientId` values provably increase or cannot increase 15-minute historical throughput. | **UNKNOWN.** No reviewed measurement establishes either direction. |
| A second Gateway gives exactly twice the throughput. | **REJECTED.** No primary evidence or controlled measurement supports it. |
| News, historical ticks, fundamentals, and prices can be assigned to documented shared or separate pacing buckets. | **UNKNOWN except where section 7 states an explicit limit.** |

### 2.3 Facts preserved

The rewrite preserves facts that remain relevant after correcting the scope:

- the general API message-rate limit;
- the 32-client connection ceiling documented by current and deprecated IBKR
  pages;
- the distinction between `clientId` isolation and throughput;
- historical-data availability and entitlement constraints;
- the generic nature of official error code 162;
- `ib_insync`'s empty-result behavior;
- the current ArkScope news/price error-handling asymmetry; and
- the requirement to report an unknown cause rather than infer one.

## 3. The Actual ArkScope Price Request

### 3.1 Request shape

**OBSERVED-IN-REPO**, current source:

- `src/market_data_direct.py::_fetch_rows_for_gaps` calls
  `IBKRDataSource.fetch_historical_intraday` with `interval="15 mins"`.
- `data_sources/ibkr_source.py::fetch_historical_intraday` passes that value as
  `barSizeSetting`, requests `TRADES`, and defaults to
  `include_extended=False`, which becomes `useRTH=True`.
- The adapter uses a local interval-to-chunk table and advances date ranges
  sequentially. Those chunk values are repository choices, not asserted IBKR
  hard limits.
- The top-up path fetches the full completed-day window for every ticker, not
  only the dates currently known to have zero bars. Existing rows are deduped
  during insertion.
- Provider fetch occurs outside `market_write_lock`; writes are batched under
  that lock.

### 3.2 Local pacing and serialization

**OBSERVED-IN-REPO:**

- `IBKRDataSource.REQUEST_DELAY` is 0.5 seconds.
- `_rate_limit_wait` enforces that delay between source-level operations.
- `src/ibkr_gateway_lock.py` serializes ArkScope IBKR operations across threads
  and processes.
- `data_sources/ibkr_client_id.py` assigns domain-specific IDs and explicitly
  says this is isolation hardening, not a throughput lever.

These safeguards are conservative. This reference does not claim each one is
required by an IBKR 15-minute-bar rule, and it does not authorize removing
them. Any relaxation requires measured latency, lock wait/hold time, provider
outcomes, and a separately reviewed design.

### 3.3 What cadence can and cannot be justified by pacing

The small-bar 60/10 rules do **not** justify ArkScope's saved 600-minute price
cadence. Cadence should instead be evaluated against:

- the collector's completed-trading-day contract;
- exchange-calendar timing and close buffers;
- the value of a pre-open reconciliation;
- observed provider latency and failure outcomes; and
- user-visible data freshness.

This file does not set that cadence. It only removes an invalid pacing premise
from the decision.

## 4. Limits That Still Apply

Excluding the small-bar rule does not mean 15-minute requests are unlimited.

### 4.1 General API request rate

**DOCUMENTED:** Current IBKR
[Pacing Limitations](https://www.interactivebrokers.com/docs/tws-api/doc/pacing-limitations/introduction)
describes a per-client-connection request rate equal to maximum market-data
lines divided by two per second. The associated
[Pacing Behavior](https://www.interactivebrokers.com/docs/tws-api/doc/pacing-limitations/pacing-behavior)
allows TWS/Gateway either to reject excess messages or to delay them
internally.

Consequences:

- absence of an error does not prove absence of pacing;
- a response delay may be local queueing, Gateway pacing, HMDS latency, or
  another cause;
- different `clientId` values do not remove server, entitlement, availability,
  or shared-resource constraints; and
- this general message-rate rule must not be renamed "historical 60/10".

### 4.2 Request size and server load

**DOCUMENTED:** IBKR publishes allowed bar sizes, duration/bar-size step
relationships, and maximum duration tables for historical requests. The
deprecated page additionally warns of soft slowing, throttling, and eventual
disconnect for excessive large requests.

**UNKNOWN:** The reviewed current documentation does not give ArkScope a
numeric sustainable-throughput guarantee for 15-minute bars. Treating either
the local 0.5-second delay or `ib_insync`'s generic message throttle as that
guarantee would be unsupported.

### 4.3 Data can genuinely be unavailable

**DOCUMENTED:** IBKR's
[Unavailable Historical Data](https://www.interactivebrokers.com/docs/tws-api/doc/market-data-historical/historical-data-limitations/unavailable-historical-data)
lists classes that are not retrievable, including delisted securities, certain
expired instruments, native combo history, and history before some exchange
moves. Separately, IBKR's
[third-party FAQ](https://www.interactivebrokers.com/docs/third-party-integrations/general-third-party-frequently-asked-questions)
states that receiving historical bars through the API requires the applicable
streaming Level 1 market-data subscription.

Therefore an empty result can be genuine. The defect is not that empty results
exist; it is that the current adapter cannot tell which empties are genuine.

## 5. Historical Error Semantics

### 5.1 Official codes do not provide a complete classifier

The current [IBKR error table](https://www.interactivebrokers.com/docs/tws-api/doc/error-handling/error-codes)
documents:

| Code | Published meaning relevant here |
|---|---|
| `162` | Generic historical market-data service error; the note is empty. |
| `165` | Historical service query message; its note mentions no data in the database. |
| `166` | Historical data unavailable for an expired contract. |
| `366` | Historical query was cancelled or not found for the ticker ID. |
| `2105` | Historical data farm disconnected. |
| `2106` | Historical data farm connected. |
| `2107` | Historical data farm inactive while unused; it should reconnect on demand. |
| `10089` | The user's market-data subscription does not include API use. |

Code 162 alone does not state whether a request was rate-limited, denied,
cancelled, unavailable, or failed for another reason. A future structured
outcome must correlate `reqId`, code, and message text, and it must retain an
unknown category. Message-text matching may improve diagnosis but must not be
treated as a stable provider protocol without tests and a fallback.

### 5.2 Installed `ib_insync` collapses request failure into empty

**OBSERVED-LOCAL-LIBRARY**, version 0.9.86:

- `ib_insync/ib.py` sets `RaiseRequestErrors = False`.
- Its own documentation defines `False` as silently returning an empty result
  and `True` as raising `RequestError`.
- `ib_insync/wrapper.py::error` treats code 162 as a non-warning error.
- For an active request with `RaiseRequestErrors=False`, it calls `_endReq`
  without an error object.
- It emits `errorEvent(reqId, errorCode, errorString, contract)` after handling
  the request.
- `ib_insync/client.py` separately throttles each `Client` instance at 45
  messages per second. That generic client throttle is not the historical
  small-bar 60/10 rule.

Thus the library receives error text, but the synchronous historical request
can still return an empty collection.

### 5.3 ArkScope's current price path loses the distinction

**OBSERVED-IN-REPO:**

1. `IBKRDataSource.fetch_historical_intraday` calls `reqHistoricalData`.
2. A per-chunk exception is caught, logged, and not returned to the caller.
3. The method returns a ticker key whose bar list may be empty.
4. `_fetch_rows_for_gaps` sees no IBKR rows and may invoke Massive fallback.
5. If the final local target date is still empty, post-write reconciliation
   reports `price_day_unresolved_after_fetch`.

The reconciliation proves a local before/after fact. It does not prove any of:

- IBKR had no trade;
- IBKR returned no data;
- IBKR rejected or paced the request;
- the account lacked entitlement;
- Massive was unavailable; or
- either provider supplied a stored row.

### 5.4 Existing strict-news precedent

**OBSERVED-IN-REPO:**
The earlier `IBKRDataSource.fetch_news_article_body_strict` temporarily set
`RaiseRequestErrors=True` and mapped news error 10172 to a typed exception.
The Slice A candidate now owns each news request and its callback errors
without changing the price client's global SDK policy. It preserves typed
10172, explicit denial, timeout, transport failure and completed-empty outcomes.

This proves the installed library can expose request failure. It does **not**
pre-approve copying that implementation into prices: historical bars have
different codes, retries, partial results, and multi-ticker effects. It is a
reference for a future reviewed structured-outcome slice.

## 6. Current User-Visible Truth Boundary

The price-truth rollout completed on 2026-07-31 establishes:

- `succeeded` only when every scanned ticker has no issue;
- `partial` when some, but not all, tickers remain unresolved or fail;
- `failed` when all scanned tickers have issues;
- a zero-bar target still empty after insertion receives
  `price_day_unresolved_after_fetch`;
- unresolved tickers do not advance per-ticker `last_success`;
- Settings receives bounded unresolved counts and ticker IDs; and
- the local Coverage surface remains the read-side authority for completeness.

This is the correct user contract even before upstream causes are classified:
the application says what it can prove and does not blame a provider without
evidence.

Production rollout has so far proved the resolved path: a previously empty LCID
target was naturally filled and the run correctly remained `succeeded`.
The first natural unresolved/partial production case has not yet occurred.

## 7. Other IBKR Request Families: Boundary Only

| Request family | What this reference can say | What it cannot say |
|---|---|---|
| `reqHistoricalData`, 15-minute bars | Current small-bar heading does not cover it; general API rate, availability, entitlement, and soft-load behavior remain relevant. | No numeric sustainable throughput or 60/10 bucket scope is established. |
| Historical bars, 30 seconds or less | The three small-bar pacing rules apply as published. | This file does not decide their scope across multiple connections. |
| `reqRealTimeBars`, 5-second bars | Current docs explicitly combine market-data-line limits with small-bar historical pacing. | It is not a substitute for ArkScope's completed 15-minute history. |
| Streaming `reqMktData` | General request-rate and market-data-line limits apply. | A streaming quote does not fill the historical 15-minute table. |
| `reqHistoricalTicks` | Current docs publish per-request and availability constraints. | No reviewed source establishes a shared or separate 60/10 bucket. |
| Historical news / news article bodies | Entitlement and result-shape rules exist; ArkScope has separate news handling. | No reviewed source establishes its relationship to price pacing. |
| Market scanner | Current docs publish scanner-specific result and active-scan limits; ArkScope exposes scanner methods in `data_sources/ibkr_source.py`. | No `src/` consumer was found. This reference does not decide whether to retain the capability or how scanner limits relate to price pacing. |
| Fundamentals / WSH | Outside this document. | No pacing-bucket claim is supported here. |

This table prevents a price-path conclusion from being silently promoted into
a universal IBKR rule.

## 8. Client IDs, Connections, And The Shared Lock

**DOCUMENTED, current and deprecated:** Current
[architecture documentation](https://www.interactivebrokers.com/docs/tws-api/doc/architecture/introduction)
allows up to 32 API clients on one TWS or IB Gateway instance. The deprecated
[connectivity documentation](https://interactivebrokers.github.io/tws-api/connection.html)
states the same ceiling and says that `clientId` distinguishes the clients.

**OBSERVED-IN-REPO:** ArkScope derives separate IDs for prices, news, options,
quotes, holdings, and other domains. This avoids client-ID collision and
improves diagnostics.

Neither fact establishes a throughput multiplier. The shared
`ibkr_gateway_lock` is an ArkScope coordination policy that serializes IBKR
operations to avoid concurrent request storms across threads and processes.
Its existence must not be cited as proof that Gateway accepts only one API
connection; it does not.

Before changing that policy, measure:

- lock wait and hold time;
- request duration and timeout distribution;
- error code plus sanitized message class;
- per-domain overlap;
- Gateway disconnects; and
- user-visible freshness.

Multiple databases, a load balancer, or more writer threads do not solve an
upstream request that returned no rows. Those architecture changes need their
own demonstrated bottleneck.

## 9. Design Consequences And Non-Decisions

### 9.1 Supported consequences

- Do not use the small-bar 60/10 rules to justify the 15-minute collector's
  cadence, lock, retry policy, or client-ID topology.
- Keep local post-fetch reconciliation as the truth authority even after
  provider errors become structured.
- A future provider outcome should distinguish at least:
  `returned_rows`, `empty_response`, `request_failed`, and
  `cause_unknown`; exact names require a separate spec.
- Correlate provider diagnostics to the request/ticker. A global log line is
  insufficient for per-ticker state.
- Preserve unknown when IBKR's code/message combination is not safely
  classified.
- Calendar-aware scheduling and pre-open reconciliation are product/efficiency
  decisions, not consequences of a 60/10 rule.

### 9.2 Not decided here

This reference does not authorize:

- changing the saved 600-minute cadence;
- removing or narrowing `ibkr_gateway_lock`;
- running IBKR price and news requests concurrently;
- enabling `RaiseRequestErrors=True` on the price source;
- parsing specific provider message strings into a final taxonomy;
- adding retries or dynamic rate adaptation;
- changing the completed-day or Coverage contracts;
- adding extended-hours storage/session semantics; or
- introducing more databases, a load balancer, or writer concurrency.

Each would change product or operational behavior and requires its own evidence
and reviewed design.

## 10. Unknowns Worth Measuring

Only measure these when they serve a product decision:

1. Which code/message classes occur on ArkScope's 15-minute requests in
   production?
2. For each class, does IBKR return no rows, partial rows, or raise?
3. How often does Massive fallback run, and which stored rows came from it?
4. What are the observed lock wait/hold distributions by IBKR domain?
5. Does a calendar-aware cadence reduce requests without delaying completed-day
   availability?
6. If concurrent IBKR domains are proposed, what changes in request latency,
   disconnects, and user-visible freshness under a controlled trial?

The per-connection scope of the small-bar 60/10 counter is not a blocking
unknown for the current 15-minute collector.

## 11. Sources And Reproduction Boundary

### 11.1 Primary IBKR sources

- [Current small-bar pacing page](https://www.interactivebrokers.com/docs/tws-api/doc/market-data-historical/historical-data-limitations/pacing-violations-for-small-bars-30-secs-or-less)
- [Deprecated historical limitations, including the one-minute-and-greater
  note](https://interactivebrokers.github.io/tws-api/historical_limitations.html)
- [Current general pacing introduction](https://www.interactivebrokers.com/docs/tws-api/doc/pacing-limitations/introduction)
- [Current pacing behavior](https://www.interactivebrokers.com/docs/tws-api/doc/pacing-limitations/pacing-behavior)
- [Current historical-bar request documentation](https://www.interactivebrokers.com/docs/tws-api/doc/market-data-historical/historical-bars/requesting-historical-bars)
- [Current historical bar sizes and durations](https://www.interactivebrokers.com/docs/tws-api/doc/market-data-historical/historical-bars/historical-bar-sizes)
- [Current historical step sizes](https://www.interactivebrokers.com/docs/tws-api/doc/market-data-historical/historical-bars/step-sizes)
- [Current maximum duration per bar size](https://www.interactivebrokers.com/docs/tws-api/doc/market-data-historical/historical-bars/max-duration-per-bar-size)
- [Current unavailable historical data](https://www.interactivebrokers.com/docs/tws-api/doc/market-data-historical/historical-data-limitations/unavailable-historical-data)
- [Current third-party FAQ, including API historical-bar subscription
  requirements](https://www.interactivebrokers.com/docs/third-party-integrations/general-third-party-frequently-asked-questions)
- [Current error codes](https://www.interactivebrokers.com/docs/tws-api/doc/error-handling/error-codes)
- [Current TWS API architecture introduction](https://www.interactivebrokers.com/docs/tws-api/doc/architecture/introduction)
- [Deprecated connectivity documentation](https://interactivebrokers.github.io/tws-api/connection.html)
- [Current market-scanner introduction](https://www.interactivebrokers.com/docs/tws-api/doc/market-scanner/introduction)

### 11.2 Local evidence inspected

- `data_sources/ibkr_source.py`
- `data_sources/ibkr_client_id.py`
- `src/market_data_direct.py`
- `src/prices_runtime.py`
- `src/ibkr_gateway_lock.py`
- installed `ib_insync` 0.9.86:
  `ib.py`, `wrapper.py`, and `client.py`

This rewrite deliberately excludes practitioner throughput claims. The prior
draft's secondary-source survey did not establish a controlled
multi-`clientId` measurement, and that question is not load-bearing for the
15-minute collector.

## 12. News Slice A Candidate (2026-10-04)

This section describes the isolated candidate, not production acceptance.
The [approved design](../superpowers/specs/2026-10-04-ibkr-news-reliability-design.md)
and [implementation plan](../superpowers/plans/2026-10-04-ibkr-news-reliability-slice-a.md)
own its scope. No price cadence, Gateway admission, schema or provider-selection
policy is changed implicitly.

### 12.1 Installed SDK Wait Inventory

**OBSERVED-LOCAL-LIBRARY:** inspected `ib_insync 0.9.86`, `ib.py`:

| SDK call | Installed behavior | Candidate news path |
| --- | --- | --- |
| `reqHistoricalNewsAsync` | Inner `asyncio.wait_for(future, 4)` returns `None` on expiry; changing synchronous `RequestTimeout` does not remove it. | Sends low-level `reqHistoricalNews`, owns the future and waits up to the lesser of headline timeout and remaining job budget. |
| `reqNewsArticleAsync` | Returns an unbounded future; no inner four-second wait. | Owns the body future with a finite body/job bound. |
| `reqNewsProvidersAsync` | Returns an unbounded future. | Bounded by the remaining job budget. |
| `qualifyContractsAsync` / `reqContractDetailsAsync` | Gathers unbounded contract-detail futures. | Bounded by the remaining job budget; retires outstanding owned requests. |
| `connectAsync` | Default four-second connection/initialization waits; zero means no SDK timeout. | Preserves the configured connection timeout and wraps the entire initialization in the remaining job bound. |
| `reqMatchingSymbolsAsync`, `requestFAAsync` | Other inner four-second waits exist. | Not used by this news collection; unchanged. |
| `reqMarketRuleAsync` | Inner one-second wait returns `None` on expiry. | Not used by this news collection; unchanged. |

**OBSERVED-IN-REPO:** headline/body request IDs are fresh per attempt. On expiry
the candidate cancels its local future, removes SDK containers and suppresses
late frames for retired IDs until connection teardown. Historical news has no
matching cancellation request exposed here: it does not call
`cancelHistoricalData` or claim to cancel server work. Final connection teardown
and the news-only process supervisor bound stuck initialization/cleanup too.

No `ib_async` dependency migration is included. Replacing the SDK is not this
batch's timeout fix.

### 12.2 Settings And Time Budget

Settings are one profile-owned JSON value, read once for each job. Authorized
Settings saves affect subsequent jobs; GET does not persist defaults or contact
Gateway. Numeric controls and manual feed checkboxes use the same validated API.

| Setting | Default | Allowed values |
| --- | --- | --- |
| Initial headline batch | 50 | Integer 1..300; zero is invalid; expand to 300 only when the first page leaves a coverage gap (section 12.5) |
| Headline timeout | 30 seconds | Integer 1..3600 |
| Body timeout | 10 seconds | Integer 1..3600 |
| Additional retries | 1 | Integer 0..10; 0 disables retries |
| Retry delay | 2 seconds | 0..3600; 0 removes backoff, not pacing |
| Request interval | 0.5 seconds | 0.5..3600; conservative local floor, not a proven historical-news quota |
| Whole-job deadline | 3600 seconds | Integer 1..86400 |
| Feeds | Follow discovery | `null` follows discovered feeds; explicit selection is retained even if unavailable; `[]` defers collection |

The first attempt to fetch a fresh headline's body is ordinary work. It uses its
own timeout and the remaining whole-job budget, with a five-second cleanup
reserve. It is not blocked by the worst-case budget for later headlines.
Immediate retries and per-feed fallback do reserve later headline attempts.
That optional deadline also bounds reconnect, qualification and pacing, not
only the final request wait. First attempts retain the ordinary job deadline.
Durable pending bodies are drained after fresh headline collection. Unattempted
bodies stay pending; selected-feed filtering does not rewrite entitlement.

All-off records a deferred trigger, not a successful empty collection, and does
not advance cursors or alter pending bodies. Feed silence does not automatically
disable it or establish a subscription problem. The parent watchdog terminates
only its owned worker group and waits a bounded additional cleanup interval.
Empty discovery is not completed-empty news: it fails coverage without advancing
the cursor. A run with no completed headline scope or committed useful work is
failed, not partial. Useful partial work remains partial, with a failed durable
audit and no last-success marker.

### 12.3 Measurement And Remaining Evidence Limits

**OBSERVED-LOCAL-INVESTIGATION:** the private 80-query seven-day matrix had
median 10.994s, nearest-rank p95 13.822s, maximum 22.562s; recent body probes
completed within 0.395s. These are investigation observations, not promises for
every production request. At 183 x 11s, headline-only work is roughly 34 minutes.
Short cursor windows may be faster; retries, bodies and incomplete cursors may
make it slower. Price work can be deferred while the shared Gateway lock is held.

Diagnostics separate completed-empty, timeout, denial and useful partial data.
Completed latency samples exclude censored timeouts; combined requests are not
attributed as individual feed measurements. Unknown values remain unmeasured.
After a killed worker or an unmeasured terminal failure, commit acknowledgments
are lower bounds, not exact final totals. Invalid final diagnostics cannot discard
previously validated acknowledgments. Up to 25 failure examples are retained; raw article text, article/account
IDs, credentials and arbitrary exception messages are excluded. Normal-size
target is 32 KiB, with a 512 KiB parse ceiling; it is not a daily storage quota.

Provider date-window behavior remains an evidence limit. IBKR historical-news
timestamps follow the UTC policy and limits in 12.4/12.5. Malformed or materially
future-dated rows prevent a coverage claim and cursor advancement; valid partial rows can still be
saved. A missing timezone alone is not a coverage failure. Timeout does not prove
missing entitlement.
Metadata prefix parsing, A-to-ticker associations, sentiment, title-less news and
Broad Tape remain Slice B or separately reviewed work.

After review and an agreed backend restart, observe three ordinary news jobs and
the next price job: per-ticker waits, whole runtime, Gateway occupancy, partial
coverage and price due-to-start delay. Without due/start evidence that delay is
unknown. Frequent rounds above 30 minutes may justify later batching/concurrency
research only after news pacing review. Gateway admission redesign follows the
already-planned acceptance work; changing SQLite engines does not solve this lock.

### 12.4 Historical News Timestamp Policy (2026-10-04 Review Correction)

**OBSERVED-LOCAL-REVIEW (Opus):** all 10 sampled historical-news timestamps lacked
a timezone, including `2026-10-02 14:23:00.0`. The installed `ib_insync 0.9.86`
parser returns a naive `datetime` for this wire format. The deployed `f8ee8ca9`
runtime already interpreted naive news times as UTC and persisted `...Z`.
Opus matched 11 same-title IBKR/Massive/Finnhub news pairs since 2026-09-20
(`polygon` is the retained source ID for Massive):
10 had a zero-hour difference; one had a minus-one-hour difference. These are
review-supplied observations, not new production queries made for this fix.

Slice A therefore retains UTC as the IBKR historical-news interpretation:

- Assign UTC to a parseable naive publication time; convert explicitly zoned
  times to UTC. Never use the operator machine's local timezone or substitute
  collection time for publication time.
- Normalize IBKR query bounds to UTC while retaining compact wire formatting.
  Diagnostics retain both UTC query bounds and observed date bounds. Section
  12.5 supersedes the original lower-bound rejection and fixed 300-row request.
  The initial 14-day target is unchanged.
- Persist normalized `published_at` with `Z`, matching existing normalized news
  and cursors. Do not rewrite stored data or change REST-provider timestamp rules.
- Missing timezone alone does not set `ibkr_news_range_unverified`. Malformed
  timestamps or times beyond the upper bound plus five seconds still do, even alongside valid rows; useful
  partial data may be saved, but cursor/last-success do not advance. Timeouts,
  missing completion and `hasMore` coverage barriers remain separate and intact.

**LIMITS:** 10 raw timestamps and 11 cross-source matches do not establish a
universal provider timezone guarantee or identical publication clocks for every
feed/date. The minus-one-hour pair is unexplained and is not evidence to apply an
automatic offset. Verified coverage means the response satisfies the worker's
completion/range checks under this documented UTC policy, not independent
verification of the source's timestamp provenance. A future read-only drift
diagnostic may inform review; this batch adds no monitor or automatic data repair.

Offline regressions exercise the actual wire decoder through the normalized
worker and a temporary DB, including a previously stored `Z` cursor. Valid naive
times advance cursor/last-success; malformed and materially future times retain
the old frontier. The review mutation reinstating naive-as-unverified must fail
normally within its outer test deadline, not hang.

### 12.5 Older Tails, Adaptive Result Limits And Duplicate Writes (2026-10-05)

**OBSERVED-LOCAL-REVIEW:** one bounded AAPL query returned 300 headlines:
294 before the requested cursor, one equal to it, five after it; none malformed
or after the end. The old lower-bound rejection froze progress. This establishes
an observed newest-N response shape, not that every provider always ignores dates.
[IBKR's request documentation](https://www.interactivebrokers.com/docs/tws-api/doc/news/historical-news-headlines/requesting-historical-news)
specifies a 1..300 result cap and says both date bounds cannot be applied together.
It does not establish universal chronological delivery or exhaustive feed coverage.
Keep the measured compact wire format; do not silently switch formats or infer
coverage from request parameters alone.

- `headline_initial_results` defaults to 50, configurable as an integer 1..300
  in Settings. Zero is invalid. A completed page that does not reach the cursor
  expands once to 300 using the same bounds and provider set. That fresh coverage
  expansion is ordinary work under the job deadline, not an optional retry.
- A completed/exhausted page (`hasMore=false`) is covered. A truncated page needs
  parseable, newest-to-oldest timestamps and a tail at/before the cursor. Check
  the actual response before sorting, deduplicating or filtering. An unordered
  truncated combined response cannot prove every feed is covered from one old row.
- A 300-row gap remains incomplete. Existing per-feed fallback can resolve it
  only if each selected feed independently proves coverage, within its optional
  budget. Missing end markers, timeouts and malformed/future times remain barriers.
- Count earlier rows separately; they are not range errors. Keep them in memory
  for coverage, then drop strictly-before-cursor rows before the writer. Preserve
  equal-time rows: a different article ID may share the cursor's timestamp.
- A five-second upper-bound allowance covers small clock/serialization skew.
  Later timestamps are counted but not written: even a failed run must not plant
  a future article that could contaminate a subsequent `MAX(published_at)` cursor.
- Dedupe overlapping responses by provider/article ID. Identical already-stored
  IBKR headlines do not rewrite metadata, relations or search documents. A new
  identity key, changed metadata, new ticker relation or incoming body still takes
  the existing conflict/merge path. Pending body recovery remains independent;
  stored terminal bodies are not fetched again. REST-provider behavior is unchanged.
- `returned_rows` measures downloaded headline rows, including overlap; body
  completions are counted separately. `articles_seen` measures writer candidates.
  Per-ticker `requested_results`, `before_cursor_count`,
  `older_rows_skipped` and `duplicate_rows_skipped` explain the reduction. A small
  first query can still receive old rows; zero duplicate network traffic is not
  promised, nor is 50 followed by 300 a resumable pagination protocol.

Diagnostic symbols are authorized by the caller-owned job scope, including
`BRK B`, not a fixed ticker spelling. No trusted scope means ticker entries are
omitted. Invalid individual ticker/feed/failure entries are omitted and counted;
invalid envelopes still fail closed. Omission counters survive re-sanitization
without double counting. Historical job reads use the current read-only local
universe: removed symbols or unavailable authority omit rows, not safe totals.

**Rollout:** leave formal master unchanged until review and an agreed cutover.
Wait for active work, stop the old App/backend, merge/build/check, then start the
new backend in the same maintenance window. Never run an old parent against new
worker/native code for hours. No Gateway restart, schema migration, cursor reset
or failure clearing is needed. Three normal news runs must retain diagnostics
and update last-success on covered scopes; cursor moves when a newer headline
exists, not merely because wall time passed. Record actual downloaded rows,
writer candidates, retries and lock duration before claiming improved coverage.

Rollback also needs a settings check: saving the new Settings object persists
`headline_initial_results`, which the prior version's strict parser rejects.
Defaults-only GET does not persist that key. Keep the pre-cutover settings
snapshot; if a rollback needs it, restore the affected settings only with operator
approval. No compatibility shim, automatic key deletion or database restore is
introduced here.
