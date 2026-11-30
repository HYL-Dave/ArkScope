# Provider SDK Upgrade D

Candidate implementation on `maintenance/provider-sdk-20261113`, based on
`367d08ac`. Reviewer: Fable 5.2. Not a deployment or model-channel admission.
The final combined source requires review before any commit or integration.

## Approved Boundaries

The 2026-11-13 user rulings supersede the earlier v2 plan where noted below.
Order: SA test timing C (committed) -> shared upgrade D -> SA image-publication
isolation I -> SA/Fable adapter integration E -> authorized live acceptance and
integration. No changes to master, production data, SA capacity/deadlines,
image download, migration execution, or historical scoring evidence.

D-1 and D-2 are separately reconstructable changes but only their combined
source is tested. A standalone D-1 deployment would need its own full validation.
Document retirement D0 is a separate user-approved change, not SDK behavior.
D will enter the SA line by merge commit, without rebasing SA A/B/C.

## Runtime Identity

| Distribution | Target |
| --- | --- |
| openai | 3.50.0 |
| openai-agents | 0.24.0 |
| anthropic | 2.8.0 |
| openai-codex | 0.167.2 |
| claude-agent-sdk | 0.2.181 |
| Bundled Claude CLI | 2.1.323 |

These are the already-installed App distributions, not an upgrade to an
uninspected latest version. No packages were installed or downgraded. Claude
distribution/module/bundled-metadata/binary checks stay exact; Codex accepts
only the reviewed bundled version. Neighbor versions, mismatched identities,
ambient configuration, and unauthorized tools remain rejected.

The actual Claude SDK now checks the init frame synchronously. Native tests
exercise this method and subprocess cleanup rather than replacing the obsolete
asynchronous method. Codex native initialization, generated protocol schema,
strict closed configuration, and existing consumers are tested offline.

## D-1: Explicit Authority

Anthropic 2.8.0 defaults to API version `2026-10-21`, uses Authorization Bearer
for both static API keys and subscription tokens, and rejects two credentials,
including a second empty string. SDK paths send exactly one selected credential
and pin the API destination/date. The old direct-HTTP validation path retains
its existing X-Api-Key / 2023-06-01 contract.

`anthropic_client.py` owns construction and safe copies. Native construction,
`with_options`, and `with_middleware` merge ambient headers; each path restores
only the caller's explicit headers plus the selected authentication/version.
No environment mutation, implicit profile/federation, alternate credential, or
base-URL fallback is permitted. Known auth modes are passed explicitly by the
API and subscription callers, without weakening model-admission checks.

Consumers: runtime_binding, api_key_drivers, live_resolver, lifecycle_web_models,
anthropic_account_usage, model_credentials, card_synthesis, shared/subagent,
and summary_callers. Lifecycle retains trust_env=False and redirect rejection.
SA factories/receipt identities are deliberately left to E.

OpenAI/Agents consumption is tested with actual installed classes and fake
transports: selected clients/models, headers/copies, Responses wire, tools,
hooks, usage, cancellation, and subscription transport. Available historical
Agents 0.23.1 source is insufficient for a full AST comparison; the implementation
uses consumption-contract tests instead. No claim of a complete
library-wide diff is made.

## D-2: History and Compaction

New configurations default `server_compaction=True`; Pydantic field provenance
distinguishes absence, explicitly saved True, and explicitly saved False.
Absent settings enable compaction only for a registry-supported model; unverified
or unknown models retain pre-upgrade behavior without compaction. Explicit True
on unsupported/unverified models produces a Research error; False disables it.
The shared `supports_compaction` flag means verified provider-native request
compaction for both providers, not merely a plausible SDK parameter. All OpenAI
flags remain False pending reviewer and user approval after live verification.
The configurable `context_management.threshold_ratio` defaults
to 0.7 and must be finite and strictly between zero and one. Settings has no
switch yet; the current configuration keys are in `config/user_profile.local.yaml`.
Invalid saved ratios become an owned configuration-error marker, so unrelated
settings still load. Research refuses before using a default threshold or issuing
a request, with a specific bilingual error and the setting path.

Anthropic uses provider compaction only if the setting is enabled and the
exact model supports it. The trigger is context limit times threshold ratio,
clamped to 50,000 for Anthropic or 1,000 for OpenAI. Clamps log the model and
requested/effective token counts, not prompts or credentials.
For every `supports_client_compaction=False` model, both legacy threshold
compression and explicit client compression are prohibited. Opus 5.5 is now
explicitly marked False, like Fable 5.1 and 5.2, under the same documented
history-integrity rule. With provider compaction unavailable/off, the existing
threshold condition stops before another call: input tokens above the threshold
and turn_count greater than context_keep_recent_turns (default 2). This retains
the existing counter semantics, not a new total/cache-token estimator.

