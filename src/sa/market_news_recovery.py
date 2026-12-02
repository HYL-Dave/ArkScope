"""Audited, resumable repair service for Seeking Alpha Market News details."""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable, Mapping, Optional
from urllib.parse import unquote, urlsplit

from src.sa.extension_run_protocol import ProtocolError, derive_run_result


REPAIR_JOB_NAME = "sa_market_news_repair"
MARKET_NEWS_SYNC_JOB_NAME = "sa_market_news_refresh"
MANIFEST_SCHEMA_VERSION = 1
MANIFEST_HASH_ALGORITHM = "sha256"
MARKET_NEWS_INCIDENT_RECOVERY_MAX_HOURS = 168
MIN_HISTORICAL_GAP = timedelta(hours=1)
MARKET_NEWS_INCIDENT_MAX_LIST_SCROLL_ROUNDS = 60
MARKET_NEWS_INCIDENT_MAX_LIST_ELAPSED_MS = 600_000
MARKET_NEWS_INCIDENT_STABLE_ROUNDS = 5
MARKET_NEWS_REPAIR_DETAIL_ATTEMPTS_PER_PASS = 80

_MANIFEST_KEYS = frozenset(
    {
        "schema_version",
        "hash_algorithm",
        "kind",
        "interval",
        "targets",
        "source_run_ids",
        "bounds",
    }
)
_TARGET_KEYS = frozenset({"news_id", "pathname", "published_at", "body_present"})
_INTERVAL_KEYS = frozenset({"start_at", "end_at", "anchor_verified"})
_KINDS = frozenset({"recorded_failures", "incident_window"})
_DISCOVERY_KEYS = frozenset(
    {
        "newly_discovered_metadata_count",
        "newly_discovered_detail_saved_count",
        "reached_interval_start",
        "stop_reason",
        "unresolved_interval",
    }
)
_DISCOVERY_STOP_REASONS = frozenset(
    {
        "window_start_reached",
        "stable_no_growth",
        "source_bottom",
        "elapsed_limit",
        "round_limit",
        "publication_time_uncertain",
        "interrupted",
    }
)
_BOUNDED_DISCOVERY_STOPS = {"source_bottom", "stable_no_growth", "round_limit", "elapsed_limit", "publication_time_uncertain"}


