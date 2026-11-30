"""Database-owned comment work; browser memory is never the pending authority."""

from __future__ import annotations

import json
import re
from contextlib import closing
from datetime import datetime, timedelta, timezone

from src.sa import article_acquisition_scope
from src.sa import list_comment_refresh
from src import sa_capture_store as store
from src.sa.company_data import CompanyDataFailure, require


def request_comment_repair(conn, article_id: str, provider_count: int | None) -> int:
    from src.sa.article_acquisition_settings import load_article_settings

    row = conn.execute("SELECT comment_backfill_pending, comment_repair_target_revision, "
                       "comment_repair_target_count, published_date, comment_archive_id, article_id, url FROM sa_articles WHERE article_id=?", (article_id,)).fetchone()
    if row is None:
        raise ValueError("sa_comment_repair_article_missing")
    settings = load_article_settings()
    reason = article_acquisition_scope.comment_acquisition_exclusion(dict(row), settings)
    require(reason is None, reason or "sa_comment_repair_out_of_scope")
    require(article_acquisition_scope.portfolio_comment_window(
        article_acquisition_scope.read_comment_scope_source(conn, article_id), settings=settings) is None,
        "sa_comment_repair_recent_only")
    revision = row[1]
    if not row[0] or revision == 0 or row[2] != provider_count:
        revision += 1
    conn.execute("UPDATE sa_articles SET comment_backfill_pending=1, comment_repair_target_revision=?, "
                 "comment_repair_target_count=? WHERE article_id=?", (revision, provider_count, article_id))
    return revision


def _time(value):
    if not value:
        return None
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return result if result.tzinfo else result.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError, AttributeError):
        return None


