# SA Holding Periods Stage 1 Implementation Plan

> Portfolio case identifiers are fictional. Historical counts and operational timestamps are unchanged. Do not use example identifiers to select live records.

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Establish evidence-backed Alpha Picks holding periods, meaningful article roles/focus, and bounded read contracts without activating new acquisition schedules.

**Architecture:** Admit weight-validated Current plus valid positive Closed evidence into one capture-store-owned baseline/current projection and change-only events. Reconstruct historical periods from retained dates, preserving source and observation limits. Reuse existing tranche IDs, profile identity authority, article links and collector fencing; expose one paginated read contract, not a new external MCP server.

**Tech Stack:** Existing Python/SQLite owners, dataclasses, zoneinfo, pytest/offline runner; Firefox extension JavaScript and existing browser fixtures; existing TypeScript/i18n consumers. No new dependencies or model calls.

**Spec:** [Approved holding-period acquisition design](../specs/2026-10-14-sa-holding-period-acquisition-design.md), reviewed at `c9a950fac07cd6d5797796aa8700ea3135e97d53`; [source evidence](../../maintenance/SA_HOLDING_PERIOD_EVIDENCE_20261014.md).

Status: approved at `06915ec9`; the offline candidate and review corrections are
recorded in the [implementation receipt](../../maintenance/SA_HOLDING_PERIOD_STAGE1_IMPLEMENTATION_20261015.md).
The weight-rule limitation and QXAO/QXAM authority gap remain qualifications.
No deployment approval. Production base is
`9dcb59a629135ac36f5cf73faa80b41b731d6b02`, capture schema v11. This
document allocates v12 to Stage 1 only if that remains the next owner migration
when implementation starts; inspect/rebase first if another reviewed owner change
lands. Native-comment stages must use a later version, not independently claim v12.

## Global Constraints

- No production writes/settings changes, push, Gateway operation, cleanup, deployment or live browser capture from executing this plan's offline tasks.
- The user-selected `comment_max_article_age_days=0` is the current baseline; 283 archives and private cold backups remain unchanged.
- Keep lineage IDs, article IDs, local comment IDs, references, frozen comment-date inputs, article bodies and comment/event times unchanged.
- Paired observations: same collector task/generation; page times at most five minutes apart; admitted within two configured portfolio intervals, four hours at the proposed two-hour default.
- Current requires decimal percentage-point sum within 0.1 of 100, finite/non-null/nonnegative weights and zero skipped data rows. Scheduled rows at 0.00% are admitted; minimum weight is diagnostic, not a threshold. This is empirical admission, not proven traversal.
- Closed rows are positive evidence only; missing rows do not undo sales. A stale/rejected pair or unresolved identity cannot establish a full exit. Any remaining Current tranche means trim, not full exit.
- A genuine re-entry starts a new period; the same ticker never revives an old period. Weight-only changes create no holding event.
- One baseline plus change events, not a full immutable snapshot every two hours. Reconstruct supported historical intervals with source `portfolio_dates_reconstructed`, date precision and actual observation time; only unsupported/conflicting history stays unresolved.
- Fixed-rule focus among accepted same-period substantial articles, with existing manual links authoritative. No focus approval workflow.
- Default article body remains 2,000 characters. Default bounded read envelopes must remain <=8,000 characters with at least 256 characters of tested headroom.
- Stage 1 does not implement native comment JSON, cadence/health migration, inactivity demotion, archive recovery, feature extraction, retention or news Auto.
- Any later live verification, owner migration or correction of existing production links requires a reviewed preview and an agreed maintenance window.

## Review Focus

1. A nominally successful scrape may omit rows: test decimal thresholds, both early-skip paths and an unseen-small-weight counterexample; weight sums never replace positive exit evidence (Tasks 1-2).
2. Bootstrap contains trims, overlapping tranches, genuine QXAK re-entry and QXAO/QXAM aliases: reconstruct supported periods without inventing point-in-time knowledge or merging unsupported identities (Tasks 1, 6).
3. Owner switches, identity changes and newer list writes can race a pair admission: no stale event, cross-security merge or duplicate replay (Tasks 1-2).
4. A newer article can be a notice/webinar or have only a title ticker; user links and active older discussions must not be silently replaced or disabled (Task 3).
5. A no-change rescan must not break research paging, but a semantic correction must; long role/timeline data must fit real adapter/MCP envelopes (Tasks 4-5).

## Scope and Source Map

Current capture writes each tab in `SACaptureBackend.apply_sa_refresh`; `scrape.js`
returns an array, without skipped-row diagnostics. `_handle_refresh` assigns the
storage snapshot time. `sa_refresh_meta.ok` alone therefore cannot admit a pair.
The new model is an additional admitted projection, not a reinterpretation of
every legacy row as a historical snapshot.

Current reconciliation emits entry/exit only, although links allow update. Its
read CTE converts update to related. The frontend role union also lacks update.
`article_acquisition_scope._context` has a separate ticker-based expansion;
Stage 1 reports the proposed period-specific scope but does not switch scheduling
to it. Stage 3 replaces that expansion when the full cadence policy activates.
This separation must be tested: correcting link roles must not incidentally
change current acquisition decisions before that reviewed switch.

| Unit | Files / responsibility |
| --- | --- |
| New pure contract/reducer | `src/sa/portfolio_observation.py`, `src/sa/holding_periods.py` |
| New owner operations | `src/sa/holding_period_store.py`, invoked by `src/sa_capture_store.py` migration and existing capture backend |
| Existing capture/lease path | `extensions/sa_alpha_picks/scrape.js`, `background.js`; `src/sa_native_host.py`, `src/sa/company_collector.py`, `src/tools/backends/sa_capture_backend.py` |
| Identity input | Read-only `SaTrackingMembershipStore`, `_read_identity_links` and existing `_identity` resolution; no new broker-position authority |
| Article classification/writes | New `src/sa/holding_period_articles.py`; existing `src/sa_article_reconciliation.py`, `src/sa_article_reconciliation_store.py` |
| Canonical reads | New `src/sa/holding_period_reader.py`; existing `article_associations.py`, `article_reader.py`, `sa_tools.py` |
| Consumers | DAL/local capability declarations, `data_sources/sa_alpha_picks_client.py` pass-through contract, SA API route, tool registry, API-key tools and subscription allowlists; News role type/i18n |
| Preview | New `src/sa/holding_period_preview.py`, read-only CLI with explicitly supplied store paths |

