# SA API Long-Request Audit

Status: INVESTIGATION ONLY for 複核者（Fable 5.2）. Checked 2026-11-11.
No model request, provider-account probe, production configuration read, SDK
upgrade or streaming/background implementation was performed.

## Verified Local Behavior

The pinned offline runtime has OpenAI 3.26.1, Anthropic 1.12.1, httpx 0.28.1,
httpx2 2.13.1 and claude-agent-sdk 0.2.165. Current online documentation can describe
a newer SDK; local source is authoritative for this candidate's behavior.

| Path | Current settings and consequence |
|---|---|
| article_review_openai_api._payload / run | Responses, stream=False, store=False, background=False; explicit route timeout on client and call; SDK max_retries=0 |
| article_review_anthropic_api._payload / run | Messages, stream=False; explicit route timeout on client and call; SDK max_retries=0 |
| both adapters | asyncio.wait at route timeout, followed by bounded cleanup; typed local versus provider failures |
| article_review_transport.run_review_transport | outer task timeout; cancellation/cleanup evidence retained, never automatic ambiguous resend |

In pinned Anthropic `resources/messages/messages.py:2483`, the non-streaming
duration check runs only when no per-request timeout was supplied and the client
still uses DEFAULT_TIMEOUT. `_base_client.py:788` estimates
`3600 * max_tokens / 128000`, rejects above 600 seconds or a model-specific
non-streaming token threshold, otherwise returns a 600-second timeout.
Our explicit timeout bypasses that *SDK pre-dispatch check*. It does not bypass
provider inference limits or prove the intervening network can remain connected
for 1800-3600 seconds. The documented override behavior agrees with the source.
[Anthropic Python SDK](https://platform.claude.com/docs/en/cli-sdks-libraries/sdks/python#long-requests)

Pinned OpenAI has a default client timeout of 600 seconds, not a fixed maximum;
the adapter supplies the effective task value. Both SDKs turn a numeric timeout
into HTTP connection/read/write/pool timeout settings. Those network-phase limits
are distinct from the owner's elapsed task deadline. Synchronous parsing and
durable file writes can delay cooperative cancellation; neither is a hard
real-time promise to return at exactly second 1800.

The current non-streaming response is withheld until complete. An empty UI while
waiting cannot distinguish hidden reasoning, server queueing, buffering or a
broken connection. Streaming can deliver incremental events but does not promise
visible reasoning or regular output from every model.
[OpenAI streaming documentation](https://developers.openai.com/api/docs/guides/streaming-responses)

## Network Risk And Options

Idle HTTP connections can be terminated by a proxy, load balancer, firewall or
provider independently of the local timer. TCP keep-alive can help some paths,
not override an application-layer idle timeout. Anthropic recommends streaming
or batch operation for long requests, especially over ten minutes. A stream can
also fail after HTTP 200, so status alone cannot authorize replay.
[Anthropic long requests and errors](https://platform.claude.com/docs/en/api/errors#long-requests)

| Option | Benefit | Cost / unresolved requirement |
|---|---|---|
| Keep non-streaming with explicit 1800-3600 | Smallest change, same answer contract | No progress until result; idle risk remains; timeout unknown, no blind resend |
| Stream internally, assemble final envelope | Earlier durable evidence; avoids some idle paths; UI need not show token text | Both adapters need SSE event-order/terminal/usage validation, partial cancellation, output caps/redaction, raw capture and offline parity tests; no guaranteed heartbeat |
| OpenAI background request and polling | Decouples job progress from one open socket | Must retain response ID before recovery, handle unknown create, poll/cancel semantics, authorization and changed provider retention; separate design/admission review |
| Anthropic Message Batches | Durable asynchronous batch retrieval | Different scheduling/latency and billing contract; a dependent B waits for A result retrieval; not a drop-in interactive request |

OpenAI background responses support polling. Official documentation currently
describes temporary response retention around ten minutes even with store=False,
with details depending on project data controls. Do not repeat the older blanket
claim that all background use is incompatible with ZDR; review actual controls
and explicit consent before adopting it. Our current background=False remains.
[OpenAI background documentation](https://developers.openai.com/api/docs/guides/background)

Recommendation for the next independently reviewed transport change: evaluate
internal streaming while keeping the final answer contract. Continue classifying
connection loss as unknown unless a terminal result proves otherwise. Do not
switch this candidate to streaming or background merely by toggling one flag.

## Timeout Inventory And Acceptance

This batch keeps SA default 1800, allowed range 60-3600. Existing saved values
are not migrated. Valid task-specific environment overrides take precedence over
saved configuration, then the task default. Other tasks retain their own defaults.

Going above 3600 would require a separate reviewed change to all relevant edges:

- `fixed_task_runtime_config`: current shared maximum/normalization and task
  definition; make any new range task-specific so cards/translation are unchanged.
- `article_review_route.ReviewRoute.timeout_s` upper bound and frozen/rebound route
  compatibility. Do not rewrite authorization on an existing running batch.
- authenticated config update/readback, validation errors and source indicators;
  `settings/RuntimeLimitSections.tsx` parser, input maximum and localized bounds.
- both SDK client/request timeouts, owner task timer, cleanup and subscription
  drivers where applicable; connection/read/total limits must be distinguished.
- `BatchPolicy.max_time_s`, preview estimation, stage reservations and retry waits:
  a larger request timeout does not extend an already authorized batch deadline.
- cancel/resume/backup/restore, large raw-capture size and memory, UI long-wait
  presentation, fake clock tests and separately authorized real-network acceptance.

For later acceptance inspect authenticated fixed-task config's
`sa_article_classification.model_timeout_s`, `source`, `db_saved` and `warning`,
then the App preview's route `timeout_s`. Check
`ARKSCOPE_SA_ARTICLE_CLASSIFICATION_TIMEOUT_S` in the authorized environment without
publishing its surrounding credentials. Verify unrelated task values are unchanged.
Increasing time does not increase output tokens; token-exhausted responses stay
separate from local timeout, provider timeout and unknown outcome.

## Reproducibility

Runtime root:
`~/arkscope-reviews/sa-bounded-completion-20261102T140000Z/runtime-pinned/`.
SHA-256 of inspected installed files under `lib/python3.10/site-packages/`:

| File | SHA-256 |
|---|---|
| anthropic/_base_client.py | 38d0b4bd8560930a052583ac3868e1a740499152ab16b97bd6b76ef475df023c |
| anthropic/resources/messages/messages.py | 84cdd72a903199e010076ba41aebb62e54c3ab3d0bf8109d51ad37935ab8dbd0 |
| openai/_base_client.py | 7a0a173edf3fadb6b310895d5db6fa0b14264bdaa25b33dd4eb29d860a82639b |
| openai/resources/responses/responses.py | 4fe7cc0689b1244e49c3b858e2d0bf158c16bd0fc458eae8affc64bc35cbd82f |

No live 1800-3600-second inference was used to establish network reliability.
SDK/source inspection and fake transports cannot certify every deployment proxy.
