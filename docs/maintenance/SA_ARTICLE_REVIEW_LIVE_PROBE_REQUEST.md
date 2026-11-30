# Article Review Live-Probe Request

> Portfolio case identifiers are fictional. Historical counts and operational timestamps are unchanged. Do not use example identifiers to select live records.

**October 24 round 4 sealed-summary update; probes are not authorized or executed.** This revision
supersedes the earlier four-channel, Sol/Sonnet-only request. Preparing this
request did not access models, images, credentials, production databases or
private copies. No live calls or external pricing checks were performed.
Offline implementation verification is reported separately in the execution
checkpoint; it does not grant permission to run this proposal.

**User timing decision:** inventory and comparison were deferred until offline
Task24 completion. Opus has now sealed v4 of the private ground truth after the
user's confirmation; the model comparison has not run.
Only the authorized hashes and aggregate counts below are imported here. Do not
inspect private answers, real credentials/data, or run synthetic/live probes now.
Token budgets govern execution; USD values below are dated estimates only.
All other pending operational details, accounts and prices remain
**PENDING OPUS INVENTORY / USER**. Case IDs, held-out membership and answer
contents stay in Opus's private archive, not this repository. No prompt tuning
against held-out answers is authorized. The synthetic and real-content
authorization gates remain separate.

## Sealed v4 Summary

The user-confirmed October 23 seal preserves earlier versions. Any answer or
grading change requires a new version; never overwrite the sealed original.
This record is neither deployment approval nor permission to execute a probe.

| Sealed artifact | Scope | SHA-256 |
| --- | --- | --- |
| Full ground truth v4 | 20 cases: 12 normal, 8 hard; 28 article-target pairs and 9 events | `ccf5d25125196871f7e4b17f4cd28dbe84deb6d03915648f94b2dafe715c50a5` |
| Held-out subset v4 | 6 cases: 3 normal, 3 hard | `735414d4775c532a9c198143495f0c35aa4ffee0e4429f12a5fa2f5e37de76ca` |
| Event-selection grader | Frozen selection scoring, not runtime validation or write authority | `6a50a57ae43843ef56accac89887dffbc8ab9d3462afcc3ceff21fc82f19c65b` |

The inventoried cold run is **43 reading + 37 comparison = 80 logical stage
calls per model/auth pair**; all eight proposed pairs total **640**, plus at
most **16** synthetic stage calls. These are planning counts, not executed calls
or a bound on internal SDK continuation requests. Token amounts remain planning
estimates, not measured usage or approved token allowances.

## Comparison Matrix

Compare **Luna/medium, Sol/medium, Haiku/high and Sonnet/high**, without choosing
a winner from model names or release dates. Up to eight exact model/auth pairs
are proposed, one selected existing account per row, not eight accounts per
model. The model IDs below come from local `src/model_capabilities.py`; final
exact versions and name-to-account mapping are **PENDING OPUS INVENTORY / USER**.
The display name Luna alone does not authorize substituting another Luna ID.

| Pair | Requested model / effort | Exact local model ID to confirm | Auth / transport |
| --- | --- | --- | --- |
| L-A | Luna / medium | `gpt-6-luna` | `api_key`, OpenAI Responses |
| L-S | Luna / medium | `gpt-6-luna` | `chatgpt_oauth`, official registration |
| S-A | Sol / medium | `gpt-6.1-sol` | `api_key`, OpenAI Responses |
| S-S | Sol / medium | `gpt-6.1-sol` | `chatgpt_oauth`, official registration |
| H-A | Haiku / high | `claude-haiku-5-5` | `api_key`, Anthropic Messages |
| H-S | Haiku / high | `claude-haiku-5-5` | `claude_code_oauth`, Claude SDK |
| N-A | Sonnet / high | `claude-sonnet-5-5` | `api_key`, Anthropic Messages |
| N-S | Sonnet / high | `claude-sonnet-5-5` | `claude_code_oauth`, Claude SDK |

