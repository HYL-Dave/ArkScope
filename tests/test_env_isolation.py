"""The suite hides operator env files, not explicit synthetic test files."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path


_ROOT = Path(__file__).resolve().parents[1]


def test_operator_env_is_empty_before_collection_and_after_module_reload(tmp_path):
    probe = tmp_path / "test_collection_env_probe.py"
    probe.write_text(
        textwrap.dedent(
            """
            import importlib
            import io
            import os
            from pathlib import Path

            import pytest
            from dotenv import load_dotenv
            from src import env_keys
            from src.env_keys import read_env_file_values as previously_imported_reader
            from src.news_clients.finnhub import load_env

            # These checks run while pytest imports the module, before fixtures.
            for reload_module in (False, True):
                if reload_module:
                    importlib.reload(env_keys)
                assert env_keys.read_env_file_values() == {}
                assert previously_imported_reader() == {}
                assert env_keys.peek_env_file_value("ARKSCOPE_TEST_OPERATOR_KEY") is None
                env_keys.ensure_env_loaded()
                assert env_keys.keys_loaded_from_file() == frozenset()
                env_keys._loaded = False
                env_keys.ensure_env_loaded_excluding({"ARKSCOPE_TEST_EXCLUDED_KEY"})
                os.environ["ARKSCOPE_TEST_OPERATOR_KEY"] = "synthetic-app-value"
                assert env_keys.reload_var_from_file("ARKSCOPE_TEST_OPERATOR_KEY") is False
                assert "ARKSCOPE_TEST_OPERATOR_KEY" not in os.environ
                assert load_dotenv(env_keys.env_file_path()) is False
                assert load_env() == ""

            path = env_keys.env_file_path()
            alias = Path(__file__).with_name("operator-env-alias")
            alias.symlink_to(path)
            for file in (path, str(path), os.fsencode(path), "config/./.env", alias):
                with open(file, encoding="utf-8") as stream:
                    assert stream.read() == ""
                with io.open(file, "rb") as stream:
                    assert stream.read() == b""
            assert path.read_text(encoding="utf-8") == ""
            for opener in (open, io.open, Path.open):
                with pytest.raises(RuntimeError, match="operator env file"):
                    opener(path, "w")

            def test_collection_completed():
                pass
            """
        ),
        encoding="utf-8",
    )
    driver = textwrap.dedent(
        """
        import os
        from pathlib import Path
        import sys

        root = Path(sys.argv[1])
        operator_env = (root / "config" / ".env").resolve()

        def is_operator_env(file):
            try:
                return Path(os.fsdecode(file)).resolve() == operator_env
            except TypeError:
                return False

        # Pretend the operator file exists even in a clean worktree, but deny
        # every actual open before importing pytest or the suite's conftest.
        real_exists, real_is_file = Path.exists, Path.is_file
        Path.exists = lambda path: is_operator_env(path) or real_exists(path)
        Path.is_file = lambda path: is_operator_env(path) or real_is_file(path)

        def deny_operator_open(event, args):
            if event == "open" and is_operator_env(args[0]):
                raise AssertionError("operator env file must not be opened")

        sys.addaudithook(deny_operator_open)
        sys.path.insert(0, str(root))
        import pytest

        sys.exit(pytest.main([
            "--rootdir", str(root), "--confcutdir", str(root),
            "--collect-only", "-q", "-p", "no:cacheprovider",
            str(root / "tests" / "test_env_unquote.py"), sys.argv[2],
        ]))
        """
    )
    child = subprocess.run(
        [sys.executable, "-B", "-c", driver, str(_ROOT), str(probe)],
        cwd=_ROOT,
        env={
            "PATH": "/usr/bin:/bin",
            "HOME": str(tmp_path),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert child.returncode == 0, child.stdout + child.stderr
    assert "::test_collection_completed" in child.stdout


def test_synthetic_env_file_keeps_loader_and_reload_contracts(monkeypatch, tmp_path):
    from src import env_keys

    env_file = tmp_path / "config" / ".env"
    env_file.parent.mkdir()
    env_file.write_text(
        "ARKSCOPE_TEST_NEW_KEY='  synthetic-file  '\n"
        "ARKSCOPE_TEST_EXISTING_KEY=synthetic-file-shadow\n"
        "ARKSCOPE_TEST_EXCLUDED_KEY=synthetic-excluded\n"
        "EODHD_API_KEY=synthetic-eodhd\n"
        "MASSIVE_API_KEY=synthetic-massive\n"
        "POLYGON_API_KEY=synthetic-polygon\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(env_keys, "env_file_path", lambda: env_file)
    monkeypatch.setattr(env_keys, "_loaded", False)
    monkeypatch.setattr(env_keys, "_loaded_keys", set())
    for name in (
        "ARKSCOPE_TEST_NEW_KEY", "ARKSCOPE_TEST_EXCLUDED_KEY",
        "EODHD_API_KEY", "MASSIVE_API_KEY", "POLYGON_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ARKSCOPE_TEST_EXISTING_KEY", "synthetic-shell")

    assert env_keys.read_env_file_values()["EODHD_API_KEY"] == "synthetic-eodhd"
    assert env_keys.peek_env_file_value("EODHD_API_KEY") is None
    assert env_keys.peek_env_file_value("ARKSCOPE_TEST_NEW_KEY") == "synthetic-file"
    env_keys.ensure_env_loaded_excluding({"ARKSCOPE_TEST_EXCLUDED_KEY"})
    assert os.environ["ARKSCOPE_TEST_NEW_KEY"] == "synthetic-file"
    assert os.environ["ARKSCOPE_TEST_EXISTING_KEY"] == "synthetic-shell"
    assert "ARKSCOPE_TEST_EXCLUDED_KEY" not in os.environ
    for name in ("EODHD_API_KEY", "MASSIVE_API_KEY", "POLYGON_API_KEY"):
        assert name not in os.environ
        assert env_keys.reload_var_from_file(name) is False
    assert env_keys.keys_loaded_from_file() == frozenset({"ARKSCOPE_TEST_NEW_KEY"})

    env_file.write_text("ARKSCOPE_TEST_NEW_KEY=synthetic-reloaded\n", encoding="utf-8")
    env_keys.ensure_env_loaded()
    assert os.environ["ARKSCOPE_TEST_NEW_KEY"] == "synthetic-file"
    assert env_keys.reload_var_from_file("ARKSCOPE_TEST_NEW_KEY") is True
    assert os.environ["ARKSCOPE_TEST_NEW_KEY"] == "synthetic-reloaded"
    assert env_keys.discard_loaded_key("ARKSCOPE_TEST_EXISTING_KEY") is False
    assert env_keys.discard_loaded_key("ARKSCOPE_TEST_NEW_KEY") is True
    assert os.environ["ARKSCOPE_TEST_EXISTING_KEY"] == "synthetic-shell"
    assert env_keys.keys_loaded_from_file() == frozenset()
