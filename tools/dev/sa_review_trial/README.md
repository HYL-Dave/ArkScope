# Development-Only Article Review Trial

This is an explicitly invoked Python library, not a product command, service,
API, MCP tool, UI action or configuration option. Importing it does not issue a
grant or dispatch anything. No real authorization is distributed with it.

## Operator Boundary

1. Obtain the phase-specific user approval, then freeze the reviewed commit,
   source identity, pairings, inputs, builders, validators, limits and
   expiry. Actual account references and all artifacts remain private.
   Synthetic grants require all eight pairings. Real grants require a nonempty
   duplicate-free subset and a user approval reference for every selected row;
   `matrix_report` retains excluded or unattempted rows as `not_run`.
2. Explicitly create a new private `TrialLedger`. Its instance ID is part of the
   typed `TrialAuthorization`; a file or receipt alone cannot issue it. `issue`
   also requires a `TrialApproval` bound to the complete manifest digest, phase
   and dialogue approval reference. Never reconstruct missing state to resume.
3. Use `TrialRunner` as a context manager. Call `run_stage` serially for planned
   stages, with the existing credential/token store implementations. They alone
   read credentials in memory; do not print bindings or inspect secret storage.
4. Synthetic Stage B requires persisted, formally validated Stage A evidence. Pixel
   failure does not block B and does not repair or replace A. A consumed attempt is
   never retryable, including a lost response. Three consecutive failures stop
   that row. Unknown usage retains the complete reservation for that dimension.
5. A budget pause preserves state. Only a separately approved, append-only
   `top_up` can resume it. Closing, expiry, code changes, cancellation or crashed
   session recovery permanently closes the grant. Do not catch a blocking bug
   and continue the trial. Old grants cannot be reissued into a new ledger.
6. End the synthetic context, report and stop. `private_capability_receipt`
   requires both validated stages and the separately validated pixel probe; it
   does not write an App admission source or authorize real-content execution.
   The real phase requires a newly approved typed grant.

`stages.build_request` and `stages.validate_result` call the unchanged production
builders and source-bound validators on already prepared private inputs. They
do not acquire articles/images, access a production store, apply relationships,
or promote results. Structural/source validation is not a pixel-probe verdict:
never use the unit tests' permissive fake validator as a capability check.
`synthetic.prepare_inputs` and `stage_plans` freeze the local chart, normalized
RGBA bytes, rubric and reviewed builder/validator. Use only those callbacks for
synthetic execution. The runner checks those pins before reserving/sending.
Rubric v5 uses the approved subject, numeric-token, metric-prefix, negation and
image-citation predicates rather than fixed sentences, and checks contradictory
quantities. Negation is checked in every sentence or semicolon-delimited clause
containing the accepted number, even without a metric prefix. ASCII/fullwidth
semicolons split clauses; decimal points and thousands commas do not.
A wrong/missing pixel answer is separate from formal A validity:
B uses the entire actual validated A dossier, including any retained gaps.
Invalid formal A blocks B; source-valid incomplete A now proceeds under the
round 5L per-conclusion accounting contract below.
The private ledger retains the raw A result and complete scoring input (dossier,
probe pins, rubric) plus pass/fail and a bounded reason code. `matrix_report`
shows `a_validation`, `pixel_assessment` and `b_result` separately. Its overall
stage status summarizes formal validation, not capability approval. No failed
pixel row can obtain a private capability receipt, even when B succeeds.
Opus may report a suspected scoring error for the user to decide, but the
program never repairs the score or issues a replacement receipt automatically.
This probe only checks image reading ability; it is not a general semantic or
model-quality certification. V5 does not evaluate arbitrary quantifiers or
resolve cross-segment negation: a separate sentence or clause refuting the number without
repeating the accepted number can escape this check. The conservative
other-claim contradictory-number check is unchanged.
Only the image reveals the answer in Stage A. Stage B may repeat that row's
actual validated A claims, as required by the dependent-stage design.

`draft.make_draft` prepares an **unsigned, non-executable** planning artifact.
It never opens a credential store, creates a grant ledger, signs an approval or
calls a transport. Package versions use existing runtime metadata helpers.
Unavailable auth/registration revisions remain unconfirmed; input templates
are hashed separately from final route-bound inputs and actual requests.
Resolve these prerequisites and re-freeze after review and separate user go.
The draft's dated price basis is the conservative public API-equivalent minimum
accepted in the 5B review, not verified subscription billing. Its limits are not
approval to spend. Expired drafts require a new reviewed draft, not an extension.

