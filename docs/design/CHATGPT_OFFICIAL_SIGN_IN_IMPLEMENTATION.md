# Official ChatGPT Sign-In Implementation Plan

> For agentic workers: use superpowers:executing-plans. Implement inline, with
> offline regression tests and a whole-branch review before merge.

**Goal:** Give ArkScope its own official ChatGPT registration without changing
task routes, borrowing Codex credentials, or silently billing an API key.

**Architecture:** Keep the current credential/token owners and event vocabulary.
New registrations use a small official OAuth client and manager; existing legacy
records remain explicitly identified until the operator replaces them. Versioned
token metadata selects the correct Responses transport, never a guessed fallback.

**Tech Stack:** Python, PyJWT with cryptography, existing HTTPX/OpenAI SDK,
FastAPI, React/TypeScript. No new database tables.

**Spec:** `docs/design/CHATGPT_OFFICIAL_SIGN_IN_MIGRATION.md`.

## Global Constraints

- No push, production database writes, live login/inference, restart or deployment
  from this implementation branch. The separately approved Settings cutover is
  independent.
- Test using `tests/offline_runner.py`; no operator `.env`, real token store or
  provider calls. Keep test artifacts on disk, not `/dev/shm`.
- Official grants use `stream: true`, `store: false`, the public Responses URL,
  and only declare success on `response.completed`.
- Stable registration labels; never use email as a unique account key.
- Temporary usage-check failure is not quota exhaustion. No paid fallback.
- Existing Codex/Claude harness routes, SA, Gateway and task routes are unchanged.
  Do not substitute new official grants into their legacy authentication paths
  or remove either harness as part of this login migration.
- Prioritize identity and account-specific models; verify quota semantics
  separately. Preserve working legacy observations for their original grants.
  A harness-dependent credential cannot be replaced without that route's
  compatibility acceptance or an explicit operator route change.

## Review Focus

1. A substituted client ID, state, issuer, signing key, audience or nonce must
   fail before replacing a working credential (Task 1).
2. Same-email/different-registration accounts and sign-out racing refresh must
   not overwrite each other or resurrect tokens (Tasks 1 and 2).
3. Text/tool deltas followed by failure or a disconnected stream must not
   produce a successful synchronous result or invoke a tool (Task 3).
4. Account/model discovery must not borrow a legacy or different account's
   entitlement, and unsupported capabilities must not be silently removed
   (Tasks 3 and 4).
5. Lost remote revocation confirmation must still clear local tokens and show
   an honest warning; no secret should appear in results or error chains
   (Tasks 2 and 4).

## Task 1: Registration Protocol and Identity

Files: new `src/auth_drivers/chatgpt_registration.py`,
`tests/test_chatgpt_registration.py`; `requirements.txt`.

Interfaces:
- `is_official_record(record) -> bool`: versioned metadata discriminator.
- `load_host_id(path: Path) -> str`: private atomic host-ID creation, no tokens.
- `OfficialOAuthClient`: `authorize_url`, `exchange`, `validate_identity`,
  `refresh`, `revoke`, with injected HTTP client for offline tests.
- Metadata: `protocol="siwc_v1"`, `client_id`, `host_id`, validated `issuer`,
  `subject`, display `email`, granted `scopes`, retained `id_token`.

- [x] Write tests for initial/returning authorization, exact loopback/resource,
  valid signed ID token and each identity rejection, separate same-email clients.
- [x] Observe RED for missing official protocol; implement bounded HTTPS
  requests, JWKS signature validation and identity-bound token records.
- [x] Verify token-free failure messages, host-file permissions and atomic reuse;
  run the focused suite and commit.

## Task 2: Login, Refresh and Logout Ownership

Files: new `src/auth_drivers/chatgpt_sign_in.py`,
`tests/test_chatgpt_sign_in.py`; existing callback/login/manager/token-owner
modules, API dependencies and config routes.

Interfaces:
- `OfficialOAuthLoginManager` retains the current `begin/status/cancel_login`
  API. Completion also carries callback `client_id`, not just code/state.
- `refresh_official_locked(...) -> StoredTokenRecord` runs under the existing
  cross-process credential lock; validates registration before network I/O.
- `sign_out_official(...) -> dict`: bounded remote revoke, local token clear,
  retained registration metadata; result contains only confirmed/unconfirmed.

- [x] Add failing real loopback/fake-OIDC tests: state and callback envelope,
  one-use completion, cancellation, denied scope, reauthorization mismatch,
  rollback after store failure and concurrent refresh/sign-out.
- [x] Bind listener before URL construction; preserve the exact 127.0.0.1 URI.
  Reuse the established manager's terminal-state and cache-invalidation rules.
- [x] Keep old token records usable on their legacy route during explicit
  migration. Do not convert them or import Codex's login. New registrations
  default inactive; returning official accounts retain client/identity mapping.
- [x] Test revocation 200/invalid/network/5xx, bounded retry and local cleanup;
  test refresh rotation, invalid-grant cleanup and transient error preservation.
- [x] Run login/callback/manager/token/routes regressions and commit.

## Task 3: Official Inference and Capabilities

Files: new `src/auth_drivers/chatgpt_official_transport.py`,
`tests/test_chatgpt_official_transport.py`; existing ChatGPT driver, structured
adapter and probe modules.

