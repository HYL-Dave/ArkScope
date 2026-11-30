"""SA comment event evidence. Legacy identity dates never enter this parser."""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

UTC = timezone.utc
SOURCE_ZONE = ZoneInfo("America/New_York")
EVENT_FIELDS = ("comment_event_at", "comment_event_source", "comment_event_raw",
                "comment_event_observed_at", "comment_event_browser_timezone")
SOURCES = {"legacy_et_v1": 1, "dom_relative_browser_et_v1": 2,
           "dom_absolute_et_v1": 3, "dom_offset_v1": 4, "native_created_on_v1": 5}
UNKNOWN_REASONS = frozenset("unknown_" + reason for reason in (
    "missing", "invalid", "shape", "anchor", "dst_gap", "dst_fold", "future",
    "observation", "conflict", "binding"))
_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:?\d{2})$")
_CLOCK = r"(\d{1,2}):(\d{2})\s*(AM|PM)"
_ABSOLUTE = re.compile(r"^([A-Za-z]+)\.?\s+(\d{1,2}),?\s+(\d{4}),?\s+" + _CLOCK + r"$", re.I)
_RELATIVE = re.compile(r"^(Today|Yesterday),?\s+" + _CLOCK + r"$", re.I)
_MONTHS = {name: number for number, names in enumerate((
    ("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"),
    ("may",), ("jun", "june"), ("jul", "july"), ("aug", "august"),
    ("sep", "sept", "september"), ("oct", "october"), ("nov", "november"),
    ("dec", "december")), 1) for name in names}


def aware_time(value: object) -> datetime | None:
    if not isinstance(value, str) or len(value) > 64 or not _ISO.fullmatch(value):
        return None
    try:
        offset = re.search(r"([+-])(\d{2}):?(\d{2})$", value)
        if offset and (int(offset[2]) > 23 or int(offset[3]) > 59):
            return None
        value = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", value.replace("Z", "+00:00"))
        value = re.sub(r"\.\d+(?=[+-])", lambda match: match[0].ljust(7, "0"), value)
        return datetime.fromisoformat(value).astimezone(UTC)
    except (ValueError, OverflowError):
        return None


def canonical_event(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="microseconds")


@dataclass(frozen=True)
class CommentTime:
    comment_event_at: str | None = None
    comment_event_source: str = "unknown_missing"
    comment_event_raw: str | None = None
    comment_event_observed_at: str | None = None
    comment_event_browser_timezone: str | None = None

    def fields(self) -> dict:
        return asdict(self)


def _unknown(evidence: CommentTime, reason: str) -> CommentTime:
    return replace(evidence, comment_event_at=None, comment_event_source=reason)


def _wall_time(wall: datetime) -> tuple[datetime | None, str | None]:
    candidates = set()
    for fold in (0, 1):
        try:
            instant = wall.replace(tzinfo=SOURCE_ZONE, fold=fold).astimezone(UTC)
        except OverflowError:
            return None, "unknown_invalid"
        if instant.astimezone(SOURCE_ZONE).replace(tzinfo=None) == wall:
            candidates.add(instant)
    if len(candidates) != 1:
        return None, "unknown_dst_fold" if candidates else "unknown_dst_gap"
    return candidates.pop(), None


def _hour(hour: str, minute: str, period: str) -> tuple[int, int]:
    h, m = int(hour), int(minute)
    if not 1 <= h <= 12 or not 0 <= m <= 59:
        raise ValueError("invalid_clock")
    return h % 12 + (12 if period.upper() == "PM" else 0), m


