# SA Financial Source Tables Implementation Plan

Issuer labels in these examples are fictional; historical decisions and verification criteria are unchanged.

> For agentic workers: use superpowers:executing-plans. Use RED/GREEN tests
> for each task; review the frozen whole branch once before merge.

Goal: store trustworthy financial displays independently of metric mappings,
and reserve the parser circuit for verified previously successful page scopes.

Architecture: immutable bodies remain in the existing observation table. Pure
diagnostic helpers qualify display periods and compare stored snapshots. Native
admission supplies bounded history evidence; the extension applies typed failure
categories, preserves resume intent, and displays successful receipt diagnostics.

Tech stack: Python, SQLite, existing Firefox extension JavaScript and pytest/Node.

Spec: `docs/superpowers/specs/2026-10-02-sa-financial-source-table-design.md`.

## Global Constraints

- Start at reviewed `c72ae477`; do not cherry-pick the standalone resume proposal.
- No push, production DB writes/migrations, dependency changes or runtime restart.
- Preserve accepted-body hashes, strict identity/controls/units/loading checks,
  acquisition ownership, authentication, cooldowns and cancellation.
- Layers 2/3, new ETF mappings and comment-scan changes are design/follow-up only.
- One full backend run on the final candidate, no verification artifacts in Git.

## Review Focus

- Retained snapshots cannot reconstruct every recapture event or arbitrary ties.
- Ambiguous source labels must not become unique deterministic metric inputs.
- Prior success must match ticker/report/view/currency, not an arbitrary flag.
- Missing review flags preserve old pending intent but do not waive fresh validation.
- Receipt-cache failure must not erase the fact of a committed financial capture.

## Task 1: Source Admission And Period Qualification

Files: `src/sa/company_data.py`, new `src/sa/company_table_diagnostics.py`,
`tests/test_sa_company_data.py`, `tests/test_sa_company_duplicate_presentation.py`,
new `tests/test_sa_financial_source_tables.py`.

Produces: unchanged canonical bodies for accepted input; pure period/display
qualifications; generic lossless adjacent-duplicate provenance.

- [x] RED: test missing ordinary anchors, isolated fiscal-label gaps, repeated
  quarterly cadence, exact duplicate headers and conflicting/repeated rows.
- [x] GREEN: separate cadence/number/units failures, preserve source rows and
  qualify unknown durations outside the hash. Generalize exactly-two adjacent
  raw-equal rows while keeping QXCA annual/quarterly hashes byte-identical.
- [x] Verify: run the source, QXCA and metric-reader regressions; commit.

## Task 2: DB-Derived Structural Deltas

Files: `src/sa/company_store.py`, `src/tools/sa_company_tools.py`,
`src/sa/company_table_diagnostics.py`, `tests/test_sa_financial_source_tables.py`.

Consumes: normalized bodies and pure qualifications from task 1.
Produces: `previous_observation_id`, `structural_changes`, `period_qualification`
in financial receipt/read envelopes, without schema migration or hashed fields.

- [x] RED: a second capture adds/removes/reorders rows and remains pinnable;
  identical recapture has no structural change; DB reads reproduce the delta
  without a browser cache. Test ordering/ties and transactional failure.
- [x] GREEN: compare and save in one write transaction; compare retained prior
  bodies on read-only connections; leave company-research schema behavior alone.
- [x] Verify: store, tool pagination, metric-reader and company-research tests;
  commit. The readonly stored-observation differential runs at the final freeze.

## Task 3: Native History And Typed Parser Circuit

Files: `src/sa/company_collector.py`, `src/sa_native_host.py`,
`extensions/sa_alpha_picks/acquisition_client.js`, `background.js`,
`company_refresh.js`, `popup_company_refresh.js`, related collector/acquisition
and refresh fault/popup tests.

Consumes: scoped, validated DB capture history and typed capture failures.
Produces: native-bound `financial_history`, typed per-scope failure records and
successful receipt diagnostics in the existing financial status UI.

- [x] RED: three previously successful page failures pause, first-time/page
  and all value/unit/cadence failures do not; reject mismatched/forged history.
- [x] RED: resume preserves missing/false review flags and deadlines, retains
  explicitly held records, and fresh failure still quarantines correctly.
- [x] GREEN: carry native evidence through admission; classify errors by stage;
  preserve queues and confirmed saves; show first-fill rejection counts and
  inspectable deltas without a new dashboard or DB table.
- [x] Verify: settings threshold 0, success reset, reload, access/cooldown,
  owner/generation/cancellation, receipt-cache failure and popup tests; commit.

## Task 4: Freeze And Review

- [x] Register operator `.env` test-isolation follow-up in current priorities.
- [x] Run readonly differential against every existing financial observation,
  including all six QXCQ/QXCR annual captures; explain any hash difference.
- [x] Run complete backend suite in the shared upgraded Python environment,
  plus changed frontend/extension checks and both repository hygiene gates.
- [x] Freeze commit, obtain one independent branch review, resolve material
  findings with RED/GREEN tests, then hand to user/Opus. Do not merge/reload.
- [x] Recheck actual QXCE/QXCF/QXCA receipts readonly; distinguish unverified
  live outcomes from offline regression results.

### Acceptance Record

- Frozen runtime: `db0cc5cf88017bd744724482177e5d7b933eebfe`.
- Shared-environment complete backend run: 14,714 passed, 41 skipped, zero
  failures in 3,019.08 seconds. One existing deprecated-model test warning.
- Whole-branch review found two material receipt/cache issues; both were
  reproduced RED and corrected GREEN before the final runtime freeze. The
  superseded partial full run is not counted as acceptance.
- All 1,086 retained financial bodies and IDs match reconstructed display
  input, including six QXCQ/QXCR annual scopes. No production writes or migrations.
- Changed extension syntax, narrow popup rendering, and current-tree/history
  hygiene checks pass. Verification outputs stay outside Git.
- Live audit still shows only old QXCE/QXCF quarterly receipts, no annual or
  QXCA cash-flow receipts. The operator's two button actions remain unconfirmed;
  offline acceptance does not claim live repair completion.
- Keep the branch/worktree for user/Opus review. No merge, push, App restart,
  extension reload, old-worktree cleanup or production-state mutation.
