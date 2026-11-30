"""GC durability retries on disposable stores; no live cleanup authority."""

import ast
from datetime import timedelta
import errno
import inspect
import json
import os
import textwrap

import pytest

from src.sa import article_review_assets as assets_module
from src.sa.article_review_assets import ReviewAssetError, ReviewAssets
from src.sa.article_review_store import ReviewStore, _generation_checkpoint_id
from tests.test_sa_article_review_retention import AT, PROFILE, api, cache, case, expire


@pytest.fixture(autouse=True)
def missing_leaf_fsync_mutant(monkeypatch):
    """Opt-in process-only mutation, usable through the normal offline runner."""
    mode = os.environ.get("ARKSCOPE_TASK24_GC_MUTANT")
    if mode is None:
        return
    assert mode == "skip_missing_leaf_fsync"
    original = ReviewAssets.unlink_blob
    tree = ast.parse(textwrap.dedent(inspect.getsource(original)))
    changed = 0
    for handler in ast.walk(tree):
        if not (isinstance(handler, ast.ExceptHandler)
                and isinstance(handler.type, ast.Name) and handler.type.id == "FileNotFoundError"):
            continue
        for index, statement in enumerate(handler.body):
            if not (isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Call)):
                continue
            function = statement.value.func
            if (isinstance(function, ast.Attribute) and function.attr == "fsync"
                    and isinstance(function.value, ast.Name) and function.value.id == "os"):
                handler.body[index] = ast.copy_location(ast.Pass(), statement)
                changed += 1
    assert changed == 1, "expected exactly one missing-leaf fsync mutation site"
    namespace = dict(original.__globals__)
    exec(compile(tree, "<task24-gc-missing-leaf-fsync-mutant>", "exec"), namespace)
    monkeypatch.setattr(ReviewAssets, "unlink_blob", namespace[original.__name__])


@pytest.fixture
def gc_case(case):
    store = ReviewStore(case[0], case[2])
    _, _, body = cache(store)
    sha = body["digest"]
    at = AT + timedelta(days=30)
    plan = api().preview_review_expiry(case[1], now=at)
    # Approve just this object so faults cannot affect another candidate's fsync.
    plan = plan.model_copy(update={"objects": tuple(item for item in plan.objects if item.digest == sha)})
    assert plan.candidate_digests == (sha,)
    return store, sha, at, plan


def claim(conn, sha):
    state = conn.execute("SELECT state FROM sa_article_review_objects WHERE digest=?", (sha,)).fetchone()[0]
    raw = conn.execute("SELECT state_json FROM sa_article_review_checkpoints WHERE checkpoint_id=?",
                       (_generation_checkpoint_id(sha),)).fetchone()[0]
    return state, json.loads(raw)


def identity(info):
    return info.st_dev, info.st_ino


@pytest.mark.parametrize("fresh_owner", [False, True], ids=["same-owner", "fresh-owner"])
def test_gc_retry_recovers_failed_unlink_directory_fsync(case, gc_case, tmp_path, monkeypatch, fresh_owner):
    store, sha, at, plan = gc_case
    path = store.assets.root / "blobs" / "sha256" / sha
    directory = identity(path.parent.stat())
    other = store.assets.put_blob(b"unregistered fixture must survive")
    other_path = path.with_name(other)
    other_info = other_path.stat()
    outside = tmp_path / "outside"
    outside.write_bytes(b"outside fixture must survive")
    outside_info = outside.stat()
    real_unlink, real_fsync = os.unlink, os.fsync
    unlinks, attempts, completed = [], [], []
    blocked = True

    def unlink(name, *, dir_fd=None):
        result = real_unlink(name, dir_fd=dir_fd)
        if name == sha and dir_fd is not None and identity(os.fstat(dir_fd)) == directory:
            unlinks.append(directory)
        return result

    def sync(fd):
        if identity(os.fstat(fd)) != directory:
            return real_fsync(fd)
        assert not path.exists(), "the durability fault must follow successful unlink"
        attempts.append(directory)
        if blocked:
            raise OSError(errno.EIO, "injected unlink durability failure")
        result = real_fsync(fd)
        completed.append(directory)
        return result

    monkeypatch.setattr(os, "unlink", unlink)
    monkeypatch.setattr(os, "fsync", sync)
    first = expire(store, case[1], at, plan=plan)
    assert first["errors"] == {sha: "review_gc_unlink_failed"}
    assert first["deleted"] == ()
    assert not path.exists()
    state, pending = claim(case[1], sha)
    assert state == "expired"
    assert pending["unlinked"] is False
    assert unlinks == [directory]
    assert attempts == [directory]
    assert completed == []

    retry = ReviewStore(case[0], ReviewAssets(store.assets.root, PROFILE)) if fresh_owner else store
    second = expire(retry, case[1], at, plan=plan)
    assert second["errors"] == {sha: "review_gc_unlink_failed"}
    assert second["deleted"] == ()
    assert claim(case[1], sha) == ("expired", pending)
    assert attempts == [directory, directory]
    assert completed == []

    blocked = False
    third = expire(retry, case[1], at, plan=plan)
    assert third["errors"] == {}
    assert third["deleted"] == (sha,)
    assert claim(case[1], sha) == ("missing", dict(pending, unlinked=True))
    assert attempts == [directory] * 3
    assert completed == [directory]
    assert retry.assets.unlink_blob(sha) is False
    assert attempts == [directory] * 4
    assert completed == [directory] * 2
    assert unlinks == [directory]
    assert not path.exists()
    assert other_path.stat() == other_info
    assert other_path.read_bytes() == b"unregistered fixture must survive"
    assert outside.stat() == outside_info
    assert outside.read_bytes() == b"outside fixture must survive"


