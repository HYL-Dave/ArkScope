# SA Financial Source Tables

Issuer labels in these examples are fictional; historical decisions and verification criteria are unchanged.

Status: approved by user and Opus on 2026-10-02, including the DB-derived
diagnostics and parser-resume amendments below. Base: the reviewed QXCA/Sol
combination, `c72ae477`. Implementation requires a separate review before merge.

## Goal And Scope

Keep trustworthy source tables available even when their rows or fiscal display
labels differ from ordinary-company assumptions. Deterministic tools must not
interpret missing, ambiguous, or unqualified facts as reliable calculation inputs.

The first implementation batch changes capture admission, change diagnostics,
and the financial parser circuit. Layers 2 and 3 are interface/design work only.
ETF fixtures, additional mappings, automatic retry redesign, and large Alpha
Picks comment scans are separate follow-ups, not prerequisites for every capture.

One active design, focused regression tests, one full suite on the final frozen
implementation candidate, and one independent review are sufficient. Do not
repeat a full suite for an unchanged commit or add verification output to Git.

## Verified Starting Point

- `src/sa/company_data.py` already stores all extracted rows and display cells,
  not just the 13 mapped metrics. It is not an HTML archive.
- Capture admission currently requires ordinary-company anchor rows, prohibits
  most repeated labels, and requires every annual header gap to be >= 11 months.
- `src/sa/company_store.py` rejects a changed row/column-kind fingerprint under
  the same extractor version. This mixes business-data variation with page drift.
- The extension counts several undifferentiated rejection codes toward its
  parser circuit, including first-time failures and structure changes.
- SA automatic growth, ROA, and ROE already stop at
  `exact_period_identity_unavailable`; keep that protection.
- Existing display snapshots are immutable content-addressed bodies. Their
  row mappings and calculated metrics are separate reading concerns.

The preferred approach is to separate source admission from metric qualification.
More ticker exceptions would keep the coupling; LLM-only interpretation would
make unattended calculations nondeterministic. Neither is the default solution.

## Layer 1: Trustworthy Source Tables

### Admission And Identity

Keep strict validation of ticker identity across URL/title/heading, statement,
requested versus observed period, Absolute view, sort order, currency, footer
units, header identity/order, column counts, and recognizable numerical notation.
Reject incomplete/busy, authentication, access-restricted, and malformed tables.
A table needs at least one numeric value. Missing-value markers remain explicit;
they are not zero. Do not infer successful loading from anchor-row presence.

Move `_ANCHORS` out of write admission. Absence of an ordinary-company metric
does not invalidate an otherwise structurally trustworthy source table. Existing
readers must continue returning `metric_missing` or `label_ambiguous` rather than
falling back to another row or provider.

### Source Variation And Diagnostics

Keep `structure_sha256` as an observation descriptor, not an equality gate
against the previous table. A valid changed table becomes a new observation.
Never change an existing body, ID, pinned read, or the extractor's `layout_id`
just to approve new business data.

Before saving, compare against the latest stored observation for the same
provider ticker, statement, view, and currency. Return `previous_observation_id`
and a structured change diagnostic: added/removed rows identified by section,
label and occurrence; reordered rows; column-kind additions/removals; and unit
or scale changes. Distinguish these from numerical updates. First capture has
no baseline; identical recapture has no structural change.
Determine the baseline and save the new observation in the same existing write
transaction. A failed capture cannot replace a baseline or publish a success delta.

Persist the diagnostic in the existing extension scope-record JSON alongside
the successful receipt, outside the hashed financial body. Show the changed
scope and summary in the existing financial diagnostics/status view; permit
inspection of the full delta there. Do not build another health dashboard,
evidence directory, or SQL table. A diagnostic persistence/display failure must
be visible without falsely undoing a confirmed financial save.

The browser record is only a receipt cache. App and AI readers recompute the
structural delta from the current and preceding stored observation in the DB;
they must not depend on Firefox local storage. This describes adjacent retained
snapshots, not a complete acquisition-event history: identical recaptures do not
create a second body, and an old body can later be captured again. Label the
comparison basis, retain pinned body identity, and do not invent missing events.

### Annual Headers: Proposed Acceptance Rule

Header spacing is an admission signal, not financial-period identity. In
particular, QXCR's stored Mar 2019 revenue matches twelve-month results, not its
three-month transition filing. Balance-sheet columns are point-in-time values.

1. Always require unique complete labels and chronological month ordering.
   Reject the same month label twice, not the same calendar year twice.
