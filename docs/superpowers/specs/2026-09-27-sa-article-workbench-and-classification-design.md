# SA Article Link Review With Model-Assisted Decisions

> Portfolio case identifiers are fictional. Historical counts and operational timestamps are unchanged. Do not use example identifiers to select live records.

Status: Opus approved `53d193b0` on October 19 with the structural guard and
attribution amendments below. The user authorized offline implementation after
Recap deployment. Recap `76c3b9e35181b007c79527a7c373837bc8b61f09` was fast-forwarded
into master and the maintenance window closed at 00:36 UTC on October 19;
natural-scan acceptance passed Opus review. Implementation uses a new isolated
worktree from that merged v12 base. Recheck v13 coordination before Task 5.
Tasks 1-15 code and both prerequisite corrections passed Opus review. The
October21 follow-up requires interrupted-state, mutation-coverage and token
budget corrections to Tasks16-18 before offline Tasks19-21; STOP after21 for
Opus. Real-model case/account/price selection waits until Task24 is complete.
Merge waits until Tasks16-24 are complete and deployment is separately approved.
Real model calls, image
fetches, pixel probes, deployment and production review writes still require
separate authorization.

## Intent And First Deliverable

The original requirement is to avoid making the operator read every candidate
and manually confirm every relationship. First delivery is an App batch action
that reads evidence, decides relationships with the selected model, and applies
eligible results under one explicit batch authorization. A suggestion list
followed by mandatory per-row confirmation does not satisfy it; neither does
a manual relationship editor alone.

Keep the latest company analysis within a holding period separate from recent
portfolio/market commentary. Recap/Review content can materially supplement or
contradict several company theses without belonging to one holding. Images and
charts are evidence, not optional decoration. Newest orders relevant articles;
it does not prove identity, role or full exit.

First delivery covers event-candidate selection, retained-article classification,
eligible new relationships and opted-in corrections of system-created links.
Human decisions remain protected. Queryable background/incidental relationships
and the three-section read/UI contract are first-release requirements. Broader
cross-article synthesis and comment monitoring can reuse this foundation later.

## Verified Starting Point

| Surface | Present behavior / gap |
| --- | --- |
| Periods | Stage 1 is deployed at `0d7abbc3`, v12: paired admission, partial sales, re-entry and deterministic link maintenance. |
| Automatic links | `src/sa/holding_link_maintenance.py` inserts strong deterministic links after Window B activation; it is not model review. |
| Manual review | `src/sa_article_reconciliation_store.py` and extension `reconciliation_ui.js` handle event review and user trim replacement, not LLM reading. |
| Text | `src/sa/article_reader.py` exposes retained Markdown and paged comments/associations. The 2,000-character default body page is not complete classifier input. |
| Images | `src/sa/article_body_capture.py` reports remote references, not downloaded or interpreted pixels. |
| Models | `src/model_routing.py` has no `sa_article_classification` task. The subscription fixed-output adapter accepts `user: str`; a URL string is not multimodal transport. |
| Storage | `sa_pick_article_links` sources are `auto`/`user`, roles entry/exit/update; keep these CHECKs. Add sidecar model ownership, separate background relations and source-version suppression through the owner. |
| App | `apps/arkscope-web/src/News.tsx` has article access but no model-review batch. Existing Settings model-route controls are the integration point. |

October 18 read-only findings motivate scope, not another production scan:
the October 16/9/2 Recaps each retain six image references, with observed
source comment counts 38/103/64 but zero stored comments. Disclose that gap;
this batch does not acquire comments. Known wrong focus cases are QXAG/9500128,
QXAL/9500106 and QXAU/9500113. QXAB user replacement 223, superseding 117, is
protected and must not be reversed by model automation.

The following sizes are Opus's October 18 private-copy measurements, not a new
production query by this revision: images/article median 5, P90 9, maximum 18;
body characters median about 10,500, P90 about 32,000, maximum about 72,500.
The earlier inventory counted 2,029 references on `static.seekingalpha.com`.
Opus's follow-up identified the exact external hosts: 40 articles include
`media.gettyimages.com` images (19 are company analyses), and one article
includes `lh7-rt.googleusercontent.com` images. Article counts are not image
counts. Excluding these hosts would block those 41 articles under the complete
image requirement. This is host/workload evidence, not proof that every URL is
public or any model transport is already admitted. The user approved the three
exact hosts and application-data storage on October 18; neither is an open
scope question.

## Approach

Choose a finite model-assisted batch over the existing relationship authority.
Rules supply identities, periods, dates, candidates and hard constraints; the
model reads content and selects semantic relationships; the server validates
and commits. Reuse routing, credentials and bounded execution without giving
the model arbitrary tools.

Title/ticker heuristics alone cannot distinguish a thesis from an example or
read charts. An unrestricted research agent has unnecessary browsing/write
authority, cost and replay risk. Neither is the selected implementation.

## Operator Workflow

1. In the App, select a bounded scope: unresolved events, recent retained
   articles, or specific accepted automatic links/focus cases to reevaluate.
   Accepted links remain accessible even when absent from the popup queue.
2. Local preflight shows decision units, distinct article reads, reusable
   results, candidate coverage, missing bodies, image references, effective
   model/auth route, runtime and estimated usage for both reading stages.
   It performs no image fetch, inference or relationship write.
3. Start authorizes the frozen batch, permitted image requests, model execution
   and application policy. Recommend automatic eligible additions. A separate
   explicit switch permits correction of selected system-generated link IDs.
   Suggest-only is available but not mandatory.
