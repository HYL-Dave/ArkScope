"""Private owner tests: every write is beneath an explicit disposable root."""

from concurrent.futures import ThreadPoolExecutor
import ctypes
import errno
import hashlib
import importlib
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import threading
import time

import pytest


def api():
    assert importlib.util.find_spec("src.sa.article_review_assets"), "missing private asset owner"
    return importlib.import_module("src.sa.article_review_assets")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def git(root, *args):
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_CONFIG_COUNT="2", GIT_CONFIG_KEY_0="filter.git-crypt.clean",
               GIT_CONFIG_VALUE_0="cat", GIT_CONFIG_KEY_1="filter.git-crypt.smudge",
               GIT_CONFIG_VALUE_1="cat")
    return subprocess.run(["git", "-C", str(root), *args], env=env,
                          check=True, capture_output=True, timeout=15)


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "installed-project"
    root.mkdir()
    git(root, "init", "--quiet", "--template=")
    (root / ".gitignore").write_text("/data/\n/private/\n", encoding="ascii")
    monkeypatch.delenv("ARKSCOPE_ARTICLE_REVIEW_DIR", raising=False)
    return root


def owner(project, profile="p", override=None):
    module = api()
    root = module.resolve_review_root(profile_id=profile, project_root=project, override=override)
    return module.ReviewAssets(root, profile), root


def assert_publication_invalidated(store):
    operations = [store.assert_usable, lambda: store.put_blob(b"later"),
                  lambda: store.put_blob_before(b"later", deadline=time.monotonic() + 2),
                  lambda: store.read_blob(sha(b"retained")),
                  lambda: store.write_batch_json("batch", "manifest.json", {}),
                  lambda: store.read_batch_json("batch", "manifest.json")]
    for operation in operations:
        with pytest.raises(api().ReviewAssetError, match="review_owner_unusable"):
            operation()


@pytest.fixture
def publication_subreaper():
    # Only this fixture adopts the worker's helper, so RED/mutation runs reap it.
    libc = ctypes.CDLL(None, use_errno=True)
    previous = ctypes.c_int()
    assert libc.prctl(37, ctypes.byref(previous), 0, 0, 0) == 0  # PR_GET_CHILD_SUBREAPER
    assert libc.prctl(36, 1, 0, 0, 0) == 0  # PR_SET_CHILD_SUBREAPER
    try:
        yield
    finally:
        assert libc.prctl(36, previous.value, 0, 0, 0) == 0


@pytest.mark.parametrize("policy", [signal.SIG_IGN, lambda *_: None], ids=["ignored", "handler"])
def test_publication_worker_rejects_ambient_reapers(project, monkeypatch, policy):
    module = api()
    store, root = owner(project)

    def forbidden_fork():
        pytest.fail("publication forked without exclusive child-reaping ownership")

    monkeypatch.setattr(os, "fork", forbidden_fork)
    previous = signal.signal(signal.SIGCHLD, policy)
    try:
        with pytest.raises(module.ReviewAssetError, match="review_secure_io_unavailable"):
            store.put_blob_before(b"retained", deadline=time.monotonic() + 2)
    finally:
        signal.signal(signal.SIGCHLD, previous)
    assert_publication_invalidated(store)


def test_publication_worker_does_not_signal_lost_child(project, monkeypatch):
    module = api()
    store, root = owner(project)
    original_waitid, original_waitpid = os.waitid, os.waitpid
    stolen = []

    def externally_reaped(kind, pid, options):
        assert kind == os.P_PID
        original_waitpid(pid, 0)
        stolen.append(pid)
        return original_waitid(kind, pid, options)

    def forbidden_signal(*args):
        pytest.fail("publication signaled after losing its PID reservation")

    monkeypatch.setattr(os, "waitid", externally_reaped)
    monkeypatch.setattr(os, "killpg", forbidden_signal)
    monkeypatch.setattr(os, "kill", forbidden_signal)
    with pytest.raises(module.ReviewAssetError, match="review_publication_uncertain"):
        store.put_blob_before(b"retained", deadline=time.monotonic() + 2)
    assert len(stolen) == 1
    assert_publication_invalidated(store)