Keep all eight proposed rows visible. Only the user may approve a smaller
matrix; unavailable or untested rows are labelled as such, never silently
removed or represented by another channel's result. Freeze the approved rows,
exact model, effort, transport/SDK/CLI versions,
redacted account binding and registration revision in a private manifest. No
account lookup is performed here. Local catalog entries do not prove current
entitlement, effective limits or pricing. Missing pairings remain unavailable;
do not silently replace a model, use legacy OAuth, switch active accounts, edit
Settings or fall back to an API key. Any necessary operator account switch or
authentication refresh must be disclosed in the later user-authorized scope.

## Two Synthetic Stages Per Pair

First propose two logical stage calls per selected pair: one Stage A dossier and
one Stage B comparison. Let `C` be the number of selected pairs, `C <= 8`.
The exact logical allowance is **`2*C`, at most 16 stage calls**, serial
concurrency 1. There are no outer retries, JSON-repair calls or fallback models.
At all eight pairings this means eight direct API requests, four official
ChatGPT requests and four Claude SDK stage runs. Internal Claude continuation
can add provider requests; **16 is not a bound on total network requests**.

Use one synthetic chart whose challenge answer exists only in pixels, not in
filenames, captions, alternate text or prompt prose. Stage B consumes that
pair's actual validated Stage A result and cited image; never substitute an
invented dossier or another pair's output. Stage A failure leaves Stage B not
run for that pair, with the failed attempt's usage retained. This is bounded
input dependency, not a certification of the model or another auth channel.

| Synthetic budget line | Proposed allowance, not measured usage |
| --- | --- |
| Logical calls | 2/pair; at most 16 total; outer retries/repair/fallback = 0 |
| Images | 1 normalized RGBA PNG per initial stage payload, at most 512x512 pixels and 65,536 bytes |
| Initial image transmissions | 2/pair, at most 16; 131,072 bytes/pair, at most 1,048,576 bytes total, excluding base64/protocol overhead |
| Text/schema | At most 65,536 UTF-8 bytes per initial request; complete input, never silently truncated |
| Input-token planning allowance | Pending the post-Task24 inventory and exact-model reservations; the former 32,768/request planning value is not an approved execution bound |
| Output request cap | Configured 8,192 tokens, clamped to the verified exact model/channel cap; not the cumulative Claude run allowance |
| Output JSON bytes | Stage A at most 65,536; Stage B at most 131,072 |
| Run time | 900 seconds per logical stage, including Claude continuation; 1,800 seconds/pair, at most 14,400 seconds serial stage time |
| Claude run cost allowance | Explicit `B[c,stage]` USD-equivalent threshold: **PENDING OPUS INVENTORY AND USER BUDGET DECISION**, separately for each of the at most four SDK runs |
| Batch token reservation | Separate cumulative input/output allowances; include every retry and internal request; numeric reviewed values **PENDING AFTER TASK24** |
| Estimated cost exposure | Dated-rate estimate of direct requests plus `sum(B[c,stage] + R[c,stage])` for SDK runs; **PENDING**, not USD0.59 and not an enforced batch dollar limit |

These initial-input totals exclude repeated Claude history/images and later
internal requests, which must be counted separately. A byte ceiling is not a
token count; the proposed input-token allowance is not a proven provider-side
cap. Verify full payload/context bounds locally before dispatch. Any remote
token-count call is an additional disclosed request, not hidden setup work.

The earlier draft reported a 512x512, 12,971-byte source PNG. That is historical
fixture evidence, not a fresh inspection of source or normalized wire bytes.
Fixture revalidation, exact Stage A payload hash and Stage B builder/template
hash are pending. Freeze the deterministic derivation of Stage B before Stage A;
record the actual derived payload and normalized image hashes before dispatch.
Do not fabricate a Stage B hash before its input exists. Image totals must count
every actual transmission, including repeated history during SDK continuation.

## Twenty Real Cases And Blind Review

The next proposed comparison uses **20 real cases: 12 normal and 8 hard**. This
is not authorization to inspect a production database or a private copy. Exact
IDs and frozen source versions must come from Opus's authorized read-only
inventory or a separately authorized private copy. Required diagnostic examples
already named by the user are QXAG, QXAL, QXAU,
title-word "All", multi-stock Recap and image-only decisive evidence. These do
not constitute the full 20-case inventory or current source versions. The
remaining execution-manifest details are **PENDING OPUS INVENTORY / USER CONFIRMATION**;
do not import private IDs or label synthetic examples as real cases.

