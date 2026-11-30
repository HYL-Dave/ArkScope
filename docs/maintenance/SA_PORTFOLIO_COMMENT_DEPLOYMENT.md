# SA Portfolio-Article Comments Deployment Draft

> Portfolio case identifiers are fictional. Historical counts and operational timestamps are unchanged. Do not use example identifiers to select live records.

**Review package only. No deployment, live preview, backup or setting change has
been performed during preparation.** Obtain separate user authorization for a
maintenance window and the final full candidate hash after Opus review.

## Scope And Frozen Candidate

- Production baseline: `0d7abbc3a9cdd83ef1ac6fee37d7ea5b325d0e44`, schema v12.
- Reviewed runtime commits: `291e2c2b`, `ac5d1495`, `584892bf`. The follow-up
  adds writer-boundary tests and this package, not runtime changes.
- Use the approved tip of `fix/sa-portfolio-comments-20261019`, in
  `<worktree>`, by **full immutable hash**.
  Do not deploy an unreviewed newer branch tip. The range also contains reviewed
  design documents; it contains no LLM implementation.
- One maintenance window; estimated attended downtime **10-20 minutes**, not a
  measured production duration. Natural-scan acceptance happens after restart
  and may take several existing Alpha Picks cycles. Do not increase frequency.
- No schema migration, frontend product change, dependency install, permission
  change, data conversion, deletion, archive release, signal extraction or LLM
  request. Global `comment_max_article_age_days=0` stays 0. Preserve every other
  setting, schedule, model route, login and Gateway state; do not push.

The added window is only for unlinked, provider-ticker-less AP articles of type
`recap`, `commentary` or `webinar`: publication day 0 through day 30 inclusive,
using New York dates; recent-only traversal, never history repair. It is not a
global retention rule. No forced scan or extending an expired window is approved.

## Evidence And Deadlines

Opus's supplied private-copy review (not a new production read here): 424
articles, 54 changed decisions; 5 eligible, 49 expired; no stock/body decision
changes. Re-evaluate at the actual maintenance observation time. An expired or
newly linked row is an explained difference, not permission to bypass a guard.

| Article | Supplied review status | Time condition |
| --- | --- | --- |
| 9500141 | Eligible before expiry | Expires 2026-10-19 00:00 New York (04:00 UTC, 12:00 Taipei) |
| 9500142 | Eligible before expiry | Expires 2026-10-26 00:00 New York (04:00 UTC, 12:00 Taipei) |
| 9500144 | Eligible | First **successful** natural scan required by 2026-10-30 |
| 9500145 | Eligible | Recompute deadline from retained publication date |
| 9500147 | Eligible | Recompute deadline from retained publication date |

9500144's October 30 operational deadline protects early comments from the
rolling 30-day capture window. It is distinct from the publication-date
admission deadline. Do not claim a failed attempt meets it.

The first-success reservation is **not hard-coded to 9500144**: never-attempted
eligible articles first (oldest publication, then ID), then failed attempts by
oldest attempt time; parked articles cannot take the slot. At most one reserved
slot in four quick navigations. Earlier eligible articles may precede 9500144.
Record actual `comment_scope.portfolio_article.reserved_article_id` and the
reason/order on each natural receipt. Require 9500144 to remain pending after a
failed attempt, rotate fairly, and succeed before its deadline. If the preview
cannot support that deadline under the unchanged schedule, report and obtain a
new decision; never silently prioritize an ID or force a scan.

## 1. Authorize, Freeze And Drain

Only in the authorized maintenance window, set the reviewed full `TARGET` and a
new private `WINDOW` outside all worktrees. These commands are instructions,
not an authorization to run them now:

```bash
set -euo pipefail
export ROOT="${ARKSCOPE_REPO_ROOT:?set ARKSCOPE_REPO_ROOT}"
export CANDIDATE="${ARKSCOPE_WORKTREE:?set ARKSCOPE_WORKTREE}"
export PY="$HOME"/.virtualenvs/llm_app/bin/python
export BASE=0d7abbc3a9cdd83ef1ac6fee37d7ea5b325d0e44
: "${TARGET:?Set the user-approved full candidate hash}"
: "${WINDOW:?Set a new private absolute directory outside the repositories}"
export TARGET WINDOW
test "$(git -C "$ROOT" branch --show-current)" = master
test "$(git -C "$ROOT" rev-parse HEAD)" = "$BASE"
test "$(git -C "$CANDIDATE" rev-parse HEAD)" = "$TARGET"
git -C "$ROOT" merge-base --is-ancestor "$BASE" "$TARGET"
git -C "$ROOT" status --short
git -C "$CANDIDATE" status --short
git -C "$ROOT" diff --stat "$BASE" "$TARGET"
git -C "$ROOT" diff --exit-code "$BASE" "$TARGET" -- src/sa_capture_store.py apps/arkscope-web extensions/sa_alpha_picks/manifest.firefox.json
git -C "$ROOT" diff --exit-code 584892bf "$TARGET" -- src extensions apps
```