def normalize_comment_time(value: object, *, received_at: str | None = None) -> CommentTime:
    """Recompute a bounded wire observation; never accept a claimed event/source."""
    if value is None:
        return CommentTime()
    if (type(value) is not dict or set(value) != {"version", "kind", "raw", "observed_at", "browser_timezone"}
            or type(value.get("version")) is not int or value["version"] != 1
            or type(value.get("kind")) is not str or value["kind"] not in {"dom_datetime", "header_text", "unavailable"}
            or not isinstance(value.get("raw"), str) or len(value["raw"]) > 160
            or (value.get("browser_timezone") is not None and
                (not isinstance(value["browser_timezone"], str) or len(value["browser_timezone"]) > 64))):
        return CommentTime(comment_event_source="unknown_invalid")
    observed = aware_time(value.get("observed_at"))
    zone = value["browser_timezone"]
    try:
        browser_zone = ZoneInfo(zone) if zone else None
    except (ValueError, ZoneInfoNotFoundError):
        browser_zone = None
    result = CommentTime(comment_event_raw=value["raw"],
                         comment_event_observed_at=canonical_event(observed) if observed else None,
                         comment_event_browser_timezone=zone if browser_zone else None)
    receipt = aware_time(received_at) if received_at is not None else None
    if observed is None or (received_at is not None and (receipt is None or observed > receipt)):
        return _unknown(result, "unknown_observation")
    raw = value["raw"].strip()
    if not raw or value["kind"] == "unavailable":
        return _unknown(result, "unknown_missing")
    instant = aware_time(raw)
    source = "dom_offset_v1"
    if instant is None:
        absolute, relative = _ABSOLUTE.fullmatch(raw), _RELATIVE.fullmatch(raw)
        try:
            if absolute:
                month, day, year, hour, minute, period = absolute.groups()
                h, m = _hour(hour, minute, period)
                wall = datetime(int(year), _MONTHS[month.lower()], int(day), h, m)
                source = "dom_absolute_et_v1"
            elif relative:
                if browser_zone is None:
                    return _unknown(result, "unknown_anchor")
                label, hour, minute, period = relative.groups()
                h, m = _hour(hour, minute, period)
                day = observed.astimezone(browser_zone).date() - timedelta(days=label.lower() == "yesterday")
                wall = datetime(day.year, day.month, day.day, h, m)
                source = "dom_relative_browser_et_v1"
            else:
                return _unknown(result, "unknown_invalid" if _ISO.fullmatch(raw) else "unknown_shape")
        except (KeyError, ValueError, OverflowError):
            return _unknown(result, "unknown_invalid")
        instant, reason = _wall_time(wall)
        if reason:
            return _unknown(result, reason)
    if instant > observed:
        return _unknown(result, "unknown_future")
    return replace(result, comment_event_at=canonical_event(instant), comment_event_source=source)


def legacy_comment_time(identity_date: object, first_seen: object) -> CommentTime:
    """Explicit maintenance only: re-read a UTC-labelled wall clock as Eastern."""
    parsed, observed = aware_time(identity_date), aware_time(first_seen)
    result = CommentTime()
    if parsed is None:
        return _unknown(result, "unknown_invalid")
    # This conversion is only authorized for the documented UTC-labelled cohort.
    if not str(identity_date).endswith(("Z", "+00:00")):
        return _unknown(result, "unknown_shape")
    instant, reason = _wall_time(parsed.replace(tzinfo=None))
    if reason:
        return _unknown(result, reason)
    if observed is None:
        return _unknown(result, "unknown_observation")
    if instant > observed:
        return _unknown(result, "unknown_future")
    return replace(result, comment_event_at=canonical_event(instant), comment_event_source="legacy_et_v1")


def stored_comment_time(row: dict) -> CommentTime:
    return CommentTime(**{field: row.get(field) for field in EVENT_FIELDS
                         if field != "comment_event_source" or row.get(field)})


def _authority(value: CommentTime) -> int:
    if value.comment_event_source != "unknown_conflict":
        return SOURCES.get(value.comment_event_source, 0)
    raw = (value.comment_event_raw or "").strip()
    return 4 if _ISO.fullmatch(raw) else 3 if _ABSOLUTE.fullmatch(raw) else 2 if _RELATIVE.fullmatch(raw) else 1


def _resolution_us(value: CommentTime) -> int:
    raw = (value.comment_event_raw or "").strip()
    if value.comment_event_source == "dom_offset_v1":
        match = re.search(r"T\d{2}:\d{2}(?::(\d{2})(?:\.(\d{1,6}))?)?(?:Z|[+-]\d{2}:?\d{2})$", raw)
        if match and match[1]:
            return 10 ** (6 - len(match[2] or ""))
    return 60_000_000


def merge_comment_times(existing: CommentTime, incoming: CommentTime) -> CommentTime:
    old_rank, new_rank = _authority(existing), _authority(incoming)
    if existing.comment_event_source == "unknown_conflict" and new_rank <= old_rank:
        return existing
    if incoming.comment_event_source == "unknown_conflict" and new_rank >= old_rank:
        return incoming
    if not incoming.comment_event_at:
        return existing if old_rank else incoming
    if old_rank > new_rank:
        return existing
    if (existing.comment_event_at and new_rank == old_rank
            and existing.comment_event_at != incoming.comment_event_at):
        old_resolution, new_resolution = _resolution_us(existing), _resolution_us(incoming)
        if old_resolution != new_resolution:
            coarse, fine = (existing, incoming) if old_resolution > new_resolution else (incoming, existing)
            lower, exact = aware_time(coarse.comment_event_at), aware_time(fine.comment_event_at)
            if lower <= exact and exact - lower < timedelta(microseconds=max(old_resolution, new_resolution)):
                return fine
        return _unknown(incoming, "unknown_conflict")
    if existing.comment_event_at and new_rank == old_rank and _resolution_us(existing) < _resolution_us(incoming):
        return existing
    return incoming


def capture_comment_time(comment: dict, *, received_at: str | None = None) -> CommentTime:
    # Only a typed in-process value may cross the two identity/dedupe passes.
    event = comment.get("_event_time")
    if isinstance(event, CommentTime):
        return event
    return normalize_comment_time(comment.get("comment_time"), received_at=received_at)