At least **three of the eight hard cases must be multi-target Recaps**. Before
selection is frozen, map the hard cases to all of these diagnostic conditions
(one case may cover several, but still count distinct cases):

| Condition | Required pre-output expectation |
| --- | --- |
| The supplied target is actually unrelated | No presumption of relevance; unrelated needs support, and incidental requires an evidenced passing mention |
| Justified cross-company background | Preserve background, naming the original subject or scope and the evidenced customer/supplier/competitor/sector connection |
| Another subject's claim is an attribution trap | Another company's revenue or event must not become a fact about the target |
| Context identifies the subject, or the claim concerns an industry/market | Allow supported contextual attribution and scoped background; do not demand a company name in every sentence or invent one |
| An answer reasonably cannot be determined | Predeclare the acceptable abstention reason and missing evidence; unreadable decisive images, ambiguity and contradictory evidence are not automatically unrelated |

These conditions supplement the named diagnostics above, not a new invented
list of article IDs. The sealed private inventory owns the allocation, targets
and difficult-case adjudications; any additional operational disclosure remains
**PENDING OPUS INVENTORY / USER**.

Before any real-case model output:

1. Opus supplies the authorized inventory: 20 case IDs and split, complete
   candidate membership, distinct source articles, source versions, usable full
   text, image references/counts, normalized byte totals and missing evidence.
   Record unavailable items honestly; no production/copy access is delegated
   by this request. Real image counts and bytes are **PENDING OPUS INVENTORY**.
2. Independently establish ground truth, expected relationships/roles, protected
   user decisions, evidence citations, ambiguity and scoring rubric. Freeze it
   before outputs. In particular, do not promote an existing wrong relationship
   to ground truth because it appears in a stored row. Use the per-target answer
   rubric below, including legitimate abstention; the user confirms difficult
   cases before outputs, not after seeing which model gave which answer.
   Record a pre-output SHA-256 of the canonical full gold manifest for all
   20 cases, including every asked target's expected answer, source versions,
   citations and scoring rubric. **Full-gold v4 is sealed at the hash above**,
   covering 20 cases, 28 article-target pairs and 9 events, including diagnostics.
   Preserve that private manifest and hash after any later adjudication.
3. Freeze the 12/8 split and separately mark a held-out subset containing both
   ordinary and difficult cases. Previously discussed QXAG/QXAL/QXAU and "All"
   examples are diagnostic cases, not unseen held-out evidence. Opus must select
   additional unseen cases for that subset before outputs. Compute a
   SHA-256 over the canonical private held-out manifest, including IDs, source
   versions, ground truth and rubric. Record that hash before any outputs;
   **Held-out v4 is sealed at the hash above: 6 cases, 3 normal and 3 hard.**
   Its members and answers remain private. Do not send the answer key to
   models, tune prompts on held-out outputs, or replace inconvenient cases.
4. Freeze model/auth bindings, prompts, schema/builders and payload versions.
   Compare the same source material across pairings. Any later adjudication is
   separately versioned; keep the original ground truth and hash unchanged.
5. After separately authorized runs, generate a **local HTML blind side-by-side**
   report: identical case order, anonymous model/auth columns, reproducibly
   randomized column assignment and a separately retained reveal key. Show
   evidence, omissions, truncation/budget failures, latency and usage without
   suppressing failures. Score blind before revealing model/auth labels.
   For every case and every asked target, expose the answer state, classification,
   rationale, `subject_claim_ids` and their actual source subjects/scopes. State
   whether each claim supports the target directly or an explained cross-company
   background connection. Show abstention reason code/text and missing evidence,
   original image citations, actual reading/comparison input and output token
   use separately, and elapsed time. Do not replace these with pass rates.
   The reading cost is shared by a case's targets: show it once with a shared
   reference, not repeatedly summed as if each target caused a fresh reading.
   Unknown usage must say "unknown", not zero or an invented estimate.
   Keep it self-contained: no CDN, telemetry, remote images or on-open calls.
   Any embedded real text/images require the transfer/export approval below.
   No HTML artifact or browser session is created during this doc-only work.

