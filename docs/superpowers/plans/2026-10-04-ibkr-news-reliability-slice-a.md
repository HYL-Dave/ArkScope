# IBKR News Reliability Slice A Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Accept slow valid IBKR news responses within finite deadlines, preserve partial data honestly, and expose manual feed selection and measured diagnostics.

**Architecture:** Keep the existing source, normalized writer, Gateway admission lock, scheduler and receipts. Add a connection-owned news request controller and a news-only subprocess supervisor; extend existing Settings/status surfaces. Do not change schemas or admission policy.

**Tech Stack:** Python 3.10, installed `ib_insync 0.9.86`, asyncio, existing SQLite/profile stores, FastAPI/Pydantic, React/TypeScript, pytest and Vitest.

**Spec:** [Approved IBKR news design](../specs/2026-10-04-ibkr-news-reliability-design.md), approved `0ff398cb` with subsequent timing/order amendments through `c8a09f20`.

Status: implemented and verified on an isolated candidate branch, awaiting Opus whole-branch review; tasks below track implementation, not deployment.
Execution: native implementation followed by Opus whole-branch review, preserving the operator's selected method. This is Slice A only.

## Global Constraints

- No push, production DB edits/migration, real Gateway tests, dependency reinstall, App/Gateway/Firefox restart or interruption of an active job during implementation.
- Preserve schedule enablement/intervals, the 14-day initial target, credentials, client ownership, SDK throttle and shared Gateway/market writer locks. Network waits remain outside SQLite write transactions.
- Profile key `news.ibkr.collection_settings`; GET/PUT `/news/settings/ibkr`. Reads do not persist defaults; PUT uses existing profile-write authorization. Snapshot once per job; no new environment overrides.
- Defaults: headline wait 30s, body wait 10s, 1 additional retry, retry delay 2s, request spacing 0.5s, whole job 3600s, `provider_codes=null` follows discovered feeds.
- Bounds: waits integer 1..3600, retries integer 0..10, delay number 0..3600, spacing number 0.5..3600, job integer 1..86400. Numeric booleans/nonfinite values/unknown fields are invalid. Zero waits/job are invalid; zero retries means none; zero delay does not remove pacing.
- Provider selection is `null`, a unique validated list, or `[]`. Selection is not entitlement evidence; unavailable selections remain visible. All-off is skipped/deferred `ibkr_news_no_providers_selected`, not success.
- Child cleanup reserve 5s; parent termination/reaping has an additional bound of at most 3s. Unknown final counts are not zero. Hard expiry is `ibkr_news_job_timeout`.
- Structured outcomes use succeeded/partial/failed; incomplete durable audits use failed with `ibkr_news_partial`, without adding a partial DB enum or last-success marker.
- Diagnostics contain no raw exception text, news text/article IDs, metadata, account IDs or credentials. At most 25 failure examples; report omitted counts. Completed latency samples exclude censored timeouts.
- No Slice B prefix/provenance migration, streams, title-less ingestion, new pagination, concurrency, generic queue, database-engine replacement or Gateway lock redesign. Those remain separate, after planned work and acceptance.

## Review Focus

- Malformed stored settings or a feed disappearing between runs: fail invalid configuration before acquisition; preserve unavailable selections without rewriting body entitlement. Tests in Tasks 1/3.
- Late SDK callbacks after a timed-out request or reconnect: never recreate abandoned containers or contaminate another attempt. Tests in Task 2.
- Dense first ticker, retries and pending bodies: reserve later headline attempts for fallback/retries, not first fresh bodies; pending-body work gets remaining time after headlines. Unattempted bodies stay pending, not failed/empty. Tests in Task 3.
- Child commits then hangs or leaves a pipe-holding descendant: preserve acknowledged lower bounds, label final counts unknown and reap only the owned group. Tests in Task 4.
- New deferred/skipped receipt after a partial run, or hostile diagnostics: show current outcome without false green success, stale attribution or secret leakage. Tests in Tasks 4/5.

## Working Environment

Use the existing isolated design worktree; after plan approval create `fix/ibkr-news-reliability-slice-a-20261004` there, based on the reviewed plan commit. Formal master remains `f8ee8ca9` until Opus approves integration.

Commands below run from that worktree; first set `PY=~/.virtualenvs/llm_app/bin/python`. Tests use synthetic data/temp databases and the existing `tests/conftest.py` operator `.env` isolation. Do not unlock/copy private configuration into the worktree. If git-crypt is unavailable, use command-local `-c filter.git-crypt.clean=cat` only for explicit public paths; never stage encrypted files or change shared filter configuration.