No broad refactor of `sa_capture_backend.py`, no new general event framework,
and no production default-path maintenance command. Place the new reducer and
owner operations in focused modules; existing entry points delegate to them.

## Shared Contracts

Define these frozen dataclasses in Task 1; downstream tasks import them rather
than invent different dictionary field names:

- `PickObservation`: `lineage_id`, `symbol`, `picked_date`, `portfolio_status`,
  `closed_date`, `security_key`, `holding_pct` (decimal percentage points or null
  for Closed). Dates retain date precision. Raw duplicate lineage/status/date
  records are invalid. Current plus Closed is legal. Ignore returns/weights
  for event identity.
- `ScopeEvidence`: `scope`, `observed_at`, `snapshot_ts`, `rows_sha256`,
  `visible_data_rows`, `parsed_count`, `skipped_count`, `weight_sum`,
  `minimum_weight`, `admission_basis`. Current basis is `current_weight_v1`,
  Closed basis is `closed_positive_rows`. Server recomputes summaries; the
  scraper only reports counts and source values, never a trusted complete flag.
- `PortfolioPair`: `pair_id` (active task ID), `ledger_id`, `generation`,
  `current`, `closed`. Both scope proofs refer to already persisted rowsets.
  Never persist the collector token or duplicate raw portfolio payloads.
- `IdentityView`: admitted lineage-to-security bindings, exclusions/conflicts
  and semantic fingerprint from the existing profile authority, plus an
  `economic_tranche_by_lineage` mapping from supported rename + picked-date
  evidence. Preserve all original lineage IDs as references. Missing,
  contradictory or changed bindings cannot be replaced by title/ticker guesses.
  The reducer derives `economic_tranche_id` from this mapping, not from a new
  scraper ID. Reject duplicate canonical Current tranches; historical equivalent
  rename records may share one dated Closed event while retaining both references.
  Conflicting alias dates/identities must not be coalesced. `terminal_lineages`
  marks admitted terminal Closed history under its own security, not an acquirer;
  terminal Current is unresolved. Tracking intent is not changed.
  `security_references` contains canonical approved aliases, including securities
  absent from this observation. Existing tranches may extend their identity only
  with a unique same-security/same-picked-date match; preserve period and economic
  tranche IDs, emit identity_reference, and leave ambiguous matches unresolved.
- `HoldingProjection`: baseline identity, `periods` (period-ID keyed records), tranche membership,
  semantic revision, last admitted pair metadata and `uncertainties`. Each
  uncertainty has lineage IDs, a known security key or null, state (`uncertain`
  or `exit_unresolved`) and reason code. It is latest diagnostic state, not a sale.
  Later consumers must join these diagnostics: retained Current state is not
  newly confirmed exposure. `last_current_at` uses the Current page's time,
  not the later of the Current/Closed pair's observations.
- `HoldingTransition`: `status` (`admitted`/`unavailable`), `reason_codes`,
  `projection`, `events`, `semantic_changed`. Unavailable transitions preserve
  the previous projection and never emit transaction events. Each event's
  dictionary has `kind`, `period_id`, `source_key`, effective date/precision,
  first-observed time, membership delta, source (`portfolio_dates_reconstructed`
  or `paired_observation`) and optional correction reference.
- `PeriodArticleDecision`: lineage/period/article IDs, `role`, `update_subtype`
  (`addition`, `trim`, `thesis_update` or null), publication value/precision,
  `substantive` (true/false/unknown), classifier rule version, evidence codes,
  link source, accepted/candidate/conflict outcome, and existing link/decision
  references. An unresolved substantive test cannot displace an eligible focus.

Public interfaces, with exact names shared by tasks:

```python
validate_pair(pair: PortfolioPair, rows: tuple[PickObservation, ...], *,
              now: datetime, interval_seconds: int = 7200) -> tuple[str, ...]
plan_period_transition(previous: HoldingProjection | None,
                       pair: PortfolioPair, rows: tuple[PickObservation, ...],
                       identities: IdentityView, *, now: datetime,
                       interval_seconds: int = 7200) -> HoldingTransition
apply_period_transition(conn: sqlite3.Connection, transition: HoldingTransition,
                        *, expected_revision: int) -> dict
plan_period_article_links(conn: sqlite3.Connection,
                          projection: HoldingProjection) -> tuple[PeriodArticleDecision, ...]
apply_period_article_links(conn: sqlite3.Connection,
                           decisions: tuple[PeriodArticleDecision, ...], *,
                           expected_evidence_sha256: str) -> dict
select_focus(decisions: tuple[PeriodArticleDecision, ...], *, period_id: str) -> str | None
read_holding_period(db_path: str | Path, period_id: str, *, view: str = "timeline",
                    offset: int = 0, limit: int = 5, snapshot_id: str | None = None) -> dict
preview_holding_periods(*, sa_db: str | Path, profile_db: str | Path,
                        observed_at: str) -> dict
```

`validate_pair` checks source/row/freshness gates; canonical identity and tranche
checks follow per security in `plan_period_transition` using `IdentityView`.
Global capture/owner gates must pass before any admission. A domain uncertainty
preserves that security's previous projection, not the entire portfolio; report
the unresolved list in the owner result and extension `lastRefresh`. Check actual
persisted row hashes and scope snapshot times in the owner transaction, not only
the supplied rows. The receipt/source hash includes canonical decimal Current
weights, never renormalized to 100;
the separate semantic/event hash excludes weights and observation metadata so
price changes do not create events or interrupt paging. Neither hash uses row
order. New period IDs use a domain-separated digest
of the first admitted pair ID and opening tranche identity; once persisted they
never change when earlier historical evidence, symbols or focus change.

Time/source errors use named reasons: `sa_portfolio_pair_incomplete`,
`sa_portfolio_pair_mixed_generation`, `sa_portfolio_pair_stale`,
`sa_portfolio_pair_source_changed`, `sa_portfolio_weight_invalid`,
`sa_portfolio_rows_skipped`, `sa_holding_identity_unresolved`.
Future page times and missing timezone offsets are invalid, not clamped.

### Admission and Reconstruction Rules

1. Current: reject empty, negative/nonfinite/null/boolean weights, a sum outside
   `[99.9, 100.1]`, duplicates or any skipped data row.
   Validate with Decimal, without rounding the total or normalizing the rows.
   `visible_data_rows == parsed_count + skipped_count` in both DOM paths.
   The observed 54 rows are not a fixed admission count.
