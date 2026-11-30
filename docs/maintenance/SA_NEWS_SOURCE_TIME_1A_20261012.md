# SA News Source-Time 1a Review Handoff

> Portfolio case identifiers are fictional. Historical counts and operational timestamps are unchanged. Do not use example identifiers to select live records.

Historical review handoff. Its candidate subsequently deployed as `3cedbc43`
on October 12, 23:55 Taipei, without a schema change. Post-midnight acceptance
failed on the relative-calendar assumption; see the
[October 13 follow-up](SA_NEWS_RELATIVE_DAY_20261013.md). The original scope and
verification record below are not the current calendar contract. Historical
492-row repair and 269-body collection remain paused.

Branch: `fix/sa-news-source-time-20261012`; product candidate: `7fcd568e`.
Worktree: `<worktree>`.
Review base: `ecc63eec` (the previously reviewed audit/design on `4de519c1`).
The table below records the implementation boundaries. The [calendar follow-up](SA_NEWS_RELATIVE_DAY_20261013.md) records the later correction.

| Commit | Scope |
| --- | --- |
| `a8130efe` | Phased design amendments and 1a implementation plan |
| `beeac0e5` | Source-zone card clocks and regression vectors |
| `9e3f5b9d` | Identity-scoped news detail publication evidence |
| `654de5f8` | Native future guard, storage roundtrips and real browser tests |
| `7fcd568e` | Independent review's primary-scope/exclusion fixes and tests |

## Scope

- Cards resolve `America/New_York` calendar days and wall clocks through Intl
  IANA rules. Browser timezone is diagnostic only. Year/weekday validation,
  calendar Yesterday, date precision and genuine Now are retained.
- Invalid/future/ambiguous/nonexistent clocks are unknown, never shifted or
  clamped. Native explicit timestamp evidence also rejects future instants
  before canonical second truncation.
- News detail reads identity-scoped header time, head article publication
  metadata and NewsArticle datePublished. Other article IDs, recommendations,
  comments and modified dates cannot supply publication. All admitted values
  must agree; null/conflict does not overwrite a previously good publication.
- No schema change; local IDs and all historical data are untouched. No App
  source changes. Alpha Picks keeps its separate calendar-date behavior.
- The revised [phased design](../superpowers/specs/2026-10-12-sa-time-semantics-design.md)
  includes 1b provenance precedence, immutable identity input, native-ID
  upgrades, fold/gap exclusions, March-cohort sampling and incremental capture
  admission amendments. Those changes remain design-only.

## Verification

All tests use `tests/offline_runner.py`, separate disposable paths and the
formal-data/network guards. Browser requests are intercepted fixture pages,
not live Seeking Alpha requests. Installed packages were not changed.

| Check | Result |
| --- | --- |
| Unmodified capture/store baseline | 45 passed |
| Card RED before fix | 51 assertion failures, 47 passed |
| Card GREEN | 98 passed |
| Detail RED before fix | 49 failed, 7 passed (missing metadata and guards) |
| Detail + existing AP body/identity | 181 passed |
| Native future-evidence RED | 2 assertion failures: invalid writes succeeded |
| Native/read/recovery + real Chromium/Firefox, three zones | 54 passed |
| Review-fix boundary cases, including positive controls | 17 passed |
| All SA + repository/suite hygiene | 3,687 passed, 0 failed, 0 skipped; 1,051.64s |
| Tracked/history repository hygiene and diff whitespace check | Passed |

Environment setup findings: the documentation worktree initially lacked the
jsdom module path (34 failures/11 passes). Reusing the existing node_modules
resolved that. Offline XDG isolation initially hid installed browser binaries
(6 launch failures/48 passes); explicit PLAYWRIGHT_BROWSERS_PATH resolved it.
Neither setup failure is counted as a product pass.

Four sequential mutations were caught, then restored:

| Mutation | Failures |
| --- | --- |
| Source timezone changed back to browser timezone | 14 |
| Card future guard removed | 3 |
| Other NewsArticle ID accepted | 2 |
| Native future guard removed | 2 |

Restored SHA-256 values before the independent review's scoping amendments:

- `scrape_market_news.js`: `7bb59529eec563f1e33162f6182a9213a6358df2fb81271a4de20fc4f8d2297b`
- `scrape_detail.js`: `73c504e42dbad46346b7d675874ac612cca56350fae23b55d07e9cacf648caae`
- `news_publication.py`: `ffdb84d8e62553c6b8ce59328b4919bb3550649316c68f65e0b2186966542f64`

The fresh read-only review found two P2 issues: provider date markers in a
secondary article were insufficiently scoped, and body JSON-LD did not reuse
class-based comment/recommendation exclusions. Both were reproduced (12 failed,
4 positive controls passed), then fixed. A title-adjacent secondary article
without a heading added another failing boundary case. Primary title metadata
and legitimate head/body JSON-LD remain accepted. No follow-up behavior was
added outside these findings.

Final detail scraper SHA-256 after the scope fixes:
`a0143dc6af6a250ce61132fb4ffc47fbd6b82b8aa09ea0cf4831d40eec1dfff1`.
Card and native hashes above are unchanged.

The first full-SA invocation was deliberately interrupted at 715 passed after
269.25s to address these findings. It is not counted as a completed regression.

Final full-SA invocation (serial, after the last product change):

```sh
env PLAYWRIGHT_BROWSERS_PATH="$HOME"/.cache/ms-playwright \
  ARKSCOPE_VERIFICATION_WORK=/tmp/arkscope-news-time-1a-allsa-final \
  ARKSCOPE_FORMAL_DATA="${ARKSCOPE_REPO_ROOT:?set ARKSCOPE_REPO_ROOT}"/data \
  "$HOME"/.virtualenvs/llm_app/bin/python tests/offline_runner.py \
  tests/test_sa*.py tests/test_repository_hygiene.py tests/test_suite_hygiene.py \
  -q --tb=short
```

Local console log: `/tmp/arkscope-news-time-1a-allsa-final.log`.
The full non-SA backend and frontend npm suites/build are not rerun in this
batch: no App source, package pin, harness or non-SA provider changed. Existing
SA browser acceptance tests are included above, in addition to the six new
Chromium/Firefox source-time contexts. No production/browser build was replaced.

## Parallel Operational Observation

Read-only SQLite (`mode=ro`, `query_only`) observation during this work. No jobs
were requested and no collector/lock/setting was changed.

IBKR news has now completed the two requested natural post-rollout runs:

| Run | UTC start/end | Requested/scanned | Incomplete/unrequested | Job duration | Gateway lock |
| --- | --- | --- | --- | --- | --- |
| 35294 | 10/12 11:22:06-11:24:03 | 183/183 | 0/0 | 117.000s | 116.654s |
| 35308 | 10/12 13:22:26-13:24:43 | 183/183 | 0/0 | 136.999s | 136.647s |

Both receipts have verified coverage, complete counts and no errors. They
inserted/fetched 36/36 and 71/71 articles/bodies respectively. This verifies
observed operation, not a live recurrence of the optional-budget failure.
Price run 35310 succeeded at 13:44:15Z (405.999s), after starting at 13:37:29Z
with both news locks already ended. A schedule-delay claim requires its
scheduling evidence, not just those start/end times.

SA three-stage samples are still short of two large threads x three attempts:

- Large thread 9500129, run 35291: 106/106 timed rounds, zero unavailable,
  dispatch-to-entry 77.69%, page execution 22.26%, exit-to-receipt 0.05% of
  426.134s timed round trips. Timeout, 283 expansion clicks.
- 9500143, run 35305: terminal scan, 50/50 timed rounds, zero unavailable,
  21.152s round trips. It is not another attempt of either designated large
  thread and must not fill the six-attempt quota.

These observations do not change scanning behavior or the timing acceptance
denominator. Continue natural collection; do not infer a general bottleneck
from one large-thread sample.

## Review And Rollout Gate

Opus review and an operator-approved idle maintenance window are still needed.
Coordinate extension reload with native/backend switch; do not interrupt an
active collector. No store migration or historical repair is part of 1a.
After rollout, compare newly observed card/detail evidence on the same news ID,
check source timezone/date precision and detail-over-card precedence, then
confirm normal telemetry/outbox, scheduled runs and collector release.