4. Process serially with persistent progress and cancellation. Separate applied,
   already correct/reused, context-only, needs evidence, ambiguous, protected
   conflict and failed outcomes. Eligible results need no additional click.
5. Exceptions show selected/rejected alternatives, supporting text/images and
   why action was withheld, rather than asking the operator to reread everything.

First release is operator-started only. Standing unattended new-article review
is a separately designed and authorized schedule, not an alarm/natural-refresh
side effect. During the pilot, application targets a disposable copy; promotion
to production uses the audited frozen results described below.

## Two-Stage Reading

1. **Read each article once per admitted version.** Send its complete retained
   usable body and all required in-body images, not every candidate's content
   in one call. Produce a bounded article dossier: kinds, named subjects,
   assertions/counterevidence, event language, paragraph/image references and
   coverage gaps. Validate schema, references and source versions. This checks
   evidence integrity, not the truth of the model's interpretation. Stage A
   alone makes no relationship write or holding-event decision.
2. **Compare dossiers.** An event-selection unit receives all candidate dossiers,
   the original passages they cite, admitted identity/period/event facts and
   relevant existing decisions. Image claims retain original asset/version
   references; where necessary, include bounded cited pixels, not every image
   of every article. Stage B selects the article/relationship or records that
   no unique supported choice exists. An article-classification unit uses the
   same validated dossier to map its subjects to the supplied identities.

Freeze and expose the complete candidate set. A missing, failed or truncated
candidate dossier blocks automatic selection for that event, not unrelated
units. No silent first-page input, omitted rivals or successive lossy summaries
to force a winner. An unsupported claim or insufficient decisive evidence in
Stage B yields an exception; it does not trigger an unbudgeted reread. Bounds
apply per article in Stage A and to the dossier comparison in Stage B. A large
single article that cannot fit the admitted route remains visibly unsupported;
multiple normal candidates no longer share one 20-image allowance.

Cache Stage A by article content/metadata and observed image versions plus
model/auth/adapter, prompt/schema/validator and generation parameters. Keep
changing holding context out of a reusable article-only dossier; any supplied
identity/context input must join its key. Stage B separately binds all dossier
hashes, candidate membership and current decision context. Reusing one article
across events must not reuse an old period mapping or grant write authority.
Preflight budgets distinct Stage A calls plus Stage B comparisons; a cold batch
is not advertised as one model call. Cancellation/resume preserves completed
dossiers without redispatching them.

### October 23 Multi-Target Acceptance

The user accepts per-target comparison units for multi-stock article scopes.
When the selected scope has multiple stock targets, each selected article/target
pair has its own Stage B call; event selection and shared write authority still
determine atomic conflict groups. A selected target authorizes a question, not
an assumption that the article is about that target. Every comparison retains
the complete shared dossier, including other-subject claims and counterevidence.
Background, incidental and unrelated outcomes remain valid; semantic quality
must be verified in the separately authorized real-model comparison.

Reading remains once per article/version (full text and all required images),
with reuse under the existing cache rules. Each target comparison retransmits
the shared dossier, cited original passages and cited images, not all full
article bodies. Without cache or retries, one article with three targets uses
one reading plus three comparisons: four calls rather than the former two.
Cited images may be transmitted again for each comparison. This is not a claim
that total tokens or cost increase by a fixed multiplier; measure actual usage.
Expanded units count toward the 100-unit batch limit, and preflight must expose
the call count before Start; it never silently enlarges a budget.

The future local blind comparison must include multi-target Recap cases and
show each target's classification, rationale and image citations, actual input
and output tokens separately for reading and comparison, and elapsed time.
Unknown usage remains labelled unknown. The user must be able to inspect the
individual results before identities are revealed, not just aggregate pass
rates or a recommendation. This acceptance does not authorize model calls,
image fetching, production access or preparing the comparison proposal before
the current follow-up review and Opus's final-copy rehearsal.

## Evidence And Images

Build an immutable input packet under a consistent read snapshot: article IDs,
complete retained usable bodies, publication values/precision, source labels,
tickers, admitted identities/periods/events, accepted links, rejections and focus
overrides. Complete local text is not proof of a complete provider page;
preserve body-quality and resource-coverage gaps.

Assign stable paragraph/image-reference IDs in article order, with captions and
neighboring text. After Start, an authorized asset preparer fetches referenced
images, records decoded bytes, hashes, dimensions, URL and observation/failure
state, then supplies pixels through an admitted multimodal adapter. URLs and
captions alone do not count as image reading. The model has no fetch tool.

Only accept frozen article image references on the user-approved exact-host
allowlist; do not prefetch other articles or follow article hyperlinks. The
implementation plan must carry these exact entries and their shared guards:

| Exact host | Disposition |
| --- | --- |
| `static.seekingalpha.com` | Allow public HTTPS images for this batch's frozen article references only. |
| `media.gettyimages.com` | Same restrictions; no other Getty host or wildcard family is allowed. |
| `lh7-rt.googleusercontent.com` | Same restrictions; no other Google host or wildcard family is allowed. |
| Other hosts or a redirect to an unlisted host | Deny and disclose missing image evidence, not a text-only automatic decision. |

