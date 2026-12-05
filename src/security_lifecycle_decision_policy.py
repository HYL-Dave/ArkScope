"""Provider decision records, transition previews and stored receipt decoding."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal


AUTOMATION_POLICY_VERSION = "trusted-lifecycle-automation-v7"
RULE_VERSIONS = {
    "lifecycle.provider_listing_status": "3",
    "lifecycle.insufficient_identity_facts": "1",
    "lifecycle.ma_review": "1",
    "lifecycle.no_identity_change": "1",
    "lifecycle.simple_symbol_continuation": "1",
    "lifecycle.source_conflict": "1",
    "lifecycle.terminal_delisting": "1",
    "lifecycle.venue_transfer": "1",
}


@dataclass(frozen=True)
class AutomationDecision:
    decision_tier: Literal["verified_automatic", "review_suggested"]
    action_readiness: Literal[
        "not_applicable",
        "waiting_effective_date",
        "waiting_market_confirmation",
        "transition_eligible",
        "action_blocked",
    ]
    relevance: str
    confidence: str
    outcomes: tuple[str, ...]
    conclusion: str
    impact_summary: str
    successor_ticker: str | None
    destination_venue: str | None
    effective_date: str | None
    counterparty_name: str | None
    counterparty_ticker: str | None
    counterparty_cik: str | None
    consideration_currency: str | None
    cash_per_security_decimal: str | None
    exchange_ratio_decimal: str | None
    rule_id: str
    rule_version: str
    decision_issues: tuple[str, ...]
    transition_requested: bool


_DECISION_FIELDS = tuple(AutomationDecision.__dataclass_fields__)


def decision_context(decision: AutomationDecision) -> dict[str, object]:
    return {
        name: (
            list(value)
            if name in {"outcomes", "decision_issues"}
            else value
        )
        for name in _DECISION_FIELDS
        for value in (getattr(decision, name),)
    }


def persisted_terminal_decision(
    run: Mapping[str, object],
) -> tuple[AutomationDecision, str]:
    raw_context = run.get("query_context_json")
    if not isinstance(raw_context, str):
        raise ValueError("terminal_query_context")
    try:
        context = json.loads(raw_context)
    except json.JSONDecodeError as exc:
        raise ValueError("terminal_query_context") from exc
    if not isinstance(context, Mapping):
        raise ValueError("terminal_query_context")
    raw_decision = context.get("terminal_decision")
    provenance = context.get("terminal_decision_provenance_sha256")
    if not isinstance(raw_decision, Mapping) or set(raw_decision) != set(
        _DECISION_FIELDS
    ):
        raise ValueError("terminal_decision")
    values = dict(raw_decision)
    for name in ("outcomes", "decision_issues"):
        sequence = values.get(name)
        if not isinstance(sequence, list) or not all(
            isinstance(value, str) for value in sequence
        ):
            raise ValueError("terminal_decision")
        values[name] = tuple(sequence)
    if type(values.get("transition_requested")) is not bool:
        raise ValueError("terminal_decision")
    decision = AutomationDecision(**values)
    if decision_context(decision) != dict(raw_decision):
        raise ValueError("terminal_decision")
    if not isinstance(provenance, str) or len(provenance) != 64:
        raise ValueError("terminal_decision_provenance")
    return decision, provenance


def _text(value: object) -> str | None:
    if value is None:
        return None
    result = str(value).strip()
    return result or None


def _ticker(value: object) -> str | None:
    result = _text(value)
    return None if result is None else result.upper()


def _cik(value: object) -> str | None:
    result = _text(value)
    if result is None or not result.isdigit() or len(result) > 10:
        return None
    return result.zfill(10)


def _term(terms: Mapping[str, Any], name: str) -> str | None:
    return _text(terms.get(name))


def _decision(
    *,
    decision_tier: Literal["verified_automatic", "review_suggested"],
    action_readiness: Literal[
        "not_applicable",
        "waiting_effective_date",
        "waiting_market_confirmation",
        "transition_eligible",
        "action_blocked",
    ],
    relevance: str,
    confidence: str,
    outcomes: tuple[str, ...],
    conclusion: str,
    impact_summary: str,
    rule_id: str,
    successor_ticker: str | None = None,
    destination_venue: str | None = None,
    effective_date: str | None = None,
    terms: Mapping[str, Any] | None = None,
    decision_issues: Iterable[str] = (),
    transition_requested: bool = False,
) -> AutomationDecision:
    transaction = terms or {}
    return AutomationDecision(
        decision_tier=decision_tier,
        action_readiness=action_readiness,
        relevance=relevance,
        confidence=confidence,
        outcomes=outcomes,
        conclusion=conclusion,
        impact_summary=impact_summary,
        successor_ticker=successor_ticker,
        destination_venue=destination_venue,
        effective_date=effective_date,
        counterparty_name=_term(transaction, "counterparty_name"),
        counterparty_ticker=_ticker(transaction.get("counterparty_ticker")),
        counterparty_cik=_cik(transaction.get("counterparty_cik")),
        consideration_currency=(
            _text(transaction.get("consideration_currency")) or None
        ),
        cash_per_security_decimal=_term(transaction, "cash_per_security_decimal"),
        exchange_ratio_decimal=_term(transaction, "exchange_ratio_decimal"),
        rule_id=rule_id,
        rule_version=RULE_VERSIONS[rule_id],
        decision_issues=tuple(sorted(set(decision_issues))),
        transition_requested=transition_requested,
    )


def _preview(
    evaluator: Callable[[Mapping[str, object]], Mapping[str, object] | None],
    request: Mapping[str, object],
) -> tuple[bool, tuple[str, ...]]:
    result = evaluator(request)
    if not isinstance(result, Mapping):
        return False, ("preview:unavailable",)
    expected_kind = request["transition_kind"]
    if result.get("transition_kind") != expected_kind:
        return False, ("preview:kind_mismatch",)
    reasons = tuple(
        sorted({str(value) for value in result.get("block_reasons", ()) if str(value)})
    )
    if result.get("eligible") is True and not reasons:
        return True, ()
    return False, tuple(f"preview:{reason}" for reason in reasons) or (
        "preview:ineligible",
    )


__all__ = [
    "AUTOMATION_POLICY_VERSION",
    "RULE_VERSIONS",
    "AutomationDecision",
    "decision_context",
    "persisted_terminal_decision",
]
