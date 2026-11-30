# Analysis Links And Article Focus V2

Status: Implementation authorized by the user on 2026-11-11, after review by
複核者（Fable 5.2）. Migration on a real copy, production access and deployment
are not authorized. Supersedes the choices and dual-contract proposal in
`SA_ANALYSIS_LINK_FOCUS_20261110.md`; that document remains historical evidence.

## Meaning And Scope

`entry` means joining a holding period, `exit` means complete removal, and
`update` means addition/trim of an existing position. General analysis has null
role/subtype/event binding. Content labels (`primary_thesis`, `substantive_update`)
are independent: assessment changes need not be trades. No-action analysis must
be saved as a stock relationship and may become the latest analysis. It creates
no portfolio event. Our own investment recommendation is explicitly out of scope.

The changes involve `sa_capture_store`, holding-period linking/maintenance,
review validation and relationship owner/projection, native/extension consumers,
read API/tool contracts and frontend. Removing only the review guard is unsafe.

## One Representation And One Migration

Keep one relationship authority (`sa_pick_article_links`), with nullable `role`.
Do not invent an `analysis` action role or maintain two active contract versions.
Add an explicit relationship kind (`action`/`analysis`) and enforce one set of
checks: analysis has null role/subtype/event ID/action anchor; action has valid
entry/exit/update and its portfolio-fact binding. Keep stock/holding-period and
provenance bindings on both. Incidental mentions are not analysis links.

Retain action uniqueness rules and add analysis uniqueness per active
lineage/period/article. Multiple analyses per period remain valid. If the proposed
conversion violates uniqueness, preflight stops with a before/after conflict list;
it must not silently delete, merge, revoke or renumber rows. Current lineage-based
storage requires an explicit deterministic period binding for multi-tranche
holdings, and period/article deduplication in presentation.

Reviewer-reported production census (not re-read by this work): 227 links,
55 automatic `update/thesis_update`, 9 automatic `entry/addition`, and 3 manual
links (2 exit, 1 update/trim). These are a dated baseline, not migration constants.

| Existing representation | New active representation | Review status |
|---|---|---|
| update/thesis_update | analysis, null role/subtype/event/anchor | converted_not_reviewed |
| entry/addition | action, update/addition, canonical addition binding | converted_not_reviewed |
| manual exit or update/trim | same action and protected status | pending_content_review |
| other valid action | unchanged | preserve existing review status |

Conversion preserves link ID, source, creation/update timestamps, evidence,
protection and revocation state. A separate migration record stores migration ID,
UTC conversion time, complete before/after values and hashes, and reason. Retain
old event bindings in that record. A legacy addition ID maps to the same proven
addition fact under its canonical update identity, never to a new inferred trade.
Missing or ambiguous portfolio bindings stop migration for explicit resolution.

The reviewer's 2026-11-11 production census found no review tables and no focus
override table. This conversion therefore does not implement hypothetical old
receipt conversion proofs or legacy single-focus overrides. If the explicit
input unexpectedly contains review decisions, provenance, receipts or overrides,
the plan reports a blocker. It must not reinterpret, delete or regenerate that
authority. New writes accept only the new contract. Historical raw link fields
live in the conversion audit log, not competing active rows.

### Explicit Period Binding

For an existing link, the authority chain is its exact `lineage_id` ->
`sa_holding_period_members.economic_tranche_id` and `period_id` -> the admitted
projection's tranche and period. The member binding, persisted period payload,
projection, security identity and tranche picked date must agree. A missing,
ambiguous, stale or uncertain binding blocks conversion of that link. Matching
a ticker or searching for the nearest date is not an alternative authority.
Two closed/current periods for the same security remain separate.
This applies to every proposed row, including action rows whose role itself is
unchanged. An old update without an identifiable addition/trim/thesis marker
also blocks the plan; it must not become an unspecified action in the new contract.

Within a multi-tranche period, an existing link retains its original lineage.
An old entry becomes an addition only if its anchor equals that lineage's
tranche picked date, strictly later than the period's entry date. An addition
marker inconsistent with those facts blocks conversion. An analysis conversion
removes the action anchor, not the lineage/period binding. The original binding
and all removed markers are retained in the before-image.

