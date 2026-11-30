# Official ChatGPT Sign-In Migration

Status: direction approved by Opus, 2026-10-09; operator explicitly authorized
implementation now, independently of SA acceptance. This revision incorporates
the review conditions and current official limitations. Not deployed. No token
exchange or inference was performed for this investigation.

## Current Boundary

`src/auth_drivers/chatgpt_oauth_login.py` uses the Codex public client registration
and legacy authorization/token endpoints. `chatgpt_oauth_driver.py` uses the
ChatGPT backend endpoint and Codex-based discovery. This is not the new direct
third-party Sign in with ChatGPT integration. Merely changing the app name or
adding a usage link would not migrate its credentials or authorization.

The maintenance batch only adds the official Manage usage destination next to
ChatGPT account usage, without requesting authentication or spending quota.
This follows the [official UI guidance](https://developers.openai.com/siwc/ui-ux-guidelines).

## Proposed Small Migration

1. Keep the existing credential owner, token store, callback listener, account
   picker and task routes. Add a versioned registration record tied to each local
   credential, plus a stable installation host ID. Do not key registrations by email.
2. New sign-in uses the dynamic client entrypoint and actual app name ArkScope.
   Save the returned issued client ID only after callback state and ID-token
   verification. Keep PKCE, fresh nonce and short-lived pending state. Verify
   signature/JWKS, issuer, issued-client audience, expiry and nonce; reject account
   mismatch on reauthorization. Granted plan-use scope is checked separately from
   verified identity. Identity-only sign-in cannot run inference. See
   [registration requirements](https://developers.openai.com/siwc/token-sharing-open-source/sign-in).
3. Reuse the issued client ID and host ID for the same registration. Refresh under
   the existing credential lock, extended across processes if multiple callers can
   rotate the same token. Save a rotated token atomically. Never expose tokens in
   frontend state, logs or diagnostics. Do not silently replace a selected account.
   See [account/session requirements](https://developers.openai.com/siwc/token-sharing-open-source/profiles-and-sessions).
4. Official grants use public `api.openai.com/v1/responses`, not the legacy
   ChatGPT backend. Discover the selected account's models via the public model
   endpoint and its OAuth-specific response shape. Adapt the existing Responses
   transport for streaming and `store: false`; do not let a bundled Codex model
   list imply account entitlement. See
   [models and inference](https://developers.openai.com/siwc/token-sharing-open-source/models-and-inference).

## Migration Priorities and Harness Boundary

The operator's October 9 clarification separates authorization from execution.
Codex and Claude harness reuse is an intentional product decision, not a leftover
login dependency. This batch does not remove or replace either harness.

Prioritize verified identity and account-specific model discovery. Official
documentation establishes their new contracts; attended acceptance must still
confirm the actual account and model behavior before production cutover. Account
identity, model visibility, task capability and remaining quota are separate facts.
Do not mark one verified because another succeeded.

Usage replacement needs its own evidence: distinguish this app's measured token
usage, account-wide allowance and app-specific usage limits. The documented Manage
usage destination is available, but an equivalent public contract for all existing
Codex usage fields has not been established. Preserve the existing observations
for their original registrations; do not relabel them for a new grant or remove
the working observer solely because official sign-in is available.

The ChatGPT lifecycle Web adapter currently supplies an ArkScope-selected grant
to an isolated Codex app-server. It is not a separate operator Codex login. Do not
replace a credential used by that route until its new authorization is tested,
or the operator explicitly rebinds the route. The existing Anthropic/Claude
adapter and its authorization are unchanged. New official credentials must not
silently enter either legacy harness authentication path.

Future harness replacement is a separate, optional evaluation. Compare the same
bounded ArkScope task with the current harness and an app-owned tool loop:
result/evidence quality, tool restrictions, cancellation and terminal status,
deadlines, accounting, context handling, latency and maintenance cost. Verify each
provider/auth combination with offline faults and an explicitly approved live
probe. Reuse only the mechanisms the app needs; do not build a general harness
just to remove a package. Remove a dependency only after all remaining consumers
are replaced and accepted or explicitly retired.

## Session and Transport Contract

- Sign-out stops new requests for the selected registration. Discover the
  `revocation_endpoint` from OpenAI's HTTPS OIDC configuration, then POST form
  fields `token=<refresh token>`, `token_type_hint=refresh_token`, and that
  registration's issued `client_id`. Empty HTTP 200 means success. Network/5xx
  failures get one bounded retry; terminal failure still clears access, refresh
  and ID tokens locally, reporting that remote revocation was not confirmed.
  Retain account/client mapping and host ID for later sign-in. Do not sign out
  other registrations. See the account/session requirements linked above.
- Every official inference request uses `stream: true` and `store: false`.
  `call_llm`, structured-output callers, probes and streaming consumers must
  consume through `response.completed`. Text deltas or completed tool arguments
  alone are not success. `response.incomplete`, `response.failed`, explicit
  errors, cancellation and end-of-stream without completion cannot return a
  successful result or execute an uncommitted tool call.
- Preserve structured errors received before or during streaming. Map
  `subscription_sharing_usage_limit_exceeded` to the existing usage-limit state
  and Manage usage action; do not invent a reset time or claim the whole plan
  is exhausted. **Correction to review feedback:**
  `subscription_sharing_usage_unavailable` means usage could not be checked,
  not exhaustion. It is a temporary unavailable state with bounded backoff and
  intact credentials. Neither condition changes billing, account, route or model.
  Distinguish ineligible, unauthorized and unsupported-capability errors too.
  See [official recovery semantics](https://developers.openai.com/siwc/token-sharing-open-source/errors-and-recovery).
- Honor the [preview restrictions](https://developers.openai.com/siwc/token-sharing-open-source/preview-limitations):
  array input, instructions/developer messages, client-retained history, no
  `previous_response_id`, no unsupported sampling/output-limit parameters.
  Function/custom tools must use namespaces or `additional_tools`, not the
  existing flat legacy list. Hosted MCP, file search, Code Interpreter, image
  generation and Responses `tool_search` are not enabled by this migration.

## Feature and Reader Inventory

The following are migration targets, not a claim of live grant compatibility.
Offline tests establish our adapter contract; only the attended account/model
test establishes actual availability for that registration.

| ArkScope path | New authorization requirement | Acceptance |
| --- | --- | --- |
| Query, research and profile calibration via `OpenAIChatGPTOAuthDriver` | Streamed text plus namespaced local read-only function tools | Fake server: text, multi-turn tools, interrupted arguments, final completion; attended text/tool round trip |
| Card synthesis and model task canary via `subscription_structured_output` | Schema-shaped output over the supported function-call representation | Fake schema validation and failure paths; attended schema-shaped result before marking available |
| Reasoning controls in the driver and structured adapter | Selected model supports requested effort | Preserve explicit setting; verify with fake and attended request, surface rejection without silently lowering effort |
| Settings model picker and connection checks | Account-specific `/v1/models`, official endpoint and selected registration | No cached Codex catalog as entitlement; no legacy max-output-token probe on a new grant |
| API-key callers through `live_resolver` / `runtime_binding` | Existing explicit API-key selection | Unchanged; never become an automatic fallback |
| ChatGPT lifecycle Web through Codex app-server | Existing ArkScope-selected grant supplied to the isolated harness | Preserve this route; new-grant compatibility requires separate tests, not an assumed token substitution |
| Claude lifecycle Web through its provider harness | Existing selected Anthropic subscription authorization | Unchanged; no credential, harness or provider substitution |

Generic JSON-schema response formats are not assumed supported merely because
the public API supports them. Preserve ArkScope's existing function-shaped
structured-output path, adapt its tool envelope, and test its returned schema.
If direct `text.format` is needed, test it separately before advertising it.

## Settings and Usage

- Show the selected ChatGPT account and a distinct stable registration label.
  Same-email registrations remain separate. Return only a deliberate display
  projection; never expose ID/access/refresh tokens or raw registration metadata.
- For **new official grants**, provide the official Manage usage link and mark
  unavailable quota fields as unverified, not zero. Add numeric allowance only
  after its source and meaning are verified for that grant. Do not display a
  stale legacy snapshot as the new registration's remaining allowance. Local
  per-request token usage remains accounting, not remaining subscription quota.
- Old registrations retain their existing status until explicitly migrated.
  Keep Codex-observed usage identified by its source, observation time and bound
  registration. Sharing an email address does not establish quota equivalence.

## Existing Accounts and Routes

- No conversion of old tokens into a new registration and no borrowing another
  application's issued client ID. The user explicitly signs in again.
- Stage the new registration separately. Replace credentials only after verified
  identity and consent, while preserving the chosen local credential ID where safe.
- Existing API-key credentials, other providers, selected models and task routes
  remain unchanged. A model unavailable to the new grant needs explicit selection,
  not silent fallback to another account or paid API path.
- A declined plan grant or failed callback must leave the working credential intact.
- Any owner/schema change requires a reviewed migration with a disposable database
  copy first, and explicit deployment approval before touching the formal store.
- Review legacy retirement after all dependent routes pass compatibility
  acceptance or are explicitly retired. Do not set a removal date before the
  operator's intentionally retained harness and usage paths have replacements.

## Acceptance and Deployment

Use offline fake authorization, token, JWKS and Responses servers. Cover new and
returning registration, callback client substitution, nonce/state/replay failures,
same email across registrations, wrong identity, missing plan scope, rotated-token
refresh races, revocation, model visibility and truncated streams. Verify unchanged
API-key routes and absence of secrets from browser payloads/logs. Add sign-out
200/already-invalid/5xx/network outcomes, same-email registrations, temporary
usage-check failure versus quota exhaustion, and late streamed failures after
text or tool arguments. Use `tests/offline_runner.py`, temporary token stores
and a disk-backed verification directory; never load operator credentials.

Then request one attended real sign-in. Verify ArkScope is the consenting app and
the usage settings page can manage its access. An actual inference test needs
separate approval. Include `web_search` in that acceptance alongside local tools,
structured output and reasoning effort: the new public endpoint is not the legacy
ChatGPT backend, and their capabilities cannot be assumed identical. Separately
probe `account/rateLimits/read` and `account/usage/read` through an isolated Codex
app-server configured for the new grant; do not change the production harness
adapter to perform this experiment. If calls succeed, verify whether each number
describes account-wide or ArkScope-specific usage before exposing it. Until then,
new grants show only Manage usage, not guessed numeric allowance.

Rebuild frontend and restart backend together at an agreed time;
do not reload the SA extension or change Gateway. Rollback must preserve new
registration metadata rather than overwrite the entire profile database.

Estimated scope: medium, spanning auth driver, token ownership, model discovery
and transport tests. This is intentionally separate from the low-risk Settings
rendering/read-query fixes.
