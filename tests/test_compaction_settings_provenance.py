"""Saved context errors affect Research only, without silently using defaults."""
import asyncio
from unittest.mock import patch

import pytest

from src.agents.config import get_agent_config
from src.research_errors import ResearchContextError, classify_research_failure


@pytest.mark.parametrize('value', [None, True, False])
def test_profile_preserves_compaction_setting_provenance(value):
    profile = {} if value is None else {'llm_preferences': {'server_compaction': value}}
    get_agent_config.cache_clear()
    try:
        with patch('src.agents.config._load_user_profile', return_value=profile):
            config = get_agent_config()
        assert ('server_compaction' in config.model_fields_set) is (value is not None)
        if value is True:
            with pytest.raises(ResearchContextError, match='research_compaction_unavailable'):
                config.provider_compaction_threshold('gpt-6-luna')
        else:
            assert config.provider_compaction_threshold('gpt-6-luna') is None
    finally:
        get_agent_config.cache_clear()


@pytest.mark.parametrize('value', [0, 1, -1, float('nan'), float('inf'), 'bad', None])
@pytest.mark.parametrize('provider', ['openai', 'anthropic'])
def test_bad_saved_ratio_loads_other_settings_but_research_stops(value, provider, monkeypatch):
    profile = {'context_management': {'threshold_ratio': value},
               'llm_preferences': {'max_tokens': 1234}}
    get_agent_config.cache_clear()
    try:
        with patch('src.agents.config._load_user_profile', return_value=profile):
            config = get_agent_config()
        assert config.max_tokens == 1234
        from importlib import import_module
        app = import_module(f'src.agents.{provider}_agent.agent')
        monkeypatch.setattr(app, 'get_agent_config', lambda: config)
        async def run():
            return [event async for event in app.run_query_stream('Synthetic', dal=object())]
        with pytest.raises(ResearchContextError, match='context_management.threshold_ratio') as error:
            asyncio.run(run())
        assert classify_research_failure(error.value).code == 'research_context_configuration_invalid'
    finally:
        get_agent_config.cache_clear()
