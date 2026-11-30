"""Offline process-lifetime and credential-free checkpoint regressions."""

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile

import pytest

from src.price_progress import PREFIX, PriceProgress, sanitize_progress
from src.service import prices_worker_supervisor as supervisor


ROOT = Path(__file__).resolve().parents[1]
PROGRESS = {"stage": "history", "done": 1, "total": 2, "current": "AAPL"}
pytestmark = pytest.mark.skipif(os.name != "posix", reason="process groups and pread require POSIX")


def checkpoint(value):
    return PREFIX + json.dumps(value, sort_keys=True) + "\n"


def run_worker(tmp_path, script, *, timeout=2, release_on_progress=False, probe=""):
    """An outer timeout also bounds regressions in the supervisor itself."""
    pid_file = tmp_path / "worker.pid"
    gate = tmp_path / "checkpoint-gate"
    worker = "import os\nfrom pathlib import Path\nPath(" + repr(str(pid_file)) + ").write_text(str(os.getpid()))\n" + script
    harness = f"""
import json, sys, time
from pathlib import Path
from src.service.prices_worker_supervisor import supervise_prices
events = []
def progress(value):
    events.append(value)
    if {release_on_progress!r}:
        Path({str(gate)!r}).write_text(str(len(events)))
started = time.monotonic()
result = supervise_prices([sys.executable, '-c', {worker!r}], cwd={str(tmp_path)!r},
                          timeout_seconds={timeout!r}, on_progress=progress)
checks = {{}}
{probe}
print(json.dumps({{'result':result, 'events':events, 'elapsed':time.monotonic()-started, 'checks':checks}}))
"""
    try:
        process = subprocess.run([sys.executable, "-c", harness], cwd=ROOT,
                                 capture_output=True, text=True, timeout=6)
        assert process.returncode == 0, process.stderr
        return json.loads(process.stdout)
    finally:
        if pid_file.exists():
            try:
                os.killpg(int(pid_file.read_text()), signal.SIGKILL)
            except ProcessLookupError:
                pass


def assert_not_running(pid):
    status = Path(f"/proc/{pid}/stat")
    try:
        raw = status.read_text()
    except FileNotFoundError:
        return
    # An orphan can briefly remain a zombie awaiting the container's reaper.
    assert raw.rsplit(")", 1)[1].split()[0] == "Z"


def test_descendant_holding_stdout_after_parent_exit_is_killed_not_waited_for(tmp_path):
    descendant_file = tmp_path / "descendant.pid"
    record = checkpoint(PROGRESS)
    run = run_worker(tmp_path, f"""
import signal, sys, time
sys.stderr.write({record!r}); sys.stderr.flush()
pid = os.fork()
if pid == 0:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    Path({str(descendant_file)!r}).write_text(str(os.getpid()))
    time.sleep(30)
    os._exit(0)
while not Path({str(descendant_file)!r}).exists():
    time.sleep(0.01)
print('{{"status":"succeeded"}}', flush=True)
os._exit(0)
""")
    assert run["elapsed"] < 4
    assert run["result"]["protocol_error"] is True
    assert run["result"]["timed_out"] is False
    assert run["result"]["stdout"] == ""
    assert run["result"]["progress"] == PROGRESS
    assert_not_running(int(descendant_file.read_text()))


def test_worker_ignoring_sigterm_is_killed_with_bounded_grace(tmp_path):
    record = checkpoint(PROGRESS)
    run = run_worker(tmp_path, f"""
import signal, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
sys.stderr.write({record!r}); sys.stderr.flush()
time.sleep(30)
""", timeout=0.6)
    assert run["elapsed"] < 4
    assert run["result"]["returncode"] == -signal.SIGKILL
    assert run["result"]["timed_out"] is True
    assert run["result"]["protocol_error"] is False
    assert run["result"]["stdout"] == ""
    assert run["result"]["progress"] == PROGRESS
    assert run["events"] == [PROGRESS]
    assert_not_running(int((tmp_path / "worker.pid").read_text()))


