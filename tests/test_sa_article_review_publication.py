"""Fresh-interpreter publication: disposable bytes only, never image acquisition."""

from concurrent.futures import ThreadPoolExecutor
import ctypes
import fcntl
import hashlib
import hmac
import importlib
import json
import os
from pathlib import Path
import signal
import struct
import subprocess
import sys
import threading
import time

import pytest

from src.sa.article_review_assets import ReviewAssetError, ReviewAssets


def api():
    name = "src.sa.article_review_publication"
    assert importlib.util.find_spec(name), "missing typed fresh-interpreter publication"
    return importlib.import_module(name)


@pytest.fixture
def owner(tmp_path):
    return ReviewAssets(tmp_path / "private" / "p", "p")


def threaded(function, *args, **kwargs):
    with ThreadPoolExecutor(max_workers=1) as executor:
        return executor.submit(function, *args, **kwargs).result(timeout=8)


def assert_invalid(owner):
    for operation in (owner.assert_usable, lambda: owner.put_blob(b"later"),
                      lambda: owner.put_blob_before(b"later", deadline=time.monotonic() + 2),
                      lambda: owner.read_blob(hashlib.sha256(b"retained").hexdigest()),
                      lambda: owner.write_batch_json("batch", "manifest.json", {}),
                      lambda: owner.read_batch_json("batch", "manifest.json")):
        with pytest.raises(ReviewAssetError, match="^review_owner_unusable$"):
            operation()


@pytest.mark.parametrize("prebound", [False, True])
def test_threaded_receipt_preserves_existing_owner_mac_and_inode(owner, prebound, monkeypatch):
    module = api()
    original_fork = os.fork
    if prebound:
        owner.put_blob(b"retained")

    def forbidden(*args, **kwargs):
        pytest.fail("threaded publication executed Python after fork")

    monkeypatch.setattr(os, "fork", forbidden)
    payload = b"retained\0\xff" * 100_000
    digest = hashlib.sha256(payload).hexdigest()

    def publish():
        assert threading.active_count() > 1
        receipt = module.publication_receipt_before(owner, payload, deadline=time.monotonic() + 4)
        binding = receipt["device"], receipt["inode"]
        assert module.verify_binding_before(owner, binding, deadline=time.monotonic() + 4) == {"valid": True}
        return receipt

    receipt = threaded(publish)
    info = owner.root.stat()
    expected = {"schema_version": 1, "root": str(owner.root), "profile_id": "p",
                "device": info.st_dev, "inode": info.st_ino, "sha256": digest}
    proof = hmac.new(owner._publication_secret,
                     json.dumps(expected, sort_keys=True, separators=(",", ":")).encode(),
                     hashlib.sha256).hexdigest()
    assert receipt == dict(expected, proof=proof)
    assert (owner.root / "blobs" / "sha256" / digest).read_bytes() == payload
    monkeypatch.setattr(os, "fork", original_fork)
    owner._accept_publication_binding(receipt, digest, deadline=time.monotonic() + 4)
    assert owner._bound == (info.st_dev, info.st_ino)
    assert owner.read_blob(digest) == payload


@pytest.mark.parametrize("policy", [signal.SIG_IGN, lambda *_: None], ids=["ignored", "handler"])
def test_threaded_publication_rejects_ambient_reapers_before_spawn(owner, monkeypatch, policy):
    module = api()

    def forbidden(*args, **kwargs):
        pytest.fail("publication spawned with ambient SIGCHLD reaping")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    previous = signal.signal(signal.SIGCHLD, policy)
    try:
        with pytest.raises(ReviewAssetError, match="^review_secure_io_unavailable$"):
            threaded(module.publication_receipt_before, owner, b"retained", deadline=time.monotonic() + 2)
    finally:
        signal.signal(signal.SIGCHLD, previous)
    assert not owner.root.exists()
    assert_invalid(owner)


