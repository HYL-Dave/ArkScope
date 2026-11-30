# SA Comment Time 1b Maintenance Runbook

**Preparation only. None of these production commands has been executed.**
Opus approved `5d2866db`; the final page-budget increment and this runbook
accompany that approval. Freeze the reviewed descendant commit before using
this document. Production is expected to remain `80844773`, schema v10.
If either baseline differs, stop and review the intervening change.

Scope: v11, approved 283-article comment archival, retained event-time
conversion, 60-day acquisition limit, frontend/backend/Firefox cutover.
Keep articles, bodies, news, research history, logins, routes and existing
schedule/budget/window settings. No Gateway operation, provider call, forced
capture, signal extraction, push, native-JSON rollout or old-news correction.

Expected downtime: **10-20 minutes** with operator present and dependencies
already available. Reserve 30 minutes. Waiting for active work to finish is
outside downtime; backup/hash checks, human confirmations and builds dominate.
The earlier approximately 15-second apply is not the entire maintenance window.
Natural-schedule and cross-date acceptance takes longer and is not downtime.

## Gates And Recovery

Every assertion, command failure or unexpected count is a stop, not permission
to bypass the check. Record the last completed step and the error privately.

| Step | Expected result | Failure / recovery |
| --- | --- | --- |
| 0-1 Freeze and drain | Reviewed clean commit, no running/queued work, outbox empty; App and extension stopped | Wait without changing intervals; before migration, abort and reopen the unchanged version if necessary. Never kill an active collector or Gateway. |
| 2 Fresh preview | Exact 283 IDs; fresh deletion/conversion/dependency counts and canonical manifest hash | Do not reuse old counts or broaden the cohort. Resolve drift and obtain fresh approval. |
| 3 Cold backup | All files open; integrity/FK checks pass; backup reproduces manifest | No migration/apply. Keep partial artifacts separate; retry into a new directory. |
| 4 Owner migration | v11; old table values unchanged; same manifest | Owner migration is transactional. Inspect actual version after an error; do not set user_version or alter tables manually. Once v11 committed, keep old runtime stopped. |
| 5 Owner apply | Exact approved removals/conversions; identity/relation hashes unchanged | Failure rolls back apply, but v11 remains. A lost terminal does not prove failure: inspect the state/receipt; identical approved replay is a no-op. No automatic restore. |
| 6 Verify | Expected after-state, zero archived comments, all other tables/settings unchanged | Keep runtime stopped; diagnose on a new copy. Do not merge/restart to conceal a failed invariant. |
| 7 Merge/build | Fast-forward to frozen commit; both builds pass | No force/reset/install. If data already applied, keep stopped and repair forward; rollback needs separate user approval and compatibility review. |
| 8 Restart/reload | New App/backend and loaded extension hashes; effective limit 60; health 200 | Keep extension disabled while investigating. A stale build/process is not acceptance. |
| 9 Natural acceptance | Time evidence, receipts, release and daily occupancy meet gates | Missing samples remain pending. On bad time evidence, stop trusting time-window results and propose an extraction fix; no automatic data rewrite. |

**On-site confirmations, recorded separately:**

1. Fresh preview numbers **and canonical manifest SHA-256**, including retained
   conversion estimates (the March subset is not native-time proof).
2. Irreversible live deletion of that exact cohort and conversion of its
   retained complement, after cold-backup verification.
3. Activation of the **60-day default**, before merge/restart. No stored setting
   needs to change for this default to become active. Do not enable it silently.

If any confirmation is missing, do not start migration. Reconfirm number 3
before the cutover. This document is not any of those confirmations.

## 0. Freeze The Candidate

Operator shell, only during the subsequently approved window:

```bash
set -euo pipefail
export ROOT="${ARKSCOPE_REPO_ROOT:?set ARKSCOPE_REPO_ROOT}"
export CANDIDATE="${ARKSCOPE_WORKTREE:?set ARKSCOPE_WORKTREE}"
export PY="$HOME"/.virtualenvs/llm_app/bin/python
export TARGET=$(git -C "$CANDIDATE" rev-parse HEAD)
export WINDOW="${ARKSCOPE_MAINTENANCE_ROOT:?set ARKSCOPE_MAINTENANCE_ROOT}"/sa-comment-time-1b-cutover-$(date -u +%Y%m%dT%H%M%SZ)
git -C "$ROOT" status --short --branch
git -C "$CANDIDATE" status --short --branch
git -C "$ROOT" merge-base --is-ancestor 80844773 "$TARGET"
git -C "$ROOT" log --oneline 80844773.."$TARGET"
```

