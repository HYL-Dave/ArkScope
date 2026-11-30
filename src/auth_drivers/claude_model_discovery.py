"""Bounded SDK initialization, never a prompt or account entitlement check."""
from __future__ import annotations

import asyncio
from contextlib import redirect_stdout
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient
from claude_agent_sdk._internal.transport.subprocess_cli import SubprocessCLITransport

from src.auth_drivers.claude_agent_sdk_runtime import (
    ClaudeAgentSdkRuntimeIncompatible,
    REVIEWED_DISALLOWED_TOOLS,
    build_claude_child_environment,
    discard_claude_sdk_stderr,
    require_reviewed_claude_agent_runtime,
)
from src.auth_drivers.codex_app_server_runtime import terminate_process_group
from src.model_capabilities import capability_for
from src.model_credentials import DiscoveredModel

_MODEL_ID = re.compile(r"claude-[a-z0-9]+(?:-[a-z0-9]+)+\Z")
_EFFORTS = ("low", "medium", "high", "xhigh", "max")
_ERRORS = frozenset({"discovery_unavailable", "protocol_incompatible", "protocol_resource_exhausted",
                     "timeout", "version_incompatible", "reauth_required", "provider_call_failed", "adapter_unavailable"})
_MAX_BYTES = 65536


class ClaudeCatalogError(RuntimeError):
    def __init__(self, code: str):
        self.code = code if code in _ERRORS else "provider_call_failed"
        super().__init__(self.code)


def parse_candidates(info: object) -> list[DiscoveredModel]:
    if not isinstance(info, dict) or "models" not in info:
        raise ClaudeCatalogError("discovery_unavailable")
    entries = info["models"]
    if not isinstance(entries, list):
        raise ClaudeCatalogError("protocol_incompatible")
    if not entries:
        raise ClaudeCatalogError("discovery_unavailable")
    if len(entries) > 64:
        raise ClaudeCatalogError("protocol_resource_exhausted")
    models: dict[str, DiscoveredModel] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise ClaudeCatalogError("protocol_incompatible")
        model_id = entry.get("resolvedModel")
        if not isinstance(model_id, str) or len(model_id) > 120 or not _MODEL_ID.fullmatch(model_id):
            raise ClaudeCatalogError("protocol_incompatible")
        efforts = entry.get("supportedEffortLevels")
        thinking = entry.get("supportsAdaptiveThinking")
        if efforts is not None and (not isinstance(efforts, list) or len(efforts) > 16
                                    or any(not isinstance(value, str) for value in efforts)):
            raise ClaudeCatalogError("protocol_incompatible")
        if thinking is not None and type(thinking) is not bool:
            raise ClaudeCatalogError("protocol_incompatible")
        capability = capability_for(model_id)
        model = DiscoveredModel(
            id=model_id, provider="anthropic", source="sdk_candidate",
            label=capability.label if capability is not None and capability.id == model_id else model_id,
            effort_options=[value for value in _EFFORTS if value in efforts] if efforts is not None else None,
            supports_adaptive_thinking=thinking,
        )
        if model_id in models and models[model_id] != model:
            raise ClaudeCatalogError("protocol_incompatible")
        models[model_id] = model
    return list(models.values())


class InitializeOnlyTransport(SubprocessCLITransport):
    async def write(self, data: str) -> None:
        for line in data.splitlines():
            if not line.strip():
                continue
            try:
                item = json.loads(line)
            except ValueError:
                raise ClaudeCatalogError("protocol_incompatible") from None
            if (not isinstance(item, dict) or item.get("type") != "control_request"
                    or not isinstance(item.get("request"), dict)
                    or item["request"].get("subtype") != "initialize"):
                raise ClaudeCatalogError("protocol_incompatible")
        await super().write(data)


async def initialize_candidates(token: str, directory: str, cli_path: Path) -> list[DiscoveredModel]:
    options = ClaudeAgentOptions(
        tools=[], allowed_tools=[], disallowed_tools=list(REVIEWED_DISALLOWED_TOOLS),
        setting_sources=[], mcp_servers={}, strict_mcp_config=True,
        verbatim_prompts=True, permission_mode="dontAsk",
        stderr=discard_claude_sdk_stderr, cli_path=str(cli_path), cwd=directory,
        env=build_claude_child_environment(token=token, config_dir=directory),
    )

    async def empty():
        return
        yield {}

    client = ClaudeSDKClient(options=options, transport=InitializeOnlyTransport(prompt=empty(), options=options))
    try:
        await client.connect()
        return parse_candidates(await client.get_server_info())
    finally:
        await client.disconnect()


def discover_candidates(token: str, *, timeout_s: float = 25.0) -> list[DiscoveredModel]:
    # A process deadline also bounds SDK cancellation/cleanup, not just its await.
    if os.name != "posix":
        raise ClaudeCatalogError("adapter_unavailable")
    try:
        require_reviewed_claude_agent_runtime()
    except ClaudeAgentSdkRuntimeIncompatible:
        raise ClaudeCatalogError("version_incompatible") from None
    if not isinstance(token, str) or not token or len(token) > 32768:
        raise ClaudeCatalogError("reauth_required")
    root = Path(__file__).resolve().parents[2]
    with tempfile.TemporaryDirectory(prefix="arkscope-claude-catalog-") as directory:
        environment = build_claude_child_environment(token="", config_dir=directory)
        environment = {key: value for key, value in environment.items() if value}
        environment["PYTHONPATH"] = str(root)
        process = subprocess.Popen(
            [sys.executable, "-B", "-m", __name__, "--worker"],
            cwd=directory, env=environment, start_new_session=True,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
        try:
            try:
                output, _ = process.communicate(json.dumps({"token": token}).encode(), timeout=timeout_s)
            except subprocess.TimeoutExpired:
                raise ClaudeCatalogError("timeout") from None
            if process.returncode != 0:
                raise ClaudeCatalogError("provider_call_failed")
            if len(output) > _MAX_BYTES:
                raise ClaudeCatalogError("protocol_resource_exhausted")
            try:
                payload = json.loads(output)
                if not isinstance(payload, dict):
                    raise ValueError
                if "error_code" in payload:
                    raise ClaudeCatalogError(payload["error_code"])
                # Re-validate the worker's bounded projection at the boundary.
                return parse_candidates(payload)
            except (ValueError, TypeError):
                raise ClaudeCatalogError("protocol_incompatible") from None
        finally:
            terminate_process_group(process)


def _worker_main() -> None:
    logging.disable(logging.CRITICAL)
    try:
        request = json.loads(sys.stdin.buffer.read(_MAX_BYTES))
        token = request["token"]
        if not isinstance(token, str) or not token or len(token) > 32768:
            raise ClaudeCatalogError("reauth_required")
        runtime = require_reviewed_claude_agent_runtime()
        with open(os.devnull, "w") as sink, redirect_stdout(sink):
            rows = asyncio.run(initialize_candidates(token, os.getcwd(), runtime.cli_path))
        result = {"models": [{"resolvedModel": row.id, "supportedEffortLevels": row.effort_options,
                              "supportsAdaptiveThinking": row.supports_adaptive_thinking} for row in rows]}
    except ClaudeCatalogError as exc:
        result = {"error_code": exc.code}
    except ClaudeAgentSdkRuntimeIncompatible:
        result = {"error_code": "version_incompatible"}
    except Exception as exc:
        result = {"error_code": "reauth_required" if getattr(exc, "api_error_status", None) == 401 else "provider_call_failed"}
    sys.stdout.write(json.dumps(result))


if __name__ == "__main__" and sys.argv[1:] == ["--worker"]:
    _worker_main()
