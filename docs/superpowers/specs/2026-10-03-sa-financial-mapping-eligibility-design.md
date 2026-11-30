# SA Financial Mapping And Calculation Eligibility

Issuer labels in these examples are fictional; historical decisions and verification criteria are unchanged.

Status: approved by the user following Opus review of `b8ab00cc` on October 3.
Base: `3335f923`. Implementation follows the comment-reliability batch.
No runtime change, production migration, provider request or deployment is authorized
by this document. Source-table and comment-rollout live acceptance remains separate.

## Intent And Boundaries

Use captured company data without making an LLM interpret every cell, while
retaining the complete source table for research. A readable value is not
automatically an applicable metric or a comparable calculation input.

Extend the existing financial readers, not a new financial warehouse, SEC research
system or per-ticker table template. Keep one design, focused regressions and one
independent review per implementation batch. Do not repeat unchanged full suites
or commit verification artifacts, whole HTML, screenshots or private configuration.

Out of scope: new paid acquisition, automatic filing research, an arbitrary mapping
editor, LLM-promoted facts, fund-specific ratios, MCP transport, article classification,
retention cleanup, changed collection cadence or a forced universe refresh.
Confirmed source absence also stays out of this delivery: no new check table,
API, Settings control or queue suppression without a real loaded-page sample.

The alternatives are more ticker-specific admission exceptions, or LLM-only
extraction. Neither fixes deterministic tool access. Prefer the existing immutable
source tables plus reviewed read-time mappings and calculation-specific checks.

## Existing Flows And Samples

- [Source store](../../../src/sa/company_store.py) already provides immutable
  observation IDs, read-only reopening and DB-derived structural diagnostics.
- [Source mappings](../../../src/fundamentals/source_comparison.py) cover 13 inputs,
  matching labels exactly. They do not currently qualify instrument applicability.
- [Adapters](../../../src/fundamentals/adapters.py),
  [read service](../../../src/fundamentals/read_service.py) and
  [common metrics](../../../src/fundamentals/common_metrics.py) supply the shared
  financial result. Four SA same-column ratios exist; growth/ROA/ROE already stop
  without exact period identity. Most other SA metrics remain unreviewed.
- `get_sa_company_data`, `get_fundamentals_analysis` and `compare_financial_sources`
  already have registry, API-agent and subscription-driver paths. Extend their
  contracts and reducers together; registration alone is not end-to-end acceptance.
- [Financial worker](../../../extensions/sa_alpha_picks/company_refresh.js) owns
  browser queue intent. [Collector](../../../src/sa/company_collector.py) owns
  shared admission, native failure backoff and stored-observation verification.

Actual table-only fixtures and read-only production readback establish:

| Sample | Source Contents | Interpretation Boundary |
| --- | --- | --- |
| QXCA annual / quarterly cash flow | 36 / 34 retained rows, 11 columns; repeated dividend display rows retain source positions. | The duplicate display is not a summed financial fact. |
| QXCW annual cash flow | One Supplemental Items / Change In Net Working Capital row, 11 columns. | Available supplementary data, not a complete ordinary-company cash-flow statement. |
| QXCW quarterly cash flow | The same row, one Mar 2026 column, raw `0.0`. | Not source absence; zero provenance is unconfirmed. |
| QXCX annual / quarterly cash flow | The same supplementary row, 11 columns each. Quarterly March/September zeros alternate with other amounts. | A fill-value explanation is a hypothesis, not verified provider derivation. |
| QXCP / QXCQ / QXCR annual headers | Jan/Dec pairs and isolated short display gaps. | Preserve accepted displays; adjacent labels do not prove period length. |

QXCA annual was captured on October 3 at 03:36:18.906 UTC. All six cash-flow
scopes now have production observations, and the actual stored-only research tool
read every page using pinned observation IDs: 22 pages, 804 cells. This completes
source capture/readback acceptance, not metric or calculation qualification.

## Layer 2: Reviewed Values

### Instrument Evidence

Keep `operating_company`, `investment_fund`, `other` and `unknown` distinct, with
resolved/unconfirmed/conflicting evidence status. Banking/insurance/REIT features
are separate from security type; an ETF label alone does not establish every
legal/accounting property. Do not classify from row count, missing anchors or an LLM.

Reuse retained SA labels, Massive reference security types, issuer declarations
and independently qualified listing evidence. Record provider, issuer/security
identifier when known, evidence reference, observation date and effective interval
for each assertion. Different sources remain separately inspectable. No network
lookup, store creation/migration or lifecycle investigation is triggered by a
stored read; an existing store's read-only interface can supply retained evidence.
An observation date does not manufacture an effective date. Unknown temporal
coverage cannot qualify older columns or resolve a conflict by choosing a source.

