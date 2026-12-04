# Engineering Issue Register

> **Status**: ADOPTED - INDEPENDENT REVIEW GREEN 2026-07-25
> **Created**: 2026-07-25
> **Purpose**: Single owner for small, evidenced engineering debt that does not
> yet justify a dedicated workstream in `PROJECT_PRIORITY_MAP.md`.

## 1. Boundary

This register is not a second priority map and is not an exception list for
known failures. It owns only bounded issues that can be reproduced today and
can normally be repaired in a grouped maintenance batch.

The following do not belong here:

- product ideas or unverified reports;
- active slices and workstreams already owned by `PROJECT_PRIORITY_MAP.md`;
- permanent verification rules already owned by a spec or test;
- historical observations that have already been resolved; and
- contract violations, unresolved design decisions, database/schema changes,
  authority changes, or protected-boundary changes. Those must be promoted to
  a reviewed slice before implementation.

`PROJECT_PRIORITY_MAP.md` remains the resolver for what happens next. It links
here rather than duplicating individual small issues.

## 2. Admission And Lifecycle Rules

### 2.1 Admission requires evidence

An issue enters only when it has both:

1. a deterministic reproduction command or a stable `file:line` source fact;
2. a concrete impact statement.

An unverified observation remains outside the register until those facts
exist. A reviewer must be able to reproduce the evidence without relying on
conversation history.

### 2.2 Counts are dated observations

Every count, ID set, timestamp, or database-derived quantity records its
`observed_at` date. It is never an acceptance constant. The implementing batch
must rederive it before changing product code and stop if the issue shape has
materially changed.

### 2.3 Promotion is mechanical

Promote an entry to a separately reviewed slice when any one is true:

1. it violates an existing product or safety contract;
2. it needs a product/design decision;
3. it touches a byte-gated owner, authority source, database schema, migration,
   or another protected boundary.

Promotion removes the implementation details from this register. The entry
keeps only a link to its new canonical owner and moves to `promoted`.

### 2.4 Batching does not waive tests

Batching removes repeated spec/plan overhead. Every repaired behavior still
requires a named regression test or a documented reason why an existing named
test already owns it. A batch may not use this register to bypass review.

### 2.5 Closure requires evidence

An entry closes only with the commit that repaired or deliberately retired it,
the exact verification command, and the observed passing result. `Fixed`,
`cannot reproduce`, and `obsolete` without evidence are not closure states.

### 2.6 Open entries need a next owner

Every `open` entry has an owning batch or a concrete revalidation trigger plus
a next action. An entry with neither is invalid and must be promoted, closed,
or removed as unverified. This is the anti-graveyard rule.

## 3. Fields And Statuses

Each entry records:

| Field | Meaning |
|---|---|
| `id` | Stable `EIR-NNN` identifier. Never reuse a retired ID. |
| `status` | `open`, `promoted`, `closed`, or `invalidated`. |
| `observed_at` | Date of the currently cited observation. |
| `impact` | User, correctness, operability, or maintenance consequence. |
| `evidence` | Reproduction command and/or canonical source reference. |
| `owner` | Owning maintenance batch or promoted workstream. |
| `next_action` | Smallest concrete action that advances the entry. |
| `closure_evidence` | Empty while open; commit, command, and result at close. |

## 4. Entries

### EIR-001 - Retire unreachable `.page-head*` CSS

- `status`: `closed`
- `observed_at`: `2026-07-25`
- `impact`: Dead selectors preserve a second, obsolete page-header vocabulary
  beside the shipped `.ui-page-header*` primitive and make responsive CSS
  audits noisier.
- `evidence`:
  - original observation: definitions remained in desktop/mobile rules;
    revalidation at `5526bc40` located five rules at `styles.css:950` and
    `styles.css:1404`, with no live exact-class consumer;
  - reproduce the live-owner census with:

    ```bash
    rg -n 'className="page-head|className="page-head-actions' \
      apps/arkscope-web/src --glob '*.tsx' --glob '!*.test.tsx'
    ```

    Expected on the observation date: no output. `detailpage-head` and
    `.ui-page-header*` are different owners and do not count.
- `owner`: September13 maintenance closures, product commit `eec66b9e`.
- `next_action`: none for this scope. The broader CSS census is separate.
- `closure_evidence`: `retiredPageHeader.test.tsx` records desktop/media
  absence and real PageHeader/detail-header positive controls. Five rules,
  23 lines removed; all908 retained rules/2857 declarations unchanged. Actual
  assertion RED and two independent restored-rule failures precede final GREEN.
  Commands from `apps/arkscope-web`: `npm test` ->1779P/124files,
  `npm run typecheck` ->0, `npm run build` ->0 (existing chunk-size warning).
  Controller focused rerun38P; ten real-component Chromium before/after pairs
  at320/390/760/761/1440px have identical pixels/geometry and no overlap.
  Independent task review approved. Exact commands, environments, source hashes,
  screenshots and failed-run dispositions are sealed in
  `docs/superpowers/evidence/2026-09-13-maintenance-closures/`.

### EIR-002 - Eliminate the environment-dependent non-green backend baseline

- `status`: `closed`
- `observed_at`: `2026-07-31`
- `impact`: Before closure, the full backend suite was not green and changed
  classification across mounted-data/config environments. The native boundary
  had 27 known failures, forcing every change review to reconstruct
  failure-set equivalence and risking concealment of a new failure inside
  familiar noise.
- `evidence`:
  - `docs/design/PROJECT_PRIORITY_MAP.md:527` records that the two 31-ID sets
    were byte-identical while the absolute classification was environment
    dependent;
  - rederive before work in two clean, equally configured archives with:

    ```bash
    pytest -q
    ```

    Capture normalized failed/error node IDs, environment inputs, and the run
    date. Neither `31` nor any historical family count is an allowlist.
  - a fresh native census at `3092fb4128dad9a2579f267e915519fa9cdf648c`
    collected `4739` nodes at SHA-256
    `a72bbd36dfad3d36aee2e6630e6024ec9fb4e910bebaf1363d44df8a1aa204dd`
    and reproduced exactly `27` non-passing IDs at SHA-256
    `7aafce5d2cba923480cc1fb6221bce4f5a33e0bf61c06cf94227cafefe227f15`;
  - 26 IDs trace to the 2026-02-05 real-repository-data tests in `74433f84`;
    one ID is the moving-window test introduced by `e6d99342`; and
  - the approved repair records exact collection `4730/c34de9a0...`, native
    `4658 passed / 72 skipped / 0 failed`, an empty non-passing stream,
    protected anchors `94 passed / 18 skipped`, and exact artifact
    quarantine/restoration;
  - Task 7 fast-forwarded exact reviewed tip `99bc071e` and reproduced
    `4730/c34de9a0...` plus focused `123/123`. A real scheduler write during the
    run separately proved the production main root is not a frozen data boundary.
