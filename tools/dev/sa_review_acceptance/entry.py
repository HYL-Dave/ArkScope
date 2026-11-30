"""Entrypoints inherited by the isolated desktop shell and native host."""

import os
from pathlib import Path
import runpy
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from tools.dev.sa_review_acceptance import launch


def prepare(session):
    launch.session_info(session)
    if os.environ.get("SA_ACCEPTANCE_SESSION") != str(session):
        raise ValueError("acceptance_session_environment_mismatch")
    if os.environ.get("SA_ACCEPTANCE_PROCESS_KIND") != "app":
        raise ValueError("acceptance_process_kind_invalid")
    for key in (*launch.DATABASES, "ARKSCOPE_LOCK_DIR", "ARKSCOPE_SA_NATIVE_HOST_CONFIG"):
        launch.inside(session, Path(os.environ[key]))
    if os.environ.get("ARKSCOPE_DISABLE_SCHEDULER") != "1":
        raise ValueError("acceptance_scheduler_not_disabled")
    from tools.dev.sa_review_acceptance.runtime.guard import install
    install()


def main():
    os.umask(0o077)
    action, raw_session, *extra = sys.argv[1:]
    session = Path(raw_session)
    launch.session_info(session)
    if action == "--snapshot":
        if len(extra) != 1:
            raise ValueError("acceptance_snapshot_source_required")
        launch.backup_databases(session, Path(extra[0]))
    elif action == "--native":
        with launch.session_lock(session, shared=True):
            command = launch.sandbox(session, app=True) + [sys.executable, "-B", __file__, "--native-inner", str(session)]
            raise SystemExit(subprocess.call(command, cwd=ROOT, env=launch.environment(session)))
    elif action in ("--sidecar", "--native-inner"):
        prepare(session)
        if action == "--native-inner":
            sys.argv = [str(ROOT / "src/sa_native_host.py")]
            runpy.run_path(sys.argv[0], run_name="__main__")
        elif extra == ["-m", "src.api"]:
            sys.argv = ["src.api"]
            runpy.run_module("src.api", run_name="__main__")
        else:
            raise ValueError("acceptance_sidecar_arguments_invalid")
    else:
        raise ValueError("acceptance_entry_invalid")


if __name__ == "__main__":
    main()
