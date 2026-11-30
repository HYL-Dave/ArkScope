# SA Comment Time 1b Release Preparation

Review base: `5d2866db`, approved by Opus. This increment prepares maintenance;
it does not merge, deploy, migrate, delete, convert or activate settings.
Formal master remains `80844773`. No production DB/API access or Gateway work
was needed for this increment. Signal automation remains a separate decision.

## Page Budget

- The real OpenAI/Anthropic tool-envelope test now covers all five acquisition
  outcomes: allowed, archived, age-excluded, unknown age and future age. It
  exercises both body defaults/explicit 3,500 and reference/structure evidence.
- RED reproduced the reported 8,021-character age-excluded envelope. Twenty
  default cases failed the new 256-character minimum headroom assertion;
  60 other cases passed.
- Shared default body allocation is **2,000**, down from 2,400. No metadata,
  reason strings, comments or retained body content were removed. Explicit
  larger pages and full-body reassembly still work; oversized responses keep
  their typed smaller-page retry rather than truncation. Synthetic publication
  dates use Eastern calendar days to avoid a false future-age test case during
  UTC/Eastern date disagreement.
- All 80 envelope cases pass. The 40 default cases max at **7,621 / 8,000**,
  leaving **379 characters**. This is headroom for the tested large fixture,
  not a universal bound on arbitrary unbounded titles/metadata; the existing
  output-size guard still applies.
- Mutation: restoring 2,400 caused **40 failures / 40 passes**, no setup errors.
  Twenty failed directly on the headroom assertion, twenty on the expected
  2,000-character page content/offset contract. Restored source SHA-256:
  `64e797fa3e913cce7faf7afdb7cbc29abbd3658b7a4669b050ceabf48ec21ba9`.

## Verification

Serial `tests/offline_runner.py`, private work directories and existing lock;
formal-data/network protection remained enabled. Initial related run: 283
passed. After mutation restoration and the Eastern-date fixture adjustment:
**804 passed, zero failures/skips, 65.88 seconds**, including related readers,
retention, policy/backlog, both tool channels, evidence packet and both hygiene
suites. These selections overlap and are not added together. JUnit used
`junit_family=xunit1` so recorded envelope sizes emit no xunit2 warnings.

No whole-backend or frontend rerun: Opus's broader approved results remain
separate, and this runtime diff only changes the shared article body default.
The maintenance commands are **not executed**; their Python (including embedded
step bodies), shell and JavaScript syntax was checked, not production behavior.
Runbook review corrections: migration verification reopens a read-only tuple
connection for the existing hash helper; logical article FTS postings are
compared instead of mutable shadow-table layout; first-fetched rows with no
observation timestamp have their own denominator. Unmeasurable existing-row
re-observation coverage stays pending. No production operation was used to
validate these instructions; local in-memory SQLite confirmed vocabulary syntax.
Independent static review found no blockers in the corrected increment/runbook;
it did not execute maintenance or replace Opus's release review.

Private artifacts:
`<maintenance-root>/sa-comment-time-1b-implementation-20261013/`:
`review3-budget-red-20261014.xml`, `review3-budget-green-20261014.xml`,
`review3-mutations-20261014/results.json`, `review3-final-v2-20261014.xml`.

## Maintenance Handoff

[The runbook](SA_COMMENT_TIME_1B_DEPLOYMENT.md) contains the ordered drain,
fresh previews, verified cold backups, owner migration/apply, invariant checks,
fast-forward/build, reload/restart and natural-acceptance commands. Each stage
has expected output and a stop/recovery rule. It explicitly requires the
operator's fresh manifest/count approval, deletion/conversion approval and
60-day activation approval. Existing intervals/budgets/windows are not changed.

Estimate **10-20 minutes downtime**, reserve 30, excluding waiting for idle and
natural evidence. Keep the deletion archive beyond routine backup rotation;
no automatic restore, selective-restore tool or premature cleanup. New time
evidence must pass first-natural-scan checks before trusting window readers;
relative/absolute and retained-estimate pairs remain explicit later gates.

Opus reviews this small increment together with the runbook. The maintenance
window and all production operations still need explicit user authorization.
