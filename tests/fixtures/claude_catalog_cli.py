#!/usr/bin/env python3
"""Offline SDK wire peer; never contacts a provider or executes a prompt."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

if "--version" in sys.argv or "-v" in sys.argv:
    print("2.1.323 (Claude Code)")
    raise SystemExit(0)

base = Path(__file__)
mode = base.with_suffix(".mode").read_text()


def record(value):
    with base.with_suffix(".jsonl").open("a") as output:
        output.write(json.dumps(value) + "\n")


child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])


def cleanup(*_):
    child.terminate()
    child.wait(timeout=2)
    raise SystemExit(0)


signal.signal(signal.SIGTERM, cleanup)
record({"kind": "start", "pid": os.getpid(), "child_pid": child.pid,
        "argv": sys.argv[1:], "cwd": os.getcwd(), "config": os.environ.get("CLAUDE_CONFIG_DIR"),
        "synthetic_oauth": os.environ.get("CLAUDE_CODE_OAUTH_TOKEN") == "fake-oauth",
        "api_key_absent": not os.environ.get("ANTHROPIC_API_KEY"),
        "other_secret_absent": not os.environ.get("UNRELATED_APP_SECRET")})
try:
    for line in sys.stdin:
        item = json.loads(line)
        record({"kind": "request", "type": item["type"], "request": item.get("request")})
        if item["type"] != "control_request" or item["request"]["subtype"] != "initialize":
            raise SystemExit(4)
        if mode == "no_response":
            time.sleep(60)
        print(json.dumps({"type": "control_response", "response": {
            "subtype": "success", "request_id": item["request_id"], "response": {"models": [{
                "value": "haiku", "resolvedModel": "claude-haiku-5-5",
                "supportedEffortLevels": ["low", "medium", "high", "xhigh", "max"],
                "supportsAdaptiveThinking": True,
            }]},
        }}), flush=True)
    record({"kind": "eof"})
    if mode == "stall_disconnect":
        time.sleep(60)
finally:
    cleanup()