- `owner`: closed by the EIR-002 green-backend-baseline slice.
- `next_action`: none. Treat any later canonical non-passing node as a new
  regression or separately classified register item, not inherited debt.
- `closure_evidence`:
  - amendment `038f0c21` received independent GREEN review;
  - test-fix commit `c18f8eb0` changed only the stale `.found` assertion to
    `data_source == "none"` and the data-bearing owning node passed;
  - a fresh exact-tip worktree with no `config/.env`, empty `data/`, and only
    the pinned `node_modules` toolchain reproduced collection
    `4730/c34de9a0...`, focused `123/123`, native
    `4658 passed / 72 skipped / 0 failed`, protected
    `94 passed / 18 skipped`, and empty non-passing SHA `e3b0c442...`;
  - the full reporter recorded all `4730` nodes seen with exit status zero;
    and
  - all 638 generated repo-relative files were manifested and quarantined by
    exact path, with original/quarantined path-plus-SHA streams both
    `6ca72947...`; pre/restored status, ignored inventory, data inventory,
    symlinks, and toolchain identities matched.

### EIR-003 - Audit the 89 I18N-2-era Settings copy rewrites

- `status`: `open`
- `observed_at`: `2026-07-25`
- `impact`: These are copy-quality candidates, not known correctness defects.
  They predate the I18N-3 Traditional-Chinese byte-preservation rule, so awkward
  or unnecessary rewrites could remain without an explicit linguistic review.
- `evidence`:
  - `docs/design/PROJECT_PRIORITY_MAP.md:533` records the post-release audit and
    the dated `89` observation;
  - `docs/superpowers/specs/2026-07-20-app-wide-i18n-decision.md:234-240`
    records that I18N-2 predates the general byte-preservation rule;
  - original visible literals remain recoverable from commit `ac578581`.
- `owner`: future bilingual copy-quality maintenance batch.
- `next_action`: regenerate the I18N-2 comparison from `ac578581`, produce an
  exact key-by-key ledger, classify each difference as intentional,
  terminology-required, recomposed, or review-needed, and change only the
  reviewed subset. Do not bulk-revert resources.
- `closure_evidence`: none.

### EIR-004 - Distinguish a calibration model refusal from a retryable outage

- `status`: `open`
- `observed_at`: `2026-07-25`
- `impact`: Calibration now preserves the durable typed `model_refusal`
  outcome, but the UI presents it with the same generic turn-failure title as
  transient responder errors. That can imply that repeating the unchanged
  request is useful even when the model deterministically declined it.
- `evidence`:
  - `src/api/routes/investor_profile_calibration.py` now returns HTTP `502`,
    stores `model_refusal`, and exposes only a fixed safe diagnostic; the named
    contract is
    `test_calibration_refusal_records_model_refusal_instead_of_generic_failure`;
  - `apps/arkscope-web/src/InvestorProfilePanel.tsx:153-164` maps every
    `ErrorScope` value of `turn` to
    `investor.workspace.errors.turn` without inspecting the typed code;
  - the only rendered copy is the generic string at
    `apps/arkscope-web/src/i18n/resources/zh-Hant/settings.ts:921` and
    `apps/arkscope-web/src/i18n/resources/en/settings.ts:922`.
- `owner`: next Investor Profile-owned UI slice.
- `next_action`: define refusal-specific localized guidance and the retry or
  answer-edit action it permits, then add a named mounted UI contract. Do not
  expose raw model name, stop details, or Provider prose.
- `closure_evidence`: none.

### EIR-005 - Diagnose the intermittent full-suite TestClient portal stall

- `status`: `closed`
- `observed_at`: `2026-07-29`; independently revalidated `2026-07-30`;
  execution-boundary cause closed `2026-07-31`.
- `impact`: A backend run inside the Codex managed sandbox can stop before or
  during event-loop work because that boundary rejects Unix-socket self-pipe
  sends. This repeatedly blocked unrelated product verification. Native
  execution completes the same suite; no desktop startup defect was found.
- `evidence`:
  - three pre-experiment dumps and the frozen 80-trial matrix are recorded in
    `docs/superpowers/evidence/2026-07-29-lifespan-stall-causal-diagnosis.md`;
  - the independently reconstructed matrix selected
    `V6 ambient_or_machine_state_dominates`: every A/B and E/B cell produced
    `10/10` matching stalls, while E0 proved no leaker thread and E1 proved one;
  - the reviewer later observed three non-stall A0B0 replays, but supplied no
    raw coordinates, so that report is not the admission authority;
  - Section 13.2 of the evidence records a fresh exact-controller A0B0 replay
    with three further six-flag matching stalls and immutable nine-file
    manifest `ed2f1067...`; and
  - each fresh dump stops at
    `Future.result -> _spawn_task_from_thread -> start_task_soon ->
    TestClient.__enter__`, with the portal thread idle in `select()` and no
    pyrate-limiter thread;
  - the exact 942-byte wakeup probe at SHA-256 `10647c1e...` produced
    `callback_fired=false`, `_ready=1`, and zero wake bytes in `3/3` managed
    sandbox runs, while the identical bytes produced `true`, `_ready=0`, and
    zero residual bytes in `3/3` native runs;
  - direct `socket.socketpair().sendall()` returned
    `PermissionError: [Errno 1] Operation not permitted` only in the managed
    sandbox and completed natively; and
  - the unchanged price-v3 runner then completed all eight native tiers on
    their first attempts: `4722` admitted nodes, `27` known EIR-002
    non-passing nodes, SHA-256 `7aafce5d...`, and no unresolved tier.
- `owner`: closed. Backend admission that exercises cross-thread asyncio or
  AnyIO wakeups must use the native execution boundary, not the incompatible
  managed sandbox.
- `next_action`: none for EIR-005. If the sandbox policy changes, rerun the
  pinned wakeup probe before treating sandbox and native results as
  interchangeable. EIR-002 remains the independent owner of the 27 non-green
  data-fixture nodes.
- `closure_evidence`:
  - docs-only evidence and Task 0 commit
    `381de752dc40ceb61a37033ed090b25c95d1b140`;
  - exact sandbox/native probe and syscall artifacts verified `12/12` from
    `/tmp/eir005-sandbox-boundary-closeout-20260731/manifest.sha256`
    (`4806f3d6...`);
  - unchanged native v3 `run-side` returned `complete=true`, selected all
    eight first attempts, unresolved `[]`, non-passing `27/7aafce5d...`; and
  - the canonical lifespan diagnosis remains recorded in
    `docs/superpowers/evidence/2026-07-29-lifespan-stall-causal-diagnosis.md`
    Section 14.

### EIR-006 - Stop presenting a historical CSV close as a current valuation input

