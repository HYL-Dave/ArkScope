# Analysis Links And Article Focus

Status: DESIGN ONLY. Requires review by 複核者（Fable 5.2） and the user's focus
choice before implementation. Based on candidate `6af0045748643d49a8cdc001587cd660b3ea8c2f`.
No migration, new write eligibility, or focus-policy change is authorized by
this document. This is deployment prerequisite `APP-ANALYSIS-LINK-FOCUS`.

## Problem And Fixed Meaning

The user distinguishes a stock-related analysis from a portfolio action:

- `entry`: joining the portfolio; `exit`: complete removal.
- `update`: addition or trim of an existing position, not a changed opinion.
- No portfolio action: `role=null`, `subtype=null`, `event_id=null`.
- `primary_thesis` and `substantive_update` describe content independently.
  Both may apply. A changed quantitative assessment need not imply a trade.

The last candidate respects these meanings, but no-action stock analysis became
`audit_only` and cannot advance focus. This loses useful behavior from master.
Restore analysis linking without restoring the obsolete `update/thesis_update`
meaning. Source fact extraction is still separate from our own investment advice.

## Current Owners And Constraints

- `src/sa_capture_store.py`: `sa_pick_article_links.role` is NOT NULL and limited
  to entry/exit/update. Its event-anchor check assumes every non-update is an
  action. Active entry and exit have partial unique indexes.
- `holding_period_articles.py:_role`, `apply_period_article_links`, and
  `holding_link_maintenance.py:_classify`: no new link for a no-action article.
- `article_review_decisions.py`: Relation already allows null role/subtype;
  write eligibility treats it as no action. Host validation is not DB write
  authorization.
- `article_relationship_owner.py`: one audited transaction owns model/manual
  link changes and receipts. Legacy SQL producers have separate guarded paths.
- `article_relationship_projection.py`: projections verify link provenance and
  preserve manual focus overrides. Its focus filter currently excludes exit
  and null roles. `select_focus` picks the latest accepted substantive entry or
  update, not an independently defined main article for every event.

These are coordinated schema, owner, projection, and UI changes. Merely removing
the null-role guard would violate the current database contract.

## Proposed Representation

Recommend a nullable action role on the existing stock-link relationship, with
an explicit non-action relationship kind in the new versioned contract. Analysis
is not a fourth action role. The alternative is a separate analysis-link table;
it avoids rebuilding the old table but doubles the stock-link authority and
manual-focus joins. Prefer one authority after a reviewed migration.

Proposed states (new schema names are provisional until design approval):

| Link kind | Role | Subtype/event binding | Meaning |
|---|---|---|---|
| action | entry / exit / update | required valid action binding | Article explains an actual action |
| analysis | null | null; no invented event date | Direct substantive stock analysis |

The DB must enforce both halves: analysis implies null action fields; action
implies a valid nonnull role and the current anchor rules. Preserve entry/exit
unique indexes; add a partial active-analysis uniqueness key on the stock/period
identity and article, not a unique slot per period. Several analyses can coexist.
Do not turn incidental ticker mentions or a merely related recap into a direct
substantive analysis. Related/supporting article links remain independently
visible and do not become event main articles by association alone.

Current storage is lineage-based; periods can contain multiple tranches. The
migration/owner must choose a deterministic lineage binding with explicit period
provenance, reject cross-period aliasing, and deduplicate the UI by period/article.
No new entry/exit EventKey is generated for analysis. Addition/trim event IDs and
legacy entry/addition compatibility are unchanged.

### Existing Data And Old `thesis_update`

- Preserve legacy storage under an explicit link-contract version, not by
  pretending its nonnull `update/thesis_update` fields satisfy the new null-role
  analysis check. Copied version-1 rows retain their original constraints and
  raw fields; new version-2 rows use the action/analysis constraints above.
  Install a DB guard after the migration copy that requires version 2 for new
  inserts. Existing version-1 identity/action/provenance fields are immutable;
  audited revocation and human-protection changes remain available through the
  owner. Do not allow an old SQL producer to default new rows to legacy version 1,
  or silently upgrade/relabel old rows to version 2. Final column/trigger names
  and migration SQL need separate review before implementation.
- Rebuild constraints only in an explicit, versioned migration on an authorized
  copy first. Verify row counts, row identities, foreign keys, active uniqueness,
  provenance, receipts, human locks, and indexes before swapping tables.
- Preserve original link IDs, stored roles, evidence codes, timestamps, revocation
  history, decision blobs and receipt hashes. Do not rewrite a signed historical
  model decision into a new contract or fabricate a new review result.
- Read legacy `update/thesis_update` as historical non-action analysis in the
  effective presentation, retaining original raw fields in audit details.
  Do not label it as addition/trim. An untyped historical update stays
  `legacy_unclassified` until evidence/manual review resolves it; never guess.
- Historic thesis-update links may remain focus candidates when their retained
  evidence establishes substantive analysis and identity/period binding. If
  that cannot be established, preserve the existing human focus but mark the
  automatic candidate unavailable. Do not silently erase historical links.
- Old decisions remain readable, not newly executable. New analysis writes need
  the new owner/contract identity and freshly checked source evidence.
