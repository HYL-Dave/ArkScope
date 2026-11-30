# Article Review Trial: Preflight Blocked

Status: stopped before the first synthetic model dispatch. This is not a
completed synthetic trial or a measurement of model quality. All eight requested
model/auth rows remain not attempted. Real-content approval is still pending
the user's review of a completed synthetic stage.

Baseline: `a36dea287b1d873bb8f7ff89e73345dc3a4b2863`.
No runtime, prompt, schema, builder or test was changed. No merge, push,
credential switch, Settings change, registration or login was performed.

## Outcome And Usage

| Item | Outcome |
| --- | --- |
| Planned model/auth rows | 8 |
| Synthetic Stage A / Stage B dispatches | 0 / 0 |
| Real-stage dispatches | 0 |
| Provider refusals, rate limits or model-result failures | None observed; no requests sent |
| Model input/output tokens | 0 / 0 attributable to this trial, because no dispatch occurred |
| Sent images / image bytes | 0 / 0 |
| Image downloads | 0 |
| SDK runs / trial spend | 0 / 0; no provider usage receipt exists |
| Model latency | Not applicable |
| Real-stage token ceilings | Not finalized; no synthetic measurements or complete reservation freeze |
| Request hashes | None; no approved live request was constructed |
| Production SA database / private copy | Not accessed / not created |
| Blind HTML / reveal key | Not created; there are no model judgments to present |

The execution manifest and the gold directory were not read, including no gold
hash verification. Only explicit non-secret account metadata columns were queried
from the profile database, with `mode=ro`, `query_only` and a read-column
authorizer. Account IDs and aliases remain in the private preflight manifest.
No secret column, token file or keyring was inspected. No IB Gateway or Chrome
debugging connection was made.

## Blocking Findings

1. **No first-live-probe authorization path in the reviewed entry points.**
   `article_review_route.ReviewRoute.live_admitted` (line 128) requires receipt
   status `live_passed`. `review_wire_payload` (line 426) and
   `review_transport_controls` (line 439) reject otherwise with
   `review_live_admission_required`. The resolver also requires a matching
   receipt and both stage schema probes. `fixture_passed` plus per-request user
   approval cannot authorize a real adapter dispatch; `test_only` is restricted
   to fake clients. No matching completed live receipt or separate bootstrap
   authorization was supplied for this initial trial, and no separate trial
   entry point was found in the reviewed code. Fabricating `live_passed`, using
   `test_only` with a real client, or bypassing the adapters was not attempted.

2. **The resolver only captures the globally active credential.**
   `article_review_route._capture` (line 175) makes the provider's active row
   authoritative. `resolve_review_route` (line 205) has no explicit selected
   credential parameter. The requested API accounts exist but are inactive;
   the active accounts are the requested subscriptions. Therefore the existing
   resolver cannot represent the requested API rows unchanged, without an
   additional reviewed selection mechanism. Global activation was not changed,
   and no private store wrapper was used to misrepresent active state.

These are preflight integration blockers, not evidence that any model or
account is unusable. The database's `chatgpt_oauth` label alone does not prove
an official SIWC registration. Official protocol/registration revision and the
exact Claude CLI revision remain unverified, without reading token storage.

## Partial Freeze Evidence

The private manifest is explicitly `complete_freeze=false`; it is not a ready
execution authorization. SDK package versions match the reviewed adapters:

| Package | Installed version |
| --- | --- |
| `openai` | `3.26.1` |
| `anthropic` | `1.12.1` |
| `claude-agent-sdk` | `0.2.165` |

| Stage | Prompt / schema / validator | SYSTEM_PROMPT SHA-256 |
| --- | --- | --- |
| Reading | `1` / `1` / `1` | `a8c505294573957e0d6338c0f6f97df9c901872cb315b910dc7e3d93c3fd999b` |
| Comparison | `3` / `2` / `2` | `33a3f6e9b44ec63655155b890b2106820f54dd594eb1f8f3ae8cddb574535acc` |

The comparison prompt matches the user's pin. The private manifest retains
all eight requested model/auth/account bindings and the granted per-stage
Claude SDK budget thresholds, without any secret values.

Evidence is under the user-designated private run directory, in
`codex-preflight-tcxc2zln/`. Its preflight manifest SHA-256 is
`3f474efe798ad3b3babf34f825a8ccbd1f498296e1545c7256ade54343e57051`.

Existing offline admission tests: **7 passed**, no failures/errors/skips:

- `test_unapproved_or_fixture_live_dispatch_never_calls_transport`;
- both `test_entire_payload_and_full_stage_schema_survive_admission` cases;
- all four `test_pinned_memory_only_binding_and_safe_provenance` cases.

They ran through `tests/offline_runner.py`, private fixtures and a loopback-only
network namespace. Every `src`/`tests` source hash is identical before and after.
JUnit SHA-256: `5b624ab5ef4af3eaec1fd0b1c6fbb7b031a6f8d3d5083fc7ce068c23ad620906`.

## Handoff

Stop under the user's blocking-bug rule. Opus should review the missing probe
authorization and explicit account-selection paths. Any implementation change
requires a separately authorized fix and a newly frozen baseline before live
execution; the runtime freeze was not silently lifted. No request to increase
token allowances or change the selected accounts has been made.
