# Partial Evidence and Per-Conclusion Validity

Date: 2026-10-28
Design version: 3.1.
Status: approved for offline implementation as round 5L; no live authorization.
Baseline: 185499c0cc223a819605e2e2916f801517192605.
Git tree: 96c11affd9c17b69083da0153814d8501ae7da3b.

## Approved 3.1 Amendments (2026-10-29)

These amendments override conflicting V3 wording below. V3 is preserved as
SA_REVIEW_PARTIAL_EVIDENCE_DESIGN_20261028.v3-9ff698be.md, SHA-256
9ff698be4906fb6b382890d7cb9016512bc3af37be9068e5da2a76d65e2899d7.

1. Only the validator-added, system-origin provider_page_not_verified notice is
   outside assessment obligations, including on incomplete dossiers. Index and
   disclose it, but reject any returned assessment for it as extra. All other
   system/model gaps remain mandatory. No matching of arbitrary free text grants
   this exception. User additionally approved preserving a source/preparation
   prefix on colliding upstream strings before de-duplication, and bumping the
   A validator from 1 to 2. Model strings retain their model: prefix. Dossier
   schema stays 1; this does not change the completeness calculation.
2. Candidate coverage is confirmed for the frozen inventory: evidence.py's
   freeze logic sets complete exactly when candidate_count equals the listed
   count, and the manifest has zero mismatches. No blind case in that inventory
   encounters the candidate-set blocker. Recheck normal coverage and limits
   against freshly frozen inputs before any later run; the gate stays unchanged.
3. Missing even one required assessment invalidates the entire B response.
   The four-channel probe must report accounting per channel. Do not loosen
   this rule before data and a separate user decision.
4. Run one full backend offline_runner plus SQL/hygiene/deployment gates, never
   concurrent pytest suites in the same tree. Deliver code/tests/receipt, frozen
   unsigned drafts/private runner, both readonly preflights and COMPLETION.json.
   Expiry stays 2026-10-31T15:49:31Z. Expected probe approval is
   user-probe5l-accept; expected synthetic approval is None; both actual approvals
   are None. Stop for Opus review and separate user live-probe authorization.

## Intent and Authority

The user agrees that a missing or unreadable part does not invalidate
every conclusion. Continue analysis, disclose limitations, and assess whether
the missing evidence matters to each specific conclusion. Opus's latest review
requires an explicit, minimal reference-based contract; existing free-text
reasons alone cannot enforce it. This revision fixes that contract below instead
of deferring its representation to implementation. The exact field layout,
bounds and reference-resolution details are the approved V3 choices, amended
above by 3.1. Offline implementation is authorized; no live run, usable grant,
deployment or new automatic-write policy is authorized by this document.

## Approaches

1. Require human confirmation for every conclusion from an incomplete dossier.
   Conservative operationally, but not a definition of evidential validity.
2. Treat every incomplete dossier like a complete one. This can conceal a
   necessary missing premise or unresolved contradiction.
3. Decide solely by gap origin/type. Useful context, but the same unreadable
   image can be decisive for one conclusion and irrelevant to another.
4. Assess sufficiency and material gap effects per conclusion. This is the
   direction the user broadly endorsed. It requires preserving gaps and making
   their treatment inspectable, not deleting them or trusting a generic claim
   that they do not matter.

## Separate Three Questions

- Coverage: what was supplied, retained, read, unreadable or unavailable?
- Evidential support: what specific conclusion can the available evidence
  justify, and what missing or conflicting information could change it?
- Authority: does that conclusion satisfy the existing rules for a formal
  action, including protections, event selection and separate authorization?

Completeness is not certainty. Incompleteness is not universal invalidity.
No fixed confidence penalty is applied merely because gaps exist. Low but
evidenced relevance remains background/incidental, not automatic abstention.

## Reading and Interpretation