class MarketNewsRecoveryError(ValueError):
    """A stable repair-domain rejection suitable for the fixed sidecar API."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _fail(code: str) -> None:
    raise MarketNewsRecoveryError(code)


def _utc(value: Any) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        _fail("manifest_invalid")
    if parsed.tzinfo is None:
        _fail("manifest_invalid")
    return parsed.astimezone(timezone.utc)


def _timestamp(value: Any) -> str:
    return _utc(value).isoformat(timespec="seconds")


def _canonical_pathname(value: Any) -> str:
    text = str(value or "")
    parsed = urlsplit(text)
    decoded = unquote(parsed.path).replace("\\", "/")
    if (
        parsed.scheme
        or parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or not text.startswith("/news/")
        or "//" in text
        or any(part in {".", ".."} for part in decoded.split("/"))
    ):
        _fail("manifest_invalid")
    return text


def _canonical_target(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping) or set(value) != _TARGET_KEYS:
        _fail("manifest_invalid")
    news_id = value.get("news_id")
    if not isinstance(news_id, str) or not news_id.strip() or len(news_id) > 240:
        _fail("manifest_invalid")
    body_present = value.get("body_present")
    if not isinstance(body_present, bool):
        _fail("manifest_invalid")
    published = value.get("published_at")
    return {
        "news_id": news_id,
        "pathname": _canonical_pathname(value.get("pathname")),
        "published_at": _timestamp(published) if published is not None else None,
        "body_present": body_present,
    }


def _canonical_interval(value: Any) -> Optional[dict[str, Any]]:
    if value is None:
        return None
    if not isinstance(value, Mapping) or set(value) != _INTERVAL_KEYS:
        _fail("manifest_invalid")
    start = _utc(value.get("start_at"))
    end = _utc(value.get("end_at"))
    if start > end or not isinstance(value.get("anchor_verified"), bool):
        _fail("manifest_invalid")
    return {
        "start_at": start.isoformat(timespec="seconds"),
        "end_at": end.isoformat(timespec="seconds"),
        "anchor_verified": value["anchor_verified"],
    }


def _bounds(kind: str, depth_days: Optional[int] = None) -> dict[str, int]:
    values = {"detail_attempts_per_pass": MARKET_NEWS_REPAIR_DETAIL_ATTEMPTS_PER_PASS}
    if kind == "incident_window":
        values.update(
            {
                "incident_recovery_max_hours": MARKET_NEWS_INCIDENT_RECOVERY_MAX_HOURS,
                "max_list_scroll_rounds": MARKET_NEWS_INCIDENT_MAX_LIST_SCROLL_ROUNDS,
                "max_list_elapsed_ms": MARKET_NEWS_INCIDENT_MAX_LIST_ELAPSED_MS,
                "stable_rounds": MARKET_NEWS_INCIDENT_STABLE_ROUNDS,
            }
        )
    if depth_days is not None:
        if kind != "incident_window" or type(depth_days) is not int or not 1 <= depth_days <= 7:
            _fail("manifest_invalid")
        values.update(depth_days=depth_days, max_list_scroll_rounds=60 + 30 * (depth_days - 1),
                      max_list_elapsed_ms=600_000 + 150_000 * (depth_days - 1))
    return values


def build_repair_manifest(
    *,
    kind: str,
    targets: Iterable[Mapping[str, Any]],
    source_run_ids: Iterable[int] = (),
    interval: Optional[Mapping[str, Any]] = None,
    depth_days: Optional[int] = None,
) -> dict[str, Any]:
    """Build the only canonical immutable repair-manifest shape."""

    if kind not in _KINDS:
        _fail("manifest_invalid")
    canonical_targets = [_canonical_target(value) for value in targets]
    canonical_targets.sort(key=lambda value: value["news_id"])
    ids = [value["news_id"] for value in canonical_targets]
    if len(ids) != len(set(ids)):
        _fail("manifest_invalid")
    try:
        run_ids = sorted({int(value) for value in source_run_ids})
    except (TypeError, ValueError):
        _fail("manifest_invalid")
    if any(value <= 0 for value in run_ids):
        _fail("manifest_invalid")
    canonical_interval = _canonical_interval(interval)
    if (kind == "incident_window") != (canonical_interval is not None):
        _fail("manifest_invalid")
    return {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "hash_algorithm": MANIFEST_HASH_ALGORITHM,
        "kind": kind,
        "interval": canonical_interval,
        "targets": canonical_targets,
        "source_run_ids": run_ids,
        "bounds": _bounds(kind, depth_days),
    }


def _validate_manifest(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping) or set(value) != _MANIFEST_KEYS or not isinstance(value["bounds"], Mapping):
        _fail("manifest_invalid")
    canonical = build_repair_manifest(
        kind=value.get("kind"),
        targets=value.get("targets") if isinstance(value.get("targets"), list) else (),
        source_run_ids=(
            value.get("source_run_ids")
            if isinstance(value.get("source_run_ids"), list)
            else ()
        ),
        interval=value.get("interval"),
        depth_days=value["bounds"].get("depth_days"),
    )
    if canonical != dict(value):
        _fail("manifest_invalid")
    return canonical


def canonical_manifest_json(manifest: Mapping[str, Any]) -> str:
    return json.dumps(_validate_manifest(manifest), sort_keys=True, separators=(",", ":"))


def manifest_hash(manifest: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_manifest_json(manifest).encode("utf-8")).hexdigest()


def _validate_attempt_item(
    *,
    news_id: str,
    state: str,
    reason_code: str,
    attempt_count: int,
    evidence_code: Optional[str],
) -> dict[str, Any]:
    item = {
        "news_id": news_id,
        "state": state,
        "reason_code": reason_code,
        "attempt_count": attempt_count,
        "evidence_code": evidence_code,
    }
    payload = {
        "schema_version": 1,
        "operation": "market_news_retry_recorded",
        "mode": "recorded",
        "phases": {
            "manifest": {"state": "complete", "reason_code": None},
            "detail_fetch": {"state": "complete", "reason_code": None},
            "capture_readback": {"state": "complete", "reason_code": None},
        },
        "item_outcomes": [item],
    }
    try:
        return derive_run_result(payload)["item_outcomes"][0]
    except ProtocolError as exc:
        raise MarketNewsRecoveryError(exc.code) from exc


def _counts(items: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    result = {
        "target_total": 0,
        "repaired": 0,
        "already_present": 0,
        "unavailable_at_source": 0,
        "failed_retryable": 0,
    }
    for item in items:
        result["target_total"] += 1
        result[str(item["state"])] += 1
    return result


def _result_hash(value: Mapping[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _interval_membership(row: Mapping[str, Any], interval: Mapping[str, Any]) -> str:
    """Date-only evidence is a half-open day; never treat midnight as the event."""
    start, end = _utc(interval["start_at"]), _utc(interval["end_at"])
    if row.get("published_at"):
        return "inside" if start <= _utc(row["published_at"]) <= end else "outside"
    if row.get("published_window_start") and row.get("published_window_end"):
        lo, hi = _utc(row["published_window_start"]), _utc(row["published_window_end"])
        if hi <= start or lo > end:
            return "outside"
        if start <= lo and hi <= end:
            return "inside"
    return "uncertain"


def _canonical_discovery(
    manifest: Mapping[str, Any], value: Optional[Mapping[str, Any]]
) -> dict[str, Any]:
    if manifest["kind"] == "recorded_failures":
        if value:
            _fail("discovery_invalid")
        return {}
    if value is None:
        value = {
            "newly_discovered_metadata_count": 0,
            "newly_discovered_detail_saved_count": 0,
            "reached_interval_start": False,
            "stop_reason": "interrupted",
            "unresolved_interval": {
                "start_at": manifest["interval"]["start_at"],
                "end_at": manifest["interval"]["end_at"],
            },
        }
    if not isinstance(value, Mapping) or set(value) != _DISCOVERY_KEYS:
        _fail("discovery_invalid")
    metadata_count = value.get("newly_discovered_metadata_count")
    saved_count = value.get("newly_discovered_detail_saved_count")
    reached = value.get("reached_interval_start")
    reason = value.get("stop_reason")
    if (
        isinstance(metadata_count, bool)
        or not isinstance(metadata_count, int)
        or metadata_count < 0
        or isinstance(saved_count, bool)
        or not isinstance(saved_count, int)
        or saved_count < 0
        or saved_count > metadata_count
        or not isinstance(reached, bool)
        or reason not in _DISCOVERY_STOP_REASONS
    ):
        _fail("discovery_invalid")
    unresolved = value.get("unresolved_interval")
    if reached:
        if unresolved is not None or reason != "window_start_reached":
            _fail("discovery_invalid")
    else:
        if not isinstance(unresolved, Mapping) or set(unresolved) != {"start_at", "end_at"}:
            _fail("discovery_invalid")
        start = _timestamp(unresolved["start_at"])
        end = _timestamp(unresolved["end_at"])
        if start > end or start < manifest["interval"]["start_at"] or end > manifest["interval"]["end_at"]:
            _fail("discovery_invalid")
        unresolved = {"start_at": start, "end_at": end}
    return {
        "initial_known_detail_target_count": len(manifest["targets"]),
        "newly_discovered_metadata_count": metadata_count,
        "newly_discovered_detail_saved_count": saved_count,
        "reached_interval_start": reached,
        "stop_reason": reason,
        "unresolved_interval": unresolved,
    }


class MarketNewsRecoveryService:
    """Domain orchestration over the capture DAL and local job-run owner."""

    def __init__(
        self,
        dal: Any,
        job_store: Any,
        *,
        now: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self.dal = dal
        self.job_store = job_store
        self._now = now or (lambda: datetime.now(timezone.utc))

    def _rows(self, news_ids: Iterable[str]) -> list[dict[str, Any]]:
        try:
            return self.dal.get_sa_market_news_recovery_rows(list(news_ids))
        except RuntimeError as exc:
            raise MarketNewsRecoveryError("recovery_data_unavailable") from exc

    @staticmethod
    def _retryable_ids(result: Any) -> list[str]:
        if not isinstance(result, Mapping):
            return []
        items = result.get("item_outcomes")
        if not isinstance(items, list):
            return []
        return [
            item["news_id"]
            for item in items
            if isinstance(item, Mapping)
            and item.get("state") == "failed_retryable"
            and isinstance(item.get("news_id"), str)
            and item["news_id"]
        ]

    @staticmethod
    def _legacy_failure_ids(result: Any) -> list[str]:
        if not isinstance(result, Mapping) or not isinstance(result.get("detail_failures"), list):
            return []
        return [
            item["news_id"]
            for item in result["detail_failures"]
            if isinstance(item, Mapping)
            and isinstance(item.get("news_id"), str)
            and item["news_id"]
        ]

    def preview_recorded_failures(
        self, *, source_run_ids: Optional[Iterable[int]] = None
    ) -> dict[str, Any]:
        explicit = source_run_ids is not None
        requested_ids = sorted({int(value) for value in (source_run_ids or [])})
        source_rows: list[dict[str, Any]] = []
        source = "reviewed_historical_runs" if explicit else "latest_structured_retryable"
        if explicit:
            wanted = set(requested_ids)
            source_rows = self.job_store.get_runs_by_ids(
                job_name=MARKET_NEWS_SYNC_JOB_NAME,
                run_ids=requested_ids,
            )
            if {int(row["id"]) for row in source_rows} != wanted:
                _fail("source_run_not_found")
        else:
            summary = self.job_store.structured_extension_summary_by_name(
                [MARKET_NEWS_SYNC_JOB_NAME]
            ) or {}
            latest = (summary.get(MARKET_NEWS_SYNC_JOB_NAME) or {}).get("latest_attempt")
            if isinstance(latest, dict):
                source_rows = [latest]
                requested_ids = [int(latest["id"])]

        news_ids: list[str] = []
        for row in source_rows:
            result = row.get("result")
            news_ids.extend(self._retryable_ids(result))
            if explicit:
                news_ids.extend(self._legacy_failure_ids(result))
        rows = self._rows(sorted(set(news_ids)))
        manifest = build_repair_manifest(
            kind="recorded_failures",
            targets=({key: row[key] for key in _TARGET_KEYS} for row in rows),
            source_run_ids=requested_ids,
        )
        can_start = bool(rows)
        return {
            "status": "ready" if can_start else "no_work",
            "source": source,
            "target_count": len(rows),
            "missing_metadata_count": len(set(news_ids) - {row["news_id"] for row in rows}),
            "can_start": can_start,
            "manifest": manifest,
            "manifest_hash": manifest_hash(manifest),
        }

    def preview_incident(self) -> dict[str, Any]:
        end = self._now().astimezone(timezone.utc).replace(microsecond=0)
        floor = end - timedelta(hours=MARKET_NEWS_INCIDENT_RECOVERY_MAX_HOURS)
        summary = self.job_store.structured_extension_summary_by_name(
            [MARKET_NEWS_SYNC_JOB_NAME]
        ) or {}
        anchor = (summary.get(MARKET_NEWS_SYNC_JOB_NAME) or {}).get(
            "latest_derived_complete"
        )
        anchor_verified = isinstance(anchor, dict)
        anchor_time = None
        if anchor_verified:
            anchor_time = _utc(anchor.get("finished_at") or anchor.get("started_at"))
        if anchor_time is not None and not floor <= anchor_time <= end:
            return {"status": "unavailable", "error_code": "window_expired", "can_start": False}
        # Without an anchor, leave an hour to confirm the explicitly labelled lookback.
        start = anchor_time if anchor_time is not None else floor + timedelta(hours=1)
        source_run_ids = [int(anchor["id"])] if anchor_verified else []
        return self._preview_window(start, end, anchor_verified, source_run_ids)

    def _healthy_gaps(self, now: datetime) -> list[dict[str, Any]]:
        floor = now - timedelta(hours=MARKET_NEWS_INCIDENT_RECOVERY_MAX_HOURS)
        try:
            anchors = self.job_store.market_news_healthy_anchors(_timestamp(floor), _timestamp(now))
        except sqlite3.Error as exc:
            raise MarketNewsRecoveryError("recovery_data_unavailable") from exc
        gaps = []
        for (left, earlier), (right, later) in zip(anchors, anchors[1:]):
            start, end = _utc(earlier).replace(microsecond=0), _utc(later).replace(microsecond=0)
            if floor <= start and end <= now and end - start >= MIN_HISTORICAL_GAP:
                gaps.append({"source_run_ids": [left, right], "start_at": _timestamp(start),
                             "end_at": _timestamp(end), "duration_seconds": int((end - start).total_seconds())})
        return sorted(gaps, key=lambda g: (g["duration_seconds"], g["end_at"]), reverse=True)

    def historical_gaps(self, source_run_ids: Optional[list[int]] = None) -> dict[str, Any]:
        now = self._now().astimezone(timezone.utc).replace(microsecond=0)
        gaps = self._healthy_gaps(now)
        if source_run_ids is None:
            return {"status": "ok", "gaps": gaps[:8]}
        if len(source_run_ids) != 2 or any(type(key) is not int for key in source_run_ids):
            _fail("manifest_invalid")
        for gap in gaps:
            if set(gap["source_run_ids"]) == set(source_run_ids):
                start, end = _utc(gap["start_at"]), _utc(gap["end_at"])
                days = max(1, math.ceil((now - start).total_seconds() / 86400))
                return self._preview_window(start, end, True, gap["source_run_ids"], days)
        _fail("historical_gap_unavailable")

    def _preview_window(self, start, end, anchor_verified, source_run_ids, depth_days=None):
        interval = {
            "start_at": start.isoformat(timespec="seconds"),
            "end_at": end.isoformat(timespec="seconds"),
            "anchor_verified": anchor_verified,
        }
        try:
            rows = self.dal.get_sa_market_news_missing_detail_interval(
                interval["start_at"], interval["end_at"]
            )
        except RuntimeError as exc:
            raise MarketNewsRecoveryError("recovery_data_unavailable") from exc
        manifest = build_repair_manifest(
            kind="incident_window",
            targets=rows,
            source_run_ids=source_run_ids,
            interval=interval,
            depth_days=depth_days,
        )
        discovery = {
            "enabled": start < end,
            "missing_metadata_count": None,
            "max_list_scroll_rounds": manifest["bounds"]["max_list_scroll_rounds"],
            "max_elapsed_ms": manifest["bounds"]["max_list_elapsed_ms"],
            "stable_rounds": MARKET_NEWS_INCIDENT_STABLE_ROUNDS,
        }
        can_start = bool(rows) or discovery["enabled"]
        return {
            "status": (
                "ready" if rows else "discovery_only" if discovery["enabled"] else "no_work"
            ),
            "source_run_id": source_run_ids[0] if source_run_ids else None,
            "target_count": len(rows),
            "discovery": discovery,
            "can_start": can_start,
            "manifest": manifest,
            "manifest_hash": manifest_hash(manifest),
        }

    @staticmethod
    def _response(row: Mapping[str, Any], *, created: Optional[bool] = None) -> dict[str, Any]:
        payload = row.get("payload") if isinstance(row.get("payload"), Mapping) else {}
        result = row.get("result") if isinstance(row.get("result"), Mapping) else {}
        response = {
            "run_id": int(row["id"]),
            "status": row["status"],
            "manifest": payload.get("manifest"),
            "manifest_hash": payload.get("manifest_hash"),
            **result,
        }
        if created is not None:
            response["created"] = created
        return response

    def start(self, manifest: Mapping[str, Any], expected_hash: str) -> dict[str, Any]:
        canonical = _validate_manifest(manifest)
        if manifest_hash(canonical) != expected_hash:
            _fail("manifest_invalid")
        interval = canonical.get("interval")
        if interval:
            now = self._now().astimezone(timezone.utc).replace(microsecond=0)
            if (_utc(interval["start_at"]) < now - timedelta(hours=MARKET_NEWS_INCIDENT_RECOVERY_MAX_HOURS)
                    or _utc(interval["end_at"]) > now):
                _fail("window_expired")
            if "depth_days" in canonical["bounds"] or len(canonical["source_run_ids"]) == 2:
                # Validate against the actual consecutive receipts, never client-supplied timestamps.
                approved = self.historical_gaps(canonical["source_run_ids"])["manifest"]
                if (approved["interval"] != interval or "depth_days" not in canonical["bounds"]
                        or canonical["bounds"]["depth_days"] > approved["bounds"]["depth_days"]):
                    _fail("manifest_invalid")
                # Normal capture can fill a previewed body while the dialog is open.
                # Validate its identity and scope without requiring it to still be missing.
                wanted = {target["news_id"]: target["pathname"] for target in canonical["targets"]}
                verified = {r["news_id"]: r["pathname"] for r in self._rows(list(wanted))
                            if _interval_membership(r, interval) != "outside"}
                if wanted != verified:
                    _fail("manifest_invalid")
        has_discovery = bool(
            canonical["kind"] == "incident_window"
            and interval
            and interval["start_at"] < interval["end_at"]
        )
        if not canonical["targets"] and not has_discovery:
            _fail("no_recovery_work")
        try:
            value = self.job_store.start_market_news_repair(
                manifest=canonical, manifest_hash=expected_hash
            )
        except ValueError as exc:
            raise MarketNewsRecoveryError(str(exc)) from exc
        return self._response(value["run"], created=bool(value["created"]))

    def state(self, run_id: Optional[int] = None) -> dict[str, Any]:
        row = self.job_store.get_market_news_repair(run_id)
        if row is None:
            _fail("repair_not_found")
        response = self._response(row)
        if row["status"] == "running":
            discovery = response.get("discovery") or {}
            historical = "depth_days" in row["payload"]["manifest"]["bounds"]
            response["discovery_finished"] = bool(discovery.get("reached_interval_start") or
                (historical and discovery.get("stop_reason") in _BOUNDED_DISCOVERY_STOPS))
            targets = self._targets(row)
            ids = [target["news_id"] for target in targets]
            if historical:
                interval = response["manifest"]["interval"]
                pending = {r["news_id"] for r in self._rows(ids) if not r["body_present"]
                           and _interval_membership(r, interval) != "outside"}
            else:
                presence = self.dal.get_sa_market_news_body_presence(ids)
                pending = {key for key in ids if not presence.get(key)}
            latest = self._latest_attempts(row.get("result") or {})
            response["pending_targets"] = [target for target in targets if target["news_id"] in pending
                and latest.get(target["news_id"], {}).get("state") != "unavailable_at_source"]
            response["pending_detail_count"] = len(response["pending_targets"])
        return response

    @staticmethod
    def _targets(row: Mapping[str, Any]) -> list[dict[str, Any]]:
        targets = {item["news_id"]: item for item in row["payload"]["manifest"]["targets"]}
        for item in (row.get("result") or {}).get("progress", {}).get("discovered_targets", []):
            targets.setdefault(item["news_id"], item)
        return list(targets.values())

    def checkpoint_discovery(self, run_id: int, expected_hash: str, *, news_ids: list[str],
                             discovery: Mapping[str, Any], new_news_ids: Optional[list[str]] = None) -> dict[str, Any]:
        row = self.job_store.get_market_news_repair(run_id)
        if row is None:
            _fail("repair_not_found")
        manifest = _validate_manifest(row["payload"]["manifest"])
        if expected_hash != manifest_hash(manifest) or manifest["kind"] != "incident_window":
            _fail("manifest_invalid")
        if not isinstance(news_ids, list) or len(news_ids) > 10000 or any(
            not isinstance(value, str) or not value or len(value) > 240 for value in news_ids
        ):
            _fail("discovery_invalid")
        canonical = _canonical_discovery(manifest, discovery)
        # The browser cannot extend the approved interval or supply navigation paths.
        interval = manifest["interval"]
        scoped = self.dal.get_sa_market_news_missing_detail_interval(interval["start_at"], interval["end_at"])
        requested = set(news_ids)
        readback = {item["news_id"]: item for item in self._rows(news_ids)}
        if set(readback) != requested:
            _fail("discovery_metadata_unverified")
        new_news_ids = [] if new_news_ids is None else new_news_ids
        if not isinstance(new_news_ids, list) or len(new_news_ids) > 10000 or any(
            not isinstance(value, str) or value not in requested for value in new_news_ids
        ):
            _fail("discovery_invalid")
        targets = [_canonical_target(item) for item in scoped if item["news_id"] in requested]
        if "depth_days" in manifest["bounds"]:
            new_news_ids = sorted({key for key in new_news_ids
                                   if _interval_membership(readback[key], interval) != "outside"})
            canonical["newly_discovered_metadata_count"] = sum(
                _interval_membership(readback[key], interval) == "inside" for key in new_news_ids)
            canonical["newly_discovered_detail_saved_count"] = sum(
                _interval_membership(readback[key], interval) == "inside" and bool(readback[key]["body_present"])
                for key in new_news_ids)
        try:
            self.job_store.checkpoint_market_news_discovery(run_id=run_id, manifest_hash=expected_hash,
                targets=targets, discovery=canonical, new_news_ids=new_news_ids)
        except ValueError as exc:
            raise MarketNewsRecoveryError(str(exc)) from exc
        return self.state(run_id)

    def checkpoint(
        self,
        run_id: int,
        expected_hash: str,
        *,
        news_id: str,
        attempt_id: str,
        state: str,
        reason_code: str,
        evidence_code: Optional[str] = None,
        attempt_count: int = 1,
    ) -> dict[str, Any]:
        if not isinstance(attempt_id, str) or not attempt_id.strip() or len(attempt_id) > 160:
            _fail("checkpoint_invalid")
        item = _validate_attempt_item(
            news_id=news_id,
            state=state,
            reason_code=reason_code,
            attempt_count=attempt_count,
            evidence_code=evidence_code,
        )
        attempt = {"attempt_id": attempt_id, **item}
        try:
            row = self.job_store.checkpoint_market_news_repair(
                run_id=run_id,
                manifest_hash=expected_hash,
                attempt=attempt,
            )
        except ValueError as exc:
            raise MarketNewsRecoveryError(str(exc)) from exc
        return self._response(row)

    @staticmethod
    def _latest_attempts(result: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
        progress = result.get("progress") if isinstance(result.get("progress"), Mapping) else {}
        attempts = progress.get("attempts") if isinstance(progress.get("attempts"), list) else []
        latest: dict[str, dict[str, Any]] = {}
        for attempt in attempts:
            if not isinstance(attempt, dict):
                continue
            news_id = attempt.get("news_id")
            current = latest.get(news_id)
            rank = (int(attempt.get("attempt_count") or 0), str(attempt.get("attempt_id") or ""))
            current_rank = (
                int(current.get("attempt_count") or 0),
                str(current.get("attempt_id") or ""),
            ) if current else (-1, "")
            if isinstance(news_id, str) and rank > current_rank:
                latest[news_id] = attempt
        return latest

    def _terminal_result(
        self,
        row: Mapping[str, Any],
        *,
        cancelled: bool = False,
        discovery: Optional[Mapping[str, Any]] = None,
    ) -> dict[str, Any]:
        payload = row["payload"]
        manifest = _validate_manifest(payload["manifest"])
        expected_hash = payload["manifest_hash"]
        if manifest_hash(manifest) != expected_hash:
            _fail("manifest_invalid")
        targets = self._targets(row)
        target_ids = [item["news_id"] for item in targets]
        try:
            presence = self.dal.get_sa_market_news_body_presence(target_ids)
        except RuntimeError as exc:
            raise MarketNewsRecoveryError("recovery_data_unavailable") from exc
        latest = self._latest_attempts(row.get("result") or {})
        items: list[dict[str, Any]] = []
        for target in targets:
            news_id = target["news_id"]
            attempt = latest.get(news_id)
            attempt_count = max(1, int((attempt or {}).get("attempt_count") or 0))
            if cancelled:
                item = _validate_attempt_item(
                    news_id=news_id,
                    state="failed_retryable",
                    reason_code="interrupted",
                    attempt_count=attempt_count,
                    evidence_code=None,
                )
            elif target["body_present"] and presence.get(news_id) is True:
                item = _validate_attempt_item(
                    news_id=news_id,
                    state="already_present",
                    reason_code="body_present_at_freeze",
                    attempt_count=0,
                    evidence_code=None,
                )
            elif presence.get(news_id) is True:
                item = _validate_attempt_item(
                    news_id=news_id,
                    state="repaired",
                    reason_code="body_present_during_run",
                    attempt_count=attempt_count,
                    evidence_code=None,
                )
            elif attempt and attempt.get("state") == "unavailable_at_source":
                item = _validate_attempt_item(
                    news_id=news_id,
                    state="unavailable_at_source",
                    reason_code=attempt["reason_code"],
                    attempt_count=attempt_count,
                    evidence_code=attempt.get("evidence_code"),
                )
            else:
                reason = (
                    attempt.get("reason_code")
                    if attempt and attempt.get("state") == "failed_retryable"
                    else "detail_save_failed"
                    if attempt
                    else "interrupted"
                )
                item = _validate_attempt_item(
                    news_id=news_id,
                    state="failed_retryable",
                    reason_code=reason,
                    attempt_count=attempt_count,
                    evidence_code=None,
                )
            items.append(item)
        counts = _counts(items)
        stored_discovery = (row.get("result") or {}).get("discovery")
        if discovery is None and stored_discovery:
            discovery = {key: stored_discovery[key] for key in _DISCOVERY_KEYS}
        canonical_discovery = _canonical_discovery(manifest, discovery)
        new_metadata_ids = (row.get("result") or {}).get("progress", {}).get("discovered_metadata_ids", [])
        historical = "depth_days" in manifest["bounds"]
        uncertain = 0
        retryable = counts["failed_retryable"]
        if historical:
            identifiers = set(target_ids) | set(new_metadata_ids)
            current = {r["news_id"]: r for r in self._rows(sorted(identifiers))}
            membership = {key: _interval_membership(current.get(key, {}), manifest["interval"]) for key in identifiers}
            uncertain = sum(m == "uncertain" for m in membership.values())
            in_scope = {key for key, m in membership.items() if m == "inside"}
            additions = in_scope.intersection(new_metadata_ids)
            existing = in_scope - additions
            canonical_discovery.update(newly_discovered_metadata_count=len(additions),
                newly_discovered_detail_saved_count=sum(bool(current[k]["body_present"]) for k in additions),
                existing_metadata_detail_saved_count=sum(item["state"] == "repaired" and
                    item["news_id"] in existing for item in items),
                boundary_unresolved_count=uncertain)
            retryable = sum(item["state"] == "failed_retryable" and membership[item["news_id"]] != "outside" for item in items)
            counts = _counts(item for item in items if item["news_id"] in in_scope)
        elif new_metadata_ids:
            metadata_presence = self.dal.get_sa_market_news_body_presence(new_metadata_ids)
            canonical_discovery["newly_discovered_metadata_count"] = len(new_metadata_ids)
            canonical_discovery["newly_discovered_detail_saved_count"] = sum(bool(metadata_presence.get(key)) for key in new_metadata_ids)
        incomplete_interval = bool(canonical_discovery and not canonical_discovery["reached_interval_start"])
        derived = "degraded" if retryable or incomplete_interval or uncertain else "complete"
        bounded_stop = historical and canonical_discovery["stop_reason"] in _BOUNDED_DISCOVERY_STOPS
        resumable = (manifest["kind"] == "incident_window" and not cancelled and
                     bool(retryable or (incomplete_interval and not bounded_stop)))
        terminal_partial = historical and derived == "degraded" and not resumable and not cancelled
        reason = None
        if cancelled:
            reason = "operator_cancelled"
        elif terminal_partial:
            reason = canonical_discovery["stop_reason"] if incomplete_interval else "publication_time_uncertain"
        status = "running" if resumable else "succeeded"
        if cancelled or (derived == "degraded" and not terminal_partial and not resumable):
            status = "failed"
        result: dict[str, Any] = {
            "schema_version": 1,
            "lifecycle_state": "cancelled" if cancelled else "interrupted" if resumable else "terminal",
            "reason_code": reason,
            "manifest_hash": expected_hash,
            "derived_outcome": derived,
            "db_status": status,
            "counts": counts,
            "item_outcomes": items,
            "discovery": canonical_discovery,
            "resumable": resumable,
            "pending_detail_count": retryable,
            "progress": (row.get("result") or {}).get("progress", {"attempts": []}),
        }
        result["result_hash"] = _result_hash(result)
        return result

    def finalize(
        self,
        run_id: int,
        expected_hash: str,
        *,
        discovery: Optional[Mapping[str, Any]] = None,
    ) -> dict[str, Any]:
        row = self.job_store.get_market_news_repair(run_id)
        if row is None:
            _fail("repair_not_found")
        if row["status"] != "running":
            return self._response(row)
        if row["payload"].get("manifest_hash") != expected_hash:
            _fail("manifest_invalid")
        result = self._terminal_result(row, discovery=discovery)
        try:
            if result["resumable"]:
                self.job_store.checkpoint_market_news_discovery(run_id=run_id, manifest_hash=expected_hash,
                    targets=[], discovery=result["discovery"], expected_state=row.get("result") or {})
                return {**self.state(run_id), **result}
            stored = self.job_store.finish_market_news_repair(
                run_id=run_id,
                manifest_hash=expected_hash,
                status=result["db_status"],
                result=result,
                expected_state=row.get("result") or {},
                error_code=(
                    "repair_retryable" if result["db_status"] == "failed" else None
                ),
            )
        except ValueError as exc:
            raise MarketNewsRecoveryError(str(exc)) from exc
        return self._response(stored)

    def cancel(self, run_id: int, expected_hash: str) -> dict[str, Any]:
        row = self.job_store.get_market_news_repair(run_id)
        if row is None:
            _fail("repair_not_found")
        if row["status"] != "running":
            return self._response(row)
        if row["payload"].get("manifest_hash") != expected_hash:
            _fail("manifest_invalid")
        result = self._terminal_result(row, cancelled=True)
        try:
            stored = self.job_store.finish_market_news_repair(
                run_id=run_id,
                manifest_hash=expected_hash,
                status="failed",
                result=result,
                error_code="operator_cancelled",
                expected_state=row.get("result") or {},
            )
        except ValueError as exc:
            raise MarketNewsRecoveryError(str(exc)) from exc
        return self._response(stored)

    def interrupt_stale(self, run_id: int, expected_hash: str) -> dict[str, Any]:
        try:
            row = self.job_store.mark_market_news_repair_interrupted(
                run_id=run_id, manifest_hash=expected_hash
            )
        except ValueError as exc:
            raise MarketNewsRecoveryError(str(exc)) from exc
        return self._response(row)
