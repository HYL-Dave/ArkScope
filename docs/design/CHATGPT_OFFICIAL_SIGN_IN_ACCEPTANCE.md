# Official ChatGPT Sign-In Acceptance

Current status (October 11): integrated/deployed with `a23147c5`; attended
inference and official-grant harness acceptance remain pending. The
[catalog and replacement review](SUBSCRIPTION_MODEL_DISCOVERY_REVIEW_20261011.md)
separates new model discovery, quota limitations and the retained legacy grant.
The selected official registration's live catalog returned seven visible models
on October 11. Codex initialized with that grant's custom public provider, but
both account allowance RPCs returned authentication-required; use Manage usage.
The offline evidence below describes the original candidate, not a claim that
deployment or a new successful registration verifies inference.

## Implemented Boundaries

- New registrations use ArkScope's dynamic registration, issued client and
  installation identity. Existing ChatGPT registrations renew on their original
  legacy route. Neither Codex nor Claude harness is removed.
- Identity verification rejects HMAC/public-key confusion, unsigned tokens,
  wrong key, audience, authorized party, subject, nonce and expired identity.
- Completion, refresh and sign-out retain the existing credential lifecycle
  lock. The plaintext fallback also serializes mutations to its shared JSON
  file, so two different registrations cannot lose each other's updates.
- Settings exposes only the verified ID-token email, stable local registration
  label, protocol, permission and login state. Email is display-only, not an ID
  or a claim about mailbox verification. No subject, issued-client/host identity,
  access/refresh/ID token or raw metadata reaches the renderer.
- Official model discovery uses only the selected account's public catalog.
  Empty/error results never fall back to bundled Codex models. Visibility is
  not a successful capability canary.
- Official text, local namespaced tools and schema output use public Responses,
  client-retained history and completed-stream validation. Incomplete streams
  cannot execute a tool or produce a successful blocking result.
- Official numeric allowance is deliberately not displayed. Manage usage is
  available for each registration; legacy cached percentages and the existing
  Codex observer are never reused for an official grant.
- Sign-out clears local tokens before bounded remote revocation so new dispatch
  is blocked while confirmation is pending. It retains the registration mapping. A
  signed-in official registration must be signed out before local deletion.

## Offline Evidence

Use `tests/offline_runner.py` with a private disk-backed verification directory.
Browser checks additionally use the existing Playwright browser installation,
not a real Firefox profile. Frontend dependencies are isolated in this worktree.

The request/response tests run the real OpenAI SDK against HTTPX fake HTTP/SSE.
They replace only the SDK's HTTP transport, not the production client factory.
They verify the public URL, selected token, model visibility, namespace, retained
reasoning history, explicit effort, final schema and terminal event. They cannot
prove service/account entitlement, Web-search support or numeric quota semantics.

The existing task capability and plan-tier admission rules remain in force.
Public catalog visibility is not converted into a Pro-plan observation; models
requiring that separate evidence remain blocked until its source is verified.
This is a deliberate compatibility limit, not a numeric allowance of zero.

## Whole-Branch Review Handoff

Base: production `acd2e502`. Candidate branch:
`feat/chatgpt-official-sign-in-20261009`. Review all four tasks together, not just
the last Settings commit. There is no deployment or live acceptance in this batch.

Sequential verification in the actual shared Python environment:

| Check | Result |
| --- | --- |
| Complete backend, offline runner and real browsers enabled | 15,564 passed, 178 failed, 11 skipped; 4,662.06 seconds |
| Replay all 178 failures against clean `acd2e502` | 176 failed, 2 passed; 31.80 seconds |
| Final auth, Settings/browser, token and route regression after updating the two route assertions | 250 passed; 32.95 seconds |
| Complete frontend | 137 files, 2,318 tests passed; 277.62 seconds |
| TypeScript typecheck and production frontend build | Both exit 0; existing large-chunk build advisory remains |
| Real Chromium layouts | English 1440px and Traditional Chinese 390px passed; screenshots inspected |
| Repository hygiene | `--all-tracked` and `--history-ref HEAD` both exit 0 |

The two candidate-only failures were stale global route counts (241 -> 242).
Both tests now also assert the exact POST sign-out route. Only those tests and
documentation changed after the complete backend run; the 250-test final run
includes them. The complete backend suite was not rerun after that adjustment.

All other 176 failing node IDs also fail on the unchanged production commit:
173 exercise the Claude SDK compatibility gate, three the Codex runtime gate.
No remaining candidate-only failure was identified. This is not a green full
backend result and not evidence that the unreviewed installed harness versions
are usable. Their admission rules were not weakened.

| Dependency | Shared environment | Repository pin |
| --- | --- | --- |
| claude-agent-sdk | 0.2.165 | 0.2.163 |
| openai-codex | 0.162.0 | 0.159.3 |
| openai | 3.26.1 | 3.22.1 |
| openai-agents | 0.23.1 | 0.22.3 |

PyJWT 2.15.1 and HTTPX 0.28.1 match the pins. No shared dependency was installed,
removed or downgraded. A separate pinned-environment run has not been performed;
review must retain that limitation rather than treating version drift as a pass.

Additional red/green and mutation evidence:

- Public-key-as-HMAC-secret HS256 and unsigned tokens are rejected before JWKS
  lookup; wrong `kid`, `kty`, `use` and signing algorithm are rejected. Allowing
  HS256 in the outer guard causes one failure (one passes) in 0.47 seconds.
  This checks the early guard; the independent RS256 decoder still rejects the
  forged token even in that mutant. Restored afterward.
- Removing completed-stream enforcement from structured output causes one
  failure (one passes) in 2.53 seconds. Restored afterward.
