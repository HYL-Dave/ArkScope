"""Reviewed token reservations, not live pricing or subscription billing claims."""

from datetime import date
from decimal import Decimal, ROUND_CEILING
import math
from typing import Annotated, Literal

from pydantic import Field, model_validator

from src.model_capabilities import capability_for
from src.sa.article_review_route import ReviewRecord


Text = Annotated[str, Field(min_length=1, max_length=2048)]
Positive = Annotated[int, Field(gt=0)]
Rate = Annotated[float, Field(gt=0)]


class PriceEstimate(ReviewRecord):
    provider: Literal["openai", "anthropic"] | None = None
    model: Text | None = None
    source: Text | None = None
    as_of: date | None = None
    method: Text = "unknown"
    amount_usd: Annotated[float, Field(ge=0)] | None = None

    @model_validator(mode="after")
    def known_price_needs_provenance(self):
        if self.amount_usd is not None and (
                None in (self.provider, self.model, self.source, self.as_of) or self.method == "unknown"):
            raise ValueError("review_price_provenance_required")
        return self


class ClaudePriceBasis(ReviewRecord):
    # Trusted, explicitly reviewed minima across ALL normalized token categories,
    # including cached/image input and reasoning output. No shipped rate defaults.
    provider: Literal["openai", "anthropic"]
    model: Text
    source: Text
    as_of: date
    method: Text
    input_usd_per_million_tokens_min: Rate
    output_usd_per_million_tokens_min: Rate


class TokenReservation(ReviewRecord):
    input_tokens: Positive
    output_tokens: Positive
    assurance: Literal["CONSERVATIVE", "APPROXIMATE"]
    method: Literal["registry_context_limit_plus_requested_output",
                    "registry_context_limit_plus_requested_output_siwc_no_server_output_cap",
                    "registry_context_limit_plus_requested_output_claude_no_sdk_run_ceiling",
                    "run_budget_price_minima_plus_one_request"]


def check_price_model(estimate, route):
    if estimate is not None and estimate.model is not None and (
            estimate.provider, estimate.model) != (route.provenance.provider, route.provenance.model):
        raise ValueError("review_price_model_mismatch")


def effective_output_cap(route):
    pair = route.provenance
    cap = capability_for(pair.model)
    harness = route.receipt.limits.max_output_tokens
    if (cap is None or cap.id != pair.model or cap.provider != pair.provider
            or cap.max_output is None or type(harness) is not int or harness <= 0):
        raise ValueError("review_token_exact_model_required")
    output = min(cap.max_output, harness)
    if pair.adapter == "claude":
        from src.auth_drivers.claude_agent_sdk_runtime import review_request_output_cap
        output = review_request_output_cap(pair.model, output)
    return output


def token_reservation(route, *, max_output_tokens, claude_price_basis=None):
    pair = route.provenance
    cap = capability_for(pair.model)
    # capability_for also admits aliases/prefix variants. Those are not exact
    # reviewed bounds for this policy; do not inherit their context ceilings.
    if cap is None or cap.id != pair.model or cap.provider != pair.provider or cap.context_limit <= 0:
        raise ValueError("review_token_exact_model_required")
    if (type(max_output_tokens) is not int or max_output_tokens <= 0
            or cap.max_output is None or max_output_tokens > cap.max_output):
        raise ValueError("review_output_tokens_limit")
    if pair.adapter == "chatgpt":
        # SIWC has no server output token cap. Retain the approved local control
        # as a planning reservation, not a bound on generated or billed tokens.
        return TokenReservation(input_tokens=cap.context_limit, output_tokens=max_output_tokens,
            assurance="APPROXIMATE",
            method="registry_context_limit_plus_requested_output_siwc_no_server_output_cap")
    if pair.adapter != "claude":
        return TokenReservation(input_tokens=cap.context_limit, output_tokens=max_output_tokens,
            assurance="CONSERVATIVE", method="registry_context_limit_plus_requested_output")
    budget = route.receipt.limits.max_budget_usd
    if budget is None:
        check_price_model(claude_price_basis, route)
        # SDK continuations may exceed this planning estimate; account for actual usage.
        return TokenReservation(input_tokens=cap.context_limit, output_tokens=max_output_tokens,
            assurance="APPROXIMATE",
            method="registry_context_limit_plus_requested_output_claude_no_sdk_run_ceiling")
    if type(budget) not in (int, float) or not math.isfinite(budget) or budget <= 0:
        raise ValueError("review_execution_budget_required")
    if claude_price_basis is None:
        raise ValueError("review_price_basis_required")
    check_price_model(claude_price_basis, route)
    # The CLI may cross B on its last internal request. Reserve B converted at
    # reviewed minimum rates plus a full request in EACH dimension. This is an
    # APPROXIMATION, never a server-enforced whole-run token guarantee.
    def tokens(rate):
        value = Decimal(str(budget)) * 1_000_000 / Decimal(str(rate))
        return int(value.to_integral_value(rounding=ROUND_CEILING))
    return TokenReservation(
        input_tokens=tokens(claude_price_basis.input_usd_per_million_tokens_min) + cap.context_limit,
        output_tokens=tokens(claude_price_basis.output_usd_per_million_tokens_min) + max_output_tokens,
        assurance="APPROXIMATE", method="run_budget_price_minima_plus_one_request")


def require_token_ledger(state):
    """Fail closed on legacy/incomplete accounting; never synthesize headroom."""
    if state is None:
        return
    if state.get("kind") != "execution_v2" or not isinstance(state.get("token_reservations"), dict):
        raise ValueError("review_token_ledger_invalid")
    used = state.get("usage", {})
    for field in ("input_tokens", "output_tokens", "reserved_input_tokens", "reserved_output_tokens"):
        if type(used.get(field)) is not int or used[field] < 0:
            raise ValueError("review_token_ledger_invalid")
    totals = dict(input_tokens=0, output_tokens=0, reserved_input_tokens=0, reserved_output_tokens=0)
    try:
        for entry in state["token_reservations"].values():
            reservation = TokenReservation.model_validate(entry["reservation"])
            for dimension in ("input_tokens", "output_tokens"):
                actual = entry[dimension]
                if actual is None:
                    totals["reserved_" + dimension] += getattr(reservation, dimension)
                elif type(actual) is int and actual >= 0:
                    totals[dimension] += actual
                else:
                    raise ValueError("review_token_ledger_invalid")
    except (KeyError, TypeError, ValueError):
        raise ValueError("review_token_ledger_invalid") from None
    if any(used[field] != total for field, total in totals.items()):
        raise ValueError("review_token_ledger_invalid")
