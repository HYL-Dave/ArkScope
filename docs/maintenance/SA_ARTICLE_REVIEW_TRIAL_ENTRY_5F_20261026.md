# SA Article Review Trial Entry 5F Receipt

Date: 2026-10-26.
Baseline: `89536e04e7f41575d44a22a0e49ef5c2252fea9a`.
Status: offline implementation and verification complete; stopped for Opus review.
The containing commit is the candidate; its Git tree is obtained with
`git rev-parse HEAD^{tree}`. The trial runtime identity hashes Python source,
not the Git tree:
`d814d55096eefd924d050d9fa47695a0130ec88e8370ccd14da74875a17a85b0`.

## Authorization and Limits

This round implements the user's Round 5F instructions only. No model requests,
real provider CLI execution (including version probes), login, token update,
production DB/Settings access, gold-directory read, operator-script edit, draft
regeneration, authorization issuance, merge, push, or old-evidence cleanup.
Tests use synthetic credentials, HTTP MockTransport, and an explicitly synthetic
Python CLI fixture. Browser tests use disposable fixture profiles.

The full-run wrapper invokes the unchanged `tests/offline_runner.py` with a
loopback-only network namespace, isolated data paths, and an additional audit
hook rejecting real provider CLI version probes too. No retry was added and no
canonical validator or prompt was relaxed.

## Changes

- SIWC retains complete `response.output_item.done` items with exact integer,
  unique, contiguous indices from zero. Empty/null terminal output uses those
  items; populated terminal output must agree exactly, including extra fields.
  Delta text is never assembled into an output. Byte, secret, timeout, and
  cleanup guards remain active.
- Installed OpenAI SDK 3.26.1 rejects terminal null before consumer code.
  A per-owned-client parsing hook copies only explicit terminal null to an
  empty list and checks raw done indices before unchanged strict SDK parsing.
  Missing/wrong-shaped output and coercible non-integer indices still fail.
  No global SDK patch or fallback response parser.
- Claude owns `InternalClient.process_query()` in one shielded task, joins
  cancellation, closes the generator before the child, and verifies reaping.
  Failed cleanup records exactly which of stream/child/reap failed.
- Safe diagnostics carry fixed details through existing executor, reader,
  trial ledger, and matrix projection paths; those paths already call the shared
  `failure_dict` and need no runtime edits. Public error codes are unchanged.
  Typed API status is kept; provider prose is matched in memory only.
- Anthropic projection deduplicates exactly identical converted branches and
  encodes optional nullable/default-null properties by omission. Canonical null
  remains valid locally. Unsupported or oversized projected schemas fail with
  `review_controls_unsupported`.
- Pixel rubric v3 checks negation only in the sentence containing both the
  accepted number and metric prefix. Decimal/thousands punctuation is retained.
  Other-claim contradictory-number rejection remains unchanged.

## Version and Fixture Changes

| Identity | Before | After |
| --- | --- | --- |
| OpenAI API adapter | 2 | 3 |
| Anthropic API adapter | 2 | 3 |
| ChatGPT SIWC adapter | 3 | 4 |
| Claude SDK adapter | 2 | 3 |
| Wire schema | 1 | 2 |
| Pixel rubric / ProbePins | 2 | 3 |

Adapter and wire versions enter generation/request identity. Old pairings,
generations and receipts are rejected. Canonical PROMPT/SCHEMA/VALIDATOR
versions remain unchanged; no data migration.

Only directly affected fixtures were changed: exact version/generation pins,
pixel rubric pins, real-shape Claude frames and query injection sites, and
expected bounded failure details/cleanup tuples. Earlier positive/negative
cases remain; node-level accounting is below.

Pixel rubric SHA-256:
`6bc0d0adaeaad6b3cfa51419e7838447a3e34979e9af10ef7ec5eddf773f3e53`.
Image SHA-256 (unchanged):
`9204a9a79215fb64bd92821598d6c87acf1d400136c5062f467c59aff4b8fbba`.
Decoded pixels (unchanged):
`c03064ebbacff6364b1f894111299b87ac8af881f16ec7a433b73d4ffef195b3`.

