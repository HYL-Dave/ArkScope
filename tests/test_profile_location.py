"""No operator configuration is available to these location/reader tests."""
import os
from pathlib import Path
import subprocess
import sys

import pytest
import yaml

from src.agents import config as agent
from src.monitor import engine
from src.tools.data_access import DataAccessLayer


@pytest.fixture
def layout(tmp_path, monkeypatch):
    from src import profile_paths

    root, home = tmp_path / "project", tmp_path / "home"
    config = root / "config"
    config.mkdir(parents=True)
    (config / "user_profile.defaults.yaml").write_bytes(b"{}\n")
    monkeypatch.setattr(profile_paths, "_ROOT", root)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("ARKSCOPE_PROFILE_DIR", raising=False)
    other = tmp_path / "wrong-cwd"
    (other / "config").mkdir(parents=True)
    (other / "config/user_profile.yaml").write_text("alerts: {wrong_cwd: true}")
    monkeypatch.chdir(other)
    return root, home / ".config/arkscope/profiles/default"


def populate(directory, label):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "user_profile.yaml").write_text(f"alerts: {{origin: {label}, base: 1}}\n")
    (directory / "user_profile.local.yaml").write_text("alerts: {local: 2}\nuntouched: yes\n")


def test_external_readers_and_writers_preserve_each_contract(layout):
    root, external = layout
    populate(root / "config", "old")
    populate(external, "external")
    before = {p: p.read_bytes() for p in (root / "config").iterdir()}
    assert DataAccessLayer().get_user_profile()["alerts"] == {"origin": "external", "base": 1}
    assert agent._load_user_profile()["alerts"] == {"origin": "external", "base": 1, "local": 2}
    assert engine._load_config()["alerts"] == {"local": 2}
    agent.save_local_override("llm_preferences", "sample", 3)
    assert yaml.safe_load((external / "user_profile.local.yaml").read_text())["llm_preferences"] == {"sample": 3}
    assert agent.clear_local_overrides("llm_preferences", "sample")
    assert yaml.safe_load((external / "user_profile.local.yaml").read_text()) == {"alerts": {"local": 2}, "untouched": True}
    assert {p: p.read_bytes() for p in before} == before


def test_explicit_dal_ignores_both_home_decoy_and_override(layout, tmp_path, monkeypatch):
    root, decoy = layout
    populate(decoy, "decoy")
    populate(root / "config", "explicit")
    monkeypatch.setenv("ARKSCOPE_PROFILE_DIR", str(tmp_path / "selected"))
    (tmp_path / "selected").mkdir()  # Incomplete ambient profile must not even be checked.
    assert DataAccessLayer(base_path=root).get_user_profile()["alerts"]["origin"] == "explicit"
    assert DataAccessLayer(base_path=tmp_path / "empty").get_user_profile() == {}
    assert not (tmp_path / "empty").exists()


def test_account_home_ignores_xdg_and_explicit_override_wins(layout, tmp_path, monkeypatch):
    root, home = layout
    populate(home, "home")
    xdg = tmp_path / "xdg"
    populate(xdg / "arkscope/profiles/default", "xdg")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    assert agent._load_user_profile()["alerts"]["origin"] == "home"
    chosen = tmp_path / "chosen"
    populate(chosen, "chosen")
    monkeypatch.setenv("ARKSCOPE_PROFILE_DIR", str(chosen))
    assert agent._load_user_profile()["alerts"]["origin"] == "chosen"
    agent.save_local_override("section", "sample", True)
    assert "section" not in (home / "user_profile.local.yaml").read_text()
    assert "section" not in (xdg / "arkscope/profiles/default/user_profile.local.yaml").read_text()
    assert not (root / "config/user_profile.local.yaml").exists()


@pytest.mark.parametrize("operation", ["dal", "agent", "monitor", "save", "clear"])
def test_existing_external_dir_missing_base_is_never_a_legacy_fallback(layout, operation):
    root, external = layout
    populate(root / "config", "old")
    external.mkdir(parents=True)
    local = external / "user_profile.local.yaml"
    local.write_text("keep: 5\n")
    calls = {"dal": DataAccessLayer().get_user_profile, "agent": agent._load_user_profile,
             "monitor": engine._load_config, "save": lambda: agent.save_local_override("a", "b", 1),
             "clear": lambda: agent.clear_local_overrides("a", "b")}
    with pytest.raises(FileNotFoundError, match="profile_base_missing"):
        calls[operation]()
    assert local.read_bytes() == b"keep: 5\n" and not (external / "user_profile.yaml").exists()


