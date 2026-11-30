# Provider SDK Admission: October 9

Status: candidate from `acd2e502` complete for Opus review; not deployed. The user
approved adapting to installed packages, not downgrading them. Opus reviews the
whole batch before deployment. Subsequent operator consent authorizes only the
bounded live gates listed in the companion admission report, after offline checks.

## Scope and Sequence

1. Compare tagged upstream sources for Claude SDK 0.2.163 -> 0.2.165 / bundled
   CLI 2.1.286 -> 2.1.294, Codex 0.159.3 -> 0.162.0, OpenAI 3.22.1 -> 3.26.1,
   Agents 0.22.3 -> 0.23.1, and Anthropic 1.11.0 -> 1.12.1. Record contracts,
   schema/config deltas, binary identity and pending live gates.
2. Test exact version admission/rejection and the actual closed Codex launch
   arguments, then update runtime gates and pins. Preserve isolated homes,
   environments, strict config, cleanup, and the existing web-only exception.
3. Run targeted tests, mutations and the complete backend via
   `tests/offline_runner.py`, sequentially. Report the two real Codex process
   tests blocked by the offline guard; do not bypass it. Frontend is unchanged.
4. On the separate official-login branch, add the two requested callback-client
   and non-function-tool regression tests and run their mutations. Do not merge
   either branch into production or deploy without approval.

## Decisions

- Only Codex 0.162.0 is current. Old allowlisted versions become historical:
  their strict config rejects new feature keys. One exact closed contract is
  preferable to adding legacy version-conditional configuration.
- Claude Python SDK source differs only in version metadata. The CLI admission
  still needs a new live negative gate; prior receipts cannot establish it.
- Research/structured Claude calls expose only task MCP tools. The existing
  lifecycle web driver intentionally exposes WebSearch during its search phase;
  do not disable or broaden that separate contract.
- Static `--version` / config/schema source inspection does not authorize an
  authenticated runtime or inference. The separately authorized live gates must
   produce new receipts; no automatic retries or fallback. Separately authorized
   normal refresh is recorded in the report, not covered by read-only consent.

## Review Focus

- New Codex capabilities, especially default-enabled flags and managed worktree
  tools, must not cross the closed launch boundary; old versions must fail early.
- Account/model and web thread/turn schemas must retain consumed required fields;
  optional upstream additions are not permission to execute new tools/events.
- Claude must still validate all four versions before token access; exact model,
  tool inventory and `apiKeySource == "none"` require fresh live evidence.
- Do not change SA, Gateway, routes, production data or settings. The later
  explicit one-refresh consent permits only the normal credential lifecycle.
- Separate offline compatibility evidence from live provider admission.

## Verification Log

- Baseline: runtime files, 18 passed / 5 failed. Failures are the expected old
  version gates against the upgraded shared environment.
- Source archives and raw test outputs are private, outside the repository.
- Remaining gates and final results are recorded in the companion admission
  report; live gates are not implied by passing offline tests.
