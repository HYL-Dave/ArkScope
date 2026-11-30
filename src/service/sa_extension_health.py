"""SA extension/native-host health surface.

This is a read-only diagnostic service: it reports where the browser extension
chain is broken without writing synthetic rows into the SA capture store.
"""

from __future__ import annotations

import json
import os
import struct
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from src.sa.extension_diagnostics import project_extension_diagnostics
from src.sa.extension_run_protocol import ProtocolError, validate_comment_backlog, validate_comment_progress
from src.sa_capture_store import connect as connect_sa_capture
from src.sa_capture_store import resolve_sa_db_path
from src.service.job_runs_store import get_job_runs_store

HOST_ID = "com.mindfulrl.sa_alpha_picks"
_SYNC_JOB_NAMES = ("sa_alpha_picks_refresh", "sa_market_news_refresh")
_SYNC_JOB_NAME_SET = frozenset(_SYNC_JOB_NAMES)
_REPAIR_JOB_NAME = "sa_market_news_repair"
_STRUCTURAL_SEGMENT_KEYS = (
    "config",
    "manifests",
    "launcher",
    "host_ping",
    "telemetry_binding",
    "capture_readback",
)
_SAFE_COUNT_KEYS = frozenset(
    {
        "phase_complete",
        "phase_failed",
        "phase_skipped",
        "phase_deferred",
        "item_total",
        "attempted",
        "repaired",
        "already_present",
        "unavailable_at_source",
        "failed_retryable",
        "metadata_present",
        "metadata_missing",
    }
)


@dataclass(frozen=True)
class SAExtensionHealthPaths:
    project_root: Path
    config_path: Path
    firefox_manifest_path: Path
    chrome_manifest_path: Path
    launcher_path: Path
    sa_db_path: Path
    host_script: Path


def default_paths() -> SAExtensionHealthPaths:
    root = Path(__file__).resolve().parents[2]
    home = Path.home()
    config_path = Path(
        os.environ.get(
            "ARKSCOPE_SA_NATIVE_HOST_CONFIG",
            str(home / ".config" / "arkscope" / "sa_native_host.json"),
        )
    )
    return SAExtensionHealthPaths(
        project_root=root,
        config_path=config_path,
        firefox_manifest_path=home / ".mozilla" / "native-messaging-hosts" / f"{HOST_ID}.json",
        chrome_manifest_path=home / ".config" / "google-chrome" / "NativeMessagingHosts" / f"{HOST_ID}.json",
        launcher_path=home / ".local" / "share" / "arkscope" / "native-hosts" / "sa_alpha_picks_host.sh",
        sa_db_path=Path(resolve_sa_db_path()),
        host_script=root / "src" / "sa_native_host.py",
    )


def _seg(
    key: str,
    state: str,
    detail: Optional[str] = None,
    **fields: Any,
) -> dict[str, Any]:
    out: dict[str, Any] = {"key": key, "state": state}
    if detail is not None:
        out["detail"] = detail
    out.update({name: value for name, value in fields.items() if value is not None})
    return out


def _load_json(path: Path) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    try:
        return json.loads(path.read_text(encoding="utf-8")), None
    except Exception as exc:
        return None, str(exc)


def _is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _current_api_base(env: Mapping[str, str]) -> str:
    if env.get("ARKSCOPE_API_BASE_URL"):
        return str(env["ARKSCOPE_API_BASE_URL"]).rstrip("/")
    host = env.get("ARKSCOPE_API_HOST", "127.0.0.1")
    port = env.get("ARKSCOPE_API_PORT", "8420")
    return f"http://{host}:{port}"


def _config_segment(paths: SAExtensionHealthPaths) -> tuple[dict[str, str], dict[str, Any]]:
    if not paths.config_path.exists():
        return _seg("config", "fail", f"設定檔不存在: {paths.config_path}"), {}
    cfg, error = _load_json(paths.config_path)
    if cfg is None:
        return _seg("config", "fail", f"設定檔無法解析: {error}"), {}

    problems: list[str] = []
    project_root = Path(str(cfg.get("project_root") or paths.project_root))
    python_path = Path(str(cfg.get("python_path") or ""))
    host_script = Path(str(cfg.get("host_script") or paths.host_script))
    if not project_root.exists():
        problems.append("project_root 不存在")
    if not python_path.exists() or not os.access(python_path, os.X_OK):
        problems.append("python_path 不可執行")
    if not host_script.exists():
        problems.append("host_script 不存在")
    elif not _is_relative_to(host_script, project_root):
        problems.append("host_script 不在 project_root 之下")
    if problems:
        return _seg("config", "fail", "；".join(problems)), cfg
    return _seg("config", "ok", "native host 設定檔有效"), cfg