2. Closed: validate visible rows/dates without requiring all historical
   pages. No skipped/malformed rows are admitted. Missing Closed rows do not
   remove previously admitted positive evidence. There is no partial period
   admission if either scope fails its own gate; legacy raw per-tab capture is
   separate and unchanged. Stage 1 retries on existing natural hourly capture;
   Stage 3 owns the explicit one-hour failure retry, respecting disable/backoff.
   Identity/boundary conflicts are distinct: isolate the affected security after
   capture admission; unrelated securities still update. Keep missing-exit
   tranches unchanged, including `last_current_at`, with `exit_unresolved` until
   compatible Closed evidence arrives. Same-day repeated trim is not new proof.
   Known identity conflicts freeze both sides; unknown identities stay unbound.
   Uncertainty changes revise the projection but emit no fabricated transactions.
3. The weight rule can miss an unseen tiny holding: 49*2% + 1.95% passes while
   a 0.05% row is absent. Preserve this synthetic counterexample in tests/docs;
   do not claim a source-completeness proof or silently expand the thresholds.
   A live full exit also needs compatible positive Closed evidence; never use
   an earlier trim to backdate exit before a later known Current observation.
4. Bootstrap: normalize identity, then group non-stale rows by economic tranche.
   Any Current row keeps that tranche open even if sale rows exist; otherwise
   end at its maximum valid Closed date. Union overlapping date intervals for
   each security; a strict gap starts a new period. Same-day touch is one period
   with a date-grain boundary note, not a claimed intraday exit/re-entry.
5. Record `portfolio_dates_reconstructed` and observation time for bootstrap;
   these dates can drive the later monitoring schedule but are not historical
   public-availability timestamps. Reject missing/reversed dates, identity
   conflicts and exits contradicting later Current evidence, not all history.
   The date-only inventory is 98 symbols / 107 lineages / 99 periods: 48 Current,
   51 Closed; 50 symbols entirely Closed. QXAK has two periods separated by
   2053-08-25 exit and 2054-02-17 selection. This inventory is not evidence that
   every profile identity is already admitted; preview must report authority
   gaps separately rather than promise 99 immediately accepted periods.
6. QXAO stale lineage 49 and QXAM 42 share selection 2052-12-16 / sale 2054-02-02.
   With approved rename evidence, both references map to one economic tranche
   without a new exit/entry. The current profile has no applied QXAO->QXAM link;
   real preview must expose this authority gap, not hardcode a ticker alias or
   write the profile. Non-stale-only baseline already excludes stale QXAO, so the
   99-period reconstruction does not depend on an unapproved alias. Historical
   QXAO references remain unresolved until admitted identity evidence is available.

## Verification Environment

Implementation uses an isolated worktree from the approved base. Each task follows
red/green verification and ends with its own commit, not a production merge.

```bash
export PY="$HOME"/.virtualenvs/llm_app/bin/python
export ARKSCOPE_FORMAL_DATA="${ARKSCOPE_REPO_ROOT:?set ARKSCOPE_REPO_ROOT}"/data
export ARKSCOPE_VERIFICATION_WORK="${ARKSCOPE_MAINTENANCE_ROOT:?set ARKSCOPE_MAINTENANCE_ROOT}"/sa-period-stage1-offline-UNIQUE
mkdir -m 700 "$ARKSCOPE_VERIFICATION_WORK"
```

Choose a new unused directory name instead of the literal `UNIQUE`; do not
reuse/delete another task's test artifacts. Run Python tests via
`"$PY" -B tests/offline_runner.py ...`. The runner redirects databases/tokens,
disables scheduling/provider fallback and rejects formal DB access/external
network. Tests must not invoke real Codex/Claude/catalog workers. Run all suites
sequentially. A test command below has an expected result, not a reported pass.

### Task 1: Paired Evidence and Holding-Period Reducer

**Files:** Create the two pure modules above, `tests/sa_holding_period_fixtures.py`,
`tests/test_sa_portfolio_observation.py`, `tests/test_sa_holding_periods.py`.

**Interfaces:** Produces the shared dataclasses, `validate_pair` and
`plan_period_transition`. Test fixtures provide `paired_rows`, `paired_proof`,
`identity_view` and `prior_projection`, all synthetic with explicit timestamps.
No imports instantiate DAL, open a store, launch a browser or consult the clock.

- [ ] **Step 1: Write failing contract and transition tests.** Pin these assertions:
  `test_current_plus_closed_is_trim` keeps both QXAT tranches in one Current
  period and emits trim, not exit; `test_last_exposure_closes_period` requires
  positive closure evidence and no Current tranche; `test_confirmed_reentry`
  creates a different period ID. `test_weight_only_change` emits no event.
  `test_pair_fences` rejects mixed generations, >300-second skew, >14,400-second
  age at the default, future/naive timestamps, skipped rows in either DOM path,
  invalid weights, duplicate economic identities and empty Current.
  `test_weight_gate_boundaries` accepts totals 99.9/100.1, rejects 99.899/100.101,
  accepts small weights including 0.00% Scheduled; invalid/bool/nonfinite/negative
  weights and all-zero totals fail. Exercise the real QXAR Scheduled cells through
  scraper, store and paired admission; one entry event, idempotent redelivery.
  Test exact freshness boundaries separately. `test_identity_reuse` does not
  merge terminal/related securities. Replace the blanket bootstrap-unknown case
  with `test_bootstrap_interval_union`: given admitted identities for the inventory,
  all 99 date-derived periods reconstruct, 50 symbols fully exit and QXAK remains
  two periods with the dates above. Keep separate
  missing-date/conflict tests. `test_closed_missing_rows_do_not_retract_sale`
  preserves admitted sales; `test_missing_closed_evidence` cannot invent exit.
  `test_provider_alias_preserves_local_ids_without_false_reentry` preserves IDs 49/42 but counts one tranche with admitted
  rename evidence; absent/conflicting authority must not invent an alias/event.
  `test_old_trim_does_not_supply_full_exit_date` cannot reuse an already observed
  partial-sale date as the date of a later disappearance from Current.
  `test_small_unseen_weight_is_not_a_completeness_proof` documents that the
  arithmetic gate alone passes the counterexample, while the reducer still
  refuses an exit supported only by an older trim. Do not hide this limitation
  with a fake mutation requirement that the stated numeric gate must reject it.

  ```python
  def test_current_plus_closed_is_trim(paired_rows, paired_proof, identity_view, prior_projection):
      result = plan_period_transition(prior_projection, paired_proof, paired_rows,
                                      identity_view, now=AT)
      assert result.status == "admitted"
      assert [event["kind"] for event in result.events] == ["trim"]
      assert result.projection.periods.keys() == prior_projection.periods.keys()
  ```

  The default shared fixtures represent two Current tranches plus one newly
  observed partial sale, with `AT` an explicit aware UTC fixture constant.
