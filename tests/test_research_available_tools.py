"""Retiring a research tool removes every executable adapter, not archived tool names."""
import asyncio
import json

import pytest

from src.agents.anthropic_agent.tools import execute_tool, execute_tool_async, get_anthropic_tools
from src.agents.openai_agent.tools import create_openai_tools
from src.auth_drivers.chatgpt_oauth_driver import _RESEARCH_READONLY_TOOLS as chatgpt
from src.auth_drivers.claude_code_sdk_driver import _RESEARCH_READONLY_TOOLS as claude
from src.tools.registry import create_default_registry


RETIRED = {"get_sec_financial_facts", "read_sec_filing", "list_sec_filings"}


def test_filing_tools_absent_from_native_and_subscription_inventories():
    registry = set(create_default_registry().list_names())
    inventories = [registry, {t["name"] for t in get_anthropic_tools()},
                   {t.name.removeprefix("tool_") for t in create_openai_tools(None)}, claude, chatgpt]
    for names in inventories:
        assert RETIRED.isdisjoint(names)
        assert {"get_fundamentals_analysis", "compare_financial_sources", "get_sa_company_data"} <= names
    assert claude == chatgpt and len(claude) == 28
    assert len(registry) == 57 and len(registry - claude) == 29


@pytest.mark.parametrize("name", sorted(RETIRED))
def test_old_tool_name_cannot_dispatch_by_hand(name):
    assert create_default_registry().get(name) is None
    expected = {"error": "Unknown tool", "code": "invalid_value"}
    assert json.loads(execute_tool(name, {}, None)) == expected
    assert json.loads(asyncio.run(execute_tool_async(name, {}, None))) == expected
