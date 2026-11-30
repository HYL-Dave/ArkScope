# Provider SDK Admission: October 9, 2026

Status: **candidate; offline regression and authorized live gates complete;
Opus review pending**. No production merge/restart or package installation.
The only production mutation was one separately authorized normal OAuth refresh:
the existing token store and refresh-status owner saved the rotated credential
and its lifecycle status. No manual DB edits, route or setting changes.

## Identity and Sources

| Package | Previous pin | Candidate / installed |
| --- | --- | --- |
| claude-agent-sdk | 0.2.163 | 0.2.165 |
| bundled Claude CLI | 2.1.286 | 2.1.294 |
| openai-codex | 0.159.3 | 0.162.0 |
| openai | 3.22.1 | 3.26.1 |
| openai-agents | 0.22.3 | 0.23.1 |
| anthropic | 1.11.0 | 1.12.1 |

Claude distribution, `_version`, `_cli_version`, binary `--version` observed:
`0.2.165 / 0.2.165 / 2.1.294 / 2.1.294`. The runtime checks all four before
token access. Linux bundled binary SHA-256:
`27122ca7b624f537546fbef35b80c66370d974ff258f3d9b10ac50bb8771f262`.
Codex bundle reports `codex-cli 0.162.0`; SHA-256:
`50ed828f357c655a3c82054d346cab8434f24901f14ec19b8267571bdd008b38`.
Hashes identify this platform's observations, not a new cross-platform pin.

Compared official version-tagged sources, not moving main branches:

