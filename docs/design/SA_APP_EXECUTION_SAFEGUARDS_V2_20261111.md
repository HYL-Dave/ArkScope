# SA App Safeguards Revision 2

Status: candidate for 複核者（Fable 5.2）; no new commit or deployment approval.
Base commit `6af00457`; previous reviewed package `d40358b4` is preserved.
This document supersedes the retry/archive behavior in
`SA_APP_EXECUTION_SAFEGUARDS_20261110.md`, not its historical test evidence.

## Private Transport Journal (C1)

The prior emitter made every stream event a full execution checkpoint. The new
attempt owns one append-only private file with bounded framed events. Each frame
has sequence, identity, previous-frame hash and bounded raw payload. Append and
fsync complete before the parser receives bytes. Per-event work no longer reads
or writes full batch state. It is linear in captured bytes/events, plus a fixed
number of batch-state transitions per attempt; fsync latency still depends on
storage, so the implementation does not claim zero stream overhead.

At start, publish and pin an open descriptor. At end, copy bytes into immutable
4 MiB content-addressed segments and publish a sealed descriptor. The original
spool is retained. Sealing duplicates at most the captured journal bytes rather
than reserializing its growing history for every chunk. There are two archive
pointer checkpoints per attempt, plus constant counter/outcome transitions. With
two ordinary attempts the regression test permits at most eight transport
checkpoints and requires zero during response streaming.

Request and response each retain the existing 100 MiB payload allowance. Journal
framing has a 400 MiB total cap; metadata frames have a 64 KiB cap. Hitting the
journal cap is an explicit audit failure, not silent evidence loss or acceptance
of a truncated model answer. Payload truncation has explicit counts/hash markers.
Credential masking across chunks, partial secret suffix handling, 0700/0600
permissions, no-follow/current-inode checks and fail-closed writes remain.
Hash chaining detects corruption against pinned anchors; it is not protection
against a same-user attacker able to replace every authority.

An unclosed journal remains evidence after process death. Recovery verifies the
owner is quiescent, verifies its chain and pins retained segments as
`sealed_unfinished`; no fake success/end frame is created. The same quiescent
operation runs before authorized backup, so restore does not rely on the old
spool path. Backup still pins its inventory before the copy/cleanup race window.
This is a necessary backup/recovery extension of C1 and needs review with it.
It never dispatches a model or declares an unknown request safe to retry.
Old event-chain records remain readable. Public progress and repair requests
receive no journal path, raw body, archive digest or provider prose.

## Explicit Transport Retry Consent

The immutable batch policy adds strict boolean `transport_retry_enabled`, false
by default and false for old policies missing the field. API-only opt-in is
separate from zero-to-two content repairs. Preview and final Start confirmation
show the chosen state, both limits, effective timeout and repair count. A saved
old authorization is not silently rewritten. A confirmed empty refusal while
off becomes transport-pending; completed work is retained and manual resume is
possible, without acknowledging an uncertain inference that never happened.

| Kind | Required explicit refusal | Automatic resends | Cumulative wait |
|---|---|---:|---:|
| rate | 429 or recognized rate code with 400/409 | 6 | 900 seconds |
| overload | 529 with overloaded_error | 10 | 1800 seconds |

The user's approved overload waits are 5, 10, 20, 40, 80, 120, 180, 240, 300,
360 seconds, totaling 1355 without larger Retry-After values. Valid Retry-After
is a minimum. Rate fallback is bounded exponential backoff with jitter. A
required delay larger than the remaining allowance stops without an early send.
The two counters/allowances are independent and survive content rounds/resume.
Rate adaptation is account-local and unchanged; overload waits do not falsely
count as rate refusals. No in-flight request is resent because it is slow.

Only complete responses without output/usage and with confirmed cleanup qualify.
Observed output/usage overrides a claimed empty refusal. Ordinary 5xx, timeouts,
connection loss, partial streams, invalid/unknown outcomes and unconfirmed cleanup
never qualify. SDK retries stay zero. Subscription refusals never enter API
resend logic. A 429 containing billing terminology remains conservatively
classified as billing/quota, not automatically resent.

Each wait record has refusal kind, HTTP status, ordinal, minimum planned delay,
observed waited seconds and waiting/sent/stopped state. It is public fixed
metadata, not raw provider content. Boundary checkpoints persist counters; the
one-second cancellation polling does not write full state. Cancellation during
a known-refusal wait preserves that known refusal and actual partial wait.
After an unclean crash with an open wait, seconds remain explicitly unconfirmed:
do not invent elapsed time or reset the allowance; further automatic waits of
that kind are disabled. The UI exposes this conservative recovery condition.

Transport attempts, automatic resends and returned answer envelopes remain
different from logical reservations and content-repair rounds. Known empty
refusal is not model error and has no answer round. Unknown usage is not zero.
Batch authorization/budget/deadline checks still apply; enabling retries does
not authorize more money, a longer batch deadline or a different model.

## Failures And Runtime

The UI separates local timeout, provider/gateway timeout, output token exhaustion,
rate/quota rejection, overload rejection and unknown outcome. It keeps fixed raw
codes as secondary detail and localized labels as primary text. Output-exhausted
terminal envelopes must reach both the retained-round reader and main progress;
a generic completion-stop error cannot hide the recorded finish reason.

An expired local timer does not prove provider inference stopped. More time
does not increase an output-token ceiling. SA default remains 1800 seconds,
allowed range 60-3600, saved/env settings take precedence. Other tasks are
unchanged. See `SA_API_LONG_REQUEST_AUDIT_20261111.md` for effective-setting
acceptance and all boundaries involved in any future increase beyond 3600.

## Review And Acceptance Boundaries

No real 429/529 occurred in R01/B14/B15 according to the supplied run records.
This batch exercises fake HTTP with the pinned SDKs and real App owner, not live
provider faults. The first real refusal must retain its private raw response and
classification for review; no public log disclosure is implied.

B analysis/focus v2 and API concurrency are design-only separate review inputs.
App concurrency is still serial per batch; its cross-batch subscription admission
gap is explicitly documented in the concurrency proposal. Three-column focus,
one-time data migration, production copy rehearsal, deployed browser acceptance
and future MCP are not claimed complete by this safeguards patch.

Evidence: `~/arkscope-reviews/sa-app-safeguards-v2-20261110/`.
Retain complete SA runs, shared transport/config coverage, frontend/build/browser,
real-shaped C1 metrics, mutations and every intermediate red log. EIR-010 keeps
the eight-worker 40-million-pixel failure open without relaxing the assertion.
Final exact counts and source fingerprints belong in the sealed review index.