- `status`: `closed`
- `observed_at`: `2026-07-31`
- `impact`: The former detailed-valuation tool could calculate
  market cap and related valuation ratios from the last close in a historical
  repository CSV while describing that value as current. On the observation
  date, the newest CSV bar was 2026-07-02. A cache miss can therefore turn a
  stale close into valuation output and persist the result in the 90-day
  financial cache without exposing price age or provenance.
- `evidence`:
  - `src/tools/analysis_tools.py:598-692` calls
    `FinancialMetricsCalculator.get_metrics_dict()` on a cache miss and uses
    its market-cap result;
  - `data_sources/financial_metrics_calculator.py:983-1040` calculates market
    cap from `_get_current_price_ibkr()` when the historical fundamentals
    snapshot lacks market cap;
  - `data_sources/financial_metrics_calculator.py:44-97` selects the newest
    matching file under `data/prices/15min` or `data/prices/hourly`, returns
    its final close, and labels it current without a freshness test; and
  - the 2026-07-31 read-only census found 225 15-minute CSVs for 150 tickers
    with a global latest timestamp of `2026-07-02T10:15:00-04:00`;
  - the 2026-08-01 consumer census found that the former peer-ranking tool,
    `daily_update`, and `FileBackend` also inherit or advertise the old price
    path, while current training does not consume the 300 price CSVs;
  - current training help, data/formula guides, and the canonical local-first
    workbench spec still advertise retired repository price paths or authority;
  - Settings, Ticker Detail, Dashboard through `GET /status`, and the registered
    ticker-coverage tool still project the retired `fundamentals` table even
    though the stored-only product route accepts only positive SEC annual cache
    rows, and Settings still includes a retired 2026-06-27 fundamentals sync
    row in its update summary;
  - the raw-ticker CSV view contained 2,314,293 unique 15-minute keys and 161
    apparent SQLite differences; after current aliases, the canonical view
    contained 2,298,763 unique keys, all represented in `market_data.db`, with
    176 conflicting duplicate keys and 43 SQLite differences (23 volume-only,
    20 including OHLC) left intentionally unreconciled under the
    SQLite-authority ruling; and
  - 75 hourly CSVs contain unique 2023 history, which the user explicitly
    chose to discard rather than migrate.
- `owner`: closed by the EIR-006 valuation-price-truth and physical-closeout
  line.
- `next_action`: none for EIR-006. Scheduled fundamentals ingestion and the
  Financial Datasets metered-request policy remain separate capability slices;
  they must not reconnect the retired CSV or legacy-fundamentals authorities.
- `closure_evidence`:
  - design authority
    `124622bc90f240f1e3f4297b5ba8b573e5f7549e` and independently cleared plan
    `e261abc25de5fdc608feea7bbe68fe230cb05789` define the hard cutover and
    separately approved deletion boundary;
  - product cutover `ce88f72d9f9d710903533505371789d18cce953e`
    received independent review and canonical admission at
    `4581 collected/seen`, `4509 passed / 72 skipped / 0 failed`;
  - reviewed V3 execution tip
    `518ea76b94bba67a2c9b6e091fa5ef7bf3a80e5e` pins authority
    `9bfb3f2a...`, packet `99a813e8...`, controller `891edbe1...`, and the
    corrected post-restart rollback-asset order;
  - execution and closeout evidence commit
    `ef00f7f78716ff0485b89f46611f84aa07e9a508` records successful
    preflight/execute/verify/post-restart, exact `301`-file and `19/130/1`-row
    retirement, preserved 27-row cache classification, restored runtime and
    schedule, and absent durable rollback archive;
  - unlocked git-crypt census correction
    `68dfc1e512288eb6d4a8dbf72e51a23d82a335b3` classifies the sole newly
    visible dated reference as historical, passes both owner nodes, and keeps
    collection `4581/6e4994bb...`; focused re-review returned GREEN; and
  - final read-only review independently reproduced all absent targets, exact
    retained rows, truthful current/typed-unavailable selector behavior,
    stored-SEC projection, null retired sync, and zero residual archive.

### EIR-008 - Block release until temporary review admission is excluded

Number corrected in round 5B: EIR-007 was retired by the P0-E safety lifecycle
work and must never be reused. This is the trial-entry release prerequisite.

- `status`: promoted (release prerequisite; not a waiver or ordinary cleanup).
- `observed_at`: 2026-10-24.
- `impact`: shipping a dormant development authorization path is not equivalent
  to excluding it. A user-facing artifact must not expose the trial entry or an
  activatable special-admission path.
- `evidence`: `apps/arkscope-desktop/main.js:23` and `:108` launch
  `python -m src.api` with the source checkout as its working directory.
  `apps/arkscope-desktop/package.json` has an Electron start command, not a
  completed packaging exclusion. Development-only code is retained in
  `tools/dev/sa_review_trial/`; the in-process extension boundaries are documented
  in `docs/maintenance/SA_ARTICLE_REVIEW_TRIAL_ENTRY_DESIGN_20261024.md`.
- `owner`: release-packaging admission, governed by that reviewed trial-entry
  design and the user's Round 5A decision. This register does not authorize a
  packaging or product authority change.
- `next_action`: before packaging/release, demonstrate from the actual artifact
  that the development entry is excluded and the runtime extension cannot be
  activated through any shipped path. Audit imports and API/MCP/UI/CLI registries
  as well as artifact contents; configuration-off alone is insufficient. If this
  cannot be demonstrated, remove the trial entry before release, retaining Git
  history and audit evidence. Closed authorizations must remain unusable.
- `closure_evidence`: pending an artifact-level release check or reviewed removal;
  source-level guards and offline tests alone do not close this prerequisite.

### EIR-009 - Make comment-scope fixtures independent of the calendar date

- `status`: `open` (fixed in integration candidate; not yet integrated into master).
- `observed_at`: `2026-11-10`.
- `impact`: Scope tests unintentionally exercise expired-article admission as the
  calendar advances, hiding their intended current/closed/partial-period and
  acquisition-path assertions. This is a test-fixture defect, not permission to
  relax the production recency window.
- `evidence`:
  - reviewer (Fable 5.2) independently ran
    `pytest -q tests/test_sa_comment_acquisition_scope.py` on master
    `367d08ac02bda10a539e259f3b8b6e60084e270a` on the observation date:
    **52 failed, 114 passed**. This count is reviewer-reported; the integration
    work did not execute or modify the master working directory;
  - `scope_capture` used an old article/publication metadata date while
    acquisition eligibility uses today's America/New_York date. The two inputs
    crossed the production age boundary before the scope assertion;
  - candidate `6af0045748643d49a8cdc001587cd660b3ea8c2f` derives one current
    New York publication date and supplies it consistently to both the article
    fixture and metadata refresh. Production filtering is unchanged;
  - candidate verification is retained in
    `~/arkscope-reviews/sa-app-integration-20261110/sa-frozen-12.xml`
    and `VERIFICATION-FINAL.json`; the complete file passed in that SA run.