@pytest.mark.parametrize("payload", [
    None, [], {**PROGRESS, "stage": "secret-stage"}, {**PROGRESS, "done": True},
    {**PROGRESS, "done": -1}, {**PROGRESS, "done": 3}, {**PROGRESS, "total": 1_000_001},
    {**PROGRESS, "current": "token=PLANTED_SECRET"}, {**PROGRESS, "current": "A" * 13},
    {**PROGRESS, "api_key": "PLANTED_SECRET"},
])
def test_invalid_checkpoint_values_are_not_public_progress(payload):
    assert sanitize_progress(payload) is None


def test_raw_secret_and_malformed_stderr_are_never_public_evidence(tmp_path):
    raw = ("provider token=PLANTED_SECRET\n" + PREFIX + "{bad PLANTED_SECRET\n"
           + checkpoint({**PROGRESS, "api_key": "PLANTED_SECRET"})
           + checkpoint({**PROGRESS, "current": "token=PLANTED_SECRET"})
           + PREFIX + "x" * 2048 + "PLANTED_SECRET\n")
    run = run_worker(tmp_path, f"import sys\nsys.stderr.write({raw!r}); sys.stderr.flush()\nprint('normal-result')")
    assert run["result"] == {"returncode": 0, "stdout": "normal-result\n", "timed_out": False,
                             "protocol_error": False, "progress": None}
    assert run["events"] == []
    assert "PLANTED_SECRET" not in json.dumps(run)


@pytest.mark.parametrize("extra", [1, 4096])
def test_stdout_overflow_is_rejected_without_returning_raw_output(tmp_path, extra):
    run = run_worker(tmp_path, f"import sys\nsys.stdout.write('x' * {supervisor._OUTPUT_LIMIT + extra})\nsys.stdout.flush()")
    assert run["result"]["protocol_error"] is True
    assert run["result"]["timed_out"] is False
    assert run["result"]["returncode"] != 0
    assert run["result"]["stdout"] == ""


def test_output_at_limit_is_accepted(tmp_path):
    run = run_worker(tmp_path, f"import sys\nsys.stdout.write('x' * {supervisor._OUTPUT_LIMIT})")
    assert run["result"]["stdout"] == "x" * supervisor._OUTPUT_LIMIT
    assert run["result"]["protocol_error"] is False
    assert run["result"]["timed_out"] is False
    assert run["result"]["returncode"] == 0


def test_normal_worker_result_and_recorded_times_are_unchanged(tmp_path):
    payload = '{"status":"succeeded","started_at":"2026-10-03T01:02:03Z","elapsed_seconds":7.25,"saved":2}\n'
    final = {**PROGRESS, "stage": "complete", "done": 2, "current": ""}
    run = run_worker(tmp_path, f"import sys\nsys.stderr.write({checkpoint(final)!r}); sys.stderr.flush()\nsys.stdout.write({payload!r})")
    assert run["result"] == {"returncode": 0, "stdout": payload, "timed_out": False,
                             "protocol_error": False, "progress": final}
    assert run["events"] == [final]


def test_nonzero_exit_does_not_turn_into_timeout_or_protocol_error(tmp_path):
    run = run_worker(tmp_path, "import sys\nprint('controlled-failure')\nsys.exit(7)")
    assert run["result"] == {"returncode": 7, "stdout": "controlled-failure\n", "timed_out": False,
                             "protocol_error": False, "progress": None}


def test_checkpoint_read_preserves_shared_file_offset_and_ignores_incomplete_record():
    with tempfile.TemporaryFile() as stream:
        stream.write(checkpoint(PROGRESS).encode())
        partial = checkpoint({**PROGRESS, "done": 2}).encode()
        stream.write(partial[:20])
        stream.flush()
        offset = stream.tell()
        assert list(supervisor._checkpoints(stream)) == [PROGRESS]
        assert stream.tell() == offset
        stream.write(partial[20:])
        stream.flush()
        end = stream.tell()
        assert list(supervisor._checkpoints(stream)) == [PROGRESS, {**PROGRESS, "done": 2}]
        assert stream.tell() == end


