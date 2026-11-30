"""One-use translation previews. A quote is not a grant to run an SA batch."""

from collections import OrderedDict
from dataclasses import dataclass, field
from hashlib import sha256
import secrets
from threading import Lock
from time import monotonic


def configured_execution():
    from src.agents.config import task_route
    from src.api.dependencies import get_credential_store, get_oauth_token_store
    from src.auth_drivers.runtime_binding import activate_runtime_auth, capture_runtime_auth
    from src.card_execution import capture_card_execution
    route = task_route("card_translation", allow_env=False)
    binding = capture_runtime_auth(route.provider, store=get_credential_store(), token_store=get_oauth_token_store())
    with activate_runtime_auth(binding):
        return capture_card_execution("card_translation", route)


def translate(source, execution, *, output_token_limit=None, model_timeout_s=None):
    from src.card_synthesis import translate_text
    from src.fixed_task_runtime_config import resolve_fixed_task_runtime
    if model_timeout_s is None:
        model_timeout_s = resolve_fixed_task_runtime("card_translation").model_timeout_s
    options = {"output_token_limit": output_token_limit} if output_token_limit is not None else {}
    return translate_text(source, execution=execution, model_timeout_s=model_timeout_s,
                          lang="zh-Hant", **options)["translated_text"]


def select_text(answer, path):
    from src.sa.article_review_reader_plan import readable_text, reading_fields
    text = answer.get("text")
    if answer["status"] != "ok" or not isinstance(text, str):
        raise ValueError("review_translation_source_unavailable")
    fields = reading_fields(text, answer=True)
    text = readable_text([f for f in fields if not path or f.path == tuple(path)])
    if not text:
        raise ValueError("review_translation_source_unavailable")
    return text


@dataclass(frozen=True)
class Preview:
    actor: str
    target: tuple
    receipt: dict
    credential: str | None = field(repr=False)
    source: str = field(repr=False)
    expiry: float

    @property
    def cache_key(self):
        return (self.actor, self.target, self.credential, tuple(sorted(self.receipt.items())),
                sha256(self.source.encode()).digest())


class AnswerTranslations:
    def __init__(self, capture=configured_execution, send=translate, clock=monotonic):
        self.capture, self.send, self.clock = capture, send, clock
        self.pending = {}
        self.recent, self.in_flight = OrderedDict(), set()
        self.lock = Lock()

    def _execution(self):
        try:
            return self.capture()
        except Exception:
            raise ValueError("review_translation_route_unavailable") from None

    def preview(self, actor, target, source):
        if not source.strip() or len(source) > 16_000:
            raise ValueError("review_translation_select_excerpt")
        execution = self._execution()
        receipt = execution.receipt.model_dump()
        now, ticket = self.clock(), secrets.token_hex(20)
        plan = Preview(actor, target, receipt, execution.auth.credential_id, source, now + 600)
        with self.lock:
            if plan.cache_key in self.recent:
                self.recent.move_to_end(plan.cache_key)
                return dict(cached=True, route=receipt, characters=len(source), translated_text=self.recent[plan.cache_key])
            self.pending = {k: v for k, v in self.pending.items() if v.expiry > now}
            if len(self.pending) >= 64:
                self.pending.pop(next(iter(self.pending)))
            self.pending[ticket] = plan
        return dict(ticket=ticket, route=receipt, characters=len(source))

    def confirm(self, actor, target, ticket):
        with self.lock:
            plan = self.pending.get(ticket)
            if plan is None or plan.target != target or plan.actor != actor or plan.expiry <= self.clock():
                raise ValueError("review_translation_preview_required")
            del self.pending[ticket]  # Before dispatch, including failed/unknown outcomes.
        execution = self._execution()
        if execution.receipt.model_dump() != plan.receipt or plan.credential != execution.auth.credential_id:
            raise ValueError("review_translation_route_changed")
        key = plan.cache_key
        with self.lock:
            if key in self.recent:
                return dict(cached=True, translated_text=self.recent[key], route=plan.receipt)
            if key in self.in_flight:
                raise ValueError("review_translation_in_progress")
            self.in_flight.add(key)
        try:
            result = self.send(plan.source, execution)
            with self.lock:
                if len(result) <= 32_000:
                    self.recent[key] = result
                    if len(self.recent) > 64:
                        self.recent.popitem(last=False)
            return dict(cached=False, translated_text=result, route=plan.receipt)
        finally:
            with self.lock:
                self.in_flight.discard(key)