- `owner`: App review integration candidate, reviewed by Fable 5.2.
- `next_action`: carry this already committed fixture correction with the
  reviewed integration into master, rerun the whole SA suite, then close with
  the actual integration commit and result. Do not change master in place.
- `closure_evidence`: candidate fix and passing evidence above; master closure
  remains pending. EIR-007 is retired and EIR-008 is occupied, so neither is reused.

### EIR-010 - Image boundary fails intermittently under eight-worker load

- `status`: `open`; cause not established.
- `observed_at`: `2026-11-10`.
- `impact`: `test_real_forty_million_pixel_boundary` can report
  `image_decode_unavailable` under eight-worker SA execution, while the isolated
  decoder file passes. A parallel-suite red cannot be represented as an all-green
  validation or dismissed as harmless without a cause.
- `evidence`: reviewer (Fable 5.2) observed the same boundary failure in two
  successive rounds. Locally retained `sa-app-safeguards-20261110/sa-all-03.xml`
  records 11,168 passed, 1 failed, 36 skipped; the entire decoder file on the same
  source passed 87 tests in isolation. The preceding review package retains the
  original log and failure record; this entry does not rewrite them.
  Revision 2's `sa-app-safeguards-v2-20261110/sa-all-01.xml` and `sa-all-02.xml`
  did not reproduce this image failure. The second complete eight-worker run
  passed 11,241 tests with 36 explicit installed-browser/package gates skipped.
  These observations are not a cause analysis or closure of this issue.
  Final-source `sa-app-safeguards-v2-20261110/sa-all-03.xml` also passed
  11,241 tests with the same 36 gates skipped, without a decoder recheck or
  assertion change. This third observation leaves the issue open as well.
- `owner`: SA image decoding and test execution safeguards.
- `next_action`: compare worker load, child exit/status and bounded decoder
  resource observations, then reproduce a cause and validate a scoped fix.
  CPU contention is a hypothesis, not an established diagnosis. Keep the real
  40-million-pixel boundary and CPU/wall/memory guards unchanged during this batch.
- `closure_evidence`: pending. Do not close by increasing limits, relaxing the
  assertion, adding retries, marking xfail, or citing only an isolated pass.

### EIR-011 - Headless popup screenshot fails during a parallel SA suite

- `status`: `open`; cause not established.
- `observed_at`: `2026-11-11`.
- `impact`: the 390px popup test can fail at Playwright screenshot capture,
  before its resume/action assertions, even though isolated reruns pass. This
  is a full-suite red, not a failed layout assertion or an all-green review run.
- `evidence`:
  - reviewer (Fable 5.2) independently ran all 334 SA files on the v4 source:
    **11,286 passed, 36 skipped, 1 failed**. The failing node is
    `tests/test_sa_financial_settings_browser.py::test_parser_pause_popup_and_resume_fit[390]`;
  - line 88 raises `Page.screenshot: Protocol error (Page.captureScreenshot):
    Unable to capture screenshot`; the call log reports fonts loaded. No layout
    assertion failure was reported at that boundary;
  - the test loads `extensions/sa_alpha_picks/popup.html`, not the article-review
    implementation. `extensions/`, the test and its three imported fixture files
    are unchanged from `6af00457` through reviewed commit `58269282`;
  - the reviewer reports three isolated full-file reruns, each **6 passed**.
    Codex's same-source v4 `sa-all-01.xml` also passes this node. Neither fact
    establishes the cause or closes the issue;
  - original log/XML: `/tmp/claude-1001/-mnt-md0-PycharmProjects-ArkScope/9900b956-2149-4538-8e23-2c7105c3f45d/scratchpad/v4/sa-all-reviewer4.log`
    and the adjacent `sa-all-reviewer4.xml`. Unchanged copies are retained under
    `~/arkscope-reviews/sa-app-focus-concurrency-20261111/reviewer-eir011/`;
    SHA256 log `f8460a3615f031e6100eaf927964f5c76f591b7f0e25b5426f1af21cddd7639c`,
    XML `e7ebb3560e2a91fb0424853e394c21cf8021e8ee0a1ab94cd80fe5c15ea2c623`.
- `owner`: browser test execution and extension popup acceptance.
- `next_action`: capture browser/process/resource and screenshot protocol
  observations under equivalent load, reproduce a cause, and validate a scoped
  correction. Eight simultaneous headless-browser workers are a hypothesis,
  not a proven diagnosis. Keep the viewport, screenshot and behavior assertions.
- `closure_evidence`: pending. Do not close by adding retries, relaxing limits
  or assertions, skipping the node, or citing only isolated passing reruns.
  Reviewer accepts this unrelated failure as nonblocking for v4's submission;
  this entry was added after that commit and does not alter its reviewed source.

### EIR-012 - Python worker exited during the synthetic full-batch probe

- `status`: `open`; cause not established.
- `observed_at`: `2026-11-11`.
- `impact`: an intermediate full-batch fake-transport test lost its worker with
  `Fatal Python error: Segmentation fault`, not a caught assertion. No real model,
  production database or deployed App was involved. A later pass is not closure.
- `evidence`: `sa-app-focus-concurrency-20261111/full-batch-scale-03.log` and XML
  retain **2 failed, 83 passed**. One failure is an unrelated malformed synthetic
  fingerprint fixture; the other is worker `gw0` while running
  `test_full_hundred_articles_repaired_state_scan_and_backup`. The stack is in
  JSON/fingerprint projection during an executor source check. That intermediate
  test had a periodic faulthandler diagnostic enabled. Neither that diagnostic
  nor CPU/memory pressure has been established as the cause.
- `owner`: SA execution benchmark and Python worker stability.
- `next_action`: reproduce with the exact retained runtime and intermediate
  evidence, collect interpreter/process/resource diagnostics, and identify a
  specific cause before proposing a correction. Subsequent runs removed the
  temporary diagnostic and changed the source-check implementation; these are
  confounding differences, not proof of a fix for this crash.
- `additional_observation` (`2026-11-12`):
  `sa-app-focus-concurrency-v2-20261112/full-batch-repeat-01.json` records ten
  consecutive fresh synthetic workloads on code/test fingerprint
  `850b1bccb1e006c1428b6d00fc19219c1b2c33df737be274bbab61c12a47bbc2`.
  Each completed 100 articles, 200 stages and 600 fake calls with API concurrency
  four; all passed, with no observed fatal signal or source change. Wall time
  ranged from 692.48 to 751.84 seconds per run. Each used Python faulthandler and
  GDB fatal-signal backtrace/private-core handling; no crash core was produced
  because no crash was observed. Commands, logs, XML and per-run measurements
  remain outside Git. These were single-process workload repetitions, not ten
  repetitions of the full eight-worker suite, and do not establish a cause.
  This issue remains open and a pre-deployment condition.
