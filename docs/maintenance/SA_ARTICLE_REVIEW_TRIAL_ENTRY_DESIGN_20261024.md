# SA Review: Temporary Trial Entry Design

Status: sanitized original design, with the approved Round 5A implementation
scope appended below. The original proposal is retained for traceability.
This document does not authorize a model call or release the real-data phase.

## Intent

Enable the approved eight model/channel pairings through the application's
existing review pipeline without changing Settings or active accounts. Keep
normal application admission intact. Make trial access temporary, bounded,
and demonstrably unusable after closure.

The reviewed starting point is
`a36dea287b1d873bb8f7ff89e73345dc3a4b2863`. Implementation requires a separate
reviewed patch and a newly frozen revision before any trial starts.

## Approaches

- Selected: a dedicated local trial entry using the existing review engine.
  It accepts the approved pairing explicitly, with a separate first-probe
  authorization. It does not impersonate the globally active credential.
- Deferred: product Settings and UI for selecting accounts and launching trials.
  This broadens product behavior and is not needed for this trial.
- Rejected: change active accounts, mutate Settings/environment per pairing,
  fabricate live-passed receipts, or use fake-client/test-only admission for
  real transports. None is an approved workaround.

## Existing Constraints

- `article_review_route._capture` selects the active credential, not an explicit
  approved credential ID.
- `resolve_review_route` obtains model and effort through the task route.
  That route supports environment overrides as well as Settings; it is not a
  trial-manifest interface.
- Real adapter dispatch requires a matching `live_passed` capability receipt.
  A separately bounded first-live probe path is missing.

## Reuse and Isolation

1. Reuse production request builders, prompts, result schemas, validators,
   adapters, token reservations, and usage accounting. Do not build a second
   provider-call implementation that would make trial results unrepresentative.
2. Add explicit pairing/account selection only within the trial authorization
   boundary. Normal application selection and its live-admission requirement
   retain their current semantics; shared files may need reviewed changes.
3. Use only the eight approved model/effort/channel combinations and the exact
   private account bindings. Account IDs and aliases remain outside the repo.
   No spare account, legacy OAuth, automatic login, or provider/model substitution.
4. Credentials are consumed only by the normal authentication implementation.
   The operator/agent does not inspect secret fields, token files, or keyring
   contents. Logs and artifacts must not contain credentials or auth URLs.
5. Do not alter prompts, builders, result schemas, deployment pins, production
   data, or normal application settings as part of this entry patch. If needed,
   stop and request a separately reviewed scope change.

## Proposed Temporary Authorization Lifecycle

The default is closed. A trial manifest and a capability receipt are evidence,
not authority to open the entry. A separately approved, typed authorization
must bind the trial identity, phase, frozen code/configuration, exact pairings,
input or deterministic builder identity, limits, and an explicit validity end.

- Synthetic and real-content phases require distinct authorizations. Finishing
  synthetic closes that phase and returns control to the user. Success never
  automatically starts real-content calls.
- Each synthetic pairing permits Stage A once and Stage B once. Stage B requires
  that pairing's actual formally validated Stage A output. Per the 5C ruling,
  pixel failure does not block B; formal failure does. Pixel assessment and its
  input remain private evidence, and failed pixels cannot grant a capability
  receipt. No outer retry or repair.
- Record an attempt durably before dispatch. Failure, cancellation, or unknown
  response delivery consumes the attempt; it cannot be reset by restarting the
  process, reloading the manifest, or reusing an authorization identifier.
- Serialize execution and reject concurrent or duplicate use of an authorization.
  Admission consumption and accounting must not depend on in-memory flags alone.
- On normal phase completion, explicit cancellation, expiry, or a blocking bug,
  close the authorization. Closure rejects further dispatch even if some quota
  was unused. A process crash must not allow automatic resumption: recovery must
  fail closed, retain charged attempts/reservations, and require explicit review.
- Budget exhaustion suspends dispatch and preserves progress. Any later top-up
  needs the user's explicit approval and an audit record; there is no automatic
  increase and no resetting previously consumed usage or attempts.
- After the real trial finishes or is terminated, close its entry authorization
  too. A future trial needs new approval; old manifests/receipts cannot reopen it.

These are proposed enforced controls, not a claim that a terminated process can
execute cleanup. Crash safety must come from persistent admission state and
fail-closed recovery, not only a `finally` block.

## Evidence Is Not Authorization

