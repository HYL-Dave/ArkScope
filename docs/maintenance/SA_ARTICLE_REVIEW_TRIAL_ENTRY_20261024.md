# Article Review Round 5A: Development Trial Entry

Status: offline checkpoint complete for Opus review, with known baseline
failures retained. No live or product authorization.
Base: `a36dea287b1d873bb8f7ff89e73345dc3a4b2863` on
`feat/sa-article-review-foundations-20261019`.

This round implements the user's October 24 trial-entry ruling. It does not
authorize a synthetic/live model call, release the real-data phase, admit a
product route, or deploy anything. No real grant was issued. There were no
provider calls, image downloads, production database accesses, account changes,
Settings changes, login/registration operations, merge or push. The sealed-answer
directory and execution manifest were not read. All accounts, inputs, grants,
responses and image pixels used in tests are disposable synthetic fixtures.

The earlier blocked preflight receipt is included unchanged as
`SA_ARTICLE_REVIEW_TRIAL_RUN_20261024.md`. The sanitized design and implementation
plan accompany this receipt; real account IDs and aliases are not in these docs.

## Implementation

- `tools/dev/sa_review_trial/contracts.py`: exact eight-row model/effort/channel
  matrix; task admission; typed phase/approval reference; code, pairing,
  builder/validator/input, quota and expiry binding. Claude SDK limits retain
  the approved per-stage Sonnet USD 1 and Haiku USD 0.2 values. No price defaults
  or live account bindings are invented.
- `ledger.py`: explicit new private directory, instance-bound ledger, separate
  process/session locks, atomic replacement and fsync. Opening never initializes
  missing state. A grant ID cannot be reissued or transplanted into a new ledger.
- `controller.py`: explicit account resolution through existing authentication;
  no Settings/active-account substitution; task override presence recorded
  without values. Every adapter gate rereads account revision and code identity.
  Synthetic A/B each permit one durable attempt; B consumes validated A evidence.
  Requests pass through the original transport wrapper and four adapters.
- Attempts/reservations are persisted before dispatch. Known input/output usage
  replaces its reservation; unknown dimensions keep the complete reservation.
  Images/reasoning use existing adapter-normalized accounting without adding
  OpenAI reasoning tokens twice. Budget exhaustion pauses without resetting;
  top-ups are typed, approved, append-only and uniquely identified. Three
  consecutive failures stop that row, with durable dispatch ordering.
- Closed grants never reopen. Expiry, code changes, cancellation, over-reservation
  and crash recovery close the grant. Context exit closes unused authority too,
  except an explicitly preserved budget pause. Both cross-process sessions and
  same-runner concurrent preflight/dispatch are rejected.
- `stages.py` calls the unchanged production builders and source-bound validators
  on prepared inputs. It has no acquisition, production DB, apply or promotion
  workflow. Source validation alone does not grant a semantic pixel-probe pass.
- Successful synthetic evidence is private. `private_capability_receipt` writes
  no App admission source; a separate user decision and new grant remain required
  for real data. Even a row carrying private live evidence is constructed with
  fixture-only product admission and still needs its scoped in-memory authority.

Input/output ceilings remain independent. Freeze the approved formula, twice
estimated usage plus one existing reservation, before actual trial execution.
Claude's token assurance stays APPROXIMATE, not a strict total-token cap. API
USD usage may be unknown; it is not a working dollar-budget guard.

## Shared Runtime And Reverse References

Only four shared Python files change. No public product resolver parameter or
selection rule changes; inactive accounts cannot alter ordinary resolution.
The default implementation of `DispatchAdmission` rejects every request. Its
route attribute is private/nonserialized. Product code never imports development
code; API, MCP, UI and CLI receive no trial endpoint or activation option.