The grant carries input/output limits independently. Use the approved planning
formula, twice estimated usage plus one existing reservation, when freezing
actual limits. No automatic increase exists. Claude SDK reservations retain the
existing APPROXIMATE label: the CLI budget is not a strict total-token cap.
API USD usage can remain unknown; never interpret it as zero cost.

## Round 5E Minimal Protocol Probe

The separate `probe` phase requires exactly four approved lower-cost pairings,
one per channel, and two single-use stages each. `probe.prepare_inputs` and
`probe.stage_plans` bind the production builders/validators and fixed inputs.
A uses the frozen synthetic pixels. B uses a fixed, locally validated synthetic
dossier, explicitly identified as fixture evidence, independent of A's result.
Use only `probe.build_request` and `probe.validate_result` callbacks. A formal
failure does not block this fixed B, but a closed grant, cancellation, refresh
failure or budget pause still blocks dispatch. No retry or fallback is allowed.

The pixel probe misses a negation in a separate sentence that does not repeat the expected number.

Probe reports have four rows and label B's fixed input mode. Probe grants cannot
produce a private capability receipt even if all stages and pixel checks pass.
They never authorize the separate eight-row synthetic rerun. Both require fresh
phase-specific user approval after review; this implementation issues neither.
`draft.make_draft(..., phase="probe")` prepares only an unsigned plan.

## Round 5L Partial Evidence

B canonical schema 3, validator 4 and prompt 6 require complete gap accounting.
The host binds stable gap IDs to each exact validated dossier hash. Every
represented conclusion must account for all required gaps; missing, extra,
duplicate or stale references invalidate the whole B result. Only the final
system notice appended by A validator 2 is exempt; same-name upstream/model gaps
remain assessable. Reading prompt 4 retains the separation of unread supplied material from
absent facts and system coverage metadata. No gap-code materiality shortcuts.

Material/unresolved impacts permit abstention or an insufficient event
alternative, not a completed classification. An unresolved rival blocks a
unique event selection. Existing source, counterevidence and eligibility rules
still apply. Incomplete dossiers are retained for audit and same-batch recovery,
never entered into the complete cache. No repair, extra retry or live authority.

The fixed B probe now declares a second image with no available pixels and a
normal failed preparation outcome. Normal A validation constructs its genuine
partial dossier. The first frozen chart and scoring rubric stay unchanged.
`matrix_report` includes A evidence mode/model-gap count, B accounting status and
the validated assessments. Both phases remain disabled until separate approval.

Wire schemas use versioned delivery and provider projections; responses are
decoded to the full original canonical schema before semantic validation.
Claude SDK's provisional Anthropic projection follows
the user's ruling, not verified native CLI internals. Actual CLI acceptance is
a later authorized probe condition. Failure metadata contains bounded typed
classifications, never provider message text, headers or request contents.

## Host-Resolved Delivery

All four adapters use the same source-bound delivery projection. A returns exact
quotes within named paragraphs and available image ref IDs. The host computes
Unicode offsets and restores version/hash fields. Zero or multiple exact quote
matches fail, including overlapping matches; no normalization or first-match
repair is permitted.

B uses the General or Transaction schema selected by the frozen unit. Targets,
citations and gaps use host refs, but claim coverage, judgments and assessments
remain model-authored. The host restores canonical objects and event identity.
Unknown, duplicate and cross-article answer references fail. Both the compact
answer and the expanded canonical result must fit their existing byte/count
bounds. All canonical semantic validation, persistence and apply-time checks
remain in place. Anthropic API B remains non-strict with auto and the existing
exclusive tool/text-JSON delivery policy; other transport policies are unchanged.

The synthetic event fixture includes one candidate plus an independent market
target and a real missing-image gap. It exercises both target and event gap
accounting, but does not certify multi-candidate competitive selection online.

## Round 5D Refresh Boundary

Preparation remains unsigned: do not create a live ledger, call `issue`, log in,
refresh tokens or call a model during this round's preflight. The pure helper
`refresh.official_refresh_preflight(record, now=utc_datetime)` classifies an
already loaded record as `ready`, `refresh_required` or `unavailable`. It does
not load a store, change the record or grant authority. Unknown expiry, missing
renewal tokens, legacy records and missing plan permission are unavailable.
`refresh_required` is a prerequisite for a later approved execution, not a
request to refresh during preflight.

For a separately approved execution, pass the normal credential and token store
objects to `TrialRunner`, with `official_refresh_credential_id` set to the bound
registration reference **only in the private operator**. Omitting this parameter
denies entry to the official refresh path, even for a currently fresh record;
the normal path may decide to renew it. No account ID or alias belongs in this repository.
The runner wraps those objects; it does not replace the normal token storage
backend, acquire credentials by another path or install global auth hooks.