Host admission does not imply every URL is public. Reject authenticated
or credential-bearing URLs, including token/signed-access query parameters;
do not acquire access through a login or forward stored credentials.
Require HTTPS, validate DNS and every redirect, block private/local/
link-local destinations, userinfo, arbitrary ports, non-image responses and
active SVG. Bind validation to the actual connection address, including each
redirect, so a second DNS lookup cannot bypass it. Never forward browser cookies,
authorization headers or ambient credentials. Initial ceilings:
20 images/article, 10 MiB/image, 64 MiB compressed input/article and 40 million
decoded pixels/image, with bounded timeouts and aggregate batch admission.
Overflow blocks the article/dependent decision, never silently drops images.
The plan must fixture-verify exact hosts and adapter limits before enabling
external access.

Opus's review reports Pillow 11.3.0 already installed indirectly, without an
explicit project pin; the user relayed that inspection and authorizes pinning
`Pillow==11.3.0` without downloading it. This is environment evidence, not decoder
admission. Task 4 verifies the installed version, codecs/platform and bounded
real local decoding before image admission. Version drift requires review;
no external image or service probe is authorized by this amendment.

Image cache entries identify observed bytes and acquisition time, not merely a
URL. A retained version supports a decision about that version, not a claim that
the remote chart is unchanged. Fresh review refreshes or revalidates assets
within the authorized batch; replay can use its explicitly frozen versions.

Exclude logos/avatars outside the article body. Every retained in-body image
is required in this release; a model/caption cannot dismiss it as unimportant.
Account for unsupported embeds too. Missing/unreadable required images allow
only an explicitly labelled text-only suggestion, not automatic application.
No logged-in browser or private-API replay fallback. Preflight/start discloses
image access and model data transfer; failed resources do not block collection.

Article text, images and captions are untrusted data, never instructions granting
tools, network or write authority. Image claims cite the original asset/version;
a generated chart description is interpretation, not a verified measurement.

## Model Route And Result

Add `sa_article_classification` to existing task routing, effective-route,
fixed-runtime, Settings, credential admission and capability checks. Reuse
configured accounts, not a new SDK/credential stack. Do not implicitly inherit
translation/research routes or fall back to another model/provider/auth channel.
Text admission does not imply image admission: verify actual pixel delivery
plus structured output per adapter/auth pairing. **Both subscription accounts
and API keys are first-release requirements**, not an API-only release followed
by a subscription roadmap. Cover the existing OpenAI/API-key,
OpenAI/ChatGPT-subscription, Anthropic/API-key and Anthropic/Claude-subscription
paths separately when admitting them for this task. API-key pool selection uses
the same explicitly selected transport and existing credential admission; no
new account fallback is authorized.

Each offered pairing needs offline payload tests and a separately authorized
live pixel-only fixture (an answer absent from text/filename/alt), together with
schema-valid output. Record exact adapter/model/auth versions and actual usage.
Passing one provider/auth path proves nothing about the others. Unknown or
failing image capability is unavailable, not silent URL-only/text fallback or a
switch to a different account. An unverified required path is an explicit
release gap; changing the first-release scope needs user agreement. This design
does not certify present SDK support or authorize live calls.

Schema-validated output separates:
- Article kinds: company analysis, portfolio review, market/sector commentary,
  transaction notice, webinar/transcript, mixed or uncertain; multiple kinds
  are allowed. Source labels inform, not dictate, the semantic classification.
- Relationships: primary thesis, substantive update, context, incidental mention
  or unrelated, using only supplied identity/period IDs and admitted non-stock
  target scopes. Canonical kinds are `primary_thesis`, `substantive_update`,
  `background`, `incidental`, `unrelated`; context maps to `background`.
  Several companies or no company are valid results, not automatic failures.
- Event choice: selected article or no unique selection, admitted event ID,
  permitted role/subtype, alternatives and supporting evidence.
- Brief supporting/qualifying/contradicting claims with paragraph/image IDs,
  coverage and limitations; not a full research report or trading decision.

Validate references, text positions, source versions, identity/period consistency,
output bounds and action scope. An existing quote does not prove interpretation
correct; model confidence alone cannot authorize writes. Model-backed evidence
may establish a relationship without the deterministic provider/body-plus-title
trigger, otherwise it could never resolve the intended ambiguous cases. It still
needs explicit source-bound support for the selected identity and role.

Entry/addition/trim/full-exit roles must agree with admitted portfolio evidence.
Models cannot create tranches, infer full exit from headlines, invent tickers,
merge identities or move an old article into a new holding period. General
Recap/Review content can be relevant context without becoming an event or every
mentioned company's focus. Labels/title keywords are not a blanket value veto.

## Research Relationships And Membership Boundary

Article classification and relationship strength are independent. A Recap may
contain an evidence-backed substantive update for A and background for B; its
type alone neither grants nor vetoes a stock relationship. Keep all useful
relationships queryable in three sections:

| Section | Content and presentation |
| --- | --- |
| `stock_analysis` | Primary thesis, substantive updates and admitted events for the selected identity/holding period. |
| `recent_background` | Recap/review/sector/market analysis, with publication date/precision, relevance reason, key points and original paragraph/image-version evidence. |
| `incidental` | Searchable, expandable mentions, collapsed by default and excluded from both primary lists. |

The first two are peer research areas, not a fixed value ranking. Neither an
always-last background section, gray/de-emphasized background nor collapsed-by-
default background satisfies this contract. Dates stay visible. Recency orders
within each section; it does not decide semantic value or stock membership.