| Shared file | Change | Direct consumers considered |
| --- | --- | --- |
| `src/sa/article_review_route.py` | Extract existing row-to-binding implementation; add explicit binding helper and typed in-process admission/controls checks | Four review adapters; review transport, budget, batches, executor, promotion; official ChatGPT transport and subscription facade |
| `src/auth_drivers/claude_agent_sdk_runtime.py` | Default-closed controls gate accepts only the same typed authority | Claude review adapter, SDK driver, model discovery, lifecycle web driver, subscription facade |
| `src/auth_drivers/article_review_claude.py` | Thread scoped controls authority through both existing checks | Subscription facade and existing review transport construction |
| `src/auth_drivers/subscription_structured_output.py` | Forward that authority only for the review-specific Claude path | ChatGPT/Claude review, official transport/probes, Claude probe/lifecycle, card synthesis, model canary, translation failures, analysis-card API |

Claude had two additional prepared-only control gates beyond its fixture/live
receipt check. Leaving either unconditional would make its trial unusable. Both
now use the same per-dispatch authority, without widening the normal supported
parameter declaration, creating a setting, or changing CLI/provider mappings.
Ordinary calls still fail before creating the CLI. This is the reason the small
shared change spans four files rather than only the route module.

Tested shared-source SHA-256:

| File | SHA-256 |
| --- | --- |
| `article_review_route.py` | `72ef6e39bab7cdcca89d50024fa2f3d340657eb764f7da25bac4b5f94f007119` |
| `article_review_claude.py` | `793a96655db4c3788b861d5500cad5a02d8af5908c9c6e643ec7327c12ed6769` |
| `claude_agent_sdk_runtime.py` | `6cdd5379e42b4db027288fe17cbb9383ce5ebee116b2f0e464463ad069829e07` |
| `subscription_structured_output.py` | `b646491d6bac9b5a6bc6c1b137cad97496568ea50898a33a481d74fcec7d41ce` |

## Acceptance Evidence

| Design requirement | Offline evidence |
| --- | --- |
| 1. Eight exact pairings without global changes | Eight parametrized resolution cases with a different active fixture account and hostile task overrides; substituted model/effort/channel rejected |
| 2. Missing/wrong/expired/closed/duplicate/concurrent authorization denied | Typed default denial, independent phase/reference/hash checks, wrong ledger, input/code/account revision changes, expiry, terminal closure and both process/thread exclusion |
| 3. Once-only attempts and persistent usage | A replay denied, failure blocks B, unknown usage reserved, reload/reissue denied, crashed running grant closes without resetting charged usage |
| 4. Same pipeline and product behavior | Four-channel byte comparison of canonical wire payload (including image bytes), controls and request SHA-256; actual production builder/validator comparison; unchanged resolver and ordinary fixture denial |
| 5. Evidence cannot open real/product flow | A/B evidence requires completed stages and pixel proof; private receipt leaves ordinary records fixture-only and closed grant still rejects |
| 6. Budget pause/top-up and secret hygiene | No call before separately approved top-up, audit retained, over-reservation interrupts, selected synthetic API/OAuth secrets absent from persisted results |

Four-channel parity uses real adapter code with fake SDK/facade boundaries.
Claude's ordinary prepared mapping remains explicitly fake-only in that parity
fixture, as in the pre-existing tests; it is not evidence of product admission.
A separate real-adapter/fake-CLI test exercises the new typed trial control path
and proves the ordinary runtime call still rejects. No real provider capability,
vision quality or judgment quality is claimed by these tests.

Persisted responses use the existing normalized `ModelResult`, not an added
HTTP/CLI transcript recorder. Where an existing adapter throws without returning
a result, raw output and actual usage are unavailable: retain the reservation
and report the normalized failure/unknown fields, never invent a transcript or
zero usage. The entry does not broaden retention of provider exception text.

Independent read-only review identified a concurrent-close overwrite and mutable
validator inputs. Three RED reproductions now pass: close during entry, close
before a budget-pause transaction, and changed caller inputs during the await.
The transaction rechecks status; validation uses the same snapshot as request
building. Two further RED/GREEN tests cover same-runner threaded reentry and
the three-failure row limit. Follow-up review found no further Important issue
in these fixes; it did not independently rerun the complete suite.