Already-sent messages, system, tools, and thinking configuration remain unchanged.
Empty thinking and provider compaction blocks (including null content) are retained.
Public cross-run signed history without its original request provenance is
rejected, rather than dropping signatures or changing settings to make it fit.
Ordinary text-only thread history is still accepted. pause_turn and compaction
continue the same conversation; refusal and output exhaustion are not completion.

OpenAI uses native request-inline `ModelSettings.context_management` with
`compact_threshold`, the selected ResponsesModel/client, unchanged storage
settings, and the original `auto_previous_response_id=True` continuation.
Only new items are sent each turn; the provider owns prior reasoning and
compaction items, and the App does not prune them. Native tests include reasoning
without encrypted content and assert the second request's include, input, and
previous_response_id. No changed data-retention policy is introduced. No secondary model, extra
compact request, or per-run SQLite store is used. Native fake-wire tests cover
two different thresholds and saved-off behavior. An explicitly enabled unsupported
binding fails clearly; absent settings do not block unverified models or claim
that their compaction was validated.

Reason for the approved change: a real SDK experiment showed the initially
proposed compaction session defers while tool results are pending and can compact
only after Research finishes. That prototype was removed; its red evidence is
retained. Inline compaction avoids that extra late call and its separate billing.

Research context/provenance/compaction/output-limit codes are persisted by the
run owner and presented in both UI languages. Completed tools and usage remain.
Output exhaustion retains the complete admitted partial in the error event;
the shared secret-matcher's error-tail discard policy is not relaxed. Increasing
the timeout cannot fix output-token exhaustion.

## Fable 5.2

Exact `claude-fable-5-2` registration does not inherit 5.1 or admit unknown 5.3.
Always-on thinking, five efforts (max/xhigh/high/medium/low), 1M context,
128K output, provider compaction, and append-only history are explicit facts.
Official overview, migration guide, compaction-threshold, and pricing references
were checked on 2026-11-13; exact fields and source/date are asserted by tests.
Standard USD per million tokens: 8 input, 40 output, 10 five-minute cache write,
16 one-hour cache write, 0.20 cache read. This is not subscription billing.

Both `api_key` and `claude_code_oauth` remain unverified in general execution.
The user-authorized single subscription diagnostic succeeded with exact model
and subscription identity, but does not prove Research, compaction, tools, SA,
or general admission. Fable 5.1 retirement follows functional channel acceptance,
so there is no interval without an admitted Fable. Saved routes are not rewritten
by registration, and historical records will continue to identify the old model.

## Acceptance and Further Authorization

Target Python tests inherit the App interpreter and installed system test helpers
in a new private venv, with no old SDKs. Every pytest process records all five
actually imported SDK versions and paths. SDK-specific files also run serially
in the pure App interpreter; disagreement blocks acceptance. Final validation
covers the whole tests tree, frontend/build, and scoped mutations. Old source,
target source, and environment failures are reported separately.

Test scratch is on md0. Suites within this project do not overlap. Five-second
samples record load/PSI, CPU/disk temperatures, CPU frequencies, and executable
path/project/CPU usage, never full command lines or environment variables.
All red logs remain. A non-timeout failure is not environment noise without a
demonstrated timing mechanism; safety failures cannot be waived as noise.

Proposed post-D channel acceptance, requiring separate user authorization:
one API Research session and one subscription Research session, exact 5.2 high,
each at most two model turns, one synthetic read-only tool, 180 seconds and
USD 0.50 estimated/SDK budget. Use the App binding/driver path and private data,
no retry/fallback/global admission bypass. Validate identity, tool/result,
usage, and cleanup. API access requires its own explicitly selected credential;
subscription success does not admit API. This does not establish actual long
context compaction quality. The separate three-request SA acceptance follows E.

## Authorized D Compaction Experiment (2026-11-14)

One App Research API session each for gpt-6-luna and claude-haiku-5-5, through
the shared Research dispatcher and runtime credential binding, with one synthetic
read-only tool. Maximum eight turns and a loose 30-minute watchdog; no tight
cost cap, retries, model switch, subscription fallback, or production writes.
The script alone temporarily overrides the exact OpenAI model's compaction flag
in memory; no product bypass/configuration is added. SDK and App retries are
disabled only in the script. Offline fake-wire preflight must prove complete
synthetic tool delivery, the minimum triggers, and the request after compaction.
Only existing provider API keys may be read through a read-only credential view;
missing Anthropic API key means skip. Only numeric usage, model, HTTP status,
turns, timings, compaction/completion booleans and estimated cost are recorded.
Scratchpad/replay/tracing/full answer persistence are disabled. Provider error
bodies are kept privately with credential redaction. This is not 5.2 admission.
An inconclusive 429/529/connection outcome is reported before any further request;
other failures are not rerun. Live success never flips registry flags by itself.

