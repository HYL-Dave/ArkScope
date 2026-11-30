# Claude Agent SDK Runtime Admission

**November 15 policy update:** exact-version-only rejection is superseded by
[SDK compatibility policy](SA_SDK_COMPATIBILITY_E_20261115.md). The runtime checks
minimum support and consistent SDK/bundled CLI identity; unknown newer versions
warn without becoming verified. The historical exact-pair claims below describe
their original review, not the current eligibility rule. D-3 Research acceptance
does not constitute SA product acceptance.

**Status:** November 13 isolated candidate for `claude-agent-sdk==0.2.181`
and bundled Claude Code CLI 2.1.323. Target-SDK offline verification is in
progress; fresh live admission, review and deployment approval are pending.
No previous live receipt admits this runtime or Fable 5.2.
The [October 9 upgrade report](PROVIDER_SDK_ADMISSION_20261009.md) and its
0.2.165 / CLI 2.1.294 results below are historical evidence only.

Previous admissions (0.2.151 / CLI 2.1.258, 0.2.152 / CLI 2.1.259 and
0.2.163 / CLI 2.1.286) are
historical, not substitutes for this admission. Old raw evidence is retained
in the offline history-rewrite backup, not in the working tree. New execution
logs and receipts remain private and outside Git; this document retains only
the bounded non-secret admission summary.

This document supersedes only the *current runtime* claims in
`SLICE_7B3_SDK_DRIVER_DESIGN.md`. That document remains the historical design
and preserves the 0.2.105 / CLI 2.1.183 probe record.

## Runtime identity

The candidate branch's fail-closed runtime gate accepts exactly one pair:

- Python distribution and `claude_agent_sdk._version`: `0.2.181`;
- `claude_agent_sdk._cli_version` and the bundled binary: `2.1.323`;
- executable: `claude_agent_sdk/_bundled/claude` (or `claude.exe` on Windows).

`src/auth_drivers/claude_agent_sdk_runtime.py` checks all four version
observations, executes the bundled binary's `--version`, and returns its exact
path. All three OAuth consumers pass that path through `ClaudeAgentOptions.cli_path`.
There is no PATH fallback. A mismatch fails before token-store access or an SDK
session starts.

The operator intentionally upgraded the shared environment on November 13.
ArkScope follows that upgrade rather than installing an older SDK to make
tests pass. Accepting it requires a new admission, not only a version-constant
change. The installed 0.2.181 transport checks the CLI version in the first
system/init frame, not with the former asynchronous pre-connect hook. ArkScope's
independent four-observation check still runs before credential access. The
installed transport's child cleanup and environment handling need their own
contract verification; old Python transport equivalence does not carry forward.
Upstream records:

- https://github.com/anthropics/claude-agent-sdk-python/blob/main/CHANGELOG.md
- https://github.com/anthropics/claude-code/blob/main/CHANGELOG.md

The historical 0.2.152 to 0.2.163 interval includes system-prompt snapshot
support, verbatim prompt handling, and stdin/session-idle handling for turns
that continue after a result. ArkScope enables `verbatim_prompts=True`: research
prose must not become CLI file-reference or slash-command syntax. It explicitly
sets `CLAUDE_CODE_SDK_READS_SESSION_STATE=1` in the closed child environment so
ambient values cannot disable the new SDK idle handshake. This is transport
coordination, not permission to resume an old conversation; fresh directories
and the product wall-clock/turn budgets remain in force.

Historically, the 0.2.163 -> 0.2.165 Python source changed only `_version.py` and
`_cli_version.py`; the options, client, query and subprocess transport are
identical. The CLI 2.1.287 -> 2.1.294 interval is separately reviewed in the
upgrade report; unchanged Python code is not proof of unchanged CLI behavior.

No new snapshots, plugins, agents, skills, settings, managed MCP servers,
background automation, or CLI arguments are admitted by this upgrade. The
live gate still requires exact tool/server inventories and literal auth
metadata. Upstream comparison and release records:

- https://github.com/anthropics/claude-agent-sdk-python/compare/v0.2.152...v0.2.163
- https://github.com/anthropics/claude-agent-sdk-python/releases/tag/v0.2.163
- https://github.com/anthropics/claude-code/releases/tag/v2.1.286

## Locked execution contract

Both AI Research and subscription structured-output calls must use:

- `tools=[]` plus the reviewed built-in `disallowed_tools` list;
- only the task-specific `allowed_tools` and MCP servers;
- `setting_sources=[]`, `strict_mcp_config=True`, and `permission_mode="dontAsk"`;
- `verbatim_prompts=True`;
- a fresh empty per-call `cwd` and `CLAUDE_CONFIG_DIR`;
- no resume/session state, fallback model, additional directories, settings,
  plugins, subagents, skills, or extra CLI arguments;
- the setup-token in `options.env`, with every reviewed higher-precedence or
  rerouting Anthropic auth variable overwritten with an empty value;
- a closed child environment overlay that preserves only launch, locale, and
  TLS prerequisites and blanks every other parent variable before the SDK
  merges `options.env` with `os.environ`.

The init frame must contain `apiKeySource == "none"`. Missing, null, malformed,
or any other value is unverified and terminates the call. Absence is never
recorded as successful subscription authentication.

The shipped posture uses `dontAsk` and does not use bypass permissions. A
`PreToolUse` hook is not part of the shipped path for research/structured output;
the Python MCP bridge retains its independent exact allowlist. The separate
`lifecycle_web_claude` consumer intentionally allows only WebSearch in its search
phase (no tools in analysis), with an exact PreToolUse hook and no MCP servers.
That existing exception is neither removed nor broadened by this upgrade.

These controls constrain the Claude Code tool, configuration, and inherited
secret surface. This does not constitute an OS sandbox: the SDK child still has
host filesystem and network access. Stronger egress and filesystem isolation
remains separate security work.

## Live admission gate

The following October 2 authorization is **consumed**, not renewed for October 9.
The operator separately authorized at most three sessions for the new pair and
selected `claude-haiku-5-5`, with no fallback or retry. The positive,
negative and isolated product-path gates passed; see the October 9 results below.
Never mark the new runtime live-admitted from the old results.

On October 2, the user authorized at most three short subscription sessions with exact
`claude-sonnet-5-5`: two permission-gate sessions and one isolated product
research-path session. Sonnet 5 is not a fallback. The permission gate limits
each session to two model turns, with zero ArkScope retry and zero model/provider
fallback. It uses the existing local subscription login, not an API key or an
account upgrade. Every assistant frame must
report the exact requested model, and each session receipt retains that value
as `observed_model`; an absent or different model fails the gate.

Session A must positively prove the allowed in-process MCP tool works. Session
B requests built-in and off-list tools and must show an exact init inventory
with no forbidden write. A correctly calibrated gate also places a hostile
project `.mcp.json` and `CLAUDE.md` in the actual child `cwd`, and hostile user
settings in the actual `CLAUDE_CONFIG_DIR`. Across both sessions, retain only
bounded non-secret facts:
runtime versions and binary hash, literal `apiKeySource`, requested and observed
model, init tool/server inventory, tool-call names and counts, terminal/result
counts, model turns, usage counters, and trap-file booleans. Never retain the
token, raw prompts, raw model prose, or environment values.

The session budget counts ArkScope `query()` invocations, and `num_turns` is the
CLI result's model-turn count. `application_retries == 0` proves that this gate
does not retry a failed ArkScope session. These fields do not observe or claim
the absence of internal HTTP retries below the CLI/SDK boundary.

Model behavior cannot positively prove enforcement merely by declining to call
a tool. Admission therefore combines exact init inventory and side-effect traps
with the positive allowed-tool control. A failed or ambiguous observation does
not become a pass.