## Mutation Proofs

All 14 deliberate mutants failed their selected behavioral tests. Every restored
selection passed in a fresh offline process. These are actual RED/GREEN runs,
not merely tests asserted to cover a branch.

| Mutation | RED nodes | Restored nodes |
| --- | ---: | ---: |
| Reopen a closed grant | 1 | 1 |
| Remove consumed-attempt checks | 1 | 1 |
| Reset attempts/status when opening a ledger | 1 | 1 |
| Reclaim a crashed running grant | 1 | 1 |
| Add production import of development entry | 1 | 1 |
| Bypass dispatch gate: environment/config/Settings/DB flag/CLI/file | 6 | 6 |
| Ordinary fixture receipt treated as live | 1 | 1 |
| Alter trial request content | 4 | 4 |
| Open ordinary Claude controls gate | 1 | 1 |
| Remove entry transaction's close/state recheck | 1 | 1 |
| Remove budget-pause transaction's close/state recheck | 1 | 1 |
| Validate caller-mutated inputs | 1 | 1 |
| Ignore same-runner preflight lock denial | 1 | 1 |
| Remove three-consecutive-failure guard | 1 | 1 |

The six activation cases are six nodes under one dispatch-bypass mutant, not six
independent mutations. Source import detection is a structural tripwire, not
proof against arbitrary obfuscated Python execution or a substitute for release
artifact inspection.

## Verification Results

Evidence is local and untracked under
`.superpowers/sdd/sa-trial-entry-20261024/`. Runs use `tests/offline_runner.py`,
disposable fixture paths, an outer loopback-only network namespace, and existing
provider-CLI/formal-data audit guards. Full-suite fixture roots use `/var/tmp`.
All top-level `tests/test_*.py` are inventoried without exclusions, in sequential
40-file shards. Every shard checks unchanged Python hashes for src, development
entry and tests. Documentation may be finalized while the suite runs.

The comparison baseline is the retained Round 4 execution, not a fresh A/B rerun.
Its 1,116 recorded src/test Python hashes were compared against an in-memory Git
archive of `a36dea28`: no changed or missing files. Candidate inventory contains
641 test files and 1,125 frozen src/development/test Python files.

The pre-checkpoint new-file run passed 50 tests. The phase/reference and persisted
secret assertions were strengthened afterward; all 50 new nodes also pass in
the frozen full run's tenth shard. A separate final run passed all 456 nodes:
153 SQL guard, 176 repository hygiene, 3 suite hygiene, 74 deployment-block and
50 new trial tests. Staged/all-tracked hygiene and staged whitespace checks also
pass. Frontend files are unchanged and frontend gates are not claimed in this
round.

| Full backend evidence | Passed | Failed | Errors | Skipped |
| --- | ---: | ---: | ---: | ---: |
| Retained Round 4, source-identical to `a36dea28` | 20,642 | 9 | 5 | 11 |
| Fresh Round 5A candidate, all 641 files / 17 shards | 20,692 | 9 | 5 | 11 |

Exactly 50 new IDs pass. Candidate-only nonpassing IDs, missing IDs,
pass-to-nonpass, pass-to-skip, lost passing occurrences and fewer result
occurrences are all zero. Every shard's before/after Python inventory is
identical; there are no collection errors or excluded files. The full driver
returns exit 1 honestly for the retained failures; no replacement rerun is
substituted into these complete-run counts.

The unchanged 14 nonpassing IDs are two installed Codex CLI integration tests
blocked by the offline runner, plus 12 installed Firefox cases failing at
`/snap/bin/geckodriver` startup (7 failures, 5 setup errors). Their files are
`test_codex_app_server_runtime.py`, `test_sa_acquisition_browser.py`,
`test_sa_alpha_readiness_browser.py`, `test_sa_body_repair_browser.py`,
`test_sa_comment_acceptance.py` and `test_sa_midfill_upgrade_browser.py`.
These are the same retained environment/guard results, not a claim of an
all-green backend or a freshly executed baseline.