- [ ] **Step 2: Run the new files with the offline runner.** Expected: import or
  missing-function failures before implementation; record that these are the
  intended failures, not environmental/import-path errors in existing code.
- [ ] **Step 3: Implement the pure contracts/reducer.** A new Closed sale while
  exposure remains is trim; a new tranche during exposure is addition. Exit
  requires the last exposure's compatible sale evidence. Implement the date
  union rules above for bootstrap, retaining source/precision and real observation
  time separately. Do not emit a newly observed sale for every bootstrap row.
  Preserve historical Closed evidence when later Closed pages omit it; a
  rejected pair makes no partial changes to the admitted projection or events.
  For simultaneous dated events, use source-grain identities, not row order;
  one provider row cannot prove multiple intraday sales. A no-change pair only
  advances observation metadata. Proposed semantic correction events reference
  the event being corrected; never overwrite past event evidence silently.
- [ ] **Step 4: Re-run both files.** Expected: all pass. Mutate trim into exit,
  infer exit from missing Current in an incomplete pair, merge by ticker alone,
  create an event on weight change and move the 300-second boundary; each must
  fail its corresponding assertion. Also mutate QXAK periods into one, treat QXAO
  rename as re-entry, remove weight/skipped-row checks, and drop an absent Closed
  sale; all must fail. Restore before the final clean run.
- [ ] **Step 5: Commit** as `feat(sa): define paired holding-period transitions`.

### Task 2: Owner Storage and Fenced Natural Capture Admission

**Files:** Create `src/sa/holding_period_store.py`,
`tests/test_sa_holding_period_store.py`, `tests/test_sa_portfolio_pair_capture.py`.
Modify `src/sa_capture_store.py`, `src/sa/company_collector.py`,
`src/sa_native_host.py`, `src/tools/backends/sa_capture_backend.py`,
`extensions/sa_alpha_picks/scrape.js`,
`extensions/sa_alpha_picks/background.js`. Extend
`tests/test_sa_capture_store.py`, `tests/test_sa_capture_backend.py`,
`tests/test_sa_extension_alpha_picks.py`, `tests/test_sa_extension_packaging.py`,
`tests/test_sa_company_collector.py`, `tests/test_sa_acquisition_receipts.py`
and `tests/test_sa_acquisition_authority.py`. Reuse
`tests/js/run_sa_extension_fixture.mjs` rather than adding a browser harness.

**Interfaces:** Consumes Task 1. Produces `apply_period_transition`, a bounded
refresh response `portfolio_observation`, and one collector control operation
`admit_portfolio_pair`. Existing per-tab capture remains useful even when a
pair is not admissible; only the new period projection is gated.

- [ ] **Step 1: Write failing owner/migration tests.** v11->v12 and fresh schema
  must preserve every old row/ID/link and foreign key. Prove one baseline,
  unchanged-pair no-event/no-semantic-revision, atomic event+projection commit,
  duplicate-pair no-op and stale revision rejection. Test altered persisted rows
  after receipt generation, owner/generation/token mismatch, identity fingerprint
  change, failure between projection and event writes, and lost acknowledgement
  after capture commit. Replay must not create a second period/event.
- [ ] **Step 2: Run the new owner/capture tests and existing store tests.**
  Command: `"$PY" -B tests/offline_runner.py -q tests/test_sa_holding_period_store.py tests/test_sa_portfolio_pair_capture.py tests/test_sa_capture_store.py tests/test_sa_article_reconciliation_schema.py`.
  Expected: new-contract failures; no preexisting-schema failures accepted as green.
- [ ] **Step 3: Implement additive owner migration and transactional operations.**
  Add these owner-managed tables and no recurring full-snapshot log:

  | Table | Key / persisted purpose |
  | --- | --- |
  | `sa_portfolio_period_state` | Singleton; immutable bootstrap membership baseline, latest membership projection, last pair proof, authority fingerprint, semantic revision and observation times |
  | `sa_holding_periods` | Stable period ID; admitted security, Current/Closed/uncertain state, supported entry/exit dates, precision/source, boundary reasons, first-observed time |
  | `sa_holding_period_members` | Unique existing lineage ID -> period ID and canonical economic-tranche reference, with binding evidence; rename aliases do not duplicate exposure |
  | `sa_holding_events` | Unique semantic source-event key/revision, period ID, event kind, effective date/precision, first-observed time, minimal membership delta and correction reference |

  Use JSON checks/FKs and the existing owner migration style; fresh and upgraded
  schemas must match. `apply_period_transition` requires an existing write
  transaction, validates expected semantic revision and commits no transaction
  itself. Baseline + event deltas must replay to the same latest membership.
  Do not store tokens, entire repeated page payloads or weights as events.
  Owner test assertions after an unchanged-pair replay are:

  ```python
  assert events_after == events_before
  assert semantic_revision_after == semantic_revision_before
  assert replayed_membership == stored_membership
  assert protected_row_hashes_after == protected_row_hashes_before
  ```
  Add a partial unique index for active update links on
  `(lineage_id, article_id, COALESCE(event_anchor_date, '')) WHERE
  role='update' AND revoked_at IS NULL`. Preflight existing duplicate keys;
  reject them for review rather than silently delete or supersede old links.
- [ ] **Step 4: Add row/weight evidence and pair admission to normal capture.**
  Extend the scraper result to `{picks, observation}` and update its callers/tests
  together. Count malformed data rows before both `findSymbolIndex` rejection
  in the main loop and the `collectCandidateRows` role-row filter. Distinguish
  header/structural rows from data rows using cells, not a parseable ticker.
  Capture source page time/URL/scope in the same injection, with unnormalized
  weights. Keep current budgets; do not add new page selectors, pagination or
  source requests to prove historical Closed completeness. Apply the complete
  admission rules above; if rejected, retain only existing raw capture behavior
  and leave the admitted period projection/events unchanged.
  `_handle_refresh` returns server snapshot time and normalized persisted row
  hash. After both tab saves, `doRefresh` submits their proofs once through
  `sa_acquisition_control` / `admit_portfolio_pair` with the existing active lease.
  Admit only under the current `alpha_picks_sync` task and validate the pair ID
  against that task. Do not add a new timer, request to SA or automatic full scan.
  Keep the collector coordination write lock from owner validation through the
  short capture-store commit, using its existing `_connect`/`_apply` boundary;
  lock order is coordinator, profile read snapshot, capture writer. Recheck
  persisted scope snapshots/row hashes and identity view before applying.
  Capture commit is idempotent if acknowledgement/ledger completion is lost;
  do not claim an atomic cross-database transaction. No network while locked.
