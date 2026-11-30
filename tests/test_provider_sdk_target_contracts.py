"""Target SDK consumption contracts, without provider or account access."""

import asyncio
import json

from agents import Agent, ModelSettings, Runner, RunConfig, function_tool
from agents.models.openai_responses import OpenAIResponsesModel
from openai import AsyncOpenAI
import httpx


def test_agents_native_inline_compaction_survives_a_tool_round():
    calls = []

    def reply(request):
        body = json.loads(request.content)
        calls.append((request, body))
        number = len(calls)
        assert request.url.path == "/v1/responses"
        assert body["context_management"] == [{"type": "compaction", "compact_threshold": 600000}]
        output = ([{"type": "compaction", "id": "cmp_inline", "encrypted_content": "synthetic-opaque"},
                   {"type": "function_call", "id": "fc_inline", "call_id": "call_inline",
                    "name": "synthetic_read", "arguments": "{}", "status": "completed"}]
                  if number == 1 else [{"type": "message", "id": "msg_done", "role": "assistant",
                    "status": "completed", "content": [{"type": "output_text", "text": "Done", "annotations": []}]}])
        return httpx.Response(200, json={"id": f"resp_{number}", "object": "response", "created_at": 1,
            "model": "gpt-6.1-sol", "status": "completed", "output": output,
            "usage": {"input_tokens": 100, "output_tokens": 5, "total_tokens": 105,
                      "input_tokens_details": {"cached_tokens": 0},
                      "output_tokens_details": {"reasoning_tokens": 0}}})

    @function_tool
    def synthetic_read() -> str:
        return "Exact tool result"

    async def run():
        async with AsyncOpenAI(api_key="selected-synthetic", max_retries=0,
                http_client=httpx.AsyncClient(transport=httpx.MockTransport(reply))) as client:
            model = OpenAIResponsesModel(model="gpt-6.1-sol", openai_client=client)
            agent = Agent(name="Synthetic", model=model, tools=[synthetic_read],
                model_settings=ModelSettings(store=False,
                    context_management=[{"type": "compaction", "compact_threshold": 600000}]))
            result = await Runner.run(agent, "Question", auto_previous_response_id=False,
                                      run_config=RunConfig(tracing_disabled=True))
            assert result.final_output == "Done"
            assert result.context_wrapper.usage.input_tokens == 200
            assert len(result.raw_responses) == 2
            assert any(item.type == "compaction_item" for item in result.new_items)

    asyncio.run(run())
    assert len(calls) == 2
    for request, body in calls:
        assert request.headers.get_list("authorization") == ["Bearer selected-synthetic"]
        assert body["model"] == "gpt-6.1-sol" and body["store"] is False
        assert "previous_response_id" not in body
    final = calls[1][1]["input"]
    assert any(item.get("type") == "compaction" and item["encrypted_content"] == "synthetic-opaque"
               for item in final)
    assert any(item.get("type") == "function_call_output" and item["output"] == "Exact tool result"
               for item in final)