def test_exec_refuses_replaced_prebound_root_without_writing(owner):
    module = api()
    owner.put_blob(b"retained")
    owner.root.rename(owner.root.with_name("old-p"))
    owner.root.mkdir(mode=0o700)
    with pytest.raises(ReviewAssetError, match="^review_publication_uncertain$"):
        threaded(module.publication_receipt_before, owner, b"replacement", deadline=time.monotonic() + 3)
    assert not (owner.root / "blobs").exists()
    assert_invalid(owner)


def test_expired_deadline_never_spawns_and_disables_owner(owner, monkeypatch):
    module = api()

    def forbidden(*args, **kwargs):
        pytest.fail("expired publication spawned a worker")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    with pytest.raises(ReviewAssetError, match="^review_publication_deadline$"):
        threaded(module.publication_receipt_before, owner, b"retained", deadline=time.monotonic() - 1)
    assert not owner.root.exists()
    assert_invalid(owner)


def instrument_worker(monkeypatch, body):
    """Fault injection lives only in test interpreters, never in IPC commands."""
    module = api()
    root = Path(module.__file__).parents[2]
    original = subprocess.Popen
    workers = []
    script = (f"import sys\nsys.path.insert(0, {str(root)!r})\n"
              "import os, signal, time, json, subprocess\n"
              "from pathlib import Path\n"
              "from src.sa import article_review_assets as assets\n"
              "from src.sa import article_review_publication as publication\n" + body)

    def spawn(command, **kwargs):
        assert command == [sys.executable, "-I", str(Path(module.__file__).absolute()), "--worker"]
        assert kwargs["close_fds"] is True
        assert kwargs["start_new_session"] is True
        assert kwargs["stderr"] is subprocess.DEVNULL
        assert kwargs["env"] == {"LANG": "C", "LC_ALL": "C"}
        assert "preexec_fn" not in kwargs and "pass_fds" not in kwargs
        child = original([sys.executable, "-I", "-c", script], **kwargs)
        workers.append(child)
        return child

    monkeypatch.setattr(subprocess, "Popen", spawn)
    return workers


def assert_reaped(workers):
    assert workers
    for child in workers:
        with pytest.raises(ChildProcessError):
            os.waitpid(child.pid, os.WNOHANG)


def test_worker_receives_no_ambient_env_or_inheritable_descriptors(owner, monkeypatch, tmp_path):
    module = api()
    monkeypatch.setenv("PUBLICATION_TEST_PRIVATE_ENV", "must-not-travel")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "not-a-repository"))
    monkeypatch.setenv("ARKSCOPE_ARTICLE_REVIEW_DIR", str(tmp_path / "wrong-destination"))
    marker = tmp_path / "isolation.json"
    with (tmp_path / "inherited-fd").open("wb") as stream:
        fd = stream.fileno()
        os.set_inheritable(fd, True)
        info = os.fstat(fd)
        workers = instrument_worker(monkeypatch, f"""
try:
    info = os.fstat({fd})
    inherited = (info.st_dev, info.st_ino) == ({info.st_dev}, {info.st_ino})
except OSError:
    inherited = False
Path({str(marker)!r}).write_text(json.dumps({{
    "isolated": bool(sys.flags.isolated), "inherited_fd": inherited,
    "ambient": any(key in os.environ for key in
        ["PUBLICATION_TEST_PRIVATE_ENV", "PYTHONPATH", "GIT_DIR", "ARKSCOPE_ARTICLE_REVIEW_DIR"]),
}}))
publication._worker()
""")
        receipt = threaded(module.publication_receipt_before, owner, b"retained", deadline=time.monotonic() + 3)
    assert json.loads(marker.read_text()) == {"isolated": True, "inherited_fd": False, "ambient": False}
    assert receipt["root"] == str(owner.root)
    assert (owner.root / "blobs/sha256" / receipt["sha256"]).read_bytes() == b"retained"
    assert_reaped(workers)