- [ ] **Step 5: Re-run the focused and existing capture/collector tests.**
  Run the Task 2 file list plus the new owner/pair tests with the offline runner.
  Mutate away weight/skipped-row checks, owner-generation, row-hash and
  expected-revision gates; each must fail. Explicitly test that a forged
  complete boolean or claimed weight summary cannot override persisted rows.
  Include skipped role rows before the early filter, changed weights between
  receipt and admission, and no partial projection write on failure.
- [ ] **Step 6: Commit** as `feat(sa): persist admitted holding periods through collector owner`.

Natural first-pair gate: report both row counters, Current weight sum/minimum,
admission basis and pair freshness. Confirm the first natural pairs satisfy the
numeric rule without dropped rows; unavailable must remain visible and cannot
be bypassed to obtain a nonempty projection. No manual browser observation or
new source selector is a prerequisite to the offline Stage 1 candidate.

### Task 3: Article Roles and Deterministic Focus

**Files:** Create `src/sa/holding_period_articles.py`,
`tests/test_sa_holding_period_articles.py`. Modify
`src/sa_article_reconciliation.py`, `src/sa_article_reconciliation_store.py`,
`src/tools/backends/sa_capture_backend.py`; extend
`tests/test_sa_article_reconciliation.py`,
`tests/test_sa_article_reconciliation_backend.py`,
`tests/test_sa_reconciliation_native_host.py` and
`tests/test_sa_article_acquisition_scope.py`.

**Interfaces:** Consumes admitted periods/events from Tasks 1-2 and existing
`ArticleEvidence`. Produces `plan_period_article_links`, `apply_period_article_links`
and `select_focus`; subtype/substantive evidence uses structured evidence codes
in the existing link record, not a competing association table or focus queue.

- [ ] **Step 1: Write failing association tests.** Cover QXAT 70/71 at both
  `9500123` (2054-03-11) and `9500138` (2054-09-08), QXAB `9500134`
  (2054-07-17), QXAF `9500120` (2053-12-17), QXAW `9500111` (2053-02-18),
  QXAV `9500117` (2053-10-29) and QXAX `9500103` (2052-03-19) as nine auto
  trim/update proposals. The latter three are historical trims in closed periods.
  QXAB user link 117, `9500121` (2054-01-20), is the tenth case: preserve
  it byte-for-byte and report the conflict without applying a correction.
  QXAG `9500118` remains an update while Current. QXAV `9500130` and QXAQ `9500106` must be evaluated
  against period/date/security evidence, not forced accepted by ID. Exact title
  symbols require period/date and event or substantive gates; malformed/off-site body links cannot establish
  identity. A user link/rejection is not superseded automatically. A new update
  cannot revive another period. Test one article linked to two same-period
  tranches only once, substantive analysis versus notice/recap/webinar, equal
  dates and a newer focus with an older article's active discussion retained.
  Test preview lists every null-focus period and every period whose newest
  accepted article is substantive unknown, even if an older focus exists.
- [ ] **Step 2: Run the new file and `tests/test_sa_article_reconciliation.py`**
  with the offline runner. Expected: update/focus failures before implementation.
- [ ] **Step 3: Implement period-scoped evidence classification and owner writes.**
  Accept entry/exit only against corresponding supported period/tranche events;
  a partial sale is update/trim. Addition may be a tranche entry link plus a
  period addition event; do not lose its existing canonical entry reference.
  Extend the existing classifier with update evidence: accepted same-period
  link, consistent provider ticker or an actual SA `/symbol/...` body link,
  corroborating event/date or substantive update body. Parse Markdown links
  through the existing Markdown parser; plain body ticker mentions cannot
  establish a period association. Date-only boundaries with two possible
  periods stay unresolved. No automatic body enrichment/network requests in the
  classifier; missing evidence remains visible.
  Body-only symbol links to three or more distinct admitted securities yield
  related/mention candidates, not updates or focus. Multiple tranches/aliases
  of one security count once; index links outside the portfolio do not count.
  A matching provider ticker, title ticker or accepted event link exempts this
  specific guard, as does an existing manual link. Apply this guard in both planning and stored-focus
  reads; an automatic thesis-update link does not itself exempt the article.
  Update `list_events` and its reconciliation callers too: subsequent legacy
  refresh/reconcile calls must not recreate any corrected auto exit links from
  Closed rows alone. When paired period evidence is unavailable, retain existing
  links and mark the proposed exit unresolved, rather than reintroduce the old
  inference. Test a second full reconcile after a trim correction.
  Use a fixed, fixture-reviewed substantive rule: retained narrative is available;
  recap/webinar/transcript is excluded; entry/addition analysis qualifies, and
  trim/thesis updates need a business/valuation/earnings rationale beyond a
  transaction-only notice. The proposed v1 rationale families are valuation
  (`valuation`, `price target`, `earnings multiple`, `cash flow multiple`, `DCF`),
  fundamentals (`revenue`, `earnings`, `margin`, `cash flow`, `balance sheet`),
  and outlook (`guidance`, `catalyst`, `outlook`, `competitive`, `risk`). Updates require
  matches from at least two families in retained prose outside headings,
  disclosures and transaction-only paragraphs; use case-insensitive word/phrase
  boundaries, not substring matches. This deliberately conservative heuristic
  needs fixture review against the retained QXAT/QXAG bodies before candidate
  acceptance; no claim that missing keywords proves a lack of analysis. Entry
  and addition analysis do not require this keyword threshold, but still require
  retained body and pass the excluded-type checks. Cache substantive evidence by
  article and role, not article alone. A nonexcluded update failing the keyword
  threshold is unknown, not false.
  No model or approval queue. `article_type` is title-derived and cannot by itself prove
  substantive content. An unknown new article cannot displace an older eligible
  focus; no eligible evidence returns null. Select greatest publication date/time among eligible accepted
  associations, then descending numeric article ID for equal dates; date-only
  ties remain labeled date-only. Never infer intraday order from the tie-break.
  Reuse `sa_pick_article_links` supersession and reject records. Auto-link
  corrections revoke/supersede only auto links after a preview; user links are
  preserved with an explicit conflict if they disagree with period facts.
  Do not rewrite saved research results, canonical entry bodies or citations.
  Avoid duplicate active update links by an owner uniqueness constraint/guard
  on lineage, article and event anchor, covered under the Stage 1 migration.
