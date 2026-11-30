"""Content-free signals for Claude subscription calls that return structured output."""

_SUBTYPES = {
    "error_max_turns": "turn_limit", "error_max_structured_output_retries": "schema_retries",
    "error_during_execution": "execution", "error": "execution",
}
_ASSISTANT = {
    "authentication_failed": "auth", "billing_error": "billing", "rate_limit": "rate",
    "invalid_request": "invalid_request", "server_error": "server",
}
_SDK = {
    "ProcessError": "cli_process", "ResultError": "execution", "CLINotFoundError": "route",
    "CLIConnectionError": "connection", "CLIJSONDecodeError": "protocol", "MessageParseError": "protocol",
}
CATEGORIES = frozenset((*_SUBTYPES.values(), *_ASSISTANT.values(), *_SDK.values(), "unexpected_tool", "http"))


def closed_signals(fields):
    """Filter on receipt and again on journal read. Never return raw SDK objects."""
    if not isinstance(fields, dict):
        return {}
    out = {}
    for key, allowed in (("result_subtype", _SUBTYPES.keys() | {"success"}),
                         ("assistant_error", _ASSISTANT), ("sdk_exception", _SDK)):
        value = fields.get(key)
        if type(value) is str and value in allowed:
            out[key] = value
    status = fields.get("http_status")
    if type(status) is int and 400 <= status <= 599:
        out["http_status"] = status
    if fields.get("unexpected_tool") is True:
        out["unexpected_tool"] = True
    return out


def sdk_signals(error, *, verified):
    from claude_agent_sdk import _errors
    name = next((key for key in _SDK if type(error) is getattr(_errors, key, None)), None)
    if not name:
        return {}
    fields = {"sdk_exception": name}
    if name == "ResultError" and verified:
        fields.update(result_subtype=error.subtype, http_status=error.api_error_status)
    return closed_signals(fields)


def known_error_subtype(value):
    return type(value) is str and value in _SUBTYPES


def category_for(signals, fallback):
    if signals.get("unexpected_tool"):
        return "unexpected_tool"
    subtype = _SUBTYPES.get(signals.get("result_subtype"))
    if subtype in {"turn_limit", "schema_retries"}:
        return subtype
    if status := signals.get("http_status"):
        if status in (401, 403):
            return "auth"
        if status in (400, 422):
            return "invalid_request"
        return {402: "billing", 408: "timeout", 429: "rate"}.get(status, "server" if status >= 500 else "http")
    # A terminal format error, timeout or transport exception is stronger evidence than an earlier warning.
    if fallback in {"timeout", "format"}:
        return fallback
    sdk = _SDK.get(signals.get("sdk_exception"))
    if sdk and sdk != "execution":
        return sdk
    return _ASSISTANT.get(signals.get("assistant_error")) or subtype or sdk or fallback