A new analysis proposal must name an admitted period explicitly. For article
mode, that period must be in the frozen target scope; rules must resolve a single
admitted period from their retained evidence, or return a candidate for review.
For physical storage of a new period-level analysis, choose the earliest picked
tranche in that period and the smallest lineage ID among its aliases. This is a
stable carrier for the explicit period-level relationship, not a claim of a
transaction by that tranche. Existing links are never reassigned to this carrier.
An action always uses its specific admitted event's lineage, not this analysis
carrier. Read presentation deduplicates by period/article, retaining all physical
link IDs and their histories in detail.

### Read-Only Plan Entry

`python -m tools.dev.plan_sa_article_link_conversion /explicit/offline/input.db`
opens the supplied path with SQLite `mode=ro` and `query_only`. It has no default
database or apply flag. It emits every before-image, proposed after-image, changed
field, exact binding, blocker and content-review reason, with source and plan
fingerprints. Exit 2 with a plan means blocked; exit 0 is only a usable plan,
never permission to write. The new relationship-kind/period fields shown for
unchanged action rows are proposed schema fields, not content reclassifications.
The census counts are test data, not selection criteria or migration constants.

The candidate planner now checks row-level representation, exact period bindings,
target unique slots, source foreign keys and unexpected historical authority.
`ready_for_conversion` means that plan has no reported blocker, not permission to
write. `article_link_schema.apply_link_conversion` requires explicit approval of
the exact plan fingerprint, rechecks its source, rebuilds the target tables and
ledger in one transaction, and verifies foreign keys and target constraints before
commit. Failure rolls back every row. Only synthetic data has exercised that owner;
the read-only CLI still has no apply option or implicit migration side effect.

Procedure, separately authorized: stop writers; back up DB and private evidence;
verify backup/restore on an authorized copy; inventory all rows/constraints/refs;
plan conversion without writing; review exact changes; perform table rebuild,
indexes and migration ledger atomically; run FK/uniqueness/provenance checks;
compare all unchanged columns and row IDs; reopen only after acceptance. A rerun
with the same migration identity is idempotent. Rollback restores the complete
backed-up state and evidence, never selectively discards subsequent writes.
No production or copy migration is executed in this batch.

## Three Focus Fields

| Field | Automatic eligible content | Presentation |
|---|---|---|
| entry_main | confirmed original entry main in this holding period | Original joining rationale; never displaced by addition/trim |
| latest_analysis | latest direct substantive analysis in this period, with or without an action | Current analysis; can include an addition/trim/exit analysis |
| exit_main | confirmed full-exit main, only for an ended period | Complete-removal rationale, separate from entry and latest analysis |

An article supporting an event is not necessarily its main article. Replays,
recaps and reviews are not excluded by title strings; content, event role and
supplied portfolio facts establish eligibility. A supportive recap remains linked
even when it cannot fill an action-main field. Addition/trim can advance
`latest_analysis`, never `entry_main`. Missing main means a review/source gap,
not that the portfolio event never happened. Do not borrow from another holding
period, including a later re-entry. A later same-stock article without a proven
period binding stays unassigned rather than filling a closed period automatically.

Ordering for latest analysis: verified publication time/date, then stable article
ID only as a deterministic tie-breaker. Missing/contradictory time or identity
needs review; fetch time is not a substitute. Action-main selection is by role,
not simply newest timestamp. UI shows all three named fields and why any is empty.

### Single-Focus Compatibility

Read-only compatibility `focus_article`: `exit_main` for an ended period,
`entry_main` for an active period. No silent fallback to analysis if the action
main is missing. Return `focus_basis`, missing reason and all three new fields.
Tools that only consume one field keep its shape, with the documented new basis;
the API/tool schema version must identify this semantic change. Requires review.

### Manual Semantics

