"""SDK-originated failures must release the owned synthetic subprocess."""

import asyncio
from types import SimpleNamespace

import anyio
import pytest

from src.auth_drivers import article_review_claude as claude
from src.sa.article_review_route import ReviewUnavailable
from tests import test_sa_article_review_output_transport_limits as limits
from tests.test_sa_article_review_output_transport_limits import assert_cli_closed, cli_peer


SDK_ERROR_PEER = r'''
import json
import os
from pathlib import Path
import sys

payload_path, capture_path, mode = sys.argv[1:4]
assert "--version" not in sys.argv
assert mode in {"malformed_message", "invalid_json"}
model = sys.argv[sys.argv.index("--model") + 1]
Path(capture_path).write_text(json.dumps(dict(argv=sys.argv[4:], env={key: os.environ.get(key)
    for key in ("CLAUDE_CODE_MAX_OUTPUT_TOKENS", "CLAUDE_CODE_MAX_RETRIES", "DISABLE_AUTO_COMPACT")})))

def emit(value):
    print(json.dumps(value, separators=(",", ":")), flush=True)

for line in sys.stdin:
    request = json.loads(line)
    if request["type"] == "control_request":
        assert request["request"]["subtype"] == "initialize"
        emit(dict(type="control_response", response=dict(subtype="success",
            request_id=request["request_id"], response={})))
        continue
    assert request["type"] == "user"
    if mode == "malformed_message":
        emit(dict(type="assistant", message=dict(model=model, content=[dict(type="text")]),
            parent_tool_use_id=None))
    else:
        print('{"type":', flush=True)
    sys.stdout.write("x" * (8 * 1048576))
    sys.stdout.flush()
'''


@pytest.fixture(autouse=True)
def _sdk_error_script(monkeypatch):
    # The imported peer still owns executable isolation and all admission stubs.
    monkeypatch.setattr(limits, "CLI_PEER", SDK_ERROR_PEER)


@pytest.mark.parametrize("mode", ["malformed_message", "invalid_json"])
def test_sdk_rejection_before_first_message_closes_backpressured_process(cli_peer, monkeypatch, mode):
    released_before_cleanup = []
    cleanup = claude._cleanup_owned

    async def observe_cleanup(**kwargs):
        released_before_cleanup.append(cli_peer.children[0]._process is None)
        return await cleanup(**kwargs)

    monkeypatch.setattr(claude, "_cleanup_owned", observe_cleanup)
    token = SimpleNamespace(access_token="synthetic-claude-token", refresh_token=None,
                            metadata={}, expires_at=None)
    binding = SimpleNamespace(provider="anthropic", auth_mode="claude_code_oauth", credential_id="fixture",
                              token_store=SimpleNamespace(load=lambda **kw: token))
    wire = dict(content=[dict(type="text", text="synthetic input")], system="fixture",
        response_schema=dict(type="object", properties=dict(value=dict(type="string")),
            required=["value"], additionalProperties=False))
    controls = dict(model="claude-sonnet-5-5", effort="high", max_output_tokens=128000,
                    max_budget_usd=10.0)

    async def scenario():
        try:
            with pytest.raises(ReviewUnavailable, match="^review_transport_failed$") as caught:
                await claude._multimodal_output(binding=binding, timeout_s=10,
                    max_output_bytes=1048576, admission=lambda **kw: (wire, controls),
                    transport=cli_peer.factory({"value": "unused"}, mode), test_only=False)
            assert released_before_cleanup == [True]
            assert caught.value.failure.cleanup_failed is None
            assert_cli_closed(cli_peer)
        finally:
            # Assert before teardown, then contain the leak even on the RED path.
            for child in cli_peer.children:
                process = getattr(child, "owned_process", None)
                if process is not None:
                    if process.returncode is None:
                        process.kill()
                    with anyio.fail_after(5):
                        await process.aclose()

    asyncio.run(scenario())