def _manifest_segment(paths: SAExtensionHealthPaths) -> dict[str, str]:
    found = []
    mismatches = []
    for browser, path in (
        ("Firefox", paths.firefox_manifest_path),
        ("Chrome", paths.chrome_manifest_path),
    ):
        if not path.exists():
            continue
        payload, error = _load_json(path)
        if payload is None:
            mismatches.append(f"{browser} manifest 無法解析: {error}")
            continue
        found.append(browser)
        if Path(str(payload.get("path") or "")) != paths.launcher_path:
            mismatches.append(f"{browser} manifest path 不指向 launcher")
    if not found:
        return _seg("manifests", "fail", "未找到 Firefox/Chrome native messaging manifest")
    if mismatches:
        return _seg("manifests", "fail", "；".join(mismatches))
    return _seg("manifests", "ok", " / ".join(found) + " manifest 指向 stable launcher")


def _launcher_segment(paths: SAExtensionHealthPaths) -> dict[str, str]:
    if not paths.launcher_path.exists():
        return _seg("launcher", "fail", f"launcher 不存在: {paths.launcher_path}")
    if not os.access(paths.launcher_path, os.X_OK):
        return _seg("launcher", "fail", "launcher 不可執行")
    return _seg("launcher", "ok", "stable launcher 可執行")


def _host_ping_segment(paths: SAExtensionHealthPaths, spawn_ping: Callable[[SAExtensionHealthPaths], dict[str, Any]]) -> dict[str, str]:
    try:
        reply = spawn_ping(paths)
    except Exception as exc:
        return _seg("host_ping", "fail", f"主機測試失敗: {exc}")
    if reply.get("status") != "ok":
        return _seg("host_ping", "fail", f"主機回覆非 ok: {reply.get('status')}")
    target = reply.get("telemetry_target") or "未知 target"
    source = reply.get("telemetry_source") or "未知來源"
    return _seg("host_ping", "ok", f"native host ping ok；telemetry={target} ({source})")


def _telemetry_binding_segment(cfg: Mapping[str, Any], env: Mapping[str, str]) -> dict[str, str]:
    cfg_base = str(cfg.get("api_base") or "").rstrip("/")
    cfg_has_token = bool(cfg.get("api_token"))
    if not cfg_base:
        return _seg("telemetry_binding", "warn", "config 尚未綁定本次 sidecar")
    current_base = _current_api_base(env)
    current_has_token = bool(env.get("ARKSCOPE_API_TOKEN"))
    if cfg_base == current_base and cfg_has_token == current_has_token:
        return _seg("telemetry_binding", "ok", "config 綁定本次 sidecar")
    return _seg("telemetry_binding", "fail", "config 與本次 sidecar API base/token 狀態不一致")


def _row_ts(row: Mapping[str, Any]) -> str:
    return str(row.get("finished_at") or row.get("started_at") or row.get("updated_at") or "")


def _row_sort_key(row: Mapping[str, Any]) -> tuple[str, int]:
    run_id = row.get("id")
    safe_id = run_id if isinstance(run_id, int) and not isinstance(run_id, bool) else 0
    return _row_ts(row), safe_id


def _safe_counts(value: Any) -> dict[str, int]:
    if not isinstance(value, Mapping):
        return {}
    return {
        str(key): count
        for key, count in value.items()
        if key in _SAFE_COUNT_KEYS
        and isinstance(count, int)
        and not isinstance(count, bool)
        and count >= 0
    }


def _run_fields(row: Mapping[str, Any], *, counts: Any = None) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    run_id = row.get("id")
    if isinstance(run_id, int) and not isinstance(run_id, bool):
        fields["run_id"] = run_id
    occurred_at = _row_ts(row)
    if occurred_at:
        fields["occurred_at"] = occurred_at
    safe_counts = _safe_counts(counts)
    if safe_counts:
        fields["counts"] = safe_counts
    return fields