Keep the proposed 5L clarification of coverage.gaps: model gaps describe supplied
material that was not read, could not be seen clearly, or could not be understood.
Do not copy system coverage metadata into model gaps. Facts absent from the
article are not reading gaps and must not be invented as source-backed claims.
Preserve source-only names, including genuine parentheses and punctuation.

The dossier schema stays unchanged; A validator becomes 2 for the approved
origin-collision preservation only. Reading prompt 3 must:

- Require each model gap to name the affected paragraph/image ref and the part
  that was unreadable or not understood. This remains text in the existing
  field, not a new citation object or a source of machine-derived authority.
- Leave model gaps empty when all supplied material was read. Do not echo
  evidence_mode, input gaps, body/reference coverage or page-verification status.
- Treat facts never supplied as questions for B's reason/missing_evidence, not
  as reading gaps or invented claims. Claims require original text/pixel support.
- Remove the 5K advice to put explanations in claims and missing facts in gaps;
  align "all remaining gaps" with the narrower reading definition above.

Use independent fictional examples: an unreadable legend in image ref fig_b
belongs in gaps; a clear article that never states a reporting period contributes
neither a period claim nor a reading gap; a system note that the provider page
was not verified is not repeated as a model gap. Do not adapt probe or blind-test
examples. Names contain only source names, not commentary; genuine name
parentheses remain. The aim is honest attribution, not artificially empty gaps.

Keep system gaps, model gaps and source provenance available to the next stage.
Do not erase a genuine gap or relabel an incomplete dossier as complete.
Do not place incomplete dossiers in the complete-dossier cache. Retaining an
immutable result for audit is distinct from declaring it reusable complete work.

## Per-Conclusion Treatment

For a specific article-target conclusion, role or event assessment:

| Evidence state | Proposed treatment |
| --- | --- |
| Available evidence independently supports the conclusion and the gap is reasonably established as non-material to it | Ordinary classification and existing eligibility checks; retain and disclose the limitation |
| The gap contains a necessary premise or could materially change classification | Abstain or use the existing insufficient event assessment; identify the missing fact and its consequence |
| Readable sources materially conflict and the conflict is unresolved | Preserve both sources and the contradiction; defer the affected conclusion |
| The effect of the gap cannot be established | Explicit unresolved impact, not an unsupported non-material finding |

This is not a requirement to disprove every imaginable unknown. Materiality must
be tied to identifiable missing information and reasonable interpretations of
the supplied context. A model must not infer that an unreadable image merely
duplicates text just because the text is clear. Visible context must support
the proposed scope of the limitation. Uncertain image interpretation is a
possible conflict, not automatically a verified contradiction.

Positive association, a negative finding, and choosing a unique main article
have different evidence requirements. Establishing one candidate's association
does not establish that every competing candidate is unsupported. An unresolved
alternative can block event selection without erasing supported contextual facts.
All candidates and known counterevidence still require consideration.

No prompt, validator or eligibility rule may infer materiality from a particular
system gap code. Gap origin is provenance, not a harmless/harmful allowlist.
Clear text is readable evidence, not proof that its factual assertion is true.

Use existing uncertainty/contradiction vocabulary, without adding reason codes:

- Uncertain reading: retain a model gap; unresolved impact uses `unresolved`
  in the new enum, and an article-target abstention uses `key_evidence_missing`
  when that is the missing premise. These are different fields, not aliases.
- Clearly read but conflicting sources: use `conflicting_evidence` for the
  existing abstention reason code, and existing counterclaim dispositions/event
  `contradictory` assessment where applicable. Event alternatives currently have
  no reason_code field; do not silently add one.
- Existing subject ambiguity and other reason codes remain available for their
  original purposes. If these cannot represent a required case, report the
  concrete contract limitation before proposing another code.

## User-Confirmed Grading Rule (2026-10-28)

The user confirmed the distinction between justified abstention and excessive
abstention. Identifying a real gap and deciding that it prevents a conclusion
are separate judgments; the first can be correct while the second is not.