- [ ] **Step 4: Verify old acquisition behavior has not changed incidentally.**
  Extend `tests/test_sa_article_acquisition_scope.py`. On the same
  inventory/settings, role-only corrections preserve eligibility and archive
  guards. New accepted associations may affect existing eligibility: enumerate
  those differences separately in the reviewed link preview, not as unchanged
  behavior. Provide a separate proposed period-scoped decision diff for Stage 3;
  no live dispatch policy changes in this task. Mutate weak-only auto acceptance,
  trim->exit and auto override of user decisions; each must fail.
- [ ] **Step 5: Run clean focused tests and commit** as
  `feat(sa): classify period article updates and derive focus`.

### Reviewed Follow-Up: Manual Trim And Strong-Evidence Maintenance

1. RED tests across queue/native/popup and owner: user trim acceptance, same-event
   obsolete-exit replacement, explicit confirmation, rollback, no-write replay,
   cross-lineage/anchor refusal and `update_trim`. Reject stays entry/exit-only.
2. Extend undeployed v12 with an initially empty maintenance/activation table.
   Only the evidence-fenced initial batch owner enables it, in the same
   transaction; batch failure leaves both links and activation unchanged.
3. User-approved scope includes existing entry/exit auto matching. Make legacy
   reconciliation candidate/enrichment-only and its manual writer user-only.
   Invoke one insert-only maintenance owner after every newly admitted pair,
   including unchanged membership, not replay. Commit admission first; plan once
   in a query-only snapshot, then use a short independent writer transaction.
   Recheck activation and `article_evidence_sha256`; evidence drift defers with
   a visible reason and retries at the next pair, without replanning under lock.
4. Require accepted/new/non-user/unrejected decisions and exact single provider
   evidence, or SA body-symbol link plus title symbol. Title-only cannot accept
   an update. Body-only, role changes, user conflicts and evidence-only changes
   stay pending; related multi-security mentions are not review items. Preserve
   entry canonical/body projection. Restore late 1-3-day entries with the old
   evaluator's explicit ticker and entry-phrase gates, not a date-only shortcut.
   No-change plans do not write; failures retain the pair and last good state.
5. Expose maintenance status/time and distinct-article pending counts/reasons,
   three sample IDs maximum, to period API/agent readers. Exclude timestamps
   from semantic snapshots; retain 8,000-byte contract tests.
6. Run affected offline tests and behavioral mutations, update the runbook and
   stop for Opus. No formal/private DB access, merge/deploy/settings/push/Gateway
   or cleanup. Ask Opus to refresh the full link inventory; prior counts are not
   final approval. QXAB uses popup, not a one-off maintenance tool.

October 17 review verification: restore title-only negative tests and the ALL
market-commentary case; independently guard same-anchor/different-role new
decisions. Test another WAL writer during planning, source drift (article,
rejection and period evidence), activation removal, error isolation, unchanged
pair/replay behavior and postinsert no-op stability. Measure synthetic planning
and writer duration separately; formal-size timing remains the private-copy
reviewer's gate. Mutate these guards and stop for Opus with the refreshed manifest
still outstanding. Keep the redundant user-trim reason guard; `_find_event`
already ensures it and no impossible-path test is required.

### Task 4: Canonical Bounded Period and Article Reads

**Files:** Create `src/sa/holding_period_reader.py`,
`tests/test_sa_holding_period_reader.py`. Modify `src/sa/article_associations.py`,
`src/sa/article_reader.py`, `src/tools/backends/sa_capture_backend.py`,
`src/tools/retained_read_results.py`; extend
`tests/test_retained_research_reads.py`, `tests/test_sa_article_associations.py`.

**Interfaces:** Produces `read_holding_period`; `view` accepts only `timeline`,
`articles`, `tranches`. The same bounded dictionary is used by Task 5 consumers.

- [ ] **Step 1: Write failing reader tests.** Update stays update, never related;
  focus and supporting articles remain distinct. Test an unresolved bootstrap,
  no stored period, invalid/bool/string page parameters, an unknown period ID,
  a continuation without snapshot, true semantic change between pages and a
  no-change list refresh. Reads must open `mode=ro`, `query_only=ON`, one snapshot,
  with no ensure-schema, write, acquisition, profile mutation or API request.
- [ ] **Step 2: Run the new reader test file and existing retained-read tests.**
  Expected: new-contract failures; preserve existing comment/time/coverage tests.
- [ ] **Step 3: Implement the projection using existing retained-read helpers.**
  Return `status`, `provider`, `retrieval='stored'`, `period`, `view`, `rows`,
  `snapshot_id`, `pagination`, `source_ref`, `limitations`. Period summary is
  bounded: stable ID/security, state, entry/exit date+precision, focus article ID,
  member/article counts and boundary reason codes. Paginate event, article and
  tranche collections separately; never inline all members or all linked articles
  into an event. Default limit 5, allowed 1-20, nonnegative integer offset;
  nonzero offset requires the matching snapshot. Timeline orders effective date,
  event type rank, semantic event ID; first-observed time is exposed but does
  not pretend to be the public event time. Article rows link to existing article
  reads, not duplicate article bodies. New reasons use bounded enums and no raw
  receipt/HTML blobs. Preserve the current article-body default and comment paging.
  Include semantic period/focus/association revisions in affected reader hashes,
  excluding last-check timestamps, pair/task IDs and unchanged observation proof.
  Add compact period references to existing article/pick reads; long timelines
  are obtained through this reader. `pick_articles` keeps entry/exit/related;
  accepted updates leave related and gain an `update` descriptor with total
  count and the period articles-page reference, not an unbounded fourth array.
  Per-article association rows expose update and subtype directly. Readers
  expose latest admitted observation time/freshness separately from semantic
  state so an old Current projection is not presented as a fresh observation.
  Hash full semantic collections even when
  projecting only one page. Exact response error codes follow the retained-read
  prefix `sa_holding_period_*`, including `snapshot_required`, `snapshot_changed`,
  `page_too_large`, `not_found`, `unavailable` and `pagination_invalid`.
  Before any pair has been admitted, existing article/pick reads still return
  their retained content with a null period reference and an unavailable reason.
  Missing period evidence must not hide the existing articles or comments.