New manual actions name a slot (`entry_main`, `latest_analysis`, `exit_main`) and
set an article or explicit-none. That slot's override wins over automation; it
does not change the other two slots or turn analysis into a trade. Action slots
require valid same-period/action binding; disputed choices require explicit
relationship correction first. Clearing an override resumes the automatic rule.

There is no legacy compatibility-override migration in this batch, per the
reviewer's empty-table census. Slot overrides also determine that slot's value
in the single-focus projection; there is no fourth competing override. Revoked
or unavailable manual targets show a protected gap, not an automatic replacement.

## Review Is Not Migration

Converted rows are visibly `converted_not_reviewed`; they retain related links
and current protections without a claim that content has been validated. The
manual three links also enter the review queue. Protection blocks silent
background overwrite, not a user's subsequent correction.

Show a per-link before/after diff including role, subtype, period/event, article,
focus slots, source and reason. The user explicitly confirms each correction or
an enumerated batch; do not infer consent from migration. Store actor, time,
selected before-images and receipt. Concurrent change invalidates confirmation.

## Shared Write Authority

Rule-based maintenance and model review submit the same normalized relationship
proposal to the shared owner: frozen content/identity/period/provenance, action or
null-role analysis, selected before-image and protections. The owner checks current
sources, human locks, negative decisions/suppressions and conflict groups in one
short transaction, writes the link plus receipt, then refreshes all focus slots.
Neither producer may use an old SQL shortcut or claim the other's provenance.
Replays cannot duplicate rows or resurrect revoked links. Unresolved-rival
conservative write eligibility remains unchanged by this design.

## Acceptance And Mutation Plan

Use production-shaped synthetic articles, titles, bodies, image gaps, portfolio
periods/tranches and audit records. Add an authorized-copy rehearsal only after
separate permission, with exact before/after inventories and restoration proof.
Cover null analysis, assessment changes without trades, addition/trim, entry,
exit, supportive non-main recap, re-entry, multiple tranches, missing/contradictory
facts, source changes, explicit-none, protected manual links and all slot overrides.

Both automatic and model producers must go through the real owner, store, reader,
HTTP and frontend. Assert identical eligibility/focus, distinct provenance, no
event for analysis, preserved old receipts and deterministic new conversion
proofs. Test migration failure/crash/rollback, re-run, FK and uniqueness checks.
Mutations: classify analysis as update; let addition replace entry main; borrow a
different period; bypass a manual lock; overwrite legacy receipts; auto-approve
converted links; drop a converted row. Each must fail a targeted assertion.

Run complete SA, shared owners, frontend and desktop/mobile browser acceptance,
retaining all red evidence. This document and a small review-path test do not
validate the full App write/migration/display paths. Deployment stays blocked
until implementation, independent review, real-App acceptance and user approval.

## Review Correction: Deployment And Conversion Boundary

The delivered command `tools/dev/plan_sa_article_link_conversion.py` is read-only;
there is **no apply CLI or App apply endpoint**. `apply_link_conversion` is an
internal owner tested with synthetic databases, not an operator deployment tool.
The new App refuses write connections to an unconverted populated database.
Deployment and conversion therefore must be scheduled together, with an explicit
rollback plan; installing this candidate alone is not a supported upgrade.

After separate authorization for a real-copy rehearsal, submit the concrete
apply entry point/path, exact approved plan fingerprint, backup verification,
before/after inventories and rollback procedure for independent review. Actual
production conversion requires separate authorization again. This correction
batch neither reads nor writes that database and does not implement the entry
point or perform any copy rehearsal.

The synthetic census is 227 links: entry 99, exit 62, update 66, including 55
legacy thesis links, 9 legacy additions and 3 manual links. It now includes 90
ordinary first-entry links, 10 revoked links and 10 replacement/supersedes links,
with explicit synthetic holding/tranche bindings. Conversion tests round-trip
the plan through JSON and preserve these histories as well as all IDs, sources,
timestamps and before-images. These counts are a fixture shape, not a production
database inspection or a claim that any linked article is substantively correct.

All three focus-slot titles are returned in full. The browser wraps titles;
there is no new title substring limit or excerpt marker.
