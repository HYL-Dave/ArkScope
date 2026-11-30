# SA API Bounded Concurrency

Status: implementation authorized on 2026-11-11, pending review by
複核者（Fable 5.2） on the isolated second-batch candidate. This is not deployment
or live-call approval. Execution identity, model/effort, input, prompt, repair
limit and answer recording do not depend on concurrency.

## Approved Limits And Original Gaps

API default 4, configurable 1-12 per account and batch. The effective
limit is the minimum of the batch selection, account limit, adaptive governor,
model/request/token admission and available budget. Four is an initial resource
setting, not a claim about a provider's permitted rate. Keep subscriptions at
one in-flight request per account, including across batches and owner processes.
These values were approved by the user on 2026-11-11.

Before this batch, `ReviewExecutor.run` traversed a batch serially. API admission had
a profile-local governor shared by provider and key digest; the digest is not
published. `ReviewApplication._wake` can schedule multiple batches. The current
subscription credential-refresh lock was not an inference lease: serial execution
inside one batch does not prove a cross-batch subscription limit. Add that lease
in this work item. The new inference authority is separate from token refresh.

Different keys can share a provider project/organization limit. Use an explicit
local account-group binding, with credential revisions and model buckets, rather
than assuming every key is an independent allowance. No provider-account probe
or account rotation is implied. Cross-profile execution needs one process/service
admission authority or an explicit unsupported-mode check; separate profile
directories must not silently multiply the limit.

Two explicit rate refusals inside 60 seconds halve account admission, minimum
one. Recover at most one slot after a quiet 60-second window and successful work.
Never cancel in-flight inference to shrink concurrency. Overload backoff and
subscription quota pauses are separate from rate adaptation. Retry opt-in and
both independent resend/wait limits remain mandatory.

## Work Graph And Dispatch Order

Freeze article, period, event and model identities before constructing a DAG.
Each A is unique for its full cache/input identity; B becomes ready only after
all its required A results are durably retained and satisfy the existing input
contract. A response still undergoing content completion is not a ready A.
No partial or merely parseable A is silently promoted to a validated dossier.

Use stable frozen unit order with round-robin ready queues across batches sharing
an account. Prioritize newly ready B without starving A or older batches. Do not
wait for all A in the entire batch before any B. Shared A dispatch is claimed
atomically, so several dependent B units cannot start duplicate A work.

Before each physical send: recheck stop, frozen route/source/protection, dependency
versions and account admission. Source changes block affected downstream writes;
they do not mutate a running request. Unsupported-model errors disable that
model's work, authentication errors stop that account's work; both are operational
and leave unrelated completed work intact. A rejected A leaves B explicitly
dependency-pending, not wrong or answered.

## Atomic Budget Reservation And Accounting

One transaction claims a queued unit and reserves its request/input/image and
output-token ceiling against all running reservations in the batch. Reserve
price using the frozen price basis where known; unknown price requires the
existing explicit unknown-cost policy. Never infer zero cost from missing usage.
The native admission/output limits, not an average response estimate, bound a
reservation. Review whether larger parallel reservations make the existing batch
budget pause earlier; do not silently increase the user's budget.

Acquire short-lived dispatch admission without holding a SQLite transaction
across network waits. If reservation cannot fit, release the slot and pause only
budget-blocked work; do not overspend by checking each worker against the same
old remaining total. A pre-dispatch failure releases unused reservation with
an audit record. After dispatch, unknown outcome keeps a conservative reservation
until explicit reconciliation. A returned envelope settles actual usage once.

Transport retries retain the same logical request/reservation, prompt and repair
round. Record every physical attempt separately; confirmed empty refusal settles
no model answer. Content repairs are new bounded answer rounds with their own
reservation. A manual continuation of a known refusal is recorded separately
from automatic retry. Aggregate cost, input/output tokens, physical attempts,
answer envelopes and content repairs must be independently reconcilable.

## State, Cancellation And Recovery