def test_lost_child_is_never_signaled_or_retried(owner, monkeypatch):
    module = api()
    original_waitid, original_waitpid = os.waitid, os.waitpid
    stolen = []

    def reaped_elsewhere(kind, pid, options):
        status = original_waitid(kind, pid, options)
        if status is not None:
            original_waitpid(pid, 0)
            stolen.append(pid)
            return original_waitid(kind, pid, options)
        return status

    def forbidden_signal(*args):
        pytest.fail("signaled an externally reaped child")

    monkeypatch.setattr(os, "waitid", reaped_elsewhere)
    monkeypatch.setattr(os, "kill", forbidden_signal)
    monkeypatch.setattr(os, "killpg", forbidden_signal)
    with pytest.raises(ReviewAssetError, match="^review_publication_uncertain$"):
        threaded(module.publication_receipt_before, owner, b"retained", deadline=time.monotonic() + 3)
    assert len(stolen) == 1
    assert_invalid(owner)


def test_child_reaped_between_observation_and_cleanup_is_never_signaled(owner, monkeypatch):
    module = api()
    original_waitid, original_waitpid = os.waitid, os.waitpid
    exits = []

    def stolen_at_cleanup(kind, pid, options):
        status = original_waitid(kind, pid, options)
        if status is not None:
            exits.append(pid)
            if len(exits) == 2:
                original_waitpid(pid, 0)
                return original_waitid(kind, pid, options)
        return status

    def forbidden_signal(*args):
        pytest.fail("cleanup signaled after child ownership was lost")

    monkeypatch.setattr(os, "waitid", stolen_at_cleanup)
    monkeypatch.setattr(os, "kill", forbidden_signal)
    monkeypatch.setattr(os, "killpg", forbidden_signal)
    with pytest.raises(ReviewAssetError, match="^review_publication_uncertain$"):
        threaded(module.publication_receipt_before, owner, b"retained", deadline=time.monotonic() + 3)
    assert len(exits) == 2 and exits[0] == exits[1]
    assert_invalid(owner)


def test_no_parent_destination_filesystem_work_is_outside_worker_deadline(owner, monkeypatch):
    from src.sa import article_review_assets as assets
    module = api()

    def forbidden(*args, **kwargs):
        pytest.fail("parent did destination filesystem work outside isolation")

    monkeypatch.setattr(assets, "_validate_root", forbidden)
    monkeypatch.setattr(assets, "_git", forbidden)
    monkeypatch.setattr(owner, "put_blob", forbidden)
    receipt = threaded(module.publication_receipt_before, owner, b"retained", deadline=time.monotonic() + 3)
    binding = receipt["device"], receipt["inode"]
    assert threaded(module.verify_binding_before, owner, binding, deadline=time.monotonic() + 3) == {"valid": True}
    assert (owner.root / "blobs/sha256" / receipt["sha256"]).read_bytes() == b"retained"


@pytest.fixture
def subreaper():
    libc = ctypes.CDLL(None, use_errno=True)
    previous = ctypes.c_int()
    assert libc.prctl(37, ctypes.byref(previous), 0, 0, 0) == 0
    assert libc.prctl(36, 1, 0, 0, 0) == 0
    try:
        yield
    finally:
        assert libc.prctl(36, previous.value, 0, 0, 0) == 0