- `closure_evidence`: pending. Do not close by adding retries, relaxing tests,
  ignoring the lost worker or citing a later green run. Scope/risk disposition
  remains for independent review; EIR-010 and EIR-011 are also still open.

### EIR-013 - Cancellation fixture missed its two-request barrier under load

- `status`: `open`.
- `observed_at`: `2026-11-12`.
- `impact`: one existing trial-scheduler test timed out waiting five seconds for
  two fake requests to start during the eight-worker full SA suite. This is not
  a real provider timeout. The test and its five-second deadline are unchanged.
- `evidence`: `sa-app-focus-concurrency-20261111/sa-all-final-01.log`, XML and
  failures JSONL retain the failure in
  `test_sa_article_review_trial_scheduling.py::test_cancellation_drains_all_started_tasks_and_preserves_attempts`.
  The retained synthetic `test_cancellation_drains_all_s0/real-ledger/state.json`
  has two interrupted attempts with diagnostics and a closed grant. Their request
  phases were about 0.51 and 0.16 seconds. This does not establish why the barrier
  missed its deadline; preparation time and concurrent machine load are hypotheses.
- `owner`: offline trial scheduling and cancellation fixtures.
- `next_action`: reproduce with timing of preparation, admission and task wakeup
  on the retained runtime; distinguish resource contention from a scheduler race.
- `closure_evidence`: pending. Keep the original failure and do not close by
  relaxing the timeout, adding retries or citing a later green run.

### EIR-014 - Hot-journal fixture child exceeded its deadline

- `status`: `open`; cause not established.
- `observed_at`: `2026-11-12`.
- `impact`: the eight-worker final-source suite could not prepare one disposable
  hot-journal database within the existing 20-second child-process deadline.
  The test's native-host assertions had not run. This is a suite error, not a
  passed deployment gate or evidence that the App admitted an unsafe database.
- `evidence`: `sa-app-focus-concurrency-20261111/sa-all-final-04.failures.jsonl`
  and the corresponding log/XML retain the setup error for
  `test_sa_capture_deployment_gate.py::test_native_host_fails_closed_when_schema_cannot_be_inspected[12]`.
  The stdlib-only child opens the synthetic SQLite database, sets cache size 5,
  updates 2,000 comment rows and exits without closing to leave a hot journal.
  `subprocess.run(..., timeout=20)` expired after about 20.40 seconds of setup.
  `HOT-FIXTURE-IDENTITY.json` proves the v12 fixture, hot-journal fixture, target
  test and base schema ASTs match `58269282`; `holding_period_store.py` is also
  byte-identical. Other v14 tests in the same file have changed. These identity
  checks establish scope, not the cause of the timeout.
  An isolated whole-file run (`hot-fixture-final-01`) also failed during this
  fixture: 56 passed, one setup error, this time the first hot-journal preservation
  case with parameter 12. Thus eight-worker contention alone is not an established
  explanation. A new instrumented synthetic probe (`hot-io-probe-01`) passed:
  2.665652 seconds, 3,999 sync syscalls totaling 2.149838 seconds, maximum 0.003778
  seconds. It did not reproduce the long stall. A child observed during isolation
  was in uninterruptible I/O wait; that observation does not establish the original
  failure's cause. The extra probe and its tracing are not a corrected acceptance
  run. Full details and unchanged trace copies are in `EIR-014-DIAGNOSTIC.md`.
- `owner`: deployment-boundary fixtures and parallel test execution.
- `next_action`: reproduce with phase timings and process/storage observations;
  distinguish SQLite spill/fsync delay, scheduling and other causes. Shared I/O
  contention is a hypothesis, not a diagnosis. Preserve the original synthetic
  database/journal without opening them for recovery.
- `additional_observation` (`2026-11-12`): correction package
  `sa-app-focus-concurrency-v2-20261112/sa-all-final-03` ran all 344 SA files with
  eight workers: 11,410 passed, 36 skipped, 1,463.89 seconds. Seccomp-filtered
  fsync/fdatasync tracing observed 1,313,587 calls, maximum 2.708655 seconds,
  p50 0.000763, p95 0.001448 and p99 0.002293 seconds. The setup timeout did not
  recur. These timings include observer overhead and scheduling; neither the
  long syscall nor this passing run establishes the original timeout's cause.
  Earlier instrumented runs and failures are retained, including an interrupted
  ordinary-ptrace run. No fixture deadline or assertion was relaxed.
- `closure_evidence`: pending. Keep the 20-second deadline, real hot-journal
  assertions and original red evidence. An isolated pass or later full-suite
  pass does not establish a fix or close this issue; independent review must
  decide the submission/deployment risk.

### EIR-015 - Synchronous image acquisition stalls other review streams

- `status`: `open`; implementation constraint confirmed, no change authorized
  in this correction batch.
- `observed_at`: `2026-11-12`.
- `impact`: `image_section` holds the shared durable-I/O gate throughout image
  acquisition. `PublicImageTransport.fetch` waits synchronously and requires a
  single active thread. Other in-flight streams cannot persist their next frame
  while acquisition holds this gate; their parsing correctly waits for durability.
- `evidence`: reviewer probe: a 1.5-second image acquisition delayed another
  stream's next persistence by 1.776 seconds. The earlier 0.02099-second maximum
  loop-lag result measured journal append, sealing and cleanup, **not image
  acquisition**. The correction package adds a separate twelve-stream benchmark
  with twelve two-second synchronous image-fetch-shaped delays through the real
  owner's image section, retaining loop lag and longest stream-persistence gap.
  Final-source `sa-app-focus-concurrency-v2-20261112/sa-all-final-03` measured
  maximum loop lag 2.032479 seconds and longest persistence gap 2.078583 seconds
  with slow images. Journal-only values were 0.011913 and 0.455928 seconds.
  Both include sealing and verified cleanup; each returned all 12 responses
  with zero pending cleanup. They ran under shared eight-worker suite load,
  so their elapsed wall times are not a paired performance comparison. No image
  acquisition behavior was changed and the issue remains open.
- `owner`: SA image acquisition and durable transport execution.
- `next_action`: before deployment, review a safe image-acquisition/I/O design
  that preserves fork/thread constraints, per-account admission and persistence
  before parsing; do not silently release the gate around the current downloader.
  This batch measures and documents the limitation only.
  When this limitation is fixed, reverse both slow-image benchmark assertions
  that currently require at least 1.8 seconds of loop/persistence stall: they
  must then reject that stall instead of preserving it as expected behavior.
