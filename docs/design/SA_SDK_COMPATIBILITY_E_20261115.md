# SDK Compatibility Policy and SA E-1

User ruling, 2026-11-15: a newer version alone must not prevent execution.
This supersedes exact runtime allowlists in the earlier admission documents.
Implementation is on the rehearsal branch; neither this document nor offline
tests authorize deployment, model calls or a production-data migration.

## Eligibility, Identity and Approval

`src/auth_drivers/sdk_compatibility.py` separates minimum support, recorded
verification and demonstrated incompatibilities. Version comparison uses PEP
440, not lexical ordering. The candidate baseline is:

| Package / bundled executable | Minimum | Recorded baseline |
| --- | --- | --- |
| openai | 3.50.0 | 3.50.0 |
| openai-agents | 0.24.0 | 0.24.0 |
| anthropic | 2.8.0 | 2.8.0 |
| claude-agent-sdk | 0.2.181 | 0.2.181 |
| bundled Claude CLI | 2.1.323 | 2.1.323 |
| openai-codex | 0.167.2 | 0.167.2 |

These floors describe this implementation's supported baseline, not a claim
that every older SDK is intrinsically unsafe. D's reviewed SDK contracts and
November 14 Research probes establish the baseline; E adds SA offline evidence.
The verification table is independent of the minimum table. Raising a minimum
does not automatically add a tested version. `requirements.txt` keeps exact
versions for reproducible installation; those pins are not runtime ceilings.

A newer unknown version, including a new major release, warns `sdk_unverified`
and remains eligible. A below-minimum or malformed version, known incompatible
version, missing required capability, inconsistent runtime identity or failed
security contract remains rejected. No fallback model, credential or channel is
chosen. Warnings are not approval and do not start a paid test.

Future-version regression tests simulate metadata while using the installed
baseline SDK with fake transport. They prove the eligibility policy and identity
handling, not compatibility of an uninstalled future SDK.

For an upgrade, run the affected real-SDK/fake-transport checks and final suite;
inspect changed SDK behavior and potential better interfaces, record exact
versions, results and date, then obtain review before updating verification.
A confirmed failure is recorded as a scoped incompatibility, not a blanket
rejection of every later version. Product-persisted verification management is
part of E-2 and is not implemented in E-1.

## SA Evidence and Cache Behavior

All four adapters consult the shared policy. An SDK-only upgrade may carry
forward existing capability evidence only when every other pairing field is
identical: model/effort/channel, credential identity and revision, adapter
revision, authentication contract, and schema probes. Exact-current evidence
takes precedence, including failed evidence; a failed current check cannot be
hidden by an older success. Multiple equally matching records remain ambiguous.

The receipt stays unchanged and keeps its actual old SDK version. Preview shows
current SDK and unverified status, adding the evidence SDK only when different.
`live_admitted` also accepts SDK-only forward-compatible receipts.
Historical live capability can authorize an explicit
new-version dispatch with that warning; fixture evidence still cannot authorize
a paid dispatch. No historical fixture becomes live evidence. Credential,
budget, permission and request-shape checks are unchanged.

Every newly dispatched request contains the current SDK and adapter revision.
Old requests still fail dispatch-generation validation. E-1b separates the SDK
version from the adapter contract: completed A and B results can be reused after
an admitted SDK-only upgrade, without relabelling their original provenance or
charging their historical usage again. Explicit resume retains completed work.
E-1 increments adapters to openai_api 9, anthropic_api 10, chatgpt 11, claude 12;
E-2's image-process transport increments Claude to 13. Earlier adapter receipts
are not silently promoted.

Common Claude admission still verifies distribution equals module version,
CLI metadata equals executable version, and bundled executable location.
Codex retains bounded version probing, closed configuration and protocol checks.
Neither common runtime uses an exact-version-only execution allowlist.
Research runtime warnings use App logging at WARNING, once per package per
process. They no longer rely on Python warning capture. Runtime warning UI is
a follow-up. Capability rechecks are not required solely by an SDK upgrade;
SDK-independent A/B cache reuse is delivered separately as E-1b below.

## E-1b Reuse Contract

New v2 cache keys exclude only the SDK version. Package, provider, model, effort,
credential identity/revision, adapter/wire contract, prompt/schema/validator,
output parameters, source evidence and image versions remain in the identity.
There is no legacy-key migration. Frozen batches retain both stage contracts;
only an SDK-only forward change admitted by the current runtime can resume.

A keeps its original bytes and SDK. B uses one indexed, pinned locator per
semantic comparison key, revalidates the retained raw answer against current
evidence, and creates a new stage under the new batch's authorization. Old
suggest-only or write permissions never carry forward. Cache evidence belongs
to scoped backup and the 30-day cache retention policy; reads do not renew it.
Missing or unpinned evidence is a miss, not a trusted result. Updating optional
cache metadata cannot discard an already committed answer.

Retained completion rounds are verified with their actual SDK provenance and
request hashes. The source hash excludes only SDK version, so a repaired request
can continue after upgrade without resetting its round limit. Historical rounds
are not rewritten. Finalizing an already received answer does not dispatch again;
ambiguous provider requests still require explicit acknowledgement.

Execution state and the reader show source/current SDK versions. Reuse has zero
new provider calls and tokens. Capacity planning still counts every stage, even
when cached stages reduce the paid-call forecast to zero.

