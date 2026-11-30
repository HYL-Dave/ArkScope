"""Pure admission contracts for paired Alpha Picks observations."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class PickObservation:
    lineage_id: int
    symbol: str
    picked_date: str
    portfolio_status: str
    closed_date: str | None
    security_key: str
    holding_pct: Decimal | float | str | None


@dataclass(frozen=True)
class ScopeEvidence:
    scope: str
    observed_at: str
    snapshot_ts: str
    rows_sha256: str
    visible_data_rows: int
    parsed_count: int
    skipped_count: int
    weight_sum: str | None
    minimum_weight: str | None
    admission_basis: str
    pair_id: str
    ledger_id: str
    generation: int
    expected_revision: int = 0


@dataclass(frozen=True)
class PortfolioPair:
    pair_id: str
    ledger_id: str
    generation: int
    current: ScopeEvidence
    closed: ScopeEvidence


@dataclass(frozen=True)
class IdentityView:
    securities: dict[int, str]
    economic_tranche_by_lineage: dict[int, str]
    fingerprint: str
    exclusions: tuple[int, ...] = ()
    terminal_lineages: tuple[int, ...] = ()
    security_references: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class HoldingProjection:
    baseline_id: str
    periods: dict[str, dict]
    tranches: dict[str, dict]
    semantic_revision: int
    last_pair: dict
    identity_fingerprint: str
    uncertainties: list[dict] = field(default_factory=list)


@dataclass(frozen=True)
class HoldingTransition:
    status: str
    reason_codes: tuple[str, ...]
    projection: HoldingProjection | None
    events: tuple[dict, ...]
    semantic_changed: bool


def digest(value: object) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                         allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def instant(value: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError("timestamp_invalid")
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("timestamp_naive")
    return result.astimezone(timezone.utc)


def calendar_date(value: str) -> date:
    if not isinstance(value, str) or len(value) != 10:
        raise ValueError("date_invalid")
    return date.fromisoformat(value)


def weight(value: object) -> Decimal:
    if isinstance(value, bool) or value is None:
        raise ValueError("weight_invalid")
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError("weight_invalid") from exc
    if not result.is_finite() or result < 0 or result > 100:
        raise ValueError("weight_invalid")
    return result


def decimal_text(value: Decimal) -> str:
    return format(value.normalize(), "f")


def rows_digest(rows: tuple[PickObservation, ...]) -> str:
    values = [{"lineage_id": r.lineage_id, "symbol": r.symbol,
               "picked_date": r.picked_date, "portfolio_status": r.portfolio_status,
               "closed_date": r.closed_date,
               "holding_pct": decimal_text(weight(r.holding_pct))
               if r.portfolio_status == "current" else None} for r in rows]
    return digest(sorted(values, key=lambda v: json.dumps(v, sort_keys=True)))


def validate_pair(pair: PortfolioPair, rows: tuple[PickObservation, ...], *,
                  now: datetime, interval_seconds: int = 7200) -> tuple[str, ...]:
    reasons = set()
    try:
        if (now.tzinfo is None or now.utcoffset() is None
                or type(interval_seconds) is not int or interval_seconds <= 0
                or type(pair.generation) is not int or pair.generation < 1
                or not pair.pair_id or not pair.ledger_id):
            raise ValueError
        today = now.astimezone(ZoneInfo("America/New_York")).date()
        seen = set()
        for row in rows:
            if (type(row.lineage_id) is not int or row.lineage_id <= 0
                    or not isinstance(row.symbol, str) or not row.symbol.strip()
                    or row.portfolio_status not in {"current", "closed"}):
                raise ValueError
            start = calendar_date(row.picked_date)
            if start > today:
                raise ValueError
            if row.portfolio_status == "closed":
                if not start <= calendar_date(row.closed_date) <= today:
                    raise ValueError
            elif row.closed_date is not None:
                raise ValueError
            key = (row.lineage_id, row.portfolio_status, row.closed_date)
            if key in seen:
                raise ValueError
            seen.add(key)
        stamps = []
        for scope, proof in (("current", pair.current), ("closed", pair.closed)):
            expected_basis = "current_weight_v1" if scope == "current" else "closed_positive_rows"
            if proof.scope != scope or proof.admission_basis != expected_basis:
                reasons.add("sa_portfolio_pair_incomplete")
            if (type(proof.generation) is not int or
                    (proof.pair_id, proof.ledger_id, proof.generation) !=
                    (pair.pair_id, pair.ledger_id, pair.generation)):
                reasons.add("sa_portfolio_pair_mixed_generation")
            if type(proof.expected_revision) is not int or proof.expected_revision < 0:
                reasons.add("sa_portfolio_pair_incomplete")
            observed, snapshot = instant(proof.observed_at), instant(proof.snapshot_ts)
            stamps.append(observed)
            if not observed <= snapshot <= now or (now-observed).total_seconds() > 2*interval_seconds:
                reasons.add("sa_portfolio_pair_stale")
            part = tuple(r for r in rows if r.portfolio_status == scope)
            counts = (proof.visible_data_rows, proof.parsed_count, proof.skipped_count)
            if (any(type(c) is not int or c < 0 for c in counts)
                    or proof.skipped_count != 0 or proof.parsed_count != len(part)
                    or proof.visible_data_rows != proof.parsed_count + proof.skipped_count):
                reasons.add("sa_portfolio_rows_skipped")
            if scope == "current":
                try:
                    weights = [weight(r.holding_pct) for r in part]
                    total = sum(weights, Decimal(0))
                    minimum = min(weights) if weights else Decimal(0)
                    if (not weights or abs(total-100) > Decimal("0.1")
                            or Decimal(str(proof.weight_sum)) != total
                            or Decimal(str(proof.minimum_weight)) != minimum):
                        reasons.add("sa_portfolio_weight_invalid")
                except (ValueError, InvalidOperation):
                    reasons.add("sa_portfolio_weight_invalid")
            try:
                if rows_digest(part) != proof.rows_sha256:
                    reasons.add("sa_portfolio_pair_source_changed")
            except ValueError:
                reasons.add("sa_portfolio_weight_invalid")
        if abs((stamps[0]-stamps[1]).total_seconds()) > 300:
            reasons.add("sa_portfolio_pair_stale")
    except (AttributeError, TypeError, ValueError, OverflowError, InvalidOperation):
        reasons.add("sa_portfolio_pair_incomplete")
    return tuple(sorted(reasons))