def _latest_attempt(summary: Mapping[str, Any]) -> Optional[Mapping[str, Any]]:
    candidates = []
    for item in summary.values():
        if not isinstance(item, Mapping):
            continue
        row = item.get("latest_attempt")
        if isinstance(row, Mapping) and row.get("job_name") in _SYNC_JOB_NAME_SET:
            candidates.append(row)
    if not candidates:
        return None
    return max(candidates, key=_row_sort_key)


def _derive_chain_state(segments: list[Mapping[str, Any]]) -> str:
    structural: dict[str, str] = {}
    for segment in segments:
        key = segment.get("key")
        if key not in _STRUCTURAL_SEGMENT_KEYS:
            continue
        if key in structural:
            return "interrupted"
        state = segment.get("state")
        if state not in {"ok", "warn", "fail"}:
            return "interrupted"
        structural[str(key)] = str(state)

    if set(structural) != set(_STRUCTURAL_SEGMENT_KEYS):
        return "interrupted"
    if any(state == "fail" for state in structural.values()):
        return "interrupted"
    if any(state == "warn" for state in structural.values()):
        return "degraded"
    return "available"


def _diagnostics_projection(row: Mapping[str, Any]) -> dict[str, Any]:
    payload = row.get("payload")
    if not isinstance(payload, Mapping) or "extension_diagnostics" not in payload:
        return {"status": "absent"}

    stored = payload.get("extension_diagnostics")
    if stored == {
        "status": "rejected",
        "error_code": "invalid_extension_diagnostics",
    }:
        return dict(stored)
    if stored == {"status": "absent"}:
        return {"status": "absent"}
    if (
        not isinstance(stored, Mapping)
        or set(stored) != {"status", "schema_version", "entries", "omitted_count"}
        or stored.get("status") != "recorded"
    ):
        return {
            "status": "rejected",
            "error_code": "invalid_extension_diagnostics",
        }

    return project_extension_diagnostics(
        {
            "schema_version": stored.get("schema_version"),
            "entries": stored.get("entries"),
            "omitted_count": stored.get("omitted_count"),
        },
        started_at=row.get("started_at"),
        finished_at=row.get("finished_at"),
    )


def _diagnostic_recurrence(job_store: Any) -> list[dict[str, Any]]:
    try:
        completed = job_store.completed_extension_runs_by_name(list(_SYNC_JOB_NAMES))
    except Exception:
        return []
    if not isinstance(completed, list):
        return []

    grouped: dict[tuple[str, str, str], dict[str, Any]] = {}
    for row in completed[:20]:
        if not isinstance(row, Mapping):
            continue
        job_name = row.get("job_name")
        if (
            job_name not in _SYNC_JOB_NAME_SET
            or row.get("trigger_source") != "extension"
            or row.get("status") not in {"succeeded", "failed", "deferred"}
        ):
            continue
        diagnostics = _diagnostics_projection(row)
        if diagnostics.get("status") != "recorded":
            continue

        affected_groups: dict[tuple[str, str, str], str] = {}
        for entry in diagnostics["entries"]:
            group_key = (
                str(job_name),
                str(entry["stage"]),
                str(entry["reason_code"]),
            )
            occurred_at = str(entry["occurred_at"])
            previous = affected_groups.get(group_key)
            if previous is None or occurred_at > previous:
                affected_groups[group_key] = occurred_at

        for group_key, occurred_at in affected_groups.items():
            current = grouped.get(group_key)
            if current is None:
                grouped[group_key] = {
                    "job_name": group_key[0],
                    "stage": group_key[1],
                    "reason_code": group_key[2],
                    "affected_run_count": 1,
                    "latest_occurred_at": occurred_at,
                }
                continue
            current["affected_run_count"] += 1
            if occurred_at > current["latest_occurred_at"]:
                current["latest_occurred_at"] = occurred_at

    result = list(grouped.values())
    result.sort(key=lambda item: (item["job_name"], item["stage"], item["reason_code"]))
    result.sort(key=lambda item: item["latest_occurred_at"], reverse=True)
    return result


def _latest_diagnostics_fields(
    row: Mapping[str, Any], job_store: Any
) -> dict[str, Any]:
    projection = _diagnostics_projection(row)
    status = projection["status"]
    fields: dict[str, Any] = {
        "diagnostics_status": status,
        "diagnostics_error_code": projection.get("error_code"),
        "diagnostic_recurrence": _diagnostic_recurrence(job_store),
    }
    if status == "recorded":
        fields["diagnostics"] = sorted(
            projection["entries"],
            key=lambda entry: entry["occurred_at"],
        )
        fields["diagnostics_omitted_count"] = projection["omitted_count"]
    return fields