## File Inventory

Runtime files:
`src/auth_drivers/article_review_anthropic_api.py`,
`src/auth_drivers/article_review_chatgpt.py`,
`src/auth_drivers/article_review_claude.py`,
`src/auth_drivers/article_review_openai_api.py`,
`src/auth_drivers/chatgpt_official_transport.py`,
`src/sa/article_review_failures.py`, `src/sa/article_review_route.py`,
`src/sa/article_review_transport.py`, `src/sa/article_review_wire_schema.py`.

Development probe files:
`tools/dev/sa_review_trial/contracts.py`,
`tools/dev/sa_review_trial/fixtures/pixel-rubric.json`,
`tools/dev/sa_review_trial/synthetic.py`, `tools/dev/sa_review_trial/README.md`.

New tests/fixture:
`tests/fixtures/claude_review_cli.py`,
`tests/test_sa_article_review_claude_diagnostics.py`,
`tests/test_sa_article_review_claude_sdk_cleanup.py`,
`tests/test_sa_article_review_failure_details.py`,
`tests/test_sa_article_review_schema_complexity.py`,
`tests/test_sa_article_review_trial_pixel_v3.py`.

Updated tests (all under `tests/`, prefix `test_sa_article_review_`):
`chatgpt_sse.py`, `claude.py`, `execution_budget.py`, `failures.py`, `route.py`,
`siwc_route.py`, `trial_draft.py`, `trial_parity.py`, `trial_pixel_flow.py`,
`trial_pixel_v2.py`, `wire_http.py`, `wire_schema.py`, `workflow.py`.

