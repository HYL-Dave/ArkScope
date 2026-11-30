# SA Safeguards First Follow-Up Batch

Candidate only, for 複核者（Fable 5.2）. Base commit `6af00457` in isolated
worktree 7432. The reviewed v2 archive `202ae243...fc0cb` remains unchanged.
No commit before review. No model calls, production database access, deployment,
master edits, push, or old-evidence deletion. This document supersedes the spool
retention and known-refusal recovery paragraphs of safeguards v2; it does not
change the approved retry limits, prompts, schemas, or timeout configuration.

## Pinned Journal Cleanup

Normal completion follows this order:

1. Append and fsync the terminal frame before parsing can proceed.
2. Seal immutable content-addressed segments and a descriptor.
3. In the existing batch transaction, pin the descriptor and every segment,
   and publish the archive pointer. A failed publication leaves the original.
4. Close the writer. Exclusively lock the original, verify segment/framing/hash
   integrity, compare the original bytes with the segments, and verify the
   committed batch reference closure. Only then unlink `events.bin` and fsync
   its private directory. UUID directories may remain; payload bytes do not.

The reader and backup depend on pinned immutable segments, not the removed
original. An open descriptor, missing pin, corrupt/missing segment, partial
verification, changed inode/permissions/content or held lock never authorizes
deletion. Failure remains an operational/audit problem, not model error.

Crash cleanup has no age-based deletion:

| Crash boundary | Recovery / cleanup rule |
| --- | --- |
| Before the first descriptor is published | The unattached original is an unpublished orphan. Do not delete automatically; private evidence must be investigated and preserved/pinned under explicit recovery authority before disposal. Directory age is not proof. |
| Open descriptor published, process still alive or identity uncertain | Preserve original, do not freeze or delete. Existing quiescence protection applies. |
| Open descriptor published, owner proven quiescent | Verify its complete frame prefix and retained tail, seal as `sealed_unfinished`, pin all segments and the new descriptor atomically, then verify and remove the duplicate original. Do not invent a provider terminal frame. |
| Segments written but descriptor publication failed | Keep original. The last pinned open descriptor remains the authority; recover using the previous row, not the orphan unpinned sealed blob. |
| Sealed descriptor published but process dies before unlink | Startup/before-backup recovery walks the retained archive chain and retries verified duplicate cleanup. Missing originals are an idempotent no-op. |

No broad filesystem sweep removes unpublished or unrelated files. The original
unpublished-before-start orphan contains only its initial prefix/start metadata;
request capture and inference have not begun because publication is synchronous.
Large crash spools are attached to a pinned open descriptor and follow its
quiescent recovery rule rather than the unattached-orphan rule. The original
spool's lock, private permissions, no-follow checks, byte bounds and frame fsync
before parsing remain. Per-block capture still does not checkpoint batch state.
Cleanup adds only linear byte verification at attempt boundaries, not work
proportional to the square of the stream length.

## Known-Refusal Startup Recovery

Real `ReviewApplication.recover` first proves the owner quiescent and freezes
open archives. The executor then examines the last attempt for the current
child batch/unit/request identity. A terminal `rate_limited`, `overloaded` or
`quota_rejected` must match the retained typed, cleanup-confirmed refusal. There
must be no later attempt start, later raw event or unparseable partial tail.

When this proves no new request was sent, the step becomes `transport_pending`,
with its private proof pointer. It does not become a model answer or repair
round; no request is sent during startup. The child retains interruption history,
and manual resume creates a new child attempt. If proof is missing or conflicts,
the old uncertain-dispatch acknowledgment requirement remains.

If a saved wait was open at process death, mark it stopped/unconfirmed and keep
the observed seconds as recorded. Do not invent elapsed time or grant another
automatic wait allowance of that category. A manual resume does not refill it.

Account cooldown allowance exhaustion is now `local_admission` with fixed detail
`rate_wait_exhausted`, shown as account rate-wait exhaustion. It does not inherit
the last overload's HTTP status or failure payload. The existing rate-limited
stop code and operational failure domain remain.

## Retry Consent And Zero-Usage Accounting