- [Claude SDK comparison](https://github.com/anthropics/claude-agent-sdk-python/compare/v0.2.163...v0.2.165)
- [Claude CLI changelog](https://github.com/anthropics/claude-code/blob/v2.1.294/CHANGELOG.md)
- [Codex comparison](https://github.com/openai/codex/compare/rust-v0.159.3...rust-v0.162.0)
- [OpenAI SDK changelog](https://github.com/openai/openai-python/blob/v3.26.1/CHANGELOG.md)
- [Agents SDK changelog](https://github.com/openai/openai-agents-python/blob/v0.23.1/CHANGELOG.md)
- [Anthropic SDK changelog](https://github.com/anthropics/anthropic-sdk-python/blob/v1.12.1/CHANGELOG.md)

Source archives, their hashes, structured schema diffs and command outputs are
in the private maintenance directory, outside Git. No shared package was changed.

## Claude Contract

The SDK `src/claude_agent_sdk` diff contains only `_version.py` and
`_cli_version.py`. Options, transport, MCP bridge, hooks and session APIs are
unchanged. CLI changes still require independent admission:

- 2.1.287 adds opt-in Mods; ArkScope does not enable Mods, plugins or agents.
- 2.1.288-294 fix hook execution, MCP duplicate calls/startup/memory, result/idle
  handling, signal cleanup and background-work notifications. Existing bounded
  cleanup and fresh-session rules remain necessary; no background tool is added.
- 2.1.292 changes the stdio MCP protocol default to 2026-07-28. Product research
  uses the in-process SDK MCP server, not arbitrary external stdio servers.
- Haiku 5.5 CLI defaults do not change ArkScope's requested models. The lifecycle
  driver retains exact helper-model binding. No automatic model fallback.
- Closed inherited environment suppresses new ambient CLI switches. `--bare` is
  not adopted: it disables OAuth. Safe mode is not substituted for the explicit
  contract because it can also disable the required task MCP/hooks.

Research/structured output retain `tools=[]`, explicit disallowed built-ins,
task-only MCP/allowed tools, `setting_sources=[]`, `strict_mcp_config`, `dontAsk`,
`verbatim_prompts`, new cwd/config directories, and exact subscription
`apiKeySource == "none"`. Lifecycle WebSearch remains the existing separately
restricted search-phase exception. No new default-enabled capability was found
that bypasses these declared controls; only live tool/init observations can
confirm the bundled CLI actually honors them. This is not an OS sandbox.

## Codex Schema and Configuration

Reviewed `config.schema.json`, `features/src/lib.rs` and the checked-in generated
JSON protocol schemas from both tags. The complete inventory is
[codex-0.162.0-inventory.json](evidence/codex-0.162.0-inventory.json): 102 root
configuration keys, 176 accepted feature keys (including aliases/legacy keys),
167 canonical feature definitions with raw upstream defaults, changed defaults,
and all changed nested configuration paths. It is review evidence, not runtime
configuration or a new feature registry.

### Protocol

- `account/login/start`, `account/read`, `account/rateLimits/read`,
  `account/usage/read`, and `model/list` consumed parameter/response shapes are
  unchanged after removing documentation-only fields. `chatgptAuthTokens`
  remains internal/unstable, not the new public OAuth flow.
- One method added: `thread/attachmentOwner/list`. One notification added:
  `thread/prediction/updated`. Neither is admitted or sent by ArkScope; unknown
  events still fail closed. No method removed or renamed.
- `thread/start` parameters unchanged. `turn/start` adds optional `parentTurnId`
  and `rootTurnId`; turn objects add optional `rootTurnId`. No new required field.
- `MessagePhase` adds `partial_answer`. This **does affect our consumer**:
  intermediate messages must not become final output. The adapter now ignores
  partial answers, requiring its existing single final output plus terminal turn.
- `subAgentActivity` adds optional model/effort; that item remains forbidden.
  Misalignment errors add optional `reviewTarget`. `CodexErrorInfo` changes
  oneOf to anyOf with an unknown string/object fallback; errors still fail the
  operation, never become success. Command execution remains forbidden.

### Closed Configuration

All 15 newly introduced feature keys are explicitly false: cyber access,
browser annotation, daybreak, strict third-party code-mode tools, code-mode tool
search, guardian conversation/history context and comparison, in-app voice,
incremental tools, login-shell package path, model catalog context, dynamic
multi-agent tools, stable environment tools and ultrafast mode. Root `daybreak`
is also false. Browser annotation, voice and ultrafast were default-enabled.

Existing `api_key_model_discovery` changes default false -> true and is closed.
`instant_interrupt` changes false -> true and remains enabled: it changes
interrupt handling, not tool permission; bounded process cleanup remains.
Managed worktree tools are new behavior behind the already-default-enabled
`worktrees` flag, so it is explicitly false. The review also closes daemon auto
start, goals, sleep tool, workspace dependencies, realtime conversation and
in-app chat/dictation/local automation, none of which belongs to the observer or
bounded web task. Existing shell/browser/apps/plugins/agents/MCP restrictions
remain. Search purpose only overrides `web_search` to `live`; analysis stays off.

Other inventory entries fall into three existing boundaries: disabled parent
capabilities (shell/code/MCP/plugin/agent children), isolated fresh-home options
(profiles, settings, projects, skills, models, auth stores), or retained transport,
storage, rendering, safety and compaction behavior. No user profile/config is
loaded. Model/provider/approval/cwd/tool roots are explicitly bound per thread;
runtime notifications/tool items remain a separate fail-closed boundary.

Other nested deltas: custom provider capabilities, guardian classifier/history,
remote multi-agent message board, microphone channels and TUI grouping/keymaps;
plugin MCP EMA auth removed. Their owning capabilities are disabled or unused;
ArkScope does not configure any of these. No old configuration is migrated.

Only 0.162.0 is executable now. Older 0.147.0 / 0.151.0 / 0.159.3 admissions are
historical: old strict-config parsers reject new keys. Keeping them allowlisted
would falsely promise compatibility or require a second, weaker configuration.
No downgrade or new version-conditional adapter is introduced.

## Other SDKs

**OpenAI 3.26.1:** Responses HTTP parameters retain their shapes; routing fields
model/stream/service_tier are placed earlier in serialized requests. Responses
stream-event union is unchanged. Typed function helpers add opt-in deferred tool
loading. WebSocket fixes avoid replaying uncertain sends and preserve URL/query
paths; ArkScope's HTTP Responses path does not opt into that transport. New beta
Agents/Decisions/audio APIs are not used. Reviewed: no product adjustment needed.

**Agents 0.23.1:** RunConfig defaults are unchanged (tracing is enabled upstream;
ArkScope explicitly disables sensitive trace data, not all tracing). ModelSettings
trace serialization now selects permitted fields before serialization. Tool kwargs
validation, tool identity, guardrails and stream cleanup are strengthened. New MCP
page limits, encrypted-history budgets and sandbox options are opt-in; no sandbox
or managed agent feature is added here. Existing Runner, tool-schema and real SDK
wire tests cover our boundary. Reviewed: no product adjustment needed.

**Anthropic 1.12.1:** regular Messages implementation and output effort config
are identical to 1.11.0. Additive model/capability/browser/computer type support
does not enable those tools. Explicit timeout tracking and empty query parameter
fixes retain our selected-key, finite-timeout, no-fallback contract. ArkScope
retains its manual tool loop; no new tool runner is adopted. Reviewed: no product
adjustment needed, subject to offline wire regression and authorized live smoke.

## Gates and Deployment

Offline: exact version drift, closed launch arguments, account/model projection,
restricted web turn, Claude real SDK transport with fake subprocess, API mock
wire and complete backend via offline runner. Mutate old/unreviewed admission,
remove a new closed flag, and restore partial-as-final; each must fail promptly.
The two tests that actually launch Codex initialize/schema generation are blocked
by the offline provider-CLI guard; do not call that a runtime incompatibility or
silently skip it in the full-suite report. Frontend is not changed by this batch.

Live gates **completed**, no automatic retries/fallback:

1. Claude: at most three short `claude-haiku-5-5` subscription sessions, following
   `CLAUDE_AGENT_SDK_RUNTIME_ADMISSION.md`: allowed task MCP positive control,
   forbidden built-ins/ambient files negative control, isolated product path.
   The operator selected this model and a specific existing account without
   changing the active App credential. Retain only version/hash, model, auth
   source, tool counts and trap booleans.
2. Codex: isolated unauthenticated strict-config initialize/schema check, then
   read-only selected-account usage/model observation. Any subscription web
   turn requires its own explicit inference authorization, not this read-only gate.
3. API keys: one small OpenAI `gpt-6-luna` and one `claude-haiku-5-5` smoke,
   streaming and a harmless function call, with explicitly selected existing
   keys. No tool continuation. Synthetic input only; no production writes;
   record bounded outcome/error/usage facts. Old models suggested in the initial
   question are not authorized for this run.

Haiku's exact ID and forced-tool/effort request shape were checked against its
[official migration guide](https://platform.claude.com/docs/en/models/haiku-5-5/migration-guide).
The bounded external harness reuses the existing permission gate with only its
per-run model constant changed. No product model default or route is changed.
The user's additional request to retire GPT-5.4 mini / Haiku 4.5 belongs to a
separate model-catalog batch, not this package admission.

After gates and Opus review, arrange one maintenance window: stop old backend,
merge and restart together. No Gateway or extension reload. Verify both account
observers and subscription drivers, leaving SA/Gateway untouched. Official
ChatGPT sign-in is a separate candidate and separate acceptance even if deployed
in that same approved window.

## Results

- Baseline runtime tests: 18 passed, 5 expected version-gate failures.
- New regression RED: 42 passed, 11 failures, 2 real-CLI tests deselected.
- Focused GREEN: 84 passed, 2 real-CLI tests deselected.
- Seven mutations caught: old/future Claude tuple, old/future Codex admission,
  missing browser annotation / worktrees closure (one failure each), and
  partial-as-final (two failures). Each terminated in less than one second of
  test time; no hang.
- Affected 16-file suite: 863 passed, two expected offline provider-CLI guard
  failures. The original runtime-version rejection is resolved in this suite.
- Complete backend: 536 files, three sequential offline-runner segments. The
  initial first segment had 18 browser fixture errors (private worktree lacked
  existing local node_modules), one old-version positive receipt fixture, and
  the two expected provider-CLI guard failures. Copied existing dependencies,
  corrected only the positive receipt version, then reran all three affected
  files: 30 passed. SA: 3,158 passed; final segment: 5,048 passed.
- Deduplicated final result: **15,636 passed, 11 skipped, two offline guard
  failures**, out of 15,649 cases. Both installed Codex initialize/schema tests
  separately passed under the authorized unauthenticated live gate. No unresolved
  product regression or setup error remains. This is not an unqualified claim
  that the offline runner had zero failures.
- Frontend not rerun: this package-only branch changes no frontend source or
  wire contract exposed to the frontend. The separate official-login branch has
  its own frontend verification and Opus review requirement.

### Live Results

- Claude: three Haiku 5.5 sessions passed in 15.1 seconds total. Positive MCP
  control used two turns and one tool; negative control one turn and no tools,
  with no hostile-file/hook side effect. Exact model and `apiKeySource == "none"`
  verified. Product research path used two turns and `get_sa_feed` once against
  synthetic data, ended with `done`, and had no off-list call or leaked token.
- Codex: isolated installed-binary initialization and schema validation passed.
  Initial account read failed `protocol_incompatible` before usage was read.
  An independently authorized diagnostic showed a server-to-client request
  during `account/read`, rejected by the existing fail-closed decoder. Its exact
  method was not retained by the diagnostic whitelist; do not claim it was.
  Read-only token inspection confirmed the access token was expired.
- With separate consent, the normal locked refresh made exactly one grant
  request and saved the token and refresh status through their existing owners.
  No re-login or inference. Unchanged Codex protocol validation then passed:
  account/usage 3,459 ms, catalog 1,536 ms, seven model entries. This supports
  expiry as the trigger; it does not prove the exact reverse-RPC method. No
  unknown server request was admitted to make the gate pass.
- OpenAI API `gpt-6-luna`: one streamed function call, `response.completed`,
  6,795 ms, 136 input / 19 output tokens; no tool continuation or retry.
- Anthropic API `claude-haiku-5-5`: one streamed function call, `message_stop`
  with `tool_use`, 3,383 ms, 543 input / 31 output tokens; no continuation/retry.
  Both used the operator-selected credentials, not whichever account was active.

All raw receipts stay in the private maintenance directory. No token, account
identifier, actual usage snapshot, provider prose or production data is committed.

### Review and Remaining Boundaries

Author self-review found no additional blocking change in this package diff;
this is not a substitute for Opus's independent review. Exact-version gates,
new feature closure, partial/final handling and the unchanged web-search
exception are the review focus. No subscription web-search inference was
authorized or run; schema/fake-process regression covers that unchanged driver.

Follow-up: classify expired external-token/reverse-refresh failures separately
from genuine protocol drift. The refresh path itself already works; this batch
does not widen reverse-RPC authority or change lifecycle behavior. Cost of
deferral: a direct observer invoked with an expired token can still report a
misleading protocol error until its caller performs the normal refresh.