Expected: full hashes match, ancestor check succeeds, final two diffs empty.
Stop for baseline drift, unexpected files, dirty product paths or assertions.
The three known `data_sources/*.md` git-crypt worktree differences are not this
release; do not stage, revert or clean them. Confirm they are absent from the
commit range. Freeze their status separately if present.

Read App `/sa/acquisition-status`, `/sa/extension-health`, `/jobs/status` and
current settings/schedule state through the existing authenticated local App
path. Require collector idle, no `recovery_required`, no SA active/pending work,
no running IBKR news/price work, and outbox empty. Do not call Gateway, take its
lock, clear a queue or kill working collectors. Read process status again after
shutdown; the previously reviewed private `cutover.py` **status/require_stopped
only** may be reused. Its other deployment/backup actions are out of scope.

Firefox: `about:debugging#/runtime/this-firefox` -> SA Alpha Picks Exporter ->
Inspect -> **extension Console**, not a website Console:

```javascript
(async () => {
  const s = await browser.storage.local.get([
    'saAcquisitionPending', 'arkscope.sa.telemetryOutbox.v1'
  ]);
  console.log(JSON.stringify({queue:saAcquisitionQueue.status(),
    active:Boolean(saAcquisition.running || saSyncJobInFlight),
    pending_task:Boolean(s.saAcquisitionPending),
    pending_count:(s['arkscope.sa.telemetryOutbox.v1'] || []).length
  }, null, 2));
})();
```

Require active null/false, routine/background 0, blocked reason null, outbox 0.
If `browser` is undefined, select the extension's own Inspect Console; do not
paste credentials or move the query to another browser. Export this window's
extension state with the existing reviewed export procedure, verify its idle
summary, then have the user disable the extension, close capture tabs and App.
Confirm old backend, desktop children and native hosts have ended. No Chrome
automation is required. An old export is not this window's backup.

## 2. WAL-Safe Backup And Baseline

Use a new mode-0700 private window, `umask 077`. Explicitly resolve the active
capture/profile/collector DB paths from the existing launch configuration;
do not assume a different profile or environment override. Default files are
`$ROOT/data/sa_capture.db`, `profile_state.db`, `sa_company_refresh.db`.
Do not open a store owner just to inspect them: that can create or migrate a DB.

The following Python helper block operates only on explicit paths. Run it from
the frozen candidate only after shutdown. It uses the SQLite backup API, checks
integrity/FKs before and after, compares logical contents, and refuses an
existing destination. It never prints bodies, settings or credentials.

```python
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import sqlite3
from src.sqlite_backup import backup_connection

def readonly(path):
    path = Path(path).resolve(strict=True)
    conn = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=5)
    conn.execute('PRAGMA query_only=ON')
    conn.execute('BEGIN')
    return conn

def database_state(conn):
    assert conn.execute('PRAGMA integrity_check').fetchall() == [('ok',)]
    assert not conn.execute('PRAGMA foreign_key_check').fetchall()
    digest = sha256()
    for statement in conn.iterdump():
        digest.update(statement.encode('utf-8'))
        digest.update(b'\n')
    return {'schema_version':conn.execute('PRAGMA user_version').fetchone()[0],
            'logical_sha256':digest.hexdigest()}

def cold_backup(source, destination):
    source, destination = Path(source).resolve(strict=True), Path(destination)
    assert not destination.exists() and not destination.is_symlink()
    with closing(readonly(source)) as conn:
        before = database_state(conn)
        backup_connection(conn, destination)
        assert database_state(conn) == before
    with closing(readonly(destination)) as conn:
        assert database_state(conn) == before
    with destination.open('rb') as stream:
        digest = sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return {**before, 'file_sha256':digest.hexdigest()}
```

Call `cold_backup` for the three explicit source paths into
`WINDOW/cold/<name>`, and privately record the returned values with UTC time,
SQLite version/source ID, full target/base hashes and paths. Capture schema
must be **12 before and after**. Store this window's extension export mode 0600
alongside and hash it separately. No `cp` of only a live DB file, checkpoint,
direct SQL write, migration or integrity repair. An incomplete/failed backup
stops deployment; retain it as failed evidence, do not overwrite or restore it.