### Per-Target Answer Rubric

Freeze an expected answer for every `(article, target)` before model outputs,
then classify each observed response into these four states. The relationship
taxonomy is unchanged: valid `primary_thesis` and `substantive_update` results
are still allowed; the table separates answer availability from relationship
strength and confidence.

| Observed state | Ground-truth and evaluation rule | Application |
| --- | --- | --- |
| Supported relationship | Record expected type, original subject/scope, rationale and citations; background/incidental are evidence-based judgments, not low-confidence guesses | Existing protected relationship rules |
| Unrelated / explicit negative judgment | Require evidence for no relevant connection (or the specific supported negative stock decision); silence is not negative evidence | `unrelated` stays audit-only; existing explicit negative-stock correction rules remain unchanged |
| Explicitly unable to judge | Acceptable gold answers must be declared beforehand with reason code, explanation and missing evidence; any offered originals must validate | No write or revocation for that pair |
| Not answered | The target was asked but absent from the response; its cause is unknown, not automatically insufficient evidence | No write or revocation for that pair; count as omission |

Missing answers are an observed failure category, **not a correct gold answer**.
If the evidence genuinely cannot decide a target, the sealed expected answer
is explicit abstention, not omission. Event units retain their existing
per-candidate `event_choice` assessments, including `insufficient`; display
that distinction rather than inventing duplicate abstentions for the event's
own target. Any mixed response must retain other valid target judgments.

Report, per exact model/auth pair and separately for ordinary/hard/held-out sets:
incorrect writes, false negatives, supported abstentions, unsupported or excessive
abstentions, attribution errors, image-number/citation correctness, elapsed time,
usage and cost estimates. Record omission rate and explicit-abstention proportion
over the frozen number of asked pairs. Also show attempted/completed/failed/not-run
counts: an unattempted or transport-failed unit is not silently a model omission,
and exclusions from any denominator must be visible. Report the event-insufficient
rate separately. Do not favor a model that avoids every judgment merely because
it produces no incorrect writes. Error tolerance and acceptance thresholds are
**PENDING OPUS INVENTORY / USER**, frozen before outputs.

The local self-contained HTML must show per-case, per-target evidence side by
side under randomized anonymous codes. Keep the reveal key in a **separate
local file**, not hidden in HTML/JavaScript, filenames, metadata or embedded
request logs. Obtain the user's blind ratings first, then explicitly reveal
model/auth identities. No upload, CDN, remote pixels or telemetry is permitted.
Offline assertions prove that the requested rules enter the request and that
the application enforces structural/no-write constraints; they **do not prove
model judgment or attribution quality**. The user decides that from the
individual blind results and original evidence.

### Real-Case Budget Ledger

One case need not equal one article. For a cold comparison over `C` selected
pairs, let `D[c]` be the inventoried number of distinct required Stage A dossiers
for pair `c`, with reuse only under identical frozen input/model/auth bindings.
Let `M[c]` be the number of expanded Stage B units in the 20 cases for pair `c`;
20 cases no longer imply 20 comparisons. The October 23 accepted multi-stock
article scope expands each selected article/target pair. Stage A still reads
full text and all images once per article; each Stage B call retransmits its
shared dossier, cited passages and cited images. One cold article with three
targets uses 1 + 3 = 4 calls rather than 2; repeated cited pixels count each time.
Exact planned stage calls are **`sum_c(D[c] + M[c])`**, plus the separate synthetic
allowance `2*C`. The sealed inventory supplies **`D[c] = 43`, `M[c] = 37`** for
each model/auth pair: **80 logical stage calls/pair, 640 for all eight pairs**,
plus at most **16 synthetic stage calls**. Reuse requires identical frozen
reading inputs within that same model/auth pair. SDK internal
requests are additional and separately accounted. No cross-model dossier reuse
and no automatic paid retry are included.