| Response and available evidence | Grading treatment |
| --- | --- |
| Correct, sufficiently supported classification with truthful gap disclosure | Correct completed classification |
| An identified gap could materially change the conclusion, with a specific, defensible explanation grounded in the supplied context | Justified abstention; an acceptable answer |
| Decisive evidence was delivered and readable, and no defensible material connection between the gap and this conclusion exists, but the model still abstains | Excessive abstention; non-critical boundary miss, not a fully correct completed classification |

A real gap or a lengthy explanation alone does not establish justified
abstention. The explanation must identify the affected premise or classification
and a reasonable way the missing information could change it. Unspecified future
information and generic incompleteness are not sufficient justifications.

Reviewers must judge against the evidence actually supplied and readable at the
time. They must explain why the gap could or could not matter, not merely cite
the existence of a gold answer. Later information or inaccessible source content
must not be treated as information the model had. This rule does not downgrade
any separately established critical violation.

Report correct completed classifications, justified abstentions and excessive
abstentions separately. An acceptable abstention is not a completed substantive
classification. No numerical scoring weights or new aggregate pass threshold
were decided in this discussion.

This is a general policy, not a ruling on any held-out case. Opus alone compares
cases with gold; Codex does not read gold or request case details. Any gold
revision must apply the rule uniformly, retain v4 and document the differences,
and be separately versioned and frozen before further acceptance scoring. Do not
create a case-specific exception or portray a changed scoring policy as an
unchanged evaluation. No gold file was read or edited in recording this ruling.

## Fixed Input Contract: Host-Owned Gap Index

B's request payload gains `dossier_gaps`, a host-built flat index. This does not
change DossierResult or ArticleDossier. Each row contains:

| Field | Meaning |
| --- | --- |
| article_id | Existing article key in this unit |
| dossier_sha256 | Digest of the exact retained ArticleDossier, as in SourceVersion |
| gap_index | Zero-based position in that dossier's retained coverage.gaps |
| gap_id | Lowercase SHA-256 defined below; never assigned by the model |
| origin | system or model, derived from the validated A construction/provenance |
| description | The retained gap text, unchanged |
| validator_notice | True only for the reserved final notice appended by validator 2 |
| assessment_required | Incomplete dossier gap, excluding that validator-owned notice |

For dossier_sha256, use the existing SourceVersion calculation:
`sha256(dossier.model_dump_json().encode("utf-8"))`. A retained object-store blob
may have a different serialization/digest; retain and verify that storage digest
too, but do not substitute it for this field. Neither hash may exclude gaps.

Let `J` be the existing sorted-key, compact, UTF-8 JSON encoding with NaN
forbidden. Define:

`gap_id = sha256(J(["sa-review-gap-v1", article_id, dossier_sha256, gap_index, description]))`.

The same frozen dossier always produces the same index; a changed dossier or
gap order changes the IDs. Distinct gaps are not semantically merged. Use the
already validated retained list, including its existing exact de-duplication;
do not add new gap removal. Keep system and model origin, even when their text
describes similar omissions. The host already marks model-origin gaps during A
validation; this is provenance, not free-text materiality inference. On replay,
derive the index from the same retained dossier and validated A provenance,
not current mutable source data. The index is part of B input/request hashing
and retained with the input closure. A response may reference but never redefine it.

Index all retained gaps, including system metadata retained on a complete
dossier. Assessment obligation comes from the host-validated
`evidence_mode == complete` AND `coverage.retained_complete`, not the mere
presence of a string in coverage.gaps. Currently the validator can retain a
page-verification caveat even on a complete dossier. This design neither changes
that completeness calculation nor declares that gap code always non-material.
Complete dossiers receive no gap assessments. For an incomplete dossier, EVERY
system/model gap is included except the validator-added fixed notice defined in
3.1. Its provenance is explicit in the host index (validator_notice); its
assessment_required flag is false. No other code-based filtering is allowed.

