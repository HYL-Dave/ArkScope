"""Product transport composition; live capability proof is separate from SDK policy."""

from contextlib import contextmanager
from importlib import import_module

from src.sa.article_review_route import (
    DispatchAdmission, ReviewUnavailable, refresh_review_route,
    review_payload_preflight,
)


class _LiveRequest(DispatchAdmission):
    def __init__(self, route, request, *, allow_unchecked_model):
        self.route, self.request = route, request
        self.allow_unchecked_model = allow_unchecked_model
        self.digest = review_payload_preflight(route, request=request)["request_sha256"]
        self.active = True

    def check(self, route, request):
        if (not self.active or route is not self.route or not (route.live_admitted
                or self.allow_unchecked_model and route.can_confirm_without_probe)
                or review_payload_preflight(route, request=request)["request_sha256"] != self.digest):
            raise ReviewUnavailable("review_live_admission_required")
        refresh_review_route(route)

    def check_controls(self, controls):
        self.check(self.route, self.request)
        expected = {"model": self.request["generation"]["model"], **self.request["generation"]["parameters"]}
        if self.route.provenance.adapter != "claude" or controls != expected:
            raise ReviewUnavailable("review_controls_unsupported")


@contextmanager
def batch_request_scope(route, request, *, allow_unchecked_model=False):
    """Scope one confirmed request; no proof is written or attached to the saved route."""
    owned = route.model_copy()
    admission = _LiveRequest(owned, request, allow_unchecked_model=allow_unchecked_model)
    owned._dispatch_admission = admission
    try:
        yield owned
    finally:
        admission.active = False


class ProductReviewTransport:
    def __init__(self):
        self.adapters = {}

    def _adapter(self, name):
        classes = {"openai_api": "OpenAIReviewTransport", "anthropic_api": "AnthropicReviewTransport",
                   "chatgpt": "ChatGPTReviewTransport", "claude": "ClaudeReviewTransport"}
        if name not in classes:
            raise ReviewUnavailable("review_adapter_unavailable")
        if name not in self.adapters:
            # An unused provider's missing SDK must not disable review startup.
            try:
                module = import_module("src.auth_drivers.article_review_" + name)
                self.adapters[name] = getattr(module, classes[name])()
            except ImportError:
                raise ReviewUnavailable("review_sdk_unavailable") from None
        return self.adapters[name]

    async def run(self, *, route, request):
        adapter = self._adapter(route.provenance.adapter)
        if route._dispatch_admission is not None:
            return await adapter.run(route=route, request=request)
        with batch_request_scope(route, request) as owned:
            return await adapter.run(route=owned, request=request)