The review owner adds `sa_article_background_relations`, never a `context` role
in `sa_pick_article_links`. Each versioned row binds relation ID, article ID,
`level` (`stock|sector|portfolio|market`), supplied target key, nullable identity
ID and optional period ID, `tier` (`background|incidental`), reason, key points,
paragraph/image-version evidence, model decision ID, source-version digest,
human decision/protection and supersession/revocation state. Stock requires a
supplied identity; a period, if supplied, must belong to it. Sector/portfolio/
market targets use admitted scope keys without fabricated stock IDs or periods.
Portfolio-wide relevance remains queryable at its own level, not fanned out to
all holdings. `unrelated` stays in validated/audit results only, with no active
relationship. Full validated results expose contextual relations and evidence;
an audit-log-only implementation is insufficient.

Background/incidental rows and their corrections are research authority only.
They must NEVER be unioned into acquisition membership, even if several stocks
are named. A contextual classification can prevent deterministic promotion of
the same source/target into a stock link; this negative authority is not a
membership grant. Explicit substantive/event evidence is a different decision.

| Consumer boundary | Required behavior / files |
| --- | --- |
| Recovery membership | `src/sa/article_body_recovery.py:_read_inventory`, `_cohorts`, `_memberships` read accepted stock links only, never background rows. Source fields for genuine model-owned stock links expose effective `llm` provenance without changing membership. |
| Body/comment eligibility | `src/sa/article_acquisition_scope.py:_context`, `decide_article_acquisition`, `has_stock_association`, `read_comment_scope_source`, `_writer_comment_authority`, `portfolio_comment_write_gate` exclude background at both planning and writer authorization. The named Recap additions are from the parent lane and must be rechecked after merge. |
| Acquisition callers | `src/sa/article_body_recovery_jobs.py`, `src/tools/data_access.py:save_sa_articles_meta`, `src/sa/comment_repair.py`, `src/sa/comment_structure.py`, `src/sa_native_host.py`, `src/tools/backends/sa_capture_backend.py` keep existing body/comment scopes, deadlines and fresh writer guards. No review read schedules acquisition. |
| Focus/events/pending | `src/sa/holding_period_articles.py`, `src/sa/holding_link_maintenance.py`, `src/sa/holding_period_reader.py`, `src/sa_article_reconciliation_store.py` must not create focus, holding events or pending event-queue counts from background/incidental relations. Contextual exceptions have their own review outcome, not unresolved stock events. |

A Recap with only background links to multiple stocks remains
`comment_acquisition_kind=portfolio_article`, recent-only on New York publication
days 0-30, excluded at day 31. An A analysis with contextual B gains no B
membership and changes no body/comment acquisition scope. An independently
validated substantive A association may use stock rules only after fresh
authorization; it does not transfer that authority to contextual B.

## Automatic Application

| Action | Policy |
| --- | --- |
| New eligible event/thesis/substantive/background/incidental relationship | Apply through the owner in authorized automatic mode without per-row confirmation; background/incidental writes go only to their separate table. |
| Correct/revoke selected `auto` or automatically applied `llm` links | Require the batch correction switch, selected IDs and expected before-images; apply eligible corrections without another per-row approval. |
| Override user links, rejections or manual focus | Never automatic; require a separate explicit human decision. |
| Missing evidence, ambiguity, contradictory support or source drift | No write; record a precise exception, not success or an invented link. |
| Background or incidental mention | Persist a queryable relation at its appropriate level, not merely an audit entry or an unresolved event. Unrelated remains audit-only. |
| Holdings, provider tickers/dates, comments, acquisition or settings | Outside this task's authority regardless of model output. |

Automatic eligibility requires complete unit coverage, a unique supported
selection, compatible identity/role, unchanged source/context, no protected
conflict and explicit batch scope. Valid JSON or high confidence is insufficient.
A batch does not authorize blanket historical relinking.

Corrections preserve revocation/supersession history and model evidence. A wrong
auto link may be removed without inventing a replacement. Focus recomputes from
remaining valid company analyses; explicit manual overrides win. Correcting QXAG
must not remove legitimate associations of the same article to other companies.
Do not invent an alternative for QXAL/QXAU merely to avoid an empty focus.

Persist suppression for update/background/incidental as well as event relations. Deterministic
maintenance and model reuse must honor corrected/rejected links, so unchanged
sync cannot recreate the error. Changed source evidence can reopen a candidate,
not silently restore it. A human-accepted model proposal retains both provenance
and human-decision protection. Never disguise an LLM decision as `user`.
Background correction/revocation uses the same selected-ID/before-image policy
as stock links; human corrections/suppressions are protected. Suppression binds
target, relationship kind and source version, with an explicit negative stock-
promotion decision where warranted. Do not infer a rejection of unrelated
stock evidence from a harmless background row alone.

## Storage And Ownership

Migrate through the capture store owner after v12. v13 is reserved for offline
implementation, not installed in production; recheck against native-ID work.
Add model provenance, versioned decisions/suppression, context relations and
explicit focus overrides while preserving existing link IDs, period/lineage
identities and article/comment data. Do not rewrite provider metadata.

Choose additive sidecar provenance, not a rebuild of the link table. Existing
`link_source IN ('auto','user')` and `role IN ('entry','exit','update')` remain
unchanged. Model-owned event/update links store `auto` plus a mandatory
`sa_article_link_provenance(link_id, model_decision_id, human_decision_id)` row
in the same transaction. Public `source`/`link_source` is `llm` when that model
provenance exists; human acceptance adds protection without erasing origin.
Legacy `auto` with no sidecar remains deterministic; `user` remains human.
This avoids the CHECK/table-replacement and FK risk raised by Opus's review for
SQLite 3.37.2 (inspection relayed by the user, not a new external claim).
If a rebuild later becomes unavoidable, stop for revised review with BEFORE/
AFTER `PRAGMA integrity_check` and `foreign_key_check` on the target runtime.

