"""Synthetic, dated portfolio evidence; never opens retained stores."""

from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal

from src.sa.portfolio_observation import (
    IdentityView, PickObservation, PortfolioPair, ScopeEvidence, rows_digest,
)


AT = datetime(2054, 10, 15, 15, tzinfo=timezone.utc)


def pick(lid=70, symbol="QXAT", picked="2051-01-01", status="current",
         closed=None, weight="100", security=None):
    return PickObservation(lid, symbol, picked, status, closed,
                           security or symbol, Decimal(weight) if weight is not None else None)


def identity(rows, *, aliases=None, fingerprint="identity-v1"):
    return IdentityView(
        {r.lineage_id: r.security_key for r in rows},
        aliases or {r.lineage_id: str(r.lineage_id) for r in rows},
        fingerprint, (),
    )


def pair(rows, *, now=AT, pair_id="task-1", generation=1):
    scopes = []
    for scope in ("current", "closed"):
        part = tuple(r for r in rows if r.portfolio_status == scope)
        weights = [Decimal(str(r.holding_pct)) for r in part] if scope == "current" else []
        scopes.append(ScopeEvidence(
            scope=scope, observed_at=now.isoformat(), snapshot_ts=now.isoformat(),
            rows_sha256=rows_digest(part), visible_data_rows=len(part),
            parsed_count=len(part), skipped_count=0,
            weight_sum=str(sum(weights)) if weights else None,
            minimum_weight=str(min(weights)) if weights else None,
            admission_basis="current_weight_v1" if scope == "current" else "closed_positive_rows",
            pair_id=pair_id, ledger_id="ledger-1", generation=generation,
        ))
    return PortfolioPair(pair_id, "ledger-1", generation, *scopes)


def scope_replace(proof, which="current", **changes):
    return replace(proof, **{which: replace(getattr(proof, which), **changes)})


def inventory_shape():
    """98 synthetic securities/107 tranches/99 periods, including two separated periods for one security."""
    rows = [pick(38, "QXAK", "2052-05-01", "closed", "2053-08-25", None),
            pick(39, "QXAK", "2054-02-17", weight="2")]
    rows += [pick(100+i, f"C{i}", "2053-01-01", weight="2") for i in range(47)]
    rows += [pick(200+i, f"X{i}", "2052-01-01", "closed", "2053-06-01", None)
             for i in range(50)]
    # Seven overlapping closed tranches add no holding periods.
    rows += [pick(300+i, f"X{i}", "2052-02-01", "closed", "2053-05-01", None)
             for i in range(7)]
    rows[2] = pick(70, "QXAT", "2051-01-01", weight="1")
    rows.append(pick(71, "QXAT", "2052-01-01", weight="1"))
    rows[1] = replace(rows[1], holding_pct=Decimal("6"))
    return tuple(rows)