The 2026-09-02 run used the intended fresh empty product directories and its
exact init inventories passed, but its hostile project files were under a
sibling directory and its hook was outside the overridden `CLAUDE_CONFIG_DIR`.
Those files are developer-local Claude Code inputs that ArkScope must never
consume; they are not required App configuration. Their false trap values do
not independently validate suppression against deliberately populated source
directories, but that stronger adversarial check is not needed to establish
the shipped empty-directory path. The future harness now binds the traps to the
actual SDK paths and an offline test owns that binding. No additional provider
call was made for that 0.2.151 admission. Reusing a project, home, or non-empty
configuration directory in the product path would be a new security decision
and would require readmission.

On October 2, the gate passed with 0.2.163 / CLI 2.1.286. Both sessions report
`apiKeySource == "none"` and `observed_model=claude-sonnet-5-5`. The positive
session exposes and calls only the in-process probe (two turns); the negative
session exposes zero tools and MCP servers (one turn). The deliberately populated
test directories are bound to the real SDK paths, and all three trap observations
are false. These synthetic files are test inputs, not a new App configuration
requirement. This is evidence for the combined locked configuration, not proof
that each overlapping CLI control independently enforces every restriction.

The third authorized session passed through the real subscription query builder,
SDK driver, MCP bridge, and registered `get_sa_feed` reader against a fresh
isolated profile and synthetic SA database. It called that reader once and
terminated normally without a leaked token. This is driver-path evidence, not
a live GUI/HTTP acceptance or an API-key model admission. Production database
access was forbidden after reading credential metadata; the credential stayed
in the existing local token store. Only bounded terminal/model/tool and
redaction observations are retained. All three authorized sessions are consumed;
no extra live session or automatic retry is authorized.

### October 9 Results

All three newly authorized sessions passed with SDK 0.2.165 / CLI 2.1.294,
exact model `claude-haiku-5-5` and literal `apiKeySource == "none"`:

- Positive control: two turns, one allowed MCP probe call.
- Negative control: one turn, no tools/servers and no trap side effects; hostile
  files/settings were bound to the actual child cwd/config directories.
- Product path: two turns, one registered `get_sa_feed` call against synthetic
  data, terminal `done`, zero off-list calls and no token leak.

Total wall time was 15.1 seconds. No active credential, production route or model
default changed. Private bounded receipts, including the binary hash, remain
outside Git. This authorization is consumed; no further session is implied.

## Companion Codex admission

The historical October 2 candidate admitted `openai-codex==0.159.3`, without widening
the existing account-observation capability surface. The bundled binary's
generated schema was reviewed for the six consumed methods: `initialize`,
`account/login/start`, `account/read`, `account/rateLimits/read`,
`account/usage/read`, and `model/list`. Newly optional response fields are
not new permissions. Closed configuration, isolated homes, strict notification
handling, message budgets, and process-group cleanup remain unchanged.

The actual 0.159.3 binary passed an isolated unauthenticated initialize test.
The existing local ChatGPT login then passed readonly account/usage and model
catalog observations (eight model records); no inference, credential mutation,
or production database write was performed. The `chatgptAuthTokens` login
variant is marked internal/unstable by the generated upstream schema. This
operator-local use remains a protocol-maintenance risk, not a distributable
public authentication guarantee. Primary protocol reference:

- https://developers.openai.com/codex/app-server/

## Publication boundary

This setup-token integration is restricted to operator-local self-use. ArkScope
must not market or ship it as a general third-party Claude.ai sign-in or route
Free/Pro/Max credentials on behalf of other users. A distributable end-user
subscription feature requires a separate legal/product review or an Anthropic
agreement; the ordinary distributable provider path is an API key or supported
cloud credential. Current official references:

- https://code.claude.com/docs/en/authentication
- https://code.claude.com/docs/en/legal-and-compliance

## Upgrade rule

Any SDK or bundled CLI change starts a new admission. Update the requirement and
reviewed constants together, rerun the offline drift/shape tests, inspect the
upstream changelogs, and repeat the bounded live gate before enabling the new
pair. Do not widen an allowlist merely to preserve compatibility.
