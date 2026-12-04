# Plans And Specs Index

Issuer labels in these examples are fictional; historical decisions and verification criteria are unchanged.

Current-tree cleanup, initially recorded October 1, 2026; bounded follow-up
November 13. This index records document ownership, not live acceptance or
permission to retire any runtime subsystem. The October inventory below remains
a dated record, not a fresh census of every later document.

Of 166 previously tracked paths, 104 obsolete plans, designs and checkpoint
attachments are removed; 47 current references and 15 unresolved records remain.
No source, test fixture, production database or historical Git tree is deleted.
Unreferenced or old does not automatically mean obsolete.
The review correction also removes two nonexistent historical allowances from
`tests/test_eir006_retired_data_boundaries.py` and adds a missing-path regression;
this is documentation plus test maintenance, not a runtime change.

Line references and quoted status statements in the reasons below describe the
pre-cleanup `6bffaee8` documents. They are not fresh live acceptance or line numbers
in the condensed priority map. Commits predating the public root may not be
available in a fresh clone.

## Holding-period Stage 1

The Stage 1 execution checklist is retired: both deployment windows were
accepted. Keep the [staged design](../superpowers/specs/2026-10-14-sa-holding-period-acquisition-design.md),
[implementation receipt](SA_HOLDING_PERIOD_STAGE1_IMPLEMENTATION_20261015.md)
and [priority map](../design/PROJECT_PRIORITY_MAP.md). The natural insertion
sample and later review/scheduling work are not closed by retiring that checklist.

## November 13 Follow-up

Two completed execution plans are removed from the SA candidate's current tree;
their content remains in Git at `f803637c63327282f36e2b198d06d29828a7e04f`.
This does not delete runtime code, tests, retained designs, private evidence or
the deployment procedures. The earlier 104-removal count is not rewritten.

