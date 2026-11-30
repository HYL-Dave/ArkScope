# SA Product Composition E-2

Candidate implementation, 2026-11-15. Reviewer: Fable 5.2. E-1's SDK policy
remains separate: a supported minimum, explicit incompatibilities and warnings
for newer unverified versions, not equality with one version number. This
candidate is not live acceptance, migration approval or deployment approval.

## Startup and Authority

API lifespan creates `ReviewRuntime` in the background. The selected
`ARKSCOPE_SA_DB` must already have the converted schema and approved review
identity. Startup does not install schemas, select credentials, refresh tokens,
fetch images or call models. Failure leaves `/healthz` and other App features
available; `/sa/article-review/runtime` exposes only a bounded reason. Explicit
recheck can recover after setup is corrected. Existing injected owners remain
supported for integrations and tests.

The desktop shell supplies its ephemeral API token and trusted page origin.
Read, write and spend authorization remain distinct; neither HTTP Origin nor a
model response can create grants. A directly launched sidecar without a trusted
origin is read-only. Route resolution uses the dedicated SA task and the App's
currently selected credential; there is no environment credential fallback.
All four transport adapters are constructed lazily. Ordinary product batches
require live capability evidence, independently of SDK compatibility.

Assets default to the selected database's directory, partitioned by its bound
target instance and profile. `ARKSCOPE_ARTICLE_REVIEW_DIR` overrides the asset
base; `ARKSCOPE_LOCK_DIR` also relocates SA admission locks. Capability evidence
has a separate private `ReviewAssets` root so ordinary article garbage
collection cannot delete it. No promotion owner is inferred: this composition
authorizes the selected copy only, never another database or production target.
Claude Fable 5.2's typed price-basis snapshot uses the reviewed 2026-11-14 catalog
minimum rates, including cached input, solely for token reservations. USD
equivalents are not subscription bills or guaranteed monetary caps.

## Explicit Capability Check

Both subscription channels use the selected SA task model and effort. Claude
subscription also requires a known CLI request output limit. Each model needs
its own capability check; no other model's readings, proof or price is reused.
An uncapped subscription route needs no USD estimate. A monetary cap still
requires a matching trusted price basis. Both API channels remain unavailable.
Research acceptance and tools/dev trial receipts are not imported.

An authenticated preview creates private synthetic inputs, never model calls.
The subsequent spend-authorized confirmation freezes the model, effort,
channel, credential revision, schemas, adapter, SDK and exact first request.
It authorizes one initial A call and, only if A passes, one initial B call.
Each stage uses the ordinary completion policy, at most two format/coverage
repairs: two initial calls and at most six application calls. Every round's
request and image references are privately retained before dispatch. Wrong or
missing chart numbers are not repairable. Provider turns, output limits and
timeouts use the ordinary review settings, without probe-specific reductions.
There is no automatic transport retry or channel/account fallback. Confirmation
shows channel, model, effort, minimum/maximum calls, unknown subscription quota
cost and synthetic-only scope. The byte/pixel-derived token estimate is removed.
These calls require their own user-approved allowance;
they are not silently included in the planned three SA acceptance requests.

A must pass the real dossier validator and include the complete randomized
chart integer in any claim (plain or comma-separated). Subjects, claim kind,
image citations, other numbers and caveats remain in private evidence but do
not determine the pixel check. No integer in any claim fails the check.
B uses the actual comparison builder and validator. Probe authority is
memory-only, request-scoped and cannot write article relationships. Private
command claims precede dispatch and survive restart. Repeated commands cannot
spend again; an interrupted or uncommitted outcome is unknown, not approved and
not automatically resent. Raw transport attempts, results and historical
receipts stay private; the UI receives counts, usage and bounded reason codes.
The selected receipt keeps its actual tested SDK version on SDK-only upgrades.
The current route displays passed status, date and SDK at check, or requires a
check before starting a batch. Prompt/schema/validator or adapter changes
invalidate live proof without disabling the next check. The built-in
`probe_available` declaration supplies bounds and eligibility, not test evidence.
Only `live_passed` authorizes ordinary product work. Failure status exposes the
stage, one-based attempt and fixed category, never model prose.

Probe and ordinary review receipts
use the existing 100 MiB overall payload ceiling for encoded context, aggregate
image bytes and output; image count is bounded by the existing 100-article /
20-images-per-article structural limits. The 40-million-pixel per-image guard,
actual provider context/token reservations and explicit batch budgets still
apply. These are host safety ceilings, not a guarantee that the provider accepts
every combination near them. Ordinary output tokens use the registered model's
limit capped by the reviewed CLI catalog (128,000 for this model).
No per-field text limit is introduced.

## Images and Isolation

Compatibility with live source image URLs and CDN redirects remains unverified.
Preparation requires a dedicated single-threaded Linux worker with default
`SIGCHLD` handling and exclusive responsibility for reaping its children.

Image download and decoding execute in a fresh Python interpreter. The child
receives synthetic or retained article input, but no credential or asset path.
Publication requests return through bounded pipes to the parent's existing
run-local publication owner; its root checks, receipt checks, content hashes,
fsync and per-image deadline remain authoritative. Download time does not hold
the streaming archive I/O gate. Cancellation terminates/reaps the worker group
and invalidates only that run's publisher. Publication failure still interrupts
that batch without automatic retry, as required by EIR-019.

Copy acceptance must include the five overridden databases plus
`sa_company_refresh.db` and its `.identity`, private assets/evidence/locks,
another port, disabled collection/scheduler/IBKR and a separate browser profile
and native-host registration. Do not run daily-App Research concurrently when
the isolated instance uses separate locks but the same subscription identity.
Capability evidence is private instance data, not an exportable approval or a
replacement for a backup of the instance's complete private directory.

## Reading the Local Archive

The News view separates the dated article list from article research. A stock
search resolves the symbol against retained holding identities and periods;
it never uses a ticker as a portfolio ID or invents an identity. Classified
research and captured articles are separate result sets. The captured-article
library includes older and undated items with the selected association, even
when the stock has no saved research. Opening a title reads the local body;
opening the publisher URL is a separate action. Missing bodies, missing URLs
and failed reads are not represented as zero matching articles.

Evidence is the source of a decision, not a summary. Paragraphs and retained
pixels can be read together. A response citation resolves inside the input to
that exact round; its saved article need not match the current library copy.
Full-text translation uses the configured card translation task. Summaries use
the separately selected SA review summary task (no implicit model). Neither
runs during search, reading or tab selection. Derived versions are private to
the instance/operator, source and document revision: they can be compared,
regenerated or individually deleted without changing the original or judgment.
The initial model request and a change of route or credential require
confirmation. Long texts are split; multi-part summaries are section summaries.
Generation does not change admission, the evidence packet or the review cache.

## Verification and Remaining Gates

Offline checks cover real lifespan composition, explicit probe authorization,
real builders/parsers/SDK fake transport, private receipt reuse, ordinary batch
execution and HTTP readback; synthetic images also run through real child
processes. The twelve-stream benchmark includes slow fetches, sealing and
verified cleanup. Tests use the target SDK environment with networking isolated
to loopback, and backend/frontend suites are serialized.

No model or real UI was started for this change. Final evidence is in
`sa-app-composition-e2-20261115/`. EIR-010 through EIR-020 remain open;
EIR-012 and EIR-019 remain deployment prerequisites. Review, copy conversion,
native-host/extension acceptance, the user's three real SA requests and explicit
merge authorization are still required. Only the rehearsal branch may receive
this batch's commits; SA, D and master remain unchanged.
