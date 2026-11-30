"""Closed reader diagnostics. Never persist exception messages or provider payloads."""

from datetime import datetime
from math import isfinite

from src.auth_drivers.claude_structured_diagnostics import CATEGORIES, category_for, closed_signals

_CATEGORIES = {
    "translation_timeout": "timeout", "translation_auth_rejected": "auth",
    "translation_credential_missing": "auth", "translation_route_unavailable": "route",
    "translation_model_unavailable": "model", "translation_output_invalid": "format",
    "translation_quota_exhausted": "quota", "translation_rate_limited": "rate",
    "translation_protocol_resource_exhausted": "resource",
}
_PUBLIC = frozenset(_CATEGORIES.values()) | CATEGORIES | {"connection", "incomplete", "unclassified"}


def causes(exc):
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        yield exc
        exc = exc.__cause__


def failure_category(exc):
    from anthropic import APIConnectionError as AnthropicConnectionError
    from openai import APIConnectionError as OpenAIConnectionError
    from src.auth_drivers.subscription_structured_output import SubscriptionStructuredOutputError
    from src.content_translation_failures import classify_content_translation_failure

    for error in causes(exc):
        if isinstance(error, SubscriptionStructuredOutputError) and error.code == "incomplete_response":
            return "incomplete"
        if isinstance(error, ValueError) and error.args in (("review_reader_output_invalid",), ("translation_output_invalid",)):
            return "format"
        if category := _CATEGORIES.get(classify_content_translation_failure(error).code):
            return category
        if isinstance(error, (ConnectionError, AnthropicConnectionError, OpenAIConnectionError)):
            return "connection"
    return "unclassified"


def _seconds(value):
    return type(value) in (int, float) and isfinite(value) and value >= 0


def failure_receipt(exc, category, elapsed):
    from src.auth_drivers.subscription_structured_output import SubscriptionStructuredOutputError
    receipt = {"category": category, "elapsed_s": elapsed}
    for error in causes(exc):
        if isinstance(error, SubscriptionStructuredOutputError) and (signals := closed_signals(error.claude)):
            receipt.update(category=category_for(signals, category), claude=signals)
            break
    return receipt


def public_attempt(value):
    # Older journals have only a boolean intent; the header time is not an attempt start.
    if not isinstance(value, dict) or not _seconds(value.get("timeout_s")):
        return None
    try:
        started = datetime.fromisoformat(value["started_at"])
    except (KeyError, TypeError, ValueError):
        return None
    if started.utcoffset() is None or value["timeout_s"] <= 0:
        return None
    return {"started_at": started.isoformat(), "timeout_s": value["timeout_s"]}


def public_failure(value):
    if (isinstance(value, dict) and isinstance(value.get("category"), str) and value["category"] in _PUBLIC
            and _seconds(value.get("elapsed_s"))):
        out = {"category": value["category"], "elapsed_s": value["elapsed_s"]}
        if signals := closed_signals(value.get("claude")):
            out["claude"] = signals
        return out
    return None