Admission still requires a valid A result, authentic source/version bindings,
valid coverage subsets, and valid original citations. Missing raster data cannot
be cited as available. The old checks requiring all paragraph/image IDs and all
image versions to be present become consistency checks against actual retained
coverage, not permission to fabricate completeness. A malformed dossier or an
unresolvable source remains invalid. An incomplete flag with no explainable gap
must fail input admission, not create an empty assessment obligation.

## Fixed Output Contract: One New Array

ComparisonResult adds exactly one required top-level field:
`gap_assessments: array[GapAssessment]`, maximum 1024 entries, with no default.
It is `[]` when there is nothing to assess. Existing result objects and citations
are not copied into it. GapAssessment is a closed object:

| Field | Canonical type and presence |
| --- | --- |
| article_id | Existing OpaqueKey; required |
| target_key | string or null; optional, default null |
| event_id | Existing Digest or null; optional, default null |
| gap_id | Existing Digest; required |
| impact | non_material / material / unresolved; required |
| reason | Existing Text: 1-1000 codepoints; required |

Exactly one of target_key and event_id must be non-null. This exclusive selector
rule is checked locally, without adding a oneOf/discriminator or nested target
union. A non-null target_key must exactly equal an existing supplied target key;
its full target has already passed existing validation. No normalization or new
target is inferred from this string. An event_id must equal the scoped event.

Reference scope is the already bound comparison unit:

- `(article_id, target_key)` addresses its returned article-target outcome:
  relations, negative decisions, or abstention. If that same target has several
  existing role/relation records, one assessment covers the entire keyed group;
  non_material must be justified for all of them. It cannot selectively exempt
  a stricter role. Different target keys can have different impacts.
- `(event_id, article_id)` addresses exactly one event alternative. It does not
  substitute for the article-target assessment or vice versa. An event may
  therefore require both records for the same article, with different impacts.
- The input reference table must be unambiguous before dispatch. Current scope
  uniqueness is by full ResearchTarget, not target_key alone. If two distinct
  target definitions in the final unit share a key, fail preflight rather than
  silently merge them, choose the first, rename keys or split into extra calls.
  This includes implicit event targets. Supporting such an ambiguous unit would
  require another reviewed reference design; it is not solved by prose.

Existing aggregate result bytes (131072), 100 relation/negative/abstention
records, 20 event alternatives, and other source/citation bounds remain. The
1024-row bound is additional, not a budget increase. Calculate the required gap
cross-product at input admission; if it exceeds the row bound or cannot fit the
existing request/result limits, fail before dispatch. Do not silently omit gaps,
truncate reasons/results, split the call, increase limits, repair, or retry.

OpenAI wire projection requires both selectors to be present, using null for the
inactive selector. Anthropic's existing optional/default-null projection omits
the inactive selector. Both encode the same canonical reference; no text/JSON
repair is introduced. Rationale remains semantic evidence for human review,
never text that the host parses into permission.

## Mechanical Enforcement

The validator constructs the expected reference/gap pairs from retained input,
then checks exact set equality against the response, not a natural-language
explanation. Validation order and requirements:

1. Validate the original complete canonical schema and Pydantic contract, then
   existing source, claim, citation, target, event and coverage requirements.
2. Resolve every conclusion reference and gap_id in this unit. The gap must
   belong to that article and the exact bound dossier. Unknown or stale IDs,
   wrong articles, both/neither selectors, duplicates and extra records fail.
3. For every returned outcome using an incomplete dossier, require exactly one
   assessment per indexed gap. This includes abstentions and insufficient event
   alternatives, so their impact is retained rather than left to free text.
   Completed classifications are always covered. Existing missing_targets are
   not returned conclusions: they remain unanswered, gain no authority, and
   cannot be filled by an orphan gap assessment. No existing coverage rule is
   relaxed. Complete dossiers must have zero assessment rows.