- Replacing the production client factory's public URL with the legacy URL
  causes two failures (28 deselected) in 1.59 seconds. The test uses the real SDK
  and injects only fake HTTP transport. Restored afterward.
- Concurrent file-token save/save and save/delete tests failed before the shared
  file lock was added. Sign-out-during-revocation and four public error-code
  regressions also failed before their fixes. All are in the final green run.

Artifacts are outside the repository under the maintenance directory:

- `verification/backend-full.xml`
- `verification-master/baseline-failures.xml`
- `verification-final/auth-and-routes.xml`
- `verification/frontend-results-final.json`
- `verification-final/pytest-temp/test_official_accounts_fit_and0/official-accounts-en-1440.png`
- `verification-final/pytest-temp/test_official_accounts_fit_and1/official-accounts-zh-Hant-390.png`

The backend comparison selects the exact failing node IDs from the complete
run, then invokes `tests/offline_runner.py` in a detached `acd2e502` worktree with
a separate private verification directory. Both runs deny formal DB access and
external networking. No real login, inference or provider CLI session is used.

## Opus Review Gaps: October 9 Increment

Test-only increment after `d8631a1d`; no runtime/UI changes:

- A real loopback relogin callback uses another syntactically valid app client,
  with a correctly signed token for that client and the **same subject**. The
  registration-client guard must reject it before exchange, preserving the
  active credential, plan permission and original tokens. The previous test's
  mismatched audience could mask removal of this guard.
- `official_tools` rejects web_search, file_search and code_interpreter even
  when mixed with an otherwise valid function; returns `unsupported_tool` and
  leaves the caller's input untouched.
- Four related files via offline runner: **110 passed** before and after
  mutation runs. Remove callback-client check: **1 failed in 0.38s**. Remove
  non-function check: **3 failed in 1.44s**. Mutations were process-local;
  production source was never rewritten for them.
- External artifacts: `review-gap.xml`, `review-gap-restored.xml`,
  `mutation-callback-client.xml`, `mutation-tool-kind.xml` in the private
  sign-in maintenance directory. No actual login/inference occurred.

Package admission for the intentionally upgraded shared environment is a
separate prerequisite. Do not deploy this branch ahead of that batch or claim
the old harness works against an unadmitted CLI. Merge/restart only in the
approved maintenance window; each batch retains separate acceptance.

The separate model-retirement candidate disables new mini execution. Its
integration needs this branch's generic structured-call fixture to use Luna;
historical/provider discovery payloads deliberately keep mini. This additional
test-only adjustment changes no production code, credential or route. Its
four-file offline rerun passed **110/110 in 9.88s**, after the model candidate's
full regression and screenshot rechecks had ended. The receipt is
`current-model-fixture-verification/results.xml` in the private sign-in
maintenance directory. Combined-branch verification is still required before
cutover; this test-only follow-up is not a package/model merge. Both repository
hygiene modes and `git diff --check` exited 0 for the follow-up.

## Remaining Attended Acceptance

1. Preserve the working legacy registration and routes. Use the existing official
   registration without making it active during testing. No cutover, extension
   reload or Gateway restart is required for these checks.
2. With the operator present, verify the intended account, distinct registration
   label and Manage usage destination. Reauthorization tests must verify that
   consent names ArkScope. Do not copy tokens or
   authorization URLs containing state into the report.
3. The selected registration's public model-list read passed. Verify that App
   account switches do not reuse another registration's model cache.
4. Obtain separate approval before inference. Choose a visible supported model;
   run bounded text, one local read-only function round trip, schema-shaped output
   and explicit reasoning effort. Record completion, requested model, elapsed
   time, error code and local token accounting. No paid fallback or task-route
   changes are allowed during these probes.
5. Explicitly include one public `web_search` probe. The opt-in helper is
   `run_official_probe(..., include_web_search=True)`; it requires completed
   Web-search evidence and a completed response. The regular Settings probe does
   not opt into Web search. A successful fake test is not live acceptance.
6. Normal refresh passed. Test reauthorization to the same issued registration
   and sign-out. Confirm that other registrations remain usable. If consent omits
   plan permission, Settings must show that state without enabling inference.

## Codex Usage Result

The authorized October 11 isolated run used the documented custom Responses
provider, new grant and a 20-second runtime deadline. Initialization succeeded;
`account/rateLimits/read` and `account/usage/read` each returned RPC `-32600`,
requiring Codex account authentication. The child stopped and temporary state
was removed. No thread, turn, legacy login or alternate credential was used.

Retain Manage usage only for official registrations. These failures do not mean
the official grant is invalid or its allowance is exhausted; the public model
catalog read succeeded with that grant. Any future numeric allowance source
must establish its scope: whole account, Codex, or ArkScope registration. No
production observer or harness change is part of this evidence batch.

## Rollback and Legacy Retirement

Do not roll an active official grant back into code that treats every ChatGPT
credential as legacy. First inspect the active credential and affected routes;
obtain operator approval to restore the previously working selection. Keep the
new registration mapping and any required revocation action explicit. Do not
overwrite the whole profile/token store from a backup.

Legacy retirement requires all users of that grant to pass acceptance, including
the intentionally retained Web-search harness, or an explicit route retirement.
No retirement date or automatic token conversion is introduced by this branch.

**Open decision before retiring legacy sign-in:** Does the operator require
verified numeric usage on the official ChatGPT card, or explicitly accept the
current unverified notice and Manage usage link? Until that choice is recorded,
do not retire legacy sign-in. If numbers are required, verify their source and
scope before removal; an unavailable allowance is not zero. The hidden usage
panel on an inactive legacy card does not answer this question and is not a
reason to change the active credential.