This receipt describes the 5F rubric. For the current pixel probe and its limits, see the [trial README](../../tools/dev/sa_review_trial/README.md#round-5e-minimal-protocol-probe).

## Schema Inventory

A = dossier; B = comparison. Raw counts include definition bodies once.
Expanded counts follow every reference occurrence without materializing the
expanded DAG. One array item schema is counted, not its maxItems multiplier.
Both raw and expanded counts are checked; references/unions do not add nesting,
while object and array containers do.

| Channel | Stage | Raw unions | Expanded unions | Raw optional | Expanded optional |
| --- | --- | ---: | ---: | ---: | ---: |
| openai_api | A | 1 | 1 | 0 | 0 |
| openai_api | B | 14 | 22 | 0 | 0 |
| chatgpt | A | 1 | 1 | 0 | 0 |
| chatgpt | B | 14 | 22 | 0 | 0 |
| anthropic_api | A | 1 | 1 | 0 | 0 |
| anthropic_api | B | 12 | 16 | 5 | 11 |
| claude | A | 1 | 1 | 0 | 0 |
| claude | B | 12 | 16 | 5 | 11 |

**User clarification, 2026-10-26:** accept 16, preserving the two distinct
supported target-key patterns. The original estimate of 13 assumed those
branches were identical strings; in the actual canonical/wire schemas they
have different supported regex constraints. The approved generic rules reduce
22 to 16. No field-name exception or pattern deletion was introduced.

Anthropic's explicit caps are 16 unions and 24 optional properties; the current
B projection has no remaining union headroom. OpenAI caps checked are 5000
properties, nesting 10, enums 1000, total schema strings 120000, and a 15000
string-character bound for enums with more than 250 values. Current OpenAI B
expanded metrics are 157 properties, depth 8, 81 enum values and 2615 characters.

Documentation was checked 2026-10-26:
[OpenAI structured outputs](https://developers.openai.com/api/docs/guides/structured-outputs),
[Anthropic structured outputs](https://platform.claude.com/docs/en/build-with-claude/structured-outputs).
Reference multiplicity is not specified, so expanded admission is conservative.
Anthropic also documents internal grammar limits; passing these offline bounds
does not prove live compiler acceptance.

## Claude Cleanup Root Cause and Static Evidence

The installed SDK 0.2.165 public query wrapper iterates an inner generator without
explicitly closing it on early exit. Garbage-collection finalization can race
the adapter's separate child close. The observed loser reads
`_process.returncode` after the other close clears `_process`, producing
AttributeError at subprocess_cli.py lines 1030/1054. This was reproduced with the
real installed SDK and a fake CLI, including the requested early-abort
`review_cleanup_failed`. It is not proof that this was the only cause of the
earlier live failure, whose discarded diagnostics remain unavailable.

The fix closes the directly owned SDK inner iterator before closing its child.
A shared cancellation signal prevents a timeout from cancelling that unwind
again. The caller waits for owned cleanup despite repeated cancellation.
Existing per-close 20-second bounds remain; reaping has a five-second bound.
Fallback termination acts only on the captured owned process. Tests assert
closed stream, child returncode, waitpid completion and no leftover tasks.
An underlying HTTP/validation diagnosis is retained if cleanup also fails.

Static inspection only, all paths relative to installed `claude_agent_sdk/`:

| File | SHA-256 | Evidence |
| --- | --- | --- |
| `query.py` | `5528bc5bc57992f833f7a1056d1e2847eb71b070766764c84365c2e49a05162e` | lines 126-133, public wrapper |
| `_internal/client.py` | `cbc59cdb774a28781245a0cb676543d1914e061657a1e99ec7574143f309948a` | lines 54-70 inner close; 190-211 parse/yield/finally |
| `_internal/query.py` | `0562517de949f4431177f204fe84cda3265f495d0eb0a949b9ced96cc5bd8276` | lines 365-375 detached tasks; 1149-1207 close |
| `_internal/transport/subprocess_cli.py` | `23c0b35acfcff5426255f1f17433e66fc7f8f6d5b8f339e93e085233c569e11c` | lines 779-793 --json-schema; 962-1061 close |
| `_internal/message_parser.py` | `febb1aee19e47e03433d89cd4b1f8c5636950e206df77e4f4ca2738b0c900393` | lines 96-144 user tool result; 308-340 typed result |
| `types.py` | `b1054473280782ab57b2b0690a49a820a2f97dbd2eb6b2ff1bbd3e6205b71bdb` | lines 1340-1377 ResultMessage |
| `_bundled/claude` | `27122ca7b624f537546fbef35b80c66370d974ff258f3d9b10ac50bb8771f262` | static embedded version 2.1.294; never executed |

CLI byte offsets: 222208000 for --json-schema construction; 210421700 for
StructuredOutput tool/input/result; 220188500 for user-frame projection;
221120900 for final result; 205852700 for result schemas; 205717050 for
terminal-reason enum. The fake child receives real SDK-built arguments and
control initialization, then emits init, StructuredOutput tool_use, matching
tool_result and a final result using the wire `modelUsage` spelling.
Only this internal structured-output tool is recognized, never an arbitrary
tool execution. Full lengths/offsets and hashes remain in the local evidence.

The [Agent SDK documentation](https://code.claude.com/docs/en/agent-sdk/structured-outputs)
corroborates the structured-output contract, not a successful live invocation.
SDK-private dependencies are pinned and must be re-reviewed on upgrades.

## Diagnostics

`ReviewFailure.detail` has 137 fixed literals, listed below.
Cleanup steps are a unique ordered tuple from `stream`, `child`, `reap`.
Provider type/code/param retain their bounded identifier rules. All projected
diagnostics pass OutputGuard again on storage/read/report boundaries.

Provider messages are inspected only as decoded error-JSON strings in memory,
bounded to 16384 characters and matched by constant regex rules into the five
schema/other codes. No messages, headers, URLs, result prose or arbitrary
exception repr are stored. Sanitized public exceptions are raised outside the
handlers so raw provider exceptions do not remain in __context__/__cause__.
Real SDK HTTP canary tests cover repr, traceback, logs, stdout and stderr.

Claude precedence is first failed contract: serialization/init/auth/model;
session/permission/origin; typed HTTP status; usage; subtype/error/terminal;
stop reason; canonical output. A diagnosis does not imply unchecked later
fields were absent. Unknown result field values map to the fixed checkpoint.
Successful existing budget/refusal/incomplete statuses are not relabeled.

```text
schema_limit_union
schema_limit_optional
schema_too_complex
schema_unsupported
other
response_object
model_mismatch
response_status
response_terminal_conflict
sdk_response_validation
usage_invalid
usage_over_limit
output_shape
reasoning_item
message_shape
message_annotations
message_content_type
message_text_type
unexpected_item_type
output_bytes
message_count
json_duplicate_key
json_nonfinite
json_invalid
json_object
json_bytes
canonical_schema
canonical_model
output_secret
anthropic_response_object
anthropic_stop_reason
anthropic_content_shape
anthropic_tool_shape
anthropic_text_order
anthropic_thinking_order
anthropic_item_type
anthropic_tool_missing
anthropic_refusal_tool
anthropic_server_tool
chatgpt_envelope
chatgpt_usage_limit
chatgpt_output_bytes
chatgpt_output_secret
transport_provenance
transport_bytes
transport_secret
result_json_object
result_json_bytes
result_status
claude_api_error
claude_model_mismatch
claude_stream_end
claude_message_bytes
claude_message_encoding
claude_stream_bytes
claude_system_sequence
claude_init_tools
claude_init_mcp
claude_init_session
claude_before_init
claude_assistant_parent
claude_assistant_error
claude_structured_tool
claude_unexpected_tool
claude_assistant_block
claude_user_origin
claude_user_content
claude_tool_result
claude_message_type
claude_result_session
claude_result_permission_denials
claude_result_deferred_tool
claude_result_origin
claude_result_api_status
claude_result_turns
claude_usage_provider
claude_usage_web_search
claude_result_subtype
claude_result_error
claude_result_errors
claude_result_terminal_reason
claude_result_stop_reason
claude_result_text
claude_result_text_bytes
claude_output_schema
claude_output_bytes
claude_envelope_bytes
claude_envelope_secret
claude_final_bytes
claude_final_secret
claude_usage_shape
claude_final_schema
claude_final_model
claude_subtype_execution_error
claude_subtype_max_turns
claude_subtype_structured_output_retries
claude_subtype_budget_error
claude_terminal_max_turns
claude_terminal_aborted_streaming
claude_terminal_aborted_tools
claude_terminal_budget_exhausted
claude_stop_sequence
claude_stop_pause_turn
claude_stop_tool_deferred
claude_terminal_structured_output_retry_exhausted
claude_terminal_blocking_limit
claude_terminal_rapid_refill_breaker
claude_terminal_prompt_too_long
claude_terminal_image_error
claude_terminal_model_error
claude_terminal_api_error
claude_terminal_malformed_tool_use_exhausted
claude_terminal_stop_hook_prevented
claude_terminal_hook_stopped
claude_terminal_tool_deferred
claude_terminal_background_requested
claude_terminal_tool_deferred_unavailable
claude_terminal_turn_setup_failed
siwc_output_validation
siwc_value_bytes
siwc_envelope_bytes
siwc_tree_bytes
siwc_tree_depth
siwc_tree_type
siwc_secret_echo
siwc_delta_type
siwc_visible_bytes
siwc_terminal_duplicate
siwc_terminal_type
siwc_terminal_status
siwc_terminal_missing
siwc_done_index
siwc_done_duplicate
siwc_done_gap
siwc_done_count
siwc_done_after_terminal
siwc_done_mismatch
```

## Verification

Local evidence is under
`.superpowers/sdd/sa-trial-entry-5f-20261026/`, retained and not committed.

- SIWC: initial red 27 failures; strict raw-index red 4 failures; final 86 pass.
- Claude: early-abort real-SDK/fake-CLI red; diagnostic red 83 failures;
  final owned suite 233 pass; forced cleanup/cancellation/reap paths covered.
- Schema: initial projection and complexity red; final 111 schema and 26
  real-HTTP wire tests pass; exact distinct supported patterns retained.
- Pixel: 32 failures before the change; all 42 new v3 and 70 retained v2 pass.
- Shared details: initial 13 failures; SDK parser detail red 2 failures.
- Integration: 162 passed; SQL guard/hygiene/deployment gates: 463 passed.
  After the README/receipt edits, the same gates passed again: 463 passed in
  135.30 seconds, `gates-docs-final.{log,xml}`.
- AST audit: all 116 explicit invalid/limit raise checkpoints have fixed details;
  `detail-checkpoints.json` records their file/line mapping.
- Intermediate cross-agent version/admission/injection failures are preserved,
  not represented as final checkpoint results.
- An independent read-only review found no confirmed blocking defect.
- Full backend: **21221 passed, 193 failed, 5 errors, 11 skipped**, 21430 nodes
  across all 659 test files and 17 shards; summed test duration 3917.84 seconds.
  The raw run exits 1, not green. Source/test inventory remained unchanged.
- Compared with the retained 5E full run and the fresh strict-wrapper baseline
  subsets below: no new failed nodes, no unexplained missing nodes, no new skips,
  and no failure/error status differences. This is not a claim of live acceptance.
- Net **299 new nodes, all passing**. Raw added/missing counts are 307/8 because
  eight existing channel/stage parameter IDs contain the upgraded adapter version.
  All eight replacements pass. `node-accounting.json` maps each old ID to its
  replacement; no test was removed or hidden.

The stricter no-real-CLI wrapper also blocks version-only probes that the older
offline runner allowed. Fresh tests of an archived `89536e04` source snapshot
under the same restriction reproduce **186 failed, 700 passed** across ten files:

| Baseline subset | Passed | Failed |
| --- | ---: | ---: |
| CLI/runtime/card authority, four files | 85 | 48 |
| Research-output events/lifetimes, two files | 247 | 118 |
| Subscription output/runtime binding/tool channels, three files | 300 | 12 |
| SEC trace, one file | 68 | 8 |

All 186 failed nodes match the candidate. Two already failed in 5E; the other
184 depend on real CLI version checks now forbidden by the user's instruction.
The remaining seven failures and five errors are the same installed-Firefox
environment cases in the retained local 5E full run (21106 passed, 9 failed,
5 errors, 11 skipped). They fail starting the installed browser/driver inside
the network namespace. Thus all 198 candidate nonpassing nodes have matching
baseline evidence. No real version probe was allowed to turn them green.
These counts must not be compared directly with Opus's two-failure headline
without accounting for the different execution restrictions. The fresh 886-node
targeted baseline is not presented as a new full-baseline run.

New nodes by test-module suffix (all `test_sa_article_review_`):

| Module | New passing nodes |
| --- | ---: |
| `chatgpt_sse` | 56 |
| `claude` | 7 |
| `claude_diagnostics` | 92 |
| `claude_sdk_cleanup` | 6 |
| `failure_details` | 15 |
| `failures` | 1 |
| `schema_complexity` | 50 |
| `siwc_route` | 4 |
| `trial_pixel_v3` | 42 |
| `wire_schema` | 26 |

Offline interpreter: `~/.virtualenvs/llm_app/bin/python`.
The full command runs `full.py` with `ARKSCOPE_CHECKPOINT_OUTPUT` set to the
evidence directory's `final/`; each shard invokes `check.py`, which launches the
unchanged `tests/offline_runner.py` through the stricter wrapper. The 659 test
files run in 17 sequential shards; source/test hashes are asserted unchanged
before and after each shard. No file is silently dropped when a shard fails.

| Local verification helper | SHA-256 |
| --- | --- |
| `check.py` | `14dcf8a5966896f69ebc2edf461b5e0c44f69145d7c6897296f07697f6ffbe7e` |
| `strict_offline.py` | `acfaa1ff6ec4db24698e957a3c79e59c9e437872c5e42937db628d72a66a04ef` |
| `full.py` | `3f7e2ac147bab3690b24ebe52e7879f46ff5ab9b2e21d95ae96218fd587dd65e` |
| `accounting.py` | `8ff208d70042e2aed6aec4662307c073bad7980fa113db697b7884ad29f29dba` |

Evidence SHA-256:

| Artifact | SHA-256 |
| --- | --- |
| `final/full-inventory.json` | `afc81ec94c9f112cf89504cd4921e9b99600e3bdf16b1396d0c8dba794041d17` |
| `final/full-result.json` | `379b052bb1ad0372bf8b56963dda1aeba2895a9729c3cbaae50217656dcbd0a0` |
| `node-accounting.json` | `776ec624535d6f2a896ca04e4ab3122b696eb90deb98425a7c80d8af2bbcc8cf` |

Baseline evidence: `baseline-checks/baseline-cli-final.{log,xml}` and
`baseline-checks/baseline-research-ready-final.{log,xml}`,
`baseline-checks/baseline-subscriptions-final.{log,xml}` and
`baseline-checks/baseline-sec-trace-final.{log,xml}`. The initial
snapshot lacked builtin resources, then two documentation prerequisites;
their collection/document failures are retained in earlier logs. The exact
baseline dependencies were extracted from Git, not replaced with candidate
code. Existing source/tests/tools archive SHA-256:
`9965319c753a0a8c0b555800b1e91f9651e5231a74b97bdc6ca6dcf353d6ca9c`.
The research-output subset also needed the baseline `data_sources` Python
package. A broad archive hit an unavailable git-crypt smudge for a Markdown
file and stopped; no unlock or key inspection was attempted. Only unfiltered
Python paths were subsequently extracted. The earlier incomplete-snapshot
results remain evidence, not the accepted baseline comparison.

## Unchanged Pins

Byte diff against baseline is empty for all five deployment files and both
prompt-containing files.

| File | SHA-256 |
| --- | --- |
| `src/sa_capture_store.py` | `3e345021d81416a964d05ad51eba2e4d53b4942e0dd0f8b8de2a8d647e4b6a79` |
| `src/sa_native_host.py` | `83342ce7062fe3bb856d0caaa5e959ce45eb005b6593fba73493958663aadf64` |
| `src/sa/capture_deployment.py` | `108ba426f03332287a4d2404ec75a44e39a32dcf15ed277d644751363eac07f3` |
| `src/sa/article_review_schema.py` | `3198b87a1a5621b05955d93ec291fc33990cf2e8d2f0411e41f0192dd66e6d16` |
| `src/sa/holding_period_store.py` | `e4a16c460918a7ba3dd60f4ca20b35688ec495489200d84aaf3d8a002e3b3866` |
| `src/sa/article_review_dossiers.py` | `b059d7b66b7a4757e4502d73b9122b2dcd9febc20e8ec6e3896885f2b0a49dfd` |
| `src/sa/article_review_decisions.py` | `930d5b861ec013ae716baf46566f53195f7f1f41c7b64a7536e10f06f5af6d79` |

Reading prompt text: `a8c505294573957e0d6338c0f6f97df9c901872cb315b910dc7e3d93c3fd999b`.
Comparison prompt text: `33a3f6e9b44ec63655155b890b2106820f54dd594eb1f8f3ae8cddb574535acc`.

## Remaining Limits and Stop

Pixel v3 is only a narrow reading probe, not general semantic/model-quality
certification. Negation in another sentence that refutes the number without
repeating both number and metric is not detected; this is documented and tested.
Other-claim dates/axes can still trigger the unchanged conservative conflict rule.

The five live failures are not claimed fixed by live evidence. This round
establishes offline reproductions, protocol handling and useful safe diagnoses.
All four channels must be reaccepted after Opus review, regenerated drafts and
private scripts, and separate user authorization. Earlier probe successes do
not qualify the changed adapters. No draft or live call is produced here.