| Real-case budget line | Required manifest value / current status |
| --- | --- |
| Cases | Exactly 20: 12 normal + 8 hard; exact latest IDs and candidate sets pending |
| Logical calls | `80*C`: 43 reading + 37 comparison per pair; 640 at all 8 pairs, plus at most 16 synthetic stage calls; each API stage is one request, SDK internal requests are additional |
| Images | Count every image in every Stage A/Stage B payload and every internal replay; unique inventory and transmitted counts pending |
| Image bytes | Sum actual normalized bytes per transmission; record source/compressed and encoded wire bytes separately; all real totals pending |
| Existing image limits | 20 images/article, 10 MiB/image, 64 MiB compressed input/article, 40,000,000 decoded pixels/image; controller plan's 512 MiB/batch ceiling is a limit, not a measurement |
| Input tokens | Full text, candidate evidence, images, schema and runtime/history overhead per request; model-specific counts/context headroom and aggregate allowance pending |
| Output tokens | Per-model/stage allowance pending full payload inventory, clamped to the verified model/channel limit; do not reuse the small synthetic-probe allowance for real articles. Full stage result or failure, no truncation-to-fit; cumulative SDK output recorded separately |
| Run allowance | 900 seconds/stage; explicit per-SDK-stage `B[c,stage]` and one-request reserve `R[c,stage]` pending |
| Batch allowance | Exact stage/physical-request, separate input/output token, image-byte and elapsed-time budgets pending Opus inventory after24; serialize at concurrency 1; do not silently split or expand the approved batch |
| Cash / equivalent cost | Exact rate/tier-backed formulas below; numeric cash and subscription-equivalent totals pending, not zero |

Do not drop images/candidates, truncate article text or increase limits to fit
this ledger. The controller owns any revised bounded batch. Review preparation
is not permission to read assets, fetch URLs or execute that batch.
This October 23 draft records accepted accounting and presentation requirements
only. Filling in accounts, cases, prices and executable budgets still waits for
Opus's review and the user's authorization. The six-file deployment rehearsal
remains valid only while its pinned files remain unchanged; this document is
not permission to create another production copy or run the comparison.

## Request, Run And Batch Accounting

**API:** each stage makes one request. A cap stop/truncated JSON, refusal,
malformed result or lost response is a failed/uncertain result with usage
retained. No continuation, repair, silent retry or partial semantic acceptance.
The same no-outer-retry rule applies to the official ChatGPT stage transport;
do not assume subscription entitlement from the API row.

**Claude SDK:** internal continuation is allowed within a stage's explicit
`max_budget_usd` execution allowance; a blanket ban on continuation from the
old draft is withdrawn. Per-request output is
`min(configured_cap, verified_exact_model_channel_cap)`. The local inspected
CLI mapping lists 128,000 for the selected Haiku/Sonnet IDs, but this is source
evidence, not live proof of effective account/org limits. Catalog
`ModelUsage.maxOutputTokens` is not proof of the configured request cap.

The run threshold `B` is checked at response granularity. The exposure envelope
is **allowance `B` plus one bounded request `R`**, not a zero-overshoot hard cash
cap. `R` must include the verified maximum input/history/images, bounded output
including billable reasoning, cache/tier rules and protocol overhead. If those
limits/rates are unknown, `R` and the numeric envelope remain unknown. An output
cap alone does not bound request cost. Do not promise a request-count bound from
the CLI recovery counter or compare total continued output to one request cap.
Budget stop, unknown budget/usage or incomplete output fails the semantic result;
retain known usage and explicitly record the unknown remainder.

**Batch:** reserve conservative input and output tokens separately before each
call, then reconcile actual known usage dimensions. Missing/lost usage retains
the full reservation; continuation and explicit retry consume the same cumulative
ledger. Byte limits are independent transport limits. Input includes image/cache
usage once; reasoning already included in output is not added twice. Claude run
reservations must cover an approximate `B+R`-derived token exposure, disclose the
price/limit assumptions, and never claim a strict cumulative token ceiling.
Unknown derivation leaves that pairing unavailable rather than pretending that
one request cap covers an entire run. USD estimates retain source, date and
method; unknown is not zero. No batch dollar limit is enforced or advertised.
The CLI `max_budget_usd` run threshold remains a separate continuation-stop
mechanism. Cancellation/post-hoc rejection does not undo in-flight spend, and
this proposal establishes no live enforcement.