def _telemetry_last_segment(job_store: Any) -> dict[str, Any]:
    try:
        summary = job_store.structured_extension_summary_by_name(list(_SYNC_JOB_NAMES))
    except Exception:
        summary = None
    if summary is None:
        return _seg("telemetry_last", "fail", code="telemetry_unavailable")

    latest = _latest_attempt(summary)
    if latest is None:
        try:
            legacy_rows = [
                row
                for row in job_store.list_runs(trigger_source="extension", limit=200)
                if row.get("job_name") in _SYNC_JOB_NAMES
            ]
        except Exception:
            return _seg("telemetry_last", "fail", code="telemetry_unavailable")
        if legacy_rows:
            legacy = max(legacy_rows, key=_row_sort_key)
            segment = _seg(
                "telemetry_last",
                "warn",
                code="legacy_unverified",
                job_name=(
                    legacy.get("job_name")
                    if legacy.get("job_name") in _SYNC_JOB_NAME_SET
                    else None
                ),
                **_run_fields(legacy),
            )
            segment.update(_latest_diagnostics_fields(legacy, job_store))
            return segment
        return _seg("telemetry_last", "warn", code="telemetry_not_recorded")

    result = latest.get("result") if isinstance(latest.get("result"), Mapping) else {}
    outcome = result.get("derived_outcome")
    counts = _safe_counts(result.get("counts"))
    if outcome == "complete":
        state, code = "ok", "capture_complete"
    elif outcome == "skipped":
        state, code = "warn", "capture_skipped"
    elif outcome == "deferred":
        state, code = "warn", "capture_deferred"
    elif outcome == "degraded":
        state, code = "warn", "capture_degraded"
    else:
        state, code = "fail", "capture_failed"
    segment = _seg(
        "telemetry_last",
        state,
        code=code,
        job_name=(
            latest.get("job_name")
            if latest.get("job_name") in _SYNC_JOB_NAME_SET
            else None
        ),
        outcome=outcome
        if outcome in {"complete", "skipped", "degraded", "failed", "deferred"}
        else None,
        **_run_fields(latest, counts=counts),
    )
    segment.update(_latest_diagnostics_fields(latest, job_store))
    phases = result.get("phases")
    if isinstance(phases, Mapping) and any(
        isinstance(phase, Mapping) and phase.get("state") == "deferred"
        and phase.get("reason_code") == "collector_recovery_required"
        for phase in phases.values()
    ):
        segment["deferred_reason"] = "collector_recovery_required"
    if result.get("schema_version") == 2 and "comment_progress" in result:
        try:
            segment["comment_progress"] = validate_comment_progress(result["comment_progress"])
        except ProtocolError:
            pass
    if result.get("schema_version") == 2 and result.get("operation") == "alpha_picks_sync" and result.get("mode") == "quick" and "comment_backlog" in result:
        try:
            segment["comment_backlog"] = validate_comment_backlog(result["comment_backlog"])
            if outcome == "complete":
                segment.update(state="warn", code="comment_backlog_pending")
        except ProtocolError:
            pass
    return segment


def _manifest_hash_prefix(payload: Any) -> Optional[str]:
    if not isinstance(payload, Mapping):
        return None
    value = payload.get("manifest_hash")
    if not isinstance(value, str) or len(value) != 64:
        return None
    lowered = value.lower()
    if any(char not in "0123456789abcdef" for char in lowered):
        return None
    return lowered[:12]


def _repair_segment(job_store: Any) -> Optional[dict[str, Any]]:
    try:
        rows = job_store.list_runs(job_name=_REPAIR_JOB_NAME, limit=1)
    except Exception:
        return _seg("market_news_repair", "fail", code="telemetry_unavailable")
    if not rows:
        return None

    row = rows[0]
    result = row.get("result") if isinstance(row.get("result"), Mapping) else {}
    counts = _safe_counts(result.get("counts"))
    if row.get("status") == "running":
        state, code = "warn", "repair_active"
    elif row.get("status") == "succeeded" and result.get("derived_outcome") == "complete":
        state, code = "ok", "repair_complete"
    elif counts.get("failed_retryable", 0) > 0:
        state, code = "fail", "repair_retryable"
    else:
        state, code = "fail", "capture_failed"
    return _seg(
        "market_news_repair",
        state,
        code=code,
        manifest_hash_prefix=_manifest_hash_prefix(row.get("payload")),
        **_run_fields(row, counts=counts),
    )