### Reviewed Results and Accounting Correction (2026-11-14)

- `claude-haiku-5-5`, API key: the earlier authorized session completed with
  three HTTP 200 responses, two compactions and successful subsequent requests.
  `gpt-6-luna`, API key: credential rejection (401), not compaction validation.
- Provider compaction in product D currently applies only to the API-key
  Research paths. Neither `chatgpt_oauth` nor the Claude Agent SDK driver sends
  these settings. A subscription grant is not an API-key test, and neither
  result admits Fable 5.2 or retires 5.1.
- The corrected one-shot subscription experiment uses the existing Research
  dispatcher and normal driver credential loading/refresh. Only the experiment
  adds `context_management` in memory; its synthetic tool and its lossless
  reducer are fixtures, not product changes. All other wire fields remain
  unchanged. The lowest App-selectable effort is `low`: the registry also has
  diagnostic `none`, but Research rejects it as `effort_required`.
- Native-SDK fake HTTP checks establish full synthetic tool delivery in both
  subscription transports. Official transport retains compaction in the next
  input. Legacy transport drops it; this known limitation is recorded, not
  repaired or presented as working compaction continuation.
- The single live subscription attempt stopped on an expired-token 401.
  No retry, API fallback, env key, alternative credential, or model switch was
  used. It did not validate parameter acceptance or compaction. The diagnostic
  script then collided while saving the same error twice; its partial evidence
  is retained and explicitly marked incomplete. No repeat call repairs that
  evidence. A further attempt requires user authorization after normal App
  credential renewal. OpenAI capability flags remain unchanged, not abandoned.
- Anthropic billing now includes only `compaction` iterations in addition to
  the top-level message usage: input, output, cache creation and cache read.
  Message iterations are not counted again. Absent/empty iterations preserve
  the previous numbers; one HTTP response remains one turn. The cumulative
  summary records `compaction_count` and persists through Research completion.
  `last_input_tokens` continues to use the top-level, non-compaction input for
  current-context thresholds. Existing estimation rates are unchanged; the
  earlier live metadata can be replayed offline without another model call.

Detailed evidence is in `provider-sdk-d-v3-20261114` outside the repository;
private provider errors are excluded from the delivery archive.

### D-3 Channel Acceptance Candidate (2026-11-14)

This section supersedes the earlier proposed live limits and expired-login
result above. Authorized sessions used eight turns and a 1,800-second watchdog,
with one retry permitted only for 429/529/connection interruption after 60
seconds. None needed a retry. No OpenAI API key or `.env` was used. The new
ChatGPT login was selected in script memory; activation was unchanged.

- Luna low, official ChatGPT subscription: three HTTP 200 responses, two
  compaction responses, successful post-compaction request and final marker.
  Research calculates the threshold and passes it in `LLMRequest`; the official
  driver sends `context_management` only when the request contains a threshold,
  retaining `stream=True`, `store=False`, encrypted reasoning and full history.
  `server_compaction` retains unset/explicit-on/explicit-off semantics; the
  ratio remains configurable and the minimum is 1,000 tokens. Unset enables
  only verified model/channel pairs. Explicit-on for an unverified pair fails
  before inference; explicit-off omits the parameter. Legacy grants are
  unchanged and never send this setting, even when explicitly enabled.
  The subscription basis is 272,000 tokens (default 0.7 gives 190,400), from
  local Codex `models_cache.json`, checked 2026-11-14. The larger 872,000 maximum
  is not used. API context capacity remains 1,050,000. Calibration, Settings
  canaries and other non-Research calls do not read Research compaction policy.
- Registry `supports_compaction` continues to mean verified API-key support.
  `subscription_compaction_auth_modes` separately records verified subscription
  support. Only exact `gpt-6-luna`/`chatgpt_oauth` is enabled, and only the official
  transport consumes it. Similar model names do not inherit verification.
  OpenAI API compaction remains unverified. This does not produce portable
  App-owned summaries.
- Fable 5.2 API high: three HTTP 200 responses, two complete synthetic tool
  results, two compactions, continuation and final marker. Billable usage is
  121,118 input / 958 output / 5,261 cache-write / 17,120 cache-read tokens,
  estimated USD 1.063298 using existing registry rates. Thinking appeared only
  in the final response; real signed-thinking return was not exercised. Native
  SDK/fake-wire preflight covers unchanged return. The reviewer accepted this
  evidence without an additional live call; the user forwarded that ruling.