Interfaces:
- `official_tools(tools) -> list[dict]`: namespaced local functions.
- `official_error(raw) -> str | None`: exact structured code, no billing fallback.
- `official_models(record) -> list[DiscoveredModel]`: selected account's live
  visible catalog in provider order; no bundled Codex catalog.

- [x] Write fake Responses tests for completed text, tools with namespace,
  schema-shaped result, effort propagation, incomplete and mid-stream errors.
- [x] Verify the official model catalog belongs to the selected registration;
  account switches cannot reuse another account's or the bundled Codex catalog.
  Catalog visibility alone does not mark a task capability as live-verified.
- [x] Watch RED, then reuse existing stream/tool loop with version-selected
  destination and official tool envelope; preserve local read-only tool policy.
- [x] Ensure blocking result collectors require final success and error codes
  survive into callers. Preserve complete tool history without server response IDs.
- [x] Test before/during-stream usage-limit versus unavailable errors; verify
  API-key routes and legacy credentials remain unchanged. Commit.

## Task 4: Settings and Acceptance

Files: `src/model_credentials.py`, relevant account-usage owner/routes,
`apps/arkscope-web/src/settings/ProviderSection.tsx`, `api.ts`, both settings
locales, frontend/provider tests and offline browser tests.

- [x] Add failing tests for active official account/registration label,
  sign-out warning, identity-only grant, Manage usage without legacy percentages,
  and unchanged Codex/API-key views.
- [x] Keep quota source/registration boundaries explicit: unknown is not zero,
  local request tokens are not remaining allowance, and same-email registrations
  cannot share legacy usage snapshots. Preserve the legacy observer; additional
  official numeric quota fields require a verified contract and live acceptance.
- [x] Add deliberate token-free account projection and official-session controls;
  retain legacy controls only for existing legacy registrations.
- [x] Verify provider/catalog, routes, streaming consumers, complete frontend
  tests/typecheck, real browser layouts, repo hygiene and offline backend suite
  sequentially. Document failures rather than dismissing them.
- [x] Commit and hand the whole candidate to Opus. Attended live login followed
  by separately approved text/tool/schema/effort/Web-search probes is an external acceptance
  gate, not something an offline fake can prove. Do not deploy this branch.
- [x] Prepare an attended, isolated new-grant Codex usage probe; successful RPC
  responses still require account-versus-app scope verification. Do not enable
  this experiment in the production account observer or harness adapter.

## Execution Record

- Context: operator explicitly chose immediate isolated implementation on
  2026-10-09, overriding the earlier suggestion to wait for SA acceptance.
- Ruling: use official documented `usage_unavailable` temporary semantics,
  not the review's proposed exhausted state; misclassification would wrongly
  block a usable account.
- Ruling: continue the established native implementation plus Opus whole-batch
  review workflow; no extra per-task approval ceremony.
- Task 1: initial 20 tests failed before the registration module existed, then
  passed. Additional authorized-party, malformed token-type and revocation-status
  guards failed in 8 cases before correction. Final offline regression: 31 new
  registration tests plus 217 existing login/manager/driver/structured-output
  tests passed. No production entrypoint imports the new client yet.
- Ruling: implement the `refresh` protocol method together with Task 2's
  credential lock and rotation tests, not independently of its persistence owner.
- October 9 clarification: retaining Codex and Claude harnesses is intentional.
  Official identity/model migration, quota observation and harness replacement
  have independent acceptance gates. A future app-specific replacement remains
  optional; this clarification changes documentation only, not runtime behavior.
- Task 3: real OpenAI SDK against fake HTTP/SSE, with no live provider requests.
  Final targeted regression: 457 passed, 134 Claude cases deselected. The shared
  environment has Claude SDK 0.2.165 whereas the unchanged harness requires
  0.2.163. The pre-Task-3 commit 42986d4f independently produces the same 12
  structured-output Claude failures (13 pass) in that environment. No dependency
  reinstall or compatibility-gate relaxation was made to conceal those failures.
- Task 3 mutation: accepting complete structured arguments without a completed
  stream fails its new test (1 failed, 1 passed in 2.53 seconds); restored.
  Added explicit public-endpoint schema/effort probe and opt-in Web-search probe,
  neither invoked with real credentials. Existing harness selection rejects a
  new official grant until separate route compatibility acceptance.
- Task 4: masked identity/registration projection, official sign-out, account
  permission controls and Manage usage without borrowed legacy percentages.
  File-token writes serialize different registrations, and local sign-out takes
  effect before waiting for bounded remote revocation. Public usage-unavailable
  and usage-limit errors survive the task canary without a paid fallback.
- Final review evidence is in `CHATGPT_OFFICIAL_SIGN_IN_ACCEPTANCE.md`: complete
  backend 15,564 passed / 178 failed / 11 skipped; 176 failures independently
  reproduce on clean production `acd2e502` under installed unreviewed Claude and
  Codex versions. Two new route-count assertions were corrected, with exact
  sign-out-route checks; final related regression 250 passed. Frontend 2,318
  passed, typecheck/build passed, desktop/mobile browser screenshots inspected.
  This is not a claim of a green full backend run or live provider acceptance.
- Ruling: no shared dependency downgrade or gate relaxation. Submit the entire
  isolated branch to Opus without merging, deploying or changing production data.
  The acceptance document prepares, but does not execute, the optional isolated
  new-grant Codex usage experiment and attended Web-search acceptance.