- `closure_evidence`: pending. A fast journal-only benchmark, lower API
  concurrency or an isolated pass does not establish a fix. EIR-010 through
  EIR-014 remain open independently.

- `2026-11-15_candidate_E2`: product composition now uses a fresh-interpreter
  asynchronous image preparer. Download/decode do not hold the archive I/O
  gate. The child receives no asset paths or credentials; parent-owned,
  deadline-bound publication preserves all root/receipt/durability checks.
  Cancellation reaps the process group and invalidates the run-local publisher.
  The slow-image twelve-stream test now uses actual child fetch/decode and
  rejects both loop and stream stalls of 1.8 seconds or longer. Raw evidence:
  `sa-app-composition-e2-20261115/`. This is a fix candidate, not closure;
  independent review and isolated App acceptance remain required.

### EIR-016 - Publication verification marker missed under full-suite load

- `status`: `open`; cause not established.
- `observed_at`: `2026-11-12`, independently reviewed `2026-11-13`.
- `impact`: one full-SA run failed
  `test_sa_article_review_publication.py::test_threaded_public_api_cancels_and_invalidates_both_phases[verification]`.
  The unchanged 0.8-second deadline raised the expected error, but the `blocked`
  marker was absent; later cleanup/invalidation assertions were not reached.
- `evidence`: `sa-app-focus-concurrency-v3-20261112/sa-final-01.log` and XML,
  `RED-SCOPE-IDENTITY.json`, and `publication-diagnostic-01` retain the failure
  and later two-case standalone pass. That complete SA run took 2,247.61 seconds
  with eight workers and fsync/fdatasync tracing. The publication test and its
  publication/assets modules were byte-identical to base and v2. Reviewer
  (Fable 5.2) reports both the preceding and current full-suite reruns passed;
  the current untraced SA run took 1,109 seconds. The reviewer classifies this
  as load-dependent timing instability rather than a batch regression, not a
  demonstrated fix. The precise cause remains unestablished.
- `owner`: publication cancellation/verification fixtures and test execution.
- `next_action`: on recurrence preserve the temporary directory, receipt and
  marker files, worker/child observations and exact command before any cleanup.
  Compare the verification and cancellation phases under observed system load.
  The original prohibition on changing the 0.8-second fixture deadline is
  superseded only for this test by the authorization below. Do not add retries,
  change App deadlines or replace the red run.
- `additional_observation` (`2026-11-13`): reviewer (Fable 5.2) reproduced the
  failure in the untraced eight-worker v4 suite (1,757 seconds). `receipt-ready`
  existed but `blocked` did not; the first subprocess had signed its receipt,
  and the second had not reached the verification barrier before the deadline.
  The App correctly raised `review_publication_deadline` after about 0.863
  seconds. Evidence is retained in `reviewer-evidence-v4-20261113/`.
- `authorized_test_correction` (`2026-11-13`): the user authorized five seconds
  for interpreter startup in this fixture, with the return bound still strictly
  less than 0.7 seconds after that deadline. The exact error, blocked marker,
  subprocess count, reaping and owner invalidation assertions remain. Patch C
  changes neither App behavior nor any App deadline. Controlled startup-delay
  and CPU-contention probes, plus a late-return mutation, are retained in
  `sa-test-timing-c-20261113/`. These probes test the correction; they do not
  establish every cause of the original machine-load variation.
- `additional_observation` (`2026-11-13`, reviewer Fable 5.2):
  `test_binding_verification_cannot_restart_publication_deadline` in the same
  file also failed at its `verifying` marker after 0.835 seconds. Its two
  interpreter starts shared a 0.8-second fixture budget. Scene:
  `reviewer-evidence-c-20261113/scenes/test_binding_verification_cann0/`.
  The subsequent control run with temporary files on md0 passed this test and
  the full SA suite; see EIR-020. One pass does not establish the root cause.
- `additional_authorization` (`2026-11-13`): include only that second test in
  patch C, with a five-second shared fixture cutoff and a strict 0.6-second
  return bound after it. Observe the actual IPC and supervisor deadlines to
  reject restarting verification's budget; retain the marker, exact deadline
  error, two workers, reaping and invalidation. Separate late-return and
  restarted-verification mutations must fail at their intended assertions.
  No other timing test or App deadline is changed.
- `closure_evidence`: pending. Later isolated/full-suite passes do not close it.

### EIR-017 - Full-batch test duration varies near its test-only watchdog

- `status`: `open`; cause not established.
- `observed_at`: `2026-11-12`, independently reviewed `2026-11-13`.
- `impact`: the 100-article fake-transport workload took 1,799.205 seconds in
  Codex's traced full suite, close to `asyncio.wait_for(..., 1800)` in
  `tests/test_sa_article_review_full_batch_scale.py`. This is the test's wait
  limit, not an App or individual provider request setting. It passed but is
  not performance acceptance.
- `evidence`: v3 `MEASUREMENTS.md` and `sa-final-01` retain that observation.
  Reviewer (Fable 5.2) measured 837.6 seconds on the same source without strace;
  v2's retained ten runs were about 644-691 seconds. The executor was identical
  between v2 and v3. The reviewer attributes the discrepancy to machine load
  during Codex's run; tracing and suite scheduling are confounders, and the
  specific cause has not been established. Do not treat either elapsed value
  as deployed throughput or repeat the ten-run experiment for this correction.
- `owner`: full-batch synthetic scale test and deployment performance review.
- `next_action`: preserve per-phase timings, temporary databases, exact command,
  worker activity and available machine/storage observations if it recurs. Keep
  the 1,800-second test limit and all App deadlines unchanged; do not add retries.
  Evaluate performance separately before deployment.
- `closure_evidence`: pending. A faster subsequent run does not establish a fix.
  EIR-010 through EIR-015 remain open, including EIR-012's deployment condition.
- `additional_observation` (`2026-11-15`): E-2 `final-all-02` completed the
  100-article / 200-stage / 600-call synthetic workload, accounting, cleanup and
  backup checks. Only the final performance assertion failed: maximum late
  change 3.191377 seconds versus a 3-second reference. The earlier whole run on
  the same product source measured 1.709562 seconds; late-change means were
  0.229744 and 0.239502 seconds respectively. Original results and scenes remain
  in `sa-app-composition-e2-20261115/`; no real network was involved and the
  specific timing cause remains unproven.
- `user_ruling` (`2026-11-15`): separate functional correctness from performance
  observations. Retain the benchmark's completion, accounting, scan, storage
  and backup assertions; report its two 3-second measurements as structured
  observations and warnings, not functional failures or standalone release
  blockers. Keep the 1,800-second workload watchdog and all App, publication,
  cancellation and resource limits unchanged. Other limits are inventoried,
  not blanket-relaxed; see `SA_TIMING_TEST_POLICY_20261115.md`. This does not
  constitute performance acceptance or close this issue or any other EIR.

