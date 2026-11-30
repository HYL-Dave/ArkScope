# SA Timezone Incident Audit

> Portfolio case identifiers are fictional. Historical counts and operational timestamps are unchanged. Do not use example identifiers to select live records.

Status: independently confirmed, October 12, 2026. Investigation only; no
production code, database, settings or schedules changed. The deployed
`4de519c1` operational checks do not establish publication-time correctness.
The earlier 492-row correction preview and 269-body campaign are paused and
must be regenerated after the time contract is corrected.

## Direct Source Evidence

Existing authenticated Chrome was used, without login, API replay, comment
expansion or a repair job. Two news pages were opened in one temporary tab,
then that tab was closed. One existing 9500129 tab was ordinarily reloaded;
only its own `comment_maps` and `comments` responses were read. No raw response,
body, author, header, cookie or token was saved by these probes. Matching text
was used in memory against the already retained private pilot.

### Market News

| News ID | Stored card evidence | Independent detail metadata | Result |
| --- | --- | --- | --- |
| 4652039 | `Today, 7:59 AM`; observed `2026-10-12T12:04:31Z`; stored `2026-10-11T23:59:00Z`, zone `Asia/Taipei` | `article:published_time=2026-10-12T07:59:10-04:00`; NewsArticle `datePublished=2026-10-12T11:59:10.000Z` | The card clock is Eastern, not Taipei. Stored time is 12 hours and 10 seconds early; the extra seconds reflect card precision. |
| 4650038 | Retained card line `Sun, Oct 4`; publication missing | `article:published_time=2026-10-04T12:10:25-04:00`; NewsArticle `datePublished=2026-10-04T16:10:25.000Z` | The displayed date is October 4 Eastern, while the same instant is October 5 at 00:10 in Taipei. Date-only evidence also disproves the browser-zone assumption. |

Both Chrome observations reported `Asia/Taipei`. No `<time>` was present in
these observation snapshots; the explicit-offset evidence came from article
metadata and agreeing JSON-LD, not an invented `<time datetime>` witness.
These snapshots do not establish whether a later hydrated page adds `<time>`.
The current detail parser does not consume either metadata source, so the fix
must cover identity-scoped metadata as well as the existing `<time>` path.

The live witnesses are daylight-saving dates. They establish the current
Eastern display interpretation; winter conversion must use IANA rules, with
separate winter fixtures, not assume that every historical row is four hours
from UTC or twelve hours from Taipei.

### Comments

The passive response contained 1,120 index rows and 51 content objects. Twenty-
five content objects over 40 characters matched uniquely by full normalized
text in the retained pilot; the remaining 26 were not used. Each pilot row then
matched exactly one formal row by full text and author, **without comparing
dates**. All 25 index/content `createdOn` values agreed, and all 25 formal
timestamps were the Eastern wall minute incorrectly tagged as UTC.

| Native ID | Retained formal comment ID | Source createdOn | Stored comment_date |
| --- | --- | --- | --- |
| 103363604 | `73a2c069a8b9d7f837f4` | `2026-08-24T09:50:07.000-04:00` | `2026-08-24T09:50:00+00:00` |
| 103370175 | `c21367a7294d189f3024` | `2026-08-25T09:38:04.000-04:00` | `2026-08-25T09:38:00+00:00` |

The second row is the previously inspected folded reply under the August 24
root. Its correct source instant is `2026-08-25T13:38:04Z`. This is a diagnostic
comparison, not permission to bind native IDs in production. The live DOM had
not materialized comment rows at the sampling point; the DOM date evidence is
the earlier retained pilot and the user's screenshots, not a fresh DOM sample.
Neither IDs nor thread relations were changed.

## Reproducible Database Cohorts

Read-only SQLite transaction at `2026-10-12T12:15:17Z`, schema v10:

- News: 46,866 rows; 20,173 `Today` plus 24,043 `Yesterday` labels = **44,216
  suspect wall-clock rows**. This is an exposure cohort, not an approved repair
  count. The 24-row increase relative to Opus's 46,842/44,192 snapshot is
  consistent with continued collection; the snapshots are not identical.
