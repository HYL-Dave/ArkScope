"""Revalidate previously recorded human approvals; no new adoptions."""

from datetime import timedelta
import hashlib
import json
import sqlite3

from src.lifecycle_investigation.adoption import prepare_on_connection, read_on_connection, validated_read
from src.lifecycle_investigation.schema import verify_journal
from src.security_lifecycle_investigation import SecurityLifecycleInvestigationStore
from src.security_lifecycle_provider_authority import evidence_dict, validate_provider_material
from src.security_lifecycle_provider_snapshot import instant
from src.security_lifecycle_provider_store import ProviderCheckStore
from src.security_lifecycle_review import (
    _FINDING_FIELDS, packet_digest,
)


def assessment_id_for(run_id):
    return "sla_web_" + hashlib.sha256(run_id.encode()).hexdigest()[:32]


def acceptance_for(conn, assessment_id):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='lifecycle_investigation_acceptances'").fetchone():
        return None
    row = conn.execute("SELECT * FROM lifecycle_investigation_acceptances WHERE assessment_id=?", (assessment_id,)).fetchone()
    if row is None:
        return None
    verify_journal(conn)
    value = dict(row)
    packet = json.loads(value["packet_json"])
    if (packet_digest(packet) != value["packet_sha256"] or packet.get("packet_sha256") != value["packet_sha256"]
            or packet.get("assessment_id") != assessment_id or packet.get("lane") != "investigation"
            or packet.get("web", {}).get("run_id") != value["run_id"] or value["actor"] != "attended_user"):
        raise ValueError("web_acceptance_invalid")
    return {**value, "packet": packet}


def _adoption_values(run, *, evidence_sha256, revision):
    finding = run["finding"].finding
    kind = run["finding"].action
    values = {key: None for key in _FINDING_FIELDS}
    values.update(conclusion="Attended adoption of the cited Web investigation.", impact_summary=finding.summary,
                  relevance="direct_tracked_security", confidence="high", outcomes=[
                      "listing_ended" if kind == "terminal_delisting" else "symbol_changed" if kind == "symbol_continuation" else "undetermined"],
                  successor_ticker=finding.successor_ticker, effective_date=finding.effective_date)
    values.update(assessment_id=assessment_id_for(run["run_id"]), case_id=run["case_id"], revision=revision, author="human",
                  observation_fingerprint_sha256=run["observation_sha256"], evidence_set_sha256=evidence_sha256)
    return values


def _provider_veto(conn, run, *, at):
    """A failed lookup is not a veto; positive contrary identity/trading is."""
    check = ProviderCheckStore.latest_for_connection(conn, run["request"].ticker)
    if check is None:
        return (), None
    rows, blockers = [], set()
    request, finding = run["request"], run["finding"].finding
    for raw in check["evidence"]:
        item = evidence_dict(raw)
        validate_provider_material(item)
        if item["kind"] != "listing_directory_snapshot":
            continue
        locator = item["source_locator"]
        if locator.get("snapshot_complete") is True:
            rows.append((locator, instant(item["retrieved_at"])))
    source = [(row, observed) for row, observed in rows if row.get("candidate_ticker") == request.ticker]
    for field in ("issuer_cik", "composite_figi"):
        known = {row[field] for row, _ in source if row.get(field)}
        expected = getattr(request, field)
        if len(known) > 1 or (expected is not None and known and known != {expected}):
            blockers.add("web_security_identity_conflict")
    if finding.timing == "completed":
        for row, observed in source:
            if (row.get("listing_status") == "active" and instant(at) - timedelta(days=3) <= observed <= instant(at)
                    and (finding.effective_date is None or observed.date().isoformat() >= finding.effective_date)):
                blockers.add("web_active_listing_conflict")
    if finding.event_kind == "symbol_continuation":
        old_ids = {row["composite_figi"] for row, _ in source if row.get("composite_figi")}
        new_ids = {row["composite_figi"] for row, _ in rows if row.get("candidate_ticker") == finding.successor_ticker and row.get("composite_figi")}
        if old_ids and new_ids and (len(old_ids | new_ids) != 1):
            blockers.add("web_security_identity_conflict")
    return tuple(sorted(blockers)), check["digest"]


def _freshness(run, at):
    when = instant(at)
    times = [instant(run["finished_at"]), *(instant(page.retrieved_at) for page in run["pages"].values())]
    return () if times and all(when - timedelta(days=3) <= observed <= when for observed in times) else ("web_finding_stale",)


def validated_adoption_read(service, *, assessment_id, conn=None):
    if conn is None:
        with service._profile_connection(write=False) as owned:
            return validated_adoption_read(service, assessment_id=assessment_id, conn=owned)
    if conn.in_transaction:
        raise RuntimeError("caller_transaction_open")
    conn.row_factory = sqlite3.Row
    accepted = acceptance_for(conn, assessment_id)
    return (None if accepted is None else
            validated_read(service.profile_db_path, accepted["run_id"]))


def investigation_transition_guard(conn, *, assessment, observation_sha256, transition_kind, successor_ticker, at,
                         automation=False, confirmation=None, require_confirmation=False, web_read=None):
    """None means the ordinary lane. An investigation adoption cannot fall through."""
    identity = assessment["assessment_id"]
    accepted = acceptance_for(conn, identity)
    if accepted is None:
        return ("web_acceptance_required",) if identity.startswith("sla_web_") else None
    packet = accepted["packet"]
    run = read_on_connection(conn, accepted["run_id"], validated=web_read)
    expected = packet["assessment_material"]
    blockers = []
    if require_confirmation and not isinstance(confirmation, dict):
        blockers.append("web_acceptance_required")
    if (automation or assessment.get("acceptance_authority") != "human" or assessment.get("status") != "accepted"
            or any(assessment.get(key) != value for key, value in expected.items())
            or packet["ready"] is not True or packet["block_reasons"] or packet["action"] != transition_kind
            or packet["finding"]["successor_ticker"] != successor_ticker
            or packet.get("source_gaps", []) != run["source_gaps"]
            or packet["observation_fingerprint_sha256"] != observation_sha256
            or identity != assessment_id_for(run["run_id"]) or run["finding"].action != transition_kind
            or run["result_sha256"] != packet["web"]["result_sha256"] or run["header_sha256"] != packet["web"]["header_sha256"]):
        blockers.append("web_acceptance_invalid")
    if confirmation is not None and (confirmation.get("packet_sha256") != accepted["packet_sha256"]
                                      or confirmation.get("actor") != "attended_user"):
        blockers.append("web_acceptance_invalid")
    current = SecurityLifecycleInvestigationStore(conn)
    if current._evidence_set_sha256(run["case_id"]) != packet["evidence_set_sha256"]:
        blockers.append("web_evidence_changed")
    latest = conn.execute("SELECT assessment_id FROM security_lifecycle_assessments WHERE case_id=? ORDER BY revision DESC LIMIT 1", (run["case_id"],)).fetchone()
    if latest[0] != identity:
        blockers.append("assessment_superseded")
    vetoes, provider_digest = _provider_veto(conn, run, at=at)
    blockers.extend(vetoes)
    if provider_digest != packet["provider_check_sha256"]:
        blockers.append("web_observation_changed")
    blockers.extend(_freshness(run, at))
    return tuple(sorted(set(blockers)))
