"""Keep retained-evidence pages whole at every model output boundary."""

from functools import partial
import hashlib
import json
import re

from src.tools.result_policy import MAX_OUTPUT_BYTES
from src.llm_payload_limits import MODEL_JSON_STRING_BYTES


_REVIEW_READ_TOOLS = frozenset({
    "get_sa_article_review", "get_sa_article_review_evidence", "get_sa_article_research",
})
RETAINED_READ_TOOLS = _REVIEW_READ_TOOLS | frozenset({
    "get_sa_article_detail", "get_sa_comment_focus", "get_portfolio_holdings", "get_sa_holding_period",
})
# Preserve the existing body-page default independently of transport capacity.
SA_ARTICLE_DEFAULT_BODY_LIMIT = 2000
# ASCII JSON can escape a full payload again, plus the tool wrapper and fields.
MAX_ENVELOPE_BYTES = MODEL_JSON_STRING_BYTES + 1024
_RECOVERY = {
    "get_sa_holding_period": ("sa_holding_period", "retry_same_snapshot_with_smaller_page"),
    "get_sa_article_detail": ("sa_article", "retry_same_snapshot_with_smaller_body_comment_or_text_page"),
    "get_sa_comment_focus": ("sa_comment_focus", "reduce_limit_or_window_days"),
    "get_portfolio_holdings": ("portfolio", "retry_same_snapshot_with_smaller_page_or_select_account"),
    "get_sa_article_review": ("sa_article_review", "retry_same_snapshot_with_smaller_page"),
    "get_sa_article_review_evidence": ("sa_article_review_evidence", "retry_same_snapshot_with_smaller_page_or_text_limit"),
    "get_sa_article_research": ("sa_article_research", "retry_same_snapshot_with_smaller_page"),
}


class RetainedReadFailure(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def require(condition, code):
    if not condition:
        raise RetainedReadFailure(code)


def page_integer(value, *, minimum=0):
    return type(value) is int and minimum <= value < 2**63


def valid_snapshot_id(value):
    return value is None or (type(value) is str and re.fullmatch(r"[a-f0-9]{64}", value) is not None)


def canonical_json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))


def content_id(value):
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _page_failure(tool_name, value, reason):
    prefix, action = _RECOVERY[tool_name]
    result = {"status": "unavailable", "error_code": f"{prefix}_{reason}",
              "retrieval": "stored", "required_action": action}
    for key in ("provider", "source", "article_id", "period_id", "batch_id", "decision_id", "snapshot_id"):
        if isinstance(value.get(key), str) and len(value[key]) <= 256:
            result[key] = value[key]
    return result


def bounded_result(tool_name, value, *, max_bytes=None):
    limit = MAX_OUTPUT_BYTES if max_bytes is None else min(max_bytes, MAX_OUTPUT_BYTES)
    if tool_name in _REVIEW_READ_TOOLS:
        fits = lambda candidate: _review_page_fits(tool_name, candidate, limit)
        if fits(value):
            return value
        return _bounded_failure(_page_failure(tool_name, value, "page_too_large"), fits)
    if len(canonical_json(value).encode("utf-8")) > limit:
        return _page_failure(tool_name, value, "page_too_large")
    return value


def _review_page_fits(tool_name, value, limit):
    payload = canonical_json(value)
    if len(payload.encode("utf-8")) > limit:
        return False
    wrapped = f'<tool_output tool="{tool_name}">\n{payload}\n</tool_output>'
    # A JSON text block escapes the already-serialized page again. ASCII JSON
    # also bounds transports that escape CJK and emoji instead of emitting UTF-8.
    envelope = {"content": [{"type": "text", "text": wrapped}], "isError": False}
    return len(json.dumps(envelope, ensure_ascii=True).encode("utf-8")) <= MAX_ENVELOPE_BYTES


def _bounded_failure(failure, fits):
    # Recovery metadata is optional; the snapshot and whole-page retry are not.
    for optional in (None, "source", "article_id", "period_id", "batch_id", "decision_id", "provider"):
        if optional is not None:
            failure.pop(optional, None)
        if fits(failure):
            return failure
    raise RetainedReadFailure("result_budget_too_small")


def _reduce(tool_name, payload, *, budget):
    inner, prefix, suffix = payload, "", ""
    match = re.fullmatch(r'(<tool_output tool="[^"]+">\n)(.*)(\n</tool_output>)', payload, re.DOTALL)
    if match:
        prefix, inner, suffix = match.groups()
    limit = min(budget, MAX_OUTPUT_BYTES + len((prefix + suffix).encode("utf-8")))
    try:
        value = json.loads(inner)
        if not isinstance(value, dict) or value.get("status") not in {"ok", "unavailable"}:
            raise ValueError("invalid retained read")
        canonical_json(value)
        if (len(payload.encode("utf-8")) <= limit
                and (tool_name not in _REVIEW_READ_TOOLS or _review_page_fits(tool_name, value, MAX_OUTPUT_BYTES))):
            return payload, {}
        failure = _page_failure(tool_name, value, "page_too_large")
    except (ValueError, TypeError, RecursionError):
        failure = _page_failure(tool_name, {}, "result_invalid")
    failure = _bounded_failure(failure, lambda candidate:
        len((prefix + canonical_json(candidate) + suffix).encode("utf-8")) <= limit
        and (tool_name not in _REVIEW_READ_TOOLS or _review_page_fits(tool_name, candidate, MAX_OUTPUT_BYTES)))
    return prefix + canonical_json(failure) + suffix, {"failure": failure["error_code"]}


def retained_read_reducer(tool_name):
    return partial(_reduce, tool_name.removeprefix("tool_"))