- [ ] **Step 4: Verify serialization bounds and snapshot invariants.** Exercise
  many events, multi-tranche/multi-security articles, long titles, exclusions and
  unknown dates. Project compact references instead of unbounded new association
  objects in default article reads; paginate detail, never silently drop IDs.
  Default envelopes must fit 7,744 characters with body still 2,000; explicitly
  oversized requests get the existing bounded typed failure with snapshot retained.
  Mutate update->related, rescan timestamp into hash, semantic revision out of
  hash and unbounded timeline embedding; each must fail.
- [ ] **Step 5: Run clean reader suites and commit** as
  `feat(sa): expose snapshot-stable paged holding-period reads`.

### Task 5: App/API and Agent/MCP Consumer Contracts

**Files:** Modify `src/tools/sa_tools.py`, `src/tools/data_access.py`,
`src/tools/backends/local_capabilities.py`, `src/tools/registry.py`,
`src/api/routes/seeking_alpha.py`, `src/agents/openai_agent/tools.py`,
`src/agents/anthropic_agent/tools.py`, `src/auth_drivers/chatgpt_oauth_driver.py`,
`src/auth_drivers/claude_code_sdk_driver.py`, `src/agents/shared/subagent.py`.
Modify `apps/arkscope-web/src/api.ts`, `apps/arkscope-web/src/News.tsx`,
`apps/arkscope-web/src/News.test.tsx`,
`apps/arkscope-web/src/i18n/resources/en/explore.ts` and
`apps/arkscope-web/src/i18n/resources/zh-Hant/explore.ts`.
Create `tests/test_sa_holding_period_channels.py`; extend `tests/test_sa_tools.py`,
`tests/test_data_access.py`, `tests/test_api.py`,
`tests/test_security_lifecycle_routes.py`, `tests/test_claude_code_sdk_driver.py`
and `tests/test_freshness_tool_channels.py` rather than using fake envelopes.

**Interfaces:** Register the read-only tool
`get_sa_holding_period(dal, period_id, view='timeline', offset=0, limit=5, snapshot_id=None)`
as a thin wrapper over Task 4. Add GET `/sa/holding-periods/{period_id}` with the
same validated query arguments and existing authentication/read-policy handling.
DAL adds `get_sa_holding_period(period_id, *, view='timeline', offset=0, limit=5, snapshot_id=None)`;
local capability/backend forwards to the canonical reader. No write-capable tool.

- [ ] **Step 1: Write failing real-channel tests.** Invoke through OpenAI,
  Anthropic, ChatGPT tool registry and Claude `build_ark_mcp_server` SDK handlers,
  not merely a prebuilt dictionary. Assert matching role/period/focus, first
  observed precision, pagination and typed failures. Check HTTP response and
  schema export argument parity, including strict integers. Test the longest
  default article packet and new period packet including MCP wrappers <=7,744
  characters; error packets <=8,000. Add a frontend test that update/trim renders
  distinctly from exit/related without changing Settings or starting acquisition.
- [ ] **Step 2: Run new channel tests plus existing tool/route tests.** Expected:
  missing registration/route/role failures. Inspect the complete registry count
  expectations and update them exactly once for this one new read tool.
- [ ] **Step 3: Wire all consumers to Task 4.** Update the existing read-only
  subscription allowlists and compressor retained-read recognition narrowly.
  Keep model/login/harness behavior untouched. Extend the frontend role union to
  update and add existing-style localized labels/evidence text; no new settings,
  focus-approval screen or independent frontend classification. Source role
  corrections pass through existing client/API DTOs without mislabeling updates.
  `SAAlphaPicksClient.get_pick_detail` already returns the DAL dictionary:
  verify the new descriptor/period fields survive this path in `test_sa_tools.py`;
  do not add a second period implementation or change its cache policy.
  External MCP remains unimplemented: export the canonical input/output fixture
  contract for its future adapter, not a second transport or an acceptance claim.
- [ ] **Step 4: Run sequential adapter/frontend verification.**
  `"$PY" -B tests/offline_runner.py -q tests/test_sa_holding_period_channels.py tests/test_sa_article_associations.py tests/test_retained_research_reads.py tests/test_freshness_tool_channels.py`;
  then the existing route/SDK tests listed in this task, followed by the frontend
  commands below. Expected:
  all new contracts pass; no real provider calls. Mutate one adapter to drop
  snapshot/period fields and remove the new allowlist entry; each must fail.
- [ ] **Step 5: Commit** as `feat(sa): wire holding-period read contracts across consumers`.

### Task 6: Read-only Inventory Preview and Candidate Verification

**Files:** Create `src/sa/holding_period_preview.py`,
`tests/test_sa_holding_period_preview.py`. Update the priority map and a concise
Stage 1 implementation receipt under `docs/maintenance/` when actual results exist.
Private copy results, full manifests and backups stay outside the repository.

**Interfaces:** Produces `preview_holding_periods` and a `python -m` CLI requiring
`--sa-db`, `--profile-db`, `--observed-at`; prints a JSON preview to stdout.
No default formal paths, `--apply`, implicit schema upgrade, archive activation
or collector request. Copy-only application uses Task 2/3 owner functions in a
private rehearsal, not a production maintenance shortcut.

- [ ] **Step 1: Write failing preview tests.** Verify read-only opening even for
  v11 input, stable results at a fixed clock, store hashes unchanged, stale or
  mixed observations not promoted to a live accepted pair. Historical date
  reconstruction is still returned with its source, not blanket unknown.
  Include all retained
  articles once and classify unresolved membership/focus, proposed link changes,
  archived Current focus, recent-active/unknown activity and other periods.
  Never treat missing activity evidence as inactivity or use the old 22-article
  ticker estimate as an approved recovery manifest.
  Require explicit `focus_missing_periods` and `newest_substantive_unknown_periods`
  collections with period/article IDs, dates and reasons; list an unresolved
  newest article even when an older eligible focus is present. Include all ten
  exit cases with link source and before/proposed role, and the QXAO/QXAM missing
  identity-authority proposal. No automatic correction of user link 117.