- Migration rollback restores the backed-up schema/data together, never drops
  new rows to pretend the previous version can understand them.

## Focus Choices For The User

All choices keep independent entry and exit event-main links, all related links,
and an audit trail. Choosing the general focus does not change whether an article
supports an event. Manual focus, including explicit no-focus, overrides automation.

| Choice | Automatic primary view | Visible result and tradeoff |
|---|---|---|
| 1. Latest substantive analysis | Latest accepted substantive article, including no-action analysis and valid action analysis | The prominent article stays current. An entry article can move to event history when a newer analysis appears. More frequent focus changes. |
| 2. Action main first, analysis second | For a closed period use its confirmed exit main; otherwise the most recent confirmed action main; fall back to latest substantive analysis | Portfolio action rationale stays prominent. Show latest analysis separately so current analysis is not hidden. An ordinary analysis cannot displace a known action main. |
| 3. Entry main plus latest analysis | Two named fields: original entry main and latest substantive analysis; add exit main for a closed period | No single overloaded main field; both origin and current reasoning remain visible. Requires the largest UI/API change and a separately chosen legacy single-focus compatibility projection. |

Recommendation for discussion: option 3 makes distinct meanings visible. Option
1 is closest to automatic latest-analysis behavior. Option 2 favors action
history. None is implemented or treated as the user's decision here.

Shared ordering: use article publication date/time and stable article ID as a
deterministic final tie-breaker; do not use fetch time or ID as evidence of event
support. Incomplete publication/identity facts produce an explicit review gap,
not a fabricated date. Candidate eligibility uses content and supplied portfolio
facts, not a title-string whitelist. Do not borrow a later re-entry period's
article to fill an earlier period's focus.

## Exit Presentation

Show `entry main`, `exit main`, and `latest analysis` as semantically distinct
links wherever applicable. For a closed holding, display the complete-removal
reason prominently under option 2, or alongside the origin/current-analysis
fields under option 3. Under option 1 an exit analysis can be the latest focus;
the closed state and its explicit exit link remain visible even if later analysis
is newer. Missing exit main is a missing-source/review state, not evidence that
the exit did not happen. Trim is update, never full exit.

## Equal Write Authority

Both automatic evidence rules and model review must produce the same proposed
relationship change and go through the shared owner before inserting a link or
refreshing focus. They differ in provenance, not in protection rules:

1. Freeze source/body version, stock identity, period, content classification,
   and the before-image of links/locks.
2. Validate direct stock support and substantive content. For action links also
   validate action facts; for analysis require explicit null action fields.
3. Check current source identity and unchanged before-image in a short write
   transaction, active human protections, negative decisions and suppressions.
4. Write link, provenance and immutable receipt atomically; calculate focus
   with the selected policy. No independent legacy shortcut updates focus.

Automatic link evidence alone must not masquerade as model review. Replays are
idempotent, revoked evidence is not silently resurrected, and concurrent human
edits invalidate the prepared automatic change. Human links are never relabelled,
revoked or replaced by routine maintenance. Explicit no-focus remains no-focus.
If a manual focus references an unavailable/revoked link, show a protected review
gap rather than silently substitute another article.

The existing conservative unresolved-rival write rule remains in force; this
design does not implement the separately deferred gap-write option 3.

## Test And Acceptance Plan

- Use synthetic identities but production-shaped stored article bodies,
  metadata, portfolio periods/tranches, links and review receipts. No sealed
  question-specific answer or production database is needed for unit tests.
- Cover entry, full exit, addition, trim, no-action primary analysis, changed
  assessment without action, recap that supports an event but is not main,
  unrelated same-day article, missing dates, conflicting identity, re-entry,
  multiple tranches, and legacy typed/untyped updates.
- Test both producers through real owner/store/reader/authenticated HTTP paths;
  assert the same effective links/focus, distinct provenance and exact receipts.
- Test manual link, manual focus, explicit-none, revocation, suppression,
  simultaneous manual changes, stale source, replay, crash and rollback.
- Test all three focus policies as pure candidate policies until the user
  selects one. Only the selected policy becomes the execution default.
- Migration rehearsal uses an authorized copy, old/new readers, exact before/
  after inventories, foreign-key checks and restore proof. Never run it against
  production as part of development.
- Exercise migration of typed and untyped version-1 updates without changing
  their stored fields; reject new legacy-version inserts and structural rewrites
  of old rows while permitting audited revocation/manual protection. New null-role
  analysis rows must satisfy only the new version's strict representation.
- Run the complete SA suite, frontend, isolated desktop/mobile browser tests,
  and retain failures. Mutation cases must catch analysis mislabeled update,
  null links omitted, manual lock bypass, unintended event-main replacement,
  legacy receipt rewrite, cross-period binding and nondeterministic focus.

## Required Decisions And Exclusions

Before implementation: Fable 5.2 reviews representation/migration/authority,
then the user chooses focus behavior and the corresponding UI. For option 3,
also approve the compatibility projection for consumers expecting one focus.
No role expansion is needed; no-action remains null.

Our own entry recommendation, source acquisition expansion, intraday event-ID
redesign, automatic model/effort substitution, and branch/data cleanup are out of
scope. This prerequisite remains open until implementation and acceptance.