| Removed plan | Completion and retained authority |
| --- | --- |
| `plans/2026-10-12-ibkr-news-optional-reserve.md` | The current priority map records deployed budget-deferral behavior and closed natural-run acceptance. The [operational observation](SA_NEWS_SOURCE_TIME_1A_20261012.md#parallel-operational-observation) retains the two 183/183 runs, without claiming live reproduction of the optional-budget fault. Keep the [IBKR reliability contract](../superpowers/specs/2026-10-04-ibkr-news-reliability-design.md) and current regression tests. Primary-first/end-of-round optional work remains a separate follow-up in the priority map. |
| `plans/2026-10-18-sa-portfolio-comment-eligibility.md` | The current priority map records reviewed `76c3b9e3`, October 19 deployment and closed natural acceptance for all five articles. Keep the [eligibility design](../superpowers/specs/2026-10-18-sa-portfolio-comment-eligibility-design.md), [deployment procedure](SA_PORTFOLIO_COMMENT_DEPLOYMENT.md), current scope/writer tests and private receipts. Native scheduling and individual-stock repair remain separate, unfinished work. |

The old Fable 5.1 plan/spec stay pending until the 5.2 replacement preserves their
channel-admission obligations. The comment-time 1b plan explicitly conditions
its maintenance-code/document deletion on rollout acceptance; this pass does not
invent that acceptance. Native incremental capture, Research continuity and
other unfinished features are not retired just because their documents are old.

## November 29 Checklist Review

Paths below are relative to `docs/`. All 15 implementation commits are ancestors
of the reviewed base `4612a020`; this establishes code integration, not live
acceptance. Eleven execution plans can be retired; four retain unresolved
decisions or acceptance gates. The earlier inventories are historical.

| Path | Decision | Integrated implementation | Incoming references and remaining authority |
| --- | --- | --- | --- |
| `maintenance/SA_ARTICLE_REVIEW_TRIAL_ENTRY_5F_PLAN_20261026.md` | Retire | `b55955b9` | Retain the [5F receipt](SA_ARTICLE_REVIEW_TRIAL_ENTRY_5F_20261026.md); the [trial README](../../tools/dev/sa_review_trial/README.md#round-5e-minimal-protocol-probe) records the current pixel-probe limitation. No live trial approval is implied. |
| `maintenance/SA_ARTICLE_REVIEW_TRIAL_ENTRY_PLAN_20261024.md` | Retire | `827b42f6` | No inbound file reference. The [entry receipt](SA_ARTICLE_REVIEW_TRIAL_ENTRY_20261024.md) and [design](SA_ARTICLE_REVIEW_TRIAL_ENTRY_DESIGN_20261024.md) own the development-only boundary. |
| `superpowers/plans/2026-10-02-sa-financial-source-tables.md` | Keep | `db0cc5cf` | No inbound file reference, but the acceptance record still distinguishes two unconfirmed operator actions from offline parser success. Keep until those checks are closed or explicitly retired. |
| `superpowers/plans/2026-10-03-ibkr-price-watchdog.md` | Keep | `c97c0553` | No inbound file reference. The bounded worker shipped; the plan explicitly separates the real scheduled price run from the fake-gateway proof. No matching closeout verified here. |
| `superpowers/plans/2026-10-03-sa-comment-background-repair.md` | Retire | `1e7717b4` | No inbound file reference (similarly named links are to its design). The [repair design](../superpowers/specs/2026-10-03-sa-comment-background-repair-design.md) and [collector recovery gate](../superpowers/plans/2026-10-06-sa-collector-recovery.md) still own the six-run and terminal-history checks. |
| `superpowers/plans/2026-10-11-sa-comment-dom-structure.md` | Retire | `479d79df` | No inbound file reference. The [pilot and remaining gates](SA_COMMENT_STRUCTURE_PILOT_20261011.md#verification-and-remaining-gates) retain the nonterminal large thread and separate Firefox occupancy check. |
| `superpowers/plans/2026-10-12-sa-news-publication-evidence.md` | Retire | `8303c12b` | No inbound file reference. The [publication contract](../design/SA_MARKET_NEWS_PUBLICATION_CONTRACT.md) retains the data shape, historical repair hold and limits of the old plan. |
| `superpowers/plans/2026-10-12-sa-news-source-time-1a.md` | Retire | `654de5f8` | The handoff and time-semantics spec cited the plan. Both now point to retained [verification](SA_NEWS_SOURCE_TIME_1A_20261012.md) or the [calendar correction](SA_NEWS_RELATIVE_DAY_20261013.md); midnight/DST sampling is not closed. |
| `superpowers/plans/2026-10-13-sa-comment-time-1b.md` | Keep | `f262450b` | Four inbound files: the time-semantics spec, retention preview, 1b review and evidence. The operator rollout gates in the [deployment runbook](SA_COMMENT_TIME_1B_DEPLOYMENT.md) explicitly precede retirement of maintenance tools. |
| `superpowers/plans/2026-10-19-sa-article-link-review.md` | Keep | `a83c5a27` | The priority map references this plan. Copy-first audit, protected writes, production promotion and external admission are not implied by completed offline tasks. |
| `superpowers/plans/2026-11-10-sa-app-integration.md` | Retire | `6af00457` | No inbound file reference. The [composition contract](../design/SA_APP_COMPOSITION_E2_20261115.md) and [execution safeguards](../design/SA_APP_EXECUTION_SAFEGUARDS_20261110.md) own the App and transport parity boundaries. |
| `superpowers/plans/2026-11-10-sa-app-safeguards.md` | Retire | `58269282` | No inbound file reference. Retain the [execution safeguards](../design/SA_APP_EXECUTION_SAFEGUARDS_20261110.md), including limits on replay and evidence. |
| `superpowers/plans/2026-11-10-sa-app-safeguards-v2.md` | Retire | `58269282` | No inbound file reference. Retry ceilings and ambiguous requests remain in the [v2 design](../design/SA_APP_EXECUTION_SAFEGUARDS_V2_20261111.md). |
| `superpowers/plans/2026-11-11-sa-cleanup-result-isolation.md` | Retire | `58269282` | No inbound file reference. The [isolation contract](../design/SA_TRANSPORT_CLEANUP_ISOLATION_20261111.md) and issue register retain the cleanup boundary and open issues. |
| `superpowers/plans/2026-11-11-sa-safeguards-followup.md` | Retire | `fc79c277` | No inbound file reference. The [follow-up design](../design/SA_APP_SAFEGUARDS_FOLLOWUP_20261111.md) and issue register retain staged concurrency and later operational gates. |

The executed holding-period window and the superseded review deployment rehearsal
are not release entry points. Their historical receipts remain separate. Current
capture refusal and transaction checks live in `tests/test_sa_capture_deployment_gate.py`
and `tests/test_sa_article_review_schema.py`.

The October article-review checkpoints, fix summaries and superseded trial receipts are retired; the [5F receipt](SA_ARTICLE_REVIEW_TRIAL_ENTRY_5F_20261026.md) is retained. For the conditions that still apply, see [usage accounting](SA_ARTICLE_REVIEW_TRIAL_ENTRY_DESIGN_20261024.md#budgets-and-data-boundaries), [image handling](../design/SA_APP_COMPOSITION_E2_20261115.md#images-and-isolation), and [production review binding](../../SA_COLLECTION_GUIDE.zh-Hant.md#正式審查身分).

## Current Entry Points

- [Current work queue](../design/PROJECT_PRIORITY_MAP.md)
- [Data acquisition policy](../../DATA_ACQUISITION_AND_UPDATES.md)
- [SA operating guide](../../SA_COLLECTION_GUIDE.zh-Hant.md)
- [Runtime issue register](../design/ENGINEERING_ISSUE_REGISTER.md)
- [History maintenance](HISTORY_REWRITE.md)
- [Approved SA Layers 2/3](../superpowers/specs/2026-10-03-sa-financial-mapping-eligibility-design.md)
  extends retained source-table work; the October 3 review narrows the first batch
  to useful mappings/evidence and defers unsampled source-absence infrastructure.
  Written design approved after review of b8ab00cc; implementation follows comment
  reliability. Not a delivered feature or a change to historical cleanup counts.
- [Proposed comment background repair](../superpowers/specs/2026-10-03-sa-comment-background-repair-design.md)
  independent one-article repair and bounded routine handoff; pending review.
- [Approved IBKR news reliability](../superpowers/specs/2026-10-04-ibkr-news-reliability-design.md)
  Stage 1 investigation completed; bounded waits/retries, manual feed selection
  and honest provider diagnostics first, source metadata separately. Design
  `0ff398cb` approved for Slice A implementation; runtime/lock observations
  added after review. No production change or database-engine migration authorized.
- [IBKR news Slice A implementation plan](../superpowers/plans/2026-10-04-ibkr-news-reliability-slice-a.md)
  five scoped implementation/test tasks using the existing stores and admission
  policy; approved with first-body reserve correction, verified isolated candidate
  awaiting Opus whole-branch review, not merged or deployed. Native execution
  and Opus whole-branch review remain the selected workflow.

The three protected lifecycle design dependencies remain unchanged: August 24
trusted automation, August 28 listing authority, and September 4 provider census.
The September 30 history-slimming plan and existing maintenance files are retained.
Current guide authorities and unfinished research, data service, classification
and distribution work are not inferred complete from an old checklist.

## Retained Authorities

| Document | Reason |
| --- | --- |
| [Tavily retirement contract](../superpowers/specs/2026-08-24-trusted-lifecycle-automation-design.md#14-tavily-disposition) | The [provider catalog](../design/ARKSCOPE_PROVIDER_CATALOG.md) points to the retained disposition and current schema. The superseded construction checklist is not a migration procedure. |
| [plans/2026-09-03-desktop-distribution-foundation.md](../superpowers/plans/2026-09-03-desktop-distribution-foundation.md) | Required unfinished prerequisite of packaged sandbox; desktop package still only exposes source-tree electron start, not the planned native four-platform artifact pipeline. |
| [plans/2026-09-03-packaged-python-analysis-sandbox.md](../superpowers/plans/2026-09-03-packaged-python-analysis-sandbox.md) | 48 unchecked tasks, required distribution dependency, and current tool catalog still withholds execute_python_analysis. Do not treat closed child environment as an OS sandbox. |
| [plans/2026-09-05-lifecycle-terminal-membership-completion.md](../superpowers/plans/2026-09-05-lifecycle-terminal-membership-completion.md) | Latest-operational-result record and required tracking-design reference define terminal membership versus successor handling; no blanket SEC/lifecycle retirement. |
| [plans/2026-09-05-lifecycle-tracking-first-implementation.md](../superpowers/plans/2026-09-05-lifecycle-tracking-first-implementation.md) | Tracking spec references this implementation contract; completed foundation coexists with later operational gates. Preserve current membership/human-action constraints. |
| [plans/2026-09-06-lifecycle-web-auth-adapters.md](../superpowers/plans/2026-09-06-lifecycle-web-auth-adapters.md) | Four-channel auth and human confirmation contract remains linked by retained investigation follow-ups; offline adapter completion is not live certification for all channels. |
| [plans/2026-09-07-lifecycle-web-bounded-followup.md](../superpowers/plans/2026-09-07-lifecycle-web-bounded-followup.md) | Selected current target-first independent investigation behavior and retirement boundary, explicitly referenced by tracking design; pending work cannot be inferred closed from old module removal. |
| [plans/2026-09-08-lifecycle-investigation-completion.md](../superpowers/plans/2026-09-08-lifecycle-investigation-completion.md) | Deployment follow-up and user restart/hand-test remain current operational handoff; keep until explicit acceptance, rather than infer it from source merge. |
| [plans/2026-09-08-openai-responses-hand-test.md](../superpowers/plans/2026-09-08-openai-responses-hand-test.md) | Current priority-map:52 names it as pending hands-on acceptance; later route repair changes a blocker, not proof every requested channel check passed. |
| [plans/2026-09-09-task-route-authority-hand-test.md](../superpowers/plans/2026-09-09-task-route-authority-hand-test.md) | Current map:53 says hand test in progress; translation, Research follow-up/navigation and Lifecycle checks must survive journal condensation. |
| [plans/2026-09-14-news-bootstrap-policy.md](../superpowers/plans/2026-09-14-news-bootstrap-policy.md) | Current runtime/recent-collection policy:235 directly delegates the shared news bootstrap request contract here; retain until contract/source pointer is consolidated. |
| [plans/2026-09-15-prebuilt-transition-cleanup.md](../superpowers/plans/2026-09-15-prebuilt-transition-cleanup.md) | Current runtime policy:57 cites it; A+B/C15/C20 closed but candidate admission/TLS/selected-engine startup/activation C remain separate and must be retained. |
| [plans/2026-09-15-sec-current-runtime-hand-test.md](../superpowers/plans/2026-09-15-sec-current-runtime-hand-test.md) | Current-engine/SEC/Research/browser hand-test guide is not a completed implementation ledger; retain operational acceptance scope. |
| [plans/2026-09-20-earnings-observation-followup.md](../superpowers/plans/2026-09-20-earnings-observation-followup.md) | Explicitly says scheduled event observation/live delivery not implemented; stored earnings analysis repair does not close scheduling, exact timing or notification work. |
| [plans/2026-09-20-quote-freshness-repair.md](../superpowers/plans/2026-09-20-quote-freshness-repair.md) | Offline implementation complete, but live Gateway acceptance remains separate; preserve that open gate in this pass rather than infer runtime validation. |
| [plans/2026-09-20-research-continuity-repair.md](../superpowers/plans/2026-09-20-research-continuity-repair.md) | Explicit Slice 1 merged and Slices 2/3 unimplemented. Current Claude driver documents no resume/session_store; archived branch did not close the obligations. |
| [plans/2026-09-20-source-read-governance.md](../superpowers/plans/2026-09-20-source-read-governance.md) | Tool catalog:158 delegates paid/stored-read governance here; implementation complete but current authorization/no-surprise-spend boundary remains normative. |
| [plans/2026-09-21-calendar-refresh-evidence.md](../superpowers/plans/2026-09-21-calendar-refresh-evidence.md) | User-mandated keep and current acquisition guide authority; calendar repair is complete, event-aware financial readiness/refresh integration is not. |
| [plans/2026-09-21-company-research-workflow.md](../superpowers/plans/2026-09-21-company-research-workflow.md) | User-mandated keep; structured SA tables, comparison and retained readers shipped in bounded slices, while end-to-end research, browser acceptance and replacement-dependent cleanup remain. |
| [plans/2026-09-21-local-data-reuse.md](../superpowers/plans/2026-09-21-local-data-reuse.md) | Tool catalog:157 uses it as current local-first reuse authority; period identity/acquisition age and paid admission rules remain relevant after common-reader delivery. |
| [plans/2026-09-23-sa-automation-coordination.md](../superpowers/plans/2026-09-23-sa-automation-coordination.md) | Tasks 1-7 offline complete but signed-in coordination/Chrome and activation/observation gates are distinct; current acquisition policy still uses this coordination contract. |
| [plans/2026-09-23-sa-watchlist-collector.md](../superpowers/plans/2026-09-23-sa-watchlist-collector.md) | Browser ownership/watchlist acquisition contract and signed-in Chrome/bulk acceptance remain; bounded Firefox receipts are not whole-workflow acceptance. |
| [plans/2026-09-27-sa-provider-reliability.md](../superpowers/plans/2026-09-27-sa-provider-reliability.md) | Cutover completed, but four explicit post-cutover follow-ups remain: automatic Alpha completion, exact IBKR 321 regression, popup wording/presentation, and operator-selected backfill. |
| [plans/2026-09-28-sa-body-recovery-continuation.md](../superpowers/plans/2026-09-28-sa-body-recovery-continuation.md) | Tasks 1-7/frozen regression complete; formal G2-G5 unstarted in document and QXCA layout/comment timeout unresolved. New collector snapshot test alone cannot close these. |
| [plans/2026-09-30-repository-history-slimming.md](../superpowers/plans/2026-09-30-repository-history-slimming.md) | Explicit user must-keep. History-rewrite recoverability/maintenance authority is outside current-version documentation cleanup; retain docs/maintenance unchanged. |
| [specs/2026-07-08-holdings-portfolio-design.md](../superpowers/specs/2026-07-08-holdings-portfolio-design.md) | Adopted local portfolio/snapshot/write-authority design remains relevant to shipped Holdings. Missing old execution-plan link is historical; do not restore the whole old plan to fix it. |
| [specs/2026-07-12-p2-8-canonical-shell-interaction-design.md](../superpowers/specs/2026-07-12-p2-8-canonical-shell-interaction-design.md) | Canonical shell interaction/Settings authority remains referenced by current product direction and related Settings design. Historical checkpoint links need pruning, not transitive retention. |
| [specs/2026-07-17-alpha-picks-article-reconciliation-design.md](../superpowers/specs/2026-07-17-alpha-picks-article-reconciliation-design.md) | Live reconciliation/source-identity contract underlies retained SA captures; new article workbench and body recovery do not supersede identity/reconciliation safety. |
| [specs/2026-07-19-p2-8-slice-4-1-settings-navigation-correction-design.md](../superpowers/specs/2026-07-19-p2-8-slice-4-1-settings-navigation-correction-design.md) | Canonical shell's active Settings navigation correction; retain the normative correction, not old execution/gate artifacts. |
| [specs/2026-07-20-app-wide-i18n-decision.md](../superpowers/specs/2026-07-20-app-wide-i18n-decision.md) | Direct authority for terminology and workbench product spec. Keep locale behavior/resource ownership; old I18N-4/5/6 checkpoint links may become non-link historical summaries. |
| [specs/2026-08-19-security-lifecycle-investigation-design.md](../superpowers/specs/2026-08-19-security-lifecycle-investigation-design.md) | Foundational stored evidence/human decision authority still referenced by retained ticker-identity continuation. Do not equate SEC financial-corpus cleanup with lifecycle retirement. |
| [specs/2026-08-23-ticker-identity-continuation-design.md](../superpowers/specs/2026-08-23-ticker-identity-continuation-design.md) | Identity/transition consistency and historical-preservation contract still relevant to current ticker-transition/runtime paths; keep referenced foundational lifecycle design. |
| [specs/2026-08-24-trusted-lifecycle-automation-design.md](../superpowers/specs/2026-08-24-trusted-lifecycle-automation-design.md) | tests/test_security_lifecycle_news_evidence.py:9 reads this exact file and checks supersession wording. Preserve bytes/required listing link; no need to retain the old stage ledgers. |
| [specs/2026-08-26-lifecycle-resolution-and-translation-continuation-design.md](../superpowers/specs/2026-08-26-lifecycle-resolution-and-translation-continuation-design.md) | Required normative local dependency of the retained August 28 listing design; shared translation and evidence/disposition boundaries remain even after older acquisition changes. |
| [specs/2026-08-27-explicit-effort-routing-design.md](../superpowers/specs/2026-08-27-explicit-effort-routing-design.md) | Current exact model/effort/no-silent-fallback decision and references from remaining model/routing work; later route repair implements rather than erases the contract. |
| [specs/2026-08-28-lifecycle-listing-authority-design.md](../superpowers/specs/2026-08-28-lifecycle-listing-authority-design.md) | Named by the August 24 documentation regression and current provider-census spec. The test checks its name in August 24 rather than opening it directly, but preserving this semantic link is required. |
| [specs/2026-08-30-massive-config-authority-design.md](../superpowers/specs/2026-08-30-massive-config-authority-design.md) | Normative configuration amendment at listing spec:11; retain with test-linked listing/census closure even though implementation is complete. |
| [specs/2026-09-03-packaged-cross-platform-python-sandbox-design.md](../superpowers/specs/2026-09-03-packaged-cross-platform-python-sandbox-design.md) | Approved but gated capability; current tool catalog and product spec explicitly depend on it. Required dependency closure includes desktop foundation and sandbox implementation plans. |
| [specs/2026-09-04-lifecycle-provider-authority-shadow-census-design.md](../superpowers/specs/2026-09-04-lifecycle-provider-authority-shadow-census-design.md) | tests/support/lifecycle_provider_census/run_census.py:57 and :356 open/hash exact bytes for admission seals; preserve file and listing-design dependencies. |
| [specs/2026-09-05-lifecycle-tracking-status-and-web-supplement-design.md](../superpowers/specs/2026-09-05-lifecycle-tracking-status-and-web-supplement-design.md) | Current tracking/removal-versus-successor and human-confirmation authority with later target-first amendment; retain its operative follow-up references, not every old gate packet. |
| [specs/2026-09-10-sec-research-substrate-design.md](../superpowers/specs/2026-09-10-sec-research-substrate-design.md) | SEC routes remain mounted in src/api/app.py:202,231 and SEC read/citation/maintenance runtime remains. Financial data removal did not retire this substrate. |
| [specs/2026-09-12-research-output-boundary-design.md](../superpowers/specs/2026-09-12-research-output-boundary-design.md) | Shared four-channel output/citation/redaction contract remains live; retained hardening docs and runtime tool-result owners rely on its boundaries. |
| [specs/2026-09-22-retention-service-and-external-tools-design.md](../superpowers/specs/2026-09-22-retention-service-and-external-tools-design.md) | Explicit user keep and README/current-context/acquisition authority. Persistent service, authorized external reads and selective retention remain independent unfinished lanes. |
| [specs/2026-09-23-sa-automation-coordination-design.md](../superpowers/specs/2026-09-23-sa-automation-coordination-design.md) | Current single-collector/queue/admission/cancellation contract and remaining installed/live acceptance; keep paired plan without retaining old raw artifacts. |
| [specs/2026-09-27-sa-article-workbench-and-classification-design.md](../superpowers/specs/2026-09-27-sa-article-workbench-and-classification-design.md) | Explicit user keep; proposed App article workflow and classification/model task not implemented by body repair or stored-reader expansion. |
| [specs/2026-09-27-sa-fd-financial-data-and-sec-retirement-design.md](../superpowers/specs/2026-09-27-sa-fd-financial-data-and-sec-retirement-design.md) | Explicit user keep/current acquisition authority. Separate completed financial-corpus cleanup from partially/stale-documented replacement read flow; preserve identity/lifecycle/filing/citation boundaries. |
| [specs/2026-09-28-sa-body-recovery-continuation-design.md](../superpowers/specs/2026-09-28-sa-body-recovery-continuation-design.md) | Contract for new durable body-job scope/current precedence and safe recovery; paired plan still names unresolved formal cutover/live gates. |

## Retained Pending Reconciliation

These records are retained conservatively. Their stale headings or unchecked
tasks do not by themselves establish either missing implementation or completion.
Reconcile remaining obligations in the owning batch before removing them.

Ownership of all 15 retained records:

- **SEC / legacy lifecycle retirement: 11.** All lifecycle/SEC records below
  belong to the replacement/retirement batch.
  Reconcile remaining obligations there before removal; preserve effective
  exclusions, shared callers and test-read authority until their replacements pass.
- **Model registry / auth policy reconciliation: 2.** The Fable 5.1 plan and spec
  require current registry and channel-admission checks. Model availability alone
  does not prove the deferred OAuth canary was authorized or passed.
- **SA reliability: 2.** The recent-comment-priority and common-financial-read
  plans require reconciliation against delivered behavior and live acceptance,
  including research tool access. An old unchecked list is not proof of missing code.

| Document | Unresolved Point |
| --- | --- |
| [plans/2026-08-30-lifecycle-automation-control-plane-implementation.md](../superpowers/plans/2026-08-30-lifecycle-automation-control-plane-implementation.md) | 90 checked but six unchecked steps and later corrective review/delegation exist. No finding-by-finding current closure established here; do not infer retirement from age or zero inbound links. |
| [plans/2026-08-30-lifecycle-automation-repair.md](../superpowers/plans/2026-08-30-lifecycle-automation-repair.md) | Unreferenced review-driven defect register, not a completion record. Later code exists but this audit has not reconciled every requested recovery/finalization fix. |
| [plans/2026-08-31-lifecycle-control-plane-review.md](../superpowers/plans/2026-08-31-lifecycle-control-plane-review.md) | Review contains confirmed defects and corrected conclusions; retain text pending reconciliation with September 1 delegation, not all presentation artifacts. |
| [plans/2026-09-01-lifecycle-control-plane-repair-delegation.md](../superpowers/plans/2026-09-01-lifecycle-control-plane-repair-delegation.md) | User-ruling-bearing T0-T10 repair contract lacks a consolidated completion ledger. Keep until obligations are mapped to current code or explicitly superseded. |
| [plans/2026-09-01-lifecycle-proposal-contract-repair.md](../superpowers/plans/2026-09-01-lifecycle-proposal-contract-repair.md) | All 13 steps unchecked and no inbound references. Likely overtaken by subsequent detail/current-review work, but missing proof of exact proposal DTO/crash acceptance prevents deletion in the first pass. |
| [plans/2026-09-01-lifecycle-sec-admission-clarity.md](../superpowers/plans/2026-09-01-lifecycle-sec-admission-clarity.md) | 16 steps checked, five open; later SEC/current-journal work may supersede candidate admission. Preserve until the remaining gates are explicitly mapped, without claiming SEC runtime retired. |
| [plans/2026-09-02-fable-5-1-cutover.md](../superpowers/plans/2026-09-02-fable-5-1-cutover.md) | API-key canary complete but OAuth release-policy canary remains gated in the paired spec; later SDK admission explicitly did not grant Fable OAuth. Requires current registry/policy reconciliation. |
| [plans/2026-09-04-lifecycle-provider-authority-shadow-census.md](../superpowers/plans/2026-09-04-lifecycle-provider-authority-shadow-census.md) | Only four checks marked complete despite later successful census/revalidation in spec and journal. Runner still hashes the spec; plan's remaining rollout/decision obligations need explicit reconciliation. |
| [plans/2026-09-07-lifecycle-web-usage-calibration.md](../superpowers/plans/2026-09-07-lifecycle-web-usage-calibration.md) | Nine checked/two open plus separate Research follow-up and conditional live envelope; subsequent lifecycle live success does not automatically close separate Research cost/usage obligations. |
| [plans/2026-09-12-sec-research-release-integration.md](../superpowers/plans/2026-09-12-sec-research-release-integration.md) | Status closes Tasks 1-7 but 17 unchecked items and Task 8 acceptance history remain. Keep release/hand-test obligations until explicit reconciliation. |
| [plans/2026-09-24-sa-recent-comment-priority.md](../superpowers/plans/2026-09-24-sa-recent-comment-priority.md) | Implementation and bounded Firefox checks complete, but text retains final-integration/completeness limitations. September 27 merge supersedes old merge status, not proof of website-wide coverage. |
| [plans/2026-09-27-sa-fd-common-financial-read.md](../superpowers/plans/2026-09-27-sa-fd-common-financial-read.md) | All steps unchecked while current common-financial source/API/tests exist. Keep as stale-status/current-contract reconciliation item; neither classify it unimplemented nor delete before matching final acceptance. |
| [specs/2026-08-30-lifecycle-automation-control-plane-design.md](../superpowers/specs/2026-08-30-lifecycle-automation-control-plane-design.md) | Authority for retained unresolved control-plane implementation/review chain; preserve until its remaining recovery/finalization obligations are reconciled. |
| [specs/2026-09-01-lifecycle-sec-admission-and-detail-clarity-design.md](../superpowers/specs/2026-09-01-lifecycle-sec-admission-and-detail-clarity-design.md) | Paired proposal/SEC admission plans have unresolved checklists; runtime detail/audit and admission contracts must be reconciled before discarding design. |
| [specs/2026-09-02-fable-5-1-cutover.md](../superpowers/specs/2026-09-02-fable-5-1-cutover.md) | Contains pending separately authorized OAuth canary/release-policy block despite API-key success; reconcile against current registry and runtime authority before pruning. |

## Historical Documents

The removed documents below remain recoverable from the rewritten history at
`6bffaee8d5c8c80ae5acfe113babe062dc3c3ceb`. They are not current execution instructions.
Use the full path from the table:

```sh
git show '6bffaee8d5c8c80ae5acfe113babe062dc3c3ceb:docs/superpowers/<path-below>'
```

Some older references pointed to plans/specs that were already absent at that
base. For those, locate their last retained version before reading it:

```sh
git log --all --diff-filter=AM --format='%H' -- 'docs/superpowers/<historical-path>'
git show '<selected-commit>:docs/superpowers/<historical-path>'
```

Do not recreate removed evidence directories to satisfy a stale link. Raw evidence
removed during history slimming requires the private verified backup described in
[the history runbook](HISTORY_REWRITE.md#old-references), not a public download.

| Removed Path (Under docs/superpowers) | Reason |
| --- | --- |
| `plans/2026-06-28-ibkr-news-10172-capture.md` | Explicit COMPLETED historical record; current IBKR source/adapter and tests own typed 10172 handling. |
| `plans/2026-07-06-b7-options-math-migration.md` | All six migration tasks complete; src/options_math is the current package. Priority-map reference is a dated closeout, not a runtime input. |
| `plans/2026-07-15-ibkr-news-partial-status-hotfix.md` | Merged/live display hotfix; durable-retry pending wording is overtaken by the July 15-17 completion recorded in the priority map. Preserve current IBKR limitations/behavior docs. |
| `plans/2026-07-16-p2-8-slice-2-shell-convergence.md` | Merged shell implementation ledger; current shell spec and terminology retain behavior. Old Design Kit synchronization note is provenance, not justification to retain the full execution checklist. |
| `plans/2026-07-17-data-sources-schedule-polling-hotfix.md` | Merged polling implementation with current dataSourceSchedulePolling module/tests; retain the live cadence contract in guides, not the old execution checklist. |
| `plans/2026-07-29-lifespan-stall-causal-diagnosis.md` | EIR-005 is explicitly closed in ENGINEERING_ISSUE_REGISTER.md:226 onward; stale closeout-next heading is not current. Snapshot falsely counts same-basename evidence references as plan references. |
| `plans/2026-08-08-oauth-lifecycle-quota-truth.md` | Header explicitly COMPLETE and merged verification GREEN; current authentication/runtime guides and implementation retain the contract. |
| `plans/2026-08-10-oauth-usage-recovery-sticky-inset.md` | Header closes Tasks 0-6 and implementation/cutover line; completed usage UI work is not native-session continuity or new usage-ledger work. |
| `plans/2026-08-19-security-lifecycle-investigation-backend-additions.nodes` | Historical added-test ID list for completed 2026-08-19-security-lifecycle-investigation.md. Inspected contents are exact-base acceptance bookkeeping, not executable tests or current runtime authority; remove with the closed parent. |
| `plans/2026-08-19-security-lifecycle-investigation-backend-removals.nodes` | Historical removed-test ID list for completed 2026-08-19-security-lifecycle-investigation.md. Inspected contents are exact-base acceptance bookkeeping, not executable tests or current runtime authority; remove with the closed parent. |
| `plans/2026-08-19-security-lifecycle-investigation-evolved-owners.tsv` | Old test evolution/RED-expectation ledger for completed 2026-08-19-security-lifecycle-investigation.md. Inspected contents are exact-base acceptance bookkeeping, not executable tests or current runtime authority; remove with the closed parent. |
| `plans/2026-08-19-security-lifecycle-investigation-focused-paths.tsv` | Frozen focused-test path inventory for completed 2026-08-19-security-lifecycle-investigation.md. Inspected contents are exact-base acceptance bookkeeping, not executable tests or current runtime authority; remove with the closed parent. |
| `plans/2026-08-19-security-lifecycle-investigation-frontend-additions.nodes` | Historical added-test ID list for completed 2026-08-19-security-lifecycle-investigation.md. Inspected contents are exact-base acceptance bookkeeping, not executable tests or current runtime authority; remove with the closed parent. |
| `plans/2026-08-19-security-lifecycle-investigation-frontend-removals.nodes` | Historical removed-test ID list for completed 2026-08-19-security-lifecycle-investigation.md. Inspected contents are exact-base acceptance bookkeeping, not executable tests or current runtime authority; remove with the closed parent. |
| `plans/2026-08-19-security-lifecycle-investigation-owned-paths.tsv` | Pinned path/action/base-hash ledger for completed 2026-08-19-security-lifecycle-investigation.md. Inspected contents are exact-base acceptance bookkeeping, not executable tests or current runtime authority; remove with the closed parent. |
| `plans/2026-08-19-security-lifecycle-investigation-protected.paths` | Frozen protected-path list for completed 2026-08-19-security-lifecycle-investigation.md. Inspected contents are exact-base acceptance bookkeeping, not executable tests or current runtime authority; remove with the closed parent. |
| `plans/2026-08-19-security-lifecycle-investigation-route-additions.tsv` | Historical route delta list for completed 2026-08-19-security-lifecycle-investigation.md. Inspected contents are exact-base acceptance bookkeeping, not executable tests or current runtime authority; remove with the closed parent. |
| `plans/2026-08-19-security-lifecycle-investigation-route-removals.tsv` | Historical route delta list for completed 2026-08-19-security-lifecycle-investigation.md. Inspected contents are exact-base acceptance bookkeeping, not executable tests or current runtime authority; remove with the closed parent. |
| `plans/2026-08-19-security-lifecycle-investigation.md` | Header records Tasks 0-8 and approved live migration complete. Keep current lifecycle design/storage authorities; retire this execution ledger with its ten attachments. |
| `plans/2026-08-23-ticker-identity-continuation.md` | Implementation status records Tasks 0-7 and bounded repairs complete; retained identity design and current transition implementation are the authorities. |
| `plans/2026-08-25-trusted-lifecycle-automation-real-source-canary.md` | One-time canary authorization is explicitly consumed by the completed real-source repair and priority-map:1492; must never be reused as live authorization. |
| `plans/2026-08-25-trusted-lifecycle-automation-real-source-repair-additions.nodes` | Historical added-test ID list for completed 2026-08-25-trusted-lifecycle-automation-real-source-repair.md. Inspected contents are exact-base acceptance bookkeeping, not executable tests or current runtime authority; remove with the closed parent. |
| `plans/2026-08-25-trusted-lifecycle-automation-real-source-repair-evolved-owners.tsv` | Old test evolution/RED-expectation ledger for completed 2026-08-25-trusted-lifecycle-automation-real-source-repair.md. Inspected contents are exact-base acceptance bookkeeping, not executable tests or current runtime authority; remove with the closed parent. |
| `plans/2026-08-25-trusted-lifecycle-automation-real-source-repair-owned-paths.tsv` | Pinned path/action/base-hash ledger for completed 2026-08-25-trusted-lifecycle-automation-real-source-repair.md. Inspected contents are exact-base acceptance bookkeeping, not executable tests or current runtime authority; remove with the closed parent. |
| `plans/2026-08-25-trusted-lifecycle-automation-real-source-repair.md` | Completion section records extractor-v2 implementation at 1ec76167 and four real-source tests; retain test fixtures/code, not old execution attachments. |
| `plans/2026-08-25-trusted-lifecycle-automation-stage-2-additions.nodes` | Historical added-test ID list for completed 2026-08-25-trusted-lifecycle-automation-stage-2.md. Inspected contents are exact-base acceptance bookkeeping, not executable tests or current runtime authority; remove with the closed parent. |
| `plans/2026-08-25-trusted-lifecycle-automation-stage-2-evolved-owners.tsv` | Old test evolution/RED-expectation ledger for completed 2026-08-25-trusted-lifecycle-automation-stage-2.md. Inspected contents are exact-base acceptance bookkeeping, not executable tests or current runtime authority; remove with the closed parent. |
| `plans/2026-08-25-trusted-lifecycle-automation-stage-2-focused-paths.tsv` | Frozen focused-test path inventory for completed 2026-08-25-trusted-lifecycle-automation-stage-2.md. Inspected contents are exact-base acceptance bookkeeping, not executable tests or current runtime authority; remove with the closed parent. |
| `plans/2026-08-25-trusted-lifecycle-automation-stage-2-owned-paths.tsv` | Pinned path/action/base-hash ledger for completed 2026-08-25-trusted-lifecycle-automation-stage-2.md. Inspected contents are exact-base acceptance bookkeeping, not executable tests or current runtime authority; remove with the closed parent. |
| `plans/2026-08-25-trusted-lifecycle-automation-stage-2-protected.paths` | Frozen protected-path list for completed 2026-08-25-trusted-lifecycle-automation-stage-2.md. Inspected contents are exact-base acceptance bookkeeping, not executable tests or current runtime authority; remove with the closed parent. |
| `plans/2026-08-25-trusted-lifecycle-automation-stage-2.md` | Status/Authority:21 records offline admission complete at ab6654c0 despite many unchecked template steps; test-required August 24 spec survives. |
| `plans/2026-08-25-trusted-lifecycle-automation-stage-3-additions.nodes` | Historical added-test ID list for completed 2026-08-25-trusted-lifecycle-automation-stage-3.md. Inspected contents are exact-base acceptance bookkeeping, not executable tests or current runtime authority; remove with the closed parent. |
| `plans/2026-08-25-trusted-lifecycle-automation-stage-3-evolved-owners.tsv` | Old test evolution/RED-expectation ledger for completed 2026-08-25-trusted-lifecycle-automation-stage-3.md. Inspected contents are exact-base acceptance bookkeeping, not executable tests or current runtime authority; remove with the closed parent. |
| `plans/2026-08-25-trusted-lifecycle-automation-stage-3-focused-paths.tsv` | Frozen focused-test path inventory for completed 2026-08-25-trusted-lifecycle-automation-stage-3.md. Inspected contents are exact-base acceptance bookkeeping, not executable tests or current runtime authority; remove with the closed parent. |
| `plans/2026-08-25-trusted-lifecycle-automation-stage-3-owned-paths.tsv` | Pinned path/action/base-hash ledger for completed 2026-08-25-trusted-lifecycle-automation-stage-3.md. Inspected contents are exact-base acceptance bookkeeping, not executable tests or current runtime authority; remove with the closed parent. |
| `plans/2026-08-25-trusted-lifecycle-automation-stage-3-protected.paths` | Frozen protected-path list for completed 2026-08-25-trusted-lifecycle-automation-stage-3.md. Inspected contents are exact-base acceptance bookkeeping, not executable tests or current runtime authority; remove with the closed parent. |
| `plans/2026-08-25-trusted-lifecycle-automation-stage-3.md` | All 50 tasks checked; later Stage 4/5 completion and current decision/worker owners supersede this exact-base test ledger. |
| `plans/2026-08-25-trusted-lifecycle-automation-stage-4-additions.nodes` | Historical added-test ID list for completed 2026-08-25-trusted-lifecycle-automation-stage-4.md. Inspected contents are exact-base acceptance bookkeeping, not executable tests or current runtime authority; remove with the closed parent. |
| `plans/2026-08-25-trusted-lifecycle-automation-stage-4-evolved-owners.tsv` | Old test evolution/RED-expectation ledger for completed 2026-08-25-trusted-lifecycle-automation-stage-4.md. Inspected contents are exact-base acceptance bookkeeping, not executable tests or current runtime authority; remove with the closed parent. |
| `plans/2026-08-25-trusted-lifecycle-automation-stage-4-focused-paths.tsv` | Frozen focused-test path inventory for completed 2026-08-25-trusted-lifecycle-automation-stage-4.md. Inspected contents are exact-base acceptance bookkeeping, not executable tests or current runtime authority; remove with the closed parent. |
| `plans/2026-08-25-trusted-lifecycle-automation-stage-4-owned-paths.tsv` | Pinned path/action/base-hash ledger for completed 2026-08-25-trusted-lifecycle-automation-stage-4.md. Inspected contents are exact-base acceptance bookkeeping, not executable tests or current runtime authority; remove with the closed parent. |
| `plans/2026-08-25-trusted-lifecycle-automation-stage-4-protected.paths` | Frozen protected-path list for completed 2026-08-25-trusted-lifecycle-automation-stage-4.md. Inspected contents are exact-base acceptance bookkeeping, not executable tests or current runtime authority; remove with the closed parent. |
| `plans/2026-08-25-trusted-lifecycle-automation-stage-4.md` | Priority-map:1497 explicitly closes Stage 4 at b8c01499; remaining generic checkbox does not reopen the delivered transition/activity/translation checkpoint. |
| `plans/2026-08-25-trusted-lifecycle-automation-stage-5-additions.nodes` | Historical added-test ID list for completed 2026-08-25-trusted-lifecycle-automation-stage-5.md. Inspected contents are exact-base acceptance bookkeeping, not executable tests or current runtime authority; remove with the closed parent. |
| `plans/2026-08-25-trusted-lifecycle-automation-stage-5-evolved-owners.tsv` | Old test evolution/RED-expectation ledger for completed 2026-08-25-trusted-lifecycle-automation-stage-5.md. Inspected contents are exact-base acceptance bookkeeping, not executable tests or current runtime authority; remove with the closed parent. |
| `plans/2026-08-25-trusted-lifecycle-automation-stage-5-focused-paths.tsv` | Frozen focused-test path inventory for completed 2026-08-25-trusted-lifecycle-automation-stage-5.md. Inspected contents are exact-base acceptance bookkeeping, not executable tests or current runtime authority; remove with the closed parent. |
| `plans/2026-08-25-trusted-lifecycle-automation-stage-5-frontend-additions.tests` | Historical added-test ID list for completed 2026-08-25-trusted-lifecycle-automation-stage-5.md. Inspected contents are exact-base acceptance bookkeeping, not executable tests or current runtime authority; remove with the closed parent. |
| `plans/2026-08-25-trusted-lifecycle-automation-stage-5-owned-paths.tsv` | Pinned path/action/base-hash ledger for completed 2026-08-25-trusted-lifecycle-automation-stage-5.md. Inspected contents are exact-base acceptance bookkeeping, not executable tests or current runtime authority; remove with the closed parent. |
| `plans/2026-08-25-trusted-lifecycle-automation-stage-5-protected.paths` | Frozen protected-path list for completed 2026-08-25-trusted-lifecycle-automation-stage-5.md. Inspected contents are exact-base acceptance bookkeeping, not executable tests or current runtime authority; remove with the closed parent. |
| `plans/2026-08-25-trusted-lifecycle-automation-stage-5-repair-additions.nodes` | Historical added-test ID list for completed 2026-08-25-trusted-lifecycle-automation-stage-5-repair.md. Inspected contents are exact-base acceptance bookkeeping, not executable tests or current runtime authority; remove with the closed parent. |
| `plans/2026-08-25-trusted-lifecycle-automation-stage-5-repair-evolved-owners.tsv` | Old test evolution/RED-expectation ledger for completed 2026-08-25-trusted-lifecycle-automation-stage-5-repair.md. Inspected contents are exact-base acceptance bookkeeping, not executable tests or current runtime authority; remove with the closed parent. |
| `plans/2026-08-25-trusted-lifecycle-automation-stage-5-repair-focused-paths.tsv` | Frozen focused-test path inventory for completed 2026-08-25-trusted-lifecycle-automation-stage-5-repair.md. Inspected contents are exact-base acceptance bookkeeping, not executable tests or current runtime authority; remove with the closed parent. |
| `plans/2026-08-25-trusted-lifecycle-automation-stage-5-repair-owned-paths.tsv` | Pinned path/action/base-hash ledger for completed 2026-08-25-trusted-lifecycle-automation-stage-5-repair.md. Inspected contents are exact-base acceptance bookkeeping, not executable tests or current runtime authority; remove with the closed parent. |
| `plans/2026-08-25-trusted-lifecycle-automation-stage-5-repair.md` | All 23 tasks checked and priority-map:1493 records repaired offline admission complete; required repaired semantics remain in August 24 spec section 16. |
| `plans/2026-08-25-trusted-lifecycle-automation-stage-5.md` | All 34 tasks checked; priority-map:1495 explicitly labels original packet historical and superseded for cutover. |
| `plans/2026-08-26-lifecycle-automated-disposition.md` | Unchecked execution template is superseded by August 30 accepted listing/honesty continuation (priority-map:1487) and September target-first investigation; retain the August 26/28 design contracts. |
| `plans/2026-08-26-lifecycle-content-translation.md` | Old implementation checklist is superseded by completed continuation and shared content-translation/runtime contracts; translation itself is not retired. |
| `plans/2026-08-27-explicit-effort-routing.md` | 35 tasks checked and later four-task routing implementation owns actual execution selection. Retain the explicit-effort design and runtime admission policy. |
| `plans/2026-08-27-lifecycle-honesty-repair.md` | Priority-map:1487 explicitly supersedes August 27 reviewed-RED defects with post-review GREEN; stale unchecked repair template is not current backlog. |
| `plans/2026-08-28-lifecycle-listing-authority.md` | 68 implementation checks complete and August 29-30 admission closed; preserve the test-linked listing spec and its normative design dependencies. |
| `plans/2026-08-30-massive-config-authority.md` | Offline closeout and August 30 live host/brand acceptance are recorded; keep the configuration spec because the required listing spec uses it. |
| `plans/2026-08-31-lifecycle-control-plane-review.html` | HTML presentation copy of the retained Markdown review; no current code/test consumer. Preserve review findings in Markdown, not its standalone rendered page. |
| `plans/2026-09-01-lifecycle-primary-detail-and-lazy-audit.md` | 27 checked implementation steps; current closed detail/audit API and later independent investigation supersede the execution checklist. Keep applicable detail design. |
| `plans/2026-09-03-code-execution-convergence.md` | Agent Python execution is now withheld and old generator retired; tool catalog and retained packaged-sandbox spec carry the continuing safety constraint. |
| `plans/2026-09-03-codex-spark-content-translation.md` | Explicit September 19 retirement notice says do not reimplement; keep generic translation, usage display and current model/runtime authorities. |
| `plans/2026-09-07-lifecycle-attended-write-concurrency.md` | Measured-correction section and priority-map:1401 record bounded concurrency repair; current investigation/store tests carry the behavior. |
| `plans/2026-09-07-lifecycle-web-instrument-scoping.md` | All six steps checked and priority-map:1395 records instrument/date binding verified; current investigation implementation retains the constraints. |
| `plans/2026-09-09-task-route-authority-repair.md` | Offline implementation explicitly complete at b669d455 and locally merged per current map; retain separate hand-test plan for unresolved acceptance. |
| `plans/2026-09-10-abandoned-leaf-cleanup.md` | 19 checked cleanup steps; historical removal checklist, with current absence/retirement tests retaining boundaries. Generic final checkbox is not new feature work. |
| `plans/2026-09-10-sec-intake-entrypoint-cleanup.md` | All 25 tasks checked; obsolete company-event/unmounted entrypoints removed while current SEC/investigation owners survive. |
| `plans/2026-09-10-sec-retention-inventory-and-helper-cleanup.md` | All 20 tasks checked; scoped inventory/helper/HTTP cleanup is closed. SEC retention and operation safety remain in retained SEC spec and operations guide. |
| `plans/2026-09-11-current-journal-and-sec-foundation.md` | All 24 tasks checked; current journal/source foundation implemented. Keep current SEC substrate/operations authorities, not the build checklist. |
| `plans/2026-09-11-obsolete-execution-cleanup.md` | All 20 tasks checked; fixed orchestrator/wrapper retirement is historical and protected by current tests. |
| `plans/2026-09-11-sec-durable-acquisition.md` | All 24 tasks checked and retained SEC substrate status records delivered durable acquisition; current store/capture code and operations guide are the authorities. |
| `plans/2026-09-11-sec-query-settings.md` | All 22 tasks checked with execution-status closeout; receipt-bound query/Settings contract remains in retained SEC substrate/operations docs. |
| `plans/2026-09-11-sec-structured-source-core.md` | All 27 tasks checked and completed core recorded in SEC substrate; does not authorize deletion of still-mounted SEC runtime. |
| `plans/2026-09-12-research-output-boundary.md` | 23 checks complete; retained output-boundary design and security hardening docs preserve shared result/redaction contract. Execution checklist is redundant. |
| `plans/2026-09-12-sec-document-reading.md` | All 21 tasks checked and priority-map current SEC continuation explicitly records all task/review gates approved. Preserve live SEC design and read/citation tests. |
| `plans/2026-09-13-file-news-boundary-cleanup.md` | All ten tasks checked; file/news boundary cleanup is implemented and current normalized-news owners are retained. |
| `plans/2026-09-13-maintenance-closures.md` | All 15 tasks checked; maintenance issue fixes are closed. Retain runtime policy, engineering issue register and startup/admission tests. |
| `plans/2026-09-13-news-routing-cleanup.md` | All eight tasks checked; initial not-implemented boilerplate is stale. Current news routes and root policy supersede this obsolete-setting retirement checklist. |
| `plans/2026-09-13-sec-research-citations.md` | Header explicitly implementation and acceptance complete through 5235705c; preserve SEC citation runtime/tests and substrate authority, convert its status backlink to historical prose. |
| `plans/2026-09-14-lifecycle-locale-cleanup.md` | All five tasks checked; old translation-key removal is complete. Current i18n decision and current resources remain. |
| `plans/2026-09-14-news-client-cleanup.md` | All 12 tasks checked; live client ownership and CLI status are now implemented, with runtime policy retaining source-free launch expectations. |
| `plans/2026-09-14-obsolete-config-preflight-cleanup.md` | All six tasks checked; bounded obsolete config/preflight leaf removal, not current runtime admission authority. |
| `plans/2026-09-14-private-sqlite-runtime.md` | Explicit superseded deployment notice; September 15 prebuilt direction and current runtime operations guides replace self-built activation. |
| `plans/2026-09-14-sql-census-static-ddl.md` | All six tasks checked; exact static-DDL census behavior is in current repository SQL inventory/tests. |
| `plans/2026-09-20-financial-datasets-freshness.md` | Implemented at bd316536; its original default is explicitly superseded by September 21 local reuse. Retained reuse/governance docs own the current boundary. |
| `plans/2026-09-21-data-capability-catalog.md` | All four steps checked and Result explicitly fast-forwarded 5ab98bdb; durable owner is root acquisition guide. Preserve broader source-routing work in current backlog. |
| `plans/2026-09-21-data-source-routing.md` | All seven steps checked; financial routing implementation is complete. Root guide and retained financial design own broader source controls and selected-provider behavior. |
| `specs/2026-06-28-ibkr-news-10172-capture-design.md` | Proposed header is stale: paired plan explicitly completed, typed IBKR source/adapter behavior and tests exist; current news limitations guide owns user-facing semantics. |
| `specs/2026-07-17-db-derived-universe-tickers-core-retirement-design.md` | Explicit LIVE COMPLETE; old tickers-core cutover is historical, while current active-universe/membership runtime and tracking design remain retained. |
| `specs/2026-07-24-i18n-4-5-remaining-surfaces-design.md` | Explicit LIVE COMPLETE; a historical tranche row in the retained i18n decision is not a live dependency. Remove/reword that checkpoint link while preserving policy. |
| `specs/2026-07-25-sa-extension-reliability-control-clarity-design.md` | Explicit July 25 live completion; current root SA guides and newer coordination/body-recovery designs own active behavior. Old plan/evidence links are provenance only. |
| `specs/2026-07-29-lifespan-stall-causal-diagnosis-design.md` | EIR-005 closed with native-versus-sandbox cause in engineering issue register; draft closeout-next heading is superseded. |
| `specs/2026-08-08-oauth-lifecycle-quota-truth-design.md` | Explicit LIVE COMPLETE; current LLM/auth/runtime authorities preserve token, quota and failure boundaries without this execution-era design. |
| `specs/2026-08-08-provider-smoke-candidate-truth-design.md` | Explicit LIVE COMPLETE. The pre-cleanup EIR-006 allowlist named it without reading it; the October 1 correction removes that stale allowance and a missing evidence path, with a regression against future nonexistent allowances. |
| `specs/2026-08-09-oauth-usage-recovery-sticky-inset-design.md` | Stale re-review-pending header is overtaken by paired August 10 plan closing Tasks 0-6/cutover. No unresolved native-session feature is owned here. |
| `specs/2026-08-09-settings-navigation-warm-cache-design.md` | Explicit LIVE COMPLETE at b4c81e1c; current Settings implementation/tests and canonical navigation design retain the contract. |
| `specs/2026-08-13-macro-refresh-scheduler-design.md` | Explicit COMPLETE/merged/closeout GREEN; retain current MACRO_FRED_PRODUCT_SEMANTICS and scheduler/runtime policy. |
| `specs/2026-08-13-sa-health-schedule-layout-design.md` | Implemented/merged old health layout; later Settings/source truthfulness delivery and maintained acquisition/SA guides supersede the old closeout-next record. |
| `specs/2026-08-27-lifecycle-honesty-repair-design.md` | August 30 post-review GREEN explicitly closes the reviewed honesty defects; retained August 26/28 contracts/current tests carry evidence validation. No incoming authority beyond deleting repair plan. |
| `specs/2026-09-02-codex-spark-content-translation-design.md` | Explicit September 19 retirement notice; optional Spark execution is withdrawn. Preserve generic card/content translation and current runtime admission docs. |
| `specs/2026-09-14-private-sqlite-runtime-design.md` | Explicit historical/superseded self-build contract; current RUNTIME_AND_RECENT_COLLECTION_POLICY and SQLITE_RUNTIME_OPERATIONS replace deployment authority. |

## Maintenance Rules

- Update this index when a retained document changes ownership or is retired.
- Keep runtime retirement separate from deletion of its completed build checklist.
- Keep verification logs, screenshots, temporary test inventories and private
  operational snapshots outside Git. Do not make tests import those artifacts.
- A remaining historical citation is provenance only, not a missing runtime file.
- No push or merge of this cleanup occurs before the requested independent review.
