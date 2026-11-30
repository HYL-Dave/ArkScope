"""User-operated SA copy acceptance. Every writable path belongs to one session."""

import argparse
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
from uuid import uuid4

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
SESSIONS = Path.home() / "arkscope-reviews/sa-acceptance-sessions"
DATABASES = {
    "ARKSCOPE_PROFILE_DB": "profile_state.db",
    "ARKSCOPE_SA_DB": "sa_capture.db",
    "ARKSCOPE_MARKET_DB": "market_data.db",
    "ARKSCOPE_CONSENSUS_DB": "cache/analyst_consensus.db",
    "ARKSCOPE_MACRO_CALENDAR_DB": "macro_calendar.db",
}
COLLECTOR = "sa_company_refresh.db"


def no_links(path):
    path = Path(path).absolute()
    for part in (path, *path.parents):
        if part.is_symlink():
            raise ValueError("acceptance_path_linked")
    return path


def regular(path):
    info = no_links(path).stat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("acceptance_path_not_regular")
    return path


def inside(session, path):
    base, path = no_links(session), no_links(path)
    if not path.is_relative_to(base):
        raise ValueError("acceptance_path_outside_session")
    return path


def session_info(session):
    session = no_links(session)
    info = session.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077 or not stat.S_ISDIR(info.st_mode):
        raise ValueError("acceptance_session_not_private")
    if not (session / "session.json").exists():
        raise ValueError("acceptance_session_marker_missing")
    marker = regular(session / "session.json")
    value = json.loads(marker.read_text())
    if (value.get("kind") != "sa_acceptance_v1" or value.get("session") != str(session)
            or value.get("project") != str(ROOT)):
        raise ValueError("acceptance_session_invalid")
    return value


def write_json(path, value):
    no_links(path)
    with path.open("x", encoding="utf-8") as output:
        os.chmod(path, 0o600)
        json.dump(value, output, ensure_ascii=True, indent=2)
        output.write("\n")


