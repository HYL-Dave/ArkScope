# SA Comment Dispatch Timing

Status: implementation candidate based on deployed `7893ebc7`, not deployed.
This is the already approved diagnostic slice, not an efficiency change.

## Scope

- Record the background dispatch and receipt around `scripting.executeScript`;
  record page entry before DOM work and page exit on every normal/early return.
- Preserve traversal, clicks, 1.6-second settle intervals, stop reasons, deadlines,
  settings, schedules, permissions, schema v9, and existing structural capture.
- Aggregate into existing `comment_repair.scan_metrics`. The JS and Python strict
  validators accept either the entire original metrics shape or that shape plus
  all six new keys. An incomplete group, unknown key, invalid integer or
  contradictory totals is rejected. Old receipts/outbox items remain readable.
- No raw clock origins, URLs, text, author fields or per-round arrays enter the
  persisted summary. The fixed numeric summary stays below 1 KiB in the
  10,000-round tests. Native success/failure saves, readback and collector finish
  use the real JS-to-Python protocol, not identical hand-written wire fixtures.

## Timing Contract

| Numeric field | Meaning |
| --- | --- |
| `timing_measured_rounds` | Rounds with comparable, ordered boundary stamps |
| `timing_unavailable_rounds` | Missing, invalid or inconsistent clocks |
| `timed_round_ms_total` | Round trips for the measured subset only |
| `dispatch_to_entry_ms_total` | Dispatch until the page function starts |
| `page_execution_ms_total` | Page entry until its final measurement |
| `exit_to_receipt_ms_total` | Final page measurement until background receipt |

Both contexts use `performance.now()`. Different relative origins are translated
using the difference between their `performance.timeOrigin` values, not
`Date.now()`. This follows the shared monotonic-time model described in
[High Resolution Time](https://www.w3.org/TR/hr-time-3/) and
[MDN timeOrigin](https://developer.mozilla.org/en-US/docs/Web/API/Performance/timeOrigin).
The background origin must remain unchanged. Entry/exit must fall inside the
translated dispatch/receipt interval. Non-finite, negative, out-of-range or
inconsistent values count as unavailable; no negative value is clipped to zero.
Intervals are floored individually to whole milliseconds, leaving less than
3 ms of rounding residue per measured round.

Browser clock coarsening and sleep behavior can limit cross-context comparison.
The order checks reject incompatible observations, but cannot prove that every
plausible origin offset is correct. Synthetic distinct-time-origin translation and
real Chromium/Firefox separate-window clocks are covered offline; live Firefox
extension timing still needs the natural-schedule observations below. These
tests do not prove how much time SA spends rendering.

## Interpretation

- `round_ms_total` still includes all returned rounds, excluding settle sleeps,
  navigation, final extraction and native persistence. The matched-subset total
  prevents missing clock evidence from looking like zero overhead.
- Require `timing_measured_rounds == rounds` before reporting whole-scan timing
  shares. Also require `measured_rounds == rounds` to compare existing five page
  stage totals. Otherwise report coverage and only the measured subset's shares.
- Dispatch-to-entry includes browser dispatch/injection and scheduling delay;
  exit-to-receipt includes completion, serialization, delivery and background
  scheduling. Neither is a pure transport measurement.
- `page_execution_ms_total` minus the five stage totals remains unmeasured
  in-page time (plus rounding); do not silently attribute it to rendering.
- Existing `round_ms_total` minus the five stage totals is still unmeasured
  time, not established network or IPC cost.

## Verification

Focused RED/GREEN gates used `tests/offline_runner.py` with isolated data and
installed Chromium/Firefox. Before implementation, new behavior checks failed
as expected; a first browser run additionally exposed the isolated cache path,
then the rerun with the explicit installed-browser path failed on missing page
stamps in both browsers. No browser or dependency was installed.

Six serial mutations, restored after each run:

| Mutation | Failing tests |
| --- | ---: |
| Ignore the clock-origin offset | 10 |
| Drop page entry/exit stamps | 3 |
| Drop background boundary stamps | 6 |
| Clip negative translated intervals to zero | 2 |
| Drop timing fields from JS projection | 8 |
| Drop timing fields from Python projection | 8 |

The clipping mutation initially survived because integer errors were also caught
by total conservation. Sub-millisecond negative cases now detect that gap.
Final serial regression, with installed-browser gates enabled:

- All `tests/test_sa*.py`: 3,296 passed in 914.00s; no skips/failures.
- The five shared retained-reader/output-policy/lifecycle/service/agent files:
  360 passed in 18.57s. Sixteen existing JUnit property-format warnings remain.
- Final focused timing/metrics/outbox gate after mutation restoration:
  104 passed in 9.47s, including six additional legacy/current queued-record
  replay cases added after the full run. Receipt identity and values survive a
  simulated worker restart and both protocol validators without adding fields
  to historical records.
- XML union: 3,662 distinct test identities passed, no failed/skipped cases;
  repeated focused tests are not counted twice.
- Independent read-only code review found no correctness findings. It identified
  the outbox test gap (now covered) and the remaining actual extension transport
  timing gate. No reviewer tests ran concurrently with the serial suite.

No frontend UI changed; frontend tests/build are not part of this slice.
Private evidence: `<maintenance-root>/sa-dispatch-timing-20261011`.

## Review And Deployment

Deliver the candidate and regression evidence to Opus before arranging rollout.
This modifies both protocol validators: switch backend/native code and extension
together during an agreed idle maintenance window. No live rollout, collection
request or production setting/database change is authorized by this candidate.

After approval and deployment, retain natural attempts from two large threads,
three attempts each. Check metric coverage, JS/native acceptance, collector
release and routine sync continuity before comparing stage shares. No forced
repairs or longer caps. Decide any acquisition optimization only after the data.

Rollback requires approval and checking queued/persisted new-shape receipts:
the older strict validator cannot consume the six extra fields. Do not erase
outbox items or restore a database to make rollback appear compatible.
