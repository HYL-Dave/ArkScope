# Subscription Candidates Review

Status: isolated candidate, not merged or deployed. Production remains
`a23147c5`; no provider call, login, token refresh, route/settings mutation or
production database write was made for this implementation batch.

## Changes

- `951050eb`: provider documentation links use each model's display name, even
  when two models share the same documentation URL. Destinations are unchanged.
- `00588fd3`: explicit Claude discovery reads SDK initialization metadata in a
  bounded, closed subprocess. Candidate metadata is not account entitlement.
  Haiku exact identity is separate from its API-only account-catalog gate;
  subscription candidates can use the existing explicit fixed-task test.
  Sol's account-catalog requirement, Fable subscription restriction, retirement,
  credential cache epochs and the existing research harness remain intact.
- `22e5e01e`: Research retains the selectable candidate's access-unverified
  label; the offline-guard fixture supplies its own isolated paths. Real SDK
  wire and desktop/mobile documentation-link tests close review gaps.
- `40bf1f2e`: SA structural backfill/incremental changes are design only, in
  [the proposal](../superpowers/specs/2026-10-11-sa-comment-incremental-design.md).
  There is no collector, schema, scheduler or capture behavior change here.

See [catalog and login evidence](../design/SUBSCRIPTION_MODEL_DISCOVERY_REVIEW_20261011.md)
for actual earlier probes, hybrid-login limitations and the proposed replacement
sequence. An official grant does not become Codex account authentication merely
because it is passed to a custom Responses provider.

## Verification

Tests run sequentially in the linked worktree, with the shared installed
environment. Backend/browser tests use `tests/offline_runner.py`; it blocks
formal databases, external networking, provider CLIs and the new catalog worker.
Only synthetic data and fake SDK clients/children are used.

- Initial focused backend: 440 passed across nine files.
- Expanded backend before the final wire/browser additions: 955 passed.
- Installed SDK plus candidate adapter: 28 passed. The executable local CLI
  handles version and initialize control frames; success, no response and
  stalled disconnect are tested. Closed child environment, one initialize/no
  prompt, descendant cleanup and survival of an unrelated process are asserted.
- Browser acceptance: four passed (English/Traditional Chinese, 1440/390px).
  Screenshots and bounding-box checks confirm model labels and no overflow.
  Initial failures were a missing explicit browser-cache path and a fixture
  missing the real `.settings-workspace` wrapper; no production CSS fix needed.
- Frontend before the Research suffix: 2,326 passed. The suffix's two new
  mounted locale tests first failed on the missing label; Research/i18n then
  passed 144/144 after updating the explicit resource inventory.
- TypeScript and production build passed before the final Research suffix;
  the final expanded regression/build results are recorded below.
- No full-repository backend or attended provider acceptance is claimed here.

Final expanded backend/browser regression: **962 passed in 46.54s**, including
the real SDK/fake CLI cases. The command selects `test_model_*`, model admission,
Claude adapter/runtime/probe, lifecycle Claude/model, credential, hygiene and
provider-documentation browser tests; it does not select the entire repository.

Final frontend regression: **2,328 passed**, 137 files, 142.06s, single worker.
Report: `candidates-frontend-final-reviewed.json` in the private artifact directory.
The final `npm run build` passed both TypeScript and Vite after adding the
fixture's missing `providers!` assertion (type-only, no runtime change). Vite
still reports its existing large-chunk warning; no bundling refactor is included.
Both repository hygiene modes (`--all-tracked`, `--history-ref HEAD`) exit 0.

Private test artifacts and screenshots:
`<maintenance-root>/sa-provider-design-20261011/`.

### Mutation Results

Each mutation is applied alone and restored before the next; all below are
valid executable mutations, not syntax-error failures.

| Mutation | Failing tests |
| --- | ---: |
| Restore API-style catalog requirement for Haiku subscription | 11 |
| Promote SDK candidate source to provider API | 4 |
| Remove Sol's account-catalog gate | 2 |
| Allow a non-initialize SDK control request | 1 |
| Mark SDK candidate cache as account-verified `ok` | 1 |
| Remove worker communication timeout | 1 |
| Accept an unresolved model alias | 1 |

The timeout mutant failed in 4.77s through the independent outer test deadline;
its sleeping fake child was cleaned up. It did not hang the runner. The final
source diff against the implementation commit was empty after restoration.

### Independent Review Follow-up

The internal reviewer found the missing Research label and a test relying on
wrapper environment variables. Both were fixed in the follow-up commit. It
also identified missing real-SDK/fake-CLI cleanup coverage, now added. This
review does not substitute for the requested Opus review. Its follow-up review
of `00588fd3..22e5e01e` found no remaining issues.

### Opus Approval And Two-test Follow-up

Opus approved `4f682ab4` subject to the two regression guards below. The
follow-up changes only tests and documentation; no runtime code is changed.

- An actual offline Python child emits a valid candidate catalog padded with
  JSON whitespace. Exactly 65,536 bytes are accepted; 65,537 bytes produce
  `protocol_resource_exhausted`. Child exit/cleanup is asserted. Removing the
  supervisor's size check makes the oversize case fail (`DID NOT RAISE`), while
  the boundary case still passes: **1 failed, 1 passed in 0.56s**.
- Every registered `exact_model_id` model must declare nonempty
  `account_catalog_auth_modes`; each declared mode must reject an undiscovered
  account. Removing Haiku's declaration makes this test fail on that model:
  **1 failed in 0.23s**. The test enumerates the registry, so future entries are
  covered without maintaining a second model list.

Each mutation was restored immediately. The final runtime diff is empty.
The same expanded backend/browser selection above, run serially through
`tests/offline_runner.py`, passed **965/965 in 47.01s** after restoration.
The added tests account for three cases. No real catalog, login, refresh or
inference request was made. Frontend source is unchanged and the frontend
suite was not repeated for this test/documentation-only increment.

Verification directories share the private artifact root above, with names
`verification-opus-followup`, `verification-opus-followup-size-mutant`,
`verification-opus-followup-registry-mutant` and
`verification-opus-followup-restored`.

## Review Boundaries

Review worker cleanup, initialize-only transport, bounded projection, typed
errors, candidate cache state, account isolation and the three consumers of
Haiku admission (picker, save, explicit task test). No task is automatically
tested, no credential is activated, and no fallback is added.

The new adapter still needs an operator-approved live refresh after deployment.
The earlier initialize-only probe validates the SDK response shape, not this
new production adapter end to end. Official ChatGPT inference and harness
admission remain separate work. Opus approval is required before merge; deployment
and any live calls need their existing separate approvals.
