# IBKR Price Worker Liveness Repair

**Goal:** Bound an unresponsive IBKR price collection, preserve truthful per-ticker outcomes and expose blocked IBKR work.

**Scope:** The user's 2026-10-03 repair instructions. Implement in an isolated branch, submit the candidate to Opus, then arrange deployment separately. No push, production database edits, Gateway restart or live provider test.

## Investigation

- Job 33312 ran for 27,398 seconds before an authorized SIGTERM. Parent capture pipes retained no usable stage receipt after termination; zero reported scanned tickers does not prove zero requests.
- The price subprocess supervisor has no deadline. `ib_insync` defaults `RequestTimeout` to zero, and contract qualification awaits an unbounded future. Historical requests have an internal timeout but return an empty result on expiry, which is not a trustworthy success signal.
- These are reproducible liveness/diagnostic defects, not proof of the exact interrupted request. No stack dump survived. Record the exact October incident wait site as unconfirmed.
- July's EIR-005 was a managed-sandbox socketpair/self-pipe denial. The October worker was a native desktop child with an established Gateway connection; fresh native socketpair and cross-thread wakeup probes succeed. There is no positive evidence of the July failure signature here.
- Lock-timeout exits precede job creation, so missing news rows cannot establish that no attempt occurred. News jobs 33335 and 33340 subsequently completed 183 tickers in 187 and 194 seconds without restarting the Gateway.

## Design Decisions

- Retain shared Gateway exclusion for this patch. Official TWS supports multiple client IDs; the existing single-session rationale is inaccurate. A possible follow-up is independent price/news execution gates with shared request pacing and market-write admission. This needs review and is not implemented here.
- Single blocking request budget: 60 seconds. Qualification and historical timeouts remain typed per-ticker failures; historical cancellation must not become a successful empty response. At most one retry for ordinary timed-out price requests; prepared repair requests remain single-attempt and metered.
- Historical calls outside the scheduled price worker use the same cancellation-aware boundary without adding retries. Otherwise the new outer timeout can bypass the library's inner cancellation handler. Preserve normal returns and restore connection settings after each dispatch.
- Whole price worker deadline: default 1,800 seconds, configurable through `schedule.ibkr_prices.job_timeout_seconds` in Settings. The recent successful 183-ticker runs took 429-431 seconds; 30 minutes allows approximately four normal runs' worth of time without hours of lock starvation. Require an integer from 1 to 86,400 seconds; zero is not unlimited.
- Supervise the dedicated worker process with a monotonic deadline and bounded pipe handling on the deployed Linux/POSIX platform. On expiry, terminate/reap its process group and close its connection through process exit; retain `price_collection_timeout`, the last safe phase/ticker and fetched-ticker progress. Cleanup has a bounded grace, never an unbounded wait. Also clean descendants after normal leader exit. Bound stdout to 64 KiB and private stderr to 2 MiB at the next poll; raw stderr is not retained as evidence.
- Progress is allowlisted JSON on the private worker stderr channel, not raw provider logs. Distinguish fetched progress from committed rows; buffered results are not claimed as stored after a timeout (`counts_confirmed=false`). Preserve the two fixed per-ticker request-timeout codes through the sanitized worker result and durable job record.
- Busy Gateway admission is a visible skipped attempt, not a hidden queue. Record a terminal `deferred` audit row with result `status=skipped`, reason `ibkr_gateway_busy` and known owner/job/acquisition time. Preserve prior durable success/failure state. Unknown legacy owners stay explicitly unknown.
- Scheduled busy admission retries after 60 seconds, independently of mutable UI results, so normal overlap cannot suppress news for two hours or prices for twelve hours. Suppress retry while the source runs, clear the retry upon admission and resume the configured cadence. Manual busy skips do not accelerate scheduled work. Restore first-run retry timing from the latest durable busy audit after restart.
- Show elapsed duration in the existing schedule table; price runs beyond half the configured deadline are suspected stuck. Expose last safe phase/progress and blocked-owner evidence without provider prose or credentials. After restart, recover a verified busy audit from existing job history without replacing newer results, active work or the previous successful/partial outcome.
- Capture a job's deadline when its worker starts; changing Settings applies to the next worker, not an already-running process. The Settings/status UI changes also require the frontend build to be refreshed at the agreed cutover; the Gateway is unaffected.

## Work Items

- [x] RED: silent/partial fake Gateway requests, worker stall and durable lock-skip evidence. Original qualification/history both outlive the probe after a successful fake handshake; exact production wait remains unconfirmed.
- [x] Implement finite request completion, cancellation and ordinary retry without changing prepared-repair request budgets.
- [x] Implement bounded worker supervision/progress and finite Settings control; retain normal result protocol and three-state outcomes.
- [x] Implement lock-owner telemetry and durable busy audit; keep shared exclusion.
- [x] Add Settings/elapsed/suspected-stuck UI and locale/browser checks.
- [x] Run focused and full backend tests in the actual shared environment, frontend/typecheck/build and both hygiene checks.
- [x] Freeze and commit the candidate for Opus; no merge or deployment. Record live news/price observations separately.

## Verification Evidence

- Focused backend: 473 passed, 9 skipped, using isolated state and fake Gateways only.
- Frozen backend suite: 14,856 passed, 41 skipped, 1 deselected, no failures in the actual shared Python environment. The one test requiring an encrypted document excluded by the isolated checkout passed separately in the clean formal repository, with operator `.env` and profile DB guarded. The suite's one warning is an existing mocked Anthropic model deprecation.
- Final frontend-only restart audit fix: 2,234 frontend tests passed; 14 offline browser cases passed (the original 10 plus four new regressions). Typecheck, i18n checks and production build passed. These browser cases were rerun after the frozen backend suite's earlier UI checks; Python code did not change.
- Both repository hygiene checks passed. Detailed logs and private browser screenshots are outside the repository under `<maintenance-root>/ibkr-watchdog-20261003/`.
- At candidate handoff, the formal master, App/backend process identities and healthy backend remain unchanged. News run 33340 succeeded at 21:54 Taipei, with 183 tickers and zero errors. The upcoming 23:52 price run and any post-deployment behavior remain separate live acceptance work.

## Acceptance

Use only offline transports or loopback fake Gateways. A silent peer and partial response must terminate in bounded time, release leases and allow a subsequent fake news task. A single failed ticker must not prevent another ticker's success. Normal payloads/rows must be unchanged; retries must remain finite. Test silent pipes, invalid progress, stale owners, interrupted workers and strict Settings validation. Full production-data acceptance is pending review and an agreed backend restart; the 23:52 Taipei price run remains on the old deployed code until then.

## References

- [ib_insync request timeout](https://ib-insync.readthedocs.io/api.html)
- [TWS client connectivity](https://interactivebrokers.github.io/tws-api/connection.html)
- [IBKR historical pacing](https://interactivebrokers.github.io/tws-api/historical_limitations.html)
- [Native/sandbox incident register](../../design/ENGINEERING_ISSUE_REGISTER.md)