- Fable 5.2 subscription high: one tool round trip, exact model, final marker,
  two turns, and normal query close. The immediate snapshot still saw one child;
  after worker exit no process remained in the owned session directory. An
  offline probe demonstrates deferred SDK generator cleanup on the next event
  loop iteration, but does not prove the exact cause of the live snapshot.
- Reviewer (Fable 5.2) accepted all three sessions on 2026-11-14. The API thinking
  replay gap is covered by the independently verified append-only contract;
  subscription cleanup was accepted as deferred SDK close. No further model
  calls are needed and no cleanup EIR was opened. Original harness flags and
  observations remain unchanged in the evidence.
- This v2 candidate admits both Fable 5.2 channels and removes the unnecessary
  `allowed_auth_modes` restriction. Ordinary card, Settings and calibration
  admission no longer requires an auth hint. The temporary Research-only
  admission helper was removed. Fable 5.1 is retired for new execution and kept
  for history; saved routes are not rewritten or silently substituted.
- Retirement also precedes channel-verification errors. Reading a saved retired
  route retains its model ID and returns `model_retired`; Settings leaves its
  selector unset but displays the existing retired-model explanation. This is
  a read/display correction, not a route migration or an execution exception.

Evidence: `provider-acceptance-20261114` outside the repository. D0/D-1/D-2 are
committed; D-3 awaits review. No merge, deployment or SA live acceptance follows
automatically. This delivery uses the user's reduced verification process:
one final whole-tree run, affected tests in development, at most five safety
mutations, load sampling only for timing failures, patch/tree/brief review/raw
logs. It does not create a new full-source seal or manifest.

## Follow-up Items

- EIR-010 through EIR-020 remain open; EIR-012 and EIR-019 block deployment.
- I must isolate unknown image publication to the affected batch while retaining
  deadline/root/receipt/hash protections and explicit safe recovery.
- E updates all four SA adapter identities, receipts, exact 5.2 behavior and
  output budgets; only then run authorized App-owned SA functional acceptance.
- Portable App-owned summaries, segmented summarization of over-limit inputs,
  and provider/model switching are separate work. Opaque provider compaction
  items are not portable summaries and this change does not claim otherwise.
- A Settings compaction toggle/threshold editor remains separate. Existing
  Fable 5.1 selections require explicit user selection of a current model.
- Claude subscription long-context compaction remains unverified and unwired;
  OpenAI API compaction remains unverified. Neither is inferred from the
  successful official ChatGPT subscription test.

### Isolated App Acceptance And Merge Order (2026-11-14)

D-3 v2 review and commit precede user-operated App acceptance. D can then enter
master first, but only after the user explicitly approves in the conversation.
Use a fast-forward if master is unchanged; do not rewrite any commit. SA later
merges that master through a merge commit, preserving A/B/C, before E and its
separate copy-conversion and extension acceptance. Push remains user-operated.

The external `provider-d3-v2-20261114` acceptance package launches the existing
Electron App from this worktree, using a private HOME, config, locks and SQLite
backups. During snapshotting only, the source data directory is writable at the
mount layer so SQLite can create missing WAL/SHM sidecars. Each source connection
uses `mode=ro` and `query_only`; `backup(pages=-1)` copies in a single step and
the destination passes `quick_check`. Database content is not written. This is
not a live file copy or `immutable=1`. All other paths remain read-only, and the
App execution sandbox keeps formal data read-only. No credential columns are
selected, printed or exported. Tokens
stay in the system keyring; normal refresh is shared with the daily App, so the
user must activate the new ChatGPT login before snapshotting and avoid parallel
daily Research. No native host registration or extension is changed. The
desktop shell's connection file goes only into the private session.

There is no D database schema migration. New Research usage summaries add the
optional `compaction_count` JSON value and corrected compaction token totals;
old summaries remain readable and are not recomputed. Saved route IDs remain
unchanged. Newly copied databases may undergo the same pre-existing startup
reconciliation as the daily App, but only inside the copies.

The launcher is not a deployment tool. It requires the reviewed clean commit,
uses an ephemeral loopback API port, disables scheduling, and blocks IBKR at
its client transport. It does not copy local YAML or token files, read `.env`,
select credentials or send inference. No large historical files are shared;
only the five database copies are supplied. This does not validate local-YAML
overrides or external history files. Keep private failure logs out of Git and
review artifacts. Delete the session explicitly after acceptance; stale or
failed sessions retain the same guarded cleanup command.
