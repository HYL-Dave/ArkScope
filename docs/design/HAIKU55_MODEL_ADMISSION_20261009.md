# Haiku 5.5 and Budget-Model Retirement

Status: independent model batch atop package candidate `a69d35ac`,
operator-approved scope; not deployed. No stored route, credential, history or
production setting is changed. Review the model-only increment from `a69d35ac`;
the package admission is a separate prerequisite, not a production merge.

## Scope

- Add exact `claude-haiku-5-5` capability metadata and a current picker entry.
  No invented dated aliases; account discovery remains separate from model facts.
- Retire GPT-5.4 mini and Haiku 4.5 from new execution and selection, including
  their recognized historical snapshots. Keep registry facts and stored history.
  Existing stale routes fail explicitly rather than silently switching models.
- Move the legacy ChatGPT login probe to the already admitted `gpt-6-luna`.
  Do not change any task's default model or effort, or the harness architecture.

## Reviewed Contract

The [Haiku 5.5 overview](https://platform.claude.com/docs/en/models/haiku-5-5/overview)
documents a 1M context and 128K output limit. The
[migration guide](https://platform.claude.com/docs/en/models/haiku-5-5/migration-guide)
uses a fixed ID without a dated alias, adaptive thinking on by default, medium
default effort, and permits named/any forced tool choice. Manual thinking budgets
are invalid. Thinking history must remain append-only; client-side history
rewriting is not admitted. Server compaction is a separate capability.
The [compaction-threshold reference](https://platform.claude.com/docs/en/build-with-claude/compaction/compaction-threshold)
lists Haiku 5.5 as compatible. This catalog enables the existing server-side
path only; it does not introduce another context-management implementation.

The [effort reference](https://platform.claude.com/docs/en/build-with-claude/effort)
allows low, medium, high, xhigh and max. Explicit thinking-off uses `disabled`
only at low/medium/high; xhigh/max require adaptive thinking. Sonnet 5.5's
different `between_tools` contract remains unchanged.

Price is $0.10/$0.50 per MTok input/output up to 100K input, $0.50/$2.50 above
100K, as reviewed on 2026-10-09. This catalog does not calculate provider bills.

## Verification

Tests precede implementation: exact facts/identity, valid routes and efforts,
thinking-off restrictions, forced tools, history preservation, retirement across
dated identities, unchanged stale DB routes, and the actual login-probe model.
Live authorization evidence comes from the separate SDK admission batch; do not
mark an auth channel verified before its receipt passes. No live model calls are
added by this catalog batch.

## Results and Review Boundaries

- New regression RED: 32 failed / 17 passed before product changes. GREEN,
  including settings/picker checks and affected runtime coverage: 1,082 passed.
- Seven in-memory mutations caught: re-enable mini (8 failures), re-enable old
  Haiku (8), restore manual thinking (9), allow client compaction (2), admit
  invented dated IDs (1), drop the thinking/effort guard (4), restore the old
  probe model (1). Each was bounded by a 30-second outer deadline; none hung.
- Existing generic stream/tool/error fixtures using mini were updated to Luna;
  the no-effort fixture now uses still-admitted Sonnet 4.5. The old custom fixed-
  output fixture uses nano instead. Assertions are preserved. Registry facts,
  old discovery payloads, stored-history fixtures and explicit retirement tests
  keep historical IDs. No historical data is rewritten.
- Exact-model discovery is still required for Haiku 5.5: a registry fact is not
  a claim that every credential has access. Both API and subscription channels
  have bounded live receipts in the SDK admission report, not new calls here.
  The API receipt proves one streamed function call, not every effort setting or
  every application workflow. Model-specific parameter behavior also has offline
  regression coverage; no claim of a live high/max-effort sweep.
- Client history compaction stays blocked for this model. Named forced tools
  remain supported; Sonnet 5.5's different forced-tool/thinking rules are unchanged.
- No task default, automatic route replacement, harness removal or API fallback.
  The new legacy login probe constant has a fake-transport wire test; it was not
  separately invoked live. The authorized Luna live call tested the API channel.
- Complete sequential offline regression: 537 files in three segments,
  **15,694 passed, 11 skipped, three failures, no setup errors**, in 3,073.35s.
  Before-SA: 7,489 passed / 11 skipped / two failures; SA: 3,157 passed / one
  failure; final segment: 5,048 passed. These are the original results, not a
  pass count synthesized from selective retries.
- Two failures are the offline runner deliberately blocking installed Codex
  initialize/schema subprocesses. Both tests passed the separately authorized
  real-CLI gate in prerequisite `a69d35ac`; this model increment changes neither
  that runtime nor those tests. No extra live call is needed or made here.
- The remaining failure is the previously reported Chromium
  `Page.captureScreenshot: Unable to capture screenshot` in
  `test_parser_pause_popup_and_resume_fit[390]`. Three predeclared sequential
  reruns of that entire six-test file yielded 6/6, 5/6 and 4/6 passed. The third
  also reproduced the same screenshot error at 320px. This is not fixed and is
  not an all-green full-suite result. The test, its popup fixtures and extension
  files are unchanged from `acd2e502`; the failing local-file popup path does not
  read the model registry. Keep its separate test-stability follow-up.
- An accidentally overlapping start during the last mutations was stopped and
  discarded, then restarted after mutations exited. Only the clean sequential
  full run and subsequent sequential rechecks above count for this report.
- Repository hygiene `--all-tracked` / `--history-ref HEAD`, and `git diff
  --check`, each exited 0 before submission.

Private artifacts are outside the repository in the model maintenance directory:
`full-verification/{before-sa,sa,after-sa}/results.xml`,
`full-verification/summary.json`, `sa-recheck-{1,2,3}/results.xml`,
`affected-green/results.xml` and `mutations/summary.json`.

No frontend source changes. Settings consumes the existing model catalog wire;
its current/retired membership and eligibility are tested through the backend
view and route contracts. The frontend has no hardcoded copy of these model IDs.
Author self-review found no additional product blocker; the screenshot issue
remains explicit. Opus review precedes any deployment. The parallel official
sign-in branch is not part of this tested tree; it received a test-only Luna
fixture update, and combined-branch verification is required before cutover.