### EIR-018 - Scanner subprocess tests exceed the implicit framework timeout

- `status`: `open`; correction awaits independent review.
- `observed_at`: `2026-11-13`.
- `impact`: the last test in `visibleLiteralScanner.test.ts` starts five Node
  subprocesses sequentially. Under load its 6,473 ms duration exceeded Vitest's
  implicit 5,000 ms test timeout. The scanner's functional assertions did not
  fail. Reviewer (Fable 5.2) observed 4,196 ms under load, versus about 1,620 ms
  normally; this variation is not an application performance acceptance result.
- `evidence`: `sa-app-focus-concurrency-v4-20261113/frontend-final-01` and
  `reviewer-evidence-v4-20261113/` preserve the original red and reviewer run.
- `owner`: frontend scanner subprocess fixtures.
- `authorized_test_correction`: give this subprocess-spawning test suite an
  explicit inherited 30-second test timeout. The scanner, assertions and global
  test configuration remain unchanged; this is not a retry policy or an App
  timeout change.
- `next_action`: review patch C and its final full-frontend regression. Preserve
  new timing failures and machine-load observations without retrying them away.
- `closure_evidence`: pending independent review. EIR-010 through EIR-017 remain
  open; subsequent green runs alone do not close those issues.

### EIR-019 - Uncertain image publication disables the shared review service

- `status`: `open`; deployment prerequisite, scheduled after shared SDK upgrade D.
- `observed_at`: `2026-11-13`; independently reproduced by reviewer Fable 5.2.
- `impact`: an uncertain image blob publication invalidates the service's shared
  asset owner. The image layer catches its ValueError subtype and replaces the
  cause with `image_unavailable`; state writes then fail with
  `review_owner_unusable`. The batch stays ready/running, queries and other
  batches fail, and explicit resume is blocked until the App is restarted.
- `evidence`: `reviewer-evidence-c-20261113/`, report section 2,
  `probe-store/test_probe_v9_store.py`, `part1.log`, `part2.log`, and retained
  scenes. The probe uses synthetic data and real owner/executor/HTTP paths;
  the second process confirms recovery and reuse of the completed dossier.
  The original scene's 30-second publication expiry is a timeline inference
  supported by the probe, not a captured original exception. No data loss or
  repeated completed model request was observed in the probe.
- `owner`: image publication, asset/store ownership, executor and review API.
- `user_ruling`: interrupt only the affected batch, preserve the real reason,
  allow explicit resume, and leave queries and other batches available. Do not
  continue that batch automatically after an uncertain publication.
- `required_guards`: only in-deadline receipt and root-binding verification
  authorizes blob references; uncertain bytes/model requests are not retried
  automatically; an invalid owner cannot write before fresh root verification;
  reads expose only committed referenced blobs with SHA-256 verification.
- `next_action`: design and independently review batch-scoped ownership,
  separate safe status/read paths, preserve publication errors, and revalidate
  ownership only at explicit start/resume. Cover same-process query and other
  batch survival, no premature blob reference or resend, root replacement,
  download-only timeout, and insufficient time before publication. Mutations
  must catch omitted root checks, invalid-owner writes, automatic resend,
  unknown-as-success, lost cause and status writes claiming the asset journal.
  Patch C registers this issue but does not implement or relax any protection.
- `closure_evidence`: pending implementation, review and App acceptance.

- `2026-11-14_candidate_I`: image publication uses a fresh run-local owner,
  verified against the service owner's existing root identity. A failed
  publisher remains permanently unusable. Publication exceptions stop that
  batch as `preparation_pending` with the original reason, not a model error;
  only an explicit resume authorizes another run. Other batches and readers
  keep their original owners. Status-only checkpoints reuse a previously
  pinned manifest, do not claim the asset journal, and cannot write asset
  objects/references through their restricted SQLite connection. Expired
  acquisition deadlines become image gaps before publication begins. The
  30-second image deadline, receipt/binding checks, content hashes, request
  retry policy and schema remain unchanged. This candidate is not deployment
  approval; independent review and App acceptance are still required.

- `2026-11-15_candidate_E2`: the composed product service uses the same
  batch-local publication boundary. A fresh child returns publication bytes to
  the original owner rather than adopting a replacement asset root. Focused
  tests cover private-root failure, cancellation, other-owner availability and
  real owner/HTTP execution; this does not substitute for the user's isolated
  App failure/resume acceptance. EIR-019 remains an open deployment prerequisite.

### EIR-020 - Test storage contention and elevated machine temperatures

- `status`: `open`; diagnostic observations, not performance acceptance.
- `observed_at`: `2026-11-13`, reviewer Fable 5.2 control experiment.
- `impact`: timing failures varied between complete suite runs. With temporary
  files on the system disk, SA had four failures (11,424 passed / 36 skipped)
  and I/O PSI some avg10 peaked at 36.6%. With basetemp and TMPDIR moved to md0,
  SA had 11,428 passed / 36 skipped / zero failed and I/O PSI peaked at 2.0%.
  Durations remained about 1,969 versus 1,928 seconds; one control run shows
  correlation, not proof of storage or thermal causality.
- `evidence`: `reviewer-evidence-c-20261113/`, report sections 6 and 9,
  `rerun/`, `control-md0/` and retained scenes. CPU k10temp Tctl was reported
  around 96 C at load 7-8; disk sensors reached 72-78 C. No throttling counter
  was captured. The user will inspect cooling separately; do not infer proven
  thermal throttling or treat today's elapsed times as throughput evidence.
- `additional_observations`: the unchanged cancellation fixture's two-second
  startup wait, budget waiter's fixed 0.15-second wait, forty-million-pixel
  decoder and workflow's 120-second test budget failed in individual earlier
  runs and passed in the control. Preserve them unchanged; no retries or
  blanket increases. Their existing EIRs remain open independently.
- `owner`: test scheduling, temporary storage and machine diagnostics.
- `next_action`: use distinct retained md0 basetemp/TMPDIR directories; record
  other test processes before/after, and load, CPU/I/O/memory PSI plus k10temp
  and all four disk sensors every five seconds. Do not overlap test suites on
  this machine. Keep raw red logs and scenes; do not rerun to erase failures.
- `closure_evidence`: pending controlled investigation. EIR-010 through EIR-019
  remain open; EIR-012 and EIR-019 remain deployment prerequisites.

- `2026-11-14_validation_policy`: another project on this machine may continue
  running. Its workload was present during prior timing observations; that is
  not proof of a particular failure's cause. Per the later user ruling, do not
  overlap this project's suites; sample load only when investigating a timing
  failure, record executable/project identity and CPU use/frequency without
  command lines or environment variables, and retain both the original red
  and a separately labelled single diagnostic run. Non-timeout assertions need
  a demonstrated timing mechanism before an environment-noise classification;
  security assertions never qualify. Existing EIRs remain open.