Each unit exposes queued, dependency-pending, admission-waiting, running,
retry-waiting, completion-pending, validated/applied, transport-pending or unknown.
Batch status summarizes partial completion, not just one global success boolean.
Show completed/total, in-flight, pending by cause, account effective capacity,
next wait, retry reason/counts and known versus uncertain cost. Elapsed inference,
queue time and transport backoff must be separate measurements; ETA is an
estimate, not a deadline or reason to resend.

Normal stop prevents new sends and lets in-flight requests finish and archive.
Explicit cancellation requests cleanup but does not assert that provider
inference stopped. Await every worker; retain every prefix, usage observation
and final cleanup status. Never turn a timeout, disconnected stream or unknown
dispatch into an automatic replay. Resume reuses retained validated A/B and
receipts under identical identities; unresolved outcomes need the existing
explicit decision, not a fresh retry allowance.

Use a per-batch run generation/lease to prevent an old process from publishing
after takeover. Serialize short state transitions through the owner and compare
unit generation/expected state in each transaction. Do not copy a stale whole
batch into a checkpoint from each worker. Incremental private attempt journals
remain independent; publish only their boundary references. Source-write conflict
groups and human protections still serialize at the shared relationship owner.
An idempotent receipt key makes a recovered result write once, even when a worker
dies between result retention and application.

## Tests And Acceptance

Offline tests must run real owner/store/HTTP paths with blocking fake transport:
four parallel API requests, one subscription request across two batches/processes,
A-to-B ordering, shared A deduplication, two keys in one group, and distinct
accounts without unnecessary blocking. Include exact budget races, unknown cost,
deadline while queued, rate reduction/recovery, both retry caps, stop/cancel at
every boundary, partial completion, replayed command/result, source edits and
manual locks. Retain all red runs; run the complete SA and frontend suites.

Mutations must expose: B before A, duplicate A, reservation after sending,
unaccounted in-flight usage, stale checkpoint overwrite, cancellation resends,
slot oversubscription and duplicate receipts. Add 130-stage workload timing and
checkpoint-count checks; concurrency ten is a stress sample, not a guarantee.

After independent review and deployment authorization, use the actual App owner
and write path on an approved profile. Process most historical work with API.
Reserve a fixed small recent set for subscription and manual-correction tests,
including a few identical API/subscription articles with identical inputs. Check
raw evidence, reply completeness, timing, actual usage and before/after link
diffs; differing model/prompt inputs do not establish a channel effect.

## Future MCP Boundary

MCP must call this same execution/write authority, not a second runner. It needs
authenticated scope, stable idempotency keys, query/cancel/resume, frozen previews,
human-protection checks, explicit confirmation for writes and auditable receipts.
Duplicate external calls must not duplicate inference or link writes. A Skill
may describe the workflow but cannot enforce permissions, idempotence or database
consistency. This is a future work item, not implemented in this batch.

## Implemented Candidate And Limits

- `AccountAdmission` uses a fixed 12-slot API pool and 1-slot subscription pool.
  The smallest live batch selection and adaptive account fraction bound admission;
  selecting a different batch limit does not create another pool. Locked FIFO
  tickets alternate ready batches. Kernel-held inference slots span processes.
- The default authority is private, per OS user, shared across profiles under
  `~/.local/state/arkscope/sa-review-admission-v2`. API identity uses provider and
  a key digest; an explicit `account_groups` binding can group related keys.
  Subscription identity uses a stable account ID, never a rotating access token;
  missing stable identity conservatively groups that provider's subscriptions.
  Different OS users/hosts need a service-level authority; this local lock does
  not coordinate them or discover a provider's organization/RPM/TPM allowance.
- A 529 pauses that account's new sends; recovery admits at most one send per
  second for the next 60 seconds. Existing in-flight requests are not cancelled.
  Every request still owns its approved count/wait allowance. Both retry classes
  remain opt-in and default off, with no replay of uncertain outcomes.
