"""Private answer artifacts are bounded, exclusive and outside public ledgers."""

import hashlib
import importlib
import json
import os
import stat

import pytest

from src.sa.article_review_diagnostics import diagnostic_scope
from tools.dev.sa_review_trial.ledger import TrialLedger


def api():
    assert importlib.util.find_spec("tools.dev.sa_review_trial.diagnostics"), "missing private diagnostic sink"
    return importlib.import_module("tools.dev.sa_review_trial.diagnostics")


def test_private_artifact_is_exclusive_and_public_reference_contains_no_output(tmp_path):
    ledger = TrialLedger.create(tmp_path / "ledger")
    with diagnostic_scope() as capture:
        capture.observe_output("response_text", "PRIVATE-ANSWER-CANARY")
        ref = api().persist_diagnostics(ledger, "grant", "P1/A", capture)
        path = ledger.root / ref["path"]
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
        data = path.read_bytes()
        assert ref["sha256"] == hashlib.sha256(data).hexdigest()
        assert ref["bytes"] == len(data)
        assert "PRIVATE-ANSWER-CANARY" in data.decode()
        assert "CANARY" not in json.dumps(ref) + json.dumps(ledger.read())
        with pytest.raises(ValueError, match="trial_diagnostic_write_failed"):
            api().persist_diagnostics(ledger, "grant", "P1/A", capture)
        assert path.read_bytes() == data


@pytest.mark.parametrize("fault", ("symlink", "public_directory"))
def test_private_sink_refuses_unsafe_directory(tmp_path, fault):
    ledger = TrialLedger.create(tmp_path / "ledger")
    if fault == "symlink":
        (ledger.root / "diagnostics").symlink_to(tmp_path, target_is_directory=True)
    else:
        (ledger.root / "diagnostics").mkdir(mode=0o755)
        os.chmod(ledger.root / "diagnostics", 0o755)
    with diagnostic_scope() as capture:
        capture.observe_output("response_text", "NEVER-WRITTEN-CANARY")
        with pytest.raises(ValueError, match="trial_diagnostic_write_failed") as caught:
            api().persist_diagnostics(ledger, "grant", "P1/A", capture)
    assert caught.value.__context__ is None
    assert list(tmp_path.glob("*.json")) == []


def test_private_sink_redacts_before_writing(tmp_path):
    ledger = TrialLedger.create(tmp_path / "ledger")
    with diagnostic_scope(secrets=("SYNTHETIC-CREDENTIAL-CANARY",)) as capture:
        capture.observe_output("response_text", "answer SYNTHETIC-CREDENTIAL-CANARY")
        ref = api().persist_diagnostics(ledger, "grant", "P1/A", capture)
    text = (ledger.root / ref["path"]).read_text()
    assert "SYNTHETIC-CREDENTIAL-CANARY" not in text
    assert "[REDACTED]" in text
    assert ref["capture_status"] == "redacted"


def test_all_allowed_citation_corrections_are_persisted_without_truncation(tmp_path):
    from src.sa.article_review_diagnostics import MAX_CORRECTIONS, observe_correction

    ledger = TrialLedger.create(tmp_path / "ledger")
    with diagnostic_scope() as capture:
        for claim in range(64):
            for citation in range(16):
                observe_correction("citation_normalized", ("claims", claim, "evidence", citation))
        assert len(capture.summary().corrections) == MAX_CORRECTIONS == 1024
        with pytest.raises(ValueError, match="diagnostic_correction_bound"):
            observe_correction("citation_normalized", ("claims", 0, "evidence", 0))
        ref = api().persist_diagnostics(ledger, "grant", "P1/A", capture)
        record = json.loads((ledger.root / ref["path"]).read_bytes())
        assert record["summary"]["corrections"] == capture.summary().model_dump(mode="json")["corrections"]
        assert len(record["summary"]["corrections"]) == 1024


@pytest.mark.parametrize("fault", ["write", "flush", "file_sync", "directory_sync", "root_sync"])
def test_private_io_failure_never_returns_an_artifact_receipt(tmp_path, monkeypatch, fault):
    ledger = TrialLedger.create(tmp_path / "ledger")
    module = api()
    original_fdopen, original_sync = module.os.fdopen, module.os.fsync
    handles, syncs = [], []

    class Writer:
        def __init__(self, stream):
            self.stream = stream

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.stream.close()

        def write(self, data):
            if fault == "write":
                raise OSError("PRIVATE-IO-CANARY")
            return self.stream.write(data)

        def flush(self):
            if fault == "flush":
                raise OSError("PRIVATE-IO-CANARY")
            return self.stream.flush()

        def fileno(self):
            return self.stream.fileno()

    def fdopen(fd, *args, **kwargs):
        stream = original_fdopen(fd, *args, **kwargs)
        handles.append(stream)
        return Writer(stream)

    def sync(fd):
        syncs.append(fd)
        if len(syncs) == {"file_sync": 1, "directory_sync": 2, "root_sync": 3}.get(fault):
            raise OSError("PRIVATE-IO-CANARY")
        return original_sync(fd)

    with diagnostic_scope() as capture:
        capture.observe_output("response_text", "PRIVATE-ANSWER-CANARY")
        with monkeypatch.context() as patch:
            patch.setattr(module.os, "fdopen", fdopen)
            patch.setattr(module.os, "fsync", sync)
            with pytest.raises(ValueError, match="^trial_diagnostic_write_failed$") as caught:
                module.persist_diagnostics(ledger, "grant", "P1/A", capture)
    assert caught.value.__context__ is None and "CANARY" not in repr(caught.value)
    assert handles and all(stream.closed for stream in handles)
    assert "CANARY" not in json.dumps(ledger.read())
    for path in (ledger.root / "diagnostics").glob("*.json"):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
