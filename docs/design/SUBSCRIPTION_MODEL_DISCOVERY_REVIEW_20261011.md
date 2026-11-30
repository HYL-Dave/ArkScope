# Subscription Catalog Evidence And Login Replacement

Status: Claude candidate `0ad42ab3` approved by Opus; deployment awaits the
operator's maintenance window. SA capture and ChatGPT authentication behavior
are unchanged. The operator authorized one Claude
initialize-only probe and one official ChatGPT refresh plus catalog/allowance
reads. No inference, paid API calls or route changes were performed.

## Claude Actual Result

Admitted SDK 0.2.165 / bundled CLI 2.1.294, currently active Claude subscription.
The one probe took **2.496s**, with a 30s outer process deadline and cleanup of
only its own process group. It used a fresh config/cwd, the existing closed
child environment, no API key, no tools/MCP/settings sources and no prompt.
The transport rejected user messages and non-initialize control requests.
No production token or config was changed. Raw initialization/account data
was not retained; only the allowlisted catalog and bounded status were saved.

`ClaudeSDKClient.connect()` followed by `get_server_info()` returned:

| Alias | Resolved model ID | Effort | Adaptive thinking supported |
| --- | --- | --- | --- |
| default, sonnet | claude-sonnet-5-5 | low, medium, high, xhigh, max | Yes |
| fable | claude-fable-5-1 | low, medium, high, xhigh, max | Yes |
| opus | claude-opus-5-5 | low, medium, high, xhigh, max | Yes |
| haiku | claude-haiku-5-5 | low, medium, high, xhigh, max | Yes |

Five entries, four distinct resolved IDs. This is **SDK candidate metadata**,
not verified entitlement or evidence a particular inference task succeeds.
`supportsAdaptiveThinking` is capability, not proof that a current request
enabled it. No new Fable execution capability or route is admitted here.