- Known model denial blocks that model; HTTP 401 blocks the account. These are
  operational failures. The private block is conservative until credential/group
  remediation; no automatic account rotation or provider-limit bypass exists.
- Ready A/B work alternates without a whole-batch A barrier. Shared A has a
  source/version-keyed cross-process claim and cache recheck. Atomic call/byte/
  token reservations are settled once; lack of room while another reservation
  is live waits for settlement rather than declaring the model failed.
- One mutable checkpoint head retains current state; small hashed deltas and an
  indexed command/child ledger retain history. Preflight reserves 128 KiB plus
  64 KiB per stage plus 4 KiB per authorized answer call, against 16 MiB. These
  are execution-state bounds, not answer-text limits. Article/answer bodies remain
  separately retained blobs. 200 stages/600 calls forecast 15,695,872 bytes.
- Startup uses running-head/pending-cleanup indexes. Already cleared attempts
  have no remaining cleanup rows or UUID journal directories. Recovery checks
  only the latest attempt for a terminal-refusal proof. Stable admission lock
  files are deliberately retained: unlinking a lock inode can split its authority.
- Backup metadata scans current heads/ownership, not every delta/command JSON.
  The SQLite copy still includes and verifies history. Physical evidence backup
  necessarily scales with retained bytes; metadata optimization never skips the
  private response closure. Large backup pins are prepared in bounded pages with
  source-fingerprint barriers before publication.
- Journal append/fsync, sealing and readback/cleanup verification run in awaited
  worker I/O. Parsing waits for durability. Cancellation drains that worker before
  closing files or releasing the image-fork gate. The same transmission boundary
  offloads checkpoint counters, source/stop reads, credential reads and account
  ticket/state I/O. Ticket/slot descriptors are assigned inside the worker so
  cancellation after acquisition still releases them in finally. Both waiting-
  ticket and active-slot cancellation have tests. Outside this boundary, DAG
  source checks, state transitions and relationship apply remain synchronous;
  the stream benchmark does not prove every App operation has bounded loop latency.
- Dispatch intent atomically rechecks ready state and the effective batch deadline
  after awaited source validation. A prior stop/cancel/deadline prevents the call
  and refunds its unsent reservation. Once intent is committed, it is in-flight
  work for normal drain; a later stop does not discard its answer. Neither this
  local intent nor cancellation proves the provider received/stopped a request.
- A dead local process releases its kernel slot, but this does not prove remote
  inference stopped. Unknown dispatched work still requires explicit confirmation
  before resume; it is never automatically retried. Cross-process fencing protects
  writes, not remote cancellation. Resume preserves completed answers and budgets.

Evidence is retained in `sa-app-focus-concurrency-20261111`: full 100-article,
600-answer fake execution, 12-stream complete archival cost, cross-process locks,
budget races, stop/cancel/recovery and the final full regression. Intermediate red
runs are retained separately. No production data or real transport was used.

## Review Corrections After Sealed-02

- Account/model admission blocks are retriable only by a fresh explicit Start or
  Resume command. The real owner first durably records the action, request ID,
  time and safe reason codes, then clears the account flag/current model's flag.
  Other models, active slots, cooldowns and retry allowances remain unchanged.
  Replay of a previous command cannot clear a newer block; failure to write the
  audit leaves the block intact. Failure after the audit but before clearing
  requires another explicit command. Ordinary dispatch/recovery never clears it.
  Progress shows the reason and explicit start/resume instructions. This is not
  automatic retransmission or a bypass of the provider's authorization decision.
- An unexpected individual worker error stops new dispatch and drains all other
  already-sent requests before surfacing the exception. Their answers/known usage
  remain available; a failing dispatch without an authoritative result remains
  uncertain. If its result checkpoint already committed before the exception,
  the accepted result remains reusable; the execution warning does not force
  another call or manufacture a stage failure. Actual operator/task
  cancellation still cancels the in-flight tasks conservatively. Complete storage
  failure still cannot be represented as a successfully persisted result.