Create a successful capability receipt only after the required synthetic stages
and their checks actually succeed for that exact pairing. Retain failures and
unknown usage honestly. A live-passed receipt does not grant real-trial approval,
change Settings, authorize production writes, or unlock general provider access.

Keep versioned code and audit evidence for review. "Close after use" means
revoking the temporary execution authority, not deleting evidence, removing
accounts, or pretending an unused general bypass is safe. Do not leave a global
unsafe flag, a reusable bootstrap allowance, or an enabled UI toggle behind.

## Budgets and Data Boundaries

- Stopping a batch cannot undo provider usage for requests already sent.
- Count downloaded image bytes separately from normalized image bytes sent to the model.
- Report cache reuse separately; it is not a measured cost saving.

- Preserve the user's input/output budget formula independently per dimension:
  estimated usage times two plus the existing single-call reservation.
- Claude SDK phase limits remain Sonnet USD 1 and Haiku USD 0.2. Preserve the
  existing approximation disclosure for subscription token reservations.
- Freeze actual numeric limits before dispatch; missing rate/reservation inputs
  are a blocker, not permission to invent limits or report unknown usage as zero.
- The real phase still requires separate release. Until then, do not copy/read
  the production SA database or fetch real article images.
- Never read the sealed-answer directory, including to verify its hashes.
- Never apply decisions, write article relationships, or promote trial results.
- Private results and authorization evidence stay outside the repository.
  Retention/deletion still follows the user's separate instructions.

## Required Acceptance Evidence

Offline tests must demonstrate:

1. All eight explicit pairings can be resolved with fake credentials without
   changing Settings or globally active accounts; unapproved substitutions fail.
2. No authorization, wrong pairing/phase/hash, expired, closed, duplicate, and
   concurrent authorization uses fail before a fake transport is invoked.
3. Each authorized synthetic stage can dispatch only once. Failed/unknown calls
   consume their attempt; Stage A formal failure prevents Stage B; restart cannot reset
   usage, attempts, or a closed grant.
4. Existing production gates still reject unverified pairings. Trial dispatch
   uses the same request content, controls, validation, and accounting as the
   corresponding reviewed production path.
5. Synthetic success generates evidence but cannot unlock the real-data phase.
   Closure remains effective even with a valid live-passed receipt.
6. Budget pauses retain progress and reservations. No dispatch occurs before a
   separately authorized top-up; no provider credential leaks into artifacts.

After offline implementation and review, freeze the new revision and relevant
hashes before synthetic calls. Report synthetic results and stop. Obtain the
user's real-phase release separately. After each phase, include evidence that
the closed authorization is rejected, using a no-network check.

## Original Design Checkpoint

Documentation only. No runtime change, model call, image fetch, account change,
production SA data access, or trial authorization has been performed by writing
this design. Detailed implementation planning follows design review.

## Round 5A Ruling (Supersedes Draft Status)

The user approved offline implementation of this design, with default-closed
and permanently consumed authorizations. No live authorization is issued in this
round. All issuance, pairing inputs and execution controllers live outside
`src/`, under `tools/dev/sa_review_trial/`; product code never imports them.
Only typed in-process interfaces may be injected. No environment, configuration,
Settings, database flag, CLI argument or file existence may enable a dispatch.
The explicit account-binding helper uses the existing authentication code, not
an agent-visible secret export. The ordinary resolver signature and selection
remain unchanged.

Claude's additional prepared-control gates use the same per-dispatch authority;
the normal parameter declarations and default-deny runtime gate stay closed.
No provider request, serializer, prompt or result schema is replaced. Private
synthetic evidence is never loaded into App admission. It can be considered for
product admission only under a separate user decision.

Release is blocked until the actual distributable excludes the development
entry and has no activatable special-admission path. A disabled setting is not
proof. Verify production imports/entry registries and artifact contents. If
isolation cannot be proven, remove the entry before release and retain Git
history and audit evidence. EIR-008 tracks this prerequisite (5B corrects the
previously reused, retired EIR-007 identifier). The current
Electron shell still starts `src.api` from the source checkout; there is no
completed package-exclusion mechanism.

The ledger is owned by the local operator, not a protection against an attacker
who can rewrite Python or roll back the entire private filesystem. No remote
route, CLI, configuration parser or model response can mint an in-memory grant.
Authorization files alone cannot issue or reset a ledger. Attempt accounting
uses an instance-bound private ledger; opening never initializes missing state.
