"""Credential-free checkpoints for the dedicated price worker."""

import json
import re
import sys

PREFIX = "ARKSCOPE_PRICE_PROGRESS "
STAGES = frozenset({"starting", "connecting", "preparing", "qualification", "history",
                    "fetching", "committing", "disconnecting", "complete"})
_TICKER = re.compile(r"[A-Z0-9][A-Z0-9 ._-]{0,11}")


def sanitize_progress(value):
    if not isinstance(value, dict) or set(value) != {"stage", "done", "total", "current"}:
        return None
    if not isinstance(value["stage"], str) or value["stage"] not in STAGES:
        return None
    done, total, current = value["done"], value["total"], value["current"]
    if type(done) is not int or type(total) is not int or not 0 <= done <= total <= 1_000_000:
        return None
    if not isinstance(current, str) or (current and _TICKER.fullmatch(current) is None):
        return None
    return dict(value)


class PriceProgress:
    def __init__(self, total):
        self.value = {"stage":"starting", "done":0, "total":total, "current":""}

    def stage(self, stage, ticker=""):
        self.value.update(stage=stage, current=ticker)
        self._emit()

    def completed(self, done, total, ticker):
        self.value.update(done=done, total=total, current=ticker)
        self._emit()

    def _emit(self):
        value = sanitize_progress(self.value)
        if value is not None:
            try:
                print(PREFIX + json.dumps(value, sort_keys=True), file=sys.stderr, flush=True)
            except OSError:
                pass