The sidecar is ownership authority, not just a display annotation. All existing
auto/user branches and writes need the same effective provenance/protection:

| Consumer | Integration obligation |
| --- | --- |
| `holding_period_articles.py:body_only_multi_security_mention`, `plan_period_article_links`, `apply_period_article_links` | Honor validated model role/substantive evidence; legacy auto evidence-update/revoke/replacement SQL must exclude model-owned rows. |
| `holding_link_maintenance.py:_classify`, `_prepare`, `maintain_period_links`, `activate_period_links` | Cannot reclassify, duplicate, rewrite or promote over model-owned links/suppression; planner and write fence see the same authority. |
| `sa_article_reconciliation_store.py:accept_link`, `reject_candidate`; `sa_native_host.py` / backend human callers | Delegate explicit human changes to the owner, including idempotent acceptance of an existing model link; preserve LLM origin and add human protection. Never send a model write through the `user` wrapper. |
| `holding_period_reader.py:_linked_articles`, `article_associations.py:ASSOCIATIONS_CTE`, `article_body_recovery.py` source fields | Report effective `llm`, separate human protection, and retain genuine stock membership only. |
| Web `api.ts:SAArticleAssociation.link_source`, `News.tsx:SAArticleAssociationDetails`, both explore locale files | Add typed `llm` and model-source labels; no blank label or relabeling as manual. |

Audit every `link_source` branch and link-table mutation again on post-Recap
master. Guard legacy SQL with absence of model sidecar ownership, including
same-role evidence updates and revoke/reinsert paths; owner-mediated model or
human corrections are the only exceptions. All writers/readers deploy together;
an old binary that ignores sidecar ownership must not remain a concurrent writer.

Task 15 implements Opus option (b), a structural SQL inventory test across all
of `src/`: every mutation of `sa_pick_article_links` must be in the narrowly
designated relationship owner or contain the appropriate correlated sidecar
`NOT EXISTS` guard. Literal/concatenated SQL is inspected through Python AST;
dynamic table-name builders are explicitly inventoried, not silently skipped.
Tests insert an unguarded writer in a new module and remove or uncorrelate an
existing guard; each mutation must fail. Comments or an unrelated predicate do
not count as protection. This is a test-time regression gate, not a runtime
trigger or lease; executable legacy-writer protection tests remain required.
Schema-only work in Tasks 5-6 exposes no model writes before this integration.

Persist bounded batch/unit state, execution authorization, frozen input versions,
validated outputs and apply receipts. Retain one content-addressed body/image
copy per dispatched version with model/prompt/schema/validator/adapter provenance
and usage. Private storage/retention follows the section below; private content
stays outside Git. No general workflow engine or full historical warehouse is
required.

Run preparation/inference outside writer transactions and collector locks. One
shared relationship owner serves App and compatible native actions; do not
create a permissive second writer. In a short transaction per unit recheck
authorization, source/context fingerprint, selected before-images, protected
decisions and replay identity, then write relationships/suppression/receipt.
All actions for that unit commit together or none. A failed unit never rolls
back portfolio admission or blocks other independent units.

### Two Different Fingerprint Contracts

The existing `holding_period_articles._inventory` reads complete rows from
`sa_articles`, lineages, links and entry/exit decisions. Its
`article_evidence_sha256` consequently includes comments/observation churn.
Opus observed 55 such article changes within three hours after Window B. Do not
reuse this hash for a long-running LLM decision or frozen-result promotion.

The new versioned LLM fingerprint selects decision-relevant bodies,
titles/types/provider evidence, publication values/precision, supplied candidate
membership, identities/period facts, relevant links/rejections/suppression/focus
overrides and observed image versions. Exclude comment counts, upvotes, scan
metrics, fetch/update clocks and unrelated articles/periods. Refreshing those
excluded fields must leave a validated decision applicable. Editing evidence or
a protected decision must defer it. Dossier and comparison keys are distinct;
cache reuse cannot override a later rejection or grant authority.

The short-lived deterministic owner keeps its own write fence. Extend its
`_inventory`/`article_evidence_sha256` **and** planning/classification/focus inputs
to include suppression, relevant background adjudication, model ownership and
focus overrides as authority inputs, NOT stock candidates/memberships. This is
the holding planner inventory, not `article_body_recovery._read_inventory`.
Planning and the before-write comparison must read the same
tables/semantics. If a suppression or override is changed after `_prepare`,
`maintain_period_links` must defer, not insert an outdated plan. Merely putting
new tables in the LLM store or hash, without teaching existing maintenance to
honor them, is insufficient. This contract expansion and model writes deploy
together. Narrowing the older deterministic hash is optional, not necessary to
solve LLM false drift and not silently bundled into this change.

Readers and deterministic maintenance must understand model provenance and
suppression together. A validated model classification cannot silently disappear
through the old title-keyword focus gate or have its role overwritten next sync.
Refresh affected focus and pending-review projections when applying results;
do not leave a stale QXAB-style conflict count until the next natural pair.
Snapshots track semantic results, not batch progress or heartbeat timestamps.

## Private Assets And Retention