@pytest.mark.parametrize("leftovers", [(), ("user_profile.yaml",), ("user_profile.local.yaml",),
                                      ("user_profile.yaml", "user_profile.local.yaml")])
def test_only_neutral_defaults_are_used_until_first_external_save(layout, leftovers):
    root, external = layout
    repo = root / "config"
    for name in leftovers:
        (repo / name).write_text("prefs: {source: old-checkout}\n")
    before = {p: p.read_bytes() for p in repo.iterdir()}
    assert agent._load_user_profile() == {}
    assert DataAccessLayer().get_user_profile() == {} and engine._load_config() == {}
    assert not agent.clear_local_overrides("prefs", "none")
    assert not external.exists()
    agent.save_local_override("prefs", "chosen", 7)
    assert yaml.safe_load((external / "user_profile.yaml").read_text()) == {}
    assert agent._load_user_profile() == {"prefs": {"chosen": 7}}
    assert external.stat().st_mode & 0o077 == 0
    assert (external / "user_profile.local.yaml").stat().st_mode & 0o077 == 0
    assert (external / "user_profile.yaml").stat().st_mode & 0o077 == 0
    assert {p: p.read_bytes() for p in repo.iterdir()} == before


def test_external_missing_base_is_detected_even_after_successful_cached_read(layout):
    _, external = layout
    populate(external, "first")
    dal = DataAccessLayer()
    assert dal.get_user_profile()["alerts"]["origin"] == "first"
    agent.get_agent_config()
    (external / "user_profile.yaml").unlink()
    for read in (dal.get_user_profile, agent.get_agent_config):
        with pytest.raises(FileNotFoundError, match="profile_base_missing"):
            read()


def test_nonexistent_selected_directory_never_reads_ambient_profile(layout, tmp_path, monkeypatch):
    root, home = layout
    populate(root / "config", "legacy")
    populate(home, "home")
    chosen = tmp_path / "new-selection"
    monkeypatch.setenv("ARKSCOPE_PROFILE_DIR", str(chosen))
    assert agent._load_user_profile() == {} and not chosen.exists()
    agent.save_local_override("prefs", "choice", 1)
    assert agent._load_user_profile() == {"prefs": {"choice": 1}}
    assert (chosen / "user_profile.yaml").read_bytes() == b"{}\n"
    monkeypatch.setenv("ARKSCOPE_PROFILE_DIR", "relative")
    with pytest.raises(ValueError, match="absolute"):
        agent._load_user_profile()


def test_read_write_audit_rejects_ambient_home_and_out_of_bounds_writes(layout, tmp_path):
    root, external = layout
    selected = tmp_path / "selected"
    populate(root / "config", "explicit")
    populate(external, "decoy")
    populate(selected, "selected")
    script = """
import os, sys
from pathlib import Path
from src.agents import config as agent
from src.monitor import engine
from src.tools.data_access import DataAccessLayer
root, selected, decoy = map(Path, sys.argv[1:])
dal = DataAccessLayer(base_path=root)
def checked(event, args):
    if event == 'open' and not isinstance(args[0], int):
        p = Path(os.fsdecode(args[0])).absolute()
        if p == decoy or decoy in p.parents:
            raise AssertionError('ambient profile read')
        if args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC):
            assert selected in p.parents, ('write escaped selected directory', p)
    if event in ('os.mkdir', 'os.remove', 'os.rename', 'os.rmdir'):
        for path in args[:2] if event == 'os.rename' else args[:1]:
            p = Path(os.fsdecode(path)).absolute()
            assert p == selected or selected in p.parents, ('mutation escaped selected directory', p)
sys.addaudithook(checked)
assert dal.get_user_profile()['alerts']['origin'] == 'explicit'
assert agent._load_user_profile()['alerts']['origin'] == 'selected'
assert engine._load_config()['alerts'] == {'local': 2}
agent.save_local_override('extra', 'key', 5)
assert agent.clear_local_overrides('extra', 'key')
"""
    subprocess.run([sys.executable, "-B", "-c", script, str(root), str(selected), str(external)],
                   env={**os.environ, "ARKSCOPE_PROFILE_DIR": str(selected),
                        "PYTHONPATH": str(Path(__file__).resolve().parents[1])}, check=True)