The five tasks are ordered by their interfaces, not five separate deployment/review ceremonies. Each has one RED/GREEN cycle and a scoped commit; then one full-suite run and Opus branch review. Do not deploy intermediate commits.

### Task 1: Profile Settings And Safe Diagnostics Contract

**Files:** Create `src/news_normalized/ibkr_settings.py`, `src/news_normalized/ibkr_diagnostics.py`, `tests/test_ibkr_news_settings.py`, `tests/test_ibkr_news_diagnostics.py`. Modify `src/api/routes/news.py`, `src/service/job_runs_store.py`, `tests/test_news_settings_route.py`.

**Interfaces:**
- `parse_ibkr_news_settings(value: str | dict | None) -> IBKRNewsSettings`: frozen validated settings with exactly the seven fields/defaults above; `to_dict() -> dict` returns JSON-safe values. Malformed stored JSON is an explicit configuration error.
- `sanitize_news_requests(value: object, *, allowed_tickers: Iterable[str] | None = None) -> dict | None` and `sanitize_news_progress(value: object, *, allowed_tickers: Iterable[str]) -> dict | None`: reject malformed payloads; discard unrecognized fields, never stringify them.
- `read_latest_ibkr_news_diagnostics(db_path: str | Path) -> dict | None` in `job_runs_store.py`: read at most 64 existing `collect.ibkr_news` receipts in newest-first order, SQLite read-only, no `JobRunsLocalStore` constructor/schema creation. Ignore JSON over 512 KiB; return the latest validated diagnostic snapshot or None.
- GET response: `{settings, provider_snapshot}`; PUT accepts only the settings object and returns the same response. `provider_snapshot` is validated historical evidence, nullable when absent; no discovery on GET.

Version-1 `news_requests` keys: `version`, `observed_at`, `stage`, `elapsed_seconds`, `gateway_lock_seconds`, `discovered_providers`, `selected_providers`, `requested_providers`, `attempts`, `outcomes`, `coverage`, `committed_counts`, `counts_complete`, `deferred`, `tickers`, `providers`, `combined_requests`, `failures`, `omitted_failure_count`. Outcomes distinguish completed/empty/timeout/denied/failed/not_requested; coverage is verified/incomplete/unverified/not_requested. A missing measurement is null, not a zero sample. Ticker/provider aggregates carry their measurement scope and completed sample count. Target ordinary 183-ticker diagnostics at <=32 KiB using compact timing fields and aggregate combined-provider sets; 512 KiB is a safety ceiling, not a target. Test the ordinary serialized size without truncating required scope evidence.

- [x] **Step 1: Add failing tests.** `test_defaults_do_not_write_or_create_storage` asserts 30/10/1/2/0.5/3600/null, no settings write, no missing DB creation and no Gateway call. `test_numeric_bounds_and_provider_selection` rejects bool/NaN/Infinity, fractional integer fields, duplicates, zero waits/job and unknown fields; accepts zero retries/delay and an empty list. `test_settings_write_permission_and_route_order` asserts authorized persistence and static route precedence. `test_diagnostics_drop_planted_secrets` supplies nested raw text/account/article IDs and invalid enums, bounds identifiers/counters, caps examples at 25, and verifies omitted/sample counts and combined-feed attribution. `test_snapshot_reader_is_read_only` covers absent/malformed/deferred receipts.

```python
assert parse_ibkr_news_settings(None).headline_timeout_seconds == 30
assert parse_ibkr_news_settings({"provider_codes": []}).provider_codes == ()
assert profile.writes == []
```
- [x] **Step 2: RED.** Run `timeout 180 "$PY" -B -m pytest -q -p no:cacheprovider tests/test_ibkr_news_settings.py tests/test_ibkr_news_diagnostics.py tests/test_news_settings_route.py`; the new contract tests must fail for missing behavior, not credentials/import-environment errors.
- [x] **Step 3: Implement settings validation and routes.** Reuse the current profile store/permission API; store one JSON value on authorized PUT only. Validate syntax/length of provider codes independently from current availability. Add the read-only receipt helper without a new table/cache or constructor side effect.
- [x] **Step 4: Implement diagnostic validators.** Define a version-1 shape shared by worker/parent: phase, runtime/lock duration, discovered/selected/requested provider sets, attempt/outcome counters, coverage, acknowledged committed counts plus final-count completeness, deferred scopes, bounded ticker timings, single-feed aggregates, combined-request entries, completed latency sample counts and failure examples. Progress is a small subset, never the entire final report. Bound collections to the admitted job scope, validate finite nonnegative numbers, and keep unavailable versus deselected feeds distinct.
- [x] **Step 5: GREEN and commit.** Repeat Step 2, plus `tests/test_job_runs.py`. Commit only this task's named files as `feat: add profile-owned IBKR news settings and diagnostic contract`.