Both trees must be clean; compare `TARGET` with Opus's reviewed full hash.
No commit is selected merely because it is branch HEAD. Verify installed
dependencies without installing/upgrading them. The approved regression must
be complete before the window; do not run a full suite during downtime.

The following **Python blocks share one operator session**, to avoid implicit
re-discovery of the manifest or an accidentally different backup. The shell
blocks in step 7 run in a second terminal. Do not paste the whole document as
one script. Each Python block uses one `exec` so an assertion stops that entire
step instead of continuing through separately pasted REPL statements. On
session loss, stop and reconstruct only from the saved receipts;
do not regenerate approval values from the changed database.

```bash
set -euo pipefail
umask 077
install -d -m 700 "$WINDOW"
cd "$CANDIDATE"
"$PY" -B -i
```

Initialize the session with existing private read-only deployment helpers.
These helper files must exist before scheduling the window; do not invoke
their old `backup`/`verify` actions, which target earlier schema versions.

```python
exec(r'''
import csv, json, os, shutil, sqlite3, subprocess, sys, time
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(os.environ['ROOT']).resolve()
CANDIDATE = Path(os.environ['CANDIDATE']).resolve()
WINDOW = Path(os.environ['WINDOW']).resolve()
TARGET = os.environ['TARGET']
HELPERS = (Path(os.environ['ARKSCOPE_MAINTENANCE_ROOT']) / 'ibkr-sa-publication-rollout-20261012')
assert (HELPERS / 'cutover.py').is_file()
sys.path.insert(0, str(HELPERS))
import cutover as probe
probe.ROOT, probe.OUT = ROOT, WINDOW
sys.path.insert(0, str(CANDIDATE))
from src import sa_capture_store as owner
from src.sa import comment_retention as retention
from src.sa.article_acquisition_settings import ARTICLE_SETTINGS_KEY, parse_article_settings
from src.sqlite_backup import backup_connection
assert Path(owner.__file__).resolve() == CANDIDATE / 'src/sa_capture_store.py'

def git_at(path, *args):
    return subprocess.check_output(['git', '-C', str(path), *args], text=True).strip()

def frozen_code():
    assert git_at(CANDIDATE, 'rev-parse', 'HEAD') == TARGET
    assert not git_at(CANDIDATE, 'status', '--porcelain')
    assert not git_at(ROOT, 'status', '--porcelain')

def stopped():
    frozen_code()
    state = probe.status()
    probe.require_stopped(state)
    assert not state['collector']['paused_reason']

def approve(label, expected):
    print(label, '\nRequired confirmation:', expected)
    value = input('Enter only after the user explicitly approves: ')
    assert value == expected, 'approval_not_given'
    return {'at': probe.now(), 'confirmation': value}

def article_index_fingerprint(path):
    with closing(sqlite3.connect(':memory:', uri=True)) as conn:
        conn.execute('ATTACH DATABASE ? AS captured', (path.resolve().as_uri() + '?mode=ro',))
        conn.execute('CREATE VIRTUAL TABLE temp.article_terms USING fts5vocab(captured, sa_articles_fts, instance)')
        conn.execute('PRAGMA query_only=ON')
        return probe.digest_table(conn, 'article_terms', ['term', 'doc', 'col', 'offset'])

frozen_code()
assert git_at(ROOT, 'rev-parse', 'HEAD') == git_at(ROOT, 'rev-parse', '80844773')
assert git_at(ROOT, 'branch', '--show-current') == 'master'
''')
```

## 1. Drain, Export Extension State, Stop

```python
exec(r'''
live = probe.status()
assert not live['gateway_locked']
assert not live['collector']['active']
assert not live['collector']['recovery_required']
assert not live['collector']['paused_reason']
assert live['collector']['unfinished_tasks'] == 0
assert live['schedule']['http_status'] == 200
assert not any(row.get('running') for row in live['schedule']['data'].values())
before_settings = probe.api('/sa/article-acquisition-settings')
assert before_settings['http_status'] == 200
probe.save('settings-before.json', before_settings)
probe.save('schedule-before.json', live['schedule'])
''')
```