The user accepted retaining cross-batch comparison reuse on November 15 after
reviewer Fable 5.2 clarified that the original user ruling mentioned reading
only. Same article/evidence/settings within the 30-day retention window can
reuse both reading and comparison, including across SDK-only upgrades. The
preview now shows each reuse count and explicitly announces zero model calls
when everything is reused; current-batch authorized link writes may still occur.
A same-settings force-rejudge control is outside this batch.

## Decoder Resource Margin

The maximum raster is still 40 million pixels, with a 768 MiB worker address-space
limit and unchanged file/input limits. The previous 5 CPU / 10 wall seconds
rejected all twelve simultaneous synthetic 8000x5000 PNG decodes in a November 15
probe at about 5.1-5.2 CPU seconds. With 20 CPU / 30 wall seconds all completed,
but the maximum 9.800275 CPU seconds gave only 2.04x headroom. Use 40 CPU / 60
standalone wall seconds. The repeat twelve-way probe completed all decodes and
peaked at 10.257288 CPU seconds, giving 3.90x headroom. The boundary case also
records child CPU and headroom during the twelve-worker complete suite. These are resource
safety ceilings, not performance acceptance thresholds. The acquisition context
still clamps the worker timeout to its remaining deadline (normally 30 seconds
for the entire image); expired acquisition never gains a new decode window.
EIR-010 remains open and the historical failures remain in the evidence.

The two legacy hash-vector cases were removed because old-key compatibility is
explicitly not required. Semantic key-change tests and real executor/retained
completion tests cover the new behavior instead of pinning obsolete hashes.

## Adapter Evidence

| Path | Real SDK / synthetic transport coverage |
| --- | --- |
| OpenAI API | `test_sa_article_review_wire_http.py`, `test_sa_article_review_openai_api.py`: HTTP request/schema/pixels, model/usage/refusal, limits and cleanup |
| ChatGPT subscription | `test_sa_article_review_wire_http.py`, `test_sa_article_review_chatgpt_sse.py`: Responses SSE, exact subscription fields, final item ownership and cleanup |
| Anthropic API | `test_sa_article_review_wire_http.py`, `test_sa_article_review_anthropic_api.py`: real HTTP serializer/parser, both schemas, Fable 5.2/refusal, fixed host/credential despite all four ambient overrides |
| Claude subscription | `test_sa_article_review_claude.py`, `test_sa_article_review_claude_sdk_cleanup.py`, `test_sa_article_review_output_transport_limits.py`: typed SDK envelopes, synthetic subprocess, both schemas, cancellation/reaping and one-child ownership |

Anthropic construction now uses D's `create_anthropic_client`, including the
existing injectable transport factory. Its real SDK constructor merges ambient
custom headers; resetting to the explicit caller/auth/protocol headers is
necessary. A real-HTTP red test demonstrated the extra ambient header before
the fix. All credentials in those tests are synthetic.

Claude SDK 0.2.181 consumes the init frame in synchronous
`_check_claude_version(data)` rather than spawning another version process.
Two synthetic subprocess fixtures now delegate that signature; their guarded
process factory and exactly-one-child assertions remain. The public `query()`
still does not close its process iterator on early exit, so our owned iterator
remains. `UserMessage` still drops `isSynthetic` and `session_id`, so the narrow
synthetic output-continuation provenance restoration also remains. Cleanup and
forged-continuation regressions exercise both protections.

The locally installed CLI 2.1.323 catalog has one exact Fable 5.2 entry with
`max_output_tokens:{default:128000,upper:128000}` (read November 15, offline).
That cap is now mapped explicitly. The two Anthropic channels accept Fable 5.2;
the two OpenAI channels must reject that provider mismatch. This is not new
SA live acceptance. Research live acceptance cannot substitute for it.

## Remaining Product Work

E-2 startup composition, capability checks, grants and isolated image workers
are implemented on the rehearsal branch. The separately delivered E-2b tools
prepare isolated copy/native-host acceptance; production migration and user
acceptance are not implied by offline coverage.
EIR-010 through EIR-020 remain open; EIR-012 and EIR-019 remain deployment gates.
No source branch movement, production writes, UI/model calls or package changes
are implied by the E-1 test evidence.

## November 18 Rate Notification Repair

The App acceptance failure exposed a protocol compatibility issue even without
an SDK upgrade: an allowed-warning event used a newer optional rate-window name.
The SA adapter's status/session guards remain strict, but window names are now
bounded identifiers with secret redaction, not a pinned enum. Invalid optional
metadata is omitted. `rejected` remains a rejection regardless of its window
name; an unknown critical status or mismatched session is not accepted.

Research account telemetry now isolates both conversion and persistence errors
from the answer stream. Lifecycle web search already separates optional window
names from status and ownership; regression coverage includes the same late
warning. Capability checks, real batch execution, usage accounting, raw capture,
child cleanup and explicit resume are covered with synthetic SDK responses.

Batch rows and completion/probe views expose bounded failure causes and HTTP
status separately from outcome certainty. The exception view includes reading
failures before waiting comparisons, and failed probes retain visible usage from
completed stages. None of these display changes authorizes a resend.

No model, prompt, output schema, adapter wire contract, SDK requirement or cache
identity changes in this repair. Existing validated results and live receipts
are not invalidated. Existing raw-only failed attempts are not silently upgraded
to validated answers: completion-round recovery cannot replay those archives.
EIR-021 remains open pending review and real App acceptance.