### Task 2: Connection-Owned Finite SDK Requests

**Files:** Create `data_sources/ibkr_news_requests.py`. Modify `data_sources/ibkr_source.py`, `tests/test_ibkr_news_request_diagnostics.py`, `tests/test_ibkr_source_event_loop.py`; create `tests/test_ibkr_news_request_lifetime.py`.

**Interfaces:**
- `NewsRequestResult`: immutable `rows: tuple[HistoricalNews, ...]`, `has_more: bool | None`, `error_code: str | None`, `ibkr_error_code: int | None`, `elapsed_seconds: float`; no raw exception diagnostics.
- `IBKRNewsRequestSession(ib: IB, *, deadline: float, request_spacing_seconds: float)`: owns news callback guards on this connection. `historical_news(*, con_id: int, provider_codes: tuple[str, ...], start: str, end: str, total_results: int, timeout_seconds: float) -> NewsRequestResult` and `article_body(provider_code: str, article_id: str, *, timeout_seconds: float) -> str | None` are async. `close() -> None` restores callbacks/error policy and removes owned request state.
- `IBKRDataSource.configure_news_requests(*, deadline: float, headline_timeout_seconds: int, body_timeout_seconds: int, request_spacing_seconds: float) -> None` opts only this owned news source into explicit waits; existing strict methods retain their callers' signatures. Extend `IBKRNewsPage` with optional request evidence using defaults for existing fake sources.

- [x] **Step 1: Add failing real-SDK offline tests.** `test_headline_arriving_after_six_seconds_is_accepted` delivers an end callback after 6s and verifies one accepted row, default 30s wait, and unchanged SDK/global price settings. Run this regression in an outer child process with a 15s cap; mutation to the old 4s wrapper must fail, not hang. Clock-controlled tests cover 13s completion, partial/no-end timeout, fresh request IDs, matching denial, explicit completed-empty, callback restoration and late rows/end/errors not recreating `_results` or affecting another request.

```python
assert len(page.articles) == 1
assert page.error_code is None
assert expired_request_id not in ib.wrapper._results
```
- [x] **Step 2: RED.** Run `timeout 180 "$PY" -B -m pytest -q -p no:cacheprovider tests/test_ibkr_news_request_diagnostics.py tests/test_ibkr_news_request_lifetime.py tests/test_ibkr_source_event_loop.py`; new lifetime cases must expose the old inner wait/cleanup defects. Socket connection is forbidden in these tests.
- [x] **Step 3: Implement the owned request controller.** Allocate IDs through the installed client/wrapper, call low-level `reqHistoricalNews`, and await with the lesser of explicit timeout and deadline. Capture the matching `hasMore`; retain partial rows. Keep guarded dispatch until connection cleanup; remove `_futures`, `_results` and `_reqId2Contract` for retired owned IDs before late frames reach SDK append/error handlers. No nonexistent cancellation API or `cancelHistoricalData` call.
- [x] **Step 4: Bound prerequisites and body futures.** Configure before connecting; connection/discovery/qualification/pacing use async SDK operations capped by the same monotonic deadline. Avoid synchronous `_run` silently capping a news future at unrelated `IB.RequestTimeout`; do not change global defaults. Body timeout is distinct from empty/10172. Restore guards across reconnect/close; only disconnect this source's client. Preserve compact wire date mode and reject fabricated publication times; the 2026-10-04 review retains deployed UTC interpretation for naive IBKR news times, with malformed/out-of-window data remaining unverified.
- [x] **Step 5: GREEN and commit.** Repeat Step 2; add `tests/test_news_client_cleanup.py`, `tests/test_ibkr_source_intraday.py` and `tests/test_ibkr_price_request_diagnostics.py`. Confirm callbacks/error policy are restored on success/error/timeout. Commit named files as `fix: bound owned IBKR news requests and ignore late frames`.

### Task 3: Fair Budget, Retry Coverage And Durable Partial Results

**Files:** Modify `src/news_normalized/ibkr_runtime.py`, `src/news_normalized/ibkr_adapter.py`, `src/news_normalized/ibkr_cli.py`, `src/news_normalized/writer.py`, `src/news_normalized/store.py`, `src/news_sync_status.py`; modify `tests/test_normalized_ibkr_worker.py`, `tests/test_news_normalized_ibkr_adapter.py`, `tests/test_news_normalized_retry_queue.py`, `tests/test_news_normalized_writer.py`, `tests/test_news_normalized_writer_locking.py`, `tests/test_news_sync_status.py`.