### 2026-11-15 Follow-up Observations (Open)

- EIR-010: reviewer Fable 5.2 measured 2.00-3.35 CPU seconds for the largest
  supported raster, with one of three isolated runs also failing under the old
  5-second CPU cap. A twelve-way synthetic probe reproduced twelve cap failures;
  a 20-second cap completed them but peaked at 9.800275 CPU seconds. User approved
  increasing CPU/wall ceilings, not memory or the image acquisition deadline.
  The candidate uses 40 CPU / 60 standalone wall seconds; the outer deadline
  still clamps both waiting and acceptance. Evidence lives in
  `sa-e-acceptance-fixes-20261115/decode-before.json` and `decode-after-01.json`.
  This supersedes the earlier batch-specific instruction to leave these two
  ceilings unchanged. Status remains open; validation does not close the issue.
- EIR-020: the reviewer observed `data/agent_scratchpad`, `data/locks`,
  `data/logs`, and `data/overflow` after a complete suite in a fresh checkout.
  Some tests write ignored artifacts under the project data root. Record only
  in this batch; future work must locate their owners and redirect test-only
  writes to private scratch paths, with no production-data cleanup. Status open.

### EIR-021 - Optional rate notification discards a completed review response

- `status`: `open`; candidate repair awaits independent review and App acceptance.
- `observed_at`: `2026-11-18`, during the user's isolated SA acceptance.
- `impact`: the sixth reading attempt interrupted the batch after five retained
  readings; no comparison had completed. Its private transport archive contains
  an `allowed_warning` event with `rateLimitType=seven_day_overage_included`,
  followed by a successful terminal result. The App rejected the unfamiliar
  optional window name as `claude_rate_limit_invalid` before consuming that
  result. The stage therefore has no committed completion round and is correctly
  treated as uncertain by the executor. This was not a timeout or HTTP 429/529.
- `scope_of_diagnosis`: user-authorized read-only projection of this attempt's
  metadata and event types, not article or model-answer contents. A successful
  provider terminal is not proof that the answer satisfies SA content validation.
- `candidate_repair`: rate-window names are bounded, secret-filtered optional
  identifiers, not an execution allowlist. Exact session ownership, recognized
  critical status, true rejection, output validation, capture and cleanup guards
  remain mandatory. Malformed optional names are omitted rather than discarding
  the answer. Research also contains conversion errors within its existing
  best-effort account-observation boundary; lifecycle web search already tolerates
  an unfamiliar window name while preserving status/session checks.
- `visibility`: expose bounded failure causes and HTTP status in batch/probe
  views, retain visible usage from completed probe stages, and include interrupted
  readings in the exception list. No provider error prose or credentials enter
  the public projection.
- `evidence`: `sa-rate-notice-repair-20261118/` retains the pre-fix red tests,
  synthetic real-SDK/subprocess and real-owner regressions, and subsequent results.
  The first sandbox/backend and frontend dependency failures are infrastructure
  errors, not regression evidence; their original logs remain retained.
- `next_action`: independently review the candidate and preserve the existing
  acceptance batch. Do not resend or promote its archived response automatically.
  Recovery of that already-interrupted attempt requires a separately authorized,
  validated procedure; the current completion-round recovery cannot recover a
  raw-only terminal. Existing EIRs remain open.

### EIR-022 - Reader test sometimes finishes before the CLI exit is observed

- `status`: `open`
- `observed_at`: `2026-12-02` in a combined backend test run. The reader-only
  module passed on three independent reruns against the same backend code.
- `impact`: the billing case can turn the suite red after it has already
  verified the failure category and exactly one CLI launch. This is not
  evidence of an incorrect bill, a duplicate request or a live process leak.
- `evidence`: in `tests/test_sa_article_review_reader_dispatch.py`,
  `test_terminal_failure_from_a_real_sdk_and_disposable_cli[wire3-billing]`
  failed at `child.owned_process.returncode is not None`. Run that node with
  `pytest tests/test_sa_article_review_reader_dispatch.py -k wire3` to exercise
  the synthetic CLI case; it does not reproduce the timing failure every time.
- `owner`: reader transport and its disposable CLI test fixture.
- `next_action`: in a synthetic combined run, observe when the child exits and
  when the transport records its return code relative to event-loop shutdown.
  Distinguish a missed wait in the fixture from a product cleanup defect. Keep
  the exit, classification and single-launch assertions; do not resend a call.
- `closure_evidence`: pending.

## 5. Seed Triage: Items Not Opened

The December 4 decision to retire background lifecycle scanning, the dedicated
web investigator, and the SEC reading workbench is a product decision, not a set
of new bugs. The [priority map](PROJECT_PRIORITY_MAP.md#current-sequence) owns
the five retirement batches, including removal of the Form 4 tool rather than
merging its proposed repair. Existing research, reader and collection issues
remain open until their own acceptance conditions are met.

These observations were considered while creating the register and are not
duplicate entries:

| Observation | Canonical disposition |
|---|---|
| September 11 removed-UI census adds 100 locale-leaf candidates | Owned by P1 cleanup as `CENSUS-I18N-001` in `docs/superpowers/evidence/2026-09-10-pre-release-cleanup-audit/README.md`. This register does not duplicate the active workstream or treat a missing static reference as proof of dead code. Exact candidate IDs and dynamic-consumer revalidation are required before removal. |
| jsdom popup contrast gate must remain paired with real Chrome computed styles | Permanent release rule; textual-only CSS evidence is insufficient. |
| Partial-status `#b45309` on `#fff3e0` measured `4.58:1` | Dated accepted boundary already recorded in the same spec at lines 98-99; changing either color must rerun its gate. |
| Identical zh/en resource values | Not admitted. A fresh recursive resource comparison reproduces `160` identical leaves. The review additionally reported `24` multi-word non-CJK leaves and proposed `2` aria, `6` routing, and `5` runtime candidates, but that exact key ledger and its classification rule are not persisted in the repo and therefore are not independently reproducible yet. Equal identifiers and professional terms may be deliberate. Persist and review the exact candidate keys before opening an issue; none of these counts is an acceptance constant. |
| SA evidence used different absolute full-suite summaries | Resolved and documented in the evidence packet and priority-map decision log; no open repair remains. |
| Coverage v2 blunt 15-minute threshold | Resolved in product tip `cb33a193`: the `_THIN_BAR_THRESHOLD` / maximum-relative owner is absent, and exact RTH slot identity now derives coverage. |
| Calibration Anthropic refusal seam | Existing-contract violation promoted directly to the dedicated micro-slice plan; it never enters this register. |
