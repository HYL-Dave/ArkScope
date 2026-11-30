import json
import os
import sys
import time
import threading
from unittest.mock import patch

import pytest


def run_script(code, tmp_path, seconds=.3):
    from src.service import news_worker_supervisor as supervisor
    import subprocess
    created, output, failures = [], [], []
    original = subprocess.Popen
    def spawn(*args, **kwargs):
        child = original(*args, **kwargs)
        created.append(child)
        return child
    def run():
        try:
            output.append(supervisor.supervise_news([sys.executable, "-u", "-c", code], cwd=str(tmp_path), timeout_seconds=seconds, allowed_tickers=("AAPL",)))
        except BaseException as exc:
            failures.append(exc)
    with patch.object(supervisor.subprocess, "Popen", spawn):
        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        worker.join(seconds + 3)
        if worker.is_alive():
            for child in created:
                supervisor._stop(child)
            worker.join(1)
            pytest.fail("supervisor exceeded its outer test deadline")
    assert not failures
    return output[0]


@pytest.mark.parametrize("stage", ["startup", "discovery", "qualification", "headlines", "body"])
def test_blocking_phase_is_bounded_and_saved_counts_are_only_lower_bounds(tmp_path, stage):
    checkpoint = {"version": 1, "stage": stage, "ticker": "AAPL", "committed_counts": {"articles_inserted": 2}, "counts_complete": False}
    code = f"import time; print('IBKR_NEWS_PROGRESS ' + {json.dumps(json.dumps(checkpoint))}, flush=True); time.sleep(30)"
    start = time.monotonic()
    receipt = run_script(code, tmp_path)
    assert time.monotonic() - start < 3.5
    assert receipt["timed_out"] and receipt["cleanup_complete"]
    assert receipt["progress"]["stage"] == stage
    assert receipt["progress"]["committed_counts"]["articles_inserted"] == 2
    assert receipt["progress"]["counts_complete"] is False
    assert receipt["stdout"] == ""


@pytest.mark.skipif(os.name != "posix", reason="process-group contract")
def test_pipe_holding_descendant_is_cleaned_up(tmp_path):
    code = "import os,time; pid=os.fork(); time.sleep(30) if pid==0 else None"
    start = time.monotonic()
    receipt = run_script(code, tmp_path)
    assert time.monotonic() - start < 3.5
    assert receipt["cleanup_complete"]
    assert receipt["timed_out"] or receipt["protocol_error"]


@pytest.mark.parametrize("checkpoint", [
    {"version": 1, "stage": "body", "ticker": "SECRET_NOT_IN_SCOPE"},
    {"version": 1, "stage": "private-key"},
    {"version": 1, "stage": "body", "committed_counts": {"articles_inserted": "secret"}},
])
def test_hostile_progress_is_rejected(tmp_path, checkpoint):
    receipt = run_script(f"print('IBKR_NEWS_PROGRESS ' + {json.dumps(json.dumps(checkpoint))}, flush=True)", tmp_path)
    assert receipt["protocol_error"]
    assert receipt["progress"] is None
    assert "secret" not in repr(receipt).lower()


def test_final_result_is_separate_and_private_stderr_never_returns(tmp_path):
    result = {"status": "succeeded", "articles_inserted": 1}
    receipt = run_script(f"import sys; print('PRIVATE_PROVIDER_TEXT', file=sys.stderr); print({json.dumps(json.dumps(result))}, flush=True)", tmp_path)
    assert json.loads(receipt["stdout"]) == result
    assert not receipt["protocol_error"]
    assert "PRIVATE_PROVIDER_TEXT" not in repr(receipt)


def test_oversize_progress_fails_without_hanging(tmp_path):
    receipt = run_script("import time; print('IBKR_NEWS_PROGRESS ' + 'x'*5000, flush=True); time.sleep(30)", tmp_path)
    assert receipt["protocol_error"] and receipt["cleanup_complete"]