**Interfaces:**
- `IBKRNewsBudget(deadline: float, *, headline_timeout_seconds: int, request_spacing_seconds: float)` in `ibkr_runtime.py`: `remaining_seconds() -> float`, `set_remaining_tickers(count: int) -> None`, `allow_optional(timeout_seconds: float) -> bool`, `allow_primary(timeout_seconds: float) -> bool`, `optional_deadline() -> float`. Operator-approved option (a): reserve `count * (headline_timeout_seconds + request_spacing_seconds) + 5s` only before fallback/immediate retry work. Apply that optional deadline to its reconnect/qualification/pacing too. First fresh body attempts are normal work with their own body timeout, remaining deadline and 5s cleanup reserve, not that worst-case headline reserve. Do not promise every ticker can fit when bodies are slow.
- Extend `IBKRRuntimeGateway(source, *, settings: IBKRNewsSettings | None = None, budget: IBKRNewsBudget | None = None)`; existing test/caller defaults remain bounded. It owns retry/selection/diagnostic aggregation and supplies `news_requests` to the CLI.
- Add optional writer parameters `admit_work: Callable[[str, str | None], bool] | None = None`, `commit_cb: Callable[[dict[str, int]], None] | None = None`, `audit_partial_as_failed: bool = False`, `retry_bodies_after_headlines: bool = False`, `check_retry_queue: Callable[[], str | None] | None = None`. Stages are headline/body/body_retry; callbacks acknowledge committed aggregate counts only. IBKR drains selected durable retry/pending work after headlines using the remaining deadline; other providers keep their existing retry-first order. Check retry selection/readback before terminal audit so a failed backlog read cannot leave a succeeded audit.
- Add `selected_provider_codes: Iterable[str] | None = None` to `select_ibkr_body_retries`, separately from `available_provider_codes`. Backlog summaries continue to describe availability; selection filtering never rewrites entitlement or retry dates.
- CLI accepts `--news-settings-json` and `--news-budget-seconds`, containing only validated nonsecret settings and the parent's remaining budget. Existing standalone defaults use the same bounded contract.

- [x] **Step 1: Add failing coverage/retry tests.** `test_retry_uses_fresh_id_and_keeps_unresolved_feed_gap` checks one additional attempt, dedupe by provider/article ID, no retry on empty/denial/10172, and reconnect/discovery within deadline. `test_combined_fallback_is_single_pass_and_honestly_attributed` covers timeout/missing-end/denial/saturation, each selected feed once with bounded retries, and no fabricated per-feed empty/timeout outcome. `test_dense_ticker_reserves_later_headlines` verifies fallback/immediate retry cannot spend the later-ticker reserve. `test_default_183_ticker_round_fetches_front_bodies` simulates 11s headlines, 0.2s bodies and configured pacing, verifies bodies for the first/last tickers and completion within 3600s. `test_slow_bodies_obey_job_deadline` verifies finite partial progress, cleanup reserve and unattempted pending bodies. `test_pending_body_leg_runs_after_headlines` proves selected old pending work actually drains rather than being permanently deferred by the opening reserve.
- [x] **Step 2: Add failing selection/status tests.** `test_deselected_body_backlog_is_not_unsubscribed` verifies availability is independent, no body work from excluded feeds, and selected-but-unavailable codes remain selected but unsent. `test_all_feeds_off_does_not_touch_collection_state` verifies no discovery/body/reconciliation/cursor/last-success/backlog mutation and skipped reason. `test_partial_commit_does_not_advance_cursor_or_last_success` checks metadata/body durability, failed provider audit with `ibkr_news_partial`, and structured/status readback partial. Publication/range tests cover the deployed UTC interpretation of naive IBKR times, invalid/out-of-window cursor barriers and 14-day target preservation. `test_wire_retries_count_as_one_logical_body_attempt` pins durable retry limits and next_retry_at.

