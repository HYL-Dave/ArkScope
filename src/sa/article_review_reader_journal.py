"""Private reader versions: publish an intent before spending and a receipt before continuing."""

from contextlib import contextmanager
import fcntl
import json
import os
import re
from src.sa.article_review_reader_diagnostics import public_attempt, public_failure


class ReaderJournal:
    def __init__(self, assets, scope, kind):
        self.assets, self.path, self.kind = assets, ("reader-versions-v1", scope), kind

    def prefix(self, version):
        if not re.fullmatch(r"[a-f0-9]{32}", version):
            raise ValueError("review_reader_version_missing")
        return f"{self.kind}-{version}."

    def put(self, version, suffix, value):
        with self.assets._directory(self.path, create=True) as (chain, fd):
            data = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
            self.assets._publish(chain, fd, self.prefix(version) + suffix, data)

    @contextmanager
    def locked(self, version):
        # Never hold the asset directory lock while a provider is working.
        name = self.prefix(version) + "json"
        with self.assets._directory(self.path, create=False) as (_, fd):
            lockfd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=fd)
            try:
                fcntl.flock(lockfd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                os.close(lockfd)
                raise ValueError("review_reader_in_progress") from None
            except BaseException:
                os.close(lockfd)
                raise
        try:
            yield
        finally:
            os.close(lockfd)

    def _state(self, fd, prefix, files, *, body, internal=False):
        def read(suffix):
            return json.loads(self.assets._read(fd, prefix+suffix))
        header = read("json")
        public = {k: header[k] for k in ("id", "created_at", "route", "parts")}
        if "journal" not in header:  # Existing completed versions remain readable.
            return (header, header) if internal else header if body else public
        revisions = []
        while prefix+f"split-{len(revisions)}" in files:
            revisions.append(read(f"split-{len(revisions)}"))
        n = header["parts"] + len(revisions)
        public["parts"] = n
        done = sum(prefix+f"part-{i}" in files for i in range(n))
        intents = sum(name.startswith(prefix+f"intent-{done}-") for name in files)
        expected = header["mode"]
        state = "not_sent"
        if prefix+"result" in files:
            state = "completed"
        elif revisions and revisions[-1] == [done, intents]:
            state = "not_sent"  # The rejected intent belongs to the old, larger segment.
        elif prefix+f"length-{done}-{intents}" in files:
            state = "context_rejected"
        elif prefix+f"invalid-{done}-{intents}" in files:
            state = "invalid_response"
        elif prefix+f"unsent-{done}-{intents}" in files:
            public["not_sent_reason"] = read(f"unsent-{done}-{intents}")
        elif intents:
            state = "outcome_unknown"
        elif prefix+"synthesis-preview" in files:
            state = "synthesis_review"
        if state not in ("completed", "context_rejected", "invalid_response"):
            lockfd = os.open(prefix+"json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=fd)
            try:
                try:
                    fcntl.flock(lockfd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    state = "running"
            finally:
                os.close(lockfd)
        result = dict(public, status=state, completed_parts=done, mode=expected, next_attempt=intents)
        if intents and state != "completed" and not (revisions and revisions[-1] == [done, intents]):
            suffix = f"{done}-{intents}"
            if attempt := public_attempt(read("intent-" + suffix)):
                result["attempt"] = attempt
            if prefix+"failure-"+suffix in files and (failure := public_failure(read("failure-" + suffix))):
                result["failure"] = failure
        if body and "origin" in header:
            result["origin"] = header["origin"]
        if state == "context_rejected":
            receipt = read(f"length-{done}-{intents}")
            result["length_reason"] = "output" if isinstance(receipt, dict) and receipt.get("reason") == "output" else "input"
            result["can_split"] = (receipt["can_split"] if isinstance(receipt, dict) else
                                   expected == "whole" or done < n - (expected == "sections"))
        if prefix+"synthesis-preview" in files:
            result["synthesis_tokens"] = read("synthesis-preview")
        if body:
            if state == "completed":
                result.update(read("result"))
            else:
                result["retained_parts"] = [read(f"part-{i}") for i in range(done)]
        return (result, {**header, "splits": [r[0] for r in revisions]}) if internal else result

    def list_saved_versions(self):
        try:
            with self.assets._directory(self.path, create=False) as (_, fd):
                files = set(os.listdir(fd))
                prefix = rf"{self.kind}-[a-f0-9]{{32}}\."
                rows = [self._state(fd, name[:-4], files, body=False) for name in files
                        if re.fullmatch(prefix+"json", name)]
                return sorted(rows, key=lambda r:(r["created_at"],r["id"]), reverse=True)
        except FileNotFoundError:
            return []

    def read(self, version, *, internal=False):
        prefix = self.prefix(version)
        try:
            with self.assets._directory(self.path, create=False) as (_, fd):
                return self._state(fd, prefix, set(os.listdir(fd)), body=True, internal=internal)
        except FileNotFoundError:
            raise ValueError("review_reader_version_missing") from None

    def delete(self, version):
        prefix = self.prefix(version)
        try:
            with self.locked(version), self.assets._directory(self.path, create=False) as (chain, fd):
                self.assets._read(fd, prefix+"json")
                chain.assert_current()
                for name in os.listdir(fd):
                    if name.startswith(prefix) and name != prefix+"json":
                        os.unlink(name, dir_fd=fd)
                os.unlink(prefix+"json", dir_fd=fd)
                os.fsync(fd)
        except FileNotFoundError:
            raise ValueError("review_reader_version_missing") from None
        return {"deleted": True}