The [Python reference](https://code.claude.com/docs/en/agent-sdk/python) exposes
initialization information via `get_server_info()`. The
[TypeScript reference](https://code.claude.com/docs/en/agent-sdk/typescript#modelinfo)
documents model metadata, effort and adaptive-thinking fields. The Python
return is not a guaranteed typed model API; parse defensively, retain unknown
as unknown and do not promote a seed/bundled catalog to an account canary.
`AnthropicClaudeCodeSdkDriver.discover_models()` now performs isolated,
initialize-only discovery on an explicit refresh. A failed/missing SDK catalog
does not silently become a successful seed result.

Private evidence:
`<maintenance-root>/sa-provider-design-20261011/claude_initialize_probe.py`
and `claude-initialize-result.json`. The started marker prevents accidental
repetition without fresh authorization. No credentials, account labels or
unfiltered initialization are included in this document.

## Claude Candidate Implementation

Haiku's defect was coupling exact model identity to an API-style account
catalog. Claude SDK metadata is a candidate list, so the picker, route save and
task canary need separate identity and entitlement policies. It is not evidence
of an SDK version failure or of the user lacking access.

Implemented and reviewed on the isolated candidate branch; not yet deployed:

- Separate exact-ID matching from per-model/per-auth discovery requirements.
  Keep Haiku's exact ID and retirement/SDK/task/effort protections; do not
  weaken the independently justified GPT-6.1 Sol discovery/plan gate.
  An explicit `account_catalog_auth_modes` requirement replaces
  deriving it from `exact_model_id`: Haiku remains exact-ID but does not require
  an API-style account catalog on the subscription path; Sol retains both gates.
  A returned alias must resolve to the admitted Haiku fixed ID, never relax
  dispatch to arbitrary dated aliases or newly discovered, unreviewed models.
- Add bounded initialize-only discovery on explicit user refresh, with an
  honest `sdk_candidate` source/status. Resolve returned aliases to fixed IDs
  for display; dispatch admitted exact IDs, not whatever an alias later means.
  Missing models/fields, timeout and auth failure remain distinct outcomes.
- Allow an explicit bounded task canary for admitted Haiku despite *candidate*
  discovery, while keeping account/version/auth/task constraints. It must not
  require already-proven model entitlement in order to test that entitlement.
  No automatic canary on Settings load, no API-key fallback or other account.
- The selected account/task must actually pass before labeling it verified.
  A route may expose a candidate with an unverified label; it must not silently
  activate or inherit another credential's success. Haiku should follow the
  existing reviewed Claude subscription policy, not fabricate a `provider_api`
  discovery record to unlock it. Supported fixed-task canaries remain explicit;
  the existing unsupported Claude research canary is not expanded in this batch.
- Keep candidate capability metadata separate from actual task-test outcomes.
  Existing results are not a durable entitlement store; any persistent success
  gate needs explicit credential/model/task/generation provenance and store-owner
  review, rather than borrowing discovery cache entries as proof.
- Add real-shaped seed/SDK-candidate tests through picker, save and canary;
  mutation-test alias relaxation, seed promoted to verified, another account's
  proof reused and GPT-6.1 Sol admission weakened.

### Runtime And Storage Boundary

- One fresh Python worker/process group, temporary cwd/config and reviewed
  SDK/CLI; no inherited application keys, prompt, MCP, settings or tools.
  The outbound SDK transport only accepts `initialize` control requests.
- 25s worker deadline, plus bounded runtime admission and process-group cleanup;
  the UI allows 35s for response/cleanup. Only the owned group is terminated.
  Windows is fail-closed (`adapter_unavailable`) until group cleanup is admitted.
- Token is passed via stdin, not argv/disk; SDK stdout/stderr and raw init data
  are discarded. At most 64 resolved IDs and allowlisted effort/thinking fields
  leave the worker. Missing metadata stays unknown; no invented aliases.
- Cache uses the existing owner/tables with `sdk_candidate` state/source, no
  schema change. Credential/lifecycle epoch still scopes writes. This cache is
  neither task-test evidence nor a general execution allowlist. Model routing
  remains code-reviewed; discovery cannot enable Fable subscription execution.
- Current UI labels only: SDK candidates, account access unverified, per-model
  documentation links. No automatic discovery, login, canary or route change.

The operator-approved model allowlist is a **picker filter only** in a separate
batch: it does not change execution admission, saved routes or historical reads.

## Official ChatGPT Versus Legacy

The new registration flow and the old grant coexist in deployed `a23147c5`.
Canceling an unfinished legacy re-login does not convert/delete it. A new
official registration is not proof that every existing task now uses it.

### Selected Registration Live Result

October 11 05:37 Taipei, official registration `local:10`, inactive with plan
permission. The operator authorized one normal lifecycle refresh: one grant,
1,944ms, a fresh token retained through the existing owner and its refresh
status. No direct SQL writes, re-login or account activation. Fingerprints of
settings, routes and credential activation are unchanged.

The production `official_models()` adapter made one public catalog read:
**success, 2,522ms, seven visible models** in provider order:

`gpt-6.1-sol`, `gpt-6-astra`, `gpt-6-sol`, `gpt-6-luna`,
`gpt-5.6-sol`, `gpt-5.6-terra`, `gpt-5.6-luna`.

This is selected-grant catalog evidence, not a bundled fallback, task canary,
new-model execution admission or a change to the App's discovery cache.

A read-only cache comparison on October 11 found the legacy registration's
October 10 22:39 Taipei snapshot contains the same seven model IDs. This is set
equality between two timestamped observations, not a same-instant comparison,
identical account entitlement, or a guarantee of future equality.

An isolated admitted Codex 0.162.0 process then initialized successfully using
the documented public Responses custom provider and child-only token. Each
allowance method was requested once:

| Method | Result | Elapsed |
| --- | --- | ---: |
| `account/rateLimits/read` | RPC `-32600`, Codex account authentication required | 2ms |
| `account/usage/read` | RPC `-32600`, Codex account authentication required | 1ms |

No `account/login/start`, thread or turn was sent. These account RPCs do not
accept the custom provider's OAuth token as Codex-backend account authentication.
They returned no quota numbers. Do not classify this as an expired official
grant, exhausted allowance, or a failed inference call. It does not rule out
future public allowance support or prove harness inference works.

The child exited and its temporary state was removed. Private bounded evidence:
`<maintenance-root>/sa-provider-design-20261011/official_live_probe.py`
and `official-live-result.json`. Only model IDs, timings and sanitized error
codes/categories are retained; no tokens, account identity or usage contents.

| Capability | Current code / official path | Replacement condition |
| --- | --- | --- |
| Sign-in and refresh | Official dynamic registration, automatic local callback; legacy re-login stays legacy | Preserve both during acceptance, no token conversion |
| Model selector | Public `/v1/models` live read passed: seven visible models from the selected grant | Account-switch/cache isolation and separate task tests |
| Ordinary text, tools, structured output, reasoning | Public Responses adapter implemented and fake-tested | Attended completed-response tests for each task/feature; no fallback |
| Remaining allowance | Manage usage link; the two Codex account RPCs rejected the official custom-provider session | No numeric public allowance contract established; do not reuse old Codex percentages |
| Codex harness / Web investigation | Official grants explicitly blocked in `lifecycle_web_models.resolve_web_credential()` with `web_auth_unsupported` | Separate custom-provider adapter/admission and actual tool/Web tests |

The [official model guide](https://developers.openai.com/siwc/token-sharing-open-source/models-and-inference)
documents `GET https://api.openai.com/v1/models` with the selected OAuth grant.
Its `models`/`slug`/`visibility` catalog differs from ordinary API-key model
responses. ArkScope already implements this path without Codex model discovery;
an actual task still needs successful completion to prove that feature works.

The [usage guide](https://developers.openai.com/siwc/token-sharing-open-source/profiles-and-sessions#tracking-usage)
directs apps to ChatGPT Settings Usage. No remaining-percentage API is documented
there. Keep the link; per-response tokens/local usage can describe our observed
requests but cannot calculate remaining plan allowance or other apps' usage.
The guide also distinguishes Plus shared usage from Pro; do not transplant a
legacy five-hour meter into this route without verifying its meaning.

The [official Codex integration](https://developers.openai.com/siwc/token-sharing-open-source/codex-app-server)
supports a public Responses custom provider using the OAuth bearer token in a
child-only environment. This means **new login can retain the Codex harness**;
removing legacy auth need not mean removing `openai-codex`. Configure the reviewed
locked runtime, not its defaults, preserve local tool boundaries, and handle
token renewal. First-version renewal and expiry policy is defined below;
`thread/resume` is not in that slice. Bundled `model/list` is not account
entitlement proof.

The current ChatGPT subscription Research path is ArkScope's own bounded tool
loop in `OpenAIChatGPTOAuthDriver._stream()`, using the OpenAI SDK to read
Responses streams. It is not Codex app-server and does not use the separate
API-key Research path's OpenAI Agents SDK runner. The official login changes
the selected token and inference endpoint, not this orchestration ownership.
Lifecycle Web investigation is the distinct Codex-harness consumer and still
requires the legacy grant. No automatic fallback between these paths is implied.

The single-login target can therefore retain both existing orchestration paths:
official grant plus the ArkScope tool loop for Research, and the same selected
registration plus an admitted custom-provider Codex adapter for lifecycle Web
investigation. The latter is not implemented or live-verified. Verify normal
completion, function/Web tools, constrained settings, preflight token renewal,
mid-run expiry failure, cancellation and limit errors before retiring its legacy
credential. A model-list or initialize-only success is not that acceptance.

Installed Codex 0.162.0's account processor requires Codex-backend authentication
for both account RPCs, consistent with the live failures above. A custom public
provider does not establish that condition. Retain the official Manage usage
link instead of displaying a fabricated percentage or another grant's quota.

Do not turn official login into a hidden second Codex login. Existing legacy
Codex account meters may remain on their own credential for the retained
harness, labeled with account/source/observation time; they are not ArkScope
remaining allowance. Linking two sessions would require two grants, explicit
identity/account matching, separate refresh/revocation and separate scope
labels. It would not force a particular inference harness, and adds no verified
ArkScope allowance information, so it is not implemented. Ordinary official
authentication plus the documented custom-provider Codex adapter remains the
single-login target. An SDK update cannot supply an undocumented service API.

Per-response token usage can describe observed ArkScope requests, never infer
plan percentage remaining. Keep `usage_limit_exceeded` separate from temporary
`usage_unavailable`, and preserve the Manage usage link for account/app limits.

The [preview limits](https://developers.openai.com/siwc/token-sharing-open-source/preview-limitations)
still constrain transport and hosted tools. Web search is conditional on model
and account policy. Native harness tools, local function tools and hosted tools
are different capabilities; passing one does not accept the others.

## Safe Replacement Sequence

1. Keep the working legacy grant and routes. Confirm official account identity,
   registration label, plan permission, automatic callback and Manage usage.
2. Use the verified official model-list path for the selected registration;
   verify account-switch/cache isolation. With separate operator approval, run
   attended text/function/schema/effort/Web probes. Record exact model,
   completion and errors; no automatic paid fallback or route changes.
3. Review a separate official-grant Codex adapter; test its closed config,
   tool calls, preflight refresh and error behavior, then attended Web use. Leave Claude
   harness intact. Direct-API replacement of a harness is a different project.
4. Switch only verified routes with operator approval. Explain any remaining
   quota display loss. Only after every consumer passes acceptance and the
   operator explicitly approves retirement, revoke/remove legacy credentials
   and delete the borrowed-Codex-client-ID login implementation; do not retain
   a compatibility layer. Keep `openai-codex` for the harness. Until that gate,
   preserve the current working login and do not automatically delete anything.

### First Harness Slice

The October 11 ruling follows the SA DOM pilot, not concurrent rollout:

- Prove the installed, admitted Codex 0.162.0 accepts a child-only `ACCESS_TOKEN`
  for the documented custom Responses provider. Do not write the grant into
  Codex's account login store or call the legacy account-login RPC.
- Before any investigation, use the existing serialized token lifecycle and
  ensure the remaining lifetime exceeds the entire investigation's maximum
  duration plus a clock/cleanup margin. A merely nonexpired token is not enough.
  If renewal is unavailable or still leaves insufficient lifetime, do not start
  inference. No settings change or extra login may silently satisfy this check.
- A mid-run expiry fails that investigation; release its owned processes and
  let normal later work retry. No in-run refresh/replay or `thread/resume` in
  version one, and no immediate hidden retry after partial output.
- With the official grant, inference must use public `/v1/responses` only.
  Prove actual HTTP destination, bearer source and request shape with the
  installed binary against an isolated local peer; a config-string assertion
  alone is insufficient. Keep the locked tool/config/environment contract and
  disable provider-level retries for the attended bounded probes.
- Web search is decisive. If the model/grant rejects it, stop and report;
  only the operator can choose legacy login, API key or Claude instead.
- Quota-exceeded and quota-unavailable remain different typed outcomes.
  Offline error injection is mandatory. Do not manufacture a real exhausted
  plan or claim an injected error is live provider evidence.

### Authorized Attended Usage Scope

On October 11 the operator approved the three probes below and preauthorized
other-model tests within ten times their count. Interpret this conservatively
as **30 live sessions total across all models**, including failed and cancelled
sessions, not 30 sessions per model. Offline admission and the SA-first order
still apply. No inference has run under this authorization at this checkpoint.

Use the existing ArkScope official registration without making it active or
changing a route. Run the initial three probes with `gpt-6-luna` and low effort.
Additional sessions must resolve a concrete comparison or failure, with the
model and purpose disclosed before launch; they are not automatic fallback.
Record each attempt before launch in the private evidence ledger so failures
and cancellation cannot escape the total limit. Do not change paid API access
or consume a different credential under this authorization.

| Item | Live session limit | Wall-clock deadline | Input / effect |
| --- | ---: | ---: | --- |
| Harness function tool, structured result and text completion | 1 | 60s | Synthetic bounded input; one local, side-effect-free function |
| Harness Web search | 1 | 120s | A public OpenAI documentation question; no local or financial records |
| Cancellation | 1 | 30s | Synthetic request; interrupt after startup and verify child cleanup |

Initial batch: at most three live sessions and five minutes including setup.
Additional diagnostic batches retain these per-case and five-minute batch
deadlines; the larger session allowance does not extend an individual timeout.
These are session limits, not a claim that a tool loop sends one HTTP request.
Enforce the reviewed tool/request budgets; stop on unexpected tool activity.
No automatic retries, fallback, API key, route mutation or production write.
Any needed one-time normal token refresh requires disclosed approval and may
update that registration's token/refresh status only. Model catalog preflight
is at most one public read; it is not an inference session.

Keep only bounded stage/result/error, duration, request/tool counts and actual
token usage when returned, outside the repo. No credentials, private prompts or
portfolio content. The public flow does not accept `max_output_tokens`, so do
not promise a hard token allowance or an exact percentage cost from these time
limits. Cancellation does not guarantee zero usage. Naturally returned quota
errors may be recorded; otherwise report that live error case as not observed.

Attended inference remains pending. The approved candidate-list deployment
(`0ad42ab3`) is being scheduled separately and contains none of this harness
implementation. SA DOM capture and its pilot remain the mainline, followed by
official attended inference and market-news date parsing A/B.