```python
assert result.status == "partial"
assert provider_run["status"] == "failed"
assert provider_run["error"] == "ibkr_news_partial"
assert cursor_after == cursor_before
assert deselected_body_after == deselected_body_before
```
- [x] **Step 3: RED.** Run `timeout 240 "$PY" -B -m pytest -q -p no:cacheprovider tests/test_normalized_ibkr_worker.py tests/test_news_normalized_ibkr_adapter.py tests/test_news_normalized_retry_queue.py tests/test_news_normalized_writer.py tests/test_news_normalized_writer_locking.py tests/test_news_sync_status.py`; verify new tests fail on missing semantics, not live access.
- [x] **Step 4: Implement selection and bounded retries.** Normal path remains one combined request, totalResults 300. Split only unresolved cases, at most one pass per ticker. Retries use fresh IDs and typed transient failures; partial rows survive, and only separately proven selected-feed coverage clears gaps. Track UTC date bounds under the documented IBKR policy, missing completion and `ibkr_news_range_unverified` for malformed/out-of-window data; do not add pagination or automatic timezone correction. Pacing/retries/optional bodies obey budget and final cleanup reserve.
- [x] **Step 5: Implement writer hooks and honest receipts.** Emit commit acknowledgments only after commit; never count fetches as saved rows. Admission refusal leaves body work in the existing DB backlog and headline cursor unchanged. Do not consume durable attempts for unsent work. Move provider-run completion after leg status calculation; IBKR partial audit fails with its enum while structured result stays partial. Update `read_news_sync_status` to recognize that enum as partial without altering genuine fatal failure. Preserve Massive/Finnhub writer/transaction behavior.
- [x] **Step 6: GREEN and commit.** Repeat Step 3, plus `tests/test_news_normalized_provider_adapters.py`; assert network outside write lock/transaction and commit observer after rollback never acknowledges. Commit named files as `fix: preserve IBKR news coverage and budgeted partial progress`.

### Task 4: News-Only Supervision And Scheduler Audit

**Files:** Create `src/service/news_worker_supervisor.py`, `tests/test_ibkr_news_watchdog.py`; modify `src/service/data_scheduler.py`, `src/service/job_runs_store.py`, `src/news_normalized/ibkr_cli.py`, `tests/test_data_scheduler.py`, `tests/test_job_runs.py`, `tests/test_normalized_ibkr_worker.py`. Reuse Task 1 validators; leave `src/service/prices_worker_supervisor.py` and lock policy unchanged.

**Interfaces:**
- `supervise_news(argv: list[str], *, cwd: str, timeout_seconds: float, allowed_tickers: tuple[str, ...], on_progress: Callable[[dict], None] | None = None) -> dict`: bounded owned subprocess/process-group lifecycle; return returncode/stdout, timeout flag, last validated progress and sanitized cleanup outcome. Adopt the existing price supervision pattern, not a general process framework.
- Progress wire format: `IBKR_NEWS_PROGRESS ` followed by one validated JSON object on stdout; final worker result is one separate JSON line. Cap a progress line at 4096 bytes, final report at 512 KiB, private stderr at 2 MiB; reject oversize/malformed output. Coalesce progress to at most one checkpoint/s except stage change/final checkpoint; article payloads never enter either channel.
- Parent passes one settings snapshot and remaining budget, updates existing scheduler progress/result, and persists validated `news_requests` in the existing `job_runs.result` JSON column; no column rename/migration.

- [x] **Step 1: Add failing watchdog tests with outer time caps.** `test_blocked_discovery_qualification_and_body_hit_whole_deadline` covers prerequisites, not only historical wait. `test_hung_worker_after_commit_retains_acknowledged_not_final_counts` distinguishes saved lower bound from unknown final counts and verifies `ibkr_news_job_timeout`. `test_pipe_holding_descendant_is_reaped_within_cleanup_bound` asserts owned group cleanup within deadline plus 3s and no unrelated process killed. Use fake workers/Gateway, startup included, and load-tolerant outer caps.
- [x] **Step 2: Add failing scheduler tests.** `test_news_timeout_releases_lock_for_next_news_and_prices` asserts both existing admission locks are released. `test_partial_is_consistent_across_worker_scheduler_audit_and_status` verifies no green succeeded audit/last-success. `test_count_only_news_continuation_does_not_require_manual_resume` verifies ordinary next scan uses DB bodies/unchanged cursor. `test_all_off_is_deferred_without_success` checks the skip reason and unchanged cadence. `test_hostile_worker_progress_cannot_leak_secrets` checks scope/enum/size validation and rejection of malformed final counts.