The single exception is a successful normal official refresh save for that
registration, inside the current reserved ChatGPT stage. The proxy checks the
exact `refresh_review_registration -> refresh_official_locked -> _save` code
objects and the actual renewed record. It also checks the active scope and
explicit bound registration at the official path's `load` checkpoint, before
remote renewal; missing/wrong permission cannot rotate tokens and then discard
them at `save`. It revalidates the current admission and
stored identity, and permits at most one save through that attempt's proxy.
It delegates the save to the normal store interface. Normal credential/token
store I/O runs without the guard lock. The lock protects the final scope check,
durable save intent and one-shot admission, not the backend operation. The scope
is revoked when the stage exits, including timeout and cancellation; an escaped
proxy or late refresh worker cannot obtain new save admission after revocation.
Closure does not wait for an admitted token-store operation to return.

A save admitted and journaled before revocation is already in flight. Its backend
call may begin or complete after closure; an ordinary synchronous store interface
cannot cancel it atomically. Until it returns, report the durable intent as
uncertain, not as proof that storage was unchanged. A late success/failure may
update refresh evidence but never reopen the grant or dispatch a model call.
This is not a guarantee that all physical token writes cease at cancellation.

This is **successful refresh only**, not general credential maintenance.
Invalid-grant/invalid-token handling may normally clear a local registration by
saving a signed-out record. That clearing save is rejected here. Every other
save, every delete and every Settings mutation through the guarded interface
closes the authorization before raising `TrialGuardViolation` (a
`BaseException`, so provider `Exception` handlers do not swallow it). Catching
the violation does not reopen authority. A refresh failure before any save is
also terminal, including observation failures, missing tokens and preflight
timeout. There is no automatic retry, re-login, clearing, fallback or new grant.

The ledger persists `token_refresh` save intent before entering the token store,
then confirms success immediately after return, independently of model result
validation. `matrix_report` includes these fields on every matrix row:

- `token_refreshed`: whether at least one save returned and was durably confirmed.
- `token_refreshed_at`: latest confirmed save time, as UTC Unix seconds, or null.
- `token_refresh_attempted_at`: latest save-intent time, or null.
- `token_refresh_uncertain`: a save intent lacks confirmation, including a store
  exception or process death between the two independent storage transactions.

A false refresh boolean with `token_refresh_uncertain=true` does **not** mean
the token store was unchanged. Stop and report that uncertainty; never retry or
infer success by inspecting tokens. Recovery preserves the intent and closes
the interrupted grant. Refresh evidence contains only bounded status values
and timestamps, never tokens, token hashes, provider errors or registration
metadata. A later model failure or cancellation cannot erase confirmed refresh.

### Private Operator Handoff

Regenerate the private operator and unsigned draft in a new private directory
after the parent has finalized the core/budget/version changes. Re-freeze source
identity, runtime pins, inputs and callbacks; do not edit previous evidence or
extend an old draft. Replace the old load-only execution wrapper with the
runner's scoped guard, not with a permanently writable wrapper. The existing
private DB/Settings audit must remain installed: it should call
`runner.block_settings_write()` on unexpected Settings writes during execution.
Credential methods other than `get`/`list` are denied by the runner itself.
For read-only preflight, `TrialStoreGuard` can supply read-only proxies with a
private stop callback; it never enables refresh by itself.

Do not expose raw store references to execution callbacks. These proxies do not
monitor unrelated processes, raw DB/file writes or code that deliberately
bypasses the passed interfaces. Keep the private operator's existing database
snapshot/audit checks. Export refresh reporting from the durable ledger even
when execution fails or is interrupted. No live approval is issued by this
handoff, and the frozen deployment and prompt files remain unchanged.

## Real-Content Offline Preparation

The real-content helpers are development-only glue around the same production
freezer, image preparation, grouping, builders and validators. They do not add
a product entry, a default production database path or a general provider client.
Implementation and offline test approval are not authority to read formal data,
acquire article images or dispatch a real-content task.

The operator must separately obtain approval to freeze explicitly selected
cases in a caller-owned query-only read transaction. Image preparation requires
its own typed approval of the frozen inventory, expiry and byte limits. The
existing public-image transport and decoder remain responsible for URL/network,
format and resource validation. More than 12 image references per article is a
preparation blocker, not permission to silently truncate the article. Failures
remain visible as normal image-preparation gaps.