The later [SEC/legacy lifecycle retirement](2026-09-27-sa-fd-financial-data-and-sec-retirement-design.md#dependency-for-later-seclifecycle-retirement)
must retain the independent Massive reference check and its existing nullable
`security_type` (provider `type`). Preserve provider/ticker, issuer CIK/FIGI when
known, source reference, retrieval time and any independently established effective
interval. Unknown dates/types remain unknown. Keep a neutral retained-evidence
reader available after legacy owners retire; a financial read must not trigger an
investigation or request a new reference response to replace missing evidence.

Missing/conflicting identity is explicit. Never bind an old observation to a new
issuer solely because its ticker matches. Existing bodies do not retain CIK/issuer
identity, so unsupported historical bindings remain unconfirmed, not backfilled.
Keep permanent exclusion intent and accepted lifecycle transitions unchanged.

For QXCW, separate conversion on 2025-12-20 from expected first trading under the
new structure on 2025-12-22. Evidence does not prove that every displayed financial
column changed accounting basis. Cross-boundary calculations remain blocked until
the particular inputs are shown comparable; do not split or rewrite raw tables.
See [Invesco's annual report](https://www.invesco.com/content/dam/invesco/corporate/en/pdfs/reports/2025-annual-report.pdf)
and [issuer announcement](https://www.prnewswire.com/news-releases/invesco-qqq-shareholders-vote-to-approve-modernization-302646935.html).

### Mapping Rules And Provenance

Use a small versioned mapping definition beside the existing `METRICS`, with
provider, statement, reviewed instrument/report features, section, exact label,
unit kind, semantic basis and fixture/review reference. No fuzzy matching,
position-only selection, automatic aliases or provider mixing.

Audit the existing 13 mappings and the commonly used debt, equity, shares, capex
and FCF candidates in the first Layer 2 batch. The retained tables already provide
real samples; no new acquisition or complete per-instrument census is required.
Use representative table-only fixtures to review identity, section, meaning, sign,
unit and ambiguity before activation. A candidate can remain unreviewed after this
audit; coverage alone is not approval. EBITDA/bank-specific additions can follow.
Funds receive no new financial metric mapping in the first delivery.

Read-only profiling at 2026-10-03 03:44 UTC checked all 1,098 financial observation
hashes and selected the latest annual USD scope for each ticker/statement; there
were no tied latest observations. Each statement has 181 non-QXCW/QXCX scopes.
That group is not 181 verified operating companies: instrument evidence still
qualifies each mapping independently. QXCW/QXCX are counted separately by ticker.
The numeric count uses the newest dated annual column, not TTM; zero is numeric.

| Statement / Section | Exact Candidate Label | Present / 181 | Numeric / 181 | Review Boundary |
| --- | --- | ---: | ---: | --- |
| Balance / Supplemental Items | Total Debt | 181 | 181 | Debt composition, not total liabilities. |
| Balance / Stockholders' Equity | Total Equity | 181 | 181 | Distinct from common equity. |
| Balance / Common Equity | Total Common Equity | 181 | 181 | Do not substitute for total equity. |
| Balance / Supplemental Items | Total Common Shares Outstanding | 181 | 181 | Point-in-time shares, not EPS weighted-average shares. |
| Balance / Supplemental Items | Net Debt | 181 | 181 | Separate provider-defined input, not an automatic debt alias. |
| Cash flow / Cash Flow From Investing Activities | Capital Expenditure | 176 | 172 | Confirm displayed sign and unit; missing is not zero. |
| Cash flow / Supplemental Items | Net Capital Expenditure | 176 | 172 | Not automatically interchangeable with gross capex. |
| Cash flow / Supplemental Items | Levered Free Cash Flow | 176 | 176 | Preserve provider definition; not generic FCF. |
| Cash flow / Supplemental Items | Unlevered Free Cash Flow | 176 | 176 | Not an alias for levered FCF. |
| Cash flow / Supplemental Items | Free Cash Flow / Share | 181 | 181 | Per-share amount, not total FCF. |

None of these exact section/label pairs repeats within a selected source scope.
This does not validate semantic equivalence or a mapping against other sections.
Existing labels also vary by legitimate section: Total Revenues occurs under
Revenues (169) or Revenue (12); Total Assets under Long-Term Assets (169) or Other
Assets (12); Total Liabilities under Long-Term Liabilities (171), Liabilities (7)
or Other Liabilities (3). Review these variants rather than invent a fixed bank
template. CFO minus capex and any newly derived ratio belong to Layer 3, not a
label alias. Leave uncertain FCF definitions blocked instead of manufacturing a
common metric to make the audit look complete.

Each mapped value identifies its observation, retained row index, section, label,
occurrence, original source indices where retained, and column index/label. Legacy
unique rows have a known retained index, not an invented original DOM position.
Duplicate display rows coalesced by Layer 1 retain both source positions; remaining
multiple semantic matches are `label_ambiguous`, never summed or selected by order.

Mapping outcomes distinguish `value`, `metric_missing`, `label_ambiguous`,
`mapping_not_reviewed`, `not_applicable`, `instrument_type_unconfirmed` and
`instrument_type_conflict`, alongside existing cell/unit/invalid-value reasons.
Applicability, match status and calculation eligibility are separate fields: a
matched raw cell can remain visible even when its metric is blocked.

For verified funds, ordinary-company CFO/investing/financing/FCF semantics are
`not_applicable` under this mapping set, not proof that the source omitted data.
Leave fund-specific semantics unreviewed. A missing investing subtotal is not
an acquisition error. Unknown type cannot authorize a fund or company-specific rule.

Preserve raw `0.0` as a numeric value and `-`/N/A as missing markers. No automatic
zero-as-missing conversion or zero-as-fill classification. Raw display access stays
available even when provenance is unconfirmed and no numeric tool can use it.

### Retained Source Coverage, Without Absence Machinery

Use the existing stored-reader coverage projection keyed by provider ticker,
statement, view and currency. App/tools read the same DB-derived observations;
native and extension continue using their existing verified receipts/admission.
Firefox storage holds queue intent, not an independent financial interpretation.

Keep retained table presence/age, actual row/column counts, supplementary-only
coverage, metric applicability/match status and last acquisition outcome separate.
A missing retained capture does not prove that SA provides no data. A sparse table,
raw zero, load failure, authentication error or broad `view_unsupported` cannot
establish absence. A later failure must not erase readable historical values.

There is no confirmed absent-source sample in this delivery. Do not add a
`sa_company_scope_checks` table, new scope-status API, absence recheck setting,
inactive detector or queue suppression. Revisit a source-not-provided contract only
after the first real fully loaded absence page supplies an exact, testable signal.
Future availability must join the existing shared admission, not a browser-only
override; that later design is not an unused subsystem to build now.

QXCW/QXCX's one-row tables remain available with limited supplementary coverage,
not acquisition errors or no-source receipts. Keep normal refresh cadence, existing
review holds/backoff, access pauses, schedules and explicit queue intent unchanged.
Metric inapplicability or an unreviewed map never suppresses source capture.

## Layer 3: Calculation Qualification

Keep source origin as `filing_verified`, `provider_derived_verified` or
`origin_unconfirmed`, with evidence references per input/column. A provider label,
regular quarterly cadence or a repeated zero does not verify derivation. SEC form
patterns are background evidence, not an acquisition switch or proof of a cell's origin.
See the [QXCW](https://data.sec.gov/submissions/CIK0001067839.json) and
[QXCX](https://data.sec.gov/submissions/CIK0000884394.json) issuer indexes.

Eligibility is per calculation: `qualified`, `blocked` or `not_applicable`, with
all applicable reason codes and pinned input references. Do not assign a table-wide
boolean that qualifies every metric. Review mappings and calculation semantics
together; a parsed amount is not automatically admitted to arithmetic.

- Same-display-column ratios require reviewed applicability/mappings, matching
  observation/column, compatible units/currency and the existing denominator rules.
  Ordinary-company ratios may remain descriptive provider-display arithmetic;
  label that basis, not filing-verified economics or cross-period comparability.
- Growth, annualization, ROA/ROE and period sums additionally require verified start
  and end dates, duration versus point-in-time semantics, non-overlapping coverage,
  consistent accounting/issuer basis and compatible revision evidence. Preserve
  existing SA blocks when this evidence is missing. Annual controls, month ends and
  adjacent fiscal labels never manufacture dates or twelve-month durations.
- Per-share exceptions, shares versus money, scale, sign and rounding remain
  explicit. No liabilities-as-debt, missing capex as zero, currency conversion or
  EBITDA reconstruction without a separately reviewed rule.
- Fund data do not mix with operating-company metrics. QXCW/QXCX supplemental zeros
  remain `origin_unconfirmed` and unusable for new financial calculations. No fund
  ratio or filler heuristic is added. Cross-reorganization inputs require evidence
  of comparability, not just matching ticker/currency.
- Source comparisons may describe rounded display differences with limitations;
  they do not certify interchangeable inputs. No cell-level SA/FD fallback or paid
  request is introduced by a mapping, coverage or eligibility gap.

Ineligible numeric metric fields remain null, with actionable reasons and raw
references. An LLM may explain a table or propose a future rule; it cannot upgrade
origin, mapping approval, applicability or period evidence through a tool argument.
Unknown/conflicting type blocks type-specific trusted calculations. Audit the effect
on the four existing ratios read-only before deployment; do not promise every
previous descriptive result remains a qualified financial metric.

## Interfaces And Implementation Batches

Extend `FinancialValue`, statement provenance and coverage using the existing
contracts/adapters/read service. Do not add a second financial result schema.
`get_sa_company_data` remains a paginated, stored-only raw reader; its observation
ID pins source bytes, not an immutable interpretation under every future policy.
Expose current qualifications/retained coverage outside the hashed body.

`get_fundamentals_analysis` supplies mapped values, typed gaps and calculation
eligibility; `compare_financial_sources` uses the same reviewed map. `read_id`
includes applied mapping/calculation versions and qualification evidence identities,
not evaluation times or unrelated status-check timestamps. Changed relevant evidence
returns `financial_read_changed` for a pinned derived read; old raw IDs still reopen.

Update the existing App financial views, native receipt/status contract, registry,
OpenAI/Anthropic API adapters, Codex/Claude subscription drivers, serializers and
compressors in the owning batch. Truncation cannot remove blocking reasons while
leaving a number looking qualified. Large raw results retain pinned pagination.
All default reads stay local-only and never instantiate an acquisition owner.

1. Layer 2 batch: audit/review the existing 13 mappings and common debt, equity,
   shares, capex and FCF candidates, with provenance, instrument evidence and
   existing retained-coverage/tool delivery. No new fund metrics, guessed dates,
   absence infrastructure or acquisition queue integration.
2. Layer 3 batch: reviewed calculation predicates and common tool/UI delivery;
   keep unsupported exact-period computations blocked. New mappings/evidence
   acquisition can follow in narrower batches, not as a prerequisite census.

Write an implementation plan only after this design is approved. Each candidate
gets focused contract/regression coverage, one complete suite in the real shared
environment on its final head, and independent review before merge. Do not install
old SDK overlays or use operator `.env`/credentials in offline tests.
This batch does not require a source-absence schema change. Any separately needed
schema change, extension reload or backend restart requires operator agreement.
Preserve source bodies, routes and queue intent;
no direct production edits, failure cleanup, forced refresh or agent push.

## Acceptance Matrix

- Actual QXCA/QXCP/QXCQ/QXCR/QXCW/QXCX table-only fixtures preserve source hashes and raw
  provenance. QXCW quarterly is a numeric zero/limited table, never no-source.
- Section collisions, conflicting/nonadjacent/triple repeated labels and unreviewed
  aliases cannot produce a guessed mapped value; QXCA coalesced rows retain both positions.
- Missing type, conflicting types, ticker reuse and a dated QXCW reorganization
  block unsupported bindings/calculations without deleting readable source values.
- Fund-only applicability, missing retained capture, absent metrics, missing cells,
  mapping not reviewed and loading failure remain distinct through all four tool
  channels. Sparse or failed captures cannot be recast as confirmed source absence.
- No new absence table/API/Settings/detector or queue suppression is introduced;
  schedules, review holds, backoff and normal sparse-table capture remain unchanged.
- Debt/equity/shares/capex/FCF samples cover section variants, displayed signs,
  unit exceptions and separate provider definitions. Coverage alone never activates
  a map, substitutes liabilities for debt or treats per-share FCF as total FCF.
- Independent security-type/source/identity/time evidence remains available to the
  common reader when the later SEC/legacy lifecycle owners retire; missing evidence
  stays unconfirmed without new provider calls or ticker-only issuer binding.
- Same-column reviewed arithmetic retains precision limitations; incompatible units,
  unknown dates, fund zeros, overlapping/revised periods and cross-identity inputs
  remain blocked. No false FCF/debt/growth fallback or surprise paid call.
- Raw and common reads use read-only transactions, do not migrate/write, and preserve
  pinned identities across pagination; relevant qualification changes invalidate read IDs.
- Actual tool dispatch, output budgets/compression and the existing App views retain
  source references and every calculation blocker, not just catalog registration.
- Read-only qualification differential on retained observations explains every
  changed mapped/derived result. Raw body/observation hashes remain unchanged.

LLM article Entry/Exit/Related proposals remain the next separately reviewed SA
feature after these data/tool boundaries; they do not alter accepted portfolio links.