```python
assert receipt["status"] == "failed"
assert receipt["error"] == "ibkr_news_job_timeout"
assert progress["counts_complete"] is False
assert next_news_admitted and next_prices_admitted
```
- [x] **Step 3: RED.** Run `timeout 240 "$PY" -B -m pytest -q -p no:cacheprovider tests/test_ibkr_news_watchdog.py tests/test_data_scheduler.py tests/test_job_runs.py tests/test_normalized_ibkr_worker.py tests/test_ibkr_gateway_lock.py tests/test_ibkr_lock_owner.py`; missing-news-supervision tests must fail promptly.
- [x] **Step 4: Implement news-specific supervision.** Start the monotonic deadline before spawn, receive safe progress during blocking work, and enforce owned group termination/reaping on deadline/output overflow. Keep private stderr out of audit/API; never reconstruct exact final counts from a last checkpoint. Preserve price and unrelated subprocess limits. CLI reserves 5s cleanup, stops admitting work at exhaustion, and closes its owned source in finally.
- [x] **Step 5: Wire scheduler outcomes.** Snapshot settings before acquisition and validate before sending; all-off exits without collection side effects. Route only normalized IBKR news through the new supervisor. Separate whole runtime from Gateway-lock occupancy; use recorded due/start evidence for price admission delay or report unknown. Hard timeout audits failed; useful partial is structured partial/audit failed with `ibkr_news_partial`; all-off audits deferred. Extend `finish_run`'s narrow deferred exception to permit `ibkr_news_no_providers_selected` only for skipped IBKR news, preserving the existing busy exception and rejecting arbitrary deferred results. Remove only IBKR news's count-only continuation hold, not other providers' resumable continuations. Preserve zero-wait admission and existing busy retry/deferred receipts.
- [x] **Step 6: GREEN and commit.** Repeat Step 3, plus `tests/test_ibkr_price_watchdog.py`, and verify a late callback/worker cannot mutate the next run. Commit named files as `fix: supervise IBKR news deadlines and persist honest job outcomes`.

### Task 5: Existing Settings And Job Surfaces; Whole-Branch Verification

**Files:** Create `apps/arkscope-web/src/settings/IBKRNewsSettingsSection.tsx`, `apps/arkscope-web/src/settings/IBKRNewsSettingsSection.test.tsx`, `apps/arkscope-web/src/settings/IBKRNewsDiagnostics.tsx`, `apps/arkscope-web/src/settings/IBKRNewsDiagnostics.test.tsx`. Modify `apps/arkscope-web/src/api.ts`, `apps/arkscope-web/src/settings/NewsStorageSection.tsx`, `apps/arkscope-web/src/settings/NewsStorageSection.test.tsx`, `apps/arkscope-web/src/settings/settingsReadCache.ts`, `apps/arkscope-web/src/settings/settingsReadCache.test.ts`, `apps/arkscope-web/src/settings/dataScheduleControls.tsx`, `apps/arkscope-web/src/settings/dataScheduleControls.test.tsx`, `apps/arkscope-web/src/SettingsNewsStorage.test.ts`, `apps/arkscope-web/src/i18n/resources/en/settings.ts`, `apps/arkscope-web/src/i18n/resources/zh-Hant/settings.ts`, `apps/arkscope-web/src/i18n/resources.test.ts`. Update `docs/data/IBKR_PACING_AND_ERROR_SEMANTICS.md` with the reviewed installed-SDK wait inventory/remaining evidence limits; update spec/plan status only with actual evidence.

**Interfaces:** `IBKRNewsSettings`, `IBKRNewsRequests`, `IBKRNewsSettingsResponse` in `api.ts` mirror Tasks 1/4; `getIBKRNewsSettings()` and `putIBKRNewsSettings(settings: IBKRNewsSettings)` use existing request/error handling. `<IBKRNewsSettingsSection />` belongs in existing news Settings; `<IBKRNewsDiagnostics diagnostics={...} />` is reused for its latest validated receipt and existing data schedule/job details.

- [x] **Step 1: Add failing UI tests.** `settings_render_defaults_and_enforce_zero_rules` checks all six numeric controls, follow-discovered versus checkboxes, Apply/error/dirty states and readonly permissions. `unavailable_selection_is_preserved` checks explicit all-off and unavailable selected feed visibility without auto-disabling. `partial_and_unmeasured_diagnostics_are_not_green` checks saved/unfinished/unknown counts, combined vs measured feeds, completed-only latency/sample counts, and collapsed failure/feed details. `latest_deferred_receipt_does_not_replace_prior_run_with_success` checks busy/all-off and prior provider snapshot without stale-green status. Verify cache refresh/invalidation does not reset unsaved settings.

