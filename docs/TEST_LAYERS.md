# Pytest Layers

Default runs retain product, data-safety, security, business-rule and incident
regressions. Extended cases are still collected with every parametrization,
marked `extended`, and explicitly skipped with a category reason. Use `-rs` to
show the reasons. Selecting an extended file or node directly does not opt in.

Run default plus all extended offline tests from the repository root:

```bash
python -m pytest -q -rs tests --run-extended
```

`--run-extended` suppresses only the layering skip. Existing skips, prerequisite
checks, live authorization and `ARKSCOPE_BROWSER_ACCEPTANCE` consent remain in
force. It does not set environment flags, authorize model calls, run standalone
`tests/live/` canaries, or grant access to operator state. It is not a network
sandbox. The isolated offline-runner procedure in `README.md` accepts the same
option; that existing runner enables installed-browser acceptance and therefore
requires its separate browser approval and private-state prerequisites.

All extended tests are mandatory before merging to `master` or editing a related
area. A focused run is useful during iteration, not a replacement for the full
extended gate. Unsatisfied consent/prerequisite skips are outstanding evidence,
not completed verification. Parent-coordinated serial runs supply final
collection, count and timing evidence; no speedup or pass count is assumed here.

## Maintained Manifest

`tests/pytest_policy.py` is the authority: exact paths relative to `tests/`, and
exact function names for mixed modules. It never scans test text, imports or
names for keywords at runtime. Unlisted files/functions stay default. A deliberate
`@pytest.mark.extended(reason="...")` is also supported. `-m extended` selects the
layer but does not enable it without `--run-extended`.

| Category | Deferred Scope | Default Coverage Retained |
| --- | --- | --- |
| Trial | Single-purpose `tools/dev` harness, draft, seed, ledger, probe and trial-matrix suites; listed trial functions in mixed files | Product boundaries, admission, canonical validation and incident regressions |
| Browser | Dedicated real-browser suites and named browser cases in mixed modules | Node/fake-browser, native/store, parser, navigation and capture safety cases |
| Scale | Full 100-article/600-call batch; repeated 200-transition/100-command writes; thousand-fragment image archive; twelve concurrent journals | Small audit reconstruction, capacity refusal, stale-owner rejection, small stream and off-loop I/O checks |
| Workflow | The normal-channel scenario matrix and Claude prepared-only matrix | Claude default denial, correction/sync/restore, human history, acquisition authority and image-publication containment |

## Mixed-File Boundaries

- `unbounded_text`: only `test_new_versions_and_prompt_request_bounds_remove_old_limits`
  is extended; all lossless-text, schema compatibility, byte and strict-type guards stay default.
- `semantics`: only the fixed trial-probe version check moves; prompt, schema,
  generation/cache identity and real builder contracts stay default.
- `compact`: only prototype round-trip combinations and grouping move; malformed
  answers, article-scoped citations, nonstock fields, size, role and decision limits stay default.
- `article_link_conversion`: only the two development CLI cases move; read-only
  transactions, source preservation and representation authority stay default.
- `anthropic_delivery`: only the trial ledger/matrix case moves; real loopback
  HTTP delivery, rejection, decoding, strict schema and cache guards stay default.
- `completion_models`, `channel_continuation`, `stream_persistence` and
  `diagnostic_review`: only listed trial integration cases move. Product model
  admission, continuation, output bounds, privacy and failure diagnostics stay default.
- `trial_entry`: default dispatch denial, normal resolver selection and consumed
  permission rejection stay default. The entire `trial_boundary` suite stays default.
- `workflow`: only two named matrices move. New containment regressions stay
  default, as do all executor/image tests; those modules have no manifest entries.

Keep new product checks out of whole-file trial/browser suites, or convert that
entry to explicit functions when a module becomes mixed. Review classifications
with the owning code. Selector existence and full collection membership are
delivery-audit concerns, not duplicated manifest tables in permanent tests. The
parent compares actual full collection before accepting the layering change.
Permanent tests retain representative mixed-file boundaries and exercise
skip/re-enable, marker selection, fixture suppression and unchanged consent in
tiny synthetic pytest processes, without real browsers or models. Layering
removes no product tests or parameter sets.