def _capture_readback_segment(paths: SAExtensionHealthPaths) -> dict[str, str]:
    try:
        with connect_sa_capture(str(paths.sa_db_path), read_only=True) as conn:
            refresh = conn.execute("SELECT MAX(last_success_at) FROM sa_refresh_meta").fetchone()[0]
            articles = conn.execute("SELECT MAX(fetched_at) FROM sa_articles").fetchone()[0]
            market_news = conn.execute("SELECT MAX(fetched_at) FROM sa_market_news").fetchone()[0]
    except Exception as exc:
        return _seg("capture_readback", "fail", f"讀取 sa_capture.db 失敗: {exc}")
    latest = max([v for v in (refresh, articles, market_news) if v], default=None)
    if not latest:
        return _seg("capture_readback", "warn", "尚未有第一次擷取")
    return _seg("capture_readback", "ok", f"本地 SA DB 可讀；latest={latest}")


def collect_sa_extension_health(
    *,
    paths: Optional[SAExtensionHealthPaths] = None,
    env: Optional[Mapping[str, str]] = None,
    dal: Any = None,
    job_store: Any = None,
    spawn_ping: Callable[[SAExtensionHealthPaths], dict[str, Any]] = None,
) -> dict[str, Any]:
    paths = paths or default_paths()
    env = env or os.environ
    spawn_ping = spawn_ping or run_host_ping
    if job_store is None:
        job_store = get_job_runs_store(dal)

    config_segment, cfg = _config_segment(paths)
    segments: list[dict[str, Any]] = [
        config_segment,
        _manifest_segment(paths),
        _launcher_segment(paths),
        _host_ping_segment(paths, spawn_ping),
        _telemetry_binding_segment(cfg, env),
        _telemetry_last_segment(job_store),
    ]
    repair_segment = _repair_segment(job_store)
    if repair_segment is not None:
        segments.append(repair_segment)
    segments.append(_capture_readback_segment(paths))
    from src.sa.company_collector import CompanyCollector
    acquisition = CompanyCollector(paths.sa_db_path.with_name("sa_company_refresh.db")).public_status()
    restriction = acquisition.get("paused_reason") or (
        "rate_limited" if acquisition.get("rate_limited") else
        "access_restricted" if acquisition.get("capability_pauses") else None)
    if acquisition.get("recovery_required") is True:
        task = acquisition.get("unfinished_task")
        task = task if isinstance(task, Mapping) else {}
        segments.append(_seg(
            "acquisition", "fail", code="collector_recovery_required",
            occurred_at=task.get("started_at"),
            operation=task.get("operation"),
            recovery_since=acquisition.get("recovery_since"),
        ))
    elif restriction:
        segments.append(_seg("acquisition", "warn", code=restriction))
    return {
        "chain_state": _derive_chain_state(segments),
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "segments": segments,
    }


def run_host_ping(paths: SAExtensionHealthPaths, *, timeout_seconds: int = 15) -> dict[str, Any]:
    msg = json.dumps({"action": "ping"}).encode("utf-8")
    wire = struct.pack("=I", len(msg)) + msg
    env = dict(os.environ)
    # Simulate the browser environment: a real browser-spawned host never sees
    # the Electron-injected ARKSCOPE_API_* vars that live in the sidecar's own
    # env, so the probe must not leak them or it reports source=env for a host
    # that would actually resolve source=config.
    for key in (
        "ARKSCOPE_API_BASE_URL",
        "ARKSCOPE_API_HOST",
        "ARKSCOPE_API_PORT",
        "ARKSCOPE_API_TOKEN",
    ):
        env.pop(key, None)
    env["ARKSCOPE_SA_NATIVE_HOST_CONFIG"] = str(paths.config_path)
    proc = subprocess.run(
        [sys.executable, str(paths.host_script)],
        input=wire,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=str(paths.project_root),
        env=env,
        timeout=timeout_seconds,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.decode("utf-8", errors="replace")[-500:])
    if len(proc.stdout) < 4:
        raise RuntimeError("native host returned no framed response")
    length = struct.unpack("=I", proc.stdout[:4])[0]
    payload = proc.stdout[4:4 + length]
    return json.loads(payload.decode("utf-8"))
