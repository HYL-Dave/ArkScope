"""Current file-reader contracts, tested without using an operator's profile."""
from src.agents import config as agents
from src.monitor import engine
from src.tools.data_access import DataAccessLayer


def test_empty_workspace_has_no_watchlist_strategy_or_configured_agent_routes(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    dal = DataAccessLayer(base_path=tmp_path)
    assert dal.get_user_profile() == {}
    assert dal.get_watchlist().tickers == []
    assert dal.get_strategy_weights() == {}
    assert agents._load_user_profile() == {}
    assert engine._load_config() == {}
    assert not (tmp_path / "config/user_profile.yaml").exists()


def test_local_overrides_are_not_interchangeable_across_current_readers(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    config = tmp_path / "config"
    config.mkdir()
    (config / "user_profile.yaml").write_text("alerts: {left: 1, right: 2}\n", encoding="utf-8")
    override = config / "user_profile.local.yaml"
    override.write_text("alerts: {right: 3}\n", encoding="utf-8")
    monkeypatch.setenv("ARKSCOPE_PROFILE_DIR", str(config))
    assert DataAccessLayer(base_path=tmp_path).get_user_profile()["alerts"] == {"left": 1, "right": 2}
    assert agents._load_user_profile()["alerts"] == {"left": 1, "right": 3}
    assert engine._load_config()["alerts"] == {"right": 3}
