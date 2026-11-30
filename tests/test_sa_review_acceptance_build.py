"""A synthetic checkout and renderer; no desktop or provider process is started."""

import json
import subprocess
import sys

import pytest

from tools.dev.sa_review_acceptance import launch


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    repo, session = tmp_path / "repo", tmp_path / "session"
    repo.mkdir()
    session.mkdir(mode=0o700)
    (session / "web/assets").mkdir(parents=True)
    app = repo / "apps/arkscope-web"
    app.mkdir(parents=True)
    (app / "vite.config.ts").write_text("reviewed config")
    monkeypatch.setattr(launch, "ROOT", repo)
    def git(*args):
        return subprocess.check_output(["git", "-c", "user.name=Test", "-c", "user.email=test@invalid",
            "-c", "commit.gpgSign=false", *args], cwd=repo, text=True).strip()
    git("init", "-q")
    git("add", ".")
    git("commit", "-qm", "Base")
    (session / "session.json").write_text(json.dumps(dict(kind="sa_acceptance_v1", session=str(session), project=str(repo))))
    (session / "conversion-result.json").write_text("{}")
    (session / "vite.config.ts").write_text("old config from init")
    calls = []
    def fake_run(target, argv, *, label, **_):
        calls.append(label)
        if label == "build":
            (target / "web/index.html").write_text('<script src="./assets/app.js"></script>')
            (target / "web/assets/app.js").write_text("reviewed renderer")
        if label == "desktop":
            (target / "desktop-status.json").write_text(json.dumps(dict(page_loaded=True, backend_healthy=True, can_write=True, can_spend=True)))
    monkeypatch.setattr(launch, "run", fake_run)
    monkeypatch.setattr(launch, "require_copy_identity", lambda *_: None)
    def invoke(action, commit=None):
        monkeypatch.setattr(sys, "argv", ["launch.py", action, "--session", str(session)] +
                            (["--reviewed-commit", commit] if commit is not None else []))
        launch.main()
    return repo, session, git, calls, invoke


@pytest.mark.parametrize("problem", ["missing", "previous_commit", "changed_asset", "missing_entry", "failed_rebuild"])
def test_app_refuses_an_unverified_build_before_starting_desktop(checkout, monkeypatch, problem):
    repo, session, git, calls, invoke = checkout
    if problem != "missing":
        invoke("build")
    if problem == "previous_commit":
        git("commit", "--allow-empty", "-qm", "Next")
    elif problem == "changed_asset":
        (session / "web/assets/app.js").write_text("stale renderer")
    elif problem == "missing_entry":
        (session / "web/index.html").unlink()
    elif problem == "failed_rebuild":
        fake_run = launch.run
        def fail_build(*args, **kwargs):
            if kwargs["label"] == "build":
                raise RuntimeError("failed build")
            return fake_run(*args, **kwargs)
        monkeypatch.setattr(launch, "run", fail_build)
        with pytest.raises(RuntimeError, match="failed build"):
            invoke("build")
    with pytest.raises(ValueError, match="acceptance_web_rebuild_required"):
        invoke("app", git("rev-parse", "HEAD"))
    assert "desktop" not in calls


def test_build_pins_clean_source_and_app_accepts_its_exact_output(checkout, monkeypatch):
    repo, session, git, calls, invoke = checkout
    head = git("rev-parse", "HEAD")
    with pytest.raises(ValueError, match="acceptance_reviewed_clean_commit_required"):
        invoke("build", "0" * 40)
    assert not calls
    invoke("build")
    assert (session / "vite.config.ts").read_text() == (repo / "apps/arkscope-web/vite.config.ts").read_text()
    invoke("app", head)
    assert calls == ["build", "desktop"]
    fake_run = launch.run
    def change_during_build(*args, **kwargs):
        fake_run(*args, **kwargs)
        (repo / "source-changed").touch()
    monkeypatch.setattr(launch, "run", change_during_build)
    with pytest.raises(ValueError, match="acceptance_reviewed_clean_commit_required"):
        invoke("build", head)
    (repo / "source-changed").unlink()
    with pytest.raises(ValueError, match="acceptance_web_rebuild_required"):
        invoke("app", head)
    assert calls.count("desktop") == 1