This probes the existing lock, not IB Gateway itself. Check jobs in App too;
do not stop while news, prices, SA or another App-owned task is active.
In Firefox `about:debugging#/runtime/this-firefox`, choose **SA Alpha Picks
Exporter -> Inspect -> Console** (not the article's Console). Read-only:

```javascript
(async () => {
  const s = await browser.storage.local.get([
    'saAcquisitionPending', 'arkscope.sa.telemetryOutbox.v1',
    'arkscope.sa.telemetryOutboxState.v1'
  ]);
  console.log(JSON.stringify({
    queue: saAcquisitionQueue.status(),
    active: Boolean(saAcquisition.running || saSyncJobInFlight),
    pending_task: Boolean(s.saAcquisitionPending),
    pending_count: (s['arkscope.sa.telemetryOutbox.v1'] || []).length,
    evicted_count: (s['arkscope.sa.telemetryOutboxState.v1'] || {}).evicted_count || 0
  }, null, 2));
})();
```

Require no active/pending task, both queue lanes zero and pending_count zero.
Keep the cumulative eviction count as a baseline, not a new loss. If outbox is
nonempty, open the existing popup to allow ordinary resend, then check again;
never clear storage/queue. If `browser` or the background globals are absent,
select the extension background context; do not treat an exception as empty.

Export its local state privately before disabling (no storage write/request):

```javascript
(async () => {
  const data = await browser.storage.local.get(null);
  const url = URL.createObjectURL(new Blob([JSON.stringify(data)], {type:'application/json'}));
  const a = document.createElement('a');
  a.href = url;
  a.download = 'sa-extension-before-1b-' + Date.now() + '.json';
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 60000);
})();
```

Move that exact downloaded file into `WINDOW`, mode 0600, and hash it in the
second shell (enter its complete download path, not a glob):

```bash
set -euo pipefail
read -r -p 'Exact extension export path: ' EXTENSION_EXPORT
test -f "$EXTENSION_EXPORT"
test ! -e "$WINDOW/extension-state.json"
chmod 600 "$EXTENSION_EXPORT"
mv -n -- "$EXTENSION_EXPORT" "$WINDOW/extension-state.json"
sha256sum "$WINDOW/extension-state.json"
```

It may contain private capture data: do not paste its contents into chat or
commit it. A failed export blocks cutover until a private backup exists.
Recheck the queue after the export.

Ask the user to **disable the extension, close collector-owned SA tabs, then
close App**. Do not close unrelated tabs or Gateway. If new work began, wait
for completion first. After the user's acknowledgement:

```python
exec(r'''
stopped()
''')
```

Expected: no old desktop/backend/native-host/project-worker process, no lock,
collector active/recovery/unfinished all empty, local backend no longer answers.
Inspect any remaining App child process by PID/parent; do not kill unrelated
Python/Chromium/Gateway processes. Repeat `stopped()` before every write below.

## 2. Regenerate Both Previews, No Live Writes

Use the exact reviewed cohort; do not rerun the date predicate to enlarge it.
The manifest is built by the candidate's maintenance owner against v10.

```python
exec(r'''
stopped()
cohort = (Path(os.environ['ARKSCOPE_MAINTENANCE_ROOT']) / 'sa-comment-retention-preview-20261013/snapshot-20261013T001334Z/removal-articles.csv')
with cohort.open(newline='') as handle:
    ids = sorted(row['article_id'] for row in csv.DictReader(handle))
assert len(ids) == len(set(ids)) == 283
SA = ROOT / 'data/sa_capture.db'
ARCHIVE_ID = WINDOW.name
with closing(probe.readonly(SA)) as conn:
    assert conn.execute('PRAGMA user_version').fetchone()[0] == 10
    plan = retention.build_plan(conn, archive_article_ids=ids, archive_id=ARCHIVE_ID)
    old_dates = {row[0]: row[1:] for row in conn.execute(
        'SELECT id,article_id,comment_date,fetched_at FROM sa_article_comments')}
    newly_inserted = conn.execute(
        'SELECT count(*) FROM sa_article_comments WHERE article_id IN (' +
        ','.join('?' for _ in ids) + ') AND fetched_at >= ?',
        (*ids, '2026-04-01T00:00:00+00:00')).fetchone()[0]
manifest_sha = retention.digest(plan)
probe.save('manifest.json', plan)
probe.save('removal-preview.json', plan['articles'])
probe.save('conversion-preview.json', [row | {
    'article_id': old_dates[row['id']][0], 'before_comment_date': old_dates[row['id']][1],
    'first_fetched_at': old_dates[row['id']][2]
} for row in plan['conversions']])
summary = {
    'manifest_sha256': manifest_sha, 'cohort_file_sha256': probe.file_hash(cohort),
    'archive_articles': len(ids), 'removed': plan['removed'],
    'before_comments': plan['before']['tables']['sa_article_comments']['count'],
    'after_comments': plan['expected_after']['tables']['sa_article_comments']['count'],
    'conversions': len(plan['conversions']), 'cohort_new_rows_since_april': newly_inserted,
    'conversion_sources': dict(Counter(row['proposed']['comment_event_source'] for row in plan['conversions']))
}
probe.save('preview-summary.json', summary)
print(json.dumps(summary, indent=2))
''')
```

Reference only: Opus's last copy had 50,621 -> 21,368, removal 29,253;
fresh values may differ. Report actual conversions, unknown/fold counts,
dependent signals/mentions and retained identity/reference hashes. If the
archival cohort gained new rows, stop for scope review before deletion.
`manifest_sha` is the canonical `retention.digest`, **not** the pretty JSON
file's SHA-256. The cold-backup SHA below is a third, different hash.

```python
exec(r'''
assert newly_inserted == 0, 'archive_cohort_changed_requires_review'
approvals = {}
approvals['preview'] = approve('Preview numbers and hash',
    f'PREVIEW {manifest_sha} REMOVE {plan["removed"]["comments"]} CONVERT {len(plan["conversions"])}')
''')
```

## 3. Cold Backup And Verify

WAL-safe backup API, never a bare copy of a live `.db`, never checkpoint or
VACUUM the source. All three stores and their rows remain private.

```python
exec(r'''
stopped()
backup_dir = WINDOW / 'cold'
backup_dir.mkdir(mode=0o700)
baseline = {'at': probe.now(), 'target': TARGET, 'databases': {}}
extension_backup = WINDOW / 'extension-state.json'
assert extension_backup.is_file()
assert isinstance(json.loads(extension_backup.read_text()), dict)
baseline['extension_backup_sha256'] = probe.file_hash(extension_backup)
for name in ('sa_capture.db', 'profile_state.db', 'sa_company_refresh.db'):
    target = backup_dir / name
    with closing(probe.readonly(ROOT / 'data' / name)) as source:
        backup_connection(source, target)
    with closing(probe.readonly(target)) as conn:
        assert conn.execute('PRAGMA integrity_check').fetchall() == [('ok',)]
        assert not conn.execute('PRAGMA foreign_key_check').fetchall()
        baseline['databases'][name] = probe.describe(conn)
    baseline['databases'][name]['backup_sha256'] = probe.file_hash(target)
cold = backup_dir / 'sa_capture.db'
verified = retention.verify_cold_backup(cold, plan)
assert verified['sha256'] == baseline['databases']['sa_capture.db']['backup_sha256']
baseline['article_index'] = article_index_fingerprint(cold)
probe.save('baseline.json', baseline)
probe.save('cold-verification.json', verified)
print(json.dumps(verified, indent=2))
''')
```

Expected: all integrity checks `ok`, zero FK errors; standalone backup has no
nonempty WAL/journal, contains every removed row/dependency and reproduces the
exact approved manifest. Keep this cold archive beyond normal backup rotation;
no selective restore tooling is being added. Historical citations to removed
comments may no longer resolve in the live store. Future reacquisition is a
separate native-JSON task, including the 22 articles linked to current holdings.

Check the actual stored age setting without changing it:

```python
exec(r'''
with closing(probe.readonly(ROOT / 'data/profile_state.db')) as conn:
    row = conn.execute('SELECT value FROM profile_settings WHERE key=?', (ARTICLE_SETTINGS_KEY,)).fetchone()
raw_setting = row[0] if row else None
effective = parse_article_settings(raw_setting).model_dump()
assert effective['comment_max_article_age_days'] == 60, 'stored_age_override_requires_review'
old_values = before_settings['data']['values']
assert all(effective[key] == value for key, value in old_values.items())
approvals['deletion_and_conversion'] = approve('Verified cold backup; delete and convert',
    f'APPLY {manifest_sha} BACKUP {verified["sha256"]}')
approvals['age_limit'] = approve('Activate 60-day default; other settings unchanged', 'ENABLE COMMENT AGE LIMIT 60')
probe.save('approvals.json', approvals)
''')
```

Do not replace an existing override or PUT the whole settings form. A conflict
requires an explicit revised decision and preview; no direct settings SQL.

## 4. Migrate Through The Store Owner

First live database write, using **only** the reviewed candidate owner, while
formal master and all runtime writers are stopped. Migration adds columns and
index; it does not perform deletion/conversion. Do not start new-only readers
between this step and the successful apply.

```python
exec(r'''
stopped()
assert all(key in approvals for key in ('preview', 'deletion_and_conversion', 'age_limit'))
with closing(owner.connect(str(SA))) as conn:
    assert conn.execute('PRAGMA user_version').fetchone()[0] == 11
with closing(probe.readonly(SA)) as conn:
    assert retention.digest(retention.build_plan(conn, archive_article_ids=ids, archive_id=ARCHIVE_ID)) == manifest_sha
    previous = baseline['databases']['sa_capture.db']['tables']
    for table, old in previous.items():
        where = ' WHERE version <= 10' if table == 'schema_migrations' else ''
        assert probe.digest_table(conn, table, old['columns'], where) == {k: old[k] for k in ('rows', 'sha256')}, table
probe.save('migration.json', {'at': probe.now(), 'schema': 11, 'manifest_sha256': manifest_sha, 'old_values_unchanged': True})
''')
```

Expected: v11, exact pre-migration row/value hashes. If migration commits but a
subsequent assertion fails, keep App/extension stopped and investigate; do not
pretend the whole step rolled back. No manual reverse DDL. The verification
reopens a read-only tuple connection: the generic hash helper does not accept
the owner's `sqlite3.Row` factory.

## 5. Apply The Approved Manifest

```python
exec(r'''
stopped()
assert retention.digest(plan) == manifest_sha
assert json.loads((WINDOW / 'manifest.json').read_text()) == plan
start = time.monotonic()
with closing(owner.connect(str(SA))) as conn:
    result = owner.apply_comment_time_retention(
        conn, plan, approved_manifest_sha256=manifest_sha,
        cold_backup=cold, cold_backup_sha256=verified['sha256'])
elapsed = time.monotonic() - start
probe.save('apply.json', {'at': probe.now(), 'seconds': elapsed, **result})
print(json.dumps(result, indent=2))
''')
```

Expected first apply: `applied: true`, counts equal the fresh preview. The
single transaction checks current state, exact backup, full event shapes,
retained identity/references, post-state and integrity before commit. A stale
manifest, changed backup or wrong hash must reject, never be overridden.
If a process disconnects, inspect state first. Reuse the same approved plan
and backup for an uncertain identical replay; `applied: false`, zero new
changes is the expected already-applied result, not a new approval.

## 6. Verify Before Merge

```python
exec(r'''
stopped()
with closing(probe.readonly(SA)) as conn:
    assert conn.execute('PRAGMA user_version').fetchone()[0] == 11
    actual = retention._summary(retention._snapshot(conn), set(ids))
    assert actual == plan['expected_after']
    for key in ('retained_identity_sha256', 'retained_reference_sha256', 'article_preservation_sha256'):
        assert actual[key] == plan['before'][key], key
    retention.assert_event_cutover_ready(conn)
    assert conn.execute('SELECT count(*) FROM sa_articles WHERE comment_archive_id=?', (ARCHIVE_ID,)).fetchone()[0] == 283
    assert conn.execute('SELECT count(*) FROM sa_article_comments c JOIN sa_articles a USING(article_id) WHERE a.comment_archive_id=?', (ARCHIVE_ID,)).fetchone()[0] == 0
    assert conn.execute('PRAGMA integrity_check').fetchall() == [('ok',)]
    assert not conn.execute('PRAGMA foreign_key_check').fetchall()
    changed = {'sa_articles', 'sa_article_comments', 'sa_comment_signals',
               'sa_signal_ticker_mentions', 'sa_signal_candidate_mentions', 'schema_migrations',
               'sa_articles_fts_data', 'sa_articles_fts_idx',
               'sa_articles_fts_docsize', 'sa_articles_fts_config'}
    for table, old in baseline['databases']['sa_capture.db']['tables'].items():
        if table not in changed:
            assert probe.digest_table(conn, table, old['columns']) == {k: old[k] for k in ('rows', 'sha256')}, table
for name in ('profile_state.db', 'sa_company_refresh.db'):
    with closing(probe.readonly(ROOT / 'data' / name)) as conn:
        old = baseline['databases'][name]
        assert probe.describe(conn) == {k: old[k] for k in ('user_version', 'tables')}, name
assert retention.verify_cold_backup(cold, plan)['sha256'] == verified['sha256']
assert article_index_fingerprint(SA) == baseline['article_index']
probe.save('verified-before-merge.json', {'at': probe.now(), 'after': actual,
    'other_logical_tables_unchanged': True, 'article_index_terms_unchanged': True})
''')
```

The private read helpers above do not restore or mutate data. Expected:
exact retained IDs/relations, articles/bodies and all news unchanged; zero
unconverted rows, deliberate unknowns kept with reason; all settings/login/
route/schedule tables unchanged. Do not interpret known DST nulls as failures.
Updating the archive marker fires the existing article FTS update trigger.
Its four shadow tables may change physical layout; verify actual indexed
term/document/column/position tuples via a temporary in-memory `fts5vocab`
instead. The attached production database is read-only. No FTS rebuild,
integrity-command write or manual repair is executed; article/body logical
hashes and the index fingerprint must both remain identical.

## 7. Fast-Forward And Build

Reconfirm the user's 60-day activation approval and keep SA disabled/App closed.
In the second shell with the same exported variables:

```bash
set -euo pipefail
git -C "$ROOT" merge --ff-only "$TARGET"
git -C "$ROOT" rev-parse HEAD
npm --prefix "$ROOT/apps/arkscope-web" run build
"$PY" "$ROOT/extensions/sa_alpha_picks/build_firefox.py" \
  --source "$ROOT/extensions/sa_alpha_picks" \
  --output "$ROOT/extensions/sa_alpha_picks/build/firefox"
sha256sum "$ROOT/extensions/sa_alpha_picks/comment_time.js" \
  "$ROOT/extensions/sa_alpha_picks/build/firefox/comment_time.js" \
  "$ROOT/extensions/sa_alpha_picks/scrape_comments.js" \
  "$ROOT/extensions/sa_alpha_picks/build/firefox/scrape_comments.js"
git -C "$ROOT" status --short --branch
```

HEAD must equal frozen `TARGET`; typecheck/Vite and extension build exit 0.
Both source/generated asset pairs must have matching hashes; keep them in the
private receipt. `background.js` is transformed by the builder, so compare its
**loaded** hash with generated output, not with source. Do not run the installer
(it would rewrite native-host configuration). Do not install dependencies or
touch Gateway. Build errors after successful apply require forward repair
while stopped, not automatic DB restoration or an old-code restart.

## 8. App Restart, Extension Reload, Immediate Checks

Record the UTC reload boundary in the operator session before the user acts:

```python
exec(r'''
assert git_at(ROOT, 'rev-parse', 'HEAD') == TARGET
stopped()
reload_fence = probe.now()
probe.save('reload-fence.json', {'at': reload_fence, 'target': TARGET})
''')
```

Ask the user: **open ArkScope App first** (this starts the new backend and serves
the rebuilt frontend); Firefox `about:addons` -> enable SA Alpha Picks Exporter;
`about:debugging#/runtime/this-firefox` -> that extension -> **Reload**. If it
must be loaded again, select
`extensions/sa_alpha_picks/build/firefox/manifest.json`, never the Chrome source
manifest. Open its popup once; do not press Sync or Repair Next. Record actual
acknowledgement UTC too; both fences are observations, not a fabricated precise
browser reload timestamp. The 60-day policy is already authorized at this point.

```python
exec(r'''
reload_ack = probe.now()
probe.save('reload-ack.json', {'at': reload_ack})
checks = {path: probe.api(path) for path in (
    '/healthz', '/sa/acquisition-status', '/sa/comment-repair-status',
    '/sa/extension-health', '/sa/article-acquisition-settings')}
assert all(value['http_status'] == 200 for value in checks.values())
assert checks['/sa/article-acquisition-settings']['data']['values'] == effective
probe.save('postcheck.json', checks)
runtime = probe.status()
assert not runtime['collector']['recovery_required']
assert runtime['schedule']['http_status'] == 200
for name, old in live['schedule']['data'].items():
    assert all(runtime['schedule']['data'][name][key] == old[key] for key in ('enabled', 'interval_minutes', 'job_name'))
with closing(probe.readonly(ROOT / 'data/profile_state.db')) as conn:
    for table in ('profile_settings', 'data_provider_config', 'fixed_task_runtime_config',
                  'model_route', 'llm_credentials', 'oauth_refresh_status',
                  'portfolio_capture_settings', 'research_runtime_config'):
        old = baseline['databases']['profile_state.db']['tables'][table]
        assert probe.digest_table(conn, table, old['columns']) == {k: old[k] for k in ('rows', 'sha256')}, table
''')
```

Any expected, separately approved post-restart owner write must be explained,
not removed from the comparison silently. New routine tasks may start now;
observe their normal completion/release, do not interrupt them to obtain idle.

Firefox extension Inspect Console, loaded-code and outbox check:

```javascript
(async () => {
  const hashes = {};
  for (const name of ['comment_time.js', 'scrape_comments.js', 'background.js']) {
    const bytes = await (await fetch(browser.runtime.getURL(name))).arrayBuffer();
    hashes[name] = [...new Uint8Array(await crypto.subtle.digest('SHA-256', bytes))]
      .map(b => b.toString(16).padStart(2, '0')).join('');
  }
  const keys = ['arkscope.sa.telemetryOutbox.v1', 'arkscope.sa.telemetryOutboxState.v1', 'arkscope.sa.lastRun.v1'];
  const s = await browser.storage.local.get(keys);
  const r = s[keys[2]] || {};
  console.log(JSON.stringify({hashes, pending_count:(s[keys[0]] || []).length,
    evicted_count:(s[keys[1]] || {}).evicted_count || 0,
    last_run:{operation:r.operation, audit_state:r.audit_state,
      audit_reason_code:r.audit_reason_code || null, run_id:r.run_id}}, null, 2));
})();
```

All hashes must match generated assets (also run `sha256sum` on generated
`background.js`). Outbox drains to zero, evictions do not increase; persisted
receipt must be from **after reload**, not just the previous successful run.
Settings shows 60 days; interval, single-article budget, time window and other
values remain exactly the saved baseline. Archived/aged articles remain
readable with separate `acquisition_exclusion`, never false completeness.

## 9. Natural Time And Reliability Acceptance

Only read stored observations; do not run repair/sync or open more SA pages.
This query includes post-acknowledgement evidence **or** first insertions, so a
new row with no observation time is not silently dropped. It saves timestamps/
IDs only, not authors or text. Run after the first natural scan, then at useful
natural checkpoints. Hold the private snapshots for relative-to-absolute pairs.

```python
exec(r'''
fence = datetime.fromisoformat(reload_ack)
def instant(raw):
    try:
        value = datetime.fromisoformat(raw.replace('Z', '+00:00')) if raw else None
        return value if value and value.tzinfo is not None else None
    except (TypeError, ValueError, AttributeError):
        return None

with closing(probe.readonly(SA)) as conn:
    conn.row_factory = sqlite3.Row
    evidence = [dict(row) for row in conn.execute(
        'SELECT id,article_id,comment_id,comment_date,fetched_at,comment_event_at,comment_event_source,'
        'comment_event_raw,comment_event_observed_at,comment_event_browser_timezone '
        'FROM sa_article_comments WHERE julianday(comment_event_observed_at) > julianday(?) '
        'OR julianday(fetched_at) >= julianday(?) ORDER BY id', (fence.isoformat(), fence.isoformat()))]
assert len(evidence) <= 25000, 'unexpected_evidence_volume_review_before_export'
rows = [row for row in evidence if instant(row['comment_event_observed_at']) is not None
        and instant(row['comment_event_observed_at']) > fence]
fresh = [row for row in evidence if instant(row['fetched_at']) is not None
         and instant(row['fetched_at']) >= fence]
fresh_without_observation = sum(instant(row['comment_event_observed_at']) is None for row in fresh)
fresh_sources = Counter(row['comment_event_source'] for row in fresh)
sources = Counter(row['comment_event_source'] for row in rows)
periods = Counter('taipei_am' if instant(row['comment_event_observed_at']).astimezone(
    ZoneInfo('Asia/Taipei')).hour < 12 else 'taipei_pm' for row in rows)
missing_shape = sum(bool(row['comment_date']) and row['comment_event_source'] in
                    {'unknown_missing', 'unknown_shape'} for row in rows)
minute_mismatch = 0
compared = 0
exceptions = Counter()
for row in rows:
    observed = instant(row['comment_event_observed_at'])
    part = 'taipei_am' if observed.astimezone(ZoneInfo('Asia/Taipei')).hour < 12 else 'taipei_pm'
    source = row['comment_event_source']
    if source in {'unknown_future', 'unknown_conflict', 'unknown_dst_gap', 'unknown_dst_fold'}:
        exceptions[part + ':' + source] += 1
    if row['comment_date'] and row['comment_event_at']:
        old = instant(row['comment_date']).replace(tzinfo=None, second=0, microsecond=0)
        new = instant(row['comment_event_at']).astimezone(ZoneInfo('America/New_York')).replace(tzinfo=None, second=0, microsecond=0)
        compared += 1
        minute_mismatch += old != new
report = {'observed_rows': len(rows), 'sources': dict(sources),
          'first_fetched_rows': len(fresh), 'first_fetched_sources': dict(fresh_sources),
          'first_fetched_without_valid_observation': fresh_without_observation,
          'first_fetched_with_missing_or_shape': sum(bool(row['comment_date']) and
              row['comment_event_source'] in {'unknown_missing', 'unknown_shape'} for row in fresh),
          'observation_periods': {part: periods[part] for part in ('taipei_am', 'taipei_pm')},
          'identity_with_missing_or_shape': missing_shape, 'minute_compared': compared,
          'minute_mismatch': minute_mismatch, 'null_events': sum(not row['comment_event_at'] for row in rows),
          'exceptions': {part + ':' + reason: exceptions[part + ':' + reason]
              for part in ('taipei_am', 'taipei_pm')
              for reason in ('unknown_future', 'unknown_conflict', 'unknown_dst_gap', 'unknown_dst_fold')}}
probe.save('time-evidence-' + probe.stamp() + '.json', evidence)
probe.save('time-check-' + probe.stamp() + '.json', report)
print(json.dumps(report, indent=2))
''')
```

Require nonzero denominators; both cohorts' missing/shape, missing observation,
minute mismatch, future/conflict must be zero before trusting time-window readers. Report source distribution,
nulls and AM/PM denominators. DST gap/fold unknowns are intentional, not guessed.
Offset-labelled identities require source-aware investigation of any difference;
do not silently exclude them to make the mismatch count zero.
`fetched_at` is first insertion, not last observation. Existing-row captures
with missing evidence may preserve an old event/source/observation and appear
in neither cohort. These queries cannot prove extraction coverage for those
re-observations. Compare natural scan saved/observed counts and available
row-level evidence; if they cannot be reconciled, report re-observation coverage
as pending, not zero missing. Do not fill absent timestamps or force another
capture to make an acceptance claim.

Remaining acceptance, recorded as separate gates:

- **30 unique relative -> absolute pairs**, including Taipei morning, same
  displayed minute. Compare successive private evidence files by stable row ID;
  latest columns alone lose the earlier label. No such samples means pending.
- Retained legacy conversions reobserved as absolute agree at the minute.
  Baseline is `plan['conversions'][*]['proposed']['comment_event_at']`; report
  compared/mismatched and March-import subset separately. Do not claim the
  5,149 March estimates independently proven without these witnesses.
- First natural Alpha Picks/market-news/repair receipts arrive, collectors
  release after each; zero protocol_invalid, invalid_extension_event and
  collector_recovery_required. Aged repair now legitimately skips; do not
  force an aged task to collect the outstanding three-stage timing samples.
- On one complete Taipei day, sum completed repair receipt
  `acquisition_duration_ms`, attributed to start day as before; list midnight
  crossings/unfinished/missing metrics separately. Compare with matched
  baseline and report total routine collector time too. It must decrease;
  age exclusion is an explicit coverage tradeoff, not a completeness claim.
- Continue 1a midnight/DST observation independently. Old news, 492-row preview,
  269-body campaign, signals and native-JSON work stay paused/unimplemented.

Read-only receipt inspection in the operator session:

```python
exec(r'''
with closing(probe.readonly(ROOT / 'data/sa_company_refresh.db')) as conn:
    conn.row_factory = sqlite3.Row
    receipts = [dict(row) for row in conn.execute(
        "SELECT task_id,json_extract(payload,'$.operation') AS operation,"
        "json_extract(payload,'$.started_at') AS started_at,finished_at,receipt "
        "FROM acquisition_tasks WHERE julianday(json_extract(payload,'$.started_at')) "
        ">= julianday(?) ORDER BY json_extract(payload,'$.started_at')", (reload_ack,))]
print('Post-reload tasks:', len(receipts))
print('Finished with receipt:', sum(bool(row['finished_at'] and row['receipt']) for row in receipts))
''')
```

Inspect the bounded structured receipts privately; do not dump raw payloads
into chat. Zero rows is pending. Cross-check the job history and collector
state; receipts alone cannot prove release or absence of recovery. Task
`finished_at` is Unix seconds, not an ISO timestamp; use
`datetime.fromtimestamp(value, timezone.utc)` for cross-midnight accounting.

## Final Receipt And Rollback Boundary

Report target/cutover/reload times, private backup paths/file hashes, canonical
manifest hash, before/after/dependency counts, retained hashes, migration/apply
duration, settings diff, loaded hashes and each acceptance gate separately.
Keep the last pre-rollout backup until acceptance; keep this deletion archive
longer. No automatic backup cleanup during this window.

Rollback is never automatic. Before considering old code, inspect v11 support,
the archive marker (old writers would refill removed rows), the newly effective
age policy/settings shape, event evidence and unsent outbox payloads. Report
all post-cutover writes. Do not restore an entire DB, clear outbox, delete new
rows or remove schema/settings fields to force compatibility. A forward fix
with the candidate owner is normally safer; the user decides recovery.

After acceptance only, submit the separately reviewed cleanup deleting one-time
maintenance code/tests, old policy fixtures/compatibility and obsolete 1b plan/
evidence documents. Preserve the ongoing reader guard and the compact final
receipt. Signal automation requires its own user decision; it is not part of
this deployment.
