# Isolated SA Acceptance

Status: review candidate, not authorization to copy production data or run a
model. The launcher is separate from the approved D launcher, which is unchanged.
Only synthetic data and fake transports were used to verify these tools.

## Boundaries

- All writes belong to a private `0700` session: six database copies, the
  collector identity marker, configuration, locks, review assets, logs, frontend
  build, Electron profile, browser profile and native-host registration.
- SQLite snapshots use `mode=ro`, `query_only`, single-step `backup(pages=-1)`
  and `quick_check`. The explicit source directory is writable only during the
  offline snapshot sandbox so SQLite can create WAL/SHM sidecars. Main database
  files and the collector marker are read-only mounts. No credential columns
  are inspected. Each database is a consistent snapshot; the six snapshots
  are not a cross-database transaction.
- The five App DB overrides also cover the derived `sa_company_refresh.db`
  location. Its matching `.identity` is copied and checked against the ledger
  before and after copying. If both are absent, the isolated collector starts
  empty; a partial or mismatched pair is rejected.
- Scheduler, automatic background startup collection and IBKR are disabled.
  No operator `config/.env`, local YAML or provider environment variables are
  loaded. OpenAI API-key execution is blocked. Later user-operated subscription
  requests use the ordinary system keyring; tokens are not exported or copied.
- App/native-host execution mounts production paths read-only. A private
  extension copy points to `com.arkscope.sa_acceptance.<session-id>`, never
  `com.mindfulrl.sa_alpha_picks`. Registration lives in the explicitly selected
  private browser data directory, not the daily browser's default directory.
  Do not load this extension in the daily browser profile.
- The sandbox maps the session's private `tmp` directory onto `/tmp` and sets
  `TMPDIR=/tmp`. This keeps Chromium's Unix socket paths short without writing
  to the host's `/tmp`; diagnostics under that mount are in the session copy.
  Explicit desktop/browser launches mount only the selected local X11 socket
  read-only into this private `/tmp`; headless checks do not expose it. This also
  permits the authorized offline synthetic window without network access.
- No conversion runs at App startup. A reviewed, clean commit and an explicitly
  approved copy-conversion plan are required. Conversion is not content review;
  converted links remain marked as not re-reviewed, including manual links.
- Close the daily App's Research jobs on the same subscription during acceptance.
  The isolated and daily App share the login even though their databases differ.

## Operator Steps After Approval

Use the reviewed target-SDK interpreter and the exact reviewed commit. Run from
the reviewed worktree; no package installation is part of these steps.
`init` prepares the empty `data` and `apps/arkscope-web/dist` mount destinations,
including on a fresh checkout; it never copies data into them. It first checks
the existing `node_modules` for Vite and Electron. If these are missing, it stops
before creating a session and names the directory to link to an existing reviewed
dependency tree. Do not install or upgrade dependencies for this acceptance.

```bash
PY=/path/to/reviewed/python
LAUNCH=tools/dev/sa_review_acceptance/launch.py
REVIEWED_COMMIT=<full-reviewed-commit>
"$PY" "$LAUNCH" init --reviewed-commit "$REVIEWED_COMMIT"
SESSION=<private-session-path-printed-above>
```

Only after separate permission to copy the production data:

```bash
"$PY" "$LAUNCH" snapshot --session "$SESSION" --source-data /explicit/approved/data
"$PY" "$LAUNCH" plan --session "$SESSION"
```

Review the private `conversion-plan.json`, including each before/after row.
Approve that exact `plan_sha256` before applying to the copy:

```bash
"$PY" "$LAUNCH" apply --session "$SESSION" --approved-plan-sha256 <approved-hash>
"$PY" "$LAUNCH" build --session "$SESSION" --reviewed-commit "$REVIEWED_COMMIT"
"$PY" "$LAUNCH" app --session "$SESSION" --reviewed-commit "$REVIEWED_COMMIT"
```

The build records its clean commit and the digests of the isolated frontend files.
The App checks both before opening. For an old, missing, or mismatched build
(`acceptance_web_rebuild_required`), close the isolated App and run the two
build/app commands above with the reviewed commit. Do not create a new session.

The desktop shell chooses a free local port. The launcher prints progress and
private log paths. Its actual renderer checks `/sa/article-review/runtime` for
`ready`, `can_write=true` and `can_spend=true`; a failed check closes the test
window and reports failure. This is only startup permission validation, not a
successful model capability check.