def _same_start(left, right):
    # JS Date transports milliseconds; the authenticated collector token owns
    # the attempt, and this secondary timestamp check must use wire precision.
    left, right = _time(left), _time(right)
    return bool(left and right and left.replace(microsecond=left.microsecond // 1000 * 1000)
                == right.replace(microsecond=right.microsecond // 1000 * 1000))


def _target_usable(target):
    from src.sa.article_body_recovery import _safe_url
    aid, revision, count = target["article_id"], target["target_revision"], target["provider_comments_count"]
    return bool(type(aid) is str and re.fullmatch(r"[0-9]{1,20}", aid)
                and type(revision) is int and 0 <= revision < 2**53
                and (count is None or type(count) is int and 0 <= count < 2**53)
                and _safe_url(target["url"], aid) is not None)


def _article_target(row):
    return {"article_id":row["article_id"], "url":row["url"],
            "target_revision":row["comment_repair_target_revision"],
            "provider_comments_count":row["comment_repair_target_count"]}


def repair_status(conn, *, settings, context, now: datetime, manual: bool = False, include_list: bool = True) -> dict:
    if context.get("status") != "ok":
        return {"status":"deferred", "reason":"article_scope_unavailable"}
    if not conn.in_transaction:
        conn.execute("BEGIN")
    rows = [dict(row) for row in conn.execute(
        "SELECT article_id, url, comment_backfill_pending, comment_recovery_state, "
        "comment_repair_target_revision, comment_repair_target_count, comment_repair_attempted_at, "
        "comment_repair_result, comments_count, comments_count_observed_at, comment_scan_policy FROM sa_articles")]
    pending, due, next_times, cooling, blocked = [], [], [], [], 0
    archived, aged = 0, 0
    for row in rows:
        decision = article_acquisition_scope.decide_article_acquisition(row["article_id"], operation="comments", settings=settings, context=context, now=now)
        reason = decision.get("reason_code") or ""
        archived += reason == "sa_article_comments_archived"
        aged += reason.startswith("sa_article_comments_age_")
        if decision.get("allowed") is not True or decision.get("required_comment_scan_scope") == "recent":
            continue
        if not (row["comment_backfill_pending"] or row["comment_recovery_state"] == "pending"):
            continue
        record = json.loads(row["comment_repair_result"]) if row["comment_repair_result"] else {}
        if decision.get("comment_acquisition_kind") == list_comment_refresh.KIND:
            if not include_list:
                continue
            observed = list_comment_refresh.observed_count(row)
            if (observed is None or observed != row["comment_repair_target_count"]
                    or not manual and not list_comment_refresh.deep_due(row, (record.get("target") or {}).get("target_revision"))):
                continue
        pending.append(row)
        if not _target_usable(_article_target(row)):
            blocked += 1
            continue
        attempted = _time(row["comment_repair_attempted_at"])
        revision = row["comment_repair_target_revision"]
        if record.get("target") and record["target"]["target_revision"] != revision:
            attempted = None
        backoff = record.get("backoff") or {}
        cooldown = _time(backoff.get("cooldown_until")) if backoff.get("target_revision") == revision else None
        if cooldown and cooldown > now:
            cooling.append({"article_id": row["article_id"], "cooldown_until": cooldown.isoformat(),
                            "consecutive_no_yield": backoff["consecutive_no_yield"]})
            if not manual:
                try:
                    next_times.append(max(cooldown, attempted + timedelta(seconds=settings.comment_repair_interval_seconds))
                                      if attempted else cooldown)
                except OverflowError:
                    pass
                continue
        if manual or attempted is None or (now-attempted).total_seconds() >= settings.comment_repair_interval_seconds:
            due.append(row)
        else:
            try:
                next_times.append(attempted + timedelta(seconds=settings.comment_repair_interval_seconds))
            except OverflowError:
                pass  # The interval remains enforced even when no ISO date can represent its end.
    due.sort(key=lambda row: (row["comment_repair_attempted_at"] is not None,
                             _time(row["comment_repair_attempted_at"]) or datetime.min.replace(tzinfo=timezone.utc),
                             row["article_id"]))
    target = None
    if due:
        row = due[0]
        target = _article_target(row)
    latest = sorted((row for row in rows if row["comment_repair_result"]),
                    key=lambda row: row["comment_repair_attempted_at"] or "", reverse=True)
    last = json.loads(latest[0]["comment_repair_result"]) if latest else None
    cooling.sort(key=lambda item: (item["cooldown_until"], item["article_id"]))
    return {"status":"ok", "pending_articles":len(pending), "blocked_articles":blocked, "target":target, "latest":last,
            "archived_articles":archived, "age_excluded_articles":aged,
            "cooling_articles":len(cooling), "cooling":cooling[:100], "cooling_omitted":max(0, len(cooling)-100),
            "next_eligible_at":min(next_times).isoformat() if next_times and not due else None,
            "settings":settings.model_dump()}


def public_repair_status():
    settings, context = _settings_context()
    with closing(store.connect(read_only=True)) as conn:
        result = repair_status(conn, settings=settings, context=context, now=datetime.now(timezone.utc))
    return {key: result[key] for key in ("status", "pending_articles", "cooling_articles", "cooling",
                                       "cooling_omitted", "next_eligible_at", "archived_articles", "age_excluded_articles")}


def _settings_context():
    from src.app_records_store import resolve_profile_state_db_path
    from src.sa.article_acquisition_settings import load_article_settings
    settings = load_article_settings()
    context = article_acquisition_scope.read_article_scope_context(
        sa_db=store.resolve_sa_db_path(), profile_db=resolve_profile_state_db_path())
    require(context.get("status") == "ok", "sa_article_scope_unavailable")
    return settings, context


def validate_target(target, *, current_revision=True, allow_retention_exclusion=False):
    require(type(target) is dict and set(target) == {"article_id","url","target_revision","provider_comments_count"},
            "sa_comment_repair_target_invalid")
    aid, revision = target["article_id"], target["target_revision"]
    count = target["provider_comments_count"]
    require(_target_usable(target), "sa_comment_repair_target_invalid")
    settings, context = _settings_context()
    decision = article_acquisition_scope.decide_article_acquisition(aid, operation="comments", settings=settings, context=context)
    require(decision.get("required_comment_scan_scope") != "recent", "sa_comment_repair_recent_only")
    from src.sa.extension_run_protocol import COMMENT_EXCLUSION_REASONS
    require(decision.get("allowed") is True or (allow_retention_exclusion
            and decision.get("reason_code") in COMMENT_EXCLUSION_REASONS), "sa_comment_repair_out_of_scope")
    with closing(store.connect(read_only=True)) as conn:
        row = conn.execute("SELECT * FROM sa_articles WHERE article_id=?", (aid,)).fetchone()
        require(row is not None and row["url"] == target["url"], "sa_comment_repair_target_invalid")
        require(not current_revision or row["comment_repair_target_revision"] == revision,
                "sa_comment_repair_target_changed")
        require(not current_revision or row["comment_repair_target_count"] == count,
                "sa_comment_repair_target_changed")
        require(row["comment_backfill_pending"] or row["comment_recovery_state"] == "pending",
                "sa_comment_repair_not_pending")
    return dict(target)


def _active(message):
    from src.sa.company_collector import CompanyCollector
    result = CompanyCollector().handle({"operation":"validate", **{key:message.get(key) for key in ("client","generation","token")}})
    require(result.get("status") == "ok", result.get("error_code") or "sa_company_reservation_invalid")
    active = result.get("active")
    require(active and active["operation"] == "alpha_picks_comment_repair", "sa_company_reservation_invalid")
    target = active.get("comment_target")
    require(target and message.get("article_id") == target["article_id"]
            and message.get("target_revision") == target["target_revision"], "sa_comment_repair_target_invalid")
    if not list_comment_refresh.supports_client(message):
        from src.sa.article_acquisition_settings import load_article_settings
        with closing(store.connect(read_only=True)) as conn:
            row = conn.execute("SELECT url, published_date FROM sa_articles WHERE article_id=?",
                               (target["article_id"],)).fetchone()
            require(not row or not list_comment_refresh.window(target["article_id"], dict(row), settings=load_article_settings()),
                    "sa_list_comment_extension_update_required")
    return active


def claim(message):
    from src.sa.comment_repair_backoff import POLICY_KEYS
    active = _active(message)
    target = validate_target(active["comment_target"])
    settings, _ = _settings_context()
    with closing(store.connect()) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT comment_repair_target_revision, comment_repair_result, published_date, comment_archive_id, "
                           "url, comment_backfill_pending, comment_scan_policy, comment_repair_target_count, "
                           "comments_count, comments_count_observed_at, article_id FROM sa_articles WHERE article_id=?",
                           (target["article_id"],)).fetchone()
        require(row and row[0] == target["target_revision"], "sa_comment_repair_target_changed")
        reason = article_acquisition_scope.comment_acquisition_exclusion(dict(row), settings)
        require(reason is None, reason or "sa_comment_repair_out_of_scope")
        require(article_acquisition_scope.portfolio_comment_window(
            article_acquisition_scope.read_comment_scope_source(conn, target["article_id"]), settings=settings) is None,
            "sa_comment_repair_recent_only")
        record = json.loads(row[1]) if row[1] else None
        if record and record.get("task_id") == active["task_id"]:
            require(record["state"] == "running", "sa_comment_repair_already_saved")
        else:
            stored = dict(row)
            if list_comment_refresh.window(target["article_id"], stored, settings=settings):
                require(list_comment_refresh.supports_client(message), "sa_list_comment_extension_update_required")
                require(target["provider_comments_count"] is not None
                        and list_comment_refresh.observed_count(stored) == target["provider_comments_count"]
                        and (active["mode"] == "manual" or list_comment_refresh.deep_due(
                            stored, ((record or {}).get("target") or {}).get("target_revision"))),
                        "sa_comment_repair_target_changed")
            previous_backoff = record.get("backoff") if record else None
            record = {"task_id":active["task_id"], "target":target, "state":"running", "started_at":active["started_at"],
                      "backoff":previous_backoff, "backoff_policy":{key:getattr(settings,key) for key in POLICY_KEYS}}
            conn.execute("UPDATE sa_articles SET comment_repair_attempted_at=?, comment_repair_result=? WHERE article_id=?",
                         (active["started_at"],json.dumps(record,sort_keys=True),target["article_id"]))
        conn.commit()
    return {"status":"ok", "target":target, "started_at":active["started_at"], "settings":settings.model_dump()}


def save(message):
    from src.sa.extension_run_protocol import validate_comment_repair
    from src.sa.comment_scope import validate_policy
    from src.sa_native_host import _normalize_comment_ids
    from src.tools.backends.sa_capture_backend import SACaptureBackend
    active = _active(message)
    target = validate_target(active["comment_target"], current_revision=False, allow_retention_exclusion=True)
    evidence = validate_comment_repair(message.get("comment_repair"))
    require(evidence["article_id"] == target["article_id"] and evidence["target_revision"] == target["target_revision"]
            and _same_start(evidence["started_at"], active["started_at"]), "sa_comment_repair_target_invalid")
    policy = validate_policy(message.get("comment_scan_policy"))
    require(policy and policy["scope"] == "history", "sa_comment_repair_policy_invalid")
    result = SACaptureBackend(sa_db=store.resolve_sa_db_path(), market_db=":memory:").update_article_comments(
        target["article_id"], _normalize_comment_ids(target["article_id"], message.get("comments", [])),
        provider_comments_count=target["provider_comments_count"], comment_scan_mode="backfill",
        comment_scan_stop_reason=message.get("comment_scan_stop_reason"),
        comment_scan_stable_bottom_rounds=message.get("comment_scan_stable_bottom_rounds", 0),
        comment_scan_policy=policy, comment_target_revision=target["target_revision"],
        comment_repair_record={"task_id":active["task_id"],"target":target,"comment_repair":evidence})
    return {"status":"ok", **result}


def settle_exclusion(conn, active, evidence, reason):
    """Close the owned attempt in the writer transaction without retry accounting."""
    from src.sa.extension_run_protocol import validate_comment_repair, COMMENT_EXCLUSION_REASONS
    require(conn.in_transaction and reason in COMMENT_EXCLUSION_REASONS, "sa_comment_repair_exclusion_invalid")
    evidence = validate_comment_repair(evidence)
    target = active["comment_target"]
    row = conn.execute("SELECT comment_repair_result FROM sa_articles WHERE article_id=?", (target["article_id"],)).fetchone()
    record = json.loads(row[0]) if row and row[0] else None
    require(record and record.get("task_id") == active["task_id"] and record.get("target") == target
            and evidence["article_id"] == target["article_id"] and evidence["target_revision"] == target["target_revision"]
            and _same_start(evidence["started_at"], record["started_at"]), "sa_comment_repair_attempt_invalid")
    if record["state"] == "running":
        evidence.update(traversal_terminal=False, stop_reason="unknown", net_new_comments=0, next_eligible_at=None)
        record.update(state="excluded", comment_scope_reason=reason, comment_repair=evidence)
        conn.execute("UPDATE sa_articles SET comment_repair_result=? WHERE article_id=?",
                     (json.dumps(record, sort_keys=True), target["article_id"]))
    return _attempt_reply(active, record)


def record_exclusion(message):
    from src.sa.article_acquisition_settings import load_article_settings
    active = _active(message)
    with closing(store.connect()) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT article_id,url,published_date,comment_archive_id,comments_count,comments_count_observed_at "
                           "FROM sa_articles WHERE article_id=?",
                           (active["comment_target"]["article_id"],)).fetchone()
        require(row is not None, "sa_comment_repair_target_invalid")
        settings = load_article_settings()
        reason = article_acquisition_scope.comment_acquisition_exclusion(dict(row), settings)
        target = active["comment_target"]
        if not reason and list_comment_refresh.window(target["article_id"], dict(row), settings=settings) and (
                row["url"] != target["url"] or list_comment_refresh.observed_count(dict(row)) != target["provider_comments_count"]):
            reason = "sa_list_comment_target_changed"
        result = settle_exclusion(conn, active, message.get("comment_repair"), reason)
        conn.commit()
        return result


def record_failure(message):
    from src.sa.extension_run_protocol import validate_comment_repair
    from src.sa.comment_repair_backoff import next_backoff
    active = _active(message)
    evidence = validate_comment_repair(message.get("comment_repair"))
    require(evidence["article_id"] == active["comment_target"]["article_id"]
            and evidence["target_revision"] == active["comment_target"]["target_revision"]
            and _same_start(evidence["started_at"], active["started_at"])
            and not evidence["traversal_terminal"], "sa_comment_repair_target_invalid")
    with closing(store.connect()) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT comment_repair_result FROM sa_articles WHERE article_id=?", (evidence["article_id"],)).fetchone()
        record = json.loads(row[0]) if row and row[0] else None
        require(record and record.get("task_id") == active["task_id"],
                "sa_comment_repair_attempt_invalid")
        if record["state"] != "running":
            return _attempt_reply(active, record)
        # Without a committed scan, the failure cannot establish no-yield progress.
        record["backoff"] = next_backoff(record.get("backoff"), {**evidence, "progress": None}, {})
        record.update(state="held" if message.get("site_hold") is True else "failed",comment_repair=evidence)
        conn.execute("UPDATE sa_articles SET comment_repair_result=? WHERE article_id=?",
                     (json.dumps(record,sort_keys=True), evidence["article_id"]))
        conn.commit()
    return _attempt_reply(active, record)


def _attempt_reply(active, record):
    from src.sa.extension_run_protocol import validate_comment_repair
    require(record and record.get("task_id") == active["task_id"]
            and record.get("target") == active["comment_target"], "sa_comment_repair_attempt_invalid")
    state = record.get("state")
    require(state in {"running", "complete", "partial", "failed", "held", "excluded"}, "sa_comment_repair_attempt_invalid")
    reply = {"status": "ok", "attempt_state": state}
    if state != "running":
        evidence = validate_comment_repair(record.get("comment_repair"))
        require(evidence["article_id"] == active["comment_target"]["article_id"]
                and evidence["target_revision"] == active["comment_target"]["target_revision"]
                and _same_start(evidence["started_at"], active["started_at"])
                and evidence["traversal_terminal"] == (state == "complete"), "sa_comment_repair_attempt_invalid")
        reply["comment_repair"] = evidence
    if state == "excluded":
        from src.sa.extension_run_protocol import COMMENT_EXCLUSION_REASONS
        require(record.get("comment_scope_reason") in COMMENT_EXCLUSION_REASONS, "sa_comment_repair_attempt_invalid")
        reply["comment_scope_reason"] = record["comment_scope_reason"]
    return reply


def read_attempt(message):
    active = _active(message)
    with closing(store.connect(read_only=True)) as conn:
        row = conn.execute("SELECT comment_repair_result FROM sa_articles WHERE article_id=?",
                           (active["comment_target"]["article_id"],)).fetchone()
        record = json.loads(row[0]) if row and row[0] else None
    return _attempt_reply(active, record)


def verify_saved_attempt(active):
    with closing(store.connect(read_only=True)) as conn:
        row = conn.execute("SELECT comment_repair_result FROM sa_articles WHERE article_id=?",
                           (active["comment_target"]["article_id"],)).fetchone()
        record = json.loads(row[0]) if row and row[0] else None
        return bool(record and record.get("task_id") == active["task_id"] and record.get("state") == "complete"
                    and record.get("comment_repair", {}).get("traversal_terminal") is True)


def verify_attempt_evidence(active, evidence):
    with closing(store.connect(read_only=True)) as conn:
        row = conn.execute("SELECT comment_repair_result FROM sa_articles WHERE article_id=?", (active["comment_target"]["article_id"],)).fetchone()
        record = json.loads(row[0]) if row and row[0] else None
        return bool(record and record.get("task_id") == active["task_id"] and record.get("comment_repair") == evidence)


def handle(message):
    from src.data_source_routing import DataSourcePolicyFailure
    from src.sa.extension_run_protocol import ProtocolError
    import sqlite3
    try:
        action = message.get("action")
        if action == "handoff_comment_repairs":
            settings, context = _settings_context()
            aids = message.get("article_ids")
            require(type(aids) is list and len(aids) <= 100 and all(type(aid) is str and re.fullmatch(r"[0-9]{1,20}",aid) for aid in aids),
                    "sa_comment_repair_target_invalid")
            with closing(store.connect()) as conn:
                conn.execute("BEGIN IMMEDIATE")
                for aid in set(aids):
                    decision = article_acquisition_scope.decide_article_acquisition(aid,operation="comments",settings=settings,context=context)
                    require(decision.get("allowed") is True,"sa_comment_repair_out_of_scope")
                    require(decision.get("required_comment_scan_scope") != "recent", "sa_comment_repair_recent_only")
                    if decision.get("comment_acquisition_kind") == list_comment_refresh.KIND:
                        continue  # Navigation overflow is not a partial recent receipt.
                    row = conn.execute("SELECT comments_count, comments_count_observed_at FROM sa_articles WHERE article_id=?", (aid,)).fetchone()
                    require(row is not None,"sa_comment_repair_target_invalid")
                    request_comment_repair(conn,aid,row[0] if row[1] else None)
                conn.commit()
                return repair_status(conn,settings=settings,context=context,now=datetime.now(timezone.utc),
                                     include_list=list_comment_refresh.supports_client(message))
        if action == "get_comment_repair_state":
            settings, context = _settings_context()
            with closing(store.connect(read_only=True)) as conn:
                return repair_status(conn,settings=settings,context=context,now=datetime.now(timezone.utc),
                                     manual=message.get("manual") is True, include_list=list_comment_refresh.supports_client(message))
        if action == "claim_comment_repair":
            return claim(message)
        if action == "save_comment_repair":
            return save(message)
        if action == "record_comment_repair_failure":
            return record_failure(message)
        if action == "settle_comment_repair_exclusion":
            return record_exclusion(message)
        if action == "get_comment_repair_attempt":
            return read_attempt(message)
        return {"status":"error","error_code":"sa_comment_repair_action_invalid"}
    except (CompanyDataFailure, DataSourcePolicyFailure, ProtocolError) as exc:
        return {"status":"deferred","reason":"article_scope_unavailable","error_code":exc.code,
                "write_outcome":"rejected"}
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError):
        # A generic storage/transport error can occur after commit. The caller
        # must reconcile the task record rather than infer that nothing saved.
        return {"status":"error","error_code":"sa_comment_repair_unavailable","write_outcome":"unknown"}