4. If any assessment for an article-target group is material or unresolved,
   only an abstention is valid for that group. A relation (including unrelated),
   a negative decision or a write-bearing role is a contract error, even if it
   would later be marked exception. For an event alternative, only insufficient
   is valid in that situation, and it cannot be selected.
5. All non_material permits, but does not prove, a completed classification.
   Existing evidence, contradiction, role, period, suppression, human protection
   and eligibility checks still run. An abstention for a different legitimate
   reason is possible even if all recorded gaps are non-material.
6. A non-null unique-main-article selection requires every candidate's dossier
   to be complete or every gap in its event-candidate assessment to be
   non_material. This includes the selected candidate and ALL alternatives.
   Existing unique-supported, counterevidence, tie and role checks also remain.
   An unresolved competing candidate blocks selection, not unrelated contextual
   conclusions. A selected event relation cannot bypass this through a separate
   non_material article-target assessment.
7. Missing accounting or contradictory structured flags invalidates the whole
   B result. It is a contract/validation error, not a silent abstention, partial
   acceptance, repair or retry. Existing safe failure classification applies.

The system verifies accounting and consistency, not semantic truth. The claim
that a gap is non-material still needs substantive review/evaluation, exactly as
a complete dossier's claimed relationship does. An auto_eligible result remains
distinct from authorization to perform a formal write. No blanket manual-only
policy or blanket automatic approval is added.

Existing event alternatives require original evidence even for insufficient.
This extension does not invent citations where no readable source exists. If
such a dossier cannot satisfy that existing contract, report that limitation;
do not quietly relax its evidence minimum in this change.

## End-to-End Consistency

This is a formal product behavior change, not merely a trial workaround.

| Surface | Required behavior after implementation |
| --- | --- |
| A validation and executor | Preserve valid incomplete A, its mode, all gaps, raw response and usage; allow B analysis without pretending A is complete. Formally invalid A still cannot feed B. |
| Complete dossier cache | Never insert/read/recover incomplete evidence as a complete_cache_key hit, including resume/recovery paths. Retention for audit is not complete-cache reuse. |
| B builder/validator | Generate the host gap index; admit valid partial coverage without weakening source/citation checks; enforce the exact assessment contract. |
| B identity and cache | Bind to the actual gap-bearing dossier_sha256, input gap index, generation and source versions. Same source/key but changed A output is not an interchangeable B dependency. |
| Trial controller/operator | Replace the old incomplete-A skip with actual partial-evidence B analysis. Report A evidence_mode and model-gap count, plus B assessments. No fake B dispatch, usage or result if B was not sent. |
| Persistence/journal | Retain immutable A and B, index, assessments and dependency hashes in the existing closure. Extend the retained ValidatedDecision contract, not only raw transport JSON. |
| Readers/status | Expose gaps with IDs and their per-conclusion assessments together; summaries may link to retained detail but must not silently describe partial evidence as complete. Preserve undecided/missing-target status. |
| Preview/apply/replay | Reconstruct the same B contract including gap_assessments, verify retained hashes and regenerate/compare the gap index, rerun validation and current source/authority fences before writes. No default [] for a missing new field. |

Source touchpoints at the baseline include article_review_dossiers.py,
article_review_decisions.py, article_review_executor.py (normal and recovery),
article_review_batches.py, article_review_store.py, article_review_reader.py,
article_review_http_reads.py, article_relationship_owner.py:_prepare_review,
and the dev trial stages/controller/probe/operator. Inventory downstream output
models and serialization explicitly during implementation; a field surviving in
raw JSON is insufficient if a reader or apply reconstruction drops it.

The original source integrity and pixel citation checks remain. Valid partial
coverage is not malformed coverage. Budget pauses, audit violations, auth/refresh
failures, identity drift, cancellation and cleanup stops remain unchanged.
Unknown B assembly errors still stop as before; do not catch arbitrary exceptions
and continue. A B validation failure retains its full evidence and safe failure
classification under existing trial policy. No automatic formal admission is
granted by private receipts. Old evidence is never rewritten as a V3 result.

