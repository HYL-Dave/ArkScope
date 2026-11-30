# SA App Execution Safeguards

Status: candidate implementation, pending review by 複核者（Fable 5.2）.
Base commit: `6af0045748643d49a8cdc001587cd660b3ea8c2f` (reviewed App integration).
This batch is separate from the design-only `APP-ANALYSIS-LINK-FOCUS` proposal.
It does not authorize deployment, production database access, live model calls,
or cleanup of worktrees and historical evidence.

## Retry Ownership And Boundaries

`ReviewBatchExecutor` owns one logical request and delegates physical attempts to
`article_review_attempt_runner.run_attempts`. The adapter still sends once with
SDK retries disabled. A resend uses exactly the same frozen request, generation
settings, source identity and content-repair round. No model or effort substitution
is introduced.

Both API channels accept a retry only when all of these are true:

- The typed failure is an explicit HTTP/provider rate rejection: HTTP 429, or
  400/409 with a recognized rate-limit code.
- The owned transport has confirmed cleanup and has not reported cleanup failure.
- The response does not show partial output, positive token usage or a running,
  incomplete or completed inference. Billing and quota-exhaustion responses are
  excluded even when their HTTP status is 429.

Authentication, ordinary 4xx/5xx, connection errors, timeout, cancellation,
incomplete answers and ambiguous outcomes are not automatically resent. An
in-flight request is never replaced just because it is slow. Subscription rate
or quota failures keep the existing typed rate-limit classification; they do not
enter the API retry loop. Any supplied reset details remain in private capture.
This batch does not add a subscription reset-countdown interface.

Numeric and HTTP-date `Retry-After` are supported, then `retry-after-ms`. Without
a valid header, use exponential backoff with jitter, capped at 60 seconds plus
at most one second of jitter. The limits are six resends and 900 seconds of
cumulative rate waiting for one logical article/comparison stage, shared across
its content-repair rounds. Slot queue time and inference time are not rate-wait
time. A suggested delay larger than the remaining allowance ends as
`rate_limited`; it does not wait pointlessly or shorten the provider's delay.

An explicit exhausted rate refusal is operational, not an incorrect model
answer. It has no completion round and no inferred token consumption. Unknown
outcomes retain the existing conservative journal and accounting behavior.
The owner's existing source, authorization and batch-budget checks still apply
before each actual dispatch; this batch does not remove or enlarge those budgets.

### Account Admission

The existing reviewed private governor is ported into the native SA module.
The App default ceiling is four; the injectable owner setting accepts 1 through
12. Within a profile, the same provider/API key uses the same private governor
directory across models, efforts, owners and batches. No credential is written
into the directory name or state; its identity is a SHA-256 digest.

Two rate refusals within 60 seconds temporarily halve admission capacity, down
to one. Successful requests after a quiet 60-second interval allow one slot of
recovery at a time, never above the configured ceiling. Existing in-flight
requests are allowed to finish. POSIX file locks hold slots; process death
releases the kernel locks rather than leaving a persistent active counter.
The shared ceiling must agree across owners. State corruption or a mismatch
fails conservatively; it does not silently create a second pool.

## Private Attempt Archive

Each attempt has an append-only chain of content-addressed event records pinned
to its existing child batch. A checkpoint holds only the current digest. Events
include request identity, content-repair round, physical-attempt ordinal, start,
safe HTTP metadata, raw chunks, typed outcome and end status. Received chunks
are durably saved before parsing. An open chain after a crash is evidence of an
unknown outcome, not permission to resend.

- HTTP capture uses the owned client's response hook. It retains decompressed
  entity bytes before JSON, text or SSE parsing, not compressed network packets.
  This distinction is necessary to redact credentials inside compressed bodies.
- Claude captures its owned stdout bytes before UTF-8 and NDJSON decoding, so
  malformed or truncated packets remain available. Decoded CLI/SDK/result
  fallback capture is explicitly identified; it does not claim access to hidden
  HTTP. Stderr and unrelated child processes are outside this capture.
- Selected credentials are redacted across chunk boundaries, including the
  actual refreshed subscription credentials. Structured credential fields are
  redacted; authorization and cookie headers are not retained. No exception
  `repr`, traceback locals, ambient environment or credential-store dump is saved.
- On interruption, an opt-in finish on the existing secret matcher retains the
  safe pending tail and masks any suffix that could be a credential prefix.
  This avoids discarding an entire short malformed response. Normal public
  finish/abort behavior is unchanged and is separately regression-tested.
