"""Exclusive private answer artifacts; ledgers receive only checked references."""

import hashlib
import json
import os
import stat
import re

from src.sa.article_review_diagnostics import (
    MAX_CAPTURE_BYTES, MAX_DIAGNOSTIC_METADATA_BYTES, DiagnosticSummary,
)
from src.agents.shared.output_boundary import OutputGuard


def diagnostic_fields(attempt):
    """Project only bounded metadata and a relative, content-free artifact reference."""
    if not attempt or attempt.get("diagnostics") is None:
        return {}
    summary = DiagnosticSummary.model_validate(attempt["diagnostics"]).model_dump(mode="json")
    reference = attempt.get("diagnostic_artifact")
    if reference is not None:
        if (type(reference) is not dict or set(reference) != {"path", "sha256", "bytes", "capture_status"}
                or type(reference["path"]) is not str
                or not re.fullmatch(r"diagnostics/[0-9a-f]{64}\.json", reference["path"])
                or type(reference["sha256"]) is not str
                or not re.fullmatch(r"[0-9a-f]{64}", reference["sha256"])
                or type(reference["bytes"]) is not int
                or not 0 < reference["bytes"] <= MAX_CAPTURE_BYTES + MAX_DIAGNOSTIC_METADATA_BYTES
                or reference["capture_status"] != summary["capture_status"]):
            raise ValueError("trial_diagnostic_reference_invalid")
        reference = dict(reference)
    value = dict(diagnostics=summary, diagnostic_artifact=reference)
    OutputGuard().check(value)
    return value


def _private_directory(fd):
    info = os.fstat(fd)
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) & 0o077):
        raise ValueError("trial_private_state_required")


def persist_diagnostics(ledger, authorization_id, key, capture):
    """Never overwrite evidence, even when a dispatch or report is replayed."""
    root = directory = fd = None
    try:
        ledger._check()
        if any(type(value) is not str or not value or len(value) > 1024
               for value in (authorization_id, key)):
            raise ValueError("trial_diagnostic_identity")
        record = capture.private_record()
        data = json.dumps(record, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False).encode("utf-8")
        if len(data) > MAX_CAPTURE_BYTES + MAX_DIAGNOSTIC_METADATA_BYTES:
            raise ValueError("trial_diagnostic_bound")
        identity = json.dumps([authorization_id, key], separators=(",", ":")).encode()
        name = hashlib.sha256(identity).hexdigest() + ".json"
        root = os.open(ledger.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        _private_directory(root)
        try:
            os.mkdir("diagnostics", mode=0o700, dir_fd=root)
        except FileExistsError:
            pass
        directory = os.open("diagnostics", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root)
        _private_directory(directory)
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
        with os.fdopen(fd, "wb") as stream:
            fd = None
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.fsync(directory)
        os.fsync(root)
        return dict(path="diagnostics/" + name, sha256=hashlib.sha256(data).hexdigest(),
            bytes=len(data), capture_status=record["summary"]["capture_status"])
    except Exception:
        failed = True
    finally:
        for handle in (fd, directory, root):
            if handle is not None:
                os.close(handle)
    if failed:
        raise ValueError("trial_diagnostic_write_failed") from None