In a second terminal, launch an installed Chromium-based browser using only the
session profile. Load the unpacked extension from `$SESSION/extension` (the
launcher also supplies `--load-extension`). Copy its ID from `chrome://extensions`:

```bash
"$PY" "$LAUNCH" browser --session "$SESSION" --reviewed-commit "$REVIEWED_COMMIT" --browser /path/to/chromium
"$PY" "$LAUNCH" register --session "$SESSION" --extension-id <32-letter-id>
```

Reload the extension after registration. The daily native-host registration is
not touched. If the copied collector says an acquisition is active, the browser
launcher stops; inspect and cancel/resolve that activity in the isolated App
first. Do not modify the original collector to make this check pass.

## Acceptance Checklist

Record results and error codes, not credentials or model response bodies.

| Location | Operator action | Expected result |
| --- | --- | --- |
| SA article review | Open the page | Runtime ready; write and spend permissions available; any block has a reason |
| Review settings | Select an approved subscription/model/effort | Human-readable channel; SDK warning does not block merely for being newer |
| Capability preview | Inspect, then explicitly confirm | Synthetic data only; minimum 2, maximum 6 calls; quota warning; no article-link changes |
| Capability result | Inspect success or failure | Passed date and SDK, or stage/attempt/category; no automatic transport retry |
| Three authorized SA requests | Run from the App, using the separately agreed article selection | Per-preview call count and authorization respected; saved answers, usage and link audit visible |
| Extension in private browser | Capture the agreed article and inspect it in the App | Only copied SA/collector DBs change; normal daily host not contacted |
| Holding article links | Inspect entry, latest analysis and exit slots | Add/trim does not replace entry; no-action analysis preserved without an event role |
| Manual correction | Inspect before/after, explicitly confirm one agreed correction | Manual protection and history retained; no background overwrite |
| Interrupt/resume | Stop an agreed batch and continue it | Completed stages reused; ambiguous dispatch requires confirmation, not an automatic retry |
| Image preparation | Inspect any naturally occurring failure | Only affected batch interrupted; original code visible; queries and other batches remain usable |

The capability check is **not** one of the three SA requests. A batch can make
multiple model calls, so do not treat three batches as an authorization for an
unbounded number of calls. Confirm each preview against the approved scope.
Do not deliberately damage copy files to force an image failure during live
requests; the failure path has offline coverage and remains an acceptance gate.

## Recovery And Cleanup

`apply` makes `backups/sa_capture.before-conversion.db` before changing the copy.
The schema conversion is atomic; the subsequent explicit review-identity binding
is a separate transaction. If that binding fails, no App is started and replay
does not silently rebind a schema-14 database. Preserve the private logs and use
a new copy/approved recovery plan. Already-bound review data requires a separate
plan; this tool does not rewrite its identity or historical receipts.

On an interrupted snapshot, partial targets are retained and cannot be
overwritten. Preserve the small failure records and create another session.
Execution logs have unique filenames; a later run does not replace an earlier
failure. Do not publish these private files without a redaction review.

After acceptance, save only the reviewed, redacted small records outside the
session. Close the isolated App, browser and host processes, then:

```bash
"$PY" "$LAUNCH" cleanup --session "$SESSION"
```

Cleanup rejects symlinks, paths outside the dedicated session parent and active
session locks. It deletes only that explicit private copy. It is not a branch,
daily data or historical-evidence cleanup command.

## Offline Verification

`tests/test_sa_review_acceptance.py` covers WAL snapshots (including a concurrent
writer), collector identity, approved 227-link conversion, replay identity,
path/credential/broker boundaries and a headless page reading the real runtime
permissions. A real headless Chromium extension also exchanges a synthetic
message with its private registered native host. Both browser cases are in the
extended tier:

```bash
python -m pytest tests/test_sa_review_acceptance.py --run-extended
```

This synthetic browser test does not open Electron or call a provider. It does
not replace the later user-operated window, extension and live SA acceptance.
For the separately authorized offline synthetic desktop preflight,
`SA_ACCEPTANCE_SYNTHETIC=1` blocks keyring access, records visible-window/runtime
readiness and a synthetic screenshot, and closes after readiness (20-second
internal watchdog). The caller also enforces an external process watchdog and
isolates networking. Do not set this mode on a production snapshot session.