- Remaining labels: 794 Now, 1,855 empty, one date-only. Genuine Now is an
  observation-relative instant; false headline/ticker Now remains a separate
  A/B historical defect. Do not shift the entire table by a constant offset.
- All 74 v10 publication records currently say `timestamp/card_time` with
  `Asia/Taipei`; none has `detail_time`. Precision alone does not verify a zone.
- Relative-label anchor categories: 73 raw card-bound observations; 39,373
  with fetch/update on the same Eastern day; **4,770 with unproven observation
  date**. These counts still precede label-conflict, future-time, DST and
  historical-source-policy checks; they are not correction eligibility counts.
- June first-fetch cohort: 5,640 Today/Yesterday rows, median stored lag 732.20
  minutes; 5,289 in [12,13) hours. September: 5,420, median 735.08 minutes;
  4,969 in [12,13) hours. There are respectively four/two negative lags, which
  also warn against treating overwritten labels and first-fetch time as one
  observation. This exact cohort does **not** reproduce the reported 98%.
- Since rollout at 10:45Z, only 35 rows were newly first-fetched in this snapshot:
  34 Today and one Now. Stored median lag 731.53 minutes; interpreting those
  34 clocks as Eastern gives median 12.03 minutes, 33 within 0-34 minutes and
  all 34 within 0-35. Reobserved records are not newly inserted records.
- Comments: 50,557 total. `comment_date >= 2026-09-01` gives 2,719; first fetch
  since September gives 5,038, including historical backfill. Both have minimum
  lag 240.733 minutes and zero below four hours; the largest sub-day bin is
  four to five hours. Neither definition reproduces the reported 3,040, so
  retain the explicit denominators rather than reuse that number.
- Calendar fields: 422/422 article publication values, 122/122 pick dates and
  66/66 non-null closed dates have date-only ISO shape. Shape alone does not
  establish source correctness.

## Code Causes And Other Fields

| Location | Finding |
| --- | --- |
| `scrape_market_news.js:68,110,122,147` | Browser IANA zone, local day and `setHours` determine a source timestamp. Timestamp branch lacks an observation-time future guard. |
| `scrape_comments.js:101,143,281,333` | Synthetic identity includes parsed date; text dates become naive wall clocks. Offset-bearing `datetime` is converted to browser-local time and loses its offset, a distinct bug from text-date parsing. |
| `comment_capture.js:12` | Naive `Date.parse` uses the browser zone for the recent 30-day classification. |
| `sa_capture_backend.py:141,300,1325`; `sa_capture_store.py:60` | Native code tags naive dates UTC, date participates in identity matching, and COALESCE preserves an existing non-null comment date. Rescanning alone will not reliably repair it. |
| `news_publication.py:38,83,119` | Supplied zone is validated syntactically, not against a source policy; old non-null values project as timestamps. A later unknown/date cannot invalidate a bad older timestamp. |
| `news_publication_preview.py:49,67` | Existing preview skips most non-null timestamps and prefers raw browser-zone metadata. It is not a valid repair planner for this incident. |
| `scrape_detail.js:84` | Exact detail timestamp preserves its offset, but attaches browser-zone provenance. Article `published_date` truncates the raw datetime before source-calendar conversion. |
| `scrape_articles_list.js:35`; `scrape.js:112` | Article lists extract calendar labels; picks normalize date-only labels without UTC conversion. Keep pick/close dates as business dates, not instants. |

A local reproduction of `2026-08-25T09:38:00` gives `01:38Z` in JS under Taipei,
`09:38Z` through native naive-as-UTC, and `13:38Z` as Eastern. Thus the browser
cutoff and stored-query cutoff can disagree by eight hours, and neither is the
correct event instant. Do not globally change `canon_ts` to Eastern: it also
handles genuine internal UTC timestamps.

Alpha Picks article-date derivation needs a boundary fixture and a source
metadata witness before classifying existing article dates as wrong. Picks'
plain calendar dates do not show the same UTC conversion path. No blanket
timezone correction is justified for either collection.

## Downstream Inventory

