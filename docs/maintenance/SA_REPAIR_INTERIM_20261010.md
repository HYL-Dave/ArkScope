# SA Comment Repair Interim Acceptance

> Portfolio case identifiers are fictional. Historical counts and operational timestamps are unchanged. Do not use example identifiers to select live records.

Historical interim snapshot. The [October 11 closeout](SA_REPAIR_RELIABILITY_CLOSEOUT_20261011.md)
now accepts full-day reliability, not efficiency. Preserve the observations below
as the morning baseline; their pending acceptance language is no longer current.

Read-only snapshot: October 10, 2026, 08:40:22 Asia/Taipei. This is an interim
check of the approved repair/backoff rollout, not full-day acceptance. The
complete Taipei October 10 window ends October 11 at 00:00 (October 10 16:00Z).
No production settings, DB rows, queues or recovery flags were changed.

## Operational Evidence

- Collector idle, not paused; zero unfinished acquisition tasks at the snapshot.
- Today: 35 market-news and 9 Alpha Picks routine jobs, all succeeded.
- Since the rollout baseline: zero jobs containing `protocol_invalid`,
  `invalid_extension_event`, `collector_recovery_required` or
  `collector_unavailable`.
- Today: 27 completed repair attempts, all with `comment_repair`, `progress`
  and `scan_metrics`; every `measured_rounds == rounds`.
- Four `stable_bottom` successes for 9500143, six new comments in total.
  Twenty-three attempts truthfully deferred with `timeout`.
- Zero observed `no_progress` stops. Runtime evidence therefore does not yet
  exercise that safety net or prove its bottom-confirmation behavior.
- Five large threads remain pending. Cooling threads are not marked completed,
  and other eligible articles continued receiving attempts.

| Article | No-yield streak | Best loaded count | Cooling until Taipei |
| --- | ---: | ---: | --- |
| 9500125 | 3 | 911 | October 10 10:01:14 |
| 9500127 | 2 | 941 | Not cooling |
| 9500129 | 2 | 879 | Not cooling |
| 9500131 | 5 | 1,002 | October 10 21:12:40 |
| 9500132 | 4 | 907 | October 10 14:16:53 |

All five retain target revision 1. The snapshot supports actual persisted
cooldown behavior; it is not a new-revision reset or manual-bypass live test.

## Occupancy Not Yet Passing

The requested 10.91h baseline is 39,262,960ms of receipts attributed to their
Taipei October 8 start date, including one attempt ending after midnight.
Actual overlap clipped to that calendar day is separately 38,893,437ms (10.80h).
Do not compare these two definitions as if they were the same metric.

For the same 00:00-08:40:22 observation window:

| Day | Attempts started | Collector overlap |
| --- | ---: | ---: |
| October 8 baseline | 32 | 3.84h |
| October 10 | 27 | 4.18h |

Attempts are fewer, but occupancy has not decreased in this partial-day
comparison. No full-day reduction is claimed. Finish the October 10 window and
use the same definition for both dates, reporting cross-midnight attempts
separately. Do not extrapolate the morning into a full-day success.

## Scan Metrics

The 23 timeout attempts loaded 826-941 comments. All rounds are measured, so
the following shares use the sum of `round_ms_total` (9,991,351ms):

| Phase | Milliseconds | Share of round total |
| --- | ---: | ---: |
| Read comments | 473,678 | 4.7% |
| Classify controls | 692,144 | 6.9% |
| Click controls | 66,479 | 0.7% |
| Loading query | 25,667 | 0.3% |
| Traversal | 2,094,812 | 21.0% |
| Unmeasured within round | 6,638,571 | 66.4% |

Total scan time is 14,262,613ms; another 4,271,262ms is outside round timing,
including inter-round waits and other work. The residual is **unmeasured time**,
not proven transport overhead or proof that the page main thread is the cause.

The latest five timeout observations have no bottom-confirmation rounds; their
read counts are not evidence that the whole thread is complete. Counts alone
also cannot establish why throughput fell from approximately 1,000 comments.
Next proposed measurement: separately observe background executeScript call,
actual page-script start and return, using compatible monotonic timing. Review
that evidence before changing wait intervals or batching traversal. No such
change is implemented in this integration and no time budget was increased.

Stored operator settings remain 900s repair interval, 600s single-page budget,
00:00-00:00 all-day window. The four new backoff/no-progress keys are absent
from saved settings and use the admitted defaults. Do not replace these with
the original 00:00-06:00 proposal or write defaults into formal settings.

Evidence: private `sa-interim-20261010T004022Z.json` and the read-only extraction
script under the provider integration maintenance directory. Reads use SQLite
`mode=ro`, `query_only`, short per-store snapshots and no App store constructors;
the three stores are not a single cross-database transaction. Reports contain
job/timing identifiers and counters, not captured prose or credentials.