## Pricing Evidence And Cost Lines

**The prior USD0.59 estimate (USD0.589824) is VOID.** It covered neither the four
requested models nor eight possible pairings, real cases or SDK continuation.
Do not reuse it as a batch allowance, current price quote or hard cap.

Prefer the local pricing registry with its exact revision/hash, effective date,
model ID and context/cache/tier rules. The source inspected here exposes dated
capability notes in `src/model_capabilities.py`, not a freshly verified complete
pricing schedule for this matrix. Current rate registry location/revision,
account billing tier and rates are **PENDING OPUS INVENTORY**. No current numeric
rates or dollar totals are asserted; no external lookup was performed.

For request `j` on pair `c`, let `I`, `O`, `CR`, `CW` be disjoint billable input,
output, cache-read and cache-write token counts, with image/reasoning treatment
verified so nothing is double counted. Let corresponding USD-per-million rates
be `pI`, `pO`, `pCR`, `pCW`, and `F` any disclosed extra charge:

```text
request_cost[c,j] = (I*pI + O*pO + CR*pCR + CW*pCW)/1_000_000 + F
synthetic_direct_estimate[c] = sum(stage A estimate, stage B estimate)
sdk_stage_exposure_estimate[c,s] = B[c,s] + R[c,s]
synthetic_cost_estimate = sum(direct estimates) + sum(SDK exposure estimates)
real_cost_estimate = sum(inventoried direct estimates) + sum(SDK exposure estimates)
combined_cost_estimate = synthetic_cost_estimate + real_cost_estimate
```

Calculate bounds using verified worst-case request limits/tier, not average
usage. The synthetic `32,768` input / `8,192` output assumptions alone yield
`(32768*pI + 8192*pO)/1_000_000` per direct request only when those counts include
all billable categories and no other charges apply. It is conditional arithmetic,
not a price quote. Actual receipts retain unknown usage as unknown.

API cash estimates and subscription usage must be separate lines. Claude's USD
ledger is API-price-equivalent accounting, not a promised subscription cash
charge. ChatGPT/Claude quota consumption and possible extra-credit billing are
pending account mapping; neither subscription is described as free. No paid
fallback, Fast/Ultrafast/Batch mode, tools, cache-write opt-in, provider discovery,
usage-refresh request or remote image fetch is silently added.

## User Gates And Handoff

1. **Synthetic calls:** separately approve the exact selected matrix, synthetic
   payload derivation, request/run/batch allowances and disclosed unknowns. This
   document authorizes no call and changes no runtime capability gate.
2. **Real content and images:** a separate user decision covers the exact real
   case inventory, permitted source/copy access, any image fetching, text/image
   transfer to each named model/auth endpoint, retention and local HTML export.
   Synthetic approval never carries over to real content. Until then, no real
   inputs are fetched, read, copied or transmitted by this sidecar.

These are consent and bounded-spend requirements, **not new hard model
certification or deployment gates**. Synthetic outcomes characterize the exact
observed path; they do not automatically open existing live runtime gates,
certify future versions/accounts or authorize relationship writes. Existing
guards remain unchanged. Any later admission or production use is the
controller's separately reviewed work, not an automatic consequence of a pass.

The full-gold, held-out and grader hashes, aggregate 12/8 and 3/3 splits, and
43/37 stage-call counts are resolved by the sealed-v4 summary above. Exact case
IDs, allocations and answers remain in the private archive, not this document.

Remaining operational unknowns: binding the private inventory to the authorized
execution manifest; real images and exact source, normalized and repeated wire
bytes; account/registration and exact model/runtime mapping; effective
request/context limits and continuation overhead; current pricing revision/tier;
explicit numeric per-run and aggregate allowances; safe local blind-report
destination and the separate user consents above. These remain pending, not
inferred from sealing, controller progress or an earlier draft.