```typescript
expect(settings.headline_timeout_seconds).toBe(30);
expect(settings.body_timeout_seconds).toBe(10);
expect(settings.job_timeout_seconds).toBe(3600);
expect(diagnostics.counts_complete).toBe(false);
```
- [x] **Step 2: RED.** In `apps/arkscope-web`, run `npm test -- src/settings/IBKRNewsSettingsSection.test.tsx src/settings/IBKRNewsDiagnostics.test.tsx src/settings/NewsStorageSection.test.tsx src/settings/settingsReadCache.test.ts src/settings/dataScheduleControls.test.tsx src/SettingsNewsStorage.test.ts`; new tests must fail for missing controls/outcomes.
- [x] **Step 3: Implement scoped UI.** Use existing form/checkbox/numeric input conventions, current icons/tooltips and translated copy; include accepted ranges/zero semantics without marketing/help prose. No cards/new dashboard. Display snapshot age, runtime/stage, measured lock occupancy, deferred scopes and expandable feed diagnostics; avoid raw backend exception text. Existing schedule/task routing remains unchanged. Recompute i18n counts from actual resources, not estimated additions.
- [x] **Step 4: GREEN and visual verification.** Repeat Step 2, then `npm run typecheck` and `npm run check:i18n-literals`. Use a mocked API browser harness for desktop 1440x900 and mobile 390x844 screenshots: controls/labels fit, no overlapping, collapsed tables usable, unknown/partial/busy states distinct. Do not connect the test harness to production stores. Run `npm run build` on the isolated branch; do not restart the App.
- [x] **Step 5: Targeted mutations.** Temporarily return to the SDK 4s wrapper, remove request timeout, bypass the later-ticker reserve, classify partial as succeeded, accept raw diagnostic fields, and disable whole-job expiry, one mutation at a time. The exact owning tests above must fail within their outer caps, not hang. Restore only these deliberate test edits and re-run affected suites; keep raw artifacts private outside Git.
- [x] **Step 6: Full verification in the actual shared environment.** Run `timeout 10800 "$PY" -B -m pytest -q -p no:cacheprovider tests`, `npm test`, `npm run typecheck`, and both `python3 -I -S tests/repository_hygiene.py --all-tracked` / `--history-ref HEAD`. Backend may be partitioned into explicit disjoint file lists with final totals if machine load requires it; no private old SDK. Report all skips/failures and identify any flaky test before claiming all green.
- [x] **Step 7: Commit and hand off one branch.** Commit named public UI/docs files as `feat: expose bounded IBKR news controls and request diagnostics`. Re-run `git diff --check` and both hygiene checks at final HEAD. Report commit, test totals, mutation results, actual changed files and any remaining acceptance gaps to Opus; do not merge or deploy without that review. All existing prices/Massive/Finnhub behavior must remain covered.

## Candidate Verification (2026-10-04)

- Shared environment: `~/.virtualenvs/llm_app/bin/python`, without dependency changes, production DB access or real Gateway calls.
- Unique `tests/` coverage: **15,344 passed, 41 skipped, no unresolved failure** across 525 files. This is disjoint final coverage, not a single all-files command returning exit 0.
- The first all-files run returned 15,307 passed, 41 skipped, three obsolete exact-route assertions and 14 browser setup errors (missing worktree Vite path). All failed/error cases were in the final affected-file set; the missing path was an ignored link to existing modules, not a package installation.
- Final replacement: all 119 IBKR/news/scheduler-related files, **3,072 passed, 10 skipped in 247.30s**. The other 406 files cover 12,303 unchanged cases (12,272 passed, 31 skipped); their saved node IDs are identical to final collection. Every changed Python test is in the replacement set. Full collection now contains 15,385 cases; the first saved collection contains seven more affected cases than the original all-files execution, not seven extra unchanged cases.
- Before the final replacement, an old bootstrap assertion still treated empty provider discovery as successful empty news; it now requires incomplete coverage and zero request calls. Another run hit the existing price test `test_timeout_retries_are_finite_and_cancel_actual_request[False-qualification]`: its isolated pytest child exceeded the startup-inclusive 5s cap. Only that test helper's outer cap is now 10s; 10ms request waits, exact retry/cancellation/cleanup assertions and production price policy are unchanged.
- Frontend: **2,256 passed / 135 files**; typecheck, literal scanner and build exit 0. Existing large-bundle warning remains. Intercepted browser: four passed, desktop 1440x900/mobile 390x844, en/zh-Hant, no production API access or page overflow. Translation inventories: settings 1518 / total 3499.
- Eight deliberate mutations failed normally within their outer bounds: fixed four-second wait, unbounded request, body starvation, missing later-ticker reserve, false-success audit, raw diagnostics, missing whole-job expiry, optional prerequisites consuming the reserve. All mutations restored before final verification.
- Independent scoped recheck confirmed fixes for empty discovery, malformed wire dates, lost acknowledgments, optional prerequisite budgets, false coverage, no-work failure semantics, cache races, hidden lower bounds and stale all-off audit precedence. This is not Opus merge approval.
- Private logs, file lists, collection comparisons and screenshots remain under `.superpowers/sdd/2026-10-04-ibkr-news-reliability-slice-a/` outside tracked content. Repository hygiene and diff checks are required again at final HEAD.