- Request and response each have a 100 MiB retention allowance per physical
  attempt. A larger response produces explicit truncation metadata; capture
  truncation does not alter the adapter's separate answer-acceptance boundary.
  Counts and SHA-256 digests retain evidence of the observed byte stream.
- Existing asset directories/files and governor state are private (0700/0600),
  current-user owned, and protected against symlink substitution.
- A failed archive write is an operational audit failure. It is not swallowed,
  and it cannot authorize a transport resend.

Raw bodies, archive references and provider error prose do not enter public
progress or content-repair prompts. The existing visible-answer and repair
feedback records remain separate and retain every content round.
Archive end status describes the transport attempt; it is not the model's
content-validation result. An incomplete model envelope can arrive over a
completed transport and remains incomplete in the retained completion record.

## Counters And Presentation

Public progress exposes only aggregate physical attempts, resends, HTTP 429s,
explicit rate refusals, cumulative rate wait, returned answer envelopes and
exhausted units. These counters are not an accuracy score. Legacy logical
`usage.calls` still counts authorized/reserved logical requests, not physical
resends or successful model answers. Old records without transport telemetry
must not be presented as measured zero retries.

Known process-end, validation, rule and repair-option codes receive localized
labels. Original codes remain auxiliary and the complete feedback JSON remains
available. Both legal gap repairs are displayed without favoring one. The
browser fixture uses native `location=event_gap_assessments` within an issue,
while feedback-level `locations` contains `gap_assessments`.

The native-feedback roundtrip test generates several real validator conflicts
and follows the App executor, private store, completion reader and authenticated
HTTP response. It asserts all issues and both allowed fixes are preserved, with
no extra model dispatch on reads and no raw-archive disclosure.

## Timeout And Later Acceptance Checklist

Only the registry default for `sa_article_classification` changes to 1800
seconds. Card synthesis, translation and other tasks keep their previous
defaults. Precedence remains valid task-specific environment override, saved
task setting, then registry default. Existing saved values are not overwritten.

After a separately authorized deployment, the operator must verify the effective
value rather than assuming a new default overwrote old configuration:

1. On an authorized test profile first, inspect authenticated configuration's
   `fixed_task_runtime.sa_article_classification`: `model_timeout_s`, `source`,
   `db_saved` and `warning`. Confirm the desired 1800-second effective value;
   the task's override is `ARKSCOPE_SA_ARTICLE_CLASSIFICATION_TIMEOUT_S`.
2. Inspect the route preflight's `timeout_s` without dispatching a model. Check
   that it matches the effective task setting. An older saved/env value requires
   an explicit operator decision, not silent migration by this code.
3. Compare other fixed-task settings before/after; they must be unchanged.
4. On an authorized temporary profile, exercise fake explicit 429, partial
   response, cancel, malformed output and interrupted recovery. Verify private
   archives and public counters independently.
5. Inspect desktop/mobile feedback, raw-code access, both repair choices and
   operational failure labels. A browser fixture is not installed-browser or
   production acceptance.

No production settings or database were inspected while developing this batch.

## Verification And Handoff

Evidence lives in `~/arkscope-reviews/sa-app-safeguards-20261110/`.
Each invocation has a unique command record, log and retained temporary directory.
All intermediate failures are retained. Final counts, failures, reruns and
skips must be reported by the evidence index, not described as a single green
run when reruns were necessary.

Required coverage includes the complete SA suite, affected shared configuration
and transport tests, frontend/build, isolated browser checks, real pinned SDKs
with fake HTTP/CLI, and mutations for retry bounds, headers, adaptation, archive
redaction/caps, timeout and feedback retention. Network-isolated test processes
can use loopback fixtures but cannot contact a model provider.

Final offline results: full SA at eight workers was 11,168 passed, one failed,
36 skipped. The unchanged whole decoder file then passed all 87 tests with one
worker, giving same-source deduplicated coverage of 11,169 passed and 36 skipped.
The failed 40-million-pixel boundary reported `image_decode_unavailable`; its
exact subprocess cause was not captured. Do not call the parallel run green or
claim the load sensitivity is resolved. Decoder guards and assertions were not
changed. The skipped installed-browser gates remain outstanding. Shared tests
passed 1,418, frontend passed 2,486, build passed, and 12/12 mutations were caught.
See the review package for the original failures and complete-file recheck.

The B design document and C/D implementation are separate review inputs. Neither
constitutes deployment acceptance. No further commit, merge to master, push,
production migration or historical-evidence cleanup is performed by this batch.
