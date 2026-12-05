"""Read-only projection of recorded investigation results; never dispatches a worker."""

from src.security_lifecycle_provider_snapshot import instant


def project_job(row, *, at):
    binding = row["binding"]
    result = row["result"]
    status, failure = row["status"], row["failure_code"]
    if status == "running" and instant(row["lease_until"]) <= instant(at):
        status = "remote_outcome_unknown" if any(call["terminal"] is None for call in row["calls"]) else "failed"
        failure = "remote_outcome_unknown" if status == "remote_outcome_unknown" else "worker_interrupted"
    stats = result["stats"] if result else {"model_submissions": len(row["calls"]),
        "web_actions": sum(step["kind"] == "web_action" for step in row["steps"]),
        "sources": sum(step["kind"] == "source_captured" for step in row["steps"]),
        "http_requests": sum(step["payload"]["http_requests"] for step in row["steps"] if step["kind"] == "source_read"),
        "source_reads": None, "local_queries": sum(step["kind"] == "local_search" for step in row["steps"]),
        "retained_source_bytes": None, "elapsed_seconds": max(0, (instant(at) - instant(row["created_at"])).total_seconds()),
        "input_tokens": None, "output_tokens": None}
    validated = result.get("validated") if result else None
    # Result quotations are already a closed projection of supplied passages.
    return {"version": 2, "run_id": row["run_id"], "ticker": row["ticker"], "status": status,
        "phase": row["phase"], "created_at": row["created_at"], "finished_at": row["finished_at"],
        "cancel_requested": row["cancel_requested_at"] is not None, "failure_code": failure,
        "stop_reason": None if result is None else result["stop_reason"], "target": binding["target"],
        "execution": {key: binding["selection"][key] for key in ("provider", "model", "auth_mode")} | {"effort": binding["effort"]},
        "stats": stats, "finding": None if validated is None else validated["finding"],
        "action": None,
        "block_reasons": [] if validated is None else validated["block_reasons"],
        "passages": [] if validated is None else validated["passages"], "gaps": [] if result is None else result["gaps"],
        "steps": [{"ordinal": step["ordinal"], "kind": step["kind"], "at": step["at"],
                   "reason": step["payload"].get("reason") if step["kind"] == "agent_action" else None,
                   "code": step["payload"].get("code") if step["kind"].startswith("rejected_") else None}
                  for step in row["steps"]]}