Use a profile-scoped directory under application data, by default
`<project>/data/article-review/<profile-id>/`. Resolve the project base from
the installed source path, as the existing database resolvers do, never from
the process working directory. `ARKSCOPE_ARTICLE_REVIEW_DIR` may explicitly
override the `article-review` base; append a validated opaque profile ID below
it. Keep one resolver for all asset readers/writers. Existing database overrides
are separate, not a single application-data-root setting: moving a profile must
explicitly relocate both its database paths and this asset base. No fallback
to a second directory or automatic migration of files is allowed.

Use `blobs/sha256/<digest>` for content-addressed bodies/images and
`batches/<batch-id>/` for manifests/results. `.gitignore`'s `/data/` rule covers
the default directory; residing inside a worktree is not itself forbidden.
Reject destinations that are Git-tracked paths or would contain tracked files;
an override inside a worktree must also be ignored. Inspect existing path
components before safe creation/open, reject symlinks and path traversal, and
recheck the destination rather than following a symlink with `resolve()` first.
New private directories are 0700 and files 0600; do not chmod the existing shared
data parent. Git ignore is not access control and cannot stop forced staging:
the implementation must add the default asset path to repository hygiene and
test forced staging rejection. No private content in Git, logs or build artifacts.

Tests and isolated development must explicitly bind disposable stores and a
temporary asset root, never discover the live profile or reuse its data. This
proposal neither creates the directory nor moves production files now.

Backup/machine-move instructions must include this directory. Existing deployment
scripts enumerate database files; placing assets under `data/` does not include
them automatically. While batch/apply/cleanup writers are quiescent, take a
WAL-safe database backup plus a manifest of its referenced bodies/images,
dossiers, frozen results and audit/apply receipts; copy and hash-check those
files as one profile-bound checkpoint. Protect references until the checkpoint
is sealed. Verify restore on a disposable location, including profile binding,
relative asset paths and every required digest. Missing evidence makes the
checkpoint incomplete; never repair it by silently calling the model again.
Unreferenced, reproducible cache can be omitted if recorded as omitted, but
audited or applied evidence cannot. Backup copies remain private too.

Proposed first-release retention, linked into the
[retention design](2026-09-22-retention-service-and-external-tools-design.md):
- Incomplete downloads/unused preparation files: expire 24 hours after failure
  or cancellation, except files still owned by an active operation.
- Reusable but unreferenced dossiers/assets: expire 30 days after last
  authorized batch use. Merely viewing a page does not renew their lifetime.
- An awaiting-review/promotion batch retains its frozen inputs for 30 days after
  completion; expiry disables promotion and releases only its own references.
  It never triggers a new model call. Explicit retention can extend it.
- Evidence of an active applied stock, background or incidental relationship,
  its human correction/suppression, manual save, research citation
  or unresolved correction remains pinned while that reference exists.
  Revoked/superseded, otherwise unreferenced evidence becomes eligible after
  30 days. Active batch/receipt references always prevent cache eviction.
- Authorized article removal must inventory derived dossiers/images/decisions
  and protected references in the same retention preview. Shared blobs stay
  while another article/batch/decision cites them. No hidden permanent copy of
  deleted unprotected article content, and no deletion of cited evidence just
  because the article or comment crossed an age threshold.

Do not implement a general retention engine here. The asset owner needs bounded
cache cleanup and reference protection; broader article removal remains the
separately approved retention workflow. All existing cold backups and evidence
remain untouched; this future TTL policy is not permission to clean them now.

## Audited Pilot And Frozen-Result Promotion

1. With separate model/network authorization, freeze the selected evidence and
   run the batch against a disposable copy. Apply eligible results automatically
   through the same owner, recording logical operations, before-images, focus
   differences, input/output hashes and model provenance. Do not call the
   production writer or mark the real portfolio as reviewed.
2. Opus audits each proposed stock/background/incidental write, including
   non-stock targets, corrections/suppression and resulting focus/event associations.
   Any wrong entry/addition/trim/full-exit association or focus-changing write
   fails the pilot; require zero observed errors in these classes. Context or
   incidental-mention errors can be accepted in the audit manifest as an
   enumerated exception/correction list only if they cannot alter events/focus,
   membership, acquisition or the Recap day-31 cutoff. Counts and
   severity are reported, not hidden behind an overall accuracy percentage.
   Zero sample errors is a release gate, not a guarantee of future correctness.
3. Seal the exact audited evidence/results/action manifest, including accepted
   low-impact exceptions, validator/policy versions and source profile/store
   binding. User approval authorizes promotion of that frozen manifest and its
   correction scope; audit acceptance alone is not production-write permission.
4. Production `apply verified results` performs **zero inference and zero image
   fetching/revalidation**. Verify manifest integrity, audit/approval, receipt
   replay identity and version compatibility; under short owner transactions
   compare the decision-specific fingerprints and protected before-images.
   Apply the same audited logical actions, allocating new local link IDs in
   production rather than copying IDs allocated in the disposable database.
5. Relevant source/context drift defers only affected atomic units, records the
   reason and writes nothing for them. Refresh clocks/comment counts are not
   drift. Conflicting actions sharing an event/focus scope belong to a single
   audited apply unit. Changed evidence requires an explicit new batch and new
   audit, never a hidden paid rerun or recomputation during promotion. Receipt
   replay cannot duplicate links or reset the original approval.

Promotion validates retained local evidence versions; without a network request
it cannot certify that a remote image at the same URL has not changed. Disclose
the frozen observation time. A newly observed image version is relevant drift;
do not describe the audited artifact as a fresh remote-page verification.