- Token reservations deliberately reserve full context ceilings, not guessed
  usage. This may reduce actual concurrency below the selected account limit.
  Progress shows the number waiting for budget and explains this distinction.
  Contention probes now occur at 0.5-second intervals, not 0.01 seconds; only
  entry/exit from waiting writes its visible count. Settlement is still atomic.
- Dossier claims use 256 stable hash-stripe directories, each with a mutex, one
  slot and bounded governor state. They are intentionally retained: unlinking a
  live or waiter-visible lock inode can create two authorities. Directory growth
  is bounded independently of article versions. A hash collision serializes two
  unrelated claims but cannot change the full cache/source identity. The earlier
  prototype's directories are not automatically deleted; old package/evidence
  directories remain untouched. Before switching owners, old processes must be
  quiescent; mixed pre-release lock protocols are not a supported deployment.
- The state limit remains 16 MiB. With three authorized calls per stage, preview
  allows at most 213 stages and reports current/max counts plus split-batch advice
  in English/Chinese. Explicit larger call budgets can reduce that maximum. The
  previous 200-stage forecast is 15,695,872 bytes versus a measured 591,208-byte
  current head. This conservative gap is intentional; no limit is increased.
  This scheduling-state policy is separate from the shared 100 MiB article,
  model-answer and tool-payload allowance. The old 1 MiB content limit and A/B
  1000/1006-character field limits are not restored. A synthetic 8000-byte tool
  envelope is a pagination-test fixture, not an App default; its budget now
  includes complete focus metadata while still testing whole-row pagination.
- Retained checkpoint bytes are linear in stages/transitions, but current-state
  serialization, comparisons and local accounting remain quadratic in batch size.
  Codex's sealed-02 100-article measurement was 856.34 seconds, not a reviewer
  measurement. Linear storage is not a
  claim of linear runtime or low event-loop delay for the whole App.
- The earlier 0.02099-second twelve-stream maximum lag excluded image acquisition.
  The separate slow-image scenario measures the current shared gate, synchronous
  waits and in-flight persistence gaps without changing the downloader. EIR-015
  tracks this deployment limitation. Sealing and complete cleanup verification
  remain included in both stream scenarios.
- EIR-012 receives ten consecutive fresh 100-article/600-call fake workloads with
  Python faulthandler and private fatal-signal core/backtrace capture. Stop the
  sequence on a crash. Even ten clean runs leave EIR-012 open and a pre-deployment
  condition. EIR-014's next full suite includes sync-system-call observations;
  tracing overhead and all red results are retained without loosening deadlines.
  The fatal-signal GDB hook has not been exercised with an intentional crash;
  the clean workload runs do not verify crash capture itself.

Test credentials are synthetic. Test subprocesses remove credential-like
environment variables; diagnostics, logs and possible cores stay outside Git in
a private directory. Candidate source is scanned separately before handoff.

### App batch policy, 2026-11-19

New SA App batches explicitly authorize per-request limits. The model request
timeout (default 1,800 seconds) starts separately for each dispatch. There is
no whole-batch deadline: queueing, time between sessions and elapsed time on
previous requests cannot consume a future request's time. Provider/model limits
still apply to each request. Input and output tokens remain metered, including
unknown usage when a response is lost; aggregate token totals never gate a new
App batch. Call-count, local byte/storage bounds, route admission and provider
rate limits are separate safeguards.

There is one executable batch policy. The former whole-batch deadline, token
allowances, top-ups and partial-finalization commands are retired. Existing
answers, accounting, evidence and receipts remain readable without migration.
A retired root is not a grant to send new requests. Start a new batch to do
more work; reuse and result-unknown acknowledgement rules remain unchanged.

Opening a batch puts its progress first. Readings and comparisons have separate
counts. Elapsed time measures wall time from first execution, including pauses;
it is not inference time or a deadline. Last updated is the stored checkpoint
time, and a finished run's elapsed time stops advancing. Answer attempts and
evidence open in place and return focus to the triggering row on close.