On the cold copies, use query-only SQLite and the candidate's
`read_article_scope_context(sa_db=..., profile_db=...)` plus
`decide_article_acquisition(..., now=<same aware UTC>)` for the five IDs and all
unlinked portfolio articles. Parse the actual settings with
`parse_article_settings` from the cold profile's `profile_settings`, not a
default/new profile. Record article date/type/archive, membership, allowed,
reason, deadline, stored count, scan policy/fetched/attempt/checkpoint and
repair/structure baseline; retain output privately without article bodies.

Compare baseline and candidate decisions on the **same cold copies and clock**,
in separate Python processes/workspaces with all DB paths explicit. Expected
body/stock changes zero; portfolio-only changes explain age/eligibility. For
the actual reservation preview, run `save_sa_articles_meta([], mode='quick')`
**only on fresh disposable writable copies of both cold DBs**, using
`tests/offline_runner.py` protections or equivalent isolated profile/config;
it is a writer and must never be used as a live read-only probe. Print
`comment_scope`, selected IDs and exclusions; compare to natural receipts later.
Do not run a repair plan/claim/scan in this preview.

Show the user the refreshed eligible/expired list and first-success order,
not the old fixed total of five. Get explicit approval for switching to the
exact target after these checks. A first-scan deadline cannot authorize a
different setting, exception, identity link or extended window.

## 3. Update Native Code, Build And Reload

The stable native launcher loads `src/sa_native_host.py` from its configured
`project_root`; it does not bundle old Python code. During the window inspect
only `project_root`, `python_path` and `host_script` in
`~/.config/arkscope/sa_native_host.json` (or its existing environment override),
and the Firefox native-messaging manifest's launcher path. Require the expected
ROOT/interpreter, **resolved `host_script` exactly equal to
`$ROOT/src/sa_native_host.py`**, and no surviving old host. If the config omits
`host_script`, verify the launcher's effective default resolves to that same
path. An explicit override wins over `project_root`; hashing the expected file
alone does not prove Firefox will execute it. If any path differs, stop and
report; do not run the installer, rewrite manifests, copy another host or change
configuration.

After approval, with App/extension still stopped:

```bash
git -C "$ROOT" merge --ff-only "$TARGET"
test "$(git -C "$ROOT" rev-parse HEAD)" = "$TARGET"
"$PY" "$ROOT/extensions/sa_alpha_picks/build_firefox.py" \
  --source "$ROOT/extensions/sa_alpha_picks" \
  --output "$ROOT/extensions/sa_alpha_picks/build/firefox"
sha256sum "$ROOT/src/sa_native_host.py" \
  "$ROOT/extensions/sa_alpha_picks/build/firefox/background.js" \
  "$ROOT/extensions/sa_alpha_picks/build/firefox/extension_run_protocol.js"
git -C "$ROOT" status --short
```

No merge commit/cherry-pick/rebase to work around a failed fast-forward. All
commands must exit 0. Compare the full generated build with the separately
rehearsed candidate build. `background.js` is transformed by the builder, so
its **generated** hash, not the source-file hash, is the loaded-file reference.
No frontend rebuild is needed if the frozen frontend diff above stays empty.
Recheck logical DB hashes before restart: they must equal the cold baseline;
deploying this code is not permission to change any retained row.

Record a UTC reload fence. Ask the user to reopen App, enable SA Alpha Picks
Exporter in `about:addons`, then press **Reload** in
`about:debugging#/runtime/this-firefox`. If Firefox requires the temporary
package path, use `extensions/sa_alpha_picks/build/firefox/manifest.json`.
Open popup once and wait. Do not press Sync, Repair Next or Article Link Review.
No new permissions. The next native invocation must use the newly merged host.

In the extension Console, verify the loaded build and receipt queue:

```javascript
(async () => {
  const hashes = {};
  for (const name of ['background.js', 'extension_run_protocol.js']) {
    const response = await fetch(browser.runtime.getURL(name));
    if (!response.ok) throw new Error('Packaged file unavailable: ' + name);
    const digest = await crypto.subtle.digest('SHA-256', await response.arrayBuffer());
    hashes[name] = Array.from(new Uint8Array(digest), x => x.toString(16).padStart(2, '0')).join('');
  }
  const s = await browser.storage.local.get([
    'arkscope.sa.telemetryOutbox.v1', 'arkscope.sa.telemetryOutboxState.v1',
    'arkscope.sa.lastRun.v1'
  ]);
  const r = s['arkscope.sa.lastRun.v1'] || {};
  console.log(JSON.stringify({observed_at:new Date().toISOString(), hashes,
    queue:saAcquisitionQueue.status(),
    pending_count:(s['arkscope.sa.telemetryOutbox.v1'] || []).length,
    evicted_count:(s['arkscope.sa.telemetryOutboxState.v1'] || {}).evicted_count || 0,
    last_run:{operation:r.operation, audit_state:r.audit_state,
      audit_reason_code:r.audit_reason_code, run_id:r.run_id}
  }, null, 2));
})();
```

