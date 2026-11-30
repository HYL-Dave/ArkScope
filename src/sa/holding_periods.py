"""Pure dated interval reducer, with stable periods and positive exit evidence."""

from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from dataclasses import asdict, replace
from datetime import datetime
from zoneinfo import ZoneInfo

from src.sa.portfolio_observation import (
    HoldingProjection, HoldingTransition, IdentityView, PickObservation, PortfolioPair,
    digest, instant, validate_pair,
)


def semantic_membership(projection: HoldingProjection) -> dict:
    return {tid: {k: v for k, v in tranche.items() if k != "last_current_at"}
            for tid, tranche in sorted(projection.tranches.items())}


def _normalize(rows, identities):
    tranches = {}
    alias_sales = defaultdict(lambda: defaultdict(set))
    for row in rows:
        lid = row.lineage_id
        security = identities.securities.get(lid)
        tid = identities.economic_tranche_by_lineage.get(lid)
        if (lid in identities.exclusions or not security or not tid
                or row.security_key != security):
            raise ValueError("sa_holding_identity_unresolved")
        current = row.portfolio_status == "current"
        tranche = tranches.setdefault(tid, {
            "lineage_ids": [], "security_key": security, "picked_date": row.picked_date,
            "closed_dates": [], "current": False, "last_current_at": None,
        })
        if lid in identities.terminal_lineages:
            if current:
                raise ValueError("sa_holding_identity_unresolved")
            tranche["terminal"] = True
        if (tranche["security_key"] != security or tranche["picked_date"] != row.picked_date
                or current and tranche["current"]):
            raise ValueError("sa_holding_identity_unresolved")
        tranche["lineage_ids"] = sorted(set(tranche["lineage_ids"]) | {lid})
        tranche["current"] |= current
        if not current:
            tranche["closed_dates"] = sorted(set(tranche["closed_dates"]) | {row.closed_date})
            alias_sales[tid][lid].add(row.closed_date)
    for sales in alias_sales.values():
        if len({tuple(sorted(dates)) for dates in sales.values()}) > 1:
            raise ValueError("sa_holding_identity_unresolved")
    return tranches


def _combine(previous, observed, at):
    result = deepcopy(previous.tranches) if previous else {}
    for tid, tranche in observed.items():
        old = result.get(tid)
        if old:
            if (old["security_key"], old["picked_date"]) != (tranche["security_key"], tranche["picked_date"]):
                raise ValueError("sa_holding_identity_unresolved")
            if not old["current"] and tranche["current"]:
                raise ValueError("sa_holding_boundary_conflict")
            if (not old["current"] and tranche["closed_dates"]
                    and max(tranche["closed_dates"]) > max(old["closed_dates"])):
                raise ValueError("sa_holding_boundary_conflict")
            tranche = {**tranche, "lineage_ids": sorted(set(old["lineage_ids"] + tranche["lineage_ids"])),
                       "closed_dates": sorted(set(old["closed_dates"] + tranche["closed_dates"])),
                       "last_current_at": old["last_current_at"]}
            if old.get("terminal"):
                tranche["terminal"] = True
            if "identity_tranche_key" in old:
                tranche["identity_tranche_key"] = old["identity_tranche_key"]
        result[tid] = deepcopy(tranche)
    # Absence is usable only with a compatible dated sale, never an old trim.
    for tid, tranche in result.items():
        current = bool(observed.get(tid, {}).get("current"))
        if previous and previous.tranches.get(tid, {}).get("current") and not current:
            last_day = instant(previous.tranches[tid]["last_current_at"]).astimezone(
                ZoneInfo("America/New_York")).date().isoformat()
            if not tranche["closed_dates"] or max(tranche["closed_dates"]) < last_day:
                raise ValueError("sa_holding_exit_evidence_missing")
            if max(tranche["closed_dates"]) in previous.tranches[tid]["closed_dates"]:
                raise ValueError("sa_holding_exit_evidence_missing")
        tranche["current"] = current
        if current:
            tranche["last_current_at"] = at
    return result


def _periods(tranches, previous, pair, observed_at, *, origin_key=None):
    by_security = defaultdict(list)
    for tid, t in tranches.items():
        by_security[t["security_key"]].append((t["picked_date"], tid, t))
    old_ids = {}
    if previous:
        old_ids = {tid: pid for pid, p in previous.periods.items() for tid in p["tranche_ids"]}
    result = {}
    for security, values in sorted(by_security.items()):
        groups = []
        for start, tid, t in sorted(values):
            end = None if t["current"] else max(t["closed_dates"])
            if not groups or groups[-1]["end"] is not None and start > groups[-1]["end"]:
                groups.append({"start": start, "end": end, "ids": [tid], "touch": False})
            else:
                g = groups[-1]
                g["touch"] |= start == g["end"]
                g["ids"].append(tid)
                g["end"] = None if end is None or g["end"] is None else max(end, g["end"])
        for group in groups:
            prior_ids = {old_ids[tid] for tid in group["ids"] if tid in old_ids}
            if len(prior_ids) > 1:
                raise ValueError("sa_holding_boundary_conflict")
            origin = origin_key if origin_key is not None else [pair.ledger_id, pair.pair_id]
            pid = next(iter(prior_ids)) if prior_ids else digest(
                ["sa-holding-period-v1", *origin, security, group["ids"][0]])
            old = previous.periods.get(pid) if previous else None
            result[pid] = {
                "period_id": pid, "security_key": security,
                "state": "current" if group["end"] is None else "closed",
                "entry_date": group["start"], "exit_date": group["end"],
                "precision": "date", "source": old["source"] if old else
                "paired_observation" if previous and group["end"] is None else "portfolio_dates_reconstructed",
                "first_observed_at": old["first_observed_at"] if old else observed_at,
                "tranche_ids": sorted(group["ids"]),
                "boundary_reasons": ["date_grain_boundary"] if group["touch"] else [],
            }
    return result