## Versions and Schema Size

Proposed identities for this defined change, to be implemented and reviewed later:

| Contract | Baseline -> proposed |
| --- | --- |
| Reading prompt | 2 -> 3 |
| Comparison prompt | 4 -> 5 |
| Dossier schema / validator | 1 / 1 -> 1 / 2 (approved origin-collision fix) |
| Comparison schema / validator | 2 / 2 -> 3 / 3, including retained ValidatedDecision |
| Wire projection identity | 4 -> 5, because the transported contract changes |
| Gap index domain | New sa-review-gap-v1 |
| Adapter transport versions / comparison delivery | Unchanged unless implementation changes those behaviors; report any such change before expanding scope |

All generations, request identities, private receipts and caches for this new
contract must bind the changed prompt/schema/validator/wire versions. Do not
accept old responses by auto-inserting an empty array. Historical records remain
available under their old identity; they do not become current/applyable results.

Read-only design measurement on the baseline: in memory, add exactly the flat
GapAssessment above to ComparisonResult.model_json_schema(), add the required
array with maxItems=1024, and change schema_version const to 3. Feed this proposed
shape through the existing pure provider_schema/schema_complexity functions.
No validator, production file, fixture, prompt or private runner was changed.
Sizes use sorted compact ASCII JSON bytes of the schema only, not HTTP envelope
size or provider-compiled grammar size. Raw counts count definitions once;
expanded counts follow every ref occurrence, as the existing guard does.

| Channel | Stage | Current -> design schema bytes | Raw unions / optional | Expanded unions / optional |
| --- | --- | --- | --- | --- |
| anthropic_api | A | 4983 -> 4983 | 1 / 0 | 1 / 0 |
| claude | A | 4983 -> 4983 | 1 / 0 | 1 / 0 |
| chatgpt | A | 4153 -> 4153 | 1 / 0 | 1 / 0 |
| openai_api | A | 4153 -> 4153 | 1 / 0 | 1 / 0 |
| anthropic_api | B | 12434 -> 13579 | 12 / 7 | 16 / 13 |
| claude | B | 12434 -> 13579 | 12 / 7 | 16 / 13 |
| chatgpt | B | 10544 -> 11536 | 16 / 0 | 24 / 0 |
| openai_api | B | 10544 -> 11536 | 16 / 0 | 24 / 0 |

The existing 16-union/24-optional budget is Anthropic's wire guard, not a universal
canonical/OpenAI limit. Current canonical B already expands to 22 unions; the
proposed canonical shape expands to 24 (raw 16), with 13 optional properties.
Canonical bytes are 10082 -> 10921. Anthropic optional-null projection removes
the two new selector unions on the wire: expanded unions stay 16 and optional
properties change from 11 to 13. No copied target/citation unions are introduced.
Do not claim that canonical or OpenAI expanded counts are at most 16.

For OpenAI, the proposed B has 164 expanded properties, depth 8, 84 enum values,
2719 counted name/enum characters and no large-enum string total. These remain
under the repo's existing guards (5000, 10, 1000, 120000, 15000 respectively).
The design-shape projection passed the existing strict guards for both families;
Anthropic API B nevertheless remains NON-STRICT, auto tool choice, tool or
single-text-JSON delivery, and unchanged complete local validation. Its schema
is reported against 16/24 for comparison, not charged as a strict tool. Claude
and the other channels retain their current delivery/strict policies.

Measurement fingerprints (schema bytes only):

- Proposed canonical B: 4481ab6b9694e16251325bf6e26511fda3cba798c3f99f93c9df636e8e39c505.
- Proposed Anthropic-family B: e32e378b090fa9100b3906c9b40ef36898e4df05f1b2373e423cbd417b39733b.
- Proposed OpenAI-family B: 8db54c44a82e4ea9e6b2a4aaa080a6209713821420eaa047686ab55f18e55fc7.