def test_polling_checkpoints_does_not_corrupt_child_offset_or_replay_progress(tmp_path):
    first = checkpoint(PROGRESS)
    final = {**PROGRESS, "stage": "complete", "done": 2, "current": ""}
    last = checkpoint(final)
    gate = tmp_path / "checkpoint-gate"
    run = run_worker(tmp_path, f"""
import sys, time
os.write(2, {first.encode()!r})
while not Path({str(gate)!r}).exists():
    time.sleep(0.01)
assert os.lseek(2, 0, os.SEEK_CUR) == {len(first.encode())}
time.sleep(0.45)
assert os.lseek(2, 0, os.SEEK_CUR) == {len(first.encode())}
os.write(2, {last.encode()!r})
assert os.lseek(2, 0, os.SEEK_CUR) == {len(first.encode()) + len(last.encode())}
print('offsets-preserved', flush=True)
""", release_on_progress=True)
    assert run["result"]["returncode"] == 0
    assert run["result"]["stdout"] == "offsets-preserved\n"
    assert run["result"]["progress"] == final
    assert run["events"] == [PROGRESS, final]


def test_progress_emitter_uses_only_valid_protocol_records(capsys):
    progress = PriceProgress(2)
    progress.stage("history", "AAPL")
    progress.completed(1, 2, "AAPL")
    progress.stage("secret-stage", "token=PLANTED_SECRET")
    captured = capsys.readouterr()
    assert captured.out == ""
    assert [json.loads(line.removeprefix(PREFIX)) for line in captured.err.splitlines()] == [
        {**PROGRESS, "done": 0}, PROGRESS]
    assert "PLANTED_SECRET" not in captured.err


def test_noisy_stdout_is_bounded_in_parent_memory(tmp_path):
    harness = '''
import json,sys,tracemalloc
from src.service.prices_worker_supervisor import supervise_prices
tracemalloc.start()
result=supervise_prices([sys.executable,'-c',"import os,time;os.write(1,b'x'*8000000);time.sleep(4)"],cwd=sys.argv[1],timeout_seconds=1)
peak=tracemalloc.get_traced_memory()[1]
print(json.dumps({'peak':peak,'protocol_error':result['protocol_error'],'stdout':result['stdout']}))
'''
    process = subprocess.run([sys.executable, "-c", harness, str(tmp_path)], cwd=ROOT,
                             capture_output=True, text=True, timeout=5)
    assert process.returncode == 0, process.stderr
    result = json.loads(process.stdout)
    assert result["protocol_error"] and result["stdout"] == ""
    assert result["peak"] < 2_000_000


def test_noisy_private_stderr_is_bounded_not_kept_as_evidence(tmp_path):
    run = run_worker(tmp_path, "import os,time;os.write(2,b'x'*3000000);time.sleep(4)", timeout=1)
    assert run["result"]["protocol_error"] is True
    assert run["result"]["timed_out"] is False
    assert run["result"]["stdout"] == "" and run["result"]["progress"] is None


def test_successful_parent_cannot_leave_detached_pipe_descendant_holding_lease(tmp_path):
    descendant_file = tmp_path / "closed-pipe-descendant.pid"
    lease_file = tmp_path / "private-lease.lock"
    probe = f'''
import fcntl
with open({str(lease_file)!r}) as lease:
    checks['lease_released']=False
    deadline=time.monotonic()+.3
    while time.monotonic()<deadline:
        try:
            fcntl.flock(lease.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
            checks['lease_released']=True
            break
        except BlockingIOError:
            time.sleep(.01)
'''
    run = run_worker(tmp_path, f'''
import fcntl,sys,time
pid=os.fork()
if pid==0:
    os.close(1)
    lease=open({str(lease_file)!r},'w')
    fcntl.flock(lease.fileno(),fcntl.LOCK_EX)
    Path({str(descendant_file)!r}).write_text(str(os.getpid()))
    time.sleep(30)
    os._exit(0)
while not Path({str(descendant_file)!r}).exists():
    time.sleep(.01)
print('{{"status":"succeeded"}}',flush=True)
os._exit(0)
''', probe=probe)
    assert run["result"]["stdout"] == '{"status":"succeeded"}\n'
    assert run["result"]["returncode"] == 0
    assert run["checks"]["lease_released"] is True
    assert_not_running(int(descendant_file.read_text()))
    import fcntl
    with lease_file.open() as lease:
        fcntl.flock(lease.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