def _extend_identity_references(previous, rows, identities):
    # Only approved aliases may rebind prior holdings. Keep economic keys stable
    # so old member references and baseline/event replay require no rewriting.
    if previous is None:
        return previous, identities, set()
    projected = deepcopy(previous)
    bindings = dict(identities.economic_tranche_by_lineage)
    targets = defaultdict(list)
    for tid, tranche in previous.tranches.items():
        security = tranche["security_key"]
        target = security if tranche.get("terminal") else identities.security_references.get(security, security)
        targets[target].append((tid, tranche))
    blocked = set()
    for target, members in targets.items():
        renaming = any(t["security_key"] != target for _, t in members)
        if not renaming and not any("identity_tranche_key" in t for _, t in members):
            continue
        dated = defaultdict(list)
        for tid, tranche in members:
            dated[tranche["picked_date"]].append((tid, tranche))
        candidates = [r for r in rows if identities.securities.get(r.lineage_id) == target]
        updates = []
        for day, old in dated.items():
            matches = [r for r in candidates if r.picked_date == day]
            keys = {bindings.get(r.lineage_id) for r in matches}
            if (len(old) != 1 or renaming and (len(keys) != 1 or None in keys or not matches)
                    or any(r.lineage_id in identities.exclusions or r.security_key != target for r in matches)):
                blocked.update({target} | {t["security_key"] for _, t in members})
                break
            tid, tranche = old[0]
            if renaming:
                updates.append((tid, target, next(iter(keys))))
            else:
                expected = tranche.get("identity_tranche_key")
                if expected is None:
                    continue
                matches = [r for r in matches if bindings.get(r.lineage_id) == expected]
            for row in matches:
                bindings[row.lineage_id] = tid
        else:
            for tid, security, key in updates:
                projected.tranches[tid].update(security_key=security, identity_tranche_key=key)
            for period in projected.periods.values():
                if any(tid in period["tranche_ids"] for tid, _, _ in updates):
                    period["security_key"] = target
    return projected, replace(identities, economic_tranche_by_lineage=bindings), blocked


def _reduce_securities(previous, rows, identities, pair, at):
    original = previous
    previous, identities, blocked = _extend_identity_references(previous, rows, identities)
    groups = defaultdict(list)
    old_by_lineage = {lid: (tid, t["security_key"]) for tid, t in previous.tranches.items()
                      for lid in t["lineage_ids"]} if previous else {}
    unbound = set()
    tranche_owners = defaultdict(set)
    if previous:
        for tid, tranche in previous.tranches.items():
            tranche_owners[tid].add(tranche["security_key"])
    for row in rows:
        lid = row.lineage_id
        security = identities.securities.get(lid)
        tid = identities.economic_tranche_by_lineage.get(lid)
        old = old_by_lineage.get(lid)
        if security:
            groups[security].append(row)
            if tid:
                tranche_owners[tid].add(security)
        if (lid in identities.exclusions or not security or not tid or row.security_key != security
                or old and old != (tid, security)):
            # Freeze both sides of a disputed binding. Never let excluding a row
            # make another tranche of that security appear fully closed.
            affected = {s for s in (security, old[1] if old else None) if s}
            blocked.update(affected)
            if not affected:
                unbound.add(lid)
    for owners in tranche_owners.values():
        if len(owners) > 1:
            blocked.update(owners)
    uncertainties = [{"lineage_ids":[lid], "security_key":None, "state":"uncertain",
                      "reason_code":"sa_holding_identity_unresolved"} for lid in sorted(unbound)]
    securities = set(groups) | ({t["security_key"] for t in previous.tranches.values()} if previous else set())
    tranches, periods = {}, {}
    for security in sorted(securities):
        prior = replace(previous,
            tranches={tid:t for tid, t in previous.tranches.items() if t["security_key"] == security},
            periods={pid:p for pid, p in previous.periods.items() if p["security_key"] == security}) if previous else None
        part = groups[security]
        try:
            if security in blocked:
                raise ValueError("sa_holding_identity_unresolved")
            observed = _normalize(part, identities)
            merged = _combine(prior, observed, instant(pair.current.observed_at).isoformat())
            grouped = _periods(merged, prior, pair, at)
        except ValueError as exc:
            if str(exc) not in {"sa_holding_identity_unresolved", "sa_holding_exit_evidence_missing",
                                "sa_holding_boundary_conflict"}:
                raise
            merged = {tid:deepcopy(original.tranches[tid]) for tid in prior.tranches} if prior else {}
            grouped = {pid:deepcopy(original.periods[pid]) for pid in prior.periods} if prior else {}
            lids = {r.lineage_id for r in part} | {lid for t in merged.values() for lid in t["lineage_ids"]}
            uncertainties.append({"lineage_ids":sorted(lids), "security_key":security,
                "state":"exit_unresolved" if str(exc) == "sa_holding_exit_evidence_missing" else "uncertain",
                "reason_code":str(exc)})
        tranches.update(merged)
        periods.update(grouped)
    return tranches, periods, uncertainties


