# SA Repair Reliability Closeout

> Portfolio case identifiers are fictional. Historical counts and operational timestamps are unchanged. Do not use example identifiers to select live records.

Status: reliability accepted; efficiency not accepted. The operator/Opus closes
the `b7bd7540` through `0676423f` reliability line. This is not acceptance of
complete comment coverage or of the repeated-deep-scan acquisition strategy.
No production state, settings, schedules or collector ownership was changed.

## Independent Read-only Check

Snapshot: October 11, 2026, 04:51:21 Asia/Taipei. SQLite reads used `mode=ro`,
`query_only` and short snapshots, without application store constructors. Each
store has its own snapshot; this is not an atomic cross-database observation.

The comparison attributes the entire completed acquisition receipt to its
Taipei **start date**, including any end after midnight. Counts include an
admission wait that acquired and released the collector without scanning.
This is the same definition as the requested 10.91-hour baseline, not clipped
calendar-day overlap and not the sum of `job_runs.duration_ms`.

| Taipei start date | Attempts | Receipt milliseconds | Hours | Unfinished |
| --- | ---: | ---: | ---: | ---: |
| October 8 | 87 | 39,262,960 | 10.91 | 0 |
| October 9 | 78 | 39,871,184 | 11.08 | 0 |
| October 10 | 67 | 36,961,024 | 10.27 | 0 |
| October 11, through 04:51 only | 17 | 8,369,562 | 2.32 | 1 |

October 8 includes article 9500131, 23:55:33.725 to October 9 00:06:09.523,
635,798ms. October 9 and 10 have no cross-midnight attempts in this definition.
The October 11 subtotal excludes the still-running receipt; do not extrapolate
it or compare it to a complete day. Record the complete October 11 day later
as a pre-redesign baseline, **not an additional acceptance requirement**.

October 10 verification:

- Routine market-news and Alpha Picks jobs: **117/117 succeeded**.
- All 67 acquisition attempts finished. No stuck collector or jobs containing
  `collector_recovery_required`, `collector_unavailable`, `protocol_invalid`
  or `invalid_extension_event` were found for that day.
- 66 actual scans retain `comment_repair`, `progress` and `scan_metrics`.
  Job 34961 is the remaining admission wait, `waiting_for_routine_window`;
  it did not scan and is not missing scan telemetry. October 11 job 34984 is
  the same kind of wait. Report these separately, not as successful scans.
- 9 terminal scans of 9500143, 15 new comments in total, independently satisfy
  the original at-least-one-large-target terminal-history criterion.
- 57 timeouts, 2 new comments in total. No `no_progress` stop occurred; live
  operation did not exercise that safety net.
- At snapshot, a later repair was active normally, without pause/recovery
  state. Five history targets remain pending, not completed by this closeout.

Efficiency improvement is only **5.86%** (36,961,024 / 39,262,960). Repeated
zero-yield scans still dominate occupation. The best-count/best-scroll heuristic
can reset backoff when layout or loading variation advances a historical best;
that does not establish newly covered identities. Do not keep tuning this
heuristic as the primary fix.

## October 10 Timing

All 57 timeout scans have `measured_rounds == rounds`: 5,915 measured rounds.
The 57-scan subset is not the entire 67-attempt occupancy metric above.

| Measurement | Milliseconds | Share of round total |
| --- | ---: | ---: |
| Read comments | 1,138,630 | 4.6% |
| Classify controls | 1,702,919 | 6.9% |
| Click controls | 165,910 | 0.7% |
| Loading checks | 57,343 | 0.2% |
| Traversal | 4,690,832 | 19.1% |
| Unmeasured within round | 16,826,387 | 68.4% |
| Total round trips | 24,582,021 | 100% |

Total scan time: 35,265,542ms. Outside-round time: 10,683,521ms, including
settle sleeps and other work. Mean measured round trip: 4.156s; mean timeout
scan: 618.7s. These cooperative scan budgets are not hard wall-clock deadlines.
The residual is **unmeasured time**, not proven transport cost or proof of a
busy browser main thread. A compatible-monotonic-clock dispatch/start/return
measurement remains useful, but does not justify a behavior change by itself.

| Article | Timeout scans | Loaded range | New IDs |
| --- | ---: | ---: | ---: |
| 9500125 | 19 | 846-1,006 | 0 |
| 9500127 | 13 | 613-1,097 | 2 |
| 9500129 | 7 | 826-879 | 0 |
| 9500131 | 4 | 927-1,110 | 0 |
| 9500132 | 14 | 892-970 | 0 |

The complete-day range includes 613, beyond the previously reported interim
826-1,110 range. Neither row count nor pixel position is a durable checkpoint.

## Next Authority

The [incremental/deep-scan proposal](../superpowers/specs/2026-10-11-sa-comment-incremental-design.md)
supersedes further backoff tuning as the efficiency direction, **pending Opus
design review and a separately approved implementation**. Preserve the existing
release/save verification, task identity, outbox, pause and recovery protections.

Evidence outside the repository:
`<maintenance-root>/sa-provider-design-20261011/sa_readonly.py` and
`sa-baseline-20261010T205121Z.json`. Outputs contain counters/timing and public
article IDs, not article/comment prose, authors, cookies or credentials.