`real_inputs.PreparedRealInput` retains every case packet and one source-bound
image preparation per unique article. Conflicting snapshots of the same article
are rejected instead of merged. `real` derives per-article A stages and
per-case/unit B stages through `comparison_units` and `_project`; B depends only
on the actual validated A dossiers belonging to that unit. A valid partial
dossier remains usable with the existing full per-conclusion gap obligations.
An invalid A prevents its dependent B without a model call or reservation charge.
Other assembly/admission errors and existing budget/identity/refresh/audit guards
remain blocking. No response repair or outer retry is added.

The scheduler is single-launch. A budget pause preserves the existing ledger but
does not automatically resume, top up, retry or issue a replacement grant. The
reviewed private operator must retain the caller-owned run notes and produce its
report in finalization, including when a later guard aborts after earlier skips.
Any future resume entry needs separate review; re-entering consumed stages is
rejected.

`real_draft.make_real_draft` only plans from explicit prepared inputs and numeric
request ceilings. The expected future inventory (20 cases, 43 unique articles,
37 units) must be recounted at actual authorized preparation, not asserted from
offline fixtures. It freezes all eight pairings and uses 2E+R in each token
dimension. B payload hashes remain unknown until actual A and route binding;
ceiling-based estimates are disclosed assumptions, not measured token cost.
The report separates actual usage from reservation accounting and does not
reproduce source bodies, model prose or provider errors.

No real-content authorization is shipped. Actual source selection, image
acquisition ceilings, synthetic capability evidence, per-row user approvals and
the final private operator still require review before any real trial. A
successful four-channel probe alone cannot supply that authority. The earlier
probe/synthetic grants and ledgers cannot be reused, and adding these helpers
changes the source identity for future freezes.

Deferred limitation: an event candidate with no dossier claims cannot satisfy
the canonical requirement that each alternative cite at least one item. Its
event unit therefore remains fail-closed. This work does not invent a citation,
drop a candidate, relax the validator or retry it. Also, single-candidate
synthetic coverage does not establish multi-candidate competitive-selection
quality; that requires separately authorized evidence.

### Isolated Parallel Rows

`parallel` binds one approved full eight-pairing plan to eight independent row
grants. `ParallelTrialGroup.authorization` is a non-issued `TrialAuthorization`
template; its ledger identity is group metadata, never a shared worker ledger.
The template retains its actual `synthetic` or `real` phase. Probe groups are
not supported, and ordinary synthetic grants still require the full matrix.

The API is `make_group(authorization, bindings=tuple_of_RowBinding)`,
`restore_group(raw)`, `derive_row(group, row_id)`, and
`issue_row(ledger, group=group, row_id=row_id, approval=approval, now=now)`.
Each `RowBinding` fixes the original row ID, child authorization ID and exact
child ledger instance ID; all eight bindings must be distinct and complete.
`group.sha256` covers the serialized template and bindings. Serialization uses
`model_dump(mode="json")`; neither restoration nor derivation issues authority.

Issuance requires an exact in-memory `ParallelTrialApproval(group_sha256,
approval_reference, phase)`, current code/time pins, and an empty matching row
ledger. It returns `IsolatedRowAuthorization`, containing only the selected row,
its original budgets/stages, and the group ID/digest. Real row approvals remain
required. Ordinary `controller.issue` cannot issue this child type. Reusing a
row ledger, changing the group under its original approval, or passing an
approval dictionary is rejected; no replacement grant or retry is implicit.

The private operator must use a fresh process per row because its audit hooks
are process-global. Each worker enters its own `TrialRunner` and runs stages
serially, with budget preflight before callbacks. The coordinator waits for all
workers independently without retrying failed rows or aborting siblings.
Existing ledger locks, unknown-usage reservations, row failure limits and
permanent closure remain in force. Process isolation does not replace shared
credential-refresh locking or group-wide audit reconciliation. Aggregate only
the worker's bound row from existing bounded reports; keep canonical raw data
private and never issue real-phase capability receipts.

## Security And Release

This is a trusted local operator boundary, not a sandbox for arbitrary Python
code, monkeypatches or owner-controlled filesystem rollback. The private ledger
uses process locks, atomic replacement and fsync; restart/reload never resets it.
Production imports and all external activation sources remain closed. Successful
private evidence must not be copied into product admission without a separate
user decision.

EIR-008 blocks release until the actual artifact excludes this directory and
contains no activatable special-admission path. Source checks are not packaging
proof. If exclusion cannot be established, remove the entry before release,
retaining its Git history and audit evidence.