def _events(previous, projection, at):
    if previous is None:
        return ()
    events = []
    old = previous.tranches
    for pid, period in sorted(projection.periods.items()):
        changed = {tid: projection.tranches[tid] for tid in period["tranche_ids"]
                   if tid not in old or {k:v for k,v in old[tid].items() if k != "last_current_at"}
                   != {k:v for k,v in projection.tranches[tid].items() if k != "last_current_at"}}
        if not changed:
            continue
        prior_period = previous.periods.get(pid)
        proposals = []
        if prior_period and prior_period["state"] == "current" and period["state"] == "closed":
            proposals.append(("exit", period["exit_date"], pid))
        else:
            for tid, tranche in sorted(changed.items()):
                if tid not in old and not tranche["current"]:
                    proposals.append(("history_reconstruction", max(tranche["closed_dates"]), tid))
                    continue
                if tid not in old:
                    was_held = prior_period is not None
                    earlier_closed = any(p["security_key"] == period["security_key"]
                                         and p["exit_date"] and p["exit_date"] < tranche["picked_date"]
                                         for p in previous.periods.values())
                    kind = "addition" if was_held else "reentry" if earlier_closed else "entry"
                    proposals.append((kind, tranche["picked_date"], tid))
                for sale in sorted(set(tranche["closed_dates"]) - set(old.get(tid, {}).get("closed_dates", []))):
                    if tid in old and not old[tid]["current"]:
                        proposals.append(("history_reconstruction", sale, tid))
                    else:
                        proposals.append(("trim", sale, tid))
        for kind, effective, subject in proposals:
            events.append({"kind": kind, "period_id": pid,
                           "source_key": digest(["sa-holding-event-v1", pid, kind, effective, subject]),
                           "effective_date": effective, "precision": "date",
                           "first_observed_at": at, "source": "portfolio_dates_reconstructed"
                           if kind == "history_reconstruction" else "paired_observation",
                           "membership_delta": deepcopy(changed), "correction_reference": None})
        if not proposals:
            # An admitted alias extends references, not the economic holding.
            events.append({"kind": "identity_reference", "period_id": pid,
                           "source_key": digest(["sa-holding-reference-v1", pid, changed]),
                           "effective_date": None, "precision": "date",
                           "first_observed_at": at, "source": "paired_observation",
                           "membership_delta": deepcopy(changed), "correction_reference": None})
    return tuple(events)


def plan_period_transition(previous: HoldingProjection | None, pair: PortfolioPair,
                           rows: tuple[PickObservation, ...], identities: IdentityView, *,
                           now: datetime, interval_seconds: int = 7200) -> HoldingTransition:
    reasons = validate_pair(pair, rows, now=now, interval_seconds=interval_seconds)
    if reasons:
        return HoldingTransition("unavailable", reasons, previous, (), False)
    try:
        at = max(instant(pair.current.observed_at), instant(pair.closed.observed_at)).isoformat()
        if previous and instant(at) < instant(previous.last_pair["observed_at"]):
            raise ValueError("sa_portfolio_pair_stale")
        tranches, periods, uncertainties = _reduce_securities(previous, rows, identities, pair, at)
        projected = HoldingProjection(
            previous.baseline_id if previous else digest(["sa-portfolio-baseline-v1", pair.ledger_id, pair.pair_id]),
            periods, tranches, previous.semantic_revision if previous else 0,
            {"pair_id": pair.pair_id, "ledger_id": pair.ledger_id, "generation": pair.generation,
             "observed_at": at, "proof_sha256": digest(asdict(pair))}, identities.fingerprint, uncertainties,
        )
        changed = (previous is None or semantic_membership(projected) != semantic_membership(previous)
                   or periods != previous.periods or uncertainties != previous.uncertainties)
        projected = replace(projected, semantic_revision=projected.semantic_revision + int(changed))
        return HoldingTransition("admitted", (), projected, _events(previous, projected, at), changed)
    except (ValueError, KeyError, TypeError) as exc:
        code = str(exc) if isinstance(exc, ValueError) and str(exc).startswith("sa_") else "sa_holding_identity_unresolved"
        return HoldingTransition("unavailable", (code,), previous, (), False)