@pytest.mark.parametrize("ending", ["success", "error", "sigkill", "timeout"])
def test_worker_family_is_killed_before_direct_child_reap(owner, monkeypatch, tmp_path, subreaper, ending):
    module = api()
    marker = tmp_path / "worker-family.json"
    workers = instrument_worker(monkeypatch, f"""
original = assets.ReviewAssets._publication_binding
def binding(self, digest):
    receipt = original(self, digest)
    helper = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(30)"])
    Path({str(marker)!r}).write_text(json.dumps([os.getpid(), helper.pid]))
    if {ending!r} == "error":
        raise ValueError
    if {ending!r} == "sigkill":
        os.kill(os.getpid(), signal.SIGKILL)
    if {ending!r} == "timeout":
        time.sleep(30)
    return receipt
assets.ReviewAssets._publication_binding = binding
publication._worker()
""")
    original_killpg = os.killpg
    targets = []

    def kill_reserved_group(pid, sig):
        assert pid != os.getpgrp()
        observed = os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        assert observed is None or observed.si_pid == pid
        assert os.getpgid(pid) == pid
        targets.append(pid)
        return original_killpg(pid, sig)

    monkeypatch.setattr(os, "killpg", kill_reserved_group)
    try:
        started = time.monotonic()
        if ending == "success":
            receipt = threaded(module.publication_receipt_before, owner, b"retained", deadline=started + 3)
            assert receipt["sha256"] == hashlib.sha256(b"retained").hexdigest()
        else:
            code = "review_publication_deadline" if ending == "timeout" else "review_publication_uncertain"
            with pytest.raises(ReviewAssetError, match=f"^{code}$"):
                threaded(module.publication_receipt_before, owner, b"retained",
                         deadline=started + (0.6 if ending == "timeout" else 3))
            assert_invalid(owner)
        assert time.monotonic() - started < 1.5
        worker, helper = json.loads(marker.read_text())
        assert targets == [worker]
        assert_reaped(workers)
        until = time.monotonic() + 1
        while time.monotonic() < until:
            state = os.waitid(os.P_PID, helper, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            if state is not None:
                break
            time.sleep(0.01)
        assert state is not None, "same-group descendant survived completion"
        assert state.si_code == os.CLD_KILLED and state.si_status == signal.SIGKILL
    finally:
        if marker.exists():
            _, helper = json.loads(marker.read_text())
            if os.waitid(os.P_PID, helper, os.WEXITED | os.WNOHANG | os.WNOWAIT) is None:
                os.kill(helper, signal.SIGKILL)
            os.waitpid(helper, 0)


@pytest.mark.parametrize("boundary", ["stdin", "filesystem", "git", "fsync"])
def test_absolute_deadline_cancels_blocked_worker_boundaries(owner, monkeypatch, tmp_path, boundary):
    module = api()
    marker = tmp_path / "blocked"
    workers = instrument_worker(monkeypatch, f"""
def blocked(*args, **kwargs):
    Path({str(marker)!r}).touch()
    time.sleep(30)
if {boundary!r} == "stdin":
    sys.stdin.buffer.read(128)
    blocked()
elif {boundary!r} == "filesystem":
    assets._validate_root = blocked
elif {boundary!r} == "git":
    assets._git = blocked
else:
    os.fsync = blocked
publication._worker()
""")
    started = time.monotonic()
    with pytest.raises(ReviewAssetError, match="^review_publication_deadline$"):
        threaded(module.publication_receipt_before, owner, b"large-pipe-input" * 100_000,
                 deadline=started + 0.6)
    assert marker.exists(), "fault did not reach the intended blocking boundary"
    assert time.monotonic() - started < 1.5
    assert_reaped(workers)
    assert_invalid(owner)


def test_real_flock_contention_respects_absolute_deadline(owner):
    module = api()
    owner.put_blob(b"retained")
    fd = os.open(owner.root / "blobs/sha256", os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        started = time.monotonic()
        with pytest.raises(ReviewAssetError, match="^review_publication_deadline$"):
            threaded(module.publication_receipt_before, owner, b"next", deadline=started + 0.5)
        assert time.monotonic() - started < 1.2
        assert not (owner.root / "blobs/sha256" / hashlib.sha256(b"next").hexdigest()).exists()
        assert_invalid(owner)
    finally:
        os.close(fd)


@pytest.mark.parametrize("reply", [b"x" * 4097, b'{"valid":true,"valid":true}', b"not-json"])
def test_untrusted_replies_are_bounded_and_disable_owner(owner, monkeypatch, reply):
    module = api()
    workers = instrument_worker(monkeypatch, f"""
sys.stdin.buffer.read()
sys.stdout.buffer.write({reply!r})
sys.stdout.buffer.flush()
""")
    with pytest.raises(ReviewAssetError):
        threaded(module.publication_receipt_before, owner, b"retained", deadline=time.monotonic() + 3)
    assert_reaped(workers)
    assert_invalid(owner)


def test_output_flood_while_stdin_is_backpressured_never_deadlocks(owner, monkeypatch):
    module = api()
    workers = instrument_worker(monkeypatch, "os.write(1, b'x' * 100_000)\ntime.sleep(30)\n")
    started = time.monotonic()
    with pytest.raises(ReviewAssetError, match="^review_publication_uncertain$"):
        threaded(module.publication_receipt_before, owner, b"request" * 200_000, deadline=started + 3)
    assert time.monotonic() - started < 1.5
    assert_reaped(workers)
    assert_invalid(owner)


@pytest.mark.parametrize("reply", [b'{"valid":1}', b'{"valid":true,"extra":0}', b'{"valid":false}'])
def test_root_verification_requires_a_strict_true_response(owner, monkeypatch, reply):
    module = api()
    owner.put_blob(b"retained")
    workers = instrument_worker(monkeypatch, f"""
sys.stdin.buffer.read()
sys.stdout.buffer.write({reply!r})
sys.stdout.buffer.flush()
""")
    with pytest.raises(ReviewAssetError):
        threaded(module.verify_binding_before, owner, owner._bound, deadline=time.monotonic() + 3)
    assert_reaped(workers)
    assert_invalid(owner)


def test_no_diagnostics_or_retry_on_spawn_failure(owner, monkeypatch, capsys, caplog):
    module = api()
    attempts = []

    def failed(*args, **kwargs):
        attempts.append(1)
        raise OSError("private-payload-should-not-escape " + owner._publication_secret.hex())

    monkeypatch.setattr(subprocess, "Popen", failed)
    with pytest.raises(ReviewAssetError, match="^review_publication_uncertain$"):
        threaded(module.publication_receipt_before, owner, b"retained", deadline=time.monotonic() + 3)
    assert attempts == [1]
    assert capsys.readouterr() == ("", "")
    assert not caplog.records
    assert_invalid(owner)


def test_root_verification_is_itself_deadline_bounded(owner, monkeypatch, tmp_path):
    module = api()
    owner.put_blob(b"retained")
    marker = tmp_path / "verifying"
    workers = instrument_worker(monkeypatch, f"""
def blocked(*args, **kwargs):
    Path({str(marker)!r}).touch()
    time.sleep(30)
assets._validate_root = blocked
publication._worker()
""")
    started = time.monotonic()
    with pytest.raises(ReviewAssetError, match="^review_publication_deadline$"):
        threaded(module.verify_binding_before, owner, owner._bound, deadline=started + 0.6)
    assert marker.exists()
    assert time.monotonic() - started < 1.5
    assert_reaped(workers)
    assert_invalid(owner)


def test_binding_verification_cannot_restart_publication_deadline(owner, monkeypatch, tmp_path):
    module = api()
    deadlines = []
    exchange = module._exchange

    def observe_exchange(header, data, deadline):
        command = json.loads(header[4:])
        deadlines.append((command["operation"], command["deadline"], deadline))
        return exchange(header, data, deadline)

    monkeypatch.setattr(module, "_exchange", observe_exchange)
    ready, verifying = tmp_path / "receipt-ready", tmp_path / "verifying"
    workers = instrument_worker(monkeypatch, f"""
validate, binding = assets._validate_root, assets.ReviewAssets._publication_binding
def checked(path):
    if Path({str(ready)!r}).exists():
        Path({str(verifying)!r}).touch()
        time.sleep(30)
    return validate(path)
def signed(self, digest):
    result = binding(self, digest)
    time.sleep(0.2)
    Path({str(ready)!r}).touch()
    return result
assets._validate_root = checked
assets.ReviewAssets._publication_binding = signed
publication._worker()
""")
    # Both interpreters share this cutoff, including binding verification.
    deadline = time.monotonic() + 5
    receipt = threaded(module.publication_receipt_before, owner, b"retained", deadline=deadline)
    with pytest.raises(ReviewAssetError, match="^review_publication_deadline$"):
        threaded(module.verify_binding_before, owner, (receipt["device"], receipt["inode"]), deadline=deadline)
    returned = time.monotonic()
    assert verifying.exists()
    assert deadlines == [("publish", deadline, deadline), ("verify", deadline, deadline)]
    assert returned - deadline < 0.6
    assert len(workers) == 2
    assert_reaped(workers)
    assert_invalid(owner)


def test_root_replacement_between_receipt_and_verification_disables_owner(owner):
    module = api()
    receipt = threaded(module.publication_receipt_before, owner, b"retained", deadline=time.monotonic() + 3)
    owner.root.rename(owner.root.with_name("old-p"))
    owner.root.mkdir(mode=0o700)
    with pytest.raises(ReviewAssetError):
        threaded(module.verify_binding_before, owner, (receipt["device"], receipt["inode"]),
                 deadline=time.monotonic() + 3)
    assert not (owner.root / "blobs").exists()
    assert_invalid(owner)


def test_real_git_checks_reject_unignored_root_without_writing(owner, tmp_path):
    module = api()
    subprocess.run(["git", "init", "--quiet", "--template=", str(tmp_path)], check=True,
                   capture_output=True, env={"PATH": os.defpath, "GIT_CONFIG_GLOBAL": os.devnull,
                                             "GIT_CONFIG_NOSYSTEM": "1"}, timeout=5)
    with pytest.raises(ReviewAssetError):
        threaded(module.publication_receipt_before, owner, b"retained", deadline=time.monotonic() + 3)
    assert not owner.root.exists()
    assert_invalid(owner)


@pytest.mark.parametrize("mutation", ["operation", "extra", "schema", "size", "secret", "deadline",
                                      "identity", "truncated", "trailing", "header", "duplicate"])
def test_worker_rejects_invalid_frames_before_filesystem_writes(owner, mutation):
    module = api()
    command = {"schema_version": 1, "operation": "publish", "root": str(owner.root), "profile_id": "p",
               "expected": None, "secret": "ab" * 32, "size": 1, "deadline": time.monotonic() + 3}
    mutations = {"operation": ("operation", "eval"), "extra": ("callable", "os.system"),
                 "schema": ("schema_version", True), "size": ("size", 160_000_001),
                 "secret": ("secret", "not-hex"), "deadline": ("deadline", float("nan")),
                 "identity": ("expected", {"device": 1, "inode": True})}
    if mutation in mutations:
        key, value = mutations[mutation]
        command[key] = value
    header = json.dumps(command).encode()
    if mutation == "duplicate":
        header = header[:-1] + b',"size":1}'
    payload = struct.pack("!I", len(header)) + header + b"x"
    if mutation == "truncated":
        payload = payload[:-1]
    elif mutation == "trailing":
        payload += b"unframed"
    elif mutation == "header":
        payload = struct.pack("!I", 8193)
    result = subprocess.run([sys.executable, "-I", module.__file__, "--worker"], input=payload,
                            capture_output=True, env={"LANG": "C", "LC_ALL": "C"}, close_fds=True,
                            timeout=3, check=False)
    assert result.returncode != 0
    assert result.stdout == result.stderr == b""
    assert not owner.root.exists()


@pytest.mark.parametrize("prebound", [False, True])
@pytest.mark.parametrize("callsite", ["main-with-idle-thread", "worker-thread"])
def test_threaded_public_api_publishes_adopts_binding_and_never_rebinds(owner, monkeypatch, prebound, callsite):
    if prebound:
        owner.put_blob(b"retained")

    def forbidden_fork(*args):
        pytest.fail("threaded public API reached the callable/fork worker")

    monkeypatch.setattr(os, "fork", forbidden_fork)
    stop = threading.Event()
    idle = threading.Thread(target=stop.wait)
    idle.start()
    try:
        def publish(data):
            assert threading.active_count() > 1
            return owner.put_blob_before(data, deadline=time.monotonic() + 4)

        def invoke(data):
            return publish(data) if callsite == "main-with-idle-thread" else threaded(publish, data)

        digest = invoke(b"retained")
        info = owner.root.stat()
        assert digest == hashlib.sha256(b"retained").hexdigest()
        assert owner._bound == (info.st_dev, info.st_ino)
        blob = owner.root / "blobs/sha256" / digest
        inode = blob.stat().st_ino
        assert blob.read_bytes() == b"retained"
        assert invoke(b"retained") == digest
        assert blob.stat().st_ino == inode
        owner.root.rename(owner.root.with_name("old-p"))
        owner.root.mkdir(mode=0o700)
        with pytest.raises(ReviewAssetError):
            invoke(b"replacement")
        assert not (owner.root / "blobs").exists()
        assert_invalid(owner)
    finally:
        stop.set()
        idle.join(timeout=2)
        assert not idle.is_alive()


@pytest.mark.parametrize("field", ["root", "profile_id", "device", "inode", "sha256", "proof", "extra"])
def test_threaded_public_api_authenticates_receipts(owner, monkeypatch, field):
    workers = instrument_worker(monkeypatch, f"""
original = assets.ReviewAssets._publication_binding
def forged(self, digest):
    receipt = original(self, digest)
    field = {field!r}
    receipt[field] = (receipt[field] + 1 if field in ("device", "inode")
                      else "0" * 64 if field in ("sha256", "proof") else "forged")
    return receipt
assets.ReviewAssets._publication_binding = forged
publication._worker()
""")
    with pytest.raises(ReviewAssetError):
        threaded(owner.put_blob_before, b"retained", deadline=time.monotonic() + 3)
    assert len(workers) == 1, "bad receipt must not launch root verification or retry"
    assert_reaped(workers)
    assert_invalid(owner)


def test_threaded_public_api_rejects_replacement_before_acceptance(owner, monkeypatch):
    original = owner._accept_publication_binding

    def replaced(receipt, digest, *, deadline):
        owner.root.rename(owner.root.with_name("old-p"))
        owner.root.mkdir(mode=0o700)
        return original(receipt, digest, deadline=deadline)

    def forbidden_fork(*args):
        pytest.fail("threaded binding verification reached the fork path")

    monkeypatch.setattr(owner, "_accept_publication_binding", replaced)
    monkeypatch.setattr(os, "fork", forbidden_fork)
    with pytest.raises(ReviewAssetError):
        threaded(owner.put_blob_before, b"retained", deadline=time.monotonic() + 3)
    assert not (owner.root / "blobs").exists()
    assert_invalid(owner)


@pytest.mark.parametrize("phase", ["publication", "verification"])
def test_threaded_public_api_cancels_and_invalidates_both_phases(owner, monkeypatch, tmp_path, phase):
    ready, blocked = tmp_path / "receipt-ready", tmp_path / "blocked"
    workers = instrument_worker(monkeypatch, f"""
validate, binding = assets._validate_root, assets.ReviewAssets._publication_binding
def checked(path):
    if Path({str(ready)!r}).exists():
        Path({str(blocked)!r}).touch()
        time.sleep(30)
    return validate(path)
def signed(self, digest):
    result = binding(self, digest)
    if {phase!r} == "publication":
        Path({str(blocked)!r}).touch()
        time.sleep(30)
    Path({str(ready)!r}).touch()
    return result
assets._validate_root = checked
assets.ReviewAssets._publication_binding = signed
publication._worker()
""")
    # Allow both interpreters to start before exercising the blocked phase.
    deadline = time.monotonic() + 5
    with pytest.raises(ReviewAssetError, match="^review_publication_deadline$"):
        threaded(owner.put_blob_before, b"retained", deadline=deadline)
    returned = time.monotonic()
    assert blocked.exists()
    assert returned - deadline < 0.7
    assert len(workers) == (1 if phase == "publication" else 2)
    assert_reaped(workers)
    assert_invalid(owner)


@pytest.mark.parametrize("policy", [signal.SIG_IGN, lambda *_: None], ids=["ignored", "handler"])
def test_threaded_public_api_keeps_reaper_rejection_fail_closed(owner, monkeypatch, policy):
    def forbidden(*args, **kwargs):
        pytest.fail("public API spawned with ambient reaper")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(os, "fork", forbidden)
    previous = signal.signal(signal.SIGCHLD, policy)
    try:
        with pytest.raises(ReviewAssetError, match="^review_secure_io_unavailable$"):
            threaded(owner.put_blob_before, b"retained", deadline=time.monotonic() + 3)
    finally:
        signal.signal(signal.SIGCHLD, previous)
    assert not owner.root.exists()
    assert_invalid(owner)
