# SA Market News Publication Contract

Status: `3cedbc43` (1a) is deployed with schema v10. Time correctness remains
unaccepted: Taipei-midnight observations disproved its Eastern relative-day
assumption. The [relative-day follow-up](../maintenance/SA_NEWS_RELATIVE_DAY_20261013.md)
is a separate review candidate; schedules remain enabled. The
[corrective time-contract design](../superpowers/specs/2026-10-12-sa-time-semantics-design.md)
is approved in phases. No historical correction or body collection is authorized.

## Capture And Storage

- List evidence comes from a dedicated date element or complete metadata line,
  never a headline, ticker link or arbitrary substring. `NOW` is not a date.
- Card clocks and absolute/date-only labels use `America/New_York`. Relative
  labels combine the observation's **browser-local calendar date** (Today, or
  subtract one calendar day for Yesterday) with an **Eastern wall clock**.
  Never convert the entire timestamp using the browser zone or subtract 24h
  from the observation. This mixed contract is live-verified in Taipei only;
  western-zone tests are synthetic, not proof of SA's display behavior there.
  A future result stays unknown even in an unverified browser zone.
  `published_timezone` records the clock zone; raw
  `publication_browser_timezone` records the relative-calendar context.
  A yearless date uses the nearest nonfuture year, then validates the weekday.
  Invalid, ambiguous, future or unrecognized evidence must remain unknown;
  timestamp future validation is enforced at capture and native normalization
  in 1a. It does not clamp a future clock or move it to another day.
- `published_at` is an exact instant or null. `published_date` is a calendar day
  or null. Precision is `timestamp`, `date`, or `unknown`; provenance is
  `card_time`, `card_date`, `detail_time`, or `unknown`. Unmigrated observations
  retain `legacy` provenance in reader projections, not a false verification.
- A verified offset-bearing article metadata timestamp outranks list evidence.
  A legacy producer cannot replace new evidence. Malformed explicit detail
  evidence rejects the save instead of erasing a previously known time.
- News detail admits scoped header time, head `article:published_time` with
  matching canonical/og identity, and NewsArticle `datePublished` with its own
  matching URL identity. Recommendations, comments and `dateModified` are not
  publication evidence. All eligible instants must agree; otherwise publication
  is null and the scraper reports bounded `publication_reason` diagnostics.
  These reasons are not persisted as new native fields in 1a. A missing or
  conflicting new observation does not erase an existing good time.
- Rolling-news cards may show last-update time while detail metadata gives
  original publication. Their different minutes are not a conflict between
  detail witnesses; detail keeps precedence. Only comparable original-release
  card/detail pairs are suitable for minute-agreement acceptance.
- The SA store owner upgrades v9 to v10 atomically, adding nullable fields only.
  Old timestamps, bodies, raw data, identifiers, links and FTS rows are retained.
  No historical date is corrected as part of migration.
- `published_window_start/end` are internal calendar-day bounds, with an
  exclusive upper end and DST-aware length. They are not publication times.

## Read Contract

| Reader | Date-only / unknown handling |
| --- | --- |
| `SACaptureBackend.query_sa_market_news`, recent IDs | Sort by known instant or day-window start, capture order only for wholly unknown rows; expose precision separately. |
| Detail candidates and incident interval queries | Include date-only rows whose possible publication interval overlaps the requested interval. Never substitute fetched time for a missing publication time. Body presence is independent of precision. |
| `sa_tools.get_sa_feed`, list/search tools | Identical overlap filtering for search and pagination; date facets use the local calendar date. Unknown rows cannot establish membership in a publication-time window. |
| `sa_digest_tools` | Same overlap rule and precision fields; uncertain time remains visible to the model. |
| `lifecycle_investigation.news` | Identical SQL/Python ordering for paginated mixed-precision results; search/read retain date, precision, source and zone. Reobservation timestamps do not invalidate a research candidate. |
| Investigation source journal, findings, history/API/App | Preserve semantic date precision through source capture, citations and history. Date-only history is displayed with time unknown. |
| `/sa/feed`, `/sa/market-news`, DAL | Pass through the common evidence contract; no independent timezone inference. |
| Tool registry, OpenAI/Anthropic adapters, Claude MCP bridge | Existing public-JSON serialization preserves evidence fields. Descriptions identify date precision. No new tools, harness changes or remote calls. |
| `sa_market_news_health` | Collection freshness stays separate. Exact publication freshness is not fabricated; date-only and unknown totals are exposed separately. |
| `sa_market_news_density` | Only exact instants enter intraday publication density; no fallback to fetched time. |
| `NewsView` | Exact time, date with time unknown, and wholly unknown publication are distinct; desktop/mobile in both languages. |
| Recovery extension / service | A date-only card proves the start boundary only when its entire day is before that boundary. Unknown evidence cannot certify completion. |