Start rejects `transport_retry_enabled=true` for non-API routes with
`review_transport_retry_api_only`, both through the native owner and HTTP,
including idempotent Start replay. The subscription checkbox is disabled and
described as API-only. Preview/confirmation/report hide both API retry limits
for subscriptions. API default-off consent and independent content repair
configuration remain unchanged.

Each new reservation records its exact charged logical call, input bytes and
image bytes. A confirmed empty refusal settles tokens/cost to known zero and
refunds those three charges exactly once. Physical attempt counters and private
evidence are retained. Recovered proof also reconciles a prior unknown-outcome
settlement when its recorded values are all zero or unknown. Any positive usage
conflict fails closed rather than being erased.

Refused A attempts reuse the same frozen image preparation on manual resume.
Already downloaded image bytes remain actual acquisition usage, but the same
immutable images are not downloaded and charged again for the refusal. A later
successful model answer consumes its normal charge. Unknown outcomes, partial
responses, content errors and repair rounds are not made free.

Old records remain readable. A legacy reservation without the new exact charge
metadata is not retrospectively assigned invented byte counts. Missing historical
usage settlement metadata is handled conservatively. This compatibility edge is
not a migration of old trials or evidence. The reviewer reports no review tables
in production; this batch does not access or alter that database.

Three unchanged behaviors explicitly accepted as known:

1. A refusal pauses the whole serial batch, not only one candidate or account.
   Previously completed results remain retained.
2. Manual resume never resets cumulative automatic retry counts or wait budgets.
3. A 429 without a parseable JSON refusal body does not prove zero usage. It is
   not automatically resent and is classified as outcome unknown.

The third rule concerns eligibility and accounting; displaying HTTP 429 alone
must not be interpreted as proof that the request was safely rejected.

## Scope And Subsequent Work

The overload delay table remains 5, 10, 20, 40, 80, 120, 180, 240, 300, 360 seconds,
at most ten resends and 1800 cumulative wait seconds. Rate limits remain six
resends and 900 wait seconds. Valid Retry-After is a minimum; no early send to
fit a remaining allowance. True first 429/529 evidence must be retained and
reviewed; offline fake cases do not establish a real-provider observation.

After first-batch review and commit, the second batch implements focus/migration
and bounded concurrency together, with separate diffs, evidence and commits:

- Three focus fields; entry/exit compatibility without analysis fallback;
  explicit multi-tranche period binding; automatic/model paths share one owner.
- One-time representation conversion preserving IDs/source/time/history, with
  per-row read-only plan first and explicit confirmation. No legacy single
  override or receipt conversion in the absence of any actual source object.
- Only synthetic production-shaped fixtures: 227 links, 55 thesis updates,
  nine entry/addition links and three manual links included in re-review.
- API default four, range 1-12; subscription one per account across batches and
  processes; 529 account-wide pause and staggered recovery without changing each
  request's own retry budget.
- Dependency scheduling/shared-A deduplication, atomic accounting, cancellation,
  resume, generations/leases and progress. Linear checkpoint total size;
  worst-case admission bound; bounded maintenance/backup scan. Measure a full
  100-article batch with repairs and twelve concurrent streams' fsync delay.

The second batch must not treat `max_calls` as a bound on physical attempt
history: confirmed-empty refusals are refunded, including manual resumes.
Admission/state sizing must account for bounded automatic resends and separate
retained attempt history from the compact current-state representation.

Real-copy migration rehearsal and production execution require separate consent.
Internal API streaming, MCP and real-App acceptance are later changes, not this
batch. MCP must reuse the same permissions, owner and idempotency guarantees;
Skill instructions cannot replace them. EIR-010 stays open with original tests.

## Review Evidence

Root: `~/arkscope-reviews/sa-app-safeguards-v3-20261111/`.
The final index contains complete SA, shared transport/runtime, frontend/build,
desktop/mobile browser checks, real-shaped archive metrics, mutations, all red
runs, preserved original artifacts and a baseline-to-candidate patch.

`R01-ACCOUNT-DIAGNOSIS.json` and its accompanying report explain historical
orphan/uncertain counters versus current quarantine, using frozen execution
reports and read-only gate bookkeeping. No scoring or answer files are required.