2. Ordinary gaps >= 11 months remain accepted, including QXCP Jan/Dec headers.
3. Accept shorter gaps when the sequence has an annual-spaced gap and no two
   consecutive short gaps. This admits isolated QXCQ/QXCR transitions and multiple
   separated irregularities without a hard one-transition-per-company limit.
4. Reject a repeated quarterly cadence, consecutive short gaps, or a multi-date
   sequence containing only short gaps as `sa_company_annual_periods_unrecognized`.
   A single dated column gives no cadence evidence; the observed control and
   existing structural checks govern admission, not an invented duration.
5. Report the short-gap column pairs as unconfirmed display cadence. All SA
   columns without exact period evidence remain duration-unverified, not only
   the anomalous pair. Do not assign 3/6/12 months from adjacent end labels.

This rule cannot distinguish every mixed financial history from a mislabeled
view using headers alone. Its conservative rejected cases require scope review,
not a claim that the source definitely supplied quarterly data. Further true
samples can refine it. Do not turn this heuristic into calculation eligibility.

QXCR evidence: [company announcement](https://www.sec.gov/Archives/edgar/data/1600033/000160003319000037/q12019earningsrelease.htm).
The twelve-month revenue is 267.656 million USD; the transition period is 66.141
million USD. The stored SA figure is 267.7 million USD.

### Repeated Rows

Within one section only, coalesce an occurrence group of exactly two adjacent
data rows with identical raw labels and every raw value identical. Preserve both original row indices
and `source_occurrence_count=2`, using the QXCA representation already reviewed.
This is lossless display deduplication, not summation or accounting equivalence.

Do not coalesce equal parsed numbers with different raw strings, rows separated
by a section marker, nonadjacent rows, conflicting values, or any group of three
or more occurrences. Preserve those data rows individually and in source order;
retain their occurrence/source positions. A conflicting repeat is not malformed
merely because the name is the same. Existing metric readers must report an
ambiguous match. Do not infer detail/subtotal semantics from font weight, label,
or coincidentally equal rounded values.

The general rule replaces the QXCA-only label predicate; valid QXCA captures must
retain their existing body and hash exactly. Previously accepted ordinary rows
receive no new optional fields merely to implement provenance.

### Hashes, Qualifications, And Existing Data

Do not rewrite, remove, backfill, or migrate existing observations. With unchanged
previously accepted capture input, canonical body and observation ID must remain
byte-identical. Successful admission of previously rejected input is a deliberate
behavior change, not a hash-compatibility exception for old accepted snapshots.

Period/cadence qualifications belong in the returned read/receipt envelope,
derived from display evidence, not new fields in every hashed column. Unknown
duration is the default for legacy and new SA captures lacking period evidence.
The read envelope must not claim that `kind=annual` proves a twelve-month period.

Native receipts remain within the browser's transport bound. Oversized diagnostics
may return an explicit summary with full counts and a pinned `get_sa_company_data`
read descriptor; that read uses adjacent retained snapshots, not invented capture
events. DB diagnostics remain complete. Normal-size receipts remain unchanged.
See [native messaging limits](https://developer.mozilla.org/en-US/docs/Mozilla/Add-ons/WebExtensions/Native_messaging#app_side).

After a confirmed save, cache recovery retries receipt bookkeeping, not the page.
Preserve the original attempt/success time and queue intent. A pending in-memory
receipt remains visible with a cache warning until browser storage accepts it;
the DB observation remains the durable authority even if the worker is lost.

Differential acceptance must compare all existing financial observations against
their stored bodies/IDs, not merely compare two parsers that both reject QXCQ/QXCR.
Explain every exception separately. Do not copy complete HTML or private profile
settings into test fixtures or Git.

### Parser Circuit

Use distinct rejection categories: page identity/control/header/skeleton errors,
table-value/unit errors, annual-cadence review, and operational/store failures.
Do not infer the category by matching the broad word `layout` alone. A numeric
notation, unit, missing-anchor, or row-variation issue is scope-local, not page drift.

Count only page-level failures for scopes with verifiable prior successful
financial captures. Check the same ticker/statement/view/currency; successes in
another report or in company-research datasets do not qualify. An unreadable
history is unknown, not proof of prior success. Carry this bounded fact from the
native admission/receipt boundary rather than accepting an arbitrary client flag.

Keep the Settings threshold (default 3 distinct tickers per statement/view,
0 disables this parser auto-pause), successful-scope resets, and existing
generation/cancellation rules. First-time failures, annual-cadence rejection,
and normal structure changes do not accumulate circuit evidence. They remain
visible and, on rejection, quarantined/dequeued without delaying other scopes.

Prior-success-only detection intentionally does not auto-pause a brand-new
universe on parser failures. Display first-fill rejection counts prominently so
the operator can intervene. Do not add extra control-page fetches in this batch.
Authentication, human verification, rate limiting, shared acquisition ownership,
and the operator's cancellation protections remain independent and unchanged.

Parser resume uses these categories rather than retroactively classifying old
error strings. Respect explicit `review_required=true`; a legacy record with no
such field is unheld. Preserve the pending queue, retry deadlines, prior successes,
and intent, except for already held scopes. Test both an absent field and an
explicit false flag. A subsequent failure is classified by the new capture path.
The isolated `95bf70a9` proposal is not deployed separately.

## Layers 2 And 3: Design Only

Layer 2 uses reviewed mappings scoped by provider, instrument/report features,
section/label, and occurrence semantics, with raw row/column provenance and
versioned mapping evidence. SA classifications, Massive reference instrument
types, and industry classifications are candidate evidence, not interchangeable
authorities. Unknown/conflicting types remain explicit. Retain existing reviewed
mappings where applicable; missing, ambiguous, and unreviewed mappings do not guess.

Layer 3 checks currency/scale/per-share exceptions, point-in-time versus duration
facts, exact period identity, overlapping periods, accounting definition, and
revision basis appropriate to the requested calculation. A display value may be
readable without being comparable. LLM interpretation may propose a mapping or
explanation but cannot promote unverified input into a qualified numeric fact.

QXCW/QXCX availability is per instrument/report/view, not a universal ETF rule.
Actual loaded-source absence must be distinguished from loading/authentication
failure. Collect table-only actual annual/quarterly samples and absence evidence
before defining availability or additional fund metrics. The AI research/new
data-tool work follows this same contract; no LLM dependency is added to extraction.

## Acceptance And Deployment

- Actual QXCA Annual/Quarterly and QXCP header fixtures continue to pass. Preserve
  QXCA provenance and test raw inequality and malformed tables independently.
- Reconstruct all six QXCQ/QXCR stored annual captures: accept the displays, retain
  stored values/hashes, and leave duration unverified. Do not relabel as 3/6 months.
- Adding/removing/reordering a row on second capture saves a new ID and reports
  its exact delta; same-input recapture keeps the ID. Old pinned reads stay intact.
- Three previously successful scopes with page-level failures pause; three
  never-successful scopes do not. Same-ticker repeats cannot fill the threshold.
- Numeric/unit/cadence issues do not fill the circuit. A success resets the
  appropriate streak; threshold 0, reload, cancellation, and restrictions work.
- Repeated quarterly headers in Annual are rejected. QXCP duplicate calendar
  years, isolated QXCQ/QXCR gaps, reverse order, and exact duplicate labels are tested.
- Conflicting/nonadjacent/triple duplicate labels remain readable as source rows
  but ambiguous for deterministic metric extraction; no numeric aggregation occurs.
- Run the stored-observation differential read-only and the complete backend
  suite in the actual shared environment on the final implementation head. Run
  the changed extension worker/popup regressions; no private old SDK overlay.
  Isolate private `.env` credentials as well as databases. The existing route
  persistence test can otherwise select the operator's API key and incorrectly
  exercise the intentional Sonnet API-admission block rather than persistence.

Obtain user/Opus design approval before implementation. Review the resulting
candidate once before merge. Schedule an extension reload with the user because
the circuit and diagnostics change JS; backend restart is needed only for paths
actually loaded by the running backend. Do not reset queues or rewrite failures
directly. Verify fresh live receipts after the operator resumes acquisition.

Current QXCA/Sol recovery is separate: browser-local state, not just the shared
collector DB, establishes parser pause and pending scopes. Resume preserves
quarantined scopes. Missing/due reuses an existing pending queue and honors
retry deadlines; it is not a guaranteed immediate QXCA retry. Use existing
operator-selected single-page capture if two QXCA receipts must be verified
immediately; do not force-refresh the entire universe or silently clear review flags.

Order: source-admission batch before the first due refresh; then large-thread
recent-comment timeout investigation; then Layers 2/3 with AI research-tool access.
No agent push, production DB edits, package changes, or unrequested restart.

Follow-up: make suite-wide test isolation prevent collection/runtime reads of
the operator's `config/.env`, independently of where pytest is launched. Route
persistence tests must not select real API credentials. Explicit temporary
env-file fixtures remain allowed.