def test_gc_missing_blob_directory_keeps_claim_pending(case, gc_case, tmp_path):
    store, sha, at, plan = gc_case
    directory = store.assets.root / "blobs" / "sha256"
    detached = tmp_path / "detached-blobs"
    directory.rename(detached)
    before = (detached / sha).stat()
    report = expire(store, case[1], at, plan=plan)
    assert report["errors"] == {sha: "review_gc_unlink_failed"}
    assert report["deleted"] == ()
    state, pending = claim(case[1], sha)
    assert state == "expired"
    assert pending["unlinked"] is False
    assert not directory.exists()
    assert (detached / sha).stat() == before
    assert (detached / sha).read_bytes() == b"retained body"


@pytest.mark.parametrize("component", ["sha256", "blobs", "root"])
@pytest.mark.parametrize("fresh_owner", [False, True], ids=["same-owner", "fresh-owner"])
def test_absent_leaf_requires_existing_directory(case, tmp_path, component, fresh_owner):
    assets = case[2]
    sha = assets.put_blob(b"removed fixture")
    path = assets.root / "blobs" / "sha256" / sha
    path.unlink()
    directory = {"sha256": path.parent, "blobs": path.parent.parent, "root": assets.root}[component]
    detached = tmp_path / "detached-directory"
    directory.rename(detached)
    retry = ReviewAssets(assets.root, PROFILE) if fresh_owner else assets
    with pytest.raises((ReviewAssetError, OSError)):
        retry.unlink_blob(sha)
    assert not directory.exists()
    assert detached.is_dir()


@pytest.mark.parametrize("damage", ["symlink", "public"])
def test_absent_leaf_rejects_untrusted_directory(case, tmp_path, damage):
    assets = case[2]
    sha = assets.put_blob(b"removed fixture")
    path = assets.root / "blobs" / "sha256" / sha
    path.unlink()
    outside = tmp_path / "outside"
    outside.mkdir(mode=0o700)
    sentinel = outside / sha
    sentinel.write_bytes(b"outside fixture")
    sentinel.chmod(0o600)
    before = sentinel.stat()
    if damage == "symlink":
        path.parent.rename(tmp_path / "detached-directory")
        path.parent.symlink_to(outside, target_is_directory=True)
    else:
        path.parent.chmod(0o755)
    with pytest.raises(ReviewAssetError, match="^review_path_unsafe$"):
        assets.unlink_blob(sha)
    assert sentinel.stat() == before
    assert sentinel.read_bytes() == b"outside fixture"


@pytest.mark.parametrize("damage", ["missing", "replaced"])
def test_absent_leaf_revalidates_chain_after_successful_fsync(case, tmp_path, monkeypatch, damage):
    assets = case[2]
    sha = assets.put_blob(b"removed fixture")
    path = assets.root / "blobs" / "sha256" / sha
    path.unlink()
    directory = identity(path.parent.stat())
    detached = tmp_path / "detached-directory"
    real_fsync = os.fsync
    completed = []

    def sync(fd):
        result = real_fsync(fd)
        if identity(os.fstat(fd)) == directory:
            completed.append(directory)
            path.parent.rename(detached)
            if damage == "replaced":
                path.parent.mkdir(mode=0o700)
        return result

    monkeypatch.setattr(os, "fsync", sync)
    with pytest.raises((ReviewAssetError, OSError)):
        assets.unlink_blob(sha)
    assert completed == [directory]
    assert identity(detached.stat()) == directory
    assert not path.exists()


@pytest.mark.parametrize("boundary", ["root", "git", "read", "fsync"])
def test_unlink_propagates_unrelated_missing_errors(case, monkeypatch, boundary):
    assets = case[2]
    sha = assets.put_blob(b"fixture")
    path = assets.root / "blobs" / "sha256" / sha
    if boundary != "read":
        path.unlink()
    directory = identity(path.parent.stat())
    real_fsync = os.fsync
    completed = []

    def missing(*args, **kwargs):
        raise FileNotFoundError(errno.ENOENT, "injected non-leaf failure")

    def sync(fd):
        if boundary == "fsync" and identity(os.fstat(fd)) == directory:
            missing()
        result = real_fsync(fd)
        if identity(os.fstat(fd)) == directory:
            completed.append(directory)
        return result

    monkeypatch.setattr(os, "fsync", sync)
    if boundary == "root":
        monkeypatch.setattr(assets_module._Directories, "open", missing)
    elif boundary == "git":
        monkeypatch.setattr(assets_module, "_git", missing)
    elif boundary == "read":
        monkeypatch.setattr(assets, "_read", missing)
    with pytest.raises(FileNotFoundError, match="^review_asset_missing$"):
        assets.unlink_blob(sha)
    assert completed == []
    assert path.exists() is (boundary == "read")