| Reader or decision | Impact and proposed boundary |
| --- | --- |
| Backend market-news query/recent IDs, incident detail candidates (`sa_capture_backend.py:900-1087`) | Wrong recent-window membership and recovery targets; preserve unknown/date-only handling explicitly. |
| News density and auto cadence (`sa_market_news_density.py`, background schedule) | Events assigned to the wrong Eastern intraday bucket. Derived density needs a versioned rebuild, not offsetting an aggregate. |
| News health (`sa_market_news_health.py`) | Latest-publication age and 24h/7d counts wrong; collection success/fetched freshness remain a separate claim. |
| Recovery service plus `background.js:2340` | Wrong interval overlap and start-boundary evidence. Existing manifests/receipts are immutable history; regenerate proposed repairs. |
| SA feed/search, digest, lifecycle investigation (`sa_tools.py`, `sa_digest_tools.py`, `lifecycle_investigation/news.py`) | Wrong filtering, date facets, chronology and citations; propagate time quality along with precision. |
| Comment research windows/mentions/signals (`sa_tools.py:277,386,575`; `sa_digest_tools.py:519`) | Wrong 1-90 day populations and ordering. Correcting time must preserve comment-row references and not trigger paid reanalysis. |
| Article detail/paging (`sa/article_reader.py`) | Date affects order and semantic snapshot fingerprint; a real correction invalidates a cursor once, not on every observation. Preserve immutable research history. |
| API/DAL/MCP/agent bridges (`api/routes/seeking_alpha.py`, existing tool adapters) | They expose the same wrong values, not independent evidence. Strict transport shapes must change together. |
| App (`News.tsx:505`, `timeDisplay.ts`) | SA news currently slices ISO text without a zone. Use an explicit display convention for valid instants and separate date/unknown states. A formatter cannot repair an incorrect stored instant. |
| Recent comment control policy (`comment_capture.js`, `sa/comment_scope.py`) | Wrong 30-day classification and deferred control decisions. Unknown time must not prove a thread is old or complete. JS/Python `date_basis` currently has a fixed old literal. |
| Article acquisition eligibility (`sa/article_body_recovery.py`) | Calendar publication/pick dates drive association and priority. Audit separately; do not apply an hourly shift. |
| Native incremental proposal `40a240bc` | Offset-aware native time versus DOM wall time cannot be compared as strings; remove timestamp-based count-credit assignment in Stage 1. |

Collector monotonic durations, Gateway behavior, authentication and ownership
release are not shown to be defective by this incident. Keep their previously
accepted reliability results separate from source-time correctness.

## Evidence And Next Gate

Private evidence directory:
`<maintenance-root>/sa-timezone-audit-20261012`.

| File | SHA-256 |
| --- | --- |
| `observe-times.cjs` | `af0b5cbc7dec3d195249de53bf93a5fb0905add6795ba9af7bb94baf4ca6cea2` |
| `news-1791807085266.json` | `049599a5330a619ccc97b6252df9497a6cd6ba5f8a0949e439b084ed0f7fe372` |
| `comments-1791807113455.json` | `b70036dd40223a340d95fb440b0a39f3d185204a15eb0a1bebe12299f110b1b5` |
| `audit-db.py` | `96a8958c24c18c88e57154bbed1843ea523d69e05478d9896812348e7c16bc7f` |
| `db-audit-20261012T121518Z.json` | `71da574f1bff6cf0a84d8bb90553e9e15360aff55cc63a8ab33c9bba8d5d055b` |

The database audit uses `mode=ro`, `query_only`, one read transaction and no
store-owner imports. Its six diagnostic self-checks cover summer, winter,
nonexistent clock, repeated clock, future time and relative-day conversion.
They validate the audit calculation, **not an implemented product fix**.

Documentation verification: 150 repository/suite-hygiene tests passed through
`tests/offline_runner.py` with isolated state, sequentially; tracked/history
hygiene, whitespace checks and 28 local document links passed. No full product
regression or frontend build was run for this documentation-only change.

Review the [source time management design](../superpowers/specs/2026-10-12-sa-time-semantics-design.md)
before implementation. No historical row-level apply plan or body campaign
is approved by these measurements. Routine collection is still running under
the deployed parser; no schedule was silently paused or changed.
