"""Insert a historical policy receipt in a synthetic store, without approving anything."""

import hashlib
import json

from src.ticker_identity_transition import TickerIdentityTransitionStore


def seed_policy_receipt(conn, preview, at):
    policy, rule, version, provenance = conn.execute(
        "SELECT r.policy_version,a.rule_id,a.rule_version,a.decision_provenance_sha256 "
        "FROM security_lifecycle_assessments a JOIN security_lifecycle_automation_runs r "
        "ON r.run_id=a.automation_run_id WHERE a.assessment_id=?", (preview["assessment_id"],)
    ).fetchone()
    key = hashlib.sha256("\0".join(("ticker-identity-transition-v1", preview["case_id"],
                                    preview["assessment_id"], preview["transition_kind"])).encode()).hexdigest()
    transition_id = "fixture_" + key
    conn.execute(
        "INSERT INTO ticker_identity_transitions (transition_id,case_id,assessment_id,proposal_ids_json,"
        "transition_dedupe_key,kind,status,source_ticker,successor_ticker,execute_on,priority_resolution,"
        "unhide_successor,approved_observation_fingerprint_sha256,approved_assessment_fingerprint_sha256,"
        "approved_preview_sha256,approved_preview_json,approved_at,updated_at,approval_authority,"
        "automation_policy_version,rule_id,rule_version,decision_provenance_sha256) "
        "VALUES (?,?,?,?,?,?,'approved',?,?,?,?,?,?,?,?,?,?,?,'automation_policy',?,?,?,?)",
        (transition_id, preview["case_id"], preview["assessment_id"], json.dumps(preview["proposal_ids"]),
         key, preview["transition_kind"], preview["source_ticker"], preview.get("successor_ticker"),
         preview["execute_on"], preview["effects"]["priority"].get("resolution"),
         int(preview["effects"]["suppression"].get("unhide_successor", False)),
         preview["observation_fingerprint_sha256"], preview["assessment_fingerprint_sha256"],
         preview["preview_sha256"], json.dumps(preview, sort_keys=True), at, at, policy, rule, version, provenance))
    conn.commit()
    return TickerIdentityTransitionStore(conn).get(transition_id)