Evidence hashes (the files remain local/untracked):

| Artifact | SHA-256 |
| --- | --- |
| `full-inventory.json` | `40f140dc4292b51a4c3a0350f9b9d2c0d9e75c240fd1242df3379b49b1da9937` |
| `full-result.json` | `07956e9b4964d397a27073eda20ba83b895b8c3426ac49ec6fe4a1a73abb9757` |
| `backend-comparison.json` (includes every JUnit hash) | `7fbf66c7da9415a2560115d0d7543dd3f0df48bf67f2e8bcd72e31da34ff4f93` |
| `baseline-source-verification.json` | `b88bcb5d258b0b5c59b8f7a10ca9f389f2853a610d160f99df80b154d36b030e` |
| `mutations.json` | `320323edf3e700fb6890387a08fd087fe09fb4e839803825d49b4941c4aecaaa` |
| `final-guards.xml` | `1e0a2ad0f45165e4ff85ad0c7e88bfd59065bfad3905831ac5811299e4f548f0` |

## Unchanged Deployment And Prompt Pins

Both whole builder/validator modules are byte-identical to the base. No recorded
prompt/schema fixture or cache-key pin changes. Reading prompt/schema/validator
stay `1/1/1`; comparison stays `3/2/2`.

- Reading SYSTEM_PROMPT: `a8c505294573957e0d6338c0f6f97df9c901872cb315b910dc7e3d93c3fd999b`.
- Comparison SYSTEM_PROMPT: `33a3f6e9b44ec63655155b890b2106820f54dd594eb1f8f3ae8cddb574535acc`.

All six deployment pins have identical before/after hashes:

| Pin | SHA-256 |
| --- | --- |
| `src/sa_capture_store.py` | `3e345021d81416a964d05ad51eba2e4d53b4942e0dd0f8b8de2a8d647e4b6a79` |
| `src/sa_native_host.py` | `83342ce7062fe3bb856d0caaa5e959ce45eb005b6593fba73493958663aadf64` |
| `src/sa/capture_deployment.py` | `108ba426f03332287a4d2404ec75a44e39a32dcf15ed277d644751363eac07f3` |
| `src/sa/article_review_schema.py` | `3198b87a1a5621b05955d93ec291fc33990cf2e8d2f0411e41f0192dd66e6d16` |
| `src/sa/holding_period_store.py` | `e4a16c460918a7ba3dd60f4ca20b35688ec495489200d84aaf3d8a002e3b3866` |
| Deployment runbook's sole executable Python block | `1fafc9ac8ceba5b0885461cbfb5e864f06854b8a1387dda274d1df02aac283bd` |

## Boundaries And Handoff

EIR-008 is an open release prerequisite (identifier corrected in 5B; EIR-007
was already retired and must not be reused). The current desktop App starts source
`src.api`; this patch does not invent or claim completed package exclusion. Before
release, inspect the actual artifact: development entry absent, no activatable
special-admission path. Otherwise remove this entry and retain Git/audit history.
Closing grants or passing source tests alone does not satisfy release approval.

The operator, reviewed Python callbacks and private filesystem are trusted.
These checks are not a security sandbox against an actor who can rewrite code,
roll back the whole ledger or invoke low-level transports using an extracted
still-active in-process route. No such path is exposed by this controller or
the product. The reviewer noted that lower-level capability hardening would be
needed for a hostile in-process-code threat model; no such protection is claimed.

Stop for Opus review after the offline checkpoint and local commit. Only after
approval should the new revision, SDK/CLI/registration metadata, synthetic rubric,
inputs and numeric limits be frozen, then a real synthetic grant issued. Synthetic
completion closes that grant and stops for user review. Real-content execution
requires separate release and a distinct grant. No private receipt is installed
as product admission by this work.