@pytest.mark.parametrize("ending", ["sigkill", "error", "success", "timeout"])
def test_publication_worker_cleans_group_before_reaping(
        project, tmp_path, monkeypatch, publication_subreaper, ending):
    module = api()
    store, root = owner(project)
    marker = tmp_path / "worker-family.json"
    original_binding, original_killpg = store._publication_binding, os.killpg
    cleanup_targets = []

    def with_live_helper(digest):
        receipt = original_binding(digest)
        reader, writer = os.pipe()
        helper = os.fork()
        if helper == 0:
            try:
                os.close(reader)
                os.write(writer, b"ready")
                os.close(writer)
                time.sleep(30)
            finally:
                os._exit(0)
        os.close(writer)
        assert os.read(reader, 5) == b"ready"
        os.close(reader)
        worker = os.getpid()
        assert os.getpgid(helper) == os.getpgid(worker) == worker
        marker.write_text(json.dumps([worker, helper]), encoding="ascii")
        if ending == "sigkill":
            os.kill(worker, signal.SIGKILL)
        if ending == "error":
            raise RuntimeError("fixture worker failed")
        if ending == "timeout":
            time.sleep(2)
        return receipt

    def checked_killpg(pgid, sig):
        assert pgid != os.getpgrp(), "must never signal the caller's process group"
        # A live or unreaped owned child reserves the numeric PID/PGID. Merely
        # retaining its old integer after waitpid would permit a reuse race.
        observed = os.waitid(os.P_PID, pgid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        assert observed is None or observed.si_pid == pgid
        assert os.getpgid(pgid) == pgid
        cleanup_targets.append(pgid)
        return original_killpg(pgid, sig)

    monkeypatch.setattr(store, "_publication_binding", with_live_helper)
    monkeypatch.setattr(os, "killpg", checked_killpg)
    try:
        started = time.monotonic()
        if ending == "success":
            assert store.put_blob_before(b"retained", deadline=started + 3) == sha(b"retained")
            assert store.read_blob(sha(b"retained")) == b"retained"
        else:
            expected = "review_publication_deadline" if ending == "timeout" else "review_publication_uncertain"
            with pytest.raises(module.ReviewAssetError, match=expected):
                store.put_blob_before(b"retained", deadline=started + (0.5 if ending == "timeout" else 3))
            assert_publication_invalidated(store)
        assert time.monotonic() - started < 1.5
        worker, helper = json.loads(marker.read_text())
        with pytest.raises(ChildProcessError):
            os.waitpid(worker, os.WNOHANG)
        until = time.monotonic() + 0.5
        terminated = None
        while terminated is None and time.monotonic() < until:
            terminated = os.waitid(os.P_PID, helper, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            if terminated is None:
                time.sleep(0.01)
        assert terminated is not None, "same-group helper survived worker completion"
        assert terminated.si_code == os.CLD_KILLED and terminated.si_status == signal.SIGKILL
        assert worker in cleanup_targets
    finally:
        if marker.exists():
            _, helper = json.loads(marker.read_text())
            state = os.waitid(os.P_PID, helper, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            if state is None:
                os.kill(helper, signal.SIGKILL)
            os.waitpid(helper, 0)
            with pytest.raises(ChildProcessError):
                os.waitpid(helper, os.WNOHANG)


@pytest.mark.parametrize("prebound", [False, True], ids=["unbound", "bound"])
def test_publication_handoff_pins_callers_actual_inode(project, prebound):
    store, root = owner(project)
    if prebound:
        store.put_blob(b"retained")
    assert hasattr(store, "put_blob_before"), "missing deadline-aware publication handoff"
    assert store.put_blob_before(b"retained", deadline=time.monotonic() + 3) == sha(b"retained")
    # A synchronous owner read here would itself bind, masking a lost handoff.
    assert (root / "blobs/sha256" / sha(b"retained")).read_bytes() == b"retained"
    root.rename(root.with_name("old-profile"))
    root.mkdir(mode=0o700)
    with pytest.raises(api().ReviewAssetError):
        store.put_blob_before(b"replacement", deadline=time.monotonic() + 3)
    assert not (root / "blobs").exists(), "caller forgot the child's pinned inode"
    assert_publication_invalidated(store)


@pytest.mark.parametrize("field", ["root", "profile_id", "device", "inode", "sha256", "proof", "extra"])
def test_publication_handoff_rejects_forged_receipts(project, monkeypatch, field):
    store, root = owner(project)
    assert hasattr(store, "_publication_binding"), "missing validated publication receipt"
    original = store._publication_binding

    def forged(digest):
        receipt = original(digest)
        receipt[field] = (receipt[field] + 1 if field in ("device", "inode")
                          else "0" * 64 if field in ("sha256", "proof") else "forged")
        return receipt

    monkeypatch.setattr(store, "_publication_binding", forged)
    with pytest.raises(api().ReviewAssetError):
        store.put_blob_before(b"retained", deadline=time.monotonic() + 3)
    assert_publication_invalidated(store)


def test_publication_handoff_rejects_other_owner_receipt(project):
    store, root = owner(project)
    digest = store.put_blob(b"retained")
    other = api().ReviewAssets(root, "p")
    assert hasattr(store, "_publication_binding"), "missing owner-specific publication receipt"
    receipt = store._publication_binding(digest)
    with pytest.raises(api().ReviewAssetError):
        other._accept_publication_binding(receipt, digest, deadline=time.monotonic() + 3)


def test_publication_handoff_rejects_root_replaced_before_acceptance(project, monkeypatch):
    store, root = owner(project)
    assert hasattr(store, "_accept_publication_binding"), "missing checked binding acceptance"
    original = store._accept_publication_binding

    def replaced(receipt, digest, *, deadline):
        root.rename(root.with_name("old-profile"))
        root.mkdir(mode=0o700)
        return original(receipt, digest, deadline=deadline)

    monkeypatch.setattr(store, "_accept_publication_binding", replaced)
    with pytest.raises(api().ReviewAssetError):
        store.put_blob_before(b"retained", deadline=time.monotonic() + 3)
    assert not (root / "blobs").exists()
    assert_publication_invalidated(store)


@pytest.mark.parametrize("prebound", [False, True], ids=["unbound", "bound"])
def test_publication_cancellation_never_rebinds_or_retries(project, tmp_path, monkeypatch, prebound):
    store, root = owner(project)
    if prebound:
        store.put_blob(b"retained")
    assert hasattr(store, "put_blob_before"), "missing cancellable publication"
    marker = tmp_path / "worker-pid"
    original = store.put_blob

    def stalled(data):
        digest = original(data)
        marker.write_text(str(os.getpid()), encoding="ascii")
        time.sleep(2)
        return digest

    monkeypatch.setattr(store, "put_blob", stalled)
    started = time.monotonic()
    with pytest.raises(api().ReviewAssetError):
        store.put_blob_before(b"retained", deadline=started + 0.5)
    assert time.monotonic() - started < 1.2
    pid = int(marker.read_text())
    with pytest.raises(ChildProcessError):
        os.waitpid(pid, os.WNOHANG)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    monkeypatch.setattr(store, "put_blob", original)
    assert_publication_invalidated(store)


def test_publication_handoff_validation_is_also_cancellable(project, tmp_path, monkeypatch):
    module = api()
    store, root = owner(project)
    assert hasattr(store, "_publication_binding"), "missing bounded binding validation"
    ready, marker = tmp_path / "receipt-ready", tmp_path / "validation-pid"
    original_binding, original_validate = store._publication_binding, module._validate_root

    def binding(digest):
        receipt = original_binding(digest)
        ready.write_text("ready", encoding="ascii")
        return receipt

    def validate(path):
        if ready.exists():
            marker.write_text(str(os.getpid()), encoding="ascii")
            time.sleep(2)
        return original_validate(path)

    monkeypatch.setattr(store, "_publication_binding", binding)
    monkeypatch.setattr(module, "_validate_root", validate)
    started = time.monotonic()
    with pytest.raises(module.ReviewAssetError):
        store.put_blob_before(b"retained", deadline=started + 0.5)
    assert time.monotonic() - started < 1.2
    pid = int(marker.read_text())
    with pytest.raises(ChildProcessError):
        os.waitpid(pid, os.WNOHANG)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    assert_publication_invalidated(store)


def test_root_is_project_bound_and_private(project, tmp_path, monkeypatch):
    module = api()
    shared = project / "data"
    shared.mkdir(mode=0o755)
    before = shared.stat().st_mode
    root = module.resolve_review_root(profile_id="p", project_root=project, override=None)
    assert root == shared / "article-review" / "p"
    assert not root.parent.exists()
    monkeypatch.chdir(tmp_path)
    assert module.resolve_review_root(profile_id="p", project_root=project, override=None) == root
    # Default installed project is tested by relocating the module's source anchor,
    # never by permitting a write to the real worktree's data directory.
    monkeypatch.setattr(module, "__file__", str(project / "src/sa/article_review_assets.py"))
    assert module.resolve_review_root(profile_id="p") == root
    base = tmp_path / "explicit-assets"
    monkeypatch.setenv("ARKSCOPE_ARTICLE_REVIEW_DIR", str(base))
    assert module.resolve_review_root(profile_id="p", project_root=project) == base / "p"
    assert module.resolve_review_root(profile_id="p", project_root=project,
                                      override=project / "private") == project / "private/p"
    store = module.ReviewAssets(root, "p")
    assert not root.exists(), "construction and resolution must not create directories"
    digest = store.put_blob(b"retained body")
    assert digest == sha(b"retained body")
    assert store.read_blob(digest) == b"retained body"
    assert shared.stat().st_mode == before
    for path in root.parent.rglob("*"):
        assert stat.S_IMODE(path.stat().st_mode) == (0o700 if path.is_dir() else 0o600)
    assert stat.S_IMODE(root.parent.stat().st_mode) == 0o700
    assert not base.exists()


@pytest.mark.parametrize("key", ["", ".", "..", "a/b", "a\\b", "-a", "_a", "a b", "a\n", "a" * 65, "\u00e9"])
def test_profile_ids_are_exact_opaque_keys(project, key):
    with pytest.raises(ValueError):
        api().resolve_review_root(profile_id=key, project_root=project, override=None)
    assert not (project / "data").exists()


@pytest.mark.parametrize("key", ["a", "A_9-z", "a" * 64])
def test_valid_profile_ids(project, key):
    store, root = owner(project, key)
    assert root.name == key
    assert store.read_blob(store.put_blob(b"a")) == b"a"


@pytest.mark.parametrize("digest", ["../a", "A" * 64, "g" * 64, "a" * 63, "a" * 65, "a" * 64 + "\n"])
def test_digest_is_not_a_path(project, digest):
    store, root = owner(project)
    with pytest.raises(ValueError):
        store.read_blob(digest)
    assert not root.exists()


def test_missing_reads_and_invalid_writes_do_not_create(project):
    store, root = owner(project)
    with pytest.raises(FileNotFoundError):
        store.read_blob("a" * 64)
    with pytest.raises((TypeError, ValueError)):
        store.put_blob("not bytes")
    assert not root.exists()


def test_symlink_swap_and_tracked_destinations_fail_closed(project, tmp_path, monkeypatch):
    module = api()
    outside = tmp_path / "outside"
    outside.mkdir(mode=0o700)
    (project / "private").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError):
        owner(project, override=project / "private")
    with pytest.raises(ValueError):
        owner(project, override=tmp_path / "missing/../outside")
    with pytest.raises(ValueError):
        owner(project, override=project / "unignored")
    tracked = project / "data/article-review/p/blobs/sha256/tracked"
    tracked.parent.mkdir(parents=True, mode=0o700)
    for directory in (project / "data/article-review", *tracked.parents[:3]):
        directory.chmod(0o700)
    tracked.write_bytes(b"not private")
    git(project, "add", "--force", "--", str(tracked))
    with pytest.raises(ValueError, match="review_git_destination_unsafe"):
        owner(project)
    # The constructor cannot bypass the resolver's Git checks.
    with pytest.raises(ValueError, match="review_git_destination_unsafe"):
        module.ReviewAssets(tracked.parents[2], "p")
    fresh = tmp_path / "fresh/p"
    store = module.ReviewAssets(fresh, "p")
    digest = store.put_blob(b"retained")
    real_open = os.open
    swapped = False

    def swap(name, flags, *args, **kwargs):
        nonlocal swapped
        if name == "sha256" and kwargs.get("dir_fd") is not None and not swapped:
            swapped = True
            (fresh / "blobs/sha256").rename(fresh / "blobs/original")
            (fresh / "blobs/sha256").symlink_to(outside, target_is_directory=True)
        return real_open(name, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", swap)
    with pytest.raises(ValueError):
        store.put_blob(b"new data")
    assert swapped
    assert list(outside.iterdir()) == []
    assert (fresh / "blobs/original" / digest).read_bytes() == b"retained"


@pytest.mark.parametrize("name", ["manifest.json", "authorization.json", "results.json"])
def test_batch_json_is_immutable_canonical_and_hash_verified(project, name):
    store, root = owner(project)
    value = {"z": [1, True, None], "a": "retained"}
    canonical = b'{"a":"retained","z":[1,true,null]}'
    digest = store.write_batch_json("batch-1", name, value)
    assert digest == sha(canonical)
    assert store.read_blob(digest) == canonical
    assert store.read_batch_json("batch-1", name) == value
    target = root / "batches/batch-1" / name
    before = target.stat()
    assert store.write_batch_json("batch-1", name, dict(reversed(list(value.items())))) == digest
    assert target.stat().st_ino == before.st_ino
    assert target.stat().st_mtime_ns == before.st_mtime_ns
    with pytest.raises(ValueError, match="review_immutable_conflict"):
        store.write_batch_json("batch-1", name, {"changed": True})
    assert store.read_batch_json("batch-1", name) == value
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert stat.S_IMODE(target.parent.stat().st_mode) == 0o700
    (root / "blobs/sha256" / digest).write_bytes(b'{"tampered":true}')
    fresh = api().ReviewAssets(root, "p")
    with pytest.raises(ValueError, match="review_integrity_failed"):
        fresh.read_batch_json("batch-1", name)


@pytest.mark.parametrize("name", ["manifest", "other.json", "../manifest.json", "/manifest.json",
                                       "manifest.json/child", "manifest.json\n", "a\\manifest.json"])
def test_batch_names_are_closed_before_any_io(project, name):
    store, root = owner(project)
    with pytest.raises(ValueError):
        store.write_batch_json("batch", name, {})
    with pytest.raises(ValueError):
        store.read_batch_json("batch", name)
    assert not root.exists()


@pytest.mark.parametrize("batch", ["../q", "", "a/b", "_invalid", "x" * 65])
def test_batch_ids_are_opaque_before_any_io(project, batch):
    store, root = owner(project)
    with pytest.raises(ValueError):
        store.write_batch_json(batch, "manifest.json", {})
    with pytest.raises(ValueError):
        store.read_batch_json(batch, "manifest.json")
    assert not root.exists()


@pytest.mark.parametrize("value", [[], {"x": float("nan")}, {"x": float("inf")},
                                  {"nested": [float("-inf")]}, {1: "coercion"}, {"tuple": (1, 2)}])
def test_batch_json_rejects_non_json_and_nan_without_creating(project, value):
    store, root = owner(project)
    with pytest.raises(ValueError):
        store.write_batch_json("batch", "manifest.json", value)
    assert not root.exists()


@pytest.mark.parametrize("raw", [b'{"x":NaN}', b'{"x":Infinity}', b'{"x":1e999}',
                                 b'{"x":1,"x":2}', b'[]', b'\xff'])
def test_batch_reads_reject_invalid_retained_json(project, raw):
    store, root = owner(project)
    store.write_batch_json("batch", "manifest.json", {})
    digest = store.put_blob(raw)
    pointer = root / "batches/batch/manifest.json"
    pointer.write_text(json.dumps({"version": 1, "sha256": digest}), encoding="ascii")
    with pytest.raises(ValueError, match="review_json_invalid"):
        store.read_batch_json("batch", "manifest.json")


@pytest.mark.parametrize("pointer", [{"version": 1, "sha256": "a" * 64, "extra": 1},
                                      {"version": True, "sha256": "a" * 64},
                                      {"version": 2, "sha256": "a" * 64},
                                      {"version": 1, "sha256": "../q"}])
def test_batch_pointer_is_closed_versioned_json(project, pointer):
    store, root = owner(project)
    store.write_batch_json("batch", "manifest.json", {})
    (root / "batches/batch/manifest.json").write_text(json.dumps(pointer), encoding="ascii")
    with pytest.raises(ValueError):
        store.read_batch_json("batch", "manifest.json")


def test_missing_batch_read_is_noncreating(project):
    store, root = owner(project)
    with pytest.raises(FileNotFoundError):
        store.read_batch_json("batch", "manifest.json")
    assert not root.exists()


def test_git_checks_are_repeated_for_reads_and_writes(project):
    store, root = owner(project)
    digest = store.put_blob(b"private")
    git(project, "add", "--force", "--", str(root / "blobs/sha256" / digest))
    with pytest.raises(ValueError, match="review_git_destination_unsafe"):
        store.read_blob(digest)
    with pytest.raises(ValueError, match="review_git_destination_unsafe"):
        store.put_blob(b"next")
    assert not (root / "blobs/sha256" / sha(b"next")).exists()


def test_git_leaf_unignore_and_corrupt_index_fail_closed(project):
    store, root = owner(project)
    digest = sha(b"not ignored")
    (project / ".gitignore").write_text(
        "/data/article-review/*\n!/data/article-review/p/\n/data/article-review/p/*\n"
        "!/data/article-review/p/blobs/\n/data/article-review/p/blobs/*\n"
        "!/data/article-review/p/blobs/sha256/\n/data/article-review/p/blobs/sha256/*\n"
        f"!/data/article-review/p/blobs/sha256/{digest}\n", encoding="ascii")
    with pytest.raises(ValueError, match="review_git_destination_unsafe"):
        store.put_blob(b"not ignored")
    assert not (root / "blobs/sha256" / digest).exists()
    (project / ".gitignore").write_text("/data/\n", encoding="ascii")
    (project / ".git/index").write_bytes(b"broken index")
    with pytest.raises(ValueError, match="review_git_validation_failed"):
        store.put_blob(b"private")


def test_digest_collision_never_replaces_existing_bytes(project, monkeypatch):
    store, root = owner(project)
    digest = store.put_blob(b"original")
    original = root / "blobs/sha256" / digest
    before = original.stat()
    real_sha = hashlib.sha256
    monkeypatch.setattr(api().hashlib, "sha256", lambda _: real_sha(b"original"))
    with pytest.raises(ValueError, match="review_immutable_conflict"):
        store.put_blob(b"collision")
    assert original.read_bytes() == b"original"
    assert original.stat().st_ino == before.st_ino


def test_publication_is_invisible_until_complete_and_cleans_failed_stage(project, monkeypatch):
    store, root = owner(project)
    real_fsync = os.fsync
    staged = threading.Event()
    release = threading.Event()
    data = b"complete bytes" * 10000
    digest = sha(data)

    def pause(fd):
        if stat.S_ISREG(os.fstat(fd).st_mode):
            staged.set()
            assert release.wait(timeout=10)
        return real_fsync(fd)

    monkeypatch.setattr(os, "fsync", pause)
    with ThreadPoolExecutor(max_workers=2) as pool:
        writer = pool.submit(store.put_blob, data)
        try:
            assert staged.wait(timeout=10)
            assert not (root / "blobs/sha256" / digest).exists()
            reader = pool.submit(api().ReviewAssets(root, "p").read_blob, digest)
        finally:
            release.set()
        assert writer.result(timeout=10) == digest
        assert reader.result(timeout=10) == data

    def fail(fd):
        if stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("synthetic write failure")
        return real_fsync(fd)

    monkeypatch.setattr(os, "fsync", fail)
    with pytest.raises(ValueError, match="review_io_failed"):
        store.put_blob(b"failure")
    assert list((root / "blobs/sha256").iterdir()) == [root / "blobs/sha256" / digest]


@pytest.mark.parametrize("fresh_owner", [False, True], ids=["same-owner", "fresh-owner"])
@pytest.mark.parametrize("kind", ["blob", "batch"])
def test_publication_durability_retry_recovers_failed_directory_fsync(project, monkeypatch, kind, fresh_owner):
    store, root = owner(project)
    store.put_blob(b"seed")
    store.write_batch_json("batch", "authorization.json", {"seed": True})
    data = b"new retained bytes" if kind == "blob" else b'{"retained":true}'
    digest = sha(data)
    target = root / "blobs/sha256" / digest if kind == "blob" else root / "batches/batch/manifest.json"
    directory = target.parent.stat()
    real_fsync = os.fsync
    blocked = True
    attempts = []
    completed = []

    def sync(fd):
        info = os.fstat(fd)
        matches = (info.st_dev, info.st_ino) == (directory.st_dev, directory.st_ino)
        if matches and target.exists():
            attempts.append((info.st_dev, info.st_ino))
            if blocked:
                raise OSError(errno.EIO, "injected publication durability failure")
        result = real_fsync(fd)
        if matches and target.exists():
            completed.append((info.st_dev, info.st_ino))
        return result

    def publish(assets):
        if kind == "blob":
            return assets.put_blob(data)
        return assets.write_batch_json("batch", "manifest.json", {"retained": True})

    monkeypatch.setattr(os, "fsync", sync)
    with pytest.raises(ValueError, match="^review_io_failed$"):
        publish(store)
    assert target.is_file(), "the injected failure must occur after immutable publication"
    before = target.stat()
    original = target.read_bytes()
    retry = api().ReviewAssets(root, "p") if fresh_owner else store
    with pytest.raises(ValueError, match="^review_io_failed$"):
        publish(retry)
    assert len(attempts) == 2
    assert completed == []
    blocked = False
    assert publish(retry) == digest
    assert len(attempts) == 3
    assert completed == [(directory.st_dev, directory.st_ino)]
    after = target.stat()
    assert (after.st_dev, after.st_ino, after.st_mtime_ns, after.st_nlink) == (
        before.st_dev, before.st_ino, before.st_mtime_ns, 1)
    assert target.read_bytes() == original
    assert retry.read_blob(digest) == data
    if kind == "batch":
        assert retry.read_batch_json("batch", "manifest.json") == {"retained": True}


@pytest.mark.parametrize("fresh_owner", [False, True], ids=["same-owner", "fresh-owner"])
@pytest.mark.parametrize("component", ["data", "article-review", "p", "blobs", "sha256", "batches", "batch"])
def test_parent_entry_durability_retry_recovers_failed_mkdir_fsync(project, monkeypatch, component, fresh_owner):
    store, root = owner(project)
    paths = {"data": project / "data", "article-review": root.parent, "p": root,
             "blobs": root / "blobs", "sha256": root / "blobs/sha256",
             "batches": root / "batches", "batch": root / "batches/batch"}
    child = paths[component]
    assert not child.exists()
    real_fsync = os.fsync
    blocked = True
    failures = []
    completed = []

    def sync(fd):
        info = os.fstat(fd)
        matches = False
        if child.exists():
            parent = child.parent.stat()
            matches = (info.st_dev, info.st_ino) == (parent.st_dev, parent.st_ino)
        if matches and blocked:
            failures.append((info.st_dev, info.st_ino))
            raise OSError(errno.EIO, "injected parent entry durability failure")
        result = real_fsync(fd)
        if matches:
            completed.append((info.st_dev, info.st_ino))
        return result

    def publish(assets):
        if component in {"batches", "batch"}:
            return assets.write_batch_json("batch", "manifest.json", {"retained": True})
        return assets.put_blob(b"retained")

    monkeypatch.setattr(os, "fsync", sync)
    with pytest.raises(ValueError, match="^review_io_failed$"):
        publish(store)
    assert child.is_dir(), "the injected failure must follow successful mkdir"
    before = child.stat()
    retry = api().ReviewAssets(root, "p") if fresh_owner else store
    with pytest.raises(ValueError, match="^review_io_failed$"):
        publish(retry)
    assert len(failures) == 2
    assert completed == []
    blocked = False
    digest = publish(retry)
    parent = child.parent.stat()
    assert (parent.st_dev, parent.st_ino) in completed
    after = child.stat()
    assert (after.st_dev, after.st_ino) == (before.st_dev, before.st_ino)
    expected = b'{"retained":true}' if component in {"batches", "batch"} else b"retained"
    assert digest == sha(expected)
    assert retry.read_blob(digest) == expected


def test_stage_replacement_fails_before_publication(project, tmp_path, monkeypatch):
    store, root = owner(project)
    outside = tmp_path / "outside"
    outside.write_bytes(b"replacement")
    outside.chmod(0o600)
    real_fsync = os.fsync
    swapped = False

    def swap(fd):
        nonlocal swapped
        if stat.S_ISREG(os.fstat(fd).st_mode) and not swapped:
            swapped = True
            temporary, = (root / "blobs/sha256").glob(".tmp-*")
            temporary.unlink()
            temporary.symlink_to(outside)
        return real_fsync(fd)

    monkeypatch.setattr(os, "fsync", swap)
    with pytest.raises(ValueError):
        store.put_blob(b"original")
    assert swapped
    assert not (root / "blobs/sha256" / sha(b"original")).exists()
    assert outside.read_bytes() == b"replacement"


def test_cross_profile_reads_and_root_rebinding_fail(project):
    store, root = owner(project)
    digest = store.put_blob(b"private p")
    other, other_root = owner(project, "q")
    with pytest.raises(FileNotFoundError):
        other.read_blob(digest)
    assert not other_root.exists()
    with pytest.raises(ValueError):
        api().ReviewAssets(root, "q")
    moved = root.with_name("moved")
    root.rename(moved)
    root.symlink_to(moved, target_is_directory=True)
    with pytest.raises(ValueError):
        store.read_blob(digest)


def test_bound_owner_does_not_recreate_removed_profile_root(project):
    store, root = owner(project)
    store.put_blob(b"private")
    root.rename(root.with_name("moved"))
    with pytest.raises(ValueError, match="review_profile_replaced"):
        store.put_blob(b"later")
    assert not root.exists(), "an established owner must never recreate its missing root"


def test_leaf_swap_never_opens_symlink_target(project, tmp_path, monkeypatch):
    store, root = owner(project)
    digest = store.put_blob(b"private")
    leaf = root / "blobs/sha256" / digest
    outside = tmp_path / "outside"
    outside.write_bytes(b"private")
    outside.chmod(0o600)
    real_open = os.open
    followed = []
    swapped = False

    def swap(name, flags, *args, **kwargs):
        nonlocal swapped
        if name == digest and kwargs.get("dir_fd") is not None and not swapped:
            swapped = True
            leaf.unlink()
            leaf.symlink_to(outside)
        fd = real_open(name, flags, *args, **kwargs)
        if name == digest:
            info = os.fstat(fd)
            followed.append((info.st_dev, info.st_ino))
        return fd

    monkeypatch.setattr(os, "open", swap)
    with pytest.raises(ValueError):
        store.read_blob(digest)
    assert swapped
    assert followed == [], "must reject before opening the outside file, not after reading it"


def test_batch_conflicting_concurrent_writers_have_one_winner(project):
    store, root = owner(project)
    barrier = threading.Barrier(2)

    def write(value):
        independent = api().ReviewAssets(root, "p")
        barrier.wait(timeout=10)
        try:
            return independent.write_batch_json("batch", "manifest.json", {"winner": value}), value
        except ValueError as error:
            assert str(error) == "review_immutable_conflict"
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(write, [1, 2]))
    winner, = [result for result in results if result is not None]
    digest, value = winner
    assert store.read_batch_json("batch", "manifest.json") == {"winner": value}
    assert json.loads(store.read_blob(digest)) == {"winner": value}


@pytest.mark.parametrize("attack", ["symlink", "hardlink"])
def test_batch_pointer_links_are_rejected(project, tmp_path, attack):
    store, root = owner(project)
    store.write_batch_json("batch", "manifest.json", {"private": True})
    leaf = root / "batches/batch/manifest.json"
    outside = tmp_path / "pointer"
    leaf.rename(outside)
    if attack == "symlink":
        leaf.symlink_to(outside)
    else:
        os.link(outside, leaf)
    with pytest.raises(ValueError, match="review_path_unsafe"):
        store.read_batch_json("batch", "manifest.json")
    with pytest.raises(ValueError, match="review_path_unsafe"):
        store.write_batch_json("batch", "manifest.json", {"private": True})


def test_cross_profile_batch_pointer_cannot_read_another_profiles_blob(project):
    store, root = owner(project)
    store.write_batch_json("batch", "manifest.json", {"private": "p"})
    other, other_root = owner(project, "q")
    other.write_batch_json("batch", "manifest.json", {"private": "q"})
    (other_root / "batches/batch/manifest.json").write_bytes(
        (root / "batches/batch/manifest.json").read_bytes())
    with pytest.raises(FileNotFoundError):
        other.read_batch_json("batch", "manifest.json")


def test_git_validation_ignores_inherited_repository_routing(project, tmp_path, monkeypatch):
    decoy = tmp_path / "decoy"
    decoy.mkdir()
    git(decoy, "init", "--quiet", "--template=")
    monkeypatch.setenv("GIT_DIR", str(decoy / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(decoy))
    monkeypatch.setenv("GIT_INDEX_FILE", str(decoy / ".git/index"))
    monkeypatch.setenv("GIT_GLOB_PATHSPECS", "1")
    store, root = owner(project)
    digest = store.put_blob(b"private")
    git(project, "add", "--force", "--", str(root / "blobs/sha256" / digest))
    with pytest.raises(ValueError, match="review_git_destination_unsafe"):
        store.read_blob(digest)


def test_override_in_another_worktree_still_requires_git_privacy(project, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    git(other, "init", "--quiet", "--template=")
    with pytest.raises(ValueError, match="review_git_destination_unsafe"):
        owner(project, override=other / "assets")
    assert not (other / "assets").exists()


def test_errors_do_not_leak_descriptors(project):
    store, root = owner(project)
    store.put_blob(b"private")
    before = len(os.listdir("/proc/self/fd"))
    for _ in range(3):
        with pytest.raises(FileNotFoundError):
            store.read_blob("a" * 64)
        assert store.read_blob(store.put_blob(b"private")) == b"private"
    assert len(os.listdir("/proc/self/fd")) == before


@pytest.mark.parametrize("attack", ["symlink", "hardlink", "fifo", "public-mode", "corrupt"])
def test_unsafe_or_corrupt_blobs_fail_on_read_and_duplicate_put(project, tmp_path, attack):
    store, root = owner(project)
    data = b"unchanged content"
    digest = store.put_blob(data)
    target = root / "blobs/sha256" / digest
    outside = tmp_path / "external"
    outside.write_bytes(data)
    outside.chmod(0o600)
    if attack in {"symlink", "hardlink", "fifo"}:
        target.unlink()
        if attack == "symlink":
            target.symlink_to(outside)
        elif attack == "hardlink":
            os.link(outside, target)
        else:
            os.mkfifo(target, 0o600)
    elif attack == "public-mode":
        target.chmod(0o644)
    else:
        target.write_bytes(b"tampered")
    with pytest.raises(ValueError):
        store.read_blob(digest)
    with pytest.raises(ValueError):
        store.put_blob(data)
    assert outside.read_bytes() == data


def test_private_directory_modes_are_not_silently_repaired(project):
    store, root = owner(project)
    digest = store.put_blob(b"x")
    root.chmod(0o755)
    with pytest.raises(ValueError):
        store.read_blob(digest)
    assert stat.S_IMODE(root.stat().st_mode) == 0o755


def test_existing_blob_is_immutable_and_concurrent_publication_is_complete(project):
    store, root = owner(project)
    data = b"complete retained bytes" * 10000
    barrier = threading.Barrier(4)

    def put(_):
        independent = api().ReviewAssets(root, "p")
        barrier.wait(timeout=10)
        digest = independent.put_blob(data)
        assert independent.read_blob(digest) == data
        return digest

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert set(pool.map(put, range(4))) == {sha(data)}
    target = root / "blobs/sha256" / sha(data)
    before = target.stat()
    assert store.put_blob(data) == sha(data)
    after = target.stat()
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)
    assert list(target.parent.iterdir()) == [target]


def test_swap_after_directory_open_is_detected(project, tmp_path, monkeypatch):
    store, root = owner(project)
    store.put_blob(b"existing")
    outside = tmp_path / "outside"
    outside.mkdir(mode=0o700)
    real_open = os.open
    swapped = False

    def swap(name, flags, *args, **kwargs):
        nonlocal swapped
        fd = real_open(name, flags, *args, **kwargs)
        if name == "sha256" and kwargs.get("dir_fd") is not None and not swapped:
            swapped = True
            (root / "blobs/sha256").rename(root / "blobs/old")
            (root / "blobs/sha256").symlink_to(outside, target_is_directory=True)
        return fd

    monkeypatch.setattr(os, "open", swap)
    with pytest.raises(ValueError):
        store.put_blob(b"new")
    assert swapped
    assert not (root / "blobs/old" / sha(b"new")).exists()
    assert list(outside.iterdir()) == []