These are design-shape estimates from actual local projection, NOT hashes of an
implemented new contract, proof of API acceptance, or an authorization draft.
Regenerate measurements from the real Pydantic models during implementation and
report title/description/byte changes explicitly. No complexity guard is loosened.
Provider compiled-grammar acceptance still requires the separately approved probe.

## Candidate-Set Coverage: Confirmed Inventory, Rechecked at Freeze

Keep article_review_decisions.py:_context's candidate-set gate (baseline line
360) unchanged: coverage.complete, no event coverage gaps, matching candidate
count/IDs and candidate_limit. A known candidate with a partial dossier is
different from an article missing from the candidate set. Gap assessments cannot
invent an absent candidate or override this gate. Candidate acquisition/coverage
repair is follow-up work, not part of this change.

Read-only non-gold inventory: blind-trial-run-20261024/execution_manifest_v4.json,
SHA-256 41f45f5cca481070b4d7dbc5fc5c70741547eb7bf3fb73f3d1af0967af40f6dc.
Only scope, article membership and candidate structure were inspected; no gold,
answers, model outputs, article contents or formal database were read.

- 20 cases, 9 event cases / 9 event entries.
- 0 candidate-count mismatches; 0 duplicate candidate lists.
- 0 over-limit event entries; 0 listed candidates absent from listed articles.
- 0 duplicate explicit target keys within manifest scopes. This does not prove
  that final projected/implicit targets can never collide.
- The manifest has matching candidate counts. Read-only confirmation of
  article_review_evidence.py:469-476 shows complete is exactly count == len(rows),
  with gaps empty on equality. The frozen inventory therefore does not hit this
  blocker, as Opus confirmed. Formal frozen inputs will still be checked again.

No observed structural blocker in this allowed inventory justifies changing the
gate or inspecting gold. If a later permitted frozen-input inventory actually
shows incomplete candidate-set coverage, report the blocker before dispatch and
seek a separate scope decision. Do not silently run around it or ask for a gold
case. Dossier-level gap handling alone is not a promise of 20 runnable cases.

## Acceptance Evidence and Execution Sequence

After design approval, write failing tests before implementation. The later
implementation receipt must include at least:

1. Stable gap IDs across identical replay; changed hash/order/text changes IDs;
   no lost system/model gaps or origin, and no gap-code materiality shortcuts.
2. Complete dossier follows the original path with gap_assessments=[]; even a
   retained metadata caveat cannot authorize extra assessments for a complete A.
3. Genuine non-material partial evidence can produce an ordinary eligible
   classification without a complete-cache entry. Two targets can have different
   impacts; low relevance with evidence remains background/incidental.
4. Missing/duplicate/extra/stale/cross-article references, ambiguous target keys,
   both/neither selectors and missing required array all fail. Test article,
   negative and event conclusions, not only one response shape.
5. Material/unresolved permits only abstention/insufficient. A relation, unrelated,
   negative or event selection with those flags invalidates the WHOLE result.
   No reason-text rewriting can change this. Test all gaps and multiple outcomes.
6. One complete/supported candidate plus a partial unresolved competitor cannot
   yield a non-null selection. All-non-material gaps still do not bypass existing
   ties, counterevidence, protections, role/period or candidate-coverage gates.
7. Unclear reading versus clearly conflicting evidence uses the existing codes;
   no invented citations, general confidence penalty or gap-type allowlist.
8. A -> actual validated dossier -> B end-to-end for each channel: complete,
   system gap, model gap, both, legitimate abstention, malformed A, missing
   raster citation, other assembly error, budget pause and audit stop. Prove
   incomplete data cannot enter the complete cache on normal or recovery paths.
9. Persistence/readers/preview/apply round-trip the same gap index, assessments
   and dossier hash. Tampering with a gap or deleting an assessment fails at
   revalidation; old versions do not silently upgrade or authorize writes.
