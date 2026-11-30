"""Installed SDK against an executable local peer, with an outer process deadline."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest

from src.auth_drivers import claude_model_discovery as mod


@pytest.mark.parametrize("output_bytes", [65536, 65537])
@pytest.mark.skipif(os.name != "posix", reason="catalog process-group adapter is POSIX-only")
def test_supervisor_rejects_oversized_valid_catalog_output(monkeypatch, output_bytes):
    monkeypatch.setattr(mod, "require_reviewed_claude_agent_runtime", lambda: SimpleNamespace(cli_path=Path("/fake/claude")))
    real_popen = subprocess.Popen
    workers = []

    def offline_worker(command, **kwargs):
        assert command == [sys.executable, "-B", "-m", mod.__name__, "--worker"]
        # Whitespace keeps the catalog valid: only the byte limit can reject it.
        payload = b'{"models":[{"resolvedModel":"claude-haiku-5-5","supportedEffortLevels":["low"],"supportsAdaptiveThinking":true}]}'
        code = ("import sys; sys.stdin.buffer.read(); "
                f"sys.stdout.buffer.write({payload!r}.ljust({output_bytes}, b' '))")
        process = real_popen([sys.executable, "-B", "-c", code], **kwargs)
        workers.append(process)
        return process

    monkeypatch.setattr(mod.subprocess, "Popen", offline_worker)
    try:
        if output_bytes == 65537:
            with pytest.raises(mod.ClaudeCatalogError) as caught:
                mod.discover_candidates("fake-oauth", timeout_s=8)
            assert caught.value.code == "protocol_resource_exhausted"
        else:
            rows = mod.discover_candidates("fake-oauth", timeout_s=8)
            assert [row.id for row in rows] == ["claude-haiku-5-5"]
            assert rows[0].source == "sdk_candidate"
            assert rows[0].effort_options == ["low"]
            assert rows[0].supports_adaptive_thinking is True
        assert len(workers) == 1 and workers[0].poll() == 0
    finally:
        for process in workers:
            mod.terminate_process_group(process)


@pytest.mark.parametrize("mode", ["success", "no_response", "stall_disconnect"])
@pytest.mark.skipif(os.name != "posix", reason="catalog process-group adapter is POSIX-only")
def test_real_sdk_initialize_wire_and_owned_descendant_cleanup(monkeypatch, tmp_path, mode):
    cli = tmp_path / "claude"
    shutil.copyfile(Path(__file__).parent / "fixtures/claude_catalog_cli.py", cli)
    cli.chmod(0o700)
    cli.with_suffix(".mode").write_text(mode)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "synthetic-api-key")
    monkeypatch.setenv("UNRELATED_APP_SECRET", "synthetic-secret")
    monkeypatch.setattr(mod, "require_reviewed_claude_agent_runtime", lambda: SimpleNamespace(cli_path=cli))
    real_popen = subprocess.Popen
    unrelated = real_popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
    workers, results, errors = [], [], []

    def offline_worker(command, **kwargs):
        assert command == [sys.executable, "-B", "-m", mod.__name__, "--worker"]
        # Substitute only runtime admission; the installed SDK and production
        # worker/transport run unchanged against an executable local fixture.
        code = ("from pathlib import Path; from types import SimpleNamespace; "
                "from src.auth_drivers import claude_model_discovery as m; "
                f"m.require_reviewed_claude_agent_runtime=lambda:SimpleNamespace(cli_path=Path({str(cli)!r})); "
                "m._worker_main()")
        process = real_popen([sys.executable, "-B", "-c", code], **kwargs)
        workers.append(process)
        return process

    monkeypatch.setattr(mod.subprocess, "Popen", offline_worker)

    def run():
        try:
            results.extend(mod.discover_candidates("fake-oauth", timeout_s=8 if mode == "success" else 3))
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(timeout=15)
    try:
        assert not thread.is_alive(), "outer deadline: SDK discovery/cleanup did not terminate"
        if mode == "success":
            assert errors == []
            assert [row.id for row in results] == ["claude-haiku-5-5"]
            assert results[0].source == "sdk_candidate"
        else:
            assert results == []
            assert len(errors) == 1 and isinstance(errors[0], mod.ClaudeCatalogError)
            assert errors[0].code == "timeout"
        records = [json.loads(line) for line in cli.with_suffix(".jsonl").read_text().splitlines()]
        start = records[0]
        assert start["kind"] == "start"
        assert start["synthetic_oauth"] and start["api_key_absent"] and start["other_secret_absent"]
        assert start["cwd"] == start["config"] and not Path(start["cwd"]).exists()
        argv = start["argv"]
        assert argv[argv.index("--tools") + 1] == ""
        assert "--setting-sources=" in argv
        assert argv[argv.index("--permission-mode") + 1] == "dontAsk"
        assert "--strict-mcp-config" in argv
        requests = [row for row in records if row["kind"] == "request"]
        assert len(requests) == 1
        assert requests[0]["type"] == "control_request" and requests[0]["request"]["subtype"] == "initialize"
        assert not requests[0]["request"].get("mcpServers")
        if mode == "stall_disconnect":
            assert any(row["kind"] == "eof" for row in records)
        assert len(workers) == 1 and workers[0].poll() is not None
        for pid in (start["pid"], start["child_pid"]):
            with pytest.raises(ProcessLookupError):
                os.kill(pid, 0)
        assert unrelated.poll() is None
    finally:
        for process in workers:
            mod.terminate_process_group(process)
        mod.terminate_process_group(unrelated)
        thread.join(timeout=2)