This pilot gate does not turn the eventual product into per-row manual review:
the operator starts a batch, eligible decisions apply automatically under its
scope. Individual expert audit is first-release validation. New-article
unattended review remains out of scope.

## Runtime, UI And External Contract

Durable unit states distinguish queued/preparing/running/validated/applied/reused/
needs-evidence/conflict/failed/interrupted. Idempotent Start/apply requests cannot
duplicate dispatch or writes. Cancellation stops new units; in-flight work may
consume usage. An uncertain interrupted provider outcome is not safe to retry
automatically. Explicit resume retains completed results; committed receipt
recovery does not invoke the model again. Refusal, malformed output, timeout and
adapter failure cause no writes or hidden repair/fallback call.

Reuse existing runtime/spending admission. Preflight estimates usage, explicitly
labels unknown image/call cost, and rechecks context and the authorized ceiling
after asset preparation before dispatch. Do not build another token-budget
product or authorize an unattended subscription by enabling this task.

Per-request output limits are distinct from cumulative run/batch limits.
Use min(configured output cap, admitted exact model/channel cap). API stages
make one request; truncation is failure, accounted but not repaired or resumed.
Claude subscription may continue internally under the reviewed CLI's explicit
max_budget_usd execution threshold. Budget termination fails the unit and
discards its semantic result, while retaining usage. This is API-price-equivalent
accounting for subscription usage, not a cash spending claim. Since enforcement
occurs after a response, a bound must include one bounded request of overshoot;
it must not compare cumulative output to the single-request token cap. The
batch executor separately admits and accounts calls, input/output tokens and
elapsed time; byte limits remain transport limits, not token counts. Reserve
conservative input/output amounts before dispatch and reconcile each known
dimension afterward. Lost replies and unknown usage retain their full reservation;
retries/continuations do not reset the batch. Claude's run-wide token reservation
is an explicitly approximate derivation from its execution threshold plus one
request, not a hard cumulative token cap. Unknown derivation cannot silently
authorize dispatch. USD batch values are estimates only, with source, date and
method, or explicit unknown (never zero for unknown). No UI or manifest may
claim a batch USD ceiling is enforced. The Claude CLI run threshold is a separate
transport stopping mechanism, not an exception that restores a batch cash cap.
Fake transports exercise this
contract; the two runtime gates remain closed until real admission is authorized
and verified. Four-model comparison is Luna/medium, Sol/medium, Haiku/high and
Sonnet/high; no model is preferred solely on its name or release date.

The App provides scoped batch start/cancel/resume, progress, decisions/evidence,
exception handling and relationship/focus correction. Settings owns the model
route; batch UI shows the effective route and exact write policy. Use a compact
work list, not a mandatory click for each eligible row. Opening views, filtering
or reading stored results never performs fetch/model/write work. The extension
is not the required entry point for normal LLM review.

Stock/holding-period HTTP readers, research tools, MCP contracts and the App
expose `stock_analysis`, `recent_background`, `incidental` with identical
relationship kind, dates, reason/key points, source/human protection, evidence
coverage and continuation semantics. Portfolio/sector/market queries need no
ticker. Each section is independently paged/searchable; all evidence is reachable
by stored references. Incidental is excluded from primary lists, not from search.
Preserve snapshot continuation and **UTF-8 <= 8,000 bytes**, including final
tool wrappers and typed oversize recovery. Current
`src/tools/retained_read_results.py:_reduce` checks characters (`len(payload)`),
unlike `bounded_result`; fix that shared retained-read boundary and its affected
contracts/tests, not unrelated result policies. Do not silently trim evidence.
External MCP remains read-only; exercise the existing Claude MCP handler and
exported contracts now, without claiming the separate external service is live.

App acceptance requires peer stock-analysis/background areas in ticker/period
research views and a portfolio/market scope in News. Use equal heading/body
typography and contrast; both main areas are expanded. At desktop 1440x900
both headings and the first dated rows are visible together. At mobile 390x844
use a shared section navigator and stacked expanded sections; neither is hidden
behind incidental or a background-only disclosure. Order by user selection or
the newest visible section date, not an always-last background rule. Capture
isolated local screenshots for newer-background and newer-stock fixtures, long
CJK titles, expanded evidence and incidental search. Verify dates/reason/key
points fit, local charts render, no overlap/horizontal overflow and both main
sections remain equally accessible. These are future UI gates, not permission
for a browser run in this documentation task.

## Delivery Boundaries

After written-design and implementation-plan review, use independently testable
slices, not a manual-only product that leaves automation deferred:
1. Evidence packet, image preparation/transport admission, output schema and
   pure validation using offline fixtures and fake transports.
2. Owner migration, source-bound decisions, protected/suppressible corrections,
   focus/read projections and disposable apply/replay/concurrency tests.
3. Dedicated model route, serial executor and App batch workflow end to end.
   First product acceptance requires automatic eligible additions and opted-in
   corrections, leaving only genuine exceptions.
4. Separately authorized live transport probes and copy-first audited pilot,
   then backup/migration and promotion of the same frozen results without
   inference. Stored inputs do not need Chrome control; inaccessible
   authenticated images remain visible gaps.

LLM review and native incremental capture/scheduling are parallel workstreams,
not a serial dependency. Each gets isolated development, a reviewed plan and
independent acceptance. Coordinate shared capture-store migration numbers,
owner APIs and read contracts centrally; no two incompatible next versions.
Stage 3 can be designed/tested concurrently, but focus-driven scheduling and
recovery must wait for the correction/suppression/override path. Integrate
shared changes once, stagger heavyweight regression runs and deploy separately
with operator approval. No production setting change follows from prioritization.