10. Real SDK + MockTransport/fake CLI bodies contain the projected contract;
    local validation still enforces the entire canonical schema. Anthropic API B
    remains non-strict with current delivery handling; no retry/repair appears.
    Record all 4 x 2 schema sizes and complexity counts, plus bounded overflow.
11. Mutation evidence must catch missing accounting, material-to-relation,
    unresolved competitor selection, wrong dossier binding, dropped persistence
    field, incomplete-cache insertion and old-generation acceptance. Restore
    original bytes after mutations; preserve old and new evidence separately.
12. Run affected suites, private runner tests and SQL/hygiene/deployment gates;
    agree the full-backend checkpoint with Opus for this cross-module change.
    Do not report design measurements as test completion.

Historical A replay stays private and diagnostic. Preserve original outputs;
never delete real gaps to make B pass. The earlier 5L expectation of automatically
skipping every incomplete A is superseded by this design after approval. A
counterfactual replay with removed gaps is not production response repair or
proof that the real gaps were harmless.

Sequence after implementation and Opus review:

1. Freeze the new program, schemas/prompts, builders/validators and fixtures.
   Produce new unsigned drafts and private operator for separate review.
2. The fixed synthetic B-probe dossier must have a genuinely present synthetic
   reading gap: e.g. a declared second image ref with an unavailable preparation
   outcome and no retained pixels. Construct and validate it through normal A
   rules; do not just toggle a flag or attach an arbitrary unbound gap string.
   Keep available source evidence and avoid external fetches. Its descriptor,
   preparation outcome, dossier/hash and gap index all enter fixed-dossier pins.
3. Under separate user authorization, run the 4-channel, 2-stage probe. B remains
   independent of live A, but ALL four B requests now contain the incomplete
   fixed dossier and require real nonempty gap assessments. A valid abstention
   is not a completed classification; report which occurred and its impact.
   Do not pre-fill an always-non-material answer or alter the pixel rubric.
4. Only after the probe passes and Opus reviews it may user separately authorize
   the 8-row synthetic A -> real A output -> B run. Old 5J successes do not
   count as acceptance of this new schema. Real-article trials remain separate.

The changed input/schema size must be re-estimated against existing limits and
budget formulae; this design does not grant additional tokens/calls. Existing
drafts expire 2026-10-31T15:49:31Z. User approved regeneration in this offline 5L
delivery at that SAME expiry. Do not extend it, copy an expired grant, issue
authorization or invent final request hashes.

## Non-Goals, History and Review Checkpoint

Future-development scenarios, case retrieval, monitoring, hypothesis/outcome
history and post-hoc learning are follow-up research work. They must not supply
hypothetical facts to the classifier or add fields to this repair. Candidate-set
acquisition/coverage repair is also deferred as above. No general schema redesign,
new model pass, retry, response repair, transport relaxation or gap-type exception
is included. Existing pixel grading, auth/audit controls and deployment pins
remain outside this design change.

Opus manages the separately versioned gold draft under the general grading rule;
Codex neither handles gold nor asks about individual cases. No gold file has
been read or changed. No real article contents were needed for this revision.

Preserved prior drafts:

- V1: SA_REVIEW_PARTIAL_EVIDENCE_DESIGN_20261028.v1-ccbf3770.md;
  SHA-256 ccbf3770cbde5d7031b400716127e5b036b9e6729984ae3a98128d501bd4e1c8.
- V2: SA_REVIEW_PARTIAL_EVIDENCE_DESIGN_20261028.v2-51a20201.md;
  SHA-256 51a20201b8fa694acc5e325fc592ee1a88bcbaa7cea6a16183d5d1f2024d858d.

The original V3 step changed only the design. The approved 3.1 delivery permits
offline code/tests, new private artifacts and bounded normal-auth readonly
preflights, not models, login/refresh, formal data/Settings writes, grant issuance,
merge/push or evidence cleanup. Old drafts/scripts/evidence remain untouched.
Stop after offline delivery for Opus review; live acceptance is separately gated.
