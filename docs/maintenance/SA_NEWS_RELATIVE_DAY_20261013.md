# SA News Relative Calendar Follow Up

Status: isolated review candidate on `fix/sa-news-relative-day-20261013`, based
on deployed `3cedbc43`/schema v10. Keep the automatic schedule running, per
operator decision. No production settings, database, extension build, Gateway
or login changes; no push. This is not a historical repair or a deployment.

Product commit: `77d15ae9`. Internal read-only review found no actionable
findings; it did not rerun tests and does not replace external Opus approval.

## Confirmed Contract And Scope

The first post-midnight 1a observations disproved the all-Eastern calendar
assumption. The dedicated card's Today/Yesterday uses the browser-local
calendar, but its clock remains Eastern. For news 4652179, observation
`2026-10-12T16:39:45.861Z` is October 13 in Taipei. `Yesterday, 12:22 PM`
means October 12 at 12:22 Eastern, consistent with identity-bound detail
`2026-10-12T16:22:36Z`; 1a instead produced October 11.

The [time-only fixture](../../tests/fixtures/sa_news_relative_day_20261013.json)
contains the same 22 audited news IDs from the subsequent natural observation
at `2026-10-12T16:54:49.678Z`. A read-only snapshot verified the label,
observation instant, `publication_browser_timezone=Asia/Taipei`, and
`detail_time` for each. All 22 align at minute resolution under the mixed rule.
No titles, bodies, authors, credentials or original responses are retained.
Opus separately reports historical support (1,122 morning Yesterday cards);
that cohort was not rerun as part of this bounded candidate.

The only runtime change is the relative branch's base calendar. Keep UTC
calendar-day subtraction, New York IANA wall-clock resolution, future/gap/fold
rejection, absolute Eastern dates, genuine Now and detail precedence unchanged.
Western browser zones are synthetic safety tests, not verified SA behavior.
If a reconstructed instant is future, keep it unknown; never change the day
or clamp the instant to make the observation fit.

Rolling-news cards can carry update time while detail metadata carries original
publication. Different minutes across those surfaces are not an internal
detail-witness conflict. Tests exercise both save orders with differing card
and detail clocks. Actual contradictory detail witnesses remain rejected.

## Verification

Tests run serially with `tests/offline_runner.py`; formal-data and external
network guards stay enabled. Real browser runs serve intercepted synthetic
pages, never request live SA. No dependencies installed or downgraded.

- Unchanged capture baseline: 98 passed.
- RED: all 22 real pair assertions failed by exactly one day. The first native
  batch assertion hit its default 20-row query limit; setting the test limit to
  22 exposed the same wrong-day failure through the real native/store reader.
- Revised calendar vectors before the runtime fix: 17 failed, 91 passed.
- Focused capture/detail/native regression: 239 passed in 162.24s, including
  real Chromium and Firefox across Taipei, UTC, New York, Los Angeles and
  Honolulu, and all 22 paired fixtures through native storage/readback.

Three temporary mutations were tested serially and restored:

| Mutation | Assertion failures |
| --- | --- |
| Relative base calendar changed back to Eastern | 22 |
| Clock zone changed back to browser zone | 22 |
| Card future guard removed | 14 (38 positive/other-guard cases passed) |

The restored scraper matches committed code, SHA-256
`b9b46dc78b97ef13c160ad858092d3ca12aaea6157b57f05ae7e590d35b9cec6`.
Final broader regression: **582 passed, zero failures/skips in 187.66s** after
all mutations were restored. Tracked/history hygiene, whitespace and Node
syntax checks also passed. The regression covers news capture,
native storage/readers, feed, health/density, recovery, UI precision, packaging
and repository/suite hygiene. The full SA/non-SA backend and frontend npm suite
are not rerun for this one-branch JS correction; no other production module or
frontend source changed. The prior full-SA result is not counted as a fresh
candidate run.

```sh
env PLAYWRIGHT_BROWSERS_PATH="$HOME"/.cache/ms-playwright \
  ARKSCOPE_VERIFICATION_WORK="${ARKSCOPE_MAINTENANCE_ROOT:?set ARKSCOPE_MAINTENANCE_ROOT}"/sa-news-relative-day-20261013/regression \
  ARKSCOPE_FORMAL_DATA="${ARKSCOPE_REPO_ROOT:?set ARKSCOPE_REPO_ROOT}"/data \
  "$HOME"/.virtualenvs/llm_app/bin/python tests/offline_runner.py \
  tests/test_sa_news*.py tests/test_sa_market_news*.py \
  tests/test_sa_capture_backend.py tests/test_sa_capture_store.py tests/test_sa_feed.py \
  tests/test_sa_extension_packaging.py tests/test_repository_hygiene.py \
  tests/test_suite_hygiene.py -q --tb=short \
  --junitxml="${ARKSCOPE_MAINTENANCE_ROOT:?set ARKSCOPE_MAINTENANCE_ROOT}"/sa-news-relative-day-20261013/regression.xml
```

Verification artifacts are outside the repository at
`<maintenance-root>/sa-news-relative-day-20261013/`.

## Historical Repair And Next Gate

The amended [source-time design](../superpowers/specs/2026-10-12-sa-time-semantics-design.md)
separates relative calendar authority from clock authority. Verified legacy
relative cards had the correct browser/Taipei date; reinterpret that wall clock
in New York using timezone rules. Do not shift stored UTC timestamps blindly.
Retain proven observation/zone requirements, ambiguous-clock rejection and
the unresolved 4,770 anchors. The paused preview tool is not repaired by this
candidate; regenerate its design-backed preview later, before any write.

The approximately 29 exposed card-only rows reported at discovery are not
directly edited. Natural reobservation can update them after this fix deploys;
rows no longer listed enter the historical preview. Detail-protected rows
keep their original publication. Both 492-row and 269-body campaigns stay
paused. Comment relative labels need independent evidence before 1b finalizes
their rule; no comment identity or date is changed here.

Opus review precedes an operator-approved maintenance window and extension
reload. No schema or frontend build changes are needed for this candidate.
After deployment, compare at least 30 original-publication card/detail pairs
around Taipei midnight and Eastern midnight; separate rolling-update cards,
unknown/future results and absolute date-only precision. Confirm normal
receipts/outbox and collector release. Keep 1a time acceptance open until then.
`publication_reason` is not durably stored, so absent reason data cannot be
reported as a zero conflict rate.

## Natural Production Observation

October 13, 01:29 Taipei, read-only observation of deployed `3cedbc43`: market
news runs 35324/35325/35327/35332 succeeded; 35329 failed at list navigation
(`list_navigation_failed`, parsing/save skipped), then 35332 succeeded. Alpha
Picks 35328 and comment repair 35330 succeeded. Collector idle, no unfinished
tasks or recovery; stored receipts contain zero protocol-invalid/invalid-event/
recovery-required codes. No run was triggered by this check. This verifies
operational continuity, not the un-deployed relative-day correction, and does
not assert every routine attempt succeeded.