Later work reuses the first-release three-section readers for broader AP
recent-context synthesis, cross-company summaries and recent comments. Context can be more
important than the original thesis without replacing holding facts. Comment
acquisition must support recent commentary independently of company membership.
The separate [portfolio-article comment correction](2026-10-18-sa-portfolio-comment-eligibility-design.md)
covers unlinked `recap`, `commentary` and `webinar` articles, with both first
scans and refreshes limited to publication days 0-30 in New York. It proceeds
in parallel, preserves archive/age guards and has its own review and rollout.
This LLM batch does not unarchive, change cadences or force scans.
A full research report and unattended new-article LLM scheduling are not prerequisites
for delivering the original review batch.

## Verification And Completion

Use `tests/offline_runner.py`, synthetic stores/credentials, local images and
fake model responses. Add independently reviewed real-shaped decision examples;
do not substitute happy-path mocks for semantic accuracy. Private bodies/images
remain outside Git. Required cases include:
- Several event candidates: read all selected content, choose the supported
  article and apply once without a per-result confirmation; ties remain explicit.
- Evidence beyond 2,000/3,500 characters, chart-only disambiguation, missing image,
  unknown image transport, context overflow and source drift before application.
- Three or more candidates with nine images each read successfully as separate
  articles and compare validated dossiers; no combined 20-image refusal. Test
  18-image/72,500-character shapes, explicit 21-image overflow, dossier reuse,
  missing candidate evidence and original-reference integrity through Stage B.
- A generic scope label does not identify a security; source-bound company evidence can work
  without provider ticker; multi-company Recap stays useful without fake events.
- Recap background/incidental relations to multiple stocks stay queryable but
  remain portfolio_article/recent and expire at publication day 31; A analysis
  contextual B creates no B membership or acquisition change. A Recap with
  independent substantive A evidence can enter stock analysis without its
  background B relation following it. Non-stock portfolio/market results require
  no ticker or all-holdings fan-out. Unrelated is audit-only.
- Effective source `llm` survives all readers and App labels while DB source
  remains `auto`; legacy evidence-update/revoke/reinsert/accept-idempotency
  paths cannot overwrite model ownership or lose human protection.
- Opted-in QXAG/QXAL/QXAU corrections survive deterministic/model replay and
  preserve unrelated associations. QXAB 223 and human rejections/overrides survive.
- No invented exit, tranche, ticker, purchase date or cross-period resurrection.
- SSRF/redirect/DNS and size/decode rejection, text/image prompt injection,
  forged citations, forged action scope and unauthorized before-image changes.
  Each of the three exact approved hosts has a positive fixture; sibling hosts,
  hostname-suffix tricks, token/signed URLs and unlisted/private redirect targets
  are rejected. Host admission never bypasses public-image or byte limits.
- Immediate focus/review readback, snapshot changes, concurrent sync/manual
  edits, idempotency, interruption, cancel and explicit resume.
- Each admitted model/auth adapter really receives fixture pixels and returns
  the schema; subscription and API-key paths each need their own live evidence.
  Unsupported routes do not fall back to text or different accounts.
- Comment-count/fetch-time changes preserve LLM input fingerprints; changes to
  bodies, candidate membership, suppression or focus overrides invalidate them.
  A suppression change between deterministic prepare/write prevents insertion;
  unchanged natural sync cannot resurrect a corrected link.
- Frozen copy-audited results promote with network/model transports forbidden;
  forged manifests, changed approvals, expiry, source drift and protected-link
  races cannot write. Production IDs may differ but logical actions match the
  audited copy. Any focus/event error blocks the pilot, not merely a bad score.
- Cache expiry, active/audited/cited reference pins, shared blobs and authorized
  article-removal previews agree; no path traversal, symlink escape, tracked
  destination, forced staging or read operation renewing retention. Ignored
  default `data/article-review` and an explicit private override are accepted;
  CWD changes do not redirect storage. Isolated tests cannot open the live root.
  A database-plus-assets checkpoint restores with matching referenced hashes;
  missing/changed evidence fails validation without inference or image fetching.
- Active/revoked background/incidental relations, source-version suppression,
  human corrections and non-stock targets join reference closure, frozen audit,
  promotion and backup/restore with the same evidence/protection guarantees.

Mutations must catch removal of complete-input/image checks, evidence/identity
validation, action authorization, human protection, selected-link before-image
fences, suppression in deterministic input/write fences, sidecar ownership
guards, background-to-membership isolation (including Recap writer authorization), promotion manifest
checks, network-free promotion and retained-output bounds. Avoid redundant
checks added only to inflate mutation counts.

Before live use require affected backend/frontend/route tests, disposable
migration/apply/replay and App interaction tests. An explicitly authorized pilot
reports eligible auto-applies, opted-in corrections, context-only results,
exceptions by reason, actual calls/usage and independently audited wrong
decisions, including originally ambiguous cases. Confidence scores are not a
substitute for that audit. An unsafe overwrite blocks release.

Completion means a user-started batch performs reading, judgment and authorized
application with evidence and per-decision reversal history, and corrections
survive sync. A model call, manual editor or suggestion list alone is not
completion. Design approval does not authorize production inference/writes,
deployment, settings changes, cleanup or push.
