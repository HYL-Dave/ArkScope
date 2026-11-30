# Transport Cleanup Result Isolation (V1)

Candidate for reviewer Fable 5.2, isolated worktree 7432, base `6af00457`.
This supersedes only the treatment of duplicate-spool cleanup errors in the
reviewed v3 safeguards. It does not change prompts, acceptance rules, retry
consent/limits, timeouts, concurrency, archive validation or result accounting.
No submission until this fix is reviewed and submission is explicitly notified.

## Failure Boundary

The immutable, pinned archive is authoritative. Deleting its redundant source
spool is maintenance, not part of deciding whether a transport returned an
answer. Previously, a cleanup exception after publication became `ArchiveError`,
discarding a known response and blocking recovery and backup.

Both completion and historical recovery now call one small cleanup guard in
`article_review_executor.py`. It catches exceptions from `remove_pinned_spool`
only. It neither deletes files itself nor changes the deletion routine. No
exception is converted into a provider failure, unknown usage, content repair,
new transport request or permission to retry.

| Operation | Failure behavior |
| --- | --- |
| Frame writing and fsync | Fail closed, unchanged |
| Segment sealing and descriptor publication/pinning | Fail closed, unchanged |
| Freezing an open journal and publishing its complete closure | Fail closed, unchanged |
| Verifying/deleting a redundant spool after publication | Warning; keep the transport outcome and allow later cleanup |
| Reading required evidence or writing results, usage or a backup | Fail closed, unchanged |

The guard catches `Exception`, not process exits or cancellation signals. It
does not mask failures of the actual store or archive needed by a caller. For
example, failure to obtain a cleanup-only database lock is nonfatal; an ongoing
database outage can still block necessary result writes or backup.

## Evidence And Warning

`remove_pinned_spool` retains all v3 checks: sealed status, complete pinned
closure, segment/frame hashes, original-byte equality, private permissions,
exclusive lock and stable inode/content. Failed verification means no deletion.
If an error occurs before unlink, the original stays. Recovery retries through
the existing archive pointer/chain; no separate mutable cleanup index is added.

If unlink already succeeded and a later cleanup operation reports an error,
the original may already be gone. It is not recreated or treated as a lost
response: the verified pinned segments remain available. The next recovery's
existing missing-original handling is idempotent. Tests cover this boundary as
well as failures before deletion; the underlying unlink/fsync order is unchanged.

A WARNING is emitted by logger `src.sa.article_review_executor`:

```text
review_transport_cleanup_deferred batch_id=<root batch> archive_sha256=<descriptor digest>
```

These are host-owned identifiers for locating the private evidence. No exception
message, traceback, request/response text, filesystem path or credentials are
logged. No new database write is required to report a cleanup-only storage lock
failure. The warning uses the existing runtime logging channel (API/sidecar
stderr or its configured log sink; native host uses its existing log setup).
Log retention remains the runtime operator's responsibility; this is not a new
progress field, model answer, repair-feedback field or cleanup-success record.

## Regression Evidence

New tests use real `ReviewExecutor`, `ReviewApplication.recover` and checkpoint
backup/restore owners with synthetic data and fake inference:

- Successful A/B, exact retained answers and usage, no duplicate send, including
  file-lock, permission, database-lock, validation and unexpected cleanup errors.
- Known rate, overload and quota refusal remains `transport_pending`, retains
  physical attempts and refunds logical call/input/image charges correctly.
- Persistent cleanup failure permits manual resume, startup recovery, backup and
  reading restored evidence; healthy later recovery removes the retained spools.
- Actual process death after a refused terminal frame: startup freezes and pins
  `sealed_unfinished`, preserves the refusal outcome, defers cleanup, never sends.
- Post-unlink failure retains the archived response without sending again.
- Frame/fsync/seal/publication/freeze failures still stop their required paths.
- Warnings contain only fixed text and host-owned identifiers.

Mutation probes remove cleanup isolation in both paths, remove the warning, and
leak an exception message; each must produce assertion failures, not collection
errors. The v3 36 mutations are also rerun. All red runs remain in
`~/arkscope-reviews/sa-app-safeguards-v4-20261111/` alongside the full SA,
frontend, build and preservation records. Old evidence is not rewritten.

## Deferred V2 And Other Boundaries

Historical chain traversal, empty UUID directories and synchronous sealing/
cleanup verification retain their v3 behavior. The second batch must avoid
rechecking already-cleaned attempts, address empty directories, and include the
two segment readbacks plus original comparison and sealing in twelve-stream
latency measurements. Those costs belong with bounded checkpoint/maintenance
storage, not this correctness-only patch. This fix claims no improvement to
historical scan complexity or parallel-stream latency.

Old v3 execution records are not rewritten or silently promoted from unknown to
completed. No model calls, gold/grading reads, production database access, master
edits, push, deployment or old-evidence deletion are part of this work. EIR-010
remains open. Focus/migration, bounded concurrency, real-copy rehearsal and App
acceptance retain their existing review and authorization gates.