- [ ] **Step 2: Run new preview tests.** Expected: missing CLI/projection failures;
  any attempted DB write is a test failure even on a temporary fixture.
- [ ] **Step 3: Implement the read-only preview and copy rehearsal.** Show
  before/proposed role/focus/period, evidence reasons and unresolved counts, plus
  legacy acquisition eligibility versus proposed period eligibility. No historical
  event gets an invented first-observed date. For v11 inputs, compute the dated
  historical projection now and report missing new row diagnostics separately;
  a bootstrap preview is not a fabricated live pair/lease. Label date-derived
  periods as reconstructed rather than newly observed exits or re-entries.
  Make a fresh private WAL-safe source copy only in the later authorized
  verification session. Before migration/application, run `PRAGMA integrity_check`
  (exactly `ok`) and `PRAGMA foreign_key_check` (zero rows) on every rehearsal
  copy; record runtime `sqlite_version()`, `sqlite_source_id()` and journal mode.
  Migrate that copy, replay sanitized admitted pairs and
  apply reviewed link proposals there. Compare identities/relations and protected
  tables before/after. Expected changes are only new period tables, migration
  metadata and individually listed auto-link corrections; comments, bodies,
  news, user links/decisions, archive flags and profile settings stay identical.
  Reapply: no duplicate period/event/update link. Do not run a source model/API.
  After commit/reopen, repeat both PRAGMAs, including after the no-op replay.
  Any failure stops the rehearsal; retain evidence, do not run REINDEX, repair,
  change journal mode or upgrade an engine implicitly. Checks detect damage,
  not cure engine defects. The observed Python runtime is SQLite 3.37.2 with
  an `alt1` source ID; vendor backport status was not established. SQLite's
  [WAL-reset notice](https://www.sqlite.org/wal.html) describes a separate
  concurrency corruption risk; evaluate an engine update separately, not here.
- [ ] **Step 4: Run mutations and sequential integration regression.** Use the
  groups below, record exact commit/commands/counts and known failures separately.
  Re-run affected focused suites clean after restoring each mutation. A mutation
  killed only by a syntax/import error does not count as behavioral coverage.
- [ ] **Step 5: Commit** the preview and measured receipt as
  `test(sa): verify holding-period preview and integration contracts`, then stop
  for Opus review. Do not merge/deploy, unarchive or begin Stage 2/3 automatically.

## Regression and Review Packet

Before implementation, resolve every file name listed in this plan against the
candidate base; do not skip a missing owner/consumer. Existing focused groups:

1. Store/model: capture-store, reconciliation-schema, reconciliation backend,
   tracking-membership and new period tests.
2. Extension/native/owner: `test_sa_extension_alpha_picks.py`,
   `test_sa_capture_backend.py`, `test_sa_reconciliation_native_host.py`, existing
   collector lifecycle/receipt tests, packaging and new pair-capture tests.
3. Readers/contracts: article associations, retained research reads, SA tools/API,
   freshness channels, SDK bridge/allowlists and new period-channel tests.
4. Full backend: enumerate all `tests/test_*.py`, split into deterministic
   disjoint sorted chunks, run through `tests/offline_runner.py` sequentially,
   and check every file belongs to exactly one chunk. Retain the inventory and
   totals privately. Known provider-CLI offline-guard failures stay failures;
   report any Chromium/timer flake and rerun separately, never erase it from
   first-run totals or relax the runner for this batch.
5. Frontend: typecheck, full tests, build, frontend hygiene and repository hygiene,
   sequentially. No dependency installation/version change without a separate need.

Run frontend commands from the isolated repository root, sequentially:

```bash
npm run typecheck --workspace apps/arkscope-web
npm run test --workspace apps/arkscope-web
npm run check:i18n-literals --workspace apps/arkscope-web
npm run build --workspace apps/arkscope-web
"$PY" -B tests/repository_hygiene.py --all-tracked
"$PY" -B tests/repository_hygiene.py --history-ref HEAD
git diff --check
```

No production build directory, installed extension or running frontend is
changed by these worktree-only checks. Do not start a test/live server merely
to inspect these documents.

Required standalone mutants: weight/row rejection still updates a period; trim becomes exit;
ticker reuse merges periods; weight change emits event; stale owner or source
hash accepted; replay duplicates event; weak-only auto update accepted; auto overrides
user link; update becomes related; rescan timestamp changes snapshot; semantic
change does not change snapshot; unbounded timeline; adapter drops snapshot;
preview writes to its source; QXAK periods collapse; QXAO rename emits re-entry;
role-row skips disappear before accounting; Closed absence deletes a sale;
null-focus/newest-unknown cases vanish from preview; integrity/FK failure is
ignored. All must be caught, followed by clean restoration. The documented
tiny-unseen-weight counterexample is a limitation test, not a claimed killed mutant.

Review packet: candidate commits, migration/schema diff, exact before/after
protected-table hashes, source-admission unknowns, role/focus/eligibility diff,
all nine auto exit proposals and the user conflict, QXAO/QXAM authority status, null-focus and
newest-unknown lists, before/after integrity/FK results, mutant failures and clean
reruns, full-suite counts and remaining live gates.
No promise that all historical periods are recoverable from the current tables.

## Deployment and Later-stage Boundary

This plan does not schedule deployment. After candidate review: obtain a maintenance
window; confirm collector/IBKR idle; export extension state and take WAL-safe
backups; present current role-change preview; stop acquisition/App; owner-upgrade
the reviewed candidate, build/reload extension and restart compatible consumers.
Any live auto-link correction requires the reviewed preview; no full database
restore or surprise archive/setting change. A detailed executable runbook is a
separate deliverable after implementation has real tested command entry points.

Natural first accepted pairs must show: Current sum and row evidence pass `current_weight_v1`,
both visible/parsed/skipped counters reconcile with zero skips, valid positive
Closed evidence, no false full exits for QXAG/QXAT/QXAB/QXAF, no change events on
repeated unchanged lists, matching member replay, correct update labels and
stable reader snapshots. Report failed gates instead of loosening thresholds.
No total/end-marker proof is required; do not claim that weights prove it.
Confirm 15-minute news, age zero, archive flags,
collector release and old per-class health behavior are unchanged. Stage 3 will
replace health anchors and the ticker-based acquisition expansion deliberately.

Nonfocus weekly inactivity, native permissions/pilot, Auto's four-week training,
and restoring archived comments do not block the offline Stage 1 candidate and
are not authorized by approval of this plan.