This fetch reads packaged extension assets, not SA or a remote service. Loaded
hashes must match the newly generated build. The evicted counter is cumulative,
not a new-loss count; compare its baseline. A pre-reload last receipt is not
evidence of a new scan.

## 4. Read-Only Natural Acceptance

1. `/healthz`, `/sa/acquisition-status`, `/sa/extension-health` normal; collector
   releases, no recovery/protocol errors, outbox drains. Settings, schedules,
   model routes/logins unchanged, age limit remains 0; schema remains v12.
2. First natural Alpha Picks receipt after the fence reports the portfolio
   reservation and selected IDs in its detail result. Record run ID/times and
   `comment_scope`, `quick_workload`, `comment_progress`, exclusions and backlog.
   A parent status alone does not prove the target article was scanned.
3. Query the five articles without a store constructor or native save call:

```sql
SELECT a.article_id, a.published_date, a.article_type, a.comment_archive_id,
       (SELECT COUNT(*) FROM sa_article_comments c WHERE c.article_id=a.article_id) AS stored,
       a.comments_fetched_at, a.comment_scan_attempted_at, a.comment_scan_policy,
       a.provider_comments_count_at_last_scan, a.comment_backfill_pending,
       a.comment_repair_target_revision, a.comment_recovery_state,
       a.structure_rebuilt_at
FROM sa_articles a
WHERE a.article_id IN ('9500141','9500142','9500144','9500145','9500147')
ORDER BY a.published_date, a.article_id;
```

   Use `mode=ro` + `query_only`; compare to the backup. For each first usable
   scan, require `comments_fetched_at` after the reload fence, recent policy,
   matching natural attempt/receipt and source evidence; usable zero is valid
   only with its successful zero-count evidence. Failed policies must not
   fabricate fetched/checkpoint evidence and must retain first-success priority.
   A recent partial scan can be usable; distinguish first success from complete
   traversal and report its pending progress honestly.
4. No **portfolio-targeted** history handoff, new repair revision/pending debt
   or history structure rebuild. Existing stock repair work may continue, so
   do not require the entire global repair queue to be empty. Provider history
   checkpoint stays unchanged. Expired rows neither write late comments nor
   retain a new perpetual repair request; do not clear pre-existing flags.
5. Check 9500144 succeeds by October 30. If it fails, record the reason, rotation
   and next normal opportunity. If earlier IDs take the reservation, explain
   their evidence/order and continue natural observation; do not falsely report
   a target-specific reservation. Alert before the deadline if repeated failures
   or missed cycles make it unsafe. No forced catch-up without new approval.
6. Market news and stock comments continue normally; no false portfolio expiry
   for stock articles. Report only observed errors, distinguishing existing
   navigation failures from a candidate regression.

For receipt inspection use the actual profile `job_runs` store read-only,
`job_name='sa_alpha_picks_refresh'`, `started_at` after the reload fence, ordered
by ID. Parse its JSON `result` with the existing schema-v2 structure rather than
string matching or printing entire payloads. Preserve small private receipts
with reasons/counts and run IDs. Never invoke a refresh to produce evidence.

## 5. Failures, Rollback And Handoff

- Before fast-forward: remain stopped on any backup/integrity/preview mismatch;
  report the exact failing check. Resuming the old version requires the user's
  decision. No automatic fixing of rows, permissions or settings.
- Build/reload failure after fast-forward: keep collection disabled, report
  code/build/loaded hashes; do not run mixed native/extension versions.
- Rollback needs separate user approval. Prepare and review a revert candidate
  for the three runtime commits in reverse order (`584892bf`, `ac5d1495`,
  `291e2c2b`) in isolation; resolve conflicts there, not in production. Require
  its `src`/`extensions` diff against BASE to be empty and rerun affected tests.
  Deploy that reviewed rollback as a fast-forward, rebuild/reload the extension
  and restart App in the same stopped window. Do not reset master or use
  destructive checkout. No schema downgrade is required.
- Retain new articles/comments and backups. Do not restore an entire DB, undo
  natural writes or delete scan evidence. The old code again excludes unlinked
  portfolio comments; report that loss of ongoing capture and the deadline risk.
- Final receipt: target hash; switch/reload UTC fences; backup paths/hashes and
  integrity; source/build/loaded hashes; frozen/after-restart schema and counts;
  unchanged settings; five-ID decisions; actual reservation order; per-article
  usable/pending/excluded evidence; no new portfolio history work; remaining
  natural acceptance items. Hand to Opus for read-only review.

Existing cold archives, maintenance evidence, one-time tools and git-crypt
noise stay untouched. LLM design revision is a separate review and may begin
implementation only from master **after** this release is approved and merged.