The normalized non-SA news contract is unchanged. Alpha Picks retains its
separate article-date contract. Read-only readers remain compatible with v9
without triggering a migration.

## Bounded Recovery

The immutable manifest and authorized interval remain unchanged. Discovery is
checkpointed through the existing native/API checkpoint action, using a strict
alternative request shape. The store owner atomically adds discovered targets
to progress; navigation paths and interval membership come from the capture
store, not the browser. Progress is bounded to 10,000 discovered IDs.

Each pass still has at most 60 list scrolls, 600 seconds of list discovery and
80 body attempts. Resume reads current body presence, skips saved bodies and
source-confirmed unavailable items, and prioritizes untouched targets before
failed retries. All owned tabs are closed by the existing finally path.
Unreached coverage or remaining bodies leaves an incident running/resumable,
not complete. Popup shows remaining bodies and incomplete interval coverage.

Discovery may have to revisit the list if its previous pass did not reach the
boundary. This change does not guarantee progress through a gap larger than
the list cap, silently extend the approved scope, or bypass the normal UI.
Such a gap remains explicitly unresolved. Recorded-failure repair keeps its
existing terminal retryable-result behavior.

## Historical Preview

**Paused:** the 492-row preview and 269-body campaign are not valid repair
plans for the timezone incident. The current preview skips most non-null
timestamps and trusts raw browser-zone metadata. Do not apply its output or
start the body campaign; regenerate after the corrective contract is reviewed.

`python -m src.sa.news_publication_preview --db PATH` opens SQLite with
`mode=ro` and `query_only`. It never calls the schema owner and has no apply
option. It emits IDs, original fields and hashes, proposed evidence, body
presence, and reasons; no article titles or bodies are written to the report.

The replacement repair must use a proven card-bound observation and historical
browser calendar for relative labels, then resolve its clock in New York.
The original browser/Taipei calendar base was correct for verified legacy
relative cards; reinterpret the retained wall clock, not its UTC instant, in
New York. Do not add a fixed 12h/24h shift, trust a later overwritten label, or
infer the old browser zone from the current host. First/last capture on the
same proven browser-local day is usable only if it establishes the label's
observation day. The 4,770 unproven anchors stay unknown. The paused preview
implementation still needs this replacement; its existing output is not an
authorized repair. Ambiguous/DST clocks are not guessed. Every proposal has
`write_authorized=false`.

Affected 1a card-only rows still on the list can be corrected by ordinary
reobservation after the reviewed follow-up deploys. Other rows belong in the
new historical preview, not a direct database update.

Before any correction or missing-body campaign: separately approve exact
IDs and before/after values, recheck row hashes and body presence, skip changed
rows and existing bodies, and use normal owner writes. No campaign starts
automatically with this candidate.

## Deployment And Rollback

The v10 migration and integrated rollout are complete. Existing values were
preserved; rollout success did not certify their timezone semantics. The next
corrective deployment needs independent review and an agreed idle
window with WAL-safe backup, native/backend and extension coordination. Do not
rerun the old migration as a data repair or start historical correction/body
collection merely because the service is healthy. Phase 1a has no migration;
phase 1b reserves its schema version separately from the native-ID proposal.

Old list/detail payloads remain accepted by the new native code. The old
backend cannot be assumed writable against v10, and old recovery code does
not understand durable discovery progress. Inspect schema and active repair
state before any operator-approved rollback. Never drop columns, clear jobs,
or restore the entire database automatically.