Production acceptance is still outstanding. Malformed/out-of-window publication
data prevents cursor advancement under the documented UTC policy; longer waits
are not proof of entitlement or improved live throughput. No branch merge, push,
restart, schedule change or production migration is included in these results.

## Timezone Review Correction (After `ffca874d`, 2026-10-04)

- [x] Reproduce the naive wire-time coverage regression through the installed SDK and real worker/temp DB, not only a formatting helper.
- [x] Restore IBKR-only UTC interpretation and `Z` persistence; retain malformed and both out-of-window cursor/last-success barriers. Existing REST adapters are unchanged.
- [x] Reinstate naive-as-unverified as a deliberate mutation: two tests failed normally (exit 1), two passed in 1.05s; restore the correction before final verification.
- [x] Document review-supplied 10/10 naive timestamps and 11 cross-source pairs (10 zero-hour, one minus-one-hour), without claiming a universal timezone guarantee.
- [x] Run final regression/hygiene checks, record the failures below and hand off the new candidate for Opus review. No merge or deployment authorization is implied.

### Correction Verification (2026-10-05)

- Actual shared Python environment, offline SDK callbacks and temporary databases only. No dependency, production data, schema, Gateway or deployment change.
- Fresh all-files run: **15,350 passed, 41 skipped, two failed in 3585.71s**; exit 1, not an all-green result. The new timestamp regressions passed.
- One failure was an unreviewed former-brand mention in the new evidence paragraph. Corrected its product name to Massive, retaining the lowercase durable source ID explanation; the brand file then passed all four tests without changing its allowlist.
- The other failure was `test_sa_financial_settings_browser.py::test_parser_pause_popup_and_resume_fit[390]`: Chromium returned `Page.captureScreenshot: Unable to capture screenshot`. A subsequent 240-case combined check passed 239 cases but hit the same screenshot error at `[320]`. No layout assertion failed before the capture; the remaining resume assertions were not executed on those failed attempts. SA code and tests are unchanged in this correction, and the intermittent capture failure's cause is not established.
- Final owning/shared-provider/brand check: **234 passed in 20.32s**. The complete SA browser file separately passed **six cases in 11.24s**; the exact `[390]` case also passed five independent repeats. These rechecks are not added to the all-files total or represented as a fresh all-files exit 0.
- Restoring naive-as-unverified failed normally: **two failed, two passed in 1.05s**, exit 1, within the outer deadline. The mutation was removed before all final runs.
- Independent read-only review found no blockers in this seven-file correction; both repository-hygiene checks and the whole candidate diff check passed. Opus review and production acceptance remain pending, with the screenshot instability disclosed.

The optional drift monitor is deferred. Optional-retry worst-case reserves are
unchanged; post-deployment observations must include actual timeout/retry rates,
whole-job time, Gateway lock occupancy and price admission delay before changing
that policy.

## Deployment And Measurement Handoff (Not Authorized By This Plan)

- After Opus approves Slice A, agree on one backend restart and front-end build. Make private WAL-safe backups first; wait for any active owned IBKR job. No Gateway/Firefox restart and no schema migration.
- Observe three ordinary IBKR news runs and the following price run. Record per-ticker headline waits versus qualification/body/pacing/retry time, whole job runtime, lock occupancy, failed/empty/completed evidence and price due-to-start delay (unknown if not measured). No forced backfill/cadence change/failure clearing.
- 183 x 11s is a roughly 34-minute headline-only scenario, not a formal-round benchmark; successful cursor rounds can differ, and incomplete cursors may still cover more than two hours. Longer valid waits can raise total runtime; acceptance requires bounded truthful progress, not artificially short runs.
- Frequent rounds over 30 minutes inform later batching/concurrency assessment after news pacing review. Gateway admission redesign follows already-planned work/acceptance, prioritizing quote/account/portfolio needs separately; do not use this observation to change lock policy now.
- Slice B requires its own review and production migration approval. Do not promise trusted sentiment, A-to-ticker association, Broad Tape or title-less ingestion from Slice A.