@contextmanager
def session_lock(session, *, shared=False):
    session_info(session)
    path = inside(session, session / "running.lock")
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as lock:
        if os.fstat(lock.fileno()).st_nlink != 1:
            raise ValueError("acceptance_lock_invalid")
        fcntl.flock(lock, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
        yield


def prepare_worktree():
    dependencies = ("vite/bin/vite.js", "electron/dist/electron")
    missing = [name for name in dependencies if not (ROOT / "node_modules" / name).is_file()]
    if missing:
        raise ValueError("acceptance_dependencies_missing: " + str(ROOT / "node_modules")
            + "; link an existing reviewed node_modules directory here before init (no installation): "
            + ", ".join(missing))
    # bwrap cannot create destinations under the read-only source mount.
    for name in ("data", "apps/arkscope-web/dist"):
        no_links(ROOT / name).mkdir(mode=0o700, parents=True, exist_ok=True)


def make_session():
    prepare_worktree()
    no_links(SESSIONS).mkdir(mode=0o700, parents=True, exist_ok=True)
    if SESSIONS.stat().st_mode & 0o077:
        raise ValueError("acceptance_parent_not_private")
    target = Path(tempfile.mkdtemp(prefix="sa-acceptance-", dir=SESSIONS))
    for name in ("data/cache", "config", "home", "tmp", "logs", "locks", "web", "backups"):
        (target / name).mkdir(mode=0o700, parents=True, exist_ok=True)
    identity = str(uuid4())
    write_json(target / "session.json", dict(kind="sa_acceptance_v1", session=str(target), project=str(ROOT),
        id=identity, profile_id=str(uuid4()), source_store_id=str(uuid4()), target_instance_id=str(uuid4())))
    for name in ("event_types.yaml", "macro_calendar_series.yaml", "sectors.yaml"):
        shutil.copyfile(ROOT / "config" / name, target / "config" / name)
    shutil.copyfile(regular(ROOT / "config/user_profile.defaults.yaml"), target / "config/user_profile.yaml")
    # Never inspect the operator's base, local overrides or env file.
    (target / "config/.env").touch(mode=0o600)
    shutil.copyfile(ROOT / "apps/arkscope-web/vite.config.ts", target / "vite.config.ts")
    (target / "node_modules").symlink_to(ROOT / "node_modules", target_is_directory=True)
    tracked = subprocess.check_output(["git", "ls-files", "-z", "--", "extensions/sa_alpha_picks"], cwd=ROOT).decode().split("\0")
    for name in filter(None, tracked):
        source = regular(ROOT / name)
        destination = target / "extension" / Path(name).relative_to("extensions/sa_alpha_picks")
        destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
    host = "com.arkscope.sa_acceptance." + identity.replace("-", "")
    background = target / "extension/background.js"
    original = background.read_text()
    if original.count('"com.mindfulrl.sa_alpha_picks"') != 1:
        raise ValueError("acceptance_extension_host_shape_changed")
    background.write_text(original.replace('"com.mindfulrl.sa_alpha_picks"', json.dumps(host)))
    for name, mode in (("sidecar", "--sidecar"), ("native", "--native")):
        script = target / (name + ".sh")
        script.write_text("#!/bin/sh\nexec " + " ".join(shlex.quote(value) for value in
            (sys.executable, "-B", str(HERE / "entry.py"), mode, str(target))) + ' "$@"\n')
        script.chmod(0o700)
    write_json(target / "native-host.json", dict(project_root=str(ROOT), python_path=sys.executable,
                                                host_script=str(ROOT / "src/sa_native_host.py")))
    return target


def environment(session, *, synthetic=False):
    session_info(session)
    env = {key: os.environ[key] for key in
           ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR") if key in os.environ}
    node = shutil.which("node")
    env.update(PATH=(str(Path(node).parent) + ":" if node else "") + "/usr/bin:/bin", LANG="C.UTF-8",
        HOME=str(session / "home"), TMPDIR="/tmp",
        XDG_CONFIG_HOME=str(session / "home/.config"), XDG_CACHE_HOME=str(session / "home/.cache"),
        XDG_DATA_HOME=str(session / "home/.local/share"), PYTHONDONTWRITEBYTECODE="1",
        PYTHONPATH=str(HERE / "runtime") + ":" + str(ROOT),
        ARKSCOPE_DISABLE_SCHEDULER="1", ARKSCOPE_PROVIDER_ENV_FALLBACK="0", ARKSCOPE_TOKEN_STORE="keyring",
        OPENAI_AGENTS_DISABLE_TRACING="1", ARKSCOPE_LOCK_DIR=str(session / "locks"),
        ARKSCOPE_SA_NATIVE_HOST_CONFIG=str(session / "native-host.json"),
        ARKSCOPE_PROFILE_DIR=str(inside(session, session / "config")),
        ARKSCOPE_PYTHON=str(session / "sidecar.sh"), SA_ACCEPTANCE_SESSION=str(session))
    env["SA_ACCEPTANCE_PROCESS_KIND"] = "app"
    env.update({key: str(inside(session, session / "data" / name)) for key, name in DATABASES.items()})
    if synthetic:
        env.update(SA_ACCEPTANCE_SYNTHETIC="1", DBUS_SESSION_BUS_ADDRESS="unix:path=" + str(session / "no-keyring"))
    return env


def sandbox(session, *, app=False, offline=False, snapshot_source=None, display=False):
    session_info(session)
    args = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
            "--unshare-pid", "--die-with-parent", "--bind", str(session), str(session),
            "--bind", str(inside(session, session / "tmp")), "/tmp"]
    if offline:
        args.append("--unshare-net")
    if display:
        if not app:
            raise ValueError("acceptance_display_requires_app_sandbox")
        local = re.fullmatch(r":([0-9]+)(?:\.[0-9]+)?", os.environ.get("DISPLAY", ""))
        if local:
            socket = no_links(Path("/tmp/.X11-unix") / ("X" + local[1]))
            if not stat.S_ISSOCK(socket.stat().st_mode):
                raise ValueError("acceptance_display_socket_invalid")
            args += ["--ro-bind", str(socket), str(socket)]
    if app:
        for name in ("data", "config"):
            args += ["--bind", str(inside(session, session / name)), str(ROOT / name)]
        args += ["--ro-bind", str(inside(session, session / "web")), str(ROOT / "apps/arkscope-web/dist")]
    if snapshot_source is not None:
        source = no_links(snapshot_source)
        if app or not source.is_absolute() or source.is_relative_to(session):
            raise ValueError("acceptance_snapshot_source_invalid")
        args += ["--bind", str(source), str(source)]
        for name in (*DATABASES.values(), COLLECTOR, COLLECTOR + ".identity"):
            origin = source / name
            if name.startswith(COLLECTOR) and not origin.exists():
                continue
            regular(origin)
            args += ["--ro-bind", str(origin), str(origin)]
    return args


def backup_one(source, target):
    regular(source)
    no_links(target.parent).mkdir(parents=True, mode=0o700, exist_ok=True)
    no_links(target)
    fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    os.close(fd)
    steps = []
    started = time.monotonic()
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src:
        src.execute("PRAGMA query_only=ON")
        with closing(sqlite3.connect(target)) as dst:
            src.backup(dst, pages=-1, progress=lambda status, remaining, total: steps.append(status))
            if dst.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise ValueError("acceptance_backup_integrity_failed")
            version = dst.execute("PRAGMA user_version").fetchone()[0]
    return dict(bytes=target.stat().st_size, user_version=version, quick_check=True,
                backup_steps=steps, seconds=time.monotonic() - started)


def collector_identity(source):
    db, marker = source / COLLECTOR, source / (COLLECTOR + ".identity")
    if not db.exists() and not marker.exists():
        return None
    if not db.exists() or not marker.exists():
        raise ValueError("acceptance_collector_identity_missing")
    regular(db), regular(marker)
    value = marker.read_text().strip()
    if not re.fullmatch(r"[a-f0-9]{32}", value):
        raise ValueError("acceptance_collector_identity_invalid")
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        conn.execute("PRAGMA query_only=ON")
        row = conn.execute("SELECT payload FROM company_collector WHERE id=1").fetchone()
        if row is None or json.loads(row[0]).get("ledger_id") != value:
            raise ValueError("acceptance_collector_identity_mismatch")
    return value


def backup_databases(session, source):
    session_info(session)
    source = no_links(source)
    ledger = collector_identity(source)
    names = (*DATABASES.values(), *((COLLECTOR,) if ledger else ()))
    for name in names:
        if inside(session, session / "data" / name).exists():
            raise ValueError("acceptance_snapshot_exists")
    rows = []
    for index, name in enumerate(names, 1):
        print(f"Backup {index}/{len(names)}: {name}", flush=True)
        rows.append(dict(database=name, **backup_one(source / name, session / "data" / name)))
    if ledger:
        if collector_identity(source) != ledger:
            raise ValueError("acceptance_collector_identity_changed")
        marker = session / "data" / (COLLECTOR + ".identity")
        with marker.open("x") as output:
            os.chmod(marker, 0o600)
            output.write(ledger + "\n")
        if collector_identity(session / "data") != ledger:
            raise ValueError("acceptance_collector_identity_changed")
    write_json(session / "snapshot.json", rows)
    return rows


def conversion_plan(session):
    from src.sa.article_link_conversion import plan_link_conversion
    with session_lock(session):
        path = regular(inside(session, session / "data/sa_capture.db"))
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
            conn.execute("PRAGMA query_only=ON")
            plan = plan_link_conversion(conn)
        write_json(session / "conversion-plan.json", plan)
        return plan


def apply_plan(session, *, approved_hash):
    from src.sa.article_link_schema import apply_link_conversion
    from src.sa.article_review_schema import bind_review_identity
    with session_lock(session):
        info = session_info(session)
        path = regular(inside(session, session / "data/sa_capture.db"))
        plan = json.loads(regular(inside(session, session / "conversion-plan.json")).read_text())
        if plan["plan_sha256"] != approved_hash:
            raise ValueError("acceptance_conversion_approval_mismatch")
        result_path = session / "conversion-result.json"
        if result_path.exists():
            previous = json.loads(regular(result_path).read_text())
            if previous["plan_sha256"] != approved_hash:
                raise ValueError("acceptance_conversion_approval_mismatch")
            require_copy_identity(session)
            return {**previous, "status": "reused"}
        with closing(sqlite3.connect(path)) as conn:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version not in (12, 13):
                raise ValueError("acceptance_existing_review_requires_separate_plan")
            if version == 13 and conn.execute("SELECT 1 FROM sa_article_review_identity").fetchone():
                raise ValueError("acceptance_existing_review_requires_separate_plan")
            backup_one(path, inside(session, session / "backups/sa_capture.before-conversion.db"))
            now = datetime.now(timezone.utc).isoformat()
            result = apply_link_conversion(conn, plan, approved_plan_sha256=approved_hash,
                migration_id="acceptance-" + info["id"], at=now)
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("BEGIN IMMEDIATE")
            try:
                approval = dict(schema_version=1, operation="bind_review_identity", source_schema_version=version,
                    manifest_sha256=approved_hash, checkpoint_id="acceptance-" + info["id"], actor="acceptance_operator",
                    approved_at=now, migration_approved=True, binding_approved=True,
                    **{name: info[name] for name in ("profile_id", "source_store_id", "target_instance_id")})
                bind_review_identity(conn, profile_id=info["profile_id"], source_store_id=info["source_store_id"], approval=approval)
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
        write_json(result_path, result)
        return result


def require_copy_identity(session):
    info = session_info(session)
    result = json.loads(regular(inside(session, session / "conversion-result.json")).read_text())
    path = regular(inside(session, session / "data/sa_capture.db"))
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        conn.execute("PRAGMA query_only=ON")
        if conn.execute("PRAGMA user_version").fetchone()[0] != 14:
            raise ValueError("acceptance_copy_identity_mismatch")
        row = conn.execute("SELECT profile_id,source_store_id,target_instance_id,approval_json FROM sa_article_review_identity").fetchone()
        expected = tuple(info[name] for name in ("profile_id", "source_store_id", "target_instance_id"))
        if not row or tuple(row[:3]) != expected or json.loads(row[3])["manifest_sha256"] != result["plan_sha256"]:
            raise ValueError("acceptance_copy_identity_mismatch")
        migration = conn.execute("SELECT plan_sha256 FROM sa_link_conversions WHERE migration_id=?", (result["migration_id"],)).fetchone()
        if migration != (result["plan_sha256"],):
            raise ValueError("acceptance_copy_identity_mismatch")


def require_idle_collector(session):
    data = session / "data"
    if collector_identity(data) is None:
        return
    with closing(sqlite3.connect((data / COLLECTOR).as_uri() + "?mode=ro", uri=True)) as conn:
        conn.execute("PRAGMA query_only=ON")
        payload = json.loads(conn.execute("SELECT payload FROM company_collector WHERE id=1").fetchone()[0])
        if payload.get("active"):
            raise ValueError("acceptance_copied_collector_active_resolve_in_copy_first")


def register_native(session, *, extension_id):
    info = session_info(session)
    if not re.fullmatch("[a-p]{32}", extension_id):
        raise ValueError("acceptance_extension_id_invalid")
    host = "com.arkscope.sa_acceptance." + info["id"].replace("-", "")
    manifest = dict(name=host, description="Isolated SA acceptance", path=str(session / "native.sh"),
                    type="stdio", allowed_origins=[f"chrome-extension://{extension_id}/"])
    directory = inside(session, session / "browser-profile/NativeMessagingHosts")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_json(directory / (host + ".json"), manifest)
    return host


def run(session, command, *, label, app=False, offline=False, snapshot_source=None, display=False):
    log_path = inside(session, session / "logs" / (label + "-" + uuid4().hex[:12] + ".log"))
    print(f"{label}: private log {log_path}", flush=True)
    env = environment(session)
    if snapshot_source is not None:
        env["SA_ACCEPTANCE_PROCESS_KIND"] = "snapshot"
    with log_path.open("xb") as log:
        with subprocess.Popen(sandbox(session, app=app, offline=offline, snapshot_source=snapshot_source, display=display)
                + command, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as child:
            for line in child.stdout:
                log.write(line)
                if line.startswith(b"Backup "):
                    print(line.decode("ascii").rstrip(), flush=True)
            code = child.wait()
    if code:
        raise RuntimeError(f"acceptance_{label}_failed; private log: {log_path}")


def clean_source_head():
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    dirty = subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT, text=True)
    if dirty:
        raise ValueError("acceptance_reviewed_clean_commit_required")
    return head


def require_reviewed_source(commit):
    if clean_source_head() != commit:
        raise ValueError("acceptance_reviewed_clean_commit_required")


def web_files(target):
    web = inside(target, target / "web")
    regular(web / "index.html")
    digests = {}
    for path in web.rglob("*"):
        if no_links(path).is_dir():
            continue
        digest = hashlib.sha256()
        with regular(path).open("rb") as data:
            for block in iter(lambda: data.read(1 << 20), b""):
                digest.update(block)
        digests[path.relative_to(web).as_posix()] = digest.hexdigest()
    return digests


def build_web(target, commit):
    head = clean_source_head()
    if commit is not None and head != commit:
        raise ValueError("acceptance_reviewed_clean_commit_required")
    stamp = inside(target, target / "web-build.json")
    # A failed or interrupted rebuild must not leave the previous success usable.
    stamp.unlink(missing_ok=True)
    node = shutil.which("node")
    if not node:
        raise ValueError("acceptance_node_missing")
    config = regular(inside(target, target / "vite.config.ts"))
    shutil.copyfile(regular(ROOT / "apps/arkscope-web/vite.config.ts"), config)
    run(target, [node, str(ROOT / "node_modules/vite/bin/vite.js"), "build", str(ROOT / "apps/arkscope-web"),
        "--config", str(config), "--outDir", str(inside(target, target / "web")), "--emptyOutDir"], label="build", offline=True)
    files = web_files(target)
    require_reviewed_source(head)
    write_json(stamp, {"commit": head, "files": files})
    print(f"build: isolated frontend built for {head}", flush=True)


def require_web_build(target, commit):
    try:
        stamp = json.loads(regular(inside(target, target / "web-build.json")).read_text())
        if isinstance(stamp, dict) and stamp.get("commit") == commit and stamp.get("files") == web_files(target):
            return
    except (OSError, ValueError):
        pass
    raise ValueError(f"acceptance_web_rebuild_required: run build --session {shlex.quote(str(target))} "
                     f"--reviewed-commit {commit} before opening this App")


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("init", "snapshot", "plan", "apply", "register", "build", "app", "browser", "cleanup"))
    parser.add_argument("--session", type=Path)
    parser.add_argument("--source-data", type=Path)
    parser.add_argument("--reviewed-commit")
    parser.add_argument("--approved-plan-sha256")
    parser.add_argument("--extension-id")
    parser.add_argument("--browser", type=Path)
    args = parser.parse_args()
    if args.action == "init":
        require_reviewed_source(args.reviewed_commit)
        print(make_session())
        return
    if args.session is None:
        parser.error("--session is required")
    target = args.session.absolute()
    session_info(target)
    if args.action == "snapshot":
        if args.source_data is None:
            parser.error("--source-data requires separate copy authorization")
        with session_lock(target):
            run(target, [sys.executable, "-B", str(HERE / "entry.py"), "--snapshot", str(target), str(args.source_data.absolute())],
                label="snapshot", offline=True, snapshot_source=args.source_data.absolute())
    elif args.action == "plan":
        plan = conversion_plan(target)
        print(json.dumps({"plan_sha256": plan["plan_sha256"], "counts": plan["counts"],
                          "ready_for_conversion": plan["ready_for_conversion"], "path": str(target / "conversion-plan.json")}))
    elif args.action == "apply":
        print(json.dumps(apply_plan(target, approved_hash=args.approved_plan_sha256)))
    elif args.action == "register":
        print(register_native(target, extension_id=args.extension_id or ""))
    elif args.action == "build":
        with session_lock(target):
            build_web(target, args.reviewed_commit)
    elif args.action in ("app", "browser"):
        require_reviewed_source(args.reviewed_commit)
        if not (target / "conversion-result.json").is_file():
            raise ValueError("acceptance_conversion_required")
        with session_lock(target, shared=True):
            if args.action == "app":
                require_web_build(target, args.reviewed_commit)
            require_copy_identity(target)
            if args.action == "app":
                command = [str(ROOT / "node_modules/electron/dist/electron"), str(HERE / "desktop-entry.cjs")]
                run(target, command, label="desktop", app=True, display=True)
                status = json.loads((target / "desktop-status.json").read_text()) if (target / "desktop-status.json").exists() else {}
                if not all(status.get(key) for key in ("page_loaded", "backend_healthy", "can_write", "can_spend")):
                    raise RuntimeError("acceptance_desktop_not_ready; see private desktop log")
            else:
                require_idle_collector(target)
                if args.browser is None or not args.browser.is_file():
                    parser.error("--browser must name an installed browser executable")
                run(target, [str(args.browser), "--user-data-dir=" + str(target / "browser-profile"),
                    "--load-extension=" + str(target / "extension"), "--no-first-run", "--disable-background-networking"],
                    label="browser", app=True, display=True)
    else:
        if target.parent != SESSIONS or not target.name.startswith("sa-acceptance-"):
            raise ValueError("acceptance_cleanup_path_rejected")
        with session_lock(target):
            shutil.rmtree(target)
        print("Private SA acceptance session removed.")


if __name__ == "__main__":
    main()
